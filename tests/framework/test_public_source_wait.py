"""Public source waits stay local and cannot become scientific completion."""
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.parser import FixtureParser
from edara.framework.p1b.models import WorkItem
from edara.framework.policy import research_rounds,topic_core
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job,finish_job
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import OfferSelection,offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.source_reading import public_source_waits,require_source_access
from edara.framework.policy.topic_core_contracts import output_schema
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_run_requirements import choose
from tests.framework.test_policy_research_loop import ObservingPolicy,run_policy
from tests.framework.test_research_rounds import research,make_round_request,start_round,policy_config,CAP
from tests.framework.test_topic_core_gate import _prepare_sources
from tests.framework.test_public_pdf_admission import fixed_http,PDF


class Search:
    def search(self,*args,**kwargs):
        return [WorkItem(source='fixture',external_id=name,title=name,authors='Fixture',year='2026',
            url='https://papers.example.org/'+name+'.pdf',abstract='A bounded source observation.') for name in ['first','second']]


@pytest.fixture
def sources(research,monkeypatch,tmp_path):
    db,service,contract=research;_prepare_sources(db)
    record=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
    run_policy(db,ObservingPolicy(choose),steps=1,scout_search=Search(),policy_config=policy_config(record))
    packet=topic_core.action_packet(db.conn,'paper_selection')
    result={'items':[{'candidate_id':x['candidate_id'],'verdict':'accepted' if x['source']=='fixture' else 'supporting',
                     'reason':'Read the exact selected source','limitations':[]} for x in packet['review_packet']['artifact']['candidates']]}
    async def send(prepared,profile):return _raw(prepared,content=canonical(result),model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-source-wait');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    with execution_scope(db,kind='core-source-wait-fixture',config=policy_config(record),budget_microusd=CAP) as execution:
        job=start_job(db,kind='topic_paper_selection',phase='topic_core',payload={'packet':packet})
        with job_scope(db,job):
            client=LiveModelClient(db,_profile(),budget_microusd=CAP)
            response=client.complete_json(topic_core.SYSTEMS['paper_selection'],canonical(packet),job_id=job,kind='topic_paper_selection',
                output_contract=OutputContract(role='topic_paper_selection',schema=output_schema('paper_selection',packet),semantic_validator='topic_paper_selection/v1'))
            receipt=topic_core.record_output(db.conn,operation='paper_selection',packet=packet,result=response,job_id=job,call_id=client.last_call_id)
            finish_job(db,job,result=receipt)
        RuntimeService(db.conn).finish(execution['execution_id'],result={'selection_saved':True})
    resources=tmp_path/'pdf-parser';resources.mkdir();raw=b'{"fixture":true}';(resources/'resource-manifest.json').write_bytes(raw)
    config={'python':sys.executable,'resources':str(resources),'resources_sha256':hashlib.sha256(raw).hexdigest()}
    class Parser:
        def __init__(self,**kwargs):pass
        def _verify_resources(self,value):assert value=={'fixture':True}
        def parse(self,body):
            assert body==PDF
            return FixtureParser({PDF:'# Method\n\nThe measured procedure retained bounded capacity under the stated source conditions.\n'}).parse(body)
    monkeypatch.setattr('edara.framework.p1a.parser.DoclingParser',Parser)
    selected={x['title']:x['candidate_id'] for x in packet['review_packet']['artifact']['candidates'] if x['source']=='fixture'}
    return {'db':db,'record':record,'config':config,'selected':selected}


class Policy:
    def __init__(self):self.choices=[]
    def select(self,offers,view,**kwargs):
        assert len(self.choices)<6,'Fixture fails promptly if production keeps offering the same non-progress source'
        available=[o for o in offers if o['enabled'] and o['action']=='admit_evidence' and o['parameters'].get('hit_id')]
        assert available,'Only source waiting remains: do not buy another Policy decision'
        chosen=available[0];self.choices.append(chosen['parameters']['hit_id'])
        return OfferSelection(offer_id=chosen['offer_id'],reason='Read the current selected source.',
                              research_task={'purpose':'Extract exact source conditions and limitations.'})
    def audit(self,*args,**kwargs):return AuditDecision(verdict='approve',risk='low',reason='Fixed source-read fixture.')


@pytest.mark.parametrize('recovered', [True, False])
def test_completed_source_failure_gets_one_new_technical_basis_after_rewrite_fix(sources, monkeypatch, recovered):
    import urllib.parse
    import edara.framework.scout.admission as admission
    from edara.framework.execution.context import current_context
    from edara.framework.execution.service import RuntimeControlError
    c=sources; db=c['db']; requested=[]; repaired=False
    def http(request):
        requested.append(str(request.url))
        if request.url.path == '/first.pdf':
            return httpx.Response(301, headers={'location': '/first'})
        if request.url.path == '/first' and repaired and not recovered:
            return httpx.Response(403, content=b'Unavailable')
        return httpx.Response(200, content=PDF)
    fixed_http(monkeypatch, http)
    normalize=admission._pdf_url
    def old_rewrite(url, **kwargs):
        value=urllib.parse.urlsplit(normalize(url, **kwargs))
        return urllib.parse.urlunsplit(value._replace(path='/first.pdf')) if value.path=='/first' else url
    policy=Policy()
    with monkeypatch.context() as old:
        old.setattr(admission, '_pdf_url', old_rewrite)
        result, loop=run(c, policy)
    assert result['status']=='source_alternatives_exhausted'
    wait=next(w for w in public_source_waits(db.conn) if w['source_ref']==c['selected']['first'])
    assert wait['status']=='retry_ready' and wait['attempt_count']==1
    original=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(wait['download_job_id'],)))
    receipts=[dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")]
    calls=[dict(r) for r in db.fetchall('SELECT * FROM calls ORDER BY rowid')]
    class ResumingPolicy(Policy):
        def select(self, offers, view, **kwargs):
            if not any(o['enabled'] and o['action']=='admit_evidence' and o['parameters'].get('hit_id') for o in offers):
                service=RuntimeService(db.conn); identity=current_context(db.conn)['execution_id']
                state=service.get_execution(identity)
                service.control(identity,'pause',expected_control_revision=state['control_revision'],idempotency_key='fixture-source-recovered')
                raise RuntimeControlError('runtime_paused','Source recovery reached the next scientific stage')
            return super().select(offers,view,**kwargs)
    runtime=RuntimeService(db.conn); state=runtime.get_execution(loop.execution_id)
    runtime.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='repair-redirect')
    repaired=True; next_policy=ResumingPolicy(); before=len(requested)
    result,_=run(c,next_policy,execution_id=loop.execution_id,run_id=loop.run_id)
    assert result['status']==('paused' if recovered else 'source_alternatives_exhausted'),result
    assert len(requested)==before+2 and next_policy.choices==[c['selected']['first']]
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(wait['download_job_id'],)))==original
    assert [dict(r) for r in db.fetchall('SELECT * FROM calls ORDER BY rowid')][:len(calls)]==calls
    assert [dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")][:len(receipts)]==receipts
    final=next(w for w in public_source_waits(db.conn) if w['source_ref']==c['selected']['first'])
    assert final['attempt_count']==2 and not final['retry_eligible']
    assert final['status']==('material_available' if recovered else 'access_blocked')


def run(case,policy,*,execution_id=None,run_id=None):
    config=policy_config(case['record'])
    dispatcher=Dispatcher(case['db'].path.parent,mode='fake',admission_mode='fake',parser_config=case['config'])
    loop=PolicyLoop(case['db'].path.parent,policy,dispatcher,mode='fake',audit_model=policy,budget_microusd=CAP,
                    config=config,execution_id=execution_id,run_id=run_id)
    return loop.run(),loop


@pytest.mark.parametrize('seal', [False, True])
def test_batch_preserves_future_source_wait_and_resumes_only_original_due_run(sources, monkeypatch, tmp_path, seal):
    from types import SimpleNamespace
    from edara.framework.execution.batch import BatchService
    from edara.framework.policy import source_reading
    from tests.framework.test_shared_execution_capacity import ManualWorkers

    c=sources; db=c['db']; runtime=RuntimeService(db.conn)
    # The fixture's one-step preparation is separate from the batch execution.
    for execution in runtime.executions():
        if execution['status'] not in {'completed','failed','stopped'}:
            runtime.control(execution['execution_id'], 'stop', expected_control_revision=execution['control_revision'],
                idempotency_key='finish-fixture:'+execution['execution_id'])
    workers=ManualWorkers(); service=BatchService(tmp_path/'batch.db', workers)
    manifest={'batch_id':'source-wait', 'authorized_total_microusd':CAP, 'max_active_topics':1,
        'entries':[{'entry_id':'0', 'workspace':str(db.path.parent), 'allocation_microusd':CAP,
                    'config':policy_config(c['record'])}]}
    service.create(manifest, idempotency_key='create-source-wait')
    service.tick('source-wait'); identity=workers.entries['0']['execution_id']
    requested=[]; due=False
    def http(request):
        requested.append(str(request.url))
        if '/first.pdf' in str(request.url):
            return httpx.Response(403 if due else 202, headers={'Retry-After':'3600'}, content=b'')
        return httpx.Response(200, content=PDF)
    fixed_http(monkeypatch,http)
    result,loop=run(c,Policy(),execution_id=identity,run_id='fixed-0')
    assert result['status']=='source_alternatives_exhausted'
    waiting=service.tick('source-wait')['entries'][0]
    assert waiting['status']=='waiting' and waiting['waiting_details']['wait_type']=='source_retry'
    wait=waiting['source_retry_waits'][0]
    assert wait['status']=='waiting' and wait['attempt_count']==1
    originals=[dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")]
    executions=len(runtime.executions()); budget=runtime.budget()
    if seal:
        service.control('source-wait','0','stop',idempotency_key='explicit-seal')
    due=True
    monkeypatch.setattr(source_reading,'time',SimpleNamespace(time=lambda:wait['retry_at']+1))
    state=service.tick('source-wait')['entries'][0]
    assert state['execution_id']==identity and len(runtime.executions())==executions
    assert runtime.budget()==budget and len(requested)==2
    if seal:
        assert state['status']=='stopped' and state['desired_control']=='stop'
    else:
        assert runtime.get_execution(identity)['status']=='queued'
        result,_=run(c,Policy(),execution_id=identity,run_id=loop.run_id)
        assert result['status']=='source_alternatives_exhausted'
        final=next(w for w in public_source_waits(db.conn) if w['source_ref']==wait['source_ref'])
        assert final['attempt_count']==2 and final['status']=='access_blocked'
        assert len(requested)==3
    assert [dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")][:len(originals)]==originals
    service.close()


@pytest.mark.parametrize('mode',['challenge','all_blocked','retry_after'])
def test_one_source_wait_keeps_other_selected_reads_and_retry_bound(sources,monkeypatch,mode):
    c=sources;db=c['db'];requested=[]
    def http(request):
        url=str(request.url);requested.append(url)
        if mode=='all_blocked' or '/first.pdf' in url:
            headers={'Retry-After':'0'} if mode=='retry_after' else {'x-amzn-waf-action':'challenge','Content-Type':'text/html','Retry-After':'0'}
            return httpx.Response(202,headers=headers,content=b'')
        return httpx.Response(200,content=PDF)
    fixed_http(monkeypatch,http);policy=Policy();result,loop=run(c,policy)
    assert result['status']=='source_alternatives_exhausted',result
    assert RuntimeService(db.conn).get_execution(loop.execution_id)['status']=='waiting'
    expected=3 if mode=='retry_after' else 1
    assert sum('/first.pdf' in x for x in requested)==expected and sum('/second.pdf' in x for x in requested)==1
    assert len(policy.choices)==expected+1
    waits=public_source_waits(db.conn,at=10**12)
    first=next(w for w in waits if w['source_ref']==c['selected']['first'])
    assert first['blocking'] and first['attempt_count']==expected
    assert first['status']==('retry_exhausted' if mode=='retry_after' else 'access_blocked')
    second=db.fetchone('SELECT admission_status FROM scout_hits WHERE hit_id=?',(c['selected']['second'],))
    assert second['admission_status']==(None if mode=='all_blocked' else 'admitted')
    assert topic_core.approved_set(db.conn) is None
    with execution_scope(db,kind='new-engineering-scope',config=policy_config(c['record']),budget_microusd=0):
        with pytest.raises(FrameworkError):require_source_access(db.conn,c['selected']['first'])
    assert len(requested)==expected+1
    original=[dict(x) for x in db.fetchall('SELECT * FROM events WHERE kind=?',('public_source_http_receipt',))]
    state=RuntimeService(db.conn).get_execution(loop.execution_id)
    RuntimeService(db.conn).control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='recheck-local-wait')
    again,_=run(c,policy,execution_id=loop.execution_id,run_id=loop.run_id)
    assert again['status']=='source_alternatives_exhausted' and len(requested)==expected+1
    assert [dict(x) for x in db.fetchall('SELECT * FROM events WHERE kind=?',('public_source_http_receipt',))]==original


def test_legacy_202_request_stays_unanswered_and_other_source_can_continue(sources,monkeypatch):
    import edara.framework.scout.admission as admission
    c=sources;db=c['db'];policy=Policy()
    with monkeypatch.context() as old:
        old.setattr(admission,'download_pdf',lambda *a,**k:(_ for _ in ()).throw(FrameworkError('resource_unavailable','Public PDF source returned HTTP 202')))
        stopped,loop=run(c,policy)
    assert stopped['status']=='needs_resources'
    before=[dict(x) for x in db.fetchall('SELECT * FROM policy_science_requests')]
    assert len(before)==1
    view=snapshot(db.conn,budget_microusd=CAP)
    request=view['requests'][0]
    assert request['answered'] is False and request['resource_scope']['kind']=='source'
    assert request['blocks_unrelated_sources'] is False
    wait=public_source_waits(db.conn)[0]
    assert wait['evidence_kind']=='legacy_resource_request' and wait['receipt'] is None and not wait['retry_eligible']
    gets=[];fixed_http(monkeypatch,lambda request:(gets.append(str(request.url)) or httpx.Response(200,content=PDF)))
    runtime=RuntimeService(db.conn);state=runtime.get_execution(loop.execution_id)
    runtime.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='continue-other-source')
    result,_=run(c,policy,execution_id=loop.execution_id,run_id=loop.run_id)
    assert result['status']=='source_alternatives_exhausted' and len(gets)==1 and '/second.pdf' in gets[0]
    assert db.fetchone('SELECT admission_status FROM scout_hits WHERE hit_id=?',(c['selected']['second'],))['admission_status']=='admitted'
    assert [dict(x) for x in db.fetchall('SELECT * FROM policy_science_requests')]==before
    assert db.fetchone('SELECT COUNT(*) n FROM policy_science_responses')['n']==0
    assert snapshot(db.conn,budget_microusd=CAP)['requests'][0]['answered'] is False


def test_native_admission_wait_guards_direct_and_atom_source_entry_without_another_get(sources,monkeypatch):
    from edara.framework.scout.admission import AdmissionRunner,preflight_admission
    c=sources;db=c['db'];gets=[]
    fixed_http(monkeypatch,lambda request:(gets.append(str(request.url)) or httpx.Response(202,headers={'x-amzn-waf-action':'challenge'},content=b'')))
    runner=AdmissionRunner(db.path.parent)
    try:
        with execution_scope(db,kind='native-source-fixture',config=policy_config(c['record']),budget_microusd=CAP):
            parent=start_job(db,kind='atom_evidence_source',phase='policy_atom_evidence',payload={'hit_id':c['selected']['first']})
            with job_scope(db,parent):
                with pytest.raises(FrameworkError):runner.run(c['selected']['first'],mode='fake',parser_config=c['config'])
                before=len(gets)
                assert before==1
                with pytest.raises(FrameworkError) as blocked:
                    preflight_admission(db.conn,mode='fake',source_ref=c['selected']['first'],budget_microusd=CAP)
                assert blocked.value.code=='public_source_blocked' and len(gets)==before
                assert public_source_waits(db.conn)[0]['status']=='access_blocked'
    finally:runner.close()


@pytest.mark.parametrize('guard', ['due', 'future', 'challenge', 'unknown', 'prepared', 'active',
                                  'other_source', 'authorization'])
def test_source_retry_projection_requires_due_receipt_and_settled_original_branch(sources, monkeypatch, guard):
    from types import SimpleNamespace
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy import source_reading
    from edara.framework.policy.failure_recovery import capture, current, history, resolved
    from edara.framework.scout.admission import AdmissionRunner
    from tests.framework.test_execution_operations import _prepared

    c = sources; db = c['db']; gets = []
    headers = {'Retry-After': '3600' if guard == 'future' else '0'}
    if guard == 'challenge':
        headers['x-amzn-waf-action'] = 'challenge'
    fixed_http(monkeypatch, lambda request: (gets.append(str(request.url)) or
        httpx.Response(202, headers=headers, content=b'')))
    hit = c['selected']['first']
    view = snapshot(db.conn, budget_microusd=CAP)
    decision = {'action':'admit_evidence', 'target':hit, 'parameters':{'hit_id':hit}}
    runner = AdmissionRunner(db.path.parent)
    try:
        with execution_scope(db, kind='source-retry-fixture', config=policy_config(c['record']), budget_microusd=CAP):
            parent = start_job(db, kind='policy_admit_evidence', phase='policy_actions', payload={'decision':decision})
            with job_scope(db, parent):
                with pytest.raises(FrameworkError) as failed:
                    runner.run(hit, mode='fake', parser_config=c['config'])
                assert len(gets) == 1
                if guard in {'unknown', 'prepared'}:
                    profile, prepared = _prepared()
                    ops = OperationService(db.conn); ops.initialize()
                    ops.prepare('original-unresolved', job_id=parent, kind='fixture', profile=profile,
                        prepared=prepared, request={'system':'system', 'user':'user',
                                                    'prepared':prepared.model_dump(mode='json')})
                    if guard == 'unknown':
                        ops.claim('original-unresolved')
                        ops.record_failure('original-unresolved', 1, FrameworkError('outcome_unknown', 'Fixed lost receipt'))
                elif guard == 'active':
                    start_job(db, kind='original-inflight-child', phase='fixture', payload={})
                task = ({'action':'admit_evidence', 'target':c['selected']['second'],
                         'parameters':{'hit_id':c['selected']['second']}} if guard == 'other_source' else decision)
                error = (FrameworkError('resource_not_authorized', 'Missing authorization')
                         if guard == 'authorization' else failed.value)
                failure = capture(db.conn, task, view, error, job_id=parent)
                finish_job(db, parent, status='blocked', error=str(error), result={'failure':failure})

            original = {table:[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                        for table in ('jobs', 'calls', 'execution_attempts', 'events')}
            failures = history(db.conn); budget = RuntimeService(db.conn).budget()
            changes = db.conn.total_changes

            def project(allowed):
                projected = next(f for f in current(db.conn, view) if f['failure_id'] == failure['failure_id'])
                assert projected['next_action'] == ('observe_and_choose' if allowed else failure['next_action'])
                assert ('public_source_retry' in projected) is allowed
                if allowed:
                    assert projected['public_source_retry'] == source_reading.source_retry_basis(db.conn, hit)
                    assert projected['public_source_retry']['attempt_count'] == 1
                assert not projected['scientific_acceptance'] and not resolved(db.conn, failure)
                assert db.conn.total_changes == changes

            # A failed parent now retires and fences its unsent descendants.
            # This is durable closure, while an actual unknown remains pending.
            project(guard in {'due', 'prepared', 'active'})
            project(guard in {'due', 'prepared', 'active'})
            if guard == 'future':
                wait = next(w for w in public_source_waits(db.conn) if w['source_ref'] == hit)
                assert wait['status'] == 'waiting'
                monkeypatch.setattr(source_reading, 'time', SimpleNamespace(time=lambda:wait['retry_at']+1))
                project(True)
            assert history(db.conn) == failures and RuntimeService(db.conn).budget() == budget
            assert {t:[dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')]
                    for t in original} == original
            assert len(gets) == 1
    finally:
        runner.close()
