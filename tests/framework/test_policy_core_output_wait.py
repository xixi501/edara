"""Core consumer failures remain scoped and stop paid planning until recovery."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import pending_outputs, record_semantic_failure
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import research_rounds, topic_core
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view, independent_output_work
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.topic_core_contracts import output_schema
from edara.framework.p1b.models import WorkItem
from tests.framework.test_execution_operations import _raw
from tests.framework.test_fresh_round_bootstrap import fresh_round
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_bootstrap import factories
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_topic_core_gate import _prepare_sources


class Hits:
    def search(self, query, **kwargs):
        return [WorkItem(source='fixture', external_id=identity, title='Distinct '+identity,
            authors='Fixture', year='2026', url='https://example.invalid/'+identity,
            abstract='A bounded observation.') for identity in ['one', 'two']]


class NoPolicy:
    def __init__(self): self.calls=0
    def select(self, *args, **kwargs):
        self.calls+=1
        raise AssertionError('Waiting for output recovery must not purchase a Policy decision')


class NoDispatch:
    def dispatch(self, decision):
        raise AssertionError('Unresolved output must not dispatch another action')


def blocked_core(research, monkeypatch, *, fresh=False):
    db, service, contract=research
    if fresh:
        record=fresh_round(db,service,contract)
        bootstrap(db.path.parent.parent,contract['payload']['topic'],mode='fake',files=[],
                  budget_microusd=CAP,round_id=record['round_id'],**factories([]))
    else:
        _prepare_sources(db)
        record=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
    config={**policy_config(record),'fixture_model_config':_profile().model_dump(mode='json')}
    if fresh: config['processing_policy']=research_rounds.FRESH_PROCESSING
    run_policy(db,ObservingPolicy(choose),steps=1,scout_search=Hits() if fresh else NoHits(),policy_config=config)
    sent=[]
    async def send(prepared, profile):
        sent.append(prepared)
        packet=json.loads(prepared.body['messages'][-1]['content'])
        candidates=packet['review_packet']['artifact']['candidates']
        return _raw(prepared,content=canonical({'items':[{'candidate_id':item['candidate_id'],
            'verdict':'supporting','reason':'Original bounded judgment','limitations':[]}
            for item in candidates[:-1]]}),model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-output-wait')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    policy=NoPolicy();dispatcher=NoDispatch()
    loop=PolicyLoop(db.path.parent,policy,dispatcher,mode='fake',budget_microusd=CAP,config=config)
    with execution_scope(loop.db,kind='policy',config=loop.config,budget_microusd=CAP) as execution:
        loop.execution_id=execution['execution_id'];loop.config=execution['config'];loop._record_run()
        step=loop._step(0);view=json.loads(step['observation_json'])
        offer=next(o for o in offers_from_view(view) if o.enabled and o.action=='organize_evidence')
        decision=compile_selection(offer,OfferSelection(offer_id=offer.offer_id,
            reason='Screen the source candidates',research_task={'purpose':'Record each source disposition'}))
        value=decision.model_dump(mode='json')
        action=start_job(loop.db,kind='policy_organize_evidence',phase='policy_dispatch',payload={'decision':value})
        loop._update_step(step['step_id'],action=decision.action,decision_json=canonical(value),action_job_id=action,status='output_waiting')
        with job_scope(loop.db,action):
            child=start_job(loop.db,kind='policy_organize_evidence',phase='policy_actions',payload={'decision':value})
            with job_scope(loop.db,child):
                packet=topic_core.action_packet(loop.db.conn,'paper_selection')
                schema=output_schema('paper_selection',packet)
                schema['properties']['items'].pop('minItems',None);schema['properties']['items'].pop('maxItems',None)
                frozen=OutputContract(role='topic_paper_selection',schema=schema,
                    semantic_validator='topic_paper_selection/v1',wire_version='schema-only/v1')
                client=LiveModelClient(loop.db,_profile(),budget_microusd=CAP)
                client.complete_json(topic_core.SYSTEMS['paper_selection'],canonical(packet),job_id=child,
                                     kind='topic_paper_selection',output_contract=frozen)
                origin=client.last_call_id
                error=record_semantic_failure(loop.db.conn,origin,
                    FrameworkError('topic_core_contract_invalid','One candidate was omitted'),'topic-core-consumer/v1')
                finish_job(loop.db,child,status='blocked',error=error)
            finish_job(loop.db,action,status='blocked',error=error)
        RuntimeService(loop.db.conn).finish(execution['execution_id'],'waiting',result={'status':'output_blocked'})
    loop.db.close()
    return {'db':db,'loop':loop,'policy':policy,'dispatcher':dispatcher,'sent':sent,
            'origin':origin,'packet':packet,'record':record,'step_id':step['step_id'],'execution_id':execution['execution_id']}


def test_fresh_core_failure_uses_round_contract_and_keeps_historical_stale_label(research,monkeypatch):
    c=blocked_core(research,monkeypatch,fresh=True);db=c['db']
    assert research[1].current_contract()['version_id']!=db.fetchone("SELECT version_id FROM research_heads WHERE artifact_id='@contract'")['version_id']
    original=deepcopy(OperationService(db.conn).get(c['origin']))
    for state in ['output_waiting','stale']:
        db.execute('UPDATE policy_steps SET status=? WHERE step_id=?',(state,c['step_id']));db.conn.commit()
        before=list(db.conn.iterdump());changes=db.conn.total_changes
        waiting=pending_outputs(db.conn)
        assert len(waiting)==1 and waiting[0]['status']=='blocked' and waiting[0]['stale_reasons']==[]
        view=snapshot(db.conn,budget_microusd=CAP)
        matching=[o for o in offers_from_view(view) if o.action=='organize_evidence']
        assert matching and all(not o.enabled and 'original_output_contract_blocked' in o.blocking_reasons for o in matching)
        assert db.fetchone('SELECT status FROM policy_steps WHERE step_id=?',(c['step_id'],))['status']==state
        assert db.conn.total_changes==changes and list(db.conn.iterdump())==before
    assert OperationService(db.conn).get(c['origin'])==original and len(c['sent'])==1


def test_blocked_core_without_independent_work_stops_before_paid_policy_and_resume(research,monkeypatch):
    c=blocked_core(research,monkeypatch);db=c['db'];runtime=RuntimeService(db.conn)
    assert not independent_output_work(snapshot(db.conn,budget_microusd=CAP))
    calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n'];money=runtime.budget()
    for index in range(2):
        state=runtime.get_execution(c['execution_id'])
        runtime.control(c['execution_id'],'resume',expected_control_revision=state['control_revision'],
            idempotency_key='recheck-'+str(index),reason='Recheck the exact original output')
        loop=PolicyLoop(db.path.parent,c['policy'],c['dispatcher'],run_id=c['loop'].run_id,
                        execution_id=c['execution_id'])
        result=loop.run()
        assert result['status']=='output_blocked',result
        assert runtime.get_execution(c['execution_id'])['status']=='waiting'
    assert c['policy'].calls==0 and len(c['sent'])==1
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls and runtime.budget()==money


def test_changed_core_packet_is_stale_and_new_source_admission_remains_available(research,monkeypatch):
    c=blocked_core(research,monkeypatch,fresh=True);db=c['db']
    view=snapshot(db.conn,budget_microusd=CAP)
    assert independent_output_work(view)
    assert any(o.enabled and o.action=='admit_evidence' for o in offers_from_view(view))
    assert any(o.enabled and o.action=='inspect' for o in offers_from_view(view))
    original=topic_core.action_packet
    def changed(conn,operation,target_id=None):
        value=deepcopy(original(conn,operation,target_id))
        if operation=='paper_selection':value['packet_sha256']='different-scientific-input'
        return value
    monkeypatch.setattr(topic_core,'action_packet',changed)
    waiting=pending_outputs(db.conn)
    assert waiting[0]['status']=='stale' and 'core_scope_changed' in waiting[0]['stale_reasons']
    db.execute("UPDATE policy_steps SET status='stale' WHERE step_id=?",(c['step_id'],));db.conn.commit()
    assert pending_outputs(db.conn)==[] and len(c['sent'])==1


def test_completed_c2_becomes_ready_then_publication_clears_pending_without_new_send(research,monkeypatch):
    from tests.framework.test_core_item_completion import repair, complete
    from edara.framework.execution.correction import consumed_output_receipt
    from edara.framework.execution.store import transaction
    c=blocked_core(research,monkeypatch);db=c['db']
    expected={'items':[{'candidate_id':item['candidate_id'],'verdict':'accepted',
        'reason':'Original bounded judgment','limitations':[]}
        for item in c['packet']['review_packet']['artifact']['candidates']]}
    async def send(prepared,profile):
        c['sent'].append(prepared)
        return _raw(prepared,content=canonical(expected),model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    c['client']=LiveModelClient(db,_profile(),budget_microusd=CAP)
    with repair(c) as (job,_):
        assert complete(c,job)==expected
    assert pending_outputs(db.conn)[0]['status']=='ready'
    calls=len(c['sent']);assert calls==2
    with execution_scope(db,kind='core-output-publication',budget_microusd=CAP,
                         config=policy_config(c['record'])):
        consumer=start_job(db,kind='policy_organize_evidence',phase='policy_actions',payload={'recovery_of':c['origin']})
        with job_scope(db,consumer):
            operations=OperationService(db.conn)
            with transaction(db.conn):operations._binding(operations.get(c['origin']),consumer,publish=True)
            receipt=consumed_output_receipt(db.conn,c['origin'],job_id=consumer)
            result=topic_core.record_output(db.conn,operation='paper_selection',packet=c['packet'],
                result=receipt['result'],job_id=consumer,call_id=c['origin'])
            finish_job(db,consumer,result=result)
    assert pending_outputs(db.conn)==[] and len(c['sent'])==calls
    view=snapshot(db.conn,budget_microusd=CAP)
    assert any(o.enabled and o.action=='organize_evidence' and o.operation=='core_draft' for o in offers_from_view(view))
    assert db.fetchone('SELECT status FROM policy_steps WHERE step_id=?',(c['step_id'],))['status']=='output_waiting'


def test_captured_receipt_memoization_is_read_scoped_and_invalidated_by_writes(research,monkeypatch):
    from edara.framework.execution.read_scope import read_scope
    from edara.framework.providers import live
    c=blocked_core(research,monkeypatch);db=c['db'];operations=OperationService(db.conn)
    actual=live.verify_prepared_call;verified=[]
    def verify(*args,**kwargs):
        verified.append(args[1].request_fingerprint)
        return actual(*args,**kwargs)
    monkeypatch.setattr(live,'verify_prepared_call',verify)
    with read_scope(db.conn):
        original=operations.captured_response(c['origin'])
        assert operations.captured_response(c['origin'])==original and len(verified)==1
        with research_rounds.historical_scope(db.conn,None):
            assert operations.captured_response(c['origin'])==original and len(verified)==2
        assert operations.captured_response(c['origin'])==original and len(verified)==2
    with read_scope(db.conn):
        assert operations.captured_response(c['origin'])==original and len(verified)==3
        db.execute("INSERT INTO meta(key,value) VALUES('receipt-cache-fixture','write')")
        assert operations.captured_response(c['origin'])==original and len(verified)==4
        assert operations.captured_response(c['origin'])==original and len(verified)==5
    assert len(c['sent'])==1


def test_core_pending_verifies_each_saved_response_once_without_general_repreview(research,monkeypatch):
    from edara.framework.providers import live
    c=blocked_core(research,monkeypatch);db=c['db'];verified=[]
    actual=live.verify_prepared_call
    def verify(*args,**kwargs):
        verified.append(args[1].request_fingerprint)
        return actual(*args,**kwargs)
    def unnecessary(*args,**kwargs):
        raise AssertionError('Core has its exact packet validator and must not repeat the general preview')
    monkeypatch.setattr(live,'verify_prepared_call',verify)
    monkeypatch.setattr('edara.framework.policy.audit_recovery.preview_output_recovery',unnecessary)
    before=db.conn.total_changes
    value=pending_outputs(db.conn)
    assert value[0]['status']=='blocked' and len(verified)==1
    assert db.conn.total_changes==before and len(c['sent'])==1
