"""Saved facts reopen qualified research through the original admission ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table, row, rows

PROTOCOL = 'qualified-plan-reopen/v1'
RESEARCH_PROTOCOL = 'qualified-research-reopen/v1'
UPSTREAM_PROTOCOL = 'research-tree-upstream-reopen/v1'
PROTOCOLS = {PROTOCOL, RESEARCH_PROTOCOL}
KINDS = {'idea', 'method', 'proposal', 'experiment_plan'}
AUTHORIZATION_SCOPES = frozenset({'full_research', 'research_plan', 'research_preparation'})


def upstream_reopen(view, action, kind, operation, target):
    """A broad route's Plan handoff is not a narrower authorization grant."""
    mandate, tree = view.get('mandate') or {}, view.get('research_tree') or {}
    return bool(view.get('upstream_reopen_protocol') == UPSTREAM_PROTOCOL
        and view.get('qualified_reopen_protocol') == RESEARCH_PROTOCOL
        and tree.get('authorization_scope') in AUTHORIZATION_SCOPES
        and mandate.get('authorization_scope') == tree.get('authorization_scope')
        and action == 'author_artifact' and operation == 'reopen'
        and kind in {'idea', 'method', 'proposal'} and kind in mandate.get('allowed_artifact_kinds', [])
        and target in tree.get('active_version_ids', [])
        and any(v['version_id'] == target and v['kind'] == kind
                and v.get('eligibility', {}).get('qualification') == 'eligible'
                for v in view.get('research', {}).get('artifacts', []))
        and any(c.get('target_version') == target for c in view.get('plan_reopen_candidates', [])))


def editable_fields(kind):
    from ..research.service import P2IdeaDraft, MethodDraft, ProposalDraft
    from ..experiments.models import ExperimentPlan
    from .plan_revision import LOCKED_FIELDS
    model = {'idea': P2IdeaDraft, 'method': MethodDraft, 'proposal': ProposalDraft, 'experiment_plan': ExperimentPlan}[kind]
    return set(model.model_fields) - (LOCKED_FIELDS if kind == 'experiment_plan' else set())


def guarded(view, version):
    return (version['kind'] == 'experiment_plan' and view.get('projection') == 'current-task/v1'
            or view.get('qualified_reopen_protocol') == RESEARCH_PROTOCOL and version['kind'] in KINDS)


def advancing(view):
    """Prefer the qualified current frontier over another same-basis Idea."""
    if view.get('qualified_reopen_protocol') != RESEARCH_PROTOCOL:
        return False
    active = set((view.get('research_tree') or {}).get('active_version_ids', []))
    versions = [v for v in view.get('research', {}).get('artifacts', []) if v['version_id'] in active]
    parents = {d['version_id'] for v in versions for d in v.get('dependencies', [])}
    return any(v['version_id'] not in parents and v.get('eligibility', {}).get('qualification') == 'eligible'
               for v in versions)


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


def _request_execution_id(conn, request: dict) -> str | None:
    if request.get('execution_id'):
        return request['execution_id']
    if not request.get('job_id') or not has_table(conn, 'execution_state') or not has_table(conn, 'jobs'):
        return None
    job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (request['job_id'],))
    return (job or {}).get('execution_id')


def _research_requests(conn, execution_id: str | None = None) -> list[dict]:
    """Read research requests and paired responses from execution_commands/research_commands."""
    resp_by_req: dict[str, dict] = {}
    for tbl in ('research_commands', 'execution_commands'):
        if has_table(conn, tbl):
            for saved in rows(conn, f"SELECT result_json, created_at FROM {tbl} WHERE kind='research_response' ORDER BY rowid"):
                val = json.loads(saved['result_json'])
                rid = val.get('request_id')
                if rid:
                    resp_by_req[rid] = {**val, 'created_at': val.get('created_at') or saved['created_at']}

    by_id: dict[str, dict] = {}
    order: list[str] = []
    for tbl in ('research_commands', 'execution_commands'):
        if has_table(conn, tbl):
            for saved in rows(conn, f"SELECT result_json, created_at FROM {tbl} WHERE kind='research_request' ORDER BY rowid"):
                raw = json.loads(saved['result_json'])
                payload = raw.get('payload') if isinstance(raw.get('payload'), dict) else {}
                merged = {**payload, **{k: v for k, v in raw.items() if k != 'payload'}}
                merged.setdefault('created_at', saved['created_at'])
                req_id = merged.get('request_id')
                if not req_id:
                    continue
                if req_id not in by_id:
                    order.append(req_id)
                by_id[req_id] = merged

    result: list[dict] = []
    for req_id in order:
        value = by_id[req_id]
        identity = _request_execution_id(conn, value)
        if execution_id and identity != execution_id:
            continue
        answer = resp_by_req.get(req_id)
        result.append({
            **value,
            'request_id': req_id,
            'execution_id': identity,
            'answered': bool(answer),
            'response': answer,
        })
    return result


def _used(conn, target_version, trigger_ref, *, exempt_jobs=()):
    if has_table(conn, 'research_tree_checkpoints') and has_table(conn, 'reopen_triggers'):
        ckpt_cols = {c[1] for c in conn.execute("PRAGMA table_info(research_tree_checkpoints)")}
        if 'reopen_trigger_id' in ckpt_cols:
            used = row(
                conn,
                "SELECT 1 FROM research_tree_checkpoints c "
                "JOIN reopen_triggers t ON t.trigger_id = c.reopen_trigger_id "
                "WHERE t.target_version_id=? AND (t.trigger_ref=? OR t.trigger_id=?) LIMIT 1",
                (target_version, trigger_ref, trigger_ref),
            )
            if used:
                return True
    for tbl in ('execution_commands', 'research_commands'):
        if not has_table(conn, tbl):
            continue
        for r in rows(conn, f"SELECT result_json FROM {tbl} WHERE kind IN ('science_admission','research_admission')"):
            try:
                data = json.loads(r['result_json'] or '{}')
            except (TypeError, ValueError):
                continue
            decision = data.get('decision') or {}
            params = decision.get('parameters') or {}
            basis = params.get('reopen_basis') or {}
            if (
                decision.get('target_version') == target_version
                and basis.get('trigger_ref') == trigger_ref
                and data.get('job_id') not in exempt_jobs
            ):
                return True
    return False


def candidates(conn, target_version, execution_id=None, *, include_consumed=False):
    from ..research.service import ResearchService
    from ..research.reviews import get_bundle
    research = ResearchService(conn); version = research.get_version(target_version)
    if (not version or version['kind'] not in KINDS or
            (research.head(version['artifact_id']) or {}).get('version_id')!=target_version): return []
    qualification = research.eligibility(target_version)
    if qualification.get('qualification')!='eligible' or not qualification.get('review_completed'): return []
    bundle = get_bundle(conn,qualification['review_bundle_id'])
    boundary = max([a.get('finished_at') or bundle['created_at'] for a in bundle['attempts']] or [bundle['created_at']])
    result=[]
    seen_keys=set()
    def add(kind, identity, source, created):
        if (kind, identity) in seen_keys:
            return
        if not _after(created,boundary) or not include_consumed and _used(conn,target_version,identity): return
        seen_keys.add((kind, identity))
        result.append({'target_version':target_version,'trigger_kind':kind,'trigger_ref':identity,
                       'source_sha256':digest(source),'created_at':created,'review_bundle_id':bundle['bundle_id']})
    if has_table(conn, 'reopen_triggers'):
        from .tree_store import is_reopen_trigger_confirmed
        for record in rows(conn, "SELECT * FROM reopen_triggers WHERE target_version_id=? ORDER BY rowid ASC", (target_version,)):
            if execution_id and record.get('execution_id') not in {None, execution_id}:
                continue
            if int(record.get('empirically_validated') or 0) == 0 and not is_reopen_trigger_confirmed(conn, record['trigger_id']):
                continue
            if not _after(record['created_at'], boundary):
                continue
            if not include_consumed and (_used(conn, target_version, record['trigger_ref']) or _used(conn, target_version, record['trigger_id'])):
                continue
            key = (record['trigger_kind'], record['trigger_ref'])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            payload = json.loads(record['payload_json'] or '{}')
            affected = json.loads(record['affected_fields_json'] or '[]')
            item = {
                'trigger_id': record['trigger_id'],
                'target_version': target_version,
                'trigger_kind': record['trigger_kind'],
                'trigger_ref': record['trigger_ref'],
                'source_sha256': record['source_sha256'],
                'created_at': record['created_at'],
                'review_bundle_id': bundle['bundle_id'],
                'empirically_validated': bool(record.get('empirically_validated')),
                'confirmed': True,
            }
            if affected:
                item['affected_fields'] = affected
            if record.get('failure_attribution'):
                item['failure_attribution'] = record['failure_attribution']
            if payload.get('summary') or payload.get('reason'):
                item['summary'] = payload.get('summary') or payload.get('reason')
            if payload.get('question'):
                item['question'] = payload['question']
            result.append(item)
    if version['kind'] == 'experiment_plan':
        from ..experiments import store as experiment_store
        resolutions = experiment_store.values(conn, 'design_resolutions', plan_version_id=target_version)
        resolved_source_jobs = {
            r.get('source_job_id')
            for r in resolutions
            if r.get('source_job_id') and r.get('disposition', 'new_plan') in {'new_plan', 'keep_plan', 'superseded_by_upstream'}
        }
        superseded_plan = any(r.get('disposition') == 'superseded_by_upstream' for r in resolutions)
        if not superseded_plan:
            for record in experiment_store.values(conn, 'preparation_steps', plan_version_id=target_version):
                fact = json.loads(record['payload_json'])
                outcome = fact.get('outcome') or {}
                if outcome.get('status') != 'needs_design' or outcome.get('plan_version_id') != target_version:
                    continue
                if execution_id:
                    jrow = row(conn, "SELECT execution_id FROM jobs WHERE job_id=?", (record['job_id'],)) if has_table(conn, 'jobs') else None
                    if not jrow or jrow['execution_id'] != execution_id:
                        continue
                if outcome.get('source_job_id') in resolved_source_jobs:
                    continue
                add('implementation_finding', record['id'], fact, record['created_at'])
                if result and result[-1]['trigger_ref'] == record['id']:
                    result[-1]['summary'] = outcome.get('reason')
                    result[-1]['question'] = (outcome.get('design_task') or {}).get('question')
    if has_table(conn,'evidence'):
        used_hashes={_evidence_fingerprint(e) for e in version.get('evidence',[])}
        for record in rows(conn,"SELECT evidence_id,created_at FROM evidence WHERE status='admitted' "
                          "AND review_status IN ('accepted','accepted_with_limits') AND created_at>?",(boundary,)):
            from . import research_rounds
            if not research_rounds.allows_evidence(conn, record['evidence_id'], round_id=research_rounds.version_round(version)):
                continue
            try: evidence=research._evidence(record['evidence_id'])
            except FrameworkError: continue
            if _evidence_fingerprint(evidence) not in used_hashes:
                add('new_evidence',record['evidence_id'],evidence,record['created_at'])
                if result and result[-1]['trigger_ref']==record['evidence_id']:result[-1]['summary']=evidence.get('claim')
    for item in _research_requests(conn, execution_id):
        if not item.get('answered') or not isinstance(item.get('response'), dict):
            continue
        response = item['response']
        created_at = response.get('created_at') or item.get('created_at') or ''
        if not _after(created_at, boundary):
            continue
        request = item.get('payload') if isinstance(item.get('payload'), dict) else item
        answer = response.get('answer')
        is_plan = version['kind'] == 'experiment_plan'
        if (request.get('plan_version_id') != target_version or not isinstance(answer, dict)
                or answer.get('resolution') != ('revise_plan' if is_plan else 'revise_research')
                or response.get('actor') in {None, 'system', 'policy', 'downstream-experiment'}):
            continue
        if execution_id and item.get('execution_id') not in {None, execution_id}:
            continue
        resp_id = response.get('response_id')
        if not resp_id:
            continue
        add('user_change', resp_id, {'request': request, 'response': response}, created_at)
        if result and result[-1]['trigger_ref'] == resp_id:
            result[-1]['summary'] = answer.get('reason') or answer.get('message') or request.get('question')
    if version['kind'] != 'experiment_plan' and has_table(conn, 'research_review_bundles'):
        from ..research.reviews import evaluate_bundle
        from . import research_rounds
        for saved in rows(conn, 'SELECT bundle_id FROM research_review_bundles WHERE created_at>?', (boundary,)):
            finding = get_bundle(conn, saved['bundle_id'])
            descendant = research.get_version(finding['binding']['version_id'])
            if (not descendant or research_rounds.version_round(descendant) != research_rounds.version_round(version)
                    or (research.head(descendant['artifact_id']) or {}).get('version_id') != descendant['version_id']):
                continue
            pending, visited = list(descendant.get('dependencies', [])), set()
            while pending:
                identity = pending.pop()['version_id']
                if identity in visited: continue
                visited.add(identity)
                parent = research.get_version(identity)
                pending.extend((parent or {}).get('dependencies', []))
            if target_version not in visited: continue
            qualification = research.eligibility(descendant['version_id'])
            # A completed panel can combine a concrete mismatch with insufficient
            # information. Both need a repair route; neither is scientific approval.
            # Missing/invalid/pending reviews still fail the completed-binding check.
            if (qualification.get('qualification') not in {'ineligible', 'undetermined'}
                    or not qualification.get('review_completed')
                    or qualification.get('review_bundle_id') != finding['bundle_id']): continue
            assessment = evaluate_bundle(conn, finding['bundle_id'])
            from ..research.repair_routing import summary as routing_summary
            routes = [route for route in routing_summary(assessment)['blockers']
                      if route.get('action') == 'upstream_change'
                      and route.get('responsible_version') == target_version]
            if not routes:
                continue
            source = {
                'binding': finding['binding'],
                'assessment': assessment,
                'repair_routes': routes,
            }
            add('review_finding', finding['bundle_id'], source,
                max(a.get('finished_at') or finding['created_at'] for a in finding['attempts']))
            if result and result[-1]['trigger_ref'] == finding['bundle_id']:
                result[-1]['summary'] = '; '.join(route['reason'] for route in routes)
                result[-1]['affected_fields'] = sorted({
                    field for route in routes for field in route.get('affected_fields', [])
                })
    return result


def source_for_basis(conn, basis, execution_id=None):
    """Only the selected new fact is supplied to Designer, never unrelated history."""
    available=candidates(conn,basis.get('target_version'),execution_id,include_consumed=True)
    selected=next((c for c in available if all(c.get(k)==basis.get(k) for k in ('target_version','trigger_kind','trigger_ref'))),None)
    if not selected:raise FrameworkError('qualified_plan_reopen_source_invalid','The original selected new fact is unavailable')
    identity=basis['trigger_ref']
    if has_table(conn, 'reopen_triggers'):
        trg = row(
            conn,
            "SELECT * FROM reopen_triggers WHERE target_version_id=? AND trigger_kind=? "
            "AND (trigger_ref=? OR trigger_id=?) ORDER BY rowid DESC LIMIT 1",
            (basis.get('target_version'), basis.get('trigger_kind'), identity, identity),
        )
        if trg:
            from .tree_store import is_reopen_trigger_confirmed
            if int(trg.get('empirically_validated') or 0) == 0 and not is_reopen_trigger_confirmed(conn, trg['trigger_id']):
                raise FrameworkError('reopen_trigger_unconfirmed', 'Tier B reopen trigger requires explicit confirmation receipt')
            if trg['source_sha256'] != selected['source_sha256']:
                raise FrameworkError('qualified_plan_reopen_source_invalid', 'The selected fact changed')
            return {**selected, 'trigger_id': trg['trigger_id'], 'body': json.loads(trg['payload_json'] or '{}')}
    if basis['trigger_kind']=='implementation_finding':
        from ..experiments import store as experiment_store
        steps = experiment_store.values(conn, 'preparation_steps', plan_version_id=basis.get('target_version'))
        saved = next((s for s in steps if s.get('id') == identity), None)
        if not saved:
            raise FrameworkError('qualified_plan_reopen_source_invalid', 'The original selected new fact is unavailable')
        body=json.loads(saved['payload_json'])
    elif basis['trigger_kind']=='review_finding':
        from ..research.reviews import get_bundle, evaluate_bundle
        assessment=evaluate_bundle(conn,identity)
        from ..research.repair_routing import summary as routing_summary
        routes = [route for route in routing_summary(assessment)['blockers']
                  if route.get('action') == 'upstream_change'
                  and route.get('responsible_version') == basis.get('target_version')]
        body={'binding':get_bundle(conn,identity)['binding'],'assessment':assessment,
              'repair_routes':routes}
    elif basis['trigger_kind']=='new_evidence':
        from ..research.service import ResearchService
        body=ResearchService(conn)._evidence(identity)
    else:
        matched = next(
            (q for q in _research_requests(conn, execution_id)
             if q.get('answered') and (q.get('response') or {}).get('response_id') == identity),
            None,
        )
        if not matched:
            raise FrameworkError('qualified_plan_reopen_source_invalid', 'The original selected new fact is unavailable')
        req_obj = matched.get('payload') if isinstance(matched.get('payload'), dict) else matched
        body = {'request': req_obj, 'response': matched['response']}
    if digest(body)!=selected['source_sha256']:raise FrameworkError('qualified_plan_reopen_source_invalid','The selected fact changed')
    return {**selected,'body':body}


def basis_errors(basis, target_version, available, payload=None, *, kind='experiment_plan', authorization_scope=None):
    if authorization_scope is not None and authorization_scope not in AUTHORIZATION_SCOPES:
        return ['qualified_plan_reopen_scope_invalid']
    if not isinstance(basis,dict) or set(basis)!={'target_version','trigger_kind','trigger_ref','affected_fields','reason'}:
        return ['qualified_plan_reopen_basis_required']
    candidate=next((x for x in available if all(x.get(k)==basis.get(k) for k in ('target_version','trigger_kind','trigger_ref'))),None)
    if candidate is None or basis['target_version']!=target_version: return ['qualified_plan_reopen_source_invalid']
    fields=basis['affected_fields']
    allowed=editable_fields(kind)
    if (not isinstance(fields,(list,tuple)) or not fields
            or not all(isinstance(f,str) and f in allowed for f in fields) or len(fields)!=len(set(fields))
            or not isinstance(basis['reason'],str) or len(basis['reason'].strip())<3):
        return ['qualified_plan_reopen_scope_invalid']
    if basis['trigger_kind'] == 'review_finding':
        routed = set(candidate.get('affected_fields') or ())
        if set(fields) != routed:
            return ['qualified_plan_reopen_scope_invalid']
    return []


def verify_reopen(conn, decision):
    """Dispatch/publication hook; historical decisions without this marker are unchanged."""
    params=decision.get('parameters') or {}
    if params.get('reopen_contract') not in PROTOCOLS: return
    from ..execution.context import current_context
    from ..research.service import ResearchService
    target=decision.get('target_version');research=ResearchService(conn)
    if research.eligibility(target).get('qualification')!='eligible': return
    context=current_context(conn) or {};basis=params.get('reopen_basis')
    available=candidates(conn,target,context.get('execution_id'),include_consumed=True)
    failures=basis_errors(basis,target,available,kind=research.get_version(target)['kind'])
    if failures: raise FrameworkError(failures[0],'A qualified design needs a new saved source before reopening')
    source=next(x for x in available if x['trigger_ref']==basis['trigger_ref'])
    if source.get('trigger_id') and not source.get('empirically_validated'):
        from .tree_store import is_reopen_trigger_confirmed
        if not is_reopen_trigger_confirmed(conn, source['trigger_id']):
            raise FrameworkError('reopen_trigger_unconfirmed', 'Tier B reopen trigger requires explicit confirmation receipt')
    if source['source_sha256']!=params.get('reopen_source_sha256'):
        raise FrameworkError('qualified_plan_reopen_source_changed','The selected source differs from its frozen Offer')
    job=context.get('parent_job_id');ancestry=set()
    while job and job not in ancestry:
        ancestry.add(job);stored=row(conn,'SELECT parent_job_id FROM jobs WHERE job_id=?',(job,));job=(stored or {}).get('parent_job_id')
    if _used(conn,target,basis['trigger_ref'],exempt_jobs=ancestry):
        raise FrameworkError('qualified_plan_reopen_consumed','This original source already owns a design revision')
