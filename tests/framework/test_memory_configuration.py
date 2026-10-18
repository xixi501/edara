"""Only newly enabled configurations change memory/context behavior."""
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.memory import MEMORY_CONTRACT
from edara.framework.profiles.live import preview, settings
from test_live_execution import live_workspace
from test_live_profile import PARSER, public_case
from test_live_provider import config


def test_new_preview_freezes_memory_but_absent_legacy_field_stays_absent():
    value = preview(public_case(), config().models, PARSER)["config"]
    assert value["memory_contract"] == MEMORY_CONTRACT
    assert settings(value, PARSER)["memory_contract"] == MEMORY_CONTRACT
    legacy = {key: item for key, item in value.items() if key != "memory_contract"}
    restored = LiveRunConfig.model_validate(legacy)
    assert restored.memory_contract is None
    assert restored.model_dump(mode="json") == legacy
    assert "memory_contract" not in settings(restored, PARSER)


def test_explicit_memory_run_grants_read_tools_without_initializing_store(tmp_path, monkeypatch):
    repo, frozen, _ = live_workspace(tmp_path, monkeypatch, memory_contract=MEMORY_CONTRACT)
    assert frozen.memory_contract == MEMORY_CONTRACT
    assert {"search_memory", "read_memory"} <= set(repo.root_task().allowed_capabilities)
    assert "read_working_history" not in repo.root_task().allowed_capabilities
    assert not (repo.workspace.root / "memory.sqlite").exists()


def test_legacy_run_keeps_policy_capabilities_and_creates_no_store(tmp_path, monkeypatch):
    repo, frozen, _ = live_workspace(tmp_path, monkeypatch)
    assert frozen.memory_contract is None
    assert not {"search_memory", "read_memory", "read_working_history"} & set(repo.root_task().allowed_capabilities)
    assert not (repo.workspace.root / "memory.sqlite").exists()
