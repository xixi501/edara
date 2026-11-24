from copy import deepcopy

import pytest
from pydantic import ValidationError

from edara.framework.execution.output_contract import (
    OutputContract, OutputIssue, decode_output, format_candidate, payload_snapshot, strict_equal,
)


def _contract(schema=None, **kwargs):
    return OutputContract(role="independent_review", schema=schema or {
        "type": "object", "properties": {"verdict": {"enum": ["accept", "reject"]},
                                          "references": {"type": "array", "items": {"type": "string"}}},
        "required": ["verdict", "references"],
    }, semantic_validator="fixture.review/v1", **kwargs)


def test_metadata_echo_and_null_recovery_preserve_science():
    contract = _contract(metadata_echoes={"protocol": "review/v1"})
    raw = {"verdict": "reject", "references": ["ref-2", "ref-1"],
           "protocol": "review/v1", "risk_note": None}
    before = deepcopy(raw)
    result = decode_output(raw, contract)
    assert result["payload"] == {"verdict": "reject", "references": ["ref-2", "ref-1"]}
    assert result["metadata"] == {"protocol": "review/v1"}
    assert [item["rule"] for item in result["changes"]] == ["metadata_echo", "unknown_top_level_null"]
    assert "additionalProperties" in result["original_error"]
    assert strict_equal(raw, before)
    assert contract.semantic_validator == "fixture.review/v1"


@pytest.mark.parametrize("extra", [{"risk_note": "material concern"}, {"unexpected": []},
                                  {"protocol": "different"}, {"protocol": None}])
def test_nonempty_unknown_and_mismatched_metadata_block(extra):
    raw = {"verdict": "reject", "references": [], **extra}
    with pytest.raises(OutputIssue) as captured:
        decode_output(raw, _contract(metadata_echoes={"protocol": "review/v1"}))
    assert captured.value.code == "output_contract_blocked"
    assert captured.value.diagnostics["original_error"]
    assert format_candidate(raw, _contract(metadata_echoes={"protocol": "review/v1"})) is None


def test_declared_scientific_metadata_name_is_never_separated():
    contract = _contract({"type": "object", "properties": {"protocol": {"type": "string"}},
                          "required": ["protocol"]}, metadata_echoes={"protocol": "echo"})
    result = decode_output({"protocol": "scientific-content"}, contract)
    assert result["payload"] == {"protocol": "scientific-content"}
    assert result["metadata"] == {} and result["changes"] == []


def test_schema_and_metadata_are_frozen_copies_and_serialize_with_alias():
    schema = {"type": "object", "properties": {"x": {"enum": [1, 2]}}}
    metadata = {"protocol": {"version": 1}}
    contract = _contract(schema, metadata_echoes=metadata)
    schema["properties"]["x"]["enum"].append(3)
    metadata["protocol"]["version"] = 2
    assert contract.output_schema["properties"]["x"]["enum"] == [1, 2]
    with pytest.raises(TypeError):
        contract.output_schema["properties"]["x"]["enum"].append(3)
    with pytest.raises(TypeError):
        contract.metadata_echoes["protocol"]["version"] = 2
    saved = contract.model_dump(mode="json", by_alias=True)
    assert saved["schema"]["additionalProperties"] is False
    assert OutputContract.model_validate(saved) == contract


def test_singleton_array_is_opt_in_local_and_records_exact_change():
    raw = {"verdict": "reject", "references": "ref-1"}
    with pytest.raises(OutputIssue):
        decode_output(raw, _contract())
    contract = _contract(representation_rules=("singleton_array",))
    candidate = format_candidate(raw, contract)
    assert candidate["expected_payload"] == {"verdict": "reject", "references": ["ref-1"]}
    assert candidate["changes"] == [{"rule": "singleton_array", "path": ["references"],
                                      "before": "ref-1", "after": ["ref-1"]}]
    assert decode_output(raw, contract)["payload"] == candidate["expected_payload"]
    assert raw["references"] == "ref-1"
    assert format_candidate(raw, _contract(representation_rules=("singleton_array",), max_format_repairs=0)) is None


@pytest.mark.parametrize("raw", [{"references": "ref-1"},
                                 {"verdict": "accept", "references": 1},
                                 {"verdict": "accept", "references": "ref-1", "extra": "reject"},
                                 {"verdict": "REJECT", "references": "ref-1"}])
def test_format_candidates_do_not_repair_missing_fields_or_scientific_content(raw):
    contract = _contract(representation_rules=("singleton_array",))
    assert format_candidate(raw, contract) is None
    with pytest.raises(OutputIssue):
        decode_output(raw, contract)


def test_mixed_references_are_not_split_or_rewritten():
    contract = _contract({"type": "object", "properties": {"references": {
        "type": "array", "items": {"type": "string", "pattern": "^ref-[0-9]+$"}}},
        "required": ["references"]}, representation_rules=("singleton_array",))
    assert format_candidate({"references": "ref-1, ref-2"}, contract) is None


@pytest.mark.parametrize("left,right", [(True, 1), (1, 1.0), (["a", "b"], ["b", "a"]),
                                        ({"a": None}, {}), ("Reject", "reject")])
def test_strict_scientific_equality_rejects_coercion_deletion_and_reordering(left, right):
    assert not strict_equal(left, right)
    assert payload_snapshot(left) != payload_snapshot(right)


def test_object_key_order_and_frozen_contract_containers_are_not_scientific_changes():
    left, right = {"a": 1, "b": [2, 3]}, {"b": [2, 3], "a": 1}
    assert strict_equal(left, right)
    assert payload_snapshot(left) == payload_snapshot(right)
    contract = _contract(metadata_echoes={"echo": left})
    assert strict_equal(contract.metadata_echoes["echo"], right)


def test_unconstrained_and_const_object_fields_are_never_metadata_or_null_recovery():
    for schema in ({"const": {"x": None}}, {"properties": {"map": {"type": "object", "additionalProperties": True}}}):
        raw = {"x": None} if "const" in schema else {"map": {"x": None}}
        result = decode_output(raw, _contract(schema, metadata_echoes={"x": None}))
        assert result["payload"] == raw
        assert result["metadata"] == {} and result["changes"] == []


def test_defs_refs_unions_tuple_limits_and_nested_unknown_fields():
    contract = _contract({"type": "object", "$defs": {"Entry": {"type": "object", "properties": {
        "value": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]},
        "pair": {"type": "array", "prefixItems": [{"const": "x"}, {"type": "number", "exclusiveMaximum": 4}],
                 "minItems": 2, "maxItems": 2}}, "required": ["value", "pair"]}},
        "properties": {"entry": {"$ref": "#/$defs/Entry"},
                       "label": {"oneOf": [{"const": "a"}, {"const": "b"}]},
                       "map": {"type": "object", "additionalProperties": {"type": "integer"}}},
        "required": ["entry", "label", "map"]})
    raw = {"entry": {"value": None, "pair": ["x", 3]}, "label": "a", "map": {"k": 2}}
    assert decode_output(raw, contract)["payload"] == raw
    for invalid in ({**raw, "label": "c"}, {**raw, "map": {"k": "2"}},
                    {**raw, "entry": {"value": 0, "pair": ["x", 3]}},
                    {**raw, "entry": {"value": 1, "pair": ["x", 4]}},
                    {**raw, "entry": {**raw["entry"], "hidden": None}}):
        with pytest.raises(OutputIssue):
            decode_output(invalid, contract)
    # Nested unknown null fields must still be visible to unknown_fields/shape_recovery
    # (only top-level unknown nulls are stripped by unknown_top_level_null).
    from edara.framework.execution.output_diagnostics import unknown_fields
    from edara.framework.execution.shape_recovery import specification
    nested_null = {**raw, "entry": {**raw["entry"], "hidden": None}}
    assert unknown_fields(nested_null, contract.output_schema) == [(["entry", "hidden"], None)]
    assert any(spec["field"] == "/entry/hidden" and spec["operation"] == "remove"
               for spec in specification(nested_null, contract))


def test_conditional_constraints_are_enforced_and_scientific_fields_remain_payload():
    contract = _contract({"type": "object", "properties": {"kind": {"enum": ["a", "b"]},
        "value": {"type": "integer"}}, "required": ["kind", "value"],
        "if": {"properties": {"kind": {"const": "a"}}},
        "then": {"properties": {"value": {"minimum": 2}}},
        "else": {"properties": {"value": {"maximum": 1}}}}, metadata_echoes={"value": 2})
    assert decode_output({"kind": "b", "value": 1}, contract)["metadata"] == {}
    with pytest.raises(OutputIssue):
        decode_output({"kind": "b", "value": 2}, contract)


@pytest.mark.parametrize("schema", [{"type": "object", "$ref": "https://example.invalid/schema"},
                                    {"type": "object", "$ref": "#/missing"},
                                    {"type": "object", "$dynamicRef": "https://example.invalid/schema"},
                                    {"type": "object", "misspelledConstraint": True},
                                    {"type": "object", "properties": {"x": {"type": "string", "format": "unknown"}}},
                                    {"type": "object", "$schema": "http://json-schema.org/draft-07/schema#"}])
def test_unsupported_schemas_and_external_refs_are_rejected_before_use(schema):
    with pytest.raises((ValueError, ValidationError)):
        _contract(schema)


@pytest.mark.parametrize("raw", [[], {"x": float("nan")}, {"x": (1, 2)}, {1: "value"}])
def test_non_json_python_values_fail_closed(raw):
    with pytest.raises(OutputIssue) as captured:
        decode_output(raw, _contract())
    assert captured.value.diagnostics["classification"] == "json"


def test_diagnostics_preserve_local_attempts_and_reconstruct():
    with pytest.raises(OutputIssue) as captured:
        decode_output({"verdict": "reject", "unused": None}, _contract())
    diagnostics = captured.value.diagnostics
    assert diagnostics["recovery_attempts"][0]["changes"][0]["rule"] == "unknown_top_level_null"
    assert "references" in diagnostics["final_reason"]
    restored = OutputIssue(str(captured.value), **diagnostics)
    assert restored.code == "output_contract_blocked" and restored.diagnostics == diagnostics
