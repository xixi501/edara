"""Prospective representation preserves science, authority and bounded work."""
from copy import deepcopy
import json
import pytest
from edara.agent.store_v2 import StateStoreError
from edara.agent.proposal_parts_v10 import projected_inputs
from edara.agent.proposal_composition import validate_composition
from edara.agent.work_successor import PROFILE
from test_full_input_design import full_parts


def test_literal_complete_material_and_composition():
    experiment, model, port, args, calls = full_parts()
    port.parts_version = 'v10'
    model.delivery_profile = lambda: PROFILE
    result = port.design_experiment_parts(**args)
    assert result.payload['procedures'] == experiment['procedures']
    assert not calls
    assert result.composition['schema_version'] == 'edara.proposal-composition/v7'
    validate_composition(result.composition)
    for record, _ in model.drafts:
        authority = record['authority_inputs']
        assert projected_inputs(authority) == authority
        assert record['contract_version'] == 'edara.proposal-part-contract/v8'
        broken = deepcopy(authority)
        broken['composition'].pop('work_progress')
        with pytest.raises(StateStoreError):
            projected_inputs(broken)


def test_schema_feedback_names_nested_field_and_keeps_old_validator():
    from edara.agent.probability_analysis import validate_authoring_shape, SCHEMA
    from edara.agent.proposal_part_contract import PartContractError
    value = dict(schema_version=SCHEMA, input_field='model_content.probability',
        population=[dict(item_id='a', outcome=None, generative_probability='unknown')],
        analyses=[], outputs=[])
    with pytest.raises(PartContractError) as caught:
        validate_authoring_shape(value)
    paths = {i['path'] for i in caught.value.issues}
    assert '/analysis_plan/oracle_parameters/population/0/outcome' in paths
    assert '/analysis_plan/oracle_parameters/population/0/generative_probability' in paths
    assert value['population'][0]['outcome'] is None


def test_profile_allowance_keeps_old_failures_and_rejects_missing_metadata(monkeypatch):
    from test_proposal_delivery_admission import View, prompt, op
    from edara.agent.proposal_delivery_admission import admit
    from edara.agent.proposal_composition import PartCapacityUnavailable
    def new(action='generate'):
        body = json.loads(prompt(action=action))
        body['inputs']['composition'].update(implementation='proposal-parts/v10', delivery_profile=PROFILE)
        return json.dumps(body)
    view = View(monkeypatch, [(op(0), 'received', prompt()), (op(1), 'received', prompt(action='repair_format'))])
    admit(view, op(0, 'new'), new())
    view = View(monkeypatch, [(op(0, 'new'), 'received', new()), (op(1, 'new'), 'received', new('repair_format'))])
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        admit(view, op(2, 'renamed'), new('repair_format'))
    broken = json.loads(new()); broken['inputs']['composition'].pop('work_progress')
    with pytest.raises(StateStoreError):
        admit(view, op(3, 'new'), json.dumps(broken))


def test_truncated_readable_delivery_repairs_without_output_growth():
    from edara.agent.proposal_parts_v7 import authority_progress
    from edara.agent.research_work_policy import FULL_POLICY
    authority=dict(original_inputs={'source':'fixed'},dependencies={'source':'fixed'},
        composition=dict(implementation='proposal-parts/v10',node_id='core',role='proposer',
            purpose='part',requested_output_tokens=32768,work_policy=FULL_POLICY),
        previous_error=dict(status='truncated',diagnostics=[]))
    assert authority_progress(authority,'design_experiment')['action']=='repair_format/truncated'


def test_transport_replacement_is_shared_by_generation_and_repair(monkeypatch):
    from test_proposal_delivery_admission import View,prompt,op
    from edara.agent.proposal_delivery_admission import transport_allowance
    def new(action):
        body=json.loads(prompt(action=action));body['inputs']['composition'].update(
            implementation='proposal-parts/v10',delivery_profile=PROFILE)
        return json.dumps(body)
    view=View(monkeypatch,[(op(0),'received',new('generate')),(op(1),'prepared',new('repair_format'))])
    generation,repair=view.objects['call-0'],view.objects['call-1']
    assert transport_allowance(view,generation,1) is True
    assert transport_allowance(view,generation,2) is False
    generation['retry']={'index':1}
    assert transport_allowance(view,repair,1) is False


@pytest.mark.parametrize('capability,version', [
    ('proposal.experiment.design', 'v16'), ('proposal.design.revise', 'v12')])
def test_policy_after_readable_proposer_keeps_its_own_wire_binding(tmp_path, monkeypatch, capability, version):
    import control_fixture as f
    from test_agent_research_context import create, spans
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.store_v2 import StateReadView
    from edara.agent.context_encoding import LITERAL_WIRE
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))

    # NativeResearchContext is reused by the executor and Policy. A completed
    # execution's binding remains until the next skill is prepared.
    previous = 'previous-readable-execution'
    get = StateReadView.get
    def with_previous(view, collection, key):
        if (collection, key) == ('skill_invocations', previous):
            return dict(invocation=dict(capability_id=capability),
                        skill_spec=dict(skill_version=version))
        return get(view, collection, key)
    monkeypatch.setattr(StateReadView, 'get', with_previous)
    with create(tmp_path / 'run') as store:
        loop, policy, _, _, _ = f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        policy.context_factory = context
        context.bind_execution(previous)
        try:
            status = loop.step(created_at=f.NOW, policy_model=policy)
            assert status['status'] == 'running', status
            capsules = [store.read_object(ref) for _, ref in store.view().references('contexts')]
            policy_capsules = [c for c in capsules if c['role'] == 'policy']
            assert policy_capsules
            assert all(c.get('wire_encoding') != LITERAL_WIRE for c in policy_capsules)
        finally:
            context.close()
