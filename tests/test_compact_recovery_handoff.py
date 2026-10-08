"""Recovery authority is inherited by reference, without exponential copies."""
from copy import deepcopy
import pytest
import test_agent_automatic_recovery as f
from edara.agent import model_recovery as recovery
from edara.agent.store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate, canonical_bytes
from edara.agent.task_state import CAPSULE_SCHEMA


@pytest.fixture
def grant_only(monkeypatch):
    # Isolate grant validation with minimal continuation rows in these unit tests.
    # The native test below exercises complete repair records and all validators.
    monkeypatch.setattr('edara.agent.stage_checkpoints.validate_continuation_transition', lambda view, batch: None)


def handoff(store, snapshot, index):
    head = store.head().as_dict()
    branch = 'continuation-fixture-' + str(index)
    grant = recovery.prepare_inherited_grant(store, snapshot=snapshot, branch_id=branch,
        source_head=head, created_at=f.r.c.NOW)
    row = dict(branch_id=branch, source_head=head, inherited_controls={'model_recovery':snapshot})
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row))
    store.commit(store.head(), CommitBatch((StateUpdate('checkpoint_continuations', branch, ref), grant),
                                         reason='recovery_handoff_fixture'))
    return grant.value


def test_compact_handoffs_keep_bounded_size_and_original_authority(tmp_path, monkeypatch, grant_only):
    store, ledger, call, _ = f.setup(tmp_path, monkeypatch)
    with store:
        original_calls = store.view().references('model_calls')
        original_bill = ledger.receipt()
        # Include a historical inline handoff before transitioning to references.
        old = recovery.continuation_snapshot(store.view())
        authority = handoff(store, old, 0)
        sizes = []
        for index in range(1, 11):
            snapshot = recovery.continuation_snapshot(store.view(), compact=True)
            assert snapshot['authority_ref'] == authority.as_dict()
            assert 'authority' not in snapshot and 'authority_base64' not in snapshot
            authority = handoff(store, snapshot, index)
            sizes.append(len(store.read_blob(authority)))
            assert recovery.policy(store.view()) == recovery.AUTOMATIC_POLICY
        assert max(sizes) < 2200 and max(sizes) - min(sizes) < 20
        assert store.view().references('model_calls') == original_calls
        assert ledger.receipt() == original_bill
        assert store.verify()['verdict'] == 'passed'
        # Existing checkpoint code can still use the inline format after v2.
        legacy = recovery.continuation_snapshot(store.view())
        assert recovery._validate_snapshot(legacy, run_id=store.run_id) == authority


@pytest.mark.parametrize('field', ['authority_ref', 'policy', 'source_scope', 'authority_kind', 'extra'])
def test_compact_handoff_rejects_rebound_authority(tmp_path, monkeypatch, field, grant_only):
    store, _, _, _ = f.setup(tmp_path, monkeypatch)
    with store:
        old = recovery.continuation_snapshot(store.view(), compact=True)
        handoff(store, recovery.continuation_snapshot(store.view()), 0)
        snapshot = deepcopy(recovery.continuation_snapshot(store.view(), compact=True))
        if field == 'authority_ref':
            snapshot[field] = old[field]  # Valid object, wrong active authority.
        elif field == 'policy':
            snapshot[field] = recovery.DEFAULT_POLICY
        else:
            snapshot[field] = 'changed'
        before = store.head()
        with pytest.raises(StateStoreError, match='source authority'):
            handoff(store, snapshot, 1)
        assert store.head() == before


def test_compact_handoff_reads_original_bytes(tmp_path, monkeypatch):
    store, _, _, _ = f.setup(tmp_path, monkeypatch)
    with store:
        view = store.view()
        snapshot = recovery.continuation_snapshot(view, compact=True)
        ref = ObjectRef.parse(snapshot['authority_ref'])
        original = type(view).read_blob
        def damaged(self, reference):
            if reference == ref:
                raise StateStoreError('Original blob integrity failure')
            return original(self, reference)
        monkeypatch.setattr(type(view), 'read_blob', damaged)
        with pytest.raises(StateStoreError, match='integrity failure'):
            recovery._validate_snapshot(snapshot, run_id=store.run_id, view=view)


def test_native_repairs_preserve_recovery_calls_and_replay_old_snapshot(tmp_path, monkeypatch):
    import test_engineering_repair_native as native
    from edara.agent import engineering_repair as repair
    monkeypatch.setattr(native.f, 'VALIDATORS', native.f.VALIDATORS | {'model_recovery':recovery.validate_transition})
    source, binding, sources = native.interrupted_proposal(tmp_path, monkeypatch)
    original_snapshot = recovery.continuation_snapshot
    before_calls = None
    sizes = []
    for index in range(3):
        with native.f.open_store(source) as store:
            if index == 0:
                recovery.enable_recovery(store, reason='Fixture authorization', created_at=native.f.NOW)
                before_calls = store.view().references('model_calls')
            # Produce the historical inline form once, then replay it with v2 enabled.
            with monkeypatch.context() as old:
                if index == 0:
                    old.setattr(recovery, 'continuation_snapshot', lambda view, **kwargs: original_snapshot(view))
                report = native.preview_for(store, sources)
                target = tmp_path / ('successor-' + str(index))
                repair.apply(store, report, target, created_at=native.f.NOW)
            sizes.append(len(canonical_bytes(report['inherited_controls']['model_recovery'])))
            if index:
                assert report['inherited_controls']['model_recovery']['schema_version'] == recovery.HANDOFF_SCHEMA
            assert store.view().references('model_calls') == before_calls
        source = target
    assert max(sizes[1:]) < 1000
    with native.f.open_store(source) as store:
        assert recovery.policy(store.view()) == recovery.AUTOMATIC_POLICY
        assert store.view().references('model_calls') == before_calls
        assert store.verify()['verdict'] == 'passed'
