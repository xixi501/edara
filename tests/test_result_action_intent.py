import pytest
from edara.agent.result_action_intent import SCHEMA, validate, resolved_action
from edara.errors import ArtifactValidationError
from test_w08_research_cycle import _cycle_action, _policy_view_for_action


def test_policy_result_intent_is_separate_from_fixed_menu_and_legacy():
    from edara.agent.policy import validate_policy_decision_v2, POLICY_DECISION_V2_SCHEMA
    from edara.agent.research_autonomy import default_research_plan_intent
    node=dict(node_id='node-result-cycle',capability_id='proposal.design.review',dependencies=[],state='pending')
    action=_cycle_action(cycle_action='revise_proposal',next_objective='Menu placeholder.',
        completion_conditions=['Menu placeholder.'])
    import json
    action['description'] += '\n<node>\n'+json.dumps(node)+'\n</node>'
    action['result_action_intent_schema']=SCHEMA
    intent=dict(schema_version=SCHEMA,objective='Resolve the measured discrepancy.',rationale='The reviewed estimate differs.',
        completion_conditions=['A revised method identifies the discrepancy and passes joint review.'])
    view=_policy_view_for_action(action)
    decision=dict(schema_version=POLICY_DECISION_V2_SCHEMA,selected_action_id=action['action_id'],
        decision_type='plan_delta',reason_code='valid_followup',add_nodes=[node],
        research_intent=default_research_plan_intent(),result_action_intent=intent)
    result=validate_policy_decision_v2(decision,view=view)
    assert result['result_action_intent']==intent
    actual=resolved_action(action,result)
    assert actual['next_objective']==intent['objective'] and action['next_objective']=='Menu placeholder.'
    legacy={k:v for k,v in action.items() if k!='result_action_intent_schema'}
    assert resolved_action(legacy,None)==legacy
    with pytest.raises(ArtifactValidationError,match='intent fields'):
        validate_policy_decision_v2({k:v for k,v in decision.items() if k!='result_action_intent'},view=view)
    with pytest.raises(ArtifactValidationError,match='completion'):
        validate(dict(intent,completion_conditions=[]))


@pytest.mark.parametrize('followup_action',['expand_experiment','revise_proposal','supplement_new_evidence','supplement_duplicates'])
def test_native_result_expands_design_and_independent_review_consumes_intent(tmp_path,monkeypatch,followup_action):
    import json
    from copy import deepcopy
    import api_research_fixture as f
    import native_proposal_fixture as native
    from test_agent_proposal_composition_native import bind_parts
    from test_experiment_commitment import commitment
    from edara.agent.proposal_skills import MinimumExperimentDesignSkill,EXPERIMENT_DESIGN_CAPABILITY,DESIGN_REVIEW_CAPABILITY
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.execution_state import read_skill_executions
    original=f.initialize_task
    def initialize(store,root):
        auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['proposer'].update(request_input_token_bound=120000,request_output_token_bound=131072,
            max_input_tokens=20000000,max_output_tokens=2400000,max_calls=576,
            model_context_window=1048576,output_reserve=131072,safety_margin=512)
        root['budget_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(auth)).as_dict()
        spec=MinimumExperimentDesignSkill(None,native.p.FakeProposer(),composite='v2').skill_spec
        root['skill_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes([spec])).as_dict()
        original(store,root)
    monkeypatch.setattr(f,'initialize_task',initialize)
    compiler,_=f.fake_compiler(monkeypatch,tmp_path)
    intent=dict(schema_version=SCHEMA,objective='Check a second bounded case after the first descriptive result.',
        rationale='A single case cannot distinguish a shared response default from sensitivity to the input.',
        completion_conditions=['A second reviewed design adds a distinct case and retains the original limits.'])
    with f.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=f.setup(store,compiler,topic='concentration')
        try:
            # The offline port enforces its fixed allocation; CampaignLedger has separate reservation tests.
            def bind_request(request_id, request_sha256, *, experiment_commitment):
                from edara.agent.experiment_commitment import validate_commitment
                allocation=validate_commitment(experiment_commitment['commitment'])
                assert len(subject.calls)<allocation['collection_call_limit']
                assert len(subject.calls)+1<=allocation['collection_cost_limit_microusd']
            monkeypatch.setattr(subject,'bind_request',bind_request,raising=False)
            loop.initialize_direction(created_at=f.NOW)
            parts=bind_parts(loop,transports,monkeypatch,version='v2')
            from edara.agent.task_state import read_task_root
            from edara.agent.subject_api import subject_api_ports
            config=json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
            loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY).subject_api_catalog=tuple(
                dict(port=name,identity=s['identity'],limits=s['limits']) for name,s in subject_api_ports(config['subject_api']))
            experiment=transports[0].delegate.design_experiment()[0]
            experiment.setdefault('upgrade_conditions',['Upgrade if further precision is required.'])
            parts.experiment=deepcopy(experiment)
            def adapt(node,request,payload):
                if node=='protocol':
                    protocol=payload['protocol']
                    protocol.update(schema_version='edara.subject-api-experiment/v2',response_fields=['concentration'])
                    for row in protocol['conditions']:
                        row.pop('instruction')
                        row.update(agent_ids=[a['agent_id'] for a in protocol['agents']],protocol=protocol['protocol'],rounds=protocol['rounds'])
            parts.fault=adapt
            previous=policy.transport.choose_action
            expansions=[]
            def choose(view,default):
                returned_expand=followup_action=='supplement_duplicates' and len(expansions)==1
                desired=('expand_experiment' if returned_expand else 'supplement_evidence'
                    if followup_action.startswith('supplement_') else followup_action)
                expand=next((a for a in view['legal_actions'] if a.get('cycle_action')==desired),None)
                if expand is not None and (not expansions or returned_expand):
                    expansions.append(expand)
                    if desired=='expand_experiment':
                        parts.experiment['subject_api']['items'].append(dict(item_id='second',
                            prompt='Estimate concentration at another declared calibration input.',ground_truth={'concentration':.5}))
                    elif followup_action=='revise_proposal':
                        parts.experiment['analysis_plan']['question']='Report the descriptive range under the reviewed limitation.'
                    elif followup_action=='supplement_new_evidence':
                        search=loop.registry.resolve('literature.search').search_port
                        original_search=search.search
                        def novel(provider,query):
                            rows=deepcopy(original_search(provider,query))
                            for row in rows:
                                row['title']='Additional independent source: '+row['title']
                                for key in ('doi','arxiv_id','openalex_id'):
                                    if row.get(key):
                                        row[key]=row[key].replace('10.1000','10.2000').replace('2501.','2601.').replace('W','W2')
                            return rows
                        monkeypatch.setattr(search,'search',novel)
                    return expand
                return previous(view,default) if previous else default
            policy.transport.choose_action=choose
            def decision(view,action,value):
                if action.get('experiment_commitment_schema'):
                    value=dict(value,experiment_commitment=commitment(collection_call_limit=50,collection_cost_limit_microusd=100000,analysis_review_reserve_microusd=10000))
                if action.get('result_action_intent_schema'):
                    value=dict(value,result_action_intent=intent)
                if action.get('evidence_need_schema'):
                    from test_policy_evidence_need import need
                    value=dict(value,evidence_need=need(action['need_fields'][0]))
                return value
            policy.transport.decision_transform=decision
            reviewed=[]
            proposer_requests=[]
            old_propose=transports[0].response
            def propose(prompt):
                proposer_requests.append(json.loads(prompt))
                return old_propose(prompt)
            monkeypatch.setattr(transports[0],'response',propose)
            response=transports[1].response
            def review(prompt):
                value=json.loads(prompt)
                if value.get('operation')=='review_design':
                    reviewed.append(value)
                    feedback=value['inputs'].get('research_feedback',{})
                    if followup_action=='revise_proposal' and 'followup_intent' in feedback:
                        transports[1].delegate.design_findings=[dict(rule_id='experiment_unidentifiable',evidence_ids=[],
                            message='State the revised descriptive analysis question explicitly.')]
                    else:
                        transports[1].delegate.design_findings=[]
                return response(prompt)
            monkeypatch.setattr(transports[1],'response',review)
            old_fault=parts.fault
            def revision_parts(node,request,payload):
                if node=='revision_manifest':
                    payload.update(changed_fields=dict(hypothesis=[],method=[],experiment=['analysis_plan','measurements']),
                        responses=[dict(issue_id=i['issue_id'],response='Clarified the bounded analysis question.')
                            for i in request['inputs']['original_inputs']['issues']],reason='Address the reviewed uncertainty.')
                elif old_fault:
                    old_fault(node,request,payload)
            parts.manifest={}
            parts.fault=revision_parts
            expands=followup_action in {'expand_experiment','supplement_duplicates'}
            expected_designs=2 if expands else 1
            expected_reviews=2 if expands else 3
            for _ in range(240):
                loop.step(created_at=f.NOW,policy_model=policy)
                assert loop.status()['status']=='running',loop.status()
                completed=read_skill_executions(store.view())
                if followup_action=='supplement_new_evidence':
                    composed=[e for e in completed if e['skill_invocation']['capability_id']=='proposal.hypothesis.compose']
                    if len(composed)==2:
                        from edara.agent.policy_evidence_need import feedback
                        from edara.agent.plan_state import read_plan
                        from edara.agent.api_analysis import REVIEW_SCHEMA
                        returned=feedback(store.view())
                        assert len(returned)==1 and returned[0]['result']['evidence_refs']
                        assert returned[0]['requested_material']['schema_version']==REVIEW_SCHEMA
                        assert any(r.get('evidence_feedback')==returned for r in proposer_requests)
                        nodes={n['node_id']:n for n in read_plan(store.view())['nodes']}
                        old_result=next(e for e in completed if e['skill_invocation']['capability_id']=='analysis.result.review')
                        assert nodes[old_result['skill_invocation']['plan_node_id']]['state']=='invalidated'
                        assert len(subject.calls)==2
                        assert store.verify()['verdict']=='passed'
                        return
                    continue
                designs=[e for e in completed if e['skill_invocation']['capability_id']==EXPERIMENT_DESIGN_CAPABILITY]
                reviews=[e for e in completed if e['skill_invocation']['capability_id']==DESIGN_REVIEW_CAPABILITY]
                if len(designs)==expected_designs and len(reviews)==expected_reviews:
                    break
            assert len(designs)==expected_designs and len(reviews)==expected_reviews
            assert len(expansions)==(2 if followup_action=='supplement_duplicates' else 1)
            if followup_action=='supplement_duplicates':
                from edara.agent.policy_evidence_need import feedback
                from edara.agent.plan_state import read_plan
                returned=feedback(store.view())
                assert len(returned)==1 and not returned[0]['result']['evidence_refs']
                request=returned[0]['request']
                turn=store.view().get('turn_decisions',request['budget_scope']['turn_id'])
                assert request['source_state_ref']!=turn['source_state_ref']
                old_result=next(e for e in completed if e['skill_invocation']['capability_id']=='analysis.result.review')
                nodes={n['node_id']:n for n in read_plan(store.view())['nodes']}
                assert nodes[old_result['skill_invocation']['plan_node_id']]['state']=='verified'
                assert [a['cycle_action'] for a in expansions]==['supplement_evidence','expand_experiment']
                assert len(subject.calls)==2
            if followup_action=='revise_proposal':
                final=reviewed[-1]['inputs']['research_feedback']['revised_from_feedback']
                assert final['followup_intent']['next_objective']==intent['objective']
                assert final['followup_intent']['completion_conditions']==intent['completion_conditions']
                assert final['review']['outcome']=='inconclusive'
                assert all(r['revision_feedback']==final for r in parts.requests if r.get('revision_feedback'))
                assert any(r.get('revision_feedback') for r in parts.requests)
                assert reviewed[-1]['inputs']['experiment']['subject_api']==reviewed[0]['inputs']['experiment']['subject_api']
                assert store.verify()['verdict']=='passed'
                return
            followup=reviewed[-1]['inputs']['research_feedback']['expansion_followup']
            assert followup['intent']['next_objective']==intent['objective']
            assert followup['intent']['completion_conditions']==intent['completion_conditions']
            assert followup['result_review']['outcome']=='inconclusive'
            assert len(reviewed[0]['inputs']['experiment']['subject_api']['items'])==1
            assert len(reviewed[1]['inputs']['experiment']['subject_api']['items'])==2
            new_parts=[r for r in parts.requests if r['inputs']['original_inputs'].get('result_followup')]
            assert new_parts and new_parts[0]['inputs']['original_inputs']['result_followup']==followup
            assert store.verify()['verdict']=='passed'
        finally:
            loop.research_context.close()


def test_revision_feedback_reverting_a_value_never_reads_a_future_revision(monkeypatch):
    from edara.agent.result_action_intent import revised_design_feedback
    from types import SimpleNamespace
    from edara.agent.proposal_contracts import ZERO_SHA256
    def inputs(experiment,ledger=None):
        row=dict(candidate_sha256='candidate',method_sha256='method',evidence_view_sha256='evidence',
            experiment_plan_sha256=experiment,research_review_sha256=ZERO_SHA256)
        if ledger is not None:
            row['ledger_sha256']=ledger
        return row
    def review(experiment,ledger,sequence):
        return dict(skill_invocation=dict(capability_id='proposal.design.review',inputs=inputs(experiment),
            source_state_ref={'sequence':sequence}),skill_result=dict(status='completed',outputs={'ledger_sha256':ledger}))
    def revision(old,new,ledger,sequence):
        return dict(skill_invocation=dict(capability_id='proposal.design.revise',inputs=inputs(old,ledger),
            source_state_ref={'sequence':sequence}),skill_result=dict(status='completed',outputs=dict(
                revised_experiment_sha256=new,revised_candidate_sha256='candidate',revised_method_sha256='method')))
    history=[review('e0','l0',10),revision('e0','e1','l0',20),review('e1','l1',30),revision('e1','e0','l1',40)]
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions',lambda view:history)
    monkeypatch.setattr('edara.agent.experiment_commitment.enabled',lambda view:True)
    monkeypatch.setattr('edara.agent.result_action_intent.experiment_followup',lambda view,inputs:None)
    monkeypatch.setattr('edara.agent.research_workspace_v2.ResearchArtifactReadView',lambda view:SimpleNamespace(read_json=lambda sha:{}))
    assert revised_design_feedback(None,inputs('e0')) is None
    assert revised_design_feedback(None,inputs('e1'),before_sequence=10) is None
