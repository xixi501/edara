from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.correction import consumed_output_receipt, correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.review_reference_recovery import correct, specification, PROTOCOL
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from tests.framework.test_output_correction import env


OWN = 'packet:/target/payload/measurement'
UPSTREAM = 'packet:/upstream/0/payload/claim'


def task():
    packet = {'required_criteria': ['scope'], 'evidence': [], 'target': {'version_id': 'method', 'kind': 'method', 'payload': {'measurement': 'Short standalone tasks'}},
              'upstream': [{'version_id': 'idea', 'payload': {'claim': 'A broader target population'}}]}
    item = {'type': 'object', 'properties': {
        'verdict': {'enum': ['partial', 'pass']}, 'reason': {'type': 'string'},
        'required_changes': {'type': 'array', 'items': {'type': 'string'}},
        'artifact_refs': {'type': 'array', 'items': {'enum': [OWN, UPSTREAM]}, 'minItems': 1},
        'rubric': {'type': 'object', 'properties': {'responsible_version': {'enum': ['method', 'idea']},
            'required_by': {'type': 'string'}}, 'required': ['responsible_version', 'required_by'], 'additionalProperties': False}},
        'required': ['verdict', 'reason', 'required_changes', 'artifact_refs', 'rubric'], 'additionalProperties': False}
    schema = {'type': 'object', 'properties': {'items': {'type': 'object', 'properties': {'scope': item},
        'required': ['scope'], 'additionalProperties': False}, 'carried_limits': {'type': 'array', 'items': {'type': 'string'}}},
        'required': ['items', 'carried_limits'], 'additionalProperties': False}
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture/v1')
    output = {'items': {'scope': {'verdict': 'partial', 'reason': 'Population and measurement do not match.',
        'required_changes': ['Repair the population or measurement.'], 'artifact_refs': [UPSTREAM],
        'rubric': {'responsible_version': 'method', 'required_by': 'method_to_proposal'}}}, 'carried_limits': []}
    return canonical({'packet': packet, 'role': 'reviewer', 'stage': 'method'}), contract, output


def capture(client, responses, *, first_shape=False):
    user, contract, output = task()
    client.db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (canonical({'reviewer_id': 'reviewer'}),))
    client.db.conn.commit()
    initial = deepcopy(output)
    if first_shape:
        del initial['carried_limits']
        responses.extend([initial, {'repairs': [{'field': '/carried_limits', 'operation': 'set', 'value': []}]}])
    else:
        responses.append(initial)
    assert client.complete_json('review', user, job_id='origin', kind='research_reviewer', output_contract=contract) == output
    return client.last_call_id, output


def addition():
    return {'additions': [{'criterion': 'scope', 'references': [OWN]}]}


@pytest.mark.parametrize('first_shape', [False, True])
def test_append_only_preserves_negative_judgment_and_replays_without_spending(env, first_shape):
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=first_shape)
    raw_before = OperationService(db.conn).get(origin)['raw']
    history_before = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    changes = db.conn.total_changes
    preview = correction_preview(db.conn, origin)
    assert preview['recovery_kind'] == PROTOCOL and preview['remaining_attempts'] == 2 - first_shape
    assert db.conn.total_changes == changes
    responses.append(addition())
    result = correct(client, origin, job_id='origin')
    expected = deepcopy(previous); expected['items']['scope']['artifact_refs'].append(OWN)
    assert result == expected
    assert len(sent) == 2 + first_shape
    budget = RuntimeService(db.conn).budget()
    assert consumed_output_receipt(db.conn, origin)['result'] == expected
    assert correct(client, origin, job_id='origin') == expected
    assert RuntimeService(db.conn).budget() == budget and len(sent) == 2 + first_shape
    after = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(r in after for r in history_before)
    assert OperationService(db.conn).get(origin)['raw'] == raw_before


@pytest.mark.parametrize('bad', [
    {'additions': [{'criterion': 'scope', 'references': [UPSTREAM]}]},
    {'additions': [{'criterion': 'scope', 'references': ['packet:/target/payload/absent']}]},
    {'additions': []},
    {'items': {'scope': {'verdict': 'pass'}}},
])
def test_last_slot_cannot_change_responsibility_or_rebuy_a_review(env, bad):
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    responses.append(bad)
    with pytest.raises(OutputIssue):
        correct(client, origin, job_id='origin')
    with pytest.raises(OutputIssue):
        correct(client, origin, job_id='origin')
    assert len(sent) == 3
    assert correction_preview(db.conn, origin)['remaining_attempts'] == 0
    assert consumed_output_receipt(db.conn, origin)['result'] == previous


def test_unknown_correction_keeps_its_original_slot(env):
    # The common R2 transport checks are exercised by raising after dispatch.
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    responses.append(RuntimeError('uncertain after dispatch'))
    with pytest.raises(Exception):
        correct(client, origin, job_id='origin')
    responses.append(addition())
    with pytest.raises(Exception):
        correct(client, origin, job_id='origin')
    assert len(sent) == 3


def test_no_new_opinion_for_complete_or_invalid_reference_scope(env):
    _, client, responses, _, _ = env
    user, contract, output = task()
    request = {'user': user, 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    output['items']['scope']['artifact_refs'].append(OWN)
    assert specification(request, output) == []
    output['items']['scope']['artifact_refs'] = ['packet:/outside']
    with pytest.raises(OutputIssue):
        specification(request, output)


def test_original_review_consumer_revalidates_completed_negative_finding(env, monkeypatch):
    from edara.framework.research import reviews
    from edara.framework.execution.review_reference_recovery import missing_reference
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    packet = json.loads(task()[0])['packet']
    def validate(value, criteria, packet, *, arbiter):
        if missing_reference(value['items']['scope'], packet):
            error = FrameworkError('review_output_invalid', 'Missing responsible-version citation')
            error.diagnostics = {'classification': PROTOCOL}
            raise error
        return value
    monkeypatch.setattr(reviews, '_validate_output', validate)
    responses.append(addition())
    result = reviews._validate_or_complete_references(db, client, previous, ['scope'], packet,
        job_id='origin', operation_id=origin)
    assert result['items']['scope']['verdict'] == 'partial'
    assert result['items']['scope']['required_changes'] == previous['items']['scope']['required_changes']
    assert len(sent) == 3
