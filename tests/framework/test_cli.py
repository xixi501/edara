import json

import pytest

from edara.framework import cli


def test_cli_demo_status_and_resume(tmp_path, capsys):
    root = tmp_path / "run"
    args = ["--run-dir", str(root)]
    assert cli.main(["demo", *args, "--profile", "supplement_supported"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert [row["action"] for row in original["delivery"]["decisions"]] == [
        "supplement", "design", "stop"]
    assert original["delivery"]["review_status"] == "not_reviewed"
    assert original["delivery"]["experiment_status"] == "not_run"
    assert original["delivery"]["scientific_acceptance"] is False
    assert original["calls"]
    assert cli.main(["status", *args]) == 0
    assert json.loads(capsys.readouterr().out) == original
    assert cli.main(["resume", *args]) == 0
    assert json.loads(capsys.readouterr().out) == original
    assert cli.main(["demo", *args, "--profile", "supported"]) == 1
    assert "error" in json.loads(capsys.readouterr().err)
    assert cli.main(["status", *args]) == 0
    assert json.loads(capsys.readouterr().out) == original


@pytest.mark.parametrize("args", [
    ["demo", "--profile", "supported"],
    ["demo", "--run-dir", "unused"],
    ["demo", "--run-dir", "unused", "--profile", "unknown"],
    ["status", "--run-dir", "unused", "--provider", "live"],
])
def test_cli_requires_explicit_fake_inputs(args, capsys):
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


def test_cli_source_gate_keeps_status_available(tmp_path, capsys, monkeypatch):
    root = tmp_path / "run"
    args = ["--run-dir", str(root)]
    assert cli.main(["demo", *args, "--profile", "supported"]) == 0
    original = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(cli, "source_version", lambda: "different-source")
    assert cli.main(["resume", *args]) == 1
    failure = json.loads(capsys.readouterr().err)
    assert failure["error"]["code"] == "source_version_mismatch"
    assert failure["delivery"] == original["delivery"]
    assert failure["calls"] == original["calls"]
    assert cli.main(["status", *args]) == 0
    assert json.loads(capsys.readouterr().out) == original


def test_cli_missing_run_does_not_create_state(tmp_path, capsys):
    root = tmp_path / "missing"
    assert cli.main(["status", "--run-dir", str(root)]) == 1
    assert "error" in json.loads(capsys.readouterr().err)
    assert not root.exists()
