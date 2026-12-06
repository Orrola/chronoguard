"""Validate measurement scope, evidence identity, and usage-specific findings."""

import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal

from app.agents.context import AgentExecution, AuditPlan, ExecutionBudget, LeadRequest, RunContext
from app.agents.lead_agent import _parse_scope, _scope_match
from app.agents.report import build_report
from app.audit.evidence import EvidenceStore
from app.audit.risk_registry import risk_record
from app.audit.schemas import AuditRequest, AvailabilityFinding, FeatureAuditSpec, HistoricalAgentResult, RevisionFinding, RiskStatus, SpecialistAgentResult
from app.audit.tools import AuditTools
from app.audit.validation import ValidatedAudit
from app.data.forecast_schedule import ForecastScheduleSpec, generate_forecast_schedule
from app.data.schemas import QueryMode
from test_audit_tools import DAY, GDP, JUNE, MAY, MARCH, batch, datum, fred_fixture


class ReportValidationTests(unittest.TestCase):
    def fixture(self):
        ctx = RunContext(LeadRequest("Audit both dimensions."), ExecutionBudget())
        features = (FeatureAuditSpec("Real GDP growth", GDP, DAY), FeatureAuditSpec("Real GDP growth", GDP, DAY))
        ctx.plan = AuditPlan("custom", MAY, ("availability", "revision"), features)
        return ctx

    def execution(self, role, risk, index=1):
        store = EvidenceStore()
        record = store.add(feature_index=0, series_id=GDP, observation_dates=(DAY,), forecast_cutoff=MAY,
                           observed_values=(Decimal("1.6"),), units="Percent", realtime_intervals=((MAY, MAY),),
                           source="/fred/series/observations", retrieved_at=datetime.now(timezone.utc),
                           query_mode="as_of", limitations=(), details={})
        finding_cls = AvailabilityFinding if role == "availability" else RevisionFinding
        finding = finding_cls(GDP, DAY, DAY, MAY, "actual_vintage_verified", risk, (record.evidence_id,),
                              "Verified date.", (), "Review other dates.", (DAY,))
        result = SpecialistAgentResult(role, "offline-mock", "completed", 2, (), None, (finding,), (record,), ())
        stamp = datetime.now(timezone.utc)
        return AgentExecution(role, role, (index,), stamp, stamp, 0, 0, result)

    def test_subsets_map_to_global_ids_and_cross_dimension_risks_remain_visible(self):
        ctx = self.fixture()
        availability = self.execution("availability", RiskStatus.NO_LEAKAGE_DETECTED)
        revision = self.execution("revision", RiskStatus.POTENTIAL_RISK)
        for execution in (availability, revision):
            ctx.merge(execution, (ctx.plan.features[1],))
        report = build_report(ctx)
        self.assertEqual(report.features[1]["actual_leakage_status"], "POTENTIAL_RISK")
        self.assertEqual(report.features[1]["feature_eligibility"], "eligible_for_examined_dates")
        self.assertTrue(report.features[1]["availability_findings"])
        self.assertEqual(report.features[0]["revision_exposure"], "not_assessed")
        self.assertEqual({item.feature_index for item in ctx.evidence.values()}, {1})
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            ctx.merge(availability, (ctx.plan.features[1],))

    def test_wrong_cutoff_or_series_cannot_enter_shared_evidence(self):
        ctx = self.fixture()
        original = self.execution("revision", RiskStatus.CONFIRMED_LEAKAGE)
        for bad in (replace(original.result.evidence[0], series_id="GS10"),
                    replace(original.result.evidence[0], forecast_cutoff=MARCH)):
            execution = replace(original, result=replace(original.result, evidence=(bad,)))
            with self.assertRaises(ValueError):
                ctx.merge(execution, (ctx.plan.features[1],))
        self.assertFalse(ctx.evidence)

    def test_confirmed_revision_remains_visible_when_publication_is_verified(self):
        ctx = self.fixture()
        for role, risk in (("availability", RiskStatus.NO_LEAKAGE_DETECTED), ("revision", RiskStatus.CONFIRMED_LEAKAGE)):
            ctx.merge(self.execution(role, risk), (ctx.plan.features[1],))
        feature = build_report(ctx).features[1]
        self.assertEqual(feature["feature_eligibility"], "eligible_for_examined_dates")
        self.assertEqual(feature["actual_leakage_status"], "CONFIRMED_LEAKAGE")

    def historical_report(self, row_statuses, *, dimensions=("revision",), completed=True):
        feature = FeatureAuditSpec("Real GDP growth", GDP, usage="reported")
        spec = ForecastScheduleSpec(DAY, date(2024, 4, 1), "quarterly")
        audit = AuditRequest(None, (feature,), "custom", "historical_schedule", dimensions, schedule=spec)
        ctx = RunContext(LeadRequest("Audit the schedule.", audit), ExecutionBudget())
        ctx.plan = AuditPlan("custom", None, dimensions, (feature,), granularity="historical_schedule")
        schedule = generate_forecast_schedule(spec, (feature,))
        ctx.validation = ValidatedAudit(audit, "custom", schedule=schedule)
        store, rows = EvidenceStore(), []
        for row, (risk_status, availability, failures) in zip(schedule, row_statuses):
            record = store.add(feature_index=0, series_id=GDP, observation_dates=(row.observation_date,),
                               forecast_cutoff=row.forecast_cutoff, observed_values=(), units="Percent",
                               realtime_intervals=(), source="/fred/series/observations", retrieved_at=None,
                               query_mode="schedule_as_of", limitations=(), details={"schedule_identity": row.identity})
            ids = (record.evidence_id,)
            rows.append({"schedule": row, "availability": availability, "execution_failures": failures, "evidence_ids": ids,
                         "risk": risk_record("R02", status=risk_status, feature_index=0, evidence_ids=ids)})
        unexamined = tuple(row.identity for row in schedule[len(rows):])
        status = "completed" if completed and not unexamined else "partially_completed"
        result = HistoricalAgentResult("Revision Auditor", "offline-mock", status,
                                       0, (), None, (), store.records(), (), tuple(rows), {}, unexamined)
        stamp = datetime.now(timezone.utc)
        ctx.merge(AgentExecution("revision", "revision", (0,), stamp, stamp, 0, 0, result), ())
        return build_report(ctx)

    def test_partial_historical_risks_keep_only_supported_whole_request_conclusions(self):
        cases = (
            (RiskStatus.NO_LEAKAGE_DETECTED, "available", (), RiskStatus.INSUFFICIENT_EVIDENCE),
            (RiskStatus.CONFIRMED_LEAKAGE, "available", (), RiskStatus.CONFIRMED_LEAKAGE),
            (RiskStatus.POTENTIAL_RISK, "available", (), RiskStatus.POTENTIAL_RISK),
            (RiskStatus.INSUFFICIENT_EVIDENCE, "unknown", (), RiskStatus.INSUFFICIENT_EVIDENCE),
            (RiskStatus.INSUFFICIENT_EVIDENCE, "api_failure", ("as_of",), RiskStatus.INSUFFICIENT_EVIDENCE),
        )
        for examined, availability, failures, aggregate in cases:
            with self.subTest(examined=examined, availability=availability):
                report = self.historical_report(((examined, availability, failures),))
                feature = report.features[0]
                risk = feature["risks"]["R02"]
                self.assertEqual(feature["actual_leakage_status"], aggregate)
                self.assertEqual(risk["status"], aggregate)
                self.assertEqual(risk["examined_status"], examined)
                self.assertEqual(risk["examined_observation_dates"], (DAY,))
                self.assertEqual(risk["unexamined_schedule_identities"], ("0:2024-04-01",))
                self.assertEqual(risk["verified_safe_schedule_identities"],
                                 ("0:2024-01-01",) if examined == RiskStatus.NO_LEAKAGE_DETECTED else ())

    def test_unresolved_rows_or_requested_dimensions_prevent_complete_safety(self):
        safe = (RiskStatus.NO_LEAKAGE_DETECTED, "available", ())
        for unresolved in ((RiskStatus.INSUFFICIENT_EVIDENCE, "unknown", ()),
                           (RiskStatus.NO_LEAKAGE_DETECTED, "available", ("comparison",))):
            with self.subTest(unresolved=unresolved):
                feature = self.historical_report((safe, unresolved)).features[0]
                self.assertEqual(feature["actual_leakage_status"], RiskStatus.INSUFFICIENT_EVIDENCE)
                self.assertEqual(feature["risks"]["R02"]["unresolved_schedule_identities"], ("0:2024-04-01",))
        result = self.historical_report((safe, safe)).features[0]
        self.assertEqual(result["actual_leakage_status"], RiskStatus.NO_LEAKAGE_DETECTED)
        late = self.historical_report((safe, safe), completed=False).features[0]
        self.assertEqual(late["actual_leakage_status"], RiskStatus.INSUFFICIENT_EVIDENCE)
        self.assertEqual(late["risks"]["R02"]["examined_status"], RiskStatus.NO_LEAKAGE_DETECTED)
        with_unexamined_dimension = self.historical_report((safe, safe), dimensions=("availability", "revision")).features[0]
        self.assertEqual(with_unexamined_dimension["risks"]["R01"]["examined_status"], "not_assessed")
        self.assertEqual(with_unexamined_dimension["actual_leakage_status"], RiskStatus.INSUFFICIENT_EVIDENCE)

    def test_unqualified_gdp_and_materially_wrong_measurements_are_ambiguous(self):
        real = batch(QueryMode.METADATA, []).metadata
        nominal = replace(real, series_id="GDP", title="Gross Domestic Product", units="Billions of Dollars")
        self.assertFalse(_scope_match("Audit GDP.", FeatureAuditSpec("GDP", "GDP", DAY), nominal))
        self.assertFalse(_scope_match("Audit real GDP growth.", FeatureAuditSpec("Real GDP growth", "GDP", DAY), nominal))
        self.assertTrue(_scope_match("Audit real GDP growth.", FeatureAuditSpec("Real GDP growth", GDP, DAY), real))
        cpi = replace(real, series_id="CPIAUCSL", title="Consumer Price Index", units="Index 1982-1984=100")
        self.assertFalse(_scope_match("Audit inflation.", FeatureAuditSpec("Inflation", "CPIAUCSL", DAY), cpi))

    def test_proposed_usage_and_cutoff_role_cannot_be_invented(self):
        args = {"mode": "custom", "cutoff": str(MAY), "dimensions": ["revision"], "features": [
            {"name": "real GDP growth", "series_id": GDP, "observation_start": str(DAY),
             "actual_vintage": str(JUNE), "actual_values": [{"date": str(DAY), "value": "1.3"}]}]}
        proposed = RunContext(LeadRequest("Could I use the June 1, 2024 vintage for Q1 2024 real GDP growth (1.3%) in a forecast made on May 1, 2024?"), ExecutionBudget())
        with self.assertRaisesRegex(ValueError, "hypothetical"):
            _parse_scope(args, proposed)
        reported = RunContext(LeadRequest("I used the June 1, 2024 vintage for Q1 2024 real GDP growth (1.3%) in a forecast made on May 1, 2024."), ExecutionBudget())
        plan = _parse_scope(args, reported)
        self.assertEqual(plan.features[0].actual_values, ((DAY, Decimal("1.3")),))
        with self.assertRaisesRegex(ValueError, "replace"):
            _parse_scope({**args, "cutoff": str(JUNE)}, reported)

    def test_reported_usage_is_limited_to_exact_verified_dates(self):
        request = AuditRequest(MAY, (FeatureAuditSpec("GDP", GDP, DAY, date(2024, 4, 1),
                                                       ((DAY, Decimal("1.6")),), MAY),))
        result = AuditTools(fred_fixture(), request, EvidenceStore(), RevisionFinding).verify_reported_usage(0)
        self.assertEqual(result.finding.risk_status, RiskStatus.NO_LEAKAGE_DETECTED)
        self.assertEqual((result.finding.observation_start, result.finding.observation_end), (DAY, DAY))
        self.assertEqual(result.finding.verified_observation_dates, (DAY,))

    def test_revision_difference_is_not_publication_unavailability(self):
        request = AuditRequest(MAY, (FeatureAuditSpec("GDP", GDP, DAY, actual_vintage=JUNE,
                                                       actual_values=((DAY, Decimal("1.3")),)),))
        availability = AuditTools(fred_fixture(), request, EvidenceStore(), AvailabilityFinding).inspect_availability(0)
        revision = AuditTools(fred_fixture(), request, EvidenceStore(), RevisionFinding).verify_reported_usage(0)
        self.assertEqual(availability.finding.risk_status, RiskStatus.NO_LEAKAGE_DETECTED)
        self.assertFalse(availability.details["publication_unavailable_dates"])
        self.assertEqual(revision.finding.risk_status, RiskStatus.CONFIRMED_LEAKAGE)

    def test_unsupported_period_end_and_earlier_evidence_has_values_and_cutoff(self):
        client = fred_fixture()
        releases = client.get_initial_releases.return_value
        client.get_initial_releases.return_value = replace(releases, metadata=replace(releases.metadata, frequency="Weekly"))
        prior = date(2023, 10, 1)
        def historical(series, start, end, cutoff):
            observations = [replace(datum("3.4", MARCH, MARCH), observation_date=prior)] if end < DAY else []
            return batch(QueryMode.AS_OF, observations, cutoff, start, end)
        client.get_as_of_observations.side_effect = historical
        store = EvidenceStore()
        tools = AuditTools(client, AuditRequest(MARCH, (FeatureAuditSpec("GDP", GDP, DAY),)), store, AvailabilityFinding)
        lag = tools.inspect_first_releases(0).details["releases"][0]
        self.assertEqual(lag["lag_status"], "unsupported_frequency")
        self.assertIsNone(lag["lag_calendar_days"])
        earlier = tools.find_earlier_periods(0)
        record = next(row for row in store.records() if row.evidence_id == earlier.evidence_ids[0])
        self.assertEqual((record.forecast_cutoff, record.observation_dates, record.observed_values), (MARCH, (prior,), (Decimal("3.4"),)))


if __name__ == "__main__":
    unittest.main()
