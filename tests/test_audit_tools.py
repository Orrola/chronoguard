"""Offline coverage for deterministic temporal audit decisions and arithmetic."""

import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

from app.audit.evidence import EvidenceStore
from app.audit.schemas import AuditRequest, AvailabilityFinding, FeatureAuditSpec, ReportedProvenance, RevisionFinding, RiskStatus
from app.audit.tools import AuditTools, period_end, revision_statistics
from app.data.fred_client import HistoricalArchiveUnavailable, NetworkError
from app.data.schemas import Observation, ObservationBatch, QueryMode, Retrieval, SeriesMetadata


GDP = "A191RL1Q225SBEA"
DAY = date(2024, 1, 1)
MARCH = date(2024, 3, 31)
MAY = date(2024, 5, 1)
JUNE = date(2024, 6, 1)
FIRST = date(2024, 4, 25)
NEXT = date(2024, 5, 30)
FIRST_END = date(2024, 5, 29)
STAMP = datetime(2026, 12, 5, tzinfo=timezone.utc)


def datum(value, first, last, release=None):
    return Observation(DAY, Decimal(value) if value is not None else None, first, last, release)


def batch(mode, observations, cutoff=None, start=DAY, end=DAY):
    retrieval = Retrieval("/fred/series/observations", mode, STAMP, cutoff)
    metadata = SeriesMetadata(GDP, "Real Gross Domestic Product", "Percent Change from Preceding Period",
                              "Quarterly", "Seasonally Adjusted Annual Rate", start, end, FIRST, date.max, retrieval)
    return ObservationBatch(metadata, start, end, tuple(observations), retrieval)


def fred_fixture():
    client = Mock()
    snapshots = {MARCH: [], MAY: [datum("1.6", MAY, MAY)], JUNE: [datum("1.3", JUNE, JUNE)]}
    client.get_as_of_observations.side_effect = lambda series, start, end, cutoff: batch(
        QueryMode.AS_OF, snapshots[cutoff], cutoff, start, end)
    client.get_initial_releases.return_value = batch(QueryMode.INITIAL_RELEASE, [datum("1.6", FIRST, FIRST_END, FIRST)])
    client.get_latest_observations.return_value = batch(QueryMode.LATEST, [datum("1.4", STAMP.date(), STAMP.date())])
    client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY,
                                                     [datum("1.6", FIRST, FIRST_END), datum("1.3", NEXT, date.max)])
    return client


class AuditToolTests(unittest.TestCase):
    def setUp(self):
        self.client = fred_fixture()

    def tools(self, cutoff=MAY, kind=AvailabilityFinding, **spec):
        request = AuditRequest(cutoff, (FeatureAuditSpec("GDP Growth", GDP, DAY, **spec),))
        return AuditTools(self.client, request, EvidenceStore(), kind)

    def test_march_cutoff_and_lag_from_quarter_end(self):
        tools = self.tools(MARCH)
        result = tools.inspect_availability(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.POTENTIAL_RISK)
        self.assertEqual(result.details["availability_by_date"], {str(DAY): "not_yet_available"})
        releases = tools.inspect_first_releases(0).details["releases"]
        self.assertEqual(releases[0]["reference_period_end"], MARCH)
        self.assertEqual(releases[0]["lag_calendar_days"], 25)
        self.assertEqual(period_end(date(2024, 2, 1), "Monthly"), date(2024, 2, 29))
        self.assertIsNone(period_end(DAY, "Weekly"))
        self.client.get_initial_releases.assert_called_once()

    def test_may_available_has_no_actual_usage_claim(self):
        result = self.tools().inspect_availability(0)
        self.assertEqual(result.finding.category, "observations_available")
        self.assertEqual(result.details["availability_by_date"], {str(DAY): "available"})
        self.assertEqual(result.finding.risk_status, RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_later_vintage_with_matching_reported_usage_confirms_leakage(self):
        result = self.tools(kind=RevisionFinding, actual_vintage=JUNE,
                            actual_values=((DAY, Decimal("1.3")),)).verify_reported_usage(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.CONFIRMED_LEAKAGE)
        self.assertEqual(result.details["unavailable_in_reported_form_at_cutoff"], (DAY,))
        self.assertEqual(result.details["revision_provenance_by_date"][str(DAY)], "verified_future_version")

    def test_repeated_value_in_later_snapshot_leaves_provenance_ambiguous(self):
        self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY,
            [datum("1.3", DAY, date(2024, 4, 24)), datum("1.6", FIRST, FIRST_END), datum("1.3", NEXT, date.max)])
        result = self.tools(kind=RevisionFinding, actual_vintage=JUNE,
                            actual_values=((DAY, Decimal("1.3")),)).verify_reported_usage(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.POTENTIAL_RISK)
        self.assertEqual(result.details["revision_provenance_by_date"][str(DAY)], "repeated_value_ambiguous")
        self.assertFalse(result.details["unavailable_in_reported_form_at_cutoff"])

    def test_later_snapshot_can_select_the_same_already_available_version(self):
        self.client.get_as_of_observations.side_effect = lambda series, start, end, cutoff: batch(
            QueryMode.AS_OF, [datum("1.6", cutoff, cutoff)], cutoff)
        self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY, [datum("1.6", FIRST, date.max)])
        result = self.tools(kind=RevisionFinding, actual_vintage=JUNE,
                            actual_values=((DAY, Decimal("1.6")),)).verify_reported_usage(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.NO_LEAKAGE_DETECTED)
        self.assertEqual(result.details["revision_provenance_by_date"][str(DAY)], "previously_available_version")

    def test_history_failure_cannot_confirm_a_different_reported_value(self):
        self.client.get_revision_history.side_effect = NetworkError("Test outage")
        tools = self.tools(kind=RevisionFinding, actual_vintage=JUNE)
        result = tools.verify_reported_usage(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.POTENTIAL_RISK)
        self.assertEqual(result.details["revision_provenance_by_date"][str(DAY)], "insufficient_history")
        history = next(record for record in tools.store.records() if record.query_mode == "revision_history")
        self.assertEqual(history.details["status"], "network_or_rate_limit_failure")
        self.assertIn(history.evidence_id, result.evidence_ids)

    def test_explicit_earlier_comparison_keeps_difference_without_implying_future_risk(self):
        result = self.tools(cutoff=JUNE, kind=RevisionFinding, comparison_vintage=MAY).compare_versions(0)
        self.assertEqual(result.details["comparison_vintage"], MAY)
        self.assertEqual(result.details["comparisons"][0]["signed_difference"], Decimal("0.3"))
        self.assertEqual(result.finding.risk_status, RiskStatus.INSUFFICIENT_EVIDENCE)
        self.client.get_latest_observations.assert_not_called()

    def test_valid_point_in_time_usage_from_structured_provenance(self):
        provenance = ReportedProvenance(GDP, MAY, ((DAY, Decimal("1.6")),))
        result = self.tools(actual_provenance=provenance).inspect_availability(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.NO_LEAKAGE_DETECTED)
        self.assertTrue(result.details["structured_provenance_supplied"])

    def test_revised_gdp_without_actual_usage_is_potential_risk(self):
        result = self.tools(kind=RevisionFinding).compare_versions(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.POTENTIAL_RISK)
        self.assertEqual(result.details["mean_absolute_revision"], Decimal("0.2"))
        self.assertEqual((result.details["matched"], result.details["changed"], result.details["revision_rate"]), (1, 1, 1))

    def test_archive_unavailable_differs_from_network_failure(self):
        for error, expected in ((HistoricalArchiveUnavailable, "historical_archive_unavailable"),
                                (NetworkError, "network_or_rate_limit_failure")):
            self.client.get_as_of_observations.side_effect = error("Private transport details.")
            result = self.tools(date(2010, 6, 30)).inspect_availability(0)
            self.assertEqual(result.finding.category, expected)
            self.assertEqual(result.finding.risk_status, RiskStatus.INSUFFICIENT_EVIDENCE)
            self.assertNotIn("Private", str(result))

    def test_explicit_missing_and_unknown_release_are_distinct(self):
        self.client.get_as_of_observations.side_effect = None
        self.client.get_as_of_observations.return_value = batch(QueryMode.AS_OF, [datum(None, MAY, MAY)], MAY)
        self.assertEqual(self.tools().inspect_availability(0).finding.category, "explicit_missing_value")
        self.client.get_as_of_observations.return_value = batch(QueryMode.AS_OF, [], MAY)
        self.client.get_initial_releases.return_value = batch(QueryMode.INITIAL_RELEASE, [])
        self.assertEqual(self.tools().inspect_availability(0).finding.category, "publication_timing_unknown")

    def test_no_numerical_difference_does_not_prove_no_revisions(self):
        self.client.get_latest_observations.return_value = batch(QueryMode.LATEST, [datum("1.6", STAMP.date(), STAMP.date())])
        tools = self.tools(kind=RevisionFinding)
        comparison = tools.compare_versions(0)
        self.assertEqual(comparison.finding.category, "no_sampled_difference")
        self.assertNotEqual(comparison.finding.risk_status, RiskStatus.NO_LEAKAGE_DETECTED)
        history = tools.revision_history(0, DAY)
        self.assertEqual(history.details["recorded_numeric_changes_after_cutoff"], [(NEXT, Decimal("1.6"), Decimal("1.3"))])

    def test_first_publication_alone_is_not_a_revision_risk(self):
        self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY, [datum("1.6", FIRST, FIRST_END)])
        result = self.tools(MARCH, kind=RevisionFinding).revision_history(0, DAY)
        self.assertEqual(result.finding.risk_status, RiskStatus.INSUFFICIENT_EVIDENCE)
        self.assertEqual(result.details["recorded_numeric_changes_after_cutoff"], [])
        self.assertIsNone(period_end(date(2024, 2, 29), "Monthly"))

    def test_unavailable_baseline_produces_no_numeric_difference(self):
        result = self.tools(MARCH, RevisionFinding).compare_versions(0)
        self.assertEqual(result.details["matched"], 0)
        self.assertIsNone(result.details["mean_absolute_revision"])
        self.assertIsNone(revision_statistics({}, {})["revision_rate"])

    def test_incompatible_units_are_not_compared(self):
        latest = self.client.get_latest_observations.return_value
        self.client.get_latest_observations.return_value = replace(latest, metadata=replace(latest.metadata, units="Index"))
        result = self.tools(kind=RevisionFinding).compare_versions(0)
        self.assertEqual(result.finding.category, "incompatible_vintage_metadata")
        self.assertNotIn("mean_absolute_revision", result.details)

    def test_eligible_earlier_dates_are_grounded_in_cutoff_evidence(self):
        prior = date(2023, 10, 1)

        def historical(series, start, end, cutoff):
            rows = [replace(datum("3.4", MARCH, MARCH), observation_date=prior)] if end < DAY else []
            return batch(QueryMode.AS_OF, rows, cutoff, start, end)

        self.client.get_as_of_observations.side_effect = historical
        tools = self.tools(MARCH)
        availability = tools.inspect_availability(0)
        earlier = tools.find_earlier_periods(0)
        self.assertEqual(earlier.details["eligible_native_observations"], [prior])
        self.assertEqual(earlier.details["queried_observation_start"], date(2023, 1, 1))
        result, = tools.store.submit([{"evidence_id": availability.evidence_ids[0], "risk_status": "POTENTIAL_RISK"}],
                                       1, AvailabilityFinding)
        self.assertIn(str(prior), result.recommended_action)
        self.assertTrue(set(earlier.evidence_ids) <= set(result.evidence_ids))

    def test_saved_demo_evidence_is_local_and_scope_specific(self):
        request = AuditRequest(MARCH, (FeatureAuditSpec("gdp_growth", demo_version="lag_adjusted"),))
        store = EvidenceStore()
        result = AuditTools(self.client, request, store, RevisionFinding).inspect_demo(0)
        self.assertEqual(result.finding.category, "demo_revised_component_used")
        self.assertEqual(result.details["latest_minus_pit_feature_value"], Decimal("0.2"))
        self.assertTrue(all(record.query_mode.startswith("cached_demo") for record in store.records()))
        self.assertFalse(self.client.mock_calls)

    def test_name_only_screening_and_range_limit(self):
        request = AuditRequest(MAY, (FeatureAuditSpec("Unresolved Indicator"),))
        result = AuditTools(self.client, request, EvidenceStore(), RevisionFinding).screen_feature(0)
        self.assertEqual(result.finding.category, "preliminary_screening")
        self.assertFalse(self.client.mock_calls)
        with self.assertRaises(ValueError):
            FeatureAuditSpec("GDP", GDP, DAY, date(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
