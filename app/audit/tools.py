"""Deterministic custom and demo audit tools built on FredClient."""

import calendar
import csv
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.audit.evidence import EvidenceStore
from app.audit.schemas import AvailabilityFinding, RevisionFinding, RiskStatus as Risk, ToolResult
from app.audit.risk_registry import scoped_status
from app.data.dataset_builder import FEATURES, component_dates, quarter_end, quarter_start, shift_month
from app.data.fred_client import FredError, HistoricalArchiveUnavailable, NetworkError, RateLimitError
from app.data.schemas import Availability, ObservationBatch, QueryMode


DEMO_ROOT = Path(__file__).resolve().parents[2] / "data" / "demo"
ARCHIVE_LIMIT = "First recorded release dates describe ALFRED archive evidence; original publication timing can differ."
RANGE_LIMIT = "The audit covers the requested single date or dates evidenced by returned rows and supplied values."
REVISION_LIMIT = "A latest value equal to the as-of value does not rule out intermediate revisions."
USAGE_LIMIT = "Actual usage is based on the supplied observations or vintage; external pipeline execution was not independently verified."


def classify_reported_revision(history, cutoff_batch, day, cutoff, vintage, cutoff_value, reported_value):
    """Classify a later snapshot using complete recorded version intervals."""
    if (history is None or history.series_id != cutoff_batch.series_id
            or history.retrieval.query_mode != QueryMode.REVISION_HISTORY
            or _measurement(history) != _measurement(cutoff_batch)):
        return "insufficient_history"
    versions = [row for row in history.observations if row.observation_date == day]
    at_cutoff = [row for row in versions if row.realtime_start <= cutoff <= row.realtime_end]
    at_vintage = [row for row in versions if row.realtime_start <= vintage <= row.realtime_end]
    if (len(at_cutoff) != 1 or len(at_vintage) != 1 or at_cutoff[0].value != cutoff_value
            or at_vintage[0].value != reported_value):
        return "insufficient_history"
    if at_vintage[0].realtime_start <= cutoff:
        return "previously_available_version"
    if any(row.realtime_start <= cutoff and row.value == reported_value for row in versions):
        return "repeated_value_ambiguous"
    return "verified_future_version"


def period_end(day: date, frequency: str) -> date | None:
    if frequency == "Daily":
        return day
    if frequency == "Monthly" and day.day == 1:
        return day.replace(day=calendar.monthrange(day.year, day.month)[1])
    if frequency == "Quarterly" and day == quarter_start(day):
        return quarter_end(day)
    if frequency == "Annual" and (day.month, day.day) == (1, 1):
        return date(day.year, 12, 31)
    return None


def _native_start(day: date, frequency: str) -> date:
    # FRED can return the observation for the period containing a mid-period start.
    if frequency == "Monthly":
        start, months = day.replace(day=1), 1
    elif frequency == "Quarterly":
        start, months = quarter_start(day), 3
    elif frequency == "Annual":
        start, months = date(day.year, 1, 1), 12
    else:
        return day
    return shift_month(start, months) if start < day else start


def revision_statistics(as_of: dict[date, Decimal], latest: dict[date, Decimal]) -> dict:
    matched = sorted(as_of.keys() & latest.keys())
    differences = [abs(latest[day] - as_of[day]) for day in matched]
    changed = sum(value != 0 for value in differences)
    return {"matched": len(matched), "changed": changed,
            "revision_rate": Decimal(changed) / len(matched) if matched else None,
            "mean_absolute_revision": sum(differences) / len(matched) if matched else None,
            "maximum_absolute_revision": max(differences, default=None),
            "changed_dates": [day for day, difference in zip(matched, differences, strict=True) if difference]}


class AuditTools:
    def __init__(self, client, request, store: EvidenceStore, finding_type, demo_root: Path = DEMO_ROOT):
        self.client, self.request, self.store = client, request, store
        self.finding_type, self.demo_root = finding_type, demo_root
        self._reads = {}

    def _evidence(self, index, mode, source, **fields):
        spec = self.request.features[index]
        defaults = {"series_id": spec.series_id, "observation_dates": (), "observed_values": (), "units": None,
                    "realtime_intervals": (), "retrieved_at": None, "limitations": (), "details": {}}
        return self.store.add(feature_index=index, forecast_cutoff=self.request.forecast_cutoff,
                              query_mode=mode, source=source, **(defaults | fields))

    def _read(self, index, mode, start=None, end=None, cutoff=None):
        spec = self.request.features[index]
        start, end = start or spec.observation_start, end or spec.observation_end
        cutoff = cutoff or self.request.forecast_cutoff
        key = index, mode, start, end, cutoff
        if key in self._reads:
            return self._reads[key]
        batch = None
        error = None
        try:
            if mode in ("as_of", "reported_vintage", "earlier_as_of", "comparison_vintage"):
                batch = self.client.get_as_of_observations(spec.series_id, start, end, cutoff)
            elif mode == "initial_release":
                batch = self.client.get_initial_releases(spec.series_id, start, end)
            elif mode == "latest":
                batch = self.client.get_latest_observations(spec.series_id, start, end)
            elif mode == "revision_history":
                batch = self.client.get_revision_history(spec.series_id, start)
        except HistoricalArchiveUnavailable:
            error = "historical_archive_unavailable"
        except (NetworkError, RateLimitError):
            error = "network_or_rate_limit_failure"
        except FredError:
            error = "api_failure"
        if batch is None:
            record = self._evidence(index, mode, "/fred/series/observations", observation_dates=(start, end),
                                    limitations=("The requested API evidence could not be retrieved.",),
                                    details={"status": error, "requested_vintage": cutoff, "observation_start": start,
                                             "observation_end": end})
        else:
            rows = batch.observations
            record = self._evidence(index, mode, batch.retrieval.source_endpoint,
                                    observation_dates=tuple(row.observation_date for row in rows),
                                    observed_values=tuple(row.value for row in rows), units=batch.metadata.units,
                                    realtime_intervals=tuple((row.realtime_start, row.realtime_end) for row in rows),
                                    retrieved_at=batch.retrieval.retrieved_at,
                                    limitations=(ARCHIVE_LIMIT,) if mode == "initial_release" else (),
                                    details={"requested_vintage": batch.retrieval.requested_as_of,
                                             "observation_start": start, "observation_end": end,
                                             "first_recorded_release_dates": tuple(row.first_recorded_release_date for row in rows)
                                             if mode == "initial_release" else ()})
        self._reads[key] = batch, record
        return batch, record

    def _finding(self, index, primary, records, category, risk, explanation, action, limitations,
                 *, start=None, end=None, terminal=True, verified_dates=()):
        spec = self.request.features[index]
        ids = tuple(dict.fromkeys((primary.evidence_id, *(record.evidence_id for record in records))))
        finding = self.finding_type(primary.series_id, start or spec.observation_start, end or spec.observation_end,
                                    self.request.forecast_cutoff, category, risk, ids, explanation, limitations, action,
                                    verified_dates)
        if terminal:
            self.store.attach(primary.evidence_id, finding)
        return ToolResult(ids, {"primary_evidence_id": primary.evidence_id, **primary.details}, finding)

    def screen_feature(self, index):
        spec = self.request.features[index]
        if spec.series_id or spec.demo_version:
            raise ValueError("Name-only screening requires an unresolved feature.")
        row = self._evidence(index, "name_only", "audit_request")
        return self._finding(index, row, (), "preliminary_screening", Risk.INSUFFICIENT_EVIDENCE,
                             "The feature name alone cannot establish historical availability or version use.",
                             "Resolve a public FRED series and specify its observation dates.",
                             ("This is a name-only screening.",))

    def inspect_first_releases(self, index):
        initial, record = self._read(index, "initial_release")
        lags = []
        if initial:
            for row in initial.observations:
                end = period_end(row.observation_date, initial.metadata.frequency)
                first = row.first_recorded_release_date
                lags.append({"observation_date": row.observation_date, "reference_period_end": end,
                             "first_recorded_release": first,
                             "lag_calendar_days": (first - end).days if first and end else None,
                             "lag_status": "calculated" if first and end else
                             "unsupported_frequency" if end is None else "release_date_unknown"})
        details = {"releases": lags, "status": record.details.get("status"), "limitations": (ARCHIVE_LIMIT,)}
        if not initial:
            return ToolResult((record.evidence_id,), details)
        derived = self._evidence(index, "publication_lag", record.source, observation_dates=record.observation_dates,
                                 observed_values=record.observed_values, units=record.units,
                                 realtime_intervals=record.realtime_intervals, retrieved_at=record.retrieved_at,
                                 limitations=record.limitations, details=details)
        return ToolResult((derived.evidence_id, record.evidence_id), details)

    def _dates(self, index, *batches):
        spec = self.request.features[index]
        days = set(day for day, _ in spec.actual_values)
        for batch in batches:
            if batch:
                days.update(row.observation_date for row in batch.observations)
        if spec.observation_start == spec.observation_end:
            days.add(spec.observation_start)
        return tuple(sorted(days))

    @staticmethod
    def _values(batch: ObservationBatch | None) -> dict:
        return {row.observation_date: row.value for row in batch.observations if not row.is_missing} if batch else {}

    def inspect_availability(self, index):
        spec = self.request.features[index]
        as_of, historical = self._read(index, "as_of")
        if as_of is None:
            return self._unavailable(index, historical)
        single_available = spec.observation_start == spec.observation_end and as_of.availability_on(
            spec.observation_start) == Availability.AVAILABLE
        initial, release = (None, None) if single_available else self._read(index, "initial_release")
        days = self._dates(index, as_of, initial)
        statuses = {str(day): as_of.availability_on(day, initial_releases=initial) for day in days}
        risk = Risk.INSUFFICIENT_EVIDENCE
        category = "availability_unverified"
        action = "Provide the actual source vintage and verify missing or unknown observation dates."
        if Availability.NOT_YET_AVAILABLE in statuses.values() or any(day > self.request.forecast_cutoff for day in days):
            risk, category = Risk.POTENTIAL_RISK, "observation_unavailable_by_cutoff"
            action = "Use an earlier eligible observation period or move the forecast cutoff."
        elif statuses and all(status == Availability.AVAILABLE for status in statuses.values()):
            category = "observations_available"
        elif Availability.MISSING_VALUE in statuses.values():
            category = "explicit_missing_value"
        elif days:
            category = "publication_timing_unknown"
        row = self._evidence(index, "availability_check", historical.source, observation_dates=days,
                             observed_values=tuple(self._values(as_of).get(day) for day in days),
                             units=as_of.metadata.units, retrieved_at=as_of.retrieval.retrieved_at,
                             limitations=(ARCHIVE_LIMIT, RANGE_LIMIT), details={"availability_by_date": statuses})
        records = [record for record in (historical, release) if record is not None]
        if spec.actual_vintage is not None or spec.actual_values:
            verified = self.verify_reported_usage(index)
            if verified.finding.risk_status in (Risk.CONFIRMED_LEAKAGE, Risk.NO_LEAKAGE_DETECTED):
                return verified
        explanation = ("Checked historical observations for the requested cutoff. "
                       + ", ".join(f"{status}: {count}" for status, count in _counts(statuses.values()).items())
                       if statuses else "No observation dates could be established from the archive.")
        return self._finding(index, row, records, category, risk, explanation, action,
                             (ARCHIVE_LIMIT, RANGE_LIMIT, "Historical availability does not establish actual usage."))

    def _unavailable(self, index, record):
        return self._finding(index, record, (), record.details["status"], Risk.INSUFFICIENT_EVIDENCE,
                             "The historical archive response does not establish the requested observations.",
                             "Retry an API failure or obtain independent historical release evidence.", record.limitations)

    def find_earlier_periods(self, index):
        spec = self.request.features[index]
        if spec.demo_version:
            row = self._demo(index, "point_in_time")
            quarter = row[0]["selected_quarter_start"]
            cutoff = self.request.forecast_cutoff
            valid = (row[0]["value_requested_as_of"] == str(cutoff)
                     and all(pair and pair[0] <= cutoff <= pair[1] for pair in row[1].realtime_intervals))
            ids = (row[1].evidence_id,)
            if valid:
                self.store.register_earlier_periods(index, ids, f"The saved eligible demo quarter starts on {quarter}.")
            return ToolResult(ids, {"eligible_demo_period": quarter if valid else None,
                                    "component_dates": row[1].observation_dates})
        end = min(spec.observation_start - timedelta(days=1), self.request.forecast_cutoff)
        start = end - timedelta(days=365)
        requested, _ = self._read(index, "as_of")
        if requested:
            start = _native_start(start, requested.metadata.frequency)
        as_of, record = self._read(index, "earlier_as_of", start, end)
        candidates = [row for row in as_of.observations if not row.is_missing and row.observation_date <= self.request.forecast_cutoff
                      and row.realtime_start <= self.request.forecast_cutoff <= row.realtime_end
                      and as_of.availability_on(row.observation_date) == Availability.AVAILABLE] if as_of else []
        correct_vintage = as_of is not None and as_of.retrieval.requested_as_of == self.request.forecast_cutoff
        if not correct_vintage:
            candidates = []
        eligible = [row.observation_date for row in candidates]
        details = {"eligible_native_observations": eligible[-12:][::-1], "lookback_days": 366,
                   "queried_observation_start": start, "queried_observation_end": end,
                   "status": record.details.get("status"), "scope": "Individual native-frequency observations.",
                   "alternative_status": ("verified" if eligible else
                                          "no_verified_alternative" if correct_vintage else
                                          record.details.get("status") or "unverified_vintage"),
                   "requested_as_of": self.request.forecast_cutoff}
        derived = self._evidence(index, "earlier_eligibility_check", record.source, observation_dates=tuple(eligible),
                                 observed_values=tuple(row.value for row in candidates),
                                 realtime_intervals=tuple((row.realtime_start, row.realtime_end) for row in candidates),
                                 units=record.units, retrieved_at=record.retrieved_at, details=details)
        ids = (derived.evidence_id, record.evidence_id)
        action = (f"The latest verified earlier native observation is dated {eligible[-1]}." if eligible else
                  "The 366-day search could not establish an eligible earlier native observation.")
        self.store.register_earlier_periods(index, ids, action)
        return ToolResult(ids, details)

    def compare_versions(self, index):
        as_of, historical = self._read(index, "as_of")
        if as_of is None:
            return self._unavailable(index, historical)
        vintage = self.request.features[index].comparison_vintage
        latest, current = self._read(index, "comparison_vintage", cutoff=vintage) if vintage else self._read(index, "latest")
        if latest is None:
            return self._unavailable(index, current)
        if _measurement(as_of) != _measurement(latest):
            row = self._evidence(index, "as_of_latest_comparison", historical.source,
                                 details={"as_of_measurement": _measurement(as_of), "latest_measurement": _measurement(latest)})
            return self._finding(index, row, (historical, current), "incompatible_vintage_metadata", Risk.INSUFFICIENT_EVIDENCE,
                                 "The cutoff and latest series metadata differ in units, frequency, or seasonal adjustment.",
                                 "Verify comparable historical definitions before measuring revisions.", (RANGE_LIMIT,))
        a, b = self._values(as_of), self._values(latest)
        stats = revision_statistics(a, b)
        stats["units"] = latest.metadata.units
        stats["comparison_vintage"] = vintage
        stats["comparisons"] = [{"observation_date": day, "forecast_cutoff": self.request.forecast_cutoff,
                                "point_in_time_value": a[day], "comparison_value": b[day],
                                "signed_difference": b[day] - a[day], "absolute_difference": abs(b[day] - a[day]),
                                "units": latest.metadata.units, "as_of_evidence_id": historical.evidence_id,
                                "comparison_evidence_id": current.evidence_id} for day in sorted(a.keys() & b.keys())]
        stats["latest_without_as_of_value"] = sorted(b.keys() - a.keys())
        row = self._evidence(index, "as_of_latest_comparison", historical.source,
                             observation_dates=tuple(sorted(a.keys() | b.keys())), units=latest.metadata.units,
                             retrieved_at=latest.retrieval.retrieved_at, details=stats, limitations=(REVISION_LIMIT,))
        risk = scoped_status(risk_detected=bool(stats["changed"]) and (vintage is None or vintage > self.request.forecast_cutoff))
        category = "historical_latest_difference" if stats["changed"] else "no_sampled_difference" if stats["matched"] else "no_comparable_versions"
        explanation = (f"Matched {stats['matched']} observations; {stats['changed']} differ between the cutoff and comparison vintage. "
                       "Dates without a valid cutoff value are excluded from the numeric comparison.")
        return self._finding(index, row, (historical, current), category, risk, explanation,
                             "Verify the actual data vintage before drawing a conclusion about usage.",
                             (REVISION_LIMIT, RANGE_LIMIT, "Version differences alone do not establish actual usage."))

    def revision_history(self, index, observation_date):
        spec = self.request.features[index]
        batch, record = self._read(index, "revision_history", observation_date, observation_date)
        if batch is None:
            if spec.observation_start == spec.observation_end:
                return self._unavailable(index, record)
            return ToolResult((record.evidence_id,), record.details)
        cutoff = self.request.forecast_cutoff
        rows = batch.observations
        later = [(row.realtime_start, row.realtime_end, row.value) for row in rows if row.realtime_start > cutoff]
        reference = next((row.value for row in rows if row.realtime_start <= cutoff <= row.realtime_end), None)
        changes = [(current.realtime_start, previous.value, current.value) for previous, current in zip(rows, rows[1:])
                   if current.realtime_start > cutoff and previous.value is not None and current.value is not None
                   and previous.value != current.value]
        unchanged = [current.realtime_start for previous, current in zip(rows, rows[1:])
                     if current.realtime_start > cutoff and previous.value is not None and previous.value == current.value]
        row = self._evidence(index, "recorded_version_check", record.source, observation_dates=(observation_date,),
                             units=batch.metadata.units, retrieved_at=batch.retrieval.retrieved_at,
                             details={"value_at_cutoff": reference, "versions_introduced_after_cutoff": later,
                                      "recorded_numeric_changes_after_cutoff": changes,
                                      "unchanged_numeric_versions_after_cutoff": unchanged})
        risk = scoped_status(risk_detected=bool(changes))
        return self._finding(index, row, (record,), "recorded_version_history", risk,
                             f"The archive records {len(later)} versions introduced after the cutoff and {len(changes)} numeric transitions after it."
                             + (" No valid cutoff value was established." if reference is None else ""),
                             "Compare the actual supplied vintage with the recorded version intervals.",
                             (ARCHIVE_LIMIT, "The version history cannot establish which value was used."),
                             start=observation_date, end=observation_date, terminal=spec.observation_start == spec.observation_end)

    def verify_reported_usage(self, index):
        spec = self.request.features[index]
        as_of, historical = self._read(index, "as_of")
        if as_of is None:
            return self._unavailable(index, historical)
        vintage = spec.actual_vintage
        values = dict(spec.actual_values)
        reported, vintage_record = self._read(index, "reported_vintage", cutoff=vintage) if vintage else (None, None)
        a, v = self._values(as_of), self._values(reported)
        single_available = spec.observation_start == spec.observation_end and spec.observation_start in a
        initial, release = (None, None) if single_available else self._read(index, "initial_release")
        days = tuple(sorted(values)) if values else self._dates(index, as_of, reported, initial)
        verified = tuple(day for day in days if vintage and reported and _measurement(as_of) == _measurement(reported)
                         and day in v and (day not in values or values[day] == v[day]))
        matching_vintage = bool(days and verified == days)
        publication = tuple(day for day in verified if day > self.request.forecast_cutoff or
                            as_of.availability_on(day, initial_releases=initial) == Availability.NOT_YET_AVAILABLE)
        revision = tuple(day for day in verified if day in a and a[day] != v[day])
        version_status, history_records = {}, []
        for day in verified:
            if self.finding_type is not RevisionFinding or day not in a:
                continue
            if vintage <= self.request.forecast_cutoff:
                version_status[day] = "verified_earlier_vintage"
                continue
            history, record = self._read(index, "revision_history", day, day)
            history_records.append(record)
            version_status[day] = classify_reported_revision(history, as_of, day, self.request.forecast_cutoff,
                                                            vintage, a[day], v[day])
        if self.finding_type is AvailabilityFinding:
            violation = publication
            safe = tuple(day for day in verified if day in a and day <= self.request.forecast_cutoff)
        else:
            violation = tuple(day for day, status in version_status.items() if status == "verified_future_version")
            safe = tuple(day for day, status in version_status.items()
                         if status in ("verified_earlier_vintage", "previously_available_version"))
        examined = ()
        if vintage and vintage > self.request.forecast_cutoff and violation:
            examined = violation
            category, risk = "actual_future_vintage", Risk.CONFIRMED_LEAKAGE
            category = "actual_observation_unavailable" if self.finding_type is AvailabilityFinding else category
            explanation = f"The reported vintage {vintage} supplies {len(examined)} verified value(s) that violate this specialist's cutoff constraint."
            action = "Replace the affected values with eligible cutoff-vintage observations."
        elif verified and safe == verified:
            examined = safe
            category, risk = "actual_vintage_verified", Risk.NO_LEAKAGE_DETECTED
            explanation = (f"Publication availability was verified for {len(examined)} supplied observation date(s)."
                           if self.finding_type is AvailabilityFinding else
                           f"The reported vintage {vintage} was verified for {len(examined)} observation date(s) by the cutoff.")
            action = "Retain the verified vintage evidence and audit the other model inputs independently."
        else:
            known_risk = bool(revision or any(day in a and a[day] != value for day, value in values.items()))
            category, risk = "actual_usage_unverified", Risk.POTENTIAL_RISK if known_risk else Risk.INSUFFICIENT_EVIDENCE
            explanation = "The supplied information cannot establish use of a cutoff-valid or a future value for the examined observations."
            action = "Provide the actual values and verifiable vintage for the observations used."
        details = {"reported_vintage": vintage, "reported_values": list(values.items()),
                   "structured_provenance_supplied": spec.actual_provenance is not None,
                   "matches_reported_vintage": matching_vintage, "verified_observation_dates": examined,
                   "publication_unavailable_dates": publication, "different_version_dates": revision,
                   "revision_provenance_by_date": {day.isoformat(): status for day, status in version_status.items()},
                   "unavailable_in_reported_form_at_cutoff": tuple(sorted(set(publication) | set(violation)))}
        row = self._evidence(index, "reported_usage_check", "audit_request_and_fred_snapshot", observation_dates=days,
                             observed_values=tuple(v.get(day) for day in days), units=as_of.metadata.units,
                             retrieved_at=reported.retrieval.retrieved_at if reported else None, details=details)
        records = tuple(record for record in (historical, vintage_record, release, *history_records) if record is not None)
        return self._finding(index, row, records, category, risk, explanation, action,
                             (USAGE_LIMIT, ARCHIVE_LIMIT, RANGE_LIMIT, "Only explicitly verified dates are covered by a usage conclusion."),
                             start=min(examined) if examined else None, end=max(examined) if examined else None,
                             verified_dates=examined)

    def _demo(self, index, version):
        spec = self.request.features[index]
        feature = next(feature for feature in FEATURES if feature.name == spec.name)
        with (self.demo_root / "feature_provenance.csv").open(newline="", encoding="utf-8") as file:
            rows = [row for row in csv.DictReader(file) if (row["forecast_cutoff"], row["dataset_version"], row["feature_name"])
                    == (str(self.request.forecast_cutoff), version, spec.name)]
        if len(rows) != 1 or rows[0]["series_id"] != feature.series_id or rows[0]["availability_status"] != "complete":
            raise ValueError("Complete demo evidence was not found for this feature and cutoff.")
        row = rows[0]
        days = tuple(map(date.fromisoformat, json.loads(row["component_observation_dates"])))
        if days != component_dates(feature, date.fromisoformat(row["selected_quarter_start"])):
            raise ValueError("The demo component dates do not match the documented transformation.")
        releases = tuple(date.fromisoformat(day) if day else None for day in json.loads(row["first_recorded_release_dates"]))
        intervals = tuple(tuple(map(date.fromisoformat, pair)) if pair else None for pair in json.loads(row["returned_realtime_intervals"]))
        values = tuple(Decimal(value) for value in json.loads(row["component_values"]))
        record = self._evidence(index, "cached_demo_provenance", "data/demo/feature_provenance.csv",
                                series_id=feature.series_id, observation_dates=days, observed_values=values,
                                units="Index 1982-1984=100" if spec.name == "inflation_yoy" else "Percent",
                                realtime_intervals=intervals, retrieved_at=datetime.fromisoformat(row["retrieval_timestamp"]),
                                limitations=(ARCHIVE_LIMIT, "Evidence applies only to this saved demo dataset."),
                                details={"version": version, "first_recorded_releases": releases,
                                         "transformation": row["transformation"], "selected_quarter": row["selected_quarter_start"],
                                         "transformed_feature_value": Decimal(row["final_feature_value"])})
        return row, record

    def inspect_demo(self, index):
        spec = self.request.features[index]
        cutoff = self.request.forecast_cutoff
        row, actual = self._demo(index, spec.demo_version)
        pit_row, pit = (row, actual) if spec.demo_version == "point_in_time" else self._demo(index, "point_in_time")
        pit_valid = (pit_row["value_requested_as_of"] == str(cutoff) and all(day <= cutoff for day in pit.observation_dates)
                     and len(pit.realtime_intervals) == len(pit.observation_dates)
                     and all(pair and pair[0] <= cutoff <= pair[1] for pair in pit.realtime_intervals)
                     and all(day is None or day <= cutoff for day in pit.details["first_recorded_releases"]))
        same_dates = actual.observation_dates == pit.observation_dates
        future_release = any(day and day > cutoff for day in actual.details["first_recorded_releases"])
        differences = (actual.details["transformed_feature_value"] - pit.details["transformed_feature_value"]
                       if same_dates and pit_valid else None)
        if self.finding_type is AvailabilityFinding:
            if future_release:
                risk, category = Risk.CONFIRMED_LEAKAGE, "demo_unavailable_component_used"
            elif same_dates and pit_valid:
                risk, category = Risk.NO_LEAKAGE_DETECTED, "demo_component_availability_verified"
            else:
                risk, category = Risk.INSUFFICIENT_EVIDENCE, "demo_availability_unverified"
        elif differences is not None and actual.observed_values != pit.observed_values:
            risk, category = Risk.CONFIRMED_LEAKAGE, "demo_revised_component_used"
        elif same_dates and pit_valid:
            risk, category = Risk.NO_LEAKAGE_DETECTED, "demo_component_versions_match"
        else:
            risk, category = Risk.INSUFFICIENT_EVIDENCE, "demo_versions_not_comparable"
        details = {**actual.details, "component_dates_match_pit": same_dates,
                   "latest_minus_pit_feature_value": differences, "feature_difference_units": "percentage_points"}
        comparison = self._evidence(index, "cached_demo_check", actual.source, series_id=actual.series_id,
                                    observation_dates=actual.observation_dates, observed_values=actual.observed_values,
                                    units=actual.units, realtime_intervals=actual.realtime_intervals,
                                    retrieved_at=actual.retrieved_at, limitations=actual.limitations, details=details)
        if self.finding_type is AvailabilityFinding and pit_valid and not same_dates:
            self.store.register_earlier_periods(
                index, (pit.evidence_id,), f"The saved eligible Point-in-time quarter starts on {pit_row['selected_quarter_start']}."
            )
        explanation = (f"The saved {spec.demo_version} feature was checked against historical demo evidence. "
                       f"Selected quarter: {row['selected_quarter_start']}. "
                       + (f"The same-date transformed feature difference is {differences} percentage points." if differences is not None else
                          "The available demo rows do not support a same-date numerical comparison."))
        return self._finding(index, comparison, (actual, pit), category, risk, explanation,
                             "Use the saved point-in-time components when the forecast cutoff must be enforced.",
                             actual.limitations, start=min(actual.observation_dates), end=max(actual.observation_dates))


def _counts(values):
    result = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return result


def _measurement(batch):
    return batch.metadata.units, batch.metadata.frequency, batch.metadata.seasonal_adjustment
