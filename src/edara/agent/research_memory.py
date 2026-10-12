from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Callable, Mapping, Protocol, Sequence
import numpy as np
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef, StateReadView, StateRef, StateStoreError, _checked_path, canonical_bytes, digest
from .contracts import canonical_json_bytes

MEMORY_SCHEMA = "edara.agent-research-memory/v1"


CAPSULE_SCHEMA = "edara.agent-context-capsule/v1"
CAPSULE_V2_SCHEMA = "edara.agent-context-capsule/v2"
CAPSULE_V3_SCHEMA = "edara.agent-context-capsule/v3"
CAPSULE_V4_SCHEMA = "edara.agent-context-capsule/v4"
CAPSULE_V5_SCHEMA = "edara.agent-context-capsule/v5"
NATIVE_CAPSULE_SCHEMAS = {CAPSULE_V2_SCHEMA, CAPSULE_V3_SCHEMA, CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}
SOURCE_COLUMNS = ['source_index', 'source_group', 'field', 'text', 'required']


class ContextBudgetExceeded(StateStoreError):
    """Required instructions or sources cannot fit the frozen context limits."""

    def __init__(self, message: str, *, management: Mapping[str, object] | None = None):
        super().__init__(message)
        self.management = dict(management or {})


# Context management is deliberately a small data contract.  It is kept next
# to the capsule because both objects are bound to the same StateRef and are
# consumed by the same recovery path.  The first implementation is flat: one
# summary and a finite list of batches, with no recursive summary tree.
CONTEXT_BUDGET_SCHEMA = "edara.agent-context-budget/v1"
CONTEXT_PLAN_SCHEMA = "edara.agent-context-plan/v3"


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise StateStoreError(f"Context {label} must be a SHA-256 value.")
    return value


def _state_ref_dict(value: object) -> dict[str, object]:
    return StateRef.parse(value).as_dict()


def _positive_int(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise StateStoreError(f"Context {label} must be a positive integer.")
    return value


def _string_list(value: object, label: str, *, allow_empty: bool = True) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise StateStoreError(f"Context {label} must be a string list.")
    if not allow_empty and not value:
        raise StateStoreError(f"Context {label} cannot be empty.")
    if value != sorted(set(value)):
        raise StateStoreError(f"Context {label} must be sorted and unique.")
    return value


def validate_context_budget(value: object) -> dict[str, object]:
    fields = {"schema_version", "role", "model_identity", "tokenizer_identity",
              "model_context_window", "input_limit", "output_reserve", "safety_margin",
              "request_bound"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != CONTEXT_BUDGET_SCHEMA:
        raise StateStoreError("Context budget fields or schema differ.")
    if value["role"] not in ROLES or not isinstance(value["model_identity"], dict) or not value["model_identity"]:
        raise StateStoreError("Context budget role or model identity is invalid.")
    if not isinstance(value["tokenizer_identity"], dict) or not value["tokenizer_identity"]:
        raise StateStoreError("Context budget tokenizer identity is missing.")
    for field in ("model_context_window", "input_limit", "output_reserve", "safety_margin", "request_bound"):
        _positive_int(value[field], field)
    if value["input_limit"] > value["request_bound"] or value["input_limit"] + value["output_reserve"] + value["safety_margin"] > value["model_context_window"]:
        raise StateStoreError("Context budget exceeds the model window or request bound.")
    return value


def validate_context_plan(value: object) -> dict[str, object]:
    fields = {"schema_version", "state_ref", "role", "capability_id", "budget",
              "required_ids", "optional_ids", "batch_target", "source_hashes", "strategy",
              "turn_id", "prepared_ref", "operation_id", "system", "prompt", "snapshot", "implementation",
              "cause", "call_id", "research_goal"}
    if isinstance(value, dict) and 'work_policy' in value:
        from .research_work_policy import validate
        validate(value['work_policy']); fields.add('work_policy')
    if isinstance(value, dict) and value.get('implementation') in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
        fields.update({'helper_limits', 'helper_lineage'})
        limits = value.get('helper_limits')
        if (not isinstance(limits, dict) or set(limits) != {'max_rounds', 'extractor_timeout_seconds',
                'coverage_timeout_seconds', 'active_timeout_ms'} or limits['max_rounds'] != (None if value['implementation'] == 'context-manager/v6' else 3)
                or value['implementation'] == 'context-manager/v6' and 'work_policy' not in value
                or any(type(n) is not int or n <= 0 for k,n in limits.items() if k != 'max_rounds')
                or limits['active_timeout_ms'] != 3000 * (limits['extractor_timeout_seconds'] + limits['coverage_timeout_seconds'])):
            raise StateStoreError('Helper active-time authorization differs.')
        lineage = value.get('helper_lineage')
        if (not isinstance(lineage, dict) or set(lineage) != {'source_context_ids', 'inherited_rounds', 'inherited_activity_ms'}
                or not isinstance(lineage['source_context_ids'], list)
                or any(not isinstance(i, str) or not re.fullmatch(r'[a-f0-9]{64}', i) for i in lineage['source_context_ids'])
                or len(set(lineage['source_context_ids'])) != len(lineage['source_context_ids'])
                or type(lineage['inherited_rounds']) is not int or lineage['inherited_rounds'] < 0
                or lineage['inherited_activity_ms'] is not None and (type(lineage['inherited_activity_ms']) is not int or lineage['inherited_activity_ms'] < 0)):
            raise StateStoreError('Helper recovery allowance has an invalid lineage.')
    if not isinstance(value, dict) or set(value) not in (fields, fields | {'capacity_diagnostic'}) or value["schema_version"] != CONTEXT_PLAN_SCHEMA:
        raise StateStoreError("Context plan fields or schema differ.")
    _state_ref_dict(value["state_ref"])
    if value["role"] not in ROLES or not isinstance(value["capability_id"], str) or not value["capability_id"]:
        raise StateStoreError("Context plan role or capability is invalid.")
    validate_context_budget(value["budget"])
    if not isinstance(value['research_goal'], list) or not value['research_goal']:
        raise StateStoreError('Context plan requires the frozen original research goal.')
    if value['cause'] not in {'input_capacity', 'output_truncated'}:
        raise StateStoreError('Context plan cause is invalid.')
    if (value['cause'] == 'input_capacity' and value['call_id'] is not None
            or value['cause'] == 'output_truncated' and not isinstance(value['call_id'], str)):
        raise StateStoreError('Output management must bind its truncated call.')
    required = _string_list(value["required_ids"], "required IDs")
    optional = _string_list(value["optional_ids"], "optional IDs")
    if set(required) & set(optional):
        raise StateStoreError("Context plan required and optional IDs overlap.")
    _positive_int(value["batch_target"], "batch target")
    _string_list(value["source_hashes"], "source hashes")
    if value["strategy"] not in {"continue", "compact", "summarize", "split", "narrow"}:
        raise StateStoreError("Context plan strategy is invalid.")
    prepared = ObjectRef.parse(value['prepared_ref'])
    if (prepared.run_id != value['state_ref']['run_id']
            or value['implementation'] not in {'context-manager/v2', 'context-manager/v3', 'context-manager/v4', 'context-manager/v5', 'context-manager/v6', 'context-manager/v7', 'context-manager/v8'}):
        raise StateStoreError('Context plan execution or implementation differs.')
    if any(not isinstance(value[k], str) or not value[k] for k in ('turn_id', 'operation_id', 'system', 'prompt')):
        raise StateStoreError('Context plan lacks its exact pending request.')
    if value['snapshot'] is not None:
        snapshot = validate_context_capsule(value['snapshot'])
        if (snapshot['role'] != value['role'] or snapshot['state_ref']['run_id'] != value['state_ref']['run_id']
                or (value['cause'] == 'input_capacity' and snapshot['state_ref'] != value['state_ref'])):
            raise StateStoreError('Context plan snapshot differs from its source state or role.')
    if 'capacity_diagnostic' in value and value['implementation'] == 'context-manager/v8':
        if (value['cause'] != 'input_capacity' or value['snapshot'] is None
                or value['capacity_diagnostic'] != response_capacity_diagnostic(value['snapshot'], value['budget']['input_limit'])):
            raise StateStoreError('Proposal capacity diagnosis differs from the actual attempted representation.')
    elif 'capacity_diagnostic' in value:
        from .research_context import evidence_query_capacity_diagnostic
        if (value['capability_id'] != 'evidence.query.plan' or value['cause'] != 'input_capacity'
                or value['snapshot'] is None):
            raise StateStoreError('Evidence capacity diagnostic lacks its complete input snapshot.')
        expected = evidence_query_capacity_diagnostic(value['snapshot']['messages'], value['budget']['input_limit'])
        if expected is None or value['capacity_diagnostic'] != expected:
            raise StateStoreError('Evidence capacity diagnostic differs from the frozen request.')
    return value




def build_context_budget(*, role: str, model_identity: Mapping[str, object], tokenizer_identity: Mapping[str, object],
                        request_bound: int, model_context_window: int | None = None,
                        output_reserve: int = 1024, safety_margin: int = 256,
                        system_tokens: int = 0) -> dict[str, object]:
    request_bound = _positive_int(request_bound, "request bound")
    output_reserve = _positive_int(output_reserve, "output reserve")
    safety_margin = _positive_int(safety_margin, "safety margin")
    system_tokens = 0 if system_tokens == 0 else _positive_int(system_tokens, "system tokens")
    window = request_bound + output_reserve + safety_margin if model_context_window is None else _positive_int(model_context_window, "model context window")
    limit = min(request_bound, window - system_tokens - output_reserve - safety_margin)
    if limit <= 0:
        raise ContextBudgetExceeded("No input capacity remains after output reserve and safety margin.")
    return validate_context_budget({"schema_version": CONTEXT_BUDGET_SCHEMA, "role": role,
        "model_identity": dict(model_identity), "tokenizer_identity": dict(tokenizer_identity),
        "model_context_window": window, "input_limit": limit, "output_reserve": output_reserve,
        "safety_margin": safety_margin, "request_bound": request_bound})




ROLES = frozenset({"policy", "proposer", "scientific_reviewer"})


RELATIONS = frozenset({"supports", "contradicts", "extends", "bounds"})


STATUSES = frozenset({"active", "invalidated", "superseded"})


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateStoreError(f"Memory {label} is missing.")
    return value


def _strings(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or not value or any(not isinstance(x, str) or not x for x in value):
        raise StateStoreError(f"Memory {label} must be a nonempty string list.")
    if value != sorted(set(value)):
        raise StateStoreError(f"Memory {label} must be sorted and unique.")
    return value


def _memory_id(value: Mapping[str, object]) -> str:
    return "memory-" + digest({key: value[key] for key in (
        "source_ref", "text_field", "start", "end", "text_sha256", "roles", "research_scope")})


def validate_memory_item(value: object) -> dict[str, object]:
    fields = {"schema_version", "memory_id", "source_ref", "text_field", "start", "end",
              "text_sha256", "roles", "research_scope", "status", "relations"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != MEMORY_SCHEMA:
        raise StateStoreError("Memory item fields or schema differ.")
    ObjectRef.parse(value["source_ref"])
    _text(value["text_field"], "source text field")
    _text(value["research_scope"], "research scope")
    if not set(_strings(value["roles"], "roles")) <= ROLES or value["status"] not in STATUSES:
        raise StateStoreError("Memory role or status is outside the research boundary.")
    if (type(value["start"]) is not int or type(value["end"]) is not int
            or value["start"] < 0 or value["end"] <= value["start"]
            or not isinstance(value["text_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", value["text_sha256"])):
        raise StateStoreError("Memory source span or content hash is invalid.")
    if not isinstance(value["relations"], list):
        raise StateStoreError("Memory relations must be explicit.")
    seen = set()
    for relation in value["relations"]:
        if (not isinstance(relation, dict) or set(relation) != {"target_id", "relation"}
                or relation["relation"] not in RELATIONS
                or not re.fullmatch(r"memory-[a-f0-9]{64}", str(relation["target_id"]))):
            raise StateStoreError("Memory relation is invalid.")
        key = (relation["target_id"], relation["relation"])
        if key in seen:
            raise StateStoreError("Duplicate memory relation.")
        seen.add(key)
    if value["memory_id"] != _memory_id(value):
        raise StateStoreError("Memory identity differs from its source span.")
    return value


def _source_text(view: StateReadView, item: Mapping[str, object], *, catalog=None) -> str:
    if item['text_field'].startswith('/'):
        from .research_memory_sources import native_source_text
        fragment = native_source_text(view, item, catalog=catalog)
        if hashlib.sha256(fragment.encode()).hexdigest() != item['text_sha256']:
            raise StateStoreError('Native memory source span hash differs.')
        return fragment
    source = view.read_object(ObjectRef.parse(item["source_ref"]))
    # Visibility must be assigned by the source ingestion boundary. An absent
    # label is not permission to index arbitrary research or benchmark bytes.
    if source.get("visibility") != "agent_visible":
        raise StateStoreError("Memory source is not explicitly agent-visible.")
    source_roles = source.get("allowed_roles")
    if not isinstance(source_roles, list) or not set(item["roles"]) <= set(source_roles):
        raise StateStoreError("Memory roles exceed the original source's visibility.")
    text = source.get(item["text_field"])
    if not isinstance(text, str) or item["end"] > len(text):
        raise StateStoreError("Memory source text or span is unavailable.")
    fragment = text[item["start"]:item["end"]]
    if hashlib.sha256(fragment.encode()).hexdigest() != item["text_sha256"]:
        raise StateStoreError("Memory source span hash differs.")
    return fragment


def build_memory_item(*, source_ref: ObjectRef, text_field: str, source_text: str,
                      start: int, end: int, roles: Sequence[str], research_scope: str,
                      status: str = "active", relations: Sequence[Mapping[str, str]] = ()) -> dict[str, object]:
    body = {"schema_version": MEMORY_SCHEMA, "source_ref": source_ref.as_dict(),
            "text_field": text_field, "start": start, "end": end,
            "text_sha256": hashlib.sha256(source_text[start:end].encode()).hexdigest(),
            "roles": sorted(set(roles)), "research_scope": research_scope,
            "status": status, "relations": [dict(row) for row in relations]}
    return validate_memory_item({**body, "memory_id": _memory_id(body)})


def validate_memory_transition(view: StateReadView, batch: CommitBatch) -> None:
    native_catalog = None
    for update in batch.updates:
        if update.collection != "memories":
            continue
        if update.value.kind != "research_memory":
            raise StateStoreError("Memory collection contains a different object kind.")
        item = validate_memory_item(view.read_object(update.value))
        if item["memory_id"] != update.key:
            raise StateStoreError("Memory key differs from its source identity.")
        if item['text_field'].startswith('/') and native_catalog is None:
            from .research_memory_sources import material_catalog
            native_catalog = material_catalog(view)
        _source_text(view, item, catalog=native_catalog)
        old = view.get("memories", update.key)
        if (old is not None and old["status"] != "active" and item["status"] == "active"
                and not item['text_field'].startswith('/')):
            raise StateStoreError("Invalidated memory cannot be silently reactivated.")


MEMORY_CODEC = ObjectCodec("research_memory", MEMORY_SCHEMA, validate_memory_item)


class DenseEncoder(Protocol):
    identity: Mapping[str, object]
    dimensions: int

    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


def lexical_terms(text: str) -> str:
    words = re.findall(r"[a-z0-9_]+", text.casefold())
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words.extend(run if len(run) == 1 else (run[i:i + 2] for i in range(len(run) - 1)))
    return " ".join(words)


def _vectors(value: object, count: int, dimensions: int) -> np.ndarray:
    matrix = np.asarray(value, dtype=np.float32)
    if matrix.shape != (count, dimensions) or not np.isfinite(matrix).all():
        raise StateStoreError("Embedding shape or values differ from the frozen encoder.")
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    if np.any(lengths <= 0):
        raise StateStoreError("Embedding contains a zero vector.")
    return np.ascontiguousarray(matrix / lengths, dtype=np.float32)


@dataclass(frozen=True)
class MemoryQuery:
    state_ref: StateRef
    role: str
    research_scope: str
    text: str
    required_ids: tuple[str, ...] = ()
    limit: int = 10


@dataclass(frozen=True)
class MemoryHit:
    memory_id: str
    memory_ref: ObjectRef | None
    source_ref: ObjectRef
    text: str
    start: int
    end: int
    status: str
    score: float
    required: bool
    text_field: str = ''
    descriptor: dict | None = None

    def as_dict(self) -> dict[str, object]:
        return {"memory_id": self.memory_id, "memory_ref": self.memory_ref.as_dict(),
                "source_ref": self.source_ref.as_dict(), "text": self.text,
                "start": self.start, "end": self.end, "status": self.status,
                "score": self.score, "required": self.required}


@dataclass(frozen=True)
class MemoryResult:
    query: MemoryQuery
    index_sha256: str
    hits: tuple[MemoryHit, ...]
    retrieval_mode: str


class ResearchMemoryIndex:
    """Disposable FTS5 and dense projection, scoped before embedding or search."""

    def __init__(self, view: StateReadView, *, role: str, research_scope: str,
                 encoder: DenseEncoder | None, mode: str = "hybrid",
                 statuses: tuple[str, ...] = ("active",),
                 previous: "ResearchMemoryIndex | None" = None,
                 source_sha256s: set[str] | None = None) -> None:
        if role not in ROLES or mode not in {"hybrid", "lexical_baseline"}:
            raise StateStoreError("Memory role or retrieval mode is invalid.")
        if mode == "hybrid" and encoder is None:
            raise StateStoreError("Hybrid retrieval requires its explicit local encoder.")
        if not statuses or not set(statuses) <= STATUSES:
            raise StateStoreError("Memory status scope is invalid.")
        self.state_ref = view.state_ref
        self.role = role
        self.research_scope = _text(research_scope, "research scope")
        self.mode = mode
        self.statuses = statuses
        self.encoder = encoder
        self.items: dict[str, tuple[dict[str, object], ObjectRef, str]] = {}
        native_catalog = None
        for memory_id, reference in view.references("memories"):
            item = validate_memory_item(view.read_object(reference))
            if role not in item["roles"] or item["research_scope"] != research_scope or item["status"] not in statuses:
                continue
            if source_sha256s is not None and item['source_ref']['sha256'] not in source_sha256s:
                continue
            if item['text_field'].startswith('/') and native_catalog is None:
                from .research_memory_sources import material_catalog
                native_catalog = material_catalog(view)
            if item['text_field'].startswith('/'):
                access = native_catalog.get(item['source_ref']['sha256'])
                if access is not None and access[1] != item['status']:
                    continue
            self.items[memory_id] = (item, reference, _source_text(view, item, catalog=native_catalog))
        self.ids = sorted(self.items)
        self.connection = sqlite3.connect(":memory:")
        try:
            self.connection.execute("CREATE VIRTUAL TABLE fragments USING fts5(memory_id UNINDEXED, terms)")
            self.connection.executemany("INSERT INTO fragments VALUES (?,?)",
                                        [(key, lexical_terms(self.items[key][2])) for key in self.ids])
            self.matrix = None
            if mode == "hybrid" and self.ids:
                cache = {}
                if previous is not None:
                    if (previous.state_ref.run_id != self.state_ref.run_id or previous.role != role
                            or previous.research_scope != research_scope or previous.mode != mode
                            or dict(previous.encoder.identity) != dict(encoder.identity)
                            or previous.encoder.dimensions != encoder.dimensions):
                        raise StateStoreError("Embedding cache belongs to another run, role, scope or encoder.")
                    if previous.matrix is not None:
                        cache = {previous.items[key][0]["text_sha256"]: previous.matrix[i].copy()
                                 for i, key in enumerate(previous.ids)}
                missing = [key for key in self.ids if self.items[key][0]["text_sha256"] not in cache]
                if missing:
                    encoded = _vectors(encoder.encode([self.items[key][2] for key in missing]), len(missing), encoder.dimensions)
                    cache.update({self.items[key][0]["text_sha256"]: encoded[i] for i, key in enumerate(missing)})
                self.matrix = np.ascontiguousarray([cache[self.items[key][0]["text_sha256"]] for key in self.ids], dtype=np.float32)
            self._identity = {"schema_version": "edara.agent-memory-index/v1",
                "state_ref": self.state_ref.as_dict(), "role": role, "research_scope": research_scope,
                "statuses": list(statuses), "mode": mode,
                "encoder": dict(encoder.identity) if mode == "hybrid" else None,
                "dimensions": encoder.dimensions if mode == "hybrid" else 0,
                "items": [self.items[key][1].as_dict() for key in self.ids],
                "vectors_sha256": hashlib.sha256(self.matrix.tobytes()).hexdigest() if self.matrix is not None else None,
                "lexical": "fts5_cjk_bigram_v1", "rrf_k": 60, "candidate_limit": 80,
                "lexical_limit": 40, "dense_limit": 40, "graph_depth_limit": 2}
            self.index_sha256 = digest(self._identity)
        except BaseException:
            self.connection.close()
            raise

    def close(self) -> None:
        if not getattr(self, '_shared_connection', False):
            self.connection.close()

    @classmethod
    def from_sources(cls, view, sources, *, role, research_scope, encoder, mode, source_sha256s):
        if sources.state_ref != view.state_ref or role not in ROLES or mode not in {'hybrid', 'lexical_baseline'}:
            raise StateStoreError('Derived retrieval requires its exact source state and role.')
        if mode == 'hybrid' and encoder is None:
            raise StateStoreError('Hybrid retrieval requires its explicit local encoder.')
        index = cls.__new__(cls)
        index.state_ref, index.role, index.research_scope = view.state_ref, role, research_scope
        index.encoder, index.mode, index.statuses = encoder, mode, ('active',)
        index.connection, index._shared_connection = sources.connection, True
        index.items = sources.records(role=role, source_sha256s=source_sha256s)
        index.ids = sorted(index.items)
        index.matrix = None
        if mode == 'hybrid' and index.ids:
            index.matrix = index._encode_cached([index.items[key][2] for key in index.ids])
        index._identity = dict(schema_version='edara.agent-memory-index/v2', state_ref=view.state_ref.as_dict(),
            role=role, research_scope=research_scope, mode=mode,
            encoder=dict(encoder.identity) if encoder else None,
            dimensions=encoder.dimensions if encoder else 0,
            items=[index.items[key][0] for key in index.ids],
            vectors_sha256=hashlib.sha256(index.matrix.tobytes()).hexdigest() if index.matrix is not None else None)
        index.index_sha256 = digest(index._identity)
        return index

    def _encode_cached(self, texts):
        encoder_key = digest(dict(identity=dict(self.encoder.identity), dimensions=self.encoder.dimensions))
        unique = {hashlib.sha256(text.encode()).hexdigest(): text for text in texts}
        vectors, missing = {}, []
        for sha, text in unique.items():
            row = self.connection.execute('SELECT vector FROM embeddings WHERE encoder=? AND text_sha=?',
                                          (encoder_key, sha)).fetchone()
            if row is None:
                missing.append(sha)
            else:
                vector = np.frombuffer(row[0], dtype=np.float32)
                if (vector.shape != (self.encoder.dimensions,) or not np.isfinite(vector).all()
                        or not np.isclose(np.linalg.norm(vector), 1, atol=1e-5)):
                    raise StateStoreError('Derived embedding cache is corrupt; rebuild the index.')
                vectors[sha] = vector
        if missing:
            encoded = _vectors(self.encoder.encode([unique[sha] for sha in missing]), len(missing), self.encoder.dimensions)
            with self.connection:
                for sha, vector in zip(missing, encoded):
                    self.connection.execute('INSERT INTO embeddings VALUES (?,?,?)', (encoder_key, sha, vector.tobytes()))
                    vectors[sha] = vector
        return np.ascontiguousarray([vectors[hashlib.sha256(text.encode()).hexdigest()] for text in texts], dtype=np.float32)

    @staticmethod
    def _index_path(store: AgentStateStoreV2, *, role, scope, mode, statuses, encoder):
        key = digest({"role": role, "scope": scope, "mode": mode, "statuses": list(statuses),
                      "encoder": dict(encoder.identity) if mode == "hybrid" and encoder else None})
        return _checked_path(store.root / "indexes" / (key + ".sqlite3"))

    def persist(self, store: AgentStateStoreV2):
        store._require_writer()
        if store.run_id != self.state_ref.run_id or store.head() != self.state_ref:
            raise StateStoreError("Index persistence requires its current run and head.")
        path = self._index_path(store, role=self.role, scope=self.research_scope, mode=self.mode,
                                statuses=self.statuses, encoder=self.encoder)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name("pending-" + uuid.uuid4().hex + ".sqlite3")
        self.connection.commit()
        target = sqlite3.connect(temporary)
        try:
            self.connection.backup(target)
            target.execute("CREATE TABLE metadata (payload BLOB NOT NULL, digest TEXT NOT NULL)")
            target.execute("CREATE TABLE vectors (payload BLOB NOT NULL)")
            target.execute("INSERT INTO metadata VALUES (?,?)", (canonical_bytes(self._identity), self.index_sha256))
            target.execute("INSERT INTO vectors VALUES (?)", (self.matrix.tobytes() if self.matrix is not None else b"",))
            target.commit()
        finally:
            target.close()
        with temporary.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return path

    @classmethod
    def load(cls, store: AgentStateStoreV2, view: StateReadView, *, role: str, research_scope: str,
             encoder: DenseEncoder | None, mode: str = "hybrid", statuses: tuple[str, ...] = ("active",)):
        path = cls._index_path(store, role=role, scope=research_scope, mode=mode, statuses=statuses, encoder=encoder)
        if not path.is_file():
            raise StateStoreError("Memory index is missing; explicitly rebuild it from the fixed view.")
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            metadata = connection.execute("SELECT payload,digest FROM metadata").fetchall()
            vectors = connection.execute("SELECT payload FROM vectors").fetchall()
            if len(metadata) != 1 or len(vectors) != 1:
                raise StateStoreError("Memory index metadata is incomplete.")
            identity = json.loads(metadata[0][0])
            if canonical_bytes(identity) != metadata[0][0] or digest(identity) != metadata[0][1]:
                raise StateStoreError("Memory index metadata hash differs.")
            if identity["state_ref"] != view.state_ref.as_dict() or store.run_id != view.state_ref.run_id:
                raise StateStoreError("Memory index is stale or belongs to another run.")
            raw = vectors[0][0]
            if identity["vectors_sha256"] != (hashlib.sha256(raw).hexdigest() if raw else None):
                raise StateStoreError("Memory index vectors are corrupt.")
            matrix = None
            if raw:
                if encoder is None or identity["dimensions"] != encoder.dimensions:
                    raise StateStoreError("Memory index encoder dimension differs.")
                matrix = np.frombuffer(raw, dtype=np.float32).reshape(len(identity["items"]), encoder.dimensions).copy()
                if not np.isfinite(matrix).all() or not np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=1e-5):
                    raise StateStoreError("Memory index vector normalization differs.")
            # Reconstruct all text and permissions from authoritative objects.
            # Only verified vectors are reused from the disposable projection.
            restored = cls(view, role=role, research_scope=research_scope, encoder=None, mode="lexical_baseline", statuses=statuses)
            expected_rows = [(key, lexical_terms(restored.items[key][2])) for key in restored.ids]
            actual_rows = connection.execute("SELECT memory_id,terms FROM fragments ORDER BY memory_id").fetchall()
            if actual_rows != expected_rows:
                restored.close()
                raise StateStoreError("Memory index lexical content differs from its sources.")
            restored.mode, restored.encoder, restored.matrix = mode, encoder, matrix
            expected_identity = {**restored._identity, "mode": mode,
                "encoder": dict(encoder.identity) if mode == "hybrid" and encoder else None,
                "dimensions": encoder.dimensions if mode == "hybrid" and encoder else 0,
                "vectors_sha256": hashlib.sha256(raw).hexdigest() if raw else None}
            if identity != expected_identity or (mode == "hybrid" and restored.ids and matrix is None):
                restored.close()
                raise StateStoreError("Memory index scope or retrieval identity differs.")
            restored._identity = identity
            restored.index_sha256 = digest(identity)
            return restored
        except (sqlite3.Error, ValueError, KeyError, TypeError) as error:
            raise StateStoreError("Memory index is corrupt; explicitly rebuild it.") from error
        finally:
            connection.close()

    def query(self, query: MemoryQuery) -> MemoryResult:
        if (query.state_ref != self.state_ref or query.role != self.role
                or query.research_scope != self.research_scope):
            raise StateStoreError("Memory query differs from the frozen run, commit or role scope.")
        if type(query.limit) is not int or not 1 <= query.limit <= 80 or not query.text.strip():
            raise StateStoreError("Memory query text or result limit is invalid.")
        if len(set(query.required_ids)) != len(query.required_ids) or not set(query.required_ids) <= self.items.keys():
            raise StateStoreError("Required evidence is unavailable in the authorized memory scope.")
        effective_limit = max(query.limit, len(query.required_ids))
        scores: dict[str, float] = {}
        terms = sorted(set(lexical_terms(query.text).split()))
        if terms:
            match = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
            if getattr(self, '_shared_connection', False):
                self.connection.execute('CREATE TEMP TABLE IF NOT EXISTS retrieval_scope (memory_id TEXT PRIMARY KEY)')
                self.connection.execute('DELETE FROM retrieval_scope')
                self.connection.executemany('INSERT INTO retrieval_scope VALUES (?)', [(key,) for key in self.ids])
                rows = self.connection.execute('SELECT memory_id FROM fragments WHERE fragments MATCH ? '
                    'AND memory_id IN (SELECT memory_id FROM retrieval_scope) ORDER BY bm25(fragments),memory_id LIMIT 40',
                    (match,)).fetchall()
                self.connection.commit()
            else:
                rows = self.connection.execute("SELECT memory_id FROM fragments WHERE fragments MATCH ? ORDER BY bm25(fragments),memory_id LIMIT 40", (match,)).fetchall()
            for rank, row in enumerate(rows, 1):
                scores[row[0]] = 1 / (60 + rank)
        if self.mode == "hybrid" and self.matrix is not None:
            query_vector = (self._encode_cached([query.text])[0] if getattr(self, '_shared_connection', False)
                            else _vectors(self.encoder.encode([query.text]), 1, self.encoder.dimensions)[0])
            similarities = self.matrix @ query_vector
            dense = sorted(range(len(self.ids)), key=lambda index: (-float(similarities[index]), self.ids[index]))[:40]
            for rank, index in enumerate(dense, 1):
                key = self.ids[index]
                scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
        for key in query.required_ids:
            scores.setdefault(key, 0.0)
        scores = {key: scores[key] for key in sorted(
            scores, key=lambda key: (key not in query.required_ids, -scores[key], key))[:effective_limit]}
        # Explicit relation traversal is bidirectional: a counterexample that
        # points at a selected claim must remain discoverable. Scope is unchanged.
        neighbors = {key: set() for key in self.ids}
        for key in self.ids:
            for relation in self.items[key][0]["relations"]:
                target = relation["target_id"]
                if target in neighbors:
                    neighbors[key].add(target)
                    neighbors[target].add(key)
        for _depth in range(2):
            expanded = dict(scores)
            for key in sorted(scores, key=lambda key: (-scores[key], key)):
                for target in sorted(neighbors[key]):
                    if len(expanded) >= effective_limit and target not in expanded:
                        continue
                    expanded.setdefault(target, scores[key] / 2)
            scores = expanded
        ordered = sorted(scores, key=lambda key: (key not in query.required_ids, -scores[key], key))[:effective_limit]
        hits = []
        for key in ordered:
            item, ref, text = self.items[key]
            hits.append(MemoryHit(key, ref, ObjectRef.parse(item["source_ref"]), text,
                                  item["start"], item["end"], item["status"], scores[key], key in query.required_ids,
                                  item['text_field'], item))
        return MemoryResult(query, self.index_sha256, tuple(hits), self.mode)


def build_context_capsule(result: MemoryResult, *, instructions: str,
                          model_identity: Mapping[str, object],
                          count_tokens: Callable[[Sequence[Mapping[str, str]]], int],
                          tokenizer_identity: Mapping[str, object],
                          token_limit: int = 6000, request_token_limit: int | None = None,
                          request_prompt: str | None = None,
                          compact_request: bool = False,
                          optional_token_target: int | None = None,
                          capture_sources: bool = False,
                          wire_encoding: str | None = None,
                          capture_overflow: bool = False) -> dict[str, object]:
    if type(token_limit) is not int or token_limit <= 0:
        raise StateStoreError("Context token limit must be a positive integer.")
    if optional_token_target is not None and (
            type(optional_token_target) is not int or optional_token_target <= 0
            or optional_token_target > (request_token_limit or token_limit)):
        raise StateStoreError('Optional context target must fit the request budget.')
    if not instructions.strip() or not model_identity or not tokenizer_identity:
        raise StateStoreError("Context instructions and model identity are required.")
    from .context_encoding import WIRE_ENCODING, LITERAL_WIRE, render_wire_body
    from .context_structured_encoding import WIRE_ENCODING as STRUCTURED_WIRE
    from .context_wire_policy import READABLE_FIRST
    readable_first = wire_encoding == READABLE_FIRST
    if readable_first:
        wire_encoding = LITERAL_WIRE
    if wire_encoding is not None and (wire_encoding not in {WIRE_ENCODING, STRUCTURED_WIRE, LITERAL_WIRE} or not capture_sources):
        raise StateStoreError('Versioned wire encoding requires captured sources.')
    selected: list[MemoryHit] = []
    query = result.query.text if request_prompt is None else request_prompt
    structured_query = False
    reference_encoding = False
    if request_prompt is not None and (not request_prompt.strip() or request_token_limit is None):
        raise StateStoreError('Separate request text requires a v2 context and nonempty prompt.')

    def sources(hits):
        if request_token_limit is None:
            return [hit.as_dict() for hit in hits]
        # Full ObjectRefs stay in the audited capsule. Models receive one
        # compact citation index per fragment instead of repeated run/hashes.
        groups = {sha:index for index,sha in enumerate(dict.fromkeys(hit.source_ref.sha256 for hit in hits))}
        return [[index, groups[hit.source_ref.sha256], hit.text_field, hit.text, hit.required]
                for index, hit in enumerate(hits)]

    def messages(hits):
        body = {'query': query, 'sources': sources(hits)}
        if request_token_limit is not None:
            body['source_columns'] = SOURCE_COLUMNS
        from .context_encoding import render_body
        rendered = (render_wire_body(body, encoding=wire_encoding)[0] if wire_encoding else
                    render_body(body, references=True) if reference_encoding else
                    canonical_json_bytes(body).decode().strip() if structured_query else canonical_bytes(body).decode())
        return [{"role": "system", "content": instructions}, {"role": "user", "content": rendered}]

    def tokens(hits):
        total = count_tokens(messages(hits))
        if type(total) is not int or total < 0:
            raise StateStoreError("Context tokenizer returned an invalid count.")
        return total

    def retrieval_tokens(hits):
        from .context_encoding import render_body
        body = {'source_columns':SOURCE_COLUMNS,'sources':sources(hits)}
        rendered = render_wire_body(body, encoding=wire_encoding)[0] if wire_encoding else render_body(body, references=reference_encoding)
        return count_tokens([{'role':'user','content':rendered}])

    def fits(hits):
        if request_token_limit is None:
            return tokens(hits) <= token_limit
        return (
            tokens(hits) <= request_token_limit
            and retrieval_tokens(hits) <= retrieval_limit
        )

    if request_token_limit is not None and (type(request_token_limit) is not int or request_token_limit <= 0):
        raise StateStoreError('Request context budget must be positive.')
    required = [hit for hit in result.hits if hit.required]
    retrieval_limit = min(token_limit, request_token_limit or token_limit)
    if (compact_request and request_token_limit is not None and request_prompt is not None
            and (wire_encoding is not None or not fits(required))):
        # A JSON document nested as a string pays for every escaped quote and
        # newline again. Render the same document directly before giving up.
        # Only canonical whole documents qualify: their exact original prompt
        # is recoverable, with no summarization or changed scientific fields.
        try:
            document = json.loads(request_prompt)
        except ValueError:
            document = None
        # The prompt may have been serialized by a model port with harmless
        # whitespace or key-order differences.  Re-rendering any valid object
        # canonically is lossless: it changes representation only, while
        # retaining every scientific field.  Requiring byte-for-byte equality
        # here made the automatic compactor miss precisely the large proposal
        # revisions that benefit most from removing JSON escaping overhead.
        if isinstance(document, dict) and document:
            query, structured_query = document, True
    if readable_first and not fits(required):
        wire_encoding = STRUCTURED_WIRE
    if capture_sources and compact_request and wire_encoding is None and not fits(required):
        reference_encoding = True
    if {hit.memory_id for hit in required} != set(result.query.required_ids):
        raise ContextBudgetExceeded("Required evidence is missing from the captured input.")
    overflow = not fits(required)
    if overflow and not capture_overflow:
        raise ContextBudgetExceeded("Required evidence and instructions exceed the context budget.")
    selected.extend(required)
    omitted = []
    # The explicit new wire policy stops optional enrichment when the complete
    # mandatory request already reaches its optional target. Mandatory sources
    # and the full scientific query remain intact; omissions remain recorded.
    skip_optional = overflow or ((wire_encoding == STRUCTURED_WIRE or readable_first) and optional_token_target is not None
                     and tokens(selected) >= optional_token_target)
    for hit in result.hits:
        if hit.required:
            continue
        if skip_optional:
            omitted.append(hit.memory_id)
            continue
        if (fits([*selected, hit]) and (optional_token_target is None
                or tokens([*selected, hit]) <= optional_token_target)):
            selected.append(hit)
        else:
            omitted.append(hit.memory_id)
    payload = {"schema_version": CAPSULE_SCHEMA, "state_ref": result.query.state_ref.as_dict(),
        "role": result.query.role, "research_scope": result.query.research_scope,
        "index_sha256": result.index_sha256, "retrieval_mode": result.retrieval_mode,
        "model_identity": dict(model_identity), "messages": messages(selected),
        "tokenizer_identity": dict(tokenizer_identity),
        "source_refs": [(hit.source_ref if capture_sources else hit.memory_ref).as_dict() for hit in selected],
        "required_ids": list(result.query.required_ids), "omitted_ids": omitted,
        "token_count": tokens(selected), "token_limit": token_limit}
    if request_token_limit is not None:
        payload.update(schema_version=CAPSULE_V3_SCHEMA if structured_query else CAPSULE_V2_SCHEMA, token_limit=request_token_limit,
                       retrieval_token_count=retrieval_tokens(selected), retrieval_token_limit=retrieval_limit,
                       retrieval_query=result.query.text)
    if capture_sources:
        if request_token_limit is None:
            raise StateStoreError('Source capture requires a frozen request bound.')
        if wire_encoding:
            reference_encoding = render_wire_body(dict(query=query, sources=sources(selected), source_columns=SOURCE_COLUMNS), encoding=wire_encoding)[1]
        payload.update(schema_version=CAPSULE_V5_SCHEMA if wire_encoding else CAPSULE_V4_SCHEMA,
            query_encoding='references' if reference_encoding else 'json' if structured_query else 'text',
            fragments=[dict(hit.descriptor, relations=[]) for hit in selected],
            omitted_fragments=[dict(hit.descriptor, relations=[]) for hit in result.hits if hit.memory_id in omitted])
    if wire_encoding:
        payload["wire_encoding"] = wire_encoding
    if (isinstance(query,dict) and isinstance(query.get('inputs'),dict)
            and 'literal_context_repair' in query['inputs'] and wire_encoding != LITERAL_WIRE):
        raise ContextBudgetExceeded('The complete literal-context remedy exceeds its input allowance.')
    if overflow:
        # This storage bound admits the exact failed bytes, never a model send.
        intended_limit = request_token_limit or token_limit
        payload['token_limit'] = max(payload['token_count'], payload.get('retrieval_token_count', 0), intended_limit)
        if request_token_limit is not None:
            payload['retrieval_token_limit'] = max(payload['retrieval_token_count'], retrieval_limit)
        snapshot = validate_context_capsule({**payload, 'capsule_sha256': digest(payload)})
        raise ContextBudgetExceeded('Required evidence and instructions exceed the context budget.', management=dict(
            snapshot=snapshot, capacity_diagnostic=response_capacity_diagnostic(snapshot, intended_limit)))
    return validate_context_capsule({**payload, "capsule_sha256": digest(payload)})


def response_capacity_diagnostic(snapshot, input_limit):
    from .proposal_response_protocol import REQUEST_REPRESENTATION
    return dict(representation=REQUEST_REPRESENTATION, input_limit=input_limit,
        actual_input_count=snapshot['token_count'], messages_sha256=digest(snapshot['messages']),
        query_encoding=snapshot.get('query_encoding'), wire_encoding=snapshot.get('wire_encoding'))


def validate_context_capsule(value: object) -> dict[str, object]:
    from .evidence_pair_evaluation import CHAT_SCHEMA, validate_chat
    if isinstance(value, dict) and value.get('schema_version') == CHAT_SCHEMA:
        return validate_chat(value)
    from .decisions import CAPSULE_SCHEMA as DECISIONS_SCHEMA, validate_capsule
    if isinstance(value, dict) and value.get("schema_version") == DECISIONS_SCHEMA:
        return validate_capsule(value)
    fields = {"schema_version", "state_ref", "role", "research_scope", "index_sha256",
              "retrieval_mode", "model_identity", "messages", "source_refs", "required_ids",
              "omitted_ids", "token_count", "token_limit", "capsule_sha256", "tokenizer_identity"}
    native = isinstance(value, dict) and value.get('schema_version') in NATIVE_CAPSULE_SCHEMAS
    if native:
        fields |= {'retrieval_token_count', 'retrieval_token_limit', 'retrieval_query'}
        _text(value.get('retrieval_query'), 'retrieval query')
        if (type(value.get('retrieval_token_count')) is not int or type(value.get('retrieval_token_limit')) is not int
                or not 0 <= value['retrieval_token_count'] <= value['retrieval_token_limit'] <= value['token_limit']):
            raise StateStoreError('Retrieval context budget is invalid.')
    direct_sources = isinstance(value, dict) and value.get('schema_version') in {CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}
    if isinstance(value, dict) and value.get('schema_version') == CAPSULE_V5_SCHEMA:
        fields.add('wire_encoding')
        from .context_encoding import WIRE_ENCODING, LITERAL_WIRE
        from .context_structured_encoding import WIRE_ENCODING as STRUCTURED_WIRE
        if value.get('wire_encoding') not in {WIRE_ENCODING, STRUCTURED_WIRE, LITERAL_WIRE}:
            raise StateStoreError('Context wire encoding is unsupported.')
    if direct_sources:
        fields |= {'fragments', 'omitted_fragments', 'query_encoding'}
        if value.get('query_encoding') not in {'text', 'json', 'references'}:
            raise StateStoreError('Source-bound capsule query encoding is invalid.')
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] not in {CAPSULE_SCHEMA, *NATIVE_CAPSULE_SCHEMAS}:
        raise StateStoreError("Context capsule fields or schema differ.")
    state_ref = StateRef.parse(value["state_ref"])
    if value["role"] not in ROLES or value["retrieval_mode"] not in {"hybrid", "lexical_baseline"}:
        raise StateStoreError("Context role or retrieval mode is invalid.")
    _text(value["research_scope"], "research scope")
    if (not isinstance(value["model_identity"], dict) or not value["model_identity"]
            or not isinstance(value["tokenizer_identity"], dict) or not value["tokenizer_identity"]):
        raise StateStoreError("Context model identity is missing.")
    if (type(value["token_count"]) is not int or type(value["token_limit"]) is not int
            or not 0 <= value["token_count"] <= value["token_limit"]
            or value["token_limit"] == 0):
        raise StateStoreError("Context token accounting is invalid.")
    if not isinstance(value["messages"], list) or len(value["messages"]) != 2:
        raise StateStoreError("Context messages differ from the captured request.")
    for message, role in zip(value["messages"], ("system", "user")):
        if not isinstance(message, dict) or set(message) != {"role", "content"} or message["role"] != role:
            raise StateStoreError("Context message roles or fields differ.")
        _text(message["content"], "message content")
    if not isinstance(value["source_refs"], list):
        raise StateStoreError("Context source references are missing.")
    for raw in value["source_refs"]:
        ref = ObjectRef.parse(raw)
        if ref.run_id != state_ref.run_id or (not direct_sources and ref.kind != "research_memory"):
            raise StateStoreError("Context sources belong to another run or kind.")
    if direct_sources:
        for name in ('fragments', 'omitted_fragments'):
            if not isinstance(value[name], list):
                raise StateStoreError('Captured fragment metadata is missing.')
            for item in value[name]:
                validate_memory_item(item)
                if not item['text_field'].startswith('/') or item['relations']:
                    raise StateStoreError('Captured fragments require direct source pointers, without derived relations.')
        if ([item['source_ref'] for item in value['fragments']] != value['source_refs']
                or [item['memory_id'] for item in value['omitted_fragments']] != value['omitted_ids']):
            raise StateStoreError('Captured fragment references differ from selected or omitted sources.')
        ids = [item['memory_id'] for item in (*value['fragments'], *value['omitted_fragments'])]
        if len(ids) != len(set(ids)):
            raise StateStoreError('Captured fragments cannot repeat or be both selected and omitted.')
    for field in ("required_ids", "omitted_ids"):
        if (not isinstance(value[field], list) or len(set(value[field])) != len(value[field])
                or any(not isinstance(item, str) or not re.fullmatch(r"memory-[a-f0-9]{64}", item) for item in value[field])):
            raise StateStoreError("Context memory identifiers are invalid.")
    if set(value["required_ids"]) & set(value["omitted_ids"]):
        raise StateStoreError("Required context cannot be omitted.")
    try:
        from .context_encoding import capsule_body
        content = capsule_body(value)
    except (ValueError, TypeError) as error:
        raise StateStoreError("Captured source message is not exact JSON.") from error
    message_fields = {'query','sources','source_columns'} if native else {'query','sources'}
    references = direct_sources and value['query_encoding'] == 'references'
    structured = value['schema_version'] == CAPSULE_V3_SCHEMA or (direct_sources and
        (value['query_encoding'] == 'json' or references and isinstance(content.get('query'), dict)))
    from .context_encoding import render_body
    from .context_encoding import render_wire_body
    wire = value['schema_version'] == CAPSULE_V5_SCHEMA
    if wire and render_wire_body(content, encoding=value['wire_encoding'])[1] != references:
        raise StateStoreError('Context wire representation is not the smallest complete encoding.')
    rendered = (render_wire_body(content, encoding=value['wire_encoding'])[0] if wire else
                render_body(content, references=True) if references else
                canonical_json_bytes(content).decode().strip() if structured
                else canonical_bytes(content).decode())
    if (not isinstance(content, dict) or set(content) != message_fields
            or rendered != value["messages"][1]["content"]
            or not isinstance(content["sources"], list)):
        raise StateStoreError("Captured source message fields differ.")
    if structured:
        if not isinstance(content['query'], dict) or not content['query']:
            raise StateStoreError('Structured context requires its complete JSON input document.')
    else:
        _text(content["query"], "query")
    source_fields = {"memory_id", "memory_ref", "source_ref", "text", "start", "end", "status", "score", "required"}
    if native:
        if (content['source_columns'] != SOURCE_COLUMNS or any(not isinstance(row,list) or len(row)!=len(SOURCE_COLUMNS)
                                                             for row in content['sources'])):
            raise StateStoreError('Compact source columns or rows differ.')
        content = dict(content,sources=[dict(zip(SOURCE_COLUMNS,row)) for row in content['sources']])
        source_fields = set(SOURCE_COLUMNS)
    for source in content["sources"]:
        if (not isinstance(source, dict) or set(source) != source_fields
                or not isinstance(source["text"], str) or type(source["required"]) is not bool
                or (not native and (type(source["score"]) not in {int, float} or not math.isfinite(source["score"])))):
            raise StateStoreError("Captured source fields or score are invalid.")
        if not native:
            ObjectRef.parse(source["memory_ref"])
            ObjectRef.parse(source["source_ref"])
    if native:
        if (len(content['sources']) != len(value['source_refs'])
                or any(type(s['source_index']) is not int or s['source_index'] != i for i,s in enumerate(content['sources']))):
            raise StateStoreError('Compact context citation indices differ from their source references.')
    elif ([source["memory_ref"] for source in content["sources"]] != value["source_refs"]
            or len({source["memory_id"] for source in content["sources"]}) != len(content["sources"])
            or {source["memory_id"] for source in content["sources"] if source["required"]} != set(value["required_ids"])):
        raise StateStoreError("Captured sources differ from the declared citation or required set.")
    if (not re.fullmatch(r"[a-f0-9]{64}", str(value["index_sha256"]))
            or digest({key: item for key, item in value.items() if key != "capsule_sha256"}) != value["capsule_sha256"]):
        raise StateStoreError("Context capsule hash differs.")
    return value


def validate_context_transition(view: StateReadView, batch: CommitBatch) -> None:
    for update in batch.updates:
        if update.collection != "contexts":
            continue
        if update.value.kind != "context_capsule":
            raise StateStoreError("Context collection contains another object kind.")
        capsule = validate_context_capsule(view.read_object(update.value))
        if capsule["state_ref"] != view.state_ref.as_dict() or update.key != capsule["capsule_sha256"]:
            raise StateStoreError("Context is not bound to the state used for this decision.")
        if view.reference("contexts", update.key) is not None:
            raise StateStoreError("Captured context cannot be overwritten.")
        validate_captured_sources(view, capsule)


def validate_captured_sources(view, capsule):
    from .evidence_pair_evaluation import CHAT_SCHEMA, validate_bound
    if capsule['schema_version'] == CHAT_SCHEMA:
        return validate_bound(view, capsule)
    from .decisions import CAPSULE_SCHEMA as DECISIONS_SCHEMA, validate_bound_context
    if capsule["schema_version"] == DECISIONS_SCHEMA:
        return validate_bound_context(view, capsule)
    from .context_encoding import capsule_body
    captured = capsule_body(capsule)["sources"]
    if capsule['schema_version'] in NATIVE_CAPSULE_SCHEMAS:
        captured = [dict(zip(SOURCE_COLUMNS,row)) for row in captured]
    required = set()
    native_catalog = None
    groups = {}
    for index, (raw, quote) in enumerate(zip(capsule["source_refs"], captured)):
        ref = ObjectRef.parse(raw)
        direct_sources = capsule['schema_version'] in {CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}
        item = (capsule['fragments'][index] if direct_sources else validate_memory_item(view.read_object(ref)))
        if (capsule["role"] not in item["roles"] or item["research_scope"] != capsule["research_scope"]
                or item["status"] != "active" or (not direct_sources and view.reference("memories", item["memory_id"]) != ref)):
            raise StateStoreError("Context contains inactive, stale or unauthorized memory.")
        if item['text_field'].startswith('/') and native_catalog is None:
            from .research_memory_sources import material_catalog
            native_catalog = material_catalog(view)
        if quote['required']:
            required.add(item['memory_id'])
        if capsule['schema_version'] in NATIVE_CAPSULE_SCHEMAS:
            group = groups.setdefault(item['source_ref']['sha256'],len(groups))
            if (type(quote['source_group']) is not int or quote['source_group'] != group
                    or quote['field'] != item['text_field']):
                raise StateStoreError('Compact source group or field differs from its original material.')
        fields = () if capsule['schema_version'] in NATIVE_CAPSULE_SCHEMAS else ('memory_id','start','end','status','source_ref')
        if (quote["text"] != _source_text(view, item, catalog=native_catalog)
                or any(quote[key] != item[key] for key in fields)):
            raise StateStoreError("Captured quote differs from its original source span.")
    if required != set(capsule['required_ids']):
        raise StateStoreError('Captured required citations differ from the declared set.')
    if capsule['schema_version'] in {CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}:
        for item in capsule['omitted_fragments']:
            if capsule['role'] not in item['roles'] or item['status'] != 'active':
                raise StateStoreError('Omitted fragment is outside the captured role scope.')
            _source_text(view, item, catalog=native_catalog)


CAPSULE_CODEC = ObjectCodec("context_capsule", CAPSULE_SCHEMA, validate_context_capsule)
CAPSULE_V2_CODEC = ObjectCodec("context_capsule", CAPSULE_V2_SCHEMA, validate_context_capsule)
CAPSULE_V3_CODEC = ObjectCodec("context_capsule", CAPSULE_V3_SCHEMA, validate_context_capsule)
CAPSULE_V4_CODEC = ObjectCodec("context_capsule", CAPSULE_V4_SCHEMA, validate_context_capsule)


def context_query(value):
    """Recover the exact port prompt from a saved capsule or model request."""
    from .context_encoding import capsule_body
    query = capsule_body(value)['query']
    return canonical_json_bytes(query).decode().strip() if isinstance(query, dict) else query

CAPSULE_V5_CODEC = ObjectCodec("context_capsule", CAPSULE_V5_SCHEMA, validate_context_capsule)
