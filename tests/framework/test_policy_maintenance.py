"""Selection maintenance uses real Policy, R1 and R2 SQLite identities."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import (current_context, execution_scope, job_scope, require_job,
                                                selection_maintenance_scope)
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.offers import offers_from_view, compile_selection
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_policy_research_loop import decision_for, selection_for
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def _job(db, identity, kind, phase, payload, execution_id, parent, *, status="running", result=None):
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (identity, "research", kind, phase, status, canonical(payload), canonical(result) if result else None, "now"))
    db.conn.commit()
    RuntimeService(db.conn).bind_job(identity, execution_id, parent_job_id=parent)
    return identity


def _policy_step(db, execution, contract, selection_revision, *, audit=True):
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    observation = snapshot(db.conn, budget_microusd=100_000)
    offers = offers_from_view(observation)
    chosen = selection_for([item.model_dump(mode="json") for item in offers],
        decision_for(observation, "select_candidate", parameters={"operation": "withdraw"},
                     reason="Reconsider the selected direction without new provider sends."))
    decision = compile_selection(next(item for item in offers if item.offer_id == chosen.offer_id), chosen).model_dump(mode="json")
    assert decision["expected_selection_revision"] == selection_revision and decision["budget_microusd"] == 0
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,"
               "config_sha256,config_json,execution_id,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("policy-run", "fixture", "fake", "fixed-policy", "independent-audit", 10, 100_000,
                execution["config_sha256"], canonical(execution["config"]), execution["execution_id"], "running", "now"))
    db.conn.commit()
    payload = {"policy_run_id": "policy-run", "step_id": "selection-step", "decision": decision}
    action = _job(db, "selection-action", "policy_dispatch", "policy_dispatch", payload,
                  execution["execution_id"], execution["execution_id"])
    result = {"verdict": "approve", "reason": "The proposed withdrawal preserves all scientific and expense history", "required_changes": []}
    auditor = _job(db, "selection-audit", "policy_audit", "policy_audit", payload,
                   execution["execution_id"], execution["execution_id"], status="done", result=result) if audit else None
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,"
               "audit_json,status,created_at,audit_job_id,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("selection-step", "policy-run", 0, "withdraw-step", "observation", "select_candidate", canonical(decision),
                canonical(result) if audit else None, "running", "now", auditor, action))
    db.conn.commit()
    maintenance = _job(db, "selection-maintenance", "policy_selection_maintenance", "research", payload,
                       execution["execution_id"], action)
    return action, maintenance, decision


def _selected(research):
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    approve(db, service, first)
    service.promote(promotion(service, first))
    ensure_schema(db)
    return db, service, contract


def _withdraw(service, contract, maintenance):
    preview = service.preview_rollback({"target_version_id": None,
        "expected_selection_revision": service.selection_revision(),
        "expected_topic_contract_version": contract["version_id"], "reason": "Reconsider the selected direction"})
    assert preview["applicable"], preview
    return service.apply_rollback({"preview": preview, "idempotency_key": "withdraw",
        "execution_context": {"source": "policy", "actor": "policy-selector", "job_id": maintenance,
                              "policy_run_id": "policy-run", "policy_step_id": "selection-step",
                              "execution_id": current_context(service.conn)["execution_id"]}})


def test_audited_policy_withdraws_at_zero_send_boundary_without_fake_pause(research, monkeypatch):
    db, service, contract = _selected(research)
    # Historical uncertainty is retained, not silently released by selection maintenance.
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,held_microusd,created_at,updated_at) "
               "VALUES('historical-unknown','old-job','review','live','fixture','unknown',7,19,'old','old')")
    db.conn.commit()
    science = [dict(value) for value in db.fetchall("SELECT * FROM research_versions")]
    calls = [dict(value) for value in db.fetchall("SELECT * FROM calls")]
    from edara.framework.providers import live
    async def forbidden(*args, **kwargs):
        raise AssertionError("Maintenance must not reach network transport")
    monkeypatch.setattr(live, "send_raw", forbidden)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _policy_step(db, execution, contract, service.selection_revision())
        with job_scope(db, action), job_scope(db, maintenance):
            assert "runtime_not_quiescent" in service.preview_rollback({"target_version_id": None,
                "expected_selection_revision": service.selection_revision(), "expected_topic_contract_version": contract["version_id"],
                "reason": "Reconsider selection"})["blocking_reasons"]
            with selection_maintenance_scope(db, maintenance):
                assert RuntimeService(db.conn).get_execution(execution["execution_id"])["desired_control"] == "run"
                assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "running"
                with pytest.raises(FrameworkError) as refused:
                    require_job(db.conn, maintenance)
                assert refused.value.code == "runtime_maintenance_only"
                client = LiveModelClient(db, _profile(), budget_microusd=100_000)
                with pytest.raises(FrameworkError) as refused:
                    client.complete_json("fixture", "must not send", job_id=maintenance, kind="policy_author_method")
                assert refused.value.code == "runtime_maintenance_only"
                receipt = _withdraw(service, contract, maintenance)
                assert receipt["job_id"] == maintenance
                assert service.current_selection() is None
            assert not current_context(db.conn).get("selection_maintenance")
    assert [dict(value) for value in db.fetchall("SELECT * FROM research_versions")] == science
    assert [dict(value) for value in db.fetchall("SELECT * FROM calls")] == calls
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == 19
    assert db.fetchone("SELECT COUNT(*) n FROM execution_control_events")["n"] == 0


@pytest.mark.parametrize("fault", ["missing_audit", "wrong_decision", "wrong_parent", "publisher", "inflight"])
def test_maintenance_requires_actual_authority_and_quiescent_publisher_chain(research, fault):
    db, service, contract = _selected(research)
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _policy_step(db, execution, contract, service.selection_revision(), audit=fault != "missing_audit")
        if fault == "wrong_decision":
            db.execute("UPDATE jobs SET payload=? WHERE job_id=?", (canonical({"step_id": "selection-step",
                "decision": {**decision, "reason": "An unaudited replacement"}}), maintenance))
        elif fault == "wrong_parent":
            db.execute("UPDATE jobs SET parent_job_id=? WHERE job_id=?", (execution["execution_id"], maintenance))
        elif fault == "publisher":
            _job(db, "another-publisher", "author", "p2", {}, execution["execution_id"], execution["execution_id"])
        elif fault == "inflight":
            operations, _ = _prepare(db)
            operations.claim("op-1")
            db.execute("UPDATE jobs SET status='done' WHERE job_id='job-1'")
        db.conn.commit()
        selected = service.current_selection()
        with job_scope(db, action):
            # Do not rebind the deliberately wrong parent via job_scope.
            with pytest.raises(FrameworkError) as blocked:
                with selection_maintenance_scope(db, maintenance):
                    pytest.fail("An invalid maintenance boundary was entered")
        expected = "runtime_not_quiescent" if fault in {"publisher", "inflight"} else "selection_maintenance_unbound"
        assert blocked.value.code == expected
        assert service.current_selection() == selected


def test_external_running_execution_still_blocks_policy_maintenance(research):
    db, service, contract = _selected(research)
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _policy_step(db, execution, contract, service.selection_revision())
        external = RuntimeService(db.conn).submit({"kind": "independent-author"}, idempotency_key="external", budget_microusd=0)
        db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (external["execution_id"],))
        db.conn.commit()
        with job_scope(db, action), job_scope(db, maintenance), selection_maintenance_scope(db, maintenance):
            preview = service.preview_rollback({"target_version_id": None,
                "expected_selection_revision": service.selection_revision(), "expected_topic_contract_version": contract["version_id"],
                "reason": "Withdraw the current selection"})
            assert not preview["applicable"]
            assert "runtime_not_quiescent" in preview["blocking_reasons"]
        assert service.current_selection() is not None


def test_maintenance_rechecks_new_publisher_and_control_change_at_publication(research):
    db, service, contract = _selected(research)
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _policy_step(db, execution, contract, service.selection_revision())
        with job_scope(db, action), job_scope(db, maintenance), selection_maintenance_scope(db, maintenance):
            db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,execution_id,parent_job_id) "
                       "VALUES('late','research','author','p2','running','{}','now',?,?)", (execution["execution_id"], execution["execution_id"]))
            db.conn.commit()
            with pytest.raises(FrameworkError) as blocked:
                RuntimeService(db.conn).assert_publish(maintenance)
            assert blocked.value.code == "runtime_not_quiescent"
            db.execute("UPDATE jobs SET status='done' WHERE job_id='late'")
            db.conn.commit()
            RuntimeService(db.conn).control(execution["execution_id"], "pause", expected_control_revision=0,
                idempotency_key="actual-pause", reason="A user changed control")
            with pytest.raises(FrameworkError) as paused:
                RuntimeService(db.conn).assert_publish(maintenance)
            assert paused.value.code in {"runtime_paused", "runtime_control_changed", "selection_maintenance_unbound"}
