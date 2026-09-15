from __future__ import annotations

import sqlite3
import json

import pytest

from edara.agent.projection_store import (
    ContextProjectionStore,
    ProjectionCoordinator,
    ScienceProjectionStore,
    create_projection_stores,
    open_projection_stores,
    rebuild_projection_stores,
)
from edara.agent.store_v2 import (
    AgentStateStoreV2,
    CommitBatch,
    ObjectCodec,
    StateStoreError,
    StateUpdate,
    canonical_bytes,
)
from edara.agent.research_context import context_compression_plan


SCHEMA = "edara.projection-fixture/v1"
CODEC = ObjectCodec("projection_fixture", SCHEMA, lambda value: value, "artifact_json")


def _record(value):
    return {"schema_version": SCHEMA, "value": value}


def _store(path):
    return AgentStateStoreV2.create(
        path,
        codecs=(CODEC,),
        validators={"fixture": lambda _view, _batch: None},
        source_manifest={"fixture": "projection-store"},
    )


def test_projection_sync_is_audit_bound_and_separates_science_from_context(tmp_path):
    with _store(tmp_path / "run") as store:
        science = store.put_object("projection_fixture", _record("accepted evidence"))
        context = store.put_object("projection_fixture", _record("model input"))
        head = store.commit(
            store.head(),
            CommitBatch((
                StateUpdate("research_artifacts", science.sha256, science),
                StateUpdate("contexts", context.sha256, context),
            )),
        )
        science_store, context_store = create_projection_stores(tmp_path / "run")
        coordinator = ProjectionCoordinator(store, science_store, context_store)
        try:
            status = coordinator.sync()
            assert status.current
            assert status.audit_sequence == head.sequence
            assert status.science_sequence == head.sequence
            assert status.context_sequence == head.sequence
            assert ("research_artifacts", science.sha256) in science_store.state(store.run_id)
            assert all(row["collection"] != "contexts" for row in science_store.records())
            assert any(row["collection"] == "contexts" and row["item_key"] == context.sha256
                       for row in context_store.records())
        finally:
            coordinator.close()


def test_projection_staleness_and_rebuild_are_explicit(tmp_path):
    with _store(tmp_path / "run") as store:
        first = store.put_object("projection_fixture", _record("first"))
        store.commit(store.head(), CommitBatch((
            StateUpdate("research_artifacts", first.sha256, first),
        )))
        science, context = create_projection_stores(tmp_path / "run")
        coordinator = ProjectionCoordinator(store, science, context)
        try:
            coordinator.sync()
            second = store.put_object("projection_fixture", _record("second"))
            store.commit(store.head(), CommitBatch((
                StateUpdate("research_artifacts", second.sha256, second),
            )))
            assert not coordinator.status().current
            coordinator.sync()
            assert coordinator.status().current
        finally:
            coordinator.close()

        connection = sqlite3.connect(tmp_path / "run/control/science/v1/science.sqlite3")
        try:
            connection.execute("UPDATE records SET payload=? WHERE record_kind='state'", (b"tampered",))
            connection.commit()
        finally:
            connection.close()
        with pytest.raises(StateStoreError, match="digest|payload|manifest"):
            open_projection_stores(tmp_path / "run")
        with AgentStateStoreV2.open(
            tmp_path / "run",
            codecs=(CODEC,),
            validators={"fixture": lambda _view, _batch: None},
        ) as reopened:
            # The audit store is still authoritative and can safely recreate
            # both disposable projections.
            rebuilt = rebuild_projection_stores(tmp_path / "run", reopened)
            try:
                assert rebuilt.status().current
            finally:
                rebuilt.close()


def test_context_auxiliary_records_never_enter_science_projection(tmp_path):
    with _store(tmp_path / "run") as store:
        reference = store.head()
        science, context = create_projection_stores(tmp_path / "run")
        coordinator = ProjectionCoordinator(store, science, context)
        try:
            context.record_compression(
                reference,
                key="summary-1",
                plan={"schema_version": "edara.context-compression/v1", "reason": "test"},
            )
            coordinator.sync()
            assert context.compressions()[0]["key"] == "summary-1"
            assert all(row["kind"] != "compression" for row in science.records())
        finally:
            coordinator.close()


def test_projection_manifest_is_canonical(tmp_path):
    with _store(tmp_path / "run") as store:
        value = store.put_object("projection_fixture", _record("canonical"))
        store.commit(store.head(), CommitBatch((
            StateUpdate("inputs", "topic", value),
        )))
        science, context = create_projection_stores(tmp_path / "run")
        coordinator = ProjectionCoordinator(store, science, context)
        try:
            coordinator.sync()
            with sqlite3.connect(tmp_path / "run/control/context/v1/context.sqlite3") as connection:
                metadata = connection.execute("SELECT payload FROM metadata").fetchone()[0]
                assert metadata == canonical_bytes({
                    "schema_version": "edara.context-projection-store/v1",
                    "projector_version": "context-projector-v1",
                    "projection_kind": "context",
                })
        finally:
            coordinator.close()


def test_context_compression_plan_preserves_required_and_omission_records():
    capsule = {
        'capsule_sha256': 'a' * 64,
        'role': 'scientific_reviewer',
        'state_ref': {
            'schema_version': 'edara.agent-state-ref/v2',
            'run_id': 'run-fixture',
            'sequence': 1,
            'sha256': 'b' * 64,
        },
        'index_sha256': 'c' * 64,
        'required_ids': ['memory-required'],
        'omitted_ids': ['memory-optional'],
        'messages': [
            {'role': 'system', 'content': 'review'},
            {'role': 'user', 'content': json.dumps({
                'query': 'bounded review',
                'source_columns': ['source_index', 'source_group', 'field', 'text', 'required'],
                'sources': [[0, 0, '/atoms/0', 'exact source text', True]],
            })},
        ],
    }
    plan = context_compression_plan(capsule)
    assert plan['layer'] == 'lossless_structured'
    assert plan['required_ids'] == ['memory-required']
    assert plan['omitted_ids'] == ['memory-optional']
    assert 'optional_sources_omitted_by_request_budget' in plan['reasons']
    assert plan['source_groups'][0]['required'] is True
