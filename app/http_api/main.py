"""FastAPI delivery layer for ChronoGuard."""

import asyncio
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
from hmac import compare_digest, digest
import json
import os
from pathlib import Path
from secrets import token_hex
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Path as PathParameter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from app import backend
from app.audit.schemas import json_data
from app.audit.validation import HistoricalGate
from app.data.fred_client import FredClient, FredError, HistoricalArchiveUnavailable, InvalidSeriesError, RateLimitError
from app.data.forecast_schedule import HistoricalBudget, historical_today
from app.modeling.metric_engine import DEFAULT_MAX_ROWS
from app.http_api.contracts import AuditInput, ConversationInput, DateText, EvaluationInput, ModelInput, RunView
from app.http_api.conversations import ResearchTurn, execute_conversation
from app.http_api.middleware import BoundedAPI
from app.http_api.runs import RunRegistry, RunRejected
from app.http_api.services import InvalidAudit, SavedExperiments, execute_audit, parse_date, validate_request

API = "/api/v1"
SESSION_COOKIE = "chronoguard_session"
BODY_BYTES = 4 * 1024 * 1024
SeriesPath = Annotated[str, PathParameter(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]
RunPath = Annotated[str, PathParameter(pattern=r"^[a-f0-9]{32}$")]
PageLimit = Annotated[int, Query(ge=1, le=100)]
PageOffset = Annotated[int, Query(ge=0, le=10000)]


def error(status, code, message, fields=()):
    return JSONResponse({"error": {"code": code, "message": message, "fields": list(fields)}}, status_code=status,
                        headers={"Retry-After": "15"} if status in (429, 503) else None)


def configured(name, default, maximum):
    value = int(os.environ.get(name, str(default)))
    if not 1 <= value <= maximum:
        raise ValueError(f"Invalid {name}.")
    return value


class FredReads:
    def __init__(self, factory, limit):
        self.factory, self.limit = factory, limit
        self.slots = BoundedSemaphore(4)
        self.lock, self.starts, self.cache = Lock(), deque(), OrderedDict()

    def run(self, key, call):
        now = monotonic()
        with self.lock:
            cached = self.cache.get(key)
            if cached and cached[0] > now:
                self.cache.move_to_end(key)
                return {**cached[1], "fred_http_requests": 0, "cached": True}
            while self.starts and self.starts[0] <= now - 60:
                self.starts.popleft()
            if len(self.starts) >= self.limit:
                raise RunRejected(429, "fred_read_rate_limit", "The data read rate limit has been reached. Try again later.")
            if not self.slots.acquire(blocking=False):
                raise RunRejected(503, "fred_read_capacity", "The data service is busy. Try again later.")
            self.starts.append(now)
        try:
            with self.factory() as client:
                client.request_gate = HistoricalGate(HistoricalBudget(24, 22), monotonic() + 22)
                result = json_data(call(client))
                requests = client.request_count
            healthy = result.get("status") != "api_failure" and not result.get("issues") and (
                result.get("vintage_coverage") or {}).get("status") != "api_failure"
            if healthy:
                with self.lock:
                    self.cache[key] = (monotonic() + 60, result)
                    self.cache.move_to_end(key)
                    if len(self.cache) > 128:
                        self.cache.popitem(last=False)
            if result.get("status") == "api_failure":
                raise RunRejected(502, "fred_unavailable", "The FRED service could not complete the request.")
            return {**result, "fred_http_requests": requests, "cached": False}
        finally:
            self.slots.release()


def create_app(*, fred_factory=None, audit_executor=None, conversation_executor=None, static_directory=None,
               concurrency=None, retention=None):
    fred_factory = fred_factory or (lambda: FredClient(timeout=5))
    structured = audit_executor or execute_audit
    conversational = conversation_executor or (lambda turn, publish: execute_conversation(turn, publish, client_factory=fred_factory))

    def execute(work, publish):
        return conversational(work, publish) if isinstance(work, ResearchTurn) else structured(work, publish)

    registry = RunRegistry(execute,
                           concurrency=concurrency or configured("CHRONOGUARD_AUDIT_CONCURRENCY", 2, 8),
                           retention=retention or configured("CHRONOGUARD_RUN_TTL", 900, 3600),
                           starts_per_minute=configured("CHRONOGUARD_AUDITS_PER_MINUTE", 6, 30))
    fred = FredReads(fred_factory, configured("CHRONOGUARD_FRED_READS_PER_MINUTE", 30, 120))
    streams = BoundedSemaphore(32)
    signing_key = bytes.fromhex(token_hex(32))
    experiments = SavedExperiments()

    @asynccontextmanager
    async def lifespan(_application):
        async def prune_runs():
            while True:
                await asyncio.sleep(10)
                registry.prune()

        cleanup = asyncio.create_task(prune_runs())
        try:
            yield
        finally:
            cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup
            registry.pool.shutdown(wait=False, cancel_futures=False)

    api = FastAPI(title="ChronoGuard API", version="1.0.0", lifespan=lifespan)
    api.add_middleware(BoundedAPI, maximum_bytes=BODY_BYTES)

    def sign(session_id):
        return digest(signing_key, session_id.encode(), sha256).hex()

    def session_id(request):
        token = request.cookies.get(SESSION_COOKIE, "")
        value, separator, signature = token.partition(".")
        if separator and len(value) == 32 and len(signature) == 64 and value.isascii() and signature.isascii() and compare_digest(signature, sign(value)):
            return value
        return None

    def owner(request):
        return session_id(request) or ""

    @api.exception_handler(RunRejected)
    async def run_error(_request, failure):
        return error(failure.status, failure.code, failure.message)

    @api.exception_handler(InvalidAudit)
    async def audit_error(_request, failure):
        return error(422, "invalid_audit", failure.message, [{"field": failure.field, "message": failure.message}])

    @api.exception_handler(RequestValidationError)
    async def request_error(_request, failure):
        fields = [{"field": ".".join(str(part) for part in item["loc"] if part != "body"),
                   "message": "Required field." if item["type"] == "missing" else "Invalid value or unsupported field."}
                  for item in failure.errors()[:25]]
        return error(422, "invalid_request", "Check the request fields and supported limits.", fields)

    @api.exception_handler(HTTPException)
    async def http_error(_request, failure):
        return error(failure.status_code, "http_error", "The requested API resource or method is unavailable.")

    @api.exception_handler(InvalidSeriesError)
    async def series_error(_request, _failure):
        return error(404, "unsupported_indicator", "The FRED series could not be resolved.")

    @api.exception_handler(RateLimitError)
    async def fred_rate_error(_request, _failure):
        return error(429, "fred_rate_limit", "FRED temporarily limited requests. Try again later.")

    @api.exception_handler(FredError)
    async def fred_error(_request, _failure):
        return error(502, "fred_unavailable", "The FRED service could not complete the request.")

    @api.exception_handler(ValueError)
    async def value_error(_request, _failure):
        return error(422, "invalid_request", "Check the parameters and supported limits.")

    @api.exception_handler(Exception)
    async def unknown_error(_request, _failure):
        return error(500, "service_failure", "The workspace service could not complete the request.")

    @api.get(API + "/health")
    def health():
        return {"status": "operational", "external_services": "not_checked"}

    @api.get(API + "/capabilities")
    def capabilities():
        metrics = backend.list_metric_catalog()
        return json_data({
            "investigation_modes": ["full_model_risk", "feature_risk", "standalone_model_evaluation"],
            "risk_dimensions": ["availability", "revision"], "prediction_tasks": backend.list_prediction_tasks(),
            "model_configurations": len(backend.list_model_catalog()), "registered_metrics": len(metrics),
            "computable_metrics": sum(row["implementation_status"] == "computable" for row in metrics),
            "evaluation_modes": ["evaluation_plan", "provided_predictions", "predefined_experiment"],
            "remediation": backend.inspect_remediation_capabilities(),
            "limits": {"audit_features": 5, "schedule_cutoffs": 60, "schedule_offset_days": 60,
                       "historical_fred_requests": 120, "schedule_frequencies": ["monthly", "quarterly"],
                       "prediction_outputs": 3, "prediction_rows_per_output": DEFAULT_MAX_ROWS,
                       "body_bytes": BODY_BYTES, "audit_concurrency": registry.concurrency,
                       "retention_seconds": registry.retention, "audit_starts_per_minute": registry.starts_per_minute,
                       "fred_reads_per_minute": fred.limit, "event_streams": 32, "events_per_run": 256},
        })

    @api.post(API + "/session")
    def session(request: Request):
        result = JSONResponse({"status": "ready"})
        if not session_id(request):
            value = token_hex(16)
            result.set_cookie(SESSION_COOKIE, value + "." + sign(value), httponly=True, samesite="strict",
                              secure=request.url.scheme == "https" or os.environ.get("CHRONOGUARD_SECURE_COOKIE") == "1",
                              path=API, max_age=86400)
        return result

    @api.get(API + "/indicators/catalog")
    def catalog():
        def curated(client):
            result = backend.list_indicator_catalog(client)
            return {**result, "status": "verified" if not result["issues"] else "partial"}
        return fred.run(("catalog",), curated)

    @api.get(API + "/indicators/search")
    def search(q: Annotated[str, Query(min_length=1, max_length=120)], limit: Annotated[int, Query(ge=1, le=25)] = 10,
               offset: Annotated[int, Query(ge=0, le=1000)] = 0, exact: bool = False):
        query = q.strip()
        if not query:
            raise InvalidAudit("q", "Enter a keyword or series ID.")
        return fred.run(("search", query, limit, offset, exact),
                        lambda client: backend.search_indicators(client, query, limit=limit, offset=offset, explicit=exact))

    @api.get(API + "/indicators/{series_id}")
    def indicator(series_id: SeriesPath):
        result = fred.run(("metadata", series_id), lambda client: backend.get_indicator_coverage(client, series_id))
        if result["status"] == "unsupported_indicator":
            raise InvalidSeriesError("Unsupported series.")
        return result

    @api.get(API + "/indicators/{series_id}/observations")
    def observations(series_id: SeriesPath, start: DateText, end: DateText, as_of: DateText | None = None,
                     limit: PageLimit = 50, offset: PageOffset = 0):
        try:
            lower, upper = parse_date(start), parse_date(end)
            vintage = parse_date(as_of) if as_of else None
        except ValueError:
            raise InvalidAudit("start,end,as_of", "Enter valid YYYY-MM-DD dates.") from None
        if not 0 <= (upper - lower).days < 366 or vintage and vintage > historical_today():
            raise InvalidAudit("start,end,as_of", "Use an ordered observation window of at most 366 days and a historical as-of date.")

        def retrieve(client):
            try:
                batch = client.get_as_of_observations(series_id, lower, upper, vintage) if vintage else client.get_latest_observations(series_id, lower, upper)
            except HistoricalArchiveUnavailable:
                return {"status": "archive_unavailable", "series_id": series_id, "requested_as_of": vintage,
                        "observations": [], "next_offset": None, "total": None}
            rows = batch.observations
            return {"status": "verified" if rows else "no_observations", "series_id": series_id,
                    "requested_as_of": vintage, "frequency": batch.metadata.frequency, "units": batch.metadata.units,
                    "retrieval": batch.retrieval, "observations": rows[offset:offset + limit], "total": len(rows),
                    "next_offset": offset + limit if offset + limit < len(rows) else None}

        return fred.run(("observation", series_id, start, end, as_of, limit, offset), retrieve)

    @api.get(API + "/indicators/{series_id}/vintages")
    def vintages(series_id: SeriesPath, limit: PageLimit = 50, offset: PageOffset = 0):
        def retrieve(client):
            try:
                batch = client.get_vintage_dates(series_id)
            except HistoricalArchiveUnavailable:
                return {"status": "archive_unavailable", "series_id": series_id, "dates": [], "next_offset": None}
            return {"status": "verified" if batch.dates else "archive_unavailable", "series_id": batch.series_id,
                    "dates": batch.dates[offset:offset + limit], "total": len(batch.dates),
                    "next_offset": offset + limit if offset + limit < len(batch.dates) else None, "retrieval": batch.retrieval,
                    "historical_availability": "not_assessed"}
        return fred.run(("vintages", series_id, limit, offset), retrieve)

    @api.get(API + "/models/tasks")
    def tasks():
        return {"tasks": backend.list_prediction_tasks()}

    @api.get(API + "/models/catalog")
    def models(prediction_task: Annotated[str | None, Query(max_length=40)] = None):
        return {"models": backend.list_model_catalog(prediction_task)}

    @api.get(API + "/metrics/catalog")
    def metrics():
        return {"metrics": backend.list_metric_catalog()}

    @api.get(API + "/metrics/applicable")
    def applicable(model: Annotated[ModelInput, Query()]):
        return {"metrics": backend.get_applicable_metrics(model.model_dump(exclude_none=True))}

    @api.post(API + "/evaluation/validate")
    def validate_evaluation(body: EvaluationInput):
        payload = body.model_dump(exclude_none=True)
        return backend.validate_evaluation_configuration(payload["model_specification"], payload.get("evaluation_configuration"))

    @api.post(API + "/audits", status_code=202, response_model=RunView)
    def submit(request: Request, body: AuditInput, idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9_-]{16,80}$")]):
        if not owner(request):
            raise RunRejected(401, "session_required", "Open a workspace session before submitting an investigation.")
        payload = body.model_dump(exclude_none=True)
        return registry.submit(owner(request), idempotency_key, payload, validate_request(payload))

    @api.post(API + "/audits/conversation", status_code=202, response_model=RunView)
    def conversation(request: Request, body: ConversationInput,
                     idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9_-]{16,80}$")]):
        if not owner(request):
            raise RunRejected(401, "session_required", "Open a workspace session before submitting an investigation.")
        payload = body.model_dump(exclude_none=True)
        if body.retry and not body.previous_run_id:
            raise InvalidAudit("previous_run_id", "A retry requires the failed investigation ID.")
        turn = ResearchTurn(body.message, body.previous_run_id, body.prediction_outputs, retry=body.retry)
        return registry.submit(owner(request), idempotency_key, {"conversation": payload}, turn, conversation=turn)

    @api.get(API + "/audits/{run_id}", response_model=RunView)
    def audit(run_id: RunPath, request: Request):
        return registry.view(registry.lookup(owner(request), run_id))

    @api.get(API + "/audits/{run_id}/report")
    def report(run_id: RunPath, request: Request):
        run = registry.lookup(owner(request), run_id)
        if run.report is None:
            raise RunRejected(409, "report_unavailable", "This investigation has no retrievable report.")
        return Response(run.report, media_type="application/json")

    @api.get(API + "/audits/{run_id}/events")
    async def events(run_id: RunPath, request: Request, after: Annotated[int, Query(ge=0)] = 0,
                     last_event_id: Annotated[str | None, Header(pattern=r"^[0-9]{1,12}$")] = None):
        run = registry.lookup(owner(request), run_id)
        if not streams.acquire(blocking=False):
            raise RunRejected(503, "event_capacity", "The event service is busy. Reconnect shortly.")

        async def event_stream():
            cursor = max(after, int(last_event_id or 0))
            heartbeat = monotonic()
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    batch, done = registry.replay(run, cursor)
                    for cursor, entry in batch:
                        yield f"id: {cursor}\ndata: {json.dumps(entry, separators=(',', ':'))}\n\n"
                    if done:
                        return
                    if monotonic() - heartbeat >= 10:
                        yield ": heartbeat\n\n"
                        heartbeat = monotonic()
                    await asyncio.sleep(0.15)
            finally:
                streams.release()

        return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @api.get(API + "/experiments/{section}")
    def experiment(section: Literal["overview", "historical", "remediation", "out-of-time", "provenance"]):
        try:
            saved = experiments.read()
        except (OSError, ValueError, KeyError, ArithmeticError):
            saved = None
        if saved is None:
            raise RunRejected(503, "experiment_unavailable", "The frozen experiment could not be verified.")
        return saved[section]

    @api.api_route("/api/{unused:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"], include_in_schema=False)
    def unknown_api(unused: str):
        return error(404, "unknown_endpoint", "The requested API resource is unavailable.")

    static = Path(static_directory or Path(__file__).resolve().parents[2] / "frontend" / "dist")
    if (static / "index.html").is_file():
        api.mount("/assets", StaticFiles(directory=static / "assets"), name="frontend-assets")

        @api.get("/chronoguard.svg", include_in_schema=False)
        def logo():
            return FileResponse(static / "chronoguard.svg")

        @api.get("/{remaining:path}", include_in_schema=False)
        def spa(remaining: str):
            if remaining.strip("/") not in {"", "audit", "data", "models", "experiments", "methodology"}:
                return FileResponse(static / "index.html", status_code=404)
            return FileResponse(static / "index.html")

    return api


app = create_app()
