"""Bounded recorded corrections against one unchanged scientific original."""
from __future__ import annotations
import json
from decimal import Decimal
from pydantic import ValidationError
from langchain_core.messages import HumanMessage, ToolMessage, messages_from_dict, messages_to_dict
from ..domain.workspace import ScopedBlob
from ..domain.contracts import FrameworkError
from .science_sources import digest
from .workspace import dump

ENUMS = {"supported", "unknown", "contradicted", "accepted", "rejected", "insufficient", "no_interaction",
    "dispatch", "select", "wait", "cancel", "stop", "evidence", "design", "reviewer", "experiment",
    "acquire", "extract", "review", "synthesize", "resolve_gap", "candidate", "check_candidate",
    "compare_candidates", "method", "plan", "review_proposal", "revise_candidate", "revise_proposal"}
MAX_FORMAT_REPAIR_ATTEMPTS = 5


def _saved_request_messages(calls, operation_id):
    try:
        row = calls.ledger.row(operation_id)
    except Exception:
        return None
    request = row.get("request") if isinstance(row, dict) else None
    rows = request.get("messages") if isinstance(request, dict) else None
    if not rows:
        return None
    return messages_from_dict(rows)


def _contract_error(calls, task, response, validator=None, operation_id=None):
    """Validate the repaired output with the task's actual output contract."""
    try:
        value = scientific_object(response)
    except FrameworkError as error:
        if error.code != "format_repair_ineligible":
            raise
        # Eligibility was established from the saved original before any send.
        # A malformed correction consumes this attempt, not the original's
        # eligibility; the same original and budget still govern the next one.
        return FrameworkError("invalid_model_output",
            f"Correction is not a complete authorized draft: {error}")
    from ..domain.proposal import PROPOSAL_KINDS
    from ..domain.study import STUDY_MODEL_KINDS, StudyDraft
    from ..domain.reporting import REPORT_KINDS, ReportDraft

    if task.role == "policy":
        if response.tool_calls and response.tool_calls[0]["name"] != "DecisionDraft":
            return FrameworkError("invalid_model_output", "Policy correction must use DecisionDraft or plain JSON")
        if validator is not None:
            try:
                validator(value)
            except FrameworkError as error:
                if error.code == "invalid_model_output":
                    return error
                error.failed_operation_id = operation_id
                raise
            return None
        from ..domain.workspace import DecisionDraft
        try:
            DecisionDraft.model_validate(value)
        except Exception as error:
            return FrameworkError("invalid_model_output",
                f"Repaired output still violates its authorized contract: {error}")
        return None

    if task.work_kind in PROPOSAL_KINDS:
        expected_tool = "ProposalDraft"
    elif task.work_kind in STUDY_MODEL_KINDS:
        expected_tool = "StudyDraft"
    elif task.work_kind in REPORT_KINDS:
        expected_tool = "ReportDraft"
    else:
        expected_tool = "ScienceDraft"
    tool = response.tool_calls[0]["name"] if not response.invalid_tool_calls and len(response.tool_calls) == 1 else None
    if tool is not None and tool != expected_tool:
        return FrameworkError("invalid_model_output",
            f"Repaired output uses {tool!r} but task {task.work_kind!r} authorizes {expected_tool!r}")
    # Frozen input damage is not a draft defect for the model to repair.
    package = calls.repository.package(task) if expected_tool in {"ProposalDraft", "ScienceDraft"} else None
    try:
        if expected_tool == "ProposalDraft":
            from ..domain.proposal_output import validate_draft
            validate_draft(value, task, scientific_coverage=bool(package.scientific_coverage_contract))
        elif expected_tool == "ScienceDraft":
            from ..domain.science_output import validate_draft
            validate_draft(value, task, material_coverage=bool(package.material_coverage),
                           scientific_coverage=bool(package.scientific_coverage_contract),
                           eligible_evidence_ids=package.eligible_evidence_ids)
        elif expected_tool == "StudyDraft":
            draft = StudyDraft.model_validate(value)
            if draft.kind != task.work_kind:
                raise FrameworkError("scope_violation", "StudyDraft kind exceeds the authorized work kind")
        elif expected_tool == "ReportDraft":
            draft = ReportDraft.model_validate(value)
            if draft.kind != task.work_kind:
                raise FrameworkError("scope_violation", "ReportDraft kind exceeds the authorized work kind")
    except Exception as error:
        return FrameworkError("invalid_model_output",
            f"Repaired output still violates its authorized contract: {error}")
    return None


def scientific_object(response):
    if response.invalid_tool_calls or len(response.tool_calls) > 1:
        raise FrameworkError("format_repair_ineligible", "Ambiguous or syntactically incomplete calls cannot be repaired")
    if response.tool_calls:
        call = response.tool_calls[0]
        if call["name"] not in {"ScienceDraft", "ProposalDraft", "StudyDraft", "ReportDraft", "DecisionDraft"}:
            raise FrameworkError("format_repair_ineligible", "Execution-tool authorization is not a format-repair request")
        return call["args"]
    content = response.content
    if not isinstance(content, str): raise FrameworkError("format_repair_ineligible", "Only complete text objects can be corrected")
    text = content.strip()
    if text.startswith("```json\n") and text.endswith("\n```"): text = text[8:-4]
    elif text.startswith("```\n") and text.endswith("\n```"): text = text[4:-4]
    try:
        from ..providers.live import _json
        parsed = _json(text)
    except (ValueError, TypeError) as error:
        raise FrameworkError("format_repair_ineligible", "Original content must be a complete JSON object") from error
    if not isinstance(parsed, dict): raise FrameworkError("format_repair_ineligible", "Original content is not a complete object")
    return parsed


ENUM_FIELDS = {"action", "kind", "role", "work_kind", "condition", "verdict", "relation", "status", "conclusion"}


def semantic_form(value, field=None):
    # Only optional empties, singleton wrapping and enum capitalization are
    # tolerated. Keys, associations, order and substantive text stay intact.
    if isinstance(value, dict):
        return ["object", sorted((key, semantic_form(item, key)) for key, item in value.items()
                if item is not None and item != "" and item != [] and item != {})]
    if isinstance(value, (list, tuple)):
        items = [semantic_form(item, field) for item in value]
        return items[0] if len(items) == 1 else ["sequence", items]
    if isinstance(value, str):
        return ["string", value.casefold() if field in ENUM_FIELDS and value.casefold() in ENUMS else value]
    if type(value) in (int, float): return ["number", str(Decimal(str(value)).normalize())]
    return [type(value).__name__, value]


def repair_row_for_operation(db, run_id, operation_id):
    """Return the persisted repair row for an original or later attempt operation."""
    for row in db.execute("SELECT * FROM format_repairs WHERE run_id=?", (run_id,)):
        data = json.loads(row["data"])
        if row["operation_id"] == operation_id:
            return row, data, None
        for attempt in data.get("attempts", ()):
            if attempt.get("operation_id") == operation_id:
                return row, data, attempt
    return None


def effective_attempt_operation(data):
    """Accepted attempt if any, otherwise the last recorded attempt."""
    attempts = data.get("attempts", ())
    accepted = next((item for item in attempts if item.get("code") == "accepted"), None)
    return (accepted or (attempts[-1] if attempts else None) or {}).get("operation_id")


def original_request(repo, db, operation_id, request):
    """A repaired Policy decision still binds its exact original observation."""
    found = repair_row_for_operation(db, repo.run_id, operation_id)
    row = found[0] if found else None
    if row is not None:
        prior = row["original_operation_id"]
    else:
        from .policy_feedback import original_operation
        prior = original_operation(db, operation_id)
    if prior is None: return request
    original = repo._operation(db, prior)
    saved = repo.blobs.get(ScopedBlob.model_validate_json(original["request_ref"]))
    prefix = saved.get("messages", ())
    if request.get("messages", ())[:len(prefix)] != prefix or request.get("model_identity") != saved.get("model_identity"):
        raise FrameworkError("unbound_context", "Format correction changed the original request context or model")
    return original_request(repo, db, prior, saved)


def _feedback_lineage_exhausted(task, feedback, used_task_ids):
    """Whether a prior task's format correction blocks this task.

    A full review resubmission (review_shape feedback, no correction_of) is a
    new independent review opportunity.  It gets its own single correction;
    the original task's opportunity is still consumed and is not refreshed.
    """
    if feedback is None:
        return False
    if (task.work_kind == "review" and task.correction_of is None
            and getattr(feedback, "code", None) == "review_shape"):
        # The rejected original submission's format chance remains consumed,
        # but it cannot consume the full resubmission's own chance.  An
        # intermediate ancestor correction still blocks this task.
        return bool(set(used_task_ids) & set(feedback.ancestor_task_ids))
    return bool(set(used_task_ids) & {*feedback.ancestor_task_ids, feedback.original_task_id})


async def repair(calls, operation_id, task, messages, tools, response, error, *, model_identity, output_limit, parameters,
                 validator=None):
    if calls.repository.workspace.identity["mode"] != "live" or getattr(error, "code", None) != "invalid_model_output":
        raise error
    if response.invalid_tool_calls or len(response.tool_calls) > 1:
        # Batch admission and malformed calls are not scientific draft repair.
        # Preserve the original code, field cause and rejection before any write.
        raise error
    identity = operation_id + "/format-repair"
    with calls.repository.workspace.transaction() as db:
        calls.repository._check_task(db, task)
        original_row = calls.repository._operation(db, operation_id, task.task_id)
        ancestor = task
        while ancestor.correction_of:
            ancestor = calls.repository._task(db, ancestor.correction_of)
            if db.execute("SELECT 1 FROM format_repairs WHERE run_id=? AND task_id=?", (task.run_id, ancestor.task_id)).fetchone():
                raise FrameworkError("format_repair_exhausted", "This independent review opportunity already used its format correction")
        if not original_row["response_ref"]:
            raise FrameworkError("outcome_unknown", "Format correction requires a saved original response")
        if task.work_kind in {"review", "synthesize", "extract"}:
            package = calls.repository._package(db, task)
            from .synthesis_feedback import feedback_for
            feedback = package.submission_feedback if task.work_kind == "review" else feedback_for(package)
            used = {row[0] for row in db.execute(
                "SELECT task_id FROM format_repairs WHERE run_id=?", (task.run_id,))}
            if _feedback_lineage_exhausted(task, feedback, used):
                raise FrameworkError("format_repair_exhausted", "The original scientific task already used the lineage format correction")
        response = messages_from_dict([calls.repository.blobs.get(ScopedBlob.model_validate_json(original_row["response_ref"]))])[0]
        original_request_data = calls.repository.blobs.get(ScopedBlob.model_validate_json(original_row["request_ref"]))
        if original_request_data.get("model_identity") != model_identity:
            raise FrameworkError("identity_conflict", "Format correction must retain the original model")
        from .live_binding import config_for, select_profile
        from ..providers.live import prepare_call, verify_prepared_call
        from ..domain.live import PreparedModelCall
        _, profile = select_profile(config_for(calls.repository, db), task, model_identity)
        live_config = config_for(calls.repository, db)
        max_attempts = getattr(live_config, "max_format_repairs_per_task", MAX_FORMAT_REPAIR_ATTEMPTS)
        if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 8:
            raise FrameworkError("identity_conflict", "Format-repair attempt limit is not a valid frozen integer")
        if getattr(profile, "capacity_policy", None) == "max_available/v1":
            if output_limit is not None or original_request_data.get("capacity_parameters") != dict(parameters or {}):
                raise FrameworkError("identity_conflict", "Maximum format correction cannot change the original request options")
            prepared = PreparedModelCall.model_validate(original_request_data["prepared_call"])
            verify_prepared_call(profile, prepared, messages=messages, tools=tools, parameters=dict(parameters or {}))
        else:
            prepared = prepare_call(profile, messages, tools, output_limit=output_limit, parameters=parameters)
        if (original_request_data.get("messages") != messages_to_dict(messages)
                or original_request_data.get("tools") != tools
                or original_request_data.get("prepared_call") != prepared.model_dump(mode="json")):
            raise FrameworkError("identity_conflict", "Format correction must retain the original messages, tools and parameters")
        if response.response_metadata.get("finish_reason") not in {"stop", "tool_calls"}:
            raise FrameworkError("format_repair_ineligible", "Truncation or incomplete output is not a format correction")
        if not response.invalid_tool_calls and len(response.tool_calls) == 1:
            tool = response.tool_calls[0]["name"]
            authorized_drafts = ({"DecisionDraft"} if task.role == "policy" else
                                 {"ScienceDraft", "ProposalDraft", "StudyDraft", "ReportDraft"})
            if tool not in authorized_drafts:
                # Execution proposals never gain repair permission. Keep their
                # original validation failure visible rather than replacing it
                # with the eligibility check's generic wrapper error.
                detail = []
                if isinstance(error.__cause__, ValidationError):
                    detail = [".".join(map(str, item["loc"])) + ": " + item["msg"] + " [" + item["type"] + "]"
                              for item in error.__cause__.errors(include_input=False, include_context=False, include_url=False)]
                message = str(error) + "; execution tool=" + tool
                if detail:
                    message += "; " + "; ".join(detail)
                raise FrameworkError(error.code, message + "; execution-tool proposals are ineligible for format repair") from error
        normalized = semantic_form(scientific_object(response))
        record = {"original_operation_id": operation_id, "operation_id": identity,
            "content_fingerprint": digest(normalized), "diagnostic": str(error),
            "max_attempts": max_attempts, "attempts": []}
        previous = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?", (task.run_id, task.task_id)).fetchone()
        prior_attempts = []
        if previous:
            value = json.loads(previous[0])
            if (value.get("original_operation_id") != operation_id
                    or value.get("content_fingerprint") != record["content_fingerprint"]):
                raise FrameworkError("format_repair_exhausted", "This task already has a different format-repair lineage")
            prior_attempts = list(value.get("attempts", ()))
            accepted = next((item for item in prior_attempts if item.get("code") == "accepted"), None)
            if accepted:
                row = calls.ledger.row(accepted["operation_id"])
                return messages_from_dict([row["response"]])[0], accepted["operation_id"]
            if prior_attempts and prior_attempts[-1].get("code") == "illegal_action":
                last = prior_attempts[-1]
                error = FrameworkError("illegal_action", last.get("diagnostic", "Policy action is not authorized"))
                error.failed_operation_id = last["operation_id"]
                raise error
            if len(prior_attempts) >= max_attempts:
                last = prior_attempts[-1]
                raise FrameworkError(last.get("code", "scientific_change_in_format_repair"),
                                     last.get("diagnostic", "Prior format repair did not preserve scientific content"))
        else:
            db.execute("INSERT OR IGNORE INTO format_repairs VALUES (?,?,?,?,?)", (task.run_id, task.task_id, identity, operation_id, dump(record)))
    correction = list(messages) + [response]
    if response.tool_calls:
        call = response.tool_calls[0]
        correction.append(ToolMessage(content="Validation failed before tool execution: " + str(error),
                                      tool_call_id=call["id"], name=call["name"]))
    correction.append(HumanMessage(content=(
        "Bounded format correction is authorized. Return the SAME complete scientific object "
        "in the required output format. Do not change scientific text, IDs, verdicts, conditions, evidence, order or numeric values. "
        "Only enum capitalization, singleton containers, optional empty fields and delivery wrapping may change. "
        "Do not add facts or silently fix a scientific objection. Original validation error: " + str(error))))
    for item in prior_attempts:
        correction.append(HumanMessage(content=(
            f"Prior repair attempt {item.get('attempt')} ended with {item.get('code')}: "
            f"{item.get('diagnostic', '')}. Continue from this diagnostic without changing scientific content.")))
    async def forbidden(): raise FrameworkError("unrecorded_live_call", "Format correction must use the live recorded boundary")
    last_error = FrameworkError("scientific_change_in_format_repair", "Format correction changed substantive scientific content")
    for attempt in range(len(prior_attempts) + 1, max_attempts + 1):
        attempt_identity = identity if attempt == 1 else f"{identity}-{attempt}"
        attempt_messages = _saved_request_messages(calls, attempt_identity) or correction
        try:
            fixed = await calls.invoke(attempt_identity, task, attempt_messages, tools, forbidden,
                model_identity=model_identity, output_limit=output_limit, parameters=parameters)
        except FrameworkError as failure:
            if failure.code != "invalid_model_output":
                raise
            last_error = failure
            with calls.repository.workspace.transaction() as db:
                current = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?",
                    (task.run_id, task.task_id)).fetchone()
                value = json.loads(current[0])
                value["attempts"] = [*value.get("attempts", ()), {"attempt": attempt,
                    "operation_id": attempt_identity, "code": failure.code, "diagnostic": str(failure)}]
                db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?",
                    (dump(value), task.run_id, task.task_id))
            correction = [*correction, HumanMessage(content=(
                f"Repair attempt {attempt} was not valid JSON/schema: {failure}. "
                "Return the same complete scientific object with only the required structural correction; do not change scientific content."))]
            continue
        try:
            contract_error = _contract_error(calls, task, fixed, validator, attempt_identity)
        except FrameworkError as failure:
            if failure.code == "illegal_action":
                with calls.repository.workspace.transaction() as db:
                    current = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?",
                        (task.run_id, task.task_id)).fetchone()
                    value = json.loads(current[0])
                    value["attempts"] = [*value.get("attempts", ()), {"attempt": attempt,
                        "operation_id": attempt_identity, "code": "illegal_action",
                        "diagnostic": str(failure)}]
                    db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?",
                        (dump(value), task.run_id, task.task_id))
                failure.failed_operation_id = attempt_identity
            raise
        if contract_error is not None:
            last_error = contract_error
            with calls.repository.workspace.transaction() as db:
                current = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?",
                    (task.run_id, task.task_id)).fetchone()
                value = json.loads(current[0])
                value["attempts"] = [*value.get("attempts", ()), {"attempt": attempt,
                    "operation_id": attempt_identity, "code": contract_error.code,
                    "diagnostic": str(contract_error)}]
                db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?",
                    (dump(value), task.run_id, task.task_id))
            correction = [*correction, HumanMessage(content=(
                f"Repair attempt {attempt} still violates the authorized output contract: {contract_error}. "
                "Fix only the structural contract; do not change scientific content."))]
            continue
        try:
            changed = semantic_form(scientific_object(fixed)) != normalized
        except FrameworkError as failure:
            changed = True
            last_error = failure
        if not changed:
            with calls.repository.workspace.transaction() as db:
                current = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?",
                    (task.run_id, task.task_id)).fetchone()
                value = json.loads(current[0])
                value["attempts"] = [*value.get("attempts", ()), {"attempt": attempt,
                    "operation_id": attempt_identity, "code": "accepted"}]
                db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?",
                    (dump(value), task.run_id, task.task_id))
            return fixed, attempt_identity
        last_error = FrameworkError("scientific_change_in_format_repair",
            "Format correction changed substantive scientific content")
        with calls.repository.workspace.transaction() as db:
            current = db.execute("SELECT data FROM format_repairs WHERE run_id=? AND task_id=?",
                (task.run_id, task.task_id)).fetchone()
            value = json.loads(current[0])
            value["attempts"] = [*value.get("attempts", ()), {"attempt": attempt,
                "operation_id": attempt_identity, "code": last_error.code, "diagnostic": str(last_error)}]
            db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?",
                (dump(value), task.run_id, task.task_id))
        correction = [*correction, HumanMessage(content=(
            f"Repair attempt {attempt} changed substantive scientific content. Return the same scientific object again; "
            "only structural format may differ. Do not fix a scientific objection."))]
    raise last_error
