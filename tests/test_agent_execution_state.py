from __future__ import annotations

import pytest
from edara.agent.execution_state import EXECUTION_CODECS, prepare_skill, commit_skill_execution, read_skill_executions, validate_execution_transition
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, validate_plan_transition
from edara.agent.skill import FakeSkillAdapter
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateStoreError

CODECS = (*PLAN_CODECS, *EXECUTION_CODECS)


VALIDATORS = {"plan": validate_plan_transition, "execution": validate_execution_transition}


STAMP = "2026-09-05T00:00:00Z"


def fixture(path):
    store = AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS, source_manifest={"fixture": "execution only"})
    skill = FakeSkillAdapter()
    nodes = [{"node_id": "inspect", "capability_id": skill.skill_spec["capability_id"], "dependencies": [],
              "state": "ready", "compatibility_stage_hint": None, "legacy_step_id": None}]
    updates = prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
    store.commit(store.head(), CommitBatch(updates))
    return store, skill, nodes


def invocation(store, skill):
    return build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
        plan_node_id="inspect", granted_permissions=[], inputs={"subject_sha256": "1" * 64}, created_at=STAMP)


def test_durable_preparation_survives_reopen_and_execution_commits_once(tmp_path):
    store, skill, nodes = fixture(tmp_path)
    with store:
        call = invocation(store, skill)
        original = store.view()
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
        prepared_head = store.head()
        assert prepare_skill(store, skill_spec=skill.skill_spec, invocation=call) == prepared
        assert store.head() == prepared_head
        assert read_skill_executions(original) == []
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS, writable=True, expected_head=prepared_head) as store:
        saved = store.read_object(prepared)
        result = skill.execute(saved["invocation"])
        nodes[0]["state"] = "verified"
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
        committed = commit_skill_execution(store, prepared_ref=prepared, result=result, expected_head=store.head(), updates=updates)
        assert len(read_skill_executions(store.view())) == 1 and skill.call_count == 1
        with pytest.raises(StateStoreError, match="twice"):
            commit_skill_execution(store, prepared_ref=prepared, result=result, expected_head=store.head())
        assert store.head() == committed and store.verify()["verdict"] == "passed"


def test_pending_execution_cannot_be_replaced_or_commit_against_a_changed_node(tmp_path):
    store, skill, nodes = fixture(tmp_path)
    with store:
        call = invocation(store, skill)
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
        with pytest.raises(StateStoreError, match="pending Skill"):
            prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation(store, skill))
        nodes[0]["state"] = "blocked"
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
        blocked = store.commit(store.head(), CommitBatch(updates))
        with pytest.raises(StateStoreError, match="node changed"):
            commit_skill_execution(store, prepared_ref=prepared, result=skill.execute(call), expected_head=blocked)
        assert store.head() == blocked and read_skill_executions(store.view()) == []
        assert store.verify()["verdict"] == "passed"


def test_model_consumption_and_skill_result_share_one_atomic_commit(tmp_path):
    from edara.agent.call_journal import CALL_CODECS, ModelCallJournal, validate_call_transition
    from edara.agent.execution_state import prepare_skill_execution_batch
    from edara.agent.research_memory import CAPSULE_CODEC, validate_context_transition
    from edara.agent.store_v2 import ObjectCodec, StateConflict, StateUpdate
    from test_agent_call_journal import capsule, validate_science

    codecs = (*CODECS, *CALL_CODECS, CAPSULE_CODEC,
              ObjectCodec("science", "fixture.science/v1", lambda value: value))
    validators = VALIDATORS | {"calls": validate_call_transition,
        "context": validate_context_transition, "fixture_science": validate_science}
    with AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=validators,
            source_manifest={"fixture": "atomic consumption, not scientific acceptance"}) as store:
        skill = FakeSkillAdapter()
        nodes = [{"node_id": "inspect", "capability_id": skill.skill_spec["capability_id"],
            "dependencies": [], "state": "ready", "compatibility_stage_hint": None, "legacy_step_id": None}]
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
        store.commit(store.head(), CommitBatch(updates))
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation(store, skill))
        journal = ModelCallJournal(store)
        call_id = journal.prepare("fixture-call", capsule(store), parameters={"max_tokens": 20})
        stale_head = store.head()
        journal.dispatch(call_id)
        journal.save_response(call_id, b"fixture response", usage={"input_tokens": 4, "output_tokens": 2, "total_tokens": 6})
        received_head = store.head()
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=validators,
            writable=True, expected_head=received_head) as store:
        journal = ModelCallJournal(store)
        assert journal.saved_response(call_id)[0] == b"fixture response"
        result = skill.execute(store.read_object(prepared)["invocation"])
        nodes[0]["state"] = "verified"
        updates = prepare_plan_updates(store, expected_head=received_head, plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
        for accepted in (False, True):
            science = store.put_object("science", {"schema_version": "fixture.science/v1", "accepted": accepted})
            batch = prepare_skill_execution_batch(store, prepared_ref=prepared, result=result,
                updates=(*updates, StateUpdate("science", "fixture", science)))
            if not accepted:
                with pytest.raises(StateStoreError, match="scientific validator rejected"):
                    journal.commit_science(call_id, batch.updates, audit_refs=batch.audit_refs, expected_head=received_head)
                assert store.head() == received_head
                assert journal.record(call_id)["phase"] == "received"
                assert read_skill_executions(store.view()) == []
            else:
                with pytest.raises(StateConflict):
                    journal.commit_science(call_id, batch.updates, audit_refs=batch.audit_refs, expected_head=stale_head)
                assert journal.record(call_id)["phase"] == "received"
                committed = journal.commit_science(call_id, batch.updates, audit_refs=batch.audit_refs, expected_head=received_head)
        assert committed.sequence == received_head.sequence + 1
        assert len(read_skill_executions(store.view())) == 1
        assert journal.record(call_id)["phase"] == "committed"
        assert journal.usage_summary()["known_total_tokens"] == 6
        assert store.verify()["verdict"] == "passed"
