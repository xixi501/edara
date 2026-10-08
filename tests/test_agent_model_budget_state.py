from __future__ import annotations

import json
from copy import deepcopy
import pytest
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_budget_state import model_budget_usage, validate_model_authorization, repair_parameters, repair_audit
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError, StateUpdate
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task
from test_agent_task_state import CODECS, VALIDATORS, create, payload, capsule

def initialize(store, *, calls=4, input_tokens=1000, output_tokens=100, request_output_bound=None):
    root = payload(store, allow_models=True)
    policy = json.loads(store.read_blob(ObjectRef.parse(root["budget_capsule"])))
    policy["roles"]["proposer"].update(max_calls=calls, max_input_tokens=input_tokens, max_output_tokens=output_tokens)
    if request_output_bound is not None:
        policy["roles"]["proposer"]["request_output_token_bound"] = request_output_bound
    root["hard_budget"].update(max_model_calls=calls, max_input_tokens=input_tokens, max_output_tokens=output_tokens)
    root["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(policy)).as_dict()
    initialize_task(store, root)
    return policy


def test_pending_reservations_survive_reopen_and_actual_usage_releases_unused_tokens(tmp_path):
    with create(tmp_path) as store:
        initialize(store)
        journal = ModelCallJournal(store)
        first = journal.prepare("first", capsule(store), parameters={"max_tokens": 20})
        journal.dispatch(first)
        journal.prepare("second", capsule(store), parameters={"max_tokens": 20})
        head = store.head()
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS, writable=True, expected_head=head) as store:
        journal = ModelCallJournal(store)
        total = model_budget_usage(store.view())["proposer"]
        assert total == {"calls": 2, "input_tokens": 1000, "output_tokens": 40, "unknown_usage_calls": 1}
        with pytest.raises(StateStoreError, match="input_tokens budget"):
            journal.prepare("third", capsule(store), parameters={"max_tokens": 20})
        journal.save_response(first, b"actual response", usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110})
        assert model_budget_usage(store.view())["proposer"]["input_tokens"] == 600
        with pytest.raises(StateStoreError, match="input_tokens budget"):
            journal.prepare("third", capsule(store), parameters={"max_tokens": 20})
        second = next(key for key, _ in store.view().references("model_calls") if key != first)
        journal.dispatch(second)
        journal.save_response(second, b"second response", usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110})
        journal.prepare("third", capsule(store), parameters={"max_tokens": 20})
        assert model_budget_usage(store.view())["proposer"]["calls"] == 3
        assert store.verify()["verdict"] == "passed"


def test_overrun_response_is_preserved_and_prevents_further_reservations(tmp_path):
    with create(tmp_path) as store:
        initialize(store)
        journal = ModelCallJournal(store)
        first = journal.prepare("first", capsule(store), parameters={"max_tokens": 20})
        journal.dispatch(first)
        journal.save_response(first, b"provider overrun", usage={"input_tokens": 1200, "output_tokens": 30, "total_tokens": 1230})
        assert journal.saved_response(first)[0] == b"provider overrun"
        assert model_budget_usage(store.view())["proposer"]["input_tokens"] == 1200
        with pytest.raises(StateStoreError, match="input_tokens budget"):
            journal.prepare("second", capsule(store), parameters={"max_tokens": 20})
        source = store.view().references("inputs")[0][1]
        with pytest.raises(StateStoreError, match="exceeded its request"):
            journal.commit_science(first, [StateUpdate("research_artifacts", "fixture", source)])
        assert journal.record(first)["phase"] == "received"
        assert store.verify()["verdict"] == "passed"


def test_model_roles_identity_and_request_bounds_are_frozen(tmp_path):
    from edara.agent.store_v2 import digest

    with create(tmp_path) as store:
        policy = initialize(store)
        journal = ModelCallJournal(store)
        with pytest.raises(StateStoreError, match="token reservation"):
            journal.prepare("too-large", capsule(store), parameters={"max_tokens": 21})
        for field, change in (("role", "policy"), ("model_identity", policy["roles"]["proposer"]["identity"] | {"model_id": "another"})):
            context = capsule(store)
            context[field] = change
            context["capsule_sha256"] = digest({k: v for k, v in context.items() if k != "capsule_sha256"})
            with pytest.raises(StateStoreError, match="role identity"):
                journal.prepare("changed-" + field, context, parameters={"max_tokens": 20})
        bad = deepcopy(policy)
        bad["roles"]["scientific_reviewer"] = deepcopy(bad["roles"]["proposer"])
        with pytest.raises(StateStoreError, match="independent"):
            validate_model_authorization(bad)
        assert store.view().references("model_calls") == ()


def test_spare_total_budget_cannot_expand_request_authorization(tmp_path):
    from edara.agent.model_budget_state import effective_request_input_limit
    from edara.agent.store_v2 import digest

    with create(tmp_path) as store:
        initialize(store, input_tokens=10000)
        assert effective_request_input_limit(store.view(), 'proposer') == 500
        context = capsule(store)
        context.update(token_count=501, token_limit=1000)
        context['capsule_sha256'] = digest({k:v for k,v in context.items() if k != 'capsule_sha256'})
        journal = ModelCallJournal(store)
        head = store.head()
        with pytest.raises(StateStoreError, match='frozen token reservation'):
            journal.prepare('oversized', context, parameters={'max_tokens':20})
        assert store.head() == head
        assert not store.view().references('model_calls')


def test_response_over_request_limit_is_preserved_even_with_spare_budget(tmp_path):
    with create(tmp_path) as store:
        initialize(store, input_tokens=10000)
        journal = ModelCallJournal(store)
        call = journal.prepare('overrun', capsule(store), parameters={'max_tokens':20})
        journal.dispatch(call)
        journal.save_response(call, b'provider overrun',
                              usage={'input_tokens':501, 'output_tokens':10, 'total_tokens':511})
        source = store.view().references('inputs')[0][1]
        with pytest.raises(StateStoreError, match='exceeded its request'):
            journal.commit_science(call, [StateUpdate('research_artifacts', 'fixture', source)])
        assert journal.record(call)['phase'] == 'received'
        assert journal.saved_response(call)[0] == b'provider overrun'
        assert store.verify()['verdict'] == 'passed'


def test_confirmed_truncation_repairs_only_new_request_with_audited_capacity(tmp_path, monkeypatch):
    with create(tmp_path) as store:
        initialize(store, output_tokens=1000, request_output_bound=100)
        journal = ModelCallJournal(store)
        original = {
            'max_tokens': 20, 'temperature': 0, 'json_mode': True,
            'request_options': {}, 'response_format_json': True,
        }
        call = journal.prepare('truncated-source', capsule(store), parameters=original)
        journal.dispatch(call)
        journal.save_response(call, b'saved', usage={
            'input_tokens': 10, 'output_tokens': 20, 'total_tokens': 30,
        })
        monkeypatch.setattr(
            'edara.agent.model_transport.read_provider_delivery',
            lambda *args, **kwargs: ({'choices': [{'finish_reason': 'length'}]}, None),
        )
        feedback = {'call_ids': [call]}
        repaired = repair_parameters(store.view(), original, role='proposer', feedback=feedback)
        assert repaired['max_tokens'] > original['max_tokens']
        assert repaired['max_tokens'] <= 100
        audit = repair_audit(store.view(), repaired, role='proposer', feedback=feedback)
        assert audit['reason'] == 'provider_confirmed_output_truncation'
        assert audit['source_call_id'] == call
        assert audit['adjusted_parameters'] == repaired
        assert journal.record(call)['phase'] == 'received'


@pytest.mark.parametrize("last_output", [10, 21])
def test_multi_response_commit_shares_only_frozen_usage_and_checks_each_response(tmp_path, monkeypatch, last_output):
    from edara.agent import model_budget_state

    with create(tmp_path) as store:
        initialize(store)
        journal = ModelCallJournal(store)
        calls = []
        for index, output in enumerate((10, last_output)):
            call = journal.prepare(str(index), capsule(store), parameters={"max_tokens": 20})
            journal.dispatch(call)
            journal.save_response(call, b"saved response", usage={
                "input_tokens": 100, "output_tokens": output, "total_tokens": 100 + output})
            calls.append(call)
        scans = []
        original = model_budget_state.model_budget_usage
        def observe(view, authorization=None):
            scans.append(view.state_ref)
            return original(view, authorization)
        monkeypatch.setattr(model_budget_state, "model_budget_usage", observe)
        source = store.view().references("inputs")[0][1]
        updates = [StateUpdate("research_artifacts", "fixture", source)]
        head = store.head()
        if last_output > 20:
            with pytest.raises(StateStoreError, match="exceeded its request"):
                journal.commit_science(calls, updates)
            assert store.head() == head
            assert all(journal.record(call)["phase"] == "received" for call in calls)
        else:
            journal.commit_science(calls, updates)
            assert all(journal.record(call)["phase"] == "committed" for call in calls)
        assert scans == [head]
        assert all(journal.saved_response(call)[0] == b"saved response" for call in calls)
        # A later commit must recompute against its own view, not retain this cache.
        scans.clear()
        next_head = store.head()
        journal.prepare("later", capsule(store), parameters={"max_tokens": 20})
        assert scans == [next_head]
        assert store.verify()["verdict"] == "passed"
