"""Report authors supply content; storage supplies identities and exact evidence."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .proposal import ArtifactRead
from .science import ReadRecord

REPORT_KINDS = frozenset({"write_report", "review_report", "revise_report"})


class QuantityRef(Contract):
    analysis_id: str
    content_hash: str
    key: Literal["n", "estimate", "interval_lower", "interval_upper", "baseline", "candidate", "improvement"]
    unit_id: str | None = None

    @model_validator(mode="after")
    def precise_unit(self):
        if (self.key in {"baseline", "candidate", "improvement"}) != bool(self.unit_id):
            raise ValueError("Per-unit quantities require an exact unit; aggregates cannot name one")
        return self


class ReportBasis(Contract):
    key: str
    kind: Literal["artifact", "span", "quantity", "fact"]
    target_id: str
    object_id: str
    content_hash: str
    data: dict


class ReportDisclosure(Contract):
    key: str
    target_id: str
    kind: Literal["not_run", "negative", "failure", "unknown", "exploratory", "open_issue", "stopped"]
    object_ids: tuple[str, ...]
    text: str


class ReportSnapshot(Contract):
    run_id: str
    snapshot_id: str
    target_ids: tuple[str, ...] = Field(min_length=1)
    manifest_ids: tuple[str, ...]
    source_version: str
    basis: tuple[ReportBasis, ...]
    disclosures: tuple[ReportDisclosure, ...]
    scientific_states: dict[str, dict]
    dependencies: tuple[ArtifactRead, ...]
    view_fingerprints: dict[str, str]
    as_of: str


class ReportClaimDraft(Contract):
    key: str = Field(min_length=1)
    kind: Literal["literature", "hypothesis", "observation", "interpretation", "limitation"]
    text: str = Field(min_length=1)
    basis_keys: tuple[str, ...] = Field(min_length=1)
    relation: Literal["supports", "contradicts", "bounds", "unverified"]
    conditions: tuple[str, ...] = ()
    uncertainty: str = ""
    quote: str | None = None


class ResearchClaim(ReportClaimDraft):
    claim_id: str
    run_id: str
    report_id: str


class ClaimBinding(Contract):
    claim_id: str
    basis_key: str
    object_id: str
    content_hash: str
    relation: Literal["supports", "contradicts", "bounds", "unverified"]


class ReportSection(Contract):
    key: str
    heading: str
    claim_keys: tuple[str, ...] = Field(min_length=1)


class ReportTable(Contract):
    key: str
    title: str
    quantity_keys: tuple[str, ...] = Field(min_length=1)


class ReportContent(Contract):
    title: str = Field(min_length=1)
    language: Literal["zh-CN", "en"] = "zh-CN"
    claims: tuple[ReportClaimDraft, ...] = Field(min_length=1)
    abstract_claim_keys: tuple[str, ...] = Field(min_length=1)
    sections: tuple[ReportSection, ...] = Field(min_length=1)
    tables: tuple[ReportTable, ...] = ()
    disclosure_keys: tuple[str, ...]

    @model_validator(mode="after")
    def complete_structure(self):
        keys = {c.key for c in self.claims}
        referenced = {*self.abstract_claim_keys, *(k for s in self.sections for k in s.claim_keys)}
        if len(keys) != len(self.claims) or referenced != keys:
            raise ValueError("Every claim must be used, and all text references must resolve")
        blocks = [s.key for s in self.sections] + [t.key for t in self.tables]
        if len(set(blocks)) != len(blocks) or len(set(self.disclosure_keys)) != len(self.disclosure_keys):
            raise ValueError("Duplicate report block or disclosure")
        return self


class ReportReviewItem(Contract):
    claim_key: str
    verdict: Literal["accepted", "rejected", "insufficient"]
    basis_keys: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=1)


class ReportFinding(Contract):
    key: str
    location: str
    required_change: str
    reason: str


class ReportReview(Contract):
    report_id: str
    verdict: Literal["accepted", "rejected", "insufficient"]
    items: tuple[ReportReviewItem, ...]
    covered_blocks: tuple[str, ...]
    disclosure_keys: tuple[str, ...]
    findings: tuple[ReportFinding, ...] = ()
    resolved_finding_keys: tuple[str, ...] = ()
    reason: str = Field(min_length=1)


class ReportDraft(Contract):
    kind: Literal["write_report", "review_report", "revise_report"]
    content: ReportContent | None = None
    review: ReportReview | None = None
    original_report_id: str | None = None
    addressed_finding_keys: tuple[str, ...] = ()

    @model_validator(mode="after")
    def role_content(self):
        if self.kind == "review_report":
            if self.review is None or self.content is not None or self.original_report_id or self.addressed_finding_keys:
                raise ValueError("A reviewer only supplies an independent review")
        elif self.content is None or self.review is not None:
            raise ValueError("An author cannot approve a report")
        if self.kind == "revise_report" and (not self.original_report_id or not self.addressed_finding_keys):
            raise ValueError("Revision requires its original report and findings")
        if self.kind == "write_report" and (self.original_report_id or self.addressed_finding_keys):
            raise ValueError("Initial writing cannot claim to resolve a revision")
        return self


class ReportResult(Contract):
    draft: ReportDraft
    snapshot_id: str
    basis_read_keys: tuple[str, ...]
    read_set: tuple[ReadRecord, ...] = ()
    artifact_read_set: tuple[ArtifactRead, ...] = ()
    call_ids: tuple[str, ...]


class ReportTaskPackage(Contract):
    package_id: str
    run_id: str
    task_id: str
    target_id: str
    snapshot_id: str
    report_id: str | None = None
    original_report_id: str | None = None
    original_review_id: str | None = None
    input_token_limit: int = Field(default=200000, ge=256)
    output_token_limit: int = Field(default=16000, ge=128)
    historical_artifact_ids: tuple[str, ...] = ()


class DeliveryFile(Contract):
    path: str
    sha256: str
    size_bytes: int = Field(ge=0)
    media_type: str


class CompileReceipt(Contract):
    operation_id: str
    input_sha256: str
    environment_sha256: str
    status: Literal["succeeded", "failed"]
    files: tuple[DeliveryFile, ...]
    diagnostic: str | None = None


class ReportDeliveryBinding(Contract):
    target_id: str
    snapshot_id: str
    report_id: str | None
    report_review_id: str | None
    document_review: Literal["accepted", "rejected", "insufficient", "not_reviewed"]
    compile_status: Literal["succeeded", "failed", "not_run"]


class ResearchDeliveryManifest(Contract):
    schema_version: Literal["edara.research-delivery/v1"] = "edara.research-delivery/v1"
    run_id: str
    delivery_id: str
    reports: tuple[ReportDeliveryBinding, ...] = Field(min_length=1)
    scientific_states: dict[str, dict]
    document_review: Literal["accepted", "rejected", "insufficient", "not_reviewed"]
    compile_status: Literal["succeeded", "failed", "not_run"]
    delivery_status: Literal["complete", "incomplete"]
    historical_snapshot: bool
    files: tuple[DeliveryFile, ...]
    source_version: str
    accounting: dict
