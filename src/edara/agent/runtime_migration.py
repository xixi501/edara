"""Explicit persisted-source migration for an engineering continuation."""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Mapping

from .contracts import canonical_json_bytes
from .store_v2 import (
    CommitBatch,
    ObjectCodec,
    StateRef,
    StateStoreError,
    StateUpdate,
)


SCHEMA = "edara.source-migration/v1"


def _manifest(value: object, name: str) -> dict[str, object]:
    if (
        not isinstance(value, Mapping)
        or set(value) != {"runtime_schema", "package_sources"}
        or value["runtime_schema"] != "edara.agent-runtime/v1"
        or not isinstance(value["package_sources"], Mapping)
        or not value["package_sources"]
    ):
        raise StateStoreError(f"Source migration {name} is invalid.")
    packages = {}
    for path, digest in value["package_sources"].items():
        if (
            not isinstance(path, str)
            or not path
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            raise StateStoreError(f"Source migration {name} package identity is invalid.")
        try:
            int(digest, 16)
        except ValueError as error:
            raise StateStoreError(
                f"Source migration {name} package identity is invalid."
            ) from error
        packages[path] = digest
    return {
        "runtime_schema": value["runtime_schema"],
        "package_sources": dict(sorted(packages.items())),
    }


def validate_source_migration(value: object) -> dict[str, object]:
    fields = {
        "schema_version",
        "migration_id",
        "source_run_id",
        "source_head",
        "source_source_manifest",
        "target_source_manifest",
        "reason",
        "created_at",
    }
    if (
        not isinstance(value, Mapping)
        or set(value) != fields
        or value["schema_version"] != SCHEMA
    ):
        raise StateStoreError("Source migration fields differ.")
    source_head = StateRef.parse(value["source_head"])
    source_run_id = value["source_run_id"]
    if (
        not isinstance(source_run_id, str)
        or not source_run_id
        or source_head.run_id != source_run_id
    ):
        raise StateStoreError("Source migration run identity is invalid.")
    reason = value["reason"]
    created_at = value["created_at"]
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > 4000
        or not isinstance(created_at, str)
        or not created_at
    ):
        raise StateStoreError("Source migration reason or time is invalid.")
    body = {
        "schema_version": SCHEMA,
        "source_run_id": source_run_id,
        "source_head": source_head.as_dict(),
        "source_source_manifest": _manifest(
            value["source_source_manifest"], "source manifest"
        ),
        "target_source_manifest": _manifest(
            value["target_source_manifest"], "target manifest"
        ),
        "reason": reason,
        "created_at": created_at,
    }
    expected = "source-migration-" + hashlib.sha256(
        canonical_json_bytes(body)
    ).hexdigest()
    if value["migration_id"] != expected:
        raise StateStoreError("Source migration identity differs from its content.")
    return {"migration_id": expected, **body}


def build_source_migration(
    *,
    source_run_id: str,
    source_head: Mapping[str, object],
    source_source_manifest: Mapping[str, object],
    target_source_manifest: Mapping[str, object],
    reason: str,
    created_at: str,
) -> dict[str, object]:
    body = {
        "schema_version": SCHEMA,
        "source_run_id": source_run_id,
        "source_head": StateRef.parse(source_head).as_dict(),
        "source_source_manifest": dict(source_source_manifest),
        "target_source_manifest": dict(target_source_manifest),
        "reason": reason,
        "created_at": created_at,
    }
    return validate_source_migration(
        {
            "migration_id": "source-migration-"
            + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
            **body,
        }
    )


def record_source_migration(store, migration: Mapping[str, object]) -> Mapping[str, object]:
    normalized = validate_source_migration(migration)
    ref = store.put_object("research_artifact", normalized)
    store.commit(
        store.head(),
        CommitBatch(
            (
                StateUpdate("source_migrations", "current", ref),
                StateUpdate("research_artifacts", ref.sha256, ref),
            ),
            (ref,),
            reason="source_migration_recorded",
        ),
    )
    return ref


def require_source_migration(view, *, target_source_manifest) -> dict[str, object]:
    ref = view.reference("source_migrations", "current")
    if ref is None:
        raise StateStoreError("Migrated run lacks its source migration record.")
    migration = validate_source_migration(view.read_object(ref))
    if migration["target_source_manifest"] != _manifest(
        target_source_manifest, "target manifest"
    ):
        raise StateStoreError("Source migration target does not match this runtime.")
    return migration


def cancel_stale_pending_plan_turn(store, *, created_at):
    """Close a pre-migration planning turn so Policy can select under the new code."""

    from .run_control import control_batch, run_status
    from .turn_state import pending_turn

    turn = pending_turn(store.view())
    if (
        turn is None
        or turn['selected_action']['action_type'] != 'propose_plan_delta'
        or run_status(store.view(), fast=True)['status'] != 'running'
    ):
        return None
    batch = control_batch(
        store,
        status='paused',
        reason_code='source_migration_superseded_turn',
        created_at=created_at,
        turn_id=turn['turn_id'],
    )
    control_ref = batch.updates[0].value
    combined = CommitBatch(
        (
            *batch.updates,
            StateUpdate('turn_outcomes', turn['turn_id'], control_ref),
        ),
        (*batch.audit_refs, control_ref),
        reason='source_migration_superseded_turn',
    )
    return store.commit(store.head(), combined)


def migrate_run(
    source,
    target,
    *,
    reason: str,
    created_at: str,
) -> dict[str, object]:
    from . import runtime

    source_dir = runtime.local_directory(source)
    target_dir = runtime.local_directory(target, must_exist=False)
    if target_dir.exists():
        raise StateStoreError("Source migration target must not already exist.")
    source_store = runtime.open_store(
        source_dir,
        writable=False,
        allow_source_mismatch=True,
        allow_source_migration=True,
    )
    try:
        source_head = source_store.head()
        source_manifest = source_store._metadata["source_manifest"]
    finally:
        source_store.close()
    shutil.copytree(source_dir, target_dir)
    for lock in target_dir.rglob(".writer.lock"):
        lock.unlink()
    target_manifest = {
        "runtime_schema": "edara.agent-runtime/v1",
        "package_sources": runtime.package_sources(),
    }
    target_store = runtime.open_store(
        target_dir,
        writable=True,
        allow_source_migration=True,
    )
    try:
        migration = build_source_migration(
            source_run_id=source_head.run_id,
            source_head=source_head.as_dict(),
            source_source_manifest=source_manifest,
            target_source_manifest=target_manifest,
            reason=reason,
            created_at=created_at,
        )
        ref = record_source_migration(target_store, migration)
        return {
            "schema_version": "edara.source-migration-result/v1",
            "source_run_dir": str(source_dir),
            "target_run_dir": str(target_dir),
            "source_head": source_head.as_dict(),
            "migration_ref": ref.as_dict(),
        }
    finally:
        target_store.close()


CODEC = ObjectCodec(
    "research_artifact",
    SCHEMA,
    validate_source_migration,
    "artifact_json",
)
