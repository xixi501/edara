import pytest

from edara.agent.supplement_lifecycle import (
    can_close_gap,
    downstream_recompute_required,
    gap_status_after_attempt,
    fulltext_status,
    promotion_scope,
    transition_state,
)
from edara.errors import ArtifactValidationError


def test_metadata_and_evidence_promotion_rules():
    assert promotion_scope({"verdict": "accepted", "access_locations": []}, requested="triage") == "triage"
    assert promotion_scope({"verdict": "support_only"}, requested="evidence") == "proxy"
    with pytest.raises(ArtifactValidationError):
        promotion_scope({"verdict": "accepted", "access_locations": []}, requested="evidence")
    assert promotion_scope(
        {"verdict": "accepted", "access_locations": [{"location_type": "arxiv_pdf"}]},
        requested="evidence",
    ) == "evidence"


def test_failure_states_and_gap_closure_are_bounded():
    assert gap_status_after_attempt(candidate_count=0, unavailable_count=1) == "inconclusive_provider"
    assert gap_status_after_attempt(candidate_count=0, unavailable_count=0) == "no_seed_found"
    assert not can_close_gap("evidence_reviewed", atoms_reviewed=False, relations_reviewed=True)
    assert can_close_gap("evidence_reviewed", atoms_reviewed=True, relations_reviewed=True)
    assert downstream_recompute_required(old_gap_status="no_seed_found", new_gap_status="evidence_reviewed")


def test_state_transitions_are_append_only_and_fulltext_is_explicit():
    initial = {
        "gap_id": "gap-1",
        "request_sha256": "a" * 64,
        "candidate_ids": ["paper-1"],
        "evidence_candidate_ids": ["paper-1"],
    }
    pending = transition_state(initial, status="evidence_pending")
    reviewed = transition_state(pending, status="evidence_reviewed")
    assert pending["state_id"] != reviewed["state_id"]
    assert reviewed["request_sha256"] == initial["request_sha256"]
    assert fulltext_status(
        evidence_candidate_ids=["paper-1"],
        acquired_candidate_ids=[],
        attempted_candidate_ids=["paper-1"],
    ) == ("partial_fulltext_unavailable", "fulltext_unavailable")
    assert fulltext_status(
        evidence_candidate_ids=["paper-1"],
        acquired_candidate_ids=["paper-1"],
        attempted_candidate_ids=["paper-1"],
    ) == ("evidence_pending", None)


def _cursor_store(path):
    from edara.agent.store_v2 import AgentStateStoreV2, ObjectCodec
    from edara.agent.research_workspace_v2 import RESEARCH_CODECS
    from edara.agent.supplement_lifecycle import validate_transition
    return AgentStateStoreV2.create(path,
        codecs=(*RESEARCH_CODECS, ObjectCodec("fixture", "edara.cursor-fixture/v1", dict, "artifact_json")),
        validators={"supplement": validate_transition},
        source_manifest={"fixture": "atomic supplemental state; no external calls"})


def _cursor_batch(store, request=None, state=None, *, label="one"):
    from edara.agent.research_evidence_contracts import (
        build_literature_retrieval_request_v2, build_supplement_retrieval_state_v2,
    )
    from edara.agent.store_v2 import CommitBatch, StateUpdate
    from edara.agent.supplement_lifecycle import prepare_cursor_updates
    source = store.head().as_dict()
    if request is None:
        request = build_literature_retrieval_request_v2(
            gap_id="gap-" + label, parent_task_id="task-fixture", direction_id="direction-" + label,
            target_artifact_kind="evidence_gap", target_artifact_sha256="a" * 64,
            source_state_ref=source, purpose="evidence_support", usage_scope="evidence",
            required_evidence_level="source_bound", allowed_providers=["arxiv"])
    request_ref = store.put_object("research_artifact", request)
    if state is None:
        state = build_supplement_retrieval_state_v2(
            gap_id=request["gap_id"], request_sha256=request_ref.sha256,
            source_state_ref=source, status="candidates_found", candidate_ids=["paper-" + label])
    state_ref = store.put_object("research_artifact", state)
    prepared = store.put_object("fixture", {"schema_version": "edara.cursor-fixture/v1",
        "invocation": {"source_state_ref": source}})
    execution = store.put_object("fixture", {"schema_version": "edara.cursor-fixture/v1",
        "prepared_ref": prepared.as_dict()})
    updates = [StateUpdate("research_artifacts", state_ref.sha256, state_ref),
               StateUpdate("executions", label, execution)]
    if store.view().reference("research_artifacts", request_ref.sha256) is None:
        updates.append(StateUpdate("research_artifacts", request_ref.sha256, request_ref))
    batch = CommitBatch(tuple(updates), (prepared, request_ref, state_ref))
    return request, state_ref, CommitBatch((*batch.updates, *prepare_cursor_updates(store, batch)), batch.audit_refs)


def test_cursor_tracks_interleaved_requests_and_historical_view_in_commit_order(tmp_path):
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
    from edara.agent.research_evidence_contracts import build_supplement_retrieval_state_v2
    from edara.agent.supplement_lifecycle import latest_state
    with _cursor_store(tmp_path) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[])
        request_a, first, batch = _cursor_batch(store, label="a")
        historical = store.commit(store.head(), batch)
        request_b, other, batch = _cursor_batch(store, label="b")
        store.commit(store.head(), batch)
        previous = store.read_object(first)
        # Deliberately pick a later state whose hash sorts BEFORE the old one.
        for index in range(1000):
            state = build_supplement_retrieval_state_v2(
                gap_id=previous["gap_id"], request_sha256=previous["request_sha256"],
                source_state_ref=store.head().as_dict(), status="screened",
                candidate_ids=["paper-a", f"paper-extra-{index}"])
            ref = store.put_object("research_artifact", state)
            if ref.sha256 < first.sha256:
                break
        else:
            raise AssertionError("Fixture did not find reversed hash order")
        _, current, batch = _cursor_batch(store, request_a, state, label="a2")
        store.commit(store.head(), batch)
        assert latest_state(workspace, request_id=request_a["request_id"])[0] == current.sha256
        assert latest_state(workspace, request_id=request_b["request_id"])[0] == other.sha256
        assert latest_state(workspace, request_id=request_a["request_id"], reference=historical)[0] == first.sha256
        assert store.view().get("supplement_requests", request_a["request_id"])["transition_index"] == 1


@pytest.mark.parametrize("omitted", ["supplement_requests", "research_artifacts"])
def test_cursor_and_state_must_commit_atomically(tmp_path, omitted):
    from edara.agent.store_v2 import CommitBatch, StateStoreError
    with _cursor_store(tmp_path) as store:
        request, state, batch = _cursor_batch(store)
        source = store.head()
        invalid = CommitBatch(tuple(u for u in batch.updates
            if not (u.collection == omitted and (omitted != "research_artifacts" or u.key == state.sha256))), batch.audit_refs)
        with pytest.raises(StateStoreError):
            store.commit(source, invalid)
        assert store.head() == source
        assert store.view().get("supplement_requests", request["request_id"]) is None


def test_required_supplement_write_failure_keeps_request_gap_and_status(tmp_path, monkeypatch):
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
    from edara.agent.supplement_lifecycle import advance_state, SupplementStateError
    from edara.agent.store_v2 import StateStoreError
    with _cursor_store(tmp_path) as store:
        request, state, batch = _cursor_batch(store)
        store.commit(store.head(), batch)
        workspace = ResearchWorkspaceV2(store, input_refs=[])
        def fail(value):
            raise StateStoreError("storage fault")
        monkeypatch.setattr(workspace, "write_json", fail)
        with pytest.raises(SupplementStateError, match="gap=gap-one status=screened") as error:
            advance_state(workspace, request_id=request["request_id"],
                          source_state_ref=store.head().as_dict(), status="screened")
        assert request["request_id"] in str(error.value)
        assert store.view().get("supplement_requests", request["request_id"])["current_state_ref"] == state.as_dict()
