"""Metadata scores rank new references; old rejection projections retain provenance."""
from contextlib import contextmanager
import json
import uuid

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context, execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import now
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.policy.audit import COMPILER
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.research.fake import FakeStageClient
from edara.framework.scout.admission import AdmissionRunner
from edara.framework.scout.fake import heuristic_search
from edara.framework.scout.runner import ScoutRunner
from tests.framework.test_research_versions import research


def discover(db, historical=False):
    scout = ScoutRunner(db.path.parent, FakeSearchClient(heuristic_search), mode="fake", max_queries=1, max_results=2)
    try:
        with execution_scope(db, kind="fixture-discovery", config={"mode": "fake"}, budget_microusd=100_000):
            scout.run("中文研究问题", ["中文证据"])
        hits = [dict(r) for r in db.fetchall("SELECT * FROM scout_hits ORDER BY hit_id")]
        assert all(h["status"] == "reference" and h["relevance"] == 0 for h in hits)
        if historical:
            db.execute("UPDATE scout_hits SET status='rejected'")
            db.conn.commit()
        return hits
    finally:
        scout.close()


@contextmanager
def audited_action(db, target, defect=None, *, client=None):
    """Persist actual scoped jobs and an actual recorded fixture audit response."""
    ensure_schema(db)
    with execution_scope(db, kind="policy", config={"mode": "fake"}, budget_microusd=100_000) as execution:
        run, step = "policy-" + uuid.uuid4().hex, "step-" + uuid.uuid4().hex
        decision = PolicyDecision(action="admit_evidence", target=target, budget_microusd=100_000,
                                  reason="Read this exact source to assess its relevance.")
        body = decision.model_dump(mode="json")
        db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run, str(db.path.parent), "live" if client or defect == "live_without_receipt" else "fake", "fixture", "auditor", 1, 100_000,
             "fixture", "running", now(), execution["execution_id"]))
        db.conn.commit()
        payload = {"policy_run_id": run, "step_id": step, "decision": body}
        audit_job = start_job(db, kind="policy_audit", phase="policy_audit", payload=payload)
        class Auditor(FakeStageClient):
            def response(self, request):
                assert request["action"]["action"] == body["action"]
                return {"verdict": "reject" if defect == "rejected_audit" else "approve",
                        "reason": "Review the exact source-read delegation."}
        audit = PolicyModel(client or Auditor(db)).audit(decision, {}, job_id=audit_job)
        finish_job(db, audit_job, result=audit.model_dump(mode="json"))
        action = start_job(db, kind="policy_admit_evidence", phase="policy_dispatch", payload=payload)
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,target,decision_json,audit_json,status,created_at,audit_job_id,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (step, run, 0, step, "fixture", "admit_evidence", target, json.dumps(body), audit.model_dump_json(), "running", now(), audit_job, action))
        db.conn.commit()
        with job_scope(db, action):
            if defect == "paused":
                context = current_context(db.conn)
                RuntimeService(db.conn).control(context["execution_id"], "pause", expected_control_revision=context["control_revision"], idempotency_key="pause-source")
            yield step


def document(tmp_path):
    path = tmp_path / "source.md"
    path.write_text("## Observations\n\nThe bounded observation compares the declared allocation conditions over independent units.\n", encoding="utf-8")
    return path


def test_chinese_metadata_miss_can_enter_p1a_without_scientific_acceptance(research, tmp_path):
    db, _, _ = research
    hit = discover(db)[0]
    runner = AdmissionRunner(db.path.parent)
    try:
        result = runner.run(hit["hit_id"], document=document(tmp_path), mode="fake")
        assert result["status"] == "admitted" and result["evidence"] > 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    finally:
        runner.close()


@pytest.mark.parametrize("defect", [None, "wrong_target", "rejected_audit", "foreign_step", "paused", "live_without_receipt"])
def test_historical_metadata_read_requires_exact_original_audit(research, tmp_path, defect):
    db, _, _ = research
    hits = discover(db, historical=True)
    foreign = None
    if defect == "foreign_step":
        with audited_action(db, hits[0]["hit_id"]) as foreign:
            pass
    runner = AdmissionRunner(db.path.parent)
    try:
        with audited_action(db, hits[0]["hit_id"], defect) as step:
            before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
            args = {"document": document(tmp_path), "mode": "fake", "metadata_step_id": foreign or step}
            target = hits[1 if defect == "wrong_target" else 0]["hit_id"]
            if defect:
                with pytest.raises(FrameworkError):
                    runner.run(target, **args)
                assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before
                assert all(r["status"] == "rejected" for r in db.fetchall("SELECT status FROM scout_hits"))
            else:
                result = runner.run(target, **args)
                assert result["status"] == "admitted"
                event = json.loads(db.fetchone("SELECT payload FROM events WHERE kind='metadata_source_read_authorized'")["payload"])
                assert event["previous_metadata"]["status"] == "rejected" and event["metadata_step_id"] == step
    finally:
        runner.close()


def test_core_source_batch_read_requires_exact_current_policy_action(research, monkeypatch):
    db, service, contract = research
    ensure_schema(db)
    from edara.framework.policy import topic_core, topic_core_materials
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.research.policy import META_KEY, PLAN_POLICY
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (META_KEY, PLAN_POLICY))
    db.conn.commit()
    policy = PolicyScienceService(db.conn)
    policy.initialize()
    mandate = policy.ensure_mandate(contract["version_id"])
    decision = PolicyDecision(action="organize_evidence", budget_microusd=100_000,
        reason="Read only the accepted core source batch.",
            contract_version=contract["version_id"], mandate_version=mandate["version_id"],
        review_policy_version="research-stage/light-plan-v1",
        parameters={"core_operation":"process_core_sources", "round_id":"round-core-source"}).model_dump(mode="json")
    accepted = {"record_id":"core-source-record", "review":{"record_id":"core-source-review"},
                "result":{"items":[{"candidate_id":"source-hit", "role":"core"}]}}
    monkeypatch.setattr(topic_core, "approved_sources", lambda *args, **kwargs: accepted)
    monkeypatch.setattr(topic_core_materials, "core_source_batch",
        lambda *args, **kwargs: [
            {"candidate_id":"source-hit", "hit_id":"source-hit"},
            {"candidate_id":"another-valid-hit", "hit_id":"another-valid-hit"}])
    with execution_scope(db, kind="policy", config={"mode":"fake"}, budget_microusd=100_000) as execution:
        run_id, step_id = "policy-core-source", "step-core-source"
        db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, str(db.path.parent), "fake", "fixture", "auditor", 1, 100_000,
             "fixture", "running", now(), execution["execution_id"]))
        decision_job = start_job(db, kind="policy", phase="policy",
            payload={"policy_run_id":run_id, "step_id":step_id})
        finish_job(db, decision_job, result=decision)
        action_job = start_job(db, kind="policy_organize_evidence", phase="policy_dispatch",
            payload={"step_id":step_id, "decision":decision})
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,created_at,decision_job_id,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (step_id, run_id, 0, step_id, "fixture", "organize_evidence", json.dumps(decision),
             "running", now(), decision_job, action_job))
        db.conn.commit()
        from edara.framework.policy.run_requirements import _all, _decision
        jobs = {item["job_id"]:item for item in _all(db.conn, "jobs")}
        runs = {item["policy_run_id"]:item for item in _all(db.conn, "policy_runs")}
        assert _decision(db.conn, dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step_id,))),
            jobs, runs, contract["version_id"], mandate["version_id"], "fake") == decision
        runner = AdmissionRunner(db.path.parent)
        try:
            with job_scope(db, action_job):
                proof = runner._metadata_read_authorization("source-hit", step_id)
                assert proof["authorization"] == "policy_program_verified_core_source_read"
                with pytest.raises(FrameworkError) as refused:
                    runner._metadata_read_authorization("other-hit", step_id)
                assert refused.value.code == "metadata_read_not_authorized"
        finally:
            runner.close()


@pytest.mark.parametrize("step,code", [(None, "scout_hit_rejected"), ("invented-step", "metadata_read_not_authorized")])
def test_unbound_step_cannot_rewrite_legacy_rejection(research, tmp_path, step, code):
    db, _, _ = research
    hit = discover(db, historical=True)[0]
    runner = AdmissionRunner(db.path.parent)
    try:
        with pytest.raises(FrameworkError) as error:
            runner.run(hit["hit_id"], document=document(tmp_path), mode="fake", metadata_step_id=step)
        assert error.value.code == code
        assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    finally:
        runner.close()


@pytest.mark.parametrize("tamper", [None, "compiled_result", "raw_marker"])
def test_live_semantic_audit_source_proof_uses_original_operation_and_compiler(research, monkeypatch, tamper):
    from edara.framework.p1a.client import LiveModelClient
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db, _, _ = research
    hit = discover(db, historical=True)[0]
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sent = []
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        assert packet["action"]["action"] == "admit_evidence"
        sent.append(prepared.request_fingerprint)
        return _raw(prepared, content=json.dumps({"verdict": "approve", "reason": "The exact body read can assess its relevance."}))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    runner = AdmissionRunner(db.path.parent)
    client = LiveModelClient(db, profile, budget_microusd=100_000, phase="policy_audit")
    try:
        with audited_action(db, hit["hit_id"], client=client) as step_id:
            step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step_id,)))
            compiled = json.loads(step["audit_json"])
            assert compiled["compilation"]["version"] == COMPILER
            if tamper == "compiled_result":
                compiled["reason"] = "A different unrecorded approval cannot replace the original response."
                db.execute("UPDATE policy_steps SET audit_json=? WHERE step_id=?", (json.dumps(compiled), step_id))
                db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(compiled), step["audit_job_id"]))
                db.conn.commit()
            elif tamper == "raw_marker":
                db.execute("UPDATE policy_steps SET audit_raw_json=? WHERE step_id=?", ('{"verdict":"reject","reason":"Different response"}', step_id))
                db.conn.commit()
            if tamper:
                with pytest.raises(FrameworkError) as refusal:
                    runner._metadata_read_authorization(hit["hit_id"], step_id)
                assert refusal.value.code == "metadata_read_not_authorized"
            else:
                proof = runner._metadata_read_authorization(hit["hit_id"], step_id)
                assert proof["audit_job_id"] == step["audit_job_id"] and proof["scientific_acceptance"] is False
            assert len(sent) == 1
    finally:
        runner.close()
