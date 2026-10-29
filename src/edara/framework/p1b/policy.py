"""P1b commander: explicit small action sequence over one P1a paper map."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..p1a.db import Database
from .models import P1bPolicyDecision


@dataclass(frozen=True)
class P1bState:
    paper_id: str
    gaps: int
    gaps_needing_work: int
    gap_attempted: bool
    ideas: int
    ideas_needing_work: int
    reviewed_ideas: int
    edges: int
    reviewed_edges: int
    comparison: int
    promoted: int
    brief: int

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode("utf-8")).hexdigest()


def load_state(db: Database, paper_id: str) -> P1bState:
    def count(sql: str, params=()):
        row = db.fetchone(sql, params)
        return int(row["n"] if row else 0)

    return P1bState(
        paper_id=paper_id,
        gaps=count("SELECT COUNT(*) n FROM p1b_gaps WHERE paper_id=?", (paper_id,)),
        gaps_needing_work=count("SELECT COUNT(*) n FROM p1b_gaps WHERE paper_id=? AND nearest_work_done=0", (paper_id,)),
        gap_attempted=db.meta_get("p1b_gaps_attempted") == "1",
        ideas=count("SELECT COUNT(*) n FROM p1b_ideas"),
        ideas_needing_work=count("SELECT COUNT(*) n FROM p1b_ideas WHERE nearest_work_done=0"),
        reviewed_ideas=count("SELECT COUNT(DISTINCT target_id) n FROM reviews WHERE target_kind='idea'"),
        edges=count("SELECT COUNT(*) n FROM relations WHERE status='admitted'"),
        reviewed_edges=count("SELECT COUNT(DISTINCT target_id) n FROM reviews WHERE target_kind='relation' "
                             "AND reviewer='independent-critic/v1'"),
        comparison=count("SELECT COUNT(*) n FROM p1b_comparisons"),
        promoted=count("SELECT COUNT(*) n FROM p1b_branches WHERE status='promoted'"),
        brief=count("SELECT COUNT(*) n FROM p1b_briefs"),
    )


class P1bPolicy:
    def choose(self, state: P1bState) -> P1bPolicyDecision:
        if state.gaps == 0 and not state.gap_attempted:
            return P1bPolicyDecision(action="find_gaps", target=state.paper_id,
                                     reason="No gap has been proposed from the admitted evidence.")
        if state.gaps == 0 and state.gap_attempted:
            return P1bPolicyDecision(action="stop", target=None,
                                     reason="GapFinder produced no grounded gap; P1b cannot proceed.")
        if state.gaps_needing_work > 0:
            return P1bPolicyDecision(action="nearest_work", target=state.paper_id,
                                     reason="At least one gap has no nearest-work search attempt.")
        if state.ideas == 0:
            return P1bPolicyDecision(action="ideate", target=state.paper_id,
                                     reason="A grounded gap exists but no idea branch has been spawned.")
        if state.ideas_needing_work > 0:
            return P1bPolicyDecision(action="idea_work", target=state.paper_id,
                                     reason="Every idea needs its own nearest-work lookup, not only the gap lookup.")
        if state.reviewed_edges < state.edges:
            return P1bPolicyDecision(action="edge_critic", target=state.paper_id,
                                     reason="Admitted evidence relations need an independent semantic Critic.")
        if state.reviewed_ideas < state.ideas:
            return P1bPolicyDecision(action="critic", target=state.paper_id,
                                     reason="Every idea needs an independent Critic review before comparison.")
        if state.comparison == 0:
            return P1bPolicyDecision(action="compare", target=state.paper_id,
                                     reason="Both idea branches are reviewed; compare them.")
        if state.promoted == 0:
            return P1bPolicyDecision(action="promote", target=state.paper_id,
                                     reason="A comparison exists; promote one branch and preserve the other as pruned.")
        if state.brief == 0:
            return P1bPolicyDecision(action="brief", target=state.paper_id,
                                     reason="Promotion is complete; assemble the Decision Brief.")
        return P1bPolicyDecision(action="stop", target=None, reason="Decision Brief is complete.")
