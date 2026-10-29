"""Policy budget views and explicit grants use the execution budget authority."""
from __future__ import annotations

import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from ..execution.service import RuntimeService


def _execution(db, run_id):
    row = db.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (run_id,))
    if row is None or not row["execution_id"]:
        raise FrameworkError("legacy_execution_unbound", "A Policy budget requires its execution root")
    return row["execution_id"]


def effective(db: Database, run_id: str) -> int:
    return RuntimeService(db.conn).budget("run:" + _execution(db, run_id))["limit_microusd"]


def grant(workspace: str | Path, run_id: str, amount_microusd: int, *, actor: str, reason: str,
          idempotency_key: str | None = None) -> dict:
    db = Database(Path(workspace) / "research.db")
    try:
        identity = _execution(db, run_id)
        result = RuntimeService(db.conn).grant("run:" + identity, int(amount_microusd),
            idempotency_key=idempotency_key or "policy-grant-" + uuid.uuid4().hex, actor=actor, reason=reason)
        return {"policy_run_id": run_id, "execution_id": identity, "grant": result,
                "effective_microusd": effective(db, run_id)}
    finally:
        db.close()
