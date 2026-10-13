"""Crash windows must reuse durable responses and commits after reopening."""
import pytest

from edara.framework.domain.contracts import FrameworkError, InjectedCrash
from edara.framework.domain.kernel import Kernel
from edara.framework.runtime.graph import run
from edara.framework.storage.calls import CallJournal
from edara.framework.storage.repository import ResearchStore


def crash_at(boundary):
    def crash(actual):
        if actual == boundary:
            raise InjectedCrash(boundary)
    return crash


@pytest.mark.parametrize("boundary", ("after_response_saved", "after_science_commit"))
def test_durable_boundary_recovers_once(tmp_path, boundary):
    root = tmp_path / "run"
    with ResearchStore.create(root, "supplement_supported") as store:
        calls = CallJournal(store, fault=crash_at(boundary))
        with pytest.raises(InjectedCrash, match=boundary):
            run(store, calls, Kernel(), fault=crash_at(boundary))
        original_calls = calls.rows()
        original_artifacts = store.delivery().artifacts
        original_decisions = store.delivery().decisions
        assert original_calls
        if boundary == "after_response_saved":
            assert original_calls[-1]["response"] is not None
        else:
            assert original_artifacts

    with ResearchStore(root) as store:
        calls = CallJournal(store)
        delivery = run(store, calls, Kernel(), resume=True)
        assert tuple(item.action for item in delivery.decisions) == (
            "supplement", "design", "stop"
        )
        rows = {row["operation_id"]: row for row in calls.rows()}
        for old in original_calls:
            new = rows[old["operation_id"]]
            assert new["request"] == old["request"]
            assert new["response"] == old["response"]
            assert new["send_count"] == old["send_count"] == 1
        for artifact in original_artifacts:
            assert delivery.artifacts.count(artifact) == 1
        for decision in original_decisions:
            assert delivery.decisions.count(decision) == 1
        assert len({item.artifact_id for item in delivery.artifacts}) == 2
        assert len({item.decision_id for item in delivery.decisions}) == 3
        assert all(row["send_count"] == 1 for row in rows.values())


def test_dispatch_without_saved_response_stays_unknown_and_is_not_resent(tmp_path):
    root = tmp_path / "run"
    with ResearchStore.create(root, "supported") as store:
        calls = CallJournal(store, fault=crash_at("after_dispatch"))
        with pytest.raises(InjectedCrash, match="after_dispatch"):
            run(store, calls, Kernel())
        before = calls.rows()
        assert len(before) == 1
        assert before[0]["send_count"] == 1
        assert before[0]["response"] is None

    for _ in range(2):
        with ResearchStore(root) as store:
            calls = CallJournal(store)
            with pytest.raises(FrameworkError) as error:
                run(store, calls, Kernel(), resume=True)
            assert "unknown" in error.value.code
            after = calls.rows()
            assert len(after) == 1
            assert after[0]["operation_id"] == before[0]["operation_id"]
            assert after[0]["send_count"] == 1
            assert after[0]["response"] is None
            assert not store.delivery().artifacts
