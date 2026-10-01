"""The new part contract checks public-consumer rules before identities freeze."""
from copy import deepcopy

import pytest

from edara.agent.proposal_part_contract import (
    VERSION, CORE_FIELDS, PartContractError, affected_parts, describe_part,
    diagnose_assembled, validate_assembled, validate_part,
)
from test_agent_proposal_composition import setup


def experiment(question='Does the intervention reduce error?'):
    _, value, _, _, _ = setup()
    value = deepcopy(value)
    value['research_question'] = question
    value['analysis_plan']['question'] = question
    subject = value['subject_api']
    subject['schema_version'] = 'edara.subject-api-experiment/v2'
    subject['response_fields'] = ['judgment']
    for row in subject['conditions']:
        row.update(agent_ids=['agent-one'], protocol='independent', rounds=1)
    return value


def parts(value):
    scientific = dict(conditions=[dict(condition_id=r['condition_id'], definition=r['instruction'])
        for r in value['subject_api']['conditions']],
        sampling=dict(unit_of_analysis=value['analysis_plan']['unit_of_analysis'],
            planned_item_count=len(value['subject_api']['items'])),
        measurements=[{k: r[k] for k in ('metric', 'definition')} for r in value['measurements']])
    core = {k: value[k] for k in CORE_FIELDS} | {'scientific_manifest': scientific}
    protocol = {k: deepcopy(v) for k, v in value['subject_api'].items()
        if k not in {'items', 'metrics', 'repetitions', 'stop_conditions'}}
    for row in protocol['conditions']:
        row.pop('instruction')
    item_manifest = [dict(item_id=r['item_id'], instruction=r['prompt'], ground_truth_rule='Fixed fixture truth')
        for r in value['subject_api']['items']]
    procedure_manifest = [{k: r[k] for k in ('step_id', 'operation', 'depends_on', 'outputs')}
        | dict(instruction=r['procedure']) for r in value['procedures']]
    execution = {k: value[k] for k in ('assets', 'resource_requirements', 'expected_artifacts')}
    execution['procedure_manifest'] = procedure_manifest
    return core, scientific, dict(protocol=protocol, item_manifest=item_manifest), execution


@pytest.mark.parametrize('question', [
    'Does light duration change the growth of seedlings?',
    'Does an admission policy reduce database cache latency?',
])
def test_same_contract_accepts_complete_parts_and_final_consumer_across_topics(question):
    value = experiment(question)
    core, scientific, protocol, execution = parts(value)
    snapshot = deepcopy(value)
    assert validate_part('core', core, {}) is core
    validate_part('analysis', {k: value[k] for k in ('analysis_plan', 'measurements')},
        dict(basis=value, scientific_manifest=scientific))
    validate_part('protocol', protocol, dict(basis=value, scientific_manifest=scientific,
        subject_api_catalog=['subject']))
    validate_part('items/0', {'items': value['subject_api']['items']}, {}, work=protocol['item_manifest'])
    validate_part('execution', execution, dict(design=value, scientific_manifest=scientific))
    validate_part('procedures/0', {'procedures': value['procedures']}, {}, work=execution['procedure_manifest'])
    assert validate_assembled(value) is value
    assert value == snapshot
    from edara.agent.subject_api import validate_subject_experiment
    validate_subject_experiment(value['subject_api'], proposal_contract_version=VERSION)


@pytest.mark.parametrize('field', ['independent_variables', 'dependent_variables', 'metrics', 'stop_conditions'])
def test_required_core_lists_rejected_before_freezing(field):
    core, _, _, _ = parts(experiment())
    core[field] = []
    with pytest.raises(PartContractError) as caught:
        validate_part('core', core)
    assert any(i['path'] == '/' + field and i['owner'] == 'core' for i in caught.value.issues)


@pytest.mark.parametrize('field', ['baselines', 'comparators'])
def test_exploratory_empty_lists_follow_public_conditional_rule(field):
    core, _, _, _ = parts(experiment())
    core['experiment_kind'] = 'exploratory'
    core[field] = []
    validate_part('core', core)
    core['experiment_kind'] = 'full'
    with pytest.raises(PartContractError) as caught:
        validate_part('core', core)
    assert caught.value.issues[0]['path'] == '/' + field


@pytest.mark.parametrize('bad_identifier', ['Step One', 'UPPER', '1-leading-digit'])
def test_step_identifier_uses_final_consumer_rule_before_manifest_freezes(bad_identifier):
    _, _, _, execution = parts(experiment())
    execution['procedure_manifest'][0]['step_id'] = bad_identifier
    with pytest.raises(PartContractError) as caught:
        validate_part('execution', execution)
    assert any(i['path'] == '/procedure_manifest/0/step_id' and i['owner'] == 'execution'
        for i in caught.value.issues)


def test_condition_count_and_execution_target_are_exact_public_rules():
    core, _, _, _ = parts(experiment())
    core['scientific_manifest']['conditions'] = [dict(condition_id=f'c-{i}', definition=f'Condition {i}') for i in range(64)]
    validate_part('core', core)
    core['scientific_manifest']['conditions'].append(dict(condition_id='c-64', definition='Another condition'))
    core['execution_target'] = 'subject_api:subject'
    with pytest.raises(PartContractError) as caught:
        validate_part('core', core)
    assert {i['path'] for i in caught.value.issues} >= {'/execution_target', '/scientific_manifest/conditions'}


def test_diagnostics_route_actual_assembled_failures_to_owning_parts():
    value = experiment()
    value['procedures'][0]['parameters'] = [dict(name='', value='one')]
    issues = diagnose_assembled(value)
    assert any(i['path'] == '/procedures/0/parameters/0/name' and i['owner'] == 'procedures' for i in issues)
    value = experiment()
    value['assets'][0].update(origin='generated', locator='https://example.invalid/data')
    assert any(i['path'] == '/assets/0/locator' and i['owner'] == 'execution' for i in diagnose_assembled(value))


@pytest.mark.parametrize('changes, expected_field', [
    ({'origin': 'generated', 'locator': 'https://example.invalid/data'}, 'locator'),
    ({'origin': 'public_https', 'locator': None}, 'locator'),
    ({'origin': 'github', 'locator': 'https://example.invalid/repo', 'version': None}, 'version'),
])
def test_asset_relation_diagnostic_never_authorizes_rewriting_the_whole_asset(changes, expected_field):
    value = experiment()
    value['assets'][0].update(changes)
    issues = diagnose_assembled(value)
    assert issues
    assert all(i['path'] == '/assets/0/' + expected_field and i['owner'] == 'execution'
        and i['kind'] == 'structural' for i in issues)


def test_unclassified_consumer_error_does_not_grant_a_whole_row_repair(monkeypatch):
    import edara.agent.proposal_contracts as contracts
    from edara.errors import ArtifactValidationError
    value = experiment()
    def new_scientific_constraint(value):
        raise ArtifactValidationError('New source compatibility constraint needs scientific resolution.')
    monkeypatch.setattr(contracts, '_complete_asset', new_scientific_constraint)
    issues = diagnose_assembled(value)
    assert issues
    assert all(i['owner'] is None and i['kind'] == 'scientific_revision' for i in issues)


def test_protocol_references_and_independent_rounds_have_precise_repair_paths():
    value = experiment()
    _, scientific, protocol, _ = parts(value)
    protocol['protocol']['conditions'][0].update(agent_ids=['missing-agent'], rounds=2)
    with pytest.raises(PartContractError) as caught:
        validate_part('protocol', protocol, dict(basis=value, scientific_manifest=scientific, subject_api_catalog=['subject']))
    assert {i['path'] for i in caught.value.issues} == {
        '/protocol/conditions/0/agent_ids', '/protocol/conditions/0/rounds'}


def test_catalog_and_frozen_batch_bindings_are_checked_without_mutation():
    value = experiment()
    _, scientific, protocol, execution = parts(value)
    with pytest.raises(PartContractError) as caught:
        validate_part('protocol', protocol, dict(basis=value, scientific_manifest=scientific, subject_api_catalog=['other']))
    assert any(i['path'] == '/protocol/agents/0/port' for i in caught.value.issues)
    rows = deepcopy(value['procedures'])
    rows[0]['outputs'] = ['an unauthorized output']
    before = deepcopy(rows)
    with pytest.raises(PartContractError) as caught:
        validate_part('procedures/0', dict(procedures=rows), {}, work=execution['procedure_manifest'])
    assert any(i['path'] == '/procedures/0/outputs' and i['code'] == 'frozen_binding' for i in caught.value.issues)
    assert rows == before


@pytest.mark.parametrize('version', ['v1', 'v2'])
def test_analysis_keeps_both_current_public_schema_versions(version):
    value = experiment()
    if version == 'v2':
        plan = value['analysis_plan']
        plan.update(schema_version='edara.api-analysis-plan/v2', oracle_registry_id='paired-error-reference',
            oracle_parameters={'comparison': 'paired error reduction'})
        for case in plan['external_validation_cases']:
            case.pop('expected')
    _, scientific, _, _ = parts(value)
    validate_part('analysis', {k: value[k] for k in ('analysis_plan', 'measurements')},
        dict(basis=value, scientific_manifest=scientific))
    validate_assembled(value)


def test_schema_description_and_dependency_ownership_are_shared_not_topic_specific():
    from edara.agent.proposal_model_ports import describe_proposal_part, _experiment_contract
    assert describe_proposal_part('execution') == describe_part('execution')
    assert describe_part('execution')['output_schema']['properties']['procedure_manifest']['items']['properties']['step_id']['pattern']
    assert affected_parts(['assets']) == ('execution', 'procedures')
    assert affected_parts(['analysis_plan']) == ('analysis', 'protocol', 'items', 'execution', 'procedures')
    assert 'edara.subject-api-experiment/v1' in _experiment_contract()['subject_api']


def test_old_subject_default_reader_retains_its_schema():
    from edara.agent.subject_api import validate_subject_experiment
    _, old, _, _, _ = setup()
    assert validate_subject_experiment(old['subject_api']) == old['subject_api']
    with pytest.raises(PartContractError):
        validate_subject_experiment(old['subject_api'], proposal_contract_version=VERSION)
