from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now
from edara.framework.topic.contract import active, coverage_complete, ensure_from_brief, freeze
from edara.framework.topic.db import ensure_schema as ensure_topic
from edara.framework.topic.models import QueryDirection, TopicBrief


def _brief() -> TopicBrief:
    return TopicBrief(topic="low probability forecasting", research_questions=("RQ one", "RQ two"),
                      query_directions=(QueryDirection(name="direction", queries=("query",)),),
                      min_papers=3, max_papers=8)


def _db(tmp_path):
    db = Database(tmp_path / "research.db")
    ensure_topic(db)
    brief = _brief()
    db.execute("INSERT INTO topic_briefs(topic_brief_id,topic,content_json,model,created_at) VALUES(?,?,?,?,?)",
               ("tb-1", brief.topic, json.dumps(brief.model_dump(mode="json")), "test", now()))
    db.conn.commit()
    return db, brief


def test_contract_freezes_rq_ids_once(tmp_path):
    db, brief = _db(tmp_path)
    first = ensure_from_brief(db)
    second = ensure_from_brief(db)
    assert first.rq_ids == ("rq-1", "rq-2")
    assert first.contract_id == second.contract_id
    assert set(first.by_id) == {"rq-1", "rq-2"}
    assert first.scope_rq_ids == second.scope_rq_ids == ("rq-1", "rq-2")
    assert first.required_rq_ids_by_stage == second.required_rq_ids_by_stage
    db.close()


def test_rq_coverage_requires_every_contract_rq(tmp_path):
    db, brief = _db(tmp_path)
    contract = freeze(db, brief, user_topic=brief.topic)
    assert not coverage_complete(contract, {"rq-1": "direct"})
    assert not coverage_complete(contract, {"rq-1": "direct", "rq-2": "partial"})
    assert coverage_complete(contract, {"rq-1": "direct", "rq-2": "direct"})
    assert not coverage_complete(contract, {"rq-1": "direct", "rq-2": "missing"})
    db.close()


def test_required_questions_are_explicit_and_supporting_partial_is_not_a_blocker(tmp_path):
    db, brief = _db(tmp_path)
    required = {stage: ("rq-2",) for stage in ("idea", "method", "proposal")}
    contract = freeze(db, brief, user_topic=brief.topic, scope_rq_ids=("rq-1", "rq-2"),
                      required_rq_ids_by_stage=required)
    loaded = active(db)
    assert loaded.required_rq_ids_by_stage == required
    assert loaded.primary_rq_ids == ("rq-2",)
    assert coverage_complete(contract, {"rq-1": "partial", "rq-2": "direct"})
    assert not coverage_complete(contract, {"rq-1": "direct", "rq-2": "partial"})
    db.close()
