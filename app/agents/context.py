"""Run-scoped state, resource reservations, and specialist evidence merging."""

from collections import Counter
from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from time import monotonic
from functools import partial
from threading import RLock
from typing import Callable
from uuid import uuid4

from app.audit.schemas import AuditRequest, EvidenceRecord, FeatureAuditSpec, HistoricalAgentResult, SpecialistAgentResult
from app.audit.task_contract import TaskContract
from app.audit.risk_registry import RISK_BY_ROLE
from app.data.dataset_builder import FEATURES
from app.data.schemas import SeriesMetadata
from app.data.schemas import ObservationBatch
from app.data.fred_client import NetworkError


class VerifiedReads:
    """Share immutable successful batches for identical reads in a single run."""

    def __init__(self):
        self._lock = RLock()
        self._pending = {}

    def get(self, key, fetch, deadline):
        with self._lock:
            holder = self._pending.get(key)
            owner = holder is None
            if owner:
                holder = self._pending[key] = Future()
        if not owner:
            try:
                result = holder.result(timeout=max(0, deadline - monotonic()))
            except TimeoutError:
                raise NetworkError("The shared observation read exceeded the run deadline.") from None
            return result if result is not None else fetch()
        result = None
        try:
            result = fetch()
            return result
        finally:
            verified = result if isinstance(result, ObservationBatch) else None
            holder.set_result(verified)
            if verified is None:
                with self._lock:
                    self._pending.pop(key, None)


class ScopedFred:
    _READS = {"get_as_of_observations", "get_initial_releases", "get_latest_observations", "get_revision_history"}

    def __init__(self, client, cache, deadline):
        self.client, self.cache, self.deadline = client, cache, deadline

    def __getattr__(self, name):
        method = getattr(self.client, name)
        if name not in self._READS:
            return method

        def read(*args, **kwargs):
            key = name, args, tuple(sorted(kwargs.items()))
            return self.cache.get(key, partial(method, *args, **kwargs), self.deadline)

        return read


@dataclass(frozen=True, slots=True)
class LeadRequest:
    text: str
    audit: AuditRequest | None = None
    dimensions: tuple[str, ...] = ()
    task_contract: TaskContract | None = None


@dataclass(frozen=True, slots=True)
class AuditPlan:
    mode: str
    cutoff: date | None
    dimensions: tuple[str, ...]
    features: tuple[FeatureAuditSpec, ...]
    impact_topic: str = "overall"
    impact_cutoffs: tuple[date, ...] = ()
    reference_only: bool = False
    granularity: str = "single_cutoff"
    depth: str = "quick_check"
    evaluation_mode: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    lead_rounds: int = 15
    specialist_rounds: int = 7
    total_tools: int = 55
    tools_per_specialist: int = 6
    specialist_invocations: int = 5
    follow_ups: int = 2
    corrections: int = 3
    duration_seconds: float = 125

    def __post_init__(self):
        if (any(type(value) is not int or value < 0 for value in (self.lead_rounds, self.specialist_rounds,
                self.total_tools, self.tools_per_specialist, self.specialist_invocations, self.follow_ups, self.corrections))
                or not 0 < self.duration_seconds <= 600):
            raise ValueError("Invalid execution budget.")


@dataclass(frozen=True, slots=True)
class AgentExecution:
    invocation_id: str
    role: str
    feature_indices: tuple[int, ...]
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    api_requests: int
    result: object


@dataclass(slots=True)
class RunContext:
    request: LeadRequest
    budget: ExecutionBudget
    on_progress: Callable[[dict], None] | None = field(default=None, repr=False)
    run_id: str = field(default_factory=lambda: uuid4().hex)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    plan: AuditPlan | None = None
    resolved: dict[int, SeriesMetadata] = field(default_factory=dict)
    candidates: dict[str, SeriesMetadata] = field(default_factory=dict)
    specialists: list[AgentExecution] = field(default_factory=list)
    evidence: dict[str, EvidenceRecord] = field(default_factory=dict)
    attribution: dict[str, str] = field(default_factory=dict)
    routes: list[dict] = field(default_factory=list)
    progress: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    status: str = "running"
    lead_api_requests: int = 0
    tool_calls: int = 0
    reserved: int = 0
    invocations: int = 0
    follow_ups: int = 0
    deadline: float = field(init=False)
    finished_at: datetime | None = None
    validation: object = None
    task_contract: TaskContract | None = None
    reads: VerifiedReads = field(default_factory=VerifiedReads, repr=False)
    _event_lock: RLock = field(default_factory=RLock, repr=False)

    def __post_init__(self):
        self.deadline = monotonic() + self.budget.duration_seconds

    def emit(self, event: str, **payload):
        entry = {"event": event, "at": datetime.now(timezone.utc), **payload}
        with self._event_lock:
            self.progress.append(entry)
            if self.on_progress is not None:
                try:
                    self.on_progress(dict(entry))
                except Exception:
                    self.errors.append("The optional progress consumer failed and was disconnected.")
                    self.on_progress = None

    def count_tool(self):
        if self.tool_calls + self.reserved >= self.budget.total_tools or monotonic() >= self.deadline:
            raise ValueError("The run-level tool or duration budget is exhausted.")
        self.tool_calls += 1

    def reserve(self, count: int, follow_up: bool):
        reserve = count * self.specialist_reservation
        if (self.invocations + count > self.budget.specialist_invocations
                or self.tool_calls + self.reserved + reserve > self.budget.total_tools
                or follow_up and self.follow_ups >= self.budget.follow_ups or monotonic() >= self.deadline):
            raise ValueError("The run-level specialist, follow-up, tool, or duration budget is exhausted.")
        self.reserved += reserve
        self.invocations += count
        self.follow_ups += int(follow_up)

    @property
    def specialist_reservation(self):
        return self.budget.tools_per_specialist + self.budget.corrections + 1

    def merge(self, execution: AgentExecution, expected: tuple[FeatureAuditSpec, ...]):
        result = execution.result
        if isinstance(result, HistoricalAgentResult):
            schedule = {row.identity: row for row in self.validation.schedule if row.feature_index in execution.feature_indices}
            local_ids = set()
            for record in result.evidence:
                row = schedule.get(record.details.get("schedule_identity"))
                if (row is None or record.series_id != row.series_id or record.forecast_cutoff != row.forecast_cutoff
                        or record.feature_index != row.feature_index or record.evidence_id in self.evidence
                        or record.evidence_id in local_ids):
                    raise ValueError("Historical evidence does not match its delegated identity.")
                local_ids.add(record.evidence_id)
            examined = set()
            for item in result.rows:
                row = item["schedule"]
                if (schedule.get(row.identity) != row or row.identity in examined or not set(item["evidence_ids"]) <= local_ids
                        or item["risk"]["definition"].risk_id != RISK_BY_ROLE[execution.role]):
                    raise ValueError("Historical finding does not match its schedule, risk, or evidence.")
                examined.add(row.identity)
            if set(result.unexamined) != schedule.keys() - examined or any(
                    key not in local_ids for trace in result.tool_calls for key in trace.evidence_ids):
                raise ValueError("Historical tool coverage does not match the delegated schedule.")
            self.evidence.update((record.evidence_id, record) for record in result.evidence)
            self.attribution.update(dict.fromkeys(local_ids, execution.invocation_id))
            self.specialists.append(execution)
            return
        local = {}
        for record in result.evidence:
            if record.evidence_id in self.evidence or record.evidence_id in local:
                raise ValueError("Duplicate specialist evidence ID.")
            if execution.role == "model_impact":
                mode = self.plan.evaluation_mode if self.plan else None
                custom = mode in ("evaluation_plan", "provided_predictions")
                if (record.feature_index != -1 or record.query_mode != ("model_evaluation" if custom else "saved_experiment")
                        or custom and (record.details.get("evaluation_mode") != mode
                                       or record.details.get("controlled_experiment_verified")
                                       or record.details.get("applicable_risk_ids")
                                       or record.details.get("risk_to_model_pairs"))):
                    raise ValueError("Unscoped experiment evidence.")
                global_index = -1
            else:
                index = record.feature_index
                if type(index) is not int or not 0 <= index < len(expected) or record.forecast_cutoff != self.plan.cutoff:
                    raise ValueError("Specialist evidence does not match the delegated feature or cutoff.")
                spec = expected[index]
                series = spec.series_id or next((item.series_id for item in FEATURES if spec.demo_version and item.name == spec.name), None)
                if record.series_id != series:
                    raise ValueError("Specialist evidence series does not match the delegated feature.")
                global_index = execution.feature_indices[index]
            local[record.evidence_id] = replace(record, feature_index=global_index)
        covered = set()
        for finding in result.findings:
            if not finding.evidence_ids or any(key not in local for key in finding.evidence_ids):
                raise ValueError("Specialist finding refers to missing evidence.")
            identities = {local[key].feature_index for key in finding.evidence_ids}
            primary = local[finding.evidence_ids[0]]
            if len(identities) != 1:
                raise ValueError("Specialist finding combines unrelated feature identities.")
            if isinstance(result, SpecialistAgentResult):
                if finding.series_id != primary.series_id or finding.forecast_cutoff != primary.forecast_cutoff or primary.feature_index in covered:
                    raise ValueError("Specialist finding identity is inconsistent.")
                covered.add(primary.feature_index)
        if isinstance(result, SpecialistAgentResult) and result.status == "completed" and covered != set(execution.feature_indices):
            raise ValueError("A completed specialist did not cover the delegated features.")
        if any(key not in local for trace in result.tool_calls for key in trace.evidence_ids):
            raise ValueError("Specialist trace refers to missing evidence.")
        self.evidence.update(local)
        self.attribution.update(dict.fromkeys(local, execution.invocation_id))
        self.specialists.append(execution)

    def token_totals(self, lead_usage=None):
        totals = {"Lead Agent": dict(lead_usage or {})}
        for execution in self.specialists:
            fields = totals.setdefault(execution.result.agent_name, {})
            for name, count in (execution.result.token_usage or {}).items():
                fields[name] = fields.get(name, 0) + count
        return totals

    def summary(self, lead_usage=None):
        return {"started_at": self.started_at, "finished_at": self.finished_at,
                "duration_seconds": (self.finished_at - self.started_at).total_seconds() if self.finished_at else None,
                "tool_calls_charged": self.tool_calls, "specialist_invocations_reserved": self.invocations,
                "follow_ups": self.follow_ups, "routing": self.routes, "token_usage_by_agent": self.token_totals(lead_usage),
                "fred_http_requests": self.validation.gate.count if self.validation and self.validation.gate else
                self.lead_api_requests + sum(item.api_requests for item in self.specialists),
                "agent_executions": [{"id": item.invocation_id, "role": item.role, "features": item.feature_indices,
                                      "started_at": item.started_at, "finished_at": item.finished_at,
                                      "duration_seconds": item.duration_seconds, "status": item.result.status,
                                      **({"failure_kind": item.result.failure_kind} if getattr(item.result, "failure_kind", None) else {}),
                                      "fred_http_requests": item.api_requests} for item in self.specialists]}
