"""CLI integration contracts, without real files, model credentials or parsing."""
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from edara.framework import cli
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.materials import MaterialProtocol
from edara.framework.profiles.live import preview, settings
from edara.framework.storage.science_sources import digest
from test_live_profile import public_case, PARSER
from test_live_provider import config


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from edara.framework.storage import live_repository
    public = public_case()
    configuration = LiveRunConfig(case_id=public["case_id"], public_case=public,
        public_case_sha256=digest(public), seed_sources=tuple(public["references"]), models=config().models,
        material_protocol=MaterialProtocol(initial_materials="user_provided", supplemental_search=True,
                                           required_reference_ids=tuple(row["reference_id"] for row in public["references"])))
    path, parser_path, papers_path = [tmp_path / name for name in ("config.json", "parser.json", "papers.json")]
    path.write_text(configuration.model_dump_json(), encoding="utf-8")
    parser_path.write_text(json.dumps(PARSER), encoding="utf-8")
    papers_path.write_text("{}", encoding="utf-8")
    events = []
    def readiness(c, p):
        events.append("configuration_checked")
        return {"status": "ready", "missing": [], "settings": settings(c, p)}
    monkeypatch.setattr(live_repository, "validate_live_configuration", readiness)
    module = ModuleType("edara.framework.storage.user_materials")
    def papers(manifest, frozen):
        events.append("papers_checked")
        assert frozen == configuration
        return {"status": "ready" if manifest else "not_ready", "missing": [] if manifest else [{"reason": "papers_manifest_required"}],
                "papers": [{"reference_id": "seed-1", "sha256": "a" * 64}] if manifest else [], "fingerprint": "b" * 64 if manifest else None}
    module.preview_papers = papers
    monkeypatch.setitem(sys.modules, module.__name__, module)
    args = ["--config", str(path), "--parser-config", str(parser_path)]
    return SimpleNamespace(config=configuration, config_path=path, papers=papers_path, events=events, module=module, args=args)


def test_preview_checks_local_materials_without_parse_credentials_or_run(setup, capsys, monkeypatch):
    from edara.framework.storage import live_repository
    monkeypatch.setattr(live_repository, "create_live_run", lambda *a: pytest.fail("Preview cannot create a run"))
    setup.module.prepare_user_materials = lambda *a: pytest.fail("Preview cannot parse PDFs")
    assert cli.main(["live-preview", *setup.args, "--papers-manifest", str(setup.papers)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert setup.events == ["configuration_checked", "papers_checked"]
    assert result["status"] == result["technical_status"] == "ready"
    assert result["launch_status"] == "awaiting_live_authorization"
    assert result["authorization"]["launch_authorized"] is False
    assert result["completion_cost_estimate_microusd"] is None
    assert result["budget"]["kind"] == "hard_caps_not_estimates"
    assert str(setup.papers) not in json.dumps(result)
    assert result["settings"]["material_coverage_required"] is True


def test_missing_manifest_is_not_ready_before_create(setup, capsys, monkeypatch):
    from edara.framework.storage import live_repository
    monkeypatch.setattr(live_repository, "create_live_run", lambda *a: pytest.fail("Missing material cannot start a run"))
    assert cli.main(["live-preview", *setup.args]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["technical_status"] == "not_ready" and result["missing"][0]["reason"] == "papers_manifest_required"


def test_manifest_cannot_silently_relabel_retrieval_protocol(setup, capsys):
    changed = setup.config.model_copy(update={"material_protocol": MaterialProtocol()})
    setup.config_path.write_text(changed.model_dump_json(), encoding="utf-8")
    assert cli.main(["live-preview", *setup.args, "--papers-manifest", str(setup.papers)]) == 2
    result = json.loads(capsys.readouterr().err)
    assert "user_provided" in result["error"]["message"]
    assert setup.events == ["configuration_checked"]


@pytest.mark.parametrize("prepared", ["ready", "not_ready"])
def test_live_run_prepares_materials_before_first_model(setup, monkeypatch, capsys, tmp_path, prepared):
    from edara.framework.storage import live_repository, workspace, async_calls
    from edara.framework.runtime import host
    fake_workspace = SimpleNamespace(identity={"mode": "live"})
    repo = SimpleNamespace(workspace=fake_workspace, run_id="run-provided")
    class Workspace:
        @staticmethod
        def create(*args, **kwargs):
            setup.events.append("workspace_created")
            return fake_workspace
    monkeypatch.setattr(workspace, "Workspace", Workspace)
    def create(*args):
        setup.events.append("run_created")
        return repo
    monkeypatch.setattr(live_repository, "create_live_run", create)
    def prepare(actual, manifest):
        assert actual is repo and manifest == setup.papers
        setup.events.append("materials_prepared")
        return {"status": prepared, "missing": [], "items": []}
    setup.module.prepare_user_materials = prepare
    async def run(*args):
        assert setup.events[-1] == "materials_prepared"
        setup.events.append("model_started")
        return {"run_id": repo.run_id, "calls": []}
    monkeypatch.setattr(host, "run", run)
    monkeypatch.setattr(async_calls, "AsyncCalls", lambda actual: object())
    for model in setup.config.models.values():
        monkeypatch.setenv(model.credential_env, "test-only-fixture")
    code = cli.main(["live-run", *setup.args, "--papers-manifest", str(setup.papers),
                     "--workspace", str(tmp_path / "new-workspace"), "--campaign", "approved-fixture"])
    result = json.loads(capsys.readouterr().out)
    assert code == (0 if prepared == "ready" else 3)
    assert ("model_started" in setup.events) == (prepared == "ready")
    assert result["run_id"] == "run-provided"


def test_fixed_material_settings_disable_search_without_changing_public_case():
    public = public_case()
    protocol = MaterialProtocol(initial_materials="user_provided", supplemental_search=False,
                                required_reference_ids=("seed-1",))
    result = preview(public, config().models, PARSER, material_protocol=protocol.model_dump(mode="json"))
    assert result["status"] == "ready"
    assert result["settings"]["providers"] == []
    assert result["settings"]["material_protocol"] == protocol.model_dump(mode="json")
    assert result["config"]["public_case"] == public
    assert result["config"]["public_case_sha256"] == digest(public)
    assert result["authorization"]["launch_authorized"] is False


@pytest.mark.parametrize("prepared", ["ready", "not_ready"])
def test_resume_prepares_original_imports_before_unpause_or_model(setup, monkeypatch, capsys, tmp_path, prepared):
    from edara.framework.storage import workspace, async_calls
    from edara.framework.runtime import host
    from edara.framework.experiments import service
    fake_workspace = SimpleNamespace(identity={"mode": "live"})
    repo = SimpleNamespace(workspace=fake_workspace, run_id="existing-provided",
        live_config=lambda: setup.config,
        verify_source_version=lambda: setup.events.append("version_checked"),
        pause=lambda value: setup.events.append("unpaused"))
    class Workspace:
        def __init__(self, path): pass
        def run(self, identity):
            assert identity == repo.run_id
            return repo
    monkeypatch.setattr(workspace, "Workspace", Workspace)
    def prepare(actual, manifest=None):
        assert actual is repo and manifest is None
        setup.events.append("original_imports_prepared")
        return {"status": prepared, "items": [], "missing": []}
    setup.module.prepare_user_materials = prepare
    async def run(*args, **kwargs):
        assert setup.events[-1] == "unpaused"
        setup.events.append("model_started")
        return {"calls": [], "run_id": repo.run_id}
    monkeypatch.setattr(host, "run", run)
    monkeypatch.setattr(async_calls, "AsyncCalls", lambda actual: object())
    monkeypatch.setattr(service, "JobService", lambda actual: SimpleNamespace(backend=None))
    result = cli.main(["resume", "--workspace", str(tmp_path / "workspace"), "--run-id", repo.run_id, "--provider", "live"])
    assert result == (0 if prepared == "ready" else 3)
    assert ("model_started" in setup.events) == (prepared == "ready")
    assert ("unpaused" in setup.events) == (prepared == "ready")
    assert json.loads(capsys.readouterr().out)["run_id"] == repo.run_id
