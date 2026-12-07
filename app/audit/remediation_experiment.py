"""Read the saved remediation artifacts without network access or model fitting."""

import csv
import json
from hashlib import sha256
from pathlib import Path
from statistics import mean

from app.modeling.remediation import D2, D3
from app.modeling.remediation_data import PROTOCOL_HASH, load_protocol
from app.modeling.model_specification import SAVED_OLS
from app.audit.schemas import json_data


REMEDIATION_ROOT = Path(__file__).resolve().parents[2] / "data" / "remediation"


def _verified(directory):
    protocol = load_protocol(directory)
    manifest = json.loads((directory / "remediation_manifest.json").read_text())
    if manifest["protocol_sha256"] != PROTOCOL_HASH:
        raise ValueError("Saved remediation manifest has an unexpected protocol digest.")
    for field, root in (("artifact_sha256", directory), ("input_sha256", directory.parent / "demo")):
        for name, expected in manifest[field].items():
            if Path(name).name != name or sha256((root / name).read_bytes()).hexdigest() != expected:
                raise ValueError("Saved remediation artifacts failed integrity verification.")
    return protocol, manifest


def _rows(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _score(directory, manifest, scope):
    name = f"{scope}_results.json"
    if name not in manifest["artifact_sha256"]:
        return {"status": "unavailable", "sample_size": 0, "reason": "No verified saved scoring results for this scope."}
    report = json.loads((directory / name).read_text())
    origins = set(report["matched_origins"])
    if report["sample_size"] != len(origins):
        raise ValueError("Saved matched sample count is inconsistent.")
    if origins:
        predictions = _rows(directory / f"{scope}_predictions.csv")
        by_variant = {name: {} for name in report["metrics"]}
        for row in predictions:
            group = by_variant[row["variant"]]
            if row["origin"] in group:
                raise ValueError("Duplicate saved forecast identity.")
            group[row["origin"]] = (row["target_start"], row["target_end"], row["actual"])
        reference = next(iter(by_variant.values()))
        if reference.keys() != origins or any(group != reference for group in by_variant.values()):
            raise ValueError("Saved forecasts do not share their evaluation sample and actuals.")
    return report


def _diagnostics(directory):
    weights = _rows(directory / "feature_risk_summary.csv")
    selected = [row for row in _rows(directory / "coefficient_diagnostics.csv")
                if row["period"] == "historical" and row["variant"] in (D2, D3)]
    coefficients = {}
    for variant in (D2, D3):
        group = [row for row in selected if row["variant"] == variant]
        if group:
            names = json.loads(group[0]["features"])
            slopes = [json.loads(row["standardized_coefficients"])[1:] for row in group]
            coefficients[variant] = {name: mean(abs(row[index]) for row in slopes) for index, name in enumerate(names)}
    return {"historical_mean_absolute_standardized_slopes": coefficients,
            "risk_rows": [{**row, "matched": int(row["matched"]), "changed": int(row["changed"]),
                           "requested": int(row["requested"]), "coverage": float(row["coverage"]),
                           "exposure": float(row["exposure"]) if row["exposure"] else None} for row in weights],
            "missing_evidence_neutral_count": sum(row["status"] != "verified" for row in weights),
            "risk_pair_source": "feature_risk_pairs.csv.gz", "coefficient_source": "coefficient_diagnostics.csv",
            "limitations": "Fold-local slope magnitude and revision frequency do not establish causal contribution or predictive usefulness."}


def inspect_saved_remediation_experiment(*, directory=REMEDIATION_ROOT, topics=()):
    directory = Path(directory)
    try:
        protocol, manifest = _verified(directory)
        historical = _score(directory, manifest, "historical")
        out_of_time = _score(directory, manifest, "out_of_time")
        diagnostics = _diagnostics(directory) if set(topics) & {"risk_weights", "regularization", "validation"} else None
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError, IndexError):
        return {"scope": "saved_experiment", "status": "unavailable", "historical": {"sample_size": 0},
                "out_of_time": {"sample_size": 0}, "reason": "The saved remediation evidence is missing or failed integrity checks.",
                "limitations": ["No performance conclusion can be verified."]}
    evidence_paths = ["remediation_manifest.json", "remediation_protocol.json", "historical_results.json",
                      "historical_predictions.csv", "selected_configurations.csv", "training_provenance.csv",
                      "inner_validation.csv", "feature_risk_summary.csv", "feature_risk_pairs.csv.gz",
                      "coefficient_diagnostics.csv", "pre_scoring_forecasts.json.gz", "out_of_time_results.json",
                      "out_of_time_predictions.csv", "out_of_time_feature_provenance.json.gz", "out_of_time_scoring_source.json"]
    return {"scope": "saved_experiment", "status": "experiment_evaluated" if historical["sample_size"] else "unavailable",
            "model_specification": json_data(SAVED_OLS), "protocol": protocol, "protocol_sha256": PROTOCOL_HASH,
            "historical": historical, "out_of_time": out_of_time, "diagnostics": diagnostics,
            "source_artifacts": [f"data/remediation/{name}" for name in evidence_paths if name in manifest["artifact_sha256"]],
            "generated_at": manifest["generated_at"], "requested_topics": list(topics),
            "limitations": manifest["limitations"], "intervention_is_leakage_risk": False}


def compare_remediation_results(scope="historical", *, directory=REMEDIATION_ROOT):
    if scope not in ("historical", "out_of_time"):
        raise ValueError("Select historical or out_of_time remediation comparisons.")
    return inspect_saved_remediation_experiment(directory=directory)[scope]


def inspect_out_of_time_validation(*, directory=REMEDIATION_ROOT):
    return compare_remediation_results("out_of_time", directory=directory)
