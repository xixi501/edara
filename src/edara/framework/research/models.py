"""R1 public commands; scientific payloads reuse the P2/P3 typed contracts."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract

Kind = Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"]
Transition = Literal["idea_to_method", "method_to_proposal", "proposal_to_plan_design", "plan_to_execution", "result_to_synthesis", "study_to_writing"]
TRANSITIONS = {"idea": "idea_to_method", "method": "method_to_proposal",
               "proposal": "proposal_to_plan_design", "experiment_plan": "plan_to_execution",
               "result_assessment": "result_to_synthesis", "study_synthesis": "study_to_writing"}
CANONICALIZATION_VERSION = "research-json/v1"
POLICY_VERSION = "research-stage/v1"


class ExecutionContext(Contract):
    source: Literal["policy", "cli", "human", "system", "test"]
    actor: str = Field(min_length=1)
    job_id: str | None = None
    decision_id: str | None = None
    policy_run_id: str | None = None
    policy_step_id: str | None = None
    execution_id: str | None = None
    round_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class Requirement(Contract):
    requirement_id: str = Field(min_length=1)
    text: str = Field(min_length=3)
    required_by: Transition
    source_ref: str = Field(min_length=1)
    delivery_deadline: Literal["action_completion"] | None = Field(default=None, exclude_if=lambda value: value is None)
    verification_stage: Literal["design", "preparation", "execution"] | None = Field(default=None, exclude_if=lambda value: value is None)
    responsible_version: str | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)


class ArtifactVersion(Contract):
    artifact_id: str
    version_id: str
    kind: Kind
    revision_number: int = Field(ge=1)
    parent_version_id: str | None
    lineage_id: str
    content_hash: str
    canonicalization_version: str
    topic_contract_version: str
    # Each payload is validated by the existing kind-specific P2/P3 model.
    payload: dict
    dependencies: tuple[dict, ...]
    evidence: tuple[dict, ...]
    materials: tuple[dict, ...]
    requirements: tuple[Requirement, ...]
    provenance: dict
    job_id: str
    created_at: str


class VersionRequest(Contract):
    artifact_id: str = Field(min_length=1)
    kind: Kind
    payload: dict
    expected_head: str | None
    topic_contract_version: str = Field(min_length=1)
    dependency_version_ids: tuple[str, ...] = ()
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3)
    execution_context: ExecutionContext
    finding_ids: tuple[str, ...] = ()
    changed_locations: tuple[str, ...] = ()
    requirements: tuple[Requirement, ...] = ()


class PromotionRequest(Contract):
    candidate_version_id: str = Field(min_length=1)
    expected_candidate_head: str = Field(min_length=1)
    expected_topic_contract_version: str = Field(min_length=1)
    expected_selection_revision: int = Field(ge=0)
    review_bundle_id: str = Field(min_length=1)
    binding_fingerprint: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3)
    comparison_refs: tuple[str, ...] = ()
    execution_context: ExecutionContext


class ReviewRequest(Contract):
    version_id: str = Field(min_length=1)
    expected_head: str = Field(min_length=1)
    expected_topic_contract_version: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1, max_length=200)
    mode: Literal["fake", "live"]
    budget_microusd: int = Field(default=0, ge=0, strict=True)
    execution_context: ExecutionContext


class RollbackPreviewRequest(Contract):
    target_version_id: str | None
    expected_selection_revision: int = Field(ge=0)
    expected_topic_contract_version: str
    reason: str = Field(min_length=3)


class RollbackRequest(Contract):
    preview: dict
    idempotency_key: str = Field(min_length=1, max_length=200)
    execution_context: ExecutionContext


class RestoreVersionPreviewRequest(Contract):
    source_version_id: str
    expected_head: str
    topic_contract_version: str
    reason: str = Field(min_length=3)


class RestoreVersionRequest(Contract):
    preview: dict
    idempotency_key: str = Field(min_length=1, max_length=200)
    execution_context: ExecutionContext


class ReviewRecoveryRequest(Contract):
    expected_binding_fingerprint: str
    idempotency_key: str = Field(min_length=1, max_length=200)
    execution_context: ExecutionContext
