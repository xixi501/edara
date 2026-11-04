"""Source selection drafts share exact input coverage and the original R2 slots."""
from copy import deepcopy
import json

import pytest

from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call, source_draft_contract
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.atom_evidence import CandidateScreen, _call
from tests.framework.test_output_correction import env

PACKET = {'candidates': [{'hit_id': 'one'}, {'hit_id': 'two'}]}
GOOD = {'assessments': [{'hit_id': identity, 'relevant': False,
    'reason': 'The reported measurement does not test this mechanism.', 'limitations': []}
    for identity in ('one', 'two')]}


def invalid(defect):
    value = deepcopy(GOOD)
    if defect == 'missing':
        value['assessments'].pop()
    elif defect == 'duplicate':
        value['assessments'][1]['hit_id'] = 'one'
    else:
        value['assessments'][1]['hit_id'] = 'foreign'
    return value


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'foreign'])
def test_screen_schema_requires_exact_candidate_set(defect):
    contract = contract_for_call('atom_evidence_screen', json.dumps(PACKET))
    with pytest.raises(OutputIssue):
        decode_output(invalid(defect), contract)
    assert decode_output({'assessments': list(reversed(GOOD['assessments']))}, contract)['payload']


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'foreign'])
def test_normal_screen_consumer_corrects_once_and_replays(env, defect):
    db, client, responses, sent, _ = env
    from edara.framework.execution.output import pending_outputs
    from edara.framework.policy.db import ensure_schema
    ensure_schema(db)
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
        "observation_json,action,decision_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ('source-step', 'source-run', 0, 'source-step', 'fixture', '{}', 'seek_evidence',
         json.dumps({'action': 'seek_evidence'}), 'output_waiting', 'fixture', 'origin'))
    db.conn.commit()
    bad = invalid(defect)
    responses.extend([bad, GOOD])
    consume = lambda: _call(db, client, 'origin', 'atom_evidence_screen', 'Screen every candidate',
        PACKET, lambda value: CandidateScreen.model_validate(value).model_dump(mode='json'))
    assert consume() == GOOD
    origin = client.last_call_id
    before = RuntimeService(db.conn).budget()
    assert consume() == GOOD and len(sent) == 2
    assert RuntimeService(db.conn).budget() == before
    assert OperationService(db.conn).saved_result(origin)['result'] == bad
    proof = consumed_output_receipt(db.conn, origin)
    assert proof['result'] == GOOD
    assert proof['requires'] == ['source_fidelity_review', 'independent_scientific_review']
    assert pending_outputs(db.conn) == []  # A completed child cannot mask a later wait in its parent.


def test_historical_screen_schema_evolves_only_for_registered_source_draft():
    old = OutputContract(role='atom_evidence_screen', schema=CandidateScreen.model_json_schema(),
                         semantic_validator='atom_evidence_screen/v1', wire_version='schema-only/v1')
    effective, evolution = source_draft_contract(old, json.dumps(PACKET))
    assert effective.correction_policy.mode == 'source_draft'
    assert evolution['delivered_sha256'] != evolution['effective_sha256']
    assert old.correction_policy is None


def test_section_selection_uses_same_draft_policy_without_relaxing_bounds():
    packet = {'max_sections': 1, 'sections': [{'section_id': 'one'}, {'section_id': 'two'}]}
    contract = contract_for_call('atom_evidence_sections', json.dumps(packet))
    assert contract.correction_policy.mode == 'source_draft'
    with pytest.raises(OutputIssue):
        decode_output({'section_ids': ['one', 'two'], 'reason': 'Both sections concern this mechanism.'}, contract)
    old = contract.model_dump(mode='json', by_alias=True)
    old.pop('correction_policy'); old['version'] = 'structured-output/v1'
    effective, evolution = source_draft_contract(OutputContract.model_validate(old), json.dumps(packet))
    assert effective == contract and evolution
