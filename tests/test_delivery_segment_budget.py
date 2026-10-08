"""Persisted segment admission uses the real campaign and replays offline."""
from copy import deepcopy
import pytest
import test_work_continuation as fixture
from edara.agent import proposal_delivery_budget as budget
from edara.agent.store_v2 import ObjectRef, StateStoreError, digest
from edara.llm.client import LLMClient
from edara.llm.budget import LLMBudgetError


@pytest.mark.parametrize('affordable', [True, False])
def test_segment_is_funded_once_and_replay_keeps_its_receipt(tmp_path, monkeypatch, affordable):
    monkeypatch.setattr(fixture.m.c, 'CODECS', (*fixture.m.c.CODECS, budget.CODEC))
    monkeypatch.setattr(fixture.m.c, 'VALIDATORS', fixture.m.c.VALIDATORS | {
        'delivery_segment_budget': budget.validate_transition})
    store, ledger, call, now = fixture.setup(tmp_path, monkeypatch)
    try:
        request_ref = ObjectRef.parse(store.view().get('model_calls', call)['request_ref'])
        binding = dict(profile=budget.PROFILE, work_bindings={'core': 'a' * 64})
        facts = dict(segment_id='delivery-' + digest(binding), binding=binding,
            input_bound=1000, parameters=dict(max_tokens=200, temperature=0.5,
                request_options={'stream': True}), model_identity={'model_id': 'fixture'},
            max_deliveries=2, transport_replacements=1,
            cost_upper_microusd=4200 if affordable else 10**15)
        # Request-to-price derivation is checked separately with the real projection.
        monkeypatch.setattr(budget, 'facts', lambda view, request: deepcopy(facts))
        before = store.head()
        if not affordable:
            with pytest.raises(LLMBudgetError, match='exceeds campaign funds'):
                budget.ensure_paid_segment(store, request_ref)
            assert store.head() == before
            assert not store.view().references(budget.COLLECTION)
            return
        budget.ensure_paid_segment(store, request_ref)
        frozen = store.head()
        assert frozen.sequence == before.sequence + 1
        row = store.view().get(budget.COLLECTION, facts['segment_id'])
        assert row['money']['next_cost_upper_microusd'] == 4200
        budget.ensure_paid_segment(store, request_ref)
        assert store.head() == frozen
        store = fixture.reopen(store, tmp_path)
        budget.ensure_paid_segment(store, request_ref)
        assert store.head() == frozen
        assert store.verify()['verdict'] == 'passed'
        facts['parameters']['request_options']['stream'] = False
        with pytest.raises(StateStoreError, match='frozen parameters'):
            budget.ensure_paid_segment(store, request_ref)
        assert store.head() == frozen
    finally:
        LLMClient.clear_budget()
        store.close()
