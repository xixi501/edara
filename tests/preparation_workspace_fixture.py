"""Synthetic engineering specifications on the actual preparation Policy chain."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from edara.agent import preparation_authority as authority
from edara.agent import preparation_workspace as workspace
from edara.agent.contracts import canonical_json_bytes
from edara.agent.preparation_skills import PreparationSkill
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA


def setup(store, root, monkeypatch, *, requirements=None, fail_first=False, executor=None, existing=False):
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from test_agent_native_proposal import advance_to
    from test_preparation_execution import spec
    from edara.agent.proposal_skills import METHOD_DESIGN_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    initialize=base.initialize_task
    def configured(store, task):
        config=json.loads(store.read_blob(ObjectRef.parse(task['config_capsule'])))
        config['preparation_workspace']=workspace.configuration()
        task['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        task['allowed_capabilities']=sorted(set(task['allowed_capabilities'])|set(authority.CAPABILITIES))
        frozen=json.loads(store.read_blob(ObjectRef.parse(task['skill_capsule'])))
        frozen=[s for s in frozen if s['capability_id'] not in authority.CAPABILITIES]+authority.specs(version='v2')
        task['skill_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(sorted(frozen,key=lambda s:s['capability_id']))).as_dict()
        initialize(store,task)
    monkeypatch.setattr(base,'initialize_task',configured)
    if existing:
        initial_setup=base.setup
        def reopen(*args,**kwargs):return initial_setup(*args,**dict(kwargs,initialize=False))
        monkeypatch.setattr(base,'setup',reopen)
    loop,policy,subject,transports=fixture.setup(store,root/'unused',monkeypatch,full=True,joint=True,target='exploratory-experiment')
    original_decision=policy.transport.decision_transform
    def decision(view,action,value):
        value=original_decision(view,action,value)
        if value['schema_version']=='edara.agent-skill-selection/v1':
            from edara.agent.policy import _DECISION_ACTION_TYPE
            value=dict(value);value.pop('capability_id')
            value.update(schema_version='edara.agent-policy-decision/v3',selected_action_id=action['action_id'],
                         decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']))
        return value
    policy.transport.decision_transform=decision
    method_skill=loop.registry.resolve(METHOD_DESIGN_CAPABILITY)
    review_skill=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
    for cap in authority.CAPABILITIES:
        owner=review_skill if cap.endswith('review') else method_skill
        loop.registry._skills[cap]=PreparationSkill(method_skill.workspace,cap,version='v2',
            model=owner._model(),identity=owner._bound_model_identity,root=root/'preparation')
    if not existing:
        advance_to(loop,policy,METHOD_DESIGN_CAPABILITY)
        loop.pause(created_at=base.NOW)
    requirements=deepcopy(requirements or [spec()['requirement']])
    image=requirements[0]['environment']['image']
    from edara.agent import resources,operator_commands as commands,resource_probe
    declaration=dict(resource_id='image',kind='environment',description='Frozen engineering image',locator=image,identity=image,available='declared')
    if not existing:
        assert commands.consume_one(store,commands.command(store.view(),'resource.import',dict(schema_version=resources.PROFILE,resources=[declaration])))['status']=='applied'
    ref=store.view().reference('resources','image')
    grant=dict(resource_id='image',declaration_sha256=ref.sha256,actions=['read','execute','expose_to_models'],stages=['design'],
        max_bytes=1048576,max_cost_microusd=0,allowed_hosts=[],revoked=False)
    if not existing:
        assert commands.consume_one(store,commands.command(store.view(),'resource.grant',grant,expected_refs={'resources/image':ref.sha256}))['status']=='applied'
    def probe(view,rid,*,checked_at):
        return dict(resource_id=rid,declaration_sha256=ref.sha256,verified=True,checks=dict(image_id=image,identity_matches=True),checked_at=checked_at)
    monkeypatch.setattr(resource_probe,'probe',probe)
    if not existing:
        assert commands.consume_one(store,commands.command(store.view(),'resource.probe',dict(resource_id='image'),expected_refs={'resources/image':ref.sha256}))['status']=='applied'
    from test_container_execution import Docker
    docker=Docker(root/'unused-output');starts=[]
    if executor is None:
        from edara.agent.container_execution import DockerExperimentExecutor
        def run(command,**kwargs):
            args=command[3:]
            if args[:2]==['image','inspect']:
                return subprocess.CompletedProcess(command,0,json.dumps([dict(Id=image,RepoDigests=[image])]).encode(),b'')
            if args[1]=='create':
                mount=next(a for a in args if a.startswith('type=bind,source=') and a.endswith(',target=/outputs'))
                docker.outputs=Path(mount.split('source=',1)[1].split(',target=',1)[0])
            result=docker(command,**kwargs)
            if args[1]=='wait':
                starts.append(True);(docker.outputs/'raw.csv').unlink()
                if fail_first and len(starts)==1:
                    docker.container['State']['ExitCode']=1
                else:(docker.outputs/'values.json').write_text('[1,2,3]',encoding='utf8')
            return result
        executor=DockerExperimentExecutor(executable=Path('docker'),context='fixture',image=image,cpus=1,
            memory_bytes=1024**3,pids_limit=64,timeout_seconds=10,run_command=run)
    for cap in authority.CAPABILITIES:loop.registry._skills[cap].executor=executor
    original=transports[0].response;generations=[];reviews=[]
    def generate(prompt):
        payload=json.loads(prompt.split('\n<output_correction>',1)[0]);operation=payload['operation']
        if operation=='preparation.generate':
            generations.append(payload)
            broken=fail_first and len(generations)==1
            return dict(files={'prepare.py':"from helper import values\nfrom pathlib import Path\nimport json\n"+
                ("raise RuntimeError('deliberate engineering failure')\n" if broken else
                 "Path('/outputs/values.json').write_text(json.dumps(values()))\n"),
                 'helper.py':'def values():\n    return [1,2,3]\n','config.json':'{"description":"fixed engineering case"}'})
        result=original(prompt)
        if operation=='design_method':result=dict(result,preparation_requirements=requirements)
        if operation=='proposal.composition.execution':result=dict(result,preparation_requirements=[])
        return result
    original_review=transports[1].response
    def review(prompt):
        payload=json.loads(prompt.split('\n<output_correction>',1)[0])
        if payload['operation']=='preparation.review':
            reviews.append(payload)
            return dict(approved=True,issues=[])
        return original_review(prompt)
    monkeypatch.setattr(transports[0],'response',generate)
    monkeypatch.setattr(transports[1],'response',review)
    if not existing:
        loop.resume(created_at=base.NOW,verify=False)
        loop.step(created_at=base.NOW,policy_model=policy)
    policy.transport.preferred_prefix='node-preparation-'
    return loop,policy,dict(generations=generations,reviews=reviews,docker=docker,starts=starts,subject=subject,transports=transports)


def finish(loop,policy,*,count=1):
    import api_research_fixture as base
    for _ in range(64):
        records=[loop.store.read_object(ref) for _,ref in loop.store.view().references('research_artifacts')
                 if ref.object_schema=='edara.preparation-receipt/v1']
        passed=[row for row in records if row['passed']]
        if len(passed)>=count:return passed
        state=loop.step(created_at=base.NOW,policy_model=policy)
        assert state['status']=='running',state
    raise AssertionError('Preparation did not finish within the engineering step envelope.')
