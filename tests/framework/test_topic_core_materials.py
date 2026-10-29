import hashlib
import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.db import now
from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.policy.atom_evidence import atom_binding, make_target, limits, begin_round, finish_round
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.topic_core_contracts import build_packet
from edara.framework.policy.topic_core_materials import selection_candidates, selection_materials, exploration_materials
from edara.framework.scout.runner import ScoutRunner
from tests.framework.test_atom_round_resume import partial_search
from tests.framework.test_research_versions import research
from tests.framework.test_retained_liabilities import pending_zero_cost_operation


ROUND = "round-material-fixture"
TOPIC = {"topic": "A source-only research topic", "questions": [{"rq_id": "rq-1", "question": "What does the source establish?"}]}


def saved_round(db):
    text = db.fetchone("SELECT text FROM sections WHERE section_id='s'")["text"]
    sha = hashlib.sha256(text.encode()).hexdigest()
    db.execute("UPDATE sections SET text_sha256=?,selected=1,atomized=1 WHERE section_id='s'", (sha,))
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               ("source-atomize", "p", "atomize", "p1a", "done", canonical({"section_id": "s", "text_sha256": sha}), now()))
    db.execute("UPDATE evidence SET job_id='source-atomize' WHERE paper_id='p'")
    db.execute("INSERT OR REPLACE INTO meta VALUES('map_written:p','1')")
    db.execute("CREATE TABLE policy_research_rounds(round_id TEXT PRIMARY KEY,data_json TEXT)")
    contract_id=db.fetchone("SELECT version_id FROM research_heads WHERE artifact_id='@contract'")['version_id']
    value = {"round_id": ROUND, "topic_contract_version":contract_id, "created_at": now(), "materials": {"papers": [
        {"paper_id": "p", "raw_sha256": "raw-hash", "sections": [{"section_id": "s", "text_sha256": sha}]}], "documents": []}}
    db.execute("INSERT INTO policy_research_rounds VALUES(?,?)", (ROUND, canonical(value)))
    db.conn.commit()
    return value


def work(identity):
    return WorkItem(source="openalex", external_id=identity, title=identity, authors="Fixture",
                    year="2026", url="https://example.org/" + identity, abstract="A source observation")


def scout(db, tmp_path, client, query, *, target=None, round_id=None):
    with execution_scope(db, kind="source-fixture", config={"mode": "fake", **({"round_id": round_id} if round_id else {})},
                         budget_microusd=0):
        runner = ScoutRunner(tmp_path, client, mode="fake", max_queries=1, max_results=5)
        try:
            return runner.run(TOPIC["topic"], [query], evidence_target=target)
        finally:
            runner.close()


def selection(db, verdict="accepted"):
    candidates = selection_candidates(db.conn, ROUND)
    packet = build_packet(kind="paper_selection", topic=TOPIC, round_id=ROUND, candidates=candidates)
    raw = {"items": [{"candidate_id": value["candidate_id"],
                      "verdict": verdict if value["candidate_id"].startswith("carried-paper:") else "rejected",
                      "reason": "An explicit fixture disposition", "limitations": []} for value in candidates]}
    return packet, raw


def test_topic_candidates_keep_partial_sources_and_exclude_old_and_targeted_queries(research, tmp_path):
    db, _, _ = research
    scout(db, tmp_path, FakeSearchClient({"old": [work("old-only")]}), "old")
    saved_round(db)
    requests = []
    client, _ = partial_search(requests)
    scout(db, tmp_path, client, "ordinary", round_id=ROUND)
    target = make_target(atom_binding(db.conn, "e1"), "support", "An explicit target scope", limits())
    scout(db, tmp_path, FakeSearchClient({"targeted": [work("atom-only")]}), "targeted", target=target, round_id=ROUND)
    before = db.conn.total_changes
    candidates = selection_candidates(db.conn, ROUND)
    assert len(candidates) == 3
    assert {c.get("external_id") for c in candidates} == {"first", "second", None}
    for candidate in candidates[:2]:
        assert candidate["query_receipts"][0]["partial"] is True
        assert candidate["limitations"]
    assert candidates[-1]["retrieval_scope"] == "explicit_round_source_carryover"
    assert db.conn.total_changes == before


@pytest.mark.parametrize("targeted", [False, True])
def test_source_materials_only_use_accepted_papers_and_retain_extraction_scope(research, targeted):
    db, _, _ = research
    saved_round(db)
    if targeted:
        target = make_target(atom_binding(db.conn, "e1"), "support", "Original targeted extraction", limits())
        db.execute("UPDATE jobs SET payload=? WHERE job_id='source-atomize'",
                   (canonical({"section_id": "s", "evidence_target": target}),))
        db.conn.commit()
    packet, raw = selection(db)
    before = db.conn.total_changes
    result = selection_materials(db.conn, ROUND, packet, raw)
    assert result["paper_ids"] == ["p"] and len(result["atoms"]) == 2
    assert result["sources"][0]["sections"][0]["text"] == "Observed a bounded effect."
    assert result["sources"][0]["read_scope"]["full_document_extraction"] is False
    assert {a["extraction_scope"]["kind"] for a in result["atoms"]} == {
        "atom_targeted" if targeted else "ordinary_source_section"}
    assert not result["pending_refs"] and db.conn.total_changes == before
    packet, raw = selection(db, verdict="supporting")
    supported = selection_materials(db.conn, ROUND, packet, raw)
    assert not supported["atoms"] and not supported["paper_ids"]
    assert supported["supporting_refs"] == ["carried-paper:p"]


@pytest.mark.parametrize("damage", ["section", "paper", "extraction_job"])
def test_source_material_binding_cannot_silently_accept_changed_content(research, damage):
    db, _, _ = research
    saved_round(db)
    packet, raw = selection(db)
    if damage == "section":
        db.execute("UPDATE sections SET text='Changed after source Review' WHERE section_id='s'")
    elif damage == "paper":
        db.execute("UPDATE papers SET raw_sha256='changed' WHERE paper_id='p'")
    else:
        db.execute("UPDATE evidence SET job_id='missing-extraction' WHERE paper_id='p'")
    db.conn.commit()
    if damage == "extraction_job":
        result = selection_materials(db.conn, ROUND, packet, raw)
        assert not result["atoms"] and result["pending_refs"]
    else:
        with pytest.raises(FrameworkError):
            selection_materials(db.conn, ROUND, packet, raw)


def test_material_projection_is_query_only_and_never_reads_scientific_artifacts(research):
    db, _, _ = research
    saved_round(db)
    packet, raw = selection(db)
    def guard(action, first, second, database, origin):
        if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ and first in {"research_versions", "research_review_bundles", "research_review_attempts"}:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    db.conn.execute("PRAGMA query_only=ON")
    db.conn.set_authorizer(guard)
    try:
        assert len(selection_materials(db.conn, ROUND, packet, raw)["atoms"]) == 2
        empty = exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e1"))
        assert not empty["needs"] and not empty["facts"]
    finally:
        db.conn.set_authorizer(None)
        db.conn.execute("PRAGMA query_only=OFF")


def test_exploration_retains_original_counts_and_rejects_another_atom(research, tmp_path):
    db, _, _ = research
    saved_round(db)
    target = make_target(atom_binding(db.conn, "e1"), "support", "Original bounded scope", limits())
    with execution_scope(db, kind="atom-fixture", config={"mode": "fake", "round_id": ROUND}, budget_microusd=0):
        parent = start_job(db, kind="atom-round", phase="policy_actions", payload={"target": target})
        with job_scope(db, parent):
            begin_round(db.conn, target, parent, ["no-hits"])
            runner = ScoutRunner(tmp_path, FakeSearchClient({"no-hits": []}), mode="fake", max_queries=1)
            try:
                runner.run(TOPIC["topic"], ["no-hits"], evidence_target=target)
            finally:
                runner.close()
            result = finish_round(db.conn, target, parent, {"protocol": "atom-evidence/v1",
                "evidence_target": target, "cards": [], "search_outcome": "no_hits", "acquisition_failures": []})
            finish_job(db, parent, result=result)
    before = db.conn.total_changes
    proof = exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e1"))
    assert proof["needs"][0]["rounds"] == 1 and proof["needs"][0]["queries"] == 1
    assert len(proof["queries"]) == 1 and not proof["technical_failures"]
    assert proof == exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e1"))
    assert not exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e2"))["needs"]
    bad = {**atom_binding(db.conn, "e1"), "atom_sha256": "changed"}
    with pytest.raises(FrameworkError):
        exploration_materials(db.conn, ROUND, bad)
    assert db.conn.total_changes == before


@pytest.mark.parametrize("kind", ["transport", "billing"])
def test_zero_amount_unknown_remains_unknown_in_exact_need(research, kind):
    db, _, _ = research
    saved_round(db)
    target = make_target(atom_binding(db.conn, "e1"), "support", "Original bounded scope", limits())
    from edara.framework.execution.operations import OperationService
    OperationService(db.conn).initialize()
    with execution_scope(db, kind="atom-fixture", config={"mode": "fake", "round_id": ROUND}, budget_microusd=1_000_000):
        parent = start_job(db, kind="atom-round", phase="policy_actions", payload={})
        with job_scope(db, parent):
            begin_round(db.conn, target, parent, ["pending"])
            pending_zero_cost_operation(db, kind=kind)
    result = exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e1"))
    assert result["unknown"] is True
    assert result["needs"][0]["costs"]["hold_microusd"] == 0


def test_carried_cross_paper_facts_require_both_source_endpoints_and_keep_original_provenance(research, tmp_path, monkeypatch):
    from tests.framework.test_atom_evidence_loop import test_atom_policy_round_fixed_http_replays_and_preserves_counterevidence
    db, _, _ = research
    # Fix the synthetic initial section hash before any target or Critic binding.
    text = db.fetchone("SELECT text FROM sections WHERE section_id='s'")["text"]
    db.execute("UPDATE sections SET text_sha256=? WHERE section_id='s'", (hashlib.sha256(text.encode()).hexdigest(),))
    db.conn.commit()
    import io
    import urllib.parse
    from edara.framework.scout.sources import CrossrefClient
    def search_client(mapping):
        requests = []
        def respond(request, timeout):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["query"][0]
            requests.append(query)
            works = mapping[query]
            body = {"status": "ok", "message": {"items": [
                {"DOI": work.external_id, "title": [work.title], "URL": work.url,
                 "abstract": work.abstract, "issued": {"date-parts": [[2026]]}}
                for work in works]}}
            response = io.BytesIO(json.dumps(body).encode())
            response.status, response.headers = 200, {}
            response.geturl = lambda: request.full_url
            return response
        client = CrossrefClient(opener=respond)
        client.queries = requests
        return client
    monkeypatch.setattr("tests.framework.test_atom_evidence_loop.FakeSearchClient", search_client)
    test_atom_policy_round_fixed_http_replays_and_preserves_counterevidence(research, tmp_path, monkeypatch)
    current = saved_round(db)
    target = atom_binding(db.conn, "e1")
    with pytest.raises(FrameworkError, match="outside explicit round carryover"):
        exploration_materials(db.conn, ROUND, target)
    current["materials"]["papers"].append({"paper_id": "other", "raw_sha256": "raw-other", "sections": []})
    db.execute("UPDATE policy_research_rounds SET data_json=? WHERE round_id=?", (canonical(current), ROUND))
    db.conn.commit()
    before = db.conn.total_changes
    proof = exploration_materials(db.conn, ROUND, target)
    assert len(proof["facts"]) == 1 and len(proof["reviews"]) == 1
    assert proof["facts"][0]["actual_relation"] == "contradicts"
    receipt = proof["reuse_manifest"]["needs"][0]
    assert receipt["cumulative_rounds"] == 1 and receipt["cumulative_queries"] == 1
    assert receipt["costs"] == proof["needs"][0]["costs"]
    assert receipt["rounds"][0]["source_round_id"] is None
    assert receipt["rounds"][0]["original_target_sha256"] == receipt["original_target_sha256"]
    assert receipt["rounds"][0]["result_sha256"] and receipt["rounds"][0]["execution_id"]
    assert db.conn.total_changes == before


def test_explicit_round_material_read_does_not_inherit_latest_round_carry(research):
    db, _, _ = research
    current = saved_round(db)
    another = {**current, "round_id": "round-without-source", "materials": {"papers": [], "documents": []}}
    db.execute("INSERT INTO policy_research_rounds VALUES(?,?)", (another["round_id"], canonical(another)))
    db.conn.commit()
    assert exploration_materials(db.conn, ROUND, atom_binding(db.conn, "e1"))["round_id"] == ROUND
    with pytest.raises(FrameworkError, match="outside explicit round carryover"):
        exploration_materials(db.conn, another["round_id"], atom_binding(db.conn, "e1"))



def test_selected_source_identity_uses_the_frozen_review_packet_projection(research, tmp_path):
    from copy import deepcopy
    db, _, _ = research
    record = saved_round(db)
    record.update(processing_policy='fresh-derived/v1', materials={'papers':[], 'documents':[]})
    db.execute('UPDATE policy_research_rounds SET data_json=? WHERE round_id=?',(canonical(record),ROUND))
    db.conn.commit()
    scout(db,tmp_path,FakeSearchClient({'fresh':[work('fresh-source')]}),'fresh',round_id=ROUND)
    candidates = selection_candidates(db.conn,ROUND)
    assert len(candidates)==1
    source_identity = json.loads(candidates[0]['source_identity'])
    assert source_identity['processing_scope']==ROUND
    packet = build_packet(kind='paper_selection',topic=TOPIC,round_id=ROUND,candidates=candidates)
    assert packet['review_packet']['artifact']['candidates'][0]['source_identity']==source_identity
    output = {'items':[{'candidate_id':candidates[0]['candidate_id'],'verdict':'accepted',
                        'reason':'Relevant original metadata','limitations':[]}]}
    before = db.conn.total_changes
    result = selection_materials(db.conn,ROUND,packet,output)
    assert result['pending_refs']==[{'candidate_id':candidates[0]['candidate_id'],'reason':'source_admission_required'}]
    assert db.conn.total_changes==before
    changed = deepcopy(candidates)
    changed[0]['source_identity']=canonical({**source_identity,'source_key':'different-source'})
    counterfeit = build_packet(kind='paper_selection',topic=TOPIC,round_id=ROUND,candidates=changed)
    with pytest.raises(FrameworkError,match='Frozen candidate metadata'):
        selection_materials(db.conn,ROUND,counterfeit,output)
    assert db.conn.total_changes==before
