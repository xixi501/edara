"""V6 two-role dependency evidence through real journal and replay."""
import json
import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_proposal_parts_v5_native import configure_owned, bind_owned
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY, MinimumExperimentDesignSkill, ProposalDesignReviseSkill)
from edara.agent.proposal_drafts import CODEC_V3
from edara.agent.store_v2 import ObjectRef
from edara.agent.proposal_parts_v5 import decode_inputs


def configure(monkeypatch):
    configure_owned(monkeypatch)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CODEC_V3))))
    initialize = f.initialize_task
    def configured(store, root):
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.task_state import CAPSULE_SCHEMA
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['scientific_reviewer'].update(request_input_token_bound=120000,
            request_output_token_bound=32768, max_input_tokens=20000000,
            max_output_tokens=2400000, max_calls=576, model_context_window=1048576,
            output_reserve=32768, safety_margin=512)
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configured)


def bind(loop, transports, monkeypatch):
    bind_owned(loop, transports, monkeypatch)
    reviewer = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer
    reviewer.model.parameters['max_tokens'] = 32768
    for capability, cls in ((EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill), (DESIGN_REVISE_CAPABILITY, ProposalDesignReviseSkill)):
        old = loop.registry.resolve(capability)
        old.proposer.parts_version = 'v6'
        extra = dict(subject_api_catalog=old.subject_api_catalog) if capability == EXPERIMENT_DESIGN_CAPABILITY else {}
        loop.registry._skills[capability] = cls(old.workspace, old.proposer, composite='v6', dependency_reviewer=reviewer, **extra)
    for transport in transports:
        original = transport.response
        def response(prompt, original=original):
            body = json.loads(prompt)
            operation = body.get('operation')
            if operation in {'proposal.composition.dependency_declaration', 'proposal.composition.dependency_coverage'}:
                logical = decode_inputs(body['inputs'])
                ids = [r['source_id'] for r in logical['source_packet']]
                if operation.endswith('dependency_declaration'):
                    return dict(bindings=[dict(source_id=key, scope='global', step_ids=[], requires=[]) for key in ids])
                return dict(checked_ids=ids, issues=[])
            return original(prompt)
        monkeypatch.setattr(transport, 'response', response)


def test_native_v6_independent_coverage_drafts_commit_and_replay(tmp_path, monkeypatch):
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind(loop, transports, monkeypatch)
        from test_experiment_commitment import commitment
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        drafts = [store.read_object(ref) for _, ref in store.view().references('proposal_drafts')]
        assert {row.get('role') for row in drafts} == {'proposer', 'scientific_reviewer'}
        coverage = next(row for row in drafts if row['purpose'] == 'dependency_coverage')
        assert coverage['accounting_owner'] == 'execution'
        assert transports[1].sends == 1
        records = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v3']
        assert len(records) == 1
        assert records[0]['extra_attempts'] == 2
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_native_v6_repair_inherits_all_coverage_and_replays_without_new_reviewer(tmp_path, monkeypatch, request):
    from edara.agent import proposal_drafts, engineering_repair as repair, runtime, stage_checkpoints as cp
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.stage_boundary import arm
    from budget_fixture import _policy
    from test_engineering_repair_native import preview_for
    from test_experiment_commitment import commitment
    configure(monkeypatch)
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
        bind(loop, transports, monkeypatch)
        target_spec = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY).skill_spec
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
        report = preview_for(store, sources)
        assert report['repair']['seed']['counts']['execution'] == 2
        assert report['repair']['seed']['extra_attempts'] == 2
        repair.apply(store, report, tmp_path / 'successor', created_at=f.NOW)
        assert store.head() == source_head
    with f.open_store(tmp_path / 'successor') as child:
        loop, policy, transports = f.setup(child)
        bind(loop, transports, monkeypatch)
        loop.resume(created_at=f.NOW, verify=False)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert repair.pending_repair(child.view()) is None
        assert transports[1].sends == 0
        assert transports[0].sends == 1
        assert old_drafts.items() <= dict(child.view().references('proposal_drafts')).items()
        records = [child.read_object(ref) for _, ref in child.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v3']
        assert len(records) == 1
        assert records[0]['extra_attempts'] == 2
        assert sum(row.get('purpose') == 'dependency_coverage' for row in records[0]['attempts']) == 1
        assert child.verify()['verdict'] == 'passed'
