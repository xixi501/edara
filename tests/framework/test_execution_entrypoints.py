from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.p1a.client import ModelOutputError
from edara.framework.p1a.db import Database
from edara.framework.policy.runtime import freeze_runtime_config, load_profile
from edara.framework.scout.coverage import CoverageJudge
from edara.framework.topic.models import TopicBrief
from edara.framework.topic.planner import TopicPlanner
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_p2_slice import _runner
from tests.framework.test_ui_server import _workspace


def _resume(workspace, execution_id, key):
    db = Database(workspace / "research.db")
    try:
        service = RuntimeService(db.conn)
        execution = service.get_execution(execution_id)
        service.control(execution_id, "resume", expected_control_revision=execution["control_revision"],
                        idempotency_key=key, reason="Explicit fixture continuation")
    finally:
        db.close()


def test_standalone_p2_jobs_share_one_real_execution_without_policy_shadow(tmp_path):
    runner = _runner(tmp_path)
    try:
        result = runner.run()
        assert result["status"] == "done"
        execution = RuntimeService(runner.db.conn).get_execution(result["execution_id"])
        assert execution["status"] == "completed"
        assert runner.db.fetchone("SELECT COUNT(DISTINCT execution_id) n FROM jobs WHERE execution_id IS NOT NULL")["n"] == 1
        assert runner.db.fetchone("SELECT COUNT(*) n FROM calls c JOIN jobs j ON j.job_id=c.job_id "
                                 "WHERE j.execution_id IS NULL")["n"] == 0
        table = runner.db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy_runs'")
        assert not table or runner.db.fetchone("SELECT COUNT(*) n FROM policy_runs")["n"] == 0
    finally:
        runner.close()


def test_unrecorded_policy_failure_cannot_acquire_an_unbound_retry(tmp_path):
    import time
    from edara.framework.policy.tree_engine import TreePipelineEngine
    from edara.framework.ui.policy_worker import PolicyWorkerManager
    workspace = _workspace(tmp_path)
    calls = []

    class FailingClient:
        def complete_json(self, system, user, *, job_id, kind, **kwargs):
            calls.append((job_id, kind))
            raise ModelOutputError("Fixture malformed response without a captured operation")

    cfg = {
        "mode": "fake",
        "engine": "tree",
        "policy_protocol": "tree-pipeline/v2",
        "execution_profile": "linear_fast",
        "authorization_scope": "research_preparation",
        "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "preparation_ready"},
        "preparation": {"schema_version": "experiment-preparation/v1", "max_download_bytes": 1000,
                        "max_storage_bytes": 1000, "max_item_bytes": 1000},
    }
    manager = PolicyWorkerManager(
        runtime_factory=lambda ws, c, execution_id=None: TreePipelineEngine(
            ws, config=c, execution_id=execution_id, mode="fake", budget_microusd=0, author_client=FailingClient()
        )
    )
    started = manager.start(workspace, cfg, idempotency_key="fail-once")
    exec_id = started["execution_id"]
    deadline = time.monotonic() + 10.0
    db = Database(workspace / "research.db")
    try:
        runtime = RuntimeService(db.conn)
        while time.monotonic() < deadline:
            if runtime.get_execution(exec_id)["status"] == "failed":
                break
            time.sleep(0.02)
        assert runtime.get_execution(exec_id)["status"] == "failed"
        calls_before_resume = len(calls)
        assert calls_before_resume >= 1
        with pytest.raises(FrameworkError) as err:
            runtime.control(exec_id, "resume", expected_control_revision=0, idempotency_key="retry-failed")
        assert err.value.code == "execution_terminal"
        assert len(calls) == calls_before_resume
    finally:
        db.close()


def test_runtime_profile_bytes_are_frozen_before_resume(tmp_path):
    path = tmp_path / "profile.json"
    original = _profile().model_dump(mode="json")
    path.write_text(json.dumps(original), encoding="utf-8")
    frozen = freeze_runtime_config({"mode": "live", "policy_model_config": str(path)})
    path.write_text('{"invalid":"changed after approval"}', encoding="utf-8")
    restored = freeze_runtime_config(frozen)
    assert restored == frozen
    assert load_profile(restored["policy_model_config"]).model == original["model"]


@pytest.mark.parametrize("code", ["legacy_unknown_dependency", "operation_identity_conflict", "operation_work_pending",
                                  "retry_waiting", "budget_exceeded", "runtime_lease_lost"])
def test_topic_and_coverage_never_hide_runtime_refusal(tmp_path, code):
    class Refusal:
        def complete_json(self, *args, **kwargs):
            raise FrameworkError(code, "Fixture runtime refusal")
    with pytest.raises(FrameworkError) as planner:
        TopicPlanner(Refusal()).plan("Fixture research question")
    assert planner.value.code == code
    brief = TopicBrief(topic="Fixture research question", query_directions=(
        {"name": "fixture", "queries": ["fixture research"]},))
    with pytest.raises(FrameworkError) as coverage:
        CoverageJudge(Refusal()).assess(tmp_path, brief, [])
    assert coverage.value.code == code


def test_topic_planner_creates_a_persisted_model_job(tmp_path):
    db = Database(tmp_path / "research.db")
    seen = []
    class Client:
        budget_microusd = 1000
        def __init__(self):
            self.db = db
        def complete_json(self, system, user, *, job_id, kind):
            row = db.fetchone("SELECT execution_id,phase FROM jobs WHERE job_id=?", (job_id,))
            seen.append(dict(row))
            return {"topic": "Fixture topic", "research_questions": ["Does it work?"],
                    "query_directions": [{"name": "fixture", "queries": ["fixture topic"]}]}
    try:
        assert TopicPlanner(Client()).plan("Fixture topic").research_questions
        assert seen[0]["execution_id"] and seen[0]["phase"] == "topic"
    finally:
        db.close()


def test_p1a_cli_resume_reuses_captured_raw_and_original_profiles(tmp_path, monkeypatch, capsys):
    from edara.framework.execution.operations import OperationService
    from edara.framework.p1a.cli import main
    from edara.framework.p1a.client import heuristic_fake_atomizer, heuristic_fake_linker
    from tests.framework.test_execution_operations import _raw

    workspace = tmp_path / "workspace"
    paper = tmp_path / "paper.md"
    paper.write_text("# Fixture\n\n## Abstract\n\nThis fixture supports one traceable claim.\n", encoding="utf-8")
    profile = tmp_path / "profile.json"
    profile.write_text(_profile().model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    sent = []
    async def send(prepared, model):
        sent.append(prepared.request_fingerprint)
        user = prepared.body["messages"][-1]["content"]
        value = heuristic_fake_atomizer(user) if "section_text" in json.loads(user) else heuristic_fake_linker(user)
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    original = OperationService.process_saved
    def interrupt_once(service, *args, **kwargs):
        monkeypatch.setattr(OperationService, "process_saved", original)
        raise RuntimeControlError("outcome_unknown", "Fixture crash after durable raw capture")
    monkeypatch.setattr(OperationService, "process_saved", interrupt_once)
    assert main(["run", "--workspace", str(workspace), "--paper", str(paper), "--mode", "live",
                 "--model-config", str(profile), "--max-sections", "1"]) == 2
    execution_id = json.loads(capsys.readouterr().err)["execution_id"]
    assert execution_id and len(sent) == 1
    first_wire = sent[0]
    profile.write_text('{"invalid":"changed file must not replace frozen profile"}', encoding="utf-8")
    assert main(["run", "--workspace", str(workspace), "--execution-id", execution_id]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["execution_id"] == execution_id and sent.count(first_wire) == 1
    db = Database(workspace / "research.db")
    try:
        assert len(RuntimeService(db.conn).executions()) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE operation_id=(SELECT call_id FROM calls ORDER BY rowid LIMIT 1)")["n"] == 1
    finally:
        db.close()


def test_p1a_cli_resume_rejects_changed_inputs_and_stopped_run(tmp_path, monkeypatch, capsys):
    from edara.framework.p1a.cli import main
    from edara.framework.p1a.client import FakeModelClient
    workspace = tmp_path / "workspace"
    paper = tmp_path / "paper.md"
    paper.write_text("## Abstract\n\nA fixture paper for stopping and resuming.\n", encoding="utf-8")
    def unknown(*args, **kwargs):
        raise RuntimeControlError("outcome_unknown", "Fixture unknown")
    monkeypatch.setattr(FakeModelClient, "complete_json", unknown)
    assert main(["run", "--workspace", str(workspace), "--paper", str(paper), "--max-sections", "1"]) == 2
    execution_id = json.loads(capsys.readouterr().err)["execution_id"]
    assert main(["run", "--workspace", str(workspace), "--execution-id", execution_id, "--max-sections", "2"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "execution_config_conflict"
    db = Database(workspace / "research.db")
    try:
        service = RuntimeService(db.conn)
        execution = service.get_execution(execution_id)
        assert execution["status"] == "waiting"
        service.control(execution_id, "stop", expected_control_revision=execution["control_revision"],
                        idempotency_key="fixture-stop")
    finally:
        db.close()


    assert main(["run", "--workspace", str(workspace), "--execution-id", execution_id]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "execution_terminal"
    db = Database(workspace / "research.db")
    try:
        assert len(RuntimeService(db.conn).executions()) == 1
        assert RuntimeService(db.conn).get_execution(execution_id)["status"] == "stopped"
    finally:
        db.close()


def test_combined_function_resume_keeps_identity_outside_frozen_arguments(tmp_path):
    from edara.framework.policy.entrypoints import execute_function
    arguments = {"workspace": tmp_path, "mode": "fake", "repeats": 2,
                 "execution_context": {"source": "cli", "actor": "fixture"}}
    first = execute_function(tmp_path, kind="flow", budget_microusd=0, arguments=arguments,
                             run=lambda values: {"status": "incomplete"})
    arguments["execution_context"]["execution_id"] = first["execution_id"]
    second = execute_function(tmp_path, kind="flow", budget_microusd=0, arguments=arguments,
                              run=lambda values: {"status": "done"})
    assert second["execution_id"] == first["execution_id"]


def test_observation_counts_orphan_legacy_cost_and_unknown_hold_without_runtime_schema(tmp_path):
    from edara.framework.p1a.db import now
    from edara.framework.storage.readonly import readonly_connection
    db = Database(tmp_path / "research.db")
    try:
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   ("orphan", "missing-job", "fixture", "live", "fixture", "unknown", 1, 13, 29, now(), now()))
        db.conn.commit()
        assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='execution_scopes'")
    finally:
        db.close()
    with readonly_connection(tmp_path / "research.db") as ro_conn:
        budget = RuntimeService(ro_conn).budget()
        assert ro_conn.total_changes == 0
    assert budget["initialized"] is False
    assert budget["settled_cost_microusd"] == 13
    assert budget["outstanding_hold_microusd"] == 29
    assert budget["unknown_hold_microusd"] == 29
    assert budget["legacy_unattributed_microusd"] == 42
