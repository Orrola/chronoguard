"""Check binary-result privacy and the run registry's replay bounds."""

from concurrent.futures import Future
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.http_api.main import API, create_app
from app.http_api.runs import RunRegistry, RunRejected
from app.http_api.services import execute_audit
from test_audit_tools import STAMP
from test_http_api import stream, submit
from test_model_evaluation_integration import CASES
from test_orchestrator import Backend, call, finish


class ReleaseApiTests(TestCase):
    def test_binary_metrics_through_the_http_report_and_private_array_filter(self):
        model = Backend([call("run_model_impact_analyst", topic="overall"), finish])
        app = create_app(audit_executor=lambda audit, publish:
                         execute_audit(audit, publish, model_factory=lambda: model))
        with TestClient(app) as client:
            client.post(API + "/session").raise_for_status()
            response = submit(client, CASES["M06"]["request"])
            self.assertEqual(response.status_code, 202)
            run_id = response.json()["run_id"]
            events, _, _ = stream(client, run_id)
            report = client.get(f"{API}/audits/{run_id}/report")
        report.raise_for_status()
        result = report.json()["model_evaluation"]
        self.assertEqual((result["status"], result["sample_size"]), ("metrics_computed", 4))
        metrics = {metric["metric_id"]: metric["value"] for metric in result["metrics"]}
        self.assertAlmostEqual(metrics["roc_auc"], 0.75)
        self.assertAlmostEqual(metrics["brier_score"], 0.205)
        for name in ("y_true", "y_pred", "y_score", "y_probability"):
            self.assertNotIn(f'"{name}":', events.text)
            self.assertNotIn(f'"{name}":', report.text)

    def test_bounded_event_replay_and_completed_run_expiry(self):
        def execute(_request, publish):
            for _ in range(300):
                publish({"event": "tool_started", "at": STAMP, "role": "lead", "tool": "fixture",
                         "private_predictions": ["sensitive_fixture"]})
            return {"status": "completed"}

        registry = RunRegistry(execute, retention=900, capacity=1)
        self.addCleanup(registry.pool.shutdown)

        def run_synchronously(target, *args):
            # The registry lock is held during submission, so finish after it releases the lock.
            scheduled.set_result((target, args))
            return scheduled

        scheduled = Future()
        with patch("app.http_api.runs.monotonic", return_value=100) as clock, \
                patch.object(registry.pool, "submit", side_effect=run_synchronously):
            first = registry.submit("owner", "first", {}, None)
            target, args = scheduled.result()
            target(*args)
            run = registry.lookup("owner", first["run_id"])
            replay, terminal = registry.replay(run, 0)
            self.assertTrue(terminal)
            self.assertEqual([sequence for sequence, _ in replay], list(range(46, 302)))
            self.assertEqual(replay[-1][1]["event"], "report_available")
            self.assertEqual(registry.replay(run, 299)[0], replay[-2:])
            self.assertNotIn("private_predictions", replay[0][1])
            with self.assertRaises(RunRejected) as full:
                registry.submit("owner", "second", {}, None)
            self.assertEqual(full.exception.code, "audit_capacity")
            clock.return_value = 999
            self.assertIs(registry.lookup("owner", run.id), run)
            clock.return_value = 1000
            with self.assertRaises(RunRejected) as expired:
                registry.lookup("owner", run.id)
            self.assertEqual(expired.exception.status, 404)
            self.assertEqual(registry.keys, {})
