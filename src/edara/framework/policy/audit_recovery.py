"""Local audit representation recovery over existing R2 receipts and commands.

The original request, response, failed step and charges remain unchanged. A new
consumer may use an exact pending decision once; this module never calls a model.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.operations import OperationService
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from .audit import build_audit_packet, compile_processed_audit, recover_empty_audit, LEGACY_COMPILER
from .models import PolicyDecision

PROCESSOR = "policy-audit-empty-null/v1"


def legacy_output_contract(conn, operation_id):
    """Interpret only a stored audit packet's declared schema; never amend its request."""
    from .audit import COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER
    from ..execution.output_catalog import contract_for_call
    operation = OperationService(conn).get(operation_id)
    if not operation or operation["request"].get("output_contract"):
        return None
    call = row(conn, "SELECT kind FROM calls WHERE call_id=?", (operation_id,))
    if not call or call["kind"] != "policy_audit":
        return None
    try:
        packet = json.loads(operation["request"]["user"])
    except (KeyError, TypeError, ValueError):
        return None
    if (not isinstance(packet, dict) or packet.get("protocol") not in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER, LEGACY_COMPILER}
            or not isinstance(packet.get("output_schema"), dict)):
        return None
    return contract_for_call("policy_audit", operation["request"]["user"]).model_copy(update={"wire_version": None})


def _contract_handler(conn, operation_id):
    """Select an explicit historical contract interpretation, never a fallback."""
    operation = OperationService(conn).get(operation_id)
    if not operation:
        return None
    try:
        packet = json.loads(operation["request"].get("user", "{}"))
    except (TypeError, ValueError):
        return None
    if not isinstance(packet, dict):
        return None
    from . import plan_design_recovery, source_review_reference_recovery
    if source_review_reference_recovery.applicable(operation):
        return source_review_reference_recovery
    if plan_design_recovery.applicable(operation):
        return plan_design_recovery
    if (operation["request"].get("output_contract") or {}).get("role") == "policy_selection":
        from . import selection_note_recovery
        return selection_note_recovery
    if packet.get("protocol") == "semantic-policy-audit/v6" and packet.get("action", {}).get("action") in {"review_version", "review_result"}:
        from . import review_output_recovery
        return review_output_recovery
    if (packet.get("protocol") == "output-correction/v1"
            and (operation["request"].get("output_contract") or {}).get("role") == "output_correction"):
        from ..execution import correction_recovery
        return correction_recovery
    if packet.get("protocol") == "semantic-policy-audit/v3" and packet.get("action", {}).get("action") == "conclude":
        from . import conclusion_recovery
        return conclusion_recovery
    if packet.get("protocol") == "semantic-policy-audit/v5" and packet.get("action", {}).get("action") == "author_artifact":
        from . import audit_requirement_recovery
        return audit_requirement_recovery
    return None


def preview_output_recovery(conn, operation_id, *, legacy_contract=None):
    from ..execution.output import preview_recovery
    base = preview_recovery(conn, operation_id, legacy_contract=legacy_contract)
    handler = _contract_handler(conn, operation_id)
    from . import review_output_recovery, plan_design_recovery, source_review_reference_recovery
    if handler is None or base["status"] != "blocked" and handler not in {
            review_output_recovery, plan_design_recovery, source_review_reference_recovery}:
        return base
    try:
        recovered = handler.preview_recovery(conn, operation_id)
    except FrameworkError as error:
        return {**base, "contract_recovery_error": {"code": error.code, "message": str(error)}}
    return {**base, **recovered,
            "recovery_kind": recovered.get("recovery_kind", "conclusion_obligations")}


def apply_output_recovery(conn, operation_id, *, job_id, legacy_contract=None):
    from ..execution.output import apply_recovery
    preview = preview_output_recovery(conn, operation_id, legacy_contract=legacy_contract)
    if preview["status"] != "ready":
        raise FrameworkError("output_contract_blocked", "Original output has no verified local recovery")
    if preview.get("recovery_kind"):
        return _contract_handler(conn, operation_id).apply_recovery(conn, operation_id, job_id=job_id)
    return apply_recovery(conn, operation_id, job_id=job_id, legacy_contract=legacy_contract)


def verified_contract_audit(conn, operation_id, *, decision, observation, job_id=None):
    handler = _contract_handler(conn, operation_id)
    from . import conclusion_recovery, audit_requirement_recovery, review_output_recovery
    return handler.verified_audit(conn, operation_id, decision=decision, observation=observation, job_id=job_id) if handler in {
        conclusion_recovery, audit_requirement_recovery, review_output_recovery} else None


def audit_call(conn, job_id, decision, observation, protocol):
    from .model import audit_system
    packet = build_audit_packet(decision, observation, protocol=protocol)
    consumer, consumers = "c.job_id=?", (job_id,)
    if has_table(conn, "execution_continuations"):
        consumer += " OR EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=c.call_id AND x.job_id=?)"
        consumers += (job_id,)
    candidates = rows(conn, "SELECT c.call_id FROM calls c WHERE c.kind='policy_audit' AND c.provider='live' AND (" + consumer + ")", consumers)
    if len(candidates) != 1:
        raise FrameworkError("audit_recovery_receipt_missing", "Recovery requires exactly one original audit operation")
    return OperationService(conn).saved_result(candidates[0]["call_id"], request={
        "system": audit_system(protocol), "user": json.dumps(packet, ensure_ascii=False, sort_keys=True)})


def record_processing(conn, receipt, audit, *, source_job_id, original_error):
    """Append one deterministic interpretation; the model-json receipt is untouched."""
    identity = "process-" + digest([receipt["operation_id"], receipt["raw_id"], PROCESSOR])[:32]
    result = {"audit": audit.model_dump(mode="json"), "source_job_id": source_job_id,
              "request_hash": receipt["request_hash"], "raw_hash": receipt["raw_hash"]}
    with transaction(conn):
        prior = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (identity,))
        if prior:
            if json.loads(prior["result_json"]) != result:
                raise FrameworkError("audit_recovery_conflict", "An original audit interpretation cannot change")
        else:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)",
                (identity, receipt["operation_id"], receipt["raw_id"], PROCESSOR, "valid", canonical(result),
                 "extra_null_fields", str(original_error), now()))
    return identity


def verify_processing(conn, receipt, compiled):
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                (receipt["operation_id"], receipt["raw_id"], PROCESSOR))
    if (not saved or saved["status"] != "valid" or json.loads(saved["result_json"]) != {
            "audit": compiled.model_dump(mode="json"), "source_job_id": receipt["origin_job_id"],
            "request_hash": receipt["request_hash"], "raw_hash": receipt["raw_hash"]}):
        raise FrameworkError("audit_recovery_receipt_missing", "Recovered audit needs its immutable local processing receipt")
    return saved["processing_id"]


def _origin(conn, source_step_id):
    from .offers import offers_from_view, offer_to_decision
    step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (source_step_id,))
    if (not step or step["status"] != "audit_failed" or step.get("action_job_id") or
            step.get("audit_json") or not step.get("audit_raw_json")):
        raise FrameworkError("audit_recovery_ineligible", "Only an unexecuted, failed audit with saved raw is recoverable")
    run = row(conn, "SELECT * FROM policy_runs WHERE policy_run_id=?", (step["policy_run_id"],))
    execution = RuntimeService(conn).get_execution(run["execution_id"]) if run else None
    if not execution or execution["status"] != "failed" or execution["desired_control"] != "run":
        raise FrameworkError("audit_recovery_ineligible", "The original failed execution must not be paused or stopped by its user")
    audit_job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["audit_job_id"],))
    decision_job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],))
    decision = json.loads(step["decision_json"])
    if (not audit_job or audit_job["kind"] != "policy_audit" or audit_job["status"] != "failed" or
            not decision_job or decision_job["status"] != "done" or
            any(job["execution_id"] != run["execution_id"] for job in (audit_job, decision_job)) or
            json.loads(decision_job["result"]) != decision):
        raise FrameworkError("audit_recovery_origin_invalid", "Original decision and audit jobs are not bound to this failure")
    frozen = json.loads(audit_job["payload"])
    if (frozen.get("decision") != decision or frozen.get("step_id") != source_step_id or
            frozen.get("policy_run_id") != run["policy_run_id"]):
        raise FrameworkError("audit_recovery_origin_invalid", "Saved audit input differs from its original decision")
    offer, selection = json.loads(step["offer_json"]), json.loads(step["selection_json"])
    chosen = next((o for o in offers_from_view(json.loads(step["observation_json"])) if o.offer_id == offer["offer_id"]), None)
    if (chosen is None or chosen.model_dump(mode="json") != offer or
            offer_to_decision(offer, selection).model_dump(mode="json") != decision):
        raise FrameworkError("audit_recovery_origin_invalid", "Original frozen Offer does not compile to the saved decision")
    policy_calls = rows(conn, "SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection' AND provider='live'",
                        (decision_job["job_id"],))
    if len(policy_calls) != 1:
        raise FrameworkError("audit_recovery_origin_invalid", "Recovery needs the actual original Policy selection receipt")
    operations = OperationService(conn)
    from ..execution.output import processed_receipt, preview_recovery as preview_output
    policy_receipt = processed_receipt(conn, policy_calls[0]["call_id"])
    original_request = operations.get(policy_receipt["operation_id"])["request"]
    policy_request = json.loads(original_request["user"])
    from .selection_packet import contains_offer, verify_saved_selection
    original_job = json.loads(decision_job["payload"])
    try:
        verify_saved_selection(original_request, offers_from_view(original_job["observation"]),
                               original_job["observation"], original_job.get("repair_error"))
    except FrameworkError as error:
        raise FrameworkError("audit_recovery_origin_invalid", "Original selection request does not match its frozen inputs") from error
    if (policy_receipt["result"] != selection or
            not contains_offer(policy_request, json.loads(canonical(chosen.public())))):
        raise FrameworkError("audit_recovery_origin_invalid", "Saved selection is not the transmitted original Policy result")
    protocol = frozen.get("audit_protocol", LEGACY_COMPILER)
    receipt = audit_call(conn, audit_job["job_id"], decision, frozen["observation"], protocol)
    if receipt["result"] != json.loads(step["audit_raw_json"]):
        raise FrameworkError("audit_recovery_origin_invalid", "Saved audit projection differs from the original raw")
    contract = legacy_output_contract(conn, receipt["operation_id"])
    operation = operations.get(receipt["operation_id"])
    # Previously written empty-null proofs retain their exact historic compiler.
    # All other interpretations use the common output contract service.
    from .audit import SemanticAudit
    extras = set(receipt["result"]) - set(SemanticAudit.model_fields)
    legacy_empty = (not operation["request"].get("output_contract") and bool(extras)
                    and all(receipt["result"][key] is None for key in extras))
    if legacy_empty:
        audit = recover_empty_audit(receipt["result"], decision, frozen["observation"], protocol=protocol)
        processing_preview = None
    else:
        processing_preview = preview_output(conn, receipt["operation_id"], legacy_contract=contract)
        if processing_preview["status"] != "ready":
            from ..execution.output_contract import OutputIssue
            raise OutputIssue("Original audit output cannot be recovered locally",
                              original_error=processing_preview.get("diagnostics"))
        audit = compile_processed_audit(processing_preview, decision, frozen["observation"], protocol=protocol)
    return {"step": step, "run": run, "audit_job": audit_job, "decision_job": decision_job,
            "decision": decision, "frozen": frozen, "protocol": protocol,
            "policy_receipt": policy_receipt, "receipt": receipt, "audit": audit,
            "legacy_contract": contract, "processing_preview": processing_preview}


def preview_recovery(conn, source_step_id, *, current=None):
    from .research_observation import snapshot
    from .validator import require_valid
    origin = _origin(conn, source_step_id)
    current = current or snapshot(conn)
    old = json.loads(origin["step"]["observation_json"])
    if old["scientific_snapshot_token"] != current["scientific_snapshot_token"]:
        raise FrameworkError("audit_recovery_stale", "Scientific inputs changed; the original action cannot be continued")
    require_valid(PolicyDecision.model_validate(origin["decision"]), current, allow_new_version=True,
                  remaining_microusd=max(0, RuntimeService(conn).budget()["available_microusd"]))
    key = "policy-audit-recovery:" + source_step_id
    prior = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=?", (key,))
    return {"source_step_id": source_step_id, "source_execution_id": origin["run"]["execution_id"],
            "source_policy_run_id": origin["run"]["policy_run_id"], "mode": origin["run"]["mode"],
            "operation_id": origin["receipt"]["operation_id"], "raw_id": origin["receipt"]["raw_id"],
            "request_hash": origin["receipt"]["request_hash"], "scientific_snapshot_token": current["scientific_snapshot_token"],
            "decision_sha256": digest(origin["decision"]), "action": origin["decision"]["action"],
            "target": origin["decision"].get("target"), "audit": origin["audit"].model_dump(mode="json"),
            "output_recovery": origin["processing_preview"],
            "existing_continuation": json.loads(prior["result_json"]) if prior else None,
            "budget": RuntimeService(conn).budget(), "model_calls_required_for_recovery": 0}


def adopt_step(loop, number, source_step_id):
    """Create one new consumer step atomically, leaving the terminal origin intact."""
    conn = loop.db.conn
    with transaction(conn):
        require_job(conn, loop.execution_id, publish=True)
        view = loop._research_snapshot()
        preview = preview_recovery(conn, source_step_id, current=view)
        if (preview["source_execution_id"] != loop.config.get("engineering_predecessor_execution_id") or
                preview["mode"] != loop.mode):
            raise FrameworkError("audit_recovery_origin_invalid", "Continuation must name its original execution and mode")
        if preview["existing_continuation"]:
            receipt = preview["existing_continuation"]
            if receipt["execution_id"] != loop.execution_id:
                raise FrameworkError("audit_recovery_consumed", "This pending action already has a continuation: " + receipt["execution_id"])
            return row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (receipt["step_id"],))
        origin = _origin(conn, source_step_id)
        source = origin["step"]
        step_id = "pstep-" + digest([loop.run_id, source_step_id])[:16]
        jobs = {}
        processing = None
        for name in ("decision", "audit"):
            job_id = "job-" + digest([loop.execution_id, source_step_id, name])[:32]
            phase = "policy" if name == "decision" else "policy_audit"
            observation = (json.loads(origin["decision_job"]["payload"])["observation"]
                           if name == "decision" else origin["frozen"]["observation"])
            payload = {"policy_run_id": loop.run_id, "step_id": step_id, "observation": observation,
                       "decision": origin["decision"], "audit_protocol": origin["protocol"], "recovered_from_step": source_step_id}
            conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)", (job_id, "execution", phase, phase, "running", canonical(payload), digest(payload), 1, now(), now()))
            loop.runtime.bind_job(job_id, loop.execution_id)
            receipt = origin["policy_receipt"] if name == "decision" else origin["receipt"]
            OperationService(conn).process_saved(receipt["operation_id"], job_id=job_id)
            if name == "audit" and origin["processing_preview"] is not None:
                from ..execution.output import apply_recovery
                processed = apply_recovery(conn, receipt["operation_id"], job_id=job_id,
                                           legacy_contract=origin["legacy_contract"])
                origin["audit"] = compile_processed_audit(processed, origin["decision"], origin["frozen"]["observation"],
                                                         protocol=origin["protocol"])
                processing = processed["processing_id"]
            result = origin["decision"] if name == "decision" else origin["audit"].model_dump(mode="json")
            conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?", (canonical(result), now(), job_id))
            jobs[name] = job_id
        if processing is None:
            processing = record_processing(conn, origin["receipt"], origin["audit"],
                source_job_id=origin["audit_job"]["job_id"], original_error=source["error"])
        conn.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,observation_json,"
            "action,decision_json,status,cost_microusd,created_at,offer_json,selection_json,decision_job_id,audit_job_id,audit_json,audit_raw_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (step_id, loop.run_id, number, f"step:{number}", 0,
            source["observation_sha256"], source["observation_json"], source["action"], source["decision_json"], "audited", 0, now(),
            source["offer_json"], source["selection_json"], jobs["decision"], jobs["audit"], origin["audit"].model_dump_json(), source["audit_raw_json"]))
        request = {"source_step_id": source_step_id, "operation_id": preview["operation_id"], "request_hash": preview["request_hash"]}
        result = {**request, "execution_id": loop.execution_id, "step_id": step_id, "processing_id": processing,
                  "origin_failure": {"run_status": origin["run"]["status"], "run_error": origin["run"]["error"],
                                     "step_status": source["status"], "step_error": source["error"]}}
        loop.runtime._receipt("policy-audit-recovery:" + source_step_id, request, "policy_audit_recovery", loop.execution_id, result)
        return row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (step_id,))
