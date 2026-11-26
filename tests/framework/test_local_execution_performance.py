"""Local work must get cheaper without changing scientific or billing facts."""
from copy import deepcopy
import json
import sqlite3

import pytest

from edara.framework.providers import capacity
from tests.framework.test_p1a_max_capacity import maximum_profile, snapshot
from tests.framework.test_research_versions import research


@pytest.mark.parametrize('policy', ['max_available/v1', 'max_available/v2'])
@pytest.mark.parametrize('desired', [1, 9, 10, 99, 100, 999, 1000])
def test_capacity_search_matches_exhaustive_complete_wire_prices(policy, desired):
    profile = maximum_profile(capacity_policy=policy, context_window=1_000_000,
                              max_output_tokens=1000)
    profile = profile.model_copy(update={'pricing': profile.pricing.model_copy(update={
        'input_microusd_per_million': 1_300_001, 'output_microusd_per_million': 800_003})})
    body = {'model': profile.model, 'stream': False, 'thinking': {'type': 'disabled'},
        'messages': [{'role': 'user', 'content': '条件、引用与 emoji 🧪; max_tokens: 1 ' * 100}],
        'tools': [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {
            'type': 'object', 'properties': {'query': {'type': 'string'}}}}}]}
    original = deepcopy(body)
    # Independent exhaustive reference, including every actual UTF-8 wire and
    # integer price rounding around decimal-width boundaries.
    candidates = {}
    for limit in range(1, profile.max_output_tokens + 2):
        wire = capacity.canonical({**body, 'max_tokens': limit})
        inputs = profile.context_window if policy.endswith('/v2') else len(wire) + 1024
        candidates[limit] = (wire, inputs, capacity.quote_for(profile, inputs, limit))
    available = candidates[desired][2].cost_bound_microusd
    expected = max(limit for limit, (_, inputs, quote) in candidates.items()
                   if limit <= profile.max_output_tokens and quote.cost_bound_microusd <= available
                   and (0 if policy.endswith('/v2') else inputs) + limit + profile.context_margin <= profile.context_window)
    actual, wire, inputs, quote, decision = capacity.plan_maximum(profile, body, snapshot(available),
        estimator=capacity.CEILING_ESTIMATOR if policy.endswith('/v2') else 'canonical-request-utf8-bytes-plus-1024/v1',
        max_response_bytes=1_000_000)
    assert (wire, inputs, quote) == candidates[expected]
    assert actual == json.loads(wire) == {**body, 'max_tokens': expected}
    assert decision['constraints']['next_input_bound'] == candidates[expected + 1][1]
    assert decision['constraints']['next_quote_microusd'] == candidates[expected + 1][2].cost_bound_microusd
    assert body == original


def test_capacity_planning_serializes_large_message_body_only_twice(monkeypatch):
    profile = maximum_profile(capacity_policy='max_available/v2', max_output_tokens=262_144,
                              context_window=1_000_000)
    body = {'model': profile.model, 'stream': False, 'thinking': {'type': 'disabled'},
            'messages': [{'role': 'user', 'content': 'Complete frozen material ' * 50_000}]}
    original, message_serializations = capacity.canonical, []
    def counted(value):
        if isinstance(value, dict) and 'messages' in value:
            message_serializations.append(value.get('max_tokens'))
        return original(value)
    monkeypatch.setattr(capacity, 'canonical', counted)
    _, wire, _, _, decision = capacity.plan_maximum(profile, body, snapshot(2_000_000),
        estimator=capacity.CEILING_ESTIMATOR, max_response_bytes=1_000_000)
    assert decision['output_limit'] == 262_144
    assert message_serializations == [1, 262_144]
    assert json.loads(wire)['messages'] == body['messages']


@pytest.mark.parametrize('control', ['pause', 'stop'])
def test_verified_negative_receipt_reuse_keeps_mutations_and_control_outside_cache(tmp_path, monkeypatch, control):
    from edara.framework.execution.context import execution_scope, current_context
    from edara.framework.execution.correction import consumed_output_receipt
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.output_contract import OutputContract
    from edara.framework.execution.read_scope import read_scope
    from edara.framework.execution.service import RuntimeService, RuntimeControlError
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.db import Database
    from tests.framework.test_execution_operations import _job, _raw

    contract = OutputContract(
        role='research_reviewer',
        semantic_validator='fixture/v1',
        schema={'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']}}, 'required': ['verdict']},
    )
    sent = []

    async def send(prepared, prof):
        sent.append(deepcopy(prepared))
        return _raw(prepared, content='{"verdict":"insufficient"}')

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    profile = maximum_profile()
    db = Database(tmp_path / 'research.db')
    other = sqlite3.connect(db.path, timeout=0.2)
    try:
        with execution_scope(db, kind='fixture', config={'profile': profile.model_dump(mode='json')},
                             budget_microusd=200_000) as execution:
            _job(db, 'original')
            db.execute('UPDATE jobs SET payload=? WHERE job_id=?', (json.dumps({'reviewer_id': 'independent-original'}), 'original'))
            db.conn.commit()
            client = LiveModelClient(db, profile, budget_microusd=200_000)
            result = client.complete_json('Keep the independent scientific judgment.', json.dumps({'target': 'original'}),
                                          job_id='original', kind='research_reviewer', output_contract=contract)
            assert result == {'verdict': 'insufficient'}
            origin = client.last_call_id
            budget = RuntimeService(db.conn).budget()
            original, verified = OperationService.get, []

            def get_spy(self, identity, *args, **kwargs):
                if identity == origin:
                    verified.append(identity)
                return original(self, identity, *args, **kwargs)

            monkeypatch.setattr(OperationService, 'get', get_spy)
            with read_scope(db.conn):
                first = consumed_output_receipt(db.conn, origin)
                per_miss = len(verified)
                assert per_miss >= 1
                first['result']['verdict'] = 'pass'
                assert consumed_output_receipt(db.conn, origin)['result'] == {'verdict': 'insufficient'}
                assert len(verified) == per_miss
                RuntimeService(other).control(execution['execution_id'], control,
                    expected_control_revision=execution['control_revision'], idempotency_key=control + '-during-proof')
            with pytest.raises(RuntimeControlError) as paused:
                RuntimeService(db.conn).assert_dispatch(execution['execution_id'], current_context(db.conn)['owner_token'])
            assert paused.value.code == ('runtime_paused' if control == 'pause' else 'runtime_stopped')
            with read_scope(db.conn):
                assert consumed_output_receipt(db.conn, origin)['result'] == {'verdict': 'insufficient'}
                assert len(verified) == per_miss * 2
                db.execute("INSERT INTO meta(key,value) VALUES('proof-mutation','present')")
                assert consumed_output_receipt(db.conn, origin)['result'] == {'verdict': 'insufficient'}
                assert len(verified) == per_miss * 3
            assert RuntimeService(db.conn).budget() == budget and len(sent) == 1
    finally:
        other.close()
        db.close()


def test_same_read_defaults_share_a_result_but_material_arguments_still_bind():
    from edara.framework.execution.read_scope import memoized_read, read_scope
    conn = sqlite3.connect(':memory:')
    queried = []
    @memoized_read
    def lookup(c, identity, request=None):
        queried.append((identity, request))
        return {'identity': identity, 'request': request}
    try:
        with read_scope(conn):
            first = lookup(conn, 'original')
            assert lookup(conn, 'original', request=None) == first
            assert lookup(conn, identity='original', request=None) == first
            assert lookup(conn, 'original', None) == first
            assert len(queried) == 1
            first['request'] = {'changed': True}
            assert lookup(conn, 'original')['request'] is None
            assert lookup(conn, 'original', {'changed': True})['request'] == {'changed': True}
            assert len(queried) == 2
    finally:
        conn.close()


def test_verify_ledger_ignores_large_raw_and_payload_blobs(research):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.verify_ledger import verify_connection
    from edara.framework.scout.query import validate_target
    db, _, contract = research
    OperationService(db.conn).initialize()
    large = 'x' * 50_000
    for idx in range(20):
        db.execute(
            'INSERT INTO execution_raw_responses(raw_id,operation_id,attempt_number,raw_hash,raw_json,created_at) VALUES(?,?,?,?,?,?)',
            (f'raw-foreign-{idx}', f'op-foreign-{idx}', 1, f'hash-{idx}', json.dumps({'body': large}), '2026-01-01T00:00:00Z'),
        )
    db.conn.commit()
    with pytest.raises(FrameworkError):
        validate_target(db.conn, {'need_id': 'bad', 'limits': 'malformed'})
    def authorize(action, table, column, *_):
        if action == sqlite3.SQLITE_READ and table == 'execution_raw_responses' and column == 'raw_json':
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    try:
        db.conn.set_authorizer(authorize)
        report = verify_connection(db.conn, full=False)
        assert report['ok'] and not report['issues']
    finally:
        db.conn.set_authorizer(None)


def test_status_query_uses_small_covering_index_and_migration_retains_rows(research):
    from edara.framework.execution.service import RuntimeService
    db, _, _ = research
    before = [tuple(r) for r in db.conn.execute('SELECT * FROM jobs ORDER BY rowid')]
    RuntimeService(db.conn).initialize()
    sql = ('SELECT job_id,parent_job_id,kind,phase,status,error FROM jobs '
           'WHERE execution_id=? AND job_id<>? ORDER BY rowid DESC LIMIT 101')
    plan = [r[3] for r in db.conn.execute('EXPLAIN QUERY PLAN ' + sql, ('execution', 'execution'))]
    assert any('COVERING INDEX execution_jobs_summary' in detail for detail in plan)
    assert [tuple(r) for r in db.conn.execute('SELECT * FROM jobs ORDER BY rowid')] == before


def test_policy_directory_hash_never_loads_frozen_observations_or_menus(research):
    from edara.framework.policy.tree_store import ensure_tree_schema, list_branches, list_reopen_triggers
    db, _, _ = research
    ensure_tree_schema(db.conn)
    def authorize(action, table, column, *_):
        if action == sqlite3.SQLITE_READ and (
            (table == 'research_tree_checkpoints' and column == 'world_state_summary_json')
            or (table == 'execution_raw_responses' and column == 'raw_json')
            or (table == 'research_versions' and column == 'payload_json')
        ):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    try:
        db.conn.set_authorizer(authorize)
        assert list_branches(db.conn, 'exec-1') == []
        assert list_reopen_triggers(db.conn, 'exec-1') == []
    finally:
        db.conn.set_authorizer(None)


def test_read_cache_keeps_proofs_among_small_reads_and_bounds_large_materials(monkeypatch):
    from edara.framework.execution import read_scope as cache
    conn = sqlite3.connect(':memory:')
    checked = []
    @cache.memoized_read
    def proof(c):
        checked.append(1)
        return {'negative': ['retained scientific finding']}
    @cache.memoized_read
    def identity(c, number):
        return {'id': number}
    @cache.memoized_read
    def material(c, size):
        return {'text': 'x' * size}
    try:
        with cache.read_scope(conn):
            value = proof(conn)
            for number in range(400):
                identity(conn, number)
            value['negative'].clear()
            assert proof(conn)['negative'] == ['retained scientific finding']
            assert len(checked) == 1
        monkeypatch.setattr(cache, '_ENTRY_LIMIT', 4000)
        with cache.read_scope(conn):
            proof(conn)
            for size in range(5000, 5500):
                material(conn, size)
            assert proof(conn)['negative'] and len(checked) == 2
        monkeypatch.setattr(cache, '_BYTE_LIMIT', 6000)
        with cache.read_scope(conn) as view:
            proof(conn)
            material(conn, 10000)  # Oversized values cannot flush small proofs.
            assert proof(conn)['negative'] and len(checked) == 3
            for size in (1000, 1500, 2000, 2500):
                material(conn, size)
                assert view.bytes <= 6000 and len(view.values) == len(view.sizes)
            view.clear()
            assert view.bytes == 0 and not view.values and not view.sizes
    finally:
        conn.close()


@pytest.mark.parametrize('verdict', ['pass', 'partial'])
def test_observation_preserves_old_judgment_without_rebuilding_its_eligibility(research, monkeypatch, verdict):
    from edara.framework.research.models import ReviewRequest, ExecutionContext
    from edara.framework.research.service import ResearchService
    from edara.framework.research.reviews import get_bundle
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.policy.bootstrap import _ensure_mandate
    from tests.framework.test_research_versions import idea_request, approve
    db, service, contract = research
    _ensure_mandate(db.conn, contract['version_id'])
    first = service.create_version(idea_request(contract))
    reviewed = approve(db, service, first, overrides={'rq:rq-1': verdict})
    saved = get_bundle(db.conn, reviewed['review_bundle_id'])
    current = service.create_version(idea_request(contract, head=first['version_id'], key='revised',
        payload={**first['payload'], 'prediction': 'A different prospective observation under the original constraints.'}))
    reviewers = fake_reviewers(db)
    policy = service.review_policy(current['version_id'], reviewers=[r.descriptor() for r in reviewers])
    service.prepare_review(ReviewRequest(version_id=current['version_id'], expected_head=current['version_id'],
        expected_topic_contract_version=contract['version_id'], idempotency_key='pending-current', mode='fake',
        execution_context=ExecutionContext(source='test', actor='operator')), policy)
    original, checked = ResearchService.eligibility, []
    def eligibility(self, identity, *args, **kwargs):
        checked.append(identity)
        return original(self, identity, *args, **kwargs)
    monkeypatch.setattr(ResearchService, 'eligibility', eligibility)
    changes = db.conn.total_changes
    view = service.snapshot()
    assert db.conn.total_changes == changes
    assert first['version_id'] not in checked and current['version_id'] in checked
    assert any(a['version_id'] == current['version_id'] for a in view['artifacts'])
    assert all(a['version_id'] != first['version_id'] for a in view['artifacts'])
    assert get_bundle(db.conn, reviewed['review_bundle_id']) == saved
