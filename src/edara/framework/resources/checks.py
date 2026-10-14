"""Pure checks of resource bytes, access and an explicitly supplied JSON shape."""
from __future__ import annotations

import hashlib
import json
import math

from ..domain.contracts import FrameworkError


def validate_json_shape(value, schema: dict, location: str = "$", *, depth: int = 0):
    """Small explicit contract subset. Unsupported constraints never disappear."""
    allowed = {"type", "required", "properties", "additionalProperties", "items",
               "minItems", "maxItems", "minimum", "maximum", "enum"}
    if depth > 64 or not isinstance(schema, dict) or set(schema) - allowed:
        raise FrameworkError("unsupported_contract", "Resource shape uses unsupported constraints.")
    kind = schema.get("type")
    checks = {"object": isinstance(value, dict), "array": isinstance(value, list),
              "number": isinstance(value, (int, float)) and not isinstance(value, bool),
              "integer": isinstance(value, int) and not isinstance(value, bool),
              "string": isinstance(value, str), "boolean": isinstance(value, bool), "null": value is None}
    if kind not in checks:
        raise FrameworkError("unsupported_contract", "Every resource shape needs an explicit supported type.")
    if not checks[kind]:
        raise FrameworkError("invalid_resource", f"{location} does not match declared type {kind}.")
    if "enum" in schema and value not in schema["enum"]:
        raise FrameworkError("invalid_resource", f"{location} is not a declared value.")
    if kind in {"number", "integer"}:
        if not math.isfinite(value):
            raise FrameworkError("invalid_resource", f"{location} is non-finite.")
        if "minimum" in schema and value < schema["minimum"] or "maximum" in schema and value > schema["maximum"]:
            raise FrameworkError("invalid_resource", f"{location} is outside the declared range.")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if any(key not in value for key in required):
            raise FrameworkError("invalid_resource", f"{location} lacks a required field.")
        if schema.get("additionalProperties") is False and set(value) - set(properties):
            raise FrameworkError("invalid_resource", f"{location} has an undeclared field.")
        for key, child in properties.items():
            if key in value:
                validate_json_shape(value[key], child, f"{location}.{key}", depth=depth + 1)
    if kind == "array":
        if "minItems" in schema and len(value) < schema["minItems"] or "maxItems" in schema and len(value) > schema["maxItems"]:
            raise FrameworkError("invalid_resource", f"{location} has an invalid item count.")
        if "items" not in schema:
            raise FrameworkError("unsupported_contract", "Arrays need an explicit item contract.")
        for index, item in enumerate(value):
            validate_json_shape(item, schema["items"], f"{location}[{index}]", depth=depth + 1)


def strict_json(raw: bytes):
    """Reject duplicate properties, NaN/Infinity and overflowing JSON exponents."""
    def reject_constant(value):
        raise ValueError("Non-finite JSON number " + value)
    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("Non-finite JSON number " + value)
        return result
    def unique_object(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON property " + key)
            result[key] = value
        return result
    try:
        return json.loads(raw, parse_constant=reject_constant, parse_float=finite_float,
                          object_pairs_hook=unique_object)
    except (ValueError, UnicodeDecodeError) as exc:
        raise FrameworkError("invalid_resource", "Resource is not strict JSON.") from exc


def check_json_resource(raw: bytes, expected_sha256: str, *, visibility: str,
                        consumer: str, schema: dict, purpose: str) -> dict:
    """Inspect supplied bytes only; do not open another role's blob or mutate it."""
    access = {"executor": {"executor", "worker"}, "worker": {"worker"},
              "subject": {"subject"}, "evaluator": {"evaluator", "executor", "worker", "subject"}}
    if consumer not in access or visibility not in access[consumer]:
        raise FrameworkError("unauthorized_resource", "Resource visibility excludes this consumer.")
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise FrameworkError("corrupt_resource", "Resource bytes differ from the frozen hash.")
    if purpose not in {"environment_preparation", "smoke", "pilot", "study", "analysis"}:
        raise FrameworkError("invalid_resource", "Resource check requires an explicit supported purpose.")
    value = strict_json(raw)
    validate_json_shape(value, schema)
    return {"ready": True, "sha256": actual, "size_bytes": len(raw), "visibility": visibility,
            "consumer": consumer, "purpose": purpose,
            "checks": ["content_hash", "visibility", "strict_json", "declared_shape"],
            "scientific_validity": "not_assessed"}
