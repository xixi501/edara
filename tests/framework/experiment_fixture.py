"""Input-sensitive R5 fixtures; never imported by production code."""
import copy
import json
import uuid
from edara.framework.execution.context import execution_scope
from edara.framework.execution.store import canonical, digest, has_table
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.models import VersionRequest, ExecutionContext
from edara.framework.experiments.service import ExperimentService
from edara.framework.p1a.db import now
from tests.framework.test_research_versions import idea_request, approve, promotion


def make_version(svc, contract, kind, payload, parents, *, artifact=None):
    return svc.create_version(VersionRequest(artifact_id=artifact or kind, kind=kind, payload=payload,
        expected_head=None, topic_contract_version=contract["version_id"], dependency_version_ids=tuple(parents),
        idempotency_key="create-" + (artifact or kind), reason="Explicit offline scientific design",
        execution_context=ExecutionContext(source="test", actor="author")))


def setup(research):
    db, svc, contract = research
    idea = svc.create_version(idea_request(contract))
    approve(db, svc, idea)
    svc.promote(promotion(svc, idea))
    method = make_version(svc, contract, "method", {"title": "Measure the contrast", "steps": ["Measure each independent unit."],
        "validation": ["Compare the prespecified unit-level measurements."], "required_evidence": ["e1"]}, [idea["version_id"]])
    approve(db, svc, method)
    proposal = make_version(svc, contract, "proposal", {"title": "A bounded measurement study", "problem": "The contrast is not measured.",
        "gap": "The empirical difference is unknown.", "idea": "Measure a bounded contrast prospectively.",
        "method": ["Measure independent units."], "validation": ["Report all declared observations."], "rq_coverage": {"rq-1": "direct"}}, [method["version_id"]])
    approve(db, svc, proposal)
    original = _ensure_mandate(db.conn, contract["version_id"])
    experiments = ExperimentService(db.conn)
    experiments.initialize()
    with execution_scope(db, kind="experiment_authorize", source="human", config={"mode": "local"}) as execution:
        mandate = experiments.authorize({"job_id": execution["execution_id"], "expected_mandate_version": original["mandate_version"],
            "idempotency_key": "authorize-r5", "reason": "Authorize controlled experiments and evidence handoff"})["mandate"]
    payload = {"proposal_version_id": proposal["version_id"], "mandate_version": mandate["mandate_version"], "rq_ids": ["rq-1"],
        "purpose": "exploratory", "objective": "Measure the contrast", "hypothesis": "The contrast changes measurements",
        "conditions": ["observed"], "falsification": "Measurements fail to show a difference", "independent_unit": "case_id",
        "sampling_plan": "Use all fixed independent cases once", "sample_size_rationale": "Feasibility observation; no population claim",
        "units": ["u1", "u2"], "randomization": "Fixed order without randomized causal inference",
        "protocol": [{"node_id": "measure", "kind": "compute", "purpose": "Read independent measurements"}],
        "analysis": {"estimand": "Mean observed measurement", "metrics": ["measurement"], "independent_unit": "case_id",
                     "aggregation": "Mean over independent cases", "missing_rule": "error", "uncertainty_method": "Descriptive only; no population inference",
                     "interpretation_rules": ["Report observations without claiming hypothesis confirmation"]},
        "resource_requirements": {"cpu": True}, "stop_conditions": ["Stop at declared resource bounds"],
        "decision_rules": ["Use the findings to decide whether a stronger design is needed"]}
    plan = make_version(svc, contract, "experiment_plan", payload, [proposal["version_id"]])
    approve(db, svc, plan)
    return experiments, plan, proposal, mandate


def implementation(plan_id):
    return {"plan_version_id": plan_id, "files": {"measure.py": "# fixed observation program\n", "analyze.py": "# primary mean\n"},
        "entrypoint": "measure.py", "analysis_entrypoint": "analyze.py", "input_schema": {"type": "object"},
        "output_schema": {"type": "object"}, "environment": {"language": "python"}, "protocol_mapping": {"measure": "measure.py"},
        "smoke_input": {"fixture": True}, "smoke_expected": {"unit_ids": ["u1", "u2"], "observations": [1, 3]},
        "known_answer_cases": [{"input": {"raw": {"unit_ids": ["u1", "u2"], "observations": [1, 3]}},
                                "expected": {"included_units": ["u1", "u2"], "excluded_units": {}, "metrics": {"measurement": 2.0}}}]}


class JSONClient:
    provider_mode = "fake"
    def __init__(self, db, value):
        self.db, self.value, self.requests = db, value, []
    def complete_json(self, system, user, *, job_id, kind):
        packet = json.loads(user)
        self.requests.append(packet)
        result = self.value(packet) if callable(self.value) else copy.deepcopy(self.value)
        call_id = "call-" + uuid.uuid4().hex
        req_json = json.dumps({"system": system, "user": user})
        resp_json = json.dumps(result)
        stamp = now()
        payload = {
            "call_id": call_id, "job_id": job_id, "kind": kind, "provider": "fake",
            "model": "r5-fixture", "phase": "fake", "attempt": 1,
            "cost_microusd": 0, "held_microusd": 0,
            "request_json": req_json, "response_json": resp_json,
        }
        if has_table(self.db.conn, "events"):
            self.db.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                ("experiment", "fake_call", call_id, canonical(payload), stamp),
            )
        if has_table(self.db.conn, "execution_state") and has_table(self.db.conn, "execution_commands"):
            exec_row = self.db.fetchone("SELECT execution_id FROM jobs WHERE job_id=?", (job_id,)) if has_table(self.db.conn, "jobs") else None
            exec_id = exec_row["execution_id"] if exec_row else None
            self.db.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"fake-call:{call_id}", digest(req_json), "fake_call", exec_id, canonical(payload), stamp),
            )
        if has_table(self.db.conn, "calls"):
            self.db.execute(
                "INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,response_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (call_id, job_id, kind, "fake", "r5-fixture", "fake", 1, req_json, resp_json, stamp, stamp),
            )
        self.db.conn.commit()
        return result


class Backend:
    def __init__(self, *, mismatch=False, status="succeeded"):
        self.mismatch, self.status, self.requests = mismatch, status, []
    def run(self, job_id, request, **kwargs):
        self.requests.append(copy.deepcopy(request))
        if request["task_kind"] in {"experiment", "smoke"}:
            output = {"unit_ids": ["u1", "u2"], "observations": [1, 3]}
        else:
            raw = request["input_data"]["raw"]
            output = {"included_units": raw["unit_ids"], "excluded_units": {},
                      "metrics": {"measurement": sum(raw["observations"])/len(raw["observations"])}}
            if self.mismatch and request["task_kind"] == "reference":
                output["metrics"]["measurement"] += 1
        return {"status": self.status, "output": output, "stdout": "", "stderr": "", "files": {}, "resource_usage": {}}


def clients(db, plan_id):
    return (JSONClient(db, implementation(plan_id)),
            JSONClient(db, {"files": {"reference.py": "# separately implemented descriptive mean\n"}, "entrypoint": "reference.py"}),
            JSONClient(db, {"verdict": "accepted", "reason": "Explicit fixture code review", "findings": [], "coverage": ["protocol", "analysis", "isolation"]}))
