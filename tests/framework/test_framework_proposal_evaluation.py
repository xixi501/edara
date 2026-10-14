"""New-framework exact delivery export and private-only external request inputs."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig
from edara.framework.storage.science_sources import digest
from edara.framework.evaluation.proposal import project_proposal, build_requests, validate_score, METRICS
from test_live_profile import public_case
from test_live_provider import config as model_config
from test_proposal_storage import completed


@pytest.fixture(scope="module")
def delivered(tmp_path_factory):
    repo, calls, _ = completed(tmp_path_factory.mktemp("framework-external-proposal"))
    record = [r for r in repo.inspect("proposal") if r["kind"] == "manifest" and r["current"]][-1]
    with repo.workspace.connection() as db:
        topic = repo._goal(db, "method")["problem"]["question"]
    public = public_case(topic)
    return repo, calls, record, public


def configuration(public):
    return LiveRunConfig(case_id=public["case_id"], public_case=public, public_case_sha256=digest(public),
                         seed_sources=tuple(public["references"]), models=model_config().models)


def reference(public):
    return {"schema_version": "edara.framework-proposal-reference/v1", "case_id": public["case_id"],
        "public_case_sha256": digest(public), "target_paper": "DO_NOT_TRANSMIT_TARGET_TITLE",
        "target": {"Motivation": "PRIVATE_MOTIVATION_REFERENCE", "Experiment": [{"description": "PRIVATE_PLAN_REFERENCE"}]}}


def test_export_reads_exact_selected_versions_without_calls_or_internal_labels(delivered):
    repo, calls, manifest, public = delivered
    before = calls.rows()
    projection = project_proposal(repo, manifest["artifact_id"], public)
    assert projection["versions"]["candidate"] == manifest["data"]["candidate_id"]
    assert projection["versions"]["method"] == manifest["data"]["method_id"]
    assert projection["eligibility"] == {"status": "accepted", "complete_final_review": True}
    assert projection["experiment_status"] == "not_run"
    assert projection["source_evidence"]["spans"] and projection["source_evidence"]["sources"]
    assert "review_status" not in json.dumps(projection["source_evidence"])
    assert "rubrics" not in projection["experimental_plan"]
    assert "original_conditions" in projection["motivation"]["hypothesis"]["material_uses"][0]
    assert calls.rows() == before


def test_six_independent_requests_use_private_reference_only_for_its_dimensions(delivered):
    repo, calls, manifest, public = delivered
    before = calls.rows()
    batch = build_requests(repo, manifest["artifact_id"], configuration(public), reference(public))
    assert batch["planned_calls"] == len(batch["requests"]) == 6
    assert {(r["judge_role"], r["metric"]) for r in batch["requests"]} == {
        (judge, metric) for judge in ("judge_a", "judge_b") for metric in METRICS}
    assert batch["projection"]["setting"] == "augmented-development-proposal"
    for row in batch["requests"]:
        assert len(row["messages"]) == 2
        wire = json.dumps(row["messages"])
        assert "DO_NOT_TRANSMIT_TARGET_TITLE" not in wire
        assert "rubrics" not in wire and "complete_final_review" not in wire
        assert "selected_candidate_id" not in wire
        if row["metric"] == "topic_alignment":
            assert "PRIVATE_" not in wire
        elif row["metric"] == "motivation_similarity":
            assert "PRIVATE_MOTIVATION_REFERENCE" in wire and "PRIVATE_PLAN_REFERENCE" not in wire
        else:
            assert "PRIVATE_PLAN_REFERENCE" in wire and "PRIVATE_MOTIVATION_REFERENCE" not in wire
    assert calls.rows() == before


def test_external_request_projection_excludes_internal_review_and_comparison_prose(delivered, monkeypatch):
    repo, _, manifest, public = delivered
    getter = repo._any_artifact
    def decorated(db, identity):
        value = deepcopy(getter(db, identity))
        if value["kind"] == "proposal_review":
            value["data"]["rubrics"][0]["reason"] = "INTERNAL_REVIEW_SHOULD_NOT_LEAK"
            value["content_hash"] = digest(value["data"])
        elif value["kind"] == "comparison":
            value["data"]["reasons"] = ["INTERNAL_RANK_SHOULD_NOT_LEAK"]
            value["content_hash"] = digest(value["data"])
        return value
    monkeypatch.setattr(repo, "_any_artifact", decorated)
    batch = build_requests(repo, manifest["artifact_id"], configuration(public), reference(public))
    assert "INTERNAL_REVIEW_SHOULD_NOT_LEAK" not in json.dumps(batch)
    assert "INTERNAL_RANK_SHOULD_NOT_LEAK" not in json.dumps(batch)


@pytest.mark.parametrize("fault", ["stale_manifest", "incomplete_manifest", "missing_rubric", "wrong_method_binding", "unread_final_method"])
def test_delivery_eligibility_is_checked_before_any_external_request(delivered, monkeypatch, fault):
    repo, calls, manifest, public = delivered
    before = calls.rows()
    getter = repo._any_artifact
    def altered(db, identity):
        value = deepcopy(getter(db, identity))
        if identity == manifest["artifact_id"] and fault == "stale_manifest":
            value["current"] = False
        elif identity == manifest["artifact_id"] and fault == "incomplete_manifest":
            value["data"]["status"] = "review_incomplete"
        elif value["kind"] == "proposal_review" and fault == "missing_rubric":
            value["data"]["rubrics"].pop()
        elif value["kind"] == "proposal_review" and fault == "wrong_method_binding":
            value["data"]["method_id"] = "unrelated-version"
        value["content_hash"] = digest(value["data"])
        return value
    monkeypatch.setattr(repo, "_any_artifact", altered)
    if fault == "unread_final_method":
        original = repo._proposal_reads
        monkeypatch.setattr(repo, "_proposal_reads", lambda db, task_id: tuple(
            read for read in original(db, task_id) if read.artifact_id != manifest["data"]["method_id"]))
    with pytest.raises(FrameworkError):
        build_requests(repo, manifest["artifact_id"], configuration(public), reference(public))
    assert calls.rows() == before


def test_complete_open_issue_proposal_remains_evaluable_without_hiding_its_status(delivered, monkeypatch):
    repo, _, manifest, public = delivered
    getter = repo._any_artifact
    def with_issue(db, identity):
        value = deepcopy(getter(db, identity))
        if value["kind"] == "proposal_review":
            value["data"]["findings"] = [{"key": "specific_open_issue", "artifact_id": manifest["data"]["method_id"],
                "locations": ["definition"], "reason": "A scientific issue remains open.",
                "required_change": "Resolve the specific issue before executing.", "criterion_id": "prb-01", "blocking": True}]
            value["data"]["rubrics"][0]["rating"] = "major_gap"
        if identity == manifest["artifact_id"]:
            value["data"]["status"] = "open_issues"
            value["data"]["open_findings"] = ["specific_open_issue"]
        value["content_hash"] = digest(value["data"])
        return value
    monkeypatch.setattr(repo, "_any_artifact", with_issue)
    result = project_proposal(repo, manifest["artifact_id"], public)
    assert result["eligibility"]["status"] == "open_issues"
    assert result["experiment_status"] == "not_run"
    assert "specific_open_issue" not in json.dumps(result["motivation"])


def test_private_reference_binding_and_unfinished_outputs_do_not_become_zero_scores(delivered):
    repo, _, manifest, public = delivered
    private = reference(public)
    private["public_case_sha256"] = "wrong-public-case"
    with pytest.raises(FrameworkError):
        build_requests(repo, manifest["artifact_id"], configuration(public), private)
    for value in (None, {"motivation_similarity": {"rating": 0, "explanation": "failed"}},
                  {"motivation_similarity": {"rating": True, "explanation": "invalid"}}):
        with pytest.raises(FrameworkError):
            validate_score(value, "motivation_similarity")
    assert validate_score({"motivation_similarity": {"rating": 3, "explanation": "Moderate conceptual overlap."}},
                          "motivation_similarity")["motivation_similarity"]["rating"] == 3
