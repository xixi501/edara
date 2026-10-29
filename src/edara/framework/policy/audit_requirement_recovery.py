"""Preserve original author-output obligations through the v5 delivery gap.

This is a versioned interpretation of a captured audit, never a new opinion,
field deletion, deadline substitution, or declaration of fulfillment.
"""
from __future__ import annotations

import json
from copy import deepcopy

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.operations import OperationService
from ..execution.output import processor
from ..execution.output_catalog import contract_for_call
from ..execution.output_contract import OutputContract, OutputIssue, decode_output, strict_equal
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from .models import PolicyDecision

PROCESSOR = "artifact-audit-delivery-recovery/v1"
TARGET_PROTOCOL = "semantic-policy-audit/v6"


def _invalid(message):
    return FrameworkError("audit_requirement_recovery_invalid", message)


def _origin(conn, operation_id):
    from .audit import V5_COMPILER, build_audit_packet, compile_audit
    from .action_contract import artifact_delivery_binding
    from .model import audit_system

    operations = OperationService(conn)
    op = operations.get(operation_id)
    call = row(conn, "SELECT kind FROM calls WHERE call_id=?", (operation_id,))
    if not op or not call or call["kind"] != "policy_audit":
        raise _invalid("Original independent audit operation required")
    captured = operations.captured_response(operation_id)
    if captured["finish_reason"] != "stop":
        raise _invalid("Delivery interpretation requires a complete, nontruncated response")
    receipt = operations.saved_result(operation_id)
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (receipt["origin_job_id"],))
    try:
        frozen = json.loads(job["payload"])
        decision = PolicyDecision.model_validate(frozen["decision"]).model_dump(mode="json")
        observation = frozen["observation"]
        step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (frozen["step_id"],))
        run = row(conn, "SELECT * FROM policy_runs WHERE policy_run_id=?", (frozen["policy_run_id"],))
        packet = json.loads(op["request"]["user"])
        bound = (job["kind"] == job["phase"] == "policy_audit" and step and run
                 and step["audit_job_id"] == job["job_id"] and step["policy_run_id"] == run["policy_run_id"]
                 and job["execution_id"] == run["execution_id"] == receipt["origin_execution_id"]
                 and strict_equal(json.loads(step["decision_json"]), decision)
                 and decision["action"] == "author_artifact" and decision["artifact_kind"] in {"idea", "method", "proposal"}
                 and packet["protocol"] == V5_COMPILER
                 and frozen.get("audit_protocol", observation.get("audit_protocol")) == V5_COMPILER)
    except (KeyError, TypeError, ValueError) as error:
        raise _invalid("Incomplete original audit binding") from error
    if not bound:
        raise _invalid("Only the original v5 author-output audit can use this interpretation")
    expected = build_audit_packet(decision, observation, protocol=V5_COMPILER)
    operations.saved_result(operation_id, request={"system": audit_system(V5_COMPILER),
                                                  "user": json.dumps(expected, ensure_ascii=False, sort_keys=True)})
    contract = contract_for_call("policy_audit", op["request"]["user"])
    if not op["request"].get("output_contract") or OutputContract.model_validate(op["request"]["output_contract"]) != contract:
        raise _invalid("Frozen output schema differs from its original packet")
    # Extend only the exact author output deadline enum. All original scientific
    # fields, target rules, metadata and other deadlines still validate unchanged.
    relaxed = deepcopy(packet["output_schema"])
    choices = relaxed["properties"]["output_requirements"]["items"].get("oneOf", [])
    targets = [item for item in choices if item.get("properties", {}).get("target_ref", {}).get("const") == "action_output"]
    if len(targets) != 1 or "action_completion" in targets[0]["properties"]["deadline"]["enum"]:
        raise _invalid("The original author-output deadline enum does not have the expected gap")
    targets[0]["properties"]["deadline"]["enum"].append("action_completion")
    check = OutputContract(role=contract.role, schema=relaxed, semantic_validator=PROCESSOR,
                           metadata_echoes=dict(contract.metadata_echoes), representation_rules=contract.representation_rules)
    decoded = decode_output(receipt["result"], check)
    payload = decoded["payload"]
    mappings = []
    for index, item in enumerate(payload.get("output_requirements", [])):
        binding = artifact_delivery_binding(decision, target_ref=item["target_ref"], deadline=item["deadline"])
        if binding:
            mappings.append({"field_path": ["output_requirements", index, "deadline"],
                             "original_deadline": item["deadline"], **binding})
    if not mappings:
        raise _invalid("No original action-completion author-output requirement exists")
    try:
        decode_output(receipt["result"], contract)
    except OutputIssue:
        pass
    else:
        raise _invalid("The original output already conforms to its frozen contract")
    errors = rows(conn, "SELECT processing_id,processor_version,error_code,error FROM execution_processing "
                 "WHERE operation_id=? AND raw_id=? AND status='invalid' AND processor_version=? ORDER BY processing_id",
                 (operation_id, receipt["raw_id"], processor(contract)))
    if not errors:
        raise _invalid("The original immutable schema failure is required")
    audit = compile_audit(payload, decision, observation, protocol=TARGET_PROTOCOL)
    identity = "process-" + digest([operation_id, receipt["raw_id"], PROCESSOR])[:32]
    proof = {"version": PROCESSOR, "source_protocol": V5_COMPILER, "target_protocol": TARGET_PROTOCOL,
             "source_packet_sha256": digest(packet), "raw_id": receipt["raw_id"], "raw_hash": receipt["raw_hash"],
             "request_hash": receipt["request_hash"], "origin_job_id": job["job_id"], "origin_step_id": step["step_id"],
             "processing_id": identity, "delivery_bindings": mappings, "metadata": decoded["metadata"]}
    audit = audit.model_copy(update={"compilation": {**audit.compilation, "raw_sha256": digest(receipt["result"]),
                                                     "artifact_requirement_recovery": proof}})
    result = {"audit": audit.model_dump(mode="json"), "source_job_id": job["job_id"],
              "request_hash": receipt["request_hash"], "raw_hash": receipt["raw_hash"], "original_error": errors}
    return {"receipt": receipt, "proof": proof, "result": result, "audit": audit,
            "decision": decision, "observation": observation}


def _request(origin):
    return {key: origin["proof"][key] for key in ("raw_id", "request_hash", "processing_id")} | {
        "operation_id": origin["receipt"]["operation_id"]}


def _preview(origin, saved):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "status": "ready",
            "recovery_kind": "artifact_delivery_requirements", "audit": origin["result"]["audit"],
            "original_error": origin["result"]["original_error"], "existing_processing": bool(saved),
            "model_calls_required_for_recovery": 0, "scientific_requirements_fulfilled": False,
            "publication_allowed": False, "allowed_actions": [] if saved else ["apply_local_recovery"]}


def _saved(conn, origin):
    proof, operation = origin["proof"], origin["receipt"]["operation_id"]
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (proof["processing_id"],))
    if saved:
        if (saved["operation_id"] != operation or saved["raw_id"] != proof["raw_id"] or saved["processor_version"] != PROCESSOR
                or saved["status"] != "valid" or saved["error_code"] != "artifact_delivery_contract_evolved"
                or saved["error"] != canonical(origin["result"]["original_error"])
                or not strict_equal(json.loads(saved["result_json"]), origin["result"])):
            raise _invalid("Saved interpretation differs from the original audit")
        command = RuntimeService(conn)._command("artifact-audit-recovery:" + operation, _request(origin))
        if not strict_equal(command, _preview(origin, True)):
            raise _invalid("Interpretation lacks its explicit recovery command")
    return saved


def preview_recovery(conn, operation_id):
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def apply_recovery(conn, operation_id, *, job_id):
    # Reuse the existing audit/reconciliation consumer binding and R2 authority.
    from .conclusion_recovery import _consumer, _reconciliation_consumer
    with transaction(conn):
        origin = _origin(conn, operation_id)
        if not _reconciliation_consumer(conn, job_id, origin):
            _consumer(conn, job_id, origin)
        context = require_job(conn, job_id, publish=True)
        saved = _saved(conn, origin)
        OperationService(conn).process_saved(operation_id, job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (
                origin["proof"]["processing_id"], operation_id, origin["proof"]["raw_id"], PROCESSOR,
                "valid", canonical(origin["result"]), "artifact_delivery_contract_evolved",
                canonical(origin["result"]["original_error"]), now()))
            RuntimeService(conn)._receipt("artifact-audit-recovery:" + operation_id, _request(origin),
                "artifact_audit_recovery", context["execution_id"], _preview(origin, True))
        return _preview(origin, True)


def verified_audit(conn, operation_id, *, decision, observation, job_id=None):
    if not has_table(conn, "execution_processing") or not row(conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?", (operation_id, PROCESSOR)):
        return None
    origin = _origin(conn, operation_id)
    supplied, frozen = deepcopy(observation), deepcopy(origin["observation"])
    protocols = [item.pop("audit_protocol", origin["proof"]["source_protocol"]) for item in (supplied, frozen)]
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)
    if (any(p != origin["proof"]["source_protocol"] for p in protocols)
            or not strict_equal(value, origin["decision"]) or not strict_equal(supplied, frozen)):
        raise _invalid("Consumer must retain the exact original decision and observation")
    _saved(conn, origin)
    if job_id:
        from .conclusion_recovery import _consumer
        _consumer(conn, job_id, origin)
        OperationService(conn).verify_receipt(operation_id, job_id)
    return origin["audit"]
