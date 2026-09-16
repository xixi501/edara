from __future__ import annotations

import hashlib
import json
import pytest

from edara.agent.execution_state import EXECUTION_CODECS
from edara.agent.experiment_cycle import EXPERIMENT_CODECS
from edara.agent.native_proposal_state import PROPOSAL_CODECS
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, read_plan, validate_plan_transition
from edara.agent.proposal_contracts import (
    build_complete_experiment_plan,
    compile_complete_execution_card,
)
from edara.agent.research_evidence_skills import build_research_topic_input
from edara.agent.research_workspace_v2 import RESEARCH_CODECS, ResearchWorkspaceV2
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate
from edara.agent.subject_api import (LLMSubjectModelPort, SUBJECT_API_CAPABILITY,
    SUBJECT_CATALOG_SCHEMA, SUBJECT_RUNTIME_SCHEMA, SubjectCallFailure,
    SubjectModelCatalog, bind_request, build_request, state_ref_is_ancestor,
    extend_subject_api_ledger, subject_api_ports, validate_response, validate_subject_catalog,
    validate_subject_runtime_config)
from edara.agent.subject_api_skills import SubjectAPIExperimentSkill
from edara.agent.subject_api_skills import SubjectAPIBatchExperimentSkill


def _store(path):
    return AgentStateStoreV2.create(
        path,
        codecs=(*RESEARCH_CODECS, *EXECUTION_CODECS, *EXPERIMENT_CODECS,
                *PLAN_CODECS, *PROPOSAL_CODECS),
        validators={"fixture": lambda _view, _batch: None, "plan": validate_plan_transition},
        source_manifest={"fixture": "subject-api"},
    )


class FakeSubjectPort:
    identity = {
        "adapter_id": "fake-subject-v1",
        "model_id": "fake-model",
        "provider_endpoint_id": "offline-fixture",
    }

    def invoke(self, *, request_id, model, messages, parameters):
        assert request_id.startswith("subject-request-")
        assert model == "fake-model"
        assert messages and parameters == {"temperature": 0}
        return b'{"answer":"observed"}', {
            "input_tokens": 3,
            "output_tokens": 2,
            "cost_microusd": 0,
            "model_calls": 1,
        }, {"receipt_id": "fixture-1", "status": "completed"}


class FailedSubjectPort(FakeSubjectPort):
    def invoke(self, **_kwargs):
        raise SubjectCallFailure(
            "provider unavailable", status="uncertain",
            usage={"input_tokens": 3, "output_tokens": 0, "cost_microusd": 4, "model_calls": 1},
            receipt={"receipt_id": "fixture-uncertain", "status": "uncertain"},
        )


class FakeLLMResponse:
    prompt_tokens = 4
    completion_tokens = 3
    audit_attempts = ({"charged_cost_microusd": 7},)
    elapsed_sec = 0.2


class FakeLLMClient:
    def chat(self, messages, **kwargs):
        assert messages and kwargs['max_tokens'] == 32
        kwargs['response_observer'](b'{"answer":"live"}', None)
        return FakeLLMResponse()


def test_subject_api_saves_request_bound_response_and_raw_bytes(tmp_path):
    text = "Run a bounded model-under-test experiment."
    topic = build_research_topic_input(
        topic="Model experiment", intent="Observe a response",
        source_id="subject-fixture", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])
        request = build_request(
            source_state_ref=head.as_dict(), model="fake-model",
            messages=[{"role": "user", "content": "Return a bounded observation."}],
            parameters={"temperature": 0}, purpose="fixture experiment",
        )
        request_ref = workspace.write_json(request)
        skill = SubjectAPIExperimentSkill(workspace, FakeSubjectPort())
        invocation = build_skill_invocation(
            skill_spec=skill.skill_spec, source_state_ref=head.as_dict(),
            plan_node_id="subject-api", granted_permissions=skill.skill_spec["required_permissions"],
            inputs={"request_sha256": request_ref["sha256"]}, created_at="2026-09-15T00:00:00Z",
        )
        result = skill.execute(invocation)
        assert result["status"] == "completed"
        raw_sha = next(sha for sha in result["output_artifact_sha256"] if sha != result["outputs"]["response_sha256"])
        assert set(result["output_artifact_sha256"]) == {
            result["outputs"]["response_sha256"], raw_sha
        }
        response = workspace.read_json(result["outputs"]["response_sha256"])
        assert validate_response(response)["request_sha256"] == request_ref["sha256"]
        assert workspace.read_bytes(raw_sha, suffix="txt") == b'{"answer":"observed"}'


def test_subject_api_preserves_uncertain_delivery_without_fabricating_raw_response(tmp_path):
    text = "Run a bounded model-under-test experiment."
    topic = build_research_topic_input(
        topic="Model experiment", intent="Observe a response",
        source_id="subject-failure-fixture", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])
        request_ref = workspace.write_json(build_request(
            source_state_ref=head.as_dict(), model="fake-model",
            messages=[{"role": "user", "content": "Return a bounded observation."}],
            parameters={"temperature": 0}, purpose="fixture experiment",
        ))
        skill = SubjectAPIExperimentSkill(workspace, FailedSubjectPort())
        invocation = build_skill_invocation(
            skill_spec=skill.skill_spec, source_state_ref=head.as_dict(),
            plan_node_id="subject-api", granted_permissions=skill.skill_spec["required_permissions"],
            inputs={"request_sha256": request_ref["sha256"]}, created_at="2026-09-15T00:00:00Z",
        )
        result = skill.execute(invocation)
        response = workspace.read_json(result["outputs"]["response_sha256"])
        assert response["status"] == "uncertain"
        assert response["raw_response_sha256"] is None
        assert len(result["output_artifact_sha256"]) == 1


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


def test_harness_binding_requires_ready_subject_node_and_persists_request(tmp_path):
    text = "Run a bounded model-under-test experiment."
    topic = build_research_topic_input(
        topic="Model experiment", intent="Observe a response",
        source_id="subject-bind-fixture", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        node = {
            "node_id": "subject-node",
            "capability_id": SUBJECT_API_CAPABILITY,
            "dependencies": [],
            "state": "ready",
            "compatibility_stage_hint": None,
            "legacy_step_id": None,
        }
        updates = prepare_plan_updates(
            store, expected_head=head, plan_id="plan-subject-bind",
            nodes=[node], created_at="2026-09-15T00:00:00Z",
        )
        planned = store.commit(head, CommitBatch(updates))
        request = build_request(
            source_state_ref=planned.as_dict(), model="fake-model",
            messages=[{"role": "user", "content": "Return a bounded observation."}],
            parameters={"temperature": 0}, purpose="fixture experiment",
        )
        ref = bind_request(store, request, node_id="subject-node")
        assert store.view().reference("subject_api_requests", "subject-node") == ref
        assert read_plan(store.view())["nodes"][0]["state"] == "ready"


def test_openai_compatible_subject_adapter_returns_raw_bytes_and_usage():
    port = LLMSubjectModelPort(FakeLLMClient(), identity={
        'adapter_id': 'openai-compatible-subject-v1',
        'model_id': 'subject-model',
        'provider_endpoint_id': 'fixture',
    })
    raw, usage, receipt = port.invoke(
        request_id='subject-request-fixture', model='subject-model',
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0, 'max_tokens': 32, 'json_mode': True, 'request_options': {}},
    )
    assert raw == b'{"answer":"live"}'
    assert usage == {'input_tokens': 4, 'output_tokens': 3, 'cost_microusd': 7, 'model_calls': 1}
    assert receipt['status'] == 'completed'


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
    config['subject_api'] = _subject_runtime_config()
    checked = validate_config(config)
    assert checked['subject_api']['ledger_path'].startswith('D:')
    assert checked['billing_policy'] is None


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
            return b'{}', {'input_tokens': 1, 'output_tokens': 1,
                           'cost_microusd': 0, 'model_calls': 1}, {'status': 'completed'}

    dispatcher = SubjectModelCatalog({
        'first': Port('first-subject-model'),
        'second': Port('second-subject-model'),
    })
    raw, usage, receipt = dispatcher.invoke(
        request_id='subject-request-fixture',
        port_name='second',
        model='second-subject-model',
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0},
    )
    assert raw == b'{}' and usage['model_calls'] == 1 and receipt['status'] == 'completed'
    assert calls[0]['model'] == 'second-subject-model'


def test_catalog_request_freezes_named_port_identity():
    request = build_request(
        source_state_ref={
            'schema_version': 'edara.agent-state-ref/v2',
            'run_id': 'run-fixture',
            'sequence': 0,
            'sha256': 'a' * 64,
        },
        port='second',
        model='second-subject-model',
        messages=[{'role': 'user', 'content': 'observe'}],
        parameters={'temperature': 0},
        purpose='bounded subject observation',
    )
    assert request['schema_version'] == 'edara.subject-api-request/v2'
    assert request['port'] == 'second'


@pytest.mark.parametrize('with_analysis', [False, True])
def test_subject_batch_skill_records_raw_responses_and_result_artifacts(tmp_path, with_analysis):
    text = "Run a frozen subject API experiment."
    topic = build_research_topic_input(
        topic="Subject experiment", intent="Observe model judgments",
        source_id="subject-batch-fixture", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])

        class BatchPort:
            identities = {
                'subject-a': {
                    'adapter_id': 'fixture-subject',
                    'model_id': 'subject-a',
                    'provider_endpoint_id': 'fixture',
                },
            }

            def identity_for(self, port_name):
                return dict(self.identities[port_name])

            def invoke(self, *, request_id, model, messages, parameters, port_name=None):
                assert request_id.startswith('subject-request-')
                assert model == 'subject-a' and port_name == 'subject-a'
                return (b'{"risk_score": 0.25}', {
                    'input_tokens': 3, 'output_tokens': 2, 'cost_microusd': 1, 'model_calls': 1,
                }, {'receipt_id': 'fixture-batch', 'status': 'completed'})

        from proposal_fixture import _complete_experiment_payload
        fields = dict(_complete_experiment_payload())
        fields['metrics'] = ['risk_score']
        fields['measurements'] = [{
            'metric': 'risk_score',
            'definition': 'Model-reported bounded risk probability.',
            'inputs': ['raw subject response'],
            'aggregation': 'Report each replicate without averaging.',
            'interpretation': 'Descriptive observation pending independent review.',
        }]
        fields.update(
            execution_target='subject_api',
            subject_api={
                'schema_version': 'edara.subject-api-experiment/v1',
                'port': 'subject-a',
                'prompt_template': 'Return a calibrated risk score.',
                'materials': ['A bounded non-gambling risk case.'],
                'conditions': [
                    {'condition_id': 'single', 'instruction': 'Judge independently.'},
                    {'condition_id': 'discussion', 'instruction': 'Revise after discussion.'},
                ],
                'random_parameters': {
                    'temperature': 0, 'max_tokens': 128,
                    'json_mode': True, 'request_options': {},
                },
                'repetitions': fields['repetitions'],
                'metrics': fields['metrics'],
                'stop_conditions': fields['stop_conditions'],
            },
        )
        if with_analysis:
            fields['subject_api']['analysis_plan'] = [{
                'metric': 'risk_score', 'json_field': 'risk_score',
                'reduction': 'mean', 'unit': 'probability',
            }]
        plan = build_complete_experiment_plan(
            candidate_sha256='a' * 64, method_sha256='b' * 64, **fields,
        )
        card = compile_complete_execution_card(
            candidate_sha256='a' * 64, method_sha256='b' * 64,
            evidence_view_sha256='c' * 64, experiment_plan=plan,
        )
        card_ref = workspace.write_json(card)
        skill = SubjectAPIBatchExperimentSkill(workspace, BatchPort())
        result = skill.execute(build_skill_invocation(
            skill_spec=skill.skill_spec,
            source_state_ref=head.as_dict(),
            plan_node_id='subject-batch',
            granted_permissions=skill.skill_spec['required_permissions'],
            inputs={'execution_card_sha256': card_ref['sha256']},
            created_at='2026-09-15T00:00:00Z',
        ))
        assert result['status'] == 'completed'
        result_object = workspace.read_json(result['outputs']['experiment_result_sha256'])
        assert result_object['execution_card_sha256'] == card_ref['sha256']
        # The batch harness must not promote model-reported numbers to formal
        # measurements.  Raw responses remain available for reviewed analysis.
        if with_analysis:
            assert len(result_object['measurements']) == 2
            assert {item['value'] for item in result_object['measurements']} == {0.25}
            assert {item['source_file'] for item in result_object['measurements']} == {
                'subject-api/coverage.json#single', 'subject-api/coverage.json#discussion',
            }
        else:
            assert result_object['measurements'] == []
        attempt = None
        for ref in result['output_artifact_sha256']:
            try:
                candidate = workspace.read_json(ref)
            except Exception:
                continue
            if candidate.get('schema_version') == 'edara.experiment-attempt/v1':
                attempt = candidate
                break
        assert attempt is not None
        assert any(item['path'] == 'subject-api/coverage.json' for item in attempt['output_files'])
        assert len(result['output_artifact_sha256']) > 4


def test_subject_round_robin_records_agents_rounds_transcript_and_coverage(tmp_path):
    from proposal_fixture import _complete_experiment_payload

    text = "Run a frozen round-robin subject experiment."
    topic = build_research_topic_input(
        topic="Round-robin experiment", intent="Observe discussion turns",
        source_id="subject-round-robin-fixture",
        source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
    )
    with _store(tmp_path) as store:
        topic_ref = store.put_object("research_artifact", topic)
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", topic_ref),)))
        workspace = ResearchWorkspaceV2(store, input_refs=[topic_ref])
        fields = dict(_complete_experiment_payload())
        fields.update(
            repetitions=1,
            metrics=['risk_score'],
            measurements=[{
                'metric': 'risk_score',
                'definition': 'Mean bounded risk response over saved discussion turns.',
                'inputs': ['raw subject responses'],
                'aggregation': 'mean over all saved agent-round observations per condition',
                'interpretation': 'Descriptive result requiring independent review.',
            }],
            execution_target='subject_api',
            subject_api={
                'schema_version': 'edara.subject-api-experiment/v1',
                'protocol': 'round_robin',
                'prompt_template': 'Discuss the bounded risk case.',
                'materials': ['A bounded non-gambling risk case.'],
                'conditions': [{'condition_id': 'discussion', 'instruction': 'Revise after critique.'}],
                'agents': [
                    {'agent_id': 'analyst', 'port': 'subject-a', 'role_prompt': 'Estimate the risk.'},
                    {'agent_id': 'critic', 'port': 'subject-b', 'role_prompt': 'Critique the estimate.'},
                ],
                'rounds': 2,
                'random_parameters': {
                    'temperature': 0, 'max_tokens': 128,
                    'json_mode': True, 'request_options': {},
                },
                'repetitions': 1,
                'metrics': ['risk_score'],
                'stop_conditions': fields['stop_conditions'],
                'analysis_plan': [{
                    'metric': 'risk_score', 'json_field': 'risk_score',
                    'reduction': 'mean', 'unit': 'probability',
                }],
            },
        )
        card = compile_complete_execution_card(
            candidate_sha256='a' * 64, method_sha256='b' * 64,
            evidence_view_sha256='c' * 64,
            experiment_plan=build_complete_experiment_plan(
                candidate_sha256='a' * 64, method_sha256='b' * 64, **fields,
            ),
        )
        card_ref = workspace.write_json(card)

        class Catalog:
            identities = {
                'subject-a': {
                    'adapter_id': 'fixture-a', 'model_id': 'model-a',
                    'provider_endpoint_id': 'fixture',
                },
                'subject-b': {
                    'adapter_id': 'fixture-b', 'model_id': 'model-b',
                    'provider_endpoint_id': 'fixture',
                },
            }

            def __init__(self):
                self.calls = []

            def identity_for(self, port_name):
                return dict(self.identities[port_name])

            def invoke(self, *, request_id, model, messages, parameters, port_name=None):
                self.calls.append((port_name, model, messages))
                return (b'{"risk_score": 0.25}', {
                    'input_tokens': 3, 'output_tokens': 2,
                    'cost_microusd': 1, 'model_calls': 1,
                }, {'receipt_id': 'fixture-' + port_name, 'status': 'completed'})

        port = Catalog()
        skill = SubjectAPIBatchExperimentSkill(workspace, port)
        result = skill.execute(build_skill_invocation(
            skill_spec=skill.skill_spec,
            source_state_ref=head.as_dict(),
            plan_node_id='subject-round-robin',
            granted_permissions=skill.skill_spec['required_permissions'],
            inputs={'execution_card_sha256': card_ref['sha256']},
            created_at='2026-09-15T00:00:00Z',
        ))
        assert result['status'] == 'completed'
        assert len(port.calls) == 4
        assert [call[0] for call in port.calls] == [
            'subject-a', 'subject-b', 'subject-a', 'subject-b',
        ]
        assert 'transcript' in port.calls[2][2][1]['content']
        result_object = workspace.read_json(result['outputs']['experiment_result_sha256'])
        assert len(result_object['measurements']) == 1
        coverage = None
        request_versions = []
        for ref in result['output_artifact_sha256']:
            try:
                candidate = workspace.read_json(ref)
            except Exception:
                continue
            if candidate.get('schema_version') == 'edara.subject-api-response-coverage/v1':
                coverage = candidate
            if candidate.get('schema_version', '').startswith('edara.subject-api-request/'):
                request_versions.append(candidate['schema_version'])
        assert coverage['protocol'] == 'round_robin'
        assert coverage['expected_count'] == coverage['observed_count'] == 4
        assert coverage['complete'] is True
        assert request_versions == ['edara.subject-api-request/v4'] * 4
