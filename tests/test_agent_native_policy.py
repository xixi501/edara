from __future__ import annotations

import json
import pytest
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_policy import NativePolicyModel, POLICY_PROMPT_BYTES
from edara.agent.research_memory import ResearchMemoryIndex, MemoryQuery, build_context_capsule
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task
from edara.agent.model_budget_state import read_model_authorization
from edara.llm.budget import LLMBudgetLedger, policy_sha256
from test_agent_task_state import create, payload
from test_agent_model_transport import IDENTITY, PARAMETERS, response_bytes, fake_http, transport, reopen
from test_agent_policy_adapter import _native_view
from budget_fixture import _policy, BASE_URL

def context_factory(view, *, role, system, prompt, identity, compact=False):
    index = ResearchMemoryIndex(view, role=role, research_scope="fixture", encoder=None, mode="lexical_baseline")
    try:
        result = index.query(MemoryQuery(view.state_ref, role, "fixture", prompt))
    finally:
        index.close()
    return build_context_capsule(result, instructions=system, model_identity=identity,
        count_tokens=lambda messages: sum(len(item["content"]) for item in messages),
        tokenizer_identity={"fixture": "character-count"},
        token_limit=read_model_authorization(view)['roles'][role]['request_input_token_bound'],
        **(dict(request_prompt=prompt, request_token_limit=20000,
                compact_request=True, capture_sources=True) if compact else {}))


def initialize_policy(store, *, capability=None, additional_capabilities=(), max_model_calls=1):
    root = payload(store, allow_models=True)
    root["config_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes({
        "control": {
            "schema_version": "edara.agent-control-config/v1",
            "target": "evidence-prefix",
            "limits": {
                "max_steps": 10,
                "max_executor_calls": 10,
                "max_network_requests": 10,
                "max_download_bytes": 1024,
            },
        }
    })).as_dict()
    root["policy_identity"] = IDENTITY
    root["prompt_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, POLICY_PROMPT_BYTES).as_dict()
    authorization = json.loads(store.read_blob(ObjectRef.parse(root["budget_capsule"])))
    limits = authorization["roles"].pop("proposer")
    limits.update(identity=IDENTITY, base_url=BASE_URL, billing_mode="priced",
                  max_input_tokens=20000 * max_model_calls, request_input_token_bound=20000, max_calls=max_model_calls)
    authorization.update(roles={"policy": limits}, billing_policy_sha256=policy_sha256(_policy()))
    root["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(authorization)).as_dict()
    root["hard_budget"].update(max_cost_microusd=_policy()["max_cost_microusd"], max_input_tokens=20000 * max_model_calls)
    root['hard_budget']['max_model_calls'] = max_model_calls
    if capability is not None:
        root["allowed_capabilities"] = sorted(["agent.plan.extend", capability, *additional_capabilities])
        root["permission_ceiling"].update(filesystem_read=True, filesystem_write=True)
    initialize_task(store, root)


def test_policy_input_pages_recover_saved_navigation_and_final_response(tmp_path, monkeypatch):
    from functools import partial
    from edara.agent.research_memory import CAPSULE_V4_CODEC, context_query
    from edara.agent.store_v2 import AgentStateStoreV2, digest
    from edara.agent.policy import POLICY_VIEW_V4_SCHEMA, validate_agent_policy_view_v3
    from test_agent_task_state import CODECS, VALIDATORS
    from edara.agent.policy_output_context import call_chain
    from edara.agent.policy_input_context import operation
    import random

    randomizer = random.Random(17)
    materials = []
    for i in range(12):
        binding = dict(dependencies=[f'node-{i}'], material_ids=[], query_index=i)
        materials.append(dict(material_id='m-' + digest(dict(capability='literature.search', **binding))[:16],
            capability_id='literature.search', binding=binding,
            description=''.join(randomizer.choices('abcdefghijklmnopqrstuvwxyz ', k=2400))))
    decision = dict(schema_version='edara.agent-policy-decision/v3', decision_type='pause',
        selected_action_id='action-pause', reason_code='fixture_pause', material_ids=[], research_intent=None)
    requests = []
    responses = iter([{'context_action': 'next_page'}, decision])
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'billing.json')
    from edara.agent.turn_state import TURN_CODECS
    codecs = (*CODECS, CAPSULE_V4_CODEC, *(codec for codec in TURN_CODECS if codec.kind == 'policy_view'))
    factory = partial(context_factory, compact=True)
    with AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=VALIDATORS,
            source_manifest={'fixture': 'Policy catalogue pagination'}) as store:
        initialize_policy(store, max_model_calls=4)
        fixed = validate_agent_policy_view_v3(_native_view() | dict(schema_version=POLICY_VIEW_V4_SCHEMA,
            source_state_ref=store.head().as_dict(), materials=materials))
        model = NativePolicyModel(transport(store, ledger), context_factory=factory, parameters=PARAMETERS)
        original_obtain = model.transport.obtain
        def obtain(identifier):
            raw = json.loads(response_bytes())
            raw['choices'][0]['message']['content'] = json.dumps(next(responses))
            fake_http(monkeypatch, json.dumps(raw).encode(), requests)
            result = original_obtain(identifier)
            if len(requests) == 2:
                raise InterruptedError('after final paginated decision received')
            return result
        monkeypatch.setattr(model.transport, 'obtain', obtain)
        with pytest.raises(InterruptedError):
            model.decide(fixed)
        assert len(requests) == 2
        assert len(json.loads(context_query(requests[0]))['policy_view']['materials']) < len(materials)
        assert json.loads(context_query(requests[1]))['catalogue_page']['page'] == 1
        saved = ModelCallJournal(store).find_operation(operation(fixed, 1, 0))
        cost = ledger.receipt()['totals']['charged_cost_microusd']
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=VALIDATORS, writable=True) as store:
        model = NativePolicyModel(transport(store, ledger), context_factory=factory, parameters=PARAMETERS)
        assert model.pending_view() == fixed
        assert model.decide(fixed)['selected_action_id'] == 'action-pause'
        assert model.last_call_id == saved['call_id']
        assert len(call_chain(store.view(), model.last_call_id, fixed)) == 2
        assert len(requests) == 2
        assert cost == ledger.receipt()['totals']['charged_cost_microusd']
        assert store.verify()['verdict'] == 'passed'


def test_paginated_policy_commits_through_real_loop_after_reopen(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import ContextBudgetExceeded, context_query
    from edara.agent.policy_input_context import pending_catalogues

    def paged_factory(view, **kwargs):
        body = json.loads(kwargs['prompt'])
        if body.get('policy_view', {}).get('materials') and 'catalogue_page' not in body:
            raise ContextBudgetExceeded('Force the catalogue management path.')
        return f.context_factory(view, **kwargs)

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        policy.context_factory = paged_factory
        save = policy.transport.journal.save_response
        def interrupt(call_id, raw, *, usage):
            result = save(call_id, raw, usage=usage)
            request = store.read_object(ObjectRef.parse(ModelCallJournal(store).record(call_id)['request_ref']))
            captured = store.read_object(ObjectRef.parse(request['context_ref']))
            assert 'catalogue_page' in json.loads(context_query(captured))
            raise InterruptedError('received page selection')
        monkeypatch.setattr(policy.transport.journal, 'save_response', interrupt)
        with pytest.raises(InterruptedError):
            loop.select_next(created_at=f.NOW, policy_model=policy)
        assert pending_catalogues(store.view())
    with f.open_store(tmp_path) as store:
        loop, policy, *_ = f.setup(store)
        policy.context_factory = paged_factory
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert turn is not None and policy.transport.sends == 0
        assert not pending_catalogues(store.view())
        assert all(ModelCallJournal(store).record(key)['phase'] == 'committed'
                   for key in policy.last_call_ids)
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize("compact", [False, True])
def test_native_policy_reuses_original_view_and_response_after_reopen(tmp_path, monkeypatch, valid, compact):
    from functools import partial
    from edara.agent.research_memory import context_query
    from edara.agent.exploration_design import native_policy_messages
    from edara.agent.research_memory import CAPSULE_V4_CODEC
    from edara.agent.store_v2 import AgentStateStoreV2
    from test_agent_task_state import CODECS, VALIDATORS
    factory = partial(context_factory, compact=compact)
    codecs = (*CODECS, CAPSULE_V4_CODEC)
    decision = {"schema_version": "edara.agent-policy-decision/v2", "decision_type": "pause",
                "selected_action_id": "action-pause" if valid else "invented-action",
                "reason_code": "fixture_pause", "add_nodes": [], "research_intent": None}
    raw = json.loads(response_bytes())
    raw["choices"][0]["message"]["content"] = json.dumps(decision)
    requests = []
    fake_http(monkeypatch, json.dumps(raw).encode(), requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    with AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=VALIDATORS,
            source_manifest={'fixture': 'native policy context recovery'}) as store:
        initialize_policy(store)
        view = _native_view() | {"source_state_ref": store.head().as_dict()}
        if compact:
            for action in view['legal_actions']:
                action['description'] = 'Keep all scientific constraints and counterevidence. ' * 120
            assert len(native_policy_messages(store.view(), view)[1]) > 20000
        model = NativePolicyModel(transport(store, ledger), context_factory=factory, parameters=PARAMETERS)
        if valid:
            assert model.decide(view) == decision
        else:
            from edara.errors import ArtifactValidationError
            with pytest.raises(ArtifactValidationError):
                model.decide(view)
        call_id = model.last_call_id
        assert ModelCallJournal(store).record(call_id)["phase"] == "received"
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=VALIDATORS, writable=True) as store:
        model = NativePolicyModel(transport(store, ledger), context_factory=factory, parameters=PARAMETERS)
        from edara.agent.policy import validate_agent_policy_view_v3

        assert model.pending_view() == validate_agent_policy_view_v3(view)
        if valid:
            assert model.decide(view) == decision
        else:
            from edara.errors import ArtifactValidationError
            with pytest.raises(ArtifactValidationError):
                model.decide(view)
        assert len(requests) == 1
        assert json.loads(context_query(requests[0]))['policy_view'] == validate_agent_policy_view_v3(view)
        if compact:
            assert sum(len(m['content']) for m in requests[0]['messages']) <= 20000
            assert json.loads(requests[0]['messages'][1]['content'])['format'] == 'edara.context-references/v1'
        with pytest.raises(StateStoreError, match="current fixed state"):
            model.decide(view | {"objective": "changed decision request"})
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize('parseable', [False, True])
def test_policy_truncation_recovers_received_complete_decision_without_resending(tmp_path, monkeypatch, parseable):
    import base64
    import control_fixture as f
    from test_agent_output_feedback import setup
    from edara.agent.output_feedback import feedbacks
    from edara.agent.turn_state import pending_turn
    from edara.agent.store_v2 import canonical_bytes

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        original_save = policy.transport.journal.save_response
        saved = []

        def interrupt_after_regeneration(call_id, raw, *, usage):
            if not saved:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                if not parseable:
                    response['choices'][0]['message']['content'] = '{'
                envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
                raw = canonical_bytes(envelope)
            result = original_save(call_id, raw, usage=usage)
            saved.append((call_id, raw))
            if len(saved) == 2:
                raise InterruptedError('after complete Policy response persisted')
            return result

        monkeypatch.setattr(policy.transport.journal, 'save_response', interrupt_after_regeneration)
        with pytest.raises(InterruptedError):
            loop.select_next(created_at=f.NOW, policy_model=policy)
        assert len(saved) == 2 and not feedbacks(store.view())
        assert pending_turn(store.view()) is None
        assert store.verify()['verdict'] == 'passed'

    with f.open_store(tmp_path) as store:
        loop, policy, *_ = setup(store)
        decision_view = policy.pending_view()
        assert decision_view is not None
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert turn is not None and policy.transport.sends == 0
        assert policy.last_call_ids == [key for key, _ in saved]
        assert not feedbacks(store.view())
        for key, raw in saved:
            call = store.view().get('model_calls', key)
            assert call['phase'] == 'committed'
            assert store.read_blob(ObjectRef.parse(call['response_ref'])) == raw
        assert ModelCallJournal(store).usage_summary()['known_total_tokens'] == 14
        assert store.verify()['verdict'] == 'passed'


def test_policy_repeated_truncation_is_management_blocked_without_output_feedback(tmp_path, monkeypatch):
    import base64
    import control_fixture as f
    from test_agent_output_feedback import setup
    from edara.agent.output_feedback import feedbacks
    from edara.agent.store_v2 import canonical_bytes

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        save = policy.transport.journal.save_response

        def truncated(call_id, raw, *, usage):
            envelope = json.loads(raw)
            response = json.loads(base64.b64decode(envelope['provider_response_base64']))
            response['choices'][0]['finish_reason'] = 'length'
            envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
            return save(call_id, canonical_bytes(envelope), usage=usage)

        monkeypatch.setattr(policy.transport.journal, 'save_response', truncated)
        status = loop.step(created_at=f.NOW, policy_model=policy)
        assert status['status'] == 'paused'
        assert store.view().get('run_control', 'current')['reason_code'] == 'context_management_blocked'
        assert policy.transport.sends == 4 and not feedbacks(store.view())
        assert all(store.read_object(ref)['phase'] == 'received'
                   for _, ref in store.view().references('model_calls'))
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('latest_state', ['verified', 'failed'])
def test_new_policy_view_uses_active_work_after_retired_anchor(tmp_path, monkeypatch, latest_state):
    from dataclasses import replace
    import control_fixture as f
    from edara.agent.native_loop import NativeResearchLoop, _policy_focus
    from edara.agent.plan_state import read_plan
    from types import SimpleNamespace

    retired = dict(node_id='retired', capability_id='literature.atom.plan', state='superseded')
    current = dict(node_id='current', capability_id='literature.atom.review', state=latest_state)
    invalid = dict(node_id='invalid', capability_id='literature.atom.review', state='invalidated')
    prepared = SimpleNamespace(plan_node=retired, materials=())
    executions = [dict(skill_invocation=dict(plan_node_id=key)) for key in ('retired','current','invalid')]
    assert _policy_focus(prepared, dict(nodes=[retired,current,invalid]), executions) == current
    assert prepared.plan_node == retired

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        active = read_plan(store.view())['nodes'][0]
        kernel = loop.kernel
        original_prepare = kernel.prepare_turn
        def prepare(**kwargs):
            result = original_prepare(**kwargs)
            assert result.materials is not None
            return replace(result, plan_node=retired)
        monkeypatch.setattr(kernel, 'prepare_turn', prepare)
        monkeypatch.setattr(NativeResearchLoop, 'kernel', property(lambda self: kernel))
        original_decide = policy.decide
        observed = []
        def decide(view):
            observed.append(view)
            assert view['plan_node'] == {key:active[key] for key in ('node_id','capability_id','state')}
            return original_decide(view)
        monkeypatch.setattr(policy, 'decide', decide)
        assert loop.select_next(created_at=f.NOW, policy_model=policy) is not None
        assert len(observed) == 1
        assert store.verify()['verdict'] == 'passed'
