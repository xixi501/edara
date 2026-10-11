import resource_discovery_fixture as fixture
import pytest
from edara.agent import runtime


def test_resource_kernel_prioritizes_suspended_original_execution(monkeypatch):
    from edara.agent.research_kernel import ResourcePreparationKernel
    from edara.agent import preparation_selection
    sentinel=object()
    monkeypatch.setattr(ResourcePreparationKernel,'prepare_context_management_turn',lambda self,plan:sentinel)
    def forbidden(*args,**kwargs):raise AssertionError('Suspended execution was bypassed')
    monkeypatch.setattr(preparation_selection,'prepare_turn',forbidden)
    assert ResourcePreparationKernel(None).prepare_turn(plan={}) is sentinel


def test_native_engineering_target_explicit_stop_and_audit(tmp_path):
    topic=tmp_path/'topic.md';topic.write_text('Find small public tabular data and validate it.',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration(),target='resource-preparation',
                            ports_builder=fixture.ports()) as task:
        for _ in range(6):
            state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if state['status']!='running':break
        assert state['status']=='paused',state
        from edara.agent.execution_state import read_skill_executions
        rows=read_skill_executions(task.store.view())
        assert len(rows)==1 and rows[0]['skill_invocation']['capability_id']=='resource.plan'
        assert rows[0]['skill_result']['outputs']['passed'] is False
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.parametrize('invalid_selection',[False,True])
def test_native_complete_discovery_preparation_and_readonly_replay(tmp_path,invalid_selection):
    topic=tmp_path/'topic.md';topic.write_text('Find and compare small public CSV datasets, choose a package, and independently profile the selected input.',encoding='utf8')
    invalid_sent=False
    def fault(prompt,result):
        nonlocal invalid_sent
        if invalid_selection and not invalid_sent and prompt['operation']=='resource.select':
            invalid_sent=True
            result=dict(result,unexpected='Invalid author field must be repaired without duplicate nodes.')
        return result
    ports,http,docker=fixture.complete_ports(tmp_path,author_fault=fault)
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration(),target='resource-preparation',ports_builder=ports) as task:
        from edara.agent.preparation_planning import blockers
        assert blockers(task.store.view(),'proposal.method.design',{})[0]['reason']=='resource_discovery_unresolved'
        for _ in range(40):
            state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if state['status']!='running':break
        assert state['status']=='completed',state
        assert len(task.store.view().references('resources'))==3
        assert not blockers(task.store.view(),'proposal.method.design',{})
        from edara.agent.resources import snapshot
        from edara.agent.proposal_model_ports import ProposalModelProposer
        from types import SimpleNamespace
        import json
        resources=snapshot(task.store.view(),model_visible=True)
        author=ProposalModelProposer(SimpleNamespace(preparation_resources=lambda:resources),{})
        prompt=json.loads(author.prepare_call(system='fixture',operation='design_method',contract={},inputs={},instruction='Design')['prompt'])
        assert prompt['resource_summary']['discovery_manifests'][0]['inputs'][0]['path']=='data.csv'
        assert 'exact acquired resource_id' in prompt['instruction']
        before=(len(http),len(docker.calls),task.store.head())
        assert task.store.verify()['verdict']=='passed'
        assert before==(len(http),len(docker.calls),task.store.head())
    with runtime.open_store(tmp_path/'run') as store:
        assert store.verify()['verdict']=='passed'


def test_ineligible_inspections_return_to_resource_author(tmp_path):
    topic=tmp_path/'topic.md';topic.write_text('Find documented public CSV data.',encoding='utf8')
    decisions=[]
    def answer(prompt,result):
        if prompt['operation']=='resource.plan':
            prior=prompt['prior'];decisions.append(prior)
            if 'inspect' in prior:
                assert prior['inspect']['passed'] is False
                assert len(prior['inspect']['payload']['inspections'])==2
                return dict(decision='stop',need='Public CSV with documented usage conditions.',queries=[],
                            rationale='Both inspected fixtures lack declared usage conditions; preserve this bounded stop.')
        return result
    ports,http,docker=fixture.complete_ports(tmp_path,author_fault=answer,unlicensed=True)
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration(),
                            target='resource-preparation',ports_builder=ports) as task:
        for _ in range(20):
            state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if state['status']!='running':break
        from edara.agent.execution_state import read_skill_executions
        caps=[e['skill_invocation']['capability_id'] for e in read_skill_executions(task.store.view())]
        assert caps==['resource.plan','resource.search','resource.inspect','resource.plan']
        assert state['status']=='paused' and len(decisions)==2 and not docker.calls
        assert task.store.verify()['verdict']=='passed'


def test_ordinary_research_cannot_bypass_resource_obligation(tmp_path):
    import runtime_fixture
    from edara.agent.resource_discovery import configuration
    from edara.agent.preparation_workspace import configuration as workspace
    from edara.agent.preparation_planning import admit,PreparationBlocked,node_blockers
    from edara.agent.native_routing import native_routing_context
    from edara.agent.research_kernel import native_kernel
    from edara.agent.plan_state import read_plan
    config=runtime_fixture.configuration('exploratory-experiment')
    config['resource_discovery']=configuration();config['preparation_workspace']=workspace()
    config['analysis']['container']=fixture.configuration()['analysis']['container']
    config['control']['limits'].update(max_download_bytes=1024**3,max_network_requests=400)
    topic=tmp_path/'topic.md';topic.write_text('A scientific task requiring acquired data.',encoding='utf8')
    def ports(*args):
        from edara.agent.skill import SkillRegistry
        discovery,policy,models,network=fixture.ports()(*args)
        ordinary,_,_,_=runtime_fixture.build_ports(*args)
        return SkillRegistry([*ordinary._skills.values(),*discovery._skills.values()]),policy,models,network
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',ports_builder=ports) as task:
        view=task.store.view();context=native_routing_context(view)
        with pytest.raises(PreparationBlocked):admit(view,'proposal.method.design',{})
        assert node_blockers(context,dict(capability_id='proposal.method.design'))
        turn=native_kernel(view).prepare_turn(plan=read_plan(view))
        assert any(a['capability_id']=='resource.plan' for a in turn.legal_actions)
        assert all(a['capability_id']!='proposal.method.design' for a in turn.legal_actions)


@pytest.mark.parametrize('boundary',['model_response','download_complete','container_complete'])
def test_recovery_keeps_completed_operations_and_original_accounting(tmp_path,monkeypatch,boundary):
    from edara.agent.resource_fetch import ResourceFetch
    from edara.agent.container_execution import DockerExperimentExecutor
    class Crash(BaseException):pass
    topic=tmp_path/'topic.md';topic.write_text('Profile a public table with an acquired wheel.',encoding='utf8')
    ports,http,docker=fixture.complete_ports(tmp_path);crashed=False
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration(),target='resource-preparation',ports_builder=ports) as task:
        with monkeypatch.context() as patch:
            if boundary=='model_response':
                transport=task.loop.model_ports[0].transport;original=transport.obtain
                def call(*args,**kwargs):
                    original(*args,**kwargs)
                    raise Crash()
                patch.setattr(transport,'obtain',call)
            elif boundary=='download_complete':
                original=ResourceFetch.download
                def download(self,source,url,**kwargs):
                    value=original(self,source,url,**kwargs)
                    if url.endswith('data.csv'):raise Crash()
                    return value
                patch.setattr(ResourceFetch,'download',download)
            else:
                original=DockerExperimentExecutor.execute
                def execute(self,**kwargs):
                    value=original(self,**kwargs)
                    raise Crash()
                patch.setattr(DockerExperimentExecutor,'execute',execute)
            with pytest.raises(Crash):
                for _ in range(20):task.loop.step(created_at=runtime.now(),policy_model=task.policy)
    before_http=list(http)
    with runtime.resume_run(tmp_path/'run',ports_builder=ports) as task:
        for _ in range(40):
            state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if state['status']!='running':break
        assert state['status']=='completed',state
        assert task.store.verify()['verdict']=='passed'
        assert all(http.count(url)==1 for url in set(before_http))
        assert sum(c[1]=='start' for c in docker.calls)==3
        calls=[task.store.read_object(ref) for _,ref in task.store.view().references('model_calls')]
        assert all(c['phase']=='committed' for c in calls)
