"""Thin stage adapters to the shared execution authority; no separate ledger."""
from __future__ import annotations

import hashlib
import inspect
import json
import uuid
from pathlib import Path

from ..p1a.db import now


CONTROL_CODES = {"runtime_paused", "runtime_stopped", "runtime_lease_lost", "runtime_waiting",
                 "budget_exceeded", "outcome_unknown", "execution_scope_required", "historical_liability_unknown",
                 "identity_conflict", "settlement_conflict", "response_model_mismatch", "invalid_recovery_policy",
                 "invalid_budget", "invalid_control", "action_budget_conflict", "review_slot_missing",
                 "unsupported_evidence", "idempotency_required", "idempotency_conflict"}
CONTROL_CODES.update({"resource_capacity_wait", "experiment_recovery_required", "model_retry_exhausted", "provider_http_error", "core_review_completion_incomplete"})


def raise_if_control(error):
    from ..execution.service import RuntimeControlError
    code = str(getattr(error, "code", ""))
    if (isinstance(error, RuntimeControlError) or code in CONTROL_CODES or
            code.startswith(("runtime_", "execution_", "operation_", "effect_", "legacy_unknown_", "legacy_operation_",
                             "retry_", "not_sent", "attempt_", "raw_identity_", "budget_"))):
        raise error


def client_configs(**clients):
    result = {}
    for name, client in clients.items():
        profile = getattr(client, "profile", None)
        if profile is not None:
            result[name] = profile.model_dump(mode="json")
    return result


def review_configs(reviewers=None, arbiter=None):
    return [{**reviewer.descriptor(), "profile": client_configs(model=reviewer.client).get("model")}
            for reviewer in [*(reviewers or []), *([arbiter] if arbiter else [])]]


def input_file(path):
    if path is None:
        return None
    path = Path(path).resolve()
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None}


def execution_cli(parser, commands=("run",)):
    """Allow omitted run inputs only when restoring their frozen CLI snapshot."""
    import argparse
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name in commands:
                command = action.choices[name]
                command.add_argument("--execution-id", help="Resume this run with its frozen configuration")
                command.execution_required = [item.dest for item in command._actions
                                              if item.required and item.dest != "workspace"]
                for item in command._actions:
                    if item.dest in command.execution_required:
                        item.required = False
    return parser


def restore_cli(parser, args, argv=None):
    import argparse
    import sys
    from ..domain.contracts import FrameworkError
    from ..execution.service import RuntimeService
    from ..p1a.db import Database
    from .runtime import freeze_runtime_config
    if not hasattr(args, "execution_id"):
        return args
    command = next(action.choices[args.command] for action in parser._actions
                   if isinstance(action, argparse._SubParsersAction))
    supplied = {token.split("=", 1)[0] for token in (sys.argv[1:] if argv is None else argv)
                if token.startswith("--")}
    values = {key: value for key, value in vars(args).items() if key != "execution_id"}
    if args.execution_id:
        db_path = args.workspace / "research.db"
        if not db_path.exists():
            raise FrameworkError("execution_missing", args.execution_id)
        db = Database(db_path)
        try:
            execution = RuntimeService(db.conn).get_execution(args.execution_id)
        finally:
            db.close()
        if execution is None:
            raise FrameworkError("execution_missing", args.execution_id)
        frozen = execution["config"].get("cli_arguments")
        if not frozen or frozen.get("command") != args.command:
            raise FrameworkError("execution_config_conflict", "This execution has no matching frozen CLI inputs")
        for option in command._actions:
            if option.dest == "execution_id" or not supplied.intersection(option.option_strings):
                continue
            requested = freeze_runtime_config({option.dest: values[option.dest]})[option.dest]
            if option.dest == "manifest" and requested is not None:
                requested = json.loads(Path(requested).read_text(encoding="utf-8"))
            if requested != frozen.get(option.dest):
                raise FrameworkError("execution_config_conflict", "Resume cannot change --" + option.dest.replace("_", "-"))
    else:
        for key in command.execution_required:
            if values.get(key) is None:
                raise FrameworkError("input_required", "New execution requires --" + key.replace("_", "-"))
        frozen = freeze_runtime_config(values)
        if frozen.get("manifest"):
            frozen["manifest"] = json.loads(Path(frozen["manifest"]).read_text(encoding="utf-8"))
    for option in command._actions:
        if option.dest in frozen:
            value = frozen[option.dest]
            if option.type is Path and isinstance(value, str):
                value = Path(value)
            setattr(args, option.dest, value)
    args._execution_cli = frozen
    return args


def cli_origin(args, actor, *, include_arguments=False):
    origin = {"source": "cli", "actor": actor, "execution_id": getattr(args, "execution_id", None)}
    if include_arguments:
        origin["cli_arguments"] = getattr(args, "_execution_cli", None)
    return origin


def execute_function(workspace, *, kind, budget_microusd, arguments, run):
    from ..p1a.db import Database
    from .runtime import freeze_runtime_config
    origin = dict(arguments.get("execution_context") or {})
    cli_arguments = origin.pop("cli_arguments", None)
    stable_origin = {key: value for key, value in origin.items() if key != "execution_id"}
    frozen = freeze_runtime_config({**arguments, "execution_context": stable_origin})
    bindings = {key: input_file(frozen[key]) for key in ("row_path", "document") if frozen.get(key)}
    if frozen.get("row_path"):
        from ..bench.case import papers_for_row
        bindings["papers"] = [input_file(spec.path) for spec in papers_for_row(frozen["row_path"])]
    db = Database(Path(workspace) / "research.db")
    db.execution_cli_arguments = cli_arguments
    try:
        return execute_stage(db, kind=kind, budget_microusd=budget_microusd,
            config={**frozen, "input_bindings": bindings},
            source=origin.get("source", "system"), actor=origin.get("actor", kind),
            execution_id=origin.get("execution_id"),
            run=lambda: run({**{key: value for key, value in frozen.items() if key != "runtime_config_schema"},
                             "execution_context": origin}))
    finally:
        db.close()


def execute_stage(db, *, kind, budget_microusd, config, run, source="system", actor=None,
                  execution_id=None, idempotency_key=None, include_execution_id=True):
    from ..execution.context import current_context, execution_scope, job_scope
    from ..execution.service import DEFAULT_RECOVERY, RuntimeService, RuntimeControlError
    from ..execution.store import digest
    owns = current_context(db.conn) is None
    origin = getattr(db, "research_execution_context", {})
    execution_id = execution_id or origin.get("execution_id")
    config = {**config, "entrypoint_kind": kind, "budget_microusd": budget_microusd}
    cli_arguments = getattr(db, "execution_cli_arguments", None)
    if cli_arguments:
        config["cli_arguments"] = cli_arguments
    if owns and execution_id:
        service = RuntimeService(db.conn)
        execution = service.get_execution(execution_id)
        if not execution:
            raise RuntimeControlError("execution_missing", execution_id)
        requested = {**config}
        requested.setdefault("recovery_policy", DEFAULT_RECOVERY)
        if digest(requested) != execution["config_sha256"]:
            raise RuntimeControlError("execution_config_conflict", "Resume must use the original frozen configuration")
        if "resume" in execution["available_actions"]:
            service.control(execution_id, "resume", expected_control_revision=execution["control_revision"],
                            idempotency_key="resume-" + uuid.uuid4().hex,
                            reason="Explicit stage execution continuation")
    try:
        with execution_scope(db, kind=kind, config=config, budget_microusd=budget_microusd,
                             source=source, actor=actor or kind, execution_id=execution_id,
                             idempotency_key=idempotency_key) as execution:
            context = current_context(db.conn)
            if not context.get("parent_job_id") and kind not in {"policy", "flow", "flow_full", "bench_row"}:
                action = start_job(db, kind="entry_" + kind, phase="execution_action", payload=config,
                                   action_budget_microusd=budget_microusd)
                with job_scope(db, action, budget_microusd=budget_microusd):
                    try:
                        result = run()
                    except Exception as error:
                        if getattr(error, "code", None) == "output_contract_blocked":
                            finish_job(db, action, status="blocked", error=error,
                                       result={"diagnostics": getattr(error, "diagnostics", {})})
                        raise
                    finish_job(db, action, result=result)
            else:
                result = run()
            if owns:
                status = result.get("status", "done") if isinstance(result, dict) else "done"
                success = {"done", "evaluated", "admitted", "ingested", "no_uploads", "no_reference",
                           "no_affected_ideas", "p3_done", "completed", "no_trigger"}
                terminal = "completed" if status in success else "waiting"
                if status in {"error", "failed", "dispatch_failed", "audit_failed", "invalid_decision", "decision_failed"}:
                    terminal = "failed"
                RuntimeService(db.conn).finish(execution["execution_id"], status=terminal, result=result)
                if isinstance(result, dict) and include_execution_id:
                    result = {**result, "execution_id": execution["execution_id"]}
            return result
    except Exception as error:
        error.execution_id = execution["execution_id"] if "execution" in locals() else execution_id
        raise


def start_job(db, *, kind, phase, payload, paper_id="execution", action_budget_microusd=None,
              reuse_terminal=False, reuse_isolated=False):
    from ..execution.context import current_context, require_job
    from ..execution.service import RuntimeService, RuntimeControlError
    from ..execution.store import transaction
    context = current_context(db.conn)
    if context is None:
        raise RuntimeControlError("execution_scope_required", "Stage jobs require a current execution")
    service = RuntimeService(db.conn)
    # Claim the stable child identity and its bindings in one short transaction.
    with transaction(db.conn):
        service.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        parent = context.get("parent_job_id") or context["execution_id"]
        statuses = "('running','blocked','waiting','done')" if reuse_terminal else "('running','blocked','waiting')"
        previous = db.fetchone("SELECT job_id,status,result FROM jobs WHERE execution_id=? AND parent_job_id=? AND phase=? "
                               "AND kind=? AND input_sha256=? AND status IN " + statuses + " ORDER BY rowid DESC LIMIT 1",
                               (context["execution_id"], parent, phase, kind, fingerprint))
        if previous:
            require_job(db.conn, previous["job_id"])
            if (reuse_isolated and previous['status'] == 'blocked' and
                    json.loads(previous['result'] or '{}').get('failure', {}).get('protocol') == 'task-failure/v1'):
                return previous['job_id']
            if previous["status"] != "done":
                db.execute("UPDATE jobs SET status='running',finished_at=NULL WHERE job_id=?", (previous["job_id"],))
            return previous["job_id"]
        job_id = "job-" + uuid.uuid4().hex
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (job_id, paper_id, kind, phase, "running", encoded,
                    fingerprint, 1, now(), now()))
        service.bind_job(job_id, context["execution_id"],
                                        parent_job_id=context.get("parent_job_id"),
                                        action_budget_microusd=action_budget_microusd)
        require_job(db.conn, job_id)
        return job_id


def finish_job(db, job_id, *, status="done", result=None, error=None):
    from ..execution.context import require_job
    require_job(db.conn, job_id, publish=True)
    db.execute("UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=?",
               (status, json.dumps(result, ensure_ascii=False, sort_keys=True) if result is not None else None,
                str(error) if error else None, now(), job_id))
    db.conn.commit()


def model_json(client, system, user, *, kind, phase, job_id=None):
    """Standalone planner/judge calls use the same root and real job protocol."""
    db = getattr(client, "db", None)
    if db is None:
        # Deterministic fixture clients carry no paid transport or ledger.
        return client.complete_json(system, user, job_id=job_id or "fixture-" + kind, kind=kind)

    def invoke():
        identity = job_id or start_job(db, kind=kind, phase=phase, payload={"system": system, "user": user})
        from ..execution.context import require_job
        require_job(db.conn, identity)
        try:
            value = client.complete_json(system, user, job_id=identity, kind=kind)
            if job_id is None:
                finish_job(db, identity, result=value)
            return value
        except Exception as error:
            raise_if_control(error)
            if job_id is None:
                finish_job(db, identity, status="blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed",
                           error=error, result={"diagnostics": error.diagnostics} if hasattr(error, "diagnostics") else None)
            raise
    return execute_stage(db, kind=kind, budget_microusd=int(getattr(client, "budget_microusd", 0)),
                         config={"profiles": client_configs(model=client)}, run=invoke,
                         include_execution_id=False)


async def amodel_json(client, system, user, *, kind, phase, job_id=None):
    """Async standalone planner/judge call safe inside an active event loop."""
    async def _call(target_job_id):
        if hasattr(client, "acomplete_json") and "complete_json" not in getattr(client, "__dict__", {}):
            return await client.acomplete_json(system, user, job_id=target_job_id, kind=kind)
        out = client.complete_json(system, user, job_id=target_job_id, kind=kind)
        return await out if inspect.isawaitable(out) else out

    db = getattr(client, "db", None)
    if db is None:
        return await _call(job_id or "fixture-" + kind)

    from ..execution.context import current_context, execution_scope, require_job
    from ..execution.service import RuntimeService

    owns = current_context(db.conn) is None
    if owns:
        config = {"profiles": client_configs(model=client), "entrypoint_kind": kind,
                  "budget_microusd": int(getattr(client, "budget_microusd", 0))}
        with execution_scope(db, kind=kind, config=config, budget_microusd=config["budget_microusd"],
                             source="system", actor=kind) as execution:
            identity = job_id or start_job(db, kind=kind, phase=phase, payload={"system": system, "user": user})
            require_job(db.conn, identity)
            try:
                value = await _call(identity)
                if job_id is None:
                    finish_job(db, identity, result=value)
                RuntimeService(db.conn).finish(execution["execution_id"], status="completed", result=value)
                return value
            except Exception as error:
                raise_if_control(error)
                if job_id is None:
                    finish_job(db, identity, status="blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed",
                               error=error, result={"diagnostics": error.diagnostics} if hasattr(error, "diagnostics") else None)
                raise

    identity = job_id or start_job(db, kind=kind, phase=phase, payload={"system": system, "user": user})
    require_job(db.conn, identity)
    try:
        value = await _call(identity)
        if job_id is None:
            finish_job(db, identity, result=value)
        return value
    except Exception as error:
        raise_if_control(error)
        if job_id is None:
            finish_job(db, identity, status="blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed",
                       error=error, result={"diagnostics": error.diagnostics} if hasattr(error, "diagnostics") else None)
        raise
