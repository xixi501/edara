"""Research feedback API. Query paths never initialize schema or run models."""
from __future__ import annotations

import json
from contextlib import contextmanager

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..research.store import has_table
from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from .research_api import (
    _http_error,
    active_round_id_32t,
    read_mandate_32t,
    read_requests_32t,
    read_responses_32t,
    require_writable_app_or_workspace,
    respond_to_request_32t,
    scope_round_id_32t,
)


class ResearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_mandate_version: str | None
    idempotency_key: str = Field(min_length=1, max_length=200)
    answer: str | dict
    actor: str = Field(default="user", min_length=1, max_length=80)


class ReopenConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: str = Field(default="human", min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=200)


@contextmanager
def _read(workspace):
    from ..execution.read_scope import read_scope
    conn = workspace.connect()
    try:
        conn.execute("PRAGMA query_only=ON")
        from .research_api import read_round_scope
        with read_scope(conn), read_round_scope(conn):
            yield conn
    except FrameworkError as error:
        raise _http_error(error) from error
    finally:
        conn.close()


def _v2_tree_read_view(conn):
    from ..execution.store import row
    from ..policy import tree_store
    exec_row = None
    round_id = scope_round_id_32t(conn) if active_round_id_32t(conn) is not None else None
    has_exec_state = has_table(conn, "execution_state")
    if has_exec_state:
        cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_state)")}
        if "active_branch_id" in cols:
            if round_id is not None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state "
                    "WHERE active_branch_id IS NOT NULL AND json_extract(config_json,'$.round_id') IS ? "
                    "ORDER BY rowid DESC LIMIT 1",
                    (round_id,),
                )
            if exec_row is None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state "
                    "WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                )
    if exec_row is None:
        latest_branch = row(conn, "SELECT execution_id, round_id FROM research_tree_branches ORDER BY rowid DESC LIMIT 1")
        if latest_branch is None:
            return None
        execution_id = latest_branch["execution_id"]
        branch_round = latest_branch.get("round_id")
        if has_exec_state:
            exec_row = row(conn, "SELECT * FROM execution_state WHERE execution_id=?", (execution_id,))
        try:
            config_dict = json.loads((exec_row or {}).get("config_json") or "{}")
            if not isinstance(config_dict, dict):
                config_dict = {}
        except (TypeError, ValueError):
            config_dict = {}
        used_round = branch_round
        branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
        if not branches:
            used_round = None
            branches = tree_store.list_branches(conn, execution_id)
        active_branch_id = (exec_row or {}).get("active_branch_id")
    else:
        execution_id = exec_row["execution_id"]
        try:
            config_dict = json.loads(exec_row.get("config_json") or "{}")
            if not isinstance(config_dict, dict):
                config_dict = {}
        except (TypeError, ValueError):
            config_dict = {}
        branch_round = config_dict.get("round_id") or None
        used_round = branch_round
        branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
        if not branches:
            used_round = None
            branches = tree_store.list_branches(conn, execution_id)
        active_branch_id = exec_row.get("active_branch_id")
    if not branches:
        return None
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=used_round if used_round is not None else None)
    if not checkpoints:
        checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id)
    triggers = tree_store.list_reopen_triggers(conn, execution_id, round_id=used_round if used_round is not None else None)
    if not triggers and used_round is not None:
        triggers = tree_store.list_reopen_triggers(conn, execution_id)
    enriched_triggers = [
        {
            **t,
            "confirmed": bool(tree_store.is_reopen_trigger_confirmed(conn, t["trigger_id"])),
        }
        for t in triggers
    ]
    ckpts_by_branch = {}
    for ckpt in checkpoints:
        ckpts_by_branch.setdefault(ckpt["branch_id"], []).append(ckpt)
    enriched_branches = []
    for index, branch in enumerate(branches, start=1):
        b_ckpts = ckpts_by_branch.get(branch["branch_id"], [])
        latest_ckpt = b_ckpts[-1] if b_ckpts else None
        version_ids = [c["version_id"] for c in b_ckpts if c.get("version_id")]
        enriched_branches.append({
            **branch,
            "parent_id": branch.get("parent_branch_id"),
            "status": (latest_ckpt or {}).get("stage_status") or "active",
            "version_id": version_ids[-1] if version_ids else branch.get("origin_version_id"),
            "version_ids": version_ids,
            "priority": index,
            "reason": branch.get("fork_reason") or "",
        })
    if not active_branch_id:
        active_candidates = [b for b in enriched_branches if b.get("status") == "active"]
        active_branch_id = (
            active_candidates[-1]["branch_id"]
            if active_candidates
            else enriched_branches[-1]["branch_id"]
        )
    path_branches = tree_store.active_path(conn, execution_id, active_branch_id, round_id=used_round) if active_branch_id else []
    active_path = [b["branch_id"] for b in path_branches]
    latest_active = ckpts_by_branch.get(active_branch_id, [])[-1] if active_branch_id and ckpts_by_branch.get(active_branch_id) else None
    active_version_ids = []
    seen_versions = set()
    for bid in active_path:
        for ckpt in ckpts_by_branch.get(bid, []):
            vid = ckpt.get("version_id")
            if vid and vid not in seen_versions:
                seen_versions.add(vid)
                active_version_ids.append(vid)
    tree_cfg = config_dict.get("research_tree") if isinstance(config_dict.get("research_tree"), dict) else {}
    execution_profile = (
        config_dict.get("execution_profile")
        or tree_cfg.get("execution_profile")
        or (exec_row or {}).get("execution_profile")
        or "tree_research"
    )
    return {
        "enabled": True,
        "protocol": "tree-pipeline/v2",
        "execution_profile": execution_profile,
        "execution_id": execution_id,
        "round_id": branch_round,
        "status": (latest_active or {}).get("stage_status") or (exec_row or {}).get("tree_status") or ("active" if active_branch_id else "selecting"),
        "completion_target": tree_cfg.get("completion_target") or config_dict.get("completion_target"),
        "authorization_scope": (exec_row or {}).get("authorization_scope") or config_dict.get("authorization_scope"),
        "active_branch_id": active_branch_id,
        "active_path": active_path,
        "active_path_revision": len(checkpoints),
        "active_version_ids": active_version_ids,
        "final_version_id": (latest_active or {}).get("version_id") if (latest_active or {}).get("stage_status") == "completed" else None,
        "branches": enriched_branches,
        "checkpoints": checkpoints,
        "reopen_triggers": enriched_triggers,
        "total_branches": len(enriched_branches),
    }


def register_policy_routes(app, get_workspace):
    @app.get('/api/runs/{run_id}/research-tree')
    def research_tree(run_id: str):
        with _read(get_workspace(run_id)) as conn:
            if has_table(conn, "research_tree_branches") and conn.execute("SELECT 1 FROM research_tree_branches LIMIT 1").fetchone():
                projected = _v2_tree_read_view(conn)
                if projected is not None:
                    return projected
            return LegacyReadOnlyAdapter(conn).research_tree_projection()

    @app.get("/api/runs/{run_id}/policy/observation")
    def observation(run_id: str):
        from .current import snapshot
        with _read(get_workspace(run_id)) as conn:
            return snapshot(conn)

    @app.get('/api/runs/{run_id}/policy/recent-steps')
    def recent_steps(run_id: str):
        with _read(get_workspace(run_id)) as conn:
            return LegacyReadOnlyAdapter(conn).recent_steps_projection(limit=20)

    @app.get("/api/runs/{run_id}/policy/decisions/{step_id}")
    def decision(run_id: str, step_id: str):
        with _read(get_workspace(run_id)) as conn:
            value = LegacyReadOnlyAdapter(conn).decision_detail_projection(step_id)
            if value is None:
                raise HTTPException(404, {"code": "decision_missing", "message": "The requested Policy step does not exist"})
            return value

    @app.get("/api/runs/{run_id}/families/{family_id}/progress")
    def progress(run_id: str, family_id: str):
        with _read(get_workspace(run_id)) as conn:
            value = LegacyReadOnlyAdapter(conn).family_progress_projection(family_id)
            if value is None:
                raise HTTPException(404, {"code": "family_missing", "message": "The requested research family does not exist"})
            return value

    @app.get("/api/runs/{run_id}/research-requests")
    def requests(run_id: str):
        with _read(get_workspace(run_id)) as conn:
            return {
                "mandate": read_mandate_32t(conn),
                "requests": read_requests_32t(conn),
                "responses": read_responses_32t(conn),
            }

    @app.post("/api/runs/{run_id}/research-requests/{request_id}/responses")
    def respond(run_id: str, request_id: str, request: ResearchResponse):
        from ..p1a.db import Database
        from ..execution.service import RuntimeService
        from ..execution.context import execution_scope
        workspace = get_workspace(run_id)
        require_writable_app_or_workspace(
            app_readonly=getattr(app.state, "read_only", None),
            workspace=workspace,
        )
        db = Database(workspace.db_path)
        try:
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            command = {"kind": "research_response", "request_id": request_id, **request.model_dump(mode="json")}
            execution = runtime.submit(command, idempotency_key="research-response:" + request.idempotency_key,
                                       source="human", actor=request.actor, budget_microusd=0, config={"mode": "local"})
            def apply():
                return respond_to_request_32t(
                    db.conn,
                    request_id,
                    execution_id=execution["execution_id"],
                    **request.model_dump(mode="json"),
                )
            if execution["status"] == "completed":
                result = apply()
            else:
                with execution_scope(db, kind="research_response", execution_id=execution["execution_id"]):
                    result = apply()
            original = next((q for q in read_requests_32t(db.conn) if q['request_id'] == request_id), None)
            origin = runtime.get_execution(original['execution_id']) if original and original['execution_id'] else None
            if (
                origin
                and not origin['config'].get('batch_binding')
                and origin['status'] == 'waiting'
                and origin['desired_control'] == 'run'
                and (origin.get('result') or {}).get('status') in {'needs_user_decision', 'needs_resources'}
            ):
                waiting = read_requests_32t(db.conn, origin['execution_id'])
                mandate = read_mandate_32t(db.conn) or {}
                if waiting and all(q.get('answered') for q in waiting) and waiting[-1]['response'].get('mandate_version') == mandate.get('mandate_version'):
                    runtime.control(
                        origin['execution_id'],
                        'resume',
                        expected_control_revision=origin['control_revision'],
                        idempotency_key='research-resume:' + request.idempotency_key,
                        reason='research_request_answered',
                    )
                    from .execution_api import resume_worker
                    resume_worker(app, workspace, runtime.get_execution(origin['execution_id']))
                    result = {**result, 'resumed_execution_id': origin['execution_id']}
            return result
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            db.close()

    @app.post("/api/runs/{run_id}/reopen-triggers/{trigger_id}/confirm")
    def confirm_reopen_trigger(run_id: str, trigger_id: str, request: ReopenConfirmRequest):
        from ..execution.service import RuntimeService
        from ..p1a.db import Database
        from ..policy import tree_store

        workspace = get_workspace(run_id)
        require_writable_app_or_workspace(
            app_readonly=getattr(app.state, "read_only", None),
            workspace=workspace,
        )
        if not workspace.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        db = Database(workspace.db_path)
        try:
            RuntimeService(db.conn).initialize()
            return tree_store.confirm_reopen_trigger(
                db.conn,
                trigger_id=trigger_id,
                actor=request.actor,
                reason=request.reason,
                idempotency_key=request.idempotency_key,
            )
        except FrameworkError as error:
            if error.code == "reopen_trigger_missing":
                raise HTTPException(404, {"code": error.code, "message": str(error)}) from error
            raise _http_error(error) from error
        finally:
            db.close()
