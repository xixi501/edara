"""P3 contracts: readable Proposal and final traceability review."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ClaimDraft(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    section: str = Field(min_length=2)
    text: str = Field(min_length=4)
    evidence_ids: tuple[str, ...] = ()


class ProposalDraft(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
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


class RubricRating(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    criterion_id: str = Field(min_length=2)
    level: Literal["not_met", "major_gap", "stage_adequate", "well_supported", "pending", "not_applicable"]
    note: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = ()


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class FinalReview(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    verdict: Literal["accepted", "accepted_with_limits", "incomplete", "rejected"]
    scores: dict[str, int] = Field(default_factory=dict)
    rubric_version: str = "v1"
    rubric_ratings: tuple[RubricRating, ...] = ()
    findings: tuple[ReviewFinding, ...] = ()
    reason: str = Field(min_length=4)


class ProposalView(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    proposal_id: str
    status: str
    title: str
    claims: int
    evidence: int
    review: str | None = None
