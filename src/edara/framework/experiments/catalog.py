"""A bounded read projection of existing resources, never a second resource store."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import digest, has_table, row, rows


class ResourceNeed(Contract):
    need_id: str = Field(min_length=1)
    kind: Literal["model", "compute", "material", "environment"]
    reason: str = Field(min_length=3)
    count: int = Field(default=1, ge=1, strict=True)
    distinct_models: bool = False
    minimum: dict[str, float] = Field(default_factory=dict)
    candidate_ids: tuple[str, ...] = ()
    require_verified: bool = False
    alternatives: tuple[str, ...] = ()
    estimated_cost_microusd: int | None = Field(default=None, ge=0, strict=True)

    @field_validator("minimum", mode="before")
    @classmethod
    def known_numbers(cls, value):
        import math
        if not isinstance(value, dict) or any(type(v) not in {int, float} or not math.isfinite(v) or v < 0 for v in value.values()):
            raise ValueError("Minimum capabilities must be finite nonnegative numbers")
        return value


class SourceDeclaration(Contract):
    source_id: str = Field(min_length=1)
    kind: Literal["public_http", "git"]
    locator: str = Field(min_length=1)
    reference: str | None = None
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    purpose: str = Field(min_length=3)
    visibility: tuple[Literal["worker", "executor", "subject", "evaluator"], ...] = ("worker",)

    @model_validator(mode="after")
    def public_location(self):
        parsed = urlsplit(self.locator)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment or not self.visibility:
            raise ValueError("A source declaration names a credential-free HTTPS source and its intended consumers")
        if self.kind == "public_http" and self.reference is not None:
            raise ValueError("Only a repository declaration has a ref")
        return self


def _model(version, payload, authorized):
    from ..ui.profiles import validate_model
    check = validate_model(payload)
    configured = bool(check.get("credential", {}).get("configured"))
    return {"id": version, "kind": "model", "label": payload.get("profile_id"),
        "model": payload.get("model"), "model_family": payload.get("model_family"),
        # Different accounts, endpoints, prompts or profile versions do not make
        # an otherwise identical model a distinct experimental subject.
        "model_identity": digest([str(payload.get("model_family", "")).casefold(), str(payload.get("model", "")).casefold()]),
        "capabilities": {k: payload.get(k) for k in ("context_window", "max_output_tokens")},
        "pricing": {k: (payload.get("pricing") or {}).get(k) for k in
                    ("version", "input_microusd_per_million", "output_microusd_per_million", "currency_basis")},
        "credential": {"reference": payload.get("credential_env"), "configured": configured},
        "authorized": authorized, "available": bool(check.get("ready")),
        "verification": "unknown", "network_checked": False}


def inventory(conn, *, root=None, profile_store=None, config=None, execution_id=None):
    """Project metadata only; an unknown probe is never invented as success."""
    from .resources import ResourceService
    from . import store
    config = config or {}
    from ..execution.context import current_context
    execution_id = execution_id or config.get("resource_execution_id") or (current_context(conn) or {}).get("execution_id")
    if profile_store is None and config.get("resource_catalog_root"):
        from ..ui.profiles import ProfileStore
        profile_store = ProfileStore(config["resource_catalog_root"])
    if root is None:
        root = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent / "experiment-assets"
    entries, indexed = [], set()
    selected = config.get("experiment_model_profiles", {})
    if profile_store is not None:
        for item in profile_store.list_models():
            if not item.get("current") and item["version_id"] not in selected:
                continue
            entries.append(_model(item["version_id"], item["payload"], item["version_id"] in selected))
            indexed.add(item["version_id"])
    for version, payload in selected.items():
        if version not in indexed:
            entries.append(_model(version, payload, True))
    for source in config.get("preparation_sources", []):
        value = SourceDeclaration.model_validate(source).model_dump(mode="json")
        entries.append({"id": "source-" + digest(value), "kind": "material", "label": value["source_id"],
            "authorized": True, "available": False, "verification": "not_acquired", "capabilities": {},
            "source": value, "status": "registered_source"})
    backend = config.get("experiment")
    if backend:
        identity = "compute-" + digest(backend)
        capabilities = dict(backend.get("limits") or {})
        # Device authorization is not proof of actual hardware capacity.
        capabilities["gpu_count"] = None
        entry = {"id": identity, "kind": "compute", "label": backend.get("environment_id"),
                 "transport": "ssh" if backend.get("endpoint", "").startswith("ssh://") else "local",
                 "authorized": True, "available": True, "verification": "unknown",
                 "capabilities": capabilities, "authorized_gpu_devices": list(backend.get("gpu_devices") or []),
                 "pricing": {"cost_per_hour_microusd": backend.get("cost_per_hour_microusd"), "basis": "authorized_allocation_hour"}}
        if backend.get("ssh"):
            reference = backend["ssh"].get("key_file_env")
            configured = bool(reference and os.getenv(reference))
            entry["credential"] = {"reference": reference, "configured": configured}
            entry["available"] = configured and backend.get("cost_per_hour_microusd") is not None
        probe_candidates = []
        seen_probe_ops = set()
        if has_table(conn, "execution_operations"):
            for found in rows(
                conn,
                "SELECT operation_id, prepared_json FROM execution_operations "
                "WHERE json_extract(profile_json,'$.effect_type')='environment_probe' "
                "AND json_extract(prepared_json,'$.definition.request.backend_config_sha256')=? ORDER BY rowid DESC",
                (digest(backend),),
            ):
                definition = (json.loads(found["prepared_json"] or "{}")).get("definition") or {}
                if definition:
                    seen_probe_ops.add(found["operation_id"])
                    probe_candidates.append((found["operation_id"], definition))
        if has_table(conn, "execution_effects"):
            for found in rows(conn, "SELECT operation_id,definition_json FROM execution_effects WHERE json_extract(definition_json,'$.kind')='environment_probe' AND json_extract(definition_json,'$.request.backend_config_sha256')=? ORDER BY rowid DESC", (digest(backend),)):
                if found["operation_id"] not in seen_probe_ops:
                    seen_probe_ops.add(found["operation_id"])
                    probe_candidates.append((found["operation_id"], json.loads(found["definition_json"])))
        if probe_candidates:
            from .effects import EffectService
            for op_id, definition in probe_candidates:
                request = definition.get("request", {})
                if definition.get("kind") != "environment_probe" or request.get("backend_config_sha256") != digest(backend):
                    continue
                try:
                    proof = EffectService(conn).receipt(op_id, request=request)
                except FrameworkError:
                    continue
                result = proof.get("result", {})
                if result.get("status") == "succeeded":
                    entry.update(verification="verified", probe_operation_id=op_id)
                    entry["capabilities"].update(result.get("capabilities") or {})
                    break
        entries.append(entry)
    material_ids = set(config.get("preparation_resources", ()))
    resources = ResourceService(conn, root)
    # Material acquired under this preparation's existing authority needs no
    # second human grant per file. Other executions still require explicit reuse.
    if execution_id:
        op_ids = []
        seen_mat_ops = set()
        if has_table(conn, "execution_operations"):
            clauses = ["o.execution_id=?"]
            args = [execution_id]
            if has_table(conn, "execution_commands"):
                clauses.append(
                    "EXISTS(SELECT 1 FROM execution_commands c WHERE c.kind='operation_continuation' "
                    "AND json_extract(c.result_json,'$.operation_id')=o.operation_id "
                    "AND json_extract(c.result_json,'$.execution_id')=?)"
                )
                args.append(execution_id)
            if has_table(conn, "execution_continuations"):
                clauses.append(
                    "EXISTS(SELECT 1 FROM execution_continuations c WHERE c.operation_id=o.operation_id AND c.execution_id=?)"
                )
                args.append(execution_id)
            for found in rows(
                conn,
                "SELECT DISTINCT o.operation_id FROM execution_operations o "
                "WHERE json_extract(o.profile_json,'$.effect_type') IN ('resource_download','resource_copy') "
                "AND (" + " OR ".join(clauses) + ")",
                tuple(args),
            ):
                seen_mat_ops.add(found["operation_id"])
                op_ids.append(found["operation_id"])
        if has_table(conn, "execution_effects"):
            clauses = ["o.execution_id=?"]
            args = [execution_id]
            if has_table(conn, "execution_continuations"):
                clauses.append("EXISTS(SELECT 1 FROM execution_continuations c WHERE c.operation_id=e.operation_id AND c.execution_id=?)")
                args.append(execution_id)
            for found in rows(
                conn,
                "SELECT DISTINCT e.operation_id FROM execution_effects e JOIN execution_operations o ON o.operation_id=e.operation_id "
                "WHERE json_extract(e.definition_json,'$.kind') IN ('resource_download','resource_copy') AND (" + " OR ".join(clauses) + ")",
                tuple(args),
            ):
                if found["operation_id"] not in seen_mat_ops:
                    seen_mat_ops.add(found["operation_id"])
                    op_ids.append(found["operation_id"])
        if op_ids:
            from .effects import EffectService
            effects_svc = EffectService(conn)
            for op_id in op_ids:
                try:
                    proof = effects_svc.receipt(op_id)
                except FrameworkError:
                    continue
                material = proof.get("result", {}).get("resource", {})
                saved = resources.get(material.get("resource_id", ""))
                if saved and saved.get("sha256") == material.get("sha256"):
                    material_ids.add(saved["resource_id"])
    for item in resources.list():
        entries.append({"id": item["resource_id"], "kind": "material", "label": item.get("media_type"),
            "authorized": item["resource_id"] in material_ids, "available": item["status"] == "available",
            "verification": "captured", "capabilities": {"size_bytes": item["size_bytes"]},
            "sha256": item["sha256"], "visibility": item["visibility"], "status": item["status"]})
    for item in store.values(conn, "environments"):
        # A stored manifest without installation proof is deliberately not ready.
        effects = item.get("verification_effect_ids") or ([item["verification_effect_id"]] if item.get("verification_effect_id") else [])
        verified = bool(item.get("installation_verified")) and bool(effects)
        if verified:
            try:
                from .effects import EffectService
                for identity in effects:
                    proof = EffectService(conn).receipt(identity)
                    if proof.get("result", {}).get("status") != "succeeded":
                        verified = False
                        break
                if verified and item.get("environment_id"):
                    built = proof.get("result", {})
                    verified = (built.get("environment_id") == item["environment_id"]
                                and built.get("image_id") == item.get("image_id")
                                and built.get("installation_verified") is True)
            except FrameworkError:
                verified = False
        owner = row(conn, "SELECT execution_id FROM jobs WHERE job_id=?", (item["job_id"],))
        local = bool(execution_id and owner and owner["execution_id"] == execution_id and verified)
        entries.append({"id": item["id"], "kind": "environment", "label": item.get("base_image_id"),
            "authorized": local or item["id"] in material_ids or item["id"] == (backend or {}).get("dependency_environment_id"),
            "available": bool(item.get("prepared")), "verification": "verified" if verified else "unknown",
            "capabilities": {"size_bytes": item.get("dependency_bytes_limit")}})
    return {"schema_version": "experiment-resource-inventory/v1", "entries": entries,
            "inventory_sha256": digest(entries), "network_checked": False,
            "resource_binding_revision": config.get("resource_binding_revision", 0),
            "preparation_authority": config.get("preparation"), "counts": {
                kind: sum(item["kind"] == kind for item in entries) for kind in ("model", "compute", "material", "environment")}}


def match_requirements(needs, catalog):
    parsed = [ResourceNeed.model_validate(n) for n in needs]
    if len({n.need_id for n in parsed}) != len(parsed):
        raise FrameworkError("resource_need_conflict", "Resource needs require distinct identities")
    matches, remaining = [], []
    for need in parsed:
        candidates = [item for item in catalog["entries"] if item["kind"] == need.kind and item.get("authorized")
                      and item.get("available") and (not need.candidate_ids or item["id"] in need.candidate_ids)
                      and (not need.require_verified or item.get("verification") == "verified")]
        candidates = [item for item in candidates if all(type(item.get("capabilities", {}).get(k)) in {int, float}
                      and item["capabilities"][k] >= v for k, v in need.minimum.items())]
        if need.distinct_models:
            distinct = {}
            for item in candidates:
                distinct.setdefault(item.get("model_identity", item["id"]), item)
            candidates = list(distinct.values())
        result = {"need_id": need.need_id, "matched_ids": sorted(i["id"] for i in candidates),
                  "required_count": need.count, "missing_count": max(0, need.count - len(candidates))}
        matches.append(result)
        if result["missing_count"]:
            remaining.append({**need.model_dump(mode="json"), **result})
    return {"satisfied": not remaining, "matches": matches, "remaining": remaining,
            "inventory_sha256": catalog["inventory_sha256"]}
