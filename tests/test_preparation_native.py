from copy import deepcopy
from edara.agent.preparation import requirement,artifact_sha256
from edara.agent.preparation_planning import blockers,pending_blockers,admit_model_request,PreparationBlocked
from edara.agent.proposal_contracts import build_method_design,METHOD_PREPARATION_SCHEMA
from edara.agent.store_v2 import ObjectRef,StateRef,digest
from edara.agent import preparation_authority as authority
from test_preparation_execution import spec
import pytest


class View:
    def __init__(self,method):
        self.state_ref=StateRef('r',1,'a'*64)
        self.ref=ObjectRef('r','research_artifact',method['schema_version'],digest(method),len(str(method)))
        self.method=method
    def get(self,collection,key):
        if collection=='preparation_authorization':
            return dict(schema_version=authority.SCHEMA,contract=authority.CONTRACT,
                source_state_ref=self.state_ref.as_dict(),skill_specs=authority.specs(),authorization='fixture',auto_resume_resources=False,
                created_at='2026-01-01T00:00:00Z',package_sources={'test.py':'b'*64})
        return None
    def reference(self,collection,key):
        return self.ref if collection=='research_artifacts' and key==self.ref.sha256 else None
    def references(self,collection):
        return []
    def read_object(self,ref):
        assert ref==self.ref
        return self.method


def method(requirements=None):
    fields=dict(candidate_sha256='a'*64,evidence_view_sha256='b'*64,evidence_ids=[],mechanism='Fixed fixture',
        inputs=['fixed input'],outputs=['fixed output'],intervention_location='input',baseline_difference='none',
        formalism='Retain values.',excluded_complexity=[])
    if requirements is not None: fields.update(schema_version=METHOD_PREPARATION_SCHEMA,preparation_requirements=requirements)
    return build_method_design(**fields)


def test_preparation_blocks_unmet_downstream_work():
    v=View(method([spec()['requirement']]))
    values={'method_sha256':v.ref.sha256}
    assert blockers(v,'proposal.experiment.design',values)[0]['reason']=='preparation_unverified'
    assert blockers(v,'proposal.method.design',values)==[]
    assert blockers(v,'literature.query.plan',values)==[]
    legacy=View(method())
    assert blockers(legacy,'proposal.experiment.design',{'method_sha256':legacy.ref.sha256})[0]['reason']=='preparation_contract_missing'
    complete=View(method([]))
    assert blockers(complete,'proposal.experiment.design',{'method_sha256':complete.ref.sha256})==[]


def test_prepared_request_cannot_bypass_new_admission():
    v=View(method([spec()['requirement']]))
    prepared=dict(invocation=dict(capability_id='proposal.experiment.design',inputs={'method_sha256':v.ref.sha256},invocation_id='existing'))
    ref=ObjectRef('r','prepared_skill','edara.agent-prepared-skill/v2','c'*64,10)
    read=v.read_object
    v.read_object=lambda r:prepared if r==ref else read(r)
    v.references=lambda c:[('existing',ref)] if c=='skill_invocations' else []
    assert pending_blockers(v)[0]['invocation_id']=='existing'
    with pytest.raises(PreparationBlocked): admit_model_request(v,{'operation_id':'existing:0'})


def test_new_method_requires_explicit_preparation_and_keeps_old_hash():
    value=method();old=digest(value)
    assert digest(method())==old
    with pytest.raises(Exception,match='fields'):
        from edara.agent.proposal_contracts import validate_method_design
        validate_method_design(dict(value,schema_version=METHOD_PREPARATION_SCHEMA))
    assert method([])['preparation_requirements']==[]

@pytest.mark.parametrize('with_preparation',[False, 'reference', 'properties', 'rejected', 'oversized', 'resource'])
def test_preparation_activation_and_method_contract_native(tmp_path, monkeypatch, request, with_preparation):
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from test_agent_native_proposal import advance_to
    from edara.agent.preparation_skills import PreparationSkill
    from edara.agent.proposal_skills import METHOD_DESIGN_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    from edara.agent.store_v2 import StateStoreError
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True,joint=True)
        request.addfinalizer(loop.research_context.close)
        original_decision=policy.transport.decision_transform
        def choose_bound_action(view, action, decision):
            decision=original_decision(view,action,decision)
            if decision['schema_version']=='edara.agent-skill-selection/v1':
                from edara.agent.policy import _DECISION_ACTION_TYPE
                decision=dict(decision)
                decision.pop('capability_id')
                decision.update(schema_version='edara.agent-policy-decision/v3',
                    selected_action_id=action['action_id'],
                    decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']))
            return decision
        policy.transport.decision_transform=choose_bound_action
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        monkeypatch.setattr(ProposalDesignCoordinator,'scientific_rejection_exhausted',lambda *a,**kw:False)
        advance_to(loop,policy,METHOD_DESIGN_CAPABILITY)
        method_skill=loop.registry.resolve(METHOD_DESIGN_CAPABILITY)
        review_skill=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
        for cap in authority.CAPABILITIES:
            owner=review_skill if cap.endswith('review') else method_skill
            loop.registry._skills[cap]=PreparationSkill(method_skill.workspace,cap,
                model=owner._model(),identity=owner._bound_model_identity,root=tmp_path/'preparation')
        assert not (set(authority.CAPABILITIES)&authority.capabilities(store.view()))
        loop.pause(created_at=base.NOW)
        preview=authority.preview(store.view(),sources={'fixture.py':'a'*64},
            authorization='Fixture preparation only, no collection.',created_at=base.NOW)
        head=store.head()
        authority.apply(store,preview,expected_state_ref=head.as_dict(),
            all_specs=[s.skill_spec for s in loop.registry._skills.values()])
        enabled=store.head()
        authority.apply(store,preview,expected_state_ref=head.as_dict(),
            all_specs=[s.skill_spec for s in loop.registry._skills.values()])
        assert store.head()==enabled
        assert set(authority.CAPABILITIES)<=authority.capabilities(store.view())
        required=deepcopy(spec()['requirement'])
        output_text='[1,2,3]' if with_preparation!='oversized' else '['+','.join(['1']*1024)+']'
        if with_preparation == 'properties':
            output_text='{"ids":["a","b"],"p":[0.25,0.75]}'
            required['requirement_id']='bounded-fixture'
            required['scientific_rules']='Produce IDs a,b and their probabilities 0.25,0.75 in this order.'
            required['acceptance']=[dict(rule_id='ids',path='values.json',kind='json_unique',pointer=['ids'],expected=True),
                dict(rule_id='probabilities',path='values.json',kind='json_range',pointer=['p'],expected=[0,1])]

        if with_preparation and with_preparation!='resource':
            from edara.agent import resources,operator_commands as commands,resource_probe
            from edara.agent.container_execution import DockerExperimentExecutor
            from pathlib import Path
            from types import SimpleNamespace
            import json,subprocess
            image=required['environment']['image']
            declaration=dict(resource_id='image',kind='environment',description='Frozen fixture image',
                locator=image,identity=image,available='declared')
            assert commands.consume_one(store,commands.command(store.view(),'resource.import',
                dict(schema_version=resources.PROFILE,resources=[declaration])))['status']=='applied'
            ref=store.view().reference('resources','image')
            grant=dict(resource_id='image',declaration_sha256=ref.sha256,actions=['read','execute','expose_to_models'],
                stages=['design'],max_bytes=1048576,max_cost_microusd=0,allowed_hosts=[],revoked=False)
            assert commands.consume_one(store,commands.command(store.view(),'resource.grant',grant,
                expected_refs={'resources/image':ref.sha256}))['status']=='applied'
            # Fixed test adapter substitutes only external image discovery.
            def probe(view,rid,*,checked_at):
                return dict(resource_id=rid,declaration_sha256=ref.sha256,verified=True,
                            checks=dict(image_id=image,identity_matches=True),checked_at=checked_at)
            monkeypatch.setattr(resource_probe,'probe',probe)
            assert commands.consume_one(store,commands.command(store.view(),'resource.probe',dict(resource_id='image'),
                expected_refs={'resources/image':ref.sha256}))['status']=='applied'
            from test_container_execution import Docker
            docker=Docker(tmp_path/'unused-outputs')
            def run(command,**kwargs):
                args=command[3:]
                if args[:2]==['image','inspect']:
                    return subprocess.CompletedProcess(command,0,json.dumps([dict(Id=image,RepoDigests=[image])]).encode(),b'')
                if args[1]=='create':
                    mount=next(a for a in args if a.startswith('type=bind,source=') and a.endswith(',target=/outputs'))
                    docker.outputs=Path(mount.split('source=',1)[1].split(',target=',1)[0])
                result=docker(command,**kwargs)
                if args[1]=='wait':
                    (docker.outputs/'raw.csv').unlink()
                    (docker.outputs/'values.json').write_text(output_text,encoding='utf8')
                return result
            executor=DockerExperimentExecutor(executable=Path('docker'),context='fixture',image=image,cpus=1,
                memory_bytes=1024**3,pids_limit=64,timeout_seconds=10,run_command=run)
            for cap in authority.CAPABILITIES:loop.registry._skills[cap].executor=executor
        original=transports[0].response
        authored_methods=[]
        generation_attempts=[]
        def response(prompt):
            import json
            operation=json.loads(prompt.split('\n<output_correction>',1)[0])['operation']
            if operation=='preparation.generate':
                generation_attempts.append(True)
                if with_preparation=='reference' and len(generation_attempts)==1:return dict(files={})
                return dict(files={'prepare.py':"from pathlib import Path\nPath('/outputs/values.json').write_text("+repr(output_text)+")\n"})
            result=original(prompt)
            if operation=='proposal.composition.execution':result=dict(result,preparation_requirements=[])
            if json.loads(prompt.split('\n<output_correction>',1)[0])['operation']=='design_method':
                authored_methods.append(True)
                result=dict(result,preparation_requirements=[required] if with_preparation and len(authored_methods)==1 else [])
            return result
        monkeypatch.setattr(transports[0],'response',response)
        original_review=transports[1].response
        def review_response(prompt):
            import json
            if json.loads(prompt.split('\n<output_correction>',1)[0])['operation']=='preparation.review':
                return (dict(approved=False,issues=['The declared acceptance does not justify the proposed transformation.'])
                        if with_preparation=='rejected' else dict(approved=True,issues=[]))
            return original_review(prompt)
        monkeypatch.setattr(transports[1],'response',review_response)
        loop.resume(created_at=base.NOW,verify=False)
        loop.step(created_at=base.NOW,policy_model=policy)
        methods=[store.read_object(ref) for _,ref in store.view().references('research_artifacts')
                 if ref.object_schema==METHOD_PREPARATION_SCHEMA]
        assert len(methods)==1,loop.status()
        assert methods[0]['preparation_requirements']==([required] if with_preparation else [])
        if with_preparation:
            policy.transport.preferred_prefix='node-preparation-'
            for _ in range(30):
                state=loop.step(created_at=base.NOW,policy_model=policy)
                receipts=[ref for _,ref in store.view().references('research_artifacts')
                          if ref.object_schema=='edara.preparation-receipt/v1']
                if with_preparation in {'rejected','oversized','resource'}:
                    pending=[key for key,ref in store.view().references('revision_requests')
                             if ref.object_schema=='edara.research-revision-request/v4']
                    if pending and store.view().reference('revision_outcomes',pending[0]):break
                if receipts:break
                assert state['status']=='running',state
            if with_preparation in {'rejected','oversized','resource'}:
                assert not receipts
                assert len(authored_methods)==2,state
                if with_preparation=='resource':
                    from edara.agent import resources
                    assert store.view().get('revision_requests',pending[0])['origin']['kind']=='preparation_resource'
                    assert store.view().references('resource_requests')
                    from edara.agent.preparation_resources import reconcile
                    reconcile(store)  # Next native safe point after author outcome.
                    assert all(resources.get(store.view(),'resource_requests',key)['status']=='superseded'
                        for key,_ in store.view().references('resource_requests'))
                assert store.view().reference('revision_outcomes',pending[0]) is not None
                assert not subject.calls
                assert store.verify()['verdict']=='passed'
                return
            assert len(receipts)==1,state
            if with_preparation=='reference':assert len(generation_attempts)==2
            assert store.read_object(receipts[0])['passed']
            from edara.agent.preparation_planning import blockers
            assert blockers(store.view(),'proposal.experiment.design',{'method_sha256':artifact_sha256(methods[0])})==[]
            from edara.agent.preparation_materials import material_view
            consumer=dict(source_state_ref=store.head().as_dict(),inputs={'method_sha256':artifact_sha256(methods[0])})
            projected=material_view(store.view(),consumer,'proposer')
            assert projected[0]['files'][0]['content_utf8']==output_text
            assert material_view(store.view(),consumer,'subject')==[]
            if with_preparation=='properties':
                from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
                advance_to(loop,policy,EXPERIMENT_DESIGN_CAPABILITY)
                loop.step(created_at=base.NOW,policy_model=policy)
                plans=[ref for _,ref in store.view().references('research_artifacts') if ref.object_schema=='edara.experiment-plan/v2']
                assert len(plans)==1,loop.status()
                assert store.read_object(plans[0])['preparation_requirements']==[]
                from edara.agent.output_context import scientific_prompt
                from edara.agent.store_v2 import ObjectRef
                requests=[]
                for _,ref in store.view().references('model_calls'):
                    saved=store.read_object(ref); req=store.read_object(ObjectRef.parse(saved['request_ref']))
                    text=scientific_prompt(store.view(),req)
                    if 'proposal.composition.execution' in text:requests.append(text)
                def contains(value):
                    if isinstance(value,dict):
                        return value.get('content_utf8')==output_text or any(contains(v) for v in value.values())
                    if isinstance(value,list):return any(contains(v) for v in value)
                    return False
                assert requests and any(contains(json.loads(text)) for text in requests)

        assert not subject.calls
        assert store.verify()['verdict']=='passed'


def test_legacy_prepared_work_is_held_and_author_completes_contract(tmp_path,monkeypatch,request):
    import json
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from test_agent_native_proposal import advance_to
    from edara.agent.preparation_skills import PreparationSkill
    from edara.agent.proposal_skills import METHOD_DESIGN_CAPABILITY,EXPERIMENT_DESIGN_CAPABILITY,DESIGN_REVIEW_CAPABILITY
    from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
    from edara.agent.execution_state import prepare_skill
    from edara.agent.skill_contracts import build_skill_invocation
    from edara.agent.preparation_holds import held_invocations
    from edara.agent.preparation_revision import SCHEMA
    from edara.agent.turn_state import pending_turn
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True,joint=True)
        request.addfinalizer(loop.research_context.close)
        monkeypatch.setattr(ProposalDesignCoordinator,'scientific_rejection_exhausted',lambda *a,**kw:False)
        advance_to(loop,policy,METHOD_DESIGN_CAPABILITY)
        loop.step(created_at=base.NOW,policy_model=policy)
        turn=advance_to(loop,policy,EXPERIMENT_DESIGN_CAPABILITY)
        assert turn['selected_action']['capability_id']==EXPERIMENT_DESIGN_CAPABILITY
        selected=turn['selected_action'];skill=loop.registry.resolve(selected['capability_id'])
        inputs=loop.kernel.prepare_native_invocation(view=store.view(),capability_id=selected['capability_id'],plan_node_id=selected['plan_node_id']).inputs
        call=build_skill_invocation(skill_spec=skill.skill_spec,source_state_ref=store.head().as_dict(),
            plan_node_id=selected['plan_node_id'],granted_permissions=skill.skill_spec['required_permissions'],inputs=inputs,created_at=base.NOW)
        old=prepare_skill(store,skill_spec=skill.skill_spec,invocation=call,turn_id=turn['turn_id'])
        loop.pause(created_at=base.NOW)
        method_skill=loop.registry.resolve(METHOD_DESIGN_CAPABILITY)
        for cap in authority.CAPABILITIES:
            owner=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY) if cap.endswith('review') else method_skill
            loop.registry._skills[cap]=PreparationSkill(method_skill.workspace,cap,model=owner._model(),
                identity=owner._bound_model_identity,root=tmp_path/'preparation')
        preview=authority.preview(store.view(),sources={'fixture.py':'a'*64},authorization='Fixture preparation only.',created_at=base.NOW)
        authority.apply(store,preview,expected_state_ref=store.head().as_dict(),all_specs=[s.skill_spec for s in loop.registry._skills.values()])
        original=transports[0].response
        def response(prompt):
            payload=original(prompt)
            if json.loads(prompt.split('\n<output_correction>',1)[0])['operation']=='design_method':
                return dict(payload,preparation_requirements=[])
            return payload
        monkeypatch.setattr(transports[0],'response',response)
        loop.resume(created_at=base.NOW,verify=False)
        loop.step(created_at=base.NOW,policy_model=policy)
        assert call['invocation_id'] in held_invocations(store.view())
        assert pending_turn(store.view()) is None
        assert store.view().reference('skill_invocations',call['invocation_id'])==old
        policy.transport.preferred_prefix='node-revision-'
        for _ in range(8):
            state=loop.step(created_at=base.NOW,policy_model=policy)
            requests=[(key,ref) for key,ref in store.view().references('revision_requests') if ref.object_schema==SCHEMA]
            if requests and store.view().reference('revision_outcomes',requests[0][0]):break
            assert state['status']=='running',state
        assert len(requests)==1
        assert store.view().reference('revision_outcomes',requests[0][0]) is not None,state
        assert store.view().reference('executions',call['invocation_id']) is None
        assert not subject.calls
        assert store.verify()['verdict']=='passed'


def test_revocation_blocks_already_prepared_preparation(monkeypatch):
    from edara.agent import preparation_resources
    value=spec();v=View(method([value['requirement']]))
    value['source_ref']=v.ref.as_dict()
    bound=ObjectRef('r','resource_record','edara.resource-record/v1','9'*64,10)
    value['resource_refs']={'resource_grants/image':bound.as_dict()}
    spec_ref=ObjectRef('r','research_artifact',value['schema_version'],artifact_sha256(value),1)
    original_read=v.read_object;original_ref=v.reference
    v.reference=lambda c,k:spec_ref if c=='research_artifacts' and k==spec_ref.sha256 else original_ref(c,k)
    v.read_object=lambda ref:value if ref==spec_ref else original_read(ref)
    monkeypatch.setattr(preparation_resources,'active_designs',lambda view:[(v.ref,{},v.method)])
    assert blockers(v,'preparation.generate',{'spec_sha256':spec_ref.sha256})[0]['reason']=='preparation_resource_changed'
    v.reference=lambda c,k:bound if (c,k)==('resource_grants','image') else spec_ref if c=='research_artifacts' and k==spec_ref.sha256 else original_ref(c,k)
    assert blockers(v,'preparation.generate',{'spec_sha256':spec_ref.sha256})==[]
    monkeypatch.setattr(preparation_resources,'active_designs',lambda view:[])
    assert blockers(v,'preparation.generate',{'spec_sha256':spec_ref.sha256})[0]['reason']=='preparation_source_superseded'


def test_linked_current_design_returns_to_author_without_forged_review(tmp_path,monkeypatch):
    import json
    import native_proposal_fixture as f
    from test_agent_native_proposal import advance_to
    from test_proposal_parts_v5_native import configure_owned,bind_owned
    from test_proposal_linked_drafts_native import revision_manifest,PATCHES
    from test_experiment_commitment import commitment
    from edara.agent.proposal_parts_v5 import decode_inputs
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY,DESIGN_REVISE_CAPABILITY,METHOD_DESIGN_CAPABILITY
    from edara.agent.preparation_skills import PreparationSkill
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.preparation_resources import active_designs
    from edara.agent.preparation_revision import CONSUMER
    configure_owned(monkeypatch)
    initialize=f.initialize_task
    def initialize_authorized(store,root):
        root['permission_ceiling']['external_execution']=True
        initialize(store,root)
    monkeypatch.setattr(f,'initialize_task',initialize_authorized)
    from edara.agent.runtime_registration import CODECS,VALIDATORS
    monkeypatch.setattr(f,'CODECS',tuple({(c.kind,c.schema):c for c in (*f.CODECS,*CODECS)}.values()))
    monkeypatch.setattr(f,'VALIDATORS',f.VALIDATORS | {k:v for k,v in VALIDATORS.items()
        if k.startswith('preparation') or k in {'resources','operator_commands','resume_implementation'}})
    with f.open_store(tmp_path/'run',create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        bind_owned(loop,transports,monkeypatch)
        generate=transports[0].response
        def response(prompt):
            body=json.loads(prompt.split('\n<output_correction>',1)[0])
            logical=decode_inputs(body.get('inputs',{}))
            part=logical.get('composition',{}).get('node_id')
            if part=='revision_manifest':return revision_manifest(logical['original_inputs']['issues'])
            if part in PATCHES:return PATCHES[part]
            result=generate(prompt)
            if body.get('operation')=='design_method' and authority.current(store.view()) is not None:
                result=dict(result,preparation_requirements=[])
            return result
        monkeypatch.setattr(transports[0],'response',response)
        policy.transport.decision_transform=lambda view,action,decision:(
            decision|{'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        transports[1].delegate.design_findings=[dict(rule_id='experiment_unidentifiable',evidence_ids=[],
            message='Make the intervention identifiable.')]
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY);loop.step(created_at=f.NOW,policy_model=policy)
        advance_to(loop,policy,DESIGN_REVISE_CAPABILITY);loop.step(created_at=f.NOW,policy_model=policy)
        linked=next(e for e in reversed(read_skill_executions(store.view())) if e['skill_invocation']['capability_id']==DESIGN_REVISE_CAPABILITY)
        current_method=linked['skill_result']['outputs']['revised_method_sha256']
        loop.pause(created_at=f.NOW)
        method_skill=loop.registry.resolve(METHOD_DESIGN_CAPABILITY)
        for cap in authority.CAPABILITIES:
            owner=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY) if cap.endswith('review') else method_skill
            loop.registry._skills[cap]=PreparationSkill(method_skill.workspace,cap,model=owner._model(),
                identity=owner._bound_model_identity,root=tmp_path/'preparation')
        preview=authority.preview(store.view(),sources={'fixture.py':'a'*64},authorization='Fixture preparation.',created_at=f.NOW)
        authority.apply(store,preview,expected_state_ref=store.head().as_dict(),all_specs=[s.skill_spec for s in loop.registry._skills.values()])
        assert current_method in {ref.sha256 for ref,_,_ in active_designs(store.view())}
        loop.resume(created_at=f.NOW,verify=False)
        policy.transport.preferred_prefix='node-revision-'
        for _ in range(12):
            state=loop.step(created_at=f.NOW,policy_model=policy)
            requests=[store.read_object(ref) for _,ref in store.view().references('revision_requests')
                if ref.object_schema=='edara.research-revision-request/v4'
                and store.read_object(ref)['target_ref']['sha256']==current_method]
            if requests and store.view().reference('revision_outcomes',requests[0]['request_id']):break
            assert state['status']=='running',state
        assert len(requests)==1,state
        request=requests[0]
        assert request['consumer']['schema_version']==CONSUMER
        assert request['consumer']['inputs']['candidate_sha256']==linked['skill_result']['outputs']['revised_candidate_sha256']
        outcome=store.view().get('revision_outcomes',request['request_id'])
        assert current_method in outcome['replacements'],state
        method=store.view().get('research_artifacts',outcome['replacements'][current_method])
        assert method['preparation_requirements']==[]
        assert store.verify()['verdict']=='passed'


def test_preparation_paid_segment_freeze_reopen_and_audit(tmp_path,monkeypatch,request):
    import json
    import api_research_fixture as base
    import native_proposal_fixture as native
    from edara.agent import preparation_delivery as delivery
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from budget_fixture import _policy
    initialize=base.initialize_task
    def funded_initialize(store,root):
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        params=dict(max_tokens=32768,temperature=0,json_mode=True,request_options={},response_format_json=True)
        config['roles']={name:dict(parameters=dict(params)) for name in ('proposer','scientific_reviewer')}
        policy=_policy(max_calls=1000,max_cost=20000000,max_tokens=100000000)
        policy['pricing']=[dict(base_url=auth['roles'][name]['base_url'],model=auth['roles'][name]['identity']['model_id'],
            response_model_aliases=[auth['roles'][name]['identity']['model_id']],
            input_microusd_per_million_tokens=100,output_microusd_per_million_tokens=200,
            source_checked_on='2026-10-07',source_url='https://fixture.invalid/prices') for name in auth['roles']]
        # Keep one row per actual endpoint/model identity.
        policy['pricing']=list({(p['base_url'],p['model']):p for p in policy['pricing']}.values())
        config['billing_policy']=policy
        config['campaign']=create_usd_campaign(tmp_path/'campaign',policy=policy,scope_limits_microusd={})
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',funded_initialize)
    obtain=native.ProposalTransport.obtain
    seen=[]
    def funding_before_dispatch(self,call_id):
        store=self.journal.store
        call=self.journal.record(call_id);ref=ObjectRef.parse(call['request_ref'])
        req=store.read_object(ref)
        if delivery.binding(store.view(),req) is not None:
            assert call['phase']=='prepared'
            delivery.ensure_paid_segment(store,ref)
            head=store.head()
            delivery.ensure_paid_segment(store,ref)
            assert store.head()==head
            segment=delivery.facts(store.view(),req)
            assert store.view().get(delivery.COLLECTION,segment['segment_id']) is not None
            seen.append((call_id,segment['segment_id']))
        return obtain(self,call_id)
    monkeypatch.setattr(native.ProposalTransport,'obtain',funding_before_dispatch)
    test_preparation_activation_and_method_contract_native(tmp_path,monkeypatch,request,'reference')
    assert len(seen)==3  # Invalid generation, targeted repair, independent review.
    assert len({segment for _,segment in seen})==1
    codecs=tuple({(c.kind,c.schema):c for c in (*base.CODECS,*native.CODECS)}.values())
    with base.AgentStateStoreV2.open(tmp_path/'run',codecs=codecs,validators=base.VALIDATORS,writable=True) as reopened:
        assert len(reopened.view().references(delivery.COLLECTION))==1
        assert reopened.verify()['verdict']=='passed'
        segment=reopened.view().get(delivery.COLLECTION,seen[0][1])
        req=reopened.read_object(ObjectRef.parse(reopened.view().get('model_calls',seen[-1][0])['request_ref']))
        bound=delivery.remaining_upper(reopened.view(),segment,req)
        assert bound<segment['cost_upper_microusd']
        # The originally admitted complete bound is never replaced by a restart.
        head=reopened.head();delivery.ensure_paid_segment(reopened,ObjectRef.parse(segment['request_ref']))
        assert reopened.head()==head
