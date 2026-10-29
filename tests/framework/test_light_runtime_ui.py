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
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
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
    assert not db.fetchone("SELECT 1 FROM calls")


def test_workbench_configuration_readiness_is_stage_specific(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "offline-fixture")
    store = ProfileStore(tmp_path)
    model = _model(store)
    store.save_execution("single", {"mode": "live", "roles": {"review_model_configs": [model["version_id"]]}},
                         expected_version=None, idempotency_key="single-reviewer")
    app = SimpleNamespace(state=SimpleNamespace(profile_store=store, policy_defaults={}, research_review_factory=None))
    assert _review_configured(app) == {"idea": True, "method": True, "proposal": False, "legacy": False}


def test_light_withdrawal_uses_real_decision_without_invented_audit(research):
    from edara.framework.execution.context import execution_scope, job_scope, selection_maintenance_scope, require_job
    from edara.framework.domain.contracts import FrameworkError
    from tests.framework.test_policy_maintenance import _selected, _policy_step, _job, _withdraw
    import pytest
    db, service, contract = _selected(research)
    service.apply_review_policy(service.review_policy_preview(), idempotency_key="light",
                                execution_context={"source": "test", "actor": "operator"})
    calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    with execution_scope(db, kind="policy", budget_microusd=100_000) as execution:
        action, maintenance, decision = _policy_step(db, execution, contract, service.selection_revision(), audit=False)
        planner = _job(db, "saved-planner", "policy_decision", "policy",
            {"step_id": "selection-step", "policy_run_id": "policy-run"}, execution["execution_id"],
            execution["execution_id"], status="done", result=decision)
        db.execute("UPDATE policy_steps SET decision_job_id=? WHERE step_id='selection-step'", (planner,))
        db.conn.commit()
        with job_scope(db, action), job_scope(db, maintenance), selection_maintenance_scope(db, maintenance) as proof:
            assert proof["authorization"] == "policy_decision" and proof["audit_job_id"] is None
            with pytest.raises(FrameworkError) as rejected:
                require_job(db.conn, maintenance)
            assert rejected.value.code == "runtime_maintenance_only"
            _withdraw(service, contract, maintenance)
    assert service.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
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
    before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    args = ["review-recover", "--workspace", str(db.path.parent), "--bundle", bundle["bundle_id"],
            "--expected-binding-fingerprint", bundle["binding_sha256"], "--idempotency-key", "recover-old-slot"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "completed" and first["budget"]["limit_microusd"] == 0
    assert first["result"]["review_completed"] is False
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["execution_id"] == first["execution_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before
    assert len(get_bundle(db.conn, bundle["bundle_id"])["policy"]["reviewers"]) == 3
