"""Pure, loss-explicit projection of repeated Scout result packages.

Original jobs and outcomes retain full responses. Scientific artifacts, evidence,
reviews, active requirements and control/budget fields are outside this projection.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _ref(identity):
    return {"kind": "search_query", "job_id": identity, "action": "inspect", "target": identity}


def _identity(value):
    return value.get("job_id") or value.get("search_job_id")


def _refs(values):
    result = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return [_ref(value) for value in result]


def _annotate(value, *, omitted, identities=()):
    old = value.get("omitted")
    value["omitted"] = {**(old if isinstance(old, dict) else {}), **omitted}
    detail = value.setdefault("detail_refs", [])
    for reference in _refs(identities):
        if reference not in detail:
            detail.append(reference)
    return value


def _history_query(value, *, identity=None):
    """Historical copies point to the unique query directory and original job."""
    if not isinstance(value, dict):
        return value
    identity = _identity(value) or identity
    metadata = {key: item for key, item in value.items() if key in {
        "job_id", "search_job_id", "status", "partial", "work_count", "hit_count", "detail_sha256", "response_hash"}}
    if identity:
        metadata["job_id"] = identity
    return _annotate(metadata, omitted={"query": "Original query job and current query directory retain this result"}, identities=[identity])


def _query(value, *, identity=None):
    """One compact catalog entry per successful query, independent of work size."""
    if not isinstance(value, dict):
        return value
    if value.get("projection") == "query-directory/v2":
        return value
    identity = _identity(value) or identity
    result = value.get("result") if isinstance(value.get("result"), dict) else value
    summary = {key: item for key, item in value.items() if key in {
        "job_id", "search_job_id", "query", "status", "partial", "mode", "fixture", "query_key",
        "response_hash", "original_search_job_id", "policy_step_id", "contract_version", "mandate_version",
        "reused_from", "created_at", "error", "errors", "source"}}
    summary.update(projection="query-directory/v2", hit_count=len(result.get("hit_ids", [])),
                   work_count=len(result.get("works", [])))
    if isinstance(result.get("source_results"), list):
        summary["source_statuses"] = [{key: item for key, item in part.items() if key in {
            "source", "status", "error_code", "error"}} for part in result["source_results"]]
    return _annotate(summary, omitted={"works": "Use the current literature_hits directory or inspect this exact query job",
        "hit_ids": summary["hit_count"], "transport_receipts": "Saved on the original query job"}, identities=[identity])


def _result(value, *, keep_query_detail=False):
    if not isinstance(value, dict):
        return value
    fields = ["query_results"] if isinstance(value.get("query_results"), list) else ["search_history"]
    identities = [_identity(item) for field in fields for item in value.get(field, []) if isinstance(item, dict)]
    omitted = {}
    if isinstance(value.get("literature_hits"), list):
        omitted["literature_hit_count"] = len(value.pop("literature_hits"))
        omitted["literature_hits"] = "Current literature directory and exact query inspection retain source identities and bodies"
    for key in ("query_results", "search_history"):
        if isinstance(value.get(key), list):
            omitted[key + "_count"] = len(value.pop(key))
            omitted[key] = "Query directory or inspect exact query job; historical source collection remains pageable"
    if isinstance(value.get("outcome"), dict) and isinstance(value["outcome"].get("result"), dict):
        value["outcome"]["result"] = _result(value["outcome"]["result"])
    if isinstance(value.get("query_result"), dict) and not keep_query_detail:
        original = value["query_result"]
        identity = _identity(original) or _identity(value) or value.get("target")
        fingerprint = original.get("detail_sha256") or _hash(original)
        value["query_result"] = {**_history_query(original, identity=identity), "detail_sha256": fingerprint}
        _annotate(value, omitted={"query_detail": "historical detail; inspect its original query job to reopen"}, identities=[identity])
    if omitted:
        value["query_job_ids"] = list(dict.fromkeys(identity for identity in identities if identity))
        _annotate(value, omitted=omitted, identities=identities)
    return value


def _requirement_state(requirement):
    if not isinstance(requirement, dict) or requirement.get("projection") == "run-requirement-summary/v1":
        return requirement
    summary = {key: item for key, item in requirement.items()
               if key in {"required", "search_completed", "completed", "status", "blocking_reasons"}}
    identities = list(dict.fromkeys(
        _identity(search) for search in requirement.get("searches", []) if isinstance(search, dict) and _identity(search)))
    summary.update(projection="run-requirement-summary/v1", search_job_ids=identities,
                   requirement_sha256=_hash(requirement), detail_refs=_refs(identities),
                   accepted_disposition_count=len(requirement.get("accepted_dispositions", [])),
                   omitted={"search_results": "Original query jobs and the saved conclusion retain complete receipts and dispositions"})
    return summary


def _execution_result(value, execution_id):
    if not isinstance(value, dict):
        return value
    if value.get("projection") == "execution-result-summary/v1":
        return value
    state_fields = {"status", "qualification", "validation_complete", "error", "errors", "reason", "code",
                    "blocking_reasons", "empirically_validated", "handoff"}
    summary = {key: item for key, item in value.items() if key in state_fields or key.endswith(("_id", "_ids", "_version"))}
    if isinstance(value.get("run_requirements"), dict):
        summary["run_requirements"] = _requirement_state(value["run_requirements"])
    summary["projection"] = "execution-result-summary/v1"
    summary["result_sha256"] = _hash(value)
    summary["detail_refs"] = [{"kind": "execution_result", "execution_id": execution_id,
                                "result_sha256": summary["result_sha256"], "source_ref": f"execution:{execution_id}:result"}]
    summary["omitted"] = {"result": "Original execution result retains full content; active research state is shown separately"}
    return summary


def compact_observation(view):
    """Return a copy; retain the newest source-query inspect detail window.

    ``recent_steps`` is newest-first in both PolicyLoop and snapshot. Only its
    first explicit query-result inspection remains complete. Historical copies
    retain hashes and exact IDs; non-search inspect results are unchanged.
    """
    projected = deepcopy(view)
    for outcome in projected.get("outcomes", []):
        if isinstance(outcome, dict):
            outcome["result"] = _result(outcome.get("result"))
    for family in projected.get("families", []):
        if not isinstance(family, dict):
            continue
        for container in [family, family.get("progress", {})]:
            for outcome in container.get("outcomes", []):
                if isinstance(outcome, dict):
                    outcome["result"] = _result(outcome.get("result"))
    kept_query_detail = False
    for step in projected.get("recent_steps", []):
        if not isinstance(step, dict):
            continue
        value = step.get("result_json")
        encoded = isinstance(value, str)
        if encoded:
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if isinstance(value, dict):
            keep = step.get("action") == "inspect" and isinstance(value.get("query_result"), dict) and not kept_query_detail
            kept_query_detail |= keep
            value = _result(value, keep_query_detail=keep)
            step["result_json"] = json.dumps(value, ensure_ascii=False, sort_keys=True) if encoded else value
    requirements = projected.get("run_requirements")
    if isinstance(requirements, dict) and isinstance(requirements.get("searches"), list):
        requirements["searches"] = [_query(item) for item in requirements["searches"]]
    for execution in projected.get("runtime", {}).get("executions", []):
        if isinstance(execution, dict) and isinstance(execution.get("result"), dict):
            execution["result"] = _execution_result(execution["result"], execution.get("execution_id"))
    for science in [projected, projected.get("science", {})]:
        for conclusion in science.get("conclusions", []):
            if isinstance(conclusion, dict) and isinstance(conclusion.get("run_requirements"), dict):
                conclusion["run_requirements"] = _requirement_state(conclusion["run_requirements"])
    return projected


# Adapted from the archived policy_context.project_observation and immutable
# context references: current obligations stay inline; history is read by exact
# existing identities. No new memory store or model-generated summary is used.
POLICY_PROJECTION = "policy-observation/v1"
_ACTIVE_EXECUTIONS = {"queued", "running", "draining", "paused", "waiting"}
_PENDING_STATES = {"unknown", "outcome_unknown", "pending", "unavailable", "waiting", "blocked", "technical_pending", "output_blocked"}
_FINISHED_STEPS = {"done", "done_recovered", "audit_revise", "audit_reject", "stale", "dry_run", "failed", "audit_failed"}
_CURRENT_FIELDS = ("research", "candidates", "problems", "research_blockers", "requirements", "technical_pending",
                   "output_pending", "source_pending", "requests", "mandate", "focus", "run_requirements")


def _strings_in(value):
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_strings_in(item) for item in value.values())) if value else set()
    if isinstance(value, (list, tuple)):
        return set().union(*(_strings_in(item) for item in value)) if value else set()
    return set()


def _detail(kind, identity):
    return {"kind": kind, "action": "inspect", "target": identity}


def _page_reference(name):
    return {"action": "inspect", "target": "collection:" + name,
            "parameters": {"collection": name, "cursor": "0", "limit": 12}}


def _history_reference(value, *, kind, identity):
    return {"projection": POLICY_PROJECTION + "/reference", "content_sha256": _hash(value),
            "detail_refs": [_detail(kind, identity)]}


def _unresolved(value):
    """Use recorded lifecycle/obligation fields, never keywords or result polarity."""
    if not isinstance(value, dict):
        return False
    if any(value.get(field) in _PENDING_STATES for field in ("status", "execution_result", "transport_status")
           if isinstance(value.get(field), str)):
        return True
    if any(value.get(field) for field in ("unresolved", "open_requirements", "carried_limits", "required_changes")):
        return True
    if any(isinstance(item, dict) and item.get("code") in {"outcome_unknown", "output_contract_blocked", "review_call_unsettled"}
           for item in value.get("blocking_reasons", [])):
        return True
    return any(_unresolved(item) for key in ("result", "stage_qualification")
               for item in [value.get(key)] if isinstance(item, dict))


def _outcome_pinned(value, pinned):
    identity = value.get("step_id")
    if identity in pinned or "policy-step:" + str(identity) in pinned:
        return True
    # Link current heads/reviews to their historical outcome without pinning
    # every old action that merely mentioned the same still-open research RQ.
    for field in ("material_changes", "stage_qualification", "result"):
        data = value.get(field)
        if isinstance(data, dict):
            refs = {key: item for key, item in data.items() if key in {
                "version_id", "target_version", "artifact_id", "review_bundle_id", "bundle_id", "review_ids", "action_job_id"}}
            if _strings_in(refs) & pinned:
                return True
    return False


def _source_summary(value, reference):
    summary = {key: deepcopy(item) for key, item in value.items() if key not in {
        "sections", "processed_section_ids", "unprocessed_section_ids", "source_metadata", "metadata", "abstract", "text", "body", "selected_source"}}
    if isinstance(value.get("sections"), list):
        summary["section_count"] = len(value["sections"])
    for field in ("processed_section_ids", "unprocessed_section_ids"):
        if isinstance(value.get(field), list):
            summary[field + "_count"] = len(value[field])
    summary.update(projection=POLICY_PROJECTION + "/source", content_sha256=_hash(value),
                   detail_refs=[reference], omitted={"body_and_sections": "Read the exact historical step or job; current source state is listed separately"})
    return summary


def _historical_result(value, identity):
    if not isinstance(value, dict) or not identity:
        return deepcopy(value)
    result = deepcopy(value)
    reference = _detail("policy_decision", identity)
    # Only known duplicate material containers are replaced. Findings, reasons,
    # negative results, limitations and arbitrary scientific fields remain intact.
    for field in ("source_state", "before_source_state", "after_source_state", "source"):
        if isinstance(result.get(field), dict):
            result[field] = _source_summary(result[field], reference)
    for field in ("source_metadata", "selected_source", "selected_source_metadata", "review_packet", "packet", "page"):
        if isinstance(result.get(field), (dict, list)):
            result[field] = _history_reference(result[field], kind="policy_decision", identity=identity)
    if isinstance(result.get("outcome"), dict):
        outcome = result["outcome"]
        result["outcome"] = {key: deepcopy(item) for key, item in outcome.items() if key != "result"}
        result["outcome"].update(_history_reference(outcome, kind="policy_decision", identity=outcome.get("step_id") or identity))
    result.setdefault("detail_refs", [])
    if reference not in result["detail_refs"]:
        result["detail_refs"].append(reference)
    return result


def _outcome_summary(value):
    identity = value.get("step_id")
    if not identity:
        return deepcopy(value)
    result = {key: deepcopy(item) for key, item in value.items() if key != "result"}
    result["result"] = _historical_result(_result(deepcopy(value.get("result"))), identity)
    result.update(projection=POLICY_PROJECTION + "/outcome", content_sha256=_hash(value),
                  detail_refs=[_detail("policy_decision", identity)])
    return result


def _execution_summary(value):
    result = deepcopy(value)
    identity = value.get("execution_id")
    if not identity:
        return result
    for field in ("config", "command"):
        if isinstance(value.get(field), dict):
            summary = _history_reference(value[field], kind="execution", identity=identity)
            summary.update({key: deepcopy(value[field][key]) for key in (
                "kind", "mode", "protocol", "policy_protocol", "reason", "execution_id", "run_id",
                "target_stage", "search_limits", "recovery_policy") if key in value[field]})
            result[field] = summary
    # compact_observation's legacy reference is preserved for old requests;
    # the new packet advertises the actual executable inspect target instead.
    if isinstance(result.get("result"), dict):
        result["result"]["detail_refs"] = [_detail("execution", identity)]
    result["detail_refs"] = [_detail("execution", identity)]
    return result


def compact_policy_observation(view):
    """New model-only projection; never changes persisted/full science snapshots.

    Outcomes are oldest-first in science.observation. Recent steps are newest-
    first. Keep twelve recent completed outcomes, every unresolved or explicitly
    referenced outcome, all active/pending executions and two recent terminal
    executions. Keep five recent steps plus unfinished/currently referenced
    steps; the exact latest inspect result is a complete reading window.
    All omitted records remain discoverable through advertised history pages.
    """
    if view.get("model_projection", {}).get("version") == POLICY_PROJECTION:
        return deepcopy(view)
    result = compact_observation(view)
    _project_claim_bound_topic(result.get('research', {}).get('topic_contract'))
    pinned = set().union(*(_strings_in(view.get(key)) for key in _CURRENT_FIELDS))
    history = {"version": POLICY_PROJECTION, "omitted": {}, "detail_refs": []}

    outcomes, identities = [], set()
    containers = [result, *result.get("families", [])]
    containers += [family["progress"] for family in result.get("families", []) if isinstance(family.get("progress"), dict)]
    originals = [view, *view.get("families", [])]
    originals += [family["progress"] for family in view.get("families", []) if isinstance(family.get("progress"), dict)]
    for container in originals:
        for outcome in container.get("outcomes", []):
            identity = outcome.get("step_id") if isinstance(outcome, dict) else None
            if not isinstance(outcome, dict) or identity and identity in identities:
                continue
            outcomes.append(outcome)
            if identity:
                identities.add(identity)
    recent = {item.get("step_id") for item in outcomes[-12:]}
    kept = [item for item in outcomes if not item.get("step_id") or item.get("step_id") in recent
            or _outcome_pinned(item, pinned) or _unresolved(item)]
    result["outcomes"] = [_outcome_summary(item) for item in kept]
    history["omitted"]["completed_outcomes"] = len(outcomes) - len(kept)
    history["outcome_count"] = len(outcomes)
    history["detail_refs"].append(_page_reference("outcomes"))
    for container in containers[1:]:
        if "outcomes" in container:
            values = container.pop("outcomes")
            container["outcome_count"] = len(values)
            family = container.get("family_id")
            container["outcome_detail_refs"] = ([_detail("family", family)] if family and family != "topic"
                                                 else [_page_reference("outcomes")])

    executions = result.get("runtime", {}).get("executions", [])
    terminals = [entry for entry in executions if entry.get("status") not in _ACTIVE_EXECUTIONS]
    recent_terminal = {item.get("execution_id") for item in terminals[-2:]}
    kept_executions = []
    for execution in executions:
        budget = execution.get("budget", {})
        pending_money = any(budget.get(key, 0) for key in ("unknown_hold_microusd", "inflight_hold_microusd", "outstanding_hold_microusd"))
        related = {execution.get("execution_id"), *(job.get("job_id") for job in execution.get("jobs", []))}
        if (execution.get("status") in _ACTIVE_EXECUTIONS or execution.get("execution_id") in recent_terminal
                or related & pinned or pending_money or _unresolved(execution)):
            kept_executions.append(_execution_summary(execution))
    if "runtime" in result:
        result["runtime"]["executions"] = kept_executions
    history["omitted"]["terminal_executions"] = len(executions) - len(kept_executions)
    history["execution_count"] = len(executions)
    history["detail_refs"].append(_page_reference("executions"))

    for index, document in enumerate(result.get("staged_documents", [])):
        if isinstance(document, dict) and document.get("processed") is True and document.get("paper_id"):
            result["staged_documents"][index] = _source_summary(document, _detail("source", document["paper_id"]))

    pairs, inspect_found = [], False
    for index, (original, step) in enumerate(zip(view.get("recent_steps", []), result.get("recent_steps", []))):
        value = original.get("result_json") if isinstance(original, dict) else None
        try:
            value = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            value = None
        identity = (step.get("step_id") or ((value.get("outcome") or {}).get("step_id") if isinstance(value, dict) else None)) if isinstance(step, dict) else None
        latest = (not inspect_found and isinstance(step, dict) and step.get("action") == "inspect"
                  and step.get("status") in {None, "done", "done_recovered"} and isinstance(value, dict))
        inspect_found |= latest
        referenced = identity in pinned or "policy-step:" + str(identity) in pinned
        unfinished = isinstance(step, dict) and step.get("status") not in _FINISHED_STEPS
        if index < 5 or latest or referenced or unfinished:
            pairs.append((original, step, latest))
    result["recent_steps"] = [step for _, step, _ in pairs]
    history["step_count"] = len(view.get("recent_steps", []))
    history["omitted"]["historical_policy_steps"] = history["step_count"] - len(pairs)
    history["detail_refs"].append(_page_reference("policy_steps"))

    for original, step, latest_inspect in pairs:
        if not isinstance(original, dict) or not isinstance(step, dict):
            continue
        raw = original.get("result_json")
        try:
            value = json.loads(raw) if isinstance(raw, str) else deepcopy(raw)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        identity = step.get("step_id") or (value.get("outcome") or {}).get("step_id")
        if latest_inspect:
            # This is the exact requested body, not the redundant outcome copy.
            if isinstance(value.get("outcome"), dict) and identity:
                value["outcome"] = _history_reference(value["outcome"], kind="policy_decision", identity=identity)
        else:
            value = _historical_result(_result(value), identity)
        step["result_json"] = json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(raw, str) else value
        if identity:
            for field in ("decision_json", "audit_json"):
                encoded = original.get(field)
                try:
                    details = json.loads(encoded) if isinstance(encoded, str) else deepcopy(encoded)
                except ValueError:
                    continue
                if isinstance(details, dict) and field == "audit_json" and "compilation" in details:
                    details["compilation"] = _history_reference(details["compilation"], kind="policy_decision", identity=identity)
                    step[field] = json.dumps(details, ensure_ascii=False, sort_keys=True) if isinstance(encoded, str) else details
    result["model_projection"] = history
    refs = [*history["detail_refs"]]
    for outcome in result["outcomes"]:
        refs.extend(outcome.get("detail_refs", []))
    for execution in kept_executions:
        refs.extend(execution.get("detail_refs", []))
    for family in result.get("families", []):
        refs.extend(family.get("outcome_detail_refs", []))
        if isinstance(family.get("progress"), dict):
            refs.extend(family["progress"].get("outcome_detail_refs", []))
    for document in result.get("staged_documents", []):
        if isinstance(document, dict) and document.get("projection") == POLICY_PROJECTION + "/source":
            refs.extend(document["detail_refs"])
    for step in result.get("recent_steps", []):
        if isinstance(step, dict) and step.get("step_id"):
            refs.append(_detail("policy_decision", step["step_id"]))
    result["detail_refs"] = list({json.dumps(ref, sort_keys=True): ref for ref in refs}.values())
    return result


def policy_detail_refs(view):
    """Only program-generated history references, not arbitrary scientific text."""
    return compact_policy_observation(view)["detail_refs"]


DECISION_PROJECTION = "policy-observation/v2"
ATOM_DECISION_PROJECTION = "policy-observation/v3"
RESEARCH_ONLY_PROJECTION = "policy-observation/v4"
AUTHOR_HANDOFF_PROTOCOL = "author-policy-handoff/v1"
USER_RESPONSE_PROTOCOL = "research-user-response/v1"


def _fields(value, names):
    return {key: deepcopy(value[key]) for key in names if key in value} if isinstance(value, dict) else value


def _decision_outcome(value, *, author_handoff_protocol=AUTHOR_HANDOFF_PROTOCOL):
    result = _fields(value, ("step_id", "family_id", "admission_id", "execution_result", "research_progress",
        "effective_research_progress", "independently_checked", "resolved_problem_ids", "problem_ids", "material_changes"))
    body = value.get("result") or {}
    result["result"] = _fields(body, ("status", "code", "reason", "error", "version_id", "bundle_id",
        "origin_version_id", "scientific_acceptance", "executed", "not_executed", "author_result")
        + (("handoff",) if author_handoff_protocol else ()))
    result["detail_ref"] = _detail("policy_decision", value.get("step_id"))
    return result


def _author_handoffs(outcomes, current_version_ids):
    """Retain exact current-version author feedback beyond the recent window."""
    latest = {}
    for outcome in outcomes:
        body = outcome.get("result") or {}
        handoff = body.get("handoff")
        identity = body.get("version_id")
        if (body.get("status") != "needs_policy" or body.get("author_result") != "unchanged"
                or identity not in current_version_ids or not isinstance(handoff, dict)
                or handoff.get("base_version_id") != identity):
            continue
        latest[identity] = {"version_id": identity, "step_id": outcome.get("step_id"),
            "handoff": deepcopy(handoff), "result_sha256": _hash(body),
            "detail_ref": _detail("policy_decision", outcome.get("step_id"))}
    return list(latest.values())


def _project_claim_bound_topic(contract):
    from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL, design_basis
    payload = (contract or {}).get('payload', {})
    if payload.get('scope_audit_protocol') != CLAIM_BOUND_PROTOCOL:
        return
    payload['requirement_basis'] = design_basis(payload)
    payload['questions'] = [q for q in payload['questions'] if q['rq_id'] in payload['scope_rq_ids']]
    payload.pop('optional_extensions', None)
    payload.pop('validation_requirements', None)
    payload['question_requirement_reasons'] = {
        index: reason for index, reason in payload.get('question_requirement_reasons', {}).items()
        if 'rq-' + index in payload['scope_rq_ids']}


def compact_decision_observation(view, *, atom_summary=False, author_handoff_protocol=AUTHOR_HANDOFF_PROTOCOL,
                                 user_response_protocol=USER_RESPONSE_PROTOCOL):
    """Current facts once; no admissions/input snapshots or recursively copied results.

    This is a wire-only projection. Current scientific meaning, unresolved
    findings and exact detail identities remain available without changing the
    authoritative snapshot or using model-generated summaries.
    """
    if author_handoff_protocol not in {None, AUTHOR_HANDOFF_PROTOCOL}:
        raise ValueError("Unsupported author handoff projection")
    if user_response_protocol not in {None, USER_RESPONSE_PROTOCOL}:
        raise ValueError("Unsupported user response projection")
    research_only = view.get("research_scope") is not None
    projection_version = (RESEARCH_ONLY_PROJECTION if research_only else
                          ATOM_DECISION_PROJECTION if atom_summary else DECISION_PROJECTION)
    if view.get("model_projection", {}).get("version") == projection_version:
        return deepcopy(view)
    result = _fields(view, ("schema_version", "observation_id", "scientific_snapshot_token",
        "review_policy_version", "completion_target", "offer_contract_version", "mandate", "focus",
        "active_candidate_artifact_ids", "budget", "search_availability", "search_limits", "research_scope",
        "core_evidence_budget", "task_failures", "task_constraint_protocol", "recovery_guidance",
        "atom_evidence_limits", "atom_evidence_targets", "atom_evidence_needs", "search_obligations", "literature_preferences", "retained_billing_liabilities",
        "research_tree", "upstream_reopen_protocol", "round_id", "research_round", "topic_core",
        "coverage_scope", "coverage_unavailable", "research_blockers", "requests", "rejected_conclusions",
        "author_review_routing", "pending_author_reviews", "author_material_waits", "preparation_responsibility",
        "preparation_guidance", "preparation_design_tasks", "preparation_task_runtime", "preparation_tasks",
        "plan_repair_routing", "idea_portfolio"))
    if user_response_protocol:
        result["responses"] = deepcopy(view.get("responses", []))
    if research_only:
        result['atom_evidence_needs'] = [atom_research_memory(n, view) for n in view.get('atom_evidence_needs', [])]
    elif atom_summary:
        result['atom_evidence_needs'] = [atom_need_summary(n) for n in view.get('atom_evidence_needs', [])]
    research = view.get("research") or {}
    result["research"] = _fields(research, ("topic_contract", "current_selection", "selection_revision", "review_policy_version"))
    _project_claim_bound_topic(result['research'].get('topic_contract'))
    selected = (research.get("current_selection") or {}).get("version_id")
    if selected:
        for outcome in reversed(view.get("outcomes", [])):
            body = outcome.get("result") or {}
            if body.get("version_id") != selected or not body.get("promotion"):
                continue
            result["selection_explanations"] = {"version_id": selected, "step_id": outcome.get("step_id"),
                **_fields(body, ("selection_explanations", "explanatory_annotations")),
                "candidate_notes": [{"version_id": item.get("version_id"),
                    **_fields(item, ("reason", "uncertainty", "limitations", "notes")),
                    "criterion_notes": [_fields(criterion, ("criterion", "uncertainty", "limitations", "notes"))
                        for criterion in item.get("criteria", [])
                        if any(criterion.get(key) for key in ("uncertainty", "limitations", "notes"))]}
                    for item in body.get("comparison", [])],
                "detail_ref": _detail("policy_decision", outcome.get("step_id"))}
            break
    unique_evidence = {e["evidence_id"]: deepcopy(e) for e in view.get("evidence", [])}
    artifacts = []
    for original in research.get("artifacts", []):
        artifact = _fields(original, ("artifact_id", "version_id", "revision_number", "kind", "parent_version_id",
            "lineage_id", "payload", "dependencies", "topic_contract_version", "content_hash", "requirements"))
        for evidence in original.get("evidence", []):
            identity = evidence.get("evidence_id")
            if identity and identity not in unique_evidence:
                unique_evidence[identity] = deepcopy(evidence)
        artifact["evidence_refs"] = [e["evidence_id"] for e in original.get("evidence", []) if e.get("evidence_id")]
        artifact['material_dependencies'] = [
            {**_fields(m, ('kind', 'id', 'content_hash')),
             **_fields(m.get('payload', {}), ('evidence_ids', 'mechanism_ids'))}
            for m in original.get('materials', [])]
        artifact["eligibility"] = _fields(original.get("eligibility", {}), ("qualification", "transition", "review_bundle_id",
            "review_policy_version", "required_reviewer_count", "completed_reviewer_count", "review_completed",
            "blocking_reasons", "advisory_findings", "open_requirements", "carried_limits", "required_actions",
            "requirement_applicability", "novelty_status"))
        obligations = original.get('eligibility', {}).get('search_obligations')
        if obligations is not None:
            atoms = obligations.get('atoms', {})
            targets = atoms.get('targets', [])
            artifact['eligibility']['search_obligations'] = {
                **_fields(obligations, ('protocol', 'completed', 'blocking_reasons', 'dependency_paths')),
                'atoms': {**_fields(atoms, ('completed', 'unbound')),
                    'required_count': len(targets),
                    'completed_atom_ids': [t['atom_id'] for t in targets if t.get('completed')],
                    'pending_atom_ids': [t['atom_id'] for t in targets if not t.get('completed')]},
                'detail_ref': _detail('version', original['version_id'])}
        if original.get('design_repair_routing'):
            artifact['design_repair_routing'] = deepcopy(original['design_repair_routing'])
        artifact["detail_ref"] = _detail("version", original["version_id"])
        artifacts.append(artifact)
    result["research"]["artifacts"] = artifacts
    result["candidates"] = [_fields(candidate, ("artifact_id", "version_id", "active")) for candidate in view.get("candidates", [])]
    result["evidence"] = [_fields(e, ("evidence_id", "paper_id", "section_id", "kind", "claim", "quote", "payload",
        "quote_start", "quote_end", "status")) for e in unique_evidence.values()]
    result["evidence_assessments"] = [_fields(item, ("job_id", "applicable", "assessments", "problem_ids"))
                                      for item in view.get("evidence_assessments", [])]
    result["rq_evidence"] = [_fields(item, ("rq_id", "status")) | {
        "assessment_refs": list(dict.fromkeys(r["job_id"] for r in item.get("relations", []) if r.get("job_id")))}
        for item in view.get("rq_evidence", [])]
    result["problems"] = [_fields(item, ("problem_id", "family_id", "stage", "criterion", "question", "text",
        "required_action", "status", "target_type", "required_by", "source_ref", "severity", "feedback", "applicability", "blocking_current")) for item in view.get("problems", [])]
    current_version_ids = {item["version_id"] for item in artifacts}
    if author_handoff_protocol:
        result["author_handoffs"] = _author_handoffs(view.get("outcomes", []), current_version_ids)
    if result.get("author_handoffs"):
        result["author_handoff_guidance"] = (
            "These are saved author handoffs for current versions, not scientific acceptance. "
            "Resolve the reported evidence, scope or scientific-choice need through existing Policy actions "
            "before resubmitting the same work. Rewording a request does not supply missing material; "
            "do not assume an unavailable artifact is present. Preserve the original Review and authorization scope.")
    result["families"] = [_fields(item, ("family_id", "active", "counts_by_action", "accounting",
        "historical_accounting", "historical_admission_count", "auto_revision_count", "manual_version_count")) |
        {"admission_count": len(item.get("admissions", [])), "outcome_count": len(item.get("outcomes", [])),
         "version_count": len(item.get("version_ids", [])),
         "current_version_ids": [v for v in item.get("version_ids", []) if v in current_version_ids],
         "detail_ref": _detail("family", item["family_id"])} for item in view.get("families", [])]
    result["strategy_windows"] = [_fields(item, ("window_id", "family_id", "problem_ids", "status",
        "no_progress_streak", "completed_checked_rounds", "closed", "closure_reason")) for item in view.get("strategy_windows", [])]
    current_routes = {}
    for item in view.get("strategy_windows", []):
        current_routes[item.get("family_id")] = item
    for item in result["strategy_windows"]:
        latest = current_routes.get(item.get("family_id"), {})
        if item.get("window_id") == latest.get("window_id"):
            item["strategy"] = deepcopy(latest.get("strategy", {}))
    result["outcomes"] = [_decision_outcome(item, author_handoff_protocol=author_handoff_protocol)
                          for item in view.get("outcomes", [])[-3:]]
    result["recent_steps"] = []
    inspected = False
    for step in view.get("recent_steps", [])[:5]:
        item = _fields(step, ("step_id", "step", "action", "status", "action_outcome", "status_scope"))
        body = step.get("result_json") or {}
        try:
            body = json.loads(body) if isinstance(body, str) else body
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        item["result"] = _fields(body, ("status", "code", "reason", "version_id", "bundle_id", "scientific_acceptance")
                                + (("author_result", "handoff") if author_handoff_protocol else ()))
        if step.get("action") == "inspect" and step.get("status") in {"done", "done_recovered", None} and not inspected:
            inspected = True
            exact = {key: deepcopy(value) for key, value in body.items() if key != "outcome"}
            if isinstance(exact.get("page"), dict):
                page = exact["page"]
                page["items"] = [_fields(v, ("hit_id", "evidence_id", "paper_id", "section_id", "title", "claim",
                    "window_id", "family_id", "status", "step_id", "action", "execution_id", "query")) for v in page.get("items", [])]
                page["body_access"] = "Inspect an exact item for its full stored content."
            result["latest_inspection"] = exact
        result["recent_steps"].append(item)
    result["runtime"] = {"executions": [_fields(item, ("execution_id", "status", "desired_control", "pending_control",
        "worker", "budget", "inflight", "blocking_reasons", "error")) for item in view.get("runtime", {}).get("executions", [])
        if item.get("status") in _ACTIVE_EXECUTIONS or any(item.get("budget", {}).get(k, 0)
            for k in ("outstanding_hold_microusd", "unknown_hold_microusd"))]}
    result["technical_pending"] = deepcopy(view.get("technical_pending", []))
    result["source_pending"] = [_fields(item, ("status", "paper_id", "hit_id", "operation_id", "job_id", "error_code",
        "required_action", "section_ids")) for item in view.get("source_pending", [])]
    result["output_pending"] = [_fields(item, ("step_id", "action_job_id", "operation_id", "status", "required_action",
        "stale_reasons", "classification", "error_code")) | {"decision": _fields(item.get("decision", {}),
            ("action", "artifact_kind", "target_version", "parent_versions"))} for item in view.get("output_pending", [])]
    result["source_states"] = [_fields(item, ("paper_id", "title", "parsed", "processed", "section_count", "evidence_count",
        "recovery_pending", "reading_projection", "extracted_section_count", "target_relations")) |
        {"detail_ref": _detail("source", item.get("paper_id"))} for item in view.get("source_states", [])]
    result["staged_documents"] = [_fields(item, ("document_sha256", "paper_id", "title", "exists", "parsed", "processed",
        "recovery_pending")) for item in view.get("staged_documents", [])]
    pages = view.get("pagination", {})
    hit_ids = set(pages.get("literature_hits", {}).get("item_ids", []))
    hits = view.get("literature_hits", [])
    result["literature_hits"] = [_fields(item, ("hit_id", "title", "source", "year", "status", "admission_status"))
        for item in hits if item.get("hit_id") in hit_ids] if hit_ids else [_fields(item, ("hit_id", "title", "source", "year", "status", "admission_status")) for item in hits[:12]]
    result["section_directory"] = deepcopy(view.get("section_directory", []))
    result["pagination"] = deepcopy(pages)
    requirement = view.get("run_requirements") or {}
    result["run_requirements"] = _fields(requirement, ("required", "search_completed", "completed", "status",
        "blocking_reasons", "disposition_authority", "accepted_dispositions"))
    result["run_requirements"]["searches"] = [_fields(item, ("job_id", "query", "hit_count", "work_count", "partial",
        "status", "response_hash")) for item in requirement.get("searches", [])]
    for key in ("disposition_contract", "reading_projection", "query_groups", "disposition_coverage", "disposition_guidance"):
        if key in requirement:
            result["run_requirements"][key] = deepcopy(requirement[key])
    result["search_directions"] = deepcopy(view.get("search_directions", []))
    result["search_history"] = [_fields(item, ("job_id", "query", "status", "work_count", "error_code", "partial"))
                                  for item in view.get("search_history", [])]
    if research_only:
        result["technical_pending"] = [_actionable(item, (
            "code", "error_code", "status", "version_id", "job_id", "operation_id", "required_action"))
            for item in result["technical_pending"]]
        result["technical_pending"] = [item for item in result["technical_pending"]
                                        if item.get("code") or item.get("error_code") or item.get("required_action")]
        result["source_pending"] = [_actionable(item, (
            "status", "paper_id", "hit_id", "required_action", "error_code"))
            for item in result["source_pending"]]
        result["source_pending"] = [item for item in result["source_pending"]
                                     if item.get("error_code") or item.get("required_action")]
        result["output_pending"] = [_actionable(item, (
            "step_id", "status", "required_action", "classification", "error_code"))
            for item in result["output_pending"]]
        result["output_pending"] = [item for item in result["output_pending"]
                                     if item.get("error_code") or item.get("required_action")]
        for execution in result["runtime"]["executions"]:
            execution.pop("error", None)
            execution["blocking_reasons"] = [_actionable(item, ("code", "scope"))
                for item in execution.get("blocking_reasons", [])]
        result["search_history"] = [_fields(item, ("job_id", "query", "status", "work_count", "partial"))
                                    for item in result["search_history"]]
        result["recent_steps"] = []
    result["model_projection"] = {"version": projection_version,
        **({"author_handoff_protocol": author_handoff_protocol} if author_handoff_protocol else {}),
        **({"user_response_protocol": user_response_protocol} if user_response_protocol else {}),
        "full_observation_sha256": _hash(view),
        "omitted": {"duplicate_artifacts": "One authoritative research.artifacts list; candidates contain references only",
                    "family_admissions": "Historical full inputs remain on the family and original action jobs",
                    "historical_outcomes": max(0, len(view.get("outcomes", [])) - len(result["outcomes"])),
                    "terminal_executions": "Inspect the executions directory for full history"},
        "detail_refs": [_page_reference(name) for name in pages]}
    return result


def _actionable(value, fields):
    if not isinstance(value, dict):
        return value
    result = {key: deepcopy(value[key]) for key in fields if key in value and value[key] is not None}
    return result


def _need_closed(need):
    reason = need.get('stop_reason')
    return bool(
        need.get('support_gap_closed')
        or need.get('status') in {'satisfied', 'exhausted', 'closed', 'skipped'}
        or (reason and reason != 'recover_original_round')
    )


def atom_research_memory(need, view):
    """Compact scientific memory without search/provider/processing history."""
    target = need.get('target') or {}
    closed = _need_closed(need)
    result = _fields(need, ('need_id', 'rounds', 'queries', 'reads',
        'consecutive_no_progress', 'stop_reason', 'scientific_sufficiency', 'support_gap_closed'))
    result['target'] = _fields(target, ('atom_id', 'atom_sha256', 'proposition', 'mechanism',
                                        'conditions', 'measurement', 'requested_need', 'search_scope', 'limits'))
    result['projection'] = 'atom-research-memory/v1'
    result['history'] = []
    relation_coverage = None
    member = next((item for item in (view.get('topic_core') or {}).get('members', [])
                   if item.get('atom_id') == target.get('atom_id')), None)
    if member and isinstance(member.get('assessment'), dict):
        relation_coverage = deepcopy(member['assessment'].get('relation_coverage'))
    if relation_coverage is not None:
        result['relation_coverage'] = relation_coverage
    for record in need.get('history', []):
        body = record.get('result') or {}
        if not isinstance(body, dict):
            continue
        search = body.get('search') or {}
        summary = {
            'job_id': record.get('job_id'),
            'ordinal': record.get('ordinal'),
            'status': record.get('status'),
            'new_fact_count': body.get('new_fact_count', 0),
            'search_outcome': body.get('search_outcome'),
            'queries': len(search.get('query_results', [])),
            'duplicate_source_refs': body.get('duplicate_source_refs', []),
            'reused_source_refs': body.get('reused_source_refs', []),
            'detail_ref': _detail('job', record.get('job_id')),
        }
        if closed:
            summary['read_count'] = len(body.get('reads', []))
            summary['card_refs'] = [_fields(card, (
                'evidence_id', 'actual_relation', 'review_verdict', 'scientific_acceptance', 'detail_ref'))
                for card in body.get('cards', [])]
            summary['omitted'] = {'closed_need_details': 'Need is closed; inspect detail_ref for full reads and card text'}
        else:
            summary['reads'] = [{key: deepcopy(item[key]) for key in
                ('status','paper_id','source_ref','hit_id','evidence','scientific_acceptance') if key in item}
                for item in body.get('reads', [])]
            summary['cards'] = [_fields(card, (
                'evidence_id','edge_id','actual_relation','reason','conditions','measurement',
                'limitations','requested_need','source_ref','source_identity','source_family',
                'paper_id','section_id','review_id','review_verdict','independence',
                'scientific_acceptance','detail_ref')) for card in body.get('cards', [])]
        result['history'].append(summary)
    return result


def atom_need_summary(need):
    """Loss-explicit decision facts; full responses remain on original jobs."""
    if need.get('projection') == 'atom-need-decision/v1':
        return deepcopy(need)
    result = _fields(need, ('need_id', 'target', 'rounds', 'queries', 'reads',
        'consecutive_no_progress', 'stop_reason', 'pending_job_id', 'costs',
        'scientific_sufficiency', 'support_gap_closed'))
    result['projection'] = 'atom-need-decision/v1'
    result['history'] = []
    for record in need.get('history', []):
        body = record.get('result')
        if not isinstance(body, dict):
            body = json.loads(record.get('result_json') or '{}')
        summary = _fields(record, ('job_id', 'ordinal', 'status'))
        summary['result_sha256'] = _hash(body)
        summary['detail_ref'] = _detail('job', record['job_id'])
        summary['result'] = _fields(body, ('status', 'protocol', 'search_outcome',
            'new_fact_count', 'scientific_acceptance', 'scientific_sufficiency', 'support_gap_closed',
            'acquisition_failures', 'search_failures', 'unread_source_refs', 'duplicate_source_refs', 'reused_source_refs'))
        search = body.get('search') or {}
        summary['result']['search'] = _result(deepcopy(search))
        summary['result']['query_directory'] = [_query(q) for q in search.get('query_results', [])]
        summary['result']['screen'] = deepcopy(body.get('screen', {}))
        if 'evidence_target' in body:
            if body['evidence_target'] == need.get('target'):
                summary['result']['evidence_target_ref'] = need.get('need_id')
            else:
                summary['result']['evidence_target'] = deepcopy(body['evidence_target'])
                summary['result']['target_binding_mismatch'] = True
        summary['result']['reads'] = []
        for item in body.get('reads', []):
            read = _fields(item, ('status', 'paper_id', 'source_ref', 'hit_id', 'evidence',
                'evidence_ids', 'selected_section_ids', 'section_ids', 'scientific_acceptance', 'error', 'code', 'reason'))
            if isinstance(item.get('source_state'), dict):
                read['source_state'] = _source_summary(item['source_state'], _detail('source', item.get('paper_id')))
            if 'evidence_target' in item:
                if item['evidence_target'] == need.get('target'):
                    read['evidence_target_ref'] = need.get('need_id')
                else:
                    read['evidence_target'] = deepcopy(item['evidence_target'])
                    read['target_binding_mismatch'] = True
            summary['result']['reads'].append(read)
        summary['result']['cards'] = [_fields(card, ('evidence_id', 'edge_id', 'actual_relation',
            'reason', 'conditions', 'measurement', 'limitations', 'requested_need', 'need_id',
            'source_ref', 'source_identity', 'source_family', 'paper_id', 'section_id',
            'review_id', 'review_verdict', 'independence', 'scientific_acceptance', 'call_id', 'job_id', 'detail_ref')) for card in body.get('cards', [])]
        summary['omitted'] = {'query_response_bodies': 'Inspect each exact query job in query_directory',
            'source_bodies_and_quotes': 'Inspect exact source evidence; the original round job retains every response',
            'duplicate_result_json': 'Original database JSON is preserved; it is not repeated in this decision packet'}
        result['history'].append(summary)
    return result


def _trunc(text, limit=240):
    if not isinstance(text, str) or len(text) <= limit:
        return text
    return text[:limit - 3] + "..."


def _compact_v2_cards(cards, *, compact_after_core=False):
    accepted_critical, supporting, skipped_ids = [], [], []
    for card in cards:
        if not isinstance(card, dict):
            continue
        verdict = card.get("review_verdict")
        relation = card.get("actual_relation")
        # Only retain verbose text for scientifically admitted/accepted cards;
        # rejected or unreviewed items keep only their IDs/detail_refs.
        if verdict in {"rejected", "insufficient", "not_reviewed"}:
            if card.get("evidence_id"):
                skipped_ids.append(card["evidence_id"])
            continue
        is_critical = relation not in {None, "supports"}
        entry = _fields(card, ("evidence_id", "paper_id", "actual_relation", "review_verdict", "scientific_acceptance", "detail_ref"))
        if not compact_after_core or is_critical:
            if card.get("limitations"):
                entry["limitations"] = [_trunc(str(x), 90) for x in list(card["limitations"])[:1]]
            if card.get("reason"):
                entry["reason"] = _trunc(card["reason"], 100)
        (accepted_critical if is_critical else supporting).append(entry)
    support_cap = 2 if compact_after_core else 6
    kept = [*accepted_critical, *supporting[:support_cap]]
    omitted_ids = [*(c["evidence_id"] for c in supporting[support_cap:] if c.get("evidence_id")), *skipped_ids]
    return kept, omitted_ids, len(omitted_ids)


def _compact_v2_read(item):
    if not isinstance(item, dict):
        return item
    out = _fields(item, ("status", "paper_id", "source_ref", "hit_id", "scientific_acceptance", "error", "code"))
    if item.get("reason"):
        out["reason"] = _trunc(item["reason"], 160)
    if isinstance(item.get("evidence"), list):
        out["evidence_count"] = len(item["evidence"])
    elif isinstance(item.get("evidence_ids"), list):
        out["evidence_count"] = len(item["evidence_ids"])
    return out


def compact_bounded_decision_v2(projected, *, multi_paper: bool = False):
    """Apply bounded-decision/v2 (or multi-paper v3) wire compression while retaining IDs, blockers, and detail_refs."""
    result = projected
    research = result.get("research") or {}
    contract = research.get("topic_contract")
    if isinstance(contract, dict) and isinstance(contract.get("payload"), dict):
        payload = contract["payload"]
        if isinstance(payload.get("requirement_basis_inputs"), (dict, list)):
            payload["requirement_basis_inputs"] = {
                "count": len(payload["requirement_basis_inputs"]),
                "omitted": "Inspect topic_contract version for full requirement_basis_inputs",
            }
        if isinstance(payload.get("requirement_basis"), (dict, list)):
            rb = payload["requirement_basis"]
            if len(json.dumps(rb, ensure_ascii=False)) > 1000:
                payload["requirement_basis"] = {
                    "count": len(rb),
                    "keys": sorted(rb)[:12] if isinstance(rb, dict) else None,
                    "omitted": "Inspect topic_contract version for full requirement_basis",
                }
        if isinstance(payload.get("constraint_records"), list):
            compact_constraints = []
            for rec in payload["constraint_records"]:
                if not isinstance(rec, dict):
                    compact_constraints.append(_trunc(rec, 140) if isinstance(rec, str) else rec)
                    continue
                item = _fields(rec, ("constraint_id", "kind", "scope", "title", "rq_ids", "status"))
                if rec.get("summary"):
                    item["summary"] = _trunc(rec["summary"], 140)
                elif rec.get("text"):
                    item["text"] = _trunc(rec["text"], 140)
                compact_constraints.append(item)
            payload["constraint_records"] = compact_constraints

    has_downstream = any(
        isinstance(a, dict) and a.get("kind") in {"method", "proposal", "experiment_plan"}
        for a in research.get("artifacts", [])
    )
    depended_versions = {
        dep.get("version_id")
        for a in research.get("artifacts", []) if isinstance(a, dict)
        for dep in a.get("dependencies", []) if isinstance(dep, dict) and dep.get("version_id")
    }
    payload_meta_keys = (
        "title", "operator", "gap_id", "mechanism_ids", "rq_ids", "mandate_version",
        "proposal_version_id", "method_version_id", "design_contract", "plan_family", "status",
    )
    payload_preview_keys = ("hypothesis", "research_hypothesis", "mechanism", "prediction", "falsifier", "summary", "objective")
    for artifact in research.get("artifacts", []):
        if not isinstance(artifact, dict):
            continue
        elig = artifact.get("eligibility")
        is_advanced_eligible = (
            isinstance(elig, dict)
            and elig.get("qualification") == "eligible"
            and artifact.get("version_id") in depended_versions
        )
        if isinstance(elig, dict) and isinstance(elig.get("search_obligations"), dict):
            so = elig["search_obligations"]
            paths = so.get("dependency_paths")
            if isinstance(paths, list) and len(paths) > 1:
                so["dependency_paths"] = {
                    "count": len(paths),
                    "omitted": "Inspect version detail_ref for full dependency_paths",
                }
            atoms = so.get("atoms")
            if isinstance(atoms, dict):
                for key in ("completed_atom_ids", "pending_atom_ids"):
                    vals = atoms.get(key)
                    if isinstance(vals, list) and len(vals) > 4:
                        atoms[key + "_count"] = len(vals)
                        atoms[key] = vals[:4]
        if is_advanced_eligible and isinstance(elig, dict):
            elig.pop("search_obligations", None)
            elig.pop("requirement_applicability", None)
            adv = elig.get("advisory_findings")
            if isinstance(adv, list) and len(adv) > 1:
                elig["advisory_findings_count"] = len(adv)
                elig["advisory_findings"] = [_trunc(x, 100) if isinstance(x, str) else x for x in adv[:1]]
            for req_key in ("open_requirements", "carried_limits"):
                reqs_val = elig.get(req_key)
                if isinstance(reqs_val, list) and reqs_val:
                    elig[req_key + "_count"] = len(reqs_val)
                    elig[req_key] = [r.get("requirement_id") if isinstance(r, dict) else r for r in reqs_val]
        elif isinstance(elig, dict):
            adv = elig.get("advisory_findings")
            if isinstance(adv, list) and len(adv) > 2:
                elig["advisory_findings_count"] = len(adv)
                elig["advisory_findings"] = [_trunc(x, 120) if isinstance(x, str) else x for x in adv[:2]]
            for req_key in ("open_requirements", "carried_limits"):
                reqs_val = elig.get(req_key)
                if isinstance(reqs_val, list) and len(reqs_val) > (2 if is_advanced_eligible else 4):
                    elig[req_key + "_count"] = len(reqs_val)
                    elig[req_key] = [
                        _fields(r, ("requirement_id", "status", "severity", "required_by")) |
                        ({"summary": _trunc(r["summary"], 100)} if isinstance(r.get("summary"), str) else {})
                        if isinstance(r, dict) else r
                        for r in reqs_val[:(2 if is_advanced_eligible else 4)]
                    ]
        if isinstance(artifact.get("requirements"), list):
            if is_advanced_eligible and len(artifact["requirements"]) > 2:
                open_items = [r.get("requirement_id") for r in artifact["requirements"]
                              if isinstance(r, dict) and r.get("status") not in {"satisfied", "met", "closed"}]
                artifact["requirements"] = {
                    "count": len(artifact["requirements"]),
                    "open_requirement_ids": open_items,
                    "omitted": "Advanced eligible ancestor requirements; inspect detail_ref",
                }
            else:
                artifact["requirements"] = [
                    _fields(req, ("requirement_id", "kind", "status", "severity", "required_by", "source_ref")) |
                    ({k: _trunc(req[k], 120) for k in ("summary", "text", "description") if isinstance(req.get(k), str)})
                    if isinstance(req, dict) else req
                    for req in artifact["requirements"]
                ]
        apayload = artifact.get("payload")
        if isinstance(apayload, dict):
            compact_payload = _fields(apayload, payload_meta_keys)
            for key in payload_preview_keys:
                if isinstance(apayload.get(key), str):
                    compact_payload[key] = _trunc(apayload[key], 220)
            omitted_keys = sorted(k for k in apayload if k not in compact_payload)
            if omitted_keys:
                compact_payload["payload_projection"] = "compact-summary/v1"
                compact_payload["omitted_keys"] = omitted_keys
                compact_payload["omitted"] = "Inspect detail_ref for full artifact payload"
            artifact["payload"] = compact_payload

    has_artifacts = bool(research.get("artifacts"))
    compact_after_core = bool((result.get("topic_core") or {}).get("usable_for_idea") or has_artifacts)
    for need in result.get("atom_evidence_needs", []):
        if not isinstance(need, dict):
            continue
        for entry in need.get("history", []):
            if not isinstance(entry, dict):
                continue
            container = entry.get("result") if isinstance(entry.get("result"), dict) else entry
            if isinstance(container.get("reads"), list) and (len(container["reads"]) > 4 or container.get("new_fact_count", 0) > 0):
                container["read_count"] = len(container["reads"])
                container["reads"] = [_compact_v2_read(item) for item in container["reads"]]
            if isinstance(container.get("cards"), list) and container["cards"]:
                kept, omitted_ids, omitted_count = _compact_v2_cards(container["cards"], compact_after_core=compact_after_core)
                container["cards"] = kept
                if omitted_count:
                    container["omitted_card_count"] = omitted_count
                    container["omitted_card_ids"] = omitted_ids
                    container["cards_omitted"] = "Inspect job or evidence detail_ref for full cards"
            if isinstance(container.get("query_directory"), list) and len(container["query_directory"]) > 6:
                qdir = container["query_directory"]
                container["query_directory_count"] = len(qdir)
                container["query_directory"] = [*qdir[:3], *qdir[-3:]]

    so = result.get("search_obligations")
    if isinstance(so, dict):
        paths = so.get("dependency_paths")
        if isinstance(paths, list) and len(paths) > 3:
            so["dependency_paths"] = {
                "count": len(paths),
                "omitted": "Inspect artifacts or version detail_refs for full dependency_paths",
            }
        ab = so.get("author_basis")
        if isinstance(ab, dict):
            if isinstance(ab.get("dependency_paths"), list) and len(ab["dependency_paths"]) > 3:
                ab["dependency_paths"] = {"count": len(ab["dependency_paths"])}
            ev_list = ab.get("evidence")
            if isinstance(ev_list, list) and len(ev_list) > 8:
                unready = [e for e in ev_list if isinstance(e, dict) and not e.get("ready")]
                ab["evidence_count"] = len(ev_list)
                ab["evidence"] = unready[:8]
                if not unready:
                    ab["evidence_omitted"] = "All listed evidence items are ready in ready_evidence_ids"
        ts = so.get("topic_search")
        if isinstance(ts, dict) and isinstance(ts.get("searches"), list) and len(ts["searches"]) > 6:
            ts["search_count"] = len(ts["searches"])
            ts["searches"] = [
                {**_fields(s, ("job_id", "status", "hit_count", "work_count", "partial")),
                 **({"query": _trunc(s["query"], 80)} if isinstance(s.get("query"), str) else {})}
                for s in ts["searches"][:6] if isinstance(s, dict)
            ]

    tree = result.get("research_tree")
    if isinstance(tree, dict):
        for branch in tree.get("branches", []):
            if isinstance(branch, dict):
                if isinstance(branch.get("qualifications"), dict):
                    branch["qualifications"] = {
                        vid: _fields(qual, ("qualification", "review_completed", "novelty_status", "blocking_reasons", "required_actions"))
                        for vid, qual in branch["qualifications"].items()
                    }
                if isinstance(branch.get("evidence_refs"), list) and len(branch["evidence_refs"]) > 6:
                    branch["evidence_ref_count"] = len(branch["evidence_refs"])
                    branch["evidence_refs"] = branch["evidence_refs"][:6]
        events = tree.get("events")
        if isinstance(events, list) and len(events) > 6:
            tree["events_total_count"] = len(events)
            tree["events"] = [events[0], *events[-5:]]

    if isinstance(result.get("strategy_windows"), list) and len(result["strategy_windows"]) > 4:
        windows = result["strategy_windows"]
        active_or_recent = windows[-3:]
        active_ids = {w.get("window_id") for w in active_or_recent if isinstance(w, dict)}
        result["strategy_windows"] = [
            _fields(w, ("window_id", "family_id", "status", "closed", "closure_reason"))
            if isinstance(w, dict) and w.get("closed") and w.get("window_id") not in active_ids
            else w
            for w in windows
        ]

    rr = result.get("run_requirements")
    if isinstance(rr, dict) and isinstance(rr.get("searches"), list) and len(rr["searches"]) > 5:
        rr["search_count"] = len(rr["searches"])
        rr["searches"] = [
            _fields(s, ("job_id", "status", "hit_count", "work_count", "partial")) |
            ({"query": _trunc(s["query"], 80)} if isinstance(s.get("query"), str) else {})
            for s in rr["searches"][:5] if isinstance(s, dict)
        ]

    portfolio = result.get("idea_portfolio")
    if isinstance(portfolio, dict):
        if isinstance(portfolio.get("candidates"), list):
            portfolio["candidates"] = [
                _fields(c, ("version_id", "artifact_id", "lineage_id", "qualification",
                            "review_completed", "novelty_status", "repairs_used", "repair_limit"))
                for c in portfolio["candidates"]
            ]
        comp = portfolio.get("comparison")
        if has_downstream and portfolio.get("selected_candidate_valid") and isinstance(comp, dict):
            compact_comp = _fields(comp, ("protocol", "confidence"))
            if isinstance(comp.get("priority"), list):
                p_list = []
                for p in comp["priority"]:
                    if not isinstance(p, dict):
                        continue
                    item = _fields(p, ("candidate_ref", "novelty_status", "evidence_refs", "contribution_refs"))
                    if p.get("rationale"):
                        item["rationale"] = _trunc(p["rationale"], 180)
                    p_list.append(item)
                compact_comp["priority"] = p_list
            if isinstance(comp.get("pairings"), list):
                compact_comp["pairings"] = [
                    {**_fields(pair, ("left_ref", "right_ref", "relation", "left_work_refs", "right_work_refs")),
                     **({"reason": _trunc(pair["reason"], 160)} if pair.get("reason") else {})}
                    for pair in comp["pairings"] if isinstance(pair, dict)
                ]
            compact_comp["omitted"] = "Downstream candidate selected; full comparison retained in comparison receipt"
            portfolio["comparison"] = compact_comp

    if multi_paper:
        prc = result.get("plan_reopen_candidates")
        if isinstance(prc, list) and len(prc) > 12:
            compact_prc = [
                _fields(c, ("trigger_ref", "trigger_kind", "target_version", "review_bundle_id")) |
                ({"summary": _trunc(c["summary"], 80)} if isinstance(c.get("summary"), str) else {})
                for c in prc[:12] if isinstance(c, dict)
            ]
            result["plan_reopen_candidates_total_count"] = len(prc)
            result["plan_reopen_candidates"] = compact_prc
        so_mp = result.get("search_obligations")
        if isinstance(so_mp, dict):
            ab_mp = so_mp.get("author_basis")
            if isinstance(ab_mp, dict):
                ev_map = ab_mp.get("evidence")
                if isinstance(ev_map, dict) and len(ev_map) > 8:
                    unready_map = {}
                    for ek, ev_entry in ev_map.items():
                        if isinstance(ev_entry, dict) and not ev_entry.get("ready") and ev_entry.get("status") not in {"ready", "complete", "completed"}:
                            unready_map[ek] = _fields(ev_entry, ("evidence_id", "status", "ready", "blocking_reasons"))
                            if len(unready_map) >= 8:
                                break
                    ab_mp["evidence_count"] = len(ev_map)
                    ab_mp["evidence"] = unready_map
                    if not unready_map:
                        ab_mp["evidence_omitted"] = "All evidence entries ready or indexed in ready_evidence_ids"
            atoms_mp = so_mp.get("atoms")
            if isinstance(atoms_mp, dict) and isinstance(atoms_mp.get("targets"), list) and len(atoms_mp["targets"]) > 8:
                pending_t = [t for t in atoms_mp["targets"] if isinstance(t, dict) and not t.get("completed")]
                atoms_mp["target_count"] = len(atoms_mp["targets"])
                atoms_mp["targets"] = pending_t[:8]
        ev_items = result.get("evidence")
        if isinstance(ev_items, list):
            cited_eids = {
                eid
                for a in (result.get("research") or {}).get("artifacts", [])
                if isinstance(a, dict)
                for eid in (a.get("evidence_refs") or [])
            }
            prioritized = [e for e in ev_items if isinstance(e, dict) and e.get("evidence_id") in cited_eids]
            others = [e for e in ev_items if isinstance(e, dict) and e.get("evidence_id") not in cited_eids]
            kept_ev = [*prioritized, *others[-max(0, 96 - len(prioritized)):]] if len(ev_items) > 96 else list(ev_items)
            result["evidence_total_count"] = len(ev_items)
            result["evidence"] = [
                {**item, "claim": _trunc(item["claim"], 110)} if isinstance(item.get("claim"), str) else item
                for item in kept_ev
            ]
        needs_mp = result.get("atom_evidence_needs")
        if isinstance(needs_mp, list) and len(needs_mp) > 8:
            compacted_needs = []
            for n in needs_mp:
                if isinstance(n, dict) and _need_closed(n):
                    compacted_needs.append({
                        **_fields(n, ("target", "status", "closed", "completed")),
                        "history_count": len(n.get("history") or []),
                        "omitted": "Closed atom need; inspect atom_history for full trace",
                    })
                else:
                    compacted_needs.append(n)
            result["atom_evidence_needs"] = compacted_needs
    return result


def atom_history_refs(view):
    """Only the new observation format advertises these stored read targets.

    Historical frozen observations retain their original catalog and Offer IDs.
    """
    refs = {}
    for need in view.get('atom_evidence_needs', []):
        if need.get('history_format') != 'atom-evidence-history/v2':
            continue
        for record in need.get('history', []):
            identity = record.get('job_id')
            if identity:
                refs[identity] = _detail('job', identity)
            result = record.get('result') or {}
            for query in (result.get('search') or {}).get('query_results', []):
                identity = _identity(query)
                if identity:
                    refs[identity] = _detail('search', identity)
            for card in result.get('cards', []):
                identity = card.get('evidence_id')
                if identity:
                    refs[identity] = _detail('evidence', identity)
    return list(refs.values())
