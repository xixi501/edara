"""Calibration transport limits are independent of production recovery defaults."""
import asyncio
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _job, _raw, _profile, FIXTURE_OUTPUT
from tests.framework.test_model_transport_recovery import http
from tools.guidance_calibration import deadline_sender, one_shot_policy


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
