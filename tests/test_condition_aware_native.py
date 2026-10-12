"""Native journal consumer test using synthetic saved responses, no live calls."""
from copy import deepcopy
import json
import pytest

import native_proposal_fixture as f
from edara.agent import proposal_conditions as c, proposal_rubrics as r
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA
from test_condition_aware_runtime import CONFIG, authored


def test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, *, recover=False, native_context=False, composition=False, id_delivery=False, response_recovery=False):
    from edara.agent.native_proposal_state import NativeEvidenceBindSkill
    from edara.agent.proposal_skills import ProposalDesignCapabilityPack, PROPOSAL_CAPABILITIES
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.proposal_condition_runtime import CANDIDATE_FIELDS, COMPARISON_FIELDS
    from edara.agent import proposal_delivery as d
    from test_agent_native_proposal import advance_to
    from test_proposal_conditions import bundle, comparison_fields
    from test_proposal_delivery import plan_for
    from proposal_fixture import FakeProposer
    profile = dict(CONFIG, schema_version='edara.condition-aware-proposal-config/v2') if composition else CONFIG

    if id_delivery:
        from edara.agent import work_successor
        monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, work_successor.CODEC, work_successor.ID_CODEC))))
        monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'work_successor': work_successor.validate_transition})

    if recover or response_recovery:
        from edara.agent import stage_checkpoints as cp
        monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'checkpoints': cp.validate_continuation_transition})
        from edara.agent.research_memory import CAPSULE_V4_CODEC, CAPSULE_V5_CODEC
        monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CAPSULE_V4_CODEC, CAPSULE_V5_CODEC))))
    initialize = f.initialize_task
    def configure(store, root):
        from edara.agent.research_work_policy import FULL_POLICY
        from edara.agent.proposal_consumer import JOINT
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config.update(condition_aware_proposal=profile, proposal_rubrics=r.configuration(),
            work_policy=FULL_POLICY, proposal_consumer=JOINT)
        if recover or response_recovery:
            from edara.agent.campaign_budget import create_usd_campaign
            from budget_fixture import _policy
            config['campaign'] = create_usd_campaign(tmp_path/'campaign',
                policy=_policy(max_cost=30_000_000), scope_limits_microusd={store.run_id: 24_000_000})
        supported = {'proposal.problem.anchor', 'proposal.hypothesis.compose',
            'proposal.hypothesis.select', 'proposal.method.design', 'proposal.experiment.design',
            'proposal.design.review'}
        root['allowed_capabilities'] = sorted(set(root['allowed_capabilities']) -
            (set(PROPOSAL_CAPABILITIES) - supported))
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configure)
    from contextlib import ExitStack
    with ExitStack() as stack:
        store = stack.enter_context(f.open_store(tmp_path/'source' if recover or response_recovery else tmp_path, create=True))
        loop, policy, transports = f.setup(store, initialize=True)
        def install(loop):
            old = loop.registry.resolve('proposal.method.design')
            proposer = old.proposer
            reviewer = loop.registry.resolve('proposal.design.review').reviewer
            for port in (proposer, reviewer):
                port.rubrics = r.configuration()
                port.condition_aware_proposal = profile
            skills = [NativeEvidenceBindSkill(old.workspace, rubrics=r.configuration()),
                *ProposalDesignCapabilityPack(old.workspace, proposer, reviewer).skills()]
            keep = {s.skill_spec['capability_id'] for s in skills}
            for cap in set(PROPOSAL_CAPABILITIES) - keep:
                loop.registry._skills.pop(cap, None)
            for skill in skills:
                loop.registry._skills[skill.skill_spec['capability_id']] = skill
        install(loop)
        ensure_implementation_binding(store, sources={'fixture': 'a' * 64},
            skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)],
            created_at=f.NOW)
        if recover:
            from test_checkpoint_evidence_recovery import recover_at_anchor
            destination, report = recover_at_anchor(store, loop, policy, transports, tmp_path, monkeypatch)
            store.close()
            store = stack.enter_context(f.open_store(destination))
            if native_context:
                from edara.agent.research_context import NativeResearchContext
                context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0, len(text))],
                    mode='lexical_baseline')
                stack.callback(context.close)
                monkeypatch.setattr(f, 'context_factory', context)
            loop, policy, transports = f.setup(store)
            install(loop)
            loop.resume(created_at=f.NOW, verify=False)
        original_author, original_review = [t.response for t in transports]
        seen = []

        def author(prompt):
            body = json.loads(prompt.split('\n<output_correction>', 1)[0])
            op, inputs = body['operation'], body['inputs']
            seen.append((op, deepcopy(inputs)))
            if op == 'synthesize_problem':
                payload = {k: v for k, v in bundle()[0].items() if k in {
                    'research_question', 'constraints', 'non_goals', 'success_conditions', 'uncertainties', 'gap'}}
                payload['gap']['evidence_ids'] = [inputs['evidence_view']['evidence'][0]['evidence_id']]
                value = authored(payload)
                for row in value['alignment']: row['paths'] = ['/research_question']
                return value
            if op == 'compose_conditioned_hypotheses':
                row = inputs['evidence_view']['evidence'][0]
                answers = []
                for candidate in bundle()[2]['candidates']:
                    payload = {k: deepcopy(v) for k, v in candidate.items() if k in CANDIDATE_FIELDS}
                    use = payload['material_uses'][0]
                    use.update(atom_id=row['target_atom_id'], evidence_ids=[row['evidence_id']],
                        source_condition=row['source_context']['atom']['technical_atom']['condition'])
                    if id_delivery:
                        attempt = sum(op == 'compose_conditioned_hypotheses' for op, _ in seen)
                        use.update(use_id='INVALID ID' if attempt == 2 else 'duplicate', atom_id='atom:' + use['atom_id'])
                        payload['material_uses'].append(deepcopy(use))
                    if composition:
                        payload['material_uses'].append(dict(deepcopy(use), use_id='use-sharing', adaptation='Share cached information'))
                        payload['interactions'] = []
                    answers.append(authored(payload))
                    if id_delivery and attempt == 1:
                        answers[-1]['alignment'][0]['claims'] = [dict(path='/mechanism')]
                return dict(candidates=answers)
            if op == 'revise_conditioned_hypothesis' and composition:
                candidate = next(c for c in inputs['candidates']['candidates']
                    if c['candidate_id'] == inputs['comparison']['revision_target_candidate_id'])
                payload = {k: deepcopy(v) for k, v in candidate.items() if k in CANDIDATE_FIELDS | {'interactions'}}
                payload['material_uses'][1]['target_context'] = 'Share only after independent decisions are recorded'
                return authored(payload)
            if op == 'design_method':
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                return authored(FakeProposer().design_method()[0])
            if op == 'design_research_plan':
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                plan = plan_for(inputs['candidate'], inputs['method'], inputs['evidence_view'])
                value = authored({k: v for k, v in plan.items() if k in d.PAYLOAD_FIELDS})
                if composition:
                    test = value['payload']['condition_tests'][0]
                    value['payload']['condition_tests'] = [dict(test, use_id=u['use_id']) for u in inputs['candidate']['material_uses']]
                    value['payload']['interaction_tests'] = [dict(from_use_id=a, to_use_id=b,
                        **{k: v for k, v in test.items() if k != 'use_id'}) for a, b in sorted(c.ordered_pairs(inputs['candidate']['material_uses']))]
                for row in value['alignment']: row['paths'] = ['/research_question']
                return value
            return original_author(prompt)

        def review(prompt):
            body = json.loads(prompt.split('\n<output_correction>', 1)[0])
            op, inputs = body['operation'], body['inputs']
            seen.append((op, deepcopy(inputs)))
            if op == 'compare_hypotheses':
                fields = comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
                if id_delivery:
                    for candidate, assessment in zip(inputs['candidates']['candidates'], fields['assessments']):
                        check = assessment['checks'][0]
                        assessment['checks'] = [dict(check, use_id=u['use_id'], evidence_ids=u['evidence_ids'])
                                                for u in candidate['material_uses']]
                if composition:
                    from test_proposal_interactions import composition_comparison_fields
                    fields = composition_comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
                    pair = fields['assessments'][1]['interaction_checks'][0]
                    pair['status'] = 'contradicted'
                    if inputs['revision_round'] == 0:
                        fields.update(outcome='revise', selected_candidate_id=None, revision_instructions=['Delay shared information'],
                            revision_target_candidate_id=inputs['candidates']['candidates'][1]['candidate_id'])
                    else:
                        assert inputs['previous_comparison']['outcome'] == 'revise'
                        assert inputs['previous_candidates']['revision_round'] == 0
                        pair.update(resolution='mechanism_revised', resolution_basis=dict(use_id='use-sharing', field='target_context',
                            quote='Share only after independent decisions are recorded'))
                return {k: v for k, v in fields.items() if k in COMPARISON_FIELDS}
            if op == 'review_research_proposal':
                assert inputs['experiment']['experiment_status'] == 'not_run'
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                return dict(issues=[dict(rule_id='hypothesis_evidence_gap', evidence_ids=[],
                    message='Transfer beyond the proposed target remains an explicit future evidence need.')], coverage=dict(
                    checked_ids=[row['item_id'] for row in body['coverage_manifest']], unresolved_ids=[]))
            return original_review(prompt)

        monkeypatch.setattr(transports[0], 'response', author)
        monkeypatch.setattr(transports[1], 'response', review)
        if response_recovery:
            from test_response_recovery_native import exercise_response_recovery
            exercise_response_recovery(store, loop, policy, transports, install, author, review, tmp_path, monkeypatch)
            return
        if id_delivery:
            from test_candidate_id_delivery_native import exercise_delivery
            exercise_delivery(store, loop, policy, transports, monkeypatch)
            return
        if native_context:
            from test_checkpoint_evidence_recovery import assert_native_context_capacity_boundary
            advance_to(loop, policy, 'proposal.method.design')
            for _ in range(8):
                loop.step(created_at=f.NOW, policy_model=policy)
                if loop.status()['status'] == 'paused':
                    break
            assert_native_context_capacity_boundary(store)
            return
        advance_to(loop, policy, 'proposal.design.review')
        loop.step(created_at=f.NOW, policy_model=policy)
        assert_native_delivery_tail(store, loop, transports, monkeypatch, recover=recover, composition=composition, seen=seen)


def test_native_composition_revision_delivery_export_and_saved_replay(tmp_path, monkeypatch):
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, composition=True)


def assert_native_delivery_tail(store, loop, transports, monkeypatch, *, recover=False, composition=False, seen=None):
    from edara.agent import proposal_delivery as d
    packet = d.load_packet(store.view())
    if recover or composition:
        from evaluation.ai_idea_bench import build_submission
        submission = build_submission(store.view())
        if composition:
            assert submission['schema_version'] == 'edara.ai-idea-bench-submission/v3'
            assert submission['comparison_sha256'] == c.pc._digest(packet['materials']['comparison'])
    assert packet['completion']['experiment_status'] == 'not_run'
    assert packet['completion']['review_status'] == 'open_issues'
    assert packet['materials']['issue_ledger']['issues'][0]['status'] == 'open'
    materials = packet['materials']
    assert materials['candidate']['parent_candidate_id'] == materials['candidates']['candidates'][1]['candidate_id']
    expected_operations = ['synthesize_problem', 'compose_conditioned_hypotheses',
        'compare_hypotheses', *(['revise_conditioned_hypothesis', 'compare_hypotheses'] if composition else []),
        'design_method', 'design_research_plan', 'review_research_proposal']
    if seen is not None:
        assert [op for op, _ in seen] == expected_operations
    else:
        from edara.agent.execution_state import read_skill_executions
        operations = {'proposal.problem.anchor': 'synthesize_problem', 'proposal.hypothesis.compose': 'compose_conditioned_hypotheses',
            'proposal.hypothesis.select': 'compare_hypotheses', 'proposal.method.design': 'design_method',
            'proposal.experiment.design': 'design_research_plan', 'proposal.design.review': 'review_research_proposal'}
        calls = [e['skill_invocation'] for e in read_skill_executions(store.view())
                 if e['skill_invocation']['capability_id'] in operations]
        assert [('revise_conditioned_hypothesis' if call['capability_id'] == 'proposal.hypothesis.compose'
                 and call['inputs']['comparison_sha256'] != '0' * 64 else operations[call['capability_id']])
                for call in calls] == expected_operations
    if composition:
        assert materials['experiment_plan']['comparison_sha256'] == c.pc._digest(materials['comparison'])
        assert len(materials['experiment_plan']['interaction_tests']) == 2
        assert packet['completion']['schema_version'] == d.COMPLETION_V2
    assert not any('execution-card' in ref.object_schema for _, ref in store.view().references('research_artifacts'))
    from edara.agent.native_proposal_state import completion_status, target_completion
    completion = target_completion(store.view())
    assert completion == packet['completion']
    assert completion_status(completion, 'proposal-prefix') == 'completed'
    # Admission is read-only: retirement below must not mutate a completed run.
    from edara.agent.plan_state import read_plan
    turn = loop.kernel.prepare_turn(plan=read_plan(store.view()))
    assert any(a['action_type'] == 'propose_finish' for a in turn.legal_actions)
    # Exercise the same actual artifact dependency closure used when a
    # supplement replaces the common Evidence view. Retire the old source
    # and consumers through a real plan transition, without model calls.
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.plan_state import read_plan, prepare_plan_updates
    from edara.agent.research_impact import revision_impact
    from edara.agent.evidence_state import prepare_evidence_updates
    from edara.agent.store_v2 import CommitBatch, StateStoreError
    from edara.agent.run_control import CompletionMaterialsUnavailable
    graph = read_plan(store.view())
    nodes = {node['node_id']: node for node in graph['nodes']}
    review_execution = read_skill_executions(store.view())[-1]
    assert review_execution['skill_invocation']['capability_id'] == 'proposal.design.review'
    assert review_execution['skill_result']['outputs']['accepted'] is False
    assert nodes[review_execution['skill_invocation']['plan_node_id']]['state'] == 'verified'
    plan_execution = next(e for e in read_skill_executions(store.view())
        if e['skill_invocation']['capability_id'] == 'proposal.experiment.design')
    assert plan_execution['skill_invocation']['inputs']['experiment_scope'] == 'complete'
    bind = next(e for e in read_skill_executions(store.view())
        if e['skill_invocation']['capability_id'] == 'proposal.evidence.bind')
    producer = bind['skill_invocation']['plan_node_id']
    impact = revision_impact(read_skill_executions(store.view()), nodes,
        [c.pc._digest(materials['evidence_view'])], replaced_nodes=[producer],
        producer_nodes=[producer], view=store.view())
    retired = set(impact['invalidated_nodes'])
    assert {nodes[key]['capability_id'] for key in retired} == {
        'proposal.evidence.bind', 'proposal.problem.anchor', 'proposal.hypothesis.compose',
        'proposal.hypothesis.select', 'proposal.method.design', 'proposal.experiment.design',
        'proposal.design.review'}
    updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=graph['plan_id'],
        nodes=[dict(node, state='invalidated') if node['node_id'] in retired else node
               for node in graph['nodes']], created_at=f.NOW)
    batch = CommitBatch(updates, reason='test_common_evidence_replacement')
    updates = (*updates, *prepare_evidence_updates(store, batch))
    store.commit(store.head(), CommitBatch(updates, reason='test_common_evidence_replacement'))
    assert all(node['state'] == 'invalidated' for node in read_plan(store.view())['nodes']
        if node['node_id'] in retired)
    with pytest.raises((StateStoreError, CompletionMaterialsUnavailable)):
        d.load_packet(store.view())
    if recover or composition:
        with pytest.raises((StateStoreError, CompletionMaterialsUnavailable)):
            build_submission(store.view())
    sends = [t.sends for t in transports]
    def no_send(*args):
        raise AssertionError('Saved response replay must be offline')
    for transport in transports: monkeypatch.setattr(transport, 'obtain', no_send)
    assert store.verify()['verdict'] == 'passed'
    assert [t.sends for t in transports] == sends
