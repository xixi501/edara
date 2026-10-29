"""P4b schema appended to the P3 workspace."""
from __future__ import annotations

from ..p1a.db import Database
from ..p3.db import ensure_schema as ensure_p3


SCHEMA = """
CREATE TABLE IF NOT EXISTS p4b_proposals (
    proposal_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    content_json TEXT NOT NULL,
    content_md TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p4b_judgments (
    judgment_id TEXT PRIMARY KEY,
    pair_key TEXT NOT NULL,
    repeat INTEGER NOT NULL,
    judge TEXT NOT NULL,
    winner TEXT NOT NULL,
    mapped_winner TEXT NOT NULL,
    candidate_position TEXT,
    scores_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p4b_reports (
    report_id TEXT PRIMARY KEY,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    ensure_p3(db)
    db.conn.executescript(SCHEMA)
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(p4b_judgments)")}
    if "candidate_position" not in columns:
        db.conn.execute("ALTER TABLE p4b_judgments ADD COLUMN candidate_position TEXT")
    db.conn.commit()
