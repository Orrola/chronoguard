"""Natural-language scope validation and model-driven ChronoGuard routing."""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from time import monotonic

from app.agents.context import AuditPlan, ExecutionBudget, LeadRequest, RunContext
from app.agents.model_impact_agent import ImpactRequest, TOPICS
from app.audit.remediation_schema import RemediationRequest
from app.agents.orchestrator import Orchestrator
from app.agents.report import AuditReport, QUESTIONS, build_report
from app.agents.runtime import ToolReply, _declaration, bounded_loop
from app.audit.evidence import EvidenceStore
from app.audit.schemas import AuditRequest, FeatureAuditSpec, HistoricalAgentResult, ToolTrace, json_data
from app.audit.tools import DEMO_ROOT
from app.audit.task_contract import TaskContract, assess_delivery
from app.audit.validation import validate_audit_request
from app.data.dataset_builder import FEATURES, LAST_CUTOFF, forecast_cutoffs, quarter_end, quarter_start
from app.data.forecast_schedule import HistoricalBudget
from app.data.fred_client import FredClient, FredError


DIMENSIONS = ("availability", "revision", "model_impact")
CANONICAL = {"gdp_growth": "A191RL1Q225SBEA", "cpi_index": "CPIAUCSL", "unemployment": "UNRATE",
             "federal_funds": "FEDFUNDS", "treasury_yield": "GS10"}
DATE_PATTERN = r"\b(?:\d{4}-\d\d-\d\d|(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4})\b"
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
GEOGRAPHY = r"\b(united states|u\.s\.|usa|canada|united kingdom|japan|germany|china|euro area|eurozone|france|india)\b"
INSTRUCTIONS = """You are the ChronoGuard Lead Agent. Call set_scope to propose the actual intent and use only source-anchored dates,
values, and vintage declarations. Use YYYY-MM-DD dates, mapping a named quarterly observation to its quarter-start date.
Proposed requests never establish actual usage. A request without a historical cutoff can end in clarification; avoid needless tools.
If needs_historical_clarification is true, use submit_report to ask for the missing details before investigating.
Use the exact clarification_fields listed in the context. Use usage_hint to keep conditional or negated usage proposed.
For a saved demo request, use demo mode and local artifacts; FRED series metadata resolution is unnecessary.
The canonical U.S. GDP growth series is A191RL1Q225SBEA. It is appropriate for unqualified 'real GDP growth' in this U.S.
demo context. Unqualified 'GDP' is ambiguous. Validate resolved custom series with get_series_metadata. Search if a concept is unknown;
clarify if materially different matches remain. Never equate a CPI level with a rate of inflation or nominal GDP with real GDP growth.
Select availability for publication timing, revision for version exposure, and run_parallel_audit when both are requested.
Use the requested_dimensions_hint as a scope constraint when present. A question about a reported vintage's validity
requires revision verification alone unless publication availability is explicitly requested. Submit after collecting
evidence that addresses the requested dimensions; a follow-up must resolve a remaining ambiguity. Proposed usage
remaining unknown after a successful specialist result is expected and is not a reason to repeat the investigation.
For a full demo select demo mode, all three dimensions, and the saved default cutoff when none is given. Review A/B before requesting
model impact. Only request saved model impact for the predefined experiment or an explicit separate demo reference.
Use optional targeted follow-ups when evidence warrants them. Finish with a standalone submit_report. Cite actual evidence IDs returned
by tools. The application populates the report; do not produce numerical claims or free-text conclusions in the final tool call.
One overall demo impact investigation includes both comparison pairs and feature revision exposure. Once specialists
return completed coverage, cite a primary finding ID per role and submit. The application retains supporting evidence.
"""


@dataclass(frozen=True, slots=True)
class LeadResult:
    report: AuditReport
    context: RunContext
    model: str
    llm_calls: int
    tool_calls: tuple[ToolTrace, ...]
    token_usage: dict[str, int] | None


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if str(parsed) == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise ValueError("Dates must be valid YYYY-MM-DD calendar dates.")


def _mentions(text):
    dates = set()
    for match in re.finditer(DATE_PATTERN, text, re.IGNORECASE):
        raw = match.group()
        try:
            if re.match(r"\d", raw):
                dates.add(_date(raw))
            else:
                month, day, year = raw.replace(",", "").lower().split()
                dates.add(date(int(year), MONTHS[month], int(day)))
        except ValueError:
            continue
    return dates


def _quarter_mentions(text):
    return {date(int(year), 3 * int(number) - 2, 1)
            for number, year in re.findall(r"\bQ([1-4])\s*(\d{4})\b", text, re.IGNORECASE)} | {
        date(int(year), 3 * int(number) - 2, 1) for year, number in
        re.findall(r"\b(\d{4})\s*Q([1-4])\b", text, re.IGNORECASE)}


def _reported_usage(text):
    if re.search(r"\b(?:proposed|hypothetical)\s+use\b|\b(?:i|we)\s+(?:did not|didn't|never)\s+use\b", text, re.IGNORECASE):
        return False
    for sentence in re.split(r"[!?;]|\.(?=\s+[A-Z])", text):
        match = re.search(r"\b(?:I|we|my model|our model)\s+(?:(?:actually|have)\s+)?(?:used|relied on|consumed)\b",
                          sentence, re.IGNORECASE)
        if match and not re.search(r"\b(?:if|hypothetically|suppose|assuming|imagine|would have)\b",
                                   sentence[:match.start()], re.IGNORECASE):
            return True
    return False


def _demo_requested(text):
    demo = r"\b(?:demo|predefined|saved experiment|chronoguard experiment)\b"
    return any(re.search(demo, sentence, re.IGNORECASE) and not re.search(
        rf"\b(?:not|never|exclude|without)\b[^.!?;]{{0,65}}{demo}", sentence, re.IGNORECASE)
        for sentence in re.split(r"[!?;]|\.(?=\s+[A-Z])", text))


def _scope_questions(request):
    if request.audit:
        return ()
    text = request.text
    if "model_impact" in _required(text, request.dimensions) and not _demo_requested(text) and re.search(
            r"\b(?:private|proprietary|my model|my forecasting model)\b", text, re.IGNORECASE):
        return ("impact_scope",)
    if (re.search(r"\bgdp\b", text, re.IGNORECASE) and re.search(r"\bnot (?:yet )?(?:chosen|decided)\b", text, re.IGNORECASE)
            and re.search(r"\b(?:nominal|real|growth)\b", text, re.IGNORECASE)):
        return ("economic_measurement", "series_selection")
    if (re.search(r"\bCPIAUCSL\b", text, re.IGNORECASE) and re.search(r"\b(?:published|as the)\b[^?]{0,35}\binflation rate\b",
            text, re.IGNORECASE) and re.search(r"\b(?:clarify|index rather than a rate)\b", text, re.IGNORECASE)):
        return ("economic_measurement", "series_selection")
    if not _demo_requested(text) and not _mentions(text):
        return ("forecast_cutoff", "economic_measurement", "observation_period")
    return ()


def _concept(text):
    text = text.lower().replace("_", " ")
    if re.search(r"\bnominal\b", text) and re.search(r"\bgdp\b|gross domestic product", text):
        return "nominal_gdp"
    if ("real" in text and re.search(r"\bgdp\b|gross domestic product", text)
            and re.search(r"growth|percent change|growth rate", text)):
        return "gdp_growth"
    if "unemployment" in text:
        return "unemployment"
    if "federal funds" in text or "fed funds" in text:
        return "federal_funds"
    if re.search(r"10[- ]year", text) and re.search(r"treasury|yield", text):
        return "treasury_yield"
    if "inflation" in text:
        return "inflation_rate"
    if "consumer price index" in text or re.search(r"\bcpi\b", text):
        return "cpi_index"
    return ""


def _scope_match(raw, spec, metadata):
    concept = _concept(spec.name) or _concept(raw)
    title, units = metadata.title.lower(), metadata.units.lower()
    checks = {
        "gdp_growth": "real gross domestic product" in title and "percent change" in units,
        "nominal_gdp": "gross domestic product" in title and "real gross" not in title and "dollars" in units,
        "cpi_index": "consumer price index" in title and "index" in units,
        "inflation_rate": "inflation" in title and "percent" in units and "expectation" not in title,
        "unemployment": "unemployment rate" in title and "percent" in units,
        "federal_funds": "federal funds" in title and "rate" in title and "percent" in units,
        "treasury_yield": "10-year" in title and "treasury" in title and "percent" in units,
    }
    if not concept and re.search(r"\bgdp\b", spec.name, re.IGNORECASE):
        return False
    if concept and not checks[concept]:
        return False
    original_concept = _concept(raw)
    if original_concept and concept and original_concept != concept and re.search(r"\b(?:or|and)\b", raw, re.IGNORECASE) is None:
        return False
    geography = re.search(GEOGRAPHY, raw, re.IGNORECASE)
    if geography:
        country = geography.group().lower()
        domestic = country in ("united states", "u.s.", "usa")
        if not (country in title or domestic and (metadata.series_id in CANONICAL.values() or "u.s." in title)):
            return False
    elif concept in CANONICAL and metadata.series_id != CANONICAL[concept] and re.search(rf"\b{re.escape(metadata.series_id)}\b", raw, re.IGNORECASE) is None:
        return False
    frequency = re.search(r"\b(daily|weekly|monthly|quarterly|annual)\b", raw, re.IGNORECASE)
    if frequency and not metadata.frequency.lower().startswith(frequency.group().lower()):
        return False
    if re.search(r"\bnot seasonally adjusted\b|\bunadjusted\b", raw, re.IGNORECASE):
        if not metadata.seasonal_adjustment.lower().startswith("not "):
            return False
    elif re.search(r"\bseasonally adjusted\b", raw, re.IGNORECASE) and metadata.seasonal_adjustment.lower().startswith("not "):
        return False
    if re.search(r"\bindex (?:level|points)\b", raw, re.IGNORECASE) and "index" not in units:
        return False
    if not concept:
        words = set(re.findall(r"[a-z]{3,}", spec.name.lower())) - {"fred", "series", "the"}
        if not words or not words <= set(re.findall(r"[a-z]{3,}", f"{title} {units}")):
            return bool(re.search(rf"\b{re.escape(metadata.series_id)}\b", raw, re.IGNORECASE))
    return True


def _required(text, structured):
    if structured:
        return set(structured)
    patterns = {"availability": r"\b(?:publication|available|availability|publish(?:ed)?)\b",
                "revision": r"\b(?:revisions?|vintage)\b", "model_impact": r"\b(?:performance|model impact|backtest)\b"}
    return {key for key, pattern in patterns.items() if re.search(pattern, text, re.IGNORECASE)}


def _parse_scope(args, ctx):
    if not isinstance(args, dict) or set(args) - {"mode", "cutoff", "dimensions", "features", "impact_topic", "impact_cutoffs"}:
        raise ValueError("Invalid audit scope fields.")
    text, structured = ctx.request.text, ctx.request.audit
    mode = args.get("mode")
    dimensions = args.get("dimensions")
    if (mode not in ("custom", "demo") or not isinstance(dimensions, list) or any(item not in DIMENSIONS for item in dimensions)
            or len(set(dimensions)) != len(dimensions)):
        raise ValueError("Specify valid audit dimensions and custom or demo mode.")
    required = _required(text, ctx.request.dimensions)
    demo_intent = _demo_requested(text)
    full_demo = demo_intent and bool(re.search(r"\b(?:full|complete)\b", text, re.IGNORECASE))
    if full_demo:
        required = set(DIMENSIONS)
    if required and set(dimensions) != required:
        raise ValueError(f"The requested dimensions are {', '.join(sorted(required))}. Keep the scope to those dimensions.")
    if mode == "demo" and not demo_intent and not (structured and all(spec.demo_version for spec in structured.features)):
        raise ValueError("The request does not authorize substituting the predefined demo.")
    scope_dates = _mentions(text)
    cutoff = _date(args["cutoff"]) if args.get("cutoff") else None
    if structured:
        if cutoff is not None and cutoff != structured.forecast_cutoff:
            raise ValueError("The model cannot change the structured forecast cutoff.")
        cutoff = structured.forecast_cutoff
    elif cutoff is not None and cutoff not in scope_dates and not (mode == "demo" and not scope_dates and cutoff == LAST_CUTOFF):
        raise ValueError("The forecast cutoff must come from the request. Omit it for the demo default.")
    elif cutoff is not None:
        anchors = set()
        for pattern in (rf"(?:forecast(?:\s+cutoff)?\s+(?:made\s+)?on|available\s+on|cutoff(?:\s+of)?)\s+({DATE_PATTERN})",
                        rf"({DATE_PATTERN})\s+forecast cutoff"):
            for match in re.finditer(pattern, text, re.IGNORECASE):
                anchors.update(_mentions(match.group(1)))
        if anchors and cutoff not in anchors:
            raise ValueError("A vintage date cannot replace the explicitly stated forecast cutoff.")
    impact_topic = args.get("impact_topic", "overall")
    impact_days = tuple(_date(value) for value in args.get("impact_cutoffs", ()))
    if impact_topic not in TOPICS or any(day not in scope_dates for day in impact_days):
        raise ValueError("The model-impact topic or evaluation dates are not valid for this request.")
    if full_demo and impact_topic != "overall":
        raise ValueError("A complete demo needs a comparison of all three saved model variants.")
    ImpactRequest(impact_topic, cutoffs=impact_days)
    reference = mode == "custom" and "model_impact" in dimensions and demo_intent
    if structured:
        features = structured.features
        if re.search(r"\b(?:hypothetical|proposed use|did not use|never used)\b", text, re.IGNORECASE) and not _reported_usage(text) and any(
                spec.actual_values or spec.actual_vintage for spec in features):
            raise ValueError("The structured usage conflicts with the hypothetical or negated request.")
        if any(bool(spec.demo_version) != (mode == "demo") for spec in features):
            raise ValueError("Structured custom inputs and saved demo features must be requested separately.")
    elif mode == "demo":
        wants_features = bool(set(dimensions) & {"availability", "revision"})
        if wants_features and cutoff is None:
            cutoff = LAST_CUTOFF
        if wants_features and cutoff not in forecast_cutoffs():
            raise ValueError("The requested demo forecast cutoff has no saved feature provenance.")
        features = tuple(FeatureAuditSpec(item.name, demo_version="point_in_time") for item in FEATURES) if wants_features else ()
    else:
        payload = args.get("features", [])
        if not isinstance(payload, list) or len(payload) > 5:
            raise ValueError("Supply a maximum of five custom features.")
        features = tuple(_parse_feature(item, text, ctx) for item in payload)
        if len({(item.name, item.series_id, item.observation_start, item.observation_end) for item in features}) != len(features):
            raise ValueError("Custom feature identities must be distinct.")
        if len(features) == 1 and _reported_usage(text):
            if re.search(r"\bvintage\b", text, re.IGNORECASE) and not features[0].actual_vintage:
                raise ValueError("Preserve the explicitly reported vintage in the audit scope.")
            if re.search(r"\bvalue of\s+[+-]?\d", text, re.IGNORECASE) and not features[0].actual_values:
                raise ValueError("Preserve the explicitly reported observation value in the audit scope.")
    return AuditPlan(mode, cutoff, tuple(dimensions), features, impact_topic, impact_days, reference)


def _parse_feature(item, text, ctx):
    keys = {"name", "series_id", "observation_start", "observation_end", "actual_vintage", "actual_values"}
    if not isinstance(item, dict) or set(item) - keys or not isinstance(item.get("name"), str):
        raise ValueError("Invalid feature scope fields.")
    name = item["name"].strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .(),%_/-]{0,95}", name):
        raise ValueError("Provide a short economic feature name.")
    if not (set(re.findall(r"[a-z]{3,}", name.lower())) & set(re.findall(r"[a-z]{3,}", text.lower()))):
        raise ValueError("The feature name must be grounded in the request.")
    start = _date(item["observation_start"]) if item.get("observation_start") else None
    end = _date(item["observation_end"]) if item.get("observation_end") else start
    user_days, user_quarters = _mentions(text), _quarter_mentions(text)
    if any(day and day not in user_days | user_quarters for day in (start, end)):
        raise ValueError("The observation dates must come from the requested date or named quarter.")
    labelled_dates = set().union(*(_mentions(match.group(1)) for match in re.finditer(
        rf"\bobservation(?: dates?| start)?(?: on| of| from)?\s*:?\s*({DATE_PATTERN})", text, re.IGNORECASE)))
    named_quarter = len(user_quarters) == 1 and not re.search(r"\b(?:through|between|range)\b", text, re.IGNORECASE)
    if start and ((labelled_dates and start not in labelled_dates) or
                  (named_quarter and not labelled_dates and start not in user_quarters)):
        raise ValueError("Use the stated observation date or quarter label, not the forecast cutoff or vintage date.")
    series = item.get("series_id") or None
    if series:
        if not isinstance(series, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", series):
            raise ValueError("Invalid proposed FRED series ID.")
        concept = _concept(name) or _concept(text)
        if not (series in ctx.candidates or series == CANONICAL.get(concept) or
                re.search(rf"(?<![\w]){re.escape(series)}(?![\w])", text, re.IGNORECASE)):
            raise ValueError("The proposed series must come from the request, verified search options, or the canonical U.S. demo mapping.")
    vintage = _date(item["actual_vintage"]) if item.get("actual_vintage") else None
    raw_values = item.get("actual_values", [])
    if not isinstance(raw_values, list) or len(raw_values) > 366:
        raise ValueError("Invalid list of reported values.")
    if vintage or raw_values:
        if not _reported_usage(text):
            raise ValueError("Proposed or hypothetical values cannot be treated as actual usage.")
        vintage_contexts = [text[max(0, match.start() - 27):match.end() + 27]
                            for match in re.finditer(r"\bvintage\b", text, re.IGNORECASE)]
        if vintage and not any(vintage in _mentions(fragment) for fragment in vintage_contexts):
            raise ValueError("A reported actual vintage must be explicitly present in the request.")
    values = []
    for value in raw_values:
        try:
            day, number = _date(value["date"]), Decimal(value["value"])
        except (TypeError, KeyError, ValueError, InvalidOperation):
            raise ValueError("Invalid reported observation value or date.") from None
        raw_number = str(value["value"])
        if (not number.is_finite() or len(raw_number) > 30 or
                not re.search(rf"(?<![\d.]){re.escape(raw_number)}(?![\d.])", text)):
            raise ValueError("Reported numeric values must be explicitly present in the request.")
        values.append((day, number))
    if series and start:
        return FeatureAuditSpec(name, series, start, end, tuple(values), vintage)
    if values or vintage:
        raise ValueError("Actual usage also requires a resolved series and observation dates.")
    return FeatureAuditSpec(name)


def _schema(kind, **kwargs):
    return {"type": kind, **kwargs}


def _declarations(dimension_hint=(), *, mode_hint=None, needs_historical_clarification=False):
    string = _schema("string")
    indices = _schema("array", items=_schema("integer", minimum=0, maximum=4), minItems=1, maxItems=5)
    features = _schema("array", maxItems=5, items=_schema("object", required=["name"], additionalProperties=False,
        properties={**dict.fromkeys(("name", "series_id", "observation_start", "observation_end", "actual_vintage"), string),
                    "actual_values": _schema("array", items=_schema("object", required=["date", "value"],
                        properties={"date": string, "value": string}))}))
    scope = _declaration("set_scope", "Extract and validate the requested investigation. Optional fields may be omitted.", {
        "mode": _schema("string", enum=["custom", "demo"]), "cutoff": string,
        "dimensions": _schema("array", items=_schema("string", enum=list(DIMENSIONS))), "features": features,
        "impact_topic": _schema("string", enum=list(TOPICS)), "impact_cutoffs": _schema("array", items=string, maxItems=3)})
    scope["parameters_json_schema"]["required"] = ["mode", "dimensions"]
    if mode_hint:
        scope["parameters_json_schema"]["properties"]["mode"]["enum"] = [mode_hint]
    declarations = (scope, _declaration("search_series", "Search public FRED economic series metadata.", {"query": string}),
            _declaration("get_series_metadata", "Validate the proposed series for a feature index.", {"feature_index": _schema("integer")}),
            *(_declaration(f"run_{name}", description, {"feature_indices": indices, "focus": _schema("string", enum=list(focus))})
              for name, description, focus in (
                ("availability_auditor", "Delegate publication availability.", ("general", "publication_timing", "earlier_period")),
                ("revision_auditor", "Delegate historical revisions and supplied vintage verification.", ("general", "revision_history", "reported_usage")),
                ("parallel_audit", "Run Availability and Revision Auditors concurrently for a combined request.", ("general",)))),
            _declaration("run_model_impact_analyst", "Delegate the authorized model evaluation or saved experiment.",
                         {"topic": _schema("string", enum=list(TOPICS))}),
            _declaration("submit_report", "Submit validated evidence or request clarification.", {
                "evidence_ids": _schema("array", items=string, maxItems=100),
                "clarification_fields": _schema("array", items=_schema("string", enum=list(QUESTIONS)), maxItems=7)}))
    if needs_historical_clarification:
        return tuple(tool for tool in declarations if tool["name"] == "submit_report")
    excluded = {"search_series", "get_series_metadata"} if mode_hint == "demo" else set()
    if dimension_hint:
        for role, name in (("availability", "run_availability_auditor"), ("revision", "run_revision_auditor"),
                           ("model_impact", "run_model_impact_analyst")):
            if role not in dimension_hint:
                excluded.add(name)
        if not {"availability", "revision"} <= set(dimension_hint):
            excluded.add("run_parallel_audit")
    return tuple(tool for tool in declarations if tool["name"] not in excluded)


def _metadata_json(row):
    return {"series_id": row.series_id, "title": row.title, "units": row.units,
            "frequency": row.frequency, "seasonal_adjustment": row.seasonal_adjustment}


def _safe_user_text(text):
    text = re.sub(r"https?://\S+", "[URL omitted]", text)
    text = re.sub(r"(?i)\b(?:api[_ -]?key|authorization|token|secret|password)\s*[:=]\s*\S+", "[credential omitted]", text)
    return re.sub(r"\b[A-Za-z0-9]{32,}\b", "[long identifier omitted]", text)


def run_audit(request: LeadRequest | str, backend, *, client_factory=None, budget=ExecutionBudget(),
              agents=None, demo_root=DEMO_ROOT, on_progress=None, historical_budget=HistoricalBudget(),
              route_validated=False) -> LeadResult:
    """Run a bounded Lead investigation using natural language and optional structured inputs."""
    if isinstance(request, str) and len(request) <= 2400 and re.search(
            r"\b(?:model d|(?:saved|predefined|chronoguard)\s+(?:pit\s+)?remediation)\b", request, re.IGNORECASE
    ) and not re.search(r"\b(?:my|our|customer|private|custom|proprietary)\s+model\b", request, re.IGNORECASE):
        topics = tuple(name for pattern, name in ((r"risk.aware|weights", "risk_weights"), (r"out.of.time|2026", "out_of_time"),
                                                  (r"ablation|feature selection", "feature_selection"))
                       if re.search(pattern, request, re.IGNORECASE)) or ("experiment",)
        full_demo = _demo_requested(request) and re.search(r"\b(?:full|complete)\b", request, re.IGNORECASE)
        dates = _mentions(request)
        valid_cutoffs = set(forecast_cutoffs())
        if full_demo and (not dates or len(dates) == 1 and dates <= valid_cutoffs):
            cutoff = next(iter(dates), LAST_CUTOFF)
            features = tuple(FeatureAuditSpec(item.name, demo_version="point_in_time") for item in FEATURES)
            request = AuditRequest(cutoff, features, mode="demo", dimensions=DIMENSIONS,
                                   remediation=RemediationRequest(True, True, topics))
        elif not (full_demo or _required(request, ()) & {"availability", "revision"} and dates):
            # The saved experiment has a fixed sample selected by the structured interface.
            request = AuditRequest(None, (), mode="demo", dimensions=("model_impact",),
                                   remediation=RemediationRequest(False, True, topics))
    if isinstance(request, AuditRequest):
        request = LeadRequest(request.instructions or "Audit the validated structured request.", request, request.dimensions)
    request = LeadRequest(request) if isinstance(request, str) else request
    if not isinstance(request, LeadRequest) or not isinstance(request.text, str) or not 0 < len(request.text.strip()) <= 2400:
        raise ValueError("Provide an audit request of at most 2,400 characters.")
    if any(dimension not in DIMENSIONS for dimension in request.dimensions) or len(set(request.dimensions)) != len(request.dimensions):
        raise ValueError("Structured audit dimensions are invalid.")
    if client_factory is None:
        client_factory = lambda: FredClient(timeout=8)
    ctx = RunContext(request, budget, on_progress=on_progress)
    ctx.task_contract = request.task_contract or (TaskContract.for_audit(request.audit) if request.audit and request.audit.dimensions else None)

    def finalize(**kwargs):
        report = build_report(ctx, **kwargs)
        if ctx.task_contract:
            delivery = assess_delivery(ctx.task_contract, report, ctx.progress)
            if ctx.status == "completed" and (delivery["unresolved"] or not delivery["evidence_validated"]):
                ctx.status = "partially_completed" if delivery["delivered"] or report.evidence_ids else "insufficient_evidence"
            if (ctx.status == "execution_failed" and report.evidence_ids and delivery["evidence_validated"]
                    and delivery["delivered"].keys() & {"evaluation_plan", "evaluation_results"}):
                ctx.status = "partially_completed"
            report = replace(report, status=ctx.status, task_contract=delivery)
        ctx.emit("run_finished", status=ctx.status)
        return report
    ctx.emit("run_started", run_id=ctx.run_id)
    authoritative = request.audit is not None and bool(request.audit.mode or request.audit.dimensions or request.audit.schedule)
    if authoritative:
        if request.audit.schedule:
            ctx.deadline = min(ctx.deadline, monotonic() + historical_budget.deadline_seconds)
        structured_request = request.audit
        if request.text not in (structured_request.instructions, "Audit the validated structured request."):
            structured_request = replace(structured_request, instructions=" ".join(value for value in
                                         (structured_request.instructions, request.text) if value))
        ctx.validation = validate_audit_request(structured_request, client_factory, historical_budget=historical_budget,
                                                deadline=ctx.deadline)
        validated = ctx.validation
        ctx.lead_api_requests += validated.http_requests
        ctx.resolved.update(validated.metadata)
        if validated.query_plan:
            ctx.emit("schedule_generated", pairs=len(validated.schedule), cutoffs=validated.query_plan["cutoffs"])
            ctx.emit("historical_query_plan_validated", **validated.query_plan)
        if validated.status != "verified":
            ctx.errors.extend(validated.issues)
            ctx.status = "execution_failed" if validated.status == "api_failure" else "clarification_required"
            ctx.finished_at = datetime.now(timezone.utc)
            return LeadResult(finalize(), ctx, backend.model, 0, (), None)
        topic = "overall"
        if (structured_request.remediation and structured_request.remediation.inspect_predefined_remediation
                and structured_request.dimensions == ("model_impact",) and structured_request.evaluation_configuration is None):
            topic = "remediation"
        elif (structured_request.dimensions == ("model_impact",) and
                structured_request.selected_evaluation_mode not in ("evaluation_plan", "provided_predictions") and
                structured_request.evaluation_configuration is None):
            text = structured_request.instructions.lower()
            topic = ("reliability" if re.search(r"\breliability\b|training.label", text) else
                     "coefficients" if "coefficient" in text else "predictions" if "prediction" in text else
                     "publication_lag" if "publication lag" in text else "revision" if "revision" in text else "overall")
        impact_cutoffs = tuple(sorted(_mentions(structured_request.instructions))) if topic == "predictions" else ()
        ctx.plan = AuditPlan(validated.mode, structured_request.forecast_cutoff, structured_request.dimensions,
                             structured_request.features, topic, impact_cutoffs, granularity=structured_request.granularity,
                             depth=structured_request.depth, evaluation_mode=structured_request.selected_evaluation_mode)
        for index, metadata in ctx.resolved.items():
            ctx.emit("series_resolved", feature_index=index, series_id=metadata.series_id)
        ctx.emit("scope_validated", mode=ctx.plan.mode, dimensions=ctx.plan.dimensions, structured=True)
    orchestrator = Orchestrator(ctx, backend, client_factory, agents=agents, demo_root=demo_root)
    lead_evidence = EvidenceStore()

    def record_metadata(metadata, feature=-1):
        retrieval = metadata.retrieval
        record = lead_evidence.add(feature_index=feature, series_id=metadata.series_id, observation_dates=(),
                                  forecast_cutoff=ctx.plan.cutoff if ctx.plan else None, observed_values=(),
                                  units=metadata.units, realtime_intervals=(), source=retrieval.source_endpoint,
                                  retrieved_at=retrieval.retrieved_at, query_mode="series_resolution",
                                  limitations=("Series metadata identifies a measurement, without establishing availability.",),
                                  details=_metadata_json(metadata))
        ctx.evidence[record.evidence_id] = record
        ctx.attribution[record.evidence_id] = "Lead Agent"
        return record.evidence_id

    def execute(name, args):
        ctx.count_tool()
        if name == "set_scope":
            if authoritative:
                raise ValueError("The structured scope is already validated and cannot be changed.")
            if ctx.routes:
                raise ValueError("Audit scope is locked after delegation.")
            ctx.plan = _parse_scope(args, ctx)
            ctx.resolved.clear()
            plan = ctx.plan
            brief = {"mode": plan.mode, "forecast_cutoff": plan.cutoff, "dimensions": plan.dimensions,
                     "demo_reference_only": plan.reference_only, "impact_topic": plan.impact_topic,
                     "features": [{"index": index, "name": spec.name, "proposed_series_id": spec.series_id,
                                   "dates": (spec.observation_start, spec.observation_end),
                                   "usage": "reported" if spec.actual_vintage or spec.actual_values else "proposed"}
                                  for index, spec in enumerate(plan.features)]}
            ctx.emit("scope_validated", mode=plan.mode, dimensions=plan.dimensions)
            return ToolReply(brief, json_data(brief))
        if name in ("search_series", "get_series_metadata"):
            if name == "search_series":
                query = args.get("query")
                if (set(args) != {"query"} or not isinstance(query, str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .(),%_/-]{0,95}", query) or _safe_user_text(query) != query):
                    raise ValueError("Supply a short economic search phrase.")
                if not _mentions(request.text) and not request.audit:
                    raise ValueError("Clarify the historical cutoff before searching for custom series.")
            else:
                index = args.get("feature_index")
                if (set(args) != {"feature_index"} or type(index) is not int or ctx.plan is None or ctx.plan.mode != "custom"
                        or not 0 <= index < len(ctx.plan.features) or not ctx.plan.features[index].series_id):
                    raise ValueError("Validate a proposed custom feature and series identity first.")
            try:
                with client_factory() as fred:
                    try:
                        if name == "search_series":
                            candidates = fred.search_series(query, limit=5)
                            ctx.candidates.update((row.series_id, row) for row in candidates)
                            ids = tuple(record_metadata(row) for row in candidates)
                            return ToolReply({"candidates": [_metadata_json(row) for row in candidates], "evidence_ids": ids},
                                             {"query": query}, ids)
                        spec = ctx.plan.features[index]
                        row = fred.get_series_metadata(spec.series_id)
                    finally:
                        ctx.lead_api_requests += fred.request_count
            except FredError:
                raise ValueError("FRED series metadata could not be retrieved.") from None
            key = record_metadata(row, index)
            ctx.candidates[row.series_id] = row
            matched = row.series_id == spec.series_id and _scope_match(request.text, spec, row)
            explicitly_named = re.search(rf"(?<!\w){re.escape(spec.series_id)}(?!\w)", request.text, re.IGNORECASE)
            if not explicitly_named and not request.audit:
                matched = matched and not any(other.series_id != row.series_id and _scope_match(request.text, spec, other)
                                              for other in ctx.candidates.values())
            if matched:
                ctx.resolved[index] = row
            else:
                ctx.resolved.pop(index, None)
            return ToolReply({"matches_requested_measurement": matched, "evidence_id": key, **_metadata_json(row)}, {"feature_index": index}, (key,))
        if name == "run_model_impact_analyst":
            if set(args) != {"topic"} or args["topic"] not in TOPICS:
                raise ValueError("Select a supported model-impact topic.")
            summary, ids = orchestrator.invoke(("model_impact",), impact_topic=args["topic"])
            return ToolReply(summary, args, ids)
        roles = {"run_availability_auditor": ("availability",), "run_revision_auditor": ("revision",),
                 "run_parallel_audit": ("availability", "revision")}
        if set(args) != {"feature_indices", "focus"} or not isinstance(args["feature_indices"], list) or not isinstance(args["focus"], str):
            raise ValueError("Specialist delegation requires feature indices and a permitted focus.")
        summary, ids = orchestrator.invoke(roles[name], tuple(args["feature_indices"]), args["focus"])
        return ToolReply(summary, args, ids)

    def submit(args):
        ctx.count_tool()
        if not isinstance(args, dict) or set(args) != {"evidence_ids", "clarification_fields"}:
            raise ValueError("Submit only evidence IDs and structured clarification fields.")
        ids, fields = args["evidence_ids"], args["clarification_fields"]
        if (not isinstance(ids, list) or any(not isinstance(key, str) or key not in ctx.evidence for key in ids)
                or not isinstance(fields, list) or any(not isinstance(item, str) or item not in QUESTIONS for item in fields)):
            raise ValueError("The submission contains fabricated evidence or unknown clarification fields.")
        plan = ctx.plan
        missing = _missing(ctx)
        if fields and not set(fields) <= missing:
            raise ValueError("Clarify only missing or unsupported parts of the request.")
        covered = {(item.role, index) for item in ctx.specialists if item.result.status == "completed"
                   for index in item.feature_indices or (-1,)}
        attempted = {(role, index) for route in ctx.routes for role in route["roles"] for index in route["feature_indices"] or (-1,)}
        expected = {(role, index) for role in plan.dimensions for index in
                    ((-1,) if role == "model_impact" else tuple(range(len(plan.features))))} if plan else set()
        callable_scope = {(role, index) for role, index in expected if (
            role == "model_impact" and (plan.mode == "demo" or plan.reference_only or plan.evaluation_mode) or role != "model_impact" and
            (plan.cutoff or plan.granularity == "historical_schedule") and (plan.mode == "demo" or index in ctx.resolved))}
        if not fields and missing:
            raise ValueError("Use structured clarification or resolve the missing request information.")
        if callable_scope - attempted:
            raise ValueError("Complete the callable audit dimensions before submitting the report.")
        supported_roles = {item.role for item in ctx.specialists if item.result.findings or
                           (isinstance(item.result, HistoricalAgentResult) and item.result.rows)}
        cited_roles = {item.role for item in ctx.specialists if any(key in ids for finding in item.result.findings
                                                                  for key in finding.evidence_ids) or
                       isinstance(item.result, HistoricalAgentResult) and any(key in ids for item_row in item.result.rows
                                                                               for key in item_row["evidence_ids"])}
        if supported_roles - cited_roles:
            raise ValueError("Reference evidence from each completed specialist role.")
        if fields:
            status = "partially_completed" if covered else "clarification_required"
            if "impact_scope" in fields:
                ctx.errors.append("Quantitative impact is available only for the saved ChronoGuard experiment; a private model is outside scope.")
        elif covered < expected:
            status = "partially_completed" if covered or any(isinstance(item.result, HistoricalAgentResult) and item.result.rows
                                                               for item in ctx.specialists) else "execution_failed"
        elif any(isinstance(item.result, HistoricalAgentResult) and item.result.rows for item in ctx.specialists):
            status = "completed"
        elif all(not item.result.findings or all(getattr(finding, "risk_status", None) == "INSUFFICIENT_EVIDENCE"
                 and finding.category not in ("observations_available", "explicit_missing_value", "no_sampled_difference")
                 for finding in item.result.findings) for item in ctx.specialists):
            status = "insufficient_evidence"
        else:
            status = "completed"
        return (status, tuple(ids), tuple(dict.fromkeys(fields))), ToolReply({}, args, tuple(ids))

    if route_validated:
        if not authoritative:
            raise ValueError("Deterministic routing requires a validated structured scope.")
        roles = tuple(role for role in ("availability", "revision") if role in ctx.plan.dimensions)
        routes = {("availability", "revision"): "run_parallel_audit", ("availability",): "run_availability_auditor",
                  ("revision",): "run_revision_auditor"}
        steps = [(routes[roles], {"feature_indices": list(range(len(ctx.plan.features))), "focus": "general"})] if roles else []
        if "model_impact" in ctx.plan.dimensions:
            steps.append(("run_model_impact_analyst", {"topic": ctx.plan.impact_topic}))
        evidence = []
        try:
            for name, arguments in steps:
                ctx.emit("tool_started", role="lead", tool=name)
                reply = execute(name, arguments)
                evidence.extend(reply.evidence_ids)
                ctx.emit("tool_completed", role="lead", tool=name, status="completed", evidence_ids=reply.evidence_ids)
            (ctx.status, selected, _), _ = submit({"evidence_ids": list(dict.fromkeys(evidence)), "clarification_fields": []})
        except ValueError:
            ctx.errors.append("The validated investigation did not finish every requested route within its execution limits.")
            ctx.status = "partially_completed" if evidence else "execution_failed"
            selected = tuple(dict.fromkeys(evidence))
        ctx.finished_at = datetime.now(timezone.utc)
        return LeadResult(finalize(evidence_ids=selected), ctx, backend.model, 0, (), None)

    model = backend.with_deadline(ctx.deadline) if hasattr(backend, "with_deadline") else backend
    hint = _required(request.text, request.dimensions)
    saved_demo = _demo_requested(request.text)
    full_demo = saved_demo and bool(re.search(r"\b(?:full|complete)\b", request.text, re.IGNORECASE))
    if full_demo:
        hint = set(DIMENSIONS)
    mode_hint = ("demo" if all(spec.demo_version for spec in request.audit.features) else "custom") if request.audit else None
    if mode_hint is None and full_demo:
        mode_hint = "demo"
    elif mode_hint is None and not saved_demo:
        mode_hint = "custom"
    questions = _scope_questions(request)
    needs_clarification = bool(questions)
    structured = ({"forecast_cutoff": request.audit.forecast_cutoff, "features": [{"name": _safe_user_text(spec.name),
                   "series_id": _safe_user_text(spec.series_id) if spec.series_id else None,
                   "observation_start": spec.observation_start, "observation_end": spec.observation_end,
                   "reported_vintage": spec.actual_vintage, "has_reported_values": bool(spec.actual_values),
                   "demo_version": spec.demo_version} for spec in request.audit.features]} if request.audit else None)
    context = json_data({"user_request": _safe_user_text(request.text), "structured_audit": structured,
                         "structured_dimensions": request.dimensions,
                         "requested_dimensions_hint": sorted(hint),
                         "usage_hint": "reported" if _reported_usage(request.text) else "proposed_or_unspecified",
                         "clarification_fields": questions,
                         "permitted_mode_hint": mode_hint, "needs_historical_clarification": needs_clarification,
                         "demo_default_cutoff": LAST_CUTOFF, "supported_impact_topics": tuple(TOPICS)})
    declarations = _declarations(hint, mode_hint=mode_hint, needs_historical_clarification=needs_clarification)
    if authoritative:
        declarations = tuple(tool for tool in _declarations(ctx.plan.dimensions, mode_hint=ctx.plan.mode)
                             if tool["name"] not in ("set_scope", "search_series", "get_series_metadata"))
        context.update({"authoritative_scope_already_validated": True, "needs_historical_clarification": False,
                        "clarification_fields": [],
                        "requested_dimensions_hint": ctx.plan.dimensions, "mode": ctx.plan.mode,
                        "granularity": ctx.plan.granularity, "depth": ctx.plan.depth,
                        "authorized_impact_topic": ctx.plan.impact_topic,
                        "feature_indices": list(range(len(ctx.plan.features))),
                        "schedule_query_plan": ctx.validation.query_plan})
        if ctx.plan.evaluation_mode:
            context["authorized_evaluation_mode"] = ctx.plan.evaluation_mode
        if ctx.validation.request.remediation:
            context["remediation_requested"] = True
    def lead_event(event, **fields):
        if fields.get("tool") != "submit_report":
            ctx.emit(event, role="lead", **fields)

    instructions = INSTRUCTIONS + ("\nThis structured scope is already validated. Do not call set_scope or infer dates and usage from prose. "
                                   "Call only the requested specialist routes, with the given feature indices and authorized topic. "
                                   "A historical schedule uses the same specialist routing tools; accept their batch evidence IDs." if authoritative else "")
    if authoritative and ctx.validation.request.remediation:
        instructions += (" For remediation, delegate only the authorized model-impact topic when model impact is requested. "
                         "Finish the requested feature audits before delegating remediation. "
                         "Do not promise performance gains or infer model training.")
    loop = bounded_loop(model, instructions, context, declarations, execute, submit, terminal="submit_report",
                        max_rounds=budget.lead_rounds, max_tools=budget.total_tools, corrections=budget.corrections,
                        deadline=ctx.deadline, on_event=lead_event)
    ctx.errors.extend(loop.errors)
    if loop.value and monotonic() < ctx.deadline:
        ctx.status, selected, questions = loop.value
    else:
        ctx.status = "partially_completed" if any(item.result.findings or isinstance(item.result, HistoricalAgentResult)
                                                  and item.result.rows for item in ctx.specialists) else "execution_failed"
        selected, questions = (), ()
        if monotonic() >= ctx.deadline:
            ctx.errors.append("The run deadline elapsed before a valid report could be finalized.")
    ctx.finished_at = datetime.now(timezone.utc)
    report = finalize(evidence_ids=selected, clarification=questions, lead_usage=loop.usage)
    return LeadResult(report, ctx, model.model, loop.calls, loop.traces, loop.usage)


def _missing(ctx):
    plan = ctx.plan
    if ctx.validation and ctx.validation.status == "verified":
        return set()
    if plan is None:
        questions = _scope_questions(ctx.request)
        if questions:
            return set(questions) | ({"series_selection", "audit_dimension"} if "forecast_cutoff" in questions else set())
        if ctx.request.audit or _mentions(ctx.request.text) or _required(ctx.request.text, ctx.request.dimensions):
            return {"audit_dimension", "series_selection"} if not ctx.request.audit else set()
        return {"forecast_cutoff", "observation_period", "economic_measurement", "audit_dimension", "series_selection"}
    missing = set()
    if not plan.dimensions:
        missing.add("audit_dimension")
    if set(plan.dimensions) & {"availability", "revision"} or not plan.dimensions and plan.mode == "custom":
        if not plan.cutoff:
            missing.add("forecast_cutoff")
        if not plan.features or any(not spec.demo_version and not spec.observation_start for spec in plan.features):
            missing.add("observation_period")
        if plan.mode == "custom" and (not plan.features or len(ctx.resolved) != len(plan.features)):
            missing.update(("economic_measurement", "series_selection"))
    if "model_impact" in plan.dimensions and plan.mode != "demo" and not plan.reference_only:
        missing.add("impact_scope")
    return missing
