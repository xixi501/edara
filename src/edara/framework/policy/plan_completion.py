"""Repair-first delivery over the native route journal, authors and R2 budget.

Delivery is a structural assertion about saved work, never a scientific Gate.
No runner, monetary reservation, source admission or experiment lives here.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, row, rows

TARGET = 'plan_delivered'
PROTOCOL = 'plan-completion/v1'
KINDS = ('idea', 'method', 'proposal', 'experiment_plan')


def enabled(conn):
    from . import research_tree as tree
    return bool(tree.enabled(conn) and tree.configuration(conn).get('completion_target') == TARGET)


def closing(conn):
    from . import research_tree as tree
    return tree.current_cursor(conn).get('delivery') if enabled(conn) else None


def current_chain(conn):
    from . import research_tree as tree
    from ..research.service import ResearchService
    if not enabled(conn):
        return {}
    cursor = tree.current_cursor(conn)
    branches = {b['branch_id']: b for b in tree._branches(conn)}
    path = tree._path(branches, cursor['active_branch_id'])
    service, result = ResearchService(conn), {}
    for identity in path:
        for binding in conn.execute('SELECT version_id FROM policy_research_tree_versions WHERE branch_id=? ORDER BY rowid', (identity,)):
            version = service.get_version(binding[0])
            if version and not service._version_issues(version):
                result[version['kind']] = version
    return compatible_chain(result.values())


def compatible_chain(versions):
    """A draft may be unqualified; its exact upstream identities must agree."""
    by_kind = {v['kind']:v for v in versions
               if v.get('eligibility', {}).get('qualification') != 'stale'
               or v.get('eligibility', {}).get('blocking_reasons')
               and all(isinstance(reason, dict) and reason.get('code') == 'parent_ineligible'
                      for reason in v.get('eligibility', {}).get('blocking_reasons', []))}
    result = {}
    for index, kind in enumerate(KINDS):
        version = by_kind.get(kind)
        if not version:
            break
        if index:
            parents = {d['version_id'] for d in version.get('dependencies', [])}
            if (result[KINDS[index-1]]['version_id'] not in parents
                    or not parents <= {v['version_id'] for v in result.values()}):
                break
        result[kind] = version
    return result


def deferred_reviews(conn, execution_id):
    """Describe quiescent unfinished Reviews; never excuse uncertain transport.

    Callers must separately verify an exact current human delivery answer.
    These jobs remain historical and cannot become scientific acceptance.
    """
    from ..execution.retained_liabilities import unresolved, ancestor_ids
    from ..execution.service import RuntimeService
    if unresolved(conn, include_not_sent=True):
        raise FrameworkError('research_tree_waiting', 'Reconcile original requests before deferring Review')
    owners = set(ancestor_ids(conn, execution_id))
    versions = {v['version_id'] for v in current_chain(conn).values()}
    result = []
    for job in rows(conn, "SELECT job_id,execution_id,payload FROM jobs WHERE kind='policy_review_version' AND status IN ('blocked','waiting','paused')"):
        decision = json.loads(job['payload']).get('decision', {})
        if job['execution_id'] not in owners or decision.get('target_version') not in versions:
            continue
        branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) '
            'SELECT j.job_id,j.execution_id,j.kind,j.status,j.error FROM jobs j JOIN b ON j.job_id=b.job_id', (job['job_id'],))
        if any(j['execution_id'] != job['execution_id'] or j['status'] in {'running','queued','reserved'} for j in branch):
            raise FrameworkError('research_tree_waiting', 'Drain Review workers before delivery')
        owner = RuntimeService(conn).get_execution(job['execution_id'])
        if owner and (owner.get('worker') or {}).get('lease_valid') and job['execution_id'] != execution_id:
            raise FrameworkError('research_tree_waiting', 'The previous Review owner is still active')
        result.append({'root_job_id':job['job_id'], 'execution_id':job['execution_id'],
                       'version_id':decision['target_version'], 'jobs':branch,
                       'bundle_ids':[b['bundle_id'] for b in rows(conn,
                           'SELECT bundle_id,job_id FROM research_review_bundles')
                           if b['job_id'] in {j['job_id'] for j in branch}],
                       'reason':'Explicit human complete-delivery choice; independent Review remains unfinished.'})
    return result


def deferred_review_pending(view, pending):
    """Match the exact receipted Review, never just a shared version or age."""
    for item in ((view.get('research_tree') or {}).get('delivery') or {}).get('deferred_reviews', []):
        jobs = {j['job_id'] for j in item['jobs']}
        if (pending.get('action_job_id') in jobs or pending.get('job_id') in jobs
                or pending.get('bundle_id') in item.get('bundle_ids', [])
                and pending.get('version_id') == item['version_id']):
            return True
    return False


def draft_authority(conn, kind, parents, *, execution_id=None):
    """Only the next missing stage in this frozen closing route may use drafts."""
    from ..execution.context import current_context
    from . import research_tree as tree
    receipt = closing(conn)
    context = current_context(conn)
    if not receipt or not context or context['execution_id'] != receipt['execution_id']:
        return None
    if execution_id and execution_id != context['execution_id']:
        return None
    if tree.current_cursor(conn)['status'] in tree.TERMINAL_TARGETS:
        return None
    chain = current_chain(conn)
    missing = next((k for k in KINDS if k not in chain), None)
    if kind != missing or kind == 'idea':
        return None  # Selecting a new scientific motivation still belongs to Policy.
    expected = chain[KINDS[KINDS.index(kind)-1]]['version_id']
    return receipt if list(parents) == [expected] else None


def begin(conn, *, trigger, reason, basis, execution_id):
    """Append an auditable route transition after checking its stored authority."""
    from . import research_tree as tree
    from .science import PolicyScienceService
    from ..execution.context import current_context
    from ..execution.service import RuntimeService
    if not enabled(conn):
        raise FrameworkError('plan_completion_not_authorized', 'This frozen route does not authorize draft delivery')
    context = current_context(conn)
    runtime = RuntimeService(conn)
    if not context or context['execution_id'] != execution_id:
        raise FrameworkError('plan_completion_not_authorized', 'Closing requires the original execution owner')
    runtime.assert_dispatch(execution_id, context['owner_token'], context['control_revision'])
    previous = closing(conn)
    if previous and previous['execution_id'] == execution_id:
        return previous
    chain = current_chain(conn)
    if not chain.get('idea'):
        raise FrameworkError('plan_completion_route_missing', 'Policy must first select a source-bound scientific route')
    science = PolicyScienceService(conn)
    if trigger == 'scientific_stagnation':
        windows = science.progress()['strategy_windows']
        family = science.family_for(chain['idea']['version_id'])
        if not any(w['window_id'] == basis.get('window_id') and w['closed'] and w['family_id'] == family for w in windows) or not basis.get('no_feasible_route'):
            raise FrameworkError('plan_completion_basis_invalid', 'A checked closed strategy and Policy rationale are required')
    elif trigger == 'engineering_exhausted':
        # The caller supplies exact stored failures, not an arbitrary exception.
        from .failure_recovery import current
        from .research_observation import snapshot
        from .offers import independent_output_work
        view = snapshot(conn, execution_id=execution_id, budget_microusd=runtime.budget('run:'+execution_id)['limit_microusd'])
        failures = current(conn, view)
        if not any(f.get('failure_id') in basis.get('failure_ids', [])
                   and f.get('side_effects') == 'recorded'
                   and f.get('next_action') == 'isolate_and_replan'
                   and (row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (f['job_id'],)) or {}).get('execution_id') == execution_id
                   for f in failures):
            raise FrameworkError('plan_completion_basis_invalid', 'Bounded engineering recovery must be exhausted first')
        if not basis.get('no_executable_repair'):
            raise FrameworkError('plan_completion_basis_invalid', 'Repair availability must be checked before closing')
        if independent_output_work(view):
            raise FrameworkError('plan_completion_repair_available', 'Continue executable repair before closing')
    elif trigger == 'user_request':
        response = row(conn, 'SELECT data_json FROM policy_science_responses WHERE response_id=?', (basis.get('response_id'),))
        answer = json.loads(response['data_json']) if response else {}
        from .user_wait import delivery_requests, delivery_mandate_matches
        question = next((q for q in delivery_requests(conn, execution_id) if q['request_id'] == answer.get('request_id')), None)
        if not question or not isinstance(answer.get('answer'), dict) or answer['answer'].get('resolution') != 'deliver_current' or not delivery_mandate_matches(conn, answer):
            raise FrameworkError('plan_completion_basis_invalid', 'Use an exact current user answer requesting delivery')
    else:
        raise FrameworkError('plan_completion_basis_invalid', 'Unknown closing trigger')
    deferred = deferred_reviews(conn, execution_id) if trigger == 'user_request' else []
    if previous:
        from .route_continuation import validate_retention
        receipt = validate_retention(conn, runtime.get_execution(execution_id)['config'])
        if receipt['successor_execution_id'] != execution_id or trigger != 'user_request':
            raise FrameworkError('plan_completion_basis_invalid', 'Delivery ownership needs its receipted successor')
    request = {'operation':'begin_delivery', 'trigger':trigger, 'reason':reason, 'basis':basis,
               'execution_id':execution_id, 'contract_version':science.research.current_contract()['version_id'],
               'versions':{k:v['version_id'] for k,v in chain.items()}, 'scientific_acceptance':False,
               'deferred_reviews':deferred, 'previous_delivery_sha256':digest(previous) if previous else None}
    def change(cursor):
        tree._no_pending(conn, retained_review_jobs={j['job_id'] for d in deferred for j in d['jobs']})
        for item in deferred:
            if item['execution_id'] == execution_id:
                runtime.supersede_scientific_work(item['root_job_id'], context['owner_token'], context['control_revision'],
                    reason=item['reason'])
        cursor['delivery'] = {**request, 'protocol':PROTOCOL}
        return {'status':'closing', 'delivery':cursor['delivery']}
    return tree._event(conn, 'begin-delivery:'+digest(request), request, change)['delivery']


def completeness(conn, version_id):
    from ..research.service import ResearchService
    from ..experiments.models import ExperimentPlan
    service, chain, pending = ResearchService(conn), {}, [version_id]
    while pending:
        identity = pending.pop()
        version = service.get_version(identity)
        if not version or service._version_issues(version):
            return {'complete':False, 'reason':'missing_or_stale_version', 'version_id':identity}
        if version['kind'] in chain:
            if chain[version['kind']]['version_id'] != identity:
                return {'complete':False, 'reason':'incompatible_scientific_chain'}
            continue
        chain[version['kind']] = version
        pending.extend(d['version_id'] for d in version['dependencies'])
    if set(chain) != set(KINDS):
        return {'complete':False, 'reason':'incomplete_author_chain'}
    plan = ExperimentPlan.model_validate(chain['experiment_plan']['payload']).model_dump(mode='json')
    required = ('objective','hypothesis','conditions','protocol','analysis','decision_rules','resource_requirements')
    if any(not plan.get(k) for k in required) or not chain['proposal']['payload'].get('method'):
        return {'complete':False, 'reason':'missing_plan_section'}
    qualifications = {k:service.eligibility(v['version_id']) for k,v in chain.items()}
    return {'complete':True, 'version_id':version_id, 'chain':{k:v['version_id'] for k,v in chain.items()},
            'scientific_qualification':qualifications['experiment_plan']['qualification'],
            'review_completed':bool(qualifications['experiment_plan'].get('review_completed')),
            'unresolved':[{ 'kind':k, 'version_id':chain[k]['version_id'], 'qualification':q,
                            'requirements':chain[k]['requirements'], 'limitations':chain[k]['payload'].get('limitations', [])}
                           for k,q in qualifications.items()],
            'execution_authorized':False, 'empirically_validated':False}


def closing_binding(view, action, kind, operation, target, parents):
    state = view.get('research_tree') or {}
    if not state.get('delivery') or state.get('completion_target') != TARGET:
        return False
    versions = compatible_chain(v for v in view.get('research', {}).get('artifacts', [])
                                if v['version_id'] in state.get('active_version_ids', []))
    if action == 'conclude':
        return operation == TARGET and target == (versions.get('experiment_plan') or {}).get('version_id')
    missing = next((k for k in KINDS if k not in versions), None)
    if action != 'author_artifact' or target or operation not in {'', 'create'} or kind != missing or kind == 'idea':
        return False
    parent = versions.get(KINDS[KINDS.index(kind)-1])
    return bool(parent and list(parents) == [parent['version_id']])


def choose(loop, step, observation):
    """Use the native frozen Offer/Selection path for deterministic closing steps."""
    if not closing(loop.db.conn):
        return None
    from .offers import offers_from_view, offer_to_decision, OfferSelection
    from .validator import require_valid
    offers = [o for o in offers_from_view(observation) if o.enabled and o.action != 'inspect']
    offer = next((o for o in offers if o.action == 'conclude' and o.operation == TARGET), None)
    offer = offer or next((o for o in offers if o.action == 'author_artifact'), None)
    if not offer:
        raise FrameworkError('plan_completion_blocked', 'Closing cannot fabricate a missing author result; inspect the saved blockers')
    if offer.action == 'conclude':
        task = {'scope':'Complete prospective Plan with all original reviews and unresolved limitations; no execution authorization.',
                'limitations':['Delivery does not assert independent scientific qualification.']}
    else:
        task = {'problem_refs':[k for k,v in offer.catalog.items() if v['kind']=='problem'],
                'evidence_refs':[k for k,v in offer.catalog.items() if v['kind']=='evidence'],
                'change':'Complete the missing '+offer.artifact_kind+' on the exact authorized route.',
                'approach':'Integrate the bound drafts and saved criticisms, disclose unresolved defects and uncertainty, and invent no evidence or results.',
                'expected_information':'A complete prospective design section with explicit remaining defects.'}
        if offer.artifact_kind == 'experiment_plan':
            task['target_rq_refs'] = [k for k,v in offer.catalog.items() if v['kind']=='rq' and v['id'] in offer.parameters.get('allowed_target_rq_ids', [])]
    selection = OfferSelection(offer_id=offer.offer_id, reason='Complete the recorded closing obligation within the original budget.', research_task=task)
    decision = offer_to_decision(offer, selection)
    require_valid(decision, observation, allow_new_version=True, remaining_microusd=loop._budget()['available_microusd'])
    loop._update_step(step['step_id'], offer_json=canonical(offer.model_dump(mode='json')),
        selection_json=canonical(selection.model_dump(mode='json')), decision_json=canonical(decision.model_dump(mode='json')),
        action=decision.action, target=decision.target, status='validated')
    return decision


def maybe_close(loop, result):
    """Escalate a genuinely blocked native loop once, never retry its failed call."""
    if not enabled(loop.db.conn) or closing(loop.db.conn):
        return False
    if result.get('status') not in {'waiting_engineering','technical_blocked','output_blocked','source_alternatives_exhausted','closing'}:
        return False
    from .failure_recovery import history
    from .offers import independent_output_work
    fresh = loop._research_snapshot()
    if result.get('status') == 'source_alternatives_exhausted' and any(
            w.get('retry_eligible') and w.get('status') in {'waiting','retry_ready'} for w in fresh.get('source_access_waits', [])):
        return False
    if fresh.get('requests') and any(not r.get('answered') for r in fresh['requests']):
        return False
    failures = [f for f in history(loop.db.conn) if not f.get('round_id') or f['round_id'] == loop.config.get('round_id')]
    failures = [f for f in failures if (row(loop.db.conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (f['job_id'],)) or {}).get('execution_id') == loop.execution_id]
    if independent_output_work(fresh):
        return False
    basis = {'failure_ids':[f['failure_id'] for f in failures], 'no_executable_repair':True}
    try:
        # Closing authors pay from the same R2 balance, one request at a time.
        # Do not reserve hypothetical future contexts or correction attempts.
        begin(loop.db.conn, trigger='engineering_exhausted', reason=result.get('error') or 'No executable repair remains',
              basis=basis, execution_id=loop.execution_id)
    except FrameworkError as error:
        result['closing_blocker'] = {'code':error.code, 'message':str(error)}
        return False
    return True
