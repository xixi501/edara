"""Thin P2/P3 adapters to the shared immutable research service."""
from __future__ import annotations

import json
import hashlib
import uuid

from ..domain.contracts import FrameworkError
from ..p1a.db import now
from ..research.service import ResearchService
from ..topic.contract import ensure_from_brief

_UNSET = object()


def service(db):
    value = ResearchService(db.conn)
    value.initialize()
    return value


def execution_context(db, actor: str, job_id=None):
    return {**getattr(db, "research_execution_context", {"source": "system"}),
            "actor": actor, "job_id": job_id}


def requirements(db):
    return list(getattr(db, "research_requirements", []))


def require_author_job(db, job_id, phase):
    row = db.fetchone("SELECT phase,status FROM jobs WHERE job_id=?", (job_id,))
    if row is None or row["phase"] != phase or row["status"] != "running":
        raise FrameworkError("execution_context_invalid", "Scientific authors require a running job in their stage")


def require_bound_conditions(db, version):
    bound = {item["requirement_id"]: item for item in version["requirements"]}
    if any(bound.get(item["requirement_id"]) != item for item in requirements(db)):
        raise FrameworkError("audit_conditions_unbound", "Current audit conditions require a new scientific revision")


def prepare(db, mode: str):
    value = service(db)
    if value.current_contract() is not None:
        return value
    contract = ensure_from_brief(db)
    if contract is None and mode == "fake":
        from .fake import ensure_fixture_contract
        contract = ensure_fixture_contract(db)
    if contract is None:
        raise FrameworkError("topic_contract_required", "Research requires an explicit TopicContract")
    value.register_contract(contract)
    return value


def author_contract(db):
    current = service(db).current_contract()
    if current is None:
        raise FrameworkError("topic_contract_required", "No research contract is frozen")
    payload = current["payload"]
    return {"contract_id": current["version_id"], "user_topic": payload["topic"],
            "rq_ids": [item["rq_id"] for item in payload["questions"]],
            "scope_rq_ids": payload["scope_rq_ids"],
            "research_questions": payload["questions"],
            "required_rq_ids_by_stage": payload["required_rq_ids_by_stage"],
            "user_constraints": payload["user_constraints"], "out_of_scope": payload["exclusion"]}


def valid_rq_ids(db, values):
    allowed = set(author_contract(db)["scope_rq_ids"])
    return tuple(value for value in (values or []) if value in allowed)


def freeze_artifact(db, *, artifact_id: str, kind: str, payload: dict, job_id: str | None,
                    actor: str, dependencies=(), reason="New scientific artifact", finding_ids=(),
                    changed_locations=(), expected_head=_UNSET, expected_contract=None):
    value = service(db)
    contract = value.current_contract()
    if contract is None:
        raise FrameworkError("topic_contract_required", "No active research contract")
    if expected_head is _UNSET:
        current_head = value.head(artifact_id)
        expected_head = current_head["version_id"] if current_head else None
    return value.create_version({
        "artifact_id": artifact_id, "kind": kind, "payload": payload,
        "expected_head": expected_head,
        "topic_contract_version": expected_contract or contract["version_id"],
        "dependency_version_ids": list(dependencies),
        "idempotency_key": f"{job_id or uuid.uuid4().hex}:{artifact_id}:version",
        "reason": reason, "finding_ids": list(finding_ids),
        "changed_locations": list(changed_locations),
        "execution_context": execution_context(db, actor, job_id),
        "requirements": requirements(db),
    })


def head(db, artifact_id: str):
    version = service(db).head(artifact_id)
    if version is None:
        raise FrameworkError("legacy_revalidation_required",
                             "Historical artifacts need an explicit new candidate version")
    return version


def idea_record(db, idea_id: str) -> dict:
    row = db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea_id,))
    version = head(db, idea_id)
    payload = version["payload"]
    return {**(dict(row) if row else {"idea_id": idea_id, "branch_id": idea_id}), **payload,
            "version_id": version["version_id"],
            "evidence_ids": json.dumps(payload.get("evidence_ids", [])),
            "mechanism_ids": json.dumps(payload.get("mechanism_ids", [])),
            "rq_ids": json.dumps(payload.get("rq_ids", [])),
            "experiment_json": json.dumps(payload.get("experiment") or {})}


def selected_idea(db):
    value = service(db)
    selected = value.current_selection()
    if not selected:
        raise FrameworkError("promoted_branch_missing", "No R1 candidate has been promoted")
    version = value.get_version(selected["version_id"])
    current = value.head(version["artifact_id"])
    if not current or current["version_id"] != version["version_id"]:
        raise FrameworkError("selected_candidate_stale", "The promoted revision is no longer current")
    if value.eligibility(version["version_id"])["qualification"] != "eligible":
        raise FrameworkError("selected_candidate_ineligible", "The promoted revision is no longer eligible")
    return version


def selected_method(db, *, require_eligible=True):
    parent = selected_idea(db)
    value = service(db)
    rows = db.fetchall("SELECT v.version_id FROM research_versions v JOIN research_heads h "
                       "ON h.version_id=v.version_id WHERE v.kind='method' ORDER BY v.rowid DESC")
    for row in rows:
        version = value.get_version(row["version_id"])
        if parent["version_id"] not in {item["version_id"] for item in version["dependencies"]}:
            continue
        if require_eligible and value.eligibility(version["version_id"])["qualification"] != "eligible":
            raise FrameworkError("method_ineligible", "The current Method revision has not passed its stage review")
        return version
    raise FrameworkError("method_missing", "No Method revision binds the selected candidate revision")


def stage_review_clients(db, stage, reviewers, arbiter, mode, *, author_family=None):
    """Resolve configured slots using the same frozen stage policy as R1."""
    from ..research.policy import active_policy, is_light, reviewer_count, select_reviewers, stage_policy
    policy = stage_policy(stage, active_policy(db.conn))["policy_version"]
    count = reviewer_count(stage, policy)
    if reviewers is None and mode == "fake":
        return None, None
    pool = list(reviewers or [])
    if not pool or len(pool) not in {count, 3} or (mode == "live" and not is_light(policy) and arbiter is None):
        raise FrameworkError("review_config_required", f"This stage requires {count} independent reviewers under {policy}")
    selected = select_reviewers(pool, count, author_family=author_family) if is_light(policy) else pool[:count]
    return selected, None if is_light(policy) else arbiter


def review_stage(db, version, *, reviewers=None, arbiter=None, mode="live", fixture_verdict=None,
                 job_id=None):
    from ..research.reviews import run_bundle
    require_bound_conditions(db, version)
    if mode == "fake" and reviewers is None:
        from ..research.fake import fake_reviewers
        verdict = {"accepted": "pass", "accepted_with_limits": "pass",
                   "rejected": "misaligned", "incomplete": "partial"}.get(
                       fixture_verdict, fixture_verdict or "pass")
        reviewers = fake_reviewers(db, verdict=verdict)
        arbiter = None
    reviewers, arbiter = stage_review_clients(db, version["kind"], reviewers, arbiter, mode)
    value = service(db)
    descriptors = [{"reviewer_id": item.reviewer_id, "model_family": item.model_family,
                    "config_hash": item.config_hash} for item in reviewers]
    arbiter_descriptor = ({"reviewer_id": arbiter.reviewer_id, "model_family": arbiter.model_family,
                           "config_hash": arbiter.config_hash} if arbiter else None)
    policy = value.review_policy(version["version_id"], reviewers=descriptors, arbiter=arbiter_descriptor)
    bundle = value.prepare_review({
        "version_id": version["version_id"], "expected_head": version["version_id"],
        "expected_topic_contract_version": version["topic_contract_version"],
        "idempotency_key": f"review:{version['version_id']}:{uuid.uuid4().hex}",
        "mode": mode, "budget_microusd": min(int(getattr(item.client, "budget_microusd", 0)) for item in reviewers),
        "execution_context": execution_context(db, f"{version['kind']}-review-coordinator", job_id),
    }, policy)
    result = run_bundle(db, bundle["bundle_id"], reviewers, arbiter=arbiter)
    if result.get("status") in {"pending", "unavailable"}:
        raise FrameworkError("review_unavailable", "Technical review failure requires recovery of its existing attempt")
    return {**result, "bundle_id": bundle["bundle_id"],
            "eligibility": value.eligibility(version["version_id"])}


def record_review_summary(db, version, result, *, scores=None, target_id=None, failure_verdict="insufficient"):
    """Legacy views may display this summary; it grants no R1 qualification."""
    eligible = (result["eligibility"]["qualification"] == "eligible")
    verdict = "accepted_with_limits" if eligible else failure_verdict
    target_id = target_id or version["artifact_id"]
    target_kind = {"idea": "p2_idea", "method": "p2_method", "proposal": "p3_proposal"}[version["kind"]]
    for row in db.fetchall("SELECT review_id,verdict,findings FROM reviews WHERE target_kind=? AND target_id=? "
                           "AND target_sha256=? AND reviewer='r1-derived-summary/v1'",
                           (target_kind, target_id, version["content_hash"])):
        previous_findings = json.loads(row["findings"])
        if any(item.get("code") == "r1_review_bundle" and item.get("message") == result["bundle_id"]
               for item in previous_findings):
            return {"review_id": row["review_id"], "verdict": row["verdict"], "findings": previous_findings}
    identity = json.dumps([result["bundle_id"], target_kind, target_id], ensure_ascii=False)
    review_id = "rev-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    findings = [{"code": "r1_review_bundle", "message": result["bundle_id"]}]
    findings.extend({"code": "r1_blocked", "message": str(item)} for item in
                    result["eligibility"].get("blocking_reasons", []))
    db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
               "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (review_id, "p3" if version["kind"] == "proposal" else "p2", target_kind,
                target_id, version["content_hash"], verdict, json.dumps(findings),
                "r1-derived-summary/v1", json.dumps(scores or {}), now()))
    db.conn.commit()
    stored = db.fetchone("SELECT verdict,findings FROM reviews WHERE review_id=?", (review_id,))
    return {"review_id": review_id, "verdict": stored["verdict"], "findings": json.loads(stored["findings"])}
