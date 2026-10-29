"""P1b schema on top of the P1a research database.

P1b does not rewrite P1a evidence or reviews. It appends gaps, nearest work,
idea branches, statepoints, comparisons and decision briefs; every model call
is attached to a `jobs.phase='p1b'` job so its budget is separate.
"""
from __future__ import annotations

from ..p1a.db import Database


SCHEMA = """
CREATE TABLE IF NOT EXISTS p1b_gaps (
    gap_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    motif TEXT NOT NULL,
    claim TEXT NOT NULL,
    conditions TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    search_query TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed',
    nearest_work_done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_nearest_work (
    work_id TEXT PRIMARY KEY,
    gap_id TEXT NOT NULL,
    idea_id TEXT,
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    authors TEXT NOT NULL,
    year TEXT,
    url TEXT NOT NULL,
    abstract TEXT NOT NULL,
    relevance TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_ideas (
    idea_id TEXT PRIMARY KEY,
    gap_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    operator TEXT NOT NULL,
    title TEXT NOT NULL,
    mechanism TEXT NOT NULL,
    prediction TEXT NOT NULL,
    falsifier TEXT NOT NULL,
    nearest_work_ids TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    nearest_work_done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_branches (
    branch_id TEXT PRIMARY KEY,
    parent_id TEXT,
    idea_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    score REAL,
    budget_microusd INTEGER NOT NULL DEFAULT 0,
    spent_microusd INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_statepoints (
    statepoint_id TEXT PRIMARY KEY,
    branch_id TEXT,
    label TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_comparisons (
    comparison_id TEXT PRIMARY KEY,
    winner_branch_id TEXT NOT NULL,
    loser_branch_id TEXT NOT NULL,
    scores TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p1b_briefs (
    brief_id TEXT PRIMARY KEY,
    promoted_branch_id TEXT NOT NULL,
    content_md TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS p1b_gaps_paper ON p1b_gaps(paper_id);
CREATE INDEX IF NOT EXISTS p1b_work_gap ON p1b_nearest_work(gap_id);
CREATE INDEX IF NOT EXISTS p1b_ideas_gap ON p1b_ideas(gap_id);
CREATE INDEX IF NOT EXISTS p1b_branches_status ON p1b_branches(status);
"""


def ensure_schema(db: Database):
    db.conn.executescript(SCHEMA)
    migrations = {
        "reviews": {"scores": "TEXT"},
        "p1b_gaps": {"search_query": "TEXT NOT NULL DEFAULT ''",
                     "nearest_work_done": "INTEGER NOT NULL DEFAULT 0"},
        "p1b_ideas": {"nearest_work_done": "INTEGER NOT NULL DEFAULT 0"},
        "p1b_nearest_work": {"idea_id": "TEXT"},
        "p1b_branches": {"budget_microusd": "INTEGER NOT NULL DEFAULT 0",
                         "spent_microusd": "INTEGER NOT NULL DEFAULT 0"},
    }
    for table, columns in migrations.items():
        existing = {row[1] for row in db.conn.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                db.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    db.conn.execute("UPDATE p1b_branches SET budget_microusd=300000 WHERE budget_microusd=0")
    db.conn.commit()
