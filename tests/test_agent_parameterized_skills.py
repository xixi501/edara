"""Offline research choices: fixture outputs are not live scientific evidence."""
import copy
import hashlib
from dataclasses import replace

import pytest
import control_fixture as f
from test_agent_discovery_planning import advance
from test_technical_atoms import _v4_payload
from edara.agent.parameterized_planning import bind_selection, catalogue
from edara.agent.policy import validate_policy_decision_v2, policy_messages
from edara.agent.plan_state import read_plan
from edara.agent.research_evidence_skills import (
    SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY,
    ATOM_PLAN_CAPABILITY, ATOM_EXTRACT_CAPABILITY, ATOM_REVIEW_CAPABILITY,
)
from edara.errors import ArtifactValidationError


def test_low_relevance_retains_source_checks_and_old_contract():
    from edara.stage1_atoms import validate_and_enrich_atom_v4, validate_and_enrich_atom_v5
    raw = _v4_payload(topic_relevance='low', transfer_value='high')
    assert validate_and_enrich_atom_v4(raw)[1] == 'task_relevance_insufficient'
    atom, reason = validate_and_enrich_atom_v5(raw)
    assert reason is None and atom['topic_relevance'] == 'low'
    assert atom['schema_version'] == 'edara.technical-atom/v5'
    assert validate_and_enrich_atom_v5(dict(raw, source_clause_sha256='f'*64))[1] is not None


def test_menu_is_linear_and_three_source_subset_binds_without_model_nodes():
    import json
    def options(n):
        return [dict(action_type='propose_plan_delta',capability_id='literature.identity.merge',
            plan_node_id=f'node-discovery-{i}',description='Search result '+str(i)+'\n<node>\n'+json.dumps(dict(
                node_id=f'node-discovery-{i}',capability_id='literature.identity.merge',dependencies=[f'source-{i}'],state='pending'))+'\n</node>') for i in range(n)]
    actions, materials = catalogue(options(20))
    _, doubled = catalogue(options(40))
    assert len(actions) == 1 and len(doubled) == 2*len(materials)
    assert len(json.dumps(doubled)) < 2.1*len(json.dumps(materials))
    view = dict(materials=list(materials),source_state_ref=dict(run_id='run-fixture',sequence=1,commit_hash='a'*64))
    node, _ = bind_selection(view,actions[0],[m['material_id'] for m in materials[:3]])
    assert len(node['dependencies']) == 3
    with pytest.raises(ArtifactValidationError,match='unavailable'):
        bind_selection(view,actions[0],['m-uncommitted'])


@pytest.mark.parametrize('verdict', ['accepted','support_only'])
def test_partial_review_allows_reading_without_clearing_gaps(tmp_path, verdict):
    from edara.agent.research_evidence_contracts import build_candidate_review_v2
    from edara.agent.reading_selection import reading_ids
    from edara.agent.store_v2 import digest
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_=f.setup(store,initialize=True)
        advance(loop,policy,SCREEN_CAPABILITY)
        reviewer=loop.registry.resolve(SCREEN_CAPABILITY).reviewer
        original=reviewer.review
        def partial(*,scope,candidate_set,query_context=None):
            _,receipt,usage=original(scope=scope,candidate_set=candidate_set,query_context=query_context)
            return build_candidate_review_v2(candidate_set_sha256=hashlib.sha256(f.canonical_json_bytes(candidate_set)).hexdigest(),
                reviewer_identity=reviewer.identity,
                items=[dict(candidate_id=c['candidate_id'],verdict=verdict,reason_code='transferable_mechanism') for c in candidate_set['candidates']],
                revision_requests=[dict(query_id=query_context[0]['query_id'],coverage_target='missing_boundary',reason_code='needs_full_text')],
                status='revision_required',reason_code='partial_materials'),receipt,usage
        reviewer.review=partial
        loop.step(created_at=f.NOW,policy_model=policy)
        advance(loop,policy,SHORTLIST_VERIFY_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        reading=next(store.read_object(r) for _,r in store.view().references('research_artifacts') if r.object_schema=='edara.reading-selection/v1')
        assert reading['unresolved_gaps'] and len(reading_ids(reading)) == len(reading['items'])
        assert all(i['verdict']==verdict for i in reading['items'])
        advance(loop,policy,FULLTEXT_ACQUIRE_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert any(n['capability_id']==FULLTEXT_ACQUIRE_CAPABILITY and n['state']=='verified' for n in read_plan(store.view())['nodes'])
        assert loop.status()['status']=='running'
        assert store.verify()['verdict']=='passed'


def test_skip_source_records_reason_without_an_empty_review_call(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_=f.setup(store,initialize=True)
        advance(loop,policy,ATOM_PLAN_CAPABILITY)
        proposer=loop.registry.resolve(ATOM_PLAN_CAPABILITY).proposer
        original=proposer.plan_atoms
        def skip(**kwargs):
            assert kwargs['scope']['planning_materials'][0]['passages']
            assignments,receipt,usage=original(**kwargs)
            return [dict(a,max_atoms=0,roles=[],reason='No new transferable mechanism in these selected passages.') for a in assignments],receipt,usage
        proposer.plan_atoms=skip
        loop.step(created_at=f.NOW,policy_model=policy)
        loop.step(created_at=f.NOW,policy_model=policy)
        attempts=[store.read_object(r) for _,r in store.view().references('action_attempts')]
        assert next(a for a in attempts if a['action_type']==ATOM_EXTRACT_CAPABILITY)['result']['reason_code']=='no_source_bound_atoms'
        assert not any(a['action_type']==ATOM_REVIEW_CAPABILITY for a in attempts)
        assert loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        assert store.verify()['verdict']=='passed'


def test_parameterized_prompt_and_changed_material_mapping_are_rejected(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_=f.setup(store,initialize=True)
        initial=loop.select_next(created_at=f.NOW,policy_model=policy)
        assert initial['policy_decision']['schema_version']=='edara.agent-policy-decision/v3'
        assert initial['policy_decision']['decision_type']=='execute_action'
        assert initial['policy_decision']['material_ids']==[]
        assert initial['selected_action']['action_id']==initial['selected_action']['capability_id']
        from edara.agent.store_v2 import ObjectRef
        initial_view=store.read_object(ObjectRef.parse(initial['policy_view_ref']))
        annotation=dict(question='Read the authorized topic',evidence_goals=['scope'],
                        priorities=['source_grounding'],strategy='Initialize the fixed task',uncertainties=[])
        selection=dict(schema_version='edara.agent-skill-selection/v1',
                       capability_id=initial['selected_action']['capability_id'],
                       reason_code=initial['policy_decision']['reason_code'],material_ids=[],research_intent=annotation)
        assert validate_policy_decision_v2(selection,view=initial_view)==initial['policy_decision']
        assert selection['research_intent']==annotation
        with pytest.raises(ArtifactValidationError,match='cannot select materials'):
            validate_policy_decision_v2(dict(selection,material_ids=['invented']),view=initial_view)
        with pytest.raises(ArtifactValidationError,match='Only planning or evidence admission'):
            validate_policy_decision_v2(dict({k:v for k,v in initial['policy_decision'].items() if k!='add_nodes'},research_intent=annotation),view=initial_view)
        loop.step(created_at=f.NOW,policy_model=policy)
        turn=loop.select_next(created_at=f.NOW,policy_model=policy)
        from edara.agent.store_v2 import ObjectRef
        view=store.read_object(ObjectRef.parse(turn['policy_view_ref']))
        assert all(a['action_id']==a['capability_id'] for a in view['legal_actions'])
        system,prompt=policy_messages(view)
        assert 'Do not emit decision_type, selected_action_id, add_nodes' in prompt and 'ALWAYS exactly "edara.agent-policy-decision/v2"' not in prompt
        raw={k:v for k,v in turn['policy_decision'].items() if k!='add_nodes'}
        assert validate_policy_decision_v2(raw,view=view)==turn['policy_decision']
        with pytest.raises(ArtifactValidationError,match='unknown Skill'):
            validate_policy_decision_v2(dict(raw,selected_action_id=raw['selected_action_id']+'-typo'),view=view)
        semantic=dict(raw,research_intent={k:v for k,v in raw['research_intent'].items() if k not in {'schema_version','intent_id'}})
        assert validate_policy_decision_v2(semantic,view=view)==turn['policy_decision']
        skill=dict(schema_version='edara.agent-skill-selection/v1', capability_id=turn['selected_action']['capability_id'],
                   reason_code=raw['reason_code'],material_ids=raw['material_ids'],research_intent=semantic['research_intent'])
        assert validate_policy_decision_v2(skill,view=view)==turn['policy_decision']
        with pytest.raises(ArtifactValidationError):
            validate_policy_decision_v2(dict(skill,decision_type='propose_plan_delta'),view=view)
        changed=copy.deepcopy(view)
        changed['materials'][0]['binding']['dependencies']=['future-node']
        with pytest.raises(ArtifactValidationError,match='identity'):
            validate_policy_decision_v2(raw,view=changed)


def test_model_allocation_and_low_relevance_survive_actual_skills(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_=f.setup(store,initialize=True)
        advance(loop,policy,ATOM_PLAN_CAPABILITY)
        proposer=loop.registry.resolve(ATOM_PLAN_CAPABILITY).proposer
        original=proposer.plan_atoms
        def allocate(**kwargs):
            materials=kwargs['scope']['planning_materials']
            assert len(materials)>=2 and all(m['title'] and m['passages'] for m in materials)
            assert 'existing_atoms' in kwargs['scope']
            rows,receipt,usage=original(**kwargs)
            return [dict(a,max_atoms=6 if i==0 else 1,
                reason='Weak topic match but valuable transferable mechanism.' if i==0 else 'Peripheral evaluation detail needs only targeted extraction.') for i,a in enumerate(rows)],receipt,usage
        proposer.plan_atoms=allocate
        original_extract=proposer.extract_atoms
        def extract(**kwargs):
            return [replace(batch, rows=[dict(a, topic_relevance='low', transfer_value='high')
                                         for a in batch.rows]) for batch in original_extract(**kwargs)]
        proposer.extract_atoms=extract
        loop.step(created_at=f.NOW,policy_model=policy)
        plans=[store.read_object(r) for _,r in store.view().references('research_artifacts') if r.object_schema=='edara.atom-extraction-plan/v3']
        assert sorted(a['max_atoms'] for a in plans[0]['assignments'])==[1,6]
        advance(loop,policy,ATOM_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        atoms=next(store.read_object(r)['atoms'] for _,r in store.view().references('research_artifacts') if r.object_schema=='edara.technical-atom-set/v3')
        assert len(atoms)==2  # Planned upper bounds are not mandatory output counts.
        assert all(a['technical_atom']['topic_relevance']=='low' for a in atoms)
        assert store.verify()['verdict']=='passed'


def test_three_searches_merge_in_one_selected_skill_execution(tmp_path):
    from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY, IDENTITY_MERGE_CAPABILITY
    from edara.agent.research_capability_routing import outputs_by_node
    from edara.agent.native_routing import native_routing_context
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_=f.setup(store,initialize=True)
        proposer=loop.registry.resolve(QUERY_PLAN_CAPABILITY).proposer
        original=proposer.plan_queries
        def three(**kwargs):
            rows,receipt,usage=original(**kwargs)
            return [*rows,dict(rows[0],text='transferable contraction boundary',purpose='boundary_condition')],receipt,usage
        proposer.plan_queries=three
        turn=advance(loop,policy,IDENTITY_MERGE_CAPABILITY)
        node=next(n for n in read_plan(store.view())['nodes'] if n['node_id']==turn['selected_action']['plan_node_id'])
        assert len(node['dependencies'])==3
        loop.step(created_at=f.NOW,policy_model=policy)
        output=outputs_by_node(native_routing_context(store.view()).store)[node['node_id']]
        merged=loop.registry.resolve(IDENTITY_MERGE_CAPABILITY).workspace.read_json(output['candidate_set_sha256'])
        assert len(merged['source_receipt_sha256'])==3
        assert store.verify()['verdict']=='passed'


def test_overlapping_reading_sets_and_multiple_sections_keep_selected_sources(tmp_path):
    from edara.agent.research_evidence_skills import IDENTITY_MERGE_CAPABILITY, PDF_PARSE_CAPABILITY, PASSAGE_RANK_CAPABILITY
    from edara.agent.research_capability_routing import outputs_by_node
    from edara.agent.native_routing import native_routing_context
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transport,_,_=f.setup(store,initialize=True)
        advance(loop,policy,SHORTLIST_VERIFY_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        def prefer(capability):
            return lambda view,default: next((a for a in view['legal_actions']
                if a['action_type']=='propose_plan_delta' and a['capability_id']==capability),default)
        # A second reviewed collection deliberately overlaps the first.
        for capability in (IDENTITY_MERGE_CAPABILITY,SCREEN_CAPABILITY,SHORTLIST_VERIFY_CAPABILITY):
            transport.choose_action=prefer(capability)
            advance(loop,policy,capability)
            loop.step(created_at=f.NOW,policy_model=policy)
        expected={}
        def choose_sources(view,default):
            entries=[m for m in view['materials'] if m['capability_id']==FULLTEXT_ACQUIRE_CAPABILITY]
            from itertools import combinations
            pair=next((a,b) for a,b in combinations(entries,2)
                if a['binding']['dependencies']!=b['binding']['dependencies']
                and a['binding']['material_ids']!=b['binding']['material_ids'])
            chosen=[m['material_id'] for m in pair]
            for m in pair:
                node=m['binding']['dependencies'][0]
                expected[m['binding']['material_ids'][0]]=outputs_by_node(native_routing_context(store.view()).store)[node]['shortlist_sha256']
            assert len(chosen)==2
            return next(a for a in view['legal_actions'] if a['capability_id']==FULLTEXT_ACQUIRE_CAPABILITY) | {'_material_ids':chosen}
        transport.choose_action=choose_sources
        loop.step(created_at=f.NOW,policy_model=policy)
        transport.choose_action=None
        advance(loop,policy,PDF_PARSE_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        plans=[store.read_object(r) for _,r in store.view().references('research_artifacts')
               if r.object_schema=='edara.fulltext-acquisition-plan/v1']
        assert {p['candidate_id']:p['shortlist_sha256'] for p in plans}==expected
        def sections(view,default):
            entries=[m for m in view['materials'] if m['capability_id']==PASSAGE_RANK_CAPABILITY and m['binding']['material_ids']]
            assert len(entries)>=2
            return next(a for a in view['legal_actions'] if a['capability_id']==PASSAGE_RANK_CAPABILITY) | {'_material_ids':[m['material_id'] for m in entries]}
        transport.choose_action=sections
        loop.step(created_at=f.NOW,policy_model=policy)
        transport.choose_action=None
        advance(loop,policy,ATOM_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        plans=[store.read_object(r) for _,r in store.view().references('research_artifacts') if r.object_schema=='edara.atom-extraction-plan/v3']
        assert len(plans)==1 and len(plans[0]['reading_selections_sha256'])==2
        assert {a['candidate_id'] for a in plans[0]['assignments']}==set(expected)
        assert store.verify()['verdict']=='passed'
