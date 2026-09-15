"""Audit-authoritative, rebuildable science and context projections.

The audit state store remains the only authority. The two databases created
here contain deterministic projections for readers that need a smaller
surface. They never accept writes from research code and can always be
deleted and rebuilt from the audit store.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .contracts import canonical_json_bytes
from .store_v2 import (ObjectRef, StateRef, StateStoreError, _json_bytes,
                       canonical_bytes, digest)


SCIENCE_SCHEMA = "edara.science-projection-store/v1"
CONTEXT_SCHEMA = "edara.context-projection-store/v1"
PROJECTION_SCHEMA = "edara.derived-projection/v1"
SCIENCE_PROJECTOR_VERSION = "science-projector-v1"
CONTEXT_PROJECTOR_VERSION = "context-projector-v1"

# Collections that are allowed to be materialised in the science projection.
# Audit, model-call, request and diagnostic collections deliberately remain in
# the authoritative store until a domain artifact has been committed.
SCIENCE_COLLECTIONS = frozenset({
    "task", "inputs", "plan", "plan_nodes", "research_artifacts", "evidence",
    "executions", "skill_invocations", "turn_decisions", "turn_invocations",
    "turn_outcomes", "action_attempts", "pivot_cases", "resource_supplies",
    "experiment_inputs", "exploration_basis", "measurements",
    "experiment_definitions", "experiment_checkers",
    "experiment_qualifications", "claims", "completions",
})

# Context material is useful for reproducing what a model actually saw, but it
# is never evidence and is never read as a scientific fact.
CONTEXT_COLLECTIONS = frozenset({
    "contexts", "model_requests", "policy_views", "output_feedback",
    "output_compositions", "output_reuses", "model_calls",
})

# These are auditable Harness inputs or transport records, not findings.
SCIENCE_EXCLUDED_SCHEMAS = frozenset({
    "edara.subject-api-request/v1",
    "edara.subject-api-request/v2",
    "edara.model-output-format/v1",
})


_DDL = """
CREATE TABLE metadata (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    payload BLOB NOT NULL
);
CREATE TABLE head (
    sequence INTEGER PRIMARY KEY,
    audit_event_digest TEXT NOT NULL,
    audit_state_digest TEXT NOT NULL,
    projector_version TEXT NOT NULL,
    manifest_digest TEXT NOT NULL
);
CREATE TABLE records (
    sequence INTEGER NOT NULL,
    record_kind TEXT NOT NULL,
    record_key TEXT NOT NULL,
    collection TEXT,
    item_key TEXT,
    object_kind TEXT,
    object_schema TEXT,
    object_digest TEXT,
    size_bytes INTEGER,
    payload BLOB NOT NULL,
    PRIMARY KEY(sequence, record_kind, record_key)
);
CREATE TABLE aux_records (
    aux_id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_event_digest TEXT NOT NULL,
    record_kind TEXT NOT NULL,
    record_key TEXT NOT NULL,
    payload BLOB NOT NULL,
    payload_digest TEXT NOT NULL,
    UNIQUE(record_kind, record_key)
);
"""


def _projection_path(run_dir: Path, kind: str) -> Path:
    return Path(run_dir) / "control" / kind / "v1" / f"{kind}.sqlite3"


def _digest_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _raw_record(audit_store, reference: ObjectRef) -> tuple[bytes, str, str]:
    """Return exact canonical bytes plus public object identity."""
    codec = audit_store._codecs.get((reference.kind, reference.object_schema))
    if codec is None:
        raise StateStoreError("Projection object codec is unavailable.")
    value = audit_store._verified_content(reference)
    if codec.encoding == "bytes":
        if not isinstance(value, bytes):
            raise StateStoreError("Projection binary object changed type.")
        return value, reference.kind, reference.object_schema
    if not isinstance(value, dict):
        raise StateStoreError("Projection JSON object changed type.")
    return _json_bytes(value, codec.encoding), reference.kind, reference.object_schema


def _record_payload(row: Mapping[str, object]) -> bytes:
    payload = row.get("payload")
    if not isinstance(payload, bytes):
        raise StateStoreError("Projection record payload must be bytes.")
    return payload


def _manifest(rows: Sequence[Mapping[str, object]]) -> bytes:
    body = []
    for row in rows:
        payload = _record_payload(row)
        body.append({
            "kind": str(row["kind"]),
            "key": str(row["key"]),
            "collection": row.get("collection"),
            "item_key": row.get("item_key"),
            "object_kind": row.get("object_kind"),
            "object_schema": row.get("object_schema"),
            "object_digest": row.get("object_digest"),
            "size_bytes": row.get("size_bytes"),
            "payload_digest": _digest_bytes(payload),
        })
    body.sort(key=lambda item: (str(item["kind"]), str(item["key"])))
    return canonical_json_bytes(body)


@dataclass(frozen=True)
class ProjectionStatus:
    science_sequence: int | None
    context_sequence: int | None
    audit_sequence: int
    current: bool
    science_version: str
    context_version: str
    error: str | None = None

    def as_dict(self) -> dict[str, object]:
        result = {
            "schema_version": PROJECTION_SCHEMA,
            "audit_sequence": self.audit_sequence,
            "science_sequence": self.science_sequence,
            "context_sequence": self.context_sequence,
            "current": self.current,
            "science_projector": self.science_version,
            "context_projector": self.context_version,
        }
        if self.error is not None:
            result["error"] = self.error
        return result


class _DerivedStore:
    def __init__(
        self,
        run_dir: Path,
        kind: str,
        schema: str,
        projector_version: str,
        *,
        writable: bool = False,
        create: bool = False,
    ) -> None:
        if kind not in {"science", "context"}:
            raise StateStoreError("Derived projection kind is invalid.")
        self.kind = kind
        self.schema = schema
        self.projector_version = projector_version
        self.run_dir = Path(run_dir)
        self.path = _projection_path(self.run_dir, kind)
        self.writable = writable
        self.connection: sqlite3.Connection | None = None
        if create:
            if self.path.exists():
                raise StateStoreError("Derived projection exists and cannot be overwritten.")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, isolation_level=None)
            self.connection.executescript(_DDL)
            metadata = {
                "schema_version": schema,
                "projector_version": projector_version,
                "projection_kind": kind,
            }
            self.connection.execute(
                "INSERT INTO metadata VALUES (1,?)",
                (canonical_bytes(metadata),),
            )
            return
        if not self.path.is_file():
            raise StateStoreError("Derived projection database is missing.")
        mode = "rw" if writable else "ro"
        self.connection = sqlite3.connect(
            self.path.as_uri() + f"?mode={mode}",
            uri=True,
            isolation_level=None,
        )
        if not writable:
            self.connection.execute("PRAGMA query_only=ON")
        try:
            self._verify()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _require_open(self) -> sqlite3.Connection:
        if self.connection is None:
            raise StateStoreError("Derived projection is closed.")
        return self.connection

    def _metadata(self) -> dict[str, object]:
        row = self._require_open().execute(
            "SELECT payload FROM metadata WHERE singleton=1"
        ).fetchone()
        if row is None:
            raise StateStoreError("Derived projection metadata is missing.")
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError) as error:
            raise StateStoreError("Derived projection metadata is corrupt.") from error
        expected = {
            "schema_version": self.schema,
            "projector_version": self.projector_version,
            "projection_kind": self.kind,
        }
        if value != expected or canonical_bytes(value) != row[0]:
            raise StateStoreError("Derived projection metadata differs.")
        return value

    def head(self) -> tuple[int, str, str] | None:
        rows = self._require_open().execute(
            "SELECT sequence,audit_event_digest,audit_state_digest FROM head"
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise StateStoreError("Derived projection has multiple heads.")
        return int(rows[0][0]), str(rows[0][1]), str(rows[0][2])

    def _verify(self) -> None:
        connection = self._require_open()
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise StateStoreError("Derived projection SQLite integrity check failed.")
        self._metadata()
        head_rows = connection.execute(
            "SELECT sequence,audit_event_digest,audit_state_digest,projector_version,manifest_digest "
            "FROM head"
        ).fetchall()
        if not head_rows:
            return
        if len(head_rows) != 1:
            raise StateStoreError("Derived projection has multiple heads.")
        sequence, event_digest, state_digest, projector, manifest_digest = head_rows[0]
        if projector != self.projector_version:
            raise StateStoreError("Derived projection uses another projector version.")
        rows = connection.execute(
            "SELECT record_kind,record_key,collection,item_key,object_kind,object_schema,"
            "object_digest,size_bytes,payload FROM records WHERE sequence=?",
            (sequence,),
        ).fetchall()
        manifest = _manifest([
            {
                "kind": row[0],
                "key": row[1],
                "collection": row[2],
                "item_key": row[3],
                "object_kind": row[4],
                "object_schema": row[5],
                "object_digest": row[6],
                "size_bytes": row[7],
                "payload": row[8],
            }
            for row in rows
        ])
        if _digest_bytes(manifest) != manifest_digest:
            raise StateStoreError("Derived projection manifest differs.")
        for row in rows:
            payload = row[8]
            if not isinstance(payload, bytes):
                raise StateStoreError("Derived projection payload is invalid.")
            if row[7] is not None and int(row[7]) != len(payload):
                raise StateStoreError("Derived projection payload size differs.")
            if row[6] is not None and row[6] != _digest_bytes(payload):
                raise StateStoreError("Derived projection object digest differs from payload.")
        for _, kind, key, payload, payload_digest in connection.execute(
            "SELECT audit_event_digest,record_kind,record_key,payload,payload_digest "
            "FROM aux_records"
        ):
            if (
                not isinstance(kind, str)
                or not isinstance(key, str)
                or not isinstance(payload, bytes)
                or payload_digest != _digest_bytes(payload)
            ):
                raise StateStoreError("Derived context record is corrupt.")

    def _write(self, reference: StateRef, records: Sequence[Mapping[str, object]]) -> None:
        if not self.writable:
            raise StateStoreError("Derived projection is read-only.")
        connection = self._require_open()
        current = self.head()
        if current is not None and reference.sequence <= current[0]:
            if current == (reference.sequence, reference.sha256, reference.sha256):
                return
            raise StateStoreError("Derived projection cannot move backwards.")
        manifest = _manifest(records)
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute("DELETE FROM records")
            connection.execute("DELETE FROM head")
            connection.execute(
                "INSERT INTO head VALUES (?,?,?,?,?)",
                (
                    reference.sequence,
                    reference.sha256,
                    reference.sha256,
                    self.projector_version,
                    _digest_bytes(manifest),
                ),
            )
            for row in records:
                payload = _record_payload(row)
                connection.execute(
                    "INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        reference.sequence,
                        str(row["kind"]),
                        str(row["key"]),
                        row.get("collection"),
                        row.get("item_key"),
                        row.get("object_kind"),
                        row.get("object_schema"),
                        row.get("object_digest"),
                        row.get("size_bytes"),
                        payload,
                    ),
                )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def records(self) -> list[dict[str, object]]:
        self._verify()
        connection = self._require_open()
        result = []
        for row in connection.execute(
            "SELECT record_kind,record_key,collection,item_key,object_kind,object_schema,"
            "object_digest,size_bytes,payload FROM records ORDER BY record_kind,record_key"
        ):
            payload = row[8]
            try:
                decoded = json.loads(payload)
            except (TypeError, ValueError):
                decoded = payload
            result.append({
                "kind": str(row[0]),
                "key": str(row[1]),
                "collection": row[2],
                "item_key": row[3],
                "object_kind": row[4],
                "object_schema": row[5],
                "object_digest": row[6],
                "size_bytes": row[7],
                "payload": decoded,
                "payload_bytes": payload,
            })
        return result

    def aux_records(self) -> list[dict[str, object]]:
        self._verify()
        rows = self._require_open().execute(
            "SELECT audit_event_digest,record_kind,record_key,payload,payload_digest "
            "FROM aux_records ORDER BY aux_id"
        ).fetchall()
        result = []
        for event_digest, kind, key, payload, payload_digest in rows:
            try:
                value = json.loads(payload)
            except (TypeError, ValueError):
                value = payload
            result.append({
                "audit_event_digest": event_digest,
                "kind": kind,
                "key": key,
                "payload": value,
                "payload_digest": payload_digest,
            })
        return result

    def add_aux_record(
        self,
        reference: StateRef,
        *,
        kind: str,
        key: str,
        payload: Mapping[str, object],
    ) -> None:
        if not self.writable:
            raise StateStoreError("Derived projection is read-only.")
        raw = canonical_json_bytes(dict(payload))
        connection = self._require_open()
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "INSERT INTO aux_records "
                "(audit_event_digest,record_kind,record_key,payload,payload_digest) "
                "VALUES (?,?,?,?,?)",
                (reference.sha256, kind, key, raw, _digest_bytes(raw)),
            )
            connection.commit()
        except sqlite3.IntegrityError as error:
            connection.rollback()
            raise StateStoreError("Derived context record key is already present.") from error
        except BaseException:
            connection.rollback()
            raise

    def current(self, audit_head: StateRef) -> bool:
        head = self.head()
        return head == (audit_head.sequence, audit_head.sha256, audit_head.sha256)


class ScienceProjectionStore(_DerivedStore):
    def __init__(self, run_dir: Path, *, writable: bool = False, create: bool = False) -> None:
        super().__init__(
            run_dir,
            "science",
            SCIENCE_SCHEMA,
            SCIENCE_PROJECTOR_VERSION,
            writable=writable,
            create=create,
        )

    def sync(self, audit_store, reference: StateRef | None = None) -> None:
        head = reference or audit_store.head()
        if head != audit_store.head():
            raise StateStoreError("Science projection must bind the current audit head.")
        if self.current(head):
            return
        state = audit_store._projected_state(head)
        records = []
        for (collection, key), ref in sorted(state.items()):
            if collection not in SCIENCE_COLLECTIONS:
                continue
            if ref.object_schema in SCIENCE_EXCLUDED_SCHEMAS:
                continue
            raw, object_kind, object_schema = _raw_record(audit_store, ref)
            records.append({
                "kind": "state",
                "key": f"{collection}:{key}",
                "collection": collection,
                "item_key": key,
                "object_kind": object_kind,
                "object_schema": object_schema,
                "object_digest": ref.sha256,
                "size_bytes": len(raw),
                "payload": raw,
            })
        self._write(head, records)

    def state(self, run_id: str) -> dict[tuple[str, str], ObjectRef]:
        result = {}
        for row in self.records():
            if row["kind"] != "state":
                continue
            result[(str(row["collection"]), str(row["item_key"]))] = ObjectRef(
                run_id=run_id,
                kind=str(row["object_kind"]),
                object_schema=str(row["object_schema"]),
                sha256=str(row["object_digest"]),
                size_bytes=int(row["size_bytes"]),
            )
        return result


class ContextProjectionStore(_DerivedStore):
    def __init__(self, run_dir: Path, *, writable: bool = False, create: bool = False) -> None:
        super().__init__(
            run_dir,
            "context",
            CONTEXT_SCHEMA,
            CONTEXT_PROJECTOR_VERSION,
            writable=writable,
            create=create,
        )

    def sync(self, audit_store, reference: StateRef | None = None) -> None:
        head = reference or audit_store.head()
        if head != audit_store.head():
            raise StateStoreError("Context projection must bind the current audit head.")
        if self.current(head):
            return
        state = audit_store._projected_state(head)
        records = []
        for (collection, key), ref in sorted(state.items()):
            if collection not in CONTEXT_COLLECTIONS:
                continue
            raw, object_kind, object_schema = _raw_record(audit_store, ref)
            records.append({
                "kind": "context",
                "key": f"{collection}:{key}",
                "collection": collection,
                "item_key": key,
                "object_kind": object_kind,
                "object_schema": object_schema,
                "object_digest": ref.sha256,
                "size_bytes": len(raw),
                "payload": raw,
            })
        self._write(head, records)

    def record_compression(
        self,
        reference: StateRef,
        *,
        key: str,
        plan: Mapping[str, object],
    ) -> None:
        self.add_aux_record(reference, kind="compression", key=key, payload=plan)

    def compressions(self) -> list[dict[str, object]]:
        return [row for row in self.aux_records() if row["kind"] == "compression"]


class ProjectionCoordinator:
    def __init__(
        self,
        audit_store,
        science: ScienceProjectionStore,
        context: ContextProjectionStore,
    ) -> None:
        self.audit = audit_store
        self.science = science
        self.context = context

    def sync(self, reference: StateRef | None = None) -> ProjectionStatus:
        head = reference or self.audit.head()
        if head != self.audit.head():
            raise StateStoreError("Derived projections must follow the current audit head.")
        self.science.sync(self.audit, head)
        self.context.sync(self.audit, head)
        return self.status()

    def status(self) -> ProjectionStatus:
        head = self.audit.head()
        try:
            science = self.science.head()
            context = self.context.head()
            current = self.science.current(head) and self.context.current(head)
            return ProjectionStatus(
                None if science is None else science[0],
                None if context is None else context[0],
                head.sequence,
                current,
                self.science.projector_version,
                self.context.projector_version,
            )
        except (StateStoreError, sqlite3.Error) as error:
            return ProjectionStatus(
                None,
                None,
                head.sequence,
                False,
                self.science.projector_version,
                self.context.projector_version,
                str(error),
            )

    def assert_current(self) -> None:
        status = self.status()
        if not status.current:
            raise StateStoreError(
                "Derived projections are behind or invalid: " + (status.error or "projection_pending")
            )
        self._assert_audit_bytes(self.science)
        self._assert_audit_bytes(self.context)

    def _assert_audit_bytes(self, projection: _DerivedStore) -> None:
        for row in projection.records():
            if row["kind"] not in {"state", "context"}:
                continue
            digest_value = row.get("object_digest")
            if not isinstance(digest_value, str):
                raise StateStoreError("Derived projection record lacks its audit digest.")
            reference = self.audit.object_ref(digest_value)
            raw, object_kind, object_schema = _raw_record(self.audit, reference)
            if (
                row["payload_bytes"] != raw
                or row["object_kind"] != object_kind
                or row["object_schema"] != object_schema
                or row["size_bytes"] != len(raw)
            ):
                raise StateStoreError("Derived projection differs from the authoritative audit bytes.")

    def rebuild(self, reference: StateRef | None = None) -> ProjectionStatus:
        self.sync(reference)
        self.assert_current()
        return self.status()

    def close(self) -> None:
        self.science.close()
        self.context.close()


def create_projection_stores(
    run_dir: Path,
) -> tuple[ScienceProjectionStore, ContextProjectionStore]:
    created: list[Path] = []
    science = None
    context = None
    try:
        science_path = _projection_path(run_dir, "science")
        context_path = _projection_path(run_dir, "context")
        science = ScienceProjectionStore(run_dir, writable=True, create=True)
        created.append(science_path)
        context = ContextProjectionStore(run_dir, writable=True, create=True)
        created.append(context_path)
        return science, context
    except BaseException:
        if science is not None:
            science.close()
        if context is not None:
            context.close()
        for path in created:
            try:
                path.unlink()
            except OSError:
                pass
        raise


def open_projection_stores(
    run_dir: Path,
    *,
    writable: bool = False,
) -> tuple[ScienceProjectionStore, ContextProjectionStore]:
    science = None
    try:
        science = ScienceProjectionStore(run_dir, writable=writable)
        context = ContextProjectionStore(run_dir, writable=writable)
        return science, context
    except BaseException:
        if science is not None:
            science.close()
        raise


def rebuild_projection_stores(
    run_dir: Path,
    audit_store,
    *,
    reference: StateRef | None = None,
) -> ProjectionCoordinator:
    """Replace both projections from the authoritative audit store."""
    for kind in ("science", "context"):
        path = _projection_path(run_dir, kind)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    science, context = create_projection_stores(run_dir)
    coordinator = ProjectionCoordinator(audit_store, science, context)
    coordinator.sync(reference)
    return coordinator
