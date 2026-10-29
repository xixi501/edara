from __future__ import annotations

import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.p1b.agents import Critic
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p1b.models import WorkItem
from edara.framework.p2.agents import CrossLinker, P2GapFinder
from edara.framework.policy.atom_evidence import atom_binding, limits, make_target
from edara.framework.policy.entrypoints import start_job
from edara.framework.scout.admission import AdmissionRunner
from edara.framework.scout.runner import ScoutRunner, source_identity
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research


def _target(db, **bounds):
    return make_target(atom_binding(db.conn, "e1"), "support", "Test the stated mechanism across domains", limits(bounds))


def _source(db, identity="other", *, mode="fake"):
    text = "The bounded effect reverses when the observation threshold changes."
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", (identity, "Different-domain observation", "fixture", "raw-" + identity, "fixture", mode, "parsed", stamp))
        for ordinal, title, body in ((1, "Topic background", "The topic vocabulary supplies background without the tested mechanism."),
                                     (2, "Threshold measurement", text)):
            section_id = identity + "-" + str(ordinal)
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,1,?)",
                (section_id, identity, ordinal, title, body, hashlib.sha256(body.encode()).hexdigest(), stamp))
    return text


def _evidence(db, paper, identity, *, claim=None):
    section = db.fetchone("SELECT * FROM sections WHERE section_id=?", (paper + "-2",))
    with db.transaction() as conn:
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (identity, paper, section["section_id"], "statement", claim or section["text"], '{"metric":"bounded response","conditions":["changed threshold"]}',
             section["text"], 0, len(section["text"]), "admitted", "accepted_with_limits", now()))


def test_target_selection_extraction_relation_and_review_use_frozen_http_inputs(research, tmp_path, monkeypatch):
    db, _, _ = research
    quote = _source(db, mode="live")
    caption = "Figure 1. A comparison of the bounded response across conditions."
    body = quote + "\n\n" + caption
    db.execute("UPDATE sections SET text=?,text_sha256=? WHERE section_id='other-2'",
               (body, hashlib.sha256(body.encode()).hexdigest()))
    db.conn.commit()
    target = _target(db, max_sections=1)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sends = []

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        sends.append(packet)
        if "sections" in packet:
            value = {"section_ids": ["other-2"], "reason": "The threshold changes the measured bounded effect"}
        elif "section_text" in packet:
            value = {"atoms": [], "statements": [
                {"claim": text, "quote": text, "metric": "bounded response", "conditions": ["changed threshold"]}
                for text in (quote, caption)]}
        elif "candidates" in packet:
            value = {"assessments": [{"evidence_id": item["evidence_id"], "actual_relation": "contradicts",
                "reason": "The measured effect reverses under the comparable condition", "conditions": ["changed threshold"],
                "limitations": ["One observation; replication is not established"]} for item in packet["candidates"]]}
        else:
            assert packet["target_kind"] == "cross_relation"
            value = {"verdict": "accepted_with_limits", "scores": {"support": 4, "specificity": 4},
                     "findings": [{"code": "bounded", "message": "Only this condition is supported"}], "reason": "The quote supports the counterevidence relation"}
        return _raw(prepared, content=json.dumps(value), model=configured.model)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    runner = AdmissionRunner(tmp_path)
    client = LiveModelClient(db, profile, budget_microusd=1_000_000, phase="p2")
    try:
        with execution_scope(db, kind="atom-fixture", config={"mode": "live"}, budget_microusd=1_000_000):
            outer = start_job(db, kind="policy-fixture", phase="fixture", payload={})
            with job_scope(db, outer):
                parent = start_job(db, kind="atom-fixture", phase="fixture", payload={"target": target})
            with job_scope(db, parent):
                source = runner.run_sections("other", None, mode="live", model_config=profile.model_dump(mode="json"),
                    budget_microusd=1_000_000, evidence_target=target)
                assert source["selected_section_ids"] == ["other-2"] and len(source["evidence_ids"]) == 1
                assert len(source["extracted_evidence_ids"]) == 2
                assert len(source["evidence_projection"]["excluded"]) == 1
                rejected = source["evidence_projection"]["excluded"][0]
                assert db.fetchone("SELECT verdict FROM reviews WHERE review_id=?", (rejected["review_id"],))["verdict"] == "rejected"
                assert source["extracted_section_ids"] == ["other-2"]  # legacy atomized=1 cannot suppress a new need
                edges = CrossLinker(db, client).run_target(target, source["evidence_ids"], parent)
                review = Critic(db, client).run_cross_edges(target, edges["edge_ids"], parent)
                assert edges["assessments"][0]["actual_relation"] == "contradicts"
                assert review["reviews"][0]["verdict"] == "accepted_with_limits"
                calls = len(sends)
                repeated = runner.run_sections("other", None, mode="live", model_config=profile.model_dump(mode="json"),
                    budget_microusd=1_000_000, evidence_target=target)
                assert repeated["reused_section_ids"] == ["other-2"]
                assert CrossLinker(db, client).run_target(target, source["evidence_ids"], parent) == edges
                assert Critic(db, client).run_cross_edges(target, edges["edge_ids"], parent)["reviews"][0]["reused"]
                assert len(sends) == calls == 4
        assert all(packet.get("evidence_target", packet.get("artifact", {}).get("evidence_target")) == target for packet in sends)
        review_packet = sends[-1]
        assert review_packet["topic"] == "" and review_packet["allowed_rq_ids"] == ["atom:e1"]
        assert "research_questions" not in json.dumps(review_packet)
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 4
        assert db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='cross_relation'")["n"] == 1
    finally:
        runner.close()


def test_target_relation_empty_and_topic_only_results_do_not_create_scientific_edges(research):
    db, _, _ = research
    _source(db)
    _evidence(db, "other", "candidate")
    target = _target(db)
    calls = []
    def assess(prompt):
        calls.append(json.loads(prompt))
        return {"assessments": [{"evidence_id": "candidate", "actual_relation": "insufficient",
            "reason": "Topic vocabulary does not test the atomic mechanism", "conditions": [], "limitations": ["No direct evidence"]}]}
    client = FixtureJsonClient(atom_evidence_relations=assess)
    with execution_scope(db, kind="atom-fixture", budget_microusd=0):
        parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
        with job_scope(db, parent):
            linker = CrossLinker(db, client)
            assert linker.run_target(target, [], parent)["assessments"] == []
            result = linker.run_target(target, ["candidate"], parent)
            assert result["edge_ids"] == [] and result["assessments"][0]["actual_relation"] == "insufficient"
            assert linker.run_target(target, ["candidate"], parent) == result
    assert len(calls) == 1 and db.fetchone("SELECT COUNT(*) n FROM p2_cross_edges")["n"] == 0


def test_target_relations_reject_missing_candidate_and_foreign_endpoints(research):
    db, _, _ = research
    _source(db)
    _evidence(db, "other", "candidate")
    target = _target(db)
    client = FixtureJsonClient(atom_evidence_relations=lambda _: {"assessments": []})
    with execution_scope(db, kind="atom-fixture", budget_microusd=0):
        parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
        with job_scope(db, parent):
            for ids in (["missing"], ["candidate"], ["candidate", "candidate"], ["e1"]):
                with pytest.raises(FrameworkError):
                    CrossLinker(db, client).run_target(target, ids, parent)
    assert db.fetchone("SELECT COUNT(*) n FROM p2_cross_edges")["n"] == 0


def test_multiple_source_relations_keep_distinct_children_and_reuse_completed_results(research):
    db, _, _ = research
    for identity in ("one", "two"):
        _source(db, identity)
        _evidence(db, identity, identity + "-evidence")
    target = _target(db)
    calls = []
    def assess(prompt):
        packet = json.loads(prompt)
        calls.append(packet)
        return {"assessments": [{"evidence_id": packet["candidates"][0]["evidence_id"], "actual_relation": "bounds",
            "reason": "The observation narrows the conditions", "conditions": ["measurement threshold"], "limitations": []}]}
    client = FixtureJsonClient(atom_evidence_relations=assess)
    with execution_scope(db, kind="atom-fixture", budget_microusd=0):
        parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
        with job_scope(db, parent):
            linker = CrossLinker(db, client)
            first = linker.run_target(target, ["one-evidence"], parent)
            second = linker.run_target(target, ["two-evidence"], parent)
            assert first["assessments"][0]["job_id"] != second["assessments"][0]["job_id"]
            assert linker.run_target(target, ["one-evidence"], parent) == first
            assert linker.run_target(target, ["two-evidence"], parent) == second
    assert len(calls) == 2


def test_empty_target_section_selection_stops_without_extraction(research, tmp_path):
    db, _, _ = research
    _source(db)
    target = _target(db)
    calls = []
    def select(prompt):
        calls.append(json.loads(prompt))
        return {"section_ids": [], "reason": "No source section addresses the atomic proposition"}
    runner = AdmissionRunner(tmp_path)
    client = FixtureJsonClient(atom_evidence_sections=select)
    try:
        with execution_scope(db, kind="atom-fixture", budget_microusd=0):
            parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
            with job_scope(db, parent):
                result = runner._run_sections("other", None, mode="fake", model_config=None, budget_microusd=0,
                    evidence_target=target, client=client)
                repeated = runner._run_sections("other", None, mode="fake", model_config=None, budget_microusd=0,
                    evidence_target=target, client=client)
                assert result == repeated
        assert result["status"] == "no_relevant_sections" and result["evidence_ids"] == []
        assert len(calls) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atomize'")["n"] == 0
    finally:
        runner.close()


def test_target_edges_only_feed_scientific_consumers_after_independent_acceptance(research):
    db, _, _ = research
    _source(db)
    _evidence(db, "other", "candidate")
    target = _target(db)
    relation = {"assessments": [{"evidence_id": "candidate", "actual_relation": "supports",
        "reason": "An author proposes a direct relationship", "conditions": [], "limitations": []}]}
    observed = []
    def gaps(prompt):
        observed.append(json.loads(prompt)["edges"])
        return {"gaps": []}
    client = FixtureJsonClient(atom_evidence_relations=lambda _: relation, p2_gaps=gaps,
        edge_critic=lambda _: {"verdict": "rejected", "scores": {"support": 1, "specificity": 2},
                              "findings": [{"code": "not_supported", "message": "The claim is not justified"}], "reason": "The source supports a different relation"})
    with execution_scope(db, kind="atom-fixture", budget_microusd=0):
        parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
        with job_scope(db, parent):
            result = CrossLinker(db, client).run_target(target, ["candidate"], parent)
            assert db.fetchone("SELECT status FROM p2_cross_edges")["status"] == "pending_review"
            P2GapFinder(db, client).run(["p", "other"], parent)
            Critic(db, client).run_cross_edges(target, result["edge_ids"], parent)
            assert db.fetchone("SELECT status FROM p2_cross_edges")["status"] == "rejected"
            P2GapFinder(db, client).run(["p", "other"], parent)
    assert observed == [[], []]
    assert db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='cross_relation' AND verdict='rejected'")["n"] == 1


def test_scout_target_deduplicates_versions_and_caps_merged_providers(research, tmp_path):
    db, _, _ = research
    target = _target(db, max_candidates=2, max_results_per_query=2)
    works = [WorkItem(source="arxiv", external_id="2501.12345v1", title="Bounded effect in another domain", authors="A", year="2025", url="https://arxiv.org/abs/2501.12345v1", abstract="An observation threshold reverses the bounded effect"),
             WorkItem(source="mirror", external_id="2501.12345v2", title="Bounded effect in another domain", authors="A", year="2025", url="https://arxiv.org/pdf/2501.12345v2", abstract="The same publication version"),
             WorkItem(source="crossref", external_id="10.1000/source", title="A bounded effect", authors="B", year="2024", url="https://doi.org/10.1000/source", abstract="Another threshold measurement"),
             WorkItem(source="crossref", external_id="10.1000/extra", title="Background", authors="C", year="2024", url="https://doi.org/10.1000/extra", abstract="Topic background")]
    class Search:
        source = "fixed-merged"
        calls = 0
        def search(self, query, max_results):
            self.calls += 1
            return works
    client = Search()
    runner = ScoutRunner(tmp_path, client, mode="fake", max_queries=1, max_results=2)
    try:
        with execution_scope(db, kind="atom-fixture", budget_microusd=0):
            parent = start_job(db, kind="atom-fixture", phase="fixture", payload={})
            with job_scope(db, parent):
                result = runner.run("Unrelated topic vocabulary", ["bounded effect observation threshold"], evidence_target=target)
                repeated = runner.run("Unrelated topic vocabulary", ["bounded effect observation threshold"], evidence_target=target)
        assert result["hits"] == 2 and repeated["reused_queries"] == 1 and client.calls == 1
        receipt = result["query_results"][0]
        assert len(receipt["works"]) == 4 and len(receipt["duplicate_works"]) == 1 and len(receipt["deferred_works"]) == 1
        assert receipt["evidence_target"] == target
        assert source_identity(works[0]) == source_identity(works[1])
    finally:
        runner.close()


def test_target_unknown_selection_cannot_be_bypassed_by_new_parent(research, tmp_path, monkeypatch):
    import httpx
    db, _, _ = research
    _source(db, mode="live")
    target = _target(db)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sends = []
    async def send(prepared, configured):
        sends.append(prepared.request_fingerprint)
        raise httpx.ReadTimeout("Fixed source-selection response lost after dispatch")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    runner = AdmissionRunner(tmp_path)
    try:
        with execution_scope(db, kind="atom-fixture", config={"mode": "live"}, budget_microusd=1_000_000):
            for number in range(3):
                parent = start_job(db, kind="atom-fixture", phase="fixture", payload={"n": number})
                with job_scope(db, parent), pytest.raises(FrameworkError) as error:
                    runner.run_sections("other", ["other-2"] if number == 2 else None, mode="live", model_config=profile.model_dump(mode="json"),
                        budget_microusd=1_000_000, evidence_target=target)
                assert error.value.code == "outcome_unknown"
        assert len(sends) == 1
    finally:
        runner.close()
