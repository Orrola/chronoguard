"""Run the paired ChronoGuard OLS experiment with python -m scripts.run_demo_backtest."""

import csv
import json
from collections import Counter
from dataclasses import asdict, fields
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from app.data.dataset_builder import TARGET_SERIES, VERSIONS
from app.data.fred_client import AuthenticationError, FredClient, FredError
from app.data.schemas import ObservationBatch
from app.modeling.backtest import FEATURE_NAMES, evaluation_cutoffs, load_aligned_data, run_backtest
from app.modeling.comparison import compare_models, evaluate_models
from app.modeling.ols import CONDITION_LIMIT
from app.modeling.schemas import BacktestConfig, Comparison, Metrics


DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "demo"
CONFIG = BacktestConfig(24, date(2021, 3, 31), date(2025, 9, 30), 19, 20)
SOURCE_FILES = (*[f"{version}_aligned.csv" for version in VERSIONS], "feature_provenance.csv",
                "target_provenance.csv", "build_manifest.json")
PREDICTION_FIELDS = ("dataset_version", "forecast_cutoff", "training_cutoff", "target_quarter_start",
                     "target_quarter_end", "actual_target", "predicted_target", "prediction_error", "training_sample_size")
COEFFICIENT_FIELDS = ("dataset_version", "forecast_cutoff", "training_cutoff", "training_sample_size",
                      "design_rank", "design_columns", "condition_number", "intercept", *FEATURE_NAMES, "fit_issue", "fold_issue")
TRAINING_FIELDS = ("evaluation_cutoff", "training_cutoff", "training_forecast_cutoff", "target_quarter_start",
                   "target_quarter_end", "series_id", "target_observation_dates", "first_recorded_release_dates",
                   "all_components_first_recorded_available_on", "snapshot_component_values", "snapshot_realtime_intervals",
                   "snapshot_requested_as_of", "snapshot_retrieved_at", "snapshot_source_endpoint", "snapshot_query_mode",
                   "historical_training_label", "eligible", "used_by_all_models", "exclusion_reason")


def _json(value) -> str:
    return json.dumps(value, default=str, ensure_ascii=True, separators=(",", ":"))


def fetch_label_snapshots(client: FredClient, data, cutoffs: tuple[date, ...]) -> dict:
    observation_start = min(target.observation_dates[0] for target in data.targets.values())
    snapshots = {}
    for cutoff in cutoffs:
        try:
            snapshots[cutoff] = client.get_as_of_observations(TARGET_SERIES, observation_start, cutoff, cutoff)
        except AuthenticationError:
            raise
        except FredError as error:
            snapshots[cutoff] = f"{type(error).__name__}: {error}"
        print(f"GS10 historical snapshot {cutoff}: {'retrieved' if isinstance(snapshots[cutoff], ObservationBatch) else 'unavailable'}.",
              flush=True)
    return snapshots


def _prediction_rows(result) -> list[dict]:
    return [{
        "dataset_version": row.dataset_version, "forecast_cutoff": row.cutoff, "training_cutoff": row.cutoff,
        "target_quarter_start": row.target_start, "target_quarter_end": row.target_end,
        "actual_target": row.actual, "predicted_target": row.predicted, "prediction_error": row.error,
        "training_sample_size": row.training_sample_size,
    } for row in result.predictions]


def _coefficient_rows(result) -> list[dict]:
    rows = []
    for fold in result.folds:
        for version, fit in fold.fits.items():
            rows.append({
                "dataset_version": version, "forecast_cutoff": fold.cutoff, "training_cutoff": fold.cutoff,
                "training_sample_size": fold.training_sample_size, "design_rank": fit.rank,
                "design_columns": fit.columns, "condition_number": fit.condition_number,
                "fit_issue": fit.issue, "fold_issue": fold.issue,
                **(dict(zip(("intercept", *FEATURE_NAMES), fit.coefficients, strict=True)) if fit.coefficients else {}),
            })
    return rows


def _training_rows(result) -> list[dict]:
    output = []
    for fold in result.folds:
        for decision in fold.training:
            row, target, retrieval = decision.row, decision.evidence, decision.retrieval
            output.append({
                "evaluation_cutoff": fold.cutoff, "training_cutoff": fold.cutoff,
                "training_forecast_cutoff": row.cutoff, "target_quarter_start": row.target_start,
                "target_quarter_end": row.target_end, "series_id": TARGET_SERIES,
                "target_observation_dates": _json(target.observation_dates),
                "first_recorded_release_dates": _json(target.first_releases),
                "all_components_first_recorded_available_on": target.complete_on,
                "snapshot_component_values": _json([item.value if item else None for item in decision.components]),
                "snapshot_realtime_intervals": _json([(item.realtime_start, item.realtime_end) if item else None
                                                      for item in decision.components]),
                "snapshot_requested_as_of": retrieval.requested_as_of if retrieval else None,
                "snapshot_retrieved_at": retrieval.retrieved_at.isoformat() if retrieval else None,
                "snapshot_source_endpoint": retrieval.source_endpoint if retrieval else None,
                "snapshot_query_mode": retrieval.query_mode if retrieval else None,
                "historical_training_label": decision.value, "eligible": decision.value is not None,
                "used_by_all_models": decision.value is not None and not fold.issue,
                "exclusion_reason": decision.issue or fold.issue,
            })
    return output


def make_manifest(data, snapshots, result, requests_made: int, source_hashes: dict) -> dict:
    evidence = data.targets.values()
    all_components = [(initial, interval, realized) for target in evidence for initial, interval, realized in
                      zip(target.initial_values, target.initial_intervals, target.realized_values, strict=True)]
    eligible = [decision for fold in result.folds for decision in fold.training if decision.value is not None]
    audited_components = [(item.value, realized) for decision in eligible for item, realized in
                          zip(decision.components, decision.evidence.realized_values, strict=True)]
    supported = [snapshot for snapshot in snapshots.values() if isinstance(snapshot, ObservationBatch)]
    fetches = [{"evaluation_cutoff": str(cutoff), "retrieved_at": snapshot.retrieval.retrieved_at.isoformat(),
                "observation_count": len(snapshot.observations)} if isinstance(snapshot, ObservationBatch)
               else {"evaluation_cutoff": str(cutoff), "issue": snapshot} for cutoff, snapshot in snapshots.items()]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": {"method": "OLS with intercept via numpy.linalg.lstsq, rcond=None", "numpy_version": np.__version__,
                  "features_in_order": FEATURE_NAMES, "maximum_design_condition_number": CONDITION_LIMIT,
                  "design_requirement": "All five columns must have full numerical rank in each model used for a fold."},
        "training_strategy": {
            **asdict(result.config), "timing": "Calendar quarter-end, end-of-day, inclusive at the date level.",
            "row_selection": "Only earlier aligned cutoffs with all three target months released and valid in the current historical snapshot.",
            "feature_vintages": "Use each row's original features from its aligned dataset version.",
            "label_vintages": "Use monthly GS10 values in one historical snapshot per fold. Average all three months.",
            "evaluation_outcome": "Use the shared latest realized GS10 mean for each next-quarter evaluation outcome.",
            "fold_policy": "Include a fold only when every model is fitted successfully using the same eligible rows and labels.",
        },
        "metric_definitions": {"rmse": "Square root of mean squared prediction error.", "mae": "Mean absolute prediction error.",
                               "r_squared": "1 - SSE/SST, with SST centered on the common held-out outcome mean. Undefined if SST is zero.",
                               "mean_signed_error": "Mean prediction minus actual.", "predictions": "Successful common held-out rows.",
                               "comparison": "Signed is first minus second. Absolute is abs(signed). Relative percent is 100 times signed / abs(second), undefined for zero or missing denominator."},
        "data_sources": {"source_sha256": source_hashes, "historical_target_series": TARGET_SERIES,
                         "historical_target_endpoint": "/fred/series/observations",
                         "initial_release_semantics": "FRED output_type=4 returns first releases only. The stored end date alone is not proof of a complete revision history.",
                         "initial_release_documentation": "https://alfred.stlouisfed.org/help/downloaddata#outputformats",
                         "api_http_request_attempts": requests_made, "historical_snapshot_requests": len(snapshots),
                         "successful_historical_snapshots": len(supported), "historical_feature_snapshot_requests": 0,
                         "snapshots": fetches},
        "training_label_validation": {
            "stored_target_components": len(all_components),
            "stored_initial_values_equal_to_realized": sum(initial == realized for initial, _, realized in all_components),
            "stored_initial_intervals_ending_9999_12_31": sum(interval is not None and interval[1] == date.max
                                                             for _, interval, _ in all_components),
            "historical_component_uses": len(audited_components),
            "historical_component_uses_different_from_realized": sum(version != realized for version, realized in audited_components),
        },
        "training_exclusions": dict(Counter(decision.issue for fold in result.folds for decision in fold.training if decision.issue)),
        "folds": [{"forecast_cutoff": fold.cutoff, "historical_candidate_rows": len(fold.training),
                   "eligible_training_rows": fold.training_sample_size, "included": not fold.issue,
                   "exclusion_reason": fold.issue or None} for fold in result.folds],
        "limitations": ["There are few held-out quarters. Expanding training windows overlap and quarterly errors may be serially dependent.",
                        "Held-out R-squared centers on the evaluation outcomes and is not an operational benchmark comparison.",
                        "Paired performance differences describe this design and do not identify independent causal effects.",
                        "Availability uses ALFRED date-level evidence. Intraday availability is outside scope."],
    }


def save_outputs(result, metrics, comparisons, manifest) -> None:
    tables = {
        "predictions": (PREDICTION_FIELDS, _prediction_rows(result)),
        "coefficients": (COEFFICIENT_FIELDS, _coefficient_rows(result)),
        "metrics": (tuple(field.name for field in fields(Metrics)), list(map(asdict, metrics))),
        "comparisons": (tuple(field.name for field in fields(Comparison)), list(map(asdict, comparisons))),
        "training_provenance": (TRAINING_FIELDS, _training_rows(result)),
    }
    with TemporaryDirectory(dir=DIRECTORY) as temp:
        staging = Path(temp)
        for name, (columns, rows) in tables.items():
            with (staging / f"backtest_{name}.csv").open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
        for path in sorted(staging.glob("*.csv")):
            path.replace(DIRECTORY / path.name)
        path = staging / "backtest_manifest.json"
        path.write_text(json.dumps(manifest, default=str, indent=2) + "\n", encoding="utf-8")
        path.replace(DIRECTORY / path.name)


def main() -> int:
    try:
        source_hashes = {name: sha256((DIRECTORY / name).read_bytes()).hexdigest() for name in SOURCE_FILES}
        data = load_aligned_data(DIRECTORY)
        cutoffs = evaluation_cutoffs(data, CONFIG)
        with FredClient() as client:
            snapshots = fetch_label_snapshots(client, data, cutoffs)
            requests_made = client.request_count
        result = run_backtest(data, snapshots, CONFIG)
    except (AuthenticationError, OSError, ValueError) as error:
        print(f"Backtest failed: {error}")
        return 1
    metrics = evaluate_models(result)
    comparisons = compare_models(metrics)
    manifest = make_manifest(data, snapshots, result, requests_made, source_hashes)
    save_outputs(result, metrics, comparisons, manifest)
    print(f"\nGS10 snapshots: {manifest['data_sources']['successful_historical_snapshots']}/{len(snapshots)}. "
          f"HTTP request attempts: {requests_made}.")
    print("Dataset              N       RMSE        MAE          R2    Mean error")
    for metric in metrics:
        numbers = (metric.rmse, metric.mae, metric.r_squared, metric.mean_signed_error)
        print(f"{metric.dataset_version:<19}{metric.predictions:>3} "
              + " ".join(f"{number:>10.6f}" if number is not None else f"{'NA':>10}" for number in numbers))
    for fold in result.folds:
        if fold.issue:
            print(f"Excluded fold {fold.cutoff}: {fold.issue}")
    print("Saved six backtest files to data/demo/.")
    return 0 if result.predictions else 1


if __name__ == "__main__":
    raise SystemExit(main())
