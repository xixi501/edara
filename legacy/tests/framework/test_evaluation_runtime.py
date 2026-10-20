"""Graph/identity recovery with an offline recording stub, not live-ledger acceptance."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from langchain_core.messages import AIMessage, message_to_dict, messages_from_dict, messages_to_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langsmith.run_helpers import get_tracing_context

from edara.framework.domain.contracts import FrameworkError, ResourceScope
from edara.framework.domain.live import ModelProfile, PriceProfile
from edara.framework.domain.workspace import Task
from edara.framework.evaluation.proposal import METRICS, validate_score
from edara.framework.runtime.evaluation import evaluate_task

PARENT_CONTEXT = ContextVar("evaluation_test_parent", default="isolated")


def dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class OfflineRepository:
    """Synthetic private packets and idempotent effects for graph tests only."""
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("CREATE TABLE IF NOT EXISTS packets(task_id TEXT PRIMARY KEY,task TEXT,packet TEXT);"
                "CREATE TABLE IF NOT EXISTS calls(operation_id TEXT PRIMARY KEY,task_id TEXT,request TEXT,response TEXT,status TEXT,invocations INTEGER);"
                "CREATE TABLE IF NOT EXISTS submissions(task_id TEXT PRIMARY KEY,receipt TEXT);"
                "CREATE TABLE IF NOT EXISTS submit_attempts(task_id TEXT);")

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.root / "offline-stub.sqlite", timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=FULL")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def add(self, task_id="judge-a", metric="motivation_similarity"):
        task = Task(task_id=task_id, run_id="private-run", parent_task_id=None, target_id="proposal",
                    goal="Evaluate a synthetic private packet", role="reviewer", allowed_capabilities=(), materials=(),
                    budget_scope_id="evaluation-scope", account_id="judge-account", resources=ResourceScope(max_model_calls=1))
        profile = ModelProfile(profile_id=task_id, account_id=task.account_id, base_url="https://unused.invalid/v1",
            model="offline-descriptor", credential_env="UNUSED_EVALUATION_FIXTURE_KEY", context_window=8192,
            max_output_tokens=256, capability_source="offline fixture", capability_verified=True,
            parameters={"max_tokens": 128}, model_family=task_id,
            pricing=PriceProfile(version="fixture-v1", input_microusd_per_million=1, output_microusd_per_million=1,
                                 source_url="https://unused.invalid/prices", checked_on="2026-10-14", verified=True))
        packet = {"metric": metric, "projection_hash": "a" * 64, "manifest_id": "manifest-a",
                  "model_profile": profile.model_dump(mode="json"),
                  "messages": [{"role": "system", "content": "Return exactly the requested fixture score JSON."},
                               {"role": "user", "content": dump({"metric": metric, "private_reference": "PRIVATE_REFERENCE_" + task_id})}]}
        with self.db() as db:
            db.execute("INSERT INTO packets VALUES (?,?,?)", (task_id, dump(task.model_dump(mode="json")), dump(packet)))
        return task

    def task(self, task_id):
        with self.db() as db:
            return Task.model_validate_json(db.execute("SELECT task FROM packets WHERE task_id=?", (task_id,)).fetchone()[0])

    def evaluation_package(self, task):
        assert task == self.task(task.task_id)
        with self.db() as db:
            return json.loads(db.execute("SELECT packet FROM packets WHERE task_id=?", (task.task_id,)).fetchone()[0])

    def submit_evaluation(self, task, call_id, score):
        packet = self.evaluation_package(task)
        with self.db() as db:
            row = db.execute("SELECT * FROM calls WHERE operation_id=? AND task_id=?", (call_id, task.task_id)).fetchone()
            assert row is not None and row["status"] == "received"
            raw = messages_from_dict([json.loads(row["response"])])[0]
            assert validate_score(json.loads(raw.content), packet["metric"]) == score
            receipt = {"task_id": task.task_id, "call_id": call_id, "score": score,
                       "projection_hash": packet["projection_hash"], "manifest_id": packet["manifest_id"]}
            db.execute("INSERT INTO submit_attempts VALUES (?)", (task.task_id,))
            previous = db.execute("SELECT receipt FROM submissions WHERE task_id=?", (task.task_id,)).fetchone()
            if previous:
                assert json.loads(previous[0]) == receipt
            else:
                db.execute("INSERT INTO submissions VALUES (?,?)", (task.task_id, dump(receipt)))
        return receipt

    def rows(self, table):
        assert table in {"calls", "submissions", "submit_attempts"}
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM " + table)]


class OfflineRecordedCalls:
    """Implements only invoke/replay. No HTTP, credentials, metering or budgets."""
    def __init__(self, repo, response=None, unknown=False):
        self.repo, self.response, self.unknown = repo, response, unknown

    async def invoke(self, operation_id, task, messages, tools, send, *, model_identity, **options):
        assert PARENT_CONTEXT.get() == "isolated"
        assert get_tracing_context()["enabled"] is False
        assert tools == [] and model_identity == "edara-live:" + task.task_id + ":offline-descriptor"
        assert options["output_limit"] == 128
        request = dump({"task_id": task.task_id, "messages": messages_to_dict(messages),
                        "model_identity": model_identity, "tools": tools, "options": options})
        with self.repo.db() as db:
            row = db.execute("SELECT * FROM calls WHERE operation_id=?", (operation_id,)).fetchone()
            if row:
                if row["request"] != request:
                    raise FrameworkError("identity_conflict", "Offline request identity changed")
                db.execute("UPDATE calls SET invocations=invocations+1 WHERE operation_id=?", (operation_id,))
                response, status = row["response"], row["status"]
            else:
                metric = json.loads(messages[-1].content)["metric"]
                score = ({key: {"alignment": 3, "comments": "Protocol fixture judgment"} for key in ("motivation", "experiment_plan")}
                         if metric == "topic_alignment" else {metric: {"rating": 4, "explanation": "Protocol fixture judgment"}})
                message = self.response if self.response is not None else AIMessage(content=dump(score), id="response-" + task.task_id)
                response, status = dump(message_to_dict(message)), "unknown" if self.unknown else "received"
                db.execute("INSERT INTO calls VALUES (?,?,?,?,?,1)", (operation_id, task.task_id, request, response, status))
        if status == "unknown":
            raise FrameworkError("outcome_unknown", "Offline unknown request cannot be resent")
        # The descriptor's send callback is deliberately never called by this stub.
        return messages_from_dict([json.loads(response)])[0]

    async def repair_format(self, *args, **kwargs):
        raise AssertionError("Evaluation cannot silently repair or rescore")


async def run_one(repo, task, calls=None, hooks=None):
    async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
        return await evaluate_task(task, repo, calls or OfflineRecordedCalls(repo), saver, hooks=hooks)


def test_six_independent_threads_keep_private_messages_only_in_recorded_requests(tmp_path, capsys, caplog):
    repo = OfflineRepository(tmp_path / "evaluation")
    tasks = [repo.add("judge-" + str(index), metric) for index, metric in enumerate((*METRICS, *METRICS))]
    async def exercise():
        PARENT_CONTEXT.set("generation-context-must-not-flow")
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            outputs = await asyncio.gather(*(evaluate_task(task, repo, OfflineRecordedCalls(repo), saver) for task in tasks))
            for task, output in zip(tasks, outputs):
                assert await evaluate_task(task, repo, OfflineRecordedCalls(repo), saver) == output
            assert PARENT_CONTEXT.get() == "generation-context-must-not-flow"
    asyncio.run(exercise())
    calls = repo.rows("calls")
    assert len(calls) == len(repo.rows("submissions")) == len(repo.rows("submit_attempts")) == 6
    assert all(row["operation_id"] == row["task_id"] + "/evaluation/0" and row["invocations"] == 1 for row in calls)
    assert all("PRIVATE_REFERENCE_" + row["task_id"] in row["request"] for row in calls)
    with sqlite3.connect(repo.root / "checkpoints.sqlite") as db:
        assert {row[0] for row in db.execute("SELECT DISTINCT thread_id FROM checkpoints")} == {
            task.run_id + "/evaluation/" + task.task_id for task in tasks}
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            for row in db.execute('SELECT * FROM "' + table.replace('"', '""') + '"'):
                for value in row:
                    raw = value if isinstance(value, bytes) else str(value).encode()
                    assert b"PRIVATE_REFERENCE_" not in raw
    captured = capsys.readouterr()
    assert "PRIVATE_REFERENCE_" not in captured.out + captured.err + caplog.text


@pytest.mark.parametrize("boundary", ["after_evaluation_response", "after_evaluation_commit"])
def test_real_exit_reuses_saved_response_and_idempotent_submission(tmp_path, boundary):
    repo = OfflineRepository(tmp_path / "evaluation")
    task = repo.add()
    code = r'''
import asyncio,os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from offline_guard import install_network_guard
install_network_guard()
from test_evaluation_runtime import OfflineRepository,run_one
repo=OfflineRepository(Path(sys.argv[2]));task=repo.task('judge-a')
async def hook(actual,task_id):
    if actual==sys.argv[3]:os._exit(79)
asyncio.run(run_one(repo,task,hooks=hook))
raise RuntimeError('Fault boundary was not reached')
'''
    child = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent), str(repo.root), boundary],
                           capture_output=True, text=True, timeout=30)
    assert child.returncode == 79, child.stdout + child.stderr
    original = repo.rows("calls")[0]
    receipt = asyncio.run(run_one(repo, task))
    assert receipt["call_id"] == task.task_id + "/evaluation/0"
    assert len(repo.rows("calls")) == len(repo.rows("submissions")) == 1
    assert repo.rows("calls")[0]["response"] == original["response"]
    assert repo.rows("calls")[0]["invocations"] == (2 if boundary == "after_evaluation_response" else 1)
    assert len(repo.rows("submit_attempts")) == (2 if boundary == "after_evaluation_commit" else 1)
    assert asyncio.run(run_one(repo, task)) == receipt


@pytest.mark.parametrize("content", ["not JSON", "{}", "```json\n{}\n```",
    '{"motivation_similarity":{"rating":0,"explanation":"bad"}}',
    '{"motivation_similarity":{"rating":4.0,"explanation":"bad"}}',
    '{"motivation_similarity":{"rating":true,"explanation":"bad"}}',
    '{"motivation_similarity":{"rating":4,"rating":5,"explanation":"ambiguous"}}',
    '{"motivation_similarity":{"rating":NaN,"explanation":"bad"}}'])
def test_invalid_complete_outputs_stay_saved_without_repairs_or_zero_scores(tmp_path, content):
    repo = OfflineRepository(tmp_path / "evaluation")
    task = repo.add()
    calls = OfflineRecordedCalls(repo, AIMessage(content=content))
    for _ in range(2):
        with pytest.raises(FrameworkError, match="JSON|dimensions|integer") as error:
            asyncio.run(run_one(repo, task, calls))
        assert error.value.code == "invalid_evaluation_output"
    assert len(repo.rows("calls")) == 1 and repo.rows("submissions") == []
    assert messages_from_dict([json.loads(repo.rows("calls")[0]["response"])])[0].content == content


def test_tool_output_and_unknown_send_never_become_a_score(tmp_path):
    repo = OfflineRepository(tmp_path / "evaluation")
    task = repo.add()
    response = AIMessage(content='{"motivation_similarity":{"rating":4,"explanation":"fixture"}}',
                         tool_calls=[{"id": "unauthorized", "name": "send", "args": {}}])
    with pytest.raises(FrameworkError) as error:
        asyncio.run(run_one(repo, task, OfflineRecordedCalls(repo, response)))
    assert error.value.code == "invalid_evaluation_output" and not repo.rows("submissions")
    unknown = repo.add("judge-unknown")
    with pytest.raises(FrameworkError) as error:
        asyncio.run(run_one(repo, unknown, OfflineRecordedCalls(repo, unknown=True)))
    assert error.value.code == "outcome_unknown"
    with pytest.raises(FrameworkError) as error:
        asyncio.run(run_one(repo, unknown))
    assert error.value.code == "outcome_unknown"
    assert len(repo.rows("calls")) == 2 and not repo.rows("submissions")


def test_completed_checkpoint_cannot_be_rebound_to_another_projection(tmp_path):
    repo = OfflineRepository(tmp_path / "evaluation")
    task = repo.add()
    asyncio.run(run_one(repo, task))
    packet = repo.evaluation_package(task)
    packet["projection_hash"] = hashlib.sha256(b"another projection").hexdigest()
    with repo.db() as db:
        db.execute("UPDATE packets SET packet=? WHERE task_id=?", (dump(packet), task.task_id))
    with pytest.raises(FrameworkError) as error:
        asyncio.run(run_one(repo, task))
    assert error.value.code == "evaluation_binding"
    assert len(repo.rows("calls")) == len(repo.rows("submit_attempts")) == 1
