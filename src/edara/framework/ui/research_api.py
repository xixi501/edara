"""HTTP adapters for the authoritative research service.

Read routes open SQLite in read-only mode and never initialize schemas.
Scientific eligibility and writes belong to ResearchService.
"""
from __future__ import annotations

import copy
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException

from ..domain.contracts import FrameworkError
from ..research.models import (PromotionRequest, ReviewRequest, VersionRequest,
                               RollbackPreviewRequest, RollbackRequest, RestoreVersionRequest,
                               RestoreVersionPreviewRequest, ReviewRecoveryRequest)


def _http_error(error: FrameworkError) -> HTTPException:
    status = 409 if error.code in {"conflict", "stale_snapshot", "idempotency_conflict", "runtime_owned",
                                  "execution_terminal", "runtime_control_changed", "recovery_preview_conflict",
                                  "readonly_workspace"} else 422
    return HTTPException(status, {"code": error.code, "message": str(error)})


def _require_human_command(request):
    context = request.execution_context
    if context.source != "human" or any((context.job_id, context.decision_id,
                                         context.policy_run_id, context.policy_step_id, context.execution_id)):
        raise HTTPException(422, {"code": "execution_context_invalid",
                                 "message": "HTTP commands create their own human-origin jobs; Policy/worker origins are internal."})


read_round_selector = ContextVar("ui_read_round_selector", default=None)


@contextmanager
def read_round_scope(conn):
    from ..policy import research_rounds
    selected = read_round_selector.get()
    if selected is None:
        yield
        return
    identity = None if selected == "legacy" else selected
    if identity is not None and research_rounds.get(conn, identity) is None:
        raise FrameworkError("research_round_missing", "The selected historical round does not exist")
    with research_rounds.historical_scope(conn, identity):
        yield


def historical_read(conn):
    from ..policy import research_rounds
    return read_round_selector.get() == "legacy" or research_rounds.scope_id(conn) != research_rounds.active_id(conn)


@contextmanager
def _read_service(workspace):
    from ..research.service import ResearchService
    from ..execution.read_scope import read_scope

    conn = workspace.connect()
    try:
        conn.execute("PRAGMA query_only=ON")
        with read_scope(conn), read_round_scope(conn):
            yield ResearchService(conn)
    except FrameworkError as error:
        raise _http_error(error) from error
    finally:
        conn.close()


@contextmanager
def _write_service(workspace):
    from ..p1a.db import Database
    from ..research.service import ResearchService
    from ..storage.readonly import is_readonly_workspace

    checker = getattr(workspace, "is_readonly", None)
    is_ro = (
        checker()
        if callable(checker)
        else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))
    )
    if is_ro:
        raise HTTPException(409, detail="Workspace is read-only")
    if not workspace.db_path.exists():
        raise HTTPException(404, "workspace research.db missing")
    db = Database(workspace.db_path)
    try:
        service = ResearchService(db.conn)
        service.initialize()
        yield service, db
    except FrameworkError as error:
        raise _http_error(error) from error
    finally:
        db.close()


def _reviewers(factory, config, workspace, db, request, *, policy_version=None):
    from ..research.service import ResearchService
    service = ResearchService(db.conn)
    target = service.get_version(request.version_id)
    if target is None:
        raise FrameworkError("version_missing", "Review requires an existing artifact version")
    from ..research.policy import active_policy, is_light, reviewer_count, select_reviewers
    from ..policy.runtime import build_reviewers, stage_author_family
    version = policy_version or active_policy(db.conn)
    if factory is not None:
        reviewers, arbiter = factory(workspace.path, db, mode=request.mode,
                                    budget_microusd=request.budget_microusd)
        author_family = stage_author_family(config, target["kind"])
        return (select_reviewers(reviewers, reviewer_count(target["kind"], version), author_family=author_family),
                None if is_light(version) and target["kind"] in {"idea", "method", "proposal"} else arbiter)

    return build_reviewers(db, config, mode=request.mode, budget_microusd=request.budget_microusd,
                           stage=target["kind"], policy_version=version)


def _local_command(service, db, request, kind, perform):
    from ..execution.service import RuntimeService
    from ..execution.context import execution_scope
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit({"kind": kind, "request": request.model_dump(mode="json")},
                               idempotency_key="http:" + request.idempotency_key, source="human",
                               actor=request.execution_context.actor, budget_microusd=0,
                               config={"mode": "local", **({"round_id": request.execution_context.round_id}
                                       if request.execution_context.round_id is not None else {})})
    if execution["status"] == "completed":
        return perform()
    with execution_scope(db, kind=kind, execution_id=execution["execution_id"]):
        return perform()


class ReviewWorkers:
    """Dispatch persisted jobs with fresh per-thread database/client instances."""

    def __init__(self):
        self._threads = {}
        self._lock = threading.Lock()

    def resume_execution(self, workspace, execution, *, factory):
        command = execution["command"]
        self.start(workspace, command["bundle_id"], ReviewRequest.model_validate(command["request"]),
                   factory=factory, config=execution["config"], execution_id=execution["execution_id"],
                   recover=command["kind"] == "research_review_recovery")

    def start(self, workspace, bundle_id: str, request: ReviewRequest, *, factory, config,
              execution_id: str, recover: bool = False):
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
        key = (str(workspace.db_path), execution_id)
        with self._lock:
            current = self._threads.get(key)
            if current is not None and current.is_alive():
                return

            def work():
                from ..p1a.db import Database
                from ..research.reviews import fail_bundle, run_bundle, recover_bundle, get_bundle
                from ..execution.service import RuntimeService, TERMINAL
                from ..execution.context import execution_scope

                db = Database(workspace.db_path)
                try:
                    runtime = RuntimeService(db.conn)
                    while True:
                        state = runtime.get_execution(execution_id)
                        if state is None or state["status"] in TERMINAL or state["desired_control"] != "run":
                            if state:
                                runtime.acknowledge(execution_id)
                            return
                        try:
                            with execution_scope(db, kind=state["command"]["kind"], execution_id=execution_id):
                                if recover:
                                    result = recover_bundle(db, bundle_id)
                                else:
                                    frozen = get_bundle(db.conn, bundle_id)
                                    reviewers, arbiter = _reviewers(factory, state["config"], workspace, db, request,
                                        policy_version=frozen["policy"]["policy_version"])
                                    result = run_bundle(db, bundle_id, reviewers, arbiter)
                                if result["status"] in {"pending", "unavailable"}:
                                    runtime.finish(execution_id, "waiting", result=result)
                                else:
                                    runtime.finish(execution_id, result=result)
                            return
                        except Exception as error:
                            code = getattr(error, "code", "review_worker_failed")
                            if code == "runtime_owned":
                                time.sleep(0.1)
                                continue
                            if code not in {"runtime_paused", "runtime_stopped", "runtime_control_changed",
                                            "budget_exceeded", "outcome_unknown", "retry_waiting"}:
                                fail_bundle(db, bundle_id, error)
                                state = runtime.get_execution(execution_id)
                                if state and state["status"] == "queued":
                                    runtime.finish(execution_id, "failed", error=error)
                            return
                finally:
                    db.close()
                    with self._lock:
                        self._threads.pop(key, None)

            thread = threading.Thread(target=work, name=f"research-{bundle_id}", daemon=True)
            self._threads[key] = thread
            thread.start()


def register_research_routes(app, get_workspace):
    app.state.research_review_workers = ReviewWorkers()

    @app.get("/api/runs/{run_id}/research-state")
    def research_state(run_id: str):
        with _read_service(get_workspace(run_id)) as service:
            from .workbench_api import full_workbench_snapshot, _review_configured
            value = full_workbench_snapshot(service.conn, review_configured=_review_configured(app))
            return {**value["research"], "policy": value["policy"], "runtime": value["runtime"],
                    "budget": value["budget"], "ui_actions": value["ui_actions"],
                    "workbench_snapshot_token": value["snapshot_token"],
                    "requires_live_mode": value["requires_live_mode"]}

    @app.get("/api/runs/{run_id}/research-delivery")
    def research_delivery(run_id: str, format: str = 'json'):
        from ..policy.delivery import snapshot, render_html
        from fastapi.responses import HTMLResponse
        if format not in {'json', 'html'}:
            raise HTTPException(422, 'format must be json or html')
        with _read_service(get_workspace(run_id)) as service:
            value = snapshot(service.conn)
        return HTMLResponse(render_html(value)) if format == 'html' else value

    @app.get("/api/runs/{run_id}/artifacts/{artifact_id}/versions")
    def artifact_versions(run_id: str, artifact_id: str):
        with _read_service(get_workspace(run_id)) as service:
            return {"versions": service.versions(artifact_id)}

    @app.post("/api/runs/{run_id}/artifacts/{artifact_id}/versions")
    def create_artifact_version(run_id: str, artifact_id: str, request: VersionRequest):
        _require_human_command(request)
        if request.artifact_id != artifact_id:
            raise HTTPException(409, {"code": "conflict", "message": "artifact path and command differ"})
        with _write_service(get_workspace(run_id)) as (service, db):
            return _local_command(service, db, request, "research_version", lambda: service.create_version(request))

    @app.post("/api/runs/{run_id}/promotions")
    def promote(run_id: str, request: PromotionRequest):
        _require_human_command(request)
        with _write_service(get_workspace(run_id)) as (service, db):
            return _local_command(service, db, request, "research_promotion", lambda: service.promote(request))

    @app.post("/api/runs/{run_id}/reviews", status_code=202)
    def start_review(run_id: str, request: ReviewRequest, execution_profile_version: str | None = None):
        _require_human_command(request)
        workspace = get_workspace(run_id)
        factory = app.state.research_review_factory
        from ..policy.runtime import freeze_runtime_config
        from ..execution.service import RuntimeService, TERMINAL
        try:
            if execution_profile_version:
                store = getattr(app.state, "profile_store", None)
                if store is None:
                    raise FrameworkError("profile_store_missing", "No execution profile store is configured")
                selected = store.resolve_execution(execution_profile_version, purpose="review")
                if selected.get("mode") != request.mode:
                    raise FrameworkError("profile_mode_mismatch", "Review mode must match the selected execution profile")
            else:
                selected = copy.deepcopy(app.state.policy_defaults)
            config = freeze_runtime_config({**selected,
                **({"round_id": request.execution_context.round_id} if request.execution_context.round_id is not None else {})})
        except FrameworkError as error:
            raise _http_error(error) from error
        with _write_service(workspace) as (service, db):
            reviewers, arbiter = _reviewers(factory, config, workspace, db, request)
            policy = {"reviewers": [reviewer.descriptor() for reviewer in reviewers],
                      "arbiter": arbiter.descriptor() if arbiter else None}
            bundle = service.prepare_review(request, policy)
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            execution = runtime.submit({"kind": "research_review", "bundle_id": bundle["bundle_id"],
                                        "request": request.model_dump(mode="json")},
                                       idempotency_key="http:" + request.idempotency_key, source="human",
                                       actor=request.execution_context.actor, budget_microusd=request.budget_microusd, config=config)
            parent = db.fetchone("SELECT * FROM jobs WHERE job_id=?", (bundle["job_id"],))
            if not parent["execution_id"]:
                runtime.bind_job(bundle["job_id"], execution["execution_id"])
        if execution["status"] not in TERMINAL:
            app.state.research_review_workers.start(workspace, bundle["bundle_id"], request, factory=factory,
                                                   config=config, execution_id=execution["execution_id"])
        return {**bundle, "execution_id": execution["execution_id"], "execution_job_id": execution["job_id"]}

    def submit_review(run_id, params):
        values = dict(params)
        profile = values.pop("execution_profile_version", None)
        return start_review(run_id, ReviewRequest.model_validate(values), execution_profile_version=profile)
    app.state.execution_submitters["research_review"] = submit_review

    @app.post("/api/runs/{run_id}/rollbacks/preview")
    def rollback_preview(run_id: str, request: RollbackPreviewRequest):
        with _read_service(get_workspace(run_id)) as service:
            return service.preview_rollback(request)

    @app.post("/api/runs/{run_id}/reviews/{bundle_id}/recover", status_code=202)
    def recover_review(run_id: str, bundle_id: str, request: ReviewRecoveryRequest):
        from ..execution.service import RuntimeService, TERMINAL
        _require_human_command(request)
        workspace = get_workspace(run_id)
        with _write_service(workspace) as (service, db):
            bundle = service.recovery_target(bundle_id, request.expected_binding_fingerprint)
            recovery = ReviewRequest(version_id=bundle["binding"]["version_id"],
                                     expected_head=bundle["binding"]["version_id"],
                                     expected_topic_contract_version=bundle["binding"]["topic_contract_version"],
                                     idempotency_key=request.idempotency_key, mode=bundle["policy"]["mode"],
                                     execution_context=request.execution_context)
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            execution = runtime.submit({"kind": "research_review_recovery", "bundle_id": bundle_id,
                                        "request": recovery.model_dump(mode="json"),
                                        "expected_binding_fingerprint": request.expected_binding_fingerprint},
                                       idempotency_key="http:" + request.idempotency_key, source="human",
                                       actor=request.execution_context.actor, budget_microusd=0,
                                       config={"mode": "recovery", **({"round_id": request.execution_context.round_id}
                                               if request.execution_context.round_id is not None else {})})
        if execution["status"] not in TERMINAL:
            app.state.research_review_workers.resume_execution(workspace, execution, factory=None)
        return {"bundle_id": bundle_id, "execution_id": execution["execution_id"], "job_id": execution["job_id"]}

    @app.post("/api/runs/{run_id}/rollbacks")
    def rollback_apply(run_id: str, request: RollbackRequest):
        _require_human_command(request)
        with _write_service(get_workspace(run_id)) as (service, db):
            return _local_command(service, db, request, "research_rollback", lambda: service.apply_rollback(request))

    @app.post("/api/runs/{run_id}/versions/restore/preview")
    def restore_preview(run_id: str, request: RestoreVersionPreviewRequest):
        with _read_service(get_workspace(run_id)) as service:
            return service.preview_restore(request)

    @app.post("/api/runs/{run_id}/versions/restore")
    def restore_version(run_id: str, request: RestoreVersionRequest):
        _require_human_command(request)
        with _write_service(get_workspace(run_id)) as (service, db):
            return _local_command(service, db, request, "research_restore", lambda: service.restore_version(request))

    @app.get("/api/runs/{run_id}/reviews/{bundle_id}")
    def review_detail(run_id: str, bundle_id: str):
        from ..research.reviews import get_bundle

        with _read_service(get_workspace(run_id)) as service:
            bundle = get_bundle(service.conn, bundle_id)
            if bundle is None:
                raise HTTPException(404, "unknown review bundle")
            return bundle

    @app.get("/api/runs/{run_id}/eligibility")
    def eligibility(run_id: str, version_id: str, transition: str | None = None):
        with _read_service(get_workspace(run_id)) as service:
            return service.eligibility(version_id, transition=transition)

    @app.get("/api/runs/{run_id}/jobs/{job_id}")
    def research_job(run_id: str, job_id: str):
        workspace = get_workspace(run_id)
        conn = workspace.connect()
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone() if exists else None
            if row is None:
                raise HTTPException(404, "unknown job")
            return dict(row)
        finally:
            conn.close()
