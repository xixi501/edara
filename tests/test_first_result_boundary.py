import json
import pytest
import api_research_fixture as fixture
from edara.agent import first_result_boundary as boundary
from edara.agent.store_v2 import ObjectRef, StateStoreError, CommitBatch
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.agent.contracts import canonical_json_bytes


def setup(store, tmp_path, monkeypatch, *, existing=False):
    initialize = fixture.initialize_task
    def configured(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['research_cycle'] = dict(boundary.CONFIG)
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    with monkeypatch.context() as local:
        local.setattr(fixture, 'initialize_task', configured)
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused', initialize=not existing)
    previous = policy.transport.decision_transform
    def decision(view, action, value):
        value = previous(view, action, value) if previous else value
        if action.get('result_action_intent_schema'):
            value['result_action_intent'] = dict(schema_version=action['result_action_intent_schema'],
                objective='Quantify uncertainty with a later independently authorized sample.',
                rationale='The synthetic first result is negative and descriptive only.',
                completion_conditions=['Report interval uncertainty on the new sample.'])
        return value
    policy.transport.decision_transform = decision
    return loop, policy, subject, transports


def test_topic_to_atomic_first_result_decision_and_no_resume(tmp_path, monkeypatch, request):
    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = setup(store, tmp_path, monkeypatch)
        request.addfinalizer(loop.research_context.close)
        status = loop.run(clock=lambda: fixture.NOW, policy_model=policy)
        assert status['status'] == 'paused', status
        assert store.view().get('run_control', 'current')['reason_code'] == 'first_result_decision_saved', status
        record = boundary.current(store.view())
        assert record['decision'] is not None
        assert len(subject.calls) == 2
        assert_atomic_decision(store)
        with pytest.raises(StateStoreError, match='M5'):
            loop.resume(created_at=fixture.NOW, verify=False)
        assert len(subject.calls) == 2
        assert store.verify()['verdict'] == 'passed'


def assert_atomic_decision(store):
    decision = boundary.current(store.view())['decision']
    sequence = store.view().version_sequence(boundary.COLLECTION, 'current')
    assert store.view().version_sequence('research_cycles', decision['cycle_id']) == sequence
    assert store.view().version_sequence('turn_decisions', decision['turn_id']) == sequence
    assert store.view().version_sequence('run_control', 'current') == sequence


def test_saved_result_recovery_commits_decision_without_collection(tmp_path, monkeypatch, request):
    import os
    import shutil
    seed = os.environ.get('EDARA_P222_RESULT_TEST_SEED')
    if not seed:
        pytest.skip('Optional exact saved synthetic result for recovery regression.')
    shutil.copytree(seed, tmp_path/'run')
    codecs = tuple({(c.kind,c.schema):c for c in (*fixture.CODECS,*fixture.native.CODECS)}.values())
    with fixture.AgentStateStoreV2.open(tmp_path/'run',codecs=codecs,validators=fixture.VALIDATORS,
            writable=True,audit_on_open=False) as store:
        loop, policy, subject, _ = setup(store, tmp_path, monkeypatch, existing=True)
        request.addfinalizer(loop.research_context.close)
        assert boundary.enabled(store.view()) and boundary.current(store.view())['decision'] is None
        count = len(store.view().references('subject_calls'))
        assert count == 2
        loop.resume(created_at=fixture.NOW, verify=False)
        status = loop.step(created_at=fixture.NOW, policy_model=policy)
        assert status['status'] == 'paused' and boundary.current(store.view())['decision'] is not None, status
        assert not subject.calls and len(store.view().references('subject_calls')) == count
        with pytest.raises(StateStoreError, match='M5'): loop.resume(created_at=fixture.NOW, verify=False)
        assert_atomic_decision(store)
        assert store.verify()['verdict'] == 'passed'
        # A real checkpoint continuation inherits the decision even when its
        # scientific prefix ends immediately after the original collection.
        from edara.agent import runtime, stage_checkpoints as checkpoints
        before = checkpoints.list_checkpoints(store)[-1]['sources']
        after = dict(runtime.package_sources(), **{'agent/synthetic_analysis_repair.py': 'a' * 64})
        changes = checkpoints.change_template(before, after)
        for change in changes['changes']:
            change.update(invalidates_from='analysis', reason='Synthetic fixture compatibility declaration for analysis-only repair.')
        with monkeypatch.context() as local:
            # This saved synthetic fixture has a minimal config; its actual
            # registry is the explicit successor contract for this test.
            local.setattr(runtime, 'skill_specs', lambda _: [s.skill_spec for _, s in sorted(loop.registry._skills.items())])
            report = checkpoints.preview(store, changes, after)
            assert report['selected']['stage'] == 'data_collected'
            assert all(not c['compatible'] for c in report['candidates']
                       if c['checkpoint']['stage'] != 'data_collected')
            local.setattr(runtime, 'package_sources', lambda: after)
            restored = checkpoints.restore(store, report, tmp_path/'continued', created_at=fixture.NOW)
        assert restored['new_model_calls'] == 0
        with fixture.AgentStateStoreV2.open(tmp_path/'continued', codecs=codecs,
                validators=fixture.VALIDATORS, writable=True, audit_on_open=False) as child:
            assert boundary.current(child.view()) == boundary.current(store.view())
            assert dict(child.view().references('subject_calls')) == dict(store.view().references('subject_calls'))
            from edara.agent.run_control import control_batch
            with pytest.raises(StateStoreError, match='M5'):
                child.commit(child.head(), control_batch(child, status='running', reason_code='resumed', created_at=fixture.NOW))
            assert child.verify()['verdict'] == 'passed'


def test_bound_collection_rejects_card_change_and_boundary_reset(tmp_path, monkeypatch, request):
    from test_agent_native_proposal import advance_to
    from edara.agent.subject_api import SUBJECT_API_CAPABILITY
    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, subject, _ = setup(store, tmp_path, monkeypatch)
        request.addfinalizer(loop.research_context.close)
        advance_to(loop, policy, SUBJECT_API_CAPABILITY)
        before_collection = store.head()
        loop.step(created_at=fixture.NOW, policy_model=policy)
        record = boundary.current(store.view())
        assert record is not None
        card_sha = record['collection']['execution_card_sha256']
        boundary.bind_collection(store, card_sha)
        with pytest.raises(StateStoreError): boundary.assert_collection(store.view(), 'f'*64)
        damaged = dict(record, collection=dict(record['collection'], subject_plan_sha256='a'*64))
        with pytest.raises(StateStoreError, match='atomic'):
            store.commit(store.head(), CommitBatch((boundary.update(store, damaged),)))
        assert boundary.checkpoint_blocker(store.view(before_collection), store.view()) is not None
        assert boundary.checkpoint_blocker(store.view(), store.view()) is None
        # A new control node cannot buy a second copy of identical observations.
        from edara.agent.execution_state import read_skill_executions
        from edara.agent.skill_contracts import build_skill_invocation
        original = next(e['skill_invocation'] for e in reversed(read_skill_executions(store.view()))
            if e['skill_invocation']['capability_id'] == SUBJECT_API_CAPABILITY)
        skill = loop.registry.resolve(SUBJECT_API_CAPABILITY)
        recovered = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id='another-control-node', granted_permissions=original['granted_permissions'],
            inputs=original['inputs'], created_at=fixture.NOW)
        skill.execute(recovered)
        assert len(subject.calls) == 2
