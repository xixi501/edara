"""Frozen Policy projections and audited, advisory memory tool transcripts."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .workspace import dump


def _feedback_projection(entry):
    result = {key: value for key, value in entry.items() if key != "feedback"}
    if "feedback" in entry:
        feedback = entry["feedback"]
        result["feedback"] = {key: feedback[key] for key in (
            "code", "category", "work_kind", "original_task_id", "original_operation_id", "original_response",
            "original_package_sha256", "diagnostics", "message", "ineligible_artifact_ids", "eligible_evidence_ids",
            "extra_fields", "field_errors", "artifact_bindings", "document_bindings", "ancestor_task_ids",
            "state_fingerprint", "defect_keys", "failed_format_operation_id", "failed_format_response") if key in feedback}
    return result


def project_observation(observation):
    """Keep current control facts; historical prose stays in exact-read memory."""
    value = observation.model_dump(mode="json")
    handled, research = set(), []
    maintenance_failures = {failure["task_id"] for view in value["research"]
        for failure in view.get("current_execution_failures", ())
        if failure.get("maintenance_receipt") and failure.get("current_failure") is not None}
    for view in value["research"]:
        proposal = view.get("proposal", {})
        feedback = [*view.get("source_review_feedback", ()), *view.get("author_feedback", ()),
                    *proposal.get("review_submission_feedback", ())]
        handled.update(item["original_task_id"] for item in feedback
                       if item.get("status") in {"handled", "superseded"}
                       and item["original_task_id"] not in maintenance_failures)
        item = {key: view[key] for key in (
            "target_id", "question", "question_revision", "evidence_revision", "sources_count",
            "documents_count", "review_pending", "unextracted_document_ids", "pending_extract_span_ids",
            "synthesis_current", "conclusion", "no_progress", "source_work_available",
            "accepted_relations", "accepted_resolutions", "pending_materials", "last_search_status",
            "unavailable_review_object_ids", "scientific_validation") if key in view}
        if view.get("material_coverage"):
            coverage = view["material_coverage"]
            item["material_coverage"] = {key: coverage[key] for key in (
                "required", "fingerprint", "progress_fingerprint", "required_reference_ids", "dimensions", "counts") if key in coverage}
            item["material_coverage"]["sources"] = [
                {key: source[key] for key in (
                    "source_id", "reference_id", "title", "origin", "document_id", "parsed", "error", "screening",
                    "actual_read_span_ids", "extracted_artifact_ids", "reviewed_artifact_ids", "accepted_artifact_ids") if key in source}
                for source in coverage.get("sources", ())]
        item["gaps"] = [gap for gap in view.get("gaps", ()) if gap.get("status") == "open"]
        open_gaps = {gap["gap_id"] for gap in item["gaps"]}
        item["acquisition_outcomes"] = [
            {**{key: outcome[key] for key in (
                "run_id", "target_id", "task_id", "decision_id", "operations", "explicit_read_span_ids",
                "reliable_view_span_ids", "new_document_ids", "method_fulfilled", "gap_results", "meaning") if key in outcome},
             "intent": {key: outcome["intent"][key] for key in ("request", "reason") if key in outcome["intent"]},
             "searches": [{key: search[key] for key in ("search_id", "provider", "query", "status") if key in search}
                          for search in outcome.get("searches", ())]}
            for outcome in view.get("acquisition_outcomes", ())
            if open_gaps.intersection(outcome["intent"]["request"]["gap_ids"])]
        item["active_feedback"] = [_feedback_projection(entry) for entry in feedback
                                   if entry.get("status") not in {"handled", "superseded"}]
        if view.get("current_execution_failures"):
            item["current_execution_failures"] = [failure for failure in view["current_execution_failures"]
                                                  if failure["task_id"] not in handled]
        if proposal:
            item["proposal"] = {key: proposal[key] for key in (
                "problem", "anchor_id", "subjects", "selection", "no_progress", "revision_progress", "resources") if key in proposal}
            item["proposal"]["current_artifacts"] = [
                {key: record[key] for key in ("artifact_id", "kind", "subject_id", "family_id", "version", "review_status")
                 if key in record}
                for record in proposal.get("artifacts", ()) if record.get("current")]
            work = proposal.get("work_status", {})
            item["proposal"]["scientific_blockers"] = work.get("scientific_blockers", [])
            item["proposal"]["pending_challenges"] = work.get("pending_challenges", [])
        research.append(item)
    active = set(value["pending_task_ids"]) | (set(value["blocked_task_ids"]) - handled)
    return {"run_id": value["run_id"], "goal": value["goal"], "paused": value["paused"],
            "stopped": value["stopped"], "pending_task_ids": value["pending_task_ids"],
            "blocked_task_ids": [key for key in value["blocked_task_ids"] if key not in handled],
            "tasks": [{key: task[key] for key in ("task_id", "target_id", "subject_id", "role", "work_kind")}
                      for task in value["tasks"] if task["task_id"] in active],
            "research": research}


def _get(db, key):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _put(repo, key, value):
    with repo.workspace.transaction() as db:
        old = _get(db, key)
        if old is not None and old != value:
            raise FrameworkError("identity_conflict", "Policy context identity changed")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, dump(value)))


def _snapshot_key(repo, round_index):
    return f"policy-memory-snapshot:{repo.run_id}:{round_index}"


def packet(snapshot, reference):
    return {"role": "policy", "goal": snapshot["goal"], "round_index": snapshot["round_index"],
            "observation": snapshot["projection"], "legal_actions": snapshot["legal_actions"],
            "memory_directory": snapshot["memory_directory"], "snapshot": reference,
            "memory_rules": "Memory is advisory. Read exact versions when needed. It grants no scientific acceptance, "
                            "capability, budget, or action outside the supplied legal_actions."}


def _scientific_snapshot(value):
    # This turn's accounted model fees change available money. Admission still
    # checks the current ledger; they do not make the scientific input stale.
    return {**value, "research": [{**view, **({"proposal": {
        key: item for key, item in view["proposal"].items() if key != "resources"}}
        if "proposal" in view else {})} for view in value["research"]]}


async def prepare(repo, task, round_index, observation, legal_actions):
    from .research_memory import search_memory
    key = _snapshot_key(repo, round_index)
    with repo.workspace.connection() as db:
        reference = _get(db, key)
    if reference is None:
        directory = await search_memory(repo, task)
        snapshot = {"schema_version": "edara.policy-memory-snapshot/v1", "run_id": repo.run_id,
                    "task_id": task.task_id, "goal": task.goal, "round_index": round_index,
                    "observation": observation.model_dump(mode="json"), "legal_actions": legal_actions,
                    "projection": project_observation(observation), "memory_directory": directory}
        reference = repo.blobs.put(snapshot).model_dump(mode="json")
        _put(repo, key, reference)
    else:
        snapshot = repo.blobs.get(ScopedBlob.model_validate(reference))
    if (snapshot["observation"] != observation.model_dump(mode="json") or
            snapshot["legal_actions"] != legal_actions or snapshot["task_id"] != task.task_id):
        raise FrameworkError("identity_conflict", "Policy round cannot replace its frozen observation")
    return packet(snapshot, reference), reference


def register_model(repo, task, operation_id, previous, reference):
    with repo.workspace.connection() as db:
        row = repo._operation(db, operation_id, task.task_id)
        if not row["response_ref"]:
            raise FrameworkError("unbound_response", "Policy memory step requires a received response")
        request_ref = json.loads(row["request_ref"])
    _put(repo, "policy-memory-operation:" + operation_id,
         {"snapshot": reference, "previous_operation_id": previous, "request_ref": request_ref})


def _receipt_key(operation_id, call_id):
    return "policy-memory-tool:" + digest([operation_id, call_id])


async def invoke_tool(repo, task, calls, operation_id, call, reference):
    from .research_memory import read_memory, search_memory, summarize_memory
    name, arguments = call["name"], call["args"]
    key = _receipt_key(operation_id, call["id"])
    tool_id = task.task_id + "/memory/" + digest([operation_id, call["id"]])
    repo.record_tool_use(task, tool_id, name, arguments)
    with repo.workspace.connection() as db:
        old = _get(db, key)
    if old is not None:
        if any(old[field] != value for field, value in {
            "snapshot": reference, "operation_id": operation_id, "call_id": call["id"],
            "name": name, "arguments": arguments, "tool_operation_id": tool_id}.items()):
            raise FrameworkError("identity_conflict", "Policy memory tool identity changed")
        result = repo.blobs.get(ScopedBlob.model_validate(old["result_ref"]))
    else:
        if name == "search_memory":
            result = await search_memory(repo, task, **arguments)
        elif name == "read_memory":
            if arguments.get("summarize", False):
                result = await summarize_memory(repo, task, calls, arguments["memory_id"])
            else:
                result = await read_memory(repo, task, arguments["memory_id"])
        else:
            raise FrameworkError("unauthorized", "Policy can only search or read memory")
        summary_operation = result.get("summary", {}).get("operation_id")
        summary_operations = []
        if summary_operation:
            with repo.workspace.connection() as db:
                own = db.execute("SELECT 1 FROM operations WHERE operation_id=? AND run_id=? AND task_id=?",
                                 (summary_operation, repo.run_id, task.task_id)).fetchone()
            if own and not calls.ledger.row(summary_operation)["consumed_by"]:
                summary_operations.append(summary_operation)
        old = {"snapshot": reference, "operation_id": operation_id, "call_id": call["id"],
               "name": name, "arguments": arguments, "tool_operation_id": tool_id,
               "result_ref": repo.blobs.put(result).model_dump(mode="json"),
               "status": "success",
               "summary_operations": summary_operations}
        _put(repo, key, old)
    # Canonical text also survives replay from sorted immutable blobs. Native
    # ToolNode's dict serialization would otherwise reorder a saved result.
    return dump({"memory_receipt": key, "result": result})


def record_tool_error(repo, task, operation_id, call, reference, error):
    """A schema-invalid read is an audited feedback result, with no execution."""
    key = _receipt_key(operation_id, call["id"])
    tool_id = task.task_id + "/memory/" + digest([operation_id, call["id"]])
    repo.record_tool_use(task, tool_id, call["name"], call["args"])
    result = {"code": "invalid_model_output", "tool": call["name"],
              "diagnostics": error.errors(include_input=False, include_context=False, include_url=False),
              "instruction": "Correct the tool arguments using its supplied schema; no search or read was executed."}
    receipt = {"snapshot": reference, "operation_id": operation_id, "call_id": call["id"],
               "name": call["name"], "arguments": call["args"], "tool_operation_id": tool_id,
               "result_ref": repo.blobs.put(result).model_dump(mode="json"), "status": "error", "summary_operations": []}
    _put(repo, key, receipt)
    return dump({"memory_receipt": key, "result": result})


def ancestors(db, operation_id):
    record = _get(db, "policy-memory-operation:" + operation_id)
    previous = record["previous_operation_id"] if record else None
    result = [previous] if previous else []
    for row in db.execute("SELECT value FROM metadata WHERE key LIKE 'policy-memory-tool:%'"):
        receipt = json.loads(row[0])
        if receipt["operation_id"] == operation_id:
            result.extend(receipt.get("summary_operations", ()))
    return tuple(result)


def _message_value(row):
    data = row["data"]
    return {"type": row["type"], **{key: data.get(key) for key in
            ("content", "tool_calls", "invalid_tool_calls", "additional_kwargs")}}


def _memory_operation(repo, db, operation_id):
    from .format_repair import repair_row_for_operation
    from .policy_feedback import original_operation
    seen = set()
    while operation_id:
        if operation_id in seen:
            raise FrameworkError("identity_conflict", "Cycle in Policy context bindings")
        seen.add(operation_id)
        if _get(db, "policy-memory-operation:" + operation_id) is not None:
            return operation_id
        found = repair_row_for_operation(db, repo.run_id, operation_id)
        operation_id = found[0]["original_operation_id"] if found else original_operation(db, operation_id)
    raise FrameworkError("unbound_context", "Policy decision has no frozen memory context")


def validate_observation(repo, db, root, request, round_index, observation, call_id):
    """Check actual delivered messages, exact read receipts, menu and full snapshot."""
    from .research_memory import enabled
    expected = {"role": "policy", "goal": root.goal, "round_index": round_index,
                "observation": observation.model_dump(mode="json"), "legal_actions": repo.legal_actions(observation)}
    if not enabled(repo):
        humans = [m["data"]["content"] for m in request.get("messages", ()) if m["type"] == "human"]
        try:
            value = json.loads(humans[0]) if len(humans) == 1 else None
        except (TypeError, ValueError):
            value = None
        if value != expected or observation.run_id != repo.run_id:
            raise FrameworkError("unbound_observation", "Decision differs from the actually prepared Policy observation")
        return True
    reference = _get(db, _snapshot_key(repo, round_index))
    if reference is None:
        raise FrameworkError("unbound_observation", "Policy snapshot is missing")
    snapshot = repo.blobs.get(ScopedBlob.model_validate(reference))
    if (snapshot.get("observation") != expected["observation"] or
            snapshot.get("legal_actions") != expected["legal_actions"] or snapshot.get("task_id") != root.task_id or
            snapshot.get("projection") != project_observation(observation)):
        raise FrameworkError("unbound_observation", "Policy snapshot differs from its full observation or projection")
    current = _scientific_snapshot(repo._observe(db).model_dump(mode="json")) == _scientific_snapshot(expected["observation"])
    operation_id = _memory_operation(repo, db, call_id)
    checked, current_request = set(), request
    while operation_id:
        if operation_id in checked:
            raise FrameworkError("identity_conflict", "Cycle in Policy memory model steps")
        checked.add(operation_id)
        binding = _get(db, "policy-memory-operation:" + operation_id)
        row = repo._operation(db, operation_id, root.task_id)
        saved = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
        if binding is None:
            # A correction may request another memory read. Its existing
            # feedback/format binding verifies the exact request prefix; keep
            # following that lineage rather than creating a fresh context.
            from .format_repair import original_request
            if saved != current_request:
                raise FrameworkError("unbound_context", "Policy correction request changed")
            current_request = original_request(repo, db, operation_id, saved)
            operation_id = _memory_operation(repo, db, operation_id)
            continue
        if (binding is None or binding["snapshot"] != reference or
                binding["request_ref"] != json.loads(row["request_ref"]) or saved != current_request):
            raise FrameworkError("unbound_context", "Policy memory request does not match its saved operation")
        messages = saved.get("messages", [])
        previous = binding["previous_operation_id"]
        if previous is None:
            humans = [m["data"]["content"] for m in messages if m["type"] == "human"]
            try:
                delivered = json.loads(humans[0]) if len(humans) == 1 else None
            except (TypeError, ValueError):
                delivered = None
            if delivered != packet(snapshot, reference) or any(m["type"] not in {"system", "human"} for m in messages):
                raise FrameworkError("unbound_observation", "Delivered Policy projection or menu changed")
            return current
        prior_row = repo._operation(db, previous, root.task_id)
        prior = repo.blobs.get(ScopedBlob.model_validate_json(prior_row["request_ref"]))
        response = repo.blobs.get(ScopedBlob.model_validate_json(prior_row["response_ref"]))
        prefix, tail = prior["messages"], messages[len(prior["messages"]):]
        if (messages[:len(prefix)] != prefix or saved["model_identity"] != prior["model_identity"] or
                saved.get("tools") != prior.get("tools") or len(tail) < 2 or
                _message_value(tail[0]) != _message_value(response)):
            raise FrameworkError("unbound_context", "Policy memory transcript lost its exact preceding response")
        tool_calls = response["data"].get("tool_calls", ())
        if len(tail) != 1 + len(tool_calls):
            raise FrameworkError("unbound_context", "Policy memory tool results are incomplete")
        for call, tool_message in zip(tool_calls, tail[1:]):
            key = _receipt_key(previous, call["id"])
            receipt = _get(db, key)
            if receipt is None or any(receipt[field] != value for field, value in {
                "snapshot": reference, "operation_id": previous, "call_id": call["id"],
                "name": call["name"], "arguments": call["args"]}.items()):
                raise FrameworkError("unbound_context", "Policy memory read receipt is missing or changed")
            tool = db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?",
                              (repo.run_id, receipt["tool_operation_id"])).fetchone()
            if tool is None or tuple(tool) != (root.task_id, call["name"], dump(call["args"])):
                raise FrameworkError("unbound_context", "Policy memory read has no matching tool audit")
            result = repo.blobs.get(ScopedBlob.model_validate(receipt["result_ref"]))
            data = tool_message["data"]
            try:
                output = json.loads(data["content"])
            except (KeyError, TypeError, ValueError):
                output = None
            if (tool_message["type"] != "tool" or data.get("tool_call_id") != call["id"] or
                    data.get("name") != call["name"] or data.get("status", "success") != receipt.get("status", "success") or
                    output != {"memory_receipt": key, "result": result}):
                raise FrameworkError("unbound_context", "Policy did not receive the recorded memory result")
        operation_id, current_request = previous, prior
