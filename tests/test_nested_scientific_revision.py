"""Pending experiment obligations survive an actual upstream scientific repair."""
import json
import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_proposal_parts_v5_native import configure_owned, bind_owned
from test_experiment_commitment import commitment
from test_research_revision import method_producer
from edara.agent import research_revision as revision
from edara.agent.execution_state import read_skill_executions
from edara.agent.store_v2 import ObjectRef, StateStoreError


@pytest.mark.parametrize("method_format_failure", [False, True])
def test_native_pending_experiment_escalates_and_returns_without_false_completion(tmp_path, monkeypatch, method_format_failure):
    configure_owned(monkeypatch)
    fail = [False]
    def fault(node, request, payload):
        if fail[0] and node == 'analysis':
            payload.clear()
            payload['scientific_revision_required'] = 'Define the observation unit in the upstream method before revising this experiment.'
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_owned(loop, transports, monkeypatch, fault=fault)
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        assert loop.run(clock=lambda: f.NOW, policy_model=policy)['status'] == 'completed'
        original = next(e for e in read_skill_executions(store.view())
            if e['skill_invocation']['capability_id'] == 'proposal.experiment.design')
        target = original['skill_result']['outputs']['experiment_plan_sha256']
        parent = revision.apply(store, expected=store.head(), target=target,
            instructions='Preserve counterevidence, define repetitions and retain all original goals.', created_at=f.NOW)['request']
        saved_parent = store.view().reference('revision_requests', parent['request_id'])
        before = dict(store.view().references('executions'))
        fail[0] = True
        policy.transport.preferred_prefix = 'node-revision-'
        loop.resume(created_at=f.NOW)
        advance_to(loop, policy, 'proposal.experiment.design')
        # Simulate interruption after the paid failure, before the append-only handoff.
        record = revision.record_pending_autonomous_request
        with monkeypatch.context() as local:
            local.setattr(revision, 'record_pending_autonomous_request', lambda *a, **k: False)
            loop.step(created_at=f.NOW, policy_model=policy)
        calls = dict(store.view().references('model_calls'))
        assert record(store, created_at=f.NOW)
        assert dict(store.view().references('model_calls')) == calls
        assert not record(store, created_at=f.NOW)
        assert len(revision.pending_requests(store.view())) == 2
        child, = revision.active_requests(store.view())
        assert child['schema_version'] == revision.NESTED_SCHEMA
        assert child['parent_ref'] == saved_parent.as_dict()
        assert parent['instructions'] in child['instructions']
        assert store.view().get('revision_outcomes', parent['request_id']) is None
        with pytest.raises(StateStoreError, match='already has'):
            revision.record_autonomous_request(store, ObjectRef.parse(child['origin']['feedback_ref']),
                ObjectRef.parse(child['origin']['draft_ref']), created_at=f.NOW)
        transports[0].delegate.method_extra = {'mechanism': 'Sample item clusters; keep repetitions inside each item cluster.'}
        advance_to(loop, policy, 'proposal.method.design')
        if method_format_failure:
            transports[0].delegate.method_extra['baseline_difference'] = 'x' * 4097
        loop.step(created_at=f.NOW, policy_model=policy)
        if method_format_failure:
            assert store.view().get('revision_outcomes', child['request_id']) is None
            assert store.view().get('revision_outcomes', parent['request_id']) is None
            del transports[0].delegate.method_extra['baseline_difference']
            policy.transport.preferred_prefix = 'node-repair-'
            advance_to(loop, policy, 'proposal.method.design')
            loop.step(created_at=f.NOW, policy_model=policy)
        assert store.view().get('revision_outcomes', child['request_id'])['replacements']
        assert store.view().get('revision_outcomes', parent['request_id']) is None
        assert revision.active_requests(store.view()) == [parent]
        fail[0] = False
        turn = advance_to(loop, policy, 'proposal.experiment.design')
        assert revision.node_request(store.view(), turn['selected_action']['plan_node_id']) == parent
        loop.step(created_at=f.NOW, policy_model=policy)
        outcome = store.view().get('revision_outcomes', parent['request_id'])
        assert outcome is not None
        completed = store.read_object(ObjectRef.parse(outcome['execution_ref']))
        assert completed['skill_result']['status'] == 'completed'
        assert not revision.pending_requests(store.view())
        contexts = [store.read_object(ref) for _,ref in store.view().references('contexts')]
        assert any('prior_scientific_escalations' in json.dumps(c) and parent['instructions'] in json.dumps(c)
            for c in contexts)
        assert store.read_object(saved_parent) == parent
        assert all(store.view().reference('executions', k) == ref for k,ref in before.items())
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


from types import SimpleNamespace
from edara.agent.store_v2 import digest


def ancestry_fixture():
    run = '00000000-0000-0000-0000-000000000001'
    def ref(name, kind='revision_request', schema=revision.SCHEMA):
        return ObjectRef(run, kind, schema, digest(name), 1)
    parent = dict(request_id='parent', schema_version=revision.SCHEMA,
        source_state_ref={'sequence':1}, execution_ref=ref('execution','skill_execution','edara.skill-execution/v2').as_dict(),
        target_ref={'sha256':'old-experiment'}, instructions='Preserve all original requirements.')
    pr = ref('parent')
    child = dict(request_id='child', schema_version=revision.NESTED_SCHEMA,
        parent_ref=pr.as_dict(), source_state_ref={'sequence':2})
    cr = ref('child',schema=revision.NESTED_SCHEMA)
    objects = {pr.sha256:parent, cr.sha256:child}
    refs = {'parent':pr,'child':cr}
    outcomes = {}
    selections = {'method':{'request_id':'child'}}
    def get(collection,key):
        return {'revision_requests':{'parent':parent,'child':child},'revision_outcomes':outcomes,
            'revision_selections':selections}.get(collection,{}).get(key)
    def reference(collection,key):
        return refs.get(key) if collection=='revision_requests' else outcomes.get(key) if collection=='revision_outcomes' else None
    view = SimpleNamespace(get=get,reference=reference,read_object=lambda r:objects[r.sha256],
        references=lambda c:list(refs.items()) if c=='revision_requests' else [])
    return view,parent,child,outcomes,selections


@pytest.mark.parametrize('complete,expected', [(False,'child'),(True,'parent')])
def test_downstream_ownership_returns_to_unresolved_parent(monkeypatch, complete, expected):
    from edara.agent import plan_state
    view,parent,child,outcomes,_ = ancestry_fixture()
    if complete: outcomes['child'] = {'actual':'method execution'}
    monkeypatch.setattr(plan_state,'read_plan',lambda _: {'nodes':[
        {'node_id':'experiment','dependencies':['method']},{'node_id':'method','dependencies':[]}]})
    assert revision.node_request(view,'experiment')['request_id'] == expected
    assert parent in revision.pending_requests(view)
    assert revision.active_requests(view) == [parent if complete else child]


@pytest.mark.parametrize('unrelated', [False,True])
def test_child_preserves_priority_over_unexecuted_old_review(monkeypatch, unrelated):
    from edara.agent import execution_state,turn_state
    view,parent,child,_,_ = ancestry_fixture()
    plan={'nodes':[{'node_id':'old-review','state':'ready'}, {'node_id':'method','state':'ready'}]}
    monkeypatch.setattr(turn_state,'pending_turn',lambda _:None)
    monkeypatch.setattr(revision,'preview',lambda *a,**kw:{'impact':{'invalidated_nodes':['old-review']}})
    monkeypatch.setattr(revision,'read_skill_execution',lambda *a:{'skill_invocation':{'invocation_id':'old'}})
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda _:[])
    monkeypatch.setattr(revision,'node_request',lambda *a:dict(request_id='other') if unrelated else child)
    result=revision.prioritized_request(SimpleNamespace(store=SimpleNamespace(view=view)),plan)
    if unrelated:
        assert result is None
    else:
        assert result['request'] == parent
        assert result['held_nodes'] == ['old-review']


def test_unrelated_failure_cannot_create_child_of_existing_request(monkeypatch):
    view,parent,_,_,_=ancestry_fixture()
    monkeypatch.setattr(revision,'pending_requests',lambda _:[parent])
    monkeypatch.setattr(revision,'invocation_request',lambda *a:dict(request_id='other'))
    view.read_object=lambda _: {'invocation':{'invocation_id':'other','capability_id':'proposal.experiment.design'}}
    with pytest.raises(StateStoreError,match='sole unresolved'):
        revision._escalation_parent(view, {'prepared_ref':parent['execution_ref']})


def test_method_format_repair_preserves_candidate_and_reports_actual_limits():
    from edara.agent.output_feedback import corrected_output_prompt
    candidate = {'baseline_difference': 'x' * 4097, 'formalism': 'Full scientific definition.'}
    prompt = corrected_output_prompt('{}', dict(feedback_id='f', errors={'response':'invalid'},
        field=None, capability_id='proposal.method.design'), {'research_intent':{}}, 'proposer', previous=candidate)
    correction = json.loads(prompt.split('<output_correction>')[1].split('</output_correction>')[0])
    assert correction['previous_output'] == candidate
    assert correction['method_field_constraints']['text_max_characters']['baseline_difference'] == 4096
    assert correction['method_field_constraints']['text_max_characters']['formalism'] == 65536
    assert 'Do not delete scientific' in correction['instruction']


@pytest.mark.parametrize('owner_kind', ['parent', 'child', 'unrelated'])
def test_priority_menu_includes_only_bound_revision_repairs(monkeypatch, owner_kind):
    from edara.agent import research_kernel, output_feedback, parameterized_planning, atomization_planning
    view, parent, child, _, _ = ancestry_fixture()
    context = SimpleNamespace(store=SimpleNamespace(view=view))
    kernel = research_kernel.ResearchEvidenceAgentKernel(context)
    monkeypatch.setattr(kernel, '_prioritized_revision_enabled', lambda: True)
    monkeypatch.setattr(revision, 'supplementing', lambda _: False)
    monkeypatch.setattr(revision, 'prioritized_request', lambda *a: dict(request=parent, repair_nodes=[]))
    monkeypatch.setattr(revision, 'choices', lambda _: [])
    owner = {'parent':parent, 'child':child, 'unrelated':dict(request_id='unrelated')}[owner_kind]
    monkeypatch.setattr(revision, 'feedback_request', lambda *a: owner)
    monkeypatch.setattr(output_feedback, 'repair_choices', lambda _: [dict(action_type='propose_plan_delta',
        capability_id='proposal.method.design', plan_node_id='repair', description='repair')])
    monkeypatch.setattr(atomization_planning, 'selected_materials', lambda _: ['repair:feedback'])
    monkeypatch.setattr(parameterized_planning, 'catalogue', lambda choices: (list(choices), []))
    monkeypatch.setattr(research_kernel, 'derive_research_obligation_state', lambda _: {})
    monkeypatch.setattr(research_kernel, 'obligation_state_sha256', lambda _: '0'*64)
    turn = kernel.prepare_revision_turn({'nodes':[dict(node_id='old-review', state='ready')]})
    assert any(a['capability_id']=='proposal.method.design' for a in turn.legal_actions) == (owner_kind!='unrelated')


@pytest.mark.parametrize('complete,expected', [(False,'child'), (True,'parent')])
def test_descendant_of_format_repair_retains_revision_owner(monkeypatch, complete, expected):
    from edara.agent import plan_state
    view,parent,child,outcomes,_ = ancestry_fixture()
    original_get = view.get
    view.get = lambda c,k: ({'feedback_id':'bad'} if (c,k)==('repair_requests','repair') else
        {'prepared_ref':parent['execution_ref']} if (c,k)==('output_feedback','bad') else original_get(c,k))
    original_read = view.read_object
    view.read_object = lambda r: ({'invocation':{'plan_node_id':'method'}}
        if r.sha256 == parent['execution_ref']['sha256'] else original_read(r))
    if complete: outcomes['child'] = {'actual':'repaired method execution'}
    monkeypatch.setattr(plan_state,'read_plan',lambda _: {'nodes':[
        {'node_id':'experiment','dependencies':['repair']},
        {'node_id':'repair','dependencies':[]}, {'node_id':'method','dependencies':[]}]})
    assert revision.node_request(view,'experiment')['request_id'] == expected
    assert parent in revision.pending_requests(view)
