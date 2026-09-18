import json

import pytest
import native_proposal_fixture as f

from edara.agent.research_revision import apply, preview, pending_requests
from edara.agent.research_history import execution_provenance, history_report, diff_report, explain_report
from edara.agent.store_v2 import CommitBatch, StateStoreError
from edara.agent.task_state import read_task_root


def method_producer(view):
    return next(row for row in execution_provenance(view)
                if row['capability_id'] == 'proposal.method.design'
                and row['applicability'] == 'verified')


@pytest.mark.parametrize('changed,repair', [(True, False), (False, False), (True, True)])
def test_completed_research_revision_runs_through_policy_and_preserves_history(tmp_path, changed, repair, monkeypatch):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        assert loop.run(clock=lambda: f.NOW, policy_model=policy)['status'] == 'completed'
        completed = store.head()
        original_root = read_task_root(store.view())
        original = method_producer(store.view())
        target = original['output_bindings']['method_sha256']
        historical_reports = (history_report(store, completed),
                              diff_report(store, completed, completed),
                              explain_report(store, target, completed))
        calls = list(store.view().references('model_calls'))
        artifacts = list(store.view().references('research_artifacts'))
        report = preview(store.view(), target, 'Clarify the fixed correction mechanism.')
        assert store.head() == completed
        assert list(store.view().references('model_calls')) == calls
        assert report['impact']['affected_executions']
        from edara.agent.research_history import render_report
        assert 'Revision preview (read-only)' in render_report(report)
        assert 'Scientific reassessment:' in render_report(report)
        with pytest.raises(StateStoreError, match='explicit revision'):
            store.commit(completed, CommitBatch((), reason='unauthorized_append'))
        submitted = apply(store, expected=completed, target=target,
                          instructions=report['instructions'], created_at=f.NOW)
        assert loop.status()['status'] == 'paused'
        assert list(store.view().references('research_artifacts')) == artifacts
        assert read_task_root(store.view()) == original_root
        assert 'Revision submitted' in render_report(submitted)
        with pytest.raises(StateStoreError, match='StateRef changed'):
            apply(store, expected=completed, target=target, instructions='Stale', created_at=f.NOW)
        with pytest.raises(StateStoreError, match='idle pause'):
            apply(store, expected=store.head(), target=target, instructions='Duplicate', created_at=f.NOW)
        if changed:
            transports[0].delegate.method_extra = {'mechanism': 'Apply one fixed residual correction to each selected state.'}
        loop.resume(created_at=f.NOW)
        if repair:
            original_response = transports[0].response
            attempts = []
            def invalid_once(prompt):
                value = original_response(prompt)
                attempts.append(prompt)
                return {} if len(attempts) == 1 else value
            monkeypatch.setattr(transports[0], 'response', invalid_once)
        result = loop.run(clock=lambda: f.NOW, policy_model=policy)
        assert result['status'] == 'completed', result
        assert not pending_requests(store.view())
        outcome = store.view().get('revision_outcomes', submitted['request']['request_id'])
        assert bool(outcome['replacements']) == changed
        assert store.view(completed).get('run_control', 'current')['status'] == 'completed'
        assert not store.view(completed).references('revision_requests')
        assert list(store.view(completed).references('research_artifacts')) == artifacts
        assert historical_reports == (history_report(store, completed),
                                      diff_report(store, completed, completed),
                                      explain_report(store, target, completed))
        before = {r['invocation_id']: r for r in execution_provenance(store.view(completed))}
        after = {r['invocation_id']: r for r in execution_provenance(store.view())}
        for key, row in before.items():
            if row['capability_id'].startswith('evidence.') or row['capability_id'].startswith('proposal.hypothesis.'):
                assert after[key]['applicability'] == row['applicability']
        revised = [r for r in after.values() if r['invocation_id'] not in before
                   and r['capability_id'] == 'proposal.method.design']
        completed_revisions = [row for row in revised if row['execution_status'] == 'completed']
        assert len(completed_revisions) == 1
        assert completed_revisions[0]['decisions']
        if repair:
            assert list(store.view().references('output_feedback'))
            assert len(revised) == 2
        if not changed:
            assert set(after) - set(before) == {revised[0]['invocation_id']}
        # Actual capsules, rather than the catalogue alone, carry the requested change.
        contexts = [store.read_object(ref) for _, ref in store.view().references('contexts')]
        assert any('Human revision request' in json.dumps(value) for value in contexts)
        assert all('Human revision request' not in value['messages'][0]['content']
                   for value in contexts if value['role'] == 'scientific_reviewer')
        assert read_task_root(store.view()) == original_root
        assert store.verify()['verdict'] == 'passed'


def test_running_revision_is_rejected_without_committing_request(tmp_path):
    from test_agent_native_proposal import advance_to
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _ = f.setup(store, initialize=True)
        advance_to(loop, policy, 'proposal.method.design')
        loop.step(created_at=f.NOW, policy_model=policy)
        producer = method_producer(store.view())
        head = store.head()
        with pytest.raises(StateStoreError, match='durable.*pause'):
            apply(store, expected=head, target=producer['output_bindings']['method_sha256'],
                  instructions='Clarify the method.', created_at=f.NOW)
        assert store.head() == head
        assert not pending_requests(store.view())


def test_revision_cli_parser_requires_expected_full_state_for_apply():
    from edara.agent.cli import parser
    args = ['research', 'revision', 'apply', '--run-dir', 'run', '--artifact', 'a' * 64,
            '--instructions', 'Narrow the mechanism.']
    with pytest.raises(SystemExit):
        parser().parse_args(args)
    assert parser().parse_args([*args, '--expected-state-ref', '{}']).revision_command == 'apply'


def test_human_revision_supplements_evidence_before_rebinding_design(tmp_path, monkeypatch):
    from edara.agent.plan_state import read_plan
    from edara.agent.execution_state import read_skill_executions
    from test_agent_native_proposal import advance_to
    from edara.agent.proposal_skills import EVIDENCE_BIND_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    from edara.agent.research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        assert loop.run(clock=lambda: f.NOW, policy_model=policy)['status'] == 'completed'
        completed = store.head()
        original = method_producer(store.view())
        before = {n['node_id']:n for n in read_plan(store.view())['nodes']}
        old_sources = dict(store.view().references('evidence'))
        submitted = apply(store, expected=completed, target=original['output_bindings']['method_sha256'],
            instructions='Recheck source evidence before clarifying the correction mechanism.', created_at=f.NOW)
        request_id = submitted['request']['request_id']
        from research_fixture import FakeProviderSearch, _row
        original_search = FakeProviderSearch.search
        def supplementary_search(provider, source, query):
            if query['purpose'] == 'feedback_repair':
                provider.calls.append((source, query['query_id']))
                return [_row(provider=source, title='Failure Regimes of Iterative Denoising Correction',
                    doi='10.1000/trajectory.3', arxiv_id=None, openalex_id='W1003')]
            return original_search(provider, source, query)
        monkeypatch.setattr(FakeProviderSearch, 'search', supplementary_search)
        policy.transport.preferred_prefix = 'node-human-supplement-'
        loop.resume(created_at=f.NOW)
        advance_to(loop, policy, EVIDENCE_COVERAGE_CAPABILITY)
        assert store.view().get('revision_outcomes', request_id) is None
        current = {n['node_id']:n for n in read_plan(store.view())['nodes']}
        assert current[original['plan_node_id']] == before[original['plan_node_id']]
        loop.step(created_at=f.NOW, policy_model=policy)
        assert store.view().get('revision_outcomes', request_id) is None
        assert next(n for n in read_plan(store.view())['nodes']
                    if n['node_id'] == original['plan_node_id'])['state'] == 'invalidated'
        advance_to(loop, policy, EVIDENCE_BIND_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert store.view().get('revision_outcomes', request_id) is None
        result = loop.run(clock=lambda:f.NOW, policy_model=policy)
        assert result['status'] == 'completed', result
        assert not pending_requests(store.view())
        history = read_skill_executions(store.view())
        reviews = [e for e in history if e['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY]
        assert len(reviews) == 2
        updated = method_producer(store.view())
        assert updated['input_versions'] != original['input_versions']
        assert len(store.view().references('evidence')) > len(old_sources)
        assert all(store.view().reference('evidence', key) == ref for key,ref in old_sources.items())
        assert store.view(completed).get('run_control', 'current')['status'] == 'completed'
        assert not store.view(completed).references('revision_requests')
        assert store.verify()['verdict'] == 'passed'
