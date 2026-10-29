"""One explicitly authorized C2 completion; prior scientific items remain locked."""
from copy import deepcopy
from contextlib import contextmanager
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution import correction as c2
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import record_semantic_failure
from edara.framework.execution.output_contract import OutputContract,OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical,transaction
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job,finish_job
from tests.framework.test_research_rounds import research,make_round_request,start_round,CAP
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_topic_core_contracts import topic


def choice(identity,verdict='supporting'):
    return {'candidate_id':identity,'verdict':verdict,'reason':'Original scientific reason '+identity,'limitations':['Only metadata was assessed']}


@pytest.fixture
def completion(research,monkeypatch,request):
    db,service,contract=research
    from edara.framework.policy import research_rounds
    record=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
    packet=contracts.build_packet(kind='paper_selection',topic=topic(),round_id=record['round_id'],candidates=[{'candidate_id':i,'title':i,'source':'fixture','abstract':'A bounded source'} for i in ['a','b','c']])
    schema=contracts.output_schema('paper_selection',packet)
    schema['properties']['items'].pop('minItems',None);schema['properties']['items'].pop('maxItems',None)
    frozen=OutputContract(role='topic_paper_selection',schema=schema,semantic_validator='topic_paper_selection/v1',metadata_echoes={'packet_id':packet['packet_id']},wire_version='schema-only/v1')
    original={'items':[choice('a','accepted'),choice('b')],'packet_id':packet['packet_id']}
    responses=[original];sent=[]
    async def send(prepared,profile):
        sent.append(prepared)
        value=responses.pop(0)
        if isinstance(value,Exception):raise value
        return _raw(prepared,content=json.dumps(value),model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-completion-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    profile=_profile()
    if getattr(request,'param',None)=='maximum':
        from tests.framework.test_p1a_max_capacity import maximum_profile
        profile=maximum_profile(capacity_policy='max_available/v2',context_window=20000)
    client=LiveModelClient(db,profile,budget_microusd=CAP)
    with execution_scope(db,kind='paper-selection-fixture',config={'mode':'fake','round_id':record['round_id'],
            'fixture_model_config':profile.model_dump(mode='json')},budget_microusd=CAP) as execution:
        job=start_job(db,kind='core-origin',phase='policy_actions',payload={'packet':packet})
        with job_scope(db,job):
            client.complete_json('Choose the original candidates.',canonical(packet),job_id=job,kind='topic_paper_selection',output_contract=frozen)
            origin=client.last_call_id
            error=record_semantic_failure(db.conn,origin,FrameworkError('missing_candidate','Candidate c has not been assessed'),'core-fixture/v1')
            finish_job(db,job,status='blocked',error=error)
        RuntimeService(db.conn).finish(execution['execution_id'],'waiting',result={'status':'output_blocked'})
    yield {'db':db,'client':client,'responses':responses,'sent':sent,'origin':origin,'packet':packet,'record':record,'original':original}


@contextmanager
def repair(case,*,key='repair',authority=None,transport=None,capacity=None,model_config=None):
    db=case['db'];origin=case['origin']
    auth=authority or c2.build_core_completion_authorization(db.conn,origin)
    config={'mode':'fake','round_id':case['record']['round_id'],c2.COMPLETION_FIELD:auth}
    if transport is not None:config[c2.COMPLETION_TRANSPORT_FIELD]=transport
    if capacity is not None:config[c2.COMPLETION_CAPACITY_FIELD]=capacity
    if model_config is not None:config[c2.COMPLETION_PROFILE_FIELD]=model_config
    command={'kind':'output_correction','origin_operation_id':origin}
    c2.validate_core_completion_authorization(db.conn,command,config,source='human')
    runtime=RuntimeService(db.conn)
    execution=runtime.submit(command,idempotency_key=key,source='human',actor='fixture-user',budget_microusd=CAP,config=config)
    with execution_scope(db,kind='output_correction',execution_id=execution['execution_id']):
        job=start_job(db,kind='output_correction_consumer',phase='technical_repair',payload={'origin_operation_id':origin})
        with job_scope(db,job):
            with transaction(db.conn):
                OperationService(db.conn)._binding(OperationService(db.conn).get(origin),job,publish=True)
            yield job,execution
            finish_job(db,job,result={'consumer_complete':True})
        runtime.finish(execution['execution_id'],result={'correction_complete':True})


def complete(case,job):
    return c2.correct_output(case['client'],case['origin'],job_id=job,
        validator=lambda value:contracts.validate_selection(value,case['packet']).model_dump(mode='json'),
        error=FrameworkError('missing_candidate','A candidate was omitted'))


def test_original_format_slot_does_not_authorize_scientific_completion(completion):
    c=completion;db=c['db'];before=db.conn.total_changes
    value=c2.build_core_completion_authorization(db.conn,c['origin'])
    assert value['missing_candidate_ids']==['c'] and value['max_attempts']==1
    assert db.conn.total_changes==before
    assert c2.correction_preview(db.conn,c['origin'])['status']=='forbidden'
    assert len(c['sent'])==1
    assert 'correction_policy' not in OperationService(db.conn).get(c['origin'])['request']['output_contract']


def test_one_new_c2_call_preserves_old_items_and_replays_without_current_authority(completion):
    c=completion;db=c['db'];op=OperationService(db.conn).get(c['origin'])
    protected={k:deepcopy(op[k]) for k in ['request_json','profile_json','raw','attempts','original_processing']}
    good={'items':[choice('a','accepted'),choice('b'),choice('c','deferred')]}
    c['responses'].append(good)
    with repair(c) as (job,execution):
        value=complete(c,job);assert value==good
        assert complete(c,job)==good and len(c['sent'])==2
        payload=json.loads(c['sent'][1].body['messages'][-1]['content'])
        assert payload['protocol']=='output-correction/v4'
        assert payload['completion_authority']['execution_id']==execution['execution_id']
        assert payload['output_schema']['properties']['items']['prefixItems'][0]['const']==good['items'][0]
    before=db.conn.total_changes
    receipt=c2.consumed_output_receipt(db.conn,c['origin'])
    assert receipt['result']==good and receipt['scientific_content_equal'] is False
    assert receipt['requires']==['independent_core_review']
    assert db.conn.total_changes==before and len(c['sent'])==2
    after=OperationService(db.conn).get(c['origin'])
    assert {k:after[k] for k in protected}==protected
    assert c2.correction_preview(db.conn,c['origin'])['remaining_attempts']==0


@pytest.mark.parametrize('change',['verdict','reason','order'])
def test_old_scientific_items_cannot_be_changed_and_limit_never_resets(completion,change):
    c=completion;good={'items':[choice('a','accepted'),choice('b'),choice('c','deferred')]}
    if change=='verdict':good['items'][0]['verdict']='rejected'
    elif change=='reason':good['items'][0]['reason']='A newly invented judgment'
    else:good['items'][0],good['items'][1]=good['items'][1],good['items'][0]
    c['responses'].append(good)
    with repair(c) as (job,_):
        with pytest.raises(OutputIssue):complete(c,job)
        assert len(c['sent'])==2
        with pytest.raises(OutputIssue):complete(c,job)
        assert len(c['sent'])==2
        preview=c2.correction_preview(c['db'].conn,c['origin'])
        assert preview['remaining_attempts']==0 and preview['status']=='exhausted'


@pytest.mark.parametrize('field,value',[('raw_hash','0'*64),('round_id','round-other'),('missing_candidate_ids',['a']),('max_attempts',2)])
def test_frozen_authority_cannot_be_widened(completion,field,value):
    c=completion;auth=c2.build_core_completion_authorization(c['db'].conn,c['origin']);auth[field]=value
    with pytest.raises(FrameworkError):
        with repair(c,authority=auth):pass
    assert len(c['sent'])==1


@pytest.mark.parametrize('transport',[None,c2.DELTA_COMPLETION_TRANSPORT])
def test_unknown_completion_never_creates_another_slot(completion,transport):
    c=completion;c['responses'].append(FrameworkError('uncertain','Fixture delivery cannot be proved'))
    with repair(c,transport=transport) as (job,_):
        for _ in range(2):
            with pytest.raises(FrameworkError) as error:complete(c,job)
            assert error.value.code=='outcome_unknown'
        assert len(c['sent'])==2
        preview=c2.correction_preview(c['db'].conn,c['origin'])
        assert preview['status']=='waiting_original_correction' and preview['remaining_attempts']==0
        assert c['db'].fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")['n']==1


def test_frozen_child_authority_and_const_schema_cannot_be_replaced(completion):
    c=completion;c['responses'].append({'items':[choice('a','accepted'),choice('b'),choice('c','deferred')]})
    with repair(c) as (job,_):
        complete(c,job)
        child=OperationService(c['db'].conn).get(c['client'].last_output_receipt['correction_operation_id'])
        for field in ['completion_authority','effective_contract_sha256']:
            request=deepcopy(child['request']);material=json.loads(request['user'])
            if field=='completion_authority':material[field]['config_sha256']='0'*64
            else:material[field]='0'*64
            request['user']=canonical(material)
            with pytest.raises(FrameworkError):c2.validate_correction_request(c['db'].conn,child['job_id'],request)
        request=deepcopy(child['request'])
        request['output_contract']['schema']['properties']['items']['prefixItems'][0]['const']['verdict']='rejected'
        with pytest.raises(FrameworkError):c2.validate_correction_request(c['db'].conn,child['job_id'],request)
        assert len(c['sent'])==2



def test_missing_items_transport_preserves_complete_material_and_replays_merge(completion):
    c=completion;db=c['db'];before=db.conn.total_changes
    preview=c2.core_completion_preflight(db.conn,c['origin'])
    assert db.conn.total_changes==before and preview['authority_is_draft']
    assert preview['capacity']['status']=='fits_conservative_wire_bound'
    assert not preview['execution_or_slot_created'] and len(c['sent'])==1
    origin=OperationService(db.conn).get(c['origin'])
    protected={k:deepcopy(origin[k]) for k in ['request_json','profile_json','raw','attempts','original_processing']}
    c['responses'].append({'items':[choice('c','deferred')]})
    with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT) as (job,execution):
        actual=c2.core_completion_preflight(db.conn,c['origin'],completion_execution_id=execution['execution_id'])
        assert not actual['authority_is_draft']
        good=complete(c,job)
        assert good=={'items':[choice('a','accepted'),choice('b'),choice('c','deferred')]}
        material=json.loads(c['sent'][1].body['messages'][-1]['content'])
        assert material['protocol']=='output-correction/v5'
        assert material['original_request']['system']==origin['request']['system']
        assert material['original_request']['user_packet']==json.loads(origin['request']['user'])
        assert material['original_request']['user_sha256']==c2.digest(origin['request']['user'])
        assert 'original_output' not in material and 'previous_output' not in material
        assert material['output_schema']['properties']['items']['minItems']==1
        assert complete(c,job)==good and len(c['sent'])==2
    before=db.conn.total_changes
    assert c2.consumed_output_receipt(db.conn,c['origin'])['result']==good
    assert db.conn.total_changes==before and len(c['sent'])==2
    after=OperationService(db.conn).get(c['origin'])
    assert {k:after[k] for k in protected}==protected
    row=db.fetchone("SELECT result_json FROM execution_processing WHERE operation_id=? AND processor_version='output-correction/v1:1'",(c['origin'],))
    assert json.loads(row['result_json'])['completion_projection']['protocol']=='missing-items/v1'


@pytest.mark.parametrize('items',[
    [choice('a','rejected')], [choice('c'),choice('c')], [choice('other')],
    [choice('a','accepted'),choice('b'),choice('c')]])
def test_missing_items_transport_cannot_resample_or_add_scientific_items(completion,items):
    c=completion;c['responses'].append({'items':items})
    with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT) as (job,_):
        with pytest.raises(OutputIssue):complete(c,job)
        with pytest.raises(OutputIssue):complete(c,job)
        assert len(c['sent'])==2
        assert c2.correction_preview(c['db'].conn,c['origin'])['remaining_attempts']==0


def test_missing_items_preflight_blocks_before_allocating_slot(completion,monkeypatch):
    c=completion;c['client'].profile=c['client'].profile.model_copy(update={'context_window':100})
    with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT) as (job,_):
        with pytest.raises(FrameworkError) as failure:complete(c,job)
        assert failure.value.code=='context_capacity'
        assert len(c['sent'])==1 and not c2._history(c['db'].conn,c['origin'])


def test_missing_items_transport_raw_and_projection_binding_cannot_change(completion):
    c=completion;c['responses'].append({'items':[choice('c')]})
    with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT) as (job,_):
        complete(c,job)
        child=OperationService(c['db'].conn).get(c['client'].last_output_receipt['correction_operation_id'])
        for field in ['original_output_sha256','previous_output_sha256','preserved_items_sha256','missing_candidate_ids','source_raw_hash']:
            request=deepcopy(child['request']);material=json.loads(request['user'])
            material[field]=['a'] if field=='missing_candidate_ids' else '0'*64
            request['user']=canonical(material)
            with pytest.raises(FrameworkError):c2.validate_correction_request(c['db'].conn,child['job_id'],request)
        assert len(c['sent'])==2


@pytest.mark.parametrize('completion',['maximum'],indirect=True)
def test_complete_wire_gets_only_a_lower_child_output_ceiling_and_original_replays(completion):
    from edara.framework.domain.live import ModelProfile
    c=completion;db=c['db'];origin=OperationService(db.conn).get(c['origin'])
    protected={key:deepcopy(origin[key]) for key in ['profile_json','request_json','raw','attempts']}
    before=db.conn.total_changes
    blocked=c2.core_completion_preflight(db.conn,c['origin'])
    assert blocked['budget_blockers']==['context_capacity']
    limited=c2.build_core_completion_capacity(db.conn,c['origin'])
    assert limited['preflight']['capacity']['status']=='fits_conservative_wire_bound'
    assert limited['preflight']['capacity']['context_headroom']>=0
    expected=deepcopy(origin['profile']);expected['max_output_tokens']=limited['capacity']['max_output_tokens']
    assert limited['model_config']==expected and 0<expected['max_output_tokens']<origin['profile']['max_output_tokens']
    assert db.conn.total_changes==before and len(c['sent'])==1
    c['client'].profile=ModelProfile.model_validate(limited['model_config'])
    c['responses'].append({'items':[choice('c','deferred')]})
    with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT,capacity=limited['capacity'],model_config=limited['model_config']) as (job,execution):
        actual=c2.core_completion_preflight(db.conn,c['origin'],completion_execution_id=execution['execution_id'])
        assert actual['capacity']['output_limit']<=expected['max_output_tokens']
        good=complete(c,job)
        assert complete(c,job)==good and len(c['sent'])==2
        child=OperationService(db.conn).get(c['client'].last_output_receipt['correction_operation_id'])
        assert child['profile']==expected
        assert json.loads(child['request']['user'])['completion_authority']['capacity']==limited['capacity']
        altered=deepcopy(child['request']);altered['prepared']['output_limit']+=1
        with pytest.raises(FrameworkError):c2.validate_correction_request(db.conn,child['job_id'],altered)
    assert c2.consumed_output_receipt(db.conn,c['origin'])['result']==good
    after=OperationService(db.conn).get(c['origin'])
    assert {key:after[key] for key in protected}==protected and len(c['sent'])==2


@pytest.mark.parametrize('completion',['maximum'],indirect=True)
@pytest.mark.parametrize('defect',['increase','price','account','unbound_client'])
def test_child_output_cap_cannot_change_price_identity_or_increase_original_authority(completion,defect):
    c=completion;limited=c2.build_core_completion_capacity(c['db'].conn,c['origin'])
    capacity=deepcopy(limited['capacity']);profile=deepcopy(limited['model_config'])
    if defect=='increase':
        capacity['max_output_tokens']=c['client'].profile.max_output_tokens+1
        profile['max_output_tokens']=capacity['max_output_tokens']
    elif defect=='price':profile['pricing']['output_microusd_per_million']+=1
    elif defect=='account':profile['account_id']='different-account'
    with pytest.raises(FrameworkError) as failure:
        with repair(c,transport=c2.DELTA_COMPLETION_TRANSPORT,capacity=capacity,model_config=profile) as (job,_):
            complete(c,job)
    assert failure.value.code=='output_completion_capacity_invalid'
    assert len(c['sent'])==1 and not c2._history(c['db'].conn,c['origin'])
