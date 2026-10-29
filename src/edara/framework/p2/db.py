"""P2 schema appended to the P1 research database.

P1 evidence rows remain authoritative. P2 adds corpus membership, canonical
mechanisms/conditions, cross-paper edges, gaps, ideas, method branches,
statepoints, merges and a decision brief.
"""
from __future__ import annotations

from ..p1a.db import Database
from ..p1b.db import ensure_schema as ensure_p1b_schema


SCHEMA = """
CREATE TABLE IF NOT EXISTS p2_corpus (
    reference_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    title TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ingested',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_mechanisms (
    mechanism_id TEXT PRIMARY KEY,
    canonical TEXT NOT NULL,
    aliases TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_mechanism_links (
    link_id TEXT PRIMARY KEY,
    mechanism_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_conditions (
    condition_id TEXT PRIMARY KEY,
    condition_key TEXT NOT NULL,
    normalized TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_condition_links (
    link_id TEXT PRIMARY KEY,
    condition_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_cross_edges (
    edge_id TEXT PRIMARY KEY,
    src_evidence TEXT NOT NULL,
    dst_evidence TEXT NOT NULL,
    src_paper TEXT NOT NULL,
    dst_paper TEXT NOT NULL,
    relation TEXT NOT NULL,
    reason TEXT NOT NULL,
    conditions TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'admitted',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_gaps (
    gap_id TEXT PRIMARY KEY,
    motif TEXT NOT NULL,
    claim TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    mechanism_ids TEXT NOT NULL,
    conditions TEXT NOT NULL,
    reason TEXT NOT NULL,
    rq_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'proposed',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_ideas (
    idea_id TEXT PRIMARY KEY,
    gap_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    operator TEXT NOT NULL,
    title TEXT NOT NULL,
    mechanism TEXT NOT NULL,
    prediction TEXT NOT NULL,
    falsifier TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    mechanism_ids TEXT NOT NULL,
    rq_ids TEXT NOT NULL DEFAULT '[]',
    experiment_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_entry_points (
    entry_point_id TEXT PRIMARY KEY,
    gap_id TEXT NOT NULL,
    title TEXT NOT NULL,
    primary_rq_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_idea_revisions (
    revision_id TEXT PRIMARY KEY,
    idea_id TEXT NOT NULL,
    old_json TEXT NOT NULL,
    new_json TEXT NOT NULL,
    findings TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_branches (
    branch_id TEXT PRIMARY KEY,
    parent_id TEXT,
    artifact_kind TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    score REAL,
    budget_microusd INTEGER NOT NULL DEFAULT 0,
    spent_microusd INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 0,
    node_kind TEXT NOT NULL DEFAULT 'idea',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_methods (
    method_id TEXT PRIMARY KEY,
    idea_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    title TEXT NOT NULL,
    steps TEXT NOT NULL,
    validation TEXT NOT NULL,
    risks TEXT NOT NULL,
    required_evidence TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_statepoints (
    statepoint_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_merges (
    merge_id TEXT PRIMARY KEY,
    source_branch_ids TEXT NOT NULL,
    merged_branch_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_review_batches (
    batch_id TEXT PRIMARY KEY,
    target_count INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_review_batch_items (
    batch_id TEXT NOT NULL,
    review_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    PRIMARY KEY(batch_id,review_id)
);
CREATE TABLE IF NOT EXISTS p2_recovery (
    recovery_id TEXT PRIMARY KEY,
    job_id TEXT,
    call_id TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    held_microusd INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_briefs (
    brief_id TEXT PRIMARY KEY,
    promoted_branch_id TEXT NOT NULL,
    method_id TEXT,
    content_md TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS p2_corpus_paper ON p2_corpus(paper_id);
CREATE INDEX IF NOT EXISTS p2_cross_src ON p2_cross_edges(src_paper);
CREATE INDEX IF NOT EXISTS p2_cross_dst ON p2_cross_edges(dst_paper);
CREATE INDEX IF NOT EXISTS p2_ideas_gap ON p2_ideas(gap_id);
CREATE INDEX IF NOT EXISTS p2_branches_status ON p2_branches(status);
CREATE TABLE IF NOT EXISTS p2_incremental_events (
    event_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    new_references TEXT NOT NULL,
    archived_counts TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_derived_archive (
    archive_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_excluded_papers (
    paper_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_supplement_requests (
    request_id TEXT PRIMARY KEY,
    trigger TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    query TEXT NOT NULL,
    reason TEXT NOT NULL,
    max_results INTEGER NOT NULL,
    budget_microusd INTEGER NOT NULL,
    status TEXT NOT NULL,
    paper_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p2_impact_events (
    impact_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    threshold REAL NOT NULL,
    affected TEXT NOT NULL,
    applied INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def ensure_schema(db: Database):
    ensure_p1b_schema(db)
    db.conn.executescript(SCHEMA)
    _add_column(db, "p2_gaps", "rq_ids", "TEXT NOT NULL DEFAULT '[]'")
    _add_column(db, "p2_ideas", "rq_ids", "TEXT NOT NULL DEFAULT '[]'")
    _add_column(db, "p2_ideas", "experiment_json", "TEXT NOT NULL DEFAULT '{}'")
    _add_column(db, "p2_branches", "depth", "INTEGER NOT NULL DEFAULT 0")
    _add_column(db, "p2_branches", "node_kind", "TEXT NOT NULL DEFAULT 'idea'")
    from ..topic.contract import ensure_schema as ensure_topic_contract
    ensure_topic_contract(db)
    db.conn.commit()


def _add_column(db: Database, table: str, column: str, definition: str):
    columns = {row["name"] for row in db.fetchall(f"PRAGMA table_info({table})")}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
