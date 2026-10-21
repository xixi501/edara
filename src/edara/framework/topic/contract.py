"""Frozen topic contract shared by P2 and P3.

The user topic and the model-generated TopicBrief are not the same artifact.
The contract freezes the RQ ids so downstream stages cannot silently replace
the question they were asked to answer.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..p1a.db import Database, now
from ..topic.models import TopicBrief

SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_contracts (
    contract_id TEXT PRIMARY KEY,
    user_topic TEXT NOT NULL,
    brief_json TEXT NOT NULL,
    rq_ids TEXT NOT NULL,
    out_of_scope TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class TopicContract(Contract):
    contract_id: str
    user_topic: str
    brief: TopicBrief
    rq_ids: tuple[str, ...]
    scope_rq_ids: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()

    @property
    def by_id(self) -> dict[str, str]:
        return {rq_id: question for rq_id, question in zip(self.rq_ids, self.brief.research_questions)}

    @property
    def primary_rq_ids(self) -> tuple[str, ...]:
        return (self.scope_rq_ids or self.rq_ids)[:1]

    @property
    def supporting_rq_ids(self) -> tuple[str, ...]:
        return (self.scope_rq_ids or self.rq_ids)[1:]

    @property
    def out_of_scope_rq_ids(self) -> tuple[str, ...]:
        scope = set(self.scope_rq_ids or self.rq_ids)
        return tuple(rq for rq in self.rq_ids if rq not in scope)


def ensure_schema(db: Database) -> None:
    db.conn.executescript(SCHEMA)
    columns = {row["name"] for row in db.fetchall("PRAGMA table_info(topic_contracts)")}
    if "scope_rq_ids" not in columns:
        db.execute("ALTER TABLE topic_contracts ADD COLUMN scope_rq_ids TEXT NOT NULL DEFAULT '[]'")
    db.conn.commit()


def freeze(db: Database, brief: TopicBrief, *, user_topic: str,
           out_of_scope: tuple[str, ...] = ()) -> TopicContract:
    ensure_schema(db)
    rq_ids = tuple(f"rq-{index}" for index in range(1, len(brief.research_questions) + 1))
    contract_id = "topic-" + _sha(json.dumps(
        {"topic": user_topic, "brief": brief.model_dump(mode="json")}, sort_keys=True, ensure_ascii=False))[:24]
    payload = brief.model_dump(mode="json")
    db.execute("INSERT OR IGNORE INTO topic_contracts(contract_id,user_topic,brief_json,rq_ids,"
               "out_of_scope,created_at) VALUES(?,?,?,?,?,?)",
               (contract_id, user_topic, json.dumps(payload, ensure_ascii=False, sort_keys=True),
                json.dumps(list(rq_ids)), json.dumps(list(out_of_scope), ensure_ascii=False), now()))
    db.conn.commit()
    return TopicContract(contract_id=contract_id, user_topic=user_topic, brief=brief,
                         rq_ids=rq_ids, scope_rq_ids=rq_ids[:3], out_of_scope=out_of_scope)


def active(db: Database) -> TopicContract | None:
    ensure_schema(db)
    row = db.fetchone("SELECT * FROM topic_contracts ORDER BY rowid DESC LIMIT 1")
    if row is None:
        return None
    return TopicContract(contract_id=row["contract_id"], user_topic=row["user_topic"],
                         brief=TopicBrief.model_validate(json.loads(row["brief_json"])),
                         rq_ids=tuple(json.loads(row["rq_ids"])),
                         scope_rq_ids=tuple(json.loads(row["scope_rq_ids"] or "[]")),
                         out_of_scope=tuple(json.loads(row["out_of_scope"] or "[]")))


def ensure_from_brief(db: Database) -> TopicContract | None:
    """Freeze the latest TopicBrief once, without rewriting an existing contract."""
    existing = active(db)
    if existing is not None:
        return existing
    if db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_briefs'") is None:
        return None
    row = db.fetchone("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1")
    if row is None:
        return None
    brief = TopicBrief.model_validate(json.loads(row["content_json"]))
    return freeze(db, brief, user_topic=brief.topic)


def mapped_rq_ids(db: Database) -> set[str]:
    contract = active(db)
    return set(contract.rq_ids) if contract else set()


def coverage_complete(contract: TopicContract | None, coverage: dict[str, str]) -> bool:
    if contract is None:
        return True
    covered = {key for key, value in coverage.items()
               if value in {"direct", "partial"} and key in contract.rq_ids}
    return covered == set(contract.rq_ids)


def valid_rq_ids(db: Database, values) -> tuple[str, ...]:
    allowed = mapped_rq_ids(db)
    if not allowed:
        return tuple(values or ())
    return tuple(item for item in (values or ()) if item in allowed)


def require_rq_ids(db: Database, values, *, target: str) -> tuple[str, ...]:
    cleaned = valid_rq_ids(db, values)
    if active(db) is not None and not cleaned:
        raise FrameworkError("topic_mapping_missing",
                             f"{target} must cite at least one TopicBrief rq_id")
    return cleaned
