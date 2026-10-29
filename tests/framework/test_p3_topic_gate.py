from __future__ import annotations

from edara.framework.p3.runner import P3Runner
from edara.framework.p3.fake import heuristic_editor
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.service import ResearchService

from tests.framework.test_p3_slice import _p2_workspace


def _runner(workspace, verdict):
    runner = P3Runner(workspace, mode="fake", budget_microusd=1_000_000)
    runner.editor_client = FixtureJsonClient(p3_editor=heuristic_editor)
    runner.reviewers = fake_reviewers(runner.db, overrides={"alignment": verdict})
    return runner


def test_aligned_p3_qualifies_through_three_stage_reviewers(tmp_path):
    runner = _runner(_p2_workspace(tmp_path), "pass")
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["qualification"]["qualification"] == "eligible"
        bundle = result["qualification"]["review_bundle_id"]
        assert runner.db.fetchone("SELECT COUNT(*) n FROM research_review_attempts WHERE bundle_id=? AND role='reviewer'",
                                 (bundle,))["n"] == 3
    finally:
        runner.close()


def test_misaligned_p3_cannot_qualify_from_legacy_final_review(tmp_path):
    runner = _runner(_p2_workspace(tmp_path), "misaligned")
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["proposal_status"] == "rejected"
        assert result["qualification"]["qualification"] == "ineligible"
        svc = ResearchService(runner.db.conn)
        proposal = next(item for item in svc.snapshot()["artifacts"] if item["kind"] == "proposal")
        assert svc.eligibility(proposal["version_id"])["qualification"] != "eligible"
    finally:
        runner.close()
