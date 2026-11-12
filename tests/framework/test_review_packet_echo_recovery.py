"""Frozen nested packet metadata never changes independent scientific opinions."""
from copy import deepcopy

import pytest

from edara.framework.execution.context import job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import preview_recovery
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.output_projection import REVIEW_PACKET_ECHO_VERSION, recover_projection
from edara.framework.execution.store import canonical
from edara.framework.policy import topic_core as core, topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job, finish_job
from tests.framework.test_core_source_selection import (
    research, selected_round, source_packet, source_choices, review_packet, source_review,
)


def fixture():
    source = source_packet()
    packet = review_packet(source, source_choices(source, {'candidate-13'}))
    raw = {**source_review(packet), 'packet_id': packet['review_packet']['packet_id']}
    contract = contract_for_call('topic_core_sources_review', canonical(packet))
    request = {'user': canonical(packet), 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    return packet, raw, contract, request


def test_nested_review_packet_echo_preserves_every_scientific_field():
    packet, raw, contract, request = fixture()
    before = deepcopy(raw)
    result = recover_projection(raw, contract, request)
    assert result['payload'] == {k: v for k, v in raw.items() if k != 'packet_id'}
    assert result['metadata']['packet_id'] == raw['packet_id']
    assert result['changes'][0]['outer_packet_id'] == packet['packet_id']
    assert result['recovery_protocol'] == REVIEW_PACKET_ECHO_VERSION and raw == before
    assert contracts.validate_core_sources_review(result['payload'], packet).verdict == raw['verdict']


@pytest.mark.parametrize('fault', ['foreign_echo', 'foreign_role', 'changed_hash', 'changed_contract',
                                 'no_contract', 'scientific_field', 'unknown_field', 'invalid_review'])
def test_unproven_echo_and_invalid_scientific_output_remain_blocked(fault):
    packet, raw, contract, request = fixture()
    if fault == 'foreign_echo': raw['packet_id'] = 'packet-foreign'
    elif fault == 'foreign_role':
        value = contract.model_dump(mode='json', by_alias=True); value['role'] = 'research_reviewer'
        contract = OutputContract.model_validate(value); request['output_contract'] = value
    elif fault == 'changed_hash':
        packet['round_id'] = 'round-foreign'; request['user'] = canonical(packet)
    elif fault == 'changed_contract': request['output_contract']['semantic_validator'] = 'other/v1'
    elif fault == 'no_contract': request.pop('output_contract')
    elif fault == 'scientific_field':
        value = contract.model_dump(mode='json', by_alias=True)
        value['schema']['properties']['packet_id'] = {'const': 'scientific-target'}
        contract = OutputContract.model_validate(value); request['output_contract'] = value
    elif fault == 'unknown_field': raw['new_conclusion'] = 'Do not discard this scientific claim.'
    elif fault == 'invalid_review': raw['verdict'] = 'invented'
    before = deepcopy(raw)
    result = recover_projection(raw, contract, request)
    if fault == 'unknown_field':
        # Current projection preserves undeclared content outside the scientific
        # body; it neither drops that text nor turns it into a finding.
        assert result['payload'] == {k:v for k,v in raw.items() if k not in {'packet_id','new_conclusion'}}
        assert any(item['value'] == raw['new_conclusion'] for item in result['metadata']['unconsumed_fields'])
        assert contracts.validate_core_sources_review(result['payload'], packet).verdict == raw['verdict']
    else:
        assert result is None
    assert raw == before


@pytest.mark.parametrize('verdict', ['accepted', 'needs_revision'])
def test_paid_review_recovers_without_rebuy_and_uses_original_independent_gate(selected_round, monkeypatch, verdict):
    h = selected_round
    h.publish('paper_selection'); h.publish('core_sources_draft')
    packet = core.action_packet(h.db.conn, 'core_sources_review')
    expected = h.response('core_sources_review', packet, verdict=verdict)
    raw = {**expected, 'packet_id': packet['review_packet']['packet_id']}
    h.outputs.append(raw)
    job = start_job(h.db, kind='topic_core_sources_review', phase='topic_core', payload={'packet': packet})
    with job_scope(h.db, job):
        with monkeypatch.context() as old:
            old.setattr('edara.framework.execution.output_projection._review_packet_echo', lambda *args: None)
            with pytest.raises(OutputIssue):
                h.client.complete_json(core.SYSTEMS['core_sources_review'], canonical(packet),
                                       job_id=job, kind='topic_core_sources_review')
        origin = h.client.last_call_id
        before = OperationService(h.db.conn).get(origin)
        failures = [dict(x) for x in h.db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
        fees = [dict(x) for x in h.db.fetchall('SELECT * FROM execution_settlements')]
        assert core.approved_sources(h.db.conn) is None
        preview = preview_recovery(h.db.conn, origin)
        assert preview['status'] == 'ready' and preview['recovery_protocol'] == REVIEW_PACKET_ECHO_VERSION
        actual = h.client.complete_json(core.SYSTEMS['core_sources_review'], canonical(packet),
                                        job_id=job, kind='topic_core_sources_review')
        assert actual == expected
        receipt = core.record_output(h.db.conn, operation='core_sources_review', packet=packet,
                                     result=actual, job_id=job, call_id=origin)
        finish_job(h.db, job, result=receipt)
    after = OperationService(h.db.conn).get(origin)
    for key in ['request_json', 'profile_json', 'raw', 'attempts', 'original_processing']:
        assert before[key] == after[key]
    saved = [dict(x) for x in h.db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(item in saved for item in failures)
    assert [dict(x) for x in h.db.fetchall('SELECT * FROM execution_settlements')] == fees
    assert core.records(h.db.conn, kind='core_sources_review')[-1]['result'] == expected
    assert (core.approved_sources(h.db.conn) is not None) == (verdict == 'accepted')
    assert len(h.outputs) == 3  # The fixture also checks exactly one send per output.
    assert h.db.fetchone('SELECT COUNT(*) n FROM execution_attempts WHERE operation_id=?', (origin,))['n'] == 1
