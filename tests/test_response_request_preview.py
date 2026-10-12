"""Preview and send share real rendering/admission without speculative repair space."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from edara.agent import model_transport as mt
from edara.agent.proposal_composition import PartCapacityUnavailable
from edara.agent.store_v2 import digest
from test_response_delivery_window import setup, body, op


class CapturedSend(BaseException):
    pass


def model_fixture(monkeypatch, *, sent=(), phases=None, count=86798, feedback=None, seed=None):
    view = setup(monkeypatch, list(sent), phases)
    prepared = dict(invocation=dict(capability_id='proposal.hypothesis.select',
        plan_node_id='node', source_state_ref=dict(run_id='fixture', sequence=1)), node_ref='node-ref')
    original_get = view.get
    view.get = lambda group, key: prepared if group == 'skill_invocations' else original_get(group, key)
    view.reference = lambda group, key: 'node-ref' if group == 'plan_nodes' else None
    view.token_count = count
    monkeypatch.setattr(mt, 'ObjectRef', SimpleNamespace(parse=lambda value: value))
    monkeypatch.setattr('edara.agent.research_revision.revision_system', lambda view, prefix, system, **kw: system)
    monkeypatch.setattr('edara.agent.evidence_need_context.model_system', lambda store, prepared, system: system)
    monkeypatch.setattr('edara.agent.engineering_repair.seed_for_invocation', lambda view, invocation: seed)
    monkeypatch.setattr('edara.agent.output_feedback.repair_feedback', lambda view, invocation: feedback)
    monkeypatch.setattr('edara.agent.context_regeneration_encoding.context', lambda *a, **kw: None)
    monkeypatch.setattr('edara.agent.review_handoff.for_operation', lambda *a: None)
    monkeypatch.setattr('edara.agent.review_cycle.for_operation', lambda *a: None)
    monkeypatch.setattr('edara.agent.model_budget_state.context_budget_for_role', lambda *a: dict(
        input_limit=96000, model_context_window=128000, safety_margin=512, output_reserve=32768))
    writes, sends = [], []
    store = SimpleNamespace(view=lambda: view, read_object=view.read_object,
        put_object=lambda *args: writes.append(args))
    journal = SimpleNamespace(store=store, find_operation=lambda operation: None)
    def prepare(operation, context, **kwargs):
        writes.append(dict(operation=operation, context=deepcopy(context), **deepcopy(kwargs)))
        return 'sent-call'
    def obtain(call_id):
        sends.append(call_id)
        raise CapturedSend()
    journal.prepare = prepare
    transport = SimpleNamespace(journal=journal, obtain=obtain,
        identity=dict(adapter_id='fake', model_id='fixture', provider_endpoint_id='offline'))
    def context_factory(view, *, role, system, prompt, identity):
        return dict(role=role, token_count=view.token_count, prompt=prompt,
            messages=[dict(role='system', content=system), dict(role='user', content=json.dumps(dict(query=prompt)))])
    model = mt.NativeResearchJSONModel(transport, role='scientific_reviewer', context_factory=context_factory,
        parameters=dict(max_tokens=32768, request_options={}, json_mode=True, temperature=0, response_format_json=True))
    model.bind_execution('current')
    model.output_capacity = lambda: dict(model_context_window=128000, safety_margin=512, max_output_tokens=32768)
    return model, view, writes, sends


def test_initial_preview_is_readonly_and_matches_actual_request(monkeypatch):
    model, view, writes, sends = model_fixture(monkeypatch)
    before = deepcopy(model.__dict__)
    first = model.preview_call(system='system', prompt=json.dumps(body()))
    second = model.preview_call(system='system', prompt=json.dumps(body()))
    assert first == second and first['mode'] == 'new'
    assert first['capacity'] == dict(input_count=86798, input_limit=96000, model_context_window=128000,
        output_tokens=32768, safety_margin=512, remaining_input=9202, future_remedy='conditional')
    assert writes == sends == [] and model._ordinal == before['_ordinal'] == 0
    assert all(model.__dict__[k] == before[k] for k in ('parameters','call_ids','receipts','usages','reuses'))
    with pytest.raises(CapturedSend):
        model.call(system='system', prompt=json.dumps(body()))
    assert sends == ['sent-call'] and len(writes) == 1
    request = writes[0]
    assert request['context'] == first['context'] and request['parameters'] == first['parameters']
    assert digest(request['context']) == first['context_sha256']
    assert mt.research_request_sha256(model.transport.identity, request['context']['messages']) == first['request_sha256']


@pytest.mark.parametrize('sent, phases, expected', [([], None, 'current request limit'),
    ([0], ['dispatched'], 'unresolved_send'), ([0, 0], None, 'exhausted')])
def test_preview_and_send_both_stop_before_journal_or_transport(monkeypatch, sent, phases, expected):
    model, view, writes, sends = model_fixture(monkeypatch, sent=sent, phases=phases,
        count=96001 if not sent else 86798)
    for method in (model.preview_call, model.call):
        with pytest.raises(PartCapacityUnavailable, match=expected):
            method(system='system', prompt=json.dumps(body()))
    assert writes == sends == [] and model._ordinal == 0


def test_current_output_space_still_caps_output_and_zero_space_stops(monkeypatch):
    model, view, writes, sends = model_fixture(monkeypatch)
    model.output_capacity = lambda: dict(model_context_window=100000, safety_margin=512, max_output_tokens=32768)
    preview = model.preview_call(system='system', prompt=json.dumps(body()))
    assert preview['parameters']['max_tokens'] == 12690
    model.output_capacity = lambda: dict(model_context_window=87000, safety_margin=512, max_output_tokens=32768)
    with pytest.raises(PartCapacityUnavailable, match='No output space'):
        model.preview_call(system='system', prompt=json.dumps(body()))
    assert writes == sends == [] and model.parameters['max_tokens'] == 32768


def test_saved_request_preview_preserves_old_context_and_parameters(monkeypatch):
    model, view, writes, sends = model_fixture(monkeypatch)
    saved_context = dict(role=model.role, token_count=80000, prompt='old prompt',
        messages=[dict(role='system', content='old system'), dict(role='user', content='old envelope')])
    view.objects['saved-context'] = saved_context
    view.objects['saved-request'] = dict(operation_id='current:model:scientific_reviewer:0', context_ref='saved-context',
        prompt='old prompt', parameters=dict(model.parameters, max_tokens=12345))
    model.transport.journal.find_operation = lambda operation: dict(call_id='old', request_ref='saved-request')
    model.context_factory = lambda *a, **kw: pytest.fail('Saved context must not be rebuilt')
    preview = model.preview_call(system='new system', prompt='new prompt')
    assert preview['mode'] == 'saved' and preview['context'] == saved_context
    assert preview['system'] == 'old system' and preview['prompt'] == 'old prompt'
    assert preview['parameters']['max_tokens'] == 12345
    with pytest.raises(CapturedSend):
        model.call(system='new system', prompt='new prompt')
    assert writes == [] and sends == ['old']


def test_remedy_keeps_one_complete_draft_and_checks_actual_larger_input(monkeypatch):
    feedback = dict(feedback_id='feedback', call_ids=['call-0'], errors={'/checks':'missing'}, field=None)
    model, view, writes, sends = model_fixture(monkeypatch, sent=[0], count=95000, feedback=feedback)
    view.objects['request-0']['operation_id'] = 'source:model:scientific_reviewer:0'
    previous = dict(checks=[], preserved='scientific value')
    monkeypatch.setattr('edara.agent.output_composition.reuse_output', lambda *a, **kw: None)
    monkeypatch.setattr('edara.agent.output_feedback.previous_output', lambda *a: previous)
    monkeypatch.setattr('edara.agent.model_budget_state.repair_parameters', lambda view, p, **kw: dict(p))
    preview = model.preview_call(system='system', prompt=json.dumps(body()))
    parsed = json.loads(preview['prompt'])
    assert parsed['output_correction']['previous_output'] == previous
    assert 'development_feedback' not in parsed
    assert preview['capacity']['remaining_input'] == 1000
    with pytest.raises(CapturedSend):
        model.call(system='system', prompt=json.dumps(body()))
    assert writes[0]['context'] == preview['context'] and sends == ['sent-call']
    writes.clear(); sends.clear(); view.token_count = 96001
    for method in (model.preview_call, model.call):
        with pytest.raises(PartCapacityUnavailable, match='current request limit'):
            method(system='system', prompt=json.dumps(body()))
    assert writes == sends == []


def test_recovery_seed_does_not_append_second_previous_output(monkeypatch):
    from edara.agent.proposal_repair_seed import RESPONSE_SEED
    seed = dict(schema_version=RESPONSE_SEED)
    model, view, writes, sends = model_fixture(monkeypatch, feedback={'unused':'must be suppressed'}, seed=seed)
    draft = dict(previous_output=dict(checks=[]), diagnostic_questions=['Review omitted checks'])
    monkeypatch.setattr('edara.agent.proposal_repair_seed.response_seed_input', lambda *a: draft)
    preview = model.preview_call(system='system', prompt=json.dumps(body()))
    parsed = json.loads(preview['prompt'])
    assert parsed['development_feedback'] == draft and 'output_correction' not in parsed
    assert writes == sends == []


def test_reuse_preview_does_not_publish_reuse_or_increment_ordinal(monkeypatch):
    model, view, writes, sends = model_fixture(monkeypatch, feedback={'call_ids':['unused']})
    reused = ({'answer':'saved'}, {'receipt':'saved'}, {'source_call_id':'saved'})
    monkeypatch.setattr('edara.agent.output_composition.reuse_output', lambda *a, **kw: reused)
    preview = model.preview_call(system='system', prompt=json.dumps(body()))
    assert preview['mode'] == 'reuse' and preview['reuse'] == reused[2]
    assert 'context' not in preview and writes == sends == [] and model._ordinal == 0
    assert model.call(system='system', prompt=json.dumps(body()))[0] == reused[0]
    assert writes == [('output_reuse', reused[2])] and sends == [] and model._ordinal == 1


def test_explicit_operation_context_and_output_limit_use_same_preview_path(monkeypatch):
    model, view, writes, sends = model_fixture(monkeypatch)
    prompt = json.dumps(body())
    from edara.agent.proposal_delivery_admission import response_progress
    parsed = json.loads(prompt)
    parsed['response_delivery'] = response_progress(view, 'current:model:scientific_reviewer:3', parsed)
    final_prompt = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    context = model.context_factory(view, role=model.role, system='system', prompt=final_prompt,
        identity=model.transport.identity)
    model.context_factory = lambda *a, **kw: pytest.fail('Explicit capture must be used')
    kwargs = dict(system='system', prompt=prompt, _operation='current:model:scientific_reviewer:3',
        _captured=context, _proposal_max_tokens=16384)
    preview = model.preview_call(**kwargs)
    assert preview['operation_id'] == kwargs['_operation'] and preview['parameters']['max_tokens'] == 16384
    assert not hasattr(model, 'last_request_max_tokens') and model._ordinal == 0 and writes == sends == []
    with pytest.raises(CapturedSend):
        model.call(**kwargs)
    assert writes[0]['context'] == preview['context'] and model.last_request_max_tokens == 16384
