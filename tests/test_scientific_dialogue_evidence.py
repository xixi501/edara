"""Fixed native request/result contracts; no provider or scientific value inference."""
from copy import deepcopy

import pytest

from edara.agent import scientific_dialogue as dialogue
from edara.agent import scientific_dialogue_evidence as evidence
from edara.agent.evidence_need_context import open_issues
from edara.agent.preparation import artifact_sha256
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError
from edara.agent.task_control import (
    build_research_request, build_research_request_result, research_request_parent_return)

NOW = '2026-01-01T00:00:00Z'


class View:
    def __init__(self):
        self.objects, self.collections = {}, {}
        self.state_ref = StateRef('fixture-run', 10, 'a'*64)

    def add(self, collection, key, value):
        ref = ObjectRef.parse(dict(schema_version='edara.agent-object-ref/v2',
            run_id='fixture-run', kind='research_artifact', object_schema=value['schema_version'],
            sha256=artifact_sha256(value), size_bytes=10))
        self.objects[ref.sha256] = deepcopy(value)
        self.collections.setdefault(collection, {})[key or ref.sha256] = ref
        return ref

    def references(self, collection):
        return list(self.collections.get(collection, {}).items())

    def reference(self, collection, key):
        return self.collections.get(collection, {}).get(key)

    def read_object(self, ref):
        return deepcopy(self.objects[ref.sha256])

    def get(self, collection, key):
        ref = self.reference(collection, key)
        return None if ref is None else self.read_object(ref)


def fixture():
    view = View()
    finding = dict(code='information_basis', owner='method', source='method',
        path='/formalism', message='Which source justifies this finite comparison?')
    definition = dict(schema_version='edara.scientific-definition/v1', allowed_claims=['finite comparison'])
    review = dict(schema_version='edara.scientific-feasibility-review/v1', issues=[finding])
    definition_ref = view.add('research_artifacts', None, definition)
    review_ref = view.add('research_artifacts', None, review)
    method_ref = view.add('research_artifacts', None,
        dict(schema_version='edara.method-design/v3', formalism='Original finite comparison'))
    basis_ref = view.add('research_artifacts', None,
        dict(schema_version='edara.scientific-feasibility-input/v1', sources={'method':method_ref.as_dict()}))
    data = dict(schema_version=dialogue.INPUT, scientific_input_ref=basis_ref.as_dict(),
        definition_ref=definition_ref.as_dict(), review_ref=review_ref.as_dict(), history=[],
        chain_key='b'*64, round_index=1, mode='science.respond', reopens=None)
    data_ref = view.add('research_artifacts', None, data)
    record = dict(schema_version=dialogue.RECORD, input_sha256=data_ref.sha256,
        model_receipt_sha256='c'*64, capability='science.respond',
        payload=dict(responses=[dict(issue_id=dialogue.issue_id(finding),
            action='missing_evidence', reason='Need independent evidence.',
            citations=[dict(source='method', path='/formalism')])]))
    ref = view.add('research_artifacts', None, record)
    last = (ref, record, data, {'plan_node_id':'source-author'})
    state = dict(chain_key=data['chain_key'], active=[last], chain=[last], last=last,
        definition=definition, review=review, rounds=1, terminal=None, sources={}, reopens=None)
    return view, state, finding


def return_request(view, state, *, status='materials_available', complete=True, target=None):
    material_ref = view.add('research_artifacts', None,
        dict(schema_version='edara.evidence-statement/v1', quote='Fixed external source with unresolved limitations.'))
    request = build_research_request(request_kind='evidence_need', source_state_ref=view.state_ref.as_dict(),
        parent_task_id='parent-scientific-task', direction_id='original-direction',
        target_artifact_kind=dialogue.RECORD,
        target_artifact_sha256=(target or state['last'][0]).sha256,
        question='Find support or counterevidence for the exact information basis.',
        purpose='Return to the responsible author; do not declare sufficiency.',
        completion_conditions=['Return evidence and unresolved limits.'],
        budget_scope=dict(schema_version='edara.policy-evidence-need/v2',
            focused_issue_ids=[dialogue.issue_id(state['review']['issues'][0])],
            return_node_id='source-author', action_signature='d'*64), created_at=NOW)
    request_ref = view.add('research_requests', request['request_id'], request)
    result = build_research_request_result(request=request, source_state_ref=view.state_ref.as_dict(),
        status=status, created_at=NOW, material_refs=[material_ref.sha256] if status=='materials_available' else [],
        reason_code='source_results_require_independent_review')
    result_ref = view.add('research_request_results', result['result_id'], result)
    parent = research_request_parent_return(request, result)
    if complete:
        view.add('research_request_parent_returns', request['request_id'], parent)
    return request_ref, result_ref, parent, material_ref


def test_author_evidence_ids_resolve_the_bound_original_review(monkeypatch):
    from edara.agent import policy_evidence_need as policy
    view, state, finding = fixture()
    before = deepcopy(state['last'][1])
    issues = open_issues(state['last'][1], view=view)
    assert issues == [dict(finding, issue_id=dialogue.issue_id(finding), status='open')]
    monkeypatch.setattr(policy, 'available_fields', lambda *_:['payload'])
    monkeypatch.setattr(policy, 'development_enabled', lambda _:True)
    offered = policy.bind_option(view, {'plan_node_id':'source-author'}, state['last'][0].sha256)
    assert offered['need_issue_ids'] == [dialogue.issue_id(finding)]
    assert state['last'][1] == before
    with pytest.raises(StateStoreError, match='bound original'):
        open_issues(state['last'][1])
    invalid = deepcopy(before)
    invalid['payload']['responses'][0]['issue_id'] = 'another-dispute'
    with pytest.raises(StateStoreError, match='original issue'):
        evidence.source_issues(view, invalid)


@pytest.mark.parametrize('status', ['materials_available', 'no_suitable_material', 'source_unavailable'])
def test_native_paired_return_routes_author_without_accepting_science_or_resetting(status):
    view, state, _ = fixture()
    request_ref, result_ref, parent, material_ref = return_request(view, state, status=status)
    before = deepcopy(state)
    result = evidence.returned_context(view, state)
    assert evidence.return_ready(view, state) is True
    row = result['returns'][0]
    assert row['request_ref'] == request_ref.as_dict() and row['result_ref'] == result_ref.as_dict()
    assert row['parent_return'] == parent
    assert parent['decision_required'] and not parent['auto_close_evidence_gap'] and not parent['auto_rerun_parent']
    assert row['result']['status'] == status
    assert row['returned_materials'] == (
        [dict(ref=material_ref.as_dict(), content=view.read_object(material_ref))]
        if status=='materials_available' else [])
    assert 'not scientific acceptance' in result['instruction']
    assert state == before and state['rounds'] == 1


def test_pending_or_unrelated_return_cannot_unlock_the_scientific_parent():
    view, state, _ = fixture()
    return_request(view, state, complete=False)
    assert evidence.returned_context(view, state) is None
    assert not evidence.return_ready(view, state)
    unrelated = view.add('research_artifacts', None, dict(schema_version=dialogue.RECORD, other='unrelated'))
    return_request(view, state, target=unrelated)
    assert evidence.returned_context(view, state) is None
    assert not evidence.return_ready(view, state)


def test_return_cannot_change_parent_flags_or_lose_materials():
    view, state, _ = fixture()
    request_ref, _, _, material_ref = return_request(view, state)
    request = view.read_object(request_ref)
    parent_ref = view.reference('research_request_parent_returns', request['request_id'])
    view.objects[parent_ref.sha256]['auto_close_evidence_gap'] = True
    with pytest.raises(StateStoreError, match='parent obligation'):
        evidence.returned_context(view, state)
    view.objects[parent_ref.sha256]['auto_close_evidence_gap'] = False
    del view.collections['research_artifacts'][material_ref.sha256]
    with pytest.raises(StateStoreError, match='bound material'):
        evidence.returned_context(view, state)


def test_old_return_does_not_answer_a_later_evidence_request():
    view, state, _ = fixture()
    return_request(view, state)
    later_record = deepcopy(state['last'][1])
    later_record['payload']['responses'][0]['reason'] = 'A later evidence need still requires its own bound return.'
    later_ref = view.add('research_artifacts', None, later_record)
    later = (later_ref, later_record, state['last'][2], state['last'][3])
    state['active'].append(later); state['chain'].append(later); state['last'] = later
    assert evidence.returned_context(view, state) is not None
    assert not evidence.return_ready(view, state)
