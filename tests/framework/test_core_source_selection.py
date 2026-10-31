"""Bounded source selection preserves candidates and needs two independent gates."""
from copy import deepcopy
import json
import threading

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy import research_rounds, topic_core as core, topic_core_contracts as contracts
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.topic_core_materials import reading_priority
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_topic_core_contracts import topic
from tests.framework.test_topic_core_gate import Harness, _prepare_sources, _trace, ATOMS
from edara.framework.policy.atom_evidence import atom_binding


def source_packet(count=14, *, policy=None):
    candidates = [{"candidate_id":"candidate-"+str(i),"source_identity":"source-"+str(i),
                   "title":"Distinct technical source "+str(i),"abstract":"A source approach",
                   "source":"original_input" if i==0 else "fixture",
                   "processed":i<12,"cache_priority":"MUST NOT ENTER"} for i in range(count)]
    selection = contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",candidates=candidates)
    result = {"items":[{"candidate_id":c["candidate_id"],"verdict":"accepted","reason":"Topic relevance"}
                       for c in candidates]}
    return contracts.build_packet(kind="core_sources_draft",topic=topic(),round_id="round-1",
        paper_selection={"packet":selection,"result":result},
        source_selection_policy=policy or contracts.SOURCE_POLICY)


def source_choices(packet, selected):
    return {"items":[{"candidate_id":c["candidate_id"],"role":"core" if c["candidate_id"] in selected else "reserve",
        "reason":"Selected by technical coverage" if c["candidate_id"] in selected else "Retained for later evidence",
        "technical_approach":"A distinct mechanism","rq_ids":["rq-1"] if c["candidate_id"] in selected else [],
        "limitations":[]} for c in packet["review_packet"]["artifact"]["candidates"]
        if c["candidate_id"] in selected],"coverage_gaps":[]}


def source_review(packet, verdict="accepted"):
    ids = [c["candidate_id"] for c in packet["review_packet"]["artifact"]["core_sources"]["items"] if c["role"]=="core"]
    return {"verdict":verdict,"findings":[{"criterion":criterion,"candidate_ids":ids,
        "verdict":verdict,"reason":"Independent scientific comparison across the whole pool"}
        for criterion in contracts.SOURCE_CRITERIA]}


def review_packet(packet, choices):
    material=packet["review_packet"]["artifact"]
    saved_selection={"packet":contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",
        candidates=material["candidates"]),"result":{"items":material["paper_selection"]["items"]}}
    return contracts.build_packet(kind="core_sources_review",topic=topic(),round_id="round-1",
        paper_selection=saved_selection,source_selection_policy=contracts.SOURCE_POLICY,
        core_sources={"record_id":"source-draft-1","packet":packet,"result":choices})


def test_model_can_choose_tail_source_without_seed_or_processed_preference():
    packet=source_packet()
    choices=source_choices(packet,{"candidate-13"})
    assert len(contracts.validate_core_sources(choices,packet).items)==1
    assert {item["candidate_id"] for item in choices["items"]}=={"candidate-13"}
    assert len(packet["review_packet"]["artifact"]["candidates"])==14
    assert "cache_priority" not in str(packet) and "processed" not in str(packet)
    assert "OUTSIDE QUESTION" not in str(packet)
    reviewed=review_packet(packet,choices)
    assert contracts.validate_core_sources_review(source_review(reviewed),reviewed).verdict=="accepted"
    # Core choices match the actual frozen atoms, not the source-paper ceiling.
    from tests.framework.test_topic_core_contracts import atom, source
    core_packet=contracts.build_packet(kind='core_draft',topic=topic(),round_id='round-1',
        atoms=[atom('a'+str(i)) for i in range(14)],sources=[source()])
    items=contracts.output_schema('core_draft',core_packet)['properties']['items']
    assert items['minItems']==items['maxItems']==14


@pytest.mark.parametrize('verdict', ['accepted', 'needs_revision'])
def test_multiple_source_gaps_preserve_each_reason_through_independent_review(verdict):
    packet=source_packet(); choices=source_choices(packet,{'candidate-13'})
    choices['coverage_gaps']=[{'rq_id':'rq-1','reason':reason} for reason in
        ('No source covers the second mechanism.', 'Cost measurement is incomplete.')]
    assert contracts.validate_core_sources(choices,packet).model_dump(mode='json')==choices
    reviewed=review_packet(packet,choices)
    assert reviewed['review_packet']['artifact']['core_sources']['coverage_gaps']==choices['coverage_gaps']
    assert contracts.validate_core_sources_review(source_review(reviewed,verdict),reviewed).verdict==verdict
    for identity in ('rq-outside',' '):
        invalid=deepcopy(choices);invalid['coverage_gaps'][1]['rq_id']=identity
        with pytest.raises(FrameworkError):contracts.validate_core_sources(invalid,packet)


def test_reviewed_core_sources_process_in_bounded_parallel_batch(research, tmp_path, monkeypatch):
    db, _, contract = research
    research_rounds._initialize(db.conn)
    round_id = 'round-source-batch'
    from edara.framework.p1a.db import now
    stored = {'round_id':round_id, 'evidence_search_policy':research_rounds.POLICY,
              'processing_policy':None, 'request':{},
              'topic_contract_version':contract['version_id']}
    db.execute("INSERT INTO policy_research_rounds VALUES(?,?,?,?,?)",
        (round_id, 'source-batch', 'scope', json.dumps(stored), now()))
    db.conn.commit()
    tasks = [{'candidate_id':'hit-'+str(i), 'hit_id':'hit-'+str(i),
              'paper_id':None, 'title':'Source '+str(i), 'source':'fixture'} for i in range(3)]
    monkeypatch.setattr(core, 'approved_sources',
        lambda *args, **kwargs: {'record_id':'accepted', 'review':{'record_id':'review'}})
    monkeypatch.setattr('edara.framework.policy.topic_core_materials.core_source_batch',
        lambda *args, **kwargs: tasks)
    barrier = threading.Barrier(3)
    from edara.framework.scout.admission import AdmissionRunner
    def run(self, hit_id, **kwargs):
        barrier.wait(timeout=5)
        if hit_id == 'hit-0':
            return {'status':'admitted', 'paper_id':'p', 'evidence':1,
                    'source_state':{'paper_id':'p','document_sha256':'raw-hash'},
                    'scientific_acceptance':False}
        return {'status':'no_relevant_sections', 'paper_id':None, 'evidence':0,
                'source_state':{'paper_id':None}, 'scientific_acceptance':False}
    monkeypatch.setattr(AdmissionRunner, 'run', run)
    dispatcher = Dispatcher(tmp_path, mode='fake', admission_mode='fake')
    decision = {'budget_microusd':100_000, 'parameters':{'round_id':round_id}}
    with execution_scope(db, kind='parallel-source-fixture', budget_microusd=CAP,
            config={'mode':'fake','round_id':round_id,'evidence_search_policy':research_rounds.POLICY,
                    'max_parallel_tasks':3}):
        parent = start_job(db, kind='policy_seek_evidence', phase='policy_actions', payload={})
        with job_scope(db, parent):
            result = ResearchActions(dispatcher, db)._process_core_sources(decision, parent)
    assert result['status'] == 'done'
    assert result['parallel'] == {'max_workers':3, 'tasks':3}
    assert [item['candidate_id'] for item in result['sources']] == ['hit-0','hit-1','hit-2']
    assert [item['status'] for item in result['sources']] == ['admitted','no_relevant_sections','no_relevant_sections']
    assert research_rounds.source_admission_receipts(db.conn, 'p', round_id=round_id)[0]['kind'] == 'core_source_batch_item'


def test_core_source_batch_excludes_recorded_access_block(monkeypatch):
    from edara.framework.policy import source_reading, topic_core_materials
    accepted = {'result':{'items':[{'candidate_id':'blocked-hit', 'role':'core'}]}}
    monkeypatch.setattr(topic_core_materials, 'selection_candidates',
        lambda *args, **kwargs: [{'candidate_id':'blocked-hit', 'source':'fixture',
                                  'url':'https://example.org/blocked.pdf'}])
    monkeypatch.setattr(topic_core_materials, '_paper_for', lambda *args, **kwargs: None)
    monkeypatch.setattr(source_reading, 'public_source_waits',
        lambda *args, **kwargs: [{'source_ref':'blocked-hit', 'blocking':True}])
    monkeypatch.setattr(source_reading, 'source_wait_for',
        lambda waits, source_ref, url=None: waits[0] if source_ref == 'blocked-hit' else None)
    assert topic_core_materials.core_source_batch(object(), 'round-fixture', accepted) == []


def test_core_source_batch_cost_preflight_does_not_require_a_core_draft(research, tmp_path, monkeypatch):
    db, _, _ = research
    round_id = 'round-source-cost-preflight'
    monkeypatch.setattr(core, 'approved_sources',
        lambda *args, **kwargs: {'record_id':'accepted', 'review':{'record_id':'review'}})
    monkeypatch.setattr(core, 'action_packet',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('process_core_sources has no model packet')))
    dispatcher = Dispatcher(tmp_path, mode='fake', admission_mode='fake')
    actions = ResearchActions(dispatcher, db)
    decision = {'action':'organize_evidence', 'budget_microusd':100_000,
                'parameters':{'core_operation':'process_core_sources', 'round_id':round_id}}
    assert actions._preflight_cost(decision, 'job-source-cost-preflight') is None


def test_focused_source_limit_keeps_frozen_legacy_replay():
    policy = {**contracts.SOURCE_POLICY, "max_sources": 8}
    focused = source_packet(policy=policy)
    accepted = source_choices(focused, {"candidate-" + str(i) for i in range(8)})
    assert len(contracts.validate_core_sources(accepted, focused).items) == 8
    rejected = source_choices(focused, {"candidate-" + str(i) for i in range(9)})
    with pytest.raises(FrameworkError, match="frozen limit"):
        contracts.validate_core_sources(rejected, focused)
    legacy = source_packet()
    assert contracts.SOURCE_POLICY["max_sources"] == 12
    assert len(contracts.validate_core_sources(
        source_choices(legacy, {"candidate-" + str(i) for i in range(12)}), legacy).items) == 12


@pytest.mark.parametrize("selected",[set(),{"candidate-"+str(i) for i in range(13)}])
def test_source_bound_includes_seed_and_cannot_be_overridden_by_review(selected):
    packet=source_packet()
    choices=source_choices(packet,selected)
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources(choices,packet)
    with pytest.raises(FrameworkError):
        review_packet(packet,choices)


def test_large_candidate_pool_keeps_full_review_context_with_compact_output():
    packet=source_packet(count=453)
    choices=source_choices(packet,{"candidate-452"})
    assert len(contracts.validate_core_sources(choices,packet).items)==1
    reviewed=review_packet(packet,choices)
    assert len(reviewed["review_packet"]["artifact"]["candidates"])==453
    assert len(reviewed["review_packet"]["artifact"]["paper_selection"]["items"])==453
    result=source_review(reviewed)
    assert sum(len(finding["candidate_ids"]) for finding in result["findings"])==4
    assert contracts.validate_core_sources_review(result,reviewed).verdict=="accepted"
    result["findings"][0]["candidate_ids"].append("candidate-0")
    assert contracts.validate_core_sources_review(result,reviewed).verdict=="accepted"


def test_twelve_sources_with_seed_pass_and_duplicate_source_aliases_do_not():
    packet=source_packet()
    choices=source_choices(packet,{"candidate-"+str(i) for i in range(12)})
    assert len([x for x in contracts.validate_core_sources(choices,packet).items if x.role=="core"])==12
    material=packet["review_packet"]["artifact"]
    candidates=deepcopy(material["candidates"])
    candidates[1]["source_identity"]=candidates[0]["source_identity"]
    selection=contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",candidates=candidates)
    duplicate=contracts.build_packet(kind="core_sources_draft",topic=topic(),round_id="round-1",
        paper_selection={"packet":selection,"result":{"items":material["paper_selection"]["items"]}},
        source_selection_policy=contracts.SOURCE_POLICY)
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources(choices,duplicate)


def test_seed_and_retrieval_alias_for_same_bound_paper_cannot_take_two_slots():
    original=source_packet()
    material=original["review_packet"]["artifact"]
    selection=contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",
                                     candidates=material["candidates"])
    packet=contracts.build_packet(kind="core_sources_draft",topic=topic(),round_id="round-1",
        paper_selection={"packet":selection,"result":{"items":material["paper_selection"]["items"]}},
        source_selection_policy=contracts.SOURCE_POLICY,
        source_equivalences=[{"candidate_ids":["candidate-0","candidate-13"]}])
    with pytest.raises(FrameworkError,match="multiple core source slots"):
        contracts.validate_core_sources(source_choices(packet,{"candidate-0","candidate-13"}),packet)
    assert contracts.validate_core_sources(source_choices(packet,{"candidate-13"}),packet)


def test_explicit_lower_source_bound_is_obeyed_without_filling_the_limit():
    original=source_packet()
    material=original["review_packet"]["artifact"]
    selection=contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",
                                     candidates=material["candidates"])
    packet=contracts.build_packet(kind="core_sources_draft",topic=topic(),round_id="round-1",
        paper_selection={"packet":selection,"result":{"items":material["paper_selection"]["items"]}},
        source_selection_policy={**contracts.SOURCE_POLICY,"max_sources":2})
    assert contracts.validate_core_sources(source_choices(packet,{"candidate-13"}),packet)
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources(source_choices(packet,{"candidate-11","candidate-12","candidate-13"}),packet)


def test_core_packet_cannot_skip_the_independent_source_gate():
    with pytest.raises(FrameworkError,match="independently reviewed source membership"):
        contracts.build_packet(kind="core_draft",topic=topic(),round_id="round-1",
                               source_selection_policy=contracts.SOURCE_POLICY)


def test_reviewed_source_bound_never_caps_atom_count_or_accepts_another_source():
    from tests.framework.test_topic_core_contracts import atom, source, draft
    packet=source_packet()
    choices=source_choices(packet,{"candidate-13"})
    reviewed=review_packet(packet,choices)
    source_record={"record_id":"source-draft-1","packet":packet,"result":choices,
        "review":{"record_id":"source-review-1","target_id":"source-draft-1","packet":reviewed,"result":source_review(reviewed)}}
    material=packet["review_packet"]["artifact"]
    selection=contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",candidates=material["candidates"])
    args={"kind":"core_draft","topic":topic(),"round_id":"round-1",
        "paper_selection":{"packet":selection,"result":{"items":material["paper_selection"]["items"]}},
        "core_sources":source_record,"source_selection_policy":contracts.SOURCE_POLICY,
        "atoms":[atom("a"+str(i)) for i in range(41)],
        "sources":[{**source(),"selection_candidate_ids":["candidate-13"]}]}
    bound=contracts.build_packet(**args)
    assert len(contracts.validate_core_set(draft(tuple("a"+str(i) for i in range(41))),bound).items)==41
    args["sources"]=[{**source(),"selection_candidate_ids":["candidate-0"]}]
    with pytest.raises(FrameworkError,match="escapes the independently selected papers"):
        contracts.build_packet(**args)


def test_independent_source_review_must_cover_selected_sources_and_every_criterion():
    packet=source_packet()
    reviewed=review_packet(packet,source_choices(packet,{"candidate-13"}))
    raw=source_review(reviewed)
    raw["findings"][0]["candidate_ids"].pop()
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources_review(raw,reviewed)
    raw=source_review(reviewed)
    raw["findings"][0]["verdict"]="needs_revision"
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources_review(raw,reviewed)


@pytest.mark.parametrize('candidate', ['candidate-13', 'candidate-0'])
def test_partial_source_rejection_routes_to_revision_without_weakening_acceptance(candidate):
    packet=source_packet()
    reviewed=review_packet(packet,source_choices(packet,{'candidate-13'}))
    raw={'verdict':'needs_revision','findings':[{'criterion':'technical_coverage',
        'candidate_ids':[candidate], 'verdict':'needs_revision',
        'reason':'The proposal omits an available approach or its explicit coverage gap.'}]}
    original=deepcopy(raw)
    assert contracts.validate_core_sources_review(raw,reviewed).model_dump(mode='json')==original
    assert raw==original
    invalid=deepcopy(raw); invalid['findings'][0]['candidate_ids']=['outside-packet']
    with pytest.raises(FrameworkError,match='escapes'):
        contracts.validate_core_sources_review(invalid,reviewed)
    for overall,finding in [('accepted','needs_revision'),('accepted','accepted'),('needs_revision','accepted')]:
        invalid=deepcopy(raw);invalid['verdict']=overall;invalid['findings'][0]['verdict']=finding
        with pytest.raises(FrameworkError):
            contracts.validate_core_sources_review(invalid,reviewed)


class SourceHarness(Harness):
    selected_ids={"carried-paper:p"}

    def response(self,operation,packet,*,verdict=None):
        if operation=="core_sources_draft":
            value=source_choices(packet,self.selected_ids)
            for item in value["items"]:
                if item["role"]=="core":
                    item["rq_ids"]=packet["review_packet"]["allowed_rq_ids"]
            return value
        if operation=="core_sources_review":
            return source_review(packet,verdict or "accepted")
        return super().response(operation,packet,verdict=verdict)


@pytest.fixture
def selected_round(research,monkeypatch):
    db,service,contract=research
    _prepare_sources(db)
    extras=[]
    for i in range(13):
        identity="auxiliary-paper-"+str(i);extras.append(identity)
        db.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",
                   (identity,identity,"fixture","raw-"+identity,"fixture","fake","registered",now()))
    db.conn.commit()
    receipt=start_round(db,research_rounds.preview(db.conn,
        make_round_request(db,service,contract,paper_ids=("p",*extras))))
    config={**policy_config(receipt),"source_selection_policy":contracts.SOURCE_POLICY}
    # Activation is frozen in this execution, never inferred from a record or source count.
    result,_=run_policy(db,ObservingPolicy(choose),steps=1,scout_search=NoHits(),policy_config=config)
    assert result["run_requirements"]["search_completed"]
    outputs,sends=[],[]
    async def send(prepared,profile):
        sends.append(prepared.request_fingerprint)
        return _raw(prepared,content=canonical(outputs[-1]),model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY","offline-core-source-selection")
    monkeypatch.setattr("edara.framework.providers.live.send_raw",send)
    traces={identity:_trace(atom_binding(db.conn,identity)) for identity in ATOMS}
    monkeypatch.setattr("edara.framework.policy.topic_core_materials.exploration_materials",
                        lambda conn,round_id,target:deepcopy(traces[target["atom_id"]]))
    client=LiveModelClient(db,_profile(),budget_microusd=1_000_000,phase="topic_core")
    with execution_scope(db,kind="core-source-fixture",config=config,budget_microusd=1_000_000):
        yield SourceHarness(db,service,contract,receipt,client,outputs,traces)
    assert len(sends)==len(outputs)


def test_auxiliary_unread_sources_do_not_block_core_and_original_atoms_are_reused(selected_round):
    h=selected_round
    before_evidence=[dict(r) for r in h.db.fetchall("SELECT * FROM evidence ORDER BY evidence_id")]
    h.publish("paper_selection")
    selection=core.records(h.db.conn,kind="paper_selection")[-1]
    assert sum(x["verdict"]=="accepted" for x in selection["result"]["items"])==14
    assert core.projection(h.db.conn)["stage"]=="core_sources_selection"
    with pytest.raises(FrameworkError,match="Independent source selection"):
        core.action_packet(h.db.conn,"core_draft")
    proposal=h.publish("core_sources_draft")
    assert core.projection(h.db.conn)["stage"]=="core_sources_review"
    with pytest.raises(FrameworkError,match="Independent source selection"):
        core.action_packet(h.db.conn,"core_draft")
    h.publish("core_sources_review",proposal["record_id"])
    view=core.projection(h.db.conn,detail=True)
    assert view["stage"]=="core_selection" and view["pending_sources"]==[]
    assert view["paper_counts"]["accepted"]==14
    assert view["source_selection"]["processing"]=={"required":1,"processed":1,"pending":0,"technical_wait":0}
    assert view["source_selection"]["counts"]=={"core":1,"auxiliary":0,"reserve":0,"unselected":13}
    assert view["source_selection"]["noncore_count"]==13
    retained=[item for item in view["source_selection"]["items"] if item["role"]=="unselected"]
    assert len(retained)==13 and all(item["selection_origin"]=="retained_original" and item["original_verdict"]=="accepted" for item in retained)
    packet=core.action_packet(h.db.conn,"core_draft")
    assert {a["atom_id"] for a in packet["review_packet"]["artifact"]["atoms"]}==set(ATOMS)
    assert [s["paper_id"] for s in packet["review_packet"]["artifact"]["sources"]]==["p"]
    assert reading_priority(h.db.conn)["paper_ids"]==[]
    assert [dict(r) for r in h.db.fetchall("SELECT * FROM evidence ORDER BY evidence_id")]==before_evidence
    assert core.records(h.db.conn,kind="paper_selection")[-1]==selection
    draft=h.publish("core_draft")
    h.publish("core_review",draft["record_id"])
    for atom_id in ATOMS[:-1]:
        h.publish("core_exploration",atom_id)
    with pytest.raises(FrameworkError):
        core.require_ready(h.db.conn)
    assert core.projection(h.db.conn)["counts"]["required"]==len(ATOMS)
    h.publish("core_exploration",ATOMS[-1])
    assert core.require_ready(h.db.conn)["usable_for_idea"]


def test_unselected_processed_atoms_do_not_enter_core_material(selected_round):
    h=selected_round
    h.selected_ids={"carried-paper:auxiliary-paper-12"}
    h.publish("paper_selection")
    proposal=h.publish("core_sources_draft")
    h.publish("core_sources_review",proposal["record_id"])
    view=core.projection(h.db.conn)
    assert view["stage"]=="source_reading"
    assert {p["candidate_id"] for p in view["pending_sources"]}==h.selected_ids
    assert view["source_selection"]["processing"]["pending"]==1
    assert reading_priority(h.db.conn)["paper_ids"]==["auxiliary-paper-12"]
    with pytest.raises(FrameworkError,match="Read and extract"):
        core.action_packet(h.db.conn,"core_draft")
    assert h.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"]>=len(ATOMS)


def test_source_rejection_requires_concrete_revision_and_not_another_vote(selected_round):
    h=selected_round
    h.publish("paper_selection")
    proposal=h.publish("core_sources_draft")
    h.publish("core_sources_review",proposal["record_id"],verdict="needs_revision")
    assert core.projection(h.db.conn)["stage"]=="core_sources_revision"
    with pytest.raises(FrameworkError):
        core.action_packet(h.db.conn,"core_sources_review",proposal["record_id"])
    revision=core.action_packet(h.db.conn,"core_sources_draft")
    assert revision["review_packet"]["artifact"]["source_revision_context"]["previous_draft_id"]==proposal["record_id"]
    h.publish("core_sources_draft")
    assert core.projection(h.db.conn)["stage"]=="core_sources_revision"
    assert core.approved_sources(h.db.conn) is None


@pytest.mark.parametrize("stage",["core_sources_selection","core_sources_review"])
def test_source_scientific_tasks_precede_repeated_broad_queries(stage):
    from edara.framework.policy.search_obligations import core_phase_errors
    view={"topic_core":{"protocol":core.PROTOCOL,"stage":stage,"operations":[{"operation":stage}],
        "blocking_reasons":["topic_core_sources_review_required"],"topic_search":{"status":"searched"}}}
    assert core_phase_errors(view,"seek_evidence","search")==["topic_core_sources_review_required"]
    view["topic_core"]["stage"]="core_sources_revision"
    assert core_phase_errors(view,"seek_evidence","search")==[]


def test_new_source_roles_use_existing_output_contract_and_independent_client():
    packet=source_packet()
    assert contract_for_call("topic_core_sources_draft",canonical(packet)).output_schema==contracts.output_schema("core_sources_draft",packet)
    from edara.framework.policy.actions import ResearchActions
    from types import SimpleNamespace
    author,critic=object(),object()
    runner=SimpleNamespace(dispatcher=SimpleNamespace(p2_clients={"idea":author,"critic":critic}))
    assert ResearchActions._core_client(runner,"core_sources_draft") is author
    assert ResearchActions._core_client(runner,"core_sources_review") is critic


@pytest.mark.parametrize("duplicate",[False,True])
def test_projected_structured_source_identities_are_compared_without_mutating_packet(duplicate):
    candidates=[{"candidate_id":"candidate-"+str(i),"title":"A source",
        "source_identity":json.dumps({"source_key":"source-"+str(0 if duplicate else i),"processing_scope":"round-1"},
                                    sort_keys=bool(i))} for i in range(2)]
    selection=contracts.build_packet(kind="paper_selection",topic=topic(),round_id="round-1",candidates=candidates)
    assert all(isinstance(item["source_identity"],dict) for item in selection["review_packet"]["artifact"]["candidates"])
    packet=contracts.build_packet(kind="core_sources_draft",topic=topic(),round_id="round-1",
        paper_selection={"packet":selection,"result":{"items":[{"candidate_id":item["candidate_id"],
            "verdict":"accepted","reason":"Relevant source"} for item in candidates]}},
        source_selection_policy=contracts.SOURCE_POLICY)
    before=deepcopy(packet)
    result=source_choices(packet,{"candidate-0","candidate-1"})
    if duplicate:
        with pytest.raises(FrameworkError,match="distinct nonempty identities"):
            contracts.validate_core_sources(result,packet)
    else:
        assert len(contracts.validate_core_sources(result,packet).items)==2
    assert packet==before


def test_source_partial_coverage_gap_is_retained_for_independent_review():
    packet=source_packet()
    result=source_choices(packet,{"candidate-13"})
    result["coverage_gaps"]=[{"rq_id":"rq-1","reason":"The selected approach covers one condition; the remaining boundary is unresolved."}]
    assert contracts.validate_core_sources(result,packet).coverage_gaps[0].rq_id=="rq-1"
    reviewed=review_packet(packet,result)
    assert reviewed["review_packet"]["artifact"]["core_sources"]["coverage_gaps"]==result["coverage_gaps"]
    assert contracts.validate_core_sources_review(source_review(reviewed,"needs_revision"),reviewed).verdict=="needs_revision"


@pytest.mark.parametrize("fault",["foreign_gap","empty_gap","foreign_core","empty_core_rq","uncovered_question"])
def test_source_partial_coverage_does_not_allow_invalid_question_bindings(fault):
    packet=source_packet()
    result=source_choices(packet,{"candidate-13"})
    result["coverage_gaps"]=[{"rq_id":"rq-1","reason":"A remaining source boundary"}]
    if fault=="foreign_gap":result["coverage_gaps"][0]["rq_id"]="rq-outside"
    elif fault=="empty_gap":result["coverage_gaps"][0]['rq_id']=' '
    elif fault=="foreign_core":result["items"][0]["rq_ids"]=["rq-outside"]
    elif fault=="empty_core_rq":result["items"][0]["rq_ids"]=[]
    else:
        expanded=topic()
        expanded["scope_rq_ids"]=["rq-1","rq-2"]
        expanded["required_rq_ids"]=["rq-1","rq-2"]
        material=packet["review_packet"]["artifact"]
        selection=contracts.build_packet(kind="paper_selection",topic=expanded,round_id="round-1",candidates=material["candidates"])
        packet=contracts.build_packet(kind="core_sources_draft",topic=expanded,round_id="round-1",
            paper_selection={"packet":selection,"result":{"items":material["paper_selection"]["items"]}},
            source_selection_policy=contracts.SOURCE_POLICY)
    with pytest.raises(FrameworkError):
        contracts.validate_core_sources(result,packet)
