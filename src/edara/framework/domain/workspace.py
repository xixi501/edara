"""V2 workspace contracts: durable facts and authorization, never graph positions."""
from __future__ import annotations

import json
from typing import Any, Literal, NamedTuple
from pydantic import Field, model_validator
from .contracts import Contract, BlobRef, ResourceScope, WorkerDraft, FrameworkError


WorkKind = Literal["synthetic", "acquire", "extract", "review", "synthesize", "resolve_gap",
                   "candidate", "check_candidate", "compare_candidates", "method", "plan",
                   "review_proposal", "revise_candidate", "revise_proposal",
                   "specify_experiment", "implement", "review_implementation", "execute_experiment",
                   "analyze", "review_result", "repair_implementation", "reanalyze",
                   "write_report", "review_report", "revise_report", "external_evaluation"]

POLICY_ACTIONS = frozenset({"dispatch", "select", "wait", "cancel", "close_gaps", "stop"})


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


class DecisionConflict(NamedTuple):
    """One independently decidable cross-field decision conflict.

    Type validation stays in Pydantic fields; this function only checks the
    relationships between already named decision fields. ``message`` preserves
    the historical ValueError text used by DecisionDraft.
    """
    kind: str
    key: str
    message: str


def _items(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _unique(items: list) -> bool:
    try:
        return len({json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    for item in items}) == len(items)
    except TypeError:
        return True


def decision_conflicts(value: Any) -> tuple[DecisionConflict, ...]:
    """The single structured source of DecisionDraft.coherent constraints.

    Returns every independently decidable conflict in the validator's historical
    order. DecisionDraft raises the first message, preserving the exact admission
    behavior; diagnostics may consume the whole tuple.
    """
    if not isinstance(value, dict):
        return ()
    action = value.get("action")
    if not isinstance(action, str) or action not in POLICY_ACTIONS:
        return ()
    conflicts: list[DecisionConflict] = []
    role = value.get("role")
    work_kind = value.get("work_kind")
    targets = _items(value.get("targets"))
    assignments = _items(value.get("assignments"))
    acquisition = value.get("acquisition")
    comparison_id = value.get("comparison_id")
    selected_candidate_id = value.get("selected_candidate_id")
    cancel_task_ids = _items(value.get("cancel_task_ids"))
    resolve_gap_ids = _items(value.get("resolve_gap_ids"))

    acquisition_message = "Acquisition intent binds exactly one acquire target"
    if acquisition is not None and (action != "dispatch" or assignments or work_kind != "acquire"
                                    or len(targets) != 1):
        conflicts.append(DecisionConflict("conflict", "acquisition_binding", acquisition_message))
        if action != "dispatch":
            conflicts.append(DecisionConflict("invalid", "$.acquisition", acquisition_message))
        if assignments:
            conflicts.append(DecisionConflict("invalid", "$.assignments", acquisition_message))
        if work_kind != "acquire":
            conflicts.append(DecisionConflict("invalid", "$.work_kind", acquisition_message))
        if len(targets) != 1:
            conflicts.append(DecisionConflict("missing" if not targets else "invalid",
                                              "$.targets", acquisition_message))

    tasks_message = "Only dispatch can create task assignments"
    if action == "dispatch":
        if assignments:
            message = "Scoped assignments must have distinct subjects and no legacy targets"
            subjects = [{key: item.get(key) for key in ("target_id", "subject_id", "work_kind")}
                        for item in assignments if isinstance(item, dict)]
            if role is not None:
                conflicts.append(DecisionConflict("invalid", "$.role", message))
            if targets:
                conflicts.append(DecisionConflict("invalid", "$.targets", message))
            if not _unique(subjects):
                conflicts.append(DecisionConflict("conflict", "assignment_subjects", message))
        else:
            message = "Dispatch requires a role and unique targets"
            if role is None:
                conflicts.append(DecisionConflict("missing", "$.role", message))
            if not targets:
                conflicts.append(DecisionConflict("missing", "$.targets", message))
            elif not _unique(targets):
                conflicts.append(DecisionConflict("duplicate", "$.targets", message))
    elif role is not None or targets or assignments:
        if role is not None:
            conflicts.append(DecisionConflict("invalid", "$.role", tasks_message))
        if targets:
            conflicts.append(DecisionConflict("invalid", "$.targets", tasks_message))
        if assignments:
            conflicts.append(DecisionConflict("invalid", "$.assignments", tasks_message))

    if action == "select":
        selection_message = "Selection requires exact comparison and candidate versions"
        if not comparison_id:
            conflicts.append(DecisionConflict("missing", "$.comparison_id", selection_message))
        if not selected_candidate_id:
            conflicts.append(DecisionConflict("missing", "$.selected_candidate_id", selection_message))
    elif comparison_id or selected_candidate_id:
        candidate_message = "Only selection can bind a candidate"
        if comparison_id:
            conflicts.append(DecisionConflict("invalid", "$.comparison_id", candidate_message))
        if selected_candidate_id:
            conflicts.append(DecisionConflict("invalid", "$.selected_candidate_id", candidate_message))

    if (action == "cancel") != bool(cancel_task_ids):
        message = "Cancel requires explicit task identities"
        conflicts.append(DecisionConflict("missing" if action == "cancel" else "invalid",
                                          "$.cancel_task_ids", message))
    if resolve_gap_ids and action not in {"stop", "close_gaps"}:
        conflicts.append(DecisionConflict("invalid", "$.resolve_gap_ids",
                                          "Gap closure requires an explicit closure or final decision"))
    if action == "close_gaps":
        message = "Gap closure requires nonempty unique gap identities"
        if not resolve_gap_ids:
            conflicts.append(DecisionConflict("missing", "$.resolve_gap_ids", message))
        elif not _unique(resolve_gap_ids):
            conflicts.append(DecisionConflict("duplicate", "$.resolve_gap_ids", message))
    return tuple(conflicts)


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
        conflicts = decision_conflicts(self.model_dump(mode="json"))
        if conflicts:
            raise ValueError(conflicts[0].message)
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
