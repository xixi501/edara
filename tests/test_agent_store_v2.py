from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from dataclasses import replace
import pytest
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, StateConflict, StateRef, StateStoreError, StateUpdate, canonical_bytes

def record(value):
    if not isinstance(value, dict) or set(value) != {"schema_version", "number", "text"}:
        raise StateStoreError("Invalid fixture fields")
    if value["schema_version"] != "fixture.record/v1" or type(value["number"]) is not int:
        raise StateStoreError("Invalid fixture identity")
    return value


def transition(view, batch):
    for item in batch.updates:
        old = view.get(item.collection, item.key)
        new = view.read_object(item.value)
        if old and old["number"] > new["number"]:
            raise StateStoreError("Fixture rejects decreasing revisions")


CODECS = [ObjectCodec("record", "fixture.record/v1", record)]


VALIDATORS = {"fixture_transition_v1": transition}


def create(path, **kwargs):
    return AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS,
                                    source_manifest={"fixture": "store-contract-v1"}, **kwargs)


def reopen(path, **kwargs):
    return AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS, **kwargs)


def put(store, number=1, text="", key="one", terminal=False):
    ref = store.put_object("record", {"schema_version": "fixture.record/v1", "number": number, "text": text})
    head = store.commit(store.head(), CommitBatch((StateUpdate("records", key, ref),), terminal=terminal))
    return head, ref


def test_readonly_open_defers_history_audit_but_checks_read_objects(tmp_path, monkeypatch):
    with create(tmp_path) as store:
        old, first = put(store, 1)
        head, second = put(store, 2)
    def forbidden(*args, **kwargs):
        raise AssertionError('A projection read must not replay history.')
    with monkeypatch.context() as patch:
        patch.setattr(AgentStateStoreV2, 'verify', forbidden)
        with reopen(tmp_path, audit_on_open=False, expected_head=head) as store:
            assert store.view().get('records', 'one')['number'] == 2
            assert store.view(old).get('records', 'one')['number'] == 1
    # In-place recovery checks the current projection and validates new commits.
    with reopen(tmp_path, writable=True, audit_on_open=False) as store:
        assert store.head() == head
    with reopen(tmp_path, writable=True) as store:
        store._connection.execute('UPDATE objects SET payload=? WHERE digest=?',
                                  (b'broken', second.sha256))
        store._connection.commit()
    with reopen(tmp_path, audit_on_open=False) as store:
        with pytest.raises(StateStoreError):
            store.view().read_object(second)
        with pytest.raises(StateStoreError):
            store.verify()


def test_readonly_open_rejects_corrupt_projection_and_wrong_head(tmp_path):
    with create(tmp_path) as store:
        old, _ = put(store, 1)
        head, _ = put(store, 2)
    with pytest.raises(StateStoreError, match='expected reference'):
        reopen(tmp_path, audit_on_open=False, expected_head=old)
    with reopen(tmp_path, writable=True) as store:
        store._connection.execute("DELETE FROM current_state WHERE collection='records'")
    with pytest.raises(StateStoreError, match='projection'):
        reopen(tmp_path, audit_on_open=False, expected_head=head)


def test_projection_rebuild_validates_historical_reads_from_verified_events(tmp_path):
    import json
    def historical(view, batch):
        transition(view, batch)
        for update in batch.updates:
            row = view.read_object(update.value)
            if row['number'] == 3:
                source = StateRef.parse(json.loads(row['text']))
                ancestor = view.at(source)
                assert ancestor.get('records', 'one')['number'] == 1
                assert ancestor.version_sequence('records', 'one') == source.sequence
    validators = {'history': historical}
    with AgentStateStoreV2.create(tmp_path, codecs=CODECS, validators=validators,
            source_manifest={'fixture': 'historical-replay'}) as store:
        first, _ = put(store, 1)
        put(store, 2)
        head, _ = put(store, 3, text=json.dumps(first.as_dict()))
        store._connection.execute('DELETE FROM current_state')
        store._connection.execute('DELETE FROM state_versions')
        store._connection.commit()
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=validators,
            writable=True, rebuild_projections=True, expected_head=head) as store:
        assert store.view().get('records', 'one')['number'] == 3
        assert store.verify()['verdict'] == 'passed'


def test_incremental_verify_replays_only_the_checkpoint_suffix(tmp_path):
    with create(tmp_path) as store:
        for number in range(1, 11):
            put(store, number, key="one")
        head = store.head()
    with reopen(tmp_path, writable=True) as store:
        result = store.verify(incremental=True)
        assert result["verdict"] == "passed"
        assert result["incremental_from"]["sequence"] == 8
        assert result["head"] == head.as_dict()
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize("text", ["科学来源与证据", "科研" * 40000], ids=["inline", "blob"])
def test_artifact_json_preserves_scientific_hashes_inline_and_in_blobs(tmp_path, text):
    from edara.agent.contracts import canonical_json_bytes

    codecs = [ObjectCodec("record", "fixture.record/v1", record, encoding="artifact_json")]
    payload = {"schema_version": "fixture.record/v1", "number": 1, "text": text}
    raw = canonical_json_bytes(payload)
    with AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=VALIDATORS,
            source_manifest={"fixture": "scientific-json-identity"}) as store:
        ref = store.put_object("record", payload)
        assert ref.sha256 == hashlib.sha256(raw).hexdigest()
        assert ref.sha256 != hashlib.sha256(canonical_bytes(payload)).hexdigest()
        head = store.commit(store.head(), CommitBatch((StateUpdate("records", "source", ref),)))
        assert store.view().get("records", "source") == payload
        assert store.verify()["verdict"] == "passed"
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=VALIDATORS, expected_head=head) as store:
        assert store.read_object(ref) == payload
        assert store.verify()["verdict"] == "passed"
    with pytest.raises(StateStoreError, match="Frozen codecs"):
        AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS)


def test_existing_scientific_statement_retains_its_content_identity_in_v2(tmp_path):
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.research_evidence_contracts import (
        EVIDENCE_STATEMENT_SCHEMA, build_evidence_statement, validate_evidence_statement,
    )

    quote = "在固定计算预算下比较方法，并保留反例。"
    statement = build_evidence_statement(candidate_id="paper-fixture", parsed_paper_sha256="a" * 64,
        chunk_id="chunk-fixture", document_text_sha256="b" * 64, statement=quote,
        qualifiers=["fixed compute"], exact_quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),
        char_start=0, char_end=len(quote))
    codec = ObjectCodec("evidence_statement", EVIDENCE_STATEMENT_SCHEMA, validate_evidence_statement, "artifact_json")
    with AgentStateStoreV2.create(tmp_path, codecs=[codec],
            validators={"fixture_storage_only": lambda *_args: None}, source_manifest={"fixture": "statement"}) as store:
        ref = store.put_object("evidence_statement", statement)
        assert ref.sha256 == hashlib.sha256(canonical_json_bytes(statement)).hexdigest()
        store.commit(store.head(), CommitBatch((StateUpdate("statements", statement["statement_id"], ref),)))
        assert store.view().read_object(ref) == statement
        assert store.verify()["verdict"] == "passed"


def test_incremental_history_and_fixed_views_are_independent(tmp_path):
    with create(tmp_path) as store:
        genesis = store.head()
        first, first_object = put(store)
        old = store.view(first)
        last, _ = put(store, 2)
        assert old.state_ref == first
        assert old.get("records", "one")["number"] == 1
        old.get("records", "one")["number"] = 900
        assert store.view(first).get("records", "one")["number"] == 1
        assert store.view(last).get("records", "one")["number"] == 2
        assert store.view(genesis).get("records", "one") is None
        with pytest.raises(AttributeError):
            old.state_ref = last
        with pytest.raises(StateStoreError, match="scope"):
            store.view(genesis).read_object(first_object)
        assert len(store._event(2)[1]["updates"]) == 1
        assert store.verify()["verdict"] == "passed"
    with reopen(tmp_path, expected_head=last) as recovered:
        assert recovered.view().get("records", "one")["number"] == 2
        with pytest.raises(StateStoreError, match="read-only"):
            put(recovered, 3)


def test_committed_history_and_changed_keys_respect_fixed_boundaries(tmp_path):
    with create(tmp_path / 'one') as store, create(tmp_path / 'two') as other:
        genesis = store.head()
        first, original = put(store, 1, text='original')
        put(store, 1, text='changed')
        restored, _ = put(store, 1, text='original')
        orphan = store.put_object('record', {'schema_version': 'fixture.record/v1',
                                           'number': 2, 'text': 'never committed'})
        frozen_history = store.history(first)
        assert len(frozen_history) == 2
        assert frozen_history[-1]['state_ref'] == first.as_dict()
        assert store.changed_keys(first, restored, ['records']) == (('records', 'one'),)
        assert store.changed_keys(first, first, ['records']) == ()
        assert store.changed_keys(genesis, restored, ['unrelated']) == ()
        assert store.introduced_at('records', 'one') == first
        assert store.introduced_at('records', 'missing') is None
        assert store.view(restored).reference('records', 'one') == original
        assert orphan.sha256 not in str(store.history())
        assert store.head() == restored
        for invalid in (other.head(), replace(first, sha256='f' * 64)):
            with pytest.raises(StateStoreError):
                store.history(invalid)
            with pytest.raises(StateStoreError):
                store.changed_keys(genesis, invalid, ['records'])
        with pytest.raises(StateStoreError, match='advance'):
            store.changed_keys(restored, first, ['records'])
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('boundary', ['object', 'commit'])
def test_short_concurrent_reader_does_not_abort_the_single_writer(tmp_path, boundary):
    """A status/audit reader may overlap either durable write boundary."""
    with create(tmp_path) as store:
        before, _ = put(store)
        payload = {'schema_version':'fixture.record/v1', 'number':2, 'text':'new'}
        if boundary == 'commit':
            ref = store.put_object('record', payload)
        code = '''import sqlite3,sys,time
c=sqlite3.connect(sys.argv[1],isolation_level=None)
c.execute('BEGIN')
c.execute('SELECT * FROM events').fetchall()
print('reader-held',flush=True)
time.sleep(0.5)
c.rollback()
c.close()
'''
        child = subprocess.Popen([sys.executable, '-B', '-c', code, str(store.database_path)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert child.stdout.readline().strip() == 'reader-held'
            if boundary == 'object':
                ref = store.put_object('record', payload)
            after = store.commit(before, CommitBatch((StateUpdate('records', 'one', ref),)))
            assert child.wait(timeout=10) == 0
            assert after.sequence == before.sequence + 1
            assert store.view().get('records', 'one') == payload
            assert store.view(before).get('records', 'one')['number'] == 1
            assert store.verify()['verdict'] == 'passed'
        finally:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=10)


def test_required_validator_runs_on_commit_and_audit(tmp_path):
    with create(tmp_path) as store:
        before, _ = put(store, 10)
        with pytest.raises(StateStoreError, match="decreasing"):
            put(store, 1)
        assert store.head() == before
        assert store.verify()["verdict"] == "passed"


def test_replay_shares_one_fixed_view_without_sharing_consumer_mutations(tmp_path, monkeypatch):
    from edara.agent import store_v2

    observed = []
    base_views = []
    orphan = None

    def first(view, batch):
        transition(view, batch)
        if not view.replaying:
            return
        observed.append(('first', view))
        old = view.get('records', 'one')
        if old is not None:
            old['number'] = -99
        view.read_object(batch.updates[0].value)['number'] = -99
        preview = view.preview_updates(batch.updates)
        assert preview.get('records', 'one')['number'] == view.state_ref.sequence + 1

    def second(view, batch):
        transition(view, batch)
        if not view.replaying:
            return
        observed.append(('second', view))
        number = view.state_ref.sequence
        old = view.get('records', 'one')
        assert old is None if number == 0 else old['number'] == number
        assert view.read_object(batch.updates[0].value)['number'] == number + 1
        with pytest.raises(StateStoreError, match='scope'):
            view.read_object(orphan)

    validators = {'first': first, 'second': second}
    with AgentStateStoreV2.create(tmp_path, codecs=CODECS, validators=validators,
            source_manifest={'fixture': 'shared-replay-view'}) as store:
        for number in (1, 2, 3):
            put(store, number)
        orphan = store.put_object('record', {'schema_version': 'fixture.record/v1',
                                            'number': 4, 'text': 'outside every event'})
        head = store.head()

    original_init = store_v2.StateReadView.__init__

    def tracked_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if kwargs.get('version_refs') is not None and 'pending_keys' not in kwargs:
            base_views.append(self)

    monkeypatch.setattr(store_v2.StateReadView, '__init__', tracked_init)
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=validators,
            expected_head=head) as store:
        assert store.opening_audit['verdict'] == 'passed'
    assert [name for name, _ in observed] == ['first', 'second'] * 3
    assert len(base_views) == 3
    for index, view in enumerate(base_views):
        assert observed[2 * index][1] is observed[2 * index + 1][1] is view
        assert view.state_ref.sequence == index
        if index == 0:
            assert view.get('records', 'one') is None
        else:
            assert view.version_ref('records', 'one') == view.state_ref
    with pytest.raises(StateStoreError, match="validators"):
        AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators={})
    with pytest.raises(StateStoreError, match="Frozen"):
        AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators={"different": transition})


def test_readonly_audit_releases_live_database_before_domain_validation(tmp_path):
    with create(tmp_path) as writer:
        first, _ = put(writer)
        with reopen(tmp_path) as reader:
            writer._connection.execute('PRAGMA busy_timeout=50')
            committed = []

            def validate_during_write(view, batch):
                transition(view, batch)
                if not committed:
                    committed.append(put(writer, 2)[0])

            reader._validators['fixture_transition_v1'] = validate_during_write
            report = reader.verify(expected_head=first)
            assert report['head'] == first.as_dict()
            assert committed[0].sequence == first.sequence + 1
            assert reader.head() == committed[0]
            assert reader.view(first).get('records', 'one')['number'] == 1
            assert reader.view().get('records', 'one')['number'] == 2


def test_stale_duplicate_cross_run_and_terminal_updates_fail(tmp_path):
    with create(tmp_path / "a") as store, create(tmp_path / "b") as other:
        stale = store.head()
        head, ref = put(store)
        with pytest.raises(StateConflict):
            store.commit(stale, CommitBatch(()))
        duplicate = StateUpdate("records", "one", ref)
        with pytest.raises(StateStoreError, match="Duplicate"):
            store.commit(head, CommitBatch((duplicate, duplicate)))
        _, foreign = put(other)
        with pytest.raises(StateStoreError, match="Cross-run"):
            store.commit(head, CommitBatch((StateUpdate("records", "two", foreign),)))
        with pytest.raises(StateStoreError):
            store.view(replace(head, run_id=other.run_id))
        terminal, _ = put(store, 2, terminal=True)
        with pytest.raises(StateStoreError, match="terminal"):
            store.commit(terminal, CommitBatch(()))


@pytest.mark.parametrize("damage", ["payload", "missing", "chain", "sequence", "checkpoint", "historical_object"])
def test_full_audit_rejects_authority_and_checkpoint_damage(tmp_path, damage):
    with create(tmp_path) as store:
        _, historical = put(store, 1)
        _, current = put(store, 2)
        connection = store._connection
        if damage in {"payload", "historical_object"}:
            ref = current if damage == "payload" else historical
            connection.execute("UPDATE objects SET payload=? WHERE digest=?", (b"{}", ref.sha256))
        elif damage == "missing":
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("DELETE FROM objects WHERE digest=?", (current.sha256,))
        elif damage == "chain":
            connection.execute("UPDATE events SET digest=? WHERE sequence=1", ("f" * 64,))
        elif damage == "sequence":
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("DELETE FROM events WHERE sequence=1")
        else:
            connection.execute("UPDATE checkpoints SET payload=? WHERE sequence=1", (b"{}",))
        with pytest.raises(StateStoreError):
            store.verify()
    with pytest.raises(StateStoreError):
        reopen(tmp_path)


def test_projection_rebuild_never_repairs_authoritative_corruption(tmp_path):
    with create(tmp_path) as store:
        head, _ = put(store)
        authority = store._connection.execute("SELECT * FROM events").fetchall()
        store._connection.execute("DELETE FROM state_versions")
        store._connection.execute("DELETE FROM current_state")
    with pytest.raises(StateStoreError, match="projection"):
        reopen(tmp_path)
    with reopen(tmp_path, writable=True, rebuild_projections=True, expected_head=head) as store:
        assert store.verify()["verdict"] == "passed"
        assert store._connection.execute("SELECT * FROM events").fetchall() == authority
        store._connection.execute("UPDATE events SET digest=? WHERE sequence=1", ("f" * 64,))
        with pytest.raises(StateStoreError):
            store.rebuild_projections()


def test_external_head_detects_removed_tail_and_no_v1_conversion(tmp_path):
    with create(tmp_path) as store:
        put(store)
        head, _ = put(store, 2)
        store._connection.execute("PRAGMA foreign_keys=OFF")
        store._connection.execute("DELETE FROM events WHERE sequence=2")
    with pytest.raises(StateStoreError, match="externally bound"):
        reopen(tmp_path, writable=True, rebuild_projections=True, expected_head=head)
    legacy = tmp_path / "legacy"
    (legacy / "control/agent/v1").mkdir(parents=True)
    with pytest.raises(StateStoreError, match="migrate"):
        create(legacy)


def test_large_blob_publication_and_missing_blob_detection(tmp_path, monkeypatch):
    with create(tmp_path) as store:
        blob_root = store.root / "blobs"
        blob_root.mkdir()
        prior_pending = blob_root / "pending-prior-attempt"
        prior_pending.write_bytes(b"preserve an earlier interrupted attempt")
        original = os.link
        monkeypatch.setattr(os, "link", lambda *_args: (_ for _ in ()).throw(OSError("interrupted before publish")))
        with pytest.raises(OSError, match="interrupted"):
            put(store, text="x" * 80_000)
        assert store.head().sequence == 0
        assert list(blob_root.glob("pending-*")) == [prior_pending]
        monkeypatch.setattr(os, "link", original)
        _, ref = put(store, text="x" * 80_000)
        assert store.read_object(ref)["text"] == "x" * 80_000
        assert list(blob_root.glob("pending-*")) == [prior_pending]
        assert prior_pending.read_bytes() == b"preserve an earlier interrupted attempt"
        blob = store._blob_path(ref.sha256)
        blob.unlink()
        with pytest.raises(StateStoreError, match="unavailable"):
            store.verify()


def test_writer_lock_and_process_interruption_preserve_committed_prefix(tmp_path):
    with create(tmp_path) as store:
        first, _ = put(store)
        code = """
import sys
sys.path.insert(0, 'tests')
from test_agent_store_v2 import reopen
from edara.agent.store_v2 import StateConflict
try:
    reopen(__import__('pathlib').Path(sys.argv[1]), writable=True)
except StateConflict:
    print('writer rejected')
"""
        output = subprocess.check_output([sys.executable, "-B", "-c", code, str(tmp_path)], text=True)
        assert "writer rejected" in output
    code = """
import os,sys
sys.path.insert(0, 'tests')
from test_agent_store_v2 import reopen, put
from pathlib import Path
store = reopen(Path(sys.argv[1]), writable=True)
store._validators['fixture_transition_v1'] = lambda *_args: os._exit(23)
put(store, 2)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path)], check=False)
    assert result.returncode == 23
    with reopen(tmp_path, writable=True, expected_head=first) as store:
        assert store.view().get("records", "one")["number"] == 1
        last, _ = put(store, 2)
        assert last.sequence == 2
        assert store.verify()["verdict"] == "passed"


def test_hot_head_never_replays_history_and_checkpoint_schedule(tmp_path, monkeypatch):
    with create(tmp_path) as store:
        for i in range(1, 7):
            put(store, i, terminal=i == 6)
        monkeypatch.setattr(store, "_replay", lambda: pytest.fail("hot head replayed history"))
        assert store.head().sequence == 6
        assert [r[0] for r in store._connection.execute("SELECT sequence FROM checkpoints ORDER BY sequence")] == [1, 2, 4, 6]
        assert store._connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert store._connection.execute("PRAGMA synchronous").fetchone() == (2,)


def test_raw_blob_is_audited_without_json_or_path_identity(tmp_path):
    codec = ObjectCodec("raw_source", "fixture.raw-source/v1", lambda value: value, "bytes")
    with AgentStateStoreV2.create(tmp_path, codecs=[codec], validators={"fixture": lambda *_args: None},
                                 source_manifest={"fixture": "binary"}) as store:
        raw = b"\x00\xffsource\n\r\x10"
        ref = store.put_blob(codec.kind, codec.schema, raw)
        store.commit(store.head(), CommitBatch((StateUpdate("sources", "original", ref),)))
        assert "path" not in ref.as_dict()
        assert store.view().read_blob(ref) == raw
        assert store.verify()["verdict"] == "passed"
        with pytest.raises(StateStoreError, match="read_blob"):
            store.read_object(ref)
        store._blob_path(ref.sha256).write_bytes(b"changed")
        with pytest.raises(StateStoreError, match="hash"):
            store.verify()


def test_missing_checkpoint_requires_verified_rebuild(tmp_path):
    with create(tmp_path) as store:
        put(store)
        store._connection.execute("DELETE FROM checkpoints")
        with pytest.raises(StateStoreError, match="schedule"):
            store.verify()
        store.rebuild_projections()
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize("field,value", [("sequence", True), ("sha256", "bad"), ("run_id", "../escape")])
def test_state_references_reject_ambiguous_identity(field, value):
    payload = StateRef("run-a", 0, "a" * 64).as_dict()
    payload[field] = value
    with pytest.raises(StateStoreError):
        StateRef.parse(payload)


def test_deep_run_path_preserves_logical_identity_and_blob_recovery(tmp_path):
    run_dir = tmp_path
    while len(str(run_dir)) < 320:
        run_dir /= "long-research-scope-" + "x" * 24
    with create(run_dir) as store:
        head, ref = put(store, text="original source " * 8000)
        assert not str(store.run_dir).startswith("\\\\?\\")
        assert "path" not in ref.as_dict()
        assert store.read_object(ref)["text"].startswith("original source")
    with reopen(run_dir, expected_head=head) as recovered:
        assert recovered.verify()["verdict"] == "passed"
        assert recovered.view().get("records", "one")["number"] == 1


def test_replay_version_bindings_do_not_depend_on_projections(tmp_path):
    observed = []
    replay_modes = []

    def binding_validator(view, batch):
        preview = view.preview_updates(batch.updates)
        replay_modes.append(view.replaying)
        assert preview.replaying == view.replaying
        observed.append((view.state_ref, view.version_ref('records', 'one'),
                         view.version_sequence('records', 'one'),
                         preview.version_ref('records', 'one'),
                         preview.version_sequence('records', 'one')))

    validators = dict(VALIDATORS, version_binding_v1=binding_validator)
    with AgentStateStoreV2.create(tmp_path, codecs=CODECS, validators=validators,
                                 source_manifest={'fixture': 'version-bindings'}) as store:
        first, _ = put(store, 1)
        second, _ = put(store, 1, key='two')
        head, _ = put(store, 2)
        expected = list(observed)
        assert replay_modes == [False] * 3
        replay_modes.clear()
        assert expected[-1][1] == first and expected[-1][0] == second
        authority = store._connection.execute('SELECT * FROM events').fetchall()
        store._connection.execute('DELETE FROM state_versions')
        store._connection.execute('DELETE FROM current_state')
    observed.clear()
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=validators,
                               writable=True, rebuild_projections=True, expected_head=head) as store:
        assert observed and len(observed) % len(expected) == 0
        assert replay_modes and all(replay_modes)
        assert not store.view().replaying
        assert all(observed[i:i+len(expected)] == expected for i in range(0, len(observed), len(expected)))
        assert store.view().version_ref('records', 'one') == head
        assert store.view().version_ref('records', 'two') == second
        assert store._connection.execute('SELECT * FROM events').fetchall() == authority
