from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.p1a.client import FakeModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic,
                                     heuristic_p2_gaps, heuristic_p2_ideas, heuristic_p2_method,
                                     heuristic_p2_method_critic)
from edara.framework.p2.runner import P2Runner, PaperSpec
from edara.framework.p3.cli import main as p3_main
from edara.framework.p3.fake import heuristic_editor, heuristic_final_review
from edara.framework.p3.runner import P3Runner
from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now


def _p2_workspace(tmp_path: Path) -> Path:
    papers = []
    for index in range(1, 6):
        path = tmp_path / f"paper-{index}.md"
        path.write_text(
            f"# Paper {index}\n\n## Abstract\n\nMarker-{index} provides a source-bound claim for the P3 graph. "
            "This synthetic sentence is a fixture.\n\n"
            f"## Method\n\nThe method uses marker-{index} with multi-view supervision.\n\n"
            f"## Results\n\nOn the held-out fixture scene, Paper {index} improves the metric.\n",
            encoding="utf-8")
        papers.append(PaperSpec(reference_id=f"p{index}", title=f"Paper {index}", path=path))
    workspace = tmp_path / "p2-workspace"
    runner = P2Runner(workspace, papers, mode="fake", budget_microusd=5_000_000)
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
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    return workspace


def _p3_runner(workspace: Path, *, editor=heuristic_editor, reviewer=heuristic_final_review) -> P3Runner:
    runner = P3Runner(workspace, mode="fake", budget_microusd=1_000_000)
    fixture = FixtureJsonClient(p3_editor=editor, p3_final_review=reviewer)
    runner.editor_client = fixture
    runner.reviewer_client = fixture
    return runner


def test_p3_proposal_is_readable_and_traceable(tmp_path):
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["proposal_status"] == "accepted_with_limits"
        assert result["claims"] == 3
        assert result["review"] == "accepted_with_limits"
        text = (workspace / "proposal.md").read_text(encoding="utf-8")
        assert "# 跨论文证据驱动的方向提案" in text
        assert "Claim–证据追溯" in text
        assert "Final Review" in text
        payload = json.loads((workspace / "proposal.json").read_text(encoding="utf-8"))
        evidence_ids = {item["evidence_id"] for item in payload["evidence"]}
        for claim in payload["claims"]:
            assert claim["evidence_ids"]
            assert set(claim["evidence_ids"]) <= evidence_ids
        assert payload["review"]["verdict"] == "accepted_with_limits"
        assert len(payload["rubric_evaluation"]["ratings"]) == 14
    finally:
        runner.close()


def test_p3_incomplete_cannot_be_faked_accepted(tmp_path):
    workspace = _p2_workspace(tmp_path)

    def bad_editor(_prompt: str) -> dict:
        return {
            "title": "Incomplete fixture proposal", "problem": "A sufficiently long problem statement.", "gap": "A sufficiently long gap statement.", "idea": "A sufficiently long idea statement.",
            "method": ["Do a thing."], "validation": ["Compare it."],
            "risks": [], "unknowns": ["No evidence."],
            "claims": [{"section": "problem", "text": "Unsupported claim", "evidence_ids": ["ev-invalid"]}],
        }
    runner = _p3_runner(workspace, editor=bad_editor)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["proposal_status"] == "incomplete"
        assert result["review"] == "incomplete"
        proposal = runner.db.fetchone("SELECT status FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        assert proposal["status"] == "incomplete"
        review = runner.db.fetchone("SELECT verdict,findings FROM reviews WHERE target_kind='p3_proposal' "
                                    "ORDER BY rowid DESC LIMIT 1")
        assert review["verdict"] == "incomplete"
        assert "r1_blocked" in review["findings"]
    finally:
        runner.close()


def test_p3_cli_read_commands(tmp_path, capsys):
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    capsys.readouterr()
    for command in ("status", "show", "review", "tree", "ledger", "claims", "sources", "rubrics"):
        assert p3_main([command, "--workspace", str(workspace)]) == 0
    assert p3_main(["export", "--workspace", str(workspace)]) == 0
    output = capsys.readouterr().out
    assert "evidence" in output or "calls" in output


def test_p3_cli_run_fake(tmp_path, capsys):
    workspace = _p2_workspace(tmp_path)
    code = p3_main(["run", "--workspace", str(workspace), "--mode", "fake"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "done"
    assert (workspace / "proposal.md").exists()


def test_p3_rejected_review_is_preserved(tmp_path):
    workspace = _p2_workspace(tmp_path)
    def reject(_prompt: str) -> dict:
        value = heuristic_final_review("")
        value.update({"verdict": "rejected", "scores": {"readability": 2, "traceability": 2,
                      "grounding": 2, "falsifiability": 2},
                      "findings": [{"code": "INSUFFICIENT_TRACE", "message": "fixture rejects"}],
                      "reason": "fixture rejection"})
        return value
    runner = _p3_runner(workspace, reviewer=reject)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["proposal_status"] == "rejected"
        assert result["review"] == "rejected"
        assert (workspace / "proposal.md").exists()
    finally:
        runner.close()


def test_p3_requires_p2_artifacts(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    Database(workspace / "research.db").close()
    with pytest.raises(FrameworkError) as error:
        P3Runner(workspace, mode="fake")
    assert error.value.code == "p2_artifact_missing"


def test_p3_revision_and_re_review(tmp_path):
    workspace = _p2_workspace(tmp_path)
    calls = {"n": 0}
    def first_bad_then_good(prompt: str) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "title": "Incomplete fixture proposal",
                "problem": "A sufficiently long problem statement.",
                "gap": "A sufficiently long gap statement.",
                "idea": "A sufficiently long idea statement.",
                "method": ["Do a thing."], "validation": ["Compare it."],
                "risks": [], "unknowns": ["No evidence."],
                "claims": [{"section": "problem", "text": "Unsupported claim", "evidence_ids": ["ev-invalid"]}],
            }
        return heuristic_editor(prompt)
    runner = _p3_runner(workspace, editor=first_bad_then_good)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["proposal_status"] == "accepted_with_limits"
        assert result["review"] == "accepted_with_limits"
        assert result["revisions"] == 1
        assert runner.db.fetchone("SELECT COUNT(*) n FROM p3_revisions")["n"] == 1
        assert calls["n"] == 2
    finally:
        runner.close()


def test_p3_proposal_hash_detects_edit(tmp_path, capsys):
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    capsys.readouterr()
    assert p3_main(["status", "--workspace", str(workspace)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["hash_match"] is True
    with (workspace / "proposal.md").open("a", encoding="utf-8") as handle:
        handle.write("\nmanual edit\n")
    assert p3_main(["status", "--workspace", str(workspace)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["hash_match"] is False


def test_p3_constructor_preserves_unbound_historical_work(tmp_path):
    workspace = _p2_workspace(tmp_path)
    db = Database(workspace / "research.db")
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,started_at) "
               "VALUES(?,?,?,?,?,?,?,?)",
               ("job-stale", "p3", "p3_editor", "p3", "running", "{}", now(), now()))
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,"
               "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("call-stale", "job-stale", "p3_editor", "live", "deepseek", "dispatching", 1, 0, 55, now(), now()))
    db.conn.commit()
    db.close()
    runner = P3Runner(workspace, mode="fake", editor_client=FixtureJsonClient(p3_editor=heuristic_editor),
                      reviewer_client=FixtureJsonClient(p3_final_review=heuristic_final_review))
    try:
        job = runner.db.fetchone("SELECT status FROM jobs WHERE job_id='job-stale'")
        call = runner.db.fetchone("SELECT phase,held_microusd FROM calls WHERE call_id='call-stale'")
        assert job["status"] == "running"
        assert call["phase"] == "dispatching"
        assert call["held_microusd"] == 55
    finally:
        runner.close()
