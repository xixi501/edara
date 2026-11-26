"""Minimal SQLite store for the P1a single-paper slice.

The schema is intentionally small and independent of the legacy 60-table
application database. It records source sections, evidence, relations,
reviews, jobs, calls, decisions and events; no LangGraph checkpoint or
derived memory store is used.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..storage.readonly import open_readonly_sqlite

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[tuple[str, int]] = set()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_path TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    raw_path TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'fake',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sections (
    section_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    selected INTEGER NOT NULL DEFAULT 1,
    atomized INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sections_paper ON sections(paper_id, ordinal);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    section_id TEXT NOT NULL REFERENCES sections(section_id),
    kind TEXT NOT NULL CHECK (kind IN ('atom', 'statement')),
    claim TEXT NOT NULL,
    payload TEXT NOT NULL,
    quote TEXT NOT NULL,
    quote_start INTEGER,
    quote_end INTEGER,
    status TEXT NOT NULL CHECK (status IN ('admitted', 'rejected')),
    review_status TEXT NOT NULL DEFAULT 'not_reviewed',
    job_id TEXT,
    call_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_paper ON evidence(paper_id, kind, status);
CREATE TABLE IF NOT EXISTS relations (
    relation_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    atom_id TEXT NOT NULL REFERENCES evidence(evidence_id),
    statement_id TEXT NOT NULL REFERENCES evidence(evidence_id),
    relation TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'bounds', 'extends')),
    reason TEXT NOT NULL,
    conditions TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('admitted', 'rejected')),
    review_status TEXT NOT NULL DEFAULT 'not_reviewed',
    job_id TEXT,
    call_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    review_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_sha256 TEXT,
    verdict TEXT NOT NULL,
    findings TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_target ON reviews(target_kind, target_id);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    phase TEXT NOT NULL DEFAULT 'p1a',
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    input_sha256 TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    result TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    request_sha256 TEXT,
    response_sha256 TEXT,
    phase TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    held_microusd INTEGER NOT NULL DEFAULT 0,
    request_json TEXT,
    response_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    state_sha256 TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    reference TEXT,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

MIGRATIONS = {
    "papers": {"mode": "TEXT NOT NULL DEFAULT 'fake'"},
    "evidence": {"job_id": "TEXT", "call_id": "TEXT"},
    "relations": {"job_id": "TEXT", "call_id": "TEXT"},
    "reviews": {"target_sha256": "TEXT"},
    "jobs": {"phase": "TEXT NOT NULL DEFAULT 'p1a'", "input_sha256": "TEXT", "attempt": "INTEGER NOT NULL DEFAULT 0"},
    "calls": {"attempt": "INTEGER NOT NULL DEFAULT 0"},
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: str | Path, *, initialize: bool = True, readonly: bool = False, immutable: bool | None = None):
        self.path = Path(path)
        self.readonly = bool(readonly)
        if self.readonly:
            if initialize:
                raise FrameworkError("readonly_database_init", "Read-only Database cannot run initialize=True")
            self.conn = open_readonly_sqlite(
                self.path,
                timeout=30.0,
                immutable=immutable,
                check_same_thread=True,
            )
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=30000")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=True)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        if initialize:
            resolved = self.path.resolve()
            st = resolved.stat() if resolved.exists() else None
            sig = (str(resolved), st.st_ino) if st and st.st_size > 4096 else None
            with _INIT_LOCK:
                already = sig is not None and sig in _INITIALIZED_DBS
            if not already:
                self.conn.executescript(SCHEMA)
                self._migrate()
                self.conn.commit()
                st2 = resolved.stat() if resolved.exists() else None
                if st2 and st2.st_size > 4096:
                    with _INIT_LOCK:
                        _INITIALIZED_DBS.add((str(resolved), st2.st_ino))

    def _require_writable(self, action: str) -> None:
        if self.readonly:
            raise FrameworkError("readonly_database", f"Cannot {action} on a read-only Database")

    def _migrate(self):
        self._require_writable("migrate schema")
        for table, columns in MIGRATIONS.items():
            existing = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @contextmanager
    def transaction(self):
        self._require_writable("start write transaction")
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def execute(self, sql: str, parameters=()):
        return self.conn.execute(sql, parameters)

    def fetchone(self, sql: str, parameters=()):
        return self.conn.execute(sql, parameters).fetchone()

    def fetchall(self, sql: str, parameters=()):
        return self.conn.execute(sql, parameters).fetchall()

    def meta_get(self, key: str, default=None):
        row = self.fetchone("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def meta_set(self, key: str, value: str):
        self._require_writable("set metadata")
        self.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, value))
        self.conn.commit()

    def event(self, paper_id: str, kind: str, reference: str | None = None, payload=None):
        self._require_writable("record event")
        self.conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                          (paper_id, kind, reference, json.dumps(payload or {}, ensure_ascii=False, sort_keys=True), now()))
        self.conn.commit()

    def close(self):
        self.conn.close()
