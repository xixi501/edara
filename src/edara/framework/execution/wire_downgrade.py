"""Auditable HTTP 400 wire-channel and parameter downgrade recovery.

Preserves the original HTTP 400 rejection in the R2 ledger and dispatches at most
one bounded child operation downgraded to prompt mode (and compatible parameter
settings) without mutating original messages, schemas, or scientific judgments.
"""
from __future__ import annotations

import base64
import json
from copy import copy, deepcopy

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile, RawModelResponse
from .read_scope import memoized_read
from .store import canonical, digest, has_table, now, row, transaction

PROTOCOL = "wire-channel-downgrade/v1"
FIELD = "wire_downgrade"

_CONTEXT_MARKERS = (
    "context length",
    "maximum context",
    "context_length_exceeded",
    "too many tokens",
    "token limit",
    "input is too long",
    "exceeds the maximum",
)
_WIRE_MARKERS = (
    "response_format",
    "json_schema",
    "json_object",
    "structured_output",
    "structured output",
    "temperature",
    "thinking",
    "reasoning_effort",
    "unsupported parameter",
    "unrecognized request argument",
    "extra_forbidden",
    "not supported",
    "invalid parameter",
)


def validate_config(config: dict) -> None:
    policy = config.get("wire_fallback_policy")
    if policy is not None and policy != PROTOCOL:
        raise FrameworkError("execution_config_invalid", "Unknown frozen wire fallback policy")


def enabled_for_operation(conn, operation: dict | None) -> bool:
    if not operation or not has_table(conn, "execution_state"):
        return False
    saved = row(conn, "SELECT config_json FROM execution_state WHERE execution_id=?", (operation["execution_id"],))
    if not saved:
        return False
    config = json.loads(saved["config_json"] or "{}")
    return config.get("wire_fallback_policy") == PROTOCOL


def _error_excerpt(raw_response: RawModelResponse) -> str:
    try:
        text = base64.b64decode(raw_response.body_base64, validate=True).decode("utf-8", errors="replace").strip()
    except Exception:
        return ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])[:400]
            if err:
                return str(err)[:400]
    except ValueError:
        pass
    return text[:400]


def captured_wire_rejection(conn, operation: dict | str | None) -> dict | None:
    """Return a verifiable HTTP 400 parameter/format rejection descriptor, or None."""
    if isinstance(operation, str):
        from .operations import OperationService
        operation = OperationService(conn).get(operation)
    if (not operation or operation["profile"].get("effect_type")
            or operation["request"].get(FIELD)
            or not operation["request"].get("output_contract")
            or not operation.get("raw")):
        return None
    if not enabled_for_operation(conn, operation):
        return None
    try:
        raw_response = RawModelResponse.model_validate_json(operation["raw"]["raw_json"])
    except Exception:
        return None
    if raw_response.status_code != 400:
        return None
    excerpt = _error_excerpt(raw_response)
    lower = excerpt.casefold()
    if any(marker in lower for marker in _CONTEXT_MARKERS):
        return None  # Context/output capacity rejections belong to capacity_recovery.
    if not any(marker in lower for marker in _WIRE_MARKERS):
        return None
    actions: list[str] = []
    channel_mode = (operation["request"].get("output_channel") or {}).get("mode", "prompt")
    params = operation["profile"].get("parameters") or {}
    if channel_mode != "prompt" and any(k in lower for k in ("response_format", "json_schema", "json_object", "structured", "not supported", "unsupported", "unrecognized")):
        actions.append("downgrade_channel_to_prompt")
    if "temperature" in lower and params.get("temperature") == 0:
        actions.append("adjust_temperature_0.1")
    if "thinking" in lower and "thinking" in params:
        actions.append("strip_thinking")
    if "reasoning_effort" in lower and "reasoning_effort" in params:
        actions.append("strip_reasoning_effort")
    if not actions and channel_mode != "prompt":
        actions.append("downgrade_channel_to_prompt")
    if not actions:
        return None
    return {
        "protocol": PROTOCOL,
        "status_code": 400,
        "raw_id": operation["raw"]["raw_id"],
        "raw_hash": operation["raw"]["raw_hash"],
        "reason": excerpt,
        "actions": actions,
    }


def _downgraded_profile(origin: dict, rejection: dict) -> ModelProfile:
    raw = deepcopy(origin["profile"])
    params = dict(raw.get("parameters") or {})
    actions = set(rejection.get("actions") or ())
    if "downgrade_channel_to_prompt" in actions:
        params.pop("response_format", None)
        endpoint = raw["base_url"].rstrip("/") + "/chat/completions"
        raw["structured_output"] = {
            "mode": "prompt",
            "endpoint": endpoint,
            "evidence": f"Audited {PROTOCOL} after HTTP 400 ({rejection['raw_id']})",
            "verified": False,
        }
    if "adjust_temperature_0.1" in actions:
        params["temperature"] = 0.1
    if "strip_thinking" in actions:
        params.pop("thinking", None)
        if "reasoning_effort" not in params:
            raw["reasoning_in_output"] = None
    if "strip_reasoning_effort" in actions:
        params.pop("reasoning_effort", None)
        if "thinking" not in params:
            raw["reasoning_in_output"] = None
    raw["parameters"] = params
    return ModelProfile.model_validate(raw)


def _basis(conn, operation_id: str):
    from .operations import OperationService

    operations = OperationService(conn)
    origin = operations.get(operation_id)
    rejection = captured_wire_rejection(conn, origin)
    if not origin or not rejection:
        raise FrameworkError("wire_downgrade_unbound", "Only an authorized captured HTTP 400 format/parameter rejection can downgrade")
    profile = _downgraded_profile(origin, rejection)
    material = {
        "protocol": PROTOCOL,
        "mode": "wire_downgrade",
        "origin_operation_id": operation_id,
        "correction_number": 1,
        "rejection": rejection,
        "origin_profile_sha256": digest(origin["profile"]),
        "downgraded_profile_sha256": digest(profile.model_dump(mode="json")),
    }
    return origin, material, profile


def validate_request(conn, job_id: str, request: dict, profile: ModelProfile | None = None):
    from .service import RuntimeService

    material = request.get(FIELD)
    if not isinstance(material, dict) or material.get("protocol") != PROTOCOL:
        raise FrameworkError("wire_downgrade_unbound", "The child must carry its exact wire downgrade authority")
    origin, expected, expected_profile = _basis(conn, material.get("origin_operation_id"))
    if material != expected:
        raise FrameworkError("wire_downgrade_unbound", "Wire downgrade authority differs from the captured HTTP 400 proof")
    for key in ("system", "user", "output_contract"):
        if request.get(key) != origin["request"].get(key):
            raise FrameworkError("wire_downgrade_unbound", "Wire downgrade cannot alter the original messages or output contract")
    slot = RuntimeService(conn)._command(
        f"output-correction:{origin['operation_id']}:1",
        {
            "origin_operation_id": origin["operation_id"],
            "request_hash": origin["request_hash"],
            "raw_hash": origin["raw"]["raw_hash"],
            "material": material,
        },
    )
    job = row(conn, "SELECT payload FROM jobs WHERE job_id=?", (job_id,))
    payload = json.loads(job["payload"]) if job else {}
    if not slot or (slot["job_id"] != job_id and payload.get("origin_correction_job") != slot["job_id"]):
        raise FrameworkError("wire_downgrade_unbound", "The downgraded child must own its registered correction slot")
    if profile is not None and profile.model_dump(mode="json") != expected_profile.model_dump(mode="json"):
        raise FrameworkError("wire_downgrade_unbound", "Only the exact deterministic downgraded profile is permitted")
    return origin["profile"]


@memoized_read
def receipt(conn, operation_id: str, *, job_id: str | None = None):
    from .correction import consumed_output_receipt, _slot_operations
    from .operations import OperationService

    if not has_table(conn, "execution_processing"):
        return None
    saved = row(
        conn,
        "SELECT * FROM execution_processing WHERE operation_id=? AND status='valid' "
        "AND json_extract(result_json,'$.protocol')=? ORDER BY rowid DESC LIMIT 1",
        (operation_id, PROTOCOL),
    )
    if not saved:
        return None
    fact = json.loads(saved["result_json"])
    origin, material, _ = _basis(conn, operation_id)
    operations = OperationService(conn)
    child = operations.get(fact["correction_operation_id"])
    if not child:
        raise FrameworkError("wire_downgrade_unbound", "Wire downgrade child operation is missing")
    validate_request(conn, child["job_id"], child["request"], ModelProfile.model_validate(child["profile"]))
    slot = row(
        conn,
        "SELECT result_json FROM execution_commands WHERE idempotency_key=?",
        (f"output-correction:{operation_id}:1",),
    )
    if not slot or _slot_operations(conn, json.loads(slot["result_json"])["job_id"]) != [{"operation_id": child["operation_id"]}]:
        raise FrameworkError("wire_downgrade_unbound", "A wire downgrade slot must have exactly one child operation")
    proof = consumed_output_receipt(conn, child["operation_id"])
    expected = {
        "correction_operation_id": child["operation_id"],
        "protocol": PROTOCOL,
        "number": 1,
        "material": material,
        "child_raw_id": proof["raw_id"],
        "child_processing_id": proof["processing_id"],
    }
    if (saved["raw_id"] != origin["raw"]["raw_id"]
            or saved["result_json"] != canonical(expected)
            or saved["processor_version"] != "output-correction/v1:1"
            or saved["processing_id"] != "process-" + digest([operation_id, origin["raw"]["raw_id"], saved["processor_version"]])[:32]
            or saved["error_code"] is not None or saved["error"] is not None):
        raise FrameworkError("wire_downgrade_unbound", "Wire downgrade receipt lost its exact original/child binding")
    if job_id:
        operations._binding(origin, job_id, publish=False)
    return {
        **proof,
        "origin_operation_id": operation_id,
        "correction_operation_id": child["operation_id"],
        "correction_number": 1,
        "correction_receipt_id": saved["processing_id"],
        "wire_downgrade": material,
        "semantic_validation_required": True,
    }


def correct(client, operation_id: str, *, job_id: str):
    from .context import job_scope, require_job
    from .correction import _append, _child, consumed_output_receipt
    from .operations import OperationService

    conn = client.db.conn
    saved = receipt(conn, operation_id, job_id=job_id)
    if saved:
        return saved
    try:
        origin, material, downgraded_profile = _basis(conn, operation_id)
        child, saved_op = _child(conn, origin, 1, material, job_id)
        child_client = copy(client)
        child_client.profile = downgraded_profile
        try:
            with job_scope(client.db, child, reference_existing=True):
                child_client.complete_json(
                    origin["request"]["system"],
                    origin["request"]["user"],
                    job_id=child,
                    kind="output_correction",
                    operation_id=saved_op,
                    output_contract=origin["request"]["output_contract"],
                    wire_downgrade=material,
                )
        except FrameworkError as error:
            failed = OperationService(conn).get(child_client.last_call_id) if child_client.last_call_id else None
            if failed:
                _append(
                    conn,
                    origin,
                    1,
                    failed["operation_id"],
                    {"protocol": PROTOCOL, "number": 1, "material": material},
                    error=error,
                )
                with transaction(conn):
                    conn.execute(
                        "UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=?",
                        (str(error), now(), child),
                    )
            raise
        proof = consumed_output_receipt(conn, child_client.last_call_id)
        require_job(conn, job_id, publish=True)
        _append(
            conn,
            origin,
            1,
            child_client.last_call_id,
            {
                "protocol": PROTOCOL,
                "number": 1,
                "material": material,
                "child_raw_id": proof["raw_id"],
                "child_processing_id": proof["processing_id"],
            },
        )
        with transaction(conn):
            conn.execute(
                "UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                (canonical({"wire_downgrade_of": operation_id, "raw_id": proof["raw_id"]}), now(), child),
            )
        return receipt(conn, operation_id, job_id=job_id)
    finally:
        client.last_call_id = operation_id


def retained_rejection(conn, operation) -> bool:
    """Exempt only a verified HTTP 400 wire-downgrade origin from blocking budget liabilities."""
    from .correction import _history

    if not operation or not captured_wire_rejection(conn, operation):
        return False
    history = _history(conn, operation["operation_id"])
    if not history:
        return False
    number, slot = history[0]
    if number != 1:
        return False
    origin, expected, _ = _basis(conn, operation["operation_id"])
    request = {
        "origin_operation_id": origin["operation_id"],
        "request_hash": origin["request_hash"],
        "raw_hash": origin["raw"]["raw_hash"],
        "material": expected,
    }
    return slot["request_hash"] == digest(request)
