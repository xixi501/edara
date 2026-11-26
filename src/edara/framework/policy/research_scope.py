"""Focused new-round research budgets over existing Policy and R2 records."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.live import FocusedResearchScope
from ..execution.store import has_table, row, rows

PROTOCOL = "edara.research-scope/focused-v1"
CANDIDATE_SCOPE = "edara.research-scope/candidate-v1"
CANDIDATE_PROTOCOL = "idea-first-evidence/v3"
PORTFOLIO_INITIAL_QUERIES = 18
DEFAULT_LIMITS = {
    "max_rounds": 3,
    "max_no_progress_rounds": 2,
    "max_queries": 24,
    "max_reads": 12,
    "max_candidates": 4,
    "max_results_per_query": 20,
    "max_sections": 4,
    "max_atoms_per_section": 4,
    "max_statements_per_section": 4,
}


def _limits(config=None):
    value = {**DEFAULT_LIMITS, **(config or {})}
    if set(value) - set(DEFAULT_LIMITS) or any(type(v) is not int or v < 1 for v in value.values()):
        raise FrameworkError("atom_evidence_bounds_invalid", "Evidence limits must be named positive integers")
    return value


def for_policy(value, policy):
    """Effective policy projection; the original frozen scope stays unchanged."""
    if value is None and policy != CANDIDATE_PROTOCOL:
        return None
    result = focused(value)
    if policy == CANDIDATE_PROTOCOL:
        result['protocol'] = CANDIDATE_SCOPE
        result['per_core']['min_queries'] = 1
    return result


def focused(value=None):
    if value is None:
        return FocusedResearchScope().model_dump(mode="json")
    try:
        return FocusedResearchScope.model_validate(value).model_dump(mode="json")
    except ValueError as error:
        raise FrameworkError("research_scope_invalid", str(error)) from error


def validate(value):
    return None if value is None else focused(value)


def current(conn, *, round_id=None):
    from . import research_rounds
    identity = round_id or research_rounds.scope_id(conn)
    saved = research_rounds.get(conn, identity) if identity else None
    value = (saved or {}).get("request", {}).get("research_scope")
    return for_policy(value, research_rounds.effective_policy(conn, identity))


def portfolio_default(value=None):
    """Three Idea directions need a wider initial topic query allowance."""
    if value is not None:
        return value
    result = FocusedResearchScope().model_dump(mode="json")
    result["max_initial_queries"] = PORTFOLIO_INITIAL_QUERIES
    return result


def from_config(config):
    value = (config or {}).get("research_scope")
    return for_policy(value, (config or {}).get('evidence_search_policy'))


def parallel_workers(config, *, requested=6):
    configured = int((config or {}).get("max_parallel_tasks", requested))
    account_limits = (config or {}).get("account_limits") or {}
    concurrent = [int(value.get("concurrent", 1)) for value in account_limits.values()
                  if isinstance(value, dict) and int(value.get("concurrent", 1)) > 0]
    return max(1, min(configured, min(concurrent) if concurrent else configured))


def atom_limits(scope, value=None):
    scope = focused(scope)
    core = scope["per_core"]
    return _limits({
        "max_rounds": core["max_rounds"],
        "max_queries": core["max_queries"],
        "max_reads": core["max_reads"],
        "max_candidates": 3,
        "max_results_per_query": min(10, scope["max_results_per_query"]),
        "max_sections": 3,
        "max_atoms_per_section": 4,
        "max_statements_per_section": 4,
        "max_no_progress_rounds": 2,
    })


def _visible_needs(conn, scope_id):
    from . import research_rounds
    if not has_table(conn, "policy_evidence_needs"):
        return []
    result = []
    for saved in rows(conn, "SELECT need_id,target_json FROM policy_evidence_needs ORDER BY rowid"):
        target = json.loads(saved["target_json"])
        if research_rounds.allows_evidence(conn, target["atom_id"], round_id=scope_id):
            result.append((saved["need_id"], target))
    return result


def core_usage(conn, atom_id, *, round_id=None):
    from . import research_rounds
    identity = round_id or research_rounds.scope_id(conn)
    needs = [(need_id, target) for need_id, target in _visible_needs(conn, identity)
             if target["atom_id"] == atom_id]
    identities = [need_id for need_id, _ in needs]
    rounds = queries = 0
    if identities and has_table(conn, "policy_evidence_rounds"):
        marks = ",".join("?" for _ in identities)
        values = row(conn, "SELECT COUNT(*) rounds,COALESCE(SUM(query_count),0) queries "
                     "FROM policy_evidence_rounds WHERE need_id IN (" + marks + ")", tuple(identities))
        rounds, queries = values["rounds"], values["queries"]
    reads = (row(conn, "SELECT COUNT(*) n FROM policy_evidence_reads WHERE need_id IN ("
                + ",".join("?" for _ in identities) + ")", tuple(identities))["n"]
             if identities and has_table(conn, "policy_evidence_reads") else 0)
    evaluations = rows(conn, "SELECT status,result_json FROM policy_topic_core_records "
                        "WHERE round_id=? AND kind='core_exploration' AND target_id=? ORDER BY rowid",
                        (identity, atom_id)) if identity and has_table(conn, 'policy_topic_core_records') else []
    latest = evaluations[-1]["status"] if evaluations else None
    return {"atom_id": atom_id, "rounds": rounds, "queries": queries, "reads": reads,
            "evaluations": len(evaluations), "latest_verdict": latest,
            "needs": identities}


def stage_usage(conn, *, round_id=None):
    from . import research_rounds
    identity = round_id or research_rounds.scope_id(conn)
    identities = [need_id for need_id, _ in _visible_needs(conn, identity)]
    queries = row(conn, "SELECT COALESCE(SUM(query_count),0) n FROM policy_evidence_rounds WHERE need_id IN ("
                   + ",".join("?" for _ in identities) + ")", tuple(identities))["n"] if identities else 0
    reads = row(conn, "SELECT COUNT(*) n FROM policy_evidence_reads WHERE need_id IN ("
                 + ",".join("?" for _ in identities) + ")", tuple(identities))["n"] if identities else 0
    return {"queries": queries, "reads": reads}


def topic_query_usage(conn, round_id, *, action_job_id=None):
    if not round_id or not has_table(conn, 'jobs'):
        return 0
    # A resumed original action already owns these queries. Count them once,
    # while every new action still sees the entire cumulative allowance.
    owned = ("WITH RECURSIVE owned(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j "
             "JOIN owned o ON j.parent_job_id=o.job_id) " if action_job_id else '')
    args = (action_job_id, round_id) if action_job_id else (round_id,)
    return row(conn, owned + "SELECT COUNT(*) n FROM jobs WHERE kind='scout_query' "
        "AND json_extract(input_bindings_json,'$.round_id')=? "
        "AND json_type(payload,'$.search_input.evidence_target') IS NULL" +
        (" AND job_id NOT IN (SELECT job_id FROM owned)" if action_job_id else ''), args)['n']


def topic_query_contract(scope, used):
    remaining = max(0, scope['max_initial_queries'] - used)
    return {'min_queries': 1, 'max_queries': remaining,
            'max_results_per_query': scope['max_results_per_query'],
            'blocking_reason': 'topic_search_query_limit' if not remaining else None}


def query_contract(scope, usage, stage):
    """One pure query allowance for menus, correction and transactional dispatch."""
    core = scope['per_core']
    remaining = min(core['max_queries'] - usage['queries'],
                    scope['max_core_evidence_queries'] - stage['queries'])
    initial_incomplete = not usage['evaluations'] and usage['queries'] < core['min_queries']
    minimum = max(1, core['min_queries'] - usage['queries']) if initial_incomplete else 1
    reason = None
    if scope.get('protocol') == CANDIDATE_SCOPE:
        minimum = 1
        if usage['rounds'] >= core['max_rounds']:
            reason = 'atom_evidence_core_round_limit'
        elif remaining < 1:
            reason = 'atom_evidence_query_limit'
    elif usage['latest_verdict'] in {'sufficient', 'gap'}:
        reason = 'atom_evidence_closed'
    elif usage['evaluations'] >= core['max_evaluations']:
        reason = 'atom_evidence_evaluation_limit'
    elif usage['rounds'] >= core['max_rounds']:
        reason = 'atom_evidence_core_round_limit'
    elif usage['rounds'] and usage['latest_verdict'] != 'needs_more' and not initial_incomplete:
        reason = 'atom_evidence_evaluation_required'
    elif remaining < minimum:
        reason = 'atom_evidence_query_limit'
    return {'protocol': 'core-query-contract/v1', 'min_queries': minimum,
            'max_queries': max(0, remaining), 'max_results_per_query': min(10, scope['max_results_per_query']),
            'stage_remaining': max(0, scope['max_core_evidence_queries'] - stage['queries']),
            'blocking_reason': reason}


def query_failure(requested, bounds, *, field_path='queries'):
    """Return all shape/bound failures rather than throwing the first one."""
    failures = []
    if bounds.get('blocking_reason'):
        failures.append({'code': bounds['blocking_reason'], 'field_path': field_path,
                         'correctable': False, 'allowed_changes': [], 'expected': 'observe_again'})
    if (not isinstance(requested, (list, tuple)) or
            not bounds.get('min_queries', 1) <= len(requested) <= bounds['max_queries'] or
            not all(isinstance(q, str) and q.strip() for q in requested)):
        failures.append({'code': 'query_bounds', 'field_path': field_path, 'correctable': True,
                         'expected': {k: bounds[k] for k in ('min_queries', 'max_queries') if k in bounds},
                         'actual': requested, 'allowed_changes': ['queries_within_original_target']})
    return failures


def require_queries(requested, bounds, *, field_path='queries'):
    failures = query_failure(requested, bounds, field_path=field_path)
    if failures:
        error = FrameworkError('invalid_policy_selection', 'Queries must fit the target remaining allowance')
        error.diagnostics = {'classification': 'task_contract', 'failures': failures,
                             'correctable': all(f['correctable'] for f in failures)}
        raise error


def validate_decision_queries(decision, observation):
    """Also validate historical menus against their frozen actual usage."""
    scope = observation.get('research_scope')
    budgets = observation.get('core_evidence_budget') or {}
    if not scope or not budgets or decision.action != 'seek_evidence':
        return
    if not decision.parameters.get('members') and not decision.parameters.get('evidence_target'):
        if 'topic_queries' in budgets:
            require_queries(decision.parameters.get('queries'), topic_query_contract(scope, budgets['topic_queries']),
                            field_path='research_task.queries')
        return
    members = decision.parameters.get('members') or [decision.parameters]
    failures, total = [], 0
    for index, member in enumerate(members):
        target = member.get('evidence_target')
        usage = budgets.get('usage', {}).get((target or {}).get('atom_id'))
        if usage is None:
            continue
        failures.extend(query_failure(member.get('queries'), query_contract(scope, usage, budgets['stage']),
            field_path=f'research_task.members.{index}.queries' if 'members' in decision.parameters else 'research_task.queries'))
        total += len(member.get('queries') or [])
    remaining = max(0, scope['max_core_evidence_queries'] - budgets['stage']['queries'])
    if total > remaining:
        failures.append({'code': 'stage_query_limit', 'field_path': 'research_task.members',
                         'expected': {'max_total_queries': remaining}, 'correctable': True})
    if failures:
        error = FrameworkError('invalid_policy_selection', 'Selected queries exceed the frozen remaining allowance')
        error.diagnostics = {'classification': 'task_contract', 'correctable': all(f['correctable'] for f in failures),
                             'failures': failures}
        raise error


def query_gate(conn, atom_id, requested, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return None
    usage = core_usage(conn, atom_id, round_id=round_id)
    stage = stage_usage(conn, round_id=round_id)
    require_queries(requested, query_contract(scope, usage, stage))
    return usage


def search_allowed(conn, atom_id, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return True
    usage = core_usage(conn, atom_id, round_id=round_id)
    stage = stage_usage(conn, round_id=round_id)
    return query_contract(scope, usage, stage)['blocking_reason'] is None


def evaluation_allowed(conn, atom_id, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return True
    usage = core_usage(conn, atom_id, round_id=round_id)
    return usage["queries"] >= scope["per_core"]["min_queries"] and usage["evaluations"] < scope["per_core"]["max_evaluations"]


def reserve_read(conn, atom_id, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return None
    core = core_usage(conn, atom_id, round_id=round_id)
    stage = stage_usage(conn, round_id=round_id)
    if core["reads"] >= scope["per_core"]["max_reads"]:
        raise FrameworkError("atom_evidence_read_limit", "The core has consumed its full-source read budget")
    if stage["reads"] >= scope["max_core_evidence_reads"]:
        raise FrameworkError("atom_evidence_read_limit", "The evidence stage has consumed its full-source read budget")
    return core
