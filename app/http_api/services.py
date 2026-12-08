"""Reuse domain adapters for HTTP preflight, reports, and frozen artifacts."""

from datetime import date
import os
import re
from threading import Lock

from dotenv import dotenv_values

from app import backend
from app.agents.lead_agent import run_audit
from app.agents.vertex import VertexBackend
from app.audit.model_impact_tools import ModelImpactTools
from app.audit.schemas import json_data
from app.data.fred_client import DEFAULT_ENV
from app.data.forecast_schedule import estimate_investigation_size, generate_forecast_schedule, historical_today


class InvalidAudit(ValueError):
    def __init__(self, field, message):
        self.field, self.message = field, message


def validate_request(payload):
    try:
        audit = backend.request_from_json(payload)
    except (ValueError, TypeError, OverflowError) as error:
        # The domain constructors use fixed, public validation messages.
        message = str(error)
        field = ("features" if re.search(r"series|feature|observation|vintage|actual value|usage", message, re.I) else
                 "prediction_outputs" if re.search(r"prediction|row|array|identity|probabilit", message, re.I) else
                 "evaluation_configuration" if re.search(r"metric|parameter|model", message, re.I) else "body")
        if "Invalid isoformat string" in message:
            message = "Enter valid YYYY-MM-DD dates."
        raise InvalidAudit(field, message) from None
    model, mode = audit.model_specification, audit.selected_evaluation_mode
    if mode and mode != "predefined_experiment" and not model:
        raise InvalidAudit("model_specification", "Supply a model specification for the requested evaluation.")
    if audit.mode == "custom" and "model_impact" in audit.dimensions and mode not in ("evaluation_plan", "provided_predictions"):
        raise InvalidAudit("evaluation_mode", "Choose evaluation planning or supplied predictions for a custom model investigation.")
    if mode == "provided_predictions" and not audit.prediction_outputs:
        raise InvalidAudit("prediction_outputs", "Supply at least one prediction output for computation.")
    if model:
        result = backend.validate_evaluation_configuration(model, audit.evaluation_configuration)
        if result["model"]["issues"]:
            raise InvalidAudit("model_specification", result["model"]["issues"][0])
        incompatible = any(row["status"] == "incompatible" for row in result["metrics"])
        if result["issues"] or incompatible:
            raise InvalidAudit("evaluation_configuration", "One or more metrics or parameters are incompatible with the selected model.")
    if audit.forecast_cutoff and audit.forecast_cutoff > historical_today():
        raise InvalidAudit("forecast_cutoff", "Forecast cutoffs must be historical dates.")
    if audit.schedule:
        try:
            rows = generate_forecast_schedule(audit.schedule, audit.features)
        except (ValueError, OverflowError) as error:
            raise InvalidAudit("schedule", str(error)) from None
        if any(item.observation_start or item.observation_end for item in audit.features):
            raise InvalidAudit("features", "Use schedule period bounds for a historical schedule.")
        reported = [index for index, item in enumerate(audit.features) if item.actual_vintage or item.comparison_vintage]
        vintage_pairs = sum(bool(item.actual_vintage and item.usage_declaration == "reported"
                                  and item.actual_vintage > row.forecast_cutoff)
                            for row in rows for item in (audit.features[row.feature_index],)) if "revision" in audit.dimensions else 0
        plan = estimate_investigation_size(rows, audit.dimensions, full=audit.depth == "full_feature_audit",
                                           reported_features=reported, revision_history_pairs=vintage_pairs)
        if not plan["accepted"]:
            raise InvalidAudit("schedule", "The schedule exceeds the aggregate FRED query budget.")
    return audit


def public_report(report):
    key = os.environ.get("FRED_API_KEY") or dotenv_values(DEFAULT_ENV, interpolate=False).get("FRED_API_KEY")
    def redact(value):
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {name: redact(item) for name, item in value.items() if name.lower() not in {
                "api_key", "authorization", "access_token", "refresh_token", "private_key", "prediction_outputs",
                "y_true", "y_pred", "y_probability", "y_score", "raw_response", "arguments", "prompt", "instructions",
            }}
        if isinstance(value, str):
            if key:
                value = value.replace(key, "[credential omitted]")
            return re.sub(r"https?://[^\s<>\"]*[?&](?:api_key|access_token|key)=[^\s<>\"]+", "[authenticated URL omitted]", value, flags=re.I)
        return value
    return redact(report)


def execute_audit(audit, progress, *, model_factory=VertexBackend, client_factory=None):
    result = run_audit(audit, model_factory(), on_progress=progress, client_factory=client_factory)
    report = json_data(result.report)
    report["execution"]["model_calls_recorded"] = result.llm_calls + sum(
        item.result.llm_calls for item in result.context.specialists)
    return public_report(report)


class SavedExperiments:
    def __init__(self):
        self.lock = Lock()
        self.cached = None

    def read(self):
        with self.lock:
            if self.cached is not None:
                return self.cached
            saved = backend.inspect_saved_remediation_experiment()
            if saved["status"] != "experiment_evaluated" or not saved["out_of_time"].get("metrics"):
                return None
            demo = ModelImpactTools()
            historical, out_of_time = saved["historical"], saved["out_of_time"]
            self.cached = json_data({
                "overview": {"status": "verified", "baseline": demo.compare_model_performance(),
                             "historical": historical, "out_of_time": out_of_time,
                             "limitations": saved["limitations"], "specification": demo.inspect_experiment_specification()},
                "historical": historical, "out-of-time": out_of_time,
                "remediation": saved,
                "provenance": {"protocol_sha256": saved["protocol_sha256"], "protocol": saved["protocol"],
                               "source_artifacts": [*saved["source_artifacts"], "data/demo/backtest_manifest.json",
                                                    "data/demo/backtest_metrics.csv", "data/demo/backtest_predictions.csv"],
                               "generated_at": saved["generated_at"], "limitations": saved["limitations"]},
            })
            return self.cached


def parse_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Invalid date format.")
    return parsed
