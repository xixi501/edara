"""Current maintenance diagnostics reach Policy without rewriting their history."""
import asyncio
import base64
from copy import deepcopy
import json

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.execution_maintenance import PREFIX, failure_state
from edara.framework.storage.policy_context import project_observation
from edara.framework.storage.research_memory import read_memory, search_memory, summarize_memory
from edara.framework.storage.workspace import dump
from test_native_policy_schema import EXTRACT, provided_live_workspace


ORIGINAL = {"code": "outcome_unknown", "message": "Original provider deadline lacked a complete response."}
CURRENT = {"code": "unbound_artifact", "message": "Every newly extracted scientific object needs an explicit module mapping"}


def policy_turn(repo, calls, index=None):
    async def run():
        async def hook(*_):
            pass

        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, calls, saver, hook)
            return await graph.ainvoke(None if index is None else {"round_index": index},
                {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")
    return asyncio.run(run())


class FailureFixture:
    def __init__(self, tmp_path, monkeypatch):
        self.repo, self.clock = provided_live_workspace(tmp_path, monkeypatch)
        self.calls, self.sent = AsyncCalls(self.repo), []
        monkeypatch.setattr(live, "send_raw", self.send)
        decision = policy_turn(self.repo, self.calls, 0)["decision"]
        self.task = self.repo.task(decision["task_ids"][0])
        self.repo.report_failure(self.task.task_id, ORIGINAL["code"], ORIGINAL["message"])
        self.receipt = PREFIX + "receipt:isolated-maintenance-proof"

    async def send(self, prepared, profile):
        self.sent.append(prepared)
        self.clock.advance()
        wire = json.loads(base64.b64decode(prepared.wire_base64))
        assert wire == prepared.body
        packet = json.loads(next(message["content"] for message in wire["messages"] if message["role"] == "user"))
        if packet.get("kind") == "quoted_research_memory":
            current = packet["record"]["content"]["engineering_context"]["failure_state"]["current_failure"]
            message = {"role": "assistant", "content": json.dumps({"kind": "working_summary",
                "notes": current["message"] if current else "The old failure is historical; no current maintenance failure."})}
            finish = "stop"
        else:
            step = sum(message["role"] == "assistant" for message in wire["messages"])
            if packet["round_index"] == 1 and step == 0:
                entry = next(item for item in packet["memory_directory"]["results"]
                    if item["reference"]["object_id"] == self.task.task_id)
                name, args = "read_memory", {"memory_id": entry["memory_id"]}
            else:
                name, args = "DecisionDraft", {**EXTRACT, "reason": "Continue the supplied legal extraction action."}
            message = {"role": "assistant", "content": None, "tool_calls": [{"id": f"policy-{len(self.sent)}",
                "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    def recovered(self):
        # This fixture represents an already admitted maintenance receipt. The
        # maintenance authorization/transport proof has its own integration tests.
        with self.repo.workspace.transaction() as db:
            db.execute("INSERT INTO metadata VALUES (?,?)", (PREFIX + "task:" + self.task.task_id,
                dump({"task_id": self.task.task_id, "receipt": self.receipt, "failure": ORIGINAL})))

    def failed_again(self):
        self.repo.report_failure(self.task.task_id, CURRENT["code"], CURRENT["message"])

    def states(self):
        with self.repo.workspace.connection() as db:
            return failure_state(db, self.repo.run_id, self.task.task_id)


def current_failures(repo):
    return next(view for view in repo.observe().research if view["target_id"] == "method").get("current_execution_failures", [])


def test_current_failure_observation_preserves_original_and_recovery_identity(tmp_path, monkeypatch):
    fixture = FailureFixture(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    original_package = repo.package(task)
    assert current_failures(repo) == [fixture.states()]
    assert fixture.states()["current_failure"] == ORIGINAL
    initial_observation = repo.observe()
    views = deepcopy(list(initial_observation.research))
    views[0]["author_feedback"] = [{"original_task_id": task.task_id, "status": "handled"}]
    historical = project_observation(initial_observation.model_copy(update={"research": tuple(views)}))
    assert not historical["research"][0]["current_execution_failures"]
    assert task.task_id not in historical["blocked_task_ids"]
    assert not any(item["task_id"] == task.task_id for item in historical["tasks"])
    fixture.recovered()
    assert current_failures(repo) == [] and task.task_id in repo.observe().pending_task_ids
    assert fixture.states() == {"task_id": task.task_id, "original_failure": ORIGINAL,
        "current_failure": None, "maintenance_receipt": fixture.receipt}
    fixture.failed_again()
    state = fixture.states()
    assert state == {"task_id": task.task_id, "original_failure": ORIGINAL,
        "current_failure": CURRENT, "maintenance_receipt": fixture.receipt}
    assert current_failures(repo) == [state]
    assert task.task_id in repo.observe().blocked_task_ids
    assert repo.package(task) == original_package and repo.task(task.task_id) == task
    with repo.workspace.connection() as db:
        assert dict(db.execute("SELECT code,message FROM failures WHERE run_id=? AND task_id=?",
            (repo.run_id, task.task_id)).fetchone()) == ORIGINAL
        assert failure_state(db, "other-run", task.task_id) is None
    observed = repo.observe()
    views = deepcopy(list(observed.research))
    views[0]["author_feedback"] = [{"original_task_id": task.task_id, "status": "superseded"}]
    projected = project_observation(observed.model_copy(update={"research": tuple(views)}))
    assert projected["research"][0]["current_execution_failures"] == [state]
    assert task.task_id in projected["blocked_task_ids"]
    assert any(item["task_id"] == task.task_id for item in projected["tasks"])


def test_policy_wire_and_memory_use_current_failure_without_reusing_old_summary(tmp_path, monkeypatch):
    fixture = FailureFixture(tmp_path, monkeypatch)
    repo, root = fixture.repo, fixture.repo.root_task()
    found = asyncio.run(search_memory(repo, root, kind="engineering"))["results"][0]
    identity = found["memory_id"]
    original_read = asyncio.run(read_memory(repo, root, identity))
    summary = asyncio.run(summarize_memory(repo, root, fixture.calls, identity))
    assert summary["summary"]["status"] == "ready"
    assert summary["summary"]["notes"] == ORIGINAL["message"]
    original_summary = deepcopy(fixture.calls.ledger.row(summary["summary"]["operation_id"]))
    with repo.workspace.connection() as db:
        original_receipts = dict(db.execute("SELECT key,value FROM metadata WHERE key LIKE 'memory:read:%'"))
    before_calls, before_sends = fixture.calls.rows(), len(fixture.sent)
    fixture.recovered()
    recovered = asyncio.run(read_memory(repo, root, identity))
    assert recovered["content"]["engineering_context"]["failure_state"]["current_failure"] is None
    assert recovered["summary"]["status"] == "stale"
    fixture.failed_again()
    current = asyncio.run(read_memory(repo, root, identity))
    assert current["reference"] == original_read["reference"]
    assert current["content"]["failure"] == original_read["content"]["failure"]
    assert current["content"]["engineering_context"]["failure_state"] == fixture.states()
    assert current["summary"]["status"] == "stale" and "notes" not in current["summary"]
    assert current["state_fingerprint"] != original_read["state_fingerprint"]
    assert fixture.calls.rows() == before_calls and len(fixture.sent) == before_sends
    matches = asyncio.run(search_memory(repo, root, query="unbound_artifact", kind="engineering"))
    assert [item["memory_id"] for item in matches["results"]] == [identity]
    # A historical correction can have handled the original failure without
    # resolving a later, receipt-bound maintenance failure on the same task.
    from edara.framework.storage import synthesis_feedback
    prior_states = synthesis_feedback.states

    def historical_handled(repository, db, target_id):
        return [*prior_states(repository, db, target_id),
            {"original_task_id": fixture.task.task_id, "status": "handled"}]

    monkeypatch.setattr(synthesis_feedback, "states", historical_handled)
    result = policy_turn(repo, fixture.calls, 1)
    assert result["decision"]["admission_status"] == "admitted"
    assert len(fixture.sent) == before_sends + 2  # A memory read, then a Policy decision; no new summary.
    wires = [json.loads(base64.b64decode(item.wire_base64)) for item in fixture.sent[-2:]]
    for wire in wires:
        packet = json.loads(next(message["content"] for message in wire["messages"] if message["role"] == "user"))
        assert packet["observation"]["research"][0]["current_execution_failures"] == [fixture.states()]
        assert fixture.task.task_id in packet["observation"]["blocked_task_ids"]
        assert any(item["task_id"] == fixture.task.task_id for item in packet["observation"]["tasks"])
    feedback = json.loads(next(message["content"] for message in wires[-1]["messages"] if message["role"] == "tool"))["result"]
    assert feedback["content"]["engineering_context"]["failure_state"]["current_failure"] == CURRENT
    assert feedback["summary"]["status"] == "stale"
    assert fixture.calls.ledger.row(summary["summary"]["operation_id"]) == original_summary
    with repo.workspace.connection() as db:
        assert all(db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0] == value
                   for key, value in original_receipts.items())
    assert repo.science_reads(root.task_id) == ()
    rows, sends = fixture.calls.rows(), len(fixture.sent)
    assert policy_turn(repo, fixture.calls)["decision"] == result["decision"]
    assert fixture.calls.rows() == rows and len(fixture.sent) == sends


@pytest.mark.parametrize("private", [False, True])
def test_failure_projection_excludes_other_target_and_private_evaluation(tmp_path, monkeypatch, private):
    fixture = FailureFixture(tmp_path, monkeypatch)
    task = fixture.task.model_copy(update={"task_id": fixture.task.task_id + ":unrelated",
        "target_id": "method" if private else "other-target",
        "work_kind": "external_evaluation" if private else "extract"})
    with fixture.repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (task.run_id, task.task_id, dump(task)))
        # An isolated historical row checks projection visibility; it grants no
        # private evaluation packet and never runs an external evaluation.
        db.execute("INSERT INTO failures VALUES (?,?,?,?)", (task.run_id, task.task_id,
            "private_or_unrelated", "Must not enter this target's execution view"))
    assert [item["task_id"] for item in current_failures(fixture.repo)] == [fixture.task.task_id]
