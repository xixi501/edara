"""Synthetic receipts and native-shaped journals; no source answers or live calls."""
from copy import deepcopy
import json

import pytest

from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, canonical_bytes, digest
from evaluation import ai_idea_bench_costs as costs


class View:
    def __init__(self):
        self.state_ref = StateRef('fixture-run', 10, 'a' * 64)
        self.objects, self.collections = {}, {}

    def put(self, kind, value, collection=None, key=None):
        ref = ObjectRef('fixture-run', kind, 'edara.cost-fixture/v1', digest(value), len(canonical_bytes(value)))
        self.objects[ref] = deepcopy(value)
        if collection is not None:
            self.collections.setdefault(collection, []).append((key, ref))
        return ref

    def read_object(self, ref):
        value = self.objects[ref]
        assert digest(value) == ref.sha256
        return deepcopy(value)

    def references(self, collection):
        return tuple(self.collections.get(collection, []))

    def call(self, call_id, operation, *, role='proposer', invocation=None, context_plan=None):
        if invocation:
            self.put('invocation', dict(invocation=dict(capability_id=invocation[1])), 'skill_invocations', invocation[0])
        if context_plan:
            plan = self.put('context_plan', dict(capability_id=context_plan), 'context_plans', 'plan')
            operation = 'context:' + plan.sha256 + ':0:0'
        capsule = self.put('context_capsule', dict(role=role))
        request = self.put('model_request', dict(operation_id=operation, context_ref=capsule.as_dict()))
        self.put('model_call', dict(request_ref=request.as_dict()), 'model_calls', call_id)
        return dict(scope_id='original', request_id=call_id, request_sha256=request.sha256)


def receipt(count=5):
    attempts = [dict(reservation_id='reservation-' + str(i), model='fixture-model', status=status,
        charged_cost_microusd=(i + 1) * 10, reserved_cost_microusd=100, input_token_upper_bound=40,
        output_token_limit=60, prompt_tokens=4 if status == 'completed' else None,
        completion_tokens=6 if status == 'completed' else None, total_tokens=10 if status == 'completed' else None)
        for i, status in enumerate(('completed', 'billing_uncertain', 'reserved', 'completed', 'billing_uncertain')[:count])]
    return dict(attempts=attempts, totals=dict(attempted_calls=count,
        charged_cost_microusd=sum(a['charged_cost_microusd'] for a in attempts)))


def test_costs_deduplicate_ancestors_and_retain_unknown_and_unbound_costs():
    old = View()
    bindings = {
        'reservation-0':old.call('author', 'invocation-a:author', invocation=('invocation-a', 'proposal.problem.anchor')),
        'reservation-1':old.call('policy', 'policy:decision', role='policy'),
        'reservation-2':old.call('context', 'unused', context_plan='proposal.problem.anchor'),
        'reservation-3':dict(scope_id='successor', request_id='absent-call', request_sha256='f'*64)}
    child = deepcopy(old)
    child.state_ref = StateRef('fixture-run', 12, 'b'*64)
    # The copied prefix need not retain an invocation; its exact ancestor still supplies it.
    child.collections.pop('skill_invocations')
    summary = dict(scope_id='successor', allocations=[dict(owner_scope='original', limit_microusd=24000000,
        charged_cost_microusd=150, member_scopes=['original', 'successor'])])
    report = costs.summarize_costs(receipt(), bindings, views=[child, old], scope_summary=summary)
    assert len(report['attempts']) == 5
    assert report['totals']['charged_cost_microusd'] == 150
    assert [r['stage'] for r in report['attempts']] == ['capability', 'policy', 'context_management', 'unattributed', 'unattributed']
    assert report['attempts'][1]['prompt_tokens'] is None
    assert report['attempts'][2]['billing_status'] == 'reserved'
    assert report['unattributed_cost_microusd'] == 90
    assert report['scope_budget'] == summary
    assert 'base_url' not in json.dumps(report)


def test_request_hash_mismatch_cannot_attribute_cost_and_totals_cannot_lose_failure():
    view = View()
    binding = view.call('known-call', 'policy:decision', role='policy')
    binding['request_sha256'] = 'f'*64
    report = costs.summarize_costs(receipt(1), {'reservation-0':binding}, views=[view])
    assert report['attempts'][0]['stage'] == 'unattributed'
    bad = receipt(1)
    bad['totals']['charged_cost_microusd'] = 0
    with pytest.raises(StateStoreError, match='reconcile'):
        costs.summarize_costs(bad, {})


def test_conflicting_saved_stage_bindings_are_rejected():
    one, two = View(), View()
    binding = one.call('call', 'invoke:author', invocation=('invoke', 'proposal.problem.anchor'))
    two.call('call', 'invoke:author', invocation=('invoke', 'proposal.method.design'))
    with pytest.raises(StateStoreError, match='disagree'):
        costs.summarize_costs(receipt(1), {'reservation-0':binding}, views=[one, two])


def test_capture_reserved_receipt_never_constructs_settling_ledger(tmp_path, monkeypatch):
    from edara.agent import campaign_budget as campaign, stage_checkpoints as checkpoints
    from edara.llm import budget
    path = tmp_path/'research.json'
    value = receipt(3)
    path.write_text(json.dumps(value), encoding='utf-8')
    before = path.read_bytes()
    monkeypatch.setattr(budget, 'validate_budget_receipt', lambda value: value)
    monkeypatch.setattr(campaign, 'read_campaign_report', lambda binding: {'charged_cost_microusd':60})
    monkeypatch.setattr(checkpoints, 'execution_scope', lambda view: 'successor')
    def forbidden(*args, **kwargs):
        raise AssertionError('Cost report must not settle a reserved attempt')
    monkeypatch.setattr(campaign, 'CampaignLedger', forbidden)
    report = costs.capture_costs(dict(directory=str(tmp_path), bucket='research'), views=[View()])
    assert report['scope_budget']['status'] == 'not_assessed_pending_reservations'
    assert report['scope_budget']['allocations'] is None
    assert path.read_bytes() == before and report['attempts'][2]['billing_status'] == 'reserved'


@pytest.mark.parametrize('reserved', [False, True])
def test_real_campaign_capture_preserves_ancestor_charges_and_receipt(tmp_path, monkeypatch, reserved):
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    from edara.agent import stage_checkpoints as checkpoints
    from budget_fixture import _policy, BASE_URL, MODEL
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=30000000),
        scope_limits_microusd={'original':24000000, 'ai-idea-bench-evaluation':6000000})
    with CampaignLedger(binding, scope_id='original') as ledger:
        ledger.bind_request('original-call', 'b'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=100, output_token_limit=100)
        ledger.reconcile(reservation, response_model=MODEL, prompt_tokens=10, completion_tokens=10, total_tokens=20)
    with CampaignLedger(binding, scope_id='successor', ancestor_scopes=['original']) as ledger:
        ledger.bind_request('child-call', 'c'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=100, output_token_limit=100)
        if not reserved:
            ledger.retain_uncertain(reservation, 'synthetic_unknown')
        expected = ledger.receipt()['totals']['charged_cost_microusd']
    path = tmp_path/'campaign/research.json'
    before = path.read_bytes()
    monkeypatch.setattr(checkpoints, 'execution_scope', lambda view: 'successor')
    monkeypatch.setattr(checkpoints, 'ancestor_scopes', lambda view: ['original'])
    result = costs.capture_costs(binding, views=[View()])
    assert path.read_bytes() == before
    assert result['totals']['charged_cost_microusd'] == expected
    assert {r['scope_id'] for r in result['attempts']} == {'original', 'successor'}
    if reserved:
        assert result['scope_budget']['allocations'] is None
        assert result['attempts'][1]['billing_status'] == 'reserved'
    else:
        allocation = result['scope_budget']['allocations'][0]
        assert allocation['owner_scope'] == 'original' and allocation['charged_cost_microusd'] == expected
        assert set(allocation['member_scopes']) == {'original', 'successor'}


def test_costs_cli_requires_no_answer_and_opens_native_store_read_only(tmp_path, monkeypatch, capsys):
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.runtime_registration import CODECS, VALIDATORS
    from edara.agent.store_v2 import AgentStateStoreV2
    from budget_fixture import _policy
    from tools.ai_idea_bench import main
    run_root = tmp_path/'run'
    with AgentStateStoreV2.create(run_root, codecs=CODECS, validators=VALIDATORS,
            source_manifest={'fixture':'empty native cost case'}) as store:
        scope = store.head().run_id
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=30000000),
        scope_limits_microusd={scope:24000000, 'ai-idea-bench-evaluation':6000000})
    config = tmp_path/'config.json'
    config.write_text(json.dumps(dict(campaign=binding)), encoding='utf-8')
    output = tmp_path/'costs.json'
    before = (tmp_path/'campaign/research.json').read_bytes()
    assert main(['costs', '--source-run', str(run_root), '--config', str(config), '--output', str(output)]) == 0
    report = json.loads(output.read_bytes())
    assert report['totals']['attempted_calls'] == 0 and report['scope_budget']['scope_id'] == scope
    assert (tmp_path/'campaign/research.json').read_bytes() == before
    assert 'base_url' not in capsys.readouterr().out
