"""Independent topic-alignment review panel."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..domain.review import PanelDecision, ReviewVote, aggregate
from ..p1a.db import Database, now
from .contract import TopicContract


SCHEMA = """
CREATE TABLE IF NOT EXISTS review_panels (
    panel_id TEXT PRIMARY KEY,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    status TEXT NOT NULL,
    aggregate_verdict TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_votes (
    vote_id TEXT PRIMARY KEY,
    panel_id TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    model_family TEXT NOT NULL,
    verdict TEXT NOT NULL,
    confidence REAL NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_arbitrations (
    arbitration_id TEXT PRIMARY KEY,
    panel_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

ALIGN_SYSTEM = """You are an independent Topic Alignment Reviewer. You do not write or improve the proposal.
You see the frozen TopicBrief (with RQ ids) and one candidate artifact.
Return exactly one JSON object:
{"verdict":"aligned|partially_aligned|misaligned|insufficient",
 "rq_coverage":{"rq-1":"direct|partial|missing"},
 "confidence":0.0,
 "findings":[{"code":"...","message":"...","rq_id":"rq-1"}],
 "required_changes":["..."]}
Rules:
- Judge whether the artifact actually answers the listed RQ, not whether it is well written.
- A central question that is missing must make the verdict misaligned.
- If evidence is insufficient to judge, return insufficient; do not guess.
- Do not invent RQ ids.
"""

EXPERIMENT_SYSTEM = """You are an independent Experiment Readiness Reviewer. You do not rewrite the proposal.
Judge whether the proposed experiment is identifiable, repeatable, feasible, and ethically bounded.
Return exactly one JSON object:
{"verdict":"aligned|partially_aligned|misaligned|insufficient",
 "confidence":0.0,
 "findings":[{"code":"...","message":"..."}],
 "required_changes":["..."]}
Block or revise if baseline/control, unit of analysis, repeats/power, data/model/API/GPU access,
leakage control, stop conditions, or ethics are missing.
"""

CLAIM_SYSTEM = """You are an independent Claim–Evidence Auditor. You do not improve the proposal.
For every claim, decide whether the supplied exact evidence supports it.
Return exactly one JSON object:
{"verdict":"aligned|partially_aligned|misaligned|insufficient",
 "confidence":0.0,
 "findings":[{"code":"...","message":"...","claim_index":0}],
 "required_changes":["..."]}
Use misaligned if any central claim is unsupported; partial if support is only indirect.
"""

MODE_PROMPTS = {"topic": ALIGN_SYSTEM, "experiment": EXPERIMENT_SYSTEM, "claim": CLAIM_SYSTEM}


class AlignmentReview(Contract):
    verdict: Literal["aligned", "partially_aligned", "misaligned", "insufficient"]
    rq_coverage: dict[str, str] = Field(default_factory=dict)
    confidence: float = Field(default=0.5, ge=0, le=1)
    findings: tuple[dict, ...] = ()
    required_changes: tuple[str, ...] = ()


class TopicReviewer:
    def __init__(self, client, *, reviewer: str = "topic-alignment", family: str = "unknown",
                 mode: str = "topic"):
        self.client = client
        self.reviewer = reviewer
        self.family = family
        self.mode = mode

    def review(self, contract: TopicContract, artifact: dict, *, kind: str, job_id: str) -> tuple[ReviewVote, AlignmentReview]:
        from ..domain.review_packet import project as project_packet
        packet = project_packet(contract, artifact, kind=kind)
        user = json.dumps(packet.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        raw = self.client.complete_json(MODE_PROMPTS[self.mode], user, job_id=job_id,
                                         kind=f"{self.mode}_alignment")
        try:
            review = AlignmentReview.model_validate(raw)
        except ValueError as error:
            db = getattr(self.client, "db", None)
            if db is not None:
                from ..execution.output_catalog import semantic_failure
                raise semantic_failure(db, self.client, error, "topic-alignment/v1") from error
            raise
        return ReviewVote(reviewer=self.reviewer, model_family=self.family, verdict=review.verdict,
                          confidence=review.confidence,
                          findings=tuple(str(item) for item in review.findings),
                          artifact_sha256=""), review


class AlignmentPanel:
    def __init__(self, db: Database, reviewers: list[TopicReviewer], *,
                 rubric_version: str = "topic-alignment-v1", kind: str = "p3_proposal",
                 arbiter: TopicReviewer | None = None):
        self.db = db
        self.reviewers = reviewers
        self.rubric_version = rubric_version
        self.kind = kind
        self.arbiter = arbiter
        self.db.conn.executescript(SCHEMA)
        self.db.conn.commit()

    def evaluate(self, contract: TopicContract, artifact: dict, *, kind: str, target_id: str,
                 artifact_sha256: str, job_id: str) -> dict:
        if not artifact_sha256:
            import hashlib
            artifact_sha256 = hashlib.sha256(json.dumps(artifact, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        if len(self.reviewers) < 3:
            raise FrameworkError("reviewer_missing", "alignment gate requires at least three independent reviewers")
        votes, reviews = [], []
        for index, reviewer in enumerate(self.reviewers):
            vote, review = reviewer.review(contract, artifact, kind=kind,
                                           job_id=f"{job_id}:alignment:{index}")
            votes.append(vote.model_copy(update={"artifact_sha256": artifact_sha256}))
            reviews.append(review.model_dump(mode="json"))
        decision = aggregate(votes)
        disagreement = any(vote.verdict != "misaligned" for vote in votes)
        if decision.verdict in {"partially_aligned", "misaligned"} and disagreement:
            if self.arbiter is not None:
                arb_vote, arb_review = self.arbiter.review(contract, artifact, kind=kind,
                                                           job_id=f"{job_id}:arbiter")
                votes.append(arb_vote.model_copy(update={"artifact_sha256": artifact_sha256}))
                reviews.append(arb_review.model_dump(mode="json"))
                decision = aggregate(votes)
            if decision.verdict != "aligned":
                decision = decision.model_copy(update={"verdict": "misaligned",
                                                       "reason": decision.reason + "; arbitration failed"})
        panel_id = f"panel-{target_id[:12]}-{artifact_sha256[:12]}"
        with self.db.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO review_panels(panel_id,target_kind,target_id,artifact_sha256,"
                         "rubric_version,status,aggregate_verdict,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         (panel_id, kind, target_id, artifact_sha256, self.rubric_version,
                          "complete", decision.verdict, now()))
            for index, vote in enumerate(votes):
                conn.execute("INSERT OR REPLACE INTO review_votes(vote_id,panel_id,reviewer,model_family,verdict,"
                             "confidence,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                             (f"{panel_id}:{index}", panel_id, vote.reviewer, vote.model_family, vote.verdict,
                              vote.confidence, json.dumps(reviews[index], ensure_ascii=False, sort_keys=True), now()))
        self.db.conn.commit()
        return {"panel_id": panel_id, "decision": decision.model_dump(mode="json"),
                "votes": [vote.model_dump(mode="json") for vote in votes]}
