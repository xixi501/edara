"""Existing zero-send preparation displays the sealed scientific activation."""
import ast
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.science_sources import digest
from tools import framework_live_attempt as attempt
from test_live_profile import PARSER
from test_paused_handoff_preparation import operator_templates, paused_response, prepare_arguments


def sealed_plan(configuration, mode="materials_only_validation"):
    requested = configuration.get("scientific_validation")
    groups = {
        "documents": [{"original_id": "doc", "stage": "parsed", "status": "retained"}],
        "artifacts": [{"original_id": "atom", "stage": "atom", "status": "retained"},
                      {"original_id": "invalid-atom", "stage": "atom", "status": "invalidated"}],
        "reviews": [{"original_id": "review", "stage": "source_review", "status": "retained"}],
        "proposals": [{"original_id": "problem", "stage": "problem_anchor", "status": "retained"},
                      {"original_id": "candidate", "stage": "candidate", "status": "retained"}],
        "gaps": [{"original_id": "gap", "stage": "obligation", "status": "retained"}],
    }
    body = {"schema_version": "edara.scientific-continuation-plan/v1", "source_run_id": "origin",
        "compatibility_inputs": {"target_config": deepcopy(configuration)}, **groups,
        "counts": {"atom": {"retained": 1, "invalidated": 1}}}
    if requested is not None:
        body["activation"] = {**requested, "mode": mode}
    return {**body, "plan_sha256": digest(body)}


def validation_configuration(origin="origin"):
    return {"scientific_validation": {"mode": "materials_only_validation", "origin_run_id": origin,
        "validation_scope": "scientific-validation:" + "a" * 64}}


@pytest.mark.parametrize("mode", ["materials_only_validation", "compatible_science"])
def test_zero_send_validation_preview_uses_shared_activation_counts_and_stable_scope(mode):
    configuration = validation_configuration()
    plan = sealed_plan(configuration, mode)
    before = deepcopy((configuration, plan))
    preview = attempt._scientific_validation_preview(configuration, plan)
    assert preview["mode"] == mode and preview["requested_mode"] == "materials_only_validation"
    assert preview["validation_scope"] == configuration["scientific_validation"]["validation_scope"]
    assert preview["counts"]["parsed"] == {"active": 1, "historical": 0, "invalidated": 0}
    assert preview["counts"]["problem_anchor"] == {"active": 1, "historical": 0, "invalidated": 0}
    assert preview["counts"]["atom"] == ({"active": 0, "historical": 2, "invalidated": 0}
        if mode == "materials_only_validation" else {"active": 1, "historical": 0, "invalidated": 1})
    assert preview["compatibility_counts"] == plan["counts"]
    assert preview["scientific_continuation_plan_sha256"] == plan["plan_sha256"]
    assert preview["model_requests"] == preview["new_live_runs_created"] == 0
    assert (configuration, plan) == before


@pytest.mark.parametrize("defect", ["missing_plan", "scope", "origin", "mode", "hash", "omitted_config"])
def test_preview_never_derives_a_new_scope_or_silently_changes_activation(defect):
    configuration = validation_configuration()
    plan = sealed_plan(configuration)
    if defect == "missing_plan":
        plan = None
    elif defect == "hash":
        plan["plan_sha256"] = "0" * 64
    elif defect == "omitted_config":
        configuration = {}
    else:
        plan["activation"][{"scope": "validation_scope", "origin": "origin_run_id", "mode": "mode"}[defect]] = "changed"
        plan["plan_sha256"] = digest({key: value for key, value in plan.items() if key != "plan_sha256"})
    with pytest.raises(attempt.ToolFailure):
        attempt._scientific_validation_preview(configuration, plan)


def test_legacy_preparation_has_no_validation_fields_or_mutated_input():
    configuration = {"models": {}}
    plan = sealed_plan(configuration)
    before = json.dumps([configuration, plan], sort_keys=True)
    assert attempt._scientific_validation_preview(configuration, plan) is None
    assert attempt._scientific_validation_preview(configuration, None) is None
    assert json.dumps([configuration, plan], sort_keys=True) == before


def fake_prepare(tmp_path, monkeypatch, *, mode):
    repo, frozen = paused_response(tmp_path, monkeypatch)
    preparation = tmp_path / "operator"
    preparation.mkdir()
    args = prepare_arguments(preparation, repo, frozen)
    args.handoff_paused_predecessor = True
    args.continue_compatible_predecessor = True
    args.predecessor_run_dir = tmp_path / "sealed-origin"
    args.continuation_changes = preparation / "changes.json"
    args.continuation_changes.write_text("[]", encoding="utf-8")
    (args.repo / "requirements").mkdir()
    for name in ("framework-stage0.lock", "framework-experiments.lock"):
        (args.repo / "requirements" / name).write_text("# deterministic offline fixture", encoding="utf-8")
    configuration = frozen.model_dump(mode="json")
    for role in ("policy", "evidence", "design", "summary", "reviewer"):
        configuration["models"][role]["model_family"] = "glm" if role == "reviewer" else "deepseek"
    if mode is not None:
        configuration["scientific_coverage_contract"] = "edara.scientific-coverage/v1"
        configuration.update(validation_configuration(repo.run_id))
    args.config_template.write_text(json.dumps(configuration), encoding="utf-8")
    args.papers_manifest.write_text('{"fixture":"original-five-materials"}', encoding="utf-8")
    plan = sealed_plan(configuration, mode or "compatible_science")
    plan["source_run_id"] = repo.run_id
    plan["plan_sha256"] = digest({key: value for key, value in plan.items() if key != "plan_sha256"})
    data, _ = operator_templates(tmp_path)
    args.data_root = data
    monkeypatch.setattr(attempt, "_project_environment", lambda _: {})
    monkeypatch.setattr(attempt, "_git", lambda _, *a: "" if a[0] == "status" else "offline-fixture")
    monkeypatch.setattr(attempt, "_find_uv", lambda: "offline-uv")
    monkeypatch.setattr(attempt, "_find_base_python", lambda _: Path("offline-python"))
    def command(run_dir, label, *_args, **_kwargs):
        if label == "build":
            (run_dir / "wheel" / "offline.whl").write_bytes(b"offline wheel builder fixture")
        return {"record": {"fixture": label}, "process": SimpleNamespace(returncode=0, stdout=b"", stderr=b"")}
    monkeypatch.setattr(attempt, "_logged_command", command)
    monkeypatch.setattr(attempt, "_install_path_hook", lambda *_: "fixture-path-hook")
    monkeypatch.setattr(attempt, "_probe_installed", lambda *_: {"packages": {}, "package_root": "offline-edara",
        "source_version": "offline-source", "runtime_identity": {}})
    monkeypatch.setattr(attempt, "_verify_source_bytes", lambda *_: {"source_file_checks": {},
        "all_source_bytes_match": True, "compared_all_package_python_files": 0})
    monkeypatch.setattr(attempt, "_continuation_source_identity", lambda *_: {})
    monkeypatch.setattr(attempt, "_scientific_continuation_proof", lambda *_: deepcopy(plan))
    monkeypatch.setattr(attempt, "_verify_materials", lambda *_: {
        "papers_manifest": str(args.papers_manifest), "papers_manifest_sha256": attempt._sha256(args.papers_manifest),
        "document_count": 5, "documents": [], "parser_cache_workspace": str(args.parser_cache_workspace),
        "parser_cache_sha256": "original-cache-fixture"})
    monkeypatch.setattr(attempt, "_configuration_preview", lambda *_: {
        "status": "ready", "user_materials": {"status": "ready"}, "sends": 0})
    monkeypatch.setattr(attempt, "_credential_state", lambda *_: {"all_present": True})
    monkeypatch.setattr(attempt, "_service_configuration_state", lambda *_: {"local_configuration_checked": True})
    monkeypatch.setattr(attempt, "_account_limits_unchanged", lambda *_: {"all_model_accounts_keep_two": True})
    monkeypatch.setattr(attempt, "_saved_generation_requests", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(attempt, "_wire_preview", lambda *_: {"status": "ready", "sends": 0, "results": []})
    return args, repo, configuration, plan


@pytest.mark.parametrize("mode", [None, "materials_only_validation", "compatible_science"])
def test_existing_prepare_flow_displays_sealed_activation_without_send_or_shared_ledger_change(tmp_path, monkeypatch, mode):
    args, repo, configuration, plan = fake_prepare(tmp_path, monkeypatch, mode=mode)
    database = repo.workspace.root / "application.sqlite"
    before = database.read_bytes()
    result = attempt.prepare_run(args)
    assert result["status"] == "ready", result
    target = Path(result["run_dir"])
    installed = attempt._read_json(target / "installed-preview.json")
    release = attempt._read_json(target / "release-ready.json")
    if mode is None:
        assert all("scientific_validation" not in row for row in (installed, release, result))
    else:
        expected = attempt._scientific_validation_preview(configuration, plan)
        assert installed["scientific_validation"] == release["scientific_validation"] == result["scientific_validation"] == expected
        assert expected["validation_scope"] == configuration["scientific_validation"]["validation_scope"]
    assert release["scientific_continuation_sha256"] == attempt._sha256(target / "scientific-continuation.json")
    assert release["continue_compatible_predecessor"] is True
    assert result["model_requests"] == result["new_live_runs_created"] == 0
    assert database.read_bytes() == before
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_validation_requires_existing_continuation_flag_before_environment_work(tmp_path, monkeypatch):
    args, repo, _, _ = fake_prepare(tmp_path, monkeypatch, mode="materials_only_validation")
    args.continue_compatible_predecessor = False
    monkeypatch.setattr(attempt, "_logged_command", lambda *_a, **_k: pytest.fail("Unbound validation reached environment building"))
    result = attempt.prepare_run(args)
    assert result["status"] == "failed" and result["error"]["code"] == "scientific_continuation_required"
    assert not (Path(result["run_dir"]) / "wheel").exists()


def test_frozen_creation_uses_existing_plan_gate_for_validation_scope(tmp_path, monkeypatch):
    from edara.framework.storage.live_repository import create_live_run
    from test_continuation_later_stages import later_stage
    from test_materials_only_validation import validation_inputs
    from test_scientific_continuation import facts, planned
    research = tmp_path / "research"
    research.mkdir()
    fixture, inputs = later_stage(research, monkeypatch)
    inputs = validation_inputs(fixture, inputs)
    plan = planned(fixture, inputs)
    preview = attempt._scientific_validation_preview(fixture.config.model_dump(mode="json"), plan)
    proof = attempt._predecessor_proof(fixture.repo.workspace.root, "shared-campaign", fixture.repo.run_id,
        fixture.config.model_dump(mode="json"), handoff_paused_predecessor=True)
    data, _ = operator_templates(tmp_path)
    target = tmp_path / "generated-start"
    target.mkdir()
    attempt._generate_operator_scripts(data, target, 60, handoff_paused_predecessor=True,
        continue_compatible_predecessor=True)
    tree = ast.parse((target / "start.py").read_text(encoding="utf-8"))
    create = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name) and node.func.id == "create_live_run")
    parser = tmp_path / "parser.json"
    parser.write_text(json.dumps(PARSER), encoding="utf-8")
    before = facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)
    with fixture.repo.workspace.connection() as db:
        original_runs = tuple(row[0] for row in db.execute("SELECT run_id FROM runs ORDER BY run_id"))
    arguments = {"create_live_run": create_live_run, "workspace": fixture.repo.workspace,
        "campaign": "shared-campaign", "config": fixture.config, "json": json, "parser_path": parser,
        "ready": {"predecessor_run_id": fixture.repo.run_id, "predecessor_proof": proof}, "continuation": plan}
    changed = fixture.config.scientific_validation.model_copy(update={"validation_scope": "scientific-validation:" + "b" * 64})
    with pytest.raises(FrameworkError):
        eval(compile(ast.Expression(create), "<frozen validation create>", "eval"), {
            **arguments, "config": fixture.config.model_copy(update={"scientific_validation": changed})})
    assert (facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)) == before
    with fixture.repo.workspace.connection() as db:
        assert tuple(row[0] for row in db.execute("SELECT run_id FROM runs ORDER BY run_id")) == original_runs
    child = eval(compile(ast.Expression(create), "<frozen validation create>", "eval"), arguments)
    assert child.runtime_settings()["scientific_validation"]["validation_scope"] == preview["validation_scope"]
    with child.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
    assert fixture.calls.ledger.summary() == before[1] and len(fixture.sent) == before[2]
