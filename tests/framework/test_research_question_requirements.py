"""Research choice context is distinct from task-bound resource requests."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import initialize
from edara.framework.policy.action_contract import QuestionTask
from edara.framework.policy.science_models import UserResearchRequest
from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
from tests.framework.test_policy_science import _science
from tests.framework.test_research_versions import research


CONTEXT = [{'item': 'Task specification', 'needed': 'An exact publicly checkable task set.'},
           {'item': 'Study scope', 'needed': 'Choose the supported prospective design scope.'}]


def request(**changes):
    return {'status': 'needs_user_decision', 'question': 'Which task scope should the study use?',
            'reason': 'The current inputs do not supply the required task specifications.',
            'options': ['Use public inputs', 'Wait for full inputs'],
            'requirements': deepcopy(CONTEXT), 'idempotency_key': 'exact-question', **changes}


def test_paid_question_context_round_trips_through_the_actual_request_contract():
    original = request()
    task = QuestionTask.model_validate({k: original[k] for k in ('status', 'question', 'options', 'requirements')})
    result = UserResearchRequest.model_validate({**original, **task.model_dump(mode='json', exclude={'independent_work_remaining'})})
    assert result.model_dump(mode='json')['requirements'] == CONTEXT
    assert original == request()
    assert result.task_id is None and result.job_id is None


def test_resource_requests_keep_strict_typed_requirements_and_task_binding():
    with pytest.raises(ValidationError):
        UserResearchRequest.model_validate(request(status='needs_resources', job_id='waiting-job'))
    need = {'need_id': 'material-1', 'kind': 'material', 'reason': 'The bound task needs an input.'}
    with pytest.raises(ValidationError, match='exact waiting task'):
        UserResearchRequest.model_validate(request(status='needs_resources', requirements=[need]))
    accepted = UserResearchRequest.model_validate(request(status='needs_resources', requirements=[need], job_id='waiting-job'))
    assert accepted.requirements == (need,)


def test_context_neither_grants_resources_nor_changes_mandate_or_budget(research):
    db, _, _, science, mandate = _science(research)
    initialize(db.conn)
    budget = RuntimeService(db.conn).budget()
    context = [*CONTEXT, {'budget_microusd': 999_000_000, 'allowed_actions': ['execute_experiment']}]
    body = request(expected_mandate_version=mandate['version_id'], requirements=context)
    first = science.request_user_input(body)
    assert science.request_user_input(body) == first
    assert first['requirements'] == context
    answer = science.respond(first['request_id'], expected_mandate_version=mandate['version_id'],
        idempotency_key='choice', answer={'choice': 'Use public inputs'})
    assert answer['budget_granted'] is False
    assert RuntimeService(db.conn).budget() == budget
    assert science.mandate() == mandate


def test_policy_question_with_context_reaches_human_wait_through_real_dispatch(research):
    db, _, _, science, _ = _science(research)
    policy = ObservingPolicy(lambda view: decision_for(view, 'request_user_input', parameters={
        'status': 'needs_user_decision', 'question': 'Use the publicly checkable task scope?',
        'options': ['Use public inputs', 'Wait for full inputs'], 'requirements': CONTEXT,
        'independent_work_remaining': False}))
    result, dispatcher = run_policy(db, policy, steps=1)
    assert result['status'] == 'needs_user_decision', result
    assert [d['action'] for d in dispatcher.dispatched] == ['request_user_input']
    requests = science.observation()['requests']
    assert len(requests) == 1 and requests[0]['requirements'] == CONTEXT
    assert requests[0]['status'] == 'needs_user_decision' and not requests[0]['answered']


@pytest.mark.parametrize('research_only', [False, True])
def test_exact_user_answer_reaches_policy_wire_without_granting_authority(research_only):
    from edara.framework.policy.model import PolicyModel
    from tests.framework.test_policy_observation_projection import policy_history
    view = policy_history()
    view['requests'] = [{'request_id': 'q1', 'question': 'Which scope?', 'answered': True}]
    view['responses'] = [{'response_id': 'a1', 'request_id': 'q1', 'actor': 'user',
        'answer': {'choice': 'Use the publicly checkable task scope', 'resolution': 'revise_research'},
        'budget_granted': False}]
    if research_only:
        view['research_scope'] = {'protocol': 'edara.research-scope/candidate-v1'}
    original = deepcopy(view)
    class Captured(Exception):
        pass
    class CaptureClient:
        def complete_json(self, system, user, **kwargs):
            self.packet = json.loads(user)
            raise Captured
    client = CaptureClient()
    with pytest.raises(Captured):
        PolicyModel(client).select([], view)
    projected = client.packet['observation']
    assert projected['responses'] == original['responses']
    assert projected['requests'] == original['requests']
    assert projected['budget'] == original['budget']
    assert projected['model_projection']['user_response_protocol'] == 'research-user-response/v1'
    assert view == original


@pytest.mark.parametrize('protocol', [None, 'research-user-response/v1'])
def test_saved_question_packets_replay_the_delivered_answer_projection(protocol):
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection, verify_selected_packet
    from tests.framework.test_policy_observation_projection import policy_history
    view = policy_history()
    view['responses'] = [{'request_id': 'q1', 'answer': {'choice': 'Use public inputs'}, 'budget_granted': False}]
    offers = offers_from_view(view)
    packet = selection_packet(offers, view, user_response_protocol=protocol)
    saved = {'system': 'Frozen Policy instructions', 'user': json.dumps(packet)}
    original = deepcopy(saved)
    assert verify_saved_selection(saved, offers, view) == offers
    selected = next(offer for offer in offers if offer.enabled)
    assert verify_selected_packet(saved, selected.model_dump(mode='json'), view) == selected
    assert saved == original
    assert ('responses' in packet['observation']) == bool(protocol)
