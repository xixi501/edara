"""Empty final independent checks may complete once; opinions never resample."""
import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution import shape_recovery as shape
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import consumed_output_receipt, _history
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_normalized_shape_recovery import review_job
from tests.framework.test_light_output_recovery import material, opinion, request_for
from edara.framework.research.references import with_review_catalog
from tests.framework.test_research_versions import research


def transport(monkeypatch, *, content='', empty_children=False, usage=True, finish='stop'):
    request, contract = request_for(with_review_catalog(material()))
    negative = opinion()
    negative['items']['grounding'].update(verdict='partial', reason='Independent negative finding.',
        required_changes=['Provide the missing mechanism evidence.'], evidence_ids=['evidence-original'])
    sent = []

    async def send(prepared, profile):
        task = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(task))
        if task.get('mode') == 'schema_repair':
            assert task['protocol'] == (shape.EMPTY_REVIEW_PROTOCOL if not content.strip() else shape.PROTOCOL)
            assert task['original_request'] == {k: request[k] for k in ('system', 'user')}
            if not content.strip():
                assert task['missing_final_content']['protocol'] == 'empty-final-review/v1'
            assert 'private unfinished reasoning' not in json.dumps(task)
            value = '' if empty_children else json.dumps({'repairs': [
                {'field': spec['field'], 'operation': 'set', 'value': negative[spec['path'][0]]}
                for spec in task['repair_specification']]})
            return _raw(prepared, content=value)
        raw = _raw(prepared, content=content, usage=usage)
        body = json.loads(base64.b64decode(raw.body_base64))
        body['choices'][0]['finish_reason'] = finish
        body['choices'][0]['message']['reasoning_content'] = 'private unfinished reasoning'
        return raw.model_copy(update={'body_base64': base64.b64encode(json.dumps(body).encode()).decode()})

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-empty-review-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    return request, contract, negative, sent


def complete(client, request, contract, job='origin'):
    return client.complete_json(request['system'], request['user'], job_id=job,
        kind='research_reviewer', output_contract=contract)


@pytest.mark.parametrize('content', ['', ' \n\t'])
def test_empty_review_completes_original_checks_and_replays_without_charge(db, monkeypatch, content):
    request, contract, negative, sent = transport(monkeypatch, content=content)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = complete(client, request, contract)
        assert result == negative and len(sent) == 2
        identity = client.last_call_id
        operations = OperationService(db.conn)
        assert operations.get(identity)['original_processing']['status'] == 'invalid'
        assert operations.captured_response(identity)['content'] == content
        receipt = consumed_output_receipt(db.conn, identity)
        assert receipt['raw_result'] == content
        assert receipt['metadata']['schema_recovery'] == shape.EMPTY_REVIEW_PROTOCOL
        assert operations.verify_receipt(identity, 'origin', {k: request[k] for k in ('system', 'user')})['result'] == negative
        money = RuntimeService(db.conn).budget()
        assert client.resume_operation(identity, job_id='origin') == result
        assert RuntimeService(db.conn).budget() == money and len(sent) == 2
        with pytest.raises(FrameworkError, match='Actual request'):
            operations.verify_receipt(identity, 'origin', {'system': 'changed'})


@pytest.mark.parametrize('finish', ['', None])
def test_aborted_empty_finish_reason_recovers_via_empty_review_protocol(db, monkeypatch, finish):
    request, contract, negative, sent = transport(monkeypatch, content='', finish=finish)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = complete(client, request, contract)
        assert result == negative and len(sent) == 2
        identity = client.last_call_id
        operations = OperationService(db.conn)
        assert operations.get(identity)['original_processing']['status'] == 'invalid'
        assert operations.get(identity)['original_processing']['error_code'] == 'invalid_model_output'
        assert operations.captured_empty_response(identity)['finish_reason'] == finish
        receipt = consumed_output_receipt(db.conn, identity)
        assert receipt['raw_result'] == ''
        assert receipt['metadata']['schema_recovery'] == shape.EMPTY_REVIEW_PROTOCOL
        assert operations.verify_receipt(identity, 'origin', {k: request[k] for k in ('system', 'user')})['result'] == negative
        money = RuntimeService(db.conn).budget()
        assert client.resume_operation(identity, job_id='origin') == result
        assert RuntimeService(db.conn).budget() == money and len(sent) == 2


@pytest.mark.parametrize('original_empty', [False, True])
def test_two_empty_children_exhaust_shared_slots_without_resending(db, monkeypatch, original_empty):
    original = opinion()
    original['items']['grounding']['evidence_ids'] = ['foreign']
    request, contract, _, sent = transport(monkeypatch, empty_children=True,
        content='' if original_empty else json.dumps(original))
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        for _ in range(2):
            with pytest.raises(OutputIssue, match='exhausted'):
                complete(client, request, contract)
        assert len(sent) == 3 and len(_history(db.conn, client.last_call_id)) == 2
        assert shape.preview(db.conn, client.last_call_id)['remaining_attempts'] == 0


@pytest.mark.parametrize('settings', [
    {'content': 'A nonempty scientific opinion without JSON.'},
    {'content': '', 'usage': False},
    {'content': '', 'finish': 'length'},
])
def test_nonempty_unsettled_and_truncated_outputs_do_not_gain_empty_completion(db, monkeypatch, settings):
    request, contract, _, sent = transport(monkeypatch, **settings)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        with pytest.raises(FrameworkError):
            complete(client, request, contract)
        assert len(sent) == 1 and not _history(db.conn, client.last_call_id)


def test_saved_empty_review_continues_with_original_raw_failures_and_costs(db, monkeypatch):
    request, contract, negative, sent = transport(monkeypatch)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'empty_review_proof', lambda *a, **kw: None)
            with pytest.raises(OutputIssue):
                complete(client, request, contract)
        identity = client.last_call_id
    operations = OperationService(db.conn)
    before = deepcopy(operations.get(identity))
    money = RuntimeService(db.conn).budget()
    preview = shape.preview(db.conn, identity)
    assert preview['remaining_attempts'] == 2 and preview['model_calls_required'] == 1
    assert len(sent) == 1 and RuntimeService(db.conn).budget() == money
    with execution_scope(db, kind='continuation', budget_microusd=200_000):
        _job(db, 'consumer')
        assert client.resume_operation(identity, job_id='consumer') == negative
        after = operations.get(identity)
        assert after['raw'] == before['raw'] and after['original_processing'] == before['original_processing']
        assert RuntimeService(db.conn).budget()['settled_cost_microusd'] > money['settled_cost_microusd']
        assert len(sent) == 2


def test_valid_negative_review_never_uses_missing_output_completion(db, monkeypatch):
    negative = opinion()
    negative['items']['grounding'].update(verdict='partial', reason='A valid independent negative.',
        required_changes=['Repair the actual scientific gap.'], evidence_ids=['evidence-original'])
    request, contract, _, sent = transport(monkeypatch, content=json.dumps(negative))
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        assert complete(client, request, contract) == negative
        assert len(sent) == 1 and not _history(db.conn, client.last_call_id)
        assert shape.empty_review_proof(db.conn, client.last_call_id) is None


@pytest.mark.parametrize('historical', [False, True])
def test_empty_completion_reaches_original_policy_review_gate_without_acceptance(research, monkeypatch, historical):
    from edara.framework.research.fake import FakeStageClient
    from tests.framework.policy_test_control import ControlledPolicyLoop
    from tests.framework.test_author_review_routing import enable
    from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher, choose_design_action
    from tests.framework.test_research_recovery import _live_suite
    from tests.framework.test_research_versions import idea_request
    db, scientific, contract = research
    enable(scientific)
    scientific.create_version(idea_request(contract))
    reviewers = _live_suite(db)[:1]
    sent = []
    async def send(prepared, profile):
        task = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(task)
        if task.get('mode') != 'schema_repair':
            return _raw(prepared, content='')
        original = json.loads(task['original_request']['user'])
        negative = FakeStageClient(db, overrides={'grounding': 'partial'}).response(original)
        return _raw(prepared, content=json.dumps({'repairs': [
            {'field': s['field'], 'operation': 'set', 'value': negative[s['path'][0]]}
            for s in task['repair_specification']]}))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-empty-review-gate')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    policy = ObservingPolicy(choose_design_action)
    loop = ControlledPolicyLoop(db.path.parent, policy,
        TracingDispatcher(db.path.parent, mode='live', reviewers=reviewers),
        mode='live', execute=True, audit_model=policy, max_steps=1, budget_microusd=300_000,
        config={'fixture_model_config': _profile().model_dump(mode='json')})
    if historical:
        from edara.framework.policy.technical_recovery import preview, apply
        with monkeypatch.context() as old:
            old.setattr(shape, 'empty_review_proof', lambda *a, **kw: None)
            loop.run()
        original = [tuple(r) for r in db.fetchall('SELECT * FROM research_review_attempts')]
        assert len(sent) == 1
        runtime = RuntimeService(db.conn)
        ready = preview(db.conn, loop.execution_id)
        assert ready['applicable'], ready
        receipt = apply(db.conn, loop.execution_id, expected_preview_id=ready['preview_id'],
            expected_control_revision=ready['control_revision'], idempotency_key='empty-review-recovery',
            reason='Complete the original missing checks after the engine fix', actor='fixture')
        runtime.control(loop.execution_id, 'resume', expected_control_revision=receipt['control_revision'],
            idempotency_key='resume-empty-review')
        loop = ControlledPolicyLoop(db.path.parent, policy,
            TracingDispatcher(db.path.parent, mode='live', reviewers=reviewers),
            mode='live', execute=True, audit_model=policy, max_steps=1, budget_microusd=300_000,
            config={'fixture_model_config': _profile().model_dump(mode='json')},
            run_id=loop.run_id, execution_id=loop.execution_id)
    result = loop.run()
    assert result['status'] == 'paused', result
    step = db.fetchone("SELECT result_json,status FROM policy_steps WHERE action='review_version'")
    output = json.loads(step['result_json'])
    assert step['status'] == 'done' and output['review_status'] == 'needs_revision', output
    assert output['eligibility']['qualification'] == 'ineligible'
    assert len(sent) == 2
    if historical:
        assert [tuple(r) for r in db.fetchall('SELECT * FROM research_review_attempts')] == original
