from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy.audit import COMPILER, V6_COMPILER
from edara.framework.policy.audit_recovery import preview_output_recovery, apply_output_recovery
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import PROTOCOL, offers_from_view, offer_to_decision
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.requirements import initialize, record, record_review_outputs, missing
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.reviews import run_bundle
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import decision_for, selection_for
from tests.framework.test_research_versions import research, idea_request


@pytest.fixture
def captured_review(research, monkeypatch):
    db, service, contract = research
    ensure_schema(db)
    initialize(db.conn)
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    version = service.create_version(idea_request(contract))
    view = snapshot(db.conn, budget_microusd=200_000)
    offers = offers_from_view(view)
    selected = selection_for([item.model_dump(mode="json") for item in offers], decision_for(view, "review_version", target=version))
    decision = offer_to_decision(next(item for item in offers if item.offer_id == selected.offer_id), selected)
    response = {"verdict": "approve", "reason": "Request a complete independent review of this exact draft.",
        "output_requirements": [{"text": "Document the grounding finding and cite the exact mechanism field.",
                                 "target_ref": "action_output", "deadline": "this_stage"}],
        "required_changes": ["Explicitly assess the proposed falsifier in the independent review."]}
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sent = []
    async def send(prepared, configured):
        sent.append(prepared)
        return _raw(prepared, content=canonical(response), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="policy", budget_microusd=200_000,
                         config={"profile": profile.model_dump(mode="json"), "policy_protocol": PROTOCOL, "mode": "fake"}) as execution:
        def capture(protocol=COMPILER, target="action_output"):
            response["output_requirements"][0]["target_ref"] = target
            db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("review-run", str(db.path.parent), "live", "fixture", 0, 200_000, "fixture", "running", now(), execution["execution_id"]))
            payload = {"policy_run_id": "review-run", "step_id": "review-step", "decision": decision.model_dump(mode="json"),
                       "observation": view, "audit_protocol": protocol}
            audit_job = start_job(db, kind="policy_audit", phase="policy_audit", payload=payload)
            action_job = start_job(db, kind="policy_review_version", phase="policy_dispatch", payload={"decision": decision.model_dump(mode="json")})
            db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,observation_json,action,decision_json,status,audit_job_id,action_job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("review-step", "review-run", 0, "step:0", digest(view), canonical(view), "review_version", decision.model_dump_json(), "auditing", audit_job, action_job, now()))
            db.conn.commit()
            db.execute("UPDATE policy_steps SET offer_json=?,selection_json=? WHERE step_id='review-step'",
                       (canonical(next(item for item in offers if item.offer_id == selected.offer_id).model_dump(mode="json")), selected.model_dump_json()))
            db.conn.commit()
            client = LiveModelClient(db, profile, budget_microusd=200_000)
            audit = PolicyModel(client).audit(decision, {**view, "audit_protocol": protocol}, job_id=audit_job).model_dump(mode="json")
            finish_job(db, audit_job, result=audit)
            result = {"status": "not_executed", "code": "audit_requirements_unbound"} if protocol == V6_COMPILER else {}
            db.execute("UPDATE policy_steps SET audit_json=?,audit_raw_json=?,status=?,result_json=? WHERE step_id='review-step'",
                (canonical(audit), canonical(response), "done" if protocol == V6_COMPILER else "audited", canonical(result)))
            db.conn.commit()
            dispatcher = Dispatcher(db.path.parent)
            dispatcher.set_execution_context({"source": "policy", "policy_step_id": "review-step"}, decision, audit)
            if dispatcher.requirements:
                record(db.conn, dispatcher.requirements, artifact_id=version["artifact_id"], kind="idea", job_id=action_job, step_id="review-step")
            if dispatcher.review_output_duties:
                record_review_outputs(db.conn, version=version, job_id=action_job, step_id="review-step")
            return {"db": db, "service": service, "version": version, "decision": decision, "audit": audit,
                    "operation": client.last_call_id, "action_job": action_job, "sent": sent, "dispatcher": dispatcher}
        yield capture


class DeliveryReviewer(FakeStageClient):
    def __init__(self, db, *, omit=False, negative=False, incomplete_delivery=False):
        super().__init__(db, overrides={"grounding": "partial"} if negative else {})
        self.omit = omit
        self.incomplete_delivery = incomplete_delivery

    def response(self, request):
        result = super().response(request)
        for key, item in result["items"].items():
            if key.startswith("review_output:") and not self.omit:
                duty = next(x for x in request["packet"]["review_output_requirements"] if key == "review_output:" + x["requirement_id"])
                field = "falsifier" if "falsifier" in duty["text"] else "mechanism"
                item.update(review_refs=["grounding"], artifact_refs=["packet:/target/payload/" + field])
                if self.incomplete_delivery:
                    item.update(verdict="partial", required_changes=["The review did not complete this requested explanation."])
        return result


def _review(item, *, omit=False, negative=False, incomplete_delivery=False):
    db, service, version = item["db"], item["service"], item["version"]
    reviewers = fake_reviewers(db)
    for reviewer in reviewers:
        object.__setattr__(reviewer, "client", DeliveryReviewer(db, omit=omit, negative=negative, incomplete_delivery=incomplete_delivery))
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review({"version_id": version["version_id"], "expected_head": version["version_id"],
        "expected_topic_contract_version": version["topic_contract_version"], "idempotency_key": "review-once", "mode": "fake",
        "execution_context": {"source": "test", "actor": "coordinator"}}, policy)
    result = run_bundle(db, bundle["bundle_id"], reviewers)
    return result, service.eligibility(version["version_id"])


def test_review_output_does_not_stale_the_idea(captured_review):
    item = captured_review()
    service, version = item["service"], item["version"]
    assert service.get_version(version["version_id"]) == version
    assert missing(item["db"].conn, version) == []
    assert service.eligibility(version["version_id"])["qualification"] == "undetermined"
    packet = service.review_packet(version["version_id"])
    assert len(packet["review_output_requirements"]) == 2
    assert not version["requirements"]
    result, qualification = _review(item)
    assert result["status"] == "pass" and qualification["qualification"] == "eligible"
    assert len(item["sent"]) == 1  # The original audit was not repurchased.


@pytest.mark.parametrize("omit,negative,incomplete_delivery", [(True, False, False), (False, True, False), (False, False, True)])
def test_review_delivery_does_not_replace_scientific_review(captured_review, omit, negative, incomplete_delivery):
    item = captured_review()
    result, qualification = _review(item, omit=omit, negative=negative, incomplete_delivery=incomplete_delivery)
    assert qualification["qualification"] != "eligible"
    assert result["status"] != "pass"
    if incomplete_delivery:
        assert result["status"] == "unavailable" and result["blocking_reasons"] == ["review_output_requirements_incomplete"]


def test_explicit_artifact_content_requirement_still_blocks(captured_review):
    item = captured_review(target="v1")
    assert item["service"].eligibility(item["version"]["version_id"])["qualification"] == "stale"


def test_legacy_review_binding_recovery_preserves_original_rows_and_audit(captured_review):
    item = captured_review(protocol=V6_COMPILER)
    db, service, version = item["db"], item["service"], item["version"]
    assert service.eligibility(version["version_id"])["qualification"] == "stale"
    old_rows = [dict(x) for x in db.fetchall("SELECT * FROM policy_artifact_requirements")]
    raw = deepcopy(OperationService(db.conn).get(item["operation"])["raw"])
    budget = RuntimeService(db.conn).budget()
    changes = db.conn.total_changes
    preview = preview_output_recovery(db.conn, item["operation"])
    assert preview["status"] == "ready" and len(preview["requirements"]) == 2
    assert db.conn.total_changes == changes and not preview["publication_allowed"]
    from edara.framework.policy.cli import _parser, _output_recovery
    from edara.framework.ui.execution_api import output_recovery_view
    assert _output_recovery(_parser().parse_args(["output-recovery-preview", "--workspace", str(db.path.parent),
        "--operation", item["operation"]])) == preview
    assert output_recovery_view(db.conn, OperationService(db.conn).get(item["operation"])) == preview
    op = OperationService(db.conn).get(item["operation"])
    job = start_job(db, kind="operation_reconciliation", phase="execution_recovery", payload={
        "operation_id": item["operation"], "expected_request_hash": op["request_hash"], "evidence": {"kind": "saved_raw", "raw_id": op["raw"]["raw_id"]}})
    result = apply_output_recovery(db.conn, item["operation"], job_id=job)
    assert apply_output_recovery(db.conn, item["operation"], job_id=job) == result
    assert [dict(x) for x in db.fetchall("SELECT * FROM policy_artifact_requirements")] == old_rows
    assert OperationService(db.conn).get(item["operation"])["raw"] == raw
    assert RuntimeService(db.conn).budget() == budget and len(item["sent"]) == 1
    assert service.get_version(version["version_id"]) == version
    assert service.eligibility(version["version_id"])["qualification"] == "undetermined"
    assert len(service.review_packet(version["version_id"])["review_output_requirements"]) == 2
    from edara.framework.policy.loop import PolicyLoop
    loop = object.__new__(PolicyLoop)
    loop.db = db
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id='review-step'"))
    restored = loop._audit(step, item["decision"], {})
    assert restored["output_requirements"][0]["target_type"] == "review_output"
    assert json.loads(db.fetchone("SELECT audit_json FROM policy_steps WHERE step_id='review-step'")[0]) == item["audit"]
    from edara.framework.policy.review_output_recovery import verified_audit
    from edara.framework.domain.contracts import FrameworkError
    with pytest.raises(FrameworkError, match="cannot change"):
        verified_audit(db.conn, item["operation"], decision=item["decision"], observation={})
    result, qualification = _review(item)
    assert result["status"] == "pass" and qualification["qualification"] == "eligible"
    assert len(item["sent"]) == 1


def test_original_review_action_resumes_without_buying_decision_or_audit(captured_review):
    from tests.framework.policy_test_control import ControlledPolicyLoop
    from edara.framework.execution.service import RuntimeControlError
    item = captured_review(protocol=V6_COMPILER)
    db = item["db"]
    op = OperationService(db.conn).get(item["operation"])
    job = start_job(db, kind="operation_reconciliation", phase="execution_recovery", payload={
        "operation_id": item["operation"], "expected_request_hash": op["request_hash"], "evidence": {"kind": "saved_raw", "raw_id": op["raw"]["raw_id"]}})
    apply_output_recovery(db.conn, item["operation"], job_id=job)
    reviewers = fake_reviewers(db)
    for reviewer in reviewers:
        object.__setattr__(reviewer, "client", DeliveryReviewer(db))
    class NoRepurchase:
        def select(self, *args, **kwargs):
            raise AssertionError("The original decision is already saved")
        def audit(self, *args, **kwargs):
            raise AssertionError("The original approved audit is already saved")
    dispatcher = Dispatcher(db.path.parent, mode="fake", reviewers=reviewers)
    loop = ControlledPolicyLoop(db.path.parent, NoRepurchase(), dispatcher, mode="fake", max_steps=1,
                               run_id="review-run", audit_model=NoRepurchase())
    with pytest.raises(RuntimeControlError):  # Explicit fixture pause after the recovered action.
        loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id='review-step'"))
    assert step["status"] == "done" and json.loads(step["result_json"])["review_status"] == "pass"
    assert item["service"].eligibility(item["version"]["version_id"])["qualification"] == "eligible"
    assert len(item["sent"]) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 1
