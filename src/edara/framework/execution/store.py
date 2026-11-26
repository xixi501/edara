"""Small SQLite helpers. Reads never initialize or migrate a workspace."""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def row(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    value = cursor.fetchone()
    return dict(zip((column[0] for column in cursor.description), value)) if value is not None else None


def rows(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, value)) for value in cursor.fetchall()]


def has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


@contextmanager
def transaction(conn):
    owns = not conn.in_transaction
    savepoint = "execution_" + uuid.uuid4().hex
    if owns:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute("SAVEPOINT " + savepoint)
    try:
        yield conn
        if owns:
            conn.commit()
        else:
            conn.execute("RELEASE SAVEPOINT " + savepoint)
    except BaseException:
        if owns:
            conn.rollback()
        else:
            conn.execute("ROLLBACK TO SAVEPOINT " + savepoint)
            conn.execute("RELEASE SAVEPOINT " + savepoint)
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_state (
 execution_id TEXT PRIMARY KEY REFERENCES jobs(job_id), source TEXT NOT NULL, actor TEXT NOT NULL,
 config_json TEXT NOT NULL, config_sha256 TEXT NOT NULL, desired_control TEXT NOT NULL DEFAULT 'run',
 control_revision INTEGER NOT NULL DEFAULT 0, acknowledged_revision INTEGER NOT NULL DEFAULT 0,
 owner_epoch INTEGER, error TEXT,
 execution_profile TEXT NOT NULL DEFAULT 'linear_fast',
 authorization_scope TEXT NOT NULL DEFAULT 'full_research',
 active_branch_id TEXT,
 active_checkpoint_id TEXT,
 tree_status TEXT NOT NULL DEFAULT 'active',
 branch_count INTEGER NOT NULL DEFAULT 0,
 backtrack_depth INTEGER NOT NULL DEFAULT 0,
 state_seq INTEGER NOT NULL DEFAULT 0,
 priority_json TEXT NOT NULL DEFAULT '{}',
 branch_states_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_commands (
 idempotency_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, kind TEXT NOT NULL,
 execution_id TEXT, result_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_scopes (
 scope_id TEXT PRIMARY KEY, parent_scope_id TEXT, kind TEXT NOT NULL,
 limit_microusd INTEGER NOT NULL CHECK(limit_microusd>=0), blocked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS execution_grants (
 grant_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, amount_microusd INTEGER NOT NULL,
 actor TEXT NOT NULL, reason TEXT NOT NULL, opening_json TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_owner (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner_id TEXT,
 epoch INTEGER NOT NULL DEFAULT 0, expires_at REAL, heartbeat_at REAL
);
CREATE TABLE IF NOT EXISTS execution_control_events (
 event_id INTEGER PRIMARY KEY AUTOINCREMENT, execution_id TEXT NOT NULL,
 revision INTEGER NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(execution_id,revision)
);
"""

EXECUTION_STATE_MIGRATIONS = (
    ("execution_profile", "TEXT NOT NULL DEFAULT 'linear_fast'"),
    ("authorization_scope", "TEXT NOT NULL DEFAULT 'full_research'"),
    ("active_branch_id", "TEXT"),
    ("active_checkpoint_id", "TEXT"),
    ("tree_status", "TEXT NOT NULL DEFAULT 'active'"),
    ("branch_count", "INTEGER NOT NULL DEFAULT 0"),
    ("backtrack_depth", "INTEGER NOT NULL DEFAULT 0"),
    ("state_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("priority_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("branch_states_json", "TEXT NOT NULL DEFAULT '{}'"),
)


def initialize(conn):
    with transaction(conn):
        for statement in SCHEMA.split(";"):
            if statement.strip():
                conn.execute(statement)
        exec_cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_state)")}
        for name, column_def in EXECUTION_STATE_MIGRATIONS:
            if name not in exec_cols:
                conn.execute(f"ALTER TABLE execution_state ADD COLUMN {name} {column_def}")
        if has_table(conn, "jobs"):
            columns = {item[1] for item in conn.execute("PRAGMA table_info(jobs)")}
            for name in ("execution_id", "parent_job_id", "command_id", "action_scope_id", "origin", "input_bindings_json"):
                if name not in columns:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} TEXT")
            # Descendant recovery must not rescan large saved job payloads per node.
            conn.execute("CREATE INDEX IF NOT EXISTS execution_jobs_parent ON jobs(parent_job_id)")
            # Keep execution status reads off the overflow pages containing full
            # model inputs/results. A plain execution_id index still fetches them.
            conn.execute("CREATE INDEX IF NOT EXISTS execution_jobs_summary "
                         "ON jobs(execution_id,job_id,parent_job_id,kind,phase,status,error)")
        conn.execute("CREATE INDEX IF NOT EXISTS execution_commands_kind ON execution_commands(kind,execution_id)")
        if has_table(conn, 'calls'):
            conn.execute("CREATE INDEX IF NOT EXISTS execution_calls_job ON calls(job_id)")
        for table in ("execution_commands", "execution_grants", "execution_control_events"):
            for action in ("UPDATE", "DELETE"):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} "
                             f"BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable execution fact'); END")
        if has_table(conn, "research_versions"):
            from ..policy.tree_store import ensure_tree_schema
            ensure_tree_schema(conn)
