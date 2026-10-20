"""Recorded correction of an inadmissible Policy choice, never a chosen fallback."""
import json
from langchain_core.messages import HumanMessage, ToolMessage, messages_from_dict, messages_to_dict
from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .run_repository import dump

SHAPE_HISTORY_SCHEMA = "edara.policy-shape-history/v1"


def shape_history_key(repo, messages):
    humans = [message.content for message in messages if isinstance(message, HumanMessage)]
    if not humans:
        raise FrameworkError("unbound_context", "Policy correction lost its original observation")
    return "policy-shape-history:" + repo.run_id + ":" + digest(humans[0])


def _shape_history(db, key):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return json.loads(row[0])["history"] if row else []


def shape_history_exists(repo, messages):
    key = shape_history_key(repo, messages)
    with repo.workspace.connection() as db:
        return db.execute("SELECT 1 FROM metadata WHERE key=?", (key,)).fetchone() is not None


def defect_subset(current, previous):
    """Strict structural reduction inside one action; no wording/choice evidence."""
    if not isinstance(current, dict) or not isinstance(previous, dict):
        return False
    previous_action = previous.get("action")
    current_action = current.get("action")
    if previous_action is not None and current_action != previous_action:
        return False
    current_extra = dict(current.get("extra") or {})
    previous_extra = dict(previous.get("extra") or {})
    current_defects = {tuple(item) for item in current.get("defects") or []}
    previous_defects = {tuple(item) for item in previous.get("defects") or []}
    for container, count in current_extra.items():
        if not isinstance(count, int) or count > previous_extra.get(container, 0):
            return False
    if not current_defects <= previous_defects:
        return False
    reduced_extra = sum(current_extra.values()) < sum(previous_extra.values())
    reduced_defects = bool(previous_defects - current_defects)
    return reduced_extra or reduced_defects


def find_b_baseline(db, repo, history, operation_id):
    """Follow actual correction bindings across intermediate non-B lanes."""
    if not history:
        return None
    current = operation_id
    seen = set()
    while current:
        if current in seen:
            raise FrameworkError("identity_conflict", "Cycle in the correction binding chain")
        seen.add(current)
        for record in reversed(history):
            if record.get("operation_id") == current:
                return record
        prior = original_operation(db, current)
        if prior is None:
            from .format_repair import repair_row_for_operation
            found = repair_row_for_operation(db, repo.run_id, current)
            prior = found[0]["original_operation_id"] if found is not None else None
        if prior is None:
            # Read-only memory steps remain on the same observed Policy chain;
            # they cannot turn an old structural defect into a fresh baseline.
            binding = db.execute("SELECT value FROM metadata WHERE key=?",
                                 ("policy-memory-operation:" + current,)).fetchone()
            prior = json.loads(binding[0]).get("previous_operation_id") if binding else None
        current = prior
    raise FrameworkError("identity_conflict",
        "No Policy structural baseline found on the actual correction chain; binding is missing or broken")


async def correct(calls, operation_id, task, messages, error, *, model_identity, shape_signature=None):
    repo = calls.repository
    identity = operation_id + "/decision-correction"
    with repo.workspace.transaction() as db:
        repo._check_task(db,task)
        original = repo._operation(db,operation_id,task.task_id)
        if task.role != "policy" or original["phase"] != "received" or not original["response_ref"]:
            raise FrameworkError("outcome_unknown","Policy correction requires a settled original decision response")
        request = repo.blobs.get(ScopedBlob.model_validate_json(original["request_ref"]))
        if request.get("messages") != messages_to_dict(messages) or request.get("model_identity") != model_identity:
            raise FrameworkError("identity_conflict","Policy correction changed its original observation or model")
        response_data = repo.blobs.get(ScopedBlob.model_validate_json(original["response_ref"]))
        response = messages_from_dict([response_data])[0]
        from ..providers.live import _json
        proposed = (response.tool_calls[0]["args"] if not response.invalid_tool_calls
                    and len(response.tool_calls) == 1 and response.tool_calls[0]["name"] == "DecisionDraft"
                    else _json(response.content))
        choice = {key:value for key,value in proposed.items() if key != "reason"}
        # The first human is the complete original observation, retained in all
        # correction prefixes. Rephrasing a rejected choice is not progress.
        humans=[message.content for message in messages if isinstance(message,HumanMessage)]
        fingerprint=digest([humans[0],choice])
        key="policy-selection-correction:"+repo.run_id+":"+fingerprint
        existing=db.execute("SELECT value FROM metadata WHERE key=?",(key,)).fetchone()
        record={"schema_version":"edara.policy-selection-feedback/v1", "original_operation_id":operation_id,
            "operation_id":identity,"original_response":json.loads(original["response_ref"]),
            "diagnostic":str(error),"error_code":error.code,"choice_fingerprint":fingerprint}
        if existing and json.loads(existing[0]) != record:
            raise FrameworkError("policy_no_progress","The same rejected choice already received exact feedback for this observation")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)",(key,dump(record)))
        binding_key="policy-correction-operation:"+identity
        saved=db.execute("SELECT value FROM metadata WHERE key=?",(binding_key,)).fetchone()
        if saved and json.loads(saved[0]) != record:
            raise FrameworkError("identity_conflict","Policy correction identity changed")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)",(binding_key,dump(record)))
        if shape_signature is not None:
            content_fingerprint = digest(proposed)
            history_key = shape_history_key(repo, messages)
            history = _shape_history(db, history_key)
            matches = [item for item in history if item.get("operation_id") == operation_id]
            if matches:
                if any(item.get("content_fingerprint") != content_fingerprint for item in matches):
                    raise FrameworkError("identity_conflict",
                        "The same Policy correction operation produced different content")
                if any(item.get("signature") != shape_signature for item in matches):
                    raise FrameworkError("identity_conflict",
                        "The same Policy correction content has a different structural diagnosis")
            else:
                baseline = find_b_baseline(db, repo, history, operation_id)
                if baseline is not None and not defect_subset(shape_signature, baseline["signature"]):
                    raise FrameworkError("policy_no_progress",
                        "The Policy structural defect set did not strictly shrink")
                history.append({"operation_id": operation_id,
                                "content_fingerprint": content_fingerprint,
                                "signature": shape_signature})
                db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                           (history_key, dump({"schema_version": SHAPE_HISTORY_SCHEMA,
                                               "history": history})))
    correction = [*messages, response]
    if response.tool_calls:
        call = response.tool_calls[0]
        correction.append(ToolMessage(content="Validation failed before decision admission: " + str(error),
                                      tool_call_id=call["id"], name=call["name"]))
    correction.append(HumanMessage(content=json.dumps({"kind":"policy_selection_feedback",
        "original_operation_id":operation_id,"code":error.code,"diagnostic":str(error),
        "instruction":"Your prior choice was not admitted and changed no scientific state. Choose only from the exact supplied legal_actions. A pending new review is not a repeat of a completed old review. Ordinary stop is unavailable while admissible work remains. Do not invent assignments or permissions; choose the next scientific action yourself."},sort_keys=True)))
    async def forbidden():
        raise FrameworkError("unrecorded_live_call","Policy reselection uses the recorded boundary")
    response=await calls.invoke(identity,task,correction,request.get("tools", []),forbidden,model_identity=model_identity,parameters={})
    return response,identity,correction


def original_operation(db, operation_id):
    row=db.execute("SELECT value FROM metadata WHERE key=?",("policy-correction-operation:"+operation_id,)).fetchone()
    return json.loads(row[0])["original_operation_id"] if row else None
