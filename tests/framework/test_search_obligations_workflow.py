"""X98 actual startup, mandatory retrieval and Plan completion; fixed responses only."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import threading
import time

from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.policy import search_obligations
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_atom_evidence_sources import _source
from tests.framework.test_evidence_dfs_batch import _fixed_atom_http
from tests.framework.test_policy_offer_integration import (
    TOPIC, SOURCE, BootstrapResponse, SearchResponse, EvidenceResponse, ContrastAuthor, reviewers,
)
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_plan_workflow import PlanWorkflowPolicy, verify_topic, write_proof

PROTOCOL = 'topic-first-atom/v1'
CAP = 1_000_000
CONFIG = {'mode': 'fake', 'policy_protocol': 'research/offers-v2',
          'authorization_scope': 'research_plan', 'evidence_search_policy': PROTOCOL,
          'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'},
          'budget_microusd': CAP}


def prepare_case(parent, case_id):
    parent.mkdir(parents=True)
    seeds = []
    for index in range(5):
        path = parent / f'seed-{index}.md'
        path.write_text(SOURCE.replace('A controlled allocation fixture', f'Controlled allocation fixture {index}'))
        seeds.append(path)
    result = bootstrap(parent / 'topics', case_id + ': ' + TOPIC, files=seeds, mode='fake',
        budget_microusd=CAP, min_papers=1, max_papers=5, evidence_search_policy='topic-first-atom/v1',
        planner_factory=lambda db, budget: BootstrapResponse(db),
        audit_factory=lambda db, budget: BootstrapResponse(db))
    workspace = Path(result['workspace'])
    db = Database(workspace / 'research.db')
    try:
        assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0
        assert db.fetchone('SELECT COUNT(*) n FROM evidence')['n'] == 0
        # Parsed external response fixture only: no admitted fact, review or result is seeded.
        _source(db, mode='fake')
    finally:
        db.close()
    return workspace


class SearchWithAtomSource(SearchResponse):
    def search(self, query, **kwargs):
        if query == 'mechanism query':
            self.requests.append(query)
            return [WorkItem(source='crossref', external_id='10.1000/direct',
                title='Different domain threshold test', authors='Fixture', year='2026',
                url='https://doi.org/10.1000/direct', abstract='The bounded effect reverses at the measurement threshold.')]
        return super().search(query, **kwargs)


class MixedEvidenceClient:
    def __init__(self, db, live):
        self.db, self.live, self.fixed = db, live, EvidenceResponse(db)

    def complete_json(self, system, user, **kwargs):
        client = self.live if 'evidence_target' in json.loads(user) else self.fixed
        return client.complete_json(system, user, **kwargs)


class SearchThenPlan(PlanWorkflowPolicy):
    def __init__(self, db, **kwargs):
        super().__init__(**kwargs)
        self.db = db

    def select(self, offers, observation, **kwargs):
        projection = search_obligations.projection(self.db.conn)
        assert projection['protocol'] == PROTOCOL
        enabled = [o for o in offers if o['enabled']]
        if not projection['topic_search']['completed']:
            assert not any(o['action'] == 'author_artifact' or o['operation'] == 'atom_evidence' for o in enabled)
        else:
            completed = set()
            if self.db.fetchone("SELECT 1 FROM sqlite_master WHERE name='policy_evidence_needs'"):
                for row in self.db.fetchall("SELECT n.target_json FROM policy_evidence_needs n JOIN policy_evidence_rounds r ON r.need_id=n.need_id WHERE r.status='done'"):
                    completed.add(json.loads(row['target_json'])['atom_id'])
            # Exercise every source atom admitted by the real intake fixture. The
            # production gates, not this selector, determine which are mandatory.
            atom = next((o for o in enabled if o['operation'] == 'atom_evidence'
                         and o['parameters']['identity'] not in completed), None)
            if atom:
                self.observations.append(deepcopy(observation))
                selected = OfferSelection(offer_id=atom['offer_id'], reason='Resolve the exact source-atom evidence obligation before advancing.',
                    research_task={'problem_refs': [], 'queries': ['mechanism query'], 'max_results': 2,
                        'requested_need': 'support', 'search_scope': 'Test the exact mechanism and its stated boundary across domains',
                        'approach': 'Read the source and independently assess its actual relation.',
                        'expected_information': 'Supported, contradicted, bounded or unresolved evidence with provenance.'})
                self.selections.append(selected.model_dump(mode='json'))
                return selected
        selected = super().select(offers, observation, **kwargs)
        offer = next(o for o in offers if o['offer_id'] == selected.offer_id)
        if offer['action'] in {'author_artifact', 'assess_evidence'}:
            # Cite only the actual technical basis used by this fixture, not
            # every unrelated statement available in the observation catalog.
            atoms = {e['evidence_id'] for e in observation['evidence'] if e['kind'] == 'atom'}
            task = dict(selected.research_task)
            task['evidence_refs'] = [key for key in task.get('evidence_refs', [])
                                     if offer['catalog'][key]['id'] in atoms]
            selected = selected.model_copy(update={'research_task': task})
            self.selections[-1] = selected.model_dump(mode='json')
        if offer['action'] == 'conclude':
            aliases = {v['id']: k for k, v in offer['catalog'].items() if v['kind'] == 'search'}
            dispositions = [{'search_refs': [aliases[s['job_id']]], 'outcome': 'deferred', 'source_refs': [],
                'reason': 'This bounded fixture records the query without asserting literature-wide sufficiency; exact atom/source/relation receipts retain the actual reading evidence.'}
                for s in observation['run_requirements']['searches']]
            selected = selected.model_copy(update={'research_task': {**selected.research_task, 'search_dispositions': dispositions}})
            self.selections[-1] = selected.model_dump(mode='json')
        return selected


def factory_for(profile, trace, instances, *, parallel=False):
    barrier = threading.Barrier(2) if parallel else None
    def factory(workspace, config):
        workspace = Path(workspace)
        db = Database(workspace / 'research.db')
        policy = SearchThenPlan(db, trace=trace, case_id=workspace.name, barrier=barrier)
        author = ContrastAuthor(db)
        live = LiveModelClient(db, profile, budget_microusd=CAP, phase='p2')
        dispatcher = TracingDispatcher(workspace, mode='fake', scout_search=SearchWithAtomSource(),
            evidence_assessor=MixedEvidenceClient(db, live), reviewers=reviewers(db),
            p2_clients={'idea': author, 'method': author, 'cross': live, 'critic': live},
            p3_editor=author, experiment_clients={'experiment_plan': PlanAuthor(db)},
            admission_mode='fake', admission_model_config=profile.model_dump(mode='json'))
        instances.append({'workspace': workspace, 'db': db, 'policy': policy,
                          'dispatcher': dispatcher, 'thread': threading.get_ident()})
        return Runtime(policy, policy, dispatcher, memory=db, config=config)
    return factory


def check_complete(workspace, instances):
    result = verify_topic(workspace, instances)
    db = Database(Path(workspace) / 'research.db')
    try:
        projection = search_obligations.projection(db.conn, version_id=result['plan_version_id'])
        assert projection['topic_search']['completed'], projection
        assert projection['atoms']['required'] > 0
        assert projection['atoms']['completed'] == projection['atoms']['required']
        assert projection['atoms']['pending'] == 0
        assert not projection['blocking_reasons'], projection
        calls = [d for item in instances if item['workspace'] == Path(workspace) for d in item['dispatcher'].dispatched]
        initial = next(i for i, d in enumerate(calls) if d['action'] == 'seek_evidence' and not d['parameters'].get('evidence_target'))
        atom = next(i for i, d in enumerate(calls) if d['action'] == 'seek_evidence' and d['parameters'].get('evidence_target'))
        author = next(i for i, d in enumerate(calls) if d['action'] == 'author_artifact')
        assert initial < atom < author
        assert db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='cross_relation'")['n'] > 0
        result.update(search_obligations=projection, dispatch_order={'topic_search': initial, 'atom_search': atom, 'first_author': author})
        return result
    finally:
        db.close()


def test_five_seed_topic_requires_both_search_layers_before_first_plan(tmp_path, monkeypatch):
    trace, instances = [], []
    profile = _fixed_atom_http(monkeypatch, trace)
    workspace = prepare_case(tmp_path / 'single', 'mandatory-single')
    config = {**CONFIG, 'p2_model_config': profile.model_dump(mode='json'),
              'p2_critic_model_config': profile.model_dump(mode='json'),
              'supplement_admission_model_config': profile.model_dump(mode='json')}
    runtime = factory_for(profile, trace, instances)(workspace, config)
    try:
        loop = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=CAP, audit_model=runtime.audit, config=config)
        result = loop.run()
        assert result['status'] == 'plan_reviewed', result
        proof = check_complete(workspace, instances)
        calls = runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        repeated = PolicyLoop(workspace, runtime.policy, runtime.dispatcher, mode='fake', execute=True,
            budget_microusd=CAP, audit_model=runtime.audit, config=config, run_id=loop.run_id, resume=True).run()
        assert repeated['status'] == 'completed'
        assert runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls
        proof.update(replay_new_calls=0, real_model_calls=0)
        write_proof(tmp_path, 'mandatory-single-proof.json', proof)
    finally:
        runtime.close()


def test_parallel_topics_independently_complete_mandatory_search_and_plan(tmp_path, monkeypatch):
    trace, instances = [], []
    profile = _fixed_atom_http(monkeypatch, trace)
    workspaces = [prepare_case(tmp_path / name, name) for name in ('mandatory-a', 'mandatory-b')]
    manager = PolicyWorkerManager(runtime_factory=factory_for(profile, trace, instances, parallel=True))
    batch = BatchService(tmp_path / 'batch-registry.db', worker_manager=manager)
    config = {**CONFIG, 'p2_model_config': profile.model_dump(mode='json'),
              'p2_critic_model_config': profile.model_dump(mode='json'),
              'supplement_admission_model_config': profile.model_dump(mode='json')}
    try:
        batch.create({'batch_id': 'mandatory-search-batch', 'authorized_total_microusd': 2 * CAP, 'max_active_topics': 2,
            'accounts': [{'account_id': profile.account_id, 'base_url': profile.base_url,
                          'credential_env': profile.credential_env, 'capacity': 2}],
            'entries': [{'entry_id': f'case-{i}', 'workspace': str(w), 'allocation_microusd': CAP,
                         'config': deepcopy(config)} for i, w in enumerate(workspaces)]}, idempotency_key='mandatory-search-create')
        batch.start()
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            result = batch.snapshot('mandatory-search-batch')
            if all(e['status'] == 'plan_reviewed' for e in result['entries']):
                break
            if any(e['status'] in {'failed', 'stopped'} for e in result['entries']):
                raise AssertionError(result)
            threading.Event().wait(.05)
        else:
            raise AssertionError(result)
        proofs = [check_complete(w, instances) for w in workspaces]
        assert len({i['thread'] for i in instances}) == 2
        assert all(e['goal_verified'] and e['completion_origin'] == 'this_execution' for e in result['entries'])
        write_proof(tmp_path, 'mandatory-parallel-proof.json', {'topics': proofs, 'batch': result, 'real_model_calls': 0})
    finally:
        batch.close()
