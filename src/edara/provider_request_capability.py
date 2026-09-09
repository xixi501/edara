from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError

PROVIDER_REQUEST_CAPABILITY_SCHEMA_VERSION = (
    "edara.provider-request-capability/v1"
)


PROVIDER_REQUEST_PREFLIGHT_SCHEMA_VERSION = (
    "edara.provider-request-preflight/v1"
)


_OPTIONAL_FIELDS = frozenset(
    {"do_sample", "reasoning_effort", "response_format", "stream", "thinking"}
)


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArtifactValidationError(f"{context} must be a non-empty string.")
    return value.strip()


@dataclass(frozen=True)
class ProviderRequestCapability:
    endpoint: str
    model: str
    allowed_optional_fields: tuple[str, ...]
    evidence_level: str
    source_url: str
    source_checked_on: str

    @classmethod
    def from_payload(
        cls, payload: object, *, endpoint: str, model: str
    ) -> "ProviderRequestCapability":
        if not isinstance(payload, Mapping) or set(payload) != {
            "allowed_optional_fields",
            "endpoint",
            "evidence",
            "model",
            "schema_version",
        }:
            raise ArtifactValidationError(
                "Provider request capability fields are invalid."
            )
        if payload.get("schema_version") != PROVIDER_REQUEST_CAPABILITY_SCHEMA_VERSION:
            raise ArtifactValidationError(
                "Provider request capability schema is unsupported."
            )
        actual_endpoint = _text(payload.get("endpoint"), "Capability endpoint").rstrip(
            "/"
        )
        actual_model = _text(payload.get("model"), "Capability model")
        if actual_endpoint != endpoint.rstrip("/") or actual_model != model:
            raise ArtifactValidationError(
                "Provider request capability identity differs from the client."
            )
        raw_allowed = payload.get("allowed_optional_fields")
        if (
            not isinstance(raw_allowed, list)
            or any(not isinstance(item, str) for item in raw_allowed)
            or raw_allowed != sorted(set(raw_allowed))
            or set(raw_allowed) - _OPTIONAL_FIELDS
        ):
            raise ArtifactValidationError(
                "Provider request capability optional fields are invalid."
            )
        evidence = payload.get("evidence")
        if not isinstance(evidence, Mapping) or set(evidence) != {
            "level",
            "source_checked_on",
            "source_url",
        }:
            raise ArtifactValidationError(
                "Provider request capability evidence is invalid."
            )
        level = _text(evidence.get("level"), "Capability evidence level")
        if level not in {"official_documentation", "operator_conservative"}:
            raise ArtifactValidationError(
                "Provider request capability evidence level is invalid."
            )
        source_url = _text(evidence.get("source_url"), "Capability source URL")
        checked = _text(
            evidence.get("source_checked_on"), "Capability source checked date"
        )
        if not _DATE.fullmatch(checked):
            raise ArtifactValidationError(
                "Provider request capability source date is invalid."
            )
        return cls(
            endpoint=actual_endpoint,
            model=actual_model,
            allowed_optional_fields=tuple(raw_allowed),
            evidence_level=level,
            source_url=source_url,
            source_checked_on=checked,
        )

    def validate_static_options(
        self,
        *,
        request_options: Mapping[str, object],
        response_format_json: bool,
    ) -> None:
        requested = set(request_options)
        if response_format_json:
            requested.add("response_format")
        disallowed = requested - set(self.allowed_optional_fields)
        if disallowed:
            raise ArtifactValidationError(
                "Provider request configuration enables optional fields outside "
                "the bound capability: " + ", ".join(sorted(disallowed))
            )

    def validate_payload(self, payload: Mapping[str, object]) -> None:
        optional = set(payload) & _OPTIONAL_FIELDS
        disallowed = optional - set(self.allowed_optional_fields)
        if disallowed:
            raise ArtifactValidationError(
                "Provider request contains optional fields outside the bound "
                "capability: " + ", ".join(sorted(disallowed))
            )


def build_provider_request_preflight(
    *,
    endpoint: str,
    model: str,
    payload: Mapping[str, object],
    capability: ProviderRequestCapability | None,
) -> dict[str, object]:
    """Return bounded request metadata without prompt or response text."""

    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    messages = payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        raise ArtifactValidationError("Provider request messages are invalid.")
    roles: list[str] = []
    content_bytes = 0
    for item in messages:
        if not isinstance(item, Mapping):
            raise ArtifactValidationError("Provider request message is invalid.")
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or not isinstance(content, str):
            raise ArtifactValidationError("Provider request message is invalid.")
        roles.append(role)
        content_bytes += len(content.encode("utf-8"))
    return {
        "schema_version": PROVIDER_REQUEST_PREFLIGHT_SCHEMA_VERSION,
        "endpoint": endpoint.rstrip("/"),
        "model": model,
        "request_sha256": hashlib.sha256(encoded).hexdigest(),
        "request_size_bytes": len(encoded),
        "request_fields": sorted(payload),
        "message_count": len(messages),
        "message_roles": roles,
        "message_content_size_bytes": content_bytes,
        "capability": (
            {
                "schema_version": PROVIDER_REQUEST_CAPABILITY_SCHEMA_VERSION,
                "allowed_optional_fields": list(
                    capability.allowed_optional_fields
                ),
                "evidence_level": capability.evidence_level,
                "source_checked_on": capability.source_checked_on,
                "source_url": capability.source_url,
            }
            if capability is not None
            else None
        ),
        "raw_prompt_persisted": False,
        "raw_response_persisted": False,
        "external_actions": 0,
    }


__all__ = [
    "PROVIDER_REQUEST_CAPABILITY_SCHEMA_VERSION",
    "PROVIDER_REQUEST_PREFLIGHT_SCHEMA_VERSION",
    "ProviderRequestCapability",
    "build_provider_request_preflight",
]
