"""Bounded single-process run lifecycle and replayable progress."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from time import monotonic
from uuid import uuid4
import json
import re

from app.audit.schemas import json_data

TERMINAL = {"completed", "partial", "clarification_required", "failed"}
EVENT_FIELDS = {
    "run_started": (),
    "scope_validated": ("dimensions", "mode", "structured"),
    "series_resolved": ("feature_index", "series_id"),
    "schedule_generated": ("pairs", "cutoffs"),
    "historical_query_plan_validated": ("cutoffs", "feature_cutoff_pairs", "estimated_http_requests", "maximum_http_requests", "accepted"),
    "specialists_dispatched": ("roles", "feature_indices", "parallel_requested", "follow_up"),
    "specialist_started": ("role", "invocation_id", "feature_indices", "started_at"),
    "specialist_finished": ("role", "invocation_id", "status", "evidence_ids", "duration_seconds"),
    "specialist_deadline": ("role",),
    "lead_review": ("roles", "evidence_ids"),
    "investigation_reused": ("roles", "feature_indices", "evidence_ids"),
    "tool_started": ("role", "invocation_id", "tool"),
    "tool_completed": ("role", "invocation_id", "tool", "status", "evidence_ids"),
    "historical_progress": ("role", "invocation_id", "completed", "requested", "schedule_identity"),
    "evidence_collected": ("role", "invocation_id", "tool", "evidence_ids"),
    "provider_retry": ("role", "invocation_id"),
    "run_finished": ("status",),
}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class Run:
    owner: str
    fingerprint: str
    id: str = field(default_factory=lambda: uuid4().hex)
    accepted_at: str = field(default_factory=timestamp)
    status: str = "accepted"
    started_at: str | None = None
    finished_at: str | None = None
    expiry: float = float("inf")
    error: str | None = None
    report: bytes | None = None
    events: deque = field(default_factory=lambda: deque(maxlen=256))
    sequence: int = 0
    conversation: object = None
    continued: bool = False

    def view(self):
        return {"run_id": self.id, "status": self.status, "accepted_at": self.accepted_at, "started_at": self.started_at,
                "finished_at": self.finished_at, "report_available": self.report is not None, "error": self.error}

    def publish(self, value):
        self.sequence += 1
        self.events.append((self.sequence, value))


class RunRejected(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class RunRegistry:
    def __init__(self, execute, *, concurrency=2, retention=900, capacity=24, starts_per_minute=6, max_report_bytes=3 * 1024 * 1024):
        self.execute, self.retention, self.capacity = execute, retention, capacity
        self.concurrency, self.starts_per_minute, self.max_report_bytes = concurrency, starts_per_minute, max_report_bytes
        self.runs, self.keys = {}, {}
        self.starts = deque()
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="audit")

    def _expire(self):
        now = monotonic()
        for key, run in list(self.keys.items()):
            if run.expiry <= now:
                self.keys.pop(key)
                self.runs.pop(run.id, None)
        while self.starts and self.starts[0] <= now - 60:
            self.starts.popleft()

    def prune(self):
        with self.lock:
            self._expire()

    def submit(self, owner, key, payload, request, *, conversation=None):
        fingerprint = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.lock:
            self._expire()
            pending = self.keys.get((owner, key))
            if pending:
                if pending.fingerprint != fingerprint:
                    raise RunRejected(409, "idempotency_conflict", "Use a new idempotency key for a different request.")
                return pending.view()
            if sum(run.status not in TERMINAL for run in self.runs.values()) >= self.concurrency or len(self.runs) >= self.capacity:
                raise RunRejected(503, "audit_capacity", "Audit capacity is temporarily full. Try again later.")
            if len(self.starts) >= self.starts_per_minute:
                raise RunRejected(429, "audit_rate_limit", "The audit start rate limit has been reached. Try again later.")
            if conversation and conversation.previous_run_id:
                parent = self.runs.get(conversation.previous_run_id)
                if not parent or parent.owner != owner or parent.conversation is None:
                    raise RunRejected(404, "run_not_found", "This conversation is unavailable for the current session.")
                if parent.continued or parent.status not in TERMINAL:
                    raise RunRejected(409, "continuation_unavailable", "This turn is already continued or still active.")
                conversation.resume(parent.conversation, parent.status)
            run = Run(owner, fingerprint, conversation=conversation)
            if conversation and conversation.previous_run_id:
                parent.continued = True
            self.runs[run.id] = self.keys[owner, key] = run
            self.starts.append(monotonic())
            self.pool.submit(self._execute, run, request)
            return run.view()

    def _execute(self, run, request):
        with self.lock:
            run.status, run.started_at = "running", timestamp()

        def progress(entry):
            event = entry.get("event")
            if event not in EVENT_FIELDS:
                return
            clean = {"event": event, "at": json_data(entry["at"])}
            clean.update({key: json_data(entry[key]) for key in EVENT_FIELDS[event] if key in entry})
            safe = json.dumps(clean, allow_nan=False, separators=(",", ":"))
            if len(safe) <= 8192:
                with self.lock:
                    run.publish(clean)

        report = None
        error = None
        try:
            payload = self.execute(request, progress)
            status = {"completed": "completed", "partially_completed": "partial",
                      "clarification_required": "clarification_required",
                      "insufficient_evidence": "partial"}.get(payload["status"], "failed")
            if status in ("failed", "partial", "clarification_required"):
                notes = " ".join(item for item in payload.get("limitations", ()) if isinstance(item, str))
                validation = payload.get("configuration", {}).get("validation_status")
                model_failure = next((row["failure_kind"] for row in payload.get("execution", {}).get("agent_executions", ())
                                      if row["role"] == "model_impact" and row.get("failure_kind")), None)
                with self.lock:
                    model_deadline = any(value["event"] == "specialist_deadline" and value.get("role") == "model_impact"
                                         for _, value in run.events)
                if model_failure or model_deadline:
                    payload["execution_issue_role"] = "model_impact"
                    payload["execution_issue"] = model_failure or "investigation_deadline"
                elif re.search(r"Vertex AI HTTP 504\b|\bDEADLINE_EXCEEDED\b|Vertex AI request timed out", notes):
                    payload["execution_issue"] = "provider_timeout"
                elif validation == "api_failure" or re.search(r"FRED (?:client could not|.*could not be retrieved|.*request failed)", notes, re.I):
                    payload["execution_issue"] = "data_retrieval"
                elif payload["status"] == "insufficient_evidence":
                    payload["execution_issue"] = "insufficient_evidence"
                elif status == "clarification_required":
                    payload["execution_issue"] = "scope_validation"
            report = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
            if len(report) > self.max_report_bytes:
                raise ValueError("Report exceeds delivery limit.")
        except Exception:
            status, error, report = "failed", "The investigation could not return a report.", None
        with self.lock:
            run.status, run.finished_at, run.report, run.error = status, timestamp(), report, error
            run.expiry = monotonic() + self.retention
            run.publish({"event": "report_available" if report else "run_failed", "at": run.finished_at,
                         "status": status, "report_available": report is not None})

    def lookup(self, owner, run_id):
        if not owner:
            raise RunRejected(401, "session_required", "The workspace session is no longer available.")
        with self.lock:
            self._expire()
            run = self.runs.get(run_id)
            if not run or run.owner != owner:
                raise RunRejected(404, "run_not_found", "This investigation is unavailable for the current session.")
            return run

    def view(self, run):
        with self.lock:
            return run.view()

    def replay(self, run, after):
        with self.lock:
            return [event for event in run.events if event[0] > after], run.status in TERMINAL
