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


@pytest.mark.parametrize('scope_limit,expected_max', [(10000000, 262144), (20000, None)])
def test_request_planner_prices_actual_wire_and_inherited_scope(tmp_path, monkeypatch, scope_limit, expected_max):
    from types import SimpleNamespace
    from runtime_fixture import configuration
    from budget_fixture import _policy, BASE_URL, MODEL
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    from edara.agent import model_budget_state as budget
    from edara.agent.store_v2 import StateRef
    from edara.llm.client import LLMClient
    from edara.llm.request_wire import encode_request_payload
    profile = maximum_profile(configuration())
    role = profile['roles']['proposer']
    role.update(base_url=BASE_URL, identity=dict(role['identity'], model_id=MODEL))
    view = SimpleNamespace(state_ref=StateRef('capacity-test', 0, 'a' * 64))
    monkeypatch.setattr(capacity, 'request_capability', lambda *_: role)
    monkeypatch.setattr(capacity, 'maximum_profile', lambda *_: profile)
    monkeypatch.setattr(budget, '_maximum_task_remaining', lambda *_: dict(input_tokens=None, output_tokens=None, calls=None))
    campaign = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=30000000, max_tokens=10000000),
        scope_limits_microusd={'generation': scope_limit})
    client = LLMClient(BASE_URL, '', MODEL, billing_prompt_token_upper_bound=999999,
        billing_completion_token_upper_bound=32768)
    params = dict(max_tokens=32768, temperature=0.3, json_mode=True, request_options={}, response_format_json=True)
    context = dict(role='proposer', token_count=100001,
        messages=[dict(role='user', content='材料与来源')], source_refs=[], required_ids=[])
    with CampaignLedger(campaign, scope_id='generation') as ledger:
        ledger.bind_request('old-failure', 'd' * 64)
        ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
    with CampaignLedger(campaign, scope_id='next', ancestor_scopes=('generation',)) as ledger:
        transport = SimpleNamespace(client=client, ledger=ledger,
            journal=SimpleNamespace(store=SimpleNamespace(view=lambda: view)))
        planned = budget.plan_request_capacity(transport, context, 'comparison', params)
        decision = planned['capacity_decision']
        capacity.validate_capacity_decision(decision)
        wire = encode_request_payload(client._build_payload(context['messages'], max_tokens=decision['max_tokens'],
            temperature=0.3, json_mode=True, request_options_override={}), client.request_wire_encoding)
        assert decision['billing_input_token_upper_bound'] == len(wire) + 1024 < 999999
        assert decision['billing_output_token_limit'] == decision['max_tokens']
        assert decision['reserved_cost_microusd'] <= scope_limit - 30
        assert decision['budget_evidence']['receipt']['attempts'][0]['status'] == 'billing_uncertain'
        if expected_max:
            assert decision['max_tokens'] == expected_max
        else:
            assert 0 < decision['max_tokens'] < 32768
            assert decision['limiting_factors'] == ['budget']
