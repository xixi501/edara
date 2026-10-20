from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1a.cli import main as p1a_main
from edara.framework.p1b.agents import rollback
from edara.framework.p1b.cli import main as p1b_main
from edara.framework.p1b.fake import FixtureJsonClient, heuristic_critic, heuristic_gap, heuristic_ideas, heuristic_work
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
    fixture = FixtureJsonClient(find_gaps=gap, ideate=heuristic_ideas, critic=heuristic_critic)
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
        assert result["counts"]["nearest_work"] == 1
        assert result["counts"]["ideas"] == 2
        assert result["counts"]["branches"] == 2
        assert result["counts"]["idea_reviews"] == 2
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
