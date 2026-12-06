"""Validate aligned inputs and run paired expanding-window OLS backtests."""

import csv
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path

from app.data.dataset_builder import (
    FEATURES, TARGET_COLUMN, TARGET_SERIES, VERSIONS, component_dates, forecast_cutoffs,
    quarter_end, quarter_months, quarter_start, shift_month,
)
from app.data.schemas import ObservationBatch, QueryMode
from app.modeling.ols import fit_ols, predict_ols
from app.modeling.schemas import (
    AlignedData, BacktestConfig, BacktestResult, Fold, ForecastRow, Prediction, TargetEvidence, TrainingDecision,
)


FEATURE_NAMES = tuple(feature.name for feature in FEATURES)
DATASET_COLUMNS = {"forecast_cutoff", "dataset_version", "target_quarter_start", "target_quarter_end",
                   TARGET_COLUMN, *FEATURE_NAMES}
TARGET_COLUMNS = {"forecast_cutoff", "series_id", "target_quarter_start", "target_quarter_end", TARGET_COLUMN,
                  "target_observation_dates", "first_recorded_release_dates", "all_components_first_recorded_available_on",
                  "initial_release_component_values", "initial_release_realtime_intervals", "realized_component_values"}
FEATURE_COLUMNS = {"forecast_cutoff", "dataset_version", "feature_name", "series_id", "selected_quarter_start",
                   "selected_quarter_end", "component_observation_dates", "component_values", "requested_as_of",
                   "value_requested_as_of", "value_query_mode", "returned_realtime_intervals",
                   "first_recorded_release_dates", "selection_snapshot_component_values", "final_feature_value",
                   "availability_status"}
Snapshot = ObservationBatch | str


def _read_csv(path: Path, columns: set[str]) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        names = reader.fieldnames or []
        if not columns <= set(names) or len(names) != len(set(names)):
            raise ValueError(f"Invalid columns in {path.name}.")
        rows = list(reader)
    if not rows or any(None in row or None in row.values() for row in rows):
        raise ValueError(f"Empty or malformed rows in {path.name}.")
    return rows


def _day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise ValueError("Expected a valid YYYY-MM-DD date.")


def _number(value: str) -> Decimal:
    try:
        number = Decimal(value)
        if number.is_finite() and isfinite(float(number)):
            return number
    except (TypeError, InvalidOperation, OverflowError):
        pass
    raise ValueError("Expected a finite numeric input.")


def _array(value: str, count: int) -> list:
    data = json.loads(value)
    if not isinstance(data, list) or len(data) != count:
        raise ValueError("Invalid component array length or structure.")
    return data


def _interval(value) -> tuple[date, date]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("Invalid component validity interval.")
    start, end = map(_day, value)
    if start > end:
        raise ValueError("Reversed component validity interval.")
    return start, end


def _load_targets(path: Path, reference: tuple[ForecastRow, ...]) -> dict[date, TargetEvidence]:
    evidence = {}
    expected = {row.cutoff: row for row in reference}
    seen = set()
    for record in _read_csv(path, TARGET_COLUMNS):
        cutoff = _day(record["forecast_cutoff"])
        if cutoff in seen:
            raise ValueError("Duplicate target provenance cutoff.")
        seen.add(cutoff)
        if cutoff not in expected:
            continue  # Provenance can include candidate rows excluded during alignment.
        row = expected[cutoff]
        days = tuple(map(_day, _array(record["target_observation_dates"], 3)))
        releases = tuple(_day(value) if value is not None else None
                         for value in _array(record["first_recorded_release_dates"], 3))
        complete_on = _day(record["all_components_first_recorded_available_on"]) if record["all_components_first_recorded_available_on"] else None
        initial = tuple(_number(value) if value is not None else None
                        for value in _array(record["initial_release_component_values"], 3))
        intervals = tuple(_interval(value) if value is not None else None
                          for value in _array(record["initial_release_realtime_intervals"], 3))
        realized = tuple(map(_number, _array(record["realized_component_values"], 3)))
        if (record["series_id"] != TARGET_SERIES or _day(record["target_quarter_start"]) != row.target_start
                or _day(record["target_quarter_end"]) != row.target_end
                or _number(record[TARGET_COLUMN]) != row.actual or sum(realized) / 3 != row.actual):
            raise ValueError(f"Target provenance disagrees with the aligned row at {cutoff}.")
        if any(release and interval and interval[0] != release for release, interval in zip(releases, intervals, strict=True)):
            raise ValueError(f"Initial-release provenance is inconsistent at {cutoff}.")
        evidence[cutoff] = TargetEvidence(days, releases, complete_on, initial, intervals, realized)
    return evidence


def _validate_feature_provenance(path: Path, data: AlignedData) -> None:
    indexed = {(version, row.cutoff): row for version, rows in data.rows.items() for row in rows}
    feature_specs = {feature.name: feature for feature in FEATURES}
    records = {}
    for record in _read_csv(path, FEATURE_COLUMNS):
        version, cutoff, name = record["dataset_version"], _day(record["forecast_cutoff"]), record["feature_name"]
        if (version, cutoff) not in indexed:
            continue
        key = version, cutoff, name
        if key in records or name not in feature_specs:
            raise ValueError("Invalid or duplicate feature provenance identity.")
        records[key] = record
        feature = feature_specs[name]
        selected = _day(record["selected_quarter_start"])
        required = component_dates(feature, selected)
        days = tuple(map(_day, _array(record["component_observation_dates"], len(required))))
        values = tuple(map(_number, _array(record["component_values"], len(required))))
        final = _number(record["final_feature_value"])
        if feature.name == "gdp_growth":
            derived = values[0]
        elif feature.name == "inflation_yoy":
            derived = (values[0] - values[1]) / values[1] * 100 if values[1] else None
        else:
            derived = sum(values) / 3
        if (record["series_id"] != feature.series_id or record["availability_status"] != "complete"
                or not selected == quarter_start(selected) or quarter_end(selected) > cutoff
                or _day(record["selected_quarter_end"]) != quarter_end(selected) or days != required
                or any(day > cutoff for day in days) or final != derived
                or float(final) != indexed[version, cutoff].features[FEATURE_NAMES.index(name)]):
            raise ValueError(f"Invalid feature provenance at {cutoff}: {version}/{name}.")
        if version == "point_in_time":
            intervals = tuple(map(_interval, _array(record["returned_realtime_intervals"], len(days))))
            releases = tuple(_day(value) if value else None
                             for value in _array(record["first_recorded_release_dates"], len(days)))
            if (record["requested_as_of"] != str(cutoff) or record["value_requested_as_of"] != str(cutoff)
                    or record["value_query_mode"] != QueryMode.AS_OF
                    or any(not start <= cutoff <= end for start, end in intervals)
                    or any(release is not None and release > cutoff for release in releases)):
                raise ValueError(f"Point-in-time feature has invalid historical evidence at {cutoff}: {name}.")
    if len(records) != len(indexed) * len(FEATURES):
        raise ValueError("Feature provenance is incomplete for the aligned rows.")
    for row in data.rows[VERSIONS[0]]:
        for name in FEATURE_NAMES:
            lag, pit = (records[version, row.cutoff, name] for version in ("lag_adjusted", "point_in_time"))
            if (json.loads(lag["component_observation_dates"]) != json.loads(pit["component_observation_dates"])
                    or json.loads(lag["selection_snapshot_component_values"]) != json.loads(pit["component_values"])):
                raise ValueError(f"Lag-adjusted and point-in-time component evidence differs at {row.cutoff}: {name}.")


def validate_aligned(data: AlignedData) -> tuple[ForecastRow, ...]:
    if set(data.rows) != set(VERSIONS):
        raise ValueError("All three dataset versions are required.")
    reference = data.rows[VERSIONS[0]]
    cutoffs = tuple(row.cutoff for row in reference)
    if not cutoffs or cutoffs != tuple(sorted(set(cutoffs))):
        raise ValueError("Forecast cutoffs must be unique and chronological.")
    if set(data.targets) != set(cutoffs):
        raise ValueError("Target evidence must match the aligned forecast cutoffs.")
    keys = tuple((row.cutoff, row.target_start, row.target_end, row.actual) for row in reference)
    for rows in data.rows.values():
        if tuple((row.cutoff, row.target_start, row.target_end, row.actual) for row in rows) != keys:
            raise ValueError("Aligned datasets disagree on forecast cutoffs, target quarters, or outcomes.")
        if any(len(row.features) != len(FEATURES) or not all(map(isfinite, row.features)) for row in rows):
            raise ValueError("Each row must have the same four finite features.")
    for row in reference:
        expected_start = shift_month(quarter_start(row.cutoff), 3)
        target = data.targets[row.cutoff]
        releases = target.first_releases
        if (quarter_end(quarter_start(row.cutoff)) != row.cutoff or row.target_start != expected_start
                or row.target_end != quarter_end(expected_start) or target.observation_dates != quarter_months(expected_start)
                or len(releases) != 3 or any(release and release < day for day, release in
                                                zip(target.observation_dates, releases, strict=True))
                or target.complete_on != (max(releases) if all(releases) else None)
                or not row.actual.is_finite() or not isfinite(float(row.actual))):
            raise ValueError(f"Invalid target alignment or release evidence at {row.cutoff}.")
    return reference


def load_aligned_data(directory: Path) -> AlignedData:
    """Load aligned CSVs and validate their feature and target provenance."""
    datasets = {}
    for version in VERSIONS:
        raw = _read_csv(directory / f"{version}_aligned.csv", DATASET_COLUMNS)
        if any(record["dataset_version"] != version for record in raw):
            raise ValueError("Unexpected dataset version label.")
        datasets[version] = tuple(ForecastRow(
            _day(record["forecast_cutoff"]), _day(record["target_quarter_start"]), _day(record["target_quarter_end"]),
            tuple(float(_number(record[name])) for name in FEATURE_NAMES), _number(record[TARGET_COLUMN]),
        ) for record in raw)
    data = AlignedData(datasets, _load_targets(directory / "target_provenance.csv", datasets[VERSIONS[0]]))
    validate_aligned(data)
    _validate_feature_provenance(directory / "feature_provenance.csv", data)
    return data


def evaluation_cutoffs(data: AlignedData, config: BacktestConfig) -> tuple[date, ...]:
    reference = validate_aligned(data)
    possible = forecast_cutoffs(config.first_evaluation, config.last_evaluation)
    cutoffs = tuple(row.cutoff for row in reference if config.first_evaluation <= row.cutoff <= config.last_evaluation)
    if (cutoffs != possible or len(cutoffs) != config.expected_evaluations
            or sum(row.cutoff < config.first_evaluation for row in reference) != config.initial_rows
            or config.minimum_training < len(FEATURES) + 1):
        raise ValueError("Aligned data do not match the expanding-window configuration.")
    return cutoffs


def select_training(
    rows: tuple[ForecastRow, ...], targets: dict[date, TargetEvidence], cutoff: date, snapshot: Snapshot,
) -> tuple[TrainingDecision, ...]:
    """Audit earlier rows and construct labels solely from the requested GS10 snapshot."""
    observations = {}
    retrieval = None
    issue = snapshot if isinstance(snapshot, str) else ""
    if isinstance(snapshot, ObservationBatch):
        candidate = snapshot.retrieval
        if (snapshot.series_id == TARGET_SERIES and candidate.query_mode == QueryMode.AS_OF
                and candidate.requested_as_of == cutoff):
            retrieval = candidate
            observations = {row.observation_date: row for row in snapshot.observations
                            if snapshot.observation_start <= row.observation_date <= min(cutoff, snapshot.observation_end)}
            if len(observations) != len(snapshot.observations):
                issue = "Invalid or duplicate observations in the historical GS10 snapshot."
                observations = {}
        else:
            issue = "Snapshot series, mode, or requested cutoff is invalid."

    decisions = []
    for row in rows:
        if row.cutoff >= cutoff:
            continue
        target = targets[row.cutoff]
        components = tuple(observations.get(day) for day in target.observation_dates)
        value = None
        if any(release and release > cutoff for release in target.first_releases):
            reason = "A target component was first recorded after the training cutoff."
        elif target.complete_on is None:
            reason = "First recorded availability is unknown for a target component."
        elif issue or retrieval is None:
            reason = issue or "Historical GS10 evidence is unavailable."
        elif any(component is None or component.is_missing for component in components):
            reason = "The historical GS10 snapshot lacks a valid target component."
        elif any(not component.realtime_start <= cutoff <= component.realtime_end for component in components):
            reason = "A target component version is invalid at the training cutoff."
        else:
            reason = ""
            value = sum(component.value for component in components) / 3
        decisions.append(TrainingDecision(row, target, components, retrieval, value, reason))
    return tuple(decisions)


def run_backtest(data: AlignedData, snapshots: dict[date, Snapshot], config: BacktestConfig) -> BacktestResult:
    """Refit three models per cutoff and include a fold only when all three succeed."""
    cutoffs = evaluation_cutoffs(data, config)
    indexed = {name: {row.cutoff: row for row in rows} for name, rows in data.rows.items()}
    folds = []
    for cutoff in cutoffs:
        training = select_training(data.rows[VERSIONS[0]], data.targets, cutoff,
                                   snapshots.get(cutoff, "Historical GS10 snapshot was not supplied."))
        eligible = [decision for decision in training if decision.value is not None]
        count = len(eligible)
        if count < config.minimum_training:
            folds.append(Fold(cutoff, training, {}, issue=f"Insufficient eligible training rows ({count})."))
            continue
        labels = [float(decision.value) for decision in eligible]
        fits = {name: fit_ols([indexed[name][decision.row.cutoff].features for decision in eligible], labels)
                for name in VERSIONS}
        issues = [f"{name}: {fit.issue}" for name, fit in fits.items() if fit.issue]
        if issues:
            folds.append(Fold(cutoff, training, fits, issue="; ".join(issues)))
            continue
        predictions = []
        try:
            for name in VERSIONS:
                row = indexed[name][cutoff]
                predicted = predict_ols(fits[name], row.features)
                predictions.append(Prediction(name, cutoff, row.target_start, row.target_end, float(row.actual), predicted, count))
        except ValueError as error:
            folds.append(Fold(cutoff, training, fits, issue=str(error)))
            continue
        folds.append(Fold(cutoff, training, fits, tuple(predictions)))
    return BacktestResult(config, tuple(folds))
