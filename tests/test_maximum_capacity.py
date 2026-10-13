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


def test_maximum_resume_rejects_missing_response_implementation_before_writing(monkeypatch):
    from types import SimpleNamespace
    from runtime_fixture import configuration
    from edara.agent import resume_state
    config = configuration()
    view = SimpleNamespace(state_ref=SimpleNamespace(sequence=1))
    store = SimpleNamespace(view=lambda: view, _event=lambda _: (None, {'terminal': False}),
        put_blob=lambda *args: pytest.fail('Invalid implementation binding must not be written'))
    monkeypatch.setattr(resume_state, 'authorized_specs', lambda *args: [])
    monkeypatch.setattr(resume_state, 'current', lambda _: None)
    monkeypatch.setattr(capacity, '_baseline', lambda _: (None, {'roles': config['roles']}, config))
    with pytest.raises(StateStoreError, match='response protocol source'):
        resume_state.ensure_implementation_binding(store, sources={'fixture': 'a'*64},
            skill_specs=[], created_at='2026-10-13', capacity_profile=maximum_profile(config))


@pytest.mark.parametrize('scope_limit,task_limit,expected_max', [
    (10000000, 20000000, 262144), (20000, 20000000, None), (10000000, 20000, None)])
def test_request_planner_prices_actual_wire_and_inherited_scope(tmp_path, monkeypatch, scope_limit, task_limit, expected_max):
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
    monkeypatch.setattr(budget, '_maximum_task_remaining', lambda *_: dict(input_tokens=None, output_tokens=None, calls=None, cost_microusd=task_limit))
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
        # Capacity cannot be attached to an unrelated Policy/atom request.
        monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda *a: '{}')
        gate_view = SimpleNamespace(at=lambda _: view)
        request = dict(capacity_decision=decision, operation_id='comparison', parameters=planned['parameters'])
        with pytest.raises(StateStoreError, match='four-stage'):
            budget.validate_request_capacity_decision(gate_view, request, context)
        wire = encode_request_payload(client._build_payload(context['messages'], max_tokens=decision['max_tokens'],
            temperature=0.3, json_mode=True, request_options_override={}), client.request_wire_encoding, canonical_order=True)
        import hashlib
        assert decision['wire_sha256'] == hashlib.sha256(wire).hexdigest()
        # Saving and reading canonical journal JSON preserves the actual wire.
        import json
        saved_context = json.loads(json.dumps(context, sort_keys=True))
        replay = budget.plan_request_capacity(transport, saved_context, 'comparison', planned['parameters'])
        assert replay == planned
        assert decision['billing_input_token_upper_bound'] == len(wire) + 1024 < 999999
        assert decision['billing_output_token_limit'] == decision['max_tokens']
        assert decision['reserved_cost_microusd'] <= min(scope_limit - 30, task_limit)
        assert decision['budget_evidence']['receipt']['attempts'][0]['status'] == 'billing_uncertain'
        if expected_max:
            assert decision['max_tokens'] == expected_max
        else:
            assert 0 < decision['max_tokens'] < 32768
            assert decision['limiting_factors'] == ['budget']


@pytest.mark.parametrize('damage,snapshot_kind', [(None, None), ('dispatched', None),
    ('inputs', None), ('same_profile', None), (None, 'legacy'), (None, 'structured')])
def test_capacity_takeover_preserves_window_and_received_prepared_bindings(monkeypatch, damage, snapshot_kind):
    import json
    from types import SimpleNamespace
    from runtime_fixture import configuration
    from edara.agent import engineering_repair as repair
    from edara.agent.store_v2 import ObjectRef, StateRef
    config = configuration()
    profile = maximum_profile(config)
    reference = lambda kind, n: ObjectRef('fixture', kind, 'fixture/v1', str(n) * 64, 1)
    prepared_ref, turn_ref = reference('skill_invocation', 1), reference('turn_decision', 2)
    inputs = dict(anchor_sha256='a'*64, hypothesis_set_sha256='b'*64)
    invocation = dict(invocation_id='inv', capability_id='proposal.hypothesis.select',
        plan_node_id='select', inputs=dict(inputs), source_state_ref=StateRef('fixture', 1, 'a'*64).as_dict())
    previous = dict(response_window=dict(window_id='unchanged-window', source_call_id='original'),
        seed=dict(schema_version='fixture-seed/v1'), original_inputs=inputs,
        capability_id=invocation['capability_id'], lineage_id='unchanged-lineage', helper_history=[])
    calls = [(name, dict(phase=phase, request_ref=reference('model_request', n).as_dict(),
        response_ref=None if phase == 'prepared' else reference('model_response', 8).as_dict()))
        for name, phase, n in [('h1', 'received', 3), ('h2', 'prepared', 4)]]
    if damage == 'dispatched':
        calls[1][1]['phase'] = 'dispatched'
    if damage == 'inputs':
        invocation['inputs']['hypothesis_set_sha256'] = 'c'*64
    context_ref = reference('context_plan', 7)
    query = dict(inputs=dict(composition=dict(node_id='scientific-part')))
    body = dict(query=json.dumps(query), sources=[])
    if snapshot_kind == 'structured':
        from edara.agent.context_structured_encoding import render
        message = render(body)
    else:
        message = json.dumps(body)
    plan = dict(prepared_ref=prepared_ref.as_dict(), operation_id='inv:model:task',
        implementation='context-manager/v8', snapshot=dict(messages=[
            dict(role='system', content='instructions'), dict(role='user', content=message)]))
    class View:
        state_ref = StateRef('fixture', 9, 'f'*64)
        def get(self, collection, key):
            if collection == 'run_control':
                return dict(status='paused', reason_code='user_paused')
            if collection == 'plan_nodes':
                return dict(node=dict(state='ready'))
            return None
        def references(self, collection):
            return {'skill_invocations': [('inv', prepared_ref)], 'turn_invocations': [('turn', prepared_ref)],
                'context_plans': [('context', context_ref)] if snapshot_kind else []}.get(collection, [])
        def reference(self, collection, key):
            if collection == 'executions':
                return None
            return turn_ref if collection == 'turn_decisions' else reference('model_call', 5 if key == 'h1' else 6)
        def read_object(self, ref):
            if ref == context_ref:
                return plan
            return dict(invocation=invocation) if ref == prepared_ref else dict(operation_id='inv:model:task')
    view = View()
    monkeypatch.setattr(repair, 'active_repair', lambda _: previous)
    monkeypatch.setattr(repair, '_records', lambda *a, **k: [])
    monkeypatch.setattr(repair, 'seed_for_invocation', lambda *a: previous['seed'])
    monkeypatch.setattr(repair, '_helper_usage', lambda *a: (0, 0))
    monkeypatch.setattr('edara.agent.research_revision.pending_requests', lambda _: [])
    monkeypatch.setattr('edara.agent.model_recovery.active_calls', lambda _: calls)
    monkeypatch.setattr('edara.agent.proposal_delivery.enabled', lambda _: True)
    monkeypatch.setattr('edara.agent.stage_checkpoints.latest_continuation', lambda _: None)
    monkeypatch.setattr(capacity, '_baseline', lambda _: (None, dict(roles=config['roles']), config))
    monkeypatch.setattr(capacity, 'maximum_profile', lambda _: profile if damage == 'same_profile' else None)
    specs = [dict(capability_id=invocation['capability_id'])]
    if damage:
        with pytest.raises(StateStoreError):
            repair._frontier(view, specs, capacity_profile=profile)
    else:
        result = repair._frontier(view, specs, capacity_profile=profile)
        assert result['schema_version'] == repair.CAPACITY_REPAIR
        assert result['response_window'] == previous['response_window']
        assert result['seed'] == previous['seed']
        assert result['superseded_call_ids'] == ['h1', 'h2']
        assert [row['phase'] for row in result['capacity_transition']['calls']] == ['received', 'prepared']
        assert result['capacity_transition']['calls'][1]['response_ref'] is None
        if snapshot_kind:
            assert result['helper_history'][0]['node_id'] == 'scientific-part'


@pytest.mark.parametrize('input_bound', [1000, 100000])
def test_native_cost_gate_and_unknown_charge_use_request_bound(monkeypatch, input_bound):
    import json
    from types import SimpleNamespace
    from edara.agent import run_control, model_budget_state as budget
    from edara.agent.store_v2 import ObjectRef
    ref = lambda n: ObjectRef('cost', 'fixture', 'fixture/v1', str(n)*64, 1)
    request_ref, context_ref, call_ref, config_ref = [ref(n) for n in range(1, 5)]
    root = dict(config_capsule=config_ref.as_dict(), hard_budget={'max_cost_microusd': input_bound + 2000})
    auth = dict(schema_version=budget.AUTHORIZATION_SCHEMA_V3, roles={'proposer': dict(
        base_url='https://provider.test/v1', billing_mode='priced', request_input_token_bound=96000)})
    request = dict(schema_version='edara.agent-model-request/v4', model_identity={'model_id': 'model-a'},
        context_ref=context_ref.as_dict(), parameters={'max_tokens': 1000},
        capacity_decision={'billing_input_token_upper_bound': input_bound})
    call = dict(phase='prepared', request_ref=request_ref.as_dict(), usage=None)
    objects = {request_ref: request, context_ref: {'role': 'proposer'}, call_ref: call}
    price = dict(model='model-a', base_url='https://provider.test/v1',
        input_microusd_per_million_tokens=1000000, output_microusd_per_million_tokens=2000000)
    view = SimpleNamespace(read_object=objects.__getitem__, references=lambda _: [('call', call_ref)],
        read_blob=lambda _: json.dumps({'billing_policy': {'pricing': [price]}}).encode())
    monkeypatch.setattr(run_control, 'read_task_root', lambda _: root)
    monkeypatch.setattr(budget, 'read_task_root', lambda _: root)
    monkeypatch.setattr(budget, 'read_model_authorization', lambda *args: auth)
    monkeypatch.setattr(run_control, '_report_budget', lambda *args: SimpleNamespace(subjects=lambda: {'cost_microusd': 0}))
    assert run_control.run_model_cost(view) == input_bound + 2000
    run_control.validate_model_call_cost(view, call, _cost=lambda: 0)
    with pytest.raises(budget.ModelBudgetExceeded, match='monetary'):
        run_control.validate_model_call_cost(view, call, _cost=lambda: 1)
    # Cost remains a hard constraint even when token quotas are only tracked.
    assert budget._maximum_task_remaining(view, 'proposer') == dict(
        input_tokens=None, output_tokens=None, calls=None, cost_microusd=0)


def test_maximum_wire_preserves_nested_values_but_ignores_object_insertion_order():
    import json
    from edara.llm.request_wire import encode_request_payload
    payload = dict(messages=[dict(role='user', content='原文限定')], max_tokens=262144,
        extra_body={'z': {'b': 2, 'a': 1}, 'a': True})
    stored = json.loads(json.dumps(payload, sort_keys=True))
    assert encode_request_payload(payload) != encode_request_payload(stored)
    first = encode_request_payload(payload, canonical_order=True)
    assert first == encode_request_payload(stored, canonical_order=True)
    assert json.loads(first) == payload
