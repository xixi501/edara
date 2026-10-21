from __future__ import annotations

from pathlib import Path

from edara.framework.design.rubrics_data import SPEC
from edara.framework.p1a.db import Database
from edara.framework.p3.runner import P3Runner
from edara.framework.p3.fake import heuristic_editor
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.topic.contract import freeze
from edara.framework.topic.models import QueryDirection, TopicBrief
from edara.framework.topic.review import AlignmentPanel, TopicReviewer

from tests.framework.test_p3_slice import _p2_workspace


class ReviewClient:
    def __init__(self, verdict):
        self.verdict = verdict

    def complete_json(self, system, user, *, job_id=None, kind=None):
        return {"verdict": self.verdict, "rq_coverage": {"rq-1": "direct"},
                "confidence": 0.9, "findings": [], "required_changes": []}


def _contract(workspace: Path):
    db = Database(workspace / "research.db")
    brief = TopicBrief(topic="fixture topic", research_questions=("Does it work?",),
                       query_directions=(QueryDirection(name="query", queries=("query",)),))
    contract = freeze(db, brief, user_topic=brief.topic)
    return db, contract


def _editor_with_coverage(prompt: str) -> dict:
    payload = heuristic_editor(prompt)
    payload["rq_coverage"] = {"rq-1": "direct"}
    return payload


def _runner(workspace: Path, verdict: str):
    db, contract = _contract(workspace)
    panel = AlignmentPanel(db, [TopicReviewer(ReviewClient(verdict), family=f"f{i}") for i in range(3)])
    runner = P3Runner(workspace, mode="fake", budget_microusd=1_000_000, alignment_panel=panel)
    fixture = FixtureJsonClient(p3_editor=_editor_with_coverage, p3_final_review=lambda prompt: {
        "verdict": "accepted_with_limits", "scores": {"readability": 4, "traceability": 4,
        "grounding": 4, "falsifiability": 4}, "rubric_version": "v1",
        "rubric_ratings": [{"criterion_id": item["criterion_id"], "level": "stage_adequate",
                            "note": "fixture", "evidence_ids": []}
                           for item in SPEC["criteria"]],
        "findings": [], "reason": "fixture"})
    runner.editor_client = fixture
    runner.reviewer_client = fixture
    return runner, db


def test_aligned_p3_reaches_final_review(tmp_path):
    workspace = _p2_workspace(tmp_path)
    runner, db = _runner(workspace, "aligned")
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert runner.db.fetchone("SELECT verdict FROM reviews WHERE target_kind='p3_proposal'")["verdict"] == "accepted_with_limits"
        assert db.fetchone("SELECT aggregate_verdict FROM review_panels")["aggregate_verdict"] == "aligned"
    finally:
        runner.close(); db.close()


def test_misaligned_p3_is_blocked_before_final_review(tmp_path):
    workspace = _p2_workspace(tmp_path)
    runner, db = _runner(workspace, "misaligned")
    try:
        result = runner.run()
        assert result["status"] == "topic_misaligned"
        assert runner.db.fetchone("SELECT verdict FROM reviews WHERE target_kind='p3_proposal'") is None
        assert runner.db.fetchone("SELECT status FROM p3_proposals")["status"] == "incomplete"
    finally:
        runner.close(); db.close()
