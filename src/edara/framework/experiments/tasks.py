"""Stable preparation identity; callers reference work, never reparent it."""
from __future__ import annotations
import json
import hashlib
from ..domain.contracts import FrameworkError
from ..execution.context import require_job, current_context
from ..execution.service import RuntimeService
from . import store

PROTOCOL = 'preparation-task/v2'

def identity(execution_id, plan_id):
    return 'preparation-' + store.digest([execution_id, plan_id])

def get(conn, execution_id, plan_id):
    if not store.has_table(conn, 'jobs'):
        return None
    job = store.row(conn, 'SELECT * FROM jobs WHERE job_id=?', (identity(execution_id, plan_id),))
    if not job: return None
    result = json.loads(job.get('result') or '{}')
    return {**job, 'task_state':result.get('task_state', 'legacy'), 'wait_reason':result.get('wait_reason'),
            'outcome':result.get('outcome'), 'plan_version_id':plan_id}

def ensure(conn, request):
    context = require_job(conn, request['job_id'])
    key = identity(context['execution_id'], request['plan_version_id'])
    with store.transaction(conn):
        old = store.row(conn, 'SELECT * FROM jobs WHERE job_id=?', (key,))
        if not old:
            conn.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)',
                (key,'experiment','experiment_preparation','experiment','running',store.canonical({
                    'protocol':PROTOCOL,'plan_version_id':request['plan_version_id'],
                    'scientific_inputs':{'version_ids':[request['plan_version_id']], 'mandate_version':request.get('mandate_version')},
                    'origin_job_id':request['job_id'],'parent_job_id':context['execution_id']}),store.now()))
            RuntimeService(conn).bind_job(key,context['execution_id'])
        elif old['execution_id'] != context['execution_id']:
            raise FrameworkError('execution_job_conflict','Preparation belongs to another execution')
        # Existing ownership and action_scope are immutable, including legacy chains.
        command = {'task_id':key,'requested_by_job':request['job_id']}
        rt=RuntimeService(conn);receipt_key='preparation-reference:'+store.digest(command)
        if rt._command(receipt_key,command) is None:
            rt._receipt(receipt_key,command,'preparation_reference',context['execution_id'],command)
    return key

def transition(conn, task_id, state, *, reason=None, outcome=None):
    require_job(conn,task_id,publish=True)
    value={'task_state':state,'wait_reason':reason,'outcome':outcome}
    with store.transaction(conn):
        old=store.row(conn,'SELECT status,result,error FROM jobs WHERE job_id=?',(task_id,))
        if old['result']==store.canonical(value): return value
        RuntimeService(conn)._event('preparation_transition',task_id,{'previous':old,'current':value})
        status={'running':'running','waiting':'waiting','completed':'done'}[state]
        conn.execute('UPDATE jobs SET status=?,result=? WHERE job_id=?',(status,store.canonical(value),task_id))
    return value

def active_view(conn):
    # Historical research-only stores have no R2-owned preparation jobs.
    if not store.has_table(conn, 'execution_state') or 'execution_id' not in {r['name'] for r in store.rows(conn, 'PRAGMA table_info(jobs)')}:
        return []
    context=current_context(conn) or {}
    result=[]
    where=' AND execution_id=?' if context.get('execution_id') else ''
    has_ckpts = store.has_table(conn, 'research_tree_checkpoints')
    ckpt_cols = {r['name'] for r in store.rows(conn, 'PRAGMA table_info(research_tree_checkpoints)')} if has_ckpts else set()
    has_research = store.has_table(conn, 'research_versions') and store.has_table(conn, 'research_heads')
    for job in store.rows(conn,"SELECT job_id,execution_id,payload,result,status FROM jobs WHERE kind='experiment_preparation'"+where, (context['execution_id'],) if where else ()):
        payload=json.loads(job['payload']);value=json.loads(job['result'] or '{}')
        root=store.row(conn,"SELECT j.status,j.error,json_extract(j.result,'$.error') boundary_error,e.desired_control FROM jobs j JOIN execution_state e ON e.execution_id=j.job_id WHERE j.job_id=?",(job['execution_id'],))
        state=value.get('task_state','waiting' if job['status'] in {'waiting','blocked'} else job['status'])
        effective=root['status'] if root and root['status'] in {'paused','stopped','failed','draining'} else state
        if root and root['status']=='waiting' and state not in {'completed','done'}:effective='waiting'
        plan_ver=payload['plan_version_id']
        head=store.row(conn,'SELECT h.version_id FROM research_versions v JOIN research_heads h ON h.artifact_id=v.artifact_id WHERE v.version_id=?',(plan_ver,)) if has_research else None
        if head and head['version_id']!=plan_ver:effective='superseded'
        if effective != 'superseded':
            resolutions = store.values(conn, 'design_resolutions', plan_version_id=plan_ver)
            if any(
                r.get('disposition') == 'superseded_by_upstream'
                and r.get('execution_id') in {None, job['execution_id']}
                and r.get('task_id') in {None, job['job_id']}
                for r in resolutions
            ):
                effective = 'superseded'
        if effective != 'superseded' and has_ckpts and {'version_id', 'stage_status', 'branch_id'} <= ckpt_cols:
            if 'execution_id' in ckpt_cols:
                inv = store.row(
                    conn,
                    "SELECT 1 FROM research_tree_checkpoints c "
                    "WHERE c.stage_status='invalidated' AND c.execution_id=? "
                    "AND (c.version_id=? OR c.branch_id IN ("
                    "  SELECT branch_id FROM research_tree_checkpoints WHERE version_id=? AND execution_id=?"
                    ")) LIMIT 1",
                    (job['execution_id'], plan_ver, plan_ver, job['execution_id']),
                )
            else:
                inv = store.row(
                    conn,
                    "SELECT 1 FROM research_tree_checkpoints WHERE version_id=? AND stage_status='invalidated' LIMIT 1",
                    (plan_ver,),
                )
            if inv:
                effective = 'superseded'
        result.append({'task_id':job['job_id'],'plan_version_id':plan_ver,
            'state':state,'effective_state':effective,'execution_id':job['execution_id'],
            'wait_reason':value.get('wait_reason') or ('technical' if root and root['status'] in {'paused','failed','waiting'} and (root['error'] or root['boundary_error']) else None),'outcome':value.get('outcome')})
    return result


def resolve_superseded_design(
    conn,
    execution_id,
    plan_version_id,
    *,
    upstream_trigger_id,
    job_id=None,
    owner_token=None,
    control_revision=None,
):
    """Record superseded_by_upstream design resolution and supersede obsolete preparation work."""
    task = get(conn, execution_id, plan_version_id)
    target_job = (task['job_id'] if task else None) or (job_id if job_id and job_id != execution_id else None)
    record_job_id = job_id or (task['job_id'] if task else execution_id)
    outcome = (task or {}).get('outcome') or {}
    source_job_id = outcome.get('source_job_id')
    if not source_job_id:
        for step in reversed(store.values(conn, 'preparation_steps', plan_version_id=plan_version_id)):
            step_outcome = step.get('outcome') or {}
            if step_outcome.get('status') == 'needs_design' and step_outcome.get('source_job_id'):
                source_job_id = step_outcome['source_job_id']
                break
    context = current_context(conn) or {}
    token = owner_token or (context.get('owner_token') if context.get('execution_id') == execution_id else None)
    revision = control_revision if control_revision is not None else (
        context.get('control_revision') if context.get('execution_id') == execution_id else None
    )
    if revision is None and token is not None and store.has_table(conn, 'execution_state'):
        state = store.row(conn, 'SELECT control_revision FROM execution_state WHERE execution_id=?', (execution_id,))
        revision = state['control_revision'] if state else None
    rt = RuntimeService(conn)
    supersession = None
    with store.transaction(conn):
        if not store.has_table(conn, 'experiment_design_resolutions'):
            store.initialize(conn)
        if target_job and token is not None and revision is not None:
            supersession = rt.supersede_scientific_work(
                target_job,
                token,
                revision,
                reason=f'superseded_by_upstream:{upstream_trigger_id}',
            )
        payload = {
            'disposition': 'superseded_by_upstream',
            'plan_version_id': plan_version_id,
            'version_id': plan_version_id,
            'execution_id': execution_id,
            'upstream_trigger_id': upstream_trigger_id,
            **({'task_id': task['job_id']} if task else {}),
            **({'source_job_id': source_job_id} if source_job_id else {}),
        }
        resolution = store.put(conn, 'design_resolutions', plan_version_id, record_job_id, payload)
        rt._event(
            'preparation_superseded_by_upstream',
            record_job_id,
            {
                'execution_id': execution_id,
                'plan_version_id': plan_version_id,
                'upstream_trigger_id': upstream_trigger_id,
                'resolution_id': resolution['id'],
            },
        )
    return {**resolution, **({'supersession': supersession} if supersession is not None else {})}


def candidate_outputs(conn, task_id):
    """Verify old drafts without claiming their scientific analysis was accepted."""
    if (not store.has_table(conn, 'execution_operations')
            or not store.has_table(conn, 'execution_attempts')
            or not store.has_table(conn, 'jobs')):
        return []
    from ..execution.operations import OperationService
    from ..execution.output_contract import OutputContract
    from ..execution.output import _decode_proof
    found=store.rows(conn,'WITH RECURSIVE branch(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) '
        'SELECT o.operation_id FROM execution_operations o JOIN branch b ON b.job_id=o.job_id ORDER BY o.rowid',(task_id,))
    result=[]
    for entry in found:
        op=OperationService(conn).get(entry['operation_id'])
        if not op['raw']:continue
        packet=json.loads(op['request'].get('user','{}'))
        if packet.get('protocol')!='experiment-preparation/v1' or packet.get('task_runtime')==PROTOCOL:continue
        if op['billing_status']!='settled':raise FrameworkError('outcome_unknown','Settle the original draft before recovery')
        try:
            proof=OperationService(conn).saved_result(op['operation_id'])
            syntax=None
        except FrameworkError as error:
            if error.code!='operation_not_processed':raise
            proof=OperationService(conn).preview_json_recovery(op['operation_id']);syntax=proof['json_recovery']['syntax']
        contract_error=None
        try:
            value=_decode_proof(proof,OutputContract.model_validate(op['request']['output_contract']),op['request'])['payload']
        except FrameworkError as error:
            # Recovering a draft is not accepting or executing the old action.
            # Keep every unaccepted envelope field and its diagnostic alongside
            # the original raw; only the typed inner draft can be copied.
            value=proof['result'];contract_error={'code':error.code,'message':str(error)}
        bundle=value.get('implementation') or {}
        if value.get('action')!='submit_implementation' or not bundle.get('analysis_definition'):continue
        from .models import ImplementationBundle
        ImplementationBundle.model_validate(bundle)
        result.append({'operation_id':op['operation_id'],'job_id':op['job_id'],'raw_hash':op['raw']['raw_hash'],
            'request_hash':op['request_hash'],'syntax':syntax,'packet_plan_version':packet['plan_version_id'],
            'implementation':bundle,'reason':value['reason'],'contract_error':contract_error,
            'unaccepted_envelope':{k:v for k,v in value.items() if k!='implementation'}})
    return result


def recover_candidates(service, task_id, request):
    from ..execution.context import job_scope
    from ..execution.operations import OperationService
    from .drafts import DraftService
    conn=service.conn
    existing=[r for r in store.values(conn,'preparation_steps',task_id=task_id) if r.get('action')=='recover_saved_drafts']
    if existing:return None
    candidates=candidate_outputs(conn,task_id)
    if not candidates:return None
    proposals=[]
    for candidate in candidates:
        if candidate['packet_plan_version']!=request['plan_version_id']:
            raise FrameworkError('runtime_inputs_changed','Original draft belongs to another Plan')
        with job_scope(conn,candidate['job_id'],reference_existing=True):
            if candidate['syntax']:
                OperationService(conn).recover_json(candidate['operation_id'],job_id=candidate['job_id'])
            drafts=DraftService(service,task_id,request['plan_version_id'],candidate['operation_id'])
            for path,text in candidate['implementation']['files'].items():
                drafts.put(candidate['job_id'],path,text,None)
            manifest=drafts.list()
        proposals.append({'operation_id':candidate['operation_id'],'manifest_id':manifest['id'],
                          'analysis_definition':candidate['implementation']['analysis_definition'],
                          'implementation_metadata':{k:v for k,v in candidate['implementation'].items() if k not in {'files','analysis_definition'}},
                          'contract_error':candidate['contract_error'],'unaccepted_envelope':candidate['unaccepted_envelope'],
                          'original_reason':candidate['reason'],'accepted':False})
    outcome={'status':'needs_design','task_id':task_id,'plan_version_id':request['plan_version_id'],
        'source_job_id':request['job_id'],'reason':'Saved implementation outputs propose analysis changes; scientific acceptance remains pending',
        'design_task':{'question':'Review the saved analysis proposals; retain the exact Plan or author a reviewed revision',
                       'required_outputs':['A new reviewed Plan, or unchanged Plan to correct the implementation']},
        'proposed_analysis':proposals,'scientific_acceptance':False}
    with store.transaction(conn):
        require_job(conn,request['job_id'],publish=True)
        store.put(conn,'preparation_steps',request['plan_version_id'],request['job_id'],
            {'task_id':task_id,'action':'recover_saved_drafts','outcome':outcome,'decision':None})
    transition(conn,task_id,'waiting',reason='design',outcome=outcome)
    return outcome


def resume_resolved_design(conn, execution_id):
    """Resume the original delegation after a Designer retained the same Plan."""
    if (not store.has_table(conn, 'experiment_design_resolutions')
            or not store.has_table(conn, 'policy_steps')
            or not store.has_table(conn, 'policy_runs')
            or not store.has_table(conn, 'jobs')):
        return
    for resolution in store.values(conn,'design_resolutions'):
        if resolution['disposition']!='keep_plan':continue
        task=store.row(conn,'SELECT * FROM jobs WHERE job_id=?',(resolution['task_id'],))
        if not task or task['execution_id']!=execution_id:continue
        value=json.loads(task['result'] or '{}')
        if value.get('wait_reason')!='design':continue
        step=store.row(conn,"SELECT s.* FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id WHERE r.execution_id=? "
            "AND s.action='implement_experiment' AND s.status IN ('done','done_recovered') AND json_extract(s.result_json,'$.task_id')=? ORDER BY s.step LIMIT 1",
            (execution_id,task['job_id']))
        if step:
            require_job(conn,step['action_job_id'],publish=True)
            with store.transaction(conn):
                new_id='pstep-'+store.digest([task['job_id'],resolution['id'],'resume'])[:16]
                if store.row(conn,'SELECT 1 FROM policy_steps WHERE step_id=?',(new_id,)):continue
                value=dict(step)
                value.update(step_id=new_id,step=conn.execute('SELECT COALESCE(MAX(step),-1)+1 FROM policy_steps WHERE policy_run_id=?',(step['policy_run_id'],)).fetchone()[0],
                    idempotency_key='preparation-resume:'+resolution['id'],status='resource_waiting',decision_job_id=None,audit_job_id=None,
                    result_json=None,error=None,cost_microusd=0,created_at=store.now(),
                    intent_json=store.canonical({'kind':'preparation_resume','source_step_id':step['step_id'],'resolution_id':resolution['id'],'task_id':task['job_id']}))
                conn.execute('INSERT INTO policy_steps('+','.join(value)+') VALUES('+','.join('?' for _ in value)+')',tuple(value.values()))
                RuntimeService(conn)._event('preparation_design_retained',task['job_id'],{'source_step':step['step_id'],'resolution':resolution['id'],'continuation_step':new_id})
                conn.execute("UPDATE jobs SET status='blocked' WHERE job_id=?",(step['action_job_id'],))


def verified_design_resume(conn, step, decision):
    """Legacy policy_steps preparation resume is retired."""
    return False


def recovery_preview(conn, execution_id):
    raise FrameworkError('technical_recovery_state', 'Legacy policy recovery modules are retired')
