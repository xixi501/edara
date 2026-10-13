"""Explicit future request capacity does not rewrite frozen role defaults."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from edara.agent import model_capacity as capacity
from edara.agent.runtime_config import maximum_capacity_template, model_authorization, validate_config
from edara.agent.store_v2 import StateStoreError
from edara.llm.budget import COST_ONLY_POLICY_SCHEMA_VERSION
from runtime_fixture import configuration
from budget_fixture import _policy


def configuration_inputs():
    config = configuration('proposal-prefix')
    for setting in config['roles'].values():
        setting['parameters']['max_tokens'] = 64
        setting['limits'].update(request_input_token_bound=4096, request_output_token_bound=64,
            model_context_window=8192, output_reserve=64, safety_margin=64)
    profile = dict(schema_version=capacity.PROFILE_V3, selection_policy=capacity.MAX_AVAILABLE,
        stages=list(capacity.SCIENTIFIC_STAGES), roles={
            name: dict(identity=deepcopy(config['roles'][name]['identity']),
                base_url=config['roles'][name]['base_url'], max_output_tokens=100007,
                model_context_window=200003, safety_margin=511, reasoning_in_output=True,
                source_url='https://provider.invalid/capacity', source_checked_on='2026-10-13',
                verification='endpoint_verified') for name in ('proposer', 'scientific_reviewer')})
    billing = dict(_policy(max_cost=30_000_000), schema_version=COST_ONLY_POLICY_SCHEMA_VERSION,
        max_calls=None, max_total_tokens=None)
    price = billing['pricing'][0]
    billing['pricing'] = [dict(price, base_url=role['base_url'], model=role['identity']['model_id'],
        response_model_aliases=[role['identity']['model_id']]) for role in config['roles'].values()]
    campaign = dict(directory='synthetic-campaign', manifest_sha256='a'*64, bucket='research')
    return config, profile, billing, campaign


def configured():
    config, profile, billing, campaign = configuration_inputs()
    return maximum_capacity_template(profile, billing_policy=billing, campaign=campaign, config=config)


def test_maximum_template_preserves_old_role_limits_and_explicit_endpoint_facts():
    config, profile, billing, campaign = configuration_inputs()
    originals = deepcopy((config, profile, billing, campaign))
    result = maximum_capacity_template(profile, billing_policy=billing, campaign=campaign, config=config)
    assert (config, profile, billing, campaign) == originals
    assert result['roles'] == config['roles']
    assert result['model_capacity'] == profile
    assert result['condition_aware_proposal']['delivery'] == 'research_proposal'
    assert result['hard_budget']['max_cost_microusd'] == 30_000_000
    baseline = deepcopy(result)
    del baseline['model_capacity']
    assert model_authorization(result) == model_authorization(baseline)
    assert result['model_capacity']['roles']['proposer']['max_output_tokens'] > result['roles']['proposer']['parameters']['max_tokens']
    result['model_capacity']['roles']['proposer']['max_output_tokens'] = 7
    assert profile == originals[1]


@pytest.mark.parametrize('change', ['initial', 'missing_maximum', 'policy_role'])
def test_maximum_config_refuses_inferred_or_ambiguous_capacity(change):
    config = configured()
    roles = config['model_capacity']['roles']
    if change == 'initial':
        roles['proposer']['initial_max_tokens'] = 32768
    elif change == 'missing_maximum':
        del roles['proposer']['max_output_tokens']
    else:
        roles['policy'] = deepcopy(roles['proposer'])
    with pytest.raises(StateStoreError):
        validate_config(config)


def test_maximum_config_refuses_endpoint_substitution_and_nonproposal_scope():
    config = configured()
    config['model_capacity']['roles']['proposer']['identity']['model_id'] = 'different-endpoint-model'
    with pytest.raises(StateStoreError, match='endpoint identity'):
        validate_config(config)
    config = configured()
    del config['condition_aware_proposal']
    with pytest.raises(StateStoreError, match='four-stage'):
        validate_config(config)


def test_pending_endpoint_can_be_saved_but_cannot_select_a_request():
    config = configured()
    role = config['model_capacity']['roles']['scientific_reviewer']
    role['verification'] = 'documented_pending_endpoint'
    assert validate_config(config)['model_capacity']['roles']['scientific_reviewer'] == role
    with pytest.raises(StateStoreError, match='unverified'):
        capacity.select_maximum_output(role, input_count=10, budget_output_limit=999999)


def test_legacy_capacity_still_uses_its_original_authorization():
    from test_unified_capacity import profile_for_authorization
    config = configured()
    del config['model_capacity']
    baseline = model_authorization(config)
    config['model_capacity'] = profile_for_authorization(baseline)
    result = validate_config(config)
    assert model_authorization(result) == capacity._after(baseline, config['model_capacity'])
    assert model_authorization(result) != baseline
    with pytest.raises(StateStoreError, match='v3'):
        maximum_capacity_template(config['model_capacity'], billing_policy=config['billing_policy'],
            campaign=config['campaign'])


def test_synthetic_example_has_no_ready_or_machine_specific_authority():
    example = Path(__file__).parents[1] / 'configs/model-capacity-v3.synthetic.example.json'
    profile = capacity.validate_profile(json.loads(example.read_text(encoding='utf-8')))
    assert profile['schema_version'] == capacity.PROFILE_V3
    for role in profile['roles'].values():
        assert role['verification'] == 'documented_pending_endpoint'
        assert '.invalid' in role['base_url'] and '.invalid' in role['source_url']
        assert 'initial_max_tokens' not in role
        with pytest.raises(StateStoreError, match='unverified'):
            capacity.select_maximum_output(role, input_count=1, budget_output_limit=999999)
