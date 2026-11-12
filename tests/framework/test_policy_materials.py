from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.db import Database
from edara.framework.p2.db import ensure_schema
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.materials import admit_upload, select_upload, staged_documents
from edara.framework.research.service import ResearchService
from tests.framework.test_p1a_slice import FIXTURE


def _workspace(tmp_path, *, count=1):
    workspace = tmp_path / "topic"
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    documents = []
    for index in range(count):
        path = inputs / f"source-{index}.md"
        raw = FIXTURE.read_bytes() + (f"\nSource fixture variant {index}.\n".encode() if index else b"")
        path.write_bytes(raw)
        documents.append({"path": str(path.relative_to(workspace)), "title": f"Staged source {index}",
                          "sha256": hashlib.sha256(raw).hexdigest()})
    (workspace / "topic.json").write_text(json.dumps({"topic": "A controlled evidence task", "documents": documents}), encoding="utf-8")
    db = Database(workspace / "research.db")
    ensure_schema(db)
    ResearchService(db.conn).initialize()
    dispatcher = SimpleNamespace(workspace=workspace, mode="fake", admission_model_config=None, parser_config=None)
    return db, dispatcher, documents


@pytest.mark.parametrize("path_kind", ["relative", "native_absolute"])
def test_staged_manifest_view_is_read_only_and_memory_has_no_implicit_workspace(tmp_path, path_kind):
    db, dispatcher, documents = _workspace(tmp_path)
    if path_kind == "native_absolute":
        documents[0]["path"] = str(dispatcher.workspace / documents[0]["path"])
        (dispatcher.workspace / "topic.json").write_text(json.dumps({"documents": documents}), encoding="utf-8")
    try:
        before = db.conn.total_changes
        schema = db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
        records = staged_documents(db.conn)
        assert records[0]["source"] == "uploads"
        assert records[0]["document_sha256"] == documents[0]["sha256"]
        assert records[0]["exists"]
        assert select_upload(db.conn, {"parameters": {"source": "uploads"}}) == records[0]
        assert db.conn.total_changes == before
        assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        with sqlite3.connect(":memory:") as memory:
            assert staged_documents(memory) == []
    finally:
        db.close()


def test_upload_admission_runs_real_p1a_quote_gate_without_scientific_authoring(tmp_path, monkeypatch):
    db, dispatcher, documents = _workspace(tmp_path)
    from edara.framework.scout.admission import AdmissionRunner
    actual_run = AdmissionRunner.run
    original_path = dispatcher.workspace / documents[0]["path"]
    snapshot = dispatcher.workspace / "inputs" / "admitted" / (documents[0]["sha256"] + ".md")
    def modify_source_after_snapshot(runner, hit_id, **kwargs):
        assert Path(kwargs["document"]) == snapshot
        original_path.write_text("The user changed the staging file after its bytes were frozen.", encoding="utf-8")
        return actual_run(runner, hit_id, **kwargs)
    monkeypatch.setattr(AdmissionRunner, "run", modify_source_after_snapshot)
    def no_download(*args, **kwargs):
        raise AssertionError("An upload must never invent a remote download")
    monkeypatch.setattr("edara.framework.scout.admission.download_pdf", no_download)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]},
               "budget_microusd": 100_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"mode": "fake"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                result = admit_upload(dispatcher, request, db, job)
        assert result["status"] == "admitted"
        assert result["source"] == "uploads"
        assert result["document_sha256"] == result["paper_sha256"] == documents[0]["sha256"]
        assert Path(result["snapshot_path"]) == snapshot
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == documents[0]["sha256"]
        assert hashlib.sha256(original_path.read_bytes()).hexdigest() != documents[0]["sha256"]
        assert not result["scientific_acceptance"]
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind IN ('atomize','link') AND provider='fake'")["n"] > 0
        admitted = db.fetchall("SELECT e.quote,s.text FROM evidence e JOIN sections s ON s.section_id=e.section_id "
                               "WHERE e.paper_id=? AND e.status='admitted' AND e.quote<>''", (result["paper_id"],))
        assert admitted and all(item["quote"] in item["text"] for item in admitted)
        assert db.fetchone("SELECT raw_sha256 FROM p2_corpus WHERE paper_id=?", (result["paper_id"],))["raw_sha256"] == documents[0]["sha256"]
        assert Path(db.fetchone("SELECT source_path FROM p2_corpus WHERE paper_id=?", (result["paper_id"],))["source_path"]) == snapshot
        hit = db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (result["hit_id"],))
        assert hit["source"] == "uploads" and hit["external_id"] == documents[0]["sha256"]
        assert hit["query_id"] == "" and hit["url"] == "" and hit["abstract"] == ""
        assert db.fetchone("SELECT COUNT(*) n FROM scout_queries")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    finally:
        db.close()


@pytest.mark.parametrize("fault,expected", [
    ("changed_bytes", "upload_hash_mismatch"), ("arbitrary_path", "upload_path_not_authorized"),
    ("multiple_unspecified", "upload_selection_required"), ("unknown_hash", "upload_not_staged"),
    ("missing_file", "upload_missing"), ("missing_profile", "model_config_required"),
    ("conflicting_selectors", "upload_selection_mismatch"),
])
def test_upload_preflight_failures_make_no_model_calls_or_scientific_versions(tmp_path, monkeypatch, fault, expected):
    db, dispatcher, documents = _workspace(tmp_path, count=2 if fault == "multiple_unspecified" else 1)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads"}, "budget_microusd": 100_000}
    path = dispatcher.workspace / documents[0]["path"]
    if fault == "changed_bytes":
        path.write_text("Different bytes after staging", encoding="utf-8")
    elif fault == "arbitrary_path":
        request["parameters"]["document"] = str(path)
    elif fault == "unknown_hash":
        request["parameters"]["document_sha256"] = "f" * 64
    elif fault == "missing_file":
        path.unlink()
    elif fault == "missing_profile":
        dispatcher.mode = "live"
    elif fault == "conflicting_selectors":
        request["parameters"]["document_sha256"] = documents[0]["sha256"]
        request["target"] = "f" * 64
    def never_run(*args, **kwargs):
        raise AssertionError("Resource preflight must finish before AdmissionRunner")
    monkeypatch.setattr("edara.framework.scout.admission.AdmissionRunner.run", never_run)
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            admit_upload(dispatcher, request, db, "not-started")
        assert error.value.code == expected
        assert db.conn.total_changes == before
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
    finally:
        db.close()


def test_source_changed_after_select_is_rejected_before_any_write_or_call(tmp_path, monkeypatch):
    from edara.framework.policy import materials
    db, dispatcher, documents = _workspace(tmp_path)
    original_select = materials.select_upload
    def changed_after_selection(conn, decision):
        selected = original_select(conn, decision)
        Path(selected["path"]).write_text("Changed after the initial hash check.", encoding="utf-8")
        return selected
    monkeypatch.setattr(materials, "select_upload", changed_after_selection)
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            admit_upload(dispatcher, {"parameters": {"source": "uploads"}, "budget_microusd": 100_000}, db, "not-started")
        assert error.value.code == "upload_hash_mismatch"
        assert db.conn.total_changes == before
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        db.close()


def test_conflicting_snapshot_is_preserved_and_never_admitted(tmp_path):
    db, dispatcher, documents = _workspace(tmp_path)
    snapshot = dispatcher.workspace / "inputs" / "admitted" / (documents[0]["sha256"] + ".md")
    snapshot.parent.mkdir()
    conflict = b"Existing conflicting bytes must remain untouched."
    snapshot.write_bytes(conflict)
    request = {"parameters": {"source": "uploads"}, "budget_microusd": 100_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"mode": "fake"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                before = db.conn.total_changes
                with pytest.raises(FrameworkError) as error:
                    admit_upload(dispatcher, request, db, job)
                assert error.value.code == "upload_snapshot_conflict"
                assert db.conn.total_changes == before
                assert snapshot.read_bytes() == conflict
                assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
                assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        db.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows absolute paths are foreign on POSIX hosts")
@pytest.mark.parametrize("original_path,title", [
    (r"D:\historical uploads\paper.pdf", None),
    ("D:/historical uploads/paper.pdf", "Original recorded title"),
    (r"\\archive-host\papers\paper.pdf", None),
    ("D:\\" + "\\".join(["archived-material"] * 24) + "\\原始论文.pdf", None),
])
def test_foreign_windows_upload_path_remains_unavailable_without_rebinding(tmp_path, original_path, title):
    db, dispatcher, documents = _workspace(tmp_path)
    manifest = dispatcher.workspace / "topic.json"
    native = dispatcher.workspace / documents[0]["path"]
    (dispatcher.workspace / PureWindowsPath(original_path).name).write_bytes(native.read_bytes())
    documents[0] = {"path": original_path, "sha256": documents[0]["sha256"], **({"title": title} if title else {})}
    manifest.write_text(json.dumps({"documents": documents}, ensure_ascii=False), encoding="utf-8")
    before_manifest = manifest.read_bytes()
    try:
        before = db.conn.total_changes
        item = staged_documents(db.conn)[0]
        assert item["path"] == original_path
        assert item["title"] == (title or PureWindowsPath(original_path).stem)
        assert item["document_sha256"] == documents[0]["sha256"]
        assert item["exists"] is False
        with pytest.raises(FrameworkError) as error:
            select_upload(db.conn, {"parameters": {"source": "uploads", "document_sha256": item["document_sha256"]}})
        assert error.value.code == "upload_missing"
        assert manifest.read_bytes() == before_manifest
        assert db.conn.total_changes == before
        assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    finally:
        db.close()


@pytest.mark.parametrize("invalid_manifest", [
    '{"documents":',
    json.dumps({"documents": "not a list"}),
    json.dumps({"documents": [{"path": r"D:\archive\paper.pdf", "sha256": "incomplete"}]}),
    json.dumps({"documents": [{"sha256": "a" * 64}]}),
])
def test_foreign_path_handling_keeps_malformed_manifests_rejected(tmp_path, invalid_manifest):
    db, dispatcher, _ = _workspace(tmp_path)
    manifest = dispatcher.workspace / "topic.json"
    manifest.write_text(invalid_manifest, encoding="utf-8")
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            staged_documents(db.conn)
        assert error.value.code == "upload_manifest_invalid"
        assert db.conn.total_changes == before
        assert manifest.read_text(encoding="utf-8") == invalid_manifest
    finally:
        db.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows absolute paths are foreign on POSIX hosts")
def test_foreign_original_path_preserves_admitted_source_and_receipt(tmp_path):
    db, dispatcher, documents = _workspace(tmp_path)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]},
               "budget_microusd": 100_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"mode": "fake"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                receipt = admit_upload(dispatcher, request, db, job)
        before = staged_documents(db.conn)[0]
        documents[0]["path"] = r"D:\old-workspace\inputs\source-0.md"
        manifest = dispatcher.workspace / "topic.json"
        manifest.write_text(json.dumps({"documents": documents}), encoding="utf-8")
        before_manifest, changes = manifest.read_bytes(), db.conn.total_changes
        after = staged_documents(db.conn)[0]
        assert {k: v for k, v in after.items() if k not in {"path", "exists"}} == {
            k: v for k, v in before.items() if k not in {"path", "exists"}}
        assert after["exists"] is False and after["path"] == documents[0]["path"]
        assert after["paper_id"] == receipt["paper_id"] and after["processed"]
        paper = db.fetchone("SELECT raw_path,raw_sha256 FROM papers WHERE paper_id=?", (receipt["paper_id"],))
        assert hashlib.sha256((dispatcher.workspace / "blobs" / paper["raw_path"]).read_bytes()).hexdigest() == paper["raw_sha256"] == after["document_sha256"]
        assert hashlib.sha256(Path(receipt["snapshot_path"]).read_bytes()).hexdigest() == after["document_sha256"]
        assert manifest.read_bytes() == before_manifest and db.conn.total_changes == changes
    finally:
        db.close()


def test_dedicated_admission_profile_reaches_actual_atomizer(tmp_path, monkeypatch):
    from edara.framework.p1a.client import heuristic_fake_atomizer, heuristic_fake_linker
    from edara.framework.policy.runtime import freeze_runtime_config
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.test_execution_operations import _raw
    db, dispatcher, documents = _workspace(tmp_path)
    base = _profile().model_dump(mode='json')
    bounded = {**base, 'max_output_tokens':32768, 'timeout_seconds':300,
               'parameters':{**base['parameters'], 'max_tokens':32768}}
    bounded.pop('capacity_policy', None)
    frozen = freeze_runtime_config({'supplement_admission_model_config':bounded})
    dispatcher.mode = 'live'
    dispatcher.admission_model_config = frozen['supplement_admission_model_config']
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        assert profile.model == base['model']
        assert profile.timeout_seconds == 300
        assert prepared.body['max_tokens'] == 32768
        assert profile.parameters == bounded['parameters']
        prompt = prepared.body['messages'][-1]['content']
        response = heuristic_fake_atomizer(prompt) if 'section_text' in json.loads(prompt) else heuristic_fake_linker(prompt)
        return _raw(prepared, content=json.dumps(response), model=profile.model)
    monkeypatch.setenv(base['credential_env'], 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    request = {'action':'admit_evidence', 'parameters':{'source':'uploads','document_sha256':documents[0]['sha256']},
               'budget_microusd':1_000_000}
    try:
        with execution_scope(db, kind='policy', budget_microusd=1_000_000, config={'mode':'live'}):
            job = start_job(db, kind='policy_admit_evidence', phase='policy_actions', payload={'decision':request})
            with job_scope(db, job):
                result = admit_upload(dispatcher, request, db, job)
        assert result['status'] == 'admitted'
        assert sent
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")['n'] > 0
    finally:
        db.close()
