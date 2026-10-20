import asyncio
import copy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import SelectionCandidate
from edara.framework.providers.decisions import Selector, FixtureDecisionsTransport


class RecordedCalls:
    def __init__(self):
        self.rows = {}
        self.sends = 0

    async def raw(self, operation, task, request, send, **kwargs):
        if operation in self.rows:
            prior, response = self.rows[operation]
            if request != prior:
                raise FrameworkError("operation_conflict", "Prepared selection plan changed")
            return response
        self.sends += 1
        response = await send()
        self.rows[operation] = copy.deepcopy((request, response))
        return response


def candidates():
    return tuple(SelectionCandidate(candidate_id=f"span-{i}", text="method test" if i < 8 else "negative finding",
                                    required=i == 8) for i in range(9))


def test_jev_complete_batches_replay_and_required_negative():
    calls = RecordedCalls()
    selector = Selector("jev", calls, FixtureDecisionsTransport(), batch_size=3)

    async def run():
        first = await selector.select(None, "choose", "method test", candidates(), 2)
        replay = await selector.select(None, "choose", "method test", candidates(), 2)
        assert first == replay
        assert len(first.scores) == 9
        assert "span-8" in first.selected_ids
        assert len(first.operation_ids) == 3
        with pytest.raises(FrameworkError, match="changed"):
            await selector.select(None, "choose", "changed question", candidates(), 2)

    asyncio.run(run())
    assert calls.sends == 3
    assert all(len(request["selection_plan"]["candidates"]) == 9 for request, _ in calls.rows.values())
    assert all(response["simulation_cost_microusd"] > 0 for _, response in calls.rows.values())


@pytest.mark.parametrize("invalid", ["missing", "nan", "legend", "distribution", "model"])
def test_protocol_errors_are_explicit_and_do_not_fallback(invalid):
    calls = RecordedCalls()

    async def bad(payload):
        result = await FixtureDecisionsTransport()(payload)
        answer = result["answers"]["c0000"]
        if invalid == "missing":
            result["answers"].pop("c0000")
        elif invalid == "nan":
            answer["score"] = float("nan")
        elif invalid == "legend":
            answer["legend"]["0"] = "different meaning"
        elif invalid == "distribution":
            answer["probabilities"] = {str(i): 1 for i in range(5)}
        else:
            result["model"] = "chat-model"
        return result

    selector = Selector("jev", calls, bad)
    with pytest.raises(FrameworkError, match="Decisions|score|Answers|distribution"):
        asyncio.run(selector.select(None, "bad", "method", candidates(), 2))
    assert calls.sends == 1
    assert "bad/batch/0" in calls.rows  # malformed raw response remains saved


def test_lexical_no_calls_and_no_selector_fallback():
    result = asyncio.run(Selector("lexical").select(None, "lex", "method test", candidates(), 0))
    assert result.selected_ids == ("span-8",)
    assert len(result.scores) == 9
    assert result.operation_ids == ()
    with pytest.raises(FrameworkError, match="explicit"):
        Selector("jev")


def test_complete_batch_preflight_before_any_provider_send():
    calls = RecordedCalls()
    pool = (*candidates(), SelectionCandidate(candidate_id="too-long", text="x" * 30000))
    with pytest.raises(FrameworkError, match="complete candidate"):
        asyncio.run(Selector("jev", calls, FixtureDecisionsTransport()).select(None, "large", "method", pool, 2))
    assert calls.sends == 0


def test_repeated_candidate_is_rejected_before_sending():
    calls = RecordedCalls()
    pool = (candidates()[0], candidates()[0])
    with pytest.raises(FrameworkError, match="unique"):
        asyncio.run(Selector("jev", calls, FixtureDecisionsTransport()).select(None, "dup", "method", pool, 2))
    assert calls.sends == 0
