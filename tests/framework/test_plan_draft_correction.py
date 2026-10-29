"""Plan authors share durable draft correction, not execution authority."""
from copy import deepcopy
import json

import pytest
from pydantic import BaseModel, Field, ValidationError, model_validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.validation import field_error, validation_diagnostics
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import complete_validated, correction_preview, _correctable, consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import AUTHOR_DRAFT_KINDS, OutputContract, OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.models import ExperimentPlan
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.policy.authoring import AUTHOR_SYSTEM, validate_author_payload
from edara.framework.policy.author_contract import PLAN_AUTHOR_CONTRACT, plan_output_schema
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_output_correction import env
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_experiments import PlanAuthor


def task_and_plan():
    packet = {"topic": {"scope_rq_ids": ["rq-1"]}, "task": {"proposed_change": "Specify the prospective model contrast."},
        "upstream": [{"kind": "proposal", "version_id": "proposal-v1", "payload": {"rq_coverage": {"rq-1": "direct"}}}],
        "target": None, "evidence": [], "materials": [], "requirements": [], "problems": [],
        "mandate_version": "mandate-v1", "author_contract_version": PLAN_AUTHOR_CONTRACT, "experimental_materials": {
            "resources": [], "experiment_inventory": [], "target_rq_ids": ["rq-1"], "mandate_version": "mandate-v1"}}
    plan = PlanAuthor(None).response(packet)
    plan["protocol"] = [{"node_id": "predict", "kind": "model", "purpose": "Compare prospective predictions.",
        "system": "Use the declared observation only.", "user": "Estimate the specified outcome for this declared case."}]
    packet["output_schema"] = plan_output_schema(packet)
    return packet, plan


def run(client, packet, *, output_contract=None):
    return complete_validated(client, AUTHOR_SYSTEM, json.dumps(packet, ensure_ascii=False, sort_keys=True),
        job_id="origin", kind="policy_author_experiment_plan",
        validator=lambda value: validate_author_payload("experiment_plan", value, packet),
        **({"output_contract": output_contract} if output_contract else {}))


def test_plan_role_has_one_shared_correction_registration():
    packet, _ = task_and_plan()
    assert AUTHOR_DRAFT_KINDS == ("idea", "method", "proposal", "experiment_plan")
    contract = contract_for_call("policy_author_experiment_plan", json.dumps(packet))
    assert contract.version == "structured-output/v2"
    assert contract.correction_policy.mode == "author_draft" and contract.correction_policy.max_attempts == 2
    assert contract.model_dump(mode="json", by_alias=True)["schema"] == packet["output_schema"]
    assert contract.metadata_echoes["author_contract_version"] == PLAN_AUTHOR_CONTRACT
    for role in ("research_reviewer", "research_arbiter", "policy_audit", "policy_author_result_assessment"):
        with pytest.raises(ValidationError):
            OutputContract(version="structured-output/v2", role=role, schema={"type": "object"},
                semantic_validator="fixture", correction_policy={"mode": "author_draft"})


def test_missing_model_prompt_is_corrected_as_new_draft_not_invented_binding(env):
    db, client, responses, sent, _ = env
    packet, good = task_and_plan()
    original = deepcopy(good); original["protocol"][0].pop("user")
    responses.extend([original, good])
    result = run(client, packet)
    origin = client.last_call_id
    assert len(sent) == 2 and result["protocol"][0]["user"] == good["protocol"][0]["user"]
    assert result["protocol"][0].get("profile_version") is None
    assert result["protocol"][0].get("max_calls", 0) == 0
    correction = json.loads(sent[1].body["messages"][-1]["content"])
    assert correction["mode"] == "author_draft" and correction["original_output"] == original
    assert correction["original_request"]["user"] == json.dumps(packet, ensure_ascii=False, sort_keys=True)
    child = OperationService(db.conn).get(client.last_output_receipt["correction_operation_id"])
    assert "correction_policy" not in child["request"]["output_contract"]
    receipt = consumed_output_receipt(db.conn, origin, job_id="origin")
    assert receipt["scientific_content_equal"] is False
    assert receipt["requires"] == ["independent_stage_review"]
    assert OperationService(db.conn).saved_result(origin)["result"] == original
    before = RuntimeService(db.conn).budget()
    assert run(client, packet) == result and len(sent) == 2
    assert RuntimeService(db.conn).budget() == before
    preview = correction_preview(db.conn, origin)
    assert preview["consumer_valid"] and preview["status"] == "corrected_pending_consumer"


def test_plan_relation_diagnostic_is_precise_and_enters_same_consumer(env):
    db, client, responses, sent, _ = env
    packet, good = task_and_plan()
    original = deepcopy(good); original["analysis"]["independent_unit"] = "unrelated-unit"
    contract = contract_for_call("policy_author_experiment_plan", json.dumps(packet))
    assert decode_output(original, contract)["payload"] == original
    with pytest.raises(FrameworkError) as failure:
        validate_author_payload("experiment_plan", original, packet)
    info = failure.value.diagnostics
    assert info["correctable"] and info["failures"][0]["field_path"] == ["analysis", "independent_unit"]
    assert _correctable(failure.value, original, contract)
    responses.extend([original, good])
    result = run(client, packet)
    assert result["analysis"]["independent_unit"] == good["independent_unit"] and len(sent) == 2
    assert OperationService(db.conn).saved_result(client.last_call_id)["result"] == original


def test_missing_model_prompt_has_typed_local_diagnostic():
    packet, good = task_and_plan(); original = deepcopy(good); original["protocol"][0]["user"] = " "
    with pytest.raises(ValidationError) as failed:
        ExperimentPlan.model_validate(original)
    info = validation_diagnostics(failed.value)
    assert info["correctable"] and info["failures"][0]["field_path"] == ["protocol", 0, "user"]
    assert info["failures"][0]["expected"]["minLength"] == 1
    assert info["failures"][0]["allowed_changes"] == [["protocol", 0, "user"]]


def test_container_cascade_does_not_authorize_missing_items_or_unknown_business_rules():
    class Item(BaseModel):
        value: str
        @model_validator(mode="after")
        def validate_item(self):
            if self.value == "declared":
                raise field_error("fixture_declared", ["value"], self.value, {"type": "string"},
                    message="A declared field needs correction")
            raise ValueError("An unregistered business rule")
    class Bundle(BaseModel):
        items: tuple[Item, ...] = Field(min_length=2)
    for values in ([], ["declared"], ["declared", "unknown"]):
        with pytest.raises(ValidationError) as raised:
            Bundle(items=[{"value": v} for v in values])
        assert validation_diagnostics(raised.value)["correctable"] is False
    with pytest.raises(ValidationError) as raised:
        Bundle(items=[{"value": "declared"}, {"value": "declared"}])
    info = validation_diagnostics(raised.value)
    assert info["correctable"] and len(info["failures"]) == 3
    assert info["failures"][-1]["code"] == "too_short"
    assert info["failures"][-1]["derived_from"] == [["items", 0, "value"], ["items", 1, "value"]]


def test_plan_correction_two_slots_are_durable_across_client_reconstruction(env):
    db, client, responses, sent, _ = env
    packet, good = task_and_plan(); bad = deepcopy(good); bad["protocol"][0].pop("user")
    responses.extend([bad, bad, bad])
    with pytest.raises(OutputIssue) as first:
        run(client, packet)
    assert first.value.diagnostics["classification"] == "correction_exhausted"
    origin = client.last_call_id
    reconstructed = LiveModelClient(db, client.profile, budget_microusd=100_000)
    with pytest.raises(OutputIssue):
        run(reconstructed, packet)
    assert len(sent) == 3
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 2
    assert correction_preview(db.conn, origin)["remaining_attempts"] == 0


def test_legacy_plan_contract_does_not_gain_paid_authority(env):
    db, client, responses, sent, _ = env
    packet, good = task_and_plan(); bad = deepcopy(good); bad["protocol"][0].pop("user")
    legacy = OutputContract(role="policy_author_experiment_plan", schema=packet["output_schema"],
        semantic_validator="policy_author_experiment_plan/v1")
    responses.append(bad)
    with pytest.raises(OutputIssue, match="no correction authority"):
        run(client, packet, output_contract=legacy)
    assert len(sent) == 1
    assert correction_preview(db.conn, client.last_call_id)["status"] == "forbidden"


def test_plan_corrected_raw_survives_database_reopen_and_new_consumer(tmp_path, monkeypatch):
    packet, good = task_and_plan(); bad = deepcopy(good); bad["protocol"][0].pop("user")
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(bad if len(sent) == 1 else good), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    path = tmp_path / "reopen.db"
    db = Database(path); client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="first-plan-draft", budget_microusd=100_000,
                         config={"profile": client.profile.model_dump(mode="json")}):
        _job(db, "origin")
        result = run(client, packet); origin = client.last_call_id
    before = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    originals = [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")]
    db.close()
    db = Database(path); client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    try:
        with execution_scope(db, kind="plan-draft-consumer", budget_microusd=100_000,
                             config={"profile": client.profile.model_dump(mode="json")}):
            _job(db, "consumer")
            OperationService(db.conn).process_saved(origin, job_id="consumer")
            replay = complete_validated(client, AUTHOR_SYSTEM,
                json.dumps(packet, ensure_ascii=False, sort_keys=True), job_id="consumer", kind="policy_author_experiment_plan",
                validator=lambda value: validate_author_payload("experiment_plan", value, packet))
            assert replay == result and len(sent) == 2
            assert RuntimeService(db.conn).budget()["settled_cost_microusd"] == before
            assert [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")] == originals
            assert correction_preview(db.conn, origin)["remaining_attempts"] == 1
    finally:
        db.close()


@pytest.mark.parametrize("blocker", ["pause", "budget", "unknown", "program_contract"])
def test_plan_correction_obeys_control_budget_transport_and_program_boundaries(env, blocker):
    db, client, responses, sent, execution = env
    packet, good = task_and_plan(); bad = deepcopy(good); bad["protocol"][0].pop("user")
    if blocker == "program_contract":
        responses.append(good)
        def invalid(_):
            error = FrameworkError("contract_definition_invalid", "A missing execution profile is not a model correction task")
            error.diagnostics = {"classification": "program_contract", "correctable": False}
            raise error
        with pytest.raises(OutputIssue):
            complete_validated(client, AUTHOR_SYSTEM, json.dumps(packet), job_id="origin", kind="policy_author_experiment_plan", validator=invalid)
        assert len(sent) == 1
        return
    user = json.dumps(packet, ensure_ascii=False, sort_keys=True)
    if blocker == "budget":
        prepared = client.prepare_json(AUTHOR_SYSTEM, user, kind="policy_author_experiment_plan")
        RuntimeService(db.conn).bind_job("origin", execution["execution_id"], action_budget_microusd=prepared.quote.cost_bound_microusd)
    if blocker == "unknown":
        responses.extend([bad, FrameworkError("uncertain", "No confirmed remote outcome")])
    else:
        responses.append(bad)
    if blocker == "pause":
        with pytest.raises(OutputIssue):
            client.complete_json(AUTHOR_SYSTEM, user, job_id="origin", kind="policy_author_experiment_plan")
        RuntimeService(db.conn).control(execution["execution_id"], "pause", expected_control_revision=0,
            idempotency_key="pause-plan-correction")
    with pytest.raises(FrameworkError):
        run(client, packet)
    count = len(sent)
    with pytest.raises(FrameworkError):
        run(client, packet)
    assert len(sent) == count == (2 if blocker == "unknown" else 1)
    if blocker == "unknown":
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1
