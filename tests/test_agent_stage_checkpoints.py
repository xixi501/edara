import copy
import json

import pytest

import runtime_fixture as fixture
from edara.agent import runtime, stage_checkpoints as cp
from edara.agent.execution_state import read_skill_executions
from edara.agent.store_v2 import StateRef, StateStoreError


@pytest.fixture(scope='module')
def frozen_atoms(tmp_path_factory):
    directory = tmp_path_factory.mktemp('stable-checkpoints')
    topic = directory/'topic.md'
    topic.write_text('Study bounded iterative correction.', encoding='utf-8')
    run = directory/'original'
    config = fixture.configuration('evidence-prefix')
    config.pop('model_call_recovery', None)  # Historical runs lacked this authorization.
    with runtime.create_run(run, topic_path=topic, config=config,
                            target='evidence-prefix', ports_builder=fixture.build_ports) as task:
        for _ in range(80):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            rows = cp.list_checkpoints(task.store)
            if rows and rows[-1]['stage'] == 'atoms_reviewed':
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('No stable atom checkpoint was produced.')
        # Simulate a later engineering failure. It must remain in the old run.
        task.loop.pause(created_at=runtime.now(), reason_code='engineering_failure',
                        diagnostic={'error_type': 'FixtureFailure', 'message': 'Fail after atom review.'})
        head = task.store.head()
    return run, head


def changed_report(store, *, impact='evidence_ready'):
    before = cp.list_checkpoints(store)[-1]['sources']
    after = dict(before, **{'agent/future_analysis_fix.py': 'a'*64})
    changes = cp.change_template(before, after)
    changes['changes'][0].update(invalidates_from=impact, reason='Synthetic later-stage fix.')
    return after, cp.preview(store, changes, after)


def test_negative_atom_review_is_a_stable_result(tmp_path, monkeypatch):
    from edara.agent.research_list import single_batch
    def reject(self, atom_set):
        return single_batch([dict(atom_id=item['atom_id'], verdict='rejected',
                                  reason_code='unsupported_source') for item in atom_set['atoms']],
                            None, fixture.r.ZERO_USAGE)
    monkeypatch.setattr(fixture.r.FakeAtomReviewer, 'review_atoms', reject)
    topic = tmp_path/'topic.md'
    topic.write_text('Study bounded iterative correction.', encoding='utf-8')
    with runtime.create_run(tmp_path/'negative-review', topic_path=topic,
                            config=fixture.configuration('evidence-prefix'), target='evidence-prefix',
                            ports_builder=fixture.build_ports) as task:
        for _ in range(80):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            points = cp.list_checkpoints(task.store)
            reviews = [row for row in read_skill_executions(task.store.view())
                       if row['skill_invocation']['capability_id'] == 'literature.atom.review']
            if reviews:
                assert points and points[-1]['stage'] == 'atoms_reviewed'
                point = points[-1]
                assert point['outputs']['accepted_count'] == 0
                review = task.store.view().get('research_artifacts', point['outputs']['atom_review_sha256'])
                assert review['status'] == 'revision_required'
                assert all(item['verdict'] == 'rejected' for item in review['items'])
                node = task.store.view().get('plan_nodes', reviews[-1]['skill_invocation']['plan_node_id'])
                assert node['node']['state'] == 'failed'
                assert changed_report(task.store)[1]['selected'] == point
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('The negative review was not preserved as a stable result.')


def test_restore_atom_checkpoint_skips_finished_prefix(frozen_atoms, tmp_path, monkeypatch):
    run, head = frozen_atoms
    with cp.open_checkpoint_source(run) as source:
        before, report = changed_report(source)
        assert report['selected']['stage'] == 'atoms_reviewed'
        monkeypatch.setattr(runtime, 'package_sources', lambda: before)
        result = cp.restore(source, report, tmp_path/'continued', created_at=runtime.now())
        assert source.head() == head
        assert result['new_model_calls'] == 0
        inherited = dict(source.view(StateRef.parse(report['selected']['state_ref'])).references('executions'))
    with runtime.resume_run(tmp_path/'continued', ports_builder=fixture.build_ports) as task:
        assert cp.execution_scope(task.store.view()) == result['branch_id']
        task.loop.step(created_at=runtime.now(), policy_model=task.policy)
        current = dict(task.store.view().references('executions'))
        assert all(current[k] == ref for k, ref in inherited.items())
        later = [e['skill_invocation']['capability_id'] for e in read_skill_executions(task.store.view())
                 if e['skill_invocation']['invocation_id'] not in inherited]
        assert not set(later) & {'literature.search', 'literature.pdf.parse', 'literature.passage.rank',
                                'literature.atom.plan', 'literature.atom.extract', 'literature.atom.review'}
        assert task.store.verify()['verdict'] == 'passed'


def test_changed_skill_registry_restores_and_resumes(tmp_path, monkeypatch):
    from edara.agent.research_evidence_skills import EvidenceRelationReviewSkill
    from edara.agent.skill_contracts import build_skill_spec
    from edara.agent import runtime_registration
    from edara.agent.research_evidence_contracts import (
        RESEARCH_ARTIFACT_COLLECTION_SCHEMA, RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
        build_research_artifact_collection,
    )

    current_codecs = runtime.CODECS
    legacy_codecs = tuple(codec for codec in current_codecs
                          if codec.schema != RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA)
    assert len(legacy_codecs) == len(current_codecs) - 1

    def legacy_ports(store, workspace, config, context):
        registry, policy, models, network = fixture.build_ports(store, workspace, config, context)
        # The first extraction has no gap, so its v3 and v5 execution is identical.
        # Keep the old persisted specification rather than editing any saved event.
        extraction = registry.resolve('evidence.statement.extract')
        body = {key: value for key, value in extraction.skill_spec.items()
                if key not in {'schema_version', 'skill_spec_id'}}
        extraction._spec = build_skill_spec(**dict(body, skill_version='v3'))
        relation = registry.resolve('evidence.relation.review')
        registry._skills['evidence.relation.review'] = EvidenceRelationReviewSkill(
            workspace, relation.reviewer, relation.reviewer_identity, native_gaps=False)
        return registry, policy, models, network

    topic = tmp_path/'topic.md'
    topic.write_text('Study bounded iterative correction.', encoding='utf-8')
    original = tmp_path/'old-skills'
    config = fixture.configuration('evidence-prefix')
    monkeypatch.setattr(runtime, 'CODECS', legacy_codecs)
    with runtime.create_run(original, topic_path=topic, config=config,
                            target='evidence-prefix', ports_builder=legacy_ports) as task:
        for _ in range(90):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            points = cp.list_checkpoints(task.store)
            if points and points[-1]['stage'] == 'statements_extracted':
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('No completed legacy extraction checkpoint was produced.')
        point = points[-1]
        extractions = [row for row in read_skill_executions(task.store.view())
                       if row['skill_invocation']['capability_id'] == 'evidence.statement.extract']
        assert len(extractions) == 1 and extractions[0]['skill_spec']['skill_version'] == 'v3'
        assert extractions[0]['skill_invocation']['inputs']['evidence_gap_sha256'] == '0'*64
        task.loop.pause(created_at=runtime.now(), reason_code='engineering_failure',
                        diagnostic={'error_type': 'FixtureFailure', 'message': 'Fail after statement extraction.'})
        head = task.store.head()

    monkeypatch.setattr(runtime, 'CODECS', current_codecs)
    # An additive codec does not authorize an implicit package or Skill migration.
    with monkeypatch.context() as different_source:
        different_source.setattr(runtime, 'package_sources', lambda: dict(
            point['sources'], **{'agent/codec_migration_fixture.py': 'c' * 64}))
        with pytest.raises(StateStoreError, match='original frozen package source'):
            runtime.resume_run(original, ports_builder=legacy_ports)
    # Ordinary resume cannot silently replace the original frozen registry.
    with pytest.raises(StateStoreError, match='frozen Skill specifications'):
        runtime.resume_run(original, ports_builder=fixture.build_ports)
    with cp.open_checkpoint_source(original) as source:
        assert source.head() == head
        new_sources = dict(point['sources'], **{'agent/skill_registry_fix.py': 'b'*64})
        change = cp.change_template(point['sources'], new_sources)
        change['changes'][0].update(invalidates_from='none',
            reason='Freeze the successor registry while retaining completed historical contracts.')
        report = cp.preview(source, change, new_sources, checkpoint_id=point['checkpoint_id'])
        assert report['selected'] == point
        specs = {row['capability_id']: row for row in report['new_skill_specs']}
        assert specs['evidence.statement.extract']['skill_version'] == 'v5'
        assert specs['evidence.relation.review']['skill_version'] == 'v4'
        monkeypatch.setattr(runtime, 'package_sources', lambda: new_sources)
        tampered = copy.deepcopy(report)
        tampered['new_skill_specs'][0]['skill_version'] = 'tampered'
        with pytest.raises(StateStoreError, match='preview changed'):
            cp.restore(source, tampered, tmp_path/'tampered', created_at=runtime.now())
        assert not (tmp_path/'tampered').exists()
        result = cp.restore(source, report, tmp_path/'new-skills', created_at=runtime.now())
        assert result['new_model_calls'] == 0 and source.head() == head
        assert result['prefix_audit']['verdict'] == result['audit']['verdict'] == 'passed'

    # A restored branch remains strict about its own registry as well.
    with pytest.raises(StateStoreError, match='frozen Skill specifications'):
        runtime.resume_run(tmp_path/'new-skills', ports_builder=legacy_ports)
    with runtime.resume_run(tmp_path/'new-skills', ports_builder=fixture.build_ports) as task:
        assert [skill.skill_spec for _, skill in sorted(task.loop.registry._skills.items())] == report['new_skill_specs']
        for _ in range(12):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            history = read_skill_executions(task.store.view())
            reviews = [row for row in history
                       if row['skill_invocation']['capability_id'] == 'evidence.relation.review']
            if reviews:
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('Restored extraction did not reach the new relation reviewer.')
        assert len(reviews) == 1 and reviews[0]['skill_spec']['skill_version'] == 'v4'
        assert reviews[0]['skill_result']['status'] == 'completed'
        assert [row for row in history
                if row['skill_invocation']['capability_id'] == 'evidence.statement.extract'] == extractions
        assert cp.execution_scope(task.store.view()) == result['branch_id']
        empty = build_research_artifact_collection(
            schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
            collection_kind='evidence_statements',
            source_sha256=extractions[0]['skill_invocation']['inputs']['evidence_plan_sha256'],
            items=[])
        empty_ref = task.store.put_object('research_artifact', empty)
        assert task.store.read_object(empty_ref) == empty
        continued_head = task.store.head()
        assert task.store.verify()['verdict'] == 'passed'

    # The child retains the source metadata and can persist the additive codec.
    with runtime.open_store(tmp_path/'new-skills') as reopened:
        assert reopened.head() == continued_head
        assert reopened.read_object(empty_ref) == empty
        assert reopened.opening_audit['verdict'] == 'passed'

    missing_legacy = tuple(codec for codec in current_codecs
                           if codec.schema != RESEARCH_ARTIFACT_COLLECTION_SCHEMA)
    with monkeypatch.context() as incompatible:
        incompatible.setattr(runtime, 'CODECS', missing_legacy)
        incompatible.setattr(runtime_registration, 'CODECS', missing_legacy)
        for opener, path in ((cp.open_checkpoint_source, original),
                             (runtime.open_store, tmp_path/'new-skills')):
            with pytest.raises(StateStoreError, match='Frozen codecs'):
                opener(path)


def test_impact_falls_back_and_unreviewed_changes_block(frozen_atoms):
    with cp.open_checkpoint_source(frozen_atoms[0]) as store:
        _, report = changed_report(store, impact='atoms_reviewed')
        assert report['selected']['stage'] == 'parsed'
        _, blocked = changed_report(store, impact='parsed')
        assert blocked['selected'] is None
        new, original = changed_report(store)
        incomplete = copy.deepcopy(original['changes'])
        incomplete['changes'][0]['reason'] = ''
        assert cp.preview(store, incomplete, new)['selected'] is None


def test_active_writer_blocks_restore_before_creating_directory(frozen_atoms, tmp_path, monkeypatch):
    with runtime.open_store(frozen_atoms[0], writable=True):
        with cp.open_checkpoint_source(frozen_atoms[0]) as source:
            new, report = changed_report(source)
            monkeypatch.setattr(runtime, 'package_sources', lambda: new)
            with pytest.raises(StateStoreError, match='writer lock'):
                cp.restore(source, report, tmp_path/'active-source', created_at=runtime.now())
            assert not (tmp_path/'active-source').exists()


def test_later_scientific_invalidation_prevents_resurrection(frozen_atoms, tmp_path, monkeypatch):
    from edara.agent.plan_state import read_plan, prepare_plan_updates
    from edara.agent.run_control import control_batch
    from edara.agent.store_v2 import CommitBatch
    with cp.open_checkpoint_source(frozen_atoms[0]) as source:
        new, report = changed_report(source)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        cp.restore(source, report, tmp_path/'revised', created_at=runtime.now())
    with runtime.open_store(tmp_path/'revised', writable=True) as store:
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed',
                                               created_at=runtime.now()))
        plan = read_plan(store.view())
        for node in plan['nodes']:
            if node['capability_id'] == 'literature.atom.review':
                node['state'] = 'invalidated'
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan['plan_id'],
                                       nodes=plan['nodes'], created_at=runtime.now())
        control = control_batch(store, status='paused', reason_code='fixture_scientific_revision',
                                created_at=runtime.now())
        store.commit(store.head(), CommitBatch((*updates, *control.updates), reason='fixture_scientific_revision'))
        fresh = cp.preview(store, report['changes'], new)
        assert fresh['selected']['stage'] == 'parsed'
        rejected = next(r for r in fresh['candidates'] if r['checkpoint']['stage'] == 'atoms_reviewed')
        assert not rejected['compatible'] and 'invalidated' in rejected['error']


def test_later_material_cycle_retains_prior_analysis_impact():
    class View:
        def references(self, collection):
            return [('earlier-analysis', 'analysis.primary.run'), ('later-parse', 'literature.pdf.parse')]
        def read_object(self, ref):
            return {'invocation': {'capability_id': ref}}
    through = cp.retained_through(View())
    assert through == 'analysis'
    changes = cp.change_template({}, {'agent/analysis.py': 'a'*64})
    changes['changes'][0].update(invalidates_from='analysis', reason='Correct the analysis implementation.')
    assert cp.check_changes(changes, {}, {'agent/analysis.py': 'a'*64}, through)
    assert not cp.check_changes(changes, {}, {'agent/analysis.py': 'a'*64}, 'data_collected')


def test_unknown_subject_suffix_blocks_continuation(frozen_atoms, monkeypatch):
    with cp.open_checkpoint_source(frozen_atoms[0]) as store:
        view = store.view
        head = view()
        class UnknownSubjectHead:
            def __getattr__(self, name): return getattr(head, name)
            def references(self, collection):
                return [('uncertain-subject', 'unknown-ref')] if collection == 'subject_calls' else head.references(collection)
            def read_object(self, ref):
                return {'phase': 'dispatched'} if ref == 'unknown-ref' else head.read_object(ref)
        monkeypatch.setattr(store, 'view', lambda reference=None: UnknownSubjectHead() if reference is None else view(reference))
        _, report = changed_report(store)
        assert report['selected'] is None
        assert report['unfinished_source_calls'][-1]['call_id'] == 'uncertain-subject'
        assert all('Unknown dispatched Subject' in row['error'] for row in report['candidates'])


def test_tampered_preview_refused_without_destination(frozen_atoms, tmp_path, monkeypatch):
    with cp.open_checkpoint_source(frozen_atoms[0]) as store:
        new, report = changed_report(store)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        report['selected']['outputs'] = {}
        with pytest.raises(StateStoreError, match='preview changed'):
            cp.restore(store, report, tmp_path/'bad', created_at=runtime.now())
        assert not (tmp_path/'bad').exists()


@pytest.mark.parametrize('boundary', ['before_commit', 'after_commit'])
def test_prefix_copy_failure_stays_nonresumable(frozen_atoms, tmp_path, monkeypatch, boundary):
    with cp.open_checkpoint_source(frozen_atoms[0]) as source:
        new, report = changed_report(source)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        if boundary == 'before_commit':
            original = cp.validate_continuation_transition
            def fail(view, batch):
                original(view, batch)
                if any(u.collection == 'checkpoint_continuations' for u in batch.updates):
                    raise StateStoreError('Injected interruption before handoff commit')
            monkeypatch.setattr(cp, 'validate_continuation_transition', fail)
        else:
            import edara.artifacts as artifacts
            original = artifacts.atomic_write_json
            def fail(path, value):
                if path.name == 'checkpoint-restored.json':
                    raise StateStoreError('Injected interruption after handoff commit')
                return original(path, value)
            monkeypatch.setattr(artifacts, 'atomic_write_json', fail)
        with pytest.raises(StateStoreError, match='Injected'):
            cp.restore(source, report, tmp_path/'partial', created_at=runtime.now())
    with pytest.raises(StateStoreError, match='incomplete'):
        runtime.open_store(tmp_path/'partial', writable=True)


def test_corrupt_inherited_blob_fails_full_replay(frozen_atoms, tmp_path, monkeypatch):
    from edara.agent.store_v2 import AgentStateStoreV2, ROOT_NAME
    original = AgentStateStoreV2.copy_prefix_for_replay
    def corrupt(store, destination, reference):
        original(store, destination, reference)
        blob = next((destination/ROOT_NAME/'blobs').iterdir())
        blob.write_bytes(b'injected corruption')
    with cp.open_checkpoint_source(frozen_atoms[0]) as source:
        new, report = changed_report(source)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        monkeypatch.setattr(AgentStateStoreV2, 'copy_prefix_for_replay', corrupt)
        with pytest.raises(StateStoreError):
            cp.restore(source, report, tmp_path/'corrupt', created_at=runtime.now())
        assert source.head() == frozen_atoms[1]
        assert (tmp_path/'corrupt/control/checkpoint-building.json').exists()


def test_repeated_restore_has_distinct_branch_without_copying_suffix(frozen_atoms, tmp_path, monkeypatch):
    with cp.open_checkpoint_source(frozen_atoms[0]) as source:
        new, report = changed_report(source)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        first = cp.restore(source, report, tmp_path/'one', created_at=runtime.now())
        second = cp.restore(source, report, tmp_path/'two', created_at=runtime.now())
        assert first['branch_id'] != second['branch_id']
        assert first['research_run_id'] == second['research_run_id'] == source.run_id
    with runtime.open_store(tmp_path/'one') as store:
        assert len(cp.continuations(store.view())) == 1
        assert store.view().get('run_control','current')['reason_code'] == 'checkpoint_restored'
        assert store.head().sequence == report['selected']['state_ref']['sequence'] + 1


def test_checkpoint_inherits_controls_added_after_the_retained_prefix(frozen_atoms, tmp_path, monkeypatch):
    from edara.agent import model_recovery, stage_boundary
    with cp.open_checkpoint_source(frozen_atoms[0]) as source:
        new, report = changed_report(source)
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        cp.restore(source, report, tmp_path/'authorized-source', created_at=runtime.now())
    with runtime.open_store(tmp_path/'authorized-source', writable=True) as source:
        assert model_recovery.policy(source.view()) is None
        model_recovery.enable_recovery(source, reason='Explicitly allow bounded network recovery.',
                                       expected_state_ref=source.head().as_dict(), created_at=runtime.now())
        stage_boundary.arm(source, created_at=runtime.now())
        before = source.head()
        fresh = cp.preview(source, report['changes'], new)
        assert fresh['selected']['state_ref']['sequence'] < before.sequence
        assert fresh['inherited_controls']['model_recovery'] is not None
        assert fresh['inherited_controls']['stage_boundary']['release_reset'] is True
        prefix = source.view(StateRef.parse(fresh['selected']['state_ref']))
        calls = dict(prefix.references('model_calls'))
        cp.restore(source, fresh, tmp_path/'authorized-child', created_at=runtime.now())
        assert source.head() == before
    with runtime.open_store(tmp_path/'authorized-child') as store:
        assert model_recovery.policy(store.view()) == model_recovery.AUTOMATIC_POLICY
        assert stage_boundary.status(store.view())['state'] == 'waiting_for_design'
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert dict(store.view().references('model_calls')) == calls
        assert store.verify()['verdict'] == 'passed'


def test_campaign_inherited_response_and_new_branch_charges_are_distinct(tmp_path):
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    from budget_fixture import _policy, BASE_URL, MODEL
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000),
                                  scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        ledger.bind_request('same-logical-call', 'a'*64)
        old = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        old_row = ledger.attempt_record(old)
        old_cost = ledger.report()['charged_cost_microusd']
    with CampaignLedger(binding, scope_id='branch', ancestor_scopes=['original']) as ledger:
        ledger.check_request(old_row, request_id='same-logical-call', request_sha256='a'*64)
        assert ledger.report()['charged_cost_microusd'] == old_cost
        ledger.bind_request('same-logical-call', 'b'*64)
        new = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        assert new.reservation_id != old.reservation_id
        assert ledger.report()['charged_cost_microusd'] > old_cost
        with pytest.raises(StateStoreError, match='another campaign'):
            ledger.check_request(old_row, request_id='same-logical-call', request_sha256='b'*64)


def test_all_five_boundaries_and_data_restore_without_subject_calls(tmp_path, monkeypatch):
    import api_research_fixture as api
    from edara.agent.store_v2 import AgentStateStoreV2
    source_path = tmp_path/'collected'
    with api.open_store(source_path,
            source_manifest={'runtime_schema':'edara.agent-runtime/v1', 'package_sources':runtime.package_sources()}) as store:
        codecs, validators = tuple(store._codecs.values()), store._validators
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler')
        synthetic_specs = [skill.skill_spec for _, skill in sorted(loop.registry._skills.items())]
        monkeypatch.setattr(runtime, 'skill_specs', lambda config: synthetic_specs)
        monkeypatch.setattr(cp, 'effective_skill_specs', lambda view: synthetic_specs)
        try:
            for _ in range(180):
                status = loop.step(created_at=api.NOW, policy_model=policy)
                rows = cp.list_checkpoints(store)
                if rows and rows[-1]['stage'] == 'data_collected':
                    break
                assert status['status'] == 'running', status
            else:
                pytest.fail('No complete data checkpoint was reached.')
            assert set(r['stage'] for r in rows) == set(cp.STAGES) | set(cp.PROCESSING_BOUNDARIES.values())
            assert subject.calls
            collection_sha = rows[-1]['outputs']['collection_sha256']
            response_refs = dict(store.view().references('subject_calls'))
            loop.pause(created_at=api.NOW)
            new_sources = dict(runtime.package_sources(), **{'agent/analysis_fix.py':'c'*64})
            change = cp.change_template(rows[-1]['sources'], new_sources)
            change['changes'][0].update(invalidates_from='analysis', reason='Only analysis after complete collection changes.')
            report = cp.preview(store, change, new_sources)
            monkeypatch.setattr(runtime, 'package_sources', lambda: new_sources)
            cp.restore(store, report, tmp_path/'analysis-retry', created_at=api.NOW)
        finally:
            loop.research_context.close()
    with AgentStateStoreV2.open(tmp_path/'analysis-retry', codecs=codecs, validators=validators, writable=True) as store:
        loop, policy, subject, _ = api.setup(store, tmp_path/'unused-compiler', initialize=False)
        try:
            loop.resume(created_at=api.NOW)
            for _ in range(8):
                status = loop.step(created_at=api.NOW, policy_model=policy)
                new = [e for e in read_skill_executions(store.view())
                       if e['skill_invocation']['source_state_ref']['sequence'] > report['selected']['state_ref']['sequence']]
                if new:
                    assert new[0]['skill_invocation']['capability_id'].startswith('analysis.')
                    break
                assert status['status'] == 'running', status
            else:
                pytest.fail('Restored data did not reach analysis.')
            assert not subject.calls
            assert dict(store.view().references('subject_calls')) == response_refs
            assert store.view().reference('research_artifacts', collection_sha) is not None
            assert store.verify()['verdict'] == 'passed'
        finally:
            loop.research_context.close()


def test_checkpoint_preserves_consumed_replacement_chain(tmp_path, monkeypatch):
    from edara.agent import model_recovery as recovery, stage_boundary
    from edara.agent.model_budget_state import model_budget_usage
    from edara.errors import LLMError
    original = fixture.c.PolicyTransport.obtain
    interrupted = []
    root_request = None

    def obtain(self, identifier):
        nonlocal root_request
        call = self.journal.latest(identifier)
        if root_request is None:
            root_request = call['request_ref']
        if call['phase'] == 'prepared' and call['request_ref'] == root_request and len(interrupted) < 2:
            self.journal.dispatch(call['call_id'])
            interrupted.append(call['call_id'])
            recovery.record_interruption(self.journal.store, dict(
                call_id=call['call_id'], request_ref=call['request_ref'], status='interrupted',
                model_request_write_started=True, phase='body', http_status=200,
                errors=[{'type': 'ConnectionResetError', 'errno': 10054}],
                partial_response_base64=None, received_bytes=0, received_sha256='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'), clock=lambda: 0)
            raise LLMError('Injected network interruption before the stable checkpoint') from ConnectionResetError()
        return original(self, call['call_id'])

    monkeypatch.setattr(fixture.c.PolicyTransport, 'obtain', obtain)
    topic = tmp_path/'topic.md'
    topic.write_text('Study bounded iterative correction.', encoding='utf-8')
    with runtime.create_run(tmp_path/'original', topic_path=topic,
                            config=fixture.configuration('evidence-prefix'), target='evidence-prefix',
                            ports_builder=fixture.build_ports) as task:
        for _ in range(100):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            points = cp.list_checkpoints(task.store)
            if points and points[-1]['stage'] == 'atoms_reviewed':
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('No atom checkpoint after the bounded replacements.')
        assert len(interrupted) == 2
        point = points[-1]
        prefix = task.store.view(StateRef.parse(point['state_ref']))
        calls = dict(prefix.references('model_calls'))
        chain = [prefix.read_object(ref) for _, ref in calls.items()
                 if prefix.read_object(ref)['request_ref'] == root_request]
        assert sorted(row.get('retry', {}).get('index', 0) for row in chain) == [0, 1, 2]
        assert sum(row['phase'] == 'committed' for row in chain) == 1
        assert sum(row['phase'] == 'dispatched' for row in chain) == 2
        usage = model_budget_usage(prefix)
        # This suffix Policy request must stay solely in the parent.
        for _ in range(4):
            task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            if len(task.store.view().references('model_calls')) > len(calls):
                break
        task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        stage_boundary.arm(task.store, created_at=runtime.now())
        assert len(task.store.view().references('model_calls')) > len(calls)
    with cp.open_checkpoint_source(tmp_path/'original') as source:
        new, preview = changed_report(source)
        assert preview['selected']['state_ref'] == point['state_ref']
        before = source.head()
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        cp.restore(source, preview, tmp_path/'continued', created_at=runtime.now())
        assert source.head() == before
    with runtime.open_store(tmp_path/'continued', writable=True) as child:
        assert dict(child.view().references('model_calls')) == calls
        assert model_budget_usage(child.view()) == usage
        assert child.view().get('run_control', 'current')['status'] == 'paused'
        assert stage_boundary.status(child.view())['state'] == 'waiting_for_design'
        assert recovery.policy(child.view()) == recovery.AUTOMATIC_POLICY
        head = child.head()
        latest = recovery.latest_call(child.view(), interrupted[0])
        assert latest['retry']['index'] == 2 and latest['phase'] == 'committed'
        assert latest['request_ref'] == root_request
        assert child.head() == head
        assert child.verify()['verdict'] == 'passed'
