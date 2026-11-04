"""Calibration transport limits are independent of production recovery defaults."""
import asyncio
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _job, _raw, _profile, FIXTURE_OUTPUT
from tests.framework.test_model_transport_recovery import http
from tools.guidance_calibration import (deadline_sender, one_shot_policy, OneShotTransport,
    reject_capacity_recovery, closed_unknown_transports, captured_response_fields)


@pytest.mark.parametrize('failure', ['http', 'unknown', 'not_sent', 'shape', 'deadline'])
def test_no_second_transport_even_on_reentry(db, monkeypatch, failure):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        if failure == 'http':
            return http(prepared, 429)
        if failure == 'shape':
            return _raw(prepared, content='{"wrong":true}')
        if failure == 'not_sent':
            raise FrameworkError('not_sent', json.dumps({'rule_version':'edara.connect-before-http/v1',
                'phase':'connect', 'exception_class':'ConnectTimeout'}))
        if failure == 'deadline':
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError as error:
                error.transfer_evidence = {'request_fingerprint': prepared.request_fingerprint,
                    'phase':'response_headers', 'transport_closed':True, 'response_complete':False,
                    'error_type':'CancelledError', 'received_bytes':0}
                raise
        raise FrameworkError('outcome_unknown', 'No complete provider reply')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', deadline_sender(send, .01))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-test-only')
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind='test', config={'recovery_policy':one_shot_policy()}, budget_microusd=100_000):
        _job(db, 'one-shot')
        for _ in range(2):
            with pytest.raises(FrameworkError):
                client.complete_json('system', 'user', job_id='one-shot', kind='fixture', output_contract=FIXTURE_OUTPUT)
        op = OperationService(db.conn).get(client.last_call_id)
        assert len(sent) == len(op['attempts']) == 1
        budget = RuntimeService(db.conn).budget()
        if failure in {'deadline', 'unknown', 'http'}:
            assert budget['unknown_hold_microusd'] > 0
        if failure == 'not_sent':
            assert budget['outstanding_hold_microusd'] == 0
        if failure == 'deadline':
            row = db.fetchone('SELECT evidence_json FROM execution_transport_receipts WHERE operation_id=? AND status=?',
                              (client.last_call_id, 'outcome_unknown'))
            assert json.loads(row['evidence_json'])['transfer']['transport_closed'] is True


def test_success_replay_and_budget_exhaustion(db, monkeypatch):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', deadline_sender(send, 1))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-test-only')
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind='test', config={'recovery_policy':one_shot_policy()}, budget_microusd=100_000):
        _job(db, 'one-shot')
        for _ in range(2):
            assert client.complete_json('system', 'user', job_id='one-shot', kind='fixture', output_contract=FIXTURE_OUTPUT) == {'answer':'fixture'}
        assert len(sent) == 1
    with execution_scope(db, kind='test', config={'recovery_policy':one_shot_policy()}, budget_microusd=1):
        _job(db, 'no-budget')
        with pytest.raises(FrameworkError) as error:
            client.complete_json('system', 'user', job_id='no-budget', kind='fixture', output_contract=FIXTURE_OUTPUT)
        assert error.value.code == 'budget_exceeded'
    assert len(sent) == 1


def test_native_fixture_construction_and_single_defect_pairs(tmp_path):
    from tools.guidance_calibration_fixtures import build
    states, checks = build(tmp_path)
    assert len(states) == 12
    assert len(checks) == 4
    for state in states:
        assert set(state['variants']) == {'old', 'new'}
        for v in state['variants'].values():
            assert v['output_contract'].get('correction_policy') is None
        if state['kind'] == 'research_reviewer':
            for v in state['variants'].values():
                p = json.loads(v['user'])['packet']
                assert state['expected']['criterion'] in p['required_criteria']


def test_capacity_rejection_cannot_create_another_calibration_request(db, monkeypatch):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return http(prepared, 400, code='context_length_exceeded')
    transport = OneShotTransport(send, 1)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-only')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', transport.send)
    monkeypatch.setattr('edara.framework.execution.capacity_recovery.correct', reject_capacity_recovery)
    profile = _profile().model_copy(update={'max_output_tokens':131072})
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    with execution_scope(db, kind='test', config={'recovery_policy':one_shot_policy()}, budget_microusd=100_000):
        _job(db, 'capacity')
        with pytest.raises(FrameworkError) as error:
            client.complete_json('system', 'user', job_id='capacity', kind='fixture', output_contract=FIXTURE_OUTPUT)
        assert error.value.code == 'model_context_exceeded'
        assert transport.transmissions == len(sent) == 1
        assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 1
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 1
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] > 0


def test_transport_guard_resets_only_for_another_explicit_request():
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return 'raw'
    transport = OneShotTransport(send, 1)
    assert asyncio.run(transport.send('first', None)) == 'raw'
    with pytest.raises(FrameworkError) as error:
        asyncio.run(transport.send('unexpected-child', None))
    assert error.value.code == 'calibration_transport_limit' and len(sent) == 1
    transport.begin_request()
    assert asyncio.run(transport.send('other-fixed-request', None)) == 'raw'
    assert len(sent) == 2


@pytest.mark.parametrize('closed', [False, True])
def test_other_unissued_states_require_closure_without_releasing_unknown(db, monkeypatch, closed):
    async def send(prepared, profile):
        error = FrameworkError('outcome_unknown', 'No complete reply')
        error.transfer_evidence = {'request_fingerprint':prepared.request_fingerprint,
            'transport_closed':closed,'response_complete':False,'error_type':'ReadTimeout'}
        raise error
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-only')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind='test', config={'recovery_policy':one_shot_policy()}, budget_microusd=100_000):
        _job(db, 'unknown')
        with pytest.raises(FrameworkError):
            client.complete_json('system','user',job_id='unknown',kind='fixture',output_contract=FIXTURE_OUTPUT)
        before = RuntimeService(db.conn).budget()
        assert closed_unknown_transports(db.conn) is closed
        assert RuntimeService(db.conn).budget() == before
        assert before['unknown_hold_microusd'] > 0


@pytest.mark.parametrize('body', [b'<html>Bad gateway</html>', b'', b'[]', b'{"choices":[]}'])
def test_saved_gateway_errors_are_not_model_replies(body):
    envelope = json.dumps({'status_code':502, 'body_base64':base64.b64encode(body).decode()})
    captured = captured_response_fields(envelope)
    assert captured['response_status_code'] == 502
    assert captured['response_body_bytes'] == len(body)
    assert 'raw' not in captured


def test_saved_success_keeps_exact_content_and_usage():
    body = {'model':'fixture', 'usage':{'total_tokens':7},
            'choices':[{'message':{'content':'  {"answer":"fixture"}\n'}}]}
    envelope = json.dumps({'status_code':200,
        'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
    captured = captured_response_fields(envelope)
    assert captured['raw'] == body['choices'][0]['message']['content']
    assert captured['usage'] == body['usage'] and captured['response_model'] == 'fixture'
