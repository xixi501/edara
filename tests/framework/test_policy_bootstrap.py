from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.policy.bootstrap import bootstrap, _brief_payload
from edara.framework.topic.models import TopicBrief
from edara.framework.topic.service import slug


class Stub:
    def __init__(self, db, value):
        self.db, self.value, self.calls = db, value, []

    def complete_json(self, system, user, *, job_id, kind):
        self.calls.append((kind, json.loads(user)))
        return self.value


PLAN = {
    "topic": "generic low-probability research",
    "scope": "Bounded study of forecast bias.",
    "research_questions": ["How do forecasts deviate?", "Does aggregation change the deviation?"],
    "scope_question_indices": [1, 2],
    "required_question_indices_by_stage": {"idea": [1], "method": [1, 2], "proposal": [1, 2]},
    "query_directions": [{"name": "calibration", "queries": ["forecast calibration"]}],
    "inclusion": ["Use explicit outcome data."],
    "exclusion": ["No casino or real-money operation."],
    "min_papers": 3,
    "max_papers": 12,
}


def test_bootstrap_creates_contract_and_default_proposal_mandate(tmp_path):
    value = bootstrap(
        tmp_path, "Generic low-probability research",
        planner_factory=lambda db, budget: Stub(db, PLAN),
        audit_factory=lambda db, budget: Stub(db, {
            "verdict": "approve", "reason": "The plan faithfully covers the stated topic."}))
    assert value["status"] == "bootstrapped"
    assert value["contract"]["payload"]["scope_rq_ids"] == ["rq-1", "rq-2"]
    assert value["mandate_version"]
    assert value["contract"]["payload"]["required_rq_ids_by_stage"]["proposal"] == ["rq-1", "rq-2"]
    assert value["contract"]["payload"]["required_rq_ids_by_stage"]["idea"] == ["rq-1"]
    assert value["protocol"] == "research/offers-v2"
    with sqlite3.connect(Path(value["workspace"]) / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM execution_state").fetchone()[0] == 1
        jobs = conn.execute("SELECT job_id,kind,execution_id,status FROM jobs").fetchall()
        assert sorted(row[1] for row in jobs) == ["execution_root", "research_policy_change", "startup_audit", "topic_plan"]
        assert all(row[2] == value["execution_id"] for row in jobs)
        assert {row[1]: row[3] for row in jobs} == {
            "execution_root": "completed", "topic_plan": "done", "startup_audit": "done", "research_policy_change": "done"}
        policy_job = next(row[0] for row in jobs if row[1] == "research_policy_change")
        assert conn.execute("SELECT COUNT(*) FROM calls WHERE job_id=?", (policy_job,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM calls WHERE provider='fake'").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM calls c JOIN jobs j ON c.job_id=j.job_id WHERE j.execution_id=?", (value["execution_id"],)).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM research_versions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0


AUDIT = {"verdict": "approve", "reason": "The proposed scope faithfully represents the user intent."}


def factories(calls, *, plan=None, audit=None):
    def make(db, value):
        client = Stub(db, value)
        client.calls = calls
        return client
    return {"planner_factory": lambda db, budget: make(db, plan or PLAN),
            "audit_factory": lambda db, budget: make(db, audit or AUDIT)}


def test_single_question_zero_seeds_is_valid_and_replay_does_not_call_models(tmp_path):
    plan = {**PLAN, "research_questions": ["What changes the measured error?"], "scope_question_indices": [1],
            "required_question_indices_by_stage": {stage: [1] for stage in ("idea", "method", "proposal")}}
    calls = []
    first = bootstrap(tmp_path, "Single bounded research question", idempotency_key="single", **factories(calls, plan=plan))
    second = bootstrap(tmp_path, "Single bounded research question", idempotency_key="single")
    assert second == first and len(calls) == 2 and first["seed_documents"] == []
    assert first["contract"]["payload"]["scope_rq_ids"] == ["rq-1"]


def test_multiple_seed_documents_are_frozen_without_ingestion(tmp_path):
    sources = []
    for index in range(2):
        source = tmp_path / f"seed-{index}.md"
        source.write_text(f"Fixed fixture paper {index} has an auditable source.", encoding="utf-8")
        sources.append(source)
    calls = []
    first = bootstrap(tmp_path / "topics", "Multi seed topic", files=sources, **factories(calls))
    for source in sources:
        source.unlink()
    second = bootstrap(tmp_path / "topics", "Multi seed topic")
    assert second == first and len(calls) == 2
    assert all(Path(doc["path"]).is_file() for doc in first["seed_documents"])
    with sqlite3.connect(Path(first["workspace"]) / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0


@pytest.mark.parametrize("boundary", ["after_topic_plan_job", "after_topic_plan_result", "after_startup_audit_result", "after_contract_receipt"])
def test_bootstrap_crash_resume_reuses_root_jobs_calls_and_contract(tmp_path, boundary):
    calls = []
    def crash(point, identity):
        if point == boundary:
            raise RuntimeError("controlled crash")
    with pytest.raises(RuntimeError) as error:
        bootstrap(tmp_path, "Crash recovery topic", idempotency_key="crash", fault=crash, **factories(calls))
    execution_id = error.value.execution_id
    value = bootstrap(tmp_path, "Crash recovery topic", idempotency_key="crash", execution_id=execution_id,
                      resume=True, **factories(calls))
    assert len(calls) == 2 and value["execution_id"] == execution_id
    assert (Path(value["workspace"]) / "bootstrap.json").is_file()
    with sqlite3.connect(Path(value["workspace"]) / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM execution_state").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM research_contracts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM topic_briefs").fetchone()[0] == 1


def test_historical_brief_decodes_but_cannot_supply_new_startup_defaults(tmp_path):
    old = {k: v for k, v in PLAN.items() if k not in {"scope_question_indices", "required_question_indices_by_stage"}}
    assert TopicBrief.model_validate(old).scope_question_indices is None
    with pytest.raises(FrameworkError, match="explicit scope"):
        _brief_payload(TopicBrief.model_validate(old))
    calls = []
    with pytest.raises(FrameworkError) as error:
        bootstrap(tmp_path, "Missing requirements", **factories(calls, plan=old))
    assert error.value.code == "startup_stage_requirements_missing" and len(calls) == 1


def test_semantic_audit_revision_keeps_receipt_but_creates_no_contract(tmp_path):
    calls = []
    result = bootstrap(tmp_path, "Needs a neutral question", **factories(calls, audit={
        "verdict": "revise", "reason": "The question presupposes an unobserved result.", "required_changes": ["Make the outcome neutral."]}))
    assert result["status"] == "startup_revision_required" and "contract" not in result
    assert bootstrap(tmp_path, "Needs a neutral question") == result
    assert len(calls) == 2
    with sqlite3.connect(Path(result["workspace"]) / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_contracts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM policy_science_mandates").fetchone()[0] == 0


def test_changed_command_and_existing_historical_workspace_are_not_adopted(tmp_path):
    calls = []
    result = bootstrap(tmp_path, "Original topic", idempotency_key="one", **factories(calls))
    with pytest.raises(FrameworkError, match="cannot be replaced"):
        bootstrap(tmp_path, "Original topic", idempotency_key="one", user_constraints=["Changed scope"], **factories(calls))
    assert len(calls) == 2
    old = tmp_path / slug("Historical topic")
    old.mkdir()
    (old / "topic.json").write_text('{"topic":"Historical topic"}', encoding="utf-8")
    before = (old / "topic.json").read_bytes()
    with pytest.raises(FrameworkError, match="historical"):
        bootstrap(tmp_path, "Historical topic", **factories(calls))
    assert (old / "topic.json").read_bytes() == before and not (old / "research.db").exists()


def test_live_raw_capture_is_recovered_without_rebuying_planner(tmp_path, monkeypatch):
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-bootstrap-fixture")
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(PLAN if len(sent) == 1 else AUDIT))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    original_capture = OperationService.capture_raw
    fired = []
    def capture(service, *args, **kwargs):
        result = original_capture(service, *args, **kwargs)
        if not fired:
            fired.append(True)
            raise RuntimeError("crash after persisted raw")
        return result
    monkeypatch.setattr(OperationService, "capture_raw", capture)
    options = {"mode": "live", "budget_microusd": 100000, "planner_profile": _profile(), "audit_profile": _profile(),
               "startup_contract_version": "startup-contract/v1"}
    with pytest.raises(RuntimeError) as error:
        bootstrap(tmp_path, "Saved raw recovery", **options)
    value = bootstrap(tmp_path, "Saved raw recovery", resume=True, execution_id=error.value.execution_id, **options)
    assert value["status"] == "bootstrapped" and len(sent) == 2
    with sqlite3.connect(Path(value["workspace"]) / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM execution_attempts").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM execution_grants WHERE scope_id='topic'").fetchone()[0] == 1


def test_unknown_bootstrap_call_is_never_reissued_on_explicit_resume(tmp_path, monkeypatch):
    from tests.framework.test_p1a_live_ledger import _profile
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-bootstrap-fixture")
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        raise FrameworkError("outcome_unknown", "Fixture cannot prove delivery outcome")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    options = {"mode": "live", "budget_microusd": 100000, "planner_profile": _profile(), "audit_profile": _profile(),
               "startup_contract_version": "startup-contract/v1"}
    with pytest.raises(FrameworkError) as error:
        bootstrap(tmp_path, "Unknown must remain", **options)
    with pytest.raises(FrameworkError) as repeated:
        bootstrap(tmp_path, "Unknown must remain", resume=True, execution_id=error.value.execution_id, **options)
    assert repeated.value.code == "outcome_unknown" and len(sent) == 1


def test_bootstrap_mode_does_not_turn_fake_factory_into_live(tmp_path):
    with pytest.raises(FrameworkError) as error:
        bootstrap(tmp_path, "Fake is not live", mode="live", budget_microusd=100000, **factories([]))
    assert error.value.code == "startup_live_client_required"


def test_scope_override_cannot_silently_drop_a_stage_requirement():
    with pytest.raises(FrameworkError) as error:
        _brief_payload(TopicBrief.model_validate(PLAN), scope_rq_ids=["rq-1"])
    assert error.value.code == "invalid_scope"


@pytest.mark.parametrize("requested,expected,legacy", [
    (None, True, False), (False, None, False), (True, True, False),
    (None, False, True), (False, False, True), (True, True, True),
])
def test_supplementary_search_requirement_is_frozen_from_input_to_mandate_and_observation(tmp_path, requested, expected, legacy):
    from edara.framework.p1a.db import Database
    from edara.framework.policy.science import PolicyScienceService
    calls = []
    options = {} if requested is None else {"require_supplementary_search": requested}
    if legacy:
        options["evidence_search_policy"] = None
    if expected is None:
        with pytest.raises(FrameworkError) as blocked:
            bootstrap(tmp_path, "A bounded source search requirement", **options, **factories(calls))
        assert blocked.value.code == "startup_input_invalid"
        assert calls == [] and not list(tmp_path.rglob("research.db"))
        return
    result = bootstrap(tmp_path, "A bounded source search requirement", **options, **factories(calls))
    workspace = Path(result["workspace"])
    original = json.loads((workspace / "bootstrap-request.json").read_text(encoding="utf-8"))
    assert original["require_supplementary_search"] is expected
    assert result["mandate"]["require_supplementary_search"] is expected
    assert json.loads((workspace / "bootstrap.json").read_text(encoding="utf-8"))["mandate"]["require_supplementary_search"] is expected
    db = Database(workspace / "research.db")
    try:
        science = PolicyScienceService(db.conn)
        mandate = science.mandate()
        assert mandate["require_supplementary_search"] is expected
        assert not db.fetchone("SELECT 1 FROM jobs WHERE kind='scout_query' AND status='done' LIMIT 1")
        conclusion = {
            "status": "inconclusive",
            "mandate_version": mandate["version_id"],
            "reason": "Verify supplementary search gate enforcement",
            "idempotency_key": "check-search-req",
            "scope": "topic",
            "alternatives": ["Run supplementary search"],
            "reopen_conditions": ["Supplementary search completes"],
        }
        if expected:
            with pytest.raises(FrameworkError) as req_exc:
                science.conclude(conclusion)
            assert req_exc.value.code == "run_requirements_incomplete"
        else:
            saved = science.conclude(conclusion)
            assert saved["status"] == "inconclusive"
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        assert len(calls) == 2
    finally:
        db.close()


@pytest.mark.parametrize("legacy", [False, True])
def test_required_search_survives_original_input_recovery_without_rebuy_or_silent_downgrade(tmp_path, legacy):
    source = tmp_path / "original-seed.md"
    original_bytes = b"# Original source\n\nA bounded source motivates a future comparison.\n"
    source.write_bytes(original_bytes)
    calls = []
    common = {"idempotency_key": "require-search-recovery", "user_constraints": ["Use concrete allocation observations."],
              "out_of_scope": ["Do not infer an empirical result from a proposed design."]}
    if legacy:
        common["evidence_search_policy"] = None
    def crash(point, identity):
        if point == "after_topic_plan_result":
            raise RuntimeError("controlled crash after original planner output")
    root = tmp_path / "topics"
    with pytest.raises(RuntimeError) as failure:
        bootstrap(root, "Preserve the original source-search request", files=[source],
            require_supplementary_search=True, fault=crash, **common, **factories(calls))
    workspace = root / slug("Preserve the original source-search request")
    request_bytes = (workspace / "bootstrap-request.json").read_bytes()
    source.unlink()
    # Omitting the option is recovery of the frozen True, not a new False default.
    result = bootstrap(root, "Preserve the original source-search request", execution_id=failure.value.execution_id,
                       resume=True, **common, **factories(calls))
    assert result["mandate"]["require_supplementary_search"] is True
    assert len(calls) == 2 and (workspace / "bootstrap-request.json").read_bytes() == request_bytes
    assert Path(result["seed_documents"][0]["path"]).read_bytes() == original_bytes
    replay = bootstrap(root, "Preserve the original source-search request", **common)
    assert replay == result and len(calls) == 2
    with pytest.raises(FrameworkError) as downgraded:
        bootstrap(root, "Preserve the original source-search request", require_supplementary_search=False, **common)
    assert downgraded.value.code == ("idempotency_conflict" if legacy else "startup_input_invalid")
    assert len(calls) == 2 and (workspace / "bootstrap-request.json").read_bytes() == request_bytes
    with sqlite3.connect(workspace / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM execution_state").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM research_contracts").fetchone()[0] == 1


@pytest.mark.parametrize("resume", [False, True])
def test_cli_forwards_required_search_and_keeps_omitted_resume_inputs_unset(tmp_path, monkeypatch, capsys, resume):
    from edara.framework.policy.cli import main
    captured = []
    def receive(root, topic, **kwargs):
        captured.append({"root": root, "topic": topic, **kwargs})
        return {"status": "bootstrapped", "workspace": str(root / "fixture")}
    monkeypatch.setattr("edara.framework.policy.bootstrap.bootstrap", receive)
    root = tmp_path / "no-workspace-created"
    arguments = ["bootstrap", "--root", str(root), "--topic", "An explicit supplementary search",
                 "--mode", "fake", "--budget-microusd", "0"]
    arguments.extend(["--resume", "--execution-id", "exec-existing-fixture"] if resume else ["--require-supplementary-search"])
    assert main(arguments) == 0
    assert len(captured) == 1 and not root.exists()
    assert captured[0]["require_supplementary_search"] is (None if resume else True)
    if resume:
        assert captured[0]["files"] is None
        assert captured[0]["execution_id"] == "exec-existing-fixture"
    assert json.loads(capsys.readouterr().out)["status"] == "bootstrapped"
