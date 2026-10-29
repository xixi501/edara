"""Versioned atom history projection: bounded defaults, exact stored inspections."""
from copy import deepcopy
import json

import pytest

from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.policy.action_contract import INPUT_CONTRACT, require_decision
from edara.framework.policy.atom_evidence import begin_round, finish_round, limits, observation as atom_observation
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.observation_projection import atom_need_summary
from edara.framework.policy.offers import offers_from_view, OfferSelection, offer_to_decision
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.selection_packet import (
    CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, selection_packet, verify_saved_selection,
)
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_atom_evidence_sources import _target
from tests.framework.test_policy_selection_packet import _view
from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
from tests.framework.test_research_versions import research


def size(value):
    return len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())


def history_fixture(abstract_size=30000, *, current=True):
    target={'need_id':'need-test','atom_id':'atom-test','proposition':'A bounded prospective effect.',
            'conditions':['Only the measured condition.'],'limits':{'max_rounds':3}}
    work={'title':'A retrieved source','abstract':'metadata-body-'*abstract_size}
    query={'job_id':'stored-query','query':'bounded source mechanism','status':'partial','works':[work],
           'source_results':[{'source':'fixture','status':'done','works':[work]}],
           'deferred_works':[work],'hit_ids':['hit-test'],'transport_receipts':[{'body':'audit-wire-'*abstract_size}]}
    card={'evidence_id':'evidence-fixture','actual_relation':'contradicts','reason':'The source reverses the effect.',
          'conditions':['Changed threshold'],'measurement':'A bounded observable','limitations':['No independent replication'],
          'review_id':'review-test','review_verdict':'accepted_with_limits','independence':'not_established',
          'scientific_acceptance':False,'call_id':'call-test','job_id':'relation-job','quote':'source quote '*abstract_size}
    read={'status':'admitted','paper_id':'paper-fixture','evidence_ids':['evidence-fixture'],
          'selected_section_ids':['section-1'],'scientific_acceptance':False,'evidence_target':target,
          'slice':{'body':'full-source-'*abstract_size},
          'source_state':{'paper_id':'paper-fixture','parsed':True,'processed':True,'evidence_count':1,
            'sections':[{'section_id':'section-1','text':'full-section-'*abstract_size}],
            'processed_section_ids':['section-1'],'unprocessed_section_ids':[]}}
    body={'status':'done','protocol':'atom-evidence/v1','evidence_target':target,
          'search':{'status':'partial','queries':1,'hits':1,'literature_hits':[work],
                    'query_results':[query],'errors':[{'source':'unavailable','error_code':'source_unavailable'}]},
          'screen':{'assessments':[{'hit_id':'hit-test','relevant':True,'reason':'Direct comparison','limitations':[]}]},
          'reads':[read],'cards':[card],'new_fact_count':1,'search_outcome':'results_returned',
          'search_failures':[{'source':'unavailable','error_code':'source_unavailable'}],
          'acquisition_failures':[],'unread_source_refs':['unread-source'],
          'scientific_sufficiency':'not_determined','scientific_acceptance':False,'support_gap_closed':False}
    record={'job_id':'stored-round','ordinal':1,'status':'done','result':body}
    if not current:record['result_json']=json.dumps(body)
    need={'need_id':'need-test','target':target,'rounds':1,'queries':1,'reads':1,'consecutive_no_progress':0,
          'stop_reason':'round_limit','pending_job_id':None,'costs':{'settled_microusd':322488,'hold_microusd':771860,'unknown_microusd':771860},
          'scientific_sufficiency':'not_determined','support_gap_closed':False,'history':[record]}
    if current:need['history_format']='atom-evidence-history/v2'
    return need


def test_v5_size_does_not_grow_with_redundant_query_abstracts_and_raw_source_bodies():
    projected=[]
    for count in (100,30000):
        view=_view();view['offer_contract_version']=INPUT_CONTRACT
        view['atom_evidence_needs']=[history_fixture(count)]
        original=deepcopy(view)
        packet=selection_packet(offers_from_view(view),view)
        assert packet['packet_version']==PACKET_VERSION=='policy-selection-packet/v5'
        projected.append(size(packet))
        assert view==original
        summary=packet['observation']['atom_evidence_needs'][0]
        assert 'result_json' not in summary['history'][0]
        assert 'works' not in summary['history'][0]['result']['query_directory'][0]
        assert 'query_results' not in summary['history'][0]['result']['search']
        assert 'slice' not in summary['history'][0]['result']['reads'][0]
        assert 'sections' not in summary['history'][0]['result']['reads'][0]['source_state']
    assert abs(projected[1]-projected[0]) < 100
    assert projected[1] < 40000


def test_v5_keeps_counterevidence_limits_unknown_and_scientific_nonacceptance():
    original=history_fixture(100)
    value=atom_need_summary(original)
    for key in ('target','rounds','queries','reads','stop_reason','pending_job_id','costs','scientific_sufficiency','support_gap_closed'):
        assert value[key]==original[key]
    before=original['history'][0]['result'];after=value['history'][0]['result']
    assert after['search_failures']==before['search_failures']
    card=after['cards'][0]
    for key in ('actual_relation','reason','conditions','measurement','limitations','review_id','review_verdict',
                'independence','scientific_acceptance','call_id','job_id'):
        assert card[key]==before['cards'][0][key]
    assert card['scientific_acceptance'] is False and after['support_gap_closed'] is False
    assert after['reads'][0]['selected_section_ids']==['section-1']
    assert after['reads'][0]['scientific_acceptance'] is False
    assert after['evidence_target_ref']==original['need_id']
    assert after['reads'][0]['evidence_target_ref']==original['need_id']
    assert after['reads'][0]['source_state']['processed_section_ids_count']==1


def test_mismatched_historical_target_is_exposed_instead_of_silently_coalesced():
    need=history_fixture(2);need['history'][0]['result']['evidence_target']={**need['target'],'atom_id':'different'}
    result=atom_need_summary(need)['history'][0]['result']
    assert result['target_binding_mismatch'] is True
    assert result['evidence_target']['atom_id']=='different'


def test_v4_keeps_duplicate_historical_wire_and_replays_exactly():
    view=_view();view['offer_contract_version']=INPUT_CONTRACT
    view['atom_evidence_needs']=[history_fixture(100,current=False)]
    frozen=offers_from_view(view)
    old=selection_packet(frozen,view,version=CURRENT_TASK_PACKET_VERSION)
    assert old['packet_version']=='policy-selection-packet/v4'
    assert old['observation']['atom_evidence_needs']==view['atom_evidence_needs']
    saved={'user':json.dumps(old)};before=deepcopy(saved)
    verify_saved_selection(saved,frozen,view)
    assert saved==before
    changed=deepcopy(view);changed['atom_evidence_needs'][0]['costs']['unknown_microusd']=0
    from edara.framework.domain.contracts import FrameworkError
    with pytest.raises(FrameworkError):verify_saved_selection(saved,offers_from_view(changed),changed)


def test_atom_round_reference_compiles_dispatches_and_remains_latest_exact_inspection(research):
    db,_,contract=research;science=PolicyScienceService(db.conn);science.initialize();science.ensure_mandate(contract['version_id'])
    target=_target(db)
    with execution_scope(db,kind='stored-atom-round-fixture',config={'mode':'fake','atom_evidence_limits':limits()},budget_microusd=100_000) as execution:
        job=start_job(db,kind='policy_seek_evidence',phase='policy_actions',payload={'fixture':'stored full response'})
        with job_scope(db,job):
            query=start_job(db,kind='scout_query',phase='scout',payload={'fixture':'stored query'})
            finish_job(db,query,result={'works':[{'abstract':'complete-original-abstract'}],'hit_ids':[]})
        begin_round(db.conn,target,job,['fixture query'])
        body={'status':'done','protocol':'atom-evidence/v1','evidence_target':target,
              'search':{'query_results':[{'job_id':query,'works':[{'abstract':'complete-original-abstract'}],'hit_ids':[]}],
                        'literature_hits':[]},'reads':[],'cards':[],'search_outcome':'no_hits','scientific_acceptance':False}
        stored=finish_round(db.conn,target,job,body);finish_job(db,job,result=stored)
    original=db.fetchone('SELECT result_json FROM policy_evidence_rounds')['result_json']
    need=atom_observation(db.conn)[0]
    assert 'result_json' not in need['history'][0]
    assert need['history'][0]['result']==json.loads(original)
    view=snapshot(db.conn,execution_id=execution['execution_id'])
    offer=next(o for o in offers_from_view(view) if o.operation=='atom_history' and o.parameters['identity']==job)
    selected=OfferSelection(offer_id=offer.offer_id,reason='Read the original round record.',research_task={'purpose':'Read the complete original evidence history.'})
    decision=offer_to_decision(offer,selected)
    require_decision(decision.model_dump(mode='json'),view)
    result,dispatcher=run_policy(db,ObservingPolicy(lambda v:decision_for(v,'inspect',target=job)),steps=1)
    assert [d['action'] for d in dispatcher.dispatched]==['inspect'],result
    next_view=snapshot(db.conn);packet=selection_packet(offers_from_view(next_view),next_view)
    exact=packet['observation']['latest_inspection']
    assert exact['kind']=='job' and exact['item']['job_id']==job
    assert json.loads(exact['item']['result'])==stored
    assert db.fetchone('SELECT result_json FROM policy_evidence_rounds')['result_json']==original
    contract=contract_for_call('policy_selection',json.dumps(packet))
    assert contract.semantic_validator=='policy_selection/v1'
    assert contract.wire_version=='selection-catalog/v1'
