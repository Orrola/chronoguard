"""Fit the frozen remediation experiment, then score verified 2026 outcomes separately."""

import argparse
import csv
import gzip
import json
from collections import Counter
from datetime import date, datetime, timezone
from hashlib import sha256
from math import isclose

from app.audit.model_impact_tools import ModelImpactTools
from app.audit.schemas import json_data
from app.audit.tools import DEMO_ROOT
from app.data.dataset_builder import TARGET_SERIES, forecast_cutoffs, quarter_months
from app.modeling.remediation import C, D, score_predictions, run_walk_forward
from app.modeling.remediation_data import PROTOCOL_HASH, extended_row, load_protocol, read_bundle, restore_read, save_bundle
from app.modeling.remediation_data import saved_rows, score_completed_target, target_calendar
from scripts.fetch_remediation_inputs import fetch


DIRECTORY = DEMO_ROOT.parent / "remediation"
LIMITS = (
    "Historical outcomes were inspected before this protocol and are retrospective development evidence.",
    "The 2026 evaluation is supplementary; the matched sample is too small for inference about long-run superiority.",
    "The intervention comparison is descriptive and does not identify causal feature effects.",
    "A neutral penalty represents insufficient archive evidence when coverage thresholds are not met.",
    "No model is fitted when an agent reads these artifacts.",
)


def _write_json(path, obj):
    path.write_text(json.dumps(json_data(obj), indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def _write_csv(name, rows):
    if not rows:
        return
    path = DIRECTORY / name
    opener = gzip.open if name.endswith(".gz") else open
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with opener(path, "wt", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(json_data(value), separators=(",", ":")) if isinstance(value, (list, tuple, dict))
                             else value for key, value in row.items()})


def _scored_report(result, actuals, protocol, scope):
    score = score_predictions(result["predictions"], actuals, protocol)
    counts = Counter(row["selected"][0] for row in result["selections"] if str(row["origin"]) in score["matched_origins"])
    report = {key: value for key, value in score.items() if key != "scored_predictions"}
    report.update({"scope": scope, "status": "evaluated" if score["sample_size"] else "unavailable",
                   "selected_strategy_frequency": counts, "selections": result["selections"],
                   "fit_failures": result["fit_failures"], "limitations": LIMITS})
    _write_csv(f"{scope}_predictions.csv", score["scored_predictions"])
    return report


def _file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def _manifest(states):
    inputs = ("backtest_manifest.json", "backtest_predictions.csv", "build_manifest.json", "feature_provenance.csv",
              "target_provenance.csv", "naive_aligned.csv", "lag_adjusted_aligned.csv", "point_in_time_aligned.csv")
    _write_json(DIRECTORY / "remediation_manifest.json", {
        "experiment_id": "chronoguard_pit_remediation_v1", "generated_at": datetime.now(timezone.utc),
        "protocol_sha256": PROTOCOL_HASH, "input_sha256": {name: _file_hash(DEMO_ROOT / name) for name in inputs},
        "artifact_sha256": {path.name: _file_hash(path) for path in sorted(DIRECTORY.iterdir())
                            if path.is_file() and path.name != "remediation_manifest.json"},
        "status": states, "limitations": LIMITS,
    })


def reconstruct_fits(protocol):
    bundle = read_bundle(DIRECTORY / "fitting_inputs.json.gz")
    if bundle["protocol_sha256"] != PROTOCOL_HASH:
        raise ValueError("Fitting evidence does not match the frozen protocol.")
    snapshots = {date.fromisoformat(origin): {series: restore_read(raw) for series, raw in items.items()}
                 for origin, items in bundle["snapshots"].items()}
    first = {series: restore_read(raw, release_dates_only=True) for series, raw in bundle["initial"].items()}
    old_rows, old_targets, actuals = saved_rows(DEMO_ROOT)
    historical_origins = forecast_cutoffs(*map(date.fromisoformat, protocol["historical_origins"]))
    out_origins = forecast_cutoffs(*map(date.fromisoformat, protocol["out_of_time_origins"]))
    # Keep held-out outcomes outside both fitting calls.
    historical = run_walk_forward(old_rows, old_targets, snapshots, historical_origins, protocol)
    reference = {row.cutoff: row.predicted for row in ModelImpactTools().predictions["point_in_time"]}
    if any(not isclose(row["prediction"], reference[row["origin"]], abs_tol=protocol["historical_baseline_tolerance"], rel_tol=0)
           for row in historical["predictions"] if row["variant"] == C):
        raise ValueError("Reconstructed historical Model C predictions differ from the saved baseline.")
    new_rows, feature_issues = [], {}
    for origin in out_origins:
        row, why = extended_row(origin, snapshots[origin], first)
        if row is None:
            feature_issues[str(origin)] = why
        else:
            new_rows.append(row)
    new_targets = target_calendar(out_origins, first[TARGET_SERIES])
    oot = run_walk_forward((*old_rows, *new_rows), {**old_targets, **new_targets}, snapshots, out_origins, protocol, out_of_time=True)
    oot["fit_failures"].update(feature_issues)
    return bundle, actuals, historical, oot, new_rows, feature_issues


def fit(protocol):
    output = DIRECTORY / "pre_scoring_forecasts.json.gz"
    if output.exists():
        raise ValueError("Preserve the existing fits and reuse the archived pre-scoring forecasts.")
    bundle, actuals, historical, oot, new_rows, feature_issues = reconstruct_fits(protocol)
    # Seal forecasts before a scoring-vintage request can be made.
    save_bundle(output, {"protocol_sha256": PROTOCOL_HASH, "sealed_at": datetime.now(timezone.utc),
                         "out_of_time_predictions": oot["predictions"], "out_of_time_selections": oot["selections"],
                         "out_of_time_fit_failures": oot["fit_failures"]})
    save_bundle(DIRECTORY / "out_of_time_feature_provenance.json.gz", {"rows": new_rows, "feature_issues": feature_issues})
    hist = _scored_report(historical, {str(key): value for key, value in actuals.items()}, protocol, "historical")
    hist["baseline_reproduced_on_matched_sample"] = True
    hist["fitting_http_requests"] = bundle["http_requests"]
    hist["fitting_read_failures_and_retries"] = bundle.get("read_failures_and_retries", [])
    _write_json(DIRECTORY / "historical_results.json", hist)
    for key, filename in (("training_provenance", "training_provenance.csv"), ("risk_summary", "feature_risk_summary.csv"),
                          ("risk_pairs", "feature_risk_pairs.csv.gz"), ("inner_validation", "inner_validation.csv"),
                          ("coefficients", "coefficient_diagnostics.csv"), ("selections", "selected_configurations.csv")):
        _write_csv(filename, [{"period": period, **row} for period, panel in (("historical", historical), ("out_of_time", oot))
                             for row in panel[key]])
    _manifest({"historical": hist["status"], "out_of_time": "prediction_sealed"})
    print(f"Historical matched sample: {hist['sample_size']}; out-of-time forecasts sealed: "
          f"{sum(row['variant'] == D for row in oot['predictions'])}.", flush=True)


def score_2026(protocol):
    manifest = json.loads((DIRECTORY / "remediation_manifest.json").read_text())
    if (DIRECTORY / "out_of_time_results.json").exists():
        raise ValueError("Preserve the existing scoring result.")
    if manifest["protocol_sha256"] != PROTOCOL_HASH:
        raise ValueError("The prediction manifest does not match the frozen protocol.")
    for file in ("pre_scoring_forecasts.json.gz", "fitting_inputs.json.gz"):
        if _file_hash(DIRECTORY / file) != manifest["artifact_sha256"][file]:
            raise ValueError("A pre-scoring input or forecast artifact changed.")
    sealed = read_bundle(DIRECTORY / "pre_scoring_forecasts.json.gz")
    if sealed["protocol_sha256"] != PROTOCOL_HASH:
        raise ValueError("The forecasts do not match the frozen protocol.")
    scoring_date = date.fromisoformat(protocol["out_of_time_scoring_vintage"])
    origins = forecast_cutoffs(*map(date.fromisoformat, protocol["out_of_time_origins"]))
    bundle = read_bundle(DIRECTORY / "fitting_inputs.json.gz")
    release_calendar = target_calendar(origins, restore_read(bundle["initial"][TARGET_SERIES], release_dates_only=True))
    response, calls = fetch(TARGET_SERIES, date(2026, 1, 1), date(2026, 9, 1), scoring_date)
    raw = {"scoring_read": json_data(response), "scoring_vintage": scoring_date, "http_requests": calls}
    _write_json(DIRECTORY / "out_of_time_scoring_source.json", raw)
    observation_read = restore_read(raw["scoring_read"])
    actuals, provenance = {}, []
    for origin in origins:
        target = release_calendar[origin]
        actual, issue = score_completed_target(origin, scoring_date, target, observation_read)
        if actual is not None:
            actuals[str(origin)] = actual
        provenance.append({"origin": origin, "target_start": target.observation_dates[0],
                           "target_months": target.observation_dates, "first_recorded_releases": target.first_releases,
                           "last_required_release": target.complete_on, "actual": actual, "issue": issue,
                           "forecast_issue": sealed["out_of_time_fit_failures"].get(str(origin))})
    result = {"predictions": sealed["out_of_time_predictions"], "selections": sealed["out_of_time_selections"],
              "fit_failures": sealed["out_of_time_fit_failures"]}
    report = _scored_report(result, actuals, protocol, "out_of_time")
    report.update({"scoring_vintage": scoring_date, "scoring_http_requests": calls, "coverage": provenance,
                   "forecasts_sealed_at": sealed["sealed_at"],
                   "status": "evaluated" if report["sample_size"] == len(origins) else
                   "partial_evaluation" if report["sample_size"] else "unavailable"})
    _write_json(DIRECTORY / "out_of_time_results.json", report)
    _manifest({"historical": manifest["status"]["historical"], "out_of_time": report["status"]})
    print(f"2026 matched sample: {report['sample_size']}/{len(origins)}. Scoring calls: {calls}.", flush=True)


def replay(protocol):
    """Independently reproduce the fits and metrics from saved reads without writing artifacts."""
    _, historical_actuals, historical, oot, _, _ = reconstruct_fits(protocol)
    archive = read_bundle(DIRECTORY / "pre_scoring_forecasts.json.gz")
    if json_data(oot["predictions"]) != archive["out_of_time_predictions"] or json_data(oot["selections"]) != archive["out_of_time_selections"]:
        raise ValueError("Replayed out-of-time predictions or selections disagree with the sealed forecast.")
    old = json.loads((DIRECTORY / "historical_results.json").read_text())
    fresh = score_predictions(historical["predictions"], {str(key): value for key, value in historical_actuals.items()}, protocol)
    if json_data(historical["selections"]) != old["selections"] or fresh["metrics"] != old["metrics"]:
        raise ValueError("Replayed historical selections or metrics disagree with archived results.")
    scoring = json.loads((DIRECTORY / "out_of_time_results.json").read_text())
    known = {row["origin"]: row["actual"] for row in scoring["coverage"] if row["actual"] is not None}
    fresh = score_predictions(oot["predictions"], known, protocol)
    if fresh["metrics"] != scoring["metrics"]:
        raise ValueError("Replayed out-of-time metrics disagree with archived results.")
    print(f"Reproduced {old['sample_size']} historical and {scoring['sample_size']} out-of-time matched outcomes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("fit", "score_2026", "replay"))
    args = parser.parse_args()
    protocol = load_protocol(DIRECTORY)
    {"fit": fit, "score_2026": score_2026, "replay": replay}[args.phase](protocol)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
