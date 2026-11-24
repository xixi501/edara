"""Append-only correction of a v6 Review action-output target, not its judgment."""
from __future__ import annotations

from ..execution.read_scope import memoized_read

import json

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.operations import OperationService
from ..execution.output import processed_receipt
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

PROCESSOR = "review-output-binding-recovery/v1"
TARGET_PROTOCOL = "semantic-policy-audit/v7"


def _invalid(message):
    return FrameworkError("review_output_recovery_invalid", message)


def _origin(conn, operation_id):
    from .audit import V6_COMPILER, build_audit_packet, compile_audit
    from .model import audit_system
    from .requirements import TABLE, verified_source, review_output_values
    from ..research.service import ResearchService
    operation = OperationService(conn).get(operation_id)
    if not operation:
        raise _invalid("The original audit operation is missing")
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (operation["job_id"],))
    frozen = json.loads((job or {}).get("payload") or "{}")
    step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (frozen.get("step_id"),))
    if not step or step.get("audit_job_id") != operation["job_id"] or frozen.get("audit_protocol") != V6_COMPILER:
        raise _invalid("Only a bound original v6 audit can correct this target omission")
    decision, observation = frozen.get("decision", {}), frozen.get("observation", {})
    if decision.get("action") not in {"review_version", "review_result"} or json.loads(step["decision_json"]) != decision:
        raise _invalid("The original action must review this exact version")
    packet = build_audit_packet(decision, observation, protocol=V6_COMPILER)
    receipt = processed_receipt(conn, operation_id, job_id=job["job_id"], request={
        "system": audit_system(V6_COMPILER), "user": json.dumps(packet, ensure_ascii=False, sort_keys=True)})
    raw = receipt["result"]
    if not raw.get("output_requirements") or not any(item["target_ref"] == "action_output" for item in raw["output_requirements"]):
        raise _invalid("No original Review-output target needs reinterpretation")
    original_job, original_audit, _, _ = verified_source(conn, job_id=step["action_job_id"], step_id=step["step_id"], readonly=True)
    if original_job["job_id"] != job["job_id"]:
        raise _invalid("The original approval belongs to another audit")
    compiled = compile_audit(raw, decision, observation, protocol=TARGET_PROTOCOL).model_dump(mode="json")
    version = ResearchService(conn).get_version(decision["target_version"])
    if not version:
        raise _invalid("The exact reviewed version is missing")
    values = review_output_values(compiled, decision, step["step_id"], version["kind"])
    redirected = []
    for value in values:
        old = row(conn, f"SELECT * FROM {TABLE} WHERE requirement_id=?", (value["requirement_id"],)) if has_table(conn, TABLE) else None
        if not old or old["kind"] == "review_output":
            continue
        if (old["artifact_id"] != version["artifact_id"] or old["kind"] != version["kind"]
                or json.loads(old["requirement_json"]) != value or old["audit_sha256"] != digest(original_audit)
                or old["audit_job_id"] != job["job_id"] or old["step_id"] != step["step_id"]
                or any(item["requirement_id"] == value["requirement_id"] for item in version["requirements"])):
            raise _invalid("The saved artifact requirement cannot be reassigned to this Review")
        redirected.append(old)
    identity = "process-" + digest([operation_id, receipt["raw_id"], PROCESSOR])[:32]
    existing = row(conn, "SELECT result_json FROM execution_processing WHERE processing_id=?", (identity,))
    saved_result = json.loads(existing["result_json"]) if existing else None
    failure = saved_result["original_step_result"] if saved_result else {
        "status": step["status"], "error": step.get("error"), "result_json": step.get("result_json")}
    result = {"operation_id": operation_id, "request_hash": receipt["request_hash"], "raw_hash": receipt["raw_hash"],
              "step_id": step["step_id"], "version_id": version["version_id"], "artifact_id": version["artifact_id"],
              "original_audit_hash": digest(original_audit), "audit": compiled, "requirements": values,
              "redirected_rows": redirected, "original_step_result": failure}
    return {"receipt": receipt, "proof": {"processing_id": identity, "request_hash": receipt["request_hash"],
            "raw_id": receipt["raw_id"]}, "result": result, "step": step, "decision": decision, "observation": observation}


def _request(origin):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "result_hash": digest(origin["result"])}


def _preview(origin, saved):
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "status": "ready",
            "recovery_kind": "review_output_binding", "existing_processing": bool(saved),
            "target_version": origin["result"]["version_id"], "requirements": origin["result"]["requirements"],
            "redirected_requirement_ids": [item["requirement_id"] for item in origin["result"]["redirected_rows"]],
            "model_calls_required_for_recovery": 0, "scientific_requirements_fulfilled": False,
            "publication_allowed": False, "allowed_actions": [] if saved else ["apply_local_recovery"]}


def _saved(conn, origin):
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if saved:
        if (saved["operation_id"] != origin["receipt"]["operation_id"] or saved["raw_id"] != origin["proof"]["raw_id"]
                or saved["processor_version"] != PROCESSOR or saved["status"] != "valid"
                or saved["result_json"] != canonical(origin["result"]) or saved["error_code"] != "review_output_target_evolved"):
            raise _invalid("Saved target interpretation differs from the original audit evidence")
        command = RuntimeService(conn)._command("review-output-recovery:" + origin["receipt"]["operation_id"], _request(origin))
        if command != _preview(origin, True):
            raise _invalid("The interpretation lacks its explicit recovery command")
    return saved


def preview_recovery(conn, operation_id):
    origin = _origin(conn, operation_id)
    return _preview(origin, _saved(conn, origin))


def apply_recovery(conn, operation_id, *, job_id):
    from .conclusion_recovery import _reconciliation_consumer
    with transaction(conn):
        origin = _origin(conn, operation_id)
        if not _reconciliation_consumer(conn, job_id, origin):
            raise _invalid("An explicit saved-raw reconciliation command is required")
        context = require_job(conn, job_id, publish=True)
        saved = _saved(conn, origin)
        OperationService(conn).process_saved(operation_id, job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (origin["proof"]["processing_id"],
                operation_id, origin["proof"]["raw_id"], PROCESSOR, "valid", canonical(origin["result"]),
                "review_output_target_evolved", None, now()))
            RuntimeService(conn)._receipt("review-output-recovery:" + operation_id, _request(origin),
                "review_output_recovery", context["execution_id"], _preview(origin, True))
        return _preview(origin, True)


def _recoveries(conn):
    if not has_table(conn, "execution_processing"):
        return []
    return rows(conn, "SELECT operation_id FROM execution_processing WHERE processor_version=? ORDER BY rowid", (PROCESSOR,))


@memoized_read
def _verified(conn, operation_id):
    origin = _origin(conn, operation_id)
    if not _saved(conn, origin):
        raise _invalid("The reinterpretation has not been persisted")
    return origin


def redirected_requirements(conn, *, artifact_id):
    result = set()
    for item in _recoveries(conn):
        value = _verified(conn, item["operation_id"])["result"]
        if value["artifact_id"] == artifact_id:
            result.update(row["requirement_id"] for row in value["redirected_rows"])
    return result


def recovered_review_outputs(conn, version_id):
    result = []
    for item in _recoveries(conn):
        value = _verified(conn, item["operation_id"])["result"]
        if value["version_id"] == version_id:
            result.extend(value["requirements"])
    return result


def effective_audit(conn, step_id, original):
    for item in _recoveries(conn):
        value = _verified(conn, item["operation_id"])["result"]
        if value["step_id"] == step_id:
            if digest(original) != value["original_audit_hash"]:
                raise _invalid("The consumer replaced the approved original audit")
            return value["audit"]
    return original


def verified_audit(conn, operation_id, *, decision, observation, job_id=None):
    if not has_table(conn, "execution_processing") or not row(conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?", (operation_id, PROCESSOR)):
        return None
    origin = _verified(conn, operation_id)
    supplied = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else decision
    supplied_observation = dict(observation)
    protocol = supplied_observation.pop("audit_protocol", "semantic-policy-audit/v6")
    frozen_observation = dict(origin["observation"])
    frozen_observation.pop("audit_protocol", None)
    if supplied != origin["decision"] or protocol != "semantic-policy-audit/v6" or supplied_observation != frozen_observation:
        raise _invalid("The consumer cannot change the recovered Review task")
    if job_id:
        OperationService(conn).verify_receipt(operation_id, job_id)
    from .models import AuditDecision
    return AuditDecision.model_validate(origin["result"]["audit"])


def pending_review_recovery(conn, step):
    if step.get('status') != 'done':
        return False
    result = json.loads(step.get('result_json') or '{}')
    if unfinished_review(result):
        from ..research.reviews import get_bundle
        from ..research.service import ResearchService
        from ..execution.shape_recovery import preview
        original = row(conn, 'SELECT * FROM policy_steps WHERE step_id=?', (step['step_id'],))
        decision = json.loads(original['decision_json']) if original else {}
        bundle = get_bundle(conn, result.get('bundle_id'))
        if (decision.get('action') not in {'review_version', 'review_result'} or not bundle
                or bundle['binding']['version_id'] != decision.get('target_version')
                or not row(conn, 'SELECT 1 FROM policy_science_admissions WHERE job_id=?', (original['action_job_id'],))
                or bundle['binding'] != ResearchService(conn).review_binding(decision['target_version'])):
            return False
        if bundle['attempts'] and all(a['status'] == 'complete' for a in bundle['attempts']):
            return True  # A crash after R1 publication still needs the original consumer.
        from ..research.reviews import evaluate_bundle
        if evaluate_bundle(conn, bundle['bundle_id']).get('review_completed'):
            return True
        for attempt in bundle['attempts']:
            if attempt['status'] == 'complete':
                continue
            for call in attempt['call_ids']:
                recovery = preview(conn, call)
                if recovery and recovery.get('status') in {'available_to_original_consumer', 'corrected_pending_consumer'} and (
                        recovery.get('consumer_valid') or recovery.get('remaining_attempts', 0) > 0 or recovery.get('existing_attempt_pending')):
                    return True
        return False
    if result.get('code') != 'audit_requirements_unbound':
        return False
    for item in _recoveries(conn):
        origin = _verified(conn, item["operation_id"])
        if origin["step"]["step_id"] == step["step_id"]:
            return True
    return False


def unfinished_review(result):
    """Transport completion does not mean the original review was consumed."""
    return isinstance(result, dict) and result.get('review_status') in {'pending', 'unavailable'}


def complete_review_recovery(conn, step, decision, result):
    """Append the original task's completion; never overwrite its pending outcome."""
    saved = row(conn, 'SELECT * FROM policy_science_outcomes WHERE step_id=?', (step['step_id'],))
    if not saved:
        return None
    original = json.loads(saved['data_json'])
    if not unfinished_review(original['result']) or unfinished_review(result):
        return None
    from ..research.reviews import get_bundle, evaluate_bundle
    from ..research.service import ResearchService
    bound = row(conn, 'SELECT * FROM policy_science_admissions WHERE job_id=? AND step_id=?',
                (step['action_job_id'], step['step_id']))
    bundle_id = original['result'].get('bundle_id')
    bundle = get_bundle(conn, bundle_id)
    target = decision.get('target_version')
    research = ResearchService(conn)
    qualification = research.eligibility(target) if target else None
    assessment = evaluate_bundle(conn, bundle_id) if bundle else None
    if (decision.get('action') not in {'review_version', 'review_result'} or not bound or not bundle
            or bound['admission_id'] != saved['admission_id']
            or json.loads(bound['data_json'])['decision'] != decision
            or result.get('bundle_id') != bundle_id or result.get('version_id') != target
            or bundle['binding'] != research.review_binding(target)
            or not bundle['attempts'] or not assessment.get('review_completed')
            or assessment['status'] in {'pending', 'unavailable'}
            or result.get('review_status') not in {assessment['status'], 'reused'}
            or result.get('eligibility') != qualification):
        raise _invalid('Review completion must consume the original admission and independently completed bundle')
    request = {'source_step_id': step['step_id'], 'source_outcome_sha256': digest(original),
               'admission_id': saved['admission_id'], 'bundle_id': bundle_id,
               'binding_sha256': digest(bundle['binding'])}
    from .science import PolicyScienceService
    resolved = PolicyScienceService(conn)._resolved_problems(research.get_version(target), original['problem_ids'])
    verified = bool(resolved and original['material_changes']['scientific_content_changed'])
    outcome = {**original, 'execution_result': 'success', 'independently_checked': bool(qualification.get('review_ids')),
               'stage_qualification': qualification, 'resolved_problem_ids': resolved,
               'research_progress': 'verified' if verified else original['research_progress'],
               'verified_evidence': [bundle_id] if verified else [], 'result': {
                   'status': 'done', 'review_status': assessment['status'], 'bundle_id': bundle_id,
                   'version_id': target, 'eligibility': qualification}}
    completion = {**request, 'review_status': assessment['status'], 'eligibility': qualification, 'outcome': outcome,
                  'scientific_acceptance': False, 'reset_recovery_count': False}
    key = 'review-consumption-completion:' + step['step_id']
    runtime = RuntimeService(conn)
    with transaction(conn):
        recorded = runtime._command(key, request)
        if recorded is None:
            context = require_job(conn, step['action_job_id'], publish=True)
            recorded = runtime._receipt(key, request, 'task_recovery_completion', context['execution_id'], completion)
    return _completed_outcome(recorded)


def _completed_outcome(receipt):
    return {**receipt['outcome'], 'recovery_completion': {k: v for k, v in receipt.items() if k != 'outcome'}}


def project_review_outcome(conn, original):
    """Keep scientific progress and stagnation counts on the original round."""
    if not unfinished_review(original.get('result')) or not has_table(conn, 'execution_commands'):
        return original
    saved = row(conn, 'SELECT * FROM execution_commands WHERE idempotency_key=? AND kind=?',
                ('review-consumption-completion:' + original['step_id'], 'task_recovery_completion'))
    if not saved:
        return original
    receipt = json.loads(saved['result_json'])
    request = {k: receipt[k] for k in ('source_step_id', 'source_outcome_sha256', 'admission_id', 'bundle_id', 'binding_sha256')}
    if (saved['request_hash'] != digest(request) or receipt['source_outcome_sha256'] != digest(original)
            or receipt['admission_id'] != original['admission_id'] or receipt['source_step_id'] != original['step_id']):
        raise _invalid('Review completion is not bound to this immutable original outcome')
    return _completed_outcome(receipt)
