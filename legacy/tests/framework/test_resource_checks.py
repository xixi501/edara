import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.resources.checks import check_json_resource


SCHEMA = {"type": "object", "required": ["observations"], "additionalProperties": False,
          "properties": {"observations": {"type": "array", "minItems": 1,
                                           "items": {"type": "number"}}}}


def check(raw, **kwargs):
    return check_json_resource(raw, hashlib.sha256(raw).hexdigest(), visibility="executor",
                               consumer="executor", schema=SCHEMA, purpose="study", **kwargs)


def test_checked_bytes_and_purpose_are_explicit():
    receipt = check(b'{"observations":[1,2]}')
    assert receipt["ready"] and receipt["purpose"] == "study"
    assert receipt["scientific_validity"] == "not_assessed"


@pytest.mark.parametrize("raw", [b'{"observations":[true]}', b'{"observations":[NaN]}',
                                 b'{"observations":[]}', b'{"observations":[1],"truth":2}',
                                 b'{"observations":[1],"observations":[2]}', b'{"observations":[1e999]}', b'{}'])
def test_invalid_shape_and_hidden_extra_fields(raw):
    with pytest.raises(FrameworkError):
        check(raw)


def test_truth_access_and_hash_fail_before_parsing():
    with pytest.raises(FrameworkError, match="visibility"):
        check_json_resource(b'broken', "bad", visibility="evaluator", consumer="executor",
                            schema=SCHEMA, purpose="study")
    with pytest.raises(FrameworkError, match="frozen hash"):
        check_json_resource(b'broken', "bad", visibility="executor", consumer="executor",
                            schema=SCHEMA, purpose="study")


def test_unsupported_constraint_is_not_silently_ignored():
    raw = b'{"observations":[1]}'
    with pytest.raises(FrameworkError, match="unsupported"):
        check_json_resource(raw, hashlib.sha256(raw).hexdigest(), visibility="executor", consumer="executor",
                            schema={**SCHEMA, "patternProperties": {}}, purpose="study")
