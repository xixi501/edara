"""Research feedback API. Query paths never initialize schema or run models."""
from __future__ import annotations

import json
from contextlib import contextmanager

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..policy.science import PolicyScienceService
from ..research.store import has_table
from .research_api import _http_error


class ResearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_mandate_version: str | None
    idempotency_key: str = Field(min_length=1, max_length=200)
    answer: str | dict
    actor: str = Field(default="user", min_length=1, max_length=80)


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
    from ..execution.store import row, rows
    from ..policy import research_rounds, tree_store
    exec_row = None
    round_id = research_rounds.scope_id(conn) if research_rounds.active_id(conn) is not None else None
    if has_table(conn, "execution_state"):
        cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_state)")}
        if "active_branch_id" in cols:
            if round_id is not None:
                exec_row = row(
                    conn,
                    "SELECT execution_id, active_branch_id, config_json FROM execution_state "
                    "WHERE active_branch_id IS NOT NULL AND json_extract(config_json,'$.round_id') IS ? "
                    "ORDER BY rowid DESC LIMIT 1",
                    (round_id,),
                )
            if exec_row is None:
                exec_row = row(
                    conn,
                    "SELECT execution_id, active_branch_id, config_json FROM execution_state "
                    "WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                )
    if exec_row is None:
        latest_branch = row(conn, "SELECT execution_id, round_id FROM research_tree_branches ORDER BY rowid DESC LIMIT 1")
        if latest_branch is None:
            return None
        execution_id = latest_branch["execution_id"]
        branch_round = latest_branch.get("round_id")
        branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
        active_branch_id = branches[-1]["branch_id"] if branches else None
        config_dict = {}
    else:
        execution_id = exec_row["execution_id"]
        config_dict = json.loads(exec_row.get("config_json") or "{}")
        branch_round = config_dict.get("round_id") or None
        branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
        if not branches:
            branches = tree_store.list_branches(conn, execution_id)
        active_branch_id = exec_row.get("active_branch_id")
    if not branches:
        return None
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=branch_round if branch_round is not None else None)
    if not checkpoints:
        checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id)
    triggers = tree_store.list_reopen_triggers(conn, execution_id, round_id=branch_round if branch_round is not None else None)
    path_branches = tree_store.active_path(conn, execution_id, active_branch_id, round_id=branch_round) if active_branch_id else []
    active_path = [b["branch_id"] for b in path_branches]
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
    return {
        "enabled": True,
        "protocol": "tree-pipeline/v2",
        "execution_id": execution_id,
        "round_id": branch_round,
        "status": (latest_active or {}).get("stage_status") or ("active" if active_branch_id else "selecting"),
        "completion_target": tree_cfg.get("completion_target") or config_dict.get("completion_target"),
        "authorization_scope": config_dict.get("authorization_scope"),
        "active_branch_id": active_branch_id,
        "active_path": active_path,
        "active_path_revision": len(checkpoints),
        "active_version_ids": active_version_ids,
        "final_version_id": (latest_active or {}).get("version_id") if (latest_active or {}).get("stage_status") == "completed" else None,
        "branches": enriched_branches,
        "checkpoints": checkpoints,
        "reopen_triggers": triggers,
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
            from ..policy import research_tree as legacy_tree
            tree = legacy_tree.view(conn)
            if not tree:
                return {}
            return {**tree, "enabled": True}

    @app.get("/api/runs/{run_id}/policy/observation")
    def observation(run_id: str):
        from .current import snapshot
        with _read(get_workspace(run_id)) as conn:
            return snapshot(conn)

    @app.get('/api/runs/{run_id}/policy/recent-steps')
    def recent_steps(run_id: str):
        with _read(get_workspace(run_id)) as conn:
            if not has_table(conn, 'policy_steps'):
                return {'recent_steps': []}
            return {'recent_steps': [dict(item) for item in conn.execute(
                'SELECT step_id,policy_run_id,action,role,status,error '
                'FROM policy_steps ORDER BY rowid DESC LIMIT 20')]}

    @app.get("/api/runs/{run_id}/policy/decisions/{step_id}")
    def decision(run_id: str, step_id: str):
        with _read(get_workspace(run_id)) as conn:
            item = conn.execute("SELECT * FROM policy_steps WHERE step_id=?", (step_id,)).fetchone() if has_table(conn, "policy_steps") else None
            if item is None:
                raise HTTPException(404, {"code": "decision_missing", "message": "The requested Policy step does not exist"})
            value = dict(item)
            for key in list(value):
                if key.endswith("_json") and value[key]:
                    value[key.removesuffix("_json")] = json.loads(value.pop(key))
            return value

    @app.get("/api/runs/{run_id}/families/{family_id}/progress")
    def progress(run_id: str, family_id: str):
        with _read(get_workspace(run_id)) as conn:
            if (not has_table(conn, "policy_science_families") or not conn.execute(
                    "SELECT 1 FROM policy_science_families WHERE family_id=?", (family_id,)).fetchone()):
                raise HTTPException(404, {"code": "family_missing", "message": "The requested research family does not exist"})
            return PolicyScienceService(conn).progress(family_id)

    @app.get("/api/runs/{run_id}/research-requests")
    def requests(run_id: str):
        with _read(get_workspace(run_id)) as conn:
            value = PolicyScienceService(conn).observation()
            return {"mandate": value["mandate"], "requests": value["requests"], "responses": value["responses"]}

    @app.post("/api/runs/{run_id}/research-requests/{request_id}/responses")
    def respond(run_id: str, request_id: str, request: ResearchResponse):
        from ..p1a.db import Database
        from ..execution.service import RuntimeService
        from ..execution.context import execution_scope
        from ..storage.readonly import is_readonly_workspace
        workspace = get_workspace(run_id)
        checker = getattr(workspace, "is_readonly", None)
        is_ro = (
            checker()
            if callable(checker)
            else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))
        )
        if is_ro:
            raise HTTPException(409, detail="Workspace is read-only")
        db = Database(workspace.db_path)
        try:
            service = PolicyScienceService(db.conn)
            service.initialize()
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            command = {"kind": "research_response", "request_id": request_id, **request.model_dump(mode="json")}
            execution = runtime.submit(command, idempotency_key="research-response:" + request.idempotency_key,
                                       source="human", actor=request.actor, budget_microusd=0, config={"mode": "local"})
            def apply():
                return service.respond(request_id, **request.model_dump(mode="json"))
            if execution["status"] == "completed":
                result = apply()
            else:
                with execution_scope(db, kind="research_response", execution_id=execution["execution_id"]):
                    result = apply()
            from ..policy.user_wait import requests, resume_answered
            original = next((q for q in requests(db.conn) if q['request_id'] == request_id), None)
            origin = runtime.get_execution(original['execution_id']) if original and original['execution_id'] else None
            if origin and not origin['config'].get('batch_binding'):
                resumed = resume_answered(db.conn, origin)
                if resumed:
                    from .execution_api import resume_worker
                    resume_worker(app, workspace, runtime.get_execution(origin['execution_id']))
                    result = {**result, 'resumed_execution_id':origin['execution_id']}
            return result
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            db.close()
