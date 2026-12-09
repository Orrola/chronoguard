"""Bounded task requirements independently anchored to explicit user wording."""

from dataclasses import dataclass, field
import re

from app.audit.schemas import json_data
from app.audit.model_intent import catalog_tasks, metric_supports, semantic_task, stated_objective, target_type_for
from app.modeling.metric_registry import METRICS
from app.modeling.model_specification import MODELS, TASK_TARGETS

MODEL_NAMES = {
    **{name.casefold(): name for models in MODELS.values() for name in models},
    "xgboost": "XGBoost", "random forest": "Random Forest", "arimax": "ARIMAX",
    "ridge": "Ridge", "ols": "OLS", "linear regression": "Linear Regression",
    "lightgbm": "LightGBM", "logistic regression": "Logistic Regression",
}
METRIC_NAMES = {**{name: name for name in METRICS}, "root mean squared error": "rmse",
                "mean absolute error": "mae", "mean squared error": "mse", "roc-auc": "roc_auc", "roc auc": "roc_auc", "auc": "roc_auc",
                "log loss": "log_loss", "brier score": "brier_score", "ndcg@k": "ndcg_at_k", "r-squared": "r_squared"}
MODEL_TASK = re.compile(r"\b(?:regression|time.series forecasting|classification|ranking)\b", re.I)
MODEL_OBJECTIVE = re.compile(
    r"\b(?:model (?:impact|reliability|assessment|evaluation|analysis|modification)|"
    r"(?:plan|design|propose|run|perform|prepare|conduct|build)\s+(?:[^.!?;]{0,100}?\s)?(?:evaluation|backtest)|"
    r"(?:assess|evaluate|analy[sz]e|compare|validate|modify|improve)\s+(?:[^.!?;]{0,75}?\s)?"
    r"(?:model|xgboost|random forest|ridge|ols|arimax|performance|predictions?)|"
    r"(?:compute|calculate|measure|score)\s+(?:[^.!?;]{0,40}?\s)?(?:metrics?|rmse|mae|performance|accuracy)|"
    r"recommend(?:\s+(?:data and model|model|corrective|feature))?\s+(?:improvements|remediation|modifications|changes|actions))\b", re.I)
ADVICE = re.compile(r"\b(?:recommend\s+(?:(?:data and model|model|corrective|feature)\s+)?(?:improvements|remediation|modifications|changes|actions)|"
                    r"(?:suggest|propose)\s+model\s+(?:changes|improvements|modifications)|modify|improve\s+(?:the |my |our )?model)\b", re.I)
NEGATED = re.compile(r"\b(?:do not|don't|no need to|skip|exclude|without|avoid)\s+(?:any\s+)?$", re.I)
CONDITIONAL = re.compile(r"\b(?:if|optionally|hypothetically|might|may)\b", re.I)


def _mentions(sentence, values):
    pattern = r"(?<![\w-])(" + "|".join(re.escape(name) for name in sorted(values, key=len, reverse=True)) + r")(?![\w-])"
    return list(re.finditer(pattern, sentence, re.I))


def _metric_terms(sentence):
    return tuple(dict.fromkeys(METRIC_NAMES[item[0].lower()] for item in _mentions(sentence, METRIC_NAMES)))


@dataclass(slots=True)
class TaskContract:
    required: set[str] = field(default_factory=set)
    exclusions: set[str] = field(default_factory=set)
    model: dict = field(default_factory=dict)
    metrics: tuple[str, ...] = ()
    excluded_metrics: set[str] = field(default_factory=set)
    mode: str | None = None
    conditional_model: bool = False
    historical_context: bool = False
    replace_metrics: bool = False
    input_scope: dict = field(default_factory=dict)
    resolution: str | None = None
    target_shape: str | None = None
    model_field_sources: dict = field(default_factory=dict)
    model_inferences: dict = field(default_factory=dict)
    proposed_task: str | None = None
    extracted_model_task: str | None = None
    extracted_dimensions: tuple[str, ...] = ()
    normalized_dimensions: tuple[str, ...] = ()

    @classmethod
    def from_text(cls, messages, temporal_roles):
        contract = cls(required=set(temporal_roles))
        for message in messages:
            contract._read(message)
        return contract

    def _read(self, message):
        correction = message.lower().startswith("correction:")
        self.historical_context |= bool(re.search(r"\b(?:fred|alfred|cutoffs?|vintages?|as of|historical eligibility|release timing)\b", message, re.I))
        for clause in re.split(r"[!?;\n]|(?<!\d)\.(?!\d)|(?<=\d)\.(?=\s|$)|,\s+(?=(?:but|only|do not)\b)|\s+\b(?:but|and)\s+(?=(?:do not|don't|skip|exclude|recommend|suggest|plan|evaluate)\b)", message, flags=re.I):
            obj = MODEL_OBJECTIVE.search(clause)
            terms = _metric_terms(clause)
            feature_only = re.search(r"\b(?:feature.only|(?:only|just)\s+(?:audit|check|verify)\s+(?:historical\s+)?(?:availability|publication|revisions?))\b", clause, re.I)
            negative = obj and NEGATED.search(clause[:obj.start()])
            if feature_only or (negative and not ADVICE.search(obj[0])):
                self.exclusions.add("model_impact")
                self.required.difference_update(("model_impact", "model_reasoning", "evaluation", "model_modifications"))
                self.mode = None
                continue
            if obj and CONDITIONAL.search(clause[:obj.start()]):
                self.conditional_model = True
            if obj and not negative and not CONDITIONAL.search(clause[:obj.start()]):
                self.required.add("model_impact")
                self.exclusions.discard("model_impact")
                if ADVICE.search(clause):
                    self.required.add("model_modifications")
                if re.search(r"\b(?:evaluation|evaluate|backtest|performance|metrics|predictions|rmse|mae)\b", clause, re.I):
                    self.required.add("evaluation")
                    self.mode = ("provided_predictions" if re.search(r"\b(?:compute|calculate|measure|score)\b", clause, re.I)
                                 else self.mode or "evaluation_plan")
            if negative and ADVICE.search(obj[0]):
                self.exclusions.add("model_modifications")
                self.required.discard("model_modifications")
            if not obj and terms and re.match(r"\s*(?:please\s+)?(?:compute|calculate|measure|score)\b", clause, re.I):
                self.required.update(("model_impact", "evaluation"))
                self.mode = "provided_predictions"
            for role, pattern in (("availability", r"publication lag|availability"), ("revision", r"(?:data )?revisions?")):
                match = re.search(pattern, clause, re.I)
                if match and NEGATED.search(clause[:match.start()]):
                    self.exclusions.add(role)
                    self.required.discard(role)
                elif match and correction and re.search(r"\b(?:audit|check|include|add)\b", clause, re.I):
                    self.required.add(role)
                    self.exclusions.discard(role)
            names = _mentions(clause, MODEL_NAMES)
            if len({match[0].lower() for match in names}) == 1 and ("model_type" not in self.model or correction):
                match = names[0]
                suffix = re.match(r"\s+(regressor|classifier)\b", clause[match.end():], re.I)
                self.model["model_type"] = MODEL_NAMES[match[0].lower()] + (f" {suffix[1].title()}" if suffix else "")
            task = next((item for item in MODEL_TASK.finditer(clause)
                         if not any(name.start() <= item.start() < name.end() for name in names)), None)
            if task and ("prediction_task" not in self.model or correction):
                self.model["prediction_task"] = re.sub(r"[ -]+", "_", task[0].lower())
            subtype = re.search(r"\b(binary|multiclass|multilabel)[ -]+(?:classification|classifier)\b", clause, re.I)
            if subtype and ("classification_subtype" not in self.model or correction):
                self.model["classification_subtype"] = subtype[1].lower()
            if obj or correction or not self.model.get("prediction_target"):
                objective = stated_objective(clause)
                if objective:
                    target, horizon, self.target_shape = objective
                    self.model["prediction_target"] = target
                    if horizon:
                        self.model["forecast_horizon"] = horizon
                    elif correction:
                        self.model.pop("forecast_horizon", None)
            if not self.target_shape and terms and re.search(r"\bbinary\b", clause, re.I) and metric_supports("classification", "binary", terms):
                self.target_shape = "binary"
            if re.search(r"\b(?:using|metrics?|primary|secondary|compute|calculate|and|only|instead)\b", clause, re.I) or correction:
                if terms:
                    if re.search(r"\b(?:remove|drop|exclude|skip|without|omit)\b", clause, re.I):
                        self.excluded_metrics.update(terms)
                        self.metrics = tuple(value for value in self.metrics if value not in terms)
                    elif correction and re.search(r"\b(?:replace|instead|only|use)\b", clause, re.I):
                        self.metrics = terms
                        self.replace_metrics = True
                        self.excluded_metrics.difference_update(terms)
                    else:
                        self.metrics = tuple(dict.fromkeys((*self.metrics, *terms)))
        if "model_modifications" in self.required:
            self.required.add("evaluation")
            self.mode = self.mode or "evaluation_plan"
        if re.search(r"\b(?:earlier|eligible|historically (?:eligible|valid|available)|cutoff.valid)\s+(?:observations?|periods?|alternatives?)\b|"
                     r"\b(?:data corrections?|data alternatives?|data and model improvements|full feature audit)\b", message, re.I):
            self.required.add("data_corrections")

    @property
    def standalone_evaluation(self):
        return ("evaluation" in self.required and "model_impact" in self.required and not self.historical_context
                and not self.required.intersection(("availability", "revision", "data_corrections")))

    def reconcile(self, scope, proposed_dimensions, *, has_predictions, confirmed_task=None, extracted_model_task=None):
        self.extracted_dimensions = tuple(proposed_dimensions)
        self.extracted_model_task = extracted_model_task if isinstance(extracted_model_task, str) and extracted_model_task in TASK_TARGETS else None
        dimensions = set(scope.get("dimensions", ()))
        dimensions.update(self.required & {"availability", "revision", "model_impact"})
        dimensions.difference_update(self.exclusions)
        if self.standalone_evaluation and scope.get("mode") != "demo":
            dimensions.difference_update(("availability", "revision"))
            for field in ("features", "forecast_cutoff", "schedule", "depth", "granularity"):
                scope.pop(field, None)
        if self.conditional_model and "model_impact" not in self.required and dimensions & {"availability", "revision"}:
            dimensions.discard("model_impact")
        scope["dimensions"] = [role for role in ("availability", "revision", "model_impact") if role in dimensions]
        if "model_impact" in self.required and scope.get("mode") != "demo" and dimensions & {"availability", "revision"}:
            self.required.add("model_reasoning")
        self.normalized_dimensions = tuple(scope["dimensions"])
        self.input_scope = {key: scope[key] for key in ("forecast_cutoff", "schedule", "features") if key in scope}
        if "model_impact" not in dimensions:
            for key in ("model_specification", "evaluation_configuration", "evaluation_mode", "remediation"):
                scope.pop(key, None)
            return
        if scope.get("mode") == "demo":
            if "model_impact" in self.required and self.model.get("model_type"):
                self.resolution = "model_specification"
            return
        model = scope.setdefault("model_specification", {})
        model.update(self.model)
        if self.mode:
            scope["evaluation_mode"] = self.mode
        if self.metrics or self.excluded_metrics:
            settings = scope.setdefault("evaluation_configuration", {})
            primary = self.metrics[0] if self.metrics else settings.get("primary_metric")
            if primary and primary not in self.excluded_metrics:
                settings["primary_metric"] = primary
            elif primary:
                settings.pop("primary_metric", None)
            secondary = tuple(dict.fromkeys((*self.metrics[1:], *(() if self.replace_metrics else settings.get("secondary_metrics", ())))))
            settings["secondary_metrics"] = [name for name in secondary if name not in self.excluded_metrics and name != primary]
        if "model_modifications" in self.required:
            scope.setdefault("remediation", {})["include_remediation_recommendations"] = True
        if "model_modifications" in self.exclusions:
            scope.pop("remediation", None)
        self._resolve_model(model, scope.get("evaluation_configuration", {}), confirmed_task)
        if not self.resolution and scope.get("evaluation_mode") == "provided_predictions" and not has_predictions:
            self.resolution = "predictions"

    def _resolve_model(self, model, settings, confirmed_task):
        self.model_field_sources = dict.fromkeys(self.model, "explicit")
        names = [name for name in (settings.get("primary_metric"), *settings.get("secondary_metrics", ())) if isinstance(name, str)]
        explicit = self.model.get("prediction_task")
        catalog = catalog_tasks({"model_type": self.model.get("model_type")})
        inferred = semantic_task(self.target_shape, model, names)
        selected = explicit or confirmed_task or inferred
        if not selected and not self.model.get("prediction_target") and len(catalog) == 1:
            selected = next(iter(catalog))
        if not selected:
            target = model.get("prediction_target")
            proposed = model.pop("prediction_task", None)
            if proposed and self.model.get("prediction_target") and proposed in ("regression", "ranking") and (
                    not catalog or proposed in catalog) and metric_supports(proposed, target_type_for(proposed), names):
                self.proposed_task = proposed
            self.resolution = "confirm_model_task" if self.proposed_task else "prediction_task" if target else "model_specification"
            return
        if self.target_shape and self.target_shape not in TASK_TARGETS.get(selected, ()):
            self.resolution = "prediction_task"
            return
        model["prediction_task"] = selected
        if not explicit:
            self.model_field_sources["prediction_task"] = "confirmed" if confirmed_task else "inferred"
            if not confirmed_task:
                self.model_inferences["prediction_task"] = ("Inferred from the type of output described in the prediction objective."
                                                             if self.target_shape else "Inferred from the stated model type.")
        if selected in ("classification", "time_series_forecasting") and self.target_shape == "binary" and not self.model.get("classification_subtype"):
            model["classification_subtype"] = "binary"
            self.model_field_sources["classification_subtype"] = "inferred"
            self.model_inferences["classification_subtype"] = "The stated objective predicts an event or its probability."
        if selected not in ("classification", "time_series_forecasting"):
            model.pop("classification_subtype", None)
        resolved_type = self.target_shape or target_type_for(selected, model.get("classification_subtype"))
        if resolved_type:
            model["target_type"] = resolved_type

    def diagnostic(self):
        return {"requested_dimensions": sorted(self.required & {"availability", "revision", "model_impact"}),
                "extracted_dimensions": self.extracted_dimensions, "normalized_dimensions": self.normalized_dimensions,
                "required_deliverables": sorted(self.required), "exclusions": sorted(self.exclusions),
                "extracted_model_task": self.extracted_model_task, "model_field_sources": self.model_field_sources}

    @classmethod
    def for_audit(cls, audit):
        objectives = set(audit.dimensions)
        if audit.selected_evaluation_mode in ("evaluation_plan", "provided_predictions"):
            objectives.add("evaluation")
        if audit.remediation and audit.remediation.include_remediation_recommendations:
            objectives.add("model_modifications")
        if "availability" in objectives and audit.depth == "full_feature_audit":
            objectives.add("data_corrections")
        if "model_impact" in objectives and objectives & {"availability", "revision"} and audit.selected_evaluation_mode != "predefined_experiment":
            objectives.add("model_reasoning")
        config = audit.evaluation_configuration
        return cls(required=objectives, mode=audit.selected_evaluation_mode,
                   metrics=tuple(metric for metric in (config.primary_metric, *config.secondary_metrics) if metric) if config else (),
                   normalized_dimensions=audit.dimensions)


def assess_delivery(contract, report, progress):
    """Keep task delivery independent of tool-loop success."""
    roles = ("availability", "revision", "model_impact")
    requested = contract.required & set(roles) | set(report.configuration["dimensions"])
    started = {entry["role"] for entry in progress if entry["event"] == "specialist_started"}
    planned = {role for route in report.execution["routing"] for role in route["roles"]}
    workers = report.execution["agent_executions"]
    coverage = {}
    delivered, unresolved = {}, {}
    for role in roles:
        results = [entry for entry in workers if entry["role"] == role]
        if role not in requested:
            coverage[role] = "not_requested"
        elif role not in planned:
            coverage[role] = "not_routed"
        elif role not in started and not results:
            coverage[role] = "not_executed"
        elif not any(entry["status"] == "completed" for entry in results):
            coverage[role] = "failed"
        else:
            coverage[role] = "completed"
        if role in requested:
            destination = delivered if coverage[role] == "completed" else unresolved
            destination[role] = coverage[role]

    def record(name, ok, reason):
        (delivered if ok else unresolved)[name] = "delivered" if ok else reason

    for role in ("availability", "revision"):
        if coverage[role] != "completed":
            continue
        batches = [row for row in report.historical_results if row["role"] == role]
        complete = (bool(batches) and any(row["rows"] for row in batches) and
                    not any(row["role"] == role and row["schedule_identities"] for row in report.unexamined)
                    if report.schedule else bool(report.features) and all(row[role + "_findings"] for row in report.features))
        if not complete:
            coverage[role] = "completed_deliverables_missing"
            delivered.pop(role)
            unresolved[role] = "The requested historical findings did not cover the full validated scope."

    evaluation = report.model_evaluation or {}
    model = json_data(evaluation.get("model_specification")) or {}
    if contract.model and "model_impact" in requested:
        record("model_context", bool(model) and all(
            value.casefold() in str(model.get(key) or "").casefold() for key, value in contract.model.items()),
            "The model specification or forecast context was not preserved.")
    if "evaluation" in contract.required:
        mode = contract.mode or "evaluation_plan"
        if mode == "evaluation_plan":
            plan = report.decision_context.get("validation_plan") or {}
            record("evaluation_plan", evaluation.get("status") == "evaluation_planned" and bool(plan.get("scenarios")),
                   "An actionable evaluation plan was not returned.")
            names = {str(name).casefold() for name in plan.get("metrics", ())} & {
                str(item["metric_id"]).casefold() for item in evaluation.get("metric_requirements", ())}
        else:
            metrics = [*evaluation.get("metrics", ()), *(item for group in evaluation.get("variant_results", {}).values()
                                                          for item in group.get("metrics", ()))]
            names = {str(item["metric_id"]).casefold() for item in metrics if item.get("value") is not None}
            if evaluation.get("variant_results"):
                names &= {str(item["metric_id"]).casefold() for item in evaluation.get("comparisons", ())
                          if item.get("comparison_status") == "compared"}
            record("evaluation_results", bool(names), "Required inputs or computable evaluation results are unavailable.")
        for metric in contract.metrics:
            record(f"metric:{metric}", metric.casefold() in names, "The requested metric is absent from the plan or evaluated results.")
    if "model_modifications" in contract.required:
        candidates = (report.remediation or {}).get("recommendations", ())
        contextual = getattr(report, "model_analysis", None) or {}
        proposals = (contextual.get("interventions") if "model_reasoning" in contract.required else
                     [item for item in candidates if item["validation_status"] == "candidate_model_improvement"])
        record("model_modifications", coverage["model_impact"] == "completed" and bool(proposals),
            "Model modification recommendations were not delivered by the requested analysis.")
    if "model_reasoning" in contract.required:
        analysis = report.model_analysis or {}
        record("model_reasoning", analysis.get("status") == "validated_contextual_analysis" and bool(analysis.get("implications")),
               "Validated contextual model analysis is unavailable. Verified historical findings and numerical results are retained.")
    if "data_corrections" in contract.required:
        checks = report.decision_context.get("alternative_checks", ())
        corrections = {(row["feature_index"], row["observation_date"], row["cutoff"], row["alternative_evidence_id"])
                       for row in report.decision_context.get("corrections", ())}
        blank = (any(row["historical_availability"] in ("unknown", "not_assessed") for row in report.features) or
                 any(row["availability"] in ("unknown", "archive_unavailable", "api_failure") for batch in report.historical_results
                     if batch["role"] == "availability" for row in batch["rows"]))
        if coverage["availability"] != "completed":
            unresolved["data_corrections"] = "The underlying availability audit did not finish."
        elif any(row["status"] == "not_searched" for row in checks):
            unresolved["data_corrections"] = "A required earlier-observation search was not performed."
        elif any(row["status"] == "undelivered" or row["status"] == "verified" and not any(
                (row["feature_index"], row["observation_date"], row["cutoff"], key) in corrections
                for key in row["search_evidence_ids"]) for row in checks):
            unresolved["data_corrections"] = "A verified search result is missing its cutoff-valid correction in the report."
        elif blank or any(row["status"] not in ("verified", "no_verified_alternative") for row in checks):
            unresolved["data_corrections"] = "Available historical evidence could not establish whether a replacement was eligible."
        elif checks:
            delivered["data_corrections"] = ("Verified cutoff-valid alternatives are attached." if corrections else
                                             "The bounded search found no eligible earlier observation.")
        else:
            delivered["data_corrections"] = "The requested observations were available or did not require a replacement."
    if coverage["model_impact"] == "completed" and any(key not in roles and key != "data_corrections" for key in unresolved):
        coverage["model_impact"] = "completed_deliverables_missing"
    return {**contract.diagnostic(), "specialist_coverage": coverage, "delivered": delivered, "unresolved": unresolved,
            "evidence_validated": set(report.evidence_ids) <= report.evidence_registry.keys()}
