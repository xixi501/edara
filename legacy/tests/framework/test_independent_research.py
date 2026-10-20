"""Independent new research uses native control, new identity and its own ledger."""
import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig, ScientificValidation
from edara.framework.storage import live_repository
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.scientific_validation import state
from test_live_profile import PARSER
import test_live_execution
from live_candidate_fixture import LiveCandidateFixture
from test_materials_only_validation import _new_extraction, validation_inputs
from test_scientific_continuation import facts, inputs_for, pause_after_http_error, planned, successor, switch


def independent_fixture(tmp_path, monkeypatch, *, memory=False):
    preview = test_live_execution.preview
    def configured(*args, **kwargs):
        value = preview(*args, **kwargs)
        value["config"].update(campaign_limit_microusd=30_000_000, generation_limit_microusd=30_000_000,
            evaluation_limit_microusd=0, scientific_coverage_contract="edara.scientific-coverage/v1",
            scientific_validation={"mode":"independent_research", "validation_scope":"scientific-validation:"+"b"*64})
        return value
    monkeypatch.setattr(test_live_execution, "preview", configured)
    if memory:
        native = test_live_execution.live_workspace
        monkeypatch.setattr("live_candidate_fixture.live_workspace", lambda *a, **kw:
            native(*a, **{**kw,"memory_contract":"edara.research-memory/v1"}))
    return LiveCandidateFixture(tmp_path, monkeypatch)


def test_independent_run_has_new_subjects_budget_and_real_scoped_search(tmp_path, monkeypatch):
    old, _, _ = test_live_execution.live_workspace(tmp_path / "old", monkeypatch)
    test_live_execution.install_sender(monkeypatch, RuntimeError("old uncertain request"))
    with pytest.raises(RuntimeError):
        test_live_execution.invoke(AsyncCalls(old), "old-unknown")
    old_rows, old_money = AsyncCalls(old).rows(), AsyncCalls(old).ledger.summary()
    fixture = independent_fixture(tmp_path / "new", monkeypatch)
    repo = fixture.repo
    assert repo.workspace.identity != old.workspace.identity
    assert fixture.calls.ledger.summary()["spent_microusd"] == 0
    assert fixture.calls.ledger.summary()["held_microusd"] == 0
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT predecessor_run_id FROM research_run_bindings").fetchone()[0] is None
        assert db.execute("SELECT limit_microusd FROM campaigns").fetchone()[0] == 30_000_000
        assert len(repo._goal(db,"method")["subjects"]) == 2
        assert all(s["subject_id"].startswith(repo.run_id) for s in repo._goal(db,"method")["subjects"])
        assert not repo._unknown_subject_operations(db,"method")
        assert not state(repo,db)["search_completed"]
    assert {a["work_kind"] for a in repo.legal_actions(repo.observe()) if a["action"]=="dispatch"} == {"acquire"}
    acquire = fixture.dispatch("acquire")
    fixture.execute(acquire)
    with repo.workspace.connection() as db:
        assert state(repo,db)["search_completed"]
    _new_extraction(monkeypatch)
    extract=fixture.dispatch("extract")
    fixture.execute(extract)
    assert repo.receipt(extract.task_id).status == "recorded"
    assert AsyncCalls(old).rows() == old_rows and AsyncCalls(old).ledger.summary() == old_money


def test_independent_creation_refuses_used_workspace_and_old_origin(tmp_path, monkeypatch):
    fixture=independent_fixture(tmp_path,monkeypatch)
    repo=fixture.repo
    repo.pause(True)
    before, money=facts(repo),fixture.calls.ledger.summary()
    with pytest.raises(FrameworkError):
        live_repository.create_live_run(repo.workspace,"new-campaign",fixture.config,PARSER)
    assert facts(repo)==before and fixture.calls.ledger.summary()==money
    with pytest.raises(ValidationError):
        ScientificValidation(mode="independent_research", origin_run_id=repo.run_id,
            validation_scope=fixture.config.scientific_validation.validation_scope)


def test_independent_both_candidates_receive_new_grants_after_scientific_evidence(tmp_path,monkeypatch):
    from test_validation_scientific_flow import source_reviews,close_reviewed_gap
    fixture=independent_fixture(tmp_path,monkeypatch)
    _new_extraction(monkeypatch)
    for kind in ('acquire','extract'):
        fixture.execute(fixture.dispatch(kind))
    source_reviews(fixture)
    fixture.execute(fixture.dispatch('resolve_gap'))
    source_reviews(fixture)
    close_reviewed_gap(fixture,monkeypatch)
    fixture.execute(fixture.dispatch('synthesize'))
    candidates=[]
    for _ in range(2):
        task=fixture.dispatch('candidate')
        fixture.execute(task)
        assert fixture.repo.receipt(task.task_id).status=='recorded'
        candidates.append(task)
    assert {t.subject_id for t in candidates}=={fixture.repo.run_id+':candidate:0',fixture.repo.run_id+':candidate:1'}
    assert len(fixture.repo.inspect('candidate'))==2
    assert not fixture.repo.inspect('selection')
    with fixture.repo.workspace.connection() as db:
        assert not fixture.repo._unknown_subject_operations(db,'method')
        assert not db.execute("SELECT 1 FROM research_run_bindings WHERE predecessor_run_id IS NOT NULL").fetchone()


@pytest.mark.parametrize("maximum", [False, True])
def test_independent_native_initial_wire_is_zero_send_without_old_inputs(tmp_path, monkeypatch, maximum):
    from tools.framework_initial_preview import preview_policy
    if maximum:
        base=test_live_execution.config
        monkeypatch.setattr(test_live_execution,"config",lambda:base().model_copy(update={"models":{
            role:model.model_copy(update={"capacity_policy":"max_available/v1","capability_checked_on":"2026-10-19",
                "reasoning_in_output":True,"parameters":{}}) for role,model in base().models.items()}}))
    fixture=independent_fixture(tmp_path,monkeypatch,memory=True)
    before=fixture.calls.ledger.summary()
    request=asyncio.run(preview_policy(fixture.repo,fixture.config))
    assert request["purpose"]=="policy"
    assert "search_memory" in json.dumps(request["tools"])
    assert "external_search" in json.dumps(request["messages"])
    assert fixture.calls.rows()==[] and fixture.calls.ledger.summary()==before and fixture.sent==[]
    from edara.framework.profiles.live import _model_missing
    missing,profiles=_model_missing(fixture.config)
    assert not missing and profiles['judge_a']['status']=='disabled'
    judge_repo,judge=test_live_execution.evaluation_task(fixture.repo)
    with pytest.raises(FrameworkError) as blocked:
        test_live_execution.invoke(AsyncCalls(judge_repo),'unfunded-evaluation',task=judge,role='judge_a',output_limit=None)
    assert blocked.value.code in {'budget_exhausted','budget_blocked','resource_wait'}
    assert 'budget' in str(blocked.value).lower()
    assert fixture.sent==[] and fixture.calls.ledger.summary()==before


def test_independent_scope_keeps_its_own_new_science_on_engineering_continuation(tmp_path,monkeypatch):
    fixture=independent_fixture(tmp_path,monkeypatch)
    _new_extraction(monkeypatch)
    for kind in ("acquire","extract"):
        fixture.execute(fixture.dispatch(kind))
    source=fixture.repo
    with source.workspace.connection() as db:
        parser=json.loads(db.execute("SELECT data FROM documents WHERE run_id=?",(source.run_id,)).fetchone()[0])["parser"]
    validation=live_repository.validate_live_configuration
    monkeypatch.setattr(live_repository,"validate_live_configuration",lambda cfg,settings:{**validation(cfg,settings),"parser_identity":parser})
    pause_after_http_error(fixture,monkeypatch)
    before,money,sends=facts(source),fixture.calls.ledger.summary(),len(fixture.sent)
    plan=planned(fixture,inputs_for(fixture,parser))
    assert plan["activation"]["mode"]=="compatible_science"
    child=successor(fixture,plan)
    assert {x["artifact_id"] for x in child.inspect("artifact")}=={x["artifact_id"] for x in source.inspect("artifact")}
    with child.workspace.connection() as db:
        assert state(child,db)["search_completed"]
        assert child._goal(db,"method")["subjects"]==source._goal(db,"method")["subjects"]
    assert facts(source)==before and AsyncCalls(child).ledger.summary()==money and len(fixture.sent)==sends


def test_materials_boundary_stops_ancestor_review_feedback_traversal(tmp_path,monkeypatch):
    from test_completed_review_feedback import CompletedReviewFixture
    from edara.framework.storage.review_corrections import _inherited_tasks
    fixture=CompletedReviewFixture(tmp_path,monkeypatch)
    failed=fixture.fail_review()
    pause_after_http_error(fixture,monkeypatch)
    with fixture.repo.workspace.connection() as db:
        parser=json.loads(db.execute("SELECT data FROM documents WHERE run_id=?",(fixture.repo.run_id,)).fetchone()[0])["parser"]
    validate=live_repository.validate_live_configuration
    monkeypatch.setattr(live_repository,"validate_live_configuration",lambda cfg,settings:{**validate(cfg,settings),"parser_identity":parser})
    ancestor=fixture.repo
    middle=successor(fixture,planned(fixture,inputs_for(fixture,parser)))
    switch(fixture,middle)
    with middle.workspace.connection() as db:
        assert failed.task_id in {task.task_id for _,task in _inherited_tasks(middle,db)}
    pause_after_http_error(fixture,monkeypatch)
    inputs=validation_inputs(fixture,inputs_for(fixture,parser))
    child=successor(fixture,planned(fixture,inputs))
    switch(fixture,child)
    with child.workspace.connection() as db:
        assert _inherited_tasks(child,db)==[]
    assert child.observe().research[0]["proposal"]["review_submission_feedback"]==[]
    assert {a.get("work_kind") for a in child.legal_actions(child.observe()) if a["action"]=="dispatch"}=={"acquire"}
    pause_after_http_error(fixture,monkeypatch)
    continued=successor(fixture,planned(fixture,inputs_for(fixture,parser)))
    with continued.workspace.connection() as db:
        assert _inherited_tasks(continued,db)==[]
    assert ancestor.receipt(failed.task_id) is None


def test_independent_material_preparation_rejects_old_cache(tmp_path):
    from tools.framework_live_attempt import _verify_materials,ToolFailure
    import hashlib
    docs=[]
    for i in range(5):
        p=tmp_path/f"paper{i}.pdf"; p.write_bytes(b"%PDF-original"+bytes([i]))
        docs.append({"reference_id":f"paper{i}","path":str(p),"expected_sha256":hashlib.sha256(p.read_bytes()).hexdigest()})
    manifest=tmp_path/'papers.json'; manifest.write_text(json.dumps({"documents":docs}),encoding='utf-8')
    cache=tmp_path/'new-parser'
    assert _verify_materials(manifest,cache,fresh_parse=True)["parser_cache_file_count"]==0
    (cache/'old-result.json').write_text('{}')
    with pytest.raises(ToolFailure,match="new empty"):
        _verify_materials(manifest,cache,fresh_parse=True)


@pytest.mark.parametrize("used_workspace",[False,True])
def test_independent_prepare_uses_no_predecessor_or_historical_wire(tmp_path,monkeypatch,used_workspace):
    from test_scientific_validation_preparation import fake_prepare
    from edara.framework.storage.workspace import Workspace
    from tools import framework_live_attempt as attempt
    args, old, config, _ = fake_prepare(tmp_path,monkeypatch,mode=None)
    config.update(campaign_limit_microusd=30_000_000,generation_limit_microusd=30_000_000,evaluation_limit_microusd=0,
        scientific_coverage_contract="edara.scientific-coverage/v1",
        scientific_validation={"mode":"independent_research","validation_scope":"scientific-validation:"+"c"*64})
    args.config_template.write_text(json.dumps(config),encoding='utf-8')
    args.predecessor_run_id=None
    args.handoff_paused_predecessor=False
    args.continue_compatible_predecessor=False
    args.run_dir=tmp_path/'independent-frozen'
    if not used_workspace:
        fresh=Workspace.create(tmp_path/'independent-workspace',mode='live')
        fresh.create_campaign(args.campaign,30_000_000)
        live_repository.configure_live_accounts(fresh,LiveRunConfig.model_validate(config))
        args.workspace=fresh.root
    original=attempt._verify_materials
    modes=[]
    def verify(*pos,**kw):
        modes.append(kw.get('fresh_parse',False))
        return original(*pos)
    monkeypatch.setattr(attempt,'_verify_materials',verify)
    monkeypatch.setattr(attempt,'_saved_generation_requests',lambda *a,**kw:pytest.fail('Independent run tried reading old requests'))
    def initial(run_dir,*a):
        (run_dir/'initial-policy-request.json').write_text('{}')
        return {'status':'ready','sends':0,'operations':0,'results':[]}
    monkeypatch.setattr(attempt,'_independent_wire_preview',initial)
    before=facts(old)
    result=attempt.prepare_run(args)
    assert facts(old)==before
    if used_workspace:
        assert result['status']=='failed' and result['error']['code']=='workspace_not_empty'
    else:
        assert result['status']=='ready',result
        assert modes==[True,False]
        release=json.loads((args.run_dir/'release-ready.json').read_bytes())
        assert release['predecessor_run_id'] is None and not release['continue_compatible_predecessor']
        assert release['all_unknown_preserved']==[] and release['prior_run_ids']==[]
        assert result['model_requests']==result['new_live_runs_created']==0
