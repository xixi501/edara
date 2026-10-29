"""Core stage ordering uses one observation and the shared action validator."""
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.action_contract import ACTION_CONTRACT,require_decision
from edara.framework.policy.offers import OfferSelection,offers_from_view,compile_selection
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy import search_obligations as obligations
from tests.framework.test_policy_offers import view as base_view
from tests.framework.test_topic_core_gate import harness,research


def reading_view(research,kind='hit'):
    view=base_view(research)
    view['mandate']['allowed_actions']=list(set(view['mandate']['allowed_actions'])|{'organize_evidence'})
    pending=[]
    if kind=='hit':
        view['literature_hits']=[{'hit_id':'required-hit','title':'Selected source'}]
        pending=[{'candidate_id':'required-hit','reason':'source_admission_required'}]
    elif kind=='upload':
        view['staged_documents']=[{'document_sha256':'document-hash','title':'Selected input','exists':True,'processed':False}]
        pending=[{'candidate_id':'input-document:document-hash','reason':'source_admission_required'}]
    else:
        view['source_states']=[{'paper_id':'required-paper','title':'Selected paper',
                              'sections':[{'section_id':'required-section','title':'Unread technical section','atomized':False}]}]
        pending=[{'paper_id':'required-paper','reason':'source_extraction_required'}]
    view['topic_core']={'protocol':obligations.CORE_PROTOCOL,'round_id':'fixture-round','stage':'source_reading',
        'core_set_id':None,'usable_for_idea':False,'blocking_reasons':['topic_source_reading_required'],
        'pending_sources':pending,'operations':[],
        'topic_search':{'completed':True,'status':'searched_with_results'}}
    return view


@pytest.mark.parametrize('kind',['hit','upload','section'])
def test_selected_reading_precedes_broad_search_or_generic_assessment(research,kind):
    view=reading_view(research,kind)
    offers=offers_from_view(view)
    for action in ['seek_evidence','assess_evidence']:
        offer=next(o for o in offers if o.action==action)
        assert not offer.enabled and 'topic_source_reading_required' in offer.blocking_reasons
        with pytest.raises(FrameworkError):
            compile_selection(offer,OfferSelection(offer_id=offer.offer_id,reason='Do not replace required reading',research_task={}))
        decision={'action_contract_version':ACTION_CONTRACT,'action':action,'problem_ids':[],
                  'evidence_refs':[e['evidence_id'] for e in view.get('evidence',[])],
                  'parameters':{'queries':['A different broad query'],'max_results':5}}
        with pytest.raises(FrameworkError) as error:
            require_decision(decision,view)
        assert 'topic_source_reading_required' in str(error.value)
    assert any(o.enabled and o.action=='admit_evidence' for o in offers)


@pytest.mark.parametrize('reason',['initial','no_hits','independent_revision','source_gap'])
def test_real_search_routes_remain_available(research,reason):
    view=reading_view(research)
    core=view['topic_core']
    if reason=='initial':
        core['stage']='topic_search';core['topic_search']={'completed':False,'status':'topic_search_required'}
    elif reason=='no_hits':core['topic_search']['status']='searched_no_hits'
    elif reason=='independent_revision':core['stage']='core_revision'
    else:core['pending_sources']=[]
    assert next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search').enabled


@pytest.mark.parametrize('stage,operation,blocker',[
    ('paper_selection','paper_selection','topic_paper_selection_required'),
    ('core_selection','core_draft','topic_core_set_required'),
    ('core_review','core_review','topic_core_review_required')])
def test_available_core_task_precedes_unrelated_search(research,stage,operation,blocker):
    view=reading_view(research);core=view['topic_core']
    core.update(stage=stage,pending_sources=[],blocking_reasons=[blocker],
                operations=[{'operation':operation,'summary':'Complete the exact current core stage'}])
    offers=offers_from_view(view)
    assert next(o for o in offers if o.action=='organize_evidence').enabled
    assert not next(o for o in offers if o.action=='seek_evidence' and o.operation=='search').enabled


def test_source_technical_wait_is_not_a_reason_for_broad_rescreening(research):
    view=reading_view(research);view['literature_hits'][0]['recovery_pending']=True
    search=next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search')
    assert not search.enabled and 'topic_source_recovery_required' in search.blocking_reasons
    assert not any(o.enabled and o.action=='admit_evidence' and o.parameters.get('hit_id')=='required-hit'
                   for o in offers_from_view(view))


def test_omitted_pending_source_requires_existing_directory_not_new_search(research):
    view=reading_view(research);view['literature_hits']=[]
    search=next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search')
    assert not search.enabled and 'topic_source_directory_required' in search.blocking_reasons


def test_pre_core_observation_does_not_activate_citation_atom_obligations(harness,monkeypatch):
    def forbidden(*args,**kwargs):
        raise AssertionError('No citation-atom closure is active before Core membership')
    with monkeypatch.context() as temporary:
        temporary.setattr(obligations,'required_atoms',forbidden)
        view=snapshot(harness.db.conn,budget_microusd=1_000_000)
    search=view['search_obligations']
    assert search['atoms']['status']=='not_active_before_core_review'
    assert search['atoms']['targets']==[] and 'atom_search_required' not in search['blocking_reasons']
    assert search['stage']=='paper_selection' and search['stage_guidance']
    basis=obligations.author_offer_basis(view)
    assert basis['blocking_reasons']==view['topic_core']['blocking_reasons']
    assert not basis['ready_evidence_ids']


def test_frozen_core_exploration_only_activates_its_members(harness):
    harness.portfolio()
    view=snapshot(harness.db.conn,budget_microusd=1_000_000)
    view['evidence'].append({'evidence_id':'supplementary-unit','claim':'A source unit is not a Core member'})
    view['evidence_bindings']['supplementary-unit']='admitted'
    search=obligations.observation_projection(harness.db.conn,view)
    members={item['atom_id'] for item in view['topic_core']['members']}
    assert {target['atom_id'] for target in search['atoms']['targets']}==members
    assert 'supplementary-unit' not in members and search['author_basis']['status']=='deferred_until_core_exploration'


@pytest.mark.parametrize('remaining', ['unreviewed', 'needs_more', 'technical_wait'])
def test_core_stage_targets_defer_qualified_cores_until_portfolio_ready(harness, remaining):
    from edara.framework.policy import topic_core
    from edara.framework.policy.atom_evidence import atom_binding
    from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
    from copy import deepcopy
    import json
    harness.portfolio()
    harness.publish('core_exploration', 'e1', verdict='sufficient')
    harness.publish('core_exploration', 'e2', verdict='gap')
    if remaining != 'unreviewed':
        harness.publish('core_exploration', 'e3', verdict=remaining)
    view = snapshot(harness.db.conn, budget_microusd=1_000_000)
    assert {t['atom_id'] for t in view['atom_evidence_targets']} == {'e3'}
    offers = offers_from_view(view)
    assert {o.parameters['identity'] for o in offers if o.operation == 'atom_evidence'} == {'e3'}
    assert view['topic_core']['counts']['reviewed'] == 2
    assert {m['atom_id'] for m in view['topic_core']['members']} == {'e1', 'e2', 'e3'}
    assert any(o.action == 'inspect' and o.parameters.get('identity') == 'e2' for o in offers)
    assert not view['topic_core']['usable_for_idea']
    # Only new snapshots scope the directory. Old paid selections retain their
    # frozen targets; the pure Offer builder has no new retroactive phase rule.
    historical = deepcopy(view)
    historical['atom_evidence_targets'].extend(atom_binding(harness.db.conn, a) for a in ['e1', 'e2'])
    old_offers = offers_from_view(historical)
    assert any(o.operation == 'atom_evidence' and o.parameters['identity'] == 'e2' for o in old_offers)
    saved = {'user': json.dumps(selection_packet(old_offers, historical))}
    assert verify_saved_selection(saved, offers_from_view(historical), historical) == old_offers
    # New evidence makes the qualified assessment stale and reopens its work.
    original = deepcopy(harness.traces['e2'])
    harness.traces['e2']['queries'].append({**original['queries'][0], 'query_ref':'new-query', 'job_id':'new-query'})
    changed = snapshot(harness.db.conn, budget_microusd=1_000_000)
    assert {t['atom_id'] for t in changed['atom_evidence_targets']} == {'e2', 'e3'}
    harness.traces['e2'] = original
    # A fresh receipt permits another independent assessment of e3.
    harness.traces['e3']['queries'].append({**harness.traces['e3']['queries'][0], 'query_ref':'new-e3', 'job_id':'new-e3'})
    harness.publish('core_exploration', 'e3', verdict='sufficient')
    ready = snapshot(harness.db.conn, budget_microusd=1_000_000)
    assert topic_core.require_ready(harness.db.conn)['usable_for_idea']
    assert {t['atom_id'] for t in ready['atom_evidence_targets']} == {'e1', 'e2', 'e3'}


def test_legacy_search_policy_does_not_acquire_core_stage_rules(research):
    view=reading_view(research);view['topic_core']['protocol']=obligations.PROTOCOL
    assert next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search').enabled



def test_followup_search_pending_cannot_reopen_broad_search_before_selected_reading(research):
    view=reading_view(research)
    view['topic_core']['topic_search']={'completed':False,'status':'topic_search_required'}
    search=next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search')
    assert not search.enabled and 'topic_source_reading_required' in search.blocking_reasons
    view['topic_core']['topic_search']={}
    assert not next(o for o in offers_from_view(view) if o.action=='seek_evidence' and o.operation=='search').enabled
