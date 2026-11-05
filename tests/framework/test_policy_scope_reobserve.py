"""Frozen scope changes are handled before replaying or buying a decision/audit."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService, RuntimeControlError
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.science import PolicyScienceService
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_correction import HistoricalV1Client
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher, decision_for
from tests.framework.test_research_recovery import FixtureCrash
from tests.framework.test_research_versions import research


@pytest.mark.parametrize('change', ['scientific_state', 'history_only', 'task_constraints'])
@pytest.mark.parametrize('allocated_job', [False, True])
def test_unstarted_observation_is_rechecked_before_buying_a_selection(research, change, allocated_job, monkeypatch):
    from edara.framework.execution.context import current_context
    from tests.framework.test_research_versions import idea_request
    db, service, contract = research
    policy = ObservingPolicy(lambda view: decision_for(view, 'inspect', target='e1'))
    class PauseBeforeSelection(PolicyLoop):
        def _choose(self, step, observation):
            if allocated_job:
                self._model_job(step,'decision_job_id','policy',{'observation':observation,'repair_error':None})
            context = current_context(self.db.conn)
            state = self.runtime.get_execution(self.execution_id)
            self.runtime.control(self.execution_id, 'pause', expected_control_revision=state['control_revision'],
                idempotency_key='pause-unstarted-selection', reason='Pause after freezing observation, before buying a decision')
            self.runtime.assert_dispatch(self.execution_id, context['owner_token'], context['control_revision'])
    old = PauseBeforeSelection(db.path.parent, policy, TracingDispatcher(db.path.parent, mode='fake'),
                               mode='fake', budget_microusd=100_000, max_steps=1)
    with monkeypatch.context() as prior:
        if change == 'task_constraints':
            prior.setattr('edara.framework.policy.action_contract.TASK_CONSTRAINT_PROTOCOL', 'mainline-task/v1')
        assert old.run()['status'] == 'paused'
    original = dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0', (old.run_id,)))
    assert bool(original['decision_job_id']) == allocated_job and not policy.observations
    if change == 'scientific_state':
        version = service.create_version(idea_request(contract))
    else:
        db.event('policy', 'fixture_history_only', 'unrelated', {'note': 'No scientific input changed'})
        version = None
    def choose(view):
        if version:
            assert version['version_id'] in {v['version_id'] for v in view['research']['artifacts']}
        return decision_for(view, 'inspect', target='e1')
    policy = ObservingPolicy(choose)
    runtime = RuntimeService(db.conn);state = runtime.get_execution(old.execution_id)
    runtime.control(old.execution_id, 'resume', expected_control_revision=state['control_revision'],
                    idempotency_key='resume-unstarted-selection')
    dispatcher = TracingDispatcher(db.path.parent, mode='fake')
    changed = change != 'history_only'
    resumed = PolicyLoop(db.path.parent, policy, dispatcher, mode='fake', budget_microusd=100_000,
        run_id=old.run_id, execution_id=old.execution_id, max_steps=2 if changed else 1)
    result = resumed.run()
    assert result['status'] == 'paused', result
    assert len(policy.observations) == 1
    assert [d['action'] for d in dispatcher.dispatched] == ['inspect']
    after = dict(db.fetchone('SELECT * FROM policy_steps WHERE step_id=?', (original['step_id'],)))
    assert after['observation_json'] == original['observation_json']
    if changed:
        assert after['status'] == 'stale' and after['decision_job_id'] == original['decision_job_id']
        assert 'scientific_snapshot_token' in json.loads(after['result_json'])['scope_change']
    else:
        assert after['status'] == 'done' and after['decision_job_id']


def _pause_after_saved_response(client, db, execution_id):
    complete = client.complete_json
    def pause(*args, **kwargs):
        complete(*args, **kwargs)
        runtime = RuntimeService(db.conn); state = runtime.get_execution(execution_id())
        runtime.control(state['execution_id'], 'pause', expected_control_revision=state['control_revision'],
            idempotency_key='pause-scope-receipt:'+str(state['control_revision']),
            reason='Fixture boundary after the original saved response, before selection consumption')
        raise RuntimeControlError('runtime_paused', 'Inspect the original frozen selection before consuming it')
    return pause


def _origin(research, monkeypatch, *, delivery="received"):
    db, _, _ = research
    sent = []
    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        if delivery == "unknown":
            raise FrameworkError("outcome_unknown", "Original delivery cannot be determined")
        if delivery == "inflight":
            raise FixtureCrash("Process vanished after claim, before persisting transport outcome")
        packet = json.loads(prepared.body["messages"][-1]["content"])
        offer = next(o for o in packet["offers"] if o["action"] == "conclude" and o["operation"] == "inconclusive")
        return _raw(prepared, content=json.dumps({"offer_id": offer["offer_id"], "reason": "A bounded unresolved conclusion.",
            "research_task": {"scope": "Only admitted observations.", "limitations": ["No experiment was executed."]},
            "nonempty_unknown_condition": "Retain the unresolved scientific obligation."}))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = HistoricalV1Client(db, _profile(), budget_microusd=100_000)
    policy = PolicyModel(client)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy, max_steps=2,
        budget_microusd=100_000, config={"fixture_model_config": _profile().model_dump(mode="json")})
    if delivery == "inflight":
        # Fault injection models a process killed before its failure receipt,
        # retaining the real operation claim and held budget.
        original = OperationService.record_failure
        def persist_failure(service, operation_id, attempt_number, error):
            if not isinstance(error, FixtureCrash):
                return original(service, operation_id, attempt_number, error)
        with monkeypatch.context() as crash:
            crash.setattr(OperationService, "record_failure", persist_failure)
            with pytest.raises(FixtureCrash):
                loop.run()
    elif delivery == 'received':
        # Current task isolation can make a new bounded planning turn. Freeze
        # the intended receipt boundary with native pause instead of assuming
        # that every invalid selection permanently stops the whole run.
        with monkeypatch.context() as boundary:
            boundary.setattr(client, 'complete_json', _pause_after_saved_response(client, db, lambda:loop.execution_id))
            assert loop.run()['status'] == 'paused'
    else:
        loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0", (loop.run_id,)))
    assert not dispatcher.dispatched and step["audit_job_id"] is None and len(sent) == 1
    return loop, step, policy, client.last_call_id, sent


def _change_contract(research):
    _, service, contract = research
    payload = contract["payload"]
    return service.register_contract({"topic": payload["topic"],
        "rq_ids": [q["rq_id"] for q in payload["questions"]],
        "research_questions": [q["question"] for q in payload["questions"]],
        "scope_rq_ids": payload["scope_rq_ids"], "required_rq_ids_by_stage": payload["required_rq_ids_by_stage"],
        "user_constraints": ["Limit any new design to the newly specified observational boundary."],
        "out_of_scope": payload["exclusion"]}, expected_version=contract["version_id"])


def _resume(db, old, policy):
    runtime = RuntimeService(db.conn)
    current = runtime.get_execution(old.execution_id)
    runtime.control(old.execution_id, "resume", expected_control_revision=current["control_revision"],
                    idempotency_key="resume-scope-fixture", reason="Resume with current contract and original funds")
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
                      max_steps=2, run_id=old.run_id, execution_id=old.execution_id)
    return loop.run(), dispatcher


@pytest.mark.parametrize("change", ["contract", "mandate"])
def test_scope_change_supersedes_blocked_original_before_selection_or_audit(research, monkeypatch, change):
    db, service, _ = research
    old, step, _, operation_id, sent = _origin(research, monkeypatch)
    operation = OperationService(db.conn).get(operation_id)
    old_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
    old_result = json.loads(step["result_json"] or '{}')
    money = RuntimeService(db.conn).budget()
    science = PolicyScienceService(db.conn)
    if change == "contract":
        _change_contract(research)
    else:
        mandate = science.mandate()
        request = science.request_user_input({"status": "needs_user_decision", "question": "May another candidate remain active?",
            "reason": "Fixture mandate-only change.", "expected_mandate_version": mandate["version_id"],
            "idempotency_key": "mandate-change-question"})
        science.respond(request["request_id"], expected_mandate_version=mandate["version_id"],
                        idempotency_key="mandate-change-answer", answer={"mandate_changes": {"candidate_max": 4}})
    seen = []
    def choose(observation):
        seen.append(observation)
        assert observation["research"]["topic_contract"]["version_id"] == service.current_contract()["version_id"]
        assert observation["mandate"]["version_id"] == science.mandate()["version_id"]
        return decision_for(observation, "inspect", target="e1")
    policy = ObservingPolicy(choose)
    result, dispatcher = _resume(db, old, policy)
    assert result["status"] == "paused" and len(seen) == 1 and not policy.audited
    assert [item["action"] for item in dispatcher.dispatched] == ["inspect"]
    stale = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
    assert stale["status"] == "stale" and stale["error"] == step["error"]
    assert stale["audit_job_id"] is None and stale["cost_microusd"] == step["cost_microusd"]
    evidence = json.loads(stale["result_json"])
    assert all(evidence[key] == value for key, value in old_result.items() if key != "next_action")
    assert evidence["scope_change"]["mandate_version"]["original"] != evidence["scope_change"]["mandate_version"]["current"]
    event = json.loads(db.fetchone("SELECT payload FROM events WHERE kind='scientific_work_superseded'")["payload"])
    prior = next(item for item in event["prior_jobs"] if item["job_id"] == old_job["job_id"])
    assert prior["status"] == old_job["status"] and prior["error"] == old_job["error"]
    after = OperationService(db.conn).get(operation_id)
    for field in ("raw", "request", "attempts", "processing", "original_processing"):
        assert after[field] == operation[field]
    assert RuntimeService(db.conn).budget() == money and len(sent) == 1


@pytest.mark.parametrize("delivery", ["unknown", "inflight"])
def test_scope_change_cannot_supersede_uncertain_delivery(research, monkeypatch, delivery):
    db, _, _ = research
    old, step, _, operation_id, sent = _origin(research, monkeypatch, delivery=delivery)
    _change_contract(research)
    policy = ObservingPolicy(lambda observation: decision_for(observation, "inspect", target="e1"))
    result, dispatcher = _resume(db, old, policy)
    assert result["status"] == "waiting" and not policy.observations and not dispatcher.dispatched
    assert db.fetchone("SELECT status FROM policy_steps WHERE step_id=?", (step["step_id"],))["status"] != "stale"
    assert not db.fetchone("SELECT 1 FROM events WHERE kind='scientific_work_superseded'")
    operation = OperationService(db.conn).get(operation_id)
    assert not operation["raw"] and len(operation["attempts"]) == 1 and len(sent) == 1
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_unrelated_history_does_not_invalidate_frozen_scope(research, monkeypatch):
    db, _, _ = research
    old, step, policy, operation_id, sent = _origin(research, monkeypatch)
    db.event("policy", "fixture_history_added", "history-only", {"note": "No contract or mandate changed"})
    with monkeypatch.context() as boundary:
        boundary.setattr(policy.client, 'complete_json', _pause_after_saved_response(policy.client, db, lambda:old.execution_id))
        result, dispatcher = _resume(db, old, policy)
    assert result["status"] == "paused" and not dispatcher.dispatched
    assert db.fetchone("SELECT status FROM policy_steps WHERE step_id=?", (step["step_id"],))["status"] != "stale"
    assert not db.fetchone("SELECT 1 FROM events WHERE kind='scientific_work_superseded'")
    assert len(sent) == 1 and OperationService(db.conn).get(operation_id)["raw"]


def test_paid_assessment_survives_task_constraint_upgrade(research, monkeypatch):
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.p1a.client import LiveModelClient
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize(); science.ensure_mandate(contract['version_id'])
    science.register_problem('topic', {'criterion': 'grounding', 'stage': 'idea',
        'rq_id': 'rq-1', 'required_action': 'assess_evidence'})
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(prepared.request_fingerprint)
        return _raw(prepared, content=json.dumps({'assessments': [{
            'problem_id': p, 'verdict': 'insufficient', 'evidence_refs': [],
            'reason': 'The original independent evidence is insufficient.', 'limitations': []
        } for p in packet['task']['problem_ids']]}))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    policy = ObservingPolicy(lambda obs: decision_for(obs, 'assess_evidence',
        problem_ids=[p['problem_id'] for p in obs['problems']], evidence_refs=['e1']))
    dispatcher = TracingDispatcher(db.path.parent, mode='fake', evidence_assessor=client)
    old = PolicyLoop(db.path.parent, policy, dispatcher, mode='fake', audit_model=policy,
        max_steps=1, budget_microusd=100_000,
        config={'fixture_model_config': _profile().model_dump(mode='json')})
    complete = client.complete_json
    def pause_after_response(*args, **kwargs):
        complete(*args, **kwargs)
        runtime = RuntimeService(db.conn); state = runtime.get_execution(old.execution_id)
        runtime.control(old.execution_id, 'pause', expected_control_revision=state['control_revision'],
            idempotency_key='pause-paid-assessment')
        raise RuntimeControlError('runtime_paused', 'Pause before publishing the original paid judgment')
    with monkeypatch.context() as prior:
        prior.setattr('edara.framework.policy.action_contract.TASK_CONSTRAINT_PROTOCOL', 'mainline-task/v1')
        prior.setattr(client, 'complete_json', pause_after_response)
        assert old.run()['status'] == 'paused'
    assert len(sent) == 1
    step = dict(db.fetchone('SELECT * FROM policy_steps WHERE policy_run_id=?', (old.run_id,)))
    operation = OperationService(db.conn).get(client.last_call_id)
    runtime = RuntimeService(db.conn); state = runtime.get_execution(old.execution_id); money = runtime.budget()
    runtime.control(old.execution_id, 'resume', expected_control_revision=state['control_revision'],
        idempotency_key='resume-paid-assessment')
    resumed = PolicyLoop(db.path.parent, policy, dispatcher, mode='fake', audit_model=policy,
        max_steps=1, run_id=old.run_id, execution_id=old.execution_id, config=state['config'])
    assert resumed.run()['status'] == 'paused'
    after = db.fetchone('SELECT * FROM policy_steps WHERE step_id=?', (step['step_id'],))
    assert after['status'] == 'done' and after['observation_json'] == step['observation_json']
    assert json.loads(after['result_json'])['assessments'][0]['verdict'] == 'insufficient'
    current = OperationService(db.conn).get(operation['operation_id'])
    for field in ('raw', 'request', 'attempts'):
        assert current[field] == operation[field]
    assert len(sent) == 1 and runtime.budget() == money
