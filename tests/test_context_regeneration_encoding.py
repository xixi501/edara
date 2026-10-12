"""Lossless regeneration keeps the actual journal, authority and retry boundary."""
import base64
from copy import deepcopy
import json

import pytest

from edara.agent import context_regeneration_encoding as encoding
from edara.agent.context_encoding import capsule_body
from edara.agent.context_management import pending_plans, management_routes
from edara.agent.contracts import canonical_json_bytes
from edara.agent.research_context import request_token_upper_bound
from edara.agent.research_memory import MemoryQuery, MemoryResult, build_context_capsule, ContextBudgetExceeded
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, StateUpdate


def oversized_snapshot():
    query = MemoryQuery(StateRef('fixture', 1, 'a'*64), 'proposer', 'scope', 'context management')
    prompt = json.dumps(dict(original_request={'query': {'conditions': 'Exact condition; no causal claim. '*1600}},
                             output_instruction='Retain every field.'))
    return build_context_capsule(MemoryResult(query, 'b'*64, (), 'lexical_baseline'),
        instructions='Return complete JSON.', model_identity={'model':'fixture'},
        count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        token_limit=500000, request_token_limit=500000, request_prompt=prompt,
        compact_request=True, capture_sources=True)


def test_reencoding_preserves_full_query_string_and_all_canonical_bytes():
    snapshot = oversized_snapshot()
    before = deepcopy(snapshot)
    result = encoding.reencode(snapshot, state_ref=StateRef('fixture', 2, 'c'*64), input_limit=40000)
    assert snapshot == before
    assert isinstance(capsule_body(result)['query'], str)
    assert canonical_json_bytes(capsule_body(result)) == canonical_json_bytes(capsule_body(snapshot))
    assert result['messages'][0] == snapshot['messages'][0]
    assert result['token_count'] < 40000 < snapshot['token_count']
    changed = encoding.reencode(snapshot, state_ref=StateRef('fixture', 3, 'd'*64), input_limit=40000)
    assert {k:v for k,v in result.items() if k not in {'state_ref','capsule_sha256'}} == {
        k:v for k,v in changed.items() if k not in {'state_ref','capsule_sha256'}}


def test_reencoding_still_rejects_an_insufficient_frozen_window():
    with pytest.raises(ContextBudgetExceeded, match='frozen input bound'):
        encoding.reencode(oversized_snapshot(), state_ref=StateRef('fixture', 2, 'c'*64), input_limit=200)


@pytest.mark.parametrize('mechanical', [False, True])
def test_native_reencoding_resumes_same_invocation_without_replacing_saved_calls(tmp_path, monkeypatch, mechanical):
    import control_fixture as f
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    from edara.agent.research_contracts import build_research_scope
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.output_context import plans_for
    from edara.agent.output_feedback import feedbacks
    from edara.agent.research_memory import CAPSULE_V5_CODEC

    initialize = f.initialize_task
    def configure(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['context_wire_encoding'] = encoding.WIRE_ENCODING
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configure)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CAPSULE_V5_CODEC))))
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, ['{', json.dumps(SCOPE)])
        model = loop.model_ports[0]
        context = NativeResearchContext(encoder=None, mode='lexical_baseline', chunk_spans=lambda text:[(0,len(text))])
        model.context_factory = context
        context.synchronize(store)
        prompt = json.dumps(dict(conditions='Exact condition; do not infer causality. '*1600, values=[True,1,1.0,None]))
        def frame(topic):
            payload, receipt, usage = model.call(system='Frame the supplied topic. Return JSON.', prompt=prompt)
            return build_research_scope(topic=topic['topic'], intent=topic['intent'], **payload), receipt, usage
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = frame
        save = transport.journal.save_response
        def truncated(call_id, raw, *, usage):
            if transport.sends == 0:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_json_bytes(response)).decode()
                raw = canonical_json_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', truncated)
        try:
            loop.step(created_at=f.NOW, policy_model=policy)
            _, output_ref, output_plan = pending_plans(store.view())[0]
            assert output_plan['cause'] == 'output_truncated'
            original = deepcopy(store.view().get('model_calls', output_plan['call_id']))
            loop.step(created_at=f.NOW, policy_model=policy)  # Existing Policy output_compact.
            loop.step(created_at=f.NOW, policy_model=policy)  # Exact regeneration is oversized in old v3.
            _, ref, plan = pending_plans(store.view())[0]
            assert plan['cause'] == 'input_capacity' and plan['operation_id'].endswith(':output:'+output_ref.sha256)
            old_view = store.view()
            assert management_routes(old_view, ref, plan) == () and transport.sends == 1
            ensure_implementation_binding(store, sources={'agent/context_regeneration_encoding.py':'e'*64},
                skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)], created_at=f.NOW)
            assert management_routes(old_view, ref, plan) == ()
            assert management_routes(store.view(), ref, plan) == (encoding.CAPABILITY,)
            # A prepared regeneration request or stale invocation cannot gain a replacement.
            original_request = store.read_object(ObjectRef.parse(original['request_ref']))
            forged = store.put_object('model_request', dict(original_request, operation_id=plan['operation_id']))
            projected = store.view().preview_updates((StateUpdate('model_requests','not-dispatched',forged),))
            assert not encoding.available(projected, ref) and transport.sends == 1
            fixed_view = store.view()
            class StaleView:
                def __getattr__(self, name): return getattr(fixed_view, name)
                def get(self, collection, key):
                    return {} if collection == 'executions' else fixed_view.get(collection, key)
            assert not encoding.available(StaleView(), ref)
            policy_failures = []
            if mechanical:
                from test_agent_output_feedback import Transport, PARAMETERS
                from edara.agent.native_policy import NativePolicyModel
                from edara.agent.context_management import mechanical_action
                from edara.agent.context_reencoding_action import eligible, RULE
                from edara.agent.plan_state import read_plan
                action = dict(action_type='context_management', capability_id=encoding.CAPABILITY)
                assert mechanical_action(store.view(), plan, [action]) is None
                bad = json.dumps(dict(schema_version='edara.agent-skill-selection/v1',
                    capability_id='proposal.hypothesis.select', reason_code='invalid_suspended_skill',
                    material_ids=[], research_intent=None))
                policy_transport = Transport(store, f.POLICY_IDENTITY, [bad]*3)
                policy = NativePolicyModel(policy_transport, context_factory=f.context_factory, parameters=PARAMETERS)
                for _ in range(4):
                    loop.step(created_at=f.NOW, policy_model=policy)
                assert loop.status()['reason_code'] == 'policy_output_stagnation'
                policy_failures = deepcopy(feedbacks(store.view()))
                assert len(policy_failures) == 3 and policy_transport.sends == 3
                historical = store.view()
                ensure_implementation_binding(store, sources={'agent/context_regeneration_encoding.py':'e'*64,
                    'agent/context_reencoding_action.py':'f'*64},
                    skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)], created_at=f.NOW)
                assert mechanical_action(historical, plan, [action]) is None
                assert not eligible(store.view(), plan, [action, action])
                assert not eligible(store.view(), plan, [dict(action, capability_id='context.output_compact')])
                loop.resume(created_at=f.NOW, verify=False)
                prepared_turn = loop.kernel.prepare_turn(plan=read_plan(store.view()))
                assert prepared_turn.auto_rule_id == RULE
                assert prepared_turn.auto_action['capability_id'] == encoding.CAPABILITY
            loop.step(created_at=f.NOW, policy_model=policy)  # Zero-model representation resolution.
            row = store.view().get('context_resolutions', ref.sha256)
            assert row['schema_version'] == encoding.SCHEMA and transport.sends == 1
            assert not encoding.available(store.view(), ref)
            with pytest.raises(encoding.Unavailable): encoding.record(store.view(), ref)
            assert len(plans_for(store.view(), output_plan['operation_id'])) == 1
            assert store.view().get('model_calls', output_plan['call_id'])['response_ref'] == original['response_ref']
            transport.interrupt = True
            with pytest.raises(InterruptedError): loop.step(created_at=f.NOW, policy_model=policy)
            assert transport.sends == 2
            regenerated = transport.journal.find_operation(plan['operation_id'])
            request = store.read_object(ObjectRef.parse(regenerated['request_ref']))
            captured = store.read_object(ObjectRef.parse(request['context_ref']))
            assert encoding.validate_request(store.view(), request, captured)  # Received-call replay uses captured source.
            assert canonical_json_bytes(capsule_body(captured)) == canonical_json_bytes(capsule_body(plan['snapshot']))
            changed = deepcopy(captured); changed['messages'][0]['content'] += ' changed'
            with pytest.raises(StateStoreError): encoding.validate_request(store.view(), request, changed)
            transport.interrupt = False
            loop.pause(created_at=f.NOW); loop.resume(created_at=f.NOW, verify=False)
            loop.step(created_at=f.NOW, policy_model=policy)
            executions = read_skill_executions(store.view())
            assert len(executions) == 1 and executions[0]['skill_result']['status'] == 'completed'
            assert executions[0]['skill_invocation']['invocation_id'] == store.read_object(ObjectRef.parse(plan['prepared_ref']))['invocation']['invocation_id']
            assert transport.sends == 2 and feedbacks(store.view()) == policy_failures
            if mechanical:
                assert policy_transport.sends == 3
            from edara.agent.research_history import context_provenance
            report = next(item for item in context_provenance(store.view()) if item['plan_ref'] == ref.as_dict())
            assert report['results'][0]['call_id'] is None and report['calls'] == []
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()
