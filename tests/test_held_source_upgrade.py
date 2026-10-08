"""Source upgrades preserve a real native design and its unreleased boundary."""
from copy import deepcopy
import json
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from budget_fixture import _policy
from edara.agent import engineering_repair as repair, runtime, stage_boundary as boundary, stage_checkpoints as cp
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.contracts import canonical_json_bytes
from edara.agent.research_work_policy import POLICY, effective
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA


def test_held_design_source_upgrade_preserves_science_and_one_campaign_owner(tmp_path,monkeypatch,request):
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(),scope_limits_microusd={})
    initialize=base.initialize_task
    def with_campaign(store,root):
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign']=binding
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',with_campaign)
    source=tmp_path/'source'
    old_sources={'agent/source-upgrade-fixture.py':'a'*64}
    sources={'agent/source-upgrade-fixture.py':'b'*64}
    with base.open_store(source,source_manifest={'runtime_schema':'edara.agent-runtime/v1','package_sources':old_sources}) as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch)
        request.addfinalizer(loop.research_context.close)
        boundary.arm(store,created_at=base.NOW)
        status=loop.run(clock=lambda:base.NOW,policy_model=policy)
        assert status['reason_code']=='stage_boundary_reached',status
        assert not subject.calls and not store.view().references('subject_calls')
        original=boundary.status(store.view())['design']
        head=store.head()
        retained={name:dict(store.view().references(name)) for name in
            ('research_artifacts','model_calls','proposal_drafts','executions','skill_invocations')}
        root_before=store.view().get('task','root')
        specs=[skill.skill_spec for _,skill in sorted(loop.registry._skills.items())]
        monkeypatch.setattr(runtime,'skill_specs',lambda config:specs)
        monkeypatch.setattr(runtime,'package_sources',lambda:sources)
        changes=cp.change_template(old_sources,sources)
        for row in changes['changes']:
            row.update(invalidates_from='analysis',reason='New executable analysis capability preserves every reviewed scientific definition.')
        invalid=deepcopy(changes)
        invalid['changes'][0]['invalidates_from']='design_ready'
        with pytest.raises(StateStoreError,match='retained reviewed design'):
            repair.preview(store,invalid,sources,reason='An invalidating source change must not retain design approval.')
        report=repair.preview(store,changes,sources,reason='Install analysis support while retaining the unreleased design.')
        assert report['schema_version']==repair.PREVIEW_HELD
        assert report['repair']['schema_version']==repair.HELD_REPAIR
        assert 'seed' not in report['repair'] and report['automatic_dispatch'] is False
        assert store.head()==head
        with CampaignLedger(binding,scope_id=cp.execution_scope(store.view())) as ledger:
            receipt_before=ledger.receipt()
        codecs=tuple(store._codecs.values());validators=store._validators
        result=repair.apply(store,report,tmp_path/'successor',created_at=base.NOW)
        assert result['prefix_audit']['verdict']==result['audit']['verdict']=='passed'
        assert result['new_model_calls']==0 and result['status']=='paused'
        assert store.head()==head
        with CampaignLedger(binding,scope_id=report['source_scope']) as ledger:
            assert ledger.receipt()==receipt_before
            with pytest.raises(StateStoreError,match='transferred ownership'):
                ledger.assert_repair_owner(report['source_scope'])
    with AgentStateStoreV2.open(tmp_path/'successor',codecs=codecs,validators=validators,writable=True) as child:
        assert boundary.status(child.view())['state']=='awaiting_release'
        assert boundary.status(child.view())['design']==original
        assert child.view().get('task','root')==root_before
        assert effective(child.view())==POLICY
        assert cp.effective_sources(child.view())==sources
        assert repair.pending_repair(child.view()) is None
        assert repair.active_repair(child.view()) is None
        for name,refs in retained.items():assert dict(child.view().references(name))==refs
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(child.view(),original['execution_card_sha256'])
        with CampaignLedger(binding,scope_id=cp.execution_scope(child.view()),ancestor_scopes=cp.ancestor_scopes(child.view())) as ledger:
            repair.assert_active_scope(child,ledger)
            assert ledger.receipt()==receipt_before
        assert cp.preview(child,cp.change_template(sources,sources),sources)['selected'] is None
        # A second actual implementation change retains the same ownership lineage.
        next_sources={'agent/source-upgrade-fixture.py':'c'*64}
        monkeypatch.setattr(runtime,'package_sources',lambda:next_sources)
        changes=cp.change_template(sources,next_sources)
        for row in changes['changes']:
            row.update(invalidates_from='analysis',reason='A second bounded analysis fix preserves reviewed material and actual history.')
        second=repair.preview(child,changes,next_sources,reason='Continue the same campaign after a second analysis fix.')
        assert second['repair']['lineage_id']==report['repair']['lineage_id']
        restored=repair.apply(child,second,tmp_path/'second-successor',created_at=base.NOW)
        assert restored['campaign_claim']['sequence']==2
        assert restored['audit']['verdict']=='passed'


@pytest.mark.parametrize('fault',['released','subject','pending_turn','pending_context','received','policy'])
def test_held_source_upgrade_rejects_nonidle_or_released_work(monkeypatch,fault):
    from types import SimpleNamespace
    from edara.agent import research_work_policy,turn_state,context_management
    monkeypatch.setattr(context_management,'pending_plans',lambda view:[object()] if fault=='pending_context' else [])
    policy=None if fault=='policy' else POLICY
    monkeypatch.setattr(research_work_policy,'effective',lambda view:policy)
    monkeypatch.setattr(boundary,'status',lambda view:dict(state='released' if fault=='released' else 'awaiting_release'))
    monkeypatch.setattr(turn_state,'pending_turn',lambda view:{} if fault=='pending_turn' else None)
    view=SimpleNamespace(references=lambda name:[('actual','source')] if name=='subject_calls' and fault=='subject' else [])
    calls=[('actual',dict(phase='received'))] if fault=='received' else []
    with pytest.raises(StateStoreError,match='idle unreleased'):
        repair._held_design_frontier(view,POLICY,calls)
