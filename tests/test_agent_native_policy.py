from __future__ import annotations

import json
import pytest
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_policy import NativePolicyModel, POLICY_PROMPT_BYTES
from edara.agent.research_memory import ResearchMemoryIndex, MemoryQuery, build_context_capsule
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task
from edara.llm.budget import LLMBudgetLedger, policy_sha256
from test_agent_task_state import create, payload
from test_agent_model_transport import IDENTITY, PARAMETERS, response_bytes, fake_http, transport, reopen
from test_agent_policy_adapter import _native_view
from budget_fixture import _policy, BASE_URL

def context_factory(view, *, role, system, prompt, identity):
    index = ResearchMemoryIndex(view, role=role, research_scope="fixture", encoder=None, mode="lexical_baseline")
    try:
        result = index.query(MemoryQuery(view.state_ref, role, "fixture", prompt))
    finally:
        index.close()
    return build_context_capsule(result, instructions=system, model_identity=identity,
        count_tokens=lambda messages: sum(len(item["content"]) for item in messages),
        tokenizer_identity={"fixture": "character-count"})


def initialize_policy(store, *, capability=None, additional_capabilities=()):
    root = payload(store, allow_models=True)
    root["config_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes({
        "control": {
            "schema_version": "edara.agent-control-config/v1",
            "target": "evidence-prefix",
            "limits": {
                "max_steps": 10,
                "max_executor_calls": 10,
                "max_network_requests": 10,
                "max_download_bytes": 1024,
            },
        }
    })).as_dict()
    root["policy_identity"] = IDENTITY
    root["prompt_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, POLICY_PROMPT_BYTES).as_dict()
    authorization = json.loads(store.read_blob(ObjectRef.parse(root["budget_capsule"])))
    limits = authorization["roles"].pop("proposer")
    limits.update(identity=IDENTITY, base_url=BASE_URL, billing_mode="priced",
                  max_input_tokens=20000, request_input_token_bound=20000)
    authorization.update(roles={"policy": limits}, billing_policy_sha256=policy_sha256(_policy()))
    root["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(authorization)).as_dict()
    root["hard_budget"].update(max_cost_microusd=_policy()["max_cost_microusd"], max_input_tokens=20000)
    if capability is not None:
        root["allowed_capabilities"] = sorted(["agent.plan.extend", capability, *additional_capabilities])
        root["permission_ceiling"].update(filesystem_read=True, filesystem_write=True)
    initialize_task(store, root)


@pytest.mark.parametrize("valid", [True, False])
def test_native_policy_reuses_original_view_and_response_after_reopen(tmp_path, monkeypatch, valid):
    decision = {"schema_version": "edara.agent-policy-decision/v2", "decision_type": "pause",
                "selected_action_id": "action-pause" if valid else "invented-action",
                "reason_code": "fixture_pause", "add_nodes": [], "research_intent": None}
    raw = json.loads(response_bytes())
    raw["choices"][0]["message"]["content"] = json.dumps(decision)
    requests = []
    fake_http(monkeypatch, json.dumps(raw).encode(), requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    with create(tmp_path) as store:
        initialize_policy(store)
        view = _native_view() | {"source_state_ref": store.head().as_dict()}
        model = NativePolicyModel(transport(store, ledger), context_factory=context_factory, parameters=PARAMETERS)
        if valid:
            assert model.decide(view) == decision
        else:
            from edara.errors import ArtifactValidationError
            with pytest.raises(ArtifactValidationError):
                model.decide(view)
        call_id = model.last_call_id
        assert ModelCallJournal(store).record(call_id)["phase"] == "received"
    with reopen(tmp_path) as store:
        model = NativePolicyModel(transport(store, ledger), context_factory=context_factory, parameters=PARAMETERS)
        from edara.agent.policy import validate_agent_policy_view_v3

        assert model.pending_view() == validate_agent_policy_view_v3(view)
        if valid:
            assert model.decide(view) == decision
        else:
            from edara.errors import ArtifactValidationError
            with pytest.raises(ArtifactValidationError):
                model.decide(view)
        assert len(requests) == 1
        assert json.loads(requests[0]["messages"][1]["content"])["query"].find(view["source_state_ref"]["run_id"]) >= 0
        with pytest.raises(StateStoreError, match="current fixed state"):
            model.decide(view | {"objective": "changed decision request"})
        assert store.verify()["verdict"] == "passed"
