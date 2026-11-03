"""Actual Scout receipts distinguish source cooldown from global authority."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import atom_evidence, research_tree
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.failure_recovery import capture, current, history, isolated_branch, resolved
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.sources import SemanticScholarClient
from tests.framework.test_atom_evidence import target
from tests.framework.test_research_dfs import idea
from tests.framework.test_research_plan_tree import PLAN_CONFIG
from tests.framework.test_research_versions import research
from tests.framework.test_scout_multi_transport import opener


@pytest.mark.parametrize('case', ['current', 'active_query', 'authorization', 'unknown'])
def test_captured_search_unavailability_allows_independent_route_without_rewriting_history(research, case):
    db, service, contract = research
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract['version_id'])
    bounds = atom_evidence.limits({})
    config = {**PLAN_CONFIG, 'atom_evidence_limits': bounds}
    sends = []
    search = SemanticScholarClient(opener=opener({'message': 'limited'}, sends,
        status=429, headers={'Retry-After': '120'}))
    dispatcher = Dispatcher(db.path.parent, mode='fake', scout_search=search,
        evidence_assessor=object(), p2_clients={'critic': object()})
    actions = ResearchActions(dispatcher, db)
    with execution_scope(db, kind='policy', config=config, budget_microusd=1_000_000) as execution:
        science.configure_research_tree(config, execution['execution_id'])
        candidate = idea(service, contract, 'independent')
        research_tree.sync(db.conn)
        params = {'evidence_target': target(db), 'queries': ['bounded mechanism'], 'max_results': 2}
        decision = {'action': 'seek_evidence', 'parameters': params}
        parent = start_job(db, kind='atom_evidence_batch_item', phase='policy_actions', payload=params)
        view = {'topic_core': {'round_id': None}}
        with job_scope(db, parent):
            with pytest.raises(FrameworkError) as failed:
                atom_evidence.run(actions, decision, parent)
            assert failed.value.code == 'resource_unavailable'
            assert failed.value.diagnostics['classification'] == 'source_unavailable'
            error = FrameworkError('resource_not_authorized', 'A real authorization remains missing') if case == 'authorization' else failed.value
            failure = capture(db.conn, decision, view, error, job_id=parent)
            if case == 'unknown':
                from edara.framework.execution.operations import OperationService
                from tests.framework.test_execution_operations import _prepared
                profile, prepared = _prepared()
                ops = OperationService(db.conn); ops.initialize()
                ops.prepare('unresolved-fixture', job_id=parent, kind='fixture', profile=profile, prepared=prepared,
                    request={'system': 'system', 'user': 'user', 'prepared': prepared.model_dump(mode='json')})
                ops.claim('unresolved-fixture')
                ops.record_failure('unresolved-fixture', 1, FrameworkError('outcome_unknown', 'Response unavailable'))
            finish_job(db, parent, status='blocked', error=str(error), result={'failure': failure})
        query = dict(db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
        result = json.loads(query['result']); payload = json.loads(query['payload'])
        if case == 'active_query': db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (query['job_id'],))
        db.execute('UPDATE jobs SET result=?,payload=? WHERE job_id=?',
            (json.dumps(result), json.dumps(payload), query['job_id']))
        db.conn.commit()
        original = {table: [dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
            for table in ('jobs', 'calls', 'policy_evidence_rounds')}
        old_history = history(db.conn); budget = RuntimeService(db.conn).budget()
        allowed = case == 'current'
        assert isolated_branch(db.conn, parent) is allowed
        if allowed:
            research_tree.activate(db.conn, candidate['version_id'], reason='Use existing independently reviewed material',
                idempotency_key='continue-independent-route')
            projected = current(db.conn, view)[0]
            assert projected['category'] == 'source_unavailable' and projected['next_action'] == 'alternate_source'
            assert projected['scientific_acceptance'] is False
            # The same source cannot be hit again during its recorded cooldown.
            with job_scope(db, parent, reference_existing=True):
                with pytest.raises(FrameworkError) as cooling:
                    actions._search_configuration(decision)
                assert cooling.value.diagnostics['classification'] == 'source_unavailable'
        else:
            with pytest.raises(FrameworkError, match='original|unknown'):
                research_tree._no_pending(db.conn)
        assert not resolved(db.conn, failure)
        assert history(db.conn) == old_history and RuntimeService(db.conn).budget() == budget
        assert {t: [dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')] for t in original} == original
        assert len(sends) == 1
