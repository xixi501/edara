"""Repair-first delivery over the native route journal, authors and R2 budget.

Delivery is a structural assertion about saved work, never a scientific Gate.
No runner, monetary reservation, source admission or experiment lives here.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row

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
            if version and service.head(version['artifact_id'])['version_id'] == version['version_id']:
                result[version['kind']] = version
    return result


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


def reserve(conn, config):
    """Conservative quote of remaining author steps and their original corrections.

    The input ceiling covers unknown future material; no predicted cache discount
    or future refund is used. This is a guard on the existing ledger, not a hold.
    """
    from ..domain.live import ModelProfile
    from ..providers.capacity import quote_for
    from ..execution.output_contract import CorrectionPolicy
    chain = current_chain(conn)
    costs = []
    for kind in KINDS:
        if kind in chain:
            continue
        key = 'p2_model_config' if kind in {'idea', 'method'} else 'p3_editor_model_config' if kind == 'proposal' else 'experiment_plan_model_config'
        value = config.get(key)
        if config.get('mode') == 'fake' and value is None:
            costs.append({'kind':kind, 'cost_bound_microusd':0, 'mode':'fake'})
            continue
        if not isinstance(value, dict):
            raise FrameworkError('plan_completion_quote_unavailable', 'Closing requires the original frozen author profiles')
        profile = ModelProfile.model_validate(value)
        output = profile.parameters.get('max_tokens') or profile.max_output_tokens
        if not profile.context_window or not output:
            raise FrameworkError('plan_completion_quote_unavailable', 'Closing needs evidenced input and output bounds')
        correction = CorrectionPolicy(mode='author_draft').max_attempts
        quote = quote_for(profile, profile.context_window, output)
        costs.append({'kind':kind, 'profile_sha256':digest(value), 'input_bound':profile.context_window,
                      'output_bound':output, 'correction_attempts':correction,
                      'cost_bound_microusd':quote.cost_bound_microusd * (1 + correction)})
    return {'protocol':PROTOCOL, 'steps':costs, 'cost_bound_microusd':sum(c['cost_bound_microusd'] for c in costs),
            'authority':'existing_r2_ledger', 'new_budget_granted':False}


def guard_optional_call(conn, execution_id, job_id, quote, operation_id=None):
    from ..execution.service import RuntimeService
    runtime = RuntimeService(conn)
    execution = runtime.get_execution(execution_id)
    if (execution['config'].get('research_tree') or {}).get('completion_target') != TARGET or not enabled(conn):
        return
    allowance = reserve(conn, execution['config'])
    available = min(runtime.budget()['available_microusd'], runtime.budget('run:'+execution_id)['available_microusd'])
    # A closing author (including its bounded corrections) consumes its own
    # quoted step; protect the remaining authors, not a second copy of this one.
    parent, kind = job_id, None
    while parent:
        job = row(conn, 'SELECT parent_job_id,kind FROM jobs WHERE job_id=?', (parent,))
        if not job:
            break
        if job['kind'].startswith('policy_author_'):
            kind = job['kind'].removeprefix('policy_author_')
            break
        parent = job['parent_job_id']
    if closing(conn) and kind:
        protected = sum(c['cost_bound_microusd'] for c in allowance['steps'] if c['kind'] != kind)
    elif kind and kind not in current_chain(conn):
        protected = sum(c['cost_bound_microusd'] for c in allowance['steps'] if c['kind'] != kind)
    else:
        protected = allowance['cost_bound_microusd']
    if available < protected + quote:
        error = FrameworkError('plan_completion_budget_protected', 'Optional work would consume the remaining author budget')
        error.diagnostics = {'closing_quote':allowance, 'available_microusd':available,
                             'next_quote_microusd':quote, 'protected_microusd':protected, 'operation_id':operation_id}
        raise error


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
    if closing(conn):
        return closing(conn)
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
        from .failure_recovery import history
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
    elif trigger == 'budget_protection':
        allowance = reserve(conn, runtime.get_execution(execution_id)['config'])
        available = runtime.budget('run:'+execution_id)['available_microusd']
        from ..execution.operations import OperationService
        operation = OperationService(conn).get(basis.get('operation_id')) if basis.get('operation_id') else None
        if not operation or operation['attempts'] or operation['execution_id'] != execution_id:
            raise FrameworkError('plan_completion_basis_invalid', 'Budget protection needs its original unsent prepared quote')
        next_quote = operation['prepared']['quote']['cost_bound_microusd']
        if available >= allowance['cost_bound_microusd'] + next_quote:
            raise FrameworkError('plan_completion_basis_invalid', 'The current quote does not threaten closing capacity')
        basis = {**basis, 'closing_quote':allowance, 'available_microusd':available}
    elif trigger == 'user_request':
        response = row(conn, 'SELECT data_json FROM policy_science_responses WHERE response_id=?', (basis.get('response_id'),))
        answer = json.loads(response['data_json']) if response else {}
        from .user_wait import requests
        question = next((q for q in requests(conn, execution_id) if q['request_id'] == answer.get('request_id')), None)
        if not question or not isinstance(answer.get('answer'), dict) or answer['answer'].get('resolution') != 'deliver_current' or answer.get('mandate_version') != science.mandate()['mandate_version']:
            raise FrameworkError('plan_completion_basis_invalid', 'Use an exact current user answer requesting delivery')
    else:
        raise FrameworkError('plan_completion_basis_invalid', 'Unknown closing trigger')
    request = {'operation':'begin_delivery', 'trigger':trigger, 'reason':reason, 'basis':basis,
               'execution_id':execution_id, 'contract_version':science.research.current_contract()['version_id'],
               'versions':{k:v['version_id'] for k,v in chain.items()}, 'scientific_acceptance':False}
    def change(cursor):
        tree._no_pending(conn)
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
    versions = {v['kind']:v for v in view.get('research', {}).get('artifacts', [])
                if v['version_id'] in state.get('active_version_ids', [])}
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
    budget = next((f for f in reversed(failures) if f.get('code') == 'plan_completion_budget_protected'), None)
    if not budget and independent_output_work(fresh):
        return False
    trigger = 'budget_protection' if budget else 'engineering_exhausted'
    basis = {'failure_ids':[f['failure_id'] for f in failures], 'no_executable_repair':True}
    if budget:
        diagnostics = budget.get('diagnostics') or {}
        basis.update(operation_id=diagnostics.get('operation_id'))
    try:
        allowance = reserve(loop.db.conn, loop.config)
        if allowance['cost_bound_microusd'] > loop._budget()['available_microusd']:
            result['closing_budget'] = {**allowance, 'status':'insufficient', 'available_microusd':loop._budget()['available_microusd']}
            return False
        begin(loop.db.conn, trigger=trigger, reason=result.get('error') or 'No executable repair remains', basis=basis, execution_id=loop.execution_id)
    except FrameworkError as error:
        result['closing_blocker'] = {'code':error.code, 'message':str(error)}
        return False
    return True
