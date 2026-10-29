from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p4b.cli import main as p4b_main
from edara.framework.p4b.experiment import P4bExperiment
from edara.framework.p4b.multitopic import MultiTopicRunner, load_topics
from edara.framework.p4b.fake import heuristic_generate, heuristic_judge
from tests.framework.test_p3_slice import _p2_workspace, _p3_runner


def _p3_workspace(tmp_path: Path) -> Path:
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    return workspace


def test_p4b_compares_three_baselines(tmp_path):
    workspace = _p3_workspace(tmp_path)
    experiment = P4bExperiment(workspace, generator_client=FixtureJsonClient(p4b_generate=heuristic_generate),
                               judge_client=FixtureJsonClient(p4b_judge=heuristic_judge), repeats=3)
    try:
        report = experiment.run()
        assert report["status"] == "evaluated"
        assert report["verdict"] == "provisional_positive"
        assert report["repeats"] == 3
        assert len(report["judgments"]) == 9
        assert set(report["summary"]) == {"B1", "B2", "B3"}
        assert report["summary"]["B1"]["wins"] == 2
        assert report["summary"]["B1"]["losses"] == 1
        assert report["structures"]["EDARA"]["claims_with_evidence"] == 3
        assert (workspace / "p4b_baseline_report.md").exists()
        assert (workspace / "p4b_baseline_report.json").exists()
    finally:
        experiment.close()


def test_p4b_cli_fake_status_report(tmp_path, capsys):
    workspace = _p3_workspace(tmp_path)
    assert p4b_main(["run", "--workspace", str(workspace), "--mode", "fake", "--repeats", "2"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "evaluated"
    assert p4b_main(["status", "--workspace", str(workspace)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["proposals"] == 4
    assert status["judgments"] == 6
    assert p4b_main(["report", "--workspace", str(workspace)]) == 0


def test_p4b_multitopic_aggregates_real_workspaces(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = _p3_workspace(tmp_path / "a")
    second = _p3_workspace(tmp_path / "b")
    manifest = tmp_path / "topics.json"
    manifest.write_text(json.dumps({"topics": [
        {"name": "topic-a", "workspace": str(first)},
        {"name": "topic-b", "workspace": str(second)},
    ]}), encoding="utf-8")
    topics = load_topics(manifest)
    runner = MultiTopicRunner(
        topics,
        client_factory=lambda _workspace: (
            FixtureJsonClient(p4b_generate=heuristic_generate),
            FixtureJsonClient(p4b_judge=heuristic_judge)),
        repeats=2, output_dir=tmp_path / "out")
    report = runner.run()
    assert report["overall"]["topics"] == 2
    assert len(report["topics"]) == 2
    assert report["overall"]["by_baseline"]["B1"]["n"] == 4
    assert (tmp_path / "out" / "p4b_multitopic_report.md").exists()
    assert (tmp_path / "out" / "p4b_multitopic_report.json").exists()


def test_p4b_multitopic_cli(tmp_path, capsys):
    (tmp_path / "a").mkdir()
    workspace = _p3_workspace(tmp_path / "a")
    manifest = tmp_path / "topics.json"
    manifest.write_text(json.dumps({"topics": [{"name": "topic-a", "workspace": str(workspace)}]}), encoding="utf-8")
    code = p4b_main(["multitopic", "--topics", str(manifest), "--mode", "fake",
                     "--repeats", "1", "--output-dir", str(tmp_path / "out")])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["overall"]["topics"] == 1
    assert (tmp_path / "out" / "p4b_multitopic_report.json").exists()
