"""Unit tests for the zero-drift canonical human dossier compiler, alignment verifier, and exporters."""
from __future__ import annotations

import json

from edara.framework.p1a.db import now
from edara.framework.research.models import ExecutionContext, VersionRequest
from edara.framework.ui.human_dossier import (
    DOSSIER_SCHEMA,
    assemble_canonical_dossier,
    dossier_cache_path,
    render_dossier_html,
    render_dossier_markdown,
    translate_dossier_blocks,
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

    from edara.framework.policy.science import PolicyScienceService

    ctx = ExecutionContext(source="test", actor="author")
    tc_ver = contract["version_id"]
    science = PolicyScienceService(db.conn)
    science.initialize()
    base_mandate = science.ensure_mandate(tc_ver)
    with db.transaction():
        mandate = science._save_mandate(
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
