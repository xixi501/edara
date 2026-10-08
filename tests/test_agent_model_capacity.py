"""Explicit output-capacity authority never mutates saved requests or old views."""
from copy import deepcopy
import json

import pytest
import runtime_fixture as fixture
from edara.agent import cli, runtime, model_capacity as capacity, stage_checkpoints as checkpoints
from edara.agent.call_journal import ModelCallJournal
from edara.agent.model_budget_state import context_budget_for_role, model_budget_usage, read_model_authorization, repair_parameters
from edara.agent.run_control import run_status
from edara.agent.store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes
from edara.agent.task_state import CAPSULE_SCHEMA
from test_agent_recovery_cli import forbid_external_work


@pytest.fixture(autouse=True)
def stable_fixture_sources(monkeypatch):
    # Parallel development can edit unrelated modules during a multi-step fixture.
    # Freeze its declared package snapshot once; production restore still checks it.
    sources = runtime.package_sources()
    monkeypatch.setattr(runtime, 'package_sources', lambda:sources)


def profile():
    return dict(schema_version=capacity.PROFILE_SCHEMA, role='proposer', initial_max_tokens=32768,
                **capacity.CAPACITY, source_url='https://api.deepseek.com/quick_start/pricing',
                source_checked_on='2026-10-01', provider_max_output_tokens=393216)


def configured():
    config = fixture.configuration('evidence-prefix')
    # Exercise the actual legacy shape: no explicit context window or reserves.
    for name in ('model_context_window', 'output_reserve', 'safety_margin', 'context_batch_target'):
        config['roles']['proposer']['limits'].pop(name)
    return config


def create_task(tmp_path):
    topic = tmp_path / 'topic.md'
    topic.write_text('Study bounded output recovery.', encoding='utf-8')
    with runtime.create_run(tmp_path/'source', topic_path=topic, config=configured(),
                            target='evidence-prefix', ports_builder=fixture.build_ports) as original:
        for _ in range(40):
            original.loop.step(created_at=runtime.now(), policy_model=original.policy)
            if checkpoints.list_checkpoints(original.store):
                break
        else:
            pytest.fail('Fixture did not produce its initial parsed checkpoint.')
        original.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        sources = checkpoints.list_checkpoints(original.store)[-1]['sources']
        report = checkpoints.preview(original.store, checkpoints.change_template(sources,sources), sources)
        checkpoints.restore(original.store, report, tmp_path/'run', created_at=runtime.now())
    task = runtime.resume_run(tmp_path/'run', ports_builder=fixture.build_ports)
    task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
    return task


def grant(store):
    report = capacity.preview(store.view(), profile())
    return capacity.apply(store, report, expected_state_ref=store.head().as_dict(),
                          reason='Approved Proposer output envelope.', created_at=runtime.now())


def prepare_call(task, name, maximum):
    setting = runtime.stored_config(task.store)['roles']['proposer']
    invocations = task.store.view().references('skill_invocations')
    invocation = next(key for key, ref in invocations if task.store.view().read_object(ref)['invocation']['capability_id'] == 'literature.pdf.parse')
    task.context.bind_execution(invocation)
    context = task.context(task.store.view(), role='proposer', system='Return JSON.',
                           prompt='Capacity fixture.', identity=setting['identity'])
    task.context.bind_execution(None)
    return ModelCallJournal(task.store).prepare(invocation+':model:proposer:'+name, context,
        parameters=dict(setting['parameters'], max_tokens=maximum))


def complete_call(task, name, maximum):
    journal = ModelCallJournal(task.store)
    key = prepare_call(task, name, maximum)
    journal.dispatch(key)
    journal.save_response(key, b'{"fixture":true}',
        usage=dict(input_tokens=10, output_tokens=maximum, total_tokens=10+maximum))
    journal.commit_science(key, (StateUpdate('capacity_fixture_results', key,
        task.store.view().reference('task', 'root')),))
    return key


def test_capacity_cli_preserves_history_and_same_branch_reopen(tmp_path, monkeypatch, capsys):
    with create_task(tmp_path) as task:
        path, original = task.store.run_dir, task.store.head()
        config = runtime.stored_config(task.store)
        saved_calls = task.store.view().references('model_calls')
        before = read_model_authorization(task.store.view())
        old_budget = context_budget_for_role(task.store.view(), 'proposer')
    profile_path, report_path = tmp_path/'profile.json', tmp_path/'preview.json'
    profile_path.write_text(json.dumps(profile()), encoding='utf-8')
    forbid_external_work(monkeypatch)
    assert cli.main(['research', 'model-capacity', 'preview', '--run-dir', str(path),
                     '--profile', str(profile_path), '--output', str(report_path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['source_state_ref'] == original.as_dict() and report['automatic_dispatch'] is False
    assert cli.main(['research', 'model-capacity', 'apply', '--run-dir', str(path),
                     '--preview', str(report_path), '--expected-state-ref', json.dumps(original.as_dict()),
                     '--reason', 'Apply the reviewed profile.']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['active'] and result['inherited_on_restore'] is False
    with runtime.open_store(path, writable=True) as store:
        head = store.head()
        assert runtime.stored_config(store) == config
        assert read_model_authorization(store.view(original)) == before
        assert context_budget_for_role(store.view(original), 'proposer') == old_budget
        effective = read_model_authorization(store.view())
        assert effective['roles']['policy'] == before['roles']['policy']
        assert effective['roles']['scientific_reviewer'] == before['roles']['scientific_reviewer']
        assert effective['roles']['proposer'] == dict(before['roles']['proposer'], **capacity.CAPACITY)
        assert context_budget_for_role(store.view(), 'proposer')['input_limit'] == 120000
        settings = capacity.effective_role_settings(store.view(), config)
        assert settings['proposer']['parameters'] == config['roles']['proposer']['parameters']
        assert settings['proposer']['limits']['request_output_token_bound'] == 131072
        assert run_status(store.view(), fast=True)['model_output_capacity']['active']
        assert grant(store)['state_ref'] == head.as_dict()
        assert store.head() == head and store.verify()['verdict'] == 'passed'
        assert store.view().references('model_calls') == saved_calls
        assert not store.view().references('subject_calls')


@pytest.mark.parametrize('failure', ['stale', 'tampered', 'blank_reason', 'running', 'pending', 'overwrite'])
def test_capacity_rejects_changed_authority_or_active_work(tmp_path, failure):
    with create_task(tmp_path) as task:
        store = task.store
        report = capacity.preview(store.view(), profile())
        expected, reason = store.head().as_dict(), 'Explicit authorization.'
        if failure == 'stale':
            expected['sha256'] = 'f'*64
        elif failure == 'tampered':
            report['after']['max_output_tokens'] += 1
        elif failure == 'blank_reason':
            reason = ' '
        elif failure in {'running', 'pending'}:
            task.loop.resume(created_at=runtime.now(), verify=False)
            if failure == 'pending':
                prepare_call(task, 'pending-output', 32768)
                task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
            expected = store.head().as_dict()
            report['source_state_ref'] = expected
        else:
            grant(store)
            ref, body = capacity.current_grant(store.view())
            body = dict(body, source_state_ref=store.head().as_dict())
            changed = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
        before = store.head()
        with pytest.raises(StateStoreError):
            if failure == 'overwrite':
                store.commit(before, CommitBatch((StateUpdate(capacity.COLLECTION, body['scope_id'], changed),)))
            else:
                capacity.apply(store, report, expected_state_ref=expected, reason=reason, created_at=runtime.now())
        assert store.head() == before
        assert len(store.view().references(capacity.COLLECTION)) == (1 if failure == 'overwrite' else 0)


@pytest.mark.parametrize('field,value', [('role','policy'), ('initial_max_tokens',65536),
    ('request_output_token_bound',262144), ('model_context_window',2097152),
    ('request_options',{}), ('source_url',{}), ('source_url','http://provider.invalid/docs')])
def test_capacity_profile_cannot_expand_other_permissions(field, value):
    changed = dict(profile(), **{field:value})
    with pytest.raises(StateStoreError):
        capacity.validate_profile(changed)


def test_new_repairs_grow_but_old_unknown_request_reservation_stays_fixed(tmp_path, monkeypatch):
    with create_task(tmp_path) as task:
        original_head = task.store.head()
        grant(task.store)
        task.loop.resume(created_at=runtime.now(), verify=False)
        first = complete_call(task, 'output-32k', 32768)
        parameters = runtime.stored_config(task.store)['roles']['proposer']['parameters']
        monkeypatch.setattr('edara.agent.model_transport.read_provider_delivery',
                            lambda *args, **kwargs: ({'choices':[{'finish_reason':'length'}]}, None))
        assert repair_parameters(task.store.view(), parameters, role='proposer',
                                 feedback={'call_ids':[first]})['max_tokens'] == 65536
        second = complete_call(task, 'output-64k', 65536)
        assert repair_parameters(task.store.view(), parameters, role='proposer',
                                 feedback={'call_ids':[second]})['max_tokens'] == 131072
        third = complete_call(task, 'output-128k', 131072)
        assert repair_parameters(task.store.view(), parameters, role='proposer',
                                 feedback={'call_ids':[third]})['max_tokens'] == 131072
        pending = prepare_call(task, 'unknown-output-32k', 32768)
        ModelCallJournal(task.store).dispatch(pending)
        used = model_budget_usage(task.store.view())['proposer']
        assert used['output_tokens'] == 32768+65536+131072+32768 and used['unknown_usage_calls'] == 1
        request = task.store.view().read_object(ObjectRef.parse(task.store.view().get('model_calls', pending)['request_ref']))
        assert request['parameters'] == parameters
        assert read_model_authorization(task.store.view(original_head))['roles']['proposer']['request_output_token_bound'] == 32768
        with pytest.raises(StateStoreError, match='token reservation'):
            prepare_call(task, 'output-too-large', 131073)
        assert task.store.verify()['verdict'] == 'passed'


def test_restore_replays_large_calls_without_inheriting_branch_grant(tmp_path, monkeypatch):
    with create_task(tmp_path) as task:
        grant(task.store)
        task.loop.resume(created_at=runtime.now(), verify=False)
        calls = [complete_call(task, 'retained-'+str(amount), amount) for amount in (65536,131072)]
        for _ in range(80):
            state = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            points = checkpoints.list_checkpoints(task.store)
            if points and points[-1]['stage'] == 'atoms_reviewed':
                break
            assert state['status'] == 'running', state
        else:
            pytest.fail('Fixture did not reach its stable checkpoint.')
        task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        sources = checkpoints.list_checkpoints(task.store)[-1]['sources']
        report = checkpoints.preview(task.store, checkpoints.change_template(sources,sources), sources)
        assert report['selected']['stage'] == 'atoms_reviewed'
        destination = tmp_path/'restored'
        monkeypatch.setattr(runtime, 'package_sources', lambda:sources)
        checkpoints.restore(task.store, report, destination, created_at=runtime.now())
    with runtime.open_store(destination, writable=True) as store:
        # The old capsule exists in the retained prefix, but its old scope is inactive.
        assert len(store.view().references(capacity.COLLECTION)) == 1
        assert not capacity.status(store.view())['active']
        assert read_model_authorization(store.view())['roles']['proposer']['request_output_token_bound'] == 32768
        assert all(store.view().get('model_calls', key)['phase'] == 'committed' for key in calls)
        assert store.verify()['verdict'] == 'passed'
        grant(store)
        assert capacity.status(store.view())['active']
        assert len(store.view().references(capacity.COLLECTION)) == 2
        assert store.verify()['verdict'] == 'passed'


def test_capacity_cannot_modify_an_original_run(tmp_path):
    from test_agent_recovery_cli import create_paused
    path, head, _ = create_paused(tmp_path)
    with runtime.open_store(path, writable=True) as store:
        with pytest.raises(StateStoreError, match='checkpoint continuation'):
            capacity.preview(store.view(), profile())
        assert store.head().as_dict() == head
        assert capacity.current_grant(store.view()) is None
