"""Immutable metric definitions and deterministic compatibility checks."""

from dataclasses import asdict, dataclass
from types import MappingProxyType

from app.modeling.model_specification import EvaluationConfiguration, ModelSpecification, validate_model_specification


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    metric_id: str
    display_name: str
    definition: str
    applicable_prediction_tasks: tuple[str, ...]
    supported_target_types: tuple[str, ...]
    required_inputs: tuple[str, ...]
    optional_parameters: tuple[str, ...]
    optimization_direction: str
    valid_range: tuple[float | None, float | None] | None
    unit_description: str
    relative_comparison_policy: str
    implementation_status: str
    limitations: str
    required_parameters: tuple[str, ...] = ()


REGRESSION = ("regression", "time_series_forecasting")
CLASSIFICATION = ("classification", "time_series_forecasting")
THRESHOLD = ("threshold", "threshold_source")


def _metric(key, name, definition, tasks, targets, inputs, direction, bounds, units, limitations, *,
            parameters=(), required=(), relative="disabled", status="computable"):
    return MetricDefinition(key, name, definition, tasks, targets, inputs, parameters, direction, bounds, units, relative,
                            status, limitations, required)


_ROWS = (
    _metric("mse", "MSE", "Mean of squared prediction errors.", REGRESSION, ("continuous",), ("y_true", "y_pred"),
            "minimize", (0, None), "squared target units", "Sensitive to extreme errors.", relative="positive_baseline"),
    _metric("rmse", "RMSE", "Square root of mean squared error.", REGRESSION, ("continuous",), ("y_true", "y_pred"),
            "minimize", (0, None), "target units", "Sensitive to extreme errors.", relative="positive_baseline"),
    _metric("mae", "MAE", "Mean absolute prediction error.", REGRESSION, ("continuous",), ("y_true", "y_pred"),
            "minimize", (0, None), "target units", "Weights absolute errors linearly.", relative="positive_baseline"),
    _metric("r_squared", "R-squared", "One minus squared error divided by total squared deviations from the actual mean.",
            REGRESSION, ("continuous",), ("y_true", "y_pred"), "maximize", (None, 1), "dimensionless",
            "Undefined when actual outcomes are constant."),
    _metric("accuracy", "Accuracy", "Fraction of labels predicted correctly.", CLASSIFICATION, ("binary",),
            ("y_true", "y_pred or explicit threshold and scores or probabilities"), "maximize", (0, 1), "fraction",
            "Can conceal class imbalance.", parameters=THRESHOLD, required=("positive_label",)),
    _metric("precision", "Precision", "True positives divided by predicted positives.", CLASSIFICATION, ("binary",),
            ("y_true", "y_pred or explicit threshold and scores or probabilities"), "maximize", (0, 1), "fraction",
            "Undefined with no predicted positives.", parameters=THRESHOLD, required=("positive_label",)),
    _metric("recall", "Recall", "True positives divided by actual positives.", CLASSIFICATION, ("binary",),
            ("y_true", "y_pred or explicit threshold and scores or probabilities"), "maximize", (0, 1), "fraction",
            "Undefined with no actual positives.", parameters=THRESHOLD, required=("positive_label",)),
    _metric("f1", "F1", "Twice the true positives divided by twice the true positives plus false positives and false negatives.",
            CLASSIFICATION, ("binary",), ("y_true", "y_pred or explicit threshold and scores or probabilities"),
            "maximize", (0, 1), "fraction", "Undefined when neither actual nor predicted positives exist.", parameters=THRESHOLD, required=("positive_label",)),
    _metric("roc_auc", "ROC-AUC", "Probability that a positive outranks a negative, with half credit for ties.", CLASSIFICATION,
            ("binary",), ("y_true", "y_score or y_probability"), "maximize", (0, 1), "fraction",
            "Undefined when the actual sample contains only one class.", required=("positive_label",)),
    _metric("average_precision", "Average Precision", "Sum of precision weighted by increases in recall at distinct score thresholds.",
            CLASSIFICATION, ("binary",), ("y_true", "y_score or y_probability"), "maximize", (0, 1), "fraction",
            "Uses step-weighted precision, with no trapezoidal interpolation. Undefined with no actual positives.",
            required=("positive_label",)),
    _metric("log_loss", "Log Loss", "Mean negative log likelihood of the actual binary labels.", CLASSIFICATION, ("binary",),
            ("y_true", "y_probability"), "minimize", (0, None), "nats", "Probabilities are clipped to [1e-15, 1 - 1e-15].",
            required=("positive_label",)),
    _metric("brier_score", "Brier Score", "Mean squared error of positive-class probabilities.", CLASSIFICATION, ("binary",),
            ("y_true", "y_probability"), "minimize", (0, 1), "dimensionless", "Requires positive-class probabilities.",
            required=("positive_label",)),
    _metric("mase", "MASE", "Mean absolute error scaled by the in-sample naive forecast error.", ("time_series_forecasting",),
            ("continuous",), ("y_true", "y_pred", "training_series"), "minimize", (0, None), "dimensionless",
            "Requires a suitable in-sample naive baseline with a nonzero scale.", required=("seasonal_period",),
            status="configuration_only"),
    _metric("smape", "sMAPE", "Mean symmetric absolute percentage error scaled by the magnitudes of actuals and predictions.",
            ("time_series_forecasting",), ("continuous",), ("y_true", "y_pred"), "minimize", (0, 200), "percent",
            "Requires a zero-pair convention.", required=("zero_pair_policy",), status="configuration_only"),
    _metric("ndcg_at_k", "NDCG@K", "Discounted cumulative gain normalized by ideal gain at cutoff K.", ("ranking",), ("relevance",),
            ("query_groups", "relevance_labels", "ranking_scores"), "maximize", (0, 1), "fraction",
            "Requires graded relevance rules and an empty ideal gain convention.", required=("k", "relevance_convention"),
            status="configuration_only"),
    _metric("precision_at_k", "Precision@K", "Fraction of the top K retrieved results judged relevant.", ("ranking",), ("relevance",),
            ("query_groups", "relevance_labels", "ranking_scores"), "maximize", (0, 1), "fraction",
            "Requires a binary relevance and a short-list convention.", required=("k", "relevance_convention"),
            status="configuration_only"),
    _metric("recall_at_k", "Recall@K", "Fraction of relevant results retrieved among the top K.", ("ranking",), ("relevance",),
            ("query_groups", "relevance_labels", "ranking_scores"), "maximize", (0, 1), "fraction",
            "Requires a convention for groups without relevant items.", required=("k", "relevance_convention"),
            status="configuration_only"),
    _metric("map", "MAP", "Mean average precision across query groups.", ("ranking",), ("relevance",),
            ("query_groups", "relevance_labels", "ranking_scores"), "maximize", (0, 1), "fraction",
            "Requires query grouping, relevance conventions, and rules for groups without relevant items.",
            parameters=("k",), required=("relevance_convention",), status="configuration_only"),
    _metric("sharpe_ratio", "Sharpe Ratio", "Mean excess strategy return divided by its volatility.", ("financial_strategy",), ("returns",),
            ("strategy_returns", "positions", "costs", "benchmark_returns"), "maximize", None, "dimensionless",
            "Requires aligned return, risk-free benchmark, and annualization conventions.",
            required=("return_frequency", "benchmark_convention", "annualization"), status="configuration_only"),
    _metric("maximum_drawdown_magnitude", "Maximum Drawdown Magnitude", "Largest proportional peak-to-trough loss.",
            ("financial_strategy",), ("returns",), ("strategy_returns", "positions", "costs"), "minimize", (0, 1), "fraction",
            "Requires a positive wealth path, cash-flow rules, and a net return convention.",
            required=("return_convention",), status="configuration_only"),
    _metric("cumulative_return", "Cumulative Return", "Net compounded strategy growth over the evaluation sample.",
            ("financial_strategy",), ("returns",), ("strategy_returns", "positions", "costs"), "maximize", (-1, None), "fraction",
            "Requires net returns and consistent compounding and cash-flow rules.",
            required=("return_convention",), status="configuration_only"),
    _metric("expected_credit_loss", "Expected Credit Loss", "Scenario-weighted discounted credit loss over a stated horizon.",
            ("classification", "regression", "financial_strategy"), ("binary", "continuous", "returns"),
            ("default_probabilities", "loss_given_default", "exposure_at_default", "scenario_weights", "discount_factors"),
            "minimize", (0, None), "currency", "Requires compatible probability and loss horizons and discount conventions.",
            required=("loss_horizon", "currency"), status="configuration_only"),
    _metric("customer_defined_kpi", "Customer-defined KPI", "Business outcome defined by an explicit custom metric declaration.",
            ("regression", "classification", "time_series_forecasting", "ranking", "financial_strategy", "other"),
            ("continuous", "binary", "categorical", "multilabel", "relevance", "returns", "other"),
            ("custom_metric_definition", "business_data"), "user_defined", None, "user-defined units",
            "Accepts a declaration without evaluating formulas.", status="configuration_only"),
)
METRICS = MappingProxyType({row.metric_id: row for row in _ROWS})
DEFAULTS = MappingProxyType({"continuous": ("rmse", "mae", "r_squared"), "binary": ("roc_auc", "average_precision", "log_loss")})


def list_metric_catalog():
    return [asdict(metric) for metric in METRICS.values()]


def _compatible(metric, model):
    return model.prediction_task in metric.applicable_prediction_tasks and model.resolved_target_type in metric.supported_target_types


def get_applicable_metrics(model):
    if isinstance(model, dict):
        try:
            model = ModelSpecification(**model)
        except TypeError:
            raise ValueError("Invalid model specification fields.") from None
    if validate_model_specification(model)["issues"]:
        return []
    return [asdict(metric) for metric in METRICS.values() if _compatible(metric, model)]


def _parameter_error(name, value):
    if name in ("k", "seasonal_period", "annualization"):
        return type(value) is not int or value < 1
    if name == "threshold":
        return type(value) not in (int, float)
    if name == "threshold_source":
        return value not in ("score", "probability")
    if name == "positive_label":
        return type(value) not in (str, int, bool)
    return not isinstance(value, str) or not value.strip()


def validate_evaluation_configuration(model, configuration=None):
    if isinstance(model, dict):
        try:
            model = ModelSpecification(**model)
        except TypeError:
            raise ValueError("Invalid model specification fields.") from None
    config = (EvaluationConfiguration.from_json(configuration) if isinstance(configuration, dict) else
              EvaluationConfiguration() if configuration is None else configuration)
    if not isinstance(config, EvaluationConfiguration):
        raise ValueError("Supply a valid evaluation configuration.")
    spec = validate_model_specification(model)
    recommendations = DEFAULTS.get(model.resolved_target_type, ()) if config.recommend_defaults else ()
    custom = {item.name: item for item in config.custom_metrics}
    selected = tuple(dict.fromkeys(item for item in (config.primary_metric, *config.secondary_metrics,
                                                      *config.business_metrics, *custom) if item))
    rows, issues = [], list(spec["issues"])
    if set(custom) & METRICS.keys():
        issues.append("Custom metrics cannot redefine registered metric IDs.")
    if set(config.metric_config) - set(selected or recommendations):
        issues.append("Metric parameters must refer to selected or recommended metrics.")
    for name in selected or recommendations:
        metric = METRICS.get(name)
        params = config.metric_config.get(name, {})
        if metric is None:
            declaration = custom.get(name)
            rows.append({"metric_id": name, "status": "configuration_only" if declaration else "unsupported",
                         "implementation_status": "configuration_only" if declaration else "unsupported",
                         "definition": asdict(declaration) if declaration else None, "parameters": params,
                         "missing_parameters": [], "required_inputs": list(declaration.required_inputs) if declaration else []})
            if params:
                issues.append(f"Custom or unsupported metric parameters are not accepted for {name}.")
            continue
        allowed = set(metric.optional_parameters) | set(metric.required_parameters)
        if any(key not in allowed or _parameter_error(key, value) for key, value in params.items()) or (
                "threshold_source" in params and "threshold" not in params) or (
                params.get("threshold_source") == "probability" and not 0 <= params.get("threshold", -1) <= 1):
            issues.append(f"Invalid parameters for {name}.")
        missing = sorted(set(metric.required_parameters) - params.keys())
        compatible = _compatible(metric, model)
        rows.append({"metric_id": name, "status": "incompatible" if not compatible else "missing_configuration" if missing else
                     "compatible" if metric.implementation_status == "computable" else metric.implementation_status,
                     "implementation_status": metric.implementation_status, "definition": asdict(metric),
                     "parameters": params, "missing_parameters": missing, "required_inputs": list(metric.required_inputs)})
    return {"status": "clarification_required" if issues or any(row["status"] == "incompatible" for row in rows) else "configuration_accepted",
            "model": spec, "primary_metric": config.primary_metric, "secondary_metrics": list(config.secondary_metrics),
            "business_metrics": list(config.business_metrics), "custom_metrics": [asdict(item) for item in config.custom_metrics],
            "evaluation_objective": config.evaluation_objective, "recommended_metrics": list(recommendations),
            "issues": issues, "metrics": rows}
