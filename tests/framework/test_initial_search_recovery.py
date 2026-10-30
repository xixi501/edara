"""An old short search completes its minimum and follows the ordinary Plan Gate."""
from copy import deepcopy

from edara.framework.execution.service import RuntimeService, RuntimeControlError
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy import research_scope
from tests.framework import test_fresh_topic_workflow as flow


def test_short_historical_search_reaches_independent_plan_gate(tmp_path, monkeypatch):
    trace, instances = [], []
    profile, parser = flow.fixed_boundaries(monkeypatch, tmp_path, trace)
    def worker_clients(db, config, budget):
        live = flow.LiveModelClient(db, profile, budget_microusd=budget, phase='p2')
        return {'cross': flow.MixedEvidence(db, live), 'critic': live, 'atomize': live,
                'canonical': live, 'gap': live, 'idea': live, 'method': live}
    monkeypatch.setattr('edara.framework.policy.runtime._p2_clients', worker_clients)
    original_search = flow.Search.search
    monkeypatch.setattr(flow.Search, 'search', lambda self, query, **kw:
        original_search(self, 'mechanism query' if query.startswith('mechanism query') else query, **kw))
    workspace, receipt, _ = flow.prepare_fresh_case(tmp_path/'short-search', profile, focused=True)
    config = flow.fresh_config(receipt, profile)
    runtime = flow.factory_for(profile, parser, trace, instances)(workspace, config)
    fixed = runtime.policy
    historical = True
    class Policy:
        def select(self, offers, observation, **kwargs):
            if historical and any(u['rounds'] for u in observation['core_evidence_budget']['usage'].values()):
                from edara.framework.execution.context import current_context
                service = RuntimeService(runtime.memory.conn)
                identity = current_context(runtime.memory.conn)['execution_id']
                state = service.get_execution(identity)
                service.control(identity, 'pause', expected_control_revision=state['control_revision'],
                    idempotency_key='pause-historical-short-search')
                raise RuntimeControlError('runtime_paused', 'Historical initial queries saved')
            selected = fixed.select(offers, observation, **kwargs)
            offer = next(o for o in offers if o['offer_id'] == selected.offer_id)
            if offer['operation'] == 'atom_evidence_batch':
                task = deepcopy(selected.research_task)
                for member in task['members']:
                    member['queries'] = member['queries'][:3] if historical else [q+' completion' for q in member['queries']]
                selected = selected.model_copy(update={'research_task': task})
            return selected
        def audit(self, *args, **kwargs):
            return fixed.audit(*args, **kwargs)
    runtime.policy = Policy()
    current_contract = research_scope.query_contract
    def old_contract(scope, usage, stage):
        old = deepcopy(scope)
        old['per_core']['min_queries'] = 3
        return current_contract(old, usage, stage)
    try:
        loop = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=flow.CAP, audit_model=runtime.audit, config=config)
        with monkeypatch.context() as prior:
            prior.setattr(research_scope, 'query_contract', old_contract)
            prior.setattr('edara.framework.policy.action_contract.TASK_CONSTRAINT_PROTOCOL', 'mainline-task/v1')
            result = loop.run()
        assert result['status'] == 'paused', result
        db = runtime.memory
        rounds = [dict(r) for r in db.fetchall('SELECT * FROM policy_evidence_rounds ORDER BY rowid')]
        assert len(rounds) == 3 and all(r['query_count'] == 3 and r['status'] == 'done' for r in rounds)
        tables = ('calls', 'execution_raw_responses', 'execution_attempts', 'execution_settlements', 'policy_topic_core_records')
        saved = {t: [dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')] for t in tables}
        service = RuntimeService(db.conn); state = service.get_execution(loop.execution_id)
        service.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
            idempotency_key='complete-initial-search')
        historical = False
        resumed = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=flow.CAP, audit_model=runtime.audit, config=state['config'],
            execution_id=loop.execution_id, run_id=loop.run_id, resume=True).run()
        assert resumed['status'] == 'plan_reviewed', resumed
        for table, before in saved.items():
            assert [dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')][:len(before)] == before
        assert [dict(r) for r in db.fetchall('SELECT * FROM policy_evidence_rounds ORDER BY rowid')][:len(rounds)] == rounds
        assert db.fetchone("SELECT COUNT(*) n FROM policy_topic_core_records WHERE kind='core_review'")['n'] == 1
        from edara.framework.policy.topic_core import projection
        core = projection(db.conn)
        assert core['usable_for_idea']
        for member in core['members']:
            usage = research_scope.core_usage(db.conn, member['atom_id'], round_id=receipt['round_id'])
            assert usage['rounds'] == 2 and usage['queries'] == 7
    finally:
        runtime.close()
