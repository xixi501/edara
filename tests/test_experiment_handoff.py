from __future__ import annotations

import hashlib
import html
import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.experiment_resources import (
    HTTPSResourceFetcher,
    RESOURCE_PREPARE_CAPABILITY,
    resolve_resource_locator,
    validate_resource_preparation,
)
from edara.agent.experiment_cycle import (
    CODEX_MODEL,
    CODEX_REASONING_EFFORT,
    IMPLEMENTATION_SCHEMA,
    CodexCLIAdapter,
    LocalExperimentRunner,
    validate_implementation,
)
from edara.agent.execution_state import (
    EXECUTION_CODECS,
    commit_skill_execution,
    prepare_skill,
    validate_execution_transition,
)
from edara.agent.native_proposal_state import PROPOSAL_CODECS
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, validate_plan_transition
from edara.agent.proposal_contracts import (
    COMPLETE_EXECUTION_CARD_SCHEMA,
    build_complete_experiment_plan,
    compile_complete_execution_card,
    validate_complete_experiment_plan,
)
from edara.agent.proposal_skills import ExperimentResourceCapabilityPack
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.skill import SkillRegistry
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateRef
from edara.errors import ArtifactValidationError
from proposal_fixture import MemoryWorkspace, _complete_base_artifacts, _complete_experiment_payload, _digest, _execute


class FakeFetcher:
    def __init__(self, data: bytes = b"public experiment asset") -> None:
        self.data = data
        self.calls: list[str] = []

    def fetch(self, *, url, target, max_bytes):
        assert len(self.data) <= max_bytes
        self.calls.append(url)
        target.write_bytes(self.data)
        return {
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "size_bytes": len(self.data),
            "resolved_locator": url,
            "media_type": "application/octet-stream",
        }


class _Headers:
    def get_content_type(self):
        return "application/octet-stream"


class _Response(io.BytesIO):
    headers = _Headers()

    def geturl(self):
        return "https://data.example.org/final.bin"


class _NetworkTransport:
    @contextmanager
    def open(self, opener, request, *, timeout, max_bytes):
        del opener, request, timeout, max_bytes
        yield _Response(b"downloaded bytes")


def test_https_fetcher_writes_into_precreated_temporary_file(tmp_path):
    target = tmp_path / ".resource.part"
    target.touch()
    result = HTTPSResourceFetcher(_NetworkTransport()).fetch(
        url="https://data.example.org/source.bin",
        target=target,
        max_bytes=1024,
    )
    assert target.read_bytes() == b"downloaded bytes"
    assert result["sha256"] == hashlib.sha256(b"downloaded bytes").hexdigest()


def test_codex_adapter_allows_its_empty_non_git_experiment_directory(tmp_path, monkeypatch):
    executable = tmp_path / "codex.exe"
    executable.touch()
    python = tmp_path / "python.exe"
    python.touch()
    work = tmp_path / "implementation"
    observed = {}

    def run(command, **kwargs):
        observed["command"] = command
        root = Path(command[command.index("--cd") + 1])
        (root / "experiment.py").write_text("pass\n", encoding="utf-8")
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text(json.dumps({
            "status": "ready_for_review", "summary": "Ready.",
            "entrypoint": "experiment.py", "arguments": [], "metrics_path": "metrics.json",
            "correspondence": [{"step_id": "step-1", "paths": ["experiment.py"],
                                "description": "Implements the step."}],
            "checks": [],
        }), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, '{"type":"thread.started","thread_id":"fixture"}\n', "")

    monkeypatch.setattr("edara.agent.experiment_cycle.subprocess.run", run)
    digest = "a" * 64
    bundle = {
        "execution_card_sha256": digest,
        "experiment_plan_sha256": digest,
        "method_sha256": digest,
        "resource_preparation_sha256": digest,
        "execution_card": {"procedures": [{"step_id": "step-1"}]},
    }
    result = CodexCLIAdapter(executable).implement(
        work_directory=work,
        bundle=bundle,
        python_executable=python,
        source_state_ref=StateRef("fixture-run", 1, digest).as_dict(),
    )
    assert "--skip-git-repo-check" in observed["command"]
    assert "--ignore-user-config" not in observed["command"]
    assert observed["command"][:4] == [str(executable), "--ask-for-approval", "never", "exec"]
    assert result["codex"]["session_id"] == "fixture"
    assert CodexCLIAdapter._schema()["properties"]["status"]["type"] == "string"


def test_formal_runner_rejects_source_changes_after_review(tmp_path):
    root = tmp_path / "implementation"
    root.mkdir()
    script = root / "experiment.py"
    script.write_text(
        "from pathlib import Path\n"
        "Path(__file__).write_text('changed\\n', encoding='utf-8')\n"
        "Path('metrics.json').write_text('{}', encoding='utf-8')\n",
        encoding="utf-8",
    )
    raw = script.read_bytes()
    digest = "a" * 64
    body = {
        "schema_version": IMPLEMENTATION_SCHEMA,
        "source_state_ref": StateRef("fixture-run", 1, digest).as_dict(),
        "execution_card_sha256": digest,
        "experiment_plan_sha256": digest,
        "method_sha256": digest,
        "resource_preparation_sha256": digest,
        "codex": {"model": CODEX_MODEL, "reasoning_effort": CODEX_REASONING_EFFORT,
                  "session_id": "fixture", "usage": None},
        "work_directory": str(root.resolve()),
        "command": [str(Path(sys.executable).resolve()), str(script.resolve())],
        "metrics_path": "metrics.json",
        "files": [{"path": "experiment.py", "sha256": hashlib.sha256(raw).hexdigest(),
                   "size_bytes": len(raw)}],
        "correspondence": [{"step_id": "step-1", "paths": ["experiment.py"],
                            "description": "Implements the reviewed step."}],
        "checks": [],
        "status": "ready_for_review",
        "summary": "Fixture implementation.",
        "created_at": "2026-09-09T00:00:00Z",
    }
    implementation = validate_implementation({
        **body,
        "implementation_id": "experiment-implementation-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
    })
    attempt, _, stderr = LocalExperimentRunner(python_executable=Path(sys.executable)).run(
        implementation=implementation,
        review_sha256="b" * 64,
        source_state_ref=StateRef("fixture-run", 2, "c" * 64).as_dict(),
    )
    assert attempt["exit_code"] == 0
    assert attempt["status"] == "failed"
    assert b"reviewed implementation changed" in stderr


def _card(workspace: MemoryWorkspace, *, assets=None, experiment_kind="exploratory"):
    base = _complete_base_artifacts(workspace)
    payload = _complete_experiment_payload()
    payload["experiment_kind"] = experiment_kind
    if assets is not None:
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


@pytest.mark.parametrize("kind", ["exploratory", "validation", "full"])
def test_complete_card_preserves_scientific_steps_and_interpretation(kind):
    workspace = MemoryWorkspace()
    card, _ = _card(workspace, experiment_kind=kind)
    assert card["schema_version"] == COMPLETE_EXECUTION_CARD_SCHEMA
    assert card["experiment_kind"] == kind
    assert [item["step_id"] for item in card["procedures"]] == [
        "prepare-data", "run-conditions", "measure"
    ]
    assert card["procedures"][1]["parameters"] == [
        {"name": "correction_interval", "value": "2 inference steps"}
    ]
    assert card["measurements"][0]["definition"].startswith("Arithmetic mean")
    assert card["repetitions"] == 3
    assert set(card["decision_rules"]) == {"supports", "fails", "inconclusive", "stop_conditions"}


def test_complete_plan_rejects_deferred_science_and_forward_dependencies():
    workspace = MemoryWorkspace()
    base = _complete_base_artifacts(workspace)
    payload = _complete_experiment_payload()
    payload["procedures"] = deepcopy(payload["procedures"])
    payload["procedures"][0]["procedure"] = "TBD"
    with pytest.raises(ArtifactValidationError, match="defers a scientific decision"):
        build_complete_experiment_plan(
            candidate_sha256=_digest(base["candidate"]),
            method_sha256=_digest(base["method"]), **payload)

    payload = _complete_experiment_payload()
    payload["procedures"] = deepcopy(payload["procedures"])
    payload["procedures"][0]["depends_on"] = ["measure"]
    with pytest.raises(ArtifactValidationError, match="earlier unique steps"):
        build_complete_experiment_plan(
            candidate_sha256=_digest(base["candidate"]),
            method_sha256=_digest(base["method"]), **payload)


def test_complete_plan_allows_descriptive_operations_and_parameter_names():
    workspace = MemoryWorkspace()
    base = _complete_base_artifacts(workspace)
    payload = _complete_experiment_payload()
    payload["development_split"] = (
        "A development-only pilot precedes the 64 final paired generation streams."
    )
    payload["procedures"] = deepcopy(payload["procedures"])
    payload["procedures"][0]["outputs"] = []
    payload["procedures"][1]["operation"] = "run paired sampling conditions"
    payload["procedures"][1]["parameters"][0]["name"] = "correction interval (steps)"
    plan = build_complete_experiment_plan(
        candidate_sha256=_digest(base["candidate"]),
        method_sha256=_digest(base["method"]),
        **payload,
    )
    assert plan["procedures"][1]["operation"] == "run paired sampling conditions"
    assert plan["procedures"][1]["parameters"][0]["name"] == "correction interval (steps)"


def test_resource_skill_reuses_local_acquires_public_and_defers_generated(tmp_path):
    workspace = MemoryWorkspace()
    local = tmp_path / "fixture.bin"
    local.write_bytes(b"local fixture")
    remote = b"frozen public data"
    assets = [
        {"asset_id": "local-data", "role": "dataset", "origin": "local",
         "identity": "local development fixture", "version": "v1", "locator": None,
         "expected_sha256": hashlib.sha256(b"local fixture").hexdigest(), "required": True},
        {"asset_id": "public-code", "role": "code", "origin": "github",
         "identity": "frozen reference implementation", "version": "abc123",
         "locator": "https://github.com/example/project/blob/abc123/train.py",
         "expected_sha256": hashlib.sha256(remote).hexdigest(), "required": True},
        {"asset_id": "metrics-output", "role": "input", "origin": "generated",
         "identity": "metrics produced during execution", "version": None, "locator": None,
         "expected_sha256": None, "required": True},
    ]
    card, card_sha = _card(workspace, assets=assets)
    fetcher = FakeFetcher(remote)
    registry = SkillRegistry(ExperimentResourceCapabilityPack(
        workspace, tmp_path / "resources", {"local-data": local}, fetcher
    ).skills())
    result = _execute(registry.resolve(RESOURCE_PREPARE_CAPABILITY),
                      {"execution_card_sha256": card_sha})
    preparation = validate_resource_preparation(
        workspace.read_json(result["outputs"]["preparation_sha256"])
    )
    assert result["outputs"]["ready_for_coding"] is True
    assert [item["status"] for item in preparation["items"]] == [
        "reused", "acquired", "generated_during_experiment"
    ]
    assert fetcher.calls == ["https://raw.githubusercontent.com/example/project/abc123/train.py"]
    acquired = preparation["items"][1]
    assert acquired["sha256"] == hashlib.sha256(remote).hexdigest()
    assert (tmp_path / "resources" / "public-code" / acquired["sha256"]).read_bytes() == remote


def test_resource_skill_reports_user_input_and_transfer_unavailable(tmp_path):
    workspace = MemoryWorkspace()
    assets = [
        {"asset_id": "private-data", "role": "dataset", "origin": "local",
         "identity": "private labeled data", "version": "v1", "locator": None,
         "expected_sha256": None, "required": True},
        {"asset_id": "public-data", "role": "dataset", "origin": "public_https",
         "identity": "public development data", "version": "2026-01",
         "locator": "https://data.example.org/dev.json", "expected_sha256": None,
         "required": True},
    ]
    _, card_sha = _card(workspace, assets=assets)
    skill = ExperimentResourceCapabilityPack(workspace, tmp_path / "resources").skills()[0]
    result = _execute(skill, {"execution_card_sha256": card_sha})
    preparation = workspace.read_json(result["outputs"]["preparation_sha256"])
    assert result["outputs"] == {
        "preparation_sha256": result["outputs"]["preparation_sha256"],
        "ready_for_coding": False,
        "pending_count": 2,
    }
    assert [(item["status"], item["reason_code"]) for item in preparation["items"]] == [
        ("needs_user", "local_resource_not_provided"),
        ("unavailable", "download_transport_unavailable"),
    ]


def test_missing_resource_handoff_preserves_unknowns_and_bound_card(tmp_path):
    from edara.agent.experiment_resources import resource_handoff
    workspace = MemoryWorkspace()
    assets = [dict(asset_id='private-data', role='dataset', origin='local', identity='user data',
        version='v1', locator=None, expected_sha256=None, required=True)]
    card, card_sha = _card(workspace, assets=assets)
    skill = ExperimentResourceCapabilityPack(workspace, tmp_path/'resources').skills()[0]
    result = _execute(skill, {'execution_card_sha256': card_sha})
    record = workspace.read_json(result['outputs']['preparation_sha256'])
    handoff = resource_handoff(card, record)
    missing = handoff['missing_assets'][0]
    assert missing['asset'] == assets[0]
    assert missing['status'] == 'needs_user'
    assert missing['acquisition_source'] is None
    assert missing['configured_path'] is None
    assert missing['step_binding'] == 'needs_design_clarification'
    assert missing['verification']['expected_sha256'] is None
    assert handoff['resource_requirements'] == card['resource_requirements']
    assert handoff['procedures'] == card['procedures']
    different, _ = _card(workspace, assets=[dict(assets[0], version='v2')])
    with pytest.raises(ArtifactValidationError, match='bindings'):
        resource_handoff(different, record)


def test_supplied_file_can_be_rechecked_without_changing_frozen_catalog(tmp_path):
    from edara.agent.experiment_resources import resource_handoff
    workspace = MemoryWorkspace()
    content = b'fixed user supplied fixture'
    path = tmp_path/'provided.bin'
    assets = [dict(asset_id='provided-data', role='dataset', origin='local', identity='fixture',
        version='v1', locator=None, expected_sha256=hashlib.sha256(content).hexdigest(), required=True)]
    card, digest = _card(workspace, assets=assets)
    skill = ExperimentResourceCapabilityPack(workspace,tmp_path/'resources',{'provided-data':path}).skills()[0]
    def prepare():
        result = _execute(skill, {'execution_card_sha256':digest})
        return workspace.read_json(result['outputs']['preparation_sha256'])
    pending = prepare()
    handoff = resource_handoff(card,pending,local_catalog={'provided-data':path})
    assert handoff['missing_assets'][0]['configured_path'] == str(path)
    path.write_bytes(b'wrong content')
    rejected = prepare()
    assert rejected['status'] == 'resources_pending'
    assert rejected['items'][0]['reason_code'] == 'local_content_mismatch'
    path.write_bytes(content)
    ready = prepare()
    assert ready['status'] == 'ready_for_coding'
    assert ready['execution_card_sha256'] == pending['execution_card_sha256']
    assert ready['preparation_id'] != pending['preparation_id']
    assert resource_handoff(card,ready)['missing_assets'] == []
    assert pending['items'][0]['status'] == 'needs_user'


@pytest.mark.parametrize('identity,role,version,expected_sha,ready', [
    ('CPython', 'dependency', '3.13.5', None, True),
    ('Python', 'dependency', '3.13.5', None, True),
    ('numpy', 'dependency', '2.1.3', None, True),
    ('torch', 'dependency', '2.6.0+cpu', None, True),
    ('diffusers', 'dependency', '0.40.0', None, True),
    ('CPython', 'dependency', '3.12.0', None, False),
    ('CPython', 'dataset', '3.13.5', None, False),
    ('CPython', 'dependency', '3.13.5', 'a'*64, False),
])
def test_environment_resources_are_versioned_dependencies_not_fake_files(tmp_path, identity, role, version, expected_sha, ready):
    from edara.agent.experiment_resources import environment_binding, ENVIRONMENT_RESOURCE_SCHEMA
    from edara.agent.isolated_experiment import prepare_input_snapshot
    from edara.agent.store_v2 import StateStoreError
    summary = dict(schema_version='edara.execution-resource-summary/v1', probe_sha256='f'*64,
                   experiment_container={'python':'3.13.5','numpy':'2.1.3',
                       'torch':'2.6.0+cpu','diffusers':'0.40.0',
                       'safetensors':'0.8.0','pillow':'12.3.0'})
    image = 'sha256:'+'b'*64
    binding = environment_binding(summary, image)
    workspace = MemoryWorkspace()
    _, card_sha = _card(workspace, assets=[dict(asset_id='runtime', identity=identity, role=role,
        version=version, expected_sha256=expected_sha, origin='local', locator=None, required=True)])
    skill = ExperimentResourceCapabilityPack(workspace,tmp_path/'resources', environment=binding).skills()[0]
    result = _execute(skill, {'execution_card_sha256':card_sha})
    preparation = validate_resource_preparation(workspace.read_json(result['outputs']['preparation_sha256']))
    assert preparation['schema_version']==ENVIRONMENT_RESOURCE_SCHEMA
    assert result['outputs']['ready_for_coding'] is ready
    if ready:
        assert preparation['items'][0]['status']=='environment_available'
        assert preparation['items'][0]['local_path'] is None
        assert preparation['items'][0]['sha256'] is None
        assert list(prepare_input_snapshot(preparation, tmp_path/'inputs', image=image, environment=summary).iterdir())==[]
        with pytest.raises(StateStoreError, match='another experiment environment'):
            prepare_input_snapshot(preparation, tmp_path/'wrong', image='sha256:'+'c'*64, environment=summary)


def test_resource_skill_result_commits_through_native_execution(tmp_path):
    store_path = tmp_path / "store"
    codecs = (*PLAN_CODECS, *EXECUTION_CODECS, *PROPOSAL_CODECS)
    validators = {"plan": validate_plan_transition, "execution": validate_execution_transition}
    with AgentStateStoreV2.create(
        store_path,
        codecs=codecs,
        validators=validators,
        source_manifest={"fixture": "experiment resource native execution"},
    ) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[])
        card, _ = _card(MemoryWorkspace())
        card_sha = workspace.write_json(card)["sha256"]
        skill = ExperimentResourceCapabilityPack(
            workspace, tmp_path / "resources"
        ).skills()[0]
        node = {
            "node_id": "prepare-resources",
            "capability_id": RESOURCE_PREPARE_CAPABILITY,
            "dependencies": [],
            "state": "ready",
            "compatibility_stage_hint": None,
            "legacy_step_id": None,
        }
        store.commit(
            store.head(),
            CommitBatch(
                prepare_plan_updates(
                    store,
                    expected_head=store.head(),
                    plan_id="plan-experiment-resource",
                    nodes=[node],
                    created_at="2026-09-08T00:00:00Z",
                )
            ),
        )
        invocation = build_skill_invocation(
            skill_spec=skill.skill_spec,
            source_state_ref=store.head().as_dict(),
            plan_node_id=node["node_id"],
            inputs={"execution_card_sha256": card_sha},
            granted_permissions=skill.skill_spec["required_permissions"],
            created_at="2026-09-08T00:00:00Z",
        )
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation)
        result = skill.execute(invocation)
        verified = {**node, "state": "verified"}
        updates = prepare_plan_updates(
            store,
            expected_head=store.head(),
            plan_id="plan-experiment-resource",
            nodes=[verified],
            created_at="2026-09-08T00:00:01Z",
        )
        commit_skill_execution(
            store,
            prepared_ref=prepared,
            result=result,
            expected_head=store.head(),
            updates=updates,
        )
        assert store.view().reference("executions", invocation["invocation_id"]) is not None
        assert store.verify()["verdict"] == "passed"


def test_frozen_host_locators_do_not_change_version():
    github = {"origin": "github", "version": "deadbeef",
              "locator": "https://github.com/org/repo/blob/deadbeef/file.py"}
    assert resolve_resource_locator(github) == "https://raw.githubusercontent.com/org/repo/deadbeef/file.py"
    hf = {"origin": "huggingface", "version": "revision-1",
          "locator": "https://huggingface.co/org/model/blob/revision-1/config.json"}
    assert resolve_resource_locator(hf) == "https://huggingface.co/org/model/resolve/revision-1/config.json"
    with pytest.raises(ArtifactValidationError, match="frozen version"):
        resolve_resource_locator({**github, "version": "different"})


def test_environment_components_use_frozen_asset_id_when_identity_is_descriptive():
    from edara.agent.experiment_resources import environment_component

    environment = {"versions": {"torch": "2.6.0+cpu", "pillow": "12.3.0"}}
    assert environment_component({
        "asset_id": "torch", "identity": "torch CPU build", "role": "dependency",
        "origin": "local", "expected_sha256": None, "locator": None,
        "version": "2.6.0+cpu",
    }, environment) == "torch"
    assert environment_component({
        "asset_id": "pillow", "identity": "Pillow, optional image rendering",
        "role": "dependency", "origin": "local", "expected_sha256": None,
        "locator": None, "version": "12.3.0",
    }, environment) == "pillow"


def test_complete_card_example_can_be_rendered_for_review():
    workspace = MemoryWorkspace()
    card, _ = _card(workspace)
    summary = {
        "question": card["research_question"],
        "kind": card["experiment_kind"],
        "assets": [item["asset_id"] for item in card["assets"]],
        "steps": [item["step_id"] for item in card["procedures"]],
        "metrics": [item["metric"] for item in card["measurements"]],
        "decision_rules": card["decision_rules"],
    }
    report_root = os.environ.get("EDARA_EXPERIMENT_HANDOFF_REPORT_DIR")
    if report_root:
        output = Path(report_root)
        output.mkdir(parents=True, exist_ok=True)
        payload = {"summary": summary, "execution_card": card}
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        (output / "execution-card-v2.json").write_text(encoded + "\n", encoding="utf-8")
        (output / "execution-card-v2.html").write_text(
            "<!doctype html><meta charset=\"utf-8\"><title>E-DARA execution card v2</title>"
            "<h1>完整实验执行卡示例</h1><p>该卡片由已校验实验设计确定性编译，"
            "未表示实验已经执行。</p><pre>" + html.escape(encoded) + "</pre>",
            encoding="utf-8",
        )
    assert summary["steps"] == ["prepare-data", "run-conditions", "measure"]
