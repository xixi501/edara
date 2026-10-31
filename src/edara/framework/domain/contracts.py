"""Small public contracts; execution state belongs to LangGraph."""
from __future__ import annotations

from typing import Literal
import math

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BlobRef(Contract):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class MaterialRef(Contract):
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    version: int = Field(ge=1)
    content: BlobRef


class ResourceScope(Contract):
    max_model_calls: int | None = Field(default=8, ge=1, le=128,
        description="Null means no call-count ceiling; monetary scopes still apply.")
    max_tool_calls: int | None = Field(default=6, ge=1, le=128,
        description="Null means no tool-count ceiling; permissions and budgets still apply.")
    provider_mode: Literal["fake", "live"] = "fake"
    budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False,
                              description="Authorization display; integer budget scopes remain the spending authority")


def graph_recursion_limit(resources, multiplier=1, extra=0):
    """Native graphs stay budget/progress governed when the call ceiling is null."""
    return math.inf if resources.max_model_calls is None else multiplier * resources.max_model_calls + extra


class ResearchTask(Contract):
    task_id: str
    run_id: str
    parent_task_id: str | None
    goal: str
    completion_condition: str
    role: str
    allowed_capabilities: tuple[str, ...]
    materials: tuple[MaterialRef, ...]
    resources: ResourceScope = Field(default_factory=ResourceScope)


class Artifact(Contract):
    artifact_id: str
    kind: Literal["evidence", "design"]
    content: BlobRef
    task_id: str
    sources: tuple[str, ...]
    dependencies: tuple[MaterialRef, ...]
    version: int = Field(ge=1)


class Issue(Contract):
    issue_id: str
    description: str
    affected_claim: str
    responsible_task_id: str
    handling_evidence: tuple[str, ...] = ()
    status: Literal["open"] = "open"


class DecisionDraft(Contract):
    action: Literal["supplement", "design", "stop"]
    reason: str = Field(min_length=1)


class Observation(Contract):
    condition: Literal["unknown", "supported", "contradicted"]
    design_ready: bool
    no_progress: int = Field(ge=0)
    materials: tuple[MaterialRef, ...]
    available_sources: tuple[str, ...]
    open_issue_ids: tuple[str, ...]
    terminal_reason: str | None = None


class Decision(Contract):
    decision_id: str
    task_id: str
    round_index: int = Field(ge=0)
    action: Literal["supplement", "design", "stop"]
    reason: str
    observation: Observation
    legal_actions: tuple[str, ...]


class WorkerDraft(Contract):
    kind: Literal["evidence", "design"]
    condition: Literal["unknown", "supported", "contradicted"]
    text: str = Field(min_length=1)
    source_ids: tuple[str, ...]
    issue: str | None = None


class WorkerResult(Contract):
    draft: WorkerDraft
    read_set: tuple[MaterialRef, ...]
    call_ids: tuple[str, ...]


class CommitReceipt(Contract):
    commit_id: str
    task_id: str
    status: Literal["recorded", "stale", "rejected"]
    artifact: Artifact | None = None
    reason: str | None = None


class ExperimentTask(Contract):
    experiment_id: str
    task_id: str
    definition: BlobRef
    environment: BlobRef
    data: tuple[MaterialRef, ...]
    job_id: str | None = None
    status: Literal["not_run"] = "not_run"


class DeliveryManifest(Contract):
    schema_version: Literal["edara.framework-delivery/v1"] = "edara.framework-delivery/v1"
    run_id: str
    artifacts: tuple[Artifact, ...]
    decisions: tuple[Decision, ...]
    issues: tuple[Issue, ...]
    receipts: tuple[CommitReceipt, ...]
    review_status: Literal["not_reviewed"] = "not_reviewed"
    experiment_status: Literal["not_run"] = "not_run"
    scientific_acceptance: Literal[False] = False
    terminal_reason: str | None
    source_version: str
    paid_cost_usd: Literal[0] = 0
    provider_mode: Literal["fake"] = "fake"


class FrameworkError(RuntimeError):
    """Explicit classified failure, never an implicit retry instruction."""
    def __init__(self, code: str, message: str, *, classification: str | None = None, diagnostics: dict | None = None):
        self.code = code
        if classification is not None or diagnostics is not None:
            self.diagnostics = {**(diagnostics or {}), **({'classification': classification} if classification else {})}
        super().__init__(message)


class InjectedCrash(RuntimeError):
    """Test-only crash after a durable boundary."""
