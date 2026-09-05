from __future__ import annotations

import subprocess
import sys
import pytest
from edara.agent.call_journal import CALL_CODECS, CallOutcomeUnknown, ModelCallJournal, validate_call_transition
from edara.agent.research_memory import CAPSULE_CODEC, MemoryQuery, ResearchMemoryIndex, build_context_capsule, validate_context_transition
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef, StateStoreError, StateUpdate

def validate_science(view, batch):
    for update in batch.updates:
        if update.collection == "science" and view.read_object(update.value).get("accepted") is not True:
            raise StateStoreError("Fixture scientific validator rejected the proposal")


CODECS = [*CALL_CODECS, CAPSULE_CODEC, ObjectCodec("science", "fixture.science/v1", lambda value: value)]


VALIDATORS = {"calls_v1": validate_call_transition, "context_v1": validate_context_transition,
              "fixture_science": validate_science}


def create(path):
    return AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS,
                                    source_manifest={"fixture": "call-lifecycle"})


def reopen(path):
    return AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS, writable=True)


def capsule(store):
    index = ResearchMemoryIndex(store.view(), role="proposer", research_scope="fixture", encoder=None, mode="lexical_baseline")
    result = index.query(MemoryQuery(store.head(), "proposer", "fixture", "bounded research question"))
    index.close()
    return build_context_capsule(result, instructions="Fixture proposer", model_identity={"model": "fake-only"},
        count_tokens=lambda messages: sum(len(item["content"]) for item in messages),
        tokenizer_identity={"fixture": "character-count"})


def prepare(store):
    return ModelCallJournal(store).prepare("hypothesis-1", capsule(store), parameters={"max_tokens": 100})


def science(store, accepted=True):
    ref = store.put_object("science", {"schema_version": "fixture.science/v1", "accepted": accepted})
    return StateUpdate("science", "hypothesis", ref)


def test_prepare_is_idempotent_and_dispatch_uses_exact_captured_request(tmp_path):
    with create(tmp_path) as store:
        journal = ModelCallJournal(store)
        context = capsule(store)
        identifier = journal.prepare("hypothesis-1", context, parameters={"max_tokens": 100})
        head = store.head()
        assert journal.prepare("hypothesis-1", context, parameters={"max_tokens": 100}) == identifier
        assert store.head() == head
        with pytest.raises(StateStoreError, match="different request"):
            journal.prepare("hypothesis-1", context, parameters={"max_tokens": 200})
        request = journal.dispatch(identifier)
        assert request["messages"] == context["messages"]
        assert request["model_identity"] == context["model_identity"]
        request["messages"][0]["content"] = "local mutation"
        saved = store.read_object(ObjectRef.parse(journal.record(identifier)["request_ref"]))
        assert saved["messages"] == context["messages"]


def test_unconfirmed_dispatch_never_replays_after_reopen(tmp_path):
    with create(tmp_path) as store:
        identifier = prepare(store)
        ModelCallJournal(store).dispatch(identifier)
    with reopen(tmp_path) as store:
        journal = ModelCallJournal(store)
        with pytest.raises(CallOutcomeUnknown, match="unknown"):
            journal.dispatch(identifier)
        with pytest.raises(CallOutcomeUnknown):
            journal.saved_response(identifier)
        assert journal.usage_summary()["unknown_usage_calls"] == 1
        assert store.verify()["verdict"] == "passed"


def test_saved_response_survives_new_process_and_scientific_rejection(tmp_path):
    with create(tmp_path) as store:
        identifier = prepare(store)
        ModelCallJournal(store).dispatch(identifier)
    code = """
import os, sys
from pathlib import Path
sys.path.insert(0, 'tests')
from test_agent_call_journal import reopen
from edara.agent.call_journal import ModelCallJournal
store = reopen(Path(sys.argv[1]))
ModelCallJournal(store).save_response(sys.argv[2], b'raw-provider-response',
    usage={'input_tokens':12,'output_tokens':8,'total_tokens':20})
os._exit(29)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path), identifier], check=False)
    assert result.returncode == 29
    with reopen(tmp_path) as store:
        journal = ModelCallJournal(store)
        raw, usage = journal.saved_response(identifier)
        assert raw == b"raw-provider-response" and usage["total_tokens"] == 20
        saved = store.head()
        journal.save_response(identifier, raw, usage=usage)
        assert store.head() == saved
        with pytest.raises(StateStoreError, match="scientific validator rejected"):
            journal.commit_science(identifier, [science(store, accepted=False)])
        assert store.head() == saved
        assert journal.record(identifier)["phase"] == "received"
        journal.commit_science(identifier, [science(store)])
        assert journal.record(identifier)["phase"] == "committed"
        assert journal.usage_summary()["known_total_tokens"] == 20
        assert journal.usage_summary()["dispatched_calls"] == 1
        with pytest.raises(StateStoreError, match="unconsumed"):
            journal.commit_science(identifier, [science(store)])
        with pytest.raises(StateStoreError, match="saved response"):
            journal.dispatch(identifier)
        assert store.verify()["verdict"] == "passed"


def test_unknown_usage_is_preserved_and_saved_response_cannot_change(tmp_path):
    with create(tmp_path) as store:
        identifier = prepare(store)
        journal = ModelCallJournal(store)
        with pytest.raises(StateStoreError, match="dispatch identity"):
            journal.save_response(identifier, b"unexpected", usage=None)
        journal.dispatch(identifier)
        journal.save_response(identifier, b"provider failure body", usage=None)
        with pytest.raises(StateStoreError, match="cannot be replaced"):
            journal.save_response(identifier, b"fabricated success", usage=None)
        journal.commit_science(identifier, [science(store)])
        assert journal.usage_summary()["unknown_usage_calls"] == 1
        assert journal.saved_response(identifier)[1] is None


def test_multiple_responses_are_consumed_atomically_after_reopen(tmp_path):
    with create(tmp_path) as store:
        journal = ModelCallJournal(store)
        identifiers = []
        for ordinal in range(2):
            identifier = journal.prepare(f"proposal-part-{ordinal}", capsule(store), parameters={"max_tokens": 100})
            journal.dispatch(identifier)
            journal.save_response(identifier, f"response-{ordinal}".encode(),
                usage={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20})
            identifiers.append(identifier)
        head = store.head()
    with reopen(tmp_path) as store:
        journal = ModelCallJournal(store)
        with pytest.raises(StateStoreError, match="scientific validator rejected"):
            journal.commit_science(identifiers, [science(store, accepted=False)], expected_head=head)
        assert store.head() == head
        assert all(journal.record(key)["phase"] == "received" for key in identifiers)
        for invalid in ([], [identifiers[0], identifiers[0]]):
            with pytest.raises(StateStoreError, match="distinct"):
                journal.commit_science(invalid, [science(store)])
        committed = journal.commit_science(identifiers, [science(store)], expected_head=head)
        assert committed.sequence == head.sequence + 1
        assert all(journal.record(key)["phase"] == "committed" for key in identifiers)
        assert journal.usage_summary()["known_total_tokens"] == 40
        with pytest.raises(StateStoreError, match="unconsumed"):
            journal.commit_science(identifiers, [science(store)])
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize("damage", ["skip_dispatch", "change_request", "replace_messages", "overwrite_response"])
def test_direct_state_writes_cannot_bypass_call_transition_rules(tmp_path, damage):
    with create(tmp_path) as store:
        identifier = prepare(store)
        journal = ModelCallJournal(store)
        value = journal.record(identifier)
        if damage == "skip_dispatch":
            value["phase"] = "received"
            response = store.put_blob("model_response", CALL_CODECS[2].schema, b"unrequested")
            value["response_ref"] = response.as_dict()
            refs = (StateUpdate("model_responses", identifier, response),)
        elif damage in {"change_request", "replace_messages"}:
            request = store.read_object(ObjectRef.parse(value["request_ref"]))
            if damage == "change_request":
                request["operation_id"] = "different"
            else:
                request["messages"][0]["content"] = "unbound replacement"
            ref = store.put_object("model_request", request)
            value.update(phase="dispatched", request_ref=ref.as_dict())
            refs = (StateUpdate("model_requests", identifier, ref),)
        else:
            journal.dispatch(identifier)
            response = journal.save_response(identifier, b"real", usage=None)
            # A request/result entry cannot be overwritten without a matching
            # legal lifecycle event, even with a valid object hash.
            with pytest.raises(StateStoreError, match="exactly one"):
                store.commit(store.head(), CommitBatch((StateUpdate("model_responses", identifier, response),)))
            return
        ref = store.put_object("model_call", value)
        with pytest.raises(StateStoreError):
            store.commit(store.head(), CommitBatch((*refs, StateUpdate("model_calls", identifier, ref))))


def test_missing_call_validator_and_corrupt_raw_response_fail_closed(tmp_path):
    with create(tmp_path) as store:
        identifier = prepare(store)
        journal = ModelCallJournal(store)
        journal.dispatch(identifier)
        ref = journal.save_response(identifier, b"original", usage=None)
        store._blob_path(ref.sha256).write_bytes(b"damaged")
        with pytest.raises(StateStoreError, match="hash"):
            store.verify()
        del store._validators["calls_v1"]
        with pytest.raises(StateStoreError, match="required model-call"):
            ModelCallJournal(store)
