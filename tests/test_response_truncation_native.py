"""Exercise the native output plan and renderer with a real journaled fake HTTP reply."""
from copy import deepcopy
import json


def test_native_reasoning_only_truncation_reaches_rendered_preview_and_fake_send(tmp_path, monkeypatch):
    import native_proposal_fixture as f
    import test_response_recovery_native as recovery_fixture
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    from edara.agent.context_structured_encoding import WIRE_ENCODING
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA

    initialize = f.initialize_task
    def configure(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['context_wire_encoding'] = WIRE_ENCODING
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        authorization['roles']['scientific_reviewer']['request_input_token_bound'] = 96000
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(authorization)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', configure)
    monkeypatch.setattr(recovery_fixture, 'exercise_response_recovery', exercise_truncation)
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, response_recovery=True)


def exercise_truncation(store, loop, policy, transports, install, author, review, tmp_path, monkeypatch, *, saved_output=False):
    import native_proposal_fixture as f
    from test_agent_native_proposal import advance_to
    from test_proposal_conditions import comparison_fields
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.context_management import pending_plans
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.model_transport import JournalModelTransport, read_provider_delivery
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.proposal_response_protocol import DELIVERY_V2, classify_delivery
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.store_v2 import ObjectRef
    from edara.llm.client import LLMClient

    ensure_implementation_binding(store, sources={'agent/proposal_response_protocol.py': 'a'*64},
        skill_specs=[loop.registry._skills[key].skill_spec for key in sorted(loop.registry._skills)],
        created_at=f.NOW)
    advance_to(loop, policy, 'proposal.hypothesis.select')
    model = loop.registry.resolve('proposal.hypothesis.select').reviewer.model
    role = read_model_authorization(store.view())['roles']['scientific_reviewer']
    from edara.network_policy import NetworkPolicy, load_network_policy
    class RawResponsePolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False
    client = LLMClient(role['base_url'], 'offline-fixture-key', role['identity']['model_id'],
        max_retries=0, billing_mode=role['billing_mode'], api_key_env='EDARA_OFFLINE_TEST_KEY',
        billing_prompt_token_upper_bound=role['request_input_token_bound'],
        billing_completion_token_upper_bound=role['request_output_token_bound'],
        network_policy=RawResponsePolicy(**vars(load_network_policy({}))))
    model.transport = JournalModelTransport(ModelCallJournal(store), client=client,
        identity=role['identity'], ledger=None)
    model.parameters = dict(model.parameters, max_tokens=20)
    context = NativeResearchContext(encoder=None, mode='lexical_baseline',
        chunk_spans=lambda text: [(0, len(text))])
    context.synchronize(store)
    model.context_factory = context
    original_call = model.call
    previews, wires, validated_requests = [], [], []
    # The upstream fixture has legacy synthetic Policy contexts. Target comparison
    # requests use the unchanged production validators, including managed requests.
    def validate_target_request(view, batch):
        from edara.agent.runtime_registration import VALIDATORS
        requests = [view.read_object(update.value) for update in batch.updates
                    if update.collection == 'model_requests']
        target = [request for request in requests if request['model_identity'] == role['identity']]
        if target:
            for key in ('native_context', 'proposal_delivery_budget'):
                VALIDATORS[key](view, batch)
            validated_requests.extend(request['operation_id'] for request in target)
    monkeypatch.setitem(store._validators, 'native_comparison_requests', validate_target_request)
    def preview_and_call(**kwargs):
        before = store.head(), model._ordinal
        preview = model.preview_call(**kwargs)
        assert (store.head(), model._ordinal) == before
        previews.append(deepcopy(preview))
        return original_call(**kwargs)
    monkeypatch.setattr(model, 'call', preview_and_call)

    class Response:
        def __init__(self, value): self.value = json.dumps(value).encode()
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return self.value
    def fake_open(request, endpoint_url, connection_trace=None):
        wire = json.loads(request.data)
        wires.append(wire)
        assert wire['messages'] == previews[-1]['context']['messages']
        assert wire['max_tokens'] == previews[-1]['parameters']['max_tokens']
        if len(wires) == 1 and not saved_output:
            text, finish, tokens, reasoning = '', 'length', 20, 20
        else:
            assert len(wires) == (1 if saved_output else 2), 'No additional provider request is allowed in this fixture.'
            body = response_body(previews[-1]['prompt'])
            inputs = body['inputs']
            fields = comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
            text = json.dumps({key: value for key, value in fields.items() if key in COMPARISON_FIELDS})
            finish, tokens, reasoning = 'stop', 2, 0
        return Response(dict(model=role['identity']['model_id'],
            choices=[dict(finish_reason=finish, message=dict(content=text))],
            usage=dict(prompt_tokens=5, completion_tokens=tokens, total_tokens=5+tokens,
                       completion_tokens_details=dict(reasoning_tokens=reasoning))))
    monkeypatch.setattr(client, '_open_live', fake_open)
    def forbidden_network(*args, **kwargs):
        raise AssertionError('The native fixture must never open an external connection.')
    monkeypatch.setattr('urllib.request.urlopen', forbidden_network)
    monkeypatch.setattr('urllib.request.build_opener', forbidden_network)
    try:
        if not saved_output:
            loop.step(created_at=f.NOW, policy_model=policy)
            _, output_ref, plan = pending_plans(store.view())[0]
            assert plan['cause'] == 'output_truncated' and len(wires) == 1
        else:
            rows = [(ref, store.view().read_object(ref)) for _, ref in store.view().references('context_plans')]
            output_ref, plan = next((ref, row) for ref, row in rows if row['cause'] == 'output_truncated')
        original = deepcopy(store.view().get('model_calls', plan['call_id']))
        response_ref = ObjectRef.parse(original['response_ref'])
        failed_bytes = store.read_blob(response_ref)
        raw, _ = read_provider_delivery(failed_bytes, model_id=role['identity']['model_id'], usage=original['usage'])
        assert classify_delivery(raw) == dict(kind='reasoning_only_truncated', reasoning_tokens=20)
        assert original['usage']['output_tokens'] == 20
        if not saved_output:
            loop.step(created_at=f.NOW, policy_model=policy)  # Native Policy resolves the saved output plan.
        assert store.view().reference('context_resolutions', output_ref.sha256) is not None
        loop.step(created_at=f.NOW, policy_model=policy)  # Real :output: rendering, preview and fake HTTP send.
        assert len(wires) == (1 if saved_output else 2)
        assert len(validated_requests) == len(wires)
        regenerated = previews[-1]
        prior_request = store.read_object(ObjectRef.parse(original['request_ref']))
        assert regenerated['operation_id'].endswith(':output:' + output_ref.sha256)
        assert regenerated['parameters']['max_tokens'] > prior_request['parameters']['max_tokens']
        body = response_body(regenerated['prompt'])
        assert body['response_delivery']['schema_version'] == DELIVERY_V2
        assert body['response_attempt']['kind'] == 'expand_output'
        assert body['response_attempt']['source_call_id'] == plan['call_id']
        assert body['response_task']['task_id'] == 'full' and body['response_task']['attempt'] == 1
        assert store.read_blob(response_ref) == failed_bytes
        executed = [row for row in read_skill_executions(store.view())
                    if row['skill_invocation']['capability_id'] == 'proposal.hypothesis.select']
        assert len(executed) == 1 and executed[0]['skill_result']['status'] == 'completed'
        received = model.transport.journal.find_operation(regenerated['operation_id'])
        actual = store.read_object(ObjectRef.parse(received['request_ref']))
        captured = store.read_object(ObjectRef.parse(actual['context_ref']))
        assert actual['parameters'] == regenerated['parameters']
        assert captured == regenerated['context']
        assert json.loads(scientific_prompt(store.view(), actual)) == body
        # Saved consumption reuses the response; no new HTTP request or output mutation.
        model.transport.obtain(received['call_id'])
        assert len(wires) == (1 if saved_output else 2) and store.read_blob(response_ref) == failed_bytes
    finally:
        context.close()
        LLMClient.clear_budget()
