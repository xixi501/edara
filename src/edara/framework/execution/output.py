"""Append-only interpretation of original model receipts, never scientific approval.

Operations, costs, continuations and commands remain in R2. This service does
not acquire credentials, send requests, or mutate the original response.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from .operations import OperationService
from .output_contract import OutputContract, OutputIssue, decode_output, strict_equal
from .output_wire import PROCESSING_VERSION
from .read_scope import scoped_read, memoized_read
from .store import canonical, digest, now, row, rows, has_table, transaction


def _contract(operation, legacy_contract=None):
    frozen = operation["request"].get("output_contract")
    if frozen:
        if legacy_contract is not None and OutputContract.model_validate(legacy_contract) != OutputContract.model_validate(frozen):
            raise FrameworkError("output_contract_conflict", "A saved output contract cannot be replaced")
        return OutputContract.model_validate(frozen)
    return OutputContract.model_validate(legacy_contract) if legacy_contract is not None else None


def processor(contract, value=None):
    suffix = ":" + value["recovery_protocol"] if value and value.get("recovery_protocol") else ""
    return PROCESSING_VERSION + suffix + ":" + digest(contract.model_dump(mode="json", by_alias=True))


def _issue(diagnostics):
    return OutputIssue(diagnostics.get("final_reason") or "Original model output is blocked",
        classification=diagnostics.get("classification", "schema"),
        original_error=diagnostics.get("original_error"),
        recovery_attempts=diagnostics.get("recovery_attempts", []),
        final_reason=diagnostics.get("final_reason"))


def _proof(conn, operation_id, job_id=None, request=None):
    operations = OperationService(conn)
    return (operations.verify_receipt(operation_id, job_id, request) if job_id else
            operations.saved_result(operation_id, request=request))


def _decode_proof(proof, contract, request=None):
    try:
        value = decode_output(proof["result"], contract)
    except OutputIssue as error:
        from .output_projection import recover_projection
        value = recover_projection(proof["result"], contract, request)
        if value is None:
            raise
        value["original_error"] = error.diagnostics["original_error"]
    recovery = proof.get("json_recovery")
    if recovery:
        kind = {"json-redundant-closures/v1": "json_redundant_closures",
                "json-fenced-object-notes/v1": "json_fenced_object_notes",
                "json-open-fenced-object/v1": "json_open_fenced_object",
                "json-schema-field-header/v1": "json_schema_field_header",
                "json-empty-members/v1": "json_empty_members",
                "json-identical-members/v1": "json_identical_members",
                "json-literal-syntax/v1": "json_literal_syntax",
                "json-composed-syntax/v1": "json_composed_syntax"}.get(recovery["syntax"].get("rule_version"), "json_single_closure")
        value = {**value, "changes": [{"kind": kind, **recovery["syntax"]}, *value["changes"]],
                 "original_error": value.get("original_error") or recovery["original_error"]}
        if "unconsumed_text" in recovery["syntax"]:
            value['metadata'] = {**value['metadata'], 'unconsumed_text': recovery['syntax']['unconsumed_text']}
    return value


def preview_recovery(conn, operation_id, *, legacy_contract=None):
    from .correction import correction_preview
    value = _preview_recovery(conn, operation_id, legacy_contract=legacy_contract)
    operation = OperationService(conn).get(operation_id)
    from .model_recovery import state
    transport = state(conn, operation) if operation and not operation['profile'].get('effect_type') else None
    return {**value, "correction": correction_preview(conn, operation_id), 'transport_recovery': transport}


def _preview_recovery(conn, operation_id, *, legacy_contract=None):
    """Pure read. No initialization, settlement, continuation or model call."""
    operation = OperationService(conn).get(operation_id)
    if not operation:
        raise FrameworkError("operation_missing", "No original output operation exists")
    if operation["profile"].get("effect_type"):
        return {"operation_id": operation_id, "status": "not_applicable", "allowed_actions": [],
                "diagnostics": None, "processing_id": None, "contract": None}
    contract = _contract(operation, legacy_contract)
    base = {"operation_id": operation_id, "request_hash": operation["request_hash"],
            "processing_id": None, "allowed_actions": [], "diagnostics": None,
            "contract": contract.model_dump(mode="json", by_alias=True) if contract else None}
    if contract is None:
        return {**base, "status": "legacy_unbound"}
    try:
        try:
            proof = _proof(conn, operation_id)
        except FrameworkError as error:
            if error.code != "operation_not_processed":
                raise
            if operation.get("transport_status") == "outcome_unknown":
                raise FrameworkError("outcome_unknown", "The original operation has no confirmed complete response") from error
            original = operation.get("original_processing")
            if not original or original.get("error_code") != "model_json_shape":
                raise
            proof = OperationService(conn).preview_json_recovery(operation_id)
        value = _decode_proof(proof, contract, operation["request"])
    except OutputIssue as error:
        return {**base, "status": "blocked", "diagnostics": error.diagnostics}
    except FrameworkError as error:
        # An unknown transport is not a formatting problem and cannot be retried here.
        return {**base, "status": "blocked", "diagnostics": {
            "classification": ("representation" if error.code.startswith("json_recovery_") else
                               "transport" if error.code in {"outcome_unknown", "operation_not_received"} else "receipt"),
            "original_error": {"code": error.code, "message": str(error)},
            "recovery_attempts": [], "final_reason": str(error)}}
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                (operation_id, proof["raw_id"], processor(contract, value)))
    if saved:
        _verify_saved(saved, proof, contract, value)
    return {**base, **proof, "json_processing_id": proof["processing_id"],
            "processing_id": saved["processing_id"] if saved else None, "status": "ready",
            "result": value["payload"], "raw_result": proof["result"], "metadata": value["metadata"],
            "changes": value["changes"], "diagnostics": value.get("original_error"),
            "recovery_protocol": value.get("recovery_protocol"),
            "allowed_actions": [] if saved else ["apply_local_recovery"]}


def _result(proof, contract, value):
    return {"payload": value["payload"], "metadata": value["metadata"], "changes": value["changes"],
            "original_error": value.get("original_error"), "request_hash": proof["request_hash"],
            "raw_hash": proof["raw_hash"], "contract": contract.model_dump(mode="json", by_alias=True),
            **({"json_recovery": proof["json_recovery"]} if proof.get("json_recovery") else {}),
            **({"recovery_protocol": value["recovery_protocol"]} if value.get("recovery_protocol") else {})}


def _verify_saved(saved, proof, contract, value):
    if saved["status"] != "valid" or not strict_equal(json.loads(saved["result_json"]), _result(proof, contract, value)):
        raise FrameworkError("output_receipt_invalid", "Saved interpretation differs from the original scientific output")


def _append(conn, proof, contract, *, value=None, error=None):
    version = processor(contract, value)
    identity = "process-" + digest([proof["operation_id"], proof["raw_id"], version])[:32]
    encoded = canonical(_result(proof, contract, value)) if value is not None else None
    diagnostics = canonical(error.diagnostics) if error else None
    with transaction(conn):
        existing = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (identity,))
        if existing:
            if existing["result_json"] != encoded or existing["error"] != diagnostics:
                raise FrameworkError("output_processing_conflict", "An immutable processing result cannot be replaced")
        else:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (
                identity, proof["operation_id"], proof["raw_id"], version,
                "valid" if value is not None else "invalid", encoded,
                error.code if error else None, diagnostics, now()))
    return identity


def apply_recovery(conn, operation_id, *, job_id, legacy_contract=None):
    """Fenced local processing; an explicit new consumer gets an R2 continuation."""
    from .context import require_job
    require_job(conn, job_id, publish=True)
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation:
        raise FrameworkError("operation_missing", "No original output operation exists")
    contract = _contract(operation, legacy_contract)
    try:
        proof = operations.process_saved(operation_id, job_id=job_id)
    except FrameworkError as error:
        if error.code != "model_json_shape":
            raise
        proof = operations.recover_json(operation_id, job_id=job_id)
    if contract is None:
        return {**proof, "raw_result": proof["result"], "metadata": {}, "changes": []}
    try:
        value = _decode_proof(proof, contract, operation["request"])
    except OutputIssue as error:
        _append(conn, proof, contract, error=error)
        error.operation_id = operation_id
        raise
    _append(conn, proof, contract, value=value)
    return processed_receipt(conn, operation_id, job_id=job_id, legacy_contract=legacy_contract)


class CapturedOutputClient:
    """Invoke an existing consumer with one frozen response, with no send path."""
    def __init__(self, db, operation_id):
        self.db = db
        self.operation_id = operation_id
        self.last_call_id = None
        self.last_output_receipt = None

    def complete_json(self, system, user, *, job_id, kind, **kwargs):
        from .context import require_job
        require_job(self.db.conn, job_id, publish=True)
        operation = OperationService(self.db.conn).get(self.operation_id)
        saved = self.db.fetchone('SELECT kind FROM calls WHERE call_id=?', (self.operation_id,))
        if (not operation or not operation.get('raw') or not saved or saved['kind'] != kind
                or operation['request']['system'] != system or operation['request']['user'] != user):
            raise FrameworkError('operation_identity_conflict', 'Local consumption requires the exact captured request')
        _contract(operation, kwargs.get('output_contract'))
        self.last_call_id = self.operation_id
        from .correction import consumed_output_receipt
        with transaction(self.db.conn):
            OperationService(self.db.conn)._binding(operation, job_id, publish=True)
        try:
            self.last_output_receipt = consumed_output_receipt(self.db.conn, self.operation_id, job_id=job_id)
        except FrameworkError as error:
            if error.code not in {'operation_not_processed', 'output_not_processed'}:
                raise
            process_captured(self.db.conn, self.operation_id, job_id=job_id)
            self.last_output_receipt = consumed_output_receipt(self.db.conn, self.operation_id, job_id=job_id)
        return self.last_output_receipt['result']


def process_captured(conn, operation_id, *, job_id):
    """Record received bytes even while draining; scientific publication is separate."""
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    try:
        proof = operations.process_saved(operation_id, job_id=job_id)
    except FrameworkError as error:
        if error.code not in {"model_json_shape", "invalid_model_output"}:
            raise
        try:
            if error.code != "model_json_shape":
                raise FrameworkError("json_recovery_ineligible", "There is no complete JSON-object text to interpret")
            proof = operations.recover_json(operation_id, job_id=job_id)
        except FrameworkError as recovery_error:
            if not recovery_error.code.startswith("json_recovery_"):
                raise
            issue = OutputIssue("Completed output needs contract handling", classification="representation",
                original_error={"code": error.code, "message": str(error)},
                recovery_attempts=[{"kind": "local_syntax", "code": recovery_error.code, "error": str(recovery_error)}],
                final_reason="No unique content-preserving syntax interpretation: " + str(recovery_error))
            issue.operation_id = operation_id
            raise issue from error
    from ..policy.selection_note_recovery import verified_output
    recovered = verified_output(conn, operation_id, job_id=job_id)
    if recovered is not None:
        return recovered
    contract = _contract(operation)
    if contract is None:
        return {**proof, "raw_result": proof["result"], "metadata": {}, "changes": []}
    try:
        value = _decode_proof(proof, contract, operation["request"])
    except OutputIssue as error:
        _append(conn, proof, contract, error=error)
        error.operation_id = operation_id
        raise
    _append(conn, proof, contract, value=value)
    return processed_receipt(conn, operation_id, job_id=job_id)


def processed_receipt(conn, operation_id, *, job_id=None, request=None, legacy_contract=None):
    # Historical audit recovery supplies a typed contract; bind its JSON form
    # before memoization without changing the frozen contract comparison.
    if isinstance(legacy_contract, OutputContract):
        legacy_contract = legacy_contract.model_dump(mode="json", by_alias=True)
    return _processed_receipt(conn, operation_id, job_id=job_id, request=request, legacy_contract=legacy_contract)


@memoized_read
def _processed_receipt(conn, operation_id, *, job_id=None, request=None, legacy_contract=None):
    """Read-only verified payload, alongside the unchanged captured JSON result."""
    proof = _proof(conn, operation_id, job_id, request)
    from ..policy.source_review_reference_recovery import verified_output as verified_source_review
    interpreted = verified_source_review(conn, operation_id, job_id=job_id, request=request)
    if interpreted is not None:
        return interpreted
    from ..policy.plan_design_recovery import verified_output as verified_plan
    interpreted = verified_plan(conn, operation_id, job_id=job_id, request=request)
    if interpreted is not None:
        return interpreted
    from ..policy.selection_note_recovery import verified_output
    recovered = verified_output(conn, operation_id, job_id=job_id, request=request)
    if recovered is not None:
        return recovered
    operation = OperationService(conn).get(operation_id)
    contract = _contract(operation, legacy_contract)
    if contract is None:
        return {**proof, "raw_result": proof["result"], "metadata": {}, "changes": []}
    value = _decode_proof(proof, contract, operation["request"])
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                (operation_id, proof["raw_id"], processor(contract, value)))
    if not saved:
        raise FrameworkError("output_not_processed", "Structured payload needs its immutable processing receipt")
    _verify_saved(saved, proof, contract, value)
    return {**proof, "result": value["payload"], "raw_result": proof["result"],
            "metadata": value["metadata"], "changes": value["changes"],
            "json_processing_id": proof["processing_id"], "processing_id": saved["processing_id"],
            "output_contract": contract.model_dump(mode="json", by_alias=True),
            "diagnostics": value.get("original_error")}


def record_semantic_failure(conn, operation_id, error, validator_id):
    """A consumer contract error is not a negative scientific verdict."""
    from .capacity_recovery import receipt as capacity_receipt
    from .wire_downgrade import receipt as wire_downgrade_receipt
    recovered = capacity_receipt(conn, operation_id) or wire_downgrade_receipt(conn, operation_id)
    if recovered:
        operation_id = recovered['operation_id']
    proof = OperationService(conn).saved_result(operation_id)
    issue = error if isinstance(error, OutputIssue) else OutputIssue(str(error), classification="semantic_contract",
        original_error={"code": getattr(error, "code", type(error).__name__), "message": str(error)},
        final_reason="The original scientific fields or references need contract handling; they cannot be rewritten as formatting")
    issue.operation_id = operation_id
    version = "output-semantic/" + validator_id
    identity = "process-" + digest([operation_id, proof["raw_id"], version])[:32]
    with transaction(conn):
        conn.execute("INSERT OR IGNORE INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)",
            (identity, operation_id, proof["raw_id"], version, "invalid", None,
             issue.code, canonical(issue.diagnostics), now()))
    return issue


def _current_core_output(conn, operation, decision):
    """An old step label cannot hide an unpublished, still-current Core output."""
    if decision.get('action') != 'organize_evidence':
        return None
    from ..policy import research_rounds, topic_core
    params = decision.get('parameters') or {}
    kind = params.get('core_operation')
    if kind not in topic_core.ROLES or (operation['request'].get('output_contract') or {}).get('role') != topic_core.ROLES[kind]:
        return None
    packet = json.loads(operation['request']['user'])
    identity = research_rounds.execution_round(conn, operation['execution_id'])
    if identity != research_rounds.scope_id(conn) or packet.get('round_id') != identity:
        return 'stale'
    if topic_core.saved_output(conn, kind, packet):
        return 'published'
    try:
        current = topic_core.action_packet(conn, kind, params.get('core_target'))
    except FrameworkError:
        return 'stale'
    return 'current' if packet == current else 'stale'


@scoped_read
def pending_outputs(conn):
    """All unresolved consumer contract failures, without paid observation."""
    if not has_table(conn, "execution_processing"):
        return []
    pending = []
    failures = rows(conn, "SELECT DISTINCT p.operation_id FROM execution_processing p "
        "WHERE p.status='invalid' AND (p.processor_version LIKE 'structured-output-processing/%' "
        "OR p.processor_version LIKE 'output-semantic/%' OR p.error_code='model_json_shape')")
    steps_by_action = {}
    if failures and has_table(conn, 'policy_steps'):
        for saved in rows(conn, 'SELECT step_id,action_job_id,status FROM policy_steps ORDER BY rowid'):
            steps_by_action.setdefault(saved['action_job_id'], saved)
    for failure in failures:
        header = row(conn, 'SELECT operation_id,job_id,execution_id FROM execution_operations WHERE operation_id=?', (failure['operation_id'],))
        if not header:
            continue
        job_id, seen, step, preparation = header["job_id"], set(), None, None
        while job_id and job_id not in seen:
            seen.add(job_id)
            job = row(conn, "SELECT job_id,parent_job_id,kind FROM jobs WHERE job_id=?", (job_id,))
            if not job:
                break
            if job.get('kind')=='experiment_preparation':
                preparation=row(conn,"SELECT json_extract(payload,'$.plan_version_id') AS identity FROM jobs WHERE job_id=?", (job_id,))['identity']
            step = steps_by_action.get(job_id)
            if step:
                break
            job_id = job.get("parent_job_id")
        if not step and preparation and has_table(conn,'policy_steps'):
            step=row(conn,"SELECT s.step_id,s.action_job_id,s.decision_json,s.status FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id "
                "WHERE r.execution_id=? AND s.target=? AND s.action='implement_experiment' AND s.status NOT IN ('done','done_recovered','stale') ORDER BY s.step LIMIT 1",
                (header['execution_id'],preparation))
        # Only unfinished action consumers influence the scientific task menu.
        # Planner/audit failures remain on their own current step, not new work.
        if not step or step["status"] in {"done", "done_recovered", "isolated"}:
            continue
        decision = json.loads(row(conn, 'SELECT decision_json FROM policy_steps WHERE step_id=?',
                                  (step['step_id'],))["decision_json"])
        if step['status'] == 'stale' and decision.get('action') != 'organize_evidence':
            continue
        # A fresh-round Core step was historically compared to the global
        # contract head. Keep its label, but derive pending work from exact inputs.
        operation = OperationService(conn).get(failure['operation_id'])
        core_state = _current_core_output(conn, operation, decision)
        if core_state == 'published' or step['status'] == 'stale' and core_state != 'current':
            continue
        if (operation['request'].get('output_contract') or {}).get('role') == 'output_correction':
            continue
        origin_job = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (operation['job_id'],))
        from .output_contract import SOURCE_DRAFT_ROLES
        if origin_job and origin_job['kind'] in SOURCE_DRAFT_ROLES and origin_job['status'] == 'done':
            # The original consumer already committed this draft. Its retained
            # failure cannot make a different unfinished child look runnable.
            continue
        from ..policy.audit_recovery import preview_output_recovery
        # Core is verified below against its exact current packet and consumed
        # receipt. A general correction preview would repeat that full proof.
        preview = ({"status": "blocked"} if core_state is not None else
                   preview_output_recovery(conn, operation["operation_id"]))
        semantic = row(conn, "SELECT error FROM execution_processing WHERE operation_id=? AND status='invalid' "
            "AND processor_version LIKE 'output-semantic/%' ORDER BY rowid DESC LIMIT 1", (operation["operation_id"],))
        status = "blocked" if semantic or preview["status"] != "ready" else "ready"
        if (preview.get("recovery_kind") == "plan_design" and preview.get("existing_processing")
                and preview.get("consumer_valid") is True):
            status = "ready"
        correction = None
        source_draft = (origin_job and origin_job.get("kind") in SOURCE_DRAFT_ROLES
                        and (operation["request"].get("output_contract") or {}).get("role") == origin_job["kind"])
        if (operation.get("raw") is not None and origin_job and (source_draft or
                decision.get("action") == "author_artifact"
                and origin_job.get("kind") == "policy_author_" + str(decision.get("artifact_kind")))):
            from .correction import correction_preview
            correction = preview.get("correction") or correction_preview(conn, operation["operation_id"])
            if correction.get("status") in {"available_to_original_consumer", "corrected_pending_consumer", "not_needed"} and (
                    correction.get("consumer_valid") is True or
                    correction.get("consumer_correctable") is True
                    and correction.get("status") == "available_to_original_consumer"
                    and (correction.get("remaining_attempts", 0) > 0 or correction.get("existing_attempt_pending"))
                    and not correction.get("budget_blockers")):
                status = "ready"
        if core_state == 'current':
            from ..policy import topic_core
            kind = decision['parameters']['core_operation']
            try:
                original = topic_core.unpublished_output(conn, kind, json.loads(operation['request']['user']))
                status = 'ready' if original and original['call_id'] == operation['operation_id'] else 'blocked'
            except FrameworkError:
                status = 'blocked'
        from .shape_recovery import preview as shape_preview
        shape = shape_preview(conn, operation['operation_id'])
        if shape and shape['status'] in {'corrected_pending_consumer', 'available_to_original_consumer'}:
            correction = shape
            status = 'ready'
        stale_reasons = ['core_scope_changed'] if core_state == 'stale' else []
        if has_table(conn, "research_heads"):
            from ..research.service import ResearchService
            current = ResearchService(conn).current_contract()
            if current and decision.get("contract_version") and decision["contract_version"] != current["version_id"]:
                stale_reasons.append("topic_contract_changed")
            target = decision.get("target_version")
            if target and has_table(conn, "research_versions"):
                current_target = row(conn, "SELECT h.version_id FROM research_versions v LEFT JOIN research_heads h "
                                     "ON h.artifact_id=v.artifact_id WHERE v.version_id=?", (target,))
                if not current_target or current_target["version_id"] != target:
                    stale_reasons.append("target_version_changed")
            if has_table(conn, "research_versions"):
                for parent in decision.get("parent_versions", []):
                    current_parent = row(conn, "SELECT h.version_id FROM research_versions v LEFT JOIN research_heads h "
                                         "ON h.artifact_id=v.artifact_id WHERE v.version_id=?", (parent,))
                    if not current_parent or current_parent["version_id"] != parent:
                        stale_reasons.append("parent_version_changed")
                        break
        if stale_reasons:
            status = "stale"
        failed_source = None
        if (origin_job and has_table(conn, "papers") and
                row(conn, "SELECT 1 FROM papers WHERE paper_id=?", (origin_job["paper_id"],))):
            failed_source = {"paper_id": origin_job["paper_id"], "section_ids": []}
            # Atomizer prompts contain text; their persisted job carries the
            # exact section identity. Never infer identity from text or prefixes.
            candidates = []
            for content in (origin_job.get("payload"), operation["request"].get("user")):
                try:
                    source = json.loads(content) if isinstance(content, str) else content
                except (TypeError, ValueError):
                    continue
                if isinstance(source, dict) and isinstance(source.get("section_id"), str):
                    candidates.append(source["section_id"])
            if candidates and len(set(candidates)) == 1 and has_table(conn, "sections"):
                if row(conn, "SELECT 1 FROM sections WHERE paper_id=? AND section_id=?",
                       (origin_job["paper_id"], candidates[0])):
                    failed_source["section_ids"] = [candidates[0]]
        source_repair = None
        if failed_source and origin_job.get("kind") == "link" and status != "stale":
            from ..p1a.agents import source_relation_repair_status
            source_repair = source_relation_repair_status(conn, operation["operation_id"])
            if source_repair is not None:
                status = source_repair["status"]
        pending.append({"operation_id": operation["operation_id"], "origin_job_id": operation["job_id"],
            "step_id": step["step_id"], "action_job_id": step["action_job_id"], "status": status,
            "decision": decision, "stale_reasons": stale_reasons,
            "failed_source": failed_source,
            **({"source_draft_repair": source_repair} if source_repair is not None else {}),
            **({"correction": correction} if correction is not None else {}),
            "diagnostics": json.loads(semantic["error"]) if semantic else preview.get("diagnostics")})
    return pending
