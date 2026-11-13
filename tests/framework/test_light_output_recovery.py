from __future__ import annotations

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import apply_recovery, preview_recovery, processed_receipt
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_projection import recover_projection
from edara.framework.execution.output_wire import channel_for, wire_messages, wire_schema
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.research.references import (
    REVIEW_REFERENCE_FIELDS, project_references, reference_aliases, with_review_catalog,
)
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile


def material():
    return {"target": {"kind": "idea", "payload": {"experiment": {"primary_outcome": "A bounded measure"}}},
            "topic": {"questions": [{"rq_id": "rq-1", "text": "Does the contrast matter?"}]},
            "evidence": [{"evidence_id": "evidence-original", "claim": "A bounded effect", "quote": "Original quotation"}],
            "required_criteria": ["grounding", "review_output:duty"]}


def test_routing_v2_full_field_pointer_is_a_verified_local_representation_change():
    packet = material()
    packet['target']['version_id'] = 'idea-1'
    packet['review_routing_protocol'] = 'design-repair-routing/v2'
    packet = with_review_catalog(packet)
    request, contract = request_for(packet)
    output = opinion()
    output['items']['grounding'].update(verdict='partial', required_changes=['Define the comparison.'])
    output['repair_routing'] = {'protocol': 'design-repair-routing/v2', 'blockers': [{
        'criterion': 'grounding', 'action': 'plan_local', 'responsible_version': 'idea-1',
        'affected_fields': ['packet:/target/payload/experiment'],
        'conflict_refs': ['packet:/target/payload/experiment'], 'reason': 'The comparison needs definition.',
        'epistemic_status': 'design_requirement', 'verification_stage': 'design'}]}
    result = recover_projection(output, contract, request)
    assert result is not None
    assert result['payload']['items'] == output['items']
    assert result['payload']['repair_routing']['blockers'][0]['affected_fields'] == ['experiment']
    assert any(change['rule'] == 'verified_route_field_name' for change in result['changes'])


def opinion():
    return {"items": {
        "grounding": {"verdict": "pass", "reason": "Supports the motivation, not its conclusion.",
                      "evidence_ids": ["evidence-original"], "required_changes": []},
        "review_output:duty": {"verdict": "pass", "reason": "The measure is present; precision still needs work.",
            "evidence_ids": [], "required_changes": [], "review_refs": ["grounding"],
            "artifact_refs": ["packet:/target/payload/experiment/primary_outcome"]}}}


def request_for(packet, *, modern=True):
    request = {"system": "Independent frozen review", "user": canonical({"packet": packet, "role": "reviewer", "stage": "idea"})}
    contract = contract_for_call("research_reviewer", request["user"])
    if not modern:
        frozen = contract.model_dump(mode="json", by_alias=True)
        frozen.pop("wire_version", None)
        contract = OutputContract.model_validate(frozen)
    request.update(output_contract=contract.model_dump(mode="json", by_alias=True), output_channel=channel_for(_profile()))
    return request, contract


def test_short_keys_are_packet_bound_and_restore_exact_scientific_payload():
    packet = with_review_catalog(material())
    request, contract = request_for(packet)
    aliases = reference_aliases(packet)
    wire, changes = project_references(opinion(), {value: key for key, value in aliases.items()}, REVIEW_REFERENCE_FIELDS)
    assert changes and wire != opinion()
    Draft202012Validator(wire_schema(request["output_contract"])).validate(wire)
    assert decode_output(wire, contract)["payload"] == opinion()
    cross_packet = with_review_catalog({**material(), "scope_note": "A different frozen packet"})
    _, other_contract = request_for(cross_packet)
    with pytest.raises(OutputIssue):
        decode_output(wire, other_contract)
    wrong_kind = deepcopy(wire)
    wrong_kind["items"]["grounding"]["evidence_ids"] = wire["items"]["review_output:duty"]["artifact_refs"]
    with pytest.raises(OutputIssue):
        decode_output(wrong_kind, contract)


def test_new_wire_hides_machine_envelope_and_old_wire_remains_reproducible():
    request, _ = request_for(material())
    new = wire_messages(request)[0].content
    assert '"channel"' not in new and '"contract"' not in new
    legacy, _ = request_for(material(), modern=False)
    old = wire_messages(legacy)[0].content
    assert '"channel"' in old and '"contract"' in old
    assert wire_messages(legacy)[0].content == old


def test_new_correction_inherits_wire_policy_without_changing_old_contracts():
    from edara.framework.execution.correction import _child_contract, REQUEST_PROTOCOL, PROTOCOL
    contract = contract_for_call("policy_author_method", "{}")
    modern = _child_contract(contract, "original-operation", 1, protocol=REQUEST_PROTOCOL)
    assert modern.wire_version == "schema-only/v1"
    old_parent = contract.model_copy(update={"wire_version": None})
    assert _child_contract(old_parent, "original-operation", 1, protocol=REQUEST_PROTOCOL).wire_version is None
    assert _child_contract(contract, "original-operation", 1, protocol=PROTOCOL).wire_version is None


@pytest.mark.parametrize("fault", [None, "changed_metadata", "unknown_science", "unknown_metadata"])
def test_old_envelope_echo_must_match_each_supplied_machine_member(fault):
    request, contract = request_for(material(), modern=False)
    raw = opinion()
    raw["channel"] = request["output_channel"]
    raw["contract"] = {key: request["output_contract"][key] for key in ("role", "representation_rules", "metadata_echoes", "max_format_repairs")}
    original = deepcopy(raw)
    if fault == "changed_metadata":
        raw["contract"]["role"] = "author"
    elif fault == "unknown_science":
        raw["new_requirement"] = "This cannot disappear"
    elif fault == "unknown_metadata":
        raw["contract"]["invented_field"] = "This was not in the request"
    recovered = recover_projection(raw, contract, request)
    if fault == 'unknown_science':
        assert recovered['payload'] == opinion()
        assert recovered['metadata']['unconsumed_fields'][0]['path'] == ['new_requirement']
        assert recovered['metadata']['unconsumed_fields'][0]['value'] == raw['new_requirement']
    elif fault:
        assert recovered is None
    else:
        assert recovered["payload"] == opinion() and raw == original
        assert recovered["metadata"]["contract"] == original["contract"]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_missing_path_segment_is_recovered_only_for_a_unique_valid_location(ambiguous):
    packet = material()
    if ambiguous:
        packet["target"]["payload"]["alternative"] = {"primary_outcome": "Another measure"}
    request, contract = request_for(packet, modern=False)
    raw = opinion()
    raw["items"]["review_output:duty"]["artifact_refs"] = ["packet:/target/payload/primary_outcome"]
    raw["items"]["review_output:duty"]["reason"] += " Preserve packet:/target/payload/primary_outcome in this prose."
    original = deepcopy(raw)
    value = recover_projection(raw, contract, request)
    if ambiguous:
        assert value is None
    else:
        assert value["payload"]["items"]["review_output:duty"]["artifact_refs"] == opinion()["items"]["review_output:duty"]["artifact_refs"]
        assert value["payload"]["items"]["review_output:duty"]["reason"] == raw["items"]["review_output:duty"]["reason"]
    assert raw == original


def test_saved_original_path_error_recovers_without_rebuy_or_overwriting_failure(db, monkeypatch):
    request, contract = request_for(material(), modern=False)
    raw = opinion()
    raw["items"]["review_output:duty"]["artifact_refs"] = ["packet:/target/payload/primary_outcome"]
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=canonical(raw), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind="fixture", budget_microusd=200_000):
        _job(db, "original-review")
        db.execute("UPDATE jobs SET payload=? WHERE job_id=?", (canonical({"reviewer_id": "independent-reviewer"}), "original-review"))
        db.conn.commit()
        with monkeypatch.context() as old_processor:
            old_processor.setattr("edara.framework.execution.output_projection.recover_projection", lambda *args: None)
            # Capture the historical failure before field-repair dispatch existed.
            old_processor.setattr("edara.framework.execution.shape_recovery.eligible", lambda *args: False)
            with pytest.raises(OutputIssue):
                client.complete_json(request["system"], request["user"], job_id="original-review",
                                     kind="research_reviewer", output_contract=contract)
        identity = client.last_call_id
        before = OperationService(db.conn).get(identity)
        failures = [dict(row) for row in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")]
        settlements = [dict(row) for row in db.fetchall("SELECT * FROM execution_settlements")]
        budget = RuntimeService(db.conn).budget()
        count = db.conn.total_changes
        preview = preview_recovery(db.conn, identity)
        assert preview["status"] == "ready" and db.conn.total_changes == count
        assert preview["recovery_protocol"] == "output-local-projection/v1"
        result = apply_recovery(db.conn, identity, job_id="original-review")
        assert result["result"] == opinion() and result["raw_result"] == raw
        assert apply_recovery(db.conn, identity, job_id="original-review") == result
        assert processed_receipt(db.conn, identity, job_id="original-review") == result
        assert OperationService(db.conn).get(identity)["raw"] == before["raw"]
        assert [dict(row) for row in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")] == failures
        assert [dict(row) for row in db.fetchall("SELECT * FROM execution_settlements")] == settlements
        assert RuntimeService(db.conn).budget() == budget and len(sent) == 1
