"""Offline read-only ledger verification (`verify-ledger [--full]`).

Extracted from `run_requirements.py` and extended for `tree-pipeline/v2`
(`tree_branches`, `tree_checkpoints`, `tree_reopen_triggers`) alongside
`execution_state`, `execution_scopes`, `execution_operations`,
`execution_attempts`, and `research_versions`. Strictly read-only: uses
`readonly_connection` (`?mode=ro` + `PRAGMA query_only=ON`) and never runs
schema migrations.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

from ..domain.contracts import FrameworkError
from ..storage.readonly import readonly_connection

WORLD_STATE_MAX_BYTES = 16_384
FORBIDDEN_BACKTRACK_ATTRIBUTIONS = frozenset({"execution_infra", "budget_exceeded", "outcome_unknown"})
STAGE_TO_KIND = {
    "stage_3": "idea",
    "stage_4": "method",
    "stage_5": "proposal",
    "stage_5b": "experiment_plan",
}


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        is not None
    )


def _json_load(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


def _resolve_db_path(target: str | Path) -> Path:
    path = Path(target)
    if path.is_dir():
        return path / "research.db"
    return path


def verify_connection(conn: sqlite3.Connection, *, full: bool = True) -> dict[str, Any]:
    """Verify ledger consistency on an already-open read-only connection."""
    issues: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "executions": 0,
        "operations": 0,
        "attempts": 0,
        "tree_branches": 0,
        "tree_checkpoints": 0,
        "tree_reopen_triggers": 0,
        "research_versions": 0,
        "full": bool(full),
    }

    # 1. Execution state, scopes, operations & budget attempts.
    if _has_table(conn, "execution_state"):
        if _has_table(conn, "jobs"):
            execs = conn.execute(
                "SELECT s.*, j.status AS job_status FROM execution_state s "
                "LEFT JOIN jobs j ON j.job_id=s.execution_id ORDER BY s.rowid ASC"
            ).fetchall()
        else:
            execs = conn.execute("SELECT *, NULL AS job_status FROM execution_state ORDER BY rowid ASC").fetchall()
        summary["executions"] = len(execs)
        ex_cols = {r["name"] for r in conn.execute("PRAGMA table_info(execution_state)").fetchall()}
        for ex in execs:
            ex_id = ex["execution_id"]
            tree_status = ex["job_status"] or (ex["tree_status"] if "tree_status" in ex_cols else None)
            if tree_status in {"completed", "failed", "stopped"} and _has_table(conn, "execution_attempts"):
                lingering = conn.execute(
                    "SELECT operation_id, number, transport_status, billing_status, held_microusd "
                    "FROM execution_attempts "
                    "WHERE execution_id=? AND (transport_status IN ('inflight', 'reserved', 'sending') OR held_microusd > 0)",
                    (ex_id,),
                ).fetchall()
                if lingering:
                    issues.append(
                        {
                            "code": "terminal_execution_unsettled_attempt",
                            "execution_id": ex_id,
                            "attempts": [
                                {"operation_id": r["operation_id"], "number": r["number"]}
                                for r in lingering
                            ],
                        }
                    )

    if _has_table(conn, "execution_scopes"):
        for sc in conn.execute("SELECT scope_id, limit_microusd FROM execution_scopes").fetchall():
            if int(sc["limit_microusd"]) < 0:
                issues.append({"code": "negative_budget_limit", "scope_id": sc["scope_id"]})

    if _has_table(conn, "execution_operations"):
        ops = conn.execute("SELECT * FROM execution_operations ORDER BY rowid ASC").fetchall()
        summary["operations"] = len(ops)
        op_ids = {op["operation_id"] for op in ops}
    else:
        op_ids = set()

    if _has_table(conn, "execution_attempts"):
        attempts = conn.execute("SELECT * FROM execution_attempts ORDER BY rowid ASC").fetchall()
        summary["attempts"] = len(attempts)
        for att in attempts:
            if op_ids and att["operation_id"] not in op_ids:
                issues.append(
                    {
                        "code": "orphan_execution_attempt",
                        "operation_id": att["operation_id"],
                        "number": att["number"],
                    }
                )
            held = int(att["held_microusd"] or 0)
            cost = int(att["cost_microusd"] or 0)
            if held < 0 or cost < 0:
                issues.append(
                    {
                        "code": "negative_attempt_cost",
                        "operation_id": att["operation_id"],
                        "number": att["number"],
                    }
                )
            if full and att["billing_status"] == "settled" and held != 0:
                issues.append(
                    {
                        "code": "settled_attempt_retains_hold",
                        "operation_id": att["operation_id"],
                        "number": att["number"],
                        "held_microusd": held,
                    }
                )

    # 2. Version ledger (`research_versions`).
    version_map: dict[str, dict[str, Any]] = {}
    if _has_table(conn, "research_versions"):
        vers = conn.execute("SELECT * FROM research_versions ORDER BY rowid ASC").fetchall()
        summary["research_versions"] = len(vers)
        for v in vers:
            version_map[v["version_id"]] = dict(v)
        if full:
            for v in vers:
                deps = _json_load(
                    v["dependencies_json"] if "dependencies_json" in v.keys() else "[]",
                    [],
                )
                if isinstance(deps, list):
                    for dep in deps:
                        dep_id = dep.get("version_id") if isinstance(dep, dict) else dep
                        if dep_id and dep_id not in version_map:
                            issues.append(
                                {
                                    "code": "missing_version_dependency",
                                    "version_id": v["version_id"],
                                    "dependency_version_id": dep_id,
                                }
                            )

    # 3. Checkpoint-Tree v2 ledger (`research_tree_branches`, `research_tree_checkpoints`, `reopen_triggers`).
    branches: dict[str, dict[str, Any]] = {}
    if _has_table(conn, "research_tree_branches"):
        b_rows = conn.execute("SELECT * FROM research_tree_branches ORDER BY rowid ASC").fetchall()
        summary["tree_branches"] = len(b_rows)
        for b in b_rows:
            branches[b["branch_id"]] = dict(b)
        for b in b_rows:
            p_id = b["parent_branch_id"]
            if p_id and p_id not in branches:
                issues.append(
                    {
                        "code": "missing_parent_branch",
                        "branch_id": b["branch_id"],
                        "parent_branch_id": p_id,
                    }
                )

    triggers: dict[str, dict[str, Any]] = {}
    if _has_table(conn, "reopen_triggers"):
        t_rows = conn.execute("SELECT * FROM reopen_triggers ORDER BY rowid ASC").fetchall()
        summary["tree_reopen_triggers"] = len(t_rows)
        for t in t_rows:
            triggers[t["trigger_id"]] = dict(t)

    if _has_table(conn, "research_tree_checkpoints"):
        c_rows = conn.execute("SELECT * FROM research_tree_checkpoints ORDER BY rowid ASC").fetchall()
        summary["tree_checkpoints"] = len(c_rows)
        ckpt_ids = {c["checkpoint_id"] for c in c_rows}
        for c in c_rows:
            if branches and c["branch_id"] not in branches:
                issues.append(
                    {
                        "code": "checkpoint_missing_branch",
                        "checkpoint_id": c["checkpoint_id"],
                        "branch_id": c["branch_id"],
                    }
                )
            p_ckpt = c["parent_checkpoint_id"]
            if p_ckpt and p_ckpt not in ckpt_ids:
                issues.append(
                    {
                        "code": "checkpoint_missing_parent",
                        "checkpoint_id": c["checkpoint_id"],
                        "parent_checkpoint_id": p_ckpt,
                    }
                )
            raw_summary = c["world_state_summary_json"] or "{}"
            if len(raw_summary.encode("utf-8")) > WORLD_STATE_MAX_BYTES:
                issues.append(
                    {
                        "code": "world_state_summary_oversized",
                        "checkpoint_id": c["checkpoint_id"],
                        "bytes": len(raw_summary.encode("utf-8")),
                    }
                )
            if _json_load(raw_summary) is None:
                issues.append(
                    {
                        "code": "world_state_summary_invalid_json",
                        "checkpoint_id": c["checkpoint_id"],
                    }
                )
            if full:
                if not c["stage_dependency_digest"]:
                    issues.append(
                        {
                            "code": "checkpoint_missing_dependency_digest",
                            "checkpoint_id": c["checkpoint_id"],
                        }
                    )
                ver_id = c["version_id"]
                if ver_id and version_map:
                    ver = version_map.get(ver_id)
                    if not ver:
                        issues.append(
                            {
                                "code": "checkpoint_missing_version",
                                "checkpoint_id": c["checkpoint_id"],
                                "version_id": ver_id,
                            }
                        )
                    elif c["stage"] in STAGE_TO_KIND and ver.get("kind") != STAGE_TO_KIND[c["stage"]]:
                        issues.append(
                            {
                                "code": "checkpoint_stage_kind_mismatch",
                                "checkpoint_id": c["checkpoint_id"],
                                "stage": c["stage"],
                                "version_kind": ver.get("kind"),
                            }
                        )
                trig_id = c["reopen_trigger_id"]
                if trig_id:
                    trig = triggers.get(trig_id)
                    if not trig:
                        issues.append(
                            {
                                "code": "checkpoint_missing_reopen_trigger",
                                "checkpoint_id": c["checkpoint_id"],
                                "reopen_trigger_id": trig_id,
                            }
                        )
                    elif trig.get("failure_attribution") in FORBIDDEN_BACKTRACK_ATTRIBUTIONS:
                        issues.append(
                            {
                                "code": "forbidden_backtrack_attribution_used",
                                "checkpoint_id": c["checkpoint_id"],
                                "reopen_trigger_id": trig_id,
                                "failure_attribution": trig.get("failure_attribution"),
                            }
                        )

    return {
        "ok": not issues,
        "status": "verified" if not issues else "failed",
        "mode": "full" if full else "standard",
        "issues": issues,
        "summary": summary,
    }


def verify_ledger(workspace_or_db: str | Path, *, full: bool = True) -> dict[str, Any]:
    """Open workspace DB read-only and verify all ledger invariants offline."""
    db_path = _resolve_db_path(workspace_or_db)
    if not db_path.exists():
        raise FrameworkError("ledger_db_missing", f"Database does not exist: {db_path}")
    with readonly_connection(db_path) as conn:
        report = verify_connection(conn, full=full)
    report["database"] = str(db_path)
    return report
