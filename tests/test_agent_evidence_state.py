from copy import deepcopy
import pytest
from edara.agent.evidence_state import read_evidence, validate_source_evidence
from edara.agent.store_v2 import CommitBatch, StateStoreError, StateUpdate, ObjectRef
from edara.agent.call_journal import ModelCallJournal
from edara.agent.plan_state import read_plan
from evidence_fixture import open_store, setup, until_review, execute, commit_batch, next_invocation, EVIDENCE_COVERAGE_CAPABILITY
from evidence_fixture import second_branch, retire_first_branch, resume_in_new_process


def test_evidence_atomic_sources_conflict_and_gap_history(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, transport = setup(store, initialize=True)
        skill, call, prepared = until_review(store, registry, reviewer)
        result, batch = execute(store, skill, call, prepared, reviewer, commit=False)
        before = store.head()
        assert read_evidence(store.view()) == []
        evidence = [u for u in batch.updates if u.collection == "evidence"]
        assert evidence
        with pytest.raises(StateStoreError, match="Evidence updates"):
            commit_batch(store, CommitBatch(tuple(u for u in batch.updates if u not in evidence), batch.audit_refs), reviewer.model.call_ids)
        assert store.head() == before
        committed = commit_batch(store, batch, reviewer.model.call_ids)
        records = read_evidence(store.view())
        assert {store.read_object(ObjectRef.parse(e["artifact"]))["relation"] for e in records} == {"supports", "contradicts"}
        assert all(e["source_attempt"] and e["bindings"]["source_objects"] for e in records)
        assert transport.sends == 1
        with pytest.raises(StateStoreError):
            store.commit(store.head(), CommitBatch((evidence[0],)))
        for _ in range(5):
            skill, call, prepared = next_invocation(store, registry)
            execute(store, skill, call, prepared, reviewer)
            if call["capability_id"] == EVIDENCE_COVERAGE_CAPABILITY:
                break
        assert store.view().references("pivot_cases")
        assert read_evidence(store.view()) == records
        assert read_evidence(store.view(before)) == []
        assert read_evidence(store.view(committed)) == records
        assert store.verify()["verdict"] == "passed"
    with open_store(tmp_path) as store:
        assert read_evidence(store.view()) == records


def test_reviewer_response_cannot_be_rewritten_into_evidence(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        skill, call, prepared = until_review(store, registry, reviewer)
        def forge(relations, receipt):
            accepted = [row for row in relations if row["status"] == "accepted"]
            assert accepted
            accepted[0]["reason_code"] = "fabricated_after_response"
        reviewer.mutate = forge
        with pytest.raises(StateStoreError, match="original reviewer response"):
            execute(store, skill, call, prepared, reviewer)
        assert read_evidence(store.view()) == []
        assert ModelCallJournal(store).usage_summary()["saved_responses"] == 1


def test_source_retirement_preserves_independent_branch_and_history(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        execute(store, *until_review(store, registry, reviewer), reviewer)
        first = read_evidence(store.view())
        second_branch(store, registry, reviewer)
        before = store.head()
        all_records = read_evidence(store.view())
        assert len(all_records) > len(first)
        retire_first_branch(store, registry, reviewer)
        after = read_evidence(store.view(), include_invalidated=True)
        invalidated = [e for e in after if e["status"] == "invalidated"]
        retained = read_evidence(store.view())
        assert invalidated and retained
        assert {e["evidence_id"] for e in invalidated} == {e["evidence_id"] for e in first}
        assert read_evidence(store.view(before)) == all_records
        assert store.verify()["verdict"] == "passed"


def test_plan_revision_atomically_invalidates_retired_evidence(tmp_path):
    from edara.agent.plan_state import prepare_plan_updates
    from test_agent_kernel_contracts import NOW

    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        execute(store, *until_review(store, registry, reviewer), reviewer)
        record = read_evidence(store.view())[0]
        dependency = record["dependency_node_ids"][0]
        plan = read_plan(store.view())
        retired = {dependency}
        changed = True
        while changed:
            changed = False
            for node in plan["nodes"]:
                if (
                    node["node_id"] not in retired
                    and set(node["dependencies"]) & retired
                ):
                    retired.add(node["node_id"])
                    changed = True
        nodes = [
            {**node, "state": "invalidated"}
            if node["node_id"] == dependency
            else {**node, "state": "superseded"}
            if node["node_id"] in retired
            else node
            for node in plan["nodes"]
        ]
        updates = prepare_plan_updates(
            store,
            expected_head=store.head(),
            plan_id=plan["plan_id"],
            nodes=nodes,
            created_at=NOW,
        )
        from edara.agent.evidence_state import prepare_evidence_updates

        batch = CommitBatch(
            updates,
            reason="test_plan_revision_retires_evidence",
        )
        updates = (*updates, *prepare_evidence_updates(store, batch))
        store.commit(
            store.head(),
            CommitBatch(updates, reason="test_plan_revision_retires_evidence"),
        )
        assert read_evidence(store.view()) == []
        invalidated = read_evidence(store.view(), include_invalidated=True)
        assert invalidated
        assert all(item["status"] == "invalidated" for item in invalidated)
        assert {
            ObjectRef.parse(item["invalidation_trigger"]).kind
            for item in invalidated
        } == {"plan_header"}


def test_received_review_resumes_in_new_process_once(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, transport = setup(store, initialize=True)
        prepared = until_review(store, registry, reviewer)
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            execute(store, *prepared, reviewer)
        assert read_evidence(store.view()) == []
        assert transport.sends == 1
        assert ModelCallJournal(store).usage_summary()["saved_responses"] == 1
    result = resume_in_new_process(tmp_path)
    assert result["sends"] == 0 and result["evidence"]
    assert result["budget_before"] == result["budget_after"]
    assert result["budget_after"]["scientific_reviewer"]["calls"] == 1
    assert result["audit"]["verdict"] == "passed"


def test_evidence_forgery_scope_and_corruption_are_rejected(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        _, batch = execute(store, *until_review(store, registry, reviewer), reviewer, commit=False)
        entry = next(u for u in batch.updates if u.collection == "evidence")
        evidence = store.read_object(entry.value)
        from edara.agent.evidence_state import _materials, _source_objects
        statement = store.read_object(ObjectRef.parse(evidence["bindings"]["statement"]))
        with pytest.raises(StateStoreError, match="offsets"):
            _source_objects(_materials(store.view()), parsed_sha=statement["parsed_paper_sha256"],
                candidate_id=statement["candidate_id"], chunk_id=statement["chunk_id"], quote=statement["exact_quote"],
                start=statement["char_start"] + 1, end=statement["char_end"] + 1)
        for field, value in (("target_atom_id", "technical-atom-unrelated"), ("dependency_node_ids", ["unrelated-node"])):
            changed = dict(evidence, **{field: value})
            forged = StateUpdate("evidence", entry.key, store.put_object("evidence", changed))
            with pytest.raises(StateStoreError, match="Evidence version"):
                commit_batch(store, CommitBatch(tuple(forged if u == entry else u for u in batch.updates), batch.audit_refs), reviewer.model.call_ids)
        other = deepcopy(evidence)
        other["bindings"]["statement"]["run_id"] = "run-other"
        with pytest.raises(StateStoreError, match="crosses run"):
            validate_source_evidence(other)
        before = store.view()
        commit_batch(store, batch, reviewer.model.call_ids)
        with pytest.raises(StateStoreError, match="fixed read scope"):
            before.read_object(entry.value)
        assert read_evidence(store.view(), target_atom_id="absent-atom") == []
        record = read_evidence(store.view())[0]
        raw_ref = next(ObjectRef.parse(r) for r in record["bindings"]["source_objects"] if r["kind"] == "research_pdf")
        store._blob_path(raw_ref.sha256).write_bytes(b"corrupt synthetic PDF")
        with pytest.raises(StateStoreError):
            read_evidence(store.view())
        with pytest.raises(StateStoreError):
            store.verify()


def test_insufficient_review_preserves_material_without_active_evidence(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        pending = until_review(store, registry, reviewer)
        reviewer.insufficient = True
        result, _ = execute(store, *pending, reviewer)
        assert result["outputs"]["accepted_count"] == 0
        assert read_evidence(store.view(), include_invalidated=True) == []
        index = store.read_object(store.object_ref(result["outputs"]["relation_index_sha256"]))
        assert all(store.read_object(store.object_ref(sha))["status"] == "insufficient" for sha in index["items"])
        assert ModelCallJournal(store).usage_summary()["saved_responses"] == 1
        assert store.verify()["verdict"] == "passed"


def test_all_insufficient_relations_continue_to_coverage_without_stalling(tmp_path):
    """A scientific relation rejection remains reviewable and reaches coverage."""
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        reviewer.insufficient = True
        execute(store, *until_review(store, registry, reviewer), reviewer)

        graph_result, _ = execute(store, *next_invocation(store, registry), reviewer)
        assert graph_result["outputs"]["accepted_relation_count"] == 0

        coverage_result, _ = execute(store, *next_invocation(store, registry), reviewer)
        assert coverage_result["outputs"]["open_gap_count"] > 0
        assert all(node["state"] != "failed" for node in read_plan(store.view())["nodes"])
        assert store.verify()["verdict"] == "passed"


def test_material_completion_requires_all_graph_relations(tmp_path):
    from edara.agent.completion_checks import evaluate_evidence_state
    from edara.agent.task_state import read_task_root
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        reviewer.include_bounds = True
        execute(store, *until_review(store, registry, reviewer), reviewer)
        graph_result, _ = execute(store, *next_invocation(store, registry), reviewer)
        coverage_result, _ = execute(store, *next_invocation(store, registry), reviewer)
        assert coverage_result["outputs"]["open_gap_count"] == 0
        view = store.view()
        kwargs = dict(graph_ref=store.object_ref(graph_result["outputs"]["evidence_graph_sha256"]).as_dict(),
            coverage_ref=store.object_ref(coverage_result["outputs"]["coverage_sha256"]).as_dict(),
            evaluator_identity=read_task_root(view)["reviewer_identity"])
        assert evaluate_evidence_state(view, **kwargs)["status"] == "accepted"
        class MissingEvidence:
            def __getattr__(self, name):
                return getattr(view, name)
            def references(self, collection):
                records = view.references(collection)
                return records[1:] if collection == "evidence" else records
        assert evaluate_evidence_state(MissingEvidence(), **kwargs)["status"] == "rejected"


def test_unrelated_reviewer_identity_is_not_evidence(tmp_path):
    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        skill, call, prepared = until_review(store, registry, reviewer)
        skill.reviewer_identity = dict(skill.reviewer_identity, adapter_id="unrelated-reviewer")
        with pytest.raises(StateStoreError, match="frozen authorization"):
            execute(store, skill, call, prepared, reviewer)
        assert read_evidence(store.view()) == []
