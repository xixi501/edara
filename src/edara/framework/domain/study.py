"""Stage 5 author/reviewer submissions and historical study delivery facts."""
from __future__ import annotations
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .execution import ExperimentSpec, ImplementationArtifact
from .analysis import AnalysisSpec
from .proposal import ArtifactRead, ProposalTaskPackage, ReviewFinding
from .science import ReadRecord

STUDY_MODEL_KINDS = frozenset({"specify_experiment", "implement", "review_implementation",
    "analyze", "review_result", "repair_implementation", "reanalyze"})
STUDY_KINDS = STUDY_MODEL_KINDS | {"execute_experiment"}


class ImplementationReview(Contract):
    spec_id: str
    analysis_spec_id: str
    implementation_id: str
    verdict: Literal["accepted", "rejected", "insufficient"]
    coverage: tuple[str, ...]
    findings: tuple[ReviewFinding, ...]
    reason: str


class AnalysisInterpretation(Contract):
    result_id: str
    analysis_id: str
    verification_id: str
    claims: tuple[str, ...]
    limitations: tuple[str, ...]
    reason: str


class ResultReview(Contract):
    result_id: str
    analysis_id: str
    verification_id: str
    verdict: Literal["accepted", "rejected", "insufficient"]
    scientific_observation: Literal["positive", "negative", "inconclusive", "not_assessable"]
    findings: tuple[ReviewFinding, ...]
    recommended_action: Literal["stop", "revise_candidate", "revise_proposal", "repair_implementation", "reanalyze"]
    reason: str


class TechnicalRepair(Contract):
    original_implementation_id: str
    finding_ids: tuple[str, ...]
    changed_locations: tuple[str, ...]
    unchanged_scientific_definition: str


class StudyDraft(Contract):
    kind: Literal["specify_experiment", "implement", "review_implementation", "analyze",
                  "review_result", "repair_implementation", "reanalyze"]
    text: str = Field(min_length=1)
    spec: ExperimentSpec | None = None
    analysis_spec: AnalysisSpec | None = None
    implementation: ImplementationArtifact | None = None
    implementation_review: ImplementationReview | None = None
    interpretation: AnalysisInterpretation | None = None
    result_review: ResultReview | None = None
    repair: TechnicalRepair | None = None

    @model_validator(mode="after")
    def exact_fields(self):
        required = {"specify_experiment": {"spec", "analysis_spec"}, "implement": {"implementation"},
            "review_implementation": {"implementation_review"}, "analyze": {"interpretation"},
            "review_result": {"result_review"}, "repair_implementation": {"implementation", "repair"},
            "reanalyze": {"analysis_spec", "interpretation"}}[self.kind]
        actual = {name for name in ("spec", "analysis_spec", "implementation", "implementation_review",
                  "interpretation", "result_review", "repair") if getattr(self, name) is not None}
        if actual != required:
            raise ValueError("Study draft does not match its authorized work kind")
        return self


class StudyResult(Contract):
    draft: StudyDraft
    read_set: tuple[ReadRecord, ...]
    artifact_read_set: tuple[ArtifactRead, ...]
    call_ids: tuple[str, ...]


class StudyTaskPackage(ProposalTaskPackage):
    execution_requirements: dict
    technical_repairs_used: int
    exposed_result_ids: tuple[str, ...]
    result_informed_analysis: bool = False
    rules_version: str = "study-rules/v1"


class StudyManifest(Contract):
    proposal_manifest_id: str
    commitment_ids: tuple[str, ...]
    result_ids: tuple[str, ...]
    analysis_ids: tuple[str, ...]
    verification_ids: tuple[str, ...]
    review_ids: tuple[str, ...]
    open_findings: tuple[str, ...]
    status: Literal["accepted", "open_issues", "review_incomplete"]
    stop_reason: str | None
    actual_paid_microusd: Literal[0] = 0
