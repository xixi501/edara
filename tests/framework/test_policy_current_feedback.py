"""New observation labels preserve facts and leave saved observations untouched."""
from __future__ import annotations

from copy import deepcopy
import json

from edara.framework.execution.service import RuntimeService
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.observation_projection import compact_observation, compact_policy_observation
from edara.framework.policy.research_observation import _annotate_current_feedback, snapshot
from edara.framework.policy.search_contract import availability
from edara.framework.scout.runner import search_history
from tests.framework.test_research_versions import research


def test_result_boundaries_do_not_replace_history_or_infer_action_success():
    states = ["queued", "running", "draining", "waiting", "paused", "completed", "failed"]
    historical = {"status": "output_blocked", "error": "Original schema error"}
    view = {"runtime": {"executions": [{"execution_id": state, "status": state, "result": deepcopy(historical)} for state in states]},
            "recent_steps": [{"status": "done", "result_json": json.dumps({"status": "done"})},
                             {"status": "done", "result_json": "not-json"}], "search_availability": {}}
    result = _annotate_current_feedback(view)
    for execution in result["runtime"]["executions"]:
        assert execution["result"] == historical
        assert execution["result_scope"] == ("previous_boundary" if execution["status"] in states[:3] else "current_boundary")
    assert result["recent_steps"][0]["action_outcome"] == {"status": "done"}
    assert "executed" not in result["recent_steps"][0]["action_outcome"]
    assert result["recent_steps"][1]["result_json"] == "not-json"
    assert "action_outcome" not in result["recent_steps"][1]


def test_new_readonly_snapshot_exposes_not_executed_beside_completed_step_record(research, monkeypatch):
    db, _, _ = research
    ensure_schema(db)
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit({"kind": "policy"}, idempotency_key="feedback-run", source="test", actor="fixture",
                               budget_microusd=0, config={"mode": "fake"})
    previous = {"status": "output_blocked", "error": "Original audit shape failure"}
    runtime.finish(execution["execution_id"], "waiting", result=previous)
    runtime.control(execution["execution_id"], "resume", expected_control_revision=0, idempotency_key="feedback-resume")
    outcome = {"status": "not_executed", "code": "conclusion_requirements_open", "error": "Independent fulfillment is still required"}
    raw = json.dumps(outcome)
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,"
               "status,error,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("feedback-step", "fixture", 0, "feedback-step", "frozen", "conclude", "{}", "done", None, raw, "now"))
    db.conn.commit()
    before = db.conn.total_changes
    schema = db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    monkeypatch.setattr(RuntimeService, "initialize", lambda *a: (_ for _ in ()).throw(AssertionError("No initialization in snapshot")))
    db.conn.execute("PRAGMA query_only=ON")
    view = snapshot(db.conn)
    projected = compact_policy_observation(view)
    for value in (view, projected):
        saved = next(item for item in value["runtime"]["executions"] if item["execution_id"] == execution["execution_id"])
        assert saved["status"] == "queued" and saved["result_scope"] == "previous_boundary"
        assert saved["result"]["error"] == previous["error"]
        step = value["recent_steps"][0]
        assert step["status"] == "done" and step["status_scope"] == "step_record"
        assert step["error"] is None
        assert step["action_outcome"] == {**outcome, "executed": False}
    assert db.fetchone("SELECT result_json FROM policy_steps WHERE step_id='feedback-step'")["result_json"] == raw
    assert db.conn.total_changes == before
    assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
    db.conn.execute("PRAGMA query_only=OFF")


def test_source_labels_do_not_change_cooldown_dispatch_or_turn_historical_403_into_permanent_ban(research):
    db, _, _ = research
    original = {"source_results": [{"source": "arxiv", "status": "done"},
                                   {"source": "semantic_scholar", "status": "failed", "error_code": "search_http_error"}],
                "transport_receipts": [{"source": "semantic_scholar", "status_code": 403, "received_at": "2020-01-01T00:00:00+00:00"},
                                       {"source": "openalex", "status_code": 429, "received_at": "2099-01-01T00:00:00+00:00", "retry_after_seconds": 300}],
                "works": [], "hit_ids": []}
    encoded = json.dumps(original)
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
               ("source-history", "fixture", "scout_query", "scout", "partial", "{}", encoded, "2020-01-01T00:00:00+00:00"))
    db.conn.commit()
    sources = "arxiv,semantic_scholar,openalex"
    expected = availability(search_history(db.conn), sources=sources)
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    result = snapshot(db.conn, search_sources=sources)["search_availability"]
    assert {key: result[key] for key in expected} == expected
    assert result["available"] and result["available_sources"] == ["arxiv", "semantic_scholar"]
    assert result["blocked_sources"] == ["openalex"]
    assert result["available_scope"] == "attempt_eligibility"
    assert result["current_health"] == "not_probed" and result["historical_error_scope"] == "original_query_only"
    assert db.fetchone("SELECT result FROM jobs WHERE job_id='source-history'")["result"] == encoded
    assert db.conn.total_changes == before
    db.conn.execute("PRAGMA query_only=OFF")


def test_saved_observation_projectors_never_backfill_new_snapshot_feedback():
    old = {"runtime": {"executions": [{"execution_id": "old-execution", "status": "running",
                                      "result": {"status": "output_blocked", "error": "Old failure"}}]},
           "recent_steps": [{"step_id": "old-step", "status": "done", "action": "conclude", "error": None,
                             "result_json": json.dumps({"status": "not_executed", "code": "conclusion_requirements_open", "error": "Original obligation"})}],
           "search_availability": {"available": True, "available_sources": ["source"]}}
    frozen = deepcopy(old)
    for projector in (compact_observation, compact_policy_observation):
        result = projector(old)
        assert "result_scope" not in result["runtime"]["executions"][0]
        assert "action_outcome" not in result["recent_steps"][0]
        assert "status_scope" not in result["recent_steps"][0]
        assert "available_scope" not in result["search_availability"]
        assert old == frozen
