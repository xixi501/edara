import pytest

from edara.agent.design_context_coverage import manifest, validate
from edara.agent.output_feedback import ModelOutputError


def test_original_source_has_coverage_identity_beyond_the_short_goal(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import task_state
    from edara.agent.design_context_coverage import goal_context
    from edara.agent.store_v2 import digest
    monkeypatch.setattr(task_state, 'read_task_root', lambda view: dict(objective='Compare judgments.'))
    source = dict(schema_version='edara.research-topic-input/v3', topic='Judgments',
                  intent='Compare judgments.', source_text='Also report rare-case failures separately.')
    ref = SimpleNamespace(as_dict=lambda: {'sha256': 'source'})
    view = SimpleNamespace(references=lambda name: [('topic', ref)], read_object=lambda ref: source)
    goal = goal_context(view)
    assert goal[-1]['kind'] == 'source_text' and goal[-1]['text_sha256'] == digest(source['source_text'])
    previous = goal[-1]['item_id']
    source['source_text'] += ' Never average these failures away.'
    assert goal_context(view)[-1]['item_id'] != previous


def test_joint_review_requires_complete_goal_and_cross_batch_resolution():
    request = dict(research_goal=[dict(item_id='goal', kind='objective')],
        inputs=dict(candidate={'claim': 'Both conditions'},
            evidence_view={'first_batch': 'Valid only below threshold',
                           'last_batch': 'Negative finding above threshold'}))
    ids = [item['item_id'] for item in manifest(request)]
    accepted = dict(issues=[], coverage=dict(checked_ids=ids, unresolved_ids=[]))
    validate(accepted, request)
    for coverage in [None, dict(checked_ids=ids[:-1], unresolved_ids=[]),
                     dict(checked_ids=ids + ids[:1], unresolved_ids=[]),
                     dict(checked_ids=ids, unresolved_ids=['goal'])]:
        with pytest.raises(ModelOutputError):
            validate(dict(issues=[], coverage=coverage), request)
    refused = dict(issues=[dict(rule_id='hypothesis_overclaim', evidence_ids=[],
        message='The last reading batch contradicts validity above threshold.')],
        coverage=dict(checked_ids=ids, unresolved_ids=['goal']))
    validate(refused, request)


def test_actual_proposal_source_fields_are_readable_but_explicit_constraints_are_protected(monkeypatch):
    from edara.agent import context_management as management
    prose = 'A source-bound descriptive finding. ' * 20
    body = dict(query={'inputs': {'evidence_view': {'entries': [{'source_quote': prose}],
        'counterevidence': [{'source_quote': prose}]}}}, required_sources=[
        dict(text_field='/atoms/0/detail_spec', text=prose,
             source_ref={'object_schema': 'edara.technical-atom-set/v3'}),
        dict(text_field='/atoms/0/limitation_notes', text=prose,
             source_ref={'object_schema': 'edara.technical-atom-set/v3'}),
        dict(text_field='/qualifiers/statement', text=prose,
             source_ref={'object_schema': 'edara.evidence-statement/v2'})])
    monkeypatch.setattr(management, 'document', lambda plan: body)
    paths = [path for path, _ in management.compressible_fields({'capability_id': 'proposal.design.review'})]
    assert paths == [['query', 'inputs', 'evidence_view', 'entries', 0, 'source_quote'],
                     ['required_sources', 0, 'text']]
