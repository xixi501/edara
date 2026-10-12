from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Mapping, Sequence
from edara.errors import ArtifactValidationError
from edara.path_utils import filesystem_path
from .contracts import canonical_json_bytes

STORE_SCHEMA = "edara.agent-state-store/v2"


EVENT_SCHEMA = "edara.agent-state-event/v2"


STATE_REF_SCHEMA = "edara.agent-state-ref/v2"


OBJECT_REF_SCHEMA = "edara.agent-object-ref/v2"


ROOT_NAME = "control/agent/v2"


_HASH = re.compile(r"[0-9a-f]{64}\Z")


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


_INLINE_BYTES = 65_536


class _VerificationCache(dict):
    """Retain every verified dependency, but only a bounded amount of its bytes."""
    def __init__(self, max_bytes=32 * 1024 * 1024):
        super().__init__()
        self.max_bytes = max_bytes
        self.byte_count = 0

    def __setitem__(self, reference, raw):
        self.byte_count -= len(self.get(reference) or b'')
        retained = raw if self.byte_count + len(raw) <= self.max_bytes else None
        super().__setitem__(reference, retained)
        self.byte_count += len(retained or b'')


class StateStoreError(ArtifactValidationError):
    """State cannot be trusted or a requested mutation is not admissible."""


class StateConflict(StateStoreError):
    """A stale head or another writer prevents a commit."""


def canonical_bytes(value: object) -> bytes:
    try:
        return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    except (TypeError, ValueError) as error:
        raise StateStoreError("State must be finite JSON.") from error


def digest(value: object) -> str:
    result = hashlib.sha256()
    try:
        encoder = json.JSONEncoder(ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False)
        for chunk in encoder.iterencode(value):
            for start in range(0, len(chunk), 65_536):
                result.update(chunk[start:start + 65_536].encode())
    except (TypeError, ValueError) as error:
        raise StateStoreError("State must be finite JSON.") from error
    result.update(b'\n')
    return result.hexdigest()


def _json_bytes(value: object, encoding: str) -> bytes:
    if encoding == "artifact_json":
        try:
            return canonical_json_bytes(value)
        except ArtifactValidationError as error:
            raise StateStoreError("Scientific artifact must be finite JSON.") from error
    return canonical_bytes(value)


def _parse(raw: bytes, encoding: str = "json") -> dict[str, object]:
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or _json_bytes(value, encoding) != raw:
            raise ValueError("noncanonical object")
        return value
    except (ValueError, UnicodeError) as error:
        raise StateStoreError("Stored JSON is corrupt or noncanonical.") from error


def _key(value: object) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise StateStoreError("Invalid state key.")
    return value


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise StateStoreError("Invalid content hash.")
    return value


def _sequence(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StateStoreError("Invalid state sequence.")
    return value


def _checked_path(path: Path) -> Path:
    target = Path(os.path.abspath(path))
    if os.name == "nt" and target.anchor.startswith("\\\\"):
        raise StateStoreError("StateStore requires a local filesystem.")
    cursor = Path(target.anchor)
    for part in target.parts[1:]:
        cursor /= part
        try:
            info = os.lstat(filesystem_path(cursor))
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise StateStoreError("State path contains a link or reparse point.")
    return target


@dataclass(frozen=True)
class StateRef:
    run_id: str
    sequence: int
    sha256: str

    def as_dict(self) -> dict[str, object]:
        return {"schema_version": STATE_REF_SCHEMA, "run_id": self.run_id,
                "sequence": self.sequence, "sha256": self.sha256}

    @classmethod
    def parse(cls, value: object) -> "StateRef":
        if not isinstance(value, Mapping) or set(value) != {"schema_version", "run_id", "sequence", "sha256"}:
            raise StateStoreError("StateRef fields differ.")
        if value["schema_version"] != STATE_REF_SCHEMA:
            raise StateStoreError("Unsupported StateRef version.")
        return cls(_key(value["run_id"]), _sequence(value["sequence"]), _hash(value["sha256"]))


@dataclass(frozen=True)
class ObjectRef:
    run_id: str
    kind: str
    object_schema: str
    sha256: str
    size_bytes: int

    def as_dict(self) -> dict[str, object]:
        return {"schema_version": OBJECT_REF_SCHEMA, "run_id": self.run_id, "kind": self.kind,
                "object_schema": self.object_schema, "sha256": self.sha256, "size_bytes": self.size_bytes}

    @classmethod
    def parse(cls, value: object) -> "ObjectRef":
        fields = {"schema_version", "run_id", "kind", "object_schema", "sha256", "size_bytes"}
        if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] != OBJECT_REF_SCHEMA:
            raise StateStoreError("ObjectRef fields or version differ.")
        schema = value["object_schema"]
        if not isinstance(schema, str) or not schema.strip():
            raise StateStoreError("Object schema is missing.")
        return cls(_key(value["run_id"]), _key(value["kind"]), schema,
                   _hash(value["sha256"]), _sequence(value["size_bytes"]))


@dataclass(frozen=True)
class ObjectCodec:
    kind: str
    schema: str
    validate: Callable[[object], object]
    encoding: str = "json"


@dataclass(frozen=True)
class StateUpdate:
    collection: str
    key: str
    value: ObjectRef

    def as_dict(self) -> dict[str, object]:
        return {"collection": _key(self.collection), "key": _key(self.key), "value": self.value.as_dict()}


@dataclass(frozen=True)
class CommitBatch:
    updates: tuple[StateUpdate, ...]
    audit_refs: tuple[ObjectRef, ...] = ()
    reason: str = "agent_turn"
    terminal: bool = False


def _state_digest(state: Mapping[tuple[str, str], ObjectRef]) -> str:
    return digest([{"collection": collection, "key": key, "value": ref.as_dict()}
                   for (collection, key), ref in sorted(state.items())])


class StateReadView:
    """A fixed, verified commit with no public mutation methods.

    Returned JSON is freshly decoded; mutation cannot alter the stored object
    or another consumer's view. This is an API boundary, not an OS sandbox.
    """

    __slots__ = ("__store", "__reference", "__state", "__allowed", "__pending", "__version_refs", "__continuation_metadata")

    def __init__(self, store: "AgentStateStoreV2", state_ref: StateRef,
                 state: Mapping[tuple[str, str], ObjectRef],
                 staged_refs: Sequence[ObjectRef] = (), *, pending_keys=(), version_refs=None) -> None:
        self.__store = store
        cached = getattr(store, '_continuation_snapshot_cache', None)
        if cached is None or cached[0] != state_ref:
            cached = (state_ref, {})
            store._continuation_snapshot_cache = cached
        self.__continuation_metadata = cached[1]
        self.__reference = state_ref
        self.__state = MappingProxyType(dict(state))
        self.__allowed = frozenset((*state.values(), *staged_refs))
        self.__pending = frozenset(pending_keys)
        self.__version_refs = None if version_refs is None else MappingProxyType(dict(version_refs))

    @property
    def state_ref(self) -> StateRef:
        return self.__reference

    @property
    def replaying(self) -> bool:
        """Historical control authorization is checked against its saved facts."""
        return self.__version_refs is not None

    @property
    def source_manifest(self) -> Mapping[str, object]:
        """The immutable source binding, for compatibility-gated reducers."""
        manifest = dict(self.__store._metadata.get("source_manifest", {}))
        rows = self.references('checkpoint_continuations')
        if rows:
            key, ref = max(rows, key=lambda row: self.version_sequence('checkpoint_continuations', row[0]))
            manifest['package_sources'] = self.continuation_metadata(ref)['new_sources']
        from .resume_state import current
        implementation = current(self)
        if implementation is not None:
            manifest['package_sources'] = implementation['package_sources']
        return MappingProxyType(manifest)

    def reference(self, collection: str, key: str) -> ObjectRef | None:
        return self.__state.get((_key(collection), _key(key)))

    def get(self, collection: str, key: str) -> dict[str, object] | None:
        reference = self.reference(collection, key)
        return None if reference is None else self.__store.read_object(reference)

    def references(self, collection: str) -> tuple[tuple[str, ObjectRef], ...]:
        _key(collection)
        return tuple((key, ref) for (group, key), ref in sorted(self.__state.items()) if group == collection)

    def version_ref(self, collection: str, key: str) -> StateRef | None:
        """Return the commit that supplied the current value for a key."""
        if self.__version_refs is not None:
            return self.__version_refs.get((_key(collection), _key(key)))
        return self.__store.version_ref(self.state_ref, collection, key)

    def version_sequence(self, collection: str, key: str) -> int:
        """Order a summary preview without inventing a future event hash."""
        if (collection, key) in self.__pending:
            return self.state_ref.sequence + 1
        reference = self.version_ref(collection, key)
        return -1 if reference is None else reference.sequence

    def preview_updates(self, updates: Sequence[StateUpdate]) -> "StateReadView":
        """Read a proposed delta; state_ref still identifies its committed base."""
        if self.__pending:
            raise StateStoreError('A state preview cannot be projected twice.')
        result = self.__store._apply(self.__state, CommitBatch(tuple(updates), reason='summary_preview'))
        for update in updates:
            self.__store._verified_content(update.value)
        return StateReadView(self.__store, self.state_ref, result, tuple(self.__allowed),
                             pending_keys=((item.collection, item.key) for item in updates),
                             version_refs=self.__version_refs)

    def state_ref_at(self, sequence: int) -> StateRef:
        """Resolve a committed event sequence into its complete StateRef."""
        return self.__store.state_ref_at(sequence)

    def at(self, reference: StateRef) -> "StateReadView":
        """Read a verified ancestor, never a state beyond this fixed view."""
        if (reference.run_id != self.state_ref.run_id or reference.sequence > self.state_ref.sequence
                or self.state_ref_at(reference.sequence) != reference):
            raise StateStoreError('Historical read requires an exact ancestor StateRef.')
        return self.__store.view(reference)

    def changed_keys(self, from_ref: StateRef, collections: Sequence[str]) -> tuple[tuple[str, str], ...]:
        """Committed changes ending at this fixed view, never at a later head."""
        committed = self.__store.changed_keys(from_ref, self.state_ref, collections)
        return tuple(sorted(set(committed) | {item for item in self.__pending if item[0] in collections}))

    def read_object(self, reference: ObjectRef) -> dict[str, object]:
        if reference not in self.__allowed:
            raise StateStoreError("Object is outside this view's fixed read scope.")
        return self.__store.read_object(reference)

    def read_linked_object(self, parent: ObjectRef, field: str) -> dict[str, object]:
        """Read one authenticated object reference carried by a visible parent."""
        value = self.read_object(parent)
        if not isinstance(field, str) or field not in value:
            raise StateStoreError("Linked object field is absent.")
        reference = ObjectRef.parse(value[field])
        if reference.run_id != self.state_ref.run_id:
            raise StateStoreError("Linked object belongs to another run.")
        return self.__store.read_object(reference)

    def read_blob(self, reference: ObjectRef) -> bytes:
        if reference not in self.__allowed:
            raise StateStoreError("Blob is outside this view's fixed read scope.")
        return self.__store.read_blob(reference)

    def read_scoped_blob(self, sha256: str, *, kind: str) -> bytes:
        """Resolve a content digest only among this snapshot's authenticated references."""
        matches = [ref for ref in self.__allowed if ref.sha256 == sha256 and ref.kind == kind]
        if len(matches) != 1:
            raise StateStoreError('Blob digest is outside this fixed read scope or ambiguous.')
        return self.read_blob(matches[0])

    def continuation_metadata(self, reference: ObjectRef) -> dict:
        """Reuse light parsing only within this fixed view; never cache repair seeds.

        The first read verifies the blob. Store integrity scans and full reads
        remain independent of this snapshot-local parsing cache.
        """
        from copy import deepcopy
        if reference not in self.__allowed:
            raise StateStoreError("Blob is outside this view's fixed read scope.")
        if reference not in self.__continuation_metadata:
            row = json.loads(self.read_blob(reference))
            allowed = ('schema_version', 'branch_id', 'new_sources', 'skill_specs', 'wire_encoding', 'campaign_claim',
                       'ownership_claim', 'parent_scope', 'source_ancestor_scopes', 'budget_owner_scope')
            result = {k: row[k] for k in allowed if k in row}
            if row.get('schema_version') == 'edara.checkpoint-continuation/v8':
                result['usage_delta'] = row['source_tail']['usage_delta']
            if 'repair' in row:
                result['repair'] = {k: v for k, v in row['repair'].items() if k not in {'seed'}}
            self.__continuation_metadata[reference] = result
        return deepcopy(self.__continuation_metadata[reference])


TransitionValidator = Callable[[StateReadView, CommitBatch], None]


_DDL = """
CREATE TABLE metadata (singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL);
CREATE TABLE objects (
 digest TEXT PRIMARY KEY, kind TEXT NOT NULL, object_schema TEXT NOT NULL,
 size_bytes INTEGER NOT NULL, payload BLOB, blob_digest TEXT,
 CHECK ((payload IS NULL) != (blob_digest IS NULL)));
CREATE TABLE events (sequence INTEGER PRIMARY KEY, digest TEXT UNIQUE NOT NULL, payload BLOB NOT NULL);
CREATE TABLE state_versions (
 collection TEXT NOT NULL, item_key TEXT NOT NULL, sequence INTEGER NOT NULL REFERENCES events(sequence),
 object_digest TEXT NOT NULL REFERENCES objects(digest), PRIMARY KEY(collection,item_key,sequence));
CREATE INDEX state_versions_sequence ON state_versions(sequence);
CREATE TABLE current_state (
 collection TEXT NOT NULL, item_key TEXT NOT NULL, sequence INTEGER NOT NULL REFERENCES events(sequence),
 object_digest TEXT NOT NULL REFERENCES objects(digest), PRIMARY KEY(collection,item_key));
CREATE TABLE checkpoints (
 sequence INTEGER PRIMARY KEY REFERENCES events(sequence), digest TEXT NOT NULL, payload BLOB NOT NULL);
"""


class AgentStateStoreV2:
    def __init__(self, run_dir: Path, *, codecs: Sequence[ObjectCodec],
                 validators: Mapping[str, TransitionValidator], writable: bool = False) -> None:
        self.run_dir = _checked_path(run_dir)
        self.root = _checked_path(self.run_dir / ROOT_NAME)
        self.database_path = self.root / "state.sqlite3"
        self._codecs = {(codec.kind, codec.schema): codec for codec in codecs}
        if len(self._codecs) != len(codecs) or not self._codecs or not validators:
            raise StateStoreError("Unique object codecs and explicit transition validators are required.")
        self._validators = dict(validators)
        for codec in codecs:
            _key(codec.kind)
            if (not isinstance(codec.schema, str) or not codec.schema or not callable(codec.validate)
                    or codec.encoding not in {"json", "artifact_json", "bytes"}):
                raise StateStoreError("Invalid object codec registration.")
        for name, validator in validators.items():
            _key(name)
            if not callable(validator):
                raise StateStoreError("Invalid transition validator registration.")
        self.writable = writable
        self._connection: sqlite3.Connection | None = None
        self._writer_handle = None
        self._view_cache: StateReadView | None = None
        self._verification_cache: dict[ObjectRef, bytes | None] | None = None
        self._audit_stats = None
        self._audit_progress = None
        self._verified_audit = None
        self.run_id = ""
        self._metadata: dict[str, object] = {}

    @classmethod
    def create(cls, run_dir: Path, *, codecs: Sequence[ObjectCodec],
               validators: Mapping[str, TransitionValidator],
               source_manifest: Mapping[str, object], run_id: str | None = None) -> "AgentStateStoreV2":
        store = cls(run_dir, codecs=codecs, validators=validators, writable=True)
        if store.database_path.exists() or (store.run_dir / "control/agent/v1").exists():
            raise StateStoreError("New v2 runs cannot overwrite or migrate an existing run.")
        store.root.mkdir(parents=True, exist_ok=True)
        store._lock_writer()
        try:
            # Exclusive creation prevents a second creator from opening the same file.
            with open(filesystem_path(store.database_path), "xb"):
                pass
            store._connect()
            store._connection.executescript(_DDL)
            store.run_id = _key(run_id or str(uuid.uuid4()))
            metadata = {"schema_version": STORE_SCHEMA, "run_id": store.run_id,
                        "codecs": store._codec_identities(),
                        "validators": sorted(validators), "source_manifest": dict(source_manifest),
                        "journal_mode": "DELETE", "synchronous": "FULL"}
            store._metadata = metadata
            connection = store._connection
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO metadata VALUES (1,?)", (canonical_bytes(metadata),))
            event = {"schema_version": EVENT_SCHEMA, "run_id": store.run_id, "sequence": 0,
                     "previous": None, "metadata_sha256": digest(metadata), "updates": [],
                     "audit_refs": [], "reason": "genesis", "terminal": False,
                     "state_sha256": _state_digest({})}
            connection.execute("INSERT INTO events VALUES (0,?,?)", (digest(event), canonical_bytes(event)))
            connection.commit()
            return store
        except BaseException:
            store.close()
            raise

    @classmethod
    def open(cls, run_dir: Path, *, codecs: Sequence[ObjectCodec],
             validators: Mapping[str, TransitionValidator], writable: bool = False,
             expected_head: StateRef | None = None,
             rebuild_projections: bool = False, audit_on_open: bool = True,
             allow_codec_superset: bool = False,
             incremental_audit: bool = False, audit_cache_dir: Path | None = None,
             audit_progress=None) -> "AgentStateStoreV2":
        if not audit_on_open and audit_cache_dir is not None:
            raise StateStoreError('Audit cache requires an opening audit.')
        if rebuild_projections and not writable:
            raise StateStoreError("Projection rebuild requires the writer lock.")
        store = cls(run_dir, codecs=codecs, validators=validators, writable=writable)
        if not store.database_path.is_file():
            raise StateStoreError("v2 state database does not exist.")
        try:
            if writable:
                store._lock_writer()
            store._connect()
            row = store._connection.execute("SELECT payload FROM metadata WHERE singleton=1").fetchone()
            if row is None:
                raise StateStoreError("State metadata is missing.")
            store._metadata = _parse(row[0])
            expected_fields = {"schema_version", "run_id", "codecs", "validators", "source_manifest", "journal_mode", "synchronous"}
            if set(store._metadata) != expected_fields or store._metadata["schema_version"] != STORE_SCHEMA:
                raise StateStoreError("Unsupported state metadata.")
            store.run_id = _key(store._metadata["run_id"])
            stored_codecs = {
                tuple(item) for item in store._metadata["codecs"]
            }
            current_codecs = {
                tuple(item) for item in store._codec_identities()
            }
            codecs_match = not audit_on_open or stored_codecs == current_codecs or (
                allow_codec_superset and stored_codecs <= current_codecs
            )
            required_validators = set(store._metadata['validators'])
            if store._metadata.get('source_manifest', {}).get('runtime_schema') == 'edara.agent-runtime/v1':
                # Current native consumers require the current business rules;
                # retired historical registration names are not a resume gate.
                from .runtime_registration import VALIDATORS as native_validators
                required_validators = set(native_validators)
            if (not codecs_match
                    or not required_validators <= set(validators)
                    or store._metadata["journal_mode"] != "DELETE" or store._metadata["synchronous"] != "FULL"):
                raise StateStoreError("Frozen codecs, validators or durability configuration differ.")
            if rebuild_projections:
                store.rebuild_projections(expected_head=expected_head, audit_progress=audit_progress,
                    audit_cache_dir=audit_cache_dir)
            if audit_on_open:
                store.opening_audit = store.verify(expected_head=expected_head, incremental=incremental_audit,
                    audit_cache_dir=audit_cache_dir, audit_progress=audit_progress)
                if rebuild_projections and audit_cache_dir is not None:
                    store.opening_audit['projection_rebuild'] = store.rebuilding_audit
            else:
                head = store.head()
                if expected_head is not None and head != expected_head:
                    raise StateStoreError("State head differs from its expected reference.")
                # Validate the fixed projection and every object actually read;
                # unrelated historical blobs belong to explicit verify().
                store.view(head)
            return store
        except BaseException:
            store.close()
            raise

    def _lock_writer(self) -> None:
        lock = _checked_path(self.root / ".writer.lock")
        handle = open(filesystem_path(lock), "a+b")
        try:
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            raise StateConflict("Another process owns this run's writer lock.") from error
        self._writer_handle = handle

    def _codec_identities(self) -> list[list[str]]:
        return sorted([[kind, schema, codec.encoding] for (kind, schema), codec in self._codecs.items()])

    def _connect(self) -> None:
        path = _checked_path(self.database_path)
        connection = sqlite3.connect(path.as_uri() + ("?mode=rw" if self.writable else "?mode=ro"),
                                     uri=True, timeout=5.0, isolation_level=None)
        connection.execute("PRAGMA foreign_keys=ON")
        if self.writable:
            if connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
                connection.close()
                raise StateStoreError("Rollback journal mode could not be selected.")
            connection.execute("PRAGMA synchronous=FULL")
        else:
            connection.execute("PRAGMA query_only=ON")
        self._connection = connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._writer_handle is not None:
            self._writer_handle.close()
            self._writer_handle = None
        self._view_cache = None
        self._verification_cache = None

    def __enter__(self) -> "AgentStateStoreV2":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _require_writer(self) -> sqlite3.Connection:
        if not self.writable or self._connection is None or self._writer_handle is None:
            raise StateStoreError("This state store is read-only or closed.")
        return self._connection

    def _blob_path(self, hash_value: str) -> Path:
        return _checked_path(self.root / "blobs" / _hash(hash_value))

    def put_object(self, kind: str, value: Mapping[str, object]) -> ObjectRef:
        self._require_writer()
        schema = value.get("schema_version")
        codec = self._codecs.get((kind, schema))
        if codec is None or codec.encoding not in {"json", "artifact_json"}:
            raise StateStoreError("Unregistered JSON object encoding.")
        raw = _json_bytes(dict(value), codec.encoding)
        if _json_bytes(codec.validate(_parse(raw, codec.encoding)), codec.encoding) != raw:
            raise StateStoreError("Unregistered object or noncanonical validated payload.")
        return self._put_encoded(kind, schema, raw)

    def put_blob(self, kind: str, schema: str, content: bytes) -> ObjectRef:
        self._require_writer()
        codec = self._codecs.get((kind, schema))
        if (not isinstance(content, bytes) or codec is None or codec.encoding != "bytes"
                or codec.validate(content) != content):
            raise StateStoreError("Unregistered binary content or validator mismatch.")
        return self._put_encoded(kind, schema, content)

    def _put_encoded(self, kind: str, schema: str, raw: bytes) -> ObjectRef:
        connection = self._require_writer()
        hash_value = hashlib.sha256(raw).hexdigest()
        reference = ObjectRef(self.run_id, kind, str(schema), hash_value, len(raw))
        prior = connection.execute("SELECT digest FROM objects WHERE digest=?", (hash_value,)).fetchone()
        if prior:
            self._verified_content(reference)
            return reference
        inline = raw
        blob_digest = None
        if len(raw) > _INLINE_BYTES or self._codecs[kind, schema].encoding == "bytes":
            blob = self._blob_path(hash_value)
            blob.parent.mkdir(parents=True, exist_ok=True)
            if not blob.exists():
                temporary = blob.with_name("pending-" + uuid.uuid4().hex)
                handle = open(filesystem_path(temporary), "xb")
                try:
                    with handle:
                        handle.write(raw)
                        handle.flush()
                        os.fsync(handle.fileno())
                    # Publish only a fully durable file. link is exclusive on both
                    # supported platforms; the writer lock excludes competing puts.
                    os.link(filesystem_path(temporary), filesystem_path(blob))
                finally:
                    os.unlink(filesystem_path(temporary))
                if os.name != "nt":
                    directory = os.open(filesystem_path(blob.parent), os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            with open(filesystem_path(blob), "rb") as handle:
                if handle.read() != raw:
                    raise StateStoreError("Existing content-addressed blob differs.")
            inline, blob_digest = None, hash_value
        connection.execute("INSERT INTO objects VALUES (?,?,?,?,?,?)",
                           (hash_value, kind, schema, len(raw), inline, blob_digest))
        return reference

    def _verified_content(self, reference: ObjectRef) -> bytes | dict[str, object]:
        reference = ObjectRef.parse(reference.as_dict())
        if reference.run_id != self.run_id:
            raise StateStoreError("Object belongs to another run.")
        row = self._connection.execute("SELECT kind,object_schema,size_bytes,payload,blob_digest FROM objects WHERE digest=?",
                                       (reference.sha256,)).fetchone()
        if row is None or row[:3] != (reference.kind, reference.object_schema, reference.size_bytes):
            raise StateStoreError("Object identity is missing or differs.")
        raw = self._verification_cache.get(reference) if self._verification_cache is not None else None
        if raw is None:
            raw, blob_hash = row[3:]
            if raw is None:
                if blob_hash != reference.sha256:
                    raise StateStoreError("Blob identity differs.")
                try:
                    with open(filesystem_path(self._blob_path(blob_hash)), "rb") as handle:
                        raw = handle.read()
                except OSError as error:
                    raise StateStoreError("Referenced blob is unavailable.") from error
            elif blob_hash is not None:
                raise StateStoreError("Object has conflicting storage encodings.")
            if len(raw) != reference.size_bytes or hashlib.sha256(raw).hexdigest() != reference.sha256:
                raise StateStoreError("Object content hash differs.")
            if self._verification_cache is not None:
                self._verification_cache[reference] = raw
        codec = self._codecs.get((reference.kind, reference.object_schema))
        if codec is None:
            raise StateStoreError("Object validator is unavailable.")
        if codec.encoding == "bytes":
            if codec.validate(raw) != raw:
                raise StateStoreError("Binary object validator differs.")
            return raw
        value = _parse(raw, codec.encoding)
        if (value.get("schema_version") != reference.object_schema
                or _json_bytes(codec.validate(_parse(raw, codec.encoding)), codec.encoding) != raw):
            raise StateStoreError("Object schema or validator differs.")
        return value

    def read_object(self, reference: ObjectRef) -> dict[str, object]:
        value = self._verified_content(reference)
        if not isinstance(value, dict):
            raise StateStoreError("Binary object requires read_blob.")
        return value

    def read_blob(self, reference: ObjectRef) -> bytes:
        value = self._verified_content(reference)
        if not isinstance(value, bytes):
            raise StateStoreError("JSON object requires read_object.")
        return value

    def _event(self, sequence: int) -> tuple[StateRef, dict[str, object]]:
        row = self._connection.execute("SELECT digest,payload FROM events WHERE sequence=?", (sequence,)).fetchone()
        if row is None:
            raise StateStoreError("State event is missing.")
        ref = StateRef(self.run_id, sequence, _hash(row[0]))
        value = _parse(row[1])
        fields = {"schema_version", "run_id", "sequence", "previous", "metadata_sha256", "updates",
                  "audit_refs", "reason", "terminal", "state_sha256"}
        if (set(value) != fields or value["schema_version"] != EVENT_SCHEMA or value["run_id"] != self.run_id
                or _sequence(value["sequence"]) != sequence or digest(value) != ref.sha256
                or value["metadata_sha256"] != digest(self._metadata) or not isinstance(value["terminal"], bool)):
            raise StateStoreError("Event identity, metadata or content hash differs.")
        _hash(value["state_sha256"])
        _key(value["reason"])
        return ref, value

    def head(self) -> StateRef:
        row = self._connection.execute("SELECT MAX(sequence) FROM events").fetchone()
        if row is None or row[0] is None:
            raise StateStoreError("State has no genesis event.")
        return self._event(row[0])[0]

    def state_ref_at(self, sequence: int) -> StateRef:
        """Return the hash-bound StateRef for one committed event sequence."""
        sequence = _sequence(sequence)
        return self._event(sequence)[0]

    def history(self, reference: StateRef | None = None) -> tuple[dict[str, object], ...]:
        """Return committed events up to a fixed state, never staged objects."""
        reference = self.view(reference).state_ref
        return tuple({'state_ref': ref.as_dict(), **event}
                     for ref, event in (self._event(sequence)
                                        for sequence in range(reference.sequence + 1)))

    def introduced_at(self, collection: str, key: str) -> StateRef | None:
        """First committed state containing a key, independent of later versions."""
        row = self._connection.execute(
            'SELECT MIN(sequence) FROM state_versions WHERE collection=? AND item_key=?',
            (_key(collection), _key(key))).fetchone()
        return None if row[0] is None else self._event(row[0])[0]

    def version_ref(self, reference: StateRef, collection: str, key: str) -> StateRef | None:
        reference = self.view(reference).state_ref
        row = self._connection.execute(
            'SELECT MAX(sequence) FROM state_versions WHERE collection=? AND item_key=? AND sequence<=?',
            (_key(collection), _key(key), reference.sequence)).fetchone()
        return None if row[0] is None else self._event(int(row[0]))[0]

    def changed_keys(self, from_ref: StateRef, to_ref: StateRef,
                     collections: Sequence[str]) -> tuple[tuple[str, str], ...]:
        """Keys touched in (from_ref, to_ref], including a change back to old bytes."""
        self.view(from_ref)
        self.view(to_ref)
        if from_ref.sequence > to_ref.sequence:
            raise StateStoreError('Change interval must advance through one run.')
        groups = tuple(sorted({_key(group) for group in collections}))
        if not groups:
            return ()
        placeholders = ','.join('?' for _ in groups)
        rows = self._connection.execute(
            'SELECT DISTINCT collection,item_key FROM state_versions '
            'WHERE sequence>? AND sequence<=? AND collection IN (' + placeholders + ') '
            'ORDER BY collection,item_key', (from_ref.sequence, to_ref.sequence, *groups)).fetchall()
        return tuple((str(group), str(key)) for group, key in rows)

    def _object_ref_from_row(self, row: Sequence[object]) -> ObjectRef:
        return ObjectRef(self.run_id, str(row[3]), str(row[4]), str(row[2]), int(row[5]))

    def _projected_state(self, reference: StateRef) -> dict[tuple[str, str], ObjectRef]:
        if reference.sequence == self._connection.execute("SELECT MAX(sequence) FROM events").fetchone()[0]:
            rows = self._connection.execute("""
                SELECT v.collection,v.item_key,o.digest,o.kind,o.object_schema,o.size_bytes
                FROM current_state v JOIN objects o ON v.object_digest=o.digest
            """).fetchall()
        else:
            rows = self._connection.execute("""
            SELECT v.collection,v.item_key,o.digest,o.kind,o.object_schema,o.size_bytes
            FROM state_versions v JOIN objects o ON v.object_digest=o.digest
            WHERE v.sequence=(SELECT MAX(p.sequence) FROM state_versions p
                WHERE p.collection=v.collection AND p.item_key=v.item_key AND p.sequence<=?)
            """, (reference.sequence,)).fetchall()
        return {(str(row[0]), str(row[1])): self._object_ref_from_row(row) for row in rows}

    def object_ref(self, sha256: str) -> ObjectRef:
        """Resolve a run-local object identity; content is verified when read."""
        row = self._connection.execute(
            "SELECT digest,kind,object_schema,size_bytes FROM objects WHERE digest=?", (_hash(sha256),)
        ).fetchone()
        if row is None:
            raise StateStoreError("Object is unavailable in this run.")
        return ObjectRef(self.run_id, str(row[1]), str(row[2]), str(row[0]), int(row[3]))

    def view(self, reference: StateRef | None = None, *, staged_refs: Sequence[ObjectRef] = ()) -> StateReadView:
        reference = reference or self.head()
        if reference.run_id != self.run_id or self._event(reference.sequence)[0] != reference:
            raise StateStoreError("View belongs to a different run or commit.")
        history = getattr(self, '_replay_history', None)
        if history is not None:
            if reference.sequence > self._replay_through:
                raise StateStoreError('Replay cannot read an unverified future state.')
            state, versions = {}, {}
            for key, entries in history.items():
                entry = next((row for row in reversed(entries) if row[0].sequence <= reference.sequence), None)
                if entry is not None:
                    versions[key], state[key] = entry
            if _state_digest(state) != self._event(reference.sequence)[1]['state_sha256']:
                raise StateStoreError('Verified replay ancestor digest differs.')
            for ref in staged_refs:
                self._verified_content(ref)
            return StateReadView(self, reference, state, staged_refs, version_refs=versions)
        if not staged_refs and self._view_cache is not None and self._view_cache.state_ref == reference:
            return self._view_cache
        state = self._projected_state(reference)
        if _state_digest(state) != self._event(reference.sequence)[1]["state_sha256"]:
            raise StateStoreError("State projection is corrupt; rebuild it from verified events.")
        for ref in staged_refs:
            self._verified_content(ref)
        view = StateReadView(self, reference, state, staged_refs)
        if not staged_refs:
            self._view_cache = view
        return view

    def _batch(self, event: Mapping[str, object]) -> CommitBatch:
        if not isinstance(event["updates"], list) or not isinstance(event["audit_refs"], list):
            raise StateStoreError("Event delta must contain arrays.")
        updates = []
        for row in event["updates"]:
            if not isinstance(row, dict) or set(row) != {"collection", "key", "value"}:
                raise StateStoreError("State update fields differ.")
            updates.append(StateUpdate(_key(row["collection"]), _key(row["key"]), ObjectRef.parse(row["value"])))
        return CommitBatch(tuple(updates), tuple(ObjectRef.parse(row) for row in event["audit_refs"]),
                           str(event["reason"]), bool(event["terminal"]))

    def _apply(self, state: Mapping[tuple[str, str], ObjectRef], batch: CommitBatch) -> dict[tuple[str, str], ObjectRef]:
        result = dict(state)
        keys = [(item.collection, item.key) for item in batch.updates]
        if len(set(keys)) != len(keys) or not isinstance(batch.terminal, bool):
            raise StateStoreError("Duplicate delta keys or invalid terminal flag.")
        _key(batch.reason)
        for item in batch.updates:
            item.as_dict()
            if item.value.run_id != self.run_id:
                raise StateStoreError("Cross-run state update.")
            result[item.collection, item.key] = item.value
        return result

    def commit(self, expected_head: StateRef, batch: CommitBatch) -> StateRef:
        connection = self._require_writer()
        try:
            connection.execute("BEGIN IMMEDIATE")
            if self.head() != expected_head:
                raise StateConflict("Expected head is stale.")
            _, previous_event = self._event(expected_head.sequence)
            if previous_event["terminal"]:
                raise StateStoreError("A terminal run cannot accept another state transition.")
            current = self._projected_state(expected_head)
            # Recheck a cached view's backing projection before accepting a write.
            if _state_digest(current) != previous_event["state_sha256"]:
                raise StateStoreError("State projection changed before commit.")
            result = self._apply(current, batch)
            for reference in [*(item.value for item in batch.updates), *batch.audit_refs]:
                self._verified_content(reference)
            old_view = StateReadView(self, expected_head, current,
                                     [*(item.value for item in batch.updates), *batch.audit_refs])
            for validator in self._validators.values():
                validator(old_view, batch)
            sequence = expected_head.sequence + 1
            for update in batch.updates:
                if update.collection != 'run_summaries':
                    continue
                summary = self.read_object(update.value)
                target_sequence = summary.get('target_state_sequence')
                if target_sequence is not None and target_sequence != sequence:
                    raise StateStoreError('Run summary target sequence differs from the submitted event.')
            event = {"schema_version": EVENT_SCHEMA, "run_id": self.run_id, "sequence": sequence,
                     "previous": expected_head.as_dict(), "metadata_sha256": digest(self._metadata),
                     "updates": [item.as_dict() for item in batch.updates],
                     "audit_refs": [item.as_dict() for item in batch.audit_refs],
                     "reason": batch.reason, "terminal": batch.terminal, "state_sha256": _state_digest(result)}
            reference = StateRef(self.run_id, sequence, digest(event))
            connection.execute("INSERT INTO events VALUES (?,?,?)", (sequence, reference.sha256, canonical_bytes(event)))
            for item in batch.updates:
                values = (item.collection, item.key, sequence, item.value.sha256)
                connection.execute("INSERT INTO state_versions VALUES (?,?,?,?)", values)
                connection.execute("INSERT INTO current_state VALUES (?,?,?,?) ON CONFLICT(collection,item_key) DO UPDATE SET sequence=excluded.sequence, object_digest=excluded.object_digest", values)
            if sequence & (sequence - 1) == 0 or batch.terminal:
                checkpoint = {"state_ref": reference.as_dict(), "state": [item for item in
                    ({"collection": group, "key": key, "value": ref.as_dict()} for (group, key), ref in sorted(result.items()))]}
                connection.execute("INSERT INTO checkpoints VALUES (?,?,?)", (sequence, digest(checkpoint), canonical_bytes(checkpoint)))
            connection.commit()
            self._view_cache = StateReadView(self, reference, result)
            return reference
        except sqlite3.OperationalError as error:
            connection.rollback()
            raise StateConflict("State transaction could not acquire its write boundary.") from error
        except BaseException:
            connection.rollback()
            raise

    def _audit_event(self, reference, event, previous, terminal, state, version_refs,
                     verified_objects, *, validate_domain=True):
        """One replay contract, shared by full audits and verified-prefix tails."""
        if event["previous"] != (None if previous is None else previous.as_dict()) or terminal:
            raise StateStoreError("History hash chain or terminal boundary differs.")
        batch = self._batch(event)
        if reference.sequence == 0:
            if batch.updates or batch.audit_refs or batch.reason != "genesis" or batch.terminal:
                raise StateStoreError("Invalid genesis event.")
        else:
            staged = [*(update.value for update in batch.updates), *batch.audit_refs]
            for item in staged:
                if item not in verified_objects:
                    self._verified_content(item)
                    verified_objects.add(item)
            if validate_domain:
                old_view = StateReadView(self, previous, state, staged, version_refs=version_refs)
                for name, validator in self._validators.items():
                    started = time.perf_counter()
                    validator(old_view, batch)
                    if self._audit_stats is not None:
                        self._audit_stats['validator_entries'] += 1
                        self._audit_stats['validator_seconds'][name] += time.perf_counter() - started
                if self._audit_stats is not None:
                    self._audit_stats['domain_events'] += 1
        result = self._apply(state, batch)
        if _state_digest(result) != event["state_sha256"]:
            raise StateStoreError("Replayed state digest differs.")
        return batch, result

    def _report_audit(self, phase, *, sequence=None, total=None, force=False):
        stats = self._audit_stats
        if stats is None:
            return
        now = time.perf_counter()
        if stats['phase'] != phase:
            if stats['phase'] is not None:
                key = stats['phase']
                stats['phase_seconds'][key] = stats['phase_seconds'].get(key, 0.0) + now - stats['phase_started']
            stats['phase'], stats['phase_started'] = phase, now
        if self._audit_progress is not None and (force or now - stats['last_progress'] >= 5):
            self._audit_progress(dict(phase=phase, sequence=sequence, event_count=total,
                domain_events=stats['domain_events'], elapsed_seconds=round(now - stats['started'], 3),
                audit_mode=stats.get('audit_mode', 'full'), cache_reason=stats.get('cache_reason', 'disabled'),
                verified_prefix=stats.get('verified_prefix')))
            stats['last_progress'] = now

    def _replay(self, *, verified_prefix: StateRef | None = None) -> tuple[StateRef, dict[tuple[str, str], ObjectRef], list[tuple[str, str, int, str]]]:
        state: dict[tuple[str, str], ObjectRef] = {}
        versions = []
        version_refs: dict[tuple[str, str], StateRef] = {}
        previous = None
        terminal = False
        verified_objects: set[ObjectRef] = set()
        sequences = [row[0] for row in self._connection.execute("SELECT sequence FROM events ORDER BY sequence")]
        if sequences != list(range(len(sequences))) or not sequences:
            raise StateStoreError("Event history is empty or discontinuous.")
        self._report_audit('events', total=len(sequences), force=True)
        # Domain validators may read earlier fixed views while projections are
        # absent or corrupt. Derive those views only from already checked events.
        self._replay_history, self._replay_through = {}, -1
        try:
            for sequence in sequences:
                reference, event = self._event(sequence)
                batch, state = self._audit_event(reference, event, previous, terminal, state,
                    version_refs, verified_objects,
                    validate_domain=verified_prefix is None or sequence > verified_prefix.sequence)
                versions.extend((item.collection, item.key, sequence, item.value.sha256) for item in batch.updates)
                version_refs.update(((item.collection, item.key), reference) for item in batch.updates)
                for item in batch.updates:
                    self._replay_history.setdefault((item.collection, item.key), []).append((reference, item.value))
                self._replay_through = sequence
                previous, terminal = reference, batch.terminal
                self._report_audit('events', sequence=sequence, total=len(sequences))
        finally:
            self._replay_history = None
        return previous, state, versions

    def verify(
        self,
        *,
        expected_head: StateRef | None = None,
        incremental: bool = False,
        audit_cache_dir: Path | None = None,
        audit_progress=None,
    ) -> dict[str, object]:
        connection = self._connection
        if connection.in_transaction:
            raise StateStoreError("Full audit requires a separate read transaction.")
        if incremental and audit_cache_dir is not None:
            raise StateStoreError('Checkpoint integrity inspection cannot create or consume a full-audit cache.')
        self._verified_audit = None
        cache = None
        proof, cache_reason = None, 'disabled'
        if audit_cache_dir is not None:
            from .audit_cache import LocalAuditCache
            cache = LocalAuditCache(audit_cache_dir, self)
            proof, cache_reason = cache.load()
        self._audit_progress = audit_progress
        started = time.perf_counter()
        self._audit_stats = dict(started=started, last_progress=started, domain_events=0,
            validator_entries=0, validator_seconds={name: 0.0 for name in self._validators},
            phase=None, phase_started=started, phase_seconds={}, cache_reason=cache_reason,
            audit_mode='full' if proof is None else 'verified-prefix-plus-tail',
            verified_prefix=None if proof is None else proof['head'])
        self._verification_cache = _VerificationCache()
        def verify_snapshot():
            if incremental:
                return self._verify_incremental_snapshot(expected_head=expected_head)
            return self._verify_snapshot(expected_head=expected_head, cached_prefix=proof)
        try:
            self._report_audit('snapshot', force=True)
            if not self.writable:
                # Release live read locks before the potentially long domain replay.
                snapshot = sqlite3.connect(':memory:', isolation_level=None)
                try:
                    connection.backup(snapshot, pages=256)
                    snapshot.execute('PRAGMA query_only=ON')
                    self._connection = snapshot
                    result = verify_snapshot()
                except BaseException:
                    self._view_cache = None
                    raise
                finally:
                    self._connection = connection
                    snapshot.close()
            else:
                connection.execute("BEGIN")
                try:
                    result = verify_snapshot()
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    self._view_cache = None
                    raise
            if not incremental:
                result.update(audit_mode='full' if proof is None else 'verified-prefix-plus-tail',
                    verified_prefix=None if proof is None else proof['head'],
                    integrity_scanned_events=result['event_count'],
                    domain_replayed_events=self._audit_stats['domain_events'],
                    verified_objects=len(self._verification_cache),
                    validator_entries=self._audit_stats['validator_entries'],
                    validator_seconds={name: round(value, 6)
                        for name, value in self._audit_stats['validator_seconds'].items()},
                    cache=dict(status='disabled' if cache is None else 'hit' if proof is not None else 'miss',
                               reason=cache_reason, written=False))
                if cache is not None:
                    self._report_audit('cache_publication', force=True)
                    cached = cache.write(StateRef.parse(result['head']), self._verification_cache)
                    self._verified_audit = (cache, cached)
                    result['cache']['written'] = True
            result['elapsed_seconds'] = round(time.perf_counter() - started, 6)
            self._report_audit('completed', sequence=result['head']['sequence'],
                total=result['event_count'], force=True)
            result['phase_seconds'] = {name: round(value, 6)
                for name, value in self._audit_stats['phase_seconds'].items()}
            return result
        finally:
            self._verification_cache = None
            self._audit_stats = None
            self._audit_progress = None

    def publish_audit_cache(self, audit_cache_dir, *, run_dir):
        """Rebind this process's verified snapshot after an atomic repair rename.

        The receipt is never reconstructed from a run's completion report. A
        later consumer must scan the target's full prefix before using it.
        """
        from .audit_cache import LocalAuditCache
        if self._verified_audit is None:
            raise StateStoreError('No completed local audit is available for cache publication.')
        prior, proof = self._verified_audit
        target = LocalAuditCache(audit_cache_dir, self, run_dir=run_dir)
        if target.binding['implementation'] != proof['binding']['implementation']:
            raise StateStoreError('Audit implementation changed before cache publication.')
        database = _checked_path(target.run_dir / ROOT_NAME / 'state.sqlite3')
        if (not database.is_file() or (target.run_dir / 'control' / 'checkpoint-building.json').exists()):
            raise StateStoreError('Audit cache publication requires the completed repair destination.')
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        try:
            connection.execute('BEGIN')
            metadata = connection.execute('SELECT payload FROM metadata WHERE singleton=1').fetchone()
            event = connection.execute('SELECT digest,payload FROM events WHERE sequence=?',
                (proof['head']['sequence'],)).fetchone()
            if (metadata is None or _parse(metadata[0]) != self._metadata or event is None
                    or event[0] != proof['head']['sha256'] or digest(_parse(event[1])) != event[0]):
                raise StateStoreError('Repair destination differs from the verified audit prefix.')
        finally:
            connection.close()
        target.write(StateRef.parse(proof['head']), [ObjectRef.parse(row) for row in proof['dependencies']])
        # Only this invocation's disposable staging cache may be removed.
        if prior.path != target.path and prior.path.is_file():
            saved, _ = prior.load()
            if saved == proof:
                prior.path.unlink()

    def _verify_incremental_snapshot(
        self,
        *,
        expected_head: StateRef | None = None,
    ) -> dict[str, object]:
        """Verify the latest checkpoint and replay only its unverified suffix."""
        if self._connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise StateStoreError("SQLite integrity check failed.")
        checkpoint_row = self._connection.execute(
            "SELECT sequence,digest,payload FROM checkpoints ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        if checkpoint_row is None:
            return self._verify_snapshot(expected_head=expected_head)
        sequence, expected_digest, raw = checkpoint_row
        checkpoint_sequence = _sequence(sequence)
        checkpoint_ref, checkpoint_event = self._event(checkpoint_sequence)
        checkpoint = _parse(raw)
        if (
            set(checkpoint) != {"state_ref", "state"}
            or digest(checkpoint) != expected_digest
            or checkpoint["state_ref"] != checkpoint_ref.as_dict()
            or digest(checkpoint["state"]) != checkpoint_event["state_sha256"]
        ):
            raise StateStoreError("Latest checkpoint is not bound to its event.")
        state: dict[tuple[str, str], ObjectRef] = {}
        for item in checkpoint["state"]:
            if not isinstance(item, dict) or set(item) != {"collection", "key", "value"}:
                raise StateStoreError("Checkpoint state fields differ.")
            key = (_key(item["collection"]), _key(item["key"]))
            ref = ObjectRef.parse(item["value"])
            if ref.run_id != self.run_id:
                raise StateStoreError("Checkpoint object belongs to another run.")
            state[key] = ref
            self._verified_content(ref)
        if _state_digest(state) != checkpoint_event["state_sha256"]:
            raise StateStoreError("Checkpoint state digest differs.")

        previous = checkpoint_ref
        versions: list[tuple[str, str, int, str]] = []
        head = self.head()
        if previous.sequence > head.sequence:
            raise StateStoreError("Checkpoint is ahead of the event head.")
        for sequence in range(previous.sequence + 1, head.sequence + 1):
            reference, event = self._event(sequence)
            if event["previous"] != previous.as_dict() or event["terminal"]:
                raise StateStoreError("Incremental history hash chain or terminal boundary differs.")
            batch = self._batch(event)
            staged = [*(item.value for item in batch.updates), *batch.audit_refs]
            for item in staged:
                self._verified_content(item)
            state = self._apply(state, batch)
            if _state_digest(state) != event["state_sha256"]:
                raise StateStoreError("Incremental replayed state digest differs.")
            versions.extend(
                (item.collection, item.key, sequence, item.value.sha256)
                for item in batch.updates
            )
            previous = reference
        if previous != head:
            raise StateStoreError("Incremental replay did not reach the event head.")
        if expected_head is not None and head != expected_head:
            raise StateStoreError("History differs from the externally bound head.")
        actual_tail = self._connection.execute(
            "SELECT collection,item_key,sequence,object_digest FROM state_versions WHERE sequence>? ORDER BY sequence,collection,item_key",
            (checkpoint_sequence,),
        ).fetchall()
        if sorted(actual_tail) != sorted(versions):
            raise StateStoreError("Historical projection differs from the authoritative tail.")
        actual_current = self._connection.execute(
            "SELECT collection,item_key,object_digest FROM current_state"
        ).fetchall()
        latest = [
            (collection, key, ref.sha256)
            for (collection, key), ref in state.items()
        ]
        if sorted(actual_current) != sorted(latest):
            raise StateStoreError("Current projection differs from incremental replay.")
        expected_sequences = [
            sequence for sequence in range(1, head.sequence + 1)
            if sequence & (sequence - 1) == 0 or self._event(sequence)[1]["terminal"]
        ]
        checkpoints = self._connection.execute(
            "SELECT sequence FROM checkpoints ORDER BY sequence"
        ).fetchall()
        if [row[0] for row in checkpoints] != expected_sequences:
            raise StateStoreError("Checkpoint schedule differs; rebuild verified projections.")
        self._view_cache = StateReadView(self, head, state)
        return {
            "schema_version": "edara.agent-state-audit/v2",
            "head": head.as_dict(),
            "event_count": head.sequence + 1,
            "incremental_from": checkpoint_ref.as_dict(),
            "projection_valid": True,
            "verdict": "passed",
        }

    def _checked_audit_prefix(self, cached_prefix):
        prefix = None
        if cached_prefix is not None:
            prefix = StateRef.parse(cached_prefix['head'])
            if prefix.sequence > self.head().sequence or self._event(prefix.sequence)[0] != prefix:
                raise StateStoreError('Previously audited history is no longer an unchanged prefix.')
            self._report_audit('prefix_dependencies', total=len(cached_prefix['dependencies']), force=True)
            for index, row in enumerate(cached_prefix['dependencies']):
                self._verified_content(ObjectRef.parse(row))
                self._report_audit('prefix_dependencies', sequence=index, total=len(cached_prefix['dependencies']))
        return prefix

    def _verify_snapshot(self, *, expected_head: StateRef | None = None, cached_prefix=None) -> dict[str, object]:
        self._report_audit('sqlite_integrity', force=True)
        if self._connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise StateStoreError("SQLite integrity check failed.")
        metadata = self._connection.execute('SELECT payload FROM metadata WHERE singleton=1').fetchone()
        if metadata is None or _parse(metadata[0]) != self._metadata:
            raise StateStoreError('Stored metadata changed after opening the audit snapshot.')
        prefix = self._checked_audit_prefix(cached_prefix)
        head, state, versions = self._replay(verified_prefix=prefix)
        if expected_head is not None and head != expected_head:
            raise StateStoreError("History differs from the externally bound head.")
        self._report_audit('projections', force=True)
        actual_versions = self._connection.execute("SELECT collection,item_key,sequence,object_digest FROM state_versions").fetchall()
        if sorted(actual_versions) != sorted(versions):
            raise StateStoreError("Historical projection differs from authoritative events.")
        latest = {}
        for group, key, sequence, object_digest in versions:
            latest[group, key] = (group, key, sequence, object_digest)
        actual_current = self._connection.execute("SELECT collection,item_key,sequence,object_digest FROM current_state").fetchall()
        if sorted(actual_current) != sorted(latest.values()):
            raise StateStoreError("Current projection differs from authoritative events.")
        checkpoints = self._connection.execute("SELECT sequence,digest,payload FROM checkpoints ORDER BY sequence").fetchall()
        expected_sequences = [sequence for sequence in range(1, head.sequence + 1)
                              if sequence & (sequence - 1) == 0 or self._event(sequence)[1]["terminal"]]
        if [row[0] for row in checkpoints] != expected_sequences:
            raise StateStoreError("Checkpoint schedule differs; rebuild verified projections.")
        for sequence, expected_digest, raw in checkpoints:
            checkpoint = _parse(raw)
            if set(checkpoint) != {"state_ref", "state"} or digest(checkpoint) != expected_digest:
                raise StateStoreError("Checkpoint content is corrupt.")
            ref, event = self._event(sequence)
            if checkpoint["state_ref"] != ref.as_dict() or digest(checkpoint["state"]) != event["state_sha256"]:
                raise StateStoreError("Checkpoint is not bound to its verified state.")
        self._view_cache = StateReadView(self, head, state)
        return {"schema_version": "edara.agent-state-audit/v2", "head": head.as_dict(),
                "event_count": head.sequence + 1, "projection_valid": True, "verdict": "passed"}

    def rebuild_projections(self, *, expected_head: StateRef | None = None, audit_progress=None,
                            audit_cache_dir=None) -> StateRef:
        connection = self._require_writer()
        started = time.perf_counter()
        cache = None
        cached_prefix, cache_reason = None, 'disabled'
        if audit_cache_dir is not None:
            from .audit_cache import LocalAuditCache
            cache = LocalAuditCache(audit_cache_dir, self)
            cached_prefix, cache_reason = cache.load()
        self._verified_audit = None
        self.rebuilding_audit = None
        self._verification_cache = _VerificationCache() if cache is not None else None
        self._audit_progress = audit_progress
        self._audit_stats = dict(started=started, last_progress=started, domain_events=0,
            validator_entries=0, validator_seconds={name: 0.0 for name in self._validators},
            phase=None, phase_started=started, phase_seconds={}, cache_reason=cache_reason,
            audit_mode='full' if cached_prefix is None else 'verified-prefix-plus-tail',
            verified_prefix=None if cached_prefix is None else cached_prefix['head'])
        try:
            self._report_audit('rebuild_projections', force=True)
            connection.execute("BEGIN IMMEDIATE")
            head, state, versions = self._replay(verified_prefix=self._checked_audit_prefix(cached_prefix))
            if expected_head is not None and head != expected_head:
                raise StateStoreError("History differs from the externally bound head.")
            connection.execute("DELETE FROM current_state")
            connection.execute("DELETE FROM state_versions")
            connection.execute("DELETE FROM checkpoints")
            connection.executemany("INSERT INTO state_versions VALUES (?,?,?,?)", versions)
            latest = {}
            for row in versions:
                latest[row[0], row[1]] = row
            connection.executemany("INSERT INTO current_state VALUES (?,?,?,?)", latest.values())
            checkpoint_state = {}
            for sequence in range(1, head.sequence + 1):
                ref, event = self._event(sequence)
                for item in self._batch(event).updates:
                    checkpoint_state[item.collection, item.key] = item.value
                if sequence & (sequence - 1) == 0 or event["terminal"]:
                    checkpoint = {"state_ref": ref.as_dict(), "state": [
                        {"collection": group, "key": key, "value": value.as_dict()}
                        for (group, key), value in sorted(checkpoint_state.items())]}
                    connection.execute("INSERT INTO checkpoints VALUES (?,?,?)",
                                       (sequence, digest(checkpoint), canonical_bytes(checkpoint)))
            if cache is not None:
                # The verified prefix and tail supply the domain proof. Complete the
                # same byte/projection checks before publishing that local fact;
                # no run-supplied audit report authorizes this reuse.
                proof = dict(head=head.as_dict(), dependencies=[ref.as_dict()
                    for ref in self._verification_cache])
                self._verify_snapshot(expected_head=head, cached_prefix=proof)
            connection.commit()
            self._view_cache = StateReadView(self, head, state)
            if cache is not None:
                self._report_audit('cache_publication', force=True)
                proof = cache.write(head, self._verification_cache)
                self._verified_audit = (cache, proof)
                self.rebuilding_audit = dict(audit_mode='full' if cached_prefix is None else 'verified-prefix-plus-tail', head=head.as_dict(),
                    domain_replayed_events=self._audit_stats['domain_events'],
                    validator_entries=self._audit_stats['validator_entries'],
                    integrity_scanned_events=2 * (head.sequence + 1),
                    verified_objects=len(self._verification_cache),
                    elapsed_seconds=round(time.perf_counter() - started, 6))
            self._report_audit('rebuild_completed', sequence=head.sequence, total=head.sequence + 1, force=True)
            return head
        except BaseException:
            connection.rollback()
            raise
        finally:
            self._verification_cache = None
            self._audit_stats = None
            self._audit_progress = None

    def copy_prefix_for_replay(self, destination: Path, reference: StateRef, *, audit_cache_dir=None,
                              retain_head_projections=False):
        """Copy an immutable prefix into an empty continuation directory.

        References retain their research identity. A separate, audited execution
        branch must be appended before this directory can be resumed.
        """
        from shutil import copyfile
        projection_audit = None
        if retain_head_projections:
            if reference != self.head() or audit_cache_dir is not None:
                raise StateStoreError('Projection-preserving copy requires the exact current head and no full-audit cache claim.')
            projection_audit = self.verify(expected_head=reference, incremental=True)
        target = _checked_path(destination)
        if target == self.run_dir or self.run_dir in target.parents:
            raise StateStoreError('A continuation must be outside its source run.')
        if target.exists() and any(target.iterdir()):
            raise StateStoreError('A continuation requires an empty destination.')
        self.view(reference)
        target.mkdir(parents=True, exist_ok=True)
        root = target / ROOT_NAME
        root.mkdir(parents=True, exist_ok=True)
        marker = target / 'control' / 'checkpoint-building.json'
        marker.write_bytes(canonical_bytes(reference.as_dict()))
        database = root / 'state.sqlite3'
        with open(filesystem_path(database), 'xb'):
            pass
        copied = sqlite3.connect(filesystem_path(database), isolation_level=None)
        try:
            self._connection.backup(copied)
            copied.execute('BEGIN IMMEDIATE')
            if not retain_head_projections:
                copied.execute('DELETE FROM current_state')
                copied.execute('DELETE FROM state_versions')
                copied.execute('DELETE FROM checkpoints')
            copied.execute('DELETE FROM events WHERE sequence>?', (reference.sequence,))
            # Only content reachable from retained events may enter the branch.
            objects = {r[0]: r for r in copied.execute('SELECT * FROM objects')}
            keep, pending = set(), []
            for raw, in copied.execute('SELECT payload FROM events'):
                pending.extend(re.findall(rb'\b[0-9a-f]{64}\b', raw))
            while pending:
                sha = pending.pop().decode('ascii')
                if sha in keep or sha not in objects:
                    continue
                keep.add(sha)
                row = objects[sha]
                ref = ObjectRef(self.run_id, row[1], row[2], sha, row[3])
                self._verified_content(ref)
                raw = row[4] if row[4] is not None else self._blob_path(sha).read_bytes()
                if row[5] is not None:
                    path = root / 'blobs' / sha
                    path.parent.mkdir(parents=True, exist_ok=True)
                    copyfile(filesystem_path(self._blob_path(sha)), filesystem_path(path))
                pending.extend(re.findall(rb'\b[0-9a-f]{64}\b', raw))
            copied.executemany('DELETE FROM objects WHERE digest=?',
                               [(sha,) for sha in objects if sha not in keep])
            copied.commit()
        finally:
            copied.close()
        topic = _checked_path(self.run_dir / 'inputs' / 'topic.md')
        if topic.is_file():
            (target / 'inputs').mkdir()
            copyfile(filesystem_path(topic), filesystem_path(target / 'inputs' / 'topic.md'))
        if audit_cache_dir is not None:
            from .audit_cache import LocalAuditCache
            if self._verified_audit is None or self._verified_audit[1]['head'] != reference.as_dict():
                raise StateStoreError('Copied prefix cache requires this process to verify the exact source head.')
            proof = self._verified_audit[1]
            cache = LocalAuditCache(audit_cache_dir, self, run_dir=target)
            if cache.binding['implementation'] != proof['binding']['implementation']:
                raise StateStoreError('Audit implementation changed before copying the verified prefix.')
            # This is only the source business proof. The destination must still
            # scan all bytes/events and rebuild and check every projection.
            cache.write(reference, [ObjectRef.parse(row) for row in proof['dependencies']])
        # Ordinary prefix restore rebuilds all projections. An explicit current-
        # head continuation retains verified projections and audits its new
        # transition; its final full business replay remains mandatory.
        return projection_audit
