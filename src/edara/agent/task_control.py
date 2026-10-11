"""Task-level direction control and active research requests.

The native loop remains the only scheduler.  These small, content-addressed
records make a direction change and an information request explicit without
changing historical plan nodes or silently turning an engineering pause into a
scientific result.
"""
from __future__ import annotations

from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError

from .contracts import _created_at, canonical_json_bytes
from .kernel_contracts import PLANNING_CAPABILITY_ID
from .research_cycle import CONTINUATION_ACTIONS, CYCLE_ACTIONS
from .skill_contracts import canonical_sha256
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate


DIRECTION_SCHEMA = "edara.agent-direction/v1"
DIRECTION_CONTROL_SCHEMA = "edara.agent-direction-control/v2"
DIRECTION_CONTROL_V1_SCHEMA = "edara.agent-direction-control/v1"
RESEARCH_REQUEST_SCHEMA = "edara.agent-research-request/v1"
RESEARCH_REQUEST_RESULT_SCHEMA = "edara.agent-research-request-result/v1"
RESEARCH_REQUEST_PARENT_RETURN_SCHEMA = "edara.agent-research-request-parent-return/v1"
RESEARCH_REQUEST_CAPABILITY = "agent.research.request"
TASK_RESULT_SCHEMA = "edara.agent-task-result/v1"

CONTROL_KINDS = frozenset({
    "reconsider_direction", "close_direction", "switch_direction", "finish_exploration",
})
SUCCESSOR_CONTROL_KINDS = frozenset({
    "reconsider_direction", "close_direction", "switch_direction",
})
DIRECTION_STATUSES = frozenset({"active", "closed", "switched", "finished"})
REQUEST_KINDS = frozenset({"information_need", "evidence_need", "research_revision"})
REQUEST_STATUSES = frozenset({
    "materials_available", "candidates_only", "no_suitable_material",
    "source_unavailable", "recovery_exhausted", "cancelled", "superseded",
})
SAFETY_BLOCKERS = frozenset({
    "unknown_send", "not_authorized", "budget_insufficient", "state_integrity",
})


def _exact(value: object, fields: set[str], name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise StateStoreError(f"{name} fields differ.")
    return value


def _text(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise StateStoreError(f"{name} is invalid.")
    return value


def _sha(value: object, name: str, *, nullable: bool = False) -> str | None:
    if nullable and value is None:
        return None
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise StateStoreError(f"{name} is invalid.")
    return value


def _refs(value: object, name: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise StateStoreError(f"{name} must be a list.")
    result = []
    seen = set()
    for item in value:
        ref = ObjectRef.parse(item)
        if ref.sha256 in seen:
            raise StateStoreError(f"{name} contains duplicates.")
        seen.add(ref.sha256)
        result.append(ref.as_dict())
    return result


def _state(value: object, name: str) -> dict[str, object]:
    return StateRef.parse(value).as_dict()


def _optional_ref(value: object, name: str) -> dict[str, object] | None:
    if value is None:
        return None
    return ObjectRef.parse(value).as_dict()


def _parent_ref(value: object, name: str) -> object:
    # Objective references predate this contract and are strings in existing
    # tasks; accepting an ObjectRef keeps the binding useful for future task
    # roots without weakening content identity.
    if isinstance(value, str) and value.strip():
        return value
    return ObjectRef.parse(value).as_dict()


def validate_direction(value: object) -> dict[str, object]:
    fields = {"schema_version", "direction_id", "parent_objective_ref", "parent_direction_ref",
              "active_revision_ref", "source_state_ref", "status", "disposition_reason",
              "evidence_and_feedback_refs", "reusable_material_refs", "next_control_request_ref",
              "created_at"}
    payload = _exact(value, fields, "Direction")
    if payload["schema_version"] != DIRECTION_SCHEMA:
        raise StateStoreError("Direction schema is unsupported.")
    _text(payload["direction_id"], "Direction ID")
    _parent_ref(payload["parent_objective_ref"], "Direction objective")
    parent = payload["parent_direction_ref"]
    if parent is not None:
        _text(parent, "Direction parent")
    _optional_ref(payload["active_revision_ref"], "Direction revision")
    _state(payload["source_state_ref"], "Direction source state")
    if payload["status"] not in DIRECTION_STATUSES:
        raise StateStoreError("Direction status is invalid.")
    _text(payload["disposition_reason"], "Direction disposition", allow_empty=True)
    evidence = _refs(payload["evidence_and_feedback_refs"], "Direction evidence")
    reusable = _refs(payload["reusable_material_refs"], "Direction reusable material")
    next_ref = _optional_ref(payload["next_control_request_ref"], "Direction next request")
    _created_at(payload["created_at"], "Direction creation time")
    normalized = {"schema_version": DIRECTION_SCHEMA, "direction_id": payload["direction_id"],
                  "parent_objective_ref": payload["parent_objective_ref"] if isinstance(payload["parent_objective_ref"], str) else ObjectRef.parse(payload["parent_objective_ref"]).as_dict(),
                  "parent_direction_ref": parent, "active_revision_ref": None if payload["active_revision_ref"] is None else ObjectRef.parse(payload["active_revision_ref"]).as_dict(),
                  "source_state_ref": StateRef.parse(payload["source_state_ref"]).as_dict(), "status": payload["status"],
                  "disposition_reason": payload["disposition_reason"], "evidence_and_feedback_refs": evidence,
                  "reusable_material_refs": reusable, "next_control_request_ref": next_ref,
                  "created_at": payload["created_at"]}
    expected = "direction-" + canonical_sha256({k: v for k, v in normalized.items() if k != "direction_id"})
    if normalized["direction_id"] != expected and not normalized["direction_id"].startswith("direction-"):
        raise StateStoreError("Direction identity is invalid.")
    return normalized


def build_direction(*, parent_objective_ref: object, source_state_ref: Mapping[str, object],
                    created_at: str, parent_direction_ref: str | None = None,
                    active_revision_ref: Mapping[str, object] | None = None,
                    status: str = "active", disposition_reason: str = "",
                    evidence_and_feedback_refs: Sequence[Mapping[str, object]] = (),
                    reusable_material_refs: Sequence[Mapping[str, object]] = (),
                    next_control_request_ref: Mapping[str, object] | None = None,
                    direction_id: str | None = None) -> dict[str, object]:
    body = {"schema_version": DIRECTION_SCHEMA, "parent_objective_ref": parent_objective_ref,
            "parent_direction_ref": parent_direction_ref, "active_revision_ref": active_revision_ref,
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(), "status": status,
            "disposition_reason": disposition_reason,
            "evidence_and_feedback_refs": list(evidence_and_feedback_refs),
            "reusable_material_refs": list(reusable_material_refs),
            "next_control_request_ref": next_control_request_ref, "created_at": _created_at(created_at, "Direction creation time")}
    body["direction_id"] = direction_id or ("direction-" + canonical_sha256(body))
    return validate_direction(body)


def validate_direction_control(value: object) -> dict[str, object]:
    fields = {"schema_version", "control_id", "control_kind", "direction_id", "source_state_ref",
              "disposition_reason", "evidence_and_feedback_refs", "reusable_material_refs",
              "next_control_request_ref", "new_direction_id", "task_result", "created_at"}
    payload = _exact(value, fields, "Direction control")
    schema = payload["schema_version"]
    if schema not in {DIRECTION_CONTROL_SCHEMA, DIRECTION_CONTROL_V1_SCHEMA} or payload["control_kind"] not in CONTROL_KINDS:
        raise StateStoreError("Direction control kind or schema is invalid.")
    _text(payload["control_id"], "Direction control ID")
    _text(payload["direction_id"], "Direction control direction")
    _state(payload["source_state_ref"], "Direction control source")
    _text(payload["disposition_reason"], "Direction control reason")
    evidence = _refs(payload["evidence_and_feedback_refs"], "Direction control evidence")
    reusable = _refs(payload["reusable_material_refs"], "Direction control reusable")
    next_ref = _optional_ref(payload["next_control_request_ref"], "Direction control next request")
    new_id = payload["new_direction_id"]
    if new_id is not None:
        _text(new_id, "Direction control new direction")
    result = payload["task_result"]
    if schema == DIRECTION_CONTROL_V1_SCHEMA:
        if result is not None:
            result = validate_legacy_task_result(result)
    elif payload["control_kind"] == "finish_exploration":
        if result is None:
            raise StateStoreError("finish_exploration requires an explicit task result.")
        result = validate_task_result(result)
    elif result is not None:
        raise StateStoreError("A continuing direction control cannot claim a task result.")
    _created_at(payload["created_at"], "Direction control creation time")
    normalized = dict(payload, schema_version=schema,
                      source_state_ref=StateRef.parse(payload["source_state_ref"]).as_dict(),
                      evidence_and_feedback_refs=evidence, reusable_material_refs=reusable,
                      next_control_request_ref=next_ref, task_result=result)
    expected = "direction-control-" + canonical_sha256({k: v for k, v in normalized.items() if k != "control_id"})
    if normalized["control_id"] != expected:
        raise StateStoreError("Direction control identity is not content-derived.")
    return normalized


def validate_legacy_task_result(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != {"outcome", "reason_code"}:
        raise StateStoreError("Legacy task control result is invalid.")
    return {"outcome": _text(value["outcome"], "Task result outcome"),
            "reason_code": _text(value["reason_code"], "Task result reason")}


def validate_task_result(value: object) -> dict[str, object]:
    fields = {"outcome", "reason_code", "summary", "limitations", "preserved_refs"}
    payload = _exact(value, fields, "Task result")
    limitations = _text_list(payload["limitations"], "Task result limitations")
    preserved = _refs(payload["preserved_refs"], "Task result preserved refs")
    return {
        "outcome": _text(payload["outcome"], "Task result outcome"),
        "reason_code": _text(payload["reason_code"], "Task result reason"),
        "summary": _text(payload["summary"], "Task result summary"),
        "limitations": limitations,
        "preserved_refs": preserved,
    }


def build_task_result(*, outcome: str, reason_code: str, summary: str,
                      limitations: Sequence[str] = (),
                      preserved_refs: Sequence[Mapping[str, object]] = ()) -> dict[str, object]:
    return validate_task_result({
        "outcome": outcome,
        "reason_code": reason_code,
        "summary": summary,
        "limitations": list(limitations),
        "preserved_refs": list(preserved_refs),
    })


def validate_task_result_record(value: object) -> dict[str, object]:
    fields = {"schema_version", "task_result_id", "turn_id", "direction_id",
              "source_state_ref", "task_result", "created_at"}
    payload = _exact(value, fields, "Task result record")
    if payload["schema_version"] != TASK_RESULT_SCHEMA:
        raise StateStoreError("Task result record schema is unsupported.")
    for key in ("task_result_id", "turn_id", "direction_id"):
        _text(payload[key], "Task result record " + key)
    _state(payload["source_state_ref"], "Task result record source state")
    result = validate_task_result(payload["task_result"])
    _created_at(payload["created_at"], "Task result creation time")
    normalized = dict(payload, source_state_ref=StateRef.parse(payload["source_state_ref"]).as_dict(),
                      task_result=result)
    expected = "task-result-" + canonical_sha256({k: v for k, v in normalized.items()
                                                  if k != "task_result_id"})
    if normalized["task_result_id"] != expected:
        raise StateStoreError("Task result record identity differs.")
    return normalized


def build_task_result_record(*, turn_id: str, direction_id: str,
                             source_state_ref: Mapping[str, object],
                             task_result: Mapping[str, object], created_at: str) -> dict[str, object]:
    body = {
        "schema_version": TASK_RESULT_SCHEMA,
        "turn_id": turn_id,
        "direction_id": direction_id,
        "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
        "task_result": validate_task_result(task_result),
        "created_at": _created_at(created_at, "Task result creation time"),
    }
    body["task_result_id"] = "task-result-" + canonical_sha256(body)
    return validate_task_result_record(body)


def build_direction_control(*, control_kind: str, direction: Mapping[str, object],
                            source_state_ref: Mapping[str, object], created_at: str,
                            disposition_reason: str | None = None,
                            evidence_and_feedback_refs: Sequence[Mapping[str, object]] = (),
                            reusable_material_refs: Sequence[Mapping[str, object]] = (),
                            next_control_request_ref: Mapping[str, object] | None = None,
                            new_direction_id: str | None = None,
                            task_result: Mapping[str, object] | None = None,
                            schema_version: str = DIRECTION_CONTROL_SCHEMA) -> dict[str, object]:
    if control_kind not in CONTROL_KINDS:
        raise StateStoreError("Unknown direction control kind.")
    body = {
        "schema_version": schema_version,
        "control_kind": control_kind,
        "direction_id": validate_direction(direction)["direction_id"],
        "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
        "disposition_reason": disposition_reason or control_kind,
        "evidence_and_feedback_refs": list(evidence_and_feedback_refs),
        "reusable_material_refs": list(reusable_material_refs),
        "next_control_request_ref": None if next_control_request_ref is None
        else ObjectRef.parse(next_control_request_ref).as_dict(),
        "new_direction_id": new_direction_id,
        "task_result": None if task_result is None else dict(task_result),
        "created_at": _created_at(created_at, "Direction control creation time"),
    }
    body["control_id"] = "direction-control-" + canonical_sha256(body)
    return validate_direction_control(body)


def validate_research_request(value: object) -> dict[str, object]:
    fields = {"schema_version", "request_id", "request_kind", "source_state_ref", "parent_task_id", "direction_id",
              "target_artifact_kind", "target_artifact_sha256", "question", "purpose", "existing_material_refs",
              "completion_conditions", "budget_scope", "evidence_gap_sha256", "created_at"}
    payload = _exact(value, fields, "Research request")
    if payload["schema_version"] != RESEARCH_REQUEST_SCHEMA or payload["request_kind"] not in REQUEST_KINDS:
        raise StateStoreError("Research request schema or kind is invalid.")
    _text(payload["request_id"], "Research request ID"); _text(payload["parent_task_id"], "Research parent task")
    _text(payload["direction_id"], "Research direction ID")
    _state(payload["source_state_ref"], "Research request source state")
    for key in ("target_artifact_kind", "question", "purpose"):
        if payload[key] is not None: _text(payload[key], "Research request " + key)
    _sha(payload["target_artifact_sha256"], "Research target digest", nullable=True)
    materials = _sha_list(payload["existing_material_refs"], "Research material refs")
    conditions = _text_list(payload["completion_conditions"], "Research completion conditions")
    scope = payload["budget_scope"]
    if not isinstance(scope, Mapping) or not scope or any(not isinstance(k, str) for k in scope):
        raise StateStoreError("Research request budget scope is invalid.")
    gap = _sha(payload["evidence_gap_sha256"], "Research evidence gap", nullable=True)
    _created_at(payload["created_at"], "Research request creation time")
    normalized = dict(payload, source_state_ref=StateRef.parse(payload["source_state_ref"]).as_dict(),
                      existing_material_refs=materials, completion_conditions=conditions, evidence_gap_sha256=gap)
    expected = "request-" + canonical_sha256({k: v for k, v in normalized.items() if k != "request_id"})
    if normalized["request_id"] != expected: raise StateStoreError("Research request identity differs.")
    return normalized


def _sha_list(value: object, name: str) -> list[str]:
    if not isinstance(value, list): raise StateStoreError(name + " must be a list.")
    result = [_sha(item, name) for item in value]
    if len(result) != len(set(result)): raise StateStoreError(name + " contains duplicates.")
    return result


def _text_list(value: object, name: str) -> list[str]:
    if not isinstance(value, list): raise StateStoreError(name + " must be a list.")
    return [_text(item, name) for item in value]


def build_research_request(*, request_kind: str, source_state_ref: Mapping[str, object], parent_task_id: str,
                           direction_id: str, question: str, purpose: str, completion_conditions: Sequence[str],
                           budget_scope: Mapping[str, object], created_at: str,
                           target_artifact_kind: str | None = None, target_artifact_sha256: str | None = None,
                           existing_material_refs: Sequence[str] = (), evidence_gap_sha256: str | None = None) -> dict[str, object]:
    body = {"schema_version": RESEARCH_REQUEST_SCHEMA, "request_kind": request_kind,
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(), "parent_task_id": parent_task_id,
            "direction_id": direction_id, "target_artifact_kind": target_artifact_kind,
            "target_artifact_sha256": target_artifact_sha256, "question": question, "purpose": purpose,
            "existing_material_refs": list(existing_material_refs), "completion_conditions": list(completion_conditions),
            "budget_scope": dict(budget_scope), "evidence_gap_sha256": evidence_gap_sha256,
            "created_at": _created_at(created_at, "Research request creation time")}
    body["request_id"] = "request-" + canonical_sha256(body)
    return validate_research_request(body)


def validate_research_request_result(value: object) -> dict[str, object]:
    fields = {"schema_version", "result_id", "request_id", "source_state_ref", "parent_task_id", "direction_id",
              "status", "material_refs", "candidate_refs", "evidence_refs", "reason_code", "created_at"}
    payload = _exact(value, fields, "Research request result")
    if payload["schema_version"] != RESEARCH_REQUEST_RESULT_SCHEMA or payload["status"] not in REQUEST_STATUSES:
        raise StateStoreError("Research request result status is invalid.")
    for key in ("result_id", "request_id", "parent_task_id", "direction_id", "reason_code"):
        _text(payload[key], "Research result " + key)
    _state(payload["source_state_ref"], "Research result source state")
    for key in ("material_refs", "candidate_refs", "evidence_refs"):
        _sha_list(payload[key], "Research result " + key)
    _created_at(payload["created_at"], "Research result creation time")
    normalized = dict(payload, source_state_ref=StateRef.parse(payload["source_state_ref"]).as_dict(),
                      material_refs=_sha_list(payload["material_refs"], "Research result material refs"),
                      candidate_refs=_sha_list(payload["candidate_refs"], "Research result candidate refs"),
                      evidence_refs=_sha_list(payload["evidence_refs"], "Research result evidence refs"))
    expected = "request-result-" + canonical_sha256({k: v for k, v in normalized.items() if k != "result_id"})
    if normalized["result_id"] != expected: raise StateStoreError("Research result identity differs.")
    return normalized


def validate_research_request_parent_return(value: object) -> dict[str, object]:
    fields = {"schema_version", "return_id", "request_id", "parent_task_id", "direction_id",
              "source_state_ref", "result_ref", "result_status", "decision_required",
              "auto_close_evidence_gap", "auto_rerun_parent"}
    payload = _exact(value, fields, "Research request parent return")
    if payload["schema_version"] != RESEARCH_REQUEST_PARENT_RETURN_SCHEMA:
        raise StateStoreError("Research parent return schema is invalid.")
    for key in ("return_id", "request_id", "parent_task_id", "direction_id", "result_ref", "result_status"):
        _text(payload[key], "Research parent return " + key)
    _state(payload["source_state_ref"], "Research parent return source state")
    for key in ("decision_required", "auto_close_evidence_gap", "auto_rerun_parent"):
        if type(payload[key]) is not bool:
            raise StateStoreError("Research parent return flags are invalid.")
    normalized = dict(payload, source_state_ref=StateRef.parse(payload["source_state_ref"]).as_dict())
    expected = "request-parent-return-" + canonical_sha256({k: v for k, v in normalized.items() if k != "return_id"})
    if normalized["return_id"] != expected:
        raise StateStoreError("Research parent return identity differs.")
    return normalized


def build_research_request_result(*, request: Mapping[str, object], source_state_ref: Mapping[str, object],
                                  status: str, created_at: str, material_refs: Sequence[str] = (),
                                  candidate_refs: Sequence[str] = (), evidence_refs: Sequence[str] = (),
                                  reason_code: str = "", source_bound_evidence: bool = False) -> dict[str, object]:
    req = validate_research_request(request)
    body = {"schema_version": RESEARCH_REQUEST_RESULT_SCHEMA, "request_id": req["request_id"],
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(), "parent_task_id": req["parent_task_id"],
            "direction_id": req["direction_id"], "status": status, "material_refs": list(material_refs),
            "candidate_refs": list(candidate_refs), "evidence_refs": list(evidence_refs), "reason_code": reason_code,
            "created_at": _created_at(created_at, "Research result creation time")}
    body["result_id"] = "request-result-" + canonical_sha256(body)
    return validate_research_request_result(body)


def validate_request_result_for_request(request: Mapping[str, object], result: Mapping[str, object], *,
                                        source_bound_evidence: bool = False) -> dict[str, object]:
    req = validate_research_request(request)
    parsed = validate_research_request_result(result)
    request_state = StateRef.parse(req["source_state_ref"])
    result_state = StateRef.parse(parsed["source_state_ref"])
    if (parsed["request_id"] != req["request_id"]
            or parsed["parent_task_id"] != req["parent_task_id"]
            or parsed["direction_id"] != req["direction_id"]
            or result_state.run_id != request_state.run_id
            or result_state.sequence < request_state.sequence):
        raise StateStoreError("Research result crosses request, task or direction scope.")
    return parsed


def request_binding_inputs(request: Mapping[str, object]) -> dict[str, str]:
    """The only free-standing input allowed at a Skill boundary."""
    parsed = validate_research_request(request)
    # Skill inputs bind the actual immutable request object, not the logical
    # request identifier (which also contains the schema envelope).
    return {"research_request_sha256": canonical_sha256(parsed)}


def read_research_request(view, request_id: str) -> dict[str, object]:
    ref = view.reference("research_requests", request_id)
    if ref is None:
        raise StateStoreError("Research request is outside the fixed parent view.")
    return validate_research_request(view.read_object(ref))


def read_research_request_result(view, result_id: str) -> dict[str, object]:
    ref = view.reference("research_request_results", result_id)
    if ref is None:
        raise StateStoreError("Research request result is outside the fixed parent view.")
    return validate_research_request_result(view.read_object(ref))


def research_request_parent_return(request: Mapping[str, object], result: Mapping[str, object], *,
                                   source_bound_evidence: bool = False) -> dict[str, object]:
    """Reduce a result into a parent-decision opportunity without closing science."""
    parsed = validate_request_result_for_request(
        request, result, source_bound_evidence=source_bound_evidence
    )
    body = {"schema_version": RESEARCH_REQUEST_PARENT_RETURN_SCHEMA,
            "request_id": validate_research_request(request)["request_id"],
            "parent_task_id": parsed["parent_task_id"], "direction_id": parsed["direction_id"],
            "source_state_ref": parsed["source_state_ref"],
            "result_status": parsed["status"], "result_ref": parsed["result_id"],
            "decision_required": True, "auto_close_evidence_gap": False,
            "auto_rerun_parent": False}
    return validate_research_request_parent_return(body | {
        "return_id": "request-parent-return-" + canonical_sha256(body)
    })


class ResearchRequestLifecycle:
    """Small adapter around the existing retrieval Skills.

    It deliberately does not execute a provider or invent a second scheduler:
    callers persist the request, pass the hash to the registered Skill, then
    reduce the Skill's source-bound output into a request result.
    """

    def candidate(self, **kwargs) -> dict[str, object]:
        return build_research_request(**kwargs)

    def persist(self, store, request: Mapping[str, object], *, plan_node_id: str | None = None) -> CommitBatch:
        return research_request_batch(store, request, plan_node_id=plan_node_id)

    def complete(self, store, request: Mapping[str, object], result: Mapping[str, object], *,
                 plan_node_id: str | None = None, source_bound_evidence: bool = False) -> CommitBatch:
        """Commit result and parent return through the same request batch."""
        parsed = validate_request_result_for_request(
            request, result, source_bound_evidence=source_bound_evidence
        )
        return research_request_batch(store, request, result=parsed, plan_node_id=plan_node_id,
                                      source_bound_evidence=source_bound_evidence)

    def bind(self, request: Mapping[str, object]) -> dict[str, str]:
        return request_binding_inputs(request)

    def reduce(self, request: Mapping[str, object], result: Mapping[str, object], *,
               source_bound_evidence: bool = False) -> dict[str, object]:
        parsed = validate_request_result_for_request(request, result,
                                                      source_bound_evidence=source_bound_evidence)
        return research_request_parent_return(request, parsed,
                                              source_bound_evidence=source_bound_evidence)


def research_request_batch(store, request: Mapping[str, object], *, result: Mapping[str, object] | None = None,
                           plan_node_id: str | None = None,
                           parent_return: Mapping[str, object] | None = None,
                           source_bound_evidence: bool = False) -> CommitBatch:
    """Persist a request, its node binding, result and parent return atomically."""
    request = validate_research_request(request)
    request_state = StateRef.parse(request["source_state_ref"])
    current = store.view()
    if request_state.run_id != store.run_id or request_state.sequence > current.state_ref.sequence:
        raise StateStoreError("Research request StateRef is outside the current run or future view.")
    store.view(request_state)
    ref = store.put_object("research_artifact", request)
    updates = [StateUpdate("research_requests", request["request_id"], ref)]
    audits = [ref]
    if plan_node_id is not None:
        if not isinstance(plan_node_id, str) or not plan_node_id:
            raise StateStoreError("Research request plan node identity is invalid.")
        updates.append(StateUpdate("research_request_bindings", plan_node_id, ref))
    if result is not None:
        result = validate_request_result_for_request(
            request, result, source_bound_evidence=source_bound_evidence
        )
        _validate_result_evidence(view=current, request=request, result=result)
        result_state = StateRef.parse(result["source_state_ref"])
        if result_state.run_id != store.run_id or result_state.sequence > current.state_ref.sequence:
            raise StateStoreError("Research result StateRef is outside the current run or future view.")
        store.view(result_state)
        result_ref = store.put_object("research_artifact", result)
        updates.append(StateUpdate("research_request_results", result["result_id"], result_ref))
        audits.append(result_ref)
        parent_return = (research_request_parent_return(
            request, result, source_bound_evidence=source_bound_evidence
        ) if parent_return is None else validate_research_request_parent_return(parent_return))
    if parent_return is not None:
        if result is None:
            raise StateStoreError("A parent return requires a committed research result.")
        if (parent_return.get("request_id") != request["request_id"]
                or parent_return.get("parent_task_id") != request["parent_task_id"]
                or parent_return.get("direction_id") != request["direction_id"]
                or parent_return.get("result_ref") != result["result_id"]
                or parent_return.get("result_status") != result["status"]
                or parent_return.get("source_state_ref") != result["source_state_ref"]):
            raise StateStoreError("Research parent return crosses request scope.")
        return_ref = store.put_object("research_artifact", dict(parent_return))
        updates.append(StateUpdate("research_request_parent_returns", request["request_id"], return_ref))
        audits.append(return_ref)
    return CommitBatch(tuple(updates), audit_refs=tuple(audits), reason="research_request")


def _validate_result_evidence(*, view, request: Mapping[str, object], result: Mapping[str, object]) -> None:
    if request["request_kind"] != "evidence_need" or not result["evidence_refs"]:
        return
    active = {ref.sha256 for _, ref in view.references("evidence")}
    if not set(result["evidence_refs"]) <= active:
        raise StateStoreError("Evidence need requires committed source-bound Evidence records.")


def research_request_for_node(view, plan_node_id: str) -> dict[str, object] | None:
    """Read the request explicitly bound to a plan node in the fixed view."""
    ref = view.reference("research_request_bindings", plan_node_id)
    if ref is None:
        return None
    request = validate_research_request(view.read_object(ref))
    if request["source_state_ref"]["run_id"] != view.state_ref.run_id:
        raise StateStoreError("Research request belongs to another run.")
    if request["source_state_ref"]["sequence"] > view.state_ref.sequence:
        raise StateStoreError("Research request is from a future StateRef.")
    view.changed_keys(StateRef.parse(request["source_state_ref"]), ())
    expected = canonical_sha256(request)
    return request | {"request_sha256": expected}


def research_request_for_lineage(view, plan_node_id: str) -> dict[str, object] | None:
    """Find the request binding on the selected plan node's dependency lineage."""
    from .plan_state import read_plan

    plan = read_plan(view)
    if plan is None:
        return None
    nodes = {node["node_id"]: node for node in plan["nodes"]}
    pending = [plan_node_id]
    seen = set()
    found = []
    while pending:
        node_id = pending.pop()
        if node_id in seen or node_id not in nodes:
            continue
        seen.add(node_id)
        request = research_request_for_node(view, node_id)
        if request is not None:
            found.append(request)
        pending.extend(nodes[node_id]["dependencies"])
    from .policy_evidence_need import modern
    recent = [r for r in found if modern(r)]
    return (max(recent, key=lambda r:r['source_state_ref']['sequence']) if recent
            else found[0] if found else None)


def prepare_research_request_result_updates(
    store,
    *,
    plan_node_id: str,
    capability_id: str,
    result: Mapping[str, object],
    created_at: str,
    output_refs=(),
) -> tuple[StateUpdate, ...]:
    """Reduce one completed or failed child execution back to its parent request."""
    from .plan_state import read_plan
    from .research_evidence_skills import (
        EVIDENCE_COVERAGE_CAPABILITY,
        EVIDENCE_GRAPH_CAPABILITY,
        EVIDENCE_RELATION_CAPABILITY,
        EVIDENCE_STATEMENT_CAPABILITY,
        FULLTEXT_ACQUIRE_CAPABILITY,
        QUERY_PLAN_CAPABILITY,
        SCREEN_CAPABILITY,
        SEARCH_CAPABILITY,
        SHORTLIST_VERIFY_CAPABILITY,
    )

    view = store.view(staged_refs=output_refs)
    request = research_request_for_lineage(view, plan_node_id)
    if request is None or view.reference("research_request_parent_returns", request["request_id"]) is not None:
        return ()
    request = {key: value for key, value in request.items() if key != "request_sha256"}
    from .policy_evidence_need import modern, terminal_result
    if modern(request):
        from .policy_evidence_need import result_records
        return tuple(StateUpdate(collection, key, store.put_object('research_artifact', value))
            for (collection,key),value in result_records(view,node_id=plan_node_id,
                capability=capability_id,result=result,output_refs=output_refs).items())
    if capability_id == QUERY_PLAN_CAPABILITY:
        return ()
    status = str(result.get("status"))
    outputs = result.get("outputs", {})
    if status != "completed":
        final_status = "recovery_exhausted" if result.get("failure_class") in {
            "harness_failure", "plan_error"
        } else "source_unavailable"
        reason_code = str(result.get("reason_code") or final_status)
        material_refs: Sequence[str] = ()
        candidate_refs: Sequence[str] = ()
        evidence_refs: Sequence[str] = ()
    elif capability_id == 'research.topic.frame' and request['request_kind'] == 'research_revision':
        final_status, reason_code = 'materials_available', 'successor_scope_material_generated'
        material_refs = (outputs['scope_sha256'],)
        candidate_refs = evidence_refs = ()
    elif capability_id in {SEARCH_CAPABILITY, SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY}:
        candidates = int(outputs.get("candidate_count", 0))
        final_status = "candidates_only" if candidates else "no_suitable_material"
        reason_code = "candidate_material" if candidates else "no_suitable_material"
        material_refs = ()
        candidate_refs = tuple(
            str(value) for value in outputs.values()
            if isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value)
        )
        evidence_refs = ()
    elif capability_id == FULLTEXT_ACQUIRE_CAPABILITY:
        if int(outputs.get("acquired_count", 0)) > 0:
            return ()
        final_status, reason_code = "no_suitable_material", "no_fulltext_material"
        material_refs = candidate_refs = evidence_refs = ()
    elif capability_id in {
        EVIDENCE_STATEMENT_CAPABILITY,
        EVIDENCE_RELATION_CAPABILITY,
        EVIDENCE_GRAPH_CAPABILITY,
        EVIDENCE_COVERAGE_CAPABILITY,
    }:
        evidence_refs = tuple(sorted(ref.sha256 for _, ref in view.references("evidence")))
        if request["request_kind"] == "evidence_need" and not evidence_refs:
            return ()
        final_status = "materials_available" if evidence_refs else "candidates_only"
        reason_code = "source_bound_evidence_available" if evidence_refs else "candidate_material"
        material_refs = evidence_refs
        candidate_refs = ()
    else:
        return ()
    result_record = build_research_request_result(
        request=request,
        source_state_ref=view.state_ref.as_dict(),
        status=final_status,
        created_at=created_at,
        material_refs=material_refs,
        candidate_refs=candidate_refs,
        evidence_refs=evidence_refs,
        reason_code=reason_code,
    )
    result_ref = store.put_object("research_artifact", result_record)
    parent = research_request_parent_return(request, result_record)
    parent_ref = store.put_object("research_artifact", parent)
    return (
        StateUpdate("research_request_results", result_record["result_id"], result_ref),
        StateUpdate("research_request_parent_returns", request["request_id"], parent_ref),
    )


def research_request_entrypoint(entrypoint: str, *, request_kind: str,
                                source_state_ref: Mapping[str, object], parent_task_id: str,
                                direction_id: str, question: str, purpose: str,
                                completion_conditions: Sequence[str], budget_scope: Mapping[str, object],
                                created_at: str, target_artifact_kind: str | None = None,
                                target_artifact_sha256: str | None = None,
                                existing_material_refs: Sequence[str] = (),
                                evidence_gap_sha256: str | None = None) -> dict[str, object]:
    """Common request constructor for Proposal, analysis and paper stages."""
    if entrypoint not in {"proposal", "experiment_analysis", "paper"}:
        raise StateStoreError("Unknown research request entrypoint.")
    request = build_research_request(request_kind=request_kind, source_state_ref=source_state_ref,
        parent_task_id=parent_task_id, direction_id=direction_id, question=question, purpose=purpose,
        completion_conditions=completion_conditions, budget_scope=budget_scope, created_at=created_at,
        target_artifact_kind=target_artifact_kind, target_artifact_sha256=target_artifact_sha256,
        existing_material_refs=existing_material_refs, evidence_gap_sha256=evidence_gap_sha256)
    return request


def diagnose_actions(candidates: Sequence[Mapping[str, object]], *, blockers: Sequence[str] = (),
                     excluded: Sequence[Mapping[str, object]] = (),
                     route_exhausted: bool = False) -> dict[str, object]:
    """Return deterministic exclusion reasons for a candidate menu."""
    allowed = {"capability_not_assembled", "capability_gap", "not_authorized", "missing_input", "incompatible_dependency",
               "duplicate_or_exhausted", "waiting_subtask", "waiting_external_condition", "budget_insufficient",
               "unknown_send", "state_integrity", "route_not_covered"}
    declared = {
        blocker
        for candidate in (*candidates, *excluded)
        for blocker in candidate.get("_safety_blockers", ())
        if blocker in SAFETY_BLOCKERS
    }
    diagnostics = []
    for candidate in (*candidates, *excluded):
        reason = candidate.get("excluded_reason")
        if reason is not None and reason not in allowed:
            reason = "route_not_covered"
        diagnostics.append({"candidate_id": str(candidate.get("action_id", candidate.get("capability_id", "unknown"))),
                            "excluded_reason": reason, "eligible": reason is None})
    safety = sorted({item for item in blockers if item in SAFETY_BLOCKERS} | declared)
    return {"schema_version": "edara.agent-action-diagnosis/v1", "candidates": diagnostics,
            "route_exhausted": bool(route_exhausted), "safety_blockers": safety,
            "safe_to_offer_direction_control": bool(route_exhausted and not safety),
            "pause_required": bool(safety)}


def with_safety_blockers(diagnostics: Mapping[str, object] | None,
                         blockers: Sequence[str]) -> dict[str, object]:
    result = dict(diagnostics or {})
    existing = {
        item for item in result.get("safety_blockers", ())
        if item in SAFETY_BLOCKERS
    }
    safety = sorted(existing | {item for item in blockers if item in SAFETY_BLOCKERS})
    result["safety_blockers"] = safety
    result["safe_to_offer_direction_control"] = bool(
        result.get("route_exhausted", False) and not safety
    )
    result["pause_required"] = bool(safety)
    return result


def execution_safety_blockers(view, *, actions: Sequence[Mapping[str, object]] = (),
                              registry=None) -> list[str]:
    """Project existing durable safety facts into the task-control menu."""
    blockers: set[str] = set()
    try:
        from .model_recovery import active_calls
        if any(call["phase"] == "dispatched" for _, call in active_calls(view)):
            blockers.add("unknown_send")
    except StateStoreError:
        blockers.add("state_integrity")
    try:
        for _, ref in view.references("network_operations"):
            row = view.read_object(ref)
            if row.get("phase") != "prepared":
                continue
            call = view.get("model_calls", row.get("invocation_id", ""))
            recovery = view.get("connection_recovery", row.get("invocation_id", ""))
            if not (recovery is not None and call is not None and call.get("phase") == "prepared"):
                blockers.add("unknown_send")
    except (AttributeError, StateStoreError):
        blockers.add("state_integrity")

    try:
        from .run_control import remaining_budget
        remaining = remaining_budget(view)
        if remaining["steps"] == 0:
            blockers.add("budget_insufficient")
        if any(action.get("action_type") == "task_control" for action in actions) and remaining["model_calls"] == 0:
            blockers.add("budget_insufficient")
    except StateStoreError:
        blockers.add("state_integrity")

    try:
        from .task_state import read_task_root
        root = read_task_root(view)
        if callable(registry):
            resolve = registry
        else:
            resolve = getattr(registry, "resolve", None)
        actionable = 0
        authorized = 0
        for action in actions:
            if action.get("action_type") not in {"execute_skill", "propose_plan_delta"}:
                continue
            capability = action.get("capability_id")
            if not isinstance(capability, str):
                continue
            actionable += 1
            from .preparation_authority import capabilities
            allowed = capability in capabilities(view)
            if resolve is None or capability not in getattr(registry, "_skills", {}):
                if allowed or capability.startswith("agent.control."):
                    authorized += 1
                continue
            try:
                skill = resolve(capability)
            except Exception:
                continue
            if allowed and all(root["permission_ceiling"].get(permission) is True
                               for permission in skill.skill_spec["required_permissions"]):
                authorized += 1
        if actionable and authorized == 0:
            blockers.add("not_authorized")
    except StateStoreError:
        blockers.add("state_integrity")

    try:
        rows = [validate_direction(view.read_object(ref))
                for _, ref in view.references("directions")]
        if len([row for row in rows if row["status"] == "active"]) > 1:
            blockers.add("state_integrity")
    except StateStoreError:
        blockers.add("state_integrity")
    return sorted(blockers)


def control_action(*, control_kind: str, plan_node_id: str, description: str = "",
                   outcome: str | None = None, reason_code: str | None = None,
                   summary: str | None = None, limitations: Sequence[str] = (),
                   preserved_refs: Sequence[Mapping[str, object]] = (),
                   cycle_action: str | None = None, next_objective: str | None = None,
                   cycle_reason: str | None = None,
                   cycle_parent_result_review_sha256: str | None = None,
                   cycle_completion_conditions: Sequence[str] = ()) -> dict[str, object]:
    if control_kind not in CONTROL_KINDS: raise StateStoreError("Unknown direction control kind.")
    body = {"action_type": "task_control", "capability_id": "agent.control." + control_kind,
            "plan_node_id": plan_node_id, "control_kind": control_kind,
            "description": description or "Apply the selected task-level direction control."}
    if outcome is not None:
        body["outcome"] = outcome
    if reason_code is not None:
        body["reason_code"] = reason_code
    if summary is not None:
        body["summary"] = summary
    if limitations:
        body["limitations"] = list(limitations)
    if preserved_refs:
        body["preserved_refs"] = [ObjectRef.parse(ref).as_dict() for ref in preserved_refs]
    if cycle_action is not None:
        if cycle_action not in CYCLE_ACTIONS:
            raise StateStoreError("Unknown research cycle action.")
        conditions = list(cycle_completion_conditions)
        if cycle_action in CONTINUATION_ACTIONS and not conditions:
            conditions = [f"Complete the bounded follow-up: {next_objective}"]
        body.update(
            cycle_action=cycle_action,
            next_objective=next_objective,
            cycle_reason=cycle_reason or description,
            cycle_parent_result_review_sha256=cycle_parent_result_review_sha256,
            cycle_preserved_prefix=[],
            cycle_invalidated_suffix=[],
            cycle_completion_conditions=conditions,
        )
    body["action_id"] = "control-action-" + canonical_sha256(body)
    return body


def research_request_action(
    *,
    plan_node_id: str,
    request_kind: str = "information_need",
    question: str,
    purpose: str,
    description: str = "",
    cycle_action: str | None = None,
    next_objective: str | None = None,
    cycle_reason: str | None = None,
    cycle_parent_result_review_sha256: str | None = None,
    cycle_completion_conditions: Sequence[str] = (),
) -> dict[str, object]:
    if request_kind not in REQUEST_KINDS:
        raise StateStoreError("Research request kind is invalid.")
    body = {
        "action_type": "research_request",
        "capability_id": RESEARCH_REQUEST_CAPABILITY,
        "plan_node_id": plan_node_id,
        "request_kind": request_kind,
        "question": _text(question, "Research request question"),
        "purpose": _text(purpose, "Research request purpose"),
        "description": description or "Create one bounded information request and execute it through the existing research chain.",
    }
    if cycle_action is not None:
        conditions = list(cycle_completion_conditions)
        if cycle_action in CONTINUATION_ACTIONS and not conditions:
            conditions = [f"Complete the bounded follow-up: {next_objective}"]
        body.update(
            cycle_action=cycle_action,
            next_objective=next_objective,
            cycle_reason=cycle_reason or description,
            cycle_parent_result_review_sha256=cycle_parent_result_review_sha256,
            cycle_preserved_prefix=[],
            cycle_invalidated_suffix=[],
            cycle_completion_conditions=conditions,
        )
    body["action_id"] = "research-request-action-" + canonical_sha256(body)
    return body


def derive_research_request(view, turn, *, created_at):
    from .task_state import read_task_root
    direction = active_direction(view)
    if direction is None:
        raise StateStoreError("Research requests require one active direction.")
    selected = turn["selected_action"]
    root = read_task_root(view)
    from .policy_evidence_need import request_parameters
    need = request_parameters(view, turn)
    return build_research_request(
        request_kind=str(selected["request_kind"]),
        source_state_ref=view.state_ref.as_dict(),
        parent_task_id=root["task_id"],
        direction_id=direction["direction_id"],
        question=need.get("question", str(selected["question"])),
        purpose=need.get("purpose", str(selected["purpose"])),
        completion_conditions=need.get("completion_conditions", ["The parent receives a result derived from committed retrieval or Evidence outputs."]),
        budget_scope=need.get("budget_scope", {"scope": "request", "direction_id": direction["direction_id"]}),
        target_artifact_kind=need.get("target_artifact_kind"),
        target_artifact_sha256=need.get("target_artifact_sha256"),
        existing_material_refs=sorted(
            ref.sha256 for _, ref in view.references("research_artifacts")
            if ref.object_schema == "edara.research-artifact-collection/v1"
        ),
        created_at=created_at,
    )


def prepare_research_request_batch(store, *, turn: Mapping[str, object], created_at: str) -> CommitBatch:
    """Commit a request, its query-plan node and the selected control outcome."""
    from .plan_state import prepare_plan_updates, read_plan
    from .research_capability_routing import research_node
    from .research_evidence_skills import ATOM_FOCUS_CAPABILITY, QUERY_PLAN_CAPABILITY, TOPIC_FRAME_CAPABILITY
    from .run_control import control_batch
    from .task_state import read_task_root

    view = store.view()
    from .policy_evidence_need import request_parameters
    need = request_parameters(view, turn)
    selected = turn["selected_action"]
    request = derive_research_request(view, turn, created_at=created_at)
    plan = read_plan(view)
    if plan is None:
        raise StateStoreError("Research request requires an initialized plan.")
    node_id = selected.get("plan_node_id")
    nodes = {str(node["node_id"]): node for node in plan["nodes"]}
    if not isinstance(node_id, str) or node_id not in nodes:
        raise StateStoreError("Research request lacks a resolvable plan node.")
    # A request is a continuation of an existing discovery route.  Refuse a
    # free-floating Proposal node: without a discovery node or request lineage
    # there is no durable parent to receive the eventual result.
    from .discovery_planning import CAPABILITIES as DISCOVERY_CAPABILITIES
    discovery_capabilities = set(DISCOVERY_CAPABILITIES) | {TOPIC_FRAME_CAPABILITY}
    discovery_node = nodes[node_id].get("capability_id") in discovery_capabilities
    request_lineage = research_request_for_lineage(view, node_id)
    if not discovery_node and request_lineage is None and not need:
        raise StateStoreError("Research request lacks a resolvable discovery node or request lineage.")
    verified = {
        node["capability_id"]: node["node_id"]
        for node in plan["nodes"]
        if node["state"] == "verified"
    }
    dependency = (
        verified.get(ATOM_FOCUS_CAPABILITY)
        or verified.get(TOPIC_FRAME_CAPABILITY)
        or verified.get(QUERY_PLAN_CAPABILITY)
        or next(
            (
                node["node_id"]
                for node in sorted(plan["nodes"], key=lambda item: item["node_id"])
                if node["state"] == "ready"
            ),
            None,
        )
    )
    if dependency is None:
        raise StateStoreError("Research request lacks a verified research context.")
    node = research_node(
        QUERY_PLAN_CAPABILITY,
        [dependency],
        {"research_request_sha256": canonical_sha256(request)},
        state="ready",
    )
    node["node_id"] = ("node-policy-supplement-" if need else "node-research-request-") + canonical_sha256({
        "request_id": request["request_id"],
        "dependency": dependency,
    })
    request_batch = research_request_batch(store, request, plan_node_id=node["node_id"])
    plan_updates = prepare_plan_updates(
        store,
        expected_head=view.state_ref,
        plan_id=plan["plan_id"],
        nodes=[*plan["nodes"], node],
        created_at=created_at,
    )
    control = control_batch(
        store,
        status="running",
        reason_code="research_request_selected",
        created_at=created_at,
        turn_id=turn["turn_id"],
    )
    return CommitBatch(
        (*request_batch.updates, *plan_updates, *control.updates),
        audit_refs=(*request_batch.audit_refs, *control.audit_refs),
        reason="research_request",
    )


def active_direction(view):
    """Return the one active direction, failing closed on ambiguous state."""
    rows = []
    for _, ref in view.references("directions"):
        item = validate_direction(view.read_object(ref))
        if item["status"] == "active":
            rows.append(item)
    if len(rows) > 1:
        raise StateStoreError("A task may have only one active direction.")
    return rows[0] if rows else None


def direction_control_options(view, *, plan_node_id: str, route_exhausted: bool = True) -> list[dict[str, object]]:
    """Offer controls only after deterministic routing has exhausted science."""
    direction = active_direction(view)
    if direction is None or not route_exhausted or execution_safety_blockers(view):
        return []
    descriptions = {
        "reconsider_direction": "Reconsider the active direction using its preserved evidence and feedback.",
        "close_direction": "Close the active direction and preserve all historical materials.",
        "switch_direction": "Switch to a replacement direction under the same task budget.",
        "finish_exploration": "Finish exploration with an explicit task-level result.",
    }
    actions = [control_action(control_kind=kind, plan_node_id=plan_node_id, description=descriptions[kind])
               for kind in sorted(CONTROL_KINDS)]
    from .experiment_commitment import enabled
    if enabled(view):
        from .direction_feedback import SCHEMA
        actions = [dict(action, direction_assessment_schema=SCHEMA) for action in actions]
        for action in actions:
            action['action_id'] = 'control-action-' + canonical_sha256({k:v for k,v in action.items() if k != 'action_id'})
    return actions


def _next_planning_request(view, *, direction_id: str, control_kind: str, created_at: str,
                           existing_material_refs: Sequence[str] = ()) -> dict[str, object]:
    from .task_state import read_task_root
    root = read_task_root(view)
    return build_research_request(
        request_kind="research_revision",
        source_state_ref=view.state_ref.as_dict(),
        parent_task_id=root["task_id"],
        direction_id=direction_id,
        question=root["objective"],
        purpose=f"Plan the next task-level research step after {control_kind}.",
        completion_conditions=["A successor plan is selected and bound to the active research direction."],
        budget_scope={"scope": "task", "direction_id": direction_id},
        existing_material_refs=list(existing_material_refs),
        created_at=created_at,
    )


def planning_node_for_request(request: Mapping[str, object]) -> dict[str, object]:
    parsed = validate_research_request(request)
    node_id = "node-agent-plan-extend-" + canonical_sha256({
        "capability_id": PLANNING_CAPABILITY_ID,
        "request_id": parsed["request_id"],
    })
    return {
        "node_id": node_id,
        "capability_id": PLANNING_CAPABILITY_ID,
        "dependencies": [],
        "state": "ready",
        "compatibility_stage_hint": None,
        "legacy_step_id": None,
    }


def _preserved_refs(view, direction: Mapping[str, object]) -> list[dict[str, object]]:
    refs = [
        *direction["evidence_and_feedback_refs"],
        *direction["reusable_material_refs"],
    ]
    direction_ref = view.reference("directions", direction["direction_id"])
    if direction_ref is not None:
        refs.append(direction_ref.as_dict())
    for node_id, ref in view.references("plan_nodes"):
        node = view.read_object(ref)["node"]
        if node["state"] in {"failed", "verified"}:
            refs.append(ref.as_dict())
    unique = {}
    for ref in refs:
        parsed = ObjectRef.parse(ref)
        unique[parsed.sha256] = parsed.as_dict()
    return [unique[key] for key in sorted(unique)]


def direction_retired_nodes(plan, *, retire_verified):
    """Retire failed dependents only when their prerequisites are being retired."""
    states = {'ready', 'pending'} | ({'verified'} if retire_verified else set())
    retired = {node['node_id'] for node in plan['nodes'] if node['state'] in states}
    while True:
        dependent = {node['node_id'] for node in plan['nodes'] if node['state'] == 'failed'
                     and set(node['dependencies']) & retired}
        if dependent <= retired:
            return retired
        retired |= dependent


def prepare_direction_control_batch(
    store,
    *,
    turn_id: str,
    current_direction: Mapping[str, object],
    control_kind: str,
    reason_code: str,
    created_at: str,
    summary: str = "",
    limitations: Sequence[str] = (),
    preserved_refs: Sequence[Mapping[str, object]] | None = None,
    outcome: str = "exploration_finished",
) -> CommitBatch:
    """Build one atomic direction decision and its native continuation."""
    from .plan_state import prepare_plan_updates, read_plan

    if control_kind not in CONTROL_KINDS:
        raise StateStoreError("Unknown direction control kind.")
    direction = validate_direction(current_direction)
    view = store.view()
    if direction["status"] != "active":
        raise StateStoreError("Direction control requires the active direction.")
    turn = view.get('turn_decisions', turn_id)
    from .direction_feedback import record_for_turn
    feedback = record_for_turn(view, turn) if turn is not None else None
    if feedback is not None:
        feedback_ref = view.reference('turn_decisions', turn_id).as_dict()
        refs = {ObjectRef.parse(ref).sha256: ref for ref in direction['evidence_and_feedback_refs']}
        refs[feedback_ref['sha256']] = feedback_ref
        evidence = feedback['scientific_evidence']
        if evidence is not None:
            for key in ('review_sha256', 'execution_card_sha256'):
                ref = view.reference('research_artifacts', evidence[key])
                refs[ref.sha256] = ref.as_dict()
        direction = dict(direction, evidence_and_feedback_refs=[refs[key] for key in sorted(refs)])
    replacement = None
    request = None
    request_ref = None
    planning_node_id = None
    plan_updates: tuple[StateUpdate, ...] = ()
    task_result_record = None

    if control_kind in SUCCESSOR_CONTROL_KINDS:
        successor_direction_id = direction["direction_id"]
        if control_kind == "switch_direction":
            replacement = build_direction(
                parent_objective_ref=direction["parent_objective_ref"],
                parent_direction_ref=direction["direction_id"],
                source_state_ref=view.state_ref.as_dict(),
                created_at=created_at,
                disposition_reason="replacement_direction",
                evidence_and_feedback_refs=direction["evidence_and_feedback_refs"],
                reusable_material_refs=direction["reusable_material_refs"],
            )
            successor_direction_id = replacement["direction_id"]
        existing_material_refs = sorted(
            ObjectRef.parse(ref).sha256 for ref in [*direction["reusable_material_refs"], *direction["evidence_and_feedback_refs"]]
        )
        request = _next_planning_request(
            view,
            direction_id=successor_direction_id,
            control_kind=control_kind,
            created_at=created_at,
            existing_material_refs=existing_material_refs,
        )
        request_ref = store.put_object("research_artifact", request)
        planning_node = planning_node_for_request(request)
        planning_node_id = str(planning_node["node_id"])
        plan = read_plan(view)
        if plan is None:
            raise StateStoreError("Direction control requires an initialized research plan.")
        from .experiment_commitment import enabled
        retired = direction_retired_nodes(plan, retire_verified=enabled(view))
        nodes = []
        for node in plan["nodes"]:
            if node['node_id'] in retired:
                nodes.append(node | {"state": "superseded"})
            else:
                nodes.append(dict(node))
        nodes.append(planning_node)
        plan_updates = prepare_plan_updates(
            store,
            expected_head=view.state_ref,
            plan_id=plan["plan_id"],
            nodes=nodes,
            created_at=created_at,
        )
        direction = build_direction(
            parent_objective_ref=direction["parent_objective_ref"],
            parent_direction_ref=direction["parent_direction_ref"],
            active_revision_ref=None,
            source_state_ref=view.state_ref.as_dict(),
            created_at=created_at,
            status={
                "reconsider_direction": "active",
                "close_direction": "closed",
                "switch_direction": "switched",
            }[control_kind],
            disposition_reason=control_kind,
            evidence_and_feedback_refs=direction["evidence_and_feedback_refs"],
            reusable_material_refs=direction["reusable_material_refs"],
            next_control_request_ref=request_ref.as_dict(),
            direction_id=direction["direction_id"],
        )
        if replacement is not None:
            replacement = build_direction(
                parent_objective_ref=replacement["parent_objective_ref"],
                parent_direction_ref=replacement["parent_direction_ref"],
                source_state_ref=replacement["source_state_ref"],
                created_at=replacement["created_at"],
                status=replacement["status"],
                disposition_reason=replacement["disposition_reason"],
                evidence_and_feedback_refs=replacement["evidence_and_feedback_refs"],
                reusable_material_refs=replacement["reusable_material_refs"],
                next_control_request_ref=request_ref.as_dict(),
                direction_id=replacement["direction_id"],
            )
    else:
        preserved = (_preserved_refs(view, direction) if preserved_refs is None
                     else [ObjectRef.parse(ref).as_dict() for ref in preserved_refs])
        task_result = build_task_result(
            outcome=outcome,
            reason_code=reason_code,
            summary=summary or "Exploration ended by an explicit task-level decision.",
            limitations=limitations,
            preserved_refs=preserved,
        )
        task_result_record = build_task_result_record(
            turn_id=turn_id,
            direction_id=direction["direction_id"],
            source_state_ref=view.state_ref.as_dict(),
            task_result=task_result,
            created_at=created_at,
        )
        direction = build_direction(
            parent_objective_ref=direction["parent_objective_ref"],
            parent_direction_ref=direction["parent_direction_ref"],
            active_revision_ref=None,
            source_state_ref=view.state_ref.as_dict(),
            created_at=created_at,
            status="finished",
            disposition_reason=control_kind,
            evidence_and_feedback_refs=direction["evidence_and_feedback_refs"],
            reusable_material_refs=direction["reusable_material_refs"],
            direction_id=direction["direction_id"],
        )

    control = build_direction_control(
        control_kind=control_kind,
        direction=direction,
        source_state_ref=view.state_ref.as_dict(),
        created_at=created_at,
        disposition_reason=control_kind,
        evidence_and_feedback_refs=direction["evidence_and_feedback_refs"],
        reusable_material_refs=direction["reusable_material_refs"],
        next_control_request_ref=None if request_ref is None else request_ref.as_dict(),
        new_direction_id=None if replacement is None else replacement["direction_id"],
        task_result=None if task_result_record is None else task_result_record["task_result"],
    )
    status = "completed" if control_kind == "finish_exploration" else "running"
    return direction_control_batch(
        store,
        turn_id=turn_id,
        direction=direction,
        control=control,
        status=status,
        reason_code="direction_control_" + control_kind,
        created_at=created_at,
        replacement_direction=replacement,
        request=request,
        planning_node_id=planning_node_id,
        plan_updates=plan_updates,
        task_result_record=task_result_record,
    )


def direction_control_batch(store, *, turn_id: str, direction: Mapping[str, object], control: Mapping[str, object],
                            status: str, reason_code: str, created_at: str,
                            replacement_direction: Mapping[str, object] | None = None,
                            request: Mapping[str, object] | None = None,
                            planning_node_id: str | None = None,
                            plan_updates: Sequence[StateUpdate] = (),
                            task_result_record: Mapping[str, object] | None = None) -> CommitBatch:
    """Build one atomic batch for a direction decision and native run control."""
    from .run_control import control_batch
    dref = store.put_object("research_artifact", validate_direction(direction))
    cref = store.put_object("research_artifact", validate_direction_control(control))
    parsed_control = validate_direction_control(control)
    if parsed_control["schema_version"] != DIRECTION_CONTROL_SCHEMA:
        raise StateStoreError("Direction control v1 is read-only.")
    if parsed_control["control_kind"] in SUCCESSOR_CONTROL_KINDS:
        if request is None or planning_node_id is None:
            raise StateStoreError("A continuing direction control requires its next planning request.")
    elif request is not None or planning_node_id is not None or plan_updates:
        raise StateStoreError("finish_exploration cannot schedule successor research.")
    if parsed_control["control_kind"] == "finish_exploration":
        if task_result_record is None:
            raise StateStoreError("finish_exploration requires a durable task result.")
    elif task_result_record is not None:
        raise StateStoreError("A continuing direction control cannot claim a task result.")
    base = control_batch(store, status=status, reason_code=reason_code, created_at=created_at, turn_id=turn_id)
    updates = (*base.updates, StateUpdate("directions", direction["direction_id"], dref),
               StateUpdate("direction_controls", control["control_id"], cref))
    audits = [*base.audit_refs, dref, cref]
    if request is not None:
        parsed_request = validate_research_request(request)
        expected_planning_node = planning_node_for_request(parsed_request)["node_id"]
        if planning_node_id != expected_planning_node:
            raise StateStoreError("Direction control binds the wrong planning continuation.")
        request_ref = store.put_object("research_artifact", parsed_request)
        if parsed_control["next_control_request_ref"] != request_ref.as_dict():
            raise StateStoreError("Direction control does not bind its next planning request.")
        updates = (*updates, StateUpdate("research_requests", parsed_request["request_id"], request_ref),
                   StateUpdate("research_request_bindings", planning_node_id, request_ref))
        audits.append(request_ref)
    if plan_updates:
        updates = (*updates, *plan_updates)
        audits.extend(update.value for update in plan_updates)
    if replacement_direction is not None:
        replacement = validate_direction(replacement_direction)
        if replacement["status"] != "active" or replacement["parent_direction_ref"] != direction["direction_id"]:
            raise StateStoreError("Replacement direction must inherit the closed direction.")
        replacement_ref = store.put_object("research_artifact", replacement)
        updates = (*updates, StateUpdate("directions", replacement["direction_id"], replacement_ref))
        audits.append(replacement_ref)
    if task_result_record is not None:
        result = validate_task_result_record(task_result_record)
        if (result["turn_id"] != turn_id or result["direction_id"] != direction["direction_id"]
                or result["source_state_ref"] != parsed_control["source_state_ref"]):
            raise StateStoreError("Task result does not bind its direction control.")
        result_ref = store.put_object("research_artifact", result)
        updates = (*updates, StateUpdate("task_results", turn_id, result_ref))
        audits.append(result_ref)
    batch = CommitBatch(updates, audit_refs=tuple(audits), reason="direction_control")
    from .evidence_state import prepare_evidence_updates
    return CommitBatch((*updates, *prepare_evidence_updates(store, batch)),
                       audit_refs=batch.audit_refs, reason=batch.reason)


def read_task_result(view, turn_id: str) -> dict[str, object] | None:
    ref = view.reference("task_results", turn_id)
    if ref is None:
        return None
    return validate_task_result_record(view.read_object(ref))["task_result"]


DIRECTION_CODECS = (
    ObjectCodec("research_artifact", DIRECTION_SCHEMA, validate_direction, "artifact_json"),
    ObjectCodec("research_artifact", DIRECTION_CONTROL_SCHEMA, validate_direction_control, "artifact_json"),
    ObjectCodec("research_artifact", DIRECTION_CONTROL_V1_SCHEMA, validate_direction_control, "artifact_json"),
    ObjectCodec("research_artifact", RESEARCH_REQUEST_SCHEMA, validate_research_request, "artifact_json"),
    ObjectCodec("research_artifact", RESEARCH_REQUEST_RESULT_SCHEMA, validate_research_request_result, "artifact_json"),
    ObjectCodec("research_artifact", RESEARCH_REQUEST_PARENT_RETURN_SCHEMA, validate_research_request_parent_return, "artifact_json"),
    ObjectCodec("research_artifact", TASK_RESULT_SCHEMA, validate_task_result_record, "artifact_json"),
)
