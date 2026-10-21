"""Build the bounded observation shown to the Policy model."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .state import inspect


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _allowed(state, allow_new_version: bool) -> list[dict]:
    roles = []
    if state.papers == 0:
        roles.append({"role": "scout", "new_version": False, "reason": "corpus is empty"})
    if not state.p2_brief:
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
    allowed = _allowed(state, allow_new_version)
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
        "allowed": allowed,
        "constraints": {"allow_new_version": allow_new_version, "max_steps": None,
                        "budget_microusd": int(budget_microusd), "out_of_scope_papers": []},
        "budget": {"spent_microusd": spent, "remaining_microusd": max(0, int(budget_microusd) - spent)},
        "recent_steps": (recent_steps or [])[-5:],
    }
    value["observation_sha256"] = _sha(value)
    return value
