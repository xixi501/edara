"""Frozen identity-probe validation; no network or credential-reading driver."""
from __future__ import annotations
import hashlib
from typing import Mapping
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .provider_failure import RESEARCH_REVIEWER_MODEL
RESEARCH_REVIEWER_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

MODEL_CAPABILITY_PROBE_SCHEMA = "edara.model-capability-probe/v1"


MODEL_CAPABILITY_PROBE_V2_SCHEMA = "edara.model-capability-probe/v2"


def validate_model_capability_probe(value: object) -> dict[str, object]:
    fields = {
        "schema_version",
        "probe_id",
        "created_at",
        "endpoint_id",
        "base_url",
        "configured_model",
        "response_model",
        "api_key_env",
        "response_mode",
        "thinking_mode",
        "temperature",
        "max_tokens",
        "request_sha256",
        "response_sha256",
        "input_tokens",
        "output_tokens",
        "cost_status",
        "status",
        "reason_code",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError("ModelCapabilityProbe fields are invalid.")
    payload = dict(value)
    schema_version = payload["schema_version"]
    if schema_version == MODEL_CAPABILITY_PROBE_SCHEMA:
        expected_thinking_mode = "disabled"
        expected_max_tokens = 128
    elif schema_version == MODEL_CAPABILITY_PROBE_V2_SCHEMA:
        expected_thinking_mode = "provider_default"
        expected_max_tokens = 1024
    else:
        raise ArtifactValidationError("ModelCapabilityProbe schema is invalid.")
    if (
        payload["endpoint_id"] != "zhipu-openai"
        or payload["base_url"] != RESEARCH_REVIEWER_BASE_URL
        or payload["configured_model"] != RESEARCH_REVIEWER_MODEL
        or payload["api_key_env"] != "GLM_API_KEY"
        or payload["response_mode"] not in {"json_object", "prompt_json_only"}
        or payload["thinking_mode"] != expected_thinking_mode
        or payload["temperature"] != 1.0
        or payload["max_tokens"] != expected_max_tokens
        or payload["cost_status"] != "unpriced_authorized"
        or payload["status"] not in {"completed", "failed"}
        or not isinstance(payload["created_at"], str)
        or not payload["created_at"]
    ):
        raise ArtifactValidationError("ModelCapabilityProbe binding is invalid.")
    for field in ("request_sha256", "response_sha256"):
        item = payload[field]
        if not isinstance(item, str) or len(item) != 64 or any(c not in "0123456789abcdef" for c in item):
            raise ArtifactValidationError(f"ModelCapabilityProbe {field} is invalid.")
    for field in ("input_tokens", "output_tokens"):
        item = payload[field]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ArtifactValidationError(f"ModelCapabilityProbe {field} is invalid.")
    if payload["status"] == "completed":
        if payload["response_model"] != RESEARCH_REVIEWER_MODEL or payload["reason_code"] is not None:
            raise ArtifactValidationError("Completed ModelCapabilityProbe identity is invalid.")
    elif payload["response_model"] is not None or not isinstance(payload["reason_code"], str):
        raise ArtifactValidationError("Failed ModelCapabilityProbe reason is invalid.")
    body = {key: payload[key] for key in fields if key != "probe_id"}
    expected_id = f"model-probe-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"
    if payload["probe_id"] != expected_id:
        raise ArtifactValidationError("ModelCapabilityProbe ID is not content-derived.")
    return payload


def _build_probe(*, schema_version: str, **fields: object) -> dict[str, object]:
    body = {"schema_version": schema_version, **fields}
    probe_id = f"model-probe-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"
    return validate_model_capability_probe({"probe_id": probe_id, **body})

