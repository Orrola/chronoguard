"""Exercise conversational model inference with guarded, targeted clarification."""

from unittest import TestCase

from app.http_api.conversations import ResearchTurn, execute_conversation
from test_conversation import plan
from test_model_task_contract import NoAnalysisBackend, SINGLE_MODEL_REQUEST
from test_orchestrator import Backend, FredSession


RANDOM_FOREST = ("I am developing a random forest model to estimate next-month inflation. "
                 "Please design an evaluation strategy using RMSE and MAE.")
SCOPE = {"dimensions": ["model_impact"], "evaluation_mode": "evaluation_plan"}


class SemanticClarificationTests(TestCase):
    def execute(self, text, scope=SCOPE, *, parent=None, proposal=None, planner=True):
        backend = Backend([plan(scope, proposal)] if planner else [])
        turn = ResearchTurn(text)
        if parent:
            turn.resume(parent, "clarification_required" if parent.last_question else "completed")
        result = execute_conversation(turn, lambda _: None, model_factory=lambda: backend, client_factory=FredSession)
        return result, turn, backend.starts

    def test_missing_regression_extraction_does_not_interrupt_the_original_integrated_request(self):
        scope = {**SCOPE, "dimensions": ["availability", "model_impact"],
                 "features": [{"name": "Real GDP growth", "series_id": "A191RL1Q225SBEA"}]}
        report, turn, roles = self.execute(SINGLE_MODEL_REQUEST, scope, proposal="model_specification")
        self.assertEqual(roles, ["Lead Agent", "Availability Auditor", "Model Impact Analyst"])
        self.assertIsNone(report["conversation"]["question"])
        model = turn.scope["model_specification"]
        self.assertEqual(model["prediction_task"], "regression")
        self.assertEqual(model["prediction_target"], "next-quarter Treasury yields")
        self.assertEqual(model["forecast_horizon"], "next-quarter")
        self.assertEqual(turn.scope["features"][0]["observation_start"], "2024-01-01")
        self.assertEqual(report["model_evaluation"]["status"], "evaluation_planned")
        self.assertFalse(report["model_evaluation"]["metrics"])
        self.assertEqual(report["task_contract"]["model_field_sources"]["prediction_task"], "inferred")
        self.assertEqual(report["task_contract"]["model_field_sources"]["prediction_target"], "explicit")

    def test_inference_generalizes_without_rewriting_explicit_task_or_adding_fred(self):
        cases = (
            (RANDOM_FOREST, "regression", "next-month inflation", "next-month", None),
            ("I use Ridge to project rental prices two months ahead. Plan an evaluation using MAE.",
             "regression", "rental prices two months ahead", "two months ahead", None),
            ("Build an evaluation plan for my logistic regression model predicting whether a borrower will default, using ROC-AUC.",
             "classification", "whether a borrower will default", None, "binary"),
            ("I need Random Forest to predict the probability of customer churn. Design an evaluation plan using log loss.",
             "classification", "the probability of customer churn", None, "binary"),
            ("I use LambdaMART to rank investment opportunities. Plan an evaluation using NDCG@K.",
             "ranking", "investment opportunities", None, None),
        )
        for text, task, target, horizon, subtype in cases:
            with self.subTest(task=task, target=target):
                result, turn, roles = self.execute(text)
                self.assertEqual(roles, ["Lead Agent", "Model Impact Analyst"])
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["execution"]["fred_http_requests"], 0)
                self.assertEqual(result["model_evaluation"]["status"], "evaluation_planned")
                model = turn.scope["model_specification"]
                self.assertEqual((model["prediction_task"], model["prediction_target"], model.get("forecast_horizon"),
                                  model.get("classification_subtype")), (task, target, horizon, subtype))
                self.assertFalse(result["model_evaluation"]["metrics"])
        explicit, _, _ = self.execute("Plan an XGBoost regression evaluation for next-quarter Treasury yields using RMSE.")
        self.assertEqual(explicit["task_contract"]["model_field_sources"]["prediction_task"], "explicit")
        self.assertNotIn("prediction_task", explicit["conversation"]["model_inferences"])

    def test_standalone_target_does_not_turn_into_a_historical_indicator_question(self):
        proposal = {**SCOPE, "dimensions": ["availability", "model_impact"], "features": [{"name": "Inflation"}]}
        report, _, roles = self.execute(RANDOM_FOREST, proposal, proposal="series_id")
        self.assertEqual(roles, ["Lead Agent", "Model Impact Analyst"])
        self.assertEqual(report["execution"]["fred_http_requests"], 0)
        self.assertEqual(report["conversation"]["configuration"]["dimensions"], ["model_impact"])
        self.assertIsNone(report["conversation"]["question"])

    def test_failed_standalone_model_analysis_preserves_the_deterministic_plan_as_partial(self):
        backend = NoAnalysisBackend([plan(SCOPE)])
        result = execute_conversation(ResearchTurn(RANDOM_FOREST), lambda _: None,
                                      model_factory=lambda: backend, client_factory=FredSession)
        self.assertEqual(result["status"], "partially_completed")
        self.assertEqual(result["model_evaluation"]["status"], "evaluation_planned")
        self.assertEqual(result["model_analysis"]["status"], "rule_based_fallback")
        self.assertEqual(result["task_contract"]["unresolved"]["model_impact"], "failed")

    def test_incompatible_metric_asks_only_for_a_metric_and_applies_the_answer(self):
        result, parent, roles = self.execute("Plan a regression evaluation for next-month inflation using ROC-AUC.")
        self.assertEqual(roles, ["Lead Agent"])
        self.assertEqual(result["conversation"]["question"]["field"], "metrics")
        done, turn, roles = self.execute("Use MAE.", {}, parent=parent)
        self.assertEqual(roles, ["Lead Agent", "Model Impact Analyst"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(turn.scope["model_specification"]["prediction_target"], "next-month inflation")
        self.assertEqual(turn.scope["evaluation_configuration"]["primary_metric"], "mae")

    def test_unknown_objectives_are_not_resolved_using_metrics_alone(self):
        text = "Evaluate my XGBoost model using RMSE."
        guess = {**SCOPE, "model_specification": {"prediction_task": "regression"}}
        result, parent, roles = self.execute(text, guess)
        self.assertEqual(roles, ["Lead Agent"])
        self.assertEqual(result["conversation"]["question"]["field"], "model_specification")
        replay, _, roles = self.execute("Yes.", parent=parent, planner=False)
        self.assertEqual(roles, [])
        self.assertEqual(replay["conversation"]["question"], result["conversation"]["question"])
        self.assertIsNone(replay["conversation"]["configuration"]["model_specification"].get("prediction_task"))

    def test_affirmation_can_complete_an_explicit_confirmation_without_another_extraction(self):
        result, parent, roles = self.execute("Plan an evaluation for customer risk using RMSE.",
                 {**SCOPE, "model_specification": {"model_type": "XGBoost", "prediction_task": "regression"}})
        self.assertEqual(roles, ["Lead Agent"])
        question = result["conversation"]["question"]
        self.assertEqual(question["field"], "confirm_model_task")
        self.assertIn("regression to predict customer risk?", question["text"])
        done, turn, roles = self.execute("Yes, that's correct.", parent=parent, planner=False)
        self.assertEqual(roles, ["Model Impact Analyst"])
        self.assertIsNone(done["conversation"]["question"])
        self.assertEqual(done["task_contract"]["model_field_sources"]["prediction_task"], "confirmed")
        self.assertEqual(turn.scope["model_specification"]["prediction_target"], "customer risk")
        self.assertEqual(turn.scope["evaluation_configuration"]["primary_metric"], "rmse")

    def test_user_correction_supersedes_inferred_scope_and_keeps_the_metric_plan(self):
        _, parent, _ = self.execute(RANDOM_FOREST)
        result, turn, roles = self.execute("Correction: estimate next-quarter consumer prices.", {}, parent=parent)
        self.assertEqual(roles, ["Lead Agent", "Model Impact Analyst"])
        self.assertEqual(result["status"], "completed")
        spec = turn.scope["model_specification"]
        self.assertEqual((spec["model_type"], spec["prediction_target"], spec["forecast_horizon"]),
                         ("Random Forest", "next-quarter consumer prices", "next-quarter"))
        self.assertEqual(turn.scope["evaluation_configuration"]["secondary_metrics"], ["mae"])

    def test_actual_metric_computation_requires_prediction_outputs(self):
        report, _, roles = self.execute("I use XGBoost to forecast next-month sales. Compute RMSE for my model.",
                                        {"dimensions": ["model_impact"]})
        self.assertEqual(roles, ["Lead Agent"])
        self.assertEqual(report["conversation"]["question"]["field"], "predictions")
        self.assertEqual(report["conversation"]["configuration"]["model_specification"]["prediction_task"], "regression")
