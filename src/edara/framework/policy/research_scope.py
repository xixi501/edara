"""Focused new-round research budgets over existing Policy and R2 records."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.live import FocusedResearchScope
from ..execution.store import has_table, row, rows

PROTOCOL = "edara.research-scope/focused-v1"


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
    return focused(value) if value is not None else None


def from_config(config):
    value = (config or {}).get("research_scope")
    return focused(value) if value is not None else None


def parallel_workers(config, *, requested=3):
    configured = int((config or {}).get("max_parallel_tasks", requested))
    account_limits = (config or {}).get("account_limits") or {}
    concurrent = [int(value.get("concurrent", 1)) for value in account_limits.values()
                  if isinstance(value, dict) and int(value.get("concurrent", 1)) > 0]
    return max(1, min(3, configured, min(concurrent) if concurrent else configured))


def atom_limits(scope, value=None):
    from .atom_evidence import limits
    scope = focused(scope)
    core = scope["per_core"]
    return limits({
        "max_rounds": core["max_rounds"],
        "max_queries": core["max_queries"],
        "max_reads": core["max_reads"],
        "max_candidates": 3,
        "max_results_per_query": min(10, scope["max_results_per_query"]),
        "max_sections": 2,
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
                        (identity, atom_id)) if identity else []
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


def query_gate(conn, atom_id, requested, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return None
    usage = core_usage(conn, atom_id, round_id=round_id)
    stage = stage_usage(conn, round_id=round_id)
    core = scope["per_core"]
    if usage["latest_verdict"] == "needs_more" and usage["evaluations"] >= core["max_evaluations"]:
        raise FrameworkError("atom_evidence_evaluation_limit", "This core has consumed its independent evaluations")
    if usage["evaluations"] and usage["latest_verdict"] != "needs_more":
        raise FrameworkError("atom_evidence_closed", "A sufficient or gap core cannot reopen search")
    if usage["rounds"] >= core["max_rounds"]:
        raise FrameworkError("atom_evidence_core_round_limit", "The core has consumed its search rounds")
    if len(requested) > core["min_queries"]:
        raise FrameworkError("atom_evidence_round_size", "A focused core round may submit at most four queries")
    if usage["queries"] + len(requested) > core["max_queries"]:
        raise FrameworkError("atom_evidence_core_query_limit", "The core has consumed its query budget")
    if stage["queries"] + len(requested) > scope["max_core_evidence_queries"]:
        raise FrameworkError("atom_evidence_stage_query_limit", "The evidence stage has consumed its query budget")
    return usage


def search_allowed(conn, atom_id, *, round_id=None):
    scope = current(conn, round_id=round_id)
    if scope is None:
        return True
    usage = core_usage(conn, atom_id, round_id=round_id)
    stage = stage_usage(conn, round_id=round_id)
    if usage["latest_verdict"] in {"sufficient", "gap"}:
        return False
    if usage["latest_verdict"] == "needs_more" and usage["evaluations"] >= scope["per_core"]["max_evaluations"]:
        return False
    if usage["evaluations"] and usage["latest_verdict"] != "needs_more":
        return False
    if usage["queries"] >= scope["per_core"]["min_queries"] and usage["evaluations"] == 0:
        return False
    return usage["rounds"] < scope["per_core"]["max_rounds"] and usage["queries"] < scope["per_core"]["max_queries"] \
        and stage["queries"] < scope["max_core_evidence_queries"]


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
