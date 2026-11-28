"""Unit tests for the zero-drift canonical human dossier compiler, alignment verifier, and exporters."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from edara.framework.p1a.db import now
from edara.framework.research.models import ExecutionContext, VersionRequest
from edara.framework.ui.human_dossier import (
    DOSSIER_SCHEMA,
    assemble_canonical_dossier,
    dossier_cache_path,
    load_cached_translation,
    render_dossier_html,
    render_dossier_markdown,
    save_cached_translation,
    translate_dossier_blocks,
    translation_cache_root,
    verify_bilingual_alignment,
)
from tests.framework.test_research_versions import approve, promotion, research  # noqa: F401


def _seed_delivered_chain(research_fixture):
    db, service, contract = research_fixture
    stamp = now()
    ev1 = "ev-111111111111111111111111"
    ev2 = "ev-222222222222222222222222"
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("paper-1", "RotateKV: 2-Bit KV Cache Quantization", "fixture", "sha-p1", "fixture", "fake", "parsed", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("paper-2", "SCBench: Shared Context Long-Context Benchmark", "fixture", "sha-p2", "fixture", "fake", "parsed", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("paper-1:sec:1", "paper-1", 1, "Results", "RotateKV retains 98.5% long-context accuracy under 2-bit cache compression.", "h1", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("paper-2:sec:2", "paper-2", 2, "Benchmarks", "Eviction methods drop >12% on SCBench shared-context exact-string retrieval.", "h2", stamp),
        )
        conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ev1,
                "paper-1",
                "paper-1:sec:1",
                "atom",
                "RotateKV preserves 98.5% accuracy at 2-bit quantization.",
                "{}",
                "RotateKV retains 98.5% long-context accuracy under 2-bit cache compression.",
                "admitted",
                "accepted",
                stamp,
            ),
        )
        conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ev2,
                "paper-2",
                "paper-2:sec:2",
                "atom",
                "SCBench shows dormant tokens lose recall under eviction.",
                "{}",
                "Eviction methods drop >12% on SCBench shared-context exact-string retrieval.",
                "admitted",
                "accepted",
                stamp,
            ),
        )

    from edara.framework.experiments.responsibility import save_mandate
    from edara.framework.policy.bootstrap import _ensure_mandate

    ctx = ExecutionContext(source="test", actor="author")
    tc_ver = contract["version_id"]
    base_mandate = _ensure_mandate(db.conn, tc_ver)
    with db.transaction():
        mandate = save_mandate(
            db.conn,
            {
                **{k: v for k, v in base_mandate.items() if k not in {"mandate_version", "version_id", "previous_version", "created_at"}},
                "target_stage": "experiment_plan",
                "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
            },
            base_mandate["mandate_version"],
        )

    idea = service.create_version(
        VersionRequest(
            artifact_id="idea-dossier",
            kind="idea",
            expected_head=None,
            topic_contract_version=tc_ver,
            idempotency_key="dossier-idea-1",
            reason="Create idea for dossier test",
            execution_context=ctx,
            payload={
                "title": "DormantEscrow: Equal-Byte 2-Bit Escrow Rehydration",
                "gap_id": "g",
                "operator": "combine",
                "mechanism": f"Keep dormant tokens in 2-bit escrow ({ev1}) and rehydrate on demand ({ev2}).",
                "mechanism_ids": [],
                "prediction": "Improves SCBench recall by >= 5% at equal bytes.",
                "falsifier": "If recall gain is < 3%, reject the mechanism.",
                "rq_ids": ["rq-1"],
                "evidence_ids": [ev1, ev2],
            },
        )
    )
    approve(db, service, idea, key="dossier-idea-rev")
    service.promote(promotion(service, idea, key="dossier-promote"))

    method = service.create_version(
        VersionRequest(
            artifact_id="method-dossier",
            kind="method",
            expected_head=None,
            dependency_version_ids=(idea["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="dossier-method-1",
            reason="Create method for dossier test",
            execution_context=ctx,
            payload={
                "title": "DormantEscrow Method",
                "steps": [f"Allocate 2-bit escrow buffer ({ev1}).", f"Probe top-32 keys per query ({ev2})."],
                "validation": ["Compare against equal-byte eviction on SCBench."],
                "risks": ["Probe overhead may exceed 10% latency."],
                "required_evidence": [ev1, ev2],
            },
        )
    )
    approve(db, service, method, key="dossier-method-rev")

    proposal = service.create_version(
        VersionRequest(
            artifact_id="proposal-dossier",
            kind="proposal",
            expected_head=None,
            dependency_version_ids=(method["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="dossier-prop-1",
            reason="Create proposal for dossier test",
            execution_context=ctx,
            payload={
                "title": "DormantEscrow: Equal-Byte 2-Bit Rehydration for Dormant Long-Context Evidence",
                "problem": f"Pure eviction irreversibly discards dormant KV tokens ({ev2}).",
                "gap": f"Existing 2-bit quantization ({ev1}) does not isolate rehydration causality.",
                "idea": f"Pair an FP16 active tier with a 2-bit dormant escrow ({ev1}, {ev2}).",
                "method": [
                    f"Operator specification. Reserve fixed bytes per layer using 2-bit K/V ({ev1}).",
                    f"Causal no-rehydration control. Execute identical probe and dequantization without attending ({ev2}).",
                ],
                "claims": [
                    {"section": "Gap", "text": "Eviction loses >12% on SCBench.", "evidence_ids": [ev2]},
                ],
                "validation": ["Paired exact-match on SCBench."],
                "risks": ["Quantization error at 2-bit may degrade ranking."],
                "unknowns": ["Optimal k_r across 128k context lengths."],
                "rq_coverage": {"rq-1": "Directly addresses dormant recall under equal-byte budget."},
            },
        )
    )
    approve(db, service, proposal, key="dossier-prop-rev")

    plan = service.create_version(
        VersionRequest(
            artifact_id="plan-dossier",
            kind="experiment_plan",
            expected_head=None,
            dependency_version_ids=(proposal["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="dossier-plan-1",
            reason="Create experiment plan for dossier test",
            execution_context=ctx,
            payload={
                "proposal_version_id": proposal["version_id"],
                "mandate_version": mandate["mandate_version"],
                "rq_ids": ["rq-1"],
                "purpose": "confirmatory",
                "objective": f"Test equal-byte DormantEscrow rehydration on SCBench ({ev2}).",
                "hypothesis": "Rehydration improves far-distance exact-match by >= 5 percentage points.",
                "falsification": "Reject if 95% bootstrap CI lower bound is <= 0 or gain < 3 percentage points.",
                "conditions": [
                    "DormantEscrow (rehydration): 2-bit escrow with k_r=32 rehydration.",
                    "No-Rehydration Control: identical 2-bit probe and compute without attending.",
                ],
                "alternative_explanations": [
                    "Extra probe compute drives the gain; discriminated by No-Rehydration Control matching FLOPs and memory traffic.",
                ],
                "independent_unit": "scbench_instance_id",
                "units": ["scbench_instance_id"],
                "sampling_plan": f"Evaluate 200 SCBench shared-context instances ({ev2}).",
                "sample_size_rationale": "200 paired instances yield >90% power for a 5 percentage point shift.",
                "randomization": "Deterministic hash ordering across arms per instance.",
                "seeds": [20261125, 20261126],
                "analysis": {
                    "estimand": "Paired exact-match difference on far-distance SCBench tasks.",
                    "metrics": ["exact_match"],
                    "independent_unit": "scbench_instance_id",
                    "aggregation": "Mean paired difference across instances.",
                    "missing_rule": "report",
                    "uncertainty_method": "Stratified paired bootstrap with 10,000 resamples.",
                    "interpretation_rules": ["Support if lower 95% CI > 0 and gain >= 3 percentage points."],
                },
                "decision_rules": ["Require calibration recall@32 >= 0.70 before main run."],
                "stop_conditions": ["Stop if calibration recall@32 < 0.70."],
                "limitations": ["Scope limited to 8B open-weight LLM within 200 GPU-hours."],
                "resource_requirements": {
                    "compute": [
                        {
                            "need_id": "4xa100-200h",
                            "kind": "compute",
                            "count": 4,
                            "minimum": {"gpu_count": 4, "gpu_hours": 200, "gpu_memory_gb": 40},
                            "reason": "Total ceiling 4x A100 40GB within 200 GPU-hours.",
                        }
                    ],
                    "access": [],
                    "model_api": [],
                },
                "protocol": [
                    {
                        "node_id": "prep_assets",
                        "kind": "compute",
                        "purpose": "Verify benchmark checksums and splits",
                        "dependencies": [],
                        "system": "VERY LONG MACHINE SYSTEM PROMPT THAT MUST NOT LEAK INTO HUMAN PROSE " * 20,
                        "user": "VERY LONG MACHINE USER PROMPT " * 20,
                    }
                ],
            },
        )
    )
    approve(db, service, plan, key="dossier-plan-rev")
    return db, service, proposal, plan


def test_canonical_dossier_strips_machine_prompts_and_maps_citations(research, tmp_path):
    db, _service, _prop, _plan = _seed_delivered_chain(research)
    dossier = assemble_canonical_dossier(db.conn, run_id="run-test", state_snap={}, workspace_path=tmp_path)

    assert dossier["schema_version"] == DOSSIER_SCHEMA
    assert len(dossier["references"]) == 2
    assert dossier["references"][0]["num"] == 1
    assert dossier["references"][1]["num"] == 2
    assert len(dossier["protocol_appendix"]) == 1
    assert dossier["protocol_appendix"][0]["node_id"] == "prep_assets"
    assert dossier["protocol_appendix"][0]["prompt_chars_stripped"] > 1000

    md_en = render_dossier_markdown(dossier, lang="en")
    assert "VERY LONG MACHINE SYSTEM PROMPT" not in md_en
    assert "ev-111111111111111111111111" not in md_en.split("## §8")[0]
    assert "[1]" in md_en and "[2]" in md_en
    assert "DormantEscrow (rehydration)" in md_en
    assert "10,000" in md_en

    html_en = render_dossier_html(dossier, lang="en")
    assert "VERY LONG MACHINE SYSTEM PROMPT" not in html_en
    assert 'href="#ref-1"' in html_en
    assert "@media print" in html_en


def test_bilingual_alignment_verifier_catches_drift_and_retries_cleanly(research, tmp_path):
    db, _service, _prop, _plan = _seed_delivered_chain(research)
    dossier = assemble_canonical_dossier(db.conn, run_id="run-test", state_snap={}, workspace_path=tmp_path)

    sample_blocks = [
        {"block_id": "b1", "en_text": "Method achieves 98.5% accuracy at 2-bit [1, 2] within 200 GPU-hours.", "translatable": True}
    ]
    bad = verify_bilingual_alignment(sample_blocks, {"b1": "方法在 2-bit 下达到 95.0% 精度 [1]，需 200 GPU-hours。"})
    assert bad["passed"] is False
    assert bad["failed_blocks"][0]["missing_citations"] == [2]
    assert "98.5" in bad["failed_blocks"][0]["missing_numbers"]

    good = verify_bilingual_alignment(sample_blocks, {"b1": "方法在 2-bit 下达到 98.5% 精度 [1, 2]，需 200 GPU-hours。"})
    assert good["passed"] is True
    assert good["citation_anchors_matched"] == 2
    assert good["numeric_anchors_matched"] == good["numeric_anchors_expected"]

    calls = {"count": 0}

    def fake_caller(profile, *, system_prompt, user_payload):
        calls["count"] += 1
        if "blocks" in user_payload:
            out = {}
            for item in user_payload["blocks"]:
                bid = item["block_id"]
                if bid == "s2_problem":
                    out[bid] = "纯驱逐机制会不可逆地丢弃休眠 KV 令牌。"
                else:
                    out[bid] = "中文忠实直译：" + item["en_text"]
            return {"translations": out}
        out = {}
        for item in user_payload["repair_blocks"]:
            out[item["block_id"]] = "修复后中文直译：" + item["en_text"]
        return {"translations": out}

    translated = translate_dossier_blocks(
        dossier,
        profile={"model": "fake-translator", "base_url": "http://local"},
        workspace_path=tmp_path,
        batch_size=50,
        caller=fake_caller,
    )
    assert calls["count"] == 2
    assert translated["alignment_audit"]["passed"] is True
    assert translated["translation"]["available"] is True
    cache_file = dossier_cache_path(tmp_path, translated["chain_sha256"])
    assert cache_file.is_file()
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["alignment_audit"]["passed"] is True

    reloaded = assemble_canonical_dossier(db.conn, run_id="run-test", state_snap={}, workspace_path=tmp_path)
    assert reloaded["translation"]["available"] is True
    assert reloaded["alignment_audit"]["passed"] is True

    md_bi = render_dossier_markdown(reloaded, lang="bilingual")
    assert "零偏移 1:1 对齐通过" in md_bi
    assert "Original (EN)" in md_bi
    md_zh = render_dossier_markdown(reloaded, lang="zh")
    assert "Original (EN)" not in md_zh

    html_bi = render_dossier_html(reloaded, lang="bilingual")
    assert "中英对照" in html_bi and "纯中文版" in html_bi and "英文审定原稿" in html_bi


def test_human_dossier_denoises_broken_headings_repeated_disclaimers_and_duplicate_objective():
    from edara.framework.ui.human_dossier import (
        _split_named_entry,
        _strip_repeated_disclaimer_tail,
    )

    # 1. Orphan trailing word after period before colon is cleanly separated
    hd1, body1 = _split_named_entry(
        "Comparator arms (matched memory/compute) to isolate the rehydration confound. Proposed arms: Arm A vs Arm B.",
        fallback_prefix="Step",
        index=4,
    )
    assert hd1 == "Comparator arms (matched memory/compute) to isolate the rehydration confound"
    assert "Proposed" not in hd1
    assert body1.startswith("Proposed arms:")

    # 2. Long unpunctuated step derives a meaningful lead heading instead of raw 'Step 6'
    hd2, _ = _split_named_entry(
        "Step 6: Verify bit-exact cache budget telemetry across every attention head before launching the primary evaluation sweep across all benchmarks",
        fallback_prefix="Step",
        index=6,
    )
    assert hd2 != "Step 6"
    assert "Verify bit-exact cache budget" in hd2

    # 3. Repeated trailing boilerplate disclaimer is kept once, stripped thereafter, and preserves cited/numeric sentences
    seen_en = [False]
    first_en = _strip_repeated_disclaimer_tail(
        "We test fixed-byte rehydration across 200 shared-context prompts. This is a prospective design, not a validity claim.",
        seen_flag=seen_en,
        is_zh=False,
    )
    assert "prospective design, not a validity claim" in first_en
    second_en = _strip_repeated_disclaimer_tail(
        "Latency and throughput are measured outcomes rather than matching criteria. This is a prospective design, not a validity claim.",
        seen_flag=seen_en,
        is_zh=False,
    )
    assert "not a validity claim" not in second_en
    assert second_en.endswith("matching criteria.")

    # Never strip a sentence that holds a citation or number
    cited_en = _strip_repeated_disclaimer_tail(
        "Control arm matches FLOPs. No experiments have been executed for [1] across 3 seeds.",
        seen_flag=seen_en,
        is_zh=False,
    )
    assert "[1]" in cited_en and "3 seeds" in cited_en

    # Chinese counterpart keeps first and strips subsequent repeated boilerplate
    seen_zh = [False]
    first_zh = _strip_repeated_disclaimer_tail(
        "我们在 200 条样本上检验等字节再水化。本计划不报告已执行的结果。",
        seen_flag=seen_zh,
        is_zh=True,
    )
    assert "本计划不报告已执行的结果" in first_zh
    second_zh = _strip_repeated_disclaimer_tail(
        "延迟与吞吐量为测量结果，而非匹配标准。这是前瞻性设计，而非有效性主张。",
        seen_flag=seen_zh,
        is_zh=True,
    )
    assert "而非有效性主张" not in second_zh
    assert second_zh.endswith("而非匹配标准。")


def test_readonly_workspace_translation_writes_only_to_cache_root_not_deliveries(research, tmp_path):
    db, _service, _prop, _plan = _seed_delivered_chain(research)
    ro_ws = tmp_path / "historical_ws"
    ro_ws.mkdir()
    deliveries = ro_ws / "deliveries"
    deliveries.mkdir()
    (ro_ws / ".readonly").write_text("", encoding="utf-8")
    os.chmod(deliveries, 0o555)
    try:
        data_root = tmp_path / "wb_data"
        data_root.mkdir()
        cache_root = translation_cache_root(data_root)
        assert cache_root is not None

        dossier = assemble_canonical_dossier(
            db.conn,
            run_id="run-ro",
            state_snap={},
            workspace_path=ro_ws,
            cache_root=cache_root,
            read_only=True,
        )
        assert dossier["translation"]["available"] is False

        def fake_caller(profile, *, system_prompt, user_payload):
            items = user_payload.get("blocks") or user_payload.get("repair_blocks") or []
            return {"translations": {item["block_id"]: "中文直译：" + item["en_text"] for item in items}}

        translated = translate_dossier_blocks(
            dossier,
            profile={"model": "fake-translator", "base_url": "http://local"},
            workspace_path=ro_ws,
            batch_size=50,
            caller=fake_caller,
            cache_root=cache_root,
            read_only=True,
        )
        assert translated["translation"]["available"] is True
        saved_path = dossier_cache_path(ro_ws, translated["chain_sha256"], cache_root=cache_root, read_only=True)
        assert saved_path.is_file()
        assert cache_root in saved_path.parents
        assert list(deliveries.iterdir()) == []

        reloaded = assemble_canonical_dossier(
            db.conn,
            run_id="run-ro",
            state_snap={},
            workspace_path=ro_ws,
            cache_root=cache_root,
            read_only=True,
        )
        assert reloaded["translation"]["available"] is True
        assert reloaded["translation"]["cache_file"] == str(saved_path)
        assert list(deliveries.iterdir()) == []

        # Even without cache_root, read_only=True falls back to temp dir and never writes into deliveries/.
        no_root_path = dossier_cache_path(ro_ws, translated["chain_sha256"], cache_root=None, read_only=True)
        assert deliveries not in no_root_path.parents
        save_cached_translation(ro_ws, {"schema_version": translated["translation"].get("schema_version") or "edara.human-dossier-translation/v1", "chain_sha256": translated["chain_sha256"], "translations": {"doc_title": "中文标题"}}, read_only=True)
        assert no_root_path.is_file()
        assert list(deliveries.iterdir()) == []
    finally:
        os.chmod(deliveries, 0o755)


def test_load_cached_translation_falls_back_readonly_to_legacy_deliveries(tmp_path):
    ws = tmp_path / "legacy_ws"
    ws.mkdir()
    chain_sha = "a" * 64
    legacy_path = ws / "deliveries" / f"human-dossier-{chain_sha[:16]}.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text(
        json.dumps(
            {
                "schema_version": "edara.human-dossier-translation/v1",
                "chain_sha256": chain_sha,
                "translations": {"doc_title": "旧版直译"},
            }
        ),
        encoding="utf-8",
    )
    cache_root = tmp_path / "wb_data" / ".workbench" / "translation_cache"
    loaded = load_cached_translation(ws, chain_sha, cache_root=cache_root, read_only=True)
    assert loaded is not None
    assert loaded["translations"]["doc_title"] == "旧版直译"
    assert not cache_root.exists()


def test_ui_translate_endpoint_writes_cache_to_data_root_not_readonly_workspace(research, tmp_path, monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    import edara.framework.ui.human_dossier as hd_mod
    from edara.framework.ui.server import create_app

    _ = fastapi
    from edara.framework.execution.service import RuntimeService

    db, _service, _prop, _plan = _seed_delivered_chain(research)
    RuntimeService(db.conn).initialize()
    db_path = Path(db.path)
    db.close()

    ws_dir = db_path.parent
    deliveries = ws_dir / "deliveries"
    deliveries.mkdir(exist_ok=True)
    (ws_dir / ".readonly").write_text("", encoding="utf-8")
    os.chmod(deliveries, 0o555)
    data_root = tmp_path / "wb_data"
    data_root.mkdir()
    try:
        monkeypatch.setattr(
            hd_mod,
            "default_translation_profile",
            lambda: {"model": "fake-translator", "base_url": "http://local", "api_key": "test"},
        )
        monkeypatch.setattr(
            hd_mod,
            "_call_openai_json",
            lambda profile, *, system_prompt, user_payload, timeout=120: {
                "translations": {
                    item["block_id"]: "API直译：" + item["en_text"]
                    for item in (user_payload.get("blocks") or user_payload.get("repair_blocks") or [])
                }
            },
        )
        app = create_app([ws_dir], data_root=data_root)
        with TestClient(app) as client:
            runs = client.get("/api/runs").json()["runs"]
            run_id = runs[0]["run_id"]
            assert runs[0]["has_zh_translation"] is False
            resp = client.post(f"/api/runs/{run_id}/human-dossier/translate")
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["translation"]["available"] is True
            cache_file = hd_mod.Path(body["translation"]["cache_file"])
            assert cache_file.is_file()
            expected_root = data_root.resolve() / ".workbench" / "translation_cache"
            assert expected_root in cache_file.parents
            assert list(deliveries.iterdir()) == []

            runs_after = client.get("/api/runs").json()["runs"]
            assert runs_after[0]["has_zh_translation"] is True
    finally:
        os.chmod(deliveries, 0o755)


def test_epistemic_breakdown_counts_all_tags_and_renders_proportions(research, tmp_path):
    from edara.framework.execution.service import RuntimeService
    from edara.framework.experiments import store as exp_store
    from edara.framework.experiments.responsibility import save_mandate
    from edara.framework.policy import tree_store
    from edara.framework.policy.bootstrap import _ensure_mandate

    db, service, contract = research
    stamp = now()
    ev1 = "ev-aaaa11111111111111111111"
    ev2 = "ev-bbbb22222222222222222222"
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("paper-e1", "Epistemic Paper 1", "fixture", "sha-e1", "fixture", "fake", "parsed", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("paper-e2", "Epistemic Paper 2", "fixture", "sha-e2", "fixture", "fake", "parsed", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("paper-e1:sec:1", "paper-e1", 1, "Results", "Baseline drops 12% under eviction.", "he1", stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("paper-e2:sec:1", "paper-e2", 1, "Results", "2-bit quantization preserves 98% accuracy.", "he2", stamp),
        )
        conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (ev1, "paper-e1", "paper-e1:sec:1", "atom", "Baseline drops 12%.", "{}", "Baseline drops 12% under eviction.", "admitted", "accepted", stamp),
        )
        conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (ev2, "paper-e2", "paper-e2:sec:1", "atom", "2-bit preserves 98%.", "{}", "2-bit quantization preserves 98% accuracy.", "admitted", "accepted", stamp),
        )

    ctx = ExecutionContext(source="test", actor="author")
    tc_ver = contract["version_id"]
    base_mandate = _ensure_mandate(db.conn, tc_ver)
    with db.transaction():
        mandate = save_mandate(
            db.conn,
            {
                **{k: v for k, v in base_mandate.items() if k not in {"mandate_version", "version_id", "previous_version", "created_at"}},
                "target_stage": "experiment_plan",
                "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan", "result_assessment"],
            },
            base_mandate["mandate_version"],
        )

    idea = service.create_version(
        VersionRequest(
            artifact_id="idea-ep",
            kind="idea",
            expected_head=None,
            topic_contract_version=tc_ver,
            idempotency_key="ep-idea-1",
            reason="Idea with epistemic tags",
            execution_context=ctx,
            payload={
                "title": "Epistemic Idea",
                "gap_id": "g",
                "operator": "combine",
                "mechanism": f"[CITED_LITERATURE] Eviction drops 12% ({ev1}). [INTERPRETATION] Escrow preserves dormant keys.",
                "mechanism_ids": [],
                "prediction": "[INTERPRETATION] Rehydration recovers >= 5% exact match.",
                "falsifier": "Reject if recall gain < 3%.",
                "rq_ids": ["rq-1"],
                "evidence_ids": [ev1, ev2],
            },
        )
    )
    approve(db, service, idea, key="ep-idea-rev")
    service.promote(promotion(service, idea, key="ep-promote"))

    method = service.create_version(
        VersionRequest(
            artifact_id="method-ep",
            kind="method",
            expected_head=None,
            dependency_version_ids=(idea["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="ep-method-1",
            reason="Method with method_proposal tag",
            execution_context=ctx,
            payload={
                "title": "Epistemic Method",
                "steps": [f"[METHOD_PROPOSAL] Maintain a 2-bit escrow buffer ({ev2})."],
                "validation": ["Compare on SCBench."],
                "risks": ["Latency overhead > 10%."],
                "required_evidence": [ev1, ev2],
            },
        )
    )
    approve(db, service, method, key="ep-method-rev")

    proposal = service.create_version(
        VersionRequest(
            artifact_id="proposal-ep",
            kind="proposal",
            expected_head=None,
            dependency_version_ids=(method["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="ep-prop-1",
            reason="Proposal with epistemic tags",
            execution_context=ctx,
            payload={
                "title": "Epistemic Proposal",
                "problem": f"Pure eviction drops recall ({ev1}).",
                "gap": f"Existing quantization lacks selective rehydration ({ev2}).",
                "idea": "Escrow rehydration restores dormant tokens.",
                "method": [f"Reserve 2-bit escrow ({ev2})."],
                "claims": [{"section": "Gap", "text": "[CITED_LITERATURE] Eviction drops 12%.", "evidence_ids": [ev1]}],
                "validation": ["Paired exact-match on SCBench."],
                "risks": ["Quantization noise."],
                "unknowns": ["Optimal k_r."],
                "rq_coverage": {"rq-1": "Addresses dormant recall."},
            },
        )
    )
    approve(db, service, proposal, key="ep-prop-rev")

    plan = service.create_version(
        VersionRequest(
            artifact_id="plan-ep",
            kind="experiment_plan",
            expected_head=None,
            dependency_version_ids=(proposal["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="ep-plan-1",
            reason="Plan with method_proposal tag",
            execution_context=ctx,
            payload={
                "proposal_version_id": proposal["version_id"],
                "mandate_version": mandate["mandate_version"],
                "rq_ids": ["rq-1"],
                "purpose": "confirmatory",
                "objective": f"[METHOD_PROPOSAL] Benchmark escrow rehydration ({ev2}).",
                "hypothesis": "Rehydration improves exact match by >= 5 percentage points.",
                "falsification": "Reject if 95% CI lower bound <= 0.",
                "conditions": ["Escrow: 2-bit escrow.", "Control: no rehydration."],
                "alternative_explanations": ["Extra compute drives gain; matched FLOPs control."],
                "independent_unit": "scbench_instance_id",
                "units": ["scbench_instance_id"],
                "sampling_plan": f"Evaluate 200 instances ({ev2}).",
                "sample_size_rationale": "200 instances give >90% power.",
                "randomization": "Hash ordering.",
                "seeds": [20261125],
                "analysis": {
                    "estimand": "Paired exact-match diff.",
                    "metrics": ["exact_match"],
                    "independent_unit": "scbench_instance_id",
                    "aggregation": "Mean diff.",
                    "missing_rule": "report",
                    "uncertainty_method": "Paired bootstrap.",
                    "interpretation_rules": ["Support if lower 95% CI > 0."],
                },
                "limitations": ["8B model only."],
                "decision_rules": ["Require calibration recall >= 0.70."],
                "stop_conditions": ["Stop if calibration recall < 0.70."],
                "resource_requirements": {
                    "compute": [{"need_id": "gpu", "kind": "compute", "count": 1, "minimum": {"gpu_count": 1, "gpu_hours": 10}, "reason": "10h GPU"}],
                    "access": [],
                    "model_api": [],
                },
                "protocol": [
                    {
                        "node_id": "prep_ep",
                        "kind": "compute",
                        "purpose": "Verify split",
                        "dependencies": [],
                        "system": "sys",
                        "user": "usr",
                    }
                ],
            },
        )
    )
    approve(db, service, plan, key="ep-plan-rev")

    RuntimeService(db.conn).initialize()
    with db.transaction():
        exp_store.initialize(db.conn)
        tree_store.ensure_tree_schema(db.conn)
        impl = exp_store.put(db.conn, "implementations", plan["version_id"], None, {"plan_version_id": plan["version_id"]})
        res_fact = exp_store.put(
            db.conn,
            "result_manifests",
            plan["version_id"],
            None,
            {"plan_version_id": plan["version_id"], "execution_status": "succeeded", "metrics": {"exact_match": 0.41}},
        )
        ana_fact = exp_store.put(
            db.conn,
            "analysis_results",
            plan["version_id"],
            None,
            {
                "plan_version_id": plan["version_id"],
                "result_id": res_fact["id"],
                "implementation_id": impl["id"],
                "verification": {"status": "verified"},
            },
        )

    assessment = service.create_version(
        VersionRequest(
            artifact_id="assess-ep",
            kind="result_assessment",
            expected_head=None,
            dependency_version_ids=(plan["version_id"],),
            topic_contract_version=tc_ver,
            idempotency_key="ep-assess-1",
            reason="Assessment with observed data and negative_refuted disposition",
            execution_context=ctx,
            payload={
                "plan_version_id": plan["version_id"],
                "rq_ids": ["rq-1"],
                "result_ids": [res_fact["id"]],
                "analysis_ids": [ana_fact["id"]],
                "claims": [
                    {
                        "claim_id": "c-1",
                        "rq_ids": ["rq-1"],
                        "text": "[OBSERVED_DATA] Exact match reached 0.41 vs 0.44 control.",
                        "relation": "contradicts",
                        "result_ids": [res_fact["id"]],
                    }
                ],
                "deviations": ["[OBSERVED_DATA] Gain was -0.03 below falsification threshold."],
                "outcome_disposition": "negative_refuted",
                "recommended_action": "revise_method",
            },
        )
    )
    assert assessment["kind"] == "result_assessment"

    tier_a = tree_store.insert_reopen_trigger(
        db.conn,
        trigger_id="trg-tier-a-1",
        execution_id="exec-ep",
        source_version_id=plan["version_id"],
        target_version_id=method["version_id"],
        target_kind="method",
        trigger_kind="experiment_feedback",
        trigger_ref="manifest-ref-1",
        source_sha256="a" * 64,
        affected_fields=["steps"],
        failure_attribution="method_design",
        empirically_validated=1,
        payload={"summary": "Host-attested falsification on SCBench", "reason": "Host-attested falsification on SCBench"},
        actor="host_sandbox",
    )
    tier_b = tree_store.insert_reopen_trigger(
        db.conn,
        trigger_id="trg-tier-b-1",
        execution_id="exec-ep",
        source_version_id=plan["version_id"],
        target_version_id=plan["version_id"],
        target_kind="experiment_plan",
        trigger_kind="user_change",
        trigger_ref="downstream-fb:unverified-1",
        source_sha256="b" * 64,
        affected_fields=["sampling_plan"],
        failure_attribution="plan_protocol",
        empirically_validated=0,
        payload={
            "summary": "[UNVERIFIED_EXTERNAL_FEEDBACK] External run suggests expanding sampling_plan",
            "reason": "[UNVERIFIED_EXTERNAL_FEEDBACK] External run suggests expanding sampling_plan",
        },
        actor="downstream-experiment",
    )
    with db.transaction():
        db.conn.execute(
            "INSERT INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
            (
                "downstream-fb:standalone-b",
                "c" * 64,
                "downstream_feedback_receipt",
                plan["version_id"],
                json.dumps(
                    {
                        "status": "awaiting_user_confirmation",
                        "tier": "B",
                        "empirically_validated": False,
                        "reason": "[UNVERIFIED_EXTERNAL_FEEDBACK] Standalone external observation",
                    }
                ),
                stamp,
            ),
        )

    dossier = assemble_canonical_dossier(db.conn, run_id="run-epistemic", state_snap={}, workspace_path=tmp_path)
    eb = dossier["epistemic_breakdown"]
    assert eb["counts"] == {
        "observed_data": 2,
        "cited_literature": 2,
        "interpretation": 2,
        "unverified_external_feedback": 2,
        "method_proposal": 2,
    }
    assert eb["total_tagged"] == 10
    assert eb["outcome_disposition"] == "negative_refuted"
    assert len(eb["tier_a_triggers"]) == 1
    assert eb["tier_a_triggers"][0]["trigger_id"] == tier_a["trigger_id"]
    assert eb["tier_a_triggers"][0]["empirically_validated"] == 1
    assert eb["tier_a_triggers"][0]["confirmed"] is True
    assert len(eb["tier_b_triggers"]) == 1
    assert eb["tier_b_triggers"][0]["trigger_id"] == tier_b["trigger_id"]
    assert eb["tier_b_triggers"][0]["empirically_validated"] == 0
    assert eb["tier_b_triggers"][0]["confirmed"] is False

    html_before = render_dossier_html(dossier, lang="en")
    assert 'data-testid="epistemic-breakdown-bar"' in html_before
    assert "width:20.00%" in html_before
    assert "[OBSERVED_DATA]" in html_before and "[METHOD_PROPOSAL]" in html_before
    assert 'data-testid="outcome-disposition-badge"' in html_before and "negative_refuted" in html_before
    assert 'data-testid="tier-a-trigger-badge"' in html_before
    assert 'data-testid="tier-b-trigger-badge" data-confirmed="false"' in html_before

    md_before = render_dossier_markdown(dossier, lang="en")
    assert "`[OBSERVED_DATA]`: `2` (20.0%)" in md_before
    assert "`[METHOD_PROPOSAL]`: `2` (20.0%)" in md_before
    assert "`negative_refuted`" in md_before
    assert "Tier A 实证触发器" in md_before
    assert "confirmed=False" in md_before

    # Confirm Tier B trigger via immutable execution_commands receipt
    tree_store.confirm_reopen_trigger(
        db.conn,
        trigger_id=tier_b["trigger_id"],
        actor="human",
        reason="Reviewed and confirmed sampling_plan change",
    )
    dossier_confirmed = assemble_canonical_dossier(db.conn, run_id="run-epistemic", state_snap={}, workspace_path=tmp_path)
    eb2 = dossier_confirmed["epistemic_breakdown"]
    assert eb2["tier_b_triggers"][0]["confirmed"] is True

    html_after = render_dossier_html(dossier_confirmed, lang="en")
    assert 'data-testid="tier-b-trigger-badge" data-confirmed="true"' in html_after
    md_after = render_dossier_markdown(dossier_confirmed, lang="en")
    assert "confirmed=True" in md_after


def test_epistemic_breakdown_novelty_badges_and_xss_escaping(research, tmp_path, monkeypatch):
    from edara.framework.research import design_oversight

    db, _service, _prop, _plan = _seed_delivered_chain(research)
    dossier_unverified = assemble_canonical_dossier(db.conn, run_id="run-nov", state_snap={}, workspace_path=tmp_path)
    eb = dossier_unverified["epistemic_breakdown"]
    assert eb["novelty_grounding"] is not None
    assert eb["novelty_grounding"]["status"] == "UNVERIFIED_EXHAUSTION"
    assert eb["novelty_verified"] is False

    html_unv = render_dossier_html(dossier_unverified, lang="en")
    assert 'data-testid="novelty-unverified-badge"' in html_unv
    assert "UNVERIFIED_EXHAUSTION" in html_unv
    md_unv = render_dossier_markdown(dossier_unverified, lang="en")
    assert "UNVERIFIED" in md_unv and "UNVERIFIED_EXHAUSTION" in md_unv

    # Verified novelty state
    monkeypatch.setattr(
        design_oversight,
        "novelty_grounding_status",
        lambda conn, version: {"protocol": "research-design/v4", "status": "VERIFIED_NOVEL", "novelty_verified": True, "satisfied": True},
    )
    dossier_ver = assemble_canonical_dossier(db.conn, run_id="run-nov", state_snap={}, workspace_path=tmp_path)
    assert dossier_ver["epistemic_breakdown"]["novelty_verified"] is True
    html_ver = render_dossier_html(dossier_ver, lang="en")
    assert 'data-testid="novelty-verified-badge"' in html_ver
    assert 'data-testid="novelty-unverified-badge"' not in html_ver
    md_ver = render_dossier_markdown(dossier_ver, lang="en")
    assert "VERIFIED_NOVEL" in md_ver

    # XSS escaping in rendered HTML
    xss_dossier = {
        **dossier_ver,
        "epistemic_breakdown": {
            "counts": {
                "observed_data": 1,
                "cited_literature": 0,
                "interpretation": 0,
                "unverified_external_feedback": 1,
                "method_proposal": 0,
            },
            "total_tagged": 2,
            "novelty_grounding": {"status": '<script>alert("ng")</script>'},
            "novelty_verified": False,
            "outcome_disposition": '<img src=x onerror="alert(1)">',
            "tier_a_triggers": [
                {
                    "trigger_id": 'trg-" onclick="alert(2)',
                    "trigger_kind": "experiment_feedback",
                    "target_kind": "method",
                    "empirically_validated": 1,
                    "confirmed": True,
                    "summary": "<script>alert('tierA')</script>",
                }
            ],
            "tier_b_triggers": [
                {
                    "trigger_id": "trg-b-<xss>",
                    "trigger_kind": "user_change",
                    "target_kind": "experiment_plan",
                    "empirically_validated": 0,
                    "confirmed": False,
                    "summary": '<b>" onmouseover="alert(3)</b>',
                }
            ],
        },
    }
    xss_html = render_dossier_html(xss_dossier, lang="en")
    assert "<script>alert(" not in xss_html
    assert '<img src=x onerror=' not in xss_html
    assert '" onclick="alert(2)' not in xss_html
    assert '" onmouseover="alert(3)' not in xss_html
    assert "&lt;script&gt;alert(&#x27;tierA&#x27;)&lt;/script&gt;" in xss_html


def test_epistemic_breakdown_legacy_db_without_reopen_triggers_table(tmp_path):
    import sqlite3
    from edara.framework.storage.readonly import open_readonly_sqlite

    db_path = tmp_path / "legacy_no_triggers.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE papers (paper_id TEXT PRIMARY KEY, title TEXT, source_path TEXT, raw_sha256 TEXT, raw_path TEXT, mode TEXT, status TEXT, created_at TEXT);
            CREATE TABLE evidence (evidence_id TEXT PRIMARY KEY, paper_id TEXT, section_id TEXT, kind TEXT, claim TEXT, payload TEXT, quote TEXT, status TEXT, review_status TEXT, created_at TEXT);
            CREATE TABLE research_contracts (version_id TEXT PRIMARY KEY, payload_json TEXT, content_hash TEXT, created_at TEXT);
            CREATE TABLE research_heads (artifact_id TEXT PRIMARY KEY, version_id TEXT);
            CREATE TABLE research_versions (
                version_id TEXT PRIMARY KEY, artifact_id TEXT, kind TEXT, revision_number INTEGER,
                lineage_id TEXT, topic_contract_version TEXT, payload_json TEXT, dependencies_json TEXT,
                evidence_json TEXT, materials_json TEXT, requirements_json TEXT, provenance_json TEXT,
                content_hash TEXT, created_at TEXT
            );
            CREATE TABLE research_selection (singleton INTEGER PRIMARY KEY, selection_revision INTEGER, version_id TEXT, decision_id TEXT);
            CREATE TABLE research_promotions (decision_id TEXT PRIMARY KEY, version_id TEXT, selection_revision INTEGER, job_id TEXT, receipt_json TEXT, created_at TEXT);
            CREATE TABLE research_rollbacks (decision_id TEXT PRIMARY KEY, version_id TEXT, selection_revision INTEGER, job_id TEXT, receipt_json TEXT, created_at TEXT);
            """
        )
        conn.execute(
            "INSERT INTO research_contracts VALUES('tc-leg', ?, 'h-tc', '2026-01-01T00:00:00Z')",
            (
                json.dumps(
                    {
                        "topic": "Legacy Topic",
                        "questions": [{"rq_id": "rq-1", "question": "Q1?"}],
                        "scope_rq_ids": ["rq-1"],
                        "required_rq_ids_by_stage": {
                            "idea": ["rq-1"],
                            "method": ["rq-1"],
                            "proposal": ["rq-1"],
                            "experiment_plan": ["rq-1"],
                        },
                    }
                ),
            ),
        )
        conn.execute("INSERT INTO research_heads VALUES('@contract', 'tc-leg')")
        conn.execute(
            "INSERT INTO research_versions VALUES('ver-prop-leg','prop-leg','proposal',1,'lin-leg','tc-leg',?,?,?,?,?,?, 'h-prop', '2026-01-01T00:01:00Z')",
            (
                json.dumps({"title": "Legacy Proposal", "problem": "[CITED_LITERATURE] Legacy gap.", "idea": "[INTERPRETATION] Legacy idea."}),
                "[]",
                "[]",
                "[]",
                "[]",
                "{}",
            ),
        )
        conn.execute("INSERT INTO research_heads VALUES('prop-leg', 'ver-prop-leg')")
        conn.commit()

    with open_readonly_sqlite(db_path) as ro_conn:
        dossier = assemble_canonical_dossier(ro_conn, run_id="legacy-run", state_snap={}, workspace_path=tmp_path, read_only=True)
        eb = dossier["epistemic_breakdown"]
        assert eb["counts"]["cited_literature"] == 1
        assert eb["counts"]["interpretation"] == 1
        assert eb["total_tagged"] == 2
        assert eb["tier_a_triggers"] == []
        assert eb["tier_b_triggers"] == []
        md = render_dossier_markdown(dossier, lang="en")
        html = render_dossier_html(dossier, lang="en")
        assert "`[CITED_LITERATURE]`: `1`" in md
        assert 'data-testid="epistemic-breakdown-bar"' in html


def test_http_human_dossier_epistemic_badges_and_strict_ro_zero_writes(research, tmp_path):
    fastapi = pytest.importorskip("fastapi")
    _ = fastapi
    from fastapi.testclient import TestClient
    from edara.framework.execution.service import RuntimeService
    from edara.framework.policy import tree_store
    from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter
    from edara.framework.storage.readonly import open_readonly_sqlite
    from edara.framework.ui.server import create_app

    db, _service, _prop, plan = _seed_delivered_chain(research)
    RuntimeService(db.conn).initialize()
    tree_store.ensure_tree_schema(db.conn)
    tree_store.insert_reopen_trigger(
        db.conn,
        trigger_id="trg-http-b",
        execution_id="exec-http",
        source_version_id=plan["version_id"],
        target_version_id=plan["version_id"],
        target_kind="experiment_plan",
        trigger_kind="user_change",
        trigger_ref="downstream-fb:http-1",
        source_sha256="d" * 64,
        affected_fields=["sampling_plan"],
        failure_attribution="plan_protocol",
        empirically_validated=0,
        payload={"summary": "[UNVERIFIED_EXTERNAL_FEEDBACK] HTTP quarantine test"},
        actor="downstream-experiment",
    )
    with db.transaction():
        db.conn.execute(
            "INSERT INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
            (
                "downstream-fb:http-tier-a",
                "e" * 64,
                "downstream_feedback_receipt",
                plan["version_id"],
                json.dumps({"tier": "A", "empirically_validated": True, "outcome_disposition": "inconclusive_underpowered"}),
                now(),
            ),
        )
    db_path = Path(db.path)
    db.close()

    ws_dir = db_path.parent
    deliveries = ws_dir / "deliveries"
    deliveries.mkdir(exist_ok=True)
    (ws_dir / ".readonly").write_text("", encoding="utf-8")
    data_root = tmp_path / "wb_data_ro"
    data_root.mkdir()

    db_bytes_before = db_path.read_bytes()
    db_stat_before = (db_path.stat().st_size, db_path.stat().st_mtime_ns)
    os.chmod(deliveries, 0o555)
    os.chmod(db_path, 0o444)
    os.chmod(ws_dir, 0o555)
    try:
        with open_readonly_sqlite(db_path) as ro_conn:
            summary = LegacyReadOnlyAdapter(ro_conn).summary_projection(run_id="ro-run", label="ro-run", workspace_path=str(ws_dir))
            assert summary["schema_era"]

        app = create_app([ws_dir], data_root=data_root, read_only=True)
        with TestClient(app) as client:
            runs = client.get("/api/runs").json()["runs"]
            run_id = runs[0]["run_id"]

            r_json = client.get(f"/api/runs/{run_id}/human-dossier?format=json")
            assert r_json.status_code == 200, r_json.text
            eb = r_json.json()["epistemic_breakdown"]
            assert eb["counts"]["unverified_external_feedback"] == 1
            assert eb["novelty_verified"] is False
            assert eb["outcome_disposition"] == "inconclusive_underpowered"
            assert len(eb["tier_b_triggers"]) == 1
            assert eb["tier_b_triggers"][0]["confirmed"] is False

            r_html = client.get(f"/api/runs/{run_id}/human-dossier?lang=en&format=html")
            assert r_html.status_code == 200, r_html.text
            assert 'data-testid="epistemic-breakdown-bar"' in r_html.text
            assert 'data-testid="novelty-unverified-badge"' in r_html.text
            assert 'data-testid="outcome-disposition-badge"' in r_html.text
            assert "inconclusive_underpowered" in r_html.text
            assert 'data-testid="tier-b-trigger-badge" data-confirmed="false"' in r_html.text

            r_md = client.get(f"/api/runs/{run_id}/human-dossier?lang=en&format=markdown")
            assert r_md.status_code == 200, r_md.text
            assert "[UNVERIFIED_EXTERNAL_FEEDBACK]" in r_md.text
            assert "inconclusive_underpowered" in r_md.text
            assert "UNVERIFIED_EXHAUSTION" in r_md.text

        assert db_path.read_bytes() == db_bytes_before
        assert (db_path.stat().st_size, db_path.stat().st_mtime_ns) == db_stat_before
        assert not db_path.with_name(db_path.name + "-wal").exists()
        assert not db_path.with_name(db_path.name + "-shm").exists()
        assert list(deliveries.iterdir()) == []
    finally:
        os.chmod(ws_dir, 0o755)
        os.chmod(db_path, 0o644)
        os.chmod(deliveries, 0o755)


def test_default_translation_profile_autodl_disables_reasoning_and_forwards_param(monkeypatch):
    import io
    from edara.framework.ui import human_dossier as hd

    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("AUTODL_API_KEY", "test-autodl-token")

    profile = hd.default_translation_profile()
    assert profile is not None
    assert profile["model"] == "GLM-5.3-flash"
    assert profile["parameters"]["reasoning_effort"] == "none"
    assert profile["parameters"]["thinking"] == {"type": "disabled"}

    captured = {}

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=120):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResp(json.dumps({"choices": [{"message": {"content": "{\"translations\": {\"b1\": \"ok\"}}"}}]}).encode("utf-8"))

    monkeypatch.setattr(hd.urllib.request, "urlopen", _fake_urlopen)
    out = hd._call_openai_json(profile, system_prompt="sys", user_payload={"blocks": []})
    assert out == {"translations": {"b1": "ok"}}
    assert captured["body"]["reasoning_effort"] == "none"
    assert captured["body"]["thinking"] == {"type": "disabled"}


def test_translation_endpoint_falls_back_across_candidates_and_surfaces_http_error(tmp_path, monkeypatch):
    import io
    import urllib.error
    from fastapi.testclient import TestClient
    from edara.framework.ui import human_dossier as hd_mod
    from edara.framework.ui.server import create_app
    from tests.framework.test_ui_server import _workspace

    ws_dir = _workspace(tmp_path)
    data_root = tmp_path / "wb_data"
    data_root.mkdir()

    # Verify _call_openai_json surfaces HTTPError response body clearly
    def _fail_http(req, timeout=120):
        raise urllib.error.HTTPError(
            req.full_url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error":{"code":"Arrearage","message":"account overdue"}}'),
        )

    monkeypatch.setattr(hd_mod.urllib.request, "urlopen", _fail_http)
    with pytest.raises(RuntimeError, match="Arrearage"):
        hd_mod._call_openai_json(
            {"model": "m1", "base_url": "http://bad", "api_key": "k"},
            system_prompt="s",
            user_payload={"blocks": []},
        )

    # Verify /human-dossier/translate falls back to the second candidate when the first fails
    cands = [
        {"model": "broken-primary", "base_url": "http://bad", "credential_env": "", "api_key": "k1"},
        {"model": "healthy-fallback", "base_url": "http://good", "credential_env": "", "api_key": "k2"},
    ]
    monkeypatch.setattr(hd_mod, "default_translation_profiles", lambda: list(cands))
    monkeypatch.setattr(hd_mod, "default_translation_profile", lambda: cands[0])
    seen_models: list[str] = []

    def _call_with_fallback(profile, *, system_prompt, user_payload, timeout=120):
        seen_models.append(profile["model"])
        if profile["model"] == "broken-primary":
            raise RuntimeError("HTTP 400 Bad Request: Arrearage")
        return {
            "translations": {
                item["block_id"]: "回退翻译：" + item["en_text"]
                for item in (user_payload.get("blocks") or user_payload.get("repair_blocks") or [])
            }
        }

    monkeypatch.setattr(hd_mod, "_call_openai_json", _call_with_fallback)
    app = create_app([ws_dir], data_root=data_root)
    with TestClient(app) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        resp = client.post(f"/api/runs/{run_id}/human-dossier/translate")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["translation"]["available"] is True
        assert body["translation"]["model"] == "healthy-fallback"
        assert "broken-primary" in seen_models and "healthy-fallback" in seen_models





