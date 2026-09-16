"""Bounded progress checks for continuous research loops."""
from __future__ import annotations

from .research_evidence_skills import (
    EVIDENCE_COVERAGE_CAPABILITY,
    EVIDENCE_GRAPH_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
    EVIDENCE_STATEMENT_CAPABILITY,
    FULLTEXT_ACQUIRE_CAPABILITY,
    PASSAGE_RANK_CAPABILITY,
    PDF_PARSE_CAPABILITY,
    QUERY_PLAN_CAPABILITY,
    SEARCH_CAPABILITY,
    SHORTLIST_VERIFY_CAPABILITY,
)


REBUILD_CAPABILITIES = frozenset({
    EVIDENCE_COVERAGE_CAPABILITY,
    EVIDENCE_GRAPH_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
    EVIDENCE_STATEMENT_CAPABILITY,
    FULLTEXT_ACQUIRE_CAPABILITY,
    PASSAGE_RANK_CAPABILITY,
    PDF_PARSE_CAPABILITY,
    QUERY_PLAN_CAPABILITY,
    SEARCH_CAPABILITY,
    SHORTLIST_VERIFY_CAPABILITY,
})


def _decision_sequence(item):
    return item['source_state_ref']['sequence']


def _query_plan_cycle_stagnated(decisions) -> bool:
    """Three complete plan-select/execute cycles without another capability."""
    if len(decisions) < 6:
        return False
    recent = decisions[-6:]
    return all(
        item['selected_action'].get('capability_id') == QUERY_PLAN_CAPABILITY
        for item in recent
    )


def query_plan_cycle_stagnated(view) -> bool:
    decisions = [
        view.read_object(ref)
        for _, ref in view.references('turn_decisions')
    ]
    decisions.sort(key=_decision_sequence)
    return _query_plan_cycle_stagnated(decisions)


def strategy_stagnated(view) -> bool:
    """Detect a plan-only recovery loop after Evidence once existed."""
    from .plan_state import read_plan

    decisions = [
        view.read_object(ref)
        for _, ref in view.references('turn_decisions')
    ]
    decisions.sort(key=_decision_sequence)
    if query_plan_cycle_stagnated(view):
        return True
    evidence = [view.read_object(ref) for _, ref in view.references('evidence')]
    if not evidence or any(item['status'] == 'active' for item in evidence):
        return False
    plan = read_plan(view)
    if plan is None:
        return False
    if any(
        node['state'] in {'ready', 'running'}
        and node['capability_id'] in REBUILD_CAPABILITIES
        for node in plan['nodes']
    ):
        return False
    recent = decisions[-3:]
    return len(recent) == 3 and all(
        item['policy_decision'] is not None
        and item['policy_decision'].get('decision_type') == 'plan_delta'
        and item['selected_action']['action_type'] == 'propose_plan_delta'
        for item in recent
    )
