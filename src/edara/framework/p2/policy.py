"""P2 policy: corpus ingest -> per-paper evidence -> cross-paper graph ->
gaps -> ideas -> critic -> promote/merge/prune -> method -> brief."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..p1a.db import Database
from .models import P2PolicyDecision
from ..domain.contracts import FrameworkError
from .state import service, selected_idea, selected_method


@dataclass(frozen=True)
class P2State:
    corpus: int
    target_papers: int
    unatomized: int
    link_pending: int
    review_pending: int
    mechanisms: int
    cross_edges: int
    gaps: int
    gap_attempted: bool
    ideas: int
    reviewed_ideas: int
    promoted: int
    methods: int
    method_reviews: int
    review_batches: int
    briefs: int

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode("utf-8")).hexdigest()


def load_state(db: Database, target_papers: int) -> P2State:
    def n(sql, params=()):
        row = db.fetchone(sql, params)
        return int(row["n"] if row else 0)

    papers = [row["paper_id"] for row in db.fetchall("SELECT paper_id FROM p2_corpus ORDER BY rowid")]
    link_pending = sum(1 for paper_id in papers if db.meta_get("p2_link_done:" + paper_id) != "1")
    review_pending = sum(1 for paper_id in papers if db.meta_get("p2_review_done:" + paper_id) != "1")
    svc = service(db)
    reviewed = 0
    for item in db.fetchall("SELECT idea_id FROM p2_ideas"):
        version = svc.head(item["idea_id"])
        if version and db.fetchone("SELECT 1 FROM reviews WHERE target_kind='p2_idea' AND target_id=? "
                                   "AND target_sha256=? AND reviewer='r1-derived-summary/v1'",
                                   (item["idea_id"], version["content_hash"])):
            reviewed += 1
    selected = method = None
    try:
        selected = selected_idea(db)
        method = selected_method(db, require_eligible=False)
    except FrameworkError:
        pass
    method_reviewed = bool(method and db.fetchone(
        "SELECT 1 FROM reviews WHERE target_kind='p2_method' AND target_id=? "
        "AND target_sha256=? AND reviewer='r1-derived-summary/v1'",
        (method["artifact_id"], method["content_hash"])))
    briefs = 0
    if selected and method:
        for row in db.fetchall("SELECT content_json FROM p2_briefs"):
            brief = json.loads(row["content_json"])
            briefs += int(brief.get("idea_version_id") == selected["version_id"] and
                          brief.get("method_version_id") == method["version_id"])
    return P2State(
        corpus=len(papers), target_papers=target_papers,
        unatomized=n("SELECT COUNT(*) n FROM sections s JOIN p2_corpus c ON c.paper_id=s.paper_id "
                     "WHERE s.selected=1 AND s.atomized=0"),
        link_pending=link_pending, review_pending=review_pending,
        mechanisms=n("SELECT COUNT(*) n FROM p2_mechanisms"),
        cross_edges=n("SELECT COUNT(*) n FROM p2_cross_edges WHERE status='admitted'"),
        gaps=n("SELECT COUNT(*) n FROM p2_gaps"),
        gap_attempted=db.meta_get("p2_gaps_attempted") == "1",
        ideas=n("SELECT COUNT(*) n FROM p2_ideas"),
        reviewed_ideas=reviewed,
        promoted=int(selected is not None),
        methods=int(method is not None),
        method_reviews=int(method_reviewed),
        review_batches=n("SELECT COUNT(*) n FROM p2_review_batches"),
        briefs=briefs,
    )


class P2Policy:
    def choose(self, state: P2State) -> P2PolicyDecision:
        if state.corpus < state.target_papers:
            return P2PolicyDecision(action="ingest", reason="Corpus is not fully ingested.")
        if state.unatomized > 0:
            return P2PolicyDecision(action="atomize", reason="Selected sections still need source-bound extraction.")
        if state.link_pending > 0:
            return P2PolicyDecision(action="link", reason="A paper has not had a within-paper link attempt.")
        if state.review_pending > 0:
            return P2PolicyDecision(action="review", reason="A paper has not had a source-fidelity review.")
        if state.mechanisms == 0:
            return P2PolicyDecision(action="canonicalize", reason="Cross-paper canonical mechanisms are missing.")
        if state.cross_edges == 0:
            return P2PolicyDecision(action="cross_edges", reason="No cross-paper evidence edge has been proposed.")
        if state.gaps == 0 and not state.gap_attempted:
            return P2PolicyDecision(action="find_gaps", reason="No multi-paper gap has been proposed.")
        if state.gaps == 0 and state.gap_attempted:
            return P2PolicyDecision(action="stop", reason="No grounded multi-paper gap; P2 cannot proceed.")
        if state.ideas == 0:
            return P2PolicyDecision(action="ideate", reason="A multi-paper gap exists but no idea branch has been spawned.")
        if state.reviewed_ideas < state.ideas:
            return P2PolicyDecision(action="critic", reason="Every P2 idea needs an independent Critic review.")
        if state.promoted == 0:
            return P2PolicyDecision(action="decide", reason="Reviewed ideas need merge/promote/prune.")
        if state.methods == 0:
            return P2PolicyDecision(action="method", reason="A promoted direction needs one Method/Validation Plan.")
        if state.method_reviews == 0:
            return P2PolicyDecision(action="method_review", reason="The Method/Plan needs an independent Critic review and batch.")
        if state.briefs == 0:
            return P2PolicyDecision(action="brief", reason="The multi-paper Decision Brief is not assembled.")
        return P2PolicyDecision(action="stop", reason="P2 Decision Brief is complete.")
