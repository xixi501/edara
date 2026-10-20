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
        fixture = FixtureJsonClient(p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                    p2_method_critic=heuristic_p2_method_critic)
        targeted = retarget(tmp_path / "workspace", paper_id, threshold=0.0,
                            critic_client=fixture, method_client=fixture)
        assert targeted["status"] == "done"
        assert targeted["reviewed"]["reviews"] >= 2
        assert targeted["method"]["method_id"]
        assert targeted["brief"]["brief_id"]
    finally:
        runner.close()


def test_policy_auto_supplement_runs_bounded_flow(tmp_path):
    runner = _runner(tmp_path)
    try:
        runner.run()
    finally:
        runner.close()
    db = Database(tmp_path / "workspace" / "research.db")
    ensure_schema(db)
    request = create_request(db, {"trigger": "LIMIT_TEST_COVERAGE", "target_kind": "p3_proposal",
                                  "target_id": "proposal-x", "query": "code generation evidence",
                                  "reason": "fixture trigger"}, max_results=1, budget_microusd=400000)
    db.close()
    fixture = FixtureJsonClient(p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                p2_method_critic=heuristic_p2_method_critic)
    path = tmp_path / "supplement.md"
    _paper(path, "Supplement Paper", "supplement-marker")
    result = run_request(tmp_path / "workspace", request["request_id"], search_client=FakeSearchClient(heuristic_search),
                         admission_mode="fake", document=path, critic_client=fixture, method_client=fixture,
                         threshold=0.0)
    assert result["status"] in {"done", "no_affected_ideas"}
    db = Database(tmp_path / "workspace" / "research.db")
    row = db.fetchone("SELECT status,paper_id FROM p2_supplement_requests WHERE request_id=?", (request["request_id"],))
    assert row["status"] in {"done", "no_affected_ideas"}
    assert row["paper_id"]
    assert db.fetchone("SELECT 1 FROM p2_corpus WHERE paper_id=?", (row["paper_id"],)) is not None
    db.close()
