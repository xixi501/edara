"""Verified-prefix checkpoint export/import for a fresh research run."""
from __future__ import annotations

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
    EVIDENCE_STATEMENT_CAPABILITY,
    PDF_PARSE_CAPABILITY,
)
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .task_state import read_task_root


SCHEMA = "edara.research-checkpoint/v1"
OUTPUTS = {
    PDF_PARSE_CAPABILITY: "parsed_index_sha256",
    ATOM_EXTRACT_CAPABILITY: "atom_set_sha256",
    ATOM_FOCUS_CAPABILITY: "focus_portfolio_sha256",
    EVIDENCE_QUERY_CAPABILITY: "evidence_plan_sha256",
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


def import_checkpoint(store, checkpoint: Mapping[str, object]) -> dict[str, object]:
    value = validate_checkpoint(checkpoint)
    updates = []
    for artifact in value["artifacts"]:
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
    return validate_checkpoint(json.loads(source.read_text(encoding="utf-8")))


def checkpoint_output(view, *, capability_id: str, name: str):
    ref = view.reference("research_checkpoints", "current")
    if ref is None:
        return None
    checkpoint = validate_checkpoint(view.read_object(ref))
    output = checkpoint["outputs"].get(capability_id)
    return None if output is None else output.get(name)


def checkpoint_plan_node(checkpoint: Mapping[str, object]) -> dict[str, object]:
    value = validate_checkpoint(checkpoint)
    digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    return {
        "node_id": "node-checkpoint-evidence-statement-extract-" + digest,
        "capability_id": EVIDENCE_STATEMENT_CAPABILITY,
        "dependencies": [],
        "state": "ready",
        "compatibility_stage_hint": None,
        "legacy_step_id": None,
    }


CODEC = ObjectCodec("research_artifact", SCHEMA, validate_checkpoint, "artifact_json")
