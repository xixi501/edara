#!/usr/bin/env python3
"""Read-only liveness probes over frozen r7/r12 databases.

The tool replays the exact decision through the production layer that failed.
It never writes the source database: r12 is copied to a temporary file first.

Exit codes:
  0  every requested probe ran and produced a verdict
  2  a probe could not be evaluated
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def _json(value, default=None):
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def _step(conn, action, *, step=None):
    if step is not None:
        saved = conn.execute("SELECT * FROM policy_steps WHERE step=?", (step,)).fetchone()
    else:
        saved = conn.execute(
            "SELECT * FROM policy_steps WHERE action=? ORDER BY step DESC LIMIT 1", (action,)).fetchone()
    if not saved:
        raise SystemExit(f"No policy step for {action!r} step={step!r}")
    return saved


def replay_r7(db_path: Path) -> dict:
    """r7: review_portfolio must not be blocked by a non-qualified parent."""
    from edara.framework.execution.service import RuntimeService
    from edara.framework.storage.readonly import open_readonly_sqlite

    conn = open_readonly_sqlite(db_path)
    try:
        step = _step(conn, "review_portfolio")
        decision = _json(step["decision_json"], {})
        execution_id = conn.execute(
            "SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        root = conn.execute("SELECT * FROM jobs WHERE job_id=?", (execution_id,)).fetchone()
        config_row = conn.execute(
            "SELECT config_json FROM execution_state WHERE execution_id=?", (execution_id,)).fetchone()
        if not root or not config_row:
            raise SystemExit("r7 execution/config is unavailable")
        job = {
            "job_id": "liveness-r7-review-portfolio",
            "kind": "policy_review_portfolio",
            "phase": "policy_actions",
            "payload": json.dumps({"step_id": "liveness-r7", "decision": decision}),
            "input_bindings_json": None,
        }
        try:
            RuntimeService(conn)._job_bindings(job, dict(root), _json(config_row["config_json"], {}))
        except Exception as error:  # RuntimeControlError is intentionally not imported here
            return {
                "probe": "r7", "step": step["step"], "action": step["action"],
                "outcome": "rejected", "code": getattr(error, "code", type(error).__name__),
                "message": str(error)[:300], "reproduced": True,
            }
        return {"probe": "r7", "step": step["step"], "action": step["action"],
                "outcome": "accepted", "reproduced": False}
    finally:
        conn.close()


def replay_r12(db_path: Path) -> dict:
    """r12: a mixed-family problem list must not isolate the author revision."""
    from edara.framework.policy.science import PolicyScienceService

    temporary = Path(tempfile.mkdtemp(prefix="edara-liveness-r12-")) / "research.db"
    shutil.copy2(db_path, temporary)
    conn = sqlite3.connect(temporary)
    conn.row_factory = sqlite3.Row
    try:
        step = _step(conn, "author_artifact", step=25)
        decision = _json(step["decision_json"], {})
        job_id = step["action_job_id"]
        if not job_id:
            raise SystemExit("r12 step 25 has no action job")
        conn.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
        conn.commit()
        from edara.framework.execution.context import execution_scope, job_scope
        from edara.framework.execution.service import RuntimeService
        execution = conn.execute("SELECT execution_id,config_json FROM execution_state ORDER BY rowid DESC LIMIT 1").fetchone()
        service = RuntimeService(conn)
        current = service.get_execution(execution[0])
        if "resume" in current["available_actions"]:
            service.control(execution[0], "resume", expected_control_revision=current["control_revision"],
                            idempotency_key="liveness-r12-resume", reason="Read-only liveness replay of the frozen decision")
        science = PolicyScienceService(conn)
        try:
            with execution_scope(conn, kind="policy", execution_id=execution[0],
                                 config=_json(execution[1], {}), budget_microusd=0):
                with job_scope(conn, job_id):
                    receipt = science.admit(decision, job_id)
        except Exception as error:
            return {
                "probe": "r12", "step": step["step"], "action": step["action"],
                "outcome": "rejected", "code": getattr(error, "code", type(error).__name__),
                "message": str(error)[:300], "reproduced": True,
            }
        return {"probe": "r12", "step": step["step"], "action": step["action"],
                "outcome": "accepted", "problem_ids": receipt.get("problem_ids", []),
                "reproduced": False}
    finally:
        conn.close()
        shutil.rmtree(temporary.parent, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", choices=["r7", "r12", "all"], default="all")
    parser.add_argument("--r7-db", type=Path)
    parser.add_argument("--r12-db", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    results = []
    if args.probe in {"r7", "all"}:
        if not args.r7_db:
            parser.error("--r7-db is required for r7")
        results.append(replay_r7(args.r7_db))
    if args.probe in {"r12", "all"}:
        if not args.r12_db:
            parser.error("--r12-db is required for r12")
        results.append(replay_r12(args.r12_db))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
