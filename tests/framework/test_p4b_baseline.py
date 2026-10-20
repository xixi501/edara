from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p4b.cli import main as p4b_main
from edara.framework.p4b.experiment import P4bExperiment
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
