"""Lightweight live preflight probe for arbitrary OpenAI-compatible model endpoints.

Verifies structured-output wire mode (json_schema -> json_object -> prompt) and
optional parameter compatibility (temperature=0 vs 0.1, thinking/reasoning_effort)
without persisting credentials or modifying execution ledgers.
"""
from __future__ import annotations

import asyncio
import json
import os
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

import httpx

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..providers.live import _endpoint, omits_custom_temperature, output_token_param_name, transport_timeout


PROBE_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}

_PROBE_MESSAGES = [
    {
        "role": "system",
        "content": (
            'Return strictly one raw JSON object {"ok": true} with no Markdown, '
            "code fences, or extra keys."
        ),
    },
    {"role": "user", "content": 'Respond with {"ok": true}.'},
]


def _extract_error_text(body_bytes: bytes) -> str:
    text = body_bytes.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])[:300]
            if err:
                return str(err)[:300]
    except ValueError:
        pass
    return text[:300]


def _extract_content_json(body_bytes: bytes) -> dict | None:
    try:
        parsed = json.loads(body_bytes.decode("utf-8"))
        choices = parsed.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return None
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 3 and lines[-1].strip() == "```":
                text = "\n".join(lines[1:-1]).strip()
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError, KeyError):
        return None


async def _default_send(endpoint: str, headers: dict[str, str], body: dict[str, Any], timeout_seconds: float):
    async with httpx.AsyncClient(timeout=transport_timeout(timeout_seconds, max_read_seconds=timeout_seconds)) as client:
        response = await client.post(endpoint, headers=headers, json=body)
        return response.status_code, response.content


def _probe_body(model: str, mode: str, parameters: dict[str, Any]) -> dict[str, Any]:
    opts = {k: deepcopy(v) for k, v in parameters.items() if k not in {"response_format", "tool_choice", "parallel_tool_calls"}}
    token_param = output_token_param_name(model)
    raw_limit = opts.pop("max_completion_tokens", opts.pop("max_tokens", None))
    opts[token_param] = min(int(raw_limit or 64), 1024)
    if omits_custom_temperature(model) and opts.get("temperature") not in {None, 1, 1.0}:
        opts.pop("temperature", None)
    body: dict[str, Any] = {
        "model": model,
        "messages": _PROBE_MESSAGES,
        "stream": False,
        **opts,
    }
    if mode == "json_schema":
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "edara_probe", "strict": True, "schema": PROBE_SCHEMA},
        }
    elif mode == "json_object":
        body["response_format"] = {"type": "json_object"}
    return body


def _adapt_parameters_on_400(params: dict[str, Any], err_text: str) -> tuple[dict[str, Any], list[str]]:
    lower = err_text.casefold()
    updated = deepcopy(params)
    notes: list[str] = []
    if "temperature" in lower:
        if updated.get("temperature") == 0:
            updated["temperature"] = 0.1
            notes.append("temperature_adjusted_to_0.1")
        elif updated.get("temperature") not in {None, 1, 1.0}:
            updated["temperature"] = 1.0
            notes.append("temperature_adjusted_to_1.0")
        elif "temperature" in updated:
            updated.pop("temperature", None)
            notes.append("stripped_temperature")
    adaptive_required = (
        "adaptive thinking" in lower
        or ("thinking" in lower and ("disabled" in lower or "not allowed" in lower or "required" in lower))
        or ("reasoning" in lower and "none" in lower and ("not allowed" in lower or "invalid" in lower))
    )
    if adaptive_required and ("thinking" in updated or updated.get("reasoning_effort") == "none"):
        # Models requiring adaptive thinking (e.g. MiniMax-M3.1-Flash) reject thinking=disabled / reasoning_effort=none.
        # Step down to bounded reasoning_effort="low" instead of omitting it (which can trigger unbounded 16k+ thinking).
        updated.pop("thinking", None)
        updated["reasoning_effort"] = "low"
        notes.append("stepped_thinking_to_low")
        return updated, notes
    if "thinking" in lower and "thinking" in updated:
        updated.pop("thinking", None)
        notes.append("stripped_thinking")
    if "reasoning_effort" in lower and "reasoning_effort" in updated:
        if updated.get("reasoning_effort") == "none":
            updated["reasoning_effort"] = "low"
            notes.append("stepped_reasoning_effort_to_low")
        else:
            updated.pop("reasoning_effort", None)
            notes.append("stripped_reasoning_effort")
    if not notes:
        if any(tok in lower for tok in ("response_format", "json_schema", "json_object")):
            return updated, notes
        # Many gateways return generic/localized HTTP 400 messages (e.g. "[invalid_params]: 请求参数不合法")
        # without naming the rejected field. Strip vendor-specific extensions first, then relax temperature.
        if "thinking" in updated:
            was_disabled = isinstance(updated.get("thinking"), dict) and updated["thinking"].get("type") == "disabled"
            updated.pop("thinking", None)
            if was_disabled and updated.get("reasoning_effort") in {None, "none"}:
                updated["reasoning_effort"] = "low"
                notes.append("stripped_thinking_stepped_low_generic_400")
            else:
                notes.append("stripped_thinking_generic_400")
        elif "reasoning_effort" in updated:
            updated.pop("reasoning_effort", None)
            notes.append("stripped_reasoning_effort_generic_400")
        if not notes and updated.get("temperature") == 0:
            updated["temperature"] = 0.1
            notes.append("temperature_adjusted_to_0.1_generic_400")
        elif not notes and "temperature" in updated:
            updated.pop("temperature", None)
            notes.append("stripped_temperature_generic_400")
    return updated, notes


async def async_probe_structured_capability(
    payload: dict[str, Any],
    *,
    timeout_seconds: float = 20.0,
    send_fn=None,
) -> dict[str, Any]:
    """Async preflight probe for structured output mode and parameter compatibility."""
    from ..ui.profiles import validate_model

    validation = validate_model(payload)
    if not validation["valid"]:
        raise FrameworkError("invalid_profile", "Model profile failed static validation before probe")

    profile = ModelProfile.model_validate(payload)
    endpoint = _endpoint(profile.base_url)
    from .credentials import resolve_credential
    api_key = resolve_credential(profile.credential_env) or os.getenv(profile.credential_env)
    if send_fn is None and not api_key:
        raise FrameworkError(
            "credential_not_configured",
            f"Environment variable {profile.credential_env} is not configured for live probe",
        )
    headers = {
        "Authorization": f"Bearer {api_key or 'probe-fixture'}",
        "Content-Type": "application/json",
    }
    sender = send_fn or _default_send
    base_params = {k: deepcopy(v) for k, v in (profile.parameters or {}).items() if k != "response_format"}
    active_params = deepcopy(base_params)
    attempts: list[dict[str, Any]] = []
    chosen_mode: str | None = None
    verified = False

    for mode in ("json_schema", "json_object", "prompt"):
        for param_round in range(4):
            body = _probe_body(profile.model, mode, active_params)
            try:
                status_code, content = await sender(endpoint, headers, body, timeout_seconds)
            except Exception as exc:
                attempts.append({"mode": mode, "status_code": None, "ok": False, "note": type(exc).__name__})
                break
            if 200 <= status_code < 300:
                parsed = _extract_content_json(content)
                schema_ok = isinstance(parsed, dict) and (
                    mode != "json_schema" or parsed == {"ok": True}
                )
                attempts.append({"mode": mode, "status_code": status_code, "ok": schema_ok,
                                 "note": "parsed_json" if schema_ok else "non_json_or_schema_mismatch"})
                if schema_ok:
                    chosen_mode = mode
                    verified = True
                    break
                break
            err_text = _extract_error_text(content)
            attempts.append({"mode": mode, "status_code": status_code, "ok": False, "note": err_text[:160]})
            if status_code == 400 and param_round < 3:
                adapted, notes = _adapt_parameters_on_400(active_params, err_text)
                if notes:
                    active_params = adapted
                    continue
            break
        if verified:
            break

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if chosen_mode is None:
        chosen_mode = "prompt"
        verified = False
    evidence = (
        f"Live preflight probe verified {chosen_mode} on {profile.model} ({today})"
        if verified
        else f"Preflight probe fell back to prompt mode on {profile.model} ({today})"
    )
    structured_output = {
        "mode": chosen_mode,
        "endpoint": endpoint,
        "evidence": evidence,
        "verified": verified,
    }
    patched = deepcopy(payload)
    patched["structured_output"] = structured_output
    patched["parameters"] = active_params
    if "thinking" not in active_params and "reasoning_effort" not in active_params and "thinking" in base_params:
        patched["reasoning_in_output"] = None
    return {
        "probed": True,
        "verified": verified,
        "mode": chosen_mode,
        "endpoint": endpoint,
        "structured_output": structured_output,
        "recommended_parameters": active_params,
        "attempts": attempts,
        "patched_payload": patched,
    }


def probe_structured_capability(
    payload: dict[str, Any],
    *,
    timeout_seconds: float = 20.0,
    send_fn=None,
) -> dict[str, Any]:
    """Sync preflight probe wrapper for CLI/tests outside an active event loop."""
    return asyncio.run(
        async_probe_structured_capability(payload, timeout_seconds=timeout_seconds, send_fn=send_fn)
    )
