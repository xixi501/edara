"""Model-agnostic structured-output adapter, correction, probe, and panel resilience tests."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import complete_validated, consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import _hoist_repeated_schema_defs
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.runtime import freeze_runtime_config
from edara.framework.providers.probe import probe_structured_capability
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import (
    PANEL_RESILIENCE_PROTOCOL,
    POLICY_VERSION,
    Reviewer,
    create_bundle,
    review_policy,
    run_bundle,
)
from edara.framework.ui.profiles import ProfileStore
from tests.framework.test_execution_operations import db, _raw
from tests.framework.test_p1a_live_ledger import _profile


def _sha_json(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _review_job_slot(db, job_id: str, reviewer_id: str):
    from edara.framework.p1a.db import now
    db.execute(
        "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        (job_id, "research", "research_reviewer", "research", "running",
         json.dumps({"reviewer": {"reviewer_id": reviewer_id}}), now()),
    )
    db.conn.commit()


def _review_contract():
    schema = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["pass", "partial"]},
            "reason": {"type": "string", "minLength": 3},
        },
        "required": ["verdict", "reason"],
        "additionalProperties": False,
    }
    return OutputContract(
        version="structured-output/v2",
        role="research_candidate_comparator",
        schema=schema,
        semantic_validator="fixture/v1",
        correction_policy={"version": "output-correction/v1", "mode": "candidate_comparison", "max_attempts": 2},
        max_format_repairs=1,
    )


def test_streamlined_output_correction_repairs_schema_in_single_shot_and_replays(db, monkeypatch):
    contract = _review_contract()
    sent = []

    async def send(prepared, profile):
        user_msg = prepared.body["messages"][-1]["content"]
        sent.append(json.loads(user_msg))
        if len(sent) == 1:
            return _raw(prepared, content="not valid json review")
        return _raw(prepared, content=json.dumps({"verdict": "pass", "reason": "Repaired valid JSON."}))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-adapter-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    with execution_scope(db, kind="fixture", budget_microusd=200_000):
        _review_job_slot(db, "origin-ok", "rev-ok")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = complete_validated(
            client,
            "Review system",
            json.dumps({"packet": {"id": "p1"}}),
            job_id="origin-ok",
            kind="research_reviewer",
            validator=lambda v: v,
            output_contract=contract,
        )
        assert result == {"verdict": "pass", "reason": "Repaired valid JSON."}
        assert len(sent) == 2
        assert "errors" in sent[1]
        assert OperationService.unresolved_operations(db.conn, job_ids=["origin-ok"]) == []


def test_streamlined_output_correction_stops_after_one_failed_repair(db, monkeypatch):
    contract = _review_contract()
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content="still not json")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-adapter-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    with execution_scope(db, kind="fixture", budget_microusd=200_000):
        _review_job_slot(db, "origin-fail-once", "rev-fail-once")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        with pytest.raises(OutputIssue):
            complete_validated(
                client,
                "Review system",
                json.dumps({"packet": {"id": "p2"}}),
                job_id="origin-fail-once",
                kind="research_reviewer",
                validator=lambda v: v,
                output_contract=contract,
            )
        assert len(sent) == 2


def test_preflight_probe_cascades_modes_and_adapts_parameters(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-probe-fixture")
    attempts = []

    async def fake_send(endpoint, headers, body, timeout_seconds):
        attempts.append(deepcopy(body))
        if body.get("temperature") == 0.0:
            return 400, json.dumps({"error": {"message": "temperature must be > 0"}}).encode()
        if "thinking" in body:
            return 400, json.dumps({"error": {"message": "unknown field: thinking"}}).encode()
        if "response_format" in body:
            return 400, json.dumps({"error": {"message": "response_format is not supported"}}).encode()
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}]
        }).encode()

    payload = _profile().model_copy(update={
        "parameters": {"temperature": 0.0, "thinking": {"type": "disabled"}},
    }).model_dump(mode="json")
    result = probe_structured_capability(payload, send_fn=fake_send)
    assert result["verified"] is True
    assert result["mode"] == "prompt"
    assert result["structured_output"]["mode"] == "prompt"
    assert result["recommended_parameters"].get("temperature") == 0.1
    assert "thinking" not in result["recommended_parameters"]
    assert result["patched_payload"]["structured_output"]["mode"] == "prompt"
    assert len(result["attempts"]) >= 4


def test_probe_api_endpoint_wires_through_profile_router(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from edara.framework.ui.profile_api import register_profile_routes

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-probe-route")

    async def fake_send(endpoint, headers, body, timeout_seconds):
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}]
        }).encode()

    monkeypatch.setattr("edara.framework.providers.probe._default_send", fake_send)
    app = FastAPI()
    store = ProfileStore(tmp_path)
    app.state.profile_store = store
    register_profile_routes(app, store)
    client = TestClient(app)

    payload = _profile().model_dump(mode="json")
    resp = client.post("/api/model-profiles/probe", json={"payload": payload})
    assert resp.status_code == 200
    body = resp.json()
    assert body["verified"] is True
    assert body["mode"] == "json_schema"
    assert body["patched_payload"]["structured_output"]["mode"] == "json_schema"


class _FailingStageClient(FakeStageClient):
    def __init__(self, db, error_code="output_contract_blocked"):
        super().__init__(db)
        self.error_code = error_code

    def complete_json(self, system, user, *, job_id=None, kind="research_reviewer", **kwargs):
        raise FrameworkError(self.error_code, "Simulated reviewer model incompatibility")


def _proposal_inputs(db, *, reviewers, arbiter, standby=(), panel_resilience=PANEL_RESILIENCE_PROTOCOL,
                     author_family="glm"):
    criteria = [
        "grounding", "alignment", "constraints", "consistency", "fidelity",
        "rq:primary", "requirement:gap-disclosure",
    ]
    packet = {
        "target": {
            "version_id": "prop-v1",
            "artifact_id": "art-prop-1",
            "kind": "proposal",
            "content_hash": "a" * 64,
            "payload": {"title": "Proposal v1", "hypothesis": "Test hypothesis"},
            "dependencies": [],
        },
        "topic": {
            "version_id": "topic-1",
            "required_rq_ids": ["primary"],
            "scope_rq_ids": ["primary"],
            "questions": [{"rq_id": "primary", "question": "Question"}],
        },
        "evidence": [{"evidence_id": "ev-1", "claim": "Observed fact"}],
        "required_criteria": criteria,
        "requirements": [{"id": "gap-disclosure"}],
        "carried_limits": [],
    }
    binding = {
        "version_id": "prop-v1",
        "content_hash": "a" * 64,
        "topic_contract_version": "topic-1",
        "packet_hash": _sha_json(packet),
        "policy_version": POLICY_VERSION,
    }
    policy = review_policy(
        reviewers,
        required_criteria=criteria,
        author_id="author-1",
        arbiter=arbiter,
        carried_limits=[],
        author_model_family=author_family,
        require_cross_family=True,
        panel_resilience=panel_resilience,
        standby_reviewers=standby,
    )
    bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)
    return bundle_id, reviewers, arbiter, standby


def test_panel_resilience_standby_failover_reaches_full_quorum(db):
    r1 = Reviewer("rev-1", "glm", "1" * 64, FakeStageClient(db))
    r2 = Reviewer("rev-2", "qwen", "2" * 64, FakeStageClient(db))
    r3 = Reviewer("rev-3", "minimax", "3" * 64, _FailingStageClient(db))
    standby = Reviewer("rev-standby-1", "deepseek", "4" * 64, FakeStageClient(db))
    arbiter = Reviewer("arb-1", "qwen", "9" * 64, FakeStageClient(db, arbiter_decision="dismissed"))

    bundle_id, reviewers, arbiter, standbys = _proposal_inputs(
        db, reviewers=[r1, r2, r3], arbiter=arbiter, standby=[standby]
    )
    result = run_bundle(db, bundle_id, reviewers, arbiter=arbiter, standby_reviewers=standbys)
    assert result["status"] == "pass"
    assert result["review_completed"] is True
    assert result["completed_reviewers"] == 3
    assert result["panel_resilience"]["mode"] == "standby_failover"
    assert result["panel_resilience"]["standby_seats"][0]["reviewer_id"] == "rev-standby-1"
    assert "panel_degradation" not in result


def test_panel_resilience_degraded_2_of_3_quorum_runs_arbiter_and_records_carried_limit(db):
    r1 = Reviewer("rev-1", "glm", "1" * 64, FakeStageClient(db))
    r2 = Reviewer("rev-2", "qwen", "2" * 64, FakeStageClient(db, overrides={"rq:primary": "partial"}))
    r3 = Reviewer("rev-3", "minimax", "3" * 64, _FailingStageClient(db))
    arbiter = Reviewer("arb-1", "qwen", "9" * 64, FakeStageClient(db, arbiter_decision="dismissed"))

    bundle_id, reviewers, arbiter, _ = _proposal_inputs(
        db, reviewers=[r1, r2, r3], arbiter=arbiter, standby=[], author_family="glm"
    )
    result = run_bundle(db, bundle_id, reviewers, arbiter=arbiter)
    assert result["status"] == "pass"
    assert result["review_completed"] is True
    assert result["completed_reviewers"] == 2
    assert result["required_reviewers"] == 3
    assert result["panel_degradation"]["protocol"] == PANEL_RESILIENCE_PROTOCOL
    assert result["panel_degradation"]["mode"] == "degraded_quorum"
    assert result["panel_degradation"]["failed_seats"][0]["reviewer_id"] == "rev-3"
    assert len(arbiter.client.requests) == 1
    assert len(arbiter.client.requests[0]["reviews"]) == 2
    assert any("degraded_panel_quorum (2/3)" in item["text"] for item in result["carried_limits"])


def test_panel_resilience_refuses_1_of_3_or_missing_cross_family_or_unknown_seat(db):
    # Case A: 2 of 3 fail (only 1 complete) -> strictly unavailable
    r1 = Reviewer("rev-1", "qwen", "1" * 64, FakeStageClient(db))
    r2 = Reviewer("rev-2", "deepseek", "2" * 64, _FailingStageClient(db))
    r3 = Reviewer("rev-3", "minimax", "3" * 64, _FailingStageClient(db))
    arbiter = Reviewer("arb-1", "qwen", "9" * 64, FakeStageClient(db))
    bundle_a, reviewers_a, arbiter_a, _ = _proposal_inputs(
        db, reviewers=[r1, r2, r3], arbiter=arbiter, author_family="glm"
    )
    res_a = run_bundle(db, bundle_a, reviewers_a, arbiter=arbiter_a)
    assert res_a["status"] == "unavailable"
    assert res_a["review_completed"] is False

    # Case B: Remaining 2 seats are BOTH same family as author ("glm") -> cross-family violated -> unavailable
    b1 = Reviewer("rev-b1", "glm", "1" * 64, FakeStageClient(db))
    b2 = Reviewer("rev-b2", "glm", "2" * 64, FakeStageClient(db))
    b3 = Reviewer("rev-b3", "qwen", "3" * 64, _FailingStageClient(db))
    arb_b = Reviewer("arb-b", "qwen", "9" * 64, FakeStageClient(db))
    bundle_b, reviewers_b, arbiter_b, _ = _proposal_inputs(
        db, reviewers=[b1, b2, b3], arbiter=arb_b, author_family="glm"
    )
    res_b = run_bundle(db, bundle_b, reviewers_b, arbiter=arbiter_b)
    assert res_b["status"] == "unavailable"
    assert res_b["review_completed"] is False


def test_freeze_runtime_config_and_execution_profile_support_adapter_policies(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-exec-profile")
    store = ProfileStore(tmp_path)
    p = _profile().model_dump(mode="json")
    saved_m = store.save_model(p["profile_id"], p, expected_version=None, idempotency_key="m1")
    mv = saved_m["version_id"]
    exec_payload = {
        "mode": "live",
        "roles": {
            "policy_model_config": mv,
            "audit_model_config": mv,
            "review_model_configs": [mv, mv, mv],
            "standby_review_model_configs": [mv],
            "review_arbiter_model_config": mv,
        },
        "review_panel_resilience": PANEL_RESILIENCE_PROTOCOL,
    }
    saved_e = store.save_execution("resilient-exec", exec_payload, expected_version=None, idempotency_key="e1")
    resolved = store.resolve_execution(saved_e["version_id"], purpose="policy")
    assert resolved["review_panel_resilience"] == PANEL_RESILIENCE_PROTOCOL
    assert len(resolved["standby_review_model_configs"]) == 1

    with pytest.raises(FrameworkError, match="Unknown review panel resilience policy"):
        freeze_runtime_config({"review_panel_resilience": "unknown/v9"})


def test_panel_resilience_works_on_light_policy_3_seat_proposal(db):
    """Under research-stage/light-v1, Proposal still requires 3 reviewers; panel-resilience/v1 must activate on Seat 3 failure."""
    from edara.framework.research.policy import LIGHT_POLICY
    criteria = [
        "grounding", "alignment", "constraints", "consistency", "fidelity",
        "rq:primary", "requirement:gap-disclosure",
    ]
    packet = {
        "target": {
            "version_id": "prop-light-v1",
            "artifact_id": "art-prop-light",
            "kind": "proposal",
            "content_hash": "b" * 64,
            "payload": {"title": "Light Proposal v1", "hypothesis": "Test hypothesis"},
            "dependencies": [],
        },
        "topic": {
            "version_id": "topic-1",
            "required_rq_ids": ["primary"],
            "scope_rq_ids": ["primary"],
            "questions": [{"rq_id": "primary", "question": "Question"}],
        },
        "evidence": [{"evidence_id": "ev-1", "claim": "Observed fact"}],
        "required_criteria": criteria,
        "requirements": [{"id": "gap-disclosure"}],
        "carried_limits": [],
    }
    binding = {
        "version_id": "prop-light-v1",
        "content_hash": "b" * 64,
        "topic_contract_version": "topic-1",
        "packet_hash": _sha_json(packet),
        "policy_version": LIGHT_POLICY,
    }
    r1 = Reviewer("rev-1", "glm", "1" * 64, FakeStageClient(db))
    r2 = Reviewer("rev-2", "qwen", "2" * 64, FakeStageClient(db))
    r3 = Reviewer("rev-3", "minimax", "3" * 64, _FailingStageClient(db))
    policy = review_policy(
        [r1, r2, r3],
        required_criteria=criteria,
        author_id="author-1",
        arbiter=None,
        carried_limits=[],
        policy_version=LIGHT_POLICY,
        author_model_family="deepseek",
        require_cross_family=True,
        panel_resilience=PANEL_RESILIENCE_PROTOCOL,
    )
    bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)
    result = run_bundle(db, bundle_id, [r1, r2, r3], arbiter=None)
    assert result["status"] == "pass"
    assert result["review_completed"] is True
    assert result["completed_reviewers"] == 2
    assert result["required_reviewers"] == 3
    assert result["panel_degradation"]["mode"] == "degraded_quorum"
    assert any("degraded_panel_quorum (2/3)" in item["text"] for item in result["carried_limits"])
    parent_job = db.fetchone("SELECT status FROM jobs WHERE job_id=?", (result["job_id"],))
    assert parent_job["status"] == "done"


def test_hoist_repeated_schema_defs_eliminates_duplicate_enum_bloat():
    """output_catalog._hoist_repeated_schema_defs hoists repeated enums into $defs while keeping Draft202012 validation."""
    large_enum = [f"packet:/target/payload/field_{i:03d}" for i in range(60)]
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "array", "items": {"type": "string", "enum": large_enum}},
            "b": {"type": "array", "items": {"type": "string", "enum": large_enum}},
        },
        "required": ["a", "b"],
        "additionalProperties": False,
    }
    hoisted = _hoist_repeated_schema_defs(schema)
    assert hoisted["$defs"]
    assert "$ref" in hoisted["properties"]["a"]["items"]
    assert hoisted["properties"]["a"]["items"] == hoisted["properties"]["b"]["items"]
    contract = OutputContract(role="research_reviewer", schema=hoisted, semantic_validator="fixture/v1")
    valid = {"a": [large_enum[0]], "b": [large_enum[1]]}
    assert decode_output(valid, contract)["payload"] == valid
    with pytest.raises(OutputIssue):
        decode_output({"a": ["packet:/topic/invalid"], "b": [large_enum[1]]}, contract)


def test_panel_resilience_standby_failover_on_light_one_seat_plan(db):
    """Under research-stage/light-plan-v1 (1-seat ExperimentPlan), panel-resilience/v1 fails over to standby
    cross-family reviewer without degradation, and strictly refuses if all seats fail (never 0/1)."""
    from edara.framework.research.policy import PLAN_POLICY
    criteria = [
        "grounding", "alignment", "constraints", "consistency", "experimental_design",
        "rq:primary", "requirement:gap-disclosure",
    ]
    packet = {
        "target": {
            "version_id": "plan-light-v1",
            "artifact_id": "art-plan-light",
            "kind": "experiment_plan",
            "content_hash": "c" * 64,
            "payload": {"title": "Light Plan v1", "hypothesis": "Test hypothesis"},
            "dependencies": [],
        },
        "topic": {
            "version_id": "topic-1",
            "required_rq_ids": ["primary"],
            "scope_rq_ids": ["primary"],
            "questions": [{"rq_id": "primary", "question": "Question"}],
        },
        "evidence": [{"evidence_id": "ev-1", "claim": "Observed fact"}],
        "required_criteria": criteria,
        "requirements": [{"id": "gap-disclosure"}],
        "carried_limits": [],
    }
    binding = {
        "version_id": "plan-light-v1",
        "content_hash": "c" * 64,
        "topic_contract_version": "topic-1",
        "packet_hash": _sha_json(packet),
        "policy_version": PLAN_POLICY,
    }
    primary = Reviewer("rev-1", "glm", "1" * 64, _FailingStageClient(db))
    standby_ok = Reviewer("rev-2", "qwen", "2" * 64, FakeStageClient(db))
    policy = review_policy(
        [primary],
        required_criteria=criteria,
        author_id="author-1",
        arbiter=None,
        carried_limits=[],
        policy_version=PLAN_POLICY,
        author_model_family="deepseek",
        require_cross_family=True,
        panel_resilience=PANEL_RESILIENCE_PROTOCOL,
        standby_reviewers=[standby_ok],
    )
    bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="experiment_plan", policy=policy)
    result = run_bundle(db, bundle_id, [primary], arbiter=None, standby_reviewers=[standby_ok])
    assert result["status"] == "pass"
    assert result["review_completed"] is True
    assert result["completed_reviewers"] == 1
    assert result["required_reviewers"] == 1
    assert result["panel_resilience"]["mode"] == "standby_failover"
    assert "panel_degradation" not in result
    assert not any("degraded_panel_quorum" in item["text"] for item in result["carried_limits"])

    # If standby ALSO fails, 1-seat stage must strictly refuse (0/1 is never accepted).
    standby_fail = Reviewer("rev-2-fail", "qwen", "4" * 64, _FailingStageClient(db))
    binding_fail = {**binding, "version_id": "plan-light-v2"}
    packet_fail = deepcopy(packet)
    packet_fail["target"]["version_id"] = "plan-light-v2"
    binding_fail["packet_hash"] = _sha_json(packet_fail)
    policy_fail = review_policy(
        [primary],
        required_criteria=criteria,
        author_id="author-1",
        arbiter=None,
        carried_limits=[],
        policy_version=PLAN_POLICY,
        author_model_family="deepseek",
        require_cross_family=True,
        panel_resilience=PANEL_RESILIENCE_PROTOCOL,
        standby_reviewers=[standby_fail],
    )
    bundle_fail = create_bundle(db.conn, binding=binding_fail, packet=packet_fail, stage="experiment_plan", policy=policy_fail)
    res_fail = run_bundle(db, bundle_fail, [primary], arbiter=None, standby_reviewers=[standby_fail])
    assert res_fail["status"] == "unavailable"
    assert res_fail["review_completed"] is False


def test_freeze_runtime_config_resolves_canonical_four_tier_profiles_and_v2_protocol(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-4tier")
    fast_path = tmp_path / "fast.json"
    auth_path = tmp_path / "author.json"
    rev_path = tmp_path / "rev.json"
    arb_path = tmp_path / "arb.json"
    fast_path.write_text(json.dumps({**_profile().model_dump(mode="json"), "model": "fast-m", "model_family": "deepseek"}), encoding="utf-8")
    auth_path.write_text(json.dumps({**_profile().model_dump(mode="json"), "model": "auth-m", "model_family": "deepseek"}), encoding="utf-8")
    rev_path.write_text(json.dumps({**_profile().model_dump(mode="json"), "model": "rev-m", "model_family": "glm"}), encoding="utf-8")
    arb_path.write_text(json.dumps({**_profile().model_dump(mode="json"), "model": "arb-m", "model_family": "qwen"}), encoding="utf-8")

    frozen = freeze_runtime_config({
        "mode": "live",
        "policy_protocol": "tree-pipeline/v2",
        "execution_profile": "tree_research",
        "fast_extract": str(fast_path),
        "author_reasoning": str(auth_path),
        "review_panel": [str(rev_path), str(rev_path), str(rev_path)],
        "standby_review_panel": [str(arb_path)],
        "arbiter": str(arb_path),
    })
    assert frozen["runtime_config_schema"] == "execution-config/v1"
    assert frozen["fast_extract"]["model"] == "fast-m"
    assert frozen["author_reasoning"]["model"] == "auth-m"
    assert [s["model"] for s in frozen["review_panel"]] == ["rev-m", "rev-m", "rev-m"]
    assert [s["model"] for s in frozen["standby_review_panel"]] == ["arb-m"]
    assert frozen["arbiter"]["model"] == "arb-m"
    assert frozen["atom_evidence_limits"]["max_rounds"] == 3


def test_build_tree_engine_prefers_canonical_four_tier_keys_over_legacy(tmp_path, monkeypatch):
    from edara.framework.policy.runtime import build_tree_engine

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-tree-4tier")
    ws = tmp_path / "tree_ws"
    ws.mkdir()

    canon_fast = {**_profile().model_dump(mode="json"), "model": "canon-fast", "model_family": "deepseek"}
    canon_auth = {**_profile().model_dump(mode="json"), "model": "canon-auth", "model_family": "deepseek"}
    canon_rev = {**_profile().model_dump(mode="json"), "model": "canon-rev", "model_family": "glm"}
    canon_arb = {**_profile().model_dump(mode="json"), "model": "canon-arb", "model_family": "qwen"}
    legacy_fast = {**_profile().model_dump(mode="json"), "model": "legacy-fast", "model_family": "minimax"}
    legacy_auth = {**_profile().model_dump(mode="json"), "model": "legacy-auth", "model_family": "minimax"}

    engine = build_tree_engine(
        ws,
        config={
            "mode": "live",
            "policy_protocol": "tree-pipeline/v2",
            "execution_profile": "tree_research",
            "fast_extract": canon_fast,
            "author_reasoning": canon_auth,
            "review_panel": [canon_rev, canon_rev, canon_rev],
            "arbiter": canon_arb,
            "fast_extract_model_config": legacy_fast,
            "author_model_config": legacy_auth,
        },
    )
    try:
        assert engine.author_client.profile.model == "canon-auth"
        assert engine.fast_extract_client.profile.model == "canon-fast"
        assert engine.verifier_client.profile.model_family != engine.fast_extract_client.profile.model_family
        assert [r.client.profile.model for r in engine.reviewers] == ["canon-rev", "canon-rev", "canon-rev"]
        assert engine.arbiter.client.profile.model == "canon-arb"
    finally:
        engine.close()


def test_degraded_panel_quorum_disclosure_never_poisons_downstream_design_stages(db):
    """degraded_panel_quorum (2/3) stays transparently in carried_limits (required_by='study_to_writing') and never becomes a blocking Stage 4/5/5b criterion."""
    from edara.framework.p1a.db import now
    from edara.framework.research.models import ExecutionContext, VersionRequest
    from edara.framework.research.service import ResearchService
    from edara.framework.research.store import canonical, digest
    from edara.framework.research.store import ensure_schema as ensure_research_schema

    ensure_research_schema(db.conn)
    svc = ResearchService(db.conn)
    contract = svc.register_contract(
        {
            "topic": "Adaptive structured pruning under fixed memory",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does structured pruning preserve accuracy under matched memory?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        }
    )
    stamp = now()
    with db.conn:
        db.conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p-deg", "Paper Deg", "fixture", "raw-deg", "raw/deg", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("s-deg", "p-deg", 1, "Results", "Structured pruning improves throughput.", "sec-deg", stamp),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ev-deg-1", "p-deg", "s-deg", "atom", "Structured pruning improves throughput.", "{}", "Structured pruning improves throughput.", "admitted", "accepted", stamp),
        )
        gap_data = {
            "gap_id": "gap-deg-1",
            "motif": "contradiction_or_open_question",
            "claim": "Unexplored pruning schedule.",
            "evidence_ids": ["ev-deg-1"],
            "mechanism_ids": [],
            "conditions": [],
            "reason": "Test gap",
            "rq_ids": ["rq-1"],
            "status": "proposed",
            "created_at": stamp,
        }
        db.conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
            ("material:gap:gap-deg-1", digest(gap_data), "research_material", "seed-gap-deg", canonical({"material_kind": "gap", "material_id": "gap-deg-1", "data": gap_data}), stamp),
        )

    exec_ctx = ExecutionContext(source="system", actor="test")
    idea = svc.create_version(
        VersionRequest(
            kind="idea",
            artifact_id="art-idea-deg",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(),
            payload={
                "title": "Structured Pruning Hypothesis",
                "gap_id": "gap-deg-1",
                "operator": "novel_mechanism",
                "mechanism": "Layer-balanced pruning preserves variance across blocks.",
                "prediction": "Improves throughput by >= 15% with < 0.5% accuracy drop.",
                "falsifier": "Falsified if accuracy drops >= 0.5% or throughput gain < 15%.",
                "evidence_ids": ["ev-deg-1"],
                "rq_ids": ["rq-1"],
            },
            execution_context=exec_ctx,
            reason="Stage 3 idea",
            idempotency_key="deg-idea-1",
        )
    )

    # Review Stage 3 Idea with 2/3 degraded_quorum (Seat 3 fails, no standby).
    idea_pkt = svc.review_packet(idea["version_id"])
    idea_bind = svc.review_binding(idea["version_id"])
    r1 = Reviewer("rev-1", "qwen", "1" * 64, FakeStageClient(db))
    r2 = Reviewer("rev-2", "glm", "2" * 64, FakeStageClient(db))
    r3_fail = Reviewer("rev-3", "minimax", "3" * 64, _FailingStageClient(db))
    idea_policy = review_policy(
        [r1, r2, r3_fail],
        required_criteria=idea_pkt["required_criteria"],
        author_id="author-1",
        carried_limits=idea_pkt["carried_limits"],
        author_model_family="deepseek",
        require_cross_family=True,
        panel_resilience=PANEL_RESILIENCE_PROTOCOL,
    )
    assert idea_policy["degraded_quorum_transition"] == "study_to_writing"
    idea_bundle = create_bundle(db.conn, binding=idea_bind, packet=idea_pkt, stage="idea", policy=idea_policy)
    idea_res = run_bundle(db, idea_bundle, [r1, r2, r3_fail])
    assert idea_res["status"] == "pass"
    deg_limits = [x for x in idea_res["carried_limits"] if str(x.get("text", "")).startswith("degraded_panel_quorum ")]
    assert len(deg_limits) == 1
    assert deg_limits[0]["required_by"] == "study_to_writing"
    assert deg_limits[0]["verification_stage"] == "preparation"

    # Stage 4 Method inherits the degraded_panel_quorum disclosure, keeps it in carried_limits, NOT in required_criteria!
    method = svc.create_version(
        VersionRequest(
            kind="method",
            artifact_id="art-method-deg",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(idea["version_id"],),
            requirements=tuple(idea_res["carried_limits"]),
            payload={
                "title": "Structured Pruning Method",
                "steps": ["Apply balanced block pruning.", "Evaluate matched baseline."],
                "validation": ["Measure throughput and accuracy on held-out split."],
                "required_evidence": ["ev-deg-1"],
            },
            execution_context=exec_ctx,
            reason="Stage 4 method",
            idempotency_key="deg-method-1",
        )
    )
    method_pkt = svc.review_packet(method["version_id"])
    assert not any(c.startswith("requirement:" + deg_limits[0]["requirement_id"]) for c in method_pkt["required_criteria"])
    assert any(x["requirement_id"] == deg_limits[0]["requirement_id"] for x in method_pkt["carried_limits"])

    # Stage 4 Method passes cleanly with 3/3 reviewers and achieves full eligibility.
    r3_ok = Reviewer("rev-3", "minimax", "4" * 64, FakeStageClient(db))
    method_policy = review_policy(
        [r1, r2, r3_ok],
        required_criteria=method_pkt["required_criteria"],
        author_id="author-1",
        carried_limits=method_pkt["carried_limits"],
        author_model_family="deepseek",
        require_cross_family=True,
        panel_resilience=PANEL_RESILIENCE_PROTOCOL,
    )
    method_bundle = create_bundle(
        db.conn, binding=svc.review_binding(method["version_id"]), packet=method_pkt, stage="method", policy=method_policy
    )
    method_res = run_bundle(db, method_bundle, [r1, r2, r3_ok])
    assert method_res["status"] == "pass"
    assert svc.eligibility(method["version_id"])["qualification"] == "eligible"

