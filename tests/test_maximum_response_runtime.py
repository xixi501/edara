"""Maximum-capacity response routing keeps frozen calls and scientific duties explicit."""
from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from edara.agent import proposal_response_protocol as protocol
from edara.agent.store_v2 import StateStoreError, digest


@pytest.mark.parametrize('version, profile, expected', [
    (None, None, protocol.DELIVERY),
    ('edara.resume-implementation/v3', None, protocol.DELIVERY_V2),
    (None, {'explicit': 'new configuration'}, protocol.DELIVERY_V3),
    ('edara.resume-implementation/v4', {'explicit': 'new resume'}, protocol.DELIVERY_V3),
])
def test_delivery_version_requires_explicit_capacity_authority(monkeypatch, version, profile, expected):
    binding = None if version is None else dict(schema_version=version,
        proposal_response_delivery=protocol.DELIVERY_V2 if version.endswith('/v3') else protocol.DELIVERY_V3)
    if version == 'edara.resume-implementation/v4':
        binding.update(capacity_profile=profile, capacity_profile_sha256=digest(profile))
    monkeypatch.setattr('edara.agent.resume_state.current', lambda view: binding)
    monkeypatch.setattr('edara.agent.model_capacity.maximum_profile', lambda view: profile, raising=False)
    assert protocol.delivery_version(object()) == expected
    if version == 'edara.resume-implementation/v4':
        binding['capacity_profile_sha256'] = '0'*64
        with pytest.raises(StateStoreError, match='capacity binding'):
            protocol.delivery_version(object())


@pytest.mark.parametrize('task_id', ['h1', 'h2'])
def test_fixed_assessment_prompt_owns_one_candidate_and_all_scientific_checks(monkeypatch, task_id):
    from test_response_fixed_comparison import fixture, execute
    skill, model, inputs = fixture(monkeypatch)
    execute(skill, inputs)
    body = next(row['body'] for row in model.rows[1:] if row['body']['response_task']['task_id'] == task_id)
    instruction = body['instruction']
    assert 'assigned candidate only' in instruction
    assert 'one complete assessment' in instruction
    assert 'both candidates' not in instruction and 'Assess both' not in instruction
    assert 'Independently compare both' not in instruction
    assert 'Select one eligible candidate' not in instruction
    assert 'supporting relations and counterevidence' in instruction
    assert 'actual existing target_context' in instruction
    assert 'Unknown is allowed with verification' in instruction


def test_joint_prompt_preserves_whole_assessment_replacements(monkeypatch):
    from test_response_fixed_comparison import fixture, execute
    skill, model, inputs = fixture(monkeypatch)
    execute(skill, inputs)
    body = model.rows[-1]['body']
    assert body['response_task']['task_id'] == 'joint'
    assert 'two complete saved comparison_assessments' in body['instruction']
    assert 'assessment_replacements: []' in body['instruction']
    assert 'source-grounded rationale' in body['instruction']
    assert 'Select one eligible candidate' in body['instruction']


def maximum_model(monkeypatch):
    from test_response_request_preview import model_fixture
    from edara.agent import proposal_delivery_admission as admission
    from edara.agent import model_budget_state as budget
    model, view, writes, sends = model_fixture(monkeypatch, count=100000)
    monkeypatch.setattr(protocol, 'delivery_version', lambda view: protocol.DELIVERY_V3)
    progress = dict(schema_version=protocol.DELIVERY_V3, window_id='window', stage='comparison',
        work_id='comparison:0', max_stage_remedies=7, max_total_remedies=10)
    monkeypatch.setattr(admission, 'response_progress', lambda *args: dict(progress))
    capture_limit = 199487
    monkeypatch.setattr('edara.agent.model_capacity.maximum_context_budget', lambda *a: dict(input_limit=capture_limit))
    factory = model.context_factory
    model.context_factory = lambda *a, **kw: dict(factory(*a, **kw), token_limit=capture_limit)
    decision = dict(schema_version='edara.model-request-capacity/v1',
        capability=dict(model_context_window=200000, safety_margin=512),
        max_tokens=90000, input_limit=109488, capture_input_limit=capture_limit,
        limiting_factors=['budget'], billing_input_token_upper_bound=150000,
        billing_output_token_limit=90000, request_wire_encoding='utf8-structured/v1',
        timeout_seconds=1800)
    plans = []
    def plan(transport, context, operation, parameters):
        plans.append(dict(context=deepcopy(context), operation=operation))
        assert context['token_count'] == 100000 and context['token_limit'] == capture_limit
        return dict(parameters=dict(parameters, max_tokens=decision['max_tokens']), capacity_decision=deepcopy(decision))
    monkeypatch.setattr(budget, 'plan_request_capacity', plan)
    return model, view, writes, sends, decision, plans


def test_maximum_preview_send_share_decision_after_complete_capture(monkeypatch):
    from test_response_request_preview import CapturedSend, body
    model, view, writes, sends, decision, plans = maximum_model(monkeypatch)
    # A new request cannot reuse an old input-management projection.
    monkeypatch.setattr('edara.agent.context_management.managed_context',
        lambda *a, **kw: pytest.fail('v3 must capture the complete current input'))
    preview = model.preview_call(system='system', prompt=json.dumps(body()))
    assert preview['capacity_decision'] == decision
    assert preview['capacity']['input_limit'] == 109488
    assert preview['capacity']['capture_input_limit'] == preview['context']['token_limit'] == 199487
    assert preview['parameters']['max_tokens'] == 90000
    assert writes == sends == [] and model._ordinal == 0
    with pytest.raises(CapturedSend):
        model.call(system='system', prompt=json.dumps(body()))
    assert len(plans) == 2 and plans[0] == plans[1]
    assert writes[0]['capacity_decision'] == decision
    assert writes[0]['parameters'] == preview['parameters']
    assert writes[0]['context'] == preview['context'] and sends == ['sent-call']


def test_maximum_unaffordable_preview_and_send_stop_before_prepare(monkeypatch):
    from test_response_request_preview import body
    from edara.agent.model_budget_state import ModelBudgetExceeded
    from edara.agent.proposal_composition import PartCapacityUnavailable
    model, view, writes, sends, decision, plans = maximum_model(monkeypatch)
    def denied(*args): raise ModelBudgetExceeded('remaining budget cannot fund this request')
    monkeypatch.setattr('edara.agent.model_budget_state.plan_request_capacity', denied)
    for method in (model.preview_call, model.call):
        with pytest.raises(PartCapacityUnavailable, match='remaining budget'):
            method(system='system', prompt=json.dumps(body()))
    assert writes == sends == [] and model._ordinal == 0


def test_saved_maximum_decision_is_read_not_replanned(monkeypatch):
    from test_response_request_preview import CapturedSend
    model, view, writes, sends, decision, plans = maximum_model(monkeypatch)
    saved = dict(role=model.role, token_count=100000, token_limit=199487,
        prompt='saved scientific prompt', messages=[dict(role='system', content='saved system'), dict(role='user', content='saved input')])
    view.objects['saved-context'] = saved
    view.objects['saved-request'] = dict(operation_id='current:model:scientific_reviewer:0',
        context_ref='saved-context', prompt='saved scientific prompt', capacity_decision=decision,
        parameters=dict(model.parameters, max_tokens=90000))
    model.transport.journal.find_operation = lambda operation: dict(call_id='saved', request_ref='saved-request')
    model.context_factory = lambda *a, **kw: pytest.fail('saved context must remain immutable')
    preview = model.preview_call(system='ignored', prompt='ignored')
    assert preview['mode'] == 'saved' and preview['capacity_decision'] == decision and not plans
    with pytest.raises(CapturedSend): model.call(system='ignored', prompt='ignored')
    assert writes == [] and sends == ['saved'] and not plans


def test_saved_billing_and_timeout_use_decision_without_client_floor(monkeypatch):
    from edara.agent.model_transport import JournalModelTransport
    monkeypatch.setattr('edara.agent.review_cycle.for_operation', lambda *a: None)
    monkeypatch.setattr('edara.agent.work_continuation.response_timeout', lambda *a: pytest.fail('new decision owns timeout'))
    client = SimpleNamespace(timeout=900, billing_prompt_token_upper_bound=96000,
        billing_completion_token_upper_bound=32768, request_wire_encoding='old', request_capacity_decision=None)
    transport = object.__new__(JournalModelTransport)
    transport.client = client; transport.ledger = None
    transport.journal = SimpleNamespace(store=SimpleNamespace(view=lambda: None))
    decision = dict(billing_input_token_upper_bound=12500, billing_output_token_limit=123456,
        request_wire_encoding='new', timeout_seconds=1800)
    request = dict(operation_id='prepared:model:proposer:0', capacity_decision=decision)
    with transport._saved_billing_bounds(request, None), transport._recovery_response_timeout({}, request):
        assert client.billing_prompt_token_upper_bound == 12500
        assert client.billing_completion_token_upper_bound == 123456
        assert client.request_capacity_decision is decision and client.timeout == 1800
        assert client.request_wire_encoding == 'new'
    assert client.__dict__ == dict(timeout=900, billing_prompt_token_upper_bound=96000,
        billing_completion_token_upper_bound=32768, request_wire_encoding='old', request_capacity_decision=None)


@pytest.mark.parametrize('operation', protocol.STAGES)
def test_new_truncation_captures_full_source_under_v3_without_changing_saved_v2(monkeypatch, operation):
    from test_response_request_encoding_v2 import capture
    from edara.agent import output_context
    from edara.agent.context_encoding import capsule_body
    from edara.agent.store_v2 import StateRef
    prompt = json.dumps(dict(operation=operation, response_contract={'schema_version': protocol.VERSION},
        request_representation=protocol.REQUEST_REPRESENTATION, inputs={'condition': 'exact 未知 condition' * 70},
        response_delivery=dict(schema_version=protocol.DELIVERY_V2, window_id='window', stage=protocol.STAGES[operation],
            work_id=protocol.STAGES[operation]+':0', max_stage_remedies=protocol.STAGE_REMEDIES[protocol.STAGES[operation]], max_total_remedies=10)))
    original = capture(prompt, 30000)
    ref = SimpleNamespace(sha256='c'*64)
    plan = dict(cause='output_truncated', operation_id='native:model:scientific_reviewer:0',
        implementation='context-manager/v8', snapshot=original, prompt=prompt, call_id='call',
        state_ref={'sequence': 1}, system=original['messages'][0]['content'], role='scientific_reviewer',
        budget=dict(input_limit=30000, model_identity=original['model_identity'], tokenizer_identity=original['tokenizer_identity']))
    class View:
        state_ref = StateRef('fixture', 2, 'd'*64)
        def references(self, group): return [('plan', ref)] if group == 'context_plans' else []
        def get(self, group, key): return {'request_ref': 'request'}
        def read_object(self, value): return {'parameters': {'max_tokens': 100}} if value == 'request' else plan
        def reference(self, group, key): return ref
    view = View()
    monkeypatch.setattr(output_context, 'ObjectRef', SimpleNamespace(parse=lambda value: value))
    monkeypatch.setattr('edara.agent.task_state.read_task_root', lambda view: {'task_id': 'scope'})
    monkeypatch.setattr('edara.agent.proposal_delivery_admission.response_progress', lambda v, op, body: body['response_delivery'])
    monkeypatch.setattr('edara.agent.model_capacity.maximum_context_budget', lambda *args: dict(plan['budget'], input_limit=200000))
    op = plan['operation_id'] + ':output:' + ref.sha256
    frozen = deepcopy(plan)
    old = output_context.context_for(view, op)
    new = output_context.context_for(view, op, response_version=protocol.DELIVERY_V3)
    assert plan == frozen and old['token_limit'] == 30000 and new['token_limit'] == 200000
    old_science = capsule_body(old)['query']['original_request']['query']
    new_science = capsule_body(new)['query']['original_request']['query']
    assert old_science['response_delivery']['schema_version'] == protocol.DELIVERY_V2
    assert new_science['response_delivery']['schema_version'] == protocol.DELIVERY_V3
    assert new_science['inputs'] == old_science['inputs'] == json.loads(prompt)['inputs']
    assert new['source_refs'] == old['source_refs'] and new['required_ids'] == old['required_ids']
    assert new['wire_encoding'] == old['wire_encoding']
    assert output_context.scientific_prompt(view, {'operation_id': op}) == output_context.regeneration_prompt(view, plan)
    assert output_context.validate_request(view, {'operation_id': op, 'capacity_decision': {}}, new)
    from edara.agent.research_memory import ContextBudgetExceeded
    monkeypatch.setattr('edara.agent.model_capacity.maximum_context_budget', lambda *args: dict(plan['budget'], input_limit=500))
    with pytest.raises(ContextBudgetExceeded) as rejected:
        output_context.context_for(view, op, response_version=protocol.DELIVERY_V3)
    attempted = rejected.value.management['snapshot']
    diagnostic = rejected.value.management['capacity_diagnostic']
    assert attempted['messages'] == new['messages'] and attempted['token_count'] == new['token_count']
    assert diagnostic['actual_input_count'] == new['token_count'] and diagnostic['input_limit'] == 500
    assert diagnostic['messages_sha256'] == digest(new['messages'])
    assert plan == frozen


def test_v3_allowance_inherits_v2_sends_and_does_not_accept_downgrade(monkeypatch):
    from test_response_recovery_allowance import body, setup, op
    from edara.agent import proposal_delivery_admission as admission
    from edara.agent.proposal_composition import PartCapacityUnavailable
    rows = [body(), body('full', 1), body('h1'), body('h1', 1), body('h2'), body('h2', 1), body('joint'), body('joint', 1)]
    view = setup(monkeypatch, rows)
    monkeypatch.setattr(protocol, 'delivery_version', lambda view: protocol.DELIVERY_V3)
    new = body('h1'); new['response_delivery']['schema_version'] = protocol.DELIVERY_V3
    assert admission.response_allowance(view, new['response_delivery'])['stage_remaining'] == 0
    with pytest.raises(PartCapacityUnavailable, match='exhausted'):
        admission.admit(view, op(30), json.dumps(new))
    with pytest.raises(StateStoreError, match='explicitly bound maximum'):
        admission.admit(view, op(30), json.dumps(body('h1')))


@pytest.mark.parametrize('available, expected_calls', [
    (100001, [('h1', 1), ('h2', 0), ('joint', 0)]),
    (32768, [('h2', 0)]),
])
def test_maximum_takeover_retries_saved_h1_only_with_real_output_growth(monkeypatch, available, expected_calls):
    from test_response_fixed_comparison import fixture, execute
    from edara.agent import proposal_condition_runtime as runtime
    from edara.agent.output_feedback import ModelOutputError
    seed_skill, seed, inputs = fixture(monkeypatch)
    execute(seed_skill, inputs)
    saved = deepcopy(seed.rows[:2])
    saved[1].update(payload=None, classification={'kind': 'reasoning_only_truncated'})
    frozen = deepcopy(saved)
    skill, model, inputs = fixture(monkeypatch, saved=saved)
    model.proposal_response_delivery_version = lambda: protocol.DELIVERY_V3
    monkeypatch.setattr(runtime, 'require_growth_authorization',
        lambda *args: pytest.fail('v3 must not use the legacy tier authorization'))
    original = model.call_response_task
    def call(*, system, prompt, preview=False):
        if preview:
            body = json.loads(prompt)
            model.previews.append((body['response_task']['task_id'], body['response_task']['attempt']))
            return {'parameters': {'max_tokens': available}}
        return original(system=system, prompt=prompt)
    model.call_response_task = call
    if available > 32768:
        answer, _, _ = execute(skill, inputs)
        assert answer['outcome'] == 'selected'
        recovered = model.rows[2]['body']
        assert recovered['response_attempt'] == dict(kind='expand_output', source_call_id=saved[1]['call_id'],
            diagnostic_paths=[], previous_output_limit=32768)
        assert 'response_repair' not in recovered
    else:
        with pytest.raises(ModelOutputError, match='fixed_comparison_incomplete'):
            execute(skill, inputs)
    assert model.previews == [('h1', 1)]
    assert model.calls == expected_calls
    assert model.rows[:2] == frozen
