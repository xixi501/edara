from copy import deepcopy
import pytest
from edara.agent.scientific_definition import (
    DEFINITION, diagnostics, validate_definition, schedule_summary, artifact_sha256)


def definition():
    return dict(schema_version=DEFINITION,input_sha256='a'*64,model_receipt_sha256='b'*64,
        research_question='Compare two fixed procedures on a defined finite population.',
        claim_kind='finite_description',allowed_claims=['Difference on the declared finite population'],
        analysis_unit='item',independent_samples=3,repetitions=1,controls=['A','B'],
        primary_comparison=dict(left='B',right='A',metric='loss',difference='left_minus_right',
            better='lower',threshold=0,hypothesis_relation='less_than',falsification_relation='greater_equal',unit='loss'),
        information_basis=dict(visible_information='Frozen item features',truth_relation='Known independent labels',
            identifiable_contrast='Paired finite-population loss difference',limitations='No population calibration claim'),
        parameters={'unit':dict(value='item',bindings=[dict(source='method',path='/unit'),
                                                    dict(source='hypothesis',path='/unit')])},
        aggregations=[],acceptance_basis=[],source_diagnostics=[],
        experiment_commitment=dict(schema_version='edara.experiment-commitment/v1',
            key_uncertainty='Finite difference',scope_reason='All three finite items',
            collection_cost_limit_microusd=100,collection_call_limit=6,analysis_review_reserve_microusd=100,
            continue_conditions=['Independent definition supported'],upgrade_conditions=['New population'],
            revise_conditions=['Unidentifiable contrast'],shelve_conditions=['No affordable informative design']))


def sources():
    return dict(method={'unit':'item','preparation_requirements':[]},hypothesis={'unit':'item'},goal={},evidence={})


def aggregation(statistic, **changes):
    return dict(id=statistic,statistic=statistic,observation_keys=['item/A/1','item/A/2'],
        missing_policy='paired_complete',max_valid=2,independent_robustness=statistic=='median',**changes)


def test_equivalence_uses_actual_observations():
    d=definition();d['aggregations']=[aggregation('mean'),aggregation('median')]
    assert [x['code'] for x in diagnostics(d,sources())]==['equivalent_robustness']
    for field,value in [('observation_keys',['different/1','different/2']),('missing_policy','different'),
                         ('max_valid',3),('statistic','log_odds_mean')]:
        changed=deepcopy(d);changed['aggregations'][1][field]=value
        assert diagnostics(changed,sources())==[]


def test_four_contradictions_are_diagnosed_without_rewriting():
    d=definition();s=sources()
    d['aggregations']=[aggregation('mean'),aggregation('median')]
    d['primary_comparison']['falsification_relation']='less_equal'
    s['method']['calls']=7;s['hypothesis']['calls']=9
    d['parameters']['calls']=dict(value=9,bindings=[dict(source='method',path='/calls')])
    s['hypothesis']['unit']='agent'
    original=deepcopy((d,s))
    found=diagnostics(d,s)
    assert len(found)==4
    assert {'hypothesis','method','analysis'} <= {i['owner'] for i in found}
    assert (d,s)==original


@pytest.mark.parametrize('basis',['producer_assertion','range_only','output_hash'])
def test_independent_acceptance_cannot_be_self_report(basis):
    d=definition();d['acceptance_basis']=[dict(requirement_id='truth',output='labels',basis=basis,
        reference='producer output',independence='claim only')]
    assert diagnostics(d,sources())[0]['code']=='independent_acceptance_missing'


def test_small_finite_study_is_not_rejected_by_sample_count():
    assert diagnostics(definition(),sources())==[]
    d=definition();d['allowed_claims']=['Exploratory population calibration']
    # The cheap checker does not award scientific approval based on a word.
    assert 'exploratory' not in str(diagnostics(d,sources())).lower()
    assert d['claim_kind']=='finite_description'


def test_source_changes_require_review():
    from edara.agent.scientific_definition import validate_review, REVIEW
    d=definition()
    review=dict(schema_version=REVIEW,input_sha256=d['input_sha256'],
        definition_sha256=artifact_sha256(d),model_receipt_sha256='c'*64,
        outcome='pass',issues=[],rationale='Finite question is identifiable.')
    validate_review(review)
    d['primary_comparison']['threshold']=0.1
    assert review['definition_sha256']!=artifact_sha256(d)


def test_no_inferred_call_count_before_complete_input():
    assert schedule_summary(None)==dict(observations=None,physical_requests=None,status='awaiting_complete_inputs')


def test_missing_parameter_binding_is_not_guessed():
    d=definition();d['parameters']['unit']['bindings'][0]['path']='/missing'
    with pytest.raises(Exception,match='does not resolve'):
        diagnostics(d,sources())


def test_review_cannot_pass_with_open_issues():
    from edara.agent.scientific_definition import validate_review, REVIEW
    d=definition();d['primary_comparison']['falsification_relation']='less_equal'
    with pytest.raises(Exception,match='issue-free'):
        validate_review(dict(schema_version=REVIEW,input_sha256='a'*64,definition_sha256='b'*64,
            model_receipt_sha256='c'*64,outcome='pass',issues=diagnostics(d,sources()),rationale='Passed'))


@pytest.mark.parametrize('mixed_budget,dialogue_enabled',[(False,False),(True,False),(False,True)],ids=['ordinary','mixed-budget','dialogue'])
def test_native_feasibility_revision_cycle(tmp_path,monkeypatch,request,mixed_budget,dialogue_enabled):
    import json
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from test_agent_native_proposal import advance_to
    from edara.agent.scientific_skills import ScientificSkill
    from edara.agent import scientific_authority as authority
    from edara.agent.stage_boundary import arm
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.campaign_budget import create_usd_campaign,CampaignLedger
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.contracts import canonical_json_bytes
    from budget_fixture import _policy
    binding=None
    initialize=base.initialize_task
    def with_budget(store,root):
        nonlocal binding
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        pricing=_policy(max_cost=20000000 if dialogue_enabled else 1000000,max_calls=1000,max_tokens=20000000)
        if dialogue_enabled:
            from edara.agent.model_budget_state import authorized_models
            from test_unified_capacity import profile_for_authorization
            auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
            proto=pricing['pricing'][0]
            proto.update(input_microusd_per_million_tokens=120000,output_microusd_per_million_tokens=400000)
            pricing['pricing']=[dict(proto,model=r['identity']['model_id'],
                response_model_aliases=[r['identity']['model_id']],base_url=r['base_url'])
                for r in authorized_models(auth).values()]
            config.update(billing_policy=pricing,model_capacity=profile_for_authorization(auth))
            config['roles']={'scientific_reviewer':{'parameters':dict(
                max_tokens=32768,temperature=0,response_format_json=True,request_options={})}}
        binding=create_usd_campaign(tmp_path/'campaign',policy=pricing,scope_limits_microusd={})
        if dialogue_enabled:
            import hashlib
            from edara.agent.campaign_pricing import amend_usd_quota_policy
            receipt=(tmp_path/'campaign'/'research.json').read_bytes()
            amend_usd_quota_policy(binding,expected_receipt_sha256=hashlib.sha256(receipt).hexdigest(),
                reason='Isolated prospective Review capacity fixture.')
        config['campaign']=binding
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',with_budget)
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,joint=True,full=True)
        request.addfinalizer(loop.research_context.close)
        ledger=CampaignLedger(binding,scope_id=store.run_id)
        request.addfinalizer(ledger.close)
        if dialogue_enabled:
            from types import SimpleNamespace
            transport=transports[1]
            def wire(messages,*,max_tokens,temperature,json_mode,request_options_override):
                return dict(model=transport.identity['model_id'],messages=messages,max_tokens=max_tokens,
                    temperature=temperature,**request_options_override)
            transport.client=SimpleNamespace(_build_payload=wire)
        # Fake model transports have no billing provider. Supply the real
        # isolated campaign authority; keep every readiness validator intact.
        policy.transport.ledger=ledger
        loop._boundary_budget_ledger=lambda:ledger
        advance_to(loop,policy,'proposal.method.design')
        loop.step(created_at=base.NOW,policy_model=policy)
        loop.pause(created_at=base.NOW)
        method=loop.registry.resolve('proposal.method.design')
        reviewer=loop.registry.resolve('proposal.design.review')
        for cap in authority.CAPABILITIES:
            owner=method if cap=='science.define' else reviewer
            loop.registry._skills[cap]=ScientificSkill(method.workspace,cap,
                model=owner._model(),identity=owner._bound_model_identity)
        required = install_preparation_fixture(loop, store, tmp_path, monkeypatch, base.NOW)
        authority.activate(store,expected=store.head(),authorization='Fixture scientific gate.',created_at=base.NOW)
        if dialogue_enabled:
            from edara.agent import scientific_dialogue as dialogue
            from edara.agent.scientific_dialogue_skills import DialogueSkill
            for cap in dialogue.CAPABILITIES:
                owner=method if cap=='science.respond' else reviewer
                loop.registry._skills[cap]=DialogueSkill(method.workspace,cap,model=owner._model(),identity=owner._bound_model_identity)
            dialogue.activate(store,expected=store.head(),authorization='Fixed finite-dialogue fixture.',created_at=base.NOW)

        ensure_implementation_binding(store,sources={'fixture.py':'a'*64},
            skill_specs=sorted([s.skill_spec for s in loop.registry._skills.values()],key=lambda s:s['capability_id']),created_at=base.NOW)
        original=transports[0].response
        authored=[]
        preflight_fault=[]
        format_failures=[]
        dialogue_responses=[]
        def author(prompt):
            body=json.loads(prompt.split('\n<output_correction>',1)[0])
            if body['operation']=='science.respond':
                dialogue_responses.append(True)
                return dict(responses=[dict(issue_id=i['issue_id'],action='revise' if len(dialogue_responses)==2 else 'clarify',
                    reason='Please locate the contrast, then let the responsible author revise it.',
                    citations=[dict(source='method',path='/formalism')]) for i in body['issues']])
            if body['operation']=='science.define':
                d=definition()
                d['acceptance_basis']=[dict(requirement_id=required['requirement_id'],output='values.json',
                    basis='independent_reference',reference='Fixed [1,2,3] fixture predates the generator',
                    independence='The harness compares all values to its frozen test reference.')]
                d['parameters']={'mechanism':dict(value=body['sources']['method']['mechanism'],
                    bindings=[dict(source='method',path='/mechanism')])}
                if 'science.define' not in format_failures:
                    format_failures.append('science.define')
                    d['primary_comparison']['threshold']=None
                return {k:v for k,v in d.items() if k not in {
                    'schema_version','input_sha256','model_receipt_sha256','experiment_commitment'}}
            if body['operation']=='preparation.generate':
                return dict(files={'prepare.py':"from pathlib import Path\nPath('/outputs/values.json').write_text('[1,2,3]')\n"})
            result=original(prompt)
            if body['operation']=='proposal.composition.execution':
                result=dict(result,preparation_requirements=[])
            if body['operation']=='proposal.composition.protocol' and not preflight_fault:
                preflight_fault.append(True)
                result=deepcopy(result)
                result['protocol']['prompt_template']='Judge this item using {undefined_parameter}.'
            if body['operation']=='design_method':
                authored.append(True)
                result=dict(result,preparation_requirements=[required],formalism=result['formalism']+f' Author revision {len(authored)} clarifies the finite contrast.')
            return result
        monkeypatch.setattr(transports[0],'response',author)
        review_original=transports[1].response
        reviews=[]
        whole_review_phases=[]
        def review(prompt):
            body=json.loads(prompt.split('\n<output_correction>',1)[0])
            if body['operation'] in {'science.clarify','science.adjudicate'}:
                terminal=body['operation']=='science.adjudicate'
                return dict(outcome='accept_limited' if terminal else 'continue',issues=[],
                    rationale='The source-bound finite contrast is identifiable; the exact allowed claims exclude population inference.',
                    answers=[dict(issue_id=i['issue_id'],answer='The formalism field supplies the finite comparison.',
                        citations=[dict(source='method',path='/formalism')],minimum_resolution='Keep the explicit finite claim scope.') for i in body['issues']],
                    limitations=[dict(issue_id=body['issues'][0]['issue_id'],statement='No population-level inference.',
                        citations=[dict(source='method',path='/formalism')])],
                    allowed_claims=body['definition']['allowed_claims'],no_progress=len(dialogue_responses)>=3)
            if body['operation']=='science.review':
                if 'science.review' not in format_failures:
                    format_failures.append('science.review')
                    return dict(outcome='pass',issues=[],rationale=None)
                reviews.append(True)
                issues=([dict(code='contrast_unclear',owner='method',source='method',path='/formalism',
                    message='Clarify the finite contrast without changing the original question.')] if len(reviews)==1 or dialogue_enabled else [])
                if issues and mixed_budget:
                    issues.append(dict(code='allocation_constraint',owner='budget',source='method',path='/formalism',
                        message='Revise within the existing allocation; collection remains blocked until re-evaluated.'))
                return dict(outcome='scientific_revision' if issues else 'pass',issues=issues,
                    rationale='The fixed finite comparison requires the cited clarification.' if issues else
                        'The revised fixed finite comparison is identifiable; no population inference is claimed.')
            if body['operation']=='preparation.review':
                return dict(approved=True,issues=[])
            if dialogue_enabled and body['operation']=='proposal.review.staged':
                from test_staged_review import unit,final
                from edara.agent import proposal_final_adjudication as adjudication
                packet=body['inputs'];frozen=packet['materials']
                phase=packet['review_composition']['node_id']
                assert body['output_contract_version']==adjudication.CONTRACT
                whole_review_phases.append(phase)
                dispositions=[dict(finding_id=r['finding_id'],status='resolved',issue_indexes=[],
                    source_ids=r['source_ids'],reason='The explicit finite fixture and revised formalism resolve this source-bound concern.')
                    for r in packet['previous_findings']]
                if phase=='final':
                    transports[1].delegate.design_calls+=1
                    value=final(packet['question_reviews'])
                    value.update(finding_dispositions=dispositions,limitation_dispositions=[],comment_dispositions=[],
                        final_limitations=[dict(finding_id=None,statement='The finite fixture supports no population inference.',
                            source_refs=['/experiment/inconclusive_interpretation'],
                            allowed_claims=frozen['scientific_definitions'][0]['definition']['allowed_claims'])])
                    early=packet['scientific_dialogue']['early_adjudications']
                    assert early and early[0]['original_sources']['goal']
                    assert early[0]['definition'] and early[0]['initial_review'] and early[0]['exchanges']
                    return value
                value=unit(frozen,packet['questions'][0])
                value.update(finding_dispositions=dispositions,limitations=[],comments=[])
                return value
            return review_original(prompt)
        monkeypatch.setattr(transports[1],'response',review)
        original_decision=policy.transport.decision_transform
        def decision(view,action,value):
            value=original_decision(view,action,value)
            if value['schema_version']=='edara.agent-skill-selection/v1':
                from edara.agent.policy import _DECISION_ACTION_TYPE
                value=dict(value);value.pop('capability_id')
                value.update(schema_version='edara.agent-policy-decision/v3',selected_action_id=action['action_id'],
                    decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']))
            if value.get('experiment_commitment'):
                value['experiment_commitment']['collection_cost_limit_microusd']=10000
            return value
        policy.transport.decision_transform=decision
        arm(store,created_at=base.NOW)
        loop.resume(created_at=base.NOW,verify=False)
        status=loop.run(clock=lambda:base.NOW,policy_model=policy)
        assert status['status']=='paused' and status['reason_code']=='stage_boundary_reached',status
        assert status['stage_boundary']['state']=='awaiting_release'
        assert status['stage_boundary']['readiness']['ready']
        assert status['stage_boundary']['readiness']['budget_snapshot_ref'] is not None
        assert len(reviews)==2 and len(authored)==2
        assert len(preflight_fault)==1
        assert transports[1].delegate.design_calls==1
        assert not subject.calls
        revision_schema='edara.research-revision-request/v8' if dialogue_enabled else 'edara.research-revision-request/v6'
        assert any(r.object_schema==revision_schema for _,r in store.view().references('revision_requests'))
        if dialogue_enabled:
            from edara.agent import review_cycle
            from edara.agent.proposal_final_adjudication import SCHEMA as final_schema
            assert whole_review_phases.count('final')==1
            assert len(whole_review_phases)==len(set(whole_review_phases))
            assert review_cycle.current(store.view())['schema_version']==review_cycle.DIALOGUE_SCHEMA
            final_dossiers=[store.view().read_object(ref) for _,ref in store.view().references('research_artifacts')
                if ref.object_schema==final_schema]
            assert len(final_dossiers)==1 and final_dossiers[0]['final_response']['final_limitations']
            final_requests=[store.view().read_object(ref)['operation_id'] for _,ref in store.view().references('model_requests')
                if ':model:scientific_reviewer:cycle:final:' in store.view().read_object(ref)['operation_id']]
            assert len(final_requests)==1
            records=dialogue.history(store.view())
            assert len(dialogue_responses)==3
            terminals=[r for _,r,_,_ in records if r['capability']=='science.adjudicate']
            assert len(terminals)==1 and terminals[0]['payload']['outcome']=='accept_limited'
            sent=[store.view().read_object(ref)['messages'][0]['content'] for _,ref in store.view().references('model_requests')]
            contexts=[text for text in sent if 'scientific_revision_context' in text]
            assert contexts and any('formalism' in text and 'hypothesis' in text for text in contexts)
        if mixed_budget:
            mixed=[store.view().read_object(r) for _,r in store.view().references('revision_requests')
                   if r.object_schema=='edara.research-revision-request/v7']
            assert len(mixed)==1 and 'allocation_constraint' in mixed[0]['instructions']
        history=read_skill_executions(store.view())
        assert any(e['skill_invocation']['capability_id']=='proposal.design.review' for e in history)
        assert any(e['skill_invocation']['capability_id']=='preparation.verify'
            and e['skill_result']['outputs']['passed'] for e in history)
        from edara.agent.output_feedback import same_failure_count
        failures=[store.view().read_object(ref) for _,ref in store.view().references('output_feedback')
                  if store.view().read_object(ref)['capability_id'] in authority.CAPABILITIES]
        assert {f['capability_id'] for f in failures}==set(authority.CAPABILITIES)
        for failure in failures:
            assert same_failure_count(store.view(),failure)==1
            repairs=[e for e in history if (store.view().get('repair_requests',
                e['skill_invocation']['plan_node_id']) or {}).get('feedback_id')==failure['feedback_id']]
            assert len(repairs)==1 and repairs[0]['skill_result']['status']=='completed'
            original=store.view().read_object(ObjectRef.parse(failure['prepared_ref']))['invocation']
            assert repairs[0]['skill_invocation']['inputs']==original['inputs']
        assert store.verify()['verdict']=='passed'



def install_preparation_fixture(loop,store,tmp_path,monkeypatch,now):
    from edara.agent import preparation_authority as prep, resources,operator_commands as commands,resource_probe
    from edara.agent.preparation_skills import PreparationSkill
    from edara.agent.container_execution import DockerExperimentExecutor
    from test_preparation_execution import spec
    from test_container_execution import Docker
    from pathlib import Path
    import json,subprocess
    required=deepcopy(spec()['requirement'])
    method=loop.registry.resolve('proposal.method.design');review=loop.registry.resolve('proposal.design.review')
    for cap in prep.CAPABILITIES:
        owner=review if cap.endswith('review') else method
        loop.registry._skills[cap]=PreparationSkill(method.workspace,cap,
            model=owner._model(),identity=owner._bound_model_identity,root=tmp_path/'preparation')
    preview=prep.preview(store.view(),sources={'fixture.py':'a'*64},
        authorization='Fixed offline test preparation, no collection.',created_at=now)
    prep.apply(store,preview,expected_state_ref=store.head().as_dict(),
        all_specs=[s.skill_spec for s in loop.registry._skills.values()])
    image=required['environment']['image']
    declaration=dict(resource_id='image',kind='environment',description='Fixed test image',
        locator=image,identity=image,available='declared')
    assert commands.consume_one(store,commands.command(store.view(),'resource.import',
        dict(schema_version=resources.PROFILE,resources=[declaration])))['status']=='applied'
    ref=store.view().reference('resources','image')
    grant=dict(resource_id='image',declaration_sha256=ref.sha256,actions=['read','execute','expose_to_models'],
        stages=['design'],max_bytes=1048576,max_cost_microusd=0,allowed_hosts=[],revoked=False)
    assert commands.consume_one(store,commands.command(store.view(),'resource.grant',grant,
        expected_refs={'resources/image':ref.sha256}))['status']=='applied'
    def probe(view,rid,*,checked_at):
        return dict(resource_id=rid,declaration_sha256=ref.sha256,verified=True,
                    checks=dict(image_id=image,identity_matches=True),checked_at=checked_at)
    monkeypatch.setattr(resource_probe,'probe',probe)
    assert commands.consume_one(store,commands.command(store.view(),'resource.probe',dict(resource_id='image'),
        expected_refs={'resources/image':ref.sha256}))['status']=='applied'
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
            (docker.outputs/'values.json').write_text('[1,2,3]',encoding='utf8')
        return result
    executor=DockerExperimentExecutor(executable=Path('docker'),context='fixture',image=image,cpus=1,
        memory_bytes=1024**3,pids_limit=64,timeout_seconds=10,run_command=run)
    for cap in prep.CAPABILITIES:loop.registry._skills[cap].executor=executor
    return required


@pytest.mark.parametrize('status',['missing','rejected','stale','passed'])
def test_current_review_required_for_paid_preparation(monkeypatch,status):
    from types import SimpleNamespace
    from edara.agent import scientific_feasibility as gate, preparation_planning as prep
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.preparation_planning import PreparationBlocked
    material=sources()
    material['method']['schema_version']='edara.method-design/v3'
    refs={k:ObjectRef('fake','research_artifact','fake/v1',artifact_sha256(v),1)
          for k,v in material.items()}
    source_refs={k:r.as_dict() for k,r in refs.items()}
    d=definition()
    found={'science.define':(d,{}, {})}
    if status!='missing':
        review=dict(definition_sha256=artifact_sha256(d) if status!='stale' else 'f'*64,
            input_sha256=d['input_sha256'],issues=[] if status!='rejected' else [
                dict(code='unsupported_claim',owner='method',source='method',path='/unit',message='No support')])
        found['science.review']=(review,{}, {})
    call=dict(invocation_id='fake-invocation',capability_id='preparation.generate',
              inputs=dict(spec_sha256='e'*64))
    call_ref=ObjectRef('fake','prepared','fake/v1','d'*64,1)
    def read(ref):
        if ref==call_ref:return dict(invocation=call)
        return next(v for k,v in material.items() if refs[k].sha256==ref.sha256)
    view=SimpleNamespace(read_object=read,get=lambda *a:None,
                         references=lambda collection:[('fake-invocation',call_ref)] if collection=='skill_invocations' else [])
    monkeypatch.setattr(gate,'enabled',lambda view:True)
    monkeypatch.setattr(gate,'records',lambda *a:found)
    monkeypatch.setattr(gate,'sources_for',lambda *a:source_refs)
    monkeypatch.setattr(prep,'artifact',lambda *a:(None,dict(source_ref=refs['method'].as_dict())))
    monkeypatch.setattr(prep,'current',lambda view:None)
    from edara.agent import scientific_authority, scientific_admission, preparation_holds
    monkeypatch.setattr(scientific_authority,'enabled',lambda view:True)
    monkeypatch.setattr(scientific_admission,'admit_request',lambda *a:None)
    monkeypatch.setattr(preparation_holds,'held_invocations',lambda view:set())
    assert bool(gate.blockers(view,'preparation.generate',call['inputs']))==(status!='passed')
    if status!='passed':
        with pytest.raises(PreparationBlocked):
            prep.admit_model_request(view,dict(operation_id='fake-invocation:model:proposer:0'))
    else:
        prep.admit_model_request(view,dict(operation_id='fake-invocation:model:proposer:0'))


def test_hypothesis_revision_returns_to_real_author(monkeypatch):
    from edara.agent.scientific_revision import author_target
    from edara.agent import research_history
    sources=dict(hypothesis=dict(sha256='selected'),method=dict(sha256='current-method'))
    monkeypatch.setattr(research_history,'execution_provenance',lambda view:[
        dict(execution_status='completed',capability_id='proposal.hypothesis.select',
             output_bindings=dict(selected_candidate_sha256='selected'),
             input_versions=dict(candidate_sha256=['original-author-candidate']))])
    assert author_target(None,sources,'hypothesis')=='original-author-candidate'
    assert author_target(None,sources,'method')=='current-method'


def test_diagnostic_must_name_existing_field():
    from edara.agent.scientific_definition import check_issue_paths
    d=definition()
    issue=dict(code='bad',owner='method',source='method',path='/invented',message='No such field')
    with pytest.raises(Exception,match='does not resolve'):
        check_issue_paths([issue],sources())


def test_proposal_guard_does_not_bind_an_evidence_invocation():
    from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
    from types import SimpleNamespace
    coordinator=object.__new__(ProposalDesignCoordinator)
    assert not coordinator.scientific_rejection_exhausted(SimpleNamespace(),dict(capability_id='evidence.statement.extract'))


def test_preflight_field_repair_reuses_unaffected_scientific_fields():
    from test_proposal_parts_v5 import owned_fixture
    _,experiment,model,port,args=owned_fixture()
    original=deepcopy(port.design_experiment_parts(**args).payload)
    previous_calls=len(model.requests)
    model.scientific_repair=lambda:dict(source_ref=dict(sha256='a'*64),
        experiment=original,diagnostics=[dict(code='unresolved',path='/analysis_plan',owner='analysis')],
        fields=['analysis_plan','measurements'])
    model.experiment['analysis_plan']['question']='Clarified fixed finite comparison.'
    result=port.design_experiment_parts(**args)
    assert len(model.requests)==previous_calls+1
    assert model.requests[-1]['operation']=='proposal.composition.analysis'
    assert result.payload['analysis_plan']['question']=='Clarified fixed finite comparison.'
    for key in ('subject_api','procedures','assets','seeds','repetitions','claim'):
        assert result.payload[key]==original[key]


def test_schedule_summary_counts_shared_observations_once():
    from test_subject_schedule import scheduled_plan
    from edara.agent.subject_api import validate_collection_plan
    plan=validate_collection_plan(scheduled_plan())
    assert schedule_summary(plan)==dict(observations=8,physical_requests=6,status='exact')


def test_feasibility_input_distinguishes_allocation_from_calls():
    from edara.agent.scientific_skills import messages
    import json
    d=definition()
    body=json.loads(messages('science.define',dict(experiment_commitment=d['experiment_commitment']),sources())['prompt'])
    assert body['call_schedule']['authorized_call_limit']==6
    assert body['call_schedule']['physical_requests'] is None


def test_metric_preference_does_not_determine_hypothesis_direction():
    d=definition()
    d['primary_comparison'].update(hypothesis_relation='greater_than',falsification_relation='less_equal')
    assert diagnostics(d,sources())==[]


@pytest.mark.parametrize('outcome,owner',[
    ('missing_evidence','evidence'),('missing_capability','engineering'),('budget_insufficient','budget')])
def test_review_outcome_requires_its_actual_resolution_route(outcome,owner):
    from edara.agent.scientific_definition import REVIEW,validate_review
    value=dict(schema_version=REVIEW,input_sha256='a'*64,definition_sha256='b'*64,
        model_receipt_sha256='c'*64,outcome=outcome,rationale='The cited requirement is absent.',
        issues=[dict(code='missing',owner='method',source='method',path='/',message='A requirement is absent.')])
    with pytest.raises(Exception,match='responsible'):
        validate_review(value)
    value['issues'][0]['owner']=owner
    assert validate_review(value)==value


def test_review_candidate_can_check_method_only_ancestor(monkeypatch):
    from edara.agent import scientific_feasibility as gate,preparation_planning as prep,scientific_preflight
    monkeypatch.setattr(gate,'enabled',lambda view:True)
    monkeypatch.setattr(prep,'methods',lambda *args:[('method-ref',dict(schema_version='edara.method-design/v3'))])
    monkeypatch.setattr(gate,'sources_for',lambda *args:{})
    monkeypatch.setattr(gate,'issues_for',lambda *args:[])
    def absent(*args):
        raise AssertionError('Method ancestor is not a complete experiment.')
    monkeypatch.setattr(scientific_preflight,'report',absent)
    assert gate.blockers(None,'proposal.design.review',dict(method_sha256='a'*64))==[]


@pytest.mark.parametrize('capability',['science.define','science.review'])
def test_scientific_output_repair_precedes_preparation(monkeypatch,capability):
    from types import SimpleNamespace
    from edara.agent import scientific_feasibility as scientific, output_feedback
    from edara.agent.proposal_kernel import ProposalAgentKernel
    from edara.agent.discovery_planning import selected_node
    import json
    node=dict(node_id='node-repair-fixture',capability_id=capability,dependencies=['method'],state='pending')
    option=dict(action_type='propose_plan_delta',capability_id=capability,plan_node_id=node['node_id'],
        description='Repair saved field failure.\n<node>\n'+json.dumps(node)
            +'\n</node>\n<materials>\n'+json.dumps(['repair:feedback-fixture'])+'\n</materials>')
    from edara.agent.contracts import PLAN_GRAPH_SCHEMA
    plan=dict(schema_version=PLAN_GRAPH_SCHEMA,plan_id='plan-fixture',revision=1,
        authority='agent',previous_plan=None,created_at='2026-01-01T00:00:00Z',nodes=[
        dict(node_id='method',capability_id='proposal.method.design',dependencies=[],state='verified',
            compatibility_stage_hint=None,legacy_step_id=None)])
    context=SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(get=lambda *args:None)),plan=plan)
    monkeypatch.setattr(scientific,'enabled',lambda view:True)
    monkeypatch.setattr(scientific,'candidates',lambda ctx:[])
    monkeypatch.setattr(output_feedback,'repair_choices',lambda ctx:[option])
    kernel=ProposalAgentKernel.__new__(ProposalAgentKernel)
    kernel.context=context
    monkeypatch.setattr(kernel,'prepare_context_management_turn',lambda plan:None)
    monkeypatch.setattr('edara.agent.direction_feedback.prepare_direction_turn',lambda *args:None)
    def preparation_must_not_win(*args):
        pytest.fail('Preparation masked a legal scientific field repair.')
    monkeypatch.setattr('edara.agent.preparation_selection.prepare_turn',preparation_must_not_win)
    turn=kernel.prepare_turn(plan=plan)
    action=next(a for a in turn.legal_actions if a['capability_id']==capability)
    assert 'experiment_commitment_schema' not in action
    assert turn.materials[0]['binding']['material_ids']==['repair:feedback-fixture']
    assert selected_node(option)==node


def test_scientific_repair_lists_all_source_defects_without_rewriting():
    import json
    from edara.agent.output_feedback import corrected_output_prompt
    from edara.agent.scientific_skills import DEFINITION_CONTRACT
    previous={k:v for k,v in definition().items() if k in DEFINITION_CONTRACT}
    previous.pop('repetitions')
    previous['research_intent']={'question':'Repair guidance accidentally returned.'}
    previous['parameters']={
        'K':dict(value=2,bindings=[dict(source='method',path='/method/formalism/K'),
                                  dict(source='method',path='/formalism/K')]),
        'later':dict(value=2,bindings=[dict(source='experiment',path='/protocol/K')])}
    previous['source_diagnostics']=[
        dict(code='missing',owner='hypothesis',source='hypothesis',path='/hypothesis/unit',message='Missing definition.'),
        dict(code='absent',owner='analysis',source='experiment',path='/protocol',message='Absent experiment.'),
        dict(code='whole',owner='method',source='method',path='/',message='Whole-source scientific defect.')]
    source=sources();source['method']['formalism']='K = 2 is prose, not a JSON object.'
    feedback=dict(feedback_id='f',errors={'response':'scientific author output: fields differ.'},
                  field=None,capability_id='science.define')
    before=deepcopy((previous,source,feedback))
    prompt=json.dumps(dict(operation='science.define',sources=source,output_contract=DEFINITION_CONTRACT))
    enriched=corrected_output_prompt(prompt,feedback,dict(research_intent={}), 'proposer',previous=previous)
    correction=json.loads(enriched.split('<output_correction>')[1].split('</output_correction>')[0])
    errors=correction['scientific_output_diagnostics']['errors']
    assert len(errors)==5
    assert 'repetitions' in errors[0]['message'] and 'research_intent' in errors[0]['message']
    assert [e['path'] for e in errors[1:]]==[
        'parameters.K.bindings[0]','parameters.K.bindings[1]',
        'source_diagnostics[0]','source_diagnostics[1]']
    assert correction['scientific_output_diagnostics']['source_field_types']['method']['formalism']=='str'
    assert correction['previous_output']==previous
    assert (previous,source,feedback)==before and correction['errors']==feedback['errors']
    assert enriched.split('\n<output_correction>')[0]==prompt


def test_scientific_output_diagnostics_do_not_replace_acceptance():
    from edara.agent.scientific_definition import output_diagnostics
    from edara.agent.scientific_skills import DEFINITION_CONTRACT
    from edara.agent.store_v2 import StateStoreError
    d=definition();d['primary_comparison']['threshold']=None
    payload={k:v for k,v in d.items() if k in DEFINITION_CONTRACT}
    assert output_diagnostics(payload,sources())['errors']==[]
    with pytest.raises(StateStoreError,match='explicitly authored'):
        validate_definition(d)
