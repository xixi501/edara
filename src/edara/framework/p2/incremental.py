"""Controlled P2 rebuild after new evidence is admitted.

Corpus/evidence are retained. Derived P2 artifacts are snapshotted into
p2_derived_archive and removed from the active graph, then P2 recomputes from
the enlarged corpus. Old P3 proposals are never touched by this module.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now
from .db import ensure_schema
from .runner import P2Runner, PaperSpec
from ..policy.entrypoints import execute_stage, client_configs


DERIVED = ("p2_briefs", "p2_methods", "p2_ideas", "p2_gaps", "p2_cross_edges",
           "p2_mechanisms", "p2_mechanism_links", "p2_conditions", "p2_condition_links",
           "p2_branches", "p2_merges", "p2_review_batches", "p2_review_batch_items")


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _archive(db: Database, event_id: str, kind: str, rows) -> int:
    count = 0
    for row in rows:
        payload = json.dumps(dict(row), ensure_ascii=False, sort_keys=True)
        db.execute("INSERT INTO p2_derived_archive(archive_id,event_id,kind,payload,created_at) "
                   "VALUES(?,?,?,?,?)",
                   ("arch-" + _sha(f"{event_id}:{kind}:{payload}")[:24], event_id, kind, payload, now()))
        count += 1
    db.conn.commit()
    return count


def archive_derived(db: Database, reason: str, new_references: list[str]) -> tuple[str, dict]:
    ensure_schema(db)
    event_id = "p2inc-" + uuid.uuid4().hex[:16]
    db.execute("INSERT INTO p2_incremental_events(event_id,reason,new_references,archived_counts,status,created_at) "
               "VALUES(?,?,?,?,?,?)",
               (event_id, reason, json.dumps(new_references, ensure_ascii=False), "{}", "running", now()))
    db.conn.commit()
    counts = {}
    for table in DERIVED:
        if table == "p2_review_batch_items":
            rows = db.fetchall("SELECT * FROM p2_review_batch_items")
        else:
            rows = db.fetchall(f"SELECT * FROM {table}")
        counts[table] = _archive(db, event_id, table, rows)
    reviews = db.fetchall("SELECT * FROM reviews WHERE target_kind IN ('p2_idea','p2_method')")
    counts["reviews"] = _archive(db, event_id, "reviews", reviews)
    with db.transaction() as conn:
        for table in DERIVED:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM reviews WHERE target_kind IN ('p2_idea','p2_method')")
    db.meta_set("p2_gaps_attempted", "0")
    db.execute("UPDATE p2_incremental_events SET archived_counts=?, status='archived' WHERE event_id=?",
               (json.dumps(counts, ensure_ascii=False), event_id))
    db.conn.commit()
    db.event("p2", "incremental_archived", event_id,
             {"reason": reason, "new_references": new_references, "counts": counts})
    return event_id, counts


def run_with_runner(runner: P2Runner, new_references: list[str], reason: str) -> dict:
    origin = getattr(runner.db, "research_execution_context", {})
    return execute_stage(runner.db, kind="p2_supplement", budget_microusd=runner.budget_microusd,
                         config={**runner.execution_config(), "new_references": new_references, "reason": reason},
                         source=origin.get("source", "system"), actor=origin.get("actor", "p2_supplement"),
                         execution_id=origin.get("execution_id"),
                         run=lambda: _run_with_runner(runner, new_references, reason))


def _run_with_runner(runner: P2Runner, new_references: list[str], reason: str) -> dict:
    job = runner._start("ingest", {"incremental": True})
    try:
        ingested = runner._ingest(job)
    except Exception as error:
        runner._fail(job, error)
        raise
    runner._finish(job, ingested)
    if not ingested.get("added"):
        raise FrameworkError("incremental_no_new_paper", "No new corpus paper was added")
    event_id, archived = archive_derived(runner.db, reason, new_references)
    result = runner.run()
    runner.db.execute("UPDATE p2_incremental_events SET status=?, error=? WHERE event_id=?",
                      (result.get("status"), result.get("error"), event_id))
    runner.db.conn.commit()
    return {"event_id": event_id, "archived": archived, "new_papers": ingested["added"],
            "status": result.get("status"), "p2": result}


class IncrementalP2:
    def __init__(self, workspace: str | Path, all_papers: list[PaperSpec], *, mode: str = "fake",
                 budget_microusd: int = 5_000_000, parser_config: dict | None = None,
                 parser_workspace: str | Path | None = None, max_sections: int = 3,
                 max_steps: int = 160):
        self.workspace = Path(workspace)
        self.all_papers = list(all_papers)
        self.mode = mode
        self.budget_microusd = budget_microusd
        self.parser_config = parser_config
        self.parser_workspace = parser_workspace
        self.max_sections = max_sections
        self.max_steps = max_steps

    def run(self, new_references: list[str], clients: dict, reason: str) -> dict:
        runner = P2Runner(self.workspace, self.all_papers, mode=self.mode,
                          budget_microusd=self.budget_microusd, parser_config=self.parser_config,
                          parser_workspace=self.parser_workspace, max_sections=self.max_sections,
                          max_steps=self.max_steps)
        runner.atomize_client = clients["atomize"]
        runner.canonical_client = clients["canonical"]
        runner.cross_client = clients["cross"]
        runner.gap_client = clients["gap"]
        runner.idea_client = clients["idea"]
        runner.critic_client = clients["critic"]
        runner.method_client = clients["method"]
        try:
            return run_with_runner(runner, new_references, reason)
        finally:
            runner.close()
