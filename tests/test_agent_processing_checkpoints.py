"""Processing checkpoints preserve results without declaring scientific sufficiency."""
from copy import deepcopy

import pytest

import runtime_fixture as fixture
from edara.agent import model_recovery, runtime, stage_boundary, stage_checkpoints as cp
from edara.agent.evidence_planning import current_gap_sha256
from edara.agent.execution_state import read_skill_execution, read_skill_executions
from edara.agent.model_budget_state import model_budget_usage
from edara.agent.native_routing import native_routing_context
from edara.agent.store_v2 import StateRef, StateStoreError, digest


@pytest.fixture(scope='module')
def processing_prefix(tmp_path_factory):
    directory = tmp_path_factory.mktemp('processing-checkpoints')
    topic = directory / 'topic.md'
    topic.write_text('Study bounded iterative correction.', encoding='utf-8')
    source = directory / 'source'
    config = fixture.configuration('evidence-prefix')
    config.pop('model_call_recovery', None)

    def ports(*args):
        registry, policy, models, network = fixture.build_ports(*args)
        registry.resolve('evidence.relation.review').reviewer.insufficient = True
        return registry, policy, models, network

    gap = None
    query_count_at_gap = search_count_at_gap = None
    with runtime.create_run(source, topic_path=topic, config=config,
            target='evidence-prefix', ports_builder=ports) as task:
        def choose_supplement(view, default):
            if gap is None:
                return default
            done = read_skill_executions(task.store.view())
            counts = lambda capability: sum(r['skill_invocation']['capability_id'] == capability for r in done)
            capability = ('literature.query.plan' if counts('literature.query.plan') == query_count_at_gap
                          else 'literature.search' if counts('literature.search') == search_count_at_gap else None)
            return next((a for a in view['legal_actions'] if a['capability_id'] == capability), default)

        task.policy.transport.choose_action = choose_supplement
        for _ in range(120):
            status = task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            rows = read_skill_executions(task.store.view())
            statements = [r for r in rows if r['skill_invocation']['capability_id'] == 'evidence.statement.extract'
                          and r['skill_result']['status'] == 'completed']
            if gap is None:
                gap = current_gap_sha256(native_routing_context(task.store.view()))
                if gap is not None:
                    query_count_at_gap = sum(r['skill_invocation']['capability_id'] == 'literature.query.plan' for r in rows)
                    search_count_at_gap = sum(r['skill_invocation']['capability_id'] == 'literature.search' for r in rows)
            if len(statements) == 2:
                point = cp.descriptor(task.store.view(), statements[-1]['skill_invocation']['invocation_id'])
                break
            assert status['status'] == 'running', status
        else:
            pytest.fail('The complete supplemental statement boundary was not reached.')
        assert gap is not None
        assert sum(r['skill_invocation']['capability_id'] == 'literature.search' for r in rows) > search_count_at_gap
        # A later saved but unconsumed response must not enter the retained prefix.
        reviewer = task.loop.registry.resolve('evidence.relation.review').reviewer
        reviewer.model.transport.interrupt = True
        with pytest.raises(InterruptedError, match='durable Reviewer response'):
            task.loop.step(created_at=runtime.now(), policy_model=task.policy)
        task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        model_recovery.enable_recovery(task.store, reason='Fixture recovery authorization.',
                                       expected_state_ref=task.store.head().as_dict(), created_at=runtime.now())
        stage_boundary.arm(task.store, created_at=runtime.now())
        assert task.store.verify()['verdict'] == 'passed'
        head = task.store.head()
    return source, point, gap, head


def _report(store, *, impact='none', checkpoint=None):
    old = cp.list_checkpoints(store)[-1]['sources']
    new = dict(old, **{'agent/checkpoint_fixture_fix.py': 'a' * 64})
    change = cp.change_template(old, new)
    change['changes'][0].update(invalidates_from=impact, reason='Explicit fixture compatibility assessment.')
    return new, cp.preview(store, change, new, checkpoint_id=checkpoint)


def test_v2_discovery_preserves_legacy_descriptors_and_scientific_gap(processing_prefix):
    path, point, gap, _ = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        rows = cp.list_checkpoints(store)
        legacy = [r for r in rows if r['stage'] in cp.STAGES]
        assert legacy
        for row in legacy:
            body = {k: v for k, v in row.items() if k != 'checkpoint_id'}
            body['schema_version'] = 'edara.stage-checkpoint/v1'
            assert row['schema_version'] == body['schema_version']
            assert row['checkpoint_id'] == 'checkpoint-' + digest(body)
            assert row['retained_through'] in cp.IMPACT_STAGES
        assert cp.STAGES == ('parsed', 'atoms_reviewed', 'evidence_ready', 'design_ready', 'data_collected')
        newer = [r for r in rows if r['schema_version'] == 'edara.stage-checkpoint/v2']
        assert {r['stage'] for r in newer} == {'statements_extracted', 'relation_graph_built'}
        assert all(r['retained_through'] == 'evidence_ready' for r in newer)
        graph = next(r for r in newer if r['stage'] == 'relation_graph_built')
        assert graph['outputs']['accepted_relation_count'] == 0
        retained = store.view(StateRef.parse(point['state_ref']))
        assert current_gap_sha256(native_routing_context(retained)) == gap
        assert not any(r['stage'] == 'evidence_ready' for r in rows)
        # The existing negative review remains an immutable insufficient relation.
        artifact = retained.get('research_artifacts', graph['outputs']['evidence_graph_sha256'])
        assert artifact['insufficient_relation_sha256'] and not artifact['accepted_relation_sha256']


def test_restore_processing_prefix_keeps_rejection_controls_and_budget(processing_prefix, tmp_path, monkeypatch):
    path, point, gap, head = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        prefix = store.view(StateRef.parse(point['state_ref']))
        preserved = {name: dict(prefix.references(name)) for name in
                     ('research_artifacts', 'executions', 'model_calls', 'network_operations', 'plan_nodes', 'evidence')}
        usage = model_budget_usage(prefix)
        assert len(store.view().references('model_calls')) > len(preserved['model_calls'])
        new, report = _report(store, checkpoint=point['checkpoint_id'])
        assert report['selected'] == point
        assert report['inherited_controls']['model_recovery'] is not None
        assert report['inherited_controls']['stage_boundary'] is not None
        monkeypatch.setattr(runtime, 'package_sources', lambda: new)
        result = cp.restore(store, report, tmp_path / 'continued', created_at=runtime.now())
        assert store.head() == head and result['new_model_calls'] == 0
    with runtime.open_store(tmp_path / 'continued') as child:
        view = child.view()
        assert all(dict(view.references(name)) == rows for name, rows in preserved.items())
        assert current_gap_sha256(native_routing_context(view)) == gap
        assert model_budget_usage(view) == usage
        assert model_recovery.policy(view) == model_recovery.AUTOMATIC_POLICY
        assert stage_boundary.status(view)['state'] == 'waiting_for_design'
        assert view.get('run_control', 'current')['status'] == 'paused'
        assert not view.references('subject_calls')
        assert child.verify()['verdict'] == 'passed'


def test_processing_impact_is_not_lowered(processing_prefix):
    path, point, _, _ = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        _, report = _report(store, impact='evidence_ready', checkpoint=point['checkpoint_id'])
        assert report['selected'] is None
        selected = next(r for r in report['candidates'] if r['checkpoint']['checkpoint_id'] == point['checkpoint_id'])
        assert not selected['compatible'] and selected['invalidated_by']


def test_partial_execution_and_later_quiet_event_are_not_processing_points(processing_prefix):
    path, point, _, _ = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        completed = store.view(StateRef.parse(point['state_ref']))
        row = read_skill_execution(completed, completed.reference('executions', point['execution_id']))
        before = store.view(StateRef.parse(row['skill_invocation']['source_state_ref']))
        with pytest.raises(StateStoreError, match='producer is unavailable'):
            cp.descriptor(before, point['execution_id'])
        class LaterQuietView:
            state_ref = store.head()
            def __getattr__(self, name):
                return getattr(completed, name)
        assert cp.quiet(LaterQuietView())
        with pytest.raises(StateStoreError, match='exact stage completion'):
            cp.descriptor(LaterQuietView(), point['execution_id'])


@pytest.mark.parametrize('phase', ['prepared', 'received', 'dispatched'])
def test_processing_point_rejects_unconsumed_call(processing_prefix, phase):
    path, point, _, _ = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        fixed = store.view(StateRef.parse(point['state_ref']))
        _, call_ref = fixed.references('model_calls')[0]
        class UnconsumedView:
            def __getattr__(self, name):
                return getattr(fixed, name)
            def read_object(self, ref):
                row = fixed.read_object(ref)
                return dict(row, phase=phase) if ref == call_ref else row
        with pytest.raises(StateStoreError, match='quiet stage boundary'):
            cp.descriptor(UnconsumedView(), point['execution_id'])


def test_processing_point_cannot_resurrect_later_invalidation(processing_prefix, monkeypatch):
    path, point, _, _ = processing_prefix
    with cp.open_checkpoint_source(path) as store:
        original = store.view
        head = original()
        fixed = original(StateRef.parse(point['state_ref']))
        node = read_skill_execution(fixed, fixed.reference('executions', point['execution_id']))['skill_invocation']['plan_node_id']
        class InvalidatedHead:
            def __getattr__(self, name):
                return getattr(head, name)
            def get(self, collection, key):
                value = head.get(collection, key)
                if collection == 'plan_nodes' and key == node:
                    value = deepcopy(value)
                    value['node']['state'] = 'invalidated'
                return value
        monkeypatch.setattr(store, 'view', lambda reference=None: InvalidatedHead() if reference is None else original(reference))
        _, report = _report(store, checkpoint=point['checkpoint_id'])
        assert report['selected'] is None
        candidate = next(r for r in report['candidates'] if r['checkpoint']['checkpoint_id'] == point['checkpoint_id'])
        assert not candidate['compatible'] and 'invalidated' in candidate['error']

@pytest.mark.parametrize('capability', tuple(cp.PROCESSING_BOUNDARIES))
def test_processing_boundary_retains_previous_analysis_impact(capability):
    class View:
        def references(self, collection):
            return [('earlier-analysis', 'analysis.primary.run'), ('later-processing', capability)]
        def read_object(self, ref):
            return {'invocation': {'capability_id': ref}}
    through = cp.retained_through(View())
    assert through == 'analysis'
    changes = cp.change_template({}, {'agent/analysis.py': 'a' * 64})
    changes['changes'][0].update(invalidates_from='analysis', reason='Correct an earlier retained analysis.')
    assert cp.check_changes(changes, {}, {'agent/analysis.py': 'a' * 64}, through)
