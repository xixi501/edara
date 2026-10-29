"""One frozen author packet across quoting, restarts and original-response consumption."""
from copy import deepcopy
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.p1a.db import Database
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.review_feedback import current_packet
from tests.framework.test_policy_authoring import _setup,_transport,_loop,HistoricalV1Client
from tests.framework.test_policy_authoring import _method
from tests.framework.test_policy_research_loop import choose_design_action,TracingDispatcher
from tests.framework.test_research_versions import research,idea_request
from tests.framework.test_p1a_live_ledger import _profile


def setup_actions(research):
    db,scientific,author,_,_=_setup(research)
    RuntimeService(db.conn).initialize()
    from edara.framework.policy.db import ensure_schema
    ensure_schema(db)
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',p2_clients={'method':author})
    actions=ResearchActions(dispatcher,db)
    decision=dict(choose_design_action(snapshot(db.conn)))
    decision['budget_microusd']=100_000
    return db,scientific,dispatcher,actions,decision


def test_one_packet_survives_quote_repeat_connection_restart_and_author_consumption(research,monkeypatch,record_property):
    db,_,dispatcher,actions,decision=setup_actions(research)
    sent=_transport(monkeypatch,db,initial='valid')
    counts={'built':0}
    builder=ResearchActions._author_packet
    def counted(self,*args,**kwargs):
        counts['built']+=1
        return builder(self,*args,**kwargs)
    monkeypatch.setattr(ResearchActions,'_author_packet',counted)
    # Same real fixture, old two construction sites measured without changing research state.
    start=time.monotonic()
    first=actions._author_packet(decision);second=actions._author_packet(decision)
    baseline_seconds=time.monotonic()-start
    assert first==second and counts['built']==2
    counts['built']=0
    with pytest.raises(FrameworkError,match='fixture restart'):
        with execution_scope(db,kind='packet-fixture',budget_microusd=200_000,
                             config={'fixture_model_config':_profile().model_dump(mode='json')}) as execution:
            eid=execution['execution_id']
            job=start_job(db,kind='policy_author_method',phase='p2',payload={'decision':decision})
            start=time.monotonic()
            with job_scope(db,job):
                actions._preflight_cost(decision,job)
                actions._preflight_cost(decision,job)
                frozen=actions._author_packet_for_job(decision,job)
                frozen['task']['proposed_change']='caller mutation must not reach the saved packet'
                assert actions._author_packet_for_job(decision,job)['task']['proposed_change']==decision['proposed_change']
            frozen_seconds=time.monotonic()-start
            raise FrameworkError('fixture_restart','fixture restart before send')
    assert counts['built']==1 and sent==[]
    record_property('packet_construct_calls',json.dumps({'baseline':2,'frozen':1}))
    record_property('local_seconds',json.dumps({'baseline_two_builds':baseline_seconds,'freeze_and_reuse':frozen_seconds}))
    print(json.dumps({'packet_reuse_measurement':{'baseline_constructs':2,'new_constructs':1,
        'baseline_two_builds_seconds':baseline_seconds,'freeze_quote_reuse_seconds':frozen_seconds,
        'note':'Different surrounding work on a fixture; not a live speedup benchmark'}}))
    reopened=Database(db.path)
    try:
        new_author=HistoricalV1Client(reopened,_profile(),budget_microusd=200_000,phase='p2')
        new_dispatcher=TracingDispatcher(db.path.parent,mode='fake',p2_clients={'method':new_author})
        fresh=ResearchActions(new_dispatcher,reopened)
        rt=RuntimeService(reopened.conn);state=rt.get_execution(eid)
        rt.control(eid,'resume',expected_control_revision=state['control_revision'],idempotency_key='packet-restart')
        with execution_scope(reopened,kind='packet-fixture',execution_id=eid):
            resumed_job=start_job(reopened,kind='policy_author_method',phase='p2',payload={'decision':decision},reuse_terminal=True)
            assert resumed_job==job
            with job_scope(reopened,job):
                fresh._preflight_cost(decision,job)
                result=fresh._author_artifact(decision,job)
                assert result['kind']=='method' and result['status']=='done'
        assert counts['built']==1 and len(sent)==1
        assert sent[0]['request']==first
        assert reopened.fetchone("SELECT COUNT(*) n FROM policy_science_commands WHERE idempotency_key=?",('author-packet:'+job,))['n']==1
        assert reopened.fetchone("SELECT COUNT(*) n FROM execution_operations WHERE job_id=?",(job,))['n']==1
    finally:
        reopened.close()


def test_original_operation_wins_without_packet_reconstruction_and_rejects_other_decision(research,monkeypatch):
    db,_,author,policy,_=_setup(research)
    sent=_transport(monkeypatch,db,initial='valid')
    loop=_loop(db,author,policy)
    # Produce an original operation using the historical two-construction path.
    with monkeypatch.context() as legacy:
        legacy.setattr(ResearchActions,'_author_packet_for_job',lambda self,decision,job:self._author_packet(decision,persist=True))
        loop.run()
    call=db.fetchone("SELECT job_id,request_json FROM calls WHERE kind='policy_author_method'")
    job=call['job_id'];decision=json.loads(db.fetchone('SELECT payload FROM jobs WHERE job_id=?',(job,))['payload'])['decision']
    assert not db.fetchone('SELECT 1 FROM policy_science_commands WHERE idempotency_key=?',('author-packet:'+job,))
    actions=ResearchActions(loop.dispatcher,db)
    def forbidden(*args,**kwargs):raise AssertionError('An original operation must not rebuild its packet')
    monkeypatch.setattr(actions,'_author_packet',forbidden)
    before=db.conn.total_changes
    packet=actions._author_packet_for_job(decision,job)
    assert packet==json.loads(json.loads(call['request_json'])['user'])==sent[0]['request']
    assert db.conn.total_changes==before
    with pytest.raises(FrameworkError,match='another decision'):
        actions._author_packet_for_job({**decision,'proposed_change':'different task'},job)


def test_unsent_frozen_packet_rejects_decision_change_and_stale_dependency(research,monkeypatch):
    db,scientific,_,actions,decision=setup_actions(research)
    sent=_transport(monkeypatch,db,initial='valid')
    with execution_scope(db,kind='packet-stale-fixture',budget_microusd=200_000,
                         config={'fixture_model_config':_profile().model_dump(mode='json')}):
        job=start_job(db,kind='policy_author_method',phase='p2',payload={'decision':decision})
        with job_scope(db,job):
            actions._preflight_cost(decision,job)
            with pytest.raises(FrameworkError,match='another scientific action'):
                actions._author_packet_for_job({**decision,'proposed_change':'different task'},job)
            parent=scientific.get_version(decision['parent_versions'][0])
            payload={**parent['payload'],'title':'A separately revised parent'}
            scientific.create_version(idea_request(scientific.current_contract(),artifact=parent['artifact_id'],
                head=parent['version_id'],key='parent-changed',payload=payload))
            with pytest.raises(FrameworkError) as stale:actions._author_artifact(decision,job)
            assert stale.value.code=='dependency_stale'
    assert sent==[]


def test_feedback_compaction_preserves_verbatim_current_votes_and_history_references():
    vote={'verdict':'partial','reason':'The exact scoring target is missing. 原始理由。',
          'required_changes':['Define the binary target.','保留这个原始要求。']}
    problems=[{'problem_id':'current','criterion':'experimental_design','status':'unresolved','applicability':'current_blocker',
               'feedback':[{'source_review':'review-new','source_version':'plan-2','votes':[vote]}]},
              {'problem_id':'old','criterion':'units','status':'resolved','applicability':'resolved',
               'feedback':[{'source_review':'review-old','source_version':'plan-1','votes':[{'verdict':'pass','reason':'Original passed reason.'}]}]}]
    original=deepcopy(problems);projected=current_packet(problems)
    assert problems==original and projected['problems'][0]==original[0]
    history=projected['historical_feedback'][0]
    assert history['detail_sha256']==digest(original[1]) and history['review_refs']==['review-old']
    assert history['detail_ref']=={'action':'inspect','target':'old'}


def test_frozen_revision_packet_does_not_bypass_current_base_or_pause(research,monkeypatch):
    db,scientific,_,actions,decision=setup_actions(research)
    request={'artifact_id':'method-to-revise','kind':'method','payload':_method(actions._author_packet(decision)),
             'expected_head':None,'topic_contract_version':decision['contract_version'],
             'dependency_version_ids':decision['parent_versions'],'idempotency_key':'method-base',
             'reason':'Create the explicit revision target','execution_context':{'source':'test','actor':'fixture'}}
    base=scientific.create_version(request)
    decision.update(target_version=base['version_id'],expected_head=base['version_id'])
    sent=_transport(monkeypatch,db,initial='valid')
    with execution_scope(db,kind='packet-base-fixture',budget_microusd=200_000,
                         config={'fixture_model_config':_profile().model_dump(mode='json')}) as execution:
        job=start_job(db,kind='policy_author_method',phase='p2',payload={'decision':decision})
        with job_scope(db,job):
            actions._preflight_cost(decision,job)
            scientific.create_version({**request,'expected_head':base['version_id'],
                'payload':{**base['payload'],'title':'Concurrent revised Method'},'idempotency_key':'method-next'})
            with pytest.raises(FrameworkError) as stale:actions._author_artifact(decision,job)
            assert stale.value.code=='stale_snapshot'
            rt=RuntimeService(db.conn)
            rt.control(execution['execution_id'],'pause',expected_control_revision=0,idempotency_key='pause-frozen-author')
            with pytest.raises(FrameworkError) as paused:actions._preflight_cost(decision,job)
            assert paused.value.code.startswith('runtime_')
    assert sent==[]


def test_same_scope_quote_and_author_packet_performance(tmp_path,monkeypatch):
    """Interleaved isolated fixtures measure the same quote-to-publication work."""
    measured=[]
    # Problem timestamps are packet data; fix fixture time rather than normalize messages after sending.
    monkeypatch.setattr('edara.framework.policy.science.now',lambda:'2026-01-01T00:00:00+00:00')
    original_builder=ResearchActions._author_packet
    def one_case(strategy,index):
        location=tmp_path/(str(index)+'-'+strategy);location.mkdir()
        fixture=research.__wrapped__(location)
        seeded=next(fixture)
        try:
            db,scientific,_,actions,decision=setup_actions(seeded)
            counts={'packet_builds':0}
            def counted(self,*args,**kwargs):
                counts['packet_builds']+=1
                return original_builder(self,*args,**kwargs)
            with monkeypatch.context() as case:
                sent=_transport(case,db,initial='valid')
                case.setattr(ResearchActions,'_author_packet',counted)
                if strategy=='legacy_rebuild':
                    case.setattr(ResearchActions,'_author_packet_for_job',
                        lambda self,decision,job:self._author_packet(decision,persist=True))
                with execution_scope(db,kind='packet-performance-fixture',budget_microusd=200_000,
                                     config={'fixture_model_config':_profile().model_dump(mode='json')}):
                    job=start_job(db,kind='policy_author_method',phase='p2',payload={'decision':decision})
                    with job_scope(db,job):
                        before_calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
                        start=time.perf_counter()
                        actions._preflight_cost(decision,job)
                        quoted=time.perf_counter()
                        result=actions._author_artifact(decision,job)
                        finished=time.perf_counter()
                        added_calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']-before_calls
                    assert result['status']=='done' and len(sent)==added_calls==1
                    assert counts['packet_builds']==(2 if strategy=='legacy_rebuild' else 1)
                    messages=sent[0]['prepared'].body['messages']
                    message_text=json.dumps(messages,ensure_ascii=False,sort_keys=True,separators=(',',':'))
                    payload=scientific.get_version(result['version_id'])['payload']
                    measured.append({'iteration':index,'strategy':strategy,**counts,
                        'fixed_http_calls':len(sent),'added_model_call_records':added_calls,
                        'message_utf8_bytes':len(message_text.encode('utf8')),
                        'message_sha256':hashlib.sha256(message_text.encode('utf8')).hexdigest(),
                        'payload_sha256':digest(payload),'quote_seconds':quoted-start,
                        'consume_and_publish_seconds':finished-quoted,'total_seconds':finished-start})
        finally:
            try:next(fixture)
            except StopIteration:pass
    for index in range(5):
        for strategy in (['legacy_rebuild','frozen_reuse'] if index%2==0 else ['frozen_reuse','legacy_rebuild']):
            one_case(strategy,index)
    assert len({v['message_sha256'] for v in measured})==1,'Both strategies must send the same actual messages'
    assert len({v['payload_sha256'] for v in measured})==1,'Both strategies must save the same scientific content'
    summary={}
    for strategy in ['legacy_rebuild','frozen_reuse']:
        values=[v for v in measured if v['strategy']==strategy]
        summary[strategy]={name:statistics.median(v[name] for v in values) for name in
            ['total_seconds','quote_seconds','consume_and_publish_seconds','packet_builds','fixed_http_calls','message_utf8_bytes']}
        summary[strategy].update(min_total_seconds=min(v['total_seconds'] for v in values),
                                 max_total_seconds=max(v['total_seconds'] for v in values))
    evidence={'checked_at':datetime.now(timezone.utc).isoformat(),'iterations_per_strategy':5,
        'scope':'Same _preflight_cost plus _author_artifact; new temporary SQLite fixture per sample; schema setup, seeding and execution startup outside timer.',
        'provider':'Identical fixed HTTP responses, no external network; one author model request per sample.',
        'ordering':'Interleaved, reversed on odd iterations','same_messages':True,'same_scientific_payload':True,
        'fixture_time':'Policy-science timestamps fixed before seeding so the actual sent packets are identical.',
        'limitation':'Small offline Method fixture, not the live Plan workload. Provider latency is absent; no live speedup guarantee.',
        'summary':summary,'samples':measured}
    output=Path(os.environ.get('EDARA_PACKET_PERFORMANCE_OUTPUT',str(tmp_path/'packet-performance.json')))
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'same_scope_packet_performance':summary,'evidence':str(output)}))
