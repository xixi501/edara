"""Phase 2 M2.1 Worker A4 tests: hybrid_rerank, Top-3 section triage, EntailmentVerifier & unified-evidence/v1."""
from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.agents import Atomizer, _quote_span, verify_evidence_entailment
from edara.framework.p1a.client import FakeModelClient, LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.p1a.entailment import (
    ENTAILMENT_STATES,
    EntailmentBatchOutput,
    EntailmentCheck,
    EntailmentVerifier,
)
from edara.framework.p1a.ingest import ingest_paper, triage_sections
from edara.framework.scout.models import WorkItem
from edara.framework.scout.sources import ArxivSearchClient
from edara.framework.policy import research_scope
from edara.framework.scout.query import atom_binding, limits, make_target
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.unified_evidence import (
    PROTOCOL as UNIFIED_EVIDENCE_PROTOCOL,
    compute_evidence_bundle_sha256,
    run_breadth_search,
    run_targeted_novelty_search,
)
from edara.framework.providers import live as providers_live
from edara.framework.scout.admission import AdmissionRunner
from edara.framework.scout.boundary import VERSION as BOUNDARY_VERSION, identity_hashes
from edara.framework.scout.rerank import hybrid_rerank
from edara.framework.scout.sources import (
    AsyncMultiSearchClient,
    CrossrefClient,
    OpenAlexClient,
    SemanticScholarClient,
)
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile


def test_hybrid_rerank_combines_bm25_semantic_and_metadata_deterministically():
    works = [
        {
            "hit_id": "w-old-closed",
            "title": "Sparse Attention Approximation in Transformers",
            "abstract": "We study sparse attention blocks for sequence modeling.",
            "year": 2018,
            "citation_count": 5,
            "url": "https://closed.example.org/paywall",
            "is_open_pdf_candidate": False,
        },
        {
            "hit_id": "w-recent-open-cited",
            "title": "Sparse Attention Approximation in Long Context Transformers",
            "abstract": "Sparse attention with dynamic block routing reduces quadratic memory.",
            "year": 2025,
            "cited_by_count": 320,
            "url": "https://arxiv.org/abs/2502.01234",
            "source": "arxiv",
        },
        {
            "hit_id": "w-unrelated",
            "title": "Soil Nitrogen Retention in Boreal Forests",
            "abstract": "Field measurements across seasonal permafrost gradients.",
            "year": 2026,
            "citation_count": 900,
            "url": "https://arxiv.org/abs/2601.00001",
            "source": "arxiv",
        },
    ]
    snapshot = deepcopy(works)
    ranked_a = hybrid_rerank("sparse attention block routing transformers", works)
    ranked_b = hybrid_rerank("sparse attention block routing transformers", works)

    # Non-mutating & deterministic
    assert works == snapshot
    assert ranked_a == ranked_b
    assert [item["hit_id"] for item in ranked_a] == [
        "w-recent-open-cited",
        "w-old-closed",
        "w-unrelated",
    ]
    assert all("_rerank_score" in item for item in ranked_a)
    assert ranked_a[0]["_rerank_score"] > ranked_a[1]["_rerank_score"] > ranked_a[2]["_rerank_score"]

    # Custom embed_fn overrides semantic component cleanly
    def fake_embed(texts):
        out = []
        for t in texts:
            low = t.lower()
            out.append([1.0 if "boreal" in low or "permafrost" in low else 0.0, 1.0 if "sparse" in low else 0.0])
        return out

    custom_ranked = hybrid_rerank(
        "boreal permafrost",
        works,
        bm25_weight=0.1,
        embed_weight=0.8,
        meta_weight=0.1,
        embed_fn=fake_embed,
    )
    assert custom_ranked[0]["hit_id"] == "w-unrelated"


def test_hybrid_rerank_handles_sections_missing_metadata():
    sections = [
        {"section_id": "s1", "title": "Introduction", "text": "General motivation for deep neural networks."},
        {"section_id": "s2", "title": "Ablation Study", "text": "Quantization bit-width sensitivity and calibration threshold ablation."},
        {"section_id": "s3", "title": "Ethics Statement", "text": "No human subjects were involved in this benchmark."},
    ]
    ranked = hybrid_rerank("calibration threshold sensitivity quantization", sections)
    assert ranked[0]["section_id"] == "s2"
    assert ranked[0]["_rerank_score"] > ranked[1]["_rerank_score"]


def test_top3_dynamic_section_triage_removes_max_sections_2_truncation(tmp_path):
    # 1. research_scope.atom_limits must default max_sections to 3 (not 2)
    limits_dict = research_scope.atom_limits(research_scope.focused())
    assert limits_dict["max_sections"] == 3

    # 2. ingest_paper with query dynamically picks Top-3 relevant sections out of 7
    paper_path = tmp_path / "multi_section.md"
    paper_path.write_text(
        "# Multi-Section Study\n\n"
        "## Abstract\nWe study general optimization landscapes.\n\n"
        "## Related Work\nEarlier work studied SGD momentum.\n\n"
        "## Calibration Protocol\nTemperature scaling and ECE calibration under covariate shift reduce overconfidence.\n\n"
        "## Background\nNotation and preliminaries for convex optimization.\n\n"
        "## Shift Ablation\nUnder severe covariate shift, temperature scaling calibration preserves reliability.\n\n"
        "## Hyperparameter Sensitivity\nCalibration temperature sensitivity across shift magnitudes shows stable ECE bounds.\n\n"
        "## Broader Impact\nSocietal considerations of deployed classifiers.\n",
        encoding="utf-8",
    )
    db = Database(tmp_path / "research.db")
    try:
        ingested = ingest_paper(
            db,
            tmp_path,
            paper_path,
            title="Multi-Section Study",
            query="calibration temperature scaling under covariate shift ECE",
        )
        rows = db.fetchall(
            "SELECT title, selected FROM sections WHERE paper_id=? ORDER BY ordinal",
            (ingested.info.paper_id,),
        )
        selected_titles = {r["title"] for r in rows if r["selected"] == 1}
        assert len(selected_titles) == 3
        assert selected_titles == {"Calibration Protocol", "Shift Ablation", "Hyperparameter Sensitivity"}
    finally:
        db.close()

    # 3. Direct triage_sections helper returns Top 3 by default
    triaged = triage_sections(
        [
            ("Intro", "Overview of vision models."),
            ("Pruning Kernel", "Structured N:M sparsity pruning kernel accelerates inference."),
            ("Hardware Schedule", "Sparsity kernel tiling reduces SRAM bank conflicts."),
            ("Quantization Coupling", "Coupling N:M pruning with INT8 quantization preserves accuracy."),
            ("Appendix", "Hyperparameter table."),
        ],
        "structured sparsity pruning kernel INT8 quantization",
    )
    assert len(triaged) == 3
    assert {item["title"] for item in triaged} == {
        "Pruning Kernel",
        "Hardware Schedule",
        "Quantization Coupling",
    }


def test_admission_runner_select_target_sections_uses_top3_hybrid_rerank(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",
                ("p-src", "Source", "fixture", "sha-src", "fixture", "fake", "parsed", stamp),
            )
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) "
                "VALUES(?,?,?,?,?,?,1,1,?)",
                (
                    "p-src-1",
                    "p-src",
                    1,
                    "Source",
                    "A verifiable quote about threshold collapse.",
                    hashlib.sha256(b"A verifiable quote about threshold collapse.").hexdigest(),
                    stamp,
                ),
            )
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "e-src",
                    "p-src",
                    "p-src-1",
                    "atom",
                    "Threshold collapse occurs under high learning rates.",
                    json.dumps({"mechanism": "threshold collapse", "conditions": ["high lr"], "metric": "loss"}),
                    "A verifiable quote about threshold collapse.",
                    0,
                    len("A verifiable quote about threshold collapse."),
                    "admitted",
                    "accepted_with_limits",
                    stamp,
                ),
            )
            conn.execute(
                "INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",
                ("p-tgt", "Target", "fixture", "sha-tgt", "fixture", "fake", "parsed", stamp),
            )
            secs = [
                ("p-tgt-1", 1, "Unrelated Intro", "General motivation on NLP benchmarks."),
                ("p-tgt-2", 2, "Collapse Mechanism", "High learning rates trigger threshold collapse in deep nets."),
                ("p-tgt-3", 3, "Learning Rate Sweep", "Threshold collapse boundary measured across learning rate schedules."),
                ("p-tgt-4", 4, "Loss Landscape", "Loss sharpness and threshold collapse under high lr."),
                ("p-tgt-5", 5, "Dataset Licensing", "Creative Commons licensing terms."),
            ]
            for sid, ordinal, title, text in secs:
                conn.execute(
                    "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) "
                    "VALUES(?,?,?,?,?,?,1,0,?)",
                    (sid, "p-tgt", ordinal, title, text, hashlib.sha256(text.encode()).hexdigest(), stamp),
                )
        target = make_target(
            atom_binding(db.conn, "e-src"),
            "support",
            "Test threshold collapse",
            research_scope.atom_limits(research_scope.focused()),
        )
        assert target["limits"]["max_sections"] == 3
        runner = AdmissionRunner(tmp_path)
        try:
            triaged = runner.triage_sections("p-tgt", "threshold collapse high learning rates")
            assert len(triaged) == 3
            assert {item["section_id"] for item in triaged} == {"p-tgt-2", "p-tgt-3", "p-tgt-4"}
            with execution_scope(db, kind="triage-test", budget_microusd=0):
                job = start_job(db, kind="triage-parent", phase="fixture", payload={})
                with job_scope(db, job):
                    selected_ids = runner._select_target_sections("p-tgt", target, FakeModelClient(db))
            assert len(selected_ids) == 3
            assert set(selected_ids) == {"p-tgt-2", "p-tgt-3", "p-tgt-4"}
        finally:
            runner.close()
    finally:
        db.close()


def test_quote_span_invariant_preserved():
    text = "Alpha method achieves 92% accuracy. Beta baseline achieves 80%. Alpha method achieves 92% accuracy."
    assert _quote_span(text, "Beta baseline achieves 80%.") == (36, 63)
    assert text[36:63] == "Beta baseline achieves 80%."
    assert _quote_span(text, "Alpha method achieves 92% accuracy.") is None  # duplicate -> ambiguous
    assert _quote_span(text, "Gamma method achieves 95%.") is None  # absent
    assert _quote_span(text, "") is None


def test_entailment_verifier_all_four_states_and_cross_family_enforcement(tmp_path, monkeypatch):
    assert ENTAILMENT_STATES == ("entailed", "hedged_overclaim", "contradicts_quote", "unsupported")
    db = Database(tmp_path / "research.db")
    try:
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",
                ("p1", "Test Paper", "fixture", "sha1", "fixture", "fake", "parsed", stamp),
            )
            sec_text = "On Dataset X, method M improves F1 by 4.2 points in indoor scenes."
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) "
                "VALUES(?,?,?,?,?,?,1,1,?)",
                ("s1", "p1", 1, "Results", sec_text, hashlib.sha256(sec_text.encode()).hexdigest(), stamp),
            )
            for idx, claim in enumerate(
                [
                    "Method M improves F1 by 4.2 points on Dataset X in indoor scenes.",
                    "Method M improves F1 across all outdoor and indoor benchmarks.",
                    "Method M degrades F1 by 10 points on Dataset X.",
                    "Method M halves GPU memory usage.",
                ],
                1,
            ):
                conn.execute(
                    "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"ev-{idx}",
                        "p1",
                        "s1",
                        "statement",
                        claim,
                        "{}",
                        sec_text,
                        0,
                        len(sec_text),
                        "admitted",
                        "not_reviewed",
                        stamp,
                    ),
                )

        items = [f"ev-{i}" for i in range(1, 5)]
        verifier = EntailmentVerifier()

        class MockClient:
            def __init__(self, family: str, mode: str = "fake"):
                self.model_family = family
                self.mode = mode
                self.profile = type("P", (), {"model_family": family})() if family else None

            def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
                parsed = json.loads(user)
                assert all(it["claim"] and it["quote"] and it["paper_title"] == "Test Paper" for it in parsed["items"])
                return {
                    "checks": [
                        {"evidence_id": "ev-1", "verdict": "entailed", "rationale": "Exact match to quote."},
                        {
                            "evidence_id": "ev-2",
                            "verdict": "hedged_overclaim",
                            "rationale": "Quote only supports indoor scenes on Dataset X.",
                            "hedged_claim": "Method M improves F1 by 4.2 points on Dataset X in indoor scenes.",
                        },
                        {
                            "evidence_id": "ev-3",
                            "verdict": "contradicts_quote",
                            "rationale": "Quote reports +4.2 F1 improvement, not degradation.",
                        },
                        {
                            "evidence_id": "ev-4",
                            "verdict": "unsupported",
                            "rationale": "Quote contains no memory measurements.",
                        },
                    ]
                }

        # 1. Same-family must raise review_independence
        with pytest.raises(FrameworkError) as same_err:
            verifier.verify_batch(
                db.conn,
                items,
                verifier_client=MockClient("openai"),
                extractor_family="OpenAI",
            )
        assert same_err.value.code == "review_independence"

        # 2. Live mode with empty family must raise review_independence
        with pytest.raises(FrameworkError) as empty_live_err:
            verifier.verify_batch(
                db.conn,
                items,
                verifier_client=MockClient("anthropic", mode="live"),
                extractor_family="",
            )
        assert empty_live_err.value.code == "review_independence"

        with pytest.raises(FrameworkError) as empty_verifier_live_err:
            verifier.verify_batch(
                db.conn,
                items,
                verifier_client=MockClient("", mode="live"),
                extractor_family="openai",
            )
        assert empty_verifier_live_err.value.code == "review_independence"

        # 3. Cross-family succeeds and updates DB deterministically
        result = verifier.verify_batch(
            db.conn,
            items,
            verifier_client=MockClient("anthropic"),
            extractor_family="openai",
        )
        assert result["accepted"] == 1
        assert result["accepted_with_limits"] == 1
        assert result["rejected"] == 2

        rows = {
            r["evidence_id"]: dict(r)
            for r in db.fetchall("SELECT evidence_id, status, review_status FROM evidence ORDER BY evidence_id")
        }
        assert rows["ev-1"] == {"evidence_id": "ev-1", "status": "admitted", "review_status": "accepted"}
        assert rows["ev-2"] == {"evidence_id": "ev-2", "status": "admitted", "review_status": "accepted_with_limits"}
        assert rows["ev-3"] == {"evidence_id": "ev-3", "status": "rejected", "review_status": "rejected"}
        assert rows["ev-4"] == {"evidence_id": "ev-4", "status": "rejected", "review_status": "rejected"}

        ev2_ev = db.fetchone(
            "SELECT payload FROM events WHERE kind='entailment_verified' AND reference='ev-2' ORDER BY rowid DESC LIMIT 1"
        )
        assert ev2_ev is not None
        ev2_review = json.loads(ev2_ev["payload"])
        assert ev2_review["review_status"] == "accepted_with_limits"
        assert "hedged_claim" in ev2_review and ev2_review["hedged_claim"]

        # 4. LiveModelClient path with OutputContract & verify_evidence_entailment hook in p1a/agents.py
        profile = _profile().model_copy(update={"model_family": "anthropic"})
        monkeypatch.setenv(profile.credential_env, "offline-entailment-key")

        async def mock_send(prepared, cfg):
            content = json.dumps(
                {
                    "checks": [
                        {"evidence_id": "ev-1", "verdict": "entailed", "rationale": "Verified by live mock."},
                        {
                            "evidence_id": "ev-2",
                            "verdict": "hedged_overclaim",
                            "rationale": "Scope limited to indoor Dataset X.",
                            "hedged_claim": "Indoor Dataset X F1 improves by 4.2.",
                        },
                    ]
                }
            )
            return _raw(prepared, content=content, model=cfg.model)

        monkeypatch.setattr(providers_live, "send_raw", mock_send)
        live_client = LiveModelClient(db, profile, budget_microusd=100_000, phase="p1a")
        with execution_scope(db, kind="entailment-live", config={"mode": "live"}, budget_microusd=100_000):
            job = start_job(db, kind="entailment_verify", phase="p1a", payload={"paper_id": "p1"})
            with job_scope(db, job):
                hook_res = verify_evidence_entailment(
                    db,
                    "p1",
                    verifier_client=live_client,
                    extractor_family="openai",
                    job_id=job,
                )
        assert hook_res["accepted"] == 1
        assert hook_res["accepted_with_limits"] == 1
    finally:
        db.close()


def test_unified_evidence_breadth_and_targeted_novelty_search(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        from edara.framework.scout.db import ensure_schema as ensure_scout_schema

        ensure_scout_schema(db)

        # Create 6 valid synthetic papers + 1 future-dated leak + 1 forbidden-identity leak
        paper_files = {}
        for i in range(1, 7):
            p = tmp_path / f"paper_{i}.md"
            p.write_text(
                f"# Paper {i}\n\n"
                f"## Abstract\nAdaptive KV cache eviction policy number {i} improves memory efficiency.\n\n"
                f"## Method\nPolicy {i} scores attention heads using rolling entropy windows.\n\n"
                f"## Experiments\nOn LongBench, Policy {i} achieves 94.{i}% retention at 20% KV budget.\n",
                encoding="utf-8",
            )
            paper_files[i] = str(p)

        arxiv_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query</title>
  <entry>
    <id>https://arxiv.org/abs/2501.10001v1</id>
    <title>Adaptive KV Cache Eviction via Rolling Entropy</title>
    <summary>Adaptive KV cache eviction policy with rolling entropy windows.</summary>
    <published>2025-01-10T00:00:00Z</published>
    <author><name>A. Author</name></author>
  </entry>
  <entry>
    <id>https://arxiv.org/abs/2501.10002v1</id>
    <title>Head-Wise KV Compression for Long Contexts</title>
    <summary>Adaptive KV cache eviction using head entropy and token salience.</summary>
    <published>2025-01-12T00:00:00Z</published>
    <author><name>B. Author</name></author>
  </entry>
  <entry>
    <id>https://arxiv.org/abs/2705.99999v1</id>
    <title>Future Post-Cutoff KV Cache Leak</title>
    <summary>Adaptive KV cache eviction from the future.</summary>
    <published>2027-05-01T00:00:00Z</published>
    <author><name>Future Author</name></author>
  </entry>
</feed>"""
        s2_json = json.dumps(
            {
                "data": [
                    {
                        "paperId": "s2-10003",
                        "title": "Forbidden Baseline Paper",
                        "authors": [{"name": "C. Author"}],
                        "year": 2024,
                        "url": "https://www.semanticscholar.org/paper/s2-10003",
                        "abstract": "Forbidden paper that must be blocked by boundary.",
                        "externalIds": {"DOI": "10.1000/forbidden"},
                    },
                    {
                        "paperId": "s2-10004",
                        "title": "Dynamic KV Budget Allocation in Attention",
                        "authors": [{"name": "D. Author"}],
                        "year": 2025,
                        "url": "https://www.semanticscholar.org/paper/s2-10004",
                        "abstract": "Adaptive KV cache eviction across transformer layers.",
                        "externalIds": {},
                    },
                ]
            }
        ).encode("utf-8")
        oa_json = json.dumps(
            {
                "results": [
                    {
                        "id": "https://openalex.org/W10005",
                        "title": "Entropy-Guided KV Eviction for LLMs",
                        "authorships": [],
                        "publication_year": 2025,
                        "abstract_inverted_index": {"Adaptive": [0], "KV": [1], "cache": [2], "eviction": [3]},
                    }
                ]
            }
        ).encode("utf-8")
        cr_json = json.dumps(
            {
                "status": "ok",
                "message": {
                    "items": [
                        {
                            "DOI": "10.1000/kv-6",
                            "title": ["Token Salience KV Cache Eviction"],
                            "URL": "https://doi.org/10.1000/kv-6",
                            "issued": {"date-parts": [[2025]]},
                        }
                    ]
                },
            }
        ).encode("utf-8")

        def mock_transport(payload_bytes: bytes):
            return httpx.MockTransport(lambda req: httpx.Response(200, content=payload_bytes, request=req))

        multi = AsyncMultiSearchClient(
            [
                ArxivSearchClient(transport=mock_transport(arxiv_xml), min_interval_seconds=0),
                SemanticScholarClient(transport=mock_transport(s2_json), min_interval_seconds=0),
                OpenAlexClient(transport=mock_transport(oa_json), min_interval_seconds=0),
                CrossrefClient(transport=mock_transport(cr_json), min_interval_seconds=0),
            ]
        )

        boundary = {
            "protocol": BOUNDARY_VERSION,
            "cutoff_date": "2026-01-01",
            "forbidden_identity_hashes": identity_hashes({"title": "Forbidden Baseline Paper", "doi": "10.1000/forbidden"}),
            "seed_document_sha256s": ["0" * 64],
        }

        title_to_doc = {
            "Adaptive KV Cache Eviction via Rolling Entropy": paper_files[1],
            "Head-Wise KV Compression for Long Contexts": paper_files[2],
            "Dynamic KV Budget Allocation in Attention": paper_files[3],
            "Entropy-Guided KV Eviction for LLMs": paper_files[4],
            "Token Salience KV Cache Eviction": paper_files[5],
        }

        class MockAdmissionRunner:
            def __init__(self, doc_map):
                self.doc_map = doc_map
                self.admitted_calls = []

            async def arun(self, work, *, max_sections=3, triage_query=""):
                assert max_sections == 3
                self.admitted_calls.append(work["title"])
                doc_path = Path(self.doc_map[work["title"]])
                ingested = ingest_paper(
                    db,
                    tmp_path,
                    doc_path,
                    title=work["title"],
                    max_sections=max_sections,
                    query=triage_query,
                )
                sec = ingested.sections[0]
                ev_id = "ev-" + hashlib.sha256(work["title"].encode()).hexdigest()[:12]
                quote = sec.text.splitlines()[0]
                with db.transaction() as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            ev_id,
                            ingested.info.paper_id,
                            sec.section_id,
                            "atom",
                            f"Claim from {work['title']}",
                            "{}",
                            quote,
                            0,
                            len(quote),
                            "admitted",
                            "not_reviewed",
                            now(),
                        ),
                    )
                return {"status": "admitted", "paper_id": ingested.info.paper_id, "evidence_ids": [ev_id]}

        class MockEntailmentClient:
            profile = type("P", (), {"model_family": "anthropic"})()

            def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
                items = json.loads(user)["items"]
                return {
                    "checks": [
                        {
                            "evidence_id": item["evidence_id"],
                            "verdict": "entailed",
                            "rationale": "Quote supports the extracted claim.",
                        }
                        for item in items
                    ]
                }

        admission_mock = MockAdmissionRunner(title_to_doc)
        topic_contract = {"version_id": "tc-v1", "topic": "adaptive KV cache eviction rolling entropy"}

        breadth = run_breadth_search(
            db.conn,
            topic_contract,
            min_papers=4,
            max_papers=6,
            search_client=multi,
            admission_runner=admission_mock,
            verifier_client=MockEntailmentClient(),
            extractor_family="openai",
            boundary=boundary,
            queries=["adaptive KV cache eviction"],
        )

        assert breadth["protocol"] == UNIFIED_EVIDENCE_PROTOCOL == "unified-evidence/v1"
        assert breadth["audit_loops"] == 0
        assert breadth["min_papers_satisfied"] is True
        assert 4 <= len(breadth["admitted_papers"]) <= 6
        assert len(breadth["boundary_exclusions"]) == 2
        reasons = {ex["reason"] for ex in breadth["boundary_exclusions"]}
        assert reasons == {"after_cutoff", "forbidden_identity"}
        assert "Future Post-Cutoff KV Cache Leak" not in {p["title"] for p in breadth["selected_papers"]}
        assert "Forbidden Baseline Paper" not in {p["title"] for p in breadth["selected_papers"]}
        assert len(breadth["evidence_bundle_sha256"]) == 64

        # Deterministic evidence_bundle_sha256 independent of ordering
        sha_forward = compute_evidence_bundle_sha256("tc-v1", breadth["admitted_papers"], breadth["evidence_items"])
        sha_reverse = compute_evidence_bundle_sha256(
            "tc-v1",
            list(reversed(breadth["admitted_papers"])),
            list(reversed(breadth["evidence_items"])),
        )
        assert sha_forward == sha_reverse == breadth["evidence_bundle_sha256"]
        assert sha_forward != compute_evidence_bundle_sha256("tc-v2", breadth["admitted_papers"], breadth["evidence_items"])

        # Targeted novelty search admits at most 2 nearest competitors
        novelty = run_targeted_novelty_search(
            db.conn,
            {"version_id": "idea-1", "title": "Rolling Entropy KV Eviction", "mechanism": "rolling entropy"},
            max_papers=2,
            search_client=multi,
            admission_runner=admission_mock,
            verifier_client=MockEntailmentClient(),
            extractor_family="openai",
            boundary=boundary,
            queries=["rolling entropy KV eviction"],
        )
        assert novelty["protocol"] == "unified-evidence/v1"
        assert novelty["audit_loops"] == 0
        assert 1 <= len(novelty["admitted_papers"]) <= 2
    finally:
        db.close()


def test_unified_evidence_real_admission_runner_end_to_end(tmp_path):
    from edara.framework.scout.db import ensure_schema as ensure_scout_schema

    runner = AdmissionRunner(tmp_path)
    try:
        ensure_scout_schema(runner.db)
        docs = []
        for idx in range(1, 5):
            doc = tmp_path / f"real_paper_{idx}.md"
            doc.write_text(
                f"# Real Paper {idx}\n\n"
                f"## Abstract\nSparse spectral pruning method {idx} reduces transformer FLOPs by 40%.\n\n"
                f"## Related Work\nPrior dense distillation baselines require retraining.\n\n"
                f"## Method\nSpectral pruning {idx} masks low-eigenvalue attention heads dynamically.\n\n"
                f"## Experiments\nOn WikiText-103, spectral pruning {idx} maintains perplexity within 0.2 points.\n\n"
                f"## Ethics\nStandard compute disclosure.\n",
                encoding="utf-8",
            )
            docs.append(
                {
                    "source": "arxiv",
                    "external_id": f"2501.2000{idx}",
                    "title": f"Sparse Spectral Pruning {idx}",
                    "authors": "Test Author",
                    "year": "2025",
                    "url": f"https://arxiv.org/abs/2501.2000{idx}",
                    "abstract": f"Sparse spectral pruning method {idx} masks attention heads.",
                    "document": str(doc),
                }
            )

        class StaticSearchClient:
            def search(self, query, max_results=10):
                return docs

        with execution_scope(runner.db, kind="unified-breadth", budget_microusd=0):
            job = start_job(runner.db, kind="unified_breadth", phase="scout", payload={})
            with job_scope(runner.db, job):
                res = run_breadth_search(
                    runner.db.conn,
                    {"version_id": "tc-real-1", "topic": "sparse spectral pruning attention heads"},
                    min_papers=4,
                    max_papers=6,
                    search_client=StaticSearchClient(),
                    admission_runner=runner,
                    queries=["sparse spectral pruning"],
                )
        assert res["protocol"] == "unified-evidence/v1"
        assert res["min_papers_satisfied"] is True
        assert len(res["admitted_papers"]) == 4
        assert len(res["admitted_evidence_ids"]) >= 4
        assert len(res["evidence_bundle_sha256"]) == 64
        # Verify Top-3 dynamic section triage selected 3 sections per paper (not 2)
        for paper_id in res["admitted_paper_ids"]:
            selected_count = runner.db.fetchone(
                "SELECT COUNT(*) n FROM sections WHERE paper_id=? AND selected=1",
                (paper_id,),
            )["n"]
            assert selected_count == 3
    finally:
        runner.close()


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: FrameworkError("model_config_required", "missing model config"),
        lambda: FrameworkError("parser_config_required", "missing parser config"),
        lambda: FrameworkError("credential_missing", "missing credential"),
        lambda: FrameworkError("model_not_ready", "model not ready"),
        lambda: FrameworkError("invalid_provider", "invalid provider"),
        lambda: FrameworkError("budget_required", "budget required"),
        lambda: ValueError("corrupt parser resource manifest"),
    ],
)
def test_unified_evidence_propagates_fatal_admission_errors(tmp_path, exc_factory):
    from edara.framework.policy.unified_evidence import arun_breadth_search, arun_targeted_novelty_search

    class StaticSearchClient:
        def search(self, query, max_results=10):
            return [
                {
                    "source": "arxiv",
                    "external_id": "2501.90001",
                    "title": "Fatal Error Propagation Probe Paper",
                    "authors": "Author",
                    "year": "2025",
                    "url": "https://arxiv.org/abs/2501.90001",
                    "abstract": "Testing fatal admission error propagation.",
                }
            ]

    class FatalRunner:
        async def arun(self, work, **kwargs):
            raise exc_factory()

    db = Database(tmp_path / "fatal_probe.db")
    try:
        with pytest.raises((FrameworkError, ValueError)):
            asyncio.run(
                arun_breadth_search(
                    db.conn,
                    {"version_id": "tc-fatal", "topic": "fatal error probe"},
                    min_papers=1,
                    max_papers=1,
                    search_client=StaticSearchClient(),
                    admission_runner=FatalRunner(),
                    mode="live",
                )
            )
        with pytest.raises((FrameworkError, ValueError)):
            asyncio.run(
                arun_targeted_novelty_search(
                    db.conn,
                    {"version_id": "idea-fatal", "title": "Fatal probe idea", "lineage_id": "br-fatal"},
                    max_papers=1,
                    search_client=StaticSearchClient(),
                    admission_runner=FatalRunner(),
                    mode="live",
                )
            )
    finally:
        db.close()


def test_unified_evidence_live_missing_runner_raises_while_per_paper_errors_isolate(tmp_path):
    from edara.framework.policy.unified_evidence import _count_calls_table, arun_breadth_search, arun_targeted_novelty_search
    from edara.framework.research import design_oversight

    works = [
        {
            "source": "arxiv",
            "external_id": "2501.80001",
            "title": "Per-Paper Network Failure Paper",
            "authors": "A",
            "year": "2025",
            "url": "https://arxiv.org/abs/2501.80001",
            "abstract": "Per-paper failure study.",
        },
        {
            "source": "arxiv",
            "external_id": "2501.80002",
            "title": "Healthy Sibling Paper",
            "authors": "B",
            "year": "2025",
            "url": "https://arxiv.org/abs/2501.80002",
            "abstract": "Healthy sibling study.",
        },
    ]

    class StaticSearchClient:
        def search(self, query, max_results=10):
            return works

    db = Database(tmp_path / "per_paper.db")
    try:
        # Live mode with no runner and no workspace must fail immediately.
        with pytest.raises(FrameworkError, match="admission_runner") as caught:
            asyncio.run(
                arun_breadth_search(
                    db.conn,
                    {"version_id": "tc-no-runner", "topic": "study"},
                    min_papers=1,
                    max_papers=2,
                    search_client=StaticSearchClient(),
                    admission_runner=None,
                    workspace=None,
                    mode="live",
                )
            )
        assert caught.value.code == "admission_runner_invalid"

        class MixedRunner:
            def __init__(self):
                self.triage_calls = 0
                self.extractor_calls = 0

            async def arun(self, work, **kwargs):
                if "Failure" in work["title"]:
                    raise FrameworkError("resource_unavailable", "Simulated 404 PDF")
                self.triage_calls += 1
                self.extractor_calls += 1
                return {
                    "status": "admitted",
                    "paper_id": "paper-healthy-1",
                    "evidence_items": [
                        {
                            "evidence_id": "ev-healthy-1",
                            "paper_id": "paper-healthy-1",
                            "claim": "Healthy sibling claim",
                            "quote": "Healthy sibling quote",
                        }
                    ],
                }

        class CountingVerifier:
            profile = type("P", (), {"model_family": "anthropic"})()

            def __init__(self):
                self.calls = 0

            def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
                self.calls += 1
                items = json.loads(user)["items"]
                return {
                    "checks": [
                        {"evidence_id": item["evidence_id"], "verdict": "entailed", "rationale": "Supported."}
                        for item in items
                    ]
                }

        runner = MixedRunner()
        verifier_client = CountingVerifier()
        res = asyncio.run(
            arun_targeted_novelty_search(
                db.conn,
                {"version_id": "ver-1", "artifact_id": "research-idea-1", "title": "Healthy study"},
                max_papers=2,
                search_client=StaticSearchClient(),
                admission_runner=runner,
                verifier_client=verifier_client,
                extractor_family="openai",
                mode="live",
                lineage_id="br-1",
                job_id="job-ns-1",
                queries=["healthy study"],
            )
        )
        assert len(res["admitted_papers"]) == 1
        assert len(res["admission_errors"]) == 1
        assert res["admission_errors"][0]["error_code"] == "resource_unavailable"
        assert res["admitted_paper_ids"] == ["paper-healthy-1"]
        assert res["supplementary_admitted_paper_ids"] == ["paper-healthy-1"]
        assert res["lineage_id"] == "br-1"
        assert res["llm_calls"] == 3
        assert res["llm_calls_breakdown"] == {"triage": 1, "extractor": 1, "verifier": 1}

        # Event recorded in 32-table events and counted by design_oversight.
        assert design_oversight.novelty_search_count(db.conn, "br-1") == 1

        # _count_calls_table counts execution_operations when legacy calls table is absent.
        import sqlite3
        mem = sqlite3.connect(":memory:")
        mem.execute("CREATE TABLE execution_operations(operation_id TEXT PRIMARY KEY)")
        mem.execute("INSERT INTO execution_operations VALUES ('op-1'), ('op-2')")
        assert _count_calls_table(mem) == 2
        mem.close()
    finally:
        db.close()


def test_arun_bounded_yields_to_event_loop_and_admit_backfills_open_pdf(tmp_path):
    import time
    from edara.framework.execution.parallel import ParallelTask, arun_bounded
    from edara.framework.policy.unified_evidence import _admit_with_backfill

    db = Database(tmp_path / "arun_bounded.db")
    try:
        async def _run():
            ticks = 0

            async def _heartbeat():
                nonlocal ticks
                for _ in range(5):
                    await asyncio.sleep(0.015)
                    ticks += 1

            def _make_worker(x: int):
                def _work(_worker_db):
                    time.sleep(0.08)
                    return x * 2
                return _work

            with execution_scope(db, kind="arun-bounded-test", budget_microusd=0):
                hb_task = asyncio.create_task(_heartbeat())
                tasks = [ParallelTask(key=f"k-{i}", run=_make_worker(i)) for i in (1, 2, 3)]
                out = await arun_bounded(db.conn, tasks, max_workers=3)
                await hb_task
            assert [out["results"][f"k-{i}"]["result"] for i in (1, 2, 3)] == [2, 4, 6]
            assert ticks >= 3

            # Backfill prioritizes open_pdf_url fallback candidates when paywalled hits fail admission.
            paywalled = {
                "hit_id": "sh-paywall-1",
                "source": "crossref",
                "external_id": "cw-1",
                "title": "Paywalled Paper",
                "year": "2024",
                "abstract": "Relevant abstract",
                "url": "https://publisher.example/paywall",
                "open_pdf_url": "",
                "is_open_pdf_candidate": False,
                "citation_count": 200,
            }
            open_hit_1 = {
                "hit_id": "sh-open-1",
                "source": "arxiv",
                "external_id": "2401.00001",
                "title": "Open PDF Paper 1",
                "year": "2024",
                "abstract": "Relevant abstract",
                "url": "https://arxiv.org/abs/2401.00001",
                "open_pdf_url": "https://arxiv.org/pdf/2401.00001.pdf",
                "is_open_pdf_candidate": True,
                "citation_count": 10,
            }
            open_hit_2 = {
                "hit_id": "sh-open-2",
                "source": "arxiv",
                "external_id": "2401.00002",
                "title": "Open PDF Paper 2",
                "year": "2024",
                "abstract": "Relevant abstract",
                "url": "https://arxiv.org/abs/2401.00002",
                "open_pdf_url": "https://arxiv.org/pdf/2401.00002.pdf",
                "is_open_pdf_candidate": True,
                "citation_count": 5,
            }

            class BackfillRunner:
                def run(self, work, **_kwargs):
                    if not work.get("open_pdf_url"):
                        raise FrameworkError("resource_unavailable", "HTTP 403 paywall")
                    return {
                        "paper_id": f"p-{work['external_id']}",
                        "evidence": [{"evidence_id": f"ev-{work['external_id']}", "claim": work["title"], "quote": work["title"]}],
                    }

            selected, admitted, errors, _qid = await _admit_with_backfill(
                None,
                [paywalled, open_hit_1, open_hit_2],
                topic_label="test",
                query_list=["q"],
                initial_limit=2,
                target_min=2,
                admission_runner=BackfillRunner(),
                workspace=None,
                mode="live",
                model_config=None,
                parser_config=None,
                budget_microusd=0,
                max_sections=3,
                triage_query="test",
                concurrent_admissions=2,
            )
            assert len(selected) == 3
            assert len(admitted) == 2
            assert {item["paper_id"] for item in admitted} == {"p-2401.00001", "p-2401.00002"}
            assert len(errors) == 1
            assert errors[0]["error_code"] == "resource_unavailable"

        asyncio.run(_run())
    finally:
        db.close()


def test_parallel_ingest_identical_bytes_is_idempotent_and_backfill_dedups_paper_id(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from edara.framework.p1a.ingest import ingest_paper
    from edara.framework.policy.unified_evidence import _admit_with_backfill

    ws = tmp_path / "ws_dup_ingest"
    ws.mkdir()
    doc_a = tmp_path / "hit_a.md"
    doc_b = tmp_path / "hit_b.md"
    same_text = "# Abstract\nIdentical PDF content downloaded from two distinct search hits.\n"
    doc_a.write_text(same_text, encoding="utf-8")
    doc_b.write_text(same_text, encoding="utf-8")

    db_path = ws / "research.db"
    init_db = Database(db_path)
    init_db.close()

    def _worker(p: Path):
        local_db = Database(db_path)
        try:
            return ingest_paper(local_db, ws, p, title="Same Paper", mode="fake")
        finally:
            local_db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker, doc_a)
        f2 = pool.submit(_worker, doc_b)
        r1, r2 = f1.result(), f2.result()
    assert r1.info.paper_id == r2.info.paper_id
    assert len(r1.sections) == len(r2.sections) >= 1

    # _admit_with_backfill deduplicates duplicate paper_ids and backfills to reach target_min unique papers.
    hits = [
        {"hit_id": f"sh-{i}", "source": "arxiv", "external_id": f"2501.0000{i}", "title": f"Paper {i}",
         "year": "2025", "abstract": "abs", "url": f"https://arxiv.org/abs/2501.0000{i}",
         "open_pdf_url": f"https://arxiv.org/pdf/2501.0000{i}.pdf", "is_open_pdf_candidate": True}
        for i in (1, 2, 3)
    ]

    class DupRunner:
        def run(self, work, **_kwargs):
            # Hits 1 & 2 resolve to identical paper_id; hit 3 is distinct.
            pid = "paper-shared" if work["hit_id"] in {"sh-1", "sh-2"} else "paper-distinct"
            return {"status": "admitted", "paper_id": pid, "evidence_items": []}

    selected, admitted, errors, _qid = asyncio.run(
        _admit_with_backfill(
            None,
            hits,
            topic_label="dup-test",
            query_list=["q"],
            initial_limit=2,
            target_min=2,
            admission_runner=DupRunner(),
            workspace=None,
            mode="live",
            model_config=None,
            parser_config=None,
            budget_microusd=0,
            max_sections=3,
            triage_query="dup",
            concurrent_admissions=2,
        )
    )
    assert len(selected) == 3
    assert [p["paper_id"] for p in admitted] == ["paper-shared", "paper-distinct"]
    assert errors == []


def test_entailment_single_char_hash_typo_recovery_and_batch_bisect():
    from edara.framework.execution.output_contract import OutputIssue, decode_output
    from edara.framework.p1a.entailment import EntailmentVerifier, entailment_output_contract

    ids = ["ev-0d6a01d8d0b5afa6746ac5b9", "ev-7fd6041e8c556b00eb8ec9a1"]
    contract = entailment_output_contract(ids)

    # 1. Exact 1-char dropped hex digit on a 27-char hash ID recovers uniquely without touching verdicts.
    typo_payload = {
        "checks": [
            {"evidence_id": ids[0], "verdict": "entailed", "rationale": "Exact match.", "hedged_claim": None},
            {"evidence_id": "ev-7fd6041e8556b00eb8ec9a1", "verdict": "unsupported", "rationale": "Missing support.", "hedged_claim": None},
        ]
    }
    decoded = decode_output(typo_payload, contract)
    assert [c["evidence_id"] for c in decoded["payload"]["checks"]] == ids
    assert decoded["payload"]["checks"][1]["verdict"] == "unsupported"
    assert decoded.get("recovery_protocol") == "output-entailment-id-typo/v1"
    assert any(c.get("rule") == "entailment_unique_id_typo" for c in decoded["changes"])

    # 2. Two-char corruption, short IDs, or ambiguous neighbors MUST still fail strictly.
    two_char = {
        "checks": [
            {"evidence_id": ids[0], "verdict": "entailed", "rationale": "ok", "hedged_claim": None},
            {"evidence_id": "ev-7fd6041e856b00eb8ec9a1", "verdict": "entailed", "rationale": "ok", "hedged_claim": None},
        ]
    }
    with pytest.raises(OutputIssue):
        decode_output(two_char, contract)

    short_contract = entailment_output_contract(["ev-1", "ev-2"])
    with pytest.raises(OutputIssue):
        decode_output(
            {
                "checks": [
                    {"evidence_id": "ev-1", "verdict": "entailed", "rationale": "ok", "hedged_claim": None},
                    {"evidence_id": "ev-3", "verdict": "entailed", "rationale": "ok", "hedged_claim": None},
                ]
            },
            short_contract,
        )

    # 3. EntailmentVerifier bisects multi-item batches on OutputIssue / entailment_output_invalid.
    class BisectVerifier:
        profile = type("P", (), {"model_family": "glm"})()

        def __init__(self):
            self.batch_sizes: list[int] = []

        async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str, output_contract=None):
            items = json.loads(user)["items"]
            self.batch_sizes.append(len(items))
            if len(items) > 1:
                raise OutputIssue("Simulated batch schema drift")
            return {
                "checks": [
                    {"evidence_id": items[0]["evidence_id"], "verdict": "entailed", "rationale": "Supported.", "hedged_claim": None}
                ]
            }

    client = BisectVerifier()
    items = [
        {"evidence_id": ids[0], "claim": "c0", "quote": "q0"},
        {"evidence_id": ids[1], "claim": "c1", "quote": "q1"},
    ]
    res = asyncio.run(EntailmentVerifier().averify_batch(None, items, verifier_client=client, extractor_family="deepseek"))
    assert client.batch_sizes == [2, 1, 1]
    assert res["accepted"] == 2
    assert [c["evidence_id"] for c in res["checks"]] == ids


