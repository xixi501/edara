import base64
from copy import deepcopy
import json

import pytest

from edara.framework.execution.correction import complete_validated, consumed_output_receipt, correction_preview, validate_preparation_output
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.preparation_tools import tool_schemas
from edara.framework.p1a.client import LiveModelClient
from tests.framework.experiment_fixture import implementation
from tests.framework.test_execution_operations import _raw
from tests.framework.test_output_correction import env


def packet():
    return {'protocol': 'experiment-preparation/v1', 'plan_version_id': 'plan',
            'plan': {'protocol': [{'node_id': 'measure', 'kind': 'compute'}]}, 'tool_schemas': tool_schemas()}


GOOD = {'action': 'search', 'reason': 'Find suitable public data', 'parameters': {'provider': 'github', 'query': 'data'}}


def run(client, *, output_contract=None):
    value = packet()
    return complete_validated(client, 'Prepare the existing task', json.dumps(value), job_id='origin', kind='preparation_step',
        validator=lambda raw: validate_preparation_output(raw, value), output_contract=output_contract)


@pytest.mark.parametrize('missing', ['reason', 'query', 'action'])
def test_preparation_missing_fields_correct_under_original_action_and_replay(env, missing):
    db, client, responses, sent, _ = env
    original = deepcopy(GOOD)
    if missing == 'query': original['parameters'].pop('query')
    elif missing == 'action': original = {'reason': GOOD['reason']}
    else: original.pop(missing)
    responses.extend([original, GOOD])
    assert run(client) == GOOD
    identity = client.last_call_id
    proof = consumed_output_receipt(db.conn, identity, job_id='origin')
    assert proof['result'] == GOOD and proof['requires'] == ['preparation_tool_validation']
    assert OperationService(db.conn).saved_result(identity)['result'] == original
    money = RuntimeService(db.conn).budget()
    assert run(client) == GOOD and len(sent) == 2 and RuntimeService(db.conn).budget() == money
    child = OperationService(db.conn).get(proof['correction_operation_id'])
    material = json.loads(child['request']['user'])
    assert material['locked_fields'] == ({} if missing == 'action' else {'action': 'search'})
    assert material['original_request']['user'] == json.dumps(packet())


def test_preparation_correction_cannot_switch_known_action(env):
    db, client, responses, sent, _ = env
    bad = deepcopy(GOOD); bad['parameters'].pop('query')
    changed = {'action': 'fetch_file', 'reason': 'Read a different source',
               'parameters': {'url': 'https://example.invalid/data', 'purpose': 'Read data'}}
    responses.extend([bad, changed])
    with pytest.raises(OutputIssue): run(client)
    assert len(sent) == 2


@pytest.mark.parametrize('where', ['root', 'parameters', 'unselected'])
def test_nonempty_unknown_preparation_content_stays_blocked_without_paid_correction(env, where):
    db, client, responses, sent, _ = env
    bad = deepcopy(GOOD); bad.pop('reason')
    if where == 'root': bad['unregistered'] = 'Keep this fact'
    elif where == 'parameters': bad['parameters']['unregistered'] = 'Keep this fact'
    else: bad.pop('action')
    responses.append(bad)
    with pytest.raises(OutputIssue): run(client)
    assert len(sent) == 1
    assert OperationService(db.conn).saved_result(client.last_call_id)['result'] == bad


def test_preparation_correction_is_bounded_across_reconstruction(env):
    db, client, responses, sent, _ = env
    bad = deepcopy(GOOD); bad['parameters'].pop('query')
    responses.extend([bad, bad, bad])
    with pytest.raises(OutputIssue) as error: run(client)
    assert error.value.diagnostics['classification'] == 'correction_exhausted'
    recreated = LiveModelClient(db, client.profile, budget_microusd=100000)
    with pytest.raises(OutputIssue): run(recreated)
    assert len(sent) == 3 and correction_preview(db.conn, client.last_call_id)['remaining_attempts'] == 0


def test_legacy_preparation_contract_has_no_new_correction_authority(env):
    db, client, responses, sent, _ = env
    new = contract_for_call('preparation_step', json.dumps(packet()))
    old = OutputContract(role='preparation_step', schema=new.output_schema, semantic_validator='preparation_step/v1')
    responses.append({'action': 'search', 'parameters': GOOD['parameters']})
    with pytest.raises(OutputIssue, match='no correction authority'):
        run(client, output_contract=old)
    assert len(sent) == 1


@pytest.mark.parametrize('role', ['research_reviewer', 'research_arbiter', 'experiment_subject'])
def test_preparation_mode_does_not_expand_independent_or_subject_authority(role):
    with pytest.raises(ValueError):
        OutputContract(version='structured-output/v2', role=role, schema={'type': 'object'},
                       semantic_validator='fixture', correction_policy={'mode': 'preparation_task'})


def test_preparation_implementation_correction_keeps_exact_plan(env):
    db, client, responses, sent, _ = env
    good = {'action': 'submit_implementation', 'reason': 'Implement the original protocol', 'implementation': implementation('plan')}
    bad = deepcopy(good); bad['implementation']['plan_version_id'] = 'other-plan'
    responses.extend([bad, good])
    assert run(client) == good and len(sent) == 2
    assert OperationService(db.conn).saved_result(client.last_call_id)['result'] == bad


def test_truncated_preparation_json_does_not_gain_correction_authority(env, monkeypatch):
    db, client, responses, sent, _ = env
    async def send(prepared, profile):
        sent.append(prepared)
        raw = _raw(prepared, content=json.dumps(GOOD), model=profile.model)
        body = json.loads(base64.b64decode(raw.body_base64))
        body['choices'][0]['finish_reason'] = 'length'
        return raw.model_copy(update={'body_base64': base64.b64encode(json.dumps(body).encode()).decode()})
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with pytest.raises(Exception): run(client)
    assert len(sent) == 1
