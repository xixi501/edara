"""Candidate references share the source draft/R2 contract, including saved v1 output."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.correction import complete_validated, correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call, require_live_contract
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.p2.models import AtomEvidenceRelationOutput
from tests.framework.test_output_correction import env

PACKET = {'evidence_target': {'atom_id': 'target'}, 'target_atom': {'evidence_id': 'target'},
          'candidates': [{'evidence_id': 'one'}, {'evidence_id': 'two'}]}
GOOD = {'assessments': [{'evidence_id': identity, 'actual_relation': 'contradicts',
    'reason': 'The supplied observation reverses this effect.', 'conditions': [], 'limitations': []}
    for identity in ('one', 'two')]}


def invalid(defect):
    value = deepcopy(GOOD)
    if defect == 'missing':
        value['assessments'].pop()
    elif defect == 'duplicate':
        value['assessments'][1]['evidence_id'] = 'one'
    elif defect == 'foreign':
        value['assessments'].append({**value['assessments'][0], 'evidence_id': 'one-dup'})
    return value


def legacy():
    return OutputContract(role='atom_evidence_relations', schema=AtomEvidenceRelationOutput.model_json_schema(),
                          semantic_validator='atom_evidence_relations/v1', wire_version='schema-only/v1')


def run(client):
    user = json.dumps(PACKET)
    contract = contract_for_call('atom_evidence_relations', user)
    return complete_validated(client, 'Assess candidates', user, job_id='origin', kind='atom_evidence_relations',
        validator=lambda v: AtomEvidenceRelationOutput.model_validate(decode_output(v, contract)['payload']))


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'foreign'])
def test_relation_contract_exact_set(defect):
    contract = contract_for_call('atom_evidence_relations', json.dumps(PACKET))
    with pytest.raises(OutputIssue):
        decode_output(invalid(defect), contract)
    assert decode_output({'assessments': list(reversed(GOOD['assessments']))}, contract)['payload']
    assert contract.correction_policy.mode == 'source_draft'


@pytest.mark.parametrize('historical', [False, True])
@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'foreign'])
def test_original_consumer_corrects_and_replays_without_rebuying(env, historical, defect):
    db, client, responses, sent, _ = env
    bad = invalid(defect)
    responses.extend([bad, GOOD])
    old = None
    if historical:
        client.complete_json('Assess candidates', json.dumps(PACKET), job_id='origin',
                             kind='atom_evidence_relations', output_contract=legacy())
        with pytest.raises(OutputIssue):
            require_live_contract(db, client, False, 'Exact references required', 'atom-evidence-relations/v1')
        old = OperationService(db.conn).get(client.last_call_id)
        assert correction_preview(db.conn, client.last_call_id)['consumer_correctable']
    assert run(client).model_dump(mode='json') == GOOD
    origin = client.last_call_id
    budget = RuntimeService(db.conn).budget()
    assert run(client).model_dump(mode='json') == GOOD and len(sent) == 2
    assert RuntimeService(db.conn).budget() == budget
    assert OperationService(db.conn).saved_result(origin)['result'] == bad
    assert client.last_output_receipt['requires'] == ['source_fidelity_review', 'independent_scientific_review']
    if historical:
        now = OperationService(db.conn).get(origin)
        for key in ['request_json', 'raw', 'attempts', 'original_processing']:
            assert old[key] == now[key]
        material = json.loads(sent[-1].body['messages'][-1]['content'])
        assert material['contract_evolution']['delivered_sha256'] != material['contract_evolution']['effective_sha256']
        assert material['original_output'] == bad


@pytest.mark.parametrize('outcome', ['exhausted', 'unknown'])
def test_candidate_correction_has_one_bounded_ledger(env, outcome):
    db, client, responses, sent, _ = env
    bad = invalid('duplicate')
    responses.extend([bad, bad, bad] if outcome == 'exhausted' else [bad, FrameworkError('transport_uncertain', 'Unknown delivery')])
    for _ in range(2):
        with pytest.raises(FrameworkError):
            run(client)
    assert len(sent) == (3 if outcome == 'exhausted' else 2)
    assert db.fetchone("SELECT count(*) n FROM jobs WHERE kind='output_correction'")['n'] == (2 if outcome == 'exhausted' else 1)


def test_saved_correction_response_is_consumed_after_interruption(env, monkeypatch):
    from edara.framework.execution import correction
    db, client, responses, sent, _ = env
    responses.extend([invalid('foreign'), GOOD])
    def interrupted(*args, **kwargs):
        raise RuntimeError('Interrupt before correction receipt publication')
    with monkeypatch.context() as crash:
        crash.setattr(correction, '_append', interrupted)
        with pytest.raises(RuntimeError, match='Interrupt before'):
            run(client)
    origin = client.last_call_id
    before = OperationService(db.conn).get(origin)
    cost = RuntimeService(db.conn).budget()
    assert correction_preview(db.conn, origin)['existing_raw_pending']
    assert run(client).model_dump(mode='json') == GOOD and len(sent) == 2
    assert RuntimeService(db.conn).budget() == cost
    assert OperationService(db.conn).get(origin)['raw'] == before['raw']


def test_custom_historical_schema_cannot_gain_registered_draft_authority(env):
    db, client, responses, sent, _ = env
    changed = legacy().model_dump(mode='json', by_alias=True)
    changed['semantic_validator'] = 'unregistered-consumer/v1'
    responses.append(invalid('foreign'))
    client.complete_json('Assess candidates', json.dumps(PACKET), job_id='origin', kind='atom_evidence_relations',
                         output_contract=OutputContract.model_validate(changed))
    with pytest.raises(OutputIssue):
        require_live_contract(db, client, False, 'Exact references required', 'atom-evidence-relations/v1')
    assert correction_preview(db.conn, client.last_call_id)['status'] == 'forbidden'
    with pytest.raises(OutputIssue):
        run(client)
    assert len(sent) == 1
