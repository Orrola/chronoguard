"""Offline checks for historical batch evidence and statistics."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.context import ScopedFred, VerifiedReads
from app.agents.runtime import ModelCall, run_historical_specialist
from app.audit.historical_statistics import availability_statistics, revision_statistics
from app.audit.historical_tools import investigate_schedule
from app.audit.schemas import AuditRequest, FeatureAuditSpec, RiskStatus
from app.data.forecast_schedule import ForecastScheduleSpec, generate_forecast_schedule
from app.data.fred_client import HistoricalLimitExceeded, NetworkError
from app.data.schemas import QueryMode
from test_audit_tools import DAY, FIRST, FIRST_END, GDP, MARCH, MAY, NEXT, STAMP, batch, datum
from test_specialist_agents import MockBackend


class HistoricalAuditTests(TestCase):
    def setUp(self):
        self.feature = FeatureAuditSpec("Real GDP Growth", GDP, usage="proposed")
        self.client = Mock()
        self.client.get_initial_releases.return_value = batch(QueryMode.INITIAL_RELEASE,
                                                              [datum("1.6", FIRST, FIRST_END, FIRST)])
        self.client.get_latest_observations.return_value = batch(QueryMode.LATEST, [datum("1.4", STAMP.date(), STAMP.date())])
        self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY,
            [datum("1.6", FIRST, FIRST_END), datum("1.3", NEXT, date.max)])
        self.client.get_as_of_observations.return_value = batch(QueryMode.AS_OF, [], MARCH)
        self.progress = Mock()

    def run_batch(self, role="availability", *, offset=0, end=DAY, full=False, client=None):
        schedule = ForecastScheduleSpec(DAY, end, "quarterly", offset)
        request = AuditRequest(None, (self.feature,), "custom", "historical_schedule", (role,),
                               "full_feature_audit" if full else "quick_check", schedule)
        rows = generate_forecast_schedule(schedule, request.features)
        return investigate_schedule(client or self.client, request, rows, role, monotonic() + 5, self.progress)

    def test_publication_lag_and_explicit_unavailability(self):
        result, store = self.run_batch()
        row = result["rows"][0]
        self.assertEqual((row["availability"], row["eligibility"], row["publication_lag_days"]),
                         ("not_yet_available", "not_eligible", 25))
        self.assertEqual(row["risk"]["status"], RiskStatus.POTENTIAL_RISK)
        self.assertEqual(set(row["evidence_ids"]), {record.evidence_id for record in store.records()})
        self.progress.assert_any_call("historical_progress", completed=1, requested=1, schedule_identity="0:2024-01-01")

    def test_unknown_publication_date_is_not_imputed(self):
        self.client.get_initial_releases.return_value = batch(QueryMode.INITIAL_RELEASE, [])
        row = self.run_batch()[0]["rows"][0]
        self.assertEqual(row["availability"], "unknown")
        self.assertIsNone(row["publication_lag_days"])
        self.assertEqual(row["risk"]["status"], RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_full_audit_alternative_is_latest_eligible_by_original_cutoff(self):
        eligible = replace(datum("3.4", MARCH, MARCH), observation_date=date(2023, 10, 1))
        older = replace(eligible, observation_date=date(2023, 7, 1))
        future = replace(eligible, observation_date=date(2023, 12, 1), realtime_start=MAY, realtime_end=MAY)
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [], MARCH),
            batch(QueryMode.AS_OF, [older, eligible, future], MARCH)]
        row = self.run_batch(full=True)[0]["rows"][0]
        self.assertEqual(row["alternative_status"], "verified")
        self.assertEqual(row["eligible_alternative"]["observation_date"], eligible.observation_date)
        self.assertEqual(row["eligible_alternative"]["value"], Decimal("3.4"))
        self.assertEqual(row["eligible_alternative"]["forecast_cutoff"], MARCH)

    def test_full_audit_reports_no_verified_alternative(self):
        row = self.run_batch(full=True)[0]["rows"][0]
        self.assertEqual(row["alternative_status"], "no_verified_alternative")
        self.assertIsNone(row["eligible_alternative"])
        self.assertEqual(self.client.get_as_of_observations.call_count, 2)

    def test_alternative_fetch_failure_is_kept_with_available_primary_evidence(self):
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [], MARCH),
                                                        NetworkError("Test outage")]
        result, store = self.run_batch(full=True)
        row = result["rows"][0]
        self.assertEqual(row["availability"], "not_yet_available")
        self.assertEqual(row["alternative_status"], "api_failure")
        self.assertEqual(row["execution_failures"], ("eligible_alternative",))
        self.assertIsNone(row["eligible_alternative"])
        self.assertIn("api_failure", {record.details["status"] for record in store.records()})

    def test_partial_budget_identifies_unexamined_pairs(self):
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [], MARCH),
                                                        HistoricalLimitExceeded("budget reached")]
        result, _ = self.run_batch(end=date(2024, 4, 1))
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["unexamined"], ("0:2024-04-01",))
        self.assertEqual(result["summaries"][0]["statistics"]["unexamined"], 1)
        self.assertTrue(result["issues"])

    def test_specialist_deadline_retains_completed_evidence_with_partial_status(self):
        clock = Mock(return_value=100)
        deadline = 110
        spec = ForecastScheduleSpec(DAY, DAY, "quarterly")
        request = AuditRequest(None, (self.feature,), "custom", "historical_schedule", ("availability",), schedule=spec)
        schedule = generate_forecast_schedule(spec, request.features)

        def submit_after_deadline(feedback):
            clock.return_value = deadline + 1
            return ModelCall("submit_historical", {"batch_evidence_id": feedback[0][1]["batch_evidence_id"]})

        backend = MockBackend(ModelCall("investigate_schedule", {}), submit_after_deadline)
        with patch("app.agents.runtime.monotonic", clock), patch("app.audit.historical_tools.monotonic", clock):
            result = run_historical_specialist(backend, self.client, request, schedule, "availability", deadline=deadline)
        self.assertEqual(result.status, "partially_completed")
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.unexamined, ())
        self.assertTrue(result.rows[0]["evidence_ids"])

    def test_availability_denominator_excludes_archive_unknown_and_failures(self):
        statuses = ("available", "not_yet_available", "explicit_missing", "archive_unavailable", "unknown", "api_failure")
        rows = [{"availability": status, "publication_lag_days": lag}
                for status, lag in zip(statuses, (25, 29, None, None, None, None), strict=True)]
        statistics = availability_statistics(rows, 7)
        self.assertEqual(statistics["historical_availability_rate"], Decimal(1) / 3)
        self.assertEqual(statistics["evidence_coverage_rate"], Decimal(3) / 7)
        self.assertEqual((statistics["lag_sample_size"], statistics["lag_mean_days"], statistics["lag_p95_days"]), (2, 27, 29))

    def test_revision_signed_comparison_and_eligible_stale_vintage(self):
        self.feature = replace(self.feature, usage="reported", actual_vintage=MAY, actual_values=((DAY, Decimal("1.6")),))
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY),
            batch(QueryMode.AS_OF, [datum("1.3", NEXT, NEXT)], NEXT)]
        row = self.run_batch("revision", offset=60)[0]["rows"][0]
        self.assertTrue(row["comparison_possible"])
        self.assertEqual((row["signed_difference"], row["absolute_difference"]), (Decimal("0.1"), Decimal("0.1")))
        self.assertEqual(row["eligible_historical_version"]["value"], Decimal("1.3"))
        self.assertEqual(row["risk"]["status"], RiskStatus.NO_LEAKAGE_DETECTED)

    def test_revision_missing_baseline_does_not_create_a_numeric_difference(self):
        row = self.run_batch("revision")[0]["rows"][0]
        self.assertIsNone(row["signed_difference"])
        self.assertFalse(row["comparison_possible"])
        self.assertEqual(row["risk"]["status"], RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_historical_revision_verifies_reported_future_value(self):
        self.feature = replace(self.feature, usage="reported", actual_vintage=NEXT, actual_values=((DAY, Decimal("1.3")),))
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.3", NEXT, NEXT)], NEXT),
            batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY)]
        row = self.run_batch("revision", offset=31)[0]["rows"][0]
        self.assertEqual(row["risk"]["status"], RiskStatus.CONFIRMED_LEAKAGE)
        self.assertEqual(row["eligible_historical_version"]["value"], Decimal("1.6"))
        self.assertEqual(row["reported_revision_provenance"], "verified_future_version")

    def test_historical_revision_distinguishes_repeated_and_unverifiable_values(self):
        self.feature = replace(self.feature, usage="reported", actual_vintage=NEXT, actual_values=((DAY, Decimal("1.3")),))
        for recurrence in (True, False):
            with self.subTest(recurrence=recurrence):
                self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.3", NEXT, NEXT)], NEXT),
                    batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY)]
                versions = [datum("1.3", DAY, date(2024, 4, 24)), datum("1.6", FIRST, FIRST_END), datum("1.3", NEXT, date.max)]
                self.client.get_revision_history.side_effect = None if recurrence else NetworkError("Test outage")
                self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY, versions)
                result, store = self.run_batch("revision", offset=31)
                row = result["rows"][0]
                self.assertEqual(row["risk"]["status"], RiskStatus.POTENTIAL_RISK)
                self.assertEqual(row["reported_revision_provenance"],
                                 "repeated_value_ambiguous" if recurrence else "insufficient_history")
                self.assertEqual(row["execution_failures"], () if recurrence else ("revision_history",))
                record = next(record for record in store.records() if record.query_mode == "schedule_revision_history")
                self.assertIn(record.evidence_id, row["evidence_ids"])
                self.assertEqual(len(record.realtime_intervals), 3 if recurrence else 0)

    def test_historical_later_snapshot_can_preserve_previously_available_information(self):
        self.feature = replace(self.feature, usage="reported", actual_vintage=NEXT, actual_values=((DAY, Decimal("1.6")),))
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.6", NEXT, NEXT)], NEXT),
            batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY)]
        self.client.get_revision_history.return_value = batch(QueryMode.REVISION_HISTORY, [datum("1.6", FIRST, date.max)])
        row = self.run_batch("revision", offset=31)[0]["rows"][0]
        self.assertEqual(row["reported_revision_provenance"], "previously_available_version")
        self.assertEqual(row["risk"]["status"], RiskStatus.NO_LEAKAGE_DETECTED)

    def test_explicit_comparison_vintage_can_have_unchanged_endpoint(self):
        self.feature = replace(self.feature, comparison_vintage=NEXT)
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.6", NEXT, NEXT)], NEXT),
            batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY)]
        result = self.run_batch("revision", offset=31)[0]
        row = result["rows"][0]
        self.assertEqual(row["signed_difference"], 0)
        self.assertEqual(row["comparison_vintage"], NEXT)
        self.assertEqual(result["summaries"][0]["statistics"]["unchanged"], 1)
        self.client.get_latest_observations.assert_not_called()

    def test_earlier_comparison_vintage_can_differ_without_future_exposure(self):
        self.feature = replace(self.feature, comparison_vintage=MAY)
        self.client.get_as_of_observations.side_effect = [batch(QueryMode.AS_OF, [datum("1.6", MAY, MAY)], MAY),
            batch(QueryMode.AS_OF, [datum("1.3", NEXT, NEXT)], NEXT)]
        row = self.run_batch("revision", offset=60)[0]["rows"][0]
        self.assertEqual(row["signed_difference"], Decimal("0.3"))
        self.assertEqual(row["comparison_vintage"], MAY)
        self.assertEqual(row["risk"]["status"], RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_revision_statistics_and_incompatible_units(self):
        rows = [{"availability": "available", "as_of_lookup_status": "verified",
                 "signed_difference": Decimal(value), "units": "Index"}
                for value in ("0", "0.4", "-0.2")]
        rows.append({"availability": "archive_unavailable", "as_of_lookup_status": "archive_unavailable",
                     "signed_difference": None, "units": None})
        statistics = revision_statistics(rows, 4)
        self.assertEqual((statistics["matched"], statistics["changed"], statistics["unchanged"]), (3, 2, 1))
        self.assertEqual(statistics["upward_share"], Decimal(1) / 3)
        self.assertEqual(statistics["mean_absolute_difference"], Decimal("0.2"))
        self.assertEqual(statistics["comparison_coverage_rate"], Decimal("0.75"))
        rows[1]["units"] = "Percent"
        self.assertIsNone(revision_statistics(rows, 4)["mean_absolute_difference"])

    def test_archive_query_evidence_and_comparison_coverage_are_distinct(self):
        states = (("available", "verified", Decimal("0")), ("unknown", "verified", None),
                  ("explicit_missing", "verified", None), ("outside_coverage", "verified", None),
                  ("archive_unavailable", "archive_unavailable", None), ("api_failure", "api_failure", None))
        rows = [{"availability": state, "as_of_lookup_status": lookup, "signed_difference": difference, "units": "Percent"}
                for state, lookup, difference in states]
        statistics = revision_statistics(rows, 8)
        self.assertEqual(statistics["successful_archive_queries"], 4)
        self.assertEqual(statistics["ascertainable_observations"], 2)
        self.assertEqual(statistics["unknown_availability"], 1)
        self.assertEqual(statistics["archive_query_failures"], 1)
        self.assertEqual(statistics["unexamined"], 2)
        self.assertEqual(statistics["archive_query_coverage_rate"], Decimal("0.5"))
        self.assertEqual(statistics["archive_coverage_rate"], Decimal("0.25"))
        self.assertEqual(statistics["comparison_coverage_rate"], Decimal("0.125"))

    def test_revision_coverage_zero_denominators(self):
        for requested in (0, 2):
            with self.subTest(requested=requested):
                statistics = revision_statistics([], requested)
                for key in ("archive_query_coverage_rate", "archive_coverage_rate", "comparison_coverage_rate"):
                    self.assertEqual(statistics[key], 0 if requested else None)
                self.assertIsNone(statistics["difference_rate"])
                self.assertIsNone(statistics["upward_share"])
                self.assertEqual(statistics["unexamined"], requested)

    def test_two_specialists_reuse_only_identical_historical_reads(self):
        cache = VerifiedReads()
        left = ScopedFred(self.client, cache, monotonic() + 5)
        second = Mock()
        second.get_latest_observations.return_value = self.client.get_latest_observations.return_value
        right = ScopedFred(second, cache, monotonic() + 5)
        a = self.run_batch(client=left)[0]["rows"][0]
        b = self.run_batch("revision", client=right)[0]["rows"][0]
        self.assertEqual(a["schedule"].identity, b["schedule"].identity)
        self.client.get_as_of_observations.assert_called_once()
        second.get_as_of_observations.assert_not_called()
        right.get_as_of_observations(GDP, DAY, DAY, MAY)
        second.get_as_of_observations.assert_called_once_with(GDP, DAY, DAY, MAY)
