"""Real intake, bootstrap, batch control and ledgers with fixed offline responses."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from edara.framework.bench import aiib
from edara.framework.bench.aiib_batch import Observer, export_cohort, run_batch, observe
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.scout.boundary import rejection
from tests.framework.test_policy_offer_integration import BootstrapResponse
from tests.framework.test_topic_batch import ManualWorkers


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    from edara.framework.p1a.document_identity import assess
    def identity(path, reference, **kwargs):
        return assess(reference, {'first_page': reference['title']+'\nAbstract\nFixture text'}, aiib.sha256(path))
    monkeypatch.setattr(aiib, 'inspect_document', identity)
    rows, selections = [], []
    for index in range(101,104):
        refs=[]
        for n in range(1,6):
            p=tmp_path/'papers'/str(index)/f'r{n:02d}.pdf'
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(b'%PDF-1.4\n'+f'fixed seed {index}-{n}'.encode())
            refs.append({'title':f'Public inspiration {index}-{n}','paper_local_path':f'./papers_data/{n}.pdf'})
        rows.append({'index':index,'target_paper':f'SECRET target {index}',
            'summary':{'revised_topic':f'Improve allocation efficiency under changing demand {index}.',
                       'motivation':'SECRET motivation','method':{'answer':'SECRET mechanism'}},
            'find_cite':{'top_references':refs}})
        selections.append({'source_index':index,'target':{'title':f'SECRET target {index}','arxiv_id':f'2405.0{index}'},
                           'first_public_date':'2024-05-08','date_source':'https://arxiv.org/abs/example'})
    source=tmp_path/'source.json';source.write_text(json.dumps(rows))
    spec={'batch_id':'fixed-aiib','dataset_revision':'a'*40,'source_json_sha256':aiib.sha256(source),
          'source_url':'https://example.org/frozen','cases':selections}
    selected=tmp_path/'selection.json';selected.write_text(json.dumps(spec))
    out=tmp_path/'prepared'
    aiib.prepare(source,selected,tmp_path/'papers',out)
    return out/'batch.json'


def options():
    return {'planner_factory':lambda db,b:BootstrapResponse(db),
            'audit_factory':lambda db,b:BootstrapResponse(db)}


def test_public_intake_retains_five_refs_without_private_answers(prepared):
    batch=aiib.load_batch(prepared)
    assert len(batch['entries'])==3
    for entry in batch['entries']:
        case=json.loads((prepared.parent/entry['case']).read_text())
        assert 'SECRET' not in json.dumps(case)
        assert len(case['references'])==5
        assert case['source_boundary']['cutoff_date']=='2024-05-07'
        assert rejection({'title':f"SECRET target {entry['source_index']}"},case['source_boundary'])=='forbidden_identity'
        assert rejection({'title':'Later source','publication_date':'2024-05-08'},case['source_boundary'])=='after_cutoff'


@pytest.mark.parametrize('mutation',['answer','seed','escape'])
def test_changed_public_inputs_fail_before_start(prepared,mutation,tmp_path):
    batch=json.loads(prepared.read_text());entry=batch['entries'][0]
    if mutation=='answer':
        p=prepared.parent/entry['case'];case=json.loads(p.read_text());case['answer']='private';p.write_text(json.dumps(case))
    elif mutation=='seed':
        (prepared.parent/entry['documents'][0]['path']).write_bytes(b'%PDF-1.4\nchanged')
    else:
        entry['case']='../../private.json';prepared.write_text(json.dumps(batch))
    with pytest.raises((FrameworkError,FileNotFoundError)):
        run_batch(prepared,tmp_path/'run',{},mode='fake',bootstrap_options=options())
    assert not (tmp_path/'run'/'launch.json').exists()


@pytest.mark.parametrize('target', ['plan_reviewed','plan_delivered'])
@pytest.mark.parametrize('allocation',[aiib.CAP,1_234_567])
def test_native_startup_uses_same_topic_budget_and_cannot_rerun(prepared,tmp_path,target,allocation):
    entry=aiib.load_batch(prepared)['entries'][0]
    config = {} if target == 'plan_reviewed' else {'research_tree':{'protocol':'priority-dfs/v1','completion_target':target},
        'policy_guidance_version':'goal-context/v6','rubric_policy':'stage-rubrics/v7'}
    config['budget_microusd']=allocation
    result=aiib.bootstrap_case(prepared,entry,tmp_path/'run',config,mode='fake',bootstrap_options=options())
    assert result['status']=='bootstrapped'
    assert result['config']['rubric_policy']==config.get('rubric_policy','stage-rubrics/v6')
    assert result['config']['research_tree']['completion_target']==target
    initial=observe(result['workspace'])
    assert initial['budget']['limit_microusd']==allocation
    with pytest.raises(FrameworkError,match='cannot be rerun'):
        aiib.bootstrap_case(prepared,entry,tmp_path/'run',config,mode='fake',bootstrap_options=options())
    assert observe(result['workspace'])==initial
    request=json.loads((Path(result['workspace'])/'bootstrap-request.json').read_text())
    assert len(request['seed_inputs'])==5 and 'SECRET' not in json.dumps(request)
    if target == 'plan_delivered':
        assert any('unqualified design' in c for c in request['user_constraints'])


class EndingWorkers(ManualWorkers):
    def _start_thread(self,workspace,run_id,execution_id):
        super()._start_thread(workspace,run_id,execution_id)
        item={'workspace':str(workspace),'policy_run_id':run_id,'execution_id':execution_id}
        if len(self.launches)==1:
            self.first=item
        elif len(self.launches)==2:
            assert len(self.alive)==2
            self.finish(self.first,'failed',{'status':'dispatch_failed','error':'fixed structural failure'})
            self.finish(item,'completed',{'status':'inconclusive'})
        else:
            self.finish(item,'completed',{'status':'inconclusive'})


def test_batch_seals_failure_continues_other_topics_and_exports_partial(prepared,tmp_path):
    workers=EndingWorkers();root=tmp_path/'run'
    result=run_batch(prepared,root,{},mode='fake',worker_manager=workers,
                     bootstrap_options=options(),poll_seconds=0.001,total_budget_microusd=21_000_000)
    assert result['batch_error'] is None
    assert result['planned_denominator']==3 and result['qualified_count']==0
    assert len(workers.launches)==3
    assert len({e[0] for e in workers.launches})==3
    for item in result['cases']:
        assert item['rerun_allowed'] is False
        assert item['final_observation']['budget']['limit_microusd']==aiib.CAP
        assert item['delivery']['delivery_status']=='partial'
    failed=result['cases'][0]
    assert failed['native']['runtime_status']=='failed'
    with pytest.raises(FileExistsError):
        run_batch(prepared,root,{},mode='fake',worker_manager=workers,bootstrap_options=options())
    assert len(workers.launches)==3


def test_aggregate_budget_checked_before_any_attempt(prepared,tmp_path):
    for total,prior in [(20_999_999,0),(21_000_000,80_000_000)]:
        with pytest.raises(FrameworkError,match='authorization'):
            run_batch(prepared,tmp_path/'run',{},mode='fake',total_budget_microusd=total,
                      prior_consumed_microusd=prior,bootstrap_options=options())
    assert not (tmp_path/'run').exists()


@pytest.mark.parametrize('boundary', ['capacity_wait', 'completed', 'crashed'])
def test_observer_refreshes_native_state_after_worker_exit(prepared, tmp_path, monkeypatch, boundary):
    from edara.framework.bench import aiib_batch
    from edara.framework.execution.batch import BatchService

    class RaceWorkers(ManualWorkers):
        def _start_thread(self, workspace, run_id, execution_id):
            super()._start_thread(workspace, run_id, execution_id)
            item = {'workspace':str(workspace), 'policy_run_id':run_id, 'execution_id':execution_id}
            if len(self.launches) == 1:
                self.first = item
            else:
                self.finish(item, 'completed', {'status':'inconclusive'})

    workers = RaceWorkers()
    snapshot = BatchService.snapshot
    tick = BatchService.tick
    ticking = []
    raced, waited = [], []

    def native_tick(service, *args, **kwargs):
        ticking.append(True)
        try:
            return tick(service, *args, **kwargs)
        finally:
            ticking.pop()

    def stale_snapshot(service, batch_id):
        value = snapshot(service, batch_id)
        if not ticking and not raced and hasattr(workers, 'first') and any(e['status'] == 'running' for e in value['entries']):
            raced.append(True)
            # The native worker publishes its final state after this snapshot
            # and before the observer checks liveness, without timing sleeps.
            if boundary == 'crashed':
                workers.alive.discard(workers.first['policy_run_id'])
            else:
                workers.finish(workers.first, 'waiting' if boundary == 'capacity_wait' else 'completed',
                               {'status':'retry_waiting' if boundary == 'capacity_wait' else 'inconclusive'})
        return value

    def capacity_wait(item, registry):
        assert item['execution_id'] == workers.first['execution_id']
        waited.append(True)
        workers.finish(workers.first, 'completed', {'status':'inconclusive'})
        return True

    monkeypatch.setattr(BatchService, 'snapshot', stale_snapshot)
    monkeypatch.setattr(BatchService, 'tick', native_tick)
    monkeypatch.setattr(aiib_batch, 'capacity_wait', capacity_wait)
    result = run_batch(prepared, tmp_path/'race', {}, mode='fake', worker_manager=workers,
        bootstrap_options=options(), poll_seconds=0.001, total_budget_microusd=21_000_000)
    assert result['batch_error'] is None and raced
    first = result['cases'][0]
    if boundary == 'crashed':
        assert first['native']['status'] == 'worker_exited'
    else:
        assert first['native']['status'] != 'worker_exited'
        assert first['native']['runtime_status'] == 'completed'
    assert bool(waited) == (boundary == 'capacity_wait')
    assert len(workers.launches) == 3


def test_unknown_responsibility_not_retried_when_sealing(tmp_path):
    from tests.framework.test_topic_batch import fixture_batch
    from tests.framework.test_execution_operations import _prepare
    from tests.framework.test_p1a_live_ledger import _profile
    from edara.framework.p1a.db import Database
    from edara.framework.execution.context import execution_scope
    service,manifest,workers=fixture_batch(tmp_path,count=1)
    manifest['authorized_total_microusd']=1_000_000
    spec=manifest['entries'][0]
    spec['allocation_microusd']=spec['config']['budget_microusd']=1_000_000
    spec['config']['p2_model_config']=_profile().model_dump(mode='json')
    root=tmp_path/'observer';root.mkdir()
    service.create(manifest,idempotency_key='create')
    item=service.tick(manifest['batch_id'])['entries'][0]
    db=Database(Path(item['workspace'])/'research.db')
    with execution_scope(db,kind='policy',execution_id=item['execution_id']):
        operations,_=_prepare(db,identity='original-unknown')
        operations.claim('original-unknown')
        operations.record_failure('original-unknown',1,FrameworkError('transport_lost','Fixed lost response'))
        RuntimeService(db.conn).finish(item['execution_id'],'waiting',result={'status':'outcome_unknown'})
    workers.alive.discard(item['policy_run_id'])
    held=RuntimeService(db.conn).budget()['unknown_hold_microusd']
    assert held>0
    before=service.snapshot(manifest['batch_id'])['entries'][0]
    observer=Observer(root,manifest['batch_id'])
    observer.seal(item['entry_id'],item['workspace'],native=before,service=service)
    for _ in range(2):service.tick(manifest['batch_id'])
    after=service.snapshot(manifest['batch_id'])['entries'][0]
    assert after['desired_control']=='stop'
    assert after['budget']['limit_microusd']==before['budget']['limit_microusd']
    assert RuntimeService(db.conn).budget()['unknown_hold_microusd']==held
    assert len(operations.get('original-unknown')['attempts'])==1
    assert len(workers.launches)==1
    db.close()


@pytest.mark.parametrize('allocation',[0,-1,True,7_000_001,1.5])
def test_native_case_allocation_rejects_invalid_before_start(prepared,tmp_path,allocation):
    with pytest.raises(FrameworkError) as error:
        run_batch(prepared,tmp_path/'run',{'budget_microusd':allocation},mode='fake',bootstrap_options=options())
    assert error.value.code=='aiib_budget_invalid'
    assert not (tmp_path/'run').exists()


def test_lower_case_cap_reaches_native_batch_and_exports(prepared,tmp_path):
    cap=1_234_567
    result=run_batch(prepared,tmp_path/'run',{'budget_microusd':cap},mode='fake',worker_manager=EndingWorkers(),
        bootstrap_options=options(),poll_seconds=0.001,total_budget_microusd=cap*3)
    assert all(c['final_observation']['budget']['limit_microusd']==cap for c in result['cases'])
    launch=json.loads((tmp_path/'run/launch.json').read_text())
    native=json.loads((tmp_path/'run/native-batch.json').read_text())
    assert launch['per_case_cap_microusd']==cap
    assert all(e['allocation_microusd']==e['config']['budget_microusd']==cap for e in native['entries'])
