"""Funding preserves failure evidence while the same proven unsent call settles."""
import hashlib
import json
from copy import deepcopy

import pytest

import test_agent_unsent_recovery as native
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign, _effective_campaign
from edara.agent.campaign_pricing import amend_usd_campaign_funding
from edara.agent.call_journal import ModelCallJournal
from edara.agent.store_v2 import StateStoreError
from edara.llm.budget import LLMBudgetLedger, BudgetReservation, LLMBudgetError


def funded(tmp_path, monkeypatch):
    c = native.c
    binding = create_usd_campaign(tmp_path/'campaign', policy=c.model._policy(), scope_limits_microusd={})
    create = c.model.create
    config = dict(campaign=binding, billing_policy=c.model._policy(),
        control=dict(schema_version=c.CONFIG_SCHEMA, target='evidence-prefix',
            limits=dict(max_steps=96, max_executor_calls=88, max_network_requests=120, max_download_bytes=10000)))
    monkeypatch.setattr(c.model, 'create', lambda path: create(path, config=config))
    store, _, call, _ = native.setup(tmp_path/'run', monkeypatch)
    original_dispatch = ModelCallJournal.dispatch
    def fail(*_): raise StateStoreError('fixture pre-write admission pause')
    monkeypatch.setattr(ModelCallJournal, 'dispatch', fail)
    sockets = c.sockets(monkeypatch, 'none')
    with CampaignLedger(binding, scope_id=store.head().run_id) as ledger:
        ledger.bind_request('old-completed', 'a'*64)
        old = ledger.reserve(base_url=c.model.BASE_URL, model=c.model.MODEL,
                             input_token_upper_bound=50, output_token_limit=10)
        ledger.reconcile(old, response_model=c.model.MODEL, prompt_tokens=5, completion_tokens=2, total_tokens=7)
        ledger.bind_request('old-unknown', 'b'*64)
        unknown = ledger.reserve(base_url=c.model.BASE_URL, model=c.model.MODEL,
                                 input_token_upper_bound=50, output_token_limit=10)
        ledger.retain_uncertain(unknown, 'old_provider_timeout')
        with pytest.raises(StateStoreError, match='pre-write admission'):
            c.transport(store, ledger).obtain(call)
        assert not sockets['writes']
    monkeypatch.setattr(ModelCallJournal, 'dispatch', original_dispatch)
    raw = (tmp_path/'campaign/research.json').read_bytes()
    prior = json.loads(raw)
    amend_usd_campaign_funding(binding, additional_microusd=20000000,
        expected_receipt_sha256=hashlib.sha256(raw).hexdigest(), reason='User authorized cumulative fixture funding.')
    return store, binding, call, prior, raw


def replay(binding, evidence, monkeypatch):
    import edara.agent.campaign_budget as campaign
    def no_disk(*_): raise AssertionError('replay read live campaign')
    with monkeypatch.context() as patch:
        patch.setattr(campaign, '_checked_path', no_disk)
        reader = lambda name: None if evidence['policy_files'].get(name) is None else evidence['policy_files'][name].encode()
        return _effective_campaign(None, json.loads(evidence['manifest_utf8']), binding,
                                   evidence['receipt'], authority_reader=reader)


def test_funding_resumes_same_unsent_call_and_captures_settlement(tmp_path, monkeypatch):
    store, binding, call, prior, raw = funded(tmp_path, monkeypatch)
    c = native.c
    scope = store.head().run_id
    with store, CampaignLedger(binding, scope_id=scope) as ledger:
        sockets = c.sockets(monkeypatch, 'none')
        result = c.transport(store, ledger).obtain(call)
        assert json.loads(result[0]) == {'answer':'fixture'}
        assert sum(w.startswith(b'POST ') for w in sockets['writes']) == 1
        current = ledger.receipt()
        assert len(current['attempts']) == len(prior['attempts']) == 3
        assert current['attempts'][:2] == prior['attempts'][:2]
        assert current['attempts'][2]['reservation_id'] == prior['attempts'][2]['reservation_id']
        assert current['attempts'][2]['status'] == 'completed'
        assert current['attempts'][2]['charged_cost_microusd'] < prior['attempts'][2]['charged_cost_microusd']
        archive = tmp_path/'campaign/pricing-amendments'/(hashlib.sha256(raw).hexdigest()+'.receipt.json')
        assert archive.read_bytes() == raw
        evidence = ledger.budget_evidence()
        assert len([p for p in evidence['policy_files'] if p.startswith('settlements/')]) == 2
        authority = json.loads(next(v for k,v in evidence['policy_files'].items() if k.endswith('/authority.json')))
        assert authority['original_attempt'] == prior['attempts'][2]
        assert replay(binding, evidence, monkeypatch)[0] == current['policy']
        # The saved response has no second collection or reservation.
        assert c.transport(store, ledger).obtain(call) == result
        assert sockets['connects'] == 1
        assert store.verify()['verdict'] == 'passed'
    with CampaignLedger(binding, scope_id=scope) as ledger:
        assert ledger.receipt() == current


@pytest.mark.parametrize('crash_before_receipt', [False, True])
def test_unsent_witness_survives_reservation_write_crash_and_restart(tmp_path, monkeypatch, crash_before_receipt):
    store, binding, call, prior, _ = funded(tmp_path, monkeypatch)
    c = native.c
    scope = store.head().run_id
    with store:
        with CampaignLedger(binding, scope_id=scope) as ledger:
            record = store.view().get('model_calls', call)
            ledger.bind_request(call, record['request_ref']['sha256'])
            manager = native.recovery.ConnectionRecovery(store, call)
            args = {k: prior['attempts'][-1][k] for k in ('base_url','model','input_token_upper_bound','output_token_limit')}
            with monkeypatch.context() as patch:
                if crash_before_receipt:
                    def stop(_): raise OSError('fixture before receipt commit')
                    patch.setattr(LLMBudgetLedger, '_persist_locked', stop)
                    with pytest.raises(OSError, match='before receipt'):
                        manager.reserve(ledger, **args)
                else:
                    manager.reserve(ledger, **args)
                    assert ledger.budget_evidence()['receipt']['attempts'][-1]['status'] == 'reserved'
        with CampaignLedger(binding, scope_id=scope) as ledger:
            assert ledger.receipt()['attempts'][-1]['status'] == 'billing_uncertain'
            evidence = ledger.budget_evidence()
            replay(binding, evidence, monkeypatch)
            sockets = c.sockets(monkeypatch, 'none')
            result = c.transport(store, ledger).obtain(call)
            assert json.loads(result[0]) == {'answer':'fixture'}
            assert sum(w.startswith(b'POST ') for w in sockets['writes']) == 1
            assert len(ledger.receipt()['attempts']) == 3
            replay(binding, ledger.budget_evidence(), monkeypatch)
        assert store.verify()['verdict'] == 'passed'


def test_settlement_rejects_unrelated_unknown_completed_edits_and_missing_authority(tmp_path, monkeypatch):
    store, binding, call, _, _ = funded(tmp_path, monkeypatch)
    with store, CampaignLedger(binding, scope_id=store.head().run_id) as ledger:
        native.c.sockets(monkeypatch, 'none')
        native.c.transport(store, ledger).obtain(call)
        evidence = ledger.budget_evidence()
        for field in ('missing_authority','missing_witness','authority_request','witness_cost','completed','unrelated_unknown'):
            forged = deepcopy(evidence)
            if field in {'completed','unrelated_unknown'}:
                index = 0 if field == 'completed' else 1
                forged['receipt']['attempts'][index]['error_category'] = 'forged'
            else:
                key = next(k for k in forged['policy_files'] if k.startswith('settlements/')
                           and (k.endswith('authority.json') if 'authority' in field else not k.endswith('authority.json')))
                if field.startswith('missing'):
                    del forged['policy_files'][key]
                else:
                    value = json.loads(forged['policy_files'][key])
                    if field == 'authority_request': value['request_binding']['request_sha256'] = 'a'*64
                    else: value['current_attempt']['charged_cost_microusd'] = 0
                    forged['policy_files'][key] = json.dumps(value)
            with pytest.raises((StateStoreError, ValueError, LLMBudgetError)):
                replay(binding, forged, monkeypatch)
        original = deepcopy(ledger._attempts)
        ledger._attempts[-1]['prompt_tokens'] += 1
        ledger._attempts[-1]['total_tokens'] += 1
        ledger._attempts[-1]['charged_cost_microusd'] += 1
        with pytest.raises(StateStoreError, match='completed'):
            ledger._persist_locked()
        ledger._attempts = original
        before = (tmp_path/'campaign/research.json').read_bytes()
        with pytest.raises(StateStoreError, match='authorization evidence'):
            ledger.reconcile(BudgetReservation('call-0002'), response_model=native.c.model.MODEL,
                             prompt_tokens=5, completion_tokens=2, total_tokens=7)
        assert (tmp_path/'campaign/research.json').read_bytes() == before
