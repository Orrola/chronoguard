"""Bounded HTTP transport contracts. The audit backend owns domain validation."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

DateText = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
SeriesId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]
ModelText = Annotated[str, StringConstraints(max_length=2000)]
Role = Literal["availability", "revision", "model_impact"]
RunStatus = Literal["accepted", "running", "completed", "partial", "clarification_required", "failed"]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReportedValue(Body):
    observation_date: DateText
    value: str | float | int


class FeatureInput(Body):
    name: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    series_id: SeriesId | None = None
    observation_start: DateText | None = None
    observation_end: DateText | None = None
    usage: Literal["proposed", "reported", "unspecified"] = "unspecified"
    actual_values: list[ReportedValue] = Field(default_factory=list, max_length=366)
    actual_vintage: DateText | None = None
    comparison_vintage: DateText | None = None
    demo_version: ModelText | None = None
    measurement: ModelText | None = None


class ScheduleInput(Body):
    start_period: DateText
    end_period: DateText
    frequency: Literal["monthly", "quarterly"]
    offset_days: int = Field(0, ge=0, le=60)


class ModelInput(Body):
    prediction_task: Literal["regression", "classification", "time_series_forecasting", "ranking", "financial_strategy", "other"]
    classification_subtype: Literal["binary", "multiclass", "multilabel"] | None = None
    target_type: ModelText | None = None
    model_type: ModelText | None = None
    custom_model_name: ModelText | None = None
    prediction_target: ModelText | None = None
    forecast_horizon: ModelText | None = None
    target_units: ModelText | None = None
    business_objective: ModelText | None = None
    additional_model_information: ModelText | None = None


class CustomMetric(Body):
    name: ModelText
    definition: ModelText
    optimization_direction: Literal["minimize", "maximize"]
    unit: ModelText | None = None
    required_inputs: list[ModelText] = Field(default_factory=list, max_length=20)
    business_context: ModelText | None = None


class EvaluationSettings(Body):
    primary_metric: ModelText | None = None
    secondary_metrics: list[ModelText] = Field(default_factory=list, max_length=20)
    business_metrics: list[ModelText] = Field(default_factory=list, max_length=20)
    metric_config: dict[str, dict[str, str | int | float | bool]] = Field(default_factory=dict, max_length=23)
    evaluation_objective: ModelText | None = None
    recommend_defaults: bool = True
    custom_metrics: list[CustomMetric] = Field(default_factory=list, max_length=20)


class EvaluationInput(Body):
    model_specification: ModelInput
    evaluation_configuration: EvaluationSettings | None = None


class RemediationInput(Body):
    include_remediation_recommendations: bool = False
    inspect_predefined_remediation: bool = False
    requested_remediation_topics: list[ModelText] = Field(default_factory=list, max_length=12)


class AuditInput(Body):
    mode: Literal["custom", "demo"] = "custom"
    granularity: Literal["single_cutoff", "historical_schedule"] = "single_cutoff"
    dimensions: list[Role] = Field(min_length=1, max_length=3)
    depth: Literal["quick_check", "full_feature_audit"] = "quick_check"
    forecast_cutoff: DateText | None = None
    schedule: ScheduleInput | None = None
    features: list[FeatureInput] = Field(default_factory=list, max_length=5)
    model_specification: ModelInput | None = None
    evaluation_configuration: EvaluationSettings | None = None
    evaluation_mode: Literal["evaluation_plan", "provided_predictions", "predefined_experiment"] | None = None
    prediction_outputs: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=3)
    remediation: RemediationInput | None = None
    instructions: str = Field("", max_length=2400)


class ConversationInput(Body):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
    retry: bool = False
    previous_run_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")] | None = None
    prediction_outputs: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=3)


class RunView(BaseModel):
    run_id: str
    status: RunStatus
    accepted_at: str
    started_at: str | None
    finished_at: str | None
    report_available: bool
    error: str | None
