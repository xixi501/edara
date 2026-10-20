"""Real reviewed reports, offline Tectonic compilation and durable publication."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.reporting import ReportContent, ReportSnapshot
from edara.framework.domain.science import BinaryBlob
from edara.framework.reporting import compiler
from edara.framework.reporting.export import verify_bundle
from edara.framework.reporting.render import render_report
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.report_delivery import export_delivery
from edara.framework.storage.workspace import Workspace, dump
from edara.framework.version import source_version


@pytest.fixture(scope="module")
def compiler_environment():
    path = os.environ.get("EDARA_REPORT_COMPILER_ENV")
    assert path, "Real report delivery acceptance requires EDARA_REPORT_COMPILER_ENV"
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    assert value["compiler"]["version"] == "0.17.0"
    return value


def test_explicit_compile_repair_preserves_failed_delivery_without_scientific_calls(
        completed_reports, compiler_environment, tmp_path, monkeypatch):
    from edara.framework.storage import report_delivery
    repo = clone(completed_reports, tmp_path / "repair")
    calls = AsyncCalls(repo)
    before = calls.rows()
    original = report_delivery.compile_report
    attempts = []
    def compile_once(sources, environment, work):
        attempts.append(str(work))
        if len(attempts) == 1:
            return {"status": "failed", "files": {}, "diagnostic": "Explicit local compiler interruption fixture",
                "input_sha256": compiler._input_fingerprint(sources),
                "environment_sha256": compiler.environment_fingerprint(environment)}
        return original(sources, environment, work)
    monkeypatch.setattr(report_delivery, "compile_report", compile_once)
    failed = export_delivery(repo, tmp_path / "packages", compiler_environment)
    assert failed["manifest"]["delivery_status"] == "incomplete"
    assert export_delivery(repo, tmp_path / "packages", compiler_environment) == failed
    assert len(attempts) == 1
    fixed = export_delivery(repo, tmp_path / "packages", compiler_environment, compile_attempt=1)
    assert fixed["manifest"]["delivery_status"] == "complete"
    assert fixed["directory"] != failed["directory"]
    assert export_delivery(repo, tmp_path / "packages", compiler_environment, compile_attempt=1) == fixed
    assert len(attempts) == 2 and calls.rows() == before
    assert verify_bundle(Path(failed["directory"])) and verify_bundle(Path(fixed["directory"]))


@pytest.fixture(scope="module")
def completed_reports(tmp_path_factory):
    output = {}
    for profile in ("report_stopped", "report_proposal"):
        root = tmp_path_factory.mktemp(profile) / "workspace"
        workspace = Workspace.create(root)
        workspace.create_campaign("delivery", 1000000)
        workspace.configure_account("fake")
        repo = workspace.create_run(profile, "delivery")
        finished = asyncio.run(run(repo, AsyncCalls(repo)))
        assert not finished["failures"], finished["failures"]
        assert finished["observation"]["stopped"]
        assert repo.inspect("report_review")[-1]["draft"]["review"]["verdict"] == "accepted"
        output[profile] = (root, repo.run_id)
    return output


def clone(completed_reports, root, profile="report_stopped"):
    original, identity = completed_reports[profile]
    shutil.copytree(original, root)
    return Workspace(root).run(identity)


@pytest.mark.parametrize("profile", ["report_stopped", "report_proposal"])
def test_real_reviewed_report_exports_pdf_and_reuses_exact_delivery(completed_reports, compiler_environment, tmp_path, profile):
    repo = clone(completed_reports, tmp_path / "workspace", profile)
    calls = AsyncCalls(repo)
    before = calls.rows()
    evidence = os.environ.get("EDARA_REPORT_DELIVERY_EVIDENCE")
    root = Path(evidence) / profile if evidence else tmp_path / "exports"
    first = export_delivery(repo, root, compiler_environment)
    second = export_delivery(repo, root, compiler_environment)
    assert first == second and calls.rows() == before
    manifest = first["manifest"]
    assert manifest["document_review"] == "accepted"
    assert manifest["compile_status"] == "succeeded"
    assert manifest["delivery_status"] == "complete"
    assert {item["target_id"] for item in manifest["reports"]} == {"method"}
    assert manifest["scientific_states"]["method"]["experiment_status"] == "not_run"
    directory = Path(first["directory"])
    files = verify_bundle(directory)
    assert [item.model_dump(mode="json") for item in files] == first["published_files"]
    pdfs = list(directory.rglob("report.pdf"))
    assert len(pdfs) == 1 and pdfs[0].read_bytes().startswith(b"%PDF-")
    markdown = next(directory.rglob("report.md")).read_text(encoding="utf-8")
    assert "{{quantity:" not in markdown
    assert any(path.name.startswith("problem-") for path in (directory / "records").iterdir())
    assert len(repo.inspect("compilation")) == len(repo.inspect("delivery")) == 1
    if profile == "report_proposal":
        assert list((directory / "records").glob("document-*.json"))
        assert list((directory / "blobs").glob("*.bin"))
    else:
        snapshot = json.loads(next(directory.rglob("snapshot.json")).read_bytes())
        assert any(item["kind"] == "stopped" for item in snapshot["disclosures"])
    if evidence:
        record = {"source_version": source_version(), "profile": profile, "run_id": repo.run_id,
                  "delivery": first, "unchanged_call_count": len(before), "additional_model_sends": 0,
                  "environment_sha256": compiler_environment["environment_sha256"],
                  "pdfs": [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in pdfs]}
        target = Path(evidence) / (profile + "-acceptance.json")
        with target.open("x", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, sort_keys=True, indent=2)


def test_published_package_tampering_is_rejected_without_new_compilation_or_calls(completed_reports, compiler_environment, tmp_path, monkeypatch):
    repo = clone(completed_reports, tmp_path / "workspace")
    root = tmp_path / "exports"
    saved = export_delivery(repo, root, compiler_environment)
    before = AsyncCalls(repo).rows(), repo.inspect("compilation"), repo.inspect("delivery")
    markdown = next(Path(saved["directory"]).rglob("report.md"))
    markdown.write_bytes(markdown.read_bytes() + b"\nUnbound invented result.\n")
    def never_compile(*args, **kwargs):
        raise AssertionError("A damaged publication must not be silently replaced")
    monkeypatch.setattr("edara.framework.storage.report_delivery.compile_report", never_compile)
    with pytest.raises(FrameworkError) as check:
        verify_bundle(Path(saved["directory"]))
    assert check.value.code == "export_integrity"
    with pytest.raises(FrameworkError):
        export_delivery(repo, root, compiler_environment)
    assert before == (AsyncCalls(repo).rows(), repo.inspect("compilation"), repo.inspect("delivery"))


def test_explicit_target_filter_omits_other_target_material_and_rejects_missing_report(completed_reports, compiler_environment, tmp_path):
    repo = clone(completed_reports, tmp_path / "workspace", "report_proposal")
    marker = "PRIVATE-UNRELATED-TARGET-CONTENT"
    with repo.workspace.transaction() as db:
        question = dict(repo._question(db, "method"))
        goal = deepcopy(repo._goal(db, "method"))
        goal["lineage_id"] = repo.run_id + ":goal:unrelated"
        goal["problem"]["question"] = marker
        question_data = json.loads(question["data"])
        question_data["question"] = marker
        db.execute("INSERT INTO questions VALUES (?,?,?,?,?,?)", (repo.run_id, "unrelated", dump(question_data), 1, 0, 0))
        db.execute("INSERT INTO proposal_goals VALUES (?,?,?,?)", (repo.run_id, "unrelated", goal["lineage_id"], dump(goal)))
    with pytest.raises(FrameworkError) as absent:
        export_delivery(repo, tmp_path / "all-targets", compiler_environment)
    assert absent.value.code == "report_missing"
    assert not (tmp_path / "all-targets").exists()
    selected = export_delivery(repo, tmp_path / "selected", compiler_environment, target_ids=("method",))
    assert set(selected["manifest"]["scientific_states"]) == {"method"}
    for path in Path(selected["directory"]).rglob("*.json"):
        assert marker not in path.read_text(encoding="utf-8")
    with pytest.raises(FrameworkError):
        export_delivery(repo, tmp_path / "foreign-target", compiler_environment, target_ids=("another-run",))


DELIVERY_CHILD = r'''
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.report_delivery import export_delivery
repo = Workspace(sys.argv[2]).run(sys.argv[3])
environment = json.loads(Path(sys.argv[5]).read_text(encoding="utf-8"))
def fault(boundary, identity):
    if boundary == sys.argv[6]:
        os._exit(88)
export_delivery(repo, Path(sys.argv[4]), environment, fault=fault)
raise AssertionError("The requested delivery crash boundary was not reached")
'''


@pytest.mark.parametrize("boundary", ["after_compile_saved", "before_delivery_publish", "after_delivery_publish"])
def test_real_process_exit_reuses_compilation_and_finishes_publication_once(completed_reports, compiler_environment, tmp_path, monkeypatch, boundary):
    repo = clone(completed_reports, tmp_path / "workspace")
    output = tmp_path / "exports"
    source = Path(__file__).resolve().parents[2] / "src"
    before_calls = AsyncCalls(repo).rows()
    child = subprocess.run([sys.executable, "-c", DELIVERY_CHILD, str(source), str(repo.workspace.root), repo.run_id,
                            str(output), os.environ["EDARA_REPORT_COMPILER_ENV"], boundary],
        capture_output=True, text=True, encoding="utf-8", timeout=220,
        env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == 88, child.stdout + child.stderr
    compiled = repo.inspect("compilation")
    assert len(compiled) == 1 and compiled[0]["receipt"]["status"] == "succeeded"
    assert not repo.inspect("delivery")
    original_pdf = repo.binary.get(BinaryBlob.model_validate(compiled[0]["files"]["report.pdf"]))
    original_manifest = None
    if boundary == "after_delivery_publish":
        original_manifest = next(output.rglob("delivery-manifest.json")).read_bytes()
        operations = repo.inspect("export_operation")
        assert operations[0]["publication_status"] == "prepared"
        # A different run can settle a fee while publication's DB receipt lags.
        # Recovery must use the already frozen bytes, not rebuild global costs.
        with repo.workspace.connection() as db:
            campaign = repo._info(db)["campaign_id"]
        other = repo.workspace.create_run("supported", campaign)
        from langchain_core.messages import AIMessage, HumanMessage
        async def other_response():
            return AIMessage(content='{}', response_metadata={"simulation_cost_microusd": 20})
        asyncio.run(AsyncCalls(other).invoke(other.run_id + "/cost", other.root_task(),
            [HumanMessage(content="Independent run accounting fact")], [], other_response))
    def never_compile(*args, **kwargs):
        raise AssertionError("Recovery must reuse the durable compiler receipt")
    monkeypatch.setattr("edara.framework.storage.report_delivery.compile_report", never_compile)
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    first = export_delivery(reopened, output, compiler_environment)
    assert export_delivery(reopened, output, compiler_environment) == first
    assert first["manifest"]["delivery_status"] == "complete"
    assert next(Path(first["directory"]).rglob("report.pdf")).read_bytes() == original_pdf
    if original_manifest is not None:
        assert (Path(first["directory"]) / "delivery-manifest.json").read_bytes() == original_manifest
    assert reopened.inspect("compilation") == compiled
    assert len(reopened.inspect("delivery")) == 1
    assert AsyncCalls(reopened).rows() == before_calls
    assert len([entry for entry in output.iterdir() if entry.name.startswith("delivery-")]) == 1


def test_change_during_compilation_blocks_current_publication_but_allows_labeled_history(completed_reports, compiler_environment, tmp_path):
    repo = clone(completed_reports, tmp_path / "workspace", "report_proposal")
    snapshot = repo.inspect("report_snapshot")[-1]
    method = next(item for item in snapshot["basis"] if item["kind"] == "artifact" and item["data"]["kind"] == "method")
    def change(boundary, identity):
        if boundary == "before_delivery_publish":
            with repo.workspace.transaction() as db:
                repo._invalidate(db, method["object_id"], "during-report-export", "Relevant dependency changed during compilation")
    root = tmp_path / "exports"
    with pytest.raises(FrameworkError) as stale:
        export_delivery(repo, root, compiler_environment, fault=change)
    assert stale.value.code == "stale_dependency"
    assert not repo.inspect("delivery")
    assert not [p for p in root.iterdir() if p.name.startswith("delivery-")]
    historical = export_delivery(repo, root, compiler_environment, historical=True)
    assert historical["manifest"]["historical_snapshot"] is True
    assert historical["manifest"]["reports"][0]["snapshot_id"] == snapshot["snapshot_id"]
    assert historical["manifest"]["source_version"] == snapshot["source_version"]
    assert len(repo.inspect("compilation")) == 1


def test_deep_real_compilation_archives_original_identity_and_recovers_without_relaunch(completed_reports, compiler_environment, tmp_path, monkeypatch):
    repo = clone(completed_reports, tmp_path / "workspace")
    snapshot = ReportSnapshot.model_validate(repo.inspect("report_snapshot")[-1])
    content = ReportContent.model_validate(repo.inspect("report")[-1]["draft"]["content"])
    sources = render_report(snapshot, content)
    environment = {**compiler_environment, "temp_root": str(Path(compiler_environment["root"]) / "tmp")}
    assert compiler.environment_fingerprint(environment) == compiler_environment["environment_sha256"]
    work = tmp_path / ("deep-" + "a" * 35) / ("nested-" + "b" * 35) / "original-receipt"
    launched = []
    original_run, original_write = compiler.subprocess.run, compiler._write_exact
    def record(command, **kwargs):
        launched.append((command, kwargs))
        return original_run(command, **kwargs)
    def interrupt_archive(path, raw):
        if path == work / "compile-result.json":
            raise RuntimeError("after-durable-short-compilation")
        return original_write(path, raw)
    monkeypatch.setattr(compiler.subprocess, "run", record)
    monkeypatch.setattr(compiler, "_write_exact", interrupt_archive)
    with pytest.raises(RuntimeError, match="after-durable-short-compilation"):
        compiler.compile_report(sources, environment, work)
    assert len(launched) == 1 and not (work / "compile-result.json").exists()
    assert (work / "compile-request.json").exists()
    def never_launch(*args, **kwargs):
        raise AssertionError("Durable compiler outputs must be reused after interrupted archive")
    monkeypatch.setattr(compiler, "_write_exact", original_write)
    monkeypatch.setattr(compiler.subprocess, "run", never_launch)
    restored = compiler.compile_report(sources, environment, work)
    assert restored["status"] == "succeeded", restored["diagnostic"]
    assert restored["environment_sha256"] == compiler_environment["environment_sha256"]
    assert restored["files"]["report.pdf"].startswith(b"%PDF-")
    receipt = json.loads((work / "compile-result.json").read_bytes())
    scratch = Path(receipt["execution_workspace"])
    assert scratch != work and scratch.is_relative_to(Path(environment["temp_root"]))
    assert all((work / "source" / name).read_bytes() == raw for name, raw in sources.items())
    assert Path(launched[0][1]["env"]["TEMP"]).is_relative_to(scratch)
    assert compiler.compile_report(sources, environment, work) == restored
    monkeypatch.setattr(compiler.subprocess, "run", record)
    another = compiler.compile_report(sources, environment, work.with_name("another-run-receipt"))
    assert another["status"] == "succeeded", another["diagnostic"]
    second_receipt = json.loads((work.with_name("another-run-receipt") / "compile-result.json").read_bytes())
    assert second_receipt["execution_workspace"] != receipt["execution_workspace"]
    assert compiler.compile_report(sources, environment, work) == restored


def test_report_dependency_change_between_calls_preserves_stale_execution_without_scientific_penalty(tmp_path, monkeypatch):
    from test_report_storage import BoundaryReached, prepare_report_seed
    seed = prepare_report_seed(tmp_path / "workspace")
    repo = Workspace(seed["root"]).run(seed["run_id"])
    task = repo.task(seed["task_id"])
    calls = AsyncCalls(repo)
    snapshot = repo.report_package(task)["snapshot"]
    method = next(basis for basis in snapshot["basis"] if basis["kind"] == "artifact" and basis["data"]["kind"] == "method")
    with repo.workspace.connection() as db:
        no_progress = repo._goal(db, task.target_id)["no_progress"]
    injected = []
    def fault(boundary, operation):
        if boundary != "after_settlement" or injected:
            return
        row = calls.ledger.row(operation)
        if row["task_id"] == task.task_id:
            injected.append(operation)
            with repo.workspace.transaction() as db:
                repo._invalidate(db, method["object_id"], "between-report-calls", "Relevant input changed before the next report send")
    original_failure = repo.report_failure
    def report_failure(task_id, code, message):
        original_failure(task_id, code, message)
        if task_id == task.task_id and code == "stale_dependency":
            raise BoundaryReached("stale-report-recorded")
    calls.fault = fault
    monkeypatch.setattr(repo, "report_failure", report_failure)
    with pytest.raises(BoundaryReached, match="stale-report-recorded"):
        asyncio.run(run(repo, calls, resume=True))
    receipt = repo.receipt(task.task_id)
    assert receipt is not None and receipt.status == "stale"
    body = repo.blobs.get(receipt.content)
    assert body["kind"] == "stale_execution" and body["partial_response_ids"] == injected
    row = calls.ledger.row(injected[0])
    assert row["send_count"] == 1 and row["cost_microusd"] == 20 and row["consumed_by"] == (receipt.commit_id,)
    original_failure(task.task_id, "stale_dependency", "Replay the same stale execution notification")
    assert repo.receipt(task.task_id) == receipt
    with repo.workspace.connection() as db:
        assert repo._goal(db, task.target_id)["no_progress"] == no_progress
    assert task.task_id not in repo.observe().blocked_task_ids
