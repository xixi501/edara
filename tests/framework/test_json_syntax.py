"""Pure syntax proofs; no schema-guided choice or scientific approval."""
from __future__ import annotations

import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.json_syntax import (
    MAX_BOUNDARIES, MAX_CONTENT_BYTES, RULE_VERSION, recover_single_closure,
    recover_contract_closure, SHAPE_RULE_VERSION,
)


@pytest.mark.parametrize('header', ['"text"', '"text" ', '"text" stray : ', '"text "bridge":"":'])
@pytest.mark.parametrize('literal', ['"Keep the negative finding and its limits."', '"\\u4fdd\\u7559 } ] : \\"quoted\\""'])
def test_schema_owned_header_preserves_all_original_value_bytes(header,literal):
    from edara.framework.execution.json_syntax import recover_field_header
    schema={'type':'object','properties':{'items':{'type':'array','items':{'$ref':'#/$defs/check'}}},
        'required':['items'],'additionalProperties':False,
        '$defs':{'check':{'type':'object','properties':{'text':{'type':'string'},'verdict':{'enum':['negative']}},
            'required':['text','verdict'],'additionalProperties':False}}}
    content='{"items":[{"verdict":"negative",'+header+literal+'}]}'
    recovered=recover_field_header(content,schema);proof=recovered['proof']
    assert recovered['result']=={'items':[{'verdict':'negative','text':json.loads(literal)}]}
    begin,end=proof['value_span'];assert content[begin:end]==literal
    assert proof['field_path']==['items',0,'text'] and proof['value_constraints_used'] is False
    assert proof['unconsumed_text'][0]['text']==header
    assert literal in recovered['repaired_content']


@pytest.mark.parametrize('content', [
    '{"text" "discarded", "text":"keep", "verdict":"negative"}',
    '{"text" "discarded":"keep", "verdict":"negative"}',
    '{"text" true :"keep", "verdict":"negative"}',
    '{"text" 13 :"keep", "verdict":"negative"}',
    '{"foreign" "keep", "verdict":"negative"}',
    '{"text":"keep", "verdict":"negative", "verdict":"positive"}',
    '{"text" "truncated, "verdict":"negative"}',
])
def test_header_recovery_cannot_discard_competing_values_or_invent_ownership(content):
    from edara.framework.execution.json_syntax import recover_field_header
    schema={'type':'object','properties':{'text':{'type':'string'},'verdict':{'type':'string'}},
        'required':['text','verdict'],'additionalProperties':False}
    with pytest.raises(FrameworkError):recover_field_header(content,schema)


def test_header_proof_does_not_repair_or_select_scientific_enum_values():
    from edara.framework.execution.json_syntax import recover_field_header
    schema={'type':'object','properties':{'verdict':{'type':'string','enum':['accepted']}},
        'required':['verdict'],'additionalProperties':False}
    assert recover_field_header('{"verdict" "needs_revision"}',schema)['result']=={'verdict':'needs_revision'}


@pytest.mark.parametrize('value', [
    {'text': 'Keep the negative result.', 'extra': False},
    {'text': 17, 'verdict': 'negative'},
    {'text': {'nested': 'keep'}, 'verdict': 'negative'},
    {'text': 'Keep the negative result.', 'verdict': ['wrong type']},
])
def test_header_restoration_leaves_all_other_contract_defects_for_shared_correction(value):
    from edara.framework.execution.json_syntax import recover_field_header
    schema={'type':'object','properties':{'text':{'type':'string'},'verdict':{'enum':['accepted']}},
        'required':['text','verdict'],'additionalProperties':False}
    content=json.dumps(value).replace('"text":', '"text "bridge":"":')
    assert recover_field_header(content,schema)['result']==value


@pytest.mark.parametrize("content,expected,char", [
    ('{"items":[{"reason":"Keep uncertainty."],"refs":["e1"]}',
     {"items": [{"reason": "Keep uncertainty."}], "refs": ["e1"]}, "}"),
    ('{"items":[1,2}', {"items": [1, 2]}, "]"),
    (' {"a":1  ', {"a": 1}, "}"),
    ('{"note":"literal } ] and \\\"quoted\\\"", "value":-1.2300e+02',
     {"note": 'literal } ] and "quoted"', "value": -123.0}, "}"),
])
def test_unique_closure_retains_every_original_character(content, expected, char):
    recovered = recover_single_closure(content)
    proof, repaired = recovered["proof"], recovered["repaired_content"]
    assert recovered["result"] == expected and proof["char"] == char
    assert repaired == content[:proof["offset"]] + char + content[proof["offset"]:]
    assert repaired[:proof["offset"]] + repaired[proof["offset"] + 1:] == content
    assert proof["rule_version"] == RULE_VERSION and proof["structural_candidates"] == 1
    assert proof["exhaustive"] is True and proof["offset_unit"] == "unicode_codepoint"
    assert proof["original_sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert proof["repaired_sha256"] == hashlib.sha256(repaired.encode()).hexdigest()


@pytest.mark.parametrize("fence", ["```", "```json", "```JSON"])
def test_complete_fence_preserves_crlf_unicode_and_original_offsets(fence):
    content = '  ' + fence + '\r\n{"字":"保留", "n":1e-03\r\n```  '
    recovered = recover_single_closure(content)
    proof, repaired = recovered["proof"], recovered["repaired_content"]
    assert recovered["result"] == {"字": "保留", "n": 0.001}
    assert proof["wrapper"] == "json_fence"
    assert repaired == content[:proof["offset"]] + "}" + content[proof["offset"]:]
    assert "1e-03\r\n" not in repaired and "1e-03}\r\n" in repaired
    assert repaired.startswith('  ' + fence + '\r\n') and repaired.endswith('\r\n```  ')


@pytest.mark.parametrize("content", [
    '{"a":{"x":1,"b":2}',
    # Reject before the duplicate-key alternative can be discarded. Otherwise
    # moving the second x to the parent would appear to be the only repair.
    '{"a":{"x":1,"x":2}',
    '{"a":[[1,2,3]}',
])
def test_different_container_bindings_are_ambiguous_even_with_one_strict_candidate(content):
    with pytest.raises(FrameworkError) as failure:
        recover_single_closure(content)
    assert failure.value.code == "json_recovery_ambiguous"


@pytest.mark.parametrize("content", [
    '{"a":"unfinished}', '{"a":"invalid\\q"}', '{"a":}', '{"a":1 "b":2}',
    '{"a":[1,2', '{"a":tru}', '{"a":1e+}', '{"a":NaN}',
    '{"a":1,"a":2', '{"a":1e400', '[1,2',
    '```json\n{"a":1', '```python\n{"a":1\n```', '{"a":1\n```',
    'intro {"a":1', '{"a":1} trailing', '',
])
def test_missing_values_strings_other_tokens_and_nonobjects_are_ineligible(content):
    with pytest.raises(FrameworkError) as failure:
        recover_single_closure(content)
    assert failure.value.code == "json_recovery_ineligible"


@pytest.mark.parametrize("content", ['{"a":1}', '```json\n{"a":1}\n```', '[1,2]', '{"x":1,"x":2}'])
def test_complete_json_is_never_reinterpreted(content):
    with pytest.raises(FrameworkError, match="needs no missing-closure") as failure:
        recover_single_closure(content)
    assert failure.value.code == "json_recovery_ineligible"


def test_equivalent_adjacent_closures_do_not_invent_a_second_structure():
    content = '{"a":{"x":1}'
    recovered = recover_single_closure(content)
    assert recovered["result"] == {"a": {"x": 1}}
    assert recovered["proof"]["syntactic_candidates"] == 2
    assert recovered["proof"]["structural_candidates"] == 1


@pytest.mark.parametrize("content", [
    '{"text":"' + 'a' * MAX_CONTENT_BYTES + '"',
    '{"items":[' + ','.join('0' for _ in range(MAX_BOUNDARIES)) + ']',
], ids=["content_bytes", "token_boundaries"])
def test_exceeding_any_proof_resource_limit_rejects_before_accepting_candidates(content):
    with pytest.raises(FrameworkError) as failure:
        recover_single_closure(content)
    assert failure.value.code == "json_recovery_resource_limit"


def test_number_lexemes_and_array_order_remain_unchanged():
    content = '{"n":[1,1.0,1e0,-0,-0.0,9007199254740993],"strings":["b","a"]'
    result = recover_single_closure(content)
    assert result["repaired_content"] == content + "}"
    assert result["result"] == json.loads(content + "}")
    assert type(result["result"]["n"][0]) is int and type(result["result"]["n"][1]) is float
    assert result["result"]["strings"] == ["b", "a"]


def closed(properties, required=None):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            "required": list(properties) if required is None else required}


def test_frozen_field_ownership_disambiguates_without_changing_any_value():
    schema = closed({"task": closed({"reason": {"type": "string"}, "details": closed({
        "judgment": {"type": "string", "enum": ["partial", "pass"]},
        "requirements": {"type": "array", "items": {"type": "string"}}, "score": {"type": "number"}})})})
    text = '{"task":{"reason":"保留原因","details":{"judgment":"partial","requirements":["b","a"],"score":1.2300e-02}}'
    with pytest.raises(FrameworkError, match="different JSON structures"):
        recover_single_closure(text)
    restored = recover_contract_closure(text, schema)
    assert restored["repaired_content"] == text + "}"
    assert restored["result"] == json.loads(text + "}")
    proof = restored["proof"]
    assert proof["rule_version"] == SHAPE_RULE_VERSION and proof["structural_candidates"] == 1
    assert proof["syntax_structures"] > 1 and not proof["value_constraints_used"]
    assert len(proof["equivalent_insertions"]) == 3
    assert proof["rejected_insertions"] and proof["schema_sha256"]


def test_semantic_value_constraints_cannot_choose_between_field_owners():
    schema = closed({"a": closed({"x": {"type": "number"}, "b": {"type": "number", "maximum": 0}}, ["x"]),
                     "b": {"type": "number", "const": 2}}, ["a"])
    with pytest.raises(FrameworkError) as failure:
        recover_contract_closure('{"a":{"x":1,"b":2}', schema)
    assert failure.value.code == "json_recovery_ambiguous"


def test_duplicate_key_alternative_cannot_be_discarded_to_find_a_repair():
    schema = closed({"a": closed({"x": {"type": "integer"}}), "x": {"type": "integer"}}, ["a"])
    with pytest.raises(FrameworkError) as failure:
        recover_contract_closure('{"a":{"x":1,"x":2}', schema)
    assert failure.value.code == "json_recovery_ambiguous"


def test_oneof_shape_relaxation_retains_local_reference_locations():
    shape = closed({"a": {"$ref": "#/oneOf/0/$defs/body"}})
    shape["$defs"] = {"body": closed({"x": {"type": "number"}, "b": {"type": "number"}})}
    other = json.loads(json.dumps(shape))
    # Only scalar discriminators differ; they must not influence ownership.
    shape["properties"]["tag"] = {"const": "first"}
    other["properties"]["tag"] = {"const": "second"}
    schema = {"oneOf": [shape, other]}
    recovered = recover_contract_closure('{"tag":"first","a":{"x":1,"b":2}', schema)
    assert recovered["result"]["a"] == {"x": 1, "b": 2}


@pytest.mark.parametrize("content", ['{"a":{"x":"missing}', '{"a":{"x":}', '{"a":{"x":1,"unknown":"claim"}'])
def test_contract_recovery_cannot_invent_values_or_discard_unknown_fields(content):
    with pytest.raises(FrameworkError):
        recover_contract_closure(content, closed({"a": closed({"x": {"type": "integer"}})}))


def test_contract_recovery_restores_two_adjacent_missing_closers():
    recovered = recover_contract_closure(
        '{"a":{"x":1', closed({"a": closed({"x": {"type": "integer"}})})
    )
    assert recovered["repaired_content"] == '{"a":{"x":1}}'
    assert recovered["result"] == {"a": {"x": 1}}
    assert recovered["proof"]["chars"] == "}}"
    assert recovered["proof"]["minimal_edit_count"] == 2


def test_conditional_schema_projects_structure_without_using_its_value_constraints():
    schema = closed({"a": {"type": "object"}})
    schema["if"] = {"properties": {"verdict": {"const": "pass"}}}
    first = recover_contract_closure('{"a":{"x":1,"b":2}', schema)
    other = json.loads(json.dumps(schema))
    other["if"]["properties"]["verdict"]["const"] = "fail"
    second = recover_contract_closure('{"a":{"x":1,"b":2}', other)
    assert first["repaired_content"] == second["repaired_content"] == '{"a":{"x":1,"b":2}}'
    assert first["proof"]["value_constraints_used"] is False


def test_schema_resource_rebasing_cannot_change_field_ownership():
    schema = closed({"a": closed({"x": {"type":"integer"}, "b": {"type":"integer"}})})
    schema["properties"]["a"]["$id"] = "nested-resource"
    with pytest.raises(FrameworkError, match="unsupported structural"):
        recover_contract_closure('{"a":{"x":1,"b":2}', schema)



def test_redundant_closures_prove_one_minimal_tree_and_preserve_other_bytes():
    from edara.framework.execution.json_syntax import recover_redundant_closures, REDUNDANT_RULE_VERSION
    content = '  ```json\r\n{"items":[{"verdict":"insufficient","reason":"保留 } ]","score":1.2300e-02}},' \
              '{"verdict":"supports","reason":"bounded","score":-0.0}}]}\r\n```  '
    restored = recover_redundant_closures(content)
    proof = restored['proof']
    offsets = {item['offset'] for item in proof['edits']}
    assert proof['rule_version']==REDUNDANT_RULE_VERSION and proof['minimal_edit_count']==2
    assert proof['structural_candidates']==1 and proof['exhaustive'] and not proof['value_constraints_used']
    assert restored['repaired_content']==''.join(char for i,char in enumerate(content) if i not in offsets)
    assert all(content[i] in '}]' for i in offsets)
    assert '1.2300e-02' in restored['repaired_content'] and '-0.0' in restored['repaired_content']
    assert [x['verdict'] for x in restored['result']['items']]==['insufficient','supports']
    assert restored['result']['items'][0]['reason']=='保留 } ]'
    assert proof['original_sha256']==hashlib.sha256(content.encode()).hexdigest()


@pytest.mark.parametrize('content',[
    '{"a":[[1],2],3]}', '{"a":1,"a":2}}', '{"a":NaN}}', '{"a":"unfinished}}',
    '{"a":1}}}}', '{"a":1}', '{"a":1]'])
def test_redundant_closures_reject_ambiguity_changed_values_and_outside_bound(content):
    from edara.framework.execution.json_syntax import recover_redundant_closures
    with pytest.raises(FrameworkError):
        recover_redundant_closures(content)


def test_redundant_closures_exhaust_resource_checks_before_accepting(monkeypatch):
    from edara.framework.execution import json_syntax
    monkeypatch.setattr(json_syntax,'MAX_CLOSER_CANDIDATES',1)
    with pytest.raises(FrameworkError) as error:
        json_syntax.recover_redundant_closures('{"items":[{"a":1}}, {"b":2}}]}')
    assert error.value.code=='json_recovery_resource_limit'


@pytest.mark.parametrize('content,expected', [
    ('{"x":{"v":[false,null]},"x":{"v":[false,null]}}', {'x': {'v': [False, None]}}),
    ('{"x":1,"x":1,"x":1}', {'x': 1}),
    ('{"x":{},"x":{}}', {'x': {}}),
])
def test_identical_member_interpretation_keeps_values_and_paths(content, expected):
    from edara.framework.execution.json_syntax import recover_identical_members
    recovered=recover_identical_members(content)
    assert recovered['result']==expected
    assert recovered['proof']['duplicate_members'][0]['path']==['x']
    assert recovered['proof']['original_sha256']==hashlib.sha256(content.encode()).hexdigest()


@pytest.mark.parametrize('content', ['{"x":true,"x":1}', '{"x":1,"x":1.0}',
    '{"x":[1,2],"x":[2,1]}', '{"x":NaN,"x":NaN}', '{"x":1e999,"x":1e999}',
    '{"x":1,"x":1', '[{"x":1,"x":1}]', '{"x":1}', 'prefix {"x":1,"x":1}'])
def test_identical_member_interpretation_cannot_choose_conflicting_or_partial_objects(content):
    from edara.framework.execution.json_syntax import recover_identical_members
    with pytest.raises(FrameworkError):recover_identical_members(content)


def test_empty_object_key_member_is_unambiguously_repaired():
    from edara.framework.execution.json_syntax import (
        EMPTY_KEY_RULE_VERSION, recover_empty_key_array_member,
    )
    content = ('{"assessments":[{"evidence_id":"a","reason":"ok"},'
               '"":{"evidence_id":"b"},"evidence_id":"b","reason":"ok"}]}')
    recovered = recover_empty_key_array_member(content)
    assert recovered["result"]["assessments"][1] == {"evidence_id":"b", "reason":"ok"}
    assert recovered["proof"]["rule_version"] == EMPTY_KEY_RULE_VERSION
    assert recovered["proof"]["syntactic_candidates"] == 1
    assert recovered["proof"]["exhaustive"] is True
    assert '""' not in recovered["repaired_content"]
    with pytest.raises(FrameworkError, match="Complete JSON"):
        recover_empty_key_array_member('{"assessments":[]}')
    with pytest.raises(FrameworkError, match="empty-key"):
        recover_empty_key_array_member(
            '{"items":["":{"evidence_id":"a"},"evidence_id":"b","reason":"different"]}')


def test_literal_syntax_recovers_replace_concat_and_trailing_comma():
    from edara.framework.execution.json_syntax import (
        LITERAL_SYNTAX_RULE_VERSION, recover_literal_syntax,
    )
    content = (
        '```json\n'
        '{\n'
        '  "artifact_refs": ["f113-a6e4e104d3", "f123-a6e4e124d3".replace("e124d3", "e104d3"), "f125-a6e4e104d3",],\n'
        '  "chained": "abc-123".replace("abc", "xyz").replace("123", "456"),\n'
        '  "joined": "prefix-" + "suffix",\n'
        '  "LiteralCommaInsideString": "keep, ] as-is",\n'
        '}\n'
        '```'
    )
    recovered = recover_literal_syntax(content)
    assert recovered["result"] == {
        "artifact_refs": ["f113-a6e4e104d3", "f123-a6e4e104d3", "f125-a6e4e104d3"],
        "chained": "xyz-456",
        "joined": "prefix-suffix",
        "LiteralCommaInsideString": "keep, ] as-is",
    }
    assert recovered["proof"]["rule_version"] == LITERAL_SYNTAX_RULE_VERSION
    assert recovered["proof"]["edit_count"] == 6
    assert recovered["proof"]["scientific_content_equal"] is True


@pytest.mark.parametrize("content", [
    '{"a": "abab".replace("ab", "cd")}',
    '{"a": "abc".replace("xyz", "q")}',
    '{"a": "abc".replace("", "q")}',
    '{"a": "abc".replace("a", 123)}',
    '{"a": [,]}',
    '{"a": [1,,2]}',
    '{"a": 1,,}',
    '{"a": 1}',
    '[{"a": "x".replace("x", "y")}]',
])
def test_literal_syntax_rejects_ambiguous_replace_empty_commas_or_valid_json(content):
    from edara.framework.execution.json_syntax import recover_literal_syntax
    with pytest.raises(FrameworkError):
        recover_literal_syntax(content)


def test_composed_syntax_recovers_redundant_closure_with_identical_duplicates():
    from edara.framework.execution.json_syntax import (
        COMPOSED_RULE_VERSION, IDENTICAL_RULE_VERSION, recover_composed_syntax,
    )
    content = (
        '{"offer_id": "o1", "research_task": '
        '{"change": "test regime shift", "change": "test regime shift", "evidence_refs": ["e1"]}}}'
    )
    recovered = recover_composed_syntax(content)
    assert recovered["result"] == {
        "offer_id": "o1",
        "research_task": {"change": "test regime shift", "evidence_refs": ["e1"]},
    }
    assert recovered["proof"]["rule_version"] == COMPOSED_RULE_VERSION
    assert IDENTICAL_RULE_VERSION in recovered["proof"]["stage_rules"]
    assert recovered["proof"]["scientific_content_equal"] is True

    conflicting = '{"offer_id": "o1", "research_task": {"change": "a", "change": "b"}}}'
    with pytest.raises(FrameworkError) as err:
        recover_composed_syntax(conflicting)
    assert err.value.code == "json_recovery_ambiguous"


def test_composed_syntax_recovers_fenced_notes_literal_and_identical_duplicates():
    from edara.framework.execution.json_syntax import (
        COMPOSED_RULE_VERSION, FENCED_RULE_VERSION, LITERAL_SYNTAX_RULE_VERSION, recover_composed_syntax,
    )
    content = (
        "Summary note:\n```json\n"
        '{"id": "x1".replace("1", "2"), "id": "x2", "items": [1,],}\n'
        "```\nEnd of review."
    )
    recovered = recover_composed_syntax(content)
    assert recovered["result"] == {"id": "x2", "items": [1]}
    assert recovered["proof"]["rule_version"] == COMPOSED_RULE_VERSION
    assert recovered["proof"]["stage_rules"][:2] == [FENCED_RULE_VERSION, LITERAL_SYNTAX_RULE_VERSION]
    assert len(recovered["proof"]["unconsumed_text"]) == 2

    with pytest.raises(FrameworkError):
        recover_composed_syntax('Notes {"extra": 1}\n```json\n{"id": "x"}\n```')
    with pytest.raises(FrameworkError):
        recover_composed_syntax('{"a": 1}')
