"""Author-first selection must respect source-atom readiness before dispatch."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import offers_from_view, compile_selection
from edara.framework.policy.research_observation import snapshot
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_search_obligations import enable, atom_search
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy, decision_for, selection_for, PacketAuthor
from tests.framework.test_search_obligations_workflow import (
    prepare_case, factory_for, SearchThenPlan, CONFIG, CAP, check_complete, _fixed_atom_http,
)


def searched(research):
    db, service, contract = enable(research)
    run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits())
    return db, service, contract


def author_choice(view, evidence_ids):
    paired = bool(view['candidates'])
    return decision_for(view, 'author_artifact', artifact_kind='idea', evidence_refs=evidence_ids,
        problem_ids=[p['problem_id'] for p in view['problems'] if p.get('family_id') == 'topic'],
        proposed_change='Form a prospective paired comparison.' if paired else 'Form a prospective reserve comparison.',
        parameters={'motivation': {'claim': 'The bounded observation motivates a prospective comparison.',
            'reason': 'The declared source leaves the comparison untested.',
            'rq_ids': view['research']['topic_contract']['payload']['required_rq_ids_by_stage']['idea']}})


def test_no_ready_basis_disables_author_but_retains_atom_search_and_inspection(research):
    db, _, _ = searched(research)
    view = snapshot(db.conn)
    offers = offers_from_view(view)
    author = next(o for o in offers if o.action == 'author_artifact' and o.operation == 'create')
    assert not author.enabled and 'atom_search_required' in author.blocking_reasons
    assert author.task_schema['properties']['evidence_refs']['items'] is False
    assert not any(x['kind'] == 'evidence' for x in author.catalog.values())
    assert any(o.enabled and o.operation == 'atom_evidence' for o in offers)
    assert {e['evidence_id'] for e in view['evidence']} == {'e1', 'e2'}
    assert view['search_obligations']['author_basis']['ready_evidence_ids'] == []


def test_ready_subset_reaches_actual_author_packet_despite_unrelated_unready_evidence(research):
    db, service, _ = searched(research)
    atom_search(db, 'e1')
    view = snapshot(db.conn)
    ready = view['search_obligations']['author_basis']
    assert ready['evidence']['e1']['ready'] and not ready['evidence']['e2']['ready']
    author = next(o for o in offers_from_view(view) if o.action == 'author_artifact' and o.operation == 'create')
    assert author.enabled
    assert {v['id'] for v in author.catalog.values() if v['kind'] == 'evidence'} == {'e1'}
    result, dispatcher = run_policy(db, ObservingPolicy(lambda v: author_choice(v, ['e1'])), steps=1,
                                   p2_clients={'idea': PacketAuthor(db)})
    assert [d['action'] for d in dispatcher.dispatched] == ['author_artifact'], result
    version = service.snapshot()['candidates'][0]
    assert {e['evidence_id'] for e in version['evidence']} == {'e1'}
    assert version['materials'][0]['payload']['evidence_ids'] == ['e1']
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_author_idea'")['n'] == 1
    assert not any(n['target']['atom_id'] == 'e2' for n in __import__('edara.framework.policy.atom_evidence', fromlist=['observation']).observation(db.conn))


def test_frozen_author_selection_rejects_an_unready_reference_before_dispatch(research):
    db, _, _ = searched(research)
    atom_search(db, 'e1')
    view = snapshot(db.conn); offers = [o.model_dump(mode='json') for o in offers_from_view(view)]
    selected = selection_for(offers, author_choice(view, ['e1']))
    author = next(o for o in offers if o['offer_id'] == selected.offer_id)
    unready_alias = next(k for o in offers if o['operation'] == 'atom_evidence'
                         for k, v in o['catalog'].items() if v['kind'] == 'evidence' and v['id'] == 'e2')
    forged = selected.model_copy(update={'research_task': {**selected.research_task, 'evidence_refs': [unready_alias]}})
    before = db.fetchone('SELECT COUNT(*) n FROM jobs')['n']
    with pytest.raises(FrameworkError): compile_selection(author, forged)
    assert db.fetchone('SELECT COUNT(*) n FROM jobs')['n'] == before


def test_fixed_version_dependencies_cannot_be_removed_by_selecting_a_ready_extra_reference(research):
    db, service, contract = searched(research)
    atom_search(db, 'e1')
    draft = service.create_version(idea_request(contract))  # g still binds e1 and e2.
    view = snapshot(db.conn)
    revise = next(o for o in offers_from_view(view) if o.action == 'author_artifact' and o.target_version == draft['version_id'] and o.operation == 'revise')
    assert not revise.enabled and 'atom_search_required' in revise.blocking_reasons
    assert revise.parameters['author_basis']['ready_evidence_ids'] == ['e1']


class AuthorFirst(SearchThenPlan):
    """An impatient model: prefers authoring to searching whenever permitted."""
    def __init__(self, db, **kwargs):
        super().__init__(db, **kwargs)
        self.blocked_author_preferences = 0
        self.authored_while_other_evidence_unready = 0

    def select(self, offers, observation, **kwargs):
        has_evidence = any(not v.startswith('unavailable:') for v in observation['evidence_bindings'].values())
        if has_evidence and len(observation['candidates']) < 2:
            author = next(o for o in offers if o['action'] == 'author_artifact' and o['operation'] == 'create' and o['artifact_kind'] == 'idea')
            if author['enabled']:
                ready = observation['search_obligations']['author_basis']
                allowed_atoms = {e['evidence_id'] for e in observation['evidence'] if e['kind'] == 'atom'}
                selected_ids = [identity for identity in ready['ready_evidence_ids'] if identity in allowed_atoms][:1]
                assert selected_ids
                if any(not e['ready'] for e in ready['evidence'].values()):
                    self.authored_while_other_evidence_unready += 1
                value = selection_for(offers, author_choice(observation, selected_ids))
                self.observations.append(deepcopy(observation));self.selections.append(value.model_dump(mode='json'))
                return value
            # The program, not an always-search-first fixture, prevents the skip.
            self.blocked_author_preferences += 1
            assert 'atom_search_required' in author['blocking_reasons']
        return super().select(offers, observation, **kwargs)


def test_author_first_policy_is_guided_to_atom_search_then_reaches_reviewed_plan(tmp_path, monkeypatch):
    trace=[];instances=[];profile=_fixed_atom_http(monkeypatch, trace)
    workspace=prepare_case(tmp_path/'author-first','author-first')
    config={**CONFIG, 'p2_model_config':profile.model_dump(mode='json'),
            'p2_critic_model_config':profile.model_dump(mode='json'),
            'supplement_admission_model_config':profile.model_dump(mode='json')}
    runtime=factory_for(profile,trace,instances)(workspace,config)
    policy=AuthorFirst(runtime.memory,trace=trace,case_id='author-first')
    runtime.policy=runtime.audit=policy;instances[-1]['policy']=policy
    try:
        result=PolicyLoop(workspace,policy,runtime.dispatcher,mode='fake',budget_microusd=CAP,
                          execute=True,audit_model=policy,config=config).run()
        assert result['status']=='plan_reviewed',result
        check_complete(workspace,instances)
        assert policy.blocked_author_preferences >= 1
        assert policy.authored_while_other_evidence_unready >= 1
        calls=runtime.dispatcher.dispatched
        first_atom=next(i for i,d in enumerate(calls) if d['action']=='seek_evidence' and d['parameters'].get('evidence_target'))
        first_author=next(i for i,d in enumerate(calls) if d['action']=='author_artifact')
        assert first_atom < first_author
        assert runtime.memory.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='policy_author_artifact' AND status IN ('failed','blocked')")['n']==0
    finally:runtime.close()
