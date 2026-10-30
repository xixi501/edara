"""Missing independent Review checks preserve the original report and Gate."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.output_catalog import semantic_failure
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import core_review_completion as completion,topic_core,research_rounds
from edara.framework.policy import topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job,finish_job
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import ObservingPolicy,run_policy
from tests.framework.test_policy_run_requirements import NoHits,choose
from tests.framework.test_research_rounds import research,make_round_request,start_round,policy_config,CAP
from tests.framework.test_topic_core_gate import Harness,_prepare_sources


@pytest.fixture
def completion_factory(research,monkeypatch):
    db,service,contract=research
    used=False
    def create(*,mutate=None,metadata_echo=False,repair_field=False):
        nonlocal used
        assert not used
        used=True
        _prepare_sources(db)
        receipt=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
        config=policy_config(receipt)
        run_policy(db,ObservingPolicy(choose),steps=1,scout_search=NoHits(),policy_config=config)
        responses=[];sent=[]
        async def send(prepared,profile):
            sent.append(prepared)
            request=json.loads(prepared.body['messages'][-1]['content'])
            value=responses[-1]
            if repair_field and request.get('mode')=='schema_repair':
                value={'repairs':[{'field':'/findings/0/reason','operation':'set',
                                  'value':'Independent explanation from the frozen source material'}]}
            return _raw(prepared,content=canonical(value),model=profile.model)
        monkeypatch.setenv("DEEPSEEK_API_KEY","offline-core-review-completion")
        monkeypatch.setattr("edara.framework.providers.live.send_raw",send)
        client=LiveModelClient(db,_profile(),budget_microusd=CAP,phase="topic_core")
        runtime=RuntimeService(db.conn)
        with execution_scope(db,kind="core-review-completion-fixture",config=config,budget_microusd=CAP) as execution:
            harness=Harness(db,service,contract,receipt,client,responses,{})
            normal=harness.response
            def response(operation,packet,*,verdict=None):
                result=normal(operation,packet,verdict=verdict)
                if operation=="core_draft":result["items"][-1]["role"]="supporting"
                return result
            harness.response=response
            harness.publish("paper_selection");draft=harness.publish("core_draft")
            packet=topic_core.action_packet(db.conn,"core_review",draft["record_id"])
            original={"verdict":"accepted","findings":[{"criterion":criterion,"atom_ids":["e1"],
                "verdict":"accepted","reason":"ORIGINAL_REPORT_FINDING_"+criterion,"source_refs":["s"]}
                for criterion in contracts.CRITERIA]}
            if mutate:mutate(original)
            if metadata_echo:original['packet_id']=packet['packet_id']
            responses.append(original)
            job=start_job(db,kind="topic_core_review",phase="topic_core",payload={"packet":packet})
            with job_scope(db,job):
                raw=client.complete_json(topic_core.SYSTEMS["core_review"],canonical(packet),job_id=job,kind="topic_core_review")
                origin=client.last_call_id
                with pytest.raises(FrameworkError) as rejected:
                    topic_core.record_output(db.conn,operation="core_review",packet=packet,result=raw,job_id=job,call_id=origin)
                issue=semantic_failure(db,client,rejected.value,"topic-core-consumer/v1")
                finish_job(db,job,status="failed",error=issue)
            runtime.finish(execution["execution_id"],"failed",error=issue)
        return {"db":db,"client":client,"responses":responses,"sent":sent,"origin":origin,"operation_id":origin,
            "packet":packet,"round":receipt["round_id"],"round_id":receipt["round_id"],
            "config":runtime.get_execution(execution["execution_id"])["config"],"original_report":original,
            "original_job":job,"core_set_id":draft["record_id"],"profile":client.profile,
            "original_execution_id":execution["execution_id"]}
    return create


@pytest.fixture
def completion_case(completion_factory):
    return completion_factory()


def supplement(basis, *, negative=False):
    return {"findings":[{"check_id":check["check_id"],
        "verdict":"needs_revision" if negative and index==0 else "accepted",
        "reason":"New independent check "+str(index),"source_refs":check["source_material_refs"]}
        for index,check in enumerate(basis["missing_checks"])]}


def test_basis_is_exact_and_model_input_hides_original_review_text(completion_case):
    case=completion_case;db=case["db"]
    changes=db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:basis=completion.completion_basis(db.conn,case["origin"])
    finally:db.conn.execute("PRAGMA query_only=OFF")
    assert db.conn.total_changes==changes
    assert [(x["criterion"],x["atom_id"]) for x in basis["missing_checks"]]==[
        ("source_semantics","e2"),("unit_conditions","e2"),("relevance","e3")]
    assert basis["authority"]==completion.build_authorization(db.conn,case["origin"])
    assert basis["authority"]["max_attempts"]==1
    packet=completion.model_packet(basis);schema=completion.completion_schema(basis)
    assert packet["original_packet"]==case["packet"]
    assert "ORIGINAL_REPORT_FINDING_" not in json.dumps(packet)
    assert "ORIGINAL_REPORT_FINDING_" not in json.dumps(schema)
    assert "original_report" not in packet and "original_errors" not in packet
    Draft202012Validator(schema).validate(supplement(basis))


@pytest.mark.parametrize("negative",[False,True])
def test_supplement_keeps_original_findings_and_negative_changes_combined_verdict(completion_case,negative):
    case=completion_case;basis=completion.completion_basis(case["db"].conn,case["origin"])
    original=deepcopy(case["original_report"]);packet=deepcopy(case["packet"])
    combined=completion.completion_result(original,supplement(basis,negative=negative),basis)
    assert combined["findings"][:len(original["findings"])]==original["findings"]
    assert len(combined["findings"])==8
    assert combined["verdict"]==("needs_revision" if negative else "accepted")
    contracts.validate_core_review(combined,packet)
    assert original==case["original_report"] and packet==case["packet"]
    assert topic_core.approved_set(case["db"].conn) is None


@pytest.mark.parametrize("defect",["missing","duplicate","foreign","wrong_order","empty_refs","wrong_source","new_target","original_reason","scope","extra","hash"])
def test_completion_cannot_replace_checked_science_or_skip_source_obligations(completion_case,defect):
    case=completion_case;basis=completion.completion_basis(case["db"].conn,case["origin"])
    original=deepcopy(case["original_report"]);result=supplement(basis)
    if defect=="missing":result["findings"].pop()
    elif defect=="duplicate":result["findings"][1]["check_id"]=result["findings"][0]["check_id"]
    elif defect=="foreign":result["findings"][0]["check_id"]="foreign-check"
    elif defect=="wrong_order":result["findings"].reverse()
    elif defect=="empty_refs":result["findings"][0]["source_refs"]=[]
    elif defect=="wrong_source":result["findings"][0]["source_refs"]=["s"]
    elif defect=="new_target":result["findings"][0]["atom_id"]="e1"
    elif defect=="original_reason":original["findings"][0]["reason"]="Edited previous judgment"
    elif defect=="extra":result["findings"].append({**result["findings"][0],"check_id":"already-reviewed-check"})
    elif defect=="hash":basis["original_report_sha256"]="0"*64
    else:basis["original_packet"]["review_packet"]["artifact"]["core_set"]["items"][0]["role"]="excluded"
    with pytest.raises((FrameworkError,ValueError)):
        completion.completion_result(original,result,basis)


def test_original_bad_source_binding_is_not_missing_check_authority(completion_factory):
    case=completion_factory(mutate=lambda body:body["findings"][0].update(source_refs=[]))
    with pytest.raises(FrameworkError):
        completion.completion_basis(case["db"].conn,case["origin"])


def grouped_report(body):
    body["findings"][0].update(atom_ids=["e1","e2","e3"],source_refs=["s"])


@pytest.mark.parametrize("negative",[False,True])
def test_grouped_missing_pairs_include_noncore_and_preserve_original_findings(completion_factory,negative):
    case=completion_factory(mutate=grouped_report)
    with pytest.raises(FrameworkError,match="corresponding source material"):
        contracts.validate_core_review(case["original_report"],case["packet"])
    basis=completion.completion_basis(case["db"].conn,case["origin"])
    assert [(x["criterion"],x["atom_id"]) for x in basis["missing_checks"]]==[
        ("source_semantics","e2"),("source_semantics","e3"),("unit_conditions","e2")]
    assert basis["missing_checks"][1]["proposed_role"]=="supporting"
    assert "ORIGINAL_REPORT_FINDING_" not in json.dumps(completion.model_packet(basis))
    combined=completion.completion_result(case["original_report"],supplement(basis,negative=negative),basis)
    assert combined["findings"][:5]==case["original_report"]["findings"]
    assert combined["verdict"]==("needs_revision" if negative else "accepted")
    contracts.validate_core_review(combined,case["packet"])
    # A positive grouped claim about a noncore atom cannot silently disappear.
    incomplete=deepcopy(combined);incomplete["findings"].pop(6)
    if negative:
        # A valid independent negative requires revision immediately. It never
        # grants acceptance for the remaining unchecked positive claims.
        assert contracts.validate_core_review(incomplete,case['packet']).verdict=='needs_revision'
    else:
        with pytest.raises(FrameworkError,match="corresponding source material"):
            contracts.validate_core_review(incomplete,case["packet"])


@pytest.mark.parametrize("atoms,refs",[
    (["e2"],["s"]),(["e2","e3"],["s"]),(["e1","e2"],[]),
    (["e1","e2"],["s","foreign-source"]),(["e1","foreign-atom"],["s"]),
])
def test_partial_group_never_hides_incorrect_source_binding(completion_factory,atoms,refs):
    if "foreign-atom" in atoms or "foreign-source" in refs:
        # Invalid references enter bounded correction. This fixture keeps
        # returning the same malformed report, so no scientific result passes.
        with pytest.raises(OutputIssue,match="exhausted"):
            completion_factory(mutate=lambda body:body["findings"][0].update(atom_ids=atoms,source_refs=refs))
        return
    case=completion_factory(mutate=lambda body:body["findings"][0].update(atom_ids=atoms,source_refs=refs))
    with pytest.raises(FrameworkError):
        completion.completion_basis(case["db"].conn,case["origin"])


def test_other_section_in_group_paper_does_not_establish_exact_pair(completion_factory):
    case=completion_factory(mutate=lambda body:body["findings"][0].update(
        atom_ids=["e1","e2"],source_refs=["s","s3"]))
    basis=completion.completion_basis(case["db"].conn,case["origin"])
    assert ("source_semantics","e2") in [(c["criterion"],c["atom_id"]) for c in basis["missing_checks"]]
    combined=completion.completion_result(case["original_report"],supplement(basis),basis)
    contracts.validate_core_review(combined,case["packet"])


def test_partial_group_cannot_use_another_papers_context(completion_case):
    material=deepcopy(completion_case["packet"]["review_packet"]["artifact"])
    material["sources"].append({"paper_id":"other-paper","source_ref":"other-source",
                                "sections":[{"section_id":"other-section"}]})
    report=deepcopy(completion_case["original_report"])
    report["findings"][0].update(atom_ids=["e1","e2"],source_refs=["s","other-section"])
    with pytest.raises(FrameworkError,match="corresponding source material"):
        contracts._core_review_source_coverage(material,contracts.CoreSetReview.model_validate(report).findings)
