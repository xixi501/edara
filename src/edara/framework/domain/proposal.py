"""Stage 4 scientific content. Storage binds identity, provenance and versions."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .science import ReadRecord, TaskPackage
from .coverage import MaterialCoverageReview

PROPOSAL_KINDS = frozenset({"candidate", "check_candidate", "compare_candidates", "method",
    "plan", "review_proposal", "revise_candidate", "revise_proposal"})
Judgment = Literal["supported", "unknown", "contradicted"]


class ProblemAnchor(Contract):
    question: str
    research_object: str
    scope: tuple[str, ...]
    research_type: str
    success_conditions: tuple[str, ...]
    non_goals: tuple[str, ...]


class EvidenceView(Contract):
    artifact_ids: tuple[str, ...]
    pending_ids: tuple[str, ...] = ()
    counterevidence_ids: tuple[str, ...] = ()
    gap_ids: tuple[str, ...] = ()
    fingerprint: str


class MaterialUseDraft(Contract):
    key: str = Field(description="Candidate-local label for this material use; not a stored artifact ID.")
    atom_id: str = Field(description=("Exact artifact_id of an authorized, independently reviewed and accepted atom. "
        "Do not use a SpanRef/span_id, source ID or candidate-local key."))
    evidence_ids: tuple[str, ...] = Field(description=("Exact artifact_id values of authorized, independently reviewed "
        "and accepted statement or relation artifacts. Copy these artifact IDs unchanged from the supplied evidence. "
        "Do not use atom IDs (including atom_id), SpanRef/span IDs, source/document IDs or candidate-local keys."))
    target_context: tuple[str, ...]
    adaptation: str
    claim: str


class MaterialUse(MaterialUseDraft):
    original_conditions: tuple[str, ...]
    original_limitations: tuple[str, ...]


class HypothesisCandidate(Contract):
    title: str
    mechanism: str
    target_context: tuple[str, ...]
    predictions: tuple[str, ...] = Field(min_length=1)
    falsifiers: tuple[str, ...] = Field(min_length=1)
    alternative_explanations: tuple[str, ...] = Field(min_length=1)
    scope: tuple[str, ...] = Field(min_length=1)
    material_uses: tuple[MaterialUseDraft, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_uses(self):
        if len({u.key for u in self.material_uses}) != len(self.material_uses):
            raise ValueError("Material use keys must be unique")
        return self


class ValidationObligation(Contract):
    key: str
    affected_ids: tuple[str, ...]
    condition: str
    observation: str
    support_rule: str
    refutation_rule: str
    uncertainty_rule: str
    data_or_control: str
    failure_impact: str
    stop_or_revise: str


class ConditionAssessment(Contract):
    material_key: str
    judgment: Judgment
    reason: str
    evidence_ids: tuple[str, ...] = Field(description=("Exact artifact_id values of authorized artifacts actually read "
        "for this assessment; not SpanRef/span IDs, source/document IDs or local material keys."))
    critical: bool = True
    obligation_keys: tuple[str, ...] = ()


class InteractionAssessment(Contract):
    from_key: str
    to_key: str
    judgment: Literal["supported", "unknown", "contradicted", "no_interaction"]
    affected_conditions: tuple[str, ...]
    reason: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = Field(description=("Exact artifact_id values of authorized artifacts actually read "
        "for this interaction assessment; not SpanRef/span IDs, source/document IDs or local material keys."))
    critical: bool = True
    obligation_keys: tuple[str, ...] = ()


class ReviewFinding(Contract):
    key: str
    artifact_id: str
    locations: tuple[str, ...] = Field(min_length=1, description="Exact existing field paths within the identified artifact's data, for example scope or material_uses.0.adaptation. Optional candidate., method. or plan. prefix must match that artifact kind. Do not use prose section names or invented fields.")
    reason: str = Field(min_length=1)
    required_change: str = Field(min_length=1)
    criterion_id: str | None = None
    blocking: bool = True
    required_action: Literal["revise", "supplement"] = "revise"
    judgment_keys: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)


class RubricJudgment(Contract):
    criterion_id: str
    applicability: Literal["applicable", "not_applicable", "deferred"]
    rating: Literal["not_met", "major_gap", "stage_adequate", "well_supported"]
    reason: str = Field(min_length=1)
    artifact_ids: tuple[str, ...]
    obligation_keys: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None)


class ClaimAssessment(Contract):
    location: str = Field(min_length=1, description="Exact scalar field path within candidate.data, such as mechanism, predictions.0 or material_uses.0.adaptation.")
    kind: Literal["fact", "inference", "hypothesis"]
    reason: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = ()
    obligation_keys: tuple[str, ...] = ()
    material_keys: tuple[str, ...] = ()
    conditions: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    experimental_basis: str | None = Field(default=None, exclude_if=lambda value: value is None)
    limitations: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    source_independence: str | None = Field(default=None, exclude_if=lambda value: value is None)


class NearestWorkComparison(Contract):
    source_id: str
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    candidate_locations: tuple[str, ...] = Field(min_length=1)
    commonality: str = Field(min_length=1)
    difference: str = Field(min_length=1)


class ContributionAssessment(Contract):
    nearest_work: tuple[NearestWorkComparison, ...]
    knowledge_gain: str = Field(min_length=1, description="Specific information gained relative to inspected nearest work, including valuable replication, mechanism discrimination or boundary tests; not a novelty score.")
    reason: str = Field(min_length=1)
    needed_fact: str | None = None


class CandidateAssessment(Contract):
    candidate_id: str
    material_coverage: MaterialCoverageReview | None = None
    conditions: tuple[ConditionAssessment, ...]
    interactions: tuple[InteractionAssessment, ...]
    obligations: tuple[ValidationObligation, ...] = ()
    findings: tuple[ReviewFinding, ...] = ()
    reason: str
    resolved_finding_keys: tuple[str, ...] = ()
    resolution_evidence: tuple[str, ...] = ()
    rubrics: tuple[RubricJudgment, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    claims: tuple[ClaimAssessment, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    contribution: ContributionAssessment | None = Field(default=None, exclude_if=lambda value: value is None)


class CandidateComparison(Contract):
    candidate_ids: tuple[str, str]
    assessment_ids: tuple[str, str]
    recommendation: Literal["select", "revise", "supplement", "stop"]
    preferred_candidate_id: str | None = None
    reasons: tuple[str, ...] = Field(min_length=1)
    findings: tuple[ReviewFinding, ...] = ()


class SelectionDecision(Contract):
    comparison_id: str
    candidate_id: str
    reason: str


class MethodDesign(Contract):
    candidate_id: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    definition: str
    intervention: str
    control_difference: str
    information_boundary: str
    conditions: tuple[str, ...]
    preparation: tuple[str, ...]


class ValidationPlan(Contract):
    candidate_id: str
    method_id: str
    groups: tuple[str, ...]
    data_uses: tuple[str, ...]
    analysis_unit: str
    metrics: tuple[str, ...]
    repetitions: str
    aggregation: str
    parameters: tuple[str, ...]
    budget: str
    stopping_rules: tuple[str, ...]
    interpretation_rules: tuple[str, ...]
    obligations: tuple[ValidationObligation, ...]
    experiment_status: Literal["not_run"] = "not_run"


class ProposalReview(Contract):
    candidate_id: str
    method_id: str
    plan_id: str
    rubrics: tuple[RubricJudgment, ...]
    findings: tuple[ReviewFinding, ...] = ()
    resolved_finding_keys: tuple[str, ...] = ()
    resolution_evidence: tuple[str, ...] = ()


class RevisionRecord(Contract):
    original_ids: tuple[str, ...]
    finding_keys: tuple[str, ...]
    changed_locations: tuple[str, ...]
    new_evidence_ids: tuple[str, ...] = ()
    expected_resolution: str


class ProposalDraft(Contract):
    kind: Literal["candidate", "check_candidate", "compare_candidates", "method", "plan",
                  "review_proposal", "revise_candidate", "revise_proposal"]
    text: str = Field(min_length=1)
    candidate: HypothesisCandidate | None = None
    assessment: CandidateAssessment | None = None
    comparison: CandidateComparison | None = None
    method: MethodDesign | None = None
    plan: ValidationPlan | None = None
    review: ProposalReview | None = None
    revision: RevisionRecord | None = None

    @model_validator(mode="after")
    def exact_content(self):
        required = {"candidate": {"candidate"}, "check_candidate": {"assessment"},
            "compare_candidates": {"comparison"}, "method": {"method"}, "plan": {"plan"},
            "review_proposal": {"review"}, "revise_candidate": {"candidate", "revision"},
            "revise_proposal": {"method", "plan", "revision"}}[self.kind]
        actual = {k for k in ("candidate", "assessment", "comparison", "method", "plan", "review", "revision")
                  if getattr(self, k) is not None}
        if actual != required:
            raise ValueError("Draft fields do not match the authorized scientific role")
        return self


class ArtifactRead(Contract):
    artifact_id: str
    content_hash: str
    kind: str


class ProposalResult(Contract):
    draft: ProposalDraft
    read_set: tuple[ReadRecord, ...]
    artifact_read_set: tuple[ArtifactRead, ...]
    call_ids: tuple[str, ...]


class ProposalTaskPackage(TaskPackage):
    review_submission_feedback: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    subject_id: str
    goal_lineage_id: str
    design_brief: str
    problem: ProblemAnchor
    evidence_view: EvidenceView
    stage_obligations: tuple[str, ...]
    rubrics: dict
    finding_ids: tuple[str, ...] = ()
    historical_artifact_ids: tuple[str, ...] = ()
    dependency_findings: tuple[ReviewFinding, ...] = ()
    review_checklist: dict = Field(default_factory=dict)
    review_phase: Literal["initial", "challenge"] = "initial"
    challenge_binding: str | None = None
    review_obligations: tuple[ValidationObligation, ...] = ()
    review_findings: tuple[ReviewFinding, ...] = ()
    finding_sources: dict = Field(default_factory=dict)
    rules_version: str = "proposal-rules/v1"


class ProposalManifest(Contract):
    status: Literal["accepted", "open_issues", "review_incomplete"]
    anchor_id: str
    candidate_id: str
    comparison_id: str
    selection_id: str
    method_id: str | None
    plan_id: str | None
    review_id: str | None
    challenge_id: str | None = None
    open_findings: tuple[str, ...]
    open_gap_ids: tuple[str, ...] = ()
    validation_obligations: tuple[ValidationObligation, ...]
    experiment_status: Literal["not_run"] = "not_run"
