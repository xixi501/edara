"""Saved facts can reopen a qualified Plan; a newly written concern cannot."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table, row, rows

PROTOCOL = 'qualified-plan-reopen/v1'


def _evidence_fingerprint(evidence):
    # A different identifier for identical admitted content is not new evidence.
    return digest({k:evidence.get(k) for k in ('kind','claim','quote','quote_start','quote_end',
                                              'raw_sha256','text_sha256','payload')})


def _after(value, boundary):
    try:
        def parsed(text):
            result = datetime.fromisoformat(text.replace('Z', '+00:00'))
            return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
        return parsed(value) > parsed(boundary)
    except (AttributeError, TypeError, ValueError):
        return False


def _used(conn, target_version, trigger_ref, *, exempt_jobs=()):
    if not has_table(conn, 'policy_science_admissions'): return False
    return any(r['job_id'] not in exempt_jobs for r in rows(conn,
        "SELECT job_id FROM policy_science_admissions WHERE json_extract(data_json,'$.decision.target_version')=? "
        "AND json_extract(data_json,'$.decision.parameters.reopen_basis.trigger_ref')=?", (target_version,trigger_ref)))


def candidates(conn, target_version, execution_id=None, *, include_consumed=False):
    from ..research.service import ResearchService
    from ..research.reviews import get_bundle
    research = ResearchService(conn); version = research.get_version(target_version)
    if (not version or version['kind']!='experiment_plan' or
            (research.head(version['artifact_id']) or {}).get('version_id')!=target_version): return []
    qualification = research.eligibility(target_version)
    if qualification.get('qualification')!='eligible' or not qualification.get('review_completed'): return []
    bundle = get_bundle(conn,qualification['review_bundle_id'])
    boundary = max([a.get('finished_at') or bundle['created_at'] for a in bundle['attempts']] or [bundle['created_at']])
    result=[]
    def add(kind, identity, source, created):
        if not _after(created,boundary) or not include_consumed and _used(conn,target_version,identity): return
        result.append({'target_version':target_version,'trigger_kind':kind,'trigger_ref':identity,
                       'source_sha256':digest(source),'created_at':created,'review_bundle_id':bundle['bundle_id']})
    if has_table(conn,'experiment_preparation_steps'):
        for record in rows(conn,"SELECT s.id,s.payload_json,s.created_at,j.execution_id FROM experiment_preparation_steps s "
                           "JOIN jobs j ON j.job_id=s.job_id WHERE s.plan_version_id=?",(target_version,)):
            fact=json.loads(record['payload_json']);outcome=fact.get('outcome') or {}
            if outcome.get('status')!='needs_design' or outcome.get('plan_version_id')!=target_version: continue
            if execution_id and record['execution_id']!=execution_id: continue
            if has_table(conn,'experiment_design_resolutions') and row(conn,
                "SELECT 1 FROM experiment_design_resolutions WHERE plan_version_id=? "
                "AND json_extract(payload_json,'$.source_job_id')=?",(target_version,outcome.get('source_job_id'))): continue
            add('implementation_finding',record['id'],fact,record['created_at'])
            if result and result[-1]['trigger_ref']==record['id']:
                result[-1]['summary']=outcome.get('reason')
                result[-1]['question']=(outcome.get('design_task') or {}).get('question')
    if has_table(conn,'evidence'):
        used_hashes={_evidence_fingerprint(e) for e in version.get('evidence',[])}
        for record in rows(conn,"SELECT evidence_id,created_at FROM evidence WHERE status='admitted' "
                          "AND review_status IN ('accepted','accepted_with_limits') AND created_at>?",(boundary,)):
            try: evidence=research._evidence(record['evidence_id'])
            except FrameworkError: continue
            if _evidence_fingerprint(evidence) not in used_hashes:
                add('new_evidence',record['evidence_id'],evidence,record['created_at'])
                if result and result[-1]['trigger_ref']==record['evidence_id']:result[-1]['summary']=evidence.get('claim')
    if has_table(conn,'policy_science_responses'):
        for record in rows(conn,"SELECT a.response_id,a.data_json,a.created_at,q.data_json AS request_json FROM policy_science_responses a "
                           "JOIN policy_science_requests q ON q.request_id=a.request_id WHERE a.created_at>?",(boundary,)):
            response=json.loads(record['data_json']);request=json.loads(record['request_json']);answer=response.get('answer')
            if (request.get('plan_version_id')!=target_version or not isinstance(answer,dict)
                    or answer.get('resolution')!='revise_plan' or response.get('actor') in {None,'system','policy'}): continue
            if execution_id and request.get('execution_id') not in {None,execution_id}: continue
            add('user_change',record['response_id'],{'request':request,'response':response},record['created_at'])
            if result and result[-1]['trigger_ref']==record['response_id']:result[-1]['summary']=answer.get('reason') or answer.get('message') or request.get('question')
    return result


def source_for_basis(conn, basis, execution_id=None):
    """Only the selected new fact is supplied to Designer, never unrelated history."""
    available=candidates(conn,basis.get('target_version'),execution_id,include_consumed=True)
    selected=next((c for c in available if all(c.get(k)==basis.get(k) for k in ('target_version','trigger_kind','trigger_ref'))),None)
    if not selected:raise FrameworkError('qualified_plan_reopen_source_invalid','The original selected new fact is unavailable')
    identity=basis['trigger_ref']
    if basis['trigger_kind']=='implementation_finding':
        saved=row(conn,'SELECT payload_json FROM experiment_preparation_steps WHERE id=?',(identity,));body=json.loads(saved['payload_json'])
    elif basis['trigger_kind']=='new_evidence':
        from ..research.service import ResearchService
        body=ResearchService(conn)._evidence(identity)
    else:
        saved=row(conn,'SELECT a.data_json,q.data_json AS request_json FROM policy_science_responses a '
                  'JOIN policy_science_requests q ON q.request_id=a.request_id WHERE a.response_id=?',(identity,))
        body={'request':json.loads(saved['request_json']),'response':json.loads(saved['data_json'])}
    if digest(body)!=selected['source_sha256']:raise FrameworkError('qualified_plan_reopen_source_invalid','The selected fact changed')
    return {**selected,'body':body}


def basis_errors(basis, target_version, available, payload=None):
    if not isinstance(basis,dict) or set(basis)!={'target_version','trigger_kind','trigger_ref','affected_fields','reason'}:
        return ['qualified_plan_reopen_basis_required']
    candidate=next((x for x in available if all(x.get(k)==basis.get(k) for k in ('target_version','trigger_kind','trigger_ref'))),None)
    if candidate is None or basis['target_version']!=target_version: return ['qualified_plan_reopen_source_invalid']
    fields=basis['affected_fields']
    from ..experiments.models import ExperimentPlan
    from .plan_revision import LOCKED_FIELDS
    allowed=set(ExperimentPlan.model_fields)-LOCKED_FIELDS
    if (not isinstance(fields,(list,tuple)) or not fields
            or not all(isinstance(f,str) and f in allowed for f in fields) or len(fields)!=len(set(fields))
            or not isinstance(basis['reason'],str) or len(basis['reason'].strip())<3):
        return ['qualified_plan_reopen_scope_invalid']
    return []


def verify_reopen(conn, decision):
    """Dispatch/publication hook; historical decisions without this marker are unchanged."""
    params=decision.get('parameters') or {}
    if params.get('reopen_contract')!=PROTOCOL: return
    from ..execution.context import current_context
    from ..research.service import ResearchService
    target=decision.get('target_version');research=ResearchService(conn)
    if research.eligibility(target).get('qualification')!='eligible': return
    context=current_context(conn) or {};basis=params.get('reopen_basis')
    available=candidates(conn,target,context.get('execution_id'),include_consumed=True)
    failures=basis_errors(basis,target,available)
    if failures: raise FrameworkError(failures[0],'A qualified design needs a new saved source before reopening')
    source=next(x for x in available if x['trigger_ref']==basis['trigger_ref'])
    if source['source_sha256']!=params.get('reopen_source_sha256'):
        raise FrameworkError('qualified_plan_reopen_source_changed','The selected source differs from its frozen Offer')
    job=context.get('parent_job_id');ancestry=set()
    while job and job not in ancestry:
        ancestry.add(job);stored=row(conn,'SELECT parent_job_id FROM jobs WHERE job_id=?',(job,));job=(stored or {}).get('parent_job_id')
    if _used(conn,target,basis['trigger_ref'],exempt_jobs=ancestry):
        raise FrameworkError('qualified_plan_reopen_consumed','This original source already owns a design revision')
