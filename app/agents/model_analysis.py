"""Give Agent C qualified findings and bind its analysis to verified evidence."""

import re

from app.audit.schemas import json_data


def analysis_evidence(report):
    source = report or {}
    registry = source.get("evidence_registry", {})
    inputs = {row["index"]: row for row in source.get("configuration", {}).get("feature_inputs", ())}
    indicators = {row["feature_index"]: row for row in source.get("resolved_indicators", ())}
    features, findings = {}, {}

    def add(key, index, role, fact, ids):
        matched = tuple(dict.fromkeys(item for item in ids if item in registry and registry[item]["feature_index"] == index))
        if matched:
            findings[key] = {"index": index, "role": role, "fact": fact, "evidence_ids": matched}

    for feature in source.get("features", ())[:5]:
        index = feature["feature_index"]
        prefix = f"f{index + 1}"
        info, configured = indicators.get(index, {}), inputs.get(index, {})
        features[prefix] = {"series": info.get("series_id") or configured.get("series_id"),
                            "indicator": info.get("title") or configured.get("name"),
                            "period": configured.get("observation_start"),
                            "period_end": configured.get("observation_end"),
                            "availability": feature["historical_availability"], "revision": feature["revision_exposure"],
                            "usage": configured.get("usage")}
        if features[prefix]["period"] == features[prefix]["period_end"]:
            del features[prefix]["period_end"]
        for role, tag in (("availability", "a"), ("revision", "r")):
            for offset, finding in enumerate(feature[role + "_findings"][:2], 1):
                ids = [key for key in finding["evidence_ids"] if key in registry and
                       registry[key]["query_mode"] not in ("earlier_as_of", "earlier_eligibility_check")]
                primary = registry[ids[0]] if ids else {}
                details = primary.get("details", {})
                fact = {"category": finding["category"], "risk": finding["risk_status"]}
                if role == "revision" and "matched" in details:
                    fact.update(matched=details["matched"], changed=details["changed"])
                add(f"{prefix}{tag}{offset}", index, role, fact, ids)
        for offset, alternative in enumerate(feature["recommended_eligible_alternatives"][:2], 1):
            add(f"{prefix}e{offset}", index, "alternative",
                {"eligible_earlier_period": alternative.get("recommended_observation_date")},
                (alternative["evidence_id"],))
        for batch in source.get("historical_results", ()):
            role = batch["role"]
            if role not in ("availability", "revision"):
                continue
            tag = "ha" if role == "availability" else "hr"
            rows = [row for row in batch["rows"] if row["schedule"]["feature_index"] == index]
            for offset, row in enumerate(rows[:2], 1):
                scope = row["schedule"]
                key = f"{prefix}{tag}{offset}"
                if key not in findings:
                    add(key, index, role, {"period": scope["observation_date"], "cutoff": scope["forecast_cutoff"],
                                           "availability": row.get("availability"), "matched": row.get("comparison_possible"),
                                           "risk": row["risk"]["status"]}, row["evidence_ids"])
    return features, findings


CATEGORY_ORDER = ("feature_ablation", "historical_feature_storage", "validation_strategy_improvement",
                  "feature_substitution", "model_stability_investigation", "forecast_timing_adjustment")


def candidate_catalog(recommendations, findings):
    catalog = {}
    for category in CATEGORY_ORDER:
        candidate = next((row for row in recommendations if row["recommendation_category"] == category
                          and row["validation_status"] == "candidate_model_improvement"), None)
        if not candidate:
            continue
        supporting = set(candidate["supporting_evidence_ids"])
        matches = [finding for finding in findings.values() if supporting.intersection(finding["evidence_ids"])]
        if supporting and not matches:
            continue
        catalog[f"c{len(catalog) + 1}"] = {**candidate,
            "feature_indices": tuple(dict.fromkeys(row["index"] for row in matches)),
            "supporting_evidence_ids": tuple(dict.fromkeys(key for row in matches for key in row["evidence_ids"] if key in supporting))}
    return catalog


def analysis_context(request, features, findings, candidates, readiness):
    model = json_data(request.model_specification)
    settings = json_data(request.evaluation_configuration) or {}
    return {"model": {key: str(value)[:180] for key, value in model.items() if value is not None and key != "target_type"},
            "metrics": [metric for metric in (settings.get("primary_metric"), *settings.get("secondary_metrics", ())) if metric],
            "evaluation": readiness, "cutoff": (request.risk_context or {}).get("forecast_cutoff"),
            "features": features,
            "findings": {key: {"feature": f"f{row['index'] + 1}", **row["fact"]} for key, row in findings.items()},
            "candidates": {key: {"action": row["title"], "features": [f"f{index + 1}" for index in row["feature_indices"]]}
                           for key, row in candidates.items()}}


TEXT = {"type": "string"}


def _items(properties):
    return {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": properties,
                                                      "required": list(properties), "additionalProperties": False}}


ANALYSIS_FIELDS = {
    "implications": _items({"findings": {"type": "array", "maxItems": 3, "items": TEXT}, "mechanism": TEXT}),
    "interventions": _items({"candidate": TEXT, "why": TEXT, "tradeoff": TEXT, "test": TEXT}),
}

UNSUPPORTED = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|percent|basis points?)|\b\d{4}[-/]\d\d|(?<![\w])\d+\.\d+|"
    r"\b(?:rmse|mae|accuracy)\s*(?:=|of\s+\d|improved\s+by|fell\s+by)|"
    r"\b(?:proved|guarantees?|caused|has learned|model learned|we trained|we retrained|finalized (?:and public )?(?:data|values|observations|releases)|"
    r"was trained|was retrained|feature importance shows|coef(?:ficient)?s? (?:were|are)\s+\d)\b", re.I)
HYPOTHESIS = re.compile(r"\b(?:may|might|could|can|would|hypothesis|potential|if|test|check|evaluate)\b", re.I)
SERIES_ID = re.compile(r"\b[A-Z][A-Z0-9]{2,}\b")
TREE_MECHANISMS = r"\b(?:splits?|leaves|leaf|trees?|nonlinear interactions?|boosting|bagging)\b"
MODEL_MECHANISMS = (
    (r"xgboost|lightgbm|gradient boost", TREE_MECHANISMS,
     "tree splits, leaf estimation, boosting, or nonlinear interactions between features"),
    (r"random forest|decision tree", TREE_MECHANISMS, "tree splits, leaf estimation, or nonlinear interactions between features"),
    (r"\bols\b|\blinear regression|\bridge\b|lasso|elastic net|logistic regression",
     r"\b(?:coefficients?|regulari[sz]ation|linear associations?|penalt(?:y|ies)|likelihood)\b",
     "coefficient estimation, regularization, or likelihood estimation"),
    (r"\b(?:s?arima[x]?|var)\b", r"\b(?:exogenous|lags?|autoregressive|moving average|differencing|residuals?)\b",
     "lag selection, differencing, or use of exogenous inputs"),
)
METRIC_LABELS = {"RMSE", "MAE", "MSE", "MAPE", "RMSLE", "R2", "AUC", "F1"}
SUBSTITUTE_AVAILABILITY = re.compile(r"\b(?:fully|already|historically) available\b|\bavailable (?:prior to|before|by|at)\b", re.I)


def model_mechanism_rule(model_identity):
    for model, pattern, examples in MODEL_MECHANISMS:
        if re.search(model, model_identity, re.I):
            return pattern, examples
    return None, None


def _prose(value, *, hypothesis=False):
    if (not isinstance(value, str) or not 12 <= len(value.strip()) <= 380 or UNSUPPORTED.search(value)
            or any(any(char.isdigit() for char in token) and token not in METRIC_LABELS for token in SERIES_ID.findall(value))):
        raise ValueError("Use a short qualitative sentence without unsupported facts or numbers.")
    if hypothesis and not HYPOTHESIS.search(value):
        raise ValueError("Frame the mechanism as a hypothesis with 'could' or 'may'.")
    return value.strip()


def _items_checked(items, fields):
    if not isinstance(items, list) or not 1 <= len(items) <= 2:
        raise ValueError("Provide one or two items.")
    for row in items:
        if not isinstance(row, dict) or set(row) != set(fields):
            raise ValueError("Use the declared fields.")
        yield row


def bind_implications(items, findings, model_identity):
    output = []
    family, examples = model_mechanism_rule(model_identity)
    for row in _items_checked(items, ("findings", "mechanism")):
        keys = row["findings"]
        if (not isinstance(keys, list) or len(keys) > 3 or any(not isinstance(key, str) or key not in findings for key in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("Use only exact finding keys from the context.")
        if findings and not any(findings[key]["role"] in ("availability", "revision") for key in keys):
            raise ValueError("Cite at least one matching availability or revision finding.")
        indices = {findings[key]["index"] for key in keys if findings[key]["role"] != "alternative"}
        if any(findings[key]["index"] not in indices for key in keys):
            raise ValueError("An earlier observation must support a cited risk finding for the same feature.")
        mechanism = _prose(row["mechanism"], hypothesis=True)
        output.append({"feature_indices": sorted(indices), "finding_keys": keys,
                       "evidence_ids": tuple(dict.fromkeys(item for key in keys for item in findings[key]["evidence_ids"])),
                       "mechanism": mechanism, "verification": "analytical_hypothesis"})
    if family and not any(re.search(family, row["mechanism"], re.I) for row in output):
        connection = ("Explain how the cited temporal risk could affect that operation and the prediction target."
                      if findings else "Explain how that operation could affect evaluation of the prediction target.")
        raise ValueError(f"Explain a concrete learning or inference operation (e.g., {examples}). "
                         f"{connection} Propose a chronological test.")
    return output


def bind_interventions(items, candidates):
    output = []
    if not candidates and items == []:
        return output
    used = set()
    for row in _items_checked(items, ("candidate", "why", "tradeoff", "test")):
        key = row["candidate"]
        if not isinstance(key, str) or key not in candidates or key in used:
            raise ValueError("Select distinct candidate keys exactly as listed in the context.")
        used.add(key)
        candidate = candidates[key]
        rationale = _prose(row["why"])
        if (candidate["recommendation_category"] == "feature_substitution" and SUBSTITUTE_AVAILABILITY.search(rationale)
                and not HYPOTHESIS.search(rationale)):
            raise ValueError("Describe substitute availability as conditional on verifying its historical vintage.")
        output.append({"candidate_id": candidate["recommendation_id"], "title": candidate["title"],
                       "category": candidate["recommendation_category"], "feature_indices": candidate["feature_indices"],
                       "evidence_ids": candidate["supporting_evidence_ids"], "rationale": rationale,
                       "tradeoffs": _prose(row["tradeoff"]), "validation": _prose(row["test"]),
                       "additional_inputs": " ".join(candidate["required_inputs"]),
                       "verification": "candidate_requires_empirical_validation"})
    return output
