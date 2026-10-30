"""One local coordinator with per-execution authority carried across adapters."""
from __future__ import annotations

import contextvars
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid
from contextlib import contextmanager

from .service import DEFAULT_RECOVERY, RuntimeControlError, RuntimeService, TERMINAL
from .store import digest, has_table, row, rows, transaction

_current = contextvars.ContextVar("edara_execution", default=None)
_locks = {}
_locks_guard = threading.Lock()


def database_path(conn):
    value = conn.execute("PRAGMA database_list").fetchone()[2]
    return str(Path(value).resolve()) if value else ":memory:" + str(id(conn))


def current_context(conn):
    context = _current.get()
    return context if context and context["database"] == database_path(conn) else None


def execution_snapshot(conn):
    """Capture the immutable authority fields copied into a bounded worker."""
    context = current_context(conn)
    return dict(context) if context is not None else None


@contextmanager
def inherited_execution_context(snapshot):
    """Install one execution snapshot in a fresh worker thread/connection."""
    if not snapshot:
        raise RuntimeControlError("execution_context_missing", "A worker requires the current execution context")
    token = _current.set(dict(snapshot))
    try:
        yield current_context_token()
    finally:
        _current.reset(token)


def current_context_token():
    return _current.get()


@contextmanager
def effect_precondition(conn, check):
    """Internal read-only scientific check, re-evaluated inside each R2 claim.

    The callback is not a serialized credential and cannot establish execution
    authority. Existing owner, control, dependencies and money checks still run.
    """
    context = current_context(conn)
    if context is None or not callable(check):
        raise RuntimeControlError("execution_context_missing", "A precondition needs an existing execution scope")
    token = _current.set({**context, "effect_preconditions": (*context.get("effect_preconditions", ()), check)})
    try:
        yield
    finally:
        _current.reset(token)


def require_job(conn, job_id, publish=False):
    context = current_context(conn)
    if context and context.get("selection_maintenance"):
        if not publish or job_id != context["selection_maintenance"]["job_id"]:
            raise RuntimeControlError("runtime_maintenance_only", "Selection maintenance only authorizes its exact publication job, never sends")
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    if not job:
        raise RuntimeControlError("execution_job_missing", "Calls require a persisted job: " + str(job_id))
    if not context:
        raise RuntimeControlError("execution_context_missing", "A current execution scope is required")
    service = RuntimeService(conn)
    if not job.get("execution_id"):
        parent = context.get("parent_job_id")
        if not parent:
            try:
                parent = json.loads(job["payload"]).get("parent_job_id")
            except (ValueError, TypeError, AttributeError):
                pass
        if parent:
            parent_row = row(conn, "SELECT * FROM jobs WHERE job_id=?", (parent,))
            if parent_row and not parent_row.get("execution_id"):
                service.bind_job(parent, context["execution_id"])
        job = service.bind_job(job_id, context["execution_id"], parent_job_id=parent)
    if job["execution_id"] != context["execution_id"]:
        raise RuntimeControlError("execution_job_conflict", "Use an explicit continuation for another execution's operation")
    if context.get("selection_maintenance"):
        service.assert_publish(job_id)
    elif context.get("local"):
        if not publish:
            raise RuntimeControlError("runtime_local_only", "Local commands cannot dispatch paid work")
        service.assert_local_publish(context["execution_id"], context["control_revision"])
    else:
        service.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
    return {**context, "job_id": job_id, "action_scope_id": job["action_scope_id"]}


@contextmanager
def job_scope(db, job_id, *, budget_microusd=None, reference_existing=False):
    conn = getattr(db, "conn", db)
    context = current_context(conn)
    if context is None:
        raise RuntimeControlError("execution_context_missing", "Action scopes require an execution")
    parent_id=context.get('parent_job_id')
    if reference_existing:
        existing=row(conn,'SELECT execution_id,parent_job_id FROM jobs WHERE job_id=?',(job_id,))
        if not existing or existing['execution_id'] != context['execution_id'] or budget_microusd is not None:
            raise RuntimeControlError('execution_job_conflict','Only an existing same-execution job can be referenced without changing its scope')
        parent_id=existing['parent_job_id']
    RuntimeService(conn).bind_job(job_id, context["execution_id"],
                                 parent_job_id=parent_id,
                                 action_budget_microusd=budget_microusd)
    require_job(conn, job_id)
    token = _current.set({**context, "parent_job_id": job_id})
    try:
        yield current_context(conn)
    finally:
        _current.reset(token)


action_scope = job_scope


def validate_selection_maintenance(conn, job_id):
    """Read-only proof of one authorized, quiescent Policy withdrawal boundary.

The job kind alone grants nothing: the current action, immutable decision,
saved decision, applicable audit policy and execution ancestry describe the same work.
This is rechecked inside R1's atomic publication, not just on scope entry.
"""
    context = current_context(conn)
    if not context or context.get("local") or not has_table(conn, "policy_steps") or not has_table(conn, "policy_runs"):
        raise RuntimeControlError("selection_maintenance_unbound", "Selection maintenance requires an executing Policy step")
    service = RuntimeService(conn)
    execution = service._assert_execution_authority(context["execution_id"], context["owner_token"], context["control_revision"])
    if (execution["command"].get("kind") != "policy" or execution["source"] not in {"system", "human", "cli"}
            or execution["status"] != "running"):
        raise RuntimeControlError("selection_maintenance_unbound", "Only the actual Policy execution can maintain its selection")
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    if (not job or job["kind"] != "policy_selection_maintenance" or job["phase"] != "research" or job["status"] != "running"
            or job["execution_id"] != context["execution_id"] or job["origin"] != execution["source"]):
        raise RuntimeControlError("selection_maintenance_unbound", "The maintenance job has no matching execution provenance")
    try:
        payload = json.loads(job["payload"])
        step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (payload["step_id"],))
        decision = payload["decision"]
        run = row(conn, "SELECT * FROM policy_runs WHERE policy_run_id=?", (step["policy_run_id"],)) if step else None
        parent = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["action_job_id"],)) if step else None
        audit = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["audit_job_id"],)) if step and step["audit_job_id"] else None
        from ..research.policy import active_policy, is_light
        light = is_light(decision.get("review_policy_version"))
        if light:
            planner = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)) if step else None
            authorized = (decision["review_policy_version"] == active_policy(conn)
                          and planner and planner["phase"] == "policy" and planner["status"] == "done"
                          and planner["execution_id"] == context["execution_id"]
                          and json.loads(planner["payload"]).get("step_id") == step["step_id"]
                          and json.loads(planner["payload"]).get("policy_run_id") == step["policy_run_id"]
                          and json.loads(planner["result"]) == decision)
        else:
            authorized = (audit and audit["kind"] == "policy_audit" and audit["phase"] == "policy_audit" and audit["status"] == "done"
                          and audit["execution_id"] == context["execution_id"]
                          and json.loads(audit["payload"]).get("step_id") == step["step_id"]
                          and json.loads(audit["payload"]).get("decision") == decision
                          and json.loads(audit["result"]).get("verdict") == "approve"
                          and json.loads(step["audit_json"]) == json.loads(audit["result"]))
        valid = (step and step["action"] == "select_candidate" and step["status"] in {"audited", "running"}
                 and json.loads(step["decision_json"]) == decision
                 and decision.get("action") == "select_candidate" and decision.get("parameters", {}).get("operation") == "withdraw"
                 and type(decision.get("budget_microusd")) is int and decision["budget_microusd"] == 0
                 and run and run["execution_id"] == context["execution_id"]
                 and parent and parent["kind"] in {"policy_dispatch", "policy_select_candidate"} and parent["phase"] == "policy_dispatch"
                 and parent["status"] == "running" and parent["execution_id"] == context["execution_id"]
                 and parent["parent_job_id"] == context["execution_id"] and job["parent_job_id"] == parent["job_id"]
                 and context.get("parent_job_id") in {parent["job_id"], job_id}
                 and json.loads(parent["payload"]).get("step_id") == step["step_id"]
                 and json.loads(parent["payload"]).get("decision") == decision and authorized)
    except (KeyError, TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise RuntimeControlError("selection_maintenance_unbound", "Withdrawal lacks its exact Policy decision, parent or required audit")
    if service.inflight(context["execution_id"]):
        raise RuntimeControlError("runtime_not_quiescent", "The Policy still has an in-flight operation")
    chain = {context["execution_id"], parent["job_id"], job_id}
    publishers = rows(conn, "SELECT job_id FROM jobs WHERE execution_id=? AND status IN ('running','reserved')",
                      (context["execution_id"],))
    if any(item["job_id"] not in chain for item in publishers):
        raise RuntimeControlError("runtime_not_quiescent", "Another running Policy job can still publish")
    return {"execution_id": context["execution_id"], "job_id": job_id, "action_job_id": parent["job_id"],
            "step_id": step["step_id"], "audit_job_id": audit["job_id"] if audit else None, "decision_sha256": digest(decision),
            "authorization": "policy_decision" if light else "independent_audit",
            "owner_epoch": context["owner_token"]["epoch"], "control_revision": context["control_revision"]}


@contextmanager
def selection_maintenance_scope(db, job_id):
    """A zero-send boundary for a withdrawal under its frozen action policy."""
    conn = getattr(db, "conn", db)
    context = current_context(conn)
    if context and context.get("selection_maintenance"):
        raise RuntimeControlError("selection_maintenance_nested", "A maintenance boundary cannot be nested")
    with transaction(conn):
        binding = validate_selection_maintenance(conn, job_id)
    token = _current.set({**context, "selection_maintenance": binding})
    try:
        yield binding
    finally:
        _current.reset(token)


@contextmanager
def _owner_lock(path):
    with _locks_guard:
        lock = _locks.setdefault(path, threading.Lock())
    if not lock.acquire(blocking=False):
        raise RuntimeControlError("runtime_owned", "A coordinator is already active in this topic")
    handle = None
    locked = False
    try:
        if not path.startswith(":memory:"):
            file = Path(path).parent / ".execution-owner.lock"
            handle = file.open("a+b")
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as error:
                raise RuntimeControlError("runtime_owned", "Another process owns this topic") from error
        yield
    finally:
        if handle:
            if locked:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
        lock.release()


@contextmanager
def execution_scope(db, *, kind, config=None, budget_microusd=0, source="system", actor="framework",
                    idempotency_key=None, execution_id=None, heartbeat_seconds=30, lease_seconds=120):
    conn = getattr(db, "conn", db)
    active = current_context(conn)
    service = RuntimeService(conn)
    if active:
        if execution_id and execution_id != active["execution_id"]:
            raise RuntimeControlError("execution_context_conflict", "A nested entrypoint cannot replace its execution")
        service.assert_dispatch(active["execution_id"], active["owner_token"], active["control_revision"])
        yield service.get_execution(active["execution_id"])
        return
    service.initialize()
    if execution_id:
        execution = service.get_execution(execution_id)
        if not execution:
            raise RuntimeControlError("execution_missing", execution_id)
        if config is not None:
            requested = dict(config)
            requested.setdefault("recovery_policy", DEFAULT_RECOVERY)
            if digest(requested) != execution["config_sha256"]:
                raise RuntimeControlError("execution_config_conflict", "Resume must use the original frozen configuration")
    else:
        execution = service.submit({"kind": kind}, idempotency_key=idempotency_key or "execute-" + uuid.uuid4().hex,
                                   source=source, actor=actor, budget_microusd=budget_microusd, config=config)
        execution_id = execution["execution_id"]
    if execution["status"] in TERMINAL:
        raise RuntimeControlError("execution_terminal", "A terminal run must not be restarted")
    path = database_path(conn)
    if execution["config"].get("mode") == "local":
        execution = service.start_local(execution_id)
        token = _current.set({"database": path, "execution_id": execution_id, "owner_token": None,
                              "control_revision": execution["control_revision"], "local": True})
        try:
            yield execution
            service.finish(execution_id)
        except BaseException as error:
            blocked = getattr(error, "code", None) == "output_contract_blocked"
            service.finish(execution_id, "waiting" if blocked else "failed", error=error,
                           result={"diagnostics": error.diagnostics} if blocked and hasattr(error, "diagnostics") else None)
            raise
        finally:
            _current.reset(token)
        return
    with _owner_lock(path):
        owner = service.claim_owner("worker-" + uuid.uuid4().hex, ttl_seconds=lease_seconds)
        stop = threading.Event()
        heartbeat_diagnostics = {"busy_retries": 0}

        def heartbeat():
            if path.startswith(":memory:"):
                return
            heartbeat_conn = sqlite3.connect(path, timeout=5)
            try:
                heartbeat_service = RuntimeService(heartbeat_conn)
                delay = heartbeat_seconds
                while not stop.wait(delay):
                    try:
                        heartbeat_service.heartbeat(owner, ttl_seconds=lease_seconds)
                        delay = heartbeat_seconds
                    except sqlite3.OperationalError as error:
                        if getattr(error, "sqlite_errorcode", None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                            # A short write transaction is not loss of ownership.
                            # The original epoch and expiry CAS still apply; an
                            # expired owner cannot be revived by this retry.
                            heartbeat_diagnostics["busy_retries"] += 1
                            delay = min(1, heartbeat_seconds)
                            continue
                        heartbeat_diagnostics["failure"] = str(error)
                        break
                    except Exception as error:
                        # Dispatch/publish subsequently fails its durable lease check.
                        heartbeat_diagnostics["failure"] = str(error)
                        break
            finally:
                heartbeat_conn.close()

        thread = threading.Thread(target=heartbeat, name="execution-heartbeat", daemon=True)
        token = None
        try:
            execution = service.start(execution_id, owner)
            token = _current.set({"database": path, "execution_id": execution_id, "owner_token": owner,
                                  "control_revision": execution["control_revision"]})
            thread.start()
            service.reconcile(execution_id)
            yield execution
            final = service.get_execution(execution_id)
            if final["status"] == "running":
                service.finish(execution_id)
            else:
                service.acknowledge(execution_id)
        except BaseException as error:
            code = getattr(error, "code", "execution_failed")
            if not (code == "runtime_owned" and token is None):
                state = "waiting" if code in {"budget_exceeded", "outcome_unknown", "retry_waiting", "runtime_owned",
                                              "output_contract_blocked"} else "paused"
                service.finish(execution_id, state, error=error,
                               result={"diagnostics": error.diagnostics} if hasattr(error, "diagnostics") else None)
            raise
        finally:
            stop.set()
            if thread.ident is not None:
                thread.join(timeout=6)
            if token is not None:
                _current.reset(token)
            if heartbeat_diagnostics != {"busy_retries": 0}:
                with transaction(conn):
                    service._event("heartbeat_diagnostics", execution_id, heartbeat_diagnostics)
            service.release(owner)
