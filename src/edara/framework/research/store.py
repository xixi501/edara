"""Append-only scientific records, sharing jobs/calls/decisions/events.

The family/head/dependency pattern is adapted from the archived
proposal_facts._put_proposal/_proposal_current, not its legacy repository.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def has_table(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def require_research_job(conn, job_id, publish=False):
    """Keep local R1 fixtures usable; bound executions always pass the runtime fence."""
    from ..execution.context import current_context, require_job
    cursor = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,))
    value = cursor.fetchone()
    job = dict(zip((column[0] for column in cursor.description), value)) if value else {}
    if current_context(conn) is None and job and not job.get("execution_id"):
        return None
    return require_job(conn, job_id, publish=publish)


@contextmanager
def transaction(conn: sqlite3.Connection):
    if conn.in_transaction:
        raise RuntimeError("Research mutations require a top-level transaction")
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS research_contracts (
    version_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_heads (
    artifact_id TEXT PRIMARY KEY, version_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_versions (
    version_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, kind TEXT NOT NULL,
    revision_number INTEGER NOT NULL, parent_version_id TEXT, lineage_id TEXT NOT NULL,
    content_hash TEXT NOT NULL, canonicalization_version TEXT NOT NULL,
    topic_contract_version TEXT NOT NULL, payload_json TEXT NOT NULL,
    dependencies_json TEXT NOT NULL, evidence_json TEXT NOT NULL,
    materials_json TEXT NOT NULL, requirements_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL, job_id TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(artifact_id, revision_number)
);
CREATE TABLE IF NOT EXISTS research_selection (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), selection_revision INTEGER NOT NULL,
    version_id TEXT NOT NULL, decision_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_promotions (
    decision_id TEXT PRIMARY KEY, version_id TEXT NOT NULL, selection_revision INTEGER NOT NULL,
    job_id TEXT NOT NULL, receipt_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_commands (
    idempotency_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, kind TEXT NOT NULL,
    job_id TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_rollbacks (
    decision_id TEXT PRIMARY KEY, selection_revision INTEGER NOT NULL UNIQUE,
    target_version_id TEXT, job_id TEXT NOT NULL, receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_versions_artifact ON research_versions(artifact_id,revision_number);
"""


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    # Immutable records cannot be silently edited even by an alternate entrypoint.
    for table in ("research_contracts", "research_versions", "research_promotions", "research_commands", "research_rollbacks"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()} "
                         f"BEFORE {operation} ON {table} BEGIN "
                         "SELECT RAISE(ABORT,'immutable research record'); END")
    conn.commit()
