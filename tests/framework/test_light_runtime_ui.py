"""Public entry points use the same stage policy without buying model calls."""
import json
from types import SimpleNamespace

from edara.framework.execution.service import RuntimeService
from edara.framework.policy.cli import main
from edara.framework.policy.runtime import build_reviewers
from edara.framework.research.policy import LEGACY_POLICY, LIGHT_POLICY, active_policy
from edara.framework.ui.workbench_api import _review_configured
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_workbench_api import client_for, dump
from tests.framework.test_workbench_profiles import _model
from edara.framework.ui.profiles import ProfileStore


def test_policy_cli_is_read_only_until_explicit_zero_cost_apply(research, tmp_path, capsys):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    before = dump(db.path)
    assert main(["review-policy-preview", "--workspace", str(db.path.parent)]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["applicable"] and preview["policy_version"] == LIGHT_POLICY
    assert dump(db.path) == before
    saved = tmp_path / "policy-preview.json"
    saved.write_text(json.dumps(preview), encoding="utf-8")
    args = ["review-policy-apply", "--workspace", str(db.path.parent), "--preview-file", str(saved),
            "--idempotency-key", "explicit-light-transition"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "completed" and first["budget"]["limit_microusd"] == 0
    assert active_policy(db.conn) == LIGHT_POLICY
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["execution_id"] == first["execution_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0
    assert service.get_version(idea["version_id"])["payload"] == idea["payload"]
    assert service.eligibility(idea["version_id"])["qualification"] == "undetermined"
    client, prefix = client_for(db.path.parent)
    unchanged = dump(db.path)
    response = client.get(prefix + "/versions/" + idea["version_id"])
    assert response.status_code == 200
    qualification = response.json()["eligibility"]
    assert qualification["required_reviewer_count"] == 1
    assert qualification["completed_reviewer_count"] == 0
    assert qualification["review_completed"] is False
    assert dump(db.path) == unchanged


def test_runtime_preserves_old_suite_and_selects_new_stage(research):
    db, _, _ = research
    for policy, stage, expected, adjudicator in ((LEGACY_POLICY, "idea", 3, True),
            (LIGHT_POLICY, None, 3, True),
            (LIGHT_POLICY, "idea", 1, False), (LIGHT_POLICY, "method", 1, False),
            (LIGHT_POLICY, "proposal", 3, False), (LIGHT_POLICY, "experiment_plan", 3, True)):
        reviewers, arbiter = build_reviewers(db, {}, mode="fake", budget_microusd=0,
                                            stage=stage, policy_version=policy)
        assert len(reviewers) == expected
        assert bool(arbiter) is adjudicator
    assert not db.fetchone("SELECT 1 FROM events WHERE kind='fake_call'")


def test_build_reviewers_live_enforces_cross_family_unconditionally(research, tmp_path):
    import pytest
    from edara.framework.domain.contracts import FrameworkError
    from tests.framework.test_workbench_profiles import _payload

    db, _, _ = research
    author_path = tmp_path / "author.json"
    rev_same_path = tmp_path / "rev_same.json"
    rev_cross_path = tmp_path / "rev_cross.json"
    arbiter_path = tmp_path / "arbiter.json"
    author_path.write_text(json.dumps({**_payload("author"), "model_family": "fam-a"}), encoding="utf-8")
    rev_same_path.write_text(json.dumps({**_payload("rev-same"), "model_family": "fam-a"}), encoding="utf-8")
    rev_cross_path.write_text(json.dumps({**_payload("rev-cross"), "model_family": "fam-b"}), encoding="utf-8")
    arbiter_path.write_text(json.dumps({**_payload("arbiter"), "model_family": "fam-c"}), encoding="utf-8")

    with pytest.raises(FrameworkError) as err:
        build_reviewers(
            db,
            {
                "author_reasoning": str(author_path),
                "review_panel": [str(rev_same_path)],
                "arbiter": str(arbiter_path),
                "idea_portfolio": {"oversight_protocol": "legacy-unconditional"},
            },
            mode="live",
            budget_microusd=1000,
            stage="idea",
            policy_version=LIGHT_POLICY,
        )
    assert err.value.code == "review_independence"

    reviewers, arbiter = build_reviewers(
        db,
        {
            "author_reasoning": str(author_path),
            "review_panel": [str(rev_same_path), str(rev_cross_path), str(rev_same_path)],
            "arbiter": str(arbiter_path),
            "idea_portfolio": {"oversight_protocol": "legacy-unconditional"},
        },
        mode="live",
        budget_microusd=1000,
        stage="idea",
        policy_version=LIGHT_POLICY,
    )
    assert len(reviewers) == 1
    assert reviewers[0].model_family == "fam-b"
    assert arbiter is None

    # Empty author_family still works in build_reviewers without breaking mock/partial configs
    reviewers_no_author, _ = build_reviewers(
        db,
        {"review_panel": [str(rev_same_path)], "arbiter": str(arbiter_path)},
        mode="live",
        budget_microusd=1000,
        stage="idea",
        policy_version=LIGHT_POLICY,
    )
    assert len(reviewers_no_author) == 1


def test_workbench_configuration_readiness_is_stage_specific(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "offline-fixture")
    store = ProfileStore(tmp_path)
    model = _model(store)
    store.save_execution("single", {"mode": "live", "roles": {"review_model_configs": [model["version_id"]]}},
                         expected_version=None, idempotency_key="single-reviewer")
    app = SimpleNamespace(state=SimpleNamespace(profile_store=store, policy_defaults={}, research_review_factory=None))
    assert _review_configured(app) == {"idea": True, "method": True, "proposal": False, "legacy": False}


def _maintenance_job(db, identity, kind, phase, payload, execution_id, parent, *, status="running", result=None):
    from edara.framework.execution.store import canonical
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (identity, "research", kind, phase, status, canonical(payload), canonical(result) if result else None, "now"))
    db.conn.commit()
    RuntimeService(db.conn).bind_job(identity, execution_id, parent_job_id=parent)
    return identity


def _maintenance_selected(research):
    from tests.framework.test_research_versions import approve, promotion
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    approve(db, service, first)
    service.promote(promotion(service, first))
    db.conn.executescript(
        "CREATE TABLE IF NOT EXISTS policy_runs ("
        "policy_run_id TEXT PRIMARY KEY, workspace TEXT, mode TEXT, policy_model TEXT, audit_model TEXT, "
        "max_steps INTEGER, budget_microusd INTEGER, config_sha256 TEXT, config_json TEXT, execution_id TEXT, "
        "status TEXT, started_at TEXT, ended_at TEXT, error TEXT);"
        "CREATE TABLE IF NOT EXISTS policy_steps ("
        "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, observation_sha256 TEXT, "
        "action TEXT, decision_json TEXT, audit_json TEXT, status TEXT, created_at TEXT, decision_job_id TEXT, audit_job_id TEXT, "
        "action_job_id TEXT, result_json TEXT, error TEXT);"
    )
    return db, service, contract


def _maintenance_step(db, service, execution, contract, selection_revision):
    from edara.framework.execution.store import canonical
    from edara.framework.policy.bootstrap import _ensure_mandate
    _ensure_mandate(db.conn, contract["version_id"])
    decision = {
        "action": "select_candidate",
        "parameters": {"operation": "withdraw"},
        "budget_microusd": 0,
        "expected_selection_revision": selection_revision,
        "review_policy_version": active_policy(db.conn),
        "reason": "Reconsider the selected direction without new provider sends.",
    }
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,"
               "config_sha256,config_json,execution_id,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("policy-run", "fixture", "fake", "fixed-policy", "independent-audit", 10, 100_000,
                execution["config_sha256"], canonical(execution["config"]), execution["execution_id"], "running", "now"))
    db.conn.commit()
    payload = {"policy_run_id": "policy-run", "step_id": "selection-step", "decision": decision}
    action = _maintenance_job(db, "selection-action", "policy_dispatch", "policy_dispatch", payload,
                              execution["execution_id"], execution["execution_id"])
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,"
               "audit_json,status,created_at,audit_job_id,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("selection-step", "policy-run", 0, "withdraw-step", "observation", "select_candidate", canonical(decision),
                None, "running", "now", None, action))
    db.conn.commit()
    maintenance = _maintenance_job(db, "selection-maintenance", "policy_selection_maintenance", "research", payload,
                                   execution["execution_id"], action)
    return action, maintenance, decision


def _withdraw_selection(service, contract, maintenance):
    from edara.framework.execution.context import current_context
    preview = service.preview_rollback({"target_version_id": None,
        "expected_selection_revision": service.selection_revision(),
        "expected_topic_contract_version": contract["version_id"], "reason": "Reconsider the selected direction"})
    assert preview["applicable"], preview
    return service.apply_rollback({"preview": preview, "idempotency_key": "withdraw",
        "execution_context": {"source": "policy", "actor": "policy-selector", "job_id": maintenance,
                              "policy_run_id": "policy-run", "policy_step_id": "selection-step",
                              "execution_id": current_context(service.conn)["execution_id"]}})


def test_light_withdrawal_uses_real_decision_without_invented_audit(research):
    from edara.framework.execution.context import execution_scope, job_scope, selection_maintenance_scope, require_job
    from edara.framework.domain.contracts import FrameworkError
    import pytest
    db, service, contract = _maintenance_selected(research)
    service.apply_review_policy(service.review_policy_preview(), idempotency_key="light",
                                execution_context={"source": "test", "actor": "operator"})
    calls = db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"]
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _maintenance_step(db, service, execution, contract, service.selection_revision())
        planner = _maintenance_job(db, "saved-planner", "policy_decision", "policy",
            {"step_id": "selection-step", "policy_run_id": "policy-run"}, execution["execution_id"],
            execution["execution_id"], status="done", result=decision)
        db.execute("UPDATE policy_steps SET decision_job_id=? WHERE step_id='selection-step'", (planner,))
        db.conn.commit()
        with job_scope(db, action), job_scope(db, maintenance), selection_maintenance_scope(db, maintenance) as proof:
            assert proof["authorization"] == "policy_decision" and proof["audit_job_id"] is None
            with pytest.raises(FrameworkError) as rejected:
                require_job(db.conn, maintenance)
            assert rejected.value.code == "runtime_maintenance_only"
            _withdraw_selection(service, contract, maintenance)
    assert service.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == calls
    assert not db.fetchone("SELECT 1 FROM jobs WHERE kind='policy_audit'")


def test_review_recover_cli_preserves_incomplete_old_bundle(research, capsys):
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research.models import ReviewRequest, ExecutionContext
    from edara.framework.research.reviews import get_bundle, _perform
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    reviewers = fake_reviewers(db)
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="partial-bundle", mode="fake",
        execution_context=ExecutionContext(source="test", actor="reviewer-runner")), policy)
    _perform(db, bundle, reviewers[0], role="reviewer")
    before = db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"]
    args = ["review-recover", "--workspace", str(db.path.parent), "--bundle", bundle["bundle_id"],
            "--expected-binding-fingerprint", bundle["binding_sha256"], "--idempotency-key", "recover-old-slot"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "completed" and first["budget"]["limit_microusd"] == 0
    assert first["result"]["review_completed"] is False
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["execution_id"] == first["execution_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == before
    assert len(get_bundle(db.conn, bundle["bundle_id"])["policy"]["reviewers"]) == 3
