"""Source collection and responsibility contracts for the actual dialogue path."""
from copy import deepcopy
from types import SimpleNamespace
from edara.agent.store_v2 import ObjectRef
from edara.agent import scientific_dialogue_skills as skills
from edara.agent.research_context import bound_model_input
from edara.agent.research_workspace_v2 import ResearchArtifactReadView
from edara.agent.scientific_revision import dialogue_revision_issues
from test_scientific_dialogue_evidence import fixture


def test_dialogue_actual_prompt_matches_bound_input_when_goal_is_in_inputs(monkeypatch):
    view, state, _ = fixture()
    goal = dict(schema_version='edara.research-topic-input/v2', topic='Original question')
    goal_ref = view.add('inputs', 'topic', goal)
    data = deepcopy(state['last'][2])
    basis = view.read_object(ObjectRef.parse(data['scientific_input_ref']))
    basis['sources']['goal'] = goal_ref.as_dict()
    basis['experiment_commitment'] = {'collection_call_limit':3}
    data['scientific_input_ref'] = view.add('research_artifacts', None, basis).as_dict()
    data_ref = view.add('research_artifacts', None, data)
    call = dict(invocation_id='dialogue-author', plan_node_id='node-dialogue', capability_id='science.respond',
        inputs=dict(input_sha256=data_ref.sha256, definition_sha256=data['definition_ref']['sha256']))
    view.add('skill_invocations', call['invocation_id'], dict(schema_version='fixture/prepared',invocation=call))
    monkeypatch.setattr('edara.agent.research_revision.invocation_request', lambda *_:None)
    expected = bound_model_input(view, role='proposer', invocation_id=call['invocation_id'])
    actual = skills.messages('science.respond', data, *skills._context(ResearchArtifactReadView(view).read_json, data))
    assert actual == expected[1]
    assert actual['prompt'].find('Original question') >= 0
    assert view.get('research_artifacts', goal_ref.sha256) is None
    assert goal_ref in expected[0]


def test_author_revision_keeps_latest_same_source_reviewer_owner():
    initial = [dict(code='old',owner='method')]
    current = [dict(code='direction',owner='hypothesis')]
    reviewer = (None,dict(capability='science.clarify',payload={'issues':current}),{}, {})
    author = (None,dict(capability='science.respond'),{}, {})
    foreign = (None,dict(capability='science.clarify',payload={'issues':[dict(owner='engineering')]}),{}, {})
    state = dict(active=[reviewer,author],chain=[reviewer,author,foreign])
    before = deepcopy(state)
    assert dialogue_revision_issues(state,initial) == current
    assert state == before
    assert dialogue_revision_issues(dict(active=[author],chain=[foreign,author]),initial) == initial
    empty = (None,dict(capability='science.clarify',payload={'issues':[]}),{}, {})
    assert dialogue_revision_issues(dict(active=[empty,author]),initial) == initial


def test_new_native_evidence_invalidates_old_view_and_real_downstream(monkeypatch):
    from edara.agent import research_revision as revision
    history = []
    nodes = []
    def executed(node, cap, inputs, outputs, dependencies):
        nodes.append(dict(node_id=node,capability_id=cap,state='verified',dependencies=dependencies))
        history.append(dict(skill_invocation=dict(invocation_id='inv-'+node,plan_node_id=node,capability_id=cap,inputs=inputs),
            skill_spec=dict(input_schema={key:'sha256' for key in inputs}),
            skill_result=dict(status='completed',outputs=outputs,output_artifact_sha256=list(outputs.values()))))
    executed('bind','proposal.evidence.bind',{'completion_sha256':'prior-coverage'}, {'evidence_view_sha256':'old-view'},[])
    executed('anchor','proposal.problem.anchor',{'evidence_view_sha256':'old-view'}, {'anchor_sha256':'old-anchor'},['bind'])
    executed('author','proposal.hypothesis.compose',{'anchor_sha256':'old-anchor','evidence_view_sha256':'old-view'},
        {'candidate_sha256':'old-hypothesis'},['anchor'])
    executed('method','proposal.method.design',{'candidate_sha256':'old-hypothesis','evidence_view_sha256':'old-view'},
        {'method_sha256':'old-method'},['author'])
    executed('unrelated','literature.parse',{'document_sha256':'unchanged'}, {'parsed_sha256':'retained'},[])
    nodes.append(dict(node_id='prepare',capability_id='preparation.generate',state='pending',dependencies=['method']))
    view=SimpleNamespace(reference=lambda *_:None)
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions',lambda _:history)
    monkeypatch.setattr('edara.agent.plan_state.read_plan',lambda _:{'nodes':nodes})
    monkeypatch.setattr(revision,'node_request',lambda *_:None)
    returned={'evidence_refs':['native-returned-evidence']}
    monkeypatch.setattr('edara.agent.policy_evidence_need.terminal_result',lambda *a,**k:returned)
    execution=dict(skill_invocation=dict(capability_id='evidence.coverage.inspect',plan_node_id='coverage'),
        skill_result=dict(status='completed'))
    before=deepcopy((nodes,history))
    impact=revision.supplement_impact(view,execution)
    assert set(impact['invalidated_nodes'])=={'bind','anchor','author','method','prepare'}
    assert impact['targets']==['old-view'] and 'inv-unrelated' in impact['unaffected_executions']
    assert (nodes,history)==before
    returned['evidence_refs']=[]
    assert revision.supplement_impact(view,execution) is None


def test_dialogue_commit_reads_frozen_source_collections_and_staged_outputs(monkeypatch):
    import pytest
    from edara.agent import scientific_dialogue as contract
    from edara.agent.store_v2 import CommitBatch, StateUpdate, StateStoreError

    captured, old_state, _ = fixture()
    goal = dict(schema_version='edara.research-topic-input/v2', topic='Frozen original question')
    goal_ref = captured.add('inputs', 'topic', goal)
    data = deepcopy(old_state['last'][2])
    basis = captured.read_object(ObjectRef.parse(data['scientific_input_ref']))
    basis['sources']['goal'] = goal_ref.as_dict()
    basis_ref = captured.add('research_artifacts', None, basis)
    definition = deepcopy(old_state['definition'])
    definition['input_sha256'] = basis_ref.sha256
    definition_ref = captured.add('research_artifacts', None, definition)
    review = deepcopy(old_state['review'])
    review['definition_sha256'] = definition_ref.sha256
    review_ref = captured.add('research_artifacts', None, review)
    data.update(scientific_input_ref=basis_ref.as_dict(), definition_ref=definition_ref.as_dict(),
        review_ref=review_ref.as_dict(), chain_key=contract.chain_key(basis['sources'], review['issues']))
    data_ref = captured.add('research_artifacts', None, data)
    call = dict(capability_id='science.respond', invocation_id='respond',
        source_state_ref=captured.state_ref.as_dict(),
        inputs=dict(input_sha256=data_ref.sha256, definition_sha256=definition_ref.sha256))
    payload = deepcopy(old_state['last'][1]['payload'])
    payload['responses'][0]['action'] = 'clarify'
    record = dict(schema_version=contract.RECORD, input_sha256=data_ref.sha256,
        model_receipt_sha256='c'*64, capability='science.respond', payload=payload)
    staged = {'a'*64:record, 'c'*64:dict(role='research_proposer', request_sha256='d'*64)}
    done = dict(outputs=dict(record_sha256='a'*64, passed=False), output_artifact_sha256=list(staged))
    latest = deepcopy(captured)
    latest.objects[goal_ref.sha256]['topic'] = 'Later unrelated goal'
    def at(ref):
        assert ref == captured.state_ref
        return captured
    latest.at = at
    request_ref = latest.add('research_artifacts', None,
        dict(schema_version='fixture/request', model_identity={}, messages=[]))
    model_ref = latest.add('model_calls', 'answer',
        dict(schema_version='fixture/model-call', request_ref=request_ref.as_dict()))
    batch = CommitBatch((StateUpdate('model_calls', 'answer', model_ref),))
    def read(sha):
        assert sha != goal_ref.sha256, 'Commit output reader cannot access the inputs collection.'
        return deepcopy(staged[sha]) if sha in staged else captured.get('research_artifacts', sha)
    def diagnostics(actual_definition, sources):
        assert sources['goal'] == goal and actual_definition == definition
        return []
    expected_state = dict(chain=[], rounds=0, last=None, terminal=None, reopens=None)
    def current(view, sources, actual_definition, actual_review):
        assert view is captured and sources == basis['sources']
        assert actual_definition == definition and actual_review == review
        return expected_state
    monkeypatch.setattr('edara.agent.scientific_definition.diagnostics', diagnostics)
    monkeypatch.setattr(contract, 'current', current)
    monkeypatch.setattr('edara.agent.model_transport.research_request_sha256', lambda *_:'d'*64)
    monkeypatch.setattr('edara.agent.output_composition.effective_payload', lambda *_:deepcopy(payload))
    skills.validate_execution(latest, batch, call, done, read)
    done['outputs']['passed'] = True
    with pytest.raises(StateStoreError, match='manufacture scientific approval'):
        skills.validate_execution(latest, batch, call, done, read)
