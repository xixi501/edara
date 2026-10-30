from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.correction import complete_validated, correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile


def contract(mode="author_draft", *, legacy=False):
    props = {"claim": {"type": "string"}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}}
    if mode == "policy_task":
        props = {"offer_id": {"enum": ["o1", "o2"]}, "reason": {"type": "string"},
                 "research_task": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}
    return OutputContract(role="policy_selection" if mode == "policy_task" else "policy_author_idea",
        schema={"type": "object", "properties": props, "required": list(props)}, semantic_validator="fixture/v1",
        **({} if legacy else {"version": "structured-output/v2", "correction_policy": {"mode": mode}}))


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    responses, sent = [], []
    async def send(prepared, profile):
        sent.append(prepared)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _raw(prepared, content=json.dumps(item), model=profile.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000,
                         config={"profile": client.profile.model_dump(mode="json")}) as execution:
        _job(db, "origin")
        yield db, client, responses, sent, execution
    db.close()


def run(client, *, mode="author_draft", legacy=False, validate=lambda x: x):
    packet = {"offers": [{"offer_id": "o1", "enabled": True}, {"offer_id": "o2", "enabled": True}]}
    return complete_validated(client, "task", json.dumps(packet), job_id="origin", kind="policy_selection" if mode == "policy_task" else "policy_author_idea",
                              validator=validate, output_contract=contract(mode, legacy=legacy))


GOOD = {"claim": "A prospective hypothesis", "evidence_refs": ["e1"]}


def test_author_missing_scientific_field_is_new_draft_with_replay(env):
    db, client, responses, sent, _ = env
    responses.extend([{"evidence_refs": ["e1"]}, GOOD])
    assert run(client) == GOOD
    origin = client.last_call_id
    proof = client.last_output_receipt
    assert proof["origin_operation_id"] == origin
    assert proof["scientific_content_equal"] is False
    assert proof["requires"] == ["independent_stage_review"]
    assert OperationService(db.conn).saved_result(origin)["result"] == {"evidence_refs": ["e1"]}
    money = RuntimeService(db.conn).budget()
    assert run(client) == GOOD and len(sent) == 2
    assert RuntimeService(db.conn).budget() == money
    assert correction_preview(db.conn, origin)["status"] == "corrected_pending_consumer"


def test_nested_consumer_recovers_preallocated_slot_without_reparenting_or_rebuy(env, monkeypatch):
    from edara.framework.execution.context import job_scope
    db, client, responses, sent, _ = env
    responses.extend([{'evidence_refs': ['e1']}, GOOD])
    _job(db, 'admission-parent')
    with job_scope(db, 'admission-parent'):
        with monkeypatch.context() as old:
            old.setattr('edara.framework.execution.correction.job_scope',
                        lambda database, job_id, **kwargs: job_scope(database, job_id))
            with pytest.raises(FrameworkError) as failed:
                run(client)
        assert failed.value.code == 'execution_parent_conflict' and len(sent) == 1
        origin = client.last_call_id
        original = OperationService(db.conn).get(origin)
        child = dict(db.fetchone("SELECT * FROM jobs WHERE kind='output_correction'"))
        parent = dict(db.fetchone("SELECT * FROM jobs WHERE job_id='origin'"))
        assert child['parent_job_id'] == 'origin'
        assert child['action_scope_id'] == parent['action_scope_id']
        assert not db.fetchone('SELECT 1 FROM execution_operations WHERE job_id=?', (child['job_id'],))
        failures = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
        assert run(client) == GOOD
        assert run(client) == GOOD and len(sent) == 2
    after = OperationService(db.conn).get(origin)
    for key in ['request_json', 'raw', 'attempts', 'original_processing']:
        assert original[key] == after[key]
    saved = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(item in saved for item in failures)
    current = dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (child['job_id'],)))
    assert all(current[k] == child[k] for k in ['parent_job_id', 'execution_id', 'action_scope_id'])
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")['n'] == 1


def test_two_extra_attempts_are_durable_not_recursive(env):
    db, client, responses, sent, _ = env
    responses.extend([{"evidence_refs": ["e1"]}] * 3)
    with pytest.raises(OutputIssue) as first:
        run(client)
    assert first.value.diagnostics["classification"] == "correction_exhausted"
    with pytest.raises(OutputIssue):
        run(client)
    assert len(sent) == 3
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 2
    assert correction_preview(db.conn, client.last_call_id)["remaining_attempts"] == 0


@pytest.mark.parametrize("slot", [1, 2])
def test_captured_correction_previews_and_replays_without_new_quote(env, monkeypatch, slot):
    import edara.framework.execution.correction as correction
    db, client, responses, sent, _ = env
    responses.extend([{"evidence_refs": ["e1"]}] * slot + [GOOD])
    append = correction._append
    def crash_before_interpretation(*args, **kwargs):
        if not kwargs.get("error"):
            raise RuntimeError("crash after captured correction")
        return append(*args, **kwargs)
    with monkeypatch.context() as crash:
        crash.setattr(correction, "_append", crash_before_interpretation)
        with pytest.raises(RuntimeError, match="crash after captured"):
            run(client)
    origin = client.last_call_id
    before = db.conn.total_changes
    def no_new_quote(*args, **kwargs):
        raise AssertionError("Saved raw must be consumed before pricing a new call")
    monkeypatch.setattr(correction, "_preview_quote", no_new_quote)
    preview = correction_preview(db.conn, origin)
    assert preview["existing_raw_pending"] and preview["existing_attempt_pending"]
    assert preview["remaining_attempts"] == 2 - slot
    assert preview["quote"] is None and preview["budget_blockers"] == []
    assert db.conn.total_changes == before
    cost = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    assert run(client) == GOOD and len(sent) == slot + 1
    assert RuntimeService(db.conn).budget()["settled_cost_microusd"] == cost


def test_policy_typed_reference_correction_revalidated_and_offer_locked(env):
    db, client, responses, sent, _ = env
    base = {"offer_id": "o1", "reason": "grounded comparison", "research_task": {**GOOD, "evidence_refs": ["s1"]}}
    responses.extend([base, {**base, "research_task": GOOD}])
    def validate(value):
        if value["research_task"]["evidence_refs"] != ["e1"]:
            error = FrameworkError("invalid_policy_selection", "source is not body evidence")
            error.diagnostics = {"correctable": True, "failures": [{"field_path": ["research_task", "evidence_refs"], "expected": "evidence", "actual_ref_kind": "source"}]}
            raise error
        return value
    assert run(client, mode="policy_task", validate=validate)["research_task"] == GOOD
    correction = json.loads(sent[1].body["messages"][-1]["content"])
    assert correction["locked_fields"] == {"offer_id": "o1"}
    assert client.last_output_receipt["requires"] == ["action_audit"]


def test_correction_cannot_switch_offer(env):
    _, client, responses, sent, _ = env
    responses.extend([{"offer_id": "o1", "reason": "why", "research_task": {}},
                      {"offer_id": "o2", "reason": "why", "research_task": GOOD}])
    with pytest.raises(OutputIssue, match="changed the original Offer"):
        run(client, mode="policy_task")
    assert len(sent) == 2


@pytest.mark.parametrize("field,value", [("requirement", "must preserve"), ("extra", ["scientific content"])])
def test_nonempty_unknown_is_retained_without_scientific_authority(env, field, value):
    db, client, responses, sent, _ = env
    responses.append({**GOOD, field: value})
    assert run(client) == GOOD
    assert client.last_output_receipt['metadata']['unconsumed_fields'][0]['value'] == value
    assert OperationService(db.conn).saved_result(client.last_call_id)['result'][field] == value
    assert len(sent) == 1


def test_later_consumer_failure_uses_last_slot_and_retains_first_success(env):
    from edara.framework.execution.correction import consumed_output_receipt
    db, client, responses, sent, _ = env
    responses.extend([{'evidence_refs': ['e1']}, GOOD])
    assert run(client) == GOOD
    origin = client.last_call_id
    before = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    amended = {**GOOD, 'evidence_refs': ['e2']}
    responses.append(amended)
    def validate(value):
        if value['evidence_refs'] != ['e2']:
            error = FrameworkError('invalid_policy_selection', 'Consumer requires current frozen reference e2')
            error.diagnostics = {'correctable': True, 'failures': [{'field_path': 'evidence_refs', 'expected': ['e2']}]}
            raise error
        return value
    assert run(client, validate=validate) == amended
    assert run(client, validate=validate) == amended and len(sent) == 3
    assert consumed_output_receipt(db.conn, origin)['result'] == amended
    after = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(r in after for r in before)
    assert len([r for r in after if r['status'] == 'valid' and r['processor_version'].startswith('output-correction/')]) == 2
    assert any(r['processor_version'] == 'output-revalidation/v1:1' for r in after)


def test_legacy_output_uses_bounded_field_completion_without_replacing_request(env):
    db, client, responses, sent, _ = env
    responses.extend([{"evidence_refs": ["e1"]}, {'repairs': [
        {'field': '/claim', 'operation': 'set', 'value': GOOD['claim']}]}])
    assert run(client, legacy=True) == GOOD
    assert len(sent) == 2
    assert OperationService(db.conn).saved_result(client.last_call_id)['result'] == {'evidence_refs': ['e1']}
    assert run(client, legacy=True) == GOOD and len(sent) == 2


def test_unknown_correction_never_opens_second_slot(env):
    db, client, responses, sent, _ = env
    responses.extend([{"evidence_refs": ["e1"]}, FrameworkError("uncertain", "network outcome not known")])
    for _ in range(2):
        with pytest.raises(FrameworkError) as failure:
            run(client)
        assert failure.value.code == "outcome_unknown"
    assert len(sent) == 2
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1
    assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] > 0


def test_schema_consumer_contradiction_does_not_buy_output(env):
    _, client, responses, sent, _ = env
    responses.append(GOOD)
    def validate(_):
        error = FrameworkError("contract_definition_invalid", "consumer expects an undeclared mandatory field")
        error.diagnostics = {"correctable": False, "classification": "program_contract"}
        raise error
    with pytest.raises(OutputIssue):
        run(client, validate=validate)
    assert len(sent) == 1


def test_preview_has_complete_quote_and_no_write_or_send(env):
    db, client, responses, sent, _ = env
    responses.append({"evidence_refs": ["e1"]})
    with pytest.raises(OutputIssue):
        client.complete_json("task", json.dumps({"offers": []}), job_id="origin", kind="policy_author_idea", output_contract=contract())
    before = db.conn.total_changes
    value = correction_preview(db.conn, client.last_call_id)
    assert value["status"] == "available_to_original_consumer"
    assert value["quote"]["cost_bound_microusd"] > 0
    assert db.conn.total_changes == before and len(sent) == 1


def test_stale_client_pointer_does_not_pollute_prior_output(env, monkeypatch):
    db, client, responses, _, _ = env
    responses.append(GOOD)
    assert run(client) == GOOD
    before = db.conn.total_changes
    def not_ready(*args, **kwargs):
        raise FrameworkError("credential_missing", "missing configuration")
    monkeypatch.setattr(client, "complete_json", not_ready)
    with pytest.raises(FrameworkError, match="missing configuration"):
        complete_validated(client, "another task", "different input", job_id="origin", kind="policy_author_idea", validator=lambda x: x)
    assert db.conn.total_changes == before


def test_pause_prevents_correction_purchase(env):
    db, client, responses, sent, execution = env
    responses.append({"evidence_refs": ["e1"]})
    with pytest.raises(OutputIssue):
        client.complete_json("task", json.dumps({"offers": []}), job_id="origin", kind="policy_author_idea", output_contract=contract())
    RuntimeService(db.conn).control(execution["execution_id"], "pause", expected_control_revision=0, idempotency_key="pause-correction")
    with pytest.raises(FrameworkError):
        complete_validated(client, "task", json.dumps({"offers": []}), job_id="origin", kind="policy_author_idea", validator=lambda x: x, output_contract=contract())
    assert len(sent) == 1


def test_original_action_budget_blocks_correction_before_network(env):
    db, client, responses, sent, execution = env
    user = json.dumps({"offers": [{"offer_id": "o1", "enabled": True}, {"offer_id": "o2", "enabled": True}]})
    prepared = client.prepare_json("task", user, kind="policy_author_idea", output_contract=contract())
    RuntimeService(db.conn).bind_job("origin", execution["execution_id"], action_budget_microusd=prepared.quote.cost_bound_microusd)
    responses.append({"evidence_refs": ["e1"]})
    with pytest.raises(FrameworkError) as failure:
        run(client)
    assert failure.value.code == "budget_exceeded"
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_child_cannot_replace_frozen_metadata_contract(env, monkeypatch):
    import edara.framework.execution.correction as correction
    _, client, responses, sent, _ = env
    responses.append({"evidence_refs": ["e1"]})
    original = client.complete_json
    def altered(system, user, **kwargs):
        if kwargs["kind"] == "output_correction":
            kwargs["output_contract"] = kwargs["output_contract"].model_copy(update={"metadata_echoes": {"unexpected": "removed"}})
        return original(system, user, **kwargs)
    monkeypatch.setattr(client, "complete_json", altered)
    with pytest.raises(FrameworkError, match="original schema"):
        run(client)
    assert len(sent) == 1


def test_conflicting_inherited_metadata_blocks_before_correction_send(env):
    _, client, responses, sent, _ = env
    frozen = contract().model_copy(update={"metadata_echoes": {"protocol": "original-task/v1"}})
    responses.append({"evidence_refs": ["e1"], "protocol": "original-task/v1"})
    with pytest.raises(FrameworkError) as failure:
        complete_validated(client, "task", "{}", job_id="origin", kind="policy_author_idea",
                           validator=lambda x: x, output_contract=frozen)
    assert failure.value.code == "output_correction_metadata_conflict" and len(sent) == 1


def test_scientific_protocol_field_is_not_replaced_by_correction_metadata(env):
    _, client, responses, sent, _ = env
    schema = contract().model_dump(mode="json", by_alias=True)["schema"]
    schema["properties"]["protocol"] = {"type": "string"}
    schema["required"].append("protocol")
    frozen = OutputContract(role="policy_author_idea", version="structured-output/v2", schema=schema,
        semantic_validator="fixture/v1", correction_policy={"mode": "author_draft"})
    wanted = {**GOOD, "protocol": "Predeclared sampling protocol"}
    responses.extend([{k: v for k, v in wanted.items() if k != "claim"}, wanted])
    result = complete_validated(client, "task", "{}", job_id="origin", kind="policy_author_idea",
                               validator=lambda x: x, output_contract=frozen)
    assert result == wanted and len(sent) == 2


def test_corrected_result_continues_across_execution_without_repurchase(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps({"evidence_refs": ["e1"]} if len(sent) == 1 else GOOD), model=profile.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    user = json.dumps({"offers": []})
    with execution_scope(db, kind="first", budget_microusd=100_000, config={"profile": client.profile.model_dump(mode="json")}):
        _job(db, "origin")
        assert complete_validated(client, "task", user, job_id="origin", kind="policy_author_idea", validator=lambda x: x, output_contract=contract()) == GOOD
        origin = client.last_call_id
    cost = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    with execution_scope(db, kind="continuation", budget_microusd=100_000, config={"profile": client.profile.model_dump(mode="json")}):
        _job(db, "consumer")
        OperationService(db.conn).process_saved(origin, job_id="consumer")
        assert complete_validated(client, "task", user, job_id="consumer", kind="policy_author_idea", validator=lambda x: x, output_contract=contract()) == GOOD
    assert len(sent) == 2 and RuntimeService(db.conn).budget()["settled_cost_microusd"] == cost
    db.close()


def test_unprepared_correction_slot_continues_without_new_allowance(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps({"evidence_refs": ["e1"]} if len(sent) == 1 else GOOD), model=profile.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    complete = client.complete_json
    def crash(system, user, **kwargs):
        if kwargs["kind"] == "output_correction":
            raise FrameworkError("worker_initialization_failed", "crash before operation prepare")
        return complete(system, user, **kwargs)
    user = json.dumps({"offers": []})
    monkeypatch.setattr(client, "complete_json", crash)
    with execution_scope(db, kind="first", budget_microusd=100_000, config={"profile": client.profile.model_dump(mode="json")}):
        _job(db, "origin")
        with pytest.raises(FrameworkError, match="crash before"):
            complete_validated(client, "task", user, job_id="origin", kind="policy_author_idea", validator=lambda x: x, output_contract=contract())
        origin = client.last_call_id
    monkeypatch.setattr(client, "complete_json", complete)
    with execution_scope(db, kind="continuation", budget_microusd=100_000, config={"profile": client.profile.model_dump(mode="json")}):
        _job(db, "consumer")
        OperationService(db.conn).process_saved(origin, job_id="consumer")
        assert complete_validated(client, "task", user, job_id="consumer", kind="policy_author_idea", validator=lambda x: x, output_contract=contract()) == GOOD
    assert len(sent) == 2
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")["n"] == 1
    db.close()


@pytest.mark.parametrize("role", ["policy_audit", "research_reviewer", "research_arbiter"])
def test_independent_judgment_cannot_authorize_paid_correction(role):
    with pytest.raises(ValueError, match="Only explicit"):
        OutputContract(role=role, version="structured-output/v2", schema={"type": "object"},
                       semantic_validator="review/v1", correction_policy={"mode": "author_draft"})
