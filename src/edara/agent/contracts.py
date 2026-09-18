from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import PurePosixPath
from typing import Mapping
from edara.errors import ArtifactValidationError

PLAN_GRAPH_SCHEMA = "edara.agent-plan-graph/v1"


ACTION_ATTEMPT_SCHEMA = "edara.agent-action-attempt/v1"


EVIDENCE_SCHEMA = "edara.agent-evidence/v1"


NODE_STATE_TRANSITIONS = {
    "pending": {"pending", "ready", "blocked", "verified", "failed", "superseded", "invalidated"},
    "ready": {"ready", "running", "blocked", "verified", "failed", "superseded", "invalidated"},
    "running": {"running", "verified", "blocked", "failed", "superseded", "invalidated"},
    "blocked": {"blocked", "pending", "ready", "verified", "superseded", "invalidated"},
    "failed": {"failed", "blocked", "superseded", "invalidated"},
    "verified": {"verified", "superseded", "invalidated"},
    "superseded": {"superseded"},
    "invalidated": {"invalidated"},
}


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_REASON_CODE = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_CURRENCY = re.compile(r"[A-Z]{3}\Z")


_SNAPSHOT_PATH = re.compile(
    r"control/agent/v1/snapshots/([0-9]{20})\.json\Z"
)


def canonical_json_bytes(payload: object) -> bytes:
    """Return the only byte representation accepted for agent artifacts."""

    try:
        return (
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ArtifactValidationError("Agent artifact is not canonical JSON.") from error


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


def _reason(value: object, context: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or _REASON_CODE.fullmatch(value) is None:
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


def validate_relative_path(value: object, context: str = "Artifact path") -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ArtifactValidationError(f"{context} is invalid.")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise ArtifactValidationError(f"{context} is not contained.")
    if path.as_posix() != value:
        raise ArtifactValidationError(f"{context} is not canonical.")
    reserved = {"CON", "PRN", "AUX", "NUL", "CLOCK$"}
    reserved.update(f"COM{index}" for index in range(1, 10))
    reserved.update(f"LPT{index}" for index in range(1, 10))
    for part in path.parts:
        if (
            not part
            or part.endswith((".", " "))
            or ":" in part
            or any(ord(character) < 32 for character in part)
            or part.split(".", 1)[0].upper() in reserved
        ):
            raise ArtifactValidationError(
                f"{context} contains an unsafe Windows path component."
            )
    return value


def validate_artifact_ref(value: object, context: str = "Artifact reference") -> dict[str, object]:
    payload = _exact(value, {"path", "sha256", "size_bytes"}, context)
    path = validate_relative_path(payload["path"], f"{context} path")
    sha256 = payload["sha256"]
    size = payload["size_bytes"]
    if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
        raise ArtifactValidationError(f"{context} SHA-256 is invalid.")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ArtifactValidationError(f"{context} size is invalid.")
    return {"path": path, "sha256": sha256, "size_bytes": size}


def _optional_ref(value: object, context: str) -> dict[str, object] | None:
    return None if value is None else validate_artifact_ref(value, context)


def validate_snapshot_ref(
    value: object,
    context: str = "StateSnapshot reference",
    *,
    expected_sequence: int | None = None,
) -> dict[str, object]:
    reference = validate_artifact_ref(value, context)
    match = _SNAPSHOT_PATH.fullmatch(str(reference["path"]))
    if match is None:
        raise ArtifactValidationError(f"{context} path is not a canonical StateSnapshot path.")
    if expected_sequence is not None and int(match.group(1)) != expected_sequence:
        raise ArtifactValidationError(f"{context} sequence is invalid.")
    return reference


def _refs(value: object, context: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [validate_artifact_ref(item, context) for item in value]
    paths = [item["path"] for item in result]
    if len(paths) != len(set(paths)):
        raise ArtifactValidationError(f"{context} contains duplicate paths.")
    return sorted(result, key=lambda item: (str(item["path"]), str(item["sha256"]), int(item["size_bytes"])))


def _ids(value: object, context: str) -> list[str]:
    if not isinstance(value, list):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [_identifier(item, context) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return sorted(result)


def _revision(value: object, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _validate_revision_predecessor(
    revision: int, predecessor: object, context: str
) -> dict[str, object] | None:
    parsed = _optional_ref(predecessor, f"{context} predecessor")
    if (revision == 1) != (parsed is None):
        raise ArtifactValidationError(f"{context} revision chain is invalid.")
    return parsed


def validate_plan_graph(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "authority",
            "created_at",
            "nodes",
            "plan_id",
            "previous_plan",
            "revision",
            "schema_version",
        },
        "PlanGraph",
    )
    _schema(payload, PLAN_GRAPH_SCHEMA, "PlanGraph")
    plan_id = _identifier(payload["plan_id"], "PlanGraph ID")
    revision = _revision(payload["revision"], "PlanGraph revision")
    previous = _validate_revision_predecessor(revision, payload["previous_plan"], "PlanGraph")
    authority = payload["authority"]
    if authority not in {"agent", "compatibility_only"}:
        raise ArtifactValidationError("PlanGraph authority is invalid.")
    nodes = validate_plan_nodes(payload["nodes"], authority=authority)
    return {
        "schema_version": PLAN_GRAPH_SCHEMA,
        "plan_id": plan_id,
        "revision": revision,
        "created_at": _created_at(payload["created_at"], "PlanGraph creation time"),
        "previous_plan": previous,
        "authority": authority,
        "nodes": nodes,
    }


def validate_plan_nodes(values: object, *, authority: str = "agent") -> list[dict[str, object]]:
    """Shared node and dependency rules for stored v1 and projected v2 plans."""
    if not isinstance(values, list):
        raise ArtifactValidationError("PlanGraph nodes must be a list.")
    states = {
        "blocked",
        "failed",
        "invalidated",
        "pending",
        "ready",
        "running",
        "superseded",
        "verified",
    }
    nodes: list[dict[str, object]] = []
    for raw in values:
        node = _exact(
            raw,
            {
                "capability_id",
                "compatibility_stage_hint",
                "dependencies",
                "legacy_step_id",
                "node_id",
                "state",
            },
            "PlanGraph node",
        )
        node_id = _identifier(node["node_id"], "PlanGraph node ID")
        capability_id = _identifier(node["capability_id"], "PlanGraph capability ID")
        dependencies = _ids(node["dependencies"], "PlanGraph dependencies")
        if node_id in dependencies:
            raise ArtifactValidationError("PlanGraph node cannot depend on itself.")
        state = node["state"]
        if state not in states:
            raise ArtifactValidationError("PlanGraph node state is invalid.")
        hint = node["compatibility_stage_hint"]
        if hint is not None and (
            isinstance(hint, bool) or not isinstance(hint, int) or not 0 <= hint <= 5
        ):
            raise ArtifactValidationError("PlanGraph compatibility stage hint is invalid.")
        legacy_step_id = node["legacy_step_id"]
        if legacy_step_id is not None:
            legacy_step_id = _identifier(legacy_step_id, "PlanGraph legacy step ID")
        if authority == "compatibility_only" and legacy_step_id is None:
            raise ArtifactValidationError("Compatibility PlanGraph node lacks a legacy identity.")
        nodes.append(
            {
                "node_id": node_id,
                "capability_id": capability_id,
                "dependencies": dependencies,
                "state": state,
                "compatibility_stage_hint": hint,
                "legacy_step_id": legacy_step_id,
            }
        )
    by_id = {node["node_id"]: node for node in nodes}
    if len(by_id) != len(nodes):
        raise ArtifactValidationError("PlanGraph node IDs are duplicated.")
    for node in nodes:
        for dependency in node["dependencies"]:
            if dependency not in by_id:
                raise ArtifactValidationError("PlanGraph dependency is missing.")
            if (
                node["state"] not in {"superseded", "invalidated", "verified"}
                and by_id[dependency]["state"] in {"superseded", "invalidated"}
            ):
                raise ArtifactValidationError("Unexecuted PlanGraph node depends on invalid work.")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node_id: str) -> None:
        if node_id in visiting:
            raise ArtifactValidationError("PlanGraph contains a dependency cycle.")
        if node_id in visited:
            return
        visiting.add(node_id)
        for dependency in by_id[node_id]["dependencies"]:
            visit(dependency)
        visiting.remove(node_id)
        visited.add(node_id)

    for node_id in by_id:
        visit(node_id)
    nodes.sort(key=lambda item: str(item["node_id"]))
    return nodes


def _validate_cost(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {"cost_microusd", "currency", "input_tokens", "output_tokens", "status"},
        "ActionAttempt cost",
    )
    status = payload["status"]
    if status not in {"known", "unknown", "not_applicable"}:
        raise ArtifactValidationError("ActionAttempt cost status is invalid.")
    currency = payload["currency"]
    numbers = [payload["cost_microusd"], payload["input_tokens"], payload["output_tokens"]]
    if status == "known":
        if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
            raise ArtifactValidationError("Known ActionAttempt cost requires a currency.")
        if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in numbers):
            raise ArtifactValidationError("Known ActionAttempt cost values are invalid.")
    else:
        if any(item is not None for item in numbers):
            raise ArtifactValidationError("Unknown ActionAttempt cost cannot contain numeric values.")
        if status == "not_applicable" and currency is not None:
            raise ArtifactValidationError("Not-applicable ActionAttempt cost cannot have a currency.")
        if status == "unknown" and currency is not None and (
            not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None
        ):
            raise ArtifactValidationError("Unknown ActionAttempt currency is invalid.")
    return {
        "status": status,
        "currency": currency,
        "cost_microusd": numbers[0],
        "input_tokens": numbers[1],
        "output_tokens": numbers[2],
    }


def _validate_result(value: object) -> dict[str, object]:
    payload = _exact(value, {"failure_class", "outcome", "reason_code", "state"}, "Action result")
    state = payload["state"]
    outcome = payload["outcome"]
    failure = payload["failure_class"]
    if state not in {"completed", "failed", "interrupted", "rejected"}:
        raise ArtifactValidationError("Action result state is invalid.")
    if outcome not in {"positive", "negative", "inconclusive", "not_assessed"}:
        raise ArtifactValidationError("Action result outcome is invalid.")
    allowed_failures = {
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
    if state == "completed":
        if failure is not None:
            raise ArtifactValidationError("Completed action cannot have a failure class.")
    else:
        if outcome != "not_assessed":
            raise ArtifactValidationError(
                "Non-completed action cannot assert a scientific outcome."
            )
        if failure not in allowed_failures:
            raise ArtifactValidationError("Non-completed action requires a failure class.")
        state_matrix = {
            "failed": {
                "budget_exhausted",
                "code_failure",
                "environment_failure",
                "harness_failure",
                "permission_denied",
                "resource_unavailable",
            },
            "interrupted": {"interrupted"},
            "rejected": {"gate_rejected", "permission_denied", "plan_error"},
        }
        if failure not in state_matrix[state]:
            raise ArtifactValidationError("Action state and failure class are inconsistent.")
    return {
        "state": state,
        "outcome": outcome,
        "failure_class": failure,
        "reason_code": _reason(payload["reason_code"], "Action result reason code"),
    }


def _validate_verifier(value: object) -> dict[str, object]:
    payload = _exact(value, {"artifact", "status"}, "Action verifier")
    status = payload["status"]
    if status not in {"verified", "invalid", "not_run"}:
        raise ArtifactValidationError("Action verifier status is invalid.")
    artifact = _optional_ref(payload["artifact"], "Action verifier artifact")
    if (status == "not_run") != (artifact is None):
        raise ArtifactValidationError("Action verifier status and artifact are inconsistent.")
    return {"status": status, "artifact": artifact}


def validate_action_attempt(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "action_type",
            "attempt_id",
            "attempt_index",
            "cost",
            "created_at",
            "input_artifacts",
            "origin",
            "output_artifacts",
            "plan_node_id",
            "result",
            "schema_version",
            "source_receipt",
            "source_snapshot",
            "verifier",
        },
        "ActionAttempt",
    )
    _schema(payload, ACTION_ATTEMPT_SCHEMA, "ActionAttempt")
    origin = payload["origin"]
    if origin not in {"native", "p14_import"}:
        raise ArtifactValidationError("ActionAttempt origin is invalid.")
    index = payload["attempt_index"]
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        raise ArtifactValidationError("ActionAttempt index is invalid.")
    result = _validate_result(payload["result"])
    source_receipt = _optional_ref(payload["source_receipt"], "ActionAttempt source receipt")
    if origin == "p14_import":
        if source_receipt is None or result["outcome"] != "not_assessed":
            raise ArtifactValidationError("P14 ActionAttempt cannot assert a scientific outcome.")
    elif source_receipt is not None:
        raise ArtifactValidationError("Native ActionAttempt cannot claim a P14 source receipt.")
    return {
        "schema_version": ACTION_ATTEMPT_SCHEMA,
        "attempt_id": _identifier(payload["attempt_id"], "ActionAttempt ID"),
        "plan_node_id": _identifier(payload["plan_node_id"], "ActionAttempt plan node ID"),
        "attempt_index": index,
        "created_at": _created_at(payload["created_at"], "ActionAttempt creation time"),
        "source_snapshot": validate_snapshot_ref(payload["source_snapshot"], "ActionAttempt source snapshot"),
        "origin": origin,
        "action_type": _identifier(payload["action_type"], "ActionAttempt action type"),
        "result": result,
        "input_artifacts": _refs(payload["input_artifacts"], "ActionAttempt inputs"),
        "output_artifacts": _refs(payload["output_artifacts"], "ActionAttempt outputs"),
        "cost": _validate_cost(payload["cost"]),
        "verifier": _validate_verifier(payload["verifier"]),
        "source_receipt": source_receipt,
    }


def validate_evidence(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "artifact",
            "created_at",
            "derived_from",
            "evidence_id",
            "integrity_status",
            "kind",
            "previous_revision",
            "reason_code",
            "revision",
            "schema_version",
            "scientific_validity",
            "source_attempt",
            "status",
        },
        "Evidence",
    )
    _schema(payload, EVIDENCE_SCHEMA, "Evidence")
    revision = _revision(payload["revision"], "Evidence revision")
    kind = payload["kind"]
    if kind not in {"artifact", "experiment_result", "legacy_engineering", "source", "verifier_verdict"}:
        raise ArtifactValidationError("Evidence kind is invalid.")
    status = payload["status"]
    if status not in {"active", "invalidated"}:
        raise ArtifactValidationError("Evidence status is invalid.")
    integrity = payload["integrity_status"]
    if integrity not in {"verified", "unverified"}:
        raise ArtifactValidationError("Evidence integrity status is invalid.")
    scientific = payload["scientific_validity"]
    if scientific not in {"established", "not_applicable", "not_established"}:
        raise ArtifactValidationError("Evidence scientific validity is invalid.")
    reason = _reason(payload["reason_code"], "Evidence reason code", nullable=True)
    if (status == "invalidated") != (reason is not None):
        raise ArtifactValidationError("Evidence status and reason code are inconsistent.")
    source_attempt = _optional_ref(payload["source_attempt"], "Evidence source attempt")
    if kind == "legacy_engineering":
        if integrity != "verified" or scientific != "not_established" or source_attempt is None:
            raise ArtifactValidationError("Legacy engineering evidence cannot assert scientific validity.")
    if scientific == "established" and integrity != "verified":
        raise ArtifactValidationError(
            "Scientifically established Evidence requires verified integrity."
        )
    if kind in {"experiment_result", "source"} and scientific == "not_applicable":
        raise ArtifactValidationError(
            "Scientific source or experiment Evidence cannot be not-applicable."
        )
    return {
        "schema_version": EVIDENCE_SCHEMA,
        "evidence_id": _identifier(payload["evidence_id"], "Evidence ID"),
        "revision": revision,
        "created_at": _created_at(payload["created_at"], "Evidence creation time"),
        "kind": kind,
        "artifact": validate_artifact_ref(payload["artifact"], "Evidence artifact"),
        "status": status,
        "integrity_status": integrity,
        "scientific_validity": scientific,
        "previous_revision": _validate_revision_predecessor(revision, payload["previous_revision"], "Evidence"),
        "derived_from": _refs(payload["derived_from"], "Evidence derivations"),
        "source_attempt": source_attempt,
        "reason_code": reason,
    }
