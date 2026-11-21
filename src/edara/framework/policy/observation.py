"""Build the bounded observation shown to the Policy model."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .state import inspect
from ..p2.supplement import _passes_gate
from ..topic.service import read as read_topic


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _allowed(state, allow_new_version: bool, *, uploads: int = 0, candidates: int = 0,
             brief: dict | None = None, coverage: dict | None = None,
             min_papers: int = 3, max_papers: int = 12, has_topic: bool = False,
             skip_optional: bool = False) -> list[dict]:
    roles = []
    if has_topic and brief is None and uploads == 0:
        roles.append({"role": "plan_topic", "new_version": False, "reason": "topic has no search brief"})
    if uploads:
        roles.append({"role": "intake", "new_version": False, "reason": "uploaded papers are not ingested"})
    if candidates:
        roles.append({"role": "admit", "new_version": False, "reason": "reference candidates are waiting"})
    sufficient = bool(coverage and coverage.get("sufficient"))
    unavailable = bool(coverage and "coverage judge unavailable" in str(coverage.get("reason", "")))
    if brief is not None and state.papers < max_papers and not unavailable and (
            not sufficient or state.papers < min_papers):
        roles.append({"role": "scout", "new_version": False, "reason": "coverage is not sufficient"})
    if not state.p2_brief and state.papers > 0 and (
            (brief is not None and state.papers >= min_papers) or not has_topic):
        roles.append({"role": "p2", "new_version": False,
                      "coverage_sufficient": sufficient,
                      "reason": ("corpus meets the paper floor; coverage gap can be accepted with audit"
                                 if not sufficient else "corpus meets the coverage floor")
                      if brief is not None else "legacy P2 corpus"})
    if state.p2_brief and (not state.stale_p3 or allow_new_version) and (not state.p3_proposal or not state.p3_review or
                           (state.stale_p3 and allow_new_version)):
        roles.append({"role": "p3", "new_version": bool(state.stale_p3 or (state.p3_proposal and state.p3_review)),
                      "reason": "P3 is missing, unreviewed, or explicitly allowed to refresh"})
    if not skip_optional and state.p3_review and state.p4b_reports == 0:
        roles.append({"role": "p4b", "new_version": False, "reason": "reviewed P3 has no baseline"})
    if not skip_optional and state.pending_supplements:
        roles.append({"role": "supplement", "new_version": False, "reason": "one pending request"})
    return roles


def target_detail(workspace: str | Path, target: str, *, limit: int = 8) -> dict:
    conn = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        from .research_observation import detail
        return detail(conn, target)
    finally:
        conn.close()


def build_legacy(workspace: str | Path, *, budget_microusd: int, allow_new_version: bool,
          recent_steps: list[dict] | None = None, spent_microusd: int | None = None,
          skip_optional: bool = False) -> dict:
    with sqlite3.connect((Path(workspace) / "research.db").resolve().as_uri()+"?mode=ro",uri=True) as scoped:
        from .research_rounds import processing_scope
        if processing_scope(scoped):
            from ..domain.contracts import FrameworkError
            raise FrameworkError("research_round_protocol_required", "Fresh research rounds use the scoped research observation, not the retired stage view")
    state = inspect(workspace)
    topic = read_topic(workspace)
    uploads = len(topic.get("documents") or [])
    candidates = []
    conn0 = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
    conn0.row_factory = sqlite3.Row
    corpus = []
    rejected_candidates = []
    off_scope = []
    last_audit = None
    try:
        if _has(conn0, "scout_hits"):
            candidates = [dict(row) for row in conn0.execute(
                "SELECT hit_id,title,abstract,source,relevance,status FROM scout_hits "
                "WHERE admission_status IS NULL AND relevance >= 3 ORDER BY relevance DESC, rowid LIMIT 16")]
            query = topic.get("topic") or ""
            candidates = [item for item in candidates
                          if _passes_gate(query, item.get("title", ""), item.get("abstract", ""))][:8]
            rejected_candidates = [dict(row) for row in conn0.execute(
                "SELECT hit_id,title,relevance,admission_status FROM scout_hits "
                "WHERE admission_status IN ('admission_failed','rejected') OR status='rejected' "
                "ORDER BY rowid DESC LIMIT 8")]
        if _has(conn0, "p2_corpus"):
            corpus = [dict(row) for row in conn0.execute(
                "SELECT paper_id,title FROM p2_corpus ORDER BY rowid LIMIT 30")]
        if _has(conn0, "p2_excluded_papers"):
            off_scope = [dict(row) for row in conn0.execute(
                "SELECT paper_id,reason FROM p2_excluded_papers ORDER BY rowid DESC LIMIT 10")]
        if _has(conn0, "policy_steps"):
            row = conn0.execute("SELECT audit_json FROM policy_steps "
                                "WHERE audit_json IS NOT NULL ORDER BY rowid DESC LIMIT 1").fetchone()
            if row:
                try:
                    last_audit = json.loads(row["audit_json"])
                except Exception:
                    last_audit = None
        if uploads:
            uploads = max(0, uploads - int(conn0.execute(
                "SELECT COUNT(*) n FROM p2_corpus WHERE reference_id LIKE 'upload-%'").fetchone()[0] or 0))
    finally:
        conn0.close()
    brief = None
    coverage = None
    conn1 = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
    conn1.row_factory = sqlite3.Row
    try:
        if _has(conn1, "topic_briefs"):
            row = conn1.execute("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1").fetchone()
            brief = json.loads(row["content_json"]) if row else None
        if _has(conn1, "coverage_assessments"):
            row = conn1.execute("SELECT content_json FROM coverage_assessments ORDER BY rowid DESC LIMIT 1").fetchone()
            coverage = json.loads(row["content_json"]) if row else None
    finally:
        conn1.close()
    min_papers = int((brief or {}).get("min_papers") or 3)
    max_papers = int((brief or {}).get("max_papers") or 12)
    if state.papers >= max_papers:
        candidates = []
    allowed = _allowed(state, allow_new_version, uploads=uploads, candidates=len(candidates),
                       brief=brief, coverage=coverage, min_papers=min_papers, max_papers=max_papers,
                       has_topic=bool(topic.get("topic")), skip_optional=skip_optional)
    if spent_microusd is None:
        conn = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
        try:
            from ..execution.service import RuntimeService
            budget = RuntimeService(conn).budget("topic")
            spent = int(budget["settled_cost_microusd"]) + int(budget["outstanding_hold_microusd"])
        finally:
            conn.close()
    else:
        spent = int(spent_microusd)
    value = {
        "workspace": str(Path(workspace)),
        "state": state.to_dict(),
        "topic": {"text": topic.get("topic"), "mode": topic.get("mode"), "uploads_pending": uploads},
        "topic_brief": brief,
        "coverage": coverage,
        "coverage_unavailable": bool(coverage and "coverage judge unavailable" in str(coverage.get("reason", ""))),
        "candidates": candidates,
        "corpus": corpus,
        "rejected_candidates": rejected_candidates,
        "off_scope_papers": off_scope,
        "last_audit": last_audit,
        "research_blockers": list(state.research_blockers),
        "allowed": allowed,
        "constraints": {"allow_new_version": allow_new_version, "max_steps": None,
                        "skip_optional": skip_optional,
                        "budget_microusd": int(budget_microusd), "out_of_scope_papers": []},
        "budget": {"spent_microusd": spent, "remaining_microusd": max(0, int(budget_microusd) - spent)},
        "recent_steps": (recent_steps or [])[-5:],
    }
    value["observation_sha256"] = _sha(value)
    return value


def build(workspace, *, budget_microusd=0, allow_new_version=False, recent_steps=None,
          spent_microusd=None, skip_optional=False, research_protocol=True, protocol="research/offers-v2",
          search_limits=None, search_sources=None, research_scope=None,
          offline_policy_unconfigured: bool = False):
    if not research_protocol:
        return build_legacy(workspace, budget_microusd=budget_microusd,
                            allow_new_version=allow_new_version, recent_steps=recent_steps,
                            spent_microusd=spent_microusd, skip_optional=skip_optional)
    from .research_observation import build as research_build
    return research_build(workspace, budget_microusd=budget_microusd, recent_steps=recent_steps,
                          spent_microusd=spent_microusd, protocol=protocol, search_limits=search_limits,
                          search_sources=search_sources, research_scope=research_scope,
                          offline_policy_unconfigured=offline_policy_unconfigured)
