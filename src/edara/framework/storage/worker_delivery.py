"""Read-only proof of material delivered to the original scientific worker.

Working summaries and format repairs have accounting authority, not scientific
reading authority. The saved normal worker request remains the delivery record.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_from_dict

from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob, Task


def verified_worker_request(repo, task, operation_row, *, db=None):
    """Return a received, task-bound worker request; non-worker calls return None.

    Live calls must have a captured original HTTP response and an exactly verified
    logical-to-wire projection. Simulation requests remain logical fixture evidence
    only; they never provide a missing-wire fallback for live work.
    """
    if db is None:
        with repo.workspace.connection() as connection:
            return verified_worker_request(repo, task, operation_row, db=connection)
    row = dict(operation_row)
    if (row.get("run_id"), row.get("task_id")) != (repo.run_id, task.task_id) or task.run_id != repo.run_id:
        raise FrameworkError("identity_conflict", "Worker delivery belongs to another run or task")
    if task.role == "policy" or task.work_kind == "external_evaluation" or row.get("kind") != "model":
        return None
    live = repo.workspace.identity["mode"] == "live"
    if row.get("phase") not in {"received", "received_unsettled"}:
        return None
    from .format_repair import repair_row_for_operation
    repair = repair_row_for_operation(db, repo.run_id, row["operation_id"])
    if repair is not None and repair[0]["original_operation_id"] != row["operation_id"]:
        return None
    native = re.fullmatch(re.escape(task.task_id) + r"/worker/[0-9]+", row["operation_id"]) is not None
    # Fake summaries use the same synthetic model ledger as other fake calls.
    if "/summary/" in row["operation_id"] or "/format-repair" in row["operation_id"]:
        return None
    if live and not native:
        return None
    captured = (db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?",
                           (row["operation_id"],)).fetchone() if live else None)
    if live and captured is None:
        raise FrameworkError("identity_conflict", "Received live worker lacks its original HTTP response")
    if not live and not row.get("response_ref"):
        return None
    if not isinstance(row.get("send_count"), int) or row["send_count"] < 1:
        raise FrameworkError("identity_conflict", "Received worker delivery has no recorded send")
    request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
    saved = db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
    if saved is None or Task.model_validate_json(saved[0]) != task:
        raise FrameworkError("identity_conflict", "Worker delivery differs from its saved task")
    original_task = json.loads(saved[0])
    if request.get("task") is not None and request["task"] != original_task:
        raise FrameworkError("identity_conflict", "Worker request changed its original task JSON")
    if request.get("purpose") == "summary":
        return None
    if not isinstance(request.get("messages"), list) or not request["messages"]:
        raise FrameworkError("source_delivery", "Scientific worker lacks its saved input messages")
    if live:
        from ..domain.live import PreparedModelCall, RawModelResponse
        from ..providers.live import verify_prepared_call
        from .live_binding import config_for, select_profile
        config = config_for(repo, db)
        if config is None or request.get("provider_mode") != "live" or request.get("task") != original_task:
            raise FrameworkError("identity_conflict", "Live worker delivery lacks its frozen role and task binding")
        purpose, profile = select_profile(config, task, request.get("model_identity"))
        if purpose != task.role or request.get("purpose") != purpose:
            raise FrameworkError("identity_conflict", "Scientific delivery uses another model role")
        try:
            prepared = PreparedModelCall.model_validate(request.get("prepared_call"))
            if (prepared.account_id != row["account_id"] or prepared.rate_group != row["rate_group"]
                    or prepared.quote.model_dump(mode="json") != json.loads(row["quote"])):
                raise FrameworkError("identity_conflict", "Worker wire differs from its recorded account or quote")
            if prepared.capacity_decision is not None:
                budget = prepared.capacity_decision["budget_snapshot"]
                if (budget.get("operation_id"), budget.get("run_id"), budget.get("task_id")) != (
                        row["operation_id"], repo.run_id, task.task_id):
                    raise FrameworkError("identity_conflict", "Worker capacity proof belongs to another operation")
            verify_prepared_call(profile, prepared, messages=messages_from_dict(request["messages"]),
                tools=request.get("tools", []), parameters=request.get("capacity_parameters"))
            raw = RawModelResponse.model_validate(repo.blobs.get(ScopedBlob.model_validate_json(captured[0]))) if captured else None
        except (ValueError, TypeError, KeyError) as error:
            raise FrameworkError("identity_conflict", "Scientific worker delivery has an invalid original wire") from error
        if raw is None or raw.request_fingerprint != prepared.request_fingerprint:
            raise FrameworkError("identity_conflict", "Scientific worker delivery lacks its matching captured HTTP response")
        # An HTTP rejection or a gateway payload is not evidence that the
        # scientific model received its context. A truncated assistant answer
        # does prove delivery even when it has no normalized final draft.
        from ..providers.live import _body
        if not 200 <= raw.status_code < 300:
            return None
        try:
            payload = _body(raw)
        except FrameworkError:
            return None
        choices = payload.get("choices")
        if (not isinstance(payload.get("model"), str) or payload["model"].casefold() != profile.model.casefold()
                or not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
                or not isinstance(choices[0].get("message"), dict) or choices[0]["message"].get("role") != "assistant"):
            return None
    elif "prepared_call" in request:
        # Some older simulation fixtures save a simple native wire envelope.
        # It still must not contradict their logical messages. This is not a
        # substitute for the complete live profile/raw verification above.
        from ..providers.live import _messages
        body = request.get("prepared_call", {}).get("body", {})
        if body.get("messages") != _messages(messages_from_dict(request["messages"])):
            raise FrameworkError("source_delivery", "Simulation worker wire differs from its recorded logical messages")
    return request


@dataclass
class WorkerDelivery:
    sources: set = field(default_factory=set)
    artifacts: dict = field(default_factory=dict)
    packages: list = field(default_factory=list)
    operation_ids: list = field(default_factory=list)


def collect_worker_delivery(repo, db, task, call_ids, *, response_row=None):
    """Collect only typed task material and successful exact scientific reads."""
    from ..context.builder import restore_dependencies
    delivery = WorkerDelivery()

    def items(value):
        return value if isinstance(value, (list, tuple)) else ()

    def source(value):
        if not isinstance(value, dict):
            return
        ref, text = value.get("ref"), value.get("text")
        if isinstance(ref, dict) and isinstance(text, str):
            digest = hashlib.sha256(text.encode()).hexdigest()
            if ref.get("run_id") == repo.run_id and ref.get("text_sha256") == digest:
                delivery.sources.add((ref.get("document_id"), ref.get("span_id"), digest))
        for neighbor in items(value.get("context")):
            source(neighbor)

    def artifact(value):
        if isinstance(value, dict) and isinstance(value.get("artifact_id"), str) and isinstance(value.get("data"), dict):
            delivery.artifacts.setdefault(value["artifact_id"], []).append(value)

    for identity in dict.fromkeys(call_ids):
        row = (response_row if response_row is not None and identity == response_row["operation_id"]
               else repo._operation(db, identity, task.task_id))
        request = verified_worker_request(repo, task, row, db=db)
        if request is None:
            continue
        delivery.operation_ids.append(identity)
        calls = {}
        for message in messages_from_dict(request["messages"]):
            if isinstance(message, AIMessage):
                calls.update({call["id"]: call["name"] for call in message.tool_calls})
                continue
            if not isinstance(message, (HumanMessage, ToolMessage)) or not isinstance(message.content, str):
                continue
            try:
                value = json.loads(message.content)
            except (ValueError, TypeError):
                continue
            if isinstance(message, HumanMessage):
                if not isinstance(value, dict) or value.get("kind") != "task_package":
                    continue
                value = restore_dependencies(value)
                delivery.packages.append(value.get("package"))
                for reading in items(value.get("mandatory_spans")):
                    source(reading)
                original = value.get("original_source_review_submission")
                for reading in items(original.get("readings") if isinstance(original, dict) else None):
                    source(reading)
                for record in (*items(value.get("artifacts")), *items(value.get("related_artifacts"))):
                    artifact(record)
            elif message.status == "success":
                name = calls.get(message.tool_call_id)
                if message.name is not None and name != message.name:
                    raise FrameworkError("identity_conflict", "Scientific tool result lost its original worker call")
                if name == "read_span":
                    source(value)
                elif name == "read_artifact":
                    artifact(value)
    return delivery


def delivery_for_response(repo, db, task, response_row):
    """Earlier worker inputs may prove a received final draft's exact readings."""
    if (response_row["run_id"], response_row["task_id"]) != (repo.run_id, task.task_id):
        raise FrameworkError("identity_conflict", "Response delivery belongs to another run or task")
    repo._operation(db, response_row["operation_id"], task.task_id)
    identities = [row[0] for row in db.execute(
        "SELECT operation_id FROM operations WHERE run_id=? AND task_id=? AND rowid<="
        "(SELECT rowid FROM operations WHERE operation_id=?) ORDER BY rowid",
        (repo.run_id, task.task_id, response_row["operation_id"]))]
    return collect_worker_delivery(repo, db, task, identities, response_row=response_row)


def require_sources(delivery, reads, *, code="source_delivery"):
    expected = {(read.document_id, read.span_id, read.text_sha256) for read in reads}
    if not expected <= delivery.sources:
        raise FrameworkError(code, "Claimed original sources were not delivered to a received scientific worker request")


def require_package(delivery, task, package):
    from ..context.builder import context_package
    expected = context_package(task, package).model_dump(mode="json")
    if not delivery.packages or any(value != expected for value in delivery.packages):
        raise FrameworkError("unbound_package", "Scientific worker requests lack their complete frozen task package")
