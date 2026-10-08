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


def test_exact_envelope_normalization_keeps_strict_source_validation():
    from test_research_work_policy import development_parts
    from edara.agent.proposal_parts_v6 import materialize_response
    _, model, port, args, _ = development_parts()
    port.design_experiment_parts(**args)
    authority = next(record['authority_inputs'] for record, _ in model.drafts
        if record.get('purpose') == 'dependency_declaration')
    raw = dict(schema_version='edara.proposal-dependency-declaration/v1',
        bindings=[dict(source_id=s, scope='global', step_ids=[], requires=[])
            for s in authority['source_ids']])
    expected = {k:v for k,v in raw.items() if k != 'schema_version'}
    assert formats.normalize(raw, authority) == expected
    assert 'schema_version' in raw
    with pytest.raises(StateStoreError):
        materialize_response('execution_dependencies/0', raw, authority)
    new_authority = deepcopy(authority)
    new_authority['composition']['implementation'] = 'proposal-parts/v8'
    assert materialize_response('execution_dependencies/0', raw, new_authority) == (raw, expected)
    for invalid in (raw | {'extra': True}, raw | {'schema_version': 'unknown'},
                    raw | {'bindings': []}, raw | {'bindings': [dict(
                        source_id='nonexistent',scope='global',step_ids=[],requires=[])]}):
        with pytest.raises(StateStoreError):
            formats.normalize(invalid, authority)


def test_saved_response_normalization_preserves_failed_history_and_requires_independent_coverage(tmp_path, monkeypatch, request):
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
        original = transports[0].response
        def with_header(prompt):
            value = original(prompt)
            if json.loads(prompt)['operation'] == 'proposal.composition.dependency_declaration':
                value['schema_version'] = 'edara.proposal-dependency-declaration/v1'
            return value
        monkeypatch.setattr(transports[0], 'response', with_header)
        old = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        target = MinimumExperimentDesignSkill(old.workspace, old.proposer, composite='v8',
            dependency_reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer,
            subject_api_catalog=old.subject_api_catalog).skill_spec
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        arm(store, created_at=f.NOW)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused', loop.status()
        old_drafts = dict(store.view().references('proposal_drafts'))
        invalid = [store.read_object(ref) for ref in old_drafts.values()
            if store.read_object(ref)['purpose'] == 'dependency_declaration']
        assert len(invalid) == 2 and all(r['status'] == 'unvalidated' for r in invalid)
        assert not any(store.read_object(ref)['purpose'] == 'dependency_coverage' for ref in old_drafts.values())
        sources = {'agent/dependency_envelope_fixture.py':'d'*64}
        monkeypatch.setattr(runtime, 'skill_specs', lambda config:[target])
        monkeypatch.setattr(runtime, 'package_sources', lambda:sources)
        head = store.head()
        report = preview_for(store, sources)
        seed = report['repair']['seed']
        assert seed['schema_version'] == 'edara.proposal-repair-seed/v3'
        assert len(seed['normalizations']) == 1
        selected = max(invalid, key=lambda r:r['ordinal'])
        assert seed['normalizations'][0]['source_call_id'] == selected['call_id']
        assert sum(e['row']['status'] == 'invalid' for e in seed['entries']) >= 2
        tampered = deepcopy(seed)
        tampered['normalizations'][0]['candidate']['bindings'] = []
        with pytest.raises(StateStoreError, match='normalization'):
            formats.validate_adaptations(tampered)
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
        assert proof['declaration_normalization'] == seed['normalizations'][0]
        _validate_dependency_proofs(child.view(), step['authority_inputs'], invocation_id=step['invocation_id'])
        bad = deepcopy(step['authority_inputs'])
        bad['dependency_proofs'][0]['coverage_draft_sha256'] = proof['declaration_draft_sha256']
        with pytest.raises(StateStoreError, match='independent dependency proof'):
            _validate_dependency_proofs(child.view(), bad, invocation_id=step['invocation_id'])
        assert not child.view().references('subject_calls')
        assert child.verify()['verdict'] == 'passed'
