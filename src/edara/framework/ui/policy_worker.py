"""Local Policy workers over durable execution roots; each thread owns its connections."""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..execution.service import RuntimeService, TERMINAL
from ..execution.store import canonical, digest, has_table, now, row, transaction
from ..p1a.db import Database
from ..policy.runtime import build_tree_engine, freeze_runtime_config
from ..storage.readonly import is_readonly_workspace, readonly_connection
from .profiles import TREE_PLAN_SCOPE, TREE_SCOPE, validate_tree_config
from .research_api import active_round_id_32t, read_mandate_32t, read_requests_32t


def _ensure_writable_workspace(workspace: Path | str) -> None:
    if is_readonly_workspace(Path(workspace)):
        raise FrameworkError("readonly_workspace", "Workspace is read-only")


def merge_parser_defaults(config: dict, defaults: dict | None) -> dict:
    """Fill missing parser_config/p2_parser_config from UI policy_defaults (dict or JSON path)."""
    if not defaults:
        return config
    merged = dict(config)
    for key in ("parser_config", "p2_parser_config"):
        if merged.get(key) is not None or not defaults.get(key):
            continue
        val = defaults[key]
        raw = dict(val) if isinstance(val, dict) else json.loads(Path(val).read_text(encoding="utf-8"))
        merged[key] = raw.get("parser_config", raw) if isinstance(raw, dict) else raw
    return merged


def research_role_requirements(scope):
    roles = ('policy_model_config', 'p2_model_config', 'p2_critic_model_config',
             'p3_editor_model_config', 'experiment_plan_model_config', 'review_model_configs')
    if scope == 'research_plan':
        return roles + ('audit_model_config',)
    return roles + ('implementation_model_config', 'reference_analyst_model_config',
                    'implementation_verifier_model_config')


def validate_research_preparation(config):
    """The normal start boundary also serves explicitly bounded research trees."""
    if not config.get('research_tree') and config.get('authorization_scope') not in {TREE_SCOPE, TREE_PLAN_SCOPE}:
        return
    try:
        configured = validate_tree_config(config)
    except FrameworkError as error:
        raise FrameworkError('research_tree_authority_required', str(error)) from error
    if not configured:
        raise FrameworkError('research_tree_authority_required', 'DFS requires an explicit scope and matching completion target')
    if config.get('authorization_scope') == TREE_SCOPE:
        from ..experiments.acquisition import validate_preparation_policy
        validate_preparation_policy(config.get('preparation') or {})
    if config.get('mode', 'fake') == 'live':
        for role in research_role_requirements(config.get('authorization_scope')):
            if not config.get(role):
                code = ('review_config_required' if role == 'review_model_configs' else
                        'research_plan_role_missing' if config.get('authorization_scope') == TREE_PLAN_SCOPE else 'preparation_role_missing')
                raise FrameworkError(code, 'Research requires the configured role: ' + role)
        if config.get('authorization_scope') == TREE_PLAN_SCOPE and (not isinstance(config['review_model_configs'], (list, tuple)) or len(config['review_model_configs']) != 3):
            raise FrameworkError('review_config_required', 'The Topic-to-Plan chain requires three Proposal reviewer slots')


class PolicyWorkerManager:
    def __init__(self, runtime_factory=None):
        self.jobs = {}
        self._lock = threading.Lock()
        self.runtime_factory = runtime_factory

    def _build_engine(self, workspace, config, execution_id):
        if self.runtime_factory is None:
            return build_tree_engine(workspace, config, execution_id=execution_id)
        try:
            params = inspect.signature(self.runtime_factory).parameters
        except (TypeError, ValueError):
            params = {}
        if "execution_id" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return self.runtime_factory(workspace, config, execution_id=execution_id)
        return self.runtime_factory(workspace, config)

    def _ensure_needs_resources_request(self, workspace, execution_id: str, result: dict) -> None:
        db = Database(Path(workspace) / "research.db")
        try:
            if not has_table(db.conn, "jobs") or not has_table(db.conn, "execution_state") or not has_table(db.conn, "execution_commands"):
                return
            existing_requests = read_requests_32t(db.conn, execution_id)
            open_request = next((q for q in existing_requests if not q.get("answered")), None)
            if open_request is not None:
                result.setdefault("request_id", open_request["request_id"])
                return
            bound_job = row(
                db.conn,
                "SELECT job_id FROM jobs WHERE job_id=? AND execution_id=?",
                (execution_id, execution_id),
            )
            if bound_job is None:
                bound_job = row(
                    db.conn,
                    "SELECT job_id FROM jobs WHERE execution_id=? ORDER BY rowid DESC LIMIT 1",
                    (execution_id,),
                )
            if bound_job is None:
                return
            mandate = read_mandate_32t(db.conn)
            expected_mandate_version = mandate.get("mandate_version") if mandate else None
            stage = str(result.get("stage") or "research")
            request_seq = len(existing_requests)
            aid = active_round_id_32t(db.conn)
            req_body = {
                **({"round_id": aid} if aid else {}),
                "status": "needs_resources",
                "question": f"Configure required model or stage resources for {stage} ({execution_id}).",
                "reason": f"Resources or stage adapters are not configured for {stage}.",
                "expected_mandate_version": expected_mandate_version,
                "idempotency_key": f"worker-needs-resources:{execution_id}:{stage}:{request_seq}",
                "job_id": bound_job["job_id"],
            }
            req_hash = digest(req_body)
            identity = "question-" + req_hash
            stamp = now()
            created = {
                **req_body,
                "request_id": identity,
                "execution_id": execution_id,
                "request_kind": "needs_resources",
                "payload": req_body,
                "answered": False,
                "created_at": stamp,
            }
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (f"research-req:{identity}", req_hash, "research_request", execution_id, canonical(created), stamp),
                )
            result.setdefault("request_id", created["request_id"])
        finally:
            db.close()

    def _finish_with_lease(
        self,
        workspace,
        execution_id: str,
        *,
        status: str,
        result: dict | None = None,
        error: Exception | None = None,
        allowed_statuses: tuple[str, ...] = ("queued", "running"),
    ) -> None:
        from ..execution.context import inherited_execution_context
        db = Database(Path(workspace) / "research.db")
        try:
            service = RuntimeService(db.conn)
            latest = service.get_execution(execution_id)
            if not latest or latest["status"] not in allowed_statuses:
                return
            if latest["status"] == "queued":
                service.finish(execution_id, status, result=result, error=error)
                return
            token = service.claim_owner("policy-worker", ttl_seconds=30)
            try:
                snap = {
                    "database": str((Path(workspace) / "research.db").resolve()),
                    "execution_id": execution_id,
                    "owner_token": token,
                    "control_revision": latest["control_revision"],
                }
                with inherited_execution_context(snap):
                    service.finish(execution_id, status, result=result, error=error)
            finally:
                service.release(token)
        except Exception:
            return
        finally:
            db.close()

    def _start_thread(self, workspace, run_id, execution_id):
        _ensure_writable_workspace(workspace)
        from ..execution.batch import guard_execution
        with readonly_connection(Path(workspace) / 'research.db') as conn:
            guard_execution(conn, RuntimeService(conn).get_execution(execution_id))
        with self._lock:
            if self.active(run_id):
                return

            def work():
                while True:
                    db = Database(Path(workspace) / "research.db")
                    service = RuntimeService(db.conn)
                    try:
                        state = service.get_execution(execution_id)
                        if state is None or state["status"] in TERMINAL or state["desired_control"] != "run":
                            if state:
                                service.acknowledge(execution_id)
                            return
                        config = state["config"]
                        status = state["status"]
                    finally:
                        db.close()

                    engine = self._build_engine(workspace, config, execution_id)
                    try:
                        if status in {"paused", "waiting"}:
                            result = engine.resume(execution_id)
                        else:
                            result = engine.run()
                        if isinstance(result, dict) and result.get("status") == "needs_resources":
                            self._ensure_needs_resources_request(workspace, execution_id, result)
                            self._finish_with_lease(
                                workspace,
                                execution_id,
                                status="waiting",
                                result=result,
                                allowed_statuses=("running", "queued"),
                            )
                        return
                    except Exception as error:
                        code = getattr(error, "code", "worker_failed")
                        if code == "runtime_owned":
                            time.sleep(0.1)
                            continue
                        self._finish_with_lease(
                            workspace,
                            execution_id,
                            status="failed",
                            error=error,
                            allowed_statuses=("queued", "running"),
                        )
                        return
                    finally:
                        close = getattr(engine, "close", None)
                        if callable(close):
                            close()

            thread = threading.Thread(target=work, name=f"policy-{run_id}", daemon=True)
            self.jobs[run_id] = thread
            thread.start()

    def start(self, workspace: Path, config: dict, *, idempotency_key: str):
        workspace = Path(workspace)
        _ensure_writable_workspace(workspace)
        validate_research_preparation(config)
        config = {
            **{key: value for key, value in config.items() if key not in {"max_steps", "auto_continue"}},
            "policy_protocol": "tree-pipeline/v2",
            "engine": "tree",
        }
        config = freeze_runtime_config(config)
        run_id = "policy-" + hashlib.sha256((str(workspace.resolve()) + idempotency_key).encode()).hexdigest()[:16]
        db = Database(workspace / "research.db")
        try:
            service = RuntimeService(db.conn)
            service.initialize()
            execution = service.submit({"kind": "policy", "policy_run_id": run_id},
                                       idempotency_key=idempotency_key, source="human", actor="ui",
                                       budget_microusd=int(config.get("budget_microusd", 0)), config=config)
        finally:
            db.close()
        if execution["status"] not in TERMINAL:
            try:
                self._start_thread(workspace, run_id, execution["execution_id"])
            except FrameworkError as error:
                if error.code != 'batch_queue_wait':
                    raise
        return {"policy_run_id": run_id, "execution_id": execution["execution_id"],
                "job_id": execution["job_id"], "status": execution["status"]}

    def resume_execution(self, workspace: Path, execution: dict, *, batch_dispatch=False):
        _ensure_writable_workspace(workspace)
        command = execution["command"]
        run_id = command.get("policy_run_id") or (execution.get("resume_target") or {}).get("policy_run_id")
        if command.get("kind") != "policy" or not run_id:
            raise FrameworkError("execution_command_invalid", "This execution is not a Policy run")
        if execution['config'].get('batch_binding') and not batch_dispatch:
            from ..execution.batch import BatchService
            return BatchService(execution['config']['batch_binding']['registry_path'], worker_manager=self).enqueue_runtime_resume(execution)
        self._start_thread(workspace, run_id, execution["execution_id"])

    def active(self, run_id):
        thread = self.jobs.get(run_id)
        return bool(thread and thread.is_alive())
