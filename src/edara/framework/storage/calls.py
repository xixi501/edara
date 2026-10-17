"""Durable fake call boundary. A dispatched request without a saved reply is unknown."""
from __future__ import annotations

from langchain_core.messages import AIMessage, message_to_dict, messages_from_dict, messages_to_dict

from ..domain.contracts import BlobRef, FrameworkError
from .repository import encoded


class CallJournal:
    def __init__(self, store, fault=None):
        self.store = store
        self.fault = fault

    def invoke(self, operation_id, task, messages, tools, send):
        store = self.store
        store._check_task(task)
        request = {"model_identity": "edara-deterministic-fake/v1", "provider_mode": "fake",
                   "task": task.model_dump(mode="json"), "messages": messages_to_dict(messages),
                   "tools": tools, "parameters": {"automatic_retries": 0}}
        request_ref = store.blobs.put(request)
        with store.lock, store.db:
            row = store.db.execute("SELECT * FROM calls WHERE operation_id=?", (operation_id,)).fetchone()
            if row:
                if row["task_id"] != task.task_id or row["request_ref"] != encoded(request_ref):
                    raise FrameworkError("identity_conflict", "Call identity was reused with different input.")
                if row["phase"] == "received":
                    payload = store.blobs.get(BlobRef.model_validate_json(row["response_ref"]))
                    return messages_from_dict([payload])[0]
                if row["phase"] in {"dispatched", "outcome_unknown"}:
                    # Commit this classification before raising below.
                    store.db.execute("UPDATE calls SET phase='outcome_unknown' WHERE operation_id=?", (operation_id,))
                    unknown = True
                else:
                    unknown = False
            else:
                count = store.db.execute("SELECT COUNT(*) FROM calls WHERE task_id=?", (task.task_id,)).fetchone()[0]
                if task.resources.max_model_calls is not None and count >= task.resources.max_model_calls:
                    raise FrameworkError("resource_limit", "Task model-call limit is exhausted.")
                store.db.execute("INSERT INTO calls(operation_id,task_id,request_ref,phase) VALUES (?,?,?,'prepared')",
                                 (operation_id, task.task_id, encoded(request_ref)))
                unknown = False
        if unknown:
            raise FrameworkError("outcome_unknown", "A dispatched call has no saved response; automatic resend is disabled.")
        with store.lock, store.db:
            store.db.execute("UPDATE calls SET phase='dispatched',send_count=send_count+1 WHERE operation_id=?", (operation_id,))
        try:
            response = send()
            if self.fault:
                self.fault("after_dispatch")
            if not isinstance(response, AIMessage):
                raise FrameworkError("invalid_response", "Provider did not return an AIMessage.")
            response_ref = store.blobs.put(message_to_dict(response))
        except BaseException:
            # No retry and no release of an unknown operation. Even a process
            # crash before this update is classified on its next invocation.
            with store.lock, store.db:
                store.db.execute("UPDATE calls SET phase='outcome_unknown' WHERE operation_id=?", (operation_id,))
            raise
        with store.lock, store.db:
            store.db.execute("UPDATE calls SET phase='received',response_ref=? WHERE operation_id=?",
                             (encoded(response_ref), operation_id))
        if self.fault:
            self.fault("after_response_saved")
        return response

    def ids(self, task_id):
        return tuple(r[0] for r in self.store.db.execute(
            "SELECT operation_id FROM calls WHERE task_id=? ORDER BY rowid", (task_id,)))

    def rows(self):
        result = []
        for row in self.store.db.execute("SELECT * FROM calls ORDER BY rowid"):
            response = (self.store.blobs.get(BlobRef.model_validate_json(row["response_ref"]))
                        if row["response_ref"] else None)
            result.append({"operation_id": row["operation_id"], "task_id": row["task_id"],
                "phase": row["phase"], "send_count": row["send_count"],
                "request": self.store.blobs.get(BlobRef.model_validate_json(row["request_ref"])),
                "response": response, "paid_cost_usd": 0, "accounting_mode": "fake",
                "consumed_by": tuple(r[0] for r in self.store.db.execute(
                    "SELECT owner_id FROM consumption WHERE operation_id=? ORDER BY owner_id", (row["operation_id"],)))})
        return result
