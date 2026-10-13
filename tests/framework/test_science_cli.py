"""Public inspection is read-only and the local import is explicit and immutable."""
import json
from pathlib import Path
import pytest
from edara.framework import cli
from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.workspace import Workspace


def test_scientific_cli_inspects_bound_sources_without_new_calls(tmp_path, capsys):
    root = tmp_path / "workspace"
    args = ["--workspace", str(root)]
    assert cli.main(["workspace-init", *args, "--campaign", "science"]) == 0
    capsys.readouterr()
    assert cli.main(["demo", *args, "--campaign", "science", "--profile", "literature_supported"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scientific_quality_validated"] is False
    assert result["observation"]["stopped"]
    repo = Workspace(root).run(result["run_id"])
    count = len(result["calls"])
    inspect_args = [*args, "--run-id", repo.run_id]
    for kind in ("source", "document", "artifact", "review", "context", "gap", "focus"):
        assert cli.main(["inspect", *inspect_args, "--kind", kind]) == 0
        assert json.loads(capsys.readouterr().out)["records"]
    span = repo.inspect("document")[0]["spans"][0]
    assert cli.main(["inspect", *inspect_args, "--kind", "span", "--id", span["span_id"]]) == 0
    assert json.loads(capsys.readouterr().out)["records"]["text"]
    assert len(repo.snapshot()["calls"]) == count
    assert cli.main(["inspect", *inspect_args, "--kind", "span", "--id", "foreign-span"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "unauthorized"


def test_local_import_preserves_original_and_explicit_configuration(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("science", 10000)
    workspace.configure_account("fake")
    repo = workspace.create_run("literature_local", "science")
    original = b"%PDF-1.7\nexplicit import\n%%EOF"
    config = {"python": str(tmp_path / "parser-python"), "resources": str(tmp_path / "resources"), "resources_sha256": "a" * 64}
    repo.configure_local_input(original, "Local source", config, "A specific imported question")
    reopened = workspace.run(repo.run_id)
    from edara.framework.domain.science import BinaryBlob
    settings = reopened.runtime_settings()
    assert reopened.binary.get(BinaryBlob.model_validate(settings["local_input"]["raw"])) == original
    assert settings["providers"] == ["local"]
    assert reopened.inspect("gap")[0]["needed_fact"] == "A specific imported question"
    with pytest.raises(FrameworkError, match="cannot be replaced"):
        reopened.configure_local_input(b"%PDF-1.7\nchanged\n%%EOF", "Changed", config)


def test_local_cli_requires_explicit_parser_configuration(tmp_path, capsys):
    root = tmp_path / "workspace"
    assert cli.main(["workspace-init", "--workspace", str(root), "--campaign", "science"]) == 0
    capsys.readouterr()
    assert cli.main(["demo", "--workspace", str(root), "--campaign", "science", "--profile", "literature_local"]) == 2
    assert "parser-config" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_v2_workspace_is_not_silently_migrated(tmp_path):
    root = tmp_path / "workspace"
    workspace = Workspace.create(root)
    marker = root / "workspace.json"
    value = workspace.identity | {"schema_version": "edara.framework-workspace/v2"}
    marker.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(FrameworkError, match="v3"):
        Workspace(root)
