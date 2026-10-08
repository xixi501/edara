"""Exact format adaptation keeps failed calls and independent science review."""
from copy import deepcopy
import json
import pytest
import native_proposal_fixture as f
from test_research_work_policy_native import configure, bind
from test_agent_native_proposal import advance_to
from edara.agent import proposal_dependency_format as formats
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY, MinimumExperimentDesignSkill)
from edara.agent.store_v2 import ObjectRef, StateStoreError


def test_wire_binding_repairs_without_refreshing_successful_work(tmp_path, monkeypatch, request):
    from edara.agent import engineering_repair as repair, runtime, stage_checkpoints as cp
    from edara.agent.proposal_drafts import CODEC_V5, _validate_dependency_proofs
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.stage_boundary import arm
    from edara.agent.research_memory import CAPSULE_V4_CODEC, CAPSULE_V5_CODEC
    from edara.agent.research_context import NativeResearchContext
    from budget_fixture import _policy
    from test_engineering_repair_native import preview_for
    from test_experiment_commitment import commitment
    configure(monkeypatch)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CODEC_V5, CAPSULE_V4_CODEC, CAPSULE_V5_CODEC))))
    context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0,len(text))], mode='lexical_baseline')
    request.addfinalizer(context.close)
    monkeypatch.setattr(f, 'context_factory', context)
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'checkpoints': cp.validate_continuation_transition})
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    initialize = f.initialize_task
    def add_campaign(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', add_campaign)
    with f.open_store(tmp_path/'source', create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind(loop, transports, monkeypatch)
        from edara.agent.proposal_parts_v5 import decode_inputs
        original = transports[0].response
        def correct_dependency(prompt):
            value = original(prompt)
            body = json.loads(prompt)
            if body['operation'] == 'proposal.composition.dependency_declaration':
                logical = decode_inputs(body['inputs'])
                if logical.get('coverage_feedback'):
                    value['bindings'][0]['requires'] = [value['bindings'][1]['source_id']]
            return value
        monkeypatch.setattr(transports[0], 'response', correct_dependency)
        reviewer = transports[1].response
        def independent(prompt):
            value = reviewer(prompt)
            body = json.loads(prompt)
            if body['operation'] == 'proposal.composition.dependency_coverage':
                logical = decode_inputs(body['inputs'])
                if not logical['candidate_declaration']['bindings'][0]['requires']:
                    value['issues'] = [dict(source_id=value['checked_ids'][0], reason='Include required source.')]
            return value
        monkeypatch.setattr(transports[1], 'response', independent)
        old = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        target = MinimumExperimentDesignSkill(old.workspace, old.proposer, composite='v8',
            dependency_reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer,
            subject_api_catalog=old.subject_api_catalog).skill_spec
        old.proposer.parts_version = 'v8'
        loop.registry._skills[EXPERIMENT_DESIGN_CAPABILITY] = MinimumExperimentDesignSkill(
            old.workspace,old.proposer,composite='v8',dependency_reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer,
            subject_api_catalog=old.subject_api_catalog)
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        arm(store, created_at=f.NOW)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        from edara.agent import proposal_drafts
        save = proposal_drafts.save
        def stop_after_correction(model,record,**kwargs):
            result = save(model,record,**kwargs)
            if record.get('purpose') == 'dependency_declaration' and record['authority_inputs'].get('coverage_feedback'):
                raise InterruptedError('Corrected declaration saved before recheck.')
            return result
        with monkeypatch.context() as interrupted:
            interrupted.setattr(proposal_drafts,'save',stop_after_correction)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW,policy_model=policy)
        loop.pause(created_at=f.NOW,reason_code='engineering_failure',diagnostic={
            'error_type':'OfflineInterruption','message':'Corrected declaration requires source-bound recheck.'})
        old_drafts = dict(store.view().references('proposal_drafts'))
        invalid = [store.read_object(ref) for ref in old_drafts.values()
            if store.read_object(ref)['purpose'] == 'dependency_declaration']
        assert len(invalid) == 2 and all(r['status'] == 'validated' for r in invalid)
        assert sum(store.read_object(ref)['purpose'] == 'dependency_coverage' for ref in old_drafts.values()) == 1
        sources = {'agent/dependency_envelope_fixture.py':'d'*64}
        monkeypatch.setattr(runtime, 'skill_specs', lambda config:[target])
        monkeypatch.setattr(runtime, 'package_sources', lambda:sources)
        head = store.head()
        from edara.agent.context_structured_encoding import WIRE_ENCODING
        changes=cp.change_template(cp.effective_sources(store.view()),sources)
        for row in changes['changes']:row.update(invalidates_from='design_ready',reason='Bind lossless wire; retain all scientific work.')
        report=repair.preview(store,changes,sources,reason='Fit complete sources with explicit lossless encoding.',wire_encoding=WIRE_ENCODING)
        assert report['schema_version']==repair.PREVIEW_WIRE
        assert report['wire_encoding']==WIRE_ENCODING
        assert report['repair']==preview_for(store,sources)['repair']
        seed = report['repair']['seed']
        assert seed['schema_version'] == 'edara.proposal-repair-seed/v3'
        assert seed['normalizations'] == []
        assert len([e for e in seed['entries'] if e['row'].get('purpose') != 'part']) == 3
        repair.apply(store, report, tmp_path/'successor', created_at=f.NOW)
        assert store.head() == head
    with f.open_store(tmp_path/'successor') as child:
        loop, policy, transports = f.setup(child)
        bind(loop, transports, monkeypatch)
        old = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        old.proposer.parts_version = 'v8'
        loop.registry._skills[EXPERIMENT_DESIGN_CAPABILITY] = MinimumExperimentDesignSkill(
            old.workspace, old.proposer, composite='v8', dependency_reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer,
            subject_api_catalog=old.subject_api_catalog)
        declarations = []
        original = transports[0].response
        def observe(prompt):
            if json.loads(prompt)['operation'] == 'proposal.composition.dependency_declaration':
                declarations.append(prompt)
            return original(prompt)
        monkeypatch.setattr(transports[0], 'response', observe)
        loop.resume(created_at=f.NOW, verify=False)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert not declarations
        from edara.agent.context_wire_policy import effective as selected_wire
        assert selected_wire(child.view())==WIRE_ENCODING
        assert selected_wire(child.view(head)) is None
        assert transports[1].sends == 1
        assert old_drafts.items() <= dict(child.view().references('proposal_drafts')).items()
        composition = next(child.read_object(ref) for _,ref in child.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v5')
        assert composition['attempts'][:len(seed['entries'])] == [e['row'] for e in seed['entries']]
        assert composition['extra_attempts'] == seed['extra_attempts'] + 1
        steps = [child.read_object(ref) for _,ref in child.view().references('proposal_drafts')
            if ref.object_schema == 'edara.proposal-local-draft/v5' and child.read_object(ref)['node_id'].startswith('procedures/')]
        assert steps
        step = steps[0]
        proof = step['authority_inputs']['dependency_proofs'][0]
        assert 'declaration_normalization' not in proof
        _validate_dependency_proofs(child.view(), step['authority_inputs'], invocation_id=step['invocation_id'])
        bad = deepcopy(step['authority_inputs'])
        bad['dependency_proofs'][0]['coverage_draft_sha256'] = proof['declaration_draft_sha256']
        with pytest.raises(StateStoreError, match='independent dependency proof'):
            _validate_dependency_proofs(child.view(), bad, invocation_id=step['invocation_id'])
        from edara.agent.proposal_dependency_recheck import validate_source
        rechecked=next(child.read_object(ref) for _,ref in child.view().references('proposal_drafts')
            if child.read_object(ref).get('authority_inputs',{}).get('dependency_recheck'))
        prepared=child.view().get('skill_invocations',rechecked['invocation_id'])
        validate_source(child.view(),prepared,rechecked['authority_inputs'])
        for field,value in [('source_draft_sha256','0'*64),('source_call_id','forged'),
                ('coverage',dict(checked_ids=rechecked['candidate']['checked_ids'],issues=[]))]:
            changed=deepcopy(rechecked['authority_inputs'])
            changed['dependency_recheck'][field]=value
            with pytest.raises(StateStoreError,match='Dependency recheck'):
                validate_source(child.view(),prepared,changed)
        assert not child.view().references('subject_calls')
        assert child.verify()['verdict'] == 'passed'
