"""Captured missing choices recover into the production Core and Policy path."""
from copy import deepcopy
import json
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution import correction as c2
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import record_semantic_failure
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, transaction
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy import research_rounds, topic_core as core
from edara.framework.policy import topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import OfferSelection
from tests.framework.test_core_item_completion import repair
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_topic_core_gate import _prepare_sources


def test_completed_items_publish_once_and_policy_advances_without_rebuying(research, monkeypatch):
    db, service, contract = research
    _prepare_sources(db)
    for identity in ("auxiliary-one", "auxiliary-two"):
        db.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",
                   (identity, identity, "fixture", "raw-" + identity, "fixture", "fake", "parsed", now()))
    db.conn.commit()
    request = make_round_request(db, service, contract, paper_ids=("p", "auxiliary-one", "auxiliary-two"))
    record = start_round(db, research_rounds.preview(db.conn, request))
    config = {**policy_config(record), "p2_model_config": _profile().model_dump(mode="json")}
    run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits(), policy_config=config)
    packet = core.action_packet(db.conn, "paper_selection")
    candidates = packet["review_packet"]["artifact"]["candidates"]
    assert len(candidates) == 3
    full = {"items": [{"candidate_id": item["candidate_id"],
                       "verdict": "accepted" if item["candidate_id"] == "carried-paper:p" else "rejected",
                       "reason": "Original source relevance judgment " + item["candidate_id"],
                       "limitations": []} for item in candidates]}
    # Omit an auxiliary source, retaining the fully read source in the original body.
    missing = next(item for item in full["items"] if item["verdict"] == "rejected")
    original = {"items": [item for item in full["items"] if item is not missing]}
    full = {"items": [*original["items"], missing]}
    sent = []
    async def send(prepared, profile):
        material = json.loads(prepared.body["messages"][-1]["content"])
        sent.append(deepcopy(prepared))
        if material.get("mode") == "item_completion":
            expected = material["output_schema"]["properties"]["items"]["minItems"]
            value = full if expected == 3 else {"items": [missing]}
        elif material.get("kind") == "core_draft":
            artifact = material["review_packet"]["artifact"]
            value = {"items": [{"atom_id": atom["atom_id"], "role": "core",
                      "reason": "Independent relevant source mechanism",
                      "rq_ids": material["review_packet"]["allowed_rq_ids"], "limitations": []}
                      for atom in artifact["atoms"]], "merges": [], "coverage_gaps": []}
        else:
            assert not sent[:-1], "The original selection must never be repurchased"
            value = original
        return _raw(prepared, content=canonical(value), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-completion-integration")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=CAP)
    schema = contracts.output_schema("paper_selection", packet)
    schema["properties"]["items"].pop("minItems", None)
    schema["properties"]["items"].pop("maxItems", None)
    frozen = OutputContract(role="topic_paper_selection", schema=schema,
                            semantic_validator="topic_paper_selection/v1", wire_version="schema-only/v1")
    with execution_scope(db, kind="core-origin", config=config, budget_microusd=CAP) as execution:
        job = start_job(db, kind="topic_paper_selection", phase="topic_core", payload={"packet": packet})
        with job_scope(db, job):
            client.complete_json(core.SYSTEMS["paper_selection"], canonical(packet), job_id=job,
                                 kind="topic_paper_selection", output_contract=frozen)
            origin = client.last_call_id
            issue = record_semantic_failure(db.conn, origin,
                    FrameworkError("topic_core_contract_invalid", "One frozen candidate has no judgment"),
                    "topic-core-consumer/v1")
            finish_job(db, job, status="blocked", error=issue)
        RuntimeService(db.conn).finish(execution["execution_id"], "waiting", result={"status": "output_blocked"})
    with pytest.raises(FrameworkError) as waiting:
        core.unpublished_output(db.conn,'paper_selection',packet)
    assert waiting.value.code == 'topic_core_output_pending' and len(sent) == 1
    before = OperationService(db.conn).get(origin)
    protected = {key: deepcopy(before[key]) for key in ("request_json", "raw", "attempts", "original_processing")}
    case = {"db": db, "client": client, "origin": origin, "record": record, "packet": packet}
    with repair(case, transport="missing-items/v1") as (repair_job, _):
        recovered = c2.correct_output(client, origin, job_id=repair_job,
                      validator=lambda value: contracts.validate_selection(value, packet).model_dump(mode="json"),
                      error=FrameworkError("topic_core_contract_invalid", "One frozen candidate has no judgment"))
    assert recovered == full and len(sent) == 2
    assert core.records(db.conn, kind="paper_selection") == []
    assert c2.consumed_output_receipt(db.conn, origin)["result"] == full
    frozen_preview = core.unpublished_output(db.conn,"paper_selection",packet)
    assert frozen_preview['call_id'] == origin and frozen_preview['model_calls_required'] == 0
    assert len(sent) == 2
    operations = []

    class NextCorePolicy:
        def select(self, offers, observation, **kwargs):
            expected = 'paper_selection' if not operations else 'core_draft'
            offer = next(item for item in offers if item["enabled"] and item["action"] == "organize_evidence"
                         and item["operation"] == expected)
            operations.append(expected)
            return OfferSelection(offer_id=offer["offer_id"], reason="Continue the restored current source scope",
                                  research_task={"purpose": "Select relevant, distinct core mechanisms"})
        def audit(self, *args, **kwargs):
            return AuditDecision(verdict="approve", risk="medium", reason="Approve the bounded fixture action")

    from edara.framework.policy.actions import ResearchActions
    original_core_client = ResearchActions._core_client
    def no_client_for_saved_selection(self, operation):
        assert operation != 'paper_selection', 'Captured output consumption needs no new model client'
        return original_core_client(self,operation)
    monkeypatch.setattr(ResearchActions,'_core_client',no_client_for_saved_selection)
    original_prepare = client.prepare_json
    def prepare_without_rebuy(*args, **kwargs):
        assert kwargs.get('kind') != 'topic_paper_selection', 'A verified saved selection needs no new quote or request'
        return original_prepare(*args, **kwargs)
    monkeypatch.setattr(client,'prepare_json',prepare_without_rebuy)
    result, dispatcher = run_policy(db, NextCorePolicy(), steps=2, policy_config=config, p2_clients={"idea": client})
    assert operations == ['paper_selection','core_draft']
    assert len(sent) == 3
    assert len(dispatcher.dispatched) == 2
    selected = core.records(db.conn,kind='paper_selection')
    assert len(selected) == 1 and selected[0]['call_id'] == origin and selected[0]['result'] == full
    assert core.saved_output(db.conn,'paper_selection',packet)['record_id'] == selected[0]['record_id']
    assert core.unpublished_output(db.conn,'paper_selection',packet)['result'] == full and len(sent) == 3
    assert len(core.records(db.conn, kind="core_draft")) == 1
    assert not core.approved_set(db.conn), "A recovered selection cannot approve the core portfolio"
    after = OperationService(db.conn).get(origin)
    assert {key: after[key] for key in protected} == protected
    assert RuntimeService(db.conn).budget()["limit_microusd"] == CAP
