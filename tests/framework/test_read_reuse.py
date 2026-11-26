"""Read work is bounded without changing scope, history or scientific negatives."""
from copy import deepcopy
import json
import sqlite3
import pytest

from edara.framework.execution.read_scope import read_scope
from edara.framework.execution.store import digest
from tests.framework.test_research_versions import research


def test_tree_read_shares_one_snapshot_and_sees_the_next_head(research):
    from edara.framework.policy import research_tree as tree
    from tests.framework.test_research_versions import idea_request
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    tree.configure(db.conn, {'authorization_scope': tree.PLAN_SCOPE,
        'research_tree': {'protocol': tree.PROTOCOL, 'completion_target': 'plan_reviewed'}})
    tree.sync(db.conn)
    expected = tree.view.__wrapped__(db.conn)
    statements = []
    db.conn.set_trace_callback(statements.append)
    changes = db.conn.total_changes
    try:
        assert tree.view(db.conn) == expected
        assert db.conn.total_changes == changes and not db.conn.in_transaction
        assert sum(sql == 'BEGIN' for sql in statements) == 1
        revision = service.create_version(idea_request(contract, head=original['version_id'],
            key='new-head', payload={**original['payload'], 'prediction': 'A revised prospective prediction.'}))
        tree.sync(db.conn)
        current = tree.view(db.conn)
        branch = next(b for b in current['branches'] if original['version_id'] in b['version_ids'])
        assert branch['current_version_ids'] == [revision['version_id']]
        assert branch['qualifications'][revision['version_id']]['qualification'] == 'undetermined'
        assert not db.conn.in_transaction
    finally:
        db.conn.set_trace_callback(None)


def test_action_material_phase_has_one_snapshot_and_refreshes_after_exit(research):
    from edara.framework.research.service import ResearchService
    db, service, _ = research
    statements = []
    db.conn.set_trace_callback(statements.append)
    original_changes = db.conn.total_changes
    try:
        with read_scope(db.conn):
            first = service._evidence('e1')
            assert service._evidence('e1') == first
            assert db.conn.total_changes == original_changes
            assert sum(sql == 'BEGIN' for sql in statements) == 1
            with sqlite3.connect(db.path) as other:
                other.execute("UPDATE evidence SET claim=? WHERE evidence_id='e1'",
                              ('The bounded observation has an additional limitation.',))
            # Existing read_scope retains its snapshot until exit.
            assert service._evidence('e1')['claim'] == 'A bounded effect was observed.'
        second = ResearchService(db.conn)._evidence('e1')
        assert second['claim'] == 'The bounded observation has an additional limitation.'
        assert first['claim'] == 'A bounded effect was observed.'
        assert not db.conn.in_transaction
    finally:
        db.conn.set_trace_callback(None)


def test_retained_proof_is_shared_but_budget_and_new_unknowns_are_not_hidden(research, monkeypatch):
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeService
    from edara.framework.storage.legacy_ro_adapter import _retention_proof, describe
    from tests.framework.test_research_rounds import captured_rejection, liability_rows
    db, _, _ = research
    old = captured_rejection(db)
    original_rows = liability_rows(db.conn, old['operation_id'])
    budget = RuntimeService(db.conn).budget()
    original_get = OperationService.get
    reads = []

    def get(service, identity):
        reads.append(identity)
        return original_get(service, identity)

    monkeypatch.setattr(OperationService, 'get', get)
    with read_scope(db.conn):
        desc = describe(db.conn, old['operation_id'])
        assert desc['operation_id'] == old['operation_id']
        first = _retention_proof(db.conn, old['operation_id'])
        count = len(reads)
        assert _retention_proof(db.conn, old['operation_id']) == first
        assert len(reads) == count
        attempt = dict(db.fetchone('SELECT * FROM execution_attempts WHERE operation_id=?', (old['operation_id'],)))
        attempt.update(number=2, transport_status='outcome_unknown', billing_status='billing_unknown',
                       quote_microusd=0, held_microusd=0)
        db.execute('INSERT INTO execution_attempts(' + ','.join(attempt) + ') VALUES(' +
                   ','.join('?' for _ in attempt) + ')', tuple(attempt.values()))
        assert not _retention_proof(db.conn, old['operation_id'])
        assert len(reads) > count
        updated = OperationService.unresolved_operations(db.conn)
        assert any(item['operation_id'] == old['operation_id'] for item in updated)
    assert liability_rows(db.conn, old['operation_id']) == original_rows
    assert RuntimeService(db.conn).budget() == budget


def test_search_proof_does_not_load_unrelated_query_bodies(research):
    from edara.framework.policy.verify_ledger import verify_connection
    db, _, _ = research
    for index in range(60):
        identity = 'irrelevant-query-' + str(index)
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (identity, '', 'scout_query', 'scout', 'done',
             json.dumps({'large_irrelevant_material': 'x' * 20000}),
             json.dumps({'large_irrelevant_result': 'y' * 20000}), '2026-01-01T00:00:00Z'),
        )
    db.conn.commit()
    def authorize(action, table, column, *_):
        if action == sqlite3.SQLITE_READ and table == 'jobs' and column in {'payload', 'result'}:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    try:
        db.conn.set_authorizer(authorize)
        report = verify_connection(db.conn, full=False)
        assert report['ok'] and not report['issues']
    finally:
        db.conn.set_authorizer(None)


def test_execution_lookup_uses_roots_and_invalidates_on_a_new_successor():
    from edara.framework.execution.read_scope import memoized_read
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE jobs(job_id TEXT PRIMARY KEY,payload TEXT,status TEXT)')
    conn.execute('CREATE TABLE execution_state(execution_id TEXT PRIMARY KEY,config_json TEXT,'
                 'config_sha256 TEXT,desired_control TEXT,owner_epoch INTEGER)')
    def execution(identity, predecessor=None):
        config = {'authorization_scope': 'research_plan', 'mode': 'fake',
                  'predecessor_execution_id': predecessor}
        conn.execute('INSERT INTO jobs VALUES(?,?,?)', (identity, '{"kind":"policy"}', 'paused'))
        conn.execute('INSERT INTO execution_state VALUES(?,?,?,?,?)',
                     (identity, json.dumps(config), digest(config), 'pause', 1))
    execution('origin')
    execution('successor', 'origin')
    for index in range(200):
        conn.execute('INSERT INTO jobs VALUES(?,?,?)',
                     ('task-' + str(index), json.dumps({'kind': 'author', 'body': 'x' * 500}), 'done'))
    conn.commit()
    queries = []

    @memoized_read
    def latest_successor(c, root_id):
        queries.append(root_id)
        current = root_id
        while True:
            row = c.execute(
                "SELECT execution_id FROM execution_state WHERE json_extract(config_json,'$.predecessor_execution_id')=?",
                (current,),
            ).fetchone()
            if not row:
                return current
            current = row[0]

    try:
        with read_scope(conn):
            assert latest_successor(conn, 'origin') == 'successor'
            assert latest_successor(conn, 'origin') == 'successor'
            assert len(queries) == 1
            execution('next', 'successor')
            assert latest_successor(conn, 'origin') == 'next'
        assert latest_successor(conn, 'origin') == 'successor'
    finally:
        conn.close()


def test_atom_proof_reuse_keeps_negative_and_observes_changed_material(tmp_path):
    from edara.framework.execution.read_scope import memoized_read
    from edara.framework.policy.research_rounds import historical_scope
    path = tmp_path / 'proof.db'
    conn = sqlite3.connect(path)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('CREATE TABLE scout_queries(query_id TEXT,round_id TEXT,target_json TEXT,created_at TEXT)')
    conn.commit()
    other = sqlite3.connect(path)
    statements = []
    conn.set_trace_callback(statements.append)
    target = {'atom_id': 'source-a', 'atom_sha256': 'a' * 64}

    @memoized_read
    def proof(c, binding):
        rows = c.execute('SELECT query_id,target_json FROM scout_queries').fetchall()
        matched = [r[0] for r in rows if json.loads(r[1]) == binding]
        return {'need_ids': matched, 'completed': bool(matched),
                'blocking_reasons': [] if matched else ['atom_search_required']}

    try:
        with read_scope(conn):
            first = proof(conn, target)
            assert not first['completed'] and first['blocking_reasons'] == ['atom_search_required']
            first['blocking_reasons'].clear()
            assert proof(conn, target)['blocking_reasons'] == ['atom_search_required']
            assert sum('SELECT query_id,target_json' in sql for sql in statements) == 1
            with historical_scope(conn, 'another-round'):
                assert not proof(conn, target)['completed']
            assert sum('SELECT query_id,target_json' in sql for sql in statements) == 2
            other.execute('INSERT INTO scout_queries VALUES(?,?,?,?)', ('new', 'r1', json.dumps(target), 'now'))
            other.commit()
            assert proof(conn, target)['need_ids'] == []
        assert proof(conn, target)['need_ids'] == ['new'] and proof(conn, target)['completed']
        with read_scope(conn):
            proof(conn, target)
            conn.execute('UPDATE scout_queries SET target_json=?',
                         (json.dumps({**target, 'atom_sha256': 'b' * 64}),))
            assert proof(conn, target)['need_ids'] == []
            assert proof(conn, {**target, 'atom_sha256': 'b' * 64})['need_ids'] == ['new']
        assert proof(conn, target)['need_ids'] == ['new']
    finally:
        other.close()
        conn.close()


def test_catalog_walk_keeps_all_exact_paths_and_cannot_expand_review_scope(monkeypatch):
    from edara.framework.research import references, reviews
    packet = {
        'target': {'payload': {'a/b~c': [False, 0, '', None, {}, [], {'x': 'bounded'}]}},
        'topic': {'questions': [{'question': 'effect?'}], 'secret': {'value': 'excluded'}},
        'evidence': [{'evidence_id': 'e1', 'claim': 'bounded', 'quote': '', 'payload': {'unit': 's'},
                      'private': 'not a field citation'}],
        'upstream': [{'payload': {'limit': 'retained'}, 'hidden': 'excluded'}],
        'materials': [{'payload': {'scope': 'original'}}],
        'candidate_evidence': {'checklist': [{'criterion': 'not a field citation'}]}}
    # The original root-resolving algorithm provides an independent traversal.
    expected = set()
    def original(value, path=''):
        if path and reviews._valid_ref('packet:' + path, packet):
            expected.add('packet:' + path)
        if isinstance(value, dict):
            for key, child in value.items():
                original(child, path + '/' + key.replace('~', '~0').replace('/', '~1'))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                original(child, path + '/' + str(index))
    original(packet)
    before = deepcopy(packet)
    def forbidden(*args, **kwargs):
        raise AssertionError('A catalog node must not resolve its path from the root again')
    monkeypatch.setattr(reviews, '_valid_ref', forbidden)
    catalog = references.review_catalog(packet)
    actual = {item['reference'] for item in catalog.values() if item['kind'] == 'field'}
    assert actual == expected and packet == before
    assert {'packet:/target/payload/a~1b~0c/0', 'packet:/target/payload/a~1b~0c/1'} <= actual
    assert not any('/private' in ref or '/hidden' in ref or '/secret' in ref or
                   '/candidate_evidence' in ref for ref in actual)
    assert 'packet:/evidence/0/quote' not in actual


@pytest.mark.parametrize('kind', ['processed', 'consumed'])
def test_receipt_layers_share_proofs_without_hiding_changes_or_consumer_binding(tmp_path, monkeypatch, kind):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution import correction, output
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.output_contract import OutputContract
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.db import Database
    from tests.framework.test_execution_operations import _job, _raw
    from tests.framework.test_p1a_live_ledger import _profile

    sent = []
    expected = {'verdict': 'insufficient', 'reason': 'Preserve the scientific limitation.'}
    contract = OutputContract(role='research_reviewer', semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']}, 'reason': {'type': 'string'}},
        'required': ['verdict', 'reason']})

    async def send(prepared, profile):
        material = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(material)
        return _raw(prepared, content=json.dumps(expected))

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    db = Database(tmp_path / 'research.db')
    profile = _profile()
    reader = {'processed': output.processed_receipt, 'consumed': correction.consumed_output_receipt}[kind]
    try:
        with execution_scope(db, kind='fixture', budget_microusd=200_000,
                             config={'profile': profile.model_dump(mode='json')}):
            _job(db, 'origin'); _job(db, 'unbound-consumer')
            db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'",
                       (json.dumps({'reviewer_id': 'independent-origin'}),))
            db.conn.commit()
            client = LiveModelClient(db, profile, budget_microusd=200_000)
            assert client.complete_json('Independent frozen review', '{}', job_id='origin',
                kind=contract.role, output_contract=contract) == expected
            identity, budget, calls = client.last_call_id, RuntimeService(db.conn).budget(), len(sent)
            statements = []
            db.conn.set_trace_callback(statements.append)
            with read_scope(db.conn):
                first = reader(db.conn, identity, job_id='origin')
                first['result']['verdict'] = 'pass'
                reads = sum('FROM execution_operations WHERE operation_id=' in s for s in statements)
                assert reads > 0
                assert reader(db.conn, identity, job_id='origin')['result'] == expected
                assert sum('FROM execution_operations WHERE operation_id=' in s for s in statements) == reads
                with pytest.raises(FrameworkError, match='continuation'):
                    reader(db.conn, identity, job_id='unbound-consumer')
                if kind == 'processed':
                    assert reader(db.conn, identity, job_id='origin', legacy_contract=contract)['result'] == expected
                    with pytest.raises(FrameworkError, match='cannot be replaced'):
                        reader(db.conn, identity, job_id='origin', legacy_contract=contract.model_copy(update={'role': 'foreign-role'}))
                    with pytest.raises(FrameworkError, match='expected'):
                        reader(db.conn, identity, job_id='origin', request={'user': 'foreign materials'})
                    with pytest.raises(FrameworkError, match='cannot be replaced'):
                        reader(db.conn, identity, job_id='origin',
                               legacy_contract=contract.model_copy(update={'role': 'foreign-role'}).model_dump(by_alias=True))
                db.execute("UPDATE calls SET request_json='{}' WHERE call_id=?", (first['call_id'],))
                with pytest.raises(FrameworkError):
                    reader(db.conn, identity, job_id='origin')
            db.conn.set_trace_callback(None)
            assert len(sent) == calls and RuntimeService(db.conn).budget() == budget
    finally:
        db.close()
