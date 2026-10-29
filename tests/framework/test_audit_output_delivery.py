"""Current authored-output delivery duties remain open until independent Review."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy.audit import COMPILER, V6_COMPILER, V5_COMPILER, build_audit_packet, compile_audit
from edara.framework.policy.model import audit_system
from edara.framework.policy.offers import PolicyOffer
from edara.framework.policy.requirements import record
from edara.framework.research.models import Requirement, TRANSITIONS
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.reviews import Reviewer, run_bundle
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_policy_actions import Author
from tests.framework.test_policy_audit_semantics import author as audit_author, observed
from tests.framework.test_policy_offers import author_selection
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def raw_audit():
    texts = ["State which source observations motivate the prospective contrast.",
             "Distinguish event likelihood from answer confidence in the draft.",
             "Declare both effect and no-effect hypotheses for the comparison.",
             "Specify an observable falsifier for the proposed design."]
    return {"verdict": "approve", "risk": "medium", "reason": "Author the bounded prospective design with all declared obligations.",
            "output_requirements": [{"text": text, "target_ref": "action_output",
                                     "deadline": "action_completion" if i < 3 else "this_stage"} for i, text in enumerate(texts)],
            "carried_limits": [{"text": text, "target_ref": "action_output", "deadline": "before_execution"} for text in
                ("Prespecify the sampling plan before execution.", "Check sensitivity to the declared measurement assumptions.",
                 "Retain the identified source limitations.", "Report uncertainty without assuming an effect direction.")],
            "required_changes": ["Keep hypotheses distinct from empirical results.", "Expose the proposed comparison's scope."]}


@pytest.mark.parametrize("kind", ["idea", "method", "proposal"])
@pytest.mark.parametrize("protocol", [V6_COMPILER, COMPILER])
def test_v6_delivery_schema_and_compiler_bind_current_artifact_gate(kind, protocol):
    view = observed()
    view["research"]["artifacts"][0]["kind"] = kind
    choice = audit_author().model_copy(update={"artifact_kind": kind})
    raw = raw_audit()
    packet = build_audit_packet(choice, view, protocol=protocol)
    assert packet["protocol"] == protocol
    assert Draft202012Validator(packet["output_schema"]).is_valid(raw)
    compiled = compile_audit(raw, choice, view, protocol=protocol)
    assert len(compiled.output_requirements) == len(compiled.carried_limits) == 4
    assert list(compiled.required_changes) == raw["required_changes"]
    for index, item in enumerate(compiled.output_requirements):
        assert item["text"] == raw["output_requirements"][index]["text"]
        assert item["required_by"] == TRANSITIONS[kind]
        assert item.get("delivery_deadline") == ("action_completion" if index < 3 else None)
    assert all(item["required_by"] == "plan_to_execution" and "delivery_deadline" not in item for item in compiled.carried_limits)
    meaning = packet["deadline_semantics"]["output_requirements"]["action_output"]["action_completion"]
    assert meaning["required_by"] == TRANSITIONS[kind] and meaning["on_draft_save"].startswith("open")
    assert raw == raw_audit()


@pytest.mark.parametrize("action,target,group", [
    ("review_version", "action_output", "output_requirements"),
    ("author_artifact", "v1", "output_requirements"),
    ("author_artifact", "action_output", "carried_limits"),
])
def test_delivery_is_not_extended_to_carried_or_existing_review_targets(action, target, group):
    choice = audit_author().model_copy(update={"action": action})
    raw = {"verdict": "approve", "reason": "Preserve this exact obligation.", group: [
        {"text": "Deliver the specified content now.", "target_ref": target, "deadline": "action_completion"}]}
    protocol = V6_COMPILER if action == "review_version" else COMPILER
    assert not Draft202012Validator(build_audit_packet(choice, observed(), protocol=protocol)["output_schema"]).is_valid(raw)
    with pytest.raises(FrameworkError) as failed:
        compile_audit(raw, choice, observed(), protocol=protocol)
    assert failed.value.code == "audit_deadline_invalid"


def test_problem_deadline_keeps_its_existing_meaning_without_artifact_delivery():
    choice = audit_author().model_copy(update={"action": "seek_evidence", "artifact_kind": None, "target_version": None})
    result = compile_audit({"verdict": "approve", "reason": "Resolve the specified source-reading issue.",
        "output_requirements": [{"text": "Explain what the source establishes.", "target_ref": "action_output", "deadline": "action_completion"}]}, choice, observed())
    assert result.output_requirements[0]["target_type"] == "problem"
    assert "delivery_deadline" not in result.output_requirements[0]


def test_v5_packet_and_system_hashes_remain_frozen_and_do_not_accept_the_new_delivery():
    packet = build_audit_packet(audit_author(), observed(), protocol=V5_COMPILER)
    assert digest(packet) == "aca65a356ff085fae5fda045298f0f44e91264f935e86cdb7695fc003ac642a4"
    assert digest(audit_system(V5_COMPILER)) == "c0fd5a95466033ca36a373f9fed78cbc4eebee81cc526707630c3ad2ea6163cc"
    assert "deadline_semantics" not in packet and "OutputCondition" in packet["output_schema"]["$defs"]
    with pytest.raises(FrameworkError) as failed:
        compile_audit(raw_audit(), audit_author(), observed(), protocol=V5_COMPILER)
    assert failed.value.code == "audit_deadline_invalid"


def test_v6_schema_keeps_only_reachable_definitions():
    schema = build_audit_packet(audit_author(), observed())["output_schema"]
    Draft202012Validator.check_schema(schema)
    assert "OutputCondition" not in schema["$defs"] and "Prerequisite" not in schema["$defs"]
    assert "ProgressAssessment" in schema["$defs"]


def authored(research):
    db, service, _ = research
    raw = raw_audit()
    class Policy:
        last_audit_raw = None
        def select(self, offers, observation, **kwargs):
            return author_selection(observation, [PolicyOffer.model_validate(item) for item in offers])
        def audit(self, decision, observation, **kwargs):
            self.last_audit_raw = deepcopy(raw)
            return compile_audit(raw, decision, observation)
    class Writer(Author):
        stripped_delivery_rejected = False
        def complete_json(self, system, user, *, job_id, kind):
            packet = json.loads(user)
            original = packet["requirements"]
            changed = [{k:v for k,v in item.items() if k != "delivery_deadline"} for item in original]
            source = db.fetchone("SELECT artifact_id,step_id FROM policy_artifact_requirements WHERE requirement_id=?", (original[0]["requirement_id"],))
            with pytest.raises(FrameworkError) as failed:
                record(db.conn, changed, artifact_id=source["artifact_id"], kind="idea", job_id=job_id, step_id=source["step_id"])
            assert failed.value.code == "audit_requirement_not_authorized"
            self.stripped_delivery_rejected = True
            return super().complete_json(system, user, job_id=job_id, kind=kind)
    writer, policy = Writer(db), Policy()
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"idea": writer})
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
                      max_steps=1, budget_microusd=100_000)
    result = loop.run()
    assert result["status"] == "paused", result
    step = db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,))
    assert json.loads(step["audit_raw_json"]) == raw
    audit = json.loads(step["audit_json"])
    assert len(audit["output_requirements"]) == len(audit["carried_limits"]) == 4
    assert audit["required_changes"] == raw["required_changes"]
    version = next(item for item in service.snapshot()["artifacts"] if item["kind"] == "idea")
    return db, service, version, writer, step


def test_delivery_survives_actual_policy_author_packet_version_and_independent_review(research):
    db, service, version, writer, step = authored(research)
    delivered = [item for item in version["requirements"] if item.get("delivery_deadline")]
    assert len(delivered) == 3 and len(version["requirements"]) == 8
    assert {item["requirement_id"] for item in delivered} <= set(service.eligibility(version["version_id"])["open_requirements"])
    assert service.eligibility(version["version_id"])["qualification"] == "undetermined"
    assert writer.packets[0]["requirements"] == version["requirements"] or sorted(writer.packets[0]["requirements"], key=lambda r:r["requirement_id"]) == version["requirements"]
    packet = service.review_packet(version["version_id"])
    assert all("requirement:" + item["requirement_id"] in packet["required_criteria"] for item in delivered)
    assert all(item in packet["requirements"] for item in delivered)
    with pytest.raises(FrameworkError) as blocked:
        service.promote({"candidate_version_id": version["version_id"], "expected_candidate_head": version["version_id"],
            "expected_topic_contract_version": version["topic_contract_version"], "expected_selection_revision": 0,
            "review_bundle_id": "no-review-bundle", "binding_fingerprint": "no-reviewed-binding",
            "idempotency_key": "premature-promotion", "reason": "Try to bypass the pending independent review.",
            "comparison_refs": [version["version_id"]], "execution_context": {"source": "test", "actor": "fixture"}})
    assert blocked.value.code == "candidate_ineligible"
    accepted = approve(db, service, version)
    assert accepted["qualification"] == "eligible" and accepted["open_requirements"] == []
    assert service.get_version(version["version_id"])["requirements"] == version["requirements"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_attempts")["n"] == 3
    assert writer.stripped_delivery_rejected


def delivery_version(research):
    db, service, contract = research
    requirement = Requirement(requirement_id="delivery-one", text="State the measurement and its falsifier in this draft.",
        required_by="idea_to_method", delivery_deadline="action_completion", source_ref="fixture-audit")
    version = service.create_version(idea_request(contract).model_copy(update={"requirements": (requirement,)}))
    return db, service, contract, version, requirement


@pytest.mark.parametrize("fault", ["missing_review_item", "failed_review_item"])
def test_missing_or_failed_delivery_review_cannot_qualify_or_promote(research, fault):
    db, service, _, version, requirement = delivery_version(research)
    if fault == "failed_review_item":
        result = approve(db, service, version, overrides={"requirement:" + requirement.requirement_id: "partial"})
    else:
        class Missing(FakeStageClient):
            def response(self, request):
                value = super().response(request)
                value["items"].pop("requirement:" + requirement.requirement_id)
                return value
        reviewers = fake_reviewers(db)
        first = reviewers[0]
        reviewers[0] = Reviewer(first.reviewer_id, first.model_family, first.config_hash, Missing(db))
        policy = service.review_policy(version["version_id"], reviewers=[item.descriptor() for item in reviewers])
        bundle = service.prepare_review({"version_id": version["version_id"], "expected_head": version["version_id"],
            "expected_topic_contract_version": version["topic_contract_version"], "idempotency_key": "missing-item-review",
            "mode": "fake", "execution_context": {"source": "test", "actor": "fixture"}}, policy)
        run_bundle(db, bundle["bundle_id"], reviewers)
        result = service.eligibility(version["version_id"])
    assert result["qualification"] != "eligible" and requirement.requirement_id in result["open_requirements"]
    with pytest.raises(FrameworkError):
        service.promote(promotion(service, version))


def test_new_delivery_cannot_be_postponed_or_removed_by_a_revision(research):
    db, service, contract, version, requirement = delivery_version(research)
    lost = Requirement.model_validate({k:v for k,v in requirement.model_dump(mode="json").items() if k != "delivery_deadline"})
    with pytest.raises(FrameworkError) as removed:
        service.create_version(idea_request(contract, head=version["version_id"], key="lost-delivery").model_copy(update={"requirements": (lost,)}))
    assert removed.value.code == "requirement_conflict"
    future = requirement.model_copy(update={"requirement_id": "postponed", "required_by": "method_to_proposal"})
    with pytest.raises(FrameworkError) as postponed:
        service.create_version(idea_request(contract, artifact="other", key="future-delivery").model_copy(update={"requirements": (future,)}))
    assert postponed.value.code == "delivery_deadline_invalid"
    assert service.get_version(version["version_id"])["requirements"] == [requirement.model_dump(mode="json")]


def test_legacy_requirement_dump_and_same_version_hash_are_unchanged(research):
    _, service, contract = research
    old = {"requirement_id": "legacy-one", "text": "Keep the original bounded conclusion.", "required_by": "idea_to_method", "source_ref": "legacy-audit"}
    requirement = Requirement.model_validate(old)
    assert requirement.model_dump(mode="json") == old
    first = service.create_version(idea_request(contract).model_copy(update={"requirements": (requirement,)}))
    explicit_none = Requirement.model_validate({**old, "delivery_deadline": None})
    again = service.create_version(idea_request(contract, head=first["version_id"], key="same-old").model_copy(update={"requirements": (explicit_none,)}))
    assert again["version_id"] == first["version_id"] and again["content_hash"] == first["content_hash"]
