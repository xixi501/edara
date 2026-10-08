"""A local memo may skip business replay, never old bytes or tail validators."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from edara.agent import audit_cache
from edara.agent.store_v2 import (AgentStateStoreV2, CommitBatch, ObjectCodec,
    StateStoreError, StateUpdate, canonical_bytes)
from test_agent_store_v2 import CODECS, VALIDATORS, create, put, reopen, transition


OBSERVED = []


def test_bounded_byte_cache_preserves_all_dependencies_and_detects_old_corruption(tmp_path, monkeypatch):
    from edara.agent import store_v2
    native = store_v2._VerificationCache
    instances = []
    def bounded():
        cache = native(max_bytes=1024)
        instances.append(cache)
        return cache
    monkeypatch.setattr(store_v2, '_VerificationCache', bounded)
    run, cache_dir = tmp_path/'run', tmp_path/'cache'
    with create(run) as store:
        _, old = put(store, 1, text='large historical input ' * 5000)
        first = store.verify(audit_cache_dir=cache_dir)
        assert first['verdict'] == 'passed'
        proof = json.loads(_cache_file(cache_dir).read_bytes())['payload']
        assert old.as_dict() in proof['dependencies']
        assert any(old in cache and cache[old] is None for cache in instances)
        put(store, 2, text='new content')
    with reopen(run, writable=True, audit_cache_dir=cache_dir) as store:
        assert store.opening_audit['audit_mode'] == 'verified-prefix-plus-tail'
        assert store.opening_audit['domain_replayed_events'] == 1
        assert store.verify()['verdict'] == 'passed'
    assert all(sum(len(raw or b'') for raw in cache.values()) <= 1024 for cache in instances)
    path = run/'control/agent/v2/blobs'/old.sha256
    raw = path.read_bytes()
    path.write_bytes(b'!' + raw[1:])
    with pytest.raises(StateStoreError):
        reopen(run, audit_cache_dir=cache_dir)


@pytest.mark.parametrize('corrupt', [False, True])
def test_copied_prefix_reuses_verified_business_work_and_rechecks_bytes(tmp_path, corrupt):
    source, target, cache = tmp_path/'source', tmp_path/'target', tmp_path/'cache'
    validators = {'observing':observing_transition}
    with AgentStateStoreV2.create(source, codecs=CODECS, validators=validators,
            source_manifest={'fixture':'copied-prefix'}) as store:
        _, old = put(store, 1, text='external bytes ' * 10_000)
        head, _ = put(store, 2)
        audit = store.verify(audit_cache_dir=cache)
        assert audit['domain_replayed_events'] == 2
        store.copy_prefix_for_replay(target, head, audit_cache_dir=cache)
    if corrupt:
        path = target/'control/agent/v2/blobs'/old.sha256
        raw = path.read_bytes()
        path.write_bytes(b'!' + raw[1:])
        with pytest.raises(StateStoreError):
            AgentStateStoreV2.open(target, codecs=CODECS, validators=validators, writable=True,
                rebuild_projections=True, expected_head=head, audit_cache_dir=cache)
        return
    OBSERVED.clear()
    with AgentStateStoreV2.open(target, codecs=CODECS, validators=validators, writable=True,
            rebuild_projections=True, expected_head=head, audit_cache_dir=cache) as child:
        rebuilt = child.opening_audit['projection_rebuild']
        assert rebuilt['audit_mode'] == 'verified-prefix-plus-tail'
        assert rebuilt['domain_replayed_events'] == 0 and OBSERVED == []
        assert child.head() == head and child.opening_audit['verdict'] == 'passed'
        put(child, 3)
        tail = child.verify(audit_cache_dir=cache)
        assert tail['domain_replayed_events'] == 1 and OBSERVED == [(2, 2)]
        OBSERVED.clear()
        full = child.verify()
        assert full['domain_replayed_events'] == 3 and len(OBSERVED) == 3


def observing_transition(view, batch):
    if view.replaying:
        prior = view.version_ref('records', 'one')
        OBSERVED.append((view.state_ref.sequence, None if prior is None else prior.sequence))
    transition(view, batch)


def reject_all(view, batch):
    raise StateStoreError('new validator refuses history')


def accept_all(view, batch):
    pass


def linked_codec(value):
    if not isinstance(value, dict) or value.get('schema_version') != 'fixture.link/v1':
        raise StateStoreError('Invalid linked fixture')
    return value


def linked_transition(view, batch):
    for update in batch.updates:
        if update.collection == 'parents':
            child = view.read_linked_object(update.value, 'child')
            if child['number'] < 0:
                raise StateStoreError('Negative linked number')


def _cache_file(directory):
    files = list(directory.glob('*.json'))
    assert len(files) == 1
    return files[0]


def test_cache_checks_prefix_and_replays_every_tail_validator_with_historical_views(tmp_path):
    run, cache = tmp_path/'run', tmp_path/'cache'
    validators = dict(observing=observing_transition, original=transition)
    with AgentStateStoreV2.create(run, codecs=CODECS, validators=validators,
            source_manifest={'fixture': 'audit-prefix'}) as store:
        put(store, 1)
        put(store, 2)
        first = store.verify(audit_cache_dir=cache)
        assert first['audit_mode'] == 'full' and first['validator_entries'] == 4
        prefix = store.head()
        put(store, 3)
        final, _ = put(store, 4, terminal=True)
    OBSERVED.clear()
    progress = []
    with AgentStateStoreV2.open(run, codecs=CODECS, validators=validators, writable=True,
            audit_cache_dir=cache, audit_progress=progress.append) as store:
        report = store.opening_audit
        assert report['audit_mode'] == 'verified-prefix-plus-tail'
        assert report['verified_prefix'] == prefix.as_dict()
        assert report['integrity_scanned_events'] == 5
        assert report['domain_replayed_events'] == 2 and report['validator_entries'] == 4
        assert report['head'] == final.as_dict() and OBSERVED == [(2, 2), (3, 3)]
        assert report['phase_seconds']['events'] >= 0
        assert {r['phase'] for r in progress} >= {'snapshot', 'prefix_dependencies', 'events', 'projections', 'completed'}
        assert progress[0]['audit_mode'] == 'verified-prefix-plus-tail' and progress[0]['cache_reason'] == 'hit'
        # Explicit audit remains full even on a cache-opened store.
        OBSERVED.clear()
        full = store.verify()
        assert full['audit_mode'] == 'full' and full['validator_entries'] == 8
        assert full['cache']['status'] == 'disabled'
        assert full['head'] == report['head'] and full['projection_valid']
        assert OBSERVED == [(0, None), (1, 1), (2, 2), (3, 3)]


def test_persisted_cache_reopens_in_another_process(tmp_path):
    run, cache = tmp_path/'run', tmp_path/'cache'
    with create(run) as store:
        put(store, 1)
        store.verify(audit_cache_dir=cache)
    script = (
        'import json,sys; from pathlib import Path; '
        'sys.path.insert(0,sys.argv[1]); from test_agent_store_v2 import reopen; '
        's=reopen(Path(sys.argv[2]),audit_cache_dir=Path(sys.argv[3])); '
        'print(json.dumps(s.opening_audit)); s.close()'
    )
    result = subprocess.run([sys.executable, '-B', '-c', script, str(Path(__file__).parent),
        str(run), str(cache)], check=True, capture_output=True, text=True)
    report = json.loads(result.stdout)
    assert report['audit_mode'] == 'verified-prefix-plus-tail'
    assert report['domain_replayed_events'] == 0 and report['integrity_scanned_events'] == 2


@pytest.mark.parametrize('damage', ['old_object', 'blob', 'checkpoint', 'event', 'versions', 'current_sequence', 'missing_object', 'metadata'])
def test_cache_hit_never_hides_old_material_or_projection_damage(tmp_path, damage):
    run, cache = tmp_path/'run', tmp_path/'cache'
    with create(run) as store:
        _, old = put(store, 1, text='x'*70000 if damage == 'blob' else '')
        put(store, 2)
        put(store, 3)
        store.verify(audit_cache_dir=cache)
        prior_cache = _cache_file(cache).read_bytes()
        if damage == 'blob':
            store._blob_path(old.sha256).write_bytes(b'broken')
        elif damage == 'old_object':
            store._connection.execute('UPDATE objects SET payload=? WHERE digest=?', (b'{}', old.sha256))
        elif damage == 'missing_object':
            store._connection.execute('PRAGMA foreign_keys=OFF')
            store._connection.execute('DELETE FROM objects WHERE digest=?', (old.sha256,))
        elif damage == 'checkpoint':
            store._connection.execute('UPDATE checkpoints SET payload=? WHERE sequence=1', (b'{}',))
        elif damage == 'event':
            store._connection.execute('UPDATE events SET payload=? WHERE sequence=1', (b'{}',))
        elif damage == 'versions':
            store._connection.execute('DELETE FROM state_versions WHERE sequence=1')
        elif damage == 'metadata':
            store._connection.execute('UPDATE metadata SET payload=?', (canonical_bytes(
                dict(store._metadata, source_manifest={'changed': True})),))
        else:
            store._connection.execute('UPDATE current_state SET sequence=0')
        with pytest.raises(StateStoreError):
            store.verify(audit_cache_dir=cache)
        assert _cache_file(cache).read_bytes() == prior_cache
        with pytest.raises(StateStoreError):
            store.verify()


def test_cached_dependencies_include_hidden_linked_objects_and_external_blobs(tmp_path):
    run, cache = tmp_path/'run', tmp_path/'cache'
    codecs = [ObjectCodec('link', 'fixture.link/v1', linked_codec)]
    with AgentStateStoreV2.create(run, codecs=codecs, validators={'linked': linked_transition},
            source_manifest={'fixture': 'linked'}) as store:
        child = store.put_object('link', dict(schema_version='fixture.link/v1', number=1, text='x'*70000))
        for number in range(2):
            parent = store.put_object('link', dict(schema_version='fixture.link/v1',
                child=child.as_dict(), revision=number))
            store.commit(store.head(), CommitBatch((StateUpdate('parents', 'one', parent),)))
        store.verify(audit_cache_dir=cache)
        proof = json.loads(_cache_file(cache).read_bytes())['payload']
        assert child.as_dict() in proof['dependencies']
        # It is neither an update nor an audit_ref; only a validator reads it.
        assert all(child.as_dict() not in event['audit_refs'] for event in store.history())
        store._blob_path(child.sha256).write_bytes(b'corrupted historical dependency')
        with pytest.raises(StateStoreError, match='hash differs'):
            store.verify(audit_cache_dir=cache)


def test_well_formed_but_invalid_tail_is_rejected_by_both_modes(tmp_path):
    with create(tmp_path/'run') as store:
        put(store, 10)
        store.verify(audit_cache_dir=tmp_path/'cache')
        validators = store._validators
        store._validators = {name: accept_all for name in validators}
        put(store, 1)
        store._validators = validators
        for options in ({'audit_cache_dir': tmp_path/'cache'}, {}):
            with pytest.raises(StateStoreError, match='decreasing'):
                store.verify(**options)


@pytest.mark.parametrize('change', ['algorithm', 'validator', 'codec'])
def test_implementation_change_invalidates_cache_before_business_validation(tmp_path, monkeypatch, change):
    with create(tmp_path/'run') as store:
        put(store, 1)
        store.verify(audit_cache_dir=tmp_path/'cache')
        if change == 'algorithm':
            monkeypatch.setattr(audit_cache, 'ALGORITHM', 'new-audit-version')
            report = store.verify(audit_cache_dir=tmp_path/'cache')
            assert report['audit_mode'] == 'full' and report['cache']['reason'] == 'binding_changed'
            assert report['domain_replayed_events'] == 1
        elif change == 'validator':
            store._validators = {name: reject_all for name in store._validators}
            with pytest.raises(StateStoreError, match='new validator'):
                store.verify(audit_cache_dir=tmp_path/'cache')
        else:
            key = next(iter(store._codecs))
            codec = store._codecs[key]
            store._codecs[key] = ObjectCodec(codec.kind, codec.schema, linked_codec)
            with pytest.raises(StateStoreError, match='Invalid linked'):
                store.verify(audit_cache_dir=tmp_path/'cache')


def test_damaged_cache_is_explicit_miss_not_a_false_success(tmp_path):
    cache = tmp_path/'cache'
    with create(tmp_path/'run') as store:
        put(store, 1)
        store.verify(audit_cache_dir=cache)
        _cache_file(cache).write_bytes(b'{"passed":true}')
        report = store.verify(audit_cache_dir=cache)
        assert report['audit_mode'] == 'full' and report['cache']['reason'] == 'invalid_cache'
        assert report['domain_replayed_events'] == 1
        assert report['cache']['written']


def test_interrupted_audit_does_not_advance_cached_prefix(tmp_path):
    cache = tmp_path/'cache'
    with create(tmp_path/'run') as store:
        put(store, 1)
        store.verify(audit_cache_dir=cache)
        prior = _cache_file(cache).read_bytes()
        put(store, 2)
        def interrupt(row):
            if row['phase'] == 'events':
                raise KeyboardInterrupt('test interruption')
        with pytest.raises(KeyboardInterrupt):
            store.verify(audit_cache_dir=cache, audit_progress=interrupt)
        assert _cache_file(cache).read_bytes() == prior
        report = store.verify(audit_cache_dir=cache)
        assert report['domain_replayed_events'] == 1


def test_wrong_head_rollback_and_metadata_damage_do_not_reset_trusted_cache(tmp_path):
    cache = tmp_path/'cache'
    with create(tmp_path/'run') as store:
        old, _ = put(store, 1)
        put(store, 2)
        store.verify(audit_cache_dir=cache)
        with pytest.raises(StateStoreError, match='externally bound'):
            store.verify(audit_cache_dir=cache, expected_head=old)
        store._connection.execute('PRAGMA foreign_keys=OFF')
        store._connection.execute('DELETE FROM events WHERE sequence=2')
        with pytest.raises(StateStoreError, match='unchanged prefix'):
            store.verify(audit_cache_dir=cache)
    # A metadata change is data damage, not an implementation cache miss.
    with create(tmp_path/'other') as store:
        put(store, 1)
        store.verify(audit_cache_dir=cache)
        store._metadata = dict(store._metadata, source_manifest={'different': True})
        with pytest.raises(StateStoreError, match='audited metadata changed'):
            store.verify(audit_cache_dir=cache)


def test_cache_is_opt_in_external_and_not_checkpoint_inspection(tmp_path):
    run = tmp_path/'run'
    with create(run) as store:
        put(store, 1)
        assert store.verify()['cache']['status'] == 'disabled'
        for directory in (Path('relative-cache'), run, run/'cache'):
            with pytest.raises(StateStoreError, match='absolute|outside'):
                store.verify(audit_cache_dir=directory)
        with pytest.raises(StateStoreError, match='Checkpoint integrity'):
            store.verify(incremental=True, audit_cache_dir=tmp_path/'cache')
    with pytest.raises(StateStoreError, match='requires an opening audit'):
        reopen(run, audit_on_open=False, audit_cache_dir=tmp_path/'cache')


def test_repair_rename_publishes_only_this_process_verified_prefix(tmp_path):
    staging, target, cache = tmp_path/'staging', tmp_path/'final', tmp_path/'cache'
    with create(staging) as store:
        put(store, 1)
        with pytest.raises(StateStoreError, match='No completed local audit'):
            store.publish_audit_cache(cache, run_dir=target)
        store.verify(audit_cache_dir=cache)
    staging.rename(target)
    store.publish_audit_cache(cache, run_dir=target)
    assert len(list(cache.glob('*.json'))) == 1
    with reopen(target, audit_cache_dir=cache) as child:
        assert child.opening_audit['audit_mode'] == 'verified-prefix-plus-tail'
        assert child.opening_audit['domain_replayed_events'] == 0


def test_projection_rebuild_reuses_only_its_fully_checked_domain_replay(tmp_path):
    run, target, cache = tmp_path/'source', tmp_path/'copy', tmp_path/'cache'
    validators = dict(observing=observing_transition, original=transition)
    with AgentStateStoreV2.create(run, codecs=CODECS, validators=validators,
            source_manifest={'fixture': 'rebuild-once'}) as source:
        put(source, 1)
        put(source, 2)
        head = source.head()
        source.copy_prefix_for_replay(target, head)
    OBSERVED.clear()
    with AgentStateStoreV2.open(target, codecs=CODECS, validators=validators,
            writable=True, rebuild_projections=True, expected_head=head, audit_cache_dir=cache) as child:
        assert OBSERVED == [(0, None), (1, 1)]
        report = child.opening_audit
        assert report['audit_mode'] == 'verified-prefix-plus-tail'
        assert report['domain_replayed_events'] == 0
        rebuilt = report['projection_rebuild']
        assert rebuilt['audit_mode'] == 'full' and rebuilt['head'] == head.as_dict()
        assert rebuilt['domain_replayed_events'] == 2 and rebuilt['validator_entries'] == 4
        assert rebuilt['integrity_scanned_events'] == 6
        child._connection.execute('UPDATE current_state SET sequence=0')
        with pytest.raises(StateStoreError, match='Current projection'):
            child.verify(audit_cache_dir=cache)


def test_publication_refuses_unpublished_or_different_destination(tmp_path):
    cache, target = tmp_path/'cache', tmp_path/'target'
    with create(tmp_path/'source') as store:
        put(store, 1)
        store.verify(audit_cache_dir=cache)
        with pytest.raises(StateStoreError, match='completed repair destination'):
            store.publish_audit_cache(cache, run_dir=target)
        with create(target) as other:
            put(other, 1)
        with pytest.raises(StateStoreError, match='differs from the verified audit prefix'):
            store.publish_audit_cache(cache, run_dir=target)


def test_cli_exposes_cache_only_on_requested_commands():
    from edara.agent.cli import parser
    args = parser().parse_args(['research', 'resume', '--run-dir', 'D:/run'])
    assert args.audit_cache_dir is None
    args = parser().parse_args(['research', 'repair', 'apply', '--run-dir', 'D:/run',
        '--output', 'D:/child', '--preview', 'D:/preview.json', '--expected-state-ref', '{}',
        '--audit-cache-dir', 'D:/cache'])
    assert args.audit_cache_dir == Path('D:/cache')
    args = parser().parse_args(['research', 'model-capacity', 'apply', '--run-dir', 'D:/run',
        '--preview', 'D:/preview.json', '--expected-state-ref', '{}', '--reason', 'fixture'])
    assert args.audit_cache_dir is None


def test_capacity_apply_never_selects_weak_incremental_audit(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from edara.agent import cli, runtime, model_capacity
    preview = tmp_path/'preview.json'
    preview.write_text('{}', encoding='utf-8')
    captured = []
    @contextmanager
    def open_store(path, **options):
        captured.append(options)
        yield object()
    monkeypatch.setattr(runtime, 'open_store', open_store)
    monkeypatch.setattr(model_capacity, 'apply', lambda *a, **kw: {'fixture': True})
    for extra in ([], ['--audit-cache-dir', str(tmp_path/'cache')]):
        args = cli.parser().parse_args(['research', 'model-capacity', 'apply', '--run-dir', str(tmp_path/'run'),
            '--preview', str(preview), '--expected-state-ref', '{}', '--reason', 'fixture', *extra])
        cli.execute(args)
    assert all(row['writable'] and row['audit_on_open'] and not row.get('incremental_audit') for row in captured)
    assert captured[0]['audit_cache_dir'] is None and captured[1]['audit_cache_dir'] == tmp_path/'cache'


def test_native_repair_publishes_final_directory_cache_without_changing_source(tmp_path, monkeypatch):
    import hashlib
    import native_proposal_fixture as fixture
    from test_engineering_repair_native import interrupted_proposal, preview_for
    from edara.agent import engineering_repair
    source, _, sources = interrupted_proposal(tmp_path, monkeypatch)
    cache, target = tmp_path/'cache', tmp_path/'successor'
    with fixture.open_store(source) as store:
        original_bytes = hashlib.sha256(store.database_path.read_bytes()).hexdigest()
        preview = preview_for(store, sources)
        result = engineering_repair.apply(store, preview, target, created_at=fixture.NOW,
            audit_cache_dir=cache)
        assert result['prefix_audit']['audit_mode'] == 'verified-prefix-plus-tail'
        assert result['prefix_audit']['domain_replayed_events'] == 0
        assert result['prefix_audit']['projection_rebuild']['audit_mode'] == 'verified-prefix-plus-tail'
        assert result['prefix_audit']['projection_rebuild']['domain_replayed_events'] == 0
        assert result['source_audit']['verdict'] == 'passed'
        assert result['source_audit']['domain_replayed_events'] > 0
        assert result['audit']['audit_mode'] == 'verified-prefix-plus-tail'
        assert result['audit']['domain_replayed_events'] == 1
        assert hashlib.sha256(store.database_path.read_bytes()).hexdigest() == original_bytes
        duplicate = engineering_repair.apply(store, preview, tmp_path/'unused', created_at=fixture.NOW,
            audit_cache_dir=cache)
        assert duplicate['idempotent_reuse'] and duplicate['cache_audit']['domain_replayed_events'] == 0
    assert len(list(cache.glob('*.json'))) == 2  # Source and final destination.
    with AgentStateStoreV2.open(target, codecs=fixture.CODECS, validators=fixture.VALIDATORS,
            writable=True, audit_cache_dir=cache) as child:
        assert child.opening_audit['audit_mode'] == 'verified-prefix-plus-tail'
        assert child.opening_audit['domain_replayed_events'] == 0
        assert child.view().get('run_control', 'current')['status'] == 'paused'
        assert not child.view().references('subject_calls')


def test_full_runtime_cache_identity_survives_process_seeds_and_import_spelling(tmp_path):
    import os
    script = """
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from edara.agent import runtime, audit_cache
from edara.agent.store_v2 import AgentStateStoreV2
run,cache=Path(sys.argv[2]),Path(sys.argv[3])
options=dict(codecs=runtime.CODECS,validators=runtime.VALIDATORS)
if not run.exists():
    with AgentStateStoreV2.create(run,source_manifest={'fixture':'native-cache'},**options) as s:
        report=s.verify(audit_cache_dir=cache)
else:
    with AgentStateStoreV2.open(run,audit_cache_dir=cache,**options) as s:
        report=s.opening_audit
print(json.dumps(report))
"""
    source = Path(__file__).resolve().parents[1] / 'src'
    for seed, spelling in [('1', str(source)), ('2', source.as_posix()), ('97', str(source))]:
        result = subprocess.run([sys.executable, '-B', '-c', script, spelling,
            str(tmp_path/'run'), str(tmp_path/'cache')], env=dict(os.environ, PYTHONHASHSEED=seed),
            check=True, capture_output=True, text=True)
        report = json.loads(result.stdout)
        assert report['audit_mode'] == ('full' if seed=='1' else 'verified-prefix-plus-tail')
        assert report['domain_replayed_events'] == 0


def test_code_identity_preserves_nested_constants_and_executable_changes():
    from types import FunctionType
    def fixture():
        return lambda: ('a', frozenset({'b', 'c'}), -0.0, 1j, b'raw', Ellipsis)
    original = audit_cache._callable_identity(fixture)
    debug_only = FunctionType(fixture.__code__.replace(co_firstlineno=1), globals())
    assert audit_cache._callable_identity(debug_only) == original
    nested = next(c for c in fixture.__code__.co_consts if hasattr(c,'co_code'))
    changed = nested.replace(co_consts=tuple('changed' if c=='a' else c for c in nested.co_consts))
    code = fixture.__code__.replace(co_consts=tuple(changed if c is nested else c for c in fixture.__code__.co_consts))
    altered = FunctionType(code, globals())
    assert audit_cache._callable_identity(altered)['code_sha256'] != original['code_sha256']
