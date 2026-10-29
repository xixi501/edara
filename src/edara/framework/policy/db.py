"""Policy run/step ledger appended to a workspace database."""
from __future__ import annotations

from ..p1a.db import Database


SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_checkpoints (
    checkpoint_id TEXT PRIMARY KEY, policy_run_id TEXT NOT NULL,
    receipt_json TEXT NOT NULL, created_at TEXT NOT NULL
);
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
    owner_id TEXT,
    lease_expires_at TEXT,
    heartbeat_at TEXT,
    reserved_microusd INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS policy_steps (
    step_id TEXT PRIMARY KEY,
    policy_run_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    baseline_json TEXT,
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
CREATE TABLE IF NOT EXISTS budget_grants (
    grant_id TEXT PRIMARY KEY,
    policy_run_id TEXT NOT NULL,
    amount_microusd INTEGER NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    db.conn.executescript(SCHEMA)
    run_columns = {row[1] for row in db.conn.execute("PRAGMA table_info(policy_runs)")}
    for name, ddl in (("config_json", "TEXT"), ("execution_id", "TEXT"), ("owner_id", "TEXT"), ("lease_expires_at", "TEXT"),
                      ("heartbeat_at", "TEXT"), ("reserved_microusd", "INTEGER NOT NULL DEFAULT 0")):
        if name not in run_columns:
            db.conn.execute(f"ALTER TABLE policy_runs ADD COLUMN {name} {ddl}")
    step_columns = {row[1] for row in db.conn.execute("PRAGMA table_info(policy_steps)")}
    if "idempotency_key" not in step_columns:
        db.conn.execute("ALTER TABLE policy_steps ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''")
    if "attempt" not in step_columns:
        db.conn.execute("ALTER TABLE policy_steps ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1")
    if "baseline_json" not in step_columns:
        db.conn.execute("ALTER TABLE policy_steps ADD COLUMN baseline_json TEXT")
    for name in ("observation_json", "decision_job_id", "audit_job_id", "action_job_id", "interrupted_status", "intent_json", "offer_json", "selection_json", "audit_raw_json"):
        if name not in step_columns:
            db.conn.execute(f"ALTER TABLE policy_steps ADD COLUMN {name} TEXT")
    db.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS policy_steps_key ON policy_steps(policy_run_id, idempotency_key) "
                    "WHERE idempotency_key <> ''")
    db.conn.commit()
