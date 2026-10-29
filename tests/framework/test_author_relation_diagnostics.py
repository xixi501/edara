"""Declared draft relations retain provenance and use existing correction slots."""
from copy import deepcopy
import json

import pytest
from pydantic import BaseModel, ValidationError, model_validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.validation import validation_diagnostics
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import _correctable, diagnostics, consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import record_semantic_failure
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.authoring import AUTHOR_SYSTEM, author_payload
from edara.framework.research.service import scientific_payload
from tests.framework.test_execution_operations import _raw
from tests.framework.test_idea_author_contract import _setup, _idea, _slot
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research


def card():
    return {"hypothesis": "The declared treatment changes the outcome.",
            "manipulation": "Compare the explicitly declared assignment conditions.", "primary_rq_id": "rq-1",
            "factors": [{"name": "assignment", "levels": ["base", "alternative"]}],
            "conditions": [{"label": "Control", "factor_levels": {"assignment": "base"}},
                           {"label": "Treatment", "factor_levels": {"assignment": "alternative"}}],
            "baseline": ["Control with the original resource constraint preserved"],
            "primary_outcome": "The declared outcome", "data": ["Prospective fixture observations"],
            "repetitions": 2, "analysis_unit": "one observation", "resource_envelope": "The original resource constraint applies."}


@pytest.mark.parametrize("fault,path,rule", [
    ("baseline", ["experiment", "baseline", 0], "experiment.baseline_condition/v1"),
    ("factor", ["experiment", "conditions", 0, "factor_levels"], "experiment.condition_factor/v1"),
    ("level", ["experiment", "conditions", 0, "factor_levels", "assignment"], "experiment.condition_level/v1")])
def test_cross_field_failures_survive_the_scientific_consumer(research, fault, path, rule):
    _, packet = _setup(research)
    experiment = card()
    if fault != "baseline":
        experiment["baseline"] = ["Control"]
        experiment["conditions"][0]["factor_levels"] = {"undeclared": "base"} if fault == "factor" else {"assignment": "undeclared"}
    raw = {**_idea(packet), "experiment": experiment}
    before = deepcopy(raw)
    contract = contract_for_call("policy_author_idea", json.dumps(packet))
    assert decode_output(raw, contract)["payload"] == raw  # Ordinary JSON Schema does not express these relations.
    with pytest.raises(FrameworkError) as failure:
        scientific_payload("idea", raw)
    error = failure.value
    assert error.code == "invalid_scientific_payload" and isinstance(error.__cause__, ValidationError)
    item = error.diagnostics["failures"][0]
    assert item["rule_id"] == rule and item["field_path"] == path and item["correctable"]
    assert item["expected"]["allowed_values"] and item["allowed_changes"] == [path]
    assert _correctable(error, raw, contract) and _correctable(error.__cause__, raw, contract)
    json.dumps(diagnostics(error))
    assert raw == before


def test_baseline_error_enters_original_bounded_correction(research, monkeypatch):
    db, packet = _setup(research)
    original = {**_idea(packet), "experiment": card()}
    corrected = deepcopy(original)
    corrected["experiment"]["baseline"] = ["Control"]
    sent = []
    async def send(prepared, profile):
        request = json.loads(prepared.body["messages"][-1]["content"])
        sent.append(request)
        is_correction = request.get("protocol") in {"output-correction/v1", "output-correction/v2"}
        if is_correction:
            failure = request["diagnostics"]["failures"][0]
            assert failure["field_path"] == ["experiment", "baseline", 0]
            assert failure["actual"] == original["experiment"]["baseline"][0]
            assert failure["expected"]["allowed_values"] == ["Control", "Treatment"]
            assert request["original_output"] == original
        return _raw(prepared, content=json.dumps(corrected if is_correction else original), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind="relation-fixture", budget_microusd=200_000, config={"profile": client.profile.model_dump(mode="json")}):
        job = _slot(db, packet)
        with job_scope(db, job):
            # Capture the original once, including a historical generic failure.
            client.complete_json(AUTHOR_SYSTEM, json.dumps(packet, ensure_ascii=False, sort_keys=True), job_id=job, kind="policy_author_idea")
            origin = client.last_call_id
            record_semantic_failure(db.conn, origin, OutputIssue("Original unclassified baseline failure", classification="task_contract"), "draft-consumer/v1")
            old = dict(db.fetchone("SELECT * FROM execution_processing WHERE operation_id=? AND processor_version='output-semantic/draft-consumer/v1'", (origin,)))
            raw_before = OperationService(db.conn).get(origin)["raw"]
            result = author_payload(db, client, packet, job_id=job, kind="idea")
            assert result["experiment"]["baseline"] == ["Control"]
            assert result["experiment"]["resource_envelope"] == original["experiment"]["resource_envelope"]
            assert client.last_call_id == origin and client.last_output_receipt["scientific_content_equal"] is False
            budget = RuntimeService(db.conn).budget()
            assert author_payload(db, client, packet, job_id=job, kind="idea") == result
            assert RuntimeService(db.conn).budget() == budget
            changes = db.conn.total_changes
            receipt = consumed_output_receipt(db.conn, origin, job_id=job)
            assert receipt["result"] == corrected and receipt["semantic_validation_required"]
            assert db.conn.total_changes == changes
    assert len(sent) == 2 and db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1
    assert OperationService(db.conn).get(origin)["raw"] == raw_before
    assert OperationService(db.conn).saved_result(origin)["result"] == original
    assert dict(db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (old["processing_id"],))) == old
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0  # No automatic publication/Review.


def test_unregistered_business_validator_is_not_blanket_correctable(research):
    _, packet = _setup(research)
    good = _idea(packet)
    contract = contract_for_call("policy_author_idea", json.dumps(packet))
    class Business(BaseModel):
        value: int
        @model_validator(mode="after")
        def check(self):
            raise ValueError("An unregistered business constraint failed")
    with pytest.raises(ValidationError) as raised:
        Business(value=1)
    info = validation_diagnostics(raised.value)
    assert info["correctable"] is False and info["failures"][0]["correctable"] is False
    assert not _correctable(raised.value, good, contract)
    json.dumps(info)
