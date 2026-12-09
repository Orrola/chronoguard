"""Deterministic coverage for the HTTP transport and existing backend routing."""

from dataclasses import replace
import json
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.audit.remediation_experiment import PROTOCOL_HASH
from app.data.catalog import CURATED
from app.data.fred_client import HistoricalArchiveUnavailable
from app.data.schemas import QueryMode, VintageDates
from app.http_api.main import API, create_app
from app.http_api.services import execute_audit, public_report
from test_audit_tools import DAY, GDP, MAY, STAMP, batch, datum
from test_model_evaluation_integration import CASES
from test_orchestrator import Backend, FredSession, call, finish

FEATURE = {"dimensions": ["availability"], "forecast_cutoff": str(MAY),
           "features": [{"name": "GDP growth", "series_id": GDP, "observation_start": str(DAY), "usage": "proposed"}]}
PLAN = {"dimensions": ["model_impact"], "evaluation_mode": "evaluation_plan",
        "model_specification": {"prediction_task": "regression"}, "evaluation_configuration": {"primary_metric": "rmse"}}


class IndicatorFixture(FredSession):
    def __init__(self):
        super().__init__()
        self.get_as_of_observations = self.snapshot

    def get_series_metadata(self, series_id):
        return replace(super().get_series_metadata(series_id), series_id=series_id)

    def search_series_page(self, _query, _limit, offset):
        return ((self.get_series_metadata("PAYEMS"),), 1) if offset == 0 else ((), 1)

    def get_vintage_dates(self, series_id):
        return VintageDates(series_id, (MAY,), batch(QueryMode.VINTAGE_DATES, []).retrieval)

    def snapshot(self, series_id, start, end, as_of):
        if as_of < MAY:
            raise HistoricalArchiveUnavailable("Fixture archive unavailable.")
        return batch(QueryMode.AS_OF, [datum(None, MAY, MAY)], as_of, start, end)


def submit(client, payload, key=None):
    return client.post(API + "/audits", json=payload, headers={"Idempotency-Key": key or uuid4().hex})


def stream(client, run_id, after=None):
    response = client.get(f"{API}/audits/{run_id}/events",
                          headers={"Last-Event-ID": str(after)} if after else None)
    lines = response.text.splitlines()
    return response, [int(line[4:]) for line in lines if line.startswith("id: ")], [
        json.loads(line[6:]) for line in lines if line.startswith("data: ")]


class ApiTests(TestCase):
    def setup_client(self, **options):
        return self.enterContext(TestClient(create_app(**options)))

    def test_health_capabilities_and_authoritative_catalogs(self):
        client = self.setup_client(fred_factory=Mock(side_effect=AssertionError("Unexpected external access.")))
        self.assertEqual(client.get(API + "/health").json(), {"status": "operational", "external_services": "not_checked"})
        capabilities = client.get(API + "/capabilities").json()
        self.assertEqual((capabilities["model_configurations"], capabilities["registered_metrics"], capabilities["computable_metrics"]), (27, 23, 12))
        self.assertEqual(len(client.get(API + "/models/catalog").json()["models"]), 27)
        self.assertEqual(len(client.get(API + "/models/tasks").json()["tasks"]), 6)
        self.assertEqual(len(client.get(API + "/metrics/catalog").json()["metrics"]), 23)
        rows = client.get(API + "/metrics/applicable", params={"prediction_task": "regression"}).json()["metrics"]
        self.assertIn("rmse", {row["metric_id"] for row in rows})
        self.assertNotIn("roc_auc", {row["metric_id"] for row in rows})
        reply = client.post(API + "/evaluation/validate", json={key: PLAN[key] for key in (
            "model_specification", "evaluation_configuration")})
        self.assertEqual(reply.json()["status"], "configuration_accepted")

    def test_indicator_metadata_search_and_vintage_semantics(self):
        client = self.setup_client(fred_factory=IndicatorFixture)
        catalog = client.get(API + "/indicators/catalog").json()
        self.assertEqual({row["series_id"] for row in catalog["indicators"]}, set(CURATED))
        self.assertEqual(client.get(API + "/indicators/catalog").json()["fred_http_requests"], 0)
        self.assertEqual(client.get(API + "/indicators/search", params={"q": "payroll", "limit": 26}).status_code, 422)
        self.assertEqual(client.get(API + "/indicators/search", params={"q": " "}).status_code, 422)
        self.assertEqual(client.get(API + "/indicators/search", params={"q": "payroll"}).json()["indicators"][0]["series_id"], "PAYEMS")
        route = API + "/indicators/" + GDP
        detail = client.get(route).json()
        self.assertEqual(detail["historical_availability"], "not_assessed")
        self.assertEqual(detail["vintage_coverage"]["first"], str(MAY))
        self.assertEqual(client.get(route + "/vintages").json()["dates"], [str(MAY)])
        values = {"start": str(DAY), "end": str(DAY), "as_of": str(MAY)}
        current = client.get(route + "/observations", params=values).json()
        self.assertEqual(current["retrieval"]["requested_as_of"], str(MAY))
        self.assertIsNone(current["observations"][0]["value"])
        self.assertEqual(client.get(route + "/observations", params={**values, "as_of": "2024-03-31"}).json()["status"], "archive_unavailable")
        self.assertEqual(client.get(route + "/observations", params={**values, "end": "2026-01-01"}).status_code, 422)

    def test_rejects_malformed_oversize_incompatible_and_cross_origin_inputs(self):
        executor = Mock()
        client = self.setup_client(audit_executor=executor)
        self.assertEqual(submit(client, PLAN).status_code, 401)
        client.post(API + "/session").raise_for_status()
        invalid = submit(client, {**PLAN, "evaluation_configuration": {"primary_metric": "roc_auc"}})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["error"]["fields"][0]["field"], "evaluation_configuration")
        self.assertEqual(submit(client, {**FEATURE, "features": FEATURE["features"] * 6}).status_code, 422)
        self.assertEqual(submit(client, {**FEATURE, "forecast_cutoff": "2024-02-31"}).status_code, 422)
        self.assertEqual(submit(client, {**PLAN, "evaluation_mode": "provided_predictions",
                                        "prediction_outputs": [{"y_true": [0] * 10001}]}).status_code, 422)
        self.assertEqual(client.post(API + "/audits", content=b" " * (4 * 1024 * 1024 + 1),
                                     headers={"content-type": "application/json"}).status_code, 413)
        self.assertEqual(client.post(API + "/session", headers={"origin": "https://another.example"}).status_code, 403)
        executor.assert_not_called()

    def test_feature_and_standalone_route_to_the_real_backend_with_mock_providers(self):
        for payload, steps, expected in [
            (FEATURE, [call("run_availability_auditor", feature_indices=[0], focus="general"), finish], ["availability"]),
            (PLAN, [call("run_model_impact_analyst", topic="overall"), finish], ["model_impact"]),
        ]:
            with self.subTest(dimensions=expected):
                model = Backend(steps)
                fred = FredSession if payload is FEATURE else Mock(side_effect=AssertionError("Standalone plan used FRED."))
                client = self.setup_client(audit_executor=lambda audit, publish:
                                           execute_audit(audit, publish, model_factory=lambda: model, client_factory=fred))
                client.post(API + "/session").raise_for_status()
                run_id = submit(client, payload).json()["run_id"]
                response, ids, events = stream(client, run_id)
                self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
                self.assertEqual(sorted(set(ids)), ids)
                self.assertEqual(events[-1]["event"], "report_available")
                self.assertEqual(client.get(f"{API}/audits/{run_id}").json()["status"], "completed")
                report = client.get(f"{API}/audits/{run_id}/report").json()
                self.assertEqual([item["role"] for item in report["execution"]["agent_executions"]], expected)
                if payload is PLAN:
                    self.assertEqual(report["model_evaluation"]["status"], "evaluation_planned")
                    self.assertEqual(report["execution"]["fred_http_requests"], 0)

    def test_integrated_request_and_real_parallel_callback_serialization_with_mock_providers(self):
        model = Backend([call("run_parallel_audit", feature_indices=[0], focus="general"),
                         call("run_model_impact_analyst", topic="overall"), finish], barrier=Barrier(2))
        def execute(audit, publish):
            self.assertEqual(audit.features[0].observation_start, DAY)
            self.assertEqual(audit.features[0].comparison_vintage, MAY)
            return execute_audit(audit, publish, model_factory=lambda: model, client_factory=FredSession)
        client = self.setup_client(audit_executor=execute)
        client.post(API + "/session").raise_for_status()
        payload = {**PLAN, **FEATURE, "dimensions": ["availability", "revision", "model_impact"],
                   "features": [{**FEATURE["features"][0], "comparison_vintage": str(MAY)}],
                   "remediation": {"include_remediation_recommendations": True}}
        response = submit(client, payload)
        self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["run_id"]
        _, ids, events = stream(client, run_id)
        dispatch = next(row for row in events if row["event"] == "specialists_dispatched")
        self.assertEqual(set(dispatch["roles"]), {"availability", "revision"})
        self.assertTrue(dispatch["parallel_requested"])
        self.assertEqual({row["role"] for row in events if row["event"] == "specialist_started"},
                         {"availability", "revision", "model_impact"})
        self.assertIn("tool_completed", {row["event"] for row in events})
        self.assertEqual(stream(client, run_id, ids[-2])[1], ids[-1:])
        self.assertEqual(stream(client, run_id, ids[-1])[1], [])

    def test_provided_predictions_and_matched_comparisons_keep_arrays_private(self):
        for case in ("M05", "M07"):
            with self.subTest(case=case):
                model = Backend([call("run_model_impact_analyst", topic="overall"), finish])
                client = self.setup_client(audit_executor=lambda audit, publish:
                                           execute_audit(audit, publish, model_factory=lambda: model))
                client.post(API + "/session").raise_for_status()
                run_id = submit(client, CASES[case]["request"]).json()["run_id"]
                stream(client, run_id)
                response = client.get(f"{API}/audits/{run_id}/report")
                self.assertEqual(response.status_code, 200)
                model_report = response.json()["model_evaluation"]
                self.assertEqual(model_report["status"], "metrics_computed" if case == "M05" else "model_outputs_compared")
                self.assertEqual(model_report["sample_size"], 3)
                self.assertNotIn('"y_true":', response.text)
                self.assertNotIn('"y_pred":', response.text)

    def test_deduplicates_running_requests_and_isolates_report_access(self):
        begun, release = Event(), Event()
        def execute(_request, publish):
            publish({"event": "tool_started", "at": STAMP, "role": "lead", "tool": "safe",
                     "arguments": {"private_key": "not-for-browser"}, "prompt": "not-for-browser"})
            begun.set()
            release.wait(timeout=3)
            return {"status": "partially_completed", "summary": "fixture"}
        client = self.setup_client(audit_executor=execute, concurrency=1)
        app = client.app
        client.post(API + "/session").raise_for_status()
        key = uuid4().hex
        run_id = submit(client, PLAN, key).json()["run_id"]
        self.assertTrue(begun.wait(timeout=2))
        self.assertEqual(submit(client, PLAN, key).json()["run_id"], run_id)
        self.assertEqual(submit(client, FEATURE, key).status_code, 409)
        self.assertEqual(submit(client, PLAN).status_code, 503)
        visitor = TestClient(app)
        for suffix in ("", "/events", "/report"):
            response = visitor.get(f"{API}/audits/{run_id}{suffix}")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["error"]["code"], "session_required")
        visitor.post(API + "/session").raise_for_status()
        for suffix in ("", "/events", "/report"):
            self.assertEqual(visitor.get(f"{API}/audits/{run_id}{suffix}").status_code, 404)
        self.assertEqual(client.get(f"{API}/audits/{run_id}/report").status_code, 409)
        release.set()
        response, _, entries = stream(client, run_id)
        self.assertNotIn("not-for-browser", response.text)
        self.assertEqual(entries[-1]["status"], "partial")
        self.assertEqual(client.get(f"{API}/audits/{run_id}/report").json()["summary"], "fixture")

    def test_generic_errors_and_no_credentials_in_reports(self):
        secret = "fixture-credential"
        with patch.dict("os.environ", {"FRED_API_KEY": secret}):
            safe = public_report({"message": f"Reference {secret}", "y_pred": [1], "url": "https://example.invalid/?api_key=hidden"})
        self.assertNotIn(secret, json.dumps(safe))
        self.assertNotIn("hidden", json.dumps(safe))
        self.assertNotIn("y_pred", safe)
        client = self.setup_client(fred_factory=Mock(side_effect=RuntimeError(secret)),
                                   audit_executor=Mock(side_effect=RuntimeError(secret)))
        failed = client.get(API + "/indicators/catalog")
        self.assertEqual(failed.status_code, 500)
        self.assertNotIn(secret, failed.text)
        client.post(API + "/session").raise_for_status()
        run_id = submit(client, PLAN).json()["run_id"]
        response, _, events = stream(client, run_id)
        self.assertNotIn(secret, response.text)
        self.assertEqual(events[-1]["event"], "run_failed")

    def test_frozen_experiment_routes_match_saved_scores_and_protocol(self):
        client = self.setup_client()
        bodies = {part: client.get(API + "/experiments/" + part).json() for part in (
            "overview", "historical", "remediation", "out-of-time", "provenance")}
        self.assertEqual(bodies["historical"]["sample_size"], 19)
        self.assertEqual(bodies["out-of-time"]["sample_size"], 3)
        self.assertEqual(bodies["out-of-time"]["status"], "partial_evaluation")
        self.assertEqual(bodies["provenance"]["protocol_sha256"], PROTOCOL_HASH)
        self.assertEqual(bodies["overview"]["baseline"]["evaluation_cutoffs"], 19)
        self.assertTrue(bodies["remediation"]["limitations"])
