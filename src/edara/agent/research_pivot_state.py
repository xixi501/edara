from __future__ import annotations

from .contracts import _created_at, _identifier
from .plan_state import read_plan
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, digest

PIVOT_SCHEMA = "edara.agent-research-pivot/v2"


def validate_research_pivot(value):
    fields = {"schema_version", "pivot_id", "created_at", "source_state_ref", "trigger_attempt",
              "original_plan", "result_plan", "pivot_kind", "pivot_node_id", "reason_code",
              "invalidated_node_ids", "retained_nodes", "retained_attempts", "status"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != PIVOT_SCHEMA:
        raise StateStoreError("Native research pivot fields differ.")
    _created_at(value["created_at"], "Pivot time")
    StateRef.parse(value["source_state_ref"])
    for field in ("pivot_id", "pivot_node_id", "reason_code"):
        _identifier(value[field], field)
    if value["pivot_kind"] not in {"provider_fault", "zero_results", "screening_revision", "evidence_gap",
            'proposal_local_revision', 'proposal_evidence_gap'} or value["status"] != "routes_available":
        raise StateStoreError("Research pivot must preserve its unresolved route choice.")
    for field, kind in (("trigger_attempt", "action_attempt"), ("original_plan", "plan_header"), ("result_plan", "plan_header")):
        if ObjectRef.parse(value[field]).kind != kind:
            raise StateStoreError("Research pivot reference has another kind.")
    for field, kind in (("retained_nodes", "plan_node"), ("retained_attempts", "action_attempt")):
        if not isinstance(value[field], list) or any(ObjectRef.parse(ref).kind != kind for ref in value[field]):
            raise StateStoreError("Research pivot prefix references differ.")
    invalidated = value["invalidated_node_ids"]
    if (not isinstance(invalidated, list)
            or invalidated != sorted(set(invalidated))
            or (not invalidated and value["pivot_kind"] != "proposal_evidence_gap")):
        raise StateStoreError("Research pivot needs its exact invalidated nodes.")
    for node_id in invalidated:
        _identifier(node_id, "Invalidated node")
    if value["pivot_id"] != "pivot-" + digest({key: item for key, item in value.items() if key != "pivot_id"}):
        raise StateStoreError("Research pivot identity is not content-derived.")
    return value


PIVOT_CODEC = ObjectCodec("pivot_case", PIVOT_SCHEMA, validate_research_pivot, "artifact_json")


def derive_research_pivot(view, *, attempt_ref, attempt, result_plan_ref, nodes, reduction):
    candidate = reduction.pivot_candidate
    if candidate is None:
        raise StateStoreError("Research pivot reduction lacks its cause.")
    prior = {node["node_id"]: node for node in read_plan(view)["nodes"]}
    current = {node["node_id"]: node for node in nodes}
    invalidated = sorted(node_id for node_id, node in current.items()
                         if node["state"] == "invalidated" and prior.get(node_id, {}).get("state") != "invalidated")
    if invalidated != sorted(reduction.invalidation_candidates):
        raise StateStoreError("Research pivot invalidation differs from its coordinator.")
    # A dependent node must not retain authority after losing a prerequisite.
    for node in current.values():
        if node["state"] not in {"invalidated", "superseded"} and set(node["dependencies"]) & set(invalidated):
            raise StateStoreError("Research pivot leaves an active descendant of invalidated work.")
    retained = sorted(node_id for node_id, node in prior.items()
                      if node["state"] == "verified" and current[node_id] == node)
    retained_attempts = []
    for _, ref in view.references("action_attempts"):
        previous = view.read_object(ref)
        if (previous["plan_node_id"] in retained and previous["result"]["state"] == "completed"
                and previous["verifier"]["status"] == "verified"):
            retained_attempts.append(ref.as_dict())
    body = {"schema_version": PIVOT_SCHEMA, "created_at": attempt["created_at"],
        "source_state_ref": view.state_ref.as_dict(), "trigger_attempt": attempt_ref.as_dict(),
        "original_plan": view.reference("plan", "current").as_dict(), "result_plan": result_plan_ref.as_dict(),
        "pivot_kind": candidate["pivot_kind"], "pivot_node_id": candidate["pivot_node_id"],
        "reason_code": candidate["resolution_reason_code"], "invalidated_node_ids": invalidated,
        "retained_nodes": [view.reference("plan_nodes", node_id).as_dict() for node_id in retained],
        "retained_attempts": retained_attempts, "status": "routes_available"}
    return validate_research_pivot(body | {"pivot_id": "pivot-" + digest(body)})
