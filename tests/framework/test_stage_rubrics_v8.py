from edara.framework.research import rubrics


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
    assert 'matched controls' in content['spec']['stage_policy']['authoring_guidance']
