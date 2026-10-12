"""New response representation preserves exact attempts; old contexts retain replay."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from edara.agent import output_context
from edara.agent.context_encoding import capsule_body
from edara.agent.proposal_response_protocol import VERSION, REQUEST_REPRESENTATION, STAGES
from edara.agent.research_context import request_token_upper_bound
from edara.agent.research_memory import MemoryQuery, MemoryResult, build_context_capsule, ContextBudgetExceeded
from edara.agent.store_v2 import StateRef, digest


def capture(prompt, limit, *, overflow=True):
    result = MemoryResult(MemoryQuery(StateRef('fixture', 1, 'a'*64), 'scientific_reviewer', 'scope', 'query'),
        'b'*64, (), 'lexical_baseline')
    return build_context_capsule(result, instructions='Return complete JSON.', model_identity={'model': 'fixture'},
        count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
        token_limit=limit, request_token_limit=limit, request_prompt=prompt, compact_request=True,
        capture_sources=True, wire_encoding='utf8-structured/v1', capture_overflow=overflow)


@pytest.mark.parametrize('operation', STAGES)
def test_full_and_correction_have_same_lossless_object_representation(operation):
    body = dict(operation=operation, response_contract={'schema_version': VERSION},
        request_representation=REQUEST_REPRESENTATION, inputs={'condition': 'exact condition; 未知' * 70})
    for correction in (None, {'previous_output': {'result': 'draft'}, 'errors': {'/field': 'missing'}}):
        request = dict(body, **({'output_correction': correction} if correction else {}))
        prompt = json.dumps(request, ensure_ascii=False)
        full = capture(prompt, 30000)
        assert capsule_body(full)['query'] == request
        with pytest.raises(ContextBudgetExceeded) as saved:
            capture(prompt, 500)
        snapshot = saved.value.management['snapshot']
        diagnostic = saved.value.management['capacity_diagnostic']
        assert snapshot['messages'] == full['messages']
        assert snapshot['token_count'] == full['token_count']
        assert diagnostic['input_limit'] == 500
        assert diagnostic['actual_input_count'] == full['token_count']
        assert diagnostic['messages_sha256'] == digest(full['messages'])
        assert diagnostic['representation'] == REQUEST_REPRESENTATION


@pytest.mark.parametrize('operation', STAGES)
def test_actual_output_branch_keeps_object_encoding_and_exact_failed_attempt(monkeypatch, operation):
    prompt = json.dumps(dict(operation=operation, response_contract={'schema_version': VERSION},
        request_representation=REQUEST_REPRESENTATION, inputs={'condition': 'exact condition; 未知'*70}))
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
    op = plan['operation_id'] + ':output:' + ref.sha256
    result = output_context.context_for(view, op)
    decoded = capsule_body(result)
    assert isinstance(decoded['query'], dict)
    restored = decoded['query']['original_request']['query']
    expected = json.loads(prompt)
    assert {k: v for k, v in restored.items() if k != 'response_attempt'} == expected
    assert restored['response_attempt']['kind'] == 'expand_output'
    assert decoded['query']['original_request']['sources'] == capsule_body(original)['sources']
    assert result['wire_encoding'] == original['wire_encoding']
    plan['budget']['input_limit'] = 500
    with pytest.raises(ContextBudgetExceeded) as saved:
        output_context.context_for(view, op)
    assert saved.value.management['snapshot']['messages'] == result['messages']
    assert saved.value.management['capacity_diagnostic']['input_limit'] == 500
