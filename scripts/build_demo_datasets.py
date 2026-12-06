"""Build the demo data with python -m scripts.build_demo_datasets."""

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from app.data.dataset_builder import (
    EXPECTED_ROWS, FEATURES, FIRST_CUTOFF, LAST_CUTOFF, LOOKBACK_QUARTERS, OCTOBER_2025,
    TARGET_DATA_END, TARGET_SERIES, VERSIONS, Inputs, Read, build_datasets, forecast_cutoffs,
    quarter_end, quarter_start, shift_month, snapshot_start,
)
from app.data.fred_client import AuthenticationError, FredClient, FredError


OUTPUT = Path(__file__).resolve().parents[1] / "data" / "demo"
SNAPSHOT_SPACING_SECONDS = 1.2


def read_data(method, *args) -> Read:
    try:
        return Read(batch=method(*args))
    except AuthenticationError:
        raise
    except FredError as error:
        return Read(issue=f"{type(error).__name__}: {error}")


def collect(client: FredClient, cutoffs) -> Inputs:
    starts = {feature.series_id: snapshot_start(feature, cutoffs[0]) for feature in FEATURES}
    starts[TARGET_SERIES] = shift_month(quarter_start(cutoffs[0]), 3)
    latest, initial, snapshots = {}, {}, {}
    for series, start in starts.items():
        latest[series] = read_data(client.get_latest_observations, series, start, TARGET_DATA_END)
        initial[series] = read_data(client.get_initial_releases, series, start, TARGET_DATA_END)
        print(f"{series}: latest and initial-release requests completed.", flush=True)

    next_slot = monotonic()
    for index, cutoff in enumerate(cutoffs, start=1):
        for feature in FEATURES:
            sleep(max(0, next_slot - monotonic()))
            next_slot = monotonic() + SNAPSHOT_SPACING_SECONDS
            series = feature.series_id
            snapshots[series, cutoff] = read_data(
                client.get_as_of_observations, series, snapshot_start(feature, cutoff), cutoff, cutoff,
            )
        if index == 1 or index % 5 == 0 or index == len(cutoffs):
            print(f"Historical cutoffs checked: {index}/{len(cutoffs)} through {cutoff}.", flush=True)
    return Inputs(latest, initial, snapshots)


def describe(read: Read) -> dict:
    return {"retrieved_at": read.retrieved_at, "rows": len(read.rows) if read.batch else None,
            "valid_rows": sum(not row.is_missing for row in read.rows.values()) if read.batch else None,
            "issue": read.issue or None}


def make_manifest(inputs: Inputs, tables: dict, started: datetime) -> dict:
    snapshot_times = [read.retrieved_at for read in inputs.snapshots.values() if read.retrieved_at]
    snapshot_issues = [{"series_id": series, "forecast_cutoff": cutoff.isoformat(), "issue": read.issue}
                       for (series, cutoff), read in inputs.snapshots.items() if read.issue]
    gaps = []
    october = OCTOBER_2025.isoformat()
    for series in ("CPIAUCSL", "UNRATE", TARGET_SERIES):
        read = inputs.latest[series]
        row = read.rows.get(OCTOBER_2025)
        gaps.append({
            "series_id": series, "observation_date": october,
            "latest_status": ("unverified" if read.issue else "absent" if row is None
                              else "explicit_missing" if row.is_missing else "valid"),
            "feature_component_uses": sum(record["series_id"] == series and
                                          october in json.loads(record["component_observation_dates"])
                                          for record in tables["feature_provenance"]),
            "target_component_uses": sum(october in json.loads(record["target_observation_dates"])
                                         for record in tables["target_provenance"]) if series == TARGET_SERIES else 0,
        })
    return {
        "forecast_specification": {
            "frequency": "quarterly", "cutoff_rule": "calendar quarter end, end-of-day, date-level availability",
            "horizon": "next complete calendar quarter", "first_cutoff": FIRST_CUTOFF.isoformat(),
            "last_cutoff": LAST_CUTOFF.isoformat(), "target_data_end": TARGET_DATA_END.isoformat(),
            "expected_candidate_rows_per_dataset": EXPECTED_ROWS,
        },
        "dataset_versions": {
            "naive": "Potentially leaky comparator. Latest revised feature values for the cutoff quarter.",
            "lag_adjusted": "Latest revised values for component dates selected using the historical snapshot.",
            "point_in_time": "Historical snapshot values for the same component dates as lag_adjusted.",
        },
        "feature_transformations": {feature.name: {"series_id": feature.series_id, "method": feature.transformation}
                                    for feature in FEATURES},
        "target": {
            "series_id": TARGET_SERIES, "definition": "Latest realized mean of all three next-quarter monthly values.",
            "training_label_availability": "The maximum of all three first recorded release dates is the earliest recorded "
            "availability of a complete label. Use target provenance to determine the actual label vintage at training time. "
            "The latest realized values are evaluation outcomes and may contain later revisions.",
        },
        "missing_data_policy": {
            "maximum_quarters_back": LOOKBACK_QUARTERS,
            "eligible_quarters": "The cutoff quarter is completed at end-of-day. Check that quarter and up to four older quarters.",
            "older_quarters": "Skip a newer quarter only when at least one required component is known to be ineligible. "
            "An unverified newer quarter blocks selection when no known missing component makes it ineligible.",
            "required_components": "Use all required component observations, leave incomplete values blank, and apply no imputation.",
            "alignment": "Retain all candidate cutoffs separately and intersect complete rows across variants using the shared target.",
        },
        "retrieval": {
            "build_started_at": started.isoformat(), "build_finished_at": datetime.now(timezone.utc).isoformat(),
            "latest": {series: describe(read) for series, read in inputs.latest.items()},
            "initial_releases": {series: describe(read) for series, read in inputs.initial.items()},
            "historical": {"attempted_snapshots": len(inputs.snapshots), "successful_snapshots": len(snapshot_times),
                           "observation_rows": sum(len(read.rows) for read in inputs.snapshots.values()),
                           "first_retrieved_at": min(snapshot_times, default=None),
                           "last_retrieved_at": max(snapshot_times, default=None), "issues": snapshot_issues},
        },
        "row_counts": {name: len(rows) for name, rows in tables.items()},
        "excluded_cutoffs": [str(row["forecast_cutoff"]) for row in tables["dataset_diagnostics"]
                             if not row["included_in_aligned"]],
        "october_2025": gaps,
    }


def save(tables: dict, manifest: dict) -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as stage:
        staging = Path(stage)
        for name, rows in tables.items():
            fields = list((tables[name.removesuffix("_aligned")] if not rows else rows)[0])
            with (staging / f"{name}.csv").open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
        (staging / "build_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        for path in sorted(staging.glob("*.csv")):
            path.replace(OUTPUT / path.name)
        (staging / "build_manifest.json").replace(OUTPUT / "build_manifest.json")


def main() -> int:
    started = datetime.now(timezone.utc)
    cutoffs = forecast_cutoffs()
    if len(cutoffs) != EXPECTED_ROWS or quarter_end(shift_month(quarter_start(cutoffs[-1]), 3)) != TARGET_DATA_END:
        raise ValueError("The forecast specification does not match the expected candidate range.")
    try:
        with FredClient() as client:
            inputs = collect(client, cutoffs)
    except AuthenticationError as error:
        print(f"Build failed: {error}")
        return 1
    tables = build_datasets(inputs, cutoffs)
    manifest = make_manifest(inputs, tables, started)
    save(tables, manifest)

    print("\nDataset             Candidate  Aligned")
    for version in VERSIONS:
        print(f"{version:<20}{len(tables[version]):>9}{len(tables[f'{version}_aligned']):>9}")
    print(f"Historical snapshots retrieved: {manifest['retrieval']['historical']['successful_snapshots']}/{len(inputs.snapshots)}")
    print(f"Excluded cutoffs: {', '.join(manifest['excluded_cutoffs']) or 'None'}")
    for gap in manifest["october_2025"]:
        print(f"October 2025 {gap['series_id']}: {gap['latest_status']}, "
              f"feature uses {gap['feature_component_uses']}, target uses {gap['target_component_uses']}.")
    statuses = Counter(record["availability_status"] for record in tables["feature_provenance"])
    print(f"Feature record statuses: {dict(sorted(statuses.items()))}")
    print("Saved datasets, provenance, diagnostics, and manifest to data/demo/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
