from copy import deepcopy
import json

import pytest
from edara.errors import ArtifactValidationError
from edara.agent import api_analysis as api, probability_analysis_v2 as probability
from test_probability_analysis_registry import plan as legacy_plan


def plan(*, known=False):
    result = legacy_plan()
    result['oracle_registry_id'] = probability.REGISTRY_ID
    p = result['oracle_parameters']
    p['schema_version'] = probability.SCHEMA
    p['truth_kind'] = 'known_generative_probability' if known else 'observed_binary_outcome'
    if not known:
        for row in p['population']:
            row['generative_probability'] = None
        p['outputs'] = [r for r in p['outputs'] if r['metric'] != 'tail_error']
        result['critical_quantities'] = [r for r in result['critical_quantities'] if r['key'] != 'tail_error']
    for a in p['analyses']:
        for arm in a['arms']:
            condition = arm.pop('condition_id')
            arm.pop('agent_id'); arm.pop('round'); arm.pop('replicates')
            arm['members'] = [dict(condition_id=condition, agent_id=name, round=0, replicate=0)
                for name in ['first', 'second']]
    return result


@pytest.mark.parametrize('known', [False, True])
def test_multimodel_members_and_reference_registry(known):
    frozen = plan(known=known)
    probability.validate_authoring_shape(frozen['oracle_parameters'])
    assert api.oracle_capability(frozen)['supported']
    registry = api.fixed_oracle_registry(frozen)
    api.validate_oracle_registry(registry)
    for case in registry['cases']:
        actual = probability.calculate(frozen, case['observations'])
        assert api.compare_results(frozen, actual, case['expected'], known_case=True)['passed']
    rows = [dict(item_id=item, condition_id=arm, agent_id=agent, round=0, replicate=0,
        status='completed', model_content=json.dumps(dict(probability=value)))
        for item in ['x', 'y'] for arm in ['a', 'b']
        for agent, value in [('first', 0.2), ('second', 0.8), ('critic', 1.0)]]
    result = probability.calculate(frozen, rows)
    assert next(r['value'] for r in result['quantities'] if r['key'] == 'brier') == pytest.approx(0.25)
    assert api.compare_results(frozen, result, probability.calculate(frozen, rows, independent=True), known_case=True)['passed']
    changed = deepcopy(rows)
    for row in changed:
        if row['agent_id'] == 'second':
            row['round'] = 1
    altered = probability.calculate(frozen, changed)
    assert next(r['value'] for r in altered['quantities'] if r['key'] == 'brier') == pytest.approx(0.34)
    assert not api.compare_results(frozen, result, altered, known_case=True)['passed']


@pytest.mark.parametrize('fault', ['invented_probability', 'tail_metric', 'generative_membership', 'duplicate_member', 'impossible_minimum'])
def test_truth_and_member_contract_rejects_invalid_definitions(fault):
    frozen = plan()
    p = frozen['oracle_parameters']
    if fault == 'invented_probability':
        p['population'][0]['generative_probability'] = 0.5
    elif fault == 'tail_metric':
        p['outputs'][0]['metric'] = 'tail_error'
    elif fault == 'generative_membership':
        p['analyses'][0]['membership'] = 'generative'
    elif fault == 'duplicate_member':
        arm = p['analyses'][0]['arms'][0]
        arm['members'].append(deepcopy(arm['members'][0]))
    else:
        p['analyses'][0]['arms'][0]['minimum_valid_count'] = 3
    assert not api.oracle_capability(frozen)['supported']
    with pytest.raises((ArtifactValidationError, ValueError)):
        probability.calculate(frozen, [])


def test_missing_observations_and_duplicate_identity_are_not_success():
    frozen = plan()
    missing = probability.calculate(frozen, [])
    assert all(row['value'] is None for row in missing['quantities'])
    assert not api.compare_results(frozen, missing, missing)['passed']
    rows = api.fixed_oracle_registry(frozen)['cases'][0]['observations']
    for independent in [False, True]:
        with pytest.raises(ValueError, match='duplicated'):
            probability.calculate(frozen, rows + [rows[0]], independent=independent)
