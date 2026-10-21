"""DeepSeek policy decisions and GLM high-risk audit calls."""
from __future__ import annotations

import json

from .models import AuditDecision, PolicyDecision


DECISION_SYSTEM = """You are the E-DARA Policy commander. Choose exactly one next action.
Return one JSON object only:
{"action":"dispatch|inspect|stop","role":"plan_topic|scout|intake|admit|p2|p3|p4b|supplement|null",
 "target":null,"new_version":false,"accept_coverage_gap":false,"budget_microusd":0,"reason":"...","expected_observation":"..."}
Rules:
- Only choose roles listed in observation.allowed.
- plan_topic is required before scout when a topic has no topic_brief.
- p2 requires corpus >= topic_brief.min_papers and usually needs at least 100000 microUSD; do not use a tiny P2 budget.
- If coverage.sufficient is false but the paper floor is met, you MAY choose p2 with accept_coverage_gap=true and a concrete reason; the action still goes through GLM audit and produces a limited/with-limits result.
- Prefer scout/admit when a targeted missing direction can still be filled; do not bypass the floor.
- Use observation.last_audit and observation.rejected_candidates to avoid repeating a rejected choice.
- Do not admit titles listed in observation.off_scope_papers.
- If observation.candidates is non-empty, admit before scout or p2.
- For admit, target MUST be one exact hit_id copied from observation.candidates; null or invented IDs are invalid.
- For admit or intake, budget_microusd must be at least 20000.
- For scout, target may be a short query string; it is not a paper ID.
- p3 with new_version=true is only valid when constraints.allow_new_version is true.
- inspect only when you need bounded detail about a specific artifact.
- stop when the current version is consistent or no safe action remains.
- Never claim an action was executed. Never invent IDs or scientific facts.
- Keep budget within observation.budget.remaining_microusd.
"""


AUDIT_SYSTEM = """You are an independent risk auditor for an orchestration action. You do not judge scientific truth.
Return one JSON object only:
{"verdict":"approve|reject|revise","risk":"low|medium|high","reason":"...","required_changes":["..."]}
Reject or revise if the action creates a new proposal version, changes corpus/evidence, or spends unbounded budget without an explicit reason.
Audit only the action and observation supplied. Do not execute tools.
"""


class PolicyModel:
    def __init__(self, client, *, model_name: str = "policy"):
        self.client = client
        self.model_name = model_name

    def decide(self, observation: dict, *, repair_error: str | None = None,
               job_id: str | None = None) -> PolicyDecision:
        user = json.dumps({"observation": observation, "repair_error": repair_error},
                          ensure_ascii=False, sort_keys=True)
        raw = self.client.complete_json(DECISION_SYSTEM, user, job_id=job_id or "policy", kind="policy_decision")
        return PolicyDecision.model_validate(raw)

    def audit(self, decision: PolicyDecision, observation: dict, *, job_id: str | None = None) -> AuditDecision:
        user = json.dumps({"decision": decision.model_dump(mode="json"), "observation": observation},
                          ensure_ascii=False, sort_keys=True)
        raw = self.client.complete_json(AUDIT_SYSTEM, user, job_id=job_id or "policy-audit", kind="policy_audit")
        return AuditDecision.model_validate(raw)
