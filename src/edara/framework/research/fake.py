"""Explicit zero-cost stage-review fixtures. Never used as a live-client fallback."""
from __future__ import annotations

import hashlib
import json

from ..p1a.db import now
from .reviews import Reviewer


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
            from ..policy.candidate_evidence import check_for
            check = check_for(request['packet'], criterion)
            if check and verdict == 'pass':
                items[criterion]['evidence_ids'] = check['allowed_evidence_ids'][:1]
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
        call_id = "call-fake-" + hashlib.sha256(job_id.encode()).hexdigest()[:24]
        self.db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,response_json,"
                        "cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (call_id, job_id, kind, "fake", "stage-review-fixture", "fake", 1,
                         json.dumps({"system": system, "user": user}, ensure_ascii=False), raw, 0, 0, now(), now()))
        self.db.conn.commit()
        return result


def fake_reviewers(db, verdict: str = "pass", *, overrides: dict[str, str] | None = None) -> list[Reviewer]:
    return [Reviewer(f"fixture-reviewer-{index}", "fixture",
                     hashlib.sha256(f"fixture-reviewer-{index}/v1".encode()).hexdigest(),
                     FakeStageClient(db, verdict, overrides=overrides)) for index in range(3)]
