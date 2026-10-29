from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p2.agents import P2IdeaReviser, ExperimentCardDesigner
from edara.framework.p3.agents import write_proposal
from edara.framework.policy.dispatch import Dispatcher
from tests.framework.legacy_policy_fixture import PolicyLoop
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.policy.state import inspect
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.reviews import Reviewer
from edara.framework.research.service import ResearchService
from edara.framework.execution.context import execution_scope
from tests.framework.test_p2_slice import _runner
from tests.framework.test_p3_slice import _p2_workspace, _p3_runner


def _revise(svc, version, **changes):
    return svc.create_version({
        "artifact_id": version["artifact_id"], "kind": version["kind"],
        "payload": {**version["payload"], **changes}, "expected_head": version["version_id"],
        "topic_contract_version": version["topic_contract_version"],
        "dependency_version_ids": [item["version_id"] for item in version["dependencies"]],
        "idempotency_key": "test-edit:" + version["version_id"], "reason": "Explicit fixture user revision",
        "execution_context": {"source": "human", "actor": "fixture-user"},
    })


class _OneDispatch:
    def decide(self, observation, **kwargs):
        return PolicyDecision(action="dispatch", role="p2", budget_microusd=1_000_000, reason="Fixture P2 research")

    def audit(self, decision, observation, **kwargs):
        return AuditDecision(verdict="approve", risk="medium", reason="Fixture conditional approval",
                             output_requirements=({"text": "Disclose the remaining comparison limitation in the research design.",
                                                   "required_by": "idea_to_method"},))


@pytest.mark.parametrize("condition_passes", [True, False])
def test_policy_conditions_and_origin_reach_real_stage_reviews(tmp_path, condition_passes):
    runner = _runner(tmp_path)
    try:
        with execution_scope(runner.db, kind="fixture_ingest", budget_microusd=0):
            ingest = runner._start("ingest", {})
            runner._finish(ingest, runner._ingest(ingest))
        captured = []
        original = runner.idea_client.handlers["p2_ideas"]
        runner.idea_client.handlers["p2_ideas"] = lambda prompt: (captured.append(json.loads(prompt)) or original(prompt))
        reviewers = fake_reviewers(runner.db)
        if not condition_passes:
            class MissingCondition(FakeStageClient):
                def response(self, request):
                    self.overrides = {key: "partial" for key in request["packet"]["required_criteria"]
                                      if key.startswith("requirement:")}
                    return super().response(request)
            reviewers = [Reviewer(item.reviewer_id, item.model_family, item.config_hash,
                                  MissingCondition(runner.db)) for item in reviewers]
        dispatcher = Dispatcher(runner.workspace, mode="fake", reviewers=reviewers,
            p2_clients={key: getattr(runner, key + "_client")
                        for key in ("atomize", "canonical", "cross", "gap", "idea", "critic", "method")})
        policy = _OneDispatch()
        result = PolicyLoop(runner.workspace, policy, dispatcher, mode="fake", execute=True,
                            audit_model=policy, max_steps=1, budget_microusd=1_000_000).run()
        assert result["status"] == ("paused" if condition_passes else "dispatch_failed")
        svc = ResearchService(runner.db.conn)
        versions = svc.snapshot()["candidates"]
        assert versions and captured[0]["required_changes"]
        step = runner.db.fetchone("SELECT step_id FROM policy_steps WHERE policy_run_id=?", (result["run_id"],))["step_id"]
        for version in versions:
            context = version["provenance"]["execution_context"]
            assert context["source"] == "policy"
            assert context["policy_run_id"] == result["run_id"] and context["policy_step_id"] == step
            assert version["requirements"][0]["source_ref"] == "policy-step:" + step
        assert bool(svc.current_selection()) == condition_passes
        assert runner.db.fetchone("SELECT COUNT(*) n FROM calls c LEFT JOIN jobs j ON j.job_id=c.job_id "
                                 "WHERE c.kind='research_review' AND j.job_id IS NULL")["n"] == 0
    finally:
        runner.close()


def test_author_revision_cannot_overwrite_a_concurrent_user_revision(tmp_path):
    runner = _runner(tmp_path)
    try:
        assert runner.run()["status"] == "done"
        svc = ResearchService(runner.db.conn)
        before = svc.get_version(svc.current_selection()["version_id"])
        concurrent = []
        class Client:
            def complete_json(self, system, user, **kwargs):
                concurrent.append(_revise(svc, before, title="A concurrently edited fixture title"))
                return {key: before["payload"][key] for key in ("title", "mechanism", "prediction", "falsifier", "rq_ids")}
        with execution_scope(runner.db, kind="fixture_revision", budget_microusd=0):
            job = runner._start("fixture_revision", {})
            with pytest.raises(FrameworkError, match="head changed"):
                P2IdeaReviser(runner.db, Client()).run(before["artifact_id"], ["Make a revision"], job)
        assert svc.head(before["artifact_id"])["version_id"] == concurrent[0]["version_id"]
        assert svc.get_version(before["version_id"])["payload"] == before["payload"]
        state = inspect(runner.workspace)
        assert not state.p2_brief and not state.p3_review
        assert state.research_blockers
    finally:
        runner.close()


def test_card_unknown_is_not_retried_or_committed(tmp_path):
    runner = _runner(tmp_path)
    try:
        assert runner.run()["status"] == "done"
        svc = ResearchService(runner.db.conn)
        before = svc.get_version(svc.current_selection()["version_id"])
        class UnknownClient:
            calls = 0
            def complete_json(self, system, user, **kwargs):
                self.calls += 1
                raise FrameworkError("outcome_unknown", "Fixture unknown delivery")
        client = UnknownClient()
        with execution_scope(runner.db, kind="fixture_card", budget_microusd=0):
            job = runner._start("fixture_card", {})
            with pytest.raises(FrameworkError, match="unknown"):
                ExperimentCardDesigner(runner.db, client).run(before["artifact_id"], job)
        assert client.calls == 1
        assert svc.head(before["artifact_id"])["version_id"] == before["version_id"]
        assert runner.db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='p2_experiment_card' AND status='blocked'")["n"] == 1
    finally:
        runner.close()


def test_changed_proposal_head_blocks_runner_and_export(tmp_path):
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
        original_file = (workspace / "proposal.md").read_bytes()
        svc = ResearchService(runner.db.conn)
        proposal = next(item for item in svc.snapshot()["artifacts"] if item["kind"] == "proposal")
        _revise(svc, proposal, title="An explicitly revised Proposal title")
        assert runner.run()["status"] == "stale_proposal"
        with pytest.raises(FrameworkError, match="not the current"):
            write_proposal(runner.db, workspace)
        assert (workspace / "proposal.md").read_bytes() == original_file
        assert inspect(workspace).p3_review is None
    finally:
        runner.close()


@pytest.mark.parametrize("force_new", [False, True])
def test_unsettled_review_never_triggers_another_editor_call(tmp_path, force_new):
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
        svc = ResearchService(runner.db.conn)
        proposal = next(item for item in svc.snapshot()["artifacts"] if item["kind"] == "proposal")
        eligibility = svc.eligibility(proposal["version_id"])
        attempt = runner.db.fetchone("SELECT call_ids_json FROM research_review_attempts WHERE bundle_id=? LIMIT 1",
                                     (eligibility["review_bundle_id"],))
        call_id = json.loads(attempt["call_ids_json"])[0]
        runner.db.execute("UPDATE calls SET phase='unknown',held_microusd=1 WHERE call_id=?", (call_id,))
        runner.db.conn.commit()
        count = runner.db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind IN ('p3_editor','p3_revision')")["n"]
        assert runner.run(force_new=force_new)["status"] == "review_unavailable"
        assert runner.db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind IN ('p3_editor','p3_revision')")["n"] == count
        with pytest.raises(FrameworkError, match="Unsettled"):
            write_proposal(runner.db, workspace)
    finally:
        runner.close()
