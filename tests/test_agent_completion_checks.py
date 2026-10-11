from copy import deepcopy
import hashlib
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
    assert evaluate_evidence_materials(**(args | {"evidence": changed}))["status"] == "accepted_with_open_questions"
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


def test_invalidated_evidence_cannot_upgrade_historical_relation_to_accepted():
    workspace, bundle, args = materials()
    invalidated = [dict(bundle["evidence"], status="invalidated")]
    incomplete = build_evidence_coverage(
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
    verdict = evaluate_evidence_materials(
        **(args | {"coverage": incomplete, "evidence": invalidated})
    )
    assert verdict["status"] == "accepted_with_open_questions"

    complete = build_evidence_coverage(
        graph_sha256=bundle["graph_ref"]["sha256"],
        items=[
            {
                "atom_id": "atom-fixture",
                "required_relations": ["direct_validation"],
                "accepted_relations": ["supports"],
                "complete": True,
            }
        ],
        open_gap_sha256=[],
    )
    historical = evaluate_evidence_materials(
        **(args | {"coverage": complete, "evidence": invalidated})
    )
    assert historical["status"] == "accepted_with_open_questions"
    for changed in ({"evidence": []}, {"evidence": invalidated, "attempts": []}):
        assert evaluate_evidence_materials(**(args | {"coverage": complete} | changed))["status"] == "rejected"


def test_native_historical_evidence_enters_proposal_with_explicit_limitations(tmp_path):
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.evidence_state import read_evidence
    from edara.agent.native_proposal_state import derive_native_evidence_view
    from edara.agent.run_control import derive_completion
    from edara.agent.store_v2 import ObjectRef
    from evidence_fixture import open_store, setup, until_review, execute, next_invocation

    with open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        reviewer.include_bounds = True
        execute(store, *until_review(store, registry, reviewer), reviewer)
        execute(store, *next_invocation(store, registry), reviewer)
        coverage, _ = execute(store, *next_invocation(store, registry), reviewer)
        assert coverage["outputs"]["open_gap_count"] == 0
        original = store.view()
        assert derive_completion(original)["verdict"]["status"] == "accepted"

        # A fixed-view fixture models retained relations and their append-only
        # invalidation versions without changing the committed source history.
        objects, evidence_refs = {}, []

        def fixture_ref(kind, value):
            raw = canonical_json_bytes(value)
            ref = ObjectRef(original.state_ref.run_id, kind, value["schema_version"],
                            hashlib.sha256(raw).hexdigest(), len(raw))
            objects[ref.sha256] = value
            return ref

        for key, ref in original.references("evidence"):
            value = original.read_object(ref)
            invalidated = dict(value, status="invalidated", revision=2,
                previous_revision=ref.as_dict(), reason_code="source_dependency_retired",
                invalidation_trigger=value["source_attempt"])
            evidence_refs.append((key, fixture_ref("evidence", invalidated)))

        class HistoricalView:
            completion_ref = None

            def __getattr__(self, name):
                return getattr(original, name)

            def references(self, collection):
                return evidence_refs if collection == "evidence" else original.references(collection)

            def reference(self, collection, key):
                if collection == "evidence":
                    return dict(evidence_refs).get(key)
                if collection == "completions" and self.completion_ref is not None:
                    return self.completion_ref if key == self.completion_ref.sha256 else None
                return original.reference(collection, key)

            def read_object(self, ref):
                return objects[ref.sha256] if ref.sha256 in objects else original.read_object(ref)

        historical = HistoricalView()
        completion = derive_completion(historical)
        assert completion["verdict"]["status"] == "accepted_with_open_questions"
        historical.completion_ref = fixture_ref("completion", completion)
        evidence_view = derive_native_evidence_view(historical, historical.completion_ref.as_dict())
        assert evidence_view["evidence_status"] == "inconclusive"
        assert evidence_view["evidence"] == []
        assert len(evidence_view["open_questions"]) == len(evidence_refs)
        assert all("lacks active Evidence" in item for item in evidence_view["open_questions"])
        assert evidence_view["limitations"]

        evidence_refs.clear()
        assert derive_completion(historical)["verdict"]["status"] == "rejected"
        assert all(item["status"] == "active" for item in read_evidence(original))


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


@pytest.mark.parametrize('authorized',[True,False])
@pytest.mark.parametrize('profile', ['v2', 'conditioned'])
def test_proposal_consumers_use_frozen_reviewer_alias_without_weakening_lineage(tmp_path, monkeypatch, authorized, profile):
    from edara.agent.research_contracts import build_research_model_call
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2, ResearchArtifactReadView
    from edara.agent.proposal_skills import _validate_bound_reviewer_receipt
    from test_agent_model_transport import create
    from budget_fixture import _policy, BASE_URL
    identity = dict(REVIEWER_IDENTITY,model_id='GLM-5.3-flash')
    policy = _policy()
    policy['pricing'][0].update(model=identity['model_id'],response_model_aliases=[identity['model_id']]+(['glm-5.3-flash'] if authorized else []))
    config = dict(schema_version='edara.api-research-config/v2',billing_policy=policy,
                  roles={'scientific_reviewer':dict(identity=identity,base_url=BASE_URL)})
    if profile == 'conditioned':
        from test_condition_aware_runtime import CONFIG
        config.update(schema_version='edara.api-research-config/v1', condition_aware_proposal=CONFIG)
    receipt = build_research_model_call(role='research_reviewer',endpoint_id=identity['provider_endpoint_id'],
        configured_model=identity['model_id'],response_model='glm-5.3-flash',request_sha256='a'*64,
        response_sha256='b'*64,input_tokens=2,output_tokens=3,cost_microusd=1,pricing_source='fixture',status='completed')
    review = dict(reviewer_identity=identity,reviewer_receipt_sha256=_digest(receipt))
    sha, receipt_sha = _digest(review), _digest(receipt)
    with create(tmp_path,config=config) as store:
        view = store.view()
        for workspace in (ResearchWorkspaceV2(store,input_refs=[]),ResearchArtifactReadView(view)):
            assert workspace.accepts_review_response(identity,'glm-5.3-flash') is authorized
            assert not workspace.accepts_review_response(dict(identity,provider_endpoint_id='wrong-endpoint'),'glm-5.3-flash')
        workspace = ResearchWorkspaceV2(store,input_refs=[])
        monkeypatch.setattr(workspace,'read_json',lambda digest:receipt)
        if authorized:
            assert _validate_bound_reviewer_receipt(workspace,receipt_sha,identity)==receipt
        else:
            with pytest.raises(ArtifactValidationError,match='bound identity'):
                _validate_bound_reviewer_receipt(workspace,receipt_sha,identity)
        state=view.state_ref.as_dict()
        execution={'skill_invocation':dict(capability_id='review',plan_node_id='review',source_state_ref=state),
            'skill_result':dict(status='completed',outputs={'review_sha256':sha},output_artifact_sha256=[sha,receipt_sha])}
        attempt=dict(plan_node_id='review',action_type='review',source_state_ref=state,
            result={'state':'completed'},output_artifacts=[{'sha256':sha},{'sha256':receipt_sha}])
        args=dict(plan={'nodes':[dict(node_id='review',state='verified')]},executions=[execution],attempts=[attempt],
            review=review,review_sha256=sha,receipt=receipt,capability='review',output_name='review_sha256',state_view=view)
        if authorized:
            validate_review_causality(**args)
            for changed in ({'attempts':[]},{'attempts':[attempt,attempt]}, {'executions':[]}, {'state_view':None}):
                with pytest.raises(ArtifactValidationError): validate_review_causality(**(args|changed))
        else:
            with pytest.raises(ArtifactValidationError,match='identity differs'):
                validate_review_causality(**args)
