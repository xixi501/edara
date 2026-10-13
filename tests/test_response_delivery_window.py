"""One stage allowance survives representation changes and scientific revision."""
import json
from types import SimpleNamespace
from copy import deepcopy
import pytest
from edara.agent import proposal_delivery_admission as a
from edara.agent.proposal_response_protocol import VERSION, DELIVERY
from edara.agent.proposal_composition import PartCapacityUnavailable
from test_proposal_delivery_admission import View, op


def progress(revision=0):
    return dict(schema_version=DELIVERY, window_id='window', stage='comparison',
        work_id='comparison:'+str(revision), max_stage_remedies=1)


def body(revision=0):
    return dict(operation='compare_hypotheses', inputs=dict(revision_round=revision),
        response_contract=dict(schema_version=VERSION), response_delivery=progress(revision))


def setup(monkeypatch, revisions, phases=None):
    monkeypatch.setattr('edara.agent.proposal_response_protocol.delivery_version', lambda view: DELIVERY)
    view = View(monkeypatch, [(op(i, 'changed-skill-'+str(i)),
        'received' if phases is None else phases[i], json.dumps(body(rev)))
        for i, rev in enumerate(revisions)])
    monkeypatch.setattr(a, 'response_progress', lambda view, operation, b: progress(b['inputs']['revision_round']))
    view.get = lambda group, key: view.objects.get(key)
    return view


def test_shared_format_truncation_budget_and_one_scientific_recomparison(monkeypatch):
    view = setup(monkeypatch, [0])
    a.admit(view, op(3), json.dumps(body()))
    view = setup(monkeypatch, [0, 0])
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        a.admit(view, op(7, 'restarted'), json.dumps(body()))
    a.admit(view, op(8), json.dumps(body(1)))
    view = setup(monkeypatch, [0, 0, 1])
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        a.admit(view, op(9), json.dumps(body(1)))
    before = deepcopy(view.objects)
    a.admit(view, op(2, 'changed-skill-2'), json.dumps(body(1)))
    assert view.objects == before


def test_unknown_delivery_has_no_invisible_replacement(monkeypatch):
    view = setup(monkeypatch, [0], ['dispatched'])
    with pytest.raises(PartCapacityUnavailable, match='unresolved_send'):
        a.admit(view, op(1), json.dumps(body()))
    assert a.transport_allowance(view, view.objects['call-0'], 1) is False


def test_exhausted_old_feedback_does_not_block_new_scientific_round(monkeypatch):
    view = setup(monkeypatch, [0, 0])
    monkeypatch.setattr(a, '_response_binding', lambda view, invocation: progress(invocation['round']))
    feedback = dict(capability_id='proposal.hypothesis.select', source_state_ref=dict(sequence=2), call_ids=['call-1'])
    monkeypatch.setattr('edara.agent.output_feedback.feedbacks', lambda view: [feedback])
    assert a.response_exhausted_feedback(view, dict(capability_id=feedback['capability_id'], round=0)) == feedback
    assert a.response_exhausted_feedback(view, dict(capability_id=feedback['capability_id'], round=1)) is None


@pytest.mark.parametrize('sent', [[], [0]])
def test_capacity_checks_actual_first_and_remedy_without_speculative_reserve(monkeypatch, sent):
    monkeypatch.setattr('edara.agent.model_budget_state.context_budget_for_role', lambda view, role: dict(input_limit=96000))
    view = setup(monkeypatch, sent)
    context = dict(role='scientific_reviewer', token_count=86798)
    a.check_response_capacity(view, op(1), json.dumps(body()), context)
    a.check_response_capacity(view, op(1), json.dumps(body()), dict(context, token_count=96000))
    with pytest.raises(PartCapacityUnavailable, match='zero send'):
        a.check_response_capacity(view, op(1), json.dumps(body()), dict(context, token_count=96001))


def test_full_response_correction_stays_json_and_regeneration_cannot_authorize_helper(monkeypatch):
    from edara.agent.output_feedback import corrected_output_prompt
    from edara.agent.context_management import compressible_fields
    query = body()
    feedback = dict(feedback_id='f', errors={'/checks/0/verification': 'missing scientific test'}, field=None)
    previous = dict(assessments=[dict(unchanged='literal original', checks=[])])
    fixed = json.loads(corrected_output_prompt(json.dumps(query), feedback, None, 'scientific_reviewer', previous=previous))
    assert fixed['output_correction']['previous_output'] == previous
    for query in (fixed, dict(original_request=dict(query=fixed))):
        monkeypatch.setattr('edara.agent.context_management.document', lambda plan: dict(query=query,
            required_sources=[dict(text='scientific original '*500)]))
        assert compressible_fields({}) == []


def test_current_head_copy_preserves_projection_without_claiming_full_replay(tmp_path):
    from test_agent_store_v2 import create, put, CODECS, VALIDATORS
    from edara.agent.store_v2 import AgentStateStoreV2, StateStoreError
    with create(tmp_path/'source') as store:
        old, _ = put(store, 1)
        head, _ = put(store, 2)
        with pytest.raises(StateStoreError, match='exact current head'):
            store.copy_prefix_for_replay(tmp_path/'invalid', old, retain_head_projections=True)
        proof = store.copy_prefix_for_replay(tmp_path/'copy', head, retain_head_projections=True)
        assert proof['verdict'] == 'passed'
        refs = store.view().references('values')
    with AgentStateStoreV2.open(tmp_path/'copy', codecs=CODECS, validators=VALIDATORS,
            audit_on_open=False, writable=False) as child:
        assert child.head() == head and child.view().references('values') == refs
        assert child.verify()['verdict'] == 'passed'
