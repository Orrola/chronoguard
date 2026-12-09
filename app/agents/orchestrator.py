"""Delegate allowed investigations with local sessions and bounded parallel fan-out."""

from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import datetime, timezone
import re
from time import monotonic
from uuid import uuid4

from app.agents.availability_agent import run_availability_audit
from app.agents.context import AgentExecution, RunContext, ScopedFred
from app.agents.model_impact_agent import ImpactRequest, ModelImpactResult, run_model_impact_analysis
from app.agents.report import build_report
from app.agents.revision_agent import run_revision_audit
from app.audit.schemas import AuditRequest, HistoricalAgentResult, SpecialistAgentResult, json_data
from app.agents.runtime import run_historical_specialist
from app.audit.tools import DEMO_ROOT
from app.data.fred_client import FredError
from app.modeling.metric_engine import DEFAULT_MAX_ROWS


AGENTS = {"availability": run_availability_audit, "revision": run_revision_audit,
          "model_impact": run_model_impact_analysis}
NAMES = {"availability": "Availability Auditor", "revision": "Revision Auditor", "model_impact": "Model Impact Analyst"}
FOCUS = {"availability": {"general", "publication_timing", "earlier_period"},
         "revision": {"general", "revision_history", "reported_usage"}}


class Orchestrator:
    def __init__(self, context: RunContext, backend, client_factory, *, agents=None, demo_root=DEMO_ROOT):
        self.context, self.backend, self.client_factory = context, backend, client_factory
        self.agents = AGENTS if agents is None else agents
        self.demo_root = demo_root

    def invoke(self, roles: tuple[str, ...], indices: tuple[int, ...] = (), focus="general", impact_topic=None):
        ctx, plan = self.context, self.context.plan
        if plan is None or roles not in (("availability",), ("revision",), ("availability", "revision"), ("model_impact",)):
            raise ValueError("Set a validated scope before delegating to a specialist.")
        if any(role not in plan.dimensions for role in roles):
            raise ValueError("The requested specialist is outside the audit scope.")
        model_impact = roles == ("model_impact",)
        custom_evaluation = plan.evaluation_mode in ("evaluation_plan", "provided_predictions")
        if not model_impact:
            if (type(indices) is not tuple or not indices or len(indices) != len(set(indices)) or
                    any(type(index) is not int or not 0 <= index < len(plan.features) for index in indices)):
                raise ValueError("Supply distinct feature indices from the validated audit scope.")
            if not (plan.cutoff or plan.granularity == "historical_schedule") or any(role not in FOCUS or focus not in FOCUS[role] for role in roles):
                raise ValueError("A valid historical cutoff and permitted investigation focus are required.")
            if plan.mode == "custom" and any(index not in ctx.resolved for index in indices):
                raise ValueError("Resolve and validate the selected series before delegation.")
            if (set(("availability", "revision")) <= set(plan.dimensions) and len(roles) == 1
                    and any(not any(item["roles"] == ["availability", "revision"] and index in item["feature_indices"]
                                    for item in ctx.routes) for index in indices)):
                raise ValueError("Use the parallel audit tool for the first combined investigation of these features.")
        elif plan.mode != "demo" and not plan.reference_only and not custom_evaluation:
            raise ValueError("Custom model impact is outside scope. Use an explicitly requested demo reference only.")
        elif (plan.mode == "demo" and plan.features and {"availability", "revision"} <= set(plan.dimensions)
              and any(not any(item.role == role for item in ctx.specialists) for role in ("availability", "revision"))):
            raise ValueError("Review availability and revision specialist results before starting full demo model impact.")
        audit = ctx.validation.request if ctx.validation else None
        remediation = audit.remediation if audit else None
        if model_impact and custom_evaluation and any(
                not any(role in route["roles"] and index in route["feature_indices"] for route in ctx.routes)
                for role in plan.dimensions if role in ("availability", "revision") for index in range(len(plan.features))):
            raise ValueError("Review the requested feature audit evidence before remediation.")

        follow_up = any(role in item["roles"] and (model_impact or bool(set(indices) & set(item["feature_indices"])))
                        for role in roles for item in ctx.routes)
        topic = impact_topic or plan.impact_topic
        if model_impact and topic != plan.impact_topic and (not follow_up or plan.impact_topic != "overall"):
            raise ValueError("The requested model-impact topic is outside the validated scope.")
        if model_impact:
            validated = ctx.validation
            impact_request = ImpactRequest(topic, "custom_evaluation" if custom_evaluation else
                                           "separate_demo_reference" if plan.reference_only else "predefined_demo",
                                           plan.impact_cutoffs, include_feature_revision=topic == "overall" and
                                           plan.mode == "demo" and "revision" in plan.dimensions,
                                           evaluation_mode=plan.evaluation_mode or "predefined_experiment",
                                           model_specification=validated.evaluation.get("model_specification") if validated else None,
                                           evaluation_configuration=audit.evaluation_configuration if audit else None,
                                           prediction_outputs=audit.prediction_outputs if custom_evaluation else (),
                                           maximum_prediction_rows=audit.maximum_prediction_rows if audit else DEFAULT_MAX_ROWS,
                                           remediation=remediation,
                                           risk_context=json_data(build_report(ctx, include_remediation=False))
                                           if custom_evaluation and set(plan.dimensions) & {"availability", "revision"} else None)
        previous = self._covered(roles, indices, focus, topic)
        if previous:
            ctx.emit("investigation_reused", roles=roles, feature_indices=indices, evidence_ids=previous)
            return {"status": "already_covered", "roles": roles, "evidence_ids": previous,
                    "next": "Use the existing evidence in the report. Unknown actual usage requires user evidence."}, previous
        if follow_up and not model_impact and focus == "general":
            raise ValueError("A follow-up must specify a targeted investigation focus for an unresolved question.")
        tasks = {}
        for role in roles:
            if role == "model_impact":
                tasks[role] = (), impact_request
                continue
            features = tuple(self._feature(plan.features[index], role, index) for index in indices)
            task = ctx.validation.request if plan.granularity == "historical_schedule" else AuditRequest(
                plan.cutoff, features, depth=plan.depth)
            tasks[role] = features, task
        ctx.reserve(len(roles), follow_up)
        route = {"roles": list(roles), "feature_indices": list(indices), "focus": focus, "follow_up": follow_up,
                 "impact_topic": topic if model_impact else None, "parallel_requested": len(roles) > 1}
        ctx.routes.append(route)
        ctx.emit("specialists_dispatched", **route)

        pool = ThreadPoolExecutor(max_workers=len(roles), thread_name_prefix="chronoguard")
        futures = {role: pool.submit(self._worker, role, indices, task, focus) for role, (_, task) in tasks.items()}
        done, pending = wait(futures.values(), timeout=max(0, ctx.deadline - monotonic()))
        pool.shutdown(wait=False, cancel_futures=True)
        summaries, ids = [], []
        for role, future in futures.items():
            ctx.reserved -= ctx.specialist_reservation
            if future in pending:
                ctx.tool_calls += ctx.specialist_reservation
                ctx.errors.append(f"{NAMES[role]} exceeded the run deadline.")
                summaries.append({"role": role, "status": "deadline_exceeded"})
                ctx.emit("specialist_deadline", role=role)
                continue
            execution = future.result()
            result = execution.result
            ctx.tool_calls += len(result.tool_calls)
            try:
                ctx.merge(execution, tasks[role][0])
            except ValueError as error:
                ctx.errors.append(str(error))
                execution = replace(execution, result=self._failed(role, str(error)))
                ctx.merge(execution, tasks[role][0])
                result = execution.result
            if result.status != "completed":
                ctx.errors.extend(result.errors)
            accepted_ids = tuple(dict.fromkeys(key for finding in result.findings for key in finding.evidence_ids))
            if isinstance(result, HistoricalAgentResult):
                accepted_ids = tuple(dict.fromkeys(summary["evidence_ids"][0] for summary in result.summaries.values()
                                                   if summary["evidence_ids"]))
            ids.extend(accepted_ids)
            brief = []
            for finding in result.findings:
                if role == "model_impact":
                    data = finding.results
                    keys = ("readiness", "sample_size", "evaluation_mode") if custom_evaluation or "remediation" in data else (
                        "metrics", "comparison_direction", "evaluation_cutoffs", "minimum_training_rows", "maximum_training_rows")
                    summary = {key: data[key] for key in keys if key in data}
                    brief.append({"category": finding.category, "scope": finding.scope, "evidence_ids": finding.evidence_ids[:1],
                                  "summary": summary})
                else:
                    brief.append({"feature_index": ctx.evidence[finding.evidence_ids[0]].feature_index,
                                  "category": finding.category, "risk_status": finding.risk_status,
                                  "evidence_ids": finding.evidence_ids[:1], "explanation": finding.explanation})
            summaries.append({"role": role, "status": result.status, "findings": brief, "llm_calls": result.llm_calls,
                              "token_usage": result.token_usage, "invocation_id": execution.invocation_id})
            if isinstance(result, HistoricalAgentResult):
                summaries[-1]["historical_summary"] = {"examined": len(result.rows), "unexamined": len(result.unexamined),
                                                       "evidence_ids": accepted_ids}
            ctx.emit("specialist_finished", role=role, invocation_id=execution.invocation_id, status=result.status,
                     started_at=execution.started_at, finished_at=execution.finished_at, evidence_ids=accepted_ids)
        evidence_ids = tuple(dict.fromkeys(ids))
        ctx.emit("lead_review", roles=roles, evidence_ids=evidence_ids)
        return {"specialists": json_data(summaries), "next": "Submit when requested evidence is covered. Do not repeat a completed investigation."}, evidence_ids

    def _covered(self, roles, indices, focus, topic):
        ctx = self.context
        ids = []
        for role in roles:
            completed = [item for item in ctx.specialists if item.role == role and item.result.status == "completed"]
            if not completed:
                return ()
            if ctx.plan.granularity == "historical_schedule" and role != "model_impact":
                for index in indices:
                    previous = [item.result.summaries[index]["evidence_ids"][0] for item in completed
                                if isinstance(item.result, HistoricalAgentResult) and index in item.result.summaries
                                and item.result.summaries[index]["evidence_ids"]]
                    if not previous:
                        return ()
                    ids.extend(previous)
                continue
            if role == "model_impact":
                if topic == "remediation":
                    return tuple(key for item in completed for finding in item.result.findings
                                 if finding.category == "inspect_remediation_experiment" for key in finding.evidence_ids)
                if ctx.plan.evaluation_mode in ("evaluation_plan", "provided_predictions"):
                    return tuple(key for item in completed for finding in item.result.findings for key in finding.evidence_ids)
                required = {"overall": {"inspect_experiment_specification", "compare_model_performance"},
                            "revision": {"compare_model_performance", "inspect_feature_revision_impact"},
                            "publication_lag": {"compare_model_performance"}}.get(topic)
                if required is None:
                    required = {"predictions": {"inspect_prediction_differences"}, "reliability": {"inspect_training_provenance"},
                                "coefficients": {"inspect_coefficient_stability"}}[topic]
                findings = [finding for item in completed for finding in item.result.findings]
                if not required <= {finding.category for finding in findings}:
                    return ()
                if topic in ("overall", "revision", "publication_lag"):
                    pairs = {"revision": {("lag_adjusted", "point_in_time")}, "publication_lag": {("naive", "lag_adjusted")},
                             "overall": {("lag_adjusted", "point_in_time"), ("naive", "lag_adjusted"), ("naive", "point_in_time")}}[topic]
                    captured = {(row["first_dataset"], row["second_dataset"]) for finding in findings
                                for row in finding.results.get("comparisons", ())}
                    if not pairs <= captured:
                        return ()
                ids.extend(finding.evidence_ids[0] for finding in findings if finding.category in required)
                continue
            asked = self.context.request.text
            extra = ("revision_history" if focus == "revision_history" and re.search(r"\b(?:revision history|intermediate versions|recorded revisions)\b", asked, re.IGNORECASE) else
                     "find_earlier_periods" if focus == "earlier_period" and re.search(r"\b(?:earlier|alternative|substitute)\b", asked, re.IGNORECASE) else
                     "inspect_first_releases" if focus == "publication_timing" and re.search(r"\b(?:release date|publication lag)\b", asked, re.IGNORECASE) else None)
            for index in indices:
                findings = [(item, finding) for item in completed for finding in item.result.findings
                            if ctx.evidence[finding.evidence_ids[0]].feature_index == index]
                if not findings or extra and not any(
                        trace.name == extra and not trace.error and any(ctx.evidence[key].feature_index == index for key in trace.evidence_ids)
                        for item, _ in findings for trace in item.result.tool_calls):
                    return ()
                ids.extend(finding.evidence_ids[0] for _, finding in findings)
        return tuple(dict.fromkeys(ids))

    def _feature(self, spec, role, index):
        if spec.demo_version:
            return replace(spec, demo_version="naive" if role == "availability" else "lag_adjusted")
        return replace(spec, series_id=self.context.resolved[index].series_id)

    def _failed(self, role, issue):
        cls = ModelImpactResult if role == "model_impact" else SpecialistAgentResult
        return cls(NAMES[role], self.backend.model, "execution_failed", 0, (), None, (), (), (issue,))

    def _worker(self, role, indices, task, focus):
        ctx = self.context
        started, start, invocation = datetime.now(timezone.utc), monotonic(), uuid4().hex
        ctx.emit("specialist_started", role=role, invocation_id=invocation, feature_indices=indices, started_at=started)
        historical = role != "model_impact" and task.schedule is not None
        deadline = ctx.deadline - 1 if historical else ctx.deadline
        backend = self.backend.with_deadline(deadline) if hasattr(self.backend, "with_deadline") else self.backend
        requests_made = 0
        limits = {"deadline": deadline, "max_rounds": ctx.budget.specialist_rounds,
                  "max_tools": ctx.budget.tools_per_specialist, "correction_budget": ctx.budget.corrections,
                  "demo_root": self.demo_root,
                  "on_event": lambda event, **fields: ctx.emit(event, role=role, invocation_id=invocation, **fields)}
        try:
            if role == "model_impact":
                result = self.agents[role](backend, task, **limits)
            else:
                with self.client_factory() as fred:
                    try:
                        if ctx.validation and ctx.validation.gate:
                            fred.request_gate = lambda: ctx.validation.gate(deadline - 8)
                        if task.schedule:
                            schedule = tuple(row for row in ctx.validation.schedule if row.feature_index in indices)
                            result = run_historical_specialist(backend, ScopedFred(fred, ctx.reads, ctx.deadline),
                                                               task, schedule, role, **limits)
                            return AgentExecution(invocation, role, indices, started, datetime.now(timezone.utc),
                                                  monotonic() - start, fred.request_count, result)
                        required = None
                        if role == "revision" and all(spec.series_id and not spec.actual_vintage and not spec.actual_values
                                                       for spec in task.features):
                            needs_comparison = re.search(r"\b(?:compare|comparison)\b.*\blatest\b", ctx.request.text, re.IGNORECASE)
                            needs_history = re.search(r"\b(?:revision history|intermediate versions|recorded revisions)\b", ctx.request.text, re.IGNORECASE)
                            required = "revision_history" if needs_history and not needs_comparison else "compare_versions"
                        result = self.agents[role](backend, ScopedFred(fred, ctx.reads, ctx.deadline), task,
                                                   investigation_hint=focus, required_tool=required,
                                                   structured_scope=bool(ctx.validation), **limits)
                    finally:
                        requests_made = fred.request_count
        except FredError:
            result = self._failed(role, "The specialist FRED client could not be initialized or used.")
        except Exception as error:
            result = self._failed(role, f"The specialist failed ({type(error).__name__}).")
        return AgentExecution(invocation, role, indices, started, datetime.now(timezone.utc), monotonic() - start,
                              requests_made, result)
