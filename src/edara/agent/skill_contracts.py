from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes

OBSERVATION_SCHEMA = "edara.agent-observation/v1"


OBSERVATION_V2_SCHEMA = "edara.agent-observation/v2"


SKILL_SPEC_SCHEMA = "edara.agent-skill-spec/v1"


SKILL_INVOCATION_SCHEMA = "edara.agent-skill-invocation/v1"


SKILL_INVOCATION_V2_SCHEMA = "edara.agent-skill-invocation/v2"


SKILL_RESULT_SCHEMA = "edara.agent-skill-result/v1"


DIGEST_ECHO_SKILL_ID = "skill.inspect.digest"


DIGEST_ECHO_CAPABILITY_ID = "agent.input.inspect"


OFFLINE_FAKE_SKILL_MODE = "offline_fake"


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_PERMISSIONS = frozenset(
    {
        "credential_access",
        "external_execution",
        "filesystem_read",
        "filesystem_write",
        "model_calls",
        "network",
        # Kept separate from research model calls: only the Harness may grant
        # access to the model-under-test adapter.
        "subject_api",
    }
)


_VALUE_TYPES = frozenset({"boolean", "integer", "number", "string", "sha256", "sha256_list"})


_FAILURES = frozenset(
    {
        "budget_exhausted",
        "code_failure",
        "environment_failure",
        "gate_rejected",
        "harness_failure",
        "interrupted",
        "permission_denied",
        "plan_error",
        "resource_unavailable",
    }
)


_USAGE_FIELDS = {
    "cost_microusd",
    "executor_calls",
    "model_calls",
    "network_requests",
}


def _exact(value: object, keys: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return value


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _sha256(value: object, context: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _created_at(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ArtifactValidationError(f"{context} is invalid.")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as error:
        raise ArtifactValidationError(f"{context} is invalid.") from error
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _derived_id(prefix: str, body: Mapping[str, object]) -> str:
    return f"{prefix}-{canonical_sha256(body)}"


def _identifiers(value: object, context: str) -> list[str]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [_identifier(item, context) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return sorted(result)


def _permissions(value: object, context: str) -> list[str]:
    result = _identifiers(value, context)
    if not set(result) <= _PERMISSIONS:
        raise ArtifactValidationError(f"{context} contains an unsupported permission.")
    return result


def _field_schema(value: object, context: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or not value:
        raise ArtifactValidationError(f"{context} must be a non-empty object.")
    result: dict[str, str] = {}
    for name, value_type in value.items():
        parsed_name = _identifier(name, f"{context} name")
        if value_type not in _VALUE_TYPES:
            raise ArtifactValidationError(f"{context} value type is unsupported.")
        result[parsed_name] = str(value_type)
    return dict(sorted(result.items()))


def _scalar(value: object, value_type: str, context: str) -> bool | int | float | str:
    if value_type == "string" and (not isinstance(value, str) or not value.strip()):
        raise ArtifactValidationError(f"{context} must be a nonempty string.")
    if value_type == "boolean" and not isinstance(value, bool):
        raise ArtifactValidationError(f"{context} must be boolean.")
    if value_type == "integer" and (
        isinstance(value, bool) or not isinstance(value, int)
    ):
        raise ArtifactValidationError(f"{context} must be an integer.")
    if value_type == "number" and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ArtifactValidationError(f"{context} must be a finite number.")
    if value_type == 'sha256_list':
        if not isinstance(value, list) or not value:
            raise ArtifactValidationError(f'{context} must be a nonempty distinct reference list.')
        references = [_sha256(item, context) for item in value]
        if len(references) != len(set(references)):
            raise ArtifactValidationError(f'{context} must be a nonempty distinct reference list.')
        return references
    if value_type == "sha256":
        return _sha256(value, context)
    return value


def _values(
    value: object, schema: Mapping[str, str], context: str
) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != set(schema):
        raise ArtifactValidationError(f"{context} does not match the SkillSpec.")
    return {
        name: _scalar(value[name], schema[name], f"{context} {name}")
        for name in sorted(schema)
    }


def _invocation_values(value: object, schema: Mapping[str, str], context: str) -> dict[str, object]:
    """Validate normal Skill inputs plus the reserved request binding.

    The request hash is harness metadata.  It is accepted at every Skill
    boundary without becoming free-form prompt input or changing the owning
    Skill's domain schema.
    """
    if not isinstance(value, Mapping):
        raise ArtifactValidationError(f"{context} does not match the SkillSpec.")
    extra = set(value) - set(schema)
    if extra - {"research_request_sha256"}:
        raise ArtifactValidationError(f"{context} does not match the SkillSpec.")
    parsed = _values({key: value[key] for key in schema}, schema, context)
    if "research_request_sha256" in value:
        parsed["research_request_sha256"] = _sha256(value["research_request_sha256"],
                                                     f"{context} research request")
    return parsed


def _usage(value: object) -> dict[str, int]:
    payload = _exact(value, _USAGE_FIELDS, "SkillResult usage")
    result: dict[str, int] = {}
    for name in sorted(payload):
        item = payload[name]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ArtifactValidationError("SkillResult usage is invalid.")
        result[name] = item
    return result


def _validate_skill_spec_body(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "capability_id",
            "compensation_action",
            "evidence_requirement",
            "failure_classes",
            "idempotency",
            "input_schema",
            "output_schema",
            "required_permissions",
            "schema_version",
            "skill_id",
            "skill_version",
        },
        "SkillSpec",
    )
    if payload["schema_version"] != SKILL_SPEC_SCHEMA:
        raise ArtifactValidationError("SkillSpec schema is unsupported.")
    if payload["evidence_requirement"] not in {"independent_evaluator", "none"}:
        raise ArtifactValidationError("SkillSpec evidence requirement is invalid.")
    if payload["idempotency"] not in {"content_hash", "not_idempotent"}:
        raise ArtifactValidationError("SkillSpec idempotency is invalid.")
    failures = _identifiers(payload["failure_classes"], "SkillSpec failures")
    if not failures or not set(failures) <= _FAILURES:
        raise ArtifactValidationError("SkillSpec failures are invalid.")
    compensation = payload["compensation_action"]
    if compensation is not None:
        compensation = _identifier(compensation, "SkillSpec compensation action")
    return {
        "schema_version": SKILL_SPEC_SCHEMA,
        "skill_id": _identifier(payload["skill_id"], "SkillSpec Skill ID"),
        "skill_version": _identifier(payload["skill_version"], "SkillSpec version"),
        "capability_id": _identifier(payload["capability_id"], "SkillSpec capability"),
        "input_schema": _field_schema(payload["input_schema"], "SkillSpec inputs"),
        "output_schema": _field_schema(payload["output_schema"], "SkillSpec outputs"),
        "required_permissions": _permissions(
            payload["required_permissions"], "SkillSpec permissions"
        ),
        "evidence_requirement": payload["evidence_requirement"],
        "failure_classes": failures,
        "idempotency": payload["idempotency"],
        "compensation_action": compensation,
    }


def build_skill_spec(
    *,
    skill_id: str,
    skill_version: str,
    capability_id: str,
    input_schema: Mapping[str, str],
    output_schema: Mapping[str, str],
    required_permissions: Sequence[str],
    evidence_requirement: str,
    failure_classes: Sequence[str],
    idempotency: str,
    compensation_action: str | None,
) -> dict[str, object]:
    body = _validate_skill_spec_body(
        {
            "schema_version": SKILL_SPEC_SCHEMA,
            "skill_id": skill_id,
            "skill_version": skill_version,
            "capability_id": capability_id,
            "input_schema": dict(input_schema),
            "output_schema": dict(output_schema),
            "required_permissions": list(required_permissions),
            "evidence_requirement": evidence_requirement,
            "failure_classes": list(failure_classes),
            "idempotency": idempotency,
            "compensation_action": compensation_action,
        }
    )
    return {**body, "skill_spec_id": _derived_id("skill-spec", body)}


def build_digest_echo_skill_spec() -> dict[str, object]:
    return build_skill_spec(
        skill_id=DIGEST_ECHO_SKILL_ID,
        skill_version="v1",
        capability_id=DIGEST_ECHO_CAPABILITY_ID,
        input_schema={"subject_sha256": "sha256"},
        output_schema={"observed_sha256": "sha256"},
        required_permissions=[],
        evidence_requirement="none",
        failure_classes=["harness_failure", "permission_denied", "plan_error"],
        idempotency="content_hash",
        compensation_action=None,
    )


def validate_skill_spec(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "capability_id",
            "compensation_action",
            "evidence_requirement",
            "failure_classes",
            "idempotency",
            "input_schema",
            "output_schema",
            "required_permissions",
            "schema_version",
            "skill_id",
            "skill_spec_id",
            "skill_version",
        },
        "SkillSpec",
    )
    body = _validate_skill_spec_body(
        {key: item for key, item in payload.items() if key != "skill_spec_id"}
    )
    if payload["skill_spec_id"] != _derived_id("skill-spec", body):
        raise ArtifactValidationError("SkillSpec ID is not content-derived.")
    return {**body, "skill_spec_id": payload["skill_spec_id"]}


def _source_binding(value: Mapping[str, object]) -> dict[str, object]:
    from .store_v2 import StateRef

    return {"source_state_ref": StateRef.parse(value["source_state_ref"]).as_dict()}


def build_skill_invocation(
    *,
    skill_spec: Mapping[str, object],
    source_state_ref: Mapping[str, object],
    plan_node_id: str,
    granted_permissions: Sequence[str],
    inputs: Mapping[str, object],
    created_at: str,
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    source = {"source_state_ref": source_state_ref}
    body: dict[str, object] = {
        "schema_version": SKILL_INVOCATION_V2_SCHEMA,
        "created_at": _created_at(created_at, "SkillInvocation creation time"),
        "skill_spec_sha256": canonical_sha256(spec),
        "skill_id": spec["skill_id"],
        "capability_id": spec["capability_id"],
        **_source_binding(source),
        "plan_node_id": _identifier(plan_node_id, "SkillInvocation plan node"),
        "granted_permissions": _permissions(
            list(granted_permissions), "SkillInvocation permissions"
        ),
        "inputs": _invocation_values(inputs, spec["input_schema"], "SkillInvocation inputs"),
    }
    return validate_skill_invocation(
        {**body, "invocation_id": _derived_id("skill-invocation", body)},
        skill_spec=spec,
    )


def validate_skill_invocation(
    value: object, *, skill_spec: Mapping[str, object]
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    schema = SKILL_INVOCATION_V2_SCHEMA
    payload = _exact(
        value,
        {
            "capability_id",
            "created_at",
            "granted_permissions",
            "inputs",
            "invocation_id",
            "plan_node_id",
            "schema_version",
            "skill_id",
            "skill_spec_sha256",
            "source_state_ref",
        },
        "SkillInvocation",
    )
    if payload["schema_version"] != schema:
        raise ArtifactValidationError("SkillInvocation schema is unsupported.")
    permissions = _permissions(
        payload["granted_permissions"], "SkillInvocation permissions"
    )
    if permissions != spec["required_permissions"]:
        raise ArtifactValidationError(
            "SkillInvocation permissions differ from the SkillSpec."
        )
    normalized: dict[str, object] = {
        "schema_version": schema,
        "invocation_id": _identifier(payload["invocation_id"], "SkillInvocation ID"),
        "created_at": _created_at(payload["created_at"], "SkillInvocation creation time"),
        "skill_spec_sha256": _sha256(
            payload["skill_spec_sha256"], "SkillInvocation SkillSpec hash"
        ),
        "skill_id": _identifier(payload["skill_id"], "SkillInvocation Skill ID"),
        "capability_id": _identifier(
            payload["capability_id"], "SkillInvocation capability"
        ),
        **_source_binding(payload),
        "plan_node_id": _identifier(payload["plan_node_id"], "SkillInvocation plan node"),
        "granted_permissions": permissions,
        "inputs": _invocation_values(payload["inputs"], spec["input_schema"], "SkillInvocation inputs"),
    }
    if (
        normalized["skill_spec_sha256"] != canonical_sha256(spec)
        or normalized["skill_id"] != spec["skill_id"]
        or normalized["capability_id"] != spec["capability_id"]
    ):
        raise ArtifactValidationError("SkillInvocation does not bind the SkillSpec.")
    body = {key: item for key, item in normalized.items() if key != "invocation_id"}
    if normalized["invocation_id"] != _derived_id("skill-invocation", body):
        raise ArtifactValidationError("SkillInvocation ID is not content-derived.")
    return normalized


def build_skill_result(
    *,
    skill_spec: Mapping[str, object],
    invocation: Mapping[str, object],
    status: str,
    outcome: str,
    failure_class: str | None,
    reason_code: str,
    outputs: Mapping[str, object],
    output_artifact_sha256: Sequence[str],
    usage: Mapping[str, object],
    created_at: str,
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    call = validate_skill_invocation(invocation, skill_spec=spec)
    body: dict[str, object] = {
        "schema_version": SKILL_RESULT_SCHEMA,
        "created_at": _created_at(created_at, "SkillResult creation time"),
        "skill_id": spec["skill_id"],
        "invocation_id": call["invocation_id"],
        "invocation_sha256": canonical_sha256(call),
        "status": status,
        "outcome": outcome,
        "failure_class": failure_class,
        "reason_code": _identifier(reason_code, "SkillResult reason"),
        "outputs": dict(outputs),
        "output_artifact_sha256": sorted(
            _sha256(item, "SkillResult output artifact hash")
            for item in output_artifact_sha256
        ),
        "evidence_status": "not_assessed",
        "usage": _usage(usage),
    }
    return validate_skill_result(
        {**body, "result_id": _derived_id("skill-result", body)},
        skill_spec=spec,
        invocation=call,
    )


def validate_skill_result(
    value: object,
    *,
    skill_spec: Mapping[str, object],
    invocation: Mapping[str, object],
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    call = validate_skill_invocation(invocation, skill_spec=spec)
    payload = _exact(
        value,
        {
            "created_at",
            "evidence_status",
            "failure_class",
            "invocation_id",
            "invocation_sha256",
            "outcome",
            "output_artifact_sha256",
            "outputs",
            "reason_code",
            "result_id",
            "schema_version",
            "skill_id",
            "status",
            "usage",
        },
        "SkillResult",
    )
    if payload["schema_version"] != SKILL_RESULT_SCHEMA:
        raise ArtifactValidationError("SkillResult schema is unsupported.")
    status = payload["status"]
    outcome = payload["outcome"]
    failure = payload["failure_class"]
    if status not in {"completed", "failed", "interrupted", "rejected"}:
        raise ArtifactValidationError("SkillResult status is invalid.")
    if outcome not in {"positive", "negative", "inconclusive", "not_assessed"}:
        raise ArtifactValidationError("SkillResult outcome is invalid.")
    if status == "completed":
        if failure is not None:
            raise ArtifactValidationError("Completed SkillResult cannot have a failure.")
        outputs = _values(payload["outputs"], spec["output_schema"], "SkillResult outputs")
    else:
        failure = _identifier(failure, "SkillResult failure class")
        if outcome != "not_assessed" or failure not in spec["failure_classes"]:
            raise ArtifactValidationError("SkillResult failure semantics are invalid.")
        if payload["outputs"] != {} or payload["output_artifact_sha256"] != []:
            raise ArtifactValidationError("Failed SkillResult cannot publish outputs.")
        outputs = {}
    if payload["evidence_status"] != "not_assessed":
        raise ArtifactValidationError("W4 SkillResult cannot assert verified evidence.")
    artifacts = sorted(
        _sha256(item, "SkillResult output artifact hash")
        for item in payload["output_artifact_sha256"]
    )
    if len(artifacts) != len(set(artifacts)):
        raise ArtifactValidationError("SkillResult output artifacts contain duplicates.")
    normalized: dict[str, object] = {
        "schema_version": SKILL_RESULT_SCHEMA,
        "result_id": _identifier(payload["result_id"], "SkillResult ID"),
        "created_at": _created_at(payload["created_at"], "SkillResult creation time"),
        "skill_id": _identifier(payload["skill_id"], "SkillResult Skill ID"),
        "invocation_id": _identifier(payload["invocation_id"], "SkillResult invocation ID"),
        "invocation_sha256": _sha256(
            payload["invocation_sha256"], "SkillResult invocation hash"
        ),
        "status": status,
        "outcome": outcome,
        "failure_class": failure,
        "reason_code": _identifier(payload["reason_code"], "SkillResult reason"),
        "outputs": outputs,
        "output_artifact_sha256": artifacts,
        "evidence_status": "not_assessed",
        "usage": _usage(payload["usage"]),
    }
    if (
        normalized["skill_id"] != spec["skill_id"]
        or normalized["invocation_id"] != call["invocation_id"]
        or normalized["invocation_sha256"] != canonical_sha256(call)
    ):
        raise ArtifactValidationError("SkillResult does not bind its invocation.")
    body = {key: item for key, item in normalized.items() if key != "result_id"}
    if normalized["result_id"] != _derived_id("skill-result", body):
        raise ArtifactValidationError("SkillResult ID is not content-derived.")
    return normalized


def build_observation(
    *,
    skill_spec: Mapping[str, object],
    invocation: Mapping[str, object],
    skill_result: Mapping[str, object],
    created_at: str,
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    call = validate_skill_invocation(invocation, skill_spec=spec)
    result = validate_skill_result(skill_result, skill_spec=spec, invocation=call)
    body: dict[str, object] = {
        "schema_version": OBSERVATION_V2_SCHEMA,
        "created_at": _created_at(created_at, "Observation creation time"),
        **_source_binding(call),
        "plan_node_id": call["plan_node_id"],
        "skill_id": spec["skill_id"],
        "invocation_id": call["invocation_id"],
        "skill_result_sha256": canonical_sha256(result),
        "status": result["status"],
        "outcome": result["outcome"],
        "failure_class": result["failure_class"],
        "reason_code": result["reason_code"],
        "outputs": result["outputs"],
        "output_artifact_sha256": result["output_artifact_sha256"],
        "evidence_status": result["evidence_status"],
    }
    return validate_observation(
        {**body, "observation_id": _derived_id("observation", body)},
        skill_spec=spec,
        invocation=call,
        skill_result=result,
    )


def validate_observation(
    value: object,
    *,
    skill_spec: Mapping[str, object],
    invocation: Mapping[str, object],
    skill_result: Mapping[str, object],
) -> dict[str, object]:
    spec = validate_skill_spec(skill_spec)
    call = validate_skill_invocation(invocation, skill_spec=spec)
    result = validate_skill_result(skill_result, skill_spec=spec, invocation=call)
    schema = OBSERVATION_V2_SCHEMA
    payload = _exact(
        value,
        {
            "created_at",
            "evidence_status",
            "failure_class",
            "invocation_id",
            "observation_id",
            "outcome",
            "output_artifact_sha256",
            "outputs",
            "plan_node_id",
            "reason_code",
            "schema_version",
            "skill_id",
            "skill_result_sha256",
            "source_state_ref",
            "status",
        },
        "Observation",
    )
    if payload["schema_version"] != schema:
        raise ArtifactValidationError("Observation schema is unsupported.")
    body: dict[str, object] = {
        "schema_version": schema,
        "created_at": _created_at(payload["created_at"], "Observation creation time"),
        **_source_binding(payload),
        "plan_node_id": _identifier(payload["plan_node_id"], "Observation plan node"),
        "skill_id": _identifier(payload["skill_id"], "Observation Skill ID"),
        "invocation_id": _identifier(payload["invocation_id"], "Observation invocation ID"),
        "skill_result_sha256": _sha256(
            payload["skill_result_sha256"], "Observation SkillResult hash"
        ),
        "status": payload["status"],
        "outcome": payload["outcome"],
        "failure_class": payload["failure_class"],
        "reason_code": _identifier(payload["reason_code"], "Observation reason"),
        "outputs": dict(payload["outputs"])
        if isinstance(payload["outputs"], Mapping)
        else None,
        "output_artifact_sha256": list(payload["output_artifact_sha256"])
        if isinstance(payload["output_artifact_sha256"], list)
        else None,
        "evidence_status": payload["evidence_status"],
    }
    expected = {
        "schema_version": schema,
        "created_at": body["created_at"],
        **_source_binding(call),
        "plan_node_id": call["plan_node_id"],
        "skill_id": spec["skill_id"],
        "invocation_id": call["invocation_id"],
        "skill_result_sha256": canonical_sha256(result),
        "status": result["status"],
        "outcome": result["outcome"],
        "failure_class": result["failure_class"],
        "reason_code": result["reason_code"],
        "outputs": result["outputs"],
        "output_artifact_sha256": result["output_artifact_sha256"],
        "evidence_status": result["evidence_status"],
    }
    if body != expected:
        raise ArtifactValidationError("Observation does not bind the exact SkillResult.")
    observation_id = _identifier(payload["observation_id"], "Observation ID")
    if observation_id != _derived_id("observation", body):
        raise ArtifactValidationError("Observation ID is not content-derived.")
    return {**body, "observation_id": observation_id}
