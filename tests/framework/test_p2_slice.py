from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.client import FakeModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from edara.framework.p1a.db import Database, now
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p2.agents import _as_text, _normalize_motif, mark_stale, rollback
from edara.framework.p2.cli import main as p2_main
from edara.framework.p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic,
                                     heuristic_p2_gaps, heuristic_p2_ideas, heuristic_p2_method, heuristic_p2_method_critic)
from edara.framework.p2.runner import P2Runner, PaperSpec


def _paper(path: Path, title: str, marker: str):
    path.write_text(
        f"# {title}\n\n## Abstract\n\n{marker} provides a distinct source-bound claim for the multi-paper graph. "
        "This synthetic sentence is repeated only for fixture purposes.\n\n"
        f"## Method\n\nThe method for {title} uses {marker} with a multi-view supervision step. "
        "The training procedure is described in one prose sentence.\n\n"
        f"## Results\n\nOn the held-out fixture scene, {title} improves the metric over the baseline. "
        "The result is limited to the synthetic fixture.\n", encoding="utf-8")


def _papers(tmp_path: Path) -> list[PaperSpec]:
    result = []
    for index in range(1, 6):
        path = tmp_path / f"paper-{index}.md"
        _paper(path, f"Paper {index}", f"marker-{index}")
        result.append(PaperSpec(reference_id=f"p{index}", title=f"Paper {index}", path=path))
    return result


def _runner(tmp_path: Path) -> P2Runner:
    runner = P2Runner(tmp_path / "workspace", _papers(tmp_path), mode="fake", budget_microusd=5_000_000)
    runner.atomize_client = FakeModelClient(runner.db, atomizer=heuristic_fake_atomizer, linker=heuristic_fake_linker)
    fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                p2_method_critic=heuristic_p2_method_critic)
    runner.canonical_client = fixture
    runner.cross_client = fixture
    runner.gap_client = fixture
    runner.idea_client = fixture
    runner.critic_client = fixture
    runner.method_client = fixture
    return runner


def test_p2_five_paper_slice_selects_qualified_revision_and_method(tmp_path):
    runner = _runner(tmp_path)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["counts"]["papers"] == 5
        assert result["counts"]["evidence"] == 30
        assert result["counts"]["mechanisms"] >= 2
        assert result["counts"]["cross_edges"] >= 2
        assert result["counts"]["gaps"] == 2
        assert result["counts"]["ideas"] == 3
        assert result["counts"]["idea_reviews"] == 3
        assert result["counts"]["promoted"] == 1
        assert result["counts"]["merged"] == 0
        assert result["counts"]["pruned"] == 0
        assert result["current_selection"]["version_id"]
        assert result["selection_qualification"]["qualification"] == "eligible"
        assert runner.db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 1
        assert result["counts"]["methods"] == 1
        assert result["counts"]["method_reviews"] == 1
        assert result["counts"]["review_batches"] == 1
        assert result["counts"]["briefs"] == 1
        assert result["cost_microusd"] == 0
        brief = (tmp_path / "workspace" / "p2_decision_brief.md").read_text(encoding="utf-8")
        assert "P2 Decision Brief" in brief
        assert "Canonical mechanisms" in brief
        assert "Cross-paper edges" in brief
        assert "Method / Validation Plan" in brief
        assert "Fixture cross-paper validation" in brief
    finally:
        runner.close()


def test_p2_rollback_revokes_selection_without_rewriting_science(tmp_path):
    runner = _runner(tmp_path)
    try:
        assert runner.run()["status"] == "done"
        statepoint = runner.db.fetchone("SELECT statepoint_id FROM p2_statepoints WHERE label='before_decision'")
        assert statepoint is not None
        ideas = runner.db.fetchall("SELECT * FROM p2_ideas")
        calls = runner.db.fetchall("SELECT * FROM calls")
        result = rollback(runner.db, statepoint["statepoint_id"])
        assert result["label"] == "before_decision"
        assert runner.db.fetchall("SELECT * FROM p2_ideas") == ideas
        assert runner.db.fetchall("SELECT * FROM calls") == calls
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_branches")["n"] >= 3
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_merges")["n"] == 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM research_selection")["n"] == 0
        assert result["receipt"]["selection_revision"] == 2
    finally:
        runner.close()


def test_p2_rejected_ideas_do_not_get_method(tmp_path):
    runner = _runner(tmp_path)
    rejected = lambda _prompt: {"verdict": "rejected", "scores": {"novelty": 1, "grounding": 1,
        "testability": 1, "specificity": 1}, "findings": [{"code": "fixture", "message": "reject"}],
        "reason": "fixture rejects all"}
    runner.critic_client = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                             p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                             p2_critic=rejected, p2_method=heuristic_p2_method)
    try:
        result = runner.run()
        assert result["status"] == "insufficient_accepted_ideas"
        assert result["counts"]["methods"] == 0
        assert result["counts"]["promoted"] == 0
    finally:
        runner.close()


def test_p2_constructor_preserves_unbound_historical_job_and_call(tmp_path):
    runner = _runner(tmp_path)
    try:
        runner.close()
    except Exception:
        pass
    db = Database(tmp_path / "workspace" / "research.db")
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,started_at) "
               "VALUES(?,?,?,?,?,?,?,?)",
               ("job-stale", "p2", "p2_gaps", "p2", "running", "{}", now(), now()))
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,"
               "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("call-stale", "job-stale", "p2_gaps", "live", "deepseek", "dispatching", 1, 0, 77, now(), now()))
    db.conn.commit()
    db.close()
    runner = P2Runner(tmp_path / "workspace", _papers(tmp_path), mode="fake")
    try:
        job = runner.db.fetchone("SELECT status FROM jobs WHERE job_id='job-stale'")
        call = runner.db.fetchone("SELECT phase,held_microusd FROM calls WHERE call_id='call-stale'")
        assert job["status"] == "running"
        assert call["phase"] == "dispatching"
        assert call["held_microusd"] == 77
    finally:
        runner.close()


def test_p2_cli_fake_status_export(tmp_path, capsys):
    _papers(tmp_path)
    manifest = {"documents": [
        {"reference_id": f"p{i}", "title": f"Paper {i}", "path": str(tmp_path / f"paper-{i}.md")}
        for i in range(1, 6)
    ]}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    workspace = tmp_path / "cli-workspace"
    code = p2_main(["run", "--workspace", str(workspace), "--manifest", str(manifest_path), "--mode", "fake"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "done"
    assert (workspace / "p2_decision_brief.md").exists()
    assert p2_main(["status", "--workspace", str(workspace)]) == 0
    assert p2_main(["export", "--workspace", str(workspace)]) == 0


def test_p2_status_drill_cannot_be_undone_as_a_scientific_selection_change(tmp_path):
    runner = _runner(tmp_path)
    try:
        assert runner.run()["status"] == "done"
        method = runner.db.fetchone("SELECT branch_id FROM p2_branches WHERE artifact_kind='method'")
        assert method is not None
        stale = mark_stale(runner.db, method["branch_id"], "controlled drill")
        assert stale["status"] == "stale"
        assert runner.db.fetchone("SELECT status FROM p2_branches WHERE branch_id=?", (method["branch_id"],))["status"] == "stale"
        with pytest.raises(FrameworkError) as error:
            rollback(runner.db, stale["before_statepoint"])
        assert error.value.code == "rollback_blocked"
        assert runner.db.fetchone("SELECT status FROM p2_branches WHERE branch_id=?", (method["branch_id"],))["status"] == "stale"
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p2_branches")["n"] == 4
    finally:
        runner.close()


@pytest.mark.parametrize("raw,expected", [
    ("conflict", "conflict"),
    ("threshold-vs-prompt object query calibration", "unexplored_condition"),
    ("gradient isolation boundary", "boundary_gap"),
    ("completely unknown", "missing_bridge"),
])
def test_p2_motif_normalization(raw, expected):
    assert _normalize_motif(raw) == expected


def test_p2_method_structured_fields_are_text():
    assert _as_text({"comparison": "A vs B", "metric": "mIoU"}) == "comparison: A vs B; metric: mIoU"
    assert _as_text(["a", {"b": "c"}]) == "a; b: c"


def test_p2_no_gaps_stops_incomplete(tmp_path):
    runner = _runner(tmp_path)
    runner.gap_client = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
            p2_gaps=lambda _prompt: {"gaps": []}, p2_ideas=heuristic_p2_ideas,
            p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method)
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["gaps"] == 0
        assert result["counts"]["ideas"] == 0
    finally:
        runner.close()


def test_p2_read_commands(tmp_path, capsys):
    runner = _runner(tmp_path)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    workspace = tmp_path / "workspace"
    for command in ("papers", "graph", "gaps", "ideas", "methods"):
        assert p2_main([command, "--workspace", str(workspace)]) == 0
    assert "papers" in capsys.readouterr().out


def test_flat_experiment_card_is_assembled():
    from edara.framework.p2.agents import assemble_experiment_card
    raw = {"hypothesis": "A sufficiently long hypothesis.", "manipulation": "A sufficiently long manipulation.",
           "primary_rq_id": "rq-1", "factor_names": ["condition"], "factor_levels": {"condition": ["a", "b"]},
           "condition_labels": ["a", "b"], "condition_levels": [{"condition": "a"}, {"condition": "b"}],
           "baseline": "a", "primary_outcome": "metric", "data": ["fixture"],
           "repetitions": 2, "analysis_unit": "item", "resource_envelope": "CPU"}
    card = assemble_experiment_card(raw, {"prediction": "p", "mechanism": "m", "rq_ids": "[]"})
    assert card["baseline"] == ["a"]
    assert card["factors"][0]["levels"] == ["a", "b"]
