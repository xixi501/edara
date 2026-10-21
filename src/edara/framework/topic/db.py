"""Topic planning schema."""
from __future__ import annotations

from ..p1a.db import Database


SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_briefs (
    topic_brief_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    content_json TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    db.conn.executescript(SCHEMA)
    db.conn.commit()
