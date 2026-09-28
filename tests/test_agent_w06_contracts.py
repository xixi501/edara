import pytest

from edara.errors import ArtifactValidationError
from edara.agent.proposal_contracts import (
    ZERO_SHA256,
    _derived,
    build_proposal_adjudication_v2,
    build_proposal_issue_ledger_v2,
    build_proposal_response_v1,
    build_proposal_review_budget_v2,
    build_proposal_review_round_v1,
    validate_proposal_adjudication_v2,
    w06_dispute_fingerprint,
)
from edara.agent.store_v2 import StateRef


PROPOSER = {"adapter_id": "p", "model_id": "pm", "provider_endpoint_id": "pe"}
REVIEWER = {"adapter_id": "r", "model_id": "rm", "provider_endpoint_id": "re"}
STATE = StateRef("w06-test", 1, "a" * 64).as_dict()


def _fingerprint():
    return w06_dispute_fingerprint(
        rule_id="experiment_unidentifiable",
        failure_class="experiment_unidentifiable",
        owner_path="/experiment",
        target_paths=["/experiment/falsification_rule"],
        purpose="exploration",
    )


def _issue(*, message="The diagnostic effect is unknown."):
    fingerprint = _fingerprint()
    body = {
        "dispute_fingerprint": fingerprint,
        "rule_id": "experiment_unidentifiable",
        "failure_class": "experiment_unidentifiable",
        "owner_path": "/experiment",
        "target_paths": ["/experiment/falsification_rule"],
        "validity": "unverified",
        "disposition": "experiment",
        "blocking": True,
        "basis": "receipt-1",
        "impact": message,
        "minimum_resolution": "run the bounded experiment",
    }
    return {"issue_id": _derived("proposal-w06-issue", body), **body}


def _ledger(*, message="The diagnostic effect is unknown."):
    return build_proposal_issue_ledger_v2(
        candidate_sha256="c" * 64,
        review_sha256="d" * 64,
        proposer_identity=PROPOSER,
        reviewer_identity=REVIEWER,
        reviewer_receipt_sha256="e" * 64,
        source_state_ref=STATE,
        purpose="exploration",
        user_constraints=["offline"],
        review_scope=["hypothesis", "method", "experiment"],
        issues=[_issue(message=message)],
        dispute_fingerprints=[_fingerprint()],
    )


def _response(ledger, *, kind="experiment", evidence_refs=(), revision=ZERO_SHA256):
    issue = ledger["issues"][0]
    return build_proposal_response_v1(
        ledger_sha256="f" * 64,
        issue_id=issue["issue_id"],
        dispute_fingerprint=issue["dispute_fingerprint"],
        response_kind=kind,
        rationale="Bound the experiment to the reviewed uncertainty.",
        evidence_refs=evidence_refs,
        revision_sha256=revision,
        source_state_ref=STATE,
    )


def test_w06_dispute_fingerprint_ignores_mutable_prose_and_candidate_hash():
    before = _ledger(message="first wording")
    after = _ledger(message="entirely different wording")
    assert before["dispute_fingerprints"] == after["dispute_fingerprints"]


def test_w06_budget_and_adjudication_bind_the_same_committed_round():
    ledger = _ledger()
    response = _response(ledger)
    response_sha = "1" * 64
    round_record = build_proposal_review_round_v1(
        review_ledger_sha256="2" * 64,
        response_sha256s=[response_sha],
        candidate_sha256=ledger["candidate_sha256"],
        purpose=ledger["purpose"],
        user_constraints=ledger["user_constraints"],
        review_scope=ledger["review_scope"],
        dispute_fingerprints=ledger["dispute_fingerprints"],
        source_state_ref=STATE,
        round_number=1,
        cumulative_budget=1,
        revision_sha256=ZERO_SHA256,
        reviewer_receipt_sha256="e" * 64,
    )
    budget = build_proposal_review_budget_v2(
        previous_budget_sha256=ZERO_SHA256,
        candidate_sha256=ledger["candidate_sha256"],
        purpose=ledger["purpose"],
        user_constraints=ledger["user_constraints"],
        source_state_ref=STATE,
        dispute_fingerprint=ledger["dispute_fingerprints"][0],
        round_sha256="3" * 64,
        paired_round=1,
        reviewer_response_count=1,
        cumulative_budget=1,
        ledger_sha256="2" * 64,
        reviewer_receipt_sha256="e" * 64,
        reopen_fact_sha256=ZERO_SHA256,
    )
    adjudication = build_proposal_adjudication_v2(
        candidate_sha256=ledger["candidate_sha256"],
        method_sha256="4" * 64,
        experiment_plan_sha256="5" * 64,
        diagnostic_experiment_sha256="5" * 64,
        ledger_sha256="6" * 64,
        review_budget_sha256s=["9" * 64],
        decision="accept_limited",
        reason_code="finite_review_accept_limited",
        issue_fingerprints=ledger["dispute_fingerprints"],
        limitations=["No Evidence admission."],
        allowed_use="exploratory_experiment",
        source_state_ref=STATE,
        evidence_view_sha256="7" * 64,
        reopen_fact_sha256=ZERO_SHA256,
        reviewer_identity=REVIEWER,
        reviewer_receipt_sha256="e" * 64,
    )
    assert response["response_kind"] == "experiment"
    assert round_record["response_sha256s"] == [response_sha]
    assert adjudication["review_budget_sha256s"] == ["9" * 64]
    assert validate_proposal_adjudication_v2(adjudication) == adjudication


def test_w06_fixed_response_requires_revision_and_rebuttal_requires_evidence():
    ledger = _ledger()
    with pytest.raises(ArtifactValidationError, match="requires its revision"):
        _response(ledger, kind="fixed")
    with pytest.raises(ArtifactValidationError, match="requires Evidence"):
        _response(ledger, kind="rebutted")
    response = _response(ledger, kind="rebutted", evidence_refs=["8" * 64])
    assert response["revision_sha256"] == ZERO_SHA256


def test_w06_accept_limited_requires_a_limitation():
    with pytest.raises(ArtifactValidationError, match="requires limitations"):
        build_proposal_adjudication_v2(
            candidate_sha256="c" * 64,
            method_sha256="1" * 64,
            experiment_plan_sha256="2" * 64,
            diagnostic_experiment_sha256="2" * 64,
            ledger_sha256="3" * 64,
            review_budget_sha256s=["4" * 64],
            decision="accept_limited",
            reason_code="finite_review_accept_limited",
            issue_fingerprints=["b" * 64],
            limitations=[],
            allowed_use="exploratory_experiment",
            source_state_ref=STATE,
            evidence_view_sha256="5" * 64,
            reopen_fact_sha256=ZERO_SHA256,
            reviewer_identity=REVIEWER,
            reviewer_receipt_sha256="e" * 64,
        )


class _ReopenFixture:
    """Persist contract-valid synthetic sources and rounds, not scientific acceptance."""

    def __init__(self, path, *, reopen=False):
        from edara.agent.store_v2 import AgentStateStoreV2
        import native_proposal_fixture as native
        self.path = path
        options = dict(codecs=native.CODECS,
                       validators={"fixture_contract_records": lambda *_: None})
        self.store = (AgentStateStoreV2.open(path, writable=True, **options) if reopen else
                      AgentStateStoreV2.create(path, source_manifest={"fixture_only": True}, **options))

    def save(self, kind, value, collection="research_artifacts", key=None):
        from edara.agent.store_v2 import CommitBatch, StateUpdate
        ref = self.store.put_object(kind, value)
        self.store.commit(self.store.head(), CommitBatch((StateUpdate(collection, key or ref.sha256, ref),)))
        return ref

    def source(self, quote, *, wording="A source-bound observation.", receipt="e"):
        import hashlib
        from edara.agent.store_v2 import ObjectRef, digest
        from edara.agent.research_evidence_contracts import (
            build_evidence_relation, build_evidence_statement, _EVIDENCE_RELATION_CHECKS)
        statement = build_evidence_statement(
            candidate_id="paper-a", parsed_paper_sha256="a" * 64, chunk_id="chunk-a",
            document_text_sha256=hashlib.sha256(quote.encode()).hexdigest(),
            exact_quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),
            char_start=0, char_end=len(quote), statement=wording, qualifiers=[])
        statement_ref = self.save("research_artifact", statement)
        relation = build_evidence_relation(
            target_atom_id="atom-a", statement_sha256=statement_ref.sha256,
            requested_need="direct_validation", relation="supports", status="accepted",
            reason_code="fixture_review", reviewer_identity=REVIEWER,
            reviewer_receipt_sha256=receipt * 64,
            **{name: True for name in _EVIDENCE_RELATION_CHECKS})
        relation_ref = self.save("research_artifact", relation)
        attempt = ObjectRef(self.store.run_id, "action_attempt", "fixture/attempt", receipt * 64, 1)
        other = ObjectRef(self.store.run_id, "research_artifact", "fixture/source", "b" * 64, 1)
        evidence = dict(
            schema_version="edara.agent-evidence/v2",
            evidence_id="evidence-" + digest(dict(run_id=self.store.run_id,
                artifact=relation_ref.as_dict(), source_attempt=attempt.as_dict())),
            revision=1, previous_revision=None, created_at="2026-01-01T00:00:00Z",
            artifact=relation_ref.as_dict(), source_attempt=attempt.as_dict(),
            source_state_ref=self.store.head().as_dict(), target_atom_id="atom-a",
            bindings=dict(statement=statement_ref.as_dict(), atom_set=other.as_dict(),
                query_plan=other.as_dict(), reviewer_receipt=other.as_dict(), source_objects=[]),
            dependency_node_ids=["node-a"], status="active", reason_code=None, invalidation_trigger=None)
        self.save("evidence", evidence, "evidence", evidence["evidence_id"])
        return dict(evidence=evidence, relation=relation, statement=statement)

    def evidence_view(self, sources):
        from edara.agent.store_v2 import ObjectRef
        from edara.agent.proposal_contracts import build_native_proposal_evidence_view
        from edara.agent.research_evidence_contracts import build_evidence_prefix_verdict
        prefix = build_evidence_prefix_verdict(graph_sha256="a" * 64, coverage_sha256="b" * 64,
            status="accepted", reviewer_independent=True, reason_code="fixture_only")
        value = build_native_proposal_evidence_view(
            source_state_ref=self.store.head().as_dict(),
            completion_ref=ObjectRef(self.store.run_id, "completion", "fixture/completion", "c" * 64, 1).as_dict(),
            evidence_prefix_verdict=prefix, evidence_sources=sources)
        return self.save("research_artifact", value).sha256

    def invalidate(self, source):
        from edara.agent.store_v2 import ObjectRef
        evidence = source["evidence"]
        previous = self.store.view().reference("evidence", evidence["evidence_id"])
        invalidated = dict(evidence, revision=2, status="invalidated", previous_revision=previous.as_dict(),
            reason_code="fixture_retirement", invalidation_trigger=ObjectRef(
                self.store.run_id, "plan_header", "fixture/plan", "d" * 64, 1).as_dict())
        self.save("evidence", invalidated, "evidence", evidence["evidence_id"])

    def candidate(self, view_sha, *, wording=None):
        import proposal_fixture
        from edara.agent.proposal_contracts import build_hypothesis_candidate
        value = dict(proposal_fixture._legacy_base_artifacts()["candidate"])
        value.pop("candidate_id")
        value.pop("schema_version")
        value["evidence_view_sha256"] = view_sha
        if wording is not None:
            value["mechanism"] = wording
        return self.save("research_artifact", build_hypothesis_candidate(**value)).sha256

    def adjudicate(self, candidate, view_sha, *, fact=ZERO_SHA256):
        value = build_proposal_adjudication_v2(
            candidate_sha256=candidate, method_sha256="1" * 64, experiment_plan_sha256="2" * 64,
            diagnostic_experiment_sha256="2" * 64, ledger_sha256="3" * 64,
            review_budget_sha256s=["4" * 64], decision="accept_limited",
            reason_code="finite_review_accept_limited", issue_fingerprints=[_fingerprint()],
            limitations=["Fixture only; no scientific acceptance."], allowed_use="exploratory_experiment",
            source_state_ref=self.store.head().as_dict(), evidence_view_sha256=view_sha,
            reopen_fact_sha256=fact, reviewer_identity=REVIEWER, reviewer_receipt_sha256="e" * 64)
        return self.save("research_artifact", value, "proposal_adjudications", value["adjudication_id"])

    def round_plan(self, candidate, view_sha, **kwargs):
        from edara.agent.proposal_w06 import _round_plan
        return _round_plan(self.store.view(), fingerprints=[_fingerprint()],
            candidate_sha256=candidate, evidence_view_sha256=view_sha, purpose="exploration",
            constraints=["offline"], scope=["hypothesis", "method", "experiment"], **kwargs)

    def record_round(self, candidate, fact, number, previous=ZERO_SHA256):
        record = build_proposal_review_round_v1(
            review_ledger_sha256="2" * 64, response_sha256s=["3" * 64],
            candidate_sha256=candidate, purpose="exploration", user_constraints=["offline"],
            review_scope=["hypothesis", "method", "experiment"], dispute_fingerprints=[_fingerprint()],
            source_state_ref=self.store.head().as_dict(), round_number=number,
            cumulative_budget=number, revision_sha256=ZERO_SHA256, reviewer_receipt_sha256="e" * 64)
        round_ref = self.save("research_artifact", record)
        budget = build_proposal_review_budget_v2(
            previous_budget_sha256=previous, candidate_sha256=candidate, purpose="exploration",
            user_constraints=["offline"], source_state_ref=self.store.head().as_dict(),
            dispute_fingerprint=_fingerprint(), round_sha256=round_ref.sha256,
            paired_round=number, reviewer_response_count=1, cumulative_budget=number,
            ledger_sha256="2" * 64, reviewer_receipt_sha256="e" * 64, reopen_fact_sha256=fact)
        return self.save("research_artifact", budget).sha256


def test_w06_reopening_rejects_hash_prose_and_source_rewrapping(tmp_path):
    from edara.agent.store_v2 import StateStoreError
    fixture = _ReopenFixture(tmp_path)
    try:
        source = fixture.source("The original source observation.")
        already_known = fixture.source("An already committed but unselected source.", receipt="9")
        view_sha = fixture.evidence_view([source])
        candidate = fixture.candidate(view_sha)
        fixture.adjudicate(candidate, view_sha)
        assert fixture.round_plan(candidate, view_sha) == (4, ZERO_SHA256)
        rewritten = fixture.candidate(view_sha, wording="Rewording does not add a fact.")
        assert fixture.round_plan(rewritten, view_sha) == (4, ZERO_SHA256)
        snapshot = fixture.evidence_view([source])
        assert snapshot != view_sha
        assert fixture.round_plan(fixture.candidate(snapshot), snapshot) == (4, ZERO_SHA256)
        rewrapped = fixture.source("The original source observation.", wording="Changed interpretation prose.", receipt="f")
        wrapper_view = fixture.evidence_view([rewrapped])
        assert fixture.round_plan(fixture.candidate(wrapper_view), wrapper_view) == (4, ZERO_SHA256)
        known_view = fixture.evidence_view([source, already_known])
        assert fixture.round_plan(fixture.candidate(known_view), known_view) == (4, ZERO_SHA256)
        with pytest.raises(StateStoreError, match="committed candidate"):
            fixture.round_plan("f" * 64, view_sha)
        with pytest.raises(StateStoreError, match="committed Evidence view"):
            fixture.round_plan(candidate, "f" * 64)
    finally:
        fixture.store.close()


def test_w06_new_source_fact_persists_three_rounds_without_hash_resets(tmp_path):
    fixture = _ReopenFixture(tmp_path)
    try:
        old = fixture.source("The original source observation.")
        old_view = fixture.evidence_view([old])
        known = fixture.source("Known before adjudication but outside its bound view.", receipt="9")
        fixture.adjudicate(fixture.candidate(old_view), old_view)
        new = fixture.source("A newly committed distinct source observation.", receipt="f")
        new_view = fixture.evidence_view([old, known, new])
        candidate = fixture.candidate(new_view)
        number, fact = fixture.round_plan(candidate, new_view)
        assert number == 1 and fact != ZERO_SHA256
        previous = ZERO_SHA256
        for number in (1, 2, 3):
            candidate = fixture.candidate(new_view, wording=f"Revision wording {number}.")
            assert fixture.round_plan(candidate, new_view) == (number, fact)
            previous = fixture.record_round(candidate, fact, number, previous)
            fixture.store.close()
            fixture = _ReopenFixture(tmp_path, reopen=True)
            assert fixture.round_plan(candidate, new_view) == (number + 1, fact)
        fixture.adjudicate(candidate, new_view, fact=fact)
        assert fixture.round_plan(candidate, new_view) == (4, ZERO_SHA256)
        assert fixture.round_plan(fixture.candidate(new_view, wording="Yet another phrasing."), new_view) == (4, ZERO_SHA256)
        assert fixture.store.verify()["verdict"] == "passed"
    finally:
        fixture.store.close()


def test_w06_invalidated_new_evidence_cannot_reopen(tmp_path):
    fixture = _ReopenFixture(tmp_path)
    try:
        old = fixture.source("An original source.")
        view_sha = fixture.evidence_view([old])
        fixture.adjudicate(fixture.candidate(view_sha), view_sha)
        new = fixture.source("A second source.", receipt="f")
        new_view = fixture.evidence_view([old, new])
        fixture.invalidate(new)
        assert fixture.round_plan(fixture.candidate(new_view), new_view) == (4, ZERO_SHA256)
    finally:
        fixture.store.close()


def test_w06_reopened_chain_keeps_budget_when_evidence_shrinks_or_returns(tmp_path):
    fixture = _ReopenFixture(tmp_path)
    try:
        old = fixture.source("Original source.")
        old_view = fixture.evidence_view([old])
        fixture.adjudicate(fixture.candidate(old_view), old_view)
        first = fixture.source("New source A.", receipt="f")
        second = fixture.source("New source B.", receipt="9")
        combined = fixture.evidence_view([old, first, second])
        candidate = fixture.candidate(combined)
        number, fact = fixture.round_plan(candidate, combined)
        assert number == 1 and fact != ZERO_SHA256
        previous = fixture.record_round(candidate, fact, 1)
        fixture.invalidate(second)
        reduced = fixture.evidence_view([old, first])
        assert fixture.round_plan(fixture.candidate(reduced), reduced) == (2, fact)
        returned = fixture.source("New source B.", receipt="8")
        restored = fixture.evidence_view([old, first, returned])
        assert fixture.round_plan(fixture.candidate(restored), restored) == (2, fact)
        another = fixture.source("New source C.", receipt="7")
        expanded = fixture.evidence_view([old, first, returned, another])
        assert fixture.round_plan(fixture.candidate(expanded), expanded) == (2, fact)
        reduced_candidate = fixture.candidate(reduced)
        for number in (2, 3):
            previous = fixture.record_round(reduced_candidate, fact, number, previous)
        fixture.adjudicate(reduced_candidate, reduced, fact=fact)
        old_return = fixture.source("New source B.", receipt="6")
        returned_after_adjudication = fixture.evidence_view([old, first, old_return])
        assert fixture.round_plan(fixture.candidate(returned_after_adjudication), returned_after_adjudication) == (4, ZERO_SHA256)
    finally:
        fixture.store.close()


def test_w06_explicit_revision_must_be_committed_later_and_bound_to_review(tmp_path, monkeypatch):
    from edara.agent import research_revision
    from edara.agent.store_v2 import ObjectRef, digest
    fixture = _ReopenFixture(tmp_path)
    try:
        source = fixture.source("Original source.")
        view_sha = fixture.evidence_view([source])
        candidate = fixture.candidate(view_sha)
        fixture.adjudicate(candidate, view_sha)
        body = dict(schema_version=research_revision.SCHEMA,
            source_state_ref=fixture.store.head().as_dict(),
            target_ref=fixture.store.view().reference("research_artifacts", candidate).as_dict(),
            execution_ref=ObjectRef(fixture.store.run_id, "skill_execution", "fixture/execution", "d" * 64, 1).as_dict(),
            instructions="Correct the explicitly identified target assumption.", created_at="2026-01-01T00:00:00Z")
        request = dict(body, request_id="revision-" + digest(body))
        # The upstream revision module owns ancestry traversal; this contract
        # test supplies its bound result and verifies the committed proof gate.
        monkeypatch.setattr(research_revision, "invocation_request",
            lambda _view, invocation: request if invocation == "bound-review" else None)
        from edara.agent.store_v2 import StateStoreError
        with pytest.raises(StateStoreError, match="committed revision request"):
            fixture.round_plan(candidate, view_sha, review_invocation_id="bound-review")
        fixture.save("revision_request", request, "revision_requests", request["request_id"])
        assert fixture.round_plan(candidate, view_sha, review_invocation_id="unrelated-review") == (4, ZERO_SHA256)
        number, fact = fixture.round_plan(candidate, view_sha, review_invocation_id="bound-review")
        assert number == 1 and fact != ZERO_SHA256
        fixture.record_round(candidate, fact, 1)
        assert fixture.round_plan(candidate, view_sha, review_invocation_id="bound-review") == (2, fact)
        fixture.adjudicate(candidate, view_sha, fact=fact)
        assert fixture.round_plan(candidate, view_sha, review_invocation_id="bound-review") == (4, ZERO_SHA256)
    finally:
        fixture.store.close()
