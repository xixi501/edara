"""Policy illegal-action recovery: persisted attempt must not start a new format repair."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.async_calls import AsyncCalls
from test_live_execution import install_sender, invoke, live_workspace


def test_policy_illegal_attempt_recovery_repro(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3)
    sent = install_sender(monkeypatch,
        (json.dumps({"action": "STOP", "reason": "Insufficient evidence"}), "stop", 10),
        (json.dumps({"action": "wait"}), "stop", 20),
        (json.dumps({"action": "dispatch", "reason": "Insufficient evidence"}), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()

    def validator(value):
        if value.get("action") == "dispatch":
            raise FrameworkError("illegal_action", "Action is absent from the current authorized offers")
        return value

    model = calls.repository.live_config().models["policy"]
    args = ("original", calls.repository.root_task(),
        [HumanMessage(content="The explicit public research question")], [],
        AIMessage(content="ignored"), FrameworkError("invalid_model_output", "Expected lower-case action"))
    kwargs = {"model_identity": f"edara-live:{model.profile_id}:{model.model}",
              "output_limit": 2048, "parameters": {}, "validator": validator}
    with pytest.raises(FrameworkError) as failure:
        asyncio.run(calls.repair_format(*args, **kwargs))
    assert failure.value.code == "illegal_action"
    assert failure.value.failed_operation_id == "original/format-repair-2"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        attempts = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])["attempts"]
        original = calls.repository._operation(db, "original", repo.root_task().task_id)
        repaired = calls.repository._operation(db, "original/format-repair-2", repo.root_task().task_id)
    assert [item["code"] for item in attempts] == ["scientific_change_in_format_repair", "illegal_action"]
    assert original["response_ref"] and repaired["response_ref"]
    # Recovery re-raises the persisted handoff and does not call the model again.
    with pytest.raises(FrameworkError) as resumed:
        asyncio.run(calls.repair_format(*args, **kwargs))
    assert resumed.value.code == "illegal_action"
    assert resumed.value.failed_operation_id == "original/format-repair-2"
    assert len(sent) == 3
    assert calls.ledger.summary()["spent_microusd"] == 500
