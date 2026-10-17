"""Atomic admission of local reads; execution remains the framework ToolNode."""
import json
from pydantic import Field, ValidationError

from ..domain.contracts import Contract, FrameworkError
from ..literature.directory import DEFAULT_LOCATION_PAGE, MAX_LOCATION_PAGE
from .run_repository import dump


class EmptyInput(Contract):
    pass


class ReadSpanInput(Contract):
    span_id: str = Field(min_length=1)


class ReadArtifactInput(Contract):
    artifact_id: str = Field(min_length=1)


class LocateInput(Contract):
    query: str = ""
    document_id: str | None = None
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=DEFAULT_LOCATION_PAGE, ge=1, le=MAX_LOCATION_PAGE, strict=True)


LOCAL_READ_INPUTS = {"catalog": EmptyInput, "artifacts": EmptyInput,
                     "read_span": ReadSpanInput, "read_artifact": ReadArtifactInput, "locate": LocateInput}


def authorize_read(repo, db, task, name, arguments):
    if name not in LOCAL_READ_INPUTS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use local read: {name}")
    try:
        LOCAL_READ_INPUTS[name].model_validate(arguments)
    except ValidationError as error:
        raise FrameworkError("invalid_model_output", "Tool arguments violate the contract") from error
    repo._package(db, task)  # Also checks the exact saved Task identity.
    if name == "read_span":
        allowed = {span.span_id for document in repo._documents(db, task) for span in document.spans}
        if arguments["span_id"] not in allowed:
            raise FrameworkError("scope_violation", "Source span lies outside the task package")
    elif name == "read_artifact":
        repo._authorize_artifact_read(db, task, arguments["artifact_id"])
    elif name == "locate" and arguments.get("document_id") is not None:
        if arguments["document_id"] not in {document.document_id for document in repo._documents(db, task)}:
            raise FrameworkError("scope_violation", "Location document lies outside the task package")


def admit_batch(repo, task, calls):
    """Reserve all new tool identities or none, never claim they were executed."""
    identities = [call.get("id") for call in calls]
    if (not calls or any(not isinstance(key, str) or not key.strip() for key in identities)
            or len(set(identities)) != len(identities)):
        raise FrameworkError("invalid_model_output", "A read batch requires unique stable tool call identities")
    with repo.workspace.transaction() as db:
        package = repo._package(db, task)
        selector = json.loads(repo._question(db, task.target_id)["data"]).get("selector", "lexical")
        if any(call["name"] == "locate" for call in calls) and (package.selector != "lexical" or selector != "lexical"):
            raise FrameworkError("invalid_model_output", "Only the local lexical selector may be batched")
        if db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",
                      (repo.run_id, task.task_id)).fetchone()[0]:
            raise FrameworkError("cancelled", "A cancelled task cannot admit a read batch")
        repo.check_dispatch_dependencies(db, task)
        pending = []
        for call in calls:
            authorize_read(repo, db, task, call["name"], call["args"])
            identity = f"{task.task_id}/{call['id']}"
            value = (task.task_id, call["name"], dump(call["args"]))
            old = db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?",
                             (repo.run_id, identity)).fetchone()
            if old:
                if tuple(old) != value:
                    raise FrameworkError("identity_conflict", "Tool identity changed")
            else:
                pending.append((repo.run_id, identity, *value))
        count = db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?",
                           (repo.run_id, task.task_id)).fetchone()[0]
        if task.resources.max_tool_calls is not None and count + len(pending) > task.resources.max_tool_calls:
            raise FrameworkError("resource_limit", "Entire read batch exceeds the remaining tool allowance")
        db.executemany("INSERT INTO tools VALUES (?,?,?,?,?)", pending)


def validate_read_batch(response, task, repo, available_tools):
    names = {call["name"] for call in response.tool_calls}
    if (response.response_metadata.get("response_protocol") == "single_action_json/v1"
            or not names <= LOCAL_READ_INPUTS.keys() or not names <= available_tools.keys()):
        raise FrameworkError("invalid_model_output", "Only local reads may be batched; every other tool requires exactly one call")
    if repo is None:
        raise FrameworkError("unauthorized", "A read batch requires the task's saved repository authorization")
    repo.record_readonly_batch(task, response.tool_calls)


def missing_span_feedback(response, task, repo):
    """Classify a nonexistent local key, never an authority or quota failure.

    The original response stays untouched. Inspect the *whole* batch before
    permitting ToolNode to return errors; no tool or source read is recorded.
    """
    calls = response.tool_calls
    if (response.invalid_tool_calls or not calls or any(call.get("name") != "read_span" for call in calls)
            or len(calls) > 1 and response.response_metadata.get("response_protocol") == "single_action_json/v1"):
        return None
    identities = [call.get("id") for call in calls]
    if (any(not isinstance(key, str) or not key.strip() for key in identities)
            or len(set(identities)) != len(identities)):
        return None
    with repo.workspace.connection() as db:
        db.execute("BEGIN")
        repo._package(db, task)
        if "read_span" not in task.allowed_capabilities:
            return None
        if db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",
                      (repo.run_id, task.task_id)).fetchone()[0]:
            raise FrameworkError("cancelled", "A cancelled task cannot receive read feedback")
        repo.check_dispatch_dependencies(db, task)
        docs = {document.document_id: {span.span_id for span in document.spans}
                for document in repo._documents(db, task)}
        missing, pending = [], 0
        for call in calls:
            try:
                args = ReadSpanInput.model_validate(call["args"])
            except ValidationError:
                return None
            document_id = args.span_id.split(":", 1)[0]
            if document_id not in docs:
                return None  # A foreign document remains a hard scope error.
            if args.span_id not in docs[document_id]:
                missing.append({"tool_call_id": call["id"], "span_id": args.span_id,
                                "document_id": document_id})
            old = db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?",
                (repo.run_id, f"{task.task_id}/{call['id']}")).fetchone()
            if old is not None and tuple(old) != (task.task_id, call["name"], dump(call["args"])):
                raise FrameworkError("identity_conflict", "Tool identity changed")
            pending += old is None
        count = db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?",
                           (repo.run_id, task.task_id)).fetchone()[0]
        if task.resources.max_tool_calls is not None and count + pending > task.resources.max_tool_calls:
            raise FrameworkError("resource_limit", "Entire rejected read batch exceeds the remaining tool allowance")
        if not missing:
            return None
        return {"error": "nonexistent_local_span", "invalid_spans": missing,
            "batch_executed": False, "source_text_delivered": False,
            "instruction": "No read in this batch executed. Use locate for the authorized document and copy an exact returned span_id; do not construct IDs or infer document/span associations."}


def rejected_span_message(request, task, repo):
    from langchain_core.messages import AIMessage, ToolMessage

    messages = request.state.get("messages", [])
    response = next((message for message in reversed(messages) if isinstance(message, AIMessage)), None)
    if response is None or not any(call == request.tool_call for call in response.tool_calls):
        return None
    feedback = missing_span_feedback(response, task, repo)
    if feedback is None:
        return None
    return ToolMessage(content=json.dumps(feedback, ensure_ascii=False, sort_keys=True),
        tool_call_id=request.tool_call["id"], name="read_span", status="error")
