"""Bounded, provider-independent function calling for specialist audits."""

from dataclasses import dataclass, replace
from datetime import date
from time import monotonic
from typing import Protocol

from app.audit.evidence import EvidenceStore
from app.audit.schemas import AuditRequest, AvailabilityFinding, RiskStatus, SpecialistAgentResult, ToolTrace, json_data
from app.audit.tools import AuditTools, DEMO_ROOT


SUBMIT = "submit_findings"
SUMMARIES = {
    "screen_feature": "Preliminary screening of an unresolved feature name.",
    "inspect_availability": "Check requested native observations against their historical cutoff and release evidence.",
    "inspect_first_releases": "Get first recorded releases and calendar-day lags measured from period ends.",
    "find_earlier_periods": "Find historically available earlier native observations or a saved eligible demo quarter.",
    "compare_versions": "Compare the historical cutoff and latest values for identical observation dates.",
    "revision_history": "Retrieve actual observation-level version intervals and numeric transitions after the cutoff.",
    "verify_reported_usage": "Verify the reported actual values and vintage against historical FRED evidence.",
    "inspect_demo": "Inspect the saved quarterly feature provenance for the requested demo version and cutoff.",
}


class ModelError(Exception):
    """A provider failure with a safe, user-facing message."""

    def __init__(self, message, *, retryable=False, category="provider_error"):
        super().__init__(message)
        self.retryable = retryable
        self.category = category


@dataclass(frozen=True, slots=True)
class ModelCall:
    name: str
    arguments: dict
    call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelTurn:
    calls: tuple[ModelCall, ...]
    usage: dict[str, int] | None = None
    finish_reason: str | None = None


class ModelSession(Protocol):
    def next_turn(self, feedback: tuple[tuple[ModelCall, dict], ...]) -> ModelTurn: ...


class ModelBackend(Protocol):
    model: str

    def start(self, instructions: str, context: dict, declarations: tuple[dict, ...]) -> ModelSession: ...


def _declaration(name, description, properties):
    return {"name": name, "description": description,
            "parameters_json_schema": {"type": "object", "properties": properties, "required": list(properties),
                                       "additionalProperties": False}}


def _declarations(permissions):
    tools = []
    for name in permissions:
        properties = {"feature_index": {"type": "integer", "minimum": 0, "maximum": 4}}
        if name == "revision_history":
            properties["observation_date"] = {"type": "string", "description": "An in-range YYYY-MM-DD date."}
        tools.append(_declaration(name, SUMMARIES[name], properties))
    selections = {"type": "array", "minItems": 1, "maxItems": 5, "items": {
        "type": "object", "required": ["evidence_id", "risk_status"], "additionalProperties": False,
        "properties": {"evidence_id": {"type": "string"}, "risk_status": {"type": "string", "enum": list(RiskStatus)}}}}
    tools.append(_declaration(SUBMIT, "Finish with one supported finding per feature, using tool-generated primary evidence IDs.",
                              {"findings": selections}))
    return tuple(tools)


def _context(request: AuditRequest) -> dict:
    return json_data({"forecast_cutoff": request.forecast_cutoff, "features": [{
        "feature_index": index, "series_id": spec.series_id, "observation_start": spec.observation_start,
        "observation_end": spec.observation_end, "demo_version": spec.demo_version,
        "demo_feature": spec.name if spec.demo_version else None,
        "usage": spec.usage_declaration,
        "reported_vintage": spec.actual_vintage, "has_reported_values": bool(spec.actual_values),
    } for index, spec in enumerate(request.features)]})


def _tools_for(spec):
    if spec.demo_version:
        return {"inspect_demo", "find_earlier_periods"}
    if spec.series_id:
        return set(SUMMARIES) - {"screen_feature", "inspect_demo"}
    return {"screen_feature"}


def _validated_arguments(call, request):
    args = call.arguments
    fields = {"feature_index", "observation_date"} if call.name == "revision_history" else {"feature_index"}
    if not isinstance(args, dict) or set(args) != fields:
        raise ValueError("Unexpected or missing tool arguments.")
    index = args["feature_index"]
    if type(index) is not int or not 0 <= index < len(request.features):
        raise ValueError("The feature index is outside the audit request.")
    spec = request.features[index]
    if call.name not in _tools_for(spec):
        raise ValueError("The tool is outside this feature's audit scope.")
    if call.name != "revision_history":
        return (index,), {"feature_index": index}
    try:
        day = date.fromisoformat(args["observation_date"])
        if day.isoformat() == args["observation_date"] and spec.observation_start <= day <= spec.observation_end:
            return (index, day), {"feature_index": index, "observation_date": day.isoformat()}
    except (TypeError, ValueError):
        pass
    raise ValueError("The observation date must be a YYYY-MM-DD date inside the requested range.")


def run_specialist(backend, client, request, *, name, instructions, permissions, finding_type,
                   max_rounds=8, max_tools=10, correction_budget=2, demo_root=DEMO_ROOT, deadline=None,
                   investigation_hint="general", required_tool=None, on_event=None, structured_scope=False):
    permitted = set().union(*(_tools_for(spec) for spec in request.features))
    if all(spec.demo_version for spec in request.features) and investigation_hint != "earlier_period":
        permitted.discard("find_earlier_periods")  # The demo inspection already includes verified alternatives.
    permissions = tuple(name for name in permissions if name in permitted)
    if required_tool == "compare_versions":
        permissions = ("compare_versions",)
    if structured_scope and finding_type is AvailabilityFinding and all(spec.series_id for spec in request.features):
        if request.depth == "full_feature_audit" or investigation_hint == "earlier_period":
            permissions = ("inspect_availability", "inspect_first_releases", "find_earlier_periods")
        elif len(request.features) > 1 and investigation_hint == "general":
            permissions = ("inspect_availability",)
    store = EvidenceStore()
    tools = AuditTools(client, request, store, finding_type, demo_root)
    trace, errors = [], []
    calls, tools_used, corrections = 0, 0, 0
    usage = {}
    feedback = ()
    findings = ()
    status = "budget_exhausted"
    session = None
    candidates = {}
    transient_retry = False
    notify = on_event or (lambda *_args, **_kwargs: None)
    try:
        instructions += ("\nWhen submission_candidate is present, copy its ID and risk label exactly. "
                         "After all requested features have sufficient candidates, submit without repeating tools. "
                         "An available observation with unknown actual usage is a complete availability answer.")
        if request.depth == "full_feature_audit" and finding_type is AvailabilityFinding and not structured_scope:
            instructions += " For a full audit, call find_earlier_periods for every requested feature without a usable cutoff value."
        session = backend.start(instructions, {**_context(request), "investigation_focus": investigation_hint,
                                               "required_tool": required_tool, "audit_depth": request.depth},
                                _declarations(permissions))
        for _ in range(max_rounds):
            if deadline is not None and monotonic() >= deadline:
                break
            calls += 1
            try:
                turn = session.next_turn(feedback)
            except ModelError as error:
                if error.retryable and not transient_retry:
                    transient_retry = True
                    errors.append(f"{error} One bounded provider retry was requested.")
                    notify("provider_retry")
                    feedback = ()
                    continue
                raise
            for field, count in (turn.usage or {}).items():
                usage[field] = usage.get(field, 0) + count
            if not turn.calls:
                errors.append("The model did not return a structured function call.")
                status = "invalid_response"
                break
            replies = []
            for call in turn.calls:
                if deadline is not None and monotonic() >= deadline:
                    break
                started = monotonic()
                safe_args = {}
                trace_name = call.name if call.name in (*permissions, SUBMIT) else "unrecognized_tool"
                notify("tool_started", tool=trace_name)
                try:
                    if call.name == SUBMIT:
                        if len(turn.calls) != 1 or set(call.arguments) != {"findings"}:
                            raise ValueError("Submit findings in a standalone function call.")
                        findings = store.submit(call.arguments["findings"], len(request.features), finding_type)
                        if (request.depth == "full_feature_audit" and finding_type is AvailabilityFinding and
                                any(not spec.demo_version and row.category not in ("observations_available", "actual_vintage_verified")
                                    and not store.has_earlier_review(index) for index, (spec, row) in
                                    enumerate(zip(request.features, findings, strict=True)))):
                            findings = ()
                            raise ValueError("Full availability audits require a bounded earlier-period review for unresolved observations.")
                        if required_tool and any(item["evidence_id"] not in candidates for item in call.arguments["findings"]):
                            findings = ()
                            raise ValueError("Submit the supported candidate returned by the required investigation tool.")
                        ids = tuple(dict.fromkeys(key for finding in findings for key in finding.evidence_ids))
                        trace.append(ToolTrace(SUBMIT, {"findings": call.arguments["findings"]}, ids,
                                               duration_seconds=monotonic() - started))
                        status = "completed"
                        notify("tool_completed", tool=trace_name, status="completed")
                        break
                    if tools_used >= max_tools:
                        break
                    tools_used += 1
                    if call.name not in permissions:
                        raise ValueError("This specialist is not permitted to use that tool.")
                    args, safe_args = _validated_arguments(call, request)
                    try:
                        result = getattr(tools, call.name)(*args)
                        if (structured_scope and request.depth == "full_feature_audit" and call.name == "inspect_availability"
                                and result.finding and result.finding.category not in ("observations_available", "actual_vintage_verified")
                                and not store.has_earlier_review(args[0])):
                            review = tools.find_earlier_periods(args[0])
                            result = replace(result, evidence_ids=tuple(dict.fromkeys(result.evidence_ids + review.evidence_ids)),
                                             details={**result.details, "earlier_period_review": review.details})
                    except (OSError, ValueError, KeyError, ArithmeticError):
                        raise ValueError("The tool could not validate or retrieve the requested evidence.") from None
                    trace.append(ToolTrace(call.name, safe_args, result.evidence_ids, duration_seconds=monotonic() - started))
                    payload = {"evidence_ids": result.evidence_ids, "details": result.details}
                    if result.finding:
                        finding = result.finding
                        payload["finding"] = {"risk_status": finding.risk_status, "category": finding.category,
                                              "explanation": finding.explanation}
                        primary = result.details.get("primary_evidence_id")
                        if (not required_tool or call.name == required_tool) and store.has_finding(primary):
                            candidate = {"evidence_id": primary, "risk_status": finding.risk_status}
                            candidates[primary] = candidate
                            payload["submission_candidate"] = candidate
                    replies.append((call, json_data(payload)))
                    notify("tool_completed", tool=trace_name, status="completed")
                    notify("evidence_collected", tool=trace_name, evidence_ids=result.evidence_ids)
                except (ValueError, TypeError) as error:
                    message = str(error) if isinstance(error, ValueError) else "Invalid tool argument structure."
                    trace.append(ToolTrace(trace_name, safe_args, error=message, duration_seconds=monotonic() - started))
                    errors.append(message)
                    notify("tool_completed", tool=trace_name, status="rejected")
                    corrections += 1
                    if corrections > correction_budget:
                        status = "validation_failed"
                        break
                    replies.append((call, {"error": message, "submission_candidates": json_data(tuple(candidates.values()))}))
            if status in ("completed", "validation_failed"):
                break
            if len(replies) != len(turn.calls):
                break
            feedback = tuple(replies)
        if status == "budget_exhausted":
            errors.append("The specialist reached its tool or model round budget before a valid submission.")
    except ModelError as error:
        status = "model_error"
        errors.append(str(error))
    finally:
        if session is not None and hasattr(session, "close"):
            session.close()
    return SpecialistAgentResult(name, backend.model, status, calls, tuple(trace), usage or None,
                                 findings, store.records(), tuple(errors))


@dataclass(frozen=True, slots=True)
class ToolReply:
    payload: dict
    arguments: dict
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LoopResult:
    value: object
    status: str
    calls: int
    traces: tuple[ToolTrace, ...]
    usage: dict[str, int] | None
    errors: tuple[str, ...]
    failure_kind: str | None = None


def bounded_loop(backend, instructions, context, declarations, execute, submit, *,
                 terminal, max_rounds, max_tools, corrections, deadline, on_event=None, record_turns=False):
    """Run explicit function calling using validated application callbacks."""
    trace, errors, usage = [], [], {}
    calls = used = invalid = 0
    state, value, session, feedback = "budget_exhausted", None, None, ()
    names = {tool["name"] for tool in declarations}
    notify = on_event or (lambda *_args, **_kwargs: None)
    transient_retry = False
    failure_kind = None
    try:
        if monotonic() < deadline:
            session = backend.start(instructions, context, declarations)
        for _ in range(max_rounds):
            if session is None or monotonic() >= deadline:
                break
            calls += 1
            started = monotonic()
            try:
                turn = session.next_turn(feedback)
            except ModelError as error:
                failure_kind = error.category
                if record_turns:
                    notify("model_turn", duration_seconds=monotonic() - started, remaining_seconds=max(0, deadline - started),
                           failure_kind=failure_kind)
                if error.retryable and not transient_retry:
                    transient_retry = True
                    errors.append(f"{error} One bounded provider retry was requested.")
                    notify("provider_retry")
                    feedback = ()
                    continue
                raise
            if record_turns:
                notify("model_turn", duration_seconds=monotonic() - started, remaining_seconds=max(0, deadline - started),
                       finish_reason=turn.finish_reason, token_usage=turn.usage,
                       functions=[call.name if call.name in names else "unrecognized_tool" for call in turn.calls])
            for key, count in (turn.usage or {}).items():
                usage[key] = usage.get(key, 0) + count
            if not turn.calls:
                reason = turn.finish_reason or "unknown"
                failure_kind = "max_tokens" if reason == "MAX_TOKENS" else "invalid_structured_output"
                errors.append(f"The model returned no function call (finish reason: {reason}).")
                invalid += 1
                if reason == "MAX_TOKENS" and invalid <= corrections:
                    feedback = ()
                    continue
                state = "invalid_response"
                break
            replies = []
            for call in turn.calls:
                if monotonic() >= deadline:
                    break
                started = monotonic()
                name = call.name if call.name in names else "unrecognized_tool"
                notify("tool_started", tool=name)
                try:
                    if name == terminal:
                        if len(turn.calls) != 1:
                            raise ValueError("Submit the final result in a standalone function call.")
                        value, reply = submit(call.arguments)
                        trace.append(ToolTrace(name, reply.arguments, reply.evidence_ids,
                                               duration_seconds=monotonic() - started))
                        state = "completed"
                        notify("tool_completed", tool=name, status="completed")
                        break
                    if used >= max_tools:
                        break
                    used += 1
                    if name not in names or not isinstance(call.arguments, dict):
                        raise ValueError("Unknown tool or invalid arguments.")
                    reply = execute(name, call.arguments)
                    trace.append(ToolTrace(name, reply.arguments, reply.evidence_ids,
                                           duration_seconds=monotonic() - started))
                    replies.append((call, json_data(reply.payload)))
                    notify("tool_completed", tool=name, status="completed")
                    if reply.evidence_ids:
                        notify("evidence_collected", tool=name, evidence_ids=reply.evidence_ids)
                except ValueError as error:
                    message = str(error)
                    failure_kind = ("evidence_reference" if "finding key" in message or "candidate key" in message or
                                    "same feature" in message or "matching availability" in message else "validation_failure")
                    invalid += 1
                    errors.append(message)
                    notify("tool_completed", tool=name, status="rejected",
                           **({"failure_kind": failure_kind, "validation_message": message} if record_turns else {}))
                    trace.append(ToolTrace(name, {}, error=message, duration_seconds=monotonic() - started))
                    if invalid > corrections:
                        state = "validation_failed"
                        break
                    replies.append((call, {"error": message}))
            if state in ("completed", "validation_failed") or len(replies) != len(turn.calls):
                break
            feedback = tuple(replies)
        if state == "budget_exhausted":
            failure_kind = "investigation_deadline" if monotonic() >= deadline else failure_kind or "round_or_tool_budget"
            errors.append("The investigation exhausted its round, tool, or duration budget.")
    except ModelError as error:
        state = "model_error"
        failure_kind = error.category
        errors.append(str(error))
    finally:
        if session is not None and hasattr(session, "close"):
            session.close()
    return LoopResult(value, state, calls, tuple(trace), usage or None, tuple(errors), None if state == "completed" else failure_kind)


def run_historical_specialist(backend, client, request, schedule, role, *, deadline, max_rounds=7,
                              max_tools=6, correction_budget=2, on_event=None, **_):
    from app.audit.historical_tools import investigate_schedule
    from app.audit.schemas import HistoricalAgentResult

    name = "Availability Auditor" if role == "availability" else "Revision Auditor"
    notify = on_event or (lambda *_args, **_kwargs: None)
    instructions = (f"You are the ChronoGuard {name}. Investigate the validated native historical schedule with the "
                    "deterministic batch tool. Review summary counts and submit its issued evidence ID. The tool preserves "
                    "each cutoff, series, original units, and unexamined rows. Do not invent evidence or risk labels.")
    saved = None
    store = None
    evidence_id = None

    def execute(tool, args):
        nonlocal saved, store, evidence_id
        if args or tool != "investigate_schedule":
            raise ValueError("Use the authorized schedule without altering its parameters.")
        if saved is None:
            # Leave a bounded interval for the specialist and Lead to submit the partial report.
            saved, store = investigate_schedule(client, request, schedule, role, max(monotonic(), deadline - 8), notify)
            evidence_id = next((row.evidence_id for row in store.records()), None)
        return ToolReply({"batch_evidence_id": evidence_id, "requested": len(schedule), "examined": len(saved["rows"]),
                          "unexamined_count": len(saved["unexamined"]), "issues": saved["issues"],
                          "features": {index: row["statistics"] for index, row in saved["summaries"].items()}},
                         {}, (evidence_id,) if evidence_id else ())

    def submit(args):
        if not isinstance(args, dict) or args != {"batch_evidence_id": evidence_id or "no_observations"} or saved is None:
            raise ValueError("Submit the issued batch evidence ID, or no_observations for an empty batch.")
        return True, ToolReply({}, args, (evidence_id,) if evidence_id else ())

    declarations = (_declaration("investigate_schedule", "Execute the bounded historical investigation once.", {}),
                    _declaration("submit_historical", "Submit the returned batch evidence ID; use no_observations if null.",
                                 {"batch_evidence_id": {"type": "string"}}))
    loop = bounded_loop(backend, instructions, {"requested_pairs": len(schedule), "feature_indices":
                        sorted({row.feature_index for row in schedule})}, declarations, execute, submit,
                        terminal="submit_historical", max_rounds=max_rounds, max_tools=max_tools, corrections=correction_budget,
                        deadline=deadline, on_event=notify)
    saved = saved or {"rows": (), "unexamined": tuple(row.identity for row in schedule), "summaries": {}, "issues": ()}
    failed_rows = any(row["execution_failures"] for row in saved["rows"])
    status = ("completed" if loop.status == "completed" and monotonic() < deadline and not saved["unexamined"] and not failed_rows else
              "partially_completed" if saved["rows"] else "execution_failed")
    return HistoricalAgentResult(name, backend.model, status, loop.calls, loop.traces, loop.usage, (),
                                 store.records() if store else (), (*loop.errors, *saved["issues"]),
                                 saved["rows"], saved["summaries"], saved["unexamined"])
