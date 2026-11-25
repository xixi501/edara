"""Model-agnostic structured-output adapter, wire downgrade, probe, and panel resilience tests."""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, RawModelResponse
from edara.framework.execution import shape_recovery as shape
from edara.framework.execution import wire_downgrade
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import consumed_output_receipt, _history
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.retained_liabilities import unresolved as unresolved_liabilities
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.runtime import freeze_runtime_config
from edara.framework.providers.probe import probe_structured_capability
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.references import with_review_catalog
from edara.framework.research.reviews import (
    PANEL_RESILIENCE_PROTOCOL,
    POLICY_VERSION,
    Reviewer,
    create_bundle,
    evaluate_bundle,
    review_policy,
    run_bundle,
)
from edara.framework.ui.profiles import ProfileStore
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_light_output_recovery import material, opinion, request_for
from tests.framework.test_normalized_shape_recovery import review_job
from tests.framework.test_p1a_live_ledger import _profile


def _sha_json(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _http_error_raw(prepared, *, status_code=400, message="response_format json_schema is not supported"):
    body = json.dumps({"error": {"message": message, "type": "invalid_request_error"}}).encode()
    return RawModelResponse(
        status_code=status_code,
        headers={"content-type": "application/json"},
        request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(body).decode(),
    )


def _prose_transport(monkeypatch, *, content: str, fail_child: bool = False, expected_unstructured: str | None = None):
    request, contract = request_for(with_review_catalog(material()))
    negative = opinion()
    negative["items"]["grounding"].update(
        verdict="partial",
        reason="Independent prose negative finding preserved verbatim.",
        required_changes=["Supply independent baseline ablation evidence."],
        evidence_ids=["evidence-original"],
    )
    sent = []

    async def send(prepared, profile):
        task = json.loads(prepared.body["messages"][-1]["content"])
        sent.append({"task": deepcopy(task), "profile": profile.model_dump(mode="json")})
        if task.get("mode") == "schema_repair":
            assert task["protocol"] == shape.PROSE_ADAPTATION_PROTOCOL
            assert task["unstructured_source"]["content"] == (expected_unstructured if expected_unstructured is not None else content)
            assert profile.parameters.get("temperature", 0.0) <= 0.1
            if fail_child:
                return _raw(prepared, content="still not json at all")
            value = json.dumps({
                "repairs": [
                    {"field": spec["field"], "operation": "set", "value": negative[spec["path"][0]]}
                    for spec in task["repair_specification"]
                ]
            })
            return _raw(prepared, content=value)
        return _raw(prepared, content=content)

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-adapter-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return request, contract, negative, sent


def _review_job_slot(db, job_id: str, reviewer_id: str):
    from edara.framework.p1a.db import now
    db.execute(
        "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        (job_id, "research", "research_reviewer", "research", "running",
         json.dumps({"reviewer": {"reviewer_id": reviewer_id}}), now()),
    )
    db.conn.commit()


def test_prose_markdown_review_recovers_faithfully_when_enabled_and_blocks_when_disabled(db, monkeypatch):
    markdown_review = (
        "## Independent Review\n"
        "- **grounding**: partial — Independent prose negative finding preserved verbatim.\n"
        "  Required change: Supply independent baseline ablation evidence.\n"
    )
    # 1) Disabled by default: non-JSON prose must fail without purchasing adaptation.
    request, contract, negative, sent = _prose_transport(monkeypatch, content=markdown_review)
    with execution_scope(db, kind="fixture", budget_microusd=200_000):
        _review_job_slot(db, "origin-disabled", "rev-disabled")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        with pytest.raises(OutputIssue):
            client.complete_json(request["system"], request["user"], job_id="origin-disabled",
                                 kind="research_reviewer", output_contract=contract)
        assert len(sent) == 1
        assert not _history(db.conn, client.last_call_id)

    # 2) Enabled via output_adaptation_policy="prose-format-adaptation/v1" (fresh reviewer slot)
    sent.clear()
    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=200_000,
        config={"output_adaptation_policy": shape.PROSE_ADAPTATION_POLICY},
    ):
        _review_job_slot(db, "origin-enabled", "rev-enabled")
        client = LiveModelClient(db, _profile().model_copy(update={"parameters": {"temperature": 0.7}}), budget_microusd=200_000)
        result = client.complete_json(request["system"], request["user"], job_id="origin-enabled",
                                      kind="research_reviewer", output_contract=contract)
        assert result == negative
        assert len(sent) == 2
        assert sent[1]["profile"]["parameters"]["temperature"] == 0.1
        op_id = client.last_call_id
        ops = OperationService(db.conn)
        assert ops.get(op_id)["original_processing"]["status"] == "invalid"
        receipt = consumed_output_receipt(db.conn, op_id)
        assert receipt["raw_result"] == markdown_review
        assert receipt["metadata"]["schema_recovery"] == shape.PROSE_ADAPTATION_PROTOCOL
        assert receipt["metadata"]["unstructured_source"]["format"] == "markdown_or_text"
        from edara.framework.execution.store import digest as store_digest
        assert receipt["metadata"]["unstructured_source"]["content_sha256"] == store_digest(markdown_review)
        # Zero-cost deterministic verification and replay
        money = RuntimeService(db.conn).budget()
        assert ops.verify_receipt(op_id, "origin-enabled", {k: request[k] for k in ("system", "user")})["result"] == negative
        assert client.resume_operation(op_id, job_id="origin-enabled") == negative
        assert RuntimeService(db.conn).budget() == money
        assert len(sent) == 2


def test_custom_schema_json_drift_recovers_via_prose_adaptation_and_stops_on_unrecoverable_child(db, monkeypatch):
    from edara.framework.execution.store import canonical
    custom_obj = {
        "stage": "proposal",
        "review_verdict": "accept_with_minor_revisions",
        "criterion_ratings": {
            "grounding": {"score": "partial", "note": "Independent prose negative finding preserved verbatim."}
        },
    }
    custom_json = json.dumps(custom_obj)
    request, contract, negative, sent = _prose_transport(
        monkeypatch, content=custom_json, expected_unstructured=canonical(custom_obj)
    )
    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=200_000,
        config={"output_adaptation_policy": shape.PROSE_ADAPTATION_POLICY},
    ):
        _review_job_slot(db, "origin-custom-json", "rev-custom")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json(request["system"], request["user"], job_id="origin-custom-json",
                                      kind="research_reviewer", output_contract=contract)
        assert result == negative
        assert len(sent) == 2
        receipt = consumed_output_receipt(db.conn, client.last_call_id)
        assert receipt["metadata"]["schema_recovery"] == shape.PROSE_ADAPTATION_PROTOCOL
        assert receipt["metadata"]["unstructured_source"]["format"] == "custom_json"

    # When the adaptation child itself fails without progress, stop after 1 slot (no wasted 2nd slot).
    request2, contract2, _, sent2 = _prose_transport(monkeypatch, content="non-json review", fail_child=True)
    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=200_000,
        config={"output_adaptation_policy": shape.PROSE_ADAPTATION_POLICY},
    ):
        _review_job_slot(db, "origin-fail-once", "rev-fail-once")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        with pytest.raises(OutputIssue, match="Prose format adaptation did not recover"):
            client.complete_json(request2["system"], request2["user"], job_id="origin-fail-once",
                                 kind="research_reviewer", output_contract=contract2)
        assert len(sent2) == 2
        assert len(_history(db.conn, client.last_call_id)) == 1


def test_wire_channel_downgrade_recovers_http_400_and_exempts_retained_liability(db, monkeypatch):
    request, contract = request_for(with_review_catalog(material()))
    valid = opinion()
    seen_profiles = []

    async def send(prepared, profile):
        seen_profiles.append(profile.model_dump(mode="json"))
        mode = (profile.structured_output or {}).get("mode", "prompt")
        if mode != "prompt" or profile.parameters.get("temperature") == 0.0:
            return _http_error_raw(
                prepared,
                status_code=400,
                message="Invalid parameter: response_format json_schema unsupported and temperature must be > 0",
            )
        return _raw(prepared, content=json.dumps(valid))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-wire-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    profile = _profile().model_copy(update={
        "structured_output": {
            "mode": "json_schema",
            "endpoint": "https://api.deepseek.com/chat/completions",
            "evidence": "offline fixture",
            "verified": True,
        },
        "parameters": {"temperature": 0.0},
    })

    # 1) Disabled by default: HTTP 400 fails immediately.
    with execution_scope(db, kind="fixture", budget_microusd=200_000):
        _review_job_slot(db, "origin-wire-off", "rev-wire-off")
        client = LiveModelClient(db, profile, budget_microusd=200_000)
        with pytest.raises(FrameworkError) as exc_info:
            client.complete_json(request["system"], request["user"], job_id="origin-wire-off",
                                 kind="research_reviewer", output_contract=contract)
        assert exc_info.value.code == "provider_http_error"
        assert len(seen_profiles) == 1

    # 2) Enabled via wire_fallback_policy="wire-channel-downgrade/v1"
    seen_profiles.clear()
    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=200_000,
        config={"wire_fallback_policy": wire_downgrade.PROTOCOL},
    ):
        _review_job_slot(db, "origin-wire-on", "rev-wire-on")
        client = LiveModelClient(db, profile, budget_microusd=200_000)
        result = client.complete_json(request["system"], request["user"], job_id="origin-wire-on",
                                      kind="research_reviewer", output_contract=contract)
        assert result == valid
        assert len(seen_profiles) == 2
        assert seen_profiles[0]["structured_output"]["mode"] == "json_schema"
        assert seen_profiles[1]["structured_output"]["mode"] == "prompt"
        assert seen_profiles[1]["parameters"]["temperature"] == 0.1
        op_id = client.last_call_id
        receipt = consumed_output_receipt(db.conn, op_id)
        assert receipt["wire_downgrade"]["protocol"] == wire_downgrade.PROTOCOL
        assert "downgrade_channel_to_prompt" in receipt["wire_downgrade"]["rejection"]["actions"]
        # Zero-cost replay + verify_receipt + retained_liabilities exemption
        ops = OperationService(db.conn)
        assert ops.verify_receipt(op_id, "origin-wire-on", {k: request[k] for k in ("system", "user")})["result"] == valid
        money = RuntimeService(db.conn).budget()
        assert client.resume_operation(op_id, job_id="origin-wire-on") == valid
        assert RuntimeService(db.conn).budget() == money
        assert len(seen_profiles) == 2
        liabilities = unresolved_liabilities(db.conn)
        assert not any(item.get("operation_id") == op_id for item in liabilities)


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
        "wire_fallback_policy": wire_downgrade.PROTOCOL,
        "output_adaptation_policy": shape.PROSE_ADAPTATION_POLICY,
        "review_panel_resilience": PANEL_RESILIENCE_PROTOCOL,
    }
    saved_e = store.save_execution("resilient-exec", exec_payload, expected_version=None, idempotency_key="e1")
    resolved = store.resolve_execution(saved_e["version_id"], purpose="policy")
    assert resolved["wire_fallback_policy"] == wire_downgrade.PROTOCOL
    assert resolved["output_adaptation_policy"] == shape.PROSE_ADAPTATION_POLICY
    assert resolved["review_panel_resilience"] == PANEL_RESILIENCE_PROTOCOL
    assert len(resolved["standby_review_model_configs"]) == 1

    with pytest.raises(FrameworkError, match="Unknown frozen wire fallback policy"):
        freeze_runtime_config({"wire_fallback_policy": "unknown/v9"})
    with pytest.raises(FrameworkError, match="Unknown frozen output adaptation policy"):
        freeze_runtime_config({"output_adaptation_policy": "unknown/v9"})
    with pytest.raises(FrameworkError, match="Unknown review panel resilience policy"):
        freeze_runtime_config({"review_panel_resilience": "unknown/v9"})


def test_prose_adaptation_accepts_path_echo_and_retains_partial_dict_for_slot2_leaf_repair(db, monkeypatch):
    """Reproduces the exact live MiniMax v14 pattern: Slot 1 echoes 'path' and has one leaf ref typo; Slot 2 fixes only the leaf."""
    request, contract = request_for(with_review_catalog(material()))
    negative = opinion()
    negative["items"]["grounding"].update(
        verdict="partial",
        reason="Preserved negative finding from Markdown review.",
        required_changes=["Supply missing ablation."],
        evidence_ids=["evidence-original"],
    )
    markdown = "## Review\n- grounding: partial (Supply missing ablation.)\n"
    sent = []

    async def send(prepared, profile):
        task = json.loads(prepared.body["messages"][-1]["content"])
        sent.append(deepcopy(task))
        if task.get("mode") != "schema_repair":
            return _raw(prepared, content=markdown)
        if task["correction_number"] == 1:
            # Slot 1 echoes 'path' from repair_specification AND has a single invalid leaf evidence_id
            bad_items = deepcopy(negative["items"])
            bad_items["grounding"]["evidence_ids"] = ["invalid-ref-typo"]
            repairs = []
            for spec in task["repair_specification"]:
                val = bad_items if spec["path"] == ["items"] else negative[spec["path"][0]]
                repairs.append({"field": spec["field"], "operation": "set", "path": spec["path"], "value": val})
            return _raw(prepared, content=json.dumps({"repairs": repairs}))
        # Slot 2 should ask ONLY for the leaf evidence_ids error, NOT the entire /items object!
        fields = [spec["field"] for spec in task["repair_specification"]]
        assert "/items" not in fields
        assert any("grounding" in f and "evidence_ids" in f for f in fields)
        repairs = []
        for spec in task["repair_specification"]:
            val = "evidence-original" if spec["path"][-1] == 0 else ["evidence-original"]
            repairs.append({"field": spec["field"], "operation": "set", "path": spec["path"], "value": val})
        return _raw(prepared, content=json.dumps({"repairs": repairs}))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-slot2-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=200_000,
        config={"output_adaptation_policy": shape.PROSE_ADAPTATION_POLICY},
    ):
        _review_job_slot(db, "origin-slot2", "rev-slot2")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json(request["system"], request["user"], job_id="origin-slot2",
                                      kind="research_reviewer", output_contract=contract)
        assert result == negative
        assert len(sent) == 3  # origin + Slot 1 (partial) + Slot 2 (leaf fix)
        op_id = client.last_call_id
        ops = OperationService(db.conn)
        money = RuntimeService(db.conn).budget()
        assert ops.verify_receipt(op_id, "origin-slot2", {k: request[k] for k in ("system", "user")})["result"] == negative
        assert client.resume_operation(op_id, job_id="origin-slot2") == negative
        assert RuntimeService(db.conn).budget() == money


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


def test_shape_recovery_unlocks_conditional_const_null_without_breaking_judgment_lock():
    """When a conditional schema requires null (e.g. stage_adequate -> required_by=null),
    apply_fields must allow clearing the schema-forbidden non-null value while still
    locking valid scientific judgments."""
    schema = {
        "type": "object",
        "properties": {
            "level": {"enum": ["stage_adequate", "major_gap"]},
            "required_by": {"enum": [None, "idea_to_method"]},
            "verdict": {"enum": ["pass", "partial"]},
        },
        "required": ["level", "required_by", "verdict"],
        "additionalProperties": False,
        "if": {"properties": {"level": {"const": "stage_adequate"}}, "required": ["level"]},
        "then": {"properties": {"required_by": {"const": None}}},
    }
    from edara.framework.execution.output_contract import OutputContract, decode_output
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="fixture/v1")
    original = {"level": "stage_adequate", "required_by": "idea_to_method", "verdict": "pass"}
    specs = shape.specification(original, contract)
    assert [s["field"] for s in specs] == ["/required_by"]
    repaired = shape.apply_fields(
        original,
        {"repairs": [{"field": "/required_by", "operation": "set", "value": None}]},
        specs,
        contract,
    )
    assert decode_output(repaired, contract)["payload"] == {
        "level": "stage_adequate", "required_by": None, "verdict": "pass"
    }
    # A valid non-null deadline on major_gap must STILL be locked!
    major = {"level": "major_gap", "required_by": "idea_to_method", "verdict": "partial"}
    assert shape.specification(major, contract) == []
    with pytest.raises(OutputIssue, match="Structural recovery cannot replace a valid scientific judgment"):
        shape.apply_fields(
            major,
            {"repairs": [{"field": "/required_by", "operation": "set", "value": None}]},
            [{"field": "/required_by", "path": ["required_by"], "operation": "set"}],
            contract,
        )


def test_shape_recovery_unlocks_conditional_contains_append_and_const_value_while_locking_siblings():
    """Reproduces v16 MiniMax Proposal v4 (conditional `contains` array append) and GLM Proposal v3
    (conditional `const: 'current'`), ensuring existing elements and sibling judgments remain locked."""
    schema = {
        "type": "object",
        "properties": {
            "verdict": {"enum": ["pass", "partial"]},
            "applicability": {"enum": ["current", "future_stage"]},
            "evidence_ids": {"type": "array", "items": {"enum": ["ev-a", "ev-b", "ev-required"]}},
        },
        "required": ["verdict", "applicability", "evidence_ids"],
        "additionalProperties": False,
        "allOf": [
            {
                "if": {"properties": {"verdict": {"const": "pass"}}, "required": ["verdict"]},
                "then": {
                    "properties": {
                        "applicability": {"const": "current"},
                        "evidence_ids": {"contains": {"const": "ev-required"}},
                    }
                },
            }
        ],
    }
    from edara.framework.execution.output_contract import OutputContract, decode_output
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="fixture/v1")
    original = {"verdict": "pass", "applicability": "future_stage", "evidence_ids": ["ev-a", "ev-b"]}
    specs = shape.specification(original, contract)
    assert [s["field"] for s in specs] == ["/applicability", "/evidence_ids/2"]
    repaired = shape.apply_fields(
        original,
        {"repairs": [
            {"field": "/applicability", "operation": "set", "value": "current"},
            {"field": "/evidence_ids/2", "operation": "set", "value": "ev-required"},
        ]},
        specs,
        contract,
    )
    assert decode_output(repaired, contract)["payload"] == {
        "verdict": "pass", "applicability": "current", "evidence_ids": ["ev-a", "ev-b", "ev-required"]
    }
    # Existing array element 0 and sibling verdict must STILL be locked!
    with pytest.raises(OutputIssue, match="Structural recovery cannot replace a valid scientific judgment"):
        shape.apply_fields(
            original,
            {"repairs": [{"field": "/evidence_ids/0", "operation": "set", "value": "ev-required"}]},
            [{"field": "/evidence_ids/0", "path": ["evidence_ids", 0], "operation": "set"}],
            contract,
        )


def test_compact_schema_recovery_hoists_repeated_large_enums_and_replays(db, monkeypatch):
    """Reproduces v18 ExperimentPlan GLM (18 repeated 9KB artifact_refs enums): output-correction/v13
    hoists repeated schemas into $defs, supports partial Slot-1 retention, and verifies cleanly on replay."""
    large_enum = [f"packet:/target/payload/field_{i:03d}" for i in range(160)]
    schema = {
        "type": "object",
        "properties": {
            "refs": {
                "type": "array",
                "items": {"type": "string", "enum": large_enum},
            },
            "verdict": {"enum": ["pass", "partial"]},
        },
        "required": ["refs", "verdict"],
        "additionalProperties": False,
    }
    from edara.framework.execution.output_contract import OutputContract
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="fixture/v1")
    bad_initial = {"refs": [f"packet:/topic/bad_{i}" for i in range(6)], "verdict": "pass"}
    good_final = {"refs": [large_enum[i] for i in range(6)], "verdict": "pass"}
    sent = []

    async def send(prepared, profile):
        task = json.loads(prepared.body["messages"][-1]["content"])
        sent.append(deepcopy(task))
        if task.get("mode") != "schema_repair":
            return _raw(prepared, content=json.dumps(bad_initial))
        if task["correction_number"] == 1:
            assert task["protocol"] == shape.COMPACT_PROTOCOL
            # Every repeated enum spec must reference #/$defs/repair_value_* instead of copying the 5KB enum!
            assert any(k.startswith("repair_value_") for k in task["output_schema"]["$defs"])
            for spec in task["repair_specification"]:
                assert "$ref" in spec["schema"] and spec["schema"]["$ref"].startswith("#/$defs/repair_value_")
            # Slot 1 fixes indices 0..4 validly and leaves index 5 invalid -> failed_candidate must keep 0..4 using $defs!
            repairs = [
                {"field": f"/refs/{i}", "operation": "set", "value": large_enum[i] if i < 5 else "still-invalid"}
                for i in range(6)
            ]
            return _raw(prepared, content=json.dumps({"repairs": repairs}))
        # Slot 2 must only request /refs/5 (using standard v10 since only 1 spec remains!)
        assert task["protocol"] == shape.PROTOCOL
        assert [s["field"] for s in task["repair_specification"]] == ["/refs/5"]
        return _raw(prepared, content=json.dumps({"repairs": [
            {"field": "/refs/5", "operation": "set", "value": large_enum[5]}
        ]}))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-compact-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    with execution_scope(db, kind="fixture", budget_microusd=200_000, config={}):
        _review_job_slot(db, "origin-compact", "rev-compact")
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json("Review system", json.dumps({"packet": {"id": "p1"}}),
                                      job_id="origin-compact", kind="research_reviewer", output_contract=contract)
        assert result == good_final
        assert len(sent) == 3  # origin + Slot 1 (v13 compact partial) + Slot 2 (leaf fix)
        op_id = client.last_call_id
        money = RuntimeService(db.conn).budget()
        verified = shape.receipt(db.conn, op_id, job_id="origin-compact")
        assert verified is not None and verified["result"] == good_final
        assert client.resume_operation(op_id, job_id="origin-compact") == good_final
        assert RuntimeService(db.conn).budget() == money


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


def test_captured_wire_rejection_accepts_operation_id_string_safely(db):
    from edara.framework.execution.wire_downgrade import captured_wire_rejection

    assert captured_wire_rejection(db.conn, "call-nonexistent-id") is None
    assert captured_wire_rejection(db.conn, None) is None
