"""Independent frozen opinions recover without sharing their siblings' slots."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database, now
from edara.framework.policy import failure_recovery as recovery
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.entrypoints import start_job
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import create_bundle, get_bundle, recover_bundle, run_bundle
from tests.framework.test_execution_operations import _raw
from tests.framework.test_research_recovery import _live_suite
from tests.framework.test_research_reviews import _inputs
from tests.framework.test_research_versions import research, idea_request


def _view():
    return {'topic_core': {'round_id': 'round'}, 'research': {'artifacts': [
        {'version_id': 'version-1', 'content_hash': 'a' * 64,
         'dependencies': [], 'eligibility': {'review_completed': False, 'completed_reviewers': 0}}]}}


def _step(db, job, view):
    decision = {'action': 'review_version', 'target_version': 'version-1'}
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
               "observation_json,action,decision_json,status,created_at,action_job_id) "
               "VALUES('review-step','fixture',1,'review-step','fixture',?,'review_version',?,'running',?,?)",
               (json.dumps(view), json.dumps(decision), now(), job))
    db.conn.commit()
    return decision


@pytest.mark.parametrize('verdict,expected', [('pass', 'pass'), ('insufficient', 'insufficient')])
@pytest.mark.parametrize('legacy_exhaustion', [False, True])
def test_three_reviewers_repair_and_recover_paid_originals(tmp_path, monkeypatch, verdict, expected, legacy_exhaustion):
    db = Database(tmp_path / 'research.db'); ensure_schema(db)
    sent = []
    async def send(prepared, profile):
        request = json.loads(prepared.body['messages'][-1]['content'])
        if request.get('correction_number'):
            sent.append('correction')
            assert 'previous_output' not in request and 'original_output' not in request
            specs = request['repair_specification']
            assert specs and all(s['field'].startswith('/items/grounding/evidence_ids/') for s in specs)
            output = {'repairs': [{'field': s['field'], 'operation': 'set', 'value': 'ev-1'} for s in specs]}
        else:
            sent.append('review')
            output = FakeStageClient(db, verdict).response(request)
            output['items']['grounding']['evidence_ids'] = ['foreign-source']
        return _raw(prepared, content=json.dumps(output))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    allowance = recovery.correction_allowance
    def historical_allowance(conn, operation):
        if len([x for x in sent if x == 'correction']) == 2:
            return 0
        return allowance(conn, operation)
    if legacy_exhaustion:
        monkeypatch.setattr(recovery, 'correction_allowance', historical_allowance)
    view = _view()
    with execution_scope(db, kind='fixture', config={}, budget_microusd=100_000):
        action = start_job(db, kind='policy_review_version', phase='research', payload={})
        decision = _step(db, action, view)
        with job_scope(db, action):
            reviewers = _live_suite(db)
            _, packet, binding, policy = _inputs(db, stage='proposal', reviewers=reviewers)
            policy.update(mode='live', budget_microusd=100_000)
            bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage='proposal', policy=policy)
            result = run_bundle(db, bundle_id, reviewers)
            if legacy_exhaustion:
                assert result['status'] == 'unavailable'
                failure = recovery.capture(db.conn, decision, view,
                    FrameworkError('output_contract_blocked', 'Historical shared action allowance exhausted'),
                    job_id=action, step_id='review-step')
                assert failure['model_rounds_used'] == 2
            else:
                assert result['status'] == expected
    before = {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] for table in
              ('research_review_attempts', 'execution_raw_responses', 'execution_settlements', 'execution_commands')}
    original_calls = db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_reviewer'")['n']
    spent = RuntimeService(db.conn).budget()['settled_cost_microusd']
    db.close(); db = Database(tmp_path / 'research.db')
    monkeypatch.setattr(recovery, 'correction_allowance', allowance)
    with execution_scope(db, kind='recovery', config={}, budget_microusd=100_000):
        if legacy_exhaustion:
            progress = deepcopy(view)
            progress['research']['artifacts'][0]['eligibility']['completed_reviewers'] = 2
            assert recovery.current(db.conn, progress)[0]['remaining_model_rounds'] == 0
            result = recover_bundle(db, bundle_id, reviewers=_live_suite(db), retry_not_sent=True)
            assert result['status'] == expected
        sends_before = list(sent)
        assert run_bundle(db, bundle_id, _live_suite(db))['status'] == expected
        assert sent == sends_before
    assert sent.count('review') == original_calls == 3
    assert sent.count('correction') == 3
    assert all(a['status'] == 'complete' for a in get_bundle(db.conn, bundle_id)['attempts'])
    assert RuntimeService(db.conn).budget()['settled_cost_microusd'] >= spent
    for table, prior in before.items():
        current = [dict(r) for r in db.fetchall('SELECT * FROM ' + table)]
        assert all(value in current for value in prior), table
    for r in db.fetchall("SELECT call_id FROM calls WHERE kind='research_reviewer'"):
        assert allowance(db.conn, OperationService(db.conn).get(r['call_id'])) == 1
    db.close()


def test_historical_failure_basis_ignores_progress_only_after_frozen_hash_verification(tmp_path):
    db = Database(tmp_path / 'research.db'); ensure_schema(db)
    view = _view(); changed = deepcopy(view)
    changed['research']['artifacts'][0]['eligibility'] = {'completed_reviewers': 2, 'review_bundle_id': 'bundle'}
    with execution_scope(db, kind='fixture', config={}, budget_microusd=100_000) as execution:
        job = start_job(db, kind='fixture', phase='research', payload={})
        decision = _step(db, job, view); task = recovery.subject(decision)
        assert recovery.basis(view, task) == recovery.basis(changed, task)
        legacy = {'failure_id': 'legacy-failure', 'task': task, 'basis': recovery.basis(view, task, include_progress=True),
                  'job_id': job, 'step_id': 'review-step', 'phase': 'dispatch',
                  'next_action': 'isolate_and_replan', 'model_rounds_used': 2, 'remaining_model_rounds': 0}
        with db.conn:
            RuntimeService(db.conn)._receipt('legacy-failure', legacy, 'task_failure', execution['execution_id'], legacy)
        assert recovery.current(db.conn, changed) == [legacy]
        assert not recovery.matching(db.conn, {**legacy, 'basis': 'forged'}, changed, task)
        changed['research']['artifacts'][0]['content_hash'] = 'new-material'
        assert not recovery.current(db.conn, changed)
        assert json.loads(db.fetchone("SELECT result_json FROM execution_commands WHERE idempotency_key='legacy-failure'")['result_json']) == legacy
    db.close()


def test_exhausted_reviewer_does_not_gain_slots_on_restart(tmp_path, monkeypatch):
    db = Database(tmp_path / 'research.db'); ensure_schema(db)
    sent = []
    async def send(prepared, profile):
        request = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(request.get('correction_number', 0))
        if request.get('correction_number'):
            output = {'repairs': [{'field': s['field'], 'operation': 'set', 'value': 'still-foreign'}
                                  for s in request['repair_specification']]}
        else:
            output = FakeStageClient(db, 'insufficient').response(request)
            output['items']['grounding']['evidence_ids'] = ['foreign']
        return _raw(prepared, content=json.dumps(output))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='fixture', config={}, budget_microusd=100_000):
        action = start_job(db, kind='policy_review_version', phase='research', payload={})
        _step(db, action, _view())
        with job_scope(db, action):
            reviewers = _live_suite(db)
            _, packet, binding, policy = _inputs(db, stage='proposal', reviewers=reviewers)
            policy.update(mode='live', budget_microusd=100_000)
            bundle = create_bundle(db.conn, binding=binding, packet=packet, stage='proposal', policy=policy)
            assert run_bundle(db, bundle, reviewers)['status'] == 'unavailable'
    assert sent == [0, 1, 2]
    operation_id = db.fetchone("SELECT call_id FROM calls WHERE kind='research_reviewer'")['call_id']
    db.close(); db = Database(tmp_path / 'research.db')
    assert recovery.correction_allowance(db.conn, OperationService(db.conn).get(operation_id)) == 0
    with execution_scope(db, kind='recovery', config={}, budget_microusd=100_000):
        assert run_bundle(db, bundle, _live_suite(db))['status'] == 'unavailable'
    assert sent == [0, 1, 2]
    db.close()


@pytest.mark.parametrize('change', ['progress', 'other_review', 'target', 'mandate', 'source', 'packet'])
def test_review_recovery_accepts_only_own_progress_and_exact_packet(research, monkeypatch, change):
    from edara.framework.policy.technical_recovery import _review_progress_continuation
    from edara.framework.research.fake import fake_reviewers
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    target = version['version_id']
    decision = {'action': 'review_version', 'target_version': target}
    before = {'research': service.snapshot()}
    with execution_scope(db, kind='fixture', config={}, budget_microusd=100_000):
        action = start_job(db, kind='policy_review_version', phase='research', payload={})
        with job_scope(db, action):
            reviewers = fake_reviewers(db)
            policy = service.review_policy(target, reviewers=[r.descriptor() for r in reviewers])
            bundle = service.prepare_review({'version_id': target, 'expected_head': target,
                'expected_topic_contract_version': contract['version_id'], 'idempotency_key': 'fixture-review',
                'mode': 'fake', 'execution_context': {'source': 'test', 'actor': 'reviewer'}}, policy)
            assert run_bundle(db, bundle['bundle_id'], reviewers)['status'] == 'pass'
    after = {'research': service.snapshot()}
    assert before['research']['snapshot_token'] != after['research']['snapshot_token']
    assert _review_progress_continuation(db.conn, action, decision, before, after)
    if change == 'other_review':
        other = {'version_id': 'other', 'content_hash': 'unchanged', 'eligibility': {'qualification': 'undetermined'}}
        before['research']['artifacts'].append(deepcopy(other))
        other['eligibility'] = {'qualification': 'ineligible'}
        after['research']['artifacts'].append(other)
    elif change == 'target':
        after['research']['artifacts'][0]['payload']['prediction'] = 'Different hypothesis'
    elif change == 'mandate':
        after['mandate'] = {'version_id': 'new-authority'}
    elif change == 'source':
        before['evidence_bindings'] = {'e1': service._evidence('e1')['content_hash']}
        with db.conn:
            db.conn.execute("UPDATE evidence SET claim='A different source claim' WHERE evidence_id='e1'")
        after['evidence_bindings'] = {'e1': service._evidence('e1')['content_hash']}
        assert before['evidence_bindings'] != after['evidence_bindings']
    elif change == 'packet':
        from edara.framework.research.service import ResearchService
        different = {**service.review_binding(target), 'packet_hash': 'different-required-material'}
        monkeypatch.setattr(ResearchService, 'review_binding', lambda self, version_id: different)
    assert _review_progress_continuation(db.conn, action, decision, before, after) == (change == 'progress')
