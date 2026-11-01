"""Production Policy/Dispatcher/client wiring with offline HTTP and real SQLite."""
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, current_context, require_job
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.policy import experiment_actions
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.runtime import build
from edara.framework.experiments.service import ExperimentService
from tests.framework.test_research_versions import research
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_only_loop import prepared_proposal, authorize_plan, make_loop
from tests.framework.test_preparation_tools import policy as preparation_policy


@pytest.mark.parametrize('interrupt', [False, True, 'technical', 'responsibility', 'blocked_output'])
def test_live_runtime_dispatcher_preparation_and_resume_do_not_rebuy_policy(research, monkeypatch, interrupt, capsys):
    import edara.framework.providers.live as provider
    real_send = provider.send_raw
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    plan_loop, _, _, _, _ = make_loop(db, monkeypatch)
    assert plan_loop.run()['status'] == 'plan_reviewed'
    plan = service.get_version(db.fetchone("SELECT version_id FROM research_versions WHERE kind='experiment_plan' ORDER BY rowid DESC LIMIT 1")['version_id'])
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as local:
        science.authorize_experiments(scope='preparation', expected_plan_version=plan['version_id'],
            expected_mandate_version=science.mandate()['mandate_version'], job_id=local['execution_id'],
            idempotency_key='fixture-preparation', reason='Prepare without subject execution')
    profile = _profile().model_copy(update={'context_window': 1_000_000}).model_dump(mode='json')
    config = {'mode': 'live', 'policy_protocol': 'research/offers-v2', 'authorization_scope': 'preparation',
        'budget_microusd': 1_000_000, 'preparation': preparation_policy(),
        **{role+'_model_config': profile for role in ['policy','implementation','reference_analyst','implementation_verifier','experiment_plan']}}
    if interrupt=='blocked_output':config['preparation']['responsibility_policy']='system-preparation/v1'
    sent = []
    def handle(request):
        body = json.loads(request.content); packet = json.loads(body['messages'][-1]['content'])
        if 'offers' in packet:
            offer = next(o for o in packet['offers'] if o['action']=='implement_experiment' and o['enabled'])
            answer = {'offer_id': offer['offer_id'], 'reason': 'Prepare the reviewed fixed plan',
                      'research_task': {'purpose': 'Prepare the implementation and report missing resources'}}
            sent.append('policy')
        else:
            assert packet['protocol']=='experiment-preparation/v1'
            answer = {'action':'needs_resources','reason':'A configured compute resource is required',
                'requirements':[{'need_id':'compute','kind':'compute','reason':'Build the fixed implementation'}]}
            if packet.get('responsibility_policy') == 'system-preparation/v1':
                assert packet['delegated_task']['reason']
                answer.pop('requirements')
                answer['external_requests']=[{'capability':'compute_host','blocking_action':'prepare_environment',
                    'resource':{'need_id':'compute','kind':'compute','reason':'Run the build on an authorized host'}}]
            sent.append('implementation')
        content='not a complete JSON response' if interrupt=='blocked_output' and 'offers' not in packet else json.dumps(answer)
        response = {'model':body['model'],'choices':[{'finish_reason':'stop',
            'message':{'role':'assistant','content':content}}],
            'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(response).encode()))
    monkeypatch.setattr(provider,'send_raw',real_send)
    monkeypatch.setattr(httpx,'AsyncHTTPTransport',lambda **kwargs:httpx.MockTransport(handle))
    actual_model = ExperimentService._model
    bindings=[]
    def verify_binding(self, request, role, client, packet, **kwargs):
        if interrupt == 'technical' and client.db.conn is not self.conn:
            return actual_model(self,request,role,client,packet,**kwargs)
        assert isinstance(client,LiveModelClient) and client.db.conn is self.conn
        bindings.append(role)
        return actual_model(self,request,role,client,packet,**kwargs)
    monkeypatch.setattr(ExperimentService,'_model',verify_binding)
    original_bind=experiment_actions.bound_clients
    paused=[]
    def pause_before_author(actions):
        if interrupt == 'technical' and not paused:
            paused.append(True)
            return actions.dispatcher.experiment_clients  # Reproduce the original production connection failure.
        if interrupt is True and not paused:
            ctx=current_context(actions.db.conn); rt=RuntimeService(actions.db.conn)
            e=rt.get_execution(ctx['execution_id'])
            rt.control(e['execution_id'],'pause',expected_control_revision=e['control_revision'],
                       idempotency_key='offline-pause-before-author')
            paused.append(True)
            require_job(actions.db.conn,ctx['parent_job_id'])
        return original_bind(actions)
    monkeypatch.setattr(experiment_actions,'bound_clients',pause_before_author)
    runtime=build(db.path.parent,config)
    original_client=runtime.dispatcher.experiment_clients['implementation']
    original_conn=original_client.db.conn
    loop=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',
        budget_microusd=1_000_000,config=runtime.config,audit_model=runtime.audit)
    # Generate a real paid historical decision using the pre-program-routing
    # policy. Only origin creation is historical; every recovery below runs the
    # production route, with its original frozen decision and operation.
    import edara.framework.policy.author_review as routing
    try:
        with monkeypatch.context() as historical_origin:
            historical_origin.setattr(routing,'choose_preparation',lambda *args,**kwargs:None)
            if interrupt == 'technical':
                # This case specifically covers pre-isolation terminal history.
                # Current task isolation is exercised by test_mainline_recovery.
                def historical_failure(conn, decision, view, error, **kwargs):
                    conn.execute("UPDATE policy_steps SET status='failed',error=? WHERE step_id=?",
                                 (str(error),kwargs['step_id']))
                    conn.commit()
                    raise error
                historical_origin.setattr('edara.framework.policy.failure_recovery.capture',historical_failure)
            result=loop.run()
        assert original_client.db.conn is original_conn
    finally:
        runtime.close()
    if interrupt=='blocked_output':
        assert result['status']=='waiting_engineering',result
        assert sent==['policy','implementation']
        rt=RuntimeService(db.conn);before=rt.budget();state=rt.get_execution(loop.execution_id)
        original_records={t:[dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')]
                          for t in ('execution_attempts','execution_raw_responses')}
        assert state['status']=='waiting' and not state['worker']['lease_valid']
        rt.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='observe-blocked-slot')
        runtime=build(db.path.parent,config)
        try:
            result=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',run_id=loop.run_id,
                execution_id=loop.execution_id,config=runtime.config).run()
        finally:runtime.close()
        # Task isolation keeps the same engineering wait on re-observation,
        # without purchasing another Policy/author call or changing old attempts.
        assert result['status']=='waiting_engineering' and sent==['policy','implementation'] and rt.budget()==before
        assert {t:[dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')]
                for t in original_records}==original_records
        return
    if interrupt == 'responsibility':
        assert result['status']=='needs_resources' and sent==['policy','implementation']
        from edara.framework.experiments.responsibility import adoption_preview, adopt
        from edara.framework.execution.store import digest
        rt=RuntimeService(db.conn)
        step=db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?',(loop.run_id,))
        qid=json.loads(step['result_json'])['request_id']
        originals=[dict(r) for r in db.fetchall('SELECT * FROM execution_operations WHERE execution_id=? ORDER BY rowid',(loop.execution_id,))]
        raw=[dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')]
        packets={r['job_id']:r['payload'] for r in db.fetchall("SELECT job_id,payload FROM jobs WHERE execution_id=? AND kind='implementation'",(loop.execution_id,))}
        original_request=dict(db.fetchone('SELECT * FROM policy_science_requests WHERE request_id=?',(qid,)))
        budget=rt.budget();run_budget=rt.budget('run:'+loop.execution_id)
        preview=adoption_preview(db.conn,loop.execution_id,qid)
        assert preview['applicable'] and not preview['resource_fulfillment_claimed']
        args=dict(expected_preview_id=preview['preview_id'],expected_control_revision=preview['control_revision'],
                  idempotency_key='adopt-system-preparation',reason='User supplies APIs and compute; the system performs preparation')
        db.conn.execute('UPDATE execution_state SET control_revision=control_revision+1 WHERE execution_id=?',(loop.execution_id,))
        with pytest.raises(FrameworkError):adopt(db.conn,loop.execution_id,qid,**args)
        db.conn.rollback()
        from edara.framework.policy.cli import main
        capsys.readouterr()
        assert main(['preparation-policy-preview','--workspace',str(db.path.parent),'--execution-id',loop.execution_id,'--request-id',qid])==0
        assert json.loads(capsys.readouterr().out)['preview_id']==preview['preview_id']
        from fastapi.testclient import TestClient
        from edara.framework.ui.server import create_app,_run_id
        app=create_app([db.path.parent])
        monkeypatch.setattr(app.state.policy_workers,'resume_execution',lambda *args:pytest.fail('Adoption must never start a worker'))
        with TestClient(app) as browser:
            endpoint='/api/runs/'+_run_id(db.path.parent)+'/executions/'+loop.execution_id
            shown=browser.get(endpoint+'/preparation-policy-preview',params={'request_id':qid})
            assert shown.status_code==200 and shown.json()['preview_id']==preview['preview_id']
            response=browser.post(endpoint+'/preparation-policy',json={'request_id':qid,**args})
            assert response.status_code==200,response.text
            receipt=response.json()
        assert adopt(db.conn,loop.execution_id,qid,**args)==receipt
        assert rt.budget()==budget and rt.budget('run:'+loop.execution_id)==run_budget
        assert dict(db.fetchone('SELECT * FROM policy_science_requests WHERE request_id=?',(qid,)))==original_request
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_operations WHERE execution_id=? ORDER BY rowid',(loop.execution_id,))]==originals
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')]==raw
        answer=json.loads(db.fetchone('SELECT data_json FROM policy_science_responses WHERE request_id=?',(qid,))['data_json'])['answer']
        assert answer['resolution']=='system_preparation' and answer['resources_provided'] is False
        e=rt.get_execution(loop.execution_id);assert e['status']=='paused'
        rt.control(loop.execution_id,'resume',expected_control_revision=e['control_revision'],idempotency_key='resume-new-responsibilities')
        runtime=build(db.path.parent,config)
        try:
            result=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',run_id=loop.run_id,
                execution_id=loop.execution_id,budget_microusd=1_000_000,config=runtime.config).run()
        finally:runtime.close()
        assert result['status']=='needs_resources'
        assert sent==['policy','implementation','implementation']
        for identity,payload in packets.items():assert db.fetchone('SELECT payload FROM jobs WHERE job_id=?',(identity,))['payload']==payload
        assert all(dict(db.fetchone('SELECT * FROM execution_operations WHERE operation_id=?',(o['operation_id'],)))==o for o in originals)
        assert rt.get_execution(loop.execution_id)['budget']['limit_microusd']==1_000_000
        # A repeat observation of the new genuine resource wait buys nothing.
        before=rt.budget();e=rt.get_execution(loop.execution_id)
        rt.control(loop.execution_id,'resume',expected_control_revision=e['control_revision'],idempotency_key='observe-resource-wait')
        runtime=build(db.path.parent,config)
        try:
            repeated=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',run_id=loop.run_id,
                execution_id=loop.execution_id,budget_microusd=1_000_000,config=runtime.config).run()
        finally:runtime.close()
        assert repeated['status']=='needs_resources' and rt.budget()==before
        assert sent==['policy','implementation','implementation']
        from edara.framework.experiments.tasks import active_view
        projected=[t for t in active_view(db.conn) if t['execution_id']==loop.execution_id]
        assert len(projected)==1 and projected[0]['state']=='waiting' and projected[0]['wait_reason']=='external_resources'
        return
    if interrupt:
        assert sent==['policy']
        rt=RuntimeService(db.conn);e=rt.get_execution(loop.execution_id)
        if interrupt == 'technical':
            assert e['status']=='failed' and result['status']=='dispatch_failed'
            from edara.framework.policy.technical_recovery import preview, apply
            from edara.framework.policy.cli import main
            capsys.readouterr()
            assert main(['technical-recovery-preview','--workspace',str(db.path.parent),'--execution-id',loop.execution_id])==0
            cli_preview=json.loads(capsys.readouterr().out)
            before=rt.budget(); original_config=e['config']; original_error=result['error']
            original_step=dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?',(loop.run_id,)))
            old_packets={r['job_id']:r['payload'] for r in db.fetchall("SELECT job_id,payload FROM jobs WHERE execution_id=? AND kind='implementation'",(loop.execution_id,))}
            original_scopes=[dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')]
            original_grants=[dict(r) for r in db.fetchall('SELECT * FROM execution_grants')]
            value=preview(db.conn,loop.execution_id)
            assert value['applicable'] and cli_preview['preview_id']==value['preview_id']
            # Exact CAS rejects changed limits even if the action would still fit.
            db.conn.execute("UPDATE execution_scopes SET limit_microusd=limit_microusd+1 WHERE scope_id=?",('run:'+loop.execution_id,))
            with pytest.raises(FrameworkError):
                apply(db.conn,loop.execution_id,expected_preview_id=value['preview_id'],expected_control_revision=e['control_revision'],
                      idempotency_key='stale-recovery',reason='Explicit offline recovery')
            db.conn.rollback()
            assert rt.get_execution(loop.execution_id)['status']=='failed'
            # Terminal scientific success, user stop, live owner and changed science are not technical recovery.
            for sql,args in [
                ("UPDATE jobs SET status='completed' WHERE job_id=?",(loop.execution_id,)),
                ("UPDATE execution_state SET desired_control='stop' WHERE execution_id=?",(loop.execution_id,)),
                ("UPDATE execution_owner SET owner_id='another-worker',expires_at=9999999999 WHERE singleton=1",()),
                ("UPDATE research_heads SET version_id='missing' WHERE artifact_id=?",(plan['artifact_id'],)),
                ("UPDATE execution_attempts SET billing_status='billing_unknown',held_microusd=100 WHERE execution_id=?",(loop.execution_id,))]:
                db.conn.execute(sql,args)
                assert not preview(db.conn,loop.execution_id)['applicable']
                db.conn.rollback()
            from fastapi.testclient import TestClient
            from edara.framework.ui.server import create_app, _run_id
            app=create_app([db.path.parent])
            monkeypatch.setattr(app.state.policy_workers,'resume_execution',lambda *a:pytest.fail('Apply must never start a worker'))
            with TestClient(app) as browser:
                endpoint='/api/runs/'+_run_id(db.path.parent)+'/executions/'+loop.execution_id
                shown=browser.get(endpoint+'/technical-recovery-preview')
                assert shown.status_code==200 and shown.json()['preview_id']==value['preview_id']
                command={'expected_preview_id':value['preview_id'],'expected_control_revision':e['control_revision'],
                         'idempotency_key':'recover-original','reason':'Explicit offline technical recovery'}
                applied=browser.post(endpoint+'/technical-recovery',json=command)
                assert applied.status_code==200,applied.text
                receipt=applied.json()
                assert receipt['status']=='recovered_paused' and not receipt['worker_started']
                assert receipt['prior_failure']['root_job']['status']=='failed'
                assert receipt['prior_failure']['step']['error']==original_error
                assert browser.post(endpoint+'/technical-recovery',json=command).json()==receipt
            assert rt.budget()==before and rt.get_execution(loop.execution_id)['config']==original_config
            assert [dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')]==original_scopes
            assert [dict(r) for r in db.fetchall('SELECT * FROM execution_grants')]==original_grants
            assert sent==['policy']
            e=rt.get_execution(loop.execution_id)
            from edara.framework.policy.technical_recovery import continuing
            from edara.framework.policy.models import PolicyDecision
            from edara.framework.policy.research_observation import snapshot
            recovered_step=dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?',(loop.run_id,)))
            frozen_decision=PolicyDecision.model_validate_json(recovered_step['decision_json'])
            live_view=snapshot(db.conn,protocol='research/offers-v2')
            assert continuing(db.conn,recovered_step,frozen_decision,live_view)
            with pytest.raises(FrameworkError):
                continuing(db.conn,recovered_step,frozen_decision.model_copy(update={'reason':'Different scientific decision'}),live_view)
            identity=next(iter(old_packets))
            db.conn.execute("UPDATE jobs SET payload='{}' WHERE job_id=?",(identity,))
            with pytest.raises(FrameworkError):
                continuing(db.conn,recovered_step,frozen_decision,live_view)
            db.conn.rollback()
            with pytest.raises(sqlite3.IntegrityError, match='immutable'):
                db.conn.execute("DELETE FROM execution_commands WHERE kind='policy_technical_recovery'")
            db.conn.rollback()
            import edara.framework.policy.technical_recovery as recovery_module
            real_row=recovery_module.row
            with monkeypatch.context() as missing_receipt:
                missing_receipt.setattr(recovery_module,'row',lambda conn,sql,args=():
                    None if sql.startswith('SELECT result_json FROM execution_commands') else real_row(conn,sql,args))
                with pytest.raises(FrameworkError):
                    continuing(db.conn,recovered_step,frozen_decision,live_view)
            # An idempotent apply is a receipt read, never a way around a later user stop.
            db.conn.execute('BEGIN')
            rt.control(loop.execution_id,'stop',expected_control_revision=e['control_revision'],idempotency_key='stop-after-recovery')
            assert apply(db.conn,loop.execution_id,**command)==receipt
            assert rt.get_execution(loop.execution_id)['status']=='stopped'
            db.conn.rollback()
            assert rt.get_execution(loop.execution_id)['status']=='paused'
        assert e['status']=='paused'
        original_policy=dict(db.fetchone('SELECT * FROM execution_operations WHERE execution_id=?',(loop.execution_id,)))
        rt.control(loop.execution_id,'resume',expected_control_revision=e['control_revision'],idempotency_key='offline-resume-preparation')
        runtime=build(db.path.parent,config)
        try:
            result=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',
                run_id=loop.run_id,execution_id=loop.execution_id,budget_microusd=1_000_000,config=runtime.config).run()
        finally:
            runtime.close()
        assert dict(db.fetchone('SELECT * FROM execution_operations WHERE operation_id=?',(original_policy['operation_id'],)))==original_policy
    assert result['status']=='needs_resources',result
    assert sent==['policy','implementation'] and bindings==['implementation']
    assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts WHERE execution_id=?',(loop.execution_id,))['n']==2
    step=db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?',(loop.run_id,))
    assert step['status']=='resource_waiting' and step['audit_job_id'] is None
    if interrupt == 'technical':
        assert step['step_id']==original_step['step_id'] and step['action_job_id']==original_step['action_job_id']
        for identity,payload in old_packets.items():
            assert db.fetchone('SELECT payload FROM jobs WHERE job_id=?',(identity,))['payload']==payload
    assert RuntimeService(db.conn).budget('run:'+loop.execution_id)['unknown_hold_microusd']==0


def test_all_experimental_roles_rebind_locally_but_never_across_databases(tmp_path):
    a=Database(tmp_path/'research.db');b=Database(tmp_path/'research.db');other=Database(tmp_path/'other.db')
    try:
        clients={role:LiveModelClient(a,_profile(),budget_microusd=100000,phase=role)
                 for role in ['implementation','reference_analyst','implementation_verifier']}
        actions=SimpleNamespace(db=b,dispatcher=SimpleNamespace(experiment_clients=clients))
        bound=experiment_actions.bound_clients(actions)
        for role in clients:
            assert bound[role].db is b and clients[role].db is a
            assert bound[role].profile==clients[role].profile and bound[role].phase==role
        actions.db=other
        with pytest.raises(FrameworkError,match='research database'):
            experiment_actions.bound_clients(actions)
    finally:
        a.close();b.close();other.close()


def test_current_qualified_plan_routes_directly_through_live_client_and_replays_original_slot(research,monkeypatch):
    """Current policy routes qualification directly, with no paid Policy/audit."""
    import edara.framework.providers.live as provider
    from edara.framework.policy.author_review import verified_preparation_route
    real_send=provider.send_raw
    db,service,science,proposal,_=prepared_proposal(research,monkeypatch)
    authorize_plan(db,service,science,proposal)
    plan_loop,_,_,_,_=make_loop(db,monkeypatch)
    assert plan_loop.run()['status']=='plan_reviewed'
    plan=service.get_version(db.fetchone("SELECT version_id FROM research_versions WHERE kind='experiment_plan' ORDER BY rowid DESC LIMIT 1")['version_id'])
    with execution_scope(db,kind='experiment_authorize',source='human',config={'mode':'local'}) as local:
        science.authorize_experiments(scope='preparation',expected_plan_version=plan['version_id'],
            expected_mandate_version=science.mandate()['mandate_version'],job_id=local['execution_id'],
            idempotency_key='direct-live-preparation',reason='Prepare the exact qualified Plan, without subjects')
    profile=_profile().model_copy(update={'context_window':1_000_000}).model_dump(mode='json')
    config={'mode':'live','policy_protocol':'research/offers-v2','authorization_scope':'preparation',
        'budget_microusd':1_000_000,'preparation':{**preparation_policy(),'responsibility_policy':'system-preparation/v1'},
        **{role+'_model_config':profile for role in ['policy','implementation','reference_analyst','implementation_verifier','experiment_plan']}}
    sent=[];bindings=[]
    def handle(request):
        body=json.loads(request.content);packet=json.loads(body['messages'][-1]['content'])
        assert 'offers' not in packet and packet['protocol']=='experiment-preparation/v1'
        assert packet['plan_version_id']==plan['version_id'] and packet['task_runtime']=='preparation-task/v2'
        assert packet['delegated_task']['reason'].startswith('Program-scheduled preparation')
        sent.append(packet)
        answer={'action':'needs_resources','reason':'An authorized compute host is missing',
            'external_requests':[{'capability':'compute_host','blocking_action':'prepare_environment',
                'resource':{'need_id':'compute','kind':'compute','reason':'Run the declared build and synthetic checks'}}]}
        return httpx.Response(200,stream=httpx.ByteStream(json.dumps({'model':body['model'],
            'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(answer)}}],
            'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}).encode()))
    monkeypatch.setattr(provider,'send_raw',real_send)
    monkeypatch.setattr(httpx,'AsyncHTTPTransport',lambda **kwargs:httpx.MockTransport(handle))
    original_model=ExperimentService._model
    def bound(self,request,role,client,packet,**kwargs):
        assert isinstance(client,LiveModelClient) and client.db.conn is self.conn
        bindings.append(role)
        return original_model(self,request,role,client,packet,**kwargs)
    monkeypatch.setattr(ExperimentService,'_model',bound)
    runtime=build(db.path.parent,config)
    source_client=runtime.dispatcher.experiment_clients['implementation'];source_conn=source_client.db.conn
    loop=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',budget_microusd=1_000_000,config=runtime.config,audit_model=runtime.audit)
    try:
        result=loop.run()
        assert source_client.db.conn is source_conn
    finally:runtime.close()
    assert result['status']=='needs_resources' and len(sent)==1 and bindings==['implementation']
    step=dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?',(loop.run_id,)))
    assert step['decision_job_id'] is None and step['audit_job_id'] is None
    assert verified_preparation_route(db.conn,step,json.loads(step['decision_json']))
    originals=[dict(r) for r in db.fetchall('SELECT * FROM execution_operations WHERE execution_id=? ORDER BY rowid',(loop.execution_id,))]
    assert len(originals)==1
    frozen=json.loads(originals[0]['request_json'])
    assert json.loads(frozen['user'])==sent[0]
    assert frozen['output_contract']['role']=='preparation_step'
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE job_id IN (SELECT job_id FROM jobs WHERE execution_id=?) AND kind IN ('policy_selection','policy_audit')",(loop.execution_id,))['n']==0
    raw=[dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses WHERE operation_id=?',(originals[0]['operation_id'],))]
    rt=RuntimeService(db.conn);budget=rt.budget();execution=rt.get_execution(loop.execution_id)
    rt.control(loop.execution_id,'resume',expected_control_revision=execution['control_revision'],idempotency_key='resume-direct-live-slot')
    runtime=build(db.path.parent,config)
    try:
        repeated=PolicyLoop(db.path.parent,runtime.policy,runtime.dispatcher,mode='live',run_id=loop.run_id,
            execution_id=loop.execution_id,budget_microusd=1_000_000,config=runtime.config).run()
    finally:runtime.close()
    assert repeated['status']=='needs_resources' and len(sent)==1 and rt.budget()==budget
    assert [dict(r) for r in db.fetchall('SELECT * FROM execution_operations WHERE execution_id=? ORDER BY rowid',(loop.execution_id,))]==originals
    assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses WHERE operation_id=?',(originals[0]['operation_id'],))]==raw


@pytest.mark.parametrize('fault', ['profile', 'connection', 'client_type'])
def test_live_service_guards_still_reject_unbound_clients_before_sending(tmp_path, monkeypatch, fault):
    db=Database(tmp_path/'research.db'); second=Database(tmp_path/'research.db')
    try:
        def forbidden(*args, **kwargs):
            raise AssertionError('Invalid binding must never reach model transport')
        monkeypatch.setattr(LiveModelClient,'complete_json',forbidden)
        profile=_profile()
        with execution_scope(db,kind='experiment',config={'mode':'live',
                'implementation_model_config':profile.model_dump(mode='json')},budget_microusd=100000) as e:
            client=LiveModelClient(second if fault=='connection' else db,
                profile.model_copy(update={'profile_id':'different'}) if fault=='profile' else profile,budget_microusd=100000)
            if fault=='client_type': client=SimpleNamespace(provider_mode='live')
            expected='experiment_model_profile_mismatch' if fault=='profile' else 'experiment_live_receipt_required'
            with pytest.raises(FrameworkError) as error:
                ExperimentService(db.conn)._model({'job_id':e['execution_id']},'implementation',client,{})
            assert error.value.code==expected
            assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='execution_operations'")
    finally:
        db.close();second.close()
