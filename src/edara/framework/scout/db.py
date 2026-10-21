"""Scout schema: discovery records are references, never evidence."""
from __future__ import annotations

from ..p1a.db import Database


SCHEMA = """
CREATE TABLE IF NOT EXISTS scout_queries (
    query_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    query TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scout_hits (
    hit_id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    authors TEXT NOT NULL,
    year TEXT NOT NULL,
    url TEXT NOT NULL,
    abstract TEXT NOT NULL,
    status TEXT NOT NULL,
    relevance INTEGER NOT NULL DEFAULT 0,
    admitted_paper_id TEXT,
    admission_status TEXT,
    pdf_path TEXT,
    dedupe_key TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reference_uses (
    use_id TEXT PRIMARY KEY,
    hit_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    role TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS coverage_assessments (
    assessment_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    content_json TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    db.conn.executescript(SCHEMA)
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(scout_hits)")}
    if "relevance" not in columns:
        db.conn.execute("ALTER TABLE scout_hits ADD COLUMN relevance INTEGER NOT NULL DEFAULT 0")
    for column in ("admitted_paper_id", "admission_status", "pdf_path"):
        if column not in columns:
            db.conn.execute(f"ALTER TABLE scout_hits ADD COLUMN {column} TEXT")
    db.conn.commit()
