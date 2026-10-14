"""Public proposal entry and inspection do not manufacture scientific completion."""
import json

import pytest

from edara.framework import cli
from edara.framework.domain.contracts import FrameworkError
from edara.framework.profiles.proposal import PROPOSAL_PROFILES
from edara.framework.storage.workspace import Workspace


def test_cli_lists_every_public_proposal_profile():
    assert set(PROPOSAL_PROFILES) <= set(cli.PROFILES)
    for profile in PROPOSAL_PROFILES:
        args = cli._parser().parse_args(["demo", "--workspace", "outside", "--campaign", "shared", "--profile", profile])
        assert args.profile == profile and args.provider == "fake"


def test_proposal_inspection_and_terminal_resume_make_no_new_calls(tmp_path, capsys):
    root = tmp_path / "workspace"
    args = ["--workspace", str(root)]
    assert cli.main(["workspace-init", *args, "--campaign", "proposal"]) == 0
    assert json.loads(capsys.readouterr().out)["workspace"]["schema_version"] == "edara.framework-workspace/v4"
    assert cli.main(["demo", *args, "--campaign", "proposal", "--profile", "proposal_unknown"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["experiment_status"] == "not_run"
    manifest = result["observation"]["research"][0]["proposal"]["manifest"]
    assert manifest["status"] == "accepted" and manifest["validation_obligations"]
    repo = Workspace(root).run(result["run_id"])
    before = repo.snapshot()
    inspect_args = [*args, "--run-id", repo.run_id]
    for kind in ("proposal", "candidate", "comparison", "selection", "revision", "dependency", "invalidation"):
        assert cli.main(["inspect", *inspect_args, "--kind", kind]) == 0
        records = json.loads(capsys.readouterr().out)
        assert records["run_id"] == repo.run_id and records["kind"] == kind
    assert cli.main(["status", *inspect_args]) == 0
    capsys.readouterr()
    assert cli.main(["resume", *inspect_args]) == 0
    capsys.readouterr()
    assert repo.snapshot() == before
    assert cli.main(["inspect", *inspect_args, "--kind", "candidate", "--id", "foreign-candidate"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "unauthorized"


def test_old_frozen_workspace_cannot_be_silently_reinterpreted(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    marker = workspace.root / "workspace.json"
    value = workspace.identity | {"schema_version": "edara.framework-workspace/v3"}
    marker.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(FrameworkError, match="v4"):
        Workspace(workspace.root)
    assert json.loads(marker.read_text(encoding="utf-8"))["schema_version"] == "edara.framework-workspace/v3"
