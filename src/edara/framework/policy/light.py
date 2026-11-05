"""Lightweight scheduling rules over existing immutable decisions and receipts."""
from __future__ import annotations

import json

from ..execution.store import canonical, digest, has_table, now, rows, transaction
from ..research.policy import is_light


def early_research_end(decision):
    return decision.get("action") == "conclude" and decision.get("parameters", {}).get("status") == "inconclusive"


def conclusion_key(operation, target, scope=None):
    # Model prose and choice of synonyms cannot create a different authorization.
    scope = scope if isinstance(scope, dict) else {}
    return digest([operation, target, {k: scope[k] for k in
        ("level", "artifact_id", "family_id", "strategy_window_id") if k in scope}])


def rejection_basis(view):
    research = view.get("research") or {}
    versions = [{"version_id": v["version_id"], "dependencies": v.get("dependencies", []),
                 "qualification": v.get("eligibility", {}).get("qualification"),
                 "binding": v.get("eligibility", {}).get("binding_fingerprint"),
                 "review_ids": v.get("eligibility", {}).get("review_ids", []),
                 "open_requirements": v.get("eligibility", {}).get("open_requirements", [])}
                for v in research.get("artifacts", [])]
    requirement = view.get("run_requirements", {})
    return digest({"policy": view.get("review_policy_version"),
        "contract": (research.get("topic_contract") or {}).get("version_id"),
        "mandate": (view.get("mandate") or {}).get("version_id"),
        "versions": sorted(versions, key=lambda v: v["version_id"]),
        "selection": research.get("current_selection"), "evidence": view.get("evidence_bindings", {}),
        "assessments": view.get("evidence_assessments", []),
        "searches": sorted({s["response_hash"] for s in requirement.get("searches", [])}),
        "dispositions": requirement.get("accepted_dispositions", [])})


def remember_rejection(conn, decision, view, code, *, step_id):
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else decision
    if value.get("action") != "conclude" or not is_light(value.get("review_policy_version")):
        return
    params = value.get("parameters") or {}
    fact = {"action_key": conclusion_key(params.get("status"), value.get("target_version"), params.get("scope")),
            "basis": rejection_basis(view), "reason_code": code, "source_step_id": step_id,
            "operation": params.get("status"), "target_version": value.get("target_version")}
    key = "action-rejection:" + digest([fact["action_key"], fact["basis"], code])
    with transaction(conn):
        conn.execute("INSERT OR IGNORE INTO policy_science_commands VALUES(?,?,?,?)",
                     (key, digest(fact), canonical(fact), now()))


def rejected_conclusions(conn, view):
    if not is_light(view.get("review_policy_version")) or not has_table(conn, "policy_science_commands"):
        return []
    basis = rejection_basis(view)
    records = rows(conn, "SELECT result_json FROM policy_science_commands WHERE idempotency_key LIKE 'action-rejection:%'")
    result = []
    for record in records:
        value = json.loads(record["result_json"])
        if value.get("basis") != basis:
            continue
        requirement = view.get("run_requirements", {})
        if (value.get("reason_code") == "run_requirements_incomplete"
                and value.get("operation") in {"proposal_reviewed", "design_ready"}
                and requirement.get("disposition_contract") == "search-dispositions/groups-v1"
                and requirement.get("search_completed")):
            # Missing report coverage is correctable under the new compiler.
            # Keep the rejection; never treat it as scientific exhaustion.
            value = {**value, "reporting_correction_required": True}
        result.append(value)
    return result


def work_available(view):
    """No new model decision is useful when only inspection/waiting remains."""
    from .offers import offers_from_view
    plan_tree = (view.get('research_tree') or {}).get('completion_target') in {'plan_reviewed','plan_delivered'}
    return any(o.enabled and (o.action not in {"inspect", "request_user_input", "focus_candidate"}
        or plan_tree and o.action == 'focus_candidate' and o.operation == 'activate_path')
        for o in offers_from_view(view))
