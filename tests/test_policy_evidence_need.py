import pytest
from edara.agent.policy_evidence_need import SCHEMA, validate, feedback
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.store_v2 import StateStoreError
from edara.llm.budget import LLMBudgetError
from budget_fixture import _policy, BASE_URL, MODEL


def need(field):
    return dict(schema_version=SCHEMA, question='Which source distinguishes the candidate mechanism?',
        purpose='Check the explanation before choosing its method.', target_field=field,
        cost_limit_microusd=10000, completion_conditions=['Return source-bound support and unresolved limits.'])


def test_request_allowance_counts_unknown_across_restart(tmp_path):
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(),scope_limits_microusd={})
    grant=dict(schema_version=SCHEMA,request_id='request-test',request_sha256='a'*64,
        semantic_key='b'*64,cost_limit_microusd=90)
    def reserve(ledger,name):
        ledger.bind_request(name,'c'*64,research_allowance=grant)
        return ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=40,output_token_limit=10)
    with CampaignLedger(binding,scope_id='old') as ledger:
        reservation=reserve(ledger,'one')
    with CampaignLedger(binding,scope_id='next',ancestor_scopes=('old',)) as ledger:
        with pytest.raises(LLMBudgetError,match='allowance is exhausted'):
            reserve(ledger,'two')
        renamed=dict(grant,request_id='renamed',request_sha256='e'*64)
        ledger.bind_request('renamed-call','f'*64,research_allowance=renamed)
        with pytest.raises(LLMBudgetError,match='allowance is exhausted'):
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=40,output_token_limit=10)
        assert ledger.receipt()['totals']['attempted_calls']==1
        ledger.bind_request('one','c'*64,research_allowance=grant)
        ledger.check_request(ledger.attempt_record(reservation),request_id='one',request_sha256='c'*64)
        with pytest.raises(StateStoreError,match='cannot change'):
            ledger.bind_request('changed','d'*64,research_allowance=dict(grant,cost_limit_microusd=1000))


@pytest.mark.parametrize('retrieval,development,review_checkpoint',[
    ('duplicates',False,False),('zero',False,False),('novel',False,False),('novel',True,False),
    pytest.param('novel',True,True,id='review-checkpoint-novel')])
def test_native_policy_need_reaches_query_and_returns_to_scientific_caller(tmp_path,monkeypatch,retrieval,development,review_checkpoint):
    import native_proposal_fixture as f
    from test_agent_proposal_composition_native import configure_root
    from test_agent_native_proposal import advance_to
    from edara.agent.proposal_skills import HYPOTHESIS_COMPOSE_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    from edara.agent.plan_state import read_plan
    from edara.agent.turn_state import pending_turn
    from edara.agent.task_control import research_request_for_lineage
    configure_root(monkeypatch,allocation=True)
    if development:
        import json
        from edara.agent.store_v2 import ObjectRef
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.task_state import CAPSULE_SCHEMA
        from edara.agent.research_work_policy import POLICY
        initialize = f.initialize_task
        def development_root(store,root):
            config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
            config.update(proposal_consumer='proposal-evidence-routing/v2',work_policy=POLICY)
            root['config_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
            authorization=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
            authorization['roles']['scientific_reviewer'].update(request_input_token_bound=200000,
                model_context_window=1048576,output_reserve=131072,safety_margin=512,max_input_tokens=20000000)
            root['budget_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(authorization)).as_dict()
            initialize(store,root)
        monkeypatch.setattr(f,'initialize_task',development_root)
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        if review_checkpoint:
            # Reuse the native scientific fixture; this test isolates the new
            # checkpoint dispatcher from the separately tested v3 author schema.
            from test_experiment_commitment import commitment
            policy.transport.decision_transform = lambda view,action,decision: (
                dict(decision,experiment_commitment=commitment(collection_call_limit=50))
                if action.get('experiment_commitment_schema') else decision)
            advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
            transports[1].delegate.design_findings = [dict(rule_id='hypothesis_evidence_gap',
                evidence_ids=[], message='The target calibration remains unknown; obtain a source observation.')]
        else:
            advance_to(loop,policy,HYPOTHESIS_COMPOSE_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        before_evidence = {n['node_id']: n for n in read_plan(store.view())['nodes']
            if n['capability_id'].startswith('proposal.') and n['state']=='verified'}
        if review_checkpoint:
            from edara.agent import condition_aware_proposal, experiment_commitment
            cutoff = store.view().state_ref.sequence
            previous_enabled = experiment_commitment.enabled
            monkeypatch.setattr(condition_aware_proposal,'composition_enabled',lambda view:view.state_ref.sequence>=cutoff)
            monkeypatch.setattr(experiment_commitment,'enabled',lambda view:False
                if view.state_ref.sequence>=cutoff else previous_enabled(view))
        options=loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        offered=next(a for a in options if a.get('evidence_need_schema'))
        chosen=need(offered['need_fields'][0])
        if development and not review_checkpoint:
            chosen.update(schema_version='edara.policy-evidence-need/v2',focused_issue_ids=offered['need_issue_ids'])
        policy.transport.choose_action=lambda view,default:next(a for a in view['legal_actions'] if a.get('evidence_need_schema'))
        policy.transport.decision_transform=lambda view,action,decision:dict(decision,evidence_need=chosen)
        turn=loop.select_next(created_at=f.NOW,policy_model=policy)
        assert turn['policy_decision']['evidence_need']==chosen
        caller=turn['selected_action']['plan_node_id']
        if review_checkpoint:
            assert before_evidence[caller]['capability_id'] == DESIGN_REVIEW_CAPABILITY
        from edara.agent.task_control import prepare_research_request_batch
        from edara.agent.run_control import validate_control_transition
        from edara.agent.store_v2 import CommitBatch, StateUpdate
        from edara.agent.skill_contracts import canonical_sha256 as digest
        batch=prepare_research_request_batch(store,turn=turn,created_at=f.NOW)
        from edara.agent.policy_evidence_need import validate_result_transition
        bare=tuple(u for u in batch.updates if u.collection in {'research_requests','research_request_bindings'})
        with pytest.raises(StateStoreError,match='atomic creation'):
            validate_result_transition(store.view(staged_refs=tuple(u.value for u in bare)),CommitBatch(bare))
        old=next(u for u in batch.updates if u.collection=='research_requests')
        value=store.read_object(old.value)
        if review_checkpoint:
            from edara.agent.policy_evidence_need import REVIEW_PROGRESS_SCHEMA
            assert value['budget_scope']['schema_version']==SCHEMA
            assert value['budget_scope']['review_progress_schema']==REVIEW_PROGRESS_SCHEMA
            assert value['budget_scope']['review_target_atom_ids']==[]
            assert value['budget_scope']['baseline_review_source_facts']==[]
        changed=dict(value,budget_scope=dict(value['budget_scope'],cost_limit_microusd=999999))
        changed['request_id']='request-'+digest({k:v for k,v in changed.items() if k!='request_id'})
        ref=store.put_object('research_artifact',changed)
        updates=tuple(StateUpdate(u.collection,changed['request_id'] if u.collection=='research_requests' else u.key,ref)
            if u.collection in {'research_requests','research_request_bindings'} else u for u in batch.updates)
        forged=CommitBatch(updates,batch.audit_refs,batch.reason,batch.terminal)
        with pytest.raises(StateStoreError,match='immutable decision'):
            validate_control_transition(store.view(staged_refs=tuple(u.value for u in updates)),forged)
        if review_checkpoint:
            changed=dict(value,budget_scope=dict(value['budget_scope'],review_target_atom_ids=['forged-policy-atom']))
            changed['request_id']='request-'+digest({k:v for k,v in changed.items() if k!='request_id'})
            ref=store.put_object('research_artifact',changed)
            updates=tuple(StateUpdate(u.collection,changed['request_id'] if u.collection=='research_requests' else u.key,ref)
                if u.collection in {'research_requests','research_request_bindings'} else u for u in batch.updates)
            with pytest.raises(StateStoreError,match='immutable decision'):
                validate_control_transition(store.view(staged_refs=tuple(u.value for u in updates)),
                    CommitBatch(updates,batch.audit_refs,batch.reason,batch.terminal))
        # Independently check a return cannot be omitted, inserted early or replayed.
        original_commit=store.commit
        audited=[]
        def commit_checked(head,batch):
            if any(u.collection=='research_request_parent_returns' for u in batch.updates):
                from edara.agent.policy_evidence_need import validate_result_transition
                fixed=store.view(staged_refs=(*batch.audit_refs,*(u.value for u in batch.updates)))
                selected=tuple(u for u in batch.updates if u.collection in
                    {'research_request_results','research_request_parent_returns'})
                with pytest.raises(StateStoreError,match='atomic terminal execution'):
                    validate_result_transition(fixed,CommitBatch(selected,reason='forged_early_return'))
                omitted=tuple(u for u in batch.updates if u not in selected)
                with pytest.raises(StateStoreError,match='atomic terminal execution'):
                    validate_result_transition(fixed,CommitBatch(omitted,batch.audit_refs,batch.reason))
                wrong=tuple(StateUpdate(u.collection,'wrong-request',u.value)
                    if u.collection=='research_request_parent_returns' else u for u in batch.updates)
                with pytest.raises(StateStoreError,match='return key differs'):
                    validate_result_transition(fixed,CommitBatch(wrong,batch.audit_refs,batch.reason))
                audited.append(True)
            return original_commit(head,batch)
        monkeypatch.setattr(store,'commit',commit_checked)
        loop.step(created_at=f.NOW,policy_model=policy)
        policy.transport.choose_action=policy.transport.decision_transform=None
        if retrieval=='novel':
            search=loop.registry.resolve('literature.search').search_port
            existing_search=search.search
            def novel(provider,query):
                from copy import deepcopy
                rows=deepcopy(existing_search(provider,query))
                for row in rows:
                    row['title']='Independent additional source: '+row['title']
                    for field in ('doi','arxiv_id','openalex_id'):
                        if row.get(field):
                            row[field]=row[field].replace('10.1000','10.2000').replace('2501.','2601.').replace('W','W2')
                return rows
            monkeypatch.setattr(search,'search',novel)
        if retrieval=='zero':
            search=loop.registry.resolve('literature.search').search_port
            monkeypatch.setattr(search,'search',lambda provider,query:[])
            policy.transport.choose_action=lambda view,default:next(
                (a for a in view['legal_actions'] if a['capability_id']=='literature.search'),default)
        query=next(n for n in read_plan(store.view())['nodes'] if n['state']=='ready')
        assert query['node_id'].startswith('node-policy-supplement-')
        request=research_request_for_lineage(store.view(),query['node_id'])
        assert request['budget_scope']['return_node_id']==caller
        seen=[]
        proposer=loop.registry.resolve('literature.query.plan').proposer
        original=proposer.plan_queries
        from edara.agent.research_model_ports import DeepSeekEvidenceProposer
        model=loop.registry.resolve(HYPOTHESIS_COMPOSE_CAPABILITY).proposer.model
        journaled=DeepSeekEvidenceProposer(model)
        def queries(**kwargs):
            seen.append(kwargs.get('research_intent'))
            # Preserve the fixed scientific fixture, but deliver it through the
            # actual model journal so request timing matches the paid transport.
            payload=original(**kwargs)[0]
            with monkeypatch.context() as patch:
                patch.setattr(transports[0], 'response', lambda prompt: {'queries':payload})
                return journaled.plan_queries(**kwargs)
        monkeypatch.setattr(proposer,'plan_queries',queries)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert seen[-1]['question']==chosen['question']
        from edara.agent.policy_evidence_need import query_at_call
        from edara.agent.store_v2 import ObjectRef, StateRef
        query_calls = []
        for _, ref in store.view().references('model_calls'):
            record = store.view().read_object(ref)
            query_id = query_at_call(store, record)
            if query_id is not None:
                original_view = store.view(StateRef.parse(record['prepared_state_ref']))
                with pytest.raises(StateStoreError, match='fixed read scope'):
                    original_view.read_object(ObjectRef.parse(record['request_ref']))
                invocation = original_view.get('skill_invocations', query_id)['invocation']
                assert invocation['plan_node_id'] == query['node_id']
                query_calls.append((record, query_id))
                if development and not review_checkpoint:
                    saved = store.read_object(ObjectRef.parse(record['request_ref']))
                    assert 'original_materials' in saved['messages'][0]['content']
                    assert chosen['question'] in saved['messages'][0]['content']
        assert query_calls
        assert store.view().reference('research_request_parent_returns',request['request_id']) is None
        for _ in range(160):
            if feedback(store.view()):
                break
            loop.step(created_at=f.NOW,policy_model=policy)
            assert loop.status()['status']=='running', loop.status()
        returned=feedback(store.view())
        assert len(returned)==1 and returned[0]['return_consumer']==caller
        if review_checkpoint:
            from edara.agent.proposal_contracts import validate_proposal_issue_ledger
            ledger = validate_proposal_issue_ledger(returned[0]['requested_material'])
            assert any(i['status']=='open' and i['required_action']=='request_evidence' for i in ledger['issues'])
            assert returned[0]['request']['target_artifact_sha256'] == offered['need_target_sha256']
            assert returned[0]['result']['reason_code']=='review_target_progress_unknown'
            # Reviewed additional sources retire the old EvidenceView and its
            # scientific dependants; a request return never edits the old issue.
            current_nodes = {n['node_id']:n for n in read_plan(store.view())['nodes']}
            assert current_nodes[caller]['state']=='invalidated'
            assert all(current_nodes[key]['state']=='invalidated' for key,n in before_evidence.items()
                if n['capability_id'] in {'proposal.evidence.bind','proposal.hypothesis.select','proposal.method.design'})
        # Later completion must not erase the allowance/query identity at preparation.
        for record, query_id in query_calls:
            assert query_at_call(store, record) == query_id
        assert audited==[True]
        request_ref=store.view().reference('research_requests',request['request_id'])
        overwrite=CommitBatch((StateUpdate('research_requests',request['request_id'],request_ref),))
        with pytest.raises(StateStoreError,match='cannot be overwritten'):
            validate_result_transition(store.view(),overwrite)
        if retrieval=='novel':
            assert returned[0]['result']['evidence_refs']
            assert returned[0]['result']['reason_code'] in {'coverage_without_new_accepted_relations',
                'reviewed_evidence_returned','reviewed_evidence_with_remaining_gaps','source_results_require_independent_review',
                'review_target_progress_unknown'}
        else:
            assert returned[0]['result']['reason_code']==('retrieval_added_no_new_readable_source' if retrieval=='duplicates'
                else 'semantic_query_limit_without_candidates')
        if retrieval=='zero':
            from edara.agent.policy_evidence_need import query_count
            assert query_count(store.view(),request['budget_scope']['semantic_key'])==3
            assert returned[0]['result']['material_refs']
        actions=loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        assert any(a['capability_id'].startswith('proposal.') or a.get('action_id')=='agent.proposal.admit' for a in actions)
        assert returned[0]['request']['completion_conditions']==chosen['completion_conditions']
        if development and not review_checkpoint:
            from edara.agent.evidence_need_context import bound_context, audit_context
            from edara.agent.execution_state import read_skill_executions
            covered=set()
            for execution in read_skill_executions(store.view()):
                call=execution['skill_invocation']
                prepared=store.view().get('skill_invocations',call['invocation_id'])
                frozen=store.view(StateRef.parse(call['source_state_ref']))
                context=bound_context(frozen,prepared)
                if context is None:
                    continue
                assert context['original_materials'] and context['request']['question']==chosen['question']
                assert 'hypothesis' in context['scientific_obligation_rule']
                covered.add(call['capability_id'])
                for _,ref in store.view().references('model_calls'):
                    journal=store.read_object(ref)
                    sent=store.read_object(ObjectRef.parse(journal['request_ref']))
                    if sent['operation_id'].startswith(call['invocation_id']+':model:'):
                        audit_context(store.view(),prepared,sent.get('messages',[]),payload=sent.get('payload'))
                        if 'messages' in sent:
                            with pytest.raises(StateStoreError,match='omits'):
                                audit_context(store.view(),prepared,[dict(content='original material removed')])
            assert {'literature.query.plan','literature.passage.rank','evidence.statement.extract','evidence.relation.review'} <= covered
            assert returned[0]['returned_materials']
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'


def test_semantic_query_cap_survives_earlier_prefix_restore(tmp_path):
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(max_calls=20,max_cost=100000),scope_limits_microusd={})
    grant=dict(schema_version=SCHEMA,request_id='original',request_sha256='a'*64,
               semantic_key='b'*64,cost_limit_microusd=10000)
    with CampaignLedger(binding,scope_id='old') as ledger:
        for i in range(3):
            ledger.bind_request('call-'+str(i),'c'*64,research_allowance=grant,research_query_id='query-'+str(i))
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=1,output_token_limit=1)
    with CampaignLedger(binding,scope_id='restored-early',ancestor_scopes=('old',)) as ledger:
        renamed=dict(grant,request_id='new-request',request_sha256='d'*64)
        ledger.bind_request('new-call','e'*64,research_allowance=renamed,research_query_id='new-query')
        with pytest.raises(LLMBudgetError,match='across campaign history'):
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=1,output_token_limit=1)
        assert ledger.receipt()['totals']['attempted_calls']==3
        with pytest.raises(StateStoreError,match='allowance is invalid'):
            ledger.bind_request('unsafe','a'*64,research_allowance=dict(renamed,semantic_key='../escape'))


def test_saved_parsed_source_is_bound_to_current_request_without_redownload(monkeypatch):
    import json
    from types import SimpleNamespace
    from edara.agent.policy_evidence_need import reading_choices
    from edara.agent.discovery_planning import selected_node
    from edara.agent.research_evidence_skills import PASSAGE_RANK_CAPABILITY,PDF_PARSE_CAPABILITY,SHORTLIST_VERIFY_CAPABILITY
    monkeypatch.setattr('edara.agent.policy_evidence_need.pending',lambda view:[{'request_id':'active'}])
    monkeypatch.setattr('edara.agent.research_capability_routing.outputs_by_node',lambda store:
        {'current-shortlist':{'shortlist_sha256':'shortlist'},'prior-parse':{'parsed_index_sha256':'parsed'}})
    monkeypatch.setattr('edara.agent.reading_selection.reading_ids',lambda value:value['reading'])
    data={'shortlist':{'reading':['candidate-one']},'parsed':{'items':['paper']},
        'paper':{'status':'parsed','candidate_id':'candidate-one'}}
    node=dict(node_id='read',capability_id=PASSAGE_RANK_CAPABILITY,dependencies=['prior-parse'],state='pending')
    option=dict(capability_id=PASSAGE_RANK_CAPABILITY,description='Read saved text.\n<node>\n'+json.dumps(node)+'\n</node>\n<materials>\n[]\n</materials>')
    context=SimpleNamespace(store=SimpleNamespace(view=None),workspace=SimpleNamespace(read_json=data.__getitem__),
        plan={'nodes':[dict(node_id='current-shortlist',capability_id=SHORTLIST_VERIFY_CAPABILITY,state='verified'),
            dict(node_id='prior-parse',capability_id=PDF_PARSE_CAPABILITY,state='verified')]})
    selected=reading_choices(context,[option],{'current-shortlist'})
    assert len(selected)==1
    assert selected_node(selected[0])['dependencies']==['current-shortlist','prior-parse']
    assert selected_node(option)['dependencies']==['prior-parse']
    from edara.agent.atomization_planning import section_id
    data['paper']['chunk_index_sha256']='chunks-a'
    data['chunks-a']={'chunks':[{'section':'Results'}]}
    data['parsed']['items'].append('paper-b')
    data['paper-b']={'status':'parsed','candidate_id':'unrelated','chunk_index_sha256':'chunks-b'}
    data['chunks-b']={'chunks':[{'section':'Results'}]}
    section_a=dict(option,description=option['description'].replace('[]\n</materials>',json.dumps([section_id('chunks-a','Results')])+'\n</materials>'))
    section_b=dict(option,description=option['description'].replace('[]\n</materials>',json.dumps([section_id('chunks-b','Results')])+'\n</materials>'))
    choices=reading_choices(context,[option,section_a,section_b],{'current-shortlist'})
    assert len(choices)==1 and section_id('chunks-a','Results') in choices[0]['description']
    data['paper']['candidate_id']='unrelated'
    assert reading_choices(context,[option,section_a,section_b],{'current-shortlist'})==[]
