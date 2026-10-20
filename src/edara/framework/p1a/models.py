"""P1a contracts: one paper, atoms/statements, relations, evidence map.

The P1a slice is deliberately smaller than the long-term evidence graph:
it proves the source-fidelity admission/review loop on one paper before
branches, nearest-work, or proposal generation are added.
"""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class AtomDraft(Contract):
    claim: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    conditions: tuple[str, ...] = ()
    effect: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()
    quote: str = Field(min_length=1)


class StatementDraft(Contract):
    claim: str = Field(min_length=1)
    dataset: str = ""
    metric: str = ""
    baseline: str = ""
    result: str = ""
    conditions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    quote: str = Field(min_length=1)


class AtomizerOutput(Contract):
    atoms: tuple[AtomDraft, ...] = ()
    statements: tuple[StatementDraft, ...] = ()


class RelationDraft(Contract):
    atom_id: str = Field(min_length=1)
    statement_id: str = Field(min_length=1)
    relation: Literal["supports", "contradicts", "bounds", "extends"]
    reason: str = Field(min_length=1)
    conditions: tuple[str, ...] = ()


class LinkerOutput(Contract):
    relations: tuple[RelationDraft, ...] = ()


class Finding(Contract):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ReviewDraft(Contract):
    target_kind: Literal["evidence", "relation", "paper"]
    target_id: str = Field(min_length=1)
    verdict: Literal["accepted", "accepted_with_limits", "insufficient", "rejected"]
    findings: tuple[Finding, ...] = ()


class ReviewerOutput(Contract):
    reviews: tuple[ReviewDraft, ...] = ()


class PolicyDecision(Contract):
    action: Literal["atomize", "link", "review", "write", "stop"]
    target: str | None = None
    reason: str = Field(min_length=1)


class PaperInfo(Contract):
    paper_id: str
    title: str
    raw_sha256: str
    source_path: str


class SectionInfo(Contract):
    section_id: str
    paper_id: str
    ordinal: int
    title: str
    text: str
    text_sha256: str
