"""Explicit operator PDF imports. No model, HTTP or inherited scientific claims."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.materials import PapersManifest
from ..domain.science import BinaryBlob, ParsedDocument, Source, SourceCandidate
from ..domain.workspace import AdmissionWait
from .blobs import canonical, publish_immutable
from .science_sources import digest
from .workspace import dump


SQL = """
CREATE TABLE IF NOT EXISTS user_material_batches(
 run_id TEXT PRIMARY KEY REFERENCES runs, fingerprint TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user_material_imports(
 run_id TEXT NOT NULL REFERENCES runs, import_id TEXT NOT NULL, reference_id TEXT NOT NULL,
 source_id TEXT NOT NULL, raw_ref TEXT NOT NULL, document_id TEXT, error TEXT, data TEXT NOT NULL,
 PRIMARY KEY(run_id,import_id), UNIQUE(run_id,reference_id),
 FOREIGN KEY(run_id,source_id) REFERENCES sources);
"""


def _manifest(value):
    try:
        if isinstance(value, (str, Path)):
            value = json.loads(Path(value).read_bytes())
        return PapersManifest.model_validate(value)
    except (OSError, ValueError, ValidationError) as error:
        raise FrameworkError("invalid_papers_manifest", "An explicit user-papers/v1 PDF manifest is required") from error


def _read(paper, limit):
    path = Path(paper.path).absolute()
    try:
        for entry in (path, *path.parents):
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise FrameworkError("source_denied", "PDF imports cannot traverse filesystem links")
        if not path.is_file() or path.stat().st_size > limit:
            raise FrameworkError("invalid_pdf", "Imported PDF is missing or exceeds the frozen byte limit")
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError as error:
        raise FrameworkError("invalid_pdf", "Imported PDF cannot be read") from error
    if len(raw) > limit or not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
        raise FrameworkError("invalid_pdf", "A complete PDF within the frozen byte limit is required")
    sha = hashlib.sha256(raw).hexdigest()
    if paper.expected_sha256 is not None and paper.expected_sha256 != sha:
        raise FrameworkError("identity_conflict", "Imported PDF differs from its declared content hash")
    return raw, sha


def _normal(text):
    return "".join(character for character in text.casefold() if character.isalnum())


def _title_matches(parsed, title):
    expected = _normal(title)
    if not expected:
        return False
    if parsed.parser.name == "fixture":
        return expected == _normal(parsed.structure.get("title", ""))
    document = parsed.structure.get("document", {})
    # The first first-page heading is a bibliographic check, not an occurrence
    # anywhere in an introduction or reference list.
    for node in document.get("texts", []):
        if node.get("label") in {"title", "section_header"} and any(
                location.get("page_no") == 1 for location in node.get("prov", [])):
            return expected == _normal(node.get("text", ""))
    return False


def _inputs(manifest, config=None):
    manifest = _manifest(manifest)
    if config is not None:
        from ..domain.live import LiveRunConfig
        config = LiveRunConfig.model_validate(config)
    limit = config.retrieval.max_pdf_bytes if config else 32 * 1024 * 1024
    expected = {s["reference_id"]: s["title"] for s in config.seed_sources} if config else {}
    required = set(config.material_protocol.required_reference_ids) if config else set()
    actual = {paper.reference_id for paper in manifest.documents}
    missing = [{"reference_id": key, "reason": "required_paper_missing"} for key in sorted(required - actual)]
    rows, binaries = [], {}
    for paper in manifest.documents:
        try:
            if paper.reference_id in expected and _normal(paper.title) != _normal(expected[paper.reference_id]):
                raise FrameworkError("source_mismatch", "A required reference is bound to a different paper title")
            raw, sha = _read(paper, limit)
            candidate = SourceCandidate(provider="local", record_id=sha, title=paper.title,
                authors=paper.authors, doi=paper.doi, arxiv_id=paper.arxiv_id, version=paper.version,
                pdf_url=f"local://{sha}/document.pdf")
            if config:
                from ..providers.live_literature import identity_hashes
                if set(config.retrieval.forbidden_identity_hashes).intersection(identity_hashes(candidate)):
                    raise FrameworkError("source_denied", "The imported source is excluded from this research task")
            rows.append({"reference_id": paper.reference_id, "title": paper.title,
                "content_sha256": sha, "size_bytes": len(raw), "origin": "user_import",
                "candidate": candidate.model_dump(mode="json")})
            binaries[paper.reference_id] = raw
        except FrameworkError as error:
            missing.append({"reference_id": paper.reference_id, "reason": error.code, "detail": str(error)})
    return sorted(rows, key=lambda row: row["reference_id"]), binaries, missing


def preview_papers(manifest, config=None):
    """Hash explicit inputs only; no parsing, credentials, run creation or network."""
    if manifest is None:
        return {"status": "not_ready", "missing": [{"reason": "papers_manifest_required"}], "papers": [], "fingerprint": None}
    try:
        rows, _, missing = _inputs(manifest, config)
    except FrameworkError as error:
        return {"status": "not_ready", "missing": [{"reason": error.code, "detail": str(error)}], "papers": [], "fingerprint": None}
    return {"status": "not_ready" if missing else "ready", "missing": missing,
            "papers": rows, "fingerprint": digest(rows) if not missing else None}


def _exists(db):
    return db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('user_material_batches','user_material_imports')").fetchone()[0] == 2


def public_material_state(repo, db=None):
    """Paths never enter worker catalogues or diagnosis; facts remain run scoped."""
    if db is None:
        with repo.workspace.connection() as connection:
            return public_material_state(repo, connection)
    if not _exists(db):
        return []
    rows = db.execute("SELECT reference_id,source_id,document_id,error,data FROM user_material_imports WHERE run_id=? ORDER BY reference_id", (repo.run_id,))
    return [{"reference_id": row[0], "source_id": row[1], "document_id": row[2],
        "status": "parse_failed" if row[3] else "parsed" if row[2] else "imported", "parsed": row[2] is not None,
        "error": row[3], "title": json.loads(row[4])["title"], "origin": "user_import",
        "content_sha256": json.loads(row[4])["content_sha256"]} for row in rows]


def require_prepared_materials(repo, db, config):
    if config.material_protocol.initial_materials != "user_provided":
        return
    items = public_material_state(repo, db)
    actual = {item["reference_id"] for item in items}
    required = set(config.material_protocol.required_reference_ids)
    if not items or required - actual or any(not item["parsed"] for item in items):
        raise FrameworkError("materials_not_ready", "All initial user papers must be prepared before a provider request")


def _receipt(repo):
    items = public_material_state(repo)
    with repo.workspace.connection() as db:
        row = db.execute("SELECT fingerprint FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone()
    missing = [{"reference_id": item["reference_id"], "reason": item["error"] or "not_parsed"}
               for item in items if not item["parsed"]]
    return {"status": "not_ready" if missing else "ready", "run_id": repo.run_id,
            "fingerprint": row[0] if row else None, "items": items, "missing": missing}


def _hook(fault, boundary, identity):
    if fault:
        fault(boundary, identity)


def _register(repo, rows, binaries, fault):
    from .fulltexts import SQL as fulltext_sql, usage
    with repo.workspace.connection() as db:
        db.executescript(SQL + fulltext_sql)
    fingerprint = digest(rows)
    live = repo.live_config()
    if live is not None:
        from ..domain.live import LiveRunConfig
        if LiveRunConfig.model_validate(live).material_protocol.initial_materials != "user_provided":
            raise FrameworkError("source_denied", "Importing papers requires a user-provided material protocol")
    with repo.workspace.connection() as db:
        saved = db.execute("SELECT fingerprint FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone()
    if saved:
        if saved[0] != fingerprint:
            raise FrameworkError("identity_conflict", "Initial imported materials cannot be replaced")
        return
    stored = [(row, BinaryBlob(run_id=repo.run_id, sha256=row["content_sha256"],
        size_bytes=row["size_bytes"], media_type="application/pdf")) for row in rows]
    intent = {"run_id": repo.run_id, "fingerprint": fingerprint,
              "papers": [{**row, "raw": ref.model_dump(mode="json")} for row, ref in stored]}
    intent_path = repo.root / "user-material-intent.json"
    publish_immutable(intent_path, canonical(intent))
    if intent_path.read_bytes() != canonical(intent):
        raise FrameworkError("identity_conflict", "A saved material import intent has different inputs")
    for row, ref in stored:
        if repo.binary.put(binaries[row["reference_id"]], "application/pdf") != ref:
            raise FrameworkError("identity_conflict", "Imported bytes changed after their prepared identity")
    _hook(fault, "after_import_bytes", repo.run_id)
    with repo.workspace.transaction() as db:
        old = db.execute("SELECT fingerprint FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone()
        if old:
            if old[0] != fingerprint:
                raise FrameworkError("identity_conflict", "Initial imported materials changed concurrently")
            return
        info = repo._info(db)
        tasks = db.execute("SELECT COUNT(*) FROM tasks WHERE run_id=?", (repo.run_id,)).fetchone()[0]
        if info["stopped"] or tasks != 1 or db.execute("SELECT 1 FROM operations WHERE run_id=?", (repo.run_id,)).fetchone():
            raise FrameworkError("unauthorized", "Initial papers must be imported before research calls begin")
        campaign = info["campaign_id"]
        if repo.workspace.identity["mode"] == "live":
            counts = usage(db, campaign)
            known = {r[0] for r in db.execute("SELECT content_sha256 FROM fulltext_facts WHERE campaign_id=? AND outcome='complete' UNION SELECT content_sha256 FROM imported_fulltext_facts WHERE campaign_id=?", (campaign, campaign))}
            extra = {row["content_sha256"] for row in rows} - known
            if counts["used"] + len(extra) > counts["max_fulltexts"]:
                raise FrameworkError("resource_limit", "User papers exceed the campaign's remaining distinct fulltext allowance")
        repo._question(db, "method")
        for row, raw_ref in stored:
            source = repo._register_source(db, row["candidate"], "method")
            identity = repo.run_id + ":import:" + row["reference_id"]
            data = {**row, "import_id": identity, "source_id": source.source_id, "raw": raw_ref.model_dump(mode="json")}
            db.execute("INSERT INTO user_material_imports VALUES (?,?,?,?,?,NULL,NULL,?)",
                (repo.run_id, identity, row["reference_id"], source.source_id, dump(raw_ref), dump(data)))
            db.execute("INSERT INTO imported_fulltext_facts VALUES (?,?,?,?,?)",
                (repo.run_id, identity, campaign, raw_ref.sha256, dump({"origin": "user_import", "raw": raw_ref.model_dump(mode="json")})))
        db.execute("INSERT INTO user_material_batches VALUES (?,?,?)", (repo.run_id, fingerprint, dump(rows)))
    _hook(fault, "after_import_saved", repo.run_id)


def prepare_user_materials(repo, manifest=None, parser=None, fault=None):
    """Prepare one new run, or resume its original saved imports without paths."""
    from ..runtime.ownership import own_run
    repo.verify_source_version()
    with own_run(repo.root):
        return _prepare_user_materials(repo, manifest, parser, fault)


def _prepare_user_materials(repo, manifest, parser, fault):
    if manifest is not None:
        rows, binaries, missing = _inputs(manifest, repo.live_config())
        if missing:
            return {"status": "not_ready", "run_id": repo.run_id, "items": rows, "missing": missing}
        _register(repo, rows, binaries, fault)
    else:
        with repo.workspace.connection() as db:
            saved = _exists(db) and db.execute("SELECT 1 FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone()
        if not saved:
            path = repo.root / "user-material-intent.json"
            if not path.is_file():
                return {"status": "not_ready", "run_id": repo.run_id, "items": [], "missing": [{"reason": "papers_manifest_required"}]}
            intent = json.loads(path.read_bytes())
            rows = [{key: value for key, value in row.items() if key != "raw"} for row in intent["papers"]]
            if intent.get("run_id") != repo.run_id or intent.get("fingerprint") != digest(rows):
                raise FrameworkError("corrupt_state", "The saved material intent differs from its run or fingerprint")
            binaries = {row["reference_id"]: repo.binary.get(BinaryBlob.model_validate(row["raw"])) for row in intent["papers"]}
            _register(repo, rows, binaries, fault)
    with repo.workspace.connection() as db:
        pending = [dict(row) for row in db.execute("SELECT * FROM user_material_imports WHERE run_id=? AND document_id IS NULL ORDER BY reference_id", (repo.run_id,))]
    if not any(item["error"] is None for item in pending):
        return _receipt(repo)
    if parser is None:
        from ..literature.parser import DoclingParser
        parser = DoclingParser(**repo.runtime_settings()["parser"], workspace=repo.root, workspace_lock=repo.workspace.root)
    for item in pending:
        identity = item["import_id"]
        # A saved deterministic preparation failure remains explicit; restarting
        # is not a hidden parser retry or a new import identity.
        if item["error"]:
            continue
        data = json.loads(item["data"])
        raw_ref = BinaryBlob.model_validate_json(item["raw_ref"])
        raw = repo.binary.get(raw_ref)
        try:
            parsed = ParsedDocument.model_validate(parser.parse(raw))
            if not _title_matches(parsed, data["title"]):
                raise FrameworkError("source_mismatch", "Parsed first-page title does not match the declared paper identity")
        except AdmissionWait as error:
            return {**_receipt(repo), "wait": {"reason": str(error), "code": error.code,
                                               "retry_at": error.retry_at}}
        except FrameworkError as error:
            with repo.workspace.transaction() as db:
                db.execute("UPDATE user_material_imports SET error=? WHERE run_id=? AND import_id=? AND document_id IS NULL", (error.code, repo.run_id, identity))
            continue
        _hook(fault, "after_import_parse", identity)
        text_ref, structure_ref = repo.blobs.put(parsed.text), repo.blobs.put(parsed.structure)
        with repo.workspace.transaction() as db:
            source = Source.model_validate_json(db.execute("SELECT data FROM sources WHERE run_id=? AND source_id=?", (repo.run_id, item["source_id"])).fetchone()[0])
            doc = repo._store_document(db, source, raw_ref, text_ref, structure_ref, parsed, identity)
            db.execute("UPDATE user_material_imports SET document_id=? WHERE run_id=? AND import_id=?", (doc.document_id, repo.run_id, identity))
        _hook(fault, "after_import_document", identity)
    return _receipt(repo)
