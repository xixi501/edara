"""Final focused guards for input identity and old-run directory isolation."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.domain.contracts import DecisionDraft, FrameworkError
from edara.framework.domain.kernel import Kernel
from edara.framework.storage.calls import CallJournal
from edara.framework.storage.repository import ResearchStore


def test_policy_requires_one_unambiguous_observation(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        task = store.root_task()
        old = store.observe()
        store.put_material("primary", "unknown", "Changed applicability wording.")
        current = store.observe()
        messages = [HumanMessage(content=json.dumps({
            "role": "policy", "goal": task.goal, "round_index": 0,
            "observation": obs.model_dump(mode="json"),
            "legal_actions": list(Kernel().legal_actions(obs)),
        })) for obs in (old, current)]
        draft = DecisionDraft(action="supplement", reason="Inspect missing conditions.")
        calls = CallJournal(store)
        calls.invoke("ambiguous", task, messages, [], lambda: AIMessage(content=draft.model_dump_json()))
        with pytest.raises(FrameworkError, match="different observation") as error:
            store.record_decision(0, draft, current, ("ambiguous",))
        assert error.value.code == "unbound_observation"
        assert not store.delivery().decisions
        assert not calls.rows()[0]["consumed_by"]


@pytest.mark.parametrize("nested", (False, True))
def test_existing_legacy_run_and_its_children_are_not_writable(tmp_path, nested):
    old = tmp_path / "old"
    marker = old / "control" / "agent" / "v2"
    marker.mkdir(parents=True)
    sentinel = marker / "state.sqlite3"
    sentinel.write_bytes(b"unchanged old data")
    target = old / "new" if nested else old
    with pytest.raises(FrameworkError) as error:
        ResearchStore.create(target, "supported")
    assert error.value.code == "unsafe_path"
    assert sentinel.read_bytes() == b"unchanged old data"
    assert not (old / "new").exists()


def test_new_run_rejects_a_source_repository(tmp_path):
    repo = tmp_path / "source"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(FrameworkError) as error:
        ResearchStore.create(repo / "run", "supported")
    assert error.value.code == "unsafe_path"
    assert not (repo / "run").exists()
