"""Complete native development design, dependencies, review, and durable stop."""
import json
import pytest
import native_proposal_fixture as f
from test_proposal_parts_v6_native import configure as configure_v6, bind as bind_v6
from test_proposal_review_v3_native import bind_review
from test_agent_native_proposal import advance_to
from test_experiment_commitment import commitment
from edara.agent.research_work_policy import POLICY
from edara.agent.proposal_drafts import CODEC_V4
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY, EXECUTION_CARD_CAPABILITY, MinimumExperimentDesignSkill,
    ProposalDesignReviseSkill, ProposalDesignReviewSkill)
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA


def configure(monkeypatch):
    configure_v6(monkeypatch)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CODEC_V4))))
    initialize = f.initialize_task
    def configured(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['work_policy'] = POLICY
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configured)


def bind(loop, transports, monkeypatch):
    bind_v6(loop, transports, monkeypatch)
    bind_review(loop, transports, monkeypatch)
    old_review = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
    old_review.reviewer.review_version = 'v4'
    loop.registry._skills[DESIGN_REVIEW_CAPABILITY] = ProposalDesignReviewSkill(
        old_review.workspace, old_review.reviewer, old_review.proposer_identity, batched=True)
    for capability, cls in ((EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill),
                           (DESIGN_REVISE_CAPABILITY, ProposalDesignReviseSkill)):
        old = loop.registry.resolve(capability)
        old.proposer.parts_version = 'v7'
        extra = dict(subject_api_catalog=old.subject_api_catalog) if capability == EXPERIMENT_DESIGN_CAPABILITY else {}
        loop.registry._skills[capability] = cls(old.workspace, old.proposer, composite='v7',
            dependency_reviewer=old_review.reviewer, **extra)


def test_native_development_design_review_and_execution_card(tmp_path, monkeypatch):
    from edara.agent.stage_boundary import arm
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind(loop, transports, monkeypatch)
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        arm(store, created_at=f.NOW)
        advance_to(loop, policy, EXECUTION_CARD_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        drafts = [store.read_object(ref) for _, ref in store.view().references('proposal_drafts')]
        assert {row['schema_version'] for row in drafts} == {'edara.proposal-local-draft/v4'}
        assert {row['role'] for row in drafts} == {'proposer', 'scientific_reviewer'}
        dossier = next(store.read_object(ref) for _, ref in store.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-review-dossier/v2')
        assert dossier['attempts'][0]['status'] == 'invalid'
        assert dossier['final_response']['issues'] == []
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused'
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_native_policy_repair_retains_accepted_analysis_and_coverage(tmp_path, monkeypatch, request):
    from edara.agent import proposal_drafts, engineering_repair as repair, runtime, stage_checkpoints as cp
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.stage_boundary import arm
    from budget_fixture import _policy
    from test_engineering_repair_native import preview_for
    from test_experiment_commitment import commitment
    configure_v6(monkeypatch)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CODEC_V4))))
    from edara.agent.research_memory import CAPSULE_V4_CODEC, CAPSULE_V5_CODEC
    from edara.agent.research_context import NativeResearchContext
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CAPSULE_V4_CODEC, CAPSULE_V5_CODEC))))
    context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0, len(text))], mode='lexical_baseline')
    request.addfinalizer(context.close)
    monkeypatch.setattr(f, 'context_factory', context)
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'checkpoints': cp.validate_continuation_transition})
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(), scope_limits_microusd={})
    initialize = f.initialize_task
    def add_campaign(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', add_campaign)
    source = tmp_path / 'source'
    with f.open_store(source, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_v6(loop, transports, monkeypatch)
        old_skill = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        target_spec = MinimumExperimentDesignSkill(old_skill.workspace, old_skill.proposer,
            composite='v7', dependency_reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer,
            subject_api_catalog=old_skill.subject_api_catalog).skill_spec
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        arm(store, created_at=f.NOW)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        save = proposal_drafts.save
        def interrupt_after_coverage(model, record, **kwargs):
            result = save(model, record, **kwargs)
            if record.get('purpose') == 'dependency_coverage':
                raise InterruptedError('Complete coverage persisted before procedures.')
            return result
        with monkeypatch.context() as interrupted:
            interrupted.setattr(proposal_drafts, 'save', interrupt_after_coverage)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW, policy_model=policy)
        loop.pause(created_at=f.NOW, reason_code='engineering_failure',
            diagnostic={'error_type': 'OfflineInterruption', 'message': 'Fixture dependency recovery.'})
        source_head = store.head()
        old_drafts = dict(store.view().references('proposal_drafts'))
        sources = {'agent/proposal_dependency_fixture.py': 'c' * 64}
        monkeypatch.setattr(runtime, 'skill_specs', lambda config: [target_spec])
        monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
        changes = cp.change_template(cp.effective_sources(store.view()), sources)
        for item in changes['changes']:
            item.update(invalidates_from='design_ready', reason='Bind development policy; preserve scientific materials.')
        report = repair.preview(store, changes, sources, reason='Replace fixed quotas with verified progress.', work_policy=POLICY)
        assert report['repair']['seed']['work_policy'] == POLICY
        assert report['repair']['seed']['counts']['execution'] == 2
        assert report['repair']['seed']['extra_attempts'] == 2
        repair.apply(store, report, tmp_path / 'successor', created_at=f.NOW)
        assert store.head() == source_head
    # A new source defect can be discovered before any successor call is
    # prepared. Re-repair must preserve the exact seed and consume it once.
    with f.open_store(tmp_path / 'successor') as child:
        from copy import deepcopy
        from edara.agent.store_v2 import StateStoreError
        prior_head = child.head()
        again = preview_for(child, sources)
        assert again['repair'] == report['repair']
        altered = deepcopy(target_spec)
        altered['skill_version'] = 'v999'
        from edara.agent.skill_contracts import build_skill_spec
        altered = build_skill_spec(**{k:v for k,v in altered.items()
            if k not in {'schema_version','skill_spec_id'}})
        monkeypatch.setattr(runtime, 'skill_specs', lambda config: [altered])
        with pytest.raises(StateStoreError, match='retain its target Skill'):
            preview_for(child, sources)
        monkeypatch.setattr(runtime, 'skill_specs', lambda config: [target_spec])
        repair.apply(child, again, tmp_path / 'successor-again', created_at=f.NOW)
        assert child.head() == prior_head
    with f.open_store(tmp_path / 'successor-again') as child:
        assert repair.pending_repair(child.view())['seed'] == report['repair']['seed']
        assert dict(child.view().references('proposal_drafts')) == old_drafts
        loop, policy, transports = f.setup(child)
        bind(loop, transports, monkeypatch)
        # A fresh planner would now split dependency packets. Previously read
        # sources must keep their original successful proofs and call history.
        from edara.agent.proposal_parts_v5 import decode_inputs
        for model in loop.model_ports[-2:]:
            previous_fits = model.context_fits
            model.context_fits = lambda previous_fits=previous_fits, **kw: (
                len(decode_inputs(json.loads(kw['prompt'])['inputs']).get('source_packet', [])) <= 1
                and previous_fits(**kw))
        loop.resume(created_at=f.NOW, verify=False)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert repair.pending_repair(child.view()) is None
        assert transports[1].sends == 0
        assert transports[0].sends == 1
        assert old_drafts.items() <= dict(child.view().references('proposal_drafts')).items()
        records = [child.read_object(ref) for _, ref in child.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v4']
        assert len(records) == 1
        assert records[0]['extra_attempts'] == 2
        assert sum(row.get('purpose') == 'dependency_coverage' for row in records[0]['attempts']) == 1
        assert child.verify()['verdict'] == 'passed'
