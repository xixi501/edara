"""R1 public commands; scientific payloads reuse the P2/P3 typed contracts."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class _DraftContract(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class CriticFinding(_DraftContract):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class EdgeCriticOutput(_DraftContract):
    verdict: Literal["accepted", "accepted_with_limits", "insufficient", "rejected"] = Field()
    scores: dict[str, int] = Field(default_factory=dict)
    findings: tuple[CriticFinding, ...] = ()
    reason: str = Field(min_length=4)


class AtomEvidenceRelation(Contract):
    evidence_id: str = Field(min_length=1)
    actual_relation: Literal["supports", "contradicts", "bounds", "extends", "insufficient"]
    reason: str = Field(min_length=4)
    conditions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class AtomEvidenceRelationOutput(Contract):
    assessments: tuple[AtomEvidenceRelation, ...] = ()


class ExperimentFactor(_DraftContract):
    name: str = Field(min_length=2)
    levels: tuple[str, ...] = Field(min_length=2)


class ExperimentCondition(_DraftContract):
    label: str = Field(min_length=2)
    factor_levels: dict[str, str] = Field(
        default_factory=dict,
        description="Keys reference factors[].name; each value must be one of that factor's declared levels.",
    )


class ExperimentCard(_DraftContract):
    hypothesis: str = Field(min_length=8)
    manipulation: str = Field(min_length=8)
    primary_rq_id: str = ""
    factors: tuple[ExperimentFactor, ...] = Field(min_length=1)
    conditions: tuple[ExperimentCondition, ...] = Field(min_length=2)
    baseline: tuple[str, ...] = Field(
        min_length=1,
        description="Exact labels from conditions[].label identifying baseline conditions; not free-text descriptions. Describe additional design constraints in the appropriate design fields.",
    )
    primary_outcome: str = Field(min_length=3)
    data: tuple[str, ...] = Field(min_length=1)
    repetitions: int = Field(ge=2, le=100)
    analysis_unit: str = Field(min_length=2)
    resource_envelope: str = Field(min_length=3)

    @model_validator(mode="after")
    def coherent_design(self):
        allowed = {factor.name: set(factor.levels) for factor in self.factors}
        if not any(len(levels) >= 2 for levels in allowed.values()):
            raise ValueError("at least one factor needs two levels")
        labels = {condition.label for condition in self.conditions}
        from ..domain.validation import reference_error
        for index, condition in enumerate(self.conditions):
            for name, level in condition.factor_levels.items():
                if name not in allowed:
                    raise reference_error(
                        "experiment.condition_factor/v1",
                        ["conditions", index, "factor_levels"],
                        {name: level},
                        sorted(allowed),
                        message="Condition factor keys must reference declared factor names",
                    )
                if level not in allowed[name]:
                    raise reference_error(
                        "experiment.condition_level/v1",
                        ["conditions", index, "factor_levels", name],
                        level,
                        sorted(allowed[name]),
                        message="Condition level must reference a declared level of its factor",
                    )
        for index, baseline in enumerate(self.baseline):
            if baseline not in labels:
                raise reference_error(
                    "experiment.baseline_condition/v1",
                    ["baseline", index],
                    baseline,
                    sorted(labels),
                    message="baseline must be a declared condition label",
                )
        return self


class P2IdeaDraft(_DraftContract):
    title: str = Field(min_length=4)
    gap_id: str = Field(min_length=1)
    operator: str = Field(default="novel_mechanism", min_length=2, max_length=64)
    mechanism: str = Field(min_length=8)
    prediction: str = Field(min_length=8)
    falsifier: str = Field(min_length=8)
    evidence_ids: tuple[str, ...] = ()
    mechanism_ids: tuple[str, ...] = ()
    rq_ids: tuple[str, ...] = ()
    experiment: ExperimentCard | None = None


class MethodDraft(_DraftContract):
    title: str = Field(min_length=4)
    steps: tuple[str, ...] = Field(min_length=1)
    validation: tuple[str, ...] = Field(min_length=1)
    risks: tuple[str, ...] = ()
    required_evidence: tuple[str, ...] = ()


class ClaimDraft(_DraftContract):
    section: str = Field(min_length=2)
    text: str = Field(min_length=4)
    evidence_ids: tuple[str, ...] = ()


class ProposalDraft(_DraftContract):
    title: str = Field(min_length=3)
    problem: str = Field(min_length=8)
    gap: str = Field(min_length=8)
    idea: str = Field(min_length=8)
    method: tuple[str, ...] = Field(min_length=1)
    validation: tuple[str, ...] = Field(min_length=1)
    risks: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    rq_coverage: dict[str, str] = {}
    claims: tuple[ClaimDraft, ...] = ()
