import json
import sqlite3

import pytest

from edara.framework.execution.read_scope import read_scope
from edara.framework.policy import research_rounds as rounds


@pytest.fixture
def papers(tmp_path):
    conn = sqlite3.connect(tmp_path / 'papers.db')
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript("""
        CREATE TABLE research_commands(idempotency_key TEXT PRIMARY KEY, request_hash TEXT, kind TEXT, job_id TEXT, result_json TEXT, created_at TEXT);
        CREATE TABLE papers(paper_id TEXT PRIMARY KEY, raw_sha256 TEXT, mode TEXT);
        CREATE TABLE execution_state(execution_id TEXT PRIMARY KEY, config_json TEXT);
        CREATE TABLE jobs(job_id TEXT PRIMARY KEY, kind TEXT, parent_job_id TEXT,
                          execution_id TEXT, status TEXT, payload TEXT, result TEXT);
        CREATE TABLE events(event_id TEXT, kind TEXT, reference TEXT, payload TEXT);
        CREATE TABLE execution_operations(operation_id TEXT PRIMARY KEY, job_id TEXT);
        CREATE TABLE execution_attempts(attempt_id TEXT PRIMARY KEY, operation_id TEXT, transport_status TEXT);
        CREATE TABLE evidence(evidence_id TEXT, paper_id TEXT);
    """)
    for identity, paper in (('old', 'historical'), ('current', 'current')):
        raw = 'raw-' + paper
        execution = 'execution-' + identity
        action = 'source-' + paper
        ingest = 'ingest-' + paper
        op_id = 'op-' + paper
        conn.execute('INSERT INTO research_commands VALUES(?,?,?,?,?,?)', (
            'round:' + identity, 'hash-' + identity, 'research_round', 'round-fixture',
            json.dumps({
                'round_id': identity, 'processing_policy': rounds.FRESH_PROCESSING,
                'materials': {'papers': [], 'documents': []}}),
            '2026-01-01T00:00:00Z',
        ))
        conn.execute('INSERT INTO papers VALUES(?,?,?)', (paper, raw, 'fake'))
        conn.execute('INSERT INTO execution_state VALUES(?,?)',
                     (execution, json.dumps({'round_id': identity, 'mode': 'fake'})))
        result = {'status': 'admitted', 'paper_id': paper,
                  'source_state': {'paper_id': paper, 'document_sha256': raw}}
        conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',
                     (action, 'policy_admit_evidence', None, execution, 'done',
                      json.dumps({'decision': {'action': 'admit_evidence'}}), json.dumps(result)))
        conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',
                     (ingest, 'ingest', action, execution, 'done', '{}', None))
        conn.execute('INSERT INTO events VALUES(?,?,?,?)',
                     ('admitted-' + paper, 'source_action_completed', action,
                      json.dumps({'result': result})))
        conn.execute('INSERT INTO events VALUES(?,?,?,?)',
                     ('ingested-' + paper, 'paper_ingested', paper,
                      json.dumps({'raw_sha256': raw, 'processing_scope': identity,
                                  'execution_id': execution, 'job_id': ingest})))
        conn.execute('INSERT INTO execution_operations VALUES(?,?)', (op_id, action))
        conn.execute('INSERT INTO execution_attempts VALUES(?,?,?)', ('att-' + paper, op_id, 'consumed'))
        conn.execute('INSERT INTO evidence VALUES(?,?)', ('evidence-' + paper, paper))
    conn.commit()
    yield conn
    conn.close()


def test_same_snapshot_reuses_resolved_paper_receipt_and_sentinel(papers):
    queries = []
    papers.set_trace_callback(queries.append)
    with read_scope(papers):
        for _ in range(20):
            assert rounds.allows_paper(papers, 'current') is True
            assert rounds.allows_paper(papers, 'current', round_id='current') is True
            assert rounds.allows_evidence(papers, 'evidence-current') is True
        assert sum('FROM jobs j JOIN execution_state e' in sql for sql in queries) == 1
    with read_scope(papers):
        assert rounds.allows_paper(papers, 'current') is True
    assert sum('FROM jobs j JOIN execution_state e' in sql for sql in queries) == 2


def test_rounds_and_historical_sources_keep_their_original_scope(papers):
    with read_scope(papers):
        for _ in range(2):
            assert rounds.allows_paper(papers, 'current') is True
            assert rounds.allows_paper(papers, 'historical') is False
            assert rounds.allows_paper(papers, 'historical', round_id='old') is True
            assert rounds.allows_paper(papers, 'current', round_id='old') is False
            assert rounds.allows_paper(papers, 'missing', round_id='current') is False
            assert rounds.allows_paper(papers, 'current', round_id='missing') is False
            assert rounds.allows_paper(papers, 'current', round_id=None) is True
        with rounds.historical_scope(papers, 'old'):
            assert rounds.allows_paper(papers, 'historical', round_id='old') is True
            assert rounds.allows_paper(papers, 'historical') is False


def test_local_write_and_rollback_invalidate_paper_permission(papers):
    with read_scope(papers):
        assert rounds.allows_paper(papers, 'current') is True
        papers.execute("UPDATE execution_attempts SET transport_status='received_raw' WHERE operation_id='op-current'")
        assert rounds.allows_paper(papers, 'current') is False
        papers.rollback()
        papers.execute('BEGIN')
        assert rounds.allows_paper(papers, 'current') is True


def test_caller_owned_transaction_never_reuses_stale_permission(papers):
    papers.execute("UPDATE execution_attempts SET transport_status='not_sent' WHERE operation_id='op-current'")
    with read_scope(papers):
        assert rounds.allows_paper(papers, 'current') is False
        papers.rollback()
        papers.execute('BEGIN')
        assert rounds.allows_paper(papers, 'current') is True
    papers.rollback()


def test_external_write_visible_after_read_transaction_changes(papers):
    path = papers.execute('PRAGMA database_list').fetchone()[2]
    other = sqlite3.connect(path)
    try:
        with read_scope(papers):
            assert rounds.allows_paper(papers, 'current') is True
            other.execute("UPDATE execution_attempts SET transport_status='unknown' WHERE operation_id='op-current'")
            other.commit()
            assert rounds.allows_paper(papers, 'current') is True
            papers.rollback()
            papers.execute('BEGIN')
            assert rounds.allows_paper(papers, 'current') is False
        assert rounds.allows_paper(papers, 'current') is False
    finally:
        other.close()
