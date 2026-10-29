"""Explicit zero-cost design interpretation of an original Plan-only author raw.

No scientific field, frozen request, failure or correction permission is changed.
The original consumer still publishes the draft and schedules independent Review.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.operations import OperationService
from ..execution.output_contract import OutputContract, decode_output
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

PROCESSOR = "plan-design-interpretation/v2"


def applicable(operation):
    request = operation.get("request", {})
    contract = request.get("output_contract", {})
    return contract.get("role") == "policy_author_experiment_plan" and contract.get("version") == "structured-output/v1"


def _invalid(message):
    return FrameworkError("plan_design_recovery_invalid", message)


def _origin(conn, operation_id):
    from .authoring import validate_author_payload
    from ..research.policy import PLAN_POLICY
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation or not applicable(operation):
        raise _invalid("Only an original Plan author without new correction rights is eligible")
    proof = operations.saved_result(operation_id)
    packet = json.loads(operation["request"]["user"])
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (operation["job_id"],))
    frozen = json.loads((job or {}).get("payload") or "{}")
    decision = frozen.get("decision", {})
    step = row(conn, "SELECT * FROM policy_steps WHERE action_job_id=?", ((job or {}).get("parent_job_id"),))
    mandate = row(conn, "SELECT data_json FROM policy_science_mandates WHERE mandate_version=?", (decision.get("mandate_version"),))
    mandate = json.loads(mandate["data_json"]) if mandate else {}
    if (not step or not job or job["kind"] != "policy_author_experiment_plan"
            or job.get("execution_id") != operation["execution_id"]
            or json.loads(step["decision_json"]) != decision or decision.get("action") != "author_artifact"
            or decision.get("artifact_kind") != "experiment_plan" or decision.get("review_policy_version") != PLAN_POLICY
            or mandate.get("target_stage") != "experiment_plan"
            or decision.get("parent_versions") != [mandate.get("plan_proposal_version_id")]
            or packet.get("mandate_version") != decision.get("mandate_version")):
        raise _invalid("Original task must be the exact authorized Plan-only author step")
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    decoded = decode_output(proof["result"], contract)
    payload = decoded["payload"]
    validate_author_payload("experiment_plan", payload, packet)
    errors = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND status='invalid' "
        "AND processor_version LIKE 'output-semantic/%' ORDER BY rowid", (operation_id, proof["raw_id"]))
    legacy_failures = []
    for error in errors:
        diagnostic = json.loads(error["error"] or "{}").get("original_error", {})
        if not isinstance(diagnostic, dict):
            continue
        failures = diagnostic.get("failures", [])
        if failures and all(f.get("field_path", [])[:1] == ["protocol"] and
                f.get("message", "").endswith("Model nodes require an exact profile version and call bound") for f in failures):
            legacy_failures.append(error)
    if not legacy_failures:
        raise _invalid("The preserved execution-binding consumer failure is required")
    identity = "process-" + digest([operation_id, proof["raw_id"], PROCESSOR])[:32]
    result = {"result": payload, "metadata": decoded["metadata"], "changes": decoded["changes"],
        "request_hash": proof["request_hash"], "raw_hash": proof["raw_hash"], "original_errors": errors,
        "scientific_content_equal": True, "execution_authorized": False,
        "interpretation": "Validate the same prospective design without assigning execution profiles or call limits",
        "requires": ["current_task_bindings", "independent_stage_review", "separate_execution_binding"]}
    return {"receipt": proof, "proof": {"processing_id": identity, "raw_id": proof["raw_id"], "request_hash": proof["request_hash"]},
            "result": result, "operation": operation}


def _request(origin):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "interpretation_hash": digest(origin["result"])}


def _saved(conn, origin):
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if saved and (saved["operation_id"] != origin["receipt"]["operation_id"] or saved["raw_id"] != origin["proof"]["raw_id"]
            or saved["processor_version"] != PROCESSOR or saved["status"] != "valid"
            or saved["result_json"] != canonical(origin["result"]) or saved["error_code"] != "plan_execution_binding_deferred"
            or saved["error"] != canonical(origin["result"]["original_errors"])
            or RuntimeService(conn)._command("plan-design-recovery:" + origin["receipt"]["operation_id"], _request(origin)) != _preview(origin, True)):
        raise _invalid("The interpretation differs from its immutable original response or command")
    return saved


def _preview(origin, saved):
    return {**_request(origin), "status": "ready", "recovery_kind": "plan_design", "existing_processing": bool(saved),
        "consumer_valid": True, "scientific_content_equal": True, "execution_authorized": False,
        "publication_allowed": False, "scientific_qualification": "not_granted", "paid_correction_authority_added": False,
        "model_calls_required_for_recovery": 0, "cost_microusd": 0,
        "required_rechecks": origin["result"]["requires"], "original_errors": origin["result"]["original_errors"],
        "allowed_actions": [] if saved else ["apply_local_recovery"]}


def preview_recovery(conn, operation_id):
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def apply_recovery(conn, operation_id, *, job_id):
    from .conclusion_recovery import _reconciliation_consumer
    from ..execution.context import require_job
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
                "plan_execution_binding_deferred", canonical(origin["result"]["original_errors"]), now()))
            RuntimeService(conn)._receipt("plan-design-recovery:" + operation_id, _request(origin),
                "plan_design_recovery", context["execution_id"], _preview(origin, True))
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
        "processing_id": origin["proof"]["processing_id"], "semantic_validation_required": True}


def require_interpretation(conn, job_id):
    for item in rows(conn, "SELECT operation_id FROM execution_operations WHERE job_id=?", (job_id,)):
        operation = OperationService(conn).get(item["operation_id"])
        if applicable(operation) and row(conn, "SELECT 1 FROM execution_processing WHERE operation_id=? "
                "AND status='invalid' AND processor_version LIKE 'output-semantic/%'", (item["operation_id"],)):
            if not verified_output(conn, item["operation_id"], job_id=job_id):
                from ..execution.output_contract import OutputIssue
                raise OutputIssue("The original Plan needs explicit local design interpretation before its consumer resumes",
                    classification="consumer_contract", final_reason="apply_original_plan_design_recovery")
