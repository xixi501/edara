"""Append-only interpretation of v3 conclusion conditions, never fulfillment.

The saved audit is not sampled again. Only the old empty conclusion-target
contract is evolved; original requests, raw responses, errors and costs remain.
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
from .audit import V4_COMPILER as COMPILER, V3_COMPILER, build_audit_packet, compile_audit
from .conclusions import proposed_report
from .models import PolicyDecision

PROCESSOR = "conclusion-audit-obligation-recovery/v1"


def _invalid(message):
    return FrameworkError("conclusion_recovery_invalid", message)


def _origin(conn, operation_id):
    from .model import audit_system

    operations = OperationService(conn)
    operation = operations.get(operation_id)
    call = row(conn, "SELECT kind FROM calls WHERE call_id=?", (operation_id,))
    if not operation or not call or call["kind"] != "policy_audit":
        raise _invalid("Recovery requires the original Policy audit operation")
    receipt = operations.saved_result(operation_id)
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (receipt["origin_job_id"],))
    try:
        frozen = json.loads(job["payload"])
        decision = PolicyDecision.model_validate(frozen["decision"]).model_dump(mode="json")
        observation = frozen["observation"]
        step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (frozen["step_id"],))
        run = row(conn, "SELECT * FROM policy_runs WHERE policy_run_id=?", (frozen["policy_run_id"],))
        packet = json.loads(operation["request"]["user"])
        bound = (job["kind"] == job["phase"] == "policy_audit" and step and run
                 and step["audit_job_id"] == job["job_id"] and step["policy_run_id"] == run["policy_run_id"]
                 and job["execution_id"] == run["execution_id"] == receipt["origin_execution_id"]
                 and json.loads(step["decision_json"]) == decision and decision["action"] == "conclude"
                 and packet["protocol"] == V3_COMPILER
                 and frozen.get("audit_protocol", observation.get("audit_protocol", V3_COMPILER)) == V3_COMPILER)
    except (KeyError, TypeError, ValueError) as error:
        raise _invalid("Original audit job, decision and frozen packet are incomplete") from error
    if not bound:
        raise _invalid("Original audit does not belong to this v3 conclusion decision")
    expected = build_audit_packet(decision, observation, protocol=V3_COMPILER)
    operations.saved_result(operation_id, request={"system": audit_system(V3_COMPILER),
        "user": json.dumps(expected, ensure_ascii=False, sort_keys=True)})
    rules = packet["reference_rules"]
    if rules["output_targets"] or rules["carried_targets"]:
        raise _invalid("Only the old empty conclusion-target contract is eligible")
    contract = contract_for_call("policy_audit", operation["request"]["user"])
    saved_contract = operation["request"].get("output_contract")
    if saved_contract and OutputContract.model_validate(saved_contract) != contract:
        raise _invalid("The original frozen output contract differs from its audit packet")
    # Validate every old field with its original schema. The only changed schema
    # locations are the two arrays whose old contract prohibited any condition.
    relaxed = deepcopy(packet["output_schema"])
    condition = deepcopy(relaxed["$defs"]["OutputCondition"])
    condition["required"] = ["text", "target_ref", "deadline"]
    for field in ("output_requirements", "carried_limits"):
        if relaxed["properties"][field].get("items") is not False:
            raise _invalid("The original condition array was not forbidden by the v3 contract")
        relaxed["properties"][field]["items"] = deepcopy(condition)
    check = OutputContract(role=contract.role, schema=relaxed,
        semantic_validator=PROCESSOR, metadata_echoes=dict(contract.metadata_echoes), representation_rules=())
    decoded = decode_output(receipt["result"], check)
    payload = decoded["payload"]
    if not (payload.get("output_requirements") or payload.get("carried_limits")):
        raise _invalid("There are no original conclusion conditions to preserve")
    try:
        decode_output(receipt["result"], contract)
    except OutputIssue:
        pass
    else:
        raise _invalid("The original contract did not reject these conditions")
    errors = rows(conn, "SELECT processing_id,processor_version,error_code,error FROM execution_processing "
        "WHERE operation_id=? AND raw_id=? AND status='invalid' AND processor_version IN (?,?) ORDER BY processing_id",
        (operation_id, receipt["raw_id"], processor(contract), "output-semantic/" + V3_COMPILER))
    if not errors:
        raise _invalid("Recovery requires the immutable original contract failure")
    audit = compile_audit(payload, decision, observation, protocol=COMPILER)
    identity = "process-" + digest([operation_id, receipt["raw_id"], PROCESSOR])[:32]
    proof = {"version": PROCESSOR, "source_protocol": V3_COMPILER,
        "source_packet_sha256": digest(packet), "raw_id": receipt["raw_id"], "raw_hash": receipt["raw_hash"],
        "request_hash": receipt["request_hash"], "origin_job_id": job["job_id"], "origin_step_id": step["step_id"],
        "report_hash": digest(proposed_report(decision)), "processing_id": identity, "metadata": decoded["metadata"]}
    audit = audit.model_copy(update={"compilation": {**audit.compilation,
        "raw_sha256": digest(receipt["result"]), "conclusion_recovery": proof}})
    if any(item.get("verification") is not None for item in (*audit.output_requirements, *audit.carried_limits)):
        raise _invalid("An old audit cannot acquire a new fulfillment judgment")
    result = {"audit": audit.model_dump(mode="json"), "source_job_id": job["job_id"],
        "request_hash": receipt["request_hash"], "raw_hash": receipt["raw_hash"], "original_error": errors}
    return {"receipt": receipt, "proof": proof, "result": result, "audit": audit,
            "decision": decision, "observation": observation}


def _saved(conn, origin):
    proof = origin["proof"]
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (proof["processing_id"],))
    if saved and (saved["processor_version"] != PROCESSOR or saved["status"] != "valid"
                  or saved["operation_id"] != origin["receipt"]["operation_id"] or saved["raw_id"] != proof["raw_id"]
                  or saved["error_code"] != "conclusion_target_contract_evolved"
                  or saved["error"] != canonical(origin["result"]["original_error"])
                  or not strict_equal(json.loads(saved["result_json"]), origin["result"])):
        raise _invalid("Saved conclusion interpretation differs from the original audit")
    if saved:
        operation_id = origin["receipt"]["operation_id"]
        request = {"operation_id": operation_id, "raw_id": proof["raw_id"],
                   "request_hash": proof["request_hash"], "processing_id": proof["processing_id"]}
        command = RuntimeService(conn)._command("conclusion-audit-recovery:" + operation_id, request)
        if not strict_equal(command, _preview(origin, True)):
            raise _invalid("The interpretation lacks its explicit recovery command")
    return saved


def _preview(origin, saved):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "status": "ready",
        "conclusion_ready": False,
        "audit": origin["result"]["audit"], "original_error": origin["result"]["original_error"],
        "existing_processing": bool(saved), "model_calls_required_for_recovery": 0,
        "allowed_actions": [] if saved else ["apply_local_recovery"]}


def preview_recovery(conn, operation_id):
    """Pure read: preserve the original conditions as unverified report obligations."""
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def _consumer(conn, job_id, origin):
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    payload = json.loads((job or {}).get("payload") or "{}")
    if (not job or job["kind"] != "policy_audit" or job["phase"] != "policy_audit"
            or not strict_equal(payload.get("decision"), origin["decision"])
            or not strict_equal(payload.get("observation"), origin["observation"])):
        raise _invalid("The recovery consumer must retain the exact original decision and observation")


def _reconciliation_consumer(conn, job_id, origin):
    """Local publication authority only; never used to verify an audit source."""
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    if not job or job["kind"] != "operation_reconciliation":
        return False
    payload = json.loads(job.get("payload") or "{}")
    hashes = [payload[key] for key in ("request_hash", "expected_request_hash") if key in payload]
    if (job["phase"] != "execution_recovery" or payload.get("operation_id") != origin["receipt"]["operation_id"]
            or not hashes or any(value != origin["proof"]["request_hash"] for value in hashes)
            or payload.get("evidence") != {"kind": "saved_raw", "raw_id": origin["proof"]["raw_id"]}):
        raise _invalid("Local recovery must bind the exact original operation, request hash and saved raw")
    return True


def apply_recovery(conn, operation_id, *, job_id):
    """Explicit, fenced interpretation; never alter a Policy job or step status."""
    with transaction(conn):
        origin = _origin(conn, operation_id)
        if not _reconciliation_consumer(conn, job_id, origin):
            _consumer(conn, job_id, origin)
        context = require_job(conn, job_id, publish=True)
        saved = _saved(conn, origin)
        proof = origin["proof"]
        request = {"operation_id": operation_id, "raw_id": proof["raw_id"],
                   "request_hash": proof["request_hash"], "processing_id": proof["processing_id"]}
        runtime = RuntimeService(conn)
        key = "conclusion-audit-recovery:" + operation_id
        previous = runtime._command(key, request)
        OperationService(conn).process_saved(operation_id, job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (
                proof["processing_id"], operation_id, proof["raw_id"], PROCESSOR, "valid", canonical(origin["result"]),
                "conclusion_target_contract_evolved", canonical(origin["result"]["original_error"]), now()))
        result = _preview(origin, True)
        if previous is None:
            runtime._receipt(key, request, "conclusion_audit_recovery", context["execution_id"], result)
        elif not strict_equal(previous, result):
            raise _invalid("The saved conclusion recovery command differs from its interpretation")
        return result


def verified_audit(conn, operation_id, *, decision, observation, job_id=None):
    """Return only a persisted, reverified interpretation; absence grants nothing."""
    if not has_table(conn, "execution_processing") or not row(conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?", (operation_id, PROCESSOR)):
        return None
    origin = _origin(conn, operation_id)
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else decision
    # PolicyLoop passes the frozen protocol beside its stored observation.
    supplied = dict(observation)
    frozen = dict(origin["observation"])
    protocols = [item.pop("audit_protocol", V3_COMPILER) for item in (supplied, frozen)]
    if (any(item != V3_COMPILER for item in protocols) or not strict_equal(value, origin["decision"])
            or not strict_equal(supplied, frozen)):
        raise _invalid("The caller supplied a different decision or observation")
    if job_id is not None:
        _consumer(conn, job_id, origin)
        OperationService(conn).verify_receipt(operation_id, job_id)
    if not _saved(conn, origin):
        raise _invalid("The saved interpretation has no matching original raw identity")
    return origin["audit"]
