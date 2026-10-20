"""P4a schema; uses the P3 workspace and appends experiment evidence."""
from __future__ import annotations

from ..p1a.db import Database
from ..p3.db import ensure_schema as ensure_p3_schema


SCHEMA = """
CREATE TABLE IF NOT EXISTS p4a_variants (
    variant_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    expected_criteria TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p4a_judgments (
    judgment_id TEXT PRIMARY KEY,
    variant_id TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    judge TEXT NOT NULL,
    verdict TEXT NOT NULL,
    ratings_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p4a_reports (
    report_id TEXT PRIMARY KEY,
    content_md TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    ensure_p3_schema(db)
    db.conn.executescript(SCHEMA)
    db.conn.commit()
