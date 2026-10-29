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
    for job in store.rows(conn,"SELECT job_id,execution_id,payload,result,status FROM jobs WHERE kind='experiment_preparation'"+where, (context['execution_id'],) if where else ()):
        payload=json.loads(job['payload']);value=json.loads(job['result'] or '{}')
        root=store.row(conn,"SELECT j.status,j.error,json_extract(j.result,'$.error') boundary_error,e.desired_control FROM jobs j JOIN execution_state e ON e.execution_id=j.job_id WHERE j.job_id=?",(job['execution_id'],))
        state=value.get('task_state','waiting' if job['status'] in {'waiting','blocked'} else job['status'])
        effective=root['status'] if root and root['status'] in {'paused','stopped','failed','draining'} else state
        if root and root['status']=='waiting' and state not in {'completed','done'}:effective='waiting'
        head=store.row(conn,'SELECT h.version_id FROM research_versions v JOIN research_heads h ON h.artifact_id=v.artifact_id WHERE v.version_id=?',(payload['plan_version_id'],))
        if head and head['version_id']!=payload['plan_version_id']:effective='superseded'
        result.append({'task_id':job['job_id'],'plan_version_id':payload['plan_version_id'],
            'state':state,'effective_state':effective,'execution_id':job['execution_id'],
            'wait_reason':value.get('wait_reason') or ('technical' if root and root['status'] in {'paused','failed','waiting'} and (root['error'] or root['boundary_error']) else None),'outcome':value.get('outcome')})
    return result


def candidate_outputs(conn, task_id):
    """Verify old drafts without claiming their scientific analysis was accepted."""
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
    if not store.has_table(conn,'experiment_design_resolutions'):return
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
    """A continuation references its original program route and Designer receipt."""
    intent=json.loads(step.get('intent_json') or '{}')
    if intent.get('kind')!='preparation_resume': return False
    source=store.row(conn,'SELECT * FROM policy_steps WHERE step_id=?',(intent.get('source_step_id'),))
    if not source:raise FrameworkError('stale_decision','Original preparation step is missing')
    from ..policy.author_review import verified_preparation_route
    if not verified_preparation_route(conn,source,decision):
        return False  # Historical paid selections retain their original compiler path.
    resolution=store.get(conn,intent.get('resolution_id'))
    task=store.row(conn,'SELECT * FROM jobs WHERE job_id=?',(intent.get('task_id'),))
    run=store.row(conn,'SELECT execution_id FROM policy_runs WHERE policy_run_id=?',(step['policy_run_id'],))
    prior=json.loads(source['result_json'] or '{}')
    valid=(source['policy_run_id']==step['policy_run_id'] and source['action']=='implement_experiment'
        and source['status'] in {'done','done_recovered'} and source.get('action_job_id')==step.get('action_job_id')
        and json.loads(source['decision_json'])==decision and not step.get('decision_job_id') and not step.get('audit_job_id')
        and resolution and resolution.get('fact_kind')=='design_resolutions' and resolution.get('disposition')=='keep_plan'
        and resolution.get('task_id')==intent.get('task_id') and resolution.get('version_id')==decision.get('target_version')
        and resolution.get('plan_version_id')==decision.get('target_version')
        and prior.get('task_id')==intent.get('task_id') and prior.get('source_job_id')==resolution.get('source_job_id')
        and task and run and task.get('execution_id')==run.get('execution_id')
        and json.loads(task['payload']).get('plan_version_id')==decision.get('target_version')
        and step['step_id']=='pstep-'+store.digest([task['job_id'],resolution['id'],'resume'])[:16]
        and step.get('idempotency_key')=='preparation-resume:'+resolution['id'])
    if valid:
        author=store.row(conn,'SELECT kind,status,result FROM jobs WHERE job_id=?',(resolution['job_id'],))
        result=json.loads((author or {}).get('result') or '{}')
        valid=(author and author['kind']=='policy_author_experiment_plan' and author['status']=='done'
            and result.get('version_id')==decision['target_version']
            and result.get('design_resolution')==resolution.get('result',{}).get('design_resolution')
            and result.get('design_resolution',{}).get('keep_plan') is True)
    if not valid:raise FrameworkError('stale_decision','Preparation continuation differs from its exact retained-Plan resolution')
    return True


def recovery_preview(conn, execution_id):
    from ..research.service import ResearchService
    from ..execution.correction import consumed_output_receipt
    from .bindings import effective_config
    from ..policy.offers import offer_to_decision
    from ..policy.research_observation import snapshot, scientific_binding
    from .responsibility import preparation_authorized
    rt=RuntimeService(conn);e=rt.get_execution(execution_id);rt.assert_quiescent()
    if (current_context(conn) or e['status'] not in {'paused','waiting'} or e['desired_control']=='stop'
            or not preparation_authorized(conn,e['config'])):
        raise FrameworkError('technical_recovery_state','Only an inactive preparation task may be attached')
    steps=store.rows(conn,"SELECT s.* FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id WHERE r.execution_id=? AND s.action='implement_experiment' AND s.status NOT IN ('done','done_recovered','stale') ORDER BY s.step",(execution_id,))
    if not steps or len({s['target'] for s in steps})!=1:raise FrameworkError('technical_recovery_scope','One exact pending Plan task is required')
    task=get(conn,execution_id,steps[0]['target'])
    if not task:raise FrameworkError('technical_recovery_binding','Original preparation task is missing')
    candidates=candidate_outputs(conn,task['job_id'])
    if not candidates:raise FrameworkError('technical_recovery_binding','No interpretable saved drafts are available')
    research=ResearchService(conn);plan=research.get_version(steps[0]['target'])
    if research._version_issues(plan) or research.eligibility(plan['version_id'])['qualification']!='eligible':
        raise FrameworkError('runtime_inputs_changed','The original Plan is no longer eligible')
    decisions=[]
    for s in steps:
        selection=json.loads(s['selection_json']);decision=json.loads(s['decision_json'])
        if offer_to_decision(json.loads(s['offer_json']),selection).model_dump(mode='json')!=decision:raise FrameworkError('technical_recovery_decision','Original decision changed')
        calls=store.rows(conn,'SELECT operation_id FROM execution_operations WHERE execution_id=? AND job_id=?',(execution_id,s['decision_job_id']))
        if len(calls)!=1 or consumed_output_receipt(conn,calls[0]['operation_id'],job_id=s['decision_job_id'])['result']!=selection:raise FrameworkError('technical_recovery_decision','Original Policy receipt is missing')
        decisions.append({'step_id':s['step_id'],'operation_id':calls[0]['operation_id'],'decision_sha256':store.digest(decision)})
    budgets={'topic':rt.budget(),'execution':e['budget']}
    if any(b['outstanding_hold_microusd'] or b['blocked'] or b['available_microusd']<=0 for b in budgets.values()):raise FrameworkError('technical_recovery_liability','Resolve original liabilities first')
    current=snapshot(conn,protocol=e['config']['policy_protocol']);original=json.loads(steps[0]['observation_json'])
    if scientific_binding(original)!=scientific_binding(current):raise FrameworkError('runtime_inputs_changed','Scientific bindings changed')
    jobs=store.rows(conn,'SELECT job_id,status,error,result,finished_at,payload FROM jobs WHERE execution_id=? AND status<>?',(execution_id,'done'))
    value={'protocol':PROTOCOL,'execution_id':execution_id,'policy_run_id':steps[0]['policy_run_id'],'step_id':steps[0]['step_id'],
        'task_id':task['job_id'],'control_revision':e['control_revision'],'config_sha256':e['config_sha256'],
        'effective_config_sha256':store.digest(effective_config(conn,execution_id=execution_id)),
        'decision_sha256':decisions[0]['decision_sha256'],'scientific_binding_sha256':store.digest(scientific_binding(current)),
        'action_inputs':{j['job_id']:store.digest(json.loads(j['payload'])) for j in jobs},'budgets':budgets,
        'prior_failure':{'root_job':{k:e.get(k) for k in ['status','error','result']},
            'step':{k:steps[0][k] for k in ['step_id','status','error','result_json']},
            'jobs':[{k:j[k] for k in ['job_id','status','error','result','finished_at']} for j in jobs if j['job_id']!=execution_id]},
        'original_decisions':decisions,'candidates':[{k:v for k,v in c.items() if k!='implementation'}|{
             'file_hashes':{p:hashlib.sha256(text.encode('utf8')).hexdigest() for p,text in c['implementation']['files'].items()},
             'proposed_analysis':c['implementation']['analysis_definition'],'accepted':False} for c in candidates],
        'next_action':'recover_separate_drafts_then_designer','worker_started':False,'applied_state':'paused'}
    return {**value,'preview_id':store.digest(value),'applicable':True,'blocking_reasons':[]}
