"""Recorded correction of an inadmissible Policy choice, never a chosen fallback."""
import json
from langchain_core.messages import HumanMessage, messages_from_dict, messages_to_dict
from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .run_repository import dump


async def correct(calls, operation_id, task, messages, error, *, model_identity):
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
        proposed = _json(response.content)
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
    correction=[*messages,response,HumanMessage(content=json.dumps({"kind":"policy_selection_feedback",
        "original_operation_id":operation_id,"code":error.code,"diagnostic":str(error),
        "instruction":"Your prior choice was not admitted and changed no scientific state. Choose only from the exact supplied legal_actions. A pending new review is not a repeat of a completed old review. Ordinary stop is unavailable while admissible work remains. Do not invent assignments or permissions; choose the next scientific action yourself."},sort_keys=True))]
    async def forbidden():
        raise FrameworkError("unrecorded_live_call","Policy reselection uses the recorded boundary")
    response=await calls.invoke(identity,task,correction,[],forbidden,model_identity=model_identity,parameters={})
    return response,identity,correction


def original_operation(db, operation_id):
    row=db.execute("SELECT value FROM metadata WHERE key=?",("policy-correction-operation:"+operation_id,)).fetchone()
    return json.loads(row[0])["original_operation_id"] if row else None
