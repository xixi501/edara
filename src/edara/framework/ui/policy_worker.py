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
from .profiles import REVIEW_PANEL_ROLE, TREE_PLAN_SCOPE, TREE_SCOPE, resolve_legacy_roles, validate_tree_config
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
    return ('fast_extract', 'author_reasoning', REVIEW_PANEL_ROLE)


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
        normalized = resolve_legacy_roles(config)
        for role in research_role_requirements(config.get('authorization_scope')):
            if not normalized.get(role):
                code = ('review_config_required' if role in {REVIEW_PANEL_ROLE, 'review_model_configs'} else
                        'research_plan_role_missing' if config.get('authorization_scope') == TREE_PLAN_SCOPE else 'preparation_role_missing')
                raise FrameworkError(code, 'Research requires the configured role: ' + role)
        panel = normalized.get(REVIEW_PANEL_ROLE)
        requires_three = (
            config.get('authorization_scope') == TREE_PLAN_SCOPE
            or config.get('execution_profile') in {'tree_research', 'rsi_closed_loop'}
        )
        if requires_three and (not isinstance(panel, (list, tuple)) or len(panel) != 3):
            raise FrameworkError('review_config_required', 'The Topic-to-Plan chain requires three Proposal reviewer slots')


class PolicyWorkerManager:
    def __init__(
        self,
        runtime_factory=None,
        *,
        max_global_concurrent: int = 0,
        max_per_user_concurrent: int = 0,
        secret_resolver=None,
    ):
        self.jobs = {}
        self._job_owners: dict[str, str] = {}
        self._pending_queue: list[tuple[Path, str, str, str | None]] = []
        self._lock = threading.Lock()
        self.runtime_factory = runtime_factory
        self.max_global_concurrent = max(0, int(max_global_concurrent))
        self.max_per_user_concurrent = max(0, int(max_per_user_concurrent))
        self.secret_resolver = secret_resolver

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

    def _prune_dead_locked(self) -> None:
        dead = [rid for rid, th in list(self.jobs.items()) if not th.is_alive()]
        for rid in dead:
            self.jobs.pop(rid, None)
            self._job_owners.pop(rid, None)

    def _can_launch_locked(self, owner_key: str) -> bool:
        self._prune_dead_locked()
        active_global = max(len(self.jobs), len(self._job_owners))
        if self.max_global_concurrent > 0 and active_global >= self.max_global_concurrent:
            return False
        if self.max_per_user_concurrent > 0:
            user_active = sum(1 for v in self._job_owners.values() if v == owner_key)
            if user_active >= self.max_per_user_concurrent:
                return False
        return True

    def _drain_queue(self) -> None:
        to_launch: list[tuple[Path, str, str, str | None]] = []
        with self._lock:
            self._prune_dead_locked()
            idx = 0
            while idx < len(self._pending_queue):
                ws, rid, eid, owner_uid = self._pending_queue[idx]
                owner_key = owner_uid or "__local__"
                if self._can_launch_locked(owner_key):
                    self._pending_queue.pop(idx)
                    to_launch.append((ws, rid, eid, owner_uid))
                    # Reserve slot via placeholder until thread starts below.
                    self._job_owners[rid] = owner_key
                else:
                    idx += 1
        for ws, rid, eid, owner_uid in to_launch:
            try:
                self._start_thread(ws, rid, eid, owner_user_id=owner_uid, _reserved=True)
            except Exception:
                with self._lock:
                    self._job_owners.pop(rid, None)

    def queue_status(self, owner_user_id: str | None = None) -> dict:
        with self._lock:
            self._prune_dead_locked()
            global_active = len(self.jobs)
            global_queued = len(self._pending_queue)
            out = {
                "global_active": global_active,
                "global_queued": global_queued,
                "max_global_concurrent": self.max_global_concurrent,
                "max_per_user_concurrent": self.max_per_user_concurrent,
            }
            if owner_user_id is not None:
                out["user_active"] = sum(1 for v in self._job_owners.values() if v == owner_user_id)
                out["user_queued"] = sum(1 for item in self._pending_queue if item[3] == owner_user_id)
            return out

    def _start_thread(
        self,
        workspace,
        run_id,
        execution_id,
        *,
        owner_user_id: str | None = None,
        _reserved: bool = False,
    ):
        _ensure_writable_workspace(workspace)
        from ..execution.batch import guard_execution
        from ..providers.credentials import active_credential_snapshot, scoped_credentials
        from .beta_auth import current_beta_user_id

        with readonly_connection(Path(workspace) / 'research.db') as conn:
            guard_execution(conn, RuntimeService(conn).get_execution(execution_id))

        effective_owner = owner_user_id if owner_user_id is not None else current_beta_user_id()
        owner_key = effective_owner or "__local__"
        captured_secrets, captured_fallback = active_credential_snapshot()

        with self._lock:
            if self.active(run_id):
                return
            if not _reserved and not self._can_launch_locked(owner_key):
                if not any(item[1] == run_id and item[2] == execution_id for item in self._pending_queue):
                    self._pending_queue.append((Path(workspace), run_id, execution_id, effective_owner))
                return

            def work():
                try:
                    if self.secret_resolver is not None:
                        secrets_map, allow_fb = self.secret_resolver(effective_owner)
                    else:
                        secrets_map, allow_fb = captured_secrets, captured_fallback
                    with scoped_credentials(secrets_map, allow_env_fallback=allow_fb):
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
                finally:
                    with self._lock:
                        self.jobs.pop(run_id, None)
                        self._job_owners.pop(run_id, None)
                    self._drain_queue()

            thread = threading.Thread(target=work, name=f"policy-{run_id}", daemon=True)
            self.jobs[run_id] = thread
            self._job_owners[run_id] = owner_key
            thread.start()

    def start(self, workspace: Path, config: dict, *, idempotency_key: str, owner_user_id: str | None = None):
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
                if owner_user_id is not None:
                    self._start_thread(workspace, run_id, execution["execution_id"], owner_user_id=owner_user_id)
                else:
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
