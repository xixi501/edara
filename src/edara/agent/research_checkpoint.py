"""Verified-prefix checkpoint export/import for a fresh research run."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Mapping

from edara.errors import ArtifactValidationError

from .contracts import canonical_json_bytes
from .research_capability_routing import latest_output
from .research_evidence_skills import (
    ATOM_EXTRACT_CAPABILITY,
    ATOM_FOCUS_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
    EVIDENCE_STATEMENT_CAPABILITY,
    PDF_PARSE_CAPABILITY,
)
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .task_state import read_task_root


SCHEMA = "edara.research-checkpoint/v1"
SCHEMA_V2 = "edara.research-checkpoint/v2"
OUTPUTS = {
    PDF_PARSE_CAPABILITY: "parsed_index_sha256",
    ATOM_EXTRACT_CAPABILITY: "atom_set_sha256",
    ATOM_FOCUS_CAPABILITY: "focus_portfolio_sha256",
    EVIDENCE_QUERY_CAPABILITY: "evidence_plan_sha256",
}
RESUME_CAPABILITIES = {
    EVIDENCE_STATEMENT_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
}


def _sha(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ArtifactValidationError(f"{context} is not a SHA-256 digest.")
    return value


def validate_checkpoint(value: object) -> dict[str, object]:
    fields = {
        "schema_version",
        "checkpoint_id",
        "source_run_id",
        "source_state_ref",
        "source_code_identity",
        "topic_sha256",
        "artifacts",
        "outputs",
        "created_at",
    }
    if (
        not isinstance(value, Mapping)
        or set(value) != fields
        or value["schema_version"] != SCHEMA
    ):
        raise ArtifactValidationError("Research checkpoint fields differ.")
    source_ref = StateRef.parse(value["source_state_ref"])
    if value["source_run_id"] != source_ref.run_id:
        raise ArtifactValidationError("Research checkpoint source run differs.")
    source_identity = value["source_code_identity"]
    if (
        not isinstance(source_identity, Mapping)
        or set(source_identity) != {"runtime_schema", "package_sources"}
        or not isinstance(source_identity["package_sources"], Mapping)
    ):
        raise ArtifactValidationError("Research checkpoint source identity is invalid.")
    artifacts = value["artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise ArtifactValidationError("Research checkpoint artifacts are missing.")
    normalized_artifacts = []
    seen = set()
    for item in artifacts:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"sha256", "object_schema", "value"}
            or not isinstance(item["object_schema"], str)
            or not isinstance(item["value"], Mapping)
            or item["value"].get("schema_version") != item["object_schema"]
        ):
            raise ArtifactValidationError("Research checkpoint artifact fields differ.")
        sha = _sha(item["sha256"], "Research checkpoint artifact")
        if sha in seen:
            raise ArtifactValidationError("Research checkpoint artifact is duplicated.")
        seen.add(sha)
        normalized_artifacts.append(
            {
                "sha256": sha,
                "object_schema": item["object_schema"],
                "value": dict(item["value"]),
            }
        )
    outputs = value["outputs"]
    if not isinstance(outputs, Mapping) or set(outputs) != set(OUTPUTS):
        raise ArtifactValidationError("Research checkpoint outputs differ.")
    normalized_outputs = {}
    for capability, output_name in OUTPUTS.items():
        row = outputs[capability]
        if not isinstance(row, Mapping) or set(row) != {output_name}:
            raise ArtifactValidationError("Research checkpoint output fields differ.")
        sha = _sha(row[output_name], "Research checkpoint output")
        if sha not in seen:
            raise ArtifactValidationError("Research checkpoint output is not bundled.")
        normalized_outputs[capability] = {output_name: sha}
    body = {
        "schema_version": SCHEMA,
        "source_run_id": source_ref.run_id,
        "source_state_ref": source_ref.as_dict(),
        "source_code_identity": {
            "runtime_schema": source_identity["runtime_schema"],
            "package_sources": dict(sorted(source_identity["package_sources"].items())),
        },
        "topic_sha256": _sha(value["topic_sha256"], "Research checkpoint topic"),
        "artifacts": normalized_artifacts,
        "outputs": normalized_outputs,
        "created_at": value["created_at"],
    }
    expected = "research-checkpoint-" + hashlib.sha256(
        canonical_json_bytes(body)
    ).hexdigest()
    if value["checkpoint_id"] != expected:
        raise ArtifactValidationError("Research checkpoint identity differs.")
    return {"checkpoint_id": expected, **body}


def validate_checkpoint_v2(value: object) -> dict[str, object]:
    fields = {
        "schema_version",
        "checkpoint_id",
        "source_run_id",
        "source_state_ref",
        "source_code_identity",
        "topic_sha256",
        "artifacts",
        "outputs",
        "resume_capability",
        "created_at",
    }
    if (
        not isinstance(value, Mapping)
        or set(value) != fields
        or value["schema_version"] != SCHEMA_V2
    ):
        raise ArtifactValidationError("Research checkpoint v2 fields differ.")
    source_ref = StateRef.parse(value["source_state_ref"])
    if value["source_run_id"] != source_ref.run_id:
        raise ArtifactValidationError("Research checkpoint v2 source run differs.")
    source_identity = value["source_code_identity"]
    if (
        not isinstance(source_identity, Mapping)
        or set(source_identity) != {"runtime_schema", "package_sources"}
        or not isinstance(source_identity["package_sources"], Mapping)
    ):
        raise ArtifactValidationError(
            "Research checkpoint v2 source identity is invalid."
        )
    resume_capability = value["resume_capability"]
    if (
        not isinstance(resume_capability, str)
        or resume_capability not in RESUME_CAPABILITIES
    ):
        raise ArtifactValidationError(
            "Research checkpoint v2 resume capability is invalid."
        )
    artifacts = value["artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise ArtifactValidationError("Research checkpoint v2 artifacts are missing.")
    normalized_artifacts = []
    seen = set()
    for item in artifacts:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"sha256", "kind", "object_schema", "encoding", "payload"}
            or not isinstance(item["object_schema"], str)
            or item["kind"] not in {"research_artifact", "research_pdf", "research_text"}
            or item["encoding"] not in {"json", "base64"}
        ):
            raise ArtifactValidationError(
                "Research checkpoint v2 artifact fields differ."
            )
        if item["encoding"] == "json":
            if (
                item["kind"] != "research_artifact"
                or not isinstance(item["payload"], Mapping)
                or item["payload"].get("schema_version") != item["object_schema"]
            ):
                raise ArtifactValidationError(
                    "Research checkpoint v2 JSON artifact is invalid."
                )
            payload = dict(item["payload"])
        else:
            if (
                item["kind"] not in {"research_pdf", "research_text"}
                or not isinstance(item["payload"], str)
            ):
                raise ArtifactValidationError(
                    "Research checkpoint v2 binary artifact is invalid."
                )
            try:
                decoded = base64.b64decode(item["payload"], validate=True)
            except ValueError as error:
                raise ArtifactValidationError(
                    "Research checkpoint v2 binary payload is invalid."
                ) from error
            if base64.b64encode(decoded).decode("ascii") != item["payload"]:
                raise ArtifactValidationError(
                    "Research checkpoint v2 binary payload is not canonical."
                )
            payload = item["payload"]
        sha = _sha(item["sha256"], "Research checkpoint v2 artifact")
        if sha in seen:
            raise ArtifactValidationError(
                "Research checkpoint v2 artifact is duplicated."
            )
        seen.add(sha)
        normalized_artifacts.append(
            {
                "sha256": sha,
                "kind": item["kind"],
                "object_schema": item["object_schema"],
                "encoding": item["encoding"],
                "payload": payload,
            }
        )
    outputs = value["outputs"]
    if not isinstance(outputs, Mapping) or not outputs:
        raise ArtifactValidationError("Research checkpoint v2 outputs differ.")
    normalized_outputs = {}
    for capability, row in outputs.items():
        if not isinstance(capability, str) or not isinstance(row, Mapping) or not row:
            raise ArtifactValidationError(
                "Research checkpoint v2 output fields differ."
            )
        normalized_row = {}
        for output_name, output_sha in row.items():
            if (
                not isinstance(output_name, str)
                or not output_name
                or _sha(output_sha, "Research checkpoint v2 output") not in seen
            ):
                raise ArtifactValidationError(
                    "Research checkpoint v2 output is invalid or not bundled."
                )
            normalized_row[output_name] = output_sha
        normalized_outputs[capability] = normalized_row
    body = {
        "schema_version": SCHEMA_V2,
        "source_run_id": source_ref.run_id,
        "source_state_ref": source_ref.as_dict(),
        "source_code_identity": {
            "runtime_schema": source_identity["runtime_schema"],
            "package_sources": dict(sorted(source_identity["package_sources"].items())),
        },
        "topic_sha256": _sha(value["topic_sha256"], "Research checkpoint v2 topic"),
        "artifacts": normalized_artifacts,
        "outputs": normalized_outputs,
        "resume_capability": resume_capability,
        "created_at": value["created_at"],
    }
    expected = "research-checkpoint-v2-" + hashlib.sha256(
        canonical_json_bytes(body)
    ).hexdigest()
    if value["checkpoint_id"] != expected:
        raise ArtifactValidationError(
            "Research checkpoint v2 identity differs."
        )
    return {"checkpoint_id": expected, **body}


def _hash_strings(value: object):
    if isinstance(value, Mapping):
        for item in value.values():
            yield from _hash_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _hash_strings(item)
    elif (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    ):
        yield value


def export_checkpoint(source_store, *, created_at: str) -> dict[str, object]:
    view = source_store.view()
    root = read_task_root(view)
    topic_ref = view.reference("inputs", root["initial_input_capsules"][0]["sha256"])
    topic = source_store.read_object(topic_ref)
    roots = {
        latest_output(view, capability, output_name)
        for capability, output_name in OUTPUTS.items()
    }
    pending = list(sorted(roots))
    artifacts = {}
    while pending:
        sha = pending.pop()
        if sha in artifacts or view.reference("research_artifacts", sha) is None:
            continue
        ref = view.reference("research_artifacts", sha)
        try:
            value = source_store.read_object(ref)
        except StateStoreError as error:
            if "Binary object requires read_blob" in str(error):
                continue
            raise
        artifacts[sha] = {
            "sha256": sha,
            "object_schema": ref.object_schema,
            "value": value,
        }
        pending.extend(
            sorted(
                set(_hash_strings(value))
                - set(artifacts)
                - set(pending)
            )
        )
    outputs = {
        capability: {output_name: latest_output(view, capability, output_name)}
        for capability, output_name in OUTPUTS.items()
    }
    body = {
        "schema_version": SCHEMA,
        "source_run_id": view.state_ref.run_id,
        "source_state_ref": view.state_ref.as_dict(),
        "source_code_identity": source_store._metadata["source_manifest"],
        "topic_sha256": topic["source_sha256"],
        "artifacts": [artifacts[key] for key in sorted(artifacts)],
        "outputs": outputs,
        "created_at": created_at,
    }
    return validate_checkpoint(
        {
            "checkpoint_id": "research-checkpoint-"
            + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
            **body,
        }
    )


def export_checkpoint_v2(
    source_store,
    *,
    created_at: str,
    resume_capability: str,
) -> dict[str, object]:
    if resume_capability not in RESUME_CAPABILITIES:
        raise StateStoreError("Research checkpoint v2 resume capability is invalid.")
    specs = dict(OUTPUTS)
    if resume_capability == EVIDENCE_RELATION_CAPABILITY:
        specs[EVIDENCE_STATEMENT_CAPABILITY] = "statement_index_sha256"
    view = source_store.view()
    root = read_task_root(view)
    topic_ref = view.reference("inputs", root["initial_input_capsules"][0]["sha256"])
    topic = source_store.read_object(topic_ref)
    roots = {
        latest_output(view, capability, output_name)
        for capability, output_name in specs.items()
    }
    pending = list(sorted(roots))
    artifacts = {}
    while pending:
        sha = pending.pop()
        if sha in artifacts or view.reference("research_artifacts", sha) is None:
            continue
        ref = view.reference("research_artifacts", sha)
        if ref.kind in {"research_pdf", "research_text"}:
            artifacts[sha] = {
                "sha256": sha,
                "kind": ref.kind,
                "object_schema": ref.object_schema,
                "encoding": "base64",
                "payload": base64.b64encode(
                    source_store.read_blob(ref)
                ).decode("ascii"),
            }
            continue
        value = source_store.read_object(ref)
        artifacts[sha] = {
            "sha256": sha,
            "kind": ref.kind,
            "object_schema": ref.object_schema,
            "encoding": "json",
            "payload": value,
        }
        pending.extend(
            sorted(
                set(_hash_strings(value))
                - set(artifacts)
                - set(pending)
            )
        )
    outputs = {
        capability: {output_name: latest_output(view, capability, output_name)}
        for capability, output_name in specs.items()
    }
    body = {
        "schema_version": SCHEMA_V2,
        "source_run_id": view.state_ref.run_id,
        "source_state_ref": view.state_ref.as_dict(),
        "source_code_identity": source_store._metadata["source_manifest"],
        "topic_sha256": topic["source_sha256"],
        "artifacts": [artifacts[key] for key in sorted(artifacts)],
        "outputs": outputs,
        "resume_capability": resume_capability,
        "created_at": created_at,
    }
    return validate_checkpoint_v2(
        {
            "checkpoint_id": "research-checkpoint-v2-"
            + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
            **body,
        }
    )


def _validate_any_checkpoint(value: object) -> dict[str, object]:
    if isinstance(value, Mapping) and value.get("schema_version") == SCHEMA_V2:
        return validate_checkpoint_v2(value)
    return validate_checkpoint(value)


def import_checkpoint(store, checkpoint: Mapping[str, object]) -> dict[str, object]:
    value = _validate_any_checkpoint(checkpoint)
    updates = []
    for artifact in value["artifacts"]:
        if artifact.get("encoding") == "base64":
            ref = store.put_blob(
                artifact["kind"],
                artifact["object_schema"],
                base64.b64decode(artifact["payload"], validate=True),
            )
        elif artifact.get("encoding") == "json":
            ref = store.put_object(artifact["kind"], artifact["payload"])
        else:
            ref = store.put_object("research_artifact", artifact["value"])
        if ref.sha256 != artifact["sha256"]:
            raise StateStoreError("Imported checkpoint artifact digest differs.")
        updates.append(StateUpdate("research_artifacts", ref.sha256, ref))
    checkpoint_ref = store.put_object("research_artifact", value)
    updates.extend(
        (
            StateUpdate("research_artifacts", checkpoint_ref.sha256, checkpoint_ref),
            StateUpdate("research_checkpoints", "current", checkpoint_ref),
        )
    )
    store.commit(
        store.head(),
        CommitBatch(
            tuple(updates),
            (checkpoint_ref,),
            reason="research_checkpoint_imported",
        ),
    )
    return value


def load_checkpoint(path) -> dict[str, object]:
    source = Path(path)
    if not source.is_file():
        raise StateStoreError("Research checkpoint file is unavailable.")
    return _validate_any_checkpoint(
        json.loads(source.read_text(encoding="utf-8"))
    )


def checkpoint_output(view, *, capability_id: str, name: str):
    ref = view.reference("research_checkpoints", "current")
    if ref is None:
        return None
    checkpoint = _validate_any_checkpoint(view.read_object(ref))
    output = checkpoint["outputs"].get(capability_id)
    return None if output is None else output.get(name)


def checkpoint_plan_node(checkpoint: Mapping[str, object]) -> dict[str, object]:
    value = _validate_any_checkpoint(checkpoint)
    digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    capability = value.get("resume_capability", EVIDENCE_STATEMENT_CAPABILITY)
    label = capability.replace(".", "-")
    return {
        "node_id": f"node-checkpoint-{label}-" + digest,
        "capability_id": capability,
        "dependencies": [],
        "state": "ready",
        "compatibility_stage_hint": None,
        "legacy_step_id": None,
    }


def checkpoint_artifact_sha256s(view, *, plan_node_id: str) -> set[str]:
    ref = view.reference("research_checkpoints", "current")
    if ref is None:
        return set()
    checkpoint = _validate_any_checkpoint(view.read_object(ref))
    if checkpoint_plan_node(checkpoint)["node_id"] != plan_node_id:
        return set()
    return {str(item["sha256"]) for item in checkpoint["artifacts"]}


CODECS = (
    ObjectCodec("research_artifact", SCHEMA, validate_checkpoint, "artifact_json"),
    ObjectCodec(
        "research_artifact",
        SCHEMA_V2,
        validate_checkpoint_v2,
        "artifact_json",
    ),
)
