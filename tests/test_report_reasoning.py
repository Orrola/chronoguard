"""Verify the report's decision guidance without invoking external providers."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest import TestCase

from app.audit.report_reasoning import build_decision_context
from app.audit.schemas import AvailabilityFinding, EvidenceRecord, RevisionFinding, RiskStatus

GDP = "A191RL1Q225SBEA"
CPI = "CPIAUCSL"
CUTOFF = date(2024, 3, 31)
STAMP = datetime(2024, 4, 30, tzinfo=timezone.utc)


def feature(index, series, requested, released, earlier, value):
    day = date.fromisoformat(requested)
    alternate = date.fromisoformat(earlier)
    availability, comparison, replacement = (f"{name}-{index}" for name in ("availability", "comparison", "replacement"))
    records = {
        availability: EvidenceRecord(availability, index, series, (day,), CUTOFF, (None,), "test units", (),
                                     "/fred/series/observations", STAMP, "availability_check", (),
                                     {"availability_by_date": {requested: "not_yet_available"}}),
        comparison: EvidenceRecord(comparison, index, series, (day,), CUTOFF, (), "test units", (),
                                   "/fred/series/observations", STAMP, "as_of_latest_comparison", (),
                                   {"matched": 0, "changed": 0, "latest_without_as_of_value": [day]}),
        replacement: EvidenceRecord(replacement, index, series, (alternate,), CUTOFF, (Decimal(value),), "test units",
                                    ((CUTOFF, CUTOFF),), "/fred/series/observations", STAMP, "earlier_eligibility_check", (), {}),
    }
    row = {"feature_index": index,
           "availability_findings": (AvailabilityFinding(series, day, day, CUTOFF, "observation_unavailable_by_cutoff",
                RiskStatus.POTENTIAL_RISK, (availability,), "", (), ""),),
           "revision_findings": (RevisionFinding(series, day, day, CUTOFF, "no_comparable_versions",
                RiskStatus.INSUFFICIENT_EVIDENCE, (comparison,), "", (), ""),),
           "publication_lag": [{"observation_date": day, "first_recorded_release": date.fromisoformat(released)}],
           "recommended_eligible_alternatives": [{"evidence_id": replacement, "cutoff": CUTOFF, "recommended_observation_date": alternate}]}
    return row, records


class DecisionReportTests(TestCase):
    def setUp(self):
        gdp, first = feature(0, GDP, "2024-01-01", "2024-04-25", "2023-10-01", "3.4")
        cpi, second = feature(1, CPI, "2024-03-01", "2024-04-10", "2024-02-01", "311")
        self.features, self.records = (gdp, cpi), first | second
        self.indicators = [{"feature_index": 0, "series_id": GDP, "frequency": "Quarterly"},
                           {"feature_index": 1, "series_id": CPI, "frequency": "Monthly"}]
        self.configuration = {"model_specification": {"model_type": "XGBoost Regressor", "prediction_target": "next-quarter Treasury yield"},
                              "evaluation_configuration": {"primary_metric": "rmse", "secondary_metrics": ["mae"]}}

    def compose(self, configuration=None, candidates=()):
        return build_decision_context(self.features, self.indicators, (), self.records, configuration or {},
                                      {"status": "evaluation_planned"} if configuration else None, {"recommendations": candidates})

    def test_integrated_context_uses_verified_periods_metrics_and_two_ablation_scenarios(self):
        categories = ("forecast_timing_adjustment", "feature_selection", "feature_ablation", "hyperparameter_tuning", "feature_substitution")
        result = self.compose(self.configuration, tuple({"recommendation_id": key, "recommendation_category": key,
            "validation_status": "candidate_model_improvement", "supporting_evidence_ids": ["availability-0"]} for key in categories))
        self.assertEqual([row["period"] for row in result["temporal_findings"]], ["2024 Q1", "March 2024"])
        self.assertTrue(all(row["revision_unquantifiable"] for row in result["temporal_findings"]))
        self.assertEqual([row["alternative_period"] for row in result["corrections"]], ["2023 Q4", "February 2024"])
        narrative = result["implications"][0]["text"]
        for item in ("consumer price level", "next-quarter Treasury yield", "tree splits", "RMSE and MAE"):
            self.assertIn(item, narrative)
        self.assertEqual([row["recommendation_id"] for row in result["priorities"]], ["feature_ablation", "feature_substitution"])
        scenarios = result["validation_plan"]["scenarios"]
        self.assertEqual(len(scenarios), 4)
        self.assertIn("without Consumer Price Index", scenarios[3]["title"])

    def test_unknown_availability_and_invalid_vintages_fail_closed(self):
        self.records["availability-1"] = replace(self.records["availability-1"], details={"availability_by_date": {"2024-03-01": "unknown"}})
        self.records["replacement-0"] = replace(self.records["replacement-0"], realtime_intervals=((date(2024, 4, 1), date(2024, 4, 1)),))
        result = self.compose()
        self.assertEqual([row["series_id"] for row in result["temporal_findings"]], [GDP])
        self.assertFalse(result["corrections"])
        self.assertNotIn("XGBoost", result["implications"][0]["text"])
        self.assertIsNone(result["validation_plan"])

    def test_missing_comparison_is_not_zero_revision_exposure(self):
        self.features[0]["revision_findings"] = ()
        result = self.compose()
        self.assertFalse(result["temporal_findings"][0]["revision_unquantifiable"])
        self.assertTrue(result["temporal_findings"][1]["revision_unquantifiable"])
