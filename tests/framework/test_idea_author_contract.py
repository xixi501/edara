"""Formal Idea evidence requirements and unchanged original author receipts."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.output_repair import format_output
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p2.models import P2IdeaDraft
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.author_contract import IDEA_AUTHOR_CONTRACT, idea_output_schema, validate_idea_evidence
from edara.framework.policy.authoring import AUTHOR_SYSTEM, author_payload
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.execution.store import canonical, digest
from edara.framework.research.service import scientific_payload
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_actions import configured, decision
from tests.framework.test_policy_audit_receipt_continuation import HistoricalAuditClient
from tests.framework.test_research_versions import research
from tests.framework.test_policy_authoring import HistoricalV1Client


def _setup(research):
    db, _, contract, _, mandate, _, dispatcher = configured(research)
    command = decision(contract, mandate).model_copy(update={"command_protocol": "research/offers-v2"})
    packet = ResearchActions(dispatcher, db)._author_packet(command.model_dump(mode="json"))
    return db, packet


def _idea(packet):
    return {"title": "A bounded prospective contrast", "gap_id": packet["materials"][0]["id"],
            "operator": "measurement", "mechanism": "Measure the specified contrast under declared conditions.",
            "prediction": "The declared contrast would change the measured outcome.",
            "falsifier": "The observed outcome does not change under that contrast.",
            "evidence_ids": [packet["evidence"][0]["evidence_id"]], "rq_ids": ["rq-1"]}


def _mock(monkeypatch, response):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(response), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return sent


def _slot(db, packet):
    return start_job(db, kind="policy_author_idea", phase="p2", payload={"packet": packet},
                     action_budget_microusd=100_000, reuse_terminal=True)


def _proof_state(db):
    return {table: [dict(row) for row in db.fetchall("SELECT * FROM " + table + " ORDER BY rowid")]
            for table in ("calls", "execution_operations", "execution_attempts", "execution_raw_responses", "execution_processing")}


def test_author_packet_effective_contract_and_actual_quote_use_the_same_evidence_rule(research, monkeypatch):
    db, packet = _setup(research)
    assert packet["author_contract_version"] == IDEA_AUTHOR_CONTRACT
    schema = packet["output_schema"]
    assert "evidence_ids" in schema["required"]
    assert schema["properties"]["evidence_ids"] == {"type": "array", "minItems": 1,
                                                    "items": {"type": "string", "enum": ["e1", "e2"]}}
    user = json.dumps(packet, ensure_ascii=False, sort_keys=True)
    contract = contract_for_call("policy_author_idea", user)
    assert contract.output_schema == schema
    response = {**_idea(packet), "author_contract_version": IDEA_AUTHOR_CONTRACT}
    sent = _mock(monkeypatch, response)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    quote = client.prepare_json(AUTHOR_SYSTEM, user, kind="policy_author_idea")
    with execution_scope(db, kind="idea-contract-fixture", budget_microusd=100_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        job = _slot(db, packet)
        with job_scope(db, job):
            value = author_payload(db, client, packet, job_id=job, kind="idea")
    assert value["evidence_ids"] == ["e1"] and "author_contract_version" not in value
    assert len(sent) == 1 and sent[0].request_fingerprint == quote.request_fingerprint
    assert sent[0].quote == quote.quote
    operation = OperationService(db.conn).get(client.last_call_id)
    assert operation["request"]["output_contract"]["schema"] == schema
    assert json.loads(operation["request"]["user"])["output_schema"] == schema
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 0


@pytest.mark.parametrize("defect", ["missing", "empty", "outside"])
def test_invalid_idea_citations_block_at_common_output_boundary_and_cannot_buy_rewrite(research, monkeypatch, defect):
    """An original v1 contract never acquires today's draft-correction authority."""
    db, packet = _setup(research)
    response = _idea(packet)
    if defect == "missing":
        response.pop("evidence_ids")
    else:
        response["evidence_ids"] = [] if defect == "empty" else ["not-in-packet"]
    sent = _mock(monkeypatch, response)
    client = HistoricalV1Client(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="idea-contract-fixture", budget_microusd=100_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        job = _slot(db, packet)
        with job_scope(db, job):
            with pytest.raises(OutputIssue):
                author_payload(db, client, packet, job_id=job, kind="idea")
            assert client.last_raw_result == response
            before = _proof_state(db)
            money = RuntimeService(db.conn).budget()
            with pytest.raises(OutputIssue):
                format_output(client, client.last_call_id, job_id=job)
            assert _proof_state(db) == before and RuntimeService(db.conn).budget() == money
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind IN ('author_format_repair','output_format_repair')")["n"] == 0
    assert db.fetchone("SELECT status FROM execution_processing WHERE processor_version LIKE 'structured-output-processing/%'")["status"] == "invalid"


@pytest.mark.parametrize("marker", [None, "unknown-author/v99"])
def test_new_author_marker_cannot_silently_fall_back_to_unbound_schema(research, marker):
    _, packet = _setup(research)
    if marker is None:
        packet.pop("author_contract_version")
    else:
        packet["author_contract_version"] = marker
    with pytest.raises(FrameworkError, match="explicit supported author contract"):
        contract_for_call("policy_author_idea", json.dumps(packet))


def test_empty_packet_blocks_before_sending_and_legacy_p2_model_is_unchanged(research):
    _, packet = _setup(research)
    response = _idea(packet)
    response.pop("evidence_ids")
    assert P2IdeaDraft.model_validate(response).evidence_ids == ()
    with pytest.raises(FrameworkError) as failure:
        validate_idea_evidence(response, packet)
    assert failure.value.code == "body_evidence_required"
    packet["evidence"] = []
    with pytest.raises(FrameworkError) as failure:
        idea_output_schema(packet)
    assert failure.value.code == "body_evidence_required"


@pytest.mark.parametrize("legacy_contract", [True, False])
def test_original_author_raw_replays_under_its_exact_old_contract_and_rejects_scientific_substitution(research, monkeypatch, legacy_contract):
    db, packet = _setup(research)
    packet["task"]["unit_count"] = 1
    old_packet = deepcopy(packet)
    old_packet.pop("author_contract_version")
    old_packet["output_schema"] = P2IdeaDraft.model_json_schema()
    old_user = json.dumps(old_packet, ensure_ascii=False, sort_keys=True)
    old_contract = OutputContract(role="policy_author_idea", schema=old_packet["output_schema"],
                                  semantic_validator="policy_author_idea/v1")
    sent = _mock(monkeypatch, _idea(packet))
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="old-author-fixture", budget_microusd=100_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        job = _slot(db, old_packet)
        with job_scope(db, job):
            if legacy_contract:
                client.complete_json(AUTHOR_SYSTEM, old_user, job_id=job, kind="policy_author_idea", output_contract=old_contract)
            else:
                HistoricalAuditClient(db, _profile(), budget_microusd=100_000).complete_json(
                    AUTHOR_SYSTEM, old_user, job_id=job, kind="policy_author_idea")
            before, money = _proof_state(db), RuntimeService(db.conn).budget()
            monkeypatch.delenv("DEEPSEEK_API_KEY")
            value = author_payload(db, client, packet, job_id=job, kind="idea")
            assert value["evidence_ids"] == ["e1"] and len(sent) == 1
            assert _proof_state(db) == before and RuntimeService(db.conn).budget() == money
            assert OperationService(db.conn).get(client.last_call_id)["request"]["user"] == old_user
            for field in ("task", "evidence", "requirements", "evidence_order", "numeric_type"):
                changed = deepcopy(packet)
                if field == "task":
                    changed["task"]["proposed_change"] += " Different scientific comparison."
                elif field == "evidence":
                    changed["evidence"][0]["quote"] += " Different source content."
                elif field == "requirements":
                    changed["requirements"].append({"text": "A newly imposed obligation"})
                elif field == "evidence_order":
                    changed["evidence"].reverse()
                else:
                    changed["task"]["unit_count"] = 1.0
                with pytest.raises(FrameworkError) as failure:
                    author_payload(db, client, changed, job_id=job, kind="idea")
                assert failure.value.code == "operation_identity_conflict"
                assert _proof_state(db) == before and RuntimeService(db.conn).budget() == money
            assert len(sent) == 1


def test_existing_legacy_format_receipt_uses_original_packet_binding_without_rewriting_job(research, monkeypatch):
    db, packet = _setup(research)
    old_packet = deepcopy(packet)
    old_packet.pop("author_contract_version")
    old_packet["output_schema"] = P2IdeaDraft.model_json_schema()
    old_user = json.dumps(old_packet, ensure_ascii=False, sort_keys=True)
    sends = []
    async def send(prepared, profile):
        supplied = json.loads(prepared.body["messages"][-1]["content"])
        sends.append(supplied)
        output = _idea(packet) if "original_formal_content" in supplied else {"title": "Incomplete old author output"}
        return _raw(prepared, content=json.dumps(output), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    historical = HistoricalAuditClient(db, _profile(), budget_microusd=100_000)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="historical-format-fixture", budget_microusd=100_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        job = _slot(db, old_packet)
        with job_scope(db, job):
            incomplete = historical.complete_json(AUTHOR_SYSTEM, old_user, job_id=job, kind="policy_author_idea")
            original = db.fetchone("SELECT call_id FROM calls WHERE job_id=?", (job,))["call_id"]
            payload = {"binding": digest({"packet": old_packet, "kind": "idea", "author_job_id": job}),
                       "original_call_id": original, "system": "Historical captured format instructions", "packet": old_packet}
            child = start_job(db, kind="author_format_repair", phase="technical_repair", payload=payload, reuse_terminal=True)
            with job_scope(db, child):
                raw = historical.complete_json(payload["system"], canonical({"packet": old_packet,
                    "original_formal_content": canonical(incomplete), "schema_error": "historical missing fields"}),
                    job_id=child, kind="policy_author_format_repair")
                finish_job(db, child, result=scientific_payload("idea", raw))
            proof, money = _proof_state(db), RuntimeService(db.conn).budget()
            jobs = [dict(row) for row in db.fetchall("SELECT * FROM jobs ORDER BY rowid")]
            monkeypatch.delenv("DEEPSEEK_API_KEY")
            assert author_payload(db, client, packet, job_id=job, kind="idea")["evidence_ids"] == ["e1"]
            assert len(sends) == 2 and _proof_state(db) == proof
            assert [dict(row) for row in db.fetchall("SELECT * FROM jobs ORDER BY rowid")] == jobs
            assert RuntimeService(db.conn).budget() == money
