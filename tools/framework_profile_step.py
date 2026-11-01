#!/usr/bin/env python3
"""Replay a committed Policy step on a private copy, stopping before any model call.

Use --profile to locate repeated work, then omit it for elapsed-time comparisons.
The source workspace is read-only. Scientific records are never removed to force
replay: an in-memory interrupted-step projection exercises the original receipt,
idempotent publication, observation/menu and next dispatch preparation.
"""
from __future__ import annotations

import argparse
from collections import Counter, OrderedDict, defaultdict
from contextlib import ExitStack
import cProfile
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import pstats
import shutil
import socket
import sqlite3
import sys
import threading
import time
import traceback
from unittest.mock import patch


def fingerprints(conn, limits=None):
    tables = ('calls', 'execution_attempts', 'execution_raw_responses',
              'execution_settlements', 'execution_grants', 'research_versions',
              'research_review_attempts', 'research_review_bundles', 'research_commands',
              'policy_evidence_rounds', 'policy_topic_core_records', 'execution_processing',
              'execution_response_selections', 'execution_continuations')
    result = {}
    for table in tables:
        digest = hashlib.sha256()
        count = 0
        suffix = ' LIMIT ' + str(limits[table]['count']) if limits else ''
        for row in conn.execute('SELECT * FROM ' + table + ' ORDER BY rowid' + suffix):
            digest.update(json.dumps(list(row), ensure_ascii=False, separators=(',', ':')).encode())
            digest.update(b'\n')
            count += 1
        result[table] = {'count': count, 'sha256': digest.hexdigest()}
    return result


class SQLMetrics:
    def __init__(self):
        self.queries = defaultdict(Counter)
        self.transactions = []

    def connection(self):
        metrics = self

        class Cursor(sqlite3.Cursor):
            def execute(self, sql, parameters=()):
                self.metric = metrics.queries[' '.join(sql.split())]
                started = time.perf_counter()
                try:
                    return super().execute(sql, parameters)
                finally:
                    self.metric['queries'] += 1
                    self.metric['execute_seconds'] += time.perf_counter() - started

            def counted(self, values):
                for value in values:
                    if value is not None:
                        self.metric['rows'] += 1
                        for item in value:
                            if isinstance(item, str):
                                self.metric['text_chars'] += len(item)
                            elif isinstance(item, bytes):
                                self.metric['blob_bytes'] += len(item)

            def fetchone(self):
                started = time.perf_counter()
                value = super().fetchone()
                self.metric['fetch_seconds'] += time.perf_counter() - started
                self.counted((value,))
                return value

            def fetchall(self):
                started = time.perf_counter()
                values = super().fetchall()
                self.metric['fetch_seconds'] += time.perf_counter() - started
                self.counted(values)
                return values

            def __next__(self):
                started = time.perf_counter()
                try:
                    value = super().__next__()
                finally:
                    self.metric['fetch_seconds'] += time.perf_counter() - started
                self.counted((value,))
                return value

        class Connection(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                active = self.in_transaction
                result = self.cursor(factory=Cursor).execute(sql, parameters)
                if not active and self.in_transaction:
                    self.started_transaction = (time.perf_counter(), 'write' if
                        not sql.lstrip().upper().startswith('BEGIN') or 'IMMEDIATE' in sql.upper() else 'read')
                return result

            def ended(self):
                start = getattr(self, 'started_transaction', None)
                if start and not self.in_transaction:
                    metrics.transactions.append({'kind': start[1], 'seconds': time.perf_counter() - start[0]})
                    self.started_transaction = None

            def commit(self):
                result = super().commit()
                self.ended()
                return result

            def rollback(self):
                result = super().rollback()
                self.ended()
                return result

        return Connection

    def snapshot(self):
        return [{'sql': sql, **dict(counts)} for sql, counts in self.queries.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--execution-id', required=True)
    parser.add_argument('--step', required=True, type=int)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--profile', action='store_true')
    args = parser.parse_args()
    source, output = args.workspace.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('The private output must be outside the source workspace')
    output.mkdir(parents=True, exist_ok=False)
    workspace = output / 'workspace'
    workspace.mkdir()
    with sqlite3.connect((source / 'research.db').as_uri() + '?mode=ro', uri=True) as original:
        original.execute('PRAGMA query_only=ON')
        with sqlite3.connect(workspace / 'research.db') as copied:
            original.backup(copied)
        assert original.total_changes == 0
    shutil.copy2(source / 'topic.json', workspace / 'topic.json')

    from edara.framework.execution.service import RuntimeService, RuntimeControlError
    from edara.framework.execution.context import current_context
    from edara.framework.execution import read_scope
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.runtime import build
    from edara.framework.version import source_version

    conn = sqlite3.connect(workspace / 'research.db')
    conn.row_factory = sqlite3.Row
    service = RuntimeService(conn)
    state = service.get_execution(args.execution_id)
    assert state['status'] == 'paused' and not state['inflight']
    config, budget = state['config'], service.budget()
    run_id = state['command']['policy_run_id']
    step = dict(conn.execute('SELECT * FROM policy_steps WHERE policy_run_id=? AND step=?',
                             (run_id, args.step)).fetchone())
    assert step['status'] in {'done', 'done_recovered'} and step['action_job_id']
    before = fingerprints(conn)
    service.control(args.execution_id, 'resume', expected_control_revision=state['control_revision'],
                    idempotency_key='offline-performance-resume', reason='Private no-network performance replay')
    conn.close()

    def credentials(value):
        if isinstance(value, dict):
            if value.get('credential_env'):
                os.environ[value['credential_env']] = 'offline-no-network'
            for child in value.values():
                credentials(child)
        elif isinstance(value, list):
            for child in value:
                credentials(child)
    credentials(config)
    profiler, sql = cProfile.Profile(), SQLMetrics()
    cache, phases, boundary = Counter(), [], {}
    original_connect = sqlite3.connect
    factory = sql.connection()

    def connect(*a, **kw):
        kw.setdefault('factory', factory)
        return original_connect(*a, **kw)

    class Entries(OrderedDict):
        def __getitem__(self, key):
            cache['hits'] += 1
            return super().__getitem__(key)

        def __setitem__(self, key, value):
            cache['stores'] += 1
            return super().__setitem__(key, value)

        def popitem(self, *a, **kw):
            cache['evictions'] += 1
            return super().popitem(*a, **kw)

        def clear(self):
            if self:
                cache['invalidations'] += 1
            return super().clear()

    def phase(function):
        @wraps(function)
        def measured(*a, **kw):
            started = time.perf_counter()
            print(json.dumps({'phase_start': function.__qualname__}), flush=True)
            try:
                return function(*a, **kw)
            finally:
                item = {'phase': function.__qualname__, 'seconds': time.perf_counter() - started}
                phases.append(item)
                print(json.dumps(item), flush=True)
        return measured

    def guard(client, *a, **kw):
        assert not client.db.conn.in_transaction, 'A material read transaction reached the model boundary'
        if not boundary:
            if args.profile:
                profiler.disable()
            boundary.update(seconds=time.perf_counter() - started, next_call_kind=kw.get('kind'),
                            sql=sql.snapshot(), cache=dict(cache), transactions=list(sql.transactions),
                            request_sha256=hashlib.sha256(json.dumps([a, kw], sort_keys=True, default=str).encode()).hexdigest())
            print(json.dumps({'next_request_blocked': boundary['next_call_kind'],
                              'seconds': boundary['seconds']}), flush=True)
        runtime_service = RuntimeService(client.db.conn)
        ctx = current_context(client.db.conn)
        live = runtime_service.get_execution(ctx['execution_id'])
        if live['desired_control'] != 'pause':
            runtime_service.control(live['execution_id'], 'pause',
                expected_control_revision=live['control_revision'], idempotency_key='offline-performance-boundary')
        raise RuntimeControlError('execution_paused', 'Offline measurement stops before a new model call')

    async def forbidden(*a, **kw):
        raise AssertionError('Outbound model transport is forbidden')

    def network(*a, **kw):
        raise AssertionError('Outbound network is forbidden')

    saved_step = PolicyLoop._step
    def interrupted_step(loop, number):
        value = saved_step(loop, number)
        return {**value, 'status': 'running'} if number == args.step else value

    # Profiling itself must not turn the old slow implementation into a lease
    # failure. Real lease/control responsiveness is validated separately.
    original_claim, original_heartbeat = RuntimeService.claim_owner, RuntimeService.heartbeat
    def claim(service, owner, **kw):
        return original_claim(service, owner, ttl_seconds=21600)
    def heartbeat(service, owner, **kw):
        return original_heartbeat(service, owner, ttl_seconds=21600)

    done = threading.Event()
    def progress():
        while not done.wait(30):
            frame = sys._current_frames().get(threading.main_thread().ident)
            if frame:
                print('OFFLINE STACK\n' + ''.join(traceback.format_stack(frame, limit=25)), flush=True)
    threading.Thread(target=progress, daemon=True).start()
    frozen_source = source_version()
    started = time.perf_counter()
    runtime = None
    try:
        with ExitStack() as stack:
            if args.profile:
                stack.enter_context(patch.object(sqlite3, 'connect', connect))
                stack.enter_context(patch.object(read_scope, 'OrderedDict', Entries))
            stack.enter_context(patch.object(LiveModelClient, 'complete_json', guard))
            stack.enter_context(patch('edara.framework.providers.live.send_raw', forbidden))
            stack.enter_context(patch.object(socket.socket, 'connect', network))
            stack.enter_context(patch.object(RuntimeService, 'claim_owner', claim))
            stack.enter_context(patch.object(RuntimeService, 'heartbeat', heartbeat))
            stack.enter_context(patch.object(PolicyLoop, '_step', interrupted_step))
            stack.enter_context(patch.object(PolicyLoop, '_step_numbers', lambda self: iter((args.step, args.step + 1))))
            for name in ('_research_snapshot', '_committed_action', '_complete_research_step', '_choose'):
                stack.enter_context(patch.object(PolicyLoop, name, phase(getattr(PolicyLoop, name))))
            for name in ('_check', '_preflight_cost', '_review_version'):
                stack.enter_context(patch.object(ResearchActions, name, phase(getattr(ResearchActions, name))))
            runtime = build(workspace, config)
            loop = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode=config['mode'],
                execute=True, audit_model=runtime.audit, config=config, run_id=run_id,
                execution_id=args.execution_id, resume=True, budget_microusd=config['budget_microusd'])
            if args.profile:
                profiler.enable()
            result = loop.run()
        conn = runtime.memory.conn
        after = fingerprints(conn, before)
        counts = {table: conn.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for table in before}
        retained = ('calls', 'execution_attempts', 'execution_raw_responses', 'execution_settlements',
                    'execution_grants', 'research_versions', 'policy_evidence_rounds', 'policy_topic_core_records')
        outcome = {'source_version': frozen_source, 'profile_enabled': args.profile,
            'seconds_to_next_request': boundary.get('seconds'), 'total_seconds': time.perf_counter() - started,
            'next_call_kind': boundary.get('next_call_kind'), 'status': result['status'], 'error': result.get('error'),
            'next_request_sha256': boundary.get('request_sha256'), 'transactions': boundary.get('transactions', []),
            'phases': phases, 'sql': boundary.get('sql', []), 'cache': boundary.get('cache', {}),
            'original_records_preserved': before == after, 'original_fingerprints': before,
            'record_counts_after': counts,
            'no_new_paid_work_or_scientific_versions': all(counts[table] == before[table]['count'] for table in retained),
            'budget_unchanged': RuntimeService(conn).budget() == budget, 'budget': budget,
            'configuration_unchanged': RuntimeService(conn).get_execution(args.execution_id)['config'] == config,
            'real_model_calls': 0, 'live_database_writes': 0, 'offline_lease_seconds': 21600}
        if args.profile:
            profiler.disable()
            profiler.dump_stats(str(output / 'profile.pstats'))
            stats = pstats.Stats(profiler)
            outcome['functions'] = sorted(({'file': key[0], 'line': key[1], 'function': key[2],
                'primitive_calls': value[0], 'calls': value[1], 'self_seconds': value[2], 'cumulative_seconds': value[3]}
                for key, value in stats.stats.items()), key=lambda v: -v['cumulative_seconds'])
        (output / 'result.json').write_text(json.dumps(outcome, indent=2) + '\n')
        print(json.dumps({k: outcome[k] for k in ('status', 'seconds_to_next_request',
              'original_records_preserved', 'budget_unchanged', 'configuration_unchanged')}), flush=True)
        assert boundary and result['status'] == 'paused', result
        assert all(outcome[k] for k in ('original_records_preserved', 'budget_unchanged', 'configuration_unchanged',
                                       'no_new_paid_work_or_scientific_versions'))
    finally:
        done.set()
        if args.profile:
            profiler.disable()
            profiler.dump_stats(str(output / 'profile.pstats'))
            (output / 'sql.json').write_text(json.dumps(sql.snapshot(), indent=2) + '\n')
        if runtime:
            runtime.close()


if __name__ == '__main__':
    main()
