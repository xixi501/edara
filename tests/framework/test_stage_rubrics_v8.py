from edara.framework.research import rubrics
from tests.framework.test_research_versions import research  # noqa: F401


def test_idea_scope_protocol_is_versioned_and_keeps_the_same_duties():
    assert rubrics.IDEA_SCOPE_PROTOCOL == 'stage-rubrics/v8'
    descriptor = rubrics.descriptor(rubrics.IDEA_SCOPE_PROTOCOL)
    assert descriptor['spec_version'] == 'edara.stage-rubrics/v8'
    assert descriptor['spec_sha256'] != rubrics.descriptor(rubrics.RECOVERY_PROTOCOL)['spec_sha256']
    assert descriptor['stage_criterion_ids'] == rubrics.descriptor(rubrics.RECOVERY_PROTOCOL)['stage_criterion_ids']


def test_idea_stage_does_not_demand_method_level_matched_controls():
    content = rubrics._content(rubrics.IDEA_SCOPE_PROTOCOL, 'idea')
    question = content['spec']['stage_policy']['acceptance_questions']['idea']
    assert 'parameter/FLOP-matched' in question['att-01']
    assert '不要求' in question['att-01']
    assert 'limitation/advisory' in question['dat-01']
    guidance = content['spec']['stage_policy']['authoring_guidance']
    assert isinstance(guidance, dict) and 'matched controls' in guidance['idea']
    assert list(content['spec']['stage_policy']['calibration_examples']) == ['idea']


def test_v8_keeps_v7_reviewer_and_arbiter_guidance():
    from edara.framework.research.reviews import _freeze_prompts

    v7 = _freeze_prompts({'rubric_protocol': rubrics.RECOVERY_PROTOCOL})
    v8 = _freeze_prompts({'rubric_protocol': rubrics.IDEA_SCOPE_PROTOCOL})
    assert v8['prompts'] == v7['prompts']


def test_v8_proposal_packet_keeps_exact_upstream_and_design_comparison(research):
    from tests.framework.test_stage_rubrics import adopt
    from tests.framework.test_stage_rubrics_v6 import bound_plan

    db, service, plan, ancestors, sibling, _ = bound_plan(research)
    proposal, method, idea = ancestors
    adopt(service, protocol=rubrics.IDEA_SCOPE_PROTOCOL)
    packet = service.review_packet(proposal['version_id'])
    assert [v['version_id'] for v in packet['upstream']] == [method['version_id'], idea['version_id']]
    assert [v['content_hash'] for v in packet['design_comparison']['bound_definitions']] == [
        method['content_hash'], idea['content_hash']]
    assert sibling['version_id'] not in __import__('json').dumps(packet)


def test_v8_author_packet_keeps_v7_proposal_guidance(research):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.research.policy import PLAN_POLICY
    from tests.framework.test_policy_science import _science
    from tests.framework.test_research_dfs import idea as make_idea, method as make_method
    from tests.framework.test_stage_rubrics import adopt

    db, service, contract, science, mandate = _science(research)
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='stage-policy-v8',
        execution_context={'source': 'test', 'actor': 'user'})
    adopt(service, protocol=rubrics.IDEA_SCOPE_PROTOCOL)
    idea = make_idea(service, contract, 'author-idea-v8')
    from tests.framework.test_research_versions import approve
    approve(db, service, idea, key='v8-idea')
    method = make_method(service, contract, idea, 'author-method-v8')
    approve(db, service, method, key='v8-method')
    actions = ResearchActions(Dispatcher(db.path.parent, mode='fake'), db)
    packet = actions._author_packet({'action': 'author_artifact', 'artifact_kind': 'proposal',
        'contract_version': contract['version_id'], 'target_version': None,
        'parent_versions': [method['version_id']], 'evidence_refs': [], 'problem_ids': [],
        'mandate_version': mandate['version_id'],
        'proposed_change': 'Faithfully integrate the exact bound definitions', 'parameters': {}})
    assert 'proposed new commitment or conflicting definition' in packet['authoring_guidance']
    assert 'upstream' in packet and len(packet['upstream']) >= 2
    assert packet['design_comparison']['bound_definitions']


def test_every_v8_stage_has_nonempty_author_guidance():
    for stage in rubrics.IDEA_SCOPE_QUESTIONS:
        content = rubrics._content(rubrics.IDEA_SCOPE_PROTOCOL, stage)
        guidance = content['spec']['stage_policy']['authoring_guidance'][stage]
        assert isinstance(guidance, str) and len(guidance) >= 100, stage
