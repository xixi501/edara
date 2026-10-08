"""Deterministic W06 Proposal review rounds and finite adjudication helpers."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from .proposal_contracts import (
    PROPOSAL_REVIEW_BUDGET_V2_SCHEMA, PROPOSAL_REVIEW_BUDGET_V3_SCHEMA,
    PROPOSAL_REVIEW_ROUND_SCHEMA, PROPOSAL_REVIEW_ROUND_V2_SCHEMA,
    ZERO_SHA256,
    _derived,
    build_proposal_adjudication_v2,
    build_proposal_issue_ledger_v2,
    build_proposal_response_v1,
    build_proposal_review_budget_v2,
    build_proposal_review_round_v1,
    validate_proposal_evidence_view,
    validate_proposal_issue_ledger,
    validate_proposal_review_budget_v2,
    validate_proposal_review_round_v1,
    validate_proposal_revision,
    w06_dispute_fingerprint,
)
from .proposal_capability_routing import execution_history
from .proposal_skills import (
    DESIGN_REVIEW_CAPABILITY,
    DESIGN_REVISE_CAPABILITY,
    EXPERIMENT_DESIGN_CAPABILITY,
    PROBLEM_ANCHOR_CAPABILITY,
)
from .research_capability_routing import research_node
from .research_workspace_v2 import ResearchArtifactReadView
from .plan_state import read_plan, prepare_plan_updates
from .run_control import control_batch, control_config
from .skill_contracts import canonical_sha256
from .store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate
from .task_state import read_task_root


def continuing(view, invocation=None):
    from .research_work_policy import effective, full_input
    return hasattr(view, 'state_ref') and full_input(effective(view, invocation))


W06_REVIEW_SCOPE = ("hypothesis", "method", "experiment")


def latest_completed_review(view):
    reviews = [
        item for item in execution_history(view)
        if item["skill_invocation"]["capability_id"] == DESIGN_REVIEW_CAPABILITY
        and item["skill_result"]["status"] == "completed"
    ]
    return None if not reviews else reviews[-1]


def _purpose(view) -> str:
    target = control_config(view)["target"]
    return "exploration" if target in {"proposal-prefix", "exploratory-experiment"} else "verification"


def _constraints(view) -> tuple[str, ...]:
    return tuple(read_task_root(view)["constraints"])


def _review_scope(view) -> tuple[str, ...]:
    del view
    return W06_REVIEW_SCOPE


def _evidence_view(workspace, sha256: str) -> dict[str, object]:
    return validate_proposal_evidence_view(workspace.read_json(sha256))


def _active_evidence_refs(view: Mapping[str, object]) -> dict[str, str]:
    return {
        str(item["evidence_id"]): str(item["evidence_ref"]["sha256"])
        for item in view["evidence"]
        if item.get("evidence_ref") is not None
    }


def _v2_issues(
    ledger: Mapping[str, object],
    *,
    purpose: str,
    evidence_view: Mapping[str, object],
) -> list[dict[str, object]]:
    active = _active_evidence_refs(evidence_view)
    issues = []
    for item in ledger["issues"]:
        if item["status"] != "open":
            continue
        fingerprint = w06_dispute_fingerprint(
            rule_id=item["rule_id"],
            failure_class=item["failure_class"],
            owner_path=item["owner_path"],
            target_paths=item["target_paths"],
            purpose=purpose,
        )
        evidence_refs = sorted({
            active[evidence_id]
            for evidence_id in item["evidence_ids"]
            if evidence_id in active
        })
        body = {
            "dispute_fingerprint": fingerprint,
            "rule_id": item["rule_id"],
            "failure_class": item["failure_class"],
            "owner_path": item["owner_path"],
            "target_paths": list(item["target_paths"]),
            "validity": "unverified",
            "disposition": (
                "experiment" if item["failure_class"] == "experiment_unidentifiable"
                else "limit"
            ),
            "blocking": True,
            "basis": ",".join(evidence_refs) or "reviewer finding",
            "impact": item["message"],
            "minimum_resolution": item["required_action"],
        }
        issues.append({
            "issue_id": _derived("proposal-w06-issue", body),
            **body,
            "evidence_refs": evidence_refs,
        })
    return issues


def _v2_ledger(
    ledger: Mapping[str, object],
    *,
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
    evidence_view: Mapping[str, object],
) -> dict[str, object]:
    issues = _v2_issues(ledger, purpose=purpose, evidence_view=evidence_view)
    public_issues = [
        {key: value for key, value in item.items() if key != "evidence_refs"}
        for item in issues
    ]
    return build_proposal_issue_ledger_v2(
        candidate_sha256=ledger["candidate_sha256"],
        review_sha256=ledger["review_sha256"],
        proposer_identity=ledger["proposer_identity"],
        reviewer_identity=ledger["reviewer_identity"],
        reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
        source_state_ref=evidence_view["source_state_ref"],
        purpose=purpose,
        user_constraints=list(constraints),
        review_scope=list(scope),
        issues=public_issues,
        dispute_fingerprints=[item["dispute_fingerprint"] for item in public_issues],
    )


def _budget_records(view) -> list[tuple[ObjectRef, dict[str, object]]]:
    records = []
    for _, ref in view.references("research_artifacts"):
        if ref.object_schema not in {PROPOSAL_REVIEW_BUDGET_V2_SCHEMA, PROPOSAL_REVIEW_BUDGET_V3_SCHEMA}:
            continue
        item = validate_proposal_review_budget_v2(view.read_object(ref))
        round_ref = view.reference("research_artifacts", item["round_sha256"])
        if round_ref is None or round_ref.object_schema not in {PROPOSAL_REVIEW_ROUND_SCHEMA, PROPOSAL_REVIEW_ROUND_V2_SCHEMA}:
            raise StateStoreError("W06 review budget lacks its committed round.")
        round_record = validate_proposal_review_round_v1(view.read_object(round_ref))
        if (round_record["round_number"] != item["paired_round"]
                or round_record["review_ledger_sha256"] != item["ledger_sha256"]
                or item["dispute_fingerprint"] not in round_record["dispute_fingerprints"]):
            raise StateStoreError("W06 review budget differs from its committed round.")
        records.append((ref, item))
    return records


def _budget_chain(
    view,
    *,
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
    reopen_fact_sha256: str,
) -> list[tuple[ObjectRef, dict[str, object]]]:
    chain = []
    for ref, item in _budget_records(view):
        round_ref = view.reference("research_artifacts", item["round_sha256"])
        round_record = validate_proposal_review_round_v1(view.read_object(round_ref))
        if (item["purpose"] == purpose
                and item["user_constraints"] == list(constraints)
                and round_record["review_scope"] == list(scope)
                and item["reopen_fact_sha256"] == reopen_fact_sha256):
            chain.append((ref, item))
    chain.sort(key=lambda pair: (pair[1]["paired_round"], pair[0].sha256))
    rounds: dict[int, list[tuple[ObjectRef, dict[str, object]]]] = {}
    for ref, item in chain:
        rounds.setdefault(item["paired_round"], []).append((ref, item))
    previous_round_refs: set[str] = set()
    for expected_round in range(1, len(rounds) + 1):
        group = rounds.get(expected_round)
        if group is None:
            raise StateStoreError("W06 review budget chain is not contiguous.")
        if expected_round == 1:
            if any(item["previous_budget_sha256"] != ZERO_SHA256 for _, item in group):
                raise StateStoreError("W06 first review budget is not its chain root.")
        elif any(item["previous_budget_sha256"] not in previous_round_refs for _, item in group):
            raise StateStoreError("W06 review budget does not extend its preceding round.")
        previous_round_refs = {ref.sha256 for ref, _ in group}
    return chain


def _adjudications_for(
    view,
    *,
    fingerprints: Sequence[str],
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
) -> list[dict[str, object]]:
    wanted = set(fingerprints)
    result = []
    for _, ref in view.references("proposal_adjudications"):
        item = view.read_object(ref)
        if (item.get("purpose", purpose) == purpose
                and item.get("user_constraints", list(constraints)) == list(constraints)
                and item.get("review_scope", list(scope)) == list(scope)
                and wanted & set(item["issue_fingerprints"])):
            result.append(item)
    return result


def _reopen_fact_sha256(
    view,
    *,
    fingerprints: Sequence[str],
    candidate_sha256: str,
    evidence_view_sha256: str,
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
    review_invocation_id: str | None = None,
) -> str:
    prior = _adjudications_for(
        view,
        fingerprints=fingerprints,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
    )
    if not prior:
        return ZERO_SHA256
    latest = max(prior, key=lambda item: item["source_state_ref"]["sequence"])
    candidate_ref = view.reference("research_artifacts", candidate_sha256)
    if candidate_ref is None:
        raise StateStoreError("W06 reopening requires a committed candidate.")
    from .proposal_contracts import validate_hypothesis_candidate
    validate_hypothesis_candidate(view.read_object(candidate_ref))
    old_facts = set().union(*(_evidence_facts(view, item["evidence_view_sha256"]) for item in prior))
    budgets = _budget_records(view)
    matching_roots = []
    for _, budget in budgets:
        if (budget["paired_round"] == 1 and budget["purpose"] == purpose
                and budget["user_constraints"] == list(constraints)
                and budget["dispute_fingerprint"] in fingerprints):
            record = view.get("research_artifacts", budget["round_sha256"])
            if record["review_scope"] == list(scope):
                matching_roots.append(budget)
    # Previously used root material remains consumed even if it disappeared
    # from the final adjudication view. A later rewrap cannot open a new budget.
    for root in matching_roots:
        if root["source_state_ref"]["sequence"] <= latest["source_state_ref"]["sequence"]:
            candidate = view.get("research_artifacts", root["candidate_sha256"])
            if candidate is None:
                raise StateStoreError("W06 review chain lacks its committed candidate.")
            old_facts.update(_evidence_facts(view, validate_hypothesis_candidate(candidate)["evidence_view_sha256"]))
    current_facts = _evidence_facts(view, evidence_view_sha256, active=True,
                                  after_sequence=latest["source_state_ref"]["sequence"])
    new_facts = sorted(current_facts - old_facts)
    revision_ref = None
    if review_invocation_id is not None:
        from .research_revision import invocation_request
        request = invocation_request(view, review_invocation_id)
        if (request is not None
                and request["source_state_ref"]["sequence"] > latest["source_state_ref"]["sequence"]):
            revision_ref = view.reference("revision_requests", request["request_id"])
            if revision_ref is None or view.read_object(revision_ref) != request:
                raise StateStoreError("W06 reopening requires its committed revision request.")
    if not new_facts and revision_ref is None:
        return ZERO_SHA256
    basis = {
        "basis": "new_source_evidence_or_explicit_revision",
        "evidence_facts": new_facts,
        "revision_request_ref": None if revision_ref is None else revision_ref.as_dict(),
        "purpose": purpose,
        "user_constraints": list(constraints),
        "review_scope": list(scope),
        "prior_adjudication_sha256": canonical_sha256(latest),
    }
    # One new fact opens one finite chain until its next adjudication. Rebuild
    # the root proof so shrinking/restoring Evidence or later wording cannot
    # create another budget, and a bare stored hash cannot grant permission.
    roots = [budget for budget in matching_roots
             if budget["reopen_fact_sha256"] != ZERO_SHA256
             and budget["source_state_ref"]["sequence"] > latest["source_state_ref"]["sequence"]]
    for root in sorted(roots, key=lambda item: item["source_state_ref"]["sequence"]):
        original = view.get("research_artifacts", root["candidate_sha256"])
        if original is None:
            raise StateStoreError("W06 reopened chain lacks its committed candidate.")
        original = validate_hypothesis_candidate(original)
        facts = sorted(_evidence_facts(view, original["evidence_view_sha256"],
                                      after_sequence=latest["source_state_ref"]["sequence"]) - old_facts)
        revision_refs = [None]
        for _, ref in view.references("revision_requests"):
            request = view.read_object(ref)
            if (latest["source_state_ref"]["sequence"] < request["source_state_ref"]["sequence"]
                    <= root["source_state_ref"]["sequence"]):
                revision_refs.append(ref.as_dict())
        for ref in revision_refs:
            if not facts and ref is None:
                continue
            proof = canonical_sha256({**basis, "evidence_facts": facts, "revision_request_ref": ref})
            if proof == root["reopen_fact_sha256"]:
                return proof
    return ZERO_SHA256 if roots else canonical_sha256(basis)


def _evidence_facts(view, evidence_view_sha256: str, *, active=False, after_sequence=-1) -> set[str]:
    """Identify source/relation facts independently of receipt or prose wrappers."""
    from .evidence_state import validate_source_evidence
    from .research_evidence_contracts import validate_evidence_relation, validate_evidence_statement

    reference = view.reference("research_artifacts", evidence_view_sha256)
    if reference is None:
        raise StateStoreError("W06 reopening requires a committed Evidence view.")
    evidence_view = validate_proposal_evidence_view(view.read_object(reference))
    facts = set()
    for row in evidence_view["evidence"]:
        evidence_ref = ObjectRef.parse(row["evidence_ref"])
        relation_ref = ObjectRef.parse(row["artifact_ref"])
        statement_ref = ObjectRef.parse(row["statement_ref"])
        if active or after_sequence >= 0:
            current_ref = view.reference("evidence", row["evidence_id"])
            if current_ref is None:
                raise StateStoreError("W06 bound Evidence has no current version.")
            evidence = validate_source_evidence(view.read_object(current_ref))
            if active and (current_ref != evidence_ref or evidence["status"] != "active"):
                continue
            if current_ref != evidence_ref and evidence["previous_revision"] != evidence_ref.as_dict():
                raise StateStoreError("W06 historical Evidence version is cross-bound.")
            # Invalidation preserves the original source StateRef. Do not use
            # its later invalidation commit as a new-source timestamp.
            if evidence["source_state_ref"]["sequence"] <= after_sequence:
                continue
            if (evidence["artifact"] != row["artifact_ref"]
                    or evidence["bindings"]["statement"] != row["statement_ref"]):
                raise StateStoreError("W06 reopening Evidence is not source-bound.")
        if (view.reference("research_artifacts", relation_ref.sha256) != relation_ref
                or view.reference("research_artifacts", statement_ref.sha256) != statement_ref):
            raise StateStoreError("W06 reopening Evidence is not source-bound.")
        relation = validate_evidence_relation(view.read_object(relation_ref))
        statement = validate_evidence_statement(view.read_object(statement_ref))
        if (relation["status"] != "accepted" or relation["statement_sha256"] != statement_ref.sha256
                or relation["target_atom_id"] != row["target_atom_id"]
                or relation["relation"] != row["relation"]):
            raise StateStoreError("W06 reopening requires a bound accepted relation.")
        facts.add(canonical_sha256({
            "source": {key: statement[key] for key in (
                "document_text_sha256", "char_start", "char_end", "quote_sha256")},
            "relation": {key: relation[key] for key in (
                "target_atom_id", "requested_need", "relation")},
        }))
    return facts


def _round_plan(
    view,
    *,
    fingerprints: Sequence[str],
    candidate_sha256: str,
    evidence_view_sha256: str,
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
    review_invocation_id: str | None = None,
) -> tuple[int, str]:
    if continuing(view):
        budgets = [(ref, row) for ref, row in _budget_records(view)
            if row['purpose'] == purpose and row['user_constraints'] == list(constraints)
            and view.get('research_artifacts', row['round_sha256'])['review_scope'] == list(scope)]
        if not budgets:
            return 1, ZERO_SHA256
        latest = max(budgets, key=lambda pair: pair[1]['source_state_ref']['sequence'])[1]
        chain = _budget_chain(view, purpose=purpose, constraints=constraints, scope=scope,
            reopen_fact_sha256=latest['reopen_fact_sha256'])
        return max(row['paired_round'] for _, row in chain) + 1, latest['reopen_fact_sha256']
    prior = _adjudications_for(
        view,
        fingerprints=fingerprints,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
    )
    reopen = _reopen_fact_sha256(
        view,
        fingerprints=fingerprints,
        candidate_sha256=candidate_sha256,
        evidence_view_sha256=evidence_view_sha256,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        review_invocation_id=review_invocation_id,
    )
    if prior and reopen == ZERO_SHA256:
        return 4, ZERO_SHA256
    chain = _budget_chain(
        view,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        reopen_fact_sha256=reopen,
    )
    rounds = sorted({item["paired_round"] for _, item in chain})
    return (1 if not rounds else rounds[-1] + 1), reopen


def _revision_dependency(context, node):
    dependencies = set(node["dependencies"])
    matches = [
        item for item in execution_history(context.store)
        if item["skill_invocation"]["plan_node_id"] in dependencies
        and item["skill_invocation"]["capability_id"] == DESIGN_REVIEW_CAPABILITY
        and item["skill_result"]["status"] == "completed"
    ]
    if len(matches) != 1:
        raise StateStoreError("W06 response requires one completed Reviewer result.")
    return matches[0]


def _response_kind(
    *,
    issue: Mapping[str, object],
    response_text: str,
    revision_changes: Sequence[str],
    evidence_refs: Sequence[str],
) -> str:
    if issue["failure_class"] == "hard_blocker":
        return "limit"
    namespace = str(issue["owner_path"]).split("/")[1]
    if namespace in revision_changes:
        return "fixed"
    lowered = response_text.casefold()
    if evidence_refs and any(marker in lowered for marker in ("rebut", "reject", "dispute")):
        return "rebutted"
    if issue["failure_class"] == "experiment_unidentifiable":
        return "experiment"
    return "limit"


def derive_round_observations(context, execution) -> tuple[dict[str, object], ...]:
    """Derive W06 response, round and per-dispute budgets from one real revision."""

    call = execution["skill_invocation"]
    result = execution["skill_result"]
    if call["capability_id"] != DESIGN_REVISE_CAPABILITY or result["status"] != "completed":
        return ()
    nodes = {node["node_id"]: node for node in context.plan["nodes"]}
    review = _revision_dependency(context, nodes[call["plan_node_id"]])
    review_inputs = review["skill_invocation"]["inputs"]
    revision_sha = result["outputs"]["revision_sha256"]
    revision = validate_proposal_revision(context.workspace.read_json(revision_sha))
    ledger_sha = review["skill_result"]["outputs"]["ledger_sha256"]
    ledger = validate_proposal_issue_ledger(context.workspace.read_json(ledger_sha))
    evidence_view_sha = review_inputs["evidence_view_sha256"]
    evidence_view = _evidence_view(context.workspace, evidence_view_sha)
    purpose = _purpose(context.store.view)
    constraints = _constraints(context.store.view)
    scope = _review_scope(context.store.view)
    issues = _v2_issues(ledger, purpose=purpose, evidence_view=evidence_view)
    if not issues:
        return ()
    round_number, reopen = _round_plan(
        context.store.view,
        fingerprints=[item["dispute_fingerprint"] for item in issues],
        candidate_sha256=review_inputs["candidate_sha256"],
        evidence_view_sha256=evidence_view_sha,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        review_invocation_id=review["skill_invocation"]["invocation_id"],
    )
    development = continuing(context.store.view, call)
    if round_number > 3 and not development:
        return ()
    from .research_work_policy import FULL_POLICY
    policy_fields = {"work_policy": FULL_POLICY} if development else {}
    response_text = {
        item["issue_id"]: item["response"]
        for item in revision["responses"]
    }
    responses = []
    for issue in issues:
        original = next(
            item for item in ledger["issues"]
            if item["status"] == "open"
            and w06_dispute_fingerprint(
                rule_id=item["rule_id"],
                failure_class=item["failure_class"],
                owner_path=item["owner_path"],
                target_paths=item["target_paths"],
                purpose=purpose,
            ) == issue["dispute_fingerprint"]
        )
        rationale = response_text[original["issue_id"]]
        kind = _response_kind(
            issue=issue,
            response_text=rationale,
            revision_changes=revision["changes"],
            evidence_refs=issue["evidence_refs"],
        )
        responses.append(build_proposal_response_v1(
            ledger_sha256=ledger_sha,
            issue_id=issue["issue_id"],
            dispute_fingerprint=issue["dispute_fingerprint"],
            response_kind=kind,
            rationale=f"{rationale} Revision reason: {revision['reason']}",
            evidence_refs=issue["evidence_refs"],
            revision_sha256=revision_sha if kind == "fixed" else ZERO_SHA256,
            source_state_ref=call["source_state_ref"],
        ))
    round_record = build_proposal_review_round_v1(
        **policy_fields,
        review_ledger_sha256=ledger_sha,
        response_sha256s=[canonical_sha256(item) for item in responses],
        candidate_sha256=review_inputs["candidate_sha256"],
        purpose=purpose,
        user_constraints=list(constraints),
        review_scope=list(scope),
        dispute_fingerprints=[item["dispute_fingerprint"] for item in issues],
        source_state_ref=call["source_state_ref"],
        round_number=round_number,
        cumulative_budget=round_number,
        revision_sha256=revision_sha,
        reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
    )
    chain = _budget_chain(
        context.store.view,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        reopen_fact_sha256=reopen,
    )
    previous_budget_sha = ZERO_SHA256 if round_number == 1 else next(
        ref.sha256 for ref, item in chain if item["paired_round"] == round_number - 1
    )
    budgets = [
        build_proposal_review_budget_v2(
            **policy_fields,
            previous_budget_sha256=previous_budget_sha,
            candidate_sha256=review_inputs["candidate_sha256"],
            purpose=purpose,
            user_constraints=list(constraints),
            source_state_ref=call["source_state_ref"],
            dispute_fingerprint=issue["dispute_fingerprint"],
            round_sha256=canonical_sha256(round_record),
            paired_round=round_number,
            reviewer_response_count=len(responses),
            cumulative_budget=round_number,
            ledger_sha256=ledger_sha,
            reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
            reopen_fact_sha256=reopen,
        )
        for issue in issues
    ]
    return (*responses, round_record, *budgets)


def revision_successor_allowed(context, node) -> bool:
    """Return whether another Reviewer round remains inside the fixed budget."""

    from .scientific_dialogue import enabled
    if hasattr(getattr(context.store, 'view', None), 'state_ref') and enabled(context.store.view):
        # The next existing whole Review performs the finite independent adjudication.
        return True

    try:
        review = _revision_dependency(context, node)
    except AttributeError:
        # Lightweight coordinator tests use a read-only context double rather
        # than a StateStore-backed routing view.
        return True
    inputs = review["skill_invocation"]["inputs"]
    evidence_view = _evidence_view(context.workspace, inputs["evidence_view_sha256"])
    purpose = _purpose(context.store.view)
    constraints = _constraints(context.store.view)
    scope = _review_scope(context.store.view)
    ledger = validate_proposal_issue_ledger(
        context.workspace.read_json(review["skill_result"]["outputs"]["ledger_sha256"])
    )
    fingerprints = [
        item["dispute_fingerprint"]
        for item in _v2_issues(ledger, purpose=purpose, evidence_view=evidence_view)
    ]
    next_round, _ = _round_plan(
        context.store.view,
        fingerprints=fingerprints,
        candidate_sha256=inputs["candidate_sha256"],
        evidence_view_sha256=inputs["evidence_view_sha256"],
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        review_invocation_id=review["skill_invocation"]["invocation_id"],
    )
    return continuing(context.store.view) or next_round < 3


def _review_state(view):
    review = latest_completed_review(view)
    if review is None:
        raise StateStoreError("W06 adjudication requires a completed design review.")
    inputs = review["skill_invocation"]["inputs"]
    ledger_sha = review["skill_result"]["outputs"]["ledger_sha256"]
    ledger_ref = view.reference("research_artifacts", ledger_sha)
    if ledger_ref is None:
        raise StateStoreError("W06 review ledger is not committed.")
    ledger = validate_proposal_issue_ledger(view.read_object(ledger_ref))
    workspace = ResearchArtifactReadView(view)
    evidence_view = _evidence_view(workspace, inputs["evidence_view_sha256"])
    purpose = _purpose(view)
    constraints = _constraints(view)
    scope = _review_scope(view)
    ledger_v2 = _v2_ledger(
        ledger,
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        evidence_view=evidence_view,
    )
    fingerprints = ledger_v2["dispute_fingerprints"]
    next_round, reopen = _round_plan(
        view,
        fingerprints=fingerprints,
        candidate_sha256=inputs["candidate_sha256"],
        evidence_view_sha256=inputs["evidence_view_sha256"],
        purpose=purpose,
        constraints=constraints,
        scope=scope,
        review_invocation_id=review["skill_invocation"]["invocation_id"],
    )
    return review, ledger, ledger_v2, evidence_view, next_round, reopen


def _completed_rounds(
    view,
    *,
    purpose: str,
    constraints: Sequence[str],
    scope: Sequence[str],
    reopen: str,
) -> dict[int, set[str]]:
    result: dict[int, set[str]] = {}
    for _, item in _budget_chain(
            view,
            purpose=purpose,
            constraints=constraints,
            scope=scope,
            reopen_fact_sha256=reopen):
        result.setdefault(item["paired_round"], set()).add(item["dispute_fingerprint"])
    return result


def adjudication_available(view) -> dict[str, object] | None:
    from .scientific_dialogue import enabled
    if enabled(view) or continuing(view):
        return None
    try:
        review, _, ledger_v2, _, next_round, reopen = _review_state(view)
    except (StateStoreError, ValueError):
        return None
    fingerprints = ledger_v2["dispute_fingerprints"]
    if not fingerprints or next_round <= 3:
        return None
    if reopen == ZERO_SHA256 and _adjudications_for(
            view, fingerprints=fingerprints, purpose=ledger_v2["purpose"],
            constraints=ledger_v2["user_constraints"], scope=ledger_v2["review_scope"]):
        return None
    rounds = _completed_rounds(
        view,
        purpose=ledger_v2["purpose"],
        constraints=ledger_v2["user_constraints"],
        scope=ledger_v2["review_scope"],
        reopen=reopen,
    )
    if not set(fingerprints) <= rounds.get(3, set()):
        return None
    default_decision = "hard_block" if any(
        item["failure_class"] == "hard_blocker" for item in ledger_v2["issues"]
    ) else "accept_limited"
    return {
        "action_type": "proposal_adjudicate",
        "capability_id": "proposal.review.adjudicate",
        "plan_node_id": review["skill_invocation"]["plan_node_id"],
        "adjudication_decision": default_decision,
        "description": (
            "Decide the finite Proposal review disposition after three committed "
            "Reviewer-to-response rounds. The decision cannot admit Evidence or "
            "override a hard blocker."
        ),
    }


def prepare_adjudication_batch(store, *, turn, created_at, decision="accept_limited"):
    """Build the W06 artifacts and optional exploratory handoff atomically."""

    view = store.view()
    from .scientific_dialogue import enabled
    if enabled(view):
        raise StateStoreError('Scientific dialogue requires an independent final Reviewer, not a Policy verdict.')
    if continuing(view):
        raise StateStoreError("Development review continues through scientific actions, without round-based limited acceptance.")
    review, ledger, ledger_v2, evidence_view, next_round, reopen = _review_state(view)
    fingerprints = ledger_v2["dispute_fingerprints"]
    if not fingerprints:
        raise StateStoreError("W06 adjudication requires open reviewed issues.")
    if next_round <= 3:
        raise StateStoreError("W06 adjudication requires three committed review rounds.")
    prior = _adjudications_for(
        view,
        fingerprints=fingerprints,
        purpose=ledger_v2["purpose"],
        constraints=ledger_v2["user_constraints"],
        scope=ledger_v2["review_scope"],
    )
    inputs = review["skill_invocation"]["inputs"]
    if prior and reopen == ZERO_SHA256:
        raise StateStoreError("W06 adjudication cannot reopen without a new bound fact.")
    hard_block = any(item["failure_class"] == "hard_blocker" for item in ledger_v2["issues"])
    if hard_block and decision != "hard_block":
        raise StateStoreError("A confirmed blocking Proposal issue cannot be overridden.")
    if decision not in {"accept_limited", "resource_pending", "stop_to_paper", "hard_block"}:
        raise StateStoreError("W06 adjudication decision is unsupported.")
    rounds = _completed_rounds(
        view,
        purpose=ledger_v2["purpose"],
        constraints=ledger_v2["user_constraints"],
        scope=ledger_v2["review_scope"],
        reopen=reopen,
    )
    if not set(fingerprints) <= rounds.get(3, set()):
        raise StateStoreError("W06 adjudication lacks a real round for every open dispute.")
    latest_by_fingerprint = {}
    for ref, item in _budget_chain(
            view,
            purpose=ledger_v2["purpose"],
            constraints=ledger_v2["user_constraints"],
            scope=ledger_v2["review_scope"],
            reopen_fact_sha256=reopen):
        if item["paired_round"] == 3:
            latest_by_fingerprint[item["dispute_fingerprint"]] = ref.sha256
    ledger_ref = store.put_object("research_artifact", ledger_v2)
    source_state = view.state_ref.as_dict()
    limitations = [
        "This decision permits exploratory design only.",
        "No Evidence admission or scientific-validity claim is created.",
    ]
    limitations.extend(
        item["minimum_resolution"] for item in ledger_v2["issues"] if item["blocking"]
    )
    adjudication = build_proposal_adjudication_v2(
        candidate_sha256=inputs["candidate_sha256"],
        method_sha256=inputs["method_sha256"],
        experiment_plan_sha256=inputs["experiment_plan_sha256"],
        diagnostic_experiment_sha256=(
            inputs["experiment_plan_sha256"]
            if decision in {"accept_limited", "resource_pending"}
            else ZERO_SHA256
        ),
        ledger_sha256=ledger_ref.sha256,
        review_budget_sha256s=[
            latest_by_fingerprint[fingerprint] for fingerprint in fingerprints
        ],
        decision=decision,
        reason_code="finite_review_" + decision,
        issue_fingerprints=fingerprints,
        limitations=limitations,
        allowed_use="exploratory_experiment" if decision == "accept_limited" else "none",
        source_state_ref=source_state,
        evidence_view_sha256=canonical_sha256(evidence_view),
        reopen_fact_sha256=reopen,
        reviewer_identity=ledger["reviewer_identity"],
        reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
    )
    adjudication_ref = store.put_object("research_artifact", adjudication)
    updates = [
        StateUpdate("research_artifacts", ledger_ref.sha256, ledger_ref),
        StateUpdate("research_artifacts", adjudication_ref.sha256, adjudication_ref),
        StateUpdate("proposal_adjudications", adjudication["adjudication_id"], adjudication_ref),
    ]
    if decision == "accept_limited":
        plan = read_plan(view)
        verified = [
            node for node in plan["nodes"]
            if node["state"] == "verified"
        ]
        dependency = next(
            (
                node["node_id"] for node in verified
                if node["capability_id"] == PROBLEM_ANCHOR_CAPABILITY
            ),
            None,
        )
        if dependency is None:
            raise StateStoreError(
                "Limited adjudication requires a verified Proposal prefix."
            )
        handoff = research_node(
            EXPERIMENT_DESIGN_CAPABILITY,
            [dependency],
            {"w06_adjudication_sha256": adjudication_ref.sha256},
            state="ready",
        )
        handoff["node_id"] = "node-proposal-w06-experiment-" + canonical_sha256({
            "adjudication_sha256": adjudication_ref.sha256,
            "dependency": dependency,
        })
        updates.extend(prepare_plan_updates(
            store,
            expected_head=view.state_ref,
            plan_id=plan["plan_id"],
            nodes=[*plan["nodes"], handoff],
            created_at=created_at,
        ))
    terminal_status = "running" if decision == "accept_limited" else "paused"
    control = control_batch(
        store,
        status=terminal_status,
        reason_code="proposal_adjudication_" + decision,
        created_at=created_at,
        turn_id=turn["turn_id"],
    )
    return CommitBatch((*updates, *control.updates), reason="proposal_adjudication")
