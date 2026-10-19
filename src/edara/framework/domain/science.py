"""Stage 3 scientific contracts. Models provide content; repositories bind identities."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .workspace import ScopedBlob
from .coverage import SourceScreening, ExtractionModuleCoverage, ExtractionModuleRequirement


class BinaryBlob(ScopedBlob):
    media_type: str


class SourceCandidate(Contract):
    provider: Literal["arxiv", "openalex", "crossref", "semantic_scholar", "local"]
    record_type: str | None = Field(default=None, min_length=1,
        description="Original provider record category. A grant describes funding/projects, not a publication.")
    record_id: str
    title: str = Field(min_length=1)
    authors: tuple[str, ...] = ()
    doi: str | None = None
    arxiv_id: str | None = None
    version: str | None = None
    abstract: str = ""
    pdf_url: str | None = None
    license: str | None = None


class Source(Contract):
    run_id: str
    source_id: str
    work_key: str
    revision: int = Field(ge=1)
    candidates: tuple[SourceCandidate, ...]


class ParserIdentity(Contract):
    name: Literal["docling", "fixture"]
    version: str
    config: dict
    resources_sha256: str


class ParsedSpan(Contract):
    """Parser output has no run/document identities; storage binds them."""
    key: str
    kind: Literal["text", "table", "caption", "footnote"] = "text"
    page: int = Field(ge=1)
    end_page: int | None = Field(default=None, ge=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    bbox: tuple[float, float, float, float] | None = Field(default=None, description="PDF points: left, top, right, bottom, top-left origin")
    cells: tuple[dict, ...] = ()
    context_keys: tuple[str, ...] = ()
    origin: Literal["digital", "ocr", "mixed", "fixture"] = "digital"
    uncertain: bool = False
    source_view: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def nonempty(self):
        if self.end <= self.start:
            raise ValueError("A span requires a nonempty text interval")
        return self


class ParsedDocument(Contract):
    parser: ParserIdentity
    text: str
    structure: dict
    spans: tuple[ParsedSpan, ...]

    @model_validator(mode="after")
    def positions(self):
        keys = {span.key for span in self.spans}
        if len(keys) != len(self.spans) or not self.text.strip() or not self.spans:
            raise ValueError("Document needs text and unique spans")
        for span in self.spans:
            if span.end > len(self.text) or not set(span.context_keys) <= keys:
                raise ValueError("Span lies outside its document")
        return self


class SpanRef(ParsedSpan):
    run_id: str
    document_id: str
    span_id: str
    text_sha256: str


class DocumentRevision(Contract):
    run_id: str
    document_id: str
    source_id: str
    source_revision: int
    raw: BinaryBlob
    parser: ParserIdentity
    text: ScopedBlob
    structure: ScopedBlob
    spans: tuple[SpanRef, ...]
    cache_key: str


class ReadRecord(Contract):
    run_id: str
    task_id: str
    document_id: str
    span_id: str
    text_sha256: str


class AtomDraft(Contract):
    key: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    conditions: tuple[str, ...]
    effect: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()
    span_ids: tuple[str, ...] = Field(min_length=1)


class StatementDraft(Contract):
    key: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    conditions: tuple[str, ...]
    limitations: tuple[str, ...] = ()
    span_ids: tuple[str, ...] = Field(min_length=1)


class RelationDraft(Contract):
    key: str = Field(min_length=1)
    atom_key: str
    statement_key: str
    relation: Literal["supports", "contradicts", "bounds", "extends"]
    reason: str = Field(min_length=1)
    conditions: tuple[str, ...] = ()


class ReviewItem(Contract):
    artifact_id: str
    verdict: Literal["accepted", "rejected", "insufficient"]
    reason: str = Field(min_length=1)
    span_ids: tuple[str, ...] = Field(min_length=1)


class GapAcquisitionResult(Contract):
    gap_id: str
    span_ids: tuple[str, ...] = ()
    status: Literal["evidence_found", "unresolved", "unable"]
    explanation: str = Field(min_length=1)


class ScienceDraft(Contract):
    kind: Literal["acquire", "extract", "review", "synthesize", "resolve_gap"]
    text: str = Field(min_length=1)
    source_screenings: tuple[SourceScreening, ...] = ()
    extraction_coverage: tuple[ExtractionModuleCoverage, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    atoms: tuple[AtomDraft, ...] = ()
    statements: tuple[StatementDraft, ...] = ()
    relations: tuple[RelationDraft, ...] = ()
    reviews: tuple[ReviewItem, ...] = ()
    artifact_ids: tuple[str, ...] = Field(default=(), description="For synthesis or gap resolution, adopted evidence IDs from package.eligible_evidence_ids only; readable context is not automatically eligible evidence.")
    span_ids: tuple[str, ...] = ()
    conclusion: Literal["supported", "contradicted", "unknown"] = "unknown"
    gap_resolved: bool = False
    gap_results: tuple[GapAcquisitionResult, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def separate_duties(self):
        if self.kind != "extract" and self.extraction_coverage is not None:
            raise ValueError("Only extraction supplies source-module coverage receipts")
        if self.kind != "acquire" and self.gap_results:
            raise ValueError("Only acquisition reports gap-specific execution outcomes")
        if self.kind not in {"acquire", "extract"} and self.source_screenings:
            raise ValueError("Only material acquisition or extraction may propose source relevance screening")
        if self.kind != "extract" and (self.atoms or self.statements or self.relations):
            raise ValueError("Only extraction produces atoms, statements and relations")
        if self.kind != "review" and self.reviews:
            raise ValueError("Only a review draft supplies review judgements")
        if self.kind != "resolve_gap" and self.gap_resolved:
            raise ValueError("Only a gap assessment can propose resolution")
        return self


class ScienceResult(Contract):
    draft: ScienceDraft
    read_set: tuple[ReadRecord, ...]
    call_ids: tuple[str, ...]


class TechnicalAtom(AtomDraft):
    artifact_id: str
    run_id: str
    task_id: str


class EvidenceStatement(StatementDraft):
    artifact_id: str
    run_id: str
    task_id: str


class EvidenceRelation(RelationDraft):
    artifact_id: str
    run_id: str
    task_id: str
    target_id: str
    question_revision: int
    atom_id: str
    statement_id: str


class ReviewRecord(ReviewItem):
    review_id: str
    run_id: str
    task_id: str
    rules_version: str = "source-faithfulness/v1"
    read_set: tuple[ReadRecord, ...]


class EvidenceGap(Contract):
    gap_id: str
    target_id: str
    description: str
    needed_fact: str
    affected_ids: tuple[str, ...] = ()
    original_review_ids: tuple[str, ...] = ()
    status: Literal["open", "resolved"] = "open"
    resolution_id: str | None = None


class SourceReviewArtifactBinding(Contract):
    artifact_id: str
    content_sha256: str
    uncertain_span_ids: tuple[str, ...] = ()


class SourceReviewDiagnostic(Contract):
    artifact_id: str
    path: str
    code: Literal["review_coverage", "review_source_declaration", "uncertain_source", "review_shape"]
    error_type: str | None = Field(default=None, exclude_if=lambda value: value is None)
    required_span_ids: tuple[str, ...] = ()
    declared_span_ids: tuple[str, ...] = ()
    delivered_span_ids: tuple[str, ...] = ()
    missing_span_ids: tuple[str, ...] = ()
    uncertain_span_ids: tuple[str, ...] = ()
    duplicate_indices: tuple[int, ...] = ()


class SourceReviewSubmissionFeedback(Contract):
    code: Literal["uncertain_source", "review_source_declaration", "review_coverage", "review_shape"] = "uncertain_source"
    schema_version: Literal["edara.source-review-submission-feedback/v2"] | None = Field(default=None, exclude_if=lambda value: value is None)
    failed_format_operation_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    failed_format_response: ScopedBlob | None = Field(default=None, exclude_if=lambda value: value is None)
    original_task_id: str
    original_operation_id: str
    original_response: ScopedBlob
    original_package_sha256: str
    artifact_bindings: tuple[SourceReviewArtifactBinding, ...]
    uncertain_spans: tuple[SpanRef, ...]
    message: str
    diagnostics: tuple[SourceReviewDiagnostic, ...] = ()
    ancestor_task_ids: tuple[str, ...] = ()


class SynthesisSubmissionFeedback(Contract):
    code: Literal["unreviewed_evidence"] = "unreviewed_evidence"
    original_task_id: str
    original_operation_id: str
    original_response: ScopedBlob
    original_package_sha256: str
    original_draft: ScienceDraft
    ineligible_artifact_ids: tuple[str, ...]
    eligible_evidence_ids: tuple[str, ...]
    artifact_bindings: tuple[dict, ...]
    original_reviews: tuple[dict, ...]
    state_fingerprint: str
    defect_keys: tuple[str, ...]
    ancestor_task_ids: tuple[str, ...] = ()


class AuthorSubmissionFeedback(Contract):
    category: Literal["ineligible_evidence", "extra_shape", "invalid_choice"]
    work_kind: Literal["synthesize", "extract"]
    code: Literal["unreviewed_evidence", "scientific_change_in_format_repair"]
    original_task_id: str
    original_operation_id: str
    original_response: ScopedBlob
    original_package_sha256: str
    original_payload: dict
    ineligible_artifact_ids: tuple[str, ...] = ()
    eligible_evidence_ids: tuple[str, ...] = ()
    artifact_bindings: tuple[dict, ...] = ()
    original_reviews: tuple[dict, ...] = ()
    original_read_set: tuple[ReadRecord, ...] = ()
    document_bindings: tuple[dict, ...] = ()
    extra_fields: tuple[str, ...] = ()
    field_errors: tuple[dict, ...] = ()
    failed_format_operation_id: str | None = None
    failed_format_response: ScopedBlob | None = None
    failed_format_payload: dict | None = None
    state_fingerprint: str
    defect_keys: tuple[str, ...]
    ancestor_task_ids: tuple[str, ...] = ()


class TaskPackage(Contract):
    validation_scope: str | None = Field(default=None, exclude_if=lambda value: value is None)
    scientific_coverage_contract: Literal["edara.scientific-coverage/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    extraction_requirements: tuple[ExtractionModuleRequirement, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    package_id: str
    run_id: str
    task_id: str
    target_id: str
    question: str
    question_revision: int
    evidence_revision: int
    obligations: tuple[str, ...]
    conditions: tuple[str, ...]
    counterevidence: tuple[str, ...]
    gaps: tuple[EvidenceGap, ...]
    source_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    required_span_ids: tuple[str, ...]
    artifact_ids: tuple[str, ...]
    context_contract: Literal["edara.research-memory/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    mandatory_artifact_ids: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    eligible_evidence_ids: tuple[str, ...] | None = None
    material_coverage: dict | None = None
    context_artifact_ids: tuple[str, ...] = ()
    review_artifact_ids: tuple[str, ...] = ()
    submission_feedback: SourceReviewSubmissionFeedback | None = None
    synthesis_feedback: SynthesisSubmissionFeedback | None = None
    author_feedback: AuthorSubmissionFeedback | None = None
    acquisition_intent: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    acquisition_outcomes: tuple[dict, ...] = Field(default=(), exclude_if=lambda value: not value)
    allowed_providers: tuple[str, ...] = ("arxiv", "openalex", "crossref", "semantic_scholar")
    query_terms: tuple[str, ...] = ()
    query_scope: Literal["exact", "goal"] = "exact"
    max_query_chars: int = Field(default=2048, ge=1, le=2048)
    max_searches: int = Field(default=2, ge=0)
    max_sources: int = Field(default=4, ge=0)
    selector: Literal["lexical", "jev"] = "lexical"
    input_token_limit: int = Field(default=12000, ge=256)
    output_token_limit: int = Field(default=2000, ge=128)

    @model_validator(mode="after")
    def one_author_feedback(self):
        if self.author_feedback is not None and self.synthesis_feedback is not None:
            raise ValueError("An author task cannot carry both legacy and current correction contracts")
        if (self.context_contract is None) != (self.mandatory_artifact_ids is None):
            raise ValueError("Selective context requires its frozen contract and mandatory IDs together")
        if self.mandatory_artifact_ids is not None:
            if (len(set(self.mandatory_artifact_ids)) != len(self.mandatory_artifact_ids)
                    or not set(self.mandatory_artifact_ids) <= set(self.artifact_ids)
                    or not set(self.review_artifact_ids) <= set(self.mandatory_artifact_ids)):
                raise ValueError("Mandatory and review artifacts must belong to the authorized context")
        return self


class SelectionCandidate(Contract):
    candidate_id: str
    text: str
    required: bool = False


class SelectionResult(Contract):
    selector: Literal["lexical", "jev"]
    selected_ids: tuple[str, ...]
    scores: dict[str, float]
    operation_ids: tuple[str, ...] = ()
