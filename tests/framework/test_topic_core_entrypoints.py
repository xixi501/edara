"""Observable menu and dispatch boundaries for the Topic-core-first workflow."""
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy import topic_core as core
from edara.framework.policy.atom_evidence import atom_binding, make_target, begin_round, DEFAULT_LIMITS
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.offers import offers_from_view
from tests.framework.test_topic_core_gate import harness, ATOMS, research


def test_no_atom_supplementation_before_core_freeze_at_write_boundary(harness):
    target=make_target(atom_binding(harness.db.conn,'e3'),'boundary','Test the actual stated source boundary',DEFAULT_LIMITS)
    with pytest.raises(FrameworkError) as error:
        begin_round(harness.db.conn,target,'must-not-start',['A targeted query'])
    assert error.value.code=='topic_core_set_required'
    assert harness.db.fetchone("SELECT 1 FROM sqlite_master WHERE name='policy_evidence_rounds'") is None


def test_one_of_three_ready_keeps_author_offer_blocked(harness):
    harness.portfolio()
    harness.publish('core_exploration','e3')
    view=snapshot(harness.db.conn,budget_microusd=1_000_000)
    assert view['topic_core']['counts']['required']==3
    assert view['topic_core']['counts']['reviewed']==1
    offers=offers_from_view(view)
    authors=[x for x in offers if x.action=='author_artifact' and x.artifact_kind=='idea']
    assert authors
    assert all(x.blocking_reasons for x in authors)
    assert all('topic_core' in json.dumps(x.model_dump()) for x in authors)


def test_independent_exploration_offers_identify_each_exact_core_to_policy(harness):
    from copy import deepcopy
    from edara.framework.policy.offers import compile_selection, OfferSelection
    from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
    from edara.framework.policy.validator import require_valid
    from edara.framework.policy.action_contract import decision_diagnostics
    harness.portfolio()
    view = snapshot(harness.db.conn, budget_microusd=1_000_000)
    ready = [o for o in offers_from_view(view) if o.enabled and o.operation == 'core_exploration']
    assert len(ready) == 3
    shown = set()
    for offer in ready:
        reference = offer.public()['target_ref']
        assert reference and offer.catalog[reference]['kind'] == 'evidence'
        target = offer.catalog[reference]['id']
        assert target == offer.parameters['core_target']
        decision = compile_selection(offer, OfferSelection(offer_id=offer.offer_id,
            reason='Assess this exact explored core independently.',
            research_task={'purpose': 'Evaluate the target-bound search, source and Critic receipts.'}))
        assert decision.parameters['core_target'] == target
        require_valid(decision, view, allow_new_version=False, remaining_microusd=1_000_000)
        # A display reference grants no other target or organizer operation.
        for changed in (
            decision.model_copy(update={'target': next(a for a in ATOMS if a != target)}),
            decision.model_copy(update={'target': 'p'}),
            decision.model_copy(update={'parameters': {**decision.parameters, 'core_operation': 'core_draft'}}),
        ):
            assert any(d['code'] == 'action_reference_invalid' and d['field_path'] == 'target'
                       for d in decision_diagnostics(changed, view))
        shown.add(target)
        # Historical offers did not contain generic identity. Their serialized
        # public packet remains unchanged; new display binding is not retroactive.
        old = offer.model_copy(update={'parameters': {k: v for k, v in offer.parameters.items() if k != 'identity'}})
        assert old.public()['target_ref'] is None
    assert shown == {'e1', 'e2', 'e3'}
    historical_view = deepcopy(view)
    for task in historical_view['topic_core']['operations']:
        task.pop('identity', None)
    historical = offers_from_view(historical_view)
    assert all(o.public()['target_ref'] is None for o in historical if o.operation == 'core_exploration')
    saved = {'user': json.dumps(selection_packet(historical, historical_view))}
    assert verify_saved_selection(saved, offers_from_view(historical_view), historical_view) == historical


def test_saved_rejected_core_is_revised_without_buying_another_vote(harness):
    draft=harness.portfolio(review=False)
    harness.publish('core_review',draft['record_id'],verdict='needs_revision')
    packet=core.action_packet(harness.db.conn,'core_draft')
    assert 'revision_context' in packet['review_packet']['artifact']
    harness.publish('core_draft')  # fixture intentionally returns the unchanged portfolio
    view=core.projection(harness.db.conn)
    assert not view['usable_for_idea']
    assert not any(x['operation'] in {'core_draft','core_review'} for x in view['operations'])
    newest=core.records(harness.db.conn,kind='core_draft')[-1]
    with pytest.raises(FrameworkError) as error:
        core.action_packet(harness.db.conn,'core_review',newest['record_id'])
    assert error.value.code=='topic_core_review_unchanged'


def test_unchanged_assessment_is_not_another_paid_offer(harness):
    harness.portfolio()
    harness.publish('core_exploration','e1',verdict='needs_more')
    view=core.projection(harness.db.conn)
    assert not any(x['operation']=='core_exploration' and x['target_id']=='e1' for x in view['operations'])
    assert view['members'][0]['state']=='needs_more'


def test_empty_or_unknown_trace_cannot_request_sufficiency_review(harness):
    harness.portfolio()
    harness.traces['e1'].update(queries=[],reads=[],facts=[],reviews=[],candidate_dispositions=[])
    harness.traces['e2']['unknown']=True
    view=core.projection(harness.db.conn)
    assert not any(x.get('target_id') in {'e1','e2'} for x in view['operations'])
    assert not view['usable_for_idea']


def test_new_round_reissues_ordinary_query_instead_of_inheriting_old_complete_cache(research):
    from edara.framework.policy import research_rounds
    from tests.framework.test_research_rounds import make_round_request, start_round, policy_config
    from tests.framework.test_policy_research_loop import run_policy, ObservingPolicy
    from tests.framework.test_policy_run_requirements import choose
    from tests.framework.test_policy_search_contract import RecordedSearch
    db,service,contract=research
    search=RecordedSearch()
    old,_=run_policy(db,ObservingPolicy(choose),steps=1,scout_search=search)
    assert len(search.requests)==1
    origin=db.fetchone('SELECT execution_id FROM policy_runs WHERE policy_run_id=?',(old['run_id'],))['execution_id']
    receipt=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract,predecessor=origin)))
    current,_=run_policy(db,ObservingPolicy(choose),steps=1,scout_search=search,policy_config=policy_config(receipt))
    assert len(search.requests)==2
    assert search.requests[0]==search.requests[1]
    assert current['run_requirements']['search_completed']
    assert all(research_rounds.job_in_round(db.conn,q['original_search_job_id'])
               for q in current['run_requirements']['searches'])


def test_direct_idea_author_cannot_send_with_only_one_explored_core(harness):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.execution.context import job_scope
    from tests.framework.test_policy_research_loop import TracingDispatcher
    harness.portfolio()
    harness.publish('core_exploration','e3')
    decision={'action':'author_artifact','artifact_kind':'idea','contract_version':harness.contract['version_id'],
              'reason':'Try to bypass the whole core requirement with one source.', 'evidence_refs':['e3'],
              'parent_versions':[], 'parameters':{'motivation':{'claim':'A prospective mechanism needs testing.',
                  'reason':'The explicit source boundary motivates this question.', 'rq_ids':['rq-1']}}}
    dispatcher=TracingDispatcher(harness.db.path.parent,mode='fake',p2_clients={'idea':harness.client})
    actions=ResearchActions(dispatcher,harness.db)
    job=start_job(harness.db,kind='policy_author_idea',phase='p2',payload={'decision':decision})
    before=harness.db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']
    with job_scope(harness.db,job), pytest.raises(FrameworkError) as error:
        actions._author_artifact(decision,job)
    assert error.value.code=='topic_core_not_ready'
    assert harness.db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']==before
    assert harness.db.fetchone('SELECT COUNT(*) n FROM research_versions')['n']==0
