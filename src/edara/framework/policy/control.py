"""Cooperative pause/cancel controls for a running PolicyLoop."""
from __future__ import annotations

from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now


def set_status(workspace: str | Path, run_id: str, status: str) -> dict:
    if status not in {"paused", "cancelled", "stopped"}:
        raise FrameworkError("invalid_control", "only paused/cancelled/stopped are allowed")
    db = Database(Path(workspace) / "research.db")
    try:
        row = db.fetchone("SELECT status FROM policy_runs WHERE policy_run_id=?", (run_id,))
        if row is None:
            raise FrameworkError("policy_run_missing", run_id)
        if row["status"] not in {"running", "paused", "paused_budget"}:
            raise FrameworkError("policy_run_not_running", f"{run_id} is {row['status']}")
        db.execute("UPDATE policy_runs SET status=?, ended_at=CASE WHEN ?='paused' THEN NULL ELSE ? END "
                   "WHERE policy_run_id=?", (status, status, now(), run_id))
        db.conn.commit()
        return {"policy_run_id": run_id, "status": status}
    finally:
        db.close()
