"""Typed model context and evaluation settings independent of training code."""

from dataclasses import asdict, dataclass, field
from math import isfinite
from types import MappingProxyType


TASK_TARGETS = MappingProxyType({
    "regression": ("continuous",),
    "classification": ("binary", "categorical", "multilabel"),
    "time_series_forecasting": ("continuous", "binary", "categorical", "multilabel"),
    "ranking": ("relevance",),
    "financial_strategy": ("returns",),
    "other": ("other",),
})
CLASSIFICATION = MappingProxyType({"binary": "binary", "multiclass": "categorical", "multilabel": "multilabel"})
MODELS = MappingProxyType({
    "regression": ("OLS / Linear Regression", "Ridge", "Lasso", "Random Forest Regressor", "Gradient Boosting Regressor",
                   "XGBoost Regressor", "LightGBM Regressor", "Neural Network"),
    "classification": ("Logistic Regression", "Random Forest Classifier", "Gradient Boosting Classifier", "XGBoost Classifier",
                       "LightGBM Classifier", "Support Vector Machine", "Neural Network"),
    "time_series_forecasting": ("ARIMA", "SARIMA", "VAR", "Prophet", "LSTM", "Transformer", "Tree-based forecasting models"),
    "ranking": ("Learning to Rank", "LambdaMART", "Neural Ranking Model"),
    "financial_strategy": ("User-defined strategy",),
    "other": ("User-defined model",),
})
EVALUATION_MODES = ("predefined_experiment", "evaluation_plan", "provided_predictions")
MODEL_TEXT_LIMIT = 2000


def _text(value, *, required=False):
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip() or len(value) > MODEL_TEXT_LIMIT:
        raise ValueError("Model and evaluation text must be nonempty and at most 2000 characters.")


def _strings(values):
    if not isinstance(values, (list, tuple)) or len(values) > 20:
        raise ValueError("Use an array of at most 20 names.")
    for value in values:
        _text(value, required=True)
    return tuple(values)


@dataclass(frozen=True, slots=True)
class ModelSpecification:
    prediction_task: str
    model_type: str | None = None
    custom_model_name: str | None = None
    prediction_target: str | None = None
    forecast_horizon: str | None = None
    target_units: str | None = None
    business_objective: str | None = None
    additional_model_information: str | None = None
    target_type: str | None = None
    classification_subtype: str | None = None

    def __post_init__(self):
        for name, value in asdict(self).items():
            _text(value, required=name == "prediction_task")

    @property
    def resolved_target_type(self):
        return self.target_type or CLASSIFICATION.get(self.classification_subtype) or (
            TASK_TARGETS[self.prediction_task][0] if self.prediction_task in TASK_TARGETS and
            len(TASK_TARGETS[self.prediction_task]) == 1 else None)

    @property
    def model_identity(self):
        return self.custom_model_name or self.model_type


SAVED_OLS = ModelSpecification("time_series_forecasting", model_type="OLS / Linear Regression", target_type="continuous",
                               prediction_target="Mean monthly U.S. 10-year Treasury yield over the next complete calendar quarter",
                               forecast_horizon="next complete calendar quarter", target_units="percent yield")


@dataclass(frozen=True, slots=True)
class CustomMetric:
    name: str
    definition: str
    optimization_direction: str
    unit: str | None = None
    required_inputs: tuple[str, ...] = ()
    business_context: str | None = None

    def __post_init__(self):
        for value in (self.name, self.definition):
            _text(value, required=True)
        for value in (self.unit, self.business_context):
            _text(value)
        if self.optimization_direction not in ("minimize", "maximize"):
            raise ValueError("Choose minimize or maximize for a custom metric.")
        object.__setattr__(self, "required_inputs", _strings(self.required_inputs))


def _scalar(value):
    return type(value) in (bool, int, str) or type(value) is float and isfinite(value)


@dataclass(frozen=True, slots=True)
class EvaluationConfiguration:
    primary_metric: str | None = None
    secondary_metrics: tuple[str, ...] = ()
    custom_metrics: tuple[CustomMetric, ...] = ()
    business_metrics: tuple[str, ...] = ()
    metric_config: dict = field(default_factory=dict)
    evaluation_objective: str | None = None
    recommend_defaults: bool = True

    def __post_init__(self):
        _text(self.primary_metric)
        _text(self.evaluation_objective)
        if type(self.recommend_defaults) is not bool:
            raise ValueError("recommend_defaults must be a boolean.")
        object.__setattr__(self, "secondary_metrics", _strings(self.secondary_metrics))
        object.__setattr__(self, "business_metrics", _strings(self.business_metrics))
        if not isinstance(self.custom_metrics, (list, tuple)) or len(self.custom_metrics) > 20 or any(
                not isinstance(item, CustomMetric) for item in self.custom_metrics):
            raise ValueError("Use an array of at most 20 custom metric declarations.")
        object.__setattr__(self, "custom_metrics", tuple(self.custom_metrics))
        if len({item.name for item in self.custom_metrics}) != len(self.custom_metrics):
            raise ValueError("Custom metric names must be distinct.")
        raw = self.metric_config
        if not isinstance(raw, dict) or len(raw) > 24:
            raise ValueError("Metric configuration must be a bounded object keyed by metric ID.")
        copied = {}
        for key, params in raw.items():
            _text(key, required=True)
            if not isinstance(params, dict) or len(params) > 12:
                raise ValueError("Each metric configuration must be a bounded parameter object.")
            for name, value in params.items():
                _text(name, required=True)
                if not _scalar(value):
                    raise ValueError("Metric parameters must be finite scalars.")
                if isinstance(value, str):
                    _text(value, required=True)
            copied[key] = dict(params)
        object.__setattr__(self, "metric_config", copied)

    @classmethod
    def from_json(cls, payload):
        if not isinstance(payload, dict):
            raise ValueError("Evaluation configuration must be an object.")
        if not isinstance(payload.get("custom_metrics", ()), (list, tuple)) or len(payload.get("custom_metrics", ())) > 20:
            raise ValueError("Use an array of at most 20 custom metric declarations.")
        try:
            return cls(**{**payload, "custom_metrics": tuple(CustomMetric(**item) for item in payload.get("custom_metrics", ()))})
        except TypeError:
            raise ValueError("Invalid evaluation configuration fields.") from None


def list_prediction_tasks():
    return [{"prediction_task": task, "target_types": list(targets),
             "classification_subtypes": list(CLASSIFICATION) if task in ("classification", "time_series_forecasting") else [],
             "computable_target_types": [target for target in targets if target in ("continuous", "binary")]}
            for task, targets in TASK_TARGETS.items()]


def list_model_catalog(prediction_task=None):
    if prediction_task is not None and prediction_task not in MODELS:
        raise ValueError("Unknown prediction task.")
    return [{"prediction_task": task, "model_type": model, "model_name_accepted": True,
             "evaluation_configuration_supported": True, "prediction_metrics_computable": task in
             ("regression", "classification", "time_series_forecasting"), "model_training_supported": False,
             "limitations": "Metric computation depends on task, target type, and supplied inputs."}
            for task, models in MODELS.items() if prediction_task in (None, task) for model in models]


def validate_model_specification(model):
    if isinstance(model, dict):
        try:
            model = ModelSpecification(**model)
        except TypeError:
            raise ValueError("Invalid model specification fields.") from None
    if not isinstance(model, ModelSpecification):
        raise ValueError("Supply a model specification.")
    targets = TASK_TARGETS.get(model.prediction_task, ())
    target = model.resolved_target_type
    subtype = CLASSIFICATION.get(model.classification_subtype)
    issues = []
    if not targets:
        issues.append("Unsupported prediction task.")
    elif model.classification_subtype is not None and (subtype is None or subtype != target):
        issues.append("Classification subtype and target type must agree.")
    elif (target is not None and target not in targets) or (subtype and model.prediction_task not in
                                                            ("classification", "time_series_forecasting")):
        issues.append("Prediction task and target type are incompatible.")
    elif target is None or model.prediction_task == "classification" and not subtype:
        issues.append("Specify the target type for forecasting or an explicit classification subtype.")
    return {"status": "clarification_required" if issues else "configuration_accepted",
            "issues": issues, "prediction_task": model.prediction_task, "target_type": target,
            "model_identity": model.model_identity, "model_name_accepted": model.model_identity is not None,
            "evaluation_configuration_supported": not issues, "prediction_metrics_computable": not issues and target in
            ("continuous", "binary"), "model_training_supported": False,
            "implementation_status": "unsupported" if issues else "computable" if target in
            ("continuous", "binary") else "configuration_only"}
