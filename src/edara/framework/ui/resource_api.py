"""Resource inventory and an explicit supply-and-continue command."""
from __future__ import annotations

import json

from fastapi import HTTPException
from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import execution_scope
from ..execution.service import RuntimeService
from ..execution.store import digest, has_table, row
from ..experiments.bindings import ResourceBindingService, effective_config
from ..experiments.catalog import inventory, match_requirements
from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from .research_api import _http_error, read_requests_32t, require_writable_app_or_workspace, respond_to_request_32t


class ResourceSupply(Contract):
    execution_id: str
    execution_profile_version: str
    expected_revision: int = Field(ge=0, strict=True)
    expected_control_revision: int = Field(ge=0, strict=True)
    expected_mandate_version: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)
    actor: str = "user"
    reason: str = Field(min_length=3)


class ImportFrozenModel(Contract):
    execution_id: str
    role: str
    index: int | None = Field(default=None, ge=0, strict=True)
    expected_version: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


def register_resource_routes(app, get_workspace, profile_store=None, resume_worker=None, read_only: bool | None = None):
    """The host supplies the existing worker resumer; storage alone never wakes it."""
    store = profile_store or app.state.profile_store

    @app.get("/api/resource-inventory")
    def global_inventory():
        # No topic or persistent database is needed to register initial resources.
        import sqlite3
        conn = sqlite3.connect(":memory:")
        try:
            value = inventory(conn, profile_store=store)
            entries = {item["id"]: item for item in value["entries"]}
            for profile in store.list_executions():
                if not profile.get("current"):
                    continue
                selected = store.resolve_resources(profile["version_id"])
                for entry in inventory(conn, config=selected)["entries"]:
                    entry = {**entry, "authorized": False}
                    existing = entries.setdefault(entry["id"], entry)
                    existing.setdefault("configuration_versions", []).append(profile["version_id"])
                for grant in selected.get("resource_grants", []):
                    identity = "grant-" + digest(grant)
                    entries[identity] = {"id": identity, "kind": "material", "label": grant.get("path") or grant.get("url"),
                        "authorized": False, "available": False, "verification": "not_acquired",
                        "status": "registered_source", "capabilities": {"max_bytes": grant["max_bytes"]},
                        "configuration_versions": [profile["version_id"]]}
            value["entries"] = list(entries.values())
            value["inventory_sha256"] = digest(value["entries"])
            value["writable"] = store.writable
            value["counts"] = {kind: sum(e["kind"] == kind for e in value["entries"]) for kind in ("model", "compute", "material", "environment")}
            return value
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            conn.close()

    @app.get("/api/runs/{run_id}/resource-inventory")
    def resource_inventory(run_id: str, execution_id: str | None = None):
        workspace = get_workspace(run_id)
        conn = workspace.connect()
        try:
            conn.execute("PRAGMA query_only=ON")
            config = effective_config(conn, execution_id=execution_id) if execution_id else {}
            value = inventory(conn, profile_store=store, config=config)
            if execution_id:
                execution = RuntimeService(conn).get_execution(execution_id)
                value["execution"] = {k: execution[k] for k in ("execution_id", "status", "desired_control", "control_revision")}
            return value
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            conn.close()

    @app.post("/api/runs/{run_id}/resource-inventory/import-model")
    def import_model(run_id: str, request: ImportFrozenModel):
        from .profiles import (
            MODEL_ROLES,
            REVIEW_PANEL_ROLE,
            REVIEW_ROLE,
            STANDBY_REVIEW_PANEL_ROLE,
            TIER_ROLES,
        )
        workspace = get_workspace(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        conn = workspace.connect()
        try:
            conn.execute("PRAGMA query_only=ON")
            execution = RuntimeService(conn).get_execution(request.execution_id)
            allowed_roles = {*TIER_ROLES, REVIEW_PANEL_ROLE, STANDBY_REVIEW_PANEL_ROLE, *MODEL_ROLES, REVIEW_ROLE}
            if not execution or request.role not in allowed_roles:
                raise FrameworkError("profile_not_found", "Choose an existing frozen role")
            value = execution["config"].get(request.role)
            if request.role in {REVIEW_ROLE, REVIEW_PANEL_ROLE, STANDBY_REVIEW_PANEL_ROLE}:
                if not isinstance(value, list) or request.index is None or request.index >= len(value):
                    raise FrameworkError("profile_not_found", "Choose an existing frozen reviewer slot")
                value = value[request.index]
            elif request.index is not None:
                raise FrameworkError("profile_not_found", "Single model roles have no slot index")
            if not isinstance(value, dict):
                raise FrameworkError("profile_not_found", "The selected role has no frozen model")
            saved = store.save_model(value["profile_id"], value, expected_version=request.expected_version,
                                     idempotency_key="import-frozen:" + request.idempotency_key)
            return {"profile": saved, "source_execution_id": request.execution_id, "source_config_sha256": execution["config_sha256"],
                    "source_role": request.role, "source_index": request.index,
                    "authorized_for_experiment": False, "resumed": False}
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            conn.close()

    @app.post("/api/runs/{run_id}/research-requests/{request_id}/resources")
    def supply_resources(run_id: str, request_id: str, request: ResourceSupply):
        from ..p1a.db import Database
        workspace = get_workspace(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        if not workspace.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        db = Database(workspace.db_path)
        try:
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            command = {"kind": "research_response", "action": "resource_supply", "request_id": request_id, **request.model_dump(mode="json")}
            local = runtime.submit(command, idempotency_key="resource-response:" + request.idempotency_key,
                source="human", actor=request.actor, config={"mode": "local"}, budget_microusd=0)

            def apply():
                service = ResourceBindingService(db.conn)
                resources = store.resolve_resources(request.execution_profile_version)
                result = service.apply(request.execution_id, job_id=local["execution_id"], request_id=request_id,
                    expected_revision=request.expected_revision, expected_control_revision=request.expected_control_revision,
                    resources=resources, execution_profile_version=request.execution_profile_version,
                    idempotency_key="resource-binding:" + request.idempotency_key)
                if result["can_continue"]:
                    respond_to_request_32t(
                        db.conn,
                        request_id,
                        expected_mandate_version=request.expected_mandate_version,
                        idempotency_key="resource-answer:" + request.idempotency_key,
                        actor=request.actor,
                        execution_id=local["execution_id"],
                        answer={"resolution": "resources_provided", "resource_binding_id": result["binding"]["binding_id"],
                                "resource_binding_revision": result["binding"]["revision"]},
                    )
                return result

            if local["status"] == "completed":
                result = apply()
            else:
                with execution_scope(db, kind="research_response", execution_id=local["execution_id"]):
                    result = apply()
            result = {**result, "resumed": False}
            if result["can_continue"] or result.get("validation_required"):
                target = runtime.get_execution(request.execution_id)
                current = ResourceBindingService(db.conn).current(request.execution_id)
                pending_req = next((q for q in read_requests_32t(db.conn) if q["request_id"] == request_id), None)
                if pending_req is None:
                    pending_req = LegacyReadOnlyAdapter(db.conn).legacy_request_by_id(request_id)
                needs = (pending_req or {}).get("requirements") or ((pending_req or {}).get("payload") or {}).get("requirements") or []
                fresh = match_requirements(needs, inventory(db.conn, config=effective_config(db.conn, execution_id=request.execution_id)))
                if not current or current["revision"] != result["binding"]["revision"] or (result["can_continue"] and not fresh["satisfied"]):
                    return {**result, "can_continue": False, "remaining": fresh["remaining"], "status": "needs_resources"}
                # Replay never overrides a later human control or a completed run.
                if (target["status"] in {"waiting", "queued"} and target["desired_control"] == "run"
                        and target["control_revision"] == request.expected_control_revision):
                    runtime.control(request.execution_id, "resume", expected_control_revision=request.expected_control_revision,
                        idempotency_key="resource-resume:" + request.idempotency_key, reason=request.reason)
                    target = runtime.get_execution(request.execution_id)
                if (target["status"] == "queued" and target["desired_control"] == "run"
                        and target["control_revision"] == request.expected_control_revision + 1):
                    if resume_worker is None:
                        raise FrameworkError("resource_resume_unavailable", "The host has no preparation worker")
                    resume_worker(app, workspace, target)
                    result["resumed"] = True
            return result
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            db.close()
