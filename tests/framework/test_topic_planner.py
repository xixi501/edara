from __future__ import annotations

from edara.framework.scout.coverage import CoverageJudge
from edara.framework.topic.models import TopicBrief
from edara.framework.topic.planner import TopicPlanner


def test_topic_planner_fallback_builds_bounded_directions():
    brief = TopicPlanner(min_papers=3, max_papers=12).plan("code generation evaluation methods")
    assert isinstance(brief, TopicBrief)
    assert brief.min_papers == 3
    assert brief.max_papers == 12
    assert brief.query_directions


def test_coverage_judge_fallback_never_approves_empty_corpus(tmp_path):
    brief = TopicBrief(topic="code generation evaluation", query_directions=(
        {"name": "general", "queries": ("code generation evaluation",)},))
    result = CoverageJudge().assess(tmp_path, brief, [])
    assert result.sufficient is False
    assert result.papers == 0
