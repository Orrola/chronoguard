"""Evidence-grounded model evaluation and saved experiment investigation."""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from time import monotonic

from app.agents.runtime import ToolReply, _declaration, bounded_loop
from app.audit.evidence import EvidenceStore
from app.audit.model_impact_tools import ModelImpactTools
from app.audit.remediation import get_remediation_recommendations
from app.audit.remediation_experiment import inspect_saved_remediation_experiment
from app.audit.remediation_schema import RemediationRequest
from app.audit.risk_registry import IMPACT_RISKS, RISKS
from app.audit.schemas import EvidenceRecord, ToolTrace, json_data
from app.audit.tools import DEMO_ROOT
from app.modeling.metric_engine import DEFAULT_MAX_ROWS, evaluate_output, inspect_evaluation_readiness
from app.modeling.metric_registry import METRICS
from app.modeling.model_specification import EVALUATION_MODES, SAVED_OLS, EvaluationConfiguration, ModelSpecification
from app.modeling.prediction_comparison import compare_prediction_outputs


ARTIFACTS = {
    "inspect_experiment_specification": ("backtest_manifest.json", "build_manifest.json"),
    "compare_model_performance": ("backtest_predictions.csv", "backtest_metrics.csv", "backtest_comparisons.csv",
                                  "backtest_training_provenance.csv", "feature_provenance.csv", "build_manifest.json"),
    "inspect_prediction_differences": ("backtest_predictions.csv",),
    "inspect_training_provenance": ("backtest_training_provenance.csv", "backtest_manifest.json"),
    "inspect_coefficient_stability": ("backtest_coefficients.csv", "backtest_predictions.csv"),
    "inspect_feature_revision_impact": ("feature_provenance.csv", "build_manifest.json", "point_in_time_aligned.csv"),
}
TOPICS = {
    "overall": ("inspect_experiment_specification", "compare_model_performance"),
    "publication_lag": ("compare_model_performance",),
    "revision": ("compare_model_performance", "inspect_feature_revision_impact"),
    "predictions": ("inspect_prediction_differences",),
    "reliability": ("inspect_training_provenance",),
    "coefficients": ("inspect_coefficient_stability",),
    "remediation": ("inspect_remediation_experiment",),
}
LIMITATIONS = ("Saved predefined OLS experiment only. No model was fitted by this agent.",
               "Paired performance differences do not identify independent causal effects.",
               "Revision exposure does not quantify the effect of a feature on forecast performance.")
INSTRUCTIONS = """You are the ChronoGuard Model Impact Analyst. Select deterministic tools for the requested topic.
Use the required tools shown in the context. After the required evidence is collected, submit without requesting unrelated tools.
The findings describe only
the saved ChronoGuard experiment. For publication lag compare Naive against Lag-adjusted. For revisions compare
Lag-adjusted against Point-in-time and distinguish feature differences from prediction errors. Use the tool results
for all numbers. Never infer causality or transfer the estimates to a custom model. Finish with submit_impact and
cite only evidence IDs returned by tools. Always call the final function by itself."""
GENERAL_TOOLS = {
    "inspect_evaluation_readiness": "Inspect model specification, configured metrics, input requirements, and readiness.",
    "compute_model_metrics": "Validate and evaluate the supplied prediction output using the configured metrics.",
    "compare_metric_results": "Validate alignment and compute paired comparisons for the supplied temporal variants.",
}
GENERAL_LIMITS = ("Caller-supplied results are descriptive unless temporal controls can be independently verified.",
                  "No training or model-specific diagnostics are performed for supplied models.")


@dataclass(frozen=True, slots=True)
class ImpactRequest:
    topic: str = "overall"
    scope: str = "predefined_demo"
    cutoffs: tuple[date, ...] = ()
    include_feature_revision: bool = False
    evaluation_mode: str = "predefined_experiment"
    model_specification: ModelSpecification | None = None
    evaluation_configuration: EvaluationConfiguration | None = None
    prediction_outputs: tuple = ()
    maximum_prediction_rows: int = DEFAULT_MAX_ROWS
    remediation: RemediationRequest | None = None
    risk_context: dict | None = None

    def __post_init__(self):
        if self.topic not in TOPICS or self.evaluation_mode not in EVALUATION_MODES or self.scope not in (
                ("predefined_demo", "separate_demo_reference") if self.evaluation_mode == "predefined_experiment" else
                ("custom_evaluation",)):
            raise ValueError("Model impact requires a supported topic and the predefined experiment scope.")
        if self.scope == "custom_evaluation" and (self.topic != "overall" or not isinstance(self.model_specification, ModelSpecification)):
            raise ValueError("Custom evaluation requires a validated model scope.")
        if self.topic == "remediation" and (not self.remediation or not self.remediation.inspect_predefined_remediation):
            raise ValueError("The saved remediation topic requires an authorized experiment request.")
        if len(set(self.cutoffs)) != len(self.cutoffs) or len(self.cutoffs) > 3 or any(type(day) is not date for day in self.cutoffs):
            raise ValueError("Supply up to three distinct historical evaluation dates.")


@dataclass(frozen=True, slots=True)
class ImpactFinding:
    category: str
    scope: str
    evidence_ids: tuple[str, ...]
    results: dict
    limitations: tuple[str, ...] = LIMITATIONS


@dataclass(frozen=True, slots=True)
class ModelImpactResult:
    agent_name: str
    model: str
    status: str
    llm_calls: int
    tool_calls: tuple[ToolTrace, ...]
    token_usage: dict[str, int] | None
    findings: tuple[ImpactFinding, ...]
    evidence: tuple[EvidenceRecord, ...]
    errors: tuple[str, ...]


def _custom_evaluation(request, name):
    model = request.model_specification
    config = request.evaluation_configuration or EvaluationConfiguration()
    outputs, limit = request.prediction_outputs, request.maximum_prediction_rows
    active = outputs[0] if outputs else None
    report = {"evaluation_mode": request.evaluation_mode, "model_specification": asdict(model),
              "evaluation_configuration": asdict(config), "controlled_experiment_verified": False,
              "applicable_risk_ids": [], "limitations": GENERAL_LIMITS,
              "model_specific_diagnostics": {"status": "unsupported", "reason": "Verified model artifacts are required."}}
    try:
        if name == "compare_metric_results":
            comparison = compare_prediction_outputs(outputs, model, config, max_rows=limit)
            return {**report, **comparison, "readiness": comparison["comparison_status"], "status": comparison["comparison_status"],
                    "limitations": (*GENERAL_LIMITS, *comparison["limitations"])}
        if name == "compute_model_metrics":
            results = evaluate_output(model, config, active, max_rows=limit)
            return {**report, **results, "readiness_details": results["readiness"], "readiness": results["status"],
                    "experiment_provenance": {"source": active.source or "caller_supplied",
                                              "provenance_status": "caller_declared" if active.provenance else "not_supplied",
                                              "details": active.provenance}}
        readiness = inspect_evaluation_readiness(model, config, active, max_rows=limit)
    except ValueError as error:
        return {**report, "readiness": "clarification_required", "status": "insufficient_evaluation_evidence",
                "issues": [str(error)], "metrics": [],
                "comparisons": [], "experiment_provenance": {"provenance_status": "unverified"}}
    return {**report, "readiness": readiness["readiness"], "readiness_details": readiness,
            "status": "evaluation_planned" if request.evaluation_mode == "evaluation_plan" else "insufficient_evaluation_evidence",
            "metric_requirements": readiness["metrics"], "metrics": [], "comparisons": [],
            "experiment_design_requirements": ("Use common evaluation identities, forecast cutoffs, outcomes and metric parameters.",
                                               "Retain training identities, historical labels, feature vintages and prediction sources.",
                                               "Hold other training and evaluation conditions fixed across temporal variants.")}


def run_model_impact_analysis(backend, request: ImpactRequest, *, max_rounds=6, max_tools=5,
                              correction_budget=2, deadline=None, demo_root=DEMO_ROOT, on_event=None) -> ModelImpactResult:
    tools, store = ModelImpactTools(demo_root), EvidenceStore()
    records = {}
    descriptions = {
        "inspect_experiment_specification": "Inspect OLS design, sample, and forecast specifications.",
        "compare_model_performance": "Recompute paired performance metrics from saved predictions.",
        "inspect_prediction_differences": "Inspect the requested held-out cutoffs, or endpoints when none were specified.",
        "inspect_training_provenance": "Verify historical training labels and fold sizes.",
        "inspect_coefficient_stability": "Inspect model rank, coefficients, and condition numbers.",
        "inspect_feature_revision_impact": "Inspect same-date B/C feature revision exposure across the saved sample.",
        "inspect_remediation_experiment": "Verify saved PIT remediation comparisons, selected configurations, validation lineage, and out-of-time results.",
        "inspect_remediation_options": "Assemble grounded corrections, task-specific remediation candidates and chronological validation requirements.",
    }
    optional = {"overall": "inspect_prediction_differences", "publication_lag": "inspect_experiment_specification",
                "revision": "inspect_prediction_differences", "predictions": "compare_model_performance",
                "reliability": "inspect_experiment_specification", "coefficients": "inspect_experiment_specification"}
    custom = request.evaluation_mode != "predefined_experiment"
    recommend = bool(request.remediation and request.remediation.include_remediation_recommendations)
    investigate = bool(request.remediation and request.remediation.inspect_predefined_remediation)
    if custom:
        count = len(request.prediction_outputs)
        planning = "inspect_remediation_options" if recommend else "inspect_evaluation_readiness"
        required = ("compare_metric_results" if count > 1 else "compute_model_metrics" if count else planning,)
        if count and recommend:
            required += ("inspect_remediation_options",)
        available = tuple(dict.fromkeys((*required, "inspect_evaluation_readiness")))
        descriptions.update(GENERAL_TOOLS)
    else:
        required = TOPICS[request.topic]
        if request.topic == "overall" and request.include_feature_revision:
            required = (*required, "inspect_feature_revision_impact")
        if investigate and "inspect_remediation_experiment" not in required:
            required += ("inspect_remediation_experiment",)
        available = (*required, optional[request.topic]) if request.topic in optional else required
    declarations = tuple(_declaration(tool, descriptions[tool], {}) for tool in available) + (
        _declaration("submit_impact", "Cite the evidence for the requested model-impact investigation.",
                     {"evidence_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6}}),)

    def execute(name, args):
        if args:
            raise ValueError("Use the model-impact scope and cutoffs already provided in the request.")
        if name == "inspect_remediation_experiment":
            data = inspect_saved_remediation_experiment(directory=demo_root.parent / "remediation",
                                                        topics=request.remediation.requested_remediation_topics)
            record = store.add(feature_index=-1, series_id="GS10", observation_dates=(), forecast_cutoff=None,
                               observed_values=(), units="percentage points", realtime_intervals=(),
                               source="data/remediation/remediation_manifest.json", retrieved_at=datetime.now(timezone.utc),
                               query_mode="saved_experiment", limitations=tuple(data["limitations"]), details={"remediation": data})
            records[record.evidence_id] = name, record
            summary = {"status": data["status"], "historical_sample": data["historical"]["sample_size"],
                       "out_of_time_sample": data["out_of_time"]["sample_size"]}
            for period in ("historical", "out_of_time"):
                summary[f"{period}_rmse"] = {name: data[period]["metrics"][name]["rmse"] for name in
                                             ("C_point_in_time_ols", "D_selected") if name in data[period].get("metrics", {})}
            return ToolReply({"evidence_id": record.evidence_id, "tool": name, "summary": summary}, {}, (record.evidence_id,))
        if custom:
            if name in {operation for operation, _ in records.values()}:
                raise ValueError("Reuse the evidence already returned for this operation.")
            data = _custom_evaluation(request, name)
            if name == "inspect_remediation_options":
                data["remediation"] = get_remediation_recommendations(request.risk_context, request.model_specification,
                                                                      request.evaluation_configuration)
            record = store.add(feature_index=-1, series_id=None, observation_dates=(), forecast_cutoff=None,
                               observed_values=(), units=None, realtime_intervals=(), source="structured_evaluation_input",
                               retrieved_at=datetime.now(timezone.utc), query_mode="model_evaluation",
                               limitations=GENERAL_LIMITS, details=data)
            records[record.evidence_id] = name, record
            summary = {"readiness": data["readiness"], "sample_size": data.get("sample_size"),
                       "results": [{"metric_id": row["metric_id"] if row["metric_id"] in METRICS else "custom_or_unsupported",
                                    "status": row["status"], "value": row.get("value")}
                                   for row in data.get("metrics", data.get("metric_requirements", ()))],
                       "comparison_count": len(data.get("comparisons", ()))}
            if name == "inspect_remediation_options":
                summary["remediation_actions"] = sorted({(item["recommendation_category"], item["validation_status"])
                                                        for item in data["remediation"]["recommendations"]})
            return ToolReply({"evidence_id": record.evidence_id, "tool": name, "summary": summary}, {}, (record.evidence_id,))
        try:
            if name == "compare_model_performance":
                data = tools.compare_model_performance(request.topic if request.topic in ("publication_lag", "revision") else "all",
                                                       request.evaluation_configuration, request.model_specification or SAVED_OLS)
            elif name == "inspect_prediction_differences":
                data = tools.inspect_prediction_differences(request.cutoffs)
            else:
                data = getattr(tools, name)()
            timestamp = tools.timestamp
        except (OSError, KeyError, ValueError, ArithmeticError, TypeError, IndexError):
            raise ValueError("The saved experiment artifacts failed consistency validation or could not be read.") from None
        units = data.get("error_units") or data.get("prediction_units")
        # Keep the originating artifact list and individual source timestamps in the evidence.
        source = tuple(f"data/demo/{filename}" for filename in ARTIFACTS[name])
        evidence_data = {**data, "source_artifacts": source, "experiment_timestamp": timestamp,
                         "scope": request.scope, "experiment_id": "chronoguard_saved_quarterly_ols",
                         "investigation_topic": request.topic, "applicable_risk_ids": IMPACT_RISKS[request.topic],
                         "risk_to_model_pairs": {key: RISKS[key].comparison for key in IMPACT_RISKS[request.topic]},
                         "dataset_variants": ("naive", "lag_adjusted", "point_in_time"),
                         "forecast_target": "Mean monthly U.S. 10-year Treasury yield over the next complete calendar quarter",
                         "model_specification": tools.manifest["model"]["method"],
                         "evaluation_period": {key: tools.manifest["training_strategy"][key] for key in ("first_evaluation", "last_evaluation")},
                         "training_strategy": tools.manifest["training_strategy"],
                         "sample_sizes": {"common_out_of_sample_cutoffs": len(tools.predictions["naive"]),
                                          "saved_predictions": sum(map(len, tools.predictions.values())),
                                          "aligned_forecast_rows": tools._json("build_manifest.json")["row_counts"]["naive_aligned"]}}
        record = store.add(feature_index=-1, series_id=data.get("label_series"), observation_dates=request.cutoffs,
                           forecast_cutoff=None, observed_values=(), units=units, realtime_intervals=(), source=source[0],
                           retrieved_at=timestamp, query_mode="saved_experiment", limitations=LIMITATIONS, details=evidence_data)
        records[record.evidence_id] = name, record
        if name == "compare_model_performance":
            summary = {key: data[key] for key in ("metrics", "evaluation_cutoffs", "error_units", "comparison_direction")}
        elif name == "inspect_experiment_specification":
            summary = {key: data[key] for key in ("model", "evaluation_cutoffs", "limitations")}
        elif name == "inspect_coefficient_stability":
            summary = {"models": [{key: row[key] for key in ("dataset", "fits", "full_rank", "condition_max")}
                                  for row in data["models"]]}
        else:
            summary = data
        return ToolReply({"evidence_id": record.evidence_id, "tool": name, "summary": summary}, {}, (record.evidence_id,))

    def submit(args):
        if not isinstance(args, dict) or set(args) != {"evidence_ids"}:
            raise ValueError("Submit only saved experiment evidence IDs.")
        ids = args["evidence_ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 6 or any(not isinstance(key, str) or key not in records for key in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("An impact evidence ID is missing, fabricated, or repeated.")
        if not set(required) <= {records[key][0] for key in ids}:
            raise ValueError("Cite evidence from all tools required for this impact topic.")
        return tuple(ImpactFinding(records[key][0], request.scope, (key,), records[key][1].details,
                                   GENERAL_LIMITS if custom else LIMITATIONS) for key in ids), ToolReply(
            {}, {"evidence_ids": ids}, tuple(ids))

    deadline = deadline if deadline is not None else monotonic() + 90
    if hasattr(backend, "with_generation_limits"):
        backend = backend.with_generation_limits(4096, "LOW")
    if custom:
        instructions = ("You are the ChronoGuard Model Impact Analyst. Use the named required deterministic tool. "
                        "The structured task and metrics are already fixed. The tool alone decides readiness and computes metrics. "
                        "Do not infer training, risk attribution, or unsupported diagnostics. Submit returned evidence IDs alone.")
        context = {"evaluation_mode": request.evaluation_mode, "prediction_task": request.model_specification.prediction_task,
                   "output_count": len(request.prediction_outputs), "required_tools": required}
    else:
        instructions = INSTRUCTIONS
        context = {"request": {"topic": request.topic, "scope": request.scope, "cutoffs": request.cutoffs,
                               "include_feature_revision": request.include_feature_revision}, "required_tools": required}
        if investigate:
            instructions += (" For saved remediation use inspect_remediation_experiment. Keep intervention comparisons separate "
                             "from R01/R02 attribution and describe only actual evaluated outcomes.")
    loop = bounded_loop(backend, instructions, json_data(context),
                        declarations, execute, submit, terminal="submit_impact", max_rounds=max_rounds,
                        max_tools=max_tools, corrections=correction_budget, deadline=deadline, on_event=on_event)
    return ModelImpactResult("Model Impact Analyst", backend.model, loop.status, loop.calls, loop.traces, loop.usage,
                             loop.value or (), store.records(), loop.errors)
