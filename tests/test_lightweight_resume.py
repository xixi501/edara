import json
from copy import deepcopy

import pytest

from edara.agent import runtime
from edara.agent.store_v2 import AgentStateStoreV2, StateStoreError
import runtime_fixture as fixture


@pytest.mark.parametrize('topic', ['Paired probability calibration', 'Battery ageing under controlled temperatures'])
def test_ten_in_place_resumes_retain_work_and_source_history(tmp_path, monkeypatch, topic):
    source = tmp_path / 'topic.md'
    source.write_text(topic, encoding='utf8')
    path = tmp_path / 'run'
    with runtime.create_run(path, topic_path=source, config=fixture.configuration('evidence-prefix'),
                            target='evidence-prefix', ports_builder=fixture.build_ports) as task:
        task.loop.step(created_at=runtime.now(), policy_model=task.policy)
        task.loop.pause(created_at=runtime.now())
        head, run_id = task.store.head(), task.store.run_id
        executions = dict(task.store.view().references('executions'))
        calls = dict(task.store.view().references('model_calls'))
        original = dict(task.store.view().source_manifest)
    changed = dict(runtime.package_sources(), consumer_fix='a' * 64)
    monkeypatch.setattr(runtime, 'package_sources', lambda: changed)
    def no_audit(*args, **kwargs):
        raise AssertionError('Ordinary resume must not replay all history.')
    with monkeypatch.context() as patch:
        patch.setattr(AgentStateStoreV2, 'verify', no_audit)
        for _ in range(10):
            with runtime.resume_run(path, ports_builder=fixture.build_ports,
                                    audit_cache_dir=tmp_path / 'unused') as task:
                assert task.store.run_id == run_id
                assert dict(task.store.view().references('executions')) == executions
                assert dict(task.store.view().references('model_calls')) == calls
                assert dict(task.store.view(head).source_manifest) == original
                assert task.store.view().source_manifest['package_sources'] == changed
                assert task.store.resume_diagnostics['audit_cache'] == 'unused'
                task.loop.pause(created_at=runtime.now())
        assert sorted(p.name for p in tmp_path.iterdir()) == ['run', 'topic.md']
        with runtime.resume_run(path, ports_builder=fixture.build_ports) as task:
            status = task.loop.run(clock=runtime.now, policy_model=task.policy)
            assert status['status'] == 'completed', status
            for key, ref in executions.items():
                assert task.store.view().reference('executions', key) == ref
    with runtime.open_store(path, audit_on_open=False) as store:
        assert store._connection.execute("SELECT count(*) FROM state_versions WHERE collection='resume_implementation'").fetchone()[0] == 2
        ref = store.view().reference('resume_implementation', 'current')
        assert len(store.read_blob(ref)) < 150000
        assert store.verify()['verdict'] == 'passed'


def test_saved_delivery_settles_once_without_client_or_new_reservation(tmp_path, monkeypatch):
    import test_agent_model_transport as f
    from edara.llm.budget import LLMBudgetLedger
    from edara.agent.model_transport import JournalModelTransport
    from edara.llm.client import LLMClient
    requests = []
    f.fake_http(monkeypatch, f.response_bytes(), requests)
    ledger = LLMBudgetLedger(f._policy(), tmp_path / 'billing.json')
    with f.create(tmp_path) as store:
        call, _ = f.prepare(store)
        transport = f.transport(store, ledger)
        reconcile = ledger.reconcile
        def interrupted(*args, **kwargs):
            raise RuntimeError('Power loss after response capture')
        monkeypatch.setattr(ledger, 'reconcile', interrupted)
        with pytest.raises(Exception):
            transport.obtain(call)
        assert transport.journal.record(call)['phase'] == 'received'
        saved = transport.journal.saved_response(call)
        monkeypatch.setattr(ledger, 'reconcile', reconcile)
        monkeypatch.setattr(transport, '_validate_client', lambda *a: pytest.fail('Saved response needs no live client'))
        monkeypatch.setattr(ledger, 'reserve', lambda **k: pytest.fail('Must reuse original reservation'))
        first = transport.obtain(call)
        receipt = deepcopy(ledger.receipt())
        assert transport.obtain(call) == first
        assert ledger.receipt() == receipt
        assert len(receipt['attempts']) == 1 and len(requests) == 1
        assert transport.journal.saved_response(call) == saved
    LLMClient.clear_budget()


def test_optional_resources_are_not_loaded_during_context_creation(monkeypatch):
    from edara.agent import local_embedding
    monkeypatch.setattr(local_embedding, 'LocalBGEEncoder', lambda *a: pytest.fail('Embedding loaded before use'))
    config = fixture.configuration()
    config['memory']['mode'] = 'hybrid'
    context = runtime.create_context(config)
    context.bind_execution('saved-invocation')
    context.close()


def test_prepared_consumer_keeps_contract_and_cannot_expand_permissions():
    from edara.agent.resume_state import prepared_consumer
    class Consumer:
        def __init__(self, spec): self._spec = spec
        @property
        def skill_spec(self): return self._spec
    original = dict(capability_id='fixture.read', required_permissions=['filesystem_read'], skill_version='old')
    prepared = dict(skill_spec=original, invocation=dict(granted_permissions=['filesystem_read']))
    implementation = Consumer(dict(original, skill_version='fixed'))
    bound = prepared_consumer(implementation, prepared)
    assert bound.skill_spec == original
    assert implementation.skill_spec['skill_version'] == 'fixed'
    implementation._spec['required_permissions'] = ['filesystem_read', 'network']
    with pytest.raises(StateStoreError, match='permissions/contract'):
        prepared_consumer(implementation, prepared)


def test_added_validator_does_not_disable_required_business_checks(tmp_path):
    import test_agent_store_v2 as f
    with f.create(tmp_path) as store:
        f.put(store, 2)
    with AgentStateStoreV2.open(tmp_path, codecs=f.CODECS,
            validators=dict(f.VALIDATORS, unrelated=lambda view, batch: None),
            writable=True, audit_on_open=False) as store:
        with pytest.raises(StateStoreError, match='decreasing'):
            f.put(store, 1)
    with pytest.raises(StateStoreError, match='validators'):
        AgentStateStoreV2.open(tmp_path, codecs=f.CODECS, validators={}, writable=True, audit_on_open=False)


def test_campaign_saved_response_recovers_without_rebinding_request(tmp_path, monkeypatch):
    import test_agent_model_transport as f
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    from edara.llm.client import LLMClient
    binding = create_usd_campaign(tmp_path / 'campaign', policy=f._policy(), scope_limits_microusd={})
    requests = []
    f.fake_http(monkeypatch, f.response_bytes(), requests)
    with f.create(tmp_path / 'run', config={'campaign': binding, 'billing_policy': f._policy()}) as store:
        call, _ = f.prepare(store)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            transport = f.transport(store, ledger)
            with monkeypatch.context() as crash:
                crash.setattr(ledger, 'reconcile', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('power loss')))
                with pytest.raises(Exception):
                    transport.obtain(call)
            assert transport.journal.record(call)['phase'] == 'received'
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            transport = f.transport(store, ledger)
            monkeypatch.setattr(ledger, 'bind_request', lambda *a, **k: pytest.fail('Do not rebind old billing'))
            monkeypatch.setattr(ledger, 'assert_repair_owner', lambda *a, **k: pytest.fail('Settlement is local to original reservation'))
            monkeypatch.setattr(transport.client, 'chat', lambda *a, **k: pytest.fail('No new network call'))
            text, usage = transport.obtain(call)
            before = deepcopy(ledger.receipt())
            assert transport.obtain(call) == (text, usage)
            assert ledger.receipt() == before and len(requests) == 1
            attempt = before['attempts'][0]
            ref = ledger._binding_root / (attempt['reservation_id'] + '.json')
            saved = json.loads(ref.read_bytes())
            ref.write_text(json.dumps(dict(saved, request_sha256='f' * 64)), encoding='utf8')
            with pytest.raises(StateStoreError, match='another campaign request'):
                transport.obtain(call)
            assert ledger.receipt() == before
    LLMClient.clear_budget()


def test_complete_review_uses_sent_preflight_and_checks_original_inputs(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import proposal_review_v3 as review
    from edara.agent.store_v2 import ObjectRef
    digest = review.digest
    frozen = dict(candidate={'question': 'Calibration'}, method={'comparison': 'paired'},
        experiment={'conditions': [{'name': 'control'}, {'name': 'intervention'}]},
        evidence_view={'evidence': []}, execution_preflight={'old_capability_report': 'unsupported'},
        review_history=[{'issue': 'not resolved'}])
    sources = review.build_materials(frozen, whole_fields=True)
    body = dict(operation='proposal.review.final', inputs=dict(input_mode='full', sources=sources,
        source_manifest=review.source_manifest(sources), review_composition=dict(
            implementation='proposal-review/v5', root_sha256=digest(dict(
                implementation='proposal-review/v5', frozen_inputs=frozen)))))
    request_ref = ObjectRef('fixture-run', 'model_request', 'fixture/v1', 'a' * 64, 0)
    refs = {k: ObjectRef('fixture-run', 'research_artifact', 'fixture/v1', digest(v), 0)
            for k, v in frozen.items()}
    prepared = dict(invocation=dict(capability_id='proposal.design.review', inputs={
        key: refs[field].sha256 for field, key in [('candidate', 'candidate_sha256'), ('method', 'method_sha256'),
            ('experiment', 'experiment_plan_sha256'), ('evidence_view', 'evidence_view_sha256')]}))
    values = {refs[k].sha256: v for k, v in frozen.items()}
    values[request_ref.sha256] = {'operation_id': 'work:model:scientific_reviewer:0'}
    call = {'request_ref': request_ref.as_dict()}
    from edara.agent.call_journal import _call_id
    first = _call_id('fixture-run', 'work:model:scientific_reviewer:0')
    view = SimpleNamespace(state_ref=SimpleNamespace(run_id='fixture-run'),
        get=lambda collection, key: prepared if collection == 'skill_invocations' else call if key == first else None,
        read_object=lambda ref: values[ref.sha256],
        reference=lambda collection, sha: next((r for r in refs.values() if r.sha256 == sha), None))
    monkeypatch.setattr('edara.agent.resume_state.current', lambda view: {'source': 'consumer fix'})
    monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda *a: json.dumps(body))
    assert review.saved_full_inputs(view, 'work') == frozen
    values[refs['method'].sha256] = {'comparison': 'changed'}
    with pytest.raises(StateStoreError, match='prepared input'):
        review.saved_full_inputs(view, 'work')


def test_unused_installed_skill_does_not_block_or_expand_resumed_task(tmp_path, monkeypatch):
    from edara.agent.skill import FakeSkillAdapter
    from edara.agent.task_state import read_task_root
    from edara.agent.stage_checkpoints import effective_skill_specs
    from edara.errors import ArtifactValidationError
    topic = tmp_path / 'topic.md'
    topic.write_text('Calibration', encoding='utf8')
    path = tmp_path / 'run'
    with runtime.create_run(path, topic_path=topic, config=fixture.configuration('evidence-prefix'),
            target='evidence-prefix', ports_builder=fixture.build_ports) as task:
        task.loop.step(created_at=runtime.now(), policy_model=task.policy)
        task.loop.pause(created_at=runtime.now())
        original = read_task_root(task.store.view())
        executions = dict(task.store.view().references('executions'))
    extra = FakeSkillAdapter()
    capability = extra.skill_spec['capability_id']
    assert capability not in original['allowed_capabilities']
    def upgraded(*args):
        registry, policy, models, network = fixture.build_ports(*args)
        return registry.extend([extra]), policy, models, network
    changed_sources = dict(runtime.package_sources(), **{'consumer.py': 'c' * 64})
    monkeypatch.setattr(runtime, 'package_sources', lambda: changed_sources)
    with runtime.resume_run(path, ports_builder=upgraded) as task:
        assert read_task_root(task.store.view()) == original
        assert dict(task.store.view().references('executions')) == executions
        assert capability not in {s['capability_id'] for s in effective_skill_specs(task.store.view())}
        with pytest.raises(ArtifactValidationError, match='not registered'):
            task.loop.registry.resolve(capability)
        task.loop.step(created_at=runtime.now(), policy_model=task.policy)
        assert extra.call_count == 0


def test_restart_preserves_unknown_request_without_automatic_replacement(tmp_path, monkeypatch):
    from edara.agent.model_recovery import AUTOMATIC_POLICY
    source = tmp_path / 'topic.md'
    source.write_text('Paired calibration', encoding='utf8')
    config = fixture.configuration('evidence-prefix')
    config['model_call_recovery'] = AUTOMATIC_POLICY
    path = tmp_path / 'run'
    def crash_after_send(self, call_id):
        self.journal.dispatch(call_id)
        raise RuntimeError('Process exited after sending')
    with monkeypatch.context() as crash:
        crash.setattr(fixture.c.PolicyTransport, 'obtain', crash_after_send)
        with runtime.create_run(path, topic_path=source, config=config,
                                target='evidence-prefix', ports_builder=fixture.build_ports) as task:
            with pytest.raises(RuntimeError, match='exited after sending'):
                task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            calls = dict(task.store.view().references('model_calls'))
            assert len(calls) == 1
    with runtime.resume_run(path, ports_builder=fixture.build_ports) as task:
        status = task.loop.run(clock=runtime.now, policy_model=task.policy)
        assert status['status'] == 'paused'
        assert dict(task.store.view().references('model_calls')) == calls
