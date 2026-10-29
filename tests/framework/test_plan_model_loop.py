"""Model-node Plan drafts and bounded correction through the actual offline loop."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.validation import validation_diagnostics
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.experiments.service import ExperimentService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.loop import PolicyLoop
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_only_loop import (
    PlanPolicy, authorize_plan, block_network, prepared_proposal, resume,
)
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research


DESIGN_CONTRACT = "experiment-plan-design/v4"


def model_plan(db, packet, *, missing_prompt=False):
    value = PlanAuthor(db).response(packet)
    value["protocol"] = [
        {"node_id": "prepare", "kind": "compute", "purpose": "Prepare the declared paired case materials."},
        {"node_id": "subject", "kind": "model", "purpose": "Elicit the declared paired subject responses.",
         "dependencies": ["prepare"], "system": "Answer only from the supplied paired case material.",
         "user": "Return the declared outcome for the supplied case and condition."},
    ]
    if packet.get("author_contract_version") == DESIGN_CONTRACT:
        value["resource_requirements"] = {
            "model_api": [{"need_id": "subject-model", "kind": "model", "count": 1,
                "reason": "Use the same eligible subject model across the paired conditions; deployment version remains unbound."}],
            "compute": [], "access": [],
        }
    else:
        # The recovery fixture retains its old frozen free-form resource contract.
        value["resource_requirements"] = {
            "model_selection": "Use the same eligible subject model across the paired conditions; deployment version remains unbound.",
            "planned_volume": "One response for each of two cases in each of the two declared conditions.",
            "execution_binding": "Profile versions and hard call caps require separate authorized preparation.",
        }
    value["limitations"].append("The subject profile and execution call authorization are not bound by this design draft.")
    if missing_prompt:
        value["protocol"][1].pop("user")
    return value


def model_loop(db, monkeypatch, *, missing_prompt=False, legacy_packet=False):
    block_network(monkeypatch)
    budget = 20_000_000
    profile = _profile().model_copy(update={"context_window": 1_000_000})
    review_profile = profile.model_copy(update={"profile_id": "model-plan-independent-reviewer"})
    policy = PlanPolicy(LiveModelClient(db, profile, budget_microusd=budget, phase="policy"))
    reviewer_fixture = FakeStageClient(db)
    sent, drafts = [], []

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "offers" in packet:
            role, response = "policy_selection", policy.answers[digest(packet)]
        elif packet.get("mode") == "author_draft":
            role = "output_correction"
            assert packet["correction_number"] == 1
            original = json.loads(packet["original_request"]["user"])
            assert original["author_contract_version"] == DESIGN_CONTRACT
            assert "user" not in packet["original_output"]["protocol"][1]
            response = deepcopy(packet["original_output"])
            # Supply the missing task content, never fabricate runtime bindings.
            response["protocol"][1]["user"] = "Return the declared outcome for the supplied case and condition."
        elif packet.get("role") == "reviewer":
            role = "research_reviewer"
            target = packet["packet"]["target"]
            assert target["kind"] == "experiment_plan"
            model = next(n for n in target["payload"]["protocol"] if n["kind"] == "model")
            assert model.get("profile_version") is None and model.get("max_calls", 0) == 0
            assert model["user"]
            assert "author_claim" not in packet and "original_output" not in packet
            response = reviewer_fixture.response(packet)
        elif "experimental_materials" in packet:
            role = "policy_author_experiment_plan"
            assert packet.get("author_contract_version") == (None if legacy_packet else DESIGN_CONTRACT)
            assert packet["experimental_materials"]["resources"] == []
            response = model_plan(db, packet, missing_prompt=missing_prompt)
            drafts.append(deepcopy(response))
        else:
            raise AssertionError("Unexpected paid role: " + str(packet.keys()))
        sent.append({"role": role, "packet": deepcopy(packet), "response": deepcopy(response)})
        return _raw(prepared, content=json.dumps(response), model=configured.model)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    reviewer = Reviewer("model-plan-independent-reviewer", review_profile.model_family,
        hashlib.sha256(json.dumps(review_profile.model_dump(mode="json"), sort_keys=True).encode()).hexdigest(),
        LiveModelClient(db, review_profile, budget_microusd=budget, phase="research"))
    author = LiveModelClient(db, profile, budget_microusd=budget, phase="author")
    dispatcher = TracingDispatcher(db.path.parent, mode="live",
        experiment_clients={"experiment_plan": author}, reviewers=[reviewer])
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", budget_microusd=budget,
        config={"fixture_profiles": [profile.model_dump(mode="json"), review_profile.model_dump(mode="json")]})
    return loop, dispatcher, policy, sent, drafts


@pytest.mark.parametrize("missing_prompt", [False, True])
def test_model_node_plan_closure_preserves_unbound_execution_and_requires_review(research, monkeypatch, missing_prompt):
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    previous = dict(db.fetchone("SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1"))
    original_calls = [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")]
    authorize_plan(db, service, science, proposal)
    before = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    loop, dispatcher, policy, sent, drafts = model_loop(db, monkeypatch, missing_prompt=missing_prompt)
    result = loop.run()
    assert result["status"] == "plan_reviewed", result
    assert policy.selected == ["author_artifact", "conclude"]
    roles = [item["role"] for item in sent]
    assert roles == ["policy_selection", "policy_author_experiment_plan"] + (
        ["output_correction"] if missing_prompt else []) + ["research_reviewer", "policy_selection"]
    assert [d["action"] for d in dispatcher.dispatched] == ["author_artifact", "review_version", "conclude"]
    assert dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (previous["policy_run_id"],))) == previous
    assert [dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (r["call_id"],))) for r in original_calls] == original_calls
    plan = next(v for v in service.snapshot()["artifacts"] if v["kind"] == "experiment_plan")
    assert plan["eligibility"]["qualification"] == "eligible"
    assert plan["eligibility"]["completed_reviewers"] == 1
    model = next(n for n in plan["payload"]["protocol"] if n["kind"] == "model")
    assert model.get("profile_version") is None and model.get("max_calls", 0) == 0
    assert model["dependencies"] == ["prepare"]
    view = ExperimentService(db.conn).snapshot()
    assert not next(a for a in view["ui_actions"] if a["action"] == "implement_experiment")["enabled"]
    assert not view["experiments"] and not view["results"]
    origin = db.fetchone("SELECT c.call_id,c.request_json FROM calls c JOIN jobs j ON j.job_id=c.job_id "
        "WHERE j.execution_id=? AND c.kind='policy_author_experiment_plan'", (loop.execution_id,))
    saved = OperationService(db.conn).saved_result(origin["call_id"])["result"]
    assert saved == drafts[0]
    contract = json.loads(origin["request_json"])["output_contract"]
    assert contract["correction_policy"] == {"version": "output-correction/v1", "mode": "author_draft", "max_attempts": 2}
    assert RuntimeService(db.conn).budget()["settled_cost_microusd"] > before
    if missing_prompt:
        receipt = consumed_output_receipt(db.conn, origin["call_id"])
        assert receipt["requires"] == ["independent_stage_review"]
        assert receipt["scientific_content_equal"] is False
        assert receipt["result"]["protocol"][1]["user"]
        assert "profile_version" not in receipt["result"]["protocol"][1]
        assert "max_calls" not in receipt["result"]["protocol"][1]
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1
    review_step = db.fetchone("SELECT decision_job_id,audit_job_id FROM policy_steps WHERE policy_run_id=? AND action='review_version'", (loop.run_id,))
    assert review_step["decision_job_id"] is None and review_step["audit_job_id"] is None


def test_paid_legacy_model_plan_recovers_original_raw_and_consumer_without_repurchase(research, monkeypatch):
    """Reproduce the old unbound-model consumer mismatch, then use common recovery."""
    import edara.framework.execution.output_catalog as catalog
    import edara.framework.policy.authoring as authoring
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.audit_recovery import preview_output_recovery
    from edara.framework.policy.cli import _output_recovery
    from pydantic import ValidationError

    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    original_runs = [dict(r) for r in db.fetchall("SELECT * FROM policy_runs ORDER BY rowid")]
    loop, dispatcher, policy, sent, drafts = model_loop(db, monkeypatch, legacy_packet=True)
    make_packet = ResearchActions._author_packet
    get_contract = catalog.contract_for_call
    validate = authoring.validate_author_payload

    def old_packet(actions, decision, **kwargs):
        packet = make_packet(actions, decision, **kwargs)
        if decision.get("artifact_kind") == "experiment_plan":
            packet.pop("author_contract_version", None)
            schema = packet["output_schema"]
            node = schema["$defs"]["ProtocolNode"]
            node.pop("allOf", None)
            node["required"] = ["node_id", "kind", "purpose"]
            node["properties"]["user"].pop("minLength", None)
            packet["experimental_materials"] = {key: value for key, value in packet["experimental_materials"].items()
                if key in {"resources", "experiment_inventory", "mandate_version", "target_rq_ids"}}
        return packet

    def old_contract(kind, user):
        contract = get_contract(kind, user)
        if kind != "policy_author_experiment_plan":
            return contract
        value = contract.model_dump(mode="json", by_alias=True)
        value.pop("correction_policy", None)
        value.update(version="structured-output/v1", semantic_validator="policy_author_experiment_plan/v1")
        return OutputContract.model_validate(value)

    def old_consumer(kind, value, packet):
        if kind != "experiment_plan":
            return validate(kind, value, packet)
        error = ValidationError.from_exception_data("ExperimentPlan", [{
            "type": "value_error", "loc": ("protocol", 1), "input": value["protocol"][1],
            "ctx": {"error": ValueError("Model nodes require an exact profile version and call bound")}}])
        failure = FrameworkError("invalid_scientific_payload", str(error))
        failure.diagnostics = validation_diagnostics(error)
        raise failure

    with monkeypatch.context() as historical:
        historical.setattr(ResearchActions, "_author_packet", old_packet)
        historical.setattr(catalog, "contract_for_call", old_contract)
        historical.setattr(authoring, "validate_author_payload", old_consumer)
        blocked = loop.run()
    assert blocked["status"] == "output_blocked", blocked
    assert [s["role"] for s in sent] == ["policy_selection", "policy_author_experiment_plan"]
    assert not db.fetchone("SELECT 1 FROM research_versions WHERE kind='experiment_plan'")
    origin = dict(db.fetchone("SELECT c.call_id,c.request_json FROM calls c JOIN jobs j ON j.job_id=c.job_id "
        "WHERE j.execution_id=? AND c.kind='policy_author_experiment_plan'", (loop.execution_id,)))
    operation = OperationService(db.conn).get(origin["call_id"])
    frozen_raw = deepcopy(operation["raw"])
    # Upgraded code alone cannot reinterpret and publish the old paid response.
    unapproved = resume(db, loop, policy, dispatcher, 20_000_000)
    blocked_again = unapproved.run()
    assert blocked_again["status"] == "output_blocked", blocked_again
    assert [s["role"] for s in sent] == ["policy_selection", "policy_author_experiment_plan"]
    assert not db.fetchone("SELECT 1 FROM research_versions WHERE kind='experiment_plan'")
    loop = unapproved
    invalid = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (origin["call_id"],))]
    money = RuntimeService(db.conn).budget()
    paid = [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")]
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    preview = preview_output_recovery(db.conn, origin["call_id"])
    assert preview["status"] == "ready" and preview["recovery_kind"] == "plan_design", preview
    assert not preview["publication_allowed"]
    assert db.conn.total_changes == changes
    db.conn.execute("PRAGMA query_only=OFF")
    args = SimpleNamespace(command="output-recover", workspace=db.path.parent, operation=origin["call_id"],
        expected_request_hash=operation["request_hash"], raw_id=operation["raw"]["raw_id"],
        idempotency_key="recover-paid-model-plan")
    recovered = _output_recovery(args)
    assert recovered["status"] == "completed", recovered
    assert RuntimeService(db.conn).budget() == money
    assert OperationService(db.conn).get(origin["call_id"])["raw"] == frozen_raw
    assert not db.fetchone("SELECT 1 FROM research_versions WHERE kind='experiment_plan'")
    assert [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")] == paid
    resumed = resume(db, loop, policy, dispatcher, 20_000_000)
    result = resumed.run()
    assert result["status"] == "plan_reviewed", result
    assert [s["role"] for s in sent] == ["policy_selection", "policy_author_experiment_plan", "research_reviewer", "policy_selection"]
    assert [dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (r["call_id"],))) for r in paid] == paid
    assert [dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (r["policy_run_id"],))) for r in original_runs] == original_runs
    assert [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (origin["call_id"],))] == invalid
    assert "correction_policy" not in OperationService(db.conn).get(origin["call_id"])["request"]["output_contract"]
    assert not db.fetchone("SELECT 1 FROM jobs WHERE kind='output_correction'")
