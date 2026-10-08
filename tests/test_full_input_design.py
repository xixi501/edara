"""Full source authority is retained in production procedure requests."""
from copy import deepcopy
import json
import pytest
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.proposal_parts_v9 import projected_inputs, full_binding
from edara.agent.proposal_composition import validate_composition
from edara.agent.research_work_policy import FULL_POLICY
from edara.agent.store_v2 import StateStoreError
from test_research_work_policy import development_parts


def full_parts(**kwargs):
    result = development_parts(**kwargs)
    _, model, port, _, _ = result
    port.parts_version = 'v9'
    model.research_work_policy = lambda: deepcopy(FULL_POLICY)
    port.dependency_reviewer.model.research_work_policy = lambda: deepcopy(FULL_POLICY)
    return result


def test_complete_sources_skip_dependency_calls():
    experiment, model, port, args, calls = full_parts()
    result = port.design_experiment_parts(**args)
    assert result.payload['procedures'] == experiment['procedures']
    assert not calls
    assert result.composition['schema_version'] == 'edara.proposal-composition/v6'
    validate_composition(result.composition)
    for record, _ in model.drafts:
        if not record['node_id'].startswith('procedures/'):
            continue
        authority = record['authority_inputs']
        sent = decode_inputs(projected_inputs(authority))
        assert sent == authority
        assert sent['input_selection'] == full_binding(authority)
        assert 'dependency_proofs' not in sent
        damaged = deepcopy(authority)
        damaged['input_selection']['sources'].pop()
        with pytest.raises(StateStoreError, match='full source inventory'):
            projected_inputs(damaged)


def test_capacity_splits_steps_without_removing_material():
    def fits(**request):
        logical = decode_inputs(json.loads(request['prompt'])['inputs'])
        return not logical.get('input_selection') or len(logical.get('work', [])) <= 1
    _, model, port, args, calls = full_parts(fits=fits)
    port.design_experiment_parts(**args)
    procedures = [r['authority_inputs'] for r, _ in model.drafts if r['node_id'].startswith('procedures/')]
    assert procedures and not calls
    assert all(len(p['work']) == 1 for p in procedures)
    assert all(p['input_selection'] == procedures[0]['input_selection'] for p in procedures)


def test_single_step_overflow_uses_existing_independent_projection():
    def fits(**request):
        logical = decode_inputs(json.loads(request['prompt'])['inputs'])
        return not logical.get('input_selection')
    _, model, port, args, calls = full_parts(fits=fits)
    result = port.design_experiment_parts(**args)
    assert [r['operation'] for r in calls] == ['proposal.composition.dependency_declaration',
        'proposal.composition.dependency_coverage']
    procedure = next(r for r, _ in model.drafts if r['node_id'].startswith('procedures/'))
    assert procedure['authority_inputs']['composition']['input_mode'] == 'dependency_scoped'
    assert procedure['authority_inputs']['dependency_proofs']
    validate_composition(result.composition)
