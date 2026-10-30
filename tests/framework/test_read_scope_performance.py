from copy import deepcopy
import sqlite3

import pytest

from edara.framework.execution.read_scope import memoized_read, read_scope
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.service import RuntimeService
from edara.framework.domain.contracts import FrameworkError
from edara.framework.research import reviews
from edara.framework.research.references import review_catalog
from edara.framework.research.store import digest
from tests.framework.test_execution_operations import db
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_policy_run_requirements import searched


def test_reference_catalog_preserves_all_paths_and_walks_evidence_once(monkeypatch):
    packet = {'target': {'payload': {'a/b': [{'x~y': 'value'} for _ in range(80)]}},
              'evidence': [{'evidence_id': 'e1', 'claim': 'observed', 'quote': 'bounded'}],
              'topic': {'questions': [{'rq_id': 'q1', 'question': 'effect?'}]}}
    paths = []
    def legacy_visit(value, path=''):
        if path and reviews._valid_ref('packet:' + path, packet):
            paths.append('packet:' + path)
        if isinstance(value, dict):
            for key, child in sorted(value.items()):
                legacy_visit(child, path + '/' + key.replace('~', '~0').replace('/', '~1'))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                legacy_visit(child, path + '/' + str(index))
    legacy_visit(packet)
    tag = digest(packet)[:10]
    expected = {f'e1-{tag}': {'kind': 'evidence', 'reference': 'e1', 'label': 'Admitted evidence e1'}}
    expected.update({f'f{i}-{tag}': {'kind': 'field', 'reference': path,
        'label': path.removeprefix('packet:/').replace('/', ' > ')} for i, path in enumerate(sorted(set(paths)), 1)})
    original, roots = reviews._evidence_ids, []
    def collect(value):
        if isinstance(value, dict) and 'target' in value and 'topic' in value:
            roots.append(1)
        return original(value)
    monkeypatch.setattr(reviews, '_evidence_ids', collect)
    before = deepcopy(packet)
    assert review_catalog(packet) == expected
    assert roots == [1] and packet == before


def test_scope_shares_reads_but_not_mutable_results_or_later_phases():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE value(v INTEGER)'); conn.execute('INSERT INTO value VALUES(1)'); conn.commit()
    queries = []
    @memoized_read
    def value(c):
        queries.append(1)
        return {'value': c.execute('SELECT v FROM value').fetchone()[0], 'items': []}
    with read_scope(conn):
        first = value(conn); first['items'].append('caller change')
        assert value(conn) == {'value': 1, 'items': []}
        assert len(queries) == 1
    assert not conn.in_transaction
    conn.execute('UPDATE value SET v=2'); conn.commit()
    assert value(conn)['value'] == 2 and len(queries) == 2
    conn.close()


def test_scope_does_not_reuse_uncommitted_values_after_rollback():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE value(v INTEGER)'); conn.execute('INSERT INTO value VALUES(1)'); conn.commit()
    @memoized_read
    def value(c): return c.execute('SELECT v FROM value').fetchone()[0]
    # An unknown caller-owned transaction may roll back pre-existing writes.
    conn.execute('UPDATE value SET v=2')
    with read_scope(conn):
        assert value(conn) == 2
        conn.rollback(); conn.execute('BEGIN')
        assert value(conn) == 1
    conn.rollback()
    # A local write invalidates reuse for the remainder of an owned read.
    with read_scope(conn):
        assert value(conn) == 1
        conn.execute('UPDATE value SET v=3')
        assert value(conn) == 3
        conn.rollback(); conn.execute('BEGIN')
        assert value(conn) == 1
    conn.close()


def test_recovery_preflight_shares_only_its_uninterrupted_transaction_reads():
    conn=sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE value(v INTEGER)');conn.execute('INSERT INTO value VALUES(1)');conn.commit()
    queries=[]
    @memoized_read
    def value(c):
        queries.append(1)
        return c.execute('SELECT v FROM value').fetchone()[0]
    conn.execute('BEGIN IMMEDIATE')
    with read_scope(conn,stable_transaction=True):
        assert value(conn)==value(conn)==1 and len(queries)==1
        conn.execute('UPDATE value SET v=2')
        assert value(conn)==2 and len(queries)==2
        assert value(conn)==2 and len(queries)==3  # Writes disable reuse.
    assert conn.in_transaction  # Caller still owns commit/rollback.
    conn.rollback();conn.execute('BEGIN IMMEDIATE')
    with read_scope(conn,stable_transaction=True):
        assert value(conn)==1 and len(queries)==4
    conn.rollback();conn.close()


def test_external_changes_visible_at_next_read_scope_and_connections_are_isolated(tmp_path):
    path = tmp_path / 'read.db'
    one = sqlite3.connect(path); two = sqlite3.connect(path)
    one.execute('PRAGMA journal_mode=WAL'); one.execute('CREATE TABLE value(v INTEGER)')
    one.execute('INSERT INTO value VALUES(1)'); one.commit()
    @memoized_read
    def value(c): return c.execute('SELECT v FROM value').fetchone()[0]
    with read_scope(one):
        assert value(one) == 1
        two.execute('UPDATE value SET v=2'); two.commit()
        assert value(two) == 2
        assert value(one) == 1  # Same consistent SQLite snapshot.
    assert value(one) == 2
    one.close(); two.close()


def test_schema_changes_and_exceptions_do_not_leave_cached_authority():
    conn = sqlite3.connect(':memory:')
    @memoized_read
    def tables(c): return c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    with read_scope(conn):
        assert tables(conn) == 0
        conn.execute('CREATE TABLE value(v INTEGER)')
        assert tables(conn) == 1
    with pytest.raises(RuntimeError):
        with read_scope(conn): raise RuntimeError('fixture')
    assert not conn.in_transaction
    conn.close()


def test_dispatch_pause_and_budget_checks_are_fresh_after_read_phase(db):
    with execution_scope(db, kind='policy', config={'mode': 'fake'}, budget_microusd=1000) as execution:
        runtime = RuntimeService(db.conn); context = current_context(db.conn)
        with read_scope(db.conn):
            assert runtime.budget('run:' + execution['execution_id'])['available_microusd'] == 1000
        with pytest.raises(FrameworkError):
            runtime.check_budget(execution['execution_id'], None, 1001)
        current = runtime.get_execution(execution['execution_id'])
        runtime.control(execution['execution_id'], 'pause', expected_control_revision=current['control_revision'],
                        idempotency_key='pause-after-read')
        with pytest.raises(FrameworkError):
            runtime.assert_dispatch(execution['execution_id'], context['owner_token'], context['control_revision'])


def test_new_version_invalidates_prior_eligibility_without_changing_history(research):
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    before = deepcopy(first)
    with read_scope(db.conn):
        assert service.eligibility(first['version_id'])['qualification'] == 'undetermined'
    payload = {**first['payload'], 'prediction': 'A different prospective contrast.'}
    newer = service.create_version(idea_request(contract, head=first['version_id'], key='second', payload=payload))
    assert newer['version_id'] != first['version_id']
    assert service.eligibility(first['version_id'])['qualification'] == 'stale'
    assert service.get_version(first['version_id']) == before


def test_completion_does_not_load_unrelated_job_bodies(searched):
    from edara.framework.policy.run_requirements import _completion_records, completion
    db, mandate = searched
    # A large historical writer body is not a search/disposition proof input.
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ('unrelated', '', 'policy_author_method', 'p2', 'done', '{"unused":"' + 'x' * 200000 + '"}', 'fixture'))
    db.conn.commit()
    jobs, _, _ = _completion_records(db.conn, mandate['topic_contract_version'], mandate['version_id'])
    assert 'payload' not in jobs['unrelated'] and 'result' not in jobs['unrelated']
    before = db.conn.total_changes; db.conn.execute('PRAGMA query_only=ON')
    result = completion(db.conn, mandate, mode='fake')
    assert result['search_completed'] and not result['completed']
    assert db.conn.total_changes == before


def test_source_ownership_does_not_read_foreign_bodies_or_cross_executions(db):
    from edara.framework.scout.admission import _source_jobs
    import json
    RuntimeService(db.conn).initialize()
    request = {'action': 'admit_evidence', 'parameters': {'source': 'uploads'}}
    values = [('root', None, 'one'), ('child', 'root', 'one'), ('grandchild', 'child', 'one'),
              ('foreign', 'root', 'two'), ('foreign-child', 'foreign', 'one')]
    for identity, parent, execution in values:
        db.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,parent_job_id,execution_id) '
            'VALUES(?,?,?,?,?,?,?,?,?)', (identity, '', 'fixture', 'p1a', 'running',
                json.dumps({'decision': request}) if identity == 'root' else '{}', 'fixture', parent, execution))
    # An unreadable unrelated body must not block an owned source's recovery.
    db.execute("UPDATE jobs SET payload=CAST(x'80' AS TEXT) WHERE job_id='foreign'")
    db.conn.commit()
    before = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    root, owned = _source_jobs(db.conn, 'root', request)
    assert root['job_id'] == 'root'
    assert [item['job_id'] for item in owned] == ['root', 'child', 'grandchild']
    assert _source_jobs(db.conn, 'root', {**request, 'parameters': {'source': 'changed'}}) == (None, [])
    assert _source_jobs(db.conn, 'absent', request) == (None, [])
    assert db.conn.total_changes == before
