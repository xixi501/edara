"""Routing, no-change facts and feedback exercise real SQLite/R1 records."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.author_review import (ROUTING, active, pending, verified_route,
    author_work_fingerprint, reject_repeated_author)
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_research_versions import research, idea_request, approve, promotion
from tests.framework.test_policy_science import _science, _decision, _job
from tests.framework.test_research_rounds import research as round_research


def enable(service):
    preview = service.review_policy_preview(author_review_routing=ROUTING)
    return service.apply_review_policy(preview, idempotency_key="route-light", execution_context=ExecutionContext(source="test", actor="user"))


def saved_author(db, version, identity="authored", *, run="test-run", result=None):
    ensure_schema(db)
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,result_json,created_at) "
               "VALUES(?,?,1,?,'snapshot','author_artifact','{}','done',?,'now')",
               (identity, run, identity, json.dumps(result or {"version_id": version["version_id"]})))
    db.conn.commit()


def test_target_diff_uses_method_not_idea_and_history_projection_does_not_write(research):
    db, svc, contract, science, mandate = _science(research)
    idea = svc.create_version(idea_request(contract))
    approve(db, svc, idea)
    svc.promote(promotion(svc, idea))
    method = svc.create_version(VersionRequest(artifact_id="method", kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method", reason="Define comparison", execution_context=ExecutionContext(source="test", actor="author"),
        payload={"title":"Method", "steps":["Compare paired units"], "validation":["Check contrast"], "required_evidence":["e1"]}))
    approve(db, svc, method)
    science.sync_families()
    decision = {**_decision(mandate, method, science), "artifact_kind":"method", "parent_versions":[idea["version_id"]]}
    science.admit(decision, _job(db, "unchanged"))
    result = science.record_outcome("unchanged", decision, {"status":"done", "version_id":method["version_id"]})
    assert result["material_changes"]["changed_paths"] == []
    assert result["material_changes"]["change_kind"] == "unchanged"
    assert result["material_changes"]["baseline_version"] == method["version_id"]
    assert result["research_progress"] == "none"
    assert not result["independently_checked"]
    original = db.fetchone("SELECT data_json FROM policy_science_outcomes")["data_json"]
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    projected = science.progress()["outcomes"][0]
    assert projected["material_changes"]["changed_paths"] == []
    assert db.conn.total_changes == before
    assert db.fetchone("SELECT data_json FROM policy_science_outcomes")["data_json"] == original


def test_old_findings_are_pending_for_new_head_and_advisory_stays_open(research):
    db, svc, contract, science, _ = _science(research)
    enable(svc)
    first = svc.create_version(idea_request(contract))
    # Existing helper supplies three slots; R1 freezes the required first slot.
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research.reviews import run_bundle
    def review(version, overrides, key):
        suite = fake_reviewers(db, overrides=overrides)[:1]
        bundle = svc.prepare_review({"version_id":version["version_id"], "expected_head":version["version_id"],
            "expected_topic_contract_version":contract["version_id"], "idempotency_key":key,"mode":"fake",
            "execution_context":{"source":"test","actor":"reviewer"}},
            svc.review_policy(version["version_id"],reviewers=[r.descriptor() for r in suite]))
        run_bundle(db,bundle["bundle_id"],suite)
    review(first,{"alignment":"partial","falsifiability":"partial"},"first-review")
    science.sync_families()
    original = [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_attempts")]
    revised = svc.create_version(idea_request(contract,head=first["version_id"],key="revised",
        payload={**first["payload"],"prediction":"Specify a different predicted contrast"}))
    science.sync_families()
    findings = [p for p in science.observation()["problems"] if p.get("feedback")]
    assert {p["applicability"] for p in findings} == {"awaiting_review"}
    assert all(not p["blocking_current"] and p["feedback"][0]["source_version"]==first["version_id"] for p in findings)
    assert all(p["feedback"][0]["votes"][0]["reason"] for p in findings)
    assert original == [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_attempts")]
    review(revised,{"falsifiability":"partial"},"revised-review")
    science.sync_families()
    findings={p["criterion"]:p for p in science.observation()["problems"] if p.get("feedback")}
    assert findings["alignment"]["status"] == "resolved"
    assert findings["falsifiability"]["applicability"] == "advisory"
    assert findings["falsifiability"]["status"] == "unresolved"


def test_preview_is_readonly_pending_requires_author_receipt_and_human_save_is_excluded(research):
    db, svc, contract, science, _ = _science(research)
    version=svc.create_version(idea_request(contract))
    science.sync_families()
    assert pending(db.conn,svc)==[]
    saved_author(db,version)
    before=db.conn.total_changes
    preview=svc.review_policy_preview(author_review_routing=ROUTING)
    assert db.conn.total_changes==before and preview["model_calls_required"]==0
    assert not active(db.conn)
    enable(svc)
    assert active(db.conn)
    assert pending(db.conn,svc,run_id="test-run")[0]["version_id"]==version["version_id"]
    human=svc.create_version(idea_request(contract,head=version["version_id"],key="human",
        payload={**version["payload"],"prediction":"A manually changed prediction"}).model_copy(
            update={"execution_context":ExecutionContext(source="human",actor="user")}))
    assert pending(db.conn,svc)==[]
    saved_author(db,human,"no-op-on-human")
    assert pending(db.conn,svc)==[]


def test_repeat_fingerprint_uses_actual_material_not_labels_and_respects_new_change(research):
    db,svc,contract,science,_=_science(research)
    packet={"target":{"steps":["Compare A with B"]},"upstream":[],"evidence":[svc._evidence("e1")],
            "topic":{"version_id":contract["version_id"]},"task":{"proposed_change":"Change comparison", "strategy":{"name":"one"}}}
    key=author_work_fingerprint(packet)
    same=deepcopy(packet);same["task"]["strategy"]["name"]="renamed"
    assert author_work_fingerprint(same)==key
    saved_author(db,{"version_id":"unused"},result={"author_work_fingerprint":key,"author_result":"unchanged"})
    with pytest.raises(FrameworkError,match="exact author task"):
        reject_repeated_author(db.conn,same,"new-job")
    same["task"]["proposed_change"]="Use a different comparison"
    assert reject_repeated_author(db.conn,same,"new-job")!=key
    same=deepcopy(packet);same["evidence"][0]["quote"]="Different actual material"
    assert reject_repeated_author(db.conn,same,"new-job")!=key


def test_program_review_has_separate_receipt_revalidates_and_cannot_be_forged(research):
    from edara.framework.policy.author_review import choose
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.validator import require_valid
    db,svc,contract,science,_=_science(research)
    enable(svc)
    version=svc.create_version(idea_request(contract))
    science.sync_families()
    saved_author(db,version)
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,created_at) "
               "VALUES('route','test-run',2,'route','snapshot','decide','{}','deciding','now')")
    db.conn.commit()
    step=dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id='route'"))
    view=snapshot(db.conn,budget_microusd=1000000)
    loop=SimpleNamespace(db=db,config={},run_id="test-run",_budget=lambda:{"available_microusd":1000000})
    decision=choose(loop,step,view)
    saved=dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id='route'"))
    assert saved["decision_job_id"] is None and saved["audit_job_id"] is None
    assert saved["offer_json"] is None and saved["selection_json"] is None
    assert verified_route(db.conn,saved,decision.model_dump(mode="json"))
    with pytest.raises(FrameworkError,match="frozen receipt"):
        verified_route(db.conn,saved,{**decision.model_dump(mode="json"),"target_version":"forged"})
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==0
    edited=svc.create_version(idea_request(contract,head=version["version_id"],key="edited",
        payload={**version["payload"],"prediction":"Human changed the actual design"}))
    with pytest.raises(FrameworkError):
        require_valid(decision,snapshot(db.conn,budget_microusd=1000000),allow_new_version=True,remaining_microusd=1000000)
    assert edited["version_id"]!=version["version_id"]


def test_zero_budget_keeps_draft_pending_without_a_model_decision(research):
    from edara.framework.policy.author_review import choose
    from edara.framework.policy.research_observation import snapshot
    db,svc,contract,science,_=_science(research)
    enable(svc)
    version=svc.create_version(idea_request(contract))
    science.sync_families()
    saved_author(db,version)
    loop=SimpleNamespace(db=db,config={},run_id="test-run")
    with pytest.raises(FrameworkError,match="budget_unavailable"):
        choose(loop,{"step_id":"not-saved"},snapshot(db.conn,budget_microusd=0))
    assert len(pending(db.conn,svc))==1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==0


@pytest.mark.parametrize('routing', ['author-review/v1', 'review-designer/v1', 'review-preparation/v1'])
@pytest.mark.parametrize('request_stamped', [False, True])
def test_program_route_checks_round_stamp_separately_from_original_request(round_research, routing, request_stamped):
    from edara.framework.policy.author_review import _route_request_matches
    from edara.framework.policy import research_rounds
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.store import digest
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_research_rounds import make_round_request, start_round, policy_config
    db, service, contract = round_research
    started = start_round(db, research_rounds.preview(db.conn, make_round_request(db, service, contract)))
    config = policy_config(started); round_id = started['round_id']
    loop = PolicyLoop(db.path.parent, object(), Dispatcher(db.path.parent, mode='fake'), mode='fake',
                     budget_microusd=1000000, config=config)
    try:
        with execution_scope(loop.db, kind='fixture', config=config, budget_microusd=1000000) as execution:
            loop.execution_id = execution['execution_id']; loop._record_run()
            original = {'routing_policy': routing, 'origin': 'program', 'decision': {'action': 'frozen'},
                        **({'round_id': round_id} if request_stamped else {})}
            # Exercise the actual writer's stamp, preserving its request hash.
            receipt = PolicyScienceService(loop.db.conn)._receipt('route-proof', original, original)
            saved = dict(loop.db.fetchone("SELECT * FROM policy_science_commands WHERE idempotency_key='route-proof'"))
            step = {'policy_run_id': loop.run_id}
            assert saved['request_hash'] == digest(original)
            assert _route_request_matches(loop.db.conn, step, saved, receipt)
            assert not _route_request_matches(loop.db.conn, step, saved, {**receipt, 'round_id': 'another-round'})
            assert not _route_request_matches(loop.db.conn, step, saved, {**receipt, 'decision': {'action': 'changed'}})
            assert not _route_request_matches(loop.db.conn, step, saved, {k:v for k,v in receipt.items() if k!='round_id'})
    finally:
        loop.db.close()


@pytest.mark.parametrize("captured", [False, True])
def test_unsent_old_author_decision_is_superseded_but_existing_raw_is_not(research, captured):
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.author_review import supersede_unstarted
    from edara.framework.research.fake import FakeStageClient
    db,svc,contract,science,_=_science(research)
    enable(svc)
    version=svc.create_version(idea_request(contract))
    science.sync_families()
    loop=PolicyLoop(db.path.parent,object(),Dispatcher(db.path.parent,mode="fake"),mode="fake",budget_microusd=1000000)
    try:
        with execution_scope(loop.db,kind="policy",config=loop.config,budget_microusd=1000000) as execution:
            loop.execution_id=execution["execution_id"]
            loop._record_run()
            saved_author(loop.db,version,run=loop.run_id)
            step=loop._step(2)
            decision={"action":"author_artifact","target_version":version["version_id"],"reason":"Retain the original requested change"}
            job=start_job(loop.db,kind="policy_author_artifact",phase="policy_dispatch",payload={"decision":decision})
            loop._update_step(step["step_id"],decision_json=json.dumps(decision),action="author_artifact",action_job_id=job,status="running")
            step=dict(loop.db.fetchone("SELECT * FROM policy_steps WHERE step_id=?",(step["step_id"],)))
            if captured:
                class Captured(FakeStageClient):
                    def response(self, packet):
                        return {"note":"Original response remains available"}
                with job_scope(loop.db,job):
                    Captured(loop.db).complete_json("Fixture", "{}",job_id=job,kind="fixture_author")
            original_calls=[dict(r) for r in loop.db.fetchall("SELECT * FROM calls")]
            assert supersede_unstarted(loop,step) is (not captured)
            after=dict(loop.db.fetchone("SELECT * FROM policy_steps WHERE step_id=?",(step["step_id"],)))
            assert after["decision_json"]==step["decision_json"]
            assert [dict(r) for r in loop.db.fetchall("SELECT * FROM calls")]==original_calls
            assert after["status"] == ("running" if captured else "stale")
            if not captured:
                assert "scheduling policy changed" in loop.db.fetchone("SELECT error FROM jobs WHERE job_id=?",(job,))["error"]
                assert json.loads(after["result_json"])["original_decision_preserved"]
    finally:
        loop.db.close()


@pytest.mark.parametrize('failure',['unavailable','invalid_output'])
def test_failed_original_review_does_not_spin_program_scheduling(research,failure):
    from edara.framework.policy.author_review import choose
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research.reviews import run_bundle
    db,svc,contract,science,_=_science(research)
    enable(svc)
    version=svc.create_version(idea_request(contract));science.sync_families();saved_author(db,version)
    suite=fake_reviewers(db)[:1]
    if failure=='invalid_output':
        suite[0].client.response=lambda _:{}
    else:
        def unavailable(*a,**kw):raise FrameworkError('fixture_unavailable','The original Reviewer could not return a result')
        suite[0].client.complete_json=unavailable
    bundle=svc.prepare_review({'version_id':version['version_id'],'expected_head':version['version_id'],
        'expected_topic_contract_version':contract['version_id'],'idempotency_key':'failed-original-review','mode':'fake',
        'execution_context':{'source':'test','actor':'reviewer'}},svc.review_policy(version['version_id'],reviewers=[r.descriptor() for r in suite]))
    run_bundle(db,bundle['bundle_id'],suite)
    before=[tuple(r) for r in db.conn.execute('SELECT * FROM research_review_attempts')]
    calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    loop=SimpleNamespace(db=db,config={},run_id='test-run',_budget=lambda:{'available_microusd':1000000})
    for _ in range(2):
        with pytest.raises(FrameworkError,match='bounded technical recovery') as blocked:
            choose(loop,{'step_id':'not-created'},snapshot(db.conn,budget_microusd=1000000))
        assert blocked.value.code=='author_review_waiting'
    assert before==[tuple(r) for r in db.conn.execute('SELECT * FROM research_review_attempts')]
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls


def test_isolated_review_without_recovery_route_stops_instead_of_wandering(research, monkeypatch):
    from edara.framework.policy import author_review
    from edara.framework.policy.research_observation import snapshot

    db, svc, contract, science, _ = _science(research)
    enable(svc)
    version = svc.create_version(idea_request(contract))
    science.sync_families()
    saved_author(db, version)
    loop = SimpleNamespace(db=db, config={}, run_id='test-run', _budget=lambda: {'available_microusd': 1000000})
    obs = snapshot(db.conn, budget_microusd=1000000)

    def _offer(action, *, enabled, target_version=None, blocking=(), params=None):
        return SimpleNamespace(
            offer_id=f'o-{action}-{enabled}', action=action, enabled=enabled,
            blocking_reasons=tuple(blocking), target_version=target_version,
            parameters=params or {}, budget_microusd=1000, summary='test',
        )

    # Without an enabled revision or atom_evidence offer, an isolated review must fail-stop cleanly.
    monkeypatch.setattr(
        'edara.framework.policy.offers.offers_from_view',
        lambda _v: [
            _offer('review_version', enabled=False, target_version=version['version_id'], blocking=('task_isolated_after_recovery',)),
            _offer('inspect', enabled=True),
            _offer('admit_evidence', enabled=True),
        ],
    )
    with pytest.raises(FrameworkError, match='task_isolated_after_recovery') as blocked:
        author_review.choose(loop, {'step_id': 'step-isolated'}, obs)
    assert blocked.value.code == 'author_review_waiting'

    # With an enabled atom_evidence recovery route, choose() yields to Policy cleanly.
    monkeypatch.setattr(
        'edara.framework.policy.offers.offers_from_view',
        lambda _v: [
            _offer('review_version', enabled=False, target_version=version['version_id'], blocking=('task_isolated_after_recovery',)),
            _offer('seek_evidence', enabled=True, params={'operation': 'atom_evidence_batch'}),
        ],
    )
    assert author_review.choose(loop, {'step_id': 'step-isolated'}, obs) is None
