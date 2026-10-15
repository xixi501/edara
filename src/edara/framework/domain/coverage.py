"""Independent assessment of research material, distinct from source faithfulness."""
from __future__ import annotations

from typing import Literal
from pydantic import Field
from .contracts import Contract

COVERAGE_DIMENSIONS = ("mechanism", "baseline", "conditions", "limitations", "counterevidence", "related_work")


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
