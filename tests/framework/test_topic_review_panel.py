from __future__ import annotations

from edara.framework.p1a.db import Database
from edara.framework.topic.contract import freeze
from edara.framework.topic.models import QueryDirection, TopicBrief
from edara.framework.topic.review import AlignmentPanel, TopicReviewer


class FakeClient:
    def __init__(self, verdict):
        self.verdict = verdict

    def complete_json(self, system, user, *, job_id=None, kind=None):
        return {"verdict": self.verdict, "rq_coverage": {"rq-1": "direct", "rq-2": "partial"},
                "confidence": 0.8, "findings": [], "required_changes": []}


def _contract(tmp_path):
    db = Database(tmp_path / "research.db")
    brief = TopicBrief(topic="low probability", research_questions=("RQ one", "RQ two"),
                       query_directions=(QueryDirection(name="query", queries=("query",)),))
    return db, freeze(db, brief, user_topic=brief.topic)


def test_panel_passes_majority_aligned(tmp_path):
    db, contract = _contract(tmp_path)
    panel = AlignmentPanel(db, [TopicReviewer(FakeClient("aligned"), family="a"),
                                TopicReviewer(FakeClient("aligned"), family="b"),
                                TopicReviewer(FakeClient("partially_aligned"), family="c")])
    result = panel.evaluate(contract, {"title": "proposal"}, kind="p3_proposal", target_id="p3-1",
                            artifact_sha256="sha", job_id="j")
    assert result["decision"]["verdict"] == "aligned"
    assert db.fetchone("SELECT COUNT(*) n FROM review_votes")["n"] == 3
    db.close()


def test_panel_blocks_one_misaligned(tmp_path):
    db, contract = _contract(tmp_path)
    panel = AlignmentPanel(db, [TopicReviewer(FakeClient("aligned")),
                                TopicReviewer(FakeClient("aligned")),
                                TopicReviewer(FakeClient("misaligned"))])
    result = panel.evaluate(contract, {"title": "proposal"}, kind="p3_proposal", target_id="p3-2",
                            artifact_sha256="sha", job_id="j")
    assert result["decision"]["verdict"] == "misaligned"
    db.close()


def test_panel_without_reviewers_is_blocked(tmp_path):
    db, contract = _contract(tmp_path)
    panel = AlignmentPanel(db, [])
    try:
        panel.evaluate(contract, {}, kind="p3_proposal", target_id="p3-3", artifact_sha256="sha", job_id="j")
    except Exception as error:
        assert "reviewer" in str(error).lower()
    else:
        raise AssertionError("empty panel must fail")
    db.close()
