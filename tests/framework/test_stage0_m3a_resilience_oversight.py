"""Stage 0 M3A tests: D0.1 32-table oversight & lineage reconciliation, D0.3/D0.4 reviews resilience,
BadScientist gate, async repair/2-hop truncation receipt, and LiveModelClient fallback/output_limit.
"""
from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import initialize as ensure_execution_schema, transaction
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.providers import live as providers_live
from edara.framework.providers.resilience import DEFAULT_CIRCUIT_BREAKER
from edara.framework.research import design_oversight
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import POLICY_VERSION
from edara.framework.research.reviews import (
    PANEL_RESILIENCE_PROTOCOL,
    Reviewer,
    _apply_substance_before_style_gate,
    _arun_live_seats_3phase,
    _captured_http_error,
    arun_bundle,
    create_bundle,
    evaluate_bundle,
    review_policy,
)
from edara.framework.research.service import ResearchService
from edara.framework.research.store import ensure_schema as ensure_research_schema
from edara.framework.policy.tree_store import ensure_tree_schema, insert_branch, insert_checkpoint
from edara.framework.experiments.downstream_handoff import _compute_novelty_verified


def _sha_json(obj) -> str:
    import hashlib

    return hashlib.sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _profile_hash(prof: ModelProfile) -> str:
    import hashlib

    return hashlib.sha256(
        json.dumps(prof.model_dump(mode="json"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _raw_envelope(prepared, *, status_code: int = 200, content: str = "{}", finish_reason: str = "stop",
                  model: str = "gpt-test", input_tokens: int = 120, output_tokens: int = 40) -> RawModelResponse:
    if status_code >= 400:
        body = {"error": {"message": f"HTTP {status_code}", "type": "api_error", "code": f"http_{status_code}"}}
    else:
        body = {
            "id": "chatcmpl-test",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens},
        }
    return RawModelResponse(
        status_code=status_code,
        headers={"content-type": "application/json"},
        body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
        request_fingerprint=prepared.request_fingerprint,
    )


def _live_profile(profile_id: str, model_family: str, *, model: str = "model-test",
                  max_tokens: int = 1024, max_output_tokens: int = 8192,
                  structured_mode: str = "json_object",
                  credential_env: str = "M3A_TEST_KEY") -> ModelProfile:
    return ModelProfile(
        profile_id=profile_id,
        account_id=f"acct-{profile_id}",
        rate_group=f"rg-{profile_id}",
        model=model,
        model_family=model_family,
        base_url=f"https://api.example.com/v1/{profile_id}",
        credential_env=credential_env,
        context_window=65536,
        max_output_tokens=max_output_tokens,
        timeout_seconds=30.0,
        capability_source="endpoint",
        capability_verified=True,
        parameters={"max_tokens": max_tokens},
        structured_output={
            "mode": structured_mode,
            "endpoint": f"https://api.example.com/v1/{profile_id}/chat/completions",
            "evidence": "https://api.example.com/docs",
            "verified": True,
        },
        pricing=PriceProfile(
            version="v1",
            input_microusd_per_million=100_000,
            output_microusd_per_million=200_000,
            cached_input_microusd_per_million=50_000,
            source_url="https://api.example.com/pricing",
            checked_on="2026-11-01",
            verified=True,
        ),
    )


def _valid_review_payload(packet: dict, *, verdict: str = "pass") -> dict:
    items = {}
    for crit in packet["required_criteria"]:
        items[crit] = {
            "verdict": verdict,
            "reason": "Verified against supplied packet and evidence.",
            "evidence_ids": ["ev-1"] if crit in {"grounding", "contribution_novelty"} else [],
            "required_changes": [] if verdict == "pass" else ["Provide additional detail."],
        }
    return {"items": items}


def _review_packet(version_id: str = "ver-m3a-1") -> tuple[dict, dict, list[str]]:
    criteria = [
        "grounding",
        "alignment",
        "constraints",
        "consistency",
        "fidelity",
        "rq:primary",
        "contribution_novelty",
    ]
    packet = {
        "target": {
            "version_id": version_id,
            "artifact_id": "art-prop-m3a",
            "kind": "proposal",
            "content_hash": "a" * 64,
            "payload": {"title": "M3A Resilience Proposal", "hypothesis": "Controlled hypothesis"},
            "dependencies": [],
        },
        "topic": {
            "version_id": "topic-m3a-1",
            "required_rq_ids": ["primary"],
            "scope_rq_ids": ["primary"],
            "questions": [{"rq_id": "primary", "question": "Primary RQ?"}],
        },
        "evidence": [{"evidence_id": "ev-1", "paper_id": "paper-supp-1", "claim": "Prior evidence claim"}],
        "required_criteria": criteria,
        "carried_limits": [],
    }
    binding = {
        "version_id": version_id,
        "content_hash": "a" * 64,
        "topic_contract_version": "topic-m3a-1",
        "packet_hash": _sha_json(packet),
        "policy_version": POLICY_VERSION,
    }
    return packet, binding, criteria


# ---------------------------------------------------------------------------
# D0.1: design_oversight.py 32-table novelty_search_count & lineage reconciliation
# ---------------------------------------------------------------------------


def test_design_oversight_32_table_novelty_count_and_lineage_reconciliation(tmp_path):
    db = Database(tmp_path / "oversight32.db")
    try:
        ensure_execution_schema(db.conn)
        ensure_research_schema(db.conn)
        ensure_tree_schema(db.conn)
        # Ensure legacy policy_steps is NOT present.
        assert db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy_steps'") is None

        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at, execution_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("exec-1", "research", "tree_run", "policy", "running", "{}", "h" * 64, 1, now(), "exec-1"),
            )
            conn.execute(
                "INSERT INTO execution_state(execution_id, source, actor, config_json, config_sha256, control_revision, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                ("exec-1", "test", "tester", "{}", "c" * 64, 1, now()),
            )
            conn.execute(
                "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at, execution_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("job-root", "research", "tree_run", "policy", "running", "{}", "h" * 64, 1, now(), "exec-1"),
            )
            conn.execute(
                "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at, execution_id, parent_job_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "job-ns-1",
                    "research",
                    "novelty_search",
                    "policy",
                    "done",
                    json.dumps({"lineage_id": "br-1"}),
                    "h" * 64,
                    1,
                    now(),
                    "exec-1",
                    "job-root",
                ),
            )
            conn.execute(
                "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at, execution_id, parent_job_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("job-ns-child", "research", "admission", "scout", "done", "{}", "h" * 64, 1, now(), "exec-1", "job-ns-1"),
            )
            conn.execute(
                "INSERT INTO research_versions(version_id, artifact_id, kind, revision_number, parent_version_id, lineage_id, "
                "content_hash, canonicalization_version, topic_contract_version, payload_json, dependencies_json, evidence_json, "
                "materials_json, requirements_json, provenance_json, job_id, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "ver-idea-1",
                    "research-idea-1",
                    "idea",
                    1,
                    None,
                    "research-idea-1",
                    "h1" * 32,
                    "v1",
                    "tc-1",
                    "{}",
                    "[]",
                    json.dumps([{"evidence_id": "ev-seed", "paper_id": "paper-seed-1"}]),
                    "{}",
                    "[]",
                    "{}",
                    "job-root",
                    now(),
                ),
            )
            conn.execute(
                "INSERT INTO research_versions(version_id, artifact_id, kind, revision_number, parent_version_id, lineage_id, "
                "content_hash, canonicalization_version, topic_contract_version, payload_json, dependencies_json, evidence_json, "
                "materials_json, requirements_json, provenance_json, job_id, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "ver-idea-2",
                    "research-idea-2",
                    "idea",
                    1,
                    None,
                    "research-idea-2",
                    "h2" * 32,
                    "v1",
                    "tc-1",
                    "{}",
                    "[]",
                    "[]",
                    "{}",
                    "[]",
                    "{}",
                    "job-root",
                    now(),
                ),
            )
            # Supplementary admitted paper with accepted entailment check.
            conn.execute(
                "INSERT INTO papers(paper_id, title, source_path, raw_sha256, raw_path, status, created_at) VALUES(?,?,?,?,?,?,?)",
                ("paper-supp-1", "Competitor Paper", "/tmp/comp.pdf", "s" * 64, "/tmp/comp.pdf", "admitted", now()),
            )
            conn.execute(
                "INSERT INTO sections(section_id, paper_id, ordinal, title, text, text_sha256, selected, atomized, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                ("sec-1", "paper-supp-1", 1, "Abstract", "Competitor text", "t" * 64, 1, 1, now()),
            )
            conn.execute(
                "INSERT INTO evidence(evidence_id, paper_id, section_id, kind, claim, payload, quote, quote_start, quote_end, status, review_status, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("ev-supp-1", "paper-supp-1", "sec-1", "atom", "Claim", "{}", "Competitor text", 0, 15, "admitted", "accepted", now()),
            )

        insert_branch(
            db.conn,
            branch_id="br-1",
            execution_id="exec-1",
            artifact_id="research-idea-1",
            kind="idea",
            fork_reason="initial",
        )
        insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-1",
            execution_id="exec-1",
            branch_id="br-1",
            stage="stage_3",
            stage_status="completed",
            version_id="ver-idea-1",
            stage_dependency_digest="d" * 64,
            world_state_summary={},
        )
        # Divergent candidate forked from br-1 / ver-idea-1 MUST remain isolated!
        insert_branch(
            db.conn,
            branch_id="br-2",
            execution_id="exec-1",
            parent_branch_id="br-1",
            origin_checkpoint_id="ckpt-1",
            origin_version_id="ver-idea-1",
            artifact_id="research-idea-2",
            kind="idea",
            fork_reason="divergent_candidate",
        )
        insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-2",
            execution_id="exec-1",
            branch_id="br-2",
            stage="stage_3",
            stage_status="active",
            version_id="ver-idea-2",
            stage_dependency_digest="d2" * 32,
            world_state_summary={},
        )

        # Record event sharing job-ns-1 slot -> must deduplicate to 1 (not 2!).
        design_oversight.record_novelty_search(
            db.conn,
            lineage_id="br-1",
            job_id="job-ns-1",
            branch_id="br-1",
            artifact_id="research-idea-1",
            version_id="ver-idea-1",
            admitted_paper_ids=["paper-supp-1"],
            supplementary_admitted_paper_ids=["paper-supp-1"],
        )
        # Idempotent re-record does not increment count.
        design_oversight.record_novelty_search(db.conn, lineage_id="br-1", job_id="job-ns-1")

        # Reconciled identically across br-1 and research-idea-1.
        assert design_oversight.novelty_search_count(db.conn, "br-1") == 1
        assert design_oversight.novelty_search_count(db.conn, "research-idea-1") == 1
        # Divergent candidate br-2 / research-idea-2 stays strictly 0.
        assert design_oversight.novelty_search_count(db.conn, "br-2") == 0
        assert design_oversight.novelty_search_count(db.conn, "research-idea-2") == 0
        # exclude_job and child-job ancestry exclusion.
        assert design_oversight.novelty_search_count(db.conn, "br-1", exclude_job="job-ns-1") == 0
        assert design_oversight.novelty_search_count(db.conn, "br-1", exclude_job="job-ns-child") == 0

        # novelty_grounding_status & downstream_handoff._compute_novelty_verified match.
        service = ResearchService(db.conn)
        ver = service.get_version("ver-idea-1")
        status = design_oversight.novelty_grounding_status(db.conn, ver)
        assert status["status"] == "VERIFIED_NOVEL"
        assert status["novelty_verified"] is True
        assert status["novelty_searches"] == 1
        assert status["supplementary_paper_ids"] == ["paper-supp-1"]

        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (
                    "mandate-1",
                    "m" * 64,
                    "research_mandate",
                    "job-root",
                    json.dumps({"idea_portfolio": {"oversight_protocol": "research-design/v1"}}),
                    now(),
                ),
            )
        assert _compute_novelty_verified(db.conn, service, [ver], None) is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# D0.4: Hard-Boundary Dichotomy in reviews.py
# ---------------------------------------------------------------------------


def test_panel_resilience_dichotomy_deterministic_failures_vs_true_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")

    def _run_case(
        case_name: str,
        seat3_behavior: str,
        *,
        with_standby: bool,
        panel_resilience: str | None = PANEL_RESILIENCE_PROTOCOL,
    ):
        db = Database(tmp_path / f"{case_name}.db")
        try:
            packet, binding, criteria = _review_packet(version_id=f"ver-{case_name}")
            p1 = _live_profile("p1", "glm", model="glm-test")
            p2 = _live_profile("p2", "qwen", model="qwen-test")
            p3 = _live_profile("p3", "minimax", model="minimax-test")
            p_standby = _live_profile("p-standby", "claude", model="claude-test")
            p_arb = _live_profile("p-arb", "llama", model="llama-test")

            def _make_rev(rid: str, prof: ModelProfile) -> Reviewer:
                client = LiveModelClient(db, prof, budget_microusd=200_000, phase="research_review")
                return Reviewer(rid, prof.model_family, _profile_hash(prof), client)

            r1 = _make_rev("rev-1", p1)
            r2 = _make_rev("rev-2", p2)
            r3 = _make_rev("rev-3", p3)
            standby = [_make_rev("rev-standby", p_standby)] if with_standby else []
            arb = _make_rev("arb-1", p_arb)

            policy = review_policy(
                [r1, r2, r3],
                required_criteria=criteria,
                author_id="author-1",
                arbiter=arb,
                author_model_family="deepseek",
                require_cross_family=True,
                panel_resilience=panel_resilience,
                standby_reviewers=standby,
            )
            policy["mode"] = "live"
            bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

            async def fake_send_raw(prepared, prof):
                if prof.profile_id == "p3":
                    if seat3_behavior == "http_401":
                        return _raw_envelope(prepared, status_code=401)
                    if seat3_behavior == "contract_blocked":
                        return _raw_envelope(
                            prepared,
                            status_code=200,
                            content=json.dumps({"unexpected": "shape"}),
                            model=prof.model,
                        )
                    if seat3_behavior == "read_timeout":
                        raise httpx.ReadTimeout("simulated socket timeout after send")
                return _raw_envelope(
                    prepared,
                    status_code=200,
                    content=json.dumps(_valid_review_payload(packet)),
                    model=prof.model,
                )

            monkeypatch.setattr(providers_live, "send_raw", fake_send_raw)
            cfg_profiles = {
                "model_profiles": [
                    p.model_dump(mode="json") for p in (p1, p2, p3, p_standby, p_arb)
                ]
            }
            with execution_scope(db, kind="review", budget_microusd=500_000, config=cfg_profiles):
                return asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3], arbiter=arb, standby_reviewers=standby))
        finally:
            db.close()

    import os

    # 1. HTTP 401 -> deterministic unavailable -> standby_failover (pass) & 2/3 degraded_quorum (pass)
    res_401_sb = _run_case("401_sb", "http_401", with_standby=True)
    assert res_401_sb["status"] == "pass"
    assert res_401_sb["panel_resilience"]["mode"] == "standby_failover"

    res_401_deg = _run_case("401_deg", "http_401", with_standby=False)
    assert res_401_deg["status"] == "pass"
    assert res_401_deg["panel_degradation"]["mode"] == "degraded_quorum"

    # 2. HTTP 200 invalid schema (output_contract_blocked on received_raw) -> deterministic invalid_output -> standby/degraded
    res_cb_sb = _run_case("cb_sb", "contract_blocked", with_standby=True)
    assert res_cb_sb["status"] == "pass"
    assert res_cb_sb["panel_resilience"]["mode"] == "standby_failover"
    assert res_cb_sb["panel_resilience"]["failed_seats"][0]["status"] == "invalid_output"

    res_cb_deg = _run_case("cb_deg", "contract_blocked", with_standby=False)
    assert res_cb_deg["status"] == "pass"
    assert res_cb_deg["panel_degradation"]["mode"] == "degraded_quorum"

    # 3. True ReadTimeout under panel-resilience/v1 preserves unknown seat + frozen hold and completes via standby/degraded;
    #    under strict non-resilient policy (panel_resilience=None) it still freezes panel as unavailable.
    res_to_sb = _run_case("to_sb", "read_timeout", with_standby=True)
    assert res_to_sb["status"] == "pass"
    assert res_to_sb["panel_resilience"]["mode"] == "standby_failover"
    assert res_to_sb["panel_resilience"]["failed_seats"][0]["status"] == "unknown"

    res_to_strict = _run_case("to_strict", "read_timeout", with_standby=False, panel_resilience=None)
    assert res_to_strict["status"] == "unavailable"
    assert res_to_strict["review_completed"] is False
    assert res_to_strict["blocking_reasons"] == ["review_call_unsettled"]
    assert "panel_resilience" not in res_to_strict
    assert "panel_degradation" not in res_to_strict


def test_panel_resilience_pre_claim_and_multi_attempt_unknown_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    monkeypatch.delenv("M3A_MISSING_KEY", raising=False)
    db = Database(tmp_path / "preclaim_multi.db")
    try:
        packet, binding, criteria = _review_packet(version_id="ver-preclaim")
        p1 = _live_profile("p1", "glm", model="glm-test")
        p2 = _live_profile("p2", "qwen", model="qwen-test")
        p3 = _live_profile("p3", "minimax", model="minimax-test", credential_env="M3A_MISSING_KEY")
        p_sb = _live_profile("p-sb", "claude", model="claude-test")

        def _make_rev(rid: str, prof: ModelProfile) -> Reviewer:
            client = LiveModelClient(db, prof, budget_microusd=200_000, phase="research_review")
            return Reviewer(rid, prof.model_family, _profile_hash(prof), client)

        r1, r2, r3, sb = _make_rev("rev-1", p1), _make_rev("rev-2", p2), _make_rev("rev-3", p3), _make_rev("rev-sb", p_sb)
        policy = review_policy(
            [r1, r2, r3],
            required_criteria=criteria,
            author_id="author-1",
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=PANEL_RESILIENCE_PROTOCOL,
            standby_reviewers=[sb],
        )
        policy["mode"] = "live"
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

        async def ok_send_raw(prepared, prof):
            return _raw_envelope(
                prepared,
                status_code=200,
                content=json.dumps(_valid_review_payload(packet)),
                model=prof.model,
            )

        monkeypatch.setattr(providers_live, "send_raw", ok_send_raw)
        cfg = {"model_profiles": [p.model_dump(mode="json") for p in (p1, p2, p3, p_sb)]}
        with execution_scope(db, kind="review", budget_microusd=500_000, config=cfg):
            res = asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3], standby_reviewers=[sb]))
        from edara.framework.research.reviews import get_bundle
        assert res["status"] == "pass", (
            res["blocking_reasons"],
            [(a["reviewer_id"], a["status"], a["error_code"], a["error"]) for a in get_bundle(db.conn, bundle_id)["attempts"]],
        )
        assert res["panel_resilience"]["mode"] == "standby_failover"

        # Multi-attempt _captured_http_error guard: Attempt #1 HTTP 500 + Attempt #2 outcome_unknown -> False!
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE execution_attempts (operation_id TEXT, number INTEGER, transport_status TEXT)")
        conn.execute("CREATE TABLE execution_raw_responses (raw_id TEXT PRIMARY KEY, operation_id TEXT, attempt_number INTEGER, raw_json TEXT)")
        conn.execute("INSERT INTO execution_attempts VALUES ('op-multi', 1, 'response_captured')")
        conn.execute("INSERT INTO execution_attempts VALUES ('op-multi', 2, 'outcome_unknown')")
        conn.execute(
            "INSERT INTO execution_raw_responses VALUES ('raw-1', 'op-multi', 1, ?)",
            (json.dumps({"status_code": 500}),),
        )
        assert _captured_http_error(conn, ["op-multi"]) is False
        conn.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# D0.4: BadScientist Concern-Acceptance Consistency Gate
# ---------------------------------------------------------------------------


def test_bad_scientist_concern_acceptance_conflict_gate(tmp_path):
    db = Database(tmp_path / "bad_scientist.db")
    try:
        packet, binding, criteria = _review_packet(version_id="ver-bs-1")
        reviewers = [
            Reviewer(f"r-{i}", f"fam-{i}", str(i) * 64, FakeStageClient(db))
            for i in range(1, 4)
        ]
        policy = review_policy(reviewers, required_criteria=criteria, author_id="author-1")
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)
        bundle = {"bundle_id": bundle_id, "stage": "proposal", "packet": packet, "policy": policy}

        def _eval(reason: str, extra: dict | None = None) -> dict:
            vote = {
                "reviewer_id": "r-1",
                "verdict": "pass",
                "reason": reason,
                "evidence_ids": ["ev-1"],
                "required_changes": [],
                **(extra or {}),
            }
            return _apply_substance_before_style_gate(
                bundle,
                {
                    "bundle_id": bundle_id,
                    "stage": "proposal",
                    "status": "pass",
                    "blocking_reasons": [],
                    "items": {"grounding": {"passed": True, "votes": [vote]}},
                },
            )

        # Structural conflicts block pass
        assert _eval("Looks good.", {"required_changes": ["Fix baseline."]})["status"] != "pass"
        assert _eval("Looks good.", {"blocking_concerns": ["Control missing"]})["status"] != "pass"
        assert _eval("Looks good.", {"rubric": {"level": "not_met"}})["status"] != "pass"
        assert _eval("Looks good.", {"rubric": {"applicability": "future"}})["status"] != "pass"
        assert _eval("Looks good.", {"repair_routing": [{"action": "plan_local"}]})["status"] != "pass"
        assert _eval("Looks good.", {"substance_assessment": "fail"})["status"] != "pass"

        # Generic semantic conflicts block pass (including clause-scoped minor, unsubstantiated, and negation-bypass guards)
        assert _eval("There is a fatal flaw in the comparison design.")["status"] == "blocked"
        assert _eval("We cannot accept this claim without grounding.")["status"] == "blocked"
        assert _eval("The design lacks any control baseline.")["status"] == "insufficient"
        assert _eval("The stated hypothesis is not falsifiable.")["status"] == "insufficient"
        assert _eval("Minor typo noted; however the design lacks any control baseline and is not reproducible.")["status"] == "insufficient"
        assert _eval("The primary claim is unsubstantiated by the evidence.")["status"] == "insufficient"
        assert _eval("The primary claim is not substantiated by the evidence.")["status"] == "insufficient"
        assert _eval("The evidence does not substantiate the primary claim.")["status"] == "blocked"
        assert _eval("Claim relies on unverified, unjustified, unsupported, and ungrounded assumptions.")["status"] == "insufficient"
        assert _eval("Not only a fatal flaw in the design, but also missing baselines.")["status"] == "blocked"
        assert _eval("Avoided addressing a fatal flaw in the evaluation protocol.")["status"] == "blocked"
        # Iteration 3 BadScientist regressions: passive voice, lack/absence of, missing without adj, base-form negation
        assert _eval("The primary claim cannot be verified from the supplied evidence.")["status"] == "blocked"
        assert _eval("The protocol cannot be reproduced from the specification.")["status"] == "blocked"
        assert _eval("The hypothesis could not be substantiated by the experiment.")["status"] == "blocked"
        assert _eval("There is a clear lack of grounding for this hypothesis.")["status"] == "insufficient"
        assert _eval("Absence of any control baseline invalidates the comparison.")["status"] == "insufficient"
        assert _eval("The design is missing any control baseline.")["status"] == "insufficient"
        assert _eval("The authors did not address the fatal flaw in the baseline comparison.")["status"] == "blocked"
        assert _eval("The authors did not resolve the fatal flaw in the baseline.")["status"] == "blocked"
        assert _eval("The authors failed to resolve the fatal flaw in the evaluation.")["status"] == "blocked"
        assert _eval("The authors failed to completely address the critical defect.")["status"] == "blocked"
        # Contrastive praise / explicit avoidance / conditional falsifier quotes must NOT falsely trigger BadScientist on a clean pass
        assert _eval("The proposed mechanism combines supplied directions rather than asserting an unsupported universal advantage.")["status"] == "pass"
        assert _eval("The proposal avoids unsubstantiated claims and frames predictions prospectively.")["status"] == "pass"
        assert _eval("The method does not make unsupported claims beyond supplied evidence.")["status"] == "pass"
        assert _eval("The mechanism aligns with the falsifier: if the ablation matches treatment, the constraint is unsupported.")["status"] == "pass"
        assert _eval("Covers RQ-1 with explicit falsification criteria if retention targets are not met.")["status"] == "pass"
        # Negated avoidance still catches real defects
        assert _eval("The authors failed to avoid unsupported assumptions in the baseline.")["status"] == "insufficient"

        # Mixed partial ('needs_revision') + BadScientist conflict MUST escalate to 'blocked' / 'insufficient'
        eval_mixed_blocked = _apply_substance_before_style_gate(
            bundle,
            {
                "bundle_id": bundle_id,
                "stage": "proposal",
                "status": "needs_revision",
                "blocking_reasons": ["alignment"],
                "items": {
                    "alignment": {"passed": False, "votes": [{"reviewer_id": "r-1", "verdict": "partial", "reason": "Needs clarity."}]},
                    "grounding": {
                        "passed": True,
                        "votes": [{
                            "reviewer_id": "r-2",
                            "verdict": "pass",
                            "reason": "Not only a fatal flaw in the grounding evidence.",
                            "evidence_ids": ["ev-1"],
                            "required_changes": [],
                        }],
                    },
                },
            },
        )
        assert eval_mixed_blocked["status"] == "blocked"
        assert "grounding" in eval_mixed_blocked["blocking_reasons"]

        eval_mixed_insuff = _apply_substance_before_style_gate(
            bundle,
            {
                "bundle_id": bundle_id,
                "stage": "proposal",
                "status": "needs_revision",
                "blocking_reasons": ["alignment"],
                "items": {
                    "alignment": {"passed": False, "votes": [{"reviewer_id": "r-1", "verdict": "partial", "reason": "Needs clarity."}]},
                    "grounding": {
                        "passed": True,
                        "votes": [{
                            "reviewer_id": "r-2",
                            "verdict": "pass",
                            "reason": "The primary claim is unsubstantiated by the evidence.",
                            "evidence_ids": ["ev-1"],
                            "required_changes": [],
                        }],
                    },
                },
            },
        )
        assert eval_mixed_insuff["status"] == "insufficient"
        assert "grounding" in eval_mixed_insuff["blocking_reasons"]

        # Negated defects, FakeStageClient, and constructive minor suggestions MUST still pass
        assert _eval("Explicit offline fixture finding.")["status"] == "pass"
        assert _eval("No fatal flaw found.")["status"] == "pass"
        assert _eval("No fatal flaws remain; resolves prior blocking concerns.")["status"] == "pass"
        assert _eval("Minor suggestion; would strengthen clarity.")["status"] == "pass"
        assert _eval("Minor suggestion: would strengthen clarity with a summary table.")["status"] == "pass"
        assert _eval("Non-blocking editorial note: lacks an optional appendix diagram.")["status"] == "pass"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# D0.3: Async 3-phase & _aperform truncation retry (2-hop receipt)
# ---------------------------------------------------------------------------


def test_reviews_async_3phase_and_aperform_truncation_retry_2hop(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    db = Database(tmp_path / "trunc_review.db")
    try:
        packet, binding, criteria = _review_packet(version_id="ver-trunc-1")
        p1 = _live_profile("p1", "glm", model="glm-test", max_tokens=512, max_output_tokens=4096)
        p2 = _live_profile("p2", "qwen", model="qwen-test", max_tokens=512, max_output_tokens=4096)
        p3 = _live_profile("p3", "minimax", model="minimax-test", max_tokens=512, max_output_tokens=4096)

        def _make_rev(rid: str, prof: ModelProfile) -> Reviewer:
            client = LiveModelClient(db, prof, budget_microusd=200_000, phase="research_review")
            return Reviewer(rid, prof.model_family, _profile_hash(prof), client)

        r1, r2, r3 = _make_rev("rev-1", p1), _make_rev("rev-2", p2), _make_rev("rev-3", p3)
        policy = review_policy(
            [r1, r2, r3],
            required_criteria=criteria,
            author_id="author-1",
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=PANEL_RESILIENCE_PROTOCOL,
        )
        policy["mode"] = "live"
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

        observed_limits: list[tuple[str, int]] = []

        async def trunc_then_ok_send(prepared, prof):
            max_tok = prepared.body["max_tokens"]
            observed_limits.append((prof.profile_id, max_tok))
            if prof.profile_id == "p1" and max_tok <= 512:
                return _raw_envelope(
                    prepared,
                    status_code=200,
                    content='{"items":{"grounding":',
                    finish_reason="length",
                    model=prof.model,
                )
            return _raw_envelope(
                prepared,
                status_code=200,
                content=json.dumps(_valid_review_payload(packet)),
                finish_reason="stop",
                model=prof.model,
            )

        monkeypatch.setattr(providers_live, "send_raw", trunc_then_ok_send)
        cfg = {"model_profiles": [p.model_dump(mode="json") for p in (p1, p2, p3)]}
        with execution_scope(db, kind="review", budget_microusd=500_000, config=cfg):
            res = asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3]))
        from edara.framework.research.reviews import get_bundle
        assert res["status"] == "pass", (res["blocking_reasons"], [(a["reviewer_id"], a["status"], a["error_code"], a["error"]) for a in get_bundle(db.conn, bundle_id)["attempts"]], observed_limits)
        assert res["completed_reviewers"] == 3
        p1_limits = [lim for pid, lim in observed_limits if pid == "p1"]
        assert len(p1_limits) == 2 and p1_limits[1] > p1_limits[0]

        # Also verify _aperform path (1-seat PLAN_POLICY via arun_bundle) handles truncation retry + 2-hop receipt.
        from edara.framework.research.policy import PLAN_POLICY

        db2 = Database(tmp_path / "trunc_aperform.db")
        try:
            criteria_plan = ["grounding", "alignment", "constraints", "consistency", "experimental_design", "rq:primary"]
            packet2 = {
                "target": {
                    "version_id": "plan-trunc-1",
                    "artifact_id": "art-plan-trunc",
                    "kind": "experiment_plan",
                    "content_hash": "b" * 64,
                    "payload": {"title": "Plan Truncation"},
                    "dependencies": [],
                },
                "topic": {
                    "version_id": "topic-m3a-1",
                    "required_rq_ids": ["primary"],
                    "scope_rq_ids": ["primary"],
                    "questions": [{"rq_id": "primary", "question": "Primary RQ?"}],
                },
                "evidence": [{"evidence_id": "ev-1", "claim": "Claim"}],
                "required_criteria": criteria_plan,
                "carried_limits": [],
            }
            binding2 = {
                "version_id": "plan-trunc-1",
                "content_hash": "b" * 64,
                "topic_contract_version": "topic-m3a-1",
                "packet_hash": _sha_json(packet2),
                "policy_version": PLAN_POLICY,
            }
            p_single = _live_profile("p1", "glm", model="glm-test", max_tokens=512, max_output_tokens=4096)
            r_single = Reviewer(
                "rev-single",
                p_single.model_family,
                _profile_hash(p_single),
                LiveModelClient(db2, p_single, budget_microusd=200_000, phase="research_review"),
            )
            policy2 = review_policy(
                [r_single],
                required_criteria=criteria_plan,
                author_id="author-1",
                policy_version=PLAN_POLICY,
                author_model_family="deepseek",
                require_cross_family=True,
            )
            policy2["mode"] = "live"
            bundle_id2 = create_bundle(db2.conn, binding=binding2, packet=packet2, stage="experiment_plan", policy=policy2)

            async def trunc_single_send(prepared, prof):
                if prepared.body["max_tokens"] <= 512:
                    return _raw_envelope(prepared, status_code=200, content='{"items":', finish_reason="length", model=prof.model)
                return _raw_envelope(
                    prepared,
                    status_code=200,
                    content=json.dumps(_valid_review_payload(packet2)),
                    finish_reason="stop",
                    model=prof.model,
                )

            monkeypatch.setattr(providers_live, "send_raw", trunc_single_send)
            with execution_scope(db2, kind="review", budget_microusd=500_000, config={"model_profiles": [p_single.model_dump(mode="json")]}):
                res2 = asyncio.run(arun_bundle(db2, bundle_id2, [r_single]))
            assert res2["status"] == "pass"
        finally:
            db2.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# D0.3 / D0.4: LiveModelClient fallback_profiles & output_limit
# ---------------------------------------------------------------------------


def test_live_model_client_fallback_profiles_and_output_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    db = Database(tmp_path / "client_fb.db")
    try:
        primary = _live_profile("fb-primary", "deepseek", model="ds-main", structured_mode="json_schema", max_tokens=512)
        secondary = _live_profile("fb-secondary", "qwen", model="qwen-fallback", structured_mode="json_object", max_tokens=1024)
        DEFAULT_CIRCUIT_BREAKER.reset()

        client = LiveModelClient(
            db,
            primary,
            budget_microusd=200_000,
            phase="authoring",
            fallback_profiles=[secondary],
        )

        contract = {
            "role": "author_test",
            "schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
            "semantic_validator": "fixture/v1",
        }
        # output_limit plumbs through prepare_json / complete_json / acomplete_json for fixed profiles.
        prep_up = client.prepare_json("sys", "usr", output_contract=contract, output_limit=2048)
        assert prep_up.body["max_tokens"] == 2048

        # Primary returns HTTP 400 invalid_request_error (wire capability mismatch on json_schema) -> falls back to secondary!
        seen_models: list[str] = []

        async def fb_send_raw(prepared, prof):
            seen_models.append(prof.model)
            if prof.profile_id == "fb-primary":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error", "code": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            return _raw_envelope(prepared, status_code=200, content='{"ok": true}', model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", fb_send_raw)
        cfg = {"model_profiles": [primary.model_dump(mode="json"), secondary.model_dump(mode="json")]}
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fb-test", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fb-test"):
                out = asyncio.run(
                    client.acomplete_json(
                        "System",
                        "User",
                        job_id="job-fb-test",
                        kind="author_test",
                        output_contract=contract,
                        output_limit=2048,
                    )
                )
        assert out == {"ok": True}
        assert seen_models == ["ds-main", "qwen-fallback"]
        assert client.last_call_id is not None
        # Continuation linked back to caller job_id & child job completed cleanly.
        child_jobs = db.fetchall("SELECT status FROM jobs WHERE job_id LIKE 'job-fb-%' AND job_id != 'job-fb-test'")
        assert child_jobs and all(row["status"] == "done" for row in child_jobs)

        # Open circuit breaker on primary -> routes directly to secondary without sending primary.
        seen_models.clear()
        for _ in range(DEFAULT_CIRCUIT_BREAKER.failure_threshold):
            DEFAULT_CIRCUIT_BREAKER.record_failure(primary.profile_id)
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fb-cb", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fb-cb"):
                out_cb = asyncio.run(
                    client.acomplete_json("System", "User CB", job_id="job-fb-cb", kind="author_test", output_contract=contract)
                )
        assert out_cb == {"ok": True}
        assert seen_models == ["qwen-fallback"]

        # Direct complete_json / acomplete_json still raises model_output_truncated without swallowing it.
        async def trunc_send_raw(prepared, prof):
            return _raw_envelope(prepared, status_code=200, content='{"ok":', finish_reason="length", model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", trunc_send_raw)
        DEFAULT_CIRCUIT_BREAKER.reset()
        single_client = LiveModelClient(db, secondary, budget_microusd=200_000, phase="authoring")
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-trunc-direct", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-trunc-direct"):
                with pytest.raises(FrameworkError) as trunc_exc:
                    single_client.complete_json("System", "User trunc", job_id="job-trunc-direct", kind="author_test", output_contract=contract)
                assert trunc_exc.value.code == "model_output_truncated"

        # MAXIMUM_POLICIES profile rejects explicit output_limit with capacity_override.
        max_prof = secondary.model_copy(update={"capacity_policy": "max_available/v2", "parameters": {}})
        max_client = LiveModelClient(db, max_prof, budget_microusd=200_000, phase="authoring")
        with pytest.raises(FrameworkError) as cap_exc:
            max_client.prepare_json("sys", "usr", output_contract=contract, output_limit=2048, capacity_budget={"schema_version": "budget/v1", "operation_id": "op", "run_id": "r", "task_id": "t", "campaign_id": "topic", "available_microusd": 100000, "task_calls_remaining": None, "action_scope_id": "a", "scopes": []})
        assert cap_exc.value.code == "capacity_override"
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db.close()


# ---------------------------------------------------------------------------
# Iteration 2 Regressions: fallback_profiles composability & run_bounded isolation
# ---------------------------------------------------------------------------


def test_live_model_client_fallback_truncation_retry_in_acomplete_validated(tmp_path, monkeypatch):
    from edara.framework.execution.correction import acomplete_validated, consumed_output_receipt

    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    db = Database(tmp_path / "fb_trunc_val.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        primary = _live_profile("fbv-primary", "deepseek", model="ds-main", structured_mode="json_schema", max_tokens=512)
        secondary = _live_profile("fbv-secondary", "qwen", model="qwen-fb", structured_mode="json_object", max_tokens=512, max_output_tokens=8192)
        client = LiveModelClient(db, primary, budget_microusd=200_000, phase="authoring", fallback_profiles=[secondary])
        contract = {
            "role": "author_test",
            "schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
            "semantic_validator": "fixture/v1",
        }

        observed_limits: list[tuple[str, int]] = []

        async def fb_trunc_send(prepared, prof):
            observed_limits.append((prof.profile_id, prepared.body["max_tokens"]))
            if prof.profile_id == "fbv-primary":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error", "code": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            if prepared.body["max_tokens"] <= 512:
                return _raw_envelope(prepared, status_code=200, content='{"ok":', finish_reason="length", model=prof.model)
            return _raw_envelope(prepared, status_code=200, content='{"ok": true}', finish_reason="stop", model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", fb_trunc_send)
        cfg = {"model_profiles": [primary.model_dump(mode="json"), secondary.model_dump(mode="json")]}
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fbv-1", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fbv-1"):
                out = asyncio.run(
                    acomplete_validated(
                        client,
                        "System",
                        "User",
                        job_id="job-fbv-1",
                        kind="author_test",
                        validator=lambda payload: payload,
                        output_contract=contract,
                        allow_truncation_retry=True,
                    )
                )
        assert out == {"ok": True}
        sec_limits = [lim for pid, lim in observed_limits if pid == "fbv-secondary"]
        assert len(sec_limits) == 2 and sec_limits[1] > sec_limits[0]
        child_jobs = db.fetchall("SELECT job_id, status FROM jobs WHERE job_id LIKE 'job-fb-%'")
        assert child_jobs and all(row["status"] == "done" for row in child_jobs)
        receipt = consumed_output_receipt(db.conn, client.last_call_id, job_id="job-fbv-1")
        assert receipt["result"] == {"ok": True}
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db.close()


def test_live_model_client_fallback_and_circuit_breaker_replay_idempotency(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    db = Database(tmp_path / "fb_replay.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        primary = _live_profile("fbr-primary", "deepseek", model="ds-main", structured_mode="json_schema", max_tokens=512)
        secondary = _live_profile("fbr-secondary", "qwen", model="qwen-fb", structured_mode="json_object", max_tokens=1024)
        client = LiveModelClient(db, primary, budget_microusd=200_000, phase="authoring", fallback_profiles=[secondary])
        contract = {
            "role": "author_test",
            "schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
            "semantic_validator": "fixture/v1",
        }
        send_count = 0

        async def fb_send(prepared, prof):
            nonlocal send_count
            send_count += 1
            if prof.profile_id == "fbr-primary":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error", "code": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            return _raw_envelope(prepared, status_code=200, content='{"ok": true}', model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", fb_send)
        cfg = {"model_profiles": [primary.model_dump(mode="json"), secondary.model_dump(mode="json")]}
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fbr-1", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fbr-1"):
                out1 = asyncio.run(client.acomplete_json("System", "User", job_id="job-fbr-1", kind="author_test", output_contract=contract))
                first_sends = send_count
                # Replay on same (job_id, kind) MUST return settled result without operation_identity_conflict or extra sends.
                out2 = asyncio.run(client.acomplete_json("System", "User", job_id="job-fbr-1", kind="author_test", output_contract=contract))
        assert out1 == {"ok": True}
        assert out2 == {"ok": True}
        assert first_sends == 2
        assert send_count == 2

        # Replay after open-circuit-breaker skip (secondary prepared directly on job_id).
        send_count = 0
        for _ in range(DEFAULT_CIRCUIT_BREAKER.failure_threshold):
            DEFAULT_CIRCUIT_BREAKER.record_failure(primary.profile_id)
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fbr-cb", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fbr-cb"):
                cb1 = asyncio.run(client.acomplete_json("System", "User CB", job_id="job-fbr-cb", kind="author_test", output_contract=contract))
                cb2 = asyncio.run(client.acomplete_json("System", "User CB", job_id="job-fbr-cb", kind="author_test", output_contract=contract))
        assert cb1 == {"ok": True}
        assert cb2 == {"ok": True}
        assert send_count == 1
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db.close()


def test_live_model_client_fallback_reviewer_slot_and_prep_error_propagation(tmp_path, monkeypatch):
    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    monkeypatch.delenv("M3A_MISSING_FB_KEY", raising=False)
    db = Database(tmp_path / "fb_rev_prep.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        packet, _, _ = _review_packet(version_id="ver-fb-rev")
        primary = _live_profile("fbrev-primary", "deepseek", model="ds-main", structured_mode="json_schema")
        secondary = _live_profile("fbrev-secondary", "qwen", model="qwen-fb", structured_mode="json_object")
        missing_cred = _live_profile("fbrev-missing", "llama", model="llama-missing", structured_mode="json_object", credential_env="M3A_MISSING_FB_KEY")

        async def rev_send(prepared, prof):
            if prof.profile_id == "fbrev-primary":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error", "code": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            return _raw_envelope(prepared, status_code=200, content=json.dumps(_valid_review_payload(packet)), model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", rev_send)
        cfg = {"model_profiles": [primary.model_dump(mode="json"), secondary.model_dump(mode="json"), missing_cred.model_dump(mode="json")]}

        # 1. kind="research_reviewer" inherits reviewer slot onto job-fb-... and succeeds via fallback.
        rev_client = LiveModelClient(db, primary, budget_microusd=200_000, phase="research_review", fallback_profiles=[secondary])
        with execution_scope(db, kind="review", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fb-rev", "research", "research_reviewer", "research_review", "running",
                     json.dumps({"reviewer": {"reviewer_id": "rev-1", "model_family": "deepseek"}}), "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fb-rev"):
                out = asyncio.run(
                    rev_client.acomplete_json("System review", json.dumps({"packet": packet}), job_id="job-fb-rev", kind="research_reviewer")
                )
        assert "items" in out and out["items"]["grounding"]["verdict"] == "pass"

        # 2. Fallback slot-prep credential_missing MUST propagate directly without being masked by primary HTTP 400!
        contract = {
            "role": "author_test",
            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False},
            "semantic_validator": "fixture/v1",
        }
        err_client = LiveModelClient(db, primary, budget_microusd=200_000, phase="authoring", fallback_profiles=[missing_cred])
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fb-cred", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fb-cred"):
                with pytest.raises(FrameworkError) as exc_info:
                    asyncio.run(err_client.acomplete_json("System", "User", job_id="job-fb-cred", kind="author_test", output_contract=contract))
        assert exc_info.value.code == "credential_missing"
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db.close()


def test_unified_evidence_run_bounded_isolates_read_timeout_and_propagates_fatal(tmp_path, monkeypatch):
    from edara.framework.policy.unified_evidence import _dedupe_works, arun_breadth_search
    from edara.framework.scout.admission import AdmissionRunner

    db = Database(tmp_path / "ue_bounded.db")
    try:
        ensure_execution_schema(db.conn)
        ws = tmp_path / "ws"
        ws.mkdir()

        class TwoPaperSearch:
            def search(self, query, max_results=10):
                return [
                    {
                        "source": "arxiv",
                        "external_id": "2601.00001",
                        "title": "Healthy Paper",
                        "url": "https://arxiv.org/pdf/2601.00001.pdf",
                        "year": 2026,
                        "abstract": "Controlled evaluation study.",
                    },
                    {
                        "source": "arxiv",
                        "external_id": "2601.00002",
                        "title": "Timed Out Paper",
                        "url": "https://arxiv.org/pdf/2601.00002.pdf",
                        "year": 2026,
                        "abstract": "Timeout target study.",
                    },
                ]

        works = _dedupe_works(TwoPaperSearch().search("controlled evaluation study"))
        timeout_hit_id = next(w["hit_id"] for w in works if w["external_id"] == "2601.00002")

        orig_run = AdmissionRunner.run

        def fake_runner_run(self, hit_id, **kwargs):
            if hit_id == timeout_hit_id:
                raise httpx.ReadTimeout("simulated worker socket timeout")
            return {"status": "admitted", "paper_id": "paper-healthy-rb", "evidence_ids": ["ev-rb-1"]}

        monkeypatch.setattr(AdmissionRunner, "run", fake_runner_run)
        try:
            with execution_scope(db, kind="scout", budget_microusd=200_000, config={}):
                res = asyncio.run(
                    arun_breadth_search(
                        db.conn,
                        "controlled evaluation study",
                        min_papers=1,
                        max_papers=2,
                        search_client=TwoPaperSearch(),
                        workspace=ws,
                        mode="fake",
                    )
                )
            assert [p["paper_id"] for p in res["admitted_papers"]] == ["paper-healthy-rb"]
            assert len(res["admission_errors"]) == 1
            assert "timeout" in res["admission_errors"][0]["error"].lower()

            # Genuine programming error (ValueError) inside run_bounded MUST remain fatal!
            def fatal_runner_run(self, hit_id, **kwargs):
                if hit_id == timeout_hit_id:
                    raise ValueError("corrupt internal parser state")
                return {"status": "admitted", "paper_id": "paper-healthy-rb", "evidence_ids": []}

            monkeypatch.setattr(AdmissionRunner, "run", fatal_runner_run)
            with execution_scope(db, kind="scout", budget_microusd=200_000, config={}):
                with pytest.raises(FrameworkError) as fatal_exc:
                    asyncio.run(
                        arun_breadth_search(
                            db.conn,
                            "controlled evaluation study",
                            min_papers=1,
                            max_papers=2,
                            search_client=TwoPaperSearch(),
                            workspace=ws,
                            mode="fake",
                        )
                    )
            assert fatal_exc.value.code == "parallel_worker_failed"
        finally:
            monkeypatch.setattr(AdmissionRunner, "run", orig_run)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Iteration 3 Regressions: Fallback ReadTimeout replay, 3-profile cleanup,
# and arun_bundle/run_bundle composability with fallback_profiles
# ---------------------------------------------------------------------------


def test_live_model_client_fallback_read_timeout_preserves_unknown_on_replay_and_cleans_chain(tmp_path, monkeypatch):
    from edara.framework.execution.service import RuntimeControlError

    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")
    db = Database(tmp_path / "fb_timeout_replay.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        p1 = _live_profile("fbt-p1", "deepseek", model="ds-main", structured_mode="json_schema")
        p2 = _live_profile("fbt-p2", "qwen", model="qwen-fb", structured_mode="json_object")
        p3 = _live_profile("fbt-p3", "glm", model="glm-fb", structured_mode="json_object")
        contract = {
            "role": "author_test",
            "schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
            "semantic_validator": "fixture/v1",
        }
        cfg = {
            "model_profiles": [p.model_dump(mode="json") for p in (p1, p2, p3)],
            "recovery_policy": {
                "model_transport": {
                    "protocol": "model-transport-recovery/v1",
                    "enabled": True,
                    "max_attempts": 2,
                    "backoff_seconds": [0.0],
                    "jitter_fraction": 0.0,
                    "http_statuses": [408, 409, 429, 500, 502, 503, 504, 529],
                    "retry_closed_unknown": False,
                }
            },
        }

        # 1a. p1(400) -> p2(ReadTimeout) AND 1b. p1(503x2) -> p2(ReadTimeout):
        # Initial call AND replay MUST both raise outcome_unknown, zero resends, job-fb-... not 'running'.
        for idx, primary_status in enumerate((400, 503), start=1):
            DEFAULT_CIRCUIT_BREAKER.reset()
            sends: list[str] = []

            async def send_primary_err_fb_timeout(prepared, prof, _status=primary_status, _sends=sends):
                _sends.append(prof.profile_id)
                if prof.profile_id == "fbt-p1":
                    body = {"error": {"message": f"err {_status}", "type": "invalid_request_error" if _status == 400 else "server_error"}}
                    return RawModelResponse(
                        status_code=_status,
                        headers={},
                        body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                        request_fingerprint=prepared.request_fingerprint,
                    )
                raise httpx.ReadTimeout("simulated fallback socket read timeout")

            monkeypatch.setattr(providers_live, "send_raw", send_primary_err_fb_timeout)
            client = LiveModelClient(db, p1, budget_microusd=200_000, phase="authoring", fallback_profiles=[p2])
            jid = f"job-fbt-{idx}"
            with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
                with db.transaction() as conn:
                    conn.execute(
                        "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (jid, "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                    )
                with job_scope(db, jid):
                    with pytest.raises(RuntimeControlError) as exc_init:
                        asyncio.run(client.acomplete_json("System", f"User {idx}", job_id=jid, kind="author_test", output_contract=contract))
                    assert exc_init.value.code == "outcome_unknown"
                    sends_after_init = list(sends)

                    # Replay MUST preserve outcome_unknown and execute ZERO resends.
                    with pytest.raises(RuntimeControlError) as exc_replay:
                        asyncio.run(client.acomplete_json("System", f"User {idx}", job_id=jid, kind="author_test", output_contract=contract))
                    assert exc_replay.value.code == "outcome_unknown"
                    assert sends == sends_after_init

            fb_rows = db.fetchall(
                "SELECT job_id, status FROM jobs WHERE json_extract(payload,'$.parent_job_id')=? AND job_id LIKE 'job-fb-%'",
                (jid,),
            )
            assert fb_rows and all(row["status"] == "blocked" for row in fb_rows)

        # 2. 3-profile chain: p1(400) -> p2(503x2) -> p3(200) leaves zero intermediate 'running' job-fb-... rows.
        DEFAULT_CIRCUIT_BREAKER.reset()
        chain_sends: list[str] = []

        async def send_3profile_chain(prepared, prof):
            chain_sends.append(prof.profile_id)
            if prof.profile_id == "fbt-p1":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            if prof.profile_id == "fbt-p2":
                body = {"error": {"message": "overloaded", "type": "server_error"}}
                return RawModelResponse(
                    status_code=503,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            return _raw_envelope(prepared, status_code=200, content='{"ok": true}', model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", send_3profile_chain)
        chain_client = LiveModelClient(db, p1, budget_microusd=200_000, phase="authoring", fallback_profiles=[p2, p3])
        with execution_scope(db, kind="authoring", budget_microusd=200_000, config=cfg):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO jobs(job_id, paper_id, kind, phase, status, payload, input_sha256, attempt, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("job-fb3-chain", "research", "author_test", "authoring", "running", "{}", "h" * 64, 1, now()),
                )
            with job_scope(db, "job-fb3-chain"):
                out_chain = asyncio.run(
                    chain_client.acomplete_json("System", "User 3chain", job_id="job-fb3-chain", kind="author_test", output_contract=contract)
                )
                sends_before_replay = list(chain_sends)
                out_replay = asyncio.run(
                    chain_client.acomplete_json("System", "User 3chain", job_id="job-fb3-chain", kind="author_test", output_contract=contract)
                )
        assert out_chain == {"ok": True}
        assert out_replay == {"ok": True}
        assert chain_sends == sends_before_replay == ["fbt-p1", "fbt-p2", "fbt-p2", "fbt-p3"]
        chain_fb_rows = db.fetchall(
            "SELECT job_id, status FROM jobs WHERE json_extract(payload,'$.parent_job_id')='job-fb3-chain' AND job_id LIKE 'job-fb-%'"
        )
        assert len(chain_fb_rows) == 2
        assert all(row["status"] != "running" for row in chain_fb_rows)
        assert sorted(row["status"] for row in chain_fb_rows) == ["done", "failed"]
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db.close()


def test_reviews_arun_bundle_and_run_bundle_compose_with_fallback_profiles(tmp_path, monkeypatch):
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.research.policy import PLAN_POLICY
    from edara.framework.research.reviews import get_bundle, run_bundle

    monkeypatch.setenv("M3A_TEST_KEY", "offline-secret")

    # 1. arun_bundle under PLAN_POLICY: p1(400) -> p2(200) -> status="pass"
    db_plan = Database(tmp_path / "rev_fb_plan.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        criteria_plan = ["grounding", "alignment", "constraints", "consistency", "experimental_design", "rq:primary"]
        packet_plan = {
            "target": {
                "version_id": "plan-fb-1",
                "artifact_id": "art-plan-fb",
                "kind": "experiment_plan",
                "content_hash": "c" * 64,
                "payload": {"title": "Plan Fallback"},
                "dependencies": [],
            },
            "topic": {
                "version_id": "topic-m3a-1",
                "required_rq_ids": ["primary"],
                "scope_rq_ids": ["primary"],
                "questions": [{"rq_id": "primary", "question": "Primary RQ?"}],
            },
            "evidence": [{"evidence_id": "ev-1", "claim": "Claim"}],
            "required_criteria": criteria_plan,
            "carried_limits": [],
        }
        binding_plan = {
            "version_id": "plan-fb-1",
            "content_hash": "c" * 64,
            "topic_contract_version": "topic-m3a-1",
            "packet_hash": _sha_json(packet_plan),
            "policy_version": PLAN_POLICY,
        }
        p1 = _live_profile("rev-fb-p1", "glm", model="glm-main", structured_mode="json_schema")
        p2 = _live_profile("rev-fb-p2", "qwen", model="qwen-fb", structured_mode="json_object")
        r_single = Reviewer(
            "rev-plan",
            p1.model_family,
            _profile_hash(p1),
            LiveModelClient(db_plan, p1, budget_microusd=200_000, phase="research_review", fallback_profiles=[p2]),
        )
        policy_plan = review_policy(
            [r_single],
            required_criteria=criteria_plan,
            author_id="author-1",
            policy_version=PLAN_POLICY,
            author_model_family="deepseek",
            require_cross_family=True,
        )
        policy_plan["mode"] = "live"
        bundle_plan = create_bundle(db_plan.conn, binding=binding_plan, packet=packet_plan, stage="experiment_plan", policy=policy_plan)

        async def plan_send(prepared, prof):
            if prof.profile_id == "rev-fb-p1":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            return _raw_envelope(prepared, status_code=200, content=json.dumps(_valid_review_payload(packet_plan)), model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", plan_send)
        cfg_plan = {"model_profiles": [p1.model_dump(mode="json"), p2.model_dump(mode="json")]}
        with execution_scope(db_plan, kind="review", budget_microusd=500_000, config=cfg_plan):
            res_plan = asyncio.run(arun_bundle(db_plan, bundle_plan, [r_single]))
        assert res_plan["status"] == "pass", (
            res_plan["blocking_reasons"],
            [(a["reviewer_id"], a["status"], a["error_code"], a["error"]) for a in get_bundle(db_plan.conn, bundle_plan)["attempts"]],
        )
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db_plan.close()

    # 2. arun_bundle & run_bundle under LEGACY_POLICY + panel_resilience + standby_reviewers:
    #    rev-1 fails primary (400) and succeeds on fallback (200) -> status="pass".
    for runner_name in ("arun", "run"):
        db_leg = Database(tmp_path / f"rev_fb_leg_{runner_name}.db")
        try:
            DEFAULT_CIRCUIT_BREAKER.reset()
            packet, binding, criteria = _review_packet(version_id=f"ver-leg-{runner_name}")
            p1 = _live_profile("leg-p1", "glm", model="glm-main", structured_mode="json_schema")
            p1_fb = _live_profile("leg-p1-fb", "glm", model="glm-fb", structured_mode="json_object")
            p2 = _live_profile("leg-p2", "qwen", model="qwen-main")
            p3 = _live_profile("leg-p3", "minimax", model="minimax-main")
            p_sb = _live_profile("leg-sb", "llama", model="llama-sb")

            r1 = Reviewer("rev-1", p1.model_family, _profile_hash(p1),
                          LiveModelClient(db_leg, p1, budget_microusd=200_000, phase="research_review", fallback_profiles=[p1_fb]))
            r2 = Reviewer("rev-2", p2.model_family, _profile_hash(p2),
                          LiveModelClient(db_leg, p2, budget_microusd=200_000, phase="research_review"))
            r3 = Reviewer("rev-3", p3.model_family, _profile_hash(p3),
                          LiveModelClient(db_leg, p3, budget_microusd=200_000, phase="research_review"))
            sb = Reviewer("rev-sb", p_sb.model_family, _profile_hash(p_sb),
                          LiveModelClient(db_leg, p_sb, budget_microusd=200_000, phase="research_review"))

            policy_leg = review_policy(
                [r1, r2, r3],
                required_criteria=criteria,
                author_id="author-1",
                author_model_family="deepseek",
                require_cross_family=True,
                panel_resilience=PANEL_RESILIENCE_PROTOCOL,
                standby_reviewers=[sb],
            )
            policy_leg["mode"] = "live"
            bundle_leg = create_bundle(db_leg.conn, binding=binding, packet=packet, stage="proposal", policy=policy_leg)

            async def leg_send(prepared, prof):
                if prof.profile_id == "leg-p1":
                    body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error"}}
                    return RawModelResponse(
                        status_code=400,
                        headers={},
                        body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                        request_fingerprint=prepared.request_fingerprint,
                    )
                return _raw_envelope(prepared, status_code=200, content=json.dumps(_valid_review_payload(packet)), model=prof.model)

            monkeypatch.setattr(providers_live, "send_raw", leg_send)
            cfg_leg = {"model_profiles": [p.model_dump(mode="json") for p in (p1, p1_fb, p2, p3, p_sb)]}
            with execution_scope(db_leg, kind="review", budget_microusd=500_000, config=cfg_leg):
                res_leg = (
                    asyncio.run(arun_bundle(db_leg, bundle_leg, [r1, r2, r3], standby_reviewers=[sb]))
                    if runner_name == "arun"
                    else run_bundle(db_leg, bundle_leg, [r1, r2, r3], standby_reviewers=[sb])
                )
            assert res_leg["status"] == "pass", (
                res_leg["blocking_reasons"],
                [(a["reviewer_id"], a["status"], a["error_code"], a["error"]) for a in get_bundle(db_leg.conn, bundle_leg)["attempts"]],
            )
            assert res_leg["completed_reviewers"] == 3
        finally:
            DEFAULT_CIRCUIT_BREAKER.reset()
            db_leg.close()

    # 3. Negative check: arun_bundle under LEGACY_POLICY + panel_resilience + standby_reviewers
    #    where rev-1 primary fails (400) and fallback hits ReadTimeout -> stays frozen status="unknown"
    #    with ZERO standby failover, ZERO degraded quorum, and ZERO resends on replay.
    db_unk = Database(tmp_path / "rev_fb_unknown.db")
    try:
        DEFAULT_CIRCUIT_BREAKER.reset()
        packet, binding, criteria = _review_packet(version_id="ver-leg-unk")
        p1 = _live_profile("unk-p1", "glm", model="glm-main", structured_mode="json_schema")
        p1_fb = _live_profile("unk-p1-fb", "qwen", model="qwen-fb", structured_mode="json_object")
        p2 = _live_profile("unk-p2", "qwen", model="qwen-main")
        p3 = _live_profile("unk-p3", "minimax", model="minimax-main")
        p_sb = _live_profile("unk-sb", "llama", model="llama-sb")

        r1 = Reviewer("rev-1", p1.model_family, _profile_hash(p1),
                      LiveModelClient(db_unk, p1, budget_microusd=200_000, phase="research_review", fallback_profiles=[p1_fb]))
        r2 = Reviewer("rev-2", p2.model_family, _profile_hash(p2),
                      LiveModelClient(db_unk, p2, budget_microusd=200_000, phase="research_review"))
        r3 = Reviewer("rev-3", p3.model_family, _profile_hash(p3),
                      LiveModelClient(db_unk, p3, budget_microusd=200_000, phase="research_review"))
        sb = Reviewer("rev-sb", p_sb.model_family, _profile_hash(p_sb),
                      LiveModelClient(db_unk, p_sb, budget_microusd=200_000, phase="research_review"))

        policy_unk = review_policy(
            [r1, r2, r3],
            required_criteria=criteria,
            author_id="author-1",
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=PANEL_RESILIENCE_PROTOCOL,
            standby_reviewers=[sb],
        )
        policy_unk["mode"] = "live"
        bundle_unk = create_bundle(db_unk.conn, binding=binding, packet=packet, stage="proposal", policy=policy_unk)

        unk_sends: list[str] = []

        async def unk_send(prepared, prof):
            unk_sends.append(prof.profile_id)
            if prof.profile_id == "unk-p1":
                body = {"error": {"message": "json_schema unsupported", "type": "invalid_request_error"}}
                return RawModelResponse(
                    status_code=400,
                    headers={},
                    body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint,
                )
            if prof.profile_id == "unk-p1-fb":
                raise httpx.ReadTimeout("simulated fallback timeout during review")
            return _raw_envelope(prepared, status_code=200, content=json.dumps(_valid_review_payload(packet)), model=prof.model)

        monkeypatch.setattr(providers_live, "send_raw", unk_send)
        cfg_unk = {"model_profiles": [p.model_dump(mode="json") for p in (p1, p1_fb, p2, p3, p_sb)]}
        with execution_scope(db_unk, kind="review", budget_microusd=500_000, config=cfg_unk):
            res_unk = asyncio.run(arun_bundle(db_unk, bundle_unk, [r1, r2, r3], standby_reviewers=[sb]))
        # Under panel-resilience/v1: rev-1 fallback ReadTimeout stays status="unknown" with ZERO resend
        # and full frozen billing hold, while independent standby completes the 3/3 panel cleanly.
        assert res_unk["status"] == "pass"
        assert res_unk["panel_resilience"]["mode"] == "standby_failover"
        assert "unk-sb" in unk_sends
        assert unk_sends.count("unk-p1-fb") == 1  # ZERO blind resend!
        rev1_attempt = next(a for a in get_bundle(db_unk.conn, bundle_unk)["attempts"] if a["reviewer_id"] == "rev-1")
        assert rev1_attempt["status"] == "unknown"
        unk_holds = db_unk.fetchall(
            "SELECT billing_status, quote_microusd, held_microusd FROM execution_attempts WHERE transport_status='outcome_unknown'"
        )
        assert len(unk_holds) == 1 and unk_holds[0]["billing_status"] == "billing_unknown"
        assert unk_holds[0]["held_microusd"] == unk_holds[0]["quote_microusd"] > 0
        sends_before_replay = list(unk_sends)
        # Replay returns settled pass verdict with ZERO extra model sends
        with execution_scope(db_unk, kind="review", budget_microusd=500_000, config=cfg_unk):
            res_replay = asyncio.run(arun_bundle(db_unk, bundle_unk, [r1, r2, r3], standby_reviewers=[sb]))
        assert res_replay["status"] == "pass"
        assert unk_sends == sends_before_replay
        eval_unk = evaluate_bundle(db_unk.conn, bundle_unk)
        assert eval_unk["status"] == "pass"
    finally:
        DEFAULT_CIRCUIT_BREAKER.reset()
        db_unk.close()


def test_badscientist_gate_allows_conditional_claim_rejection_falsifier_quotes():
    from edara.framework.research.reviews import _vote_concern_acceptance_conflict

    # Genuine falsification-condition quote on a unanimous 'pass' vote MUST NOT trigger false positive.
    pass_quote = {
        "verdict": "pass",
        "reason": (
            "The falsification condition is rigorously defined before execution. "
            "The central claim is rejected if specific quantitative thresholds are not met "
            "(e.g., U difference < 2.0 mIoU, bootstrap lower bound <= 0). "
            "This satisfies the requirement for a pre-specified disconfirming outcome."
        ),
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(pass_quote) is None

    # Non-conditional defect ("rejected because ... not met/supported") MUST STILL be caught!
    real_defect = {
        "verdict": "pass",
        "reason": "The central claim is rejected because specific quantitative thresholds are not met.",
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(real_defect) == "insufficient"

    # Conditional falsifier quote mentioning 'fails to reproduce' or 'rejection if ... not met' -> pass!
    falsifier_repro = {
        "verdict": "pass",
        "reason": (
            "A disconfirming outcome is pre-defined: rejection if the unseen-class advantage disappears "
            "under leakage controls or fails to reproduce across partitions, or if AUROC thresholds are not met."
        ),
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(falsifier_repro) is None

    # Honest gap / prospective limitation disclosure praise -> pass!
    gap_praise = {
        "verdict": "pass",
        "reason": (
            "All claims cite supplied evidence; the gap statement correctly notes the evidence does not "
            "establish the proposed mechanism and is not established by prior work. "
            "It also explicitly notes limitations (real-public data unverified)."
        ),
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(gap_praise) is None

    # Real defects without conditional falsifier / honest-disclosure praise MUST STILL be caught!
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The proposal fails to reproduce the baseline and does not establish its claim.",
        "required_changes": [],
    }) == "misaligned"
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The real-public data is unverified and lacks supporting evidence.",
        "required_changes": [],
    }) == "insufficient"

    # Explicit boundary rules, prior-work limitations, and 'falsified if ... fails to distinguish' praise -> pass!
    for legit_reason in (
        "It specifies that the claim is falsified if the gate fails to distinguish real patterns from synthetic outliers.",
        "The gap's boundary condition correctly reflects the cited limitation that synthetic outliers do not verify real-data capability.",
        "The falsifier explicitly states that synthetic-only gains do not satisfy the real-data claim.",
        "It defines an explicit boundary that proxy-only gains do not satisfy the primary claim and also states that synthetic gains do not support it.",
        "The idea is grounded in supplied evidence that prior outlier evaluation on artificial data does not establish real-data capability.",
        "The requirement is carried as a future obligation to be confirmed during execution, not as a current blocking issue.",
        "All literature-grounding claims cite supplied evidence IDs accurately. No invented evidence.",
        "Claims remain bounded without fabricated citations or unverified results.",
    ):
        assert _vote_concern_acceptance_conflict({
            "verdict": "pass",
            "reason": legit_reason,
            "required_changes": [],
        }) is None, legit_reason

    # Unnegated fabricated/invented/unverified evidence nouns MUST STILL be caught as misaligned!
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The proposal relies on invented evidence and fabricated citations.",
        "required_changes": [],
    }) == "misaligned"

    # Contrastive pivot ('but' / 'however') and negated action verbs before hard defect nouns MUST STILL be caught!
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The artifact does not properly address the blocking issue.",
        "required_changes": [],
    }) == "misaligned"
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The falsifier explicitly states a threshold, but the method does not satisfy it.",
        "required_changes": [],
    }) == "misaligned"
    assert _vote_concern_acceptance_conflict({
        "verdict": "pass",
        "reason": "The idea cites prior evaluation limitations, however the proposal cannot establish its central claim.",
        "required_changes": [],
    }) == "misaligned"

