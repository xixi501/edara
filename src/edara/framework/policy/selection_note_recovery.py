"""Verbatim list-note interpretation of a captured Policy selection; never approval."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.operations import OperationService
from ..execution.output_contract import OutputContract, decode_output
from ..execution.output import processor
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from .action_contract import CONCLUSION_NOTE_ALIASES_V1

PROCESSOR = "policy-list-note-recovery/v1"


def _invalid(message):
    return FrameworkError("selection_note_recovery_invalid", message)


def _origin(conn, operation_id):
    from .offers import offers_from_view, offer_to_decision, OfferSelection
    from .selection_packet import verify_saved_selection
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation:
        raise _invalid("The original selection operation is missing")
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    if contract.role != "policy_selection" or contract.list_note_aliases:
        raise _invalid("This is not a historical selection missing a declared note representation")
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (operation["job_id"],))
    frozen = json.loads((job or {}).get("payload") or "{}")
    step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (frozen.get("step_id"),))
    if not step or step["decision_job_id"] != operation["job_id"] or frozen.get("policy_run_id") != step["policy_run_id"]:
        raise _invalid("The original selection is not bound to its persisted Policy step")
    offers = offers_from_view(frozen["observation"])
    verify_saved_selection(operation["request"], offers, frozen["observation"], frozen.get("repair_error"))
    proof = operations.saved_result(operation_id)
    chosen = next((item for item in offers if item.offer_id == proof["result"].get("offer_id")), None)
    if not chosen or chosen.action != "conclude":
        raise _invalid("Only the declared conclusion list-note mapping is available")
    extended = contract.model_copy(update={"list_note_aliases": CONCLUSION_NOTE_ALIASES_V1})
    decoded = decode_output(proof["result"], extended)
    changes = [item for item in decoded["changes"] if item["rule"] == "list_note_append"]
    if not changes:
        raise _invalid("No declared list note is present")
    offer_to_decision(chosen, OfferSelection.model_validate(decoded["payload"]))
    errors = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? "
                  "AND processor_version=? AND status='invalid'", (operation_id, proof["raw_id"], processor(contract)))
    if not errors:
        raise _invalid("The original immutable output failure is required")
    identity = "process-" + digest([operation_id, proof["raw_id"], PROCESSOR])[:32]
    result = {"result": decoded["payload"], "metadata": decoded["metadata"], "changes": decoded["changes"],
              "request_hash": proof["request_hash"], "raw_hash": proof["raw_hash"], "original_errors": errors,
              "original_contract_hash": digest(contract.model_dump(mode="json", by_alias=True)),
              "interpretation_contract_hash": digest(extended.model_dump(mode="json", by_alias=True))}
    return {"receipt": proof, "proof": {"processing_id": identity, "raw_id": proof["raw_id"],
            "request_hash": proof["request_hash"]}, "result": result}


def _request(origin):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"]}


def _preview(origin, saved):
    return {**_request(origin), "status": "ready", "recovery_kind": "selection_list_note",
            "existing_processing": bool(saved), "changes": origin["result"]["changes"],
            "model_calls_required_for_recovery": 0, "publication_allowed": False,
            "scientific_requirements_fulfilled": False,
            "required_rechecks": ["current_scientific_state", "action_audit", "search_dispositions"],
            "allowed_actions": [] if saved else ["apply_local_recovery"]}


def _saved(conn, origin):
    value = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if value:
        if (value["operation_id"] != origin["receipt"]["operation_id"] or value["raw_id"] != origin["proof"]["raw_id"]
                or value["processor_version"] != PROCESSOR or value["status"] != "valid"
                or value["result_json"] != canonical(origin["result"]) or value["error_code"] != "declared_list_note"
                or value["error"] != canonical(origin["result"]["original_errors"])):
            raise _invalid("The interpretation no longer matches its frozen response")
        command = RuntimeService(conn)._command("selection-note-recovery:" + origin["receipt"]["operation_id"], _request(origin))
        if command != _preview(origin, True):
            raise _invalid("The interpretation has no matching explicit recovery command")
    return value


def preview_recovery(conn, operation_id):
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def apply_recovery(conn, operation_id, *, job_id):
    from .conclusion_recovery import _reconciliation_consumer
    with transaction(conn):
        origin = _origin(conn, operation_id)
        if not _reconciliation_consumer(conn, job_id, origin):
            raise _invalid("Use an explicit saved-raw reconciliation command")
        context = require_job(conn, job_id, publish=True)
        saved = _saved(conn, origin)
        OperationService(conn).process_saved(operation_id, job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (origin["proof"]["processing_id"],
                operation_id, origin["proof"]["raw_id"], PROCESSOR, "valid", canonical(origin["result"]),
                "declared_list_note", canonical(origin["result"]["original_errors"]), now()))
            RuntimeService(conn)._receipt("selection-note-recovery:" + operation_id, _request(origin),
                "selection_note_recovery", context["execution_id"], _preview(origin, True))
        return _preview(origin, True)


def verified_output(conn, operation_id, *, job_id=None, request=None):
    if not has_table(conn, "execution_processing") or not row(conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?", (operation_id, PROCESSOR)):
        return None
    origin = _origin(conn, operation_id)
    _saved(conn, origin)
    if job_id:
        OperationService(conn).verify_receipt(operation_id, job_id, request)
    elif request is not None:
        OperationService(conn).saved_result(operation_id, request=request)
    return {**origin["receipt"], **origin["result"], "raw_result": origin["receipt"]["result"],
            "processing_id": origin["proof"]["processing_id"], "publication_allowed": False}
