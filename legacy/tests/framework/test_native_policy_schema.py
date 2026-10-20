"""Native function-schema admission before actual Policy memory decisions."""
import base64
from copy import deepcopy
import hashlib
import json

import pytest
from langchain_core.messages import HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig, RawModelResponse
from edara.framework.domain.policy_output import PolicyOutputContract
from edara.framework.profiles.live import preview, settings
from edara.framework.providers import live
from edara.framework.storage import live_repository
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.user_materials import prepare_user_materials
from edara.framework.storage.workspace import Workspace
from test_live_execution import Clock
from test_live_policy_contract import observation, assignment
from test_live_policy_runtime import turn
from test_live_profile import public_case, PARSER
from test_live_provider import config, profile
from test_user_materials import Parser


EXTRACT = {"action": "dispatch", "role": "evidence", "work_kind": "extract", "targets": ["method"]}
REASON = "Read the supplied originals before interpreting their evidence."


def native_schema_gate(body):
    """Reproduce the observed endpoint's root-type requirement, not its full validator."""
    for tool in body.get("tools", ()):
        parameters = tool["function"]["parameters"]
        if parameters.get("type") != "object":
            raise ValueError("Native function parameters require explicit type object")


@pytest.mark.parametrize("offers", [
    [EXTRACT],
    [EXTRACT, {"action": "stop"}, {"action": "dispatch", "assignments": [assignment("candidate-a")]}],
])
def test_native_policy_schema_preserves_complete_dynamic_variants(offers):
    contract = PolicyOutputContract(deepcopy(offers), observation())
    tool = {"type": "function", "function": {"name": "DecisionDraft", "parameters": contract.schema}}
    prepared = live.prepare_call(profile(), [HumanMessage(content="Choose one offered action")], [tool])
    native_schema_gate(prepared.body)
    transmitted = prepared.body["tools"][0]["function"]["parameters"]
    assert transmitted["oneOf"] == contract.variants
    assert all(branch["type"] == "object" and branch["additionalProperties"] is False
               for branch in transmitted["oneOf"])
    assert contract.validate({**EXTRACT, "reason": REASON}).targets == ("method",)
    if len(offers) > 1:
        assert contract.validate({"action": "stop", "reason": REASON}).action == "stop"
        scoped = {**offers[2], "reason": REASON}
        assert contract.validate(scoped).assignments[0].subject_id == "candidate-a"
    else:
        with pytest.raises(FrameworkError) as rejected:
            contract.validate({"action": "stop", "reason": REASON})
        assert rejected.value.code == "illegal_action"
    with pytest.raises(FrameworkError) as rejected:
        contract.validate({**EXTRACT, "targets": ["unoffered-target"], "reason": REASON})
    assert rejected.value.code == "illegal_action"


def test_oneof_only_wrapper_is_not_a_native_function_parameter_object():
    contract = PolicyOutputContract([EXTRACT], observation())
    old_wrapper = {"title": contract.schema["title"], "oneOf": deepcopy(contract.variants)}
    # This is the de-identified shape of the saved attempt52 request. The
    # unchanged decision constraints remain valid, but its transport header is not.
    assert old_wrapper["oneOf"] == contract.schema["oneOf"]
    assert contract.validate({**EXTRACT, "reason": REASON}).work_kind == "extract"
    with pytest.raises(ValueError, match="explicit type object"):
        native_schema_gate({"tools": [{"type": "function", "function": {
            "name": "DecisionDraft", "parameters": old_wrapper}}]})


def provided_live_workspace(tmp_path, monkeypatch):
    case = public_case()
    frozen = LiveRunConfig.model_validate(preview(case, config().models, PARSER, material_protocol={
        "initial_materials": "user_provided", "supplemental_search": False,
        "required_reference_ids": [row["reference_id"] for row in case["references"]]})["config"])
    monkeypatch.setattr(live_repository, "validate_live_configuration",
        lambda cfg, parser: {"status": "ready", "settings": settings(cfg, parser)})
    clock = Clock()
    workspace = Workspace.create(tmp_path / "workspace", clock=clock, mode="live")
    repo = live_repository.create_live_run(workspace, "native-schema", frozen, PARSER)
    papers, titles = [], {}
    for index, reference in enumerate(case["references"]):
        raw = ("%PDF-1.7\n" + reference["title"] + "\n%%EOF").encode()
        path = tmp_path / f"paper-{index}.pdf"
        path.write_bytes(raw)
        checksum = hashlib.sha256(raw).hexdigest()
        titles[checksum] = reference["title"]
        papers.append({**reference, "path": str(path), "expected_sha256": checksum})
    assert prepare_user_materials(repo, {"documents": papers}, Parser(titles))["status"] == "ready"
    return repo, clock


def test_native_memory_tools_reach_real_extract_decision_after_schema_admission(tmp_path, monkeypatch):
    repo, clock = provided_live_workspace(tmp_path, monkeypatch)
    assert repo.legal_actions(repo.observe()) == [EXTRACT]
    sent = []

    async def sender(prepared, model):
        wire = json.loads(base64.b64decode(prepared.wire_base64))
        assert wire == prepared.body and prepared.response_protocol == "native"
        # The provider-shaped gate runs before any deterministic model answer.
        # A missing root type now fails this integration instead of being ignored.
        native_schema_gate(wire)
        sent.append(prepared)
        clock.advance()
        step = len(sent)
        if step == 1:
            name, arguments = "search_memory", {"query": "", "kind": "scientific"}
        elif step == 2:
            result = json.loads(wire["messages"][-1]["content"])["result"]
            name, arguments = "read_memory", {"memory_id": result["results"][0]["memory_id"]}
        else:
            assert step == 3
            name, arguments = "DecisionDraft", {**EXTRACT, "reason": REASON}
        message = {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"native-policy-{step}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        body = {"model": model.model, "choices": [{"finish_reason": "tool_calls", "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    monkeypatch.setattr(live, "send_raw", sender)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["admission_status"] == "admitted"
    assert result["decision"]["draft"]["work_kind"] == "extract" and len(sent) == 3
    worker = repo.task(result["decision"]["task_ids"][0])
    assert worker.work_kind == "extract" and len(repo.package(worker).document_ids) == 5
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and
               row["reserved_microusd"] == 0 for row in calls.rows())
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM consumption WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 3
        assert [row[0] for row in db.execute("SELECT name FROM tools WHERE run_id=? ORDER BY rowid", (repo.run_id,))] == [
            "search_memory", "read_memory"]
    before = calls.rows(), calls.ledger.summary()
    assert turn(repo, calls, resume=True)["decision"] == result["decision"]
    assert (calls.rows(), calls.ledger.summary()) == before and len(sent) == 3
