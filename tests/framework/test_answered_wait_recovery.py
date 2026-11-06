"""Answer/observer races and explicit successor adoption retain native authority."""
import json
import threading
from pathlib import Path

import pytest

from edara.framework.bench.aiib_batch import Observer, monitor_batch, close_batch, source_fingerprint
from edara.framework.execution.batch import BatchService
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.entrypoints import finish_job
from edara.framework.policy.route_continuation import preview_scientific
from edara.framework.policy.user_wait import delivery_requests
from tests.framework.test_shared_execution_capacity import batch, entry_scope
from tests.framework.test_aiib_native import prepared, options
from tests.framework.test_topic_batch import ManualWorkers
from tests.framework.test_round_contract_amendment import research, fixture


@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('answered', [False, True])
def test_observer_preserves_question_until_scheduler_consumes_answer(tmp_path, monkeypatch, count, answered):
    service, workers, manifest = batch(tmp_path, count=count)
    original = workers.entries['0']
    with entry_scope(original) as (db, job):
        science = PolicyScienceService(db.conn); science.initialize()
        q = science.request_user_input({'status':'needs_user_decision', 'question':'Which route?',
            'reason':'Scope choice', 'options':['repair','deliver_current'], 'expected_mandate_version':None,
            'idempotency_key':'question', 'job_id':job})
        finish_job(db, job, result=q)
        RuntimeService(db.conn).finish(original['execution_id'], 'waiting', result={'status':'needs_user_decision'})
    db = Database(original['workspace']/'research.db')
    before = RuntimeService(db.conn).budget()
    if answered:
        PolicyScienceService(db.conn).respond(q['request_id'], expected_mandate_version=None,
            idempotency_key='answer', answer={'resolution':'deliver_current'})
    observer = Observer(tmp_path, manifest['batch_id'])
    stop = threading.Event(); tick = service.tick
    def once(*args):
        result = tick(*args); stop.set(); return result
    monkeypatch.setattr(service, 'tick', once)
    monitor_batch(service, observer, manifest['entries'], fingerprint=source_fingerprint(), stop=stop, poll_seconds=0)
    assert not observer.sealed
    current = RuntimeService(db.conn).get_execution(original['execution_id'])
    assert current['desired_control'] == 'run' and current['status'] != 'stopped'
    assert RuntimeService(db.conn).budget() == before
    assert len(RuntimeService(db.conn).executions()) == 1
    assert bool(service.snapshot(manifest['batch_id'])['entries'][0]['pending_user_requests']) != answered
    db.close(); service.close()


def test_close_coordinator_does_not_seal_answered_wait(tmp_path):
    service, workers, manifest = batch(tmp_path, count=1)
    original = workers.entries['0']
    with entry_scope(original) as (db, job):
        science = PolicyScienceService(db.conn); science.initialize()
        q = science.request_user_input({'status':'needs_resources', 'question':'Which supplied resource?',
            'reason':'Resource decision', 'options':['first','second'], 'expected_mandate_version':None,
            'idempotency_key':'question', 'job_id':job})
        finish_job(db, job, result=q)
        RuntimeService(db.conn).finish(original['execution_id'], 'waiting', result={'status':'needs_resources'})
        science.respond(q['request_id'], expected_mandate_version=None, idempotency_key='answer', answer='first')
    known=[{'case_id':'0','workspace':str(original['workspace'])}]
    (tmp_path/'launch.json').write_text(json.dumps({'batch_id':manifest['batch_id'],'cases':known}))
    observer=Observer(tmp_path,manifest['batch_id'])
    close_batch(service,observer,known,known,poll_seconds=0)
    assert not observer.sealed
    assert service.snapshot(manifest['batch_id'])['entries'][0]['status']=='waiting'


def test_explicit_source_successor_retains_delivery_answer_without_reopening_parent(research):
    from edara.framework.policy import plan_completion as delivery
    db, service, contract, science, parent, answer, idea = fixture(research,
        activate_idea=True, completion_target='plan_delivered', delivery_answer=True)
    runtime=RuntimeService(db.conn); before=runtime.budget()
    proposed=preview_scientific(db.conn,parent['execution_id'],changes={'source_revision':'fixed-repaired-source'},
        response_ids=[answer['response_id']])
    successor=runtime.submit(proposed['command'], source='cli', idempotency_key='authorized-successor',
        config=proposed['config'],budget_microusd=proposed['budget_microusd'])
    assert delivery_requests(db.conn,successor['execution_id'])[0]['response']['response_id']==answer['response_id']
    runtime.control(successor['execution_id'],'resume',expected_control_revision=successor['control_revision'],idempotency_key='resume')
    assert runtime.get_execution(parent['execution_id'])['status']=='stopped'
    assert runtime.budget()==before
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    from tests.framework.test_policy_experiments import PlanAuthor
    author=ContrastAuthor(db)
    dispatcher=Dispatcher(db.path.parent,mode='fake',p2_clients={'idea':author,'method':author},
        p3_editor=author,reviewers=fake_reviewers(db),experiment_clients={'experiment_plan':PlanAuthor(db)})
    class NoNewPolicy:
        def select(self,*args,**kwargs):
            raise AssertionError('Explicit closeout must not purchase new scientific selection')
    result=PolicyLoop(db.path.parent,NoNewPolicy(),dispatcher,mode='fake',
        budget_microusd=successor['budget']['limit_microusd'],execution_id=successor['execution_id'],
        run_id=successor['command']['policy_run_id'],resume=True,config=successor['config']).run()
    assert result['status']=='plan_delivered',result
    receipt=delivery.closing(db.conn)
    assert receipt['execution_id']==successor['execution_id']
    assert not receipt['scientific_acceptance']
    assert runtime.get_execution(parent['execution_id'])['status']=='stopped'


def test_batch_adopts_only_receipted_paused_successor_and_retains_slot_budget(prepared,tmp_path):
    from edara.framework.bench import aiib
    from edara.framework.domain.contracts import FrameworkError
    raw=aiib.load_batch(prepared)['entries'][0]
    boot=aiib.bootstrap_case(prepared,raw,tmp_path/'bootstrap',{},mode='fake',bootstrap_options=options())
    workers=ManualWorkers(); service=BatchService(tmp_path/'registry.db',workers)
    manifest={'batch_id':'fixed-continuation','max_active_topics':1,'max_admitted_topics':1,
        'authorized_total_microusd':aiib.CAP,'entries':[{'entry_id':'topic','workspace':boot['workspace'],
        'allocation_microusd':aiib.CAP,'config':boot['config']}],'accounts':[],'resources':[]}
    service.create(manifest,idempotency_key='create'); original=service.tick(manifest['batch_id'])['entries'][0]
    db=Database(Path(boot['workspace'])/'research.db'); rt=RuntimeService(db.conn); science=PolicyScienceService(db.conn)
    with execution_scope(db,kind='policy',execution_id=original['execution_id']):
        science.initialize();science.ensure_mandate(science.research.current_contract()['version_id'])
        science.configure_research_tree(rt.get_execution(original['execution_id'])['config'], original['execution_id'])
        q=science.request_user_input({'status':'needs_user_decision','question':'Deliver or repair?',
            'reason':'Explicit delivery choice', 'options':['repair','deliver_current'],
            'expected_mandate_version':science.mandate()['mandate_version'], 'idempotency_key':'question',
            'job_id':original['execution_id']})
        rt.finish(original['execution_id'],'waiting',result={'status':'needs_user_decision'})
    workers.alive.clear()
    answer=science.respond(q['request_id'],expected_mandate_version=science.mandate()['mandate_version'],
        idempotency_key='answer',answer={'resolution':'deliver_current'})
    service.control(manifest['batch_id'],'topic','stop',idempotency_key='historical-observer-stop')
    parent=rt.get_execution(original['execution_id']); before=rt.budget()
    proposed=preview_scientific(db.conn,parent['execution_id'],changes={'source_revision':'repaired-source'},response_ids=[answer['response_id']])
    successor=rt.submit(proposed['command'],source='cli',idempotency_key='successor',config=proposed['config'],budget_microusd=proposed['budget_microusd'])
    with pytest.raises(FrameworkError):
        service.adopt_continuation(manifest['batch_id'],'topic',parent['execution_id'],idempotency_key='bad')
    receipt=service.adopt_continuation(manifest['batch_id'],'topic',successor['execution_id'],idempotency_key='adopt')
    assert receipt==service.adopt_continuation(manifest['batch_id'],'topic',successor['execution_id'],idempotency_key='adopt')
    assert rt.budget()==before
    assert rt.get_execution(parent['execution_id'])==parent
    assert service.snapshot(manifest['batch_id'])['entries'][0]['status']=='paused'
    service.control(manifest['batch_id'],'topic','resume',idempotency_key='resume-successor')
    state=service.tick(manifest['batch_id'])
    assert state['entries'][0]['execution_id']==successor['execution_id']
    assert workers.launches[-1][2]==successor['execution_id']
    assert len(workers.launches)==2
    assert rt.budget()==before
    db.close();service.close()


def test_repaired_delivery_successor_rebinds_existing_closeout_and_retains_failed_parent(research):
    from edara.framework.policy import plan_completion as delivery
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    from tests.framework.test_policy_experiments import PlanAuthor
    db, service, contract, science, parent, answer, idea = fixture(research,
        activate_idea=True, completion_target='plan_delivered', delivery_answer=True)
    runtime = RuntimeService(db.conn)
    first = preview_scientific(db.conn, parent['execution_id'], changes={'source_revision':'source-one'},
                              response_ids=[answer['response_id']])
    interrupted = runtime.submit(first['command'], source='cli', idempotency_key='first-successor',
        config=first['config'], budget_microusd=first['budget_microusd'])
    runtime.control(interrupted['execution_id'], 'resume', expected_control_revision=interrupted['control_revision'], idempotency_key='first-resume')
    with execution_scope(db, kind='policy', execution_id=interrupted['execution_id']):
        prior_delivery = delivery.begin(db.conn, trigger='user_request', reason='Explicit closeout',
            basis={'response_id':answer['response_id']}, execution_id=interrupted['execution_id'])
        from tests.framework.test_research_dfs import method
        from tests.framework.experiment_fixture import make_version
        from edara.framework.policy import research_tree as tree
        from edara.framework.policy.user_wait import delivery_mandate_matches
        child = method(service, contract, idea, 'closing-method')
        tree.sync(db.conn); science.advance_research_tree()
        make_version(service, contract, 'proposal', {'title':'A prospective comparison',
            'problem':'An effect remains uncertain.', 'gap':'A controlled measurement is missing.',
            'idea':'Compare the declared conditions.', 'method':['Measure independent units.'],
            'validation':['Report differences and uncertainty.'], 'rq_coverage':{'rq-1':'direct'}}, [child['version_id']])
        tree.sync(db.conn); science.advance_research_tree()
        assert science.mandate()['mandate_version'] != answer['mandate_version']
        assert delivery_mandate_matches(db.conn, answer)

        job = start_job(db,kind='policy_review_version',phase='policy_dispatch',
            payload={'decision':{'action':'review_version','target_version':idea['version_id']}})
        finish_job(db,job,status='blocked',error='execution_paused')
        runtime.finish(interrupted['execution_id'], 'failed', result={'error_code':'invalid_policy_decision'})
    old_parent = runtime.get_execution(interrupted['execution_id']); budget = runtime.budget()
    second = preview_scientific(db.conn, interrupted['execution_id'], changes={'source_revision':'source-two'},
                               response_ids=[answer['response_id']])
    assert second['deferred_reviews'][0]['root_job_id'] == job
    successor = runtime.submit(second['command'],source='cli',idempotency_key='second-successor',
        config=second['config'],budget_microusd=second['budget_microusd'])
    runtime.control(successor['execution_id'],'resume',expected_control_revision=successor['control_revision'],idempotency_key='second-resume')
    assert delivery_requests(db.conn,successor['execution_id'])[0]['response']['response_id'] == answer['response_id']
    author=ContrastAuthor(db)
    dispatcher=Dispatcher(db.path.parent,mode='fake',p2_clients={'idea':author,'method':author},p3_editor=author,
        reviewers=fake_reviewers(db),experiment_clients={'experiment_plan':PlanAuthor(db)})
    class NoNewPolicy:
        def select(self,*args,**kwargs):
            raise AssertionError('Explicit delivery must not purchase new scientific selection')
    result=PolicyLoop(db.path.parent,NoNewPolicy(),dispatcher,mode='fake',
        budget_microusd=successor['budget']['limit_microusd'],execution_id=successor['execution_id'],
        run_id=successor['command']['policy_run_id'],resume=True,config=successor['config']).run()
    assert result['status']=='plan_delivered', result
    receipt=delivery.closing(db.conn)
    assert receipt['execution_id']==successor['execution_id'] and receipt['previous_delivery_sha256']
    assert prior_delivery['execution_id']==interrupted['execution_id']
    assert {k:v for k,v in runtime.get_execution(interrupted['execution_id']).items() if k != 'worker'} == {
        k:v for k,v in old_parent.items() if k != 'worker'}  # The shared owner read-model follows the new worker.
    assert runtime.budget() == budget
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(job,))['status']=='blocked'


def test_delivery_answer_does_not_cross_arbitrary_mandate_revision(research):
    from edara.framework.policy.user_wait import delivery_mandate_matches
    db, service, contract, science, parent, answer, idea = fixture(research,
        activate_idea=True, completion_target='plan_delivered', delivery_answer=True)
    assert delivery_mandate_matches(db.conn, answer)
    current = science.mandate()
    body = {k:v for k,v in current.items() if k not in {'mandate_version','version_id','previous_version','created_at'}}
    body['reason'] = 'A separate authorization revision is not a deterministic stage handoff.'
    science._save_mandate(body, current['mandate_version'])
    assert not delivery_mandate_matches(db.conn, answer)
