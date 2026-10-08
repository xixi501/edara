from __future__ import annotations

import hashlib
import json
import pytest
from edara.errors import ArtifactValidationError

from edara.agent.api_analysis import CODECS as ANALYSIS_CODECS, PLAN_SCHEMA as ANALYSIS_PLAN_SCHEMA
from edara.agent.execution_state import EXECUTION_CODECS
from edara.agent.native_proposal_state import PROPOSAL_CODECS
from edara.agent.plan_state import PLAN_CODECS, validate_plan_transition
from edara.agent.proposal_contracts import (
    build_complete_experiment_plan,
    compile_complete_execution_card,
)
from edara.agent.research_evidence_skills import build_research_topic_input
from edara.agent.research_workspace_v2 import RESEARCH_CODECS, ResearchWorkspaceV2
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate
from edara.agent.subject_api import (LLMSubjectModelPort,
    SUBJECT_CATALOG_SCHEMA, SUBJECT_RUNTIME_SCHEMA, SubjectCallFailure,
    SUBJECT_CODECS, SubjectCallResult, validate_subject_call_transition,
    SubjectModelCatalog, state_ref_is_ancestor,
    extend_subject_api_ledger, subject_api_ports, validate_subject_catalog,
    validate_subject_runtime_config, build_collection_request)
from edara.agent.subject_api_skills import SubjectAPIBatchExperimentSkill


def _store(path):
    return AgentStateStoreV2.create(
        path,
        codecs=tuple({(codec.kind, codec.schema): codec for codec in (
            *RESEARCH_CODECS, *EXECUTION_CODECS,
            *PLAN_CODECS, *PROPOSAL_CODECS, *SUBJECT_CODECS, *ANALYSIS_CODECS)}.values()),
        validators={"fixture": lambda _view, _batch: None, "plan": validate_plan_transition,
                    "subject_call": validate_subject_call_transition},
        source_manifest={"fixture": "subject-api"},
    )


class FakeLLMResponse:
    content = '{"answer":"live"}'
    prompt_tokens = 4
    completion_tokens = 3
    audit_attempts = ({"charged_cost_microusd": 7},)
    elapsed_sec = 0.2


class FakeLLMClient:
    def chat(self, messages, **kwargs):
        assert messages and kwargs['max_tokens'] == 32
        kwargs['response_observer'](b'{"choices":[{"message":{"content":"live"}}]}', None)
        return FakeLLMResponse()


def test_subject_request_source_can_be_a_verified_parent_state(tmp_path):
    text = "Run a bounded model-under-test experiment."
    topic = build_research_topic_input(
        topic="Model experiment", intent="Observe a response",
        source_id="subject-parent-fixture", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        parent = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        child = store.commit(parent, CommitBatch((StateUpdate("inputs", "marker", topic_ref),)))
        assert state_ref_is_ancestor(store, parent.as_dict(), child.as_dict())
        assert not state_ref_is_ancestor(store, child.as_dict(), parent.as_dict())


def test_openai_compatible_subject_adapter_returns_raw_bytes_and_usage():
    port = LLMSubjectModelPort(FakeLLMClient(), identity={
        'adapter_id': 'openai-compatible-subject-v1',
        'model_id': 'subject-model',
        'provider_endpoint_id': 'fixture',
    })
    reply = port.invoke(
        request_id='subject-request-fixture', model='subject-model',
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0, 'max_tokens': 32, 'json_mode': True, 'request_options': {}},
    )
    assert reply.provider_raw == b'{"choices":[{"message":{"content":"live"}}]}'
    assert reply.model_content == '{"answer":"live"}'
    assert reply.usage == {'input_tokens': 4, 'output_tokens': 3, 'cost_microusd': 7, 'model_calls': 1}
    assert reply.receipt['status'] == 'completed'


def _subject_runtime_config():
    from edara.llm.budget import POLICY_SCHEMA_VERSION
    return {
        'schema_version': SUBJECT_RUNTIME_SCHEMA,
        'identity': {'adapter_id': 'openai-compatible-subject-v1',
                     'model_id': 'subject-model', 'provider_endpoint_id': 'fixture'},
        'base_url': 'https://subject.example.test/v1',
        'api_key_env': 'AUTODL_API_KEY',
        'ledger_path': 'D:/E-DARA-local/subject-ledger.json',
        'billing_policy': {
            'schema_version': POLICY_SCHEMA_VERSION, 'currency': 'USD',
            'max_calls': 20, 'max_cost_microusd': 1000000, 'max_total_tokens': 100000,
            'pricing': [{
                'base_url': 'https://subject.example.test/v1', 'model': 'subject-model',
                'response_model_aliases': ['subject-model'],
                'input_microusd_per_million_tokens': 1000000,
                'output_microusd_per_million_tokens': 2000000,
                'source_checked_on': '2026-09-15',
                'source_url': 'https://pricing.example.test',
            }],
        },
        'limits': {'request_input_token_bound': 4096, 'request_output_token_bound': 1024},
        'parameters': {'max_tokens': 512, 'temperature': 0,
                       'json_mode': True, 'request_options': {}, 'response_format_json': True},
    }


def test_subject_runtime_config_is_explicit_and_bounded():
    setting = _subject_runtime_config()
    assert validate_subject_runtime_config(setting)['identity']['model_id'] == 'subject-model'
    invalid = dict(setting, base_url='https://user:secret@subject.example.test/v1')
    with pytest.raises(Exception, match='credential-free'):
        validate_subject_runtime_config(invalid)


def test_extend_subject_api_ledger_preserves_old_receipt(tmp_path):
    from edara.llm.budget import LLMBudgetLedger

    setting = _subject_runtime_config()
    ledger_path = tmp_path / 'subject-ledger.json'
    LLMBudgetLedger(setting['billing_policy'], ledger_path)
    before = ledger_path.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    amendment = extend_subject_api_ledger(
        ledger_path,
        max_calls=500,
        max_cost_microusd=35_000_000,
        max_total_tokens=10_000_000,
        expected_receipt_sha256=digest,
        reason='test budget increase',
    )
    updated = json.loads(ledger_path.read_bytes())
    assert updated['policy']['max_cost_microusd'] == 35_000_000
    assert updated['policy']['max_calls'] == 500
    assert updated['policy']['max_total_tokens'] == 10_000_000
    assert amendment['previous_receipt_sha256'] == digest
    assert (
        tmp_path / 'subject-api-amendments' / (digest + '.receipt.json')
    ).read_bytes() == before
    with pytest.raises(Exception, match='changed before amendment'):
        extend_subject_api_ledger(
            ledger_path,
            max_calls=500,
            max_cost_microusd=35_000_000,
            max_total_tokens=10_000_000,
            expected_receipt_sha256=digest,
            reason='stale request',
        )


def test_subject_ledger_reload_accepts_only_monotonic_extension(tmp_path):
    from edara.llm.budget import LLMBudgetError, LLMBudgetLedger, policy_sha256

    setting = _subject_runtime_config()
    ledger_path = tmp_path / 'subject-ledger.json'
    LLMBudgetLedger(setting['billing_policy'], ledger_path)
    digest = hashlib.sha256(ledger_path.read_bytes()).hexdigest()
    extend_subject_api_ledger(
        ledger_path,
        max_calls=500,
        max_cost_microusd=35_000_000,
        max_total_tokens=10_000_000,
        expected_receipt_sha256=digest,
        reason='test monotonic reload',
    )
    reloaded = LLMBudgetLedger(
        setting['billing_policy'],
        ledger_path,
        allow_monotonic_extension=True,
    )
    assert reloaded.policy_digest == policy_sha256(
        json.loads(ledger_path.read_bytes())['policy']
    )
    with pytest.raises(LLMBudgetError, match='policy has drifted'):
        LLMBudgetLedger(setting['billing_policy'], ledger_path)


def test_runtime_config_accepts_optional_subject_budget_without_changing_research_budget():
    from edara.agent.runtime_config import template, validate_config
    config = template('evidence-prefix')
    config['network']['mode'] = 'offline'
    config['subject_api'] = {'schema_version': SUBJECT_CATALOG_SCHEMA,
                             'ports': {'subject': _subject_runtime_config()}}
    checked = validate_config(config)
    assert checked['subject_api']['ports']['subject']['ledger_path'].startswith('D:')
    assert checked['billing_policy'] is None
    config['subject_api'] = _subject_runtime_config()
    with pytest.raises(ArtifactValidationError, match='catalog fields differ'):
        validate_config(config)


def test_named_subject_catalog_requires_independent_ledgers_and_dispatches_port():
    first = _subject_runtime_config()
    second = _subject_runtime_config()
    second = dict(
        second,
        identity={
            'adapter_id': 'openai-compatible-subject-v1',
            'model_id': 'second-subject-model',
            'provider_endpoint_id': 'fixture-2',
        },
        ledger_path='D:/E-DARA-local/subject-ledger-2.json',
    )
    catalog = validate_subject_catalog({
        'schema_version': SUBJECT_CATALOG_SCHEMA,
        'ports': {'first': first, 'second': second},
    })
    assert [name for name, _ in subject_api_ports(catalog)] == ['first', 'second']
    duplicate = {
        'schema_version': SUBJECT_CATALOG_SCHEMA,
        'ports': {'first': first, 'second': dict(second, ledger_path=first['ledger_path'])},
    }
    with pytest.raises(Exception, match='independent ledgers'):
        validate_subject_catalog(duplicate)

    calls = []

    class Port:
        def __init__(self, model):
            self.identity = {
                'adapter_id': 'fixture',
                'model_id': model,
                'provider_endpoint_id': 'fixture',
            }

        def invoke(self, **kwargs):
            calls.append(kwargs)
            return SubjectCallResult(b'{}', '{}', {'input_tokens': 1, 'output_tokens': 1,
                           'cost_microusd': 0, 'model_calls': 1}, {'status': 'completed'})

    dispatcher = SubjectModelCatalog({
        'first': Port('first-subject-model'),
        'second': Port('second-subject-model'),
    })
    result = dispatcher.invoke(
        request_id='subject-request-fixture',
        port_name='second',
        model='second-subject-model',
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0},
    )
    assert result.provider_raw == b'{}'
    assert result.usage['model_calls'] == 1 and result.receipt['status'] == 'completed'
    assert calls[0]['model'] == 'second-subject-model'


def _collection_plan(**changes):
    from proposal_fixture import _complete_experiment_payload
    return {
        'schema_version': 'edara.subject-api-experiment/v1',
        'protocol': 'independent', 'rounds': 1, 'shared_initial_judgments': False,
        'prompt_template': 'Return a calibrated risk score.',
        'materials': ['Each case describes a bounded non-gambling risk.'],
        'items': [{'item_id': 'first', 'prompt': 'Estimate this risk.',
                   'ground_truth': {'risk_score': 0.123456789}}],
        'conditions': [{'condition_id': 'baseline', 'instruction': 'Judge independently.'}],
        'agents': [{'agent_id': 'analyst', 'port': 'subject-a', 'role_prompt': 'Estimate risk.'},
                   {'agent_id': 'critic', 'port': 'subject-a', 'role_prompt': 'Check the risk.'}],
        'random_parameters': {'temperature': 0, 'max_tokens': 128,
                              'json_mode': True, 'request_options': {}},
        'repetitions': 1, 'metrics': ['risk_score'],
        'stop_conditions': _complete_experiment_payload()['stop_conditions'],
        **changes,
    }


def test_subject_parameter_change_creates_new_request_identity():
    plan = _collection_plan()
    source_state_ref = {
        'schema_version': 'edara.agent-state-ref/v2',
        'run_id': 'run-subject-parameter-version',
        'sequence': 0,
        'sha256': 'a' * 64,
    }
    fields = dict(
        source_state_ref=source_state_ref,
        execution_card_sha256='b' * 64,
        item_id='first', condition_id='baseline', replicate=0, agent_id='analyst', round=0,
        port='subject-a',
        model_identity={'adapter_id': 'fixture', 'model_id': 'subject-a', 'provider_endpoint_id': 'offline'},
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0, 'max_tokens': plan['random_parameters']['max_tokens'],
                    'json_mode': True, 'request_options': {}},
    )
    original = build_collection_request(**fields)
    revised = build_collection_request(**{
        **fields,
        # A changed experimental condition must produce a new execution-card
        # identity; a transport-capacity change alone is not a new experiment.
        'execution_card_sha256': 'c' * 64,
        'condition_id': 'revised',
    })
    assert original['request_id'] != revised['request_id']


def test_execution_card_change_creates_new_collection_and_cannot_reuse_old_result(tmp_path):
    from copy import deepcopy
    from edara.agent.subject_api_skills import subject_execution_usage
    from edara.agent.store_v2 import StateStoreError

    port = CollectionPort()
    with _store(tmp_path) as store:
        first_workspace, first_skill, first_call = _collection_fixture(
            store, _collection_plan(), port
        )
        first_result = first_skill.execute(first_call)
        first_collection = first_workspace.read_json(
            first_result['outputs']['collection_sha256']
        )
        first_snapshot = deepcopy(first_collection)
        first_requests = {
            row['request_sha256'] for row in first_collection['responses']
        }

        changed_plan = _collection_plan(
            conditions=[{
                'condition_id': 'baseline',
                'instruction': 'Judge after the experimental condition changed.',
            }]
        )
        second_workspace, second_skill, second_call = _collection_fixture(
            store, changed_plan, port
        )
        second_result = second_skill.execute(second_call)
        second_collection = second_workspace.read_json(
            second_result['outputs']['collection_sha256']
        )
        second_requests = {
            row['request_sha256'] for row in second_collection['responses']
        }

        assert (first_call['inputs']['execution_card_sha256']
                != second_call['inputs']['execution_card_sha256'])
        assert first_collection['collection_id'] != second_collection['collection_id']
        assert first_requests.isdisjoint(second_requests)
        assert len(first_requests) == len(second_requests) == 2
        assert len(port.calls) == 4
        assert first_workspace.read_json(
            first_result['outputs']['collection_sha256']
        ) == first_snapshot

        with pytest.raises(StateStoreError, match='execution inputs'):
            subject_execution_usage(store.view(), second_call, first_collection,
                execution_card=second_workspace.read_json(second_call['inputs']['execution_card_sha256']))
        store.verify()


class CollectionPort:
    identity = {'adapter_id': 'fixture', 'model_id': 'subject-a',
                'provider_endpoint_id': 'offline'}
    raw = json.dumps({'model': 'subject-a', 'choices': [
        {'message': {'content': '{"risk_score": 0.25}'}}],
        'usage': {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}}).encode()

    def __init__(self, interrupt_call=None, after_capture=False, failure_call=None):
        self.calls = []
        self.interrupt_call = interrupt_call
        self.after_capture = after_capture
        self.failure_call = failure_call
        self.recovered = []

    def identity_for(self, port):
        assert port == 'subject-a'
        return dict(self.identity)

    def invoke(self, *, response_observer, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == self.failure_call:
            raise SubjectCallFailure('provider timeout', status='uncertain', usage={},
                                     receipt={'status': 'uncertain'})
        if len(self.calls) == self.interrupt_call and not self.after_capture:
            raise KeyboardInterrupt('simulated process interruption')
        response_observer(self.raw, None)
        if len(self.calls) == self.interrupt_call:
            raise KeyboardInterrupt('interruption after durable capture')
        return SubjectCallResult(self.raw, '{"risk_score": 0.25}', {
            'input_tokens': 3, 'output_tokens': 2, 'cost_microusd': 1, 'model_calls': 1,
        }, {'status': 'completed'})

    def recover(self, **kwargs):
        self.recovered.append(kwargs)
        return SubjectCallResult(kwargs['provider_raw'], '{"risk_score": 0.25}', {
            'input_tokens': 3, 'output_tokens': 2, 'cost_microusd': 1, 'model_calls': 1,
        }, {'status': 'completed'})


def _collection_fixture(store, plan, port, *, analysis_plan=None):
    from proposal_fixture import _complete_experiment_payload

    if analysis_plan is None:
        analysis_plan = {
            'schema_version': ANALYSIS_PLAN_SCHEMA,
            'oracle_registry_id': 'mean-judgment-v1',
            'question': 'How large is the mean judgment?',
            'unit_of_analysis': 'One independent participant response.',
            'metrics': 'Mean numeric model judgment.',
            'comparisons': 'Compare mean against frozen reference 0.5.',
            'uncertainty': 'Descriptive fixture only.',
            'missing_data_rule': 'Missing response makes mean unavailable.',
            'critical_quantities': [{
                'key': 'mean', 'definition': 'Arithmetic mean of observed judgments.',
                'unit': 'fraction', 'absolute_tolerance': 1e-12, 'relative_tolerance': 1e-12,
            }],
            'external_validation_cases': [{
                'name': 'two fixed observations',
                'observations': [{'model_content': '{"judgment": 0.2}'},
                                 {'model_content': '{"judgment": 0.8}'}],
                'expected': {'schema_version': 'edara.api-analysis-result/v1',
                             'quantities': [{'key': 'mean', 'value': 0.5, 'unit': 'fraction',
                                             'n': 2, 'missing_reason': None}],
                             'limitations': []},
            }],
        }
    topic = build_research_topic_input(
        topic='Subject experiment', intent='Observe judgments', source_id='collection-fixture',
        source_sha256=hashlib.sha256(b'bounded observation').hexdigest(),
        source_text='bounded observation')
    topic_ref = store.put_object('research_artifact', topic)
    head = store.commit(store.head(), CommitBatch((StateUpdate('inputs', 'topic', topic_ref),)))
    workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])
    fields = dict(_complete_experiment_payload())
    fields.update(repetitions=plan['repetitions'], metrics=plan['metrics'],
        measurements=[{'metric': 'risk_score', 'definition': 'Observed judgment.',
                       'inputs': ['raw subject responses'], 'aggregation': 'Offline reviewed analysis.',
                       'interpretation': 'Pending independent evaluation.'}],
        execution_target='subject_api', subject_api=plan, analysis_plan=analysis_plan)
    card = compile_complete_execution_card(candidate_sha256='a' * 64, method_sha256='b' * 64,
        evidence_view_sha256='c' * 64, experiment_plan=build_complete_experiment_plan(
            candidate_sha256='a' * 64, method_sha256='b' * 64, **fields))
    card_ref = workspace.write_json(card)
    skill = SubjectAPIBatchExperimentSkill(workspace, port)
    call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=head.as_dict(),
        plan_node_id='subject-collection', granted_permissions=skill.skill_spec['required_permissions'],
        inputs={'execution_card_sha256': card_ref['sha256']}, created_at='2026-09-15T00:00:00Z')
    return workspace, skill, call


def test_collection_preserves_provider_bytes_content_and_all_sample_dimensions(tmp_path):
    plan = _collection_plan(repetitions=2, items=[
        {'item_id': 'first', 'prompt': 'First risk.', 'ground_truth': 0.123456789},
        {'item_id': 'second', 'prompt': 'Second risk.', 'ground_truth': 0.987654321}])
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, plan, port)
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        assert collection['status'] == 'complete'
        assert result['outputs']['execution_card_sha256'] == call['inputs']['execution_card_sha256']
        card = workspace.read_json(result['outputs']['execution_card_sha256'])
        assert workspace.read_json(result['outputs']['analysis_plan_sha256']) == card['analysis_plan']
        assert 'measurements' not in collection
        assert len(collection['responses']) == len(port.calls) == 8
        assert len({row['request_id'] for row in port.calls}) == 8
        assert collection['usage']['model_calls'] == 8
        coverage = workspace.read_json(collection['coverage_sha256'])
        assert coverage['expected_count'] == coverage['observed_count'] == 8
        assert coverage['complete']
        for row in collection['responses']:
            assert workspace.read_bytes(row['provider_raw_sha256'], suffix='experiment') == port.raw
            assert workspace.read_bytes(row['model_content_sha256'], suffix='experiment') == b'{"risk_score": 0.25}'
        for sent in port.calls:
            prompt = json.loads(sent['messages'][1]['content'])
            assert prompt['transcript'] == []
            assert 'ground_truth' not in sent['messages'][1]['content']
            assert '0.123456789' not in sent['messages'][1]['content']
        repeated = skill.execute(call)
        assert repeated['outputs'] == result['outputs']
        assert repeated['usage'] == result['usage']
        assert len(port.calls) == 8
        from edara.agent.subject_api import validate_subject_collection
        from edara.agent.skill_contracts import canonical_sha256
        body = {key: value for key, value in collection.items() if key != 'collection_id'}
        body['responses'] = body['responses'][:-1]
        forged = dict(body, collection_id='subject-collection-' + canonical_sha256(body))
        with pytest.raises(Exception, match='status differs from its sample coverage'):
            validate_subject_collection(forged)
        body['status'] = 'incomplete'
        forged = dict(body, collection_id='subject-collection-' + canonical_sha256(body))
        with pytest.raises(Exception, match='coverage report differs from its samples'):
            validate_subject_collection(forged)
        store.verify()


@pytest.mark.parametrize('protocol, lengths', [
    ('synchronous', [0, 0, 2, 2]),
    ('sequential', [0, 1, 2, 3]),
])
def test_collection_protocol_controls_exact_transcript_visibility(tmp_path, protocol, lengths):
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(
            store, _collection_plan(protocol=protocol, rounds=2), port)
        result = skill.execute(call)
        assert workspace.read_json(result['outputs']['collection_sha256'])['status'] == 'complete'
        prompts = [json.loads(row['messages'][1]['content']) for row in port.calls]
        assert [len(row['transcript']) for row in prompts] == lengths
        assert prompts[2]['transcript'][0]['response'] == '{"risk_score": 0.25}'
        assert '"choices"' not in prompts[2]['transcript'][0]['response']
        if protocol == 'synchronous':
            assert prompts[2]['transcript'] == prompts[3]['transcript']


def test_shared_initial_judgments_reuse_calls_across_conditions_but_not_replicates(tmp_path):
    conditions = [
        {'condition_id': 'baseline', 'instruction': 'Judge.', 'protocol': 'independent', 'rounds': 1},
        {'condition_id': 'sync', 'instruction': 'Discuss.', 'protocol': 'synchronous', 'rounds': 2},
        {'condition_id': 'sequence', 'instruction': 'Discuss.', 'protocol': 'sequential', 'rounds': 2},
    ]
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store,
            _collection_plan(conditions=conditions, shared_initial_judgments=True, repetitions=2), port)
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        assert len(collection['responses']) == 20
        assert len(port.calls) == collection['usage']['model_calls'] == 12
        for replicate in range(2):
            for agent in ('analyst', 'critic'):
                initial = [row for row in collection['responses'] if row['round'] == 0
                           and row['replicate'] == replicate and row['agent_id'] == agent]
                assert len(initial) == 3
                assert len({row['request_sha256'] for row in initial}) == 1
                assert len({row['response_sha256'] for row in initial}) == 1
        shared = [json.loads(row['messages'][1]['content']) for row in port.calls
                  if json.loads(row['messages'][1]['content'])['round'] == 0]
        assert len(shared) == 4
        assert all(row['condition'] is None and row['transcript'] == [] for row in shared)


def test_resume_reuses_completed_call_and_does_not_resend_uncertain_delivery(tmp_path):
    port = CollectionPort(interrupt_call=2)
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store,
            _collection_plan(protocol='sequential', rounds=2), port)
        with pytest.raises(KeyboardInterrupt):
            skill.execute(call)
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        assert [row['status'] for row in collection['responses']] == [
            'completed', 'uncertain', 'blocked', 'blocked']
        assert collection['status'] == 'incomplete'
        assert collection['usage']['unknown_usage_calls'] == 1
        assert len(port.calls) == 2
        assert result['usage']['network_requests'] == result['usage']['model_calls'] == 2
        assert result['usage']['cost_microusd'] == 1
        store.verify()


def test_resume_decodes_captured_response_without_network_after_store_reopen(tmp_path):
    port = CollectionPort(interrupt_call=1, after_capture=True)
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(), port)
        with pytest.raises(KeyboardInterrupt):
            skill.execute(call)
        topic_ref = store.view().reference('inputs', 'topic')
    with AgentStateStoreV2.open(tmp_path, writable=True,
            codecs=tuple({(codec.kind, codec.schema): codec for codec in (
                *RESEARCH_CODECS, *EXECUTION_CODECS,
                *PLAN_CODECS, *PROPOSAL_CODECS, *SUBJECT_CODECS, *ANALYSIS_CODECS)}.values()),
            validators={'fixture': lambda _view, _batch: None, 'plan': validate_plan_transition,
                        'subject_call': validate_subject_call_transition}) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])
        skill = SubjectAPIBatchExperimentSkill(workspace, port)
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        assert collection['status'] == 'complete'
        assert len(port.calls) == 2 and len(port.recovered) == 1
        assert result['usage']['network_requests'] == result['usage']['model_calls'] == 2
        assert result['usage']['cost_microusd'] == 2
        store.verify()


@pytest.mark.parametrize('protocol, statuses, calls', [
    ('synchronous', ['uncertain', 'completed', 'blocked', 'blocked'], 2),
    ('sequential', ['uncertain', 'blocked', 'blocked', 'blocked'], 1),
])
def test_uncertainty_blocks_only_dependent_observations(tmp_path, protocol, statuses, calls):
    port = CollectionPort(failure_call=1)
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store,
            _collection_plan(protocol=protocol, rounds=2), port)
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        assert [row['status'] for row in collection['responses']] == statuses
        assert len(port.calls) == calls
        assert collection['status'] == 'incomplete'


def test_subject_port_does_not_hide_durable_capture_failure():
    port = LLMSubjectModelPort(FakeLLMClient(), identity={
        'adapter_id': 'fixture', 'model_id': 'subject-model', 'provider_endpoint_id': 'offline'})
    def fail_capture(_raw, _attempt):
        raise RuntimeError('disk failed')
    with pytest.raises(RuntimeError, match='disk failed'):
        port.invoke(request_id='test', model='subject-model',
            messages=[{'role': 'user', 'content': 'observe'}], parameters={'max_tokens': 32},
            response_observer=fail_capture)


def test_captured_subject_response_reconciles_original_budget_reservation_once(tmp_path):
    from edara.llm.budget import LLMBudgetLedger

    setting = _subject_runtime_config()
    ledger_path = tmp_path / 'subject-budget.json'
    ledger = LLMBudgetLedger(setting['billing_policy'], ledger_path)
    reservation = ledger.reserve(base_url=setting['base_url'], model='subject-model',
        input_token_upper_bound=64, output_token_limit=32)
    attempt = ledger.attempt_record(reservation)
    reopened = LLMBudgetLedger(setting['billing_policy'], ledger_path)
    assert reopened.attempt_record(reservation)['status'] == 'billing_uncertain'
    port = LLMSubjectModelPort(None, identity=setting['identity'], ledger=reopened)
    raw = json.dumps({'model': 'subject-model', 'choices': [
        {'message': {'content': '{"risk_score":0.25}'}}],
        'usage': {'prompt_tokens': 4, 'completion_tokens': 3, 'total_tokens': 7}}).encode()
    first = port.recover(request_id='subject-request-fixture', provider_raw=raw,
                         attempt=attempt, parameters={})
    before = ledger_path.read_bytes()
    second = port.recover(request_id='subject-request-fixture', provider_raw=raw,
                          attempt=attempt, parameters={})
    assert first == second
    assert first.model_content == '{"risk_score":0.25}'
    assert first.usage == {'input_tokens': 4, 'output_tokens': 3,
                           'cost_microusd': 10, 'model_calls': 1}
    assert ledger_path.read_bytes() == before
    receipt = json.loads(before)
    assert len(receipt['attempts']) == 1
    assert receipt['attempts'][0]['reservation_id'] == reservation.reservation_id
    assert receipt['attempts'][0]['status'] == 'completed'


def test_collection_reuses_samples_after_source_state_advances(tmp_path):
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(), port)
        first = skill.execute(call)
        resumed = build_skill_invocation(skill_spec=skill.skill_spec,
            source_state_ref=store.head().as_dict(), plan_node_id=call['plan_node_id'],
            granted_permissions=skill.skill_spec['required_permissions'], inputs=call['inputs'],
            created_at='2026-09-16T00:00:00Z')
        second = skill.execute(resumed)
        first_collection = workspace.read_json(first['outputs']['collection_sha256'])
        second_collection = workspace.read_json(second['outputs']['collection_sha256'])
        assert first_collection['responses'] == second_collection['responses']
        assert len(port.calls) == 2
        assert second['usage']['model_calls'] == second['usage']['network_requests'] == 0


def test_subject_journal_rejects_replacing_captured_or_received_call(tmp_path):
    from edara.agent.subject_api import SubjectCallJournal
    from edara.agent.store_v2 import StateStoreError

    port = CollectionPort(interrupt_call=1, after_capture=True)
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(), port)
        with pytest.raises(KeyboardInterrupt):
            skill.execute(call)
        request_id = port.calls[0]['request_id']
        captured = store.view().get('subject_calls', request_id)
        journal = SubjectCallJournal(workspace)
        with pytest.raises(StateStoreError, match='cannot be replaced'):
            journal.capture(captured, b'changed', None)
        with pytest.raises(StateStoreError, match='differ from the captured'):
            journal.receive(captured, result=SubjectCallResult(b'changed', 'changed',
                {'input_tokens': 1, 'output_tokens': 1, 'cost_microusd': 1, 'model_calls': 1}, {}))
        skill.execute(call)
        received = store.view().get('subject_calls', request_id)
        ref = store.put_object('research_artifact', dict(received,
            phase='dispatched', response_ref=None, provider_raw_ref=None, reservation=None))
        from edara.agent.store_v2 import ObjectRef
        with pytest.raises(StateStoreError, match='repeat or reverse'):
            store.commit(store.head(), CommitBatch((StateUpdate('subject_calls', request_id, ref),),
                (ObjectRef.parse(received['request_ref']),)))


def test_subject_execution_audit_rejects_omitted_calls_changed_responses_and_forged_cost(tmp_path):
    from copy import deepcopy
    from edara.agent.subject_api_skills import subject_execution_usage
    from edara.agent.store_v2 import StateStoreError

    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(), CollectionPort())
        result = skill.execute(call)
        collection = workspace.read_json(result['outputs']['collection_sha256'])
        view = store.view(staged_refs=tuple(store.object_ref(sha) for sha in result['output_artifact_sha256']))
        assert subject_execution_usage(view, call, collection,
                execution_card=workspace.read_json(call['inputs']['execution_card_sha256'])) == result['usage']
        omitted = deepcopy(collection)
        omitted['responses'].pop()
        with pytest.raises(StateStoreError, match='omits a call'):
            subject_execution_usage(view, call, omitted,
                execution_card=workspace.read_json(call['inputs']['execution_card_sha256']))
        changed = deepcopy(collection)
        changed['responses'][0]['response_sha256'] = 'a' * 64
        with pytest.raises(StateStoreError, match='received response'):
            subject_execution_usage(view, call, changed,
                execution_card=workspace.read_json(call['inputs']['execution_card_sha256']))
        forged = deepcopy(collection)
        forged['usage']['cost_microusd'] = 0
        with pytest.raises(StateStoreError, match='usage differs'):
            subject_execution_usage(view, call, forged,
                execution_card=workspace.read_json(call['inputs']['execution_card_sha256']))
