"""Complete nested provenance is shared on the wire and exactly recoverable."""
from copy import deepcopy
import hashlib
from langchain_core.messages import HumanMessage, messages_to_dict
import pytest

from edara.framework.context import ContextBuilder
from edara.framework.context.builder import restore_dependencies, share_dependencies
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.storage.blobs import canonical

from test_context_science import RepositoryView, setup


def provenance(task_id="reviewer", count=24):
    return [{"run_id": "r", "task_id": task_id, "document_id": "paper",
             "span_id": f"paragraph-{index}", "text_sha256": "a" * 64} for index in range(count)]


def identity(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def test_nested_reviews_and_artifact_dependencies_share_one_complete_list_without_losing_fields():
    reads = provenance()
    other = provenance("different-reviewer")
    context = {"kind": "task_package", "package": {
        "rubrics": {"complete_principles": "Preserve evidence, conditions, counterevidence and unknowns."},
        "acquisition_intent": {"original_reviews": [
            {"review_id": f"review-{index}", "reason": "Original unresolved source-quality objection.",
             "read_set": deepcopy(reads)} for index in range(4)]},
        "acquisition_outcomes": [{"report": "No external search was performed; the assigned gap remains unresolved.",
            "intent": {"original_reviews": [{"read_set": deepcopy(reads)}]},
            "failure": {"raw_reply": '{"text":"The original uncommitted reply remains quoted data."}'}}]},
        "artifacts": [{"artifact_id": "a", "dependencies": deepcopy(reads),
                       "review_status": "insufficient", "data": {"condition": "IID only"}},
                      {"artifact_id": "b", "dependencies": other}],
        "mandatory_spans": [{"ref": {"span_id": "negative"}, "text": "The intervention fails under shift."}]}
    original = deepcopy(context)
    encoded = share_dependencies(context)
    assert context == original
    assert encoded["dependency_encoding"].startswith("sha256-canonical-list/v3:")
    assert set(encoded["dependency_sets"]) == {identity(reads)}
    assert encoded["dependency_sets"][identity(reads)] == reads
    assert all(item["read_set_ref"] == identity(reads)
               for item in encoded["package"]["acquisition_intent"]["original_reviews"])
    assert encoded["artifacts"][0]["dependencies_ref"] == identity(reads)
    assert encoded["artifacts"][1]["dependencies"] == other
    assert restore_dependencies(encoded) == original
    assert canonical(restore_dependencies(encoded)) == canonical(original)
    assert len(canonical(encoded)) < len(canonical(original))
    assert share_dependencies(encoded) == encoded


def test_nested_shared_lists_bind_fully_restored_values_and_preserve_order():
    reads = provenance()
    parent = [{"read_set": deepcopy(reads), "position": "first"},
              {"read_set": deepcopy(reads), "position": "second"}]
    context = {"left": {"dependencies": deepcopy(parent)}, "right": {"dependencies": deepcopy(parent)},
               "reversed": {"read_set": list(reversed(reads))}, "empty": {"read_set": []}}
    encoded = share_dependencies(context)
    assert set(encoded["dependency_sets"]) == {identity(parent), identity(reads)}
    assert encoded["dependency_sets"][identity(parent)][0]["read_set_ref"] == identity(reads)
    assert restore_dependencies(encoded) == context
    assert encoded["reversed"]["read_set"] == list(reversed(reads))
    assert encoded["empty"] == {"read_set": []}


def test_old_v1_provenance_context_restores_and_can_be_extended_recursively():
    reads = provenance()
    key = identity(reads)
    old = {"artifacts": [{"artifact_id": "a", "dependencies_ref": key},
                         {"artifact_id": "b", "dependencies_ref": key}],
        "package": {"old_reviews": [{"read_set": deepcopy(reads)}, {"read_set": deepcopy(reads)}]},
        "dependency_sets": {key: reads},
        "dependency_encoding": "sha256-canonical-list/v1: each dependencies_ref names the complete original list."}
    original = {"artifacts": [{"artifact_id": "a", "dependencies": reads},
                              {"artifact_id": "b", "dependencies": reads}],
                "package": old["package"]}
    assert restore_dependencies(old) == original
    assert restore_dependencies(share_dependencies(old)) == original


def test_repeated_original_reviews_and_search_candidates_share_complete_lists():
    reads = provenance()
    reviews = [{"review_id": "original", "verdict": "insufficient", "read_set": reads,
                "reason": "Unresolved conditions and original counterevidence remain binding."}]
    candidates = [{"record_id": str(index), "record_type": "peer-review" if index == 0 else "journal-article",
                   "title": "An unadopted result", "abstract": "Original provider text " * 40}
                  for index in range(4)]
    context = {"package": {"acquisition_outcomes": [
        {"intent": {"original_reviews": deepcopy(reviews)}, "candidates": deepcopy(candidates)},
        {"intent": {"original_reviews": deepcopy(reviews)}, "candidates": deepcopy(candidates)}]},
        "scientific_exploration": {"candidates": deepcopy(candidates)},
        "reversed": {"candidates": list(reversed(candidates))}}
    original = deepcopy(context)
    encoded = share_dependencies(context)
    assert encoded["dependency_encoding"].startswith("sha256-canonical-list/v3:")
    assert encoded["package"]["acquisition_outcomes"][0]["intent"]["original_reviews_ref"] == identity(reviews)
    assert encoded["scientific_exploration"]["candidates_ref"] == identity(candidates)
    assert encoded["reversed"]["candidates"] == list(reversed(candidates))
    assert restore_dependencies(encoded) == original and context == original
    assert len(canonical(encoded)) < len(canonical(context))
    assert share_dependencies(encoded) == encoded
    tampered = deepcopy(encoded)
    tampered["dependency_sets"][identity(candidates)][0]["record_type"] = "journal-article"
    with pytest.raises(FrameworkError, match="hash"):
        restore_dependencies(tampered)


def test_v2_does_not_reinterpret_new_v3_field_names():
    reads = provenance()
    context = {"package": {"read_set_ref": identity(reads), "candidates_ref": "literal-v2-data"},
        "dependency_sets": {identity(reads): reads},
        "dependency_encoding": "sha256-canonical-list/v2: complete nested lists."}
    assert restore_dependencies(context) == {"package": {"read_set": reads, "candidates_ref": "literal-v2-data"}}


@pytest.mark.parametrize("defect", ["missing", "tampered", "conflict", "cycle", "unused", "version"])
def test_invalid_provenance_encoding_fails_without_returning_partial_context(defect):
    reads = provenance()
    key = identity(reads)
    context = {"package": {"review": {"read_set_ref": key}}, "dependency_sets": {key: reads},
               "dependency_encoding": "sha256-canonical-list/v2: complete nested lists."}
    if defect == "missing":
        context["package"]["review"]["read_set_ref"] = "b" * 64
    elif defect == "tampered":
        context["dependency_sets"][key][0]["task_id"] = "wrong reviewer"
    elif defect == "conflict":
        context["package"]["review"]["read_set"] = []
    elif defect == "cycle":
        context["dependency_sets"][key] = [{"dependencies_ref": key}]
    elif defect == "unused":
        other = provenance("unused")
        context["dependency_sets"][identity(other)] = other
    else:
        context["dependency_encoding"] = "unknown/v100"
    original = deepcopy(context)
    with pytest.raises(FrameworkError) as error:
        restore_dependencies(context)
    assert error.value.code == "context_coverage"
    assert context == original


def test_unencoded_conflicting_reference_is_never_silently_reinterpreted():
    context = {"package": {"read_set": provenance(), "read_set_ref": "quoted raw field"}}
    original = deepcopy(context)
    with pytest.raises(FrameworkError) as error:
        share_dependencies(context)
    assert error.value.code == "context_coverage" and context == original


def test_builder_keeps_frozen_package_and_actual_mandatory_reads_after_nested_sharing(tmp_path):
    _, task = setup(tmp_path)
    repo = RepositoryView(task)
    reads = provenance()
    history = ({"report": "The original review objections remain unresolved.",
        "intent": {"original_reviews": [{"review_id": "r1", "read_set": deepcopy(reads)},
                                         {"review_id": "r2", "read_set": deepcopy(reads)}]}},)
    repo.value = repo.value.model_copy(update={"acquisition_outcomes": history})
    original_package = repo.value.model_dump(mode="json")
    encoded = ContextBuilder(repo).build(task)
    assert "dependency_sets" in encoded
    complete = restore_dependencies(encoded)
    assert complete["package"] == original_package
    assert repo.value.model_dump(mode="json") == original_package
    assert repo.reads == {"negative", "context"}
    assert complete["mandatory_spans"] == encoded["mandatory_spans"]
    assert complete["mandatory_spans"][0]["text"] == "M loses under shift."
    assert complete["package"]["counterevidence"] == ["Shifted data disproves benefit"]


def test_real_prepared_package_check_restores_nested_history_and_still_rejects_omissions(tmp_path):
    from test_evidence_acquisition import dispatch_acquire, enable
    from test_proposal_storage import proposal_run
    from test_science_storage import add_document, authorize, extract, finish, review, saved

    repo = proposal_run(tmp_path)
    acquisition = authorize(repo, "acquire")
    add_document(repo, acquisition)
    finish(repo, acquisition)
    extract(repo)
    reviewer, judgment = review(repo, verdict="insufficient")
    finish(repo, reviewer, judgment)
    enable(repo)
    gaps = [item["gap_id"] for item in repo.observe().research[0]["gaps"] if item["original_review_ids"]]
    task, _ = dispatch_acquire(repo, gaps=gaps, method="reread")
    encoded = ContextBuilder(repo).build(task)
    assert "dependency_sets" in encoded
    assert restore_dependencies(encoded)["package"] == repo.package(task).model_dump(mode="json")
    draft = ScienceDraft.model_validate({"kind": "acquire", "text": "Keep the exact original source objections.",
        "gap_results": [{"gap_id": key, "span_ids": [], "status": "unresolved",
                         "explanation": "No new evidence is claimed."} for key in gaps]})
    def prepare(label, context):
        return saved(repo, task, label, draft,
            request={"messages": messages_to_dict([HumanMessage(content=canonical(context).decode())])})
    operation = prepare("complete-shared-context", encoded)
    with repo.workspace.connection() as db:
        repo._prepared_artifact_coverage(db, task, (operation,), repo.proposal_reads(task.task_id))
    incomplete = deepcopy(encoded)
    incomplete["package"]["question"] = "A different question is not the frozen task package."
    bad = prepare("altered-package", incomplete)
    with repo.workspace.connection() as db:
        with pytest.raises(FrameworkError) as error:
            repo._prepared_artifact_coverage(db, task, (bad,), repo.proposal_reads(task.task_id))
    assert error.value.code == "unbound_package"
