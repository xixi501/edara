"""P3 schema appended to the P2 research database."""
from __future__ import annotations

from ..p1a.db import Database
from ..p2.db import ensure_schema as ensure_p2_schema


SCHEMA = """
CREATE TABLE IF NOT EXISTS p3_proposals (
    proposal_id TEXT PRIMARY KEY,
    promoted_branch_id TEXT NOT NULL,
    method_id TEXT,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    content_md TEXT NOT NULL,
    content_json TEXT NOT NULL,
    content_sha256 TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p3_claims (
    claim_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    section TEXT NOT NULL,
    text TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_versions (
    version TEXT PRIMARY KEY,
    parent_version TEXT,
    scope_key TEXT NOT NULL,
    criteria_json TEXT NOT NULL,
    status TEXT NOT NULL,
    rationale TEXT NOT NULL,
    supporting_runs TEXT NOT NULL,
    validation TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_assignments (
    scope_key TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    verdict TEXT NOT NULL,
    ratings_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_observations (
    observation_id TEXT PRIMARY KEY,
    evaluation_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    scope_key TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    topic TEXT,
    outcome TEXT NOT NULL,
    outcome_source TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rubric_proposals (
    proposal_id TEXT PRIMARY KEY,
    scope_key TEXT NOT NULL,
    parent_version TEXT NOT NULL,
    change_type TEXT NOT NULL,
    change_json TEXT NOT NULL,
    rationale TEXT NOT NULL,
    supporting_runs TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p3_proposal_archive (
    archive_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p3_revisions (
    revision_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    round INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    ensure_p2_schema(db)
    db.conn.executescript(SCHEMA)
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(p3_proposals)")}
    if "content_sha256" not in columns:
        db.conn.execute("ALTER TABLE p3_proposals ADD COLUMN content_sha256 TEXT")
    db.conn.commit()
