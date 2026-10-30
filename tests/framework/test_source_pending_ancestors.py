"""Pending source reads preserve ownership without scanning completed history."""
import json
import sqlite3

import pytest

from edara.framework.scout.admission import source_pending


@pytest.fixture
def conn():
    c = sqlite3.connect(':memory:')
    c.row_factory = sqlite3.Row
    c.execute('CREATE TABLE jobs(job_id TEXT PRIMARY KEY, parent_job_id TEXT, execution_id TEXT, '
              'kind TEXT, phase TEXT, status TEXT, paper_id TEXT, payload TEXT)')
    c.execute('CREATE TABLE calls(call_id TEXT, job_id TEXT, phase TEXT)')
    yield c
    c.close()


def job(c, identity, parent=None, execution='one', action=False, decision=None):
    request = decision or {'action': 'admit_evidence', 'target': 'hit',
                          'parameters': {'section_ids': ['section'], 'document_sha256': 'hash'}}
    c.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)',
              (identity, parent, execution, 'policy_admit_evidence' if action else 'fixture',
               'policy_actions' if action else 'p1a', 'done', 'paper',
               json.dumps({'decision': request}) if action else '{}'))


@pytest.mark.parametrize('phase', ['prepared', 'dispatching', 'unknown', 'received_raw'])
def test_pending_nested_call_keeps_completed_owner_and_ignores_unrelated_history(conn, phase):
    job(conn, 'owner', action=True)
    job(conn, 'child', 'owner')
    job(conn, 'grandchild', 'child')
    job(conn, 'unrelated', action=True)
    # Even an unreadable historical body is outside this pending operation.
    conn.execute("UPDATE jobs SET payload=CAST(x'80' AS TEXT) WHERE job_id='unrelated'")
    conn.execute('INSERT INTO calls VALUES(?,?,?)', ('call', 'grandchild', phase))
    conn.commit()
    before = conn.total_changes
    conn.execute('PRAGMA query_only=ON')
    assert source_pending(conn) == [{
        'job_id': 'owner', 'parent_job_id': None, 'execution_id': 'one',
        'source_ref': 'hit', 'document_sha256': 'hash', 'paper_id': 'paper',
        'section_ids': ['section'], 'calls': [{'call_id': 'call', 'job_id': 'grandchild', 'phase': phase}],
        'required_action': 'recover_original_source_operation'}]
    assert conn.total_changes == before


def test_preselection_does_not_authorize_cross_execution_or_wrong_decision(conn):
    job(conn, 'owner', action=True)
    job(conn, 'foreign', 'owner', execution='two')
    job(conn, 'returned', 'foreign')  # Crossing back does not restore ownership.
    job(conn, 'wrong', action=True, decision={'action': 'seek_evidence'})
    job(conn, 'wrong-child', 'wrong')
    for identity in ['foreign', 'returned', 'wrong-child', 'missing']:
        conn.execute('INSERT INTO calls VALUES(?,?,?)', (identity, identity, 'unknown'))
    conn.commit()
    conn.execute('PRAGMA query_only=ON')
    assert source_pending(conn) == []


def test_action_order_and_settled_calls_preserved_without_stale_cache(conn):
    for identity in ['second-lexically', 'first-lexically']:
        job(conn, identity, action=True)
        job(conn, identity + '-child', identity)
    conn.execute('INSERT INTO calls VALUES(?,?,?)', ('first', 'first-lexically-child', 'received_raw'))
    conn.execute('INSERT INTO calls VALUES(?,?,?)', ('second', 'second-lexically-child', 'unknown'))
    conn.commit()
    assert [x['job_id'] for x in source_pending(conn)] == ['second-lexically', 'first-lexically']
    conn.execute("UPDATE calls SET phase='completed'")
    conn.commit()
    assert source_pending(conn) == []


def test_null_execution_ownership_and_cycle_terminate(conn):
    job(conn, 'owner', parent='child', execution=None, action=True)
    job(conn, 'child', parent='owner', execution=None)
    conn.execute('INSERT INTO calls VALUES(?,?,?)', ('call', 'child', 'unknown'))
    conn.commit()
    result = source_pending(conn)
    assert len(result) == 1 and result[0]['execution_id'] is None
    assert result[0]['calls'][0]['call_id'] == 'call'
