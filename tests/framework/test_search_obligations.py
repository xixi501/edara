"""X98 gates consume actual source/search receipts; all providers are fixed."""
from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy import search_obligations as obligations
from edara.framework.policy.run_requirements import completion
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.service import ResearchService
from tests.framework.test_research_versions import research, idea_request, approve
from tests.framework.test_policy_offer_integration import BootstrapResponse, SOURCE, TOPIC
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy


def start_topic(tmp_path, **options):
    seed = tmp_path / 'source.md'
    seed.write_text(SOURCE)
    return bootstrap(tmp_path / 'topics', TOPIC, files=[seed], mode='fake', budget_microusd=100_000,
                     min_papers=1, max_papers=3, planner_factory=lambda db, _: BootstrapResponse(db),
                     audit_factory=lambda db, _: BootstrapResponse(db), **options)


def enable(research):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'], require_supplementary_search=True,
                           evidence_search_policy=obligations.PROTOCOL)
    return db, service, contract


class AtomSearch(ObservingPolicy):
    def __init__(self, atom_id='e1'):
        super().__init__(lambda _: None)
        self.atom_id = atom_id

    def select(self, offers, observation, **kwargs):
        offer = next(o for o in offers if o['operation'] == 'atom_evidence' and o['enabled']
                     and o['parameters'].get('identity') == self.atom_id)
        value = OfferSelection(offer_id=offer['offer_id'], reason='Test the exact source mechanism before using it.',
            research_task={'problem_refs': [], 'queries': ['a bounded mechanism and its conditions'], 'max_results': 2,
                           'requested_need': 'support', 'search_scope': 'Check the source mechanism across its stated conditions.',
                           'approach': 'Keep actual empty results and do not invent support.',
                           'expected_information': 'A verified query outcome, not automatic scientific acceptance.'})
        self.observations.append(deepcopy(observation)); self.selections.append(value.model_dump(mode='json'))
        return value


def atom_search(db, atom_id='e1'):
    client = FakeStageClient(db)
    result, _ = run_policy(db, AtomSearch(atom_id), steps=1, scout_search=NoHits(),
                          evidence_assessor=client, p2_clients={'cross': client, 'critic': client})
    return result


def test_new_bootstrap_freezes_search_policy_and_soft_literature_preferences(tmp_path):
    preferences = {'preferred_year_start': 2024, 'allow_older_foundations': True, 'as_of': '2026-10-28'}
    result = start_topic(tmp_path, literature_preferences=preferences)
    workspace = Path(result['workspace'])
    frozen = json.loads((workspace / 'bootstrap-request.json').read_text())
    assert frozen['evidence_search_policy'] == obligations.CANDIDATE_PROTOCOL
    assert frozen['require_supplementary_search'] is True
    assert frozen['literature_preferences'] == preferences
    db = Database(workspace / 'research.db')
    try:
        current = obligations.mandate(db.conn)
        assert current['evidence_search_policy'] == obligations.CANDIDATE_PROTOCOL
        assert obligations.projection(db.conn)['status'] == 'topic_search_required'
        requests = [json.loads(r['request_json']) for r in db.fetchall("SELECT request_json FROM calls WHERE kind='topic_plan'")]
        assert requests and 'literature_preferences' in requests[0]['user']
        contract = ResearchService(db.conn).current_contract()['payload']
        assert not any('2024' in str(c) for c in contract.get('constraint_records', []))
    finally:
        db.close()


def test_old_bootstrap_request_replays_without_adding_new_policy(tmp_path):
    original = start_topic(tmp_path, evidence_search_policy=None)
    marker = Path(original['workspace']) / 'bootstrap-request.json'
    before = marker.read_bytes()
    replay = start_topic(tmp_path)
    assert replay == original
    assert marker.read_bytes() == before
    assert 'evidence_search_policy' not in json.loads(before)


def test_new_policy_cannot_disable_required_search(tmp_path):
    with pytest.raises(FrameworkError) as error:
        start_topic(tmp_path, require_supplementary_search=False)
    assert error.value.code == 'startup_input_invalid'


@pytest.mark.parametrize('value', [True, {'preferred_year_start': 2024},
    {'preferred_year_start': True, 'allow_older_foundations': True, 'as_of': '2026-10-28'},
    {'preferred_year_start': 2027, 'allow_older_foundations': True, 'as_of': '2026-10-28'},
    {'preferred_year_start': 2024, 'allow_older_foundations': 'yes', 'as_of': '2026-10-28'},
    {'preferred_year_start': 2024, 'allow_older_foundations': True, 'as_of': 'not-a-date'}])
def test_literature_preferences_reject_ambiguous_or_invalid_configuration(value):
    with pytest.raises(FrameworkError):
        obligations.validate_preferences(value)


def test_old_projection_is_pure_read_and_does_not_parse_old_versions():
    conn = sqlite3.connect(':memory:')
    conn.execute('PRAGMA query_only=ON')
    try:
        assert obligations.projection(conn, version_id='old-huge-version')['status'] == 'not_required'
        assert conn.total_changes == 0
        assert conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0] == 0
    finally:
        conn.close()


def test_seed_evidence_cannot_bypass_initial_topic_search(research):
    db, service, contract = enable(research)
    with pytest.raises(FrameworkError) as error:
        service.create_version(idea_request(contract))
    assert error.value.code == 'topic_search_required'
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0


def test_topic_zero_hits_has_metadata_disposition_but_not_scientific_completion(research):
    db, _, _ = enable(research)
    result, _ = run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits())
    assert result['run_requirements']['search_completed']
    projected = obligations.projection(db.conn)
    assert projected['topic_search']['status'] == 'searched_no_hits'
    assert projected['topic_search']['count'] == 1
    requirement = completion(db.conn, obligations.mandate(db.conn))
    assert not requirement['completed']  # Scientific-use dispositions still belong to the normal conclusion.
    action = db.fetchone("SELECT result FROM jobs WHERE kind='policy_seek_evidence'")
    factual = json.loads(action['result'])['topic_search_disposition']
    assert factual['queries'][0]['outcome'] == 'no_hits'
    assert factual['queries'][0]['fulltext_read'] is False
    assert factual['scientific_acceptance'] is False


def test_missing_or_forged_initial_metadata_disposition_does_not_open_gate(research):
    db, _, _ = enable(research)
    run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits())
    assert obligations.topic_state(db.conn)['completed']
    for record in db.fetchall("SELECT job_id,result FROM jobs WHERE result LIKE '%topic_search_disposition%'"):
        value = json.loads(record['result']); value.pop('topic_search_disposition', None)
        db.execute('UPDATE jobs SET result=? WHERE job_id=?', (json.dumps(value), record['job_id']))
    db.conn.commit()
    assert not obligations.topic_state(db.conn)['completed']


def test_atom_query_cannot_replace_topic_search_and_empty_round_does_not_close_gap(research):
    db, service, _ = enable(research)
    atom_search(db)
    assert not obligations.topic_state(db.conn)['completed']
    state = obligations.basis_projection(db.conn, {'evidence': [service._evidence('e1')]})
    assert state['atoms']['completed'] == 1
    assert state['atoms']['targets'][0]['completed'] is True
    assert state['atoms']['targets'][0]['last_outcome'] == 'no_hits'
    assert state['scientific_sufficiency'] == 'not_determined' and state['support_gap_closed'] is False
    assert 'topic_search_required' in state['blocking_reasons']


def test_gap_mechanism_statement_and_parent_bindings_cannot_hide_required_atoms(research):
    db, service, contract = research
    parent = service.create_version(idea_request(contract))
    with db.transaction() as conn:
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES('statement','p','s','statement','Bounded observation','{}','Observed a bounded effect.','admitted','accepted_with_limits',?)", (now(),))
        conn.execute("INSERT INTO relations(relation_id,paper_id,atom_id,statement_id,relation,reason,conditions,status,review_status,created_at) VALUES('relation','p','e1','statement','supports','Bounded source relation','[]','admitted','accepted_with_limits',?)", (now(),))
        conn.execute("INSERT INTO p2_mechanisms VALUES('mechanism','Bounded mechanism','[]',?)", (now(),))
        conn.execute("INSERT INTO p2_mechanism_links VALUES('mechanism-link','mechanism','e2','p',?)", (now(),))
    cases = [({'payload': {'gap_id': 'g', 'evidence_ids': []}}, {'e1', 'e2'}),
             ({'evidence': [service._evidence('statement')]}, {'e1'}),
             ({'payload': {'mechanism_ids': ['mechanism']}}, {'e2'}),
             ({'dependencies': [{'version_id': parent['version_id']}]}, {'e1', 'e2'})]
    for basis, expected in cases:
        atoms, missing = obligations.required_atoms(db.conn, basis)
        assert {a['atom_id'] for a in atoms} == expected and not missing


def test_empty_or_unlinked_technical_basis_is_not_implicitly_complete(research):
    db, service, _ = enable(research)
    state = obligations.basis_projection(db.conn, {'payload': {}})
    assert 'technical_basis_unbound' in state['blocking_reasons']
    assert state['atoms']['completed'] == 0


def test_new_draft_review_and_eligibility_require_atom_proofs(research):
    db, service, contract = enable(research)
    run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits())
    version = service.create_version(idea_request(contract))
    assert version['provenance']['evidence_search_policy'] == obligations.PROTOCOL
    assert service.eligibility(version['version_id'])['qualification'] == 'undetermined'
    with pytest.raises(FrameworkError) as error:
        approve(db, service, version)
    assert error.value.code == 'atom_search_required'
    assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n'] == 0
    packet = service.review_packet(version['version_id'])
    assert packet['search_obligations']['atoms']['required'] == 2
    assert packet['search_obligations']['support_gap_closed'] is False

class MetadataOnly(FakeStageClient):
    def response(self, packet):
        return {'assessments': [{'hit_id': h['hit_id'], 'relevant': False,
                                'reason': 'Shared vocabulary does not establish this mechanism.', 'limitations': []}
                               for h in packet['candidates']]}


class PublishedHits(NoHits):
    def search(self, query, *, max_results=None, exclude_title=None):
        from edara.framework.p1b.models import WorkItem
        self.requests.append(query)
        return [WorkItem(source='arxiv', external_id=identity, title='A bounded mechanism and condition test',
                         authors='Fixture', year='2025', url='https://arxiv.org/abs/'+identity,
                         abstract='A bounded effect and its observation conditions are measured.')
                for identity in ('2501.12345v1', '2501.12345v2', '2502.12345v1')]


def run_nonempty_atom(db):
    from edara.framework.policy.atom_evidence import limits
    client = MetadataOnly(db)
    run_policy(db, AtomSearch(), steps=1, scout_search=PublishedHits(), evidence_assessor=client,
               p2_clients={'cross': client, 'critic': client},
               policy_config={'atom_evidence_limits': limits({'max_candidates': 1})})


def test_nonempty_atom_query_verifies_family_hits_and_exact_result_partition(research):
    db, service, _ = enable(research)
    run_nonempty_atom(db)
    basis = {'evidence': [service._evidence('e1')]}
    before = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    try:
        value = obligations.basis_projection(db.conn, basis)
        assert value['atoms']['completed'] == 1
        assert value['atoms']['targets'][0]['last_outcome'] == 'results_returned'
        assert db.conn.total_changes == before
    finally:
        db.conn.execute('PRAGMA query_only=OFF')
    query = db.fetchone("SELECT result FROM jobs WHERE kind='scout_query'")
    receipt = json.loads(query['result'])
    assert receipt['selected_count'] == 1
    assert len(receipt['duplicate_works']) == len(receipt['deferred_works']) == 1


@pytest.mark.parametrize('defect', ['hit_identity', 'partition', 'selected_count', 'target_binding'])
def test_atom_query_tampering_cannot_satisfy_required_search(research, defect):
    db, service, _ = enable(research)
    run_nonempty_atom(db)
    query = db.fetchone("SELECT job_id,result FROM jobs WHERE kind='scout_query'")
    result = json.loads(query['result'])
    if defect == 'hit_identity': result['hit_ids'] = ['forged']
    elif defect == 'partition': result['deferred_works'][0]['title'] = 'A different unpublished result'
    elif defect == 'selected_count': result['selected_count'] = 9
    else: result['evidence_target']['atom_sha256'] = 'wrong-source-content'
    db.execute('UPDATE jobs SET result=? WHERE job_id=?', (json.dumps(result), query['job_id'])); db.conn.commit()
    value = obligations.basis_projection(db.conn, {'evidence': [service._evidence('e1')]})
    assert value['atoms']['completed'] == 0
    assert value['atoms']['targets'][0]['status'] == 'atom_search_technical_pending'


def test_unfinished_new_round_cannot_hide_behind_an_older_completed_search(research):
    from edara.framework.policy.atom_evidence import begin_round
    db, service, _ = enable(research)
    atom_search(db)
    target = json.loads(db.fetchone('SELECT target_json FROM policy_evidence_needs')['target_json'])
    begin_round(db.conn, target, 'new-pending-round', ['a new query with an outstanding receipt'])
    value = obligations.basis_projection(db.conn, {'evidence': [service._evidence('e1')]})
    assert value['atoms']['completed'] == 0
    assert value['atoms']['targets'][0]['status'] == 'atom_search_technical_pending'

@pytest.mark.parametrize('unknown_kind', ['transport', 'billing'])
def test_zero_cost_unknown_still_blocks_despite_previous_completed_round(research, monkeypatch, unknown_kind):
    from edara.framework.execution.context import execution_scope
    from edara.framework.policy.atom_evidence import begin_round, costs
    from tests.framework.test_atom_evidence import fixed_operation
    from tests.framework import test_p1a_live_ledger as profiles
    db, service, _ = enable(research)
    atom_search(db)
    target = json.loads(db.fetchone('SELECT target_json FROM policy_evidence_needs')['target_json'])
    original = profiles._profile()
    free = original.model_copy(update={'pricing': original.pricing.model_copy(update={
        'input_microusd_per_million': 0, 'output_microusd_per_million': 0,
        'cached_input_microusd_per_million': 0})})
    monkeypatch.setattr(profiles, '_profile', lambda: free)
    with execution_scope(db, kind='free-unknown-fixture', budget_microusd=100_000):
        operations, raw = fixed_operation(db, job='zero-cost-round', operation='zero-cost-operation')
        begin_round(db.conn, target, 'zero-cost-round', ['an uncertain new query'])
        operations.claim('zero-cost-operation')
        if unknown_kind == 'transport':
            operations.record_failure('zero-cost-operation', 1, FrameworkError('response_lost', 'Delivery is unknown'))
        else:
            operations.capture_raw('zero-cost-operation', 1, raw(usage=False))
            operations.process_saved('zero-cost-operation')
        assert costs(db.conn, ['zero-cost-round'])['unknown_microusd'] == 0
        value = obligations.basis_projection(db.conn, {'evidence': [service._evidence('e1')]})
        assert value['atoms']['completed'] == 0
        assert value['atoms']['targets'][0]['status'] == 'atom_search_unknown'
        assert len(value['atoms']['targets'][0]['receipts']) == 1
        assert len(operations.get('zero-cost-operation')['attempts']) == 1
