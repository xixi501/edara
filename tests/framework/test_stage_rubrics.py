"""Canonical rubric coverage, stage duties, frozen history and original R1 gates."""
from copy import deepcopy
import json

import jsonschema
import pytest

from edara.framework.design.rubrics_data import SPEC
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import _review
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.offers import offers_from_view
from edara.framework.research import rubrics
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, ReviewRequest
from edara.framework.research.policy import PLAN_POLICY, active_policy
from edara.framework.research.reviews import get_bundle, run_bundle, _validate_output
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_versions import research, approve, idea_request


def adopt(service, key='restore-canonical-rubric', *, protocol=rubrics.LEGACY_PROTOCOL):
    before = service.conn.total_changes
    preview = service.review_policy_preview(active_policy(service.conn), rubric_policy=protocol)
    assert service.conn.total_changes == before and preview['applicable'], preview
    assert preview['assessments'] == []  # Existing opinions contain no inferred rubric judgments.
    return service.apply_review_policy(preview, idempotency_key=key,
        execution_context=ExecutionContext(source='test', actor='explicit-human-rubric-choice'))


def seed(research):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context=ExecutionContext(source='test', actor='fixture'))
    idea = service.create_version(idea_request(contract))
    adopt(service)
    return db, service, idea


def review(db, service, version, edit=None, key='rubric-review'):
    reviewers = fake_reviewers(db)
    if edit:
        original = reviewers[0].client.response
        reviewers[0].client.response = lambda request: edit(original(request), request['packet'])
    policy = service.review_policy(version['version_id'], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=version['version_id'],
        expected_head=version['version_id'], expected_topic_contract_version=version['topic_contract_version'],
        idempotency_key=key, mode='fake', execution_context=ExecutionContext(source='test', actor='reviewer')), policy)
    outcome = run_bundle(db, bundle['bundle_id'], reviewers)
    return get_bundle(db.conn, bundle['bundle_id']), outcome, reviewers


def test_full_original_rubric_reaches_each_live_shaped_stage_and_old_votes_are_preserved(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, sibling = chain(db, service, contract, science)
        approve(db, service, plan)
        versions = []
        value = plan
        while value:
            versions.append(value)
            value = service.get_version(value['dependencies'][0]['version_id']) if value['dependencies'] else None
    old = [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles ORDER BY rowid')]
    budget = RuntimeService(db.conn).budget()
    previous_snapshot = service.snapshot()
    adopted = adopt(service)
    assert service.snapshot()['snapshot_token'] != previous_snapshot['snapshot_token']
    assert service.snapshot()['review_rubrics']['adoption_id'] == adopted['idempotency_key']
    assert adopted['rubric_policy']['spec_sha256'] == rubrics.descriptor(rubrics.LEGACY_PROTOCOL)['spec_sha256']
    assert service.eligibility(versions[-1]['version_id'])['qualification'] != 'eligible'
    counts = {'idea':1, 'method':1, 'proposal':3, 'experiment_plan':1}
    for version in reversed(versions):
        packet = service.review_packet(version['version_id'])
        assert packet['canonical_rubrics']['spec'] == SPEC
        expected = {'rubric:'+item['criterion_id'] for item in SPEC['criteria']}
        assert expected <= set(packet['required_criteria']) and len(expected) == 14
        bundle, outcome, reviewers = review(db, service, version, key='canonical-'+version['kind'])
        assert outcome['status'] == 'pass', outcome
        assert outcome['completed_reviewers'] == counts[version['kind']]
        assert service.eligibility(version['version_id'])['qualification'] == 'eligible'
        for reviewer in reviewers[:counts[version['kind']]]:
            delivered = reviewer.client.requests[-1]['packet']
            assert delivered['canonical_rubrics']['spec'] == SPEC
            result = reviewer.client.response({'role':'reviewer','packet':delivered})
            jsonschema.validate(result, _review({'packet':delivered}, False))
            assert expected <= set(result['items'])
        assert 'original fourteen v1 criteria' in bundle['policy']['prompts']['reviewer']['text']
    assert [dict(db.fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?',(r['bundle_id'],))) for r in old] == old
    assert RuntimeService(db.conn).budget() == budget


def test_a_current_rubric_gap_blocks_early_stage_and_remains_visible_to_policy(research):
    db, service, idea = seed(research)
    def gap(raw, packet):
        item = raw['items']['rubric:dat-02']
        item.update(verdict='insufficient', required_changes=['Define the independent reference basis.'])
        item['rubric'].update(level='major_gap', required_by='idea_to_method', verification_stage='design')
        return raw
    bundle, result, _ = review(db, service, idea, gap)
    assert result['items']['rubric:dat-02']['blocking']
    qualification = service.eligibility(idea['version_id'])
    assert qualification['qualification'] != 'eligible' and 'rubric:dat-02' in qualification['blocking_reasons']
    from edara.framework.policy.science import PolicyScienceService
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(idea['topic_contract_version'])
    science.sync_families()
    finding = next(p for p in snapshot(db.conn)['problems'] if p.get('criterion') == 'rubric:dat-02')
    assert finding['blocking_current'] and finding['feedback'][0]['votes'][0]['rubric']['responsible_version'] == idea['version_id']


def test_future_duty_is_retained_as_a_real_obligation_without_claiming_it_passed(research):
    db, service, idea = seed(research)
    def future(raw, packet):
        item = raw['items']['rubric:res-02']
        item.update(verdict='insufficient', required_changes=['Verify the declared resource during preparation.'])
        item['rubric'].update(level='pending', applicability='future',
                              required_by='plan_to_execution', verification_stage='preparation')
        return raw
    _, result, _ = review(db, service, idea, future)
    finding = result['items']['rubric:res-02']
    assert result['status'] == 'pass' and not finding['passed'] and not finding['blocking']
    assert any(x['text'].startswith('rubric:res-02:') and x['required_by']=='plan_to_execution'
               and x['verification_stage']=='preparation' for x in result['carried_limits'])
    assert service.eligibility(idea['version_id'])['qualification'] == 'eligible'


@pytest.mark.parametrize('defect', ['missing_item','missing_definition','changed_anchor','foreign_responsibility',
    'nonexistent_field','future_current_deadline','future_without_change','positive_gap','missing_grade','omit_current_gap_deadline'])
def test_incomplete_forged_or_deferred_current_findings_cannot_qualify(research, defect):
    db, service, idea = seed(research)
    packet = service.review_packet(idea['version_id'])
    raw = fake_reviewers(db)[0].client.response({'role':'reviewer','packet':packet})
    item = raw['items']['rubric:dat-02']
    if defect == 'missing_item': raw['items'].pop('rubric:dat-02')
    elif defect == 'missing_definition': packet['canonical_rubrics']['spec']['criteria'].pop()
    elif defect == 'changed_anchor': packet['canonical_rubrics']['spec']['criteria'][0]['anchors']['major_gap'] = 'Invented replacement.'
    elif defect == 'foreign_responsibility': item['rubric']['responsible_version'] = 'foreign-version'
    elif defect == 'nonexistent_field': item['artifact_refs'] = ['packet:/target/payload/invented']
    elif defect in {'future_current_deadline','future_without_change'}:
        item.update(verdict='insufficient', required_changes=['Resolve the current missing definition.'] if defect=='future_current_deadline' else [])
        item['rubric'].update(level='pending', applicability='future', verification_stage='design',
            required_by='idea_to_method' if defect=='future_current_deadline' else 'method_to_proposal')
    elif defect == 'positive_gap': item['rubric']['level'] = 'major_gap'
    elif defect == 'missing_grade': item.pop('rubric')
    elif defect == 'omit_current_gap_deadline':
        item.update(verdict='partial', required_changes=['Resolve the current gap.'])
        item['rubric'].update(level='major_gap')
    with pytest.raises(FrameworkError):
        rubrics.validate_packet(packet)
        _validate_output(raw, packet['required_criteria'], packet, arbiter=False)


def test_adoption_is_scoped_and_cannot_be_activated_by_a_model(research, monkeypatch):
    db, service, _ = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test','actor':'fixture'})
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.LEGACY_PROTOCOL)
    with pytest.raises(FrameworkError, match='explicit human'):
        service.apply_review_policy(preview, idempotency_key='model-adopt', execution_context={'source':'system','actor':'model'})
    assert rubrics.active(db.conn) is None
    receipt = adopt(service)
    assert rubrics.active(db.conn)['adoption_id'] == receipt['idempotency_key']
    monkeypatch.setattr('edara.framework.policy.research_rounds.scope_id', lambda conn:'other-round')
    assert rubrics.active(db.conn) is None


def test_queued_old_review_keeps_its_frozen_packet_when_new_contract_is_adopted(research):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test','actor':'fixture'})
    idea = service.create_version(idea_request(contract)); reviewers = fake_reviewers(db)
    policy = service.review_policy(idea['version_id'], reviewers=[r.descriptor() for r in reviewers])
    original = service.prepare_review(ReviewRequest(version_id=idea['version_id'],expected_head=idea['version_id'],
        expected_topic_contract_version=contract['version_id'], idempotency_key='old-unstarted-review', mode='fake',
        execution_context=ExecutionContext(source='test',actor='reviewer')),policy)
    before = deepcopy(original['packet']); adopt(service)
    result = run_bundle(db, original['bundle_id'], reviewers)
    assert result['status']=='pass' and reviewers[0].client.requests[-1]['packet']==before
    assert 'canonical_rubrics' not in before
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'


def test_repeating_adoption_replays_same_receipt_but_cannot_resample_with_a_new_key(research):
    db, service, _ = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test','actor':'fixture'})
    request = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.LEGACY_PROTOCOL)
    context = {'source':'test','actor':'fixture'}
    original = service.apply_review_policy(request, idempotency_key='restore-canonical-rubric', execution_context=context)
    budget = RuntimeService(db.conn).budget()
    assert service.apply_review_policy(request, idempotency_key='restore-canonical-rubric',
        execution_context=context) == original
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.LEGACY_PROTOCOL)
    assert not preview['applicable'] and 'rubric_policy_already_adopted' in preview['blocking_reasons']
    with pytest.raises(FrameworkError, match='already_adopted'):
        service.apply_review_policy(preview, idempotency_key='another-adoption',
            execution_context={'source':'test','actor':'fixture'})
    assert RuntimeService(db.conn).budget() == budget


def test_author_fingerprint_binds_the_adopted_scientific_contract(research):
    from edara.framework.policy.author_review import author_work_fingerprint
    from tests.framework.test_author_packet_reuse import setup_actions
    db, service, _, actions, decision = setup_actions(research)
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='author-plan-policy',
        execution_context={'source':'test','actor':'fixture'})
    previous = actions._author_packet(decision)
    original_hash = author_work_fingerprint(previous)
    adopt(service)
    current = actions._author_packet(decision)
    assert current['authoring_rubrics']['spec'] == SPEC
    assert author_work_fingerprint(current) != original_hash
    assert author_work_fingerprint(previous) == original_hash


def test_after_adoption_review_routing_starts_at_earliest_unqualified_ancestor(research):
    from edara.framework.policy.author_review import pending
    from tests.framework.test_author_review_routing import saved_author
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        chain_versions = [plan]
        while chain_versions[-1]['dependencies']:
            chain_versions.append(service.get_version(chain_versions[-1]['dependencies'][0]['version_id']))
        for index, version in enumerate(reversed(chain_versions)):
            saved_author(db, version, 'ordered-author-'+str(index+1))
    adopt(service)
    for version in reversed(chain_versions):
        scheduled = pending(db.conn, service)
        assert scheduled and scheduled[0]['version_id'] == version['version_id']
        review(db, service, version, key='ordered-'+version['kind'])
