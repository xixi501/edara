"""Checkpoint-only frozen Reviewer aliases, without provider access."""
from copy import deepcopy
import hashlib
import json

import pytest

from edara.agent.campaign_budget import create_usd_campaign
from edara.agent.store_v2 import StateStoreError
from evaluation import checkpoint_runner as cr, direction_checkpoint as cp
from evaluation.passage_pilot import PilotCalls
from test_direction_checkpoint_v2 import setup, fake_transport


def alias_setup(tmp_path, monkeypatch):
    config, point, source, model = setup(tmp_path, monkeypatch)
    policy = json.loads((tmp_path/'campaign/campaign.json').read_bytes())['policy']
    # The live ledger may know more aliases than this historical source allows.
    policy['pricing'][0]['response_model_aliases'] = [model, 'MODEL-A', 'Model-A']
    config['campaign'] = create_usd_campaign(tmp_path/'alias-campaign', policy=policy,
        scope_limits_microusd={'local-comparison': 1000000})
    config['billing_policy'] = deepcopy(policy)
    config['billing_policy']['pricing'][0]['response_model_aliases'] = [model, 'MODEL-A']
    freeze_config(source, config)
    return config, point, source, model


def freeze_config(source, config):
    raw = json.dumps(config).encode()
    source.read_blob = lambda ref: raw


def retained_hashes(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


def test_frozen_alias_recovers_saved_response_without_request_or_cost(tmp_path, monkeypatch):
    config, point, source, model = alias_setup(tmp_path, monkeypatch)
    sent = fake_transport(monkeypatch, 'MODEL-A')
    root = tmp_path/'pilot'
    # Reproduce the old strict checker after successful provider delivery and
    # ledger settlement, then recover those exact files using the new checker.
    with monkeypatch.context() as old:
        old.setattr(PilotCalls, '_chat_response_matches',
                    lambda self, setting, response: response == setting['identity']['model_id'])
        with cp.CheckpointLedger(config['campaign']) as ledger:
            first = cp.run_checkpoint_v2(point, source_view=source, root=root, config=config, ledger=ledger)
            assert first['status'] == 'no_valid_response' and len(sent) == 2
            before = ledger.receipt()['totals']
            assert all(a['status'] == 'completed' for a in ledger.receipt()['attempts'])
    originals = retained_hashes(root)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs = dict(source_view=source, root=root, config=config, ledger=ledger)
        report = cp.run_checkpoint_v2(point, **kwargs)
        assert report['status'] == 'completed' and len(report['evaluations']) == 4
        assert len(sent) == 2 and ledger.receipt()['totals'] == before
        assert all(row['response_reused'] for row in report['observations'])
        assert cp.run_checkpoint_v2(point, **kwargs) == report
        assert ledger.receipt()['totals'] == before and len(sent) == 2
    assert all(retained_hashes(root)[name] == sha for name, sha in originals.items())


@pytest.mark.parametrize('mismatch', ['unlisted_alias', 'wrong_endpoint', 'wrong_model'])
def test_live_ledger_alias_cannot_expand_frozen_reviewer_authority(tmp_path, monkeypatch, mismatch):
    config, point, source, _ = alias_setup(tmp_path, monkeypatch)
    response_model = 'Model-A' if mismatch == 'unlisted_alias' else 'MODEL-A'
    if mismatch == 'wrong_endpoint':
        config['billing_policy']['pricing'][0]['base_url'] = 'https://another.test/v1'
    elif mismatch == 'wrong_model':
        config['billing_policy']['pricing'][0]['model'] = 'another-model'
    freeze_config(source, config)
    sent = fake_transport(monkeypatch, response_model)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs = dict(source_view=source, root=tmp_path/'pilot', config=config, ledger=ledger)
        first = cp.run_checkpoint_v2(point, **kwargs)
        assert first['status'] == 'no_valid_response'
        assert first['diagnostics'][0]['role'] == 'blind'
        before = ledger.receipt()['totals']
        second = cp.run_checkpoint_v2(point, **kwargs)
        assert second['status'] == 'no_valid_response'
        assert len(sent) == 2 and ledger.receipt()['totals'] == before


def test_alias_configuration_must_equal_original_source_capsule(tmp_path, monkeypatch):
    config, point, source, _ = alias_setup(tmp_path, monkeypatch)
    sent = fake_transport(monkeypatch, 'MODEL-A')
    forged = deepcopy(config)
    forged['billing_policy']['pricing'][0]['response_model_aliases'].append('Model-A')
    with cp.CheckpointLedger(config['campaign']) as ledger:
        with pytest.raises(StateStoreError, match='source run frozen'):
            cp.run_checkpoint_v2(point, source_view=source, root=tmp_path/'pilot', config=forged, ledger=ledger)
        assert ledger.receipt()['totals']['attempted_calls'] == 0 and not sent


def test_legacy_pilot_keeps_exact_response_identity(tmp_path, monkeypatch):
    config, _, source, _ = alias_setup(tmp_path, monkeypatch)
    sent = fake_transport(monkeypatch, 'MODEL-A')
    point = cp.capture(source, checkpoint_kind='candidate_selection', candidates=[])
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs = dict(source_view=source, root=tmp_path/'legacy', config=config, ledger=ledger)
        with pytest.raises(StateStoreError, match='identity or usage'):
            cp.run_checkpoint(point, **kwargs)
        before = ledger.receipt()['totals']
        with pytest.raises(StateStoreError, match='identity or usage'):
            cp.run_checkpoint(point, **kwargs)
        assert len(sent) == 2 and ledger.receipt()['totals'] == before
