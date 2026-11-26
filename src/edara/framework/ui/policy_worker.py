"""Local Policy workers over durable execution roots; each thread owns its connections."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..execution.context import execution_scope
from ..execution.service import RuntimeService, TERMINAL
from ..p1a.db import Database
from ..policy.loop import PolicyLoop
from ..policy.runtime import build, freeze_runtime_config
from ..storage.readonly import is_readonly_workspace, readonly_connection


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
    from ..policy.research_tree import validate_config, SCOPE, PLAN_SCOPE
    if not config.get('research_tree') and config.get('authorization_scope') not in {SCOPE, PLAN_SCOPE}:
        return
    try:
        configured = validate_config(config)
    except FrameworkError as error:
        raise FrameworkError('research_tree_authority_required', str(error)) from error
    if not configured:
        raise FrameworkError('research_tree_authority_required', 'DFS requires an explicit scope and matching completion target')
    if config.get('authorization_scope') == SCOPE:
        from ..experiments.acquisition import validate_preparation_policy
        validate_preparation_policy(config.get('preparation') or {})
    if config.get('mode', 'fake') == 'live':
        for role in research_role_requirements(config.get('authorization_scope')):
            if not config.get(role):
                code = ('review_config_required' if role == 'review_model_configs' else
                        'research_plan_role_missing' if config.get('authorization_scope') == PLAN_SCOPE else 'preparation_role_missing')
                raise FrameworkError(code, 'Research requires the configured role: ' + role)
        if config.get('authorization_scope') == PLAN_SCOPE and (not isinstance(config['review_model_configs'], (list, tuple)) or len(config['review_model_configs']) != 3):
            raise FrameworkError('review_config_required', 'The Topic-to-Plan chain requires three Proposal reviewer slots')


class PolicyWorkerManager:
    def __init__(self, runtime_factory=None):
        self.jobs = {}
        self._lock = threading.Lock()
        self.runtime_factory = runtime_factory or build

    def _start_thread(self, workspace, run_id, execution_id):
        _ensure_writable_workspace(workspace)
        from ..execution.batch import guard_execution
        with readonly_connection(Path(workspace) / 'research.db') as conn:
            guard_execution(conn, RuntimeService(conn).get_execution(execution_id))
        with self._lock:
            if self.active(run_id):
                return

            def work():
                db = Database(Path(workspace) / "research.db")
                service = RuntimeService(db.conn)
                try:
                    while True:
                        state = service.get_execution(execution_id)
                        if state is None or state["status"] in TERMINAL or state["desired_control"] != "run":
                            if state:
                                service.acknowledge(execution_id)
                            return
                        config = state["config"]
                        try:
                            with execution_scope(db, kind="policy", execution_id=execution_id):
                                runtime = self.runtime_factory(workspace, config)
                                try:
                                    exists = db.fetchone("SELECT 1 FROM sqlite_master WHERE name='policy_runs'")
                                    resume = bool(exists and db.fetchone("SELECT 1 FROM policy_runs WHERE policy_run_id=?", (run_id,)))
                                    PolicyLoop(workspace, runtime.policy, runtime.dispatcher,
                                               mode=config.get("mode", "fake"),
                                               budget_microusd=int(config.get("budget_microusd", 0)),
                                               allow_new_version=bool(config.get("allow_new_version", False)),
                                               execute=bool(config.get("execute", True)), audit_model=runtime.audit,
                                               run_id=run_id, resume=resume, config=config,
                                               execution_id=execution_id).run()
                                finally:
                                    runtime.close()
                            return
                        except Exception as error:
                            code = getattr(error, "code", "worker_failed")
                            if code == "runtime_owned":
                                time.sleep(0.1)
                                continue
                            state = service.get_execution(execution_id)
                            if state and state["status"] == "queued":
                                service.finish(execution_id, "failed", error=error)
                            return
                finally:
                    db.close()

            thread = threading.Thread(target=work, name=f"policy-{run_id}", daemon=True)
            self.jobs[run_id] = thread
            thread.start()

    def start(self, workspace: Path, config: dict, *, idempotency_key: str):
        workspace = Path(workspace)
        _ensure_writable_workspace(workspace)
        validate_research_preparation(config)
        from ..policy.offers import PROTOCOL
        config = {"policy_protocol": PROTOCOL, **{key: value for key, value in config.items()
                                                  if key not in {"max_steps", "auto_continue"}}}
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
