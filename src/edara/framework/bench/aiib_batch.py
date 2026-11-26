"""Observe and seal an explicit AIIB cohort over the existing native scheduler.

This module creates no scientific actions, spending ledger or retry workflow.
Its journal is a projection; each Topic's original R2 ledger is authoritative.
"""
from __future__ import annotations

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import time

from .aiib import CAP, bootstrap_case, case_config, case_budget, load_batch, sha256, within, verify_seed_identities
from .case import load_public_case
from .ideabench import publish
from ..domain.contracts import FrameworkError
from ..execution.batch import BatchService
from ..execution.service import RuntimeService, TERMINAL
from ..execution.shared_capacity import defaults_for_configs
from ..execution.store import digest, has_table
from ..policy import delivery
from ..storage.readonly import readonly_connection
from ..ui.policy_worker import validate_research_preparation
from ..topic.service import slug


def now():
    return datetime.now(timezone.utc).isoformat()


def source_fingerprint():
    root = Path(__file__).resolve().parents[2]
    return digest([(str(p.relative_to(root)), sha256(p)) for p in sorted(root.rglob('*.py'))])


def replace_projection(path, value):
    """Only mutable observer summaries use replacement; raw records never do."""
    path = Path(path)
    temp = path.with_name(path.name + '.next')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    os.replace(temp, path)


def _pending_user_requests(conn):
    requests_by_id = {}
    answered = set()
    if has_table(conn, 'research_commands'):
        for row in conn.execute("SELECT kind, result_json, created_at FROM research_commands WHERE kind IN ('research_request','research_response') ORDER BY rowid"):
            payload = json.loads(row['result_json'])
            req_id = payload.get('request_id')
            if not req_id:
                continue
            if row['kind'] == 'research_request':
                requests_by_id[req_id] = {**payload, 'created_at': payload.get('created_at') or row['created_at'], 'answered': False}
            else:
                answered.add(req_id)
    if has_table(conn, 'policy_science_requests'):
        for row in conn.execute('SELECT request_id, round_id, step_id, kind, question_json, created_at FROM policy_science_requests ORDER BY rowid'):
            requests_by_id.setdefault(row['request_id'], {
                'request_id': row['request_id'],
                'round_id': row['round_id'],
                'step_id': row['step_id'],
                'kind': row['kind'],
                'question': json.loads(row['question_json']),
                'created_at': row['created_at'],
                'answered': False,
            })
    if has_table(conn, 'policy_science_responses'):
        for row in conn.execute('SELECT request_id FROM policy_science_responses'):
            answered.add(row['request_id'])
    return [q for req_id, q in requests_by_id.items() if req_id not in answered]


def observe(workspace):
    path = Path(workspace).resolve() / 'research.db'
    if not path.is_file():
        return {'workspace': str(workspace), 'database_exists': False}
    with readonly_connection(path, timeout=10.0, readonly_static=True) as conn:
        conn.execute('BEGIN')
        value = {'workspace':str(workspace), 'database_exists':True,
                 'budget':RuntimeService(conn).budget(), 'counts':{}, 'latest':{}}
        for table in ('research_versions', 'research_review_bundles', 'policy_steps', 'papers',
                      'execution_operations', 'execution_attempts', 'policy_task_failures'):
            if has_table(conn, table):
                value['counts'][table] = conn.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
        columns = {
            'policy_runs': ('policy_run_id', 'execution_id', 'status', 'error'),
            'policy_steps': ('step_id', 'step', 'action', 'status', 'error', 'decision_json'),
            'research_versions': ('version_id', 'kind', 'content_hash', 'created_at'),
            'execution_attempts': ('attempt_id', 'operation_id', 'transport_status', 'billing_status', 'error_code'),
        }
        for table, requested in columns.items():
            if not has_table(conn, table):
                continue
            existing = {r[1] for r in conn.execute('PRAGMA table_info('+table+')')}
            selected = [k for k in requested if k in existing]
            records = [dict(r) for r in conn.execute('SELECT '+','.join(selected)+' FROM '+table+' ORDER BY rowid DESC LIMIT 5')]
            for record in records:
                raw = record.pop('decision_json', None)
                if raw:
                    decision = json.loads(raw)
                    record['reason'] = decision.get('reason')
            value['latest'][table] = records
        if has_table(conn, 'research_versions'):
            value['stage_counts'] = dict(conn.execute('SELECT kind,COUNT(*) FROM research_versions GROUP BY kind'))
        if has_table(conn, 'execution_attempts') and has_table(conn, 'execution_raw_responses'):
            op_cols = {r[1] for r in conn.execute('PRAGMA table_info(execution_operations)')} if has_table(conn, 'execution_operations') else set()
            if 'kind' in op_cols:
                timings = [dict(r) for r in conn.execute(
                    'SELECT a.operation_id,a.number,a.transport_status,a.created_at dispatch_at,r.created_at receipt_at,'
                    'o.kind FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id '
                    'LEFT JOIN execution_raw_responses r ON r.operation_id=a.operation_id AND r.attempt_number=a.number '
                    'ORDER BY a.rowid DESC LIMIT 20')]
                critic_calls = dict(conn.execute("SELECT kind,COUNT(*) FROM execution_operations WHERE kind IN ('edge_critic','edge_critic_batch') GROUP BY kind"))
                if has_table(conn, 'calls'):
                    for k, cnt in conn.execute("SELECT kind,COUNT(*) FROM calls WHERE kind IN ('edge_critic','edge_critic_batch') AND call_id NOT IN (SELECT operation_id FROM execution_operations) GROUP BY kind"):
                        critic_calls[k] = critic_calls.get(k, 0) + cnt
            elif has_table(conn, 'calls'):
                timings = [dict(r) for r in conn.execute(
                    'SELECT a.operation_id,a.number,a.transport_status,a.created_at dispatch_at,r.created_at receipt_at,'
                    'o.kind FROM execution_attempts a JOIN calls o ON o.call_id=a.operation_id '
                    'LEFT JOIN execution_raw_responses r ON r.operation_id=a.operation_id AND r.attempt_number=a.number '
                    'ORDER BY a.rowid DESC LIMIT 20')]
                critic_calls = dict(conn.execute("SELECT kind,COUNT(*) FROM calls WHERE kind IN ('edge_critic','edge_critic_batch') GROUP BY kind"))
            else:
                timings = [dict(r) for r in conn.execute(
                    'SELECT a.operation_id,a.number,a.transport_status,a.created_at dispatch_at,r.created_at receipt_at,'
                    "'' AS kind FROM execution_attempts a "
                    'LEFT JOIN execution_raw_responses r ON r.operation_id=a.operation_id AND r.attempt_number=a.number '
                    'ORDER BY a.rowid DESC LIMIT 20')]
                critic_calls = {}
            for item in timings:
                item['dispatch_to_receipt_seconds'] = (max(0.0, (datetime.fromisoformat(item['receipt_at']) -
                    datetime.fromisoformat(item['dispatch_at'])).total_seconds()) if item['receipt_at'] else None)
            value['request_activity'] = {'recent_attempts':timings,
                'critic_calls':critic_calls,
                'timing_basis':'R2 dispatch claim to raw capture; excludes shared queue, includes local transport overhead'}
        value['pending_user_requests'] = _pending_user_requests(conn)
        from ..execution.shared_capacity import account_blocks
        value['account_blocks'] = account_blocks(conn)
        return value


def stop_workspace(workspace, reason):
    """Request native control without altering scientific outcomes or liabilities."""
    path = Path(workspace).resolve() / 'research.db'
    if not path.exists():
        return []
    receipts = []
    with closing(sqlite3.connect(path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        runtime = RuntimeService(conn)
        if not has_table(conn, 'execution_state'):
            return receipts
        for execution in runtime.executions():
            if execution['status'] not in TERMINAL:
                # A stop already fences dispatch even while an HTTP receipt is
                # draining. Do not issue a new command with the old key and a
                # different revision/reason (operator stop and observer seal).
                if execution['desired_control'] != 'stop':
                    receipts.append(runtime.control(execution['execution_id'], 'stop',
                        expected_control_revision=execution['control_revision'],
                        idempotency_key='aiib-seal:'+execution['execution_id'], reason=reason))
                runtime.acknowledge(execution['execution_id'])
    return receipts


def drain_workers(service, observer, entries, poll_seconds):
    """An observer failure must never abandon an already dispatched request."""
    reported = set()
    try:
        while any(service.workers.active(e.get('policy_run_id')) for e in entries):
            try:
                observer.checkpoint(entries)
            except Exception as error:
                fingerprint = (getattr(error, 'code', type(error).__name__), str(error))
                if fingerprint not in reported:
                    reported.add(fingerprint)
                    # Even a broken observer sink cannot terminate the drain.
                    try:
                        observer.event('drain_observation_failed', code=fingerprint[0], message=fingerprint[1])
                    except Exception as sink_error:
                        print('AIIB drain observer failure:', fingerprint, 'event sink:', sink_error,
                              file=sys.stderr, flush=True)
            time.sleep(min(poll_seconds, 5))
    finally:
        service.close()


def export_cohort(root, output=None):
    root = Path(root).resolve()
    out = Path(output).resolve() if output else root / 'exports'
    out.mkdir(parents=True, exist_ok=True)
    launch = json.loads((root/'launch.json').read_text())
    entries = []
    for item in launch['cases']:
        identity = item['case_id']
        sealed = root/'outcomes'/f'{identity}.json'
        result = json.loads(sealed.read_text()) if sealed.exists() else {'case_id':identity,'status':'not_sealed'}
        workspace = result.get('workspace')
        if workspace and (Path(workspace)/'research.db').is_file():
            result['final_observation'] = observe(workspace)
            try:
                result['delivery'] = delivery.export(workspace, out/identity)
            except Exception as error:
                result['delivery_error'] = {'code':getattr(error,'code',type(error).__name__), 'message':str(error)}
        entries.append(result)
    summary = {'protocol':'aiib-cohort-export/v1', 'batch_id':launch['batch_id'],
        'planned_denominator':len(launch['cases']), 'cases':entries,
        'qualified_count':sum(bool(e.get('plan_reviewed_verified',e.get('goal_verified'))) for e in entries),
        'complete_plan_count':sum(bool(e.get('delivery_verified')) for e in entries),
        'external_evaluation':'not_run', 'experiment_execution':'not_authorized'}
    publish(out/('cohort-'+digest(summary)+'.json'), summary)
    return summary


def capacity_wait(entry, registry_path):
    """Only native shared-capacity waits may be automatically requeued."""
    if (entry.get('budget') or {}).get('unknown_hold_microusd'):
        return False
    with readonly_connection(registry_path) as conn:
        return bool(has_table(conn,'sc_tickets') and conn.execute(
            "SELECT 1 FROM sc_tickets WHERE execution_id=? AND phase='waiting' LIMIT 1",
            (entry.get('execution_id'),)).fetchone())


def common_provider_failure(value):
    return bool(value.get('account_blocks'))


def user_wait_pending(entry):
    """An answered question still waits until the native scheduler consumes it."""
    return bool(entry.get('pending_user_requests') or (
        entry.get('status') == 'waiting' and
        entry.get('wait_reason') in {'needs_user_decision', 'needs_resources'}))


class Observer:
    def __init__(self, root, batch_id):
        self.root, self.batch_id = Path(root), batch_id
        self.sealed, self.fingerprints = set(), {}
        self.last_snapshot = 0.0

    def event(self, kind, **values):
        record = {'at_utc':now(), 'kind':kind, **values}
        with (self.root/'events.jsonl').open('a') as f:
            f.write(json.dumps(record, ensure_ascii=False)+'\n')
            f.flush()
        print(json.dumps(record, ensure_ascii=False), flush=True)

    def seal(self, identity, workspace, *, native, service=None):
        if identity in self.sealed:
            return
        # The unmodified native result is frozen before issuing any stop control.
        evidence=self.root/'stop-evidence'/f'{identity}.json'
        if not evidence.exists():
            publish(evidence, {'case_id':identity,'native':native,'at_utc':now()})
        if service is not None:
            service.control(self.batch_id, identity, 'stop', idempotency_key='aiib-seal:'+identity+':'+str(native.get('execution_id')),
                            reason='Frozen cohort: seal this outcome; no manual recovery or rerun.')
        stop_workspace(workspace, 'Frozen AIIB cohort outcome sealed; no automatic or manual recovery.')
        state = observe(workspace)
        outcome = {'case_id':identity,'workspace':str(workspace), 'status':native.get('status','failed'),
                   'goal_verified':bool(native.get('goal_verified')), 'delivery_verified':bool(native.get('delivery_verified')),
                   'plan_reviewed_verified':bool(native.get('plan_reviewed_verified',native.get('goal_verified') if native.get('completion_target') != 'plan_delivered' else False)), 'native':native,
                   'sealed_at_utc':now(), 'observation':state, 'rerun_allowed':False}
        publish(self.root/'outcomes'/f'{identity}.json', outcome)
        self.sealed.add(identity)
        self.event('case_sealed', case_id=identity, status=outcome['status'],
                   goal_verified=outcome['goal_verified'], budget=state.get('budget'))

    def checkpoint(self, entries, *, force=False):
        observations = []
        for item in entries:
            state = observe(item['workspace'])
            identity = item.get('entry_id', item.get('case_id'))
            status=item.get('status')
            execution_id,policy_run_id=item.get('execution_id'),item.get('policy_run_id')
            if identity in self.sealed:
                outcome=json.loads((self.root/'outcomes'/f'{identity}.json').read_text())
                status=outcome['status']
                execution_id=outcome['native'].get('execution_id',execution_id)
                policy_run_id=outcome['native'].get('policy_run_id',policy_run_id)
            signature = digest(state)
            if self.fingerprints.get(identity) != signature:
                self.event('case_activity', case_id=identity, observation=state)
                self.fingerprints[identity] = signature
            observations.append({'case_id':identity, 'status':status, 'sealed':identity in self.sealed,
                                 'execution_id':execution_id, 'policy_run_id':policy_run_id,
                                 'admitted':item.get('admitted',False), 'worker_active':item.get('worker_active',False),
                                 'shared_waits':item.get('shared_waits', []), 'waiting_details':item.get('waiting_details', {}), **state})
        summary = {'at_utc':now(), 'batch_id':self.batch_id, 'cases':observations,
                   'sealed_case_ids':sorted(self.sealed), 'batch_restart_allowed':False,
                   'sealed_case_resume_allowed':False,
                   'pending_wait_continuation':'original_execution_only_after_native_authority'}
        replace_projection(self.root/'status.json', summary)
        if force or time.monotonic()-self.last_snapshot >= 300:
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            publish(self.root/'snapshots'/f'{stamp}.json', summary)
            self.last_snapshot = time.monotonic()
        lines = ['# AIIB 当前交接', '', '本批运行中不改源码、指导或预算；封存题禁止续跑。',
                 '未封存的用户问题保留等待；有效回答后由原生调度续接同一执行，不新建尝试或预算。',
                 '查看 status.json、events.jsonl 与 outcomes/；研究数据库是原始记录。', '',
                 '冻结源码、配置哈希与预算见 launch.json；各题 attempt.json 保留实际配置。', '',
                 '| case | status | sealed | execution | Policy run | spent + holds (USD) |', '|---|---|---|---|---|---|']
        for item in observations:
            b=item.get('budget') or {}
            cost=(b.get('settled_cost_microusd',0)+b.get('outstanding_hold_microusd',0))/1e6
            lines.append(f"| {item['case_id']} | {item.get('status')} | {item['sealed']} | {item.get('execution_id')} | {item.get('policy_run_id')} | {cost:.6f} |")
            for question in item.get('pending_user_requests', []):
                lines.extend(['', '待用户回答 '+question['request_id']+': '+question['question'],
                              '原因: '+question['reason'], '选项: '+json.dumps(question.get('options',[]), ensure_ascii=False)])
        (self.root/'HANDOFF.md').write_text('\n'.join(lines)+'\n')



def monitor_batch(service, observer, cases, *, fingerprint, stop, poll_seconds=5):
    """Drive an already registered batch using the same observer and scheduler."""
    batch_id = observer.batch_id
    while len(observer.sealed)<len(cases) and not stop.is_set():
        if source_fingerprint()!=fingerprint:
            raise FrameworkError('aiib_source_changed','Frozen source changed during batch')
        state=service.snapshot(batch_id)
        for item in state['entries']:
            if item['entry_id'] in observer.sealed:
                continue
            if item['status']=='running' and not service.workers.active(item['policy_run_id']):
                # A worker commits waiting/completed before leaving. Its
                # liveness cannot be combined with an older snapshot.
                item=next(e for e in service.snapshot(batch_id)['entries']
                          if e['entry_id']==item['entry_id'])
                if item['status']=='running' and not service.workers.active(item['policy_run_id']):
                    item={**item,'status':'worker_exited'}
            status=item['status']
            if status in {'queued','starting','running','draining'}:
                continue
            if item.get('shared_account_blocks'):
                continue  # Native scheduler pauses only entries using the affected account.
            if user_wait_pending(item):
                continue  # Native answer resumes this identity; no timeout or scientific default.
            if status == 'paused' or item.get('desired_control') == 'pause':
                continue  # An acknowledged pause is resumable, not a sealed outcome.
            if item.get('source_retry_waits'):
                continue  # The native bounded GET receipt controls the due time and next attempt.
            if status in {'waiting','paused'} and ((item.get('budget') or {}).get('unknown_hold_microusd') or item.get('wait_reason') == 'waiting_reconciliation'):
                continue
            if status=='waiting' and capacity_wait(item,service.path):
                continue
            observer.seal(item['entry_id'],item['workspace'],native=item,service=service)
        if len(observer.sealed)>=len(cases):
            break
        state=service.tick(batch_id)
        observer.checkpoint(state['entries'])
        stop.wait(poll_seconds)


def close_batch(service, observer, known, cases, *, failure=None, poll_seconds=5):
    """Fence, drain and export the original batch without rebuilding its inputs."""
    root, batch_id = observer.root, observer.batch_id
    if service is not None and service.path.is_file():
        entries = service.snapshot(batch_id)['entries']
        close_error = None
        try:
            # Fence every affected Topic before publishing any outcome.
            # A failure on the first observer must not leave peers running.
            for item in entries:
                if not (user_wait_pending(item) or item.get('shared_account_blocks')):
                    try:
                        stop_workspace(item['workspace'], 'AIIB batch closing; stop new dispatch and retain pending receipts.')
                    except Exception as error:
                        close_error = close_error or error
            for item in entries:
                try:
                    if user_wait_pending(item) or item.get('shared_account_blocks'):
                        observer.event('user_wait_preserved', case_id=item['entry_id'], questions=item['pending_user_requests'])
                        continue
                    if item['entry_id'] not in observer.sealed:
                        observer.seal(item['entry_id'],item['workspace'],native={**item,'status':'batch_stopped',
                                      'batch_error':failure},service=service)
                except Exception as error:
                    close_error = close_error or error
        finally:
            # Keep the original worker identities even if sealing or later
            # snapshot/export fails. Each worker records its own receipts.
            drain_workers(service, observer, entries, poll_seconds)
        if close_error is not None:
            raise close_error
    for item in known:
        if observe(item['workspace']).get('pending_user_requests') or (service and any(
                e['entry_id']==item['case_id'] and (user_wait_pending(e) or e.get('shared_account_blocks')) for e in service.snapshot(batch_id)['entries'])):
            continue
        if item['case_id'] not in observer.sealed:
            observer.seal(item['case_id'],item['workspace'],native={**item,'status':'batch_stopped','batch_error':failure})
    for case in cases:
        if any(k['case_id'] == case['case_id'] and (observe(k['workspace']).get('pending_user_requests') or (service and any(
                e['entry_id']==case['case_id'] and (user_wait_pending(e) or e.get('shared_account_blocks')) for e in service.snapshot(batch_id)['entries']))) for k in known):
            continue
        if case['case_id'] not in observer.sealed:
            observer.seal(case['case_id'],root/'cases'/case['case_id'],native={'status':'not_started','batch_error':failure})
    observer.checkpoint(known,force=True)
    summary=export_cohort(root)
    summary.update(batch_error=failure,finished_at_utc=now())
    publish(root/'closeout.json',summary)
    observer.event('batch_closed',planned_denominator=len(cases),qualified_count=summary['qualified_count'])
    return summary

def run_batch(batch_path, root, config, *, mode='live', total_budget_microusd=35_000_000,
              max_active=2, prior_consumed_microusd=0, overall_cap_microusd=100_000_000,
              stop_event=None, poll_seconds=5, worker_manager=None, bootstrap_options=None, max_admitted=None):
    batch_path, root = Path(batch_path).resolve(), Path(root).resolve()
    batch = load_batch(batch_path)
    if max_admitted is not None and (type(max_admitted) is not int or max_admitted < 1):
        raise FrameworkError('aiib_capacity_invalid', 'Topic admission capacity must be a positive integer')
    if mode not in {'fake','live'} or type(max_active) is not int or max_active < 1:
        raise FrameworkError('aiib_config_invalid', 'Use an explicit mode and positive Topic concurrency')
    allocation = case_budget(config)
    if (allocation*len(batch['entries']) > total_budget_microusd or prior_consumed_microusd < 0
            or prior_consumed_microusd+total_budget_microusd > overall_cap_microusd):
        raise FrameworkError('aiib_budget_invalid', 'Static case ceilings exceed the available authorization')
    if mode == 'live' and (worker_manager is not None or bootstrap_options):
        raise FrameworkError('aiib_fixture_forbidden', 'Live runs cannot inject workers or model clients')
    configs, cases = [], []
    for entry in batch['entries']:
        case = load_public_case(within(batch_path.parent, entry['case']))
        frozen = case_config(case, config, mode=mode)
        validate_research_preparation(frozen)
        if mode == 'live':
            verify_seed_identities(batch_path, entry, case, frozen)
            for key,value in frozen.items():
                if key.endswith(('model_config','model_configs')):
                    for profile in value if isinstance(value,list) else [value]:
                        if profile and not os.environ.get(profile.get('credential_env','')):
                            raise FrameworkError('aiib_credential_missing', 'Missing explicit environment for '+key)
        configs.append(frozen)
        cases.append({'case_id':case['case_id'], 'source_index':entry['source_index']})
    fingerprint = source_fingerprint()
    launch = {'protocol':'aiib-native-launch/v1', 'batch_id':batch['batch_id'], 'cases':cases,
        'batch_sha256':digest(batch), 'config_sha256':digest(config), 'source_fingerprint':fingerprint,
        'source_revision':config.get('source_revision'), 'total_budget_microusd':total_budget_microusd,
        'per_case_cap_microusd':allocation, 'max_active':max_active, 'max_admitted':max_admitted, 'prior_consumed_microusd':prior_consumed_microusd,
        'overall_cap_microusd':overall_cap_microusd, 'external_evaluation':False,
        'mode':mode, 'created_at_utc':now(), 'pid':os.getpid()}
    root.mkdir(parents=True,exist_ok=True)
    # Exclusive marker blocks a second coordinator, including after a crash.
    with (root/'launch.json').open('x') as stream:
        stream.write(json.dumps(launch,ensure_ascii=False,indent=2)+'\n')
    observer = Observer(root,batch['batch_id'])
    stop = stop_event or threading.Event()
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT,signal.SIGTERM):
            previous_handlers[sig]=signal.signal(sig,lambda *_:stop.set())
    known=[]
    for entry,case in zip(batch['entries'],cases):
        public=load_public_case(within(batch_path.parent,entry['case']))
        workspace=root/'cases'/case['case_id']/'topics'/slug(' '.join(public['topic'].split()))
        known.append({'case_id':case['case_id'],'workspace':str(workspace),'status':'not_started'})
    admitted, service = [], None
    failure = None
    try:
        for position,(entry, frozen, case) in enumerate(zip(batch['entries'],configs,cases)):
            if stop.is_set():
                break
            if source_fingerprint()!=fingerprint:
                raise FrameworkError('aiib_source_changed','Frozen source changed before startup')
            observer.event('bootstrap_started',case_id=case['case_id'])
            workspace = Path(known[position]['workspace'])
            known[position]['status']='bootstrapping'
            observer.checkpoint(known,force=True)
            try:
                with ThreadPoolExecutor(max_workers=1,thread_name_prefix='aiib-bootstrap') as pool:
                    future=pool.submit(bootstrap_case,batch_path,entry,root,frozen,mode=mode,bootstrap_options=bootstrap_options)
                    while True:
                        try:
                            result=future.result(timeout=max(0.1,poll_seconds))
                            break
                        except FutureTimeout:
                            observer.checkpoint(known)
                            if stop.is_set():stop_workspace(workspace,'User stopped the AIIB cohort during bootstrap.')
                workspace = Path(result['workspace'])
                known[position]={'case_id':case['case_id'],'workspace':str(workspace),'status':result['status']}
                if result['status']=='bootstrapped':
                    admitted.append({'entry_id':case['case_id'],'workspace':str(workspace),
                        'allocation_microusd':allocation,'config':result['config']})
                else:
                    observer.seal(case['case_id'],workspace,native=result)
            except Exception as error:
                marker=root/'cases'/case['case_id']/'attempt.json'
                if marker.exists():workspace=Path(json.loads(marker.read_text())['workspace'])
                result={'case_id':case['case_id'],'workspace':str(workspace),'status':'bootstrap_failed',
                        'error':{'code':getattr(error,'code',type(error).__name__),'message':str(error)}}
                known[position]=result
                observer.seal(case['case_id'],workspace,native=result)
            observer.checkpoint(known,force=True)
            if common_provider_failure(observe(workspace)):
                raise FrameworkError('aiib_common_provider_failure','Shared provider authentication or balance failed; remaining dispatch stopped')
        if admitted and not stop.is_set():
            capacity=(defaults_for_configs([e['config'] for e in admitted]) if mode=='live'
                      else {'accounts':[],'resources':[],'unresolved':[]})
            unresolved=[e for e in capacity['unresolved'] if e['code']!='compute_not_configured']
            if unresolved:
                raise FrameworkError('aiib_capacity_invalid',json.dumps(unresolved))
            manifest={'batch_id':batch['batch_id'],'authorized_total_microusd':total_budget_microusd,
                'max_active_topics':max_active,'entries':admitted,'accounts':capacity['accounts'],'resources':[]}
            if max_admitted is not None:
                manifest['max_admitted_topics'] = max_admitted
            publish(root/'native-batch.json',manifest)
            service=BatchService(root/'batch-registry.db',worker_manager=worker_manager)
            service.create(manifest,idempotency_key='aiib-create:'+batch['batch_id'])
            observer.event('batch_created',entries=len(admitted),max_active=max_active)
            monitor_batch(service, observer, cases, fingerprint=fingerprint, stop=stop, poll_seconds=poll_seconds)
    except Exception as error:
        failure={'code':getattr(error,'code',type(error).__name__),'message':str(error)}
        observer.event('batch_infrastructure_stop',error=failure)
    finally:
        try:
            summary=close_batch(service, observer, known, cases, failure=failure, poll_seconds=poll_seconds)
        finally:
            for sig,handler in previous_handlers.items():signal.signal(sig,handler)
    return summary
