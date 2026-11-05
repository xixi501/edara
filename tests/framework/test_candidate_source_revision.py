"""An exhausted source search permits revision, never scientific acceptance."""
from copy import deepcopy

import pytest

from edara.framework.policy import research_scope, search_obligations
from edara.framework.policy.offers import offers_from_view, offer_to_decision
from tests.framework.test_policy_offers import view
from tests.framework.test_research_versions import research, idea_request


def exhausted(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    observation = view(research)
    observation['budget']['available_microusd'] = 100000
    identity = version['version_id']
    observation.update(search_recovery_protocol=search_obligations.SOURCE_RECOVERY,
        research_scope=research_scope.for_policy(None, search_obligations.CANDIDATE_PROTOCOL),
        pending_author_reviews=[{'version_id': identity, 'kind': 'idea', 'qualification': {
            'review_completed': False, 'review_bundle_id': None,
            'blocking_reasons': [{'code': 'atom_search_required'}],
            'search_obligations': {'atoms': {'targets': [{'atom_id': 'e2', 'atom_sha256': 'hash', 'completed': False}]}}}}],
        core_evidence_budget={'stage': {'queries': 120}, 'usage': {'e2': {
            'queries': 0, 'rounds': 0, 'evaluations': 0, 'latest_verdict': None}}},
        search_obligations={'author_basis': {'evidence': {'e1': {'search_completed': True},
                                                      'e2': {'search_completed': False}}}})
    return observation, identity


@pytest.mark.parametrize('boundary', ['stage', 'atom', 'rounds', 'statement', 'mechanism', 'evidence', 'combined'])
def test_menu_and_compiler_allow_revision_only_without_resetting_limits(research, boundary):
    observation, identity = exhausted(research)
    if boundary in {'atom', 'rounds'}:
        observation['core_evidence_budget']['stage']['queries'] = 8
        observation['core_evidence_budget']['usage']['e2'][{'atom': 'queries', 'rounds': 'rounds'}[boundary]] = 8 if boundary == 'atom' else 2
    if boundary in {'statement', 'mechanism', 'evidence', 'combined'}:
        qualification = observation['pending_author_reviews'][0]['qualification']
        qualification['blocking_reasons'] = [{'code': 'technical_basis_unbound'}]
        qualification['search_obligations']['atoms']['unbound'] = [boundary + ':source']
        if boundary == 'combined':
            qualification['blocking_reasons'].append({'code': 'atom_search_required'})
        else:
            observation['core_evidence_budget']['stage']['queries'] = 0
            qualification['search_obligations']['atoms']['targets'][0]['completed'] = True
    original = deepcopy(observation)
    recovery = search_obligations.source_revision(observation, identity)
    assert recovery['searched_evidence_ids'] == ['e1']
    assert not recovery['scientific_acceptance'] and not recovery['reset_search_allowance']
    offers = offers_from_view(observation)
    revision = next(o for o in offers if o.action == 'author_artifact' and o.operation == 'revise' and o.target_version == identity)
    assert revision.enabled, revision.blocking_reasons
    assert revision.parameters['source_recovery'] == recovery
    stop = next(o for o in offers if o.operation == 'inconclusive')
    assert not stop.enabled and 'candidate_source_revision_available' in stop.blocking_reasons
    task = {'problem_refs': [k for k, v in revision.catalog.items() if v['kind'] == 'problem'],
            'evidence_refs': [k for k, v in revision.catalog.items() if v['id'] == 'e1'],
            'change': 'Revise the prospective comparison within existing support.',
            'approach': 'Retain limitations and all required research questions.',
            'expected_information': 'A defensible draft for independent review.'}
    decision = offer_to_decision(revision, {'offer_id': revision.offer_id, 'reason': task['change'], 'research_task': task})
    assert decision.parameters['source_recovery'] == recovery
    assert observation == original


def test_old_source_recovery_observations_keep_their_original_query_only_contract(research):
    observation, identity = exhausted(research)
    observation['search_recovery_protocol'] = search_obligations.LEGACY_SOURCE_RECOVERY
    recovery = search_obligations.source_revision(observation, identity)
    assert recovery['protocol'] == 'candidate-source-revision/v1'
    qualification = observation['pending_author_reviews'][0]['qualification']
    qualification['blocking_reasons'] = [{'code': 'technical_basis_unbound'}]
    qualification['search_obligations']['atoms']['unbound'] = ['statement:source']
    assert search_obligations.source_revision(observation, identity) is None


def test_unbound_authored_draft_remains_observable_before_a_review_packet_exists(research):
    from tests.framework.test_search_obligations import enable
    from tests.framework.test_policy_run_requirements import NoHits, choose
    from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
    from tests.framework.test_author_review_routing import saved_author
    from edara.framework.policy.author_review import pending
    db, service, contract = enable(research)
    run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits())
    with db.transaction() as conn:
        conn.execute("UPDATE evidence SET kind='statement' WHERE evidence_id='e2'")
    version = service.create_version(idea_request(contract))
    saved_author(db, version)
    state = service.eligibility(version['version_id'])
    assert 'technical_basis_unbound' in {r['code'] for r in state['blocking_reasons']}
    before = db.conn.total_changes
    found = pending(db.conn, service)
    assert len(found) == 1 and found[0]['version_id'] == version['version_id']
    assert found[0]['review_binding'] is None and found[0]['qualification'] == state
    assert db.conn.total_changes == before


def test_settled_source_failure_allows_repair_without_an_already_searched_replacement(research):
    observation, identity = exhausted(research)
    observation['core_evidence_budget']['stage']['queries'] = 0
    observation['search_obligations']['author_basis']['evidence']['e1']['search_completed'] = False
    qualification = observation['pending_author_reviews'][0]['qualification']
    qualification['blocking_reasons'] = [{'code':'atom_search_technical_pending'}]
    failure = {'failure_id':'failed-source', 'side_effects':'recorded', 'next_action':'isolate_and_replan',
               'task':{'action':'seek_evidence'}, 'targets':['e2']}
    observation['task_failures'] = [failure]
    recovered = search_obligations.source_revision(observation, identity)
    assert recovered['searched_evidence_ids'] == []
    assert recovered['unavailable_dependencies'][0]['failure_id'] == 'failed-source'
    assert not recovered['scientific_acceptance']
    # An unresolved transport or billing outcome is never an exhausted source.
    failure['side_effects'] = 'unknown'
    assert search_obligations.source_revision(observation, identity) is None
    observation['search_recovery_protocol'] = search_obligations.LEGACY_SOURCE_RECOVERY
    assert search_obligations.source_revision(observation, identity) is None


@pytest.mark.parametrize('guard', ['historical', 'capacity', 'budget', 'budget_unknown', 'review_started',
    'review_done', 'technical', 'unknown', 'other_blocker', 'isolated', 'unbound_without_diagnosis'])
def test_recovery_preserves_review_integrity_and_existing_failure_boundaries(research, guard):
    observation, identity = exhausted(research)
    qualification = observation['pending_author_reviews'][0]['qualification']
    if guard == 'historical': observation.pop('search_recovery_protocol')
    elif guard == 'capacity': observation['core_evidence_budget']['stage']['queries'] = 0
    elif guard == 'budget': observation['budget']['available_microusd'] = 0
    elif guard == 'budget_unknown': observation['budget']['available_microusd'] = None
    elif guard == 'review_started': qualification['review_bundle_id'] = 'frozen-review'
    elif guard == 'review_done': qualification['review_completed'] = True
    elif guard == 'technical': observation['technical_pending'] = [{'version_id': identity}]
    elif guard == 'unknown': qualification['blocking_reasons'] = [{'code': 'atom_search_unknown'}]
    elif guard == 'other_blocker': qualification['blocking_reasons'].append({'code': 'source_invalid'})
    elif guard == 'unbound_without_diagnosis': qualification['blocking_reasons'] = [{'code': 'technical_basis_unbound'}]
    elif guard == 'isolated': observation['task_failures'] = [{'task': {'action': 'author_artifact',
        'operation': 'idea', 'targets': [identity]}, 'next_action': 'isolate_and_replan'}]
    assert search_obligations.source_revision(observation, identity) is None
    revision = next(o for o in offers_from_view(observation) if o.action == 'author_artifact'
        and o.operation == 'revise' and o.target_version == identity)
    assert not revision.enabled and 'author_review_required' in revision.blocking_reasons


def test_omitting_a_direct_reference_does_not_hide_its_gap_dependency(research):
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    revised = service.create_version(idea_request(contract, head=original['version_id'], key='revised',
        payload={**original['payload'], 'evidence_ids': ['e1'], 'prediction': 'A narrower prospective contrast.'}))
    # The retained motivation still depends on both sources; revision is not a
    # means of silently excluding inconvenient evidence from independent review.
    atoms, _ = search_obligations.required_atoms(db.conn, revised)
    assert {a['atom_id'] for a in atoms} == {'e1', 'e2'}
    assert not service.eligibility(revised['version_id'])['review_completed']


def test_dependency_paths_identify_retained_gap_and_upstream(research):
    db, service, contract = research
    parent = service.create_version(idea_request(contract))
    paths = search_obligations.dependency_paths(db.conn, {'dependencies':[{'version_id':parent['version_id']}]})
    assert any(p['source_ref']=='atom:e2' and p['owner_kind']=='gap' and 'upstream' in p['path'] for p in paths)
    assert any(p['owner_kind']=='version' and p['owner_id']==parent['version_id'] for p in paths)


def test_gap_repair_requires_explicit_motivation_in_schema_and_compiler(research):
    from tests.framework.test_offer_input_contract import _author_task, _selection
    from edara.framework.policy.offers import compile_selection
    from edara.framework.domain.contracts import FrameworkError
    observation, identity = exhausted(research)
    q = observation['pending_author_reviews'][0]['qualification']
    q['search_obligations']['dependency_paths'] = [{'source_ref':'atom:e2', 'owner_kind':'gap',
        'owner_id':'g', 'path':['version:'+identity,'gap:g','atom:e2']}]
    offer = next(o for o in offers_from_view(observation) if o.operation=='revise' and o.target_version==identity)
    assert 'motivation' in offer.task_schema['required']
    with pytest.raises(FrameworkError):
        compile_selection(offer, _selection(offer, _author_task(offer,motivation=False)))
    compiled = compile_selection(offer, _selection(offer, _author_task(offer)))
    assert compiled.parameters['motivation']['claim']


def test_preflight_rejects_child_rewrite_with_unbound_immutable_source(research):
    from edara.framework.domain.contracts import FrameworkError
    db, service, contract = research
    recovery = {'dependency_repairs':[{'source_ref':'evidence:absent','owner_kind':'gap',
        'owner_id':'g','path':['gap:g','evidence:absent']}]}
    packet = {'materials':[{'kind':'gap','id':'g','payload':{'evidence_ids':['absent']}}]}
    with pytest.raises(FrameworkError,match='responsible motivation'):
        search_obligations.require_repairable_owners(db.conn,packet,recovery)
    packet['materials'][0]={'kind':'gap','id':'new-g','payload':{'evidence_ids':['e1']}}
    search_obligations.require_repairable_owners(db.conn,packet,recovery)


def test_same_inherited_blocker_rejects_rewording_but_allows_replacement(research):
    from edara.framework.domain.contracts import FrameworkError
    db, service, contract=research
    parent=service.create_version(idea_request(contract))
    recovery={'unavailable_dependencies':[{'atom_id':'e2'}], 'dependency_repairs':[
        p for p in search_obligations.dependency_paths(db.conn,parent) if p['source_ref']=='atom:e2' and p['owner_kind']=='gap']}
    packet={'upstream':[{'version_id':parent['version_id']}]}
    for wording in ('Narrow the contrast.','Revise the proposed contrast again.'):
        with pytest.raises(FrameworkError) as error:
            search_obligations.require_repairable_owners(db.conn,{**packet,'change':wording},recovery)
        assert error.value.code=='revision_no_progress'
    search_obligations.require_repairable_owners(db.conn,{'materials':[
        {'kind':'gap','id':'replacement','payload':{'evidence_ids':['e1']}}]},recovery)
