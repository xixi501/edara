from copy import deepcopy

import pytest

from edara.agent import model_capacity as capacity
from edara.agent.store_v2 import StateStoreError


def maximum_profile(config):
    return dict(schema_version=capacity.PROFILE_V3, selection_policy=capacity.MAX_AVAILABLE,
        stages=list(capacity.SCIENTIFIC_STAGES), roles={name: dict(
            identity=deepcopy(config['roles'][name]['identity']), base_url=config['roles'][name]['base_url'],
            max_output_tokens=262144, model_context_window=1048576, safety_margin=2048,
            reasoning_in_output=True, source_url='https://provider.test/capabilities',
            source_checked_on='2026-10-13', verification='endpoint_verified')
            for name in ('proposer', 'scientific_reviewer')})


@pytest.mark.parametrize('input_count,budget,expected,limiter', [
    (100000, 900000, 262144, 'endpoint'),
    (900000, 900000, 146528, 'context'),
    (100000, 17000, 17000, 'budget'),
])
def test_maximum_output_has_no_initial_or_128k_ceiling(input_count, budget, expected, limiter):
    from runtime_fixture import configuration
    profile = maximum_profile(configuration('evidence-prefix'))
    capacity.validate_profile(profile)
    result = capacity.select_maximum_output(profile['roles']['proposer'],
        input_count=input_count, budget_output_limit=budget)
    assert result['max_tokens'] == expected
    assert result['limiting_factors'] == [limiter]


def test_maximum_profile_distinguishes_capability_from_joint_feasibility():
    from runtime_fixture import configuration
    profile = maximum_profile(configuration('evidence-prefix'))
    profile['roles']['proposer']['max_output_tokens'] = 1048576
    capacity.validate_profile(profile)
    assert capacity.select_maximum_output(profile['roles']['proposer'], input_count=100000,
        budget_output_limit=2000000)['max_tokens'] == 946528
    profile['roles']['proposer']['initial_max_tokens'] = 32768
    with pytest.raises(StateStoreError, match='initial'):
        capacity.validate_profile(profile)


def test_unverified_capability_and_exhausted_space_cannot_send():
    from runtime_fixture import configuration
    role = maximum_profile(configuration('evidence-prefix'))['roles']['scientific_reviewer']
    with pytest.raises(StateStoreError, match='unavailable'):
        capacity.select_maximum_output(role, input_count=role['model_context_window'], budget_output_limit=1000000)
    role['verification'] = 'documented_pending_endpoint'
    with pytest.raises(StateStoreError, match='unverified'):
        capacity.select_maximum_output(role, input_count=100, budget_output_limit=1000000)
