from __future__ import annotations

from edara.framework.domain.review_packet import project
from edara.framework.topic.models import QueryDirection, TopicBrief
from edara.framework.topic.contract import TopicContract


class Contract:
    def __init__(self):
        self.brief = TopicBrief(topic="generic", research_questions=("one", "two", "three"),
                                query_directions=(QueryDirection(name="query", queries=("query",)),))
        self.rq_ids = ("rq-1", "rq-2", "rq-3")
        self.scope_rq_ids = ("rq-1", "rq-3")

    @property
    def primary_rq_ids(self):
        return ("rq-1",)


def test_packet_only_contains_allowed_rqs():
    packet = project(Contract(), {"rq_ids": ["rq-1", "rq-2", "rq-3"], "rq_coverage": {"rq-2": "direct"}}, kind="p2_idea")
    assert packet.allowed_rq_ids == ("rq-1", "rq-3")
    assert [q.rq_id for q in packet.primary_questions] == ["rq-1"]
    assert [q.rq_id for q in packet.supporting_questions] == ["rq-3"]
    assert packet.artifact["rq_ids"] == ["rq-1", "rq-3"]
    assert "rq-2" not in str(packet.artifact)


def test_db_json_is_projected_and_in_scope_rq2_is_preserved():
    brief = TopicBrief(topic="generic", research_questions=("one", "two", "three"),
                       query_directions=(QueryDirection(name="query", queries=("query",)),))
    contract = TopicContract(contract_id="test", user_topic="generic", brief=brief,
        rq_ids=("rq-1", "rq-2", "rq-3"), scope_rq_ids=("rq-2",),
        required_rq_ids_by_stage={stage: ("rq-2",) for stage in ("idea", "method", "proposal")})
    packet = project(contract, {"rq_ids": '["rq-1","rq-2"]',
        "rq_coverage": '{"rq-1":"direct","rq-2":"partial"}',
        "experiment_json": '{"rq-2":{"text":"allowed"},"rq-3":{"text":"excluded"},"primary_rq_id":"rq-3"}'}, kind="idea")
    assert packet.artifact["rq_ids"] == ["rq-2"]
    assert packet.artifact["rq_coverage"] == {"rq-2": "partial"}
    assert packet.artifact["experiment_json"] == {"rq-2": {"text": "allowed"}}
    assert [question.rq_id for question in packet.primary_questions] == ["rq-2"]
