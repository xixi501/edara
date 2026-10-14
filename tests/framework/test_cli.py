import json

import pytest

from edara.framework import cli


def initialize(tmp_path, capsys):
    root = tmp_path / "workspace"
    args = ["--workspace", str(root)]
    assert cli.main(["workspace-init", *args, "--campaign", "science"]) == 0
    assert json.loads(capsys.readouterr().out)["workspace"]["schema_version"] == "edara.framework-workspace/v6"
    return root, args


def test_cli_demo_status_and_resume(tmp_path, capsys):
    root, args = initialize(tmp_path, capsys)
    assert cli.main(["demo", *args, "--campaign", "science", "--profile", "supplement_supported"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert [(r["draft"]["action"], r["draft"]["role"]) for r in original["decisions"]] == [
        ("dispatch", "evidence"), ("dispatch", "design"), ("stop", None)]
    assert original["review_status"] == "not_reviewed"
    assert original["scientific_acceptance"] is False
    assert original["actual_paid_cost_microusd"] == 0
    assert any(row["cost_microusd"] > 0 for row in original["calls"])
    run_args = [*args, "--run-id", original["run_id"]]
    assert cli.main(["status", *run_args]) == 0
    status = json.loads(capsys.readouterr().out)
    assert "execution" not in status
    assert status["calls"] == original["calls"]
    assert cli.main(["resume", *run_args]) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["calls"] == original["calls"]
    assert resumed["decisions"] == original["decisions"]
    assert resumed["receipts"] == original["receipts"]
    assert cli.main(["workspace-init", *args, "--campaign", "science"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "workspace_exists"


def test_cli_pause_before_first_send_and_resume(tmp_path, capsys):
    from edara.framework.storage.workspace import Workspace
    root, args = initialize(tmp_path, capsys)
    repository = Workspace(root).create_run("supported", "science")
    run_args = [*args, "--run-id", repository.run_id]
    assert cli.main(["pause", *run_args]) == 0
    paused = json.loads(capsys.readouterr().out)
    assert paused["observation"]["paused"] is True
    assert not paused["calls"]
    assert cli.main(["resume", *run_args]) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["observation"]["paused"] is False
    assert resumed["observation"]["stopped"] is True
    assert resumed["receipts"]


def test_cli_campaign_add_preserves_existing_limit(tmp_path, capsys):
    _, args = initialize(tmp_path, capsys)
    assert cli.main(["campaign-add", *args, "--campaign", "second", "--limit-microusd", "100"]) == 0
    assert json.loads(capsys.readouterr().out)["limit_microusd"] == 100
    assert cli.main(["campaign-add", *args, "--campaign", "second", "--limit-microusd", "200"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "identity_conflict"


@pytest.mark.parametrize("args", [
    ["demo", "--profile", "supported"],
    ["demo", "--workspace", "unused", "--campaign", "science"],
    ["demo", "--workspace", "unused", "--campaign", "science", "--profile", "unknown"],
    ["status", "--workspace", "unused", "--run-id", "unused", "--provider", "unconfigured"],
    ["workspace-init", "--workspace", "unused", "--campaign", "science", "--limit-microusd", "-1"],
    ["demo", "--run-dir", "unused", "--profile", "supported"],
])
def test_cli_requires_explicit_fake_workspace_inputs(args, capsys):
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


def test_cli_source_gate_keeps_status_available(tmp_path, capsys, monkeypatch):
    from edara.framework.storage import run_repository
    _, args = initialize(tmp_path, capsys)
    assert cli.main(["demo", *args, "--campaign", "science", "--profile", "supported"]) == 0
    original = json.loads(capsys.readouterr().out)
    run_args = [*args, "--run-id", original["run_id"]]
    monkeypatch.setattr(run_repository, "source_version", lambda: "different-source")
    assert cli.main(["resume", *run_args]) == 1
    failure = json.loads(capsys.readouterr().err)
    assert failure["error"]["code"] == "source_version_mismatch"
    assert failure["calls"] == original["calls"]
    assert cli.main(["status", *run_args]) == 0
    assert json.loads(capsys.readouterr().out)["calls"] == original["calls"]


def test_cli_status_does_not_construct_backend(tmp_path, capsys, monkeypatch):
    from edara.framework.experiments import service
    from edara.framework.storage.workspace import Workspace
    root, args = initialize(tmp_path, capsys)
    repository = Workspace(root).create_run("supported", "science")
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    def forbidden(*args, **kwargs):
        raise AssertionError("status must not open an experiment backend")
    monkeypatch.setattr(service, "JobService", forbidden)
    assert cli.main(["status", *args, "--run-id", repository.run_id]) == 0
    assert not json.loads(capsys.readouterr().out)["calls"]
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_cli_missing_and_legacy_workspace_do_not_create_state(tmp_path, capsys):
    root = tmp_path / "missing"
    args = ["status", "--workspace", str(root), "--run-id", "0" * 32]
    assert cli.main(args) == 1
    assert "error" in json.loads(capsys.readouterr().err)
    assert not root.exists()
    root.mkdir()
    (root / "framework-run.json").write_text('{"schema_version":"edara.framework-run/v1"}')
    assert cli.main(args) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_workspace"
    assert sorted(p.name for p in root.iterdir()) == ["framework-run.json"]
