import hashlib

import pytest

from edara.agent.contracts import EVIDENCE_SCHEMA, canonical_json_bytes

from edara.agent.proposal_contracts import build_agent_proposal_package, build_hypothesis_candidate, build_hypothesis_review, build_hypothesis_set, build_method_design, build_minimum_experiment_plan, build_native_proposal_evidence_view, build_problem_anchor, build_hypothesis_semantic_fingerprint, build_proposal_design_review_binding, build_proposal_evidence_view, build_proposal_issue, build_proposal_issue_from_finding, build_proposal_issue_ledger, build_proposal_obligation_state, build_proposal_prefix_verdict, build_proposal_revision, compile_diagnostic_execution_card, evaluate_proposal_prefix, validate_hypothesis_review, validate_proposal_evidence_binding, validate_proposal_evidence_membership, validate_proposal_evidence_source_bindings, validate_proposal_issue_ledger

from edara.agent.research_evidence_contracts import build_evidence_prefix_verdict, build_evidence_relation, build_evidence_statement
from edara.agent.store_v2 import ObjectRef, StateRef

from edara.errors import ArtifactValidationError

def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()

def _identity(role: str) -> dict[str, str]:
    return {
        "adapter_id": f"{role}-adapter",
        "model_id": f"{role}-model",
        "provider_endpoint_id": f"{role}-endpoint",
    }

def _evidence_bundle() -> tuple[dict[str, object], dict[str, object], list[dict[str, object]]]:
    quote = "The bounded intervention improved the measured development metric."
    statement = build_evidence_statement(
        candidate_id="paper-a",
        parsed_paper_sha256="1" * 64,
        chunk_id="chunk-a",
        document_text_sha256="2" * 64,
        statement="A bounded intervention improved the development metric.",
        qualifiers=["development-only"],
        exact_quote=quote,
        quote_sha256=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
        char_start=0,
        char_end=len(quote),
    )
    relation = build_evidence_relation(
        target_atom_id="atom-a",
        statement_sha256=_digest(statement),
        requested_need="direct_validation",
        relation="supports",
        status="accepted",
        quote_location_accurate=True,
        proposition_supported=True,
        condition_mechanism_sufficient=True,
        cross_sentence_complete=True,
        reason_code="relation_verified",
        reviewer_identity=_identity("evidence-reviewer"),
        reviewer_receipt_sha256="3" * 64,
    )
    relation_sha256 = _digest(relation)
    evidence = {
        "schema_version": EVIDENCE_SCHEMA,
        "evidence_id": "evidence-a",
        "revision": 1,
        "created_at": "2026-09-04T00:00:00Z",
        "kind": "source",
        "artifact": {
            "path": f"objects/{relation_sha256}.json",
            "sha256": relation_sha256,
            "size_bytes": len(canonical_json_bytes(relation)),
        },
        "status": "active",
        "integrity_status": "verified",
        "scientific_validity": "established",
        "previous_revision": None,
        "derived_from": [],
        "source_attempt": {
            "path": "objects/source-attempt.json",
            "sha256": "4" * 64,
            "size_bytes": 1,
        },
        "reason_code": None,
    }
    prefix = build_evidence_prefix_verdict(
        graph_sha256="5" * 64,
        coverage_sha256="6" * 64,
        reviewer_independent=True,
        status="accepted",
        reason_code="evidence_prefix_verified",
    )
    sources = [{"evidence": evidence, "relation": relation, "statement": statement}]
    view = build_proposal_evidence_view(
        source_snapshot_sha256="a" * 64,
        evidence_prefix_verdict=prefix,
        evidence_sources=sources,
    )
    return view, prefix, sources

def _evidence_view() -> dict[str, object]:
    return _evidence_bundle()[0]

def _candidate(
    view: dict[str, object],
    *,
    status: str = "selected",
    evidence_ids: list[str] | None = None,
    revision: int = 1,
    parent_candidate_id: str | None = None,
    mechanism: str = "Apply a bounded intervention to the measured component.",
) -> dict[str, object]:
    return build_hypothesis_candidate(
        revision=revision,
        parent_candidate_id=parent_candidate_id,
        trigger_reason="minimum_initial_hypothesis",
        evidence_view_sha256=_digest(view),
        evidence_ids=["evidence-a"] if evidence_ids is None else evidence_ids,
        mechanism=mechanism,
        intervention="Enable the bounded intervention.",
        observable_prediction="The development metric increases over baseline.",
        falsification_rule="Reject when the mean improvement is not positive.",
        rival_explanation="The observed change is caused by added capacity.",
        scope="One development-only diagnostic task.",
        assumptions=[],
        unknowns=["The effect size is unknown."],
        status=status,
    )

def _plan(candidate: dict[str, object], method: dict[str, object], **changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "candidate_sha256": _digest(candidate),
        "method_sha256": _digest(method),
        "claim": "The intervention improves the development metric.",
        "assets": ["fixed-fixture"],
        "development_split": "validation",
        "baselines": ["baseline"],
        "ablations": ["intervention"],
        "comparators": ["paired comparison"],
        "independent_variables": ["condition"],
        "dependent_variables": ["accuracy"],
        "control_variables": ["seed"],
        "metrics": ["accuracy"],
        "seeds": [7],
        "repetitions": 1,
        "resource_budget": "One CPU minute.",
        "success_rule": "The intervention accuracy exceeds baseline accuracy.",
        "failure_interpretation": "This diagnostic does not claim results on the held-out test set.",
        "stop_conditions": ["Stop after the fixed seed completes."],
    }
    fields.update(changes)
    return build_minimum_experiment_plan(**fields)

def _complete_prefix() -> dict[str, object]:
    view, evidence_prefix_verdict, evidence_sources = _evidence_bundle()
    candidate = _candidate(view)
    hypothesis_set = build_hypothesis_set(
        evidence_view_sha256=_digest(view),
        candidates=[candidate],
        selected_candidate_id=candidate["candidate_id"],
    )
    review = build_hypothesis_review(
        candidate_sha256=_digest(candidate),
        evidence_view_sha256=_digest(view),
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="7" * 64,
        verdict="accepted",
        issues=[],
    )
    method = build_method_design(
        candidate_sha256=_digest(candidate),
        evidence_view_sha256=_digest(view),
        evidence_ids=["evidence-a"],
        mechanism="Apply the intervention at the measured component.",
        inputs=["fixed input"],
        outputs=["prediction"],
        intervention_location="Measured component.",
        baseline_difference="Only the intervention differs.",
        formalism="accuracy(intervention) - accuracy(baseline)",
        excluded_complexity=[],
    )
    plan = _plan(candidate, method)
    card = compile_diagnostic_execution_card(
        candidate_sha256=_digest(candidate),
        method_sha256=_digest(method),
        evidence_view_sha256=_digest(view),
        experiment_plan=plan,
    )
    review_binding = build_proposal_design_review_binding(
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=[],
        candidate=candidate,
        method=method,
        experiment_plan=plan,
        evidence_view=view,
    )
    ledger = build_proposal_issue_ledger(
        candidate_sha256=_digest(candidate),
        review_sha256=review_binding,
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=[],
    )
    anchor = build_problem_anchor(
        research_scope_sha256="e" * 64,
        evidence_view_sha256=_digest(view),
        research_question="Does the bounded intervention improve accuracy?",
        constraints=["Use only active Evidence."],
        non_goals=["No final evaluation."],
        success_conditions=["Produce a falsifiable diagnostic."],
        uncertainties=[],
    )
    package = build_agent_proposal_package(
        anchor_sha256=_digest(anchor),
        evidence_view_sha256=_digest(view),
        candidate_sha256=_digest(candidate),
        hypothesis_review_sha256=_digest(review),
        method_sha256=_digest(method),
        experiment_plan_sha256=_digest(plan),
        diagnostic_card_sha256=_digest(card),
        design_ledger_sha256=_digest(ledger),
        projection="A development-only diagnostic proposal.",
    )
    obligations = build_proposal_obligation_state(
        satisfied={
            "blocking_issues_resolved": _digest(ledger),
            "diagnostic_handoff_verified": _digest(card),
            "hypothesis_available": _digest(hypothesis_set),
            "hypothesis_reviewed": _digest(review),
            "hypothesis_selected": _digest(hypothesis_set),
            "method_evidence_bound": _digest(method),
            "minimum_experiment_falsifiable": _digest(plan),
            "problem_anchor_bound": _digest(anchor),
            "proposal_review_complete": _digest(ledger),
        }
    )
    return {
        "package": package,
        "problem_anchor": anchor,
        "evidence_view": view,
        "evidence_prefix_verdict": evidence_prefix_verdict,
        "evidence_sources": evidence_sources,
        "hypothesis_set": hypothesis_set,
        "hypothesis_review": review,
        "method": method,
        "experiment_plan": plan,
        "diagnostic_card": card,
        "issue_ledger": ledger,
        "obligation_state": obligations,
        "evaluator_identity": _identity("evaluator"),
    }

def test_issue_containers_require_strict_lists() -> None:
    prefix = _complete_prefix()
    review = dict(prefix["hypothesis_review"])
    review["issues"] = ()
    with pytest.raises(ArtifactValidationError, match="issues must be a list"):
        validate_hypothesis_review(review)

    ledger = dict(prefix["issue_ledger"])
    ledger["issues"] = ()
    with pytest.raises(ArtifactValidationError, match="issues must be a list"):
        validate_proposal_issue_ledger(ledger)

def test_design_ledger_requires_independent_reviewer_identity() -> None:
    with pytest.raises(ArtifactValidationError, match="reviewer must be independent"):
        build_proposal_issue_ledger(
            candidate_sha256="a" * 64,
            review_sha256="b" * 64,
            proposer_identity=_identity("same"),
            reviewer_identity=_identity("same"),
            reviewer_receipt_sha256="8" * 64,
            issues=[],
        )

def test_reviewer_receipts_are_required_nonzero_artifact_hashes() -> None:
    view = _evidence_view()
    candidate = _candidate(view)
    with pytest.raises(ArtifactValidationError, match="zero sentinel"):
        build_hypothesis_review(
            candidate_sha256=_digest(candidate),
            evidence_view_sha256=_digest(view),
            proposer_identity=_identity("proposer"),
            reviewer_identity=_identity("reviewer"),
            reviewer_receipt_sha256="0" * 64,
            verdict="accepted",
            issues=[],
        )

def test_hypothesis_set_enforces_view_selection_and_rival_independence() -> None:
    view = _evidence_view()
    selected = _candidate(view)
    alternative = build_hypothesis_candidate(
        **{
            key: value
            for key, value in _candidate(
                view,
                status="draft",
                mechanism="Use an independent rival mechanism.",
            ).items()
            if key not in {"candidate_id", "derivation", "schema_version"}
        },
        derivation={
            "kind": "rival_of",
            "source_candidate_id": selected["candidate_id"],
            "source_candidate_sha256": _digest(selected),
        },
    )
    built = build_hypothesis_set(
        evidence_view_sha256=_digest(view),
        candidates=[selected, alternative],
        selected_candidate_id=selected["candidate_id"],
    )
    assert len(built["candidates"]) == 2

    broken_derivation = build_hypothesis_candidate(
        **{
            key: value
            for key, value in alternative.items()
            if key not in {"candidate_id", "derivation", "schema_version"}
        },
        derivation={
            **alternative["derivation"],
            "source_candidate_sha256": "2" * 64,
        },
    )
    with pytest.raises(ArtifactValidationError, match="source hash differs"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[selected, broken_derivation],
            selected_candidate_id=selected["candidate_id"],
        )

    unmarked = _candidate(view, status="draft")
    with pytest.raises(ArtifactValidationError, match="statuses differ"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[unmarked],
            selected_candidate_id=unmarked["candidate_id"],
        )

    foreign_view_candidate = build_hypothesis_candidate(
        **{
            key: value
            for key, value in selected.items()
            if key not in {"candidate_id", "schema_version", "evidence_view_sha256"}
        },
        evidence_view_sha256="1" * 64,
    )
    with pytest.raises(ArtifactValidationError, match="share its Evidence view"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[foreign_view_candidate],
            selected_candidate_id=foreign_view_candidate["candidate_id"],
        )

    child = _candidate(
        view,
        status="draft",
        revision=2,
        parent_candidate_id=selected["candidate_id"],
        mechanism="Revise the selected mechanism.",
    )
    with pytest.raises(ArtifactValidationError, match="parent-child revisions"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[selected, child],
            selected_candidate_id=selected["candidate_id"],
        )

def test_hypothesis_set_rejects_normalized_semantic_paraphrase_rival() -> None:
    view = _evidence_view()
    selected = _candidate(view)
    paraphrase = build_hypothesis_candidate(
        **{
            key: value
            for key, value in selected.items()
            if key
            not in {
                "candidate_id",
                "mechanism",
                "observable_prediction",
                "rival_explanation",
                "schema_version",
                "status",
            }
        },
        mechanism="THE bounded intervention is applied to measured component!",
        observable_prediction="Over baseline, the development metric increases.",
        rival_explanation="Added capacity causes the observed change.",
        status="draft",
    )
    assert build_hypothesis_semantic_fingerprint(
        selected
    ) == build_hypothesis_semantic_fingerprint(paraphrase)
    with pytest.raises(ArtifactValidationError, match="semantic duplicates"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[selected, paraphrase],
            selected_candidate_id=selected["candidate_id"],
        )

    filler = _candidate(view, status="draft", mechanism="the and")
    with pytest.raises(ArtifactValidationError, match="filler or unverifiable"):
        build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[selected, filler],
            selected_candidate_id=selected["candidate_id"],
        )

def test_evidence_ids_must_belong_to_bound_active_view() -> None:
    view = _evidence_view()
    assert validate_proposal_evidence_membership(["evidence-a"], view) == [
        "evidence-a"
    ]
    with pytest.raises(ArtifactValidationError, match="outside the bound active view"):
        validate_proposal_evidence_membership(["evidence-missing"], view)

    candidate = _candidate(view, evidence_ids=["evidence-missing"])
    with pytest.raises(ArtifactValidationError, match="outside the bound active view"):
        validate_proposal_evidence_binding(candidate, view)

def test_proposal_evidence_view_is_derived_from_accepted_w11_sources() -> None:
    view, prefix, sources = _evidence_bundle()
    entry = view["evidence"][0]
    assert entry["relation"] == "supports"
    assert entry["target_atom_id"] == "atom-a"
    assert entry["source_statement"].startswith("A bounded intervention")
    assert entry["source_quote"].startswith("The bounded intervention")
    assert entry["statement_sha256"] == _digest(sources[0]["statement"])
    assert view["evidence_prefix_verdict_sha256"] == _digest(prefix)
    assert (
        validate_proposal_evidence_source_bindings(
            view,
            evidence_prefix_verdict=prefix,
            evidence_sources=sources,
        )
        == view
    )

    rejected_prefix = build_evidence_prefix_verdict(
        graph_sha256="5" * 64,
        coverage_sha256="6" * 64,
        reviewer_independent=True,
        status="rejected",
        reason_code="evidence_prefix_requirements_failed",
    )
    with pytest.raises(ArtifactValidationError, match="accepted independent Evidence prefix"):
        build_proposal_evidence_view(
            source_snapshot_sha256="a" * 64,
            evidence_prefix_verdict=rejected_prefix,
            evidence_sources=sources,
        )

    other_statement = build_evidence_statement(
        **{
            key: value
            for key, value in sources[0]["statement"].items()
            if key not in {"schema_version", "statement_id", "statement"}
        },
        statement="A different statement cannot be substituted.",
    )
    with pytest.raises(ArtifactValidationError, match="relation and statement are cross-bound"):
        build_proposal_evidence_view(
            source_snapshot_sha256="a" * 64,
            evidence_prefix_verdict=prefix,
            evidence_sources=[
                {
                    **sources[0],
                    "statement": other_statement,
                }
            ],
        )


def test_inconclusive_native_view_can_use_a_boundary_without_active_evidence() -> None:
    state = StateRef("run-test", 1, "a" * 64)
    completion = ObjectRef(
        "run-test",
        "completion",
        "edara.agent-completion/v1",
        "b" * 64,
        1,
    )
    prefix = build_evidence_prefix_verdict(
        graph_sha256="5" * 64,
        coverage_sha256="6" * 64,
        reviewer_independent=True,
        status="accepted_with_open_questions",
        reason_code="evidence_prefix_verified_with_open_questions",
    )
    view = build_native_proposal_evidence_view(
        source_state_ref=state.as_dict(),
        completion_ref=completion.as_dict(),
        evidence_prefix_verdict=prefix,
        evidence_sources=[],
        open_questions=["The missing relation remains unresolved."],
        limitations=["No current active Evidence can support a claim."],
    )
    assert view["schema_version"] == "edara.proposal-evidence-view/v4"
    assert view["evidence_status"] == "inconclusive"
    assert view["evidence"] == []

    with pytest.raises(ArtifactValidationError, match="explicit boundary"):
        build_native_proposal_evidence_view(
            source_state_ref=state.as_dict(),
            completion_ref=completion.as_dict(),
            evidence_prefix_verdict=prefix,
            evidence_sources=[],
        )


def test_public_issue_mapping_rejects_reviewer_authored_classification() -> None:
    finding = {
        "rule_id": "method_error",
        "evidence_ids": ["evidence-a"],
        "message": "The intervention location is not identifiable.",
    }
    issue = build_proposal_issue_from_finding(
        finding, candidate_sha256="a" * 64
    )
    assert issue["failure_class"] == "method_error"
    assert issue["owner_path"] == "/method"
    assert issue["required_action"] == "revise"

    with pytest.raises(ArtifactValidationError, match="rule mapping"):
        build_proposal_issue(
            rule_id="method_error",
            failure_class="hard_blocker",
            owner_path="/proposal",
            target_paths=["/hypothesis/scope"],
            evidence_ids=[],
            candidate_sha256="a" * 64,
            message="Reviewer-authored severity must not be accepted.",
            required_action="hard_blocker",
        )

@pytest.mark.parametrize(
    "path",
    [
        "/hypothesis/candidate_id",
        "/hypothesis/evidence_ids",
        "/hypothesis/evidence_view_sha256",
        "/method/method_id",
        "/method/candidate_sha256",
        "/experiment/plan_id",
        "/experiment/method_sha256",
    ],
)
def test_revision_rejects_namespaced_identity_and_evidence_paths(path: str) -> None:
    with pytest.raises(ArtifactValidationError, match="path is forbidden"):
        build_proposal_revision(
            issue_ids=["proposal-issue-a"],
            base_candidate_sha256="a" * 64,
            base_method_sha256="b" * 64,
            base_experiment_sha256="c" * 64,
            operations=[{"path": path, "value": "replacement"}],
        )

def test_development_split_text_does_not_infer_resource_access() -> None:
    prefix = _complete_prefix()
    accepted = build_proposal_revision(
        issue_ids=["proposal-issue-a"],
        base_candidate_sha256="a" * 64,
        base_method_sha256="b" * 64,
        base_experiment_sha256="c" * 64,
        operations=[
            {
                "path": "/experiment/failure_interpretation",
                "value": "This diagnostic does not expose the held-out test set.",
            }
        ],
    )
    assert accepted["operations"]
    assert "held-out test set" in prefix["experiment_plan"]["failure_interpretation"]

    for allowed in (
        "development-only split used for a paired statistical test",
        "pilot outputs are excluded from the 64 final paired generation streams",
        "The standard test set is not used.",
    ):
        assert _plan(
            prefix["hypothesis_set"]["candidates"][0],
            prefix["method"],
            development_split=allowed,
        )["development_split"] == allowed

def test_proposal_prefix_verdict_boolean_checks_are_strict() -> None:
    with pytest.raises(ArtifactValidationError, match="boolean checks"):
        build_proposal_prefix_verdict(
            package_sha256="a" * 64,
            evaluator_identity=_identity("evaluator"),
            status="rejected",
            reason_code="invalid_checks",
            checks={
                "active_evidence_bound": "false",
                "diagnostic_card_valid": True,
                "experiment_falsifiable": True,
                "hard_blockers": 0,
                "review_independent": True,
                "selected_hypothesis_reviewed": True,
            },
        )

def test_evaluate_proposal_prefix_derives_hash_bound_ready_verdict() -> None:
    inputs = _complete_prefix()
    first = evaluate_proposal_prefix(**inputs)
    second = evaluate_proposal_prefix(**inputs)
    assert first == second
    assert first["status"] == "ready_for_diagnostic"
    assert first["reason_code"] is None
    assert all(
        first["checks"][name] is True
        for name in (
            "active_evidence_bound",
            "diagnostic_card_valid",
            "experiment_falsifiable",
            "review_independent",
            "selected_hypothesis_reviewed",
        )
    )

    wrong_package = build_agent_proposal_package(
        **{
            key: value
            for key, value in inputs["package"].items()
            if key not in {"package_id", "schema_version", "design_ledger_sha256"}
        },
        design_ledger_sha256="0" * 64,
    )
    with pytest.raises(ArtifactValidationError, match="design_ledger_sha256 is cross-bound"):
        evaluate_proposal_prefix(**{**inputs, "package": wrong_package})

    satisfied = {
        item["kind"]: item["verification_sha256"]
        for item in inputs["obligation_state"]["obligations"]
    }
    satisfied["problem_anchor_bound"] = "0" * 64
    wrong_obligations = build_proposal_obligation_state(satisfied=satisfied)
    rejected = evaluate_proposal_prefix(
        **{**inputs, "obligation_state": wrong_obligations}
    )
    assert rejected["status"] == "rejected"
    assert rejected["checks"]["active_evidence_bound"] is False

def test_evaluate_proposal_prefix_rejects_self_asserted_review_binding() -> None:
    inputs = _complete_prefix()
    candidate = inputs["hypothesis_set"]["candidates"][0]
    receipt_changed_binding = build_proposal_design_review_binding(
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="9" * 64,
        issues=[],
        candidate=candidate,
        method=inputs["method"],
        experiment_plan=inputs["experiment_plan"],
        evidence_view=inputs["evidence_view"],
    )
    assert receipt_changed_binding != inputs["issue_ledger"]["review_sha256"]
    ledger = build_proposal_issue_ledger(
        candidate_sha256=_digest(candidate),
        review_sha256="d" * 64,
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=[],
    )
    package = build_agent_proposal_package(
        **{
            key: value
            for key, value in inputs["package"].items()
            if key not in {"package_id", "schema_version", "design_ledger_sha256"}
        },
        design_ledger_sha256=_digest(ledger),
    )
    with pytest.raises(ArtifactValidationError, match="review binding is invalid"):
        evaluate_proposal_prefix(
            **{**inputs, "package": package, "issue_ledger": ledger}
        )

@pytest.mark.parametrize("role", ["proposer", "reviewer"])
def test_evaluate_proposal_prefix_requires_separate_evaluator(role: str) -> None:
    inputs = _complete_prefix()
    with pytest.raises(ArtifactValidationError, match="evaluator identity must be independent"):
        evaluate_proposal_prefix(
            **{**inputs, "evaluator_identity": _identity(role)}
        )

def test_evaluate_proposal_prefix_rejects_open_design_issue() -> None:
    inputs = _complete_prefix()
    candidate = inputs["hypothesis_set"]["candidates"][0]
    issue = build_proposal_issue(
        rule_id="hypothesis_overclaim",
        failure_class="overclaim",
        owner_path="/hypothesis",
        target_paths=["/hypothesis/observable_prediction", "/hypothesis/scope"],
        evidence_ids=["evidence-a"],
        candidate_sha256=_digest(candidate),
        message="The scope exceeds the Evidence.",
        required_action="revise",
    )
    review_binding = build_proposal_design_review_binding(
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=[issue],
        candidate=candidate,
        method=inputs["method"],
        experiment_plan=inputs["experiment_plan"],
        evidence_view=inputs["evidence_view"],
    )
    ledger = build_proposal_issue_ledger(
        candidate_sha256=_digest(candidate),
        review_sha256=review_binding,
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=[issue],
    )
    package = build_agent_proposal_package(
        **{
            key: value
            for key, value in inputs["package"].items()
            if key not in {"package_id", "schema_version", "design_ledger_sha256"}
        },
        design_ledger_sha256=_digest(ledger),
    )
    verdict = evaluate_proposal_prefix(
        **{**inputs, "package": package, "issue_ledger": ledger}
    )
    assert verdict["status"] == "rejected"
    assert verdict["checks"]["diagnostic_card_valid"] is False


def test_issue_ledger_identity_uses_canonical_issue_order() -> None:
    inputs = _complete_prefix()
    candidate = inputs["hypothesis_set"]["candidates"][0]
    issues = [
        build_proposal_issue(
            rule_id="method_error",
            failure_class="method_error",
            owner_path="/method",
            target_paths=[
                "/method/baseline_difference",
                "/method/formalism",
                "/method/intervention_location",
                "/method/mechanism",
            ],
            evidence_ids=[],
            candidate_sha256=_digest(candidate),
            message="The comparator changes more than the intervention.",
            required_action="revise",
        ),
        build_proposal_issue(
            rule_id="hypothesis_overclaim",
            failure_class="overclaim",
            owner_path="/hypothesis",
            target_paths=[
                "/hypothesis/observable_prediction",
                "/hypothesis/scope",
            ],
            evidence_ids=[],
            candidate_sha256=_digest(candidate),
            message="The prediction exceeds the exploratory material.",
            required_action="revise",
        ),
    ]
    issues.reverse()
    ledger = build_proposal_issue_ledger(
        candidate_sha256=_digest(candidate),
        review_sha256="d" * 64,
        proposer_identity=_identity("proposer"),
        reviewer_identity=_identity("reviewer"),
        reviewer_receipt_sha256="8" * 64,
        issues=issues,
    )
    assert [item["issue_id"] for item in ledger["issues"]] == sorted(
        item["issue_id"] for item in issues
    )
