"""One explicitly admitted format operation tied to the original output.

Normal processing always tries local transformations first. This narrowly scoped
entry point is for an explicit representation task, never a model retry loop.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from .context import require_job, job_scope
from .operations import OperationService
from .output_contract import OutputContract, OutputIssue, format_candidate, decode_output, strict_equal
from .output import processed_receipt
from .service import RuntimeService
from .store import canonical, digest, now, row, rows, transaction

REPAIR_SYSTEM = """Perform only the specified JSON representation transformation.
Use only the original output, frozen schema, validation errors and representation rules.
Do not reevaluate research, add a missing field, change any scientific text, verdict,
requirement, reference, number or ordered item. Return exactly the equivalent JSON object."""


def prepare_repair(conn, operation_id):
    """Read-only proof that every scientific value can be locked before paying."""
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation or not operation["request"].get("output_contract"):
        raise FrameworkError("output_repair_unbound", "Paid formatting requires the original frozen contract")
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    if contract.max_format_repairs != 1:
        raise FrameworkError("output_repair_forbidden", "Original contract does not authorize one format operation")
    original = operations.saved_result(operation_id)
    candidate = format_candidate(original["result"], contract)
    if candidate is None:
        raise OutputIssue("Original scientific content cannot be completely locked",
                          final_reason="No new model call is permitted for missing, ambiguous or nonempty unknown content")
    return {"operation_id": operation_id, "raw_id": original["raw_id"], "raw_hash": original["raw_hash"],
            "contract": contract.model_dump(mode="json", by_alias=True), "original_output": original["result"],
            "candidate": candidate, "local_recovery_preferred": True}


def format_output(client, operation_id, *, job_id):
    """Explicit one-slot formatter. R2 still owns authorization, holds and sends.

The slot key is the origin operation, not run, profile or processor. A caller
must not invoke this for a scientific/semantic error. Local recovery is the
default path and never calls this function implicitly.
"""
    conn = client.db.conn
    context = require_job(conn, job_id, publish=True)
    operations = OperationService(conn)
    operations._binding(operations.get(operation_id), job_id, publish=False)
    preview = prepare_repair(conn, operation_id)
    # Every currently supported equivalence rule is deterministic. Do not buy
    # an organizer merely because it was explicitly requested. The paid slot
    # below is usable only if a future declared representation has a complete
    # content lock but cannot be normalized locally; no current role enables it.
    try:
        decode_output(preview["original_output"], OutputContract.model_validate(preview["contract"]))
    except OutputIssue:
        pass
    else:
        from .output import apply_recovery
        proof = apply_recovery(conn, operation_id, job_id=job_id)
        return {"result": proof["result"], "original_operation_id": operation_id,
                "repair_operation_id": None, "processing_id": proof["processing_id"],
                "scientific_content_equal": True, "recovery_mode": "local"}
    key = "output-format:" + operation_id
    runtime = RuntimeService(conn)
    request = {k: preview[k] for k in ("operation_id", "raw_id", "raw_hash", "contract")}
    with transaction(conn):
        slot = runtime._command(key, request)
        if not slot:
            child = "job-format-" + digest(operation_id)[:28]
            payload = {"origin_operation_id": operation_id, "original_job_id": job_id,
                       "output_contract": preview["contract"]}
            conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (child, "execution", "output_format_repair", "technical_repair", "running", canonical(payload), digest(payload), 1, now()))
            runtime.bind_job(child, context["execution_id"], parent_job_id=job_id)
            slot = runtime._receipt(key, request, "output_format_repair", context["execution_id"],
                                    {"job_id": child, "execution_id": context["execution_id"], "origin_operation_id": operation_id})
    calls = rows(conn, "SELECT operation_id FROM execution_operations WHERE job_id=?", (slot["job_id"],))
    if len(calls) > 1:
        raise FrameworkError("output_repair_integrity", "A format slot cannot contain multiple operations")
    original_child = row(conn, "SELECT * FROM jobs WHERE job_id=?", (slot["job_id"],))
    if original_child["status"] == "failed":
        raise OutputIssue("The single format operation already failed", classification="repair_exhausted",
                          original_error=preview["candidate"]["original_error"],
                          recovery_attempts=[{"job_id": slot["job_id"], "error": original_child["error"]}])
    child = slot["job_id"]
    if slot["execution_id"] != context["execution_id"]:
        if not calls:
            raise FrameworkError("output_repair_continuation_required", "Resume the original unstarted repair slot before creating another consumer")
        child = "job-format-consumer-" + digest([operation_id, context["execution_id"]])[:24]
        with transaction(conn):
            if not row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (child,)):
                payload = {"origin_format_job": slot["job_id"], "operation_id": calls[0]["operation_id"]}
                conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (child, "execution", "output_format_continuation", "technical_repair", "running", canonical(payload), digest(payload), 1, now()))
                runtime.bind_job(child, context["execution_id"], parent_job_id=job_id)
    # Only the original response and declared representation rules cross this boundary.
    material = {"original_output": preview["original_output"], "schema": preview["contract"]["schema"],
                "validation_errors": preview["candidate"]["original_error"],
                "representation_rules": preview["contract"]["representation_rules"]}
    repair_contract = OutputContract.model_validate({**preview["contract"], "role": "format_organizer",
        "metadata_echoes": {}, "representation_rules": [], "max_format_repairs": 0})
    with job_scope(client.db, child):
        try:
            value = client.complete_json(REPAIR_SYSTEM, canonical(material), job_id=child, kind="output_format_repair",
                operation_id=calls[0]["operation_id"] if calls else None,
                output_contract=repair_contract)
            if not strict_equal(value, preview["candidate"]["expected_payload"]):
                raise OutputIssue("Format organizer changed locked scientific content", classification="repair_changed_science",
                    original_error=preview["candidate"]["original_error"],
                    recovery_attempts=[{"operation_id": client.last_call_id, "equivalent": False}])
            decode_output(value, OutputContract.model_validate(preview["contract"]))
        except OutputIssue as error:
            with transaction(conn):
                conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=?",
                             (canonical(error.diagnostics), now(), child))
            raise
        with transaction(conn):
            conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?", (canonical(value), now(), child))
        proof = processed_receipt(conn, client.last_call_id, job_id=child)
        return {"result": value, "original_operation_id": operation_id, "repair_operation_id": client.last_call_id,
                "processing_id": proof["processing_id"], "scientific_content_equal": True}
