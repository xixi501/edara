"""Explicit, append-only interpretation of a paid correction's inherited echoes.

The original parent/child contracts, failures, slots and charges are immutable.
This proves a payload interpretation, never scientific acceptance.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from .context import require_job
from .operations import OperationService
from .output import processor
from .output_contract import OutputContract, OutputIssue, decode_output, strict_equal
from .service import RuntimeService
from .store import canonical, digest, has_table, now, row, rows, transaction

PROCESSOR = "correction-metadata-recovery/v1"


def _invalid(message):
    return FrameworkError("correction_recovery_invalid", message)


def _origin(conn, child_id):
    from .correction import PROTOCOL, _child_contract, _origin as original, _slot_operations, validate_correction_request
    operations = OperationService(conn)
    child = operations.get(child_id)
    if not child:
        raise _invalid("Original correction operation is missing")
    material = json.loads(child["request"]["user"])
    if material.get("protocol") != PROTOCOL:
        raise _invalid("Only the frozen correction v1 inheritance omission has this interpretation")
    validate_correction_request(conn, child["job_id"], child["request"])
    parent, contract, parent_raw, locked = original(conn, material["origin_operation_id"])
    number = material["correction_number"]
    slot = RuntimeService(conn)._command(f"output-correction:{parent['operation_id']}:{number}", {
        "origin_operation_id": parent["operation_id"], "request_hash": parent["request_hash"],
        "raw_hash": parent["raw"]["raw_hash"], "material": material})
    if not slot or _slot_operations(conn, slot["job_id"]) != [{"operation_id": child_id}]:
        raise _invalid("The correction does not uniquely match its original slot")
    captured = operations.captured_response(child_id)
    if captured["finish_reason"] != "stop":
        raise _invalid("Incomplete or unknown responses cannot be interpreted")
    receipt = operations.saved_result(child_id)
    frozen = OutputContract.model_validate(child["request"]["output_contract"])
    effective = _child_contract(contract, parent["operation_id"], number, protocol=PROTOCOL, inherit=True)
    inherited = set(effective.metadata_echoes) - set(frozen.metadata_echoes)
    if not inherited.intersection(receipt["result"]):
        raise _invalid("This response has no omitted inherited metadata")
    try:
        decode_output(receipt["result"], frozen)
    except OutputIssue:
        pass
    else:
        raise _invalid("The response already conforms to its frozen child contract")
    decoded = decode_output(receipt["result"], effective)
    value = decode_output(decoded["payload"], contract)["payload"]
    if any(not strict_equal(value.get(key), expected) for key, expected in locked.items()):
        raise _invalid("A correction cannot change its original Offer")
    errors = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? "
                  "AND processor_version=? AND status='invalid'", (child_id, receipt["raw_id"], processor(frozen)))
    failed_slot = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?",
                      (parent["operation_id"], f"{PROTOCOL}:{number}"))
    if (not errors or not failed_slot or failed_slot["status"] != "invalid"
            or json.loads(failed_slot["result_json"]).get("correction_operation_id") != child_id):
        raise _invalid("Recovery requires the immutable child failure and original failed slot")
    if row(conn, "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version LIKE ? AND status='valid'",
           (parent["operation_id"], PROTOCOL + ":%")):
        raise _invalid("An accepted correction already owns this logical output")
    identity = "process-" + digest([parent["operation_id"], parent_raw["raw_id"], PROCESSOR])[:32]
    result = {"origin_operation_id": parent["operation_id"], "correction_operation_id": child_id,
              "correction_number": number, "parent_request_hash": parent["request_hash"],
              "parent_raw_hash": parent_raw["raw_hash"], "request_hash": receipt["request_hash"],
              "raw_hash": receipt["raw_hash"], "raw_id": receipt["raw_id"],
              "original_contract_hash": digest(frozen.model_dump(mode="json", by_alias=True)),
              "interpretation_contract_hash": digest(effective.model_dump(mode="json", by_alias=True)),
              "result": value, "metadata": decoded["metadata"], "changes": decoded["changes"],
              "original_errors": [*errors, failed_slot], "scientific_content_equal": False,
              "interpretation_preserves_scientific_payload": True,
              "requires": ["action_audit"] if locked else ["independent_stage_review"]}
    return {"receipt": receipt, "parent": parent, "parent_raw": parent_raw, "proof": {
        "request_hash": receipt["request_hash"], "raw_id": receipt["raw_id"], "processing_id": identity}, "result": result}


def _request(origin):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"]}


def _preview(origin, saved):
    return {**_request(origin), "status": "ready", "recovery_kind": "correction_metadata",
            "origin_operation_id": origin["parent"]["operation_id"], "correction_number": origin["result"]["correction_number"],
            "changes": origin["result"]["changes"], "original_errors": origin["result"]["original_errors"],
            "existing_processing": bool(saved), "model_calls_required_for_recovery": 0,
            "scientific_requirements_fulfilled": False, "publication_allowed": False,
            "allowed_actions": [] if saved else ["apply_local_recovery"]}


def _saved(conn, origin):
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if saved:
        if (saved["operation_id"] != origin["parent"]["operation_id"] or saved["raw_id"] != origin["parent_raw"]["raw_id"]
                or saved["processor_version"] != PROCESSOR or saved["status"] != "valid"
                or saved["error_code"] != "correction_metadata_inheritance"
                or saved["error"] != canonical(origin["result"]["original_errors"])
                or not strict_equal(json.loads(saved["result_json"]), origin["result"])):
            raise _invalid("Saved correction interpretation differs from its original evidence")
        command = RuntimeService(conn)._command("correction-metadata-recovery:" + origin["parent"]["operation_id"], _request(origin))
        if not strict_equal(command, _preview(origin, True)):
            raise _invalid("Correction interpretation lacks its explicit recovery command")
    return saved


def preview_recovery(conn, operation_id):
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def apply_recovery(conn, operation_id, *, job_id):
    from ..policy.conclusion_recovery import _reconciliation_consumer
    with transaction(conn):
        origin = _origin(conn, operation_id)
        if not _reconciliation_consumer(conn, job_id, origin):
            raise _invalid("Use the explicit saved-raw reconciliation command")
        context = require_job(conn, job_id, publish=True)
        saved = _saved(conn, origin)
        OperationService(conn).process_saved(operation_id, job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (
                origin["proof"]["processing_id"], origin["parent"]["operation_id"], origin["parent_raw"]["raw_id"], PROCESSOR,
                "valid", canonical(origin["result"]), "correction_metadata_inheritance",
                canonical(origin["result"]["original_errors"]), now()))
            RuntimeService(conn)._receipt("correction-metadata-recovery:" + origin["parent"]["operation_id"],
                _request(origin), "correction_metadata_recovery", context["execution_id"], _preview(origin, True))
        return _preview(origin, True)


def recovered_original(conn, origin_operation_id, *, job_id=None):
    if not has_table(conn, "execution_processing"):
        return None
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?",
                (origin_operation_id, PROCESSOR))
    if not saved:
        return None
    recorded = json.loads(saved["result_json"])
    origin = _origin(conn, recorded["correction_operation_id"])
    _saved(conn, origin)
    if origin["parent"]["operation_id"] != origin_operation_id:
        raise _invalid("The recovered payload belongs to another original task")
    if job_id:
        OperationService(conn).verify_receipt(origin_operation_id, job_id)
    return {**origin["result"], "operation_id": origin_operation_id,
            "processing_id": origin["proof"]["processing_id"], "semantic_validation_required": True,
            "correction_receipt_id": origin["proof"]["processing_id"]}
