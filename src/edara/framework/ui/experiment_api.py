"""R5 HTTP commands over the shared R1/R2 services; read routes never repair state."""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import execution_scope, job_scope
from ..execution.service import RuntimeService, TERMINAL
from ..execution.store import digest, has_table, row
from ..p1a.db import Database
from ..policy.entrypoints import finish_job, raise_if_control, start_job
from ..policy.runtime import freeze_runtime_config
from .research_api import _http_error, read_mandate_32t


Action = Literal["prepare_resources", "implement_experiment", "verify_implementation",
                 "execute_experiment", "analyze_result", "handoff_writing", "authorize_experiments"]
METHODS = {"prepare_resources": "prepare_resources", "implement_experiment": "implement",
           "verify_implementation": "verify_implementation", "execute_experiment": "execute",
           "analyze_result": "analyze", "handoff_writing": "handoff", "authorize_experiments": "authorize"}
PURPOSES = {"implement_experiment": "implementation", "verify_implementation": "implementation_verifier"}
FORBIDDEN = {"job_id", "execution_id", "owner_token", "execution_context", "client", "reference_client",
             "backend", "transport", "config", "resource_grants", "experiment", "actor", "source",
             "mode", "budget_microusd", "execution_profile_version", "idempotency_key", "reason",
             "plan_version_id", "expected_plan_head", "expected_topic_contract_version", "mandate_version",
             "implementation_id", "result_id", "synthesis_version_id", "expected_preview_fingerprint",
             "expected_snapshot_token", "expected_mandate_version", "version_id"}
FORBIDDEN.update({"scope", "expected_proposal_version", "expected_plan_version"})
FORBIDDEN.update({"experiment_node_bindings", "experiment_model_profiles"})


class ExperimentPreview(Contract):
    plan_version_id: str
    expected_plan_head: str
    expected_topic_contract_version: str
    implementation_id: str | None = None
    mandate_version: str | None = None
    execution_profile_version: str | None = None


class PlanAuthorizationPreview(Contract):
    expected_mandate_version: str
    expected_proposal_version: str


class PreparationAuthorizationPreview(Contract):
    expected_mandate_version: str
    expected_plan_version: str


class ExperimentWrite(Contract):
    scope: Literal["plan", "preparation", "execution"] = Field(default="execution", exclude_if=lambda value: value == "execution")
    expected_plan_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    expected_proposal_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    version_id: str | None = None
    plan_version_id: str | None = None
    expected_plan_head: str | None = None
    expected_topic_contract_version: str | None = None
    mandate_version: str | None = None
    expected_mandate_version: str | None = None
    implementation_id: str | None = None
    result_id: str | None = None
    synthesis_version_id: str | None = None
    expected_preview_fingerprint: str | None = None
    expected_snapshot_token: str | None = None
    execution_profile_version: str | None = None
    mode: Literal["fake", "live"]
    budget_microusd: int = Field(default=0, ge=0, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=2000)
    parameters: dict = Field(default_factory=dict)


class ExperimentCommand(ExperimentWrite):
    action: Action


def _public(value):
    """Resource locations are backend facts, not browser filesystem capabilities."""
    if isinstance(value, list):
        return [_public(item) for item in value]
    if isinstance(value, dict):
        result = {key: _public(item) for key, item in value.items() if key != "local_path"}
        if isinstance(result.get("source"), dict):
            result["source"].pop("path", None)
        return result
    return value


@contextmanager
def _service(workspace, *, write=False):
    from ..experiments.service import ExperimentService
    if write:
        from ..storage.readonly import is_readonly_workspace
        checker = getattr(workspace, "is_readonly", None)
        is_ro = (
            checker()
            if callable(checker)
            else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))
        )
        if is_ro:
            raise HTTPException(409, detail="Workspace is read-only")
    db = Database(workspace.db_path) if write else None
    conn = db.conn if db else workspace.connect()
    try:
        if not write:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
        service = ExperimentService(conn)
        if write:
            service.initialize()
        yield service, db
    except FrameworkError as error:
        raise _http_error(error) from error
    finally:
        db.close() if db else conn.close()


def _request(command, job_id):
    values = command.model_dump(mode="json", exclude_none=True) if hasattr(command, "model_dump") else dict(command)
    parameters = values.pop("parameters", {})
    if set(parameters) & FORBIDDEN:
        raise FrameworkError("experiment_parameter_forbidden", "Command parameters cannot grant resources or replace execution identity and bindings")
    values.pop("execution_profile_version", None)
    return {**parameters, **values, "job_id": job_id}


def _clients(app, workspace, db, config):
    factory = app.state.experiment_clients_factory
    if factory is not None:
        return factory(workspace.path, db, config)
    if config.get("mode") != "live":
        return {}
    from ..domain.live import ModelProfile
    from ..p1a.client import LiveModelClient
    return {role: LiveModelClient(db, ModelProfile.model_validate(config[role + "_model_config"]),
                                 budget_microusd=int(config.get("budget_microusd", 0)), phase="experiments")
            for role in ("implementation", "implementation_verifier", "reference_analyst")
            if config.get(role + "_model_config")}


def _perform(app, workspace, db, action, command, job_id, config):
    from ..experiments.service import ExperimentService
    service = ExperimentService(db.conn)
    request = _request(command, job_id)
    if action == "prepare_resources":
        return service.prepare_resources(request, transport=app.state.experiment_transport)
    if action == "implement_experiment":
        clients = _clients(app, workspace, db, config)
        if not clients.get("implementation") or not clients.get("reference_analyst"):
            raise FrameworkError("experiment_clients_required", "Implementation needs explicitly configured author and independent reference analyst")
        return service.implement(request, clients["implementation"], reference_client=clients["reference_analyst"],
            verifier=clients.get("implementation_verifier"), backend=app.state.experiment_backend, transport=app.state.experiment_transport)
    if action == "verify_implementation":
        client = _clients(app, workspace, db, config).get("implementation_verifier")
        if client is None:
            raise FrameworkError("experiment_clients_required", "Implementation verification needs its explicit independent model configuration")
        return service.verify_implementation(request, client, backend=app.state.experiment_backend)
    if action == "execute_experiment":
        return service.execute(request, backend=app.state.experiment_backend)
    if action == "analyze_result":
        return service.analyze(request, backend=app.state.experiment_backend)
    return getattr(service, METHODS[action])(request)


class ExperimentWorkers:
    def __init__(self, app):
        self.app, self.threads, self.lock = app, {}, threading.Lock()

    def start(self, workspace, execution):
        from ..storage.readonly import is_readonly_workspace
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
        key = (str(workspace.db_path), identity)
        with self.lock:
            if key in self.threads and self.threads[key].is_alive():
                return

            def work():
                db = Database(workspace.db_path)
                runtime = RuntimeService(db.conn)
                try:
                    while True:
                        current = runtime.get_execution(identity)
                        if not current or current["status"] in TERMINAL or current["desired_control"] != "run":
                            if current:
                                runtime.acknowledge(identity)
                            return
                        try:
                            with execution_scope(db, kind=current["command"]["kind"], execution_id=identity):
                                body = ExperimentCommand.model_validate(current["command"]["request"])
                                if body.action == "authorize_experiments":
                                    # A local root is already the exact publication job.
                                    job = identity
                                    result = _perform(self.app, workspace, db, body.action, body, job, current["config"])
                                else:
                                    job = start_job(db, kind="experiment_" + body.action, phase="experiments",
                                                    payload={"request": body.model_dump(mode="json"),
                                                             "plan_version_id": body.plan_version_id},
                                                    action_budget_microusd=body.budget_microusd, reuse_terminal=True)
                                    saved = db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (job,))
                                    if saved["status"] == "done" and saved["result"]:
                                        result = json.loads(saved["result"])
                                    else:
                                        with job_scope(db, job):
                                            result = _perform(self.app, workspace, db, body.action, body, job, current["config"])
                                            finish_job(db, job, status="waiting" if result.get("status") in {"needs_resources", "needs_plan_revision"} else "done", result=result)
                                status = (result or {}).get("status") or (result or {}).get("execution_status")
                                runtime.finish(identity, "waiting" if status in {
                                    "pending", "running", "unknown", "outcome_unknown", "needs_resources", "needs_plan_revision", "unavailable", "blocked"}
                                    else "completed", result=result)
                            return
                        except Exception as error:
                            if getattr(error, "code", None) == "runtime_owned":
                                time.sleep(0.1)
                                continue
                            current = runtime.get_execution(identity)
                            if current and current["status"] == "queued":
                                runtime.finish(identity, "failed", error=error)
                            return
                finally:
                    db.close()
                    with self.lock:
                        self.threads.pop(key, None)

            thread = threading.Thread(target=work, name="experiment-" + identity, daemon=True)
            self.threads[key] = thread
            thread.start()


def _resolve_mandate_for_preview(conn, expected_mandate_version: str) -> dict:
    current = read_mandate_32t(conn)
    if not current or current.get("mandate_version") != expected_mandate_version:
        raise FrameworkError("stale_snapshot", "The research mandate changed")
    return current


def _mandate_policy_subset(current: dict) -> dict:
    fields = (
        "active",
        "target_stage",
        "allowed_actions",
        "allowed_artifact_kinds",
        "plan_proposal_version_id",
        "preparation_plan_version_id",
        "require_supplementary_search",
        "evidence_search_policy",
        "idea_portfolio",
    )
    return {k: current[k] for k in fields if k in current}


def _plan_authorization_preview_32t(service, *, expected_mandate_version: str, expected_proposal_version: str) -> dict:
    from ..research.policy import PLAN_POLICY

    conn = service.conn
    current = _resolve_mandate_for_preview(conn, expected_mandate_version)
    proposal = service.research.get_version(expected_proposal_version)
    if (
        not proposal
        or proposal["kind"] != "proposal"
        or service.research._version_issues(proposal)
        or service.research.eligibility(expected_proposal_version)["qualification"] != "eligible"
    ):
        raise FrameworkError("proposal_not_ready", "Plan-only authorization requires the exact current eligible Proposal")
    if "execute_experiment" in (current.get("allowed_actions") or []):
        raise FrameworkError("plan_scope_conflict", "Existing execution authority requires explicit scope revision, not implicit narrowing")
    req_search = bool(current.get("require_supplementary_search"))
    search_done = (not req_search) or bool(
        has_table(conn, "jobs") and row(conn, "SELECT 1 FROM jobs WHERE kind='scout_query' AND status='done' LIMIT 1")
    )
    prior_requirement = {
        "required": req_search,
        "completed": search_done,
        "search_completed": search_done,
        "status": "completed" if search_done else "incomplete",
        "blocking_reasons": [] if search_done else ["supplementary_search_required"],
        "disposition_coverage": {},
    }
    transition = service.research.review_policy_preview(PLAN_POLICY, author_review_routing="author-review/v1")
    blockers = list(transition["blocking_reasons"])
    if current.get("plan_proposal_version_id"):
        blockers.append("plan_scope_already_authorized")
    if not prior_requirement["completed"]:
        blockers.append("prior_search_requirement_incomplete")
    policy = _mandate_policy_subset(current)
    policy.update(
        target_stage="experiment_plan",
        active=True,
        allowed_actions=["inspect", "author_artifact", "review_version", "conclude", "request_user_input"],
        allowed_artifact_kinds=["experiment_plan"],
        plan_proposal_version_id=expected_proposal_version,
    )
    policy.pop("idea_portfolio", None)
    body = {
        "schema_version": "plan-only-authorization/v1",
        "scope": "plan",
        "expected_mandate_version": expected_mandate_version,
        "expected_proposal_version": expected_proposal_version,
        "topic_contract_version": current["topic_contract_version"],
        "proposal_content_hash": proposal["content_hash"],
        "proposed_policy": policy,
        "review_transition": transition,
        "search_requirement_reuse": {
            "mandate_version": expected_mandate_version,
            "topic_contract_version": current["topic_contract_version"],
            "proposal_version_id": expected_proposal_version,
        },
        "prior_run_requirements": prior_requirement,
        "budget": RuntimeService(conn).budget(),
        "budget_granted": False,
        "model_calls_required_for_authorization": 0,
        "execution_authorized": False,
        "new_execution_required": True,
        "blocking_reasons": blockers,
        "applicable": not blockers,
    }
    if current.get("idea_portfolio"):
        body["idea_portfolio"] = current["idea_portfolio"]
    return {**body, "preview_id": digest(body)}


def _preparation_authorization_preview_32t(service, *, expected_mandate_version: str, expected_plan_version: str) -> dict:
    conn = service.conn
    current = _resolve_mandate_for_preview(conn, expected_mandate_version)
    plan = service.research.get_version(expected_plan_version)
    if (
        not plan
        or plan["kind"] != "experiment_plan"
        or service.research._version_issues(plan)
        or service.research.eligibility(expected_plan_version)["qualification"] != "eligible"
    ):
        raise FrameworkError("plan_ineligible", "Preparation requires the exact current reviewed Plan")
    if "execute_experiment" in (current.get("allowed_actions") or []):
        raise FrameworkError("preparation_scope_conflict", "Narrow existing execution authority explicitly")
    blockers = []
    try:
        RuntimeService(conn).assert_quiescent([expected_plan_version])
    except FrameworkError as error:
        blockers.append(error.code)
    policy = _mandate_policy_subset(current)
    policy.update(
        active=True,
        target_stage="experiment_plan",
        preparation_plan_version_id=expected_plan_version,
        plan_proposal_version_id=plan["payload"]["proposal_version_id"],
        allowed_actions=[
            "inspect", "author_artifact", "review_version",
            "prepare_resources", "implement_experiment", "verify_implementation",
            "conclude", "request_user_input",
        ],
        allowed_artifact_kinds=["experiment_plan"],
    )
    policy.pop("idea_portfolio", None)
    body = {
        "scope": "preparation",
        "expected_plan_version": expected_plan_version,
        "expected_mandate_version": expected_mandate_version,
        "proposed_policy": policy,
        "plan_content_hash": plan["content_hash"],
        "budget": RuntimeService(conn).budget(),
        "budget_granted": False,
        "execution_authorized": False,
        "new_execution_required": True,
        "blocking_reasons": blockers,
        "applicable": not blockers,
    }
    return {**body, "preview_id": digest(body)}


def register_experiment_routes(app, get_workspace):
    app.state.experiment_workers = ExperimentWorkers(app)

    @app.post("/api/runs/{run_id}/experiment-authorizations/preview")
    def authorization_preview(run_id: str, request: PlanAuthorizationPreview):
        with _service(get_workspace(run_id)) as (service, _):
            return _public(_plan_authorization_preview_32t(service, **request.model_dump()))

    @app.post("/api/runs/{run_id}/preparation-authorizations/preview")
    def preparation_authorization_preview(run_id: str, request: PreparationAuthorizationPreview):
        with _service(get_workspace(run_id)) as (service, _):
            return _public(_preparation_authorization_preview_32t(service, **request.model_dump()))

    @app.get("/api/runs/{run_id}/experiment-state")
    def state(run_id: str):
        with _service(get_workspace(run_id)) as (service, _):
            return _public(service.snapshot())

    @app.get("/api/runs/{run_id}/experiments/{experiment_id}")
    def experiment(run_id: str, experiment_id: str):
        with _service(get_workspace(run_id)) as (service, _):
            try:
                value = service.get_experiment(experiment_id)
            except FrameworkError as error:
                if error.code != "experiment_fact_missing":
                    raise
                value = None
            if value is None:
                raise HTTPException(404, {"code": "experiment_missing", "message": "No exact experiment matches this identity"})
            return _public(value)

    @app.get("/api/runs/{run_id}/experiment-results/{result_id}")
    def result(run_id: str, result_id: str):
        with _service(get_workspace(run_id)) as (service, _):
            try:
                value = service.get_result(result_id)
            except FrameworkError as error:
                if error.code != "experiment_fact_missing":
                    raise
                value = None
            if value is None:
                raise HTTPException(404, {"code": "result_missing", "message": "No exact experimental result matches this identity"})
            return _public(value)

    @app.post("/api/runs/{run_id}/experiment-previews")
    @app.post("/api/runs/{run_id}/experiments/preview")
    def preview(run_id: str, request: ExperimentPreview):
        with _service(get_workspace(run_id)) as (service, _):
            config = (app.state.profile_store.resolve_execution(request.execution_profile_version, "experiment")
                      if request.execution_profile_version else freeze_runtime_config(dict(app.state.policy_defaults)))
            return _public(service.preview(request.model_dump(mode="json", exclude_none=True), execution_config=config))

    def submit(run_id, request):
        workspace = get_workspace(run_id)
        with _service(workspace, write=True) as (service, db):
            _request(request, "validation-only")
            from ..research.service import ResearchService
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            command = {"kind": "experiment_authorize" if request.action == "authorize_experiments" else "experiment",
                       "request": request.model_dump(mode="json")}
            key = "http-experiment:" + request.idempotency_key
            old = db.fetchone("SELECT job_id FROM jobs WHERE command_id=? AND kind='execution_root'", (key,))
            if old:
                execution = runtime.get_execution(old["job_id"])
                if execution["command"] != command:
                    raise FrameworkError("idempotency_conflict", "The command key belongs to different experiment inputs")
                if execution["status"] == "queued":
                    app.state.experiment_workers.start(workspace, execution)
                return {"execution_id": execution["execution_id"], "job_id": execution["job_id"],
                        "status": execution["status"], "result": _public(execution.get("result"))}
            if request.mode == "fake" and ResearchService(db.conn)._workspace_live():
                raise FrameworkError("mode_mismatch", "A live research workspace cannot execute fixture experiment commands")
            if request.action == "authorize_experiments":
                if request.budget_microusd:
                    raise FrameworkError("invalid_budget", "Research authorization does not grant or spend funds")
                config = {"mode": "local"}
            else:
                purpose = PURPOSES.get(request.action, "experiment")
                config = (app.state.profile_store.resolve_execution(request.execution_profile_version, purpose)
                          if request.execution_profile_version else freeze_runtime_config(dict(app.state.policy_defaults)))
                if config.get("mode") and config["mode"] != request.mode:
                    raise FrameworkError("mode_mismatch", "Command mode must match its explicitly selected execution configuration")
                config = {**config, "mode": request.mode, "budget_microusd": request.budget_microusd}
                mandate = read_mandate_32t(service.research.conn)
                if mandate and mandate.get("preparation_plan_version_id") and request.action in {"prepare_resources", "implement_experiment", "verify_implementation"}:
                    if config.get("preparation", {}).get("schema_version") != "experiment-preparation/v1":
                        raise FrameworkError("preparation_policy_missing", "Choose a bounded preparation execution profile")
                    config["authorization_scope"] = "preparation"
            execution = runtime.submit(command, idempotency_key=key, source="human", actor="user",
                                       budget_microusd=request.budget_microusd, config=config)
        app.state.experiment_workers.start(workspace, execution)
        return {"execution_id": execution["execution_id"], "job_id": execution["job_id"], "status": execution["status"]}

    @app.post("/api/runs/{run_id}/experiment-commands", status_code=202)
    def command(run_id: str, request: ExperimentCommand):
        return submit(run_id, request)

    @app.post("/api/runs/{run_id}/experiments", status_code=202)
    def execute(run_id: str, request: ExperimentWrite):
        return submit(run_id, ExperimentCommand(**request.model_dump(), action="execute_experiment"))

    @app.post("/api/runs/{run_id}/resource-preparations", status_code=202)
    def resources(run_id: str, request: ExperimentWrite):
        return submit(run_id, ExperimentCommand(**request.model_dump(), action="prepare_resources"))

    @app.post("/api/runs/{run_id}/writing-handoffs", status_code=202)
    def handoff(run_id: str, request: ExperimentWrite):
        return submit(run_id, ExperimentCommand(**request.model_dump(), action="handoff_writing"))

    @app.post("/api/runs/{run_id}/experiment-authorizations", status_code=202)
    def authorize(run_id: str, request: ExperimentWrite):
        return submit(run_id, ExperimentCommand(**request.model_dump(), action="authorize_experiments"))
