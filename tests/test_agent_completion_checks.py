from copy import deepcopy
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.completion_checks import (
    evaluate_evidence_materials, current_proposal_sources, validate_review_causality,
    unrecorded_accepted_relations,
)
from edara.agent.research_evidence_contracts import build_evidence_coverage
from edara.agent.store_v2 import StateRef
from proposal_fixture import MemoryWorkspace, _w11_source_bundle, _digest, REVIEWER_IDENTITY, SOURCE_SNAPSHOT


def materials():
    workspace = MemoryWorkspace()
    bundle = _w11_source_bundle(workspace, source_snapshot_sha256=SOURCE_SNAPSHOT)
    evaluator = {"adapter_id": "completion", "model_id": "deterministic", "provider_endpoint_id": "local"}
    arguments = dict(graph=bundle["graph"], coverage=bundle["coverage"], evidence=[bundle["evidence"]],
        attempts=[bundle["attempt"]], read_json=workspace.read_json,
        evaluator_identity=evaluator, scientific_reviewer_identity=REVIEWER_IDENTITY,
        task_root={"reviewer_identity": evaluator, "policy_identity": {
            "adapter_id": "policy", "model_id": "fake-policy", "provider_endpoint_id": "offline"}})
    return workspace, bundle, arguments


def test_material_checks_preserve_acceptance_rejection_and_independence():
    workspace, bundle, args = materials()
    assert evaluate_evidence_materials(**args) == bundle["prefix"]
    for key in ("evidence", "attempts"):
        assert evaluate_evidence_materials(**(args | {key: []}))["status"] == "rejected"
    changed = deepcopy(args["evidence"])
    changed[0]["status"] = "invalidated"
    assert evaluate_evidence_materials(**(args | {"evidence": changed}))["status"] == "rejected"
    with pytest.raises(ArtifactValidationError, match="drifted"):
        evaluate_evidence_materials(**(args | {"evaluator_identity": REVIEWER_IDENTITY}))
    args["task_root"]["policy_identity"] = REVIEWER_IDENTITY
    with pytest.raises(ArtifactValidationError, match="independent"):
        evaluate_evidence_materials(**args)


def test_open_questions_require_an_independent_reviewed_relation_base():
    _, bundle, args = materials()
    coverage = build_evidence_coverage(
        graph_sha256=bundle["graph_ref"]["sha256"],
        items=[
            {
                "atom_id": "atom-fixture",
                "required_relations": ["conflict_failure", "direct_validation"],
                "accepted_relations": ["supports"],
                "complete": False,
            }
        ],
        open_gap_sha256=[],
    )
    verdict = evaluate_evidence_materials(**(args | {"coverage": coverage}))
    assert verdict["status"] == "accepted_with_open_questions"
    assert verdict["reason_code"] == "evidence_prefix_verified_with_open_questions"
    without_evidence = evaluate_evidence_materials(
        **(args | {"coverage": coverage, "evidence": []})
    )
    assert without_evidence["status"] == "accepted_with_open_questions"


def test_current_sources_are_exact_and_reject_changed_bytes():
    workspace, bundle, _ = materials()
    selection = dict(relation_collection=bundle["collection"], active_artifact_sha256=set(), read_json=workspace.read_json)
    assert unrecorded_accepted_relations(**selection) == [bundle["relation_ref"]["sha256"]]
    assert unrecorded_accepted_relations(**(selection | {"active_artifact_sha256": {bundle["relation_ref"]["sha256"]}})) == []
    args = dict(evidence_view=bundle["view"], active_evidence=[bundle["evidence"]], read_json=workspace.read_json)
    assert current_proposal_sources(**args) == [{k: bundle[k] for k in ("evidence", "relation", "statement")}]
    with pytest.raises(ArtifactValidationError, match="active set"):
        current_proposal_sources(**(args | {"active_evidence": []}))
    altered = dict(bundle["evidence"], status="invalidated")
    with pytest.raises(ArtifactValidationError, match="differs"):
        current_proposal_sources(**(args | {"active_evidence": [altered]}))


def test_review_causality_requires_one_native_sibling_and_active_lineage():
    _, bundle, _ = materials()
    review, receipt = bundle["relation"], bundle["relation_receipt"]
    sha, receipt_sha = _digest(review), _digest(receipt)
    state = StateRef("run-fixture", 1, "a" * 64).as_dict()
    execution = {"skill_invocation": {"capability_id": "review", "plan_node_id": "review",
        "source_state_ref": state}, "skill_result": {"status": "completed",
        "outputs": {"review_sha256": sha}, "output_artifact_sha256": [sha, receipt_sha]}}
    attempt = {"plan_node_id": "review", "action_type": "review", "source_state_ref": state,
        "result": {"state": "completed"}, "output_artifacts": [{"sha256": sha}, {"sha256": receipt_sha}]}
    args = dict(plan={"nodes": [{"node_id": "review", "state": "verified"}]}, executions=[execution],
        attempts=[attempt], review=review, review_sha256=sha, receipt=receipt, capability="review", output_name="review_sha256")
    validate_review_causality(**args)
    for changed in ({"attempts": []}, {"attempts": [attempt, attempt]}, {"executions": [execution, execution]},
                    {"plan": {"nodes": [{"node_id": "review", "state": "invalidated"}]}}):
        with pytest.raises(ArtifactValidationError):
            validate_review_causality(**(args | changed))
    attempt["source_state_ref"] = StateRef("run-fixture", 2, "b" * 64).as_dict()
    with pytest.raises(ArtifactValidationError, match="sibling"):
        validate_review_causality(**args)
