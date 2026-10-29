from __future__ import annotations

from pathlib import Path

from edara.framework.p1a.client import FakeModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic,
                                     heuristic_p2_gaps, heuristic_p2_ideas, heuristic_p2_method,
                                     heuristic_p2_method_critic)
from edara.framework.p2.impact import apply as apply_impact
from edara.framework.p2.incremental import run_with_runner
from edara.framework.p2.targeted import retarget
from edara.framework.p2.db import ensure_schema
from edara.framework.p2.supplement import create_request, run_request
from edara.framework.p1a.db import Database
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.scout.fake import heuristic_search
from edara.framework.p2.runner import P2Runner, PaperSpec

from tests.framework.test_p2_slice import _paper, _papers, _runner


class ForbiddenScientificClient:
    def complete_json(self, *args, **kwargs):
        raise AssertionError("Evidence acquisition/impact feedback must return to Policy before scientific work")


def _scientific_records(db):
    tables = ("research_versions", "research_heads", "research_selection", "research_promotions",
              "research_review_bundles", "research_review_attempts", "research_review_recoveries",
              "p2_methods", "p3_proposals", "p3_revisions")
    result = {table: [dict(row) for row in db.fetchall(f"SELECT * FROM {table} ORDER BY rowid")]
              for table in tables if db.fetchone("SELECT 1 FROM sqlite_master WHERE name=?", (table,))}
    result["scientific_reviews"] = [dict(row) for row in db.fetchall(
        "SELECT * FROM reviews WHERE target_kind IN ('p2_idea','p2_method','p3_proposal') ORDER BY rowid")]
    return result


def _clients(runner: P2Runner):
    fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                p2_method_critic=heuristic_p2_method_critic)
    runner.atomize_client = FakeModelClient(runner.db, atomizer=heuristic_fake_atomizer,
                                            linker=heuristic_fake_linker)
    runner.canonical_client = fixture
    runner.cross_client = fixture
    runner.gap_client = fixture
    runner.idea_client = fixture
    runner.critic_client = fixture
    runner.method_client = fixture


def test_p2_supplement_archives_derived_graph_and_rebuilds(tmp_path):
    runner = _runner(tmp_path)
    try:
        first = runner.run()
        assert first["status"] == "done"
        old_gaps = first["counts"]["gaps"]
        old_briefs = first["counts"]["briefs"]
    finally:
        runner.close()

    path = tmp_path / "paper-6.md"
    _paper(path, "Paper 6", "marker-6")
    all_papers = _papers(tmp_path) + [PaperSpec(reference_id="p6", title="Paper 6", path=path)]
    runner = P2Runner(tmp_path / "workspace", all_papers, mode="fake")
    try:
        _clients(runner)
        result = run_with_runner(runner, ["p6"], "new source found")
        assert result["status"] == "done"
        assert result["new_papers"] == 1
        assert result["archived"]["p2_briefs"] == old_briefs
        assert result["archived"]["p2_gaps"] == old_gaps
        assert result["p2"]["counts"]["papers"] == 6
        assert result["p2"]["counts"]["gaps"] > 0
        assert result["p2"]["counts"]["briefs"] == 1
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_derived_archive")["n"] > 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_incremental_events WHERE status='done'")["n"] == 1
        paper_id = runner.db.fetchone("SELECT paper_id FROM p2_corpus WHERE reference_id='p6'")["paper_id"]
        impact = apply_impact(runner.db, paper_id, threshold=0.01)
        assert impact["applied"] is True
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_impact_events")["n"] == 1
        before = _scientific_records(runner.db)
        calls = runner.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
        fixture = ForbiddenScientificClient()
        targeted = retarget(tmp_path / "workspace", paper_id, threshold=0.0,
                            critic_client=fixture, method_client=fixture)
        assert targeted["status"] == "done"
        assert targeted["scientific_follow_up"] == "policy_decision_required"
        assert targeted["impact"]["marking"] == "feedback_only"
        assert targeted["impact"]["affected"]["ideas"]
        assert all(item["version_id"] and item["content_hash"] for item in targeted["impact"]["affected"]["ideas"])
        assert _scientific_records(runner.db) == before
        assert runner.db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
        job = runner.db.fetchone("SELECT execution_id,status,result FROM jobs WHERE job_id=?", (targeted["job_id"],))
        assert job["execution_id"] == targeted["execution_id"] and job["status"] == "done"
        assert runner.db.fetchone("SELECT 1 FROM events WHERE kind='impact_feedback_recorded' AND reference=?",
                                  (targeted["impact"]["impact_id"],))
    finally:
        runner.close()


def test_supplement_adds_sources_without_implicit_scientific_follow_up(tmp_path):
    runner = _runner(tmp_path)
    try:
        runner.run()
    finally:
        runner.close()
    db = Database(tmp_path / "workspace" / "research.db")
    ensure_schema(db)
    request = create_request(db, {"trigger": "LIMIT_TEST_COVERAGE", "target_kind": "p3_proposal",
                                  "target_id": "proposal-x", "query": "fixture contrast evidence",
                                  "reason": "fixture trigger"}, max_results=1, budget_microusd=400000)
    before = _scientific_records(db)
    old_calls = {row["call_id"] for row in db.fetchall("SELECT call_id FROM calls")}
    old_evidence = db.fetchone("SELECT COUNT(*) n FROM evidence")["n"]
    db.close()
    fixture = ForbiddenScientificClient()
    path = tmp_path / "supplement.md"
    _paper(path, "Supplement Paper", "supplement-marker")
    result = run_request(tmp_path / "workspace", request["request_id"], search_client=FakeSearchClient(heuristic_search),
                         admission_mode="fake", document=path, critic_client=fixture, method_client=fixture,
                         threshold=0.0)
    assert result["status"] == "done"
    assert result["scientific_follow_up"] == "policy_decision_required" and "retarget" not in result
    db = Database(tmp_path / "workspace" / "research.db")
    row = db.fetchone("SELECT status,paper_id FROM p2_supplement_requests WHERE request_id=?", (request["request_id"],))
    assert row["status"] == "done"
    assert row["paper_id"]
    assert db.fetchone("SELECT 1 FROM p2_corpus WHERE paper_id=?", (row["paper_id"],)) is not None
    assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] > old_evidence
    assert _scientific_records(db) == before
    new_calls = [dict(row) for row in db.fetchall("SELECT call_id,kind FROM calls") if row["call_id"] not in old_calls]
    assert new_calls and {row["kind"] for row in new_calls} <= {"atomize", "link"}
    db.close()


def test_full_auto_supplement_waits_for_policy_without_new_proposal_or_baseline(tmp_path, monkeypatch):
    from edara.framework.bench.case import materialize
    from edara.framework.flow import full
    from edara.framework.p3.runner import P3Runner
    from edara.framework.p4b.experiment import P4bExperiment
    from tests.framework.test_bench_adapter import _case
    case = _case(tmp_path, refs=3)
    materialize(case, pdf_root=tmp_path / "papers", output_dir=tmp_path / "row")
    supplement = tmp_path / "supplement.md"
    _paper(supplement, "Supplement source", "independent-fixture-marker")
    p3_calls = []
    original_p3 = P3Runner.run
    def p3_once(runner, **kwargs):
        p3_calls.append(kwargs)
        assert len(p3_calls) == 1 and not kwargs.get("force_new")
        return original_p3(runner, **kwargs)
    monkeypatch.setattr(P3Runner, "run", p3_once)
    def forbidden_baseline(*args, **kwargs):
        raise AssertionError("P4b needs a separate decision after supplement")
    monkeypatch.setattr(P4bExperiment, "run", forbidden_baseline)
    monkeypatch.setattr(full, "detect", lambda db: {
        "trigger": "FIXTURE_EVIDENCE", "target_kind": "p3_proposal",
        "target_id": db.fetchone("SELECT proposal_id FROM p3_proposals ORDER BY rowid DESC LIMIT 1")["proposal_id"],
        "query": "fixture contrast evidence", "reason": "Explicit acquisition fixture"})
    original_supplement = full.run_request
    saved = {}
    def acquire(workspace, *args, **kwargs):
        db = Database(Path(workspace) / "research.db")
        try:
            saved["before"] = _scientific_records(db)
        finally:
            db.close()
        return original_supplement(workspace, *args, **kwargs)
    monkeypatch.setattr(full, "run_request", acquire)
    result = full.run_full(tmp_path / "row" / "row.json", tmp_path / "full", mode="fake",
                           auto_supplement=True, document=supplement, min_relevance=1)
    assert result["status"] == "awaiting_policy" and result["scientific_follow_up"] == "policy_decision_required"
    assert len(p3_calls) == 1 and "final" not in result and result["auto"]["admission"]["status"] == "admitted"
    db = Database(tmp_path / "full" / "research.db")
    try:
        assert _scientific_records(db) == saved["before"]
        assert db.fetchone("SELECT COUNT(*) n FROM p2_corpus")["n"] == 4
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE phase='p4b'")["n"] == 0
    finally:
        db.close()
