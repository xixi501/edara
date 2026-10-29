from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p3.rubrics import RubricRegistry
from edara.framework.p4a.cli import main as p4a_main
from edara.framework.p4a.experiment import P4aExperiment
from edara.framework.p4a.fake import heuristic_judge
from tests.framework.test_p3_slice import _p2_workspace, _p3_runner


def _p3_workspace(tmp_path: Path) -> Path:
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    return workspace


def test_p4a_candidate_activates_only_in_sandbox(tmp_path):
    workspace = _p3_workspace(tmp_path)
    experiment = P4aExperiment(workspace, FixtureJsonClient(p4a_judge=heuristic_judge))
    try:
        report = experiment.run()
        assert report["status"] == "v2_activated_in_sandbox"
        assert report["v1_criteria"] == 14
        assert report["v2_criteria"] == 15
        assert report["v2_weak"] > report["v1_weak"]
        assert report["human_eval"] == "deferred"
        assert report["default_rubric"] == "v1"
        assert report["sandbox_rubric"] == report["v2_version"]
        assert (workspace / "p4a_rubric_report.md").exists()
        assert (workspace / "p4a_rubric_report.json").exists()
        registry = RubricRegistry(experiment.db)
        assert registry.active("default")["version"] == "v1"
        assert registry.active("sandbox")["version"] == report["v2_version"]
        assert experiment.db.fetchone("SELECT COUNT(*) n FROM p4a_variants")["n"] == 6
        assert experiment.db.fetchone("SELECT COUNT(*) n FROM p4a_judgments")["n"] == 12
    finally:
        experiment.close()


def test_p4a_cli_report_and_rubrics(tmp_path, capsys):
    workspace = _p3_workspace(tmp_path)
    assert p4a_main(["run", "--workspace", str(workspace), "--mode", "fake"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "v2_activated_in_sandbox"
    assert p4a_main(["status", "--workspace", str(workspace)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["variants"] == 6
    assert status["judgments"] == 12
    assert p4a_main(["report", "--workspace", str(workspace)]) == 0
    assert p4a_main(["rubrics", "--workspace", str(workspace)]) == 0


def test_p4a_v3_candidate_supported_without_default_change(tmp_path):
    workspace = _p3_workspace(tmp_path)
    experiment = P4aExperiment(workspace, FixtureJsonClient(p4a_judge=heuristic_judge), candidate="v3")
    try:
        report = experiment.run()
        assert report["candidate"] == "v3"
        assert report["v2_criteria"] == 17
        assert report["default_rubric"] == "v1"
        assert (workspace / "p4a_rubric_report_v3.md").exists()
    finally:
        experiment.close()
