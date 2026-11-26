"""Streamlined output parsing, bounded <=1-shot diff repair, and preserved ledger helpers."""
from __future__ import annotations

import base64
import json
from typing import Any

from pydantic import BaseModel, ValidationError

from ..domain.contracts import FrameworkError
from .context import job_scope, require_job
from .operations import OperationService, list_processing_for_operation
from .output_contract import OutputContract, OutputIssue, decode_output
from .read_scope import memoized_read
from .service import RuntimeControlError, RuntimeService
from .store import canonical, digest, has_table, now, row, rows, transaction

PROTOCOL = "output-correction/v1"
_REPAIR_SYSTEM = (
    "Fix ONLY the exact schema/validation errors listed below in JSON. "
    "Return one valid JSON object matching the schema without commentary or invented evidence."
)
_NON_REPAIRABLE_PREFIXES = (
    "runtime_", "operation_", "budget_", "execution_", "raw_",
    "model_retry", "not_sent_retry", "provider_http", "circuit_breaker",
)
_NON_REPAIRABLE_CODES = frozenset({
    "outcome_unknown", "not_sent", "model_context_exceeded", "model_not_ready",
    "model_output_truncated", "credential_missing", "invalid_provider",
    "unsupported_model_input", "unsupported_model_parameter", "unsupported_model_tool",
    "capacity_override", "identity_conflict",
})


def _strip_markdown_fence(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[0].strip().casefold() in {"```", "```json"} and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return text


def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")


def _is_non_repairable_error(error: BaseException) -> bool:
    if isinstance(error, FrameworkError):
        return error.code in _NON_REPAIRABLE_CODES or error.code.startswith(_NON_REPAIRABLE_PREFIXES)
    return False


def _validation_diff(error: BaseException, model_or_validator: Any = None) -> dict[str, Any]:
    errors = (error.errors(include_input=False) if isinstance(error, ValidationError)
              else [{"code": getattr(error, "code", type(error).__name__), "message": str(error)}])
    schema = (model_or_validator.model_json_schema()
              if isinstance(model_or_validator, type) and issubclass(model_or_validator, BaseModel) else None)
    return {"errors": errors, **({"schema": schema} if schema is not None else {})}


def parse_and_validate(raw_text: str, model_or_validator: Any, *, strip_fence: bool = True, repair_fn=None):
    """Parse JSON (stripping optional markdown fence) and validate with <=1 bounded diff repair."""
    def _validate_once(payload: Any):
        if isinstance(payload, str):
            cleaned = _strip_markdown_fence(payload) if strip_fence else payload.strip()
            parsed = json.loads(cleaned, parse_constant=_reject_nonfinite)
        else:
            parsed = payload
        if isinstance(model_or_validator, type) and issubclass(model_or_validator, BaseModel):
            return model_or_validator.model_validate(parsed)
        return model_or_validator(parsed)

    try:
        return _validate_once(raw_text)
    except (ValidationError, json.JSONDecodeError, ValueError, OutputIssue, FrameworkError) as error:
        if _is_non_repairable_error(error):
            raise
        if repair_fn is None:
            raise FrameworkError("output_contract_blocked", str(error), classification="schema") from error
        repaired = repair_fn(_validation_diff(error, model_or_validator))
        try:
            return _validate_once(repaired)
        except (ValidationError, json.JSONDecodeError, ValueError, OutputIssue, FrameworkError) as second_err:
            if _is_non_repairable_error(second_err):
                raise
            raise FrameworkError(
                "output_contract_blocked", f"Output invalid after 1 bounded repair: {second_err}", classification="schema"
            ) from second_err


def _contract_allows_repair(contract: Any) -> bool:
    if isinstance(contract, OutputContract):
        return contract.correction_policy is not None and contract.max_format_repairs > 0
    if isinstance(contract, dict):
        return contract.get("correction_policy") is not None and int(contract.get("max_format_repairs", 1)) > 0
    return False


def complete_validated(client, system: str, user: str, *, job_id: str, kind: str, validator, output_contract=None):
    """Run client.complete_json, validate via validator, and perform <=1 bounded diff repair on schema errors."""
    kwargs = {"output_contract": output_contract} if output_contract is not None else {}
    try:
        return validator(client.complete_json(system, user, job_id=job_id, kind=kind, **kwargs))
    except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as error:
        if _is_non_repairable_error(error):
            raise
        if output_contract is not None and not _contract_allows_repair(output_contract):
            raise
        if not (hasattr(client, "db") and hasattr(client, "profile")):
            raise
        diff = _validation_diff(error)
        origin = getattr(client, "last_call_id", None)
        op = OperationService(client.db.conn).get(origin) if origin else None
        if not op or not op.get("raw") or op["request"].get("system") != system or op["request"].get("user") != user:
            raise
        recorded_kind = op.get("kind") or ""
        if not recorded_kind and has_table(client.db.conn, "calls"):
            recorded = row(client.db.conn, "SELECT kind FROM calls WHERE call_id=?", (origin,))
            recorded_kind = recorded["kind"] if recorded else ""
        if recorded_kind != kind:
            raise
        OperationService(client.db.conn)._binding(op, job_id, publish=False)
        if captured_capacity_failure(client.db.conn, op):
            raise
        orig_contract = op["request"].get("output_contract") or (
            output_contract.model_dump(mode="json", by_alias=True) if isinstance(output_contract, OutputContract) else output_contract
        )
        if not orig_contract or not _contract_allows_repair(orig_contract):
            raise
        material = {"protocol": PROTOCOL, "origin_operation_id": origin, "correction_number": 1, "errors": diff["errors"],
                    **({"schema": orig_contract["schema"]} if orig_contract else {})}
        child_contract = (OutputContract(role="output_correction", schema=orig_contract["schema"],
                                         semantic_validator=orig_contract["semantic_validator"]) if orig_contract else None)
        context = require_job(client.db.conn, job_id)
        child = "job-correct-" + digest([origin, 1])[:24]
        with transaction(client.db.conn):
            if not row(client.db.conn, "SELECT 1 FROM jobs WHERE job_id=?", (child,)):
                payload = {"correction_of": origin, "number": 1}
                client.db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (child, "execution", "output_correction", "technical_repair", "running", canonical(payload), digest(payload), 1, now()),
                )
                RuntimeService(client.db.conn).bind_job(child, context["execution_id"], parent_job_id=job_id)
        try:
            with job_scope(client.db, child, reference_existing=True):
                repaired = client.complete_json(_REPAIR_SYSTEM, canonical(material), job_id=child, kind="output_correction",
                                                **({"output_contract": child_contract} if child_contract else {}))
            child_op = client.last_call_id
        finally:
            client.last_call_id = origin
        try:
            validated = validator(repaired)
        except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as second_err:
            if _is_non_repairable_error(second_err):
                raise
            raise FrameworkError(
                "output_contract_blocked", f"Output invalid after 1 bounded repair: {second_err}", classification="schema"
            ) from second_err
        if child_op and hasattr(client, "db"):
            proc_id = "process-" + digest([origin, op["raw"]["raw_id"], f"{PROTOCOL}:1"])[:32]
            stamp = now()
            proc_record = {
                "processing_id": proc_id,
                "operation_id": origin,
                "raw_id": op["raw"]["raw_id"],
                "processor_version": f"{PROTOCOL}:1",
                "status": "valid",
                "result_json": canonical({"correction_operation_id": child_op, "number": 1}),
                "error_code": None,
                "error": None,
                "created_at": stamp,
            }
            with transaction(client.db.conn):
                client.db.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"processing:{origin}:{op['raw']['raw_id']}:{PROTOCOL}:1",
                     op["request_hash"], "operation_processing",
                     op["execution_id"], canonical(proc_record), stamp),
                )
        return validated


@memoized_read
def consumed_output_receipt(conn, origin_operation_id: str, *, job_id: str | None = None) -> dict:
    from .output import processed_receipt
    saved = None
    matching = [
        item for item in list_processing_for_operation(conn, origin_operation_id)
        if item.get("processor_version") == f"{PROTOCOL}:1" and item.get("status") == "valid"
    ]
    if matching:
        saved = matching[-1]
    if saved and saved.get("result_json"):
        fact = json.loads(saved["result_json"])
        child_id = fact.get("correction_operation_id")
        if isinstance(child_id, str):
            if job_id:
                operations = OperationService(conn)
                operations._binding(operations._operation(origin_operation_id), job_id, publish=False)
            receipt = processed_receipt(conn, child_id)
            return {**receipt, "origin_operation_id": origin_operation_id,
                    "correction_operation_id": child_id, "correction_number": fact.get("number", 1),
                    "correction_receipt_id": saved["processing_id"]}
    return processed_receipt(conn, origin_operation_id, job_id=job_id)


def validate_preparation_output(value, packet):
    from .output_catalog import contract_for_call
    from ..experiments.preparation import step_type
    from ..experiments.preparation_tools import TOOLS
    if packet.get("task_runtime") == "preparation-task/v2":
        from ..experiments.drafts import TOOLS as DRAFT_TOOLS
        TOOLS = {**TOOLS, **DRAFT_TOOLS}
    contract = contract_for_call("preparation_step", canonical(packet))
    decoded = decode_output(value, contract)["payload"]
    step = step_type(packet).model_validate(decoded)
    if step.action in TOOLS:
        if step.action not in packet["tool_schemas"]:
            raise FrameworkError("preparation_tool_invalid", "Tool is outside the original preparation packet")
        TOOLS[step.action].model_validate(step.parameters)
    if step.implementation and step.implementation.plan_version_id != packet["plan_version_id"]:
        raise FrameworkError("preparation_scope_invalid", "Implementation must preserve the exact original Plan")
    return decoded


def captured_capacity_failure(conn, operation):
    from ..providers.live import _provider_context_rejection
    if not operation or not operation.get("raw"):
        return None
    raw = operation["raw"]
    response = json.loads(raw["raw_json"])
    processing = operation.get("original_processing") or operation.get("processing") or {}
    attempt = next((a for a in operation["attempts"] if a["number"] == raw["attempt_number"]), {})
    if (response.get("status_code") not in {400, 413, 422} or attempt.get("transport_status") != "response_captured"
            or processing.get("error_code") != "model_context_exceeded" or processing.get("raw_id") != raw["raw_id"]
            or processing.get("result_json") is not None or digest(response) != raw["raw_hash"]):
        return None
    body = json.loads(base64.b64decode(response["body_base64"], validate=True))
    if not _provider_context_rejection(body) or any(body.get(k) for k in ("choices", "output", "content", "candidates")):
        return None
    return {"operation_id": operation["operation_id"], "raw_id": raw["raw_id"], "raw_hash": raw["raw_hash"],
            "request_hash": operation["request_hash"], "output_limit": operation["prepared"]["output_limit"]}


def correction_preview(conn, operation_id: str, *, completion_execution_id=None) -> dict:
    op = OperationService(conn).get(operation_id)
    if not op:
        return {"status": "forbidden", "remaining_attempts": 0, "history": [], "scientific_qualification": "not_granted"}
    history = sorted(
        (h for h in list_processing_for_operation(conn, operation_id)
         if str(h.get("processor_version") or "").startswith(PROTOCOL + ":")),
        key=lambda h: str(h.get("processor_version") or ""),
    )
    return {"status": "corrected_pending_consumer" if any(h["status"] == "valid" for h in history) else "available_to_original_consumer",
            "remaining_attempts": max(0, 1 - len(history)), "history": history, "scientific_qualification": "not_granted"}


def validate_correction_request(conn, job_id: str, request: dict) -> None:
    material = json.loads(request["user"])
    origin_id, number = material.get("origin_operation_id"), material.get("correction_number")
    if request.get("system") != _REPAIR_SYSTEM or material.get("protocol") != PROTOCOL or number != 1 or not isinstance(origin_id, str):
        raise FrameworkError("output_correction_unbound", "No registered bounded correction request")
    origin = OperationService(conn).get(origin_id)
    if not origin or not origin.get("raw"):
        raise FrameworkError("output_correction_unbound", "Original captured operation is required")


def check_original_action_budget(conn, operation: dict, quote: int) -> None:
    material = json.loads(operation["request"]["user"])
    origin = OperationService(conn).get(material["origin_operation_id"])
    budget = RuntimeService(conn).budget(origin["action_scope_id"])
    if budget["blocked"] or budget["available_microusd"] is None or budget["available_microusd"] < quote:
        raise RuntimeControlError("budget_exceeded", "Correction exceeds its original action allowance")


def validate_core_completion_authorization(conn, command, config, *, source="human", require_active=True):
    raise FrameworkError("output_completion_authority_invalid", "Legacy core item completion is retired")


def validate_core_review_completion_authorization(conn, command, config, *, source="human", require_active=True):
    raise FrameworkError("review_completion_authority_invalid", "Legacy core review completion is retired")
