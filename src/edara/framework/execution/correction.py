"""Streamlined output parsing, bounded <=1-shot diff repair, and preserved ledger helpers."""
from __future__ import annotations

import base64
from collections.abc import Mapping
import inspect
import json
import math
from typing import Any

from pydantic import BaseModel, ValidationError

from ..domain.contracts import FrameworkError
from .context import job_scope, require_job
from .operations import OperationService, _strip_leading_think_blocks, get_continuation, list_processing_for_operation
from .output_contract import OutputContract, OutputIssue, decode_output
from .read_scope import memoized_read
from .service import RuntimeControlError, RuntimeService
from .store import canonical, digest, has_table, now, row, rows, transaction

PROTOCOL = "output-correction/v1"
TRUNCATION_PROTOCOL = "truncation-retry/v1"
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
    text = _strip_leading_think_blocks(raw_text)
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


def _json_safe(value: Any) -> Any:
    """Recursively coerce arbitrary Python objects (e.g., Pydantic ctx errors) to JSON-safe primitives."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, BaseModel):
        return _json_safe(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [_json_safe(v) for v in sorted(value, key=lambda x: str(x))]
    return str(value)


def _strip_input_keys(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _strip_input_keys(v) for k, v in value.items() if str(k) != "input"}
    if isinstance(value, list):
        return [_strip_input_keys(v) for v in value]
    if isinstance(value, tuple):
        return [_strip_input_keys(v) for v in value]
    return value


def _clean_json_payload(raw: Any) -> Any:
    """Strip optional markdown fences and parse JSON strings, rejecting non-finite constants."""
    if isinstance(raw, str):
        cleaned = _strip_markdown_fence(raw)
        return json.loads(cleaned, parse_constant=_reject_nonfinite)
    return raw


def _extract_raw_assistant_content(op: Mapping[str, Any] | None, *, max_chars: int = 32000) -> str | None:
    """Extract captured assistant text from an operation's immutable raw HTTP response for diff repair."""
    raw = (op or {}).get("raw") if isinstance(op, Mapping) else None
    raw_json = raw.get("raw_json") if isinstance(raw, Mapping) else None
    if not isinstance(raw_json, str) or not raw_json:
        return None
    try:
        outer = json.loads(raw_json)
        body_b64 = outer.get("body_base64")
        if not isinstance(body_b64, str) or not body_b64:
            return None
        body = json.loads(base64.b64decode(body_b64))
        choices = body.get("choices") or []
        if choices and isinstance(choices[0], Mapping):
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return content[:max_chars]
    except Exception:
        return None
    return None


def _validation_diff(error: BaseException, model_or_validator: Any = None) -> dict[str, Any]:
    if isinstance(error, ValidationError):
        errors = _json_safe(error.errors(include_input=False))
    else:
        msg = str(error)
        causes: list[str] = []
        cur = getattr(error, "__cause__", None)
        while cur is not None and len(causes) < 3:
            cmsg = str(cur).strip()
            if cmsg and cmsg not in msg and cmsg not in causes:
                causes.append(cmsg)
            cur = getattr(cur, "__cause__", None)
        if causes:
            msg = f"{msg} (cause: {'; '.join(causes)})"
        errors = [{"code": getattr(error, "code", type(error).__name__), "message": msg}]
    schema = (
        model_or_validator.model_json_schema()
        if isinstance(model_or_validator, type) and issubclass(model_or_validator, BaseModel)
        else None
    )
    diagnostics = getattr(error, "diagnostics", None)
    safe_diag = _json_safe(_strip_input_keys(diagnostics)) if isinstance(diagnostics, Mapping) and diagnostics else None
    return {
        "errors": errors,
        **({"diagnostics": safe_diag} if safe_diag else {}),
        **({"schema": schema} if schema is not None else {}),
    }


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


def _client_chain(client: Any) -> list[Any]:
    chain: list[Any] = []
    curr = client
    for _ in range(9):
        if curr is None or any(curr is seen for seen in chain):
            break
        chain.append(curr)
        inner = getattr(curr, "_inner", None)
        if inner is None or inner is curr:
            break
        curr = inner
    return chain


def _unwrap_client(client: Any) -> Any:
    chain = _client_chain(client)
    return chain[-1] if chain else client


def _clear_wrapper_last_call_id(client: Any) -> None:
    chain = _client_chain(client)
    for wrapper in chain[:-1]:
        wrapper_dict = getattr(wrapper, "__dict__", None)
        if isinstance(wrapper_dict, dict):
            wrapper_dict.pop("last_call_id", None)


def _has_db_profile(target: Any) -> bool:
    return (
        getattr(target, "db", None) is not None
        and getattr(target, "profile", None) is not None
        and hasattr(target.db, "conn")
    )


def _get_last_call_id(client: Any) -> str | None:
    target = _unwrap_client(client)
    return getattr(target, "last_call_id", None)


def _set_last_call_id(client: Any, value: str | None) -> None:
    chain = _client_chain(client)
    if not chain:
        return
    _clear_wrapper_last_call_id(client)
    try:
        setattr(chain[-1], "last_call_id", value)
    except AttributeError:
        pass


def _signature_params(fn: Any) -> tuple[dict[str, inspect.Parameter], bool]:
    try:
        params = dict(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return {}, False
    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    return params, accepts_kw


def _build_call_kwargs(
    fn: Any,
    *,
    job_id: str,
    kind: str,
    output_contract: Any = None,
    output_limit: int | None = None,
) -> dict[str, Any]:
    params, accepts_kw = _signature_params(fn)
    kwargs: dict[str, Any] = {}
    if accepts_kw or "job_id" in params:
        kwargs["job_id"] = job_id
    if accepts_kw or "kind" in params:
        kwargs["kind"] = kind
    if output_contract is not None and (accepts_kw or "output_contract" in params):
        kwargs["output_contract"] = output_contract
    if output_limit is not None and (accepts_kw or "output_limit" in params):
        kwargs["output_limit"] = output_limit
    return kwargs


def _supports_job_kind(client: Any, *, prefer_async: bool = False) -> bool:
    target = _unwrap_client(client)
    if prefer_async and hasattr(client, "acomplete_json") and "complete_json" not in getattr(client, "__dict__", {}):
        fn = getattr(target, "acomplete_json", None) or getattr(client, "acomplete_json")
    elif hasattr(client, "complete_json"):
        fn = getattr(target, "complete_json", None) or getattr(client, "complete_json")
    elif callable(client):
        fn = target if callable(target) else client
    else:
        return False
    params, accepts_kw = _signature_params(fn)
    return accepts_kw or ("job_id" in params and "kind" in params)


def _invoke_client_sync(
    client: Any,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    output_contract: Any = None,
    output_limit: int | None = None,
) -> Any:
    target = _unwrap_client(client)
    fn = getattr(target, "complete_json", None) or client.complete_json
    kwargs = _build_call_kwargs(
        fn, job_id=job_id, kind=kind, output_contract=output_contract, output_limit=output_limit
    )
    return client.complete_json(system, user, **kwargs)


async def _invoke_client_async(
    client: Any,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    output_contract: Any = None,
    output_limit: int | None = None,
) -> Any:
    target = _unwrap_client(client)
    if hasattr(client, "acomplete_json") and "complete_json" not in getattr(client, "__dict__", {}):
        fn = getattr(target, "acomplete_json", None) or getattr(client, "acomplete_json")
        kwargs = _build_call_kwargs(
            fn, job_id=job_id, kind=kind, output_contract=output_contract, output_limit=output_limit
        )
        return await client.acomplete_json(system, user, **kwargs)
    if hasattr(client, "complete_json"):
        fn = getattr(target, "complete_json", None) or getattr(client, "complete_json")
        kwargs = _build_call_kwargs(
            fn, job_id=job_id, kind=kind, output_contract=output_contract, output_limit=output_limit
        )
        res = client.complete_json(system, user, **kwargs)
        return await res if inspect.isawaitable(res) else res
    if callable(client):
        fn = target if callable(target) else client
        kwargs = _build_call_kwargs(
            fn, job_id=job_id, kind=kind, output_contract=output_contract, output_limit=output_limit
        )
        res = client(system, user, **kwargs)
        return await res if inspect.isawaitable(res) else res
    raise TypeError("Client must expose complete_json, acomplete_json, or be callable")


def _recorded_kind(conn, op: dict, origin: str) -> str:
    recorded_kind = op.get("kind") or ""
    if not recorded_kind and has_table(conn, "calls"):
        recorded = row(conn, "SELECT kind FROM calls WHERE call_id=?", (origin,))
        recorded_kind = recorded["kind"] if recorded else ""
    return recorded_kind


def _operation_matches_call(
    conn,
    op: dict | None,
    op_id: str,
    *,
    is_wrapped: bool,
    job_id: str,
    kind: str,
    system: str,
    user: str,
) -> bool:
    if not op:
        return False
    req = op.get("request") or {}
    if req.get("system") != system or req.get("user") != user:
        return False
    if op.get("job_id") != job_id and get_continuation(conn, op_id, job_id) is None:
        return False
    if not is_wrapped and _recorded_kind(conn, op, op_id) != kind:
        return False
    return True


def _resolve_operation_id(
    client: Any,
    candidate_op_id: str | None,
    *,
    job_id: str,
    kind: str,
    system: str,
    user: str,
) -> str | None:
    target = _unwrap_client(client)
    if not _has_db_profile(target):
        return candidate_op_id
    conn = target.db.conn
    if not has_table(conn, "execution_operations"):
        return candidate_op_id
    is_wrapped = target is not client
    operations = OperationService(conn)
    if candidate_op_id:
        op = operations.get(candidate_op_id)
        if _operation_matches_call(
            conn,
            op,
            candidate_op_id,
            is_wrapped=is_wrapped,
            job_id=job_id,
            kind=kind,
            system=system,
            user=user,
        ):
            return candidate_op_id

    op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
    has_kind_col = "kind" in op_cols
    if not is_wrapped and has_kind_col:
        direct = rows(
            conn,
            "SELECT operation_id FROM execution_operations WHERE job_id=? AND kind=? ORDER BY rowid DESC",
            (job_id, kind),
        )
    else:
        direct = rows(
            conn,
            "SELECT operation_id FROM execution_operations WHERE job_id=? ORDER BY rowid DESC",
            (job_id,),
        )
    candidate_ids = [item["operation_id"] for item in direct]
    if has_table(conn, "execution_commands"):
        for cmd in rows(
            conn,
            "SELECT result_json FROM execution_commands WHERE kind='operation_continuation' "
            "AND json_extract(result_json,'$.job_id')=? ORDER BY rowid DESC",
            (job_id,),
        ):
            if cmd.get("result_json"):
                op_id = json.loads(cmd["result_json"]).get("operation_id")
                if op_id and op_id not in candidate_ids:
                    candidate_ids.append(op_id)
    if has_table(conn, "execution_continuations"):
        for cont in rows(
            conn,
            "SELECT operation_id FROM execution_continuations WHERE job_id=? ORDER BY rowid DESC",
            (job_id,),
        ):
            op_id = cont.get("operation_id")
            if op_id and op_id not in candidate_ids:
                candidate_ids.append(op_id)

    for cand_id in candidate_ids:
        op = operations.get(cand_id)
        if _operation_matches_call(
            conn,
            op,
            cand_id,
            is_wrapped=is_wrapped,
            job_id=job_id,
            kind=kind,
            system=system,
            user=user,
        ):
            return cand_id
    return None


def _mark_repair_job_done(client: Any, repair_job_id: str | None) -> None:
    target = _unwrap_client(client)
    if not repair_job_id or getattr(target, "db", None) is None or not hasattr(target.db, "conn"):
        return
    conn = target.db.conn
    if not has_table(conn, "jobs"):
        return
    with transaction(conn):
        conn.execute(
            "UPDATE jobs SET status='done', finished_at=COALESCE(finished_at, ?) "
            "WHERE job_id=? AND status='running'",
            (now(), repair_job_id),
        )


def _record_processing_hop(client, origin: str, op: dict, *, processor_version: str, child_op: str) -> None:
    target = _unwrap_client(client)
    if not (child_op and getattr(target, "db", None) is not None and hasattr(target.db, "conn") and op.get("raw")):
        return
    proc_id = "process-" + digest([origin, op["raw"]["raw_id"], processor_version])[:32]
    stamp = now()
    proc_record = {
        "processing_id": proc_id,
        "operation_id": origin,
        "raw_id": op["raw"]["raw_id"],
        "processor_version": processor_version,
        "status": "valid",
        "result_json": canonical({"correction_operation_id": child_op, "number": 1}),
        "error_code": None,
        "error": None,
        "created_at": stamp,
    }
    with transaction(target.db.conn):
        target.db.conn.execute(
            "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                f"processing:{origin}:{op['raw']['raw_id']}:{processor_version}",
                op["request_hash"],
                "operation_processing",
                op["execution_id"],
                canonical(proc_record),
                stamp,
            ),
        )


def _prepare_db_truncation_retry(
    client,
    origin: str | None,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    output_contract: Any,
):
    from ..providers.live import upscale_output_limit
    from ..providers.resilience import compact_truncation_prompt

    target = _unwrap_client(client)
    conn = target.db.conn
    op = OperationService(conn).get(origin) if origin else None
    proc = (op or {}).get("processing") or {}
    if (
        not op
        or not op.get("raw")
        or proc.get("error_code") != "model_output_truncated"
        or op["request"].get("system") != system
        or op["request"].get("user") != user
        or (target is client and _recorded_kind(conn, op, origin) != kind)
    ):
        return None
    OperationService(conn)._binding(op, job_id, publish=False)
    if captured_capacity_failure(conn, op):
        return None
    new_system, new_user, _ = compact_truncation_prompt(system, user)
    active_profile = op.get("profile") or getattr(target, "profile", None)
    current_limit = (op.get("prepared") or {}).get("output_limit")
    upscaled_limit = upscale_output_limit(active_profile, current_limit)
    primary_profile = getattr(target, "profile", None)
    if upscaled_limit is not None and primary_profile is not None and getattr(target, "fallback_profiles", ()):
        from ..domain.live import ModelProfile
        from ..providers.live import MAXIMUM_POLICIES
        from ..providers.resilience import DEFAULT_CIRCUIT_BREAKER

        primary_prof = (
            primary_profile
            if isinstance(primary_profile, ModelProfile)
            else ModelProfile.model_validate(primary_profile)
        )
        active_prof = (
            active_profile
            if isinstance(active_profile, ModelProfile)
            else ModelProfile.model_validate(active_profile)
        )
        if primary_prof.profile_id != active_prof.profile_id or (
            primary_prof.max_output_tokens != active_prof.max_output_tokens
            or primary_prof.capacity_policy != active_prof.capacity_policy
        ):
            primary_key = primary_prof.profile_id or primary_prof.base_url
            if not DEFAULT_CIRCUIT_BREAKER.is_open(primary_key):
                if primary_prof.capacity_policy in MAXIMUM_POLICIES:
                    upscaled_limit = None
                elif primary_prof.max_output_tokens is not None and upscaled_limit > primary_prof.max_output_tokens:
                    capped = int(primary_prof.max_output_tokens)
                    if isinstance(current_limit, int) and capped <= current_limit:
                        upscaled_limit = None
                    else:
                        upscaled_limit = capped
    orig_contract = op["request"].get("output_contract") or (
        output_contract.model_dump(mode="json", by_alias=True) if isinstance(output_contract, OutputContract) else output_contract
    )
    trunc_contract = OutputContract.model_validate(orig_contract) if orig_contract else None
    context = require_job(conn, job_id)
    child = "job-trunc-" + digest([origin, 1])[:24]
    with transaction(conn):
        if not row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (child,)):
            payload = {"truncation_of": origin, "number": 1}
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (child, "execution", "truncation_retry", "technical_repair", "running", canonical(payload), digest(payload), 1, now()),
            )
            RuntimeService(conn).bind_job(child, context["execution_id"], parent_job_id=job_id)
    return op, child, new_system, new_user, trunc_contract, upscaled_limit


def _prepare_db_diff_repair(
    client,
    error: BaseException,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    output_contract: Any,
    origin: str | None = None,
):
    target = _unwrap_client(client)
    conn = target.db.conn
    diff = _validation_diff(error)
    origin = _resolve_operation_id(
        client,
        origin or _get_last_call_id(client),
        job_id=job_id,
        kind=kind,
        system=system,
        user=user,
    )
    op = OperationService(conn).get(origin) if origin else None
    if not op or not op.get("raw") or op["request"].get("system") != system or op["request"].get("user") != user:
        return None
    if target is client and _recorded_kind(conn, op, origin) != kind:
        return None
    OperationService(conn)._binding(op, job_id, publish=False)
    if captured_capacity_failure(conn, op):
        return None
    orig_contract = op["request"].get("output_contract") or (
        output_contract.model_dump(mode="json", by_alias=True) if isinstance(output_contract, OutputContract) else output_contract
    )
    if not orig_contract or not _contract_allows_repair(orig_contract):
        return None
    raw_content = _extract_raw_assistant_content(op)
    checklist = [
        f"MUST FIX: {item.get('message') or item}"
        for item in (diff.get("errors") or [])
    ]
    if raw_content and orig_contract and isinstance(orig_contract.get("schema"), Mapping):
        schema_props = set((orig_contract["schema"].get("properties") or {}).keys())
        schema_req = set(orig_contract["schema"].get("required") or ())
        try:
            parsed_raw = _clean_json_payload(raw_content)
        except Exception:
            parsed_raw = None
        if isinstance(parsed_raw, Mapping) and schema_req:
            missing_top_req = schema_req - set(parsed_raw.keys())
            if missing_top_req:
                for parent_k, child_v in parsed_raw.items():
                    if not isinstance(child_v, Mapping):
                        continue
                    trapped_req = sorted(missing_top_req & set(child_v.keys()))
                    if trapped_req:
                        trapped_all = sorted((schema_props - set(parsed_raw.keys())) & set(child_v.keys()))
                        checklist.append(
                            f"NESTING ERROR: Top-level fields {trapped_all} (including required {trapped_req}) "
                            f"were accidentally nested inside '{parent_k}'. Close the '{parent_k}' JSON object "
                            f"and move those fields to the root JSON object."
                        )
    material = {
        "protocol": PROTOCOL,
        "origin_operation_id": origin,
        "correction_number": 1,
        "errors": diff["errors"],
        **({"original_output": raw_content} if raw_content else {"original_user": user[:16000]}),
        **({"diagnostics": diff["diagnostics"]} if "diagnostics" in diff else {}),
        **({"schema": orig_contract["schema"]} if orig_contract else {}),
        # Placed alphabetically after `original_output` and `schema` so large payloads do not
        # push the required fixes out of the model's recency attention window.
        "validation_fix_checklist": checklist,
    }
    child_contract = (
        OutputContract(
            role="output_correction",
            schema=orig_contract["schema"],
            semantic_validator=orig_contract["semantic_validator"],
        )
        if orig_contract
        else None
    )
    context = require_job(conn, job_id)
    child = "job-correct-" + digest([origin, 1])[:24]
    with transaction(conn):
        if not row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (child,)):
            payload = {"correction_of": origin, "number": 1}
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (child, "execution", "output_correction", "technical_repair", "running", canonical(payload), digest(payload), 1, now()),
            )
            RuntimeService(conn).bind_job(child, context["execution_id"], parent_job_id=job_id)
    return origin, op, child, material, child_contract


def complete_validated(
    client,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    validator,
    output_contract=None,
    allow_truncation_retry: bool = True,
):
    """Run client.complete_json, handle <=1 bounded truncation retry, validate, and run <=1 diff repair."""
    target = _unwrap_client(client)
    active_system = system
    active_user = user
    active_job_id = job_id
    origin_call_id: str | None = None
    active_op_id: str | None = None

    try:
        try:
            raw = _invoke_client_sync(client, system, user, job_id=job_id, kind=kind, output_contract=output_contract)
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            active_op_id = origin_call_id
        except FrameworkError as trunc_err:
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            active_op_id = origin_call_id
            if trunc_err.code != "model_output_truncated" or not allow_truncation_retry:
                raise
            if _has_db_profile(target):
                prepared = _prepare_db_truncation_retry(
                    client, origin_call_id, system, user, job_id=job_id, kind=kind, output_contract=output_contract
                )
                if prepared is None:
                    raise
                origin_op, trunc_job, new_system, new_user, trunc_contract, upscaled_limit = prepared
                trunc_op = None
                call2_error: BaseException | None = None
                try:
                    with job_scope(target.db, trunc_job, reference_existing=True):
                        raw = _invoke_client_sync(
                            client,
                            new_system,
                            new_user,
                            job_id=trunc_job,
                            kind=kind,
                            output_contract=trunc_contract,
                            output_limit=upscaled_limit,
                        )
                except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as exc:
                    call2_error = exc
                finally:
                    trunc_op = _resolve_operation_id(
                        client,
                        _get_last_call_id(client),
                        job_id=trunc_job,
                        kind=kind,
                        system=new_system,
                        user=new_user,
                    )
                    current_call_id = _get_last_call_id(client)
                    if origin_call_id is not None and current_call_id in {None, origin_call_id, trunc_op}:
                        _set_last_call_id(client, origin_call_id)
                if (
                    trunc_op
                    and trunc_op != origin_call_id
                    and (call2_error is None or not _is_non_repairable_error(call2_error))
                ):
                    op_trunc = OperationService(target.db.conn).get(trunc_op)
                    if (
                        op_trunc
                        and op_trunc.get("raw")
                        and (op_trunc.get("processing") or {}).get("error_code") != "model_output_truncated"
                    ):
                        _record_processing_hop(
                            client,
                            origin_call_id,
                            origin_op,
                            processor_version=f"{TRUNCATION_PROTOCOL}:1",
                            child_op=trunc_op,
                        )
                        active_system = new_system
                        active_user = new_user
                        active_job_id = trunc_job
                        active_op_id = trunc_op
                if call2_error is not None:
                    raise call2_error
            elif _supports_job_kind(client, prefer_async=False):
                from ..providers.resilience import compact_truncation_prompt

                new_system, new_user, _ = compact_truncation_prompt(system, user)
                raw = _invoke_client_sync(
                    client,
                    new_system,
                    new_user,
                    job_id=f"{job_id}-trunc-1",
                    kind=kind,
                    output_contract=output_contract,
                )
            else:
                raise
        validated_p1 = validator(_clean_json_payload(raw))
        if active_job_id != job_id:
            _mark_repair_job_done(client, active_job_id)
        return validated_p1
    except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as error:
        if _is_non_repairable_error(error):
            raise
        if output_contract is not None and not _contract_allows_repair(output_contract):
            raise
        if not _has_db_profile(target):
            raise
        if origin_call_id is None:
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            if active_op_id is None:
                active_op_id = origin_call_id
        restore_id = origin_call_id
        try:
            plan = _prepare_db_diff_repair(
                client,
                error,
                active_system,
                active_user,
                job_id=active_job_id,
                kind=kind,
                output_contract=output_contract,
                origin=active_op_id,
            )
            if plan is None:
                raise
            origin, op, child, material, child_contract = plan
            child_op = None
            try:
                with job_scope(target.db, child, reference_existing=True):
                    repaired = _invoke_client_sync(
                        client,
                        _REPAIR_SYSTEM,
                        canonical(material),
                        job_id=child,
                        kind="output_correction",
                        output_contract=child_contract,
                    )
            finally:
                child_op = _resolve_operation_id(
                    client,
                    _get_last_call_id(client),
                    job_id=child,
                    kind="output_correction",
                    system=_REPAIR_SYSTEM,
                    user=canonical(material),
                )
                restore_target = restore_id or origin
                current_call_id = _get_last_call_id(client)
                if restore_target is not None and current_call_id in {
                    None,
                    active_op_id,
                    origin_call_id,
                    restore_id,
                    origin,
                    child_op,
                }:
                    _set_last_call_id(client, restore_target)
        except Exception:
            current_call_id = _get_last_call_id(client)
            if restore_id is not None and current_call_id in {None, active_op_id, origin_call_id, restore_id}:
                _set_last_call_id(client, restore_id)
            raise
        try:
            validated = validator(_clean_json_payload(repaired))
        except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as second_err:
            if _is_non_repairable_error(second_err):
                raise
            raise FrameworkError(
                "output_contract_blocked", f"Output invalid after 1 bounded repair: {second_err}", classification="schema"
            ) from second_err
        _record_processing_hop(
            client, origin, op, processor_version=f"{PROTOCOL}:1", child_op=child_op
        )
        if active_job_id != job_id:
            _mark_repair_job_done(client, active_job_id)
        _mark_repair_job_done(client, child)
        return validated


async def acomplete_validated(
    client,
    system: str,
    user: str,
    *,
    job_id: str,
    kind: str,
    validator,
    output_contract=None,
    allow_truncation_retry: bool = True,
):
    """Async counterpart to complete_validated with bounded truncation retry and <=1 diff repair."""
    target = _unwrap_client(client)
    active_system = system
    active_user = user
    active_job_id = job_id
    origin_call_id: str | None = None
    active_op_id: str | None = None

    try:
        try:
            raw = await _invoke_client_async(
                client, system, user, job_id=job_id, kind=kind, output_contract=output_contract
            )
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            active_op_id = origin_call_id
        except FrameworkError as trunc_err:
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            active_op_id = origin_call_id
            if trunc_err.code != "model_output_truncated" or not allow_truncation_retry:
                raise
            if _has_db_profile(target):
                prepared = _prepare_db_truncation_retry(
                    client, origin_call_id, system, user, job_id=job_id, kind=kind, output_contract=output_contract
                )
                if prepared is None:
                    raise
                origin_op, trunc_job, new_system, new_user, trunc_contract, upscaled_limit = prepared
                trunc_op = None
                call2_error: BaseException | None = None
                try:
                    with job_scope(target.db, trunc_job, reference_existing=True):
                        raw = await _invoke_client_async(
                            client,
                            new_system,
                            new_user,
                            job_id=trunc_job,
                            kind=kind,
                            output_contract=trunc_contract,
                            output_limit=upscaled_limit,
                        )
                except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as exc:
                    call2_error = exc
                finally:
                    trunc_op = _resolve_operation_id(
                        client,
                        _get_last_call_id(client),
                        job_id=trunc_job,
                        kind=kind,
                        system=new_system,
                        user=new_user,
                    )
                    current_call_id = _get_last_call_id(client)
                    if origin_call_id is not None and current_call_id in {None, origin_call_id, trunc_op}:
                        _set_last_call_id(client, origin_call_id)
                if (
                    trunc_op
                    and trunc_op != origin_call_id
                    and (call2_error is None or not _is_non_repairable_error(call2_error))
                ):
                    op_trunc = OperationService(target.db.conn).get(trunc_op)
                    if (
                        op_trunc
                        and op_trunc.get("raw")
                        and (op_trunc.get("processing") or {}).get("error_code") != "model_output_truncated"
                    ):
                        _record_processing_hop(
                            client,
                            origin_call_id,
                            origin_op,
                            processor_version=f"{TRUNCATION_PROTOCOL}:1",
                            child_op=trunc_op,
                        )
                        active_system = new_system
                        active_user = new_user
                        active_job_id = trunc_job
                        active_op_id = trunc_op
                if call2_error is not None:
                    raise call2_error
            elif _supports_job_kind(client, prefer_async=True):
                from ..providers.resilience import compact_truncation_prompt

                new_system, new_user, _ = compact_truncation_prompt(system, user)
                raw = await _invoke_client_async(
                    client,
                    new_system,
                    new_user,
                    job_id=f"{job_id}-trunc-1",
                    kind=kind,
                    output_contract=output_contract,
                )
            else:
                raise
        validated_p1 = validator(_clean_json_payload(raw))
        if active_job_id != job_id:
            _mark_repair_job_done(client, active_job_id)
        return validated_p1
    except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as error:
        if _is_non_repairable_error(error):
            raise
        if output_contract is not None and not _contract_allows_repair(output_contract):
            raise
        if not _has_db_profile(target):
            raise
        if origin_call_id is None:
            _clear_wrapper_last_call_id(client)
            origin_call_id = _resolve_operation_id(
                client,
                _get_last_call_id(client),
                job_id=job_id,
                kind=kind,
                system=system,
                user=user,
            )
            if active_op_id is None:
                active_op_id = origin_call_id
        restore_id = origin_call_id
        try:
            plan = _prepare_db_diff_repair(
                client,
                error,
                active_system,
                active_user,
                job_id=active_job_id,
                kind=kind,
                output_contract=output_contract,
                origin=active_op_id,
            )
            if plan is None:
                raise
            origin, op, child, material, child_contract = plan
            child_op = None
            try:
                with job_scope(target.db, child, reference_existing=True):
                    repaired = await _invoke_client_async(
                        client,
                        _REPAIR_SYSTEM,
                        canonical(material),
                        job_id=child,
                        kind="output_correction",
                        output_contract=child_contract,
                    )
            finally:
                child_op = _resolve_operation_id(
                    client,
                    _get_last_call_id(client),
                    job_id=child,
                    kind="output_correction",
                    system=_REPAIR_SYSTEM,
                    user=canonical(material),
                )
                restore_target = restore_id or origin
                current_call_id = _get_last_call_id(client)
                if restore_target is not None and current_call_id in {
                    None,
                    active_op_id,
                    origin_call_id,
                    restore_id,
                    origin,
                    child_op,
                }:
                    _set_last_call_id(client, restore_target)
        except Exception:
            current_call_id = _get_last_call_id(client)
            if restore_id is not None and current_call_id in {None, active_op_id, origin_call_id, restore_id}:
                _set_last_call_id(client, restore_id)
            raise
        try:
            validated = validator(_clean_json_payload(repaired))
        except (OutputIssue, ValidationError, json.JSONDecodeError, ValueError, FrameworkError) as second_err:
            if _is_non_repairable_error(second_err):
                raise
            raise FrameworkError(
                "output_contract_blocked", f"Output invalid after 1 bounded repair: {second_err}", classification="schema"
            ) from second_err
        _record_processing_hop(
            client, origin, op, processor_version=f"{PROTOCOL}:1", child_op=child_op
        )
        if active_job_id != job_id:
            _mark_repair_job_done(client, active_job_id)
        _mark_repair_job_done(client, child)
        return validated


@memoized_read
def consumed_output_receipt(conn, origin_operation_id: str, *, job_id: str | None = None) -> dict:
    from .output import processed_receipt

    current_id = origin_operation_id
    last_fact = None
    last_saved = None
    allowed_versions = {f"{TRUNCATION_PROTOCOL}:1", f"{PROTOCOL}:1"}
    for _ in range(2):
        matching = [
            item for item in list_processing_for_operation(conn, current_id)
            if item.get("processor_version") in allowed_versions and item.get("status") == "valid"
        ]
        if not matching:
            break
        saved = matching[-1]
        if not saved.get("result_json"):
            break
        fact = json.loads(saved["result_json"])
        child_id = fact.get("correction_operation_id")
        if not isinstance(child_id, str) or child_id == current_id:
            break
        if job_id and current_id == origin_operation_id:
            operations = OperationService(conn)
            operations._binding(operations._operation(origin_operation_id), job_id, publish=False)
        current_id = child_id
        last_fact = fact
        last_saved = saved
    if last_saved is not None and current_id != origin_operation_id:
        receipt = processed_receipt(conn, current_id)
        return {
            **receipt,
            "origin_operation_id": origin_operation_id,
            "correction_operation_id": current_id,
            "correction_number": last_fact.get("number", 1),
            "correction_receipt_id": last_saved["processing_id"],
        }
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
    has_valid = any(h["status"] == "valid" for h in history)
    consumer_valid = False
    if has_valid:
        try:
            consumed_output_receipt(conn, operation_id)
            consumer_valid = True
        except FrameworkError:
            consumer_valid = False
    return {
        "status": "corrected_pending_consumer" if has_valid else "available_to_original_consumer",
        "remaining_attempts": max(0, 1 - len(history)),
        "history": history,
        "scientific_qualification": "not_granted",
        **({"consumer_valid": consumer_valid} if has_valid else {}),
    }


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
