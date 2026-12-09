"""Offline dynamic routing, run budgets, and actual parallel execution."""

import threading
import unittest
from dataclasses import replace
from datetime import date

from app.agents.context import ExecutionBudget, LeadRequest
from app.agents.lead_agent import run_audit
from app.agents.runtime import ModelCall, ModelError, ModelTurn
from app.audit.schemas import AuditRequest, FeatureAuditSpec
from test_audit_tools import DAY, GDP, MAY, batch, fred_fixture
from app.data.schemas import QueryMode


def call(name, **args):
    return ModelCall(name, args)


class Session:
    def __init__(self, steps, collect=False):
        self.steps = iter(steps)
        self.ids = []
        self.collect = collect

    def next_turn(self, feedback):
        for _, payload in feedback:
            if self.collect and "evidence_id" in payload:
                self.ids.append(payload["evidence_id"])
            for result in payload.get("specialists", []):
                self.ids.extend(next(iter(finding["evidence_ids"])) for finding in result["findings"])
        step = next(self.steps)
        if isinstance(step, Exception):
            raise step
        value = step(self, feedback) if callable(step) else step
        return ModelTurn(value if isinstance(value, tuple) else (value,), {"total_tokens": 12})


def specialist_submit(session, feedback):
    return call("submit_findings", findings=[{"evidence_id": payload["details"]["primary_evidence_id"],
                                            "risk_status": payload["finding"]["risk_status"]} for _, payload in feedback])


class Backend:
    model = "offline-mock"

    def __init__(self, steps, *, barrier=None, fail=None):
        self.steps, self.barrier, self.fail = steps, barrier, fail
        self.starts = []
        self.lock = threading.Lock()

    def start(self, instruction, context, declarations):
        name = next((name for name in ("Availability Auditor", "Revision Auditor", "Model Impact Analyst")
                     if f"You are the ChronoGuard {name}" in instruction), "Lead Agent")
        with self.lock:
            self.starts.append(name)
        if name == "Lead Agent":
            return Session(self.steps)
        if self.barrier and name in ("Availability Auditor", "Revision Auditor"):
            self.barrier.wait(timeout=3)
        if name == self.fail:
            raise ModelError("Mock specialist failure.")
        if name == "Model Impact Analyst":
            if "required_tools" not in context:
                cite = next((key for key, row in context["findings"].items() if "risk" in row), None)
                candidate = next(iter(context["candidates"]), None)
                action = {"candidate": candidate, "why": "This would preserve the available historical information.",
                          "tradeoff": "Earlier inputs could respond more slowly.", "test": "Use chronologically matched forecasts."}
                return Session([call("submit_impact", implications=[{"findings": [cite] if cite else [],
                                "mechanism": "Timing could affect the inputs and fitted coefficients or tree splits used in prediction."}],
                                interventions=[action] if candidate else [])])
            return Session([*(call(name) for name in context["required_tools"]),
                            lambda session, _: call("submit_impact", evidence_ids=session.ids)], collect=True)
        spec = context["features"][0]
        tool = ("inspect_demo" if spec["demo_version"] else "inspect_availability" if name == "Availability Auditor" else
                "verify_reported_usage" if spec["usage"] == "reported" else "compare_versions")
        return Session([tuple(call(tool, feature_index=index) for index in range(len(context["features"]))), specialist_submit])


class FredSession:
    def __init__(self):
        fixture = fred_fixture()
        self.get_as_of_observations = fixture.get_as_of_observations
        self.get_initial_releases = fixture.get_initial_releases
        self.get_latest_observations = fixture.get_latest_observations
        self.request_count = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_series_metadata(self, series_id):
        self.request_count += 1
        return batch(QueryMode.METADATA, []).metadata


def finish(session, _):
    return call("submit_report", evidence_ids=session.ids, clarification_fields=[])


def scope(*dimensions):
    return call("set_scope", mode="custom", cutoff=str(MAY), dimensions=list(dimensions),
                features=[{"name": "Real GDP growth", "series_id": GDP, "observation_start": str(DAY)}])


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.clients = []

    def client(self):
        client = FredSession()
        self.clients.append(client)
        return client

    def route(self, dimensions, route, **options):
        request = LeadRequest("Audit real GDP growth in Q1 2024 at the May 1, 2024 forecast cutoff.",
                              AuditRequest(MAY, (FeatureAuditSpec("Real GDP growth", GDP, DAY),)), dimensions)
        backend = Backend([scope(*dimensions), call("get_series_metadata", feature_index=0),
                           call(route, feature_indices=[0], focus="general"), finish], **options)
        return run_audit(request, backend, client_factory=self.client), backend

    def test_availability_only_leaves_revision_unassessed(self):
        result, backend = self.route(("availability",), "run_availability_auditor")
        self.assertEqual(backend.starts, ["Lead Agent", "Availability Auditor"])
        self.assertEqual(result.report.features[0]["feature_eligibility"], "eligible_for_examined_dates")
        self.assertEqual(result.report.features[0]["revision_exposure"], "not_assessed")
        self.assertEqual(result.report.resolved_indicators[0]["usage"], "proposed")

    def test_revision_only_routes_only_to_revision(self):
        result, backend = self.route(("revision",), "run_revision_auditor")
        self.assertEqual(backend.starts, ["Lead Agent", "Revision Auditor"])
        self.assertEqual(result.report.status, "completed")
        self.assertEqual(result.report.features[0]["actual_leakage_status"], "POTENTIAL_RISK")

    def test_combined_workers_overlap_and_have_separate_clients(self):
        result, backend = self.route(("availability", "revision"), "run_parallel_audit", barrier=threading.Barrier(2))
        self.assertEqual(set(backend.starts), {"Lead Agent", "Availability Auditor", "Revision Auditor"})
        first, second = result.context.specialists
        self.assertLess(max(first.started_at, second.started_at), min(first.finished_at, second.finished_at))
        self.assertEqual(len({id(client) for client in self.clients}), 3)
        self.assertEqual(result.report.features[0]["feature_eligibility"], "eligible_for_examined_dates")
        self.assertEqual(result.report.features[0]["actual_leakage_status"], "POTENTIAL_RISK")
        self.assertEqual(set(result.context.evidence), set(result.context.attribution))

    def test_partial_failure_preserves_completed_specialist(self):
        result, _ = self.route(("availability", "revision"), "run_parallel_audit", fail="Revision Auditor")
        self.assertEqual(result.report.status, "partially_completed")
        self.assertTrue(result.report.features[0]["availability_findings"])
        self.assertFalse(result.report.features[0]["revision_findings"])
        self.assertIn("Mock specialist failure.", result.report.limitations)

    def test_impact_only_skips_fred_and_both_auditors(self):
        text = "Compare model performance for the saved ChronoGuard demo."
        backend = Backend([call("set_scope", mode="demo", dimensions=["model_impact"], impact_topic="overall"),
                           call("run_model_impact_analyst", topic="overall"), finish])
        result = run_audit(text, backend, client_factory=self.client)
        self.assertEqual(backend.starts, ["Lead Agent", "Model Impact Analyst"])
        self.assertEqual(result.report.status, "completed")
        self.assertEqual(len(result.report.model_impact), 2)
        self.assertFalse(self.clients)

    def test_incomplete_request_clarifies_without_specialists(self):
        backend = Backend([call("submit_report", evidence_ids=[], clarification_fields=["forecast_cutoff", "economic_measurement"])])
        events = []
        result = run_audit("Can I use GDP in my model?", backend, client_factory=self.client, on_progress=events.append)
        self.assertEqual(result.report.status, "clarification_required")
        self.assertEqual(len(result.report.clarification), 2)
        self.assertIsNone(result.report.forecast_cutoff)
        self.assertFalse(self.clients)
        self.assertEqual([event["event"] for event in events], ["run_started", "run_finished"])

    def test_run_budget_rejects_before_invoking_both_agents(self):
        steps = [scope("availability", "revision"), call("get_series_metadata", feature_index=0),
                 call("run_parallel_audit", feature_indices=[0], focus="general")]
        backend = Backend(steps)
        result = run_audit(LeadRequest("Audit publication availability and revision of real GDP growth for Q1 2024 at the May 1, 2024 forecast cutoff."),
                           backend, client_factory=self.client, budget=ExecutionBudget(specialist_invocations=1, corrections=0))
        self.assertEqual(backend.starts, ["Lead Agent"])
        self.assertEqual(result.report.status, "execution_failed")
        self.assertTrue(any("budget" in issue for issue in result.context.errors))

    def test_custom_model_cannot_inherit_demo_performance(self):
        backend = Backend([call("set_scope", mode="custom", dimensions=["model_impact"], features=[]),
                           call("submit_report", evidence_ids=[], clarification_fields=["impact_scope"])])
        result = run_audit("Estimate model impact on my forecasting model.", backend, client_factory=self.client)
        self.assertEqual(result.report.status, "clarification_required")
        self.assertFalse(result.report.model_impact)
        self.assertEqual(backend.starts, ["Lead Agent"])

    def test_full_demo_requires_reviewing_parallel_results_before_impact(self):
        backend = Backend([call("set_scope", mode="demo", dimensions=["availability", "revision", "model_impact"]),
                           call("run_model_impact_analyst", topic="overall"),
                           call("run_parallel_audit", feature_indices=[0, 1, 2, 3], focus="general"),
                           call("run_model_impact_analyst", topic="overall"), finish], barrier=threading.Barrier(2))
        result = run_audit("Run the complete ChronoGuard demo and compare model performance.", backend, client_factory=self.client)
        self.assertEqual(result.report.status, "completed")
        self.assertEqual([route["roles"] for route in result.context.routes], [["availability", "revision"], ["model_impact"]])
        self.assertIn("Review availability and revision", result.context.errors[0])
        self.assertEqual(len(result.report.features), 4)
        self.assertTrue(result.report.features[0]["recommended_eligible_alternatives"])

    def test_ambiguous_search_presents_options_without_delegation(self):
        class AmbiguousFred(FredSession):
            metadata = batch(QueryMode.METADATA, []).metadata

            def search_series(self, query, limit):
                self.request_count += 1
                return tuple(replace(self.metadata, title=f"Payroll Employment Measure {suffix}", series_id=f"PAY{suffix}")
                             for suffix in ("A", "B"))

            def get_series_metadata(self, series_id):
                return next(row for row in self.search_series("", 5) if row.series_id == series_id)

        backend = Backend([call("search_series", query="payroll employment"),
                           call("set_scope", mode="custom", cutoff=str(MAY), dimensions=["availability"],
                                features=[{"name": "Payroll Employment", "series_id": "PAYA", "observation_start": "2024-03-01"}]),
                           call("get_series_metadata", feature_index=0),
                           call("submit_report", evidence_ids=[], clarification_fields=["series_selection"])])
        result = run_audit("Audit the availability of payroll employment for March 1, 2024 at the May 1, 2024 forecast cutoff.",
                           backend, client_factory=AmbiguousFred)
        self.assertEqual(result.report.status, "clarification_required")
        self.assertEqual({row["series_id"] for row in result.report.series_options}, {"PAYA", "PAYB"})
        self.assertEqual(backend.starts, ["Lead Agent"])

    def test_fabricated_final_evidence_rejected(self):
        backend = Backend([call("submit_report", evidence_ids=["invented"], clarification_fields=["forecast_cutoff"])])
        result = run_audit("Can I use GDP?", backend, budget=ExecutionBudget(corrections=0))
        self.assertEqual(result.report.status, "execution_failed")
        self.assertFalse(result.report.evidence_ids)


if __name__ == "__main__":
    unittest.main()
