"""Saved-source bibliographic references recover without another Review vote."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import semantic_failure
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical,digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.parser import FixtureParser
from edara.framework.p1b.models import WorkItem
from edara.framework.policy import source_review_reference_recovery as recovery,topic_core as core,research_rounds
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.entrypoints import start_job,finish_job
from tests.framework.test_core_source_selection import SourceHarness,source_review
from tests.framework.test_execution_operations import _raw
from tests.framework.test_fresh_source_processing import raw_input,start_fresh,admit,TEXT
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_bootstrap import factories
from tests.framework.test_policy_research_loop import ObservingPolicy,run_policy
from tests.framework.test_policy_run_requirements import choose
from tests.framework.test_research_rounds import research,policy_config,CAP
from tests.framework.test_retained_liabilities import liability_rows

WORK="2401.12345"


@pytest.fixture
def reference_factory(research,monkeypatch):
    db,service,contract=research
    used=False
    def create(verdict="accepted",*,target_version=None,header_work=WORK,header_version="v1",
               target_work=WORK,duplicate_selected=False,include_unselected_original=False,output_alias=None):
        nonlocal used
        assert not used
        used=True
        path,sha=raw_input(db)
        receipt=start_fresh(db,service,contract,sha)
        rid=receipt["round_id"]
        bootstrap(db.path.parent.parent,contract["payload"]["topic"],mode="fake",files=[path],
                  budget_microusd=CAP,round_id=rid,**factories([]))
        saved={}
        def parse(raw,config,workspace,**kwargs):
            header="arXiv:"+header_work+(header_version or "")+" [cs.LG] 1 Jan 2024"
            parsed=FixtureParser({raw:header+"\n\n"+TEXT}).parse(raw).model_dump(mode="json")
            parsed["structure"]={"fixture":True,"document":{"texts":[{"label":"page_header","orig":header,
                "text":header,"prov":[{"page_no":1}]}]}}
            key=hashlib.sha256(raw+json.dumps(parsed["parser"],sort_keys=True).encode()).hexdigest()
            cache=Path(workspace)/"parser-cache";cache.mkdir(parents=True,exist_ok=True)
            cached=cache/(key+".json");cached.write_text(json.dumps(parsed))
            saved.update(cache_path=cached,raw_path=path,payload=parsed)
            return TEXT
        monkeypatch.setattr("edara.framework.p1a.ingest._pdf_text",parse)
        admitted=admit(db,sha,round_id=rid,key="same-round-input")
        url="https://arxiv.org/pdf/"+target_work+(target_version or "")
        class Search:
            def search(self,query,*,max_results=None,exclude_title=None):
                values=[WorkItem(source="fixture",external_id="work-target",title="A bibliographic source",
                                 url=url,abstract="A technical approach with a declared condition.")]
                if duplicate_selected or include_unselected_original:
                    values.append(WorkItem(source="fixture",external_id="work-extra",title="Another bibliographic candidate",
                        url=url if duplicate_selected else "https://arxiv.org/pdf/"+WORK,
                        abstract="Another candidate kept in the original directory."))
                return values
        config={**policy_config(receipt),"processing_policy":research_rounds.FRESH_PROCESSING,
                "source_selection_policy":{"protocol":"topic-core-sources/v1","max_sources":12}}
        searched,_=run_policy(db,ObservingPolicy(choose),steps=1,scout_search=Search(),policy_config=config)
        assert searched["run_requirements"]["search_completed"]
        target=db.fetchone("SELECT hit_id FROM scout_hits WHERE external_id='work-target'")["hit_id"]
        alias="input-document:"+sha
        outputs=[];sends=[]
        async def send(prepared,profile):
            sends.append(prepared.request_fingerprint)
            return _raw(prepared,content=canonical(outputs[-1]),model=profile.model)
        monkeypatch.setenv("DEEPSEEK_API_KEY","offline-source-reference")
        monkeypatch.setattr("edara.framework.providers.live.send_raw",send)
        client=LiveModelClient(db,_profile(),budget_microusd=CAP,phase="topic_core")
        runtime=RuntimeService(db.conn)
        with execution_scope(db,kind="source-reference-fixture",config=config,budget_microusd=CAP) as execution:
            h=SourceHarness(db,service,service.current_contract(),receipt,client,outputs,{})
            h.selected_ids={target}
            if duplicate_selected:h.selected_ids.add(db.fetchone("SELECT hit_id FROM scout_hits WHERE external_id='work-extra'")["hit_id"])
            h.publish("paper_selection")
            draft=h.publish("core_sources_draft")
            packet=core.action_packet(db.conn,"core_sources_review",draft["record_id"])
            body=source_review(packet,verdict)
            for finding in body["findings"]:finding["candidate_ids"]=[output_alias or alias]
            outputs.append(body)
            original_job=start_job(db,kind=core.ROLES["core_sources_review"],phase="topic_core",
                payload={"operation":"core_sources_review","packet":packet})
            with job_scope(db,original_job):
                try:
                    returned=client.complete_json(core.SYSTEMS["core_sources_review"],canonical(packet),
                        job_id=original_job,kind=core.ROLES["core_sources_review"])
                except FrameworkError as error:
                    issue=error
                    op=client.last_call_id
                else:
                    op=client.last_call_id
                    with pytest.raises(FrameworkError) as failed:
                        core.record_output(db.conn,operation="core_sources_review",packet=packet,result=returned,
                                           job_id=original_job,call_id=op)
                    issue=semantic_failure(db,client,failed.value,"topic-core-consumer/v1")
                finish_job(db,original_job,status="failed",error=issue)
            runtime.finish(execution["execution_id"],"failed",error=issue)
        operation=OperationService(db.conn).get(op)
        return SimpleNamespace(db=db,packet=packet,operation_id=op,op=op,original_job=original_job,
            raw_id=operation["raw"]["raw_id"],request_hash=operation["request_hash"],raw_body=body,
            alias_id=alias,target_id=target,cache_path=saved["cache_path"],raw_path=path,
            round_id=rid,config=runtime.get_execution(execution["execution_id"])["config"],
            sends=sends,original_rows=liability_rows(db.conn,op),source_draft_id=draft["record_id"],
            original_execution_id=execution["execution_id"],paper_id=admitted["paper_id"])
    return create


@pytest.fixture
def reference_case(reference_factory):
    return reference_factory()


def reconcile(case):
    runtime=RuntimeService(case.db.conn)
    with execution_scope(case.db,kind="operation_reconciliation",source="cli",actor="fixture-user",
            config=case.config,budget_microusd=CAP):
        job=start_job(case.db,kind="operation_reconciliation",phase="execution_recovery",payload={
            "operation_id":case.operation_id,"expected_request_hash":case.request_hash,
            "evidence":{"kind":"saved_raw","raw_id":case.raw_id}})
        with job_scope(case.db,job):
            result=recovery.apply_recovery(case.db.conn,case.operation_id,job_id=job)
            finish_job(case.db,job,result=result)
        return result


def test_reference_interpretation_is_zero_send_preserves_verdict_and_history(reference_factory):
    verdict='accepted'
    case=reference_factory(verdict)
    db=case.db;budget=RuntimeService(db.conn).budget();calls=len(case.sends)
    changes=db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:preview=recovery.preview_recovery(db.conn,case.operation_id)
    finally:db.conn.execute("PRAGMA query_only=OFF")
    assert db.conn.total_changes==changes
    assert preview["source_reference_interpretation"]["version_not_established"]
    assert not preview["source_reference_interpretation"]["byte_equivalence"]
    assert len(preview["changes"])==4
    result=reconcile(case)
    assert result["existing_processing"]
    verified=recovery.verified_output(db.conn,case.operation_id)
    assert verified["result"]["verdict"]==verdict
    for old,new in zip(case.raw_body["findings"],verified["result"]["findings"]):
        assert new=={**old,"candidate_ids":[case.target_id]}
    assert verified["raw_result"]==case.raw_body
    after=liability_rows(db.conn,case.operation_id)
    for table,before in case.original_rows.items():
        assert after[table][:len(before)]==before
    assert RuntimeService(db.conn).budget()==budget and len(case.sends)==calls
    assert recovery.preview_recovery(db.conn,case.operation_id)==result
    assert reconcile(case)==result
    assert len(case.sends)==calls


@pytest.mark.parametrize('already_interpreted', [False, True])
def test_historical_negative_review_keeps_issued_receipt_but_needs_no_new_interpretation(reference_factory,monkeypatch,already_interpreted):
    from edara.framework.policy import topic_core_contracts as contracts
    validate=contracts.validate_core_sources_review
    def historical(raw,packet):
        result=validate(raw,packet)
        selected={i['candidate_id'] for i in packet['review_packet']['artifact']['core_sources']['items'] if i['role']=='core'}
        if any(not selected <= {i for f in result.findings if f.criterion==criterion for i in f.candidate_ids}
               for criterion in contracts.SOURCE_CRITERIA):
            raise FrameworkError('topic_core_contract_invalid',recovery.COVERAGE_ERROR)
        return result
    with monkeypatch.context() as old:
        old.setattr(contracts,'validate_core_sources_review',historical)
        case=reference_factory('needs_revision')
        if already_interpreted:reconcile(case)
    before=liability_rows(case.db.conn,case.op);budget=RuntimeService(case.db.conn).budget();sends=list(case.sends)
    if already_interpreted:
        receipt=recovery.verified_output(case.db.conn,case.op)
        assert receipt['result']['verdict']=='needs_revision'
        assert all(f['candidate_ids']==[case.target_id] for f in receipt['result']['findings'])
        assert receipt['raw_result']==case.raw_body
        assert recovery.preview_recovery(case.db.conn,case.op)['existing_processing']
    else:
        with pytest.raises(FrameworkError,match='valid source Review'):
            recovery.preview_recovery(case.db.conn,case.op)
        pending=core.unpublished_output(case.db.conn,'core_sources_review',case.packet)
        assert pending['model_calls_required']==0 and pending['result']==case.raw_body
    assert liability_rows(case.db.conn,case.op)==before
    assert RuntimeService(case.db.conn).budget()==budget and case.sends==sends


@pytest.mark.parametrize("change",["version","wrong_work"])
def test_conflicting_strong_identity_is_not_recovered(reference_factory,change):
    case=reference_factory(target_version="v2" if change=="version" else None,
        header_work="2401.99999" if change=="wrong_work" else WORK)
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(case.db.conn,case.operation_id)


@pytest.mark.parametrize("change",["missing_cache","title_only","not_page_one","raw_changed"])
def test_source_proof_cannot_be_inferred_from_title_or_unbound_material(reference_case,change):
    case=reference_case
    if change=="missing_cache":case.cache_path.unlink()
    elif change=="raw_changed":
        blob=case.db.path.parent/"blobs"/(case.alias_id.split(":")[1]+".pdf")
        blob.write_bytes(b"%PDF changed source")
    else:
        parsed=json.loads(case.cache_path.read_text())
        if change=="title_only":parsed["structure"]["document"]["texts"][0]["text"]="A bibliographic source"
        else:parsed["structure"]["document"]["texts"][0]["prov"]=[{"page_no":2}]
        case.cache_path.write_text(json.dumps(parsed))
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(case.db.conn,case.operation_id)


def test_applied_interpretation_rechecks_the_original_parser_artifact(reference_case):
    case=reference_case;reconcile(case)
    parsed=json.loads(case.cache_path.read_text());parsed["structure"]["unrelated_change"]="Changed after the proof"
    case.cache_path.write_text(json.dumps(parsed))
    with pytest.raises(FrameworkError):
        recovery.verified_output(case.db.conn,case.operation_id)


@pytest.mark.parametrize("case_kind",["ambiguous_selected","unselected_target","foreign_reference"])
def test_recovery_rejects_ambiguous_unselected_or_foreign_targets(reference_factory,case_kind):
    kwargs=({"duplicate_selected":True} if case_kind=="ambiguous_selected" else
            {"target_work":"2401.99999","include_unselected_original":True} if case_kind=="unselected_target" else
            {"output_alias":"candidate-outside-the-original-directory"})
    case=reference_factory(**kwargs)
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(case.db.conn,case.operation_id)
