"""The expanded allowance is finite and cannot be reset by task packaging."""
import json
import pytest

from edara.agent import proposal_delivery_admission as admission
from edara.agent.proposal_response_protocol import (
    VERSION, DELIVERY_V2, make_response_task, STAGE_REMEDIES)
from edara.agent.proposal_composition import PartCapacityUnavailable
from edara.agent.store_v2 import StateStoreError
from test_proposal_delivery_admission import View, op


def body(task='full', attempt=0, *, revision=0, stage='comparison', package='a'*64):
    operations = dict(comparison='compare_hypotheses', method='design_method',
                      plan='design_research_plan', reviewer='review_research_proposal')
    result = dict(operation=operations[stage], inputs=dict(revision_round=revision),
        response_contract=dict(schema_version=VERSION), response_delivery=dict(
            schema_version=DELIVERY_V2, window_id='stable', stage=stage,
            work_id=stage+':'+str(revision), max_stage_remedies=STAGE_REMEDIES[stage], max_total_remedies=10))
    if stage == 'comparison':
        result['response_task'] = make_response_task(package_id=package, task_id=task,
            attempt=attempt, hypothesis_set_sha256='b'*64,
            candidate_sha256='c'*64 if task in ('h1', 'h2') else None)
    if task != 'full' or attempt:
        result['response_attempt'] = dict(kind='repair_fields' if attempt else 'fixed_subtask',
            source_call_id='call-0', diagnostic_paths=['/checks'] if attempt else [], previous_output_limit=None)
    return result


def setup(monkeypatch, bodies, phases=None):
    monkeypatch.setattr('edara.agent.proposal_response_protocol.delivery_version', lambda view: DELIVERY_V2)
    view = View(monkeypatch, [(op(i, 'source-'+str(i)), 'received' if phases is None else phases[i], json.dumps(b))
                             for i, b in enumerate(bodies)])
    for i in range(len(bodies)):
        view.objects['call-'+str(i)]['call_id'] = 'call-'+str(i)
        view.objects['request-'+str(i)]['parameters'] = dict(max_tokens=32768)
    monkeypatch.setattr(admission, 'response_progress', lambda v, o, b: b['response_delivery'])
    return view


def test_fixed_tasks_consume_extras_and_only_failed_task_is_repaired(monkeypatch):
    view = setup(monkeypatch, [body(), body('h1'), body('h2')])
    assert admission.response_allowance(view, body()['response_delivery'])['stage_used'] == 2
    retry = body('h2', 1)
    retry['response_attempt']['source_call_id'] = 'call-2'
    admission.admit(view, op(8), json.dumps(retry))
    # Renaming a package does not make the already executed H1 a fresh call.
    with pytest.raises(PartCapacityUnavailable, match='task_attempt'):
        admission.admit(view, op(9, 'new-version'), json.dumps(body('h1', package='f'*64)))


def test_each_task_has_one_repair_and_scientific_revision_does_not_reset_stage(monkeypatch):
    bodies = [body(), body('full', 1), body('h1'), body('h1', 1),
              body('h2'), body('h2', 1), body('joint'), body('joint', 1)]
    view = setup(monkeypatch, bodies)
    state = admission.response_allowance(view, body()['response_delivery'])
    assert state['stage_used'] == 7 and state['stage_remaining'] == 0
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        admission.admit(view, op(20, 'restart'), json.dumps(body('h2', 1)))
    # One legitimate scientific re-comparison is a normal duty, not seven new remedies.
    admission.admit(view, op(21), json.dumps(body(revision=1)))
    view = setup(monkeypatch, bodies+[body(revision=1)])
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        admission.admit(view, op(22), json.dumps(body('h1', revision=1)))


def test_cross_stage_limit_and_unknown_send_are_shared(monkeypatch):
    bodies = [body(), body('full', 1), body('h1'), body('h1', 1), body('h2'), body('h2', 1), body('joint'), body('joint', 1)]
    for stage in ('method', 'plan', 'reviewer'):
        bodies.extend([body(stage=stage), body(attempt=1, stage=stage)])
    view = setup(monkeypatch, bodies)
    state = admission.response_allowance(view, body()['response_delivery'])
    assert state['total_used'] == 10 and state['total_remaining'] == 0
    view = setup(monkeypatch, [body()], ['dispatched'])
    with pytest.raises(PartCapacityUnavailable, match='unresolved_send'):
        admission.admit(view, op(2), json.dumps(body('h1')))


def test_repair_needs_specific_change_and_latest_failure(monkeypatch):
    view = setup(monkeypatch, [body(), body('h1')])
    retry = body('h1', 1)
    with pytest.raises(StateStoreError, match='latest attempt'):
        admission.admit(view, op(2), json.dumps(retry))
    retry['response_attempt'].update(source_call_id='call-1', diagnostic_paths=[])
    with pytest.raises(StateStoreError, match='no identified gaps'):
        admission.admit(view, op(2), json.dumps(retry))


def test_capacity_grant_cannot_silently_expand_original_input(monkeypatch):
    view = setup(monkeypatch, [])
    monkeypatch.setattr('edara.agent.model_budget_state.context_budget_for_role',
                        lambda v, role: dict(input_limit=200000))
    monkeypatch.setattr('edara.agent.task_state.read_task_root', lambda v: dict(budget_capsule='budget'))
    view.read_blob = lambda ref: json.dumps(dict(roles=dict(scientific_reviewer=dict(request_input_token_bound=96000))))
    with pytest.raises(PartCapacityUnavailable, match='zero send'):
        admission.check_response_capacity(view, op(1), json.dumps(body()),
                                          dict(role='scientific_reviewer', token_count=96001))


def test_upstream_documentation_is_not_endpoint_capacity(monkeypatch):
    from edara.agent.model_capacity import PROFILE_V2
    view = setup(monkeypatch, [body()])
    retry = body('full', 1)
    retry['response_attempt'].update(kind='expand_output', previous_output_limit=32768)
    monkeypatch.setattr('edara.agent.model_capacity.current_grant', lambda v: ('ref', dict(profile=dict(
        schema_version=PROFILE_V2, roles=dict(scientific_reviewer=dict(verification='documented_pending_endpoint'))))))
    with pytest.raises(PartCapacityUnavailable, match='unverified_capacity'):
        admission.check_response_attempt(view, retry, dict(max_tokens=65536))


def test_partial_output_growth_cannot_replace_the_required_full_capacity(monkeypatch):
    view = setup(monkeypatch, [body()])
    view.objects['call-0'].update(response_ref='response', usage={})
    view.objects['request-0']['model_identity'] = dict(model_id='fixture')
    view.read_blob = lambda ref: b'saved provider response'
    monkeypatch.setattr('edara.agent.model_capacity.current_grant', lambda v: None)
    monkeypatch.setattr('edara.agent.model_transport.read_provider_delivery', lambda *a, **k: (
        dict(choices=[dict(finish_reason='length', message=dict(content=''))],
             usage=dict(completion_tokens_details=dict(reasoning_tokens=32768))), None))
    retry = body('full', 1)
    retry['response_attempt'].update(kind='expand_output', previous_output_limit=32768)
    with pytest.raises(PartCapacityUnavailable, match='no_capacity_gain'):
        admission.check_response_attempt(view, retry, dict(max_tokens=41732))
    admission.check_response_attempt(view, retry, dict(max_tokens=65536))
