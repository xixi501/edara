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


def register_policy_routes(app, get_workspace):
    @app.get('/api/runs/{run_id}/research-tree')
    def research_tree(run_id: str):
        from ..policy.research_observation import tree_projection
        with _read(get_workspace(run_id)) as conn:
            return tree_projection(conn)

    @app.get("/api/runs/{run_id}/policy/observation")
    def observation(run_id: str):
        from ..policy.research_observation import snapshot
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
