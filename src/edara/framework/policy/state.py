"""Read-only mission state and policy decisions over an existing workspace."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class MissionState:
    papers: int
    evidence: int
    p2_brief: bool
    p2_promoted: str | None
    p2_method: str | None
    p3_proposal: str | None
    p3_promoted: str | None
    p3_method: str | None
    p3_review: str | None
    p3_status: str | None
    p4b_reports: int
    pending_supplements: int
    trigger: str | None
    stale_p3: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def inspect(workspace: str | Path) -> MissionState:
    db = Path(workspace) / "research.db"
    if not db.exists():
        raise FileNotFoundError(str(db))
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        papers = conn.execute("SELECT COUNT(*) FROM p2_corpus").fetchone()[0] if _has(conn, "p2_corpus") else 0
        if _has(conn, "p2_corpus"):
            evidence = conn.execute("SELECT COUNT(*) FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                                    "WHERE e.status='admitted'").fetchone()[0]
        else:
            evidence = conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0]
        p2_brief = conn.execute("SELECT COUNT(*) FROM p2_briefs").fetchone()[0] > 0 if _has(conn, "p2_briefs") else False
        p2_promoted = p2_method = None
        if _has(conn, "p2_branches"):
            row = conn.execute("SELECT branch_id FROM p2_branches WHERE status='promoted' AND artifact_kind='idea' "
                               "ORDER BY rowid DESC LIMIT 1").fetchone()
            p2_promoted = row[0] if row else None
        if _has(conn, "p2_methods"):
            row = conn.execute("SELECT method_id FROM p2_methods ORDER BY rowid DESC LIMIT 1").fetchone()
            p2_method = row[0] if row else None
        p3_proposal = p3_promoted = p3_method = p3_review = p3_status = None
        if _has(conn, "p3_proposals"):
            row = conn.execute("SELECT proposal_id,promoted_branch_id,method_id,status FROM p3_proposals "
                               "ORDER BY rowid DESC LIMIT 1").fetchone()
            if row:
                p3_proposal, p3_promoted, p3_method, p3_status = row
                review = conn.execute("SELECT verdict FROM reviews WHERE target_kind='p3_proposal' "
                                      "AND target_id=? ORDER BY rowid DESC LIMIT 1", (p3_proposal,)).fetchone()
                p3_review = review[0] if review else None
        p4b_reports = conn.execute("SELECT COUNT(*) FROM p4b_reports").fetchone()[0] if _has(conn, "p4b_reports") else 0
        pending = conn.execute("SELECT COUNT(*) FROM p2_supplement_requests WHERE status IN ('proposed','running')").fetchone()[0] \
            if _has(conn, "p2_supplement_requests") else 0
        trigger = None
        stale = bool(p3_proposal and ((p2_promoted and p3_promoted and p2_promoted != p3_promoted)
                                      or (p2_method and p3_method and p2_method != p3_method)))
        return MissionState(papers=papers, evidence=evidence, p2_brief=p2_brief,
                            p2_promoted=p2_promoted, p2_method=p2_method, p3_proposal=p3_proposal,
                            p3_promoted=p3_promoted, p3_method=p3_method, p3_review=p3_review,
                            p3_status=p3_status, p4b_reports=p4b_reports, pending_supplements=pending,
                            trigger=trigger, stale_p3=stale)
    finally:
        conn.close()


def decide(state: MissionState) -> dict:
    if state.papers == 0:
        return {"action": "run_scout", "reason": "Corpus is empty", "new_version": False}
    if not state.p2_brief:
        return {"action": "run_p2", "reason": "P2 brief/method is missing", "new_version": False}
    if state.pending_supplements:
        return {"action": "wait_supplement", "reason": "A supplement request is already pending", "new_version": False}
    if not state.p3_proposal:
        return {"action": "run_p3", "reason": "No P3 proposal exists", "new_version": False}
    if state.stale_p3:
        return {"action": "run_p3", "reason": "P3 proposal does not match current P2 graph", "new_version": True}
    if not state.p3_review:
        return {"action": "run_p3", "reason": "Latest P3 proposal has no review", "new_version": False}
    if state.p4b_reports == 0:
        return {"action": "run_p4b", "reason": "No P4b report exists", "new_version": False}
    return {"action": "stop", "reason": "P2, P3 and P4b are present and consistent", "new_version": False}


def plan(workspace: str | Path) -> dict:
    state = inspect(workspace)
    return {"state": state.to_dict(), "decision": decide(state)}
