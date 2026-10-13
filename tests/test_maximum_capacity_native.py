"""Four native Proposal consumers share measured capacity and fake HTTP reservation."""
from copy import deepcopy
import json


def test_four_stages_use_maximum_first_request_and_exact_reservation(tmp_path, monkeypatch):
    import native_proposal_fixture as fixture
    import budget_fixture
    import test_response_recovery_native as recovery
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    from test_maximum_capacity_config import configuration_inputs
    from runtime_fixture import configuration
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.runtime_config import maximum_capacity_template, model_authorization
    from edara.agent.context_structured_encoding import WIRE_ENCODING
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA

    _, _, billing, _ = configuration_inputs()
    # Both capacity and priced campaign are explicit at initialization. No saved
    # fixture configuration, role grant or historical request is rewritten.
    monkeypatch.setattr(budget_fixture, '_policy', lambda **kwargs: deepcopy(billing))
    from edara.agent import resume_state, runtime
    bind = resume_state.ensure_implementation_binding
    def bind_fixture(store, *, sources, **kwargs):
        return bind(store, sources=dict(runtime.package_sources(), **sources), **kwargs)
    monkeypatch.setattr(resume_state, 'ensure_implementation_binding', bind_fixture)
    initialize = fixture.initialize_task
    def configured_initialize(store, root):
        original = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config = configuration('proposal-prefix')
        config.update(original)
        for role in config['roles'].values():
            role['parameters']['max_tokens'] = 4096
            role['limits'].update(request_input_token_bound=40000, request_output_token_bound=4096,
                model_context_window=131072, output_reserve=4096, safety_margin=2048)
        from test_maximum_capacity import maximum_profile
        profile = maximum_profile(config)
        for role in profile['roles'].values():
            role.update(max_output_tokens=262147, model_context_window=600013, safety_margin=511)
        config = maximum_capacity_template(profile, billing_policy=billing,
            campaign=original['campaign'], config=config)
        config['context_wire_encoding'] = WIRE_ENCODING
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(model_authorization(config))).as_dict()
        root['hard_budget'] = deepcopy(config['hard_budget'])
        initialize(store, root)
    monkeypatch.setattr(fixture, 'initialize_task', configured_initialize)
    monkeypatch.setattr(recovery, 'exercise_response_recovery', exercise_maximum_requests)
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, response_recovery=True)


def exercise_maximum_requests(store, loop, policy, transports, install, author, review, tmp_path, monkeypatch, *, tail=None):
    import native_proposal_fixture as fixture
    from test_agent_native_proposal import advance_to
    from edara.agent.call_journal import ModelCallJournal, REQUEST_SCHEMA_V4
    from edara.agent.campaign_budget import CampaignLedger
    from edara.agent.model_transport import JournalModelTransport
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.model_capacity import validate_capacity_decision, maximum_profile
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.proposal_response_protocol import DELIVERY_V3, STAGES
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.store_v2 import ObjectRef, digest
    from edara.agent.task_state import read_task_root
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, load_network_policy
    from evaluation.ai_idea_bench import build_submission

    advance_to(loop, policy, 'proposal.hypothesis.select')
    root = read_task_root(store.view())
    config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
    auth = read_model_authorization(store.view())
    models = [loop.registry.resolve('proposal.method.design').proposer.model,
              loop.registry.resolve('proposal.hypothesis.select').reviewer.model]
    context = NativeResearchContext(encoder=None, mode='lexical_baseline', chunk_spans=lambda text: [(0, len(text))])
    context.synchronize(store)
    previews, wires, prepared = [], [], []
    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False
    class Response:
        def __init__(self, value): self.value = json.dumps(value).encode()
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return self.value
    def forbidden(*args, **kwargs):
        raise AssertionError('Only the local fake HTTP boundary may be used.')
    monkeypatch.setattr('urllib.request.urlopen', forbidden)
    monkeypatch.setattr('urllib.request.build_opener', forbidden)
    # The prefix has synthetic Policy capsules; all four measured scientific
    # requests receive unchanged production source and delivery validation.
    def validate_target_requests(view, batch):
        from edara.agent.runtime_registration import VALIDATORS
        rows = [view.read_object(update.value) for update in batch.updates
                if update.collection == 'model_requests']
        targets = [row for row in rows if row['schema_version'] == REQUEST_SCHEMA_V4]
        if targets:
            for name in ('native_context', 'proposal_delivery_budget'):
                VALIDATORS[name](view, batch)
            prepared.extend(row['operation_id'] for row in targets)
    monkeypatch.setitem(store._validators, 'maximum_proposal_requests', validate_target_requests)
    try:
        with CampaignLedger(config['campaign'], scope_id=store.run_id) as ledger:
            LLMClient.configure_budget(ledger)
            def fake_open(request, endpoint_url, connection_trace=None):
                preview = previews[-1]
                wire = json.loads(request.data)
                wires.append(wire)
                decision = preview['capacity_decision']
                assert wire['messages'] == preview['context']['messages']
                assert wire['max_tokens'] == decision['max_tokens']
                import hashlib
                assert hashlib.sha256(request.data).hexdigest() == decision['wire_sha256']
                attempt = ledger.receipt()['attempts'][-1]
                assert attempt['status'] == 'reserved'
                assert attempt['input_token_upper_bound'] == decision['billing_input_token_upper_bound']
                assert attempt['output_token_limit'] == decision['billing_output_token_limit']
                assert attempt['reserved_cost_microusd'] == decision['reserved_cost_microusd']
                body = response_body(preview['prompt'])
                response = (author if body['operation'] in {'design_method', 'design_research_plan'} else review)(json.dumps(body))
                return Response(dict(model=preview['model_identity']['model_id'],
                    choices=[dict(finish_reason='stop', message=dict(content=json.dumps(response)))],
                    usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7)))
            for model in models:
                role = auth['roles'][model.role]
                client = LLMClient(role['base_url'], 'offline-fixture-key', role['identity']['model_id'],
                    max_retries=0, billing_mode=role['billing_mode'], api_key_env='EDARA_OFFLINE_TEST_KEY',
                    billing_prompt_token_upper_bound=role['request_input_token_bound'],
                    billing_completion_token_upper_bound=role['request_output_token_bound'],
                    network_policy=RawPolicy(**vars(load_network_policy({}))))
                monkeypatch.setattr(client, '_open_live', fake_open)
                model.transport = JournalModelTransport(ModelCallJournal(store), client=client,
                    identity=role['identity'], ledger=ledger)
                model.context_factory = context
                old_call = model.call
                def checked_call(*, _model=model, _call=old_call, **kwargs):
                    before = store.head(), _model._ordinal, deepcopy(ledger.receipt())
                    preview = _model.preview_call(**kwargs)
                    assert (store.head(), _model._ordinal, ledger.receipt()) == before
                    decision = validate_capacity_decision(preview['capacity_decision'])
                    capability = maximum_profile(store.view())['roles'][_model.role]
                    assert decision['max_tokens'] == capability['max_output_tokens'] == 262147
                    assert preview['parameters']['max_tokens'] == decision['max_tokens'] > 131072
                    assert decision['input_count'] == preview['context']['token_count']
                    assert preview['context']['token_limit'] == decision['capture_input_limit']
                    assert decision['input_limit'] + decision['max_tokens'] + capability['safety_margin'] == capability['model_context_window']
                    assert decision['messages_sha256'] == digest(preview['context']['messages'])
                    assert response_body(preview['prompt'])['response_delivery']['schema_version'] == DELIVERY_V3
                    assert decision['remaining']['cost_microusd'] <= 24000000
                    previews.append(deepcopy(preview))
                    result = _call(**kwargs)
                    call = _model.transport.journal.find_operation(preview['operation_id'])
                    saved = store.read_object(ObjectRef.parse(call['request_ref']))
                    assert saved['schema_version'] == REQUEST_SCHEMA_V4
                    assert saved['parameters'] == preview['parameters']
                    assert saved['capacity_decision'] == decision
                    assert store.read_object(ObjectRef.parse(saved['context_ref'])) == preview['context']
                    return result
                monkeypatch.setattr(model, 'call', checked_call)
            if tail is not None:
                return tail(store, loop, policy, models, previews, wires, prepared, ledger, monkeypatch)
            advance_to(loop, policy, 'proposal.design.review')
            loop.step(created_at=fixture.NOW, policy_model=policy)
            operations = [response_body(item['prompt'])['operation'] for item in previews]
            assert operations == list(STAGES)
            assert len(wires) == len(prepared) == 4
            assert all(row['status'] == 'completed' for row in ledger.receipt()['attempts'])
            submission = build_submission(store.view())
            assert submission['experiment_status'] == 'not_run'
            assert submission['review_status'] == 'open_issues'
    finally:
        context.close()
        LLMClient.clear_budget()


def install_saved_ports(loop):
    """Reinstall the same synthetic scientific ports on a preserved prefix."""
    from edara.agent.native_proposal_state import NativeEvidenceBindSkill
    from edara.agent.proposal_skills import ProposalDesignCapabilityPack
    from edara.agent import proposal_rubrics
    from test_condition_aware_runtime import CONFIG
    old = loop.registry.resolve('proposal.method.design')
    proposer, reviewer = old.proposer, loop.registry.resolve('proposal.design.review').reviewer
    for port in (proposer, reviewer):
        port.rubrics = proposal_rubrics.configuration()
        port.condition_aware_proposal = CONFIG
    for skill in [NativeEvidenceBindSkill(old.workspace, rubrics=proposal_rubrics.configuration()),
                  *ProposalDesignCapabilityPack(old.workspace, proposer, reviewer).skills()]:
        loop.registry._skills[skill.skill_spec['capability_id']] = skill


def saved_response_functions(transports):
    from test_response_fixed_native import downstream_responses
    from test_proposal_conditions import comparison_fields
    from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS
    author, downstream_review = downstream_responses(transports)
    def review(prompt):
        body = json.loads(prompt)
        if body['operation'] == 'compare_hypotheses':
            inputs = body['inputs']
            fields = comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
            return {key: value for key, value in fields.items() if key in COMPARISON_FIELDS}
        return downstream_review(prompt)
    return author, review
