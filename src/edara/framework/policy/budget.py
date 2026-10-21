"""Effective run budget and explicit user grants."""
from __future__ import annotations

import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now
from .db import ensure_schema


def effective(db: Database, run_id: str) -> int:
    row = db.fetchone("SELECT budget_microusd FROM policy_runs WHERE policy_run_id=?", (run_id,))
    if row is None:
        raise FrameworkError("policy_run_missing", run_id)
    grants = db.fetchone("SELECT COALESCE(SUM(amount_microusd),0) n FROM budget_grants WHERE policy_run_id=?",
                         (run_id,))
    return int(row["budget_microusd"] or 0) + int(grants["n"] or 0)


def grant(workspace: str | Path, run_id: str, amount_microusd: int, *, actor: str, reason: str) -> dict:
    if int(amount_microusd) <= 0:
        raise FrameworkError("invalid_budget_grant", "amount must be positive")
    db = Database(Path(workspace) / "research.db")
    ensure_schema(db)
    try:
        row = db.fetchone("SELECT status FROM policy_runs WHERE policy_run_id=?", (run_id,))
        if row is None:
            raise FrameworkError("policy_run_missing", run_id)
        grant_id = "budget-" + uuid.uuid4().hex[:16]
        db.execute("INSERT INTO budget_grants(grant_id,policy_run_id,amount_microusd,actor,reason,created_at) "
                   "VALUES(?,?,?,?,?,?)", (grant_id, run_id, int(amount_microusd), actor, reason, now()))
        db.conn.commit()
        return {"grant_id": grant_id, "policy_run_id": run_id, "amount_microusd": int(amount_microusd),
                "effective_microusd": effective(db, run_id)}
    finally:
        db.close()
