"""The same research objective must change route when its evidence changes."""
import json

import pytest
from langchain_core.messages import HumanMessage
from langsmith.run_helpers import get_tracing_context

from edara.framework.domain.kernel import Kernel
from edara.framework.providers.fake import FakeResearchModel
from edara.framework.runtime.graph import run
from edara.framework.storage.calls import CallJournal
from edara.framework.storage.repository import ResearchStore


ROUTES = (
    ("supplement_supported", ("supplement", "design", "stop")),
    ("supported", ("design", "stop")),
    ("contradicted", ("stop",)),
    ("supplement_contradicted", ("supplement", "stop")),
    ("no_progress", ("supplement", "supplement", "stop")),
)


@pytest.mark.parametrize("profile,expected", ROUTES)
def test_observation_drives_route(tmp_path, profile, expected):
    with ResearchStore.create(tmp_path / "run", profile) as store:
        calls = CallJournal(store)
        delivery = run(store, calls, Kernel())

        assert tuple(item.action for item in delivery.decisions) == expected
        assert delivery.terminal_reason
        assert delivery.decisions[-1].action == "stop"
        for decision in delivery.decisions:
            assert decision.reason
            assert decision.action in decision.legal_actions
            assert decision.observation.materials
        assert all(receipt.status == "recorded" for receipt in delivery.receipts)
        assert delivery.review_status == "not_reviewed"
        assert delivery.experiment_status == "not_run"
        assert delivery.scientific_acceptance is False
        assert delivery.paid_cost_usd == 0
        assert delivery.provider_mode == "fake"
        assert calls.rows()
        assert all(row["send_count"] == 1 for row in calls.rows())
        assert all(row["response"] is not None for row in calls.rows())

        if profile == "no_progress":
            assert delivery.decisions[-1].observation.no_progress == 2
            assert not any(item.kind == "design" for item in delivery.artifacts)
        if "contradicted" in profile:
            assert not any(item.kind == "design" for item in delivery.artifacts)
            assert delivery.issues


def test_all_fixtures_share_one_goal(tmp_path):
    goals = set()
    for profile, _ in ROUTES:
        with ResearchStore.create(tmp_path / profile, profile) as store:
            goals.add(store.root_task().goal)
    assert len(goals) == 1


def test_worker_reads_are_bound_and_evidence_does_not_close_issue(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        initial_issues = {item.issue_id for item in store.delivery().issues}
        calls = CallJournal(store)
        delivery = run(store, calls, Kernel())
        evidence = next(item for item in delivery.artifacts if item.kind == "evidence")
        design = next(item for item in delivery.artifacts if item.kind == "design")

        assert initial_issues
        assert initial_issues <= {item.issue_id for item in delivery.issues}
        assert all(item.status == "open" for item in delivery.issues)
        assert delivery.review_status == "not_reviewed"
        assert {item.kind for item in delivery.artifacts} == {"evidence", "design"}
        assert evidence.dependencies == store.read_set(evidence.task_id)
        assert design.dependencies == store.read_set(design.task_id)
        assert len(evidence.dependencies) >= 2
        assert set(evidence.sources) <= {ref.source_id for ref in evidence.dependencies}

        worker_rows = [row for row in calls.rows() if row["task_id"] == evidence.task_id]
        assert len(worker_rows) >= 3  # locate, read, then produce a draft
        first_prompt = next(message["data"]["content"]
                            for message in worker_rows[0]["request"]["messages"]
                            if message["type"] == "human")
        initial_materials = json.loads(first_prompt)["initial_materials"]
        primary = next(ref for ref in evidence.dependencies if ref.source_id == "primary")
        assert initial_materials == [{
            "source_id": primary.source_id, "version": primary.version,
            **store.blobs.get(primary.content),
        }]
        actual_messages = json.dumps([row["request"] for row in worker_rows])
        assert "list_materials" in actual_messages
        assert "read_material" in actual_messages
        assert "supplement_supported" not in actual_messages
        commit = next(item for item in delivery.receipts if item.artifact == evidence)
        assert any(commit.commit_id in row["consumed_by"] for row in worker_rows)


def test_completed_run_is_replayable_without_new_calls(tmp_path):
    root = tmp_path / "run"
    with ResearchStore.create(root, "supported") as store:
        calls = CallJournal(store)
        before = run(store, calls, Kernel())
        rows = calls.rows()
    with ResearchStore(root) as store:
        calls = CallJournal(store)
        after = run(store, calls, Kernel(), resume=True)
        assert after == before
        assert calls.rows() == rows


def test_policy_and_worker_disable_host_tracing_inside_model_context(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    original_generate = FakeResearchModel._generate
    seen_roles = set()

    def checked_generate(self, messages, *args, **kwargs):
        # Check at the actual provider boundary, after entering the worker's
        # independent Context. The autouse fixture also denies socket access.
        assert get_tracing_context()["enabled"] is False
        prompt = next(message for message in messages if isinstance(message, HumanMessage))
        seen_roles.add(json.loads(prompt.content)["role"])
        return original_generate(self, messages, *args, **kwargs)

    monkeypatch.setattr(FakeResearchModel, "_generate", checked_generate)
    with ResearchStore.create(tmp_path / "run", "supported") as store:
        delivery = run(store, CallJournal(store), Kernel())
        assert delivery.terminal_reason
    assert seen_roles == {"policy", "design"}
