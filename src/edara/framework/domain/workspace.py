"""V2 workspace contracts: durable facts and authorization, never graph positions."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract, BlobRef, ResourceScope, WorkerDraft, FrameworkError


WorkKind = Literal["synthetic", "acquire", "extract", "review", "synthesize", "resolve_gap",
                   "candidate", "check_candidate", "compare_candidates", "method", "plan",
                   "review_proposal", "revise_candidate", "revise_proposal",
                   "specify_experiment", "implement", "review_implementation", "execute_experiment",
                   "analyze", "review_result", "repair_implementation", "reanalyze",
                   "write_report", "review_report", "revise_report", "external_evaluation"]


class Assignment(Contract):
    """A Kernel-issued subject identifies a branch, never a model-created task ID."""
    target_id: str
    subject_id: str
    role: Literal["evidence", "design", "reviewer", "experiment"]
    work_kind: WorkKind
    input_ids: tuple[str, ...] = ()
    challenge_of: str | None = Field(default=None, exclude_if=lambda value: value is None)
    correction_of: str | None = Field(default=None, exclude_if=lambda value: value is None)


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
    work_kind: WorkKind = "synthetic"
    package_id: str | None = None
    subject_id: str | None = None
    input_artifact_ids: tuple[str, ...] = ()
    goal_lineage_id: str | None = None
    challenge_of: str | None = None
    correction_of: str | None = Field(default=None, exclude_if=lambda value: value is None)


class AccountLimits(Contract):
    concurrent: int = Field(default=2, ge=1)
    requests_per_second: int = Field(default=1000, ge=1)
    requests_per_minute: int = Field(default=10000, ge=1)
    tokens_per_minute: int = Field(default=1000000000, ge=1)
    minimum_interval_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    # Local admission cooldown after a recorded provider 429/503 for this
    # account. It is runtime policy next to the window limits and stays out of
    # the persisted account row, so an old row is never rewritten.
    cooldown_seconds: float = Field(default=60, gt=0, le=86_400, allow_inf_nan=False)


class Quote(Contract):
    pricing_version: str = "synthetic-flat-v1"
    cost_bound_microusd: int = Field(default=60, ge=0, strict=True)
    token_bound: int = Field(default=100000, ge=0, strict=True)
    mode: Literal["simulation", "live"] = "simulation"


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


class AcquisitionRequest(Contract):
    """Policy's scientific purpose; never an expansion of tool authority."""
    gap_ids: tuple[str, ...] = Field(min_length=1)
    method: Literal["reread", "external_search", "reliable_view"]
    target_ids: tuple[str, ...] = ()
    expected_change: str = Field(min_length=1)


class DecisionDraft(Contract):
    action: Literal["dispatch", "select", "wait", "cancel", "close_gaps", "stop"]
    role: Literal["evidence", "design", "experiment", "reviewer"] | None = None
    work_kind: WorkKind = "synthetic"
    targets: tuple[str, ...] = ()
    assignments: tuple[Assignment, ...] = ()
    comparison_id: str | None = None
    selected_candidate_id: str | None = None
    cancel_task_ids: tuple[str, ...] = ()
    resolve_gap_ids: tuple[str, ...] = ()
    acquisition: AcquisitionRequest | None = Field(default=None, exclude_if=lambda value: value is None)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def coherent(self):
        if self.acquisition is not None and (self.action != "dispatch" or self.assignments or self.work_kind != "acquire" or len(self.targets) != 1):
            raise ValueError("Acquisition intent binds exactly one acquire target")
        if self.action == "dispatch":
            if self.assignments:
                subjects = [(a.target_id, a.subject_id, a.work_kind) for a in self.assignments]
                if self.role is not None or self.targets or len(set(subjects)) != len(subjects):
                    raise ValueError("Scoped assignments must have distinct subjects and no legacy targets")
            elif self.role is None or not self.targets or len(set(self.targets)) != len(self.targets):
                raise ValueError("Dispatch requires a role and unique targets")
        elif self.role is not None or self.targets or self.assignments:
            raise ValueError("Only dispatch can create task assignments")
        if self.action == "select":
            if not self.comparison_id or not self.selected_candidate_id:
                raise ValueError("Selection requires exact comparison and candidate versions")
        elif self.comparison_id or self.selected_candidate_id:
            raise ValueError("Only selection can bind a candidate")
        if (self.action == "cancel") != bool(self.cancel_task_ids):
            raise ValueError("Cancel requires explicit task identities")
        if self.resolve_gap_ids and self.action not in {"stop", "close_gaps"}:
            raise ValueError("Gap closure requires an explicit closure or final decision")
        if self.action == "close_gaps" and (not self.resolve_gap_ids or len(set(self.resolve_gap_ids)) != len(self.resolve_gap_ids)):
            raise ValueError("Gap closure requires nonempty unique gap identities")
        return self


class Decision(Contract):
    decision_id: str
    round_index: int
    draft: DecisionDraft
    observation: Observation
    task_ids: tuple[str, ...]
    admission_status: Literal["admitted", "stale"] = "admitted"
    admission_reason: str | None = None


class Result(Contract):
    draft: WorkerDraft
    read_set: tuple[Material, ...]
    call_ids: tuple[str, ...]


class ReceiptItem(Contract):
    """One model-authored item inside a partially admitted submission."""
    key: str
    status: Literal["recorded", "rejected"]
    code: str | None = None
    detail: str | None = None


class Receipt(Contract):
    commit_id: str
    run_id: str
    task_id: str
    target_id: str
    status: Literal["recorded", "stale", "rejected", "partial"]
    content: ScopedBlob
    dependencies: tuple[Material, ...]
    reason: str | None = None
    review_status: Literal["not_reviewed"] = "not_reviewed"
    items: tuple[ReceiptItem, ...] = ()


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
