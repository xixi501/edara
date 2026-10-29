"""P1b agents: GapFinder, NearestWork, Ideator, independent Critic, compare,
promote/prune and Decision Brief.

The P1a source-fidelity evidence stays authoritative. P1b appends derived gaps,
works, ideas, branches and reviews; failed/pruned branches are never deleted.
"""
from __future__ import annotations

from ..execution.output_catalog import semantic_failure, require_live_contract

import hashlib
import json
import re
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.client import ModelOutputError
from ..p1a.db import Database, now
from .models import (CriticOutput, EdgeCriticOutput, GapOutput, GAP_MOTIFS, IdeatorOutput, OPERATORS)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "/")


def _target_hash(db: Database, target_kind: str, target_id: str) -> str:
    if target_kind == "idea":
        row = db.fetchone("SELECT * FROM p1b_ideas WHERE idea_id=?", (target_id,))
    elif target_kind == "gap":
        row = db.fetchone("SELECT * FROM p1b_gaps WHERE gap_id=?", (target_id,))
    elif target_kind == "relation":
        row = db.fetchone("SELECT * FROM relations WHERE relation_id=?", (target_id,))
    else:
        row = None
    return _sha(_canonical(dict(row) if row else {"missing": target_id}))


def snapshot(db: Database, label: str, branch_id: str | None = None) -> str:
    """Record statuses before a reversible move; never deletes artifacts."""
    branches = db.fetchall("SELECT branch_id,status FROM p1b_branches")
    ideas = db.fetchall("SELECT idea_id,status FROM p1b_ideas")
    value = {
        "label": label,
        "branches": {row["branch_id"]: row["status"] for row in branches},
        "ideas": {row["idea_id"]: row["status"] for row in ideas},
    }
    statepoint_id = "sp-" + _sha(_canonical({"label": label, "value": value, "at": now()}))[:20]
    db.execute("INSERT INTO p1b_statepoints(statepoint_id,branch_id,label,snapshot,created_at) VALUES(?,?,?,?,?)",
               (statepoint_id, branch_id, label, _canonical(value), now()))
    db.meta_set("p1b_statepoint", statepoint_id)
    db.conn.commit()
    db.event("p1b", "statepoint_created", statepoint_id, {"label": label, "branch": branch_id})
    return statepoint_id


def rollback(db: Database, statepoint_id: str) -> dict:
    row = db.fetchone("SELECT * FROM p1b_statepoints WHERE statepoint_id=?", (statepoint_id,))
    if row is None:
        raise FrameworkError("statepoint_missing", "Statepoint does not exist")
    snapshot_value = json.loads(row["snapshot"])
    with db.transaction() as conn:
        for branch_id, status in snapshot_value.get("branches", {}).items():
            conn.execute("UPDATE p1b_branches SET status=?, updated_at=? WHERE branch_id=?",
                         (status, now(), branch_id))
        for idea_id, status in snapshot_value.get("ideas", {}).items():
            conn.execute("UPDATE p1b_ideas SET status=? WHERE idea_id=?", (status, idea_id))
    db.meta_set("p1b_statepoint", statepoint_id)
    db.event("p1b", "statepoint_rolled_back", statepoint_id, {"label": row["label"]})
    return {"statepoint_id": statepoint_id, "label": row["label"]}


def _insert_review(db: Database, paper_id: str, idea_id: str, output: CriticOutput, reviewer: str) -> str:
    target_sha = _target_hash(db, "idea", idea_id)
    findings = [finding.model_dump(mode="json") for finding in output.findings]
    scores = {str(key): int(value) for key, value in output.scores.items()}
    review_id = "rev-" + _sha(_canonical({
        "kind": "idea", "target": idea_id, "sha": target_sha, "verdict": output.verdict,
        "findings": findings, "scores": scores, "reviewer": reviewer,
    }))[:24]
    db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
               "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (review_id, paper_id, "idea", idea_id, target_sha, output.verdict,
                _canonical(findings), reviewer, _canonical(scores), now()))
    db.execute("UPDATE p1b_ideas SET status=? WHERE idea_id=?", (output.verdict, idea_id))
    db.conn.commit()
    db.event("p1b", "idea_reviewed", idea_id, {"verdict": output.verdict, "scores": scores})
    return review_id


def _insert_edge_review(db: Database, paper_id: str, relation_id: str, output: EdgeCriticOutput) -> str:
    target_sha = _target_hash(db, "relation", relation_id)
    findings = [finding.model_dump(mode="json") for finding in output.findings]
    scores = {str(key): int(value) for key, value in output.scores.items()}
    review_id = "rev-" + _sha(_canonical({
        "kind": "relation", "target": relation_id, "sha": target_sha, "verdict": output.verdict,
        "findings": findings, "scores": scores, "reviewer": "independent-critic/v1",
    }))[:24]
    db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
               "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (review_id, paper_id, "relation", relation_id, target_sha, output.verdict,
                _canonical(findings), "independent-critic/v1", _canonical(scores), now()))
    db.conn.commit()
    db.event("p1b", "relation_reviewed", relation_id, {"verdict": output.verdict, "scores": scores})
    return review_id


GAP_SYSTEM = """You are a GapFinder for one scientific paper. You receive admitted evidence atoms/statements,
relations, and the allowed gap motifs. Return exactly one JSON object {"gaps": [...]}.
Each gap: motif (one allowed motif), claim (a missing/conflicting/boundary research opportunity, not a summary),
conditions (array), evidence_ids (at least two admitted evidence_id values), search_query (3-12 keywords for nearest-work search),
reason (why these evidence support the gap).
Return 1-2 gaps. Do not invent evidence IDs. Do not propose an experiment yet. Prefer a gap that the current
evidence can actually constrain; a simple "more data" gap is not acceptable.
"""

IDEATOR_SYSTEM = """You are an Ideator. You receive one gap, its admitted evidence, and nearest-work candidates.
Return exactly one JSON object {"ideas": [...]} with exactly two distinct ideas.
Each idea: title, operator in transfer/combine/resolve_conflict/boundary_test/measurement/substitute,
mechanism (what changes in the method), prediction (a testable directional prediction),
falsifier (an observation that would refute it), nearest_work_ids (IDs from the supplied nearest work),
evidence_ids (IDs from the supplied evidence).
The two ideas must use different operators and must not be paraphrases of each other. No fabricated citations.
"""

EDGE_CRITIC_SYSTEM = """You are an independent scientific Critic reviewing one evidence relation.
You see the atom claim/quote, statement claim/quote, relation type, and reason. You do not see author dialogue.
Return exactly one JSON object:
{"verdict":"accepted|accepted_with_limits|rejected|insufficient",
 "scores":{"support":1-5,"specificity":1-5},
 "findings":[{"code":"...","message":"..."}], "reason":"..."}
Reject or mark insufficient if the quote does not support the endpoint claim, the direction (supports/contradicts/bounds/extends)
is not justified, or the relation overreaches the supplied evidence.
"""

CRITIC_SYSTEM = """You are an independent scientific Critic. You see one idea, the gap, admitted evidence with exact quotes,
and nearest-work candidates. You do not see the author's hidden reasoning or dialogue.
Return exactly one JSON object:
{"verdict":"accepted|accepted_with_limits|rejected|insufficient",
 "scores":{"novelty":1-5,"grounding":1-5,"testability":1-5,"specificity":1-5},
 "findings":[{"code":"...","message":"..."}], "reason":"..."}
Reject or mark insufficient if the prediction is unfalsifiable, the mechanism is only a rename, or the idea is not
grounded in the supplied evidence. A high novelty score does not compensate for missing grounding.
"""


class GapFinder:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_id: str, job_id: str) -> dict:
        paper = self.db.fetchone("SELECT * FROM papers WHERE paper_id=?", (paper_id,))
        if paper is None:
            raise FrameworkError("paper_missing", "No P1a paper in this workspace")
        evidence = [dict(row) for row in self.db.fetchall(
            "SELECT evidence_id,kind,claim,payload,quote,section_id FROM evidence "
            "WHERE paper_id=? AND status='admitted' ORDER BY rowid", (paper_id,))]
        relations = [dict(row) for row in self.db.fetchall(
            "SELECT relation_id,atom_id,statement_id,relation,reason FROM relations "
            "WHERE paper_id=? AND status='admitted' ORDER BY rowid", (paper_id,))]
        if not evidence:
            raise FrameworkError("no_admitted_evidence", "P1b needs admitted P1a evidence")
        prompt = _canonical({"paper": {"title": paper["title"], "paper_id": paper_id},
                             "evidence": evidence, "relations": relations, "allowed_motifs": list(GAP_MOTIFS)})
        raw = self.client.complete_json(GAP_SYSTEM, prompt, job_id=job_id, kind="find_gaps")
        try:
            output = GapOutput.model_validate(raw)
        except Exception as error:
            raise semantic_failure(self.db, self.client, ModelOutputError("GapFinder JSON violates its contract: " + str(error)), "p1b-consumer/v1") from error
        ids = {row["evidence_id"] for row in evidence}
        require_live_contract(self.db, self.client, all(set(gap.evidence_ids) <= ids for gap in output.gaps),
                              "GapFinder references evidence outside its frozen input", "find-gaps/v1")
        stored, rejected = 0, 0
        for gap in output.gaps[:2]:
            if any(evidence_id not in ids for evidence_id in gap.evidence_ids):
                self.db.event("p1b", "gap_rejected", None, {"reason": "unknown evidence_id"})
                rejected += 1
                continue
            if len(gap.evidence_ids) < 1:
                rejected += 1
                continue
            gap_id = "gap-" + _sha(_canonical({
                "paper": paper_id, "motif": gap.motif, "claim": gap.claim,
                "evidence": list(gap.evidence_ids), "query": gap.search_query,
            }))[:24]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p1b_gaps(gap_id,paper_id,motif,claim,conditions,evidence_ids,"
                             "search_query,reason,status,nearest_work_done,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (gap_id, paper_id, gap.motif, gap.claim, _canonical(list(gap.conditions)),
                              _canonical(list(gap.evidence_ids)), gap.search_query, gap.reason, "proposed", 0, now()))
            stored += 1
            self.db.event("p1b", "gap_recorded", gap_id, {"motif": gap.motif})
        self.db.conn.commit()
        return {"gaps": stored, "rejected": rejected}


class NearestWorkFinder:
    def __init__(self, db: Database, search_client):
        self.db = db
        self.search_client = search_client

    def run(self, paper_id: str) -> dict:
        paper = self.db.fetchone("SELECT title FROM papers WHERE paper_id=?", (paper_id,))
        gaps = self.db.fetchall("SELECT * FROM p1b_gaps WHERE paper_id=? AND nearest_work_done=0 ORDER BY rowid",
                                (paper_id,))
        total = 0
        for gap in gaps:
            query = gap["search_query"] if "search_query" in gap.keys() else ""
            if not query:
                query = " ".join(re.findall(r"[A-Za-z0-9-]+", gap["claim"])[:10])
            works = self.search_client.search(query, max_results=3, exclude_title=paper["title"] if paper else None)
            if not works:
                raise FrameworkError("nearest_work_empty", "Nearest-work search returned no candidates for gap " + gap["gap_id"])
            for work in works:
                work_id = "work-" + _sha(_canonical({"source": work.source, "id": work.external_id}))[:20]
                with self.db.transaction() as conn:
                    conn.execute("INSERT OR IGNORE INTO p1b_nearest_work(work_id,gap_id,source,query,external_id,title,"
                                 "authors,year,url,abstract,relevance,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (work_id, gap["gap_id"], work.source, query, work.external_id, work.title,
                                  work.authors, work.year, work.url, work.abstract,
                                  "retrieved for gap query; semantic relevance not reviewed", now()))
                total += 1
            self.db.execute("UPDATE p1b_gaps SET nearest_work_done=1 WHERE gap_id=?", (gap["gap_id"],))
            self.db.conn.commit()
            self.db.event("p1b", "nearest_work_done", gap["gap_id"], {"query": query, "works": len(works)})
        return {"works": total, "gaps": len(gaps)}

    def run_ideas(self, paper_id: str) -> dict:
        paper = self.db.fetchone("SELECT title FROM papers WHERE paper_id=?", (paper_id,))
        ideas = self.db.fetchall(
            "SELECT i.* FROM p1b_ideas i JOIN p1b_gaps g ON g.gap_id=i.gap_id "
            "WHERE g.paper_id=? AND i.nearest_work_done=0 ORDER BY i.rowid", (paper_id,))
        total = 0
        for idea in ideas:
            inherited = self.db.fetchall(
                "SELECT * FROM p1b_nearest_work WHERE gap_id=? AND idea_id IS NULL ORDER BY rowid LIMIT 2",
                (idea["gap_id"],))
            if inherited:
                query = inherited[0]["query"]
                for source in inherited:
                    work_id = "work-" + _sha(_canonical({"source": source["source"], "id": source["external_id"],
                                                         "idea": idea["idea_id"]}))[:20]
                    with self.db.transaction() as conn:
                        conn.execute("INSERT OR IGNORE INTO p1b_nearest_work(work_id,gap_id,idea_id,source,query,"
                                     "external_id,title,authors,year,url,abstract,relevance,created_at) "
                                     "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                     (work_id, idea["gap_id"], idea["idea_id"], source["source"], query,
                                      source["external_id"], source["title"], source["authors"], source["year"],
                                      source["url"], source["abstract"],
                                      "inherited from gap retrieval; no separate idea query", now()))
                    total += 1
                self.db.execute("UPDATE p1b_ideas SET nearest_work_done=1 WHERE idea_id=?", (idea["idea_id"],))
                self.db.conn.commit()
                self.db.event("p1b", "idea_nearest_work_done", idea["idea_id"],
                              {"query": query, "works": len(inherited), "inherited": True})
                continue
            query = f"{idea['title']} {idea['operator']}"
            works = self.search_client.search(query, max_results=2,
                exclude_title=paper["title"] if paper else None)
            if not works:
                raise FrameworkError("nearest_work_empty", "Nearest-work search returned no candidates for idea " + idea["idea_id"])
            for work in works:
                work_id = "work-" + _sha(_canonical({"source": work.source, "id": work.external_id,
                                                     "idea": idea["idea_id"]}))[:20]
                with self.db.transaction() as conn:
                    conn.execute("INSERT OR IGNORE INTO p1b_nearest_work(work_id,gap_id,idea_id,source,query,external_id,"
                                 "title,authors,year,url,abstract,relevance,created_at) "
                                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (work_id, idea["gap_id"], idea["idea_id"], work.source, query, work.external_id,
                                  work.title, work.authors, work.year, work.url, work.abstract,
                                  "retrieved for idea query; semantic relevance not reviewed", now()))
                total += 1
            self.db.execute("UPDATE p1b_ideas SET nearest_work_done=1 WHERE idea_id=?", (idea["idea_id"],))
            self.db.conn.commit()
            self.db.event("p1b", "idea_nearest_work_done", idea["idea_id"], {"query": query, "works": len(works)})
        return {"works": total, "ideas": len(ideas)}


class Ideator:
    def __init__(self, db: Database, client, *, branch_budget_microusd: int = 300_000):
        self.db = db
        self.client = client
        self.branch_budget_microusd = int(branch_budget_microusd)

    def run(self, paper_id: str, job_id: str) -> dict:
        gap = self.db.fetchone(
            "SELECT g.* FROM p1b_gaps g WHERE g.paper_id=? AND g.nearest_work_done=1 "
            "AND NOT EXISTS (SELECT 1 FROM p1b_ideas i WHERE i.gap_id=g.gap_id) ORDER BY g.rowid LIMIT 1",
            (paper_id,))
        if gap is None:
            return {"ideas": 0, "reason": "no gap ready for ideation"}
        evidence_ids = json.loads(gap["evidence_ids"])
        evidence = [dict(row) for row in self.db.fetchall(
            "SELECT evidence_id,kind,claim,payload,quote FROM evidence WHERE paper_id=? AND evidence_id IN (%s)"
            % ",".join("?" for _ in evidence_ids), (paper_id, *evidence_ids))]
        works = [dict(row) for row in self.db.fetchall(
            "SELECT work_id,title,authors,year,url,abstract FROM p1b_nearest_work WHERE gap_id=? ORDER BY rowid",
            (gap["gap_id"],))]
        prompt = _canonical({"paper_id": paper_id, "gap": dict(gap), "evidence": evidence, "nearest_work": works})
        raw = self.client.complete_json(IDEATOR_SYSTEM, prompt, job_id=job_id, kind="ideate")
        try:
            output = IdeatorOutput.model_validate(raw)
        except Exception as error:
            raise semantic_failure(self.db, self.client, ModelOutputError("Ideator JSON violates its contract: " + str(error)), "p1b-consumer/v1") from error
        ideas = list(output.ideas[:2])
        if len(ideas) < 2:
            raise FrameworkError("insufficient_ideas", "Ideator returned fewer than two ideas")
        valid_evidence = {row["evidence_id"] for row in evidence}
        valid_works = {row["work_id"] for row in works}
        require_live_contract(self.db, self.client,
            all(set(idea.evidence_ids) <= valid_evidence and set(idea.nearest_work_ids) <= valid_works for idea in ideas),
            "Ideator references evidence or nearest work outside its frozen input", "ideate/v1")
        stored = 0
        for idea in ideas:
            evidence_links = [value for value in idea.evidence_ids if value in valid_evidence] or evidence_ids
            work_links = [value for value in idea.nearest_work_ids if value in valid_works]
            idea_id = "idea-" + _sha(_canonical({
                "gap": gap["gap_id"], "title": idea.title, "operator": idea.operator,
                "mechanism": idea.mechanism, "prediction": idea.prediction,
            }))[:24]
            branch_id = "br-" + _sha(idea_id)[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p1b_ideas(idea_id,gap_id,branch_id,operator,title,mechanism,"
                             "prediction,falsifier,nearest_work_ids,evidence_ids,status,created_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (idea_id, gap["gap_id"], branch_id, idea.operator, idea.title, idea.mechanism,
                              idea.prediction, idea.falsifier, _canonical(work_links), _canonical(evidence_links),
                              "draft", now()))
                conn.execute("INSERT OR IGNORE INTO p1b_branches(branch_id,parent_id,idea_id,status,score,"
                             "budget_microusd,spent_microusd,reason,created_at,updated_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (branch_id, None, idea_id, "active", None, self.branch_budget_microusd, 0,
                              "spawned by Ideator", now(), now()))
            snapshot(self.db, "before_critic", branch_id)
            stored += 1
            self.db.event("p1b", "idea_recorded", idea_id, {"branch": branch_id, "operator": idea.operator})
        return {"ideas": stored, "gap_id": gap["gap_id"]}


class Critic:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client
        self.reviewer = "independent-critic/v1"

    def _call(self, system, prompt, parent_job_id, kind, target_id):
        from contextlib import nullcontext
        from ..execution.context import current_context, job_scope
        from ..policy.entrypoints import start_job
        active = current_context(self.db.conn) or {}
        with nullcontext() if active.get("parent_job_id") == parent_job_id else job_scope(self.db, parent_job_id):
            child = start_job(self.db, kind=kind, phase="p1b", paper_id="p1b",
                              payload={"target_id": target_id, "system": system, "user": prompt},
                              reuse_terminal=True)
            return child, self.client.complete_json(system, prompt, job_id=child, kind=kind)

    def run(self, paper_id: str, job_id: str) -> dict:
        ideas = self.db.fetchall(
            "SELECT i.* FROM p1b_ideas i JOIN p1b_gaps g ON g.gap_id=i.gap_id WHERE g.paper_id=? "
            "AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.target_kind='idea' AND r.target_id=i.idea_id) "
            "ORDER BY i.rowid", (paper_id,))
        count = 0
        for idea in ideas:
            gap = self.db.fetchone("SELECT * FROM p1b_gaps WHERE gap_id=?", (idea["gap_id"],))
            evidence_ids = json.loads(idea["evidence_ids"])
            evidence = [dict(row) for row in self.db.fetchall(
                "SELECT evidence_id,kind,claim,payload,quote FROM evidence WHERE paper_id=? AND evidence_id IN (%s)"
                % ",".join("?" for _ in evidence_ids), (paper_id, *evidence_ids))]
            works = [dict(row) for row in self.db.fetchall(
                "SELECT work_id,title,authors,year,url,abstract FROM p1b_nearest_work "
                "WHERE gap_id=? OR idea_id=? ORDER BY rowid", (gap["gap_id"], idea["idea_id"]))]
            prompt = _canonical({"paper_id": paper_id, "gap": dict(gap), "idea": dict(idea),
                                 "evidence": evidence, "nearest_work": works})
            child, raw = self._call(CRITIC_SYSTEM, prompt, job_id, "critic", idea["idea_id"])
            try:
                output = CriticOutput.model_validate(raw)
            except Exception as error:
                raise semantic_failure(self.db, self.client, ModelOutputError("Critic JSON violates its contract: " + str(error)), "p1b-consumer/v1") from error
            from ..execution.context import require_job
            from ..policy.entrypoints import finish_job
            require_job(self.db.conn, child, publish=True)
            _insert_review(self.db, paper_id, idea["idea_id"], output, self.reviewer)
            finish_job(self.db, child, result={"target_id": idea["idea_id"], "verdict": output.verdict})
            call_id = getattr(self.client, "last_call_id", None)
            if call_id:
                call = self.db.fetchone("SELECT cost_microusd FROM calls WHERE call_id=?", (call_id,))
                if call:
                    self.db.execute("UPDATE p1b_branches SET spent_microusd=spent_microusd+?, updated_at=? "
                                    "WHERE idea_id=?", (int(call["cost_microusd"] or 0), now(), idea["idea_id"]))
                    self.db.conn.commit()
            count += 1
        return {"reviews": count}

    def run_edges(self, paper_id: str, job_id: str) -> dict:
        relations = self.db.fetchall(
            "SELECT r.*, a.claim atom_claim, a.quote atom_quote, s.claim statement_claim, s.quote statement_quote "
            "FROM relations r JOIN evidence a ON a.evidence_id=r.atom_id "
            "JOIN evidence s ON s.evidence_id=r.statement_id "
            "WHERE r.paper_id=? AND r.status='admitted' "
            "AND NOT EXISTS (SELECT 1 FROM reviews x WHERE x.target_kind='relation' "
            "AND x.target_id=r.relation_id AND x.reviewer='independent-critic/v1') ORDER BY r.rowid",
            (paper_id,))
        count = 0
        for relation in relations:
            prompt = _canonical({"paper_id": paper_id, "relation": dict(relation)})
            child, raw = self._call(EDGE_CRITIC_SYSTEM, prompt, job_id, "edge_critic", relation["relation_id"])
            try:
                output = EdgeCriticOutput.model_validate(raw)
            except Exception as error:
                raise semantic_failure(self.db, self.client, ModelOutputError("Edge Critic JSON violates its contract: " + str(error)), "p1b-consumer/v1") from error
            from ..execution.context import require_job
            from ..policy.entrypoints import finish_job
            require_job(self.db.conn, child, publish=True)
            _insert_edge_review(self.db, paper_id, relation["relation_id"], output)
            finish_job(self.db, child, result={"target_id": relation["relation_id"], "verdict": output.verdict})
            count += 1
        return {"edge_reviews": count}

    def run_cross_edges(self, evidence_target: dict, edge_ids: list[str], job_id: str) -> dict:
        """Review only the system-built target/edge/source scope using the existing Critic."""
        from ..domain.review_packet import ReviewPacket, ReviewQuestion
        from ..policy.atom_evidence import validate_target
        from ..execution.context import require_job
        from ..policy.entrypoints import finish_job
        from .db import ensure_schema
        ensure_schema(self.db)
        target = validate_target(self.db.conn, evidence_target)
        results = []
        for identity in dict.fromkeys(edge_ids):
            edge = self.db.fetchone("SELECT edge_id,src_evidence,dst_evidence,relation,reason,conditions "
                                   "FROM p2_cross_edges WHERE edge_id=?", (identity,))
            if edge is None or edge["dst_evidence"] != target["atom_id"]:
                raise FrameworkError("evidence_target_invalid", "The Critic can only review edges bound to the target atom")
            binding = (self.db.fetchone("SELECT target_json,assessment_json FROM p2_target_edge_bindings WHERE edge_id=?", (identity,))
                       if self.db.fetchone("SELECT 1 FROM sqlite_master WHERE name='p2_target_edge_bindings'") else None)
            if binding is None or json.loads(binding["target_json"]) != target:
                raise FrameworkError("evidence_target_invalid", "A cross-edge review requires its original immutable target binding")
            endpoints = []
            for evidence_id in (edge["src_evidence"], edge["dst_evidence"]):
                row = self.db.fetchone("SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.payload,e.quote,"
                    "e.quote_start,e.quote_end,p.raw_sha256,s.text_sha256,s.title section_title "
                    "FROM evidence e JOIN papers p ON p.paper_id=e.paper_id JOIN sections s ON s.section_id=e.section_id "
                    "WHERE e.evidence_id=? AND e.status='admitted'", (evidence_id,))
                if row is None:
                    raise FrameworkError("evidence_target_invalid", "Review requires both source-bound endpoints")
                endpoint = dict(row)
                endpoint["payload"] = json.loads(endpoint["payload"])
                endpoints.append(endpoint)
            projected_target = {key: target[key] for key in ("need_id", "atom_id", "atom_sha256", "proposition",
                "mechanism", "conditions", "measurement", "requested_need", "search_scope", "limits")}
            artifact = {"evidence_target": projected_target,
                        "relation": {**dict(edge), "conditions": json.loads(edge["conditions"])},
                        "assessment": json.loads(binding["assessment_json"]), "endpoints": endpoints}
            target_sha = _sha(_canonical(artifact))
            scope_id = "atom:" + target["atom_id"]
            packet = ReviewPacket(packet_id="packet-" + target_sha[:20], target_kind="cross_relation", topic="",
                scope_statement="Review only this atomic proposition, the proposed relation and these source endpoints. Do not infer Topic requirements.",
                primary_questions=(ReviewQuestion(rq_id=scope_id, question=target["proposition"]),),
                supporting_questions=(), artifact=artifact, allowed_rq_ids=(scope_id,),
                rubric=({"rule": "Only proposition/conditions/measurement relevance counts; Topic overlap is insufficient. "
                          "requested_need does not constrain actual_relation. Shared experiments or data do not prove independent replication."},))
            prior = self.db.fetchone("SELECT review_id,verdict FROM reviews WHERE target_kind='cross_relation' "
                "AND target_id=? AND target_sha256=? AND reviewer=? ORDER BY rowid DESC LIMIT 1",
                (identity, target_sha, self.reviewer))
            if prior:
                results.append({"edge_id": identity, **dict(prior), "packet_id": packet.packet_id, "reused": True})
                continue
            prompt = _canonical(packet.model_dump(mode="json"))
            child, raw = self._call(EDGE_CRITIC_SYSTEM, prompt, job_id, "edge_critic", identity)
            try:
                output = EdgeCriticOutput.model_validate(raw)
            except Exception as error:
                raise semantic_failure(self.db, self.client, ModelOutputError("Cross-edge Critic output violates its contract: " + str(error)), "p1b-consumer/v1") from error
            require_job(self.db.conn, child, publish=True)
            findings = [finding.model_dump(mode="json") for finding in output.findings]
            findings.append({"code": "review_packet", "message": packet.packet_id})
            review_id = "rev-" + _sha(_canonical({"kind": "cross_relation", "target": identity, "sha": target_sha,
                "verdict": output.verdict, "findings": findings, "scores": output.scores, "reviewer": self.reviewer}))[:24]
            self.db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
                "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (review_id, endpoints[1]["paper_id"], "cross_relation", identity, target_sha, output.verdict,
                 _canonical(findings), self.reviewer, _canonical(output.scores), now()))
            self.db.execute("UPDATE p2_cross_edges SET status=? WHERE edge_id=?",
                ("admitted" if output.verdict in {"accepted", "accepted_with_limits"} else "rejected", identity))
            self.db.conn.commit()
            receipt = {"edge_id": identity, "review_id": review_id, "verdict": output.verdict,
                       "packet_id": packet.packet_id, "job_id": child, "call_id": getattr(self.client, "last_call_id", None)}
            finish_job(self.db, child, result=receipt)
            self.db.event("p1b", "cross_relation_reviewed", identity, receipt)
            results.append(receipt)
        return {"edge_reviews": len(results), "reviews": results, "evidence_target": target}


def _branch_rows(db: Database) -> list[dict]:
    rows = db.fetchall(
        "SELECT b.*, i.title,i.operator,i.mechanism,i.prediction,i.falsifier,i.nearest_work_ids,i.evidence_ids "
        "FROM p1b_branches b JOIN p1b_ideas i ON i.idea_id=b.idea_id ORDER BY b.rowid")
    result = []
    for row in rows:
        review = db.fetchone(
            "SELECT verdict,scores,findings,reviewer FROM reviews WHERE target_kind='idea' AND target_id=? "
            "ORDER BY rowid DESC LIMIT 1", (row["idea_id"],))
        result.append({"branch": dict(row), "review": dict(review) if review else None})
    return result


def _score(review: dict | None) -> dict:
    weights = {"novelty": 0.30, "grounding": 0.30, "testability": 0.25, "specificity": 0.15}
    if not review:
        return {"weighted": 0.0, "scores": {}}
    scores = json.loads(review.get("scores") or "{}")
    normalized = {key: max(0, min(5, int(scores.get(key, 0)))) for key in weights}
    weighted = sum(normalized[key] * weight for key, weight in weights.items())
    return {"weighted": round(weighted, 3), "scores": normalized}


class Comparator:
    def __init__(self, db: Database):
        self.db = db

    def run(self, paper_id: str) -> dict:
        rows = [item for item in _branch_rows(self.db) if item["branch"]["status"] == "active"]
        if len(rows) < 2:
            raise FrameworkError("insufficient_branches", "P1b compare needs two active idea branches")
        scored = []
        for item in rows:
            value = _score(item["review"])
            scored.append({"branch_id": item["branch"]["branch_id"], "idea_id": item["branch"]["idea_id"],
                           "title": item["branch"]["title"], "weighted": value["weighted"],
                           "scores": value["scores"], "review": item["review"]["verdict"] if item["review"] else None})
        eligible = [item for item in scored if item["review"] in {"accepted", "accepted_with_limits"}]
        if not eligible:
            raise FrameworkError("no_accepted_idea", "Neither idea branch has an accepted Critic review")
        eligible.sort(key=lambda item: (item["weighted"], item["scores"].get("testability", 0),
                                        item["scores"].get("novelty", 0)), reverse=True)
        winner = eligible[0]
        remaining = [item for item in scored if item["branch_id"] != winner["branch_id"]]
        remaining.sort(key=lambda item: (item["weighted"], item["scores"].get("testability", 0),
                                         item["scores"].get("novelty", 0)), reverse=True)
        loser = remaining[0]
        snapshot(self.db, "before_compare")
        comparison_id = "cmp-" + _sha(_canonical({"paper": paper_id, "winner": winner, "loser": loser}))[:20]
        self.db.execute("INSERT OR IGNORE INTO p1b_comparisons(comparison_id,winner_branch_id,loser_branch_id,"
                        "scores,reason,created_at) VALUES(?,?,?,?,?,?)",
                        (comparison_id, winner["branch_id"], loser["branch_id"], _canonical(scored),
                         "weighted critic score; testability then novelty tie-break", now()))
        for item in scored:
            self.db.execute("UPDATE p1b_branches SET score=?, updated_at=? WHERE branch_id=?",
                            (item["weighted"], now(), item["branch_id"]))
        self.db.conn.commit()
        self.db.event("p1b", "branches_compared", comparison_id,
                      {"winner": winner["branch_id"], "loser": loser["branch_id"]})
        return {"comparison_id": comparison_id, "winner": winner, "loser": loser, "scores": scored}


def promote_prune(db: Database, paper_id: str) -> dict:
    comparison = db.fetchone("SELECT * FROM p1b_comparisons ORDER BY rowid DESC LIMIT 1")
    if comparison is None:
        raise FrameworkError("comparison_missing", "No P1b comparison to promote")
    winner = db.fetchone("SELECT * FROM p1b_branches WHERE branch_id=?", (comparison["winner_branch_id"],))
    loser = db.fetchone("SELECT * FROM p1b_branches WHERE branch_id=?", (comparison["loser_branch_id"],))
    if winner is None or loser is None:
        raise FrameworkError("branch_missing", "Comparison references a missing branch")
    before = snapshot(db, "before_promote", winner["branch_id"])
    with db.transaction() as conn:
        conn.execute("UPDATE p1b_branches SET status='promoted', reason=?, updated_at=? WHERE branch_id=?",
                     ("highest weighted critic score", now(), winner["branch_id"]))
        conn.execute("UPDATE p1b_branches SET status='pruned', reason=?, updated_at=? WHERE branch_id=?",
                     ("lower weighted critic score; preserved for audit", now(), loser["branch_id"]))
        conn.execute("UPDATE p1b_ideas SET status='promoted' WHERE idea_id=?", (winner["idea_id"],))
        conn.execute("UPDATE p1b_ideas SET status='pruned' WHERE idea_id=?", (loser["idea_id"],))
    after = snapshot(db, "promoted", winner["branch_id"])
    db.meta_set("p1b_promoted_branch", winner["branch_id"])
    db.event("p1b", "branch_promoted", winner["branch_id"], {"pruned": loser["branch_id"]})
    return {"winner": winner["branch_id"], "loser": loser["branch_id"],
            "before_statepoint": before, "after_statepoint": after}


def write_decision_brief(db: Database, workspace: Path, paper_id: str) -> dict:
    paper = db.fetchone("SELECT * FROM papers WHERE paper_id=?", (paper_id,))
    if paper is None:
        raise FrameworkError("paper_missing", "No paper for Decision Brief")
    evidence = db.fetchall("SELECT * FROM evidence WHERE paper_id=? AND status='admitted' ORDER BY rowid", (paper_id,))
    gaps = db.fetchall("SELECT * FROM p1b_gaps WHERE paper_id=? ORDER BY rowid", (paper_id,))
    works = db.fetchall("SELECT * FROM p1b_nearest_work ORDER BY rowid")
    ideas = db.fetchall("SELECT * FROM p1b_ideas ORDER BY rowid")
    branches = db.fetchall("SELECT b.*, i.operator,i.title,i.prediction,i.falsifier "
                           "FROM p1b_branches b JOIN p1b_ideas i ON i.idea_id=b.idea_id ORDER BY b.rowid")
    reviews = db.fetchall("SELECT * FROM reviews WHERE target_kind='idea' ORDER BY rowid")
    edge_reviews = db.fetchall("SELECT * FROM reviews WHERE target_kind='relation' "
                               "AND reviewer='independent-critic/v1' ORDER BY rowid")
    comparison = db.fetchone("SELECT * FROM p1b_comparisons ORDER BY rowid DESC LIMIT 1")
    promoted = db.fetchone("SELECT * FROM p1b_branches WHERE status='promoted' ORDER BY rowid DESC LIMIT 1")
    pruned = db.fetchall("SELECT * FROM p1b_branches WHERE status='pruned' ORDER BY rowid")
    statepoint = db.meta_get("p1b_statepoint")
    lines = [
        f"# Decision Brief: {paper['title']}",
        "",
        f"- paper_id: `{paper_id}`",
        f"- promoted branch: `{promoted['branch_id'] if promoted else 'none'}`",
        f"- statepoint: `{statepoint or 'none'}`",
        f"- source-fidelity evidence: {len(evidence)} admitted",
        f"- gaps: {len(gaps)}; ideas: {len(ideas)}; branches: {len(branches)}",
        "",
        "> Boundary: P1a source-fidelity review checks exact quotes and endpoints; P1b Critic reviews idea",
        "> grounding/testability but is not a substitute for experiments or peer review. This is a decision aid.",
        "",
        "## Evidence base",
        "",
        "| kind | claim | quote | conditions | limitations |",
        "|---|---|---|---|---|",
    ]
    for row in evidence:
        payload = json.loads(row["payload"])
        lines.append(f"| {row['kind']} | {_cell(row['claim'])} | {_cell(row['quote'])} | "
                     f"{_cell('; '.join(payload.get('conditions', ())))} | "
                     f"{_cell('; '.join(payload.get('limitations', ())))} |")
    lines += ["", "## Gaps", "", "| motif | claim | evidence | conditions |", "|---|---|---|---|"]
    for row in gaps:
        lines.append(f"| {row['motif']} | {_cell(row['claim'])} | {_cell(row['evidence_ids'])} | "
                     f"{_cell(row['conditions'])} |")
    lines += ["", "## Nearest work", "", "| gap | idea | title | authors | year | url | query |",
              "|---|---|---|---|---|---|---|"]
    for row in works:
        lines.append(f"| {row['gap_id']} | {row['idea_id'] or '-'} | {_cell(row['title'])} | "
                     f"{_cell(row['authors'])} | {row['year']} | {_cell(row['url'])} | {_cell(row['query'])} |")
    lines += ["", "## Idea branches", "",
              "| branch | operator | title | prediction | falsifier | status | score | budget | spent |",
              "|---|---|---|---|---|---|---|---|---|"]
    for row in branches:
        lines.append(f"| `{row['branch_id']}` | {_cell(row['operator'])} | {_cell(row['title'])} | "
                     f"{_cell(row['prediction'])} | {_cell(row['falsifier'])} | {row['status']} | {row['score']} | "
                     f"{row['budget_microusd']} | {row['spent_microusd']} |")
    lines += ["", "## Critic reviews", "", "| idea | verdict | scores | findings |", "|---|---|---|---|"]
    for row in reviews:
        findings = json.loads(row["findings"])
        lines.append(f"| {row['target_id']} | {row['verdict']} | {_cell(row['scores'] or '{}')} | "
                     f"{_cell('; '.join(item.get('code','') + ': ' + item.get('message','') for item in findings))} |")
    if edge_reviews:
        lines += ["", "## Edge Critic reviews", "", "| relation | verdict | scores | findings |", "|---|---|---|---|"]
        for row in edge_reviews:
            findings = json.loads(row["findings"])
            lines.append(f"| {row['target_id']} | {row['verdict']} | {_cell(row['scores'] or '{}')} | "
                         f"{_cell('; '.join(item.get('code','') + ': ' + item.get('message','') for item in findings))} |")
    if comparison:
        lines += ["", "## Comparison", "",
                  f"- winner: `{comparison['winner_branch_id']}`",
                  f"- pruned: `{comparison['loser_branch_id']}`",
                  f"- score basis: {comparison['reason']}"]
        for item in json.loads(comparison["scores"]):
            lines.append(f"- `{item['branch_id']}`: weighted={item['weighted']} scores={item['scores']} review={item['review']}")
    if promoted:
        lines += ["", "## Decision", "",
                  f"Promote `{promoted['branch_id']}` for the next phase. Pruned branches remain in the database:",
                  ", ".join(f"`{row['branch_id']}`" for row in pruned) or "none", "",
                  "## Next validation", "",
                  "- Test the promoted prediction against a held-out condition/scene named in its prediction/falsifier.",
                  "- Do not treat this brief as experimental evidence; P2 adds multi-paper evidence and Method/Plan."]
    ideated_gaps = {row["gap_id"] for row in ideas}
    gaps_without_ideas = [row["gap_id"] for row in gaps if row["gap_id"] not in ideated_gaps]
    lines += ["", "## Limitations", "",
              "- Single paper; coverage limited to three selected sections.",
              "- Only the first grounded gap was ideated; remaining gaps are preserved but have no branch yet.",
              "- Nearest work is a query-based arXiv table and was not semantically reviewed.",
              "- Critic independence is institutional/prompt-level; it is not peer review.",
              "- No experiment was run; all predictions are prospective."]
    if gaps_without_ideas:
        lines.append("- Gaps without an idea branch: " + ", ".join(f"`{gap}`" for gap in gaps_without_ideas))
    content = "\n".join(lines) + "\n"
    json_value = {
        "paper_id": paper_id, "title": paper["title"], "evidence": len(evidence), "gaps": len(gaps),
        "nearest_work": len(works), "idea_works": sum(1 for row in works if row["idea_id"]),
        "edge_reviews": len(edge_reviews), "ideas": len(ideas), "branches": len(branches),
        "promoted": promoted["branch_id"] if promoted else None,
        "pruned": [row["branch_id"] for row in pruned],
        "comparison": comparison["comparison_id"] if comparison else None, "statepoint": statepoint,
        "gaps_without_ideas": gaps_without_ideas,
        "reviewer": "independent-critic/v1", "scientific_validation": False,
    }
    brief_id = "brief-" + _sha(_canonical(json_value))[:24]
    (Path(workspace) / "decision_brief.md").write_text(content, encoding="utf-8")
    (Path(workspace) / "decision_brief.json").write_text(
        json.dumps(json_value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    db.execute("INSERT INTO p1b_briefs(brief_id,promoted_branch_id,content_md,content_json,created_at) "
               "VALUES(?,?,?,?,?) ON CONFLICT(brief_id) DO UPDATE SET content_md=excluded.content_md, "
               "content_json=excluded.content_json, promoted_branch_id=excluded.promoted_branch_id",
               (brief_id, promoted["branch_id"] if promoted else "none", content,
                json.dumps(json_value, ensure_ascii=False, sort_keys=True), now()))
    db.meta_set("p1b_brief", brief_id)
    db.event("p1b", "decision_brief_written", brief_id, json_value)
    return {"brief_id": brief_id, **json_value, "path": str(Path(workspace) / "decision_brief.md")}
