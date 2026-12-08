"""Offline checks for conversational scope, validation and continuation."""

from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient

from app.http_api.conversations import ResearchTurn, execute_conversation
from app.http_api.main import API, create_app
from test_http_api import stream
from test_orchestrator import Backend, FredSession, call

GDP = "A191RL1Q225SBEA"
FEATURE = {"name": "Real GDP growth", "series_id": GDP, "observation_start": "2024-01-01"}
GDP_QUESTION = "Was A191RL1Q225SBEA for 2024 Q1 available?"
MODEL = {"prediction_task": "regression", "target_type": "continuous", "model_type": "XGBoost Regressor"}
SCOPE = {"dimensions": ["availability"], "features": [FEATURE]}
CUTOFF = {"forecast_cutoff": "2024-05-01"}


def plan(configuration, clarification=None):
    return call("resolve_research_scope", configuration=configuration,
                **({"clarification": clarification} if clarification else {}))


class ConversationTests(TestCase):
    def execute(self, message, configuration, *, parent=None, clarification=None, outputs=()):
        backend = Backend([plan(configuration, clarification)])
        turn = ResearchTurn(message, prediction_outputs=list(outputs))
        if parent:
            turn.resume(parent, "clarification_required")
        events = []
        report = execute_conversation(turn, events.append, model_factory=lambda: backend, client_factory=FredSession)
        return report, turn, backend.starts, events

    def test_c01_complete_gdp_and_c02_cutoff_continuation_use_one_lead_plan_per_turn(self):
        report, _, starts, events = self.execute(GDP_QUESTION + " Cutoff 2024-05-01.", dict(SCOPE, **CUTOFF, dimensions=["availability", "revision"], evaluation_mode="evaluation_plan", schedule={},
                    features=[{"series_id": GDP, "observation_start": "2024-01-01"}]))
        self.assertEqual(report["status"], "completed")
        self.assertEqual(starts, ["Lead Agent", "Availability Auditor"])
        self.assertNotIn("evaluation_mode", report["conversation"]["configuration"])
        self.assertEqual(report["configuration"]["feature_inputs"][0]["series_id"], GDP)
        self.assertIn("lead_review", [event["event"] for event in events])
        report, first, starts, _ = self.execute(GDP_QUESTION, SCOPE)
        self.assertEqual(report["conversation"]["question"]["field"], "forecast_cutoff")
        self.assertEqual(starts, ["Lead Agent"])
        report, _, starts, _ = self.execute("The forecast cutoff is 2024-05-01.", CUTOFF, parent=first)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["forecast_cutoff"], "2024-05-01")
        self.assertEqual(starts, ["Lead Agent", "Availability Auditor"])

    def test_c03_ambiguous_gdp_requires_disambiguation_without_dispatch(self):
        report, _, starts, _ = self.execute("Was GDP for 2024 Q1 known at cutoff 2024-05-01?",
                                           {**CUTOFF, "dimensions": ["availability"], "features": [{"name": "GDP", "observation_start": "2024-01-01"}]})
        self.assertEqual(report["conversation"]["question"]["field"], "series_id")
        self.assertEqual(starts, ["Lead Agent"])

    def test_c04_integrated_custom_planning_and_c07_missing_predictions(self):
        scope = {**SCOPE, **CUTOFF, "dimensions": ["availability", "revision", "model_impact"],
                 "model_specification": MODEL, "evaluation_mode": "evaluation_plan",
                 "evaluation_configuration": {"primary_metric": "RMSE", "secondary_metrics": ["Mean absolute error"]},
                 "remediation": {"include_remediation_recommendations": True}}
        message = GDP_QUESTION + " Cutoff 2024-05-01. Check revisions and plan an XGBoost regression evaluation using RMSE with remediation."
        report, _, starts, events = self.execute(message, scope)
        self.assertEqual(set(starts), {"Lead Agent", "Availability Auditor", "Revision Auditor", "Model Impact Analyst"})
        self.assertEqual(report["model_evaluation"]["status"], "evaluation_planned")
        self.assertEqual(report["model_evaluation"]["metrics"], [])
        self.assertEqual(report["conversation"]["configuration"]["evaluation_configuration"]["secondary_metrics"], ["mae"])
        routing = report["execution"]["routing"]
        self.assertTrue(routing[0]["parallel_requested"])
        order = [event["event"] for event in events]
        self.assertLess(order.index("lead_review"), order.index("specialists_dispatched", order.index("specialists_dispatched") + 1))
        report, _, starts, _ = self.execute(message.replace("plan an", "compute metrics for an"),
                                           dict(scope, evaluation_mode="provided_predictions"))
        self.assertEqual(report["conversation"]["question"]["field"], "predictions")
        self.assertIsNone(report["model_evaluation"])
        self.assertEqual(starts, ["Lead Agent"])

    def test_c05_standalone_metrics_and_positive_class(self):
        scope = {"dimensions": ["model_impact"], "model_specification": MODEL, "evaluation_mode": "provided_predictions",
                 "evaluation_configuration": {"primary_metric": "rmse"}}
        report, _, _, _ = self.execute("Compute RMSE for an XGBoost Regressor from my outputs.", scope,
                                       outputs=[{"y_true": [1, 2, 3], "y_pred": [1, 2, 4]}])
        self.assertEqual(report["execution"]["fred_http_requests"], 0)
        self.assertEqual(report["model_evaluation"]["status"], "metrics_computed")
        self.assertNotIn("prediction_outputs", report["conversation"]["configuration"])
        scope.update(model_specification={"prediction_task": "classification", "classification_subtype": "binary"},
                     evaluation_configuration={"primary_metric": "roc_auc"})
        report, _, starts, _ = self.execute("Compute binary ROC AUC from my outputs.", scope,
                                            outputs=[{"y_true": ["up", "down"], "y_score": [0.9, 0.1]}])
        self.assertEqual(report["conversation"]["question"]["field"], "positive_label")
        self.assertEqual(starts, ["Lead Agent"])

    def test_c06_explicit_correction_preserves_other_fields(self):
        _, parent, _, _ = self.execute(GDP_QUESTION + " Cutoff 2024-05-01.", dict(SCOPE, **CUTOFF))
        report, _, starts, _ = self.execute("Use 2024-05-02.", {"forecast_cutoff": "2024-05-02"}, parent=parent)
        self.assertEqual(report["conversation"]["question"]["field"], "confirmation")
        self.assertEqual(starts, ["Lead Agent"])
        report, _, _, _ = self.execute("Correction: forecast cutoff is 2024-05-02.", {"forecast_cutoff": "2024-05-02"}, parent=parent)
        self.assertEqual(report["forecast_cutoff"], "2024-05-02")
        self.assertEqual(report["configuration"]["feature_inputs"][0]["series_id"], GDP)

    def test_c09_session_isolation_idempotency_and_turn_bound(self):
        def executor(turn, publish):
            turn.objective = turn.objective or turn.message
            return {"status": "clarification_required", "features": [], "evidence_ids": [], "configuration": {}}

        with TestClient(create_app(conversation_executor=executor)) as client:
            route = API + "/audits/conversation"
            body = {"message": GDP_QUESTION}
            key = uuid4().hex
            self.assertEqual(client.post(route, json=body, headers={"Idempotency-Key": key}).status_code, 401)
            client.post(API + "/session").raise_for_status()
            run = client.post(route, json=body, headers={"Idempotency-Key": key}).json()["run_id"]
            stream(client, run)
            self.assertEqual(client.post(route, json=body, headers={"Idempotency-Key": key}).json()["run_id"], run)
            other = TestClient(client.app)
            other.post(API + "/session").raise_for_status()
            self.assertEqual(other.post(route, json={**body, "previous_run_id": run},
                                        headers={"Idempotency-Key": uuid4().hex}).status_code, 404)
            for _ in range(3):
                previous = run
                response = client.post(route, json={**body, "previous_run_id": previous}, headers={"Idempotency-Key": uuid4().hex})
                self.assertEqual(response.status_code, 202)
                run = response.json()["run_id"]
                response, ids, events = stream(client, run)
                self.assertEqual(events[-1]["event"], "report_available")
                self.assertEqual(stream(client, run, ids[-1])[1], [])
                self.assertEqual(client.post(route, json={**body, "previous_run_id": previous},
                                            headers={"Idempotency-Key": uuid4().hex}).status_code, 409)
            exhausted = client.post(route, json={**body, "previous_run_id": run}, headers={"Idempotency-Key": uuid4().hex})
            self.assertIn("conversation_limit", exhausted.text)

    def test_recovery_creates_one_new_run_and_keeps_validated_scope(self):
        observed = []

        def executor(turn, _publish):
            observed.append((turn.message, turn.objective, turn.scope, turn.retry))
            turn.objective = turn.objective or turn.message
            turn.scope = dict(SCOPE, **CUTOFF)
            turn.scope_verified = True
            return {"status": "completed" if turn.retry else "execution_failed",
                    "limitations": [] if turn.retry else ["Vertex AI HTTP 504 DEADLINE_EXCEEDED."],
                    "configuration": {"validation_status": "verified"}}

        with TestClient(create_app(conversation_executor=executor)) as client:
            route = API + "/audits/conversation"
            client.post(API + "/session").raise_for_status()
            first = client.post(route, json={"message": GDP_QUESTION}, headers={"Idempotency-Key": uuid4().hex}).json()["run_id"]
            stream(client, first)
            first_report = client.get(API + "/audits/" + first + "/report").json()
            self.assertEqual(first_report["execution_issue"], "provider_timeout")
            self.assertEqual(first_report["configuration"]["validation_status"], "verified")
            payload = {"message": "Retry investigation.", "previous_run_id": first, "retry": True}
            key = uuid4().hex
            retried = client.post(route, json=payload, headers={"Idempotency-Key": key}).json()["run_id"]
            self.assertNotEqual(retried, first)
            stream(client, retried)
            self.assertEqual(client.post(route, json=payload, headers={"Idempotency-Key": key}).json()["run_id"], retried)
            self.assertEqual(client.post(route, json=payload, headers={"Idempotency-Key": uuid4().hex}).status_code, 409)
            self.assertEqual(observed, [(GDP_QUESTION, "", {}, False), (GDP_QUESTION, GDP_QUESTION, dict(SCOPE, **CUTOFF), True)])

    def test_verified_retry_routes_without_an_extra_lead_planning_call(self):
        parent = ResearchTurn(GDP_QUESTION, objective=GDP_QUESTION, scope=dict(SCOPE, **CUTOFF), scope_verified=True)
        retry = ResearchTurn("Retry investigation.", retry=True)
        retry.resume(parent, "failed")
        backend = Backend([])
        report = execute_conversation(retry, lambda _: None, model_factory=lambda: backend, client_factory=FredSession)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(backend.starts, ["Availability Auditor"])
