"""P2 contracts: multi-paper graph, canonical nodes, gaps, ideas, methods."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from ..p1b.models import CriticFinding


RELATIONS = ("supports", "contradicts", "bounds", "extends", "alternative_to")
GAP_MOTIFS = (
    "conflict", "unexplored_condition", "missing_bridge", "isolated_mechanism",
    "baseline_gap", "measurement_gap", "boundary_gap", "transfer_gap", "assumption_gap",
)
OPERATORS = ("transfer", "combine", "resolve_conflict", "boundary_test", "measurement", "substitute")


class Contract(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class MechanismDraft(Contract):
    canonical: str = Field(min_length=3)
    aliases: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = Field(min_length=1)


class ConditionDraft(Contract):
    key: str = Field(min_length=2)
    normalized: str = Field(min_length=2)
    evidence_ids: tuple[str, ...] = Field(min_length=1)


class CanonicalOutput(Contract):
    mechanisms: tuple[MechanismDraft, ...] = ()
    conditions: tuple[ConditionDraft, ...] = ()


class CrossEdgeDraft(Contract):
    src_evidence: str = Field(min_length=1)
    dst_evidence: str = Field(min_length=1)
    relation: Literal["supports", "contradicts", "bounds", "extends", "alternative_to"]
    reason: str = Field(min_length=4)
    conditions: tuple[str, ...] = ()


class CrossOutput(Contract):
    edges: tuple[CrossEdgeDraft, ...] = ()


class P2GapDraft(Contract):
    motif: Literal["conflict", "unexplored_condition", "missing_bridge", "isolated_mechanism",
                   "baseline_gap", "measurement_gap", "boundary_gap", "transfer_gap", "assumption_gap"]
    claim: str = Field(min_length=8)
    evidence_ids: tuple[str, ...] = Field(min_length=2)
    mechanism_ids: tuple[str, ...] = ()
    conditions: tuple[str, ...] = ()
    reason: str = Field(min_length=4)
    rq_ids: tuple[str, ...] = ()


class P2GapOutput(Contract):
    gaps: tuple[P2GapDraft, ...] = ()


class ExperimentCard(Contract):
    hypothesis: str = Field(min_length=8)
    manipulation: str = Field(min_length=8)
    conditions: tuple[str, ...] = Field(min_length=2)
    baseline: tuple[str, ...] = Field(min_length=1)
    primary_outcome: str = Field(min_length=3)
    data: tuple[str, ...] = Field(min_length=1)
    repetitions: int = Field(ge=2, le=100)
    analysis_unit: str = Field(min_length=2)
    resource_envelope: str = Field(min_length=3)


class P2IdeaDraft(Contract):
    title: str = Field(min_length=4)
    gap_id: str = Field(min_length=1)
    operator: Literal["transfer", "combine", "resolve_conflict", "boundary_test", "measurement", "substitute"]
    mechanism: str = Field(min_length=8)
    prediction: str = Field(min_length=8)
    falsifier: str = Field(min_length=8)
    evidence_ids: tuple[str, ...] = ()
    mechanism_ids: tuple[str, ...] = ()
    rq_ids: tuple[str, ...] = ()
    experiment: "ExperimentCard | None" = None


class P2IdeaOutput(Contract):
    ideas: tuple[P2IdeaDraft, ...] = ()


class MethodDraft(Contract):
    title: str = Field(min_length=4)
    steps: tuple[str, ...] = Field(min_length=1)
    validation: tuple[str, ...] = Field(min_length=1)
    risks: tuple[str, ...] = ()
    required_evidence: tuple[str, ...] = ()


class MethodOutput(Contract):
    methods: tuple[MethodDraft, ...] = ()


class MethodCriticOutput(Contract):
    verdict: Literal["accepted", "accepted_with_limits", "insufficient", "rejected"] = Field()
    scores: dict[str, int] = Field(default_factory=dict)
    findings: tuple[CriticFinding, ...] = ()
    reason: str = Field(min_length=4)


class P2PolicyDecision(Contract):
    action: Literal["ingest", "atomize", "link", "review", "canonicalize", "cross_edges",
                    "find_gaps", "ideate", "critic", "decide", "method", "method_review", "brief", "stop"]
    target: str | None = None
    reason: str = Field(min_length=1)
