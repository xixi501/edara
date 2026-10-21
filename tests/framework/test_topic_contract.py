from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now
from edara.framework.p2.agents import P2Decider
from edara.framework.p2.db import ensure_schema as ensure_p2
from edara.framework.topic.contract import coverage_complete, ensure_from_brief, freeze
from edara.framework.topic.db import ensure_schema as ensure_topic
from edara.framework.topic.models import QueryDirection, TopicBrief


def _brief() -> TopicBrief:
    return TopicBrief(topic="low probability forecasting", research_questions=("RQ one", "RQ two"),
                      query_directions=(QueryDirection(name="direction", queries=("query",)),),
                      min_papers=3, max_papers=8)


def _db(tmp_path):
    db = Database(tmp_path / "research.db")
    ensure_topic(db)
    ensure_p2(db)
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
    db.close()


def test_p2_decider_refuses_unmapped_idea_when_contract_exists(tmp_path):
    db, brief = _db(tmp_path)
    freeze(db, brief, user_topic=brief.topic)
    db.execute("INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,status,created_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("pg-1", "missing_bridge", "gap claim", "[]", "[]", "[]", "reason", '["rq-1"]', "proposed", now()))
    db.execute("INSERT INTO p2_ideas(idea_id,gap_id,branch_id,operator,title,mechanism,prediction,falsifier,"
               "evidence_ids,mechanism_ids,rq_ids,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("idea-1", "pg-1", "br-1", "measurement", "idea", "mechanism", "prediction", "falsifier",
                "[]", "[]", "[]", "accepted_with_limits", now()))
    db.execute("INSERT INTO p2_branches(branch_id,parent_id,artifact_kind,artifact_id,status,score,budget_microusd,"
               "spent_microusd,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("br-1", None, "idea", "idea-1", "active", None, 1000, 0, "test", now(), now()))
    db.execute("INSERT INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,verdict,findings,"
               "reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("rev-1", "p2", "p2_idea", "idea-1", "sha", "accepted", "[]", "test", "{}", now()))
    db.conn.commit()
    with pytest.raises(FrameworkError) as error:
        P2Decider(db).run()
    assert error.value.code == "topic_mapping_missing"
    db.close()


def test_rq_coverage_requires_every_contract_rq(tmp_path):
    db, brief = _db(tmp_path)
    contract = freeze(db, brief, user_topic=brief.topic)
    assert not coverage_complete(contract, {"rq-1": "direct"})
    assert coverage_complete(contract, {"rq-1": "direct", "rq-2": "partial"})
    assert not coverage_complete(contract, {"rq-1": "direct", "rq-2": "missing"})
    db.close()
