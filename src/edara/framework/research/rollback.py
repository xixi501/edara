"""Selection rollback with sealed previews; immutable science is never rewound."""
from __future__ import annotations

import uuid
import json

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..p1a.db import now
from .models import (RollbackPreviewRequest, RollbackRequest, RestoreVersionPreviewRequest,
                     RestoreVersionRequest, VersionRequest)
from .store import canonical, digest, has_table, transaction


def _heads(service):
    if has_table(service.conn, "research_versions"):
        return [service.head(row[0]) for row in service.conn.execute(
            "SELECT artifact_id FROM research_heads WHERE artifact_id<>'@contract'")]
    return []


def _downstream(heads, seeds):
    affected = set(seeds)
    changed = True
    while changed:
        changed = False
        for version in heads:
            if version and version["version_id"] not in affected and any(
                    dep["version_id"] in affected for dep in version["dependencies"]):
                affected.add(version["version_id"])
                changed = True
    return affected - set(seeds)


def _head_bindings(service, identities):
    result, pending = {}, list(identities)
    seen = set()
    while pending:
        identity = pending.pop()
        if not identity or identity in seen:
            continue
        seen.add(identity)
        version = service.get_version(identity)
        if version:
            head = service.head(version["artifact_id"])
            result[version["artifact_id"]] = ({key: head[key] for key in ("version_id", "content_hash")} if head else None)
            pending.extend(dep["version_id"] for dep in version["dependencies"])
    return result


def _quiescence(service, identities, blockers):
    from ..execution.service import RuntimeService
    try:
        return json.loads(canonical(RuntimeService(service.conn).assert_quiescent(version_ids=tuple(identities))))
    except FrameworkError as error:
        blockers.append(error.code)
        return None


def _checked_preview(service, provided, make_preview, action):
    if provided.get("preview_id") != digest({key: value for key, value in provided.items() if key != "preview_id"}):
        raise FrameworkError("stale_snapshot", f"{action} preview is not intact")
    try:
        actual = make_preview(service, provided.get("request", {}))
    except ValidationError as error:
        raise FrameworkError("invalid_preview", "Preview contains an invalid command") from error
    if actual != provided:
        raise FrameworkError("stale_snapshot", f"{action} preview changed; request a new preview")
    if not actual["applicable"]:
        raise FrameworkError(action.lower() + "_blocked", canonical(actual["blocking_reasons"]))
    return actual


def preview(service, request):

    request = request if isinstance(request, RollbackPreviewRequest) else RollbackPreviewRequest.model_validate(request)
    current = service.current_selection()
    contract = service.current_contract()
    revision = service.selection_revision()
    blockers = []
    if request.expected_selection_revision != revision:
        blockers.append("selection_changed")
    if request.expected_topic_contract_version != (contract or {}).get("version_id"):
        blockers.append("contract_changed")
    if (current or {}).get("version_id") == request.target_version_id:
        blockers.append("selection_unchanged")
    target = service.get_version(request.target_version_id) if request.target_version_id else None
    qualification = None
    if request.target_version_id:
        if target is None or target["kind"] != "idea":
            blockers.append("target_not_idea")
        else:
            qualification = service.eligibility(target["version_id"])
            if qualification["qualification"] != "eligible":
                blockers.append("target_ineligible")
    # Recommendation changes do not alter any exact scientific dependency.
    affected = []
    heads = _head_bindings(service, [*affected, request.target_version_id, (current or {}).get("version_id")])
    quiescence_versions = sorted({value for value in [*affected, request.target_version_id,
                                 (current or {}).get("version_id"),
                                 *(head["version_id"] for head in heads.values() if head)] if value})
    execution = _quiescence(service, quiescence_versions, blockers)
    body = {"schema_version": "research-rollback/v1", "request": request.model_dump(mode="json"),
            "current_selection": current, "selection_revision": revision,
            "topic_contract_version": (contract or {}).get("version_id"),
            "target": ({key: target[key] for key in ("version_id", "artifact_id", "content_hash")}
                       if target else None),
            "target_qualification": qualification, "affected_version_ids": affected, "head_bindings": heads,
            "quiescence_version_ids": quiescence_versions,
            "execution": execution, "applicable": not blockers, "blocking_reasons": blockers,
            "cost_effect": "none", "send_effect": "none", "qualification_effect": "unchanged"}
    return {**body, "preview_id": digest(body)}


def apply(service, request):
    service._require_schema()
    request = request if isinstance(request, RollbackRequest) else RollbackRequest.model_validate(request)
    command = request.model_dump(mode="json")
    context = service._context(request.execution_context)
    with transaction(service.conn):
        replay = service._replay(request.idempotency_key, command)
        if replay is not None:
            return replay
        actual = _checked_preview(service, request.preview, preview, "Rollback")
        revision = actual["selection_revision"] + 1
        target = actual["request"]["target_version_id"]
        job_id, owned = service._job(context, "research_rollback", "research", command)
        decision_id = "dec-" + uuid.uuid4().hex
        receipt = {"decision_id": decision_id, "job_id": job_id, "selection_revision": revision,
                   "target_version_id": target, "previous_selection": actual["current_selection"],
                   "preview": actual, "execution_context": context.model_dump(mode="json")}
        service.conn.execute("INSERT INTO research_rollbacks VALUES(?,?,?,?,?,?)",
                             (decision_id, revision, target, job_id, canonical(receipt), now()))
        if has_table(service.conn, "decisions"):
            service.conn.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                                 (decision_id, "research", actual["preview_id"], "rollback_selection", target,
                                  actual["request"]["reason"], now()))
        if target is None:
            service.conn.execute("DELETE FROM research_selection WHERE singleton=1")
        else:
            service.conn.execute("INSERT INTO research_selection VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET "
                                 "selection_revision=excluded.selection_revision,version_id=excluded.version_id,decision_id=excluded.decision_id",
                                 (revision, target, decision_id))
        service._event("research_selection_rolled_back", target, receipt)
        service._finish(job_id, owned, receipt)
        service._receipt(request.idempotency_key, command, "rollback", job_id, receipt)
        return receipt


def _restore_request(original, request, *, key="restore-preview", context=None):
    return VersionRequest(
        artifact_id=original["artifact_id"], kind=original["kind"], payload=original["payload"],
        expected_head=request.expected_head, topic_contract_version=request.topic_contract_version,
        dependency_version_ids=tuple(dep["version_id"] for dep in original["dependencies"]),
        idempotency_key=key, reason=request.reason,
        execution_context=context or {"source": "human", "actor": "preview"},
        changed_locations=("restore:" + original["version_id"],), requirements=original["requirements"])


def preview_restore(service, request):
    request = request if isinstance(request, RestoreVersionPreviewRequest) else RestoreVersionPreviewRequest.model_validate(request)
    original = service.get_version(request.source_version_id)
    head = service.head(original["artifact_id"]) if original else None
    contract, selected = service.current_contract(), service.current_selection()
    blockers, content, dependencies = [], None, []
    if original is None:
        blockers.append("version_not_found")
    else:
        for dep in original["dependencies"]:
            dependencies.append({**dep, "eligibility": service.eligibility(dep["version_id"])})
        try:
            _, content = service._prepare_version(_restore_request(original, request))
            if head and head["content_hash"] == digest(content):
                blockers.append("restore_unchanged")
        except FrameworkError as error:
            blockers.append(error.code)
    lineage_ids = {v["version_id"] for v in service.versions(original["artifact_id"])} if original else set()
    affected = sorted(_downstream(_heads(service), lineage_ids))
    identities = [*affected, request.source_version_id, (head or {}).get("version_id")]
    heads = _head_bindings(service, identities)
    quiescence_versions = sorted({identity for identity in [*identities,
                                  *(value["version_id"] for value in heads.values() if value)] if identity})
    execution = _quiescence(service, quiescence_versions, blockers)
    body = {"schema_version": "research-restore/v1", "request": request.model_dump(mode="json"),
            "source": ({key: original[key] for key in ("version_id", "artifact_id", "kind", "content_hash", "topic_contract_version")}
                       if original else None),
            "head": ({key: head[key] for key in ("version_id", "content_hash", "revision_number")} if head else None),
            "topic_contract": ({key: contract[key] for key in ("version_id", "content_hash")} if contract else None),
            "dependency_applicability": dependencies, "restored_content": content,
            "restored_content_hash": digest(content) if content else None,
            "current_selection": selected, "selection_revision": service.selection_revision(),
            "selection_will_be_stale": bool(selected and selected["version_id"] in lineage_ids),
            "affected_version_ids": affected, "head_bindings": heads,
            "quiescence_version_ids": quiescence_versions, "execution": execution,
            "applicable": not blockers, "blocking_reasons": blockers,
            "cost_effect": "none", "send_effect": "none", "qualification_effect": "new_version_requires_review"}
    return {**body, "preview_id": digest(body)}


def restore_version(service, request):
    service._require_schema()
    request = request if isinstance(request, RestoreVersionRequest) else RestoreVersionRequest.model_validate(request)
    command = request.model_dump(mode="json")
    context = service._context(request.execution_context)
    with transaction(service.conn):
        replay = service._replay(request.idempotency_key, command)
        if replay is not None:
            return replay
        actual = _checked_preview(service, request.preview, preview_restore, "Restore")
        source = service.get_version(actual["source"]["version_id"])
        version_request = _restore_request(source, RestoreVersionPreviewRequest.model_validate(actual["request"]),
                                           key=request.idempotency_key, context=context)
        return service._write_version(version_request, command, context, command_kind="restore")
