"""A typed source identity can be recovered; source choices cannot be invented."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.correction import complete_validated, consumed_output_receipt, correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_projection import recover_projection
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.agents import TargetSectionSelection
from tests.framework.test_output_correction import env


PACKET = {'max_sections': 2, 'sections': [
    {'section_id': 'document-abc:section:01'}, {'section_id': 'document-abc:section:02'}]}
GOOD = {'section_ids': ['document-abc:section:02', 'document-abc:section:01'],
        'reason': 'Counterevidence only; this source does not establish the proposed result.'}


def binding(packet=PACKET):
    user = json.dumps(packet)
    contract = contract_for_call('atom_evidence_sections', user)
    return contract, {'user': user, 'output_contract': contract.model_dump(mode='json', by_alias=True)}


def test_unique_frozen_section_identity_preserves_selection_and_rationale():
    contract, request = binding()
    bad = {**GOOD, 'section_ids': ['document-ab c:section:02', '\tdocument-abc:section:01\n']}
    original = deepcopy(bad)
    recovered = recover_projection(bad, contract, request)
    assert recovered is not None
    assert recovered['payload'] == GOOD and bad == original
    assert recovered['recovery_protocol'] == 'output-source-section-identity/v1'
    assert [change['path'] for change in recovered['changes']] == [['section_ids', 0], ['section_ids', 1]]


@pytest.mark.parametrize('defect', ['unknown', 'duplicate', 'capacity', 'ambiguous',
                                  'wrong_directory', 'wrong_contract', 'different_role', 'invisible_character'])
def test_section_identity_recovery_cannot_expand_the_original_authority(defect):
    packet = deepcopy(PACKET)
    value = {**GOOD, 'section_ids': ['document-ab c:section:02', 'document-abc:section:01']}
    if defect == 'unknown':
        value['section_ids'][0] = 'document-ad c:section:02'
    elif defect == 'duplicate':
        value['section_ids'][0] = 'document-ab c:section:01'
    elif defect == 'capacity':
        packet['max_sections'] = 1
    elif defect == 'ambiguous':
        packet['sections'].append({'section_id': 'document-a bc:section:02'})
    elif defect == 'invisible_character':
        value['section_ids'][0] = 'document-ab\u200bc:section:02'
    contract, request = binding(packet)
    if defect == 'wrong_directory':
        packet['sections'][1]['section_id'] = 'foreign'
        request['user'] = json.dumps(packet)
    elif defect == 'wrong_contract':
        request['output_contract']['schema']['properties']['section_ids']['maxItems'] = 9
    elif defect == 'different_role':
        contract = contract.model_copy(update={'role': 'policy_author_idea', 'correction_policy': None})
        request['output_contract'] = contract.model_dump(mode='json', by_alias=True)
    assert recover_projection(value, contract, request) is None


def test_saved_invalid_correction_does_not_prevent_unique_section_identity_replay(env, monkeypatch):
    db, client, responses, sent, _ = env
    contract, request = binding()
    bad = {**GOOD, 'section_ids': ['document-ab c:section:02', 'document-abc:section:01']}
    responses.extend([bad, 'unparseable correction body'])

    def consume():
        return complete_validated(client, 'Select only frozen sections', request['user'],
            job_id='origin', kind='atom_evidence_sections', output_contract=contract,
            validator=lambda value: TargetSectionSelection.model_validate(value).model_dump(mode='json'))

    with monkeypatch.context() as old:
        old.setattr('edara.framework.execution.output_projection.recover_projection', lambda *args, **kwargs: None)
        with pytest.raises(FrameworkError):
            consume()
    assert len(sent) == 2
    origin = client.last_call_id
    operations = OperationService(db.conn)
    original = operations.get(origin)
    failures = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")]
    settlements = [dict(r) for r in db.fetchall('SELECT * FROM execution_settlements ORDER BY rowid')]
    money = RuntimeService(db.conn).budget()
    preview = correction_preview(db.conn, origin)
    assert preview['status'] == 'local_recovery_available'
    assert preview['model_calls_required'] == 0 and preview['quote'] is None
    assert preview['history'] and preview['remaining_attempts'] == 1
    from edara.framework.policy.db import ensure_schema
    from edara.framework.execution.output import pending_outputs
    ensure_schema(db)
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
        "observation_json,action,decision_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ('source-step', 'source-run', 0, 'source-step', 'fixture', '{}', 'seek_evidence',
         json.dumps({'action': 'seek_evidence'}), 'paused', 'fixture', 'origin'))
    db.conn.commit()
    pending = pending_outputs(db.conn)
    assert len(pending) == 1 and pending[0]['status'] == 'ready'
    assert consume() == GOOD
    assert consume() == GOOD and len(sent) == 2
    assert RuntimeService(db.conn).budget() == money
    assert [dict(r) for r in db.fetchall('SELECT * FROM execution_settlements ORDER BY rowid')] == settlements
    after = operations.get(origin)
    for key in ('request_json', 'raw', 'attempts', 'original_processing'):
        assert after[key] == original[key]
    assert operations.saved_result(origin)['result'] == bad
    assert consumed_output_receipt(db.conn, origin)['result'] == GOOD
    retained = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing')]
    assert failures and all(row in retained for row in failures)
