"""Bounded deterministic metric computation on supplied evaluation rows."""

from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
from itertools import groupby
from json import dumps
from math import fsum, isfinite, log, log1p, sqrt

from app.modeling.metric_registry import METRICS, validate_evaluation_configuration
from app.modeling.model_specification import EvaluationConfiguration, ModelSpecification, validate_model_specification


DEFAULT_MAX_ROWS = 10_000
MAX_ROWS = 100_000
VARIANTS = ("naive", "lag_adjusted", "point_in_time")


def _bounded_text(value, name, limit=1000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{name} must be a nonempty string of at most {limit} characters.")


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _array(value, name, maximum):
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{name} must contain between 1 and {maximum} rows.")
    return tuple(value)


def _identity(value):
    return type(value) is int and abs(value) < 2**63 or isinstance(value, str) and 0 < len(value.strip()) <= 256 and len(value) <= 256


@dataclass(frozen=True, slots=True)
class PredictionOutput:
    y_true: tuple | None = None
    y_pred: tuple | None = None
    y_score: tuple | None = None
    y_probability: tuple | None = None
    evaluation_ids: tuple | None = None
    forecast_cutoffs: tuple | None = None
    variant: str | None = None
    prediction_target: str | None = None
    target_units: str | None = None
    source: str | None = None
    metric_config: dict | None = None
    provenance: dict | None = None


def prepare_prediction_output(output, *, max_rows=DEFAULT_MAX_ROWS):
    """Validate size and row identity before any metric computations."""
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError("Invalid maximum evaluation row count.")
    if isinstance(output, dict):
        try:
            output = PredictionOutput(**output)
        except TypeError:
            raise ValueError("Unexpected prediction output fields.") from None
    if not isinstance(output, PredictionOutput):
        raise ValueError("Supply a prediction output object.")
    arrays = {name: _array(getattr(output, name), name, max_rows) for name in
              ("y_true", "y_pred", "y_score", "y_probability", "evaluation_ids", "forecast_cutoffs")}
    if len({len(rows) for rows in arrays.values() if rows is not None}) > 1:
        raise ValueError("All supplied evaluation arrays must have equal lengths.")
    identities = arrays["evaluation_ids"]
    if identities is not None and (not all(map(_identity, identities)) or len(set(identities)) != len(identities)):
        raise ValueError("Evaluation identities must be unique, bounded strings or integers.")
    for cutoff in arrays["forecast_cutoffs"] or ():
        try:
            if type(cutoff) is not str or cutoff != date.fromisoformat(cutoff).isoformat():
                raise ValueError
        except ValueError:
            raise ValueError("Forecast cutoffs must use YYYY-MM-DD dates.") from None
    for name in ("prediction_target", "target_units", "source"):
        value = getattr(output, name)
        if value is not None:
            _bounded_text(value, name)
    if output.variant is not None and output.variant not in VARIANTS:
        raise ValueError("Unknown temporal dataset variant.")
    settings = EvaluationConfiguration(metric_config=output.metric_config).metric_config if output.metric_config is not None else None
    provenance = output.provenance
    if provenance is not None:
        allowed = {"training_procedure", "training_sample_ids", "historical_label_handling",
                   "feature_reconstruction", "risk_control_conditions", "prediction_source"}
        if not isinstance(provenance, dict) or set(provenance) - allowed:
            raise ValueError("Unexpected experiment provenance fields.")
        provenance = dict(provenance)
        for name, value in provenance.items():
            if name == "training_sample_ids":
                ids = _array(value, name, max_rows)
                if ids is None or not all(map(_identity, ids)) or len(set(ids)) != len(ids):
                    raise ValueError("Training-sample identities must be valid and unique.")
                provenance[name] = ids
            else:
                _bounded_text(value, name)
    return PredictionOutput(**arrays, variant=output.variant, prediction_target=output.prediction_target,
                            target_units=output.target_units, source=output.source, metric_config=settings, provenance=provenance)


def _validate_values(output, target):
    for name in ("y_score", "y_probability"):
        values = getattr(output, name)
        if values is not None and not all(_number(value) for value in values):
            raise ValueError(f"{name} must contain finite numbers.")
    if output.y_probability is not None and not all(0 <= value <= 1 for value in output.y_probability):
        raise ValueError("Probabilities must be in [0, 1].")
    for values in (output.y_true, output.y_pred):
        if target == "continuous" and values is not None and not all(map(_number, values)):
            raise ValueError("Continuous labels and predictions must be finite numbers.")
        if target not in ("continuous", "binary") and values is not None and not all(
                _number(value) or type(value) is bool or isinstance(value, str) and _identity(value) for value in values):
            raise ValueError("Evaluation labels and predictions must be finite scalars.")
    if target != "binary":
        return
    labels = (output.y_true or ()) + (output.y_pred or ())
    if any(type(value) not in (int, bool, str) or type(value) is not bool and not _identity(value) for value in labels):
        raise ValueError("Binary labels must be bounded strings, integers, or booleans.")
    if len({type(value) for value in labels}) > 1 or len(set(labels)) > 2:
        raise ValueError("Use one label encoding and at most two classes across actual and predicted labels.")


def _configuration(model, configuration):
    if isinstance(model, dict):
        try:
            model = ModelSpecification(**model)
        except TypeError:
            raise ValueError("Invalid model specification fields.") from None
    config = (EvaluationConfiguration.from_json(configuration) if isinstance(configuration, dict) else
              EvaluationConfiguration() if configuration is None else configuration)
    return model, config, validate_evaluation_configuration(model, config)


def _validate_alignment_metadata(output, model, config):
    if output.prediction_target is not None and model.prediction_target is not None and output.prediction_target != model.prediction_target:
        raise ValueError("Prediction outputs must use the configured target definition.")
    if output.target_units is not None and model.target_units is not None and output.target_units != model.target_units:
        raise ValueError("Prediction outputs must use the configured target units.")
    if output.metric_config is not None and not _same_parameters(output.metric_config, config.metric_config):
        raise ValueError("Prediction outputs must use the configured metric parameters and thresholds.")


def _same_parameters(first, second):
    # JSON preserves the distinction between boolean labels and integer labels.
    return dumps(first, sort_keys=True) == dumps(second, sort_keys=True)


def _metric_inputs(row, output, target):
    if row["status"] != "compatible":
        return ()
    missing = []
    if output.y_true is None:
        missing.append("y_true")
    name, params = row["metric_id"], row["parameters"]
    if target == "continuous":
        if output.y_pred is None:
            missing.append("y_pred")
    elif name in ("log_loss", "brier_score"):
        if output.y_probability is None:
            missing.append("y_probability")
    elif name in ("roc_auc", "average_precision"):
        if output.y_score is None and output.y_probability is None:
            missing.append("y_score or y_probability")
    elif "threshold" in params:
        source = params.get("threshold_source", "probability" if output.y_probability is not None else "score")
        if getattr(output, f"y_{source}") is None:
            missing.append(f"y_{source}")
        elif source == "probability" and not 0 <= params["threshold"] <= 1:
            raise ValueError("A probability threshold must be in [0, 1].")
    elif output.y_pred is None:
        missing.append("y_pred or an explicit threshold with continuous outputs")
    if target == "binary":
        positive = params["positive_label"]
        labels = (output.y_true or ()) + (output.y_pred or ())
        if labels and (type(positive) is not type(labels[0]) or len(set(labels) | {positive}) > 2):
            raise ValueError("The positive class must match the binary label encoding.")
    return tuple(missing)


def inspect_evaluation_readiness(model, configuration=None, output=None, *, max_rows=DEFAULT_MAX_ROWS):
    model, config, validation = _configuration(model, configuration)
    prepared = prepare_prediction_output(output if output is not None else PredictionOutput(), max_rows=max_rows)
    if validation["status"] == "configuration_accepted":
        _validate_alignment_metadata(prepared, model, config)
        _validate_values(prepared, model.resolved_target_type)
    metrics = [{**row, "missing_inputs": list(_metric_inputs(row, prepared, model.resolved_target_type))} if
               validation["status"] == "configuration_accepted" else row for row in validation["metrics"]]
    readiness = "clarification_required" if validation["status"] != "configuration_accepted" else (
        "metric_selection_required" if not metrics else
        "ready" if all(row["status"] == "compatible" and not row["missing_inputs"] for row in metrics)
        else "inputs_or_configuration_required" if any(row["status"] in ("compatible", "missing_configuration")
                                                       for row in metrics) else "unsupported_evaluation")
    return {**validation, "metrics": metrics, "readiness": readiness,
            "evaluation_sample_size": len(prepared.y_true or ())}


def _regression(name, actual, predicted):
    if name == "mae":
        return fsum(abs(a - p) for a, p in zip(actual, predicted, strict=True)) / len(actual), None
    if name == "r_squared" and all(value == actual[0] for value in actual):
        return None, "R-squared is undefined for constant actual outcomes."
    squared = fsum((p - a) ** 2 for a, p in zip(actual, predicted, strict=True))
    if name == "mse":
        return squared / len(actual), None
    if name == "rmse":
        return sqrt(squared / len(actual)), None
    mean = fsum(actual) / len(actual)
    total = fsum((value - mean) ** 2 for value in actual)
    return (1 - squared / total, None) if total else (None, "R-squared is undefined for constant actual outcomes.")


def _ranked(name, labels, scores):
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or name == "roc_auc" and not negatives:
        return None, "ROC-AUC requires both classes." if name == "roc_auc" else "Average precision requires actual positives."
    ordered = sorted(zip(scores, labels, strict=True), key=lambda pair: pair[0], reverse=True)
    seen_positive = seen_negative = 0
    pair_wins = 0
    precision_terms = []
    for _, group in groupby(ordered, key=lambda pair: pair[0]):
        block = tuple(label for _, label in group)
        positive = sum(block)
        negative = len(block) - positive
        # Higher-scored positives outrank this block's negatives. Ties contribute half.
        pair_wins += (2 * seen_positive + positive) * negative
        seen_positive += positive
        seen_negative += negative
        precision_terms.append((positive / positives) * (seen_positive / (seen_positive + seen_negative)))
    return (pair_wins / (2 * positives * negatives) if name == "roc_auc" else fsum(precision_terms)), None


def _binary(name, output, params):
    actual = tuple(label == params["positive_label"] for label in output.y_true)
    if name in ("roc_auc", "average_precision"):
        return _ranked(name, actual, output.y_score if output.y_score is not None else output.y_probability)
    if name == "brier_score":
        return fsum((p - a) ** 2 for a, p in zip(actual, output.y_probability, strict=True)) / len(actual), None
    if name == "log_loss":
        epsilon = 1e-15
        clipped = (min(1 - epsilon, max(epsilon, p)) for p in output.y_probability)
        return -fsum(log(p) if a else log1p(-p) for a, p in zip(actual, clipped, strict=True)) / len(actual), None
    if "threshold" in params:
        source = params.get("threshold_source", "probability" if output.y_probability is not None else "score")
        predicted = tuple(value >= params["threshold"] for value in getattr(output, f"y_{source}"))
    else:
        predicted = tuple(label == params["positive_label"] for label in output.y_pred)
    tp = sum(p and a for p, a in zip(predicted, actual, strict=True))
    if name == "accuracy":
        return sum(p == a for p, a in zip(predicted, actual, strict=True)) / len(actual), None
    numerator, denominator = {"precision": (tp, sum(predicted)), "recall": (tp, sum(actual)),
                              "f1": (2 * tp, sum(predicted) + sum(actual))}[name]
    return (numerator / denominator, None) if denominator else (None, f"{name} has a zero denominator.")


def _units(metric, units):
    label = {"percent yield": "percentage points", None: "target units"}.get(units, units)
    return {"target units": label, "squared target units": f"({label})^2"}.get(metric.unit_description, metric.unit_description)


def evaluate_output(model, configuration, output, *, max_rows=DEFAULT_MAX_ROWS):
    model, config, _ = _configuration(model, configuration)
    output = prepare_prediction_output(output, max_rows=max_rows)
    readiness = inspect_evaluation_readiness(model, config, output, max_rows=max_rows)
    results = []
    for row in readiness["metrics"]:
        name = row["metric_id"]
        metric = METRICS.get(name)
        status, value, reason = row["status"], None, None
        if status == "compatible" and readiness["status"] != "configuration_accepted":
            status = "incompatible"
            reason = "Resolve the evaluation configuration before computation."
        elif status == "compatible" and row["missing_inputs"]:
            status = "missing_required_inputs"
        elif status == "compatible":
            try:
                if model.resolved_target_type == "continuous":
                    value, reason = _regression(name, output.y_true, output.y_pred)
                else:
                    value, reason = _binary(name, output, row["parameters"])
                if value is not None and not isfinite(value):
                    raise ArithmeticError
                status = "computed" if value is not None else "undefined"
            except ArithmeticError:
                value, reason, status = None, "Numerical computation exceeded finite precision.", "execution_failure"
        custom = row["definition"] if metric is None else None
        effective = dict(row["parameters"])
        if "threshold" in effective:
            effective.setdefault("threshold_source", "probability" if output.y_probability is not None else "score")
        results.append({**row, "status": status, "value": value, "reason": reason, "effective_parameters": effective,
                        "optimization_direction": metric.optimization_direction if metric else
                        custom["optimization_direction"] if custom else None,
                        "units": _units(metric, model.target_units or output.target_units) if metric else custom["unit"] if custom else None,
                        "sample_size": len(output.y_true or ()),
                        "limitations": metric.limitations if metric else "No trusted evaluator is registered for this metric."})
    digest = sha256(dumps(asdict(output), sort_keys=True, allow_nan=False).encode()).hexdigest()
    states = {row["status"] for row in results}
    status = ("metrics_computed" if "computed" in states else "execution_failure" if "execution_failure" in states else
              "metrics_undefined" if "undefined" in states else readiness["readiness"])
    return {"readiness": readiness, "metrics": results, "sample_size": len(output.y_true or ()),
            "evaluation_ids": list(output.evaluation_ids or ()), "forecast_cutoffs": list(output.forecast_cutoffs or ()),
            "excluded_identities": [], "input_sha256": digest, "input_source": output.source or "caller_supplied",
            "status": status}


def evaluate_predictions(y_true, y_pred=None, prediction_task=None, metrics=None, y_score=None, y_probability=None,
                         metric_config=None, *, target_type=None, classification_subtype=None, target_units=None,
                         evaluation_ids=None, max_rows=DEFAULT_MAX_ROWS):
    """Evaluate a single output without depending on its model algorithm."""
    model = ModelSpecification(prediction_task, target_type=target_type, classification_subtype=classification_subtype,
                               target_units=target_units)
    if metrics is not None and (not isinstance(metrics, (list, tuple)) or not 1 <= len(metrics) <= 21):
        raise ValueError("Supply a nonempty array of metric IDs.")
    config = EvaluationConfiguration(primary_metric=metrics[0] if metrics else None,
                                     secondary_metrics=tuple(metrics[1:]) if metrics else (),
                                     metric_config=metric_config if metric_config is not None else {})
    return evaluate_output(model, config, PredictionOutput(y_true, y_pred, y_score, y_probability, evaluation_ids), max_rows=max_rows)
