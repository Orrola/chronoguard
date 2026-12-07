"""Capture pinned ALFRED fitting inputs before accessing the 2026 scoring vintage."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date

from app.audit.tools import DEMO_ROOT
from app.data.dataset_builder import FEATURES, TARGET_SERIES, forecast_cutoffs
from app.data.fred_client import AuthenticationError, FredClient, FredError
from app.modeling.remediation_data import PROTOCOL_HASH, load_protocol, read_bundle, save_bundle


DIRECTORY = DEMO_ROOT.parent / "remediation"
FIRST_INNER_ORIGIN = date(2020, 3, 31)
START = {FEATURES[0].series_id: date(2014, 1, 1), FEATURES[1].series_id: date(2013, 12, 1),
         FEATURES[2].series_id: date(2014, 1, 1), FEATURES[3].series_id: date(2014, 1, 1),
         TARGET_SERIES: date(2015, 4, 1)}


def fetch(series, first, last, cutoff):
    with FredClient(timeout=12) as client:
        try:
            batch = (client.get_as_of_observations(series, first, last, cutoff) if cutoff else
                     client.get_initial_releases(series, first, last))
        except AuthenticationError:
            raise
        except FredError as error:
            batch = f"{type(error).__name__}: {error}"
        return batch, client.request_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 7))
    parser.add_argument("--retry-missing", action="store_true")
    args = parser.parse_args()
    path = DIRECTORY / "fitting_inputs.json.gz"
    if path.exists() and not args.retry_missing:
        parser.error("Fitting inputs already exist. Use the saved evidence.")
    protocol = load_protocol(DIRECTORY)
    last = date.fromisoformat(protocol["out_of_time_origins"][1])
    # Capture target release dates for possible training targets only. Scoring outcomes use a later separate read.
    first = [(series, START[series], last, None) for series in START]
    as_of = [(series, START[series], cutoff, cutoff) for cutoff in forecast_cutoffs(FIRST_INNER_ORIGIN, last)
             for series in START]
    jobs = first + as_of
    previous = read_bundle(path) if path.exists() else {}
    if previous and previous["protocol_sha256"] != PROTOCOL_HASH:
        parser.error("The previous capture does not match the frozen protocol.")
    initial = previous.get("initial", {})
    snapshots = previous.get("snapshots", {})
    if previous:
        jobs = [job for job in jobs if isinstance(
            initial.get(job[0]) if job[3] is None else snapshots.get(str(job[3]), {}).get(job[0]), str)]
        if not jobs:
            print("All fitting inputs are already verified.")
            return 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = tuple(pool.map(lambda job: fetch(*job), jobs))
    attempts = []
    for (series, _, _, cutoff), (batch, _) in zip(jobs, results, strict=True):
        old = initial.get(series) if cutoff is None else snapshots.get(str(cutoff), {}).get(series)
        if isinstance(old, str) or isinstance(batch, str):
            attempts.append({"series_id": series, "cutoff": cutoff, "previous_issue": old if isinstance(old, str) else None,
                             "issue": batch if isinstance(batch, str) else None})
        if cutoff is None:
            if not isinstance(batch, str):
                batch = replace(batch, observations=tuple(replace(row, value=None) for row in batch.observations))
            initial[series] = batch
        else:
            snapshots.setdefault(str(cutoff), {})[series] = batch
    staged = path.with_suffix(".tmp")
    save_bundle(staged, {"protocol_sha256": PROTOCOL_HASH, "initial": initial, "snapshots": snapshots,
                         "http_requests": previous.get("http_requests", 0) + sum(count for _, count in results),
                         "read_failures_and_retries": [*previous.get("read_failures_and_retries", ()), *attempts]})
    staged.replace(path)
    print(f"Saved {len(jobs)} scheduled reads and {sum(count for _, count in results)} HTTP attempts. "
          f"Unavailable reads: {sum(isinstance(batch, str) for batch, _ in results)}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
