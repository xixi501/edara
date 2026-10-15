"""Imported originals are independent of HTTP, paths and scientific approval."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.materials import PapersManifest
from edara.framework.domain.science import BinaryBlob, ParsedDocument, ParsedSpan, ParserIdentity
from edara.framework.storage.fulltexts import configure, usage
from edara.framework.storage.user_materials import prepare_user_materials, preview_papers, public_material_state
from edara.framework.storage.workspace import Workspace


class Parser:
    def __init__(self, titles, fail=()):
        self.titles, self.fail, self.calls = titles, set(fail), 0

    def parse(self, raw):
        self.calls += 1
        title = self.titles[hashlib.sha256(raw).hexdigest()]
        if title in self.fail:
            raise FrameworkError("parse_failed", "Explicit fixture conversion failure")
        text = title + "\nThe method relies on condition C. Its reported result is bounded."
        return ParsedDocument(parser=ParserIdentity(name="fixture", version="import-test/v1", config={}, resources_sha256="a" * 64),
            text=text, structure={"title": title}, spans=(ParsedSpan(key="p1", page=1, start=0, end=len(text), origin="fixture"),))


def setup(tmp_path, count=5, mode="simulation", limit=10):
    workspace = Workspace.create(tmp_path / "workspace", mode=mode)
    workspace.create_campaign("papers", 100000)
    workspace.configure_account("fake")
    repo = workspace.create_run("proposal_supported", "papers")
    configure(workspace, "papers", 200, limit)
    papers, titles = [], {}
    for index in range(count):
        title = f"Supplied research paper {index}"
        raw = ("%PDF-1.7\n" + title + "\n%%EOF").encode()
        path = tmp_path / f"paper-{index}.pdf"
        path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        titles[sha] = title
        papers.append({"reference_id": f"paper-{index}", "title": title, "path": str(path), "expected_sha256": sha})
    return repo, {"schema_version": "edara.user-papers/v1", "documents": papers}, Parser(titles)


def test_five_imports_are_visible_unread_and_create_no_model_or_http_facts(tmp_path):
    repo, manifest, parser = setup(tmp_path)
    prepared = preview_papers(manifest)
    assert prepared["status"] == "ready" and len(prepared["papers"]) == 5
    assert str(tmp_path) not in str(prepared)
    result = prepare_user_materials(repo, manifest, parser)
    assert result["status"] == "ready" and parser.calls == 5
    assert len(repo.inspect("source")) == len(repo.inspect("document")) == 5
    assert not repo.inspect("artifact") and not repo.inspect("review")
    with repo.workspace.connection() as db:
        for table in ("operations", "searches", "science_reads", "science_reviews"):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
        assert usage(db, "papers")["completed_unique"] == 5
    assert all(item["status"] == "parsed" for item in public_material_state(repo))


@pytest.mark.parametrize("boundary", ["after_import_bytes", "after_import_saved", "after_import_parse", "after_import_document"])
def test_import_crash_recovery_uses_original_identity_and_saved_bytes(tmp_path, boundary):
    repo, manifest, parser = setup(tmp_path, 2)
    fired = []
    def fault(point, identity):
        if point == boundary and not fired:
            fired.append(identity)
            raise RuntimeError(point)
    with pytest.raises(RuntimeError, match=boundary):
        prepare_user_materials(repo, manifest, parser, fault)
    # A crash before the registration commit has not acknowledged an import.
    # Once acknowledged, the original path can disappear without affecting recovery.
    if boundary != "after_import_bytes":
        for paper in manifest["documents"]:
            Path(paper["path"]).unlink()
        supplied = None
    else:
        supplied = manifest
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    result = prepare_user_materials(reopened, supplied, parser)
    assert result["status"] == "ready"
    before = reopened.inspect("document")
    assert len(before) == 2
    assert prepare_user_materials(reopened, None, parser) == result
    assert reopened.inspect("document") == before


def test_same_manifest_reuses_receipt_and_changed_input_is_rejected(tmp_path):
    repo, manifest, parser = setup(tmp_path, 1)
    original = prepare_user_materials(repo, manifest, parser)
    assert prepare_user_materials(repo, manifest, parser) == original and parser.calls == 1
    manifest["documents"][0]["title"] = "A changed scientific source"
    with pytest.raises(FrameworkError, match="cannot be replaced"):
        prepare_user_materials(repo, manifest, parser)


def test_partial_parse_failure_is_durable_and_not_hidden_retry(tmp_path):
    repo, manifest, parser = setup(tmp_path, 2)
    parser.fail.add("Supplied research paper 1")
    result = prepare_user_materials(repo, manifest, parser)
    assert result["status"] == "not_ready" and result["missing"][0]["reason"] == "parse_failed"
    calls = parser.calls
    assert prepare_user_materials(repo, None, parser) == result and parser.calls == calls
    assert len(repo.inspect("document")) == 1


def test_wrong_pdf_title_and_content_hash_are_distinct_failures(tmp_path):
    repo, manifest, parser = setup(tmp_path, 1)
    manifest["documents"][0]["expected_sha256"] = "0" * 64
    assert preview_papers(manifest)["missing"][0]["reason"] == "identity_conflict"
    manifest["documents"][0]["expected_sha256"] = None
    manifest["documents"][0]["title"] = "A different paper"
    result = prepare_user_materials(repo, manifest, parser)
    assert result["status"] == "not_ready" and result["missing"][0]["reason"] == "source_mismatch"
    assert not repo.inspect("document")


def test_duplicate_pdf_is_one_fulltext_and_cannot_bypass_shared_limit(tmp_path):
    repo, manifest, parser = setup(tmp_path, 2, mode="live", limit=1)
    with pytest.raises(FrameworkError, match="remaining distinct fulltext"):
        prepare_user_materials(repo, manifest, parser)
    assert not repo.inspect("source")
    first = manifest["documents"][0]
    manifest["documents"][1] = dict(first, reference_id="alias")
    assert prepare_user_materials(repo, manifest, parser)["status"] == "ready"
    with repo.workspace.connection() as db:
        assert usage(db, "papers")["completed_unique"] == 1
        assert usage(db, "papers")["search_operations"] == 0
    assert len(repo.inspect("document")) == 1


def test_imports_and_blobs_are_not_reusable_by_another_run(tmp_path):
    repo, manifest, parser = setup(tmp_path, 1)
    prepare_user_materials(repo, manifest, parser)
    other = repo.workspace.create_run("proposal_supported", "papers")
    assert public_material_state(other) == []
    assert prepare_user_materials(other, None, parser)["status"] == "not_ready"
    document = repo.inspect("document")[0]
    with pytest.raises(FrameworkError, match="another run"):
        other.binary.get(BinaryBlob.model_validate(document["raw"]))


def test_manifest_cannot_smuggle_scientific_artifacts_or_duplicate_ids(tmp_path):
    _, manifest, _ = setup(tmp_path, 1)
    manifest["documents"][0]["review_status"] = "accepted"
    assert preview_papers(manifest)["status"] == "not_ready"
    manifest["documents"][0].pop("review_status")
    manifest["documents"].append(dict(manifest["documents"][0]))
    with pytest.raises(ValueError, match="unique"):
        PapersManifest.model_validate(manifest)


@pytest.mark.parametrize("boundary", ["after_import_saved", "after_import_parse", "after_import_document"])
def test_real_process_exit_releases_owner_and_resumes_saved_imports(tmp_path, boundary):
    repo, manifest, parser = setup(tmp_path, 2)
    program = '''
import hashlib, json, os, sys
sys.path.insert(0, sys.argv[1])
from test_user_materials import Parser
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.user_materials import prepare_user_materials
repo = Workspace(sys.argv[2]).run(sys.argv[3])
manifest = json.loads(sys.argv[4])
titles = {p['expected_sha256']: p['title'] for p in manifest['documents']}
def fault(point, identity):
    if point == sys.argv[5]:
        os._exit(71)
prepare_user_materials(repo, manifest, Parser(titles), fault)
'''
    child = subprocess.run([sys.executable, "-c", program, str(Path(__file__).parent),
        str(repo.workspace.root), repo.run_id, json.dumps(manifest), boundary], capture_output=True, text=True, timeout=45)
    assert child.returncode == 71, child.stderr
    for paper in manifest["documents"]:
        Path(paper["path"]).unlink()
    receipt = prepare_user_materials(repo, None, parser)
    assert receipt["status"] == "ready" and len(repo.inspect("document")) == 2
    assert prepare_user_materials(repo, None, parser) == receipt
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0


def test_provided_mode_blocks_provider_admission_until_preparation(tmp_path):
    from edara.framework.domain.materials import MaterialProtocol
    from edara.framework.storage.user_materials import require_prepared_materials
    from types import SimpleNamespace
    repo, manifest, parser = setup(tmp_path, 1)
    config = SimpleNamespace(material_protocol=MaterialProtocol(initial_materials="user_provided", required_reference_ids=("paper-0",)))
    with repo.workspace.connection() as db:
        with pytest.raises(FrameworkError, match="before a provider"):
            require_prepared_materials(repo, db, config)
    prepare_user_materials(repo, manifest, parser)
    with repo.workspace.connection() as db:
        require_prepared_materials(repo, db, config)
