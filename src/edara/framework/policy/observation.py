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


def _allowed(state, allow_new_version: bool, *, uploads: int = 0, candidates: int = 0) -> list[dict]:
    roles = []
    if uploads:
        roles.append({"role": "intake", "new_version": False, "reason": "uploaded papers are not ingested"})
    if state.papers == 0 and not uploads:
        roles.append({"role": "scout", "new_version": False, "reason": "corpus is empty"})
    if candidates:
        roles.append({"role": "admit", "new_version": False, "reason": "reference candidates are waiting"})
    if not state.p2_brief and state.papers > 0:
        roles.append({"role": "p2", "new_version": False, "reason": "P2 brief/method missing"})
    if state.p2_brief:
        roles.append({"role": "p3", "new_version": allow_new_version and (state.stale_p3 or not state.p3_proposal),
                      "reason": "new version only if explicitly allowed" if (state.stale_p3 or not state.p3_proposal) else "P2 is complete"})
    if state.p3_review and state.p4b_reports == 0:
        roles.append({"role": "p4b", "new_version": False, "reason": "reviewed P3 has no baseline"})
    if state.pending_supplements:
        roles.append({"role": "supplement", "new_version": False, "reason": "one pending request"})
    return roles


def target_detail(workspace: str | Path, target: str, *, limit: int = 8) -> dict:
    conn = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if target.startswith("gap") and _has(conn, "p2_gaps"):
            row = conn.execute("SELECT gap_id,motif,claim,evidence_ids,status FROM p2_gaps WHERE gap_id=?", (target,)).fetchone()
            return {"kind": "gap", "item": dict(row) if row else None}
        if target.startswith("idea") and _has(conn, "p2_ideas"):
            row = conn.execute("SELECT idea_id,title,mechanism,prediction,falsifier,status FROM p2_ideas WHERE idea_id=?",
                               (target,)).fetchone()
            return {"kind": "idea", "item": dict(row) if row else None}
        if target.startswith("p3prop") and _has(conn, "p3_proposals"):
            row = conn.execute("SELECT proposal_id,title,status,content_sha256 FROM p3_proposals WHERE proposal_id=?",
                               (target,)).fetchone()
            return {"kind": "proposal", "item": dict(row) if row else None}
        if target.startswith("pmethod") and _has(conn, "p2_methods"):
            row = conn.execute("SELECT method_id,title,steps,validation,status FROM p2_methods WHERE method_id=?",
                               (target,)).fetchone()
            return {"kind": "method", "item": dict(row) if row else None}
        if target.startswith("sh-") and _has(conn, "scout_hits"):
            row = conn.execute("SELECT hit_id,title,authors,year,source,relevance,status,abstract FROM scout_hits "
                               "WHERE hit_id=?", (target,)).fetchone()
            return {"kind": "scout_hit", "item": dict(row) if row else None}
        if target.startswith("ev-"):
            rows = [dict(row) for row in conn.execute(
                "SELECT evidence_id,paper_id,kind,claim,status FROM evidence WHERE evidence_id=? LIMIT ?", (target, limit))]
            return {"kind": "evidence", "items": rows}
        return {"kind": "unknown", "item": None}
    finally:
        conn.close()


def build(workspace: str | Path, *, budget_microusd: int, allow_new_version: bool,
          recent_steps: list[dict] | None = None, spent_microusd: int | None = None) -> dict:
    state = inspect(workspace)
    topic = read_topic(workspace)
    uploads = len(topic.get("documents") or [])
    candidates = []
    conn0 = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
    conn0.row_factory = sqlite3.Row
    try:
        if _has(conn0, "scout_hits"):
            candidates = [dict(row) for row in conn0.execute(
                "SELECT hit_id,title,abstract,source,relevance,status FROM scout_hits "
                "WHERE admission_status IS NULL ORDER BY relevance DESC, rowid LIMIT 16")]
            query = topic.get("topic") or ""
            candidates = [item for item in candidates
                          if _passes_gate(query, item.get("title", ""), item.get("abstract", ""))][:8]
        if uploads:
            uploads = max(0, uploads - int(conn0.execute(
                "SELECT COUNT(*) n FROM p2_corpus WHERE reference_id LIKE 'upload-%'").fetchone()[0] or 0))
    finally:
        conn0.close()
    allowed = _allowed(state, allow_new_version, uploads=uploads, candidates=len(candidates))
    if spent_microusd is None:
        conn = sqlite3.connect(f"file:{(Path(workspace) / 'research.db').as_posix()}?mode=ro", uri=True)
        try:
            spent = int(conn.execute("SELECT COALESCE(SUM(cost_microusd),0) FROM calls").fetchone()[0] or 0)
        finally:
            conn.close()
    else:
        spent = int(spent_microusd)
    value = {
        "workspace": str(Path(workspace)),
        "state": state.to_dict(),
        "topic": {"text": topic.get("topic"), "mode": topic.get("mode"), "uploads_pending": uploads},
        "candidates": candidates,
        "allowed": allowed,
        "constraints": {"allow_new_version": allow_new_version, "max_steps": None,
                        "budget_microusd": int(budget_microusd), "out_of_scope_papers": []},
        "budget": {"spent_microusd": spent, "remaining_microusd": max(0, int(budget_microusd) - spent)},
        "recent_steps": (recent_steps or [])[-5:],
    }
    value["observation_sha256"] = _sha(value)
    return value
