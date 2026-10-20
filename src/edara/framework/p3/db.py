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
    db.conn.commit()
