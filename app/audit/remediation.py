"""Deterministic remediation proposals derived from verified audit evidence."""

from dataclasses import asdict

from app.audit.remediation_schema import Recommendation, REMEDIATION_TOPICS, VALIDATION_STATUSES
from app.audit.schemas import json_data
from app.modeling.model_specification import validate_model_specification


CATEGORIES = ("observation_period_correction", "point_in_time_vintage_correction", "forecast_timing_adjustment",
              "historical_feature_storage", "feature_ablation", "feature_selection", "feature_substitution",
              "regularization", "hyperparameter_tuning", "model_stability_investigation", "validation_strategy_improvement")


def inspect_remediation_capabilities():
    return {"categories": CATEGORIES, "validation_statuses": VALIDATION_STATUSES, "topics": REMEDIATION_TOPICS,
            "remediation_training": "offline_predefined_experiment_only", "customer_training_supported": False,
            "saved_comparison": "PIT OLS versus inner-selected PIT intervention", "new_risk_types": []}


def get_remediation_recommendations(audit=None, model=None, evaluation=None):
    """Constrain numerical corrections to matching, cutoff-valid evidence records."""
    report = json_data(audit) if audit is not None else {}
    model = json_data(model) if model is not None else report.get("configuration", {}).get("model_specification")
    model_status = validate_model_specification(model) if model is not None else None
    valid_model = model_status is not None and not model_status["issues"]
    identity = (model_status["model_identity"] or "") if valid_model else ""
    task = model.get("prediction_task") if valid_model else None
    registry = report.get("evidence_registry", {})
    names = {r["feature_index"]: r["feature"] for r in report.get("resolved_indicators", ())}
    recommendations, risks, dedup = [], {}, set()

    def add(category, title, features, risk_ids, ids, description, action, mechanism, inputs, method,
            *, status="candidate_model_improvement", limits=("Observed improvement is unknown for this model.",)):
        key = category, status, tuple(features), tuple(ids)
        if key in dedup:
            return
        dedup.add(key)
        recommendations.append(Recommendation(
            f"rem-{len(recommendations) + 1:03d}", category, title, tuple(features), tuple(risk_ids), model, tuple(ids),
            description, action, description, mechanism, tuple(inputs), (identity,) if identity else (), (task,) if task else (),
            ("Recheck chronological coverage and business timing before changing production inputs.",),
            status, method, None, limits))

    def risk_ids_of(record, idx):
        if record["status"] not in ("CONFIRMED_LEAKAGE", "POTENTIAL_RISK"):
            return ()
        return tuple(key for key in record["evidence_ids"] if key in registry and registry[key]["feature_index"] == idx)

    def correction(idx, risk, ids, alternative):
        key = alternative.get("evidence_id")
        record = registry.get(key)
        if record is None or record["feature_index"] != idx:
            return
        modes = (("earlier_eligibility_check", "schedule_eligible_alternative", "cached_demo_provenance")
                 if risk == "R01" else ("as_of", "schedule_as_of", "cached_demo_provenance"))
        if record["query_mode"] not in modes:
            return
        cutoff = alternative.get("forecast_cutoff") or alternative.get("cutoff")
        if cutoff is None or record["forecast_cutoff"] != cutoff or not record["retrieved_at"] or not record["units"]:
            return
        day = alternative.get("observation_date") or alternative.get("recommended_observation_date")
        arrays = [record[name] for name in ("observation_dates", "observed_values", "realtime_intervals")]
        if len({len(items) for items in arrays}) != 1:
            return
        values = list(zip(*arrays, strict=True))
        if day is not None:
            values = [item for item in values if item[0] == day]
        if not values or any(day > cutoff or value is None or not interval or not interval[0] <= cutoff <= interval[1]
                             for day, value, interval in values):
            return
        if record["query_mode"] == "cached_demo_provenance" and record["details"].get("version") != "point_in_time":
            return
        feature = names.get(idx, record["series_id"])
        if risk == "R01":
            title, category = "Use an eligible earlier observation", "observation_period_correction"
        else:
            title, category = "Use the cutoff-valid vintage", "point_in_time_vintage_correction"
        add(category, title, (feature,), (risk,), (key, *[item for item in ids if item != key]),
            "The archived observation and value are supported at the original forecast cutoff.",
            {"series_id": record["series_id"], "observation_dates": [item[0] for item in values],
             "values": [item[1] for item in values], "units": record["units"], "forecast_cutoff": cutoff, "as_of": cutoff},
            "Enforce the original historical information constraint.", (), "Check the stored observation identities and vintage intervals.",
            status="verified_data_correction", limits=("Verified historical eligibility does not establish predictive usefulness.",))

    for feature in report.get("features", ()):
        idx = feature["feature_index"]
        for risk, record in feature["risks"].items():
            ids = risk_ids_of(record, idx)
            if not ids:
                continue
            risks.setdefault(risk, []).append((names.get(idx, str(idx)), ids[0]))
            key = "recommended_eligible_alternatives" if risk == "R01" else "recommended_historical_vintages"
            for alternative in feature[key]:
                correction(idx, risk, ids, alternative)
            if risk == "R02":
                for evidence_id in ids:
                    item = registry[evidence_id]
                    if item["query_mode"] == "cached_demo_provenance" and item["details"].get("version") == "point_in_time":
                        correction(idx, risk, ids, {"evidence_id": evidence_id, "cutoff": item["forecast_cutoff"]})
    for visit in report.get("historical_results", ()):
        for row in visit["rows"]:
            idx, record = row["schedule"]["feature_index"], row["risk"]
            risk = record["definition"]["risk_id"]
            ids = risk_ids_of(record, idx)
            alternative = row.get("eligible_alternative") if risk == "R01" else row.get("eligible_historical_version")
            if ids and alternative:
                correction(idx, risk, ids, alternative)

    def group(*risk_keys):
        entries = [entry for key in risk_keys for entry in risks.get(key, ())]
        return tuple(dict.fromkeys(name for name, _ in entries)), tuple(dict.fromkeys(key for _, key in entries))

    if "R01" in risks:
        affected, evidence = group("R01")
        add("forecast_timing_adjustment", "Audit a feasible later cutoff", affected, ("R01",), evidence,
            "The existing cutoff has verified release-related exposure.", {"condition": "Business horizon permits a later cutoff."},
            "A later cutoff can admit additional releases while shortening lead time.", ("business timing constraints", "release schedule"),
            "Re-audit the proposed cutoff and evaluate on aligned chronological samples.")
        add("feature_substitution", "Investigate a higher-frequency substitute", affected, ("R01",), evidence,
            "A substitute may restore information lost to delayed publication.", {}, "Replace a delayed measurement with verified timely inputs.",
            ("candidate series", "historical vintages"), "Validate economic equivalence, availability and out-of-sample utility.")
    if "R02" in risks:
        affected, evidence = group("R02")
        add("historical_feature_storage", "Retain versioned feature snapshots", affected, ("R02",), evidence,
            "The audit has evidence of future-vintage exposure.", {"keys": ["series_id", "observation_date", "vintage", "cutoff"]},
            "Make original values reproducible across training and inference.", ("timestamped feature ledger",),
            "Replay historical feature generation under the original cutoff.")
    risk_keys = tuple(risks)
    affected, evidence = group(*risk_keys)
    if valid_model and affected:
        add("feature_ablation", "Test targeted PIT feature ablation", affected, risk_keys, evidence,
            "Audit-exposed inputs justify a sensitivity test.", {"retain_baseline": True},
            "Measure sensitivity while holding sample and vintage controls fixed.",
            ("point-in-time features", "matched predictions and labels"), "Use nested chronological validation and matched outcomes.")
        if len(affected) > 1:
            add("feature_selection", "Select among eligible feature subsets", affected, risk_keys, evidence,
                "Multiple affected features motivate a small eligibility-constrained search.", {}, "Test redundancy within eligible feature sets.",
                ("point-in-time features",), "Select inside chronological validation folds only.")
        lowered = identity.lower()
        if any(word in lowered for word in ("xgboost", "lightgbm", "forest", "boost", "tree")):
            add("hyperparameter_tuning", "Test bounded tree complexity", affected, risk_keys, evidence,
                "Audit exposure warrants checks on tree dependence after PIT correction.",
                {"candidates": ["shallower trees", "stronger leaf regularization", "feature subsampling"]},
                "Limit reliance on fragile interactions.", ("training configuration", "chronological PIT partitions"),
                "Choose complexity in inner folds and compare the untouched outer predictions.")
        elif any(word in lowered for word in ("linear", "ols", "ridge", "lasso", "logistic")):
            add("regularization", "Test fold-local regularization", affected, risk_keys, evidence,
                "An exposed feature may be influential in a linear fit.", {"candidates": ["Ridge"]},
                "Shrink unstable slopes using only eligible standardized training features.", ("training matrix", "historical labels"),
                "Compare with the matched regularization-free baseline.")
            add("model_stability_investigation", "Inspect standardized coefficients by cutoff", affected, risk_keys, evidence,
                "Coefficient stability is a separate diagnostic motivated by the feature audit.", {},
                "Compare sensitivity after accounting for feature scale.", ("fold-level model coefficients", "scaling provenance"),
                "Use standardized and original-scale trajectories.")
    if valid_model and model_status["prediction_metrics_computable"]:
        classification = model_status["target_type"] == "binary"
        action = {"split": "expanding_or_rolling_chronological", "hold_out": "future periods"}
        if evaluation:
            config = json_data(evaluation)
            action["primary_metric"] = config.get("primary_metric")
        if classification:
            action["decision_policy"] = "Fix the positive class and choose any threshold inside chronological validation."
        add("validation_strategy_improvement", "Validate intervention on chronological folds", affected, risk_keys, evidence,
            "Validate against the stated task and keep feature reconstruction fixed.",
            action, "Separate configuration selection from final evaluation.",
            ("historically available binary labels", "positive-class scores or probabilities", "class and threshold conventions") if classification else
            ("time-indexed outcomes", "historically eligible features", "matched prediction identities"),
            "Use inner chronological folds for tuning and outer matched samples for evaluation.")
    if not recommendations or not risks:
        add("validation_strategy_improvement", "Obtain evidence for feature-specific remediation", (), (), (),
            "Feature-level historical risk evidence is insufficient for a targeted correction.",
            {}, "Establish data eligibility before comparing modeling interventions.", ("verified feature audit", "model and evaluation inputs"),
            "Audit availability and revisions under explicit cutoffs.", status="insufficient_evidence",
            limits=("Customer model execution and performance guarantees are outside scope.",))
    return {"scope": "recommendation_only", "recommendations": json_data(recommendations), "supporting_risk_ids": list(risks),
            "model_specification": model, "model_diagnostics": {"status": "requires_supported_artifacts"},
            "limitations": ["No customer model was trained. No model-performance gain is guaranteed."]}


def verified_experiment_action(result, evidence_id):
    from app.modeling.remediation import C, D

    pair = next((row for row in result.get("historical", {}).get("comparisons", ()) if
                 row["baseline"] == C and row["candidate"] == D and row["metric"] == "rmse"), None)
    if pair is None or pair["observed_status"] == "insufficient_evidence":
        return None
    return asdict(Recommendation(
        "rem-exp-pit", "validation_strategy_improvement", "Evaluate inner-selected PIT remediation",
        tuple(result["protocol"]["features"]), (), result.get("model_specification"), (evidence_id,),
        "The saved intervention and baseline were evaluated on matched PIT samples.", {"strategy": result["protocol"]["selection"]},
        "The matched comparison evaluates the procedure under the same recorded information constraints.",
        "Selection compares eligible ablation, Ridge and risk-weighted Ridge.", (), ("PIT OLS", "PIT Ridge"),
        ("time_series_forecasting",), ("Observed performance can improve or deteriorate.",),
        "experiment_validated_action", "Frozen nested chronological walk-forward evaluation.", pair,
        tuple(result.get("limitations", ()))))
