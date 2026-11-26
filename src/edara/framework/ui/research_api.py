"""HTTP adapters for the authoritative research service.

Read routes open SQLite in read-only mode and never initialize schemas.
Scientific eligibility and writes belong to ResearchService.
"""
from __future__ import annotations

import copy
import html as _html
import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.models import (PromotionRequest, ReviewRequest, VersionRequest,
                               RollbackPreviewRequest, RollbackRequest, RestoreVersionRequest,
                               RestoreVersionPreviewRequest, ReviewRecoveryRequest)
from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from ..storage.readonly import is_readonly_workspace

_ROUND_ACTIVE_SCOPE = object()
_read_round_ctx: ContextVar[dict | None] = ContextVar("ui_research_round_read_scope", default=None)
_FRESH_PROCESSING = "fresh-derived/v1"
_ROUND_POLICY = "topic-core-first-atom/v2"


def require_writable_app_or_workspace(app_readonly: bool | None = None, workspace=None) -> None:
    """Reject HTTP write requests with 409 Conflict when app or workspace is read-only."""
    if app_readonly is True:
        raise HTTPException(409, detail="Workspace is read-only")
    if workspace is not None:
        checker = getattr(workspace, "is_readonly", None)
        is_ro = (
            checker()
            if callable(checker)
            else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(getattr(workspace, "path", workspace)))
        )
        if is_ro:
            raise HTTPException(409, detail="Workspace is read-only")


def list_rounds_32t(conn) -> list[dict]:
    return LegacyReadOnlyAdapter(conn).rounds_projection()


def get_round_32t(conn, round_id: str | None) -> dict | None:
    if not round_id:
        return None
    return LegacyReadOnlyAdapter(conn).round_detail(round_id)


def active_round_id_32t(conn) -> str | None:
    items = list_rounds_32t(conn)
    return items[-1].get("round_id") if items else None


def scope_round_id_32t(conn) -> str | None:
    sel = _read_round_ctx.get()
    return sel["round_id"] if sel and sel["connection"] is conn else active_round_id_32t(conn)


@contextmanager
def historical_scope_32t(conn, round_id: str | None):
    tok = _read_round_ctx.set({"connection": conn, "round_id": round_id})
    try:
        yield
    finally:
        _read_round_ctx.reset(tok)


def effective_policy_32t(conn, round_id: str | None = None):
    rid = round_id or scope_round_id_32t(conn)
    return (get_round_32t(conn, rid) or {}).get("evidence_search_policy")


def carried_materials_32t(conn) -> dict:
    return (get_round_32t(conn, scope_round_id_32t(conn)) or {}).get("materials", {"papers": [], "documents": []})


def round_allows_evidence_32t(conn, evidence_id: str, *, round_id=_ROUND_ACTIVE_SCOPE) -> bool:
    rid = active_round_id_32t(conn) if round_id is _ROUND_ACTIVE_SCOPE else round_id
    return LegacyReadOnlyAdapter(conn).round_allows_evidence(evidence_id, round_id=rid)


def list_mandates_32t(conn) -> list[dict]:
    by_id: dict[str, dict] = {}
    order: list[str] = []
    if has_table(conn, "research_commands"):
        for saved in rows(conn, "SELECT result_json, created_at FROM research_commands WHERE kind='research_mandate' ORDER BY rowid"):
            item = json.loads(saved["result_json"])
            mid = item.get("mandate_version") or item.get("version_id")
            if not mid:
                continue
            item = {**item, "mandate_version": mid, "version_id": mid, "created_at": item.get("created_at") or saved["created_at"]}
            if mid not in by_id:
                order.append(mid)
            by_id[mid] = item
    if not order:
        legacy_m = LegacyReadOnlyAdapter(conn).latest_policy_mandate()
        if legacy_m and (legacy_m.get("mandate_version") or legacy_m.get("version_id")):
            mid = legacy_m.get("mandate_version") or legacy_m.get("version_id")
            return [{**legacy_m, "mandate_version": mid, "version_id": mid}]
    values = [by_id[mid] for mid in order]
    if active_round_id_32t(conn) is not None:
        scope = scope_round_id_32t(conn)
        scoped = [v for v in values if v.get("round_id") == scope]
        if scoped:
            return scoped
    return values


def read_mandate_32t(conn) -> dict | None:
    values = list_mandates_32t(conn)
    if values:
        return {**values[-1], "version_id": values[-1]["mandate_version"]}
    return LegacyReadOnlyAdapter(conn).latest_policy_mandate()


def save_mandate_32t(conn, body: dict, previous: str | None = None, *, job_id: str | None = None) -> dict:
    aid = active_round_id_32t(conn)
    stamped = {"round_id": aid, **body} if aid else dict(body)
    identity = "mandate-" + digest([previous, stamped])
    stamp = now()
    result = {**stamped, "mandate_version": identity, "version_id": identity, "previous_version": previous, "created_at": stamp}
    if has_table(conn, "research_commands"):
        with transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (f"mandate:{identity}", digest(stamped), "research_mandate", str(job_id or "@mandate"), canonical(result), stamp),
            )
    return result


def ensure_mandate_32t(
    conn,
    contract_version: str,
    *,
    require_supplementary_search=None,
    evidence_search_policy=None,
    idea_portfolio=None,
    allowed_actions=None,
    allowed_artifact_kinds=None,
    target_stage: str = "experiment_plan",
    job_id: str | None = None,
) -> dict:
    current = read_mandate_32t(conn)
    if current and current.get("topic_contract_version") == contract_version:
        return current
    body = {
        "topic_contract_version": contract_version,
        "active": True,
        "target_stage": target_stage,
        "allowed_actions": list(allowed_actions or ["inspect", "author_artifact", "review_version", "conclude", "request_user_input"]),
        "allowed_artifact_kinds": list(allowed_artifact_kinds or ["idea", "method", "proposal", "experiment_plan"]),
        "require_supplementary_search": bool(require_supplementary_search) if require_supplementary_search is not None else False,
        **({"evidence_search_policy": evidence_search_policy} if evidence_search_policy else {}),
        **({"idea_portfolio": idea_portfolio} if idea_portfolio else {}),
    }
    return save_mandate_32t(conn, body, (current or {}).get("mandate_version"), job_id=job_id)


def read_responses_32t(conn) -> list[dict]:
    obs = LegacyReadOnlyAdapter(conn).science_observation_projection(include_history=True)
    resps = list(obs.get("responses") or [])
    if active_round_id_32t(conn) is not None:
        scope = scope_round_id_32t(conn)
        resps = [r for r in resps if r.get("round_id") == scope]
    return resps


def read_requests_32t(conn, execution_id: str | None = None) -> list[dict]:
    obs = LegacyReadOnlyAdapter(conn).science_observation_projection(include_history=True)
    reqs = list(obs.get("requests") or [])
    if active_round_id_32t(conn) is not None:
        scope = scope_round_id_32t(conn)
        reqs = [r for r in reqs if r.get("round_id") == scope]
    resp_by_req = {r.get("request_id"): r for r in read_responses_32t(conn) if r.get("request_id")}
    result = []
    for value in reqs:
        rid = value.get("request_id")
        if not rid:
            continue
        ident = value.get("execution_id")
        if not ident and value.get("job_id") and has_table(conn, "jobs"):
            j = row(conn, "SELECT execution_id FROM jobs WHERE job_id=?", (value["job_id"],))
            ident = (j or {}).get("execution_id")
        if execution_id and ident != execution_id:
            continue
        answer = resp_by_req.get(rid)
        result.append({**value, "request_id": rid, "execution_id": ident, "answered": bool(answer), "response": answer})
    return result


def respond_to_request_32t(
    conn,
    request_id: str,
    *,
    expected_mandate_version: str | None,
    idempotency_key: str,
    answer,
    actor: str = "user",
    execution_id: str | None = None,
) -> dict:
    from ..execution.service import RuntimeService
    from ..research.service import ResearchService

    command = {
        "request_id": request_id,
        "expected_mandate_version": expected_mandate_version,
        "answer": answer,
        "actor": actor,
    }
    cmd_hash = digest(command)
    with transaction(conn):
        for tbl in ("execution_commands", "research_commands"):
            if has_table(conn, tbl):
                old = row(
                    conn,
                    f"SELECT request_hash, result_json FROM {tbl} WHERE kind='research_response' "
                    "AND (idempotency_key=? OR json_extract(result_json,'$.idempotency_key')=?) LIMIT 1",
                    (f"research-resp-cmd:{idempotency_key}", idempotency_key),
                )
                if old:
                    if old["request_hash"] != cmd_hash:
                        raise FrameworkError("idempotency_conflict", "Response idempotency key reused with different inputs")
                    return json.loads(old["result_json"])
        mandate = read_mandate_32t(conn)
        if mandate is not None:
            if mandate.get("mandate_version") != expected_mandate_version:
                raise FrameworkError("stale_snapshot", "The research mandate changed")
            contract = ResearchService(conn).current_contract()
            if not contract or contract["version_id"] != mandate.get("topic_contract_version"):
                raise FrameworkError("mandate_contract_stale", "Explicitly authorize the changed research contract")
        pending = next((q for q in read_requests_32t(conn) if q["request_id"] == request_id), None)
        if not pending or pending.get("answered"):
            raise FrameworkError("request_not_pending", request_id)
        ident = execution_id or pending.get("execution_id")
        if ident:
            execution = RuntimeService(conn).get_execution(ident)
            if execution and (execution["desired_control"] == "stop" or execution["status"] in {"stopped", "completed", "failed"}):
                raise FrameworkError("request_sealed", "A stopped or sealed execution cannot be revived by an answer")
        if pending.get("round_id") != active_round_id_32t(conn):
            raise FrameworkError("request_stale", "The request belongs to a historical round")
        if pending.get("expected_mandate_version") != expected_mandate_version:
            raise FrameworkError("stale_snapshot", "The pending request belongs to an earlier mandate")
        changes = answer.get("mandate_changes", {}) if isinstance(answer, dict) else {}
        if changes:
            if mandate is None:
                raise FrameworkError("mandate_contract_missing", "A resource answer cannot invent scientific authorization")
            updated_body = {**mandate, **changes, "topic_contract_version": mandate["topic_contract_version"]}
            updated_body.pop("mandate_version", None)
            updated_body.pop("version_id", None)
            updated_body.pop("previous_version", None)
            updated_body.pop("created_at", None)
            mandate = save_mandate_32t(conn, updated_body, mandate["mandate_version"], job_id=pending.get("job_id"))
        identity = "answer-" + digest(command)
        stamp = now()
        aid = active_round_id_32t(conn)
        value = {
            **command,
            **({"round_id": aid} if aid else {}),
            "response_id": identity,
            "mandate_version": (mandate or {}).get("mandate_version"),
            "budget_granted": False,
            "idempotency_key": idempotency_key,
            "created_at": stamp,
        }
        exec_id = execution_id or pending.get("execution_id")
        if has_table(conn, "execution_commands") and (exec_id is not None or not has_table(conn, "research_commands")):
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (f"research-resp:{request_id}", cmd_hash, "research_response", exec_id, canonical(value), stamp),
            )
        elif has_table(conn, "research_commands"):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (f"research-resp:{request_id}", cmd_hash, "research_response", str(pending.get("job_id") or "@response"), canonical(value), stamp),
            )
        return value


def round_preview_32t(conn, request: dict) -> dict:
    from ..research.service import ResearchService

    contract = ResearchService(conn).current_contract()
    mandate = read_mandate_32t(conn)
    if not contract or not mandate:
        return {"applicable": False, "blocking_reasons": ["bootstrap_required"], "model_calls_required": 0, "budget_granted": False, "execution_authorized": False}
    prev_id = active_round_id_32t(conn)
    stamp = now()
    body = {
        "protocol": "research-round/v1",
        "previous_round_id": prev_id,
        "topic_contract_version": request.get("expected_topic_contract_version") or contract["version_id"],
        "mandate_version": request.get("expected_mandate_version") or mandate["mandate_version"],
        "evidence_search_policy": request.get("evidence_search_policy") or _ROUND_POLICY,
        "processing_policy": request.get("processing_policy") or _FRESH_PROCESSING,
        "materials": request.get("materials") or {"papers": [], "documents": []},
        "original_inputs": request.get("original_inputs") or [],
        "created_at": stamp,
    }
    rid = "round-" + digest(body)[:20]
    return {**body, "round_id": rid, "applicable": True, "blocking_reasons": [], "model_calls_required": 0, "budget_granted": False, "execution_authorized": False}


def round_start_32t(conn, preview: dict, *, idempotency_key: str, execution_context: dict) -> dict:
    rid = preview.get("round_id") or ("round-" + digest(preview)[:20])
    record = {**preview, "round_id": rid, "idempotency_key": idempotency_key}
    stamp = now()
    with transaction(conn):
        if has_table(conn, "research_commands"):
            old = row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_round'", (f"round:{rid}",))
            if old:
                return json.loads(old["result_json"])
            conn.execute(
                "INSERT INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (f"round:{rid}", digest(record), "research_round", str((execution_context or {}).get("execution_id") or "@round"), canonical(record), stamp),
            )
    return record


def delivery_snapshot_32t(conn) -> dict:
    return LegacyReadOnlyAdapter(conn).delivery_snapshot_projection()


def render_delivery_html_32t(snap: dict) -> str:
    topic = _html.escape(str(((snap.get("topic_contract") or {}).get("payload") or {}).get("topic") or (snap.get("legacy_proposal") or {}).get("title") or "Research Delivery"))
    plan = snap.get("experiment_plan") or {}
    proposal = snap.get("proposal") or {}
    target = plan or proposal or {}
    body = _html.escape(json.dumps(target.get("payload") or snap.get("legacy_proposal") or {}, ensure_ascii=False, indent=2))
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{topic}</title></head><body><h1>{topic}</h1><pre>{body}</pre></body></html>"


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
    selected = read_round_selector.get()
    if selected is None:
        yield
        return
    identity = None if selected == "legacy" else selected
    if identity is not None and get_round_32t(conn, identity) is None:
        raise FrameworkError("research_round_missing", "The selected historical round does not exist")
    with historical_scope_32t(conn, identity):
        yield


def historical_read(conn):
    return read_round_selector.get() == "legacy" or scope_round_id_32t(conn) != active_round_id_32t(conn)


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

    require_writable_app_or_workspace(workspace=workspace)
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
        from fastapi.responses import HTMLResponse
        if format not in {'json', 'html'}:
            raise HTTPException(422, 'format must be json or html')
        with _read_service(get_workspace(run_id)) as service:
            if has_table(service.conn, "research_heads"):
                from ..policy import delivery as policy_delivery

                value = policy_delivery.snapshot(service.conn)
                return HTMLResponse(policy_delivery.render_html(value)) if format == 'html' else value
            value = delivery_snapshot_32t(service.conn)
        return HTMLResponse(render_delivery_html_32t(value)) if format == 'html' else value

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
