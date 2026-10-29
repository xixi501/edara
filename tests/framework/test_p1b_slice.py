from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.p1a.cli import main as p1a_main
from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now
from edara.framework.p1b.agents import rollback
from edara.framework.p1b.cli import main as p1b_main
from edara.framework.p1b.fake import (FixtureJsonClient, heuristic_critic, heuristic_edge_critic,
                                      heuristic_gap, heuristic_ideas, heuristic_work)
from edara.framework.p1b.runner import P1bRunner
from edara.framework.p1b.search import FakeSearchClient

FIXTURE = Path("tests/fixtures/p1a/paper.md")


def _p1a_workspace(tmp_path: Path) -> Path:
    paper = tmp_path / "paper.md"
    paper.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    workspace = tmp_path / "workspace"
    code = p1a_main(["run", "--workspace", str(workspace), "--paper", str(paper),
                     "--title", "Fixture Paper", "--mode", "fake", "--max-sections", "3"])
    assert code == 0
    return workspace


def _p1b_runner(workspace: Path, *, gap=heuristic_gap) -> P1bRunner:
    runner = P1bRunner(workspace, mode="fake", budget_microusd=600_000)
    fixture = FixtureJsonClient(find_gaps=gap, ideate=heuristic_ideas, critic=heuristic_critic,
                                    edge_critic=heuristic_edge_critic)
    runner.gap_client = fixture
    runner.idea_client = fixture
    runner.critic_client = fixture
    runner.search_client = FakeSearchClient(heuristic_work)
    return runner


def test_p1b_end_to_end_preserves_pruned_branch(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["counts"]["gaps"] == 1
        assert result["counts"]["nearest_work"] == 3
        assert result["counts"]["ideas"] == 2
        assert result["counts"]["ideas_with_own_work"] == 2
        assert result["counts"]["branches"] == 2
        assert result["counts"]["idea_reviews"] == 2
        assert result["counts"]["edge_reviews"] >= 1
        jobs = runner.db.fetchall("SELECT job_id,parent_job_id,execution_id,payload,action_scope_id FROM jobs "
                                  "WHERE phase='p1b' AND kind IN ('critic','edge_critic')")
        children = [row for row in jobs if json.loads(row["payload"]).get("target_id")]
        assert len(children) == result["counts"]["idea_reviews"] + result["counts"]["edge_reviews"]
        assert len({row["job_id"] for row in children}) == len(children)
        for child in children:
            parent = runner.db.fetchone("SELECT execution_id,action_scope_id FROM jobs WHERE job_id=?",
                                        (child["parent_job_id"],))
            assert parent and parent["execution_id"] == child["execution_id"] == result["execution_id"]
            assert parent["action_scope_id"] == child["action_scope_id"]
        assert all(row["budget_microusd"] == 300000 for row in runner.db.fetchall("SELECT budget_microusd FROM p1b_branches"))
        assert result["counts"]["comparisons"] == 1
        assert result["counts"]["promoted"] == 1
        assert result["counts"]["pruned"] == 1
        assert result["counts"]["briefs"] == 1
        assert result["cost_microusd"] == 0
        brief = workspace / "decision_brief.md"
        assert brief.exists()
        text = brief.read_text(encoding="utf-8")
        assert "Decision Brief" in text
        assert "Promote" in text
        assert "Pruned branches remain" in text
        # pruned is preserved, not deleted
        branches = runner.db.fetchall("SELECT status FROM p1b_branches ORDER BY rowid")
        assert sorted(row["status"] for row in branches) == ["promoted", "pruned"]
        statepoints = runner.db.fetchall("SELECT label FROM p1b_statepoints ORDER BY rowid")
        assert any(row["label"] == "before_promote" for row in statepoints)
        promoted = runner.db.fetchone("SELECT branch_id FROM p1b_branches WHERE status='promoted'")
        assert promoted is not None
        assert json.loads((workspace / "decision_brief.json").read_text(encoding="utf-8"))["promoted"] == promoted["branch_id"]
    finally:
        runner.close()


def test_rollback_restores_branch_statuses_without_deleting(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
        statepoint = runner.db.fetchone("SELECT statepoint_id FROM p1b_statepoints WHERE label='before_promote'")
        assert statepoint is not None
        result = rollback(runner.db, statepoint["statepoint_id"])
        assert result["label"] == "before_promote"
        statuses = [row["status"] for row in runner.db.fetchall("SELECT status FROM p1b_branches")]
        assert statuses == ["active", "active"]
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p1b_comparisons")["n"] == 1
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p1b_branches")["n"] == 2
    finally:
        runner.close()


def test_no_grounded_gap_stops_incomplete(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace, gap=lambda _prompt: {"gaps": []})
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["gaps"] == 0
        assert not (workspace / "decision_brief.md").exists()
    finally:
        runner.close()


def test_unknown_evidence_id_gap_is_rejected(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    def invalid_gap(prompt: str) -> dict:
        data = json.loads(prompt)
        return {"gaps": [{
            "motif": "unexplored_condition",
            "claim": "A gap with an invented evidence id must not be stored.",
            "conditions": [],
            "evidence_ids": ["ev-does-not-exist"],
            "search_query": "invented evidence",
            "reason": "fixture invalid id",
        }]}
    runner = _p1b_runner(workspace, gap=invalid_gap)
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["gaps"] == 0
    finally:
        runner.close()


def test_p1b_cli_fake_and_export(tmp_path, capsys):
    workspace = _p1a_workspace(tmp_path)
    capsys.readouterr()
    code = p1b_main(["run", "--workspace", str(workspace), "--mode", "fake", "--search", "fake"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "done"
    assert (workspace / "decision_brief.md").exists()
    assert p1b_main(["status", "--workspace", str(workspace)]) == 0
    assert p1b_main(["export", "--workspace", str(workspace)]) == 0


def test_idea_work_is_inherited_from_gap_and_edge_reviews_exist(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
        idea_works = runner.db.fetchall("SELECT idea_id,relevance FROM p1b_nearest_work WHERE idea_id IS NOT NULL")
        assert len(idea_works) == 2
        assert all("inherited from gap" in row["relevance"] for row in idea_works)
        assert runner.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='relation' "
                                  "AND reviewer='independent-critic/v1'")["n"] >= 1
    finally:
        runner.close()


def test_constructor_preserves_unbound_historical_p1b_job_and_call(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    db = Database(workspace / "research.db")
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,started_at) "
               "VALUES(?,?,?,?,?,?,?,?)",
               ("job-stale", "paper-x", "edge_critic", "p1b", "running", "{}", now(), now()))
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,"
               "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("call-stale", "job-stale", "edge_critic", "live", "glm", "dispatching", 1, 0, 99, now(), now()))
    db.conn.commit()
    db.close()
    runner = P1bRunner(workspace, mode="fake")
    try:
        job = runner.db.fetchone("SELECT status FROM jobs WHERE job_id='job-stale'")
        call = runner.db.fetchone("SELECT phase,held_microusd FROM calls WHERE call_id='call-stale'")
        assert job["status"] == "running"
        assert call["phase"] == "dispatching"
        assert call["held_microusd"] == 99
    finally:
        runner.close()


def test_insufficient_ideas_stops_before_compare(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    runner.idea_client = FixtureJsonClient(find_gaps=heuristic_gap, critic=heuristic_critic,
                                           edge_critic=heuristic_edge_critic,
                                           ideate=lambda _prompt: {"ideas": [{
                                               "title": "Only one idea", "operator": "measurement",
                                               "mechanism": "A single idea mechanism.",
                                               "prediction": "A testable prediction.",
                                               "falsifier": "A falsifying observation.",
                                               "nearest_work_ids": [], "evidence_ids": []}]})
    try:
        result = runner.run()
        assert result["status"] == "insufficient_ideas"
        assert result["counts"]["comparisons"] == 0
        assert result["counts"]["promoted"] == 0
    finally:
        runner.close()


def test_both_rejected_ideas_do_not_promote(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    rejected = lambda _prompt: {"verdict": "rejected", "scores": {"novelty": 1, "grounding": 1,
        "testability": 1, "specificity": 1}, "findings": [{"code": "no_grounding", "message": "rejected fixture"}],
        "reason": "fixture rejects both ideas"}
    runner.critic_client = FixtureJsonClient(find_gaps=heuristic_gap, ideate=heuristic_ideas,
                                              critic=rejected, edge_critic=heuristic_edge_critic)
    try:
        result = runner.run()
        assert result["status"] == "no_accepted_idea"
        assert result["counts"]["promoted"] == 0
        assert result["counts"]["pruned"] == 0
    finally:
        runner.close()


def test_two_gaps_leave_one_without_idea_in_brief(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    def two_gaps(prompt: str) -> dict:
        data = json.loads(prompt)
        ids = [item["evidence_id"] for item in data["evidence"][:2]]
        return {"gaps": [
            {"motif": "measurement_gap", "claim": "Gap one: threshold calibration is not tested.",
             "conditions": [], "evidence_ids": ids, "search_query": "threshold calibration",
             "reason": "fixture gap one"},
            {"motif": "transfer_gap", "claim": "Gap two: transfer to a held-out prompt family is not tested.",
             "conditions": [], "evidence_ids": ids, "search_query": "prompt transfer",
             "reason": "fixture gap two"},
        ]}
    runner = _p1b_runner(workspace, gap=two_gaps)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["counts"]["gaps"] == 2
        text = (workspace / "decision_brief.md").read_text(encoding="utf-8")
        assert "Gaps without an idea branch" in text
    finally:
        runner.close()


def test_p1b_requires_p1a_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    Database(workspace / "research.db").close()
    with pytest.raises(FrameworkError) as error:
        P1bRunner(workspace, mode="fake")
    assert error.value.code == "p1a_workspace_empty"


def test_idea_work_inherits_without_extra_search(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    search = FakeSearchClient(heuristic_work)
    runner.search_client = search
    try:
        assert runner.run()["status"] == "done"
        # one query for the gap; idea tables inherit it
        assert len(search.queries) == 1
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p1b_nearest_work WHERE idea_id IS NOT NULL")["n"] == 2
    finally:
        runner.close()


def test_edge_reviews_appear_in_brief(tmp_path):
    workspace = _p1a_workspace(tmp_path)
    runner = _p1b_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
        text = (workspace / "decision_brief.md").read_text(encoding="utf-8")
        assert "## Edge Critic reviews" in text
        relation = runner.db.fetchone("SELECT relation_id FROM relations LIMIT 1")
        assert relation["relation_id"] in text
    finally:
        runner.close()
