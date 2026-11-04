"""Exact requirement context and scientific rejection use the native Review path.

Fake judgments test contracts, not a model's ability to detect scientific errors.
"""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.review_packet import _filter_artifact
from edara.framework.execution.service import RuntimeService
from edara.framework.research import rubrics
from edara.framework.research.models import VersionRequest
from edara.framework.research.review_ancestry import requirement_ancestors
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_versions import research, approve
from tests.framework.test_stage_rubrics import adopt, review
from tests.framework.test_stage_rubrics_v2 import gap


def bound_plan(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, sibling = chain(db, service, contract, science)
    ancestors = []
    current = plan
    while current['dependencies']:
        current = service.get_version(current['dependencies'][0]['version_id'])
        ancestors.append(current)
    owner = ancestors[-1]
    duty = {'requirement_id': 'source-verification', 'text': 'Verify the source-specific definition before final Plan approval.',
        'required_by': 'plan_to_execution', 'verification_stage': 'design',
        'responsible_version': owner['version_id'], 'source_ref': 'fixed-independent-review'}
    plan = service.create_version(VersionRequest(artifact_id=plan['artifact_id'], kind='experiment_plan',
        payload={**plan['payload'], 'design_contract': 'plan-design/v2'}, expected_head=plan['version_id'],
        topic_contract_version=contract['version_id'],
        dependency_version_ids=tuple(d['version_id'] for d in plan['dependencies']),
        requirements=(duty,), idempotency_key='plan-with-source-duty',
        reason='Preserve the exact inherited source owner and final-design deadline.',
        execution_context={'source': 'test', 'actor': 'author'}))
    return db, service, plan, ancestors, sibling, duty


def test_requirement_owner_is_exact_ancestor_and_scope_filtered(research):
    db, service, plan, ancestors, sibling, duty = bound_plan(research)
    adopt(service, key='historical', protocol=rubrics.TIMED_PROTOCOL)
    before = service.review_packet(plan['version_id'])
    assert len(before['upstream']) == 1 and 'requirement_owner_context' not in before
    history = [dict(row) for row in db.fetchall('SELECT * FROM research_review_bundles')]
    money = RuntimeService(db.conn).budget()
    adopt(service, key='candidate', protocol=rubrics.INTEGRITY_PROTOCOL)
    packet = service.review_packet(plan['version_id'])
    owner = ancestors[-1]
    assert [v['version_id'] for v in packet['upstream']] == [ancestors[0]['version_id'], owner['version_id']]
    assert packet['upstream'][0] == before['upstream'][0]
    assert packet['upstream'][1] == {key: owner[key] for key in ('version_id', 'kind', 'content_hash')} | {
        'payload': _filter_artifact(owner['payload'], set(packet['topic']['scope_rq_ids']))}
    assert set(packet['upstream'][1]) == {'version_id', 'kind', 'content_hash', 'payload'}
    assert sibling['version_id'] not in [v['version_id'] for v in packet['upstream']]
    assert packet['requirement_owner_context'] == {'protocol': 'exact-requirement-ancestors/v1',
        'added_owner_ids': [owner['version_id']], 'unprojected_owner_ids': []}
    assert duty in packet['requirements'] and packet['requirements'] == before['requirements']
    assert owner['version_id'] in [v['version_id'] for v in packet['canonical_rubrics']['responsibility_versions']]
    assert [dict(row) for row in db.fetchall('SELECT * FROM research_review_bundles')] == history
    assert RuntimeService(db.conn).budget() == money
    for value in reversed(ancestors):
        approve(db, service, value, key='candidate-' + value['kind'])
    bundle, outcome, reviewers = review(db, service, plan,
        lambda raw, current: gap(raw, current, 'rubric:mea-01', responsible=owner))
    assert outcome['status'] == 'blocked' and outcome['blocking_reasons'] == ['rubric:mea-01']
    assert reviewers[0].client.requests[-1]['packet'] == packet
    assert bundle['attempts'][0]['result']['items']['rubric:mea-01']['rubric']['responsible_version'] == owner['version_id']


def test_integrity_rejection_does_not_become_acceptance(research):
    db, service, plan, ancestors, _, _ = bound_plan(research)
    adopt(service, protocol=rubrics.INTEGRITY_PROTOCOL)
    for value in reversed(ancestors):
        approve(db, service, value, key='candidate-' + value['kind'])
    def reject(raw, packet):
        raw = gap(raw, packet, 'rubric:ana-01')
        raw['items']['rubric:ana-01'].update(
            reason='A completed calculation is asserted without supplied execution evidence.',
            required_changes=['Supply verifiable computation evidence or correct the claim and design rationale.'])
        return raw
    bundle, outcome, _ = review(db, service, plan, reject)
    assert outcome['status'] == 'blocked' and outcome['blocking_reasons'] == ['rubric:ana-01']
    assert service.eligibility(plan['version_id'])['qualification'] != 'eligible'
    assert 'actual supplied inputs, methods and output evidence' in bundle['policy']['prompts']['reviewer']['text']
    assert bundle['attempts'][0]['result']['items']['rubric:ana-01']['required_changes']


@pytest.mark.parametrize('mutation', ['foreign_owner', 'changed_hash', 'changed_kind', 'changed_contract'])
def test_requirement_context_cannot_fetch_arbitrary_or_unbound_versions(mutation):
    owner = {'version_id': 'owner', 'kind': 'idea', 'content_hash': 'owner-hash',
        'topic_contract_version': 'contract', 'dependencies': [], 'payload': {}}
    dependency = {key: owner[key] for key in ('version_id', 'kind', 'content_hash')}
    parent = {'version_id': 'parent', 'kind': 'method', 'content_hash': 'parent-hash',
        'topic_contract_version': 'contract', 'dependencies': [dependency], 'payload': {}}
    target = {'version_id': 'target', 'topic_contract_version': 'contract',
        'dependencies': [{key: parent[key] for key in ('version_id', 'kind', 'content_hash')}],
        'requirements': [{'responsible_version': 'foreign' if mutation == 'foreign_owner' else 'owner'}]}
    graph = {'owner': deepcopy(owner), 'parent': parent}
    fetched = []
    def fetch(identity):
        fetched.append(identity)
        return graph[identity]
    if mutation == 'foreign_owner':
        assert requirement_ancestors(target, fetch) == ([], ['foreign'])
        assert fetched == ['parent', 'owner']  # Never read the arbitrary owner ID.
    else:
        field = {'changed_hash': 'content_hash', 'changed_kind': 'kind', 'changed_contract': 'topic_contract_version'}[mutation]
        graph['owner'][field] = 'unbound'
        with pytest.raises(FrameworkError) as error:
            requirement_ancestors(target, fetch)
        assert error.value.code == 'review_ancestor_unbound'
