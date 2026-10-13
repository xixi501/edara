"""V2 workspace contracts: durable facts and authorization, never graph positions."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract, BlobRef, ResourceScope, WorkerDraft, FrameworkError


class ScopedBlob(BlobRef):
    run_id: str


class Material(Contract):
    run_id: str
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    version: int = Field(ge=1)
    content: ScopedBlob


class Task(Contract):
    task_id: str
    run_id: str
    parent_task_id: str | None
    target_id: str
    goal: str
    role: Literal["policy", "evidence", "design", "experiment", "reviewer"]
    allowed_capabilities: tuple[str, ...]
    materials: tuple[Material, ...]
    budget_scope_id: str
    account_id: str
    rate_group: str = "default"
    resources: ResourceScope = Field(default_factory=ResourceScope)
    work_kind: Literal["synthetic", "acquire", "extract", "review", "synthesize", "resolve_gap"] = "synthetic"
    package_id: str | None = None


class AccountLimits(Contract):
    concurrent: int = Field(default=2, ge=1)
    requests_per_second: int = Field(default=1000, ge=1)
    requests_per_minute: int = Field(default=10000, ge=1)
    tokens_per_minute: int = Field(default=1000000000, ge=1)


class Quote(Contract):
    pricing_version: Literal["synthetic-flat-v1"] = "synthetic-flat-v1"
    cost_bound_microusd: int = Field(default=60, ge=0, strict=True)
    token_bound: int = Field(default=100000, ge=0, strict=True)
    mode: Literal["simulation"] = "simulation"


class Claim(Contract):
    status: Literal["granted", "received", "waiting", "unknown", "settled"]
    operation_id: str
    retry_at: float | None = None
    reason: str | None = None


class Event(Contract):
    event_id: str
    run_id: str
    task_id: str
    kind: Literal["committed", "stale", "rejected", "failed", "job", "control"]
    reference: str


class Target(Contract):
    target_id: str
    condition: Literal["unknown", "supported", "contradicted"]
    materials: tuple[Material, ...]
    design_ready: bool = False
    no_progress: int = 0
    task_ids: tuple[str, ...] = ()
    receipt_ids: tuple[str, ...] = ()


class Observation(Contract):
    run_id: str
    goal: str
    targets: tuple[Target, ...]
    events: tuple[Event, ...]
    tasks: tuple[Task, ...]
    pending_task_ids: tuple[str, ...]
    blocked_task_ids: tuple[str, ...]
    jobs: tuple[dict, ...] = ()
    experiment_requested: bool = False
    paused: bool = False
    stopped: bool = False
    research: tuple[dict, ...] = ()


class DecisionDraft(Contract):
    action: Literal["dispatch", "wait", "cancel", "stop"]
    role: Literal["evidence", "design", "experiment", "reviewer"] | None = None
    work_kind: Literal["synthetic", "acquire", "extract", "review", "synthesize", "resolve_gap"] = "synthetic"
    targets: tuple[str, ...] = ()
    cancel_task_ids: tuple[str, ...] = ()
    resolve_gap_ids: tuple[str, ...] = ()
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def coherent(self):
        if self.action == "dispatch":
            if self.role is None or not self.targets or len(set(self.targets)) != len(self.targets):
                raise ValueError("Dispatch requires a role and unique targets")
        elif self.role is not None or self.targets:
            raise ValueError("Only dispatch can create task assignments")
        if (self.action == "cancel") != bool(self.cancel_task_ids):
            raise ValueError("Cancel requires explicit task identities")
        if self.resolve_gap_ids and self.action != "stop":
            raise ValueError("Gap closure must be an explicit final decision")
        return self


class Decision(Contract):
    decision_id: str
    round_index: int
    draft: DecisionDraft
    observation: Observation
    task_ids: tuple[str, ...]


class Result(Contract):
    draft: WorkerDraft
    read_set: tuple[Material, ...]
    call_ids: tuple[str, ...]


class Receipt(Contract):
    commit_id: str
    run_id: str
    task_id: str
    target_id: str
    status: Literal["recorded", "stale", "rejected"]
    content: ScopedBlob
    dependencies: tuple[Material, ...]
    reason: str | None = None
    review_status: Literal["not_reviewed"] = "not_reviewed"


class ExperimentSpec(Contract):
    experiment_id: str
    run_id: str
    task_id: str
    duration_seconds: float = Field(default=60, ge=0)
    outcome: Literal["succeeded", "failed"] = "succeeded"
    cost_bound_microusd: int = Field(default=60, ge=0, strict=True)
    actual_cost_microusd: int = Field(default=20, ge=0, strict=True)
    dependencies: tuple[Material, ...]
    payload: str = "synthetic experiment"


class JobObservation(Contract):
    job_id: str
    job_key: str
    run_id: str
    status: Literal["running", "succeeded", "failed", "cancelled"]
    result: dict | None = None
    cost_microusd: int | None = None
    backend: Literal["fake"] = "fake"


class AdmissionWait(FrameworkError):
    def __init__(self, reason: str, retry_at: float | None = None):
        self.retry_at = retry_at
        super().__init__("resource_wait", reason)
