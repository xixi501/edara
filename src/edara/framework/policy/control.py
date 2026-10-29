"""Policy controls delegate to the shared execution root; stop is terminal."""
from __future__ import annotations

import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from ..execution.service import RuntimeService


def set_status(workspace: str | Path, run_id: str, status: str) -> dict:
    actions = {"paused": "pause", "stopped": "stop", "cancelled": "stop"}
    if status not in actions:
        raise FrameworkError("invalid_control", "Only pause and terminal stop are supported")
    db = Database(Path(workspace) / "research.db")
    try:
        row = db.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (run_id,))
        if row is None or not row["execution_id"]:
            raise FrameworkError("legacy_execution_unbound", "This Policy run has no controllable execution root")
        service = RuntimeService(db.conn)
        current = service.get_execution(row["execution_id"])
        result = service.control(row["execution_id"], actions[status],
            expected_control_revision=current["control_revision"], idempotency_key="policy-control-" + uuid.uuid4().hex,
            reason="Explicit Policy control")
        current = service.get_execution(row["execution_id"])
        db.execute("UPDATE policy_runs SET status=? WHERE policy_run_id=?", (current["status"], run_id))
        db.conn.commit()
        return {"policy_run_id": run_id, "execution_id": row["execution_id"], "status": current["status"], "control": result}
    finally:
        db.close()
