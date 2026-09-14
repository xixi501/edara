from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from edara.agent import runtime
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_proposal_state import PROPOSAL_CODECS
from edara.agent.proposal_contracts import (
    build_complete_experiment_plan,
    compile_complete_execution_card,
)
from edara.agent.proposal_skills import ExperimentResourceCapabilityPack
from edara.agent.resource_supply import (
    CODEC as RESOURCE_SUPPLY_CODEC,
    register_resource,
    resource_supply_catalog,
    validate_supply_transition,
)
from edara.agent.run_control import CONTROL_CODECS, CONTROL_SCHEMA, validate_control
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import (
    AgentStateStoreV2,
    CommitBatch,
    ObjectCodec,
    StateRef,
    StateStoreError,
    StateUpdate,
    digest,
)
from edara.agent.task_state import CAPSULE_SCHEMA
from proposal_fixture import (
    MemoryWorkspace,
    _complete_base_artifacts,
    _complete_experiment_payload,
    _digest,
)


def _card(workspace, assets):
    base = _complete_base_artifacts(workspace)
    payload = _complete_experiment_payload()
    payload["assets"] = assets
    plan = build_complete_experiment_plan(
        candidate_sha256=_digest(base["candidate"]),
        method_sha256=_digest(base["method"]),
        **payload,
    )
    card = compile_complete_execution_card(
        candidate_sha256=_digest(base["candidate"]),
        method_sha256=_digest(base["method"]),
        evidence_view_sha256=_digest(base["view"]),
        experiment_plan=plan,
    )
    return card, workspace.write_json(card)["sha256"]


def _store(tmp_path, monkeypatch, *, resource_root, max_asset_bytes=1024):
    from edara.agent import resource_supply

    codecs = (
        *PROPOSAL_CODECS,
        RESOURCE_SUPPLY_CODEC,
        ObjectCodec("run_capsule", CAPSULE_SCHEMA, lambda value: value, "bytes"),
        CONTROL_CODECS[0],
    )
    store = AgentStateStoreV2.create(
        tmp_path / "store",
        codecs=codecs,
        validators={"resource_supply": validate_supply_transition},
        source_manifest={"fixture": "resource-supply"},
    )
    config_ref = store.put_blob(
        "run_capsule",
        CAPSULE_SCHEMA,
        canonical_json_bytes(
            {
                "experiment": {
                    "resource_root": str(resource_root),
                    "max_asset_bytes": max_asset_bytes,
                }
            }
        ),
    )
    monkeypatch.setattr(
        resource_supply,
        "read_task_root",
        lambda view: {"config_capsule": config_ref.as_dict()},
    )
    monkeypatch.setattr(
        runtime,
        "local_directory",
        lambda value, must_exist=True: Path(value),
    )
    control_body = {
        "schema_version": CONTROL_SCHEMA,
        "source_state_ref": store.head().as_dict(),
        "previous_ref": None,
        "created_at": "2026-09-14T00:00:00Z",
        "status": "paused",
        "reason_code": "resources_pending",
        "turn_id": None,
        "completion_ref": None,
    }
    control = validate_control(
        {**control_body, "control_id": "control-" + digest(control_body)}
    )
    control_ref = store.put_object("run_control", control)
    store.commit(
        store.head(),
        CommitBatch(
            (
                StateUpdate("run_control", "current", control_ref),
                StateUpdate("control_events", control["control_id"], control_ref),
                StateUpdate("run_capsules", config_ref.sha256, config_ref),
            ),
            reason="fixture_paused",
        ),
    )
    return store


def _prepare(workspace, resource_root, card_sha, source_state_ref, supplied_resources=None):
    skill = ExperimentResourceCapabilityPack(
        workspace,
        resource_root,
        supplied_resources=supplied_resources,
    ).skills()[0]
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=source_state_ref,
        plan_node_id="resource-supply-test",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs={"execution_card_sha256": card_sha},
        created_at="2026-09-14T00:00:01Z",
    )
    return skill.execute(invocation)


def test_paused_supply_is_rechecked_after_new_process_without_rewriting_history(tmp_path, monkeypatch):
    content = b"fixed user supplied resource"
    source = tmp_path / "provided.bin"
    source.write_bytes(content)
    wrong = tmp_path / "wrong.bin"
    wrong.write_bytes(b"different bytes")
    resource_root = tmp_path / "resources"
    workspace = MemoryWorkspace()
    assets = [
        {
            "asset_id": "provided-data",
            "role": "dataset",
            "origin": "local",
            "identity": "user supplied fixture",
            "version": "v1",
            "locator": None,
            "expected_sha256": hashlib.sha256(content).hexdigest(),
            "required": True,
        }
    ]
    card, card_sha = _card(workspace, assets)
    store = _store(
        tmp_path,
        monkeypatch,
        resource_root=resource_root,
    )
    try:
        card_ref = store.put_object("research_artifact", card)
        store.commit(
            store.head(),
            CommitBatch(
                (StateUpdate("research_artifacts", card_ref.sha256, card_ref),),
                reason="fixture_execution_card",
            ),
        )
        initial = _prepare(
            workspace,
            resource_root,
            card_sha,
            store.head().as_dict(),
        )
        pending = workspace.read_json(initial["outputs"]["preparation_sha256"])
        assert pending["status"] == "resources_pending"

        with pytest.raises(StateStoreError, match="differ"):
            register_resource(
                store,
                execution_card_sha256=card_sha,
                asset_id="provided-data",
                file=wrong,
                source_note="wrong bytes",
            )
        assert store.head().sequence == 2

        result = register_resource(
            store,
            execution_card_sha256=card_sha,
            asset_id="provided-data",
            file=source,
            source_note="local fixture supplied by the user",
        )
        assert result["registered"] is True
        assert result["resource_status"] == "awaiting_resource_recheck"
        supplied_sequence = store.head().sequence
    finally:
        store.close()

    with AgentStateStoreV2.open(
        tmp_path / "store",
        codecs=(
            *PROPOSAL_CODECS,
            RESOURCE_SUPPLY_CODEC,
            ObjectCodec("run_capsule", CAPSULE_SCHEMA, lambda value: value, "bytes"),
            CONTROL_CODECS[0],
        ),
        validators={"resource_supply": validate_supply_transition},
    ) as reopened:
        assert reopened.head().sequence == supplied_sequence
        assert set(resource_supply_catalog(reopened.view(), card_sha)) == {"provided-data"}
        ready = _prepare(
            workspace,
            resource_root,
            card_sha,
            reopened.head().as_dict(),
            lambda digest, source_ref: resource_supply_catalog(
                reopened.view(StateRef.parse(source_ref)),
                digest,
            ),
        )
        preparation = workspace.read_json(ready["outputs"]["preparation_sha256"])
        assert ready["outputs"]["ready_for_coding"] is True
        assert preparation["status"] == "ready_for_coding"
        assert preparation["items"][0]["status"] == "reused"
        assert preparation["items"][0]["sha256"] == hashlib.sha256(content).hexdigest()
        assert pending["status"] == "resources_pending"


def test_supply_catalog_excludes_tampered_registered_file(tmp_path, monkeypatch):
    content = b"immutable registered bytes"
    source = tmp_path / "provided.bin"
    source.write_bytes(content)
    resource_root = tmp_path / "resources"
    workspace = MemoryWorkspace()
    assets = [
        {
            "asset_id": "provided-data",
            "role": "dataset",
            "origin": "local",
            "identity": "user supplied fixture",
            "version": "v1",
            "locator": None,
            "expected_sha256": hashlib.sha256(content).hexdigest(),
            "required": True,
        }
    ]
    card, card_sha = _card(workspace, assets)
    with _store(
        tmp_path,
        monkeypatch,
        resource_root=resource_root,
    ) as store:
        card_ref = store.put_object("research_artifact", card)
        store.commit(
            store.head(),
            CommitBatch(
                (StateUpdate("research_artifacts", card_ref.sha256, card_ref),),
                reason="fixture_execution_card",
            ),
        )
        result = register_resource(
            store,
            execution_card_sha256=card_sha,
            asset_id="provided-data",
            file=source,
            source_note="local fixture supplied by the user",
        )
        retained = Path(result["supply"]["local_path"])
        retained.write_bytes(b"tampered")
        assert resource_supply_catalog(store.view(), card_sha) == {}


def test_cli_exposes_resource_supply_entry():
    from edara.agent import cli

    args = cli.parser().parse_args(
        [
            "supply-resource",
            "--run-dir",
            "D:/run",
            "--execution-card-sha256",
            "a" * 64,
            "--asset-id",
            "provided-data",
            "--file",
            "D:/provided.bin",
            "--source-note",
            "local fixture",
        ]
    )
    assert args.command == "supply-resource"
    assert args.asset_id == "provided-data"
