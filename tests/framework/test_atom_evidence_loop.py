"""Policy delegation reaches the real fixed-HTTP source and independent Critic path."""
import json
import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError

from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1b.models import WorkItem
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.atom_evidence import limits, need_state
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.runner import ScoutRunner
from edara.framework.scout.sources import CrossrefClient
from tests.framework.test_atom_evidence_sources import _source, _target
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research
from tests.framework.test_scout_multi_transport import opener


@pytest.mark.parametrize('source_case', ['accepted', 'mixed', 'all_rejected', 'saved_source', 'saved_review',
    'abort_parser_config_required','abort_runtime_paused','abort_budget_exceeded','abort_outcome_unknown','abort_provider_http_error'])
def test_atom_policy_round_fixed_http_replays_and_preserves_counterevidence(research, tmp_path, monkeypatch, source_case):
    db, _, contract = research
    quote = _source(db, mode='live')
    caption = 'Figure 1. A comparison of the bounded response across conditions.'
    body = quote + '\n\n' + caption
    db.execute("UPDATE sections SET text=?,text_sha256=? WHERE section_id='other-2'",
               (body, hashlib.sha256(body.encode()).hexdigest()))
    db.conn.commit()
    quotes = [caption] if source_case == 'all_rejected' else [quote] if source_case == 'accepted' else [quote, caption]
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
            result = {'atoms': [], 'statements': [{'claim': text, 'quote': text, 'metric': 'bounded response',
                'conditions': ['changed threshold']} for text in quotes]}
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
    if source_case in {'saved_source', 'saved_review'}:
        from edara.framework.p2.agents import CrossLinker
        from edara.framework.p1b.agents import Critic
        from edara.framework.scout.admission import AdmissionRunner
        boundary, method = (CrossLinker, 'run_target') if source_case == 'saved_source' else (Critic, 'run_cross_edges')
        original_boundary = getattr(boundary, method)
        interrupted = []
        def interrupt_once(self, *args, **kwargs):
            if not interrupted:
                interrupted.append(True)
                if source_case == 'saved_review':
                    original_boundary(self, *args, **kwargs)
                raise FrameworkError('fixture_interruption', 'Interrupt after completed source/review publication')
            return original_boundary(self, *args, **kwargs)
        monkeypatch.setattr(boundary, method, interrupt_once)
        if source_case == 'saved_source':
            original_source = AdmissionRunner.run
            def old_producer(self, *args, **kwargs):
                result = original_source(self, *args, **kwargs)
                # Freeze a pre-projection source shape, as a previous producer did.
                result['evidence_ids'] = result.pop('extracted_evidence_ids')
                result.pop('evidence_projection')
                return result
            monkeypatch.setattr(AdmissionRunner, 'run', old_producer)
    works = [WorkItem(source='crossref', external_id=identity, title=title, authors='Fixture', year='2026',
        url='https://doi.org/'+identity, abstract=abstract) for identity, title, abstract in [
            ('10.1000/direct', 'Different domain threshold test', 'The bounded effect reverses at the measurement threshold.'),
            ('10.1000/background', 'Topic background', 'Only shared topic vocabulary; no mechanism measurement.')]]
    search_calls = []
    search = CrossrefClient(opener=opener({'status': 'ok', 'message': {'items': [
        {'DOI': item.external_id, 'title': [item.title], 'abstract': item.abstract, 'URL': item.url,
         'issued': {'date-parts': [[2026]]}} for item in works]}}, search_calls))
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
            # Exercise the ordinary exact-document lookup for an unbound hit.
            # Admission must publish the hit binding itself after section reads.
            document = tmp_path / 'existing-source.pdf'
            document.write_bytes(b'%PDF-1.4 fixed source bytes %%EOF')
            db.execute('UPDATE papers SET raw_sha256=? WHERE paper_id=?',
                       (hashlib.sha256(document.read_bytes()).hexdigest(), 'other'))
            db.conn.commit()
            dispatcher.supplement_document = document
            command = {'action': 'seek_evidence', 'contract_version': contract['version_id'],
                'mandate_version': mandate['mandate_version'], 'budget_microusd': 1_000_000,
                'reason': 'Resolve a bounded atomic evidence need', 'problem_ids': [],
                'parameters': {'queries': ['mechanism query'], 'max_results': 5, 'evidence_target': target}}
            actions = ResearchActions(dispatcher, db)
            if source_case.startswith('abort_'):
                from edara.framework.scout.admission import AdmissionRunner
                code=source_case.removeprefix('abort_')
                error=FrameworkError(code,'A non-source acquisition boundary must remain blocking')
                def fail(*args,**kwargs):raise error
                monkeypatch.setattr(AdmissionRunner,'run',fail)
                with pytest.raises(FrameworkError) as caught:actions.dispatch(command)
                assert caught.value is error and caught.value.code==code
                assert db.fetchone('SELECT status FROM policy_evidence_rounds')['status']=='running'
                assert db.fetchone('SELECT result_json FROM policy_evidence_reads')['result_json'] is None
                assert not db.fetchone("SELECT 1 FROM jobs WHERE kind='atom_evidence_source' AND status='done'")
                return
            history = {}
            saved_source = None
            if source_case in {'saved_source', 'saved_review'}:
                with pytest.raises(FrameworkError, match='Interrupt after'):
                    actions.dispatch(command)
                saved_source = dict(db.fetchone("SELECT job_id,result FROM jobs WHERE kind='atom_evidence_source' AND status='done'"))
                history = {table: [dict(row) for row in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]
                           for table in ('execution_raw_responses', 'execution_attempts', 'reviews')}
            first = actions.dispatch(command)
            if history:
                assert dict(db.fetchone('SELECT job_id,result FROM jobs WHERE job_id=?', (saved_source['job_id'],))) == saved_source
                for table, rows in history.items():
                    assert [dict(row) for row in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')][:len(rows)] == rows
            assert db.fetchone('SELECT admitted_paper_id FROM scout_hits WHERE hit_id=?',
                               (direct['hit_id'],))['admitted_paper_id'] == 'other'
            again = actions.dispatch(command)
            assert again == first
    assert len(search_calls) == 1
    expected_calls = 3 if source_case == 'all_rejected' else 5
    assert len(sends) == expected_calls
    assert all(p.get('evidence_target', p.get('artifact', {}).get('evidence_target')) == target for p in sends)
    assert len(first['reads']) == 1
    expected_facts = 0 if source_case == 'all_rejected' else 1
    assert len(first['cards']) == first['new_fact_count'] == expected_facts
    if expected_facts:
        assert first['cards'][0]['actual_relation'] == 'contradicts'
        assert first['cards'][0]['review_id'] and first['cards'][0]['independence'] == 'not_established'
        assert first['cards'][0]['measurement'] == 'bounded response'
    assert first['support_gap_closed'] is False
    assert need_state(db.conn, target)['scientific_sufficiency'] == 'not_determined'
    assert len(first['source_projections'][0]['excluded']) == (0 if source_case == 'accepted' else 1)
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='source_endpoints_projected'")['n'] == 1
    assert need_state(db.conn, target)['queries'] == 1
    assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == expected_calls
    assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == expected_calls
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
        assert prior.parameters['evidence_target']['search_scope'] == target['search_scope']
        assert 'search_scope' not in prior.task_schema['required']
        new = next(o for o in offered if o.parameters.get('available_needs'))
        assert 'support' not in new.task_schema['properties']['requested_need']['enum']


@pytest.mark.parametrize('changed', [None, 'target', 'reference', 'focus', 'research', 'progress_only', 'round_id', 'core_set_id'])
def test_atomic_continuation_uses_task_bindings(research, changed):
    from copy import deepcopy
    from edara.framework.policy.atom_evidence import begin_round, continuation
    db, _, _ = research
    target = _target(db)
    before = {'evidence_bindings': {'e1': target['atom_sha256'], 'explicit': 'same'},
              'focus': 'same-focus', 'research': {'snapshot_token': 'same-research'}, 'atom_evidence_needs': [],
              'topic_core': {'round_id':'round','core_set_id':'core'}, 'topic_core_material_signature':'before'}
    after = deepcopy(before)
    after['evidence_bindings']['nested-admission-output'] = 'new-source'
    after['topic_core_material_signature'] = 'unrelated core completed its independent assessment'
    after['atom_evidence_needs'] = [dict(need_id='another-need', target={}, rounds=1, queries=1, reads=1,
                                       stop_reason=None, pending_job_id='another-source-job')]
    if changed == 'target':after['evidence_bindings']['e1'] = 'changed'
    if changed == 'reference':after['evidence_bindings']['explicit'] = 'changed'
    if changed == 'focus':after['focus'] = 'changed'
    if changed in {'research', 'progress_only'}:after['research']['snapshot_token'] = 'changed'
    if changed == 'research':after['research']['topic_contract'] = {'version_id':'changed-contract'}
    if changed in {'round_id','core_set_id'}:after['topic_core'][changed] = 'changed'
    with execution_scope(db, kind='atomic-continuation', budget_microusd=0):
        parent = start_job(db, kind='policy_seek_evidence', phase='policy_dispatch', payload={})
        with job_scope(db, parent):
            child = start_job(db, kind='policy_seek_evidence', phase='policy_actions', payload={})
            begin_round(db.conn, target, child, ['frozen query'])
            decision = {'action': 'seek_evidence', 'evidence_refs': ['explicit'],
                        'parameters': {'evidence_target': target, 'queries': ['frozen query']}}
            assert continuation(db.conn, parent, decision, before, after) is (changed in {None, 'progress_only'})
