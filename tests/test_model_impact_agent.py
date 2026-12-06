"""Offline regression checks for saved experiment tools and Agent C."""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.agents.model_impact_agent import ImpactRequest, run_model_impact_analysis
from app.audit.model_impact_tools import ModelImpactTools
from app.audit.tools import DEMO_ROOT
from test_orchestrator import Backend


class ModelImpactTests(unittest.TestCase):
    def setUp(self):
        self.tools = ModelImpactTools()

    def test_metrics_are_recomputed_on_the_common_held_out_sample(self):
        result = self.tools.compare_model_performance()
        self.assertEqual(result["evaluation_cutoffs"], 19)
        self.assertEqual(result["error_units"], "percentage points")
        self.assertAlmostEqual(result["metrics"][0]["rmse"], 0.836377, 6)
        self.assertAlmostEqual(result["metrics"][2]["rmse"], 1.167916, 6)
        pair = self.tools.compare_model_performance("revision")
        self.assertEqual([item["dataset_version"] for item in pair["metrics"]], ["lag_adjusted", "point_in_time"])
        self.assertAlmostEqual(pair["comparisons"][0]["signed_difference"], -0.020933, 6)

    def test_inconsistent_saved_summary_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for source in DEMO_ROOT.glob("*"):
                shutil.copy(source, root)
            summary = root / "backtest_metrics.csv"
            summary.write_text(summary.read_text().replace("0.8363772655264512", "0.5"))
            with self.assertRaisesRegex(ValueError, "disagrees"):
                ModelImpactTools(root).compare_model_performance()

    def test_training_provenance_is_checked_against_folds(self):
        result = self.tools.inspect_training_provenance()
        self.assertEqual((result["minimum_training_rows"], result["maximum_training_rows"]), (23, 41))
        self.assertEqual(result["used_training_rows_across_folds"], 608)
        self.assertLessEqual(result["first_snapshot_retrieved_at"], result["last_snapshot_retrieved_at"])

    def test_predictions_feature_exposure_and_condition_diagnostics(self):
        predictions = self.tools.inspect_prediction_differences((date(2021, 3, 31),))
        self.assertAlmostEqual(predictions["cutoffs"][0]["actual"], 1.593333, 6)
        with self.assertRaises(ValueError):
            self.tools.inspect_prediction_differences((date(2001, 1, 1),))
        self.assertEqual([row["full_rank"] for row in self.tools.inspect_coefficient_stability()["models"]], [19] * 3)
        self.assertEqual([row["changed"] for row in self.tools.inspect_feature_revision_impact()["features"]], [40, 43, 35, 0])

    def test_revision_topic_calls_only_appropriate_tools_and_labels_reference(self):
        backend = Backend([])
        result = run_model_impact_analysis(backend, ImpactRequest("revision", "separate_demo_reference"))
        self.assertEqual(result.status, "completed")
        self.assertEqual([trace.name for trace in result.tool_calls],
                         ["compare_model_performance", "inspect_feature_revision_impact", "submit_impact"])
        self.assertTrue(all(item.scope == "separate_demo_reference" for item in result.findings))
        self.assertTrue(all(item.retrieved_at and item.details["source_artifacts"] for item in result.evidence))
        with self.assertRaises(ValueError):
            ImpactRequest("revision", "arbitrary_custom_forecast")


if __name__ == "__main__":
    unittest.main()
