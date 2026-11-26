"""Read-only mission state and policy decisions over an existing workspace."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

from ..storage.readonly import open_readonly_sqlite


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
    research_protocol: bool = False
    research_blockers: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def inspect(workspace: str | Path, *, readonly_static: bool = False) -> MissionState:
    db = Path(workspace) / "research.db"
    if not db.exists():
        raise FileNotFoundError(str(db))
    conn = open_readonly_sqlite(db, readonly_static=readonly_static)
    try:
        papers = conn.execute("SELECT COUNT(*) FROM p2_corpus").fetchone()[0] if _has(conn, "p2_corpus") else 0
        if _has(conn, "p2_corpus"):
            evidence = conn.execute("SELECT COUNT(*) FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                                    "WHERE e.status='admitted'").fetchone()[0]
        else:
            evidence = conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0]
        from . import research_rounds
        fresh = research_rounds.processing_scope(conn)
        if fresh:
            current_papers = {item[0] for item in conn.execute("SELECT paper_id FROM papers")
                              if research_rounds.allows_paper(conn,item[0])}
            papers = len(current_papers)
            evidence = sum(item[0] in current_papers for item in conn.execute("SELECT paper_id FROM evidence WHERE status='admitted'"))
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
        if fresh:
            p4b_reports = pending = 0
        trigger = None
        stale = bool(p3_proposal and ((p2_promoted and p3_promoted and p2_promoted != p3_promoted)
                                      or (p2_method and p3_method and p2_method != p3_method)))
        research_protocol, blockers = False, []
        if _has(conn, "research_versions"):
            from ..research.service import ResearchService
            svc = ResearchService(conn)
            snapshot = svc.snapshot()
            research_protocol = snapshot["topic_contract"] is not None
            if research_protocol:
                artifacts = snapshot["artifacts"]
                selection = snapshot["current_selection"]
                selected = next((item for item in artifacts
                                 if selection and item["version_id"] == selection["version_id"]), None)
                if selected is None or selected["eligibility"]["qualification"] != "eligible":
                    blockers.append("candidate_selection_or_review_required")
                    selected = None
                p2_promoted = selected["version_id"] if selected else None
                methods = [item for item in artifacts if item["kind"] == "method" and selected and
                           selected["version_id"] in {d["version_id"] for d in item["dependencies"]}]
                method = max(methods, key=lambda item: item["created_at"]) if methods else None
                if method is None or method["eligibility"]["qualification"] != "eligible":
                    blockers.append("method_design_or_review_required")
                    method = None
                p2_method = method["version_id"] if method else None
                p2_brief = False
                if method and _has(conn, "p2_briefs"):
                    for row in conn.execute("SELECT content_json FROM p2_briefs"):
                        brief = json.loads(row[0])
                        p2_brief |= (brief.get("idea_version_id") == p2_promoted and
                                     brief.get("method_version_id") == p2_method)
                proposals = [item for item in artifacts if item["kind"] == "proposal"]
                matching = [item for item in proposals if method and method["version_id"] in
                            {d["version_id"] for d in item["dependencies"]}]
                proposal = max(matching, key=lambda item: item["created_at"]) if matching else None
                p3_proposal = proposal["version_id"] if proposal else None
                p3_method, p3_promoted = (p2_method, p2_promoted) if proposal else (None, None)
                p3_status = proposal["eligibility"]["qualification"] if proposal else None
                p3_review = "accepted_with_limits" if p3_status == "eligible" else None
                stale = bool(proposals and (not proposal or p3_status == "stale"))
                if not proposal or p3_status != "eligible":
                    blockers.append("proposal_design_or_review_required")
                if not p2_brief:
                    blockers.append("current_decision_brief_required")
                if stale:
                    p4b_reports = 0
        return MissionState(papers=papers, evidence=evidence, p2_brief=p2_brief,
                            p2_promoted=p2_promoted, p2_method=p2_method, p3_proposal=p3_proposal,
                            p3_promoted=p3_promoted, p3_method=p3_method, p3_review=p3_review,
                            p3_status=p3_status, p4b_reports=p4b_reports, pending_supplements=pending,
                            trigger=trigger, stale_p3=stale, research_protocol=research_protocol,
                            research_blockers=tuple(blockers))
    finally:
        conn.close()


def decide(state: MissionState) -> dict:
    if state.papers == 0:
        return {"action": "run_scout", "reason": "Corpus is empty", "new_version": False}
    if not state.p2_brief:
        return {"action": "run_p2", "reason": "P2 brief/method is missing", "new_version": False}
    if state.pending_supplements:
        return {"action": "wait_supplement", "reason": "A supplement request is already pending", "new_version": False}
    if state.stale_p3:
        return {"action": "run_p3", "reason": "P3 proposal does not match current P2 graph", "new_version": True}
    if not state.p3_proposal:
        return {"action": "run_p3", "reason": "No P3 proposal exists", "new_version": False}
    if not state.p3_review:
        return {"action": "run_p3", "reason": "Latest P3 proposal has no review", "new_version": False}
    if state.p4b_reports == 0:
        return {"action": "run_p4b", "reason": "No P4b report exists", "new_version": False}
    return {"action": "stop", "reason": "P2, P3 and P4b are present and consistent", "new_version": False}


def plan(workspace: str | Path, *, readonly_static: bool = False) -> dict:
    from .research_observation import build
    observation = build(workspace, readonly_static=readonly_static)
    return {"schema_version": "policy-research/v1", "state": observation["research"],
            "observation": observation, "decision": None,
            "legal_actions": observation["legal_actions"], "status": "awaiting_policy_decision"}
