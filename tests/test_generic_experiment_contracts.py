from copy import deepcopy

import pytest

from edara.errors import ArtifactValidationError
from edara.agent.execution_preflight import execution_preflight
from edara.agent.proposal_composition import CompositeOutputExhausted
from edara.agent.subject_api import validate_collection_plan
from test_agent_proposal_composition import setup
from test_subject_api import _store, _collection_fixture, _collection_plan, CollectionPort


def parts_v2(*, fault=None):
    def adapt(node, request, payload):
        if node == 'protocol':
            protocol = payload['protocol']
            protocol.update(schema_version='edara.subject-api-experiment/v2', response_fields=['judgment'])
            for row in protocol['conditions']:
                row.pop('instruction')
                row.update(agent_ids=[a['agent_id'] for a in protocol['agents']], protocol='independent', rounds=1)
        return fault(node, request, payload) if fault else None
    result = setup(fault=adapt)
    result[3].parts_version = 'v2'
    return result


def test_v2_assembly_owns_frozen_definitions_and_keeps_actual_receipts():
    _, original, model, port, args = parts_v2()
    result = port.design_experiment_parts(**args)
    assert result.composition['implementation'] == 'proposal-parts/v2'
    assert len(result.receipts) == len(model.requests)
    condition = result.payload['subject_api']['conditions'][0]
    assert condition['instruction'] == original['subject_api']['conditions'][0]['instruction']
    assert condition['agent_ids'] == ['agent-one']
    assert result.payload['subject_api']['response_fields'] == ['judgment']
    assert not any(row['extra'] for row in result.composition['attempts'])


def test_invalid_identifier_fails_at_first_owner_before_protocol():
    def fault(node, request, payload):
        if node == 'core':
            payload['scientific_manifest']['conditions'][0]['condition_id'] = 'Invalid_ID'
    _, _, model, port, args = parts_v2(fault=fault)
    with pytest.raises(CompositeOutputExhausted) as error:
        port.design_experiment_parts(**args)
    assert len(model.requests) == 3
    assert all(row['inputs']['composition']['node_id'] == 'core' for row in model.requests)
    diagnostic = model.requests[-1]['inputs']['previous_error']['diagnostic']
    assert 'scientific_manifest.conditions.condition_id' in diagnostic
    assert 'Invalid_ID' in diagnostic and '[a-z0-9_-]' in diagnostic


@pytest.mark.parametrize('shared', [False, True])
@pytest.mark.parametrize('purpose', ['Classify documents into categories.', 'Compare numerical estimates.'])
def test_preflight_matches_actual_mixed_roster_collection(tmp_path, shared, purpose, monkeypatch):
    # This isolated Skill fixture has no task/config authority; prices are deliberately unavailable.
    monkeypatch.setattr('edara.agent.execution_preflight.frozen_subject_config', lambda view: None)
    plan = _collection_plan(schema_version='edara.subject-api-experiment/v2',
        response_fields=['risk_score'], prompt_template=purpose, shared_initial_judgments=shared,
        conditions=[dict(condition_id='individual', instruction='Independent response.',
                         protocol='independent', rounds=1, agent_ids=['analyst']),
                    dict(condition_id='joint', instruction='Exchange and revise.',
                         protocol='synchronous', rounds=2, agent_ids=['analyst', 'critic'])], repetitions=2)
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, invocation = _collection_fixture(store, plan, port)
        card = workspace.read_json(invocation['inputs']['execution_card_sha256'])
        preview = execution_preflight(card)
        result = skill.execute(invocation)
        collected = workspace.read_json(result['outputs']['collection_sha256'])
        assert preview['observation_count'] == len(collected['responses']) == 10
        assert preview['unique_request_count'] == len(port.calls) == (8 if shared else 10)
        assert collected['status'] == 'complete'
        assert all(row['agent_id'] == 'analyst' for row in collected['responses'] if row['condition_id'] == 'individual')
        assert preview['cost_is_guarantee'] is False
        from edara.agent.subject_grid import observation_grid,request_identity
        grid=observation_grid(items=[r['item_id'] for r in plan['items']],
            conditions=[dict(r,rounds=r.get('rounds',plan['rounds'])) for r in plan['conditions']],
            agents=[r['agent_id'] for r in plan['agents']],repetitions=plan['repetitions'])
        keys={request_identity(row,shared_initial_judgments=plan['shared_initial_judgments']) for row in grid}
        reused=execution_preflight(card,reusable_request_keys=sorted(keys)[:2])
        assert reused['observation_count']==preview['observation_count']
        assert reused['reusable_request_count']==2
        assert reused['new_request_count']==preview['unique_request_count']-2
        store.verify()


def test_condition_subset_is_versioned_and_rejects_unknown_duplicate_agents():
    plan = _collection_plan()
    plan['conditions'][0]['agent_ids'] = ['analyst']
    with pytest.raises(ArtifactValidationError, match='fields differ'):
        validate_collection_plan(plan)
    plan.update(schema_version='edara.subject-api-experiment/v2', response_fields=['judgment'])
    validate_collection_plan(plan)
    for bad in ([], ['unknown'], ['analyst', 'analyst']):
        plan['conditions'][0]['agent_ids'] = bad
        with pytest.raises(ArtifactValidationError, match='agent_ids'):
            validate_collection_plan(plan)


def test_preflight_exposes_generic_analysis_input_and_parameter_gaps():
    _, _, _, port, args = parts_v2()
    experiment = port.design_experiment_parts(**args).payload
    from test_api_analysis import native_plan
    experiment['analysis_plan'] = native_plan()
    experiment['subject_api']['response_fields'] = ['different_field']
    experiment['subject_api']['prompt_template'] = 'Use {threshold} to classify the supplied case.'
    preview = execution_preflight(experiment)
    kinds = {row['kind'] for row in preview['issues']}
    assert 'analysis_input_not_produced' in kinds
    assert 'unresolved_prompt_parameters' in kinds
    assert preview['estimated_new_cost_microusd'] is None
    with pytest.raises(ArtifactValidationError, match='outside'):
        execution_preflight(experiment, reusable_request_keys=[('unrelated', 'c', 0, 'a', 0)])


def test_linked_revision_rejects_invalid_shared_identity_before_protocol():
    from edara.agent.proposal_composition import scientific_manifest_from_base
    artifacts, experiment, model, port, _ = parts_v2()
    scientific = scientific_manifest_from_base(experiment)
    scientific['conditions'][0]['condition_id'] = 'Invalid_ID'
    model.manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['subject_api']),
        responses=[dict(issue_id='issue-1', response='Change the condition.')],
        reason='A revised protocol.', scientific_manifest=scientific)
    with pytest.raises(CompositeOutputExhausted):
        port.revise_linked_parts(candidate=artifacts['candidate'], method=artifacts['method'],
            experiment=experiment, issues=[dict(issue_id='issue-1')], strategy='revise_experiment')
    assert len(model.requests) == 3
    assert all(row['inputs']['composition']['node_id'] == 'revision_manifest' for row in model.requests)
    assert 'Invalid_ID' in model.requests[-1]['inputs']['previous_error']['diagnostic']


def test_collection_cannot_shrink_roster_before_sending_and_claim_complete(tmp_path, monkeypatch):
    monkeypatch.setattr('edara.agent.execution_preflight.frozen_subject_config', lambda view: None)
    import edara.agent.subject_api_skills as skills
    from edara.agent.store_v2 import StateStoreError
    plan = _collection_plan(schema_version='edara.subject-api-experiment/v2', response_fields=['risk_score'],
        conditions=[dict(condition_id='joint', instruction='Independently respond.',
            agent_ids=['analyst', 'critic'])])
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, invocation = _collection_fixture(store, plan, port)
        original_validation = skills.validate_collection_plan
        def faulty_collector(value):
            checked = deepcopy(original_validation(value))
            checked['conditions'][0]['agent_ids'] = ['analyst']
            return checked
        # Simulate an implementation bug before dispatch, not deletion of a sent call.
        monkeypatch.setattr(skills, 'validate_collection_plan', faulty_collector)
        # The audit must use the contract module's validator, not the collector alias.
        with pytest.raises(StateStoreError, match='frozen execution card'):
            skill.execute(invocation)
        assert len(port.calls) == 1
        assert all(call['messages'] for call in port.calls)


def test_revision_and_preflight_reject_unavailable_subject_port():
    artifacts, experiment, model, port, _ = parts_v2()
    model.manifest=dict(changed_fields=dict(hypothesis=[],method=[],experiment=['subject_api']),
        responses=[dict(issue_id='issue-1',response='Update the protocol.')],reason='Review the protocol.')
    with pytest.raises(CompositeOutputExhausted):
        port.revise_linked_parts(candidate=artifacts['candidate'],method=artifacts['method'],
            experiment=experiment,issues=[dict(issue_id='issue-1')],strategy='revise_experiment',
            subject_api_catalog=[dict(port='authorized-only')])
    assert 'unavailable port' in model.requests[-1]['inputs']['previous_error']['diagnostic']
    from test_subject_api import _subject_runtime_config
    from edara.agent.subject_api import SUBJECT_CATALOG_SCHEMA
    report=execution_preflight(experiment,subject_config=dict(schema_version=SUBJECT_CATALOG_SCHEMA,
        ports={'authorized-only':_subject_runtime_config()}))
    assert any(row['kind']=='subject_port_unavailable' and row['blocks']=='design' for row in report['issues'])


def test_core_feedback_names_extra_field_and_wrong_target_without_topic_rules():
    def fault(node, request, payload):
        if node != 'core':
            return
        attempt = request['inputs']['composition']['attempt']
        if attempt == 1:
            payload['schema_version'] = 'invented-full-artifact/v1'
        elif attempt == 2:
            message = request['inputs']['previous_error']['diagnostic']
            assert "extra fields: ['schema_version']" in message and 'Missing fields: []' in message
            payload['execution_target'] = 'subject_api:arbitrary-provider'
        else:
            message = request['inputs']['previous_error']['diagnostic']
            assert 'subject_api:arbitrary-provider' in message and "'subject_api' or 'local_code'" in message
    _, _, model, port, args = parts_v2(fault=fault)
    result = port.design_experiment_parts(**args)
    core = [row for row in result.composition['attempts'] if row['node_id'] == 'core']
    assert [row['status'] for row in core] == ['invalid', 'invalid', 'completed']
    assert result.composition['extra_attempts'] == 2
    assert result.payload['execution_target'] == 'subject_api'
    assert 'schema_version only where' in model.requests[0]['instruction']
    assert 'schema_version' not in model.requests[0]['output_contract']['exact_fields']
    assert 'Exactly subject_api or local_code.' in model.requests[0]['output_contract']['execution_target']
    assert result.payload['subject_api']['schema_version'] == 'edara.subject-api-experiment/v2'
