from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Callable, Mapping
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes, validate_artifact_ref

TASK_ROOT_SCHEMA = "edara.agent-task-root/v1"


PLANNING_CAPABILITY_ID = "agent.plan.extend"


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_ABSOLUTE_PATH = re.compile(
    r"(?i)(?:"
    r"[A-Z]:[\\/]"
    r"|file:(?:/{2,3}|\\\\)"
    r"|\\\\[^\\/\s]+[\\/]"
    r"|(?:\A|[^A-Z0-9/:])/(?!/)\S+"
    r"|(?:\A|[^A-Z0-9])~[\\/]\S+"
    r"|\bpath\s*:\s*/"
    r"|\$env:[A-Z_][A-Z0-9_]*(?:[\\/]|\b)"
    r"|\$\{?[A-Z_][A-Z0-9_]*\}?[\\/]"
    r"|%[A-Z_][A-Z0-9_]*%(?:[\\/]|\b)"
    r"|(?:\A|[\s(\"'=])\.\.?[\\/]"
    r")"
)


_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)(?:authorization\s*:\s*bearer\s+\S+|bearer\s+\S{8,}|"
    r"(?:[A-Z0-9]+_)*(?:API_?KEY|SECRET(?:_ACCESS)?_KEY|TOKEN|PASSWORD|CREDENTIAL|PRIVATE_KEY)\s*[:=]\s*\S+|"
    r"(?:api[_ -]?key|access[_ -]?token|password|credential|bearer|secret)"
    r"\s*(?::|=|\bis\b)\s*\S+)"
)


_CREDENTIAL_TOKEN = re.compile(
    r"(?i)\b(?:"
    r"sk-(?:proj-)?[a-z0-9_-]{8,}"
    r"|gh[pousr]_[a-z0-9]{8,}"
    r"|glpat-[a-z0-9_-]{8,}"
    r"|xox[baprs]-[a-z0-9-]{8,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}"
    r")\b"
)


_PERMISSION_FIELDS = {
    "credential_access",
    "external_execution",
    "filesystem_read",
    "filesystem_write",
    "model_calls",
    "network",
    "subject_api",
}
_LEGACY_PERMISSION_FIELDS = _PERMISSION_FIELDS - {"subject_api"}


_HARD_BUDGET_FIELDS = {
    "max_cost_microusd",
    "max_input_tokens",
    "max_model_calls",
    "max_output_tokens",
    "max_plan_deltas",
    "max_plan_nodes",
}


def _object(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ArtifactValidationError(f"{context} must be an object.")
    return value


def _exact(value: object, keys: set[str], context: str) -> Mapping[str, object]:
    payload = _object(value, context)
    if set(payload) != keys:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return payload


def _schema(payload: Mapping[str, object], expected: str, context: str) -> None:
    if payload.get("schema_version") != expected:
        raise ArtifactValidationError(f"{context} schema is unsupported.")


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _reason(value: object, context: str) -> str:
    return _identifier(value, context)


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


def _nonnegative_integer(value: object, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _safe_text(value: object, context: str, *, limit: int) -> str:
    # These fields are the explicitly Policy-visible task text, not a general
    # secret-DLP channel.  Strict structure keeps store/evaluator objects out;
    # sentinels additionally reject common accidental host paths and tokens.
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ArtifactValidationError(f"{context} is invalid.")
    if any(ord(character) < 32 and character not in "\n\t" for character in value):
        raise ArtifactValidationError(f"{context} contains control characters.")
    if _ABSOLUTE_PATH.search(value):
        raise ArtifactValidationError(f"{context} contains an absolute path.")
    if _CREDENTIAL_ASSIGNMENT.search(value) or _CREDENTIAL_TOKEN.search(value):
        raise ArtifactValidationError(f"{context} contains credential material.")
    return value


def _safe_texts(value: object, context: str) -> list[str]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [_safe_text(item, context, limit=2048) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return sorted(result)


def _identifiers(value: object, context: str) -> list[str]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [_identifier(item, context) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return sorted(result)


def canonical_sha256(value: object) -> str:
    """Hash the canonical JSON representation used by every W3 binding."""

    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _derived_id(prefix: str, value_without_id: Mapping[str, object]) -> str:
    return f"{prefix}-{canonical_sha256(value_without_id)}"


def _capsule_ref(value: object, context: str) -> dict[str, object]:
    reference = validate_artifact_ref(value, context)
    expected = f"control/agent/v1/capsules/{reference['sha256']}.bin"
    if reference["path"] != expected:
        raise ArtifactValidationError(
            f"{context} is not a hash-named immutable capsule reference."
        )
    return reference


def _capsule_refs(value: object, context: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    references = [_capsule_ref(item, context) for item in value]
    paths = [str(item["path"]) for item in references]
    if len(paths) != len(set(paths)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return sorted(references, key=lambda item: str(item["path"]))


def _model_identity(value: object, context: str) -> dict[str, object]:
    payload = _exact(
        value, {"adapter_id", "model_id", "provider_endpoint_id"}, context
    )
    return {
        # This is a stable identity for the configured endpoint, never a URL,
        # provider-type label, credential, or mutable base_url string.  The
        # exact local configuration bytes remain bound by config_capsule.
        "provider_endpoint_id": _identifier(
            payload["provider_endpoint_id"], f"{context} provider endpoint"
        ),
        "model_id": _model_name(payload["model_id"], f"{context} model"),
        "adapter_id": _identifier(payload["adapter_id"], f"{context} adapter"),
    }


def _model_name(value: object, context: str) -> str:
    # Provider model names are case-sensitive; preserve the wire identity.
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9._:-]{0,159}", value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _permission_ceiling(value: object) -> dict[str, object]:
    payload = _object(value, "TaskRoot permission ceiling")
    if set(payload) != _LEGACY_PERMISSION_FIELDS and set(payload) != _PERMISSION_FIELDS:
        raise ArtifactValidationError("TaskRoot permission ceiling fields are invalid.")
    result: dict[str, object] = {}
    fields = _PERMISSION_FIELDS if set(payload) == _PERMISSION_FIELDS else _LEGACY_PERMISSION_FIELDS
    for field in sorted(fields):
        allowed = payload[field]
        if not isinstance(allowed, bool):
            raise ArtifactValidationError(
                "TaskRoot permission ceiling values must be booleans."
            )
        result[field] = allowed
    return result


def _hard_budget(value: object) -> dict[str, object]:
    payload = _exact(value, _HARD_BUDGET_FIELDS, "TaskRoot hard budget")
    result = {
        field: _nonnegative_integer(
            payload[field], f"TaskRoot hard budget {field}"
        )
        for field in sorted(_HARD_BUDGET_FIELDS)
    }
    if result["max_plan_nodes"] < 1:
        raise ArtifactValidationError("TaskRoot plan-node budget must be positive.")
    if result["max_plan_deltas"] < 1:
        raise ArtifactValidationError("TaskRoot PlanDelta budget must be positive.")
    return result


def derive_task_id(value: Mapping[str, object]) -> str:
    """Derive a TaskRoot ID from every field other than the ID itself."""

    body = dict(value)
    body.pop("task_id", None)
    return _derived_id("task", body)


def validate_task_root(value: object) -> dict[str, object]:
    return _validate_task_root_fields(value, schema=TASK_ROOT_SCHEMA,
                                      capsule_ref=_capsule_ref, input_refs=_capsule_refs)


def _validate_task_root_fields(value: object, *, schema: str,
                               capsule_ref: Callable, input_refs: Callable) -> dict[str, object]:
    """Shared task rules; each storage contract supplies its own reference validators."""
    payload = _exact(
        value,
        {
            "allowed_capabilities",
            "budget_capsule",
            "config_capsule",
            "constraints",
            "created_at",
            "evaluator_capsule",
            "hard_budget",
            "initial_input_capsules",
            "kernel_capsule",
            "objective",
            "permission_ceiling",
            "policy_identity",
            "prompt_capsule",
            "reviewer_identity",
            "schema_version",
            "skill_capsule",
            "stop_conditions",
            "task_id",
            "uncertainties",
        },
        "TaskRoot",
    )
    _schema(payload, schema, "TaskRoot")
    policy_identity = _model_identity(payload["policy_identity"], "Policy identity")
    reviewer_identity = _model_identity(
        payload["reviewer_identity"], "Reviewer identity"
    )
    if (
        policy_identity["provider_endpoint_id"],
        policy_identity["model_id"],
    ) == (
        reviewer_identity["provider_endpoint_id"],
        reviewer_identity["model_id"],
    ):
        raise ArtifactValidationError(
            "TaskRoot policy and reviewer model identities are not independent."
        )
    normalized = {
        "schema_version": schema,
        "task_id": _identifier(payload["task_id"], "TaskRoot ID"),
        "created_at": _created_at(payload["created_at"], "TaskRoot creation time"),
        "objective": _safe_text(payload["objective"], "TaskRoot objective", limit=8192),
        "constraints": _safe_texts(payload["constraints"], "TaskRoot constraints"),
        "stop_conditions": _safe_texts(
            payload["stop_conditions"], "TaskRoot stop conditions"
        ),
        "uncertainties": _safe_texts(
            payload["uncertainties"], "TaskRoot uncertainties"
        ),
        "initial_input_capsules": input_refs(
            payload["initial_input_capsules"], "TaskRoot initial input capsule"
        ),
        "permission_ceiling": _permission_ceiling(payload["permission_ceiling"]),
        "hard_budget": _hard_budget(payload["hard_budget"]),
        "allowed_capabilities": _identifiers(
            payload["allowed_capabilities"], "TaskRoot allowed capabilities"
        ),
        "policy_identity": policy_identity,
        "reviewer_identity": reviewer_identity,
        "prompt_capsule": capsule_ref(
            payload["prompt_capsule"], "TaskRoot prompt capsule"
        ),
        "config_capsule": capsule_ref(
            payload["config_capsule"], "TaskRoot config capsule"
        ),
        "budget_capsule": capsule_ref(
            payload["budget_capsule"], "TaskRoot budget capsule"
        ),
        "kernel_capsule": capsule_ref(
            payload["kernel_capsule"], "TaskRoot Kernel capsule"
        ),
        "skill_capsule": capsule_ref(
            payload["skill_capsule"], "TaskRoot Skill capsule"
        ),
        "evaluator_capsule": capsule_ref(
            payload["evaluator_capsule"], "TaskRoot evaluator capsule"
        ),
    }
    if not normalized["initial_input_capsules"]:
        raise ArtifactValidationError("TaskRoot requires an initial input capsule.")
    if PLANNING_CAPABILITY_ID not in normalized["allowed_capabilities"]:
        raise ArtifactValidationError(
            "TaskRoot capability allowlist lacks the W3 planning capability."
        )
    expected_id = derive_task_id(normalized)
    if normalized["task_id"] != expected_id:
        raise ArtifactValidationError("TaskRoot ID is not derived from its exact content.")
    return normalized


def _add_nodes(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not value:
        raise ArtifactValidationError("Policy draft must add at least one plan node.")
    nodes: list[dict[str, object]] = []
    for raw in value:
        node = _exact(
            raw,
            {"capability_id", "dependencies", "node_id", "state"},
            "PlanDelta added node",
        )
        node_id = _identifier(node["node_id"], "PlanDelta added node ID")
        dependencies = _identifiers(
            node["dependencies"], "PlanDelta added-node dependencies"
        )
        if node_id in dependencies:
            raise ArtifactValidationError("PlanDelta added node cannot depend on itself.")
        if node["state"] != "pending":
            raise ArtifactValidationError("W3 PlanDelta can add only pending nodes.")
        nodes.append(
            {
                "node_id": node_id,
                "capability_id": _identifier(
                    node["capability_id"], "PlanDelta added-node capability"
                ),
                "dependencies": dependencies,
                "state": "pending",
            }
        )
    node_ids = [str(item["node_id"]) for item in nodes]
    if len(node_ids) != len(set(node_ids)):
        raise ArtifactValidationError("PlanDelta added node IDs are duplicated.")
    return sorted(nodes, key=lambda item: str(item["node_id"]))


def validate_policy_draft(value: object) -> dict[str, object]:
    """Validate the complete and intentionally tiny fake-Policy output."""

    payload = _exact(
        value,
        {"add_nodes", "reason_code", "selected_action_id"},
        "Policy draft",
    )
    return {
        "selected_action_id": _identifier(
            payload["selected_action_id"], "Policy selected action"
        ),
        "reason_code": _reason(payload["reason_code"], "Policy reason code"),
        "add_nodes": _add_nodes(payload["add_nodes"]),
    }
