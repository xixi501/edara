"""Captured author text is a paid new draft, never a guessed JSON interpretation."""
from __future__ import annotations

import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.correction import (complete_validated, consumed_output_receipt,
                                                 correction_preview, RAW_REQUEST_PROTOCOL)
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import _raw
from tests.framework.test_output_correction import env, contract, GOOD


BAD = '{"claim":"A prospective hypothesis","evidence_refs":["e1"'
BAD_NEXT = '{"claim":"A clarified prospective hypothesis","evidence_refs":["e1"'


@pytest.fixture
def raw_env(env, monkeypatch):
    db, client, responses, sent, execution = env
    async def send(prepared, profile):
        sent.append(prepared)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        finish = 'stop'
        if isinstance(item, tuple):
            item, finish = item
        raw = _raw(prepared, content=item if isinstance(item,str) else json.dumps(item), model=profile.model)
        if finish != 'stop':
            body = json.loads(base64.b64decode(raw.body_base64))
            body['choices'][0]['finish_reason'] = finish
            raw = raw.model_copy(update={'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
        return raw
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    return env


def run(client, frozen=None, validator=lambda x:x):
    frozen = frozen or contract()
    return complete_validated(client,'task','{}',job_id='origin',kind=frozen.role,
                              output_contract=frozen,validator=validator)


def test_raw_author_reuses_paid_source_schema_and_metadata_with_readonly_preview(raw_env):
    db, client, responses, sent, _ = raw_env
    frozen = contract().model_copy(update={'metadata_echoes':{'author_contract_version':'fixture-author/v2'}})
    responses.append(BAD)
    with pytest.raises(OutputIssue):
        client.complete_json('task','{}',job_id='origin',kind=frozen.role,output_contract=frozen)
    origin=client.last_call_id; op=OperationService(db.conn).get(origin)
    original_raw=op['raw']; original_attempts=op['attempts']; before=db.conn.total_changes
    preview=correction_preview(db.conn,origin)
    assert preview['status']=='available_to_original_consumer' and preview['remaining_attempts']==2
    assert preview['source_format']=='captured_text' and preview['scientific_content_equal'] is False
    assert preview['quote']['cost_bound_microusd'] > 0 and preview['model_calls_required']==1
    assert db.conn.total_changes==before and len(sent)==1
    responses.append({**GOOD,'author_contract_version':'fixture-author/v2'})
    assert run(client,frozen)==GOOD
    packet=json.loads(sent[1].body['messages'][-1]['content'])
    assert packet['protocol']==RAW_REQUEST_PROTOCOL
    assert packet['original_output']==BAD and packet['previous_output']==BAD
    assert packet['original_output_kind']==packet['previous_output_kind']=='captured_text'
    assert packet['source_raw_id']==original_raw['raw_id'] and packet['source_raw_hash']==original_raw['raw_hash']
    assert packet['output_schema']==frozen.model_dump(mode='json',by_alias=True)['schema']
    receipt=consumed_output_receipt(db.conn,origin,job_id='origin')
    assert receipt['result']==GOOD and receipt['scientific_content_equal'] is False
    assert receipt['requires']==['independent_stage_review']
    assert OperationService(db.conn).get(origin)['raw']==original_raw
    assert OperationService(db.conn).get(origin)['attempts']==original_attempts
    money=RuntimeService(db.conn).budget()
    restarted=LiveModelClient(db,client.profile,budget_microusd=100_000)
    assert run(restarted,frozen)==GOOD and len(sent)==2
    assert RuntimeService(db.conn).budget()==money


@pytest.mark.parametrize('first_parsed',[False,True])
def test_second_raw_correction_uses_same_two_slots_and_captured_failure(raw_env,first_parsed):
    db,client,responses,sent,_=raw_env
    responses.extend([{'evidence_refs':['e1']} if first_parsed else BAD,BAD_NEXT,GOOD])
    assert run(client)==GOOD
    origin=client.last_call_id
    second=json.loads(sent[2].body['messages'][-1]['content'])
    assert second['correction_number']==2 and second['protocol']==RAW_REQUEST_PROTOCOL
    assert second['previous_output']==BAD_NEXT and second['previous_output_kind']=='captured_text'
    assert consumed_output_receipt(db.conn,origin)['result']==GOOD
    cost=RuntimeService(db.conn).budget()['settled_cost_microusd']
    assert run(client)==GOOD and len(sent)==3
    assert RuntimeService(db.conn).budget()['settled_cost_microusd']==cost


def test_raw_failures_exhaust_two_slots_across_client_restart(raw_env):
    db,client,responses,sent,_=raw_env
    responses.extend([BAD,BAD_NEXT,BAD_NEXT])
    for active in [client,LiveModelClient(db,client.profile,budget_microusd=100_000)]:
        with pytest.raises(OutputIssue) as failure:
            run(active)
        assert failure.value.diagnostics['classification']=='correction_exhausted'
    assert len(sent)==3
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n']==2
    assert correction_preview(db.conn,client.last_call_id)['remaining_attempts']==0


@pytest.mark.parametrize('role',['policy_selection','research_reviewer','research_arbiter','policy_audit'])
def test_raw_text_does_not_expand_policy_or_independent_review_authority(raw_env,role):
    db,client,responses,sent,_=raw_env
    if role in {'research_reviewer','research_arbiter'}:
        payload=json.loads(db.fetchone("SELECT payload FROM jobs WHERE job_id='origin'")['payload'])
        payload['reviewer_id']='independent-fixture'
        db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'",(json.dumps(payload),));db.conn.commit()
    frozen=contract('policy_task') if role=='policy_selection' else OutputContract(
        role=role,schema={'type':'object','properties':{'items':{'type':'object'}},'required':['items']},semantic_validator='fixture/v1')
    responses.append(BAD)
    with pytest.raises(OutputIssue):run(client,frozen)
    assert len(sent)==1


def test_raw_legacy_or_truncated_author_cannot_buy_correction(raw_env):
    _,client,responses,sent,_=raw_env
    responses.append((BAD,'length'))
    with pytest.raises((OutputIssue,FrameworkError)):run(client)
    assert len(sent)==1


def test_raw_legacy_author_has_no_correction_authority(raw_env):
    _,client,responses,sent,_=raw_env
    responses.append(BAD)
    with pytest.raises(OutputIssue):run(client,contract(legacy=True))
    assert len(sent)==1


def test_unknown_raw_correction_keeps_first_slot_pending(raw_env):
    db,client,responses,sent,_=raw_env
    responses.extend([BAD,FrameworkError('uncertain','No response known')])
    for _ in range(2):
        with pytest.raises(FrameworkError) as failure:run(client)
        assert failure.value.code=='outcome_unknown'
    assert len(sent)==2
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")['n']==1


def test_raw_correction_keeps_declared_binding_constants(raw_env):
    _,client,responses,sent,_=raw_env
    schema=contract().model_dump(mode='json',by_alias=True)['schema']
    schema['properties']['proposal_version_id']={'const':'proposal-original'}
    schema['required'].append('proposal_version_id')
    frozen=OutputContract(role='policy_author_experiment_plan',version='structured-output/v2',schema=schema,
        semantic_validator='experiment-plan-design/v2',correction_policy={'mode':'author_draft'})
    wanted={**GOOD,'proposal_version_id':'proposal-original'}
    responses.extend([BAD,wanted])
    assert run(client,frozen)==wanted
    packet=json.loads(sent[1].body['messages'][-1]['content'])
    assert packet['locked_fields']=={'proposal_version_id':'proposal-original'}
    assert client.last_output_receipt['requires']==['independent_stage_review']


@pytest.mark.parametrize('slot',[1,2])
def test_captured_raw_correction_resumes_after_receipt_loss_without_new_purchase(raw_env,monkeypatch,slot):
    import edara.framework.execution.correction as correction
    db,client,responses,sent,_=raw_env
    responses.extend([BAD]*slot+[GOOD])
    append=correction._append
    def lose_receipt(*args,**kwargs):
        if not kwargs.get('error'):raise RuntimeError('lost accepted correction receipt')
        return append(*args,**kwargs)
    with monkeypatch.context() as loss:
        loss.setattr(correction,'_append',lose_receipt)
        with pytest.raises(RuntimeError,match='lost accepted'):run(client)
    cost=RuntimeService(db.conn).budget()['settled_cost_microusd'];before=db.conn.total_changes
    preview=correction_preview(db.conn,client.last_call_id)
    assert preview['existing_raw_pending'] and preview['model_calls_required']==0 and preview['quote'] is None
    assert db.conn.total_changes==before
    assert run(client)==GOOD and len(sent)==slot+1
    assert RuntimeService(db.conn).budget()['settled_cost_microusd']==cost


def test_raw_pause_and_original_action_budget_are_enforced_before_send(raw_env):
    db,client,responses,sent,execution=raw_env
    prepared=client.prepare_json('task','{}',kind='policy_author_idea',output_contract=contract())
    RuntimeService(db.conn).bind_job('origin',execution['execution_id'],action_budget_microusd=prepared.quote.cost_bound_microusd)
    responses.append(BAD)
    with pytest.raises(FrameworkError) as budget:run(client)
    assert budget.value.code=='budget_exceeded' and len(sent)==1
    RuntimeService(db.conn).control(execution['execution_id'],'pause',expected_control_revision=0,idempotency_key='pause-raw')
    with pytest.raises(FrameworkError):run(client)
    assert len(sent)==1


def test_framework_consumer_failure_does_not_purchase_second_raw_correction(raw_env):
    _,client,responses,sent,_=raw_env
    responses.extend([BAD,GOOD])
    def framework(_):
        error=FrameworkError('contract_definition_invalid','undeclared implementation requirement')
        error.diagnostics={'classification':'program_contract','correctable':False}
        raise error
    with pytest.raises(OutputIssue):run(client,validator=framework)
    assert len(sent)==2


def test_ambiguous_field_ownership_is_not_selected_as_free_recovery(raw_env):
    db,client,responses,sent,_=raw_env
    schema=contract().model_dump(mode='json',by_alias=True)['schema']
    schema['properties'].update(resource_requirements={'type':'object','additionalProperties':True},
        seeds={'type':'array','items':{'type':'integer'}},limitations={'type':'array','items':{'type':'string'}})
    schema['required'].append('resource_requirements')
    frozen=OutputContract(role='policy_author_experiment_plan',version='structured-output/v2',schema=schema,
        semantic_validator='experiment-plan-design/v2',metadata_echoes={'author_contract_version':'fixture-plan/v2'},
        correction_policy={'mode':'author_draft'})
    # Closing before seeds or after limitations yields different legal field ownership.
    original='{"author_contract_version":"fixture-plan/v2","claim":"A prospective hypothesis","evidence_refs":["e1"],"resource_requirements":{"count":1,"seeds":[7],"limitations":["uncertain"]}'
    wanted={**GOOD,'resource_requirements':{'count':1},'seeds':[7],'limitations':['uncertain']}
    responses.extend([original,{**wanted,'author_contract_version':'fixture-plan/v2'}])
    assert run(client,frozen)==wanted and len(sent)==2
    op=OperationService(db.conn).get(client.last_call_id)
    assert op['original_processing']['status']=='invalid' and op['processing']['status']=='invalid'
    packet=json.loads(sent[1].body['messages'][-1]['content'])
    assert packet['original_output']==original and packet['original_output_kind']=='captured_text'
    assert client.last_output_receipt['scientific_content_equal'] is False
