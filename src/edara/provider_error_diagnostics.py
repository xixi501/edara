from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Mapping, Sequence
from edara.artifacts import atomic_write_json, read_json_object
from edara.errors import ArtifactValidationError

REQUEST_ENVELOPE_SCHEMA = "edara.llm-request-envelope/v1"


PROVIDER_ERROR_DIAGNOSTIC_SCHEMA = "edara.provider-error-diagnostic/v1"


PROVIDER_ERROR_ROOT = Path("control/provider_errors")


MAX_RESPONSE_BODY_SAMPLE_BYTES = 65_536


_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _nonnegative_int(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def request_envelope(payload: Mapping[str, object], encoded: bytes) -> dict[str, object]:
    messages = payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        raise ArtifactValidationError("LLM request messages are invalid.")
    roles: list[str] = []
    content_sizes: list[int] = []
    for message in messages:
        if not isinstance(message, Mapping):
            raise ArtifactValidationError("LLM request message is invalid.")
        role = message.get("role")
        content = message.get("content")
        if not isinstance(role, str) or not isinstance(content, str):
            raise ArtifactValidationError("LLM request message fields are invalid.")
        roles.append(role)
        content_sizes.append(len(content.encode("utf-8")))
    response_format = payload.get("response_format")
    response_format_type = None
    if response_format is not None:
        if not isinstance(response_format, Mapping):
            raise ArtifactValidationError("LLM response format is invalid.")
        raw_type = response_format.get("type")
        if not isinstance(raw_type, str) or not raw_type:
            raise ArtifactValidationError("LLM response format type is invalid.")
        response_format_type = raw_type
    envelope = {
        "schema_version": REQUEST_ENVELOPE_SCHEMA,
        "request_sha256": _sha256(encoded),
        "request_size_bytes": len(encoded),
        "request_field_names": sorted(str(name) for name in payload),
        "message_count": len(messages),
        "message_roles": roles,
        "message_content_size_bytes": content_sizes,
        "model": payload.get("model"),
        "max_tokens": payload.get("max_tokens"),
        "temperature": payload.get("temperature"),
        "response_format_type": response_format_type,
        "stream": payload.get("stream", False),
    }
    return validate_request_envelope(envelope)


def validate_request_envelope(payload: Mapping[str, object]) -> dict[str, object]:
    expected = {
        "max_tokens",
        "message_content_size_bytes",
        "message_count",
        "message_roles",
        "model",
        "request_field_names",
        "request_sha256",
        "request_size_bytes",
        "response_format_type",
        "schema_version",
        "stream",
        "temperature",
    }
    if set(payload) != expected or payload.get("schema_version") != REQUEST_ENVELOPE_SCHEMA:
        raise ArtifactValidationError("LLM request envelope fields or schema are invalid.")
    digest = payload.get("request_sha256")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise ArtifactValidationError("LLM request envelope digest is invalid.")
    if not _nonnegative_int(payload.get("request_size_bytes")):
        raise ArtifactValidationError("LLM request envelope size is invalid.")
    fields = payload.get("request_field_names")
    if (
        not isinstance(fields, list)
        or any(not isinstance(item, str) or not item for item in fields)
        or fields != sorted(set(fields))
    ):
        raise ArtifactValidationError("LLM request field names are invalid.")
    count = payload.get("message_count")
    roles = payload.get("message_roles")
    sizes = payload.get("message_content_size_bytes")
    if (
        not _nonnegative_int(count)
        or not isinstance(roles, list)
        or not isinstance(sizes, list)
        or len(roles) != count
        or len(sizes) != count
        or any(not isinstance(item, str) or not item for item in roles)
        or any(not _nonnegative_int(item) for item in sizes)
    ):
        raise ArtifactValidationError("LLM request message metadata is invalid.")
    if not isinstance(payload.get("model"), str) or not payload["model"]:
        raise ArtifactValidationError("LLM request model is invalid.")
    if not _nonnegative_int(payload.get("max_tokens")) or payload["max_tokens"] == 0:
        raise ArtifactValidationError("LLM request token limit is invalid.")
    temperature = payload.get("temperature")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise ArtifactValidationError("LLM request temperature is invalid.")
    response_format = payload.get("response_format_type")
    if response_format is not None and (
        not isinstance(response_format, str) or not response_format
    ):
        raise ArtifactValidationError("LLM request response format is invalid.")
    if not isinstance(payload.get("stream"), bool):
        raise ArtifactValidationError("LLM request stream flag is invalid.")
    return dict(payload)


def response_body_sample(error: object) -> tuple[bytes | None, bool | None]:
    read = getattr(error, "read", None)
    if not callable(read):
        return None, None
    try:
        sample = read(MAX_RESPONSE_BODY_SAMPLE_BYTES + 1)
    except Exception:
        return None, None
    if not isinstance(sample, bytes):
        return None, None
    return sample[:MAX_RESPONSE_BODY_SAMPLE_BYTES], len(sample) > MAX_RESPONSE_BODY_SAMPLE_BYTES


def build_provider_error_diagnostic(
    *,
    call_id: str,
    base_url: str,
    model: str,
    error_category: str,
    http_status: int,
    envelope: Mapping[str, object],
    response_header_names: Sequence[str],
    body_sample: bytes | None,
    body_truncated: bool | None,
) -> dict[str, object]:
    payload = {
        "schema_version": PROVIDER_ERROR_DIAGNOSTIC_SCHEMA,
        "call_id": call_id,
        "provider_sha256": _sha256(base_url.encode("utf-8")),
        "model": model,
        "error_category": error_category,
        "http_status": http_status,
        "request_envelope": dict(envelope),
        "response_header_names": sorted(set(response_header_names)),
        "response_body_sample_sha256": (
            _sha256(body_sample) if body_sample is not None else None
        ),
        "response_body_sample_size_bytes": (
            len(body_sample) if body_sample is not None else None
        ),
        "response_body_truncated": body_truncated,
    }
    return validate_provider_error_diagnostic(payload)


def validate_provider_error_diagnostic(
    payload: Mapping[str, object],
) -> dict[str, object]:
    expected = {
        "call_id",
        "error_category",
        "http_status",
        "model",
        "provider_sha256",
        "request_envelope",
        "response_body_sample_sha256",
        "response_body_sample_size_bytes",
        "response_body_truncated",
        "response_header_names",
        "schema_version",
    }
    if (
        set(payload) != expected
        or payload.get("schema_version") != PROVIDER_ERROR_DIAGNOSTIC_SCHEMA
    ):
        raise ArtifactValidationError(
            "Provider-error diagnostic fields or schema are invalid."
        )
    call_id = payload.get("call_id")
    if not isinstance(call_id, str) or not call_id.startswith("call-"):
        raise ArtifactValidationError("Provider-error call identity is invalid.")
    for field in ("provider_sha256", "response_body_sample_sha256"):
        value = payload.get(field)
        if value is not None and (
            not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None
        ):
            raise ArtifactValidationError(f"Provider-error {field} is invalid.")
    if not isinstance(payload.get("model"), str) or not payload["model"]:
        raise ArtifactValidationError("Provider-error model is invalid.")
    if not isinstance(payload.get("error_category"), str) or not payload["error_category"]:
        raise ArtifactValidationError("Provider-error category is invalid.")
    status = payload.get("http_status")
    if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status <= 599:
        raise ArtifactValidationError("Provider-error HTTP status is invalid.")
    validate_request_envelope(payload.get("request_envelope", {}))
    headers = payload.get("response_header_names")
    if (
        not isinstance(headers, list)
        or any(not isinstance(item, str) or not item for item in headers)
        or headers != sorted(set(headers))
    ):
        raise ArtifactValidationError("Provider-error header names are invalid.")
    sample_size = payload.get("response_body_sample_size_bytes")
    truncated = payload.get("response_body_truncated")
    sample_hash = payload.get("response_body_sample_sha256")
    if sample_hash is None:
        if sample_size is not None or truncated is not None:
            raise ArtifactValidationError("Provider-error body metadata is inconsistent.")
    elif (
        not _nonnegative_int(sample_size)
        or sample_size > MAX_RESPONSE_BODY_SAMPLE_BYTES
        or not isinstance(truncated, bool)
    ):
        raise ArtifactValidationError("Provider-error body metadata is invalid.")
    return dict(payload)


def diagnostic_path(call_id: str) -> Path:
    return PROVIDER_ERROR_ROOT / f"{call_id}.json"


def write_provider_error_diagnostic(
    run_dir: Path, payload: Mapping[str, object]
) -> dict[str, object]:
    validated = validate_provider_error_diagnostic(payload)
    path = run_dir / diagnostic_path(str(validated["call_id"]))
    if path.exists():
        existing = validate_provider_error_diagnostic(read_json_object(path))
        if existing != validated:
            raise ArtifactValidationError("Provider-error diagnostic is immutable.")
        return existing
    atomic_write_json(path, validated)
    return validated


def run_dir_from_budget_receipt(receipt_path: Path) -> Path | None:
    path = receipt_path.resolve()
    if (
        path.name != "llm-budget-receipt.json"
        or path.parent.name != "development"
        or path.parent.parent.name != "control"
    ):
        return None
    return path.parents[2]


def load_provider_error_diagnostics(run_dir: Path) -> list[dict[str, object]]:
    root = run_dir / PROVIDER_ERROR_ROOT
    if not root.exists():
        return []
    return [
        validate_provider_error_diagnostic(read_json_object(path))
        for path in sorted(root.glob("call-*.json"))
    ]


__all__ = [
    "MAX_RESPONSE_BODY_SAMPLE_BYTES",
    "PROVIDER_ERROR_DIAGNOSTIC_SCHEMA",
    "PROVIDER_ERROR_ROOT",
    "REQUEST_ENVELOPE_SCHEMA",
    "build_provider_error_diagnostic",
    "diagnostic_path",
    "load_provider_error_diagnostics",
    "request_envelope",
    "response_body_sample",
    "run_dir_from_budget_receipt",
    "validate_provider_error_diagnostic",
    "validate_request_envelope",
    "write_provider_error_diagnostic",
]
