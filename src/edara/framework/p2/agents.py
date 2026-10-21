"""P2 agents: multi-paper canonical graph, gaps, ideas, methods and Decision Brief.

P1 evidence/reviews are reused as source truth. P2 adds cross-paper structure;
it never rewrites P1 rows or pruned/merged artifacts.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.client import ModelOutputError
from ..p1a.db import Database, now
from ..p1b.models import CriticOutput
from ..provider_compat import normalise_canonical, normalise_cross
from ..topic.contract import active as active_contract, valid_rq_ids
from .evidence import inherit as inherit_evidence
from .models import (CanonicalOutput, CrossOutput, GAP_MOTIFS, MethodCriticOutput, MethodOutput,
                     ExperimentCard, P2GapOutput, P2IdeaDraft, P2IdeaOutput)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "/")


def _target_hash(db: Database, target_id: str) -> str:
    row = db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (target_id,))
    return _sha(_canonical(dict(row) if row else {"missing": target_id}))


def snapshot(db: Database, label: str) -> str:
    branches = db.fetchall("SELECT branch_id,status FROM p2_branches")
    ideas = db.fetchall("SELECT idea_id,status FROM p2_ideas")
    methods = db.fetchall("SELECT method_id,status FROM p2_methods")
    value = {"label": label, "branches": {r["branch_id"]: r["status"] for r in branches},
             "ideas": {r["idea_id"]: r["status"] for r in ideas},
             "methods": {r["method_id"]: r["status"] for r in methods}}
    statepoint_id = "sp-" + _sha(_canonical({"value": value, "at": now()}))[:20]
    db.execute("INSERT INTO p2_statepoints(statepoint_id,label,snapshot,created_at) VALUES(?,?,?,?)",
               (statepoint_id, label, _canonical(value), now()))
    db.meta_set("p2_statepoint", statepoint_id)
    db.conn.commit()
    db.event("p2", "statepoint_created", statepoint_id, {"label": label})
    return statepoint_id


def rollback(db: Database, statepoint_id: str) -> dict:
    row = db.fetchone("SELECT * FROM p2_statepoints WHERE statepoint_id=?", (statepoint_id,))
    if row is None:
        raise FrameworkError("statepoint_missing", "P2 statepoint does not exist")
    value = json.loads(row["snapshot"])
    with db.transaction() as conn:
        for branch_id, status in value.get("branches", {}).items():
            conn.execute("UPDATE p2_branches SET status=?, updated_at=? WHERE branch_id=?", (status, now(), branch_id))
        for idea_id, status in value.get("ideas", {}).items():
            conn.execute("UPDATE p2_ideas SET status=? WHERE idea_id=?", (status, idea_id))
        for method_id, status in value.get("methods", {}).items():
            conn.execute("UPDATE p2_methods SET status=? WHERE method_id=?", (status, method_id))
    db.meta_set("p2_statepoint", statepoint_id)
    db.event("p2", "statepoint_rolled_back", statepoint_id, {"label": row["label"]})
    return {"statepoint_id": statepoint_id, "label": row["label"]}


def mark_stale(db: Database, branch_id: str, reason: str) -> dict:
    branch = db.fetchone("SELECT * FROM p2_branches WHERE branch_id=?", (branch_id,))
    if branch is None:
        raise FrameworkError("branch_missing", "Branch does not exist")
    before = snapshot(db, "before_stale")
    db.execute("UPDATE p2_branches SET status='stale', reason=?, updated_at=? WHERE branch_id=?",
               (reason, now(), branch_id))
    db.conn.commit()
    db.event("p2", "branch_marked_stale", branch_id, {"reason": reason, "statepoint": before})
    return {"branch_id": branch_id, "status": "stale", "reason": reason, "before_statepoint": before}


def _evidence(db: Database, paper_ids: list[str], limit: int = 30) -> list[dict]:
    marks = ",".join("?" for _ in paper_ids)
    return [dict(row) for row in db.fetchall(
        f"SELECT evidence_id,paper_id,kind,claim,payload,quote FROM evidence "
        f"WHERE status='admitted' AND paper_id IN ({marks}) ORDER BY rowid LIMIT {limit}", tuple(paper_ids))]


CANONICAL_SYSTEM = """You are a cross-paper evidence canonicalizer. You receive admitted evidence from several papers.
Return exactly one JSON object {"mechanisms":[...],"conditions":[...]}.
Mechanism: canonical (short stable name), aliases (array), evidence_ids (array of supplied IDs).
Condition: key (short stable key), normalized (one sentence), evidence_ids (array).
Merge only genuinely equivalent mechanisms/conditions; keep different conditions separate. Never invent evidence IDs.
At most 8 mechanisms and 8 conditions.
"""

CROSS_SYSTEM = """You are a cross-paper evidence linker. You receive canonical mechanisms/conditions and admitted evidence.
Return exactly one JSON object {"edges":[...]}. Each edge: src_evidence, dst_evidence, relation in
supports/contradicts/bounds/extends/alternative_to, reason, conditions.
The two evidence IDs must be from different papers. Do not invent IDs. At most 8 edges.
Only claim contradiction when the conditions are comparable; otherwise use bounds.
"""

GAP_SYSTEM = """You are a multi-paper GapFinder. You receive cross-paper mechanisms, conditions, edges and evidence.
Return exactly one JSON object {"gaps":[...]}. Each gap: motif, claim, evidence_ids (at least two, from at least two papers),
mechanism_ids, conditions, reason. Return 2-3 gaps. A gap must identify a missing bridge, conflict, boundary or
measurement problem across papers, not a generic "more work" request. Do not invent IDs.
If topic_contract is supplied, each gap must include rq_ids from that contract that the gap can answer.
"""

IDEA_SYSTEM = """You are a multi-paper Ideator. You receive gaps, cross-paper mechanisms/conditions and evidence.
Return exactly one JSON object {"ideas":[...]} with 3 distinct ideas. Each idea: title, gap_id (one supplied gap),
operator in transfer/combine/resolve_conflict/boundary_test/measurement/substitute, mechanism, prediction, falsifier,
evidence_ids, mechanism_ids. Use different operators; no fabricated citations. Predictions must be testable and
falsifiers concrete. If topic_contract is supplied, every idea must include at least one rq_ids value from it.
"""

METHOD_SYSTEM = """You are a Method/ValidationPlan designer. You receive one selected idea, its gap, and cross-paper evidence.
Return exactly one JSON object {"methods":[...]} with one method. Each method: title, steps (array), validation (array),
risks (array), required_evidence (array of evidence IDs). Steps must be executable; validation must name a comparison,
metric and falsifier. Do not invent evidence IDs; do not claim the experiment was run.
"""

P2_CRITIC_SYSTEM = """You are an independent multi-paper Critic. You see one idea, its gap, cross-paper evidence and canonical mechanisms.
Return exactly one JSON object:
{"verdict":"accepted|accepted_with_limits|rejected|insufficient",
 "scores":{"novelty":1-5,"grounding":1-5,"testability":1-5,"specificity":1-5},
 "findings":[{"code":"...","message":"..."}], "reason":"..."}
Reject or mark insufficient if the idea is not grounded across the supplied papers, the prediction is unfalsifiable,
or the cross-paper bridge is only a renamed mechanism.
"""


class Canonicalizer:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        evidence = _evidence(self.db, paper_ids)
        if len(evidence) < 2:
            raise FrameworkError("insufficient_evidence", "P2 needs at least two admitted evidence items")
        prompt = _canonical({"papers": paper_ids, "evidence": evidence})
        raw = self.client.complete_json(CANONICAL_SYSTEM, prompt, job_id=job_id, kind="canonicalize")
        try:
            output = CanonicalOutput.model_validate(normalise_canonical(raw))
        except Exception as error:
            raise ModelOutputError("Canonicalizer JSON violates its contract: " + str(error)) from error
        ids = {row["evidence_id"] for row in evidence}
        mechanisms = conditions = 0
        for item in output.mechanisms[:8]:
            links = [eid for eid in item.evidence_ids if eid in ids]
            if not links:
                continue
            mechanism_id = "mech-" + _sha(item.canonical.casefold().strip())[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p2_mechanisms(mechanism_id,canonical,aliases,created_at) "
                             "VALUES(?,?,?,?)", (mechanism_id, item.canonical, _canonical(list(item.aliases)), now()))
                for evidence_id in links:
                    paper_id = next(row["paper_id"] for row in evidence if row["evidence_id"] == evidence_id)
                    link_id = "ml-" + _sha(mechanism_id + evidence_id)[:20]
                    conn.execute("INSERT OR IGNORE INTO p2_mechanism_links(link_id,mechanism_id,evidence_id,paper_id,created_at) "
                                 "VALUES(?,?,?,?,?)", (link_id, mechanism_id, evidence_id, paper_id, now()))
            mechanisms += 1
        for item in output.conditions[:8]:
            links = [eid for eid in item.evidence_ids if eid in ids]
            if not links:
                continue
            condition_id = "cond-" + _sha(item.key.casefold().strip())[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p2_conditions(condition_id,condition_key,normalized,created_at) "
                             "VALUES(?,?,?,?)", (condition_id, item.key, item.normalized, now()))
                for evidence_id in links:
                    paper_id = next(row["paper_id"] for row in evidence if row["evidence_id"] == evidence_id)
                    link_id = "cl-" + _sha(condition_id + evidence_id)[:20]
                    conn.execute("INSERT OR IGNORE INTO p2_condition_links(link_id,condition_id,evidence_id,paper_id,created_at) "
                                 "VALUES(?,?,?,?,?)", (link_id, condition_id, evidence_id, paper_id, now()))
            conditions += 1
        self.db.conn.commit()
        return {"mechanisms": mechanisms, "conditions": conditions}


class CrossLinker:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        evidence = _evidence(self.db, paper_ids)
        mechanisms = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_mechanisms")]
        conditions = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_conditions")]
        prompt = _canonical({"papers": paper_ids, "evidence": evidence, "mechanisms": mechanisms,
                             "conditions": conditions})
        raw = self.client.complete_json(CROSS_SYSTEM, prompt, job_id=job_id, kind="cross_edges")
        try:
            output = CrossOutput.model_validate(normalise_cross(raw))
        except Exception as error:
            raise ModelOutputError("CrossLinker JSON violates its contract: " + str(error)) from error
        by_id = {row["evidence_id"]: row for row in evidence}
        count = 0
        for edge in output.edges[:8]:
            src, dst = by_id.get(edge.src_evidence), by_id.get(edge.dst_evidence)
            if src is None or dst is None or src["paper_id"] == dst["paper_id"]:
                continue
            edge_id = "xe-" + _sha(_canonical({"src": edge.src_evidence, "dst": edge.dst_evidence,
                                                "rel": edge.relation}))[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p2_cross_edges(edge_id,src_evidence,dst_evidence,src_paper,dst_paper,"
                             "relation,reason,conditions,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (edge_id, edge.src_evidence, edge.dst_evidence, src["paper_id"], dst["paper_id"],
                              edge.relation, edge.reason, _canonical(list(edge.conditions)), "admitted", now()))
            count += 1
        return {"edges": count}


def _normalize_motif(value) -> str:
    text = str(value or "").casefold()
    if text in GAP_MOTIFS:
        return text
    rules = (
        ("conflict", ("conflict", "contradict", "disagree", "inconsistent")),
        ("unexplored_condition", ("condition", "calibrat", "prompt", "scale", "setting")),
        ("boundary_gap", ("bound", "limit", "boundary", "failure")),
        ("missing_bridge", ("bridge", "connect", "integrat", "isolat", "combine")),
        ("baseline_gap", ("baseline", "compare", "comparison")),
        ("measurement_gap", ("measure", "metric", "quantif", "evaluat")),
        ("transfer_gap", ("transfer", "generaliz", "domain", "cross-paper")),
        ("assumption_gap", ("assum", "premise")),
    )
    for motif, keywords in rules:
        if any(keyword in text for keyword in keywords):
            return motif
    return "missing_bridge"


class P2GapFinder:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        evidence = _evidence(self.db, paper_ids)
        mechanisms = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_mechanisms")]
        conditions = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_conditions")]
        edges = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_cross_edges WHERE status='admitted'")]
        contract = active_contract(self.db)
        prompt = _canonical({"papers": paper_ids, "evidence": evidence, "mechanisms": mechanisms,
                             "conditions": conditions, "edges": edges,
                             "topic_contract": contract.model_dump(mode="json") if contract else None})
        raw = self.client.complete_json(GAP_SYSTEM, prompt, job_id=job_id, kind="p2_gaps")
        if isinstance(raw, dict) and isinstance(raw.get("gaps"), list):
            raw = {**raw, "gaps": [
                ({**gap, "motif": _normalize_motif(gap.get("motif"))} if isinstance(gap, dict) else gap)
                for gap in raw["gaps"]
            ]}
        try:
            output = P2GapOutput.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P2 GapFinder JSON violates its contract: " + str(error)) from error
        ids = {row["evidence_id"] for row in evidence}
        mech_ids = {row["mechanism_id"] for row in mechanisms}
        count = 0
        for gap in output.gaps[:3]:
            links = [eid for eid in gap.evidence_ids if eid in ids]
            if len(links) < 2:
                continue
            gap_id = "pgap-" + _sha(_canonical({"claim": gap.claim, "evidence": links}))[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,"
                             "conditions,reason,rq_ids,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (gap_id, gap.motif, gap.claim, _canonical(links),
                              _canonical([m for m in gap.mechanism_ids if m in mech_ids]),
                              _canonical(list(gap.conditions)), gap.reason,
                              _canonical(list(valid_rq_ids(self.db, gap.rq_ids))), "proposed", now()))
            count += 1
        return {"gaps": count}


class P2Ideator:
    def __init__(self, db: Database, client, *, branch_budget_microusd: int = 1_500_000):
        self.db = db
        self.client = client
        self.branch_budget_microusd = int(branch_budget_microusd)

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        gaps = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_gaps ORDER BY rowid")]
        if not gaps:
            raise FrameworkError("gap_missing", "P2 Ideator needs at least one gap")
        evidence = _evidence(self.db, paper_ids)
        mechanisms = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_mechanisms")]
        contract = active_contract(self.db)
        prompt = _canonical({"gaps": gaps, "evidence": evidence, "mechanisms": mechanisms,
                             "topic_contract": contract.model_dump(mode="json") if contract else None})
        raw = self.client.complete_json(IDEA_SYSTEM, prompt, job_id=job_id, kind="p2_ideas")
        try:
            output = P2IdeaOutput.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P2 Ideator JSON violates its contract: " + str(error)) from error
        valid_gaps = {row["gap_id"] for row in gaps}
        valid_evidence = {row["evidence_id"] for row in evidence}
        valid_mech = {row["mechanism_id"] for row in mechanisms}
        ideas = [idea for idea in output.ideas if idea.gap_id in valid_gaps][:3]
        if len(ideas) < 2:
            raise FrameworkError("insufficient_ideas", "P2 Ideator returned fewer than two valid ideas")
        for idea in ideas:
            idea_id = "pidea-" + _sha(_canonical({"gap": idea.gap_id, "title": idea.title,
                                                   "mechanism": idea.mechanism}))[:20]
            branch_id = "pbr-" + _sha(idea_id)[:20]
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO p2_ideas(idea_id,gap_id,branch_id,operator,title,mechanism,"
                             "prediction,falsifier,evidence_ids,mechanism_ids,rq_ids,status,created_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (idea_id, idea.gap_id, branch_id, idea.operator, idea.title, idea.mechanism,
                              idea.prediction, idea.falsifier,
                              _canonical([e for e in idea.evidence_ids if e in valid_evidence]),
                              _canonical([m for m in idea.mechanism_ids if m in valid_mech]),
                              _canonical(list(valid_rq_ids(self.db, idea.rq_ids))), "draft", now()))
                conn.execute("INSERT OR IGNORE INTO p2_branches(branch_id,parent_id,artifact_kind,artifact_id,status,"
                             "score,budget_microusd,spent_microusd,reason,created_at,updated_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (branch_id, None, "idea", idea_id, "active", None, self.branch_budget_microusd, 0,
                              "spawned by P2 Ideator", now(), now()))
            snapshot(self.db, "before_critic")
        return {"ideas": len(ideas)}


IDEA_REVISION_SYSTEM = """You are a P2 Idea Reviser. Rewrite one idea in place using the reviewer's required changes.
Return exactly one JSON object: {"title","mechanism","prediction","falsifier","rq_ids":[...]}.
Keep the same gap and evidence; do not invent evidence. Make the primary RQ manipulation executable.
"""


class P2IdeaReviser:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, idea_id: str, findings: list[str], job_id: str) -> dict:
        row = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea_id,))
        if row is None:
            raise FrameworkError("idea_missing", "revision target does not exist")
        contract = active_contract(self.db)
        prompt = _canonical({"topic_contract": contract.model_dump(mode="json") if contract else None,
                             "idea": dict(row), "findings": findings})
        raw = self.client.complete_json(IDEA_REVISION_SYSTEM, prompt, job_id=job_id, kind="p2_idea_revision")
        draft = P2IdeaDraft.model_validate({**raw, "gap_id": row["gap_id"],
                                            "operator": row["operator"]})
        old = _canonical(dict(row))
        new = {"title": draft.title, "mechanism": draft.mechanism, "prediction": draft.prediction,
               "falsifier": draft.falsifier,
               "rq_ids": _canonical(list(valid_rq_ids(self.db, draft.rq_ids)))}
        revision_id = "p2rev-" + _sha(_canonical({"idea": idea_id, "old": old, "new": new}))[:20]
        with self.db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO p2_idea_revisions(revision_id,idea_id,old_json,new_json,findings,created_at) "
                         "VALUES(?,?,?,?,?,?)",
                         (revision_id, idea_id, old, _canonical(new), _canonical(findings), now()))
            conn.execute("UPDATE p2_ideas SET title=?,mechanism=?,prediction=?,falsifier=?,rq_ids=?,status='draft' "
                         "WHERE idea_id=?",
                         (new["title"], new["mechanism"], new["prediction"], new["falsifier"], new["rq_ids"], idea_id))
        self.db.conn.commit()
        return {"revision_id": revision_id, "idea_id": idea_id, "rq_ids": json.loads(new["rq_ids"])}


CARD_SYSTEM = """You are an ExperimentCardDesigner. Output one flat JSON object; do not nest.
Required keys:
{"hypothesis":"...","manipulation":"...","primary_rq_id":"rq-1",
"factor_names":["..."],"factor_levels":{"factor":["level","level"]},
"condition_labels":["..."],"condition_levels":[{"factor":"level"}],
"baseline":"one condition label","primary_outcome":"...","data":["..."],
"repetitions":2,"analysis_unit":"...","resource_envelope":"..."}
Rules:
- At least one factor needs two levels.
- condition_levels[i] maps condition_labels[i] to declared factor levels.
- baseline must equal one condition label.
- Do not invent evidence or claim any experiment has run.
"""


def assemble_experiment_card(raw: dict, idea: dict) -> dict:
    """Turn a flat model response into the canonical card; no topic-specific logic."""
    if not isinstance(raw, dict):
        raise ValueError("card response must be an object")
    if "factors" in raw and "conditions" in raw and "hypothesis" in raw:
        return raw
    names = raw.get("factor_names") or []
    levels = raw.get("factor_levels") or {}
    factors = [{"name": name, "levels": levels.get(name, [])} for name in names]
    labels = raw.get("condition_labels") or []
    condition_levels = raw.get("condition_levels") or []
    conditions = []
    for index, label in enumerate(labels):
        mapping = condition_levels[index] if index < len(condition_levels) else {}
        conditions.append({"label": label, "factor_levels": mapping if isinstance(mapping, dict) else {}})
    baseline = raw.get("baseline")
    if isinstance(baseline, str):
        baseline = [baseline]
    data = raw.get("data")
    if isinstance(data, dict):
        data = [json.dumps(data, ensure_ascii=False, sort_keys=True)]
    return {"hypothesis": raw.get("hypothesis") or idea.get("prediction", ""),
            "manipulation": raw.get("manipulation") or idea.get("mechanism", ""),
            "primary_rq_id": raw.get("primary_rq_id") or (json.loads(idea.get("rq_ids") or "[]") or [""])[0],
            "factors": factors, "conditions": conditions, "baseline": baseline or [],
            "primary_outcome": raw.get("primary_outcome") or idea.get("prediction", ""),
            "data": data or ["data source must be specified"],
            "repetitions": raw.get("repetitions", 2),
            "analysis_unit": raw.get("analysis_unit") or "item",
            "resource_envelope": raw.get("resource_envelope") or "unspecified; verify before execution"}


class ExperimentCardDesigner:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, idea_id: str, job_id: str, *, attempts: int = 3,
            findings: list[str] | None = None) -> dict:
        row = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea_id,))
        if row is None:
            raise FrameworkError("idea_missing", "Experiment card target does not exist")
        contract = active_contract(self.db)
        prompt = _canonical({"topic_contract": contract.model_dump(mode="json") if contract else None,
                             "idea": dict(row), "findings": findings or []})
        last_error = "no experiment card"
        for attempt in range(attempts):
            repair = f"\nPrevious schema error: {last_error}" if attempt else ""
            try:
                raw = self.client.complete_json(CARD_SYSTEM, prompt + repair,
                                                job_id=f"{job_id}:{attempt}", kind="p2_experiment_card")
                card = ExperimentCard.model_validate(assemble_experiment_card(raw, dict(row)))
            except Exception as error:
                last_error = str(error)
                continue
            self.db.execute("UPDATE p2_ideas SET experiment_json=?, status='draft' WHERE idea_id=?",
                            (_canonical(card.model_dump(mode="json")), idea_id))
            self.db.conn.commit()
            return {"idea_id": idea_id, "experiment": card.model_dump(mode="json"), "attempt": attempt + 1}
        raise FrameworkError("experiment_card_missing", last_error)


class P2Critic:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client
        self.reviewer = "p2-independent-critic/v1"

    def run(self, paper_ids: list[str], job_id: str, force_idea_ids: list[str] | None = None) -> dict:
        if force_idea_ids:
            marks = ",".join("?" for _ in force_idea_ids)
            ideas = self.db.fetchall(f"SELECT * FROM p2_ideas WHERE idea_id IN ({marks}) ORDER BY rowid",
                                     tuple(force_idea_ids))
        else:
            ideas = self.db.fetchall(
                "SELECT i.* FROM p2_ideas i WHERE NOT EXISTS (SELECT 1 FROM reviews r "
                "WHERE r.target_kind='p2_idea' AND r.target_id=i.idea_id) ORDER BY i.rowid")
        evidence = _evidence(self.db, paper_ids)
        by_id = {row["evidence_id"]: row for row in evidence}
        count = 0
        for idea in ideas:
            relevant = [by_id[e] for e in json.loads(idea["evidence_ids"]) if e in by_id]
            gap = self.db.fetchone("SELECT * FROM p2_gaps WHERE gap_id=?", (idea["gap_id"],))
            prompt = _canonical({"idea": dict(idea), "gap": dict(gap) if gap else None, "evidence": relevant})
            raw = self.client.complete_json(P2_CRITIC_SYSTEM, prompt, job_id=job_id, kind="p2_critic")
            try:
                output = CriticOutput.model_validate(raw)
            except Exception as error:
                raise ModelOutputError("P2 Critic JSON violates its contract: " + str(error)) from error
            findings = [item.model_dump(mode="json") for item in output.findings]
            scores = {str(k): int(v) for k, v in output.scores.items()}
            target_sha = _target_hash(self.db, idea["idea_id"])
            review_id = "rev-" + _sha(_canonical({"idea": idea["idea_id"], "sha": target_sha,
                                                   "verdict": output.verdict, "scores": scores}))[:24]
            self.db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
                            "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (review_id, "p2", "p2_idea", idea["idea_id"], target_sha, output.verdict,
                             _canonical(findings), self.reviewer, _canonical(scores), now()))
            self.db.execute("UPDATE p2_ideas SET status=? WHERE idea_id=?", (output.verdict, idea["idea_id"]))
            self.db.conn.commit()
            self.db.event("p2", "idea_reviewed", idea["idea_id"], {"verdict": output.verdict})
            count += 1
        return {"reviews": count}


METHOD_CRITIC_SYSTEM = """You are an independent Critic reviewing one prospective Method/Validation Plan.
Return exactly one JSON object:
{"verdict":"accepted|accepted_with_limits|rejected|insufficient",
 "scores":{"support":1-5,"feasibility":1-5,"falsifiability":1-5},
 "findings":[{"code":"...","message":"..."}], "reason":"..."}
Reject or mark insufficient if the method cannot be executed from the supplied evidence, if the validation has no
comparison/metric/falsifier, or if the method assumes results that were not observed. Do not claim the experiment ran.
"""


class P2MethodCritic:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client
        self.reviewer = "p2-independent-critic/v1"

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        method = self.db.fetchone("SELECT * FROM p2_methods ORDER BY rowid DESC LIMIT 1")
        if method is None:
            raise FrameworkError("method_missing", "No P2 method to review")
        idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (method["idea_id"],))
        gap = self.db.fetchone("SELECT * FROM p2_gaps WHERE gap_id=?", (idea["gap_id"],)) if idea else None
        evidence = _evidence(self.db, paper_ids)
        prompt = _canonical({"method": dict(method), "idea": dict(idea) if idea else None,
                             "gap": dict(gap) if gap else None, "evidence": evidence})
        raw = self.client.complete_json(METHOD_CRITIC_SYSTEM, prompt, job_id=job_id, kind="p2_method_critic")
        if isinstance(raw, dict) and isinstance(raw.get("findings"), list):
            raw = {**raw, "findings": [
                ({"code": str(item.get("code", "finding")), "message": _as_text(item.get("message", ""))}
                 if isinstance(item, dict) else {"code": "finding", "message": _as_text(item)})
                for item in raw["findings"]
            ]}
        try:
            output = MethodCriticOutput.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P2 Method Critic JSON violates its contract: " + str(error)) from error
        findings = [item.model_dump(mode="json") for item in output.findings]
        scores = {str(k): int(v) for k, v in output.scores.items()}
        target_sha = _sha(_canonical(dict(method)))
        review_id = "rev-" + _sha(_canonical({"method": method["method_id"], "sha": target_sha,
                                               "verdict": output.verdict, "scores": scores}))[:24]
        self.db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
                        "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (review_id, "p2", "p2_method", method["method_id"], target_sha, output.verdict,
                         _canonical(findings), self.reviewer, _canonical(scores), now()))
        self.db.conn.commit()
        reviews = self.db.fetchall("SELECT review_id,target_kind,target_id FROM reviews "
                                   "WHERE target_kind IN ('p2_idea','p2_method') ORDER BY rowid LIMIT 4")
        batch_id = "batch-" + _sha(_canonical([row["review_id"] for row in reviews]))[:20]
        self.db.execute("INSERT OR IGNORE INTO p2_review_batches(batch_id,target_count,status,created_at) "
                        "VALUES(?,?,?,?)", (batch_id, len(reviews), "complete", now()))
        for row in reviews:
            self.db.execute("INSERT OR IGNORE INTO p2_review_batch_items(batch_id,review_id,target_kind,target_id) "
                            "VALUES(?,?,?,?)", (batch_id, row["review_id"], row["target_kind"], row["target_id"]))
        self.db.conn.commit()
        self.db.event("p2", "method_reviewed", method["method_id"], {"verdict": output.verdict, "batch": batch_id})
        return {"method_review": 1, "batch_id": batch_id, "target_count": len(reviews)}


class P2Decider:
    def __init__(self, db: Database, *, alignment_panel=None, reviser=None, card_designer=None,
                 critic_runner=None, paper_ids=None):
        self.db = db
        self.alignment_panel = alignment_panel
        self.reviser = reviser
        self.card_designer = card_designer
        self.critic_runner = critic_runner
        self.paper_ids = list(paper_ids or [])

    def _score(self, review) -> dict:
        weights = {"novelty": 0.30, "grounding": 0.30, "testability": 0.25, "specificity": 0.15}
        if review is None:
            return {"weighted": 0.0, "scores": {}}
        scores = json.loads(review["scores"] or "{}")
        normalized = {k: max(0, min(5, int(scores.get(k, 0)))) for k in weights}
        return {"weighted": round(sum(normalized[k] * w for k, w in weights.items()), 3), "scores": normalized}

    def _direct_coverage(self, panel_id: str, contract) -> int:
        allowed = set(contract.primary_rq_ids) | set(contract.supporting_rq_ids)
        score = 0
        for row in self.db.fetchall("SELECT payload_json FROM review_votes WHERE panel_id=?", (panel_id,)):
            payload = json.loads(row["payload_json"] or "{}")
            for rq_id, level in (payload.get("rq_coverage") or {}).items():
                if rq_id in allowed and level == "direct":
                    score += 1
        return score

    def run(self) -> dict:
        contract = active_contract(self.db)
        rows = []
        for branch in self.db.fetchall("SELECT * FROM p2_branches WHERE artifact_kind='idea' ORDER BY rowid"):
            review = self.db.fetchone("SELECT * FROM reviews WHERE target_kind='p2_idea' AND target_id=? "
                                      "ORDER BY rowid DESC LIMIT 1", (branch["artifact_id"],))
            idea = self.db.fetchone("SELECT rq_ids FROM p2_ideas WHERE idea_id=?", (branch["artifact_id"],))
            rq_ids = json.loads(idea["rq_ids"] or "[]") if idea else []
            rows.append({"branch": dict(branch), "review": dict(review) if review else None,
                         "rq_ids": rq_ids, **self._score(review)})
        eligible = [r for r in rows if r["review"] and r["review"]["verdict"] in
                    {"accepted", "accepted_with_limits", "insufficient"}]
        if contract is not None:
            eligible = [r for r in eligible if set(r["rq_ids"]) & set(contract.primary_rq_ids)]
            if not eligible:
                raise FrameworkError("topic_mapping_missing",
                                     "No accepted P2 idea cites a primary TopicBrief rq_id; replan instead of promoting")
            if self.alignment_panel is not None:
                aligned = []
                for item in eligible:
                    idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?",
                                            (item["branch"]["artifact_id"],))
                    if idea is None:
                        continue
                    inherit_evidence(self.db, idea["idea_id"])
                    idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea["idea_id"],))
                    for repair_no in range(2):
                        review = self.db.fetchone(
                            "SELECT * FROM reviews WHERE target_kind='p2_idea' AND target_id=? "
                            "ORDER BY rowid DESC LIMIT 1", (idea["idea_id"],))
                        if review is None or review["verdict"] in {"accepted", "accepted_with_limits"}:
                            break
                        if self.reviser is None or self.critic_runner is None:
                            break
                        findings = json.loads(review["findings"] or "[]")
                        self.reviser.run(idea["idea_id"], [str(x) for x in findings],
                                         f"p2-critic-revise-{idea['idea_id']}-{repair_no}")
                        self.critic_runner.run(
                            self.paper_ids, f"p2-critic-rereview-{idea['idea_id']}-{repair_no}",
                            force_idea_ids=[idea["idea_id"]])
                        idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea["idea_id"],))
                    review = self.db.fetchone(
                        "SELECT * FROM reviews WHERE target_kind='p2_idea' AND target_id=? "
                        "ORDER BY rowid DESC LIMIT 1", (idea["idea_id"],))
                    if review is None or review["verdict"] not in {"accepted", "accepted_with_limits"}:
                        self.db.execute(
                            "UPDATE p2_branches SET status='exhausted', reason=?, updated_at=? WHERE branch_id=?",
                            ("critic repair exhausted", now(), item["branch"]["branch_id"]))
                        self.db.conn.commit()
                        continue
                    gate = self.alignment_panel.evaluate(
                        contract, dict(idea), kind="p2_idea", target_id=idea["idea_id"],
                        artifact_sha256=_sha(_canonical(dict(idea))),
                        job_id=f"p2-align-{idea['idea_id']}-{__import__('uuid').uuid4().hex[:6]}")
                    revisions = []
                    for round_no in range(5):
                        if gate["decision"]["verdict"] == "aligned":
                            break
                        findings = []
                        for vote in gate.get("votes", []):
                            findings.extend(str(item) for item in vote.get("findings", []))
                        if self.card_designer is None:
                            break
                        revisions.append(self.card_designer.run(
                            idea["idea_id"], f"p2-topic-revise-{idea['idea_id']}-{round_no}",
                            findings=findings))
                        idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea["idea_id"],))
                        gate = self.alignment_panel.evaluate(
                            contract, dict(idea), kind="p2_idea", target_id=idea["idea_id"],
                            artifact_sha256=_sha(_canonical(dict(idea))),
                            job_id=f"p2-align-revised-{idea['idea_id']}-{round_no}-{__import__('uuid').uuid4().hex[:6]}")
                    item["revisions"] = revisions
                    item["alignment"] = gate["decision"]
                    if gate["decision"]["verdict"] == "aligned":
                        item["direct_coverage"] = self._direct_coverage(gate["panel_id"], contract)
                        aligned.append(item)
                    else:
                        self.db.execute(
                            "UPDATE p2_branches SET status='exhausted', reason=?, updated_at=? WHERE branch_id=?",
                            ("topic repair exhausted", now(), item["branch"]["branch_id"]))
                        self.db.conn.commit()
                eligible = aligned
                if not eligible:
                    raise FrameworkError("topic_misaligned",
                                         "No P2 idea passed the Topic Alignment Panel; replan instead of promoting")
        if not eligible:
            raise FrameworkError("insufficient_accepted_ideas", "P2 needs at least one accepted idea branch")
        eligible.sort(key=lambda r: (r.get("direct_coverage", 0), r["weighted"],
                                     r["scores"].get("testability", 0),
                                     r["scores"].get("novelty", 0)), reverse=True)
        winner = eligible[0]
        merge_source = eligible[1] if len(eligible) > 1 else None
        keep = {winner["branch"]["branch_id"]}
        if merge_source is not None:
            keep.add(merge_source["branch"]["branch_id"])
        stale_or_prune = [r for r in rows if r["branch"]["branch_id"] not in keep]
        before = snapshot(self.db, "before_decision")
        merge_id = ("merge-" + _sha(winner["branch"]["branch_id"] + merge_source["branch"]["branch_id"])[:20]
                    if merge_source is not None else None)
        with self.db.transaction() as conn:
            conn.execute("UPDATE p2_branches SET status='promoted', score=?, reason=?, updated_at=? WHERE branch_id=?",
                         (winner["weighted"], "highest weighted P2 critic score", now(), winner["branch"]["branch_id"]))
            if merge_source is not None:
                conn.execute("UPDATE p2_branches SET status='merged', score=?, reason=?, updated_at=? WHERE branch_id=?",
                             (merge_source["weighted"], "merged into promoted branch; preserved", now(),
                              merge_source["branch"]["branch_id"]))
                conn.execute("INSERT OR IGNORE INTO p2_merges(merge_id,source_branch_ids,merged_branch_id,reason,created_at) "
                             "VALUES(?,?,?,?,?)",
                             (merge_id, _canonical([winner["branch"]["branch_id"], merge_source["branch"]["branch_id"]]),
                              winner["branch"]["branch_id"], "merge accepted ideas into one direction", now()))
            for item in stale_or_prune:
                conn.execute("UPDATE p2_branches SET status='pruned', score=?, reason=?, updated_at=? WHERE branch_id=?",
                             (item["weighted"], "lower weighted P2 critic score; preserved", now(),
                              item["branch"]["branch_id"]))
        winner_id = winner["branch"]["branch_id"]
        self.db.meta_set("p2_promoted_branch", winner_id)
        self.db.event("p2", "branch_promoted", winner_id, {
            "merged": merge_source["branch"]["branch_id"] if merge_source else None,
            "statepoint": before})
        after = snapshot(self.db, "after_decision")
        return {"winner": winner, "merged": merge_source, "pruned": stale_or_prune,
                "merge_id": merge_id, "before_statepoint": before, "after_statepoint": after}


def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "; ".join(f"{key}: {val}" for key, val in value.items())
    if isinstance(value, (list, tuple)):
        return "; ".join(_as_text(item) for item in value)
    return str(value)


class MethodDesigner:
    def __init__(self, db: Database, client, *, branch_budget_microusd: int = 1_500_000):
        self.db = db
        self.client = client
        self.branch_budget_microusd = int(branch_budget_microusd)

    def run(self, paper_ids: list[str], job_id: str) -> dict:
        promoted = self.db.fetchone("SELECT * FROM p2_branches WHERE status='promoted' AND artifact_kind='idea'")
        if promoted is None:
            raise FrameworkError("promoted_branch_missing", "P2 method needs a promoted idea")
        idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (promoted["artifact_id"],))
        gap = self.db.fetchone("SELECT * FROM p2_gaps WHERE gap_id=?", (idea["gap_id"],))
        evidence = _evidence(self.db, paper_ids)
        prompt = _canonical({"idea": dict(idea), "gap": dict(gap) if gap else None, "evidence": evidence})
        raw = self.client.complete_json(METHOD_SYSTEM, prompt, job_id=job_id, kind="p2_method")
        if isinstance(raw, dict) and isinstance(raw.get("methods"), list):
            raw = {**raw, "methods": [
                ({**method,
                  "steps": [_as_text(item) for item in method.get("steps", [])],
                  "validation": [_as_text(item) for item in method.get("validation", [])],
                  "risks": [_as_text(item) for item in method.get("risks", [])],
                  "required_evidence": [_as_text(item) for item in method.get("required_evidence", [])]}
                 if isinstance(method, dict) else method)
                for method in raw["methods"]
            ]}
        try:
            output = MethodOutput.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P2 Method JSON violates its contract: " + str(error)) from error
        if not output.methods:
            raise FrameworkError("method_missing", "P2 Method designer returned no method")
        method = output.methods[0]
        method_id = "pmethod-" + _sha(_canonical({"idea": idea["idea_id"], "title": method.title}))[:20]
        branch_id = "pmbr-" + _sha(method_id)[:20]
        with self.db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO p2_methods(method_id,idea_id,branch_id,title,steps,validation,risks,"
                         "required_evidence,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (method_id, idea["idea_id"], branch_id, method.title, _canonical(list(method.steps)),
                          _canonical(list(method.validation)), _canonical(list(method.risks)),
                          _canonical(list(method.required_evidence)), "designed", now()))
            conn.execute("INSERT OR IGNORE INTO p2_branches(branch_id,parent_id,artifact_kind,artifact_id,status,"
                         "score,budget_microusd,spent_microusd,reason,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (branch_id, promoted["branch_id"], "method", method_id, "promoted", None,
                          self.branch_budget_microusd, 0, "designed from promoted P2 idea", now(), now()))
        after = snapshot(self.db, "after_method")
        self.db.meta_set("p2_method", method_id)
        return {"method_id": method_id, "branch_id": branch_id, "statepoint": after,
                "steps": len(method.steps), "validation": len(method.validation)}


def write_decision_brief(db: Database, workspace: Path, paper_ids: list[str]) -> dict:
    corpus = db.fetchall("SELECT * FROM p2_corpus ORDER BY rowid")
    evidence = db.fetchall("SELECT * FROM evidence WHERE status='admitted' ORDER BY rowid")
    mechanisms = db.fetchall("SELECT * FROM p2_mechanisms ORDER BY rowid")
    conditions = db.fetchall("SELECT * FROM p2_conditions ORDER BY rowid")
    edges = db.fetchall("SELECT * FROM p2_cross_edges WHERE status='admitted' ORDER BY rowid")
    gaps = db.fetchall("SELECT * FROM p2_gaps ORDER BY rowid")
    ideas = db.fetchall("SELECT * FROM p2_ideas ORDER BY rowid")
    branches = db.fetchall("SELECT * FROM p2_branches ORDER BY rowid")
    reviews = db.fetchall("SELECT * FROM reviews WHERE target_kind='p2_idea' ORDER BY rowid")
    method_reviews = db.fetchall("SELECT * FROM reviews WHERE target_kind='p2_method' ORDER BY rowid")
    batches = db.fetchall("SELECT * FROM p2_review_batches ORDER BY rowid")
    methods = db.fetchall("SELECT * FROM p2_methods ORDER BY rowid")
    merge = db.fetchone("SELECT * FROM p2_merges ORDER BY rowid DESC LIMIT 1")
    promoted = db.fetchone("SELECT * FROM p2_branches WHERE status='promoted' AND artifact_kind='idea'")
    method_branch = db.fetchone("SELECT * FROM p2_branches WHERE status='promoted' AND artifact_kind='method'")
    statepoint = db.meta_get("p2_statepoint")
    lines = [
        "# P2 Decision Brief: Multi-Paper Evidence and Method",
        "",
        f"- corpus papers: {len(corpus)}",
        f"- admitted evidence: {len(evidence)}",
        f"- mechanisms: {len(mechanisms)}; conditions: {len(conditions)}",
        f"- cross-paper edges: {len(edges)}",
        f"- gaps: {len(gaps)}; ideas: {len(ideas)}; methods: {len(methods)}",
        f"- promoted branch: `{promoted['branch_id'] if promoted else 'none'}`",
        f"- method branch: `{method_branch['branch_id'] if method_branch else 'none'}`",
        f"- statepoint: `{statepoint or 'none'}`",
        "",
        "> Boundary: P1 source-fidelity review and P2 Critic are gates, not peer review or experimental proof.",
        "",
        "## Corpus",
        "",
        "| reference | title | paper_id | admitted evidence |",
        "|---|---|---|---|",
    ]
    for row in corpus:
        n = sum(1 for e in evidence if e["paper_id"] == row["paper_id"])
        lines.append(f"| {row['reference_id']} | {_cell(row['title'])} | `{row['paper_id']}` | {n} |")
    lines += ["", "## Canonical mechanisms and conditions", "", "| type | canonical | links |", "|---|---|---|"]
    for row in mechanisms:
        links = db.fetchone("SELECT COUNT(*) n FROM p2_mechanism_links WHERE mechanism_id=?", (row["mechanism_id"],))["n"]
        lines.append(f"| mechanism | {_cell(row['canonical'])} | {links} |")
    for row in conditions:
        links = db.fetchone("SELECT COUNT(*) n FROM p2_condition_links WHERE condition_id=?", (row["condition_id"],))["n"]
        lines.append(f"| condition | {_cell(row['condition_key'])}: {_cell(row['normalized'])} | {links} |")
    lines += ["", "## Cross-paper edges", "", "| relation | source paper | target paper | reason |", "|---|---|---|---|"]
    for row in edges:
        lines.append(f"| {row['relation']} | {row['src_paper']} | {row['dst_paper']} | {_cell(row['reason'])} |")
    lines += ["", "## Gaps", "", "| motif | claim | evidence |", "|---|---|---|"]
    for row in gaps:
        lines.append(f"| {row['motif']} | {_cell(row['claim'])} | {_cell(row['evidence_ids'])} |")
    lines += ["", "## Idea branches", "", "| branch | title | operator | status | score |", "|---|---|---|---|---|"]
    for row in branches:
        if row["artifact_kind"] == "idea":
            idea = next((i for i in ideas if i["idea_id"] == row["artifact_id"]), None)
            lines.append(f"| `{row['branch_id']}` | {_cell(idea['title'] if idea else '')} | "
                         f"{idea['operator'] if idea else ''} | {row['status']} | {row['score']} |")
    lines += ["", "## Critic reviews", "", "| idea | verdict | scores | findings |", "|---|---|---|---|"]
    for row in reviews:
        findings = json.loads(row["findings"])
        lines.append(f"| {row['target_id']} | {row['verdict']} | {_cell(row['scores'] or '{}')} | "
                     f"{_cell('; '.join(f.get('code','') + ': ' + f.get('message','') for f in findings))} |")
    if method_reviews:
        lines += ["", "## Method Critic review", "", "| method | verdict | scores | findings |", "|---|---|---|---|"]
        for row in method_reviews:
            findings = json.loads(row["findings"])
            lines.append(f"| {row['target_id']} | {row['verdict']} | {_cell(row['scores'] or '{}')} | "
                         f"{_cell('; '.join(f.get('code','') + ': ' + f.get('message','') for f in findings))} |")
    if batches:
        lines += ["", "## Review batch", ""]
        for row in batches:
            lines.append(f"- `{row['batch_id']}`: {row['target_count']} reviews, {row['status']}")
    if merge:
        lines += ["", "## Merge", "", f"- `{merge['merge_id']}`: {merge['reason']}", f"- sources: {merge['source_branch_ids']}"]
    lines += ["", "## Method / Validation Plan", ""]
    for row in methods:
        lines += [f"### {row['title']}", "", "**Steps**", ""]
        lines += [f"- {s}" for s in json.loads(row["steps"])]
        lines += ["", "**Validation**", ""] + [f"- {s}" for s in json.loads(row["validation"])]
        lines += ["", "**Risks**", ""] + [f"- {s}" for s in json.loads(row["risks"])]
        lines += ["", "**Required evidence**", ""] + [f"- {s}" for s in json.loads(row["required_evidence"])]
    lines += ["", "## Limitations", "",
              "- Five local papers, three selected sections each; not a systematic review.",
              "- Cross-paper edges and canonical mechanisms are model-proposed and need independent review.",
              "- The Method/Plan is prospective; no experiment was run.",
              "- A controlled stale/rollback drill was executed on the method branch; no natural stale merge occurred."]
    content = "\n".join(lines) + "\n"
    method = methods[0] if methods else None
    json_value = {"papers": len(corpus), "evidence": len(evidence), "mechanisms": len(mechanisms),
                  "conditions": len(conditions), "cross_edges": len(edges), "gaps": len(gaps),
                  "ideas": len(ideas), "methods": len(methods),
                  "promoted": promoted["branch_id"] if promoted else None,
                  "method": method["method_id"] if method else None,
                  "method_reviews": len(method_reviews), "review_batches": len(batches),
                  "statepoint": statepoint, "reviewer": "p2-independent-critic/v1",
                  "scientific_validation": False}
    brief_id = "p2brief-" + _sha(_canonical(json_value))[:24]
    (Path(workspace) / "p2_decision_brief.md").write_text(content, encoding="utf-8")
    (Path(workspace) / "p2_decision_brief.json").write_text(
        json.dumps(json_value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    db.execute("INSERT INTO p2_briefs(brief_id,promoted_branch_id,method_id,content_md,content_json,created_at) "
               "VALUES(?,?,?,?,?,?) ON CONFLICT(brief_id) DO UPDATE SET content_md=excluded.content_md, "
               "content_json=excluded.content_json",
               (brief_id, promoted["branch_id"] if promoted else "none", method["method_id"] if method else None,
                content, json.dumps(json_value, ensure_ascii=False, sort_keys=True), now()))
    db.meta_set("p2_brief", brief_id)
    db.event("p2", "decision_brief_written", brief_id, json_value)
    return {"brief_id": brief_id, **json_value, "path": str(Path(workspace) / "p2_decision_brief.md")}
