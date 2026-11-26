"""Append policy applicability receipts; original review bundles remain immutable."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import row, rows, transaction
from .policy import LEGACY_POLICY, LIGHT_POLICY, PLAN_POLICY, META_KEY, POLICIES, active_policy, blocking_finding, reviewer_count, is_light, stage_policy
from .store import canonical, digest, has_table

ROUTING_KEY = "author_review_routing"
ROUTING = "author-review/v1"


def _heads(service):
    if not has_table(service.conn, "research_heads"):
        return []
    return [service.head(item[0]) for item in service.conn.execute(
        "SELECT artifact_id FROM research_heads WHERE artifact_id<>'@contract' ORDER BY artifact_id")]


def _safe(service, heads):
    from ..execution.context import current_context
    from ..execution.service import RuntimeService
    runtime = RuntimeService(service.conn)
    context = current_context(service.conn)
    if not heads and context:
        others = [v for v in runtime.executions() if v["execution_id"] != context["execution_id"]
                  and (v["inflight"] or v["status"] in {"running", "draining"})]
        if not others:
            return
    runtime.assert_quiescent(tuple(v["version_id"] for v in heads if v))


def reassess(service, bundle, *, policy_version=LIGHT_POLICY):
    """Reuse the original first slot, never pick the most favorable response."""
    from . import reviews
    version = service.get_version(bundle["binding"]["version_id"])
    if (policy_version != LIGHT_POLICY or bundle["stage"] not in {"idea", "method", "proposal"}
            or bundle["policy"].get("policy_version") != LEGACY_POLICY or not version
            or service._version_issues(version)
            or bundle["binding"] != service.review_binding(version["version_id"], policy_version=LEGACY_POLICY)
            or bundle["packet"] != service.review_packet(version["version_id"], policy_version=LEGACY_POLICY)
            or service._workspace_live() and bundle["policy"].get("mode") != "live"):
        return None
    attempts = bundle["attempts"]
    count = reviewer_count(bundle["stage"], LIGHT_POLICY)
    selected_ids = [r["reviewer_id"] for r in bundle["policy"]["reviewers"][:count]]
    selected = [next((a for a in attempts if a["role"] == "reviewer" and a["reviewer_id"] == identity), None)
                for identity in selected_ids]
    if any(a is None or a["status"] != "complete" for a in selected) or reviews._receipt_problem(service.conn, bundle, attempts):
        return None
    if any(set(a["result"]["items"]) != set(bundle["packet"]["required_criteria"]) for a in selected):
        return None
    first = selected[0]
    adapted = {**bundle, "policy": {**bundle["policy"], "policy_version": LIGHT_POLICY,
                                   "reviewers": bundle["policy"]["reviewers"][:count], "arbiter": None}}
    base = {"bundle_id": bundle["bundle_id"], "binding": bundle["binding"], "job_id": bundle["job_id"],
            "review_policy_version": LIGHT_POLICY, "required_reviewers": count, "completed_reviewers": count,
            "review_completed": True, "review_ids": [a["attempt_id"] for a in selected],
            "carried_limits": list(bundle["packet"].get("carried_limits", []))}
    for source in selected:
        for limit in source["result"].get("carried_limits", []):
            base["carried_limits"].append({"requirement_id": "rql-" + digest([source["attempt_id"], limit["text"], limit["required_by"]])[:24],
                "text": limit["text"], "required_by": limit["required_by"], "source_ref": source["attempt_id"]})
    assessment = reviews._light_assessment(adapted, selected, base)
    # Additional already-paid opinions remain evidence, even though the new
    # minimum is one. A known core objection cannot disappear during a switch.
    retained = []
    for attempt in attempts:
        if attempt["role"] != "reviewer" or attempt["status"] != "complete" or attempt["reviewer_id"] in selected_ids:
            continue
        for criterion, item in attempt["result"]["items"].items():
            if blocking_finding(bundle["stage"], criterion, item["verdict"], LIGHT_POLICY, bundle["packet"]):
                retained.append({"attempt_id": attempt["attempt_id"], "criterion": criterion, **item})
    if retained:
        assessment.update(status="needs_revision", retained_core_objections=retained,
                          blocking_reasons=sorted(set(assessment["blocking_reasons"]) | {r["criterion"] for r in retained}))
    binding = service.review_binding(version["version_id"], policy_version=LIGHT_POLICY)
    proof = {"version_id": version["version_id"], "policy_version": LIGHT_POLICY, "binding": binding,
             "source_bundle_id": bundle["bundle_id"], "source_binding_fingerprint": bundle["binding_sha256"],
             "selected_attempt_id": first["attempt_id"], "source_attempts": [
                 {"attempt_id": a["attempt_id"], "result_hash": digest(a["result"]), "call_ids": a["call_ids"]}
                 for a in attempts if a["status"] == "complete"], "assessment": assessment}
    return {**proof, "assessment_hash": digest(proof)}


def preview(service, policy_version=LIGHT_POLICY, *, author_review_routing=None, rubric_policy=None):
    if policy_version not in POLICIES:
        raise FrameworkError("review_policy_invalid", "Unknown target policy")
    heads = [v for v in _heads(service) if v]
    blockers = []
    try:
        _safe(service, heads)
    except FrameworkError as error:
        blockers.append(error.code)
    if (policy_version == PLAN_POLICY and active_policy(service.conn) != PLAN_POLICY
            and any(v["kind"] == "experiment_plan" for v in heads)):
        # This transition introduces new Plan work. Existing Plan judgments and
        # slots require a separate explicit migration, not a silent one-vote reuse.
        blockers.append("plan_policy_migration_required")
    rubric, previous_rubric, retained = None, None, []
    if rubric_policy is not None:
        from .rubrics import PROTOCOLS, STAGED_PROTOCOLS, descriptor, active
        if rubric_policy not in PROTOCOLS or not is_light(policy_version):
            raise FrameworkError('rubric_policy_invalid', 'Canonical stage rubrics require the supported explicit policy')
        rubric = descriptor(rubric_policy)
        previous_rubric = active(service.conn)
        if previous_rubric and previous_rubric['protocol'] == rubric_policy:
            blockers.append('rubric_policy_already_adopted')
        elif previous_rubric and PROTOCOLS.index(previous_rubric['protocol']) > PROTOCOLS.index(rubric_policy):
            blockers.append('rubric_policy_downgrade_forbidden')
        if rubric_policy in STAGED_PROTOCOLS:
            # An explicit new scientific contract does not need to buy repairs
            # for the retired contract. It must retain every paid response and
            # liability and cannot abandon an unknown/in-flight operation.
            from ..execution.operations import OperationService
            if OperationService.unresolved_operations(service.conn, include_not_sent=True):
                blockers.append('rubric_policy_unresolved_operations')
        from .reviews import get_bundle, evaluate_bundle
        for saved in rows(service.conn, 'SELECT bundle_id FROM research_review_bundles ORDER BY rowid') if has_table(service.conn, 'research_review_bundles') else []:
            bundle = get_bundle(service.conn, saved['bundle_id'])
            if bundle['binding']['version_id'] not in {v['version_id'] for v in heads} or not bundle['attempts']:
                continue
            if rubric_policy in STAGED_PROTOCOLS:
                if any(a['status'] == 'reserved' for a in bundle['attempts']):
                    blockers.append('original_review_attempt_unsettled')
                retained.append({'bundle_id': bundle['bundle_id'], 'binding_sha256': bundle['binding_sha256'],
                    'attempts': [{'attempt_id': a['attempt_id'], 'status': a['status'],
                        'raw_sha256': digest(a['raw_json']), 'result_sha256': digest(a['result']),
                        'call_ids': a['call_ids']} for a in bundle['attempts']],
                    'disposition': 'historical_only_new_bound_review_required'})
            elif not evaluate_bundle(service.conn, bundle['bundle_id']).get('review_completed'):
                blockers.append('original_review_recovery_required')
    assessments = []
    if rubric is None and is_light(policy_version) and has_table(service.conn, "research_review_bundles"):
        from .reviews import get_bundle
        considered = set()
        for item in rows(service.conn, "SELECT bundle_id FROM research_review_bundles ORDER BY rowid"):
            bundle = get_bundle(service.conn, item["bundle_id"])
            target = bundle["binding"]["version_id"]
            if target in considered or target not in {v["version_id"] for v in heads}:
                continue
            if (policy_version == PLAN_POLICY and
                    stage_policy(bundle["stage"], active_policy(service.conn))["policy_version"] ==
                    stage_policy(bundle["stage"], policy_version)["policy_version"]):
                continue
            if bundle["policy"].get("policy_version") == LEGACY_POLICY and bundle["stage"] in {"idea", "method", "proposal"}:
                # Choose the first matching frozen bundle before looking at its
                # opinion, so a later successful bundle cannot be cherry-picked.
                if bundle["binding"] != service.review_binding(target, policy_version=LEGACY_POLICY):
                    continue
                considered.add(target)
                value = reassess(service, bundle)
                assessments.append(value or {"version_id": target, "source_bundle_id": bundle["bundle_id"],
                    "status": "recovery_required", "blocking_reasons": ["first_reviewer_not_valid"]})
    body = {"schema_version": "research-review-policy-transition/v1", "policy_version": policy_version,
            "previous_policy_version": active_policy(service.conn),
            "topic_contract_version": (service.current_contract() or {}).get("version_id"),
            "selection_revision": service.selection_revision(),
            "head_bindings": {v["artifact_id"]: {"version_id": v["version_id"], "content_hash": v["content_hash"]} for v in heads},
            "assessments": assessments, "applicable": not blockers, "status": "blocked" if blockers else "ready",
            "blocking_reasons": blockers, "model_calls_required": 0, "cost_microusd": 0}
    if rubric is not None:
        from ..policy.research_rounds import scope_id
        body.update(rubric_policy=rubric, rubric_round_id=scope_id(service.conn),
                    rubric_reassessment='New bound reviews required; old opinions are retained without inferred rubric judgments.')
        if rubric_policy in STAGED_PROTOCOLS:
            body.update(previous_rubric_policy=previous_rubric, retained_reviews=retained,
                        requires_new_bound_reviews=True)
    if author_review_routing is not None:
        if author_review_routing != ROUTING or not is_light(policy_version):
            raise FrameworkError("review_policy_invalid", "Unsupported author-to-review routing policy")
        saved_routing = row(service.conn, "SELECT value FROM meta WHERE key=?", (ROUTING_KEY,)) if has_table(service.conn, "meta") else None
        prev_routing = ROUTING if (is_light(active_policy(service.conn)) and saved_routing and saved_routing["value"] == ROUTING) else None
        body["author_review_routing"] = ROUTING
        body["previous_author_review_routing"] = prev_routing
        body["pending_author_reviews"] = []
    return {**body, "preview_id": digest(body)}


def apply(service, provided, *, idempotency_key, execution_context):
    service._require_schema()
    context = service._context(execution_context)
    command = {"preview": provided, "execution_context": context.model_dump(mode="json")}
    with transaction(service.conn):
        replay = service._replay(idempotency_key, command)
        if replay is not None:
            return replay
        if provided.get('rubric_policy') and context.source not in {'human','cli','test'}:
            raise FrameworkError('rubric_policy_authorization_required', 'Canonical rubric adoption requires an explicit human policy action')
        fresh = preview(service, provided.get("policy_version"), author_review_routing=provided.get("author_review_routing"),
                        rubric_policy=(provided.get('rubric_policy') or {}).get('protocol'))
        if fresh != provided:
            raise FrameworkError("stale_snapshot", "Review policy preview changed")
        if not fresh["applicable"]:
            raise FrameworkError("review_policy_change_blocked", canonical(fresh["blocking_reasons"]))
        job, owned = service._job(context, "research_policy_change", "research", command)
        service.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (META_KEY, fresh["policy_version"]))
        if fresh.get("author_review_routing"):
            service.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (ROUTING_KEY, fresh["author_review_routing"]))
        result = {**fresh, "status": "applied", "job_id": job, "idempotency_key": idempotency_key}
        service._event("research_review_policy_changed", fresh["policy_version"], result)
        service._finish(job, owned, result)
        service._receipt(idempotency_key, command, "review_policy_change", job, result)
        return result


def compatible_assessment(service, version, binding):
    if not has_table(service.conn, "research_commands"):
        return None
    from .reviews import get_bundle
    for command in rows(service.conn, "SELECT idempotency_key,result_json FROM research_commands WHERE kind='review_policy_change' ORDER BY rowid DESC"):
        result = json.loads(command["result_json"])
        for saved in result.get("assessments", []):
            if saved.get("version_id") != version["version_id"] or saved.get("binding") != binding:
                continue
            bundle = get_bundle(service.conn, saved["source_bundle_id"])
            fresh = reassess(service, bundle) if bundle else None
            if fresh is None or fresh != saved:
                return None
            return {"bundle": bundle, "assessment": fresh["assessment"],
                    "receipt": {"idempotency_key": command["idempotency_key"], "assessment_hash": fresh["assessment_hash"]}}
    return None


def pending_original(service, version):
    """An already-paid frozen review cannot be replaced by changing policy."""
    if not has_table(service.conn, "research_review_bundles"):
        return None
    from .reviews import get_bundle
    candidates = rows(service.conn, "SELECT bundle_id FROM research_review_bundles WHERE "
        "json_extract(binding_json,'$.version_id')=? AND json_extract(binding_json,'$.policy_version')=? ORDER BY rowid",
        (version['version_id'], LEGACY_POLICY))
    if not candidates:
        return None
    expected = service.review_binding(version["version_id"], policy_version=LEGACY_POLICY)
    for item in candidates:
        bundle = get_bundle(service.conn, item["bundle_id"])
        if bundle["binding"] != expected:
            continue
        if bundle["attempts"]:
            return bundle
        return None
    return None
