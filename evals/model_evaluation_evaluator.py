"""Deterministic Stage 3.5 acceptance checks defined independently of live runs."""

from math import isclose, log, sqrt


def _values(metrics, expected):
    actual = {row["metric_id"]: row["value"] for row in metrics if row["status"] == "computed"}
    return actual.keys() == expected.keys() and all(isclose(actual[key], value, abs_tol=1e-10) for key, value in expected.items())


def assess(case, report, lead_calls):
    case_id = case["id"]
    result = report.get("model_evaluation") or {}
    roles = {item["role"] for item in report["execution"]["agent_executions"]}
    evidence = report["evidence_registry"]
    ids = result.get("evidence_ids", [])
    checks = {"report_evidence_resolves": set(report["evidence_ids"]) <= evidence.keys()}
    if case_id == "M03":
        compatibility = result.get("compatibility", {})
        checks["deterministic_rejection"] = (report["status"] == "clarification_required" and lead_calls == 0 and
                                             not roles and compatibility.get("primary_metric") == "roc_auc" and
                                             any(row["metric_id"] == "roc_auc" and row["status"] == "incompatible"
                                                 for row in compatibility.get("metrics", ())))
        return checks
    checks["completed"] = report["status"] == "completed" and lead_calls > 0
    if case_id == "M09":
        model = report["configuration"].get("model_specification", {})
        checks["feature_only"] = (roles == {"availability"} and not result and
                                  model.get("custom_model_name") == "Desk yield framework" and
                                  bool(report["features"]) and bool(report["features"][0]["availability_findings"]))
        return checks
    checks["agent_and_grounding"] = (roles == {"model_impact"} and bool(ids) and set(ids) <= evidence.keys() and
                                      all(evidence[key]["query_mode"] in ("model_evaluation", "saved_experiment") for key in ids))
    model, configuration = result.get("model_specification", {}), result.get("evaluation_configuration", {})
    readiness = result.get("readiness_details", {})
    if case_id in ("M01", "M02", "M04"):
        checks["plan_without_metrics"] = (result.get("status") == "evaluation_planned" and not result.get("metrics") and
                                            not result.get("applicable_risk_ids") and not result.get("controlled_experiment_verified"))
        requirements = {row["metric_id"]: row for row in readiness.get("metrics", ())}
        if case_id == "M01":
            checks["regression_requirements"] = (model.get("model_type") == "XGBoost Regressor" and
                configuration.get("primary_metric") == "rmse" and configuration.get("secondary_metrics") == ["mae"] and
                set(requirements) == {"rmse", "mae"} and all(set(row["missing_inputs"]) == {"y_true", "y_pred"}
                                                           for row in requirements.values()))
        elif case_id == "M02":
            checks["classification_requirements"] = (model.get("classification_subtype") == "binary" and
                model.get("model_type") == "Random Forest Classifier" and set(requirements) == {"roc_auc", "recall", "log_loss"}
                and "y_score or y_probability" in requirements["roc_auc"]["missing_inputs"] and
                "y_probability" in requirements["log_loss"]["missing_inputs"] and
                "y_pred or an explicit threshold with continuous outputs" in requirements["recall"]["missing_inputs"])
        else:
            checks["custom_declaration"] = (model.get("custom_model_name") == "Treasury Desk Action Engine" and
                len(requirements) == 1 and requirements.get("Review cost avoided", {}).get("status") == "configuration_only" and
                result.get("readiness") == "unsupported_evaluation")
    elif case_id in ("M05", "M06"):
        expected = ({"mse": 2 / 3, "rmse": sqrt(2 / 3), "mae": 2 / 3, "r_squared": 0} if case_id == "M05" else
                    {"accuracy": .5, "precision": .5, "recall": .5, "f1": .5, "roc_auc": .75, "average_precision": 5 / 6,
                     "log_loss": -log(.9 * .7 * .4 * .4) / 4, "brier_score": .205})
        checks["fixture_metrics"] = (result.get("status") == "metrics_computed" and result.get("input_source") ==
                                     "deterministic_test_fixture" and _values(result.get("metrics", ()), expected) and
                                      not result.get("controlled_experiment_verified"))
    elif case_id == "M07":
        pairs = result.get("comparisons", ())
        checks["descriptive_on_matched_rows"] = (result.get("sample_size") == 3 and len(pairs) == 1 and
            pairs[0]["signed_difference"] == -1 and pairs[0]["preferred_variant"] == "naive" and
            result.get("comparison_kind") == "descriptive" and result.get("applicable_risk_ids") == [] and
            result.get("controlled_experiment_verified") is False)
    elif case_id == "M08":
        variants = result.get("variant_results", {})
        references = {"naive": (.836377, .747994, .375807), "lag_adjusted": (1.146983, 1.034926, -.173892),
                      "point_in_time": (1.167916, 1.047223, -.217131)}
        checks["verified_ols_experiment"] = (result.get("sample_size") == 19 and
            result.get("experiment_provenance", {}).get("predictions_from_prior_fits") == 57 and
            result.get("controlled_experiment_verified") is True and set(result.get("applicable_risk_ids", ())) == {"R01", "R02"})
        matches = {}
        for variant, output in variants.items():
            values = {row["metric_id"]: row["value"] for row in output["metrics"] if row["status"] == "computed"}
            matches[variant] = (variant in references and set(values) == {"rmse", "mae", "r_squared", "mse"} and
                all(isclose(values[key], expected, abs_tol=1e-6) for key, expected in
                    zip(("rmse", "mae", "r_squared"), references[variant], strict=True)) and
                isclose(values["mse"], values["rmse"] ** 2, abs_tol=1e-12))
        checks["ols_metrics_and_mse"] = matches.keys() == references.keys() and all(matches.values())
    return checks
