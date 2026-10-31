"""Lossless query representation and exact frozen Review replay boundaries."""
from copy import deepcopy

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.store import digest
from edara.framework.policy.candidate_evidence import _query_projection, LEGACY_PROTOCOL, PROTOCOL
from edara.framework.research.reviews import create_bundle, get_bundle
from tests.framework.test_research_reviews import db, _inputs


def material():
    work = {'title': 'A contrary finding', 'abstract': 'The effect reverses outside the measured condition.',
            'source': 'successful', 'external_id': 'counterexample'}
    return {'protocol': LEGACY_PROTOCOL, 'dependencies': [{'exploration': {
        'queries': [{'query_ref': 'q1', 'query': 'original bounded search', 'status': 'partial',
            'hit_ids': ['hit1'], 'response_hash': 'original-receipt', 'works': [work],
            'source_results': [{'source': 'failed', 'status': 'failed', 'works': [], 'error': 'temporary timeout'},
                               {'source': 'successful', 'status': 'done', 'works': [deepcopy(work)]}]}],
        'candidate_dispositions': [{'hit_id': 'hit1', 'relevant': True, 'reason': 'Contrary evidence'}],
        'assessments': [{'evidence_id': 'ev1', 'actual_relation': 'contradicts'}],
        'limitations': ['One provider failed; the returned source still requires reading.']}}],
        'checklist': [], 'closure_sha256': 'unchanged-closure', 'scientific_acceptance': False}


@pytest.mark.parametrize('matching', [True, False])
def test_projection_is_lossless_and_never_discards_unmatched_results(db, matching):
    original = material()
    if not matching:
        original['dependencies'][0]['exploration']['queries'][0]['works'].append({'title': 'Unmatched result'})
    before = deepcopy(original)
    changes = db.conn.total_changes
    projected = _query_projection(db.conn, 'new-version', original)
    assert projected['protocol'] == PROTOCOL and original == before
    assert projected['dependencies'][0]['exploration']['assessments'][0]['actual_relation'] == 'contradicts'
    query = projected['dependencies'][0]['exploration']['queries'][0]
    assert query['source_results'][0]['status'] == 'failed'
    assert ('works' not in query) == matching
    restored = deepcopy(projected); restored['protocol'] = LEGACY_PROTOCOL
    if matching:
        q = restored['dependencies'][0]['exploration']['queries'][0]
        q['works'] = [w for part in q['source_results'] for w in part['works']]
    assert restored == before and db.conn.total_changes == changes


def test_exact_frozen_legacy_review_stays_identical_and_changed_material_uses_new_projection(db):
    _, packet, binding, policy = _inputs(db)
    packet['candidate_evidence'] = material()
    policy['candidate_evidence_protocol'] = LEGACY_PROTOCOL
    binding['packet_hash'] = digest(packet)
    with execution_scope(db, kind='fixture'):
        identity = create_bundle(db.conn, binding=binding, packet=packet, stage='idea', policy=policy)
    saved = dict(db.fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?', (identity,)))
    changes = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    try:
        assert _query_projection(db.conn, binding['version_id'], deepcopy(packet['candidate_evidence'])) == packet['candidate_evidence']
        changed = deepcopy(packet['candidate_evidence'])
        changed['dependencies'][0]['exploration']['limitations'].append('A newly recorded source limitation')
        assert _query_projection(db.conn, binding['version_id'], changed)['protocol'] == PROTOCOL
        assert _query_projection(db.conn, 'new-version', material())['protocol'] == PROTOCOL
        assert get_bundle(db.conn, identity)['packet'] == packet
        assert dict(db.fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?', (identity,))) == saved
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute('PRAGMA query_only=OFF')
