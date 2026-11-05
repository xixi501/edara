"""Offline X56 input-contract checks; no live or scientific acceptance claim."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputIssue, decode_output
from edara.framework.execution.store import digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.action_contract import legacy_question_schema
from edara.framework.policy.offers import (
    INPUT_CONTRACT, AuthorTask, OfferSelection, PolicyOffer, compile_selection, offers_from_view, reference_catalog,
)
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.selection_packet import LEGACY_PACKET_VERSION, selection_packet, saved_selection_request
from tests.framework.test_execution_operations import _job
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_audit_receipt_continuation import HistoricalAuditClient
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_selection_packet import _inline, _selected, _view
from tests.framework.test_research_versions import research, idea_request


def _public_packet(observation):
    frozen = offers_from_view(observation)
    return frozen, selection_packet(frozen, observation)


def _historical_offers(observation):
    # X55/X56 receipts predate typed resource requirements on user questions.
    # Freeze that exact old schema instead of treating today's menu as history.
    return [offer.model_copy(update={"task_schema": legacy_question_schema()})
            if offer.action == "request_user_input" else offer
            for offer in offers_from_view(observation)]


def _author_task(offer, *, motivation=True):
    refs = {kind: next(alias for alias, item in offer.catalog.items() if item["kind"] == kind)
            for kind in ("problem", "evidence", "rq")}
    task = {"problem_refs": [refs["problem"]], "evidence_refs": [refs["evidence"]],
        "change": "Form a prospective test of the bounded observation.",
        "expected_information": "Clarify the falsifiable comparison implied by the source evidence.",
        "approach": "Prespecify the contrast and its observable falsifier."}
    if motivation:
        task["motivation"] = {"claim": "The bounded observation motivates a prospective contrast.",
            "reason": "The source evidence leaves a specific unresolved comparison.", "rq_refs": [refs["rq"]]}
    return task


def _selection(offer, task):
    return OfferSelection(offer_id=offer.offer_id, reason="Use this frozen scientific task and its permitted evidence.",
                          research_task=task)


@pytest.mark.parametrize('field', ['evidence_refs', 'rq_refs'])
def test_initial_idea_schema_uses_the_same_reference_kinds_as_its_compiler(research, field):
    from jsonschema import Draft202012Validator
    observation = view(research)
    offer = next(item for item in offers_from_view(observation)
                 if item.action == 'author_artifact' and item.artifact_kind == 'idea' and not item.target_version)
    task = _author_task(offer)
    wrong = next(alias for alias, entry in offer.catalog.items() if entry['kind'] == 'problem')
    if field == 'rq_refs':
        task['motivation']['rq_refs'] = [wrong]
    else:
        task['evidence_refs'] = [wrong]
    assert not Draft202012Validator(offer.task_schema).is_valid(task)
    with pytest.raises(FrameworkError) as failure:
        compile_selection(offer, _selection(offer, task))
    assert failure.value.code == 'invalid_policy_selection'
    assert any(field in item['field_path'] for item in failure.value.diagnostics['failures'])


def test_same_named_sections_have_distinct_visible_paper_and_section_bindings(research):
    db = research[0]
    for index, title in (("alpha", "Paper Alpha"), ("beta", "Paper Beta")):
        db.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                   ("paper-" + index, title, "fixture", index + "-hash", "fixture", "fake", "parsed", now()))
        db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                   ("abstract-" + index, "paper-" + index, 1, "Abstract", "A bounded source observation.", index + "-text", now()))
    db.conn.commit()
    view(research)  # Initialize the mandate before the read-only assertion.
    before, changes = list(db.conn.iterdump()), db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        observation = snapshot(db.conn, budget_microusd=100_000)
        frozen, packet = _public_packet(observation)
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert observation["offer_contract_version"] == INPUT_CONTRACT
    assert db.conn.total_changes == changes and list(db.conn.iterdump()) == before
    visible = []
    for index, title in (("alpha", "Paper Alpha"), ("beta", "Paper Beta")):
        offer = next(item for item in frozen if item.action == "admit_evidence"
                     and item.parameters.get("section_ids") == ["abstract-" + index])
        public = next(item for item in packet["offers"] if item["offer_id"] == offer.offer_id)
        paper = packet["references"][public["target_ref"]]
        section = packet["references"][public["section_refs"][0]]
        assert paper["kind"] == "paper" and paper["label"] == title and paper["display_id"] == "paper-" + index
        assert section["kind"] == "section" and section["label"] == "Abstract"
        assert section["paper_ref"] == public["target_ref"] and section["display_id"] == "abstract-" + index
        decision = compile_selection(offer, _selection(offer, {"purpose": "Read this exact Abstract."}))
        assert decision.parameters["paper_id"] == "paper-" + index
        assert decision.parameters["section_ids"] == ["abstract-" + index]
        visible.append((public["target_ref"], public["section_refs"]))
    assert visible[0] != visible[1]


def test_execution_and_page_targets_are_distinguishable_without_hidden_parameters(research):
    db = research[0]
    for _ in range(2):
        with execution_scope(db, kind="offline-same-kind", budget_microusd=0):
            pass
    observation = view(research)
    observation = deepcopy(observation)
    observation["pagination"]["sources"].update(first_cursor="0", previous_cursor="20", next_cursor="40", limit=20)
    observation["pagination"]["evidence"].update(first_cursor="0", previous_cursor="20", next_cursor="40", limit=20)
    _, initial = _public_packet(observation)
    assert not any(item.get("target_ref") and
                   initial["references"][item["target_ref"]]["kind"] == "execution"
                   for item in initial["offers"])
    # Completed executions are historical: open their advertised directory
    # before expecting their exact detail Offers in the current menu.
    observation["pagination"]["executions"]["inspected_order"] = 0
    frozen, packet = _public_packet(observation)
    executions = [item for item in packet["offers"] if item.get("target_ref") and
                  packet["references"][item["target_ref"]]["kind"] == "execution"]
    assert len(executions) >= 2
    details = [packet["references"][item["target_ref"]] for item in executions]
    assert len({item["display_id"] for item in details}) == len(executions)
    assert all(item["status"] and item["created_at"] for item in details)
    pages = [item for item in packet["offers"] if item.get("page")]
    requested = [item for item in pages if packet["references"][item["target_ref"]]["label"] in {"sources", "evidence"}]
    assert {(packet["references"][item["target_ref"]]["label"], item["page"]["cursor"]) for item in requested} >= {
        ("sources", "20"), ("sources", "40"), ("evidence", "20"), ("evidence", "40")}
    for public in requested:
        offer = next(item for item in frozen if item.offer_id == public["offer_id"])
        assert public["page"]["collection_ref"] == public["target_ref"]
        assert public["page"]["limit"] == offer.parameters["limit"]
        decision = compile_selection(offer, _selection(offer, {"purpose": "Read this exact advertised page."}))
        assert decision.parameters["cursor"] == public["page"]["cursor"]
        assert decision.parameters["collection"] == packet["references"][public["target_ref"]]["label"]


@pytest.mark.parametrize("field,value", [("paper_id", "other-paper"), ("section_ids", ["other-section"]),
                                         ("section_refs", ["section999"]), ("page", {"cursor": "999"}),
                                         ("target_ref", "paper999")])
def test_model_written_task_cannot_override_frozen_read_targets(research, field, value):
    observation = view(research)
    frozen, packet = _public_packet(observation)
    offer = next(item for item in frozen if item.action == "admit_evidence" and item.parameters.get("section_ids"))
    selection = _selection(offer, {"purpose": "Read the original section.", field: value})
    with pytest.raises(FrameworkError) as failure:
        compile_selection(offer, selection)
    assert failure.value.code == "invalid_policy_selection"
    contract = contract_for_call("policy_selection", json.dumps(packet))
    with pytest.raises(OutputIssue):
        decode_output(selection.model_dump(mode="json"), contract)


@pytest.mark.parametrize("missing", ["absent", "null"])
def test_initial_idea_motivation_is_required_by_both_schema_and_compiler(research, missing):
    observation = view(research)
    frozen, packet = _public_packet(observation)
    offer = next(item for item in frozen if item.action == "author_artifact" and item.artifact_kind == "idea"
                 and item.operation == "create" and not item.target_version)
    assert offer.input_contract_version == INPUT_CONTRACT and "motivation" in offer.task_schema["required"]
    task = _author_task(offer, motivation=False)
    if missing == "null":
        task["motivation"] = None
    selection = _selection(offer, task)
    contract = contract_for_call("policy_selection", json.dumps(packet))
    with pytest.raises(OutputIssue):
        decode_output(selection.model_dump(mode="json"), contract)
    with pytest.raises(FrameworkError) as failure:
        compile_selection(offer, selection)
    assert failure.value.code == "invalid_policy_selection"
    valid = _selection(offer, _author_task(offer))
    assert decode_output(valid.model_dump(mode="json"), contract)["payload"] == valid.model_dump(mode="json")
    decision = compile_selection(offer, valid)
    assert decision.parameters["motivation"]["rq_ids"] == ["rq-1"]


def test_idea_revision_keeps_optional_motivation(research):
    _, service, contract = research
    current = service.create_version(idea_request(contract))
    observation = view(research)
    frozen, packet = _public_packet(observation)
    offer = next(item for item in frozen if item.action == "author_artifact" and item.operation == "revise"
                 and item.target_version == current["version_id"])
    assert "motivation" not in offer.task_schema["required"]
    selection = _selection(offer, _author_task(offer, motivation=False))
    output = contract_for_call("policy_selection", json.dumps(packet))
    assert decode_output(selection.model_dump(mode="json"), output)["payload"] == selection.model_dump(mode="json")
    decision = compile_selection(offer, selection)
    assert "motivation" not in decision.parameters and decision.target_version == current["version_id"]


def test_unmarked_historical_offer_serialization_public_catalog_and_schema_are_unchanged():
    observation = _view()
    frozen = _historical_offers(observation)
    assert digest([item.model_dump(mode="json") for item in frozen]) == "66ea13526dfb769581f9d0a378960cf015072848120da80212adf8c94827d31f"
    assert digest([item.public() for item in frozen]) == "fa4eda5bbd395b1a118fff43b1110f7d19e610a4762be749c6d930c796623bd4"
    assert digest(reference_catalog(observation)) == "1cf92d1379db39c6b7a8053f349c02050616427430ee0629bba41454064b3d6e"
    assert digest(AuthorTask.model_json_schema()) == "bb42298be0eaf40a42a745316bc21303df5bcbf30f98ee9bcb0576834d08bb92"
    for item in frozen:
        stored = item.model_dump(mode="json")
        assert "input_contract_version" not in stored
        assert PolicyOffer.model_validate(stored).model_dump(mode="json") == stored
        assert "section_refs" not in item.public() and "page" not in item.public()
    current = {**deepcopy(observation), "offer_contract_version": INPUT_CONTRACT}
    old_catalog, new_catalog = reference_catalog(observation), reference_catalog(current)
    assert all(new_catalog[alias] == value for alias, value in old_catalog.items())


@pytest.mark.parametrize("shared", [False, True])
def test_old_inline_and_x55_shared_receipts_replay_without_new_input_contract_or_calls(db, monkeypatch, shared):
    observation = _view()
    frozen = _historical_offers(observation)
    serialized = [item.model_dump(mode="json") for item in offers_from_view(observation)]
    selected = _selected(frozen)
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="offline-pre-x56-selection", budget_microusd=100_000):
        _job(db, "policy-original")
        # Construct the actual old request. Today's paged packet deliberately
        # omits the evidence Offer selected by this historical response.
        original_packet = (selection_packet(frozen, observation, version=LEGACY_PACKET_VERSION)
                           if shared else _inline(frozen, observation))
        HistoricalAuditClient(db, _profile(), budget_microusd=100_000).complete_json(
            "Original shared Policy instructions" if shared else "Original inline Policy instructions",
            json.dumps(original_packet), job_id="policy-original", kind="policy_selection")
        original = saved_selection_request(client, "policy-original")
        packet = json.loads(original["user"])
        assert packet.get("packet_version") == (LEGACY_PACKET_VERSION if shared else None)
        assert "offer_contract_version" not in packet["observation"]
        assert all("input_contract_version" not in offer for offer in packet["offers"])
        raw = [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses")]
        fees = [dict(item) for item in db.fetchall("SELECT * FROM execution_settlements")]
        assert PolicyModel(client).select(serialized, observation, job_id="policy-original").model_dump(mode="json") == selected
        operation_id = client.last_call_id
        current = {**deepcopy(observation), "offer_contract_version": INPUT_CONTRACT}
        with pytest.raises(FrameworkError) as changed:
            PolicyModel(client).select([item.model_dump(mode="json") for item in offers_from_view(current)],
                                       current, job_id="policy-original")
        assert changed.value.code == "operation_identity_conflict"
        assert saved_selection_request(client, "policy-original") == original
    with execution_scope(db, kind="offline-pre-x56-continuation", budget_microusd=0):
        _job(db, "policy-consumer")
        assert client.resume_operation(operation_id, job_id="policy-consumer") == selected
        assert PolicyModel(client).select(serialized, observation, job_id="policy-consumer").model_dump(mode="json") == selected
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses")] == raw
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_settlements")] == fees


@pytest.mark.parametrize("reason", ["A", "A bounded explanation with retained limitations. " * 50])
def test_policy_reason_matches_wire_contract_and_saved_reply_replays_unchanged(db, monkeypatch, reason):
    """A hidden consumer length rule cannot reject a published-contract-valid reply."""
    from pydantic import Field
    from edara.framework.policy import model as policy_model
    observation = _view()
    frozen = offers_from_view(observation)
    serialized = [item.model_dump(mode="json") for item in frozen]
    visible_ids = {x["offer_id"] for x in selection_packet(frozen, observation)["offers"] if x["enabled"]}
    offered = next(x for x in frozen if x.action == "inspect" and x.offer_id in visible_ids)
    selected = {"offer_id": offered.offer_id, "reason": reason,
                "research_task": {"purpose": "Inspect the frozen source content."}}
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="offline-reason-contract", budget_microusd=100_000):
        _job(db, "reason-selection")
        class OldConsumer(OfferSelection):
            reason: str = Field(min_length=3, max_length=2000)
        with monkeypatch.context() as patch:
            patch.setattr(policy_model, "OfferSelection", OldConsumer)
            with pytest.raises(OutputIssue):
                PolicyModel(client).select(serialized, observation, job_id="reason-selection")
        request = saved_selection_request(client, "reason-selection")
        reason_schema = {k: v for k, v in OfferSelection.model_json_schema()["properties"]["reason"].items() if k != "title"}
        assert all(branch["properties"]["reason"] == reason_schema for branch in request["output_contract"]["schema"]["oneOf"])
        raw = [dict(x) for x in db.fetchall("SELECT * FROM execution_raw_responses")]
        fees = [dict(x) for x in db.fetchall("SELECT * FROM execution_settlements")]
        result = PolicyModel(client).select(serialized, observation, job_id="reason-selection")
        assert result.model_dump(mode="json") == selected
        chosen = next(x for x in frozen if x.offer_id == result.offer_id)
        assert compile_selection(chosen, result).reason == reason
        assert PolicyModel(client).select(serialized, observation, job_id="reason-selection") == result
        assert saved_selection_request(client, "reason-selection") == request
        assert [dict(x) for x in db.fetchall("SELECT * FROM execution_raw_responses")] == raw
        assert [dict(x) for x in db.fetchall("SELECT * FROM execution_settlements")] == fees
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
