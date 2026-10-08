"""Terminal work releases unused native options; live work keeps its ownership."""
from types import SimpleNamespace
import pytest
from edara.agent import research_revision as revision


@pytest.mark.parametrize('state,enabled,expected', [('failed', True, True),
    ('rejected', True, True), ('ready', True, False), ('verified', True, False), ('failed', False, False)])
def test_failed_selection_does_not_hide_other_revision_or_material_routes(monkeypatch, state, enabled, expected):
    request = dict(request_id='revision-fixture', instructions='Resolve the specified unit ambiguity.',
        execution_ref='original', consumer=dict(dependencies=['source']))
    selected = 'node-revision-fixture-method'
    nodes = [dict(node_id='source', state='verified', dependencies=[]),
        dict(node_id='old', state='verified', dependencies=['source']),
        dict(node_id=selected, state=state, dependencies=['source'])]
    view = SimpleNamespace(references=lambda c: [(selected, 'selection')] if c == 'revision_selections' else [],
        read_object=lambda ref: dict(request_id=request['request_id']),
        get=lambda c,k: dict(request_id=request['request_id']) if c == 'revision_selections' and k == selected else None)
    monkeypatch.setattr(revision, 'ObjectRef', SimpleNamespace(parse=lambda ref: ref))
    monkeypatch.setattr(revision, 'active_requests', lambda v: [request])
    monkeypatch.setattr(revision, 'read_skill_execution', lambda *a: dict(
        skill_invocation=dict(plan_node_id='old', capability_id='proposal.design.revise')))
    monkeypatch.setattr('edara.agent.plan_state.read_plan', lambda v: dict(nodes=nodes))
    monkeypatch.setattr('edara.agent.resume_state.continuation_enabled', lambda v: enabled)
    acquisition = dict(capability_id='literature.query.plan', plan_node_id='query', description='Existing bound query.')
    monkeypatch.setattr('edara.agent.discovery_planning.choices', lambda *a, **kw: [acquisition])
    options = revision.choices(SimpleNamespace(store=SimpleNamespace(view=view)))
    assert bool(options) is expected
    if expected:
        assert {r['plan_node_id'] for r in options} == {'node-revision-fixture-narrow', 'node-revision-fixture-experiment', 'query'}
        assert selected not in {r['plan_node_id'] for r in options}
        assert 'supplement:revision-fixture' in options[-1]['description']


def test_successor_cannot_complete_parent_with_unrelated_output(monkeypatch):
    from edara.agent import work_successor
    request = dict(request_id='parent')
    call = dict(invocation_id='child', plan_node_id='child', capability_id='proposal.design.revise', inputs={'source':'a'})
    result = dict(status='completed', outputs={'other_sha256':'b'*64}, output_artifact_sha256=['b'*64])
    monkeypatch.setattr(revision, 'read_skill_execution', lambda *a: dict(skill_invocation=call,skill_result=result))
    monkeypatch.setattr(revision, 'invocation_request', lambda *a: request)
    monkeypatch.setattr(work_successor, 'for_node', lambda *a: dict(binding=dict(
        capability_id=call['capability_id'],inputs=call['inputs'],required_outputs=['revision_sha256'])))
    view = SimpleNamespace(reference=lambda *a: None)
    assert revision.derive_outcome(view, 'execution') is None


def test_delivery_segment_price_includes_generation_repair_and_transfer(monkeypatch):
    from edara.agent import proposal_delivery_budget as budget
    from edara.agent import model_budget_state, work_continuation, output_context
    from test_proposal_delivery_admission import prompt
    import json
    body = json.loads(prompt()); body['inputs']['composition'].update(
        implementation='proposal-parts/v10', delivery_profile=budget.PROFILE)
    identity = dict(adapter_id='test',model_id='m',provider_endpoint_id='fixture')
    monkeypatch.setattr(output_context,'scientific_prompt',lambda *a:json.dumps(body))
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda v:dict(roles=dict(proposer=dict(
        identity=identity,base_url='https://fixture.invalid',request_input_token_bound=1000))))
    monkeypatch.setattr(work_continuation,'_config',lambda v:dict(billing_policy=dict(pricing=[dict(
        base_url='https://fixture.invalid',model='m',input_microusd_per_million_tokens=1000000,
        output_microusd_per_million_tokens=2000000)])))
    request=dict(operation_id='inv:model:proposer:0',model_identity=identity,
        parameters=dict(max_tokens=200,temperature=0.5,request_options={'stream':True}))
    facts=budget.facts(None,request)
    assert facts['cost_upper_microusd']==4200
    smaller=dict(facts,parameters=dict(facts['parameters'],max_tokens=100))
    assert budget.compatible(facts,smaller)
    changed=dict(facts,parameters=dict(facts['parameters'],request_options={'stream':False}))
    assert not budget.compatible(facts,changed)


def test_successor_identity_survives_ordering_and_dependency_drift_is_rejected(monkeypatch):
    from edara.agent import work_successor as successor, review_cycle
    from edara.agent.store_v2 import StateStoreError
    from copy import deepcopy
    binding = dict(source_execution_ref={'sha256': 'a' * 64},
        capability_id='proposal.experiment.design', inputs={'a': 1, 'b': 2},
        delivery_profile=successor.PROFILE, dependencies=['source'],
        dependency_refs={'source': {'sha256': 'b' * 64}})
    ordered = deepcopy(binding); ordered['inputs'] = {'b': 2, 'a': 1}
    assert successor.identity(binding) == successor.identity(ordered)
    changed = deepcopy(binding); changed['inputs']['b'] = 3
    assert successor.identity(changed) != successor.identity(binding)
    assert successor.identity(binding) == successor.identity(ordered)  # A -> B -> A
    node = dict(node_id='child', capability_id=binding['capability_id'], dependencies=['source'])
    monkeypatch.setattr(successor, 'for_node', lambda *args: {'binding': binding})
    monkeypatch.setattr('edara.agent.plan_state.read_plan', lambda v: {'nodes': [
        dict(node_id='source', state='verified'), node]})
    monkeypatch.setattr(review_cycle, 'dependency_refs', lambda *args: binding['dependency_refs'])
    assert successor.inputs(None, node) == binding['inputs']
    monkeypatch.setattr(review_cycle, 'dependency_refs', lambda *args: {'source': {'sha256': 'c' * 64}})
    with pytest.raises(StateStoreError, match='recursive dependency'):
        successor.inputs(None, node)
