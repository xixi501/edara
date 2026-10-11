"""Native journal consumer test using synthetic saved responses, no live calls."""
from copy import deepcopy
import json

import native_proposal_fixture as f
from edara.agent import proposal_conditions as c, proposal_rubrics as r
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA
from test_condition_aware_runtime import CONFIG, authored


def test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch):
    from edara.agent.native_proposal_state import NativeEvidenceBindSkill
    from edara.agent.proposal_skills import ProposalDesignCapabilityPack
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.proposal_condition_runtime import CANDIDATE_FIELDS, COMPARISON_FIELDS
    from edara.agent import proposal_delivery as d
    from test_agent_native_proposal import advance_to
    from test_proposal_conditions import bundle, comparison_fields
    from test_proposal_delivery import plan_for
    from proposal_fixture import FakeProposer

    initialize = f.initialize_task
    def configure(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config.update(condition_aware_proposal=CONFIG, proposal_rubrics=r.configuration())
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configure)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        old = loop.registry.resolve('proposal.method.design')
        proposer = old.proposer
        reviewer = loop.registry.resolve('proposal.design.review').reviewer
        for port in (proposer, reviewer):
            port.rubrics = r.configuration()
            port.condition_aware_proposal = CONFIG
        skills = [NativeEvidenceBindSkill(old.workspace, rubrics=r.configuration()),
            *ProposalDesignCapabilityPack(old.workspace, proposer, reviewer).skills()]
        for skill in skills:
            loop.registry._skills[skill.skill_spec['capability_id']] = skill
        ensure_implementation_binding(store, sources={'fixture': 'a' * 64},
            skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)],
            created_at=f.NOW)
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
                    answers.append(authored(payload))
                return dict(candidates=answers)
            if op == 'design_method':
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                return authored(FakeProposer().design_method()[0])
            if op == 'design_research_plan':
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                plan = plan_for(inputs['candidate'], inputs['method'], inputs['evidence_view'])
                value = authored({k: v for k, v in plan.items() if k in d.PAYLOAD_FIELDS})
                for row in value['alignment']: row['paths'] = ['/research_question']
                return value
            return original_author(prompt)

        def review(prompt):
            body = json.loads(prompt.split('\n<output_correction>', 1)[0])
            op, inputs = body['operation'], body['inputs']
            seen.append((op, deepcopy(inputs)))
            if op == 'compare_hypotheses':
                fields = comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
                return {k: v for k, v in fields.items() if k in COMPARISON_FIELDS}
            if op == 'review_research_proposal':
                assert inputs['experiment']['experiment_status'] == 'not_run'
                assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
                return dict(issues=[], coverage=dict(
                    checked_ids=[row['item_id'] for row in body['coverage_manifest']], unresolved_ids=[]))
            return original_review(prompt)

        monkeypatch.setattr(transports[0], 'response', author)
        monkeypatch.setattr(transports[1], 'response', review)
        advance_to(loop, policy, 'proposal.design.review')
        loop.step(created_at=f.NOW, policy_model=policy)
        packet = d.load_packet(store.view())
        assert packet['completion']['experiment_status'] == 'not_run'
        assert packet['completion']['review_status'] == 'accepted'
        materials = packet['materials']
        assert materials['candidate']['parent_candidate_id'] == materials['candidates']['candidates'][1]['candidate_id']
        assert [op for op, _ in seen] == ['synthesize_problem', 'compose_conditioned_hypotheses',
            'compare_hypotheses', 'design_method', 'design_research_plan', 'review_research_proposal']
        assert not any('execution-card' in ref.object_schema for _, ref in store.view().references('research_artifacts'))
        from edara.agent.native_proposal_state import completion_status
        assert completion_status(packet['completion'], 'proposal-prefix') == 'completed'
        sends = [t.sends for t in transports]
        def no_send(*args):
            raise AssertionError('Saved response replay must be offline')
        for transport in transports: monkeypatch.setattr(transport, 'obtain', no_send)
        assert store.verify()['verdict'] == 'passed'
        assert [t.sends for t in transports] == sends
