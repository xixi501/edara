"""Exact report projections and source-bound conclusion audit obligations."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, row
from .science_models import ResearchConclusion


def proposed_report(decision):
    value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else decision
    params = value.get("parameters") or {}
    report = {"status": params.get("status"), "reason": value["reason"],
              "version_id": value.get("target_version"), "family_id": value.get("family_id"),
              "mandate_version": value.get("mandate_version"), "evidence_refs": value.get("evidence_refs", []),
              **{key: params.get(key, []) for key in ("limitations", "open_questions", "unresolved", "alternatives",
                 "reopen_conditions", "r5_todos", "search_dispositions")}, "scope": params.get("scope", ""),
              "idempotency_key": "projection"}
    result = ResearchConclusion.model_validate(report).model_dump(mode="json")
    result.pop("idempotency_key")
    return result


def report_locations(report):
    """Inspectable nonempty report fields, not arbitrary paths or model prose."""
    result = {}
    def visit(value, path):
        if value not in (None, "", [], {}):
            result[path] = value
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, path + "/" + key.replace("~", "~0").replace("/", "~1"))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, path + "/" + str(index))
    for key, value in report.items():
        if key not in {"mandate_version", "version_id", "family_id"}:
            visit(value, "/" + key)
    return result


def stopping_context(observation):
    mandate = observation.get("mandate") or {}
    research = observation.get("research") or {}
    scope = (research.get("topic_contract") or {}).get("payload") or {}
    return {"target_stage": mandate.get("target_stage"),
        "required_rq_ids_by_stage": scope.get("required_rq_ids_by_stage", {}),
        "stage_objects": [{"kind": v.get("kind"), "version_id": v.get("version_id"),
                           "qualification": v.get("eligibility", {}).get("qualification")} for v in research.get("artifacts", [])],
        "available_actions": observation.get("legal_actions", []),
        "budget": {key: observation.get("budget", {}).get(key) for key in
                   ("available_microusd", "outstanding_hold_microusd", "blocked")},
        "unread_uploads": [{"title": d.get("title"), "parsed": d.get("parsed"), "exists": d.get("exists")}
                           for d in observation.get("staged_documents", []) if not d.get("processed")],
        "source_reading_scope": [{"title": s.get("title"), "selected_scope_processed": s.get("processed"),
                                  "parsed_sections": s.get("section_count"),
                                  "extracted_sections": len(s.get("processed_section_ids", [])),
                                  "unextracted_sections": len(s.get("unprocessed_section_ids", []))}
                                 for s in observation.get("source_states", [])],
        "scope_note": "Selected-scope processing is not whole-paper reading; query execution is not evidence of an exhausted search. "
                      "Lack of empirical results or directly matching literature alone does not establish inability to design a grounded hypothesis. "
                      "Evaluate remaining authorized work against the target stage; do not force an Idea or a positive conclusion."}


def prior_conditions(observation):
    mandate = observation.get("mandate") or {}
    identity = mandate.get("version_id") or mandate.get("mandate_version")
    return [item for item in observation.get("problems", []) if item.get("target_type") == "conclusion"
            and item.get("mandate_version") == identity and item.get("status") != "resolved"]


def report_audit(conn, report, *, job_id):
    """Derive report conditions from the actual independent audit, never the caller."""
    if not job_id:
        return None  # Historical direct service calls have no invented audit provenance.
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    payload = json.loads((job or {}).get("payload") or "{}")
    if (job or {}).get("kind") != "policy_conclude" or not payload.get("step_id"):
        return None
    from ..research.policy import is_light
    from .light import early_research_end
    decision_value = payload.get("decision") or {}
    if (is_light(decision_value.get("review_policy_version")) or decision_value.get("parameters", {}).get("status") == "preparation_ready") and not early_research_end(decision_value):
        step = row(conn, "SELECT action_job_id,decision_json FROM policy_steps WHERE step_id=?", (payload["step_id"],))
        if not step or json.loads(step["decision_json"]) != decision_value or job.get("parent_job_id") != step["action_job_id"]:
            raise FrameworkError("conclusion_action_unbound", "The report requires its exact persisted Policy action")
        if canonical({key: value for key, value in report.items() if key != "idempotency_key"}) != canonical(proposed_report(decision_value)):
            raise FrameworkError("conclusion_report_changed", "The report differs from the saved Policy decision")
        return None
    from .requirements import verified_source
    audit_job, audit, decision, _ = verified_source(conn, job_id=job_id, step_id=payload["step_id"])
    step = row(conn, "SELECT action_job_id FROM policy_steps WHERE step_id=?", (payload["step_id"],))
    if payload.get("decision") != decision or job.get("parent_job_id") != step["action_job_id"]:
        raise FrameworkError("conclusion_audit_unbound", "The report must be submitted by this audited action's actual child job")
    expected = proposed_report(decision)
    if canonical({key: value for key, value in report.items() if key != "idempotency_key"}) != canonical(expected):
        raise FrameworkError("conclusion_report_changed", "The submitted report differs from the exact independently audited report")
    obligations, carried = [], []
    for group, destination in (("output_requirements", obligations), ("carried_limits", carried)):
        for index, condition in enumerate(audit[group]):
            if condition.get("target_type") != "conclusion":
                raise FrameworkError("audit_requirements_unbound", "This report cannot consume another object's audit condition")
            if condition.get("report_hash") != digest(expected):
                raise FrameworkError("conclusion_report_changed", "Report condition belongs to a different scientific report")
            if (group == "carried_limits" and report["status"] == "design_ready"
                    and condition["deadline"] in {"before_method", "before_proposal"}):
                raise FrameworkError("conclusion_requirements_open", "An earlier-stage obligation cannot be deferred past design_ready: " + condition["text"])
            verification = condition.get("verification")
            confirmed = bool(verification and verification.get("judgment") == "confirmed")
            destination.append({**condition, "requirement_id": "report-condition-" + digest([payload["step_id"], group, index, condition])[:24],
                "source_ref": "policy-step:" + payload["step_id"], "audit_job_id": audit_job["job_id"],
                "status": "carried" if group == "carried_limits" else "verified" if confirmed else "open"})
    if is_light(decision.get("review_policy_version")):
        return {"report_hash": digest(expected), "audit_job_id": audit_job["job_id"], "source_step_id": payload["step_id"],
                "requirements": obligations, "carried_limits": carried, "required_changes": list(audit["required_changes"]),
                "applicability": "advisory_under_light_policy", "compilation": audit.get("compilation")}
    if any(item["status"] == "open" for item in obligations):
        raise FrameworkError("conclusion_requirements_open", "Report requirements lack independent fulfillment evidence: " +
                             "; ".join(item["text"] for item in obligations if item["status"] == "open"))
    if audit["required_changes"]:
        raise FrameworkError("conclusion_requirements_open", "Approved audit still requests report changes: " + "; ".join(audit["required_changes"]))
    return {"report_hash": digest(expected), "audit_job_id": audit_job["job_id"], "source_step_id": payload["step_id"],
            "requirements": obligations, "carried_limits": carried, "compilation": audit.get("compilation")}
