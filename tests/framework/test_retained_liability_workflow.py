"""Captured rejection remains a liability while a new authorized research root finishes.

Only external responses are fixed. Bootstrap, exact retained-billing validation,
mandatory Topic/atom search, source Review, R1/DFS and R2 are production paths.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.retained_liabilities import preview
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest, transaction
from edara.framework.p1a.db import Database
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy import technical_recovery
from edara.framework.policy.science import PolicyScienceService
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


@pytest.mark.parametrize('grant_at_handoff', [False, True])
def test_authorized_retained_rejection_keeps_original_receipts_through_first_qualified_plan(tmp_path, monkeypatch, grant_at_handoff):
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
    advance = PolicyScienceService.advance_research_tree
    granted = []
    extra = 10_000_000 if grant_at_handoff else 0
    def advance_after_explicit_grant(science):
        completed_method = science.conn.execute("SELECT 1 FROM research_review_attempts a JOIN research_review_bundles b "
            "ON b.bundle_id=a.bundle_id WHERE b.stage='method' AND a.status='complete' LIMIT 1").fetchone()
        if grant_at_handoff and not granted and completed_method:
            service = RuntimeService(science.conn)
            execution_id = science.conn.execute('SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1').fetchone()[0]
            with transaction(science.conn):
                for scope in ('topic', 'run:'+execution_id):
                    granted.append(service.grant(scope,extra,idempotency_key='grant:'+scope,
                        actor='user',reason='Explicit additional budget during the original research run'))
            raise FrameworkError('fixture_handoff_interrupted','Local next-observation handoff interrupted after completed Method review')
        return advance(science)
    monkeypatch.setattr(PolicyScienceService,'advance_research_tree',advance_after_explicit_grant)
    try:
        loop = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=CAP, audit_model=runtime.audit, config=config)
        result = loop.run()
        if grant_at_handoff:
            assert len(granted)==2 and result['status']=='dispatch_failed',result
            conn=runtime.memory.conn
            preserved_tables=('policy_steps','calls','execution_attempts','execution_raw_responses',
                              'execution_settlements','research_versions','research_review_attempts')
            preserved={t:[dict(r) for r in conn.execute('SELECT * FROM '+t+' ORDER BY rowid')] for t in preserved_tables}
            proposed=technical_recovery.preview(conn,loop.execution_id)
            assert proposed['applicable'] and proposed['recovery_kind']=='completed_step_handoff',proposed
            args=dict(expected_preview_id=proposed['preview_id'],expected_control_revision=proposed['control_revision'],
                      idempotency_key='recover-completed-method-handoff',reason='Resume verified local work after fixing the handoff')
            receipt=technical_recovery.apply(conn,loop.execution_id,**args)
            assert technical_recovery.apply(conn,loop.execution_id,**args)==receipt
            assert 'Local next-observation' in receipt['prior_failure']['root_job']['result']
            assert {t:[dict(r) for r in conn.execute('SELECT * FROM '+t+' ORDER BY rowid')] for t in preserved_tables}==preserved
            RuntimeService(conn).control(loop.execution_id,'resume',expected_control_revision=receipt['control_revision'],
                idempotency_key='resume-completed-method-handoff',reason='Continue the same paid scientific path')
            identity=loop.execution_id
            loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
                budget_microusd=CAP,audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True)
            result=loop.run()
            assert loop.execution_id==identity
        assert result['status'] == 'plan_reviewed', result
        assert loop.execution_id != original['execution_id']
        proof = check_complete(workspace, instances)
        assert sends and any(item['event'] == 'atom_http' for item in trace)
        conn = runtime.memory.conn
        assert liability_rows(conn, original['operation_id']) == before_rows
        assert _origin_jobs(conn, original['execution_id']) == before_jobs
        assert _topic_grants(conn)[:len(before_grants)] == before_grants
        assert len(_topic_grants(conn)) == len(before_grants)+int(grant_at_handoff)
        runtime_service = RuntimeService(conn)
        predecessor = runtime_service.get_execution(original['execution_id'])
        current = runtime_service.get_execution(loop.execution_id)
        assert predecessor['status'] == 'failed'
        assert current['status'] == 'completed' and current['result']['status'] == 'plan_reviewed'
        assert current['config']['engineering_predecessor_execution_id'] == original['execution_id']
        assert current['config']['retained_billing_liabilities'] == config['retained_billing_liabilities']
        budget = runtime_service.budget()
        assert budget['limit_microusd'] == before_budget['limit_microusd']+extra == CAP+extra
        assert budget['unknown_hold_microusd'] == budget['outstanding_hold_microusd'] == original['held_microusd']
        assert budget['inflight_hold_microusd'] == 0
        assert budget['available_microusd'] == CAP+extra-budget['settled_cost_microusd']-original['held_microusd']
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
            explicit_additional_budget_microusd=extra, completed_method_handoff_recovered=grant_at_handoff,
            before_budget=before_budget, after_budget=budget, fixed_http_requests=len(sends), distinct_fixed_http_requests=len(set(sends)),
            original_http_request_resends=0, terminal_replay_new_calls=0, real_model_calls=0)
        write_proof(tmp_path, 'retained-liability-plan-proof.json', proof)
    finally:
        runtime.close()
