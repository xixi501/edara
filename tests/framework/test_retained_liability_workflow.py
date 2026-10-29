"""Captured rejection remains a liability while a new authorized research root finishes.

Only external responses are fixed. Bootstrap, exact retained-billing validation,
mandatory Topic/atom search, source Review, R1/DFS and R2 are production paths.
"""
from __future__ import annotations

from copy import deepcopy

from edara.framework.execution.retained_liabilities import preview
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.p1a.db import Database
from edara.framework.policy.loop import PolicyLoop
from edara.framework.providers import live as live_provider
from edara.framework.version import source_version
from tests.framework.test_evidence_dfs_batch import _fixed_atom_http
from tests.framework.test_research_plan_workflow import write_proof
from tests.framework.test_retained_liabilities import (
    authorized_config, captured_rejection, liability_rows,
)
from tests.framework.test_search_obligations_workflow import (
    CAP, CONFIG, check_complete, factory_for, prepare_case,
)


def _origin_jobs(conn, execution_id):
    return [dict(row) for row in conn.execute(
        "SELECT * FROM jobs WHERE execution_id=? ORDER BY rowid", (execution_id,))]


def _topic_grants(conn):
    return [dict(row) for row in conn.execute(
        "SELECT * FROM execution_grants WHERE scope_id='topic' ORDER BY rowid")]


def test_authorized_retained_rejection_keeps_original_receipts_through_first_qualified_plan(tmp_path, monkeypatch):
    trace, instances, sends = [], [], []
    profile = _fixed_atom_http(monkeypatch, trace)
    workspace = prepare_case(tmp_path/'retained-case', 'retained-liability-plan')
    db = Database(workspace/'research.db')
    try:
        original = captured_rejection(db, budget=CAP, operation_id='original-context-rejection')
        config = authorized_config(db, original['execution_id'], original['operation_id'], cap=CAP,
            **CONFIG, p2_model_config=profile.model_dump(mode='json'),
            p2_critic_model_config=profile.model_dump(mode='json'),
            supplement_admission_model_config=profile.model_dump(mode='json'))
        before_rows = deepcopy(original['rows'])
        before_jobs = _origin_jobs(db.conn, original['execution_id'])
        before_grants = _topic_grants(db.conn)
        before_budget = RuntimeService(db.conn).budget()
        assert original['held_microusd'] > 0
        assert before_budget['unknown_hold_microusd'] == before_budget['outstanding_hold_microusd'] == original['held_microusd']
        assert before_budget['limit_microusd'] == CAP
        assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0
        assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n'] == 0
        unauthorized = {key:value for key,value in config.items() if key != 'retained_billing_liabilities'}
        assert not preview(db.conn, unauthorized)['valid']
        allowed = preview(db.conn, config)
        assert allowed['valid'], allowed
        assert allowed['authorized_operation_ids'] == [original['operation_id']]
        assert allowed['retained_hold_microusd'] == original['held_microusd']
        assert allowed['topic_budget'] == before_budget
        assert liability_rows(db.conn, original['operation_id']) == before_rows
    finally:
        db.close()

    fixed_send = live_provider.send_raw
    async def no_original_request(prepared, configured):
        assert prepared.request_fingerprint != original['descriptor']['request_fingerprint'], 'The retained HTTP400 request must never be sent again'
        sends.append(prepared.request_fingerprint)
        return await fixed_send(prepared, configured)
    monkeypatch.setattr(live_provider, 'send_raw', no_original_request)
    runtime = factory_for(profile, trace, instances)(workspace, config)
    frozen_source = source_version()
    try:
        loop = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=CAP, audit_model=runtime.audit, config=config)
        result = loop.run()
        assert result['status'] == 'plan_reviewed', result
        assert loop.execution_id != original['execution_id']
        proof = check_complete(workspace, instances)
        assert sends and any(item['event'] == 'atom_http' for item in trace)
        conn = runtime.memory.conn
        assert liability_rows(conn, original['operation_id']) == before_rows
        assert _origin_jobs(conn, original['execution_id']) == before_jobs
        assert _topic_grants(conn) == before_grants
        runtime_service = RuntimeService(conn)
        predecessor = runtime_service.get_execution(original['execution_id'])
        current = runtime_service.get_execution(loop.execution_id)
        assert predecessor['status'] == 'failed'
        assert current['status'] == 'completed' and current['result']['status'] == 'plan_reviewed'
        assert current['config']['engineering_predecessor_execution_id'] == original['execution_id']
        assert current['config']['retained_billing_liabilities'] == config['retained_billing_liabilities']
        budget = runtime_service.budget()
        assert budget['limit_microusd'] == before_budget['limit_microusd'] == CAP
        assert budget['unknown_hold_microusd'] == budget['outstanding_hold_microusd'] == original['held_microusd']
        assert budget['inflight_hold_microusd'] == 0
        assert budget['available_microusd'] == CAP-budget['settled_cost_microusd']-original['held_microusd']
        assert budget['available_microusd'] >= 0
        assert len(before_rows['attempts']) == len(liability_rows(conn, original['operation_id'])['attempts']) == 1
        assert len(before_rows['raw']) == 1
        assert before_rows['attempts'][0]['billing_status'] == 'billing_unknown'
        assert before_rows['attempts'][0]['held_microusd'] == before_rows['attempts'][0]['quote_microusd']
        assert before_rows['attempts'][0]['cost_microusd'] == 0

        calls = runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        sent = len(sends)
        replay = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=CAP, audit_model=runtime.audit, config=config, run_id=loop.run_id, resume=True).run()
        assert replay['status'] == 'completed'
        assert runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls and len(sends) == sent
        assert liability_rows(conn, original['operation_id']) == before_rows
        assert runtime_service.budget() == budget
        assert source_version() == frozen_source
        proof.update(protocol='retained-rejected-billing/v1', source_version=frozen_source,
            predecessor_execution_id=original['execution_id'], new_execution_id=loop.execution_id,
            retained_operation=original['descriptor'], original_receipts_sha256=digest(before_rows),
            original_receipts_unchanged=True, original_jobs_unchanged=True, original_topic_grants_unchanged=True,
            before_budget=before_budget, after_budget=budget, fixed_http_requests=len(sends), distinct_fixed_http_requests=len(set(sends)),
            original_http_request_resends=0, terminal_replay_new_calls=0, real_model_calls=0)
        write_proof(tmp_path, 'retained-liability-plan-proof.json', proof)
    finally:
        runtime.close()
