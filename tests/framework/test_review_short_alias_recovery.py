from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.output import preview_recovery
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_projection import EVIDENCE_ALIAS_VERSION, recover_projection
from edara.framework.execution.service import RuntimeService
from edara.framework.research import reviews
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.references import with_review_catalog
from tests.framework.test_execution_operations import _raw
from tests.framework.test_light_output_recovery import material, opinion, request_for
from tests.framework.test_research_recovery import _live_suite
from tests.framework.test_research_reviews import db, _inputs


def shorthand():
    packet = with_review_catalog(material())
    request, contract = request_for(packet)
    raw = opinion()
    raw["items"]["grounding"]["evidence_ids"] = ["e1"]
    raw["items"]["grounding"]["reason"] += " Keep e1 and the score 0.75 in this reason."
    return packet, request, contract, raw


@pytest.mark.parametrize("verdict", ["pass", "insufficient", "partial", "misaligned"])
def test_unique_short_evidence_alias_preserves_scientific_judgment(verdict):
    _, request, contract, raw = shorthand()
    raw["items"]["grounding"]["verdict"] = verdict
    raw["items"]["grounding"]["required_changes"] = [] if verdict == "pass" else ["Retain this finding."]
    before = deepcopy(raw)
    frozen = deepcopy(request)
    with pytest.raises(OutputIssue):
        decode_output(raw, contract)
    recovered = recover_projection(raw, contract, request)
    expected = deepcopy(raw)
    expected["items"]["grounding"]["evidence_ids"] = ["evidence-original"]
    assert recovered["payload"] == expected
    assert recovered["recovery_protocol"] == EVIDENCE_ALIAS_VERSION
    assert recovered["changes"][0]["frozen_alias"] in contract.reference_aliases
    assert recovered["changes"][0]["rule"] == "unique_packet_evidence_alias"
    assert raw == before and request == frozen


@pytest.mark.parametrize('verdict', ['pass', 'partial', 'insufficient', 'misaligned'])
def test_unique_short_field_alias_keeps_the_exact_finding(verdict):
    from edara.framework.execution.output_projection import FIELD_ALIAS_VERSION, _short_evidence_aliases
    packet, request, contract, raw = shorthand()
    item = raw['items']['review_output:duty']
    expected = item['artifact_refs'][0]
    alias = next(k for k, v in contract.reference_aliases.items() if v == expected)
    item['artifact_refs'] = [alias.split('-')[0]]
    item['verdict'] = verdict
    item['required_changes'] = [] if verdict == 'pass' else ['Keep the original negative finding.']
    before = deepcopy(raw)
    recovered = recover_projection(raw, contract, request)
    assert recovered['recovery_protocol'] == FIELD_ALIAS_VERSION
    actual = recovered['payload']['items']['review_output:duty']
    assert actual == {**item, 'artifact_refs': [expected]}
    assert raw == before
    historical = _short_evidence_aliases(packet, contract, request['output_contract'], field_aliases=False)
    assert alias.split('-')[0] not in historical


@pytest.mark.parametrize('suffix', ['-0000000000', '-foreign', ' ', '0'])
def test_field_shorthand_does_not_rebind_foreign_or_malformed_ids(suffix):
    _, request, contract, raw = shorthand()
    item = raw['items']['review_output:duty']
    alias = next(k for k, v in contract.reference_aliases.items() if v == item['artifact_refs'][0])
    item['artifact_refs'] = [alias.split('-')[0] + suffix]
    assert recover_projection(raw, contract, request) is None


@pytest.mark.parametrize("bad", ["e2", "e01", " e1", "e1 ", "e1-0000000000",
                                  "e1-foreign", "f1", "unknown-source"])
def test_unrecognized_or_foreign_alias_is_not_rebound(bad):
    _, request, contract, raw = shorthand()
    raw["items"]["grounding"]["evidence_ids"] = [bad]
    assert recover_projection(raw, contract, request) is None


@pytest.mark.parametrize("fault", ["no_frozen", "no_catalog", "changed_catalog",
                                   "ambiguous_catalog", "changed_contract", "wrong_role",
                                   "undeclared_field", "unknown_scientific_field"])
def test_short_alias_requires_the_original_frozen_scope(fault):
    packet, request, contract, raw = shorthand()
    if fault == "no_frozen":
        request.pop("output_contract")
    elif fault == "no_catalog":
        packet.pop("reference_catalog")
        request["user"] = json.dumps({"packet": packet})
    elif fault in {"changed_catalog", "ambiguous_catalog"}:
        key = next(key for key in packet["reference_catalog"] if key.startswith("e1-"))
        if fault == "changed_catalog":
            packet["reference_catalog"][key]["reference"] = "foreign-evidence"
        else:
            packet["reference_catalog"]["e1-0000000000"] = packet["reference_catalog"][key]
        request["user"] = json.dumps({"packet": packet})
    elif fault == "changed_contract":
        request["output_contract"]["reference_aliases"]["e1-0000000000"] = "foreign-evidence"
    elif fault == "wrong_role":
        contract = contract.model_copy(update={"role": "policy_selection"})
    elif fault == "undeclared_field":
        frozen = deepcopy(request["output_contract"])
        frozen["reference_fields"] = ["/items/*/artifact_refs/*"]
        contract = OutputContract.model_validate(frozen)
        request["output_contract"] = frozen
    else:
        raw["score"] = 0.75
    recovered = recover_projection(raw, contract, request)
    if fault == 'unknown_scientific_field':
        assert recovered['payload']['items']['grounding']['evidence_ids'] == ['evidence-original']
        assert recovered['payload']['items']['grounding']['reason'] == raw['items']['grounding']['reason']
        assert recovered['metadata']['unconsumed_fields'][0]['path'] == ['score']
        assert recovered['metadata']['unconsumed_fields'][0]['value'] == 0.75
    else:
        assert recovered is None


def test_canonical_evidence_id_that_looks_short_is_not_reinterpreted():
    value = material()
    value["evidence"] = [{"evidence_id": "aa", "claim": "First source"},
                         {"evidence_id": "e1", "claim": "Canonical e1 source"}]
    request, contract = request_for(with_review_catalog(value))
    raw = opinion()
    raw["items"]["grounding"]["evidence_ids"] = ["e1"]
    raw["items"]["review_output:duty"]["evidence_ids"] = ["e2"]
    recovered = recover_projection(raw, contract, request)
    assert recovered["payload"]["items"]["grounding"]["evidence_ids"] == ["e1"]
    assert recovered["payload"]["items"]["review_output:duty"]["evidence_ids"] == ["e1"]
    assert len(recovered["changes"]) == 1


@pytest.mark.parametrize("verdict,expected_status", [("pass", "pass"), ("insufficient", "insufficient")])
def test_saved_short_alias_votes_recover_without_sending_or_rewriting_history(db, monkeypatch, verdict, expected_status):
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        delivered = json.loads(prepared.body["messages"][-1]["content"])
        output = FakeStageClient(db, overrides={"consistency": verdict}).response(delivered)
        output["items"]["grounding"]["evidence_ids"] = ["e1"]
        return _raw(prepared, content=json.dumps(output), model=profile.model)

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="review", budget_microusd=100_000):
        reviewers = _live_suite(db)
        _, packet, binding, policy = _inputs(db, reviewers=reviewers)
        packet = with_review_catalog(packet)
        binding["packet_hash"] = reviews._sha(packet)
        policy.update(mode="live", budget_microusd=100_000)
        bundle_id = reviews.create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
        bundle = reviews.get_bundle(db.conn, bundle_id)
        with monkeypatch.context() as old:
            old.setattr("edara.framework.execution.output_projection.recover_projection", lambda *args: None)
            old.setattr("edara.framework.execution.shape_recovery.eligible", lambda *args: False)
            for reviewer in reviewers:
                reviews._perform(db, bundle, reviewer, role="reviewer")
    assert len(sent) == 3
    protected = ("calls", "execution_operations", "execution_attempts", "execution_raw_responses",
                 "execution_settlements", "research_review_attempts", "research_review_bundles")
    before = {table: [dict(row) for row in db.fetchall("SELECT * FROM " + table)] for table in protected}
    failures = [dict(row) for row in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")]
    budget = RuntimeService(db.conn).budget()
    assert len(failures) == 3

    async def forbidden(*args, **kwargs):
        pytest.fail("Saved Review recovery must not send a model request.")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", forbidden)
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    changes = db.conn.total_changes
    for call in before["calls"]:
        preview = preview_recovery(db.conn, call["call_id"])
        assert preview["status"] == "ready"
        assert preview["correction"]["status"] == "forbidden"
        assert preview["recovery_protocol"] == EVIDENCE_ALIAS_VERSION
    assert db.conn.total_changes == changes
    with execution_scope(db, kind="review_recovery", budget_microusd=0):
        result = reviews.recover_bundle(db, bundle_id)
        assert result["status"] == expected_status
        assert len(result["recovery_ids"]) == 3
    assert reviews.evaluate_bundle(db.conn, bundle_id)["status"] == expected_status
    assert {table: [dict(row) for row in db.fetchall("SELECT * FROM " + table)] for table in protected} == before
    assert [dict(row) for row in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")] == failures
    assert RuntimeService(db.conn).budget() == budget
    assert len(sent) == 3
