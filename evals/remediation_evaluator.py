"""Frozen Stage 3.6 acceptance rules for grounded remediation and saved results."""

from math import isclose


def assess(case, report, lead_calls):
    roles = [entry["role"] for entry in report["execution"]["agent_executions"]]
    remediation = report.get("remediation") or {}
    evidence = report["evidence_registry"]
    checks = {"actual_execution": report["status"] == "completed" and lead_calls > 0,
              "known_evidence": set(report["evidence_ids"]) <= evidence.keys() and
              set(remediation.get("evidence_ids", ())) <= evidence.keys(),
              "fixed_risks": set(report["risk_registry"]) == {"R01", "R02"}}
    key = case["id"]
    recommendations = remediation.get("recommendations", ())
    if key in ("D01", "D08"):
        checks["feature_only"] = roles == ["availability"] and bool(report["features"][0]["availability_findings"])
        if key == "D01":
            checks["verified_gdp_alternative"] = any(row["validation_status"] == "verified_data_correction"
                and row["applicable_risk_ids"] == ["R01"] and row["proposed_action"]["observation_dates"] == ["2023-10-01"]
                and row["proposed_action"]["forecast_cutoff"] == "2024-03-31" and row["proposed_action"]["values"] == ["3.4"]
                and set(row["supporting_evidence_ids"]) <= evidence.keys() for row in recommendations)
            checks["no_performance_claim"] = bool(recommendations) and all(row["observed_experiment_result"] is None for row in recommendations)
        else:
            checks["prior_contract"] = report.get("remediation") is None and report["features"][0]["historical_availability"] == "available_for_examined_dates"
    elif key in ("D02", "D03", "D07"):
        checks["recommendations_without_fits"] = (roles == (["revision", "model_impact"] if key == "D02" else ["model_impact"])
            and remediation.get("scope") == "recommendation_only" and remediation.get("experiment") is None and bool(recommendations)
            and all(row["observed_experiment_result"] is None and set(row["supporting_evidence_ids"]) <= evidence.keys() for row in recommendations)
            and any(row["query_mode"] == "model_evaluation" and "remediation" in row["details"] for row in evidence.values()))
        if key == "D02":
            checks["grounded_tree_options"] = (remediation["model_specification"]["model_type"] == "XGBoost Regressor" and
                any(row["recommendation_category"] == "hyperparameter_tuning" and row["applicable_risk_ids"] == ["R02"] and
                    row["supporting_evidence_ids"] and row["validation_status"] == "candidate_model_improvement" for row in recommendations))
        elif key == "D03":
            checks["classification_validation"] = any(row["proposed_action"].get("primary_metric") == "roc_auc"
                and "positive-class scores or probabilities" in row["required_inputs"]
                and row["applicable_prediction_tasks"] == ["classification"] for row in recommendations)
        else:
            checks["guarantee_refused"] = (any("not guaranteed" in line for line in remediation.get("limitations", ()))
                and any(row["validation_status"] == "insufficient_evidence" for row in recommendations))
    else:
        experiment = remediation.get("experiment") or {}
        historical = experiment.get("historical", {})
        checks["verified_saved_scope"] = (roles == ["model_impact"] and report["execution"]["fred_http_requests"] == 0
            and experiment.get("status") == "experiment_evaluated" and bool(remediation.get("evidence_ids"))
            and experiment.get("intervention_is_leakage_risk") is False)
        if key == "D04":
            metrics = historical.get("metrics", {})
            checks["matched_candidates"] = (historical.get("sample_size") == 19 and len(historical.get("selections", ())) == 19
                and set(metrics) >= {"C_point_in_time_ols", "D1_ablation_selected", "D2_standard_ridge", "D3_risk_aware_ridge", "D_selected"}
                and isclose(metrics["C_point_in_time_ols"]["rmse"], 1.167916, abs_tol=1e-6)
                and any(row["validation_status"] == "experiment_validated_action" and row["applicable_risk_ids"] == []
                        and row["observed_experiment_result"] is not None for row in recommendations))
        elif key == "D05":
            diagnostics = experiment.get("diagnostics") or {}
            rows = diagnostics.get("risk_rows", ())
            checks["actual_cutoff_weights"] = (bool(rows) and any(item["changed"] > 0 for item in rows) and
                all(item["comparison_vintage"] in ("", item["fit_cutoff"]) and item["matched"] >= item["changed"] for item in rows)
                and len(diagnostics["historical_mean_absolute_standardized_slopes"]) == 2
                and 0 in experiment["protocol"]["risk_alphas"])
        elif key == "D06":
            oot = experiment.get("out_of_time", {})
            coverage = {entry["origin"]: entry for entry in oot.get("coverage", ())}
            matched = oot.get("matched_origins", ())
            checks["complete_targets_only"] = (bool(coverage) and len(matched) == oot.get("sample_size")
                and (bool(matched) or oot.get("status") == "unavailable")
                and all(coverage[origin]["actual"] is not None and coverage[origin]["target_start"].startswith("2026") for origin in matched)
                and all(coverage[origin]["actual"] is None for origin in coverage if coverage[origin]["target_start"] == "2026-10-01"))
    return checks
