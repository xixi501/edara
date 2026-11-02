"""Representation repair composes with bounded field recovery, not new opinions."""
from copy import deepcopy
import json

import pytest

from edara.framework.execution import shape_recovery as shape
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import consumed_output_receipt, _history
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.output_projection import projection_candidate, recover_projection
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.research.references import with_review_catalog
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_light_output_recovery import material, opinion, request_for


def fixture_output():
    request, contract = request_for(with_review_catalog(material()))
    raw = opinion()
    raw['items']['grounding'].update(verdict='partial', reason='Original scientific negative.',
        required_changes=['Retain this required change.'], evidence_ids=['e1'])
    raw['carried_limits'] = [{'text': 'Verify the independent unit in the subsequent method design.',
        'required_by': 'invalid-stage', 'evidence_refs': ['e1']}]
    return request, contract, raw


def review_job(db, identity):
    _job(db, identity)
    db.execute('UPDATE jobs SET payload=? WHERE job_id=?',
        (json.dumps({'reviewer_id': 'independent-fixture'}), identity))
    db.conn.commit()


def test_partial_projection_does_not_accept_bad_fields_or_change_negative():
    request, contract, raw = fixture_output()
    before = deepcopy(raw)
    assert recover_projection(raw, contract, request) is None
    projected = projection_candidate(raw, contract, request)
    assert raw == before
    assert projected['payload']['items']['grounding']['evidence_ids'] == ['evidence-original']
    assert projected['payload']['items']['grounding']['verdict'] == 'partial'
    assert [s['field'] for s in shape.specification(projected['payload'], contract)] == ['/carried_limits/0/required_by']
    wrong = {**request, 'output_contract': {**request['output_contract'], 'reference_aliases': {'e1-other': 'foreign'}}}
    assert projection_candidate(raw, contract, wrong)['payload']['items']['grounding']['evidence_ids'] == ['e1']


def sender(monkeypatch, *, repair=True):
    request, contract, raw = fixture_output()
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(packet))
        if packet.get('mode') == 'schema_repair':
            value = {'repairs': []}
            if packet['protocol'] == shape.PROTOCOL and shape.PROTOCOL != shape.LEGACY_PROTOCOL and repair:
                assert [s['field'] for s in packet['repair_specification']] == ['/carried_limits/0/required_by']
                assert packet['field_context'][0]['invalid_value'] == 'invalid-stage'
                assert packet['field_context'][0]['locked_context']['text'] == raw['carried_limits'][0]['text']
                assert 'Original scientific negative.' not in json.dumps(packet)
                value = {'repairs': [{'field': '/carried_limits/0/required_by', 'operation': 'set',
                    'value': 'method_to_proposal'}]}
        else:
            value = raw
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-normalized-recovery-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    return request, contract, raw, sent


def test_new_output_maps_references_before_purchasing_field_repair(db, monkeypatch):
    request, contract, raw, sent = sender(monkeypatch)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json(request['system'], request['user'], job_id='origin',
            kind='research_reviewer', output_contract=contract)
        assert result['items']['grounding']['verdict'] == 'partial'
        assert result['carried_limits'][0]['text'] == raw['carried_limits'][0]['text']
        assert len(sent) == 2
        receipt = consumed_output_receipt(db.conn, client.last_call_id)
        assert receipt['metadata']['representation_projection']
        money = RuntimeService(db.conn).budget()
        assert client.resume_operation(client.last_call_id, job_id='origin') == result
        assert len(sent) == 2 and RuntimeService(db.conn).budget() == money


@pytest.mark.parametrize('repair', [True, False])
def test_legacy_exhaustion_keeps_raw_costs_and_has_one_bounded_continuation(db, monkeypatch, repair):
    request, contract, raw, sent = sender(monkeypatch, repair=repair)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'PROTOCOL', shape.LEGACY_PROTOCOL)
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json(request['system'], request['user'], job_id='origin',
                    kind='research_reviewer', output_contract=contract)
        origin = client.last_call_id
        assert len(sent) == 3
    raw_before = [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')]
    failures_before = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")]
    costs_before = RuntimeService(db.conn).budget()['settled_cost_microusd']
    assert shape.slot_limit(db.conn, OperationService(db.conn).get(origin)) == 4
    with execution_scope(db, kind='continuation', budget_microusd=200_000):
        _job(db, 'consumer')
        if repair:
            result = client.resume_operation(origin, job_id='consumer')
            assert result['items']['grounding']['verdict'] == 'partial'
            assert result['items']['grounding']['required_changes'] == raw['items']['grounding']['required_changes']
            assert consumed_output_receipt(db.conn, origin)['correction_number'] == 3
            assert client.resume_operation(origin, job_id='consumer') == result
            assert len(sent) == 4
        else:
            for _ in range(2):
                with pytest.raises(OutputIssue, match='exhausted'):
                    client.resume_operation(origin, job_id='consumer')
            assert len(sent) == 5 and len(_history(db.conn, origin)) == 4
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')][:3] == raw_before
        assert [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")][:len(failures_before)] == failures_before
        assert RuntimeService(db.conn).budget()['settled_cost_microusd'] > costs_before


def test_legacy_failure_without_lost_projection_does_not_gain_slots(db, monkeypatch):
    request, contract, raw, sent = sender(monkeypatch, repair=False)
    raw['items']['grounding']['evidence_ids'] = ['evidence-original']
    raw['carried_limits'][0]['evidence_refs'] = ['evidence-original']
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'PROTOCOL', shape.LEGACY_PROTOCOL)
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json(request['system'], request['user'], job_id='origin',
                    kind='research_reviewer', output_contract=contract)
        origin = client.last_call_id
        assert shape.slot_limit(db.conn, OperationService(db.conn).get(origin)) == 2
        with pytest.raises(OutputIssue, match='exhausted'):
            client.resume_operation(origin, job_id='origin')
        assert len(sent) == 3
