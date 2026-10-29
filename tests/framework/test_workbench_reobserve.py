from __future__ import annotations

import json
from contextvars import Context

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.ui.server import create_app
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, PacketAuthor, TracingDispatcher, choose_design_action, decision_for,
    seed_design_problems,
)
from tests.framework.test_research_versions import research, idea_request, approve, promotion


@pytest.mark.parametrize("boundary", ["edit", "pause", "stop", "unknown"])
def test_human_edit_reobserves_only_at_an_authorized_safe_boundary(research, monkeypatch, boundary):
    db, scientific, contract = research
    first = scientific.create_version(idea_request(contract))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    seed_design_problems(db, scientific, contract, first)
    client = TestClient(create_app([db.path.parent]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    author = LiveModelClient(db, profile, budget_microusd=100_000, phase="p2")
    sent, edits = [], []

    def choose(observation):
        if any(json.loads(step["result_json"] or "{}").get("code") == "human_inputs_changed"
               for step in observation["recent_steps"]):
            current = next(v for v in observation["candidates"] if v["artifact_id"] == first["artifact_id"])
            assert current["version_id"] == edits[0]["version_id"]
            return decision_for(observation, "inspect", target="e1")
        return choose_design_action(observation).model_copy(update={"budget_microusd": 50_000})

    policy = ObservingPolicy(choose)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                      audit_model=policy, max_steps=2, budget_microusd=100_000,
                      config={"fixture_author_model_config": profile.model_dump(mode="json")})

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        assert packet["upstream"][0]["version_id"] == first["version_id"]
        sent.append(prepared.request_fingerprint)
        request = idea_request(contract, head=first["version_id"], key="human-edit-during-author",
            payload={**first["payload"], "falsifier": "The human explicitly changes the prospective falsification condition."}).model_dump(mode="json")
        request["execution_context"] = {"source": "human", "actor": "researcher"}
        saved = Context().run(client.post, f"/api/runs/{run}/artifacts/{first['artifact_id']}/versions", json=request)
        assert saved.status_code == 200, saved.text
        edits.append(saved.json())
        if boundary in {"pause", "stop"}:
            runtime = RuntimeService(db.conn)
            execution = runtime.get_execution(loop.execution_id)
            runtime.control(loop.execution_id, boundary, expected_control_revision=execution["control_revision"],
                            idempotency_key="human-control-" + boundary, reason="The user controls the original run.")
        if boundary == "unknown":
            raise FrameworkError("outcome_unknown", "The original request might have reached its provider.")
        return _raw(prepared, content=json.dumps(PacketAuthor(db).response(packet)))

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    result = loop.run()
    runtime = RuntimeService(db.conn)
    assert len(sent) == 1
    assert scientific.head(first["artifact_id"])["version_id"] == edits[0]["version_id"]
    assert not any(v["kind"] == "method" for v in scientific.snapshot()["artifacts"])
    after = runtime.get_execution(loop.execution_id)
    if boundary == "edit":
        assert result["status"] == "paused"
        assert [item["action"] for item in dispatcher.dispatched] == ["author_artifact", "inspect"]
        assert after["status"] == "paused"
        assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='scientific_work_superseded'")["n"] == 1
    elif boundary in {"pause", "stop"}:
        assert after["status"] == {"pause": "paused", "stop": "stopped"}[boundary]
        assert len(dispatcher.dispatched) == 1
    else:
        assert after["status"] == "waiting"
        assert runtime.budget()["unknown_hold_microusd"] > 0
        assert len(dispatcher.dispatched) == 1
    assert not db.fetchone("SELECT 1 FROM execution_control_events WHERE action='resume'")


@pytest.mark.parametrize("boundary", ["edit", "pause", "stop"])
def test_contract_http_edit_atomically_updates_mandate_and_prevents_old_dispatch(research, boundary):
    from edara.framework.policy.models import AuditDecision
    from edara.framework.policy.science import PolicyScienceService

    db, scientific, contract = research
    first = scientific.create_version(idea_request(contract))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    science = seed_design_problems(db, scientific, contract, first)
    original_mandate = science.mandate()
    client = TestClient(create_app([db.path.parent]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    author = PacketAuthor(db)
    edits = []
    def choose(observation):
        if edits:
            assert observation["research"]["topic_contract"]["version_id"] == edits[0]["version"]["version_id"]
            assert observation["mandate"]["version_id"] == edits[0]["mandate"]["version_id"]
            assert any(step["status"] == "stale" for step in observation["recent_steps"])
            return decision_for(observation, "inspect", target="e1")
        assert observation["research"]["topic_contract"]["version_id"] == contract["version_id"]
        return choose_design_action(observation)
    def edit_during_audit(decision, observation, job_id):
        assert decision.action == "author_artifact" and decision.artifact_kind == "method"
        payload = {**contract["payload"], "user_constraints": [*contract["payload"]["user_constraints"],
                    "A human explicitly narrows the admissible claims to these observations."]}
        request = {"payload": payload, "expected_version": contract["version_id"],
                   "idempotency_key": "contract-edit-during-audit", "reason": "Change the actual human research constraints",
                   "execution_context": {"source": "human", "actor": "researcher"}}
        saved = Context().run(client.post, f"/api/runs/{run_id}/topic-contract/versions", json=request)
        assert saved.status_code == 200, saved.text
        edits.append(saved.json())
        current = edits[0]["version"]["version_id"]
        assert scientific.current_contract()["version_id"] == current
        assert science.mandate()["topic_contract_version"] == current
        assert science.mandate()["version_id"] != original_mandate["version_id"]
        event = json.loads(db.fetchone("SELECT payload FROM events WHERE kind='workbench_contract_saved' AND reference=?", (current,))["payload"])
        assert event == {"source": "human", "job_id": edits[0]["job_id"],
                         "previous_version": contract["version_id"], "version_id": current}
        local = RuntimeService(db.conn).get_execution(event["job_id"])
        assert local["source"] == "human" and local["config"]["mode"] == "local" and local["status"] == "completed"
        if boundary in {"pause", "stop"}:
            execution = RuntimeService(db.conn).get_execution(loop.execution_id)
            RuntimeService(db.conn).control(loop.execution_id, boundary,
                expected_control_revision=execution["control_revision"], idempotency_key="contract-edit-" + boundary,
                reason="The user retains control over the original execution.")
        return AuditDecision(verdict="approve", reason="The audit retains its original snapshot; dispatch must recheck current science.")
    policy = ObservingPolicy(choose, audit=edit_during_audit)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=2, budget_microusd=100_000)
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    result = loop.run()
    assert len(edits) == 1 and not author.requests
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    assert not any(item["kind"] == "method" for item in scientific.snapshot()["artifacts"])
    old_step = db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0", (loop.run_id,))
    assert old_step["action_job_id"] is None
    if boundary == "edit":
        assert old_step["status"] == "stale" and result["status"] == "paused"
        assert [item["action"] for item in dispatcher.dispatched] == ["inspect"]
        assert len(policy.observations) == 2
    else:
        assert not dispatcher.dispatched and len(policy.observations) == 1
        assert RuntimeService(db.conn).get_execution(loop.execution_id)["status"] == {"pause": "paused", "stop": "stopped"}[boundary]
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='workbench_contract_saved'")["n"] == 1
    assert not db.fetchone("SELECT 1 FROM execution_control_events WHERE action='resume'")

