"""Generic fixed-transport regressions for native waiting and source revision."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import threading

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.observation_projection import compact_decision_observation
from edara.framework.policy.search_obligations import required_atoms
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer, run_bundle
from edara.framework.scout.admission import AdmissionRunner
from tests.framework.test_atom_evidence_sources import _source, _target
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_recovery import _bundle
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_shared_execution_capacity import batch, entry_scope, model_call, sql


def test_review_capacity_wait_resumes_original_operation(tmp_path, monkeypatch):
    service, workers, _ = batch(tmp_path, count=2)
    opened, release = threading.Event(), threading.Event()
    sent = []
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-no-network')

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        if profile.account_id == 'alias-0':
            opened.set()
            assert release.wait(20)
            return _raw(prepared, content='{"atoms":[],"statements":[]}')
        return _raw(prepared, content=json.dumps(FakeStageClient(review_db).response(
            json.loads(prepared.body['messages'][-1]['content']))))

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    entry = workers.entries['1']

    def reviewers(db):
        profile = entry['config']['fixture_model_config']
        config_hash = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        return [Reviewer('r-' + str(i), profile['model_family'], config_hash,
            LiveModelClient(db, profile, budget_microusd=100000, phase='research_review')) for i in range(3)]

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(model_call, workers.entries['0'])
        try:
            assert opened.wait(20)
            with pytest.raises(FrameworkError) as waiting:
                with entry_scope(entry) as (review_db, _):
                    suite = reviewers(review_db)
                    bundle = _bundle(review_db, suite)
                    run_bundle(review_db, bundle, suite)
            assert waiting.value.code == 'retry_waiting'
            path = entry['workspace'] / 'research.db'
            original = sql(path, 'SELECT * FROM research_review_attempts')[0]
            call = sql(path, 'SELECT call_id,phase FROM calls')[0]
            assert original['status'] == 'reserved' and call['phase'] == 'prepared'
            assert sql(path, 'SELECT * FROM execution_attempts') == []
        finally:
            release.set()
            holder.result(timeout=20)
    service.tick('fixed-shared')
    with entry_scope(entry) as (review_db, _):
        assert run_bundle(review_db, bundle, reviewers(review_db))['status'] == 'pass'
        recovered = dict(review_db.fetchone('SELECT * FROM research_review_recoveries WHERE attempt_id=?',
                                            (original['attempt_id'],)))
        assert recovered['operation_id'] == call['call_id']
        assert dict(review_db.fetchone('SELECT * FROM research_review_attempts WHERE attempt_id=?',
                                       (original['attempt_id'],))) == original
        assert len(OperationService(review_db.conn).get(call['call_id'])['attempts']) == 1
    assert len(sent) == 4
    service.close()


@pytest.mark.parametrize('same_target', [False, True])
def test_unsent_sibling_source_is_not_unknown(research, tmp_path, monkeypatch, same_target):
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.providers.live import prepare_call
    from langchain_core.messages import SystemMessage, HumanMessage
    db, _, _ = research
    _source(db, mode='live')
    target = _target(db)
    other = deepcopy(target)
    if not same_target:
        from edara.framework.policy.atom_evidence import atom_binding, make_target, limits
        other = make_target(atom_binding(db.conn, 'e2'), 'support', 'Test another proposition', limits())
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'fixed-no-network')
    sent = []

    async def send(prepared, configured):
        sent.append(json.loads(prepared.body['messages'][-1]['content'])['evidence_target'])
        return _raw(prepared, content='{"section_ids":[],"reason":"No applicable sections"}')

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    runner = AdmissionRunner(tmp_path)
    client = LiveModelClient(runner.db, profile, budget_microusd=1000000)
    try:
        with execution_scope(db, kind='fixture', budget_microusd=1000000):
            first = start_job(db, kind='source-parent', phase='fixture', payload={'member': 'a'})
            with job_scope(db, first):
                original_complete = client.complete_json

                def wait(system, user, *, job_id, kind, **kwargs):
                    prepared = prepare_call(profile, [SystemMessage(content=system), HumanMessage(content=user)], [], output_limit=4096)
                    ops = OperationService(runner.db.conn)
                    ops.initialize()
                    ops.prepare('original-source', job_id=job_id, kind=kind, profile=profile, prepared=prepared,
                        request={'system':system, 'user':user, 'prepared':prepared.model_dump(mode='json')})
                    raise RuntimeControlError('retry_waiting', 'Fixed pre-send capacity wait')

                monkeypatch.setattr(client, 'complete_json', wait)
                with pytest.raises(FrameworkError, match='Fixed pre-send'):
                    runner._select_target_sections('other', target, client)
                monkeypatch.setattr(client, 'complete_json', original_complete)
            second = start_job(db, kind='source-parent', phase='fixture', payload={'member': 'b'})
            with job_scope(db, second):
                if same_target:
                    with pytest.raises(FrameworkError) as waiting:
                        runner._select_target_sections('other', other, client)
                    assert waiting.value.code == 'retry_waiting'
                    assert sent == []
                else:
                    assert runner._select_target_sections('other', other, client) == []
                    assert sent == [other]
            original = OperationService(db.conn).get('original-source')
            assert original['attempts'] == []
            assert db.fetchone("SELECT phase FROM calls WHERE call_id='original-source'")['phase'] == 'prepared'
    finally:
        runner.close()


def test_explicit_motivation_revision_rebinds_only_selected_evidence(research):
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    before = deepcopy(service._material('gap', 'g'))
    actions = ResearchActions(None, db)
    packet = {'topic': {'scope_rq_ids': ['rq-1']}, 'target': original['payload'],
              'evidence': [service._evidence(e) for e in ('e1', 'e2')]}
    decision = {'evidence_refs': ['e1'], 'parameters': {'motivation': {
        'claim': 'Test the supported contrast only.', 'reason': 'Remove an unsupported premise.', 'rq_ids': ['rq-1']}}}
    preview = actions._motivation(decision, packet, persist=False)
    assert preview['id'] != 'g' and preview['payload']['evidence_ids'] == ['e1']
    assert actions._motivation(decision, packet) == preview
    updated = service.create_version(idea_request(contract, head=original['version_id'], key='explicit-revision',
        payload={**original['payload'], 'gap_id': preview['id'], 'evidence_ids': ['e1']}))
    assert {t['atom_id'] for t in required_atoms(db.conn, updated)[0]} == {'e1'}
    assert {t['atom_id'] for t in required_atoms(db.conn, original)[0]} == {'e1', 'e2'}
    assert service._material('gap', 'g') == before
    assert not service.eligibility(updated['version_id'])['review_completed']
    retained = actions._motivation({'parameters': {}}, packet)
    assert retained == before


def test_compact_artifact_retains_exact_search_completion_and_unbound_dependencies():
    obligations = {'blocking_reasons': [{'code': 'technical_basis_unbound'}], 'atoms': {
        'targets': [{'atom_id': 'a', 'atom_sha256': 'hash-a', 'completed': True},
                    {'atom_id': 'b', 'atom_sha256': 'hash-b', 'completed': False}],
        'unbound': ['statement:unsupported'], 'completed': False}}
    view = {'research': {'artifacts': [{'version_id': 'v', 'eligibility': {'search_obligations': obligations},
        'materials': [{'kind':'gap', 'id':'g', 'payload':{'evidence_ids':['unsupported']}}]}]}}
    before = deepcopy(view)
    wire = compact_decision_observation(view)
    summary = wire['research']['artifacts'][0]['eligibility']['search_obligations']
    assert summary['atoms']['unbound'] == ['statement:unsupported']
    assert summary['atoms']['completed_atom_ids'] == ['a']
    assert summary['atoms']['pending_atom_ids'] == ['b']
    assert summary['atoms']['required_count'] == 2
    assert wire['research']['artifacts'][0]['material_dependencies'] == [
        {'kind':'gap', 'id':'g', 'evidence_ids':['unsupported']}]
    assert view == before and compact_decision_observation(wire) == wire


def test_reserved_waiting_review_remains_schedulable_by_author_router(research):
    from types import SimpleNamespace
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.policy.author_review import choose
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_author_review_routing import enable, saved_author
    from tests.framework.test_policy_offers import view
    db, svc, contract = research
    enable(svc)
    version = svc.create_version(idea_request(contract))
    saved_author(db, version)
    view(research)
    suite = fake_reviewers(db)[:1]

    def waiting(*args, **kwargs):
        raise RuntimeControlError('retry_waiting', 'Fixed normal scheduler wait')

    suite[0].client.complete_json = waiting
    bundle = svc.prepare_review({'version_id':version['version_id'], 'expected_head':version['version_id'],
        'expected_topic_contract_version':contract['version_id'], 'idempotency_key':'waiting-review', 'mode':'fake',
        'execution_context':{'source':'test','actor':'reviewer'}},
        svc.review_policy(version['version_id'], reviewers=[r.descriptor() for r in suite]))
    with pytest.raises(FrameworkError, match='scheduler wait'), execution_scope(db, kind='fixture', budget_microusd=1000000):
        run_bundle(db, bundle['bundle_id'], suite)
    loop = SimpleNamespace(db=db, config={}, run_id='test-run', _budget=lambda:{'available_microusd':1000000})
    decision = choose(loop, {'step_id':'next-review'}, snapshot(db.conn, budget_microusd=1000000))
    assert decision.action == 'review_version' and decision.target_version == version['version_id']
    assert db.fetchone('SELECT status FROM research_review_attempts')['status'] == 'reserved'


def test_author_packet_keeps_history_as_context_and_delegates_new_material(research):
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.authoring import validate_author_payload
    from tests.framework.test_policy_offers import view
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    view(research)
    actions = ResearchActions(Dispatcher(db.path.parent, mode='fake'), db)
    decision = {'action':'author_artifact', 'artifact_kind':'idea', 'contract_version':contract['version_id'],
        'target_version':version['version_id'], 'expected_head':version['version_id'],
        'parent_versions':[], 'evidence_refs':['e1'], 'parameters':{'motivation':{
            'claim':'A supported contrast remains testable.', 'reason':'Exclude an unnecessary premise.', 'rq_ids':['rq-1']}}}
    packet = actions._author_packet(decision, persist=True)
    assert {e['evidence_id'] for e in packet['evidence']} == {'e1', 'e2'}
    gap = packet['materials'][0]
    assert gap['id'] != 'g' and gap['payload']['evidence_ids'] == ['e1']
    assert packet['target']['gap_id'] == 'g'
    # Authors cannot undo the delegated material choice by silently restoring
    # the old gap in their output. The old content remains readable context.
    with pytest.raises(FrameworkError) as stale:
        validate_author_payload('idea', version['payload'], packet)
    assert stale.value.code == 'material_not_allowed'


def test_parallel_source_targets_serialize_transport_and_reuse_own_receipts(research, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from edara.framework.execution import parallel
    from edara.framework.policy.atom_evidence import atom_binding, make_target, limits
    db, _, _ = research
    _source(db, mode='live')
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'fixed-no-network')
    targets = [make_target(atom_binding(db.conn, e), 'support', 'Test the selected proposition', limits())
               for e in ('e1', 'e2')]
    lock = parallel.keyed_lock
    guard = threading.Lock()
    both = threading.Event()
    entered, sent = [], []

    @contextmanager
    def synchronized(conn, key):
        if str(key).startswith('source-sections:'):
            with guard:
                entered.append(key)
                if len(entered) >= 2:
                    both.set()
        with lock(conn, key):
            yield

    async def send(prepared, configured):
        assert both.wait(10)
        sent.append(json.loads(prepared.body['messages'][-1]['content'])['evidence_target']['atom_id'])
        return _raw(prepared, content='{"section_ids":[],"reason":"No applicable sections"}')

    monkeypatch.setattr(parallel, 'keyed_lock', synchronized)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)

    def worker(worker_db, target):
        parent = start_job(worker_db, kind='source-parent', phase='fixture', payload={'target':target}, reuse_terminal=True)
        runner = AdmissionRunner(tmp_path)
        try:
            with job_scope(worker_db, parent):
                return runner.run_sections('other', None, mode='live', model_config=profile.model_dump(mode='json'),
                    budget_microusd=1000000, evidence_target=target)
        finally:
            runner.close()

    with execution_scope(db, kind='fixture', budget_microusd=1000000):
        tasks = [parallel.ParallelTask(t['atom_id'], lambda wdb, t=t: worker(wdb, t)) for t in targets]
        for _ in range(2):
            result = parallel.run_bounded(db.conn, tasks, max_workers=2)
            assert {o['status'] for o in result['results'].values()} == {'done'}, result
            assert {o['result']['status'] for o in result['results'].values()} == {'no_relevant_sections'}
            assert sorted(sent) == ['e1', 'e2']
    assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 2
