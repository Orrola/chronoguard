"""Strict matched-sample comparisons for temporal prediction variants."""

from itertools import combinations
from math import isfinite

from app.modeling.metric_engine import DEFAULT_MAX_ROWS, _configuration, evaluate_output, prepare_prediction_output
from app.modeling.metric_registry import METRICS


def metric_difference(metric_id, first, second):
    metric = METRICS.get(metric_id)
    direction = metric.optimization_direction if metric else None
    if first is None or second is None:
        return {"signed_difference": None, "absolute_difference": None, "relative_difference_percent": None,
                "relative_denominator": None, "optimization_direction": direction, "preferred_variant": None}
    delta = first - second
    relative = (delta / second * 100 if metric and metric.relative_comparison_policy == "positive_baseline"
                and second > 0 else None)
    if relative is not None and not isfinite(relative):
        relative = None
    return {"signed_difference": delta, "absolute_difference": abs(delta), "relative_difference_percent": relative,
            "relative_denominator": second if relative is not None else None, "optimization_direction": direction,
            "preferred_variant": ("tie" if delta == 0 else "first" if (delta < 0) == (direction == "minimize") else "second")
            if direction in ("minimize", "maximize") else None}


def _target_identity(output, model):
    return output.prediction_target or model.prediction_target, output.target_units or model.target_units


def compare_prediction_outputs(outputs, model, configuration=None, *, max_rows=DEFAULT_MAX_ROWS):
    """Require the complete identity set and identical outcomes, even if rows are reordered."""
    model, config, compatibility = _configuration(model, configuration)
    if compatibility["status"] != "configuration_accepted":
        raise ValueError("Resolve the evaluation configuration before comparing outputs.")
    if not isinstance(outputs, (list, tuple)) or not 2 <= len(outputs) <= 3:
        raise ValueError("Supply two or three temporal prediction variants.")
    prepared = tuple(prepare_prediction_output(item, max_rows=max_rows) for item in outputs)
    if None in {item.variant for item in prepared} or len({item.variant for item in prepared}) != len(prepared):
        raise ValueError("Prediction variants must be distinct temporal datasets.")
    if any(item.y_true is None or item.evaluation_ids is None for item in prepared):
        raise ValueError("Comparison requires actual outcomes and explicit evaluation identities for every variant.")
    if (model.prediction_task == "time_series_forecasting" or model.forecast_horizon is not None
            or any(item.forecast_cutoffs is not None for item in prepared)) and any(item.forecast_cutoffs is None for item in prepared):
        raise ValueError("Supply forecast cutoffs for every variant in a forecast comparison.")
    target, units = _target_identity(prepared[0], model)
    if target is None or units is None or any(_target_identity(item, model) != (target, units) for item in prepared):
        raise ValueError("Comparison requires the same explicit target definition and target units.")

    def rows(item):
        return dict(zip(item.evaluation_ids, zip(item.y_true, item.forecast_cutoffs or (None,) * len(item.y_true), strict=True), strict=True))

    reference = rows(prepared[0])
    for item in prepared[1:]:
        candidate = rows(item)
        if candidate.keys() != reference.keys():
            raise ValueError("Evaluation identity sets do not match.")
        for key, (label, cutoff) in candidate.items():
            expected_label, expected_cutoff = reference[key]
            matching_type = model.resolved_target_type == "continuous" or type(label) is type(expected_label)
            if not matching_type or label != expected_label:
                raise ValueError("Actual outcomes do not match by evaluation identity.")
            if cutoff != expected_cutoff:
                raise ValueError("Forecast cutoffs do not match by evaluation identity.")

    results = {item.variant: evaluate_output(model, config, item, max_rows=max_rows) for item in prepared}
    pairs = []
    for first, second in combinations(results, 2):
        for left, right in zip(results[first]["metrics"], results[second]["metrics"], strict=True):
            if left["effective_parameters"] != right["effective_parameters"]:
                raise ValueError("Effective metric parameters and thresholds differ across variants.")
            difference = metric_difference(left["metric_id"], left["value"], right["value"])
            preferred = difference["preferred_variant"]
            if preferred in ("first", "second"):
                difference["preferred_variant"] = first if preferred == "first" else second
            pairs.append({"first_variant": first, "second_variant": second, "metric_id": left["metric_id"],
                          "first_value": left["value"], "second_value": right["value"],
                          "comparison_status": "compared" if difference["signed_difference"] is not None else "unavailable",
                          **difference})
    return {"comparison_kind": "descriptive", "controlled_experiment_verified": False, "applicable_risk_ids": [],
            "comparison_status": "model_outputs_compared" if any(row["comparison_status"] == "compared" for row in pairs)
            else "insufficient_evaluation_evidence",
            "sample_size": len(reference), "evaluation_ids": list(reference), "excluded_identities": [],
            "prediction_target": target, "target_units": units, "variant_results": results, "comparisons": pairs,
            "experiment_provenance": {item.variant: {"source": item.source or "caller_supplied",
                                      "provenance_status": "caller_declared" if item.provenance else "not_supplied",
                                      "details": item.provenance} for item in prepared},
            "limitations": ["Caller metadata does not independently verify temporal controls or causal effects."]}
