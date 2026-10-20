"""Explicit PDF delivery reparses only incompatible continuation material."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from edara.framework.profiles.live import preview, settings
from edara.framework.providers import live
from edara.framework.storage import live_repository, user_materials
from edara.framework.storage.continuation_compatibility import (
    current_source_manifest, current_runtime_identity, plan_continuation)
from edara.framework.storage.fulltexts import usage
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import Workspace
from test_live_profile import PARSER, public_case
from test_live_provider import config


def parser_identity(version):
    return ParserIdentity(name="fixture", version=version, config={}, resources_sha256="a" * 64)


class Parser:
    def __init__(self, sources, versions):
        self.sources, self.versions, self.calls = sources, versions, []

    def parse(self, raw):
        checksum = hashlib.sha256(raw).hexdigest()
        title = self.sources[checksum]
        self.calls.append(checksum)
        text = title + "\nEvidence remains conditional and requires independent review."
        return ParsedDocument(parser=parser_identity(self.versions[checksum]), text=text,
            structure={"title": title}, spans=(ParsedSpan(key="p1", page=1, start=0, end=len(text), origin="fixture"),))


def rows(repo, table):
    with repo.workspace.connection() as db:
        return [dict(row) for row in db.execute("SELECT * FROM " + table + " WHERE run_id=? ORDER BY rowid", (repo.run_id,))]


def setup(tmp_path, monkeypatch, change="none", *, limit=10):
    papers, sources, old_versions = [], {}, {}
    for index in range(2):
        title = f"Independent source {index}"
        raw = ("%PDF-1.7\n" + title + "\n%%EOF").encode()
        path = tmp_path / f"source-{index}.pdf"
        path.write_bytes(raw)
        checksum = hashlib.sha256(raw).hexdigest()
        sources[checksum] = title
        old_versions[checksum] = "v1" if change == "parser" and index == 1 else "v2"
        papers.append({"reference_id": f"paper-{index}", "title": title, "path": str(path),
                       "doi": None if change == "raw_new_source" else f"10.1000/continuation-{index}",
                       "expected_sha256": checksum})
    public = public_case()
    public["references"] = [{"reference_id": p["reference_id"], "title": p["title"]} for p in papers]
    public["source_boundary"]["allowed_reference_ids"] = [p["reference_id"] for p in papers]
    prepared = preview(public, config().models, PARSER,
        material_protocol={"initial_materials": "user_provided", "supplemental_search": True,
                           "required_reference_ids": [p["reference_id"] for p in papers]},
        retrieval={"max_sources": limit})
    frozen = LiveRunConfig.model_validate(prepared["config"])
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda cfg, parser: {
        "status": "ready", "settings": settings(cfg, parser),
        "parser_identity": parser_identity("v2").model_dump(mode="json")})
    monkeypatch.setattr(live, "send_raw", lambda *_: pytest.fail("Material continuation must not send a model request"))
    workspace = Workspace.create(tmp_path / "workspace", mode="live")
    original = live_repository.create_live_run(workspace, "materials", frozen, PARSER)
    manifest = {"schema_version": "edara.user-papers/v1", "documents": papers}
    original_parser = Parser(sources, old_versions)
    assert user_materials.prepare_user_materials(original, manifest, original_parser)["status"] == "ready"
    originals = {table: rows(original, table) for table in (
        "sources", "documents", "user_material_imports", "user_material_batches", "imported_fulltext_facts", "operations")}
    target = deepcopy(manifest)
    if change.startswith("raw"):
        raw = ("%PDF-1.7\n" + papers[1]["title"] + "\nExplicit revised source bytes\n%%EOF").encode()
        Path(target["documents"][1]["path"]).write_bytes(raw)
        checksum = hashlib.sha256(raw).hexdigest()
        target["documents"][1]["expected_sha256"] = checksum
        sources[checksum] = papers[1]["title"]
    target_parser = Parser(sources, {key: "v2" for key in sources})
    with workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (original.run_id,))
    files, runtime = current_source_manifest(), current_runtime_identity()
    inputs = {"target_config": frozen.model_dump(mode="json"), "target_parser": parser_identity("v2").model_dump(mode="json"),
        "target_sources": user_materials.preview_papers(target, frozen)["papers"],
        "source_identity": {"predecessor_source_version": None,
            "old_files": files, "new_files": deepcopy(files), "old_runtime": runtime, "new_runtime": deepcopy(runtime)}, "changes": []}
    if change == "parser_code":
        path = "edara/framework/literature/parser.py"
        inputs["source_identity"]["old_files"][path] = "0" * 64
        inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
            "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["parsed"],
            "reason": "Revalidate parsing after a code change despite the same parser identity"}]
    with workspace.connection() as db:
        inputs["source_identity"]["predecessor_source_version"] = original._info(db)["source_version"]
        db.execute("BEGIN")
        plan = plan_continuation(original, db, **inputs)
    return original, frozen, target, target_parser, plan, originals


def successor(original, frozen, plan):
    return live_repository.create_live_run(original.workspace, "materials", frozen, PARSER,
        predecessor_run_id=original.run_id, expected_scientific_continuation=plan)


@pytest.mark.parametrize("change", ["none", "raw", "raw_new_source", "parser"])
def test_continuation_reprepares_only_changed_pdf_or_parser_and_replays_without_imports(tmp_path, monkeypatch, change):
    original, frozen, manifest, parser, plan, old_rows = setup(tmp_path, monkeypatch, change)
    expected_parses = int(change != "none")
    assert sum(d["status"] != "retained" for d in plan["documents"]) == expected_parses
    current = successor(original, frozen, plan)
    imports = rows(current, "user_material_imports")
    assert len(imports) == 2 and sum(row["document_id"] is None for row in imports) == expected_parses
    assert not rows(current, "imported_fulltext_facts")
    assert all(item["status"] == "awaiting_delivery" and not item["parsed"] for item in user_materials.public_material_state(current))
    assert user_materials.prepare_user_materials(current, None, parser)["status"] == "not_ready"
    assert not parser.calls
    result = user_materials.prepare_user_materials(current, manifest, parser)
    assert result["status"] == "ready" and len(parser.calls) == expected_parses
    from edara.framework.storage.scientific_continuation import verify_continuation
    with current.workspace.connection() as db:
        db.execute("BEGIN")
        verified = verify_continuation(current, db, plan)
        assert verified["plan_sha256"] == plan["plan_sha256"]
    assert len(rows(current, "documents")) == 2 + expected_parses
    current_imports = rows(current, "user_material_imports")
    if change == "raw_new_source":
        assert current_imports[1]["source_id"] != old_rows["user_material_imports"][1]["source_id"]
        with current.workspace.connection() as db:
            active = {r[0] for r in db.execute("SELECT source_id FROM source_targets WHERE run_id=?", (current.run_id,))}
        assert old_rows["user_material_imports"][1]["source_id"] not in active
    else:
        assert [r["source_id"] for r in current_imports] == [r["source_id"] for r in old_rows["user_material_imports"]]
    for old, new in zip(old_rows["user_material_imports"], current_imports):
        if old["reference_id"] == "paper-0" or change == "none":
            assert old["document_id"] == new["document_id"]
        else:
            assert old["document_id"] != new["document_id"]
    assert len(rows(current, "imported_fulltext_facts")) == 2
    with current.workspace.connection() as db:
        assert usage(db, "materials")["completed_unique"] == 2 + int(change.startswith("raw"))
        before = [dict(r) for r in db.execute("SELECT * FROM operations ORDER BY operation_id")]
    reopened = Workspace(current.workspace.root).run(current.run_id)
    assert user_materials.prepare_user_materials(reopened, None, parser) == result
    assert user_materials.prepare_user_materials(reopened, manifest, parser) == result
    with reopened.workspace.connection() as db:
        db.execute("BEGIN")
        assert verify_continuation(reopened, db, plan) == verified
    assert len(parser.calls) == expected_parses and not rows(current, "operations")
    with current.workspace.connection() as db:
        assert [dict(r) for r in db.execute("SELECT * FROM operations ORDER BY operation_id")] == before
    assert all(rows(original, table) == values for table, values in old_rows.items())


@pytest.mark.parametrize("boundary", ["after_import_bytes", "after_import_saved", "after_import_document"])
def test_partial_material_delivery_recovers_from_saved_bytes_without_duplicate_parse(tmp_path, monkeypatch, boundary):
    original, frozen, manifest, parser, plan, _ = setup(tmp_path, monkeypatch, "raw")
    current = successor(original, frozen, plan)
    hit = []
    def fault(at, identity):
        if at == boundary and not hit:
            hit.append(identity)
            raise RuntimeError("material boundary")
    with pytest.raises(RuntimeError, match="material boundary"):
        user_materials.prepare_user_materials(current, manifest, parser, fault)
    for paper in manifest["documents"]:
        Path(paper["path"]).unlink()
    reopened = Workspace(current.workspace.root).run(current.run_id)
    result = user_materials.prepare_user_materials(reopened, None, parser)
    assert result["status"] == "ready" and len(parser.calls) == 1
    assert len(rows(reopened, "imported_fulltext_facts")) == 2
    assert user_materials.prepare_user_materials(reopened, None, parser) == result and len(parser.calls) == 1


def test_changed_source_cannot_reuse_old_batch_to_bypass_campaign_fulltext_quota(tmp_path, monkeypatch):
    original, frozen, manifest, parser, plan, old_rows = setup(tmp_path, monkeypatch, "raw", limit=2)
    current = successor(original, frozen, plan)
    with pytest.raises(FrameworkError) as error:
        user_materials.prepare_user_materials(current, manifest, parser)
    assert error.value.code == "resource_limit" and not parser.calls
    assert not rows(current, "imported_fulltext_facts")
    assert not all(item["parsed"] for item in user_materials.public_material_state(current))
    with original.workspace.connection() as db:
        assert usage(db, "materials")["completed_unique"] == 2
    assert all(rows(original, table) == values for table, values in old_rows.items())


def test_continuation_material_indexes_rollback_with_the_new_run(tmp_path, monkeypatch):
    original, frozen, _, _, plan, old_rows = setup(tmp_path, monkeypatch)
    real_initialize = user_materials.initialize_continuation_materials
    def interrupted(repo, db, selected):
        assert db.in_transaction
        real_initialize(repo, db, selected)
        assert db.in_transaction and db.execute("SELECT 1 FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone()
        raise RuntimeError("rollback continuation materials")
    monkeypatch.setattr(user_materials, "initialize_continuation_materials", interrupted)
    with pytest.raises(RuntimeError, match="rollback continuation materials"):
        successor(original, frozen, plan)
    with original.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM user_material_batches").fetchone()[0] == 1
    assert all(rows(original, table) == values for table, values in old_rows.items())


def test_new_parse_must_match_the_sealed_continuation_parser(tmp_path, monkeypatch):
    original, frozen, manifest, parser, plan, _ = setup(tmp_path, monkeypatch, "parser")
    current = successor(original, frozen, plan)
    parser.versions = {key: "unexpected" for key in parser.versions}
    result = user_materials.prepare_user_materials(current, manifest, parser)
    assert result["status"] == "not_ready" and result["missing"][0]["reason"] == "identity_conflict"
    assert len(parser.calls) == 1
    assert user_materials.prepare_user_materials(current, None, parser) == result and len(parser.calls) == 1


def test_actual_reparse_after_code_change_restores_only_missing_document_heads(tmp_path, monkeypatch):
    original, frozen, manifest, parser, plan, old_rows = setup(tmp_path, monkeypatch, "parser_code")
    assert all(row["status"] == "invalidated" for row in plan["documents"])
    current = successor(original, frozen, plan)
    assert not rows(current, "document_heads")
    result = user_materials.prepare_user_materials(current, manifest, parser)
    assert result["status"] == "ready" and len(parser.calls) == 2
    assert len(rows(current, "documents")) == len(rows(current, "document_heads")) == 2
    assert {row["document_id"] for row in rows(current, "document_heads")} == {
        row["document_id"] for row in old_rows["documents"]}
    assert user_materials.prepare_user_materials(current, None, parser) == result and len(parser.calls) == 2


def test_revalidated_cache_does_not_restore_invalid_science_or_replace_a_newer_head(tmp_path, monkeypatch):
    from edara.framework.domain.science import DocumentRevision, Source
    from edara.framework.literature.parser import FixtureParser
    from test_scientific_continuation import stage, planned, successor as science_successor
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    path = "edara/framework/literature/parser.py"
    inputs["source_identity"]["old_files"][path] = "0" * 64
    inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
        "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["parsed"],
        "reason": "Recheck the same parse under the changed implementation"}]
    plan = planned(fixture, inputs)
    assert plan["artifacts"] and all(row["status"] == "invalidated" for row in plan["artifacts"])
    current = science_successor(fixture, plan)
    document = DocumentRevision.model_validate(current.inspect("document")[0])
    raw, text = current.binary.get(document.raw), current.blobs.get(document.text)
    parser = FixtureParser({raw: text})
    parsed = parser.parse(raw)
    assert parsed.parser == document.parser
    with current.workspace.transaction() as db:
        assert not db.execute("SELECT 1 FROM document_heads WHERE run_id=?", (current.run_id,)).fetchone()
        source = Source.model_validate_json(db.execute("SELECT data FROM sources WHERE run_id=? AND source_id=?",
            (current.run_id, document.source_id)).fetchone()[0])
        restored = current._store_document(db, source, document.raw, document.text, document.structure,
            parsed, current.run_id + ":parsed-again")
        assert restored.document_id == document.document_id
        assert db.execute("SELECT document_id FROM document_heads WHERE run_id=? AND source_id=?",
            (current.run_id, document.source_id)).fetchone()[0] == document.document_id
        assert all(not current._artifact_current(db, row) for row in current._target_artifacts(db, "method"))
        newer = parsed.model_copy(update={"parser": parsed.parser.model_copy(update={"version": "paragraphs/v2"})})
        next_document = current._store_document(db, source, document.raw, document.text, document.structure,
            newer, current.run_id + ":new-parser")
        current._store_document(db, source, document.raw, document.text, document.structure,
            parsed, current.run_id + ":old-cache-again")
        assert next_document.document_id != document.document_id
        assert db.execute("SELECT document_id FROM document_heads WHERE run_id=? AND source_id=?",
            (current.run_id, document.source_id)).fetchone()[0] == next_document.document_id
        assert all(not current._artifact_current(db, row) for row in current._target_artifacts(db, "method"))
    assert parser.parse_count == 1 and not rows(current, "operations")


def test_material_table_installation_does_not_commit_the_callers_transaction(tmp_path):
    from edara.framework.domain.science import SourceCandidate
    from edara.framework.storage.continuation_compatibility import VERSION
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("ddl", 100000)
    workspace.configure_account("fake")
    original = workspace.create_run("proposal_supported", "ddl")
    with workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (original.run_id,))
    current = workspace.create_run("proposal_supported", "ddl")
    sha = "1" * 64
    candidate = SourceCandidate(provider="local", record_id=sha, title="Explicit pending source",
        pdf_url=f"local://{sha}/document.pdf").model_dump(mode="json")
    plan = {"schema_version": VERSION, "source_run_id": original.run_id, "target_id": "method", "documents": [],
        "compatibility_inputs": {"target_sources": [{"reference_id": "pending", "raw_sha256": sha,
            "raw_size_bytes": 80, "candidate": candidate}], "target_parser": parser_identity("v2").model_dump(mode="json")}}
    plan["plan_sha256"] = digest(plan)
    with workspace.connection() as db:
        assert not user_materials._exists(db)
        before = db.execute("SELECT count(*) FROM sources").fetchone()[0]
    with pytest.raises(RuntimeError, match="after native DDL"):
        with workspace.transaction() as db:
            user_materials.initialize_continuation_materials(current, db, plan)
            assert db.in_transaction and user_materials._exists(db)
            raise RuntimeError("after native DDL")
    with workspace.connection() as db:
        assert not user_materials._exists(db)
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == before
