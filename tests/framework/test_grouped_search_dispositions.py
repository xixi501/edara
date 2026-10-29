from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy.search_dispositions import directory, check, report_errors, PROTOCOL
from edara.framework.policy.offers import reference_catalog, PolicyOffer, offer_to_decision
from edara.framework.policy.action_contract import task_schema, INPUT_CONTRACT
from edara.framework.policy.selection_packet import selection_packet
from edara.framework.policy.run_requirements import completion
from tests.framework.test_policy_run_requirements import searched
from tests.framework.test_research_versions import research


def queries(count=40):
    return [{"job_id":f"query-{i:02}","original_search_job_id":f"original-{i}","query_key":f"key-{i}",
             "query":f"An actual fixture query {i}","response_hash":digest([i,"returned"]),
             "policy_step_id":"batch-1" if i<20 else "batch-2", "hit_ids":[f"hit-{i}"],
             "works":[{"title":f"A metadata result {i}","source":"fixture","url":f"https://example.invalid/{i}"}],
             "partial":True,"source_results":[{"source":"first","status":"done"},
                 {"source":"second","status":"failed","error_code":"http_error"}]} for i in range(count)]


def frozen_offer(searches):
    requirement={"required":True,"search_completed":True,"completed":False,"searches":searches,**directory(searches)}
    view={"run_requirements":requirement,"research":{"artifacts":[]},"offer_contract_version":INPUT_CONTRACT,
          "literature_hits":[{"hit_id":hit,"title":hit} for s in searches for hit in s['hit_ids']]}
    catalog=reference_catalog(view)
    fields=dict(action="conclude",operation="proposal_reviewed",catalog=catalog,input_contract_version=INPUT_CONTRACT,
                disposition_contract=PROTOCOL,parameters={"search_disposition_inputs":requirement['disposition_inputs']})
    offer=PolicyOffer(offer_id="offer-"+digest(fields),**fields,
        task_schema=task_schema("conclude","proposal_reviewed",None,None,catalog,input_contract=INPUT_CONTRACT,disposition_contract=PROTOCOL))
    return view,offer


def selection(offer, refs):
    return {"offer_id":offer.offer_id,"reason":"Deliver the reviewed design with explicit retained search results.",
        "research_task":{"scope":"Design only; not an empirical finding.","search_dispositions":[{
            "search_refs":refs,"outcome":"deferred","reason":"Keep these metadata results for later reading; the current design uses already admitted evidence.","source_refs":[]}]}}


def test_factual_groups_show_all_queries_and_failures_without_judging_relevance():
    original=queries();before=deepcopy(original);result=directory(original)
    assert original==before and len(result['query_groups'])==2
    assert result['disposition_coverage']['required_queries']==40
    assert result['disposition_coverage']['covered_queries']==0
    assert result['disposition_coverage']['remaining_queries']==40
    for group in result['query_groups']:
        assert group['partial'] and group['query_count']==20
        assert len(group['metadata_samples'])==6 and group['omitted_metadata_items']==14
        assert any(s['status']=='failed' for s in group['source_statuses'])
        assert 'outcome' not in group and 'reason' not in group


def test_one_explicit_group_reason_covers_40_queries_without_expanding_scientific_text():
    view,offer=frozen_offer(queries())
    groups=[alias for alias,v in offer.catalog.items() if v['kind']=='search_group']
    chosen=selection(offer,groups);original=deepcopy(chosen)
    compiled=offer_to_decision(offer,chosen)
    disposition=compiled.parameters['search_dispositions']
    assert len(disposition)==1 and len(disposition[0]['search_job_ids'])==40
    assert disposition[0]['reason']==chosen['research_task']['search_dispositions'][0]['reason']
    assert chosen==original
    assert report_errors(disposition,view['run_requirements']['disposition_inputs'])==[]
    packet=selection_packet([offer],view)
    assert all(g in packet['references'] for g in groups)
    assert all(len(packet['references'][g]['member_refs'])==20 for g in groups)
    assert packet['observation']['run_requirements']['disposition_coverage']['remaining_queries']==40
    assert len(packet['observation']['run_requirements']['searches'])==40


def test_partial_group_is_correctable_before_dispatch_and_not_implicitly_all():
    _,offer=frozen_offer(queries())
    groups=[alias for alias,v in offer.catalog.items() if v['kind']=='search_group']
    with pytest.raises(FrameworkError) as failure:
        offer_to_decision(offer,selection(offer,groups[:1]))
    diagnostic=failure.value.diagnostics['failures'][0]
    assert diagnostic['correctable'] and diagnostic['field_path']=='research_task.search_dispositions'
    missing=diagnostic['expected']['coverage_errors'][0]['missing_search_refs']
    assert len(missing)==20 and all(offer.catalog[x]['kind']=='search' for x in missing)
    with pytest.raises(FrameworkError):
        offer_to_decision(offer,selection(offer,['all']))


def test_group_member_bindings_change_when_results_change_and_old_choice_cannot_move():
    qs=queries();_,old=frozen_offer(qs);refs=[a for a,v in old.catalog.items() if v['kind']=='search_group'];chosen=selection(old,refs)
    qs[0]['response_hash']=digest('changed actual response');_,new=frozen_offer(qs)
    assert new.offer_id!=old.offer_id
    with pytest.raises(FrameworkError):offer_to_decision(new,chosen)


@pytest.mark.parametrize('outcome,sources,valid',[('no_hits',[],False),('sources_selected',['foreign'],False),
    ('sources_selected',['hit-0'],True),('deferred',[],True),('deferred',['hit-0'],False)])
def test_group_claims_are_checked_against_actual_member_results(outcome,sources,valid):
    qs=queries(2);value={'search_job_ids':[s['job_id'] for s in qs],'outcome':outcome,'reason':'Explicit fixture reason','source_ids':sources}
    if valid:
        accepted,covered=check(value,{s['job_id']:s for s in qs});assert len(covered)==2 and accepted['reason']==value['reason']
    else:
        with pytest.raises(ValueError):check(value,{s['job_id']:s for s in qs})


def test_group_and_single_overlap_do_not_double_count_and_new_query_stays_pending():
    qs=queries(2);group={'search_job_ids':[s['job_id'] for s in qs],'outcome':'deferred','reason':'Retain returned metadata for later reading'}
    single={'search_job_id':qs[0]['job_id'],'outcome':'no_useful_sources','reason':'The described scope does not need this result'}
    state=directory(qs,[group,single]);assert state['disposition_coverage']['covered_queries']==2
    state=directory(queries(3),[group,single]);assert state['disposition_coverage']['remaining_queries']==1


def test_proposed_group_without_real_policy_receipt_cannot_complete_requirement(searched):
    db,mandate=searched;original=completion(db.conn,mandate,mode='fake');queries_=original['searches']
    value={'search_job_ids':[s['job_id'] for s in queries_],'outcome':'no_hits','reason':'The returned responses were empty','source_ids':[]}
    before=db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    pending=completion(db.conn,mandate,mode='fake',dispositions=[value],job_id='invented')
    assert not pending['completed'] and 'search_disposition_unverified' in pending['blocking_reasons']
    assert pending['accepted_dispositions']==[] and db.conn.total_changes==before


def test_reporting_gap_can_be_corrected_without_reopening_a_scientific_stop(research):
    from edara.framework.policy.light import remember_rejection, rejected_conclusions
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.research.policy import LIGHT_POLICY
    db,service,contract=research
    service.apply_review_policy(service.review_policy_preview(),idempotency_key='group-light',
                               execution_context={'source':'test','actor':'fixture'})
    PolicyScienceService(db.conn).initialize()
    view={'review_policy_version':LIGHT_POLICY,'research':{'artifacts':[]},
          'run_requirements':{'search_completed':True,'searches':queries(),**directory(queries())}}
    for status,code in [('proposal_reviewed','run_requirements_incomplete'),('inconclusive','audit_reject')]:
        remember_rejection(db.conn,{'action':'conclude','review_policy_version':LIGHT_POLICY,
            'parameters':{'status':status}},view,code,step_id=status)
    result={r['operation']:r for r in rejected_conclusions(db.conn,view)}
    assert result['proposal_reviewed']['reporting_correction_required']
    assert not result['inconclusive'].get('reporting_correction_required')
    before=db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    assert rejected_conclusions(db.conn,view)==list(result.values())
    assert db.conn.total_changes==before
