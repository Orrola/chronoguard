"""Typed requests, evidence, findings, and execution traces."""

import json
import re
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from app.data.dataset_builder import FEATURES, VERSIONS
from app.data.forecast_schedule import ForecastScheduleSpec
from app.audit.remediation_schema import RemediationRequest
from app.modeling.metric_engine import DEFAULT_MAX_ROWS, MAX_ROWS, prepare_prediction_output
from app.modeling.model_specification import EVALUATION_MODES, EvaluationConfiguration, ModelSpecification


class RiskStatus(StrEnum):
    CONFIRMED_LEAKAGE = "CONFIRMED_LEAKAGE"
    POTENTIAL_RISK = "POTENTIAL_RISK"
    NO_LEAKAGE_DETECTED = "NO_LEAKAGE_DETECTED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


@dataclass(frozen=True, slots=True)
class ReportedProvenance:
    """Caller-supplied FRED provenance, subject to historical verification."""

    series_id: str
    vintage_date: date | None = None
    observations: tuple[tuple[date, Decimal], ...] = ()


@dataclass(frozen=True, slots=True)
class FeatureAuditSpec:
    name: str
    series_id: str | None = None
    observation_start: date | None = None
    observation_end: date | None = None
    actual_values: tuple[tuple[date, Decimal], ...] = ()
    actual_vintage: date | None = None
    demo_version: str | None = None
    actual_provenance: ReportedProvenance | None = None
    usage: str | None = None
    measurement: str | None = None
    comparison_vintage: date | None = None

    @property
    def usage_declaration(self):
        return self.usage or ("reported" if self.actual_vintage or self.actual_values else "proposed")

    def __post_init__(self):
        if self.actual_provenance is not None:
            evidence = self.actual_provenance
            if (not self.series_id or self.series_id != evidence.series_id
                    or (self.actual_vintage and evidence.vintage_date and self.actual_vintage != evidence.vintage_date)
                    or (self.actual_values and evidence.observations and self.actual_values != evidence.observations)):
                raise ValueError("Reported provenance conflicts with the audit specification.")
            object.__setattr__(self, "actual_vintage", self.actual_vintage or evidence.vintage_date)
            object.__setattr__(self, "actual_values", self.actual_values or evidence.observations)
        if self.series_id is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", self.series_id):
            raise ValueError("Invalid FRED series ID.")
        if self.measurement is not None and not isinstance(self.measurement, str):
            raise ValueError("The economic measurement must be a name.")
        if self.demo_version is not None:
            if (self.demo_version not in VERSIONS or self.name not in {feature.name for feature in FEATURES}
                    or any((self.series_id, self.observation_start, self.observation_end, self.actual_values,
                            self.actual_vintage, self.comparison_vintage, self.measurement))):
                raise ValueError("Use a known demo feature and version without custom inputs.")
            return
        start = self.observation_start
        end = self.observation_end or start
        if self.series_id and (start is not None or end is not None):
            if type(start) is not date or type(end) is not date or not 0 <= (end - start).days < 366:
                raise ValueError("A resolved series requires an observation range of at most 366 days.")
            object.__setattr__(self, "observation_end", end)
        elif not self.series_id and any((start, end, self.actual_values, self.actual_vintage)):
            raise ValueError("Resolve the FRED series before supplying observation or usage evidence.")
        if any(value is not None and type(value) is not date for value in (self.actual_vintage, self.comparison_vintage)):
            raise ValueError("The actual vintage must be a date.")
        used_dates = [day for day, _ in self.actual_values]
        if self.usage not in (None, "proposed", "reported", "unspecified") or (
                self.usage in ("proposed", "unspecified") and (self.actual_values or self.actual_vintage)):
            raise ValueError("Actual values and vintages require a reported usage declaration.")
        if (len(set(used_dates)) != len(used_dates) or any(type(day) is not date or start is not None and not start <= day <= end
                                                       or not isinstance(value, Decimal) or not value.is_finite()
                                                       for day, value in self.actual_values)):
            raise ValueError("Actual values must be unique finite decimal values within the requested range.")


@dataclass(frozen=True, slots=True)
class AuditRequest:
    forecast_cutoff: date | None
    features: tuple[FeatureAuditSpec, ...]
    mode: str | None = None
    granularity: str = "single_cutoff"
    dimensions: tuple[str, ...] = ()
    depth: str = "quick_check"
    schedule: ForecastScheduleSpec | None = None
    instructions: str = ""
    model_specification: ModelSpecification | None = None
    evaluation_configuration: EvaluationConfiguration | None = None
    evaluation_mode: str | None = None
    prediction_outputs: tuple = ()
    maximum_prediction_rows: int = DEFAULT_MAX_ROWS
    remediation: RemediationRequest | None = None

    @property
    def selected_evaluation_mode(self):
        if self.evaluation_mode:
            return self.evaluation_mode
        if "model_impact" in self.dimensions:
            if self.mode == "demo" and (self.evaluation_configuration is not None or self.remediation):
                return "predefined_experiment"
            if self.mode == "custom" and self.remediation and self.remediation.include_remediation_recommendations:
                return "evaluation_plan"
        return None

    def __post_init__(self):
        if self.granularity not in ("single_cutoff", "historical_schedule") or self.depth not in ("quick_check", "full_feature_audit"):
            raise ValueError("Unsupported audit granularity or depth.")
        if self.mode not in (None, "custom", "demo") or not isinstance(self.instructions, str):
            raise ValueError("Invalid audit mode or optional instructions.")
        if len(set(self.dimensions)) != len(self.dimensions) or set(self.dimensions) - {"availability", "revision", "model_impact"}:
            raise ValueError("Invalid audit dimensions.")
        if self.model_specification is not None and not isinstance(self.model_specification, ModelSpecification) or (
                self.evaluation_configuration is not None and not isinstance(self.evaluation_configuration, EvaluationConfiguration)):
            raise ValueError("Use typed model and evaluation specifications.")
        if self.evaluation_mode not in (None, *EVALUATION_MODES) or (
                self.evaluation_mode and "model_impact" not in self.dimensions):
            raise ValueError("An evaluation mode requires a model-impact request.")
        if self.remediation is not None and not isinstance(self.remediation, RemediationRequest):
            raise ValueError("Use a typed remediation request.")
        if type(self.maximum_prediction_rows) is not int or not 1 <= self.maximum_prediction_rows <= MAX_ROWS:
            raise ValueError("Invalid maximum evaluation row count.")
        if not isinstance(self.prediction_outputs, (list, tuple)) or len(self.prediction_outputs) > 3 or (
                self.prediction_outputs and self.selected_evaluation_mode != "provided_predictions"):
            raise ValueError("At most three prediction outputs are permitted in provided-predictions mode.")
        object.__setattr__(self, "prediction_outputs", tuple(prepare_prediction_output(item, max_rows=self.maximum_prediction_rows)
                                                           for item in self.prediction_outputs))
        evaluation_only = self.dimensions == ("model_impact",) and (self.mode == "demo" or self.selected_evaluation_mode is not None)
        if self.granularity == "historical_schedule":
            if not isinstance(self.schedule, ForecastScheduleSpec) or self.forecast_cutoff is not None or not 1 <= len(self.features) <= 5:
                raise ValueError("A historical audit requires a schedule and one to five features.")
        elif self.schedule is not None or (type(self.forecast_cutoff) is not date and not evaluation_only) or not (
                1 <= len(self.features) <= 5 or evaluation_only and not self.features):
            raise ValueError("Supply a forecast cutoff and one to five features.")
        elif any(spec.series_id and spec.observation_start is None for spec in self.features):
            raise ValueError("Single-cutoff series require an observation date or bounded range.")


@dataclass(frozen=True, slots=True)
class Finding:
    series_id: str | None
    observation_start: date | None
    observation_end: date | None
    forecast_cutoff: date
    category: str
    risk_status: RiskStatus
    evidence_ids: tuple[str, ...]
    explanation: str
    evidence_limitations: tuple[str, ...]
    recommended_action: str
    verified_observation_dates: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True)
class AvailabilityFinding(Finding):
    """A finding about historical feature availability."""


@dataclass(frozen=True, slots=True)
class RevisionFinding(Finding):
    """A finding about historical feature versions."""


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    evidence_id: str
    feature_index: int
    series_id: str | None
    observation_dates: tuple[date, ...]
    forecast_cutoff: date | None
    observed_values: tuple[Decimal | None, ...]
    units: str | None
    realtime_intervals: tuple[tuple[date, date] | None, ...]
    source: str
    retrieved_at: datetime | None
    query_mode: str
    limitations: tuple[str, ...]
    details: dict


@dataclass(frozen=True, slots=True)
class ToolResult:
    evidence_ids: tuple[str, ...]
    details: dict
    finding: Finding | None = None


@dataclass(frozen=True, slots=True)
class ToolTrace:
    name: str
    arguments: dict
    evidence_ids: tuple[str, ...] = ()
    error: str | None = None
    duration_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class SpecialistAgentResult:
    agent_name: str
    model: str
    status: str
    llm_calls: int
    tool_calls: tuple[ToolTrace, ...]
    token_usage: dict[str, int] | None
    findings: tuple[Finding, ...]
    evidence: tuple[EvidenceRecord, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HistoricalAgentResult(SpecialistAgentResult):
    rows: tuple[dict, ...] = ()
    summaries: dict = field(default_factory=dict)
    unexamined: tuple[str, ...] = ()


def json_data(value):
    def encode(obj):
        if is_dataclass(obj):
            return asdict(obj)
        if isinstance(obj, (date, datetime)):
            return obj.isoformat()
        if isinstance(obj, Decimal):
            return str(obj)
        raise TypeError("Unsupported audit result value.")

    return json.loads(json.dumps(value, default=encode, allow_nan=False))
