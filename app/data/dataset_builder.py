"""Construct aligned quarterly forecast datasets from recorded FRED observations."""

import calendar
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.data.schemas import Observation, ObservationBatch, QueryMode


FIRST_CUTOFF = date(2015, 3, 31)
LAST_CUTOFF = date(2025, 9, 30)
TARGET_DATA_END = date(2025, 12, 31)
EXPECTED_ROWS = 43
LOOKBACK_QUARTERS = 4
VERSIONS = ("naive", "lag_adjusted", "point_in_time")
TARGET_SERIES = "GS10"
TARGET_COLUMN = "realized_target_gs10"
OCTOBER_2025 = date(2025, 10, 1)


@dataclass(frozen=True)
class Feature:
    name: str
    series_id: str
    transformation: str


FEATURES = (
    Feature("gdp_growth", "A191RL1Q225SBEA", "native_quarterly_annualized_growth"),
    Feature("inflation_yoy", "CPIAUCSL", "quarter_end_month_cpi_yoy_percent_change"),
    Feature("unemployment_rate", "UNRATE", "mean_of_three_months"),
    Feature("federal_funds_rate", "FEDFUNDS", "mean_of_three_months"),
)


def shift_month(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def quarter_start(day: date) -> date:
    return date(day.year, ((day.month - 1) // 3) * 3 + 1, 1)


def quarter_end(start: date) -> date:
    last_month = shift_month(start, 2)
    return last_month.replace(day=calendar.monthrange(last_month.year, last_month.month)[1])


def forecast_cutoffs(first: date = FIRST_CUTOFF, last: date = LAST_CUTOFF) -> tuple[date, ...]:
    if first > last or any(day != quarter_end(quarter_start(day)) for day in (first, last)):
        raise ValueError("Forecast cutoffs must be ordered calendar quarter-end dates.")
    cutoffs = []
    quarter = quarter_start(first)
    while quarter_end(quarter) <= last:
        cutoffs.append(quarter_end(quarter))
        quarter = shift_month(quarter, 3)
    return tuple(cutoffs)


def quarter_months(quarter: date) -> tuple[date, ...]:
    return tuple(shift_month(quarter, offset) for offset in range(3))


def component_dates(feature: Feature, quarter: date) -> tuple[date, ...]:
    if feature.name == "gdp_growth":
        return (quarter,)
    if feature.name == "inflation_yoy":
        return shift_month(quarter, 2), shift_month(quarter, -10)
    return quarter_months(quarter)


def snapshot_start(feature: Feature, cutoff: date) -> date:
    oldest = shift_month(quarter_start(cutoff), -3 * LOOKBACK_QUARTERS)
    return min(component_dates(feature, oldest))


@dataclass(frozen=True)
class Read:
    batch: ObservationBatch | None = None
    issue: str = ""
    rows: dict[date, Observation] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if (self.batch is None) == (not self.issue):
            raise ValueError("A data read must contain either a batch or an issue.")
        rows = {} if self.batch is None else {row.observation_date: row for row in self.batch.observations}
        object.__setattr__(self, "rows", rows)

    @property
    def retrieved_at(self):
        return self.batch.retrieval.retrieved_at.isoformat() if self.batch else None


@dataclass(frozen=True)
class Inputs:
    latest: dict[str, Read]
    initial: dict[str, Read]
    snapshots: dict[tuple[str, date], Read]


@dataclass(frozen=True)
class Selection:
    quarter: date | None
    status: str
    reason: str = ""
    rejected: tuple[dict, ...] = ()


def select_quarter(feature: Feature, cutoff: date, snapshot: Read, initial: Read) -> Selection:
    if snapshot.batch is None:
        return Selection(None, "snapshot_unavailable", snapshot.issue)
    retrieval = snapshot.batch.retrieval
    if (retrieval.query_mode != QueryMode.AS_OF or retrieval.requested_as_of != cutoff
            or snapshot.batch.series_id != feature.series_id):
        return Selection(None, "invalid_snapshot", "Read does not match the requested series and historical cutoff.")

    rejected = []
    for lag in range(LOOKBACK_QUARTERS + 1):
        quarter = shift_month(quarter_start(cutoff), -3 * lag)
        missing, uncertain = [], []
        for day in component_dates(feature, quarter):
            row = snapshot.rows.get(day)
            release = first_release(initial, day)
            if not snapshot.batch.observation_start <= day <= snapshot.batch.observation_end or day > cutoff:
                uncertain.append(f"{day}: outside verified snapshot range")
            elif row and not row.realtime_start <= cutoff <= row.realtime_end:
                uncertain.append(f"{day}: returned validity interval excludes cutoff")
            elif row and row.is_missing:
                missing.append(f"{day}: explicit missing value in snapshot")
            elif row and release and release > cutoff:
                uncertain.append(f"{day}: snapshot conflicts with first recorded release {release}")
            elif row is None and release and release > cutoff:
                missing.append(f"{day}: first recorded release {release} follows cutoff")
            elif row is None:
                uncertain.append(f"{day}: absent from snapshot, publication timing unverified at cutoff")
        if not missing and not uncertain:
            reason = f"Skipped {lag} newer quarter(s); see rejected quarters." if lag else ""
            return Selection(quarter, "selected", reason, tuple(rejected))
        rejected.append({"quarter_start": quarter, "reasons": missing + uncertain})
        if uncertain and not missing:
            return Selection(None, "archive_evidence_incomplete", "; ".join(uncertain), tuple(rejected))

    return Selection(None, "lookback_exhausted", "No eligible quarter within the lookback.", tuple(rejected))


def first_release(initial: Read, day: date) -> date | None:
    row = initial.rows.get(day)
    return row.first_recorded_release_date if row else None


def transform(rows: tuple[Observation | None, ...], method: str) -> tuple[Decimal | None, str]:
    if any(row is None or row.is_missing for row in rows):
        return None, "Required observations are missing."
    values = tuple(row.value for row in rows if row is not None)
    if method == "native_quarterly_annualized_growth":
        current, = values
        return current, ""
    if method == "quarter_end_month_cpi_yoy_percent_change":
        current, prior = values
        if prior == 0:
            return None, "Prior-year CPI is zero."
        return (current - prior) / prior * 100, ""
    if method == "mean_of_three_months":
        first, second, third = values
        return (first + second + third) / 3, ""
    raise ValueError("Unknown feature transformation.")


def json_array(values) -> str:
    return json.dumps(list(values), default=str, ensure_ascii=True, separators=(",", ":"))


def values_of(rows) -> str:
    return json_array(row.value if row else None for row in rows)


def intervals_of(rows) -> str:
    return json_array((row.realtime_start, row.realtime_end) if row else None for row in rows)


def complete_value(days, rows, read: Read, method: str) -> tuple[Decimal | None, str, str]:
    if read.batch is None:
        return None, "source_unavailable", read.issue
    missing = [f"{day}: {'explicit missing value' if row else 'observation absent'}"
               for day, row in zip(days, rows, strict=True) if row is None or row.is_missing]
    if missing:
        return None, "missing_components", "; ".join(missing)
    value, issue = transform(rows, method)
    return value, "invalid_transformation" if issue else "complete", issue


def feature_record(cutoff: date, version: str, feature: Feature, selection: Selection,
                   value_read: Read, snapshot: Read, initial: Read) -> dict:
    quarter = selection.quarter
    days = component_dates(feature, quarter) if quarter else ()
    rows = tuple(value_read.rows.get(day) for day in days)
    snapshot_rows = tuple(snapshot.rows.get(day) for day in days) if version != "naive" else ()
    if quarter is None:
        value, status, issue = None, selection.status, selection.reason
    else:
        value, status, issue = complete_value(days, rows, value_read, feature.transformation)
    retrieval = value_read.batch.retrieval if value_read.batch and days else None
    return {
        "forecast_cutoff": cutoff, "dataset_version": version, "feature_name": feature.name,
        "series_id": feature.series_id, "selected_quarter_start": quarter,
        "selected_quarter_end": quarter_end(quarter) if quarter else None,
        "quarters_behind_cutoff": ((cutoff.year - quarter.year) * 12 + cutoff.month - quarter.month) // 3
        if quarter else None,
        "component_observation_dates": json_array(days), "component_values": values_of(rows),
        "requested_as_of": cutoff if version != "naive" else None,
        "value_requested_as_of": retrieval.requested_as_of if retrieval else None,
        "returned_realtime_intervals": intervals_of(rows),
        "first_recorded_release_dates": json_array(first_release(initial, day) for day in days),
        "retrieval_timestamp": value_read.retrieved_at if retrieval else None,
        "source_endpoint": retrieval.source_endpoint if retrieval else None,
        "value_query_mode": retrieval.query_mode if retrieval else None,
        "selection_snapshot_retrieved_at": snapshot.retrieved_at if version != "naive" else None,
        "selection_snapshot_component_values": values_of(snapshot_rows),
        "selection_snapshot_realtime_intervals": intervals_of(snapshot_rows),
        "initial_release_retrieved_at": initial.retrieved_at,
        "initial_release_issue": initial.issue,
        "transformation": feature.transformation, "final_feature_value": value,
        "availability_status": status, "missing_or_archive_reason": issue,
        "selection_reason": selection.reason, "rejected_newer_quarters": json_array(selection.rejected),
    }


def target_record(cutoff: date, latest: Read, initial: Read) -> dict:
    quarter = shift_month(quarter_start(cutoff), 3)
    days = quarter_months(quarter)
    rows = tuple(latest.rows.get(day) for day in days)
    initial_rows = tuple(initial.rows.get(day) for day in days)
    releases = tuple(first_release(initial, day) for day in days)
    value, status, issue = complete_value(days, rows, latest, "mean_of_three_months")
    return {
        "forecast_cutoff": cutoff, "series_id": TARGET_SERIES,
        "target_quarter_start": quarter, "target_quarter_end": quarter_end(quarter),
        "target_observation_dates": json_array(days), "realized_component_values": values_of(rows),
        "realized_realtime_intervals": intervals_of(rows), "realized_retrieval_timestamp": latest.retrieved_at,
        TARGET_COLUMN: value,
        "first_recorded_release_dates": json_array(releases),
        "all_components_first_recorded_available_on": max(releases) if all(releases) else None,
        "initial_release_component_values": values_of(initial_rows),
        "initial_release_realtime_intervals": intervals_of(initial_rows),
        "initial_release_retrieval_timestamp": initial.retrieved_at, "initial_release_issue": initial.issue,
        "target_status": status, "missing_or_archive_reason": issue,
    }


def build_datasets(inputs: Inputs, cutoffs: tuple[date, ...]) -> dict[str, list[dict]]:
    """Build candidate rows, independent targets, and a shared complete-case sample."""
    candidates = {version: [] for version in VERSIONS}
    provenance, targets, diagnostics = [], [], []
    for cutoff in cutoffs:
        records = {version: [] for version in VERSIONS}
        for feature in FEATURES:
            series = feature.series_id
            latest, initial = inputs.latest[series], inputs.initial[series]
            snapshot = inputs.snapshots[series, cutoff]
            selected = select_quarter(feature, cutoff, snapshot, initial)
            for version in VERSIONS:
                selection = Selection(quarter_start(cutoff), "selected") if version == "naive" else selected
                value_read = snapshot if version == "point_in_time" else latest
                record = feature_record(cutoff, version, feature, selection, value_read, snapshot, initial)
                records[version].append(record)
                provenance.append(record)

        target = target_record(cutoff, inputs.latest[TARGET_SERIES], inputs.initial[TARGET_SERIES])
        targets.append(target)
        incomplete = {}
        for version, features in records.items():
            incomplete[version] = {record["feature_name"]: record["missing_or_archive_reason"]
                                   for record in features if record["final_feature_value"] is None}
            candidates[version].append({
                "forecast_cutoff": cutoff, "dataset_version": version,
                "target_quarter_start": target["target_quarter_start"],
                "target_quarter_end": target["target_quarter_end"],
                **{record["feature_name"]: record["final_feature_value"] for record in features},
                TARGET_COLUMN: target[TARGET_COLUMN],
            })
        included = target[TARGET_COLUMN] is not None and not any(incomplete.values())
        diagnostics.append({
            "forecast_cutoff": cutoff, "included_in_aligned": included,
            "target_status": target["target_status"], "target_issue": target["missing_or_archive_reason"],
            **{f"{version}_complete": target[TARGET_COLUMN] is not None and not incomplete[version]
               for version in VERSIONS},
            **{f"{version}_feature_issues": json.dumps(issues, ensure_ascii=True, sort_keys=True)
               for version, issues in incomplete.items()},
        })
    aligned = {f"{name}_aligned": [row for row, audit in zip(rows, diagnostics, strict=True)
                                  if audit["included_in_aligned"]] for name, rows in candidates.items()}
    return {**candidates, **aligned, "feature_provenance": provenance,
            "target_provenance": targets, "dataset_diagnostics": diagnostics}
