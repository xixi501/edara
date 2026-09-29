"""CLI controls bind real store state without rerunning a complete study."""
import json
import uuid

import pytest
import runtime_fixture as fixture
from edara.agent import cli, runtime, model_recovery as recovery, stage_boundary as boundary
from edara.agent.native_loop import NativeResearchLoop
from edara.llm.client import LLMClient


def create_paused(tmp_path):
    topic = tmp_path / 'topic.md'
    topic.write_text('# Offline control fixture\nStudy bounded error correction.\n', encoding='utf-8')
    config = fixture.configuration('evidence-prefix')
    config['model_call_recovery'] = dict(recovery.DEFAULT_POLICY)
    path = tmp_path / 'run'
    with runtime.create_run(path, topic_path=topic, config=config, target='evidence-prefix',
                            ports_builder=fixture.build_ports) as task:
        task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        expected = task.store.head().as_dict()
        config_ref = task.store.view().get('task', 'root')['config_capsule']
    return path, expected, config_ref


def forbid_external_work(monkeypatch, *, control_only=True):
    def forbidden(*args, **kwargs):
        raise AssertionError('Operator controls must not contact a model or provider.')
    monkeypatch.setattr(LLMClient, '_open_live', forbidden)
    if control_only:
        monkeypatch.setattr(runtime, 'build_live_ports', forbidden)
        monkeypatch.setattr(runtime, 'create_context', forbidden)


def invoke(capsys, action, path, expected, *extra):
    code = cli.main(['research', *action, '--run-dir', str(path),
                     '--expected-state-ref', json.dumps(expected), *extra])
    return code, json.loads(capsys.readouterr().out)


def assert_no_calls(store):
    assert not store.view().references('model_calls')
    assert not store.view().references('subject_calls')
    assert not store.view().references('network_operations')


def test_cli_recovery_enable_persists_authority_without_resume_or_refresh(tmp_path, monkeypatch, capsys):
    path, expected, config_ref = create_paused(tmp_path)
    forbid_external_work(monkeypatch)
    args = ['--reason', 'Enable the approved bounded recovery policy.']
    code, result = invoke(capsys, ['recovery', 'enable'], path, expected, *args)
    assert code == 0 and result['policy'] == recovery.AUTOMATIC_POLICY
    with runtime.open_store(path) as store:
        enabled = store.head()
        assert enabled.as_dict() == result['state_ref'] and enabled.as_dict() != expected
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert store.view().get('task', 'root')['config_capsule'] == config_ref
        assert len(store.view().references('model_recovery')) == 1
        assert_no_calls(store)
    # Reusing the old approval is stale, even though enabling again is idempotent
    # when the operator supplies the now-current full StateRef.
    code, result = invoke(capsys, ['recovery', 'enable'], path, expected, *args)
    assert code == 1 and 'changed' in result['message']
    code, result = invoke(capsys, ['recovery', 'enable'], path, enabled.as_dict(), *args)
    assert code == 0 and result['state_ref'] == enabled.as_dict()
    with runtime.open_store(path) as store:
        assert store.head() == enabled and len(store.view().references('model_recovery')) == 1
        assert_no_calls(store)
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('failure', ['run_id', 'sequence', 'sha256', 'missing_sequence', 'blank_reason'])
def test_cli_recovery_rejects_bad_authority_before_state_change(tmp_path, monkeypatch, capsys, failure):
    path, expected, _ = create_paused(tmp_path)
    forbid_external_work(monkeypatch)
    bad = dict(expected)
    reason = 'Approved policy enable.'
    if failure == 'run_id':
        bad['run_id'] = str(uuid.uuid4())
    elif failure == 'sequence':
        bad['sequence'] += 1
    elif failure == 'sha256':
        bad['sha256'] = 'f' * 64
    elif failure == 'missing_sequence':
        bad.pop('sequence')
    else:
        reason = '  '
    code, result = invoke(capsys, ['recovery', 'enable'], path, bad, '--reason', reason)
    assert code == 1 and result['error_type'] == 'StateStoreError'
    with runtime.open_store(path) as store:
        assert store.head().as_dict() == expected
        assert not store.view().references('model_recovery')
        assert recovery.policy(store.view()) == recovery.DEFAULT_POLICY
        assert_no_calls(store)


def reviewed_design_projection(store):
    # Scientific production and stale-evidence checking have their own real
    # pipeline tests. This fixed projection isolates CLI release authority.
    return dict(execution_card_sha256='b' * 64, execution_id='fixture-reviewed-design',
                producer_ref=store.view().reference('task', 'root').as_dict(),
                state_ref=store.head().as_dict(), oracle=dict(supported=True, reason='supported'))


def test_cli_stage_release_binds_card_and_state_without_resuming(tmp_path, monkeypatch, capsys):
    path, _, _ = create_paused(tmp_path)
    with runtime.open_store(path, writable=True) as store:
        boundary.arm(store, created_at=runtime.now())
        expected = store.head().as_dict()
        design = reviewed_design_projection(store)
    monkeypatch.setattr(boundary, 'current_design', lambda view:design)
    forbid_external_work(monkeypatch)
    extra = ['--reason', 'The exact reviewed design is approved.']
    code, result = invoke(capsys, ['stage', 'release'], path, expected,
                          '--execution-card-sha256', 'a' * 64, *extra)
    assert code == 1 and 'current execution card' in result['message']
    with runtime.open_store(path) as store:
        assert store.head().as_dict() == expected and boundary.status(store.view())['state'] == 'awaiting_release'
    code, result = invoke(capsys, ['stage', 'release'], path, expected,
                          '--execution-card-sha256', design['execution_card_sha256'], *extra)
    assert code == 0 and result['state'] == 'released'
    with runtime.open_store(path) as store:
        released = store.head()
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert len(store.view().references(boundary.COLLECTION)) == 2
        boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
        assert_no_calls(store)
    code, result = invoke(capsys, ['stage', 'release'], path, expected,
                          '--execution-card-sha256', design['execution_card_sha256'], *extra)
    assert code == 1 and 'changed' in result['message']
    code, result = invoke(capsys, ['stage', 'release'], path, released.as_dict(),
                          '--execution-card-sha256', design['execution_card_sha256'], *extra)
    assert code == 0 and result['state'] == 'released'
    with runtime.open_store(path) as store:
        assert store.head() == released
        assert_no_calls(store)
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('failure', ['no_design', 'unsupported_oracle'])
def test_cli_stage_release_cannot_bypass_design_admission(tmp_path, monkeypatch, capsys, failure):
    path, _, _ = create_paused(tmp_path)
    with runtime.open_store(path, writable=True) as store:
        boundary.arm(store, created_at=runtime.now())
        expected = store.head().as_dict()
        design = reviewed_design_projection(store)
    if failure == 'unsupported_oracle':
        design['oracle'] = dict(supported=False, reason='unsupported_metric_definition')
        monkeypatch.setattr(boundary, 'current_design', lambda view:design)
    forbid_external_work(monkeypatch)
    code, result = invoke(capsys, ['stage', 'release'], path, expected,
        '--execution-card-sha256', design['execution_card_sha256'], '--reason', 'Cannot override scientific admission.')
    assert code == 1
    assert ('Analysis capability' if failure == 'unsupported_oracle' else 'No current reviewed design') in result['message']
    with runtime.open_store(path) as store:
        assert store.head().as_dict() == expected
        assert len(store.view().references(boundary.COLLECTION)) == 1
        assert_no_calls(store)


def test_cli_resume_until_arms_real_boundary_before_loop_resume(tmp_path, monkeypatch, capsys):
    path, _, config_ref = create_paused(tmp_path)
    forbid_external_work(monkeypatch, control_only=False)
    monkeypatch.setattr(runtime, 'build_live_ports', fixture.build_ports)
    order = []
    actual_resume = NativeResearchLoop.resume
    def resume_spy(self, **kwargs):
        state = boundary.status(self.store.view())
        assert state['enabled'] and state['until'] == 'design_ready'
        assert state['state'] == 'waiting_for_design'
        assert self.store.view().get('run_control', 'current')['status'] == 'paused'
        order.append('armed_before_resume')
        return actual_resume(self, **kwargs)
    def bounded_run(self, **kwargs):
        assert boundary.status(self.store.view())['enabled']
        assert self.store.view().get('run_control', 'current')['status'] == 'running'
        order.append('running_with_boundary')
        return self.pause(created_at=runtime.now(), reason_code='user_paused')
    monkeypatch.setattr(NativeResearchLoop, 'resume', resume_spy)
    monkeypatch.setattr(NativeResearchLoop, 'run', bounded_run)
    assert cli.main(['research', 'resume', '--run-dir', str(path), '--until', 'design_ready']) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'paused' and order == ['armed_before_resume', 'running_with_boundary']
    with runtime.open_store(path) as store:
        assert boundary.status(store.view())['until'] == 'design_ready'
        assert len(store.view().references(boundary.COLLECTION)) == 1
        assert store.view().get('task', 'root')['config_capsule'] == config_ref
        assert_no_calls(store)
        assert store.verify()['verdict'] == 'passed'
