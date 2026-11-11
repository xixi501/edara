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


def test_scope_accepts_1500_characters_and_rejects_1501():
    import pytest
    from pydantic import ValidationError

    base = {"topic": "code generation evaluation", "query_directions": (
        {"name": "general", "queries": ("code generation evaluation",)},)}
    assert len(TopicBrief(scope="x" * 1500, **base).scope) == 1500
    with pytest.raises(ValidationError):
        TopicBrief(scope="x" * 1501, **base)


def test_justified_scope_guidance_states_the_length_target():
    from edara.framework.policy.guidance import JUSTIFIED_SCOPE_VERSION, scope_prompt

    prompt = scope_prompt(JUSTIFIED_SCOPE_VERSION)
    assert "1200 characters" in prompt
