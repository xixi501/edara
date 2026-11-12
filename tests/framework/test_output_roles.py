"""Role schemas close representation without manufacturing scientific approval."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import _AUTHORS, _MODELS, contract_for_call
from edara.framework.execution.output_contract import OutputIssue, decode_output


def _sample(schema, root=None):
    """Only a schema witness, not a scientific fixture or acceptance assertion."""
    root = root or schema
    if "$ref" in schema:
        value = root
        for key in schema["$ref"][2:].split("/"):
            value = value[key]
        return _sample(value, root)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema or "oneOf" in schema:
        return _sample(schema.get("anyOf", schema.get("oneOf"))[0], root)
    kind = schema.get("type")
    if kind == "object":
        value = {key: _sample(schema["properties"][key], root) for key in schema.get("required", [])}
        for index in range(max(0, schema.get("minProperties", 0) - len(value))):
            value[f"field{index}"] = _sample(schema["additionalProperties"], root)
        return value
    if kind == "array":
        return [_sample(schema["items"], root) for _ in range(schema.get("minItems", 0))]
    if kind == "string":
        return "x" * max(1, schema.get("minLength", 1))
    if kind in {"integer", "number"}:
        return max(schema.get("minimum", 0), schema.get("exclusiveMinimum", -1) + 1)
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    return {}


@pytest.mark.parametrize("kind", [*_MODELS, *("policy_author_" + key for key in _AUTHORS),
                                  "p2_idea_revision", "implementation_verifier"])
def test_each_static_role_has_a_closed_real_schema(kind):
    packet = ({"author_contract_version": "idea-evidence/v1", "evidence": [{"evidence_id": "e1"}]}
              if kind == "policy_author_idea" else {})
    if kind == "atom_evidence_sections":
        packet = {"max_sections": 2, "sections": [{"section_id": "section-one"}]}
    if kind == "atom_evidence_relations":
        packet = {"target_atom": {"evidence_id": "target"}, "candidates": [{"evidence_id": "candidate"}]}
    if kind == "atom_evidence_screen":
        packet = {"candidates": [{"hit_id": "candidate"}]}
    if kind == "edge_critic_batch":
        packet = {"protocol": "cross-relation-review-batch/v1", "items": {"edge-one": {
            "packet_id": "fixture", "target_kind": "cross_relation", "topic": "Test",
            "scope_statement": "Only supplied questions", "primary_questions": [], "supporting_questions": [],
            "artifact": {"relation": {"edge_id": "edge-one"}, "evidence_target": {}}, "allowed_rq_ids": []}}}
    contract = contract_for_call(kind, json.dumps(packet))
    value = _sample(contract.output_schema)
    assert decode_output(value, contract)["payload"] == value
    with pytest.raises(OutputIssue):
        decode_output({**value, "unexpected_scientific_claim": "not declared"}, contract)
    field = next(iter(value), None)
    if field is not None:
        with pytest.raises(OutputIssue):
            decode_output({**value, field: None}, contract)


def _packet():
    return {"target": {"kind": "idea", "payload": {"prediction": "A prospective contrast"}},
            "evidence": [{"evidence_id": "ev-1", "claim": "Bounded source observation"}],
            "required_criteria": ["grounding", "rq:one"]}


def test_review_binding_allows_negative_vote_but_rejects_other_criteria_or_sources():
    packet = _packet()
    contract = contract_for_call("research_reviewer", json.dumps({"stage": "idea", "packet": packet}))
    item = {"verdict": "partial", "reason": "The source does not identify the contrast",
            "evidence_ids": ["ev-1"], "required_changes": ["Specify the comparison"]}
    raw = {"items": {key: deepcopy(item) for key in packet["required_criteria"]}, "carried_limits": [{
        "text": "Identify independent units before method review", "required_by": "method_to_proposal",
        "evidence_refs": ["packet:/target/payload/prediction"]}]}
    assert decode_output(raw, contract)["payload"] == raw
    for changed in ({"evidence_ids": ["ev-other"]}, {"verdict": "accepted"}, {"unknown": "claim"}):
        invalid = deepcopy(raw)
        invalid["items"]["grounding"].update(changed)
        with pytest.raises(OutputIssue):
            decode_output(invalid, contract)
    invalid = deepcopy(raw)
    invalid["items"]["other-rq"] = invalid["items"].pop("rq:one")
    with pytest.raises(OutputIssue):
        decode_output(invalid, contract)


def test_arbiter_only_receives_disputed_items_and_existing_material_refs():
    contract = contract_for_call("research_arbiter", json.dumps({"packet": _packet(), "disputed_criteria": ["rq:one"]}))
    raw = {"items": {"rq:one": {"decision": "dismissed", "reason": "The precise comparison is present",
                               "evidence_refs": ["packet:/target/payload/prediction"]}}}
    assert decode_output(raw, contract)["payload"] == raw
    raw["items"]["rq:one"]["evidence_refs"] = ["packet:/target/payload/missing"]
    with pytest.raises(OutputIssue):
        decode_output(raw, contract)


def test_idea_portfolio_reviewer_contract_binds_exact_candidate_aliases_and_pairs():
    packet = {"protocol": "idea-portfolio-review/v1", "candidates": [
        {"candidate_ref": "A", "payload": {"mechanism": "M1"}, "evidence": [{"evidence_id": "ev-a"}]},
        {"candidate_ref": "B", "payload": {"mechanism": "M2"}, "evidence": [{"evidence_id": "ev-b"}]},
    ]}
    contract = contract_for_call("research_idea_portfolio_reviewer", json.dumps(packet))
    value = _sample(contract.output_schema)
    for item, alias in zip(value['candidates'], ('A', 'B')):
        item['candidate_ref'] = alias
    value['pairings'][0].update(left_ref='A', right_ref='B')
    assert decode_output(value, contract)["payload"] == value
    assert contract.semantic_validator == "research_idea_portfolio_reviewer/v1"
    assert contract.metadata_echoes["protocol"] == "idea-portfolio-review/v1"

    invalid = deepcopy(value)
    invalid["candidates"][0]["candidate_ref"] = "C"
    with pytest.raises(OutputIssue):
        decode_output(invalid, contract)
    invalid = deepcopy(value)
    invalid["pairings"] = []
    with pytest.raises(OutputIssue):
        decode_output(invalid, contract)
    invalid = deepcopy(value)
    invalid['candidates'][1]['candidate_ref'] = 'A'
    with pytest.raises(OutputIssue):
        decode_output(invalid, contract)


def test_idea_portfolio_reviewer_contract_requires_frozen_candidate_input():
    for packet in ({}, {"candidates": []}, {"candidates": [{"candidate_ref": "A"}, {"candidate_ref": "A"}]}):
        with pytest.raises(FrameworkError, match="candidate"):
            contract_for_call("research_idea_portfolio_reviewer", json.dumps(packet))


def test_candidate_comparator_contract_binds_priority_and_related_work_references():
    packet = {"protocol": "candidate-comparison/v2", "candidates": [
        {"candidate_ref": "A", "payload": {"mechanism": "Shared mechanism"},
         "evidence": [{"evidence_id": "ev-a", "paper_id": "paper-one"}]},
        {"candidate_ref": "B", "payload": {"mechanism": "Shared mechanism"},
         "evidence": [{"evidence_id": "ev-b", "paper_id": "paper-one"}]},
    ]}
    contract = contract_for_call("research_candidate_comparator", json.dumps(packet))
    value = {
        "protocol": "candidate-comparison-result/v2", "confidence": "supported",
        "priority": [
            {"candidate_ref": "A", "rationale": "The mechanism is directly grounded.", "evidence_refs": ["ev-a"], "novelty_status": "duplicate", "contribution_refs": ["candidate:A/payload/mechanism"]},
            {"candidate_ref": "B", "rationale": "The same source describes this mechanism.", "evidence_refs": ["ev-b"], "novelty_status": "duplicate", "contribution_refs": ["candidate:B/payload/mechanism"]},
        ],
        "pairings": [{
            "left_ref": "A", "right_ref": "B", "relation": "duplicate",
            "left_work_refs": ["ev-a"], "right_work_refs": ["ev-b"],
            "reason": "Both candidates rely on the same cited contribution.",
        }],
    }
    assert decode_output(value, contract)["payload"] == value
    assert contract.semantic_validator == "research_candidate_comparator/v2"
    invalid = deepcopy(value)
    invalid["pairings"][0]["right_work_refs"] = ["ev-a"]
    with pytest.raises(OutputIssue):
        decode_output(invalid, contract)


def test_selection_task_schema_is_bound_to_selected_enabled_offer_and_local_definitions():
    schema = {"$defs": {"Reason": {"type": "string", "minLength": 4}}, "type": "object",
              "properties": {"purpose": {"$ref": "#/$defs/Reason"}}, "required": ["purpose"]}
    packet = {"offers": [{"offer_id": "offer-one", "enabled": True, "task_schema": schema},
                         {"offer_id": "offer-two", "enabled": False, "task_schema": schema}]}
    contract = contract_for_call("policy_selection", json.dumps(packet))
    raw = {"offer_id": "offer-one", "reason": "Inspect before concluding", "research_task": {"purpose": "Read the original source"}}
    assert decode_output(raw, contract)["payload"] == raw
    for invalid in ({**raw, "offer_id": "offer-two"}, {**raw, "research_task": {"purpose": "bad"}},
                    {**raw, "research_task": {"purpose": "Read source", "invented_field": 1}}):
        with pytest.raises(OutputIssue):
            decode_output(invalid, contract)


def test_large_offer_menu_reuses_identical_task_schema_without_merging_distinct_tasks():
    schema = {"type": "object", "properties": {"purpose": {"type": "string", "minLength": 4}}, "required": ["purpose"]}
    offers = [{"offer_id": f"offer-{index}", "enabled": True, "task_schema": schema} for index in range(227)]
    offers.append({"offer_id": "different", "enabled": True, "task_schema": {**schema, "required": []}})
    contract = contract_for_call("policy_selection", json.dumps({"offers": offers}))
    assert len(contract.output_schema["oneOf"]) == 2
    assert json.dumps(contract.output_schema).count('"minLength": 4') == 2
    for index in (0, 226):
        value = {"offer_id": f"offer-{index}", "reason": "Inspect", "research_task": {"purpose": "Read source"}}
        assert decode_output(value, contract)["payload"] == value


def test_audit_echo_is_metadata_and_null_recovery_does_not_change_scientific_rejection():
    packet = {"protocol": "semantic-policy-audit/v3", "output_schema": {
        "type": "object", "properties": {"verdict": {"enum": ["approve", "reject"]}}, "required": ["verdict"]}}
    contract = contract_for_call("policy_audit", json.dumps(packet))
    raw = {"verdict": "reject", "protocol": packet["protocol"], "risk_note": None}
    result = decode_output(raw, contract)
    assert result["payload"] == {"verdict": "reject"}
    assert result["metadata"] == {"protocol": packet["protocol"]}
    assert raw["risk_note"] is None
    with pytest.raises(OutputIssue):
        decode_output({**raw, "protocol": "another-protocol"}, contract)


@pytest.mark.parametrize("kind", ["topic_alignment", "experiment_alignment", "claim_alignment"])
def test_alignment_contract_preserves_negative_review_and_scope(kind):
    contract = contract_for_call(kind, json.dumps({"allowed_rq_ids": ["rq-1"]}))
    raw = {"verdict": "misaligned", "confidence": 0.9, "rq_coverage": {"rq-1": "missing"},
           "findings": [], "required_changes": ["Address the actual question"]}
    assert decode_output(raw, contract)["payload"] == raw
    raw["rq_coverage"]["outside"] = "direct"
    with pytest.raises(OutputIssue):
        decode_output(raw, contract)


def test_flat_card_is_explicit_and_missing_scientific_fields_are_not_filled():
    contract = contract_for_call("p2_experiment_card", "{}")
    raw = {"hypothesis": "Contrast", "manipulation": "Reserve policy", "primary_rq_id": "rq-1",
           "factor_names": ["reserve"], "factor_levels": {"reserve": ["none", "fixed"]},
           "condition_labels": ["none", "fixed"], "condition_levels": [{"reserve": "none"}, {"reserve": "fixed"}],
           "baseline": "none", "primary_outcome": "missed demand", "data": ["declared cases"],
           "repetitions": 2, "analysis_unit": "case", "resource_envelope": "bounded"}
    assert decode_output(raw, contract)["payload"] == raw
    raw.pop("hypothesis")
    with pytest.raises(OutputIssue):
        decode_output(raw, contract)


@pytest.mark.parametrize("kind", ["unregistered_role", "experiment_subject:one", "policy_author_format_repair"])
def test_unknown_or_undefined_scientific_output_cannot_acquire_generic_contract(kind):
    with pytest.raises(FrameworkError, match="explicit output contract"):
        contract_for_call(kind, "{}")


@pytest.mark.parametrize("extra", [None, "nonempty undeclared finding"])
def test_live_reviewer_projection_retains_unconsumed_fields_without_resampling(tmp_path, monkeypatch, extra):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.db import Database
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.reviews import get_bundle, run_bundle
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_research_recovery import _bundle, _live_suite
    db = Database(tmp_path / "research.db")
    sent = []

    async def send(prepared, profile):
        output = FakeStageClient(db).response(json.loads(prepared.body["messages"][-1]["content"]))
        output["risk_note"] = extra
        sent.append(output)
        return _raw(prepared, content=json.dumps(output))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    try:
        with execution_scope(db, kind="review", budget_microusd=500_000):
            reviewers = _live_suite(db)
            bundle = _bundle(db, reviewers)
            result = run_bundle(db, bundle, reviewers)
            assert result["status"] == "pass"
            attempts = get_bundle(db.conn, bundle)["attempts"]
            expected_calls = 3
            assert len(attempts) == expected_calls
            assert all(json.loads(item["raw_json"])["risk_note"] == extra for item in attempts)
            assert all("risk_note" not in item["result"] for item in attempts)
            if extra is not None:
                from edara.framework.execution.correction import consumed_output_receipt
                for attempt in attempts:
                    receipt = consumed_output_receipt(db.conn, attempt['call_ids'][0])
                    assert receipt['metadata']['unconsumed_fields'][0]['path'] == ['risk_note']
                    assert receipt['metadata']['unconsumed_fields'][0]['value'] == extra
            run_bundle(db, bundle, reviewers)
            assert len(sent) == expected_calls
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == expected_calls
    finally:
        db.close()
