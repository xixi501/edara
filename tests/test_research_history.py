import json

import pytest

from edara.agent.research_history import diff_report, explain_report, history_report, execution_impact
from edara.agent.store_v2 import StateStoreError
from test_agent_store_v2 import create, put


def test_reports_are_fixed_readonly_and_exclude_uncommitted_objects(tmp_path):
    with create(tmp_path) as store:
        first, original = put(store, 1, text='original')
        second, latest = put(store, 2, text='latest')
        uncommitted = store.put_object('record', dict(schema_version='fixture.record/v1',
                                                    number=3, text='orphan'))
        report = history_report(store, first)
        assert report['state_ref'] == first.as_dict()
        assert latest.sha256 not in json.dumps(report)
        assert uncommitted.sha256 not in json.dumps(history_report(store))
        assert diff_report(store, first, second)['changes'] == [dict(
            collection='records', key='one', before=original.as_dict(),
            after=latest.as_dict(), net_changed=True)]
        assert explain_report(store, original.sha256, first)['artifact_ref'] == original.as_dict()
        for sha in (latest.sha256, uncommitted.sha256):
            with pytest.raises(StateStoreError, match='not committed'):
                explain_report(store, sha, first)
        assert store.head() == second
        from edara.agent.research_history import render_report
        text = render_report(report)
        assert 'Commit ' in text and 'records/one' in text
        assert latest.sha256 not in text and original.sha256 in text


def test_impact_preserves_distinct_executions_and_unrelated_work(monkeypatch):
    from edara.agent import research_history
    records = [dict(invocation_id='first', input_versions={'input': ['a']}, outputs=['b']),
               dict(invocation_id='repeat', input_versions={'input': ['a']}, outputs=['b']),
               dict(invocation_id='downstream', input_versions={'input': ['b']}, outputs=['c']),
               dict(invocation_id='unrelated', input_versions={'input': ['x']}, outputs=['y'])]
    monkeypatch.setattr(research_history, 'execution_provenance', lambda view: records)
    result = execution_impact(None, ['a'])
    assert result['affected_artifacts'] == ['b', 'c']
    assert [item['invocation_id'] for item in result['affected_executions']] == ['first', 'repeat', 'downstream']
    assert result['unaffected_executions'] == ['unrelated']


def test_history_cli_never_creates_model_ports(tmp_path, monkeypatch, capsys):
    from edara.agent import cli, runtime
    from test_agent_store_v2 import reopen
    with create(tmp_path) as store:
        old, artifact = put(store, 1)
        head, _ = put(store, 2)
    monkeypatch.setattr(runtime, 'open_store', lambda *args, **kwargs: reopen(tmp_path, audit_on_open=False))
    def forbidden(*args, **kwargs):
        raise AssertionError('Historical reads cannot construct model ports.')
    monkeypatch.setattr(runtime, 'build_live_ports', forbidden)
    for command, extra in [('history', []), ('diff', ['--from-ref', json.dumps(old.as_dict())]),
                           ('explain', ['--artifact', artifact.sha256])]:
        assert cli.main(['research', command, '--run-dir', str(tmp_path),
                         '--state-ref', json.dumps(head.as_dict()), *extra]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report.get('state_ref', report.get('to_ref')) == head.as_dict()


def test_provenance_reads_persisted_execution_and_fixed_node_state(tmp_path):
    from test_agent_execution_state import fixture, invocation, STAMP
    from edara.agent.execution_state import prepare_skill, commit_skill_execution
    from edara.agent.plan_state import prepare_plan_updates
    from edara.agent.store_v2 import CommitBatch
    from edara.agent.research_history import execution_provenance
    store, skill, nodes = fixture(tmp_path)
    with store:
        call = invocation(store, skill)
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
        result = skill.execute(call)
        committed = commit_skill_execution(store, prepared_ref=prepared, result=result,
                                           expected_head=store.head())
        nodes[0]['state'] = 'invalidated'
        store.commit(store.head(), CommitBatch(prepare_plan_updates(store,
            expected_head=store.head(), plan_id='plan-fixture', nodes=nodes, created_at=STAMP)))
        historical = execution_provenance(store.view(committed))[0]
        assert historical['execution_status'] == result['status']
        assert historical['scientific_outcome'] == result['outcome']
        assert historical['usage'] == result['usage']
        assert historical['input_versions'] == {'subject_sha256': ['1' * 64]}
        assert historical['applicability'] == 'ready'
        assert execution_provenance(store.view())[0]['applicability'] == 'invalidated'


def test_revision_impact_uses_executed_inputs_and_queued_dependencies():
    from edara.agent.research_impact import revision_impact
    from test_joint_proposal_control import execution, plan_node
    nodes = {n['node_id']: n for n in [plan_node('producer', 'design'),
        plan_node('consumer', 'review', ['producer']),
        plan_node('unrelated', 'review', ['producer']),
        plan_node('queued', 'export', ['consumer'])]}
    nodes['queued']['state'] = 'pending'
    executions = [execution('producer', 'design', {'plan_sha256': 'a'}),
        execution('consumer', 'review', {'review_sha256': 'b'}, {'plan_sha256': 'a'}),
        execution('unrelated', 'review', {'review_sha256': 'd'}, {'plan_sha256': 'c'})]
    impact = revision_impact(executions, nodes, ['a'])
    assert impact['invalidated_nodes'] == ['consumer', 'producer', 'queued']
    assert impact['affected_artifacts'] == ['b']


def test_final_invalidation_preserves_completed_unrelated_input_bindings():
    from edara.agent.research_impact import revision_impact, invalidate_pending_dependencies
    from edara.agent.contracts import validate_plan_nodes
    from test_joint_proposal_control import execution, plan_node
    nodes = {n['node_id']: n for n in [plan_node('producer', 'design'),
        plan_node('consumer', 'review', ['producer']),
        plan_node('unrelated', 'review', ['producer']),
        plan_node('queued', 'export', ['consumer'])]}
    nodes['producer']['state'] = 'invalidated'
    nodes['queued']['state'] = 'pending'
    history = [execution('producer', 'design', {'plan_sha256': 'a'}),
        execution('consumer', 'review', {'review_sha256': 'b'}, {'plan_sha256': 'a'}),
        execution('unrelated', 'review', {'review_sha256': 'd'}, {'plan_sha256': 'c'})]
    for key in revision_impact(history, nodes, ['a'])['invalidated_nodes']:
        nodes[key]['state'] = 'invalidated'
    invalidate_pending_dependencies(nodes)
    assert nodes['consumer']['state'] == nodes['queued']['state'] == 'invalidated'
    assert nodes['unrelated']['state'] == 'verified'
    validate_plan_nodes([dict(node, compatibility_stage_hint=None, legacy_step_id=None)
                         for node in nodes.values()])


def test_impact_does_not_invalidate_passthrough_inputs():
    from edara.agent.research_impact import artifact_impact
    records = [dict(invocation_id='revision', input_versions={'input': ['old', 'unchanged']},
                    outputs=['new', 'unchanged']),
               dict(invocation_id='unrelated', input_versions={'input': ['unchanged']}, outputs=['other'])]
    impact = artifact_impact(records, ['old'])
    assert impact['affected_artifacts'] == ['new']
    assert impact['unaffected_executions'] == ['unrelated']


def test_revision_impact_keeps_equal_content_from_independent_execution():
    from edara.agent.research_impact import revision_impact
    from test_joint_proposal_control import execution, plan_node

    nodes = {n['node_id']: n for n in [
        plan_node('first', 'design'), plan_node('repeat', 'design'),
        plan_node('first-review', 'review', ['first']),
        plan_node('repeat-review', 'review', ['repeat']),
        plan_node('first-export', 'export', ['first-review']),
        plan_node('repeat-export', 'export', ['repeat-review'])]}
    rows = [execution(name, 'design', {'plan_sha256': 'a'}) for name in ('first', 'repeat')]
    rows += [execution(name + '-review', 'review', {'review_sha256': 'b'}, {'plan_sha256': 'a'})
             for name in ('first', 'repeat')]
    rows += [execution(name + '-export', 'export', {'export_sha256': 'c'}, {'review_sha256': 'b'})
             for name in ('first', 'repeat')]
    impact = revision_impact(rows, nodes, ['a'], replaced_nodes=['first'], producer_nodes=['first'])
    assert impact['invalidated_nodes'] == ['first', 'first-export', 'first-review']
    assert {row['invocation_id'] for row in impact['affected_executions']} == {'first-review', 'first-export'}
    assert {'repeat', 'repeat-review', 'repeat-export'} <= set(impact['unaffected_executions'])
    assert impact['scope'] == 'recorded_execution_lineage'


def test_occurrence_impact_checks_both_input_version_and_lineage():
    from edara.agent.research_impact import revision_impact
    from test_joint_proposal_control import execution, plan_node

    nodes = {n['node_id']: n for n in [
        plan_node('producer', 'design'), plan_node('consumer', 'review', ['producer']),
        plan_node('unrelated', 'review', ['producer'])]}
    rows = [execution('producer', 'design', {'plan_sha256': 'a'}),
            execution('consumer', 'review', {'review_sha256': 'b'}, {'plan_sha256': 'a'}),
            execution('unrelated', 'review', {'review_sha256': 'c'}, {'plan_sha256': 'z'})]
    impact = revision_impact(rows, nodes, ['a'], replaced_nodes=['producer'], producer_nodes=['producer'])
    assert impact['invalidated_nodes'] == ['consumer', 'producer']


def test_collection_members_are_dependencies_at_the_selected_state(tmp_path):
    from edara.agent.research_impact import input_versions, revision_impact
    from edara.agent.research_evidence_contracts import (
        RESEARCH_ARTIFACT_COLLECTION_SCHEMA, build_research_artifact_collection,
        validate_research_artifact_collection)
    from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, StateUpdate
    from test_joint_proposal_control import execution, plan_node

    codec = ObjectCodec('research_artifact', RESEARCH_ARTIFACT_COLLECTION_SCHEMA,
                        validate_research_artifact_collection)
    with AgentStateStoreV2.create(tmp_path, codecs=[codec],
                                 validators={'fixture': lambda view, batch: None},
                                 source_manifest={'fixture': 'collection-impact-v1'}) as store:
        def collection(items):
            ref = store.put_object('research_artifact', build_research_artifact_collection(
                collection_kind='evidence_statements', source_sha256='a' * 64, items=items))
            store.commit(store.head(), CommitBatch((StateUpdate('research_artifacts', ref.sha256, ref),)))
            return ref
        inner = collection(['b' * 64])
        outer = collection([inner.sha256])
        old = store.head()
        future = collection(['c' * 64])
        consumer = execution('review', 'review', {'review_sha256': 'd' * 64},
                             {'collection_sha256': outer.sha256})
        bindings = input_versions(consumer, store.view(old))
        assert bindings == {'collection_sha256': sorted([outer.sha256, inner.sha256, 'a' * 64, 'b' * 64])}
        assert future.sha256 not in json.dumps(bindings)
        nodes = {'review': plan_node('review', 'review')}
        impact = revision_impact([consumer], nodes, ['b' * 64], view=store.view(old))
        assert impact['invalidated_nodes'] == ['review']
        assert impact['affected_artifacts'] == ['d' * 64]
        assert revision_impact([consumer], nodes, ['c' * 64], view=store.view(old))['invalidated_nodes'] == []
