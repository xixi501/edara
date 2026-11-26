import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.models import ExperimentPlan
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_research_versions import research, approve
from tests.framework.experiment_fixture import setup, clients, Backend, make_version


def test_frozen_plan_to_independently_audited_writing_handoff(research):
    db, svc, contract = research
    experiments, plan, proposal, mandate = setup(research)
    author, reference, reviewer = clients(db, plan["version_id"])
    backend = Backend()
    with execution_scope(db, kind="experiment", config={"mode": "fake"}) as execution:
        base = {"job_id": execution["execution_id"], "plan_version_id": plan["version_id"]}
        bundle = experiments.implement({**base, "idempotency_key": "implement"}, author, reference)
        assert "files" not in reference.requests[0]
        experiments.verify_implementation({**base, "implementation_id": bundle["id"], "idempotency_key": "verify"}, reviewer, backend)
        command = {**base, "implementation_id": bundle["id"], "idempotency_key": "execute"}
        preview = experiments.preview(command)
        assert preview["can_execute"]
        result = experiments.execute(command, backend)
        count = len(backend.requests)
        assert experiments.execute(command, backend) == result
        assert len(backend.requests) == count
        analysis = experiments.analyze({**base, "result_id": result["id"], "idempotency_key": "analyze"}, backend)
        assert analysis["verification"]["status"] == "verified"
    claim = {"claim_id": "observed-mean", "rq_ids": ["rq-1"], "text": "The recorded measurements have mean two within these cases.",
             "relation": "bounds", "result_ids": [result["id"]]}
    assessment = make_version(svc, contract, "result_assessment", {"plan_version_id": plan["version_id"], "rq_ids": ["rq-1"],
        "result_ids": [result["id"]], "analysis_ids": [analysis["id"]], "claims": [claim],
        "outcome_disposition": "inconclusive_underpowered", "recommended_action": "synthesize_study"}, [plan["version_id"]])
    approve(db, svc, assessment)
    synthesis = make_version(svc, contract, "study_synthesis", {"proposal_version_id": proposal["version_id"], "rq_ids": ["rq-1"],
        "assessment_version_ids": [assessment["version_id"]], "experiment_ids": [result["experiment_id"]], "claims": [claim],
        "disclosures": [{"experiment_id": result["experiment_id"], "status": "descriptive_only", "result_ids": [result["id"]],
                          "execution_statuses": ["succeeded"]}], "outcome_disposition": "inconclusive_underpowered",
        "reproducibility": "Frozen fixture code and data; no general population inference"},
        [proposal["version_id"], assessment["version_id"]])
    assert svc.eligibility(synthesis["version_id"])["qualification"] == "undetermined"
    approve(db, svc, synthesis)
    with execution_scope(db, kind="experiment", config={"mode": "fake"}) as execution:
        handoff = experiments.handoff({"job_id": execution["execution_id"], "version_id": synthesis["version_id"], "idempotency_key": "handoff"})
    assert handoff["status"] == "writing_ready" and not handoff["paper_generated"]
    assert db.fetchone("SELECT COUNT(*) n FROM events e LEFT JOIN jobs j ON j.job_id=json_extract(e.payload,'$.job_id') WHERE e.kind='fake_call' AND j.job_id IS NULL")["n"] == 0
    before = db.conn.total_changes
    experiments.snapshot()
    experiments.get_result(result["id"])
    experiments.preview(command)
    assert db.conn.total_changes == before


def test_plan_edit_invalidates_old_review_and_implementation(research):
    db, svc, contract = research
    experiments, plan, _, _ = setup(research)
    changed = svc.create_version(VersionRequest(artifact_id=plan["artifact_id"], kind="experiment_plan", expected_head=plan["version_id"],
        payload={**plan["payload"], "falsification": "An explicitly changed falsification criterion"},
        topic_contract_version=contract["version_id"], dependency_version_ids=tuple(d["version_id"] for d in plan["dependencies"]),
        idempotency_key="edit-plan", reason="Change scientific definition", execution_context=ExecutionContext(source="test", actor="author")))
    assert changed["version_id"] != plan["version_id"]
    assert svc.eligibility(plan["version_id"])["qualification"] == "stale"
    assert not experiments.preview({"plan_version_id": plan["version_id"]})["can_execute"]


def test_analysis_mismatch_and_unreviewed_claim_cannot_enter_writing(research):
    db, svc, contract = research
    experiments, plan, _, _ = setup(research)
    a, r, reviewer = clients(db, plan["version_id"])
    with execution_scope(db, kind="experiment", config={"mode": "fake"}) as execution:
        base = {"job_id": execution["execution_id"], "plan_version_id": plan["version_id"]}
        bundle = experiments.implement({**base, "idempotency_key": "imp"}, a, r)
        experiments.verify_implementation({**base,"implementation_id":bundle["id"],"idempotency_key":"verify"},reviewer,Backend())
        result = experiments.execute({**base,"implementation_id":bundle["id"],"idempotency_key":"run"},Backend())
        analysis = experiments.analyze({**base,"result_id":result["id"],"idempotency_key":"analyze"},Backend(mismatch=True))
    assert analysis["verification"]["status"] == "mismatch"
    with pytest.raises(FrameworkError, match="verified analysis"):
        make_version(svc,contract,"result_assessment",{"plan_version_id":plan["version_id"],"rq_ids":["rq-1"],"result_ids":[result["id"]],
            "analysis_ids":[analysis["id"]],"claims":[{"claim_id":"c","rq_ids":["rq-1"],"text":"Bounded observation", "relation":"bounds","result_ids":[result["id"]]}],
            "recommended_action":"revise_proposal"},[plan["version_id"]])


def test_same_plan_cannot_execute_again_under_a_new_key(research):
    db, svc, contract = research
    experiments, plan, _, _ = setup(research)
    author, reference, reviewer = clients(db, plan["version_id"])
    with execution_scope(db, kind="experiment", config={"mode": "fake"}) as execution:
        base = {"job_id": execution["execution_id"], "plan_version_id": plan["version_id"]}
        bundle = experiments.implement({**base, "idempotency_key": "implement"}, author, reference)
        experiments.verify_implementation({**base, "implementation_id": bundle["id"],
                                           "idempotency_key": "verify"}, reviewer, Backend())
        experiments.execute({**base, "implementation_id": bundle["id"], "idempotency_key": "first-run"}, Backend())
        with pytest.raises(FrameworkError, match="already has an execution"):
            experiments.execute({**base, "implementation_id": bundle["id"], "idempotency_key": "second-run"}, Backend())


def test_confirmatory_plan_cannot_hide_prior_result_exposure(research):
    experiments, plan, _, _ = setup(research)
    with pytest.raises(ValueError, match="Result-informed"):
        ExperimentPlan.model_validate({**plan["payload"],"purpose":"confirmatory","result_informed":True})
