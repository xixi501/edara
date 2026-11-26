"""Read-only execution observations and explicit human control/budget commands."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Literal
import json
import threading
import time

from fastapi import HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..domain.contracts import FrameworkError
from ..execution.service import RuntimeService
from ..execution.operations import OperationService
from ..execution.store import has_table
from ..storage.readonly import is_readonly_workspace
from .research_api import _http_error


def _require_writable_workspace(workspace) -> None:
    checker = getattr(workspace, "is_readonly", None)
    is_ro = (
        checker()
        if callable(checker)
        else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))
    )
    if is_ro:
        raise HTTPException(409, detail="Workspace is read-only")


class HumanCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    actor: str = Field(default="user", min_length=1, max_length=80)
    reason: str = Field(min_length=3, max_length=2000)


class ControlCommand(HumanCommand):
    action: Literal["pause", "resume", "stop"]
    expected_control_revision: int = Field(ge=0)


class TechnicalRecoveryCommand(HumanCommand):
    expected_preview_id: str = Field(min_length=1)
    expected_control_revision: int = Field(ge=0)


class MainlineRecoveryCommand(TechnicalRecoveryCommand):
    policy: Literal['idea-first-evidence/v3'] | None = None


class PreparationPolicyCommand(TechnicalRecoveryCommand):
    request_id: str = Field(min_length=1)


class BudgetCommand(HumanCommand):
    amount_microusd: int = Field(ge=0, strict=True)


class ExecutionSubmitCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["policy", "research_review"]
    parameters: dict


class SavedRawEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["saved_raw"]
    raw_id: str = Field(min_length=1)


class ReconciliationCommand(HumanCommand):
    expected_request_hash: str = Field(min_length=1)
    evidence: SavedRawEvidence


class ReconciliationWorkers:
    def __init__(self):
        self._threads = {}
        self._lock = threading.Lock()

    def start(self, workspace, execution):
        ws_path = getattr(workspace, "path", workspace)
        checker = getattr(workspace, "is_readonly", None)
        is_ro = (
            checker()
            if callable(checker)
            else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(ws_path))
        )
        if is_ro:
            raise FrameworkError("readonly_workspace", "Workspace is read-only")
        identity = execution["execution_id"]
        with self._lock:
            current = self._threads.get(identity)
            if current and current.is_alive():
                return

            def work():
                from ..execution.context import execution_scope
                from ..execution.service import TERMINAL
                from ..p1a.db import Database, now
                from ..execution.store import canonical
                db = Database(workspace.db_path)
                runtime = RuntimeService(db.conn)
                try:
                    while True:
                        state = runtime.get_execution(identity)
                        if state["status"] in TERMINAL or state["desired_control"] != "run":
                            runtime.acknowledge(identity)
                            return
                        try:
                            with execution_scope(db, kind="operation_reconciliation", execution_id=identity):
                                command = state["command"]
                                operations = OperationService(db.conn)
                                operation = operations.get(command["operation_id"])
                                if operation is None or operation["request_hash"] != command["expected_request_hash"]:
                                    raise FrameworkError("stale_snapshot", "Operation request changed")
                                consumer = "job-reconcile-" + identity
                                with db.conn:
                                    db.execute("INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) "
                                               "VALUES(?,?,?,?,?,?,?)", (consumer, "execution", "operation_reconciliation", "execution_recovery",
                                               "running", canonical(command), now()))
                                    runtime.bind_job(consumer, identity)
                                if command.get("processing") == "structured_output":
                                    from ..policy.audit_recovery import legacy_output_contract, apply_output_recovery
                                    result = apply_output_recovery(db.conn, command["operation_id"], job_id=consumer,
                                        legacy_contract=legacy_output_contract(db.conn, command["operation_id"]))
                                else:
                                    result = operations.reconcile_evidence(command["operation_id"], command["evidence"], job_id=consumer)
                                with db.conn:
                                    db.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                                               (canonical(result), now(), consumer))
                                runtime.finish(identity, result=result)
                            return
                        except Exception as error:
                            if getattr(error, "code", None) == "runtime_owned":
                                time.sleep(0.1)
                                continue
                            return
                finally:
                    db.close()

            thread = threading.Thread(target=work, name=f"reconcile-{identity}", daemon=True)
            self._threads[identity] = thread
            thread.start()


@contextmanager
def execution_connection(workspace, *, write=False):
    if write:
        _require_writable_workspace(workspace)
        if not workspace.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        from ..p1a.db import Database
        db = Database(workspace.db_path)
        conn = db.conn
    else:
        db = None
        conn = workspace.connect()
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
    try:
        runtime = RuntimeService(conn)
        if write:
            runtime.initialize()
        yield runtime
    except FrameworkError as error:
        raise _http_error(error) from error
    finally:
        db.close() if db else conn.close()


def resume_worker(app, workspace, execution):
    _require_writable_workspace(workspace)
    with execution_connection(workspace) as runtime:
        execution = http_execution_view(runtime.conn, execution)
        require_http_resume(execution)
    kind = execution["command"].get("kind")
    if kind == "policy":
        app.state.policy_workers.resume_execution(workspace.path, execution)
    elif kind in {"research_review", "research_review_recovery"}:
        app.state.research_review_workers.resume_execution(workspace, execution, factory=app.state.research_review_factory)
    elif kind == "operation_reconciliation":
        app.state.operation_reconciliation_workers.start(workspace, execution)
    elif kind == "experiment":
        app.state.experiment_workers.start(workspace, execution)
    else:
        raise HTTPException(422, {"code": "execution_command_invalid", "message": "No resumable worker is registered for this command"})


def http_execution_view(conn, execution, *, recovery_detail=True):
    """Advertise only controls for which this HTTP host has a concrete worker."""
    value = dict(execution)
    from ..execution.model_recovery import execution_status
    value['recovery_state']=execution_status(conn,execution,detail=recovery_detail)
    command = value.get("command") or {}
    kind = command.get("kind")
    supported, target = False, None
    if kind == "policy":
        policy_id = command.get("policy_run_id")
        if not policy_id and has_table(conn, "policy_runs"):
            columns = {row[1] for row in conn.execute("PRAGMA table_info(policy_runs)")}
            if "execution_id" in columns:
                matches = conn.execute("SELECT policy_run_id FROM policy_runs WHERE execution_id=?", (value["execution_id"],)).fetchall()
                policy_id = matches[0][0] if len(matches) == 1 else None
        supported = isinstance(policy_id, str) and bool(policy_id)
        target = {"policy_run_id": policy_id} if supported else None
    elif kind in {"research_review", "research_review_recovery"}:
        from ..research.models import ReviewRequest
        try:
            ReviewRequest.model_validate(command.get("request"))
            supported = isinstance(command.get("bundle_id"), str) and bool(command["bundle_id"])
        except ValidationError:
            pass
    elif kind == "operation_reconciliation":
        try:
            SavedRawEvidence.model_validate(command.get("evidence"))
            supported = bool(command.get("operation_id") and command.get("expected_request_hash"))
        except ValidationError:
            pass
    elif kind == "experiment":
        from .experiment_api import ExperimentCommand
        try:
            ExperimentCommand.model_validate(command.get("request"))
            supported = True
        except ValidationError:
            pass
    value["runtime_available_actions"] = list(value.get("available_actions", []))
    value["available_actions"] = [action for action in value["runtime_available_actions"] if action != "resume" or supported]
    value["resume_channel"] = "http_or_cli" if supported else "cli"
    value["http_resume_supported"] = supported
    value["resume_target"] = target
    if not supported:
        value["http_resume_blocker"] = {"code": "cli_resume_required",
                                         "message": "Resume with the matching CLI and --execution-id; this HTTP host has no bound worker for the command"}
    return value


def require_http_resume(execution):
    if not execution.get("http_resume_supported"):
        raise HTTPException(422, execution.get("http_resume_blocker") or {
            "code": "execution_command_invalid", "message": "No resumable HTTP worker is registered"})


def output_recovery_view(conn, operation):
    """Explain saved-output recovery without allocating a consumer or processing row."""
    from ..policy.audit_recovery import legacy_output_contract, preview_output_recovery
    contract = legacy_output_contract(conn, operation["operation_id"])
    return preview_output_recovery(conn, operation["operation_id"], legacy_contract=contract)


def operation_view(conn, operation):
    history = [dict(item) for item in conn.execute(
        "SELECT * FROM execution_processing WHERE operation_id=? ORDER BY rowid LIMIT 101",
        (operation["operation_id"],))]
    from ..execution.model_recovery import state
    transport = None if operation['profile'].get('effect_type') else state(conn,operation)
    return {**operation, 'transport_recovery': transport, "processing_history": [
        {**item, "result": json.loads(item["result_json"]) if item["result_json"] else None}
        for item in history[:100]], "processing_history_truncated": len(history) > 100,
        "output_recovery": output_recovery_view(conn, operation)}


def register_execution_routes(app, get_workspace):
    app.state.operation_reconciliation_workers = ReconciliationWorkers()

    @app.get('/api/runs/{run_id}/executions/{execution_id}/preparation-policy-preview')
    def preparation_policy_preview(run_id: str, execution_id: str, request_id: str):
        from ..experiments.responsibility import adoption_preview
        with execution_connection(get_workspace(run_id)) as runtime:
            return adoption_preview(runtime.conn,execution_id,request_id)

    @app.post('/api/runs/{run_id}/executions/{execution_id}/preparation-policy')
    def preparation_policy_adopt(run_id: str, execution_id: str, request: PreparationPolicyCommand):
        from contextlib import closing
        import sqlite3
        from ..experiments.responsibility import adopt
        workspace = get_workspace(run_id)
        _require_writable_workspace(workspace)
        try:
            with closing(sqlite3.connect(workspace.db_path.as_uri()+'?mode=rw',uri=True)) as conn:
                conn.row_factory=sqlite3.Row
                return adopt(conn,execution_id,**request.model_dump())
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.get("/api/runs/{run_id}/executions/{execution_id}/technical-recovery-preview")
    def technical_recovery_preview(run_id: str, execution_id: str, policy: Literal['idea-first-evidence/v3'] | None = None):
        from ..policy.technical_recovery import preview
        with execution_connection(get_workspace(run_id)) as runtime:
            return preview(runtime.conn, execution_id, policy=policy)

    @app.post("/api/runs/{run_id}/executions/{execution_id}/technical-recovery")
    def technical_recover(run_id: str, execution_id: str, request: MainlineRecoveryCommand):
        from ..policy.technical_recovery import apply
        from contextlib import closing
        import sqlite3
        workspace = get_workspace(run_id)
        _require_writable_workspace(workspace)
        try:
            with closing(sqlite3.connect(workspace.db_path.as_uri() + '?mode=rw', uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                # Explicit policy adoption may create a paused successor;
                # applying a receipt never starts a worker.
                return apply(conn, execution_id, **request.model_dump())
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.get('/api/runs/{run_id}/executions/{execution_id}/model-recovery-preview')
    def model_recovery_preview(run_id: str, execution_id: str):
        from ..execution.model_recovery import preview
        with execution_connection(get_workspace(run_id)) as runtime:
            return preview(runtime.conn,execution_id)

    @app.post('/api/runs/{run_id}/executions/{execution_id}/model-recovery')
    def model_recover(run_id: str, execution_id: str, request: TechnicalRecoveryCommand):
        from ..execution.model_recovery import apply
        from contextlib import closing
        import sqlite3
        workspace = get_workspace(run_id)
        _require_writable_workspace(workspace)
        try:
            with closing(sqlite3.connect(workspace.db_path.as_uri()+'?mode=rw',uri=True)) as conn:
                conn.row_factory=sqlite3.Row
                return apply(conn,execution_id,**request.model_dump())
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.post("/api/runs/{run_id}/executions", status_code=202)
    def submit_execution(run_id: str, request: ExecutionSubmitCommand):
        _require_writable_workspace(get_workspace(run_id))
        try:
            return app.state.execution_submitters[request.kind](run_id, request.parameters)
        except ValidationError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/runs/{run_id}/execution-state")
    def snapshot(run_id: str):
        with execution_connection(get_workspace(run_id)) as runtime:
            value = runtime.snapshot()
            return {**value, "executions": [http_execution_view(runtime.conn, item) for item in value["executions"]]}

    @app.get("/api/runs/{run_id}/executions")
    def executions(run_id: str):
        with execution_connection(get_workspace(run_id)) as runtime:
            return {"executions": [http_execution_view(runtime.conn, item) for item in runtime.executions()]}

    @app.get("/api/runs/{run_id}/executions/{execution_id}")
    def execution(run_id: str, execution_id: str):
        with execution_connection(get_workspace(run_id)) as runtime:
            value = runtime.get_execution(execution_id)
            if value is None:
                raise HTTPException(404, "unknown execution")
            return http_execution_view(runtime.conn, value)

    @app.get("/api/runs/{run_id}/budget")
    def budget(run_id: str, scope_id: str = "topic"):
        with execution_connection(get_workspace(run_id)) as runtime:
            scopes = ([dict(item) for item in runtime.conn.execute("SELECT * FROM execution_scopes ORDER BY rowid LIMIT 501")]
                      if has_table(runtime.conn, "execution_scopes") else [])
            grants = ([dict(item) for item in runtime.conn.execute("SELECT * FROM execution_grants WHERE scope_id=? ORDER BY rowid DESC LIMIT 201", (scope_id,))]
                      if has_table(runtime.conn, "execution_grants") else [])
            return {**runtime.budget(scope_id), "scopes": scopes[:500], "scopes_truncated": len(scopes) > 500,
                    "grants": grants[:200], "grants_truncated": len(grants) > 200}

    @app.post("/api/runs/{run_id}/budget/open")
    def open_budget(run_id: str, request: BudgetCommand):
        with execution_connection(get_workspace(run_id), write=True) as runtime:
            return runtime.open_budget(request.amount_microusd, idempotency_key=request.idempotency_key,
                                       actor=request.actor, reason=request.reason)

    @app.post("/api/runs/{run_id}/budget/grants")
    def grant(run_id: str, request: BudgetCommand, scope_id: str = "topic"):
        with execution_connection(get_workspace(run_id), write=True) as runtime:
            return runtime.grant(scope_id, request.amount_microusd, idempotency_key=request.idempotency_key,
                                 actor=request.actor, reason=request.reason)

    @app.post("/api/runs/{run_id}/executions/{execution_id}/controls", status_code=202)
    def control(run_id: str, execution_id: str, request: ControlCommand):
        workspace = get_workspace(run_id)
        with execution_connection(workspace, write=True) as runtime:
            current = runtime.get_execution(execution_id)
            if request.action == "resume" and current:
                require_http_resume(http_execution_view(runtime.conn, current))
            result = runtime.control(execution_id, request.action, expected_control_revision=request.expected_control_revision,
                                     idempotency_key=request.idempotency_key, reason=request.reason)
            state = runtime.get_execution(execution_id)
        if request.action == "resume":
            resume_worker(app, workspace, state)
        return result

    @app.get("/api/runs/{run_id}/operations")
    def operations(run_id: str, cursor: int | None = Query(default=None, ge=1),
                   limit: int = Query(default=25, ge=1, le=100), execution_id: str | None = None,
                   phase: str | None = None):
        with execution_connection(get_workspace(run_id)) as runtime:
            if not has_table(runtime.conn, "execution_operations"):
                return {"operations": [], "next_cursor": None, "total": 0, "truncated": False,
                        "aggregate_cost_microusd": 0, "aggregate_hold_microusd": 0}
            where, params = [], []
            if execution_id:
                where.append("o.execution_id=?")
                params.append(execution_id)
            if phase:
                where.append("j.phase=?")
                params.append(phase)
            condition = " WHERE " + " AND ".join(where) if where else ""
            join = " FROM execution_operations o LEFT JOIN jobs j ON j.job_id=o.job_id"
            total = runtime.conn.execute("SELECT COUNT(*)" + join + condition, params).fetchone()[0]
            sums = runtime.conn.execute("SELECT COALESCE(SUM(a.cost_microusd),0),COALESCE(SUM(a.held_microusd),0) "
                                       "FROM execution_attempts a WHERE a.operation_id IN (SELECT o.operation_id" + join + condition + ")", params).fetchone()
            if cursor is not None:
                where.append("o.rowid<?")
                params.append(cursor)
            condition = " WHERE " + " AND ".join(where) if where else ""
            records = runtime.conn.execute("SELECT o.operation_id,o.rowid AS page_row" + join + condition + " ORDER BY o.rowid DESC LIMIT ?", [*params, limit + 1]).fetchall()
            service = OperationService(runtime.conn)
            return {"operations": [service.get(row[0]) for row in records[:limit]], "truncated": len(records) > limit,
                    "next_cursor": records[limit-1][1] if len(records) > limit else None, "total": total,
                    "aggregate_cost_microusd": sums[0], "aggregate_hold_microusd": sums[1]}

    @app.get("/api/runs/{run_id}/operations/{operation_id}")
    def operation(run_id: str, operation_id: str):
        with execution_connection(get_workspace(run_id)) as runtime:
            value = OperationService(runtime.conn).get(operation_id)
            if value is None:
                raise HTTPException(404, "unknown operation")
            return operation_view(runtime.conn, value)

    @app.get("/api/runs/{run_id}/operations/{operation_id}/output-recovery-preview")
    def output_recovery(run_id: str, operation_id: str):
        with execution_connection(get_workspace(run_id)) as runtime:
            value = OperationService(runtime.conn).get(operation_id)
            if value is None:
                raise HTTPException(404, "unknown operation")
            return output_recovery_view(runtime.conn, value)

    @app.post("/api/runs/{run_id}/operations/{operation_id}/reconciliations", status_code=202)
    def reconcile(run_id: str, operation_id: str, request: ReconciliationCommand):
        return submit_reconciliation(run_id, operation_id, request)

    @app.post("/api/runs/{run_id}/operations/{operation_id}/output-recoveries", status_code=202)
    def recover_output(run_id: str, operation_id: str, request: ReconciliationCommand):
        return submit_reconciliation(run_id, operation_id, request, structured=True)

    def submit_reconciliation(run_id, operation_id, request, *, structured=False):
        workspace = get_workspace(run_id)
        with execution_connection(workspace, write=True) as runtime:
            operation = OperationService(runtime.conn).get(operation_id)
            if operation is None:
                raise HTTPException(404, "unknown operation")
            if operation["request_hash"] != request.expected_request_hash:
                raise FrameworkError("stale_snapshot", "Operation request changed")
            if not operation.get("raw") or operation["raw"]["raw_id"] != request.evidence.raw_id:
                raise FrameworkError("unsupported_evidence", "Reconciliation only consumes this operation's saved raw response")
            if structured:
                preview = output_recovery_view(runtime.conn, operation)
                if preview["status"] != "ready":
                    raise HTTPException(422, {"code": "output_contract_blocked", "message": "Original output is not locally recoverable",
                                              "diagnostics": preview.get("diagnostics")})
            execution = runtime.submit({"kind": "operation_reconciliation", "operation_id": operation_id,
                                        "expected_request_hash": request.expected_request_hash,
                                        "evidence": request.evidence.model_dump(), "reason": request.reason,
                                        **({"processing": "structured_output"} if structured else {})},
                                       idempotency_key=request.idempotency_key, source="human", actor=request.actor,
                                       budget_microusd=0, config={"mode": "recovery"})
        if execution["status"] not in {"completed", "stopped", "failed"}:
            app.state.operation_reconciliation_workers.start(workspace, execution)
        return {"execution_id": execution["execution_id"], "job_id": execution["job_id"], "status": execution["status"]}
