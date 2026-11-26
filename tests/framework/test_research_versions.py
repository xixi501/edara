from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.db import Database, now
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.models import ExecutionContext, PromotionRequest, ReviewRequest, VersionRequest
from edara.framework.research.reviews import Reviewer, get_bundle, run_bundle
from edara.framework.research.service import ResearchService


@pytest.fixture
def research(tmp_path):
    db = Database(tmp_path / "research.db")
    RuntimeService(db.conn).initialize()
    OperationService(db.conn).initialize()
    svc = ResearchService(db.conn)
    svc.initialize()
    contract = svc.register_contract({"topic": "Test competing source-grounded hypotheses",
        "rq_ids": ["rq-1", "rq-2"], "research_questions": ["Does the contrast explain the outcome?", "Can it generalize?"],
        "scope_rq_ids": ["rq-1", "rq-2"], "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")}})
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     ("p", "Paper", "fixture", "raw-hash", "fixture", "fake", "parsed", stamp))
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                     ("s", "p", 1, "Result", "Observed a bounded effect.", "section-hash", stamp))
        for identity in ("e1", "e2"):
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)", (identity, "p", "s", "atom", "A bounded effect was observed.", "{}",
                         "Observed a bounded effect.", "admitted", "accepted_with_limits", stamp))
        gap_data = {
            "gap_id": "g",
            "motif": "missing_bridge",
            "claim": "The bridge has not been evaluated.",
            "evidence_ids": ["e1", "e2"],
            "mechanism_ids": [],
            "conditions": [],
            "reason": "A cross-condition comparison is missing.",
            "rq_ids": ["rq-1"],
        }
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
            ("material:gap:g", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "g", "data": gap_data}), stamp),
        )
    yield db, svc, contract
    db.close()


def idea_request(contract, *, artifact="idea-a", head=None, key="create-a", payload=None):
    return VersionRequest(artifact_id=artifact, kind="idea", expected_head=head,
        topic_contract_version=contract["version_id"], idempotency_key=key, reason="Create an explicit prospective design",
        execution_context=ExecutionContext(source="test", actor="author"),
        payload=payload or {"title": "Bounded contrast", "gap_id": "g", "operator": "measurement",
            "mechanism": "Measure the bridge under two contrasting conditions.",
            "prediction": "The contrast changes the observable outcome.",
            "falsifier": "The outcome does not change under the contrast.",
            "evidence_ids": ["e1", "e2"], "mechanism_ids": [], "rq_ids": ["rq-1"]})


def approve(db, svc, version, *, overrides=None, key=None):
    reviewers = fake_reviewers(db, overrides=overrides)
    policy = svc.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = svc.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=version["topic_contract_version"], idempotency_key=key or "review-" + version["version_id"],
        mode="fake", execution_context=ExecutionContext(source="test", actor="operator")), policy)
    run_bundle(db, bundle["bundle_id"], reviewers)
    return svc.eligibility(version["version_id"])


def promotion(svc, version, *, key="promote", reason="Only eligible candidate in this comparison"):
    eligibility = svc.eligibility(version["version_id"])
    return PromotionRequest(candidate_version_id=version["version_id"], expected_candidate_head=version["version_id"],
        expected_topic_contract_version=version["topic_contract_version"],
        expected_selection_revision=(svc.current_selection() or {}).get("selection_revision", 0),
        review_bundle_id=eligibility["review_bundle_id"], binding_fingerprint=eligibility["binding_fingerprint"],
        idempotency_key=key, reason=reason, comparison_refs=(version["version_id"],),
        execution_context=ExecutionContext(source="test", actor="selector"))


def test_same_science_reuses_version_without_calls(research):
    db, svc, contract = research
    first = svc.create_version(idea_request(contract))
    assert approve(db, svc, first)["qualification"] == "eligible"
    payload = {**first["payload"], "evidence_ids": ["e2", "e1"], "status": "pruned"}
    same = svc.create_version(idea_request(contract, head=first["version_id"], key="same", payload=payload))
    assert same["version_id"] == first["version_id"]
    assert same["unchanged"]
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 3
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE research_versions SET content_hash='forged'")
    db.conn.rollback()


def test_scientific_revision_cannot_inherit_review_or_stale_promotion(research):
    db, svc, contract = research
    old = svc.create_version(idea_request(contract))
    approve(db, svc, old)
    command = promotion(svc, old)
    new = svc.create_version(idea_request(contract, head=old["version_id"], key="revision",
        payload={**old["payload"], "falsifier": "A different contrast must fail to change the outcome."}))
    assert new["revision_number"] == 2
    assert svc.eligibility(old["version_id"])["qualification"] == "stale"
    assert svc.eligibility(new["version_id"])["qualification"] == "undetermined"
    with pytest.raises(FrameworkError) as error:
        svc.promote(command)
    assert error.value.code == "stale_snapshot"
    assert svc.current_selection() is None


def test_required_partial_cannot_be_compensated_by_other_passes(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    result = approve(db, svc, version, overrides={"rq:rq-1": "partial"})
    assert result["qualification"] == "ineligible"
    with pytest.raises(FrameworkError) as error:
        svc.promote(promotion(svc, version))
    assert error.value.code == "candidate_ineligible"
    bundle = get_bundle(db.conn, result["review_bundle_id"])
    assert all(a["result"]["items"]["rq:rq-1"]["verdict"] == "partial" for a in bundle["attempts"])


def test_idempotent_selection_is_atomic_across_connections(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    command = promotion(svc, version)
    def submit():
        conn = sqlite3.connect(db.path, timeout=10)
        try:
            return ResearchService(conn).promote(command)
        finally:
            conn.close()
    with ThreadPoolExecutor(max_workers=2) as executor:
        receipts = list(executor.map(lambda _: submit(), range(2)))
    assert receipts[0] == receipts[1]
    assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='research_promoted'")["n"] == 1
    with pytest.raises(FrameworkError) as error:
        svc.promote(command.model_copy(update={"reason": "Different content for the same command key"}))
    assert error.value.code == "idempotency_conflict"


def test_selection_rolls_back_whole_transaction_on_event_failure(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    command = promotion(svc, version)
    db.execute("CREATE TRIGGER fail_promotion BEFORE INSERT ON events WHEN NEW.kind='research_promoted' "
               "BEGIN SELECT RAISE(ABORT,'injected write failure'); END")
    db.conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        svc.promote(command)
    assert svc.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='research_promoted'")["n"] == 0
    db.execute("DROP TRIGGER fail_promotion")
    db.conn.commit()
    assert svc.promote(command)["selection_revision"] == 1


def test_evidence_revocation_blocks_current_eligibility(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    db.execute("UPDATE evidence SET status='rejected' WHERE evidence_id='e1'")
    db.conn.commit()
    result = svc.eligibility(version["version_id"])
    assert result["qualification"] == "stale"
    assert any(item["code"] == "evidence_not_admissible" for item in result["blocking_reasons"])


def test_contract_question_change_invalidates_old_binding(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    changed = svc.register_contract({"topic": "Test competing source-grounded hypotheses", "rq_ids": ["rq-1"],
        "research_questions": ["A different scientific question?"], "scope_rq_ids": ["rq-1"]}, expected_version=contract["version_id"])
    assert changed["version_id"] != contract["version_id"]
    assert svc.eligibility(version["version_id"])["qualification"] == "stale"


def test_contract_adoption_cannot_silently_replace_active_scope(research):
    _, svc, original = research
    with pytest.raises(FrameworkError) as error:
        svc.register_contract({"topic": "A different scope", "rq_ids": ["rq-1"],
                               "research_questions": ["A different question?"], "scope_rq_ids": ["rq-1"]})
    assert error.value.code == "stale_snapshot"
    assert svc.current_contract()["version_id"] == original["version_id"]


def test_nested_unknown_scientific_content_is_not_silently_discarded(research):
    _, svc, contract = research
    request = idea_request(contract)
    payload = {**request.payload, "experiment": {
        "hypothesis": "The controlled contrast changes the outcome.",
        "manipulation": "Compare the two declared conditions.", "primary_rq_id": "rq-1",
        "factors": [{"name": "condition", "levels": ["control", "change"]}],
        "conditions": [{"label": "control", "factor_levels": {"condition": "control"}},
                       {"label": "change", "factor_levels": {"condition": "change"}}],
        "baseline": ["control"], "primary_outcome": "measured difference", "data": ["planned fixture data"],
        "repetitions": 2, "analysis_unit": "item", "resource_envelope": "resource access pending",
        "unreviewed_conclusion": "An extra scientific assertion must not disappear in validation."}}
    with pytest.raises(FrameworkError) as error:
        svc.create_version(request.model_copy(update={"payload": payload}))
    assert error.value.code == "invalid_scientific_payload"
    assert svc.head(request.artifact_id) is None


def test_exact_parent_chain_and_local_revision_invalidation(research):
    db, svc, contract = research
    idea = svc.create_version(idea_request(contract))
    approve(db, svc, idea)
    svc.promote(promotion(svc, idea))
    method_request = VersionRequest(artifact_id="method-a", kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method", reason="Design the selected contrast", execution_context=ExecutionContext(source="test", actor="designer"),
        payload={"title": "Contrast method", "steps": ["Assign units to the contrasting conditions."],
                 "validation": ["Compare the preregistered observable."], "required_evidence": ["e1"]})
    method = svc.create_version(method_request)
    assert approve(db, svc, method)["qualification"] == "eligible"
    proposal_request = VersionRequest(artifact_id="proposal-a", kind="proposal", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(method["version_id"],),
        idempotency_key="proposal", reason="Present the reviewed research design", execution_context=ExecutionContext(source="test", actor="editor"),
        payload={"title": "Prospective contrast", "problem": "The contrast remains unresolved.", "gap": "No controlled contrast is available.",
                 "idea": "Measure the two contrasting conditions.", "method": method["payload"]["steps"],
                 "validation": method["payload"]["validation"], "rq_coverage": {"rq-1": "direct"},
                 "claims": [{"section": "problem", "text": "A bounded source observation motivates the design.", "evidence_ids": ["e1"]}]})
    proposal = svc.create_version(proposal_request)
    approve(db, svc, proposal)
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 9
    revised = svc.create_version(method_request.model_copy(update={"expected_head": method["version_id"], "idempotency_key": "method-revised",
        "payload": {**method["payload"], "steps": ["Use a different unit assignment."]}}))
    assert revised["version_id"] != method["version_id"]
    assert svc.eligibility(idea["version_id"])["qualification"] == "eligible"
    assert svc.eligibility(proposal["version_id"])["qualification"] == "stale"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 9


def test_independent_candidate_does_not_invalidate_selected_idea(research):
    db, svc, contract = research
    selected = svc.create_version(idea_request(contract))
    approve(db, svc, selected)
    svc.promote(promotion(svc, selected))
    svc.create_version(idea_request(contract, artifact="idea-b", key="other",
        payload={**selected["payload"], "title": "An independent alternative hypothesis",
                 "prediction": "The alternative contrast changes a different observable."}))
    assert svc.eligibility(selected["version_id"])["qualification"] == "eligible"


def test_new_artifact_identity_cannot_buy_another_identical_scientific_review(research):
    db, svc, contract = research
    original = svc.create_version(idea_request(contract))
    approve(db, svc, original)
    with pytest.raises(FrameworkError) as error:
        svc.create_version(idea_request(contract, artifact="renamed-candidate", key="alias"))
    assert error.value.code == "duplicate_scientific_content"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 3


def test_read_only_snapshot_ignores_logs_and_costs(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    before = svc.snapshot()["snapshot_token"]
    db.execute("DROP TRIGGER immutable_events_update")
    db.execute("UPDATE events SET payload=json_set(payload, '$.cost_microusd', 42) WHERE kind='fake_call'")
    db.event("research", "test_log", None, {})
    conn = sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        assert ResearchService(conn).snapshot()["snapshot_token"] == before
    finally:
        conn.close()


def test_legacy_read_does_not_initialize_or_convert_acceptance(tmp_path):
    from edara.framework.scout.db import ensure_schema

    db = Database(tmp_path / "research.db")
    ensure_schema(db)
    svc = ResearchService(db.conn)
    before = db.conn.total_changes
    assert svc.snapshot()["legacy_unbound"]
    assert svc.eligibility("old-accepted")["qualification"] == "legacy_unbound"
    assert db.conn.total_changes == before
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='research_versions'")
    db.close()


def test_fake_qualification_never_converts_to_live(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    db.meta_set("p2_mode", "live")
    result = svc.eligibility(version["version_id"])
    assert result["qualification"] == "undetermined"
    assert result["blocking_reasons"][0]["code"] == "mode_mismatch"


def test_independent_review_limit_is_inherited_and_verified_at_next_stage(research):
    db, svc, contract = research
    idea = svc.create_version(idea_request(contract))
    class LimitClient(FakeStageClient):
        def response(self, request):
            value = super().response(request)
            value["carried_limits"] = [{"text": "Specify a control for the observed source limitation.",
                "required_by": "method_to_proposal", "evidence_refs": ["e1"]}]
            return value
    reviewers = fake_reviewers(db)
    reviewers[0] = Reviewer("limit-reviewer", "fixture", "limit-reviewer-v1", LimitClient(db))
    policy = svc.review_policy(idea["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = svc.prepare_review({"version_id": idea["version_id"], "expected_head": idea["version_id"],
        "expected_topic_contract_version": contract["version_id"], "idempotency_key": "limits-review", "mode": "fake",
        "execution_context": {"source": "test", "actor": "review-coordinator"}}, policy)
    run_bundle(db, bundle["bundle_id"], reviewers)
    qualifying = svc.eligibility(idea["version_id"])
    assert qualifying["qualification"] == "eligible"
    limitation = qualifying["carried_limits"][0]
    svc.promote(promotion(svc, idea))
    method = svc.create_version({"artifact_id": "method-limits", "kind": "method", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [idea["version_id"]],
        "idempotency_key": "limited-method", "reason": "Design the method with carried requirements",
        "execution_context": {"source": "test", "actor": "designer"},
        "payload": {"title": "Limited method", "steps": ["Compare conditions."], "validation": ["Estimate contrast."],
                    "required_evidence": ["e1"]}})
    assert limitation in method["requirements"]
    criterion = "requirement:" + limitation["requirement_id"]
    assert criterion in svc.review_packet(method["version_id"])["required_criteria"]
    assert approve(db, svc, method, overrides={criterion: "partial"})["qualification"] == "ineligible"
