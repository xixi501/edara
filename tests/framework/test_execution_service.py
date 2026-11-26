"""Execution boundaries use real SQLite connections, not a model success stub."""
import json
import sqlite3
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now
from edara.framework.execution.context import execution_scope, current_context, job_scope, require_job
from edara.framework.execution.service import RuntimeService, RuntimeControlError


def job(db, identity="author"):
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,'research','author','p2','running','{}',?)", (identity, now()))
    db.conn.commit()
    return identity


@pytest.fixture
def database(tmp_path):
    db = Database(tmp_path / "research.db")
    yield db
    db.close()


def submitted(db, key="start", budget=100):
    service = RuntimeService(db.conn)
    service.initialize()
    value = service.submit({"kind": "author"}, idempotency_key=key, budget_microusd=budget)
    return service, value


def test_read_only_snapshot_does_not_initialize_schema(database):
    before = database.conn.total_changes
    database.conn.execute("PRAGMA query_only=ON")
    state = RuntimeService(database.conn).snapshot()
    assert state["executions"] == [] and not state["budget"]["initialized"]
    assert database.conn.total_changes == before
    assert database.conn.execute("SELECT 1 FROM sqlite_master WHERE name='execution_state'").fetchone() is None


def test_existing_job_graph_migration_preserves_rows_and_uses_index(database):
    service, execution = submitted(database)
    root = execution['execution_id']
    service.bind_job(job(database, 'child'), root, parent_job_id=root)
    service.bind_job(job(database, 'grandchild'), root, parent_job_id='child')
    # Simulate an existing R2 database from before the job-graph index.
    database.conn.execute('DROP INDEX execution_jobs_parent')
    original = [tuple(r) for r in database.conn.execute('SELECT * FROM jobs ORDER BY rowid')]
    budget = service.budget()
    changed = database.conn.total_changes
    service.initialize()
    service.initialize()
    assert database.conn.total_changes == changed
    assert [tuple(r) for r in database.conn.execute('SELECT * FROM jobs ORDER BY rowid')] == original
    assert service.budget() == budget
    query = ('WITH RECURSIVE branch(job_id) AS (SELECT ? UNION ALL '
             'SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) '
             'SELECT job_id FROM branch ORDER BY job_id')
    assert [r[0] for r in database.conn.execute(query, (root,))] == sorted([root, 'child', 'grandchild'])
    plan = [r[3] for r in database.conn.execute('EXPLAIN QUERY PLAN ' + query, (root,))]
    assert any('USING INDEX execution_jobs_parent' in detail for detail in plan)
    assert not any('SCAN j' in detail for detail in plan)


def test_submission_idempotency_and_new_run_does_not_grant(database):
    service, first = submitted(database)
    again = service.submit({"kind": "author"}, idempotency_key="start", budget_microusd=100)
    assert first["execution_id"] == again["execution_id"]
    second = service.submit({"kind": "second"}, idempotency_key="second", budget_microusd=400)
    assert second["budget"]["limit_microusd"] == 400
    assert service.budget()["limit_microusd"] == 100
    with pytest.raises(FrameworkError, match="another request"):
        service.submit({"kind": "changed"}, idempotency_key="start", budget_microusd=100)


def test_local_edit_does_not_silently_open_a_zero_topic_authorization(database):
    service = RuntimeService(database.conn)
    service.initialize()
    service.submit({"kind": "edit"}, idempotency_key="edit", budget_microusd=0, config={"mode": "local"})
    assert not service.budget()["initialized"]
    service.submit({"kind": "review"}, idempotency_key="review", budget_microusd=100)
    assert service.budget()["available_microusd"] == 100


def _ensure_legacy_calls_table(database):
    database.execute(
        "CREATE TABLE IF NOT EXISTS calls ("
        "call_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, kind TEXT NOT NULL, provider TEXT NOT NULL, "
        "model TEXT NOT NULL, phase TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, "
        "request_sha256 TEXT, response_sha256 TEXT, cost_microusd INTEGER NOT NULL DEFAULT 0, "
        "held_microusd INTEGER NOT NULL DEFAULT 0, request_json TEXT, response_json TEXT, error TEXT, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )


def test_orphan_history_is_counted_without_fake_attribution(database):
    _ensure_legacy_calls_table(database)
    database.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,held_microusd,created_at,updated_at) "
                     "VALUES('orphan','missing','review','live','model','unknown',12,8,?,?)", (now(), now()))
    database.conn.commit()
    service, _ = submitted(database)
    account = service.budget()
    assert account["limit_microusd"] == 120
    assert account["available_microusd"] == 100
    assert account["legacy_unattributed_microusd"] == 20
    assert account["unknown_hold_microusd"] == 8
    assert database.fetchone("SELECT 1 FROM jobs WHERE job_id='missing'") is None


def test_unbounded_history_cannot_be_opened_as_zero(database):
    _ensure_legacy_calls_table(database)
    database.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,created_at,updated_at) "
                     "VALUES('unknown','missing','review','live','model','unknown',?,?)", (now(), now()))
    database.conn.commit()
    with pytest.raises(FrameworkError) as error:
        submitted(database)
    assert error.value.code == "historical_liability_unknown"
    assert RuntimeService(database.conn).executions() == []


def test_nested_entrypoints_share_identity_and_action_cap(database):
    with execution_scope(database, kind="policy", budget_microusd=200) as outer:
        with job_scope(database, job(database, "step"), budget_microusd=40):
            with execution_scope(database, kind="p2", budget_microusd=99999) as nested:
                bound = require_job(database.conn, job(database, "writer"))
                assert nested["execution_id"] == outer["execution_id"]
                assert bound["action_scope_id"] == "action:step"
                with pytest.raises(RuntimeControlError) as error:
                    RuntimeService(database.conn).check_budget(outer["execution_id"], bound["action_scope_id"], 41)
                assert error.value.code == "budget_exceeded"
    assert len(RuntimeService(database.conn).executions()) == 1


def test_pause_cross_connection_blocks_dispatch_and_publication(database):
    with execution_scope(database, kind="author", budget_microusd=100) as execution:
        identity = job(database)
        require_job(database.conn, identity)
        other = sqlite3.connect(database.path)
        try:
            receipt = RuntimeService(other).control(execution["execution_id"], "pause", expected_control_revision=0,
                                                   idempotency_key="pause", reason="edit research")
            assert receipt["effective_state"] == "paused"
            with pytest.raises(RuntimeControlError):
                require_job(database.conn, identity, publish=True)
        finally:
            other.close()
    service = RuntimeService(database.conn)
    assert service.get_execution(execution["execution_id"])["status"] == "paused"
    service.grant("topic", 30, idempotency_key="grant", actor="user", reason="additional budget")
    assert service.get_execution(execution["execution_id"])["status"] == "paused"


def test_stop_is_terminal_and_does_not_stop_other_run(database):
    service, first = submitted(database)
    _, second = submitted(database, "second")
    result = service.control(first["execution_id"], "stop", expected_control_revision=0, idempotency_key="stop")
    assert result["effective_state"] == "stopped"
    assert service.get_execution(second["execution_id"])["status"] == "queued"
    assert service.control(first["execution_id"], "stop", expected_control_revision=0, idempotency_key="stop") == result
    with pytest.raises(FrameworkError) as error:
        service.control(first["execution_id"], "resume", expected_control_revision=1, idempotency_key="resume")
    assert error.value.code == "execution_terminal"


def test_control_revision_cas_and_grant_idempotency(database):
    service, execution = submitted(database)
    service.control(execution["execution_id"], "pause", expected_control_revision=0, idempotency_key="pause")
    with pytest.raises(FrameworkError) as error:
        service.control(execution["execution_id"], "stop", expected_control_revision=0, idempotency_key="stale-stop")
    assert error.value.code == "conflict"
    one = service.grant("topic", 20, idempotency_key="more", reason="explicit user grant")
    assert service.grant("topic", 20, idempotency_key="more", reason="explicit user grant") == one
    assert service.budget()["limit_microusd"] == 120


def test_owner_epoch_rejects_old_worker_after_takeover(database):
    service, execution = submitted(database)
    current = [time.time()]
    service.clock = lambda: current[0]
    old = service.claim_owner("old", ttl_seconds=10)
    service.start(execution["execution_id"], old)
    current[0] += 11
    new = service.claim_owner("new")
    assert new["epoch"] > old["epoch"]
    with pytest.raises(RuntimeControlError) as error:
        service.assert_dispatch(execution["execution_id"], old)
    assert error.value.code == "runtime_lease_lost"
    service.release(old)
    service.assert_dispatch(execution["execution_id"], new)


def test_job_ownership_cannot_move_to_new_execution(database):
    service, first = submitted(database)
    _, second = submitted(database, "second")
    identity = job(database)
    service.bind_job(identity, first["execution_id"])
    with pytest.raises(FrameworkError) as error:
        service.bind_job(identity, second["execution_id"])
    assert error.value.code == "execution_job_conflict"


def test_runtime_error_is_durable_and_does_not_erase_budget(database):
    with pytest.raises(ValueError):
        with execution_scope(database, kind="author", budget_microusd=100) as execution:
            raise ValueError("deterministic injected worker error")
    service = RuntimeService(database.conn)
    assert service.get_execution(execution["execution_id"])["status"] == "paused"
    assert "injected" in service.get_execution(execution["execution_id"])["error"]
    assert service.budget()["limit_microusd"] == 100
    assert database.fetchone("SELECT 1 FROM events WHERE kind='execution_failure'")


def test_completed_commands_are_not_silently_executed_again(database):
    with execution_scope(database, kind="author", budget_microusd=100) as execution:
        pass
    with pytest.raises(RuntimeControlError) as error:
        with execution_scope(database, kind="author", execution_id=execution["execution_id"]):
            pytest.fail("terminal root was executed again")
    assert error.value.code == "execution_terminal"


def test_resume_rejects_changed_frozen_profile(database):
    service, execution = submitted(database)
    with pytest.raises(RuntimeControlError) as error:
        with execution_scope(database, kind="author", execution_id=execution["execution_id"],
                             config={"model": "replacement"}):
            pytest.fail("changed configuration acquired execution")
    assert error.value.code == "execution_config_conflict"
    assert service.get_execution(execution["execution_id"])["status"] == "queued"


def test_stale_worker_finalizer_cannot_overwrite_replacement(database):
    with execution_scope(database, kind="author", budget_microusd=100) as execution:
        service = RuntimeService(database.conn)
        database.execute("UPDATE execution_owner SET expires_at=0 WHERE singleton=1")
        database.conn.commit()
        replacement = service.claim_owner("replacement")
        service.start(execution["execution_id"], replacement)
        service.finish(execution["execution_id"], "failed", error=ValueError("late failure"))
        assert service.get_execution(execution["execution_id"])["status"] == "running"
    assert RuntimeService(database.conn).get_execution(execution["execution_id"])["status"] == "running"
    assert database.fetchone("SELECT 1 FROM events WHERE kind='late_execution_finish'")
    RuntimeService(database.conn).release(replacement)


def test_failed_nested_command_rolls_back_its_own_partial_changes(database):
    from edara.framework.execution.store import transaction
    service, execution = submitted(database)
    with transaction(database.conn):
        database.execute("INSERT INTO events(paper_id,kind,payload,created_at) VALUES('test','outer','{}',?)", (now(),))
        with pytest.raises(ValueError):
            with transaction(database.conn):
                service.grant("topic", 20, idempotency_key="rolled-back", reason="injected failure")
                raise ValueError("abort command")
    assert service.budget()["limit_microusd"] == 100
    assert database.fetchone("SELECT 1 FROM execution_commands WHERE idempotency_key='rolled-back'") is None
    assert database.fetchone("SELECT 1 FROM events WHERE kind='outer'")


def test_heartbeat_advances_while_outer_dispatch_is_waiting(database):
    import threading
    with execution_scope(database, kind="author", budget_microusd=100,
                         heartbeat_seconds=0.01, lease_seconds=1):
        before = database.fetchone("SELECT heartbeat_at FROM execution_owner")["heartbeat_at"]
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if database.fetchone("SELECT heartbeat_at FROM execution_owner")["heartbeat_at"] > before:
                break
            threading.Event().wait(0.01)
        assert database.fetchone("SELECT heartbeat_at FROM execution_owner")["heartbeat_at"] > before


def test_old_control_generation_cannot_finish_a_resumed_run(database):
    with execution_scope(database, kind="author", budget_microusd=100) as execution:
        service = RuntimeService(database.conn)
        service.control(execution["execution_id"], "pause", expected_control_revision=0, idempotency_key="pause")
        service.control(execution["execution_id"], "resume", expected_control_revision=1, idempotency_key="resume")
        service.finish(execution["execution_id"], "failed", error=ValueError("old action failed"))
        assert service.get_execution(execution["execution_id"])["status"] == "queued"
    assert service.get_execution(execution["execution_id"])["status"] == "queued"


def test_prebound_job_cannot_silently_ignore_a_smaller_action_cap(database):
    with execution_scope(database, kind="author", budget_microusd=100):
        identity = job(database)
        require_job(database.conn, identity)
        with pytest.raises(FrameworkError) as error:
            with job_scope(database, identity, budget_microusd=10):
                pytest.fail("smaller cap was silently ignored")
        assert error.value.code == "action_budget_conflict"


def test_local_human_edit_has_publication_but_no_send_authority(database):
    service = RuntimeService(database.conn)
    service.initialize()
    owner = service.claim_owner("paid-worker")
    with execution_scope(database, kind="research_version", config={"mode": "local"}, source="human") as execution:
        bound = require_job(database.conn, job(database), publish=True)
        assert bound["local"] is True
        with pytest.raises(RuntimeControlError) as error:
            service.assert_dispatch(execution["execution_id"], owner)
        assert error.value.code == "runtime_local_only"
    assert database.fetchone("SELECT owner_id FROM execution_owner")["owner_id"] == "paid-worker"
    service.release(owner)


def test_queued_executions_have_persistent_order_without_local_edits_blocking(database):
    service, first = submitted(database)
    service.submit({"kind": "research_version"}, idempotency_key="local", budget_microusd=0, config={"mode": "local"})
    _, second = submitted(database, "second")
    owner = service.claim_owner("coordinator")
    with pytest.raises(RuntimeControlError) as error:
        service.start(second["execution_id"], owner)
    assert error.value.code == "runtime_owned"
    assert service.get_execution(second["execution_id"])["status"] == "queued"
    service.control(first["execution_id"], "stop", expected_control_revision=0, idempotency_key="stop-first")
    service.start(second["execution_id"], owner)
    service.release(owner)


def test_explicit_action_grant_does_not_break_original_scope_binding(database):
    with execution_scope(database, kind="author", budget_microusd=100):
        identity = job(database)
        with job_scope(database, identity, budget_microusd=40):
            pass
        service = RuntimeService(database.conn)
        service.grant("action:" + identity, 10, idempotency_key="action-more", reason="explicit additional action allowance")
        with job_scope(database, identity, budget_microusd=40):
            assert service.budget("action:" + identity)["limit_microusd"] == 50


@pytest.mark.parametrize("action,terminal", [("pause", "paused"), ("stop", "stopped")])
def test_effective_control_closes_active_jobs_without_rewriting_done_history(database, action, terminal):
    with execution_scope(database, kind="author", budget_microusd=100) as execution:
        pending = job(database, "pending")
        done = job(database, "done")
        require_job(database.conn, pending)
        require_job(database.conn, done)
        database.execute("UPDATE jobs SET status='done',result='{}',finished_at='original-time' WHERE job_id=?", (done,))
        database.conn.commit()
        RuntimeService(database.conn).control(execution["execution_id"], action, expected_control_revision=0, idempotency_key=action)
    assert RuntimeService(database.conn).get_execution(execution["execution_id"])["status"] == terminal
    assert database.fetchone("SELECT status FROM jobs WHERE job_id=?", (pending,))["status"] == "blocked"
    assert dict(database.fetchone("SELECT status,finished_at FROM jobs WHERE job_id=?", (done,))) == {"status": "done", "finished_at": "original-time"}
    assert database.fetchone("SELECT 1 FROM events WHERE kind='execution_job_interrupted' AND reference=?", (pending,))


from tests.framework.test_research_versions import research


def test_path_binding_and_guard_use_cursor_without_rebuilding_science(research, monkeypatch):
    from edara.framework.policy import tree_store
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.execution.store import transaction
    db, _, _ = research
    rt = RuntimeService(db.conn)
    rt.initialize()
    tree_store.ensure_tree_schema(db.conn)
    cfg = {
        'mode': 'fake',
        'authorization_scope': 'research_plan',
        'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'},
    }
    with execution_scope(db, kind='policy', config=cfg, budget_microusd=100) as execution:
        tree_store.insert_branch(
            db.conn,
            branch_id='br-init',
            execution_id=execution['execution_id'],
            artifact_id='art-init',
            kind='idea',
            fork_reason='initial',
        )
        parent = start_job(db, kind='parent', phase='fixture', payload={})
        with job_scope(db, parent):
            child = start_job(db, kind='child', phase='fixture', payload={})
        with transaction(db.conn):
            rt.check_job_dependencies(child)
        binding = json.loads(db.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?', (child,))['input_bindings_json'])
        assert binding['active_path_revision'] == tree_store.current_cursor(db.conn)['revision'] == 0
        rt.update_tree_cursor(execution['execution_id'], active_branch_id='br-new', tree_status='active')
        assert tree_store.current_cursor(db.conn)['revision'] == 1
        with pytest.raises(RuntimeControlError) as caught:
            rt.check_job_dependencies(child)
        assert caught.value.code == 'runtime_inputs_changed'
        # A child cannot silently refresh an inherited old revision.
        with job_scope(db, parent):
            late = start_job(db, kind='late-child', phase='fixture', payload={})
        assert json.loads(db.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?', (late,))['input_bindings_json'])['active_path_revision'] == 0
        with pytest.raises(RuntimeControlError, match='active research path'):
            rt.check_job_dependencies(late)


@pytest.mark.parametrize('same_payload', [True, False])
def test_parallel_child_claim_is_atomic_and_bound_once(database, same_payload):
    import threading
    from edara.framework.execution.parallel import ParallelTask, run_bounded
    from edara.framework.policy.entrypoints import start_job
    barrier = threading.Barrier(3)
    with execution_scope(database, kind='parallel-claims', budget_microusd=100):
        parent = start_job(database, kind='parent', phase='fixture', payload={})
        def claim(db, index):
            barrier.wait(timeout=5)
            child = start_job(db, kind='claim', phase='fixture', payload={'member':0 if same_payload else index})
            RuntimeService(db.conn).check_job_dependencies(child)
            return child
        with job_scope(database, parent):
            result = run_bounded(database.conn, [ParallelTask(str(i), lambda db, i=i: claim(db, i)) for i in range(3)])
        assert all(x['status'] == 'done' for x in result['results'].values()), result
        children = database.fetchall("SELECT * FROM jobs WHERE kind='claim'")
        assert len(children) == (1 if same_payload else 3)
        assert {j['job_id'] for j in children} == {v['result'] for v in result['results'].values()}
        assert all(j['parent_job_id'] == parent and j['input_bindings_json'] is not None for j in children)
        assert len({j['action_scope_id'] for j in children}) == 1


def test_child_binding_failure_rolls_back_identity_and_scope(database, monkeypatch):
    from edara.framework.policy.entrypoints import start_job
    with execution_scope(database, kind='atomic-binding', budget_microusd=100):
        before = {table:[tuple(r) for r in database.fetchall('SELECT * FROM ' + table)] for table in ('jobs','execution_scopes')}
        def fail(*args):
            raise RuntimeControlError('runtime_inputs_changed', 'Frozen input changed while binding')
        monkeypatch.setattr(RuntimeService, '_job_bindings', fail)
        with pytest.raises(RuntimeControlError, match='Frozen input changed'):
            start_job(database, kind='unbound', phase='fixture', payload={})
        assert {table:[tuple(r) for r in database.fetchall('SELECT * FROM ' + table)] for table in before} == before


def test_zero_budget_pauses_without_dispatch(tmp_path, monkeypatch):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import FIXTURE_OUTPUT
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.test_ui_server import _workspace
    workspace = _workspace(tmp_path)
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        raise AssertionError("Zero budget must not dispatch")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    db = Database(workspace / "research.db")
    try:
        RuntimeService(db.conn).initialize()
        RuntimeService(db.conn).open_budget(0, idempotency_key="open-zero")
        with execution_scope(db, kind="policy", budget_microusd=0, config={"mode": "live"}):
            job = start_job(db, kind="fixture_cost", phase="p4b", payload={})
            client = LiveModelClient(db, _profile(), budget_microusd=0)
            with pytest.raises(FrameworkError) as err:
                client.complete_json("system", "user", job_id=job, kind="fixture_cost", output_contract=FIXTURE_OUTPUT)
            assert err.value.code == "budget_exceeded"
            assert not sent
    finally:
        db.close()


def test_action_cap_blocks_quote_before_any_dispatch(tmp_path, monkeypatch):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import _prepared, FIXTURE_OUTPUT
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.test_ui_server import _workspace
    workspace = _workspace(tmp_path)
    _, prepared = _prepared()
    quote = prepared.quote.cost_bound_microusd
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        raise AssertionError("Action cap must block before dispatch")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    db = Database(workspace / "research.db")
    try:
        with execution_scope(db, kind="policy", budget_microusd=quote - 1, config={"mode": "live"}) as execution:
            job = start_job(db, kind="fixture_cost", phase="p4b", payload={})
            client = LiveModelClient(db, _profile(), budget_microusd=quote * 2)
            with pytest.raises(FrameworkError) as err:
                client.complete_json("system", "user", job_id=job, kind="fixture_cost", output_contract=FIXTURE_OUTPUT)
            assert err.value.code == "budget_exceeded"
            assert not sent
            assert RuntimeService(db.conn).budget("run:" + execution["execution_id"])["outstanding_hold_microusd"] == 0
    finally:
        db.close()
