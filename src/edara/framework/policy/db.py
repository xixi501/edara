"""Policy run/step ledger appended to a workspace database."""
from __future__ import annotations

from ..p1a.db import Database


SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_runs (
    policy_run_id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    mode TEXT NOT NULL,
    policy_model TEXT NOT NULL,
    audit_model TEXT,
    max_steps INTEGER NOT NULL,
    budget_microusd INTEGER NOT NULL,
    config_sha256 TEXT NOT NULL,
    config_json TEXT,
    status TEXT NOT NULL,
    error TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS policy_steps (
    step_id TEXT PRIMARY KEY,
    policy_run_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    observation_sha256 TEXT NOT NULL,
    action TEXT NOT NULL,
    role TEXT,
    target TEXT,
    decision_json TEXT NOT NULL,
    audit_json TEXT,
    status TEXT NOT NULL,
    error TEXT,
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS policy_steps_run ON policy_steps(policy_run_id, step);
"""


def ensure_schema(db: Database):
    db.conn.executescript(SCHEMA)
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(policy_runs)")}
    if "config_json" not in columns:
        db.conn.execute("ALTER TABLE policy_runs ADD COLUMN config_json TEXT")
    db.conn.commit()
