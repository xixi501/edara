"""P24-X18 recovery semantics adapted to existing framework operations/attempts.

The operation remains the budget authority. Immutable per-attempt uncertain
reservations explain its retained hold; they are not another spending ledger.
"""
import base64
import hashlib
import json

from ..providers.recovery_policy import AUTOMATIC_POLICY, validate_policy, retryable
from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob, Quote
from .run_repository import dump

PREFIX = 'model-recovery:'
VERSION = 'edara.framework-model-recovery-adapter/v1'
NETWORK_CLASSES = {'ReadError':'ConnectionResetError', 'WriteError':'BrokenPipeError',
    'ReadTimeout':'TimeoutError', 'WriteTimeout':'TimeoutError', 'RemoteProtocolError':'RemoteDisconnected'}


def get(db, key):
    row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def put(db, key, value):
    old = get(db, key)
    if old is not None and old != value:
        raise FrameworkError('identity_conflict', 'Recovery evidence cannot be overwritten')
    db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', (key, dump(value)))


def uncertain_attempts(db, operation_id):
    prefix = PREFIX+'uncertain:'+operation_id+':'
    rows = [json.loads(r[0]) for r in db.execute('SELECT value FROM metadata WHERE key>=? AND key<? ORDER BY key', (prefix,prefix+'\uffff'))]
    if any(r['operation_id'] != operation_id for r in rows):
        raise FrameworkError('identity_conflict', 'Uncertain reservation belongs to another operation')
    return rows


def retained_hold(db, operation_id):
    return sum(r['reserved_microusd'] for r in unsettled_attempts(db,operation_id))


def unsettled_attempts(db, operation_id):
    return [r for r in uncertain_attempts(db,operation_id)
            if get(db,PREFIX+'settled:'+operation_id+':'+str(r['attempt'])) is None]


def binding(db, operation_id):
    return get(db,PREFIX+'operation:'+operation_id)


def enabled(repo, db):
    return get(db,PREFIX+'enabled:'+repo.run_id)


def allowed(task, row):
    return (row['kind'] in {'model','summary'} and task.role in {'policy','evidence','design','reviewer'}
            and task.work_kind not in {'external_evaluation','execute_experiment'})


def prove_unknown(repo, db, row, *, explicit=False, legacy_deadline=False):
    task = repo._task(db,row['task_id'])
    if legacy_deadline and (not explicit or row['diagnostic'] != (
            'Provider request deadline elapsed before a complete raw response was captured; no automatic resend')):
        raise FrameworkError('model_recovery_ineligible','Explicit legacy deadline diagnosis differs from the original failure')
    if (repo.workspace.identity['mode'] != 'live' or not allowed(task,row) or row['phase'] != 'outcome_unknown'
            or row['response_ref'] or row['cost'] is not None or row['slot_active']
            or db.execute('SELECT 1 FROM operation_raw_responses WHERE operation_id=?',(row['operation_id'],)).fetchone()
            or db.execute('SELECT 1 FROM operation_metering WHERE operation_id=?',(row['operation_id'],)).fetchone()):
        raise FrameworkError('model_recovery_ineligible','Expected a closed unresolved research-model transfer without a captured response')
    last = db.execute('SELECT number,phase,diagnostic FROM attempts WHERE operation_id=? ORDER BY number DESC LIMIT 1',(row['operation_id'],)).fetchone()
    if last is None or tuple(last) != (row['send_count'],'outcome_unknown',row['diagnostic']):
        raise FrameworkError('identity_conflict','Unknown attempt differs from the operation')
    evidence = get(db,PREFIX+'transfer:'+row['operation_id']+':'+str(row['send_count']))
    if evidence:
        value = evidence['classification']
        if not retryable(value):
            raise FrameworkError('model_recovery_ineligible','P24-X18 transfer classification excludes this failure')
    elif explicit and legacy_deadline and row['diagnostic'] == (
            'Provider request deadline elapsed before a complete raw response was captured; no automatic resend'):
        # The authenticated old sender returned from wait_for only after its
        # cancellation/transport cleanup. Maintenance additionally holds the
        # owner lock and requires a released slot. No captured bytes are claimed.
        value = {'status':'unknown','phase':'unknown','model_request_write_started':True,
                 'partial_response_base64':None,'received_bytes':0,'capture_available':False,
                 'diagnosis':'explicit_closed_legacy_deadline'}
    elif explicit and (str(row['diagnostic']).startswith('Model response unavailable after dispatch: ')
            and str(row['diagnostic']).split(': ')[-1] in NETWORK_CLASSES):
        # Legacy manual unknown recovery, not a claim that zero bytes arrived.
        value = {'status':'unknown','phase':'unknown','model_request_write_started':True,
                 'partial_response_base64':None,'received_bytes':0,'capture_available':False}
        if not retryable(value):
            raise FrameworkError('model_recovery_ineligible','Legacy unknown is not eligible')
    else:
        raise FrameworkError('model_recovery_ineligible','Missing eligible closed-transfer evidence; explicit legacy diagnosis required')
    request = repo.blobs.get(ScopedBlob.model_validate_json(row['request_ref']))
    if request.get('task') != task.model_dump(mode='json'):
        raise FrameworkError('identity_conflict','Unknown request has different task authority')
    if legacy_deadline:
        from langchain_core.messages import messages_from_dict
        from ..domain.live import PreparedModelCall
        from ..providers.live import verify_prepared_call, request_timeout
        from .live_binding import config_for, select_profile
        config = config_for(repo, db)
        if config is None:
            raise FrameworkError('model_recovery_ineligible','Deadline recovery requires its frozen configuration')
        purpose, profile = select_profile(config, task, request.get('model_identity'))
        prepared = PreparedModelCall.model_validate(request['prepared_call'])
        if ((purpose == 'summary') != (row['kind'] == 'summary')
                or prepared.quote != Quote.model_validate_json(row['quote'])
                or prepared.account_id != row['account_id']):
            raise FrameworkError('identity_conflict','Deadline request differs from its operation authority')
        verify_prepared_call(profile, prepared, messages=messages_from_dict(request.get('messages', [])),
                             tools=request.get('tools', []), parameters=request.get('capacity_parameters'))
        request_timeout(profile, prepared)
    if db.execute('SELECT 1 FROM commits WHERE run_id=? AND task_id=?',(repo.run_id,task.task_id)).fetchone() or repo.is_cancelled(task.task_id):
        raise FrameworkError('model_recovery_ineligible','Completed/cancelled scientific work cannot be recovered')
    return {'operation_id':row['operation_id'],'task_id':row['task_id'],'request_ref':row['request_ref'],
            'request_fingerprint':request['prepared_call']['request_fingerprint'],'send_count':row['send_count'],
            'hold':row['hold'],'diagnostic':row['diagnostic'],'classification':value}


def archive_unknown(repo, db, row):
    key=PREFIX+'uncertain:'+row['operation_id']+':'+str(row['send_count'])
    old=get(db,key)
    if old is not None:
        return old
    amount=row['hold']-retained_hold(db,row['operation_id'])
    if amount < 0:
        raise FrameworkError('invalid_accounting','Unknown reservation is less than earlier uncertain attempts')
    value={'operation_id':row['operation_id'],'attempt':row['send_count'],'phase':'outcome_unknown',
           'status':'billing_uncertain','reserved_microusd':amount,'cost_microusd':None,
           'request_ref':row['request_ref'],'diagnostic':row['diagnostic'],'recorded_at':float(repo.workspace.clock())}
    put(db,key,value)
    return value


def authorize(repo, db, row, receipt):
    policy=dict(AUTOMATIC_POLICY);validate_policy(policy)
    original=archive_unknown(repo,db,row)
    value={'version':VERSION,'operation_id':row['operation_id'],'task_id':row['task_id'],
           'request_ref':row['request_ref'],'base_attempt':row['send_count'],'policy':policy,'receipt':receipt,
           'diagnosed_at':original['recorded_at']}
    put(db,PREFIX+'operation:'+row['operation_id'],value)
    return value


def recovery(repo, db, row):
    grant=binding(db,row['operation_id'])
    if grant is None or row['phase'] != 'outcome_unknown' or row['response_ref']:
        return None
    if grant['request_ref'] != row['request_ref'] or grant['task_id'] != row['task_id']:
        raise FrameworkError('identity_conflict','Recovery request binding changed')
    validate_policy(grant['policy'])
    history=uncertain_attempts(db,row['operation_id']);current=next((r for r in history if r['attempt']==row['send_count']),None)
    if current is None or sum(r['reserved_microusd'] for r in history)!=row['hold']:
        raise FrameworkError('invalid_accounting','Current unknown reservation has no exact attempt proof')
    delays=grant['policy']['retry_delays_seconds'];index=len(history)
    evidence=get(db,PREFIX+'transfer:'+row['operation_id']+':'+str(row['send_count']))
    eligible=(row['send_count']==grant['base_attempt'] or evidence is not None and retryable(evidence['classification']))
    return {'code':'model_transfer_recovery','operation_id':row['operation_id'],'replacement_index':index,'exhausted':not eligible or index>len(delays),
            'retry_at':current['recorded_at']+delays[index-1] if eligible and index<=len(delays) else None}


def pending_operation(repo, db, task, operation_id):
    for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND phase IN ('outcome_unknown','dispatching','received_unsettled') AND response_ref IS NULL",(repo.run_id,task.task_id)):
        if binding(db,row['operation_id']) and row['operation_id']!=operation_id:
            raise FrameworkError('model_recovery_binding','Resume the exact pending operation, not a different model or summary request')


def record_transfer(repo, operation_id, evidence):
    with repo.workspace.transaction() as db:
        row=repo._operation(db,operation_id)
        if row['phase']!='dispatching' or row['response_ref']:
            raise FrameworkError('identity_conflict','Transfer evidence must belong to the active dispatch')
        request=repo.blobs.get(ScopedBlob.model_validate_json(row['request_ref']))
        if evidence.get('request_fingerprint')!=request['prepared_call']['request_fingerprint']:
            raise FrameworkError('identity_conflict','Transfer evidence differs from original request')
        raw=base64.b64decode(evidence['partial_response_base64'],validate=True)
        if len(raw)!=evidence['received_bytes'] or hashlib.sha256(raw).hexdigest()!=evidence['received_sha256']:
            raise FrameworkError('identity_conflict','Partial transfer evidence changed')
        error_class=NETWORK_CLASSES.get(evidence['error_type'],evidence['error_type'])
        classification={'status':'interrupted','phase':evidence['phase'],'model_request_write_started':True,
                        'http_status':evidence['http_status'],'errors':[{'type':error_class}],
                        'received_bytes':len(raw)}
        if 'transport_closed' in evidence:
            classification['transport_closed'] = evidence['transport_closed']
        put(db,PREFIX+'transfer:'+operation_id+':'+str(row['send_count']),
            {'attempt':row['send_count'],'request_ref':row['request_ref'],
             'evidence_ref':repo.blobs.put(evidence).model_dump(mode='json'),'classification':classification})


def on_unknown(repo, db, row):
    grant=binding(db,row['operation_id'])
    if grant:
        archive_unknown(repo,db,row)
    elif enabled(repo,db):
        try:
            # A closed sender error returns its slot, but never its money hold.
            candidate=dict(row);candidate['slot_active']=0
            prove_unknown(repo,db,candidate)
        except FrameworkError as error:
            if error.code=='model_recovery_ineligible':return
            raise
        from .capacity import budget_snapshot
        try:
            budget=budget_snapshot(repo,db,repo._task(db,row['task_id']),row['operation_id'],purpose='recovery-preview')
        except FrameworkError as error:
            if error.code not in {'budget_blocked','resource_limit','invalid_budget'}:
                raise
            put(db,PREFIX+'blocked:'+row['operation_id']+':'+str(row['send_count']),{'code':error.code,'reason':str(error)})
            return  # Preserve the actual unknown transition even when recovery cannot be funded.
        if budget['available_microusd'] < Quote.model_validate_json(row['quote']).cost_bound_microusd or budget['task_calls_remaining']==0:
            put(db,PREFIX+'blocked:'+row['operation_id']+':'+str(row['send_count']),{'code':'resource_limit','reason':'Existing budget cannot cover retained unknown plus a replacement'})
            return
        grant=authorize(repo,db,row,enabled(repo,db)['receipt'])
    if grant:
        db.execute('UPDATE operations SET slot_active=0 WHERE operation_id=?',(row['operation_id'],))


def record_settlement(db, row, metering):
    if binding(db,row['operation_id']):
        put(db,PREFIX+'settled:'+row['operation_id']+':'+str(row['send_count']),
            {'operation_id':row['operation_id'],'attempt':row['send_count'],'status':'completed',
             'cost_microusd':metering.cost_microusd,'metering':metering.model_dump(mode='json')})


def wait_for_task(repo, task_id):
    from ..domain.workspace import AdmissionWait
    with repo.workspace.connection() as db:
        for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND phase='outcome_unknown' ORDER BY rowid DESC",(repo.run_id,task_id)):
            fact=recovery(repo,db,row)
            if fact and not fact['exhausted']:
                wait=AdmissionWait('Persisted P24-X18 same-operation recovery',fact['retry_at'])
                wait.connection_recovery=fact
                return wait
    return None
