"""Explicitly staged uploads enter the existing P1a admission path.

The topic manifest authorizes file locations. A Policy decision selects content
by hash; it never supplies a filesystem path or fabricates a search result.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import tempfile

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.store import canonical, digest, has_table
from ..p1a.db import now
from ..p1a.ingest import processing_scope, scoped_source_key
from ..scout.admission import AdmissionRunner, source_state, preflight_admission, record_source_receipt
from ..scout.db import ensure_schema as ensure_scout


def _database_file(conn):
    return next((Path(item[2]).resolve() for item in conn.execute("PRAGMA database_list")
                 if item[1] == "main" and item[2]), None)


def _sha(path):
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def upload_reference(conn, document_sha256):
    scope = processing_scope(conn)
    suffix = "-" + hashlib.sha256(scope.encode()).hexdigest()[:16] if scope else ""
    return "upload-" + document_sha256 + suffix


def staged_documents(conn) -> list[dict]:
    """Read the actual database's sibling manifest; no schema or runtime writes."""
    database = _database_file(conn)
    if database is None:
        return []
    manifest = database.parent / "topic.json"
    if not manifest.is_file():
        return []
    try:
        spec = json.loads(manifest.read_text(encoding="utf-8"))
        documents = spec.get("documents") or []
        if not isinstance(documents, list):
            raise ValueError("documents must be a list")
        result = []
        mode = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            recorded = dict(conn.execute("SELECT key,value FROM meta WHERE key IN ('research_mode','run_mode')"))
            mode = "live" if "live" in recorded.values() else recorded.get("run_mode")
        for item in documents:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ValueError("a staged document needs its manifest path")
            expected = item.get("sha256", item.get("document_sha256"))
            if not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected):
                raise ValueError("a staged document needs its complete sha256")
            if os.name != "nt" and PureWindowsPath(item["path"]).is_absolute():
                # An original Windows location is evidence, not a POSIX relative path.
                path = PureWindowsPath(item["path"])
                location, exists = item["path"], False
            else:
                path = Path(item["path"])
                path = (path if path.is_absolute() else database.parent / path).resolve()
                location, exists = str(path), path.is_file()
            result.append({"source": "uploads", "document_sha256": expected.lower(),
                           "title": item.get("title") or path.stem, "path": location, "exists": exists,
                           **source_state(conn, document_sha256=expected.lower(), source_ref=upload_reference(conn, expected.lower()), mode=mode)})
        return result
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise FrameworkError("upload_manifest_invalid", "The staged document manifest is unreadable or lacks content bindings") from error


def select_upload(conn, decision) -> dict:
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)
    parameters = value.get("parameters") or {}
    if any(key in parameters or key in value for key in ("path", "document", "document_path", "source_path", "parser_workspace")):
        raise FrameworkError("upload_path_not_authorized", "Select a staged document by sha256, never by a model-supplied path")
    if parameters.get("source", "uploads") != "uploads":
        raise FrameworkError("upload_selection_invalid", "This command does not select the staged upload source")
    requested, target = parameters.get("document_sha256"), value.get("target")
    if requested and target and requested != target:
        raise FrameworkError("upload_selection_mismatch", "The document selector and target disagree")
    selected_hash = requested or target
    documents = staged_documents(conn)
    if not documents:
        raise FrameworkError("upload_missing", "No documents are staged in this workspace manifest")
    if selected_hash:
        if not isinstance(selected_hash, str):
            raise FrameworkError("upload_selection_invalid", "A document selection must be a sha256 string")
        selected = next((item for item in documents if item["document_sha256"] == selected_hash.lower()), None)
        if selected is None:
            raise FrameworkError("upload_not_staged", "The requested document hash is absent from the authorized manifest")
    elif len(documents) == 1:
        selected = documents[0]
    else:
        raise FrameworkError("upload_selection_required", "Multiple staged documents require an exact document_sha256")
    scope = processing_scope(conn)
    if scope:
        from .research_rounds import original_inputs
        if selected["document_sha256"] not in {item["document_sha256"] for item in original_inputs(conn, round_id=scope)}:
            raise FrameworkError("upload_not_authorized", "Fresh processing requires an original PDF explicitly frozen for this round")
    if not selected["exists"]:
        raise FrameworkError("upload_missing", "The selected staged document is missing")
    path = Path(selected["path"])
    try:
        if not path.is_file():
            raise FrameworkError("upload_missing", "The selected staged document is missing")
        actual = _sha(path)
    except OSError as error:
        raise FrameworkError("upload_missing", "The selected staged document cannot be read") from error
    if actual != selected["document_sha256"]:
        raise FrameworkError("upload_hash_mismatch", "The staged document bytes changed after authorization")
    return selected


def _snapshot_bytes(selected):
    try:
        raw = Path(selected["path"]).read_bytes()
    except OSError as error:
        raise FrameworkError("upload_missing", "The selected upload became unavailable before admission") from error
    if hashlib.sha256(raw).hexdigest() != selected["document_sha256"]:
        raise FrameworkError("upload_hash_mismatch", "The upload changed after resource selection")
    return raw


def _verify_snapshot(path, expected):
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or not stat.S_ISREG(info.st_mode):
            raise FrameworkError("upload_snapshot_conflict", "An admitted snapshot must be a regular immutable file")
        if _sha(path) != expected:
            raise FrameworkError("upload_snapshot_conflict", "Existing admitted snapshot bytes differ; they will not be overwritten")
    except OSError as error:
        raise FrameworkError("upload_snapshot_unavailable", "The admitted snapshot cannot be inspected") from error


def _publish_snapshot(workspace, selected, raw):
    """Adapt archived storage.blobs.publish_immutable's flushed-inode publication.

    The retired blob repository is not restored. Publication never replaces a
    winning file, and both reused and newly published bytes are verified.
    """
    directory = workspace / "inputs" / "admitted"
    for parent in (directory, directory.parent):
        if parent.exists():
            info = parent.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise FrameworkError("upload_snapshot_conflict", "Admitted snapshots cannot be published through directory links")
    snapshot = directory / (selected["document_sha256"] + (Path(selected["path"]).suffix.lower() or ".bin"))
    if snapshot.exists() or snapshot.is_symlink():
        _verify_snapshot(snapshot, selected["document_sha256"])
        return snapshot
    directory.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".upload-", delete=False) as handle:
            temporary = handle.name
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, snapshot)
        except FileExistsError:
            pass
    finally:
        if temporary is not None:
            Path(temporary).unlink()
    _verify_snapshot(snapshot, selected["document_sha256"])
    return snapshot


def admit_upload(dispatcher, decision, db, job_id) -> dict:
    """Reuse AdmissionRunner/P1a; no author, stage Review or promotion is run."""
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)
    selected = select_upload(db.conn, value)
    mode = dispatcher.mode
    if mode not in {"fake", "live"}:
        raise FrameworkError("invalid_mode", "Upload admission requires an explicit fake or live mode")
    config = getattr(dispatcher, "admission_model_config", None)
    sections = (value.get("parameters") or {}).get("section_ids")
    preflight_admission(db.conn, mode=mode, model_config=config, parser_config=getattr(dispatcher, "parser_config", None),
                        budget_microusd=value["budget_microusd"], document=selected["path"],
                        paper_id=selected.get("paper_id"), section_ids=sections,
                        document_sha256=selected["document_sha256"])
    database = _database_file(db.conn)
    if database is None or database.name != "research.db":
        raise FrameworkError("workspace_database_mismatch", "Upload admission requires this workspace's actual research.db")
    raw = _snapshot_bytes(selected)
    require_job(db.conn, job_id)
    snapshot = _publish_snapshot(database.parent, selected, raw)
    # Only explicit admission writes schemas. Resource observations above are pure reads.
    ensure_scout(db)
    scope = processing_scope(db.conn, writing=True)
    hit_id = upload_reference(db.conn, selected["document_sha256"])
    with db.transaction() as conn:
        conn.execute("INSERT OR IGNORE INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,"
                     "status,relevance,pdf_path,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (hit_id, "", "uploads", selected["document_sha256"], selected["title"], "[]", "", "", "",
                      "reference", 0, str(snapshot), scoped_source_key("upload:" + selected["document_sha256"], scope), now()))
    db.event("policy", "upload_reference_admission", hit_id,
             {"job_id": job_id, "source": "uploads", "document_sha256": selected["document_sha256"],
              "manifest_source_path": selected["path"], "snapshot_path": str(snapshot)})
    runner = AdmissionRunner(database.parent)
    try:
        result = runner.run(hit_id, document=snapshot, mode=mode, model_config=config,
                            parser_config=getattr(dispatcher, "parser_config", None),
                            budget_microusd=value["budget_microusd"], section_ids=sections)
    finally:
        runner.close()
    paper = db.fetchone("SELECT * FROM papers WHERE paper_id=?", (result.get("paper_id"),)) if result.get("paper_id") else None
    if paper and paper["raw_sha256"] != selected["document_sha256"]:
        raise FrameworkError("upload_hash_mismatch", "Admitted paper bytes differ from the selected manifest content")
    if result["status"] == "admitted":
        if paper is None:
            raise FrameworkError("paper_binding_missing", "Admission has no actual persisted paper")
        require_job(db.conn, job_id, publish=True)
        stamp = now()
        corpus_data = {
            "reference_id": hit_id,
            "paper_id": paper["paper_id"],
            "title": paper["title"],
            "raw_sha256": paper["raw_sha256"],
            "source_path": str(snapshot),
            "status": "admitted",
            "created_at": stamp,
        }
        with db.transaction() as conn:
            if has_table(conn, "research_commands"):
                mat_payload = {"material_kind": "corpus", "material_id": hit_id, "data": corpus_data}
                conn.execute(
                    "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO NOTHING",
                    (f"material:corpus:{hit_id}", digest(mat_payload), "research_material", job_id, canonical(mat_payload), stamp),
                )
    return record_source_receipt(db, job_id, {**result, "source": "uploads", "document_sha256": selected["document_sha256"],
            "paper_sha256": paper["raw_sha256"] if paper else None, "snapshot_path": str(snapshot), "scientific_acceptance": False})
