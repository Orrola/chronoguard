"""Agent routing, evidence, and saved OLS regression for model-aware evaluation."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.lead_agent import run_audit
from app.audit.model_impact_tools import ModelImpactTools
from app.audit.schemas import json_data
from app.backend import request_from_json, run_structured_audit
from app.modeling.model_specification import EvaluationConfiguration
from evals.model_evaluation_evaluator import assess
from test_orchestrator import Backend, FredSession, call, finish


CASES = {row["id"]: row for row in json.loads((Path(__file__).resolve().parents[1]
                                             / "evals" / "model_evaluation_cases.json").read_text())["cases"]}


class EvaluationIntegrationTests(TestCase):
    def run_fixture(self, key):
        case = CASES[key]
        route = call("run_availability_auditor", feature_indices=[0], focus="general") if key == "M09" else (
            call("run_model_impact_analyst", topic="overall"))
        backend = Backend([route, finish])
        client = FredSession if key == "M09" else Mock(side_effect=AssertionError("Model evaluation must not access FRED."))
        result = run_audit(request_from_json(case["request"]), backend, client_factory=client)
        return result, backend

    def test_acceptance_criteria_against_deterministic_routing_and_fixtures(self):
        for key, case in CASES.items():
            with self.subTest(case=key):
                result, backend = self.run_fixture(key)
                checks = assess(case, json_data(result.report), result.llm_calls)
                self.assertTrue(all(checks.values()), checks)
                if key == "M03":
                    self.assertEqual(backend.starts, [])
                elif key == "M09":
                    self.assertEqual(backend.starts, ["Lead Agent", "Availability Auditor"])
                else:
                    self.assertEqual(backend.starts, ["Lead Agent", "Model Impact Analyst"])

    def test_model_only_request_with_missing_prediction_data_returns_readiness(self):
        source = CASES["M05"]["request"]
        backend = Backend([call("run_model_impact_analyst", topic="overall"), finish])
        report = run_structured_audit({**source, "prediction_outputs": []}, backend)
        evaluation = report["model_evaluation"]
        self.assertEqual(evaluation["status"], "insufficient_evaluation_evidence")
        self.assertEqual(evaluation["metrics"], [])
        self.assertTrue(evaluation["metric_requirements"])
        self.assertIn(evaluation["evidence_ids"][0], report["evidence_registry"])

    def test_temporal_risk_experiment_plan_does_not_request_a_feature_audit(self):
        source = CASES["M01"]["request"]
        backend = Backend([call("run_model_impact_analyst", topic="overall"), finish])
        report = run_structured_audit({**source, "instructions": "Plan a controlled experiment for publication lag and data revisions."}, backend)
        evaluation = report["model_evaluation"]
        self.assertEqual(evaluation["status"], "evaluation_planned")
        self.assertTrue(evaluation["experiment_design_requirements"])
        self.assertEqual(backend.starts, ["Lead Agent", "Model Impact Analyst"])
        self.assertEqual(report["execution"]["fred_http_requests"], 0)
        conflict = run_structured_audit({**source, "instructions": "Plan an experiment and run a separate availability audit."},
                                        Backend([]))
        self.assertEqual(conflict["status"], "clarification_required")

    def test_agent_messages_never_include_prediction_arrays(self):
        fixture = CASES["M05"]["request"]

        class CapturingBackend(Backend):
            def __init__(self):
                super().__init__([call("run_model_impact_analyst", topic="overall"), finish])
                self.contexts = []

            def start(self, instruction, context, declarations):
                self.contexts.append(context)
                return super().start(instruction, context, declarations)

        backend = CapturingBackend()
        report = run_structured_audit(fixture, backend)
        self.assertEqual(report["model_evaluation"]["status"], "metrics_computed")
        for context in backend.contexts:
            serialized = json.dumps(context)
            self.assertNotIn('"y_true"', serialized)
            self.assertNotIn('"y_pred"', serialized)

    def test_existing_unconfigured_feature_audit_remains_valid(self):
        fixture = CASES["M09"]["request"]
        backend = Backend([call("run_availability_auditor", feature_indices=[0], focus="general"), finish])
        report = run_structured_audit({key: value for key, value in fixture.items() if key != "model_specification"},
                                      backend, client_factory=FredSession)
        self.assertEqual(report["status"], "completed")
        self.assertIsNone(report["model_evaluation"])

    def test_oversize_provided_data_is_rejected_before_model_or_network(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 2"):
            run_structured_audit(CASES["M05"]["request"], Mock(), maximum_prediction_rows=2)

    def test_saved_ols_controls_and_metrics_are_reproduced_without_fitting(self):
        with patch("app.modeling.ols.fit_ols", side_effect=AssertionError("No model fitting allowed.")):
            result = ModelImpactTools().compare_model_performance(configuration=EvaluationConfiguration(
                "mse", ("rmse", "mae", "r_squared")))
        report = result["model_evaluation"]
        self.assertEqual(report["sample_size"], 19)
        self.assertEqual(report["experiment_provenance"]["predictions_from_prior_fits"], 57)
        self.assertEqual(report["risk_to_model_pairs"], {"R01": ("naive", "lag_adjusted"), "R02": ("lag_adjusted", "point_in_time")})
        rmse = [row["relative_difference_percent"] for row in report["comparisons"] if row["metric_id"] == "rmse"]
        for actual, expected in zip(rmse, (-27.08, -28.39, -1.79), strict=True):
            self.assertAlmostEqual(actual, expected, places=2)
        self.assertTrue(all(row["relative_difference_percent"] is None for row in report["comparisons"] if row["metric_id"] == "r_squared"))

    def test_saved_ols_rejects_classification_metrics_before_delegation(self):
        fixture = {**CASES["M08"]["request"], "evaluation_configuration": {"primary_metric": "f1"}}
        backend = Backend([])
        report = run_structured_audit(fixture, backend)
        self.assertEqual(report["status"], "clarification_required")
        self.assertEqual(report["model_evaluation"]["compatibility"]["metrics"][0]["status"], "incompatible")
        self.assertEqual(backend.starts, [])
