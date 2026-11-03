"""Fixtures and boundary tests for exact retained rejected-request liabilities."""
from __future__ import annotations

import base64
from copy import deepcopy
import json
import uuid

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.retained_liabilities import describe, preview, validate_config, validated_operation_ids
from edara.framework.policy.entrypoints import start_job
from edara.framework.providers.live import prepare_call
from tests.framework.test_research_versions import research
from tests.framework.test_p1a_live_ledger import _profile

PLAN_CONFIG={'mode':'fake','policy_protocol':'research/offers-v2','authorization_scope':'research_plan',
             'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'}}


def liability_rows(conn, operation_id):
    tables={
        'operation':('execution_operations','operation_id'),
        'attempts':('execution_attempts','operation_id'),
        'raw':('execution_raw_responses','operation_id'),
        'settlements':('execution_settlements','operation_id'),
        'processing':('execution_processing','operation_id'),
        'call':('calls','call_id'),
    }
    return {name:[dict(r) for r in conn.execute('SELECT * FROM '+table+' WHERE '+key+'=? ORDER BY rowid',(operation_id,))]
            for name,(table,key) in tables.items()}


def captured_rejection(db, *, budget=1_000_000, operation_id=None, config=None, free=False):
    """Actual R2 capture/process, no HTTP send, then an inactive failed Policy root."""
    profile=_profile()
    if free:
        profile=profile.model_copy(update={'pricing':profile.pricing.model_copy(update={
            'input_microusd_per_million':0,'output_microusd_per_million':0,'cached_input_microusd_per_million':0})})
    configuration={**PLAN_CONFIG,'profile':profile.model_dump(mode='json'),**(config or {})}
    operation_id=operation_id or 'retained-test-'+uuid.uuid4().hex
    runtime=RuntimeService(db.conn)
    with execution_scope(db,kind='policy',source='cli',actor='fixture-user',config=configuration,budget_microusd=budget) as execution:
        from edara.framework.policy.science import PolicyScienceService
        from edara.framework.research.service import ResearchService
        science=PolicyScienceService(db.conn);science.initialize()
        science.ensure_mandate(ResearchService(db.conn).current_contract()['version_id'])
        science.configure_research_tree(configuration,execution['execution_id'])
        job=start_job(db,kind='policy',phase='policy',payload={'fixture':'original rejected request'})
        prepared=prepare_call(profile,[SystemMessage(content='A fixed rejected policy request'),HumanMessage(content='Original oversized fixture input')],[],output_limit=4096)
        request={'system':'A fixed rejected policy request','user':'Original oversized fixture input','prepared':prepared.model_dump(mode='json')}
        operations=OperationService(db.conn);operations.initialize()
        operations.prepare(operation_id,job_id=job,kind='policy_selection',profile=profile,prepared=prepared,request=request)
        operations.claim(operation_id)
        error={'error':{'type':'invalid_request_error','code':'invalid_request_error',
            'message':"This model's maximum context length is 100 tokens. However, you requested 200 tokens. Please reduce the length of the messages or completion."}}
        raw=RawModelResponse(status_code=400,headers={},request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(error).encode()).decode())
        operations.capture_raw(operation_id,1,raw)
        with pytest.raises(FrameworkError):operations.process_saved(operation_id)
        db.execute("UPDATE jobs SET status='failed' WHERE job_id=?",(job,));db.conn.commit()
        runtime.finish(execution['execution_id'],'failed',error='Captured context rejection; billing remains unconfirmed')
    value=describe(db.conn,operation_id)
    assert OperationService(db.conn).get(operation_id)['processing']['error_code']=='model_context_exceeded'
    return {'execution_id':execution['execution_id'],'operation_id':operation_id,'profile':profile,
            'prepared':prepared,'request':request,'held_microusd':value['held_microusd'],
            'descriptor':value,'rows':liability_rows(db.conn,operation_id)}


def authorized_config(db, predecessor, operation_id, cap=1_000_000, **extra):
    return {**PLAN_CONFIG,'engineering_predecessor_execution_id':predecessor,
            'retained_billing_liabilities':{'protocol':'retained-rejected-billing/v1',
                'authorization_id':'explicit-fixture-user-authorization','authorization_sha256':'a'*64,
                'topic_budget_limit_microusd':cap,'operations':[describe(db.conn,operation_id)]},**extra}


def test_preview_keeps_full_liability_and_does_not_write_any_original_row(research):
    db,_,_=research;original=captured_rejection(db)
    config=authorized_config(db,original['execution_id'],original['operation_id'])
    before=RuntimeService(db.conn).budget();changes=db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    try:
        result=preview(db.conn,config)
        assert result['valid'] and result['authorized_operation_ids']==[original['operation_id']]
        assert result['retained_hold_microusd']==original['held_microusd']>0
        assert result['topic_budget']==before
        assert result['topic_budget']['available_microusd']==1_000_000-original['held_microusd']
        assert db.conn.total_changes==changes
    finally:db.conn.execute('PRAGMA query_only=OFF')
    assert liability_rows(db.conn,original['operation_id'])==original['rows']


@pytest.mark.parametrize('key,value',[('attempt_number',2),('origin_execution_id','foreign'),
    ('request_sha256','f'*64),('request_fingerprint','f'*64),('raw_id','foreign'),
    ('raw_sha256','f'*64),('held_microusd',0),('http_status',200)])
def test_exact_authorization_cannot_be_retargeted_or_discounted(research,key,value):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    config['retained_billing_liabilities']['operations'][0][key]=value
    assert not preview(db.conn,config)['valid']
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


def test_absent_authorization_does_not_release_or_cover_the_hold(research):
    db,_,_=research;old=captured_rejection(db)
    result=preview(db.conn,{**PLAN_CONFIG,'engineering_predecessor_execution_id':old['execution_id']})
    assert not result['valid'] and not result['authorized_operation_ids']
    assert result['topic_budget']['outstanding_hold_microusd']==old['held_microusd']


def test_retained_authorization_cannot_raise_or_reset_topic_cap(research):
    db,_,_=research;old=captured_rejection(db)
    config=authorized_config(db,old['execution_id'],old['operation_id'],cap=2_000_000)
    assert not preview(db.conn,config)['valid']
    assert RuntimeService(db.conn).budget()['limit_microusd']==1_000_000


def test_explicit_grants_preserve_frozen_liability_authorization(research):
    db,_,_=research;old=captured_rejection(db)
    config=authorized_config(db,old['execution_id'],old['operation_id'])
    frozen=deepcopy(config);runtime=RuntimeService(db.conn)
    for number,amount in enumerate((100_000,200_000)):
        options=dict(idempotency_key=f'additional-{number}',actor='user',reason='Explicit extra research budget')
        receipt=runtime.grant('topic',amount,**options)
        assert runtime.grant('topic',amount,**options)==receipt
        changes=db.conn.total_changes
        db.conn.execute('PRAGMA query_only=ON')
        try:
            current=preview(db.conn,config)
            assert current['valid'],current
            assert db.conn.total_changes==changes
        finally:db.conn.execute('PRAGMA query_only=OFF')
        assert current['retained_hold_microusd']==old['held_microusd']
        assert current['topic_budget']['unknown_hold_microusd']==old['held_microusd']
        assert config==frozen and liability_rows(db.conn,old['operation_id'])==old['rows']
    assert runtime.retains_budget_limit('topic',1_100_000), 'A later authorization includes the first grant already'
    assert not runtime.retains_budget_limit('topic',1_150_000), 'A fabricated intermediate ceiling is not a receipt'
    assert not runtime.retains_budget_limit('topic',1_400_000)


@pytest.mark.parametrize('fault',['unreceipted_increase','decrease','run_grant','grant_row_only','increase_after_grant'])
def test_budget_changes_without_matching_topic_receipts_remain_invalid(research,fault):
    db,_,_=research;old=captured_rejection(db)
    config=authorized_config(db,old['execution_id'],old['operation_id']);runtime=RuntimeService(db.conn)
    if fault in {'run_grant','increase_after_grant'}:
        runtime.grant('run:'+old['execution_id'] if fault=='run_grant' else 'topic',100_000,
                      idempotency_key='different-authority',actor='user',reason='Explicit scoped grant')
    if fault=='grant_row_only':
        db.execute("INSERT INTO execution_grants VALUES('missing-command','topic',100000,'user','unreceipted',NULL,'fixture')")
    db.execute("UPDATE execution_scopes SET limit_microusd=limit_microusd+? WHERE scope_id='topic'",
               (-100_000 if fault=='decrease' else 100_000,))
    db.conn.commit()
    assert not preview(db.conn,config)['valid']
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


def pending_zero_cost_operation(db, *, kind, round_id=None):
    """A distinct later R2 liability with zero money, but a real unresolved state."""
    from edara.framework.execution.store import digest
    profile=_profile();profile=profile.model_copy(update={'pricing':profile.pricing.model_copy(update={
        'input_microusd_per_million':0,'output_microusd_per_million':0,'cached_input_microusd_per_million':0})})
    identity='future-'+uuid.uuid4().hex
    with execution_scope(db,kind='pending-fixture',config={'mode':'fake','profile':profile.model_dump(mode='json'),
            **({'round_id':round_id} if round_id else {})},budget_microusd=1_000_000) as execution:
        job=start_job(db,kind='model',phase='fixture',payload={'identity':identity})
        prepared=prepare_call(profile,[SystemMessage(content='Future independent request'),HumanMessage(content=identity)],[],output_limit=100)
        request={'system':'Future independent request','user':identity,'prepared':prepared.model_dump(mode='json')}
        ops=OperationService(db.conn);ops.prepare(identity,job_id=job,kind='fixture',profile=profile,prepared=prepared,request=request);ops.claim(identity)
        if kind=='transport':ops.record_failure(identity,1,FrameworkError('response_lost','Unknown delivery'))
        else:
            body={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'{"verdict":"reject"}'}}]}
            raw=RawModelResponse(status_code=200,headers={},request_fingerprint=prepared.request_fingerprint,body_base64=base64.b64encode(json.dumps(body).encode()).decode())
            ops.capture_raw(identity,1,raw);ops.process_saved(identity)
        RuntimeService(db.conn).finish(execution['execution_id'],'failed',error='Retained future uncertainty fixture')
    assert OperationService(db.conn).get(identity)['attempts'][0]['held_microusd']==0
    return identity


@pytest.mark.parametrize('kind',['transport','billing'])
def test_other_zero_cost_unknown_is_not_covered_by_this_authorization(research,kind):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    future=pending_zero_cost_operation(db,kind=kind)
    result=preview(db.conn,config)
    assert not result['valid'] and any(x.get('operation_id')==future for x in result['blocking_reasons'])
    assert old['operation_id'] in result['authorized_operation_ids']
    from edara.framework.execution.retained_liabilities import unresolved
    old_job = OperationService(db.conn).get(old['operation_id'])['job_id']
    future_job = OperationService(db.conn).get(future)['job_id']
    assert unresolved(db.conn, job_ids=[old_job], covered=[old['operation_id']]) == []
    assert any(x['operation_id'] == future for x in unresolved(db.conn,
        job_ids=[future_job], covered=[old['operation_id']]))
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


@pytest.mark.parametrize('transport',['not_sent','outcome_unknown','dispatching'])
def test_captured_record_cannot_mask_a_wrong_transport_state(research,transport):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    db.execute('UPDATE execution_attempts SET transport_status=? WHERE operation_id=?',(transport,old['operation_id']));db.conn.commit()
    assert not preview(db.conn,config)['valid']


def test_another_unknown_attempt_of_same_operation_is_not_authorized(research):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    attempt=dict(db.fetchone('SELECT * FROM execution_attempts WHERE operation_id=?',(old['operation_id'],)))
    attempt.update(number=2,transport_status='outcome_unknown',billing_status='billing_unknown',quote_microusd=0,held_microusd=0)
    fields=list(attempt);db.execute('INSERT INTO execution_attempts('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',tuple(attempt[k] for k in fields));db.conn.commit()
    assert not preview(db.conn,config)['valid']


def test_http_200_scientific_rejection_is_not_a_retained_context_rejection(research):
    db,_,_=research;old=captured_rejection(db);future=pending_zero_cost_operation(db,kind='billing')
    other=OperationService(db.conn).get(future)
    config=authorized_config(db,other['execution_id'],future)
    assert not preview(db.conn,config)['valid']


def test_engineering_submit_without_authorization_rejects_before_creating_a_root(research):
    db,_,_=research;old=captured_rejection(db);runtime=RuntimeService(db.conn)
    before=db.fetchone('SELECT COUNT(*) n FROM execution_state')['n']
    with pytest.raises(FrameworkError):
        runtime.submit({'kind':'policy'},idempotency_key='unapproved-engineering',source='cli',budget_microusd=1_000_000,
                       config={**PLAN_CONFIG,'engineering_predecessor_execution_id':old['execution_id']})
    assert db.fetchone('SELECT COUNT(*) n FROM execution_state')['n']==before


@pytest.mark.parametrize('source,actor,kind',[('system','arbitrary-worker','policy'),('cli','user','experiment')])
def test_unrelated_entrypoints_cannot_consume_retained_authorization(research,source,actor,kind):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    with pytest.raises(FrameworkError):RuntimeService(db.conn).submit({'kind':kind},idempotency_key='wrong-entry',source=source,actor=actor,budget_microusd=1_000_000,config=config)


def test_explicit_authorization_survives_a_later_engineering_ancestor_and_projects_current_tree(research):
    from edara.framework.policy import research_tree as tree
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'])
    original_tree=db.fetchone('SELECT data_json FROM policy_research_tree_config')['data_json']
    with execution_scope(db,kind='policy',source='system',actor='policy-commander',config=config,budget_microusd=1_000_000) as child:
        tree._no_pending(db.conn)
        assert tree.configuration(db.conn)['execution_id']==child['execution_id']
        assert tree.configuration(db.conn)['origin_execution_id']==old['execution_id']
        RuntimeService(db.conn).finish(child['execution_id'],'failed',error='A separate recoverable fixture error')
    next_config={**config,'engineering_predecessor_execution_id':child['execution_id']}
    assert preview(db.conn,next_config)['valid']
    assert db.fetchone('SELECT data_json FROM policy_research_tree_config')['data_json']==original_tree
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


def test_original_request_cannot_be_resent_under_new_operation_id(research):
    db,_,_=research;old=captured_rejection(db);config=authorized_config(db,old['execution_id'],old['operation_id'],profile=old['profile'].model_dump(mode='json'))
    with execution_scope(db,kind='policy',source='cli',config=config,budget_microusd=1_000_000):
        job=start_job(db,kind='policy',phase='policy',payload={'fixture':'new slot'})
        before=db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']
        with pytest.raises(FrameworkError) as error:
            OperationService(db.conn).prepare('new-id-same-request',job_id=job,kind='policy_selection',profile=old['profile'],prepared=old['prepared'],request=old['request'])
        assert error.value.code=='retained_rejection_replay_forbidden'
        assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']==before
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


def test_retention_does_not_serialize_normal_independent_inflight_calls(research):
    from tests.framework.test_execution_operations import _raw
    db,_,_=research;old=captured_rejection(db);profile=old['profile']
    config=authorized_config(db,old['execution_id'],old['operation_id'],profile=profile.model_dump(mode='json'))
    with execution_scope(db,kind='policy',source='cli',config=config,budget_microusd=1_000_000):
        operations=OperationService(db.conn);prepared_calls=[]
        for i in range(2):
            job=start_job(db,kind='model',phase='fixture',payload={'slot':i})
            user='Independent permitted work '+str(i)
            prepared=prepare_call(profile,[SystemMessage(content='New work'),HumanMessage(content=user)],[],output_limit=100)
            operations.prepare('independent-'+str(i),job_id=job,kind='fixture',profile=profile,prepared=prepared,request={'system':'New work','user':user,'prepared':prepared.model_dump(mode='json')})
            operations.claim('independent-'+str(i));prepared_calls.append(prepared)
        assert all(operations.get('independent-'+str(i))['transport_status']=='dispatching' for i in range(2))
        for i,prepared in enumerate(prepared_calls):
            operations.capture_raw('independent-'+str(i),1,_raw(prepared,content='{"answer":"fixture"}',model=profile.model))
            operations.process_saved('independent-'+str(i))
    assert liability_rows(db.conn,old['operation_id'])==old['rows']


@pytest.fixture
def repaired_source(tmp_path,monkeypatch):
    from edara.framework.p1a.db import Database
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.agents import Linker, RuleReviewer, LINKER_SYSTEM
    from edara.framework.execution.context import job_scope
    from edara.framework.execution.output_catalog import require_live_contract
    from edara.framework.execution.output_contract import OutputIssue
    from edara.framework.policy.entrypoints import finish_job
    from tests.framework.test_source_relation_contract import seed_source,packet,BAD,GOOD
    from tests.framework.test_execution_operations import _raw
    db=Database(tmp_path/'source.db');seed_source(db);profile=_profile();monkeypatch.setenv(profile.credential_env,'offline')
    responses=[BAD,GOOD];sent=[]
    async def send(prepared,configured):
        sent.append(prepared.request_fingerprint)
        return _raw(prepared,content=json.dumps(responses.pop(0)),model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    client=LiveModelClient(db,profile,budget_microusd=100_000);config={'mode':'fake','profile':profile.model_dump(mode='json')}
    with execution_scope(db,kind='policy',config=config,budget_microusd=100_000) as first:
        admission=start_job(db,kind='policy_admit_evidence',phase='policy_actions',payload={'source':'paper'})
        with job_scope(db,admission):
            link=start_job(db,kind='link',phase='p1a',paper_id='paper',payload={'source':'paper'})
            client.complete_json(LINKER_SYSTEM,json.dumps(packet(legacy=True),ensure_ascii=False,sort_keys=True),job_id=link,kind='link')
            origin=client.last_call_id
            with pytest.raises(OutputIssue):require_live_contract(db,client,False,'Typed endpoint mismatch','link/v1')
            finish_job(db,link,status='blocked',error='Original typed source error')
        finish_job(db,admission,status='blocked',error='Original source admission error')
        RuntimeService(db.conn).finish(first['execution_id'],'failed',error='Original source failure')
    old=liability_rows(db.conn,origin)
    with execution_scope(db,kind='policy',config={**config,'engineering_predecessor_execution_id':first['execution_id']},budget_microusd=100_000):
        new_admission=start_job(db,kind='policy_admit_evidence',phase='policy_actions',payload={'source':'same-paper-repair'})
        with job_scope(db,new_admission):
            new_link=start_job(db,kind='link',phase='p1a',paper_id='paper',payload={'source':'same-paper-repair'})
            linked=Linker(db,client).run('paper',new_link)
            finish_job(db,new_link,result=linked)
            RuleReviewer(db).run('paper')
        finish_job(db,new_admission,result={'status':'admitted','paper_id':'paper'})
    try:yield db,admission,link,new_admission,new_link,origin,old,sent
    finally:db.close()


@pytest.mark.parametrize('defect',[None,'missing_relation','different_source','unconsumed'])
def test_only_exact_consumed_source_repair_removes_old_route_blocker(repaired_source,defect):
    from edara.framework.policy.research_tree import _resolved_source_failure,_no_pending
    db,admission,link,new_admission,new_link,origin,old,sent=repaired_source
    if defect=='missing_relation':db.execute('DELETE FROM relations')
    elif defect=='different_source':db.execute('UPDATE jobs SET result=? WHERE job_id=?',(json.dumps({'status':'admitted','paper_id':'other'}),new_admission))
    elif defect=='unconsumed':db.execute("UPDATE jobs SET status='running' WHERE job_id=?",(new_admission,))
    db.conn.commit()
    assert _resolved_source_failure(db.conn,{'job_id':admission,'kind':'policy_admit_evidence'}) is (defect is None)
    if defect:
        with pytest.raises(FrameworkError):_no_pending(db.conn)
    else:_no_pending(db.conn)
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(admission,))['status']=='blocked'
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(link,))['status']=='blocked'
    assert liability_rows(db.conn,origin)==old
    assert len(sent)==2
