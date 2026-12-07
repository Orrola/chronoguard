"""Remediation grounding, routing, unsupported execution and report compatibility."""

from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.lead_agent import run_audit
from app.audit.remediation_schema import Recommendation
from app.backend import get_remediation_recommendations, inspect_remediation_capabilities, run_structured_audit
from test_orchestrator import Backend, FredSession, call, finish


ROOT = Path(__file__).resolve().parents[1]
CASES = {row["id"]: row["request"] for row in json.loads((ROOT / "evals" / "remediation_cases.json").read_text())["cases"]}
SNAPSHOT = {row["id"]: row["report"] for row in json.loads(
    (ROOT / "data/diagnostics/backend_acceptance/final_verification_results.json").read_text())["cases"]}


class RemediationRecommendationsTests(TestCase):
    def test_verified_publication_correction_cites_cutoff_valid_prior_observation(self):
        result = get_remediation_recommendations(SNAPSHOT["A01"])
        row = next(row for row in result["recommendations"] if row["validation_status"] == "verified_data_correction")
        self.assertEqual(row["proposed_action"]["observation_dates"], ["2023-10-01"])
        self.assertEqual(row["proposed_action"]["values"], ["3.4"])
        self.assertIsNone(row["observed_experiment_result"])
        self.assertTrue(set(row["supporting_evidence_ids"]) <= SNAPSHOT["A01"]["evidence_registry"].keys())

    def test_only_matching_revision_evidence_produces_verified_vintage_correction(self):
        grounded = get_remediation_recommendations(SNAPSHOT["A03"])
        self.assertTrue(any(r["recommendation_category"] == "point_in_time_vintage_correction" and
                            r["validation_status"] == "verified_data_correction" for r in grounded["recommendations"]))
        damaged = deepcopy(SNAPSHOT["A03"])
        for item in damaged["evidence_registry"].values():
            if item["query_mode"] == "as_of":
                item["realtime_intervals"] = [["2030-01-01", "2030-01-02"]] * len(item["realtime_intervals"])
        revised = get_remediation_recommendations(damaged)
        self.assertFalse(any(r["validation_status"] == "verified_data_correction" for r in revised["recommendations"]))

    def test_unsupported_catalog_context_does_not_invent_diagnostics(self):
        result = get_remediation_recommendations(model={"prediction_task": "ranking", "custom_model_name": "Private Ranker"})
        self.assertEqual(result["model_diagnostics"]["status"], "requires_supported_artifacts")
        self.assertTrue(all(row["validation_status"] == "insufficient_evidence" for row in result["recommendations"]))
        self.assertFalse(inspect_remediation_capabilities()["customer_training_supported"])

    def test_missing_feature_evidence_is_reported_alongside_candidate_validation(self):
        result = get_remediation_recommendations(model={"prediction_task": "regression", "custom_model_name": "Desk model"})
        self.assertEqual({row["validation_status"] for row in result["recommendations"]},
                         {"candidate_model_improvement", "insufficient_evidence"})
        self.assertTrue(all(row["observed_experiment_result"] is None for row in result["recommendations"]))

    def test_unvalidated_recommendation_cannot_attach_numerical_improvement(self):
        with self.assertRaisesRegex(ValueError, "Numerical results"):
            Recommendation("test", "regularization", "Test", (), (), None, (), "", {}, "", "", (), (), (), (),
                           "candidate_model_improvement", "", {"rmse_gain": .2}, ())


class RemediationRoutingTests(TestCase):
    def test_feature_only_does_not_trigger_agent_c(self):
        backend = Backend([call("run_availability_auditor", feature_indices=[0], focus="general"), finish])
        request = {**CASES["D08"], "remediation": {"include_remediation_recommendations": True}}
        report = run_structured_audit(request, backend, client_factory=FredSession)
        self.assertEqual(backend.starts, ["Lead Agent", "Availability Auditor"])
        self.assertEqual(report["remediation"]["scope"], "recommendation_only")

    def test_custom_revision_precedes_model_specific_remediation(self):
        backend = Backend([call("run_model_impact_analyst", topic="overall"),
                           call("run_revision_auditor", feature_indices=[0], focus="general"),
                           call("run_model_impact_analyst", topic="overall"), finish])
        report = run_structured_audit(CASES["D02"], backend, client_factory=FredSession)
        self.assertEqual(backend.starts, ["Lead Agent", "Revision Auditor", "Model Impact Analyst"])
        self.assertTrue(any(row["applicable_risk_ids"] == ["R02"] and row["supporting_evidence_ids"] and
                            row["recommendation_category"] == "hyperparameter_tuning" for row in report["remediation"]["recommendations"]))
        self.assertTrue(all(row["observed_experiment_result"] is None for row in report["remediation"]["recommendations"]))

    def test_custom_classification_retains_metric_and_rejects_training_toggle(self):
        backend = Backend([call("run_model_impact_analyst", topic="overall"), finish])
        report = run_structured_audit(CASES["D03"], backend)
        options = report["remediation"]["recommendations"]
        self.assertTrue(any(row["proposed_action"].get("primary_metric") == "roc_auc" and
                            row["applicable_prediction_tasks"] == ["classification"] for row in options))
        self.assertIsNone(report["remediation"]["experiment"])
        request = {**CASES["D03"], "remediation": {**CASES["D03"]["remediation"], "train_model": True}}
        with self.assertRaises(ValueError):
            run_structured_audit(request, Mock())

    def test_saved_experiment_needs_no_network_and_preserves_negative_result(self):
        backend = Backend([call("run_model_impact_analyst", topic="remediation"), finish])
        with patch("app.modeling.remediation.fit_ridge", side_effect=AssertionError):
            report = run_structured_audit(CASES["D06"], backend, client_factory=Mock(side_effect=AssertionError("No FRED")))
        self.assertEqual(report["remediation"]["status"], "experiment_evaluated")
        comparison = report["remediation"]["experiment"]["out_of_time"]["comparisons"]
        self.assertTrue(any(row["candidate"] == "D_selected" and row["metric"] == "rmse" and
                            row["observed_status"] == "observed_deterioration" for row in comparison))

    def test_saved_remediation_routes_from_natural_language(self):
        backend = Backend([call("run_model_impact_analyst", topic="remediation"), finish])
        result = run_audit("Inspect the saved Model D remediation experiment and 2026 results.", backend)
        self.assertEqual(result.report.remediation["experiment"]["out_of_time"]["sample_size"], 3)
        self.assertEqual(backend.starts, ["Lead Agent", "Model Impact Analyst"])

    def test_full_saved_demo_preserves_all_comparisons_and_remediation(self):
        backend = Backend([call("run_parallel_audit", feature_indices=[0, 1, 2, 3], focus="general"),
                           call("run_model_impact_analyst", topic="overall"), finish])
        result = run_audit("Run the complete ChronoGuard demo with the saved Model D experiment.", backend,
                           client_factory=FredSession)
        self.assertEqual(result.report.status, "completed")
        self.assertEqual(set(backend.starts), {"Lead Agent", "Availability Auditor", "Revision Auditor", "Model Impact Analyst"})
        self.assertEqual(result.report.model_evaluation["sample_size"], 19)
        self.assertTrue(any(item["validation_status"] == "verified_data_correction"
                            for item in result.report.remediation["recommendations"]))
        self.assertEqual(result.report.remediation["experiment"]["historical"]["sample_size"], 19)
