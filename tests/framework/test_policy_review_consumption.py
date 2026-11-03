"""Resume the original paid Review through Policy, admission, R1 and outcome."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution import shape_recovery
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.review_output_recovery import pending_review_recovery, complete_review_recovery
from edara.framework.research.fake import FakeStageClient
from tests.framework.policy_test_control import ControlledPolicyLoop
from tests.framework.test_author_review_routing import enable
from tests.framework.test_execution_operations import _raw
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher, choose_design_action
from tests.framework.test_provider_context_rejection import _raw as rejected, _envelope
from tests.framework.test_research_recovery import _live_suite
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, idea_request


@pytest.mark.parametrize('verdict,review_status', [('partial', 'needs_revision'), ('insufficient', 'insufficient'), ('pass', 'pass')])
def test_original_pending_review_reuses_admission_caches_and_immutable_outcome(research, monkeypatch, verdict, review_status):
    db, scientific, contract = research
    enable(scientific)
    idea = scientific.create_version(idea_request(contract))
    reviewers = _live_suite(db)[:1]
    config = {'fixture_model_config': _profile().model_dump(mode='json')}
    sent = []
    async def send(prepared, profile):
        material = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(material)
        if material.get('mode') == 'schema_repair':
            if material['correction_number'] == 1:
                return rejected(prepared, _envelope())
            value = {'repairs': [{'field': s['field'], 'operation': s['operation'], 'value': 'e1'}
                                 for s in material['repair_specification']]}
        else:
            value = FakeStageClient(db).response(material)
            value['items']['grounding'].update(verdict=verdict, reason='Keep the original independent judgment.',
                required_changes=[] if verdict == 'pass' else ['Address the missing condition.'], evidence_ids=['foreign'])
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    capacity = shape_recovery._capacity
    interrupted = []
    def interrupt(conn, origin, number):
        if number == 2 and not interrupted:
            interrupted.append(number)
            raise FrameworkError('fixture_restart', 'Restart before the remaining correction slot')
        return capacity(conn, origin, number)
    class PauseAfterPending(ControlledPolicyLoop):
        def _complete_research_step(self, science, step, decision, result, observation, **kwargs):
            value = super()._complete_research_step(science, step, decision, result, observation, **kwargs)
            if result.get('review_status') in {'pending', 'unavailable'}:
                state = self.runtime.get_execution(self.execution_id)
                self.runtime.control(self.execution_id, 'pause', expected_control_revision=state['control_revision'],
                    idempotency_key='pause-pending-consumer', reason='Offline restart after original outcome publication')
            return value
    policy = ObservingPolicy(choose_design_action)
    dispatcher = TracingDispatcher(db.path.parent, mode='live', reviewers=reviewers)
    loop = PauseAfterPending(db.path.parent, policy, dispatcher, mode='live', execute=True,
        audit_model=policy, max_steps=1, budget_microusd=300_000, config=config)
    with monkeypatch.context() as patch:
        patch.setattr(shape_recovery, '_capacity', interrupt)
        first = loop.run()
    assert first['status'] == 'paused', first
    step = dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=? AND action=?',
                            (loop.run_id, 'review_version')))
    assert step['status'] == 'done' and pending_review_recovery(db.conn, step)
    original_outcome = dict(db.fetchone('SELECT * FROM policy_science_outcomes WHERE step_id=?', (step['step_id'],)))
    admissions = [tuple(r) for r in db.fetchall('SELECT * FROM policy_science_admissions')]
    history = [tuple(r) for r in db.fetchall('SELECT * FROM research_review_attempts')]
    budget = RuntimeService(db.conn).budget()
    assert len(sent) == 2 and budget['unknown_hold_microusd'] > 0
    with monkeypatch.context() as patch:
        patch.setattr(shape_recovery, 'preview', lambda *a: {'remaining_attempts': 0})
        assert not pending_review_recovery(db.conn, step)
    with monkeypatch.context() as patch:
        patch.setattr(type(scientific), 'review_binding', lambda *a, **k: {'different': 'materials'})
        assert not pending_review_recovery(db.conn, step)
    changed = {**step, 'result_json': json.dumps({**json.loads(step['result_json']), 'bundle_id': 'foreign'})}
    assert not pending_review_recovery(db.conn, changed)
    runtime = RuntimeService(db.conn)
    state = runtime.get_execution(loop.execution_id)
    runtime.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
                    idempotency_key='resume-original-review')
    resumed = TracingDispatcher(db.path.parent, mode='live', reviewers=reviewers)
    result = ControlledPolicyLoop(db.path.parent, policy, resumed, mode='live', execute=True, audit_model=policy,
        max_steps=1, budget_microusd=300_000, config=config, run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert result['status'] == 'paused', result
    final = dict(db.fetchone('SELECT * FROM policy_steps WHERE step_id=?', (step['step_id'],)))
    output = json.loads(final['result_json'])
    assert output['review_status'] == review_status, output
    assert output['eligibility']['qualification'] == {'pass': 'eligible', 'partial': 'ineligible', 'insufficient': 'undetermined'}[verdict]
    assert len(policy.observations) == 1 and len(sent) == 3
    assert [tuple(r) for r in db.fetchall('SELECT * FROM policy_science_admissions')] == admissions
    assert dict(db.fetchone('SELECT * FROM policy_science_outcomes WHERE step_id=?', (step['step_id'],))) == original_outcome
    assert [tuple(r) for r in db.fetchall('SELECT * FROM research_review_attempts')][:len(history)] == history
    assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] == budget['unknown_hold_microusd']
    assert not pending_review_recovery(db.conn, final)
    assert pending_review_recovery(db.conn, step)  # Publication-before-consumer crash is locally recoverable.
    completion = output['outcome']['recovery_completion']
    assert completion['reset_recovery_count'] is False and completion['review_status'] == review_status
    from edara.framework.policy.science import PolicyScienceService
    projected = PolicyScienceService(db.conn).progress()['outcomes'][0]
    assert projected['execution_result'] == 'success' and projected['independently_checked']
    assert projected['scientific_round_id'] == json.loads(original_outcome['data_json'])['scientific_round_id']
    window = PolicyScienceService(db.conn)._window_progress(projected['strategy_window_id'])
    assert window['completed_checked_rounds'] == 1
    if verdict != 'pass':
        assert window['no_progress_streak'] == 1
    decision = json.loads(step['decision_json'])
    assert complete_review_recovery(db.conn, step, decision, {k:v for k,v in output.items() if k != 'outcome'})['recovery_completion'] == completion
    with pytest.raises(FrameworkError, match='original admission'):
        complete_review_recovery(db.conn, step, decision, {**output, 'bundle_id': 'foreign'})


@pytest.mark.parametrize('fault', ['empty', 'null', 'unknown'])
def test_failed_original_correction_stops_without_local_review_recovery_spin(research, monkeypatch, fault):
    import base64
    import httpx
    from edara.framework.execution.correction import _history
    from edara.framework.execution.operations import OperationService
    db, scientific, contract = research
    enable(scientific)
    idea = scientific.create_version(idea_request(contract))
    reviewers = _live_suite(db)[:1]
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(packet)
        if packet.get('mode') == 'schema_repair':
            if fault == 'unknown':
                raise httpx.ReadTimeout('The original correction response was lost')
            raw = _raw(prepared, content='')
            return raw.model_copy(update={'body_base64':base64.b64encode(b'null').decode()}) if fault == 'null' else raw
        value = FakeStageClient(db).response(packet)
        value['items']['grounding'].update(verdict='partial', reason='Keep this scientific objection.',
            required_changes=['Provide the missing evidence.'], evidence_ids=['foreign'])
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-correction-readiness')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    class FailOnSpin(ControlledPolicyLoop):
        def _step(self, number):
            if number in self._fixture_steps:
                raise AssertionError('Unavailable correction re-entered the same Policy step')
            return super()._step(number)
    policy = ObservingPolicy(choose_design_action)
    loop = FailOnSpin(db.path.parent, policy,
        TracingDispatcher(db.path.parent, mode='live', reviewers=reviewers),
        mode='live', execute=True, audit_model=policy, max_steps=1, budget_microusd=300_000,
        config={'fixture_model_config':_profile().model_dump(mode='json')})
    result = loop.run()
    assert result['status'] == 'paused', result  # Finite fixture pauses before another Policy decision.
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='review_version'"))
    output = json.loads(step['result_json'])
    if fault == 'empty':
        assert step['status'] == 'isolated' and 'exhausted' in step['error']
    else:
        assert output['review_status'] in {'pending', 'unavailable'}
    assert scientific.eligibility(idea['version_id'])['qualification'] != 'eligible'
    original = db.fetchone("SELECT call_id FROM calls WHERE kind='research_reviewer'")[0]
    count = len(_history(db.conn, original))
    assert count == (2 if fault == 'empty' else 1)
    assert len(sent) == count + 1
    before = {t:[tuple(r) for r in db.fetchall('SELECT * FROM '+t)] for t in
        ('calls','execution_attempts','execution_processing','policy_science_outcomes','research_review_attempts')}
    budget = RuntimeService(db.conn).budget()
    for _ in range(2):
        assert not pending_review_recovery(db.conn, step)
    assert {t:[tuple(r) for r in db.fetchall('SELECT * FROM '+t)] for t in before} == before
    assert RuntimeService(db.conn).budget() == budget
    if fault != 'empty':
        assert budget['unknown_hold_microusd'] > 0
        assert shape_recovery.preview(db.conn, original)['status'] in {'blocked','waiting_original_correction'}
    else:
        assert shape_recovery.preview(db.conn, original)['remaining_attempts'] == 0
        assert len(OperationService(db.conn).get(original)['attempts']) == 1
