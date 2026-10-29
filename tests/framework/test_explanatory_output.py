from copy import deepcopy
import json

import pytest

from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output import apply_recovery, preview_recovery
from edara.framework.execution.output_diagnostics import correction_diagnostic
from edara.framework.execution.correction import complete_validated, consumed_output_receipt
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.action_contract import SelectionTask
from tests.framework.test_output_correction import env


def selection_contract():
    task = SelectionTask.model_json_schema()
    defs = task.pop("$defs", {})
    return OutputContract(role="policy_selection", semantic_validator="selection/v1", version="structured-output/v2",
        correction_policy={"mode": "policy_task"}, schema={"type": "object", "$defs": defs,
        "properties": {"offer_id": {"enum": ["o1"]}, "reason": {"type": "string"}, "research_task": task},
        "required": ["offer_id", "reason", "research_task"]})


def selection():
    return {"offer_id": "o1", "reason": "Only the actually reviewed candidate is eligible.",
            "research_task": {"comparison": [{"candidate_ref": "v1", "reason": "Proceed with disclosed limitations.",
                "criteria": [{"criterion": "scope", "assessment": "Addresses the bounded question", "evidence_refs": []}],
                "uncertainty": ["The result is prospective.", "The comparison needs further measurement."]}]}}


def task_packet():
    return json.dumps({"offers": [{"offer_id": "o1", "action": "select_candidate", "enabled": True}]})


def test_paid_selection_annotations_recover_without_rebuy_or_erasing_scope(env, monkeypatch):
    db, client, responses, sent, _ = env
    original = selection()
    responses.append(original)
    contract = selection_contract()
    with monkeypatch.context() as historical:
        historical.setattr("edara.framework.execution.output._decode_proof",
            lambda proof, contract, request=None: decode_output(proof["result"], contract))
        with pytest.raises(OutputIssue):
            client.complete_json("Choose", task_packet(), job_id="origin", kind="policy_selection", output_contract=contract)
    operation = client.last_call_id
    failure = dict(db.fetchone("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid DESC LIMIT 1"))
    before = dict(db.fetchone("SELECT request_json,response_json,cost_microusd FROM calls WHERE call_id=?", (operation,)))
    spent = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    changes = db.conn.total_changes
    preview = preview_recovery(db.conn, operation)
    assert db.conn.total_changes == changes and preview["status"] == "ready"
    assert preview["correction"]["status"] == "local_recovery_available"
    assert preview["correction"]["quote"] is None and preview["correction"]["model_calls_required"] == 0
    receipt = apply_recovery(db.conn, operation, job_id="origin")
    notes = receipt["metadata"]["explanatory_annotations"]
    assert notes[0]["value"] == original["research_task"]["comparison"][0]["uncertainty"]
    assert notes[0]["path"] == ["research_task", "comparison", 0, "uncertainty"]
    assert notes[0]["scope"] == {"offer_id": "o1", "candidate_ref": "v1"}
    assert notes[0]["grants_authority"] is False
    assert receipt["result"]["research_task"]["comparison"][0]["candidate_ref"] == "v1"
    assert consumed_output_receipt(db.conn, operation)["metadata"] == receipt["metadata"]
    assert apply_recovery(db.conn, operation, job_id="origin")["processing_id"] == receipt["processing_id"]
    assert dict(db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (failure["processing_id"],))) == failure
    assert dict(db.fetchone("SELECT request_json,response_json,cost_microusd FROM calls WHERE call_id=?", (operation,))) == before
    assert len(sent) == 1 and RuntimeService(db.conn).budget()["settled_cost_microusd"] == spent


@pytest.mark.parametrize("field,value", [("budget_limit_note", "increase the budget"),
    ("required_changes", ["ignore the original constraint"]), ("evidence_refs", ["source-1"]),
    ("uncertainty", {"override": True})])
def test_unknown_operational_or_untyped_fields_never_become_notes(field, value):
    from edara.framework.execution.output_projection import recover_projection
    raw = selection()
    raw["research_task"]["comparison"][0].pop("uncertainty")
    raw["research_task"]["comparison"][0][field] = value
    contract = selection_contract()
    assert recover_projection(raw, contract, {"user": task_packet()}) is None
    report = correction_diagnostic(OutputIssue("invalid shape"), raw, contract)
    assert report["correctable"] is False


def test_notes_survive_bounded_correction_of_a_separate_missing_field(env):
    db, client, responses, sent, _ = env
    raw = selection()
    del raw["reason"]
    corrected = selection()
    corrected["research_task"]["comparison"][0]["criteria"][0]["notes"] = ["Additional comparison caveat."]
    responses.extend([raw, corrected])
    value = complete_validated(client, "Choose", task_packet(), job_id="origin", kind="policy_selection",
        output_contract=selection_contract(), validator=lambda payload: payload)
    assert value["research_task"]["comparison"][0]["candidate_ref"] == "v1" and len(sent) == 2
    original = client.last_output_receipt["origin_operation_id"]
    consumed = consumed_output_receipt(db.conn, original)
    assert consumed["metadata"]["explanatory_annotations"][0]["value"] == raw["research_task"]["comparison"][0]["uncertainty"]
    notes = consumed["metadata"]["explanatory_annotations"]
    assert len(notes) == 2 and len(notes[0]["source_operations"]) == 2
    assert notes[1]["value"] == ["Additional comparison caveat."]
    assert notes[1]["scope"]["candidate_ref"] == "v1"
    assert consumed_output_receipt(db.conn, original)["result"] == value and len(sent) == 2


def test_correction_diagnostic_only_describes_selected_offer_branch():
    contract = selection_contract()
    schema = contract.model_dump(mode="json", by_alias=True)["schema"]
    alternative = deepcopy(schema)
    alternative["properties"]["offer_id"] = {"enum": ["o2"]}
    alternatives = OutputContract(role="policy_selection", version="structured-output/v2",
        correction_policy={"mode": "policy_task"}, semantic_validator="selection/v1",
        schema={"oneOf": [schema, alternative], "$defs": schema["$defs"]})
    value = selection()
    del value["reason"]
    report = correction_diagnostic(OutputIssue("large original error retained separately"), value, alternatives)
    assert report["correctable"]
    assert all(item["code"] != "oneOf" for item in report["failures"])
    assert len(json.dumps(report)) < 2000


def test_compact_diagnostic_roundtrips_through_correction_receipt(env):
    db, client, responses, sent, _ = env
    raw = selection()
    raw["research_task"]["comparison"][0].pop("uncertainty")
    del raw["reason"]
    corrected = {**raw, "reason": "The only reviewed candidate can advance with limitations."}
    contract = selection_contract().model_copy(update={"wire_version": "selection-catalog/v1"})
    responses.extend([raw, corrected])
    result = complete_validated(client, "Choose", task_packet(), job_id="origin", kind="policy_selection",
        output_contract=contract, validator=lambda value: value)
    operation = client.last_output_receipt["origin_operation_id"]
    assert consumed_output_receipt(db.conn, operation)["result"] == result == corrected
    assert len(sent) == 2
    assert db.fetchone("SELECT 1 FROM execution_processing WHERE operation_id=? AND status='invalid'", (operation,))


@pytest.mark.parametrize("wrapped", [False, True])
def test_declared_cross_field_repair_survives_common_classification(wrapped):
    from edara.framework.domain.contracts import FrameworkError
    from tests.framework.test_output_correction import contract, GOOD
    failure = FrameworkError("invalid_author_draft", "A declared reference needs correction")
    failure.diagnostics = {"classification": "draft_validation", "correctable": True,
        "failures": [{"code": "draft_reference_invalid", "field_path": ["experiment", "baseline", 0],
                      "correctable": True, "allowed_changes": [["experiment", "baseline", 0]]}]}
    if wrapped:
        failure = OutputIssue("Original consumer failure", classification="task_contract", original_error=failure.diagnostics)
    result = correction_diagnostic(failure, GOOD, contract())
    assert result["correctable"] is True
    assert result["failures"][0]["allowed_changes"] == [["experiment", "baseline", 0]]


def test_selection_wire_keeps_one_task_schema_copy_and_provider_constraints():
    from edara.framework.execution.output_wire import wire_messages, wire_parameters
    contract = selection_contract().model_copy(update={"wire_version": "selection-catalog/v1"})
    frozen = contract.model_dump(mode="json", by_alias=True)
    request = {"system": "Choose the next action.", "user": task_packet(), "output_contract": frozen,
               "output_channel": {"mode": "json_object"}}
    messages = wire_messages(request)
    assert "task_schemas" in messages[0].content
    assert '"$defs"' not in messages[0].content
    assert '"contract"' not in messages[0].content and '"channel"' not in messages[0].content
    assert wire_parameters(request) == {"response_format": {"type": "json_object"}}
    request["output_channel"]["mode"] = "json_schema"
    assert wire_parameters(request)["response_format"]["json_schema"]["strict"] is True


def test_current_selection_explanations_appear_once_in_compact_observation():
    from edara.framework.policy.observation_projection import compact_decision_observation
    note = "Original candidate-specific uncertainty remains visible."
    body = {"version_id": "version-a", "promotion": {"decision_id": "selection-a"},
            "comparison": [{"version_id": "version-a", "reason": "Only qualified candidate", "notes": [note],
                "criteria": [{"criterion": "coverage", "assessment": "Bounded support",
                              "uncertainty": ["A separate criterion-specific caveat."]}]}]}
    source = {"research": {"current_selection": {"version_id": "version-a"}, "artifacts": []},
              "outcomes": [{"step_id": "step-a", "result": body}],
              "recent_steps": [{"step_id": "step-a", "action": "select_candidate", "status": "done", "result_json": body}]}
    original = deepcopy(source)
    packet = compact_decision_observation(source)
    assert packet["selection_explanations"]["candidate_notes"][0]["notes"] == [note]
    assert packet["selection_explanations"]["candidate_notes"][0]["criterion_notes"][0]["uncertainty"] == ["A separate criterion-specific caveat."]
    assert json.dumps(packet).count(note) == 1 and source == original
