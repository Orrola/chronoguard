"""Structured request preflight, metadata verification, and aggregate limits."""

import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from decimal import Decimal
from threading import Lock
from time import monotonic

from app.data.catalog import measurement_matches
from app.data.forecast_schedule import HistoricalBudget, estimate_investigation_size, generate_forecast_schedule, historical_today
from app.data.fred_client import FredError, HistoricalLimitExceeded, InvalidSeriesError
from app.modeling.metric_registry import validate_evaluation_configuration
from app.modeling.model_specification import SAVED_OLS, validate_model_specification


@dataclass
class ValidatedAudit:
    request: object
    mode: str
    metadata: dict = field(default_factory=dict)
    schedule: tuple = ()
    query_plan: dict = field(default_factory=dict)
    status: str = "verified"
    issues: tuple = ()
    http_requests: int = 0
    gate: object = None
    evaluation: dict = field(default_factory=dict)


class HistoricalGate:
    def __init__(self, budget, deadline):
        self.maximum = budget.maximum_http_requests
        self.deadline = deadline
        self.count = 0
        self.lock = Lock()

    def __call__(self, deadline=None):
        with self.lock:
            remaining = min(self.deadline, deadline) - monotonic() if deadline is not None else self.deadline - monotonic()
            if self.count >= self.maximum or remaining <= 0:
                raise HistoricalLimitExceeded("The historical investigation reached its deadline or HTTP budget.")
            self.count += 1
            return remaining


def _failure(result, status, message):
    result.status, result.issues = status, (message,)
    return result


def validate_audit_request(request, client_factory, *, historical_budget=HistoricalBudget(), deadline=None):
    mode = request.mode or ("demo" if request.features and all(spec.demo_version for spec in request.features) else "custom")
    result = ValidatedAudit(request, mode)
    dimensions = request.dimensions
    evaluation_mode = request.selected_evaluation_mode
    if request.remediation and request.remediation.inspect_predefined_remediation and (
            mode != "demo" or "model_impact" not in dimensions or evaluation_mode != "predefined_experiment"):
        return _failure(result, "unsupported_evaluation", "Saved remediation requires demo model impact in predefined experiment mode.")
    if evaluation_mode:
        result.evaluation = {"evaluation_mode": evaluation_mode, "model_specification": request.model_specification,
                             "evaluation_configuration": request.evaluation_configuration}
    if not dimensions or (mode == "custom" and "model_impact" in dimensions and evaluation_mode not in
                          ("evaluation_plan", "provided_predictions")):
        return _failure(result, "unsupported_scope", "Select supported audit dimensions. Quantitative impact is limited to the saved demo.")
    if evaluation_mode and (mode == "demo") != (evaluation_mode == "predefined_experiment"):
        return _failure(result, "unsupported_scope", "Use demo mode for the predefined experiment and custom mode for supplied models.")
    model = request.model_specification
    if evaluation_mode == "predefined_experiment":
        if model is not None and (
                model.custom_model_name is not None or model.model_type not in (None, "OLS", "OLS / Linear Regression", "Linear Regression")
                or model.prediction_task not in ("regression", "time_series_forecasting") or model.resolved_target_type != "continuous"
                or model.prediction_target not in (None, SAVED_OLS.prediction_target)
                or model.target_units not in (None, SAVED_OLS.target_units)
                or model.forecast_horizon not in (None, SAVED_OLS.forecast_horizon)):
            return _failure(result, "unsupported_evaluation", "The predefined experiment uses its saved continuous OLS target and model.")
        model = replace(model, model_type=model.model_type or SAVED_OLS.model_type, target_type="continuous",
                        prediction_target=SAVED_OLS.prediction_target, target_units=SAVED_OLS.target_units,
                        forecast_horizon=SAVED_OLS.forecast_horizon) if model else SAVED_OLS
    elif mode == "demo" and "model_impact" in dimensions and model is not None:
        return _failure(result, "unsupported_evaluation", "Select the predefined experiment explicitly to provide OLS evaluation settings.")
    if model is not None:
        compatibility = (validate_evaluation_configuration(model, request.evaluation_configuration)
                         if evaluation_mode or request.evaluation_configuration is not None else validate_model_specification(model))
        result.evaluation = {"evaluation_mode": evaluation_mode, "model_specification": model,
                             "evaluation_configuration": request.evaluation_configuration, "compatibility": compatibility}
        if compatibility["status"] != "configuration_accepted":
            return _failure(result, "unsupported_evaluation", "Resolve model or metric compatibility before evaluation.")
    elif evaluation_mode or request.evaluation_configuration is not None:
        return _failure(result, "unsupported_evaluation", "Supply a model specification for the requested evaluation.")
    if request.forecast_cutoff and request.forecast_cutoff > historical_today():
        return _failure(result, "validation_error", "Forecast cutoffs must be historical dates.")
    instructions = request.instructions
    if instructions:
        from app.agents.lead_agent import _mentions, _quarter_mentions, _reported_usage, _required

        dates = _mentions(instructions) | _quarter_mentions(instructions)
        authoritative = {request.forecast_cutoff, *(day for spec in request.features for day in
                        (spec.observation_start, spec.observation_end, spec.actual_vintage, spec.comparison_vintage))}
        if request.schedule:
            authoritative |= {request.schedule.start_period, request.schedule.end_period}
        invoked = _required(instructions, ())
        if (evaluation_mode == "evaluation_plan" and dimensions == ("model_impact",)
                and re.search(r"\b(?:plan|design|propose)\b", instructions, re.IGNORECASE)
                and not re.search(r"\b(?:audit|check|verify|investigate|run|perform)\s+"
                                  r"(?:(?:the|an?|separate|historical|feature)\s+)*"
                                  r"(?:availability|publication lag|data revision|revisions?|vintages?)\b",
                                  instructions, re.IGNORECASE)):
            # Risk names may describe the proposed experiment rather than a requested feature audit.
            invoked &= {"model_impact"}
        ids = re.findall(r"\bFRED(?:\s+series)?\s+([A-Z0-9][A-Z0-9_.-]{1,79})\b", instructions)
        expected_ids = {spec.series_id for spec in request.features}
        stated_cutoffs = {day for match in re.finditer(r"\b(?:forecast cutoff(?: of)?|forecast made on)\s+([^.;!?]+)", instructions, re.IGNORECASE)
                          for day in _mentions(match.group(1))}
        stated_vintages = {
            field: {day for match in re.finditer(rf"\b(?:{label}) vintage(?:\s+(?:date|of|as of|was))?\s+([^.;!?]+)",
                                              instructions, re.IGNORECASE) for day in _mentions(match.group(1))}
            for field, label in (("actual_vintage", "actual|reported|used"), ("comparison_vintage", "comparison"))
        }
        stated_values = {Decimal(value) for value in re.findall(
            r"\b(?:reported|actual|used) (?:feature )?value\s+(?:(?:was|of|is)\s+)?([+-]?\d+(?:\.\d+)?)",
            instructions, re.IGNORECASE)}
        if (dates - authoritative or invoked - set(dimensions) or set(ids) - expected_ids
                or stated_cutoffs and request.forecast_cutoff is not None and stated_cutoffs != {request.forecast_cutoff}
                or any(days - {getattr(spec, field) for spec in request.features} for field, days in stated_vintages.items())
                or stated_values - {value for spec in request.features for _, value in spec.actual_values}
                or _reported_usage(instructions) and any(spec.usage_declaration != "reported" for spec in request.features)
                or re.search(r"\b(?:proposed use|hypothetical|did not use)\b", instructions, re.IGNORECASE)
                and any(spec.usage_declaration == "reported" for spec in request.features)):
            return _failure(result, "validation_error", "Optional instructions conflict with authoritative audit fields. Update the structured request.")
    if mode == "demo":
        if request.schedule or any(not spec.demo_version for spec in request.features):
            return _failure(result, "unsupported_scope", "The saved demo requires its saved feature definitions and cutoff.")
        return result
    if not request.features:
        return result
    if any(not spec.series_id or spec.demo_version for spec in request.features):
        return _failure(result, "unsupported_indicator", "Select a resolved public FRED indicator for every feature.")
    if request.schedule:
        try:
            result.schedule = generate_forecast_schedule(request.schedule, request.features)
        except (ValueError, OverflowError) as error:
            return _failure(result, "validation_error", str(error))
        result.query_plan = estimate_investigation_size(result.schedule, dimensions, full=request.depth == "full_feature_audit",
            reported_features=(index for index, feature in enumerate(request.features)
                               if feature.actual_vintage or feature.comparison_vintage),
            revision_history_pairs=sum(
                spec.usage_declaration == "reported" and spec.actual_vintage is not None and spec.actual_vintage > row.forecast_cutoff
                for row in result.schedule for spec in (request.features[row.feature_index],)
            ) if "revision" in dimensions else 0, budget=historical_budget)
        if not result.query_plan["accepted"]:
            return _failure(result, "query_budget_exceeded", "Reduce features or shorten the historical period to fit the aggregate query budget.")
        allowed_days = {row.observation_date for row in result.schedule}
        if any(day not in allowed_days for spec in request.features for day, _ in spec.actual_values):
            return _failure(result, "validation_error", "Reported values must refer to dates in the selected schedule.")
        if any(spec.observation_start is not None or spec.observation_end is not None for spec in request.features):
            return _failure(result, "validation_error", "Use schedule period bounds instead of individual observation dates in a schedule audit.")
        result.gate = HistoricalGate(historical_budget, deadline or monotonic() + historical_budget.deadline_seconds)
    try:
        with client_factory() as client:
            if result.gate:
                client.request_gate = result.gate
            try:
                for index, spec in enumerate(request.features):
                    metadata = client.get_series_metadata(spec.series_id)
                    if metadata.series_id != spec.series_id or not measurement_matches(metadata, spec.measurement):
                        return _failure(result, "measurement_mismatch", "The selected indicator does not match the requested native measurement.")
                    if request.schedule and metadata.frequency.lower() != request.schedule.frequency:
                        return _failure(result, "frequency_mismatch", "Historical schedules require compatible native indicator frequencies.")
                    if not request.schedule and (spec.observation_end < metadata.observation_start or
                                                 spec.observation_start > metadata.observation_end):
                        return _failure(result, "outside_observation_coverage", "The requested observations are outside verified series coverage.")
                    result.metadata[index] = metadata
            finally:
                result.http_requests = client.request_count
    except InvalidSeriesError:
        return _failure(result, "unsupported_indicator", "FRED did not resolve a requested series.")
    except HistoricalLimitExceeded:
        return _failure(result, "query_budget_exceeded", "The historical request budget was exhausted during metadata validation.")
    except FredError:
        return _failure(result, "api_failure", "FRED metadata could not be verified due to an API or network failure.")
    return result
