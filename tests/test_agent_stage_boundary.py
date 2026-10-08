import shutil
import json
from contextlib import ExitStack, contextmanager

import pytest

import api_research_fixture as api
from test_api_analysis import native_plan
from edara.agent import runtime, stage_boundary as boundary, stage_checkpoints as cp
from edara.agent.runtime_registration import CODECS, VALIDATORS
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateStoreError, ObjectRef
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.task_state import CAPSULE_SCHEMA, read_task_root
from edara.agent.contracts import canonical_json_bytes
from test_experiment_commitment import commitment
from budget_fixture import _policy

CODECS = tuple({(codec.kind, codec.schema): codec for codec in (*CODECS, *api.native.CODECS)}.values())


@pytest.fixture(scope='module')
def design_fixture(tmp_path_factory):
    directory = tmp_path_factory.mktemp('stage-boundary-design')
    binding = create_usd_campaign(directory/'campaign',
        policy=_policy(max_cost=1000000, max_calls=1000, max_tokens=20000000), scope_limits_microusd={})
    original_initialize = api.initialize_task
    def initialize(store, root):
        from edara.agent.proposal_skills import MinimumExperimentDesignSkill
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        spec = MinimumExperimentDesignSkill(None, api.native.p.FakeProposer(), composite='v2').skill_spec
        root['skill_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes([spec])).as_dict()
        original_initialize(store, root)
    with pytest.MonkeyPatch.context() as patch, ExitStack() as authority:
        patch.setattr(api, 'initialize_task', initialize)
        patch.setattr(api, 'plan', native_plan)
        with api.open_store(directory/'source', source_manifest={
                'runtime_schema': 'edara.agent-runtime/v1', 'package_sources': runtime.package_sources()}) as store:
            loop, policy, subject, _ = api.setup(store, directory/'unused-compiler')
            ledger = authority.enter_context(CampaignLedger(binding, scope_id=store.run_id))
            attach_ledger(loop, policy, ledger)
            policy.transport.decision_transform = lambda view, action, value: (
                value | {'experiment_commitment': commitment(collection_cost_limit_microusd=100000,
                    collection_call_limit=20, analysis_review_reserve_microusd=10000)}
                if action.get('experiment_commitment_schema') else value)
            specs = [skill.skill_spec for _, skill in sorted(loop.registry._skills.items())]
            # Preserve the fixture's frozen experimental commitment authority
            # when checkpoint tests expose the rest of its low-level registry.
            declared = json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['skill_capsule'])))
            by_capability = {spec['capability_id']: spec for spec in declared}
            specs = [by_capability.get(spec['capability_id'], spec) for spec in specs]
            try:
                boundary.arm(store, created_at=api.NOW)
                for _ in range(180):
                    state = loop.step(created_at=api.NOW, policy_model=policy)
                    if state['status'] == 'paused':
                        assert state['reason_code'] == 'stage_boundary_reached', state
                        break
                else:
                    pytest.fail('The reviewed design did not reach its operator boundary.')
                assert not subject.calls
                assert not store.view().references('subject_calls')
                assert boundary.status(store.view())['design']['oracle']['supported']
                assert cp.list_checkpoints(store)[-1]['stage'] == 'design_ready'
                assert store.verify()['verdict'] == 'passed'
            finally:
                loop.research_context.close()
    return directory/'source', specs


@pytest.fixture(scope='module')
def ready_design(design_fixture):
    return design_fixture[0]


@pytest.fixture
def preview_registry(design_fixture, monkeypatch):
    # The low-level fixture declares its commitment spec; expose the remaining registry without replacing that authority.
    specs = design_fixture[1]
    original = cp.effective_skill_specs
    monkeypatch.setattr(runtime, 'skill_specs', lambda config: specs)
    monkeypatch.setattr(cp, 'effective_skill_specs',
        lambda view: original(view) if cp.continued_skill_specs(view) is not None else specs)


def attach_ledger(loop, policy, ledger):
    policy.transport.ledger = ledger
    # The synthetic model transports have no provider billing receipts. Supply
    # real campaign authority only at the boundary; production port wiring has
    # separate consumer tests. No readiness or StateStore validator is replaced.
    loop._boundary_budget_ledger = lambda: ledger
    original_transform = policy.transport.decision_transform
    def allocate(view, action, value):
        if original_transform is not None:
            value = original_transform(view, action, value)
        if action.get('experiment_commitment_schema'):
            value = value | {'experiment_commitment': commitment(collection_cost_limit_microusd=100000,
                collection_call_limit=20, analysis_review_reserve_microusd=10000)}
        return value
    policy.transport.decision_transform = allocate


def ledger_for(store):
    config = json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
    return CampaignLedger(config['campaign'], scope_id=cp.execution_scope(store.view()),
                          ancestor_scopes=cp.ancestor_scopes(store.view()))


@pytest.fixture(autouse=True)
def fixture_authority(monkeypatch):
    original = api.setup
    with ExitStack() as authority:
        def setup(store, *args, **kwargs):
            result = original(store, *args, **kwargs)
            ledger = getattr(store, '_boundary_fixture_ledger', None)
            if ledger is None:
                ledger = authority.enter_context(ledger_for(store))
                store._boundary_fixture_ledger = ledger
            attach_ledger(result[0], result[1], ledger)
            result[2].ledger = ledger
            result[2].bind_request = lambda *args, **kwargs: None
            return result
        monkeypatch.setattr(api, 'setup', setup)
        yield


@contextmanager
def open_copy(source, destination):
    shutil.copytree(source, destination)
    with AgentStateStoreV2.open(destination, codecs=CODECS, validators=VALIDATORS,
                               writable=True, incremental_audit=True) as store, ledger_for(store) as ledger:
        store._boundary_fixture_ledger = ledger
        yield store


def restore(store, *args, **kwargs):
    ledger = getattr(store, '_boundary_fixture_ledger', None)
    if ledger is not None:
        ledger.close()
        store._boundary_fixture_ledger = None
    return cp.restore(store, *args, **kwargs)


def release(store, **kwargs):
    ledger = getattr(store, '_boundary_fixture_ledger', None)
    if ledger is not None:
        return boundary.release(store, budget_ledger=ledger, **kwargs)
    with ledger_for(store) as ledger:
        return boundary.release(store, budget_ledger=ledger, **kwargs)


def test_design_boundary_survives_resume_and_blocks_subject(ready_design, tmp_path):
    with open_copy(ready_design, tmp_path/'continued') as store:
        before = store.head()
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            state = loop.resume(created_at=api.NOW, verify=False)
            assert state['status'] == 'paused'
            assert store.head() == before
            assert not subject.calls
            design = boundary.status(store.view())['design']
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
            assert store.verify(incremental=True)['verdict'] == 'passed'
        finally:
            loop.research_context.close()


@pytest.mark.parametrize('current_oracle_supported', [True, False])
def test_explicit_release_binds_design_and_allows_collection(preview_registry, ready_design, tmp_path, monkeypatch, current_oracle_supported):
    with open_copy(ready_design, tmp_path/'released') as store:
        before = store.head()
        design = boundary.status(store.view())['design']
        with pytest.raises(StateStoreError, match='current execution card'):
            release(store, execution_card_sha256='a'*64, expected_state_ref=before,
                             created_at=api.NOW, reason='Review complete.')
        assert store.head() == before
        result = release(store, execution_card_sha256=design['execution_card_sha256'],
                                  expected_state_ref=before, created_at=api.NOW, reason='Review complete.')
        assert result['state'] == 'released'
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        with pytest.raises(StateStoreError, match='state changed'):
            release(store, execution_card_sha256=design['execution_card_sha256'],
                             expected_state_ref=before, created_at=api.NOW, reason='Stale approval.')
        boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            loop.resume(created_at=api.NOW, verify=False)
            for _ in range(8):
                loop.step(created_at=api.NOW, policy_model=policy)
                if subject.calls:
                    break
            assert len(subject.calls) == 2
            points = cp.list_checkpoints(store)
            assert points[-1]['stage'] == 'data_collected'
            if not current_oracle_supported:
                original_oracle = boundary.oracle_diagnostic
                with monkeypatch.context() as live:
                    live.setattr(boundary, 'oracle_diagnostic',
                        lambda card: dict(original_oracle(card), supported=False,
                                          reason='unsupported_metric_definition'))
                    assert boundary.status(store.view())['state'] == 'design_blocked'
                    with pytest.raises(boundary.StageBoundaryReached):
                        boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
                # v2 history is recomputed under its frozen implementation, not
                # trusted merely because it stored ready=True. Live diagnostics
                # under a changed implementation are checked separately above.
                assert store.verify()['verdict'] == 'passed'
            sources = cp.effective_sources(store.view())
            preview = cp.preview(store, cp.change_template(sources, sources), sources)
            assert preview['selected']['stage'] == 'data_collected'
            assert not preview['inherited_controls']['stage_boundary']['release_reset']
            monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
            restore(store, preview, tmp_path/'analysis-continuation', created_at=api.NOW)
            assert store.verify(incremental=True)['verdict'] == 'passed'
        finally:
            loop.research_context.close()
    with AgentStateStoreV2.open(tmp_path/'analysis-continuation', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        if not current_oracle_supported:
            monkeypatch.setattr(boundary, 'oracle_diagnostic',
                lambda card: dict(original_oracle(card), supported=False, reason='unsupported_metric_definition'))
        expected = 'released' if current_oracle_supported else 'design_blocked'
        assert boundary.status(store.view())['state'] == expected
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert len(store.view().references('subject_calls')) == 2
        if not current_oracle_supported:
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
            with pytest.raises(StateStoreError, match='Analysis capability'):
                release(store, execution_card_sha256=design['execution_card_sha256'],
                                 expected_state_ref=store.head(), created_at=api.NOW, reason='Still unsupported.')


def test_oracle_report_has_no_expected_answers_and_reports_gap(ready_design, tmp_path, monkeypatch):
    with open_copy(ready_design, tmp_path/'unsupported') as store:
        before = store.head()
        report = boundary.status(store.view())['design']['oracle']
        assert report['case_count'] >= 2 and report['registry_sha256']
        assert 'cases' not in report and 'expected' not in report
        card = dict(analysis_plan=native_plan())
        card['analysis_plan']['oracle_parameters']['comparison'] = 'pairwise_difference'
        gap = boundary.oracle_diagnostic(card)
        assert not gap['supported'] and gap['reason'] == 'unsupported_metric_definition'
        original = boundary.oracle_diagnostic
        monkeypatch.setattr(boundary, 'oracle_diagnostic', lambda card: gap)
        design = boundary.status(store.view())['design']
        with pytest.raises(StateStoreError, match='Analysis capability'):
            release(store, execution_card_sha256=design['execution_card_sha256'],
                             expected_state_ref=before, created_at=api.NOW, reason='Cannot override science.')
        assert store.head() == before and not store.view().references('subject_calls')
        monkeypatch.setattr(boundary, 'oracle_diagnostic', original)


@pytest.mark.parametrize('invalidated_capability', ['proposal.execution_card.compile', 'proposal.design.review'])
def test_invalidated_design_does_not_reuse_its_release(ready_design, tmp_path, invalidated_capability):
    from edara.agent.plan_state import read_plan, prepare_plan_updates
    with open_copy(ready_design, tmp_path/'invalidated') as store:
        design = boundary.status(store.view())['design']
        release(store, execution_card_sha256=design['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW, reason='Initially accepted.')
        plan = read_plan(store.view())
        for node in plan['nodes']:
            if node['capability_id'] == invalidated_capability:
                node['state'] = 'invalidated'
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan['plan_id'],
                                       nodes=plan['nodes'], created_at=api.NOW)
        store.commit(store.head(), CommitBatch(tuple(updates), reason='fixture_design_invalidated'))
        assert boundary.status(store.view())['state'] == 'waiting_for_design'
        from edara.agent.store_v2 import StateRef
        snapshot = boundary.continuation_snapshot(store.view(),
                    retained_view=store.view(StateRef.parse(design['state_ref'])))
        assert snapshot['release_reset'] and snapshot['reason'] == 'source_has_no_current_release'
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
        assert store.verify(incremental=True)['verdict'] == 'passed'


@pytest.mark.parametrize('crash_boundary', ['before_commit', 'after_commit'])
def test_crash_around_compile_is_caught_before_policy(ready_design, tmp_path, monkeypatch, crash_boundary):
    # Replay the exact durable prefix on either side of science completion,
    # omitting the later operator pause. The earlier case retains its invocation.
    with AgentStateStoreV2.open(ready_design, codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as source:
        checkpoint = cp.list_checkpoints(source)[-1]
        from edara.agent.store_v2 import StateRef
        completed = StateRef.parse(checkpoint['state_ref'])
        retained = (source.view().state_ref_at(completed.sequence - 1)
                    if crash_boundary == 'before_commit' else completed)
        source.copy_prefix_for_replay(tmp_path/'compile-crash', retained)
    with AgentStateStoreV2.open(tmp_path/'compile-crash', codecs=CODECS, validators=VALIDATORS,
                              writable=True, rebuild_projections=True) as store:
        assert store.view().get('run_control', 'current')['status'] == 'running'
        expected = 'waiting_for_design' if crash_boundary == 'before_commit' else 'design_blocked'
        assert boundary.status(store.view())['state'] == expected
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            monkeypatch.setattr(policy, 'decide', lambda *_: pytest.fail('The captured compile requires no new Policy request.'))
            state = loop.step(created_at=api.NOW, policy_model=policy)
            assert state['status'] == 'paused' and state['reason_code'] == 'stage_boundary_reached'
            assert not subject.calls and not store.view().references('subject_calls')
            assert boundary.status(store.view())['design']['execution_card_sha256'] == checkpoint['outputs']['execution_card_sha256']
            assert store.verify(incremental=True)['verdict'] == 'passed'
        finally:
            loop.research_context.close()


def test_checkpoint_preserves_only_the_same_current_released_design(preview_registry, ready_design, tmp_path, monkeypatch):
    with open_copy(ready_design, tmp_path/'released-source') as store:
        design = boundary.status(store.view())['design']
        release(store, execution_card_sha256=design['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW, reason='Original branch discussion.')
        before = store.head()
        original_oracle = boundary.oracle_diagnostic
        with monkeypatch.context() as live:
            live.setattr(boundary, 'oracle_diagnostic',
                         lambda card: dict(original_oracle(card), registry_sha256='b'*64))
            assert boundary.status(store.view())['state'] == 'released'
        # Replay under the frozen implementation still recomputes the v2 proof.
        assert store.verify()['verdict'] == 'passed'
        sources = cp.effective_sources(store.view())
        changes = cp.change_template(sources, sources)
        preview = cp.preview(store, changes, sources)
        assert not preview['inherited_controls']['stage_boundary']['release_reset']
        assert preview['inherited_controls']['stage_boundary']['reason'] == 'same_current_reviewed_design'
        monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
        restored = restore(store, preview, tmp_path/'new-branch', created_at=api.NOW)
        assert restored['new_model_calls'] == 0 and store.head() == before
    with AgentStateStoreV2.open(tmp_path/'new-branch', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert boundary.status(store.view())['state'] == 'released'
        boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
        assert not store.view().references('subject_calls')
        with monkeypatch.context() as live:
            live.setattr(boundary, 'oracle_diagnostic',
                         lambda card: dict(original_oracle(card), registry_sha256='c'*64))
            assert boundary.status(store.view())['state'] == 'released'
        assert store.verify()['verdict'] == 'passed'
        monkeypatch.setattr(boundary, 'oracle_diagnostic',
                            lambda card: dict(original_oracle(card), supported=False,
                                              reason='unsupported_metric_definition'))
        assert boundary.status(store.view())['state'] == 'design_blocked'
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])


def test_checkpoint_before_design_does_not_inherit_later_release(preview_registry, ready_design, tmp_path, monkeypatch):
    with open_copy(ready_design, tmp_path/'released-later') as store:
        design = boundary.status(store.view())['design']
        release(store, execution_card_sha256=design['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW, reason='Original later design discussion.')
        sources = cp.effective_sources(store.view())
        point = next(p for p in cp.list_checkpoints(store) if p['stage'] == 'atoms_reviewed')
        preview = cp.preview(store, cp.change_template(sources, sources), sources,
                             checkpoint_id=point['checkpoint_id'])
        snapshot = preview['inherited_controls']['stage_boundary']
        assert snapshot['release_reset'] and snapshot['reason'] == 'no_retained_design'
        monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
        restore(store, preview, tmp_path/'before-design', created_at=api.NOW)
    with AgentStateStoreV2.open(tmp_path/'before-design', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        assert boundary.status(store.view())['state'] == 'waiting_for_design'
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])


@pytest.mark.parametrize('binding', ['turn', 'invocation'])
def test_pending_collection_cannot_cross_unreleased_design(ready_design, tmp_path, monkeypatch, binding):
    from edara.agent.run_control import control_batch
    from edara.agent.turn_state import pending_turn
    from edara.agent.subject_api_skills import CAPABILITY

    path = tmp_path/'pending-collection'
    with open_copy(ready_design, path) as store:
        # Reproduce a captured collection action from a writer which had already
        # selected its next step. All state transitions retain the real validators.
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed',
                                                created_at=api.NOW))
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            from edara.agent.discovery_planning import prepare_discovery_batch
            for _ in range(4):
                turn = loop.select_next(created_at=api.NOW, policy_model=policy)
                assert turn['selected_action']['capability_id'] == CAPABILITY
                if turn['selected_action']['action_type'] == 'execute_skill':
                    break
                assert turn['selected_action']['action_type'] == 'propose_plan_delta'
                store.commit(store.head(), prepare_discovery_batch(store, turn, created_at=api.NOW))
            else:
                pytest.fail('No actual pending collection execution was selected.')
            turn_id = turn['turn_id']
            if binding == 'invocation':
                skill = loop.registry.resolve(CAPABILITY)
                def interrupted(_):
                    raise KeyboardInterrupt('Exit after collection invocation binding, before execution.')
                with monkeypatch.context() as patch:
                    patch.setattr(skill, 'execute', interrupted)
                    with pytest.raises(KeyboardInterrupt):
                        loop.execute_pending(created_at=api.NOW)
                assert store.view().reference('turn_invocations', turn_id) is not None
                # Even direct execution of a previously prepared Skill must hit
                # the Subject preparation gate before its port is invoked.
                with pytest.raises(boundary.StageBoundaryReached):
                    loop.execute_pending(created_at=api.NOW)
            saved_invocation = store.view().reference('turn_invocations', turn_id)
            assert not subject.calls and not store.view().references('subject_calls')
        finally:
            loop.research_context.close()
    with AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS,
                              writable=True, incremental_audit=True) as store:
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            monkeypatch.setattr(policy, 'decide', lambda *_: pytest.fail('Do not replace the captured collection action.'))
            state = loop.step(created_at=api.NOW, policy_model=policy)
            assert state['status'] == 'paused' and state['reason_code'] == 'stage_boundary_reached'
            assert pending_turn(store.view())['turn_id'] == turn_id
            assert store.view().reference('turn_invocations', turn_id) == saved_invocation
            assert not subject.calls and not store.view().references('subject_calls')
            paused = store.head()
            assert loop.resume(created_at=api.NOW, verify=False)['status'] == 'paused'
            assert store.head() == paused
            assert store.verify()['verdict'] == 'passed'
        finally:
            loop.research_context.close()


def test_reviewed_design_revision_requires_new_card_release(ready_design, tmp_path, monkeypatch):
    from edara.agent.native_proposal_state import derive_proposal_completion
    from edara.agent.research_revision import apply
    from edara.agent.store_v2 import ObjectRef

    with open_copy(ready_design, tmp_path/'revised-design') as store:
        original = boundary.status(store.view())['design']
        release(store, execution_card_sha256=original['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW,
                         reason='Discussion approved the original design only.')
        old_release = boundary.status(store.view())['control_ref']
        target = derive_proposal_completion(store.view())['material_refs']['experiment_plan']['sha256']
        submitted = apply(store, expected=store.head(), target=target,
                          instructions='Clarify the sample uncertainty without changing collection or the metric.',
                          created_at=api.NOW)
        monkeypatch.setattr(api, 'plan', native_plan)
        loop, policy, subject, transports = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            transports[0].delegate.experiment_extra['inconclusive_interpretation'] = (
                'The revised bounded design describes these observations without population inference.')
            policy.transport.preferred_prefix = 'node-' + submitted['request']['request_id']
            assert loop.resume(created_at=api.NOW, verify=False)['status'] == 'running'
            for _ in range(24):
                state = loop.step(created_at=api.NOW, policy_model=policy)
                assert not subject.calls and not store.view().references('subject_calls')
                if state['status'] == 'paused':
                    assert state['reason_code'] == 'stage_boundary_reached', state
                    break
            else:
                pytest.fail('The actual design revision did not return to its operator boundary.')
            current = boundary.status(store.view())['design']
            assert current['execution_card_sha256'] != original['execution_card_sha256']
            assert current['execution_id'] != original['execution_id']
            assert current['state_ref'] != original['state_ref']
            assert store.view().get('revision_outcomes', submitted['request']['request_id']) is not None
            assert store.read_blob(ObjectRef.parse(old_release))
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(), current['execution_card_sha256'])
            before = store.head()
            with pytest.raises(StateStoreError, match='current execution card'):
                release(store, execution_card_sha256=original['execution_card_sha256'],
                                 expected_state_ref=before, created_at=api.NOW,
                                 reason='The old card is not authorization for this revision.')
            assert store.head() == before
            assert loop.resume(created_at=api.NOW, verify=False)['status'] == 'paused'
            assert store.head() == before
            release(store, execution_card_sha256=current['execution_card_sha256'],
                             expected_state_ref=before, created_at=api.NOW,
                             reason='Discussion separately approved the revised design.')
            boundary.assert_subject_allowed(store.view(), current['execution_card_sha256'])
            assert store.view().get('run_control', 'current')['status'] == 'paused'
            assert not subject.calls and not store.view().references('subject_calls')
            assert store.verify()['verdict'] == 'passed'
        finally:
            loop.research_context.close()
