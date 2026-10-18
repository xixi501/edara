"""Scientific continuation is sealed by the existing frozen live launcher."""
import ast
import json
from pathlib import Path

import pytest

from tools import framework_live_attempt as attempt
from edara.framework.storage import continuation_compatibility as compatibility
from test_paused_handoff_preparation import operator_templates, prepare_arguments


def test_frozen_configuration_string_path_can_be_read_by_preparation(tmp_path):
    parser = tmp_path / "parser.json"
    value = {"resources_sha256": "explicitly-frozen", "timeout": 600}
    attempt._write_json(parser, value)
    configuration_record = {"parser_path": str(parser)}
    assert attempt._read_json(configuration_record["parser_path"]) == value
    assert attempt._read_json(parser) == value


def test_generated_start_binds_scientific_plan_to_creation_and_reentry(tmp_path):
    data, template = operator_templates(tmp_path)
    originals = {p.name: p.read_bytes() for p in template.iterdir()}
    target = tmp_path / "successor"
    target.mkdir()
    scripts, origin = attempt._generate_operator_scripts(data, target, 56,
        continue_compatible_predecessor=True)
    source = (target / "start.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    creation = next(n for n in ast.walk(tree) if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name) and n.func.id == "create_live_run")
    values = {k.arg: ast.unparse(k.value) for k in creation.keywords}
    assert values["expected_scientific_continuation"] == "continuation"
    assert 'ready["continue_compatible_predecessor"] is True' in source
    assert 'ready["scientific_continuation_sha256"]' in source
    assert 'verify_continuation(repo, db, continuation)' in source and 'db.execute("BEGIN")' in source
    assert origin["continue_compatible_predecessor"] is True
    assert scripts["start.py"] == attempt._sha256(target / "start.py")
    assert {p.name: p.read_bytes() for p in template.iterdir()} == originals


@pytest.mark.parametrize("tamper", [None, "file", "extra", "run", "source"])
def test_predecessor_source_manifest_is_verified_not_assumed(tmp_path, monkeypatch, tamper):
    old = tmp_path / "original"
    package = old / "environment" / "Lib" / "site-packages" / "edara"
    (package / "framework").mkdir(parents=True)
    module = package / "framework" / "original.py"
    module.write_text("original = True\n", encoding="utf-8")
    files = {"edara/framework/original.py": attempt._sha256(module)}
    runtime = {"python": [3, 12, 0], "dependencies": {"pydantic": "offline"}}
    (old / "run-identity.json").write_text(json.dumps({"run_id": "original-run", "source_version": "original-source"}), encoding="utf-8")
    (old / "installed-package.json").write_text(json.dumps({"status": "verified",
        "source_version": "original-source", "source_file_checks": files}), encoding="utf-8")
    probe = {"package_root": str(package), "source_version": "original-source", "runtime_identity": runtime}
    monkeypatch.setattr(attempt, "_probe_installed", lambda *_: probe)
    monkeypatch.setattr(compatibility, "current_source_manifest", lambda: files)
    installed = {"source_file_checks": files, "runtime_identity": runtime}
    run_id = "original-run"
    if tamper == "file":
        module.write_text("original = False\n", encoding="utf-8")
    elif tamper == "extra":
        (package / "framework" / "unlisted.py").write_text("extra = True\n", encoding="utf-8")
    elif tamper == "run":
        run_id = "wrong-run"
    elif tamper == "source":
        probe["source_version"] = "wrong-source"
    if tamper:
        with pytest.raises(attempt.ToolFailure):
            attempt._continuation_source_identity(old, run_id, installed, {})
    else:
        result = attempt._continuation_source_identity(old, run_id, installed, {})
        assert result == {"predecessor_source_version": "original-source", "old_files": files,
            "new_files": files, "old_runtime": runtime, "new_runtime": runtime}


def test_continuation_mode_requires_successful_scientific_precheck():
    release = {"status": "ready", "checks": {k: True for k in attempt.REQUIRED_CHECKS},
        "continue_compatible_predecessor": True}
    assert not attempt._release_is_ready(release)
    release["checks"]["scientific_continuation"] = True
    assert attempt._release_is_ready(release)


def test_live_preparation_cannot_silently_regenerate_committed_science(tmp_path, monkeypatch):
    from live_candidate_fixture import LiveCandidateFixture
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    for kind in ("acquire", "extract"):
        fixture.execute(fixture.dispatch(kind))
    with fixture.repo.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (fixture.repo.run_id,))
    preparation = tmp_path / "prepare"
    preparation.mkdir()
    args = prepare_arguments(preparation, fixture.repo, fixture.config)
    monkeypatch.setattr(attempt, "_project_environment", lambda _: {})
    monkeypatch.setattr(attempt, "_git", lambda _, *a: "" if a[0] == "status" else "fixture")
    monkeypatch.setattr(attempt, "_predecessor_proof", lambda *a, **kw: {"predecessor_kind": "stopped"})
    monkeypatch.setattr(attempt, "_logged_command", lambda *a, **kw:
        pytest.fail("An unplanned blank successor reached environment building"))
    result = attempt.prepare_run(args)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "scientific_continuation_required"


def test_continuation_source_boundary_uses_frozen_interpreter_without_execution(tmp_path, monkeypatch):
    seen = []
    result = {"package_root": "frozen/edara", "source_version": "frozen", "runtime_identity": {}, "packages": {}}

    def probe(command, **kwargs):
        from types import SimpleNamespace
        seen.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(result).encode(), stderr=b"")

    monkeypatch.setattr(attempt.subprocess, "run", probe)
    frozen = tmp_path / "environment" / "Scripts" / "python.exe"
    assert attempt._probe_installed(frozen, {}) == result
    command, options = seen[0]
    assert command[:4] == [str(frozen), "-I", "-B", "-c"]
    assert "source_version" in command[4] and "_runtime_dependencies" in command[4]
    assert "create_live_run" not in command[4] and "resume" not in command[4]
    assert options["env"] == {} and options["capture_output"]


@pytest.mark.parametrize("tamper", [None, "plan_file", "projected_artifact"])
def test_frozen_launcher_reentry_uses_the_existing_scientific_branch(tmp_path, monkeypatch, tamper):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.storage.workspace import dump
    from test_scientific_continuation import stage, planned, successor, facts

    research = tmp_path / "research"
    research.mkdir()
    fixture, inputs, _ = stage(research, monkeypatch)
    parent = fixture.repo
    plan = planned(fixture, inputs)
    handoff = attempt._predecessor_proof(parent.workspace.root, "shared-campaign", parent.run_id,
        fixture.config.model_dump(mode="json"), handoff_paused_predecessor=True)
    with parent.workspace.connection() as db:
        prior = [dict(r) for r in db.execute("SELECT run_id,paused,stopped FROM runs")]
    child = successor(fixture, plan)
    with parent.workspace.connection() as db:
        current = [dict(r) for r in db.execute("SELECT run_id,paused,stopped FROM runs")]
    data, _ = operator_templates(tmp_path)
    target = tmp_path / "launch"
    target.mkdir()
    attempt._write_json(target / "predecessor-proof.json", handoff)
    attempt._write_json(target / "scientific-continuation.json", plan)
    ready = {"handoff_paused_predecessor": True, "predecessor_run_id": parent.run_id,
        "predecessor_proof": handoff, "continue_compatible_predecessor": True,
        "scientific_continuation_sha256": attempt._sha256(target / "scientific-continuation.json")}
    attempt._write_json(target / "release-ready.json", ready)
    intent = {"handoff_paused_predecessor": True, "prior_runs": prior,
        "predecessor_proof_sha256": attempt._sha256(target / "predecessor-proof.json"), "at": 1234}
    intent_path = target / "launch-intent.json"
    attempt._write_json(intent_path, intent)
    if tamper == "plan_file":
        attempt._write_json(target / "scientific-continuation.json", {**plan, "plan_sha256": "changed"})
    elif tamper == "projected_artifact":
        with child.workspace.transaction() as db:
            row = db.execute("SELECT artifact_id,data FROM science_artifacts WHERE run_id=? AND kind='atom'",
                (child.run_id,)).fetchone()
            value = json.loads(row["data"])
            value["data"]["mechanism"] += " changed outside the projection"
            db.execute("UPDATE science_artifacts SET data=? WHERE run_id=? AND artifact_id=?",
                (dump(value), child.run_id, row["artifact_id"]))
    before = facts(child), AsyncCalls(parent).rows(), AsyncCalls(child).ledger.summary(), len(fixture.sent)
    attempt._generate_operator_scripts(data, target, 56, handoff_paused_predecessor=True,
        continue_compatible_predecessor=True)
    namespace = {"ROOT": target, "marker": True, "intent_path": intent_path,
        "workspace": parent.workspace, "campaign": "shared-campaign", "config": fixture.config,
        "current": current, "sha": attempt._sha256,
        "create_live_run": lambda *a, **kw: pytest.fail("Continuation recovery created another run"),
        "seal": lambda *a, **kw: pytest.fail("Continuation recovery refreshed its intent")}
    path = target / "start.py"
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
    if tamper:
        with pytest.raises((AssertionError, FrameworkError)):
            namespace["main"]()
    else:
        assert namespace["main"]()["run_id"] == child.run_id
        assert namespace["main"]()["run_id"] == child.run_id
    assert (facts(child), AsyncCalls(parent).rows(), AsyncCalls(child).ledger.summary(), len(fixture.sent)) == before
    assert json.loads(intent_path.read_bytes()) == intent
