from __future__ import annotations

import hashlib
import json
import threading

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.context import require_job
from edara.framework.execution.parallel import ParallelTask, run_bounded
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.p1b.agents import Critic
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p1b.models import WorkItem
from edara.framework.p2.agents import CrossLinker, P2GapFinder
from edara.framework.policy.atom_evidence import atom_binding, limits, make_target
from edara.framework.policy import research_rounds, research_scope, topic_core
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


def test_focused_core_evidence_budget_and_evaluation_first(research, monkeypatch):
    db, _, _ = research
    research_rounds._initialize(db.conn)
    round_id = 'round-focused'
    stored = {'round_id': round_id, 'request': {'research_scope': research_scope.focused()}}
    db.execute("INSERT INTO policy_research_rounds VALUES(?,?,?,?,?)",
        (round_id, 'focused-scope', 'scope', json.dumps(stored), now()))
    from edara.framework.policy.atom_evidence import initialize as initialize_atoms
    initialize_atoms(db.conn)
    topic_core.initialize(db.conn)
    monkeypatch.setattr(research_rounds, 'allows_evidence', lambda *args, **kwargs: True)
    target = {'atom_id':'e1', 'limits':limits(), 'need_id':'need-focused'}
    db.execute("INSERT INTO policy_evidence_needs VALUES(?,?,?)", ('need-focused', json.dumps(target), now()))
    db.execute("INSERT INTO policy_evidence_rounds VALUES(?,?,?,?,?,?,?,?)",
        ('round-focused', 'need-focused', 1, json.dumps({'target':target,'queries':['q']*4}), 4, 'done', '{}', now()))
    db.conn.commit()
    assert research_scope.search_allowed(db.conn, 'e1') is False
    assert research_scope.evaluation_allowed(db.conn, 'e1') is True
    db.execute("INSERT INTO policy_topic_core_records VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ('assessment-focused', round_id, 'core_exploration', 'e1', 'packet',
         '{}', json.dumps({'verdict':'needs_more'}), 'job', 'call', 'needs_more', now()))
    db.conn.commit()
    assert research_scope.search_allowed(db.conn, 'e1') is True
    with pytest.raises(FrameworkError) as rejected:
        research_scope.query_gate(db.conn, 'e1', ['q'] * 5)
    assert rejected.value.diagnostics['failures'][0]['expected'] == {'min_queries': 1, 'max_queries': 4}
    db.execute("UPDATE policy_evidence_rounds SET query_count=8 WHERE job_id='round-focused'")
    db.conn.commit()
    assert research_scope.search_allowed(db.conn, 'e1') is False


@pytest.mark.parametrize('wrapped', [False, True], ids=['plain', 'open-fence-with-extra-field'])
def test_target_selection_extraction_relation_and_review_use_frozen_http_inputs(research, tmp_path, monkeypatch, wrapped):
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
            if wrapped:
                return _raw(prepared, content='```json\n'+json.dumps({**value,'section_title':packet['section_title']}), model=configured.model)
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
        if wrapped:
            from edara.framework.execution.output import processed_receipt
            operation = db.fetchone("SELECT call_id FROM calls WHERE kind='atomize'")['call_id']
            proof = processed_receipt(db.conn, operation)
            assert proof['metadata']['section_title'] == 'Threshold measurement'
            assert proof['changes'][0]['kind'] == 'json_open_fenced_object'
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


def test_atom_evidence_batch_runs_concurrently_and_caps_workers(research):
    db, _, _ = research
    threads, barrier = [], threading.Barrier(3)
    with execution_scope(db, kind="parallel-batch", budget_microusd=0):
        parent = start_job(db, kind="parallel-batch", phase="fixture", payload={})
        with job_scope(db, parent):
            def work(worker):
                require_job(worker.conn, parent)
                threads.append(threading.get_ident())
                barrier.wait(timeout=5)
                return threading.get_ident()
            bundle = run_bounded(db.conn, [
                ParallelTask(f"target-{index}", lambda worker: work(worker)) for index in range(3)
            ], max_workers=3)
    assert bundle["max_workers"] == 3
    assert len(set(threads)) == 3
    assert [item["status"] for item in bundle["results"].values()] == ["done", "done", "done"]


def test_atom_evidence_batch_partial_failure_preserves_other_results(research):
    db, _, _ = research
    with execution_scope(db, kind="parallel-batch", budget_microusd=0):
        parent = start_job(db, kind="parallel-batch", phase="fixture", payload={})
        with job_scope(db, parent):
            def work(worker, *, fail):
                require_job(worker.conn, parent)
                if fail:
                    raise FrameworkError("fixture_failure", "one isolated worker failed")
                return {"scientific": "preserved"}
            bundle = run_bounded(db.conn, [
                ParallelTask("failed", lambda worker: work(worker, fail=True)),
                ParallelTask("kept", lambda worker: work(worker, fail=False)),
            ], max_workers=1)
    assert bundle["max_workers"] == 1
    assert bundle["results"]["failed"]["code"] == "fixture_failure"
    assert bundle["results"]["kept"] == {"status": "done", "result": {"scientific": "preserved"}}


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


@pytest.mark.parametrize('different_target', [False, True])
def test_target_unknown_selection_cannot_be_bypassed_by_new_parent(research, tmp_path, monkeypatch, different_target):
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
                current_target = (make_target(atom_binding(db.conn, 'e2'), 'support', 'Test another proposition', limits())
                                  if number and different_target else target)
                parent = start_job(db, kind="atom-fixture", phase="fixture", payload={"n": number})
                with job_scope(db, parent), pytest.raises(FrameworkError) as error:
                    runner.run_sections("other", ["other-2"] if number == 2 else None, mode="live", model_config=profile.model_dump(mode="json"),
                        budget_microusd=1_000_000, evidence_target=current_target)
                assert error.value.code == "outcome_unknown"
        assert len(sends) == 1
    finally:
        runner.close()


def test_parallel_connection_failure_is_isolated_with_safe_diagnostics(research, monkeypatch):
    from edara.framework.execution import parallel
    from edara.framework.p1a.db import Database
    import sqlite3
    db, _, _ = research
    def fail_open(path, **kwargs):
        if threading.current_thread().name.endswith('_0'):
            error = sqlite3.OperationalError('database is locked')
            error.sqlite_errorcode, error.sqlite_errorname = sqlite3.SQLITE_BUSY, 'SQLITE_BUSY'
            raise error
        return Database(path, **kwargs)
    with execution_scope(db, kind='connection-failure', budget_microusd=0):
        monkeypatch.setattr(parallel, 'Database', fail_open)
        outcome = run_bounded(db.conn, [ParallelTask('before-child', lambda db: None)], max_workers=1)['results']['before-child']
    assert outcome['status'] == 'failed' and outcome['code'] == 'parallel_worker_failed'
    worker = outcome['diagnostics']['worker']
    assert worker['task_key'] == 'before-child' and worker['sqlite_errorname'] == 'SQLITE_BUSY'
    assert worker['sqlite_errorcode'] == sqlite3.SQLITE_BUSY
    assert worker['frames'][-1]['function'] == 'fail_open'
    assert all(set(f) == {'file','line','function'} for f in worker['frames'])


def test_unstarted_batch_member_reuses_siblings_but_rejects_changed_inputs(research):
    from copy import deepcopy
    from edara.framework.policy import atom_evidence as atom
    from edara.framework.policy.entrypoints import finish_job
    db, _, contract = research
    targets = [make_target(atom_binding(db.conn, k), 'support', 'Measure the bounded mechanism', limits()) for k in ('e1','e2')]
    members = [{'evidence_target': t, 'queries': ['frozen query'], 'max_results': 2} for t in targets]
    decision = {'action':'seek_evidence', 'parameters':{'members':members}, 'evidence_refs':[]}
    before = {'research':{'snapshot_token':'original', 'topic_contract':contract},
              'evidence_bindings':{t['atom_id']: t['atom_sha256'] for t in targets}, 'atom_evidence_needs':[]}
    with execution_scope(db, kind='partial-batch', budget_microusd=100):
        parent = start_job(db, kind='parent', phase='fixture', payload={'decision':decision})
        with job_scope(db, parent):
            sibling = start_job(db, kind='member', phase='fixture', payload=members[0])
            atom.begin_round(db.conn, targets[0], sibling, members[0]['queries'])
            result = atom.finish_round(db.conn, targets[0], sibling, {'status':'done','cards':[]})
            finish_job(db, sibling, result=result)
        after = {**before, 'evidence_bindings':{**before['evidence_bindings'],'new-sibling-evidence':'new-content'},
                 'atom_evidence_needs':atom.observation(db.conn)}
        assert atom.continuation(db.conn, parent, decision, before, after)
        for field, value in [('active_candidate_artifact_ids',['changed']), ('evidence_assessments',[{'changed':True}])]:
            assert not atom.continuation(db.conn, parent, decision, before, {**after,field:value})
        altered = deepcopy(decision);altered['parameters']['members'][1]['queries'] = ['replacement request']
        assert not atom.continuation(db.conn, parent, altered, before, after)
        changed = deepcopy(after);changed['evidence_bindings']['e2'] = 'different-source-content'
        assert not atom.continuation(db.conn, parent, decision, before, changed)
        # Another action consuming the unstarted target's allowance requires replanning.
        other = start_job(db, kind='other', phase='fixture', payload=members[1])
        atom.begin_round(db.conn, targets[1], other, members[1]['queries'])
        changed = {**after,'atom_evidence_needs':atom.observation(db.conn)}
        assert not atom.continuation(db.conn, parent, decision, before, changed)


def test_source_reentry_never_bypasses_a_new_independent_review(research):
    from copy import deepcopy
    from edara.framework.policy import atom_evidence as atom
    from edara.framework.research.models import ReviewRequest
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_research_versions import idea_request, approve
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    original = approve(db, service, version, overrides={'grounding':'insufficient'})
    target = _target(db)
    decision = {'action':'seek_evidence','parameters':{'evidence_target':target,'queries':['frozen query']}}
    before = {'research':service.snapshot(),'evidence_bindings':{'e1':target['atom_sha256']},'atom_evidence_needs':[]}
    with execution_scope(db,kind='source-continuation',budget_microusd=100):
        parent = start_job(db,kind='source-parent',phase='fixture',payload={'decision':decision})
        # A material refresh may invalidate the derived qualification without
        # erasing the independent negative decision in its original bundle.
        after = deepcopy(before)
        after['research']['snapshot_token'] = 'refreshed-source-packet'
        after['research']['artifacts'][0]['eligibility'] = {'review_bundle_id':None,'blocking_reasons':[{'code':'reviews_missing'}]}
        assert atom.continuation(db.conn,parent,decision,before,after)
        assert service.eligibility(version['version_id'])==original
        reviewers = [r.descriptor() for r in fake_reviewers(db)]
        for r in reviewers:
            r['reviewer_id'] += '-new'
        policy = service.review_policy(version['version_id'],reviewers=reviewers)
        service.prepare_review(ReviewRequest(version_id=version['version_id'],expected_head=version['version_id'],
            expected_topic_contract_version=contract['version_id'],idempotency_key='new-independent-binding',mode='fake',
            execution_context={'source':'test','actor':'fixture'}),policy)
        assert not atom.continuation(db.conn,parent,decision,before,after)


@pytest.mark.parametrize('completed', [False, True])
def test_unreviewed_source_progress_resumes_without_ignoring_scientific_changes(research, completed):
    from copy import deepcopy
    from edara.framework.policy import atom_evidence as atom
    from edara.framework.research.models import ReviewRequest
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_research_versions import idea_request
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    target = _target(db)
    decision = {'action':'seek_evidence','parameters':{'evidence_target':target,'queries':['frozen query']}}
    before = {'research':service.snapshot(),'evidence_bindings':{'e1':target['atom_sha256']},'atom_evidence_needs':[]}
    prior = before['research']['artifacts'][0]['eligibility']
    prior.update(qualification='undetermined', review_bundle_id=None, review_completed=False,
        search_obligations={'completed':0,'pending':2,'required':2},
        blocking_reasons=[{'code':'search_obligations_pending'}])
    after = deepcopy(before)
    after['research']['snapshot_token'] = 'own-search-progress'
    current = after['research']['artifacts'][0]['eligibility']
    if completed:
        current.pop('search_obligations')
        current['blocking_reasons'] = [{'code':'reviews_missing'}]
    else:
        current['search_obligations'] = {'completed':1,'pending':1,'required':2}
    with execution_scope(db,kind='source-continuation',budget_microusd=100):
        parent = start_job(db,kind='source-parent',phase='fixture',payload={'decision':decision})
        with job_scope(db,parent):
            member = start_job(db,kind='member',phase='fixture',payload=decision['parameters'])
            atom.begin_round(db.conn,target,member,decision['parameters']['queries'])
        assert atom.continuation(db.conn,parent,decision,before,after)
        for key, value in [('qualification','qualified'), ('review_completed',True),
                           ('open_requirements',[{'id':'new-required-observation'}])]:
            altered = deepcopy(after)
            altered['research']['artifacts'][0]['eligibility'][key] = value
            assert not atom.continuation(db.conn,parent,decision,before,altered)
        policy = service.review_policy(version['version_id'],reviewers=[r.descriptor() for r in fake_reviewers(db)])
        service.prepare_review(ReviewRequest(version_id=version['version_id'],expected_head=version['version_id'],
            expected_topic_contract_version=contract['version_id'],idempotency_key='new-review-during-source',mode='fake',
            execution_context={'source':'test','actor':'fixture'}),policy)
        assert not atom.continuation(db.conn,parent,decision,before,after)
