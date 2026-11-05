"""Exact-parent partial query and screen replay through a waiting atom round."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import sys

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.parser import FixtureParser
from edara.framework.p1b.models import WorkItem
from edara.framework.policy.atom_evidence import limits, observation as atom_observation, _screen_checkpoint
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.runner import ScoutRunner, source_identity
from edara.framework.scout.sources import MultiSearchClient
from tests.framework.test_atom_evidence_sources import _target
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_public_pdf_admission import PDF, fixed_http
from tests.framework.test_research_versions import research


class MetadataHTTP:
    def __init__(self, source, works, requests):
        self.source, self.works, self.requests = source, works, requests
    def search(self, query, **kwargs):
        def send(request):
            self.requests.append((self.source, query))
            return httpx.Response(503 if self.source == 'unavailable' else 200, json={})
        with httpx.Client(transport=httpx.MockTransport(send)) as client:
            client.get('https://metadata.example.org/search').raise_for_status()
        return self.works


def partial_search(requests):
    works = [WorkItem(source='openalex', external_id=identity, title='Independent threshold measurement',
                     authors='Fixture', year='2026', url=f'https://papers.example.org/{identity}.pdf',
                     abstract='A bounded effect reverses at a changed threshold.') for identity in ('first', 'second')]
    works.sort(key=lambda w: 'sh-' + hashlib.sha256(source_identity(w).encode()).hexdigest()[:20])
    return MultiSearchClient([MetadataHTTP('openalex', works, requests), MetadataHTTP('unavailable', [], requests)]), works


@pytest.fixture
def waiting_round(research, tmp_path, monkeypatch, request):
    import edara.framework.scout.admission as admission
    db, _, contract = research
    science=PolicyScienceService(db.conn);science.initialize();science.ensure_mandate(contract['version_id'])
    profile=_profile();monkeypatch.setenv(profile.credential_env,'offline-fixture')
    late = getattr(request, 'param', False)
    metadata=[];search,works=partial_search(metadata)
    if late:
        from edara.framework.scout.sources import MultiSearchClient
        class RetryMetadata(MetadataHTTP):
            def __init__(self): super().__init__('openalex', works, metadata); self.late_calls=0
            def search(self, query, **kwargs):
                if query != 'late query': return super().search(query, **kwargs)
                self.late_calls += 1
                def send(request):
                    metadata.append(('openalex',query))
                    return httpx.Response(429 if self.late_calls==1 else 200,json={})
                with httpx.Client(transport=httpx.MockTransport(send)) as client:
                    client.get('https://metadata.example.org/search').raise_for_status()
                return [WorkItem(source='openalex',external_id='late-work',title='Later returned independent source',
                    authors='Fixture',year='2026',url='https://papers.example.org/late.pdf',abstract='A later bounded comparison')]
        search=MultiSearchClient([RetryMetadata(),MetadataHTTP('unavailable',[],metadata)])
    pdfs={w.url:PDF.replace(b'fixed complete offline document',w.external_id.encode()) for w in works}
    quote='The bounded effect reverses when the observation threshold changes.'
    resources=tmp_path/'parser-fixture';resources.mkdir();manifest=b'{"fixture":true}'
    (resources/'resource-manifest.json').write_bytes(manifest)
    parser_config={'python':sys.executable,'resources':str(resources),'resources_sha256':hashlib.sha256(manifest).hexdigest()}
    class FixedParser:
        def __init__(self,**kwargs):pass
        def _verify_resources(self,value):assert value=={'fixture':True}
        def parse(self,raw):
            assert raw in pdfs.values()
            return FixtureParser({raw:'# Threshold measurement\n\n'+quote}).parse(raw)
    monkeypatch.setattr('edara.framework.p1a.parser.DoclingParser',FixedParser)
    downloads=[]
    fixed_http(monkeypatch,lambda request:(downloads.append(str(request.url)) or httpx.Response(200,content=pdfs[str(request.url)])))
    sends=[]
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if 'candidates' in packet and packet['candidates'] and 'hit_id' in packet['candidates'][0]:
            role='screen';result={'assessments':[{'hit_id':h['hit_id'],'relevant':True,'reason':'Direct atomic comparison','limitations':[]} for h in packet['candidates']]}
        elif 'sections' in packet:
            role='sections';result={'section_ids':[packet['sections'][0]['section_id']],'reason':'A source measurement'}
        elif 'section_text' in packet:
            role='extract';result={'atoms':[],'statements':[{'claim':quote,'quote':quote,'metric':'bounded response','conditions':['changed threshold']}]}
        elif 'candidates' in packet:
            role='relate';result={'assessments':[{'evidence_id':x['evidence_id'],'actual_relation':'contradicts','reason':'The source reports the opposite measured direction','conditions':['changed threshold'],'limitations':['Single observation']} for x in packet['candidates']]}
        else:
            role='critic';result={'verdict':'accepted_with_limits','scores':{'support':4,'specificity':4},'findings':[],'reason':'The exact quote supports only the bounded relation.'}
        sends.append(role)
        return _raw(prepared,content=json.dumps(result),model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    client=LiveModelClient(db,profile,budget_microusd=1_000_000)
    dispatcher=Dispatcher(tmp_path,mode='fake',scout_search=search,evidence_assessor=client,
        p2_clients={'cross':client,'critic':client},admission_mode='live',admission_model_config=profile.model_dump(mode='json'),parser_config=parser_config)
    class Policy:
        def select(self,offers,observation,**kwargs):
            if not atom_observation(db.conn):
                offer=next(o for o in offers if o['enabled'] and o['operation']=='atom_evidence' and o['parameters'].get('identity')=='e1')
                return OfferSelection(offer_id=offer['offer_id'],reason='Check the exact source mechanism.',research_task={
                    'problem_refs':[],'queries':['mechanism query', *(['late query'] if late else [])],'max_results':2,'requested_need':'support',
                    'search_scope':'Check the exact source mechanism.','approach':'Read and independently review the sources.',
                    'expected_information':'A bounded measured relation.'})
            assert atom_observation(db.conn)[0]['pending_job_id'] is None
            offer=next(o for o in offers if o['enabled'] and o['action']=='request_user_input')
            return OfferSelection(offer_id=offer['offer_id'],reason='Offline recovery verification is complete.',research_task={
                'question':'The isolated check is complete.','status':'needs_resources','options':['Finish verification'],'independent_work_remaining':False})
        def audit(self,*args,**kwargs):return AuditDecision(verdict='approve',risk='low',reason='Fixed offline test only.')
    policy=Policy();config={'mode':'fake','policy_protocol':'research/offers-v2','atom_evidence_limits':limits({'max_sections':1}),'profile':profile.model_dump(mode='json')}
    loop=PolicyLoop(tmp_path,policy,dispatcher,mode='fake',execute=True,budget_microusd=1_000_000,audit_model=policy,config=config)
    original_url=admission._pdf_url
    def wait_second(url):
        if url==works[1].url:raise FrameworkError('pdf_url_missing','Fixed second-source download waiting')
        return original_url(url)
    with monkeypatch.context() as waiting:
        waiting.setattr(admission,'_pdf_url',wait_second)
        result=loop.run()
    runtime=RuntimeService(db.conn);execution=runtime.get_execution(loop.execution_id)
    assert result['status']=='dispatch_failed' and execution['status']=='failed'
    assert metadata==[('openalex','mechanism query'),('unavailable','mechanism query'), *([('openalex','late query'),('unavailable','late query')] if late else [])]
    assert downloads==[works[0].url]
    assert sends==['screen','sections','extract','relate','critic']
    queries=[dict(x) for x in db.fetchall("SELECT * FROM jobs WHERE kind='scout_query'")]
    assert len(queries)==(2 if late else 1) and queries[0]['status']=='partial'
    reads=[dict(x) for x in db.fetchall('SELECT * FROM policy_evidence_reads ORDER BY source_key')]
    assert len(reads)==2 and sum(x['result_json'] is not None for x in reads)==1
    yield {'db':db,'workspace':tmp_path,'policy':policy,'dispatcher':dispatcher,'config':config,'loop':loop,'runtime':runtime,
        'execution':execution,'metadata':metadata,'downloads':downloads,'sends':sends,'works':works,'queries':queries,'reads':reads,
        'round':dict(db.fetchone('SELECT * FROM policy_evidence_rounds')),'calls':{x['call_id']:dict(x) for x in db.fetchall('SELECT * FROM calls')}}


def test_partial_queries_and_screen_survive_second_source_wait_in_same_execution(waiting_round):
    f=waiting_round;db=f['db'];execution=f['execution'];loop=f['loop']
    from edara.framework.policy.technical_recovery import preview, apply
    ready=preview(db.conn,loop.execution_id)
    assert ready['applicable'] and ready['recovery_kind']=='task_failure'
    receipt=apply(db.conn,loop.execution_id,expected_preview_id=ready['preview_id'],
        expected_control_revision=execution['control_revision'],idempotency_key='repair-second-source',
        reason='Offline verified downloader repair; preserve the original partial source round.')
    f['runtime'].control(loop.execution_id,'resume',expected_control_revision=receipt['control_revision'],idempotency_key='resume-second-source',reason='Resume original verified partial round after downloader repair.')
    result=PolicyLoop(f['workspace'],f['policy'],f['dispatcher'],mode='fake',execute=True,budget_microusd=1_000_000,
        audit_model=f['policy'],config=execution['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
    assert result['status']=='needs_resources',result
    after=f['runtime'].get_execution(loop.execution_id)
    assert after['config_sha256']==execution['config_sha256']
    assert f['metadata']==[('openalex','mechanism query'),('unavailable','mechanism query')]
    assert f['downloads']==[w.url for w in f['works']]
    assert f['sends']==['screen','sections','extract','relate','critic','sections','extract','relate','critic']
    assert [dict(x) for x in db.fetchall("SELECT * FROM jobs WHERE kind='scout_query'")]==f['queries']
    round_after=dict(db.fetchone('SELECT * FROM policy_evidence_rounds'))
    assert round_after['status']=='done'
    for key in ('job_id','need_id','ordinal','request_json','query_count'):assert round_after[key]==f['round'][key]
    reads_after=[dict(x) for x in db.fetchall('SELECT * FROM policy_evidence_reads ORDER BY source_key')]
    assert len(reads_after)==2 and all(x['result_json'] for x in reads_after)
    for old,new in zip(f['reads'],reads_after):
        for key in ('need_id','source_key','job_id','hit_id'):assert old[key]==new[key]
    for identity,old in f['calls'].items():assert dict(db.fetchone('SELECT * FROM calls WHERE call_id=?',(identity,)))==old
    assert db.fetchone('SELECT COUNT(*) n FROM policy_evidence_rounds')['n']==1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atom_evidence_screen'")['n']==1
    assert f['runtime'].budget()['outstanding_hold_microusd']==0


@pytest.mark.parametrize('defect',['target','candidate_metadata','result','parent'])
def test_screen_checkpoint_rejects_changed_scope_or_results_and_does_not_cross_parent(waiting_round,defect):
    f=waiting_round;db=f['db'];saved=dict(db.fetchone("SELECT * FROM jobs WHERE kind='atom_evidence_screen'"));packet=json.loads(saved['payload'])['user']
    target=deepcopy(packet['evidence_target']);candidates=[dict(db.fetchone('SELECT * FROM scout_hits WHERE hit_id=?',(h['hit_id'],))) for h in packet['candidates']]
    if defect=='target':target['atom_sha256']='changed'
    if defect=='candidate_metadata':candidates[0]['title']='A different scientific source'
    if defect=='result':
        value=json.loads(saved['result']);value['assessments'][0]['relevant']=False
        db.execute('UPDATE jobs SET result=? WHERE job_id=?',(json.dumps(value),saved['job_id']));db.conn.commit()
    parent='new-parent' if defect=='parent' else saved['parent_job_id']
    before=len(f['sends'])
    if defect=='parent':assert _screen_checkpoint(db.conn,parent,target,packet['topic_background'],candidates) is None
    else:
        with pytest.raises(FrameworkError):_screen_checkpoint(db.conn,parent,target,packet['topic_background'],candidates)
    assert len(f['sends'])==before


@pytest.mark.parametrize('tamper',[False,True])
def test_partial_query_is_only_reused_by_its_exact_parent(research,tmp_path,tamper):
    db,_,contract=research;requests=[];client,_=partial_search(requests);target=_target(db)
    with execution_scope(db,kind='query-replay-fixture',config={'mode':'fake'},budget_microusd=100_000):
        parent=start_job(db,kind='original-round',phase='fixture',payload={'round':1})
        with job_scope(db,parent):
            scout=ScoutRunner(tmp_path,client,mode='fake',max_queries=1,max_results=2)
            try:
                first=scout.run(contract['payload']['topic'],['mechanism query'],evidence_target=target)
                query=dict(db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
                if tamper:
                    value=json.loads(query['result']);value['hit_ids']=['forged']
                    db.execute('UPDATE jobs SET result=? WHERE job_id=?',(json.dumps(value),query['job_id']));db.conn.commit()
                    with pytest.raises(FrameworkError,match='cannot be verified'):
                        scout.run(contract['payload']['topic'],['mechanism query'],evidence_target=target)
                else:
                    second=scout.run(contract['payload']['topic'],['mechanism query'],evidence_target=target)
                    assert second['query_results']==first['query_results']
                    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(query['job_id'],)))==query
            finally:scout.close()
        assert len(requests)==2
        if not tamper:
            other=start_job(db,kind='new-round',phase='fixture',payload={'round':2})
            with job_scope(db,other):
                scout=ScoutRunner(tmp_path,client,mode='fake',max_queries=1,max_results=2)
                try:scout.run(contract['payload']['topic'],['mechanism query'],evidence_target=target)
                finally:scout.close()
            assert len(requests)==4
            assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='scout_query'")['n']==2


@pytest.mark.parametrize('waiting_round',[True],indirect=True)
def test_late_query_after_frozen_screen_survives_policy_resume_and_projection(waiting_round):
    f=waiting_round;db=f['db'];loop=f['loop']
    from edara.framework.policy.technical_recovery import preview,apply
    from edara.framework.policy.topic_core_materials import _candidate_dispositions, _query_receipt
    from edara.framework.execution.store import digest
    from edara.framework.policy.topic_core_contracts import _exploration
    ready=preview(db.conn,loop.execution_id)
    assert ready['applicable']
    receipt=apply(db.conn,loop.execution_id,expected_preview_id=ready['preview_id'],
        expected_control_revision=f['execution']['control_revision'],idempotency_key='late-query-repair',
        reason='Fixed offline source recovery with later query receipt')
    f['runtime'].control(loop.execution_id,'resume',expected_control_revision=receipt['control_revision'],idempotency_key='late-query-resume')
    original_screen=dict(db.fetchone("SELECT * FROM jobs WHERE kind='atom_evidence_screen'"))
    result=PolicyLoop(f['workspace'],f['policy'],f['dispatcher'],mode='fake',execute=True,budget_microusd=1_000_000,
        audit_model=f['policy'],config=f['execution']['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
    assert result['status']=='needs_resources',result
    target=json.loads(db.fetchone('SELECT target_json FROM policy_evidence_needs')['target_json'])
    jobs={r['job_id']:dict(r) for r in db.fetchall('SELECT * FROM jobs')}
    queries=[{**_query_receipt(db.conn,j,jobs),'query_ref':j['job_id'],
              'target_sha256':digest(target),'status':j['status']} for j in jobs.values()
             if j['kind']=='scout_query' and j['status'] in {'done','partial'}]
    deferred=[]
    dispositions=_candidate_dispositions(db.conn,original_screen['parent_job_id'],target,
                                        queries,digest(target),deferred=deferred)
    projected=_exploration({'queries':queries,'candidate_dispositions':dispositions,
                            'deferred_candidates':deferred},digest(target))
    assert len(projected['deferred_candidates'])==1
    deferred=projected['deferred_candidates'][0]
    assert deferred['status']=='not_screened' and 'relevant' not in deferred
    assert len(projected['candidate_dispositions'])==2
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(original_screen['job_id'],)))==original_screen
    assert f['sends'].count('screen')==1
    for identity,old in f['calls'].items():assert dict(db.fetchone('SELECT * FROM calls WHERE call_id=?',(identity,)))==old

    # Corrupt only this temporary fixture to represent an originally omitted
    # family. It must not acquire the late-arrival exception.
    late_query=deferred['query_refs'][0]
    db.execute('UPDATE jobs SET finished_at=? WHERE job_id=?',
               (original_screen['created_at'],late_query))
    with pytest.raises(FrameworkError,match='before its frozen input'):
        _candidate_dispositions(db.conn,original_screen['parent_job_id'],target,queries,digest(target))
