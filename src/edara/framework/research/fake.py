"""Explicit zero-cost stage-review fixtures. Never used as a live-client fallback."""
from __future__ import annotations

import hashlib
import json

from ..p1a.db import now
from .reviews import Reviewer
from .store import canonical, has_table


class FakeStageClient:
    def __init__(self, db, verdict: str = "pass", *, overrides: dict[str, str] | None = None,
                 arbiter_decision: str = "unresolved"):
        self.db = db
        self.phase = "research_review"
        self.provider_mode = "fake"
        self.verdict = verdict
        self.overrides = dict(overrides or {})
        self.arbiter_decision = arbiter_decision
        self.requests = []

    def response(self, request: dict) -> dict:
        if request["role"] == "arbiter":
            payload = request["packet"]["target"]["payload"]
            field = next(iter(payload))
            return {"items": {criterion: {"decision": self.arbiter_decision,
                              "reason": "Explicit fixture arbitration, not a scientific judgment.",
                              "evidence_refs": ["packet:/target/payload/" + field]}
                              for criterion in request["disputed_criteria"]}}
        items = {}
        evidence_ids = [item["evidence_id"] for item in request["packet"].get("evidence", [])
                        if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)]
        for criterion in request["packet"]["required_criteria"]:
            verdict = self.overrides.get(criterion, self.verdict)
            from .rubrics import staged
            source_duty = criterion == 'grounding' or staged(request['packet']) and criterion == 'rubric:dat-01'
            items[criterion] = {"verdict": verdict, "reason": "Explicit offline fixture finding.",
                                "evidence_ids": evidence_ids[:1] if source_duty and verdict == "pass" else [],
                                "required_changes": [] if verdict == "pass" else ["Resolve fixture finding."]}
            if request['packet'].get('change_context'):
                items[criterion]['artifact_refs'] = [] if verdict=='pass' else ['packet:/target/payload/objective']
            from .rubrics import check_for as rubric_for
            if rubric_for(request['packet'], criterion):
                from .models import TRANSITIONS
                target = request['packet']['target']
                field = next(k for k,v in target['payload'].items() if v)
                items[criterion]['artifact_refs'] = ['packet:/target/payload/' + field]
                items[criterion]['rubric'] = {'level':'stage_adequate' if verdict=='pass' else 'major_gap',
                    'applicability':'current', 'responsible_version':target['version_id'],
                    'required_by':None if verdict=='pass' else TRANSITIONS[target['kind']],
                    'verification_stage':None if verdict=='pass' else 'design'}
        return {"items": items}

    def complete_json(self, system, user, *, job_id, kind):
        request = json.loads(user)
        self.requests.append(request)
        result = self.response(request)
        raw = json.dumps(result, ensure_ascii=False, sort_keys=True)
        req_json = json.dumps({"system": system, "user": user}, ensure_ascii=False)
        req_sha = hashlib.sha256((system + "\n" + user).encode("utf-8")).hexdigest()
        stamp = now()
        call_id = "call-fake-" + hashlib.sha256(job_id.encode()).hexdigest()[:24]
        conn = self.db.conn if hasattr(self.db, "conn") else self.db
        if has_table(conn, "calls"):
            conn.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,response_json,"
                         "cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (call_id, job_id, kind, "fake", "stage-review-fixture", "fake", 1,
                          req_json, raw, 0, 0, stamp, stamp))
        payload = {
            "call_id": call_id,
            "job_id": job_id,
            "kind": kind,
            "provider": "fake",
            "model": "stage-review-fixture",
            "phase": "fake",
            "attempt": 1,
            "cost_microusd": 0,
            "held_microusd": 0,
            "request_json": req_json,
            "response_json": raw,
        }
        payload_json = canonical(payload)
        if has_table(conn, "events"):
            conn.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                ("research", "fake_call", call_id, payload_json, stamp),
            )
        if has_table(conn, "execution_state") and has_table(conn, "execution_commands"):
            exec_row = conn.execute("SELECT execution_id FROM jobs WHERE job_id=?", (job_id,)).fetchone() if has_table(conn, "jobs") else None
            exec_id = exec_row[0] if exec_row else None
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"fake-call:{call_id}", req_sha, "fake_call", exec_id, payload_json, stamp),
            )
        conn.commit()
        return result


def fake_reviewers(db, verdict: str = "pass", *, overrides: dict[str, str] | None = None) -> list[Reviewer]:
    return [Reviewer(f"fixture-reviewer-{index}", "fixture",
                     hashlib.sha256(f"fixture-reviewer-{index}/v1".encode()).hexdigest(),
                     FakeStageClient(db, verdict, overrides=overrides)) for index in range(3)]


class FixtureJsonClient:
    """Dispatch to deterministic fixture functions; no paid call or ledger row."""

    def __init__(self, **handlers):
        self.handlers = handlers

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        handler = self.handlers.get(kind)
        if handler is None:
            raise KeyError(f"No fixture handler for {kind}")
        return handler(user)


def _data(prompt: str) -> dict:
    return json.loads(prompt)


def _evidence(data: dict) -> list[dict]:
    return data.get("evidence", [])


def heuristic_canonical(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    if len(evidence) < 2:
        return {"mechanisms": [], "conditions": []}
    first, second = evidence[0], evidence[1]
    return {
        "mechanisms": [
            {
                "canonical": f"Mechanism from {first['paper_id']}",
                "aliases": ["fixture mechanism"],
                "evidence_ids": [first["evidence_id"], second["evidence_id"]],
            },
            {
                "canonical": "Shared multi-view supervision",
                "aliases": ["supervision"],
                "evidence_ids": [first["evidence_id"]],
            },
        ],
        "conditions": [
            {
                "key": "held-out-scene",
                "normalized": "Evaluation on a held-out scene or prompt set.",
                "evidence_ids": [first["evidence_id"], second["evidence_id"]],
            },
            {
                "key": "training-scale",
                "normalized": "The training scale used by the field.",
                "evidence_ids": [first["evidence_id"]],
            },
        ],
    }


def heuristic_cross(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    by_paper: dict[str, list[dict]] = {}
    for item in evidence:
        by_paper.setdefault(item["paper_id"], []).append(item)
    papers = list(by_paper)
    if len(papers) < 2:
        return {"edges": []}
    a, b = by_paper[papers[0]][0], by_paper[papers[1]][0]
    return {
        "edges": [
            {
                "src_evidence": a["evidence_id"],
                "dst_evidence": b["evidence_id"],
                "relation": "extends",
                "reason": "Fixture cross-paper bridge for P2 control-flow testing.",
                "conditions": ["held-out-scene"],
            },
            {
                "src_evidence": b["evidence_id"],
                "dst_evidence": a["evidence_id"],
                "relation": "bounds",
                "reason": "Fixture reverse boundary for P2 control-flow testing.",
                "conditions": ["training-scale"],
            },
        ]
    }


def heuristic_p2_gaps(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    by_paper: dict[str, list[dict]] = {}
    for item in evidence:
        by_paper.setdefault(item["paper_id"], []).append(item)
    papers = list(by_paper)
    if len(papers) < 2:
        return {"gaps": []}
    ids = [by_paper[papers[0]][0]["evidence_id"], by_paper[papers[1]][0]["evidence_id"]]
    return {
        "gaps": [
            {
                "motif": "missing_bridge",
                "claim": "The corpus has no shared held-out test of the two mechanisms.",
                "evidence_ids": ids,
                "mechanism_ids": [],
                "conditions": ["held-out-scene"],
                "reason": "Fixture gap one across two papers.",
            },
            {
                "motif": "transfer_gap",
                "claim": "The corpus does not test whether the first mechanism transfers to the second setting.",
                "evidence_ids": ids,
                "mechanism_ids": [],
                "conditions": ["training-scale"],
                "reason": "Fixture gap two across two papers.",
            },
        ]
    }


def heuristic_p2_ideas(prompt: str) -> dict:
    data = _data(prompt)
    gaps = data.get("gaps", [])
    evidence = _evidence(data)
    if not gaps or not evidence:
        return {"ideas": []}
    ids = [item["evidence_id"] for item in evidence[:2]]
    result = {
        "ideas": [
            {
                "title": "Cross-paper boundary transfer",
                "gap_id": gaps[0]["gap_id"],
                "operator": "transfer",
                "mechanism": "Apply the first paper mechanism to the second paper's held-out setting.",
                "prediction": "The transfer improves the held-out metric over the source-only baseline.",
                "falsifier": "The transfer does not improve the held-out metric.",
                "evidence_ids": ids,
                "mechanism_ids": [],
            },
            {
                "title": "Shared bridge measurement",
                "gap_id": gaps[0]["gap_id"],
                "operator": "measurement",
                "mechanism": "Measure a shared bridge variable across both paper settings.",
                "prediction": "The bridge variable predicts the cross-paper difference.",
                "falsifier": "The bridge variable has no predictive relation.",
                "evidence_ids": ids,
                "mechanism_ids": [],
            },
            {
                "title": "Conflict-resolving ablation",
                "gap_id": gaps[1]["gap_id"] if len(gaps) > 1 else gaps[0]["gap_id"],
                "operator": "resolve_conflict",
                "mechanism": "Run an ablation that separates the two conflicting explanations.",
                "prediction": "The ablation isolates which mechanism explains the reported effect.",
                "falsifier": "Both explanations survive the ablation unchanged.",
                "evidence_ids": ids,
                "mechanism_ids": [],
            },
        ]
    }
    contract = data.get("topic_contract") or {}
    rq_ids = contract.get("scope_rq_ids") or contract.get("rq_ids") or []
    for idea in result["ideas"]:
        idea["rq_ids"] = rq_ids
    return result


def heuristic_p2_critic(prompt: str) -> dict:
    return {
        "verdict": "accepted_with_limits",
        "scores": {"novelty": 3, "grounding": 4, "testability": 4, "specificity": 3},
        "findings": [{"code": "fixture_critic", "message": "Deterministic P2 fixture review; not scientific."}],
        "reason": "Fixture review only.",
    }


def heuristic_p2_method_critic(prompt: str) -> dict:
    return {
        "verdict": "accepted_with_limits",
        "scores": {"support": 4, "feasibility": 3, "falsifiability": 4},
        "findings": [{"code": "fixture_method_review", "message": "Deterministic P2 fixture method review."}],
        "reason": "Fixture method review only.",
    }


def heuristic_p2_method(prompt: str) -> dict:
    return {
        "methods": [
            {
                "title": "Fixture cross-paper validation",
                "steps": [
                    "Select a held-out scene from the second paper.",
                    "Apply the first paper mechanism without retuning on the held-out scene.",
                    "Compare against the reported source-only baseline.",
                ],
                "validation": [
                    "Metric: held-out relevancy or segmentation accuracy.",
                    "Falsifier: no improvement over the source-only baseline.",
                ],
                "risks": ["The two papers may not share a comparable evaluation protocol."],
                "required_evidence": [],
            }
        ]
    }
