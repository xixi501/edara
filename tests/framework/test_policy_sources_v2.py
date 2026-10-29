"""Actual source transitions and durable search reuse; external replies are fixtures."""
from __future__ import annotations

import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.materials import admit_upload, staged_documents
from edara.framework.scout.admission import AdmissionRunner, preflight_admission, read_sections, source_state
from edara.framework.scout.runner import ScoutRunner, search_history
from tests.framework.test_policy_materials import _workspace
from tests.framework.test_research_versions import research


def work():
    return WorkItem(source="fixture", external_id="source-one", title="A source about observation units",
                    authors="Fixture", year="2026", url="https://example.invalid/source", abstract="A bounded observation.")


def test_metadata_score_only_ranks_and_successful_query_reuses_original_response(tmp_path):
    client = FakeSearchClient({"query": [work()]})
    runner = ScoutRunner(tmp_path, client, mode="fake", max_queries=1, max_results=2)
    try:
        first = runner.run("中文研究问题", ["query"], directions=[{"name": "first direction", "queries": ["query"]}])
        assert first["literature_hits"][0]["status"] == "reference"
        assert first["literature_hits"][0]["relevance"] == 0
        original = search_history(runner.db.conn)[0]
        original_result = runner.db.fetchone("SELECT result FROM jobs WHERE job_id=?", (original["job_id"],))["result"]
        second = runner.run("中文研究问题", ["query"], directions=[{"name": "other direction", "queries": ["query"]}])
        assert client.queries == ["query"]
        assert second["reused_queries"] == 1 and second["literature_hits"] == first["literature_hits"]
        history = search_history(runner.db.conn, "中文研究问题")
        assert len(history) == 2 and history[-1]["reused_from"] == original["job_id"]
        assert history[-1]["directions"][0]["name"] == "other direction"
        assert runner.db.fetchone("SELECT result FROM jobs WHERE job_id=?", (original["job_id"],))["result"] == original_result
        assert runner.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
        before = runner.db.conn.total_changes
        runner.db.conn.execute("PRAGMA query_only=ON")
        assert search_history(runner.db.conn) == history
        assert runner.db.conn.total_changes == before
    finally:
        runner.close()


def test_failed_query_is_not_cached_as_done_and_new_attempt_preserves_failure(tmp_path):
    class Search:
        source = "fixture"
        attempts = 0
        def search(self, query, *, max_results):
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("Fixture metadata endpoint unavailable")
            return [work()]
    client = Search()
    runner = ScoutRunner(tmp_path, client, mode="fake", max_queries=1)
    try:
        failed = runner.run("A bounded question", ["query"])
        assert failed["status"] == "partial" and failed["hits"] == 0
        original = dict(runner.db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
        passed = runner.run("A bounded question", ["query"])
        assert passed["status"] == "done" and client.attempts == 2
        assert search_history(runner.db.conn)[0]["status"] == "failed"
        assert dict(runner.db.fetchone("SELECT * FROM jobs WHERE job_id=?", (original["job_id"],))) == original
        assert runner.db.fetchone("SELECT status FROM scout_queries")["status"] == "failed"
        runner.run("A bounded question", ["query"])
        assert client.attempts == 2
    finally:
        runner.close()


def test_real_upload_state_and_explicit_section_extraction_do_not_rebuy_old_evidence(tmp_path):
    db, dispatcher, documents = _workspace(tmp_path)
    path = dispatcher.workspace / documents[0]["path"]
    raw = "\n\n".join(f"## Section {index}\n\nThe observed outcome for independent case {index} was bounded by the declared condition."
                       for index in range(1, 7)).encode()
    path.write_bytes(raw)
    documents[0]["sha256"] = hashlib.sha256(raw).hexdigest()
    (dispatcher.workspace / "topic.json").write_text(json.dumps({"topic": "Independent observations", "documents": documents}), encoding="utf-8")
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]},
               "budget_microusd": 100_000}
    try:
        assert not staged_documents(db.conn)[0]["parsed"]
        with execution_scope(db, kind="source-fixture", config={"mode": "fake"}, budget_microusd=100_000):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                result = admit_upload(dispatcher, request, db, job)
        state = staged_documents(db.conn)[0]
        assert state["processed"] and state["parsed"] and state["evidence_count"] > 0
        assert state["paper_id"] == result["paper_id"] and state["source_ref"] == result["hit_id"]
        assert state["document_sha256"] == documents[0]["sha256"]
        assert all("document_sha256" not in json.loads(e["payload"]) for e in db.fetchall("SELECT payload FROM evidence"))
        original = {e["evidence_id"]: dict(e) for e in db.fetchall("SELECT * FROM evidence")}
        calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
        admission = AdmissionRunner(dispatcher.workspace)
        try:
            replay = admission.run(result["hit_id"], document=result["snapshot_path"], mode="fake")
            assert replay["reused"] and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
            section_id = state["unprocessed_section_ids"][0]
            before = db.conn.total_changes
            packet = read_sections(db.conn, state["paper_id"], [section_id])
            assert packet["sections"][0]["text"] and db.conn.total_changes == before
            more = admission.run_sections(state["paper_id"], [section_id], mode="fake", budget_microusd=100_000)
            assert more["extracted_section_ids"] == [section_id] and more["added_evidence"] > 0
            assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls + 1
            assert all(dict(db.fetchone("SELECT * FROM evidence WHERE evidence_id=?", (key,))) == value for key, value in original.items())
            again = admission.run_sections(state["paper_id"], [section_id], mode="fake", budget_microusd=100_000)
            assert again["reused_section_ids"] == [section_id] and again["extracted_section_ids"] == []
            assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls + 1
            assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        finally:
            admission.close()
    finally:
        db.close()


def profile():
    return {"profile_id": "fixture", "account_id": "fixture", "base_url": "https://example.invalid/v1",
            "model": "fixture", "model_family": "fixture", "credential_env": "EDARA_FIXTURE_SOURCE_KEY",
            "context_window": 8000, "max_output_tokens": 1000, "capability_verified": True,
            "capability_source": "offline fixture", "pricing": {"version": "fixture", "input_microusd_per_million": 1,
                "output_microusd_per_million": 1, "source_url": "https://example.invalid/prices", "checked_on": "2026-10-23", "verified": True}}


@pytest.mark.parametrize("missing,expected", [("model", "model_config_required"), ("credential", "credential_missing"),
    ("parser", "parser_config_required"), ("budget", "budget_required")])
def test_live_preflight_missing_resources_has_no_database_or_provider_effect(tmp_path, monkeypatch, missing, expected):
    db = Database(tmp_path / "research.db")
    monkeypatch.delenv("EDARA_FIXTURE_SOURCE_KEY", raising=False)
    if missing != "credential":
        monkeypatch.setenv("EDARA_FIXTURE_SOURCE_KEY", "fixture-only-not-a-live-credential")
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as blocked:
            preflight_admission(db.conn, mode="live", model_config=None if missing == "model" else profile(),
                budget_microusd=0 if missing == "budget" else 1000)
        assert blocked.value.code == expected
        assert db.conn.total_changes == before and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
        assert not (tmp_path / "parser-cache").exists()
    finally:
        db.close()


def test_inspected_material_page_becomes_selectable_in_the_next_observation(research):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.models import PolicyDecision
    from edara.framework.policy.offers import reference_catalog
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.science import PolicyScienceService
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"])
    works = [work().model_copy(update={"external_id": f"candidate-{i}", "title": f"Recorded source {i}"}) for i in range(24)]
    scout = ScoutRunner(db.path.parent, FakeSearchClient({"query": works}), mode="fake", max_queries=1, max_results=24)
    try:
        scout.run(contract["payload"]["topic"], ["query"])
    finally:
        scout.close()
    before = snapshot(db.conn)
    assert len(before["literature_hits"]) == 12
    assert before["pagination"]["literature_hits"]["omitted"] == 12
    decision = PolicyDecision(action="inspect", target="collection:literature_hits",
        mandate_version=mandate["version_id"], contract_version=contract["version_id"],
        observation_id=before["observation_id"], expected_selection_revision=0,
        parameters={"collection": "literature_hits", "cursor": "12", "limit": 12},
        reason="Inspect the remaining actual references before choosing a source.")
    dispatcher = Dispatcher(db.path.parent, mode="fake")
    with execution_scope(db, kind="policy", config={"mode": "fake"}, budget_microusd=100_000):
        parent = start_job(db, kind="policy_inspect", phase="policy_dispatch", payload={"decision": decision.model_dump(mode="json")})
        with job_scope(db, parent):
            result = ResearchActions(dispatcher, db).dispatch(decision)
            finish_job(db, parent, result=result)
    assert len(result["page"]["items"]) == 12
    after = snapshot(db.conn)
    assert len(after["literature_hits"]) == 24
    assert after["pagination"]["literature_hits"]["next_cursor"] is None
    assert after["omitted"]["literature_hits"] == 0
    ids = {ref["id"] for ref in reference_catalog(after).values()}
    assert {hit["hit_id"] for hit in result["page"]["items"]} <= ids
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0


def test_queued_review_is_recoverable_before_first_reviewer_attempt(research):
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research.models import ExecutionContext, ReviewRequest
    from tests.framework.test_research_versions import idea_request
    db, scientific, contract = research
    version = scientific.create_version(idea_request(contract))
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    suite = fake_reviewers(db)
    bundle = scientific.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="queued-review", mode="fake",
        execution_context=ExecutionContext(source="test", actor="coordinator")),
        scientific.review_policy(version["version_id"], reviewers=[r.descriptor() for r in suite]))
    assert bundle["attempts"] == []
    before = db.conn.total_changes
    view = snapshot(db.conn, budget_microusd=100_000)
    assert any(p["bundle_id"] == bundle["bundle_id"] for p in view["technical_pending"])
    assert any(o.action == "review_version" and o.operation == "recover" and o.target_version == version["version_id"]
               for o in offers_from_view(view))
    assert db.conn.total_changes == before


def test_source_receipt_recovers_own_completed_p1a_before_action_finish(tmp_path, monkeypatch):
    from edara.framework.policy import materials
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.scout.admission import source_receipt, source_continuation
    from tests.framework.test_research_recovery import FixtureCrash
    db, dispatcher, documents = _workspace(tmp_path)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]},
               "budget_microusd": 100_000}
    def crash(db, job, result):
        assert result["status"] == "admitted"
        raise FixtureCrash("P1a facts and map committed before source-action receipt")
    monkeypatch.setattr(materials, "record_source_receipt", crash)
    try:
        with pytest.raises(FixtureCrash):
            with execution_scope(db, kind="policy", config={"mode": "fake"}, budget_microusd=100_000):
                child = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
                with job_scope(db, child):
                    before = snapshot(db.conn)
                    admit_upload(dispatcher, request, db, child)
        after = snapshot(db.conn)
        calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
        total_changes = db.conn.total_changes
        receipt = source_receipt(db.conn, child, request)
        assert receipt["status"] == "admitted" and receipt["recovered_source_receipt"]
        assert receipt["job_id"] == child and receipt["document_sha256"] == documents[0]["sha256"]
        assert source_continuation(db.conn, child, request, before, after)
        assert db.conn.total_changes == total_changes and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
        with execution_scope(db, kind="other-source-action", config={"mode": "fake"}, budget_microusd=100_000):
            other = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            assert source_receipt(db.conn, other, request) is None
    finally:
        db.close()


def test_partial_source_unknown_keeps_original_job_and_rejects_external_snapshot_changes(tmp_path, monkeypatch):
    import copy
    import httpx
    from edara.framework.p1a.client import heuristic_fake_atomizer
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.scout.admission import source_receipt, source_continuation, source_pending
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db, dispatcher, documents = _workspace(tmp_path)
    configured = _profile()
    dispatcher.mode = "live"
    dispatcher.admission_model_config = configured.model_dump(mode="json")
    db.meta_set("research_mode", "live")
    monkeypatch.setenv(configured.credential_env, "offline-fixture")
    sends = []
    async def send(prepared, profile):
        sends.append(prepared.request_fingerprint)
        if len(sends) == 2:
            raise httpx.ReadTimeout("Fixture source response lost after dispatch")
        content = prepared.body["messages"][-1]["content"]
        return _raw(prepared, content=json.dumps(heuristic_fake_atomizer(content)))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]},
               "budget_microusd": 100_000}
    try:
        with pytest.raises(FrameworkError) as unknown:
            with execution_scope(db, kind="policy", config={"mode": "live"}, budget_microusd=100_000):
                child = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
                with job_scope(db, child):
                    before = snapshot(db.conn)
                    admit_upload(dispatcher, request, db, child)
        assert unknown.value.code == "outcome_unknown" and len(sends) == 2
        after = snapshot(db.conn)
        assert after["evidence_bindings"] and source_pending(db.conn)
        assert source_receipt(db.conn, child, request) is None
        assert source_continuation(db.conn, child, request, before, after)
        edited = copy.deepcopy(after)
        edited["research"]["snapshot_token"] = "another-current-contract-or-version"
        assert not source_continuation(db.conn, child, request, before, edited)
        foreign = copy.deepcopy(after)
        foreign["evidence_bindings"]["unrelated-evidence"] = "another-publication"
        assert not source_continuation(db.conn, child, request, before, foreign)
        with execution_scope(db, kind="new-source-action", config={"mode": "live"}, budget_microusd=100_000):
            with pytest.raises(FrameworkError) as refused:
                preflight_admission(db.conn, mode="live", model_config=dispatcher.admission_model_config,
                    budget_microusd=100_000, document=dispatcher.workspace / documents[0]["path"],
                    document_sha256=documents[0]["sha256"])
            assert refused.value.code == "outcome_unknown"
        assert len(sends) == 2
    finally:
        db.close()
