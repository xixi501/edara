"""Campaign full-text counts derive from saved, validated PDF bytes, not attempts."""
from __future__ import annotations

import hashlib
import json

from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from ..providers.literature import validate_pdf_response
from .blobs import canonical
from .run_repository import RunRepository
from .workspace import dump


SQL = """
CREATE TABLE IF NOT EXISTS campaign_retrieval_limits(
 campaign_id TEXT PRIMARY KEY REFERENCES campaigns,
 max_searches INTEGER NOT NULL CHECK(max_searches>=0),
 max_fulltexts INTEGER NOT NULL CHECK(max_fulltexts>=0));
CREATE TABLE IF NOT EXISTS fulltext_facts(
 operation_id TEXT PRIMARY KEY REFERENCES operations,
 run_id TEXT NOT NULL REFERENCES runs,
 campaign_id TEXT NOT NULL REFERENCES campaigns,
 response_ref TEXT NOT NULL,
 content_sha256 TEXT,
 outcome TEXT NOT NULL CHECK(outcome IN ('complete','unavailable')),
 data TEXT NOT NULL,
 CHECK((outcome='complete' AND content_sha256 IS NOT NULL)
    OR (outcome='unavailable' AND content_sha256 IS NULL)));
CREATE TABLE IF NOT EXISTS imported_fulltext_facts(
 run_id TEXT NOT NULL REFERENCES runs,
 import_id TEXT NOT NULL,
 campaign_id TEXT NOT NULL REFERENCES campaigns,
 content_sha256 TEXT NOT NULL,
 data TEXT NOT NULL,
 PRIMARY KEY(run_id,import_id));
"""

MAX_PDF_BYTES = 32 * 1024 * 1024
VALIDATION_RULE = "saved-source-bound-pdf-bytes/v1"


def configure(workspace, campaign_id, max_searches, max_fulltexts):
    """Freeze the original campaign limits; schema installation is explicit."""
    if any(type(value) is not int or value < 0 for value in (max_searches, max_fulltexts)):
        raise FrameworkError("invalid_budget", "Retrieval limits require nonnegative integers")
    with workspace.transaction() as db:
        if not db.execute("SELECT 1 FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone():
            raise FrameworkError("invalid_budget", "Retrieval limits require an existing campaign")
        row = db.execute("SELECT max_searches,max_fulltexts FROM campaign_retrieval_limits WHERE campaign_id=?",
                         (campaign_id,)).fetchone()
        if row and tuple(row) != (max_searches, max_fulltexts):
            raise FrameworkError("identity_conflict", "Campaign retrieval limits cannot be reset")
        db.execute("INSERT OR IGNORE INTO campaign_retrieval_limits VALUES (?,?,?)",
                   (campaign_id, max_searches, max_fulltexts))
    return {"campaign_id": campaign_id, "max_searches": max_searches, "max_fulltexts": max_fulltexts}


def classify(payload, source_id, url, *, max_bytes=MAX_PDF_BYTES):
    """Validate complete bytes without parsing, scientific acceptance or DB locks."""
    if (not isinstance(source_id, str) or not source_id or not isinstance(url, str) or not url
            or type(max_bytes) is not int or max_bytes < 1):
        raise FrameworkError("invalid_operation", "PDF classification needs its original source, URL and size limit")
    if isinstance(payload, dict) and (payload.get("source_id") != source_id or payload.get("requested_url") != url):
        raise FrameworkError("source_mismatch", "PDF response differs from its original source binding")
    try:
        raw = validate_pdf_response(payload, source_id, url, max_bytes=max_bytes)
    except FrameworkError as error:
        if error.code not in {"fetch_failed", "fetch_invalid"}:
            raise  # A mismatched identity cannot release an unresolved reservation.
        return {"outcome": "unavailable", "content_sha256": None, "size_bytes": None,
                "diagnostic": error.code, "validation_rule": VALIDATION_RULE}
    return {"outcome": "complete", "content_sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw), "diagnostic": None, "validation_rule": VALIDATION_RULE}


def _captured(repo, db, operation_id):
    row = repo._operation(db, operation_id)
    if row["kind"] != "fetch" or row["campaign_id"] != repo._info(db)["campaign_id"]:
        raise FrameworkError("unauthorized", "Full-text facts require a fetch owned by this run and campaign")
    if row["phase"] not in {"received", "received_unsettled"} or not row["response_ref"]:
        raise FrameworkError("unbound_response", "Full-text classification requires the captured original response")
    return {name: row[name] for name in ("operation_id", "run_id", "campaign_id", "task_id", "request_ref", "response_ref")}


def record(repo, operation_id, response):
    with repo.workspace.connection() as db:
        captured = _captured(repo, db, operation_id)
    reference = ScopedBlob.model_validate_json(captured["response_ref"])
    supplied = canonical(response)
    if len(supplied) != reference.size_bytes or hashlib.sha256(supplied).hexdigest() != reference.sha256:
        raise FrameworkError("unbound_response", "Supplied fetch response differs from its captured bytes")
    saved = repo.blobs.get(reference)
    request = repo.blobs.get(ScopedBlob.model_validate_json(captured["request_ref"]))
    body = request.get("request", {})
    config = repo.live_config()
    classification = classify(saved.get("payload") if isinstance(saved, dict) else None, body.get("source_id"), body.get("url"),
        max_bytes=config.retrieval.max_pdf_bytes if config else MAX_PDF_BYTES)
    fact = {**captured, **classification}
    # Decoding, hashing and immutable file reads finish before this short write.
    with repo.workspace.transaction() as db:
        if _captured(repo, db, operation_id) != captured:
            raise FrameworkError("identity_conflict", "Fetch binding changed during classification")
        old = db.execute("SELECT data FROM fulltext_facts WHERE operation_id=?", (operation_id,)).fetchone()
        if old:
            if json.loads(old[0]) != fact:
                raise FrameworkError("identity_conflict", "An immutable full-text fact cannot be replaced")
            return json.loads(old[0])
        db.execute("INSERT INTO fulltext_facts VALUES (?,?,?,?,?,?,?)", (operation_id, repo.run_id,
            captured["campaign_id"], captured["response_ref"], fact["content_sha256"], fact["outcome"], dump(fact)))
    return fact


def usage(db, campaign_id):
    """Only counts cross run boundaries; no material or scoped references escape."""
    limits = db.execute("SELECT max_searches,max_fulltexts FROM campaign_retrieval_limits WHERE campaign_id=?",
                        (campaign_id,)).fetchone()
    if limits is None:
        raise FrameworkError("invalid_budget", "Campaign retrieval limits have not been explicitly configured")
    has_imports = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_fulltext_facts'").fetchone()
    query = "SELECT content_sha256 FROM fulltext_facts WHERE campaign_id=? AND outcome='complete'"
    parameters = (campaign_id,)
    if has_imports:
        query += " UNION ALL SELECT content_sha256 FROM imported_fulltext_facts WHERE campaign_id=?"
        parameters += (campaign_id,)
    completed = db.execute("SELECT COUNT(DISTINCT content_sha256) FROM (" + query + ")", parameters).fetchone()[0]
    pending = db.execute("SELECT COUNT(*) FROM operations o LEFT JOIN fulltext_facts f USING(operation_id) "
        "WHERE o.campaign_id=? AND o.kind='fetch' AND (o.phase IN ('dispatching','outcome_unknown') "
        "OR (o.phase IN ('received','received_unsettled') AND f.operation_id IS NULL))", (campaign_id,)).fetchone()[0]
    searches = db.execute("SELECT COUNT(*) FROM operations WHERE campaign_id=? AND kind='search'",
                          (campaign_id,)).fetchone()[0]
    return {"completed_unique": completed, "pending": pending, "used": completed + pending,
            "max_fulltexts": limits["max_fulltexts"], "max_searches": limits["max_searches"],
            "search_operations": searches}


def check_fetch_admission(db, campaign_id, operation_id):
    """Call inside the claim transaction, after handling received/unknown replay."""
    row = db.execute("SELECT campaign_id,kind,phase FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
    if not row or row["campaign_id"] != campaign_id or row["kind"] != "fetch":
        raise FrameworkError("unauthorized", "Fetch admission requires the original campaign operation")
    if row["phase"] not in {"prepared", "not_sent"}:
        return "Fetch already has an in-flight or received outcome; reuse its recorded status"
    counts = usage(db, campaign_id)
    if counts["used"] >= counts["max_fulltexts"]:
        return "Campaign full-text allowance is occupied by complete PDFs or unresolved fetches"
    return None


def check_search_admission(db, campaign_id, operation_id):
    """Call before inserting a logical search operation in the prepare transaction."""
    old = db.execute("SELECT campaign_id,kind FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
    if old:
        if old["campaign_id"] != campaign_id or old["kind"] != "search":
            raise FrameworkError("identity_conflict", "Search identity belongs to another campaign or operation kind")
        return None
    counts = usage(db, campaign_id)
    if counts["search_operations"] >= counts["max_searches"]:
        return "Campaign logical search allowance is exhausted"
    return None


def backfill_saved(workspace, campaign_id):
    """Explicitly classify historical saved fetches; never send or import materials."""
    with workspace.connection() as db:
        usage(db, campaign_id)  # Require the explicit original campaign limits.
        operations = [tuple(row) for row in db.execute("SELECT o.run_id,o.operation_id,o.response_ref FROM operations o "
            "LEFT JOIN fulltext_facts f USING(operation_id) WHERE o.campaign_id=? AND o.kind='fetch' "
            "AND o.response_ref IS NOT NULL AND f.operation_id IS NULL ORDER BY o.rowid", (campaign_id,))]
    for run_id, operation_id, reference in operations:
        repo = RunRepository(workspace, run_id)
        response = repo.blobs.get(ScopedBlob.model_validate_json(reference))
        record(repo, operation_id, response)
    with workspace.connection() as db:
        classified = db.execute("SELECT COUNT(*) FROM fulltext_facts WHERE campaign_id=?", (campaign_id,)).fetchone()[0]
        return {"classified": classified, "usage": usage(db, campaign_id)}
