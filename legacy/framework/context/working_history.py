"""Exact task-scoped working-history references; never scientific evidence."""
from __future__ import annotations

import asyncio
import hashlib
import json

from langchain_core.messages import ToolMessage, messages_to_dict

from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from ..storage.blobs import canonical


CONTRACT = "edara.research-memory/v1"


def enabled(repo):
    settings = getattr(repo, "runtime_settings", None)
    return bool(settings and settings().get("memory_contract") == CONTRACT)


def save_history(repo, task, kind, content):
    """Record complete original messages before any prompt compaction."""
    payload = {"contract": CONTRACT, "run_id": task.run_id, "task_id": task.task_id,
               "kind": kind, "content": content}
    reference = repo.blobs.put(payload)
    identity = "working-history:" + reference.sha256
    value = {"reference_id": identity, "run_id": task.run_id, "task_id": task.task_id,
             "kind": kind, "blob": reference.model_dump(mode="json")}
    with repo.workspace.transaction() as db:
        if repo._task(db, task.task_id) != task:
            raise FrameworkError("unauthorized", "Working history belongs to a different saved task")
        key = f"working-history:{task.run_id}:{task.task_id}:{identity}"
        encoded = canonical(value).decode()
        old = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        if old and old[0] != encoded:
            raise FrameworkError("identity_conflict", "Working history reference changed")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, encoded))
    return {"reference_id": identity, "kind": kind, "content_bytes": reference.size_bytes}


def read_working_history(repo, task, reference_id):
    if not enabled(repo) or "read_working_history" not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", "Task cannot read working history")
    key = f"working-history:{task.run_id}:{task.task_id}:{reference_id}"
    with repo.workspace.connection() as db:
        if repo._task(db, task.task_id) != task:
            raise FrameworkError("unauthorized", "Working history task authorization changed")
        row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    if row is None:
        raise FrameworkError("unauthorized", "Working history reference was not granted to this task")
    value = json.loads(row[0])
    reference = ScopedBlob.model_validate(value["blob"])
    if ((value["run_id"], value["task_id"], value["reference_id"]) != (task.run_id, task.task_id, reference_id)
            or reference_id != "working-history:" + reference.sha256):
        raise FrameworkError("identity_conflict", "Working history grant has conflicting ownership")
    payload = repo.blobs.get(reference)
    if ((payload.get("contract"), payload.get("run_id"), payload.get("task_id")) != (CONTRACT, task.run_id, task.task_id)
            or payload.get("kind") != value["kind"]):
        raise FrameworkError("identity_conflict", "Working history content has conflicting ownership")
    return {"reference_id": reference_id, **payload, "advisory": True,
            "meaning": "Original working history only; scientific use still requires authorized artifact/source reads."}


def history_receipts(repo, task, state, selected):
    """Only real checkpoint ToolMessages can create a tool-result reference."""
    rows = {row["tool_call_id"]: row for row in state.get("summary_tool_results", [])}
    for message in selected:
        if not isinstance(message, ToolMessage):
            continue
        wire = messages_to_dict([message])[0]
        fingerprint = hashlib.sha256(canonical(wire)).hexdigest()
        prior = rows.get(message.tool_call_id)
        if prior and prior.get("message_sha256") != fingerprint:
            raise FrameworkError("invalid_summary", "Tool receipt identity has conflicting original messages")
        reference = save_history(repo, task, "tool_message", wire)
        rows[message.tool_call_id] = {"name": message.name, "tool_call_id": message.tool_call_id,
            "status": message.status, "message_sha256": fingerprint, **reference}
    return list(rows.values())


def compact_history(repo, task, state, selected):
    """Reference large bodies without dropping the oldest messages first."""
    complete = save_history(repo, task, "message_history", messages_to_dict(selected))
    references = {item["reference_id"]: item for item in state.get("working_history_refs", [])}
    references[complete["reference_id"]] = {**complete, "message_count": len(selected)}
    receipts = history_receipts(repo, task, state, selected)
    by_call = {row["tool_call_id"]: row for row in receipts}
    # Retain short notes at every position. Large original messages remain
    # individually readable; the summary cannot certify their unseen details.
    inline_limit = min(8192, max(256, 500_000 // max(1, len(selected))))
    quoted = []
    for message, wire in zip(selected, messages_to_dict(selected)):
        if isinstance(message, ToolMessage):
            quoted.append({"kind": "working_tool_reference", **by_call[message.tool_call_id]})
        elif len(canonical(wire)) <= inline_limit:
            quoted.append(wire)
        else:
            ref = save_history(repo, task, "message", wire)
            references[ref["reference_id"]] = ref
            quoted.append({"kind": "working_message_reference", "role": wire["type"],
                           "message_id": wire["data"].get("id"), **ref})
    return quoted, receipts, list(references.values())


def pinned_obligations(package):
    """Program-owned obligations are not reconstructed from model summaries."""
    value = package.model_dump(mode="json")
    fields = ("obligations", "conditions", "counterevidence", "gaps", "review_findings",
              "dependency_findings", "review_obligations", "finding_sources")
    return {key: value[key] for key in fields if value.get(key)}


def authorize_memory_tool(repo, task, name, arguments):
    from ..domain.memory import SearchMemoryInput, ReadMemoryInput, ReadWorkingHistoryInput
    from pydantic import ValidationError
    schemas = {"search_memory": SearchMemoryInput, "read_memory": ReadMemoryInput,
               "read_working_history": ReadWorkingHistoryInput}
    if not enabled(repo) or name not in task.allowed_capabilities or name not in schemas:
        raise FrameworkError("unavailable_capability", f"Task cannot use memory tool: {name}")
    try:
        schemas[name].model_validate(arguments)
    except ValidationError as error:
        raise FrameworkError("invalid_model_output", "Memory tool arguments violate their contract") from error
    if repo.task(task.task_id) != task:
        raise FrameworkError("unauthorized", "Memory task differs from its saved authorization")


def memory_tool_definitions(repo, task, calls):
    if not enabled(repo):
        return []

    async def search_memory(query: str = "", kind: str = "all", limit: int = 10, offset: int = 0):
        from ..storage.research_memory import search_memory as search
        return await search(repo, task, query=query, kind=kind, limit=limit, offset=offset)

    async def read_memory(memory_id: str, summarize: bool = False):
        from ..storage.research_memory import read_memory as read, summarize_memory
        return (await summarize_memory(repo, task, calls, memory_id) if summarize
                else await read(repo, task, memory_id))

    async def read_history(reference_id: str):
        return await asyncio.to_thread(read_working_history, repo, task, reference_id)

    return [
        ("search_memory", search_memory, "Search authorized research history. Results are advisory; use exact scientific reads before relying on evidence."),
        ("read_memory", read_memory, "Read a granted exact memory. summarize=true requests a recorded, budgeted advisory summary; it never approves scientific claims."),
        ("read_working_history", read_history, "Read an exact reference from this task's working-history index. This returns original messages, not new scientific evidence."),
    ]
