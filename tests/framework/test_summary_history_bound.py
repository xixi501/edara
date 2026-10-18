"""Summary history is bounded without mutating scientific receipts."""

from langchain_core.messages import HumanMessage, ToolMessage, messages_to_dict

from edara.framework.context.middleware import _bounded_summary_history
from edara.framework.storage.blobs import canonical


def test_short_history_is_quoted_unchanged():
    messages = [HumanMessage(content="one", id="m1"), ToolMessage(content="two", tool_call_id="t1", id="m2")]
    payload, omitted = _bounded_summary_history(messages, limit=100_000)
    assert omitted == 0
    assert payload == messages_to_dict(messages)


def test_long_history_keeps_newest_complete_messages():
    messages = [HumanMessage(content="x" * 20_000, id=f"m{i}") for i in range(10)]
    payload, omitted = _bounded_summary_history(messages, limit=55_000)
    assert omitted > 0
    assert payload[-1]["data"]["content"].startswith("x")
    assert len(canonical(payload)) <= 55_000


def test_oversized_single_message_becomes_metadata_not_content():
    message = ToolMessage(content="z" * 100_000, tool_call_id="call", id="m")
    payload, omitted = _bounded_summary_history([message], limit=1_000)
    assert omitted == 0
    assert len(payload) == 1
    assert payload[0]["kind"] == "omitted_working_message"
    assert payload[0]["role"] == "tool"
    assert payload[0]["id"] == "m"
    assert payload[0]["content_bytes"] > 100_000
