"""Pinned protocol and cutoff-specific public inputs for the remediation experiment."""

import csv
import gzip
import json
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

from app.audit.schemas import json_data
from app.data.dataset_builder import FEATURES, TARGET_SERIES, Read, component_dates, first_release, quarter_end
from app.data.dataset_builder import quarter_months, quarter_start, select_quarter, shift_month, transform
from app.data.schemas import Observation, ObservationBatch, QueryMode, Retrieval, SeriesMetadata
from app.modeling.backtest import load_aligned_data
from app.modeling.schemas import TargetEvidence


PROTOCOL_HASH = "312cfcacb76a9aba3c2f7ba2ba2266a47797c4b046c7467fcb20692a509edca9"


def load_protocol(directory):
    raw = (directory / "remediation_protocol.json").read_bytes()
    marker = (directory / "remediation_protocol.sha256").read_text().split()
    if marker != [PROTOCOL_HASH, "remediation_protocol.json"] or sha256(raw).hexdigest() != PROTOCOL_HASH:
        raise ValueError("The frozen remediation protocol does not match its pinned digest.")
    return json.loads(raw)


def save_bundle(path, payload):
    path.write_bytes(gzip.compress(json.dumps(json_data(payload), sort_keys=True, separators=(",", ":")).encode(), mtime=0))


def read_bundle(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def restore_read(item, *, release_dates_only=False):
    if isinstance(item, str):
        return Read(issue=item)

    def retrieval(raw):
        return Retrieval(raw["source_endpoint"], QueryMode(raw["query_mode"]), datetime.fromisoformat(raw["retrieved_at"]),
                         date.fromisoformat(raw["requested_as_of"]) if raw["requested_as_of"] else None)

    raw_meta = item["metadata"]
    dates = {name: date.fromisoformat(raw_meta[name]) for name in
             ("observation_start", "observation_end", "realtime_start", "realtime_end")}
    meta = SeriesMetadata(**(raw_meta | dates | {"retrieval": retrieval(raw_meta["retrieval"])}))
    rows = tuple(Observation(date.fromisoformat(row["observation_date"]),
                             Decimal(row["value"]) if row["value"] is not None and not release_dates_only else None,
                             date.fromisoformat(row["realtime_start"]), date.fromisoformat(row["realtime_end"]),
                             date.fromisoformat(row["first_recorded_release_date"]) if row["first_recorded_release_date"] else None)
                 for row in item["observations"])
    return Read(ObservationBatch(meta, date.fromisoformat(item["observation_start"]), date.fromisoformat(item["observation_end"]),
                                rows, retrieval(item["retrieval"])))


@dataclass(frozen=True, slots=True)
class PITRow:
    cutoff: date
    target_start: date
    target_end: date
    features: tuple[float, ...]
    components: tuple[dict, ...]


def saved_rows(demo):
    data = load_aligned_data(demo)
    with (demo / "feature_provenance.csv").open(newline="", encoding="utf-8") as file:
        provenance = {(row["forecast_cutoff"], row["feature_name"]): row for row in csv.DictReader(file)
                      if row["dataset_version"] == "point_in_time"}
    rows = []
    for row in data.rows["point_in_time"]:
        components = []
        for feature in FEATURES:
            item = provenance[str(row.cutoff), feature.name]
            components.append({"feature": feature.name, "series_id": feature.series_id,
                               "selected_quarter": item["selected_quarter_start"],
                               "days": json.loads(item["component_observation_dates"]),
                               "values": json.loads(item["component_values"]),
                               "validity": json.loads(item["returned_realtime_intervals"]),
                               "value": item["final_feature_value"], "vintage": item["value_requested_as_of"],
                               "retrieved_at": item["retrieval_timestamp"], "source": item["source_endpoint"]})
        rows.append(PITRow(row.cutoff, row.target_start, row.target_end, row.features, tuple(components)))
    calendar = {cutoff: replace(target, initial_values=(None,) * 3, realized_values=())
                for cutoff, target in data.targets.items()}
    return tuple(rows), calendar, {row.cutoff: row.actual for row in data.rows["point_in_time"]}


def extended_row(cutoff, snapshots, first):
    if cutoff != quarter_end(quarter_start(cutoff)):
        raise ValueError("Remediation forecast origins must be quarter ends.")
    proof, values = [], []
    for feature in FEATURES:
        snapshot = snapshots[feature.series_id]
        selection = select_quarter(feature, cutoff, snapshot, first[feature.series_id])
        if selection.quarter is None:
            return None, f"{feature.name}: {selection.status}. {selection.reason}"
        days = component_dates(feature, selection.quarter)
        observations = tuple(snapshot.rows[day] for day in days)
        value, reason = transform(observations, feature.transformation)
        if value is None:
            return None, f"{feature.name}: {reason}"
        proof.append({"feature": feature.name, "series_id": feature.series_id,
                      "selected_quarter": selection.quarter, "days": days,
                      "values": [item.value for item in observations],
                      "validity": [(item.realtime_start, item.realtime_end) for item in observations],
                      "vintage": cutoff, "retrieved_at": snapshot.retrieved_at, "source": snapshot.batch.retrieval.source_endpoint,
                      "first_recorded_releases": [first_release(first[feature.series_id], day) for day in days],
                      "value": value, "rejected_quarters": selection.rejected})
        values.append(float(value))
    start = shift_month(quarter_start(cutoff), 3)
    return PITRow(cutoff, start, quarter_end(start), tuple(values), tuple(proof)), ""


def target_calendar(cutoffs, first):
    if first.batch is not None and (first.batch.series_id != TARGET_SERIES or
                                    first.batch.retrieval.query_mode != QueryMode.INITIAL_RELEASE):
        raise ValueError("Expected first-recorded GS10 release dates.")
    targets = {}
    for cutoff in cutoffs:
        days = quarter_months(shift_month(quarter_start(cutoff), 3))
        releases = tuple(first_release(first, day) for day in days)
        complete = max(releases) if all(releases) else None
        targets[cutoff] = TargetEvidence(days, releases, complete, (None,) * 3, (None,) * 3, ())
    return targets


def score_completed_target(cutoff, scoring_date, target, read):
    if quarter_end(shift_month(quarter_start(cutoff), 3)) >= scoring_date:
        return None, "Target quarter was incomplete at the scoring date."
    if not target.complete_on or target.complete_on > scoring_date:
        return None, "Three first-recorded target releases were not verified by the scoring date."
    if read.batch is None:
        return None, read.issue
    if (read.batch.series_id != TARGET_SERIES or read.batch.retrieval.query_mode != QueryMode.AS_OF
            or read.batch.retrieval.requested_as_of != scoring_date):
        raise ValueError("The target scoring vintage is not authorized by the protocol.")
    observations = tuple(read.rows.get(day) for day in target.observation_dates)
    if any(row is None or row.is_missing or not row.realtime_start <= scoring_date <= row.realtime_end for row in observations):
        return None, "The scoring vintage lacks three valid target values."
    return sum(row.value for row in observations) / 3, ""
