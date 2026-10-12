"""Engineering repair ownership is independent of directories and request hashes."""
from copy import deepcopy
from pathlib import Path
import json
import pytest
from budget_fixture import _policy
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.store_v2 import StateStoreError, StateRef

NOW = '2026-10-02T00:00:00Z'
HEAD = StateRef('repair-test', 15, 'a'*64).as_dict()
LINEAGE = 'repair-lineage-' + 'b'*64


def claim(ledger, path, **kwargs):
    options = dict(lineage_id=LINEAGE, source_head=HEAD, source_scope=ledger.scope_id,
        preview_sha256='c'*64, destination=path, created_at=NOW)
    options.update(kwargs)
    return ledger.claim_engineering_repair(**options)


def test_campaign_repair_claim_is_single_owner_across_directories_and_restart(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        before = ledger.receipt()
        original = claim(ledger, tmp_path/'successor')
        assert claim(ledger, tmp_path/'another-directory') == original
        with pytest.raises(StateStoreError, match='different engineering repair'):
            claim(ledger, tmp_path/'third', preview_sha256='d'*64)
        with pytest.raises(StateStoreError, match='transferred ownership'):
            ledger.assert_repair_owner('original')
        with pytest.raises(StateStoreError, match='transferred ownership'):
            ledger.bind_request('old-operation', 'a'*64)
        assert ledger.receipt() == before
    with CampaignLedger(binding, scope_id='original') as ledger:
        assert claim(ledger, tmp_path/'renamed') == original
        assert len(ledger.repair_claims()) == 1
    with CampaignLedger(binding, scope_id=original['successor_scope']) as ledger:
        ledger.assert_repair_owner(ledger.scope_id, directory=tmp_path/'successor')
        with pytest.raises(StateStoreError, match='another run directory'):
            ledger.assert_repair_owner(ledger.scope_id, directory=tmp_path/'copied-successor')


def test_campaign_repair_rerepair_requires_latest_scope_and_same_lineage(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        first = claim(ledger, tmp_path/'first')
    with CampaignLedger(binding, scope_id=first['successor_scope']) as ledger:
        with pytest.raises(StateStoreError, match='retain its original'):
            claim(ledger, tmp_path/'second', lineage_id='repair-lineage-'+'d'*64)
        second = claim(ledger, tmp_path/'second',
                       source_head=dict(HEAD, sequence=25, sha256='e'*64), preview_sha256='f'*64)
        assert second['sequence'] == 2
        assert second['previous_claim_sha256'] is not None
        with pytest.raises(StateStoreError, match='transferred ownership'):
            ledger.assert_repair_owner(first['successor_scope'])
    with CampaignLedger(binding, scope_id='unrelated') as ledger:
        with pytest.raises(StateStoreError, match='latest repair successor'):
            claim(ledger, tmp_path/'fork')
        assert len(ledger.repair_claims()) == 2
        assert ledger.receipt()['totals']['attempted_calls'] == 0


def test_corrupt_campaign_repair_chain_is_rejected(tmp_path):
    from edara.agent.store_v2 import digest
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        first = claim(ledger, tmp_path/'first')
        corrupt = dict(first, source_scope='other', successor_scope='continuation-other')
        directory = Path(binding['directory'])/'engineering-repairs'
        (directory/(digest(corrupt)+'.json')).write_text(json.dumps(corrupt),encoding='utf-8')
        with pytest.raises(StateStoreError, match='forks or'):
            ledger.repair_claims()


def test_new_scientific_operation_uses_new_counter_lineage_but_one_owner_chain(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        first = claim(ledger, tmp_path/'first')
    with CampaignLedger(binding, scope_id=first['successor_scope']) as ledger:
        next_lineage = 'repair-lineage-' + 'e'*64
        second = claim(ledger, tmp_path/'new-science', lineage_id=next_lineage,
            source_head=dict(HEAD, sequence=100, sha256='f'*64), preview_sha256='d'*64,
            new_scientific_operation=True)
        assert second['sequence'] == 1
        assert second['previous_claim_sha256'] is not None
        assert second['lineage_id'] != first['lineage_id']
        with pytest.raises(StateStoreError, match='transferred ownership'):
            ledger.assert_repair_owner(first['successor_scope'])
        assert len(ledger.repair_claims()) == 2
    with CampaignLedger(binding, scope_id=second['successor_scope']) as ledger:
        with pytest.raises(StateStoreError, match='latest repair successor'):
            claim(ledger, tmp_path/'old-lineage-again', new_scientific_operation=True,
                source_head=dict(HEAD, sequence=110, sha256='1'*64))
        assert ledger.receipt()['totals']['attempted_calls'] == 0


def test_helper_replacements_keep_activity_without_resetting_logical_rounds(monkeypatch):
    from edara.agent import engineering_repair as repair, model_transport
    from edara.agent.store_v2 import ObjectRef
    class View:
        def __init__(self):
            self.objects, self.refs = {}, []
        def add(self, call_id, operation, phase):
            number = len(self.refs) * 2 + 1
            req = ObjectRef('repair-test', 'model_request', 'fixture/v1', f'{number:064x}', 1)
            ref = ObjectRef('repair-test', 'model_call', 'fixture/v1', f'{number+1:064x}', 1)
            self.objects[req] = dict(operation_id=operation)
            self.objects[ref] = dict(phase=phase, request_ref=req.as_dict())
            self.refs.append((call_id,ref))
        def references(self, name):
            assert name == 'model_calls'
            return self.refs
        def read_object(self, ref):
            return self.objects[ref]
    view = View()
    # Both actual transports count even though active_calls would hide replaced old.
    view.add('old', 'context4:plan:0:extract:0', 'received')
    view.add('replacement', 'context4:plan:0:extract:0', 'committed')
    view.add('coverage', 'context4:plan:0:coverage:0', 'committed')
    view.add('repair', 'context4:plan:0:extract:1', 'received')
    view.add('unsent', 'context4:plan:0:extract:2', 'prepared')
    view.add('other', 'context4:elsewhere:0:extract:0', 'received')
    times = dict(old=1200,replacement=800,coverage=500,repair=300)
    monkeypatch.setattr(model_transport,'activity_milliseconds',lambda view,key:times[key])
    assert repair._helper_usage(view,'plan') == (2,2800)
    assert repair._helper_usage(view,'no-actual-helper') == (0,0)
    view.add('legacy', 'context:legacy:0:0', 'received')
    times['legacy'] = None
    assert repair._helper_usage(view,'legacy') == (1,None)
    times['old'] = None
    assert repair._helper_usage(view,'plan') == (2,None)


@pytest.mark.parametrize('phase', ['prepared','dispatched'])
def test_repair_refuses_unresolved_model_operation(monkeypatch, phase):
    from edara.agent import engineering_repair as repair, model_recovery, research_revision
    class View:
        def get(self, collection, key):
            return dict(status='paused',reason_code='engineering_failure')
    monkeypatch.setattr(research_revision,'pending_requests',lambda view:[])
    monkeypatch.setattr(model_recovery,'active_calls',lambda view:[('unknown',dict(phase=phase))])
    with pytest.raises(StateStoreError,match='prepared or unknown'):
        repair._frontier(View(),[])


def test_repair_cannot_replace_pending_scientific_revision(monkeypatch):
    from edara.agent import engineering_repair as repair, research_revision
    class View:
        def get(self, collection, key):
            return dict(status='paused',reason_code='engineering_failure')
    monkeypatch.setattr(research_revision,'pending_requests',lambda view:[{'request_id':'scientific-request'}])
    with pytest.raises(StateStoreError,match='scientific revision'):
        repair._frontier(View(),[])


def test_repair_successor_requires_exact_live_campaign_claim(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from edara.agent import engineering_repair as repair, stage_checkpoints as cp
    saved = dict(successor_scope='continuation-test',source_scope='old',preview_sha256='a'*64)
    monkeypatch.setattr(cp,'execution_scope',lambda view:'continuation-test')
    monkeypatch.setattr(repair,'_records',lambda view, **kwargs:[(100,dict(branch_id='continuation-test',campaign_claim=saved))])
    store = SimpleNamespace(view=lambda:SimpleNamespace(references=lambda collection:()),run_dir=tmp_path)
    claims = []
    ledger = SimpleNamespace(assert_repair_owner=lambda *a,**kw:None,repair_claims=lambda:claims)
    with pytest.raises(StateStoreError,match='complete original campaign'):
        repair.assert_active_scope(store,ledger)
    claims.append(dict(saved,preview_sha256='b'*64))
    with pytest.raises(StateStoreError,match='complete original campaign'):
        repair.assert_active_scope(store,ledger)
    claims[:] = [saved]
    repair.assert_active_scope(store,ledger)


def test_apply_refuses_a_copied_successor_before_claiming_another_branch(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from edara.agent import engineering_repair as repair, stage_checkpoints as cp
    from edara.agent.store_v2 import digest
    binding = create_usd_campaign(tmp_path/'campaign',policy=_policy(),scope_limits_microusd={})
    with CampaignLedger(binding,scope_id='original') as ledger:
        first = claim(ledger,tmp_path/'owner')
    later_head = StateRef('repair-test',25,'e'*64)
    store = SimpleNamespace(_writer_handle=object(),head=lambda:later_head,
        view=lambda:SimpleNamespace(references=lambda collection:()),run_dir=tmp_path/'copied-old-successor')
    monkeypatch.setattr(repair,'_config',lambda view:dict(campaign=binding))
    monkeypatch.setattr(cp,'execution_scope',lambda view:first['successor_scope'])
    monkeypatch.setattr(cp,'ancestor_scopes',lambda view:['original'])
    report = dict(schema_version=repair.PREVIEW,source_head=later_head.as_dict(),
        source_scope=first['successor_scope'],campaign=binding)
    report['preview_sha256'] = digest(report)
    with pytest.raises(StateStoreError,match='another run directory'):
        repair.apply(store,report,tmp_path/'unauthorized-next',created_at=NOW)
    with CampaignLedger(binding,scope_id=first['successor_scope']) as ledger:
        assert ledger.repair_claims() == [first]
    assert not (tmp_path/'unauthorized-next').exists()
