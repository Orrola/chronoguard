"""Offline tests for the public structured backend and FRED catalog."""

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.lead_agent import run_audit
from app.audit.model_impact_tools import ModelImpactTools
from app.audit.risk_registry import IMPACT_RISKS, RISKS, risk_record, scoped_status
from app.audit.schemas import RiskStatus
from app.audit.validation import HistoricalGate, validate_audit_request
from app.backend import request_from_json
from app.data.catalog import get_indicator_coverage, list_observation_periods, measurement_matches, resolve_indicator, search_indicators
from app.data.fred_client import HistoricalLimitExceeded, InvalidSeriesError
from app.data.forecast_schedule import HistoricalBudget, generate_forecast_schedule
from app.data.schemas import QueryMode, VintageDates
from test_audit_tools import DAY, GDP, MAY, batch, datum
from test_orchestrator import Backend, FredSession, call, finish


GOLD = {row["id"]: row for row in json.loads((Path(__file__).resolve().parents[1] /
                                            "evals/acceptance_cases.json").read_text())["cases"]}


class BackendAcceptanceTests(TestCase):
    def test_valid_single_cutoff_preflight(self):
        result = validate_audit_request(request_from_json(GOLD["A01"]["request"]), FredSession)
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.metadata[0].series_id, GDP)
        self.assertEqual(result.request.forecast_cutoff, date(2024, 3, 31))

    def test_non_string_measurement_is_rejected_by_structured_input(self):
        source = GOLD["A01"]["request"]
        with self.assertRaisesRegex(ValueError, "economic measurement"):
            request_from_json({**source, "features": [{**source["features"][0], "measurement": ["real_gdp_growth"]}]})

    def test_authoritative_scope_cannot_be_overridden_by_model(self):
        audit = request_from_json({**GOLD["A01"]["request"], "depth": "quick_check", "forecast_cutoff": str(MAY)})
        backend = Backend([call("set_scope", mode="demo", dimensions=["model_impact"]),
                           call("run_availability_auditor", feature_indices=[0], focus="general"), finish])
        result = run_audit(audit, backend, client_factory=FredSession)
        self.assertEqual(result.report.status, "completed")
        self.assertEqual(result.report.objective, ("availability",))
        self.assertEqual(result.report.forecast_cutoff, MAY)
        self.assertTrue(result.tool_calls[0].error)

    def test_conflicting_optional_instructions_are_rejected_before_model_or_api(self):
        source = GOLD["A01"]["request"]
        for text in ("Use May 1, 2024 instead.", "Audit revision risk too.", "I used this vintage.",
                     "Reported value was 2.7.", "Reported vintage was 2024-03-31."):
            with self.subTest(text=text):
                provider = Mock(side_effect=AssertionError("No network allowed"))
                result = validate_audit_request(request_from_json({**source, "instructions": text}), provider)
                self.assertEqual(result.status, "validation_error")
                provider.assert_not_called()

    def test_independent_usage_declarations_and_unverified_reported_case(self):
        request = request_from_json(GOLD["A03"]["request"])
        self.assertEqual([row.usage_declaration for row in request.features], ["reported", "proposed"])
        self.assertIsNone(request.features[1].actual_vintage)
        self.assertFalse(request.features[1].actual_values)
        with self.assertRaises(ValueError):
            replace(request.features[0], usage="proposed")
        self.assertEqual(scoped_status(), RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_unknown_indicator_and_malformed_measurement(self):
        client = Mock()
        client.get_series_metadata.side_effect = InvalidSeriesError("unknown")
        self.assertEqual(resolve_indicator(client, "UNKNOWN")["status"], "unsupported_indicator")
        self.assertEqual(search_indicators(client, "UNKNOWN", explicit=True)["status"], "unsupported_indicator")
        client.get_series_metadata.side_effect = None
        client.get_series_metadata.return_value = replace(batch(QueryMode.LATEST, []).metadata,
            series_id="CPIAUCSL", title="Consumer Price Index", units="Index 1982-1984=100")
        self.assertEqual(resolve_indicator(client, "CPIAUCSL", measurement="inflation_rate")["status"], "measurement_mismatch")
        self.assertTrue(measurement_matches(client.get_series_metadata.return_value, "cpi_index"))

    def test_ambiguous_search_returns_options_with_pagination(self):
        client = Mock()
        metadata = batch(QueryMode.LATEST, []).metadata
        client.search_series_page.return_value = ((metadata, replace(metadata, series_id="GDPC1")), 5)
        found = search_indicators(client, "gross domestic product", limit=2, offset=2)
        self.assertEqual([row["series_id"] for row in found["indicators"]], [GDP, "GDPC1"])
        self.assertEqual(found["next_offset"], 4)
        client.search_series_page.return_value = ((metadata,), 5000)
        self.assertIsNone(search_indicators(client, "gross domestic product", limit=1, offset=1000)["next_offset"])

    def test_coverage_archive_and_recorded_missing_are_separate(self):
        client = Mock()
        row = batch(QueryMode.LATEST, [datum(None, MAY, MAY)], start=DAY, end=date(2024, 4, 1))
        client.get_series_metadata.return_value = row.metadata
        client.get_vintage_dates.return_value = VintageDates(GDP, (MAY,), row.retrieval)
        client.get_latest_observations.return_value = row
        coverage = get_indicator_coverage(client, GDP)
        self.assertEqual(coverage["vintage_coverage"]["first"], MAY)
        self.assertEqual(coverage["historical_availability"], "not_assessed")
        periods = list_observation_periods(client, GDP, DAY, DAY)
        self.assertEqual(periods["periods"][0]["status"], "explicit_missing")
        self.assertEqual(periods["periods"][0]["label"], "2024 Q1")
        self.assertEqual(list_observation_periods(client, GDP, MAY, MAY)["status"], "outside_observation_coverage")

    def test_schedule_preflight_frequency_and_budget_before_http(self):
        request = request_from_json(GOLD["A06"]["request"])
        self.assertEqual(len(validate_audit_request(request, FredSession).schedule), 3)
        incompatible = replace(request, schedule=replace(request.schedule, frequency="monthly"))
        self.assertEqual(validate_audit_request(incompatible, FredSession).status, "frequency_mismatch")
        client_factory = Mock(side_effect=AssertionError("No network allowed"))
        rejected = validate_audit_request(request_from_json(GOLD["A12"]["request"]), client_factory)
        self.assertEqual(rejected.status, "query_budget_exceeded")
        self.assertEqual(rejected.query_plan["feature_cutoff_pairs"], 300)
        client_factory.assert_not_called()

    def test_calendar_leap_year_offset_cross_year_and_limit(self):
        request = request_from_json(GOLD["A06"]["request"])
        schedule = generate_forecast_schedule(request.schedule, request.features, today=MAY + timedelta(days=365))
        self.assertEqual(schedule[0].reference_end, date(2023, 12, 31))
        self.assertEqual(schedule[0].forecast_cutoff, date(2024, 2, 14))
        monthly = replace(request.schedule, frequency="monthly", start_period=date(2024, 2, 1),
                          end_period=date(2024, 2, 1), offset_days=1)
        row, = generate_forecast_schedule(monthly, request.features, today=MAY)
        self.assertEqual((row.reference_end, row.forecast_cutoff), (date(2024, 2, 29), date(2024, 3, 1)))
        with self.assertRaisesRegex(ValueError, "60 cutoffs"):
            generate_forecast_schedule(replace(monthly, start_period=date(2010, 1, 1)), request.features, today=MAY)

    def test_gate_budgets_transport_attempts_and_expired_deadlines(self):
        from time import monotonic
        gate = HistoricalGate(HistoricalBudget(2), monotonic() + 10)
        gate()
        gate()
        with self.assertRaises(HistoricalLimitExceeded):
            gate()
        expired = HistoricalGate(HistoricalBudget(), monotonic() - 1)
        with self.assertRaises(HistoricalLimitExceeded):
            expired()

    def test_preflight_reserves_revision_history_for_reported_later_vintages(self):
        request = request_from_json(GOLD["A06"]["request"])
        ordinary = validate_audit_request(request, FredSession).query_plan["estimated_http_requests"]
        feature = replace(request.features[0], usage="reported", actual_vintage=date(2024, 7, 1))
        reported = replace(request, features=(feature,))
        # One reported snapshot plus history for the February and May cutoffs.
        expected = ordinary + 3 + 2 * 2
        limited = Mock(side_effect=AssertionError("Preflight should not use FRED"))
        result = validate_audit_request(reported, limited, historical_budget=HistoricalBudget(expected - 1))
        self.assertEqual(result.query_plan["estimated_http_requests"], expected)
        self.assertEqual(result.status, "query_budget_exceeded")
        limited.assert_not_called()

    def test_fixed_risks_are_independent_and_unexamined_is_not_safe(self):
        self.assertEqual(tuple(RISKS), ("R01", "R02"))
        self.assertEqual(RISKS["R01"].comparison, ("naive", "lag_adjusted"))
        self.assertEqual(RISKS["R02"].comparison, ("lag_adjusted", "point_in_time"))
        self.assertEqual(IMPACT_RISKS["reliability"], ())
        self.assertEqual(risk_record("R01", status="not_assessed", feature_index=0)["status"], "not_assessed")
        with self.assertRaises(ValueError):
            risk_record("R03", status="not_assessed", feature_index=0)
        with self.assertRaises(ValueError):
            risk_record("R02", status="CONFIRMED_LEAKAGE", feature_index=0)

    def test_saved_model_metrics_recompute_without_fitting(self):
        with patch("app.modeling.ols.fit_ols", side_effect=AssertionError("No new fitting allowed")):
            records = ModelImpactTools().compare_model_performance()
        self.assertEqual(records["evaluation_cutoffs"], 19)
        relative = next(row["relative_difference_percent"] for row in records["comparisons"]
                        if (row["first_dataset"], row["second_dataset"], row["metric"]) == ("naive", "point_in_time", "rmse"))
        self.assertAlmostEqual(relative, -28.39, places=2)
