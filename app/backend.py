"""Reusable structured backend entry points for a future delivery layer."""

from datetime import date
from decimal import Decimal, InvalidOperation

from app.agents.lead_agent import run_audit
from app.audit.remediation import get_remediation_recommendations, inspect_remediation_capabilities
from app.audit.remediation_experiment import compare_remediation_results, inspect_out_of_time_validation, inspect_saved_remediation_experiment
from app.audit.remediation_schema import RemediationRequest
from app.audit.schemas import AuditRequest, FeatureAuditSpec, json_data
from app.audit.validation import validate_audit_request
from app.data.catalog import get_indicator_coverage, list_indicator_catalog, list_observation_periods, resolve_indicator, search_indicators
from app.data.forecast_schedule import ForecastScheduleSpec, HistoricalBudget, estimate_investigation_size, generate_forecast_schedule
from app.modeling.metric_engine import DEFAULT_MAX_ROWS, evaluate_predictions, inspect_evaluation_readiness
from app.modeling.metric_registry import get_applicable_metrics, list_metric_catalog, validate_evaluation_configuration
from app.modeling.model_specification import EvaluationConfiguration, ModelSpecification, list_model_catalog, list_prediction_tasks, validate_model_specification
from app.modeling.prediction_comparison import compare_prediction_outputs


def _day(value):
    if value is None:
        return None
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Use YYYY-MM-DD dates.")
    return parsed


def request_from_json(payload, *, maximum_prediction_rows=DEFAULT_MAX_ROWS):
    """Construct typed, validated request fields from a JSON object."""
    top = {"mode", "granularity", "depth", "dimensions", "forecast_cutoff", "schedule", "features", "instructions",
           "model_specification", "evaluation_configuration", "evaluation_mode", "prediction_outputs", "remediation"}
    fields = {"name", "series_id", "observation_start", "observation_end", "usage", "measurement", "actual_vintage",
              "actual_values", "demo_version", "comparison_vintage"}
    try:
        if not isinstance(payload, dict) or set(payload) - top:
            raise ValueError("Unexpected audit request fields.")
        features = []
        for item in payload.get("features", ()):
            if not isinstance(item, dict) or set(item) - fields or not isinstance(item.get("name"), str) or not item["name"].strip():
                raise ValueError("Unexpected feature fields or missing feature name.")
            values = tuple((_day(row["observation_date"]), Decimal(str(row["value"]))) for row in item.get("actual_values", ()))
            dates = {key: _day(item.get(key)) for key in ("observation_start", "observation_end", "actual_vintage", "comparison_vintage")}
            features.append(FeatureAuditSpec(item["name"], series_id=item.get("series_id"), actual_values=values,
                                             usage=item.get("usage", "unspecified"), demo_version=item.get("demo_version"),
                                             measurement=item.get("measurement"), **dates))
        incoming = payload.get("schedule")
        if incoming is not None and set(incoming) - {"start_period", "end_period", "frequency", "offset_days"}:
            raise ValueError("Unexpected historical schedule fields.")
        schedule = ForecastScheduleSpec(_day(incoming["start_period"]), _day(incoming["end_period"]), incoming["frequency"],
                                        incoming.get("offset_days", 0)) if incoming is not None else None
        dimensions = payload.get("dimensions", ())
        if not isinstance(dimensions, (list, tuple)) or not all(isinstance(item, str) for item in dimensions):
            raise ValueError("Audit dimensions must be an array of names.")
        model = payload.get("model_specification")
        configuration = payload.get("evaluation_configuration")
        remediation = payload.get("remediation")
        return AuditRequest(_day(payload.get("forecast_cutoff")), tuple(features), payload.get("mode", "custom"),
                            payload.get("granularity", "single_cutoff"), tuple(dimensions), payload.get("depth", "quick_check"),
                            schedule, payload.get("instructions", ""),
                            ModelSpecification(**model) if model is not None else None,
                            EvaluationConfiguration.from_json(configuration) if configuration is not None else None,
                            payload.get("evaluation_mode"), payload.get("prediction_outputs", ()), maximum_prediction_rows,
                            RemediationRequest(**remediation) if remediation is not None else None)
    except (TypeError, KeyError, InvalidOperation):
        raise ValueError("Invalid structured audit input.") from None


def run_structured_audit(payload, backend, *, maximum_prediction_rows=DEFAULT_MAX_ROWS, **options):
    """Return a JSON-compatible audit report from authoritative user inputs."""
    return json_data(run_audit(request_from_json(payload, maximum_prediction_rows=maximum_prediction_rows), backend, **options).report)
