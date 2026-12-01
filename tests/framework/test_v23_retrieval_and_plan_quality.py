"""Tests for v2.3 B1-B3 quality improvements: retrieval filter, PDF guard, Core arm cap, pilot calibration."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.pdf_guard import (
    DEFAULT_SCOUT_PDF_MAX_BYTES,
    DEFAULT_SCOUT_PDF_MAX_PAGES,
    count_pdf_pages,
    estimate_pdf_pages_pure_python,
    screen_pdf_limits,
)
from edara.framework.policy.unified_evidence import (
    arun_batch_abstract_relevance_screen,
    arun_breadth_search,
)
from edara.framework.research.preflight import audit_tiered_budget
from edara.framework.scout.rerank import filter_by_lexical_floor, hybrid_rerank


def _make_minimal_pdf(num_pages: int) -> bytes:
    header = b"%PDF-1.4\n"
    pages_obj = f"1 0 obj\n<< /Type /Pages /Count {num_pages} /Kids [] >>\nendobj\n".encode("ascii")
    leaf_objs = b"".join(
        f"{i + 2} 0 obj\n<< /Type /Page /Parent 1 0 R >>\nendobj\n".encode("ascii")
        for i in range(num_pages)
    )
    return header + pages_obj + leaf_objs + b"%%EOF\n"


def test_lexical_floor_filters_off_topic_acronym_collision():
    query = "conformal prediction under temporal distribution shift for uncertainty calibration"
    works = [
        {
            "hit_id": "h-good-1",
            "title": "Adaptive Conformal Prediction Under Temporal Distribution Shift",
            "abstract": "We study uncertainty calibration via online conformal prediction under shift.",
            "year": 2025,
        },
        {
            "hit_id": "h-good-2",
            "title": "Weighted Split Conformal Calibration for Non-Stationary Time Series",
            "abstract": "Provides finite-sample coverage guarantees under distribution shift.",
            "year": 2024,
        },
        {
            "hit_id": "h-offtopic",
            "title": "Thermal Conductivity of Ceramic Composites in Aerospace Turbines",
            "abstract": "Experimental metallurgy measurements for high-temperature turbine blades.",
            "year": 2025,
        },
    ]
    ranked = hybrid_rerank(query, works)
    kept, excluded = filter_by_lexical_floor(ranked, query, min_overlap=1, min_keep=2)
    kept_ids = {item["hit_id"] for item in kept}
    excluded_ids = {item["hit_id"] for item in excluded}
    assert kept_ids == {"h-good-1", "h-good-2"}
    assert "h-offtopic" in excluded_ids
    for item in kept:
        assert item["_lexical_overlap"] >= 2
        assert item["_bm25_raw"] > 0.0


def test_batch_abstract_relevance_screen_drops_low_scores_and_preserves_order():
    class StubRelevanceClient:
        def __init__(self):
            self.calls = 0

        async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict[str, Any]:
            self.calls += 1
            assert kind == "scout_abstract_relevance"
            return {
                "scores": [
                    {"idx": 0, "score": 1, "reason": "wrong domain"},
                    {"idx": 1, "score": 5, "reason": "exact match"},
                    {"idx": 2, "score": 3, "reason": "strong baseline"},
                    {"idx": 3, "score": 2, "reason": "tangential"},
                ]
            }

    candidates = [
        {"hit_id": "h0", "title": "Off-topic survey", "abstract": "Unrelated.", "_rerank_score": 0.9},
        {"hit_id": "h1", "title": "Core method", "abstract": "Directly solves target.", "_rerank_score": 0.8},
        {"hit_id": "h2", "title": "Direct baseline", "abstract": "Comparable benchmark.", "_rerank_score": 0.7},
        {"hit_id": "h3", "title": "Tangential work", "abstract": "Loose background.", "_rerank_score": 0.6},
    ]
    client = StubRelevanceClient()
    kept, excluded, calls = asyncio.run(
        arun_batch_abstract_relevance_screen(
            "test-time scaling verifier calibration",
            ["How does verifier miscalibration affect search?"],
            candidates,
            relevance_client=client,
            min_score=3,
            min_keep=2,
        )
    )
    assert calls == 1 and client.calls == 1
    assert [c["hit_id"] for c in kept] == ["h1", "h2"]
    assert {e["hit_id"] for e in excluded} == {"h0", "h3"}


def test_breadth_search_relevance_screen_and_no_offtopic_backfill():
    class StubSearchClient:
        def search(self, query: str, *, max_results: int = 10):
            return [
                {
                    "hit_id": "h-rel-1",
                    "external_id": "2501.00001",
                    "source": "arxiv",
                    "title": "Verifier Calibration for Test-Time Compute Scaling",
                    "abstract": "Studies verifier score calibration and test-time compute allocation.",
                    "year": 2025,
                    "url": "https://arxiv.org/pdf/2501.00001.pdf",
                },
                {
                    "hit_id": "h-rel-2",
                    "external_id": "2501.00002",
                    "source": "arxiv",
                    "title": "Optimal Sampling vs Revision Under Test-Time Compute Budgets",
                    "abstract": "Analyzes budget-optimal test-time compute allocation.",
                    "year": 2025,
                    "url": "https://arxiv.org/pdf/2501.00002.pdf",
                },
                {
                    "hit_id": "h-off-1",
                    "external_id": "2501.00003",
                    "source": "arxiv",
                    "title": "Agricultural Soil Moisture Sensing With Radar",
                    "abstract": "Remote sensing of irrigation patterns in arid regions.",
                    "year": 2025,
                    "url": "https://arxiv.org/pdf/2501.00003.pdf",
                },
            ]

    class StubRelClient:
        async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str):
            return {
                "scores": [
                    {"idx": 0, "score": 5, "reason": "core"},
                    {"idx": 1, "score": 4, "reason": "core"},
                ]
            }

    class StubAdmissionRunner:
        triage_calls = 0
        extractor_calls = 0

        async def arun(self, hit_id: str, **kwargs):
            return {"status": "admitted", "paper_id": f"p-{hit_id}", "evidence_ids": [f"ev-{hit_id}"]}

    res = asyncio.run(
        arun_breadth_search(
            None,
            {"topic": "Test-time compute scaling with calibrated verifier allocation"},
            min_papers=2,
            max_papers=3,
            search_client=StubSearchClient(),
            admission_runner=StubAdmissionRunner(),
            relevance_client=StubRelClient(),
            relevance_screen=True,
            mode="fake",
        )
    )
    admitted_ids = {p["hit_id"] for p in res["admitted_papers"]}
    assert admitted_ids == {"h-rel-1", "h-rel-2"}
    assert "h-off-1" not in admitted_ids
    assert any(e["hit_id"] == "h-off-1" for e in res["relevance_exclusions"])
    assert res["llm_calls_breakdown"]["relevance_screen"] == 1


def test_pdf_guard_enforces_page_and_byte_limits(tmp_path: Path):
    normal_pdf = tmp_path / "normal.pdf"
    normal_pdf.write_bytes(_make_minimal_pdf(14))
    assert estimate_pdf_pages_pure_python(normal_pdf.read_bytes()) == 14
    assert count_pdf_pages(normal_pdf) == 14
    info = screen_pdf_limits(normal_pdf)
    assert info["pages"] == 14

    huge_pages_pdf = tmp_path / "book.pdf"
    huge_pages_pdf.write_bytes(_make_minimal_pdf(DEFAULT_SCOUT_PDF_MAX_PAGES + 15))
    with pytest.raises(FrameworkError) as exc_pages:
        screen_pdf_limits(huge_pages_pdf)
    assert exc_pages.value.code == "pdf_page_limit_exceeded"

    oversized_bytes_pdf = tmp_path / "big.pdf"
    oversized_bytes_pdf.write_bytes(_make_minimal_pdf(5) + b"0" * 4096)
    with pytest.raises(FrameworkError) as exc_bytes:
        screen_pdf_limits(oversized_bytes_pdf, max_bytes=1024)
    assert exc_bytes.value.code == "pdf_too_large"
    assert DEFAULT_SCOUT_PDF_MAX_BYTES == 25 * 1024 * 1024


def test_audit_tiered_budget_enforces_2_to_4_core_conditions():
    base_payload = {
        "resource_requirements": {"compute": "100 GPU-hours"},
        "execution_tiers": {
            "core_decisive_test": {
                "condition_ids": ["c1", "c2", "c3", "c4"],
                "protocol_node_ids": ["n1"],
                "gpu_hours": 50.0,
                "objective_summary": "Crisp core test",
            },
            "extended_ablations": {
                "condition_ids": ["c5", "c6"],
                "protocol_node_ids": ["n2"],
                "gpu_hours": 30.0,
                "trigger_condition": "Run if core passes",
            },
        },
    }
    assert audit_tiered_budget("experiment_plan", base_payload) == []

    bloated = {
        **base_payload,
        "execution_tiers": {
            **base_payload["execution_tiers"],
            "core_decisive_test": {
                **base_payload["execution_tiers"]["core_decisive_test"],
                "condition_ids": ["c1", "c2", "c3", "c4", "c5"],
            },
        },
    }
    issues = audit_tiered_budget("experiment_plan", bloated)
    assert any(i["kind"] == "core_too_many_conditions" for i in issues)


def test_entailment_halving_uses_distinct_sub_job_ids_and_marks_done():
    import json as _json
    import sqlite3

    from edara.framework.p1a.entailment import EntailmentVerifier

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE jobs (job_id TEXT PRIMARY KEY, paper_id TEXT, kind TEXT, phase TEXT, "
        "status TEXT, payload TEXT, input_sha256 TEXT, attempt INTEGER, created_at TEXT, finished_at TEXT)"
    )
    conn.execute(
        "INSERT INTO jobs VALUES('job-parent','execution','entailment_verify','p1a','running','{}','sha',1,'2026-01-01T00:00:00Z',NULL)"
    )
    conn.commit()

    seen_job_ids: list[str] = []

    class HalvingClient:
        model_family = "qwen"

        async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict[str, Any]:
            seen_job_ids.append(job_id)
            payload = _json.loads(user)
            items = payload["items"]
            if len(items) > 1:
                raise FrameworkError("output_contract_blocked", "batch too large")
            ev_id = items[0]["evidence_id"]
            return {
                "checks": [
                    {
                        "evidence_id": ev_id,
                        "verdict": "entailed",
                        "rationale": "Exact match.",
                        "hedged_claim": None,
                    }
                ]
            }

    items = [
        {"evidence_id": "ev-1", "claim": "c1", "quote": "q1"},
        {"evidence_id": "ev-2", "claim": "c2", "quote": "q2"},
    ]
    res = asyncio.run(
        EntailmentVerifier().averify_batch(
            conn,
            items,
            verifier_client=HalvingClient(),
            extractor_family="deepseek",
            job_id="job-parent",
        )
    )
    assert res["accepted"] == 2
    assert seen_job_ids == ["job-parent", "job-parent:L", "job-parent:R"]
    sub_rows = dict(conn.execute("SELECT job_id, status FROM jobs WHERE job_id LIKE 'job-parent:%'").fetchall())
    assert sub_rows == {"job-parent:L": "done", "job-parent:R": "done"}
    conn.close()


def test_badscientist_gate_avoids_false_positives_on_praising_pass_votes():
    from edara.framework.research.reviews import _vote_concern_acceptance_conflict

    praise_votes = [
        {
            "verdict": "pass",
            "reason": (
                "The gap is grounded in the admitted pre-cutoff literature without claiming newer "
                "unverified sources or inventing external benchmarks."
            ),
        },
        {
            "verdict": "pass",
            "reason": (
                "The quantitative thresholds are pre-registered and allow the hypothesis to be "
                "definitively rejected if not met under the primary evaluation protocol."
            ),
        },
        {
            "verdict": "pass",
            "reason": (
                "Release tag/SHA256 pinning is committed as a Preparation step without presenting "
                "unverified checksums; correctly scheduled for plan_to_execution."
            ),
        },
        {
            "verdict": "pass",
            "reason": (
                "The artifact names the target resource and commits to verifying GPU access in Preparation "
                "without fabricating unverified attestations. This is an external acquisition receipt that "
                "offline prose cannot verify. Per the instruction for prospective design stages, this should be marked pass."
            ),
        },
    ]
    for vote in praise_votes:
        assert _vote_concern_acceptance_conflict(vote) is None, f"False positive on: {vote}"

    real_conflict_votes = [
        {
            "verdict": "pass",
            "reason": "The proposal relies on unverified sources from after the cutoff.",
            "required_changes": ["Replace post-cutoff citations."],
        },
        {
            "verdict": "pass",
            "reason": "The primary baseline requirement is absent; this draft must not pass.",
        },
    ]
    for vote in real_conflict_votes:
        assert _vote_concern_acceptance_conflict(vote) is not None, f"Missed real conflict on: {vote}"


def test_parse_json_object_strips_closed_think_block_and_rejects_unclosed():
    from edara.framework.execution.correction import _clean_json_payload
    from edara.framework.execution.operations import parse_json_object

    with_think = '<think>\nCheck quote entails claim.\n</think>\n{"checks": [{"evidence_id": "e1", "verdict": "entailed"}]}'
    assert parse_json_object(with_think) == {"checks": [{"evidence_id": "e1", "verdict": "entailed"}]}
    assert _clean_json_payload(with_think) == {"checks": [{"evidence_id": "e1", "verdict": "entailed"}]}

    with_think_and_fence = '<THINK>reasoning</THINK>\n```json\n{"ok": true}\n```'
    assert parse_json_object(with_think_and_fence) == {"ok": True}
    assert _clean_json_payload(with_think_and_fence) == {"ok": True}

    unclosed = '<think>\nstill thinking {"ok": true}'
    with pytest.raises(ValueError):
        parse_json_object(unclosed)


def test_tree_pipeline_v2_mandate_excludes_legacy_candidate_comparison_deadlock(tmp_path: Path):
    from edara.framework.p1a.db import Database
    from edara.framework.policy.tree_engine import TreePipelineEngine
    from edara.framework.research import design_oversight
    from edara.framework.research.service import ResearchService

    ws = tmp_path / "tree_v2_ws"
    ws.mkdir()
    db = Database(ws / "research.db")
    from edara.framework.execution.service import RuntimeService

    RuntimeService(db.conn).initialize()
    service = ResearchService(db.conn)
    service.initialize()
    contract = service.register_contract(
        {
            "topic": "Calibrated entropy gating for long-context KV cache eviction",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does entropy gating beat recency eviction at equal memory?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        }
    )
    engine = TreePipelineEngine(
        ws,
        config={
            "mode": "fake",
            "policy_protocol": "tree-pipeline/v2",
            "execution_profile": "linear_fast",
            "authorization_scope": "research_plan",
            "research_tree": {
                "protocol": "tree-pipeline/v2",
                "execution_profile": "linear_fast",
                "completion_target": "plan_delivered",
            },
            "idea_portfolio": {
                "protocol": "candidate-comparison/v2",
                "oversight_protocol": "research-design/v4",
                "supervision_protocol": "bounded-design/v2",
                "initial_candidates": 2,
                "max_candidates": 3,
            },
        },
        mode="fake",
    )
    try:
        mandate = engine._ensure_mandate_for_scope(contract)
        assert "idea_portfolio" not in mandate
        assert design_oversight.enabled(db.conn) is False
    finally:
        engine.db.close()
        db.close()


def test_targeted_novelty_search_uses_concise_title_and_relevance_screen():
    from edara.framework.policy.unified_evidence import arun_targeted_novelty_search

    seen_queries: list[str] = []

    class StubSearch:
        def search(self, query: str, *, max_results: int = 8):
            seen_queries.append(query)
            return [
                {
                    "hit_id": "h-kv-1",
                    "external_id": "2501.10001",
                    "source": "arxiv",
                    "title": "Entropy-Guided KV-Cache Eviction for Long-Context Transformers",
                    "abstract": "Evicts low-entropy KV cache entries under fixed memory budgets.",
                    "year": 2025,
                    "url": "https://arxiv.org/pdf/2501.10001.pdf",
                },
                {
                    "hit_id": "h-causal-off",
                    "external_id": "2501.10002",
                    "source": "arxiv",
                    "title": "Data-Driven Causal Discovery with LLMs on Observational Graphs",
                    "abstract": "Evaluates BFS prompting on causal graph discovery benchmarks.",
                    "year": 2025,
                    "url": "https://arxiv.org/pdf/2501.10002.pdf",
                },
            ]

    class StubRel:
        async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str):
            return {
                "scores": [
                    {"idx": 0, "score": 5, "reason": "direct KV cache competitor"},
                    {"idx": 1, "score": 0, "reason": "unrelated causal discovery"},
                ]
            }

    class StubAdmit:
        triage_calls = 0
        extractor_calls = 0

        async def arun(self, hit_id: str, **kwargs):
            return {"status": "admitted", "paper_id": f"p-{hit_id}", "evidence_ids": [f"ev-{hit_id}"]}

    idea = {
        "title": "Adaptive KV-Cache Eviction via Calibrated Attention-Entropy Gating",
        "mechanism": "Computes layerwise attention entropy to allocate cache budgets.",
        "prediction": "Under fixed budget: decoder-only causal LLMs with same tokenizer improve recall.",
    }
    res = asyncio.run(
        arun_targeted_novelty_search(
            None,
            idea,
            max_papers=2,
            search_client=StubSearch(),
            admission_runner=StubAdmit(),
            relevance_client=StubRel(),
            relevance_screen=True,
            mode="fake",
        )
    )
    assert seen_queries and all("causal" not in q.lower() for q in seen_queries)
    assert [p["hit_id"] for p in res["admitted_papers"]] == ["h-kv-1"]
    assert any(e["hit_id"] == "h-causal-off" for e in res["relevance_exclusions"])


def test_output_catalog_defines_scout_abstract_relevance_contract():
    from edara.framework.execution.output_catalog import contract_for_call

    contract = contract_for_call("scout_abstract_relevance", '{"topic":"x","candidates":[]}')
    assert contract.role == "scout_abstract_relevance"
    assert "scores" in contract.output_schema.get("properties", {})
    assert contract.output_schema["properties"]["scores"]["type"] == "array"


def test_dedupe_works_merges_cross_source_doi_arxiv_and_title_aliases():
    """OpenAlex DOI hit + arXiv hit for the same paper must merge before concurrent admission."""
    from edara.framework.policy.unified_evidence import _dedupe_works

    works = [
        {
            "source": "openalex",
            "external_id": "https://openalex.org/W7212086935",
            "doi": "10.18653/2026.emnlp-main.685",
            "title": "ObGynLongBench: Revealing the Evidence-to-EHR Gap in Longitudinal EHR Decision-Making",
            "url": "https://arxiv.org/abs/2609.07601",
            "abstract": "",
        },
        {
            "source": "arxiv",
            "external_id": "2609.07601v1",
            "title": "ObGynLongBench: Revealing the Evidence-to-EHR Gap in Longitudinal EHR Decision-Making",
            "url": "http://arxiv.org/abs/2609.07601v1",
            "abstract": "Full abstract from arXiv.",
        },
        {
            "source": "semantic_scholar",
            "external_id": "s2-999",
            "title": "ObGynLongBench: Revealing the Evidence-to-EHR Gap in Longitudinal EHR Decision-Making!",
            "url": "https://semanticscholar.org/paper/999",
            "citation_count": 42,
        },
        {
            "source": "arxiv",
            "external_id": "2601.11111v1",
            "title": "Distinct Unrelated Paper on Medical Retrieval Calibration",
            "url": "https://arxiv.org/abs/2601.11111",
        },
    ]
    merged = _dedupe_works(works)
    assert len(merged) == 2
    assert merged[0]["abstract"] == "Full abstract from arXiv."
    assert merged[0]["citation_count"] == 42
    assert merged[0]["is_open_pdf_candidate"] is True
    assert merged[1]["external_id"] == "2601.11111v1"
