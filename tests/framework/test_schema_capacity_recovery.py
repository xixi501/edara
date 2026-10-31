"""Captured field-repair capacity refusals share the original two R2 slots."""
import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution import shape_recovery
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.correction import consumed_output_receipt, _history
from edara.framework.execution.retained_liabilities import unresolved
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_provider_context_rejection import _raw as rejected, _envelope


def contract(role='policy_evidence_assessment'):
    return OutputContract(role=role, semantic_validator='fixture/v1', schema={'type': 'object', 'properties': {
        'verdict': {'enum': ['partial', 'pass']}, 'reason': {'type': 'string'},
        'evidence_ids': {'type': 'array', 'items': {'enum': ['e1']}}},
        'required': ['verdict', 'reason', 'evidence_ids']})


BAD = {'verdict': 'partial', 'reason': 'Keep the scientific limitation.', 'evidence_ids': ['foreign']}
GOOD = {**BAD, 'evidence_ids': ['e1']}


def transport(monkeypatch, *, reject_all=False, status=400):
    sent = []
    async def send(prepared, profile):
        material = json.loads(prepared.body['messages'][-1]['content'])
        sent.append((deepcopy(material), prepared.output_limit))
        if material.get('mode') == 'schema_repair':
            if material['correction_number'] == 1 or reject_all:
                return rejected(prepared, _envelope(), status)
            value = {'repairs': [{'field': s['field'], 'operation': s['operation'], 'value': 'e1'}
                                  for s in material['repair_specification']]}
        else:
            value = BAD
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-capacity-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    return sent


@pytest.mark.parametrize('status', [400, 413, 422])
def test_capacity_refusal_consumes_slot_retains_fee_and_publishes_once(db, monkeypatch, status):
    sent = transport(monkeypatch, status=status)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000, config={'fixture_model_config': _profile().model_dump(mode='json')}):
        _job(db, 'origin')
        assert client.complete_json('Independent task', '{}', job_id='origin', kind=contract().role,
                                    output_contract=contract()) == GOOD
        origin = client.last_call_id
        receipt = consumed_output_receipt(db.conn, origin)
        assert receipt['correction_number'] == 2
        assert len(_history(db.conn, origin)) == 2
        assert [limit for _, limit in sent] == [4096, 4096, 2048]
        assert not unresolved(db.conn)
        money = RuntimeService(db.conn).budget()
        assert money['unknown_hold_microusd'] > 0
        before = OperationService(db.conn).get(origin)
        assert client.resume_operation(origin, job_id='origin') == GOOD
        assert OperationService(db.conn).get(origin)['raw'] == before['raw']
        assert RuntimeService(db.conn).budget() == money and len(sent) == 3
        assert BAD['reason'] not in json.dumps(sent[1][0])
        assert BAD['reason'] not in json.dumps(sent[2][0])


def test_restart_does_not_resend_original_or_rejected_slot(db, monkeypatch):
    sent = transport(monkeypatch)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    capacity = shape_recovery._capacity
    def interrupt(conn, origin, number):
        if number == 2:
            raise FrameworkError('fixture_restart', 'Interrupt before preparing slot two')
        return capacity(conn, origin, number)
    with execution_scope(db, kind='fixture', budget_microusd=200_000, config={'fixture_model_config': _profile().model_dump(mode='json')}):
        _job(db, 'origin')
        with monkeypatch.context() as patch:
            patch.setattr(shape_recovery, '_capacity', interrupt)
            with pytest.raises(FrameworkError, match='Interrupt'):
                client.complete_json('Independent task', '{}', job_id='origin', kind=contract().role,
                                     output_contract=contract())
        origin = client.last_call_id
        before = OperationService(db.conn).get(origin)
    with execution_scope(db, kind='continuation', budget_microusd=200_000, config={'fixture_model_config': _profile().model_dump(mode='json')}):
        _job(db, 'consumer')
        resumed = LiveModelClient(db, _profile(), budget_microusd=200_000)
        assert resumed.resume_operation(origin, job_id='consumer') == GOOD
        assert len(sent) == 3
        assert OperationService(db.conn).get(origin)['raw'] == before['raw']
        assert len(_history(db.conn, origin)) == 2


def test_two_capacity_refusals_exhaust_original_allowance(db, monkeypatch):
    sent = transport(monkeypatch, reject_all=True)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000, config={'fixture_model_config': _profile().model_dump(mode='json')}):
        _job(db, 'origin')
        for _ in range(2):
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json('Independent task', '{}', job_id='origin', kind=contract().role,
                                     output_contract=contract())
        assert len(sent) == 3
        assert len(_history(db.conn, client.last_call_id)) == 2
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] > 0
        assert not unresolved(db.conn)


@pytest.mark.parametrize('control', ['pause', 'stop'])
def test_control_between_rejection_and_reduced_child_prevents_send(db, monkeypatch, control):
    from edara.framework.execution.context import current_context
    sent = transport(monkeypatch)
    capacity = shape_recovery._capacity
    def control_before_child(conn, origin, number):
        if number == 2:
            context = current_context(conn)
            RuntimeService(conn).control(context['execution_id'], control,
                expected_control_revision=context['control_revision'], idempotency_key='fixture-control')
        return capacity(conn, origin, number)
    monkeypatch.setattr(shape_recovery, '_capacity', control_before_child)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        _job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        with pytest.raises(FrameworkError) as failure:
            client.complete_json('Independent task', '{}', job_id='origin', kind=contract().role,
                                 output_contract=contract())
        assert 'pause' in failure.value.code or 'stop' in failure.value.code or 'control' in failure.value.code
        assert len(sent) == 2 and len(_history(db.conn, client.last_call_id)) == 1
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] > 0


def test_remaining_money_cannot_ignore_the_rejected_child_hold(db, monkeypatch):
    sent = transport(monkeypatch)
    with execution_scope(db, kind='fixture', budget_microusd=8_000):
        _job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=8_000)
        with pytest.raises(FrameworkError) as failure:
            client.complete_json('Independent task', '{}', job_id='origin', kind=contract().role,
                                 output_contract=contract())
        assert failure.value.code.startswith('budget_')
        assert len(sent) == 2 and RuntimeService(db.conn).budget()['unknown_hold_microusd'] > 0


def test_saved_review_recovers_original_fields_and_preserves_scientific_negative(db, monkeypatch):
    from edara.framework.research.reviews import run_bundle, recover_bundle, get_bundle
    from edara.framework.research.fake import FakeStageClient
    from tests.framework.test_research_recovery import _bundle, _live_suite
    reviewers = _live_suite(db)
    sent = []
    async def send(prepared, profile):
        material = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(material)
        if material.get('mode') == 'schema_repair':
            if material['correction_number'] == 1:
                return rejected(prepared, _envelope())
            value = {'repairs': [{'field': s['field'], 'operation': s['operation'], 'value': 'ev-1'}
                                 for s in material['repair_specification']]}
        else:
            value = FakeStageClient(db).response(material)
            value['items']['grounding'].update(verdict='partial', reason='Preserve negative.',
                required_changes=['Address the original limitation.'], evidence_ids=['foreign'])
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    capacity = shape_recovery._capacity
    def interrupt(conn, origin, number):
        if number == 2:
            raise FrameworkError('fixture_restart', 'Interrupt before second correction')
        return capacity(conn, origin, number)
    with execution_scope(db, kind='fixture', budget_microusd=300_000):
        bundle = _bundle(db, reviewers)
        with monkeypatch.context() as patch:
            patch.setattr(shape_recovery, '_capacity', interrupt)
            assert run_bundle(db, bundle, reviewers)['status'] == 'unavailable'
    with execution_scope(db, kind='continuation', budget_microusd=300_000):
        result = recover_bundle(db, bundle, reviewers=reviewers)
        if result['status'] == 'pending':
            result = run_bundle(db, bundle, reviewers)
        assert result['status'] == 'needs_revision', result
        assert all(a['result']['items']['grounding']['verdict'] == 'partial'
                   for a in get_bundle(db.conn, bundle)['attempts'])
        count = len(sent)
        assert recover_bundle(db, bundle, reviewers=reviewers)['status'] == 'needs_revision'
        assert len(sent) == count
        assert sum('packet' in m for m in sent) == 3
