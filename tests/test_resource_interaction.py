from copy import deepcopy
import pytest
from edara.agent import runtime, resources, operator_commands as commands
from edara.agent.store_v2 import StateStoreError
import runtime_fixture as fixture


@pytest.fixture
def task(tmp_path):
    topic=tmp_path/'topic.md';topic.write_text('Resource preparation fixture',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration('evidence-prefix'),
                            target='evidence-prefix',ports_builder=fixture.build_ports) as task:
        task.loop.pause(created_at=runtime.now())
        yield task


def declare(task, path):
    import hashlib
    d=dict(resource_id='data1',kind='data',description='Fixed data',locator=str(path),
           identity=hashlib.sha256(path.read_bytes()).hexdigest(),available='declared')
    c=commands.command(task.store.view(),'resource.import',dict(schema_version=resources.PROFILE,resources=[d]))
    assert commands.consume_one(task.store,c)['status']=='applied'
    return d


def test_resource_declaration_does_not_grant_access(task,tmp_path):
    p=tmp_path/'input.json';p.write_text('[1,2,3]',encoding='utf8')
    declare(task,p)
    assert not resources.permitted(task.store.view(),'data1','read')
    with pytest.raises(StateStoreError,match='authorization'):
        resources.local_probe(task.store.view(),'data1',checked_at=runtime.now())
    ref=task.store.view().reference('resources','data1')
    g=dict(resource_id='data1',declaration_sha256=ref.sha256,actions=['read'],stages=['design'],
           max_bytes=100,max_cost_microusd=0,allowed_hosts=[],revoked=False)
    c=commands.command(task.store.view(),'resource.grant',g,expected_refs={'resources/data1':ref.sha256})
    assert commands.consume_one(task.store,c)['status']=='applied'
    assert not resources.permitted(task.store.view(),'data1','read')
    c=commands.command(task.store.view(),'resource.probe',{'resource_id':'data1'},expected_refs={'resources/data1':ref.sha256})
    assert commands.consume_one(task.store,c)['status']=='applied'
    assert resources.permitted(task.store.view(),'data1','read')
    assert task.store.view().get('run_control','current')['status']=='paused'
    assert task.store.verify()['verdict']=='passed'


def test_command_replay_and_stale_declaration(task,tmp_path):
    p=tmp_path/'x';p.write_bytes(b'a');d=declare(task,p)
    v=task.store.view();old=v.reference('resources','data1')
    c=commands.command(v,'resource.import',dict(schema_version=resources.PROFILE,resources=[dict(d,available='unavailable')]),
        expected_refs={'resources/data1':old.sha256},command_id='fixed')
    commands.submit(task.store.run_dir,c)
    first=commands.consume_pending(task.store)[0];head=task.store.head()
    assert commands.consume_pending(task.store)==[]
    assert commands.consume_one(task.store,c)==first and task.store.head()==head
    different=deepcopy(c);different['payload']['resources'][0]['description']='different'
    with pytest.raises(StateStoreError,match='different content'):
        commands.submit(task.store.run_dir,different)
    stale=commands.command(task.store.view(),'resource.import',dict(schema_version=resources.PROFILE,resources=[d]),
        expected_refs={'resources/data1':old.sha256})
    assert commands.consume_one(task.store,stale)['status']=='rejected'
    assert task.store.verify()['verdict']=='passed'


def test_grant_cannot_enable_capabilities(task,tmp_path):
    p=tmp_path/'x';p.write_bytes(b'a');declare(task,p)
    ref=task.store.view().reference('resources','data1')
    g=dict(resource_id='data1',declaration_sha256=ref.sha256,actions=['read'],stages=['design'],
           max_bytes=100,max_cost_microusd=0,allowed_hosts=[],revoked=False,capability_id='preparation.run')
    c=commands.command(task.store.view(),'resource.grant',g,expected_refs={'resources/data1':ref.sha256})
    assert commands.consume_one(task.store,c)['status']=='rejected'
    from edara.agent.preparation_authority import capabilities
    assert 'preparation.run' not in capabilities(task.store.view())


def test_resource_request_reply_versions_and_replay(task,tmp_path,monkeypatch):
    from edara.agent import preparation_resources as requests
    from test_preparation_execution import spec
    source=task.store.view().references('inputs')[0][1]
    requirement=deepcopy(spec()['requirement'])
    requirement['environment']['resource_id']='env'
    monkeypatch.setattr(requests,'requirements',lambda view:[(source,'source-node',requirement)])
    assert requests.reconcile(task.store)
    key=task.store.view().references('resource_requests')[0][0]
    row=resources.get(task.store.view(),'resource_requests',key)
    assert row['status']=='open' and row['cost_microusd'] is None
    head=task.store.head()
    assert not requests.reconcile(task.store) and task.store.head()==head
    p=tmp_path/'data';p.write_bytes(b'a');declare(task,p)
    ref=task.store.view().reference('resource_requests',key)
    expected={'resource_requests/'+key:ref.sha256}
    payload=dict(request_id=key,action='partial',message='Declared this input; environment is still missing.',resource_ids=['data1'])
    c=commands.command(task.store.view(),'request.respond',payload,expected_refs=expected)
    assert commands.consume_one(task.store,c)['status']=='rejected'
    expected['resources/data1']=task.store.view().reference('resources','data1').sha256
    c=commands.command(task.store.view(),'request.respond',payload,expected_refs=expected)
    # Unrelated declarations may advance the head without invalidating the answer.
    other=dict(resource_id='other',kind='data',description='unrelated',locator=str(p),identity='a'*64,available='declared')
    commands.consume_one(task.store,commands.command(task.store.view(),'resource.import',
        dict(schema_version=resources.PROFILE,resources=[other])))
    receipt=commands.consume_one(task.store,c)
    assert receipt['status']=='applied'
    answered=resources.get(task.store.view(),'resource_requests',key)
    assert answered['status']=='answered' and answered['answers'][-1]['resource_refs']['resources/data1']['sha256']==expected['resources/data1']
    assert commands.consume_one(task.store,c)==receipt
    assert task.store.view().get('run_control','current')['reason_code']=='user_paused'
    ref=task.store.view().reference('resource_requests',key)
    decline=commands.command(task.store.view(),'request.respond',
        dict(payload,action='decline',resource_ids=[],message='This resource cannot be supplied.'),
        expected_refs={'resource_requests/'+key:ref.sha256})
    assert commands.consume_one(task.store,decline)['status']=='applied'
    assert not requests.reconcile(task.store)
    assert resources.get(task.store.view(),'resource_requests',key)['status']=='declined'
    assert task.store.verify()['verdict']=='passed'


def test_resource_fulfillment_revocation_and_resume_boundaries(task,tmp_path,monkeypatch):
    import json
    from edara.agent import preparation_resources as requests,preparation_authority as authority
    from edara.agent.run_control import control_batch
    from test_preparation_execution import spec
    source=task.store.view().references('inputs')[0][1]
    requirement=deepcopy(spec()['requirement'])
    monkeypatch.setattr(requests,'requirements',lambda view:[(source,'source-node',requirement)])
    monkeypatch.setattr(authority,'current',lambda view:dict(auto_resume_resources=True))
    requests.reconcile(task.store)
    key=task.store.view().references('resource_requests')[0][0]
    assert not requests.may_resume(task.store.view())
    declaration=dict(resource_id='image',kind='environment',description='Pinned fixture',
        locator=requirement['environment']['image'],identity=requirement['environment']['image'],available='declared')
    commands.consume_one(task.store,commands.command(task.store.view(),'resource.import',dict(schema_version=resources.PROFILE,resources=[declaration])))
    ref=task.store.view().reference('resources','image')
    grant=dict(resource_id='image',declaration_sha256=ref.sha256,actions=['read','execute'],stages=['design'],
        max_bytes=0,max_cost_microusd=0,allowed_hosts=[],revoked=False)
    assert commands.consume_one(task.store,commands.command(task.store.view(),'resource.grant',grant,
        expected_refs={'resources/image':ref.sha256}))['status']=='applied'
    from edara.agent import resource_probe
    monkeypatch.setattr(resource_probe,'probe',lambda view,rid,checked_at:dict(resource_id=rid,
        declaration_sha256=ref.sha256,verified=True,checks={'identity_matches':True},checked_at=checked_at))
    assert commands.consume_one(task.store,commands.command(task.store.view(),'resource.probe',dict(resource_id='image'),
        expected_refs={'resources/image':ref.sha256}))['status']=='applied'
    assert requests.reconcile(task.store)
    assert resources.get(task.store.view(),'resource_requests',key)['status']=='fulfilled'
    # The original human pause is not permission for an automatic wakeup.
    assert not requests.may_resume(task.store.view())
    task.store.commit(task.store.head(),control_batch(task.store,status='running',reason_code='resumed',created_at=runtime.now()))
    task.store.commit(task.store.head(),control_batch(task.store,status='paused',reason_code='resource_waiting',
        created_at=runtime.now(),diagnostic=dict(error_type='resource_waiting',message=json.dumps(dict(request_ids=[key])))))
    assert requests.may_resume(task.store.view())
    assert commands.consume_one(task.store,commands.command(task.store.view(),'resource.revoke',dict(resource_id='image'),
        expected_refs={'resources/image':ref.sha256,'resource_grants/image':task.store.view().reference('resource_grants','image').sha256}))['status']=='applied'
    assert requests.reconcile(task.store)
    assert resources.get(task.store.view(),'resource_requests',key)['status']=='validating'
    assert not requests.may_resume(task.store.view())
    assert not task.store.view().references('subject_calls')
    assert task.store.verify()['verdict']=='passed'


def test_inbox_survives_writer_competition_and_restart(task,tmp_path):
    from edara.agent.store_v2 import StateConflict
    p=tmp_path/'input';p.write_bytes(b'fixed')
    command=commands.command(task.store.view(),'resource.import',dict(schema_version=resources.PROFILE,
        resources=[dict(resource_id='queued',kind='data',description='Queued fixture',locator=str(p),identity='a'*64,available='declared')]),command_id='restart-command')
    commands.submit(task.store.run_dir,command)
    with pytest.raises(StateConflict):runtime.open_store(task.store.run_dir,writable=True,audit_on_open=False)
    path=task.store.run_dir
    task.close()
    with runtime.open_store(path,writable=True,audit_on_open=False) as store:
        assert len(commands.consume_pending(store))==1
        head=store.head()
        assert commands.consume_one(store,command)['status']=='applied'
        assert store.head()==head
        assert store.verify()['verdict']=='passed'


def test_cli_probe_consumes_reply_and_uses_native_resource_resume(task,tmp_path,monkeypatch,capsys):
    import json
    from types import SimpleNamespace
    from edara.agent import preparation_resources as requests,preparation_authority as authority,resource_cli,resource_probe
    from edara.agent.run_control import control_batch
    from test_preparation_execution import spec
    source=task.store.view().references('inputs')[0][1]
    requirement=deepcopy(spec()['requirement'])
    monkeypatch.setattr(requests,'requirements',lambda view:[(source,'source-node',requirement)])
    monkeypatch.setattr(authority,'current',lambda view:dict(auto_resume_resources=True))
    requests.reconcile(task.store)
    key=task.store.view().references('resource_requests')[0][0]
    declaration=dict(resource_id='image',kind='environment',description='Pinned fixture',
        locator=requirement['environment']['image'],identity=requirement['environment']['image'],available='declared')
    commands.consume_one(task.store,commands.command(task.store.view(),'resource.import',
        dict(schema_version=resources.PROFILE,resources=[declaration])))
    ref=task.store.view().reference('resources','image')
    grant=dict(resource_id='image',declaration_sha256=ref.sha256,actions=['read','execute'],stages=['design'],
        max_bytes=0,max_cost_microusd=0,allowed_hosts=[],revoked=False)
    commands.consume_one(task.store,commands.command(task.store.view(),'resource.grant',grant,
        expected_refs={'resources/image':ref.sha256}))
    task.store.commit(task.store.head(),control_batch(task.store,status='running',reason_code='resumed',created_at=runtime.now()))
    task.store.commit(task.store.head(),control_batch(task.store,status='paused',reason_code='resource_waiting',
        created_at=runtime.now(),diagnostic=dict(error_type='resource_waiting',message=json.dumps(dict(request_ids=[key])))))
    monkeypatch.setattr(resource_probe,'probe',lambda view,rid,checked_at:dict(resource_id=rid,
        declaration_sha256=ref.sha256,verified=True,checks={'identity_matches':True},checked_at=checked_at))
    path=task.store.run_dir
    task.close()
    original_resume=runtime.resume_run
    resumed=[]
    def resume(path,**kwargs):
        assert kwargs==dict(resource_resume=True)
        # Only external ports are substituted. Native reopen, authorization,
        # implementation binding and run control execute unchanged.
        value=original_resume(path,ports_builder=fixture.build_ports,**kwargs)
        resumed.append(value.store.view().get('run_control','current')['status'])
        original_run=value.loop.run
        value.loop.run=lambda **options:original_run(**dict(options,stop_requested=lambda:True))
        return value
    monkeypatch.setattr(runtime,'resume_run',resume)
    args=SimpleNamespace(research_command='resources',operation='probe',run_dir=path,
        resource_id='image',input=None,output=None,command_id='cli-verify')
    assert resource_cli.handle(args)[1]==0
    assert resumed==['running']
    with runtime.open_store(path,audit_on_open=False) as store:
        assert store.view().get('operator_receipts','cli-verify')['status']=='applied'
        assert resources.get(store.view(),'resource_requests',key)['status']=='fulfilled'
        assert store.view().get('run_control','current')['status']=='paused'
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'


def test_preparation_enable_is_atomic_and_does_not_backdate(task):
    from edara.agent import preparation_authority as authority
    from edara.agent.store_v2 import CommitBatch,StateUpdate
    from edara.agent.task_state import read_task_root
    old=task.store.view();root=read_task_root(old)
    required={p for s in authority.specs() for p in s['required_permissions']}
    if any(not root['permission_ceiling'][p] for p in required):
        with pytest.raises(StateStoreError,match='permission ceiling'):
            authority.preview(old,sources={'fixture':'a'*64},authorization='Explicit fixture.',created_at=runtime.now())
        assert task.store.head()==old.state_ref
        return
    preview=authority.preview(old,sources={'fixture':'a'*64},authorization='Explicit fixture.',created_at=runtime.now())
    ref=task.store.put_object('preparation_authorization',preview)
    with pytest.raises(StateStoreError,match='together'):
        task.store.commit(old.state_ref,CommitBatch((StateUpdate('preparation_authorization','current',ref),),reason='fixture'))
    assert task.store.head()==old.state_ref and authority.current(old) is None
    authority.apply(task.store,preview,expected_state_ref=old.state_ref.as_dict(),
        all_specs=[s.skill_spec for s in task.loop.registry._skills.values()]+authority.specs())
    assert not set(authority.CAPABILITIES)&authority.capabilities(old)
    assert set(authority.CAPABILITIES)<=authority.capabilities(task.store.view())
    assert task.store.verify()['verdict']=='passed'


def test_new_run_preparation_activation_atomic_binding(tmp_path):
    from edara.agent import preparation_authority as authority
    from edara.agent.store_v2 import CommitBatch,StateUpdate
    topic=tmp_path/'topic.md';topic.write_text('Independent preparation activation fixture',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration('exploratory-experiment'),
            target='exploratory-experiment',ports_builder=fixture.build_ports) as task:
        task.loop.pause(created_at=runtime.now())
        old=task.store.view()
        value=authority.preview(old,sources=runtime.package_sources(),authorization='Explicit preparation fixture.',created_at=runtime.now())
        ref=task.store.put_object('preparation_authorization',value)
        with pytest.raises(StateStoreError,match='together'):
            task.store.commit(old.state_ref,CommitBatch((StateUpdate('preparation_authorization','current',ref),),reason='fixture'))
        assert task.store.head()==old.state_ref
        authority.apply(task.store,value,expected_state_ref=old.state_ref.as_dict(),
            all_specs=[s.skill_spec for s in task.loop.registry._skills.values()]+authority.specs())
        assert authority.current(old) is None
        assert set(authority.CAPABILITIES)<=authority.capabilities(task.store.view())
        assert task.store.verify()['verdict']=='passed'


def test_same_resource_need_retains_refusal_across_design_rebinding(task,tmp_path,monkeypatch):
    from edara.agent import preparation_resources as requests
    from test_preparation_execution import spec
    source=task.store.view().references('inputs')[0][1]
    requirement=deepcopy(spec()['requirement'])
    current=[(source,'source-node',requirement)]
    monkeypatch.setattr(requests,'requirements',lambda view:current)
    assert requests.reconcile(task.store)
    key,ref=task.store.view().references('resource_requests')[0]
    command=commands.command(task.store.view(),'request.respond',dict(request_id=key,action='decline',
        message='This environment is unavailable.',resource_ids=[]),expected_refs={'resource_requests/'+key:ref.sha256})
    assert commands.consume_one(task.store,command)['status']=='applied'
    refused=resources.get(task.store.view(),'resource_requests',key)
    assert refused['status']=='declined'
    path=tmp_path/'new-input';path.write_bytes(b'new design context')
    declare(task,path)
    new_source=task.store.view().reference('resources','data1')
    renamed=dict(requirement,requirement_id='renamed',description='Renamed unchanged preparation')
    current[:]=[(new_source,'new-source-node',renamed)]
    assert requests.reconcile(task.store)
    rebound=resources.get(task.store.view(),'resource_requests',key)
    assert rebound['status']=='declined' and rebound['answers']==refused['answers']
    assert rebound['source_refs']==[new_source.as_dict()]
    assert len(task.store.view().references('resource_requests'))==1
    assert not requests.reconcile(task.store)
    # A genuinely different scientific requirement is a new question.
    changed=deepcopy(renamed);changed['environment']['image']='fixture@sha256:'+'c'*64
    current[:]=[(new_source,'new-source-node',changed)]
    assert requests.reconcile(task.store)
    assert len(task.store.view().references('resource_requests'))==2


@pytest.mark.parametrize('group,operation', [('resources','discover'),('requests','list'),('preparation','enable-preview')])
def test_resource_commands_use_public_cli_result_contract(task,tmp_path,capsys,group,operation):
    import json
    from edara.agent import cli
    head=task.store.head();path=tmp_path/'public-cli.json'
    args=['research',group,operation,'--run-dir',str(task.store.run_dir),'--output',str(path)]
    if group=='preparation':args+=['--reason','Explicit fixture preparation scope']
    code=cli.main(args)
    output=json.loads(capsys.readouterr().out)
    if group=='preparation':
        # The evidence-only fixture has no external-execution permission.
        assert code==1 and output['error_type']=='StateStoreError'
        assert 'permission ceiling' in output['message']
        assert not path.exists()
    else:
        assert code==0 and output==json.loads(path.read_bytes())
    assert task.store.head()==head


@pytest.mark.parametrize('action,status', [('decline','declined'),('defer','deferred'),
                                         ('withdraw','withdrawn'),(None,'fulfilled')])
def test_preparation_selection_respects_resource_answer_after_availability(task,monkeypatch,action,status):
    from types import SimpleNamespace
    from edara.agent import preparation_resources as requests, preparation_selection as selection
    from edara.agent import research_capability_routing
    from test_preparation_execution import spec
    source=task.store.view().references('inputs')[0][1]
    required=deepcopy(spec()['requirement'])
    current=[(source,'source-node',required)]
    monkeypatch.setattr(requests,'requirements',lambda view:current)
    assert requests.reconcile(task.store)
    key,ref=task.store.view().references('resource_requests')[0]
    if action is not None:
        command=commands.command(task.store.view(),'request.respond',dict(request_id=key,action=action,
            message='Explicit fixture decision.',resource_ids=[]),expected_refs={'resource_requests/'+key:ref.sha256})
        assert commands.consume_one(task.store,command)['status']=='applied'
    # External resource availability can change without withdrawing the user's answer.
    monkeypatch.setattr(requests,'missing',lambda view,requirement:[])
    requests.reconcile(task.store)
    monkeypatch.setattr(selection,'current',lambda view:dict(created_at='2026-01-01T00:00:00Z'))
    monkeypatch.setattr(research_capability_routing,'outputs_by_node',lambda store:{})
    def choices():
        context=SimpleNamespace(store=SimpleNamespace(view=task.store.view()),
            plan={'nodes':[dict(node_id='source-node',state='verified',dependencies=[])]})
        return selection.available(context)
    assert resources.get(task.store.view(),'resource_requests',key)['status']==status
    assert bool(choices())==(status=='fulfilled')
    current[:]=[(source,'source-node',dict(required,requirement_id='renamed',description='Same need renamed'))]
    requests.reconcile(task.store)
    assert len(task.store.view().references('resource_requests'))==1
    assert resources.get(task.store.view(),'resource_requests',key)['status']==status
    assert bool(choices())==(status=='fulfilled')
