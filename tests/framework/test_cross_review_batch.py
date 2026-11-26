"""Cross-review batch output contract checks against execution.output_catalog.batch_schema."""
from __future__ import annotations

from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import (
    CROSS_REVIEW_BATCH_PROTOCOL,
    CROSS_REVIEW_MAX_ITEMS,
    batch_schema,
)


def _packet(edge_ids: tuple[str, ...] = ("edge-1", "edge-2"), *, need_id: str = "e1") -> dict:
    target = {"need_id": need_id, "claim": "Test target mechanism"}
    return {
        "protocol": CROSS_REVIEW_BATCH_PROTOCOL,
        "items": {
            eid: {
                "packet_id": f"pkt-{eid}",
                "target_kind": "cross_relation",
                "topic": "Cross review topic",
                "scope_statement": "Only supplied questions",
                "primary_questions": [],
                "supporting_questions": [],
                "allowed_rq_ids": [],
                "artifact": {
                    "relation": {"edge_id": eid, "kind": "supports"},
                    "evidence_target": dict(target),
                },
            }
            for eid in edge_ids
        },
    }


def _verdict() -> dict:
    return {
        "verdict": "accepted_with_limits",
        "reason": "Bounded fixture judgment.",
        "scores": {},
        "findings": [],
    }


def test_batch_contract_validates_keyed_items_and_rejects_foreign_identity():
    packet = _packet(("edge-1", "edge-2"))
    schema = batch_schema(packet)
    validator = Draft202012Validator(schema)
    assert validator.is_valid({"assessments": {"edge-1": _verdict(), "edge-2": _verdict()}})
    assert not validator.is_valid({"assessments": {"edge-1": _verdict(), "foreign": _verdict()}})
    assert not validator.is_valid({"assessments": {"edge-1": _verdict()}})


def test_batch_contract_rejects_mixed_target_mismatch_id_and_oversize():
    mixed = _packet(("edge-1", "edge-2"))
    mixed["items"]["edge-2"]["artifact"]["evidence_target"]["need_id"] = "foreign-target"
    with pytest.raises(FrameworkError) as err_mix:
        batch_schema(mixed)
    assert err_mix.value.code == "cross_review_input_invalid"

    mismatch = _packet(("edge-1",))
    mismatch["items"]["edge-1"]["artifact"]["relation"]["edge_id"] = "other-edge"
    with pytest.raises(FrameworkError) as err_id:
        batch_schema(mismatch)
    assert err_id.value.code == "cross_review_input_invalid"

    too_many = _packet(tuple(f"e-{i}" for i in range(CROSS_REVIEW_MAX_ITEMS + 1)))
    with pytest.raises(FrameworkError) as err_max:
        batch_schema(too_many)
    assert err_max.value.code == "cross_review_input_invalid"
