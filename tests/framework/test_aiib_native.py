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
from edara.framework.research.fake import FakeStageClient
from edara.framework.scout.boundary import rejection
from tests.framework.test_topic_batch import ManualWorkers


class BootstrapResponse(FakeStageClient):
    def response(self, request):
        if "user_topic" in request:
            return {"verdict": "approve", "coverage": "The proposed scope preserves the supplied question.",
                    "issues": [], "required_changes": [], "reason": "Bounded neutral offline startup fixture."}
        return {"topic": request["topic"], "scope": "Compare prospective allocation decisions under declared demand.",
                "research_questions": ["How does reserve allocation change missed infrequent demand?",
                                       "Which allocation assumptions limit this comparison?"],
                "scope_question_indices": [1, 2],
                "required_question_indices_by_stage": {"idea": [1], "method": [1, 2], "proposal": [1, 2]},
                "query_directions": [{"name": "allocation contrast", "queries": ["reserve allocation missed demand"]},
                                     {"name": "boundary assumptions", "queries": ["allocation comparison assumptions"]}],
                "inclusion": ["Use explicit resource allocation scenarios."],
                "exclusion": ["No casino or real-money gambling simulation."],
                "min_papers": 1, "max_papers": 3}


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
        assert rejection({'title':'Year-only 2024 source','year':'2024'},case['source_boundary']) is None
        assert rejection({'title':'Year-only 2025 source','year':'2025'},case['source_boundary'])=='after_cutoff'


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
    assert result['config']['rubric_policy']==config.get('rubric_policy','stage-rubrics/v9')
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


def test_operator_stop_then_observer_seal_keeps_inflight_identity_and_hold(tmp_path):
    from tests.framework.test_topic_batch import fixture_batch
    from tests.framework.test_execution_operations import _prepare, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    from edara.framework.p1a.db import Database
    from edara.framework.execution.context import execution_scope
    from edara.framework.bench.aiib_batch import stop_workspace
    service, manifest, workers = fixture_batch(tmp_path, count=1)
    manifest['authorized_total_microusd'] = 1_000_000
    spec = manifest['entries'][0]
    spec['allocation_microusd'] = spec['config']['budget_microusd'] = 1_000_000
    spec['config']['p2_model_config'] = _profile().model_dump(mode='json')
    service.create(manifest, idempotency_key='create')
    item = service.tick(manifest['batch_id'])['entries'][0]
    db = Database(Path(item['workspace'])/'research.db')
    with execution_scope(db, kind='policy', execution_id=item['execution_id']):
        operations, prepared_call = _prepare(db, identity='already-sent')
        operations.claim('already-sent')
        before = operations.get('already-sent')
        held = RuntimeService(db.conn).budget()['outstanding_hold_microusd']
        assert held > 0
        stop_workspace(item['workspace'], 'Operator requested generic repair')
        revision = RuntimeService(db.conn).get_execution(item['execution_id'])['control_revision']
        assert stop_workspace(item['workspace'], 'Different observer reason') == []
        assert RuntimeService(db.conn).get_execution(item['execution_id'])['control_revision'] == revision
        root = tmp_path/'observer'; root.mkdir()
        observer = Observer(root, manifest['batch_id'])
        observer.seal(item['entry_id'], item['workspace'], native=item, service=service)
        assert item['entry_id'] in observer.sealed
        assert operations.get('already-sent')['attempts'] == before['attempts']
        assert RuntimeService(db.conn).budget()['outstanding_hold_microusd'] == held
        assert RuntimeService(db.conn).get_execution(item['execution_id'])['desired_control'] == 'stop'
        operations.capture_raw('already-sent', 1, _raw(prepared_call))
        operations.process_saved('already-sent')
        assert len(operations.get('already-sent')['attempts']) == 1
        budget = RuntimeService(db.conn).budget()
        assert budget['outstanding_hold_microusd'] == 0
        assert budget['settled_cost_microusd'] > 0
        RuntimeService(db.conn).acknowledge(item['execution_id'])
        assert RuntimeService(db.conn).get_execution(item['execution_id'])['status'] == 'stopped'
    db.close()


@pytest.mark.parametrize('broken_sink', [False, True])
@pytest.mark.parametrize('active_count', [1, 2])
def test_finalizer_drains_active_worker_even_when_sealing_fails(prepared, tmp_path, monkeypatch, broken_sink, active_count):
    import threading
    from edara.framework.bench import aiib_batch
    stop = threading.Event()
    class ActiveWorkers(ManualWorkers):
        def _start_thread(self, workspace, run_id, execution_id):
            super()._start_thread(workspace, run_id, execution_id)
            self.item = {'workspace':str(workspace), 'policy_run_id':run_id, 'execution_id':execution_id}
            if len(self.launches) == active_count:
                stop.set()
    workers = ActiveWorkers()
    drained = []
    checkpoint = Observer.checkpoint
    def broken_seal(*args, **kwargs):
        assert workers.alive
        for workspace, _, execution_id in workers.launches:
            with sqlite3.connect(str(Path(workspace)/'research.db')) as conn:
                conn.row_factory = sqlite3.Row
                assert RuntimeService(conn).get_execution(execution_id)['desired_control'] == 'stop'
        raise FrameworkError('fixture_observer_failed', 'Cannot publish outcome')
    def receipt_arrives(_):
        assert workers.alive
        # This fixture represents the original thread returning after its
        # receipt work, not a new execution_scope on the stopped root.
        workers.alive.clear()
        drained.append(True)
    def broken_checkpoint(observer, *args, **kwargs):
        if workers.alive:
            raise FrameworkError('fixture_snapshot_failed', 'Observer projection unavailable')
        return checkpoint(observer, *args, **kwargs)
    monkeypatch.setattr(Observer, 'seal', broken_seal)
    monkeypatch.setattr(aiib_batch.time, 'sleep', receipt_arrives)
    if broken_sink:
        monkeypatch.setattr(Observer, 'checkpoint', broken_checkpoint)
    with pytest.raises(FrameworkError, match='Cannot publish outcome'):
        run_batch(prepared, tmp_path/'run', {}, mode='fake', worker_manager=workers,
                  stop_event=stop, bootstrap_options=options(), poll_seconds=0.001,
                  max_active=active_count, max_admitted=active_count)
    assert drained == [True] and not workers.alive
    assert len(workers.launches) == active_count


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


def test_monitor_replacement_uses_existing_registry_without_new_attempt(tmp_path):
    import threading
    from edara.framework.bench.aiib_batch import monitor_batch, source_fingerprint
    from edara.framework.execution.batch import BatchService
    from tests.framework.test_topic_batch import fixture_batch
    service, manifest, workers = fixture_batch(tmp_path, count=2, maximum=1)
    service.create(manifest, idempotency_key='create')
    first=service.tick(manifest['batch_id'])['entries'][0]
    workers.finish(first, 'waiting')
    for entry in manifest['entries']:
        service.control(manifest['batch_id'], entry['entry_id'], 'pause', idempotency_key='pause:'+entry['entry_id'])
    with sqlite3.connect(service.path) as conn:
        original_manifest=conn.execute('SELECT manifest_json FROM batch_manifests').fetchone()[0]
    class FinishingWorkers(ManualWorkers):
        def _start_thread(self, workspace, run_id, execution_id):
            super()._start_thread(workspace, run_id, execution_id)
            self.finish({'workspace':str(workspace),'policy_run_id':run_id,'execution_id':execution_id},
                        'completed', {'status':'inconclusive'})
    replacements=FinishingWorkers()
    restored=BatchService(service.path, worker_manager=replacements)
    for entry in manifest['entries']:
        restored.control(manifest['batch_id'], entry['entry_id'], 'resume', idempotency_key='resume:'+entry['entry_id'])
    root=tmp_path/'monitor';root.mkdir()
    observer=Observer(root, manifest['batch_id'])
    monitor_batch(restored, observer, manifest['entries'], fingerprint=source_fingerprint(),
                  stop=threading.Event(), poll_seconds=0.001)
    assert observer.sealed == {e['entry_id'] for e in manifest['entries']}
    assert len(replacements.launches)==2
    assert replacements.launches[0][2]==first['execution_id']
    with sqlite3.connect(service.path) as conn:
        assert conn.execute('SELECT manifest_json FROM batch_manifests').fetchone()[0]==original_manifest
        assert conn.execute('SELECT COUNT(*) FROM batch_manifests').fetchone()[0]==1
