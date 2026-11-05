"""Two real Policy workers: atom evidence -> priority DFS -> preparation only.

Every runtime factory opens its model/Backend connection in the worker thread.
The HTTP model responses, source bytes and compute Backend are fixed fixtures.
"""
from __future__ import annotations

from copy import deepcopy
import json
import threading
import time

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.service import ExperimentService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.policy import research_tree as tree
from edara.framework.policy.atom_evidence import observation as atom_observation, limits as atom_limits
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import fake_reviewers
from edara.framework.scout.runner import ScoutRunner
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.experiment_fixture import JSONClient
from tests.framework.test_atom_evidence_sources import _source
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_preparation_loop import ReceiptBackend
from tests.framework.test_policy_research_loop import PacketAuthor, seed_design_problems
from tests.framework.test_research_dfs import idea
from tests.framework.test_research_dfs_loop import dfs_loop_fixture
from tests.framework.test_research_versions import research, approve


def _wait(predicate, *, timeout=90):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        threading.Event().wait(.05)
    raise AssertionError('Timed out waiting for the real worker state: ' + repr(last))


def _counts(db):
    tables = ('calls', 'execution_operations', 'execution_attempts', 'execution_effects', 'research_versions',
              'research_review_bundles', 'policy_evidence_rounds', 'policy_research_tree_events', 'execution_state')
    return {table:db.fetchone('SELECT COUNT(*) n FROM ' + table)['n'] for table in tables
            if db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))}


def _idea_only_fixture(research_state, template):
    """Reuse the preparation response recipes, while authoring all later stages."""
    db, service, contract = research_state
    service.apply_review_policy(service.review_policy_preview(policy_version='research-stage/light-plan-v1', author_review_routing='author-review/v1'),
        idempotency_key='combined-light', execution_context={'source':'test','actor':'fixture'})
    first, sibling = idea(service, contract, 'preferred-idea'), idea(service, contract, 'unexplored-idea')
    approve(db, service, first)
    rejected = idea(service, contract, 'first-priority-rejected')
    approve(db, service, rejected, overrides={'alignment':'misaligned'})
    science = seed_design_problems(db, service, contract, first)
    ExperimentService(db.conn).initialize()
    # The shared fixture hypotheses are deterministic; only their workspace,
    # execution, ownership, accounting and source operations are independent.
    assert first['version_id']==template['first']['version_id'] and sibling['version_id']==template['sibling']['version_id']
    class Designer(type(template['designer'])):
        def response(self, packet):
            value = super().response(packet)
            value['proposal_version_id'] = next(p['version_id'] for p in packet['upstream'] if p['kind']=='proposal')
            return value
    downloads = []
    transport = httpx.MockTransport(lambda request: (downloads.append(str(request.url)) or httpx.Response(200,content=b'fixed synthetic material')))
    return {**template, 'db':db, 'service':service, 'science':science, 'config':deepcopy(template['config']),
            'designer':Designer(db), 'downloads':downloads, 'transport':transport, 'first':first, 'sibling':sibling}


class EvidenceThenDFS:
    def __init__(self, db, delegate, *, entry_id, trace, first_pair, wait_once):
        self.db, self.delegate, self.entry_id = db, delegate, entry_id
        self.trace, self.first_pair, self.wait_once = trace, first_pair, wait_once
        self.entered = False

    def select(self, offers, observation, **kwargs):
        if not self.entered:
            self.entered = True
            self.trace.append({'entry_id':self.entry_id, 'event':'policy_started', 'time':time.monotonic()})
            # A second Topic must actually reach Policy, not merely be queued.
            if self.first_pair:
                self.first_pair.wait(timeout=30)
        needs = atom_observation(self.db.conn)
        if not needs:
            offer = next(o for o in offers if o['enabled'] and o['operation']=='atom_evidence'
                         and o['parameters'].get('identity')=='e1' and 'support' in o['parameters'].get('available_needs', []))
            return OfferSelection(offer_id=offer['offer_id'], reason='Resolve the target mechanism before choosing a scientific route.',
                research_task={'problem_refs':[], 'queries':['mechanism query'], 'max_results':5,
                    'requested_need':'support', 'search_scope':'Test the stated mechanism across domains',
                    'approach':'Read the original measurement and independently review its actual relation.',
                    'expected_information':'Bounded support, counterevidence or an unresolved relation.'})
        assert needs[0]['rounds']==1 and needs[0]['pending_job_id'] is None
        if self.wait_once and not observation.get('responses'):
            offer = next(o for o in offers if o['enabled'] and o['action']=='request_user_input')
            return OfferSelection(offer_id=offer['offer_id'], reason='This Topic awaits its explicit fixture resource response.',
                research_task={'question':'Confirm that the declared fixed resource is available.', 'status':'needs_resources',
                    'options':['Fixed resource is available'], 'independent_work_remaining':False})
        forward = next((o for o in offers if o['enabled'] and o['action']=='author_artifact'
                        and o['operation']=='create' and o['artifact_kind'] in {'method','proposal'}), None)
        if forward:
            problems = {p['problem_id'] for p in observation['problems'] if p.get('stage')==forward['artifact_kind']
                        and p.get('family_id')==forward['family_id']}
            return OfferSelection(offer_id=forward['offer_id'], reason='Author the next exact scientific stage on the active path.',
                research_task={'problem_refs':[k for k,v in forward['catalog'].items() if v['kind']=='problem' and v['id'] in problems],
                    'evidence_refs':[k for k,v in forward['catalog'].items() if v['kind']=='evidence'],
                    'change':'Develop the next prospective stage using the newly assessed source evidence.',
                    'approach':'Preserve the exact parent and its independent Review.',
                    'expected_information':'An independently reviewed source-bound scientific design.'})
        return self.delegate.select(offers, observation, **kwargs)

    def audit(self, *args, **kwargs):
        return self.delegate.audit(*args, **kwargs)


def _fixed_atom_http(monkeypatch, trace):
    quote = 'The bounded effect reverses when the observation threshold changes.'
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'offline-fixture')

    async def send(prepared, configured):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        trace.append({'event':'atom_http', 'thread':threading.current_thread().name, 'time':time.monotonic(), 'packet':packet})
        if 'candidates' in packet and packet['candidates'] and 'hit_id' in packet['candidates'][0]:
            value = {'assessments':[{'hit_id':h['hit_id'], 'relevant':h['external_id']=='10.1000/direct',
                'reason':'The mechanism is directly measured' if h['external_id']=='10.1000/direct' else 'Topic words alone do not measure the mechanism',
                'limitations':[]} for h in packet['candidates']]}
        elif 'sections' in packet:
            value = {'section_ids':['other-2'], 'reason':'This section measures the target mechanism'}
        elif 'section_text' in packet:
            value = {'atoms':[], 'statements':[{'claim':quote, 'quote':quote, 'metric':'bounded response','conditions':['changed threshold']}]}
        elif 'candidates' in packet:
            value = {'assessments':[{'evidence_id':e['evidence_id'], 'actual_relation':'contradicts',
                'reason':'The measured direction reverses under the bounded condition', 'conditions':['changed threshold'],
                'limitations':['Independent replication is not established']} for e in packet['candidates']]}
        elif packet.get('protocol') == 'cross-relation-review-batch/v1':
            assert all(p['target_kind']=='cross_relation' for p in packet['items'].values())
            value={'assessments':{key:{'verdict':'accepted_with_limits','scores':{},
                'findings':[], 'reason':'The source supports a bounded relation'} for key in packet['items']}}
        else:
            assert packet['target_kind']=='cross_relation'
            value = {'verdict':'accepted_with_limits', 'scores':{'support':4,'specificity':4},
                'findings':[{'code':'bounded','message':'Only the measured condition is supported'}],
                'reason':'The exact source quote supports the counterevidence relation'}
        return _raw(prepared, content=json.dumps(value), model=configured.model)

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    original = ScoutRunner.run

    def source_binding(runner, *args, **kwargs):
        result = original(runner, *args, **kwargs)
        if kwargs.get('evidence_target'):
            for hit in result.get('literature_hits', []):
                if hit['external_id']=='10.1000/direct':
                    runner.db.execute('UPDATE scout_hits SET admitted_paper_id=? WHERE hit_id=?', ('other',hit['hit_id']))
            runner.db.conn.commit()
        return result

    monkeypatch.setattr(ScoutRunner, 'run', source_binding)
    return profile


def _runtime_factory(fixtures, profile, trace, instances):
    pair = threading.Barrier(2)
    seen = set()
    lock = threading.Lock()
    works = [WorkItem(source='crossref', external_id=identity, title=title, authors='Fixture', year='2026',
        url='https://doi.org/' + identity, abstract=abstract) for identity,title,abstract in [
            ('10.1000/direct','Different domain threshold test','The bounded effect reverses at the measurement threshold.'),
            ('10.1000/background','Topic background','Shared topic vocabulary without the target mechanism.')]]

    def factory(workspace, config):
        entry_id = workspace.name
        f = fixtures[entry_id]
        db = Database(workspace / 'research.db')
        with lock:
            first = entry_id not in seen
            seen.add(entry_id)
        delegate = type(f['policy'])(lambda _:None)
        policy = EvidenceThenDFS(db, delegate, entry_id=entry_id, trace=trace,
            first_pair=pair if first else None, wait_once=entry_id=='topic-wait')
        designer = type(f['designer'])(db)
        clients = {name:(designer if name=='experiment_plan' else JSONClient(db, old.value)) for name,old in f['clients'].items()}
        backend = ReceiptBackend(db.conn)
        assessor = LiveModelClient(db, profile, budget_microusd=config['budget_microusd'], phase='p2')
        search = FakeSearchClient({'mechanism query':works})
        dispatcher = Dispatcher(workspace, mode='fake', experiment_clients=clients, reviewers=fake_reviewers(db),
            experiment_backend=backend, experiment_transport=f['transport'], scout_search=search,
            evidence_assessor=assessor, p2_clients={'cross':assessor,'critic':assessor,'method':PacketAuthor(db)},
            p3_editor=PacketAuthor(db),
            admission_mode='fake', admission_model_config=profile.model_dump(mode='json'))
        instances.append({'entry_id':entry_id,'thread':threading.get_ident(),'db':db,'policy':policy,
                          'clients':clients,'backend':backend,'search':search})
        return Runtime(policy, policy, dispatcher, memory=db, config=config)

    return factory


def test_two_topic_batch_atom_dfs_wait_resume_and_first_ready_are_one_offline_chain(tmp_path, monkeypatch):
    # Imported here so this independent fixture can be prepared while the batch
    # implementation is still being integrated by its owning agent.
    from edara.framework.execution.batch import BatchService

    started = time.monotonic(); fixtures, generators, trace, instances = {}, [], [], []
    profile = _fixed_atom_http(monkeypatch, trace)
    for entry_id in ('topic-wait','topic-independent'):
        workspace = tmp_path / entry_id
        workspace.mkdir()
        generator = research.__wrapped__(workspace)
        generators.append(generator)
        research_state = next(generator)
        f = (dfs_loop_fixture(research_state, monkeypatch, blocked_first=True) if entry_id=='topic-wait' else
             _idea_only_fixture(research_state, fixtures['topic-wait']))
        _source(f['db'], mode='fake')
        f['config'].update(budget_microusd=100_000, atom_evidence_limits=atom_limits({'max_sections':1}),
            p2_model_config=profile.model_dump(mode='json'), p2_critic_model_config=profile.model_dump(mode='json'),
            supplement_admission_model_config=profile.model_dump(mode='json'))
        f['original_reviews'] = [dict(r) for r in f['db'].fetchall('SELECT * FROM research_review_bundles ORDER BY rowid')]
        f['initial_version_kinds'] = [r['kind'] for r in f['db'].fetchall('SELECT kind FROM research_versions')]
        fixtures[entry_id] = f
    manager = PolicyWorkerManager(runtime_factory=_runtime_factory(fixtures, profile, trace, instances))
    registry = tmp_path / 'batch-registry.db'
    batch = BatchService(registry, worker_manager=manager)
    manifest = {'batch_id':'evidence-dfs-batch-fixture','authorized_total_microusd':200_000,'max_active_topics':2,
        'entries':[{'entry_id':entry_id,'workspace':str(f['db'].path.parent),'allocation_microusd':100_000,'config':f['config']}
                   for entry_id,f in fixtures.items()],
        'accounts':[{'account_id':profile.account_id,'base_url':profile.base_url,
                     'credential_env':profile.credential_env,'capacity':2}],
        'resources':[{'resource_id':'fixture-engine','kind':'engine','identity':'unix:///fixture.sock','capacity':2},
                     {'resource_id':'fixture-build','kind':'build','identity':'unix:///fixture.sock#build','capacity':2}]}
    try:
        created = batch.create(manifest, idempotency_key='create-combined')
        assert batch.create(manifest, idempotency_key='create-combined')['batch_id'] == created['batch_id']
        original_start, lost_receipt = manager.start, []
        def start_with_lost_receipt(workspace, config, *, idempotency_key):
            result = original_start(workspace, config, idempotency_key=idempotency_key)
            if workspace.name=='topic-wait' and not lost_receipt:
                lost_receipt.append(result)
                raise FrameworkError('fixture_receipt_lost', 'The original execution started before the scheduler lost its receipt')
            return result
        monkeypatch.setattr(manager, 'start', start_with_lost_receipt)
        try:
            batch.tick(manifest['batch_id'])
        except FrameworkError as error:
            assert error.code=='fixture_receipt_lost'
        batch = BatchService(registry, worker_manager=manager)
        batch.tick(manifest['batch_id'])

        def independent_ready():
            result = batch.snapshot(manifest['batch_id'])
            entries = {entry['entry_id']:entry for entry in result['entries']}
            for entry_id,f in fixtures.items():
                if f['db'].fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy_runs'"):
                    run = f['db'].fetchone('SELECT status,error FROM policy_runs ORDER BY rowid DESC LIMIT 1')
                    assert not run or run['status'] not in {'output_blocked','dispatch_failed','invalid_decision','audit_failed','technical_blocked'}, (entry_id,dict(run),entries[entry_id])
            ready = tree.view(fixtures['topic-independent']['db'].conn)
            requests = PolicyScienceService(fixtures['topic-wait']['db'].conn).observation()['requests']
            return result if ready.get('status')=='preparation_ready' and requests else None

        waiting = _wait(independent_ready)
        waiting_entry = next(e for e in waiting['entries'] if e['entry_id']=='topic-wait')
        independent_entry = next(e for e in waiting['entries'] if e['entry_id']=='topic-independent')
        execution_ids = {e['entry_id']:e['execution_id'] for e in waiting['entries']}
        assert execution_ids['topic-wait']==lost_receipt[0]['execution_id']
        starts = [e for e in trace if e['event']=='policy_started']
        assert {e['entry_id'] for e in starts} == set(fixtures)
        assert len({item['thread'] for item in instances[:2]}) == 2
        assert tree.view(fixtures['topic-wait']['db'].conn)['status'] != 'preparation_ready'
        saved_independent = _counts(fixtures['topic-independent']['db'])
        wait_db = fixtures['topic-wait']['db']
        science = PolicyScienceService(wait_db.conn)
        request = next(r for r in science.observation()['requests'] if not r['answered'])
        science.respond(request['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
            idempotency_key='fixed-resource-response', answer={'message':'The fixed test resource is now available.'})
        # Recreate the scheduler from the same persistent manifest, then resume
        # only the original waiting execution; no fresh Topic allocation.
        batch = BatchService(registry, worker_manager=manager)
        batch.control(manifest['batch_id'], 'topic-wait', 'resume', idempotency_key='resume-original', reason='Use the supplied fixed resource')
        batch.tick(manifest['batch_id'])
        final = _wait(lambda: batch.snapshot(manifest['batch_id']) if all(tree.view(f['db'].conn).get('status')=='preparation_ready' for f in fixtures.values()) else None)
        assert {e['entry_id']:e['execution_id'] for e in final['entries']} == execution_ids
        assert _counts(fixtures['topic-independent']['db']) == saved_independent
        totals = {}
        for entry_id,f in fixtures.items():
            state, needs = tree.view(f['db'].conn), atom_observation(f['db'].conn)
            assert state['status']=='preparation_ready'
            assert next(b for b in state['branches'] if b['artifact_id']=='first-priority-rejected')['state']=='abandoned'
            assert next(b for b in state['branches'] if b['artifact_id']==f['sibling']['artifact_id'])['state']=='unexplored'
            assert len(needs)==1 and needs[0]['rounds']==1 and needs[0]['queries']==1
            result = needs[0]['history'][0]['result']
            assert result['cards'][0]['actual_relation']=='contradicts' and result['cards'][0]['review_id']
            assert result['new_fact_count']==1 and result['support_gap_closed'] is False
            assert [dict(f['db'].fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?',(r['bundle_id'],))) for r in f['original_reviews']] == f['original_reviews']
            assert not f['db'].fetchone("SELECT 1 FROM execution_attempts WHERE number>1")
            assert len(f['downloads'])==1
            if entry_id=='topic-independent':
                assert set(f['initial_version_kinds'])=={'idea'}
                authored = [json.loads(r['decision_json'])['artifact_kind'] for r in f['db'].fetchall(
                    "SELECT decision_json FROM policy_steps WHERE action='author_artifact' AND status IN ('done','done_recovered') ORDER BY step")]
                assert authored==['method','proposal','experiment_plan']
                final_plan = f['service'].get_version(state['final_version_id'])
                assert any(e['paper_id']=='other' for e in final_plan['evidence'])
            totals[entry_id] = {'counts':_counts(f['db']), 'budget':RuntimeService(f['db'].conn).budget(), 'atom_costs':needs[0]['costs']}
            assert totals[entry_id]['budget']['limit_microusd']==100_000
        assert sum(e['event']=='atom_http' for e in trace)==6
        assert sum(e.get('packet',{}).get('protocol')=='cross-relation-review-batch/v1' for e in trace)==2
        assert len(instances)==3  # Two initial workers and one explicit original-execution resume.
        assert all(r['task_kind']!='experiment' for instance in instances for r in instance['backend'].requests)
        before = {entry_id:_counts(f['db']) for entry_id,f in fixtures.items()}
        batch.tick(manifest['batch_id'])
        assert {entry_id:_counts(f['db']) for entry_id,f in fixtures.items()} == before
        print(json.dumps({'elapsed_seconds':time.monotonic()-started,'topics':totals,'subject_calls':0,
                          'fixed_http_model_calls':6,'source_downloads':2,'repeated_work':0,'worker_starts':len(instances)}))
    finally:
        if registry.is_file():
            for entry_id in fixtures:
                try:
                    state = next(e for e in batch.snapshot(manifest['batch_id'])['entries'] if e['entry_id']==entry_id)
                    if state['status'] not in {'preparation_ready','completed','inconclusive','failed','stopped'}:
                        batch.control(manifest['batch_id'], entry_id, 'stop', idempotency_key='fixture-cleanup-' + entry_id,
                                      reason='Stop incomplete isolated fixture workers before removing HTTP mocks')
                except FrameworkError:
                    pass
        for thread in list(manager.jobs.values()):
            thread.join(timeout=35)
            assert not thread.is_alive(), 'An isolated worker outlived its fixed HTTP fixture'
        for generator in generators:
            generator.close()
