from __future__ import annotations

import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context, execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p2.models import MethodDraft
from edara.framework.policy.authoring import author_payload
from edara.framework.policy.entrypoints import start_job
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, TracingDispatcher, choose_design_action, seed_design_problems,
)
from tests.framework.test_research_versions import research, idea_request, approve, promotion


class HistoricalV1Client(LiveModelClient):
    """Freeze the pre-correction contract for this module's original receipt cases."""
    def _output_request(self, system, user, kind, output_contract=None):
        request = super()._output_request(system, user, kind, output_contract)
        if kind == 'output_correction':
            return request  # New field-recovery requests keep their own schema.
        value = request["output_contract"]
        request["output_contract"] = OutputContract.model_validate({
            **{key: item for key, item in value.items() if key != "correction_policy"},
            "version": "structured-output/v1"}).model_dump(mode="json", by_alias=True)
        return request


def _method(packet):
    assert packet["upstream"][0]["kind"] == "idea"
    return {"title": "A prospective bounded method", "steps": ["Compare the supplied source-grounded conditions"],
            "validation": ["A null measured contrast would falsify the declared prediction"],
            "risks": ["No empirical result is asserted"],
            "required_evidence": [item["evidence_id"] for item in packet["evidence"]]}


def _setup(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    seed_design_problems(db, scientific, contract, idea)
    author = HistoricalV1Client(db, _profile(), budget_microusd=200_000, phase="p2")
    policy = ObservingPolicy(lambda observation: choose_design_action(observation).model_copy(
        update={"budget_microusd": 100_000}))
    packet = {"upstream": [{"kind": "idea", "version_id": idea["version_id"], "payload": idea["payload"]}],
              "evidence": idea["evidence"], "output_schema": MethodDraft.model_json_schema()}
    return db, scientific, author, policy, packet


def _loop(db, author, policy, *, config=None, run_id=None, execution_id=None):
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    return PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True, audit_model=policy,
        max_steps=1, budget_microusd=200_000, run_id=run_id, execution_id=execution_id,
        config={"fixture_model_config": _profile().model_dump(mode="json"), **(config or {})})


def _transport(monkeypatch, db, *, initial="schema", repair="valid"):
    sent = []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")

    async def send(prepared, profile):
        user = json.loads(prepared.body["messages"][-1]["content"])
        is_repair = "original_formal_content" in user
        sent.append({"request": user, "prepared": prepared, "repair": is_repair})
        boundary = repair if is_repair else initial
        if boundary == "unknown":
            raise FrameworkError("outcome_unknown", "The fixture request may have reached its provider")
        packet = user["packet"] if is_repair else user
        output = _method(packet) if boundary in {"valid", "pause", "null"} else {"title": "A malformed prospective method", "steps": "not a sequence"}
        if boundary == "null":
            output["risk_note"] = None
        content = "{not complete JSON" if boundary == "json" else json.dumps(output)
        raw = _raw(prepared, content=content)
        body = json.loads(base64.b64decode(raw.body_base64))
        body["choices"][0]["message"]["reasoning_content"] = "PRIVATE_PROVIDER_REASONING_MUST_NOT_BE_FORWARDED"
        body["private_metadata"] = "PRIVATE_PROVIDER_METADATA_MUST_NOT_BE_FORWARDED"
        raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
        sent[-1]["raw"] = raw.model_dump(mode="json")
        if is_repair and boundary == "pause":
            context = current_context(db.conn)
            RuntimeService(db.conn).control(context["execution_id"], "pause",
                expected_control_revision=context["control_revision"], idempotency_key="pause-format-response",
                reason="Pause after the format repair response is available")
        return raw

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return sent


@pytest.mark.parametrize("initial", ["schema", "json"])
def test_missing_scientific_content_blocks_without_buying_an_author_rewrite(research, monkeypatch, initial):
    db, _, author, policy, _ = _setup(research)
    sent = _transport(monkeypatch, db, initial=initial)
    reviews_before = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    result = _loop(db, author, policy).run()
    # This fixture still has independent source reading and Idea revision offers.
    # The finite test explicitly pauses without completing the blocked Method.
    assert result["status"] == "paused", result
    assert RuntimeService(db.conn).get_execution(result["execution_id"])["status"] == "paused"
    assert db.fetchone("SELECT status FROM policy_steps ORDER BY rowid DESC LIMIT 1")["status"] == "isolated"
    assert not db.fetchone("SELECT 1 FROM policy_checkpoints")
    assert db.fetchone("SELECT 1 FROM execution_control_events WHERE action='pause'")
    expected_attempts = 3 if initial == 'schema' else 1
    assert len(sent) == expected_attempts and not any(s['repair'] for s in sent)
    assert all(s['request'].get('mode') == 'schema_repair' for s in sent[1:])
    call = db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'")
    assert json.loads(call["response_json"]) == sent[0]["raw"]
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == expected_attempts
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == expected_attempts
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == reviews_before
    assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (call["job_id"],))["status"] == "blocked"


def test_unknown_original_author_response_never_starts_format_repair(research, monkeypatch):
    db, _, author, policy, _ = _setup(research)
    sent = _transport(monkeypatch, db, initial="unknown")
    result = _loop(db, author, policy).run()
    assert result["status"] == "waiting"
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_empty_metadata_is_locally_processed_and_creates_one_unreviewed_method(research, monkeypatch):
    db, scientific, author, policy, _ = _setup(research)
    sent = _transport(monkeypatch, db, initial="null")
    review_count = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    result = _loop(db, author, policy).run()
    assert result["status"] == "paused", result
    assert len(sent) == 1
    method = next(item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method")
    assert method["eligibility"]["qualification"] == "undetermined"
    assert "risk_note" not in method["payload"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == review_count
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version LIKE 'structured-output-processing/%'")["n"] == 1
    assert json.loads(db.fetchone("SELECT response_json FROM calls WHERE kind='policy_author_method'")["response_json"]) == sent[0]["raw"]


def test_disabled_legacy_format_policy_still_blocks_missing_content_without_purchase(research, monkeypatch):
    db, _, author, policy, _ = _setup(research)
    sent = _transport(monkeypatch, db)
    result = _loop(db, author, policy, config={"author_format_repair": {"enabled": False}}).run()
    assert result["status"] == "paused", result
    assert RuntimeService(db.conn).get_execution(result["execution_id"])["status"] == "paused"
    assert db.fetchone("SELECT status FROM policy_steps ORDER BY rowid DESC LIMIT 1")["status"] == "isolated"
    # The retired whole-author format switch does not disable shared fields.
    assert len(sent) == 3 and all(s['request'].get('mode') == 'schema_repair' for s in sent[1:])
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0


def test_reentering_the_same_author_slot_keeps_original_failure_and_does_not_rebuy(research, monkeypatch):
    db, _, author, _, packet = _setup(research)
    sent = _transport(monkeypatch, db)
    with execution_scope(db, kind="author-format-fixture", budget_microusd=200_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json")}):
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        original = None
        for _ in range(2):
            with job_scope(db, job), pytest.raises(FrameworkError) as error:
                author_payload(db, author, packet, job_id=job, kind="method")
            assert error.value.code == "output_contract_blocked"
            saved = dict(db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'"))
            if original is None:
                original = saved
            assert saved == original
        assert len(sent) == 3
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3
