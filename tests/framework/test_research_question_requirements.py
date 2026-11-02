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


def test_resource_question_schema_rejects_untyped_needs_before_dispatch():
    from jsonschema import Draft202012Validator
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.policy.action_contract import validate_task, unstructured_question_schema
    task = {'status': 'needs_resources', 'question': 'Supply the missing research material?',
            'requirements': CONTEXT}
    schema = QuestionTask.model_json_schema()
    assert not Draft202012Validator(schema).is_valid(task)
    args = dict(action='request_user_input', operation=None, kind=None, target=None, catalog={})
    with pytest.raises(FrameworkError) as caught:
        validate_task(task, **args, frozen_schema=schema)
    assert caught.value.diagnostics['correctable'] is True
    assert all(item['field_path'].startswith('research_task.requirements')
               for item in caught.value.diagnostics['failures'])
    with pytest.raises(ValidationError):
        QuestionTask.model_validate(task)
    # Research-choice context is preserved; it is not converted to an authorization.
    decision = {**task, 'status': 'needs_user_decision'}
    assert Draft202012Validator(schema).is_valid(decision)
    assert validate_task(decision, **args, frozen_schema=schema)['requirements'] == CONTEXT
    # A historical response keeps its original schema and consumer failure, not a
    # retrospectively tightened contract or silently manufactured ResourceNeed.
    assert validate_task(task, **args, frozen_schema=unstructured_question_schema())['requirements'] == CONTEXT


def test_valid_resource_question_reaches_bound_wait_without_authorizing_resources(research):
    from jsonschema import Draft202012Validator
    db, _, _, science, mandate = _science(research)
    need = {'need_id': 'material-1', 'kind': 'material', 'reason': 'The bound research task needs a public input.'}
    task = {'status': 'needs_resources', 'question': 'Supply the publicly checkable input?',
            'requirements': [need], 'independent_work_remaining': False}
    assert Draft202012Validator(QuestionTask.model_json_schema()).is_valid(task)
    policy = ObservingPolicy(lambda view: decision_for(view, 'request_user_input', parameters=task))
    result, dispatcher = run_policy(db, policy, steps=1)
    assert result['status'] == 'needs_resources', result
    assert [d['action'] for d in dispatcher.dispatched] == ['request_user_input']
    saved = science.observation()['requests']
    assert len(saved) == 1 and saved[0]['requirements'] == [need]
    assert saved[0]['job_id'] and not saved[0]['answered']
    assert science.mandate() == mandate


def test_resource_question_uses_existing_offer_locked_correction_and_free_replay(research, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.model import PolicyModel
    from edara.framework.policy.offers import offers_from_view, offer_to_decision
    from tests.framework.test_execution_operations import _job, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.test_policy_offers import view
    db = research[0]
    observation = view(research)
    offers = offers_from_view(observation)
    chosen = next(o for o in offers if o.enabled and o.action == 'request_user_input')
    good = {'offer_id': chosen.offer_id, 'reason': 'A bound material requirement remains unresolved.',
            'research_task': {'question': 'Supply the missing public input?', 'status': 'needs_resources',
                             'requirements': [{'need_id': 'material-1', 'kind': 'material',
                                               'reason': 'The research comparison needs an identifiable input.'}]}}
    bad = deepcopy(good); bad['research_task']['requirements'] = CONTEXT
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content']); sent.append(packet)
        return _raw(prepared, model=profile.model, content=json.dumps(good if packet.get('mode') == 'policy_task' else bad))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    policy = PolicyModel(LiveModelClient(db, _profile(), budget_microusd=200_000))
    public = [o.model_dump(mode='json') for o in offers]
    with execution_scope(db, kind='resource-question-fixture', budget_microusd=200_000,
                         config={'profile': _profile().model_dump(mode='json')}):
        _job(db, 'resource-question')
        selected = policy.select(public, observation, job_id='resource-question')
        assert selected.model_dump(mode='json') == good
        assert offer_to_decision(chosen, selected).parameters['requirements'] == good['research_task']['requirements']
        budget = RuntimeService(db.conn).budget()
        assert policy.select(public, observation, job_id='resource-question') == selected
        assert RuntimeService(db.conn).budget() == budget
    assert len(sent) == 2 and sent[1]['locked_fields'] == {'offer_id': chosen.offer_id}
    assert sent[1]['original_output'] == bad
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_selection'")['n'] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n'] == 1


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
