"""Native maximum-output truncation keeps raw evidence and rejects equal-size resends."""
from copy import deepcopy
import hashlib
import json


def test_maximum_length_uses_native_output_plan_before_fixed_comparison(tmp_path, monkeypatch):
    import test_maximum_capacity_native as base
    original = base.exercise_maximum_requests
    monkeypatch.setattr(base, 'exercise_maximum_requests',
        lambda *args: original(*args, tail=exercise_maximum_truncation))
    base.test_four_stages_use_maximum_first_request_and_exact_reservation(tmp_path, monkeypatch)


def exercise_maximum_truncation(store, loop, policy, models, previews, wires, prepared, ledger, monkeypatch):
    import native_proposal_fixture as fixture
    from test_proposal_conditions import comparison_fields
    from edara.agent import model_budget_state
    from edara.agent.context_management import pending_plans
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.model_transport import read_provider_delivery
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.proposal_response_protocol import DELIVERY_V3, classify_delivery
    from edara.agent.store_v2 import ObjectRef, digest

    model = next(model for model in models if model.role == 'scientific_reviewer')
    attempted, bodies = [], []
    prior_attempts = len(ledger.receipt()['attempts'])
    planner = model_budget_state.plan_request_capacity
    def record_plan(transport, context, operation, parameters):
        result = planner(transport, context, operation, parameters)
        attempted.append(dict(operation_id=operation, context=deepcopy(context), result=deepcopy(result)))
        return result
    monkeypatch.setattr(model_budget_state, 'plan_request_capacity', record_plan)
    class Response:
        def __init__(self, value): self.value = json.dumps(value).encode()
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return self.value
    def fake_open(request, endpoint_url, connection_trace=None):
        preview = previews[-1]
        body = response_body(preview['prompt']); bodies.append(body)
        wire = json.loads(request.data); wires.append(wire)
        decision = preview['capacity_decision']
        assert wire['messages'] == preview['context']['messages']
        assert hashlib.sha256(request.data).hexdigest() == decision['wire_sha256']
        assert wire['max_tokens'] == decision['max_tokens']
        attempt = ledger.receipt()['attempts'][-1]
        assert attempt['input_token_upper_bound'] == decision['billing_input_token_upper_bound']
        assert attempt['output_token_limit'] == decision['max_tokens']
        name = body['response_task']['task_id']
        if name == 'full':
            assert len(wires) == 1, 'An already maximal full request must not be resent.'
            text, finish, output = '', 'length', decision['max_tokens']
        else:
            fields = comparison_fields(body['inputs']['anchor'], body['inputs']['evidence_view'], body['inputs']['candidates'])
            if name in {'h1', 'h2'}:
                answer = dict(assessments=[fields['assessments'][int(name[1])-1]])
                assert 'assigned candidate only' in body['instruction']
                assert 'Select one eligible candidate' not in body['instruction']
            else:
                assert name == 'joint'
                answer = {key: value for key, value in fields.items() if key in COMPARISON_FIELDS and key != 'assessments'}
                answer['assessment_replacements'] = []
            text, finish, output = json.dumps(answer), 'stop', 2
        return Response(dict(model=preview['model_identity']['model_id'],
            choices=[dict(finish_reason=finish, message=dict(content=text))],
            usage=dict(prompt_tokens=5, completion_tokens=output, total_tokens=5+output,
                completion_tokens_details=dict(reasoning_tokens=output if finish == 'length' else 0))))
    monkeypatch.setattr(model.transport.client, '_open_live', fake_open)

    loop.step(created_at=fixture.NOW, policy_model=policy)
    _, output_ref, plan = pending_plans(store.view())[0]
    assert plan['cause'] == 'output_truncated' and len(wires) == 1
    first_call = store.view().get('model_calls', plan['call_id'])
    first_request = store.read_object(ObjectRef.parse(first_call['request_ref']))
    failed_bytes = store.read_blob(ObjectRef.parse(first_call['response_ref']))
    raw, _ = read_provider_delivery(failed_bytes, model_id=model.transport.identity['model_id'], usage=first_call['usage'])
    assert classify_delivery(raw)['kind'] == 'reasoning_only_truncated'
    assert first_request['capacity_decision']['max_tokens'] == wires[0]['max_tokens']
    loop.step(created_at=fixture.NOW, policy_model=policy)
    assert store.view().reference('context_resolutions', output_ref.sha256) is not None
    loop.step(created_at=fixture.NOW, policy_model=policy)

    rendered = [row for row in attempted if ':output:' in row['operation_id']]
    assert rendered, 'The real output-management request must be rendered before rejecting equal capacity.'
    assert all(row['result']['parameters']['max_tokens'] <= wires[0]['max_tokens'] for row in rendered)
    for row in rendered:
        decision = row['result']['capacity_decision']
        assert decision['messages_sha256'] == digest(row['context']['messages'])
        assert decision['input_count'] == row['context']['token_count']
    assert [(body['response_task']['task_id'], body['response_task']['attempt']) for body in bodies] == [
        ('full', 0), ('h1', 0), ('h2', 0), ('joint', 0)]
    assert all(body['response_delivery']['schema_version'] == DELIVERY_V3 for body in bodies)
    assert len(wires) == len(prepared) == 4
    assert not any(':output:' in operation for operation in prepared)
    assert store.read_blob(ObjectRef.parse(first_call['response_ref'])) == failed_bytes
    completed = [row for row in read_skill_executions(store.view())
        if row['skill_invocation']['capability_id'] == 'proposal.hypothesis.select']
    assert len(completed) == 1 and completed[0]['skill_result']['status'] == 'completed'
    comparison = store.view().get('research_artifacts', completed[0]['skill_result']['outputs']['comparison_sha256'])
    assert comparison['selected_candidate_id'] == bodies[-1]['inputs']['candidates']['candidates'][1]['candidate_id']
    attempts = ledger.receipt()['attempts'][prior_attempts:]
    assert len(attempts) == 4
    assert all(row['status'] == 'completed' for row in attempts)
    # Every sent fixed duty used the same decision saved in its immutable request.
    for preview in previews[1:]:
        call = model.transport.journal.find_operation(preview['operation_id'])
        request = store.read_object(ObjectRef.parse(call['request_ref']))
        assert request['capacity_decision'] == preview['capacity_decision']
        assert response_body(scientific_prompt(store.view(), request))['response_task'] in [body['response_task'] for body in bodies]
