"""An audited committed repair can finish publication without resetting ownership."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import json

import pytest
import native_proposal_fixture as f
from test_engineering_repair_native import interrupted_proposal, preview_for
from edara.agent import engineering_repair as repair, runtime
from edara.agent.store_v2 import AgentStateStoreV2, StateStoreError
from edara.agent.campaign_budget import CampaignLedger


def test_uncommitted_repair_recovery_keeps_frozen_claim_and_source_binding(tmp_path, monkeypatch):
    from edara.agent.stage_checkpoints import change_template, effective_sources
    source, binding, sources = interrupted_proposal(tmp_path, monkeypatch)
    target = tmp_path/'successor'
    with f.open_store(source) as store:
        head = store.head()
        calls = store.view().references('model_calls')
        report = preview_for(store, sources)
        with monkeypatch.context() as stopped:
            def interrupted(*args, **kwargs):
                raise MemoryError('Interrupted before prefix reconstruction')
            stopped.setattr(AgentStateStoreV2, 'copy_prefix_for_replay', interrupted)
            with pytest.raises(MemoryError):
                repair.apply(store, report, target, created_at=f.NOW)
        with CampaignLedger(binding, scope_id=head.run_id) as ledger:
            claims, receipt = ledger.repair_claims(), ledger.receipt()
        changed = dict(sources, **{'audit_memory.py':'e'*64})
        monkeypatch.setattr(runtime, 'package_sources', lambda: changed)
        with pytest.raises(StateStoreError, match='frozen new source'):
            repair.apply(store, report, target, created_at=f.NOW)
        declaration = change_template(sources, changed)
        for row in declaration['changes']:
            row.update(invalidates_from='design_ready', reason='Fixture audit allocation fix')
        with pytest.raises(StateStoreError, match='compatible audit'):
            repair.apply(store, report, target, created_at=f.NOW, audit_changes=declaration)
        for row in declaration['changes']:
            row['invalidates_from'] = 'none'
        result = repair.apply(store, report, target, created_at=f.NOW, audit_changes=declaration,
                              audit_cache_dir=tmp_path/'cache')
        assert result['prefix_audit']['projection_rebuild']['domain_replayed_events'] == 0
        assert result['execution_source_repair_required'] and result['new_model_calls'] == 0
        assert result['audit']['verdict'] == 'passed' and store.head() == head
        with CampaignLedger(binding, scope_id=head.run_id) as ledger:
            assert ledger.repair_claims() == claims and ledger.receipt() == receipt
    with f.open_store(target) as child:
        assert effective_sources(child.view()) == sources
        assert child.view().references('model_calls') == calls
        assert child.view().get('run_control', 'current')['status'] == 'paused'


def test_committed_repair_publication_preserves_claim_history_and_rejects_drift(tmp_path, monkeypatch):
    spec = spec_from_file_location('repair_publication', Path(__file__).parents[1] / 'tools' / 'finish_interrupted_repair.py')
    tool = module_from_spec(spec)
    spec.loader.exec_module(tool)
    source, binding, sources = interrupted_proposal(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, 'CODECS', f.CODECS)
    monkeypatch.setattr(runtime, 'VALIDATORS', f.VALIDATORS)
    target = tmp_path / 'successor'
    staging = tmp_path / 'successor.repair-building-0'
    with AgentStateStoreV2.open(source, codecs=f.CODECS, validators=f.VALIDATORS,
                               writable=False, audit_on_open=False) as store:
        before = store.head()
        calls = store.view().references('model_calls')
        report = preview_for(store, sources)
        original = AgentStateStoreV2.verify
        def interrupted(self, **kwargs):
            if self.run_dir == staging and self.head().sequence == before.sequence + 1:
                raise MemoryError('Simulated aggregate preview/audit peak after commit')
            return original(self, **kwargs)
        with monkeypatch.context() as interruption:
            interruption.setattr(AgentStateStoreV2, 'verify', interrupted)
            with pytest.raises(MemoryError):
                repair.apply(store, report, target, created_at=f.NOW)
        assert store.head() == before and not target.exists()
    with AgentStateStoreV2.open(staging, codecs=f.CODECS, validators=f.VALIDATORS,
                               writable=False, audit_on_open=False) as child:
        head = child.head()
    options = dict(expected_source=before.as_dict(), expected_head=head.as_dict(),
                   expected_preview_sha256=report['preview_sha256'], audit_cache_dir=tmp_path / 'cache')
    with CampaignLedger(binding, scope_id=before.run_id) as ledger:
        original_receipt = ledger.receipt()
        original_claims = ledger.repair_claims()
    with pytest.raises(StateStoreError, match='unique original claim'):
        tool.finish(source, staging, **dict(options, expected_preview_sha256='0' * 64))
    with monkeypatch.context() as drift:
        drift.setattr(runtime, 'package_sources', lambda: {'changed.py': 'c' * 64})
        with pytest.raises(StateStoreError, match='frozen implementation'):
            tool.finish(source, staging, **options)
    marker = staging / 'control' / 'checkpoint-building.json'
    saved = marker.read_bytes()
    marker.write_text(json.dumps(dict(before.as_dict(), sha256='f' * 64)), encoding='utf-8')
    with pytest.raises(StateStoreError, match='marker has another source'):
        tool.finish(source, staging, **options)
    marker.write_bytes(saved)
    with monkeypatch.context() as rejected:
        def reject_audit(self, **kwargs):
            raise StateStoreError('Test audit rejected the committed tail')
        rejected.setattr(AgentStateStoreV2, 'verify', reject_audit)
        with pytest.raises(StateStoreError, match='audit rejected'):
            tool.finish(source, staging, **options)
        assert marker.exists() and not target.exists()
        assert not (staging / 'control' / 'engineering-repair-restored.json').exists()
    from edara.agent.stage_checkpoints import change_template
    changed = dict(sources, **{'hash_memory.py':'c'*64})
    declaration = change_template(sources, changed)
    for row in declaration['changes']:
        row.update(invalidates_from='design_ready',reason='Fixture compatibility declaration')
    with monkeypatch.context() as compatible:
        compatible.setattr(runtime,'package_sources',lambda:changed)
        with pytest.raises(StateStoreError,match='compatible source'):
            tool.finish(source,staging,**options,audit_changes=declaration)
        for row in declaration['changes']:
            row['invalidates_from']='none'
        result = tool.finish(source, staging, **options,audit_changes=declaration)
        assert result['execution_source_repair_required']
    assert result['audit']['verdict'] == 'passed' and result['new_model_calls'] == 0
    assert result['publication_recovered'] and not result['idempotent_reuse']
    assert not staging.exists() and target.exists()
    duplicate = tool.finish(source, staging, **options)
    assert duplicate['idempotent_reuse'] and duplicate['state_ref'] == head.as_dict()
    with CampaignLedger(binding, scope_id=before.run_id) as ledger:
        assert ledger.receipt() == original_receipt and ledger.repair_claims() == original_claims
    with AgentStateStoreV2.open(source, codecs=f.CODECS, validators=f.VALIDATORS,
                               writable=False, audit_on_open=False) as store:
        assert store.head() == before
    with AgentStateStoreV2.open(target, codecs=f.CODECS, validators=f.VALIDATORS,
                               writable=False, audit_on_open=False) as child:
        assert child.head() == head and child.view().references('model_calls') == calls
        assert not child.view().references('subject_calls')
