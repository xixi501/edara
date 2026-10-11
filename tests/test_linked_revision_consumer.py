"""A refusal after linked revision consumes the current linked scientific source."""
from copy import deepcopy
import json

import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_proposal_parts_v5_native import configure_owned, bind_owned
from test_proposal_linked_drafts_native import revision_manifest, PATCHES
from test_experiment_commitment import commitment
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.execution_state import read_skill_executions
from edara.agent.research_revision import pending_requests, consumer_inputs
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.plan_state import read_plan


@pytest.mark.parametrize('route',['method','supplement','empty'],ids=['method','supplement-review-handoff','empty-supplement-return'])
def test_linked_scientific_refusal_revises_current_materials_with_real_policy_choice(tmp_path,monkeypatch,route):
    configure_owned(monkeypatch)
    mode={'refuse':False,'revision':1}
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        owned=bind_owned(loop,transports,monkeypatch)
        generate=transports[0].response
        def response(prompt):
            body=json.loads(prompt)
            logical=decode_inputs(body.get('inputs',{}))
            part=logical.get('composition',{}).get('node_id')
            if part=='revision_manifest':
                if mode['refuse']:
                    return {'scientific_revision_required':'The current linked method requires an explicit revised intervention.'}
                return revision_manifest(logical['original_inputs']['issues'])
            if part in PATCHES:
                return {key:value+' Revision '+str(mode['revision'])+'.' for key,value in PATCHES[part].items()}
            return generate(prompt)
        monkeypatch.setattr(transports[0],'response',response)
        policy.transport.decision_transform=lambda view,action,decision:(
            decision|{'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        finding=dict(rule_id='experiment_unidentifiable',evidence_ids=[],
            message='Make the intervention identifiable in the current linked design.')
        transports[1].delegate.design_findings=[finding]
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        first=next(e for e in reversed(read_skill_executions(store.view()))
            if e['skill_invocation']['capability_id']==DESIGN_REVISE_CAPABILITY)
        assert first['skill_result']['status']=='completed'
        original_outputs=first['skill_result']['outputs']
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
        mode['refuse']=True
        loop.step(created_at=f.NOW,policy_model=policy)
        requests=pending_requests(store.view())
        assert len(requests)==1
        request=requests[0]
        assert request['target_ref']['sha256']==original_outputs['revision_sha256']
        consumer=request['consumer']
        assert consumer['inputs']['method_sha256']==original_outputs['revised_method_sha256']
        assert consumer['inputs']['candidate_sha256']==original_outputs['revised_candidate_sha256']
        assert consumer['inputs']['experiment_plan_sha256']==original_outputs['revised_experiment_sha256']
        assert consumer['inputs']['method_sha256']!=first['skill_invocation']['inputs']['method_sha256']
        source=store.read_object(ObjectRef.parse(consumer['source_prepared_ref']))['invocation']
        assert source['inputs']==consumer['inputs']
        review=store.read_object(ObjectRef.parse(consumer['review_execution_ref']))
        assert review['skill_result']['outputs']['ledger_sha256']==consumer['inputs']['ledger_sha256']
        from edara.agent.native_routing import native_routing_context
        from edara.agent.research_revision import choices
        offered=[c for c in choices(native_routing_context(store.view())) if c['capability_id']==DESIGN_REVISE_CAPABILITY]
        assert {c['plan_node_id'].rsplit('-',1)[-1] for c in offered}=={'narrow','method','experiment'}
        mode.update(refuse=False,revision=2)
        if route!='method':
            _exercise_supplement_return(store,loop,policy,transports,request,monkeypatch,empty=route=='empty')
            return
        policy.transport.preferred_prefix='node-'+request['request_id']+'-method'
        turn=advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
        assert turn['selected_action']['plan_node_id'].endswith('-method')
        node=next(n for n in read_plan(store.view())['nodes'] if n['node_id']==turn['selected_action']['plan_node_id'])
        bound=consumer_inputs(store.view(),request,node)
        assert bound==dict(consumer['inputs'],strategy_code=1)
        for bad in (dict(node,dependencies=[]),dict(node,node_id=node['node_id']+'-other')):
            with pytest.raises(StateStoreError):consumer_inputs(store.view(),request,bad)
        changed=deepcopy(request)
        changed['consumer']['inputs']['method_sha256']=first['skill_invocation']['inputs']['method_sha256']
        with pytest.raises(StateStoreError):consumer_inputs(store.view(),changed,node)
        loop.step(created_at=f.NOW,policy_model=policy)
        final=next(e for e in reversed(read_skill_executions(store.view()))
            if e['skill_invocation']['plan_node_id']==node['node_id'])
        assert final['skill_result']['status']=='completed'
        assert final['skill_invocation']['inputs']==bound
        assert final['skill_result']['outputs']['revised_method_sha256']!=original_outputs['revised_method_sha256']
        assert store.view().get('revision_outcomes',request['request_id'])
        assert not pending_requests(store.view())
        from edara.agent.research_memory import context_query
        prompts=[json.loads(context_query(store.read_object(ref))) for _,ref in store.view().references('contexts')
            if store.read_object(ref).get('role')=='proposer']
        scientific=[decode_inputs(p['inputs']) for p in prompts if p.get('operation')=='proposal.composition.revision_manifest']
        assert any(p['original_inputs']['method']==store.view().get('research_artifacts',original_outputs['revised_method_sha256']) for p in scientific)
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'


def test_linked_assembly_failure_has_whole_source_and_is_not_a_model_refusal(tmp_path,monkeypatch):
    from edara.agent.proposal_composition import EXECUTION
    from edara.agent.research_revision import autonomous_request
    configure_owned(monkeypatch)
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        owned=bind_owned(loop,transports,monkeypatch)
        policy.transport.decision_transform=lambda view,action,decision:(
            decision|{'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        transports[1].delegate.design_findings=[dict(rule_id='experiment_unidentifiable',evidence_ids=[],
            message='Explain which proposed intervention changes the stated outcome.')]
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        turn=advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
        invocation=loop.kernel.prepare_native_invocation(view=store.view(),capability_id=DESIGN_REVISE_CAPABILITY,
            plan_node_id=turn['selected_action']['plan_node_id']).inputs
        original={key:store.view().get('research_artifacts',sha) for key,sha in invocation.items()
            if key in {'candidate_sha256','method_sha256','experiment_plan_sha256'}}
        owned.experiment=deepcopy(original['experiment_plan_sha256'])
        generate=transports[0].response
        def response(prompt):
            logical=decode_inputs(json.loads(prompt).get('inputs',{}))
            if logical.get('composition',{}).get('node_id')=='revision_manifest':
                return dict(changed_fields=dict(hypothesis=[],method=[],experiment=sorted(EXECUTION)),
                    responses=[dict(issue_id=i['issue_id'],response='Reconsider the execution description.')
                        for i in logical['original_inputs']['issues']],
                    reason='Assess the declared issue using these unchanged execution values.')
            return generate(prompt)
        monkeypatch.setattr(transports[0],'response',response)
        loop.step(created_at=f.NOW,policy_model=policy)
        failed=next(e for e in reversed(read_skill_executions(store.view()))
            if e['skill_invocation']['plan_node_id']==turn['selected_action']['plan_node_id'])
        assert failed['skill_result']['reason_code']=='proposal_scientific_revision_required'
        assert failed['skill_result']['usage']['model_calls']==3
        request=pending_requests(store.view())[0]
        assert request['origin']['source_kind']=='assembly_diagnostic'
        record=store.read_object(ObjectRef.parse(request['origin']['draft_ref']))
        assert record['source_kind']=='assembly_diagnostic'
        assert record['node_id'] is None and record['source_part_ref'] is None
        assert 'no scientific changes' in record['diagnostics'][0]['message']
        assert set(record['assembly']['candidate'])=={'hypothesis','method','experiment'}
        assert record['assembly']['candidate']['hypothesis']==original['candidate_sha256']
        assert record['assembly']['candidate']['method']==original['method_sha256']
        assert record['assembly']['candidate']['experiment']['analysis_plan']==original['experiment_plan_sha256']['analysis_plan']
        components=[store.read_object(ObjectRef.parse(r['draft_ref'])) for r in record['assembly']['components']]
        assert [r['node_id'] for r in components]==['revision_manifest','execution','procedures/0']
        assert all(r['status']=='validated' and not r['diagnostics'] for r in components)
        assert all('scientific_revision_required' not in r['raw_output'] for r in components)
        assert request['origin']['source_call_id']==components[-1]['call_id']
        receipts=[store.read_object(ObjectRef.parse(r['receipt_ref'])) for r in components]
        assert failed['skill_result']['usage']['cost_microusd']==sum(r['cost_microusd'] or 0 for r in receipts)
        changed=deepcopy(record)
        changed['diagnostics'][0]['message']='Unrelated scientific claim'
        forged=store.put_object('proposal_escalation',changed)
        with pytest.raises(StateStoreError,match='fixed read scope'):
            autonomous_request(store.view(),ObjectRef.parse(request['origin']['feedback_ref']),forged,created_at=f.NOW)
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'


def test_revision_system_preserves_legacy_rendering_and_compacts_complete_unicode_source(monkeypatch):
    from types import SimpleNamespace
    import edara.agent.research_revision as revision
    import edara.agent.proposal_scientific_source as scientific
    request=dict(schema_version=revision.AUTONOMOUS_SCHEMA,request_id='source',target_ref={'sha256':'source'},
        instructions='保留反证与未决问题。',origin={'source_kind':'assembly_diagnostic'})
    source={'candidate':{'完整分析问题':'零假设与备择解释。'*300},'diagnostics':['不能改变冻结定义。']}
    monkeypatch.setattr(revision,'invocation_request',lambda *args:request)
    monkeypatch.setattr(scientific,'scientific_revision_source',lambda *args:source)
    view=SimpleNamespace(get=lambda *_:None, references=lambda *_:[])
    current=revision.revision_system(view,'call','SYSTEM',role='proposer')
    body=json.loads(current.split('):\n',1)[1])
    assert body['failed_scientific_source']==source
    assert '零假设' in current and '\\u96f6' not in current
    legacy_size=len(json.dumps(body,ensure_ascii=True,sort_keys=True).encode('utf-8'))
    assert len(current.split('):\n',1)[1].encode('utf-8'))<legacy_size
    request['schema_version']=revision.SCHEMA
    expected='SYSTEM\n\nHuman revision request (does not override source validity or scientific review):\n'+json.dumps(
        {k:request[k] for k in ('request_id','target_ref','instructions')},ensure_ascii=True,sort_keys=True)
    assert revision.revision_system(view,'call','SYSTEM',role='proposer')==expected


@pytest.mark.parametrize('accepted',[True,False],ids=['accepted-keeps-expansion-unresolved','refused-uses-real-new-ledger'])
def test_expansion_refusal_reviews_actual_current_design_without_fabricating_ledger(tmp_path,monkeypatch,accepted):
    import api_research_fixture as api
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.proposal_skills import MinimumExperimentDesignSkill,EXPERIMENT_DESIGN_CAPABILITY
    from edara.agent.research_revision import REVIEW_CONSUMER_SCHEMA,REVIEW_OUTCOME_SCHEMA
    from edara.agent.result_action_intent import SCHEMA as INTENT_SCHEMA
    configure_owned(monkeypatch)
    initialize=api.initialize_task
    def initialize_modern(store,root):
        auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['proposer'].update(request_input_token_bound=120000,request_output_token_bound=131072,
            max_input_tokens=20000000,max_output_tokens=2400000,max_calls=576,
            model_context_window=1048576,output_reserve=131072,safety_margin=512)
        root['budget_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(auth)).as_dict()
        spec=MinimumExperimentDesignSkill(None,f.p.FakeProposer(),composite='v5').skill_spec
        root['skill_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes([spec])).as_dict()
        initialize(store,root)
    monkeypatch.setattr(api,'initialize_task',initialize_modern)
    compiler,_=api.fake_compiler(monkeypatch,tmp_path)
    intent=dict(schema_version=INTENT_SCHEMA,objective='Test a distinct condition after the bounded observed result.',
        rationale='The observed response does not identify the next comparison.',
        completion_conditions=['An independently reviewed new design adds a distinct comparison under a new bounded commitment.'])
    with api.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=api.setup(store,compiler)
        try:
            loop.initialize_direction(created_at=f.NOW)
            owned=bind_owned(loop,transports,monkeypatch)
            from test_api_analysis import native_plan
            owned.experiment['analysis_plan']=native_plan()
            owned.experiment['repetitions']=1
            owned.experiment['subject_api']['repetitions']=1
            owned.experiment['subject_api']['items']=owned.experiment['subject_api']['items'][:1]
            for agent in owned.experiment['subject_api']['agents']:
                agent['port']='subject-a'
            # The scientific plan and deterministic oracle both consume this exact field.
            subject.raw=subject.raw.replace(b'error',b'judgment')
            def bind_request(request_id,request_sha256,*,experiment_commitment):
                allocation=experiment_commitment['commitment']
                assert len(subject.calls)<allocation['collection_call_limit']
            monkeypatch.setattr(subject,'bind_request',bind_request,raising=False)
            mode={'reviewed':False,'expanding':False}
            generate=transports[0].response
            def response(prompt):
                logical=decode_inputs(json.loads(prompt).get('inputs',{}))
                node=logical.get('composition',{}).get('node_id')
                if node=='revision_manifest':
                    return revision_manifest(logical['original_inputs']['issues'])
                if node in PATCHES:
                    return dict(PATCHES[node])
                if node=='analysis' and mode['expanding']:
                    return {'scientific_revision_required':'The expanded comparison cannot identify the existing method intervention.'}
                return generate(prompt)
            monkeypatch.setattr(transports[0],'response',response)
            reviewed=[]
            reviewer=transports[1].response
            def review(prompt):
                body=json.loads(prompt)
                if body.get('operation')=='review_design':
                    reviewed.append(body)
                    feedback=body['inputs'].get('research_feedback',{})
                    source='generation_scientific_escalation' in feedback
                    reject=not mode['reviewed'] or source and not accepted
                    transports[1].delegate.design_findings=([dict(rule_id='experiment_unidentifiable',evidence_ids=[],
                        message='Make the method intervention identifiable in this reviewed complete design.')] if reject else [])
                    mode['reviewed']=True
                return reviewer(prompt)
            monkeypatch.setattr(transports[1],'response',review)
            previous=policy.transport.choose_action
            def choose(view,default):
                expansion=next((a for a in view['legal_actions'] if a.get('cycle_action')=='expand_experiment'),None)
                if expansion is not None and not mode['expanding']:
                    mode['expanding']=True
                    return expansion
                consumer=next((a for a in view['legal_actions'] if str(a.get('plan_node_id','')).startswith('node-revision-')
                    and a['capability_id']==DESIGN_REVIEW_CAPABILITY),None)
                if consumer is not None:
                    return consumer
                return previous(view,default) if previous else default
            policy.transport.choose_action=choose
            def decide(view,action,decision):
                if action.get('experiment_commitment_schema'):
                    decision=dict(decision,experiment_commitment=commitment(collection_call_limit=50,collection_cost_limit_microusd=100000))
                if action.get('result_action_intent_schema'):
                    decision=dict(decision,result_action_intent=intent)
                return decision
            policy.transport.decision_transform=decide
            request=None
            subjects_before=None
            for _ in range(220):
                loop.step(created_at=f.NOW,policy_model=policy)
                current=[store.read_object(r) for _,r in store.view().references('revision_requests')
                    if store.read_object(r).get('consumer',{}).get('schema_version')==REVIEW_CONSUMER_SCHEMA]
                if current:
                    request=current[0]
                    if subjects_before is None:
                        subjects_before=len(subject.calls)
                    executed=[e for e in read_skill_executions(store.view())
                        if e['skill_invocation']['plan_node_id']=='node-'+request['request_id']+'-review']
                    if executed:
                        break
                assert loop.status()['status']=='running',loop.status()
            assert request is not None and executed
            review_execution=executed[0]
            assert review_execution['skill_result']['outputs']['accepted'] is accepted
            consumer=request['consumer']
            assert review_execution['skill_invocation']['inputs']==consumer['inputs']
            assert consumer['inputs']['research_review_sha256']!='0'*64
            actual=reviewed[-1]['inputs']
            assert actual['candidate']==store.view().get('research_artifacts',consumer['inputs']['candidate_sha256'])
            assert actual['method']==store.view().get('research_artifacts',consumer['inputs']['method_sha256'])
            assert actual['experiment']==store.view().get('research_artifacts',consumer['inputs']['experiment_plan_sha256'])
            feedback=actual['research_feedback']
            assert feedback['review_sha256']==consumer['inputs']['research_review_sha256']
            assert feedback['followup_intent']['next_objective']==intent['objective']
            assert feedback['generation_scientific_escalation']['source']['escalation_ref']==request['origin']['draft_ref']
            assert 'expanded experiment was not produced' in feedback['generation_scientific_escalation']['unresolved_operation']
            nodes=read_plan(store.view())['nodes']
            assert not any(n['capability_id']=='proposal.execution_card.compile' and review_execution['skill_invocation']['plan_node_id'] in n['dependencies'] for n in nodes)
            assert len(subject.calls)==subjects_before
            outcome=store.view().get('revision_outcomes',request['request_id'])
            if accepted:
                assert outcome is None and request in pending_requests(store.view())
                loop.research_context.synchronize(store)
                following=loop.select_next(created_at=f.NOW,policy_model=policy)
                assert following['selected_action']['capability_id']!='proposal.execution_card.compile'
                if following['policy_view_ref'] is not None:
                    policy_view=store.read_object(ObjectRef.parse(following['policy_view_ref']))
                    assert not any(a.get('capability_id')=='proposal.execution_card.compile' for a in policy_view['legal_actions'])
                assert len(subject.calls)==subjects_before
            else:
                assert outcome['schema_version']==REVIEW_OUTCOME_SCHEMA and outcome['replacements']=={}
                next_turn=advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
                next_inputs=loop.kernel.prepare_native_invocation(view=store.view(),capability_id=DESIGN_REVISE_CAPABILITY,
                    plan_node_id=next_turn['selected_action']['plan_node_id']).inputs
                assert next_inputs['ledger_sha256']==review_execution['skill_result']['outputs']['ledger_sha256']
            assert store.verify()['verdict']=='passed'
        finally:
            loop.research_context.close()


def test_parameterized_policy_keeps_explicit_revision_consumers_distinct_and_legacy_exact():
    from edara.agent.parameterized_planning import catalogue,bind_selection
    from edara.agent.research_revision import bind_revision_material,parse_revision_material
    options=[]
    for strategy in ('narrow','method','experiment'):
        node=dict(node_id='node-revision-current-'+strategy,capability_id=DESIGN_REVISE_CAPABILITY,
            dependencies=['review-current'],state='pending')
        options.append(dict(action_type='propose_plan_delta',capability_id=DESIGN_REVISE_CAPABILITY,
            plan_node_id=node['node_id'],description='Current reviewed design '+strategy+'\n<node>\n'+json.dumps(node)+
                '\n</node>\n<materials>\n'+json.dumps(['revision:revision-current:'+strategy])+'\n</materials>'))
    actions,materials=catalogue(options)
    assert len(actions)==1 and len(materials)==3
    resolved={}
    for material in materials:
        node,used=bind_selection({'materials':materials},actions[0],[material['material_id']])
        request_id,strategy=parse_revision_material(used[0])
        assert request_id=='revision-current'
        assert node['node_id']=='node-revision-current-'+strategy
        resolved[strategy]=node
    assert set(resolved)=={'narrow','method','experiment'}
    assert bind_revision_material('revision:revision-old','proposal.method.design',['source'])==dict(
        node_id='node-revision-old',capability_id='proposal.method.design',dependencies=['source'],state='pending')
    assert parse_revision_material('revision:revision-old')==('revision-old',None)
    with pytest.raises(StateStoreError,match='another scientific consumer'):
        bind_revision_material('revision:revision-current:review',DESIGN_REVISE_CAPABILITY,['source'])


def _exercise_supplement_return(store,loop,policy,transports,request,monkeypatch,*,empty):
    from research_fixture import FakeProviderSearch,_row
    from edara.agent.research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
    from edara.agent.research_revision import choices,_supplement_selection,SUPPLEMENT_OUTCOME_SCHEMA
    from edara.agent.native_routing import native_routing_context
    from edara.agent.research_memory import context_query
    original=FakeProviderSearch.search
    searches=[]
    def search(provider,source,query):
        if query['purpose']=='feedback_repair':
            searches.append(query['query_id'])
            provider.calls.append((source,query['query_id']))
            return [] if empty else [_row(provider=source,title='Failure Regimes of Iterative Denoising Correction',
                doi='10.1000/trajectory.3',arxiv_id=None,openalex_id='W1003')]
        return original(provider,source,query)
    monkeypatch.setattr(FakeProviderSearch,'search',search)
    policy.transport.preferred_prefix='node-human-supplement-'
    if empty:
        policy.transport.choose_action=lambda view,default: next((a for a in view['legal_actions']
            if a['capability_id']=='literature.search'),default)
        for _ in range(90):
            loop.step(created_at=f.NOW,policy_model=policy)
            returned=store.view().get('revision_supplement_returns',request['request_id'])
            if returned is not None: break
        assert returned is not None
        assert returned['status']=='no_material'
        assert returned['reason_code']=='three_query_revisions_without_candidates'
        assert returned['coverage_ref'] is None and returned['added_relation_pairs']==[]
        assert returned['remaining_gaps'][0]['status']=='not_evaluated_no_reviewed_evidence'
        history=read_skill_executions(store.view())
        queries=[e for e in history if e['skill_invocation']['capability_id']=='literature.query.plan'
            and _supplement_selection(store.view(),request,e['skill_invocation']['plan_node_id']) is not None]
        assert len(queries)==3 and len(set(searches))==3
        options=choices(native_routing_context(store.view()))
        assert {a['plan_node_id'].rsplit('-',1)[-1] for a in options if a['capability_id']==DESIGN_REVISE_CAPABILITY}=={'narrow','method','experiment'}
        assert not any(a['capability_id']=='literature.query.plan' for a in options)
        assert any(a['action_type']=='pause' and 'insufficient' in a['description'] for a in options)
        before=len(searches)
        policy.transport.choose_action=lambda view,default:next(a for a in view['legal_actions'] if a['action_type']=='pause')
        for _ in range(3):
            loop.step(created_at=f.NOW,policy_model=policy)
            if loop.status()['status']=='paused': break
        assert loop.status()['status']=='paused' and len(searches)==before
        assert store.view().get('revision_outcomes',request['request_id']) is None
        assert request in pending_requests(store.view())
    else:
        advance_to(loop,policy,EVIDENCE_COVERAGE_CAPABILITY)
        assert store.view().get('revision_supplement_returns',request['request_id']) is None
        loop.step(created_at=f.NOW,policy_model=policy)
        returned=store.view().get('revision_supplement_returns',request['request_id'])
        assert returned['status']=='coverage_reviewed' and returned['coverage_ref']
        assert returned['evidence_refs']
        assert store.view().get('revision_outcomes',request['request_id']) is None
        transports[1].delegate.design_findings=[]
        turn=advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        assert turn['selected_action']['plan_node_id']!='node-'+request['request_id']+'-review'
        loop.step(created_at=f.NOW,policy_model=policy)
        review=next(e for e in reversed(read_skill_executions(store.view()))
            if e['skill_invocation']['plan_node_id']==turn['selected_action']['plan_node_id'])
        outcome=store.view().get('revision_outcomes',request['request_id'])
        assert outcome['schema_version']==SUPPLEMENT_OUTCOME_SCHEMA
        assert outcome['accepted'] is True and outcome['new_experiment'] is True
        assert outcome['reviewed_inputs']==review['skill_invocation']['inputs']
        assert not pending_requests(store.view())
        actual=[]
        for _,ref in store.view().references('model_calls'):
            call=store.read_object(ref)
            model_request=store.read_object(ObjectRef.parse(call['request_ref']))
            if model_request['operation_id'].startswith(review['skill_invocation']['invocation_id']+':model:'):
                actual.append(json.loads(context_query(model_request)))
        assert len(actual)==1
        scientific=actual[0]['inputs']['research_feedback']['generation_scientific_escalation']
        assert scientific['source']['escalation_ref']==request['origin']['draft_ref']
        assert scientific['original_purpose']==request['instructions']
        assert scientific['supplement_return']==returned
        assert actual[0]['inputs']['experiment']==store.view().get('research_artifacts',outcome['reviewed_inputs']['experiment_plan_sha256'])
    assert not store.view().references('subject_calls')
    assert store.verify()['verdict']=='passed'


def test_empty_supplement_distinguishes_real_zero_results_from_provider_outage():
    from types import SimpleNamespace
    from edara.agent.research_revision import _empty_search_terminal
    data={}; queries=[]; searches=[]
    for index in range(3):
        plan='plan-'+str(index); receipt='receipt-'+str(index)
        data[plan]={'queries':[{}]}
        data[receipt]={'candidates':[],'provider_attempts':[{'status':'completed'}]}
        queries.append({'skill_result':{'outputs':{'query_plan_sha256':plan}}})
        searches.append({'skill_invocation':{'inputs':{'query_plan_sha256':plan,'query_index':0}},
            'skill_result':{'outputs':{'candidate_count':0,'search_receipt_sha256':receipt}}})
    workspace=SimpleNamespace(read_json=data.__getitem__)
    call=searches[-1]['skill_invocation']
    assert _empty_search_terminal(workspace,call,queries,searches)==('no_material','three_query_revisions_without_candidates')
    data['receipt-2']['provider_attempts']=[{'status':'unavailable'}]
    assert _empty_search_terminal(workspace,call,queries,searches) is None
    repeated=searches+deepcopy(searches[-1:])*2
    assert _empty_search_terminal(workspace,call,queries,repeated)==('failed','provider_search_retries_exhausted')
    data['plan-2']['queries'].append({})
    assert _empty_search_terminal(workspace,call,queries,repeated) is None


def test_supplemented_new_review_keeps_prior_result_design_and_frozen_intent(monkeypatch):
    from types import SimpleNamespace
    import edara.agent.research_revision as revision
    import edara.agent.turn_state as turns
    import edara.agent.proposal_scientific_source as sources
    import edara.agent.research_cycle as cycle
    prepared=ObjectRef('test-run','prepared_skill','edara.prepared-skill/v1','a'*64,1).as_dict()
    old_inputs=dict(candidate_sha256='old-c',method_sha256='old-m',experiment_plan_sha256='old-e',
        evidence_view_sha256='old-evidence',research_review_sha256='result')
    consumer=dict(schema_version=revision.REVIEW_CONSUMER_SCHEMA,inputs=old_inputs,
        source_prepared_ref=prepared,execution_card_ref={'sha256':'old-card'})
    request=dict(request_id='revision-source',instructions='Resolve the failed expansion.',consumer=consumer)
    returned={'status':'coverage_reviewed','remaining_gaps':['still unresolved']}
    materials={'old-c':{'hypothesis':'previous intervention'},'old-m':{'method':'previous method'},
        'old-e':{'conditions':['previous comparison']},'result':{'primary_execution_sha256':'analysis'},
        'analysis':{'observed':'bounded previous result'}}
    view=SimpleNamespace(get=lambda collection,key: returned if collection=='revision_supplement_returns' else materials[key],
        reference=lambda *args:None,read_object=lambda ref:{'invocation':{'source_state_ref':{'sequence':7}}})
    monkeypatch.setattr(turns,'pending_turn',lambda view:{'selected_action':{'capability_id':DESIGN_REVIEW_CAPABILITY,'plan_node_id':'new-review'}})
    monkeypatch.setattr(revision,'review_consumer_request',lambda *args:None)
    monkeypatch.setattr(revision,'node_request',lambda *args:request)
    monkeypatch.setattr(revision,'_supplement_selection',lambda *args:('selection',{}))
    monkeypatch.setattr(sources,'scientific_revision_source',lambda *args:{'candidate_status':'unvalidated','candidate':{'failure':'original refusal'}})
    captured=[]
    def intent(view,reference,*,before_sequence):
        captured.append((reference,before_sequence))
        return {'next_objective':'original expansion purpose'}
    monkeypatch.setattr(cycle,'review_followup_intent',intent)
    new_inputs=dict(old_inputs,experiment_plan_sha256='new-e',research_review_sha256='0'*64)
    result=revision.review_scientific_feedback(view,new_inputs)
    prior=result['prior_reviewed_design']
    assert captured==[('result',7)]
    assert prior['experiment']==materials['old-e'] and prior['method']==materials['old-m']
    assert prior['candidate']==materials['old-c'] and prior['result_review']==materials['result']
    assert prior['analysis']==materials['analysis']
    assert prior['bindings']==old_inputs and prior['followup_intent']['next_objective']=='original expansion purpose'
    assert result['supplement_return']==returned and new_inputs['research_review_sha256']=='0'*64
