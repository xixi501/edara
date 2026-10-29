"""Policy delegation reaches the real fixed-HTTP source and independent Critic path."""
import json

from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.atom_evidence import limits, need_state
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.runner import ScoutRunner
from tests.framework.test_atom_evidence_sources import _source, _target
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research


def test_atom_policy_round_fixed_http_replays_and_preserves_counterevidence(research, tmp_path, monkeypatch):
    db, _, contract = research
    quote = _source(db, mode='live')
    target = _target(db, max_sections=1)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'offline-fixture')
    sends = []

    async def send(prepared, configured):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sends.append(packet)
        if 'candidates' in packet and 'hit_id' in packet['candidates'][0]:
            result = {'assessments': [{'hit_id': item['hit_id'], 'relevant': item['external_id'] == '10.1000/direct',
                'reason': 'Direct atomic mechanism' if item['external_id'] == '10.1000/direct' else 'Topic overlap only',
                'limitations': []} for item in packet['candidates']]}
        elif 'sections' in packet:
            result = {'section_ids': ['other-2'], 'reason': 'This section measures the target mechanism'}
        elif 'section_text' in packet:
            result = {'atoms': [], 'statements': [{'claim': quote, 'quote': quote, 'metric': 'bounded response', 'conditions': ['changed threshold']}]}
        elif 'candidates' in packet:
            result = {'assessments': [{'evidence_id': e['evidence_id'], 'actual_relation': 'contradicts',
                'reason': 'The direction reverses within the stated condition', 'conditions': ['changed threshold'],
                'limitations': ['Independence not established']} for e in packet['candidates']]}
        else:
            assert packet['target_kind'] == 'cross_relation'
            result = {'verdict': 'accepted_with_limits', 'scores': {'support': 4, 'specificity': 4},
                'findings': [{'code': 'bounded', 'message': 'Only the measured condition is supported'}],
                'reason': 'The independent source quote justifies the relationship'}
        return _raw(prepared, content=json.dumps(result), model=configured.model)

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    works = [WorkItem(source='crossref', external_id=identity, title=title, authors='Fixture', year='2026',
        url='https://doi.org/'+identity, abstract=abstract) for identity, title, abstract in [
            ('10.1000/direct', 'Different domain threshold test', 'The bounded effect reverses at the measurement threshold.'),
            ('10.1000/background', 'Topic background', 'Only shared topic vocabulary; no mechanism measurement.')]]
    search = FakeSearchClient({'mechanism query': works})
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract['version_id'])
    client = LiveModelClient(db, profile, budget_microusd=1_000_000, phase='p2')
    dispatcher = Dispatcher(tmp_path, mode='live', scout_search=search, evidence_assessor=client,
        p2_clients={'cross': client, 'critic': client}, admission_mode='live',
        admission_model_config=profile.model_dump(mode='json'))
    config = {'mode': 'live', 'atom_evidence_limits': target['limits']}
    with execution_scope(db, kind='atom-policy-fixture', config=config, budget_microusd=1_000_000):
        parent = start_job(db, kind='policy_seek_evidence', phase='policy_dispatch', payload={'fixture': 'one'})
        with job_scope(db, parent):
            scout = ScoutRunner(tmp_path, search, mode='live', max_queries=1, max_results=5)
            try:
                found = scout.run(contract['payload']['topic'], ['mechanism query'], evidence_target=target)
            finally:
                scout.close()
            direct = next(h for h in found['literature_hits'] if h['external_id'] == '10.1000/direct')
            db.execute('UPDATE scout_hits SET admitted_paper_id=? WHERE hit_id=?', ('other', direct['hit_id']))
            db.conn.commit()
            command = {'action': 'seek_evidence', 'contract_version': contract['version_id'],
                'mandate_version': mandate['mandate_version'], 'budget_microusd': 1_000_000,
                'reason': 'Resolve a bounded atomic evidence need', 'problem_ids': [],
                'parameters': {'queries': ['mechanism query'], 'max_results': 5, 'evidence_target': target}}
            actions = ResearchActions(dispatcher, db)
            first = actions.dispatch(command)
            again = actions.dispatch(command)
            assert again == first
    assert len(search.queries) == 1
    assert len(sends) == 5
    assert all(p.get('evidence_target', p.get('artifact', {}).get('evidence_target')) == target for p in sends)
    assert len(first['reads']) == 1 and len(first['cards']) == 1
    assert first['cards'][0]['actual_relation'] == 'contradicts'
    assert first['cards'][0]['review_id'] and first['cards'][0]['independence'] == 'not_established'
    assert first['cards'][0]['measurement'] == 'bounded response'
    assert first['new_fact_count'] == 1 and first['support_gap_closed'] is False
    assert need_state(db.conn, target)['queries'] == 1
    assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == 5
    assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 5
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0


def test_atom_offers_continue_original_scope_and_disable_exhausted_need(research):
    from edara.framework.policy.atom_evidence import begin_round, finish_round
    from edara.framework.policy.offers import offers_from_view, compile_selection
    from edara.framework.policy.research_observation import snapshot
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    target = _target(db)
    with execution_scope(db, kind='atom-offer-fixture', config={'mode': 'fake', 'atom_evidence_limits': limits()}, budget_microusd=1000) as execution:
        view = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1000)
        offer = next(o for o in offers_from_view(view) if o.operation == 'atom_evidence' and o.parameters['identity'] == 'e1')
        task = {'queries': ['mechanism query'], 'max_results': 2, 'requested_need': 'support',
            'search_scope': target['search_scope'], 'problem_refs': [], 'expected_information': 'A bounded relation', 'approach': 'Read the original source'}
        compiled = compile_selection(offer, {'offer_id': offer.offer_id, 'reason': 'Follow the mechanism evidence', 'research_task': task})
        assert compiled.parameters['evidence_target'] == target
        from edara.framework.policy.validator import validate_research
        assert validate_research(compiled, view, remaining_microusd=1000) == []
        forged = compiled.model_copy(update={'parameters': {**compiled.parameters,
            'evidence_target': {**target, 'atom_sha256': '0'*64}}})
        assert 'atom evidence must bind the supplied exact atom and frozen limits' in validate_research(forged, view, remaining_microusd=1000)
        for n in range(2):
            begin_round(db.conn, target, 'empty-'+str(n), ['query '+str(n)])
            finish_round(db.conn, target, 'empty-'+str(n), {'cards': []})
        fresh = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1000)
        offered = [o for o in offers_from_view(fresh) if o.operation == 'atom_evidence' and o.parameters['identity'] == 'e1']
        prior = next(o for o in offered if o.parameters.get('evidence_target'))
        assert not prior.enabled and 'no_new_facts' in prior.blocking_reasons
        assert prior.task_schema['properties']['search_scope']['const'] == target['search_scope']
        new = next(o for o in offered if o.parameters.get('available_needs'))
        assert 'support' not in new.task_schema['properties']['requested_need']['enum']
