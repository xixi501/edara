"""List-valued science tools retain exact JSON at the native live boundary."""
import base64
import json

from langchain_core.messages import ToolMessage

from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.providers.science_fake import ScienceFakeModel, visible, _outputs
from live_candidate_fixture import LiveCandidateFixture, wire_messages
import test_live_execution


def reply(prepared, profile, name, arguments, identity):
    body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None, "tool_calls": [{"id": identity, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}]}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body).encode()).decode())


def test_empty_artifact_tool_is_json_text_and_needs_no_model_repair(tmp_path, monkeypatch):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    base = fixture.send
    returned = []

    async def sender(prepared, profile):
        if not any(tool["function"]["name"] == "ScienceDraft" for tool in prepared.body.get("tools", ())):
            return await base(prepared, profile)
        fixture.sent.append(prepared)
        fixture.clock.advance()
        messages = wire_messages(prepared.body["messages"])
        _, context, tools = visible(messages)
        outcomes = [message for message in messages if isinstance(message, ToolMessage) and message.name == "artifacts"]
        if not outcomes:
            name, value = "artifacts", {}
        else:
            assert outcomes[-1].content == "[]"
            assert _outputs(tools, "artifacts") == [[]]
            returned.append(outcomes[-1].content)
            name, value = "ScienceDraft", {"kind": "acquire", "text": "The empty artifact directory supplied no source evidence.",
                "gap_results": [{"gap_id": identity, "status": "unable", "span_ids": [],
                    "explanation": "No acquisition was performed; the original evidence gap remains open."}
                    for identity in context["package"]["acquisition_intent"]["request"]["gap_ids"]]}
        return reply(prepared, profile, name, value, f"empty-artifacts-{len(fixture.sent)}")

    monkeypatch.setattr(live, "send_raw", sender)
    task = fixture.dispatch("acquire")
    fixture.execute(task)
    assert returned == ["[]"]
    assert fixture.repo.receipt(task.task_id).status == "recorded"
    assert not fixture.repo.inspect("artifact")
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == 2 and all(row["send_count"] == 1 and row["cost_microusd"] == 140 for row in rows)
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0


def test_empty_and_nonempty_ranking_and_artifact_results_preserve_native_tool_semantics(tmp_path, monkeypatch):
    preview = test_live_execution.preview
    def configured(*args, **kwargs):
        value = preview(*args, **kwargs)
        value["config"]["review_batch_objects"] = 1
        return value
    monkeypatch.setattr(test_live_execution, "preview", configured)
    original = ScienceFakeModel._science_worker
    def model(messages):
        prompt, _, tools = visible(messages)
        if prompt["work_kind"] == "review" and not _outputs(tools, "artifacts"):
            return "artifacts", {}
        return original(messages)
    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(model))
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    base, rankings, artifacts = fixture.send, [], []

    async def sender(prepared, profile):
        messages = wire_messages(prepared.body["messages"])
        _, context, _ = visible(messages)
        for message in messages:
            if not isinstance(message, ToolMessage) or message.name not in {"rank_evidence", "artifacts"}:
                continue
            assert isinstance(message.content, str)
            value = json.loads(message.content)
            if message.name == "rank_evidence":
                assert isinstance(value, list)
                if not value:
                    assert message.content == "[]"
                else:
                    assert all(set(item) == {"pair_id", "atom_id", "statement_id", "score"} for item in value)
                rankings.append(value)
            else:
                task = fixture.repo.task(context["package"]["task_id"])
                assert value == fixture.repo.artifacts(task)
                artifacts.append(value)
        return await base(prepared, profile)

    monkeypatch.setattr(live, "send_raw", sender)
    for kind in ("acquire", "extract"):
        fixture.execute(fixture.dispatch(kind))
    reviewers = []
    while fixture.repo.observe().research[0]["review_pending"]:
        task = fixture.dispatch("review")
        fixture.execute(task)
        reviewers.append(task.task_id)
    assert len(reviewers) == 3
    assert [] in rankings and any(rankings) and artifacts
    assert len(fixture.repo.inspect("review")) == 3
    rows = [row for row in fixture.calls.rows() if row["task_id"] in reviewers]
    assert len(rows) == 5 * len(reviewers)
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0] == 0
