"""Deterministic aggregation for independent review panels."""
from __future__ import annotations

import math
from typing import Literal

from pydantic import Field

from .contracts import Contract


Verdict = Literal["aligned", "partially_aligned", "misaligned", "insufficient"]


class ReviewVote(Contract):
    reviewer: str = Field(min_length=1, max_length=120)
    model_family: str = Field(default="unknown", max_length=80)
    verdict: Verdict
    confidence: float = Field(default=0.5, ge=0, le=1)
    findings: tuple[str, ...] = ()
    artifact_sha256: str = ""


class PanelDecision(Contract):
    verdict: Verdict
    votes: int
    aligned: int
    partial: int
    misaligned: int
    arbitration_required: bool
    reason: str


def aggregate(votes: list[ReviewVote]) -> PanelDecision:
    if not votes:
        return PanelDecision(verdict="insufficient", votes=0, aligned=0, partial=0,
                             misaligned=0, arbitration_required=True,
                             reason="no reviewer vote; the gate cannot pass")
    aligned = sum(vote.verdict == "aligned" for vote in votes)
    partial = sum(vote.verdict == "partially_aligned" for vote in votes)
    misaligned = sum(vote.verdict == "misaligned" for vote in votes)
    insufficient = sum(vote.verdict == "insufficient" for vote in votes)
    if misaligned:
        return PanelDecision(verdict="misaligned", votes=len(votes), aligned=aligned, partial=partial,
                             misaligned=misaligned, arbitration_required=False,
                             reason="at least one reviewer found the artifact misaligned")
    needed = math.ceil(len(votes) / 2)
    if aligned >= needed and insufficient == 0:
        return PanelDecision(verdict="aligned", votes=len(votes), aligned=aligned, partial=partial,
                             misaligned=0, arbitration_required=False,
                             reason=f"{aligned}/{len(votes)} aligned; no misaligned vote")
    if partial or insufficient:
        return PanelDecision(verdict="partially_aligned", votes=len(votes), aligned=aligned, partial=partial,
                             misaligned=0, arbitration_required=True,
                             reason="no misaligned vote; revision/arbitration required")
    return PanelDecision(verdict="partially_aligned", votes=len(votes), aligned=aligned, partial=partial,
                         misaligned=0, arbitration_required=True,
                         reason="no aligned majority; arbitration required")
