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
    from edara.framework.policy.guidance import IDEA_SCOPE_VERSION, scope_prompt

    prompt = scope_prompt(IDEA_SCOPE_VERSION)
    assert "1200 characters" in prompt


def test_topic_planner_parse_unions_valid_stage_indices_into_scope():
    planner = TopicPlanner(min_papers=3, max_papers=10)
    raw = {
        "topic": "Adaptive Speculative Decoding",
        "scope": "Bounded evaluation of speculative decoding.",
        "research_questions": ["Q1?", "Q2?", "Q3?"],
        "scope_question_indices": [1, 2],
        "required_question_indices_by_stage": {
            "idea": [1],
            "method": [1, 2],
            "proposal": [1, 2, 3],
        },
        "query_directions": [{"name": "core", "queries": ["speculative decoding"]}],
        "min_papers": 3,
        "max_papers": 10,
    }
    brief = planner.parse(raw)
    assert brief.scope_question_indices == (1, 2, 3)
    assert brief.required_question_indices_by_stage["proposal"] == (1, 2, 3)


def test_topic_planner_retries_once_on_schema_validation_error():
    class RepairOnceClient:
        def __init__(self):
            self.calls = 0

        def complete_json(self, system, user, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"topic": "x", "query_directions": []}
            return {
                "topic": "Adaptive Speculative Decoding",
                "scope": "Valid scope.",
                "research_questions": ["Q1?"],
                "scope_question_indices": [1],
                "required_question_indices_by_stage": {"idea": [1], "method": [1], "proposal": [1]},
                "query_directions": [{"name": "core", "queries": ["speculative decoding"]}],
                "min_papers": 3,
                "max_papers": 10,
            }

    client = RepairOnceClient()
    brief = TopicPlanner(client, min_papers=3, max_papers=10).plan("Adaptive Speculative Decoding")
    assert client.calls == 2
    assert brief.research_questions == ("Q1?",)

