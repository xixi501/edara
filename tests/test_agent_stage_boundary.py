import shutil

import pytest

import api_research_fixture as api
from test_api_analysis import native_plan
from edara.agent import runtime, stage_boundary as boundary, stage_checkpoints as cp
from edara.agent.runtime_registration import CODECS, VALIDATORS
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateStoreError

CODECS = tuple({(codec.kind, codec.schema): codec for codec in (*CODECS, *api.native.CODECS)}.values())


@pytest.fixture(scope='module')
def ready_design(tmp_path_factory):
    directory = tmp_path_factory.mktemp('stage-boundary-design')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(api, 'plan', native_plan)
        with api.open_store(directory/'source', source_manifest={
                'runtime_schema': 'edara.agent-runtime/v1', 'package_sources': runtime.package_sources()}) as store:
            loop, policy, subject, _ = api.setup(store, directory/'unused-compiler')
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
    return directory/'source'


def open_copy(source, destination):
    shutil.copytree(source, destination)
    return AgentStateStoreV2.open(destination, codecs=CODECS, validators=VALIDATORS,
                                  writable=True, incremental_audit=True)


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
def test_explicit_release_binds_design_and_allows_collection(ready_design, tmp_path, monkeypatch, current_oracle_supported):
    with open_copy(ready_design, tmp_path/'released') as store:
        before = store.head()
        design = boundary.status(store.view())['design']
        with pytest.raises(StateStoreError, match='current execution card'):
            boundary.release(store, execution_card_sha256='a'*64, expected_state_ref=before,
                             created_at=api.NOW, reason='Review complete.')
        assert store.head() == before
        result = boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
                                  expected_state_ref=before, created_at=api.NOW, reason='Review complete.')
        assert result['state'] == 'released'
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        with pytest.raises(StateStoreError, match='state changed'):
            boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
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
                monkeypatch.setattr(boundary, 'oracle_diagnostic',
                                    lambda card: dict(original_oracle(card), supported=False,
                                                      reason='unsupported_metric_definition'))
                # The new limitation blocks future work without invalidating lawful past collection.
                assert boundary.status(store.view())['state'] == 'awaiting_release'
                assert store.verify()['verdict'] == 'passed'
                with pytest.raises(boundary.StageBoundaryReached):
                    boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
            sources = cp.effective_sources(store.view())
            preview = cp.preview(store, cp.change_template(sources, sources), sources)
            assert preview['selected']['stage'] == 'data_collected'
            assert preview['inherited_controls']['stage_boundary']['release_reset'] is not current_oracle_supported
            monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
            cp.restore(store, preview, tmp_path/'analysis-continuation', created_at=api.NOW)
            assert store.verify(incremental=True)['verdict'] == 'passed'
        finally:
            loop.research_context.close()
    with AgentStateStoreV2.open(tmp_path/'analysis-continuation', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        expected = 'released' if current_oracle_supported else 'awaiting_release'
        assert boundary.status(store.view())['state'] == expected
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert len(store.view().references('subject_calls')) == 2
        if not current_oracle_supported:
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
            with pytest.raises(StateStoreError, match='Analysis capability'):
                boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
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
            boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
                             expected_state_ref=before, created_at=api.NOW, reason='Cannot override science.')
        assert store.head() == before and not store.view().references('subject_calls')
        monkeypatch.setattr(boundary, 'oracle_diagnostic', original)


@pytest.mark.parametrize('invalidated_capability', ['proposal.execution_card.compile', 'proposal.design.review'])
def test_invalidated_design_does_not_reuse_its_release(ready_design, tmp_path, invalidated_capability):
    from edara.agent.plan_state import read_plan, prepare_plan_updates
    with open_copy(ready_design, tmp_path/'invalidated') as store:
        design = boundary.status(store.view())['design']
        boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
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


def test_crash_after_compile_is_caught_before_policy(ready_design, tmp_path, monkeypatch):
    # Copy only the science completion prefix, omitting the later pause record.
    with AgentStateStoreV2.open(ready_design, codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as source:
        checkpoint = cp.list_checkpoints(source)[-1]
        from edara.agent.store_v2 import StateRef
        source.copy_prefix_for_replay(tmp_path/'compile-crash', StateRef.parse(checkpoint['state_ref']))
    with AgentStateStoreV2.open(tmp_path/'compile-crash', codecs=CODECS, validators=VALIDATORS,
                              writable=True, rebuild_projections=True) as store:
        assert store.view().get('run_control', 'current')['status'] == 'running'
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            monkeypatch.setattr(policy, 'decide', lambda *_: pytest.fail('No post-design Policy request is allowed.'))
            state = loop.step(created_at=api.NOW, policy_model=policy)
            assert state['status'] == 'paused' and state['reason_code'] == 'stage_boundary_reached'
            assert not subject.calls
            assert store.verify(incremental=True)['verdict'] == 'passed'
        finally:
            loop.research_context.close()


def test_checkpoint_preserves_only_the_same_current_released_design(ready_design, tmp_path, monkeypatch):
    with open_copy(ready_design, tmp_path/'released-source') as store:
        design = boundary.status(store.view())['design']
        boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW, reason='Original branch discussion.')
        before = store.head()
        original_oracle = boundary.oracle_diagnostic
        monkeypatch.setattr(boundary, 'oracle_diagnostic',
                            lambda card: dict(original_oracle(card), registry_sha256='b'*64))
        # An improved reference-case registry is a new diagnostic, not a new design.
        assert store.verify()['verdict'] == 'passed'
        sources = cp.effective_sources(store.view())
        changes = cp.change_template(sources, sources)
        preview = cp.preview(store, changes, sources)
        assert not preview['inherited_controls']['stage_boundary']['release_reset']
        assert preview['inherited_controls']['stage_boundary']['reason'] == 'same_current_reviewed_design'
        monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
        restored = cp.restore(store, preview, tmp_path/'new-branch', created_at=api.NOW)
        assert restored['new_model_calls'] == 0 and store.head() == before
    with AgentStateStoreV2.open(tmp_path/'new-branch', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert boundary.status(store.view())['state'] == 'released'
        boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
        assert not store.view().references('subject_calls')
        monkeypatch.setattr(boundary, 'oracle_diagnostic',
                            lambda card: dict(original_oracle(card), registry_sha256='c'*64))
        assert store.verify()['verdict'] == 'passed'
        assert boundary.status(store.view())['state'] == 'released'
        monkeypatch.setattr(boundary, 'oracle_diagnostic',
                            lambda card: dict(original_oracle(card), supported=False,
                                              reason='unsupported_metric_definition'))
        assert boundary.status(store.view())['state'] == 'awaiting_release'
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])


def test_checkpoint_before_design_does_not_inherit_later_release(ready_design, tmp_path, monkeypatch):
    with open_copy(ready_design, tmp_path/'released-later') as store:
        design = boundary.status(store.view())['design']
        boundary.release(store, execution_card_sha256=design['execution_card_sha256'],
                         expected_state_ref=store.head(), created_at=api.NOW, reason='Original later design discussion.')
        sources = cp.effective_sources(store.view())
        point = next(p for p in cp.list_checkpoints(store) if p['stage'] == 'atoms_reviewed')
        preview = cp.preview(store, cp.change_template(sources, sources), sources,
                             checkpoint_id=point['checkpoint_id'])
        snapshot = preview['inherited_controls']['stage_boundary']
        assert snapshot['release_reset'] and snapshot['reason'] == 'no_retained_design'
        monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
        cp.restore(store, preview, tmp_path/'before-design', created_at=api.NOW)
    with AgentStateStoreV2.open(tmp_path/'before-design', codecs=CODECS, validators=VALIDATORS,
                              incremental_audit=True) as store:
        assert boundary.status(store.view())['state'] == 'waiting_for_design'
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(), design['execution_card_sha256'])
