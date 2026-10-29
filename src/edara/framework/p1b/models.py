"""P1b contracts: gap, nearest work, idea branch, critic, decision brief."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


GAP_MOTIFS = (
    "conflict", "unexplored_condition", "missing_bridge", "isolated_mechanism",
    "baseline_gap", "measurement_gap", "boundary_gap", "transfer_gap", "assumption_gap",
)
OPERATORS = ("transfer", "combine", "resolve_conflict", "boundary_test", "measurement", "substitute")
CRITIC_VERDICTS = ("accepted", "accepted_with_limits", "insufficient", "rejected")


class Contract(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class GapDraft(Contract):
    motif: Literal["conflict", "unexplored_condition", "missing_bridge", "isolated_mechanism", "baseline_gap", "measurement_gap", "boundary_gap", "transfer_gap", "assumption_gap"] = Field()
    claim: str = Field(min_length=8)
    conditions: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    search_query: str = Field(min_length=3)
    reason: str = Field(min_length=4)


class GapOutput(Contract):
    gaps: tuple[GapDraft, ...] = ()


class IdeaDraft(Contract):
    title: str = Field(min_length=4)
    operator: Literal["transfer", "combine", "resolve_conflict", "boundary_test", "measurement", "substitute"] = Field()
    mechanism: str = Field(min_length=8)
    prediction: str = Field(min_length=8)
    falsifier: str = Field(min_length=8)
    nearest_work_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()


class IdeatorOutput(Contract):
    ideas: tuple[IdeaDraft, ...] = ()


class CriticFinding(Contract):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class CriticOutput(Contract):
    verdict: Literal["accepted", "accepted_with_limits", "insufficient", "rejected"] = Field()
    scores: dict[str, int] = Field(default_factory=dict)
    findings: tuple[CriticFinding, ...] = ()
    reason: str = Field(min_length=4)


class EdgeCriticOutput(Contract):
    verdict: Literal["accepted", "accepted_with_limits", "insufficient", "rejected"] = Field()
    scores: dict[str, int] = Field(default_factory=dict)
    findings: tuple[CriticFinding, ...] = ()
    reason: str = Field(min_length=4)


class P1bPolicyDecision(Contract):
    action: Literal["find_gaps", "nearest_work", "ideate", "idea_work", "edge_critic", "critic", "compare", "promote", "brief", "stop"]
    target: str | None = None
    reason: str = Field(min_length=1)


class WorkItem(Contract):
    source: str
    external_id: str
    title: str
    authors: str = ""
    year: str = ""
    url: str
    abstract: str = ""
