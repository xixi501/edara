"""Independent assessment of research material, distinct from source faithfulness."""
from __future__ import annotations

from typing import Literal
from pydantic import Field
from .contracts import Contract

COVERAGE_DIMENSIONS = ("mechanism", "baseline", "conditions", "limitations", "counterevidence", "related_work")
SCIENTIFIC_COVERAGE_CONTRACT = "edara.scientific-coverage/v1"
MODULE_KINDS = ("problem", "method", "experiments", "results", "limitations", "related_work")
ModuleKind = Literal["problem", "method", "experiments", "results", "limitations", "related_work"]


class ExtractionModuleRequirement(Contract):
    source_id: str
    document_id: str
    module_ids: tuple[str, ...]


class ExtractionModuleCoverage(Contract):
    source_id: str
    document_id: str
    module_id: str = Field(min_length=1, description="Concrete source module, such as scale-conditioned embedding or evaluation protocol; not a required section count.")
    module_kind: ModuleKind
    status: Literal["extracted", "excluded", "pending", "parsing_limited"]
    reason: str = Field(min_length=1)
    span_ids: tuple[str, ...] = ()
    atom_keys: tuple[str, ...] = ()
    statement_keys: tuple[str, ...] = ()
    relation_keys: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = Field(default=(), description="Existing authorized current science objects reused after reading their exact source spans in this task; not newly authored objects.")


class SearchEvidenceRef(Contract):
    run_id: str
    search_id: str
    proof_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SearchResultScreening(Contract):
    run_id: str
    search_id: str
    record_id: str
    judgment: Literal["relevant", "excluded"]
    reason: str = Field(min_length=1)


class ScientificExploration(Contract):
    candidate_id: str
    candidate_version: int = Field(ge=1)
    candidate_content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    scope_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    time_range: str = Field(min_length=1)
    judgment: Literal["adequate", "gap", "limited"]
    reason: str = Field(min_length=1)
    search_refs: tuple[SearchEvidenceRef, ...]
    screenings: tuple[SearchResultScreening, ...]
    needed_fact: str | None = None


class ModuleCoverageJudgment(Contract):
    source_id: str
    document_id: str
    module_id: str = Field(min_length=1)
    module_kind: ModuleKind
    judgment: Literal["supporting", "contradictory", "gap", "deferred", "excluded"]
    reason: str = Field(min_length=1)
    span_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    needed_fact: str | None = None
    obligation_keys: tuple[str, ...] = ()


class SourceScreening(Contract):
    source_id: str
    judgment: Literal["relevant", "excluded"]
    reason: str = Field(min_length=1)
    span_ids: tuple[str, ...] = ()
    basis: Literal["read_spans", "catalog"] = "read_spans"


class CoverageDimension(Contract):
    dimension: Literal["mechanism", "baseline", "conditions", "limitations", "counterevidence", "related_work"]
    judgment: Literal["adequate", "gap", "deferred"]
    reason: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = ()
    needed_fact: str | None = None
    obligation_keys: tuple[str, ...] = ()


class MaterialCoverageReview(Contract):
    sources: tuple[SourceScreening, ...]
    dimensions: tuple[CoverageDimension, ...]
    exploration: ScientificExploration | None = Field(default=None, exclude_if=lambda value: value is None)
    module_coverage: tuple[ModuleCoverageJudgment, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
