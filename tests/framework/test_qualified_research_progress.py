"""Qualified stages advance; actual new facts reuse the existing reopening ledger."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.store import canonical
from edara.framework.policy import reopening
from edara.framework.policy.action_contract import decision_diagnostics
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.offers import offers_from_view, offer_to_decision
from edara.framework.policy.selection_packet import selection_packet
from edara.framework.policy.validator import validate_research
from edara.framework.research.models import VersionRequest, ExecutionContext
from tests.framework.test_policy_experiments import qualified_proposal
from tests.framework.test_policy_offers import view
from tests.framework.test_research_versions import research, approve


def qualified(research):
    db, service, contract = research
    qualified_proposal(db, service, contract)
    observation = view(research)
    observation['qualified_reopen_protocol'] = reopening.RESEARCH_PROTOCOL
    return observation


def new_evidence(db, identity, *, claim=None, status='admitted'):
    original = dict(db.fetchone("SELECT * FROM evidence WHERE evidence_id='e1'"))
    copied = {**original, 'evidence_id': identity, 'status': status,
              'created_at': (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()}
    if claim:
        copied['claim'] = claim
    db.execute('INSERT INTO evidence(' + ','.join(copied) + ') VALUES(' + ','.join('?' for _ in copied) + ')',
               tuple(copied.values()))
    db.conn.commit()


def reopened(observation, target, source, field):
    observation['plan_reopen_candidates'] = [source]
    offer = next(o for o in offers_from_view(observation) if o.operation == 'reopen' and o.target_version == target)
    assert 'qualified '+offer.artifact_kind in offer.summary
    assert 'before rebuilding dependent artifacts' in offer.summary
    trigger = next(k for k, v in offer.catalog.items() if v['kind'] == 'design_trigger')
    task = {'problem_refs': [], 'evidence_refs': [k for k, v in offer.catalog.items() if v['kind'] == 'evidence'],
        'change': 'Revise the precise scientific definition affected by the new fact.',
        'approach': 'Retain other accepted judgments and require a new independent Review.',
        'expected_information': 'A scientific revision accountable to the new saved fact.',
        'reopen_basis': {'target_version': target, 'trigger_kind': source['trigger_kind'], 'trigger_ref': trigger,
                         'affected_fields': [field], 'reason': 'The saved new fact changes this definition.'}}
    assert offer.enabled, offer.blocking_reasons
    assert Draft202012Validator(offer.task_schema).is_valid(task)
    decision = offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': task['change'], 'research_task': task})
    assert validate_research(decision, observation, remaining_microusd=100000) == []
    return offer, task, decision


def test_all_qualified_stages_block_same_basis_revisions_and_preserve_historical_menu(research):
    observation = qualified(research)
    original = deepcopy(observation)
    original.pop('qualified_reopen_protocol')
    legacy = offers_from_view(original)
    offers = offers_from_view(observation)
    kinds = set()
    for offer in offers:
        if offer.action == 'author_artifact' and offer.target_version and offer.operation in {'revise', 'fork'}:
            kinds.add(offer.artifact_kind)
            assert not offer.enabled and 'qualified_research_requires_new_basis' in offer.blocking_reasons
            with pytest.raises(FrameworkError):
                offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Repeat an already accepted limitation.', 'research_task': {}})
    assert kinds == {'idea', 'method', 'proposal'}
    for predecessors, child in [({'idea'}, 'method'), ({'idea', 'method'}, 'proposal')]:
        earlier = deepcopy(observation)
        earlier['research']['artifacts'] = [v for v in earlier['research']['artifacts'] if v['kind'] in predecessors]
        assert any(o.enabled and o.artifact_kind == child and o.operation == 'create' for o in offers_from_view(earlier))
    assert any(o.enabled and o.operation == 'revise' for o in legacy)
    assert offers_from_view(original) == legacy
    wire = selection_packet(offers, observation)
    assert wire['observation']['qualified_reopen_protocol'] == reopening.RESEARCH_PROTOCOL


def test_current_frontier_only_blocks_gratuitous_new_idea(research):
    observation = qualified(research)
    versions = observation['research']['artifacts']
    observation['research_tree'] = {'active_version_ids': [v['version_id'] for v in versions]}
    assert reopening.advancing(observation)
    proposal = next(v for v in versions if v['kind'] == 'proposal')
    proposal['eligibility']['qualification'] = 'ineligible'
    assert not reopening.advancing(observation)  # A failed descendant can require another route.
    observation.pop('qualified_reopen_protocol')
    proposal['eligibility']['qualification'] = 'eligible'
    assert not reopening.advancing(observation)


@pytest.mark.parametrize('kind,field', [('idea', 'mechanism'), ('method', 'steps'), ('proposal', 'validation')])
def test_new_evidence_binds_schema_compiler_dispatch_and_one_existing_admission(research, kind, field):
    observation = qualified(research)
    db, service, _ = research
    target = next(v['version_id'] for v in observation['research']['artifacts'] if v['kind'] == kind)
    before = deepcopy(service.get_version(target))
    new_evidence(db, 'same-content')
    new_evidence(db, 'rejected-content', claim='A different rejected claim.', status='rejected')
    assert reopening.candidates(db.conn, target) == []
    new_evidence(db, 'new-content', claim='An independently admitted observation with a new boundary.')
    source, = reopening.candidates(db.conn, target)
    assert source['trigger_ref'] == 'new-content'
    observation = view(research) | {'qualified_reopen_protocol': reopening.RESEARCH_PROTOCOL}
    offer, task, decision = reopened(observation, target, source, field)
    value = decision.model_dump(mode='json')
    assert value['parameters']['reopen_source_sha256'] == source['source_sha256']
    assert 'new-content' in value['evidence_refs']
    assert reopening.source_for_basis(db.conn, value['parameters']['reopen_basis'])['body']['evidence_id'] == 'new-content'
    for invalid in ['unknown-scientific-field', 'version_id']:
        bad = deepcopy(task)
        bad['reopen_basis']['affected_fields'] = [invalid]
        assert not Draft202012Validator(offer.task_schema).is_valid(bad)
        with pytest.raises(FrameworkError):
            offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': task['change'], 'research_task': bad})
    forged = deepcopy(value)
    forged['parameters']['reopen_source_sha256'] = 'changed'
    assert any(d['code'] == 'qualified_plan_reopen_source_changed' for d in decision_diagnostics(forged, observation))
    with execution_scope(db, kind='policy', config={'mode': 'fake'}, budget_microusd=100000):
        job = start_job(db, kind='reopen-fixture', phase='research', payload={'decision': value})
        with job_scope(db, job):
            reopening.verify_reopen(db.conn, value)
            with pytest.raises(FrameworkError):
                reopening.verify_reopen(db.conn, forged)
            with db.transaction() as conn:
                conn.execute('INSERT INTO policy_science_admissions VALUES(?,?,?,?,?,?,?,?)',
                    ('new-fact-admission', job, 'original-step', 'original-family', None, 'original-fingerprint',
                     canonical({'decision': value}), datetime.now(timezone.utc).isoformat()))
            reopening.verify_reopen(db.conn, value)  # Same owning action may resume.
        assert reopening.candidates(db.conn, target) == []
        other = start_job(db, kind='new-step', phase='research', payload={'decision': value})
        with job_scope(db, other), pytest.raises(FrameworkError, match='already owns'):
            reopening.verify_reopen(db.conn, value)
    assert service.get_version(target) == before
    assert service.eligibility(target)['qualification'] == 'eligible'


@pytest.mark.parametrize('overrides,qualification', [
    ({'rq:rq-1': 'partial'}, 'ineligible'),
    ({'rq:rq-1': 'partial', 'grounding': 'insufficient'}, 'undetermined'),
    ({'grounding': 'insufficient'}, 'undetermined'),
])
def test_downstream_scientific_failure_can_reopen_qualified_ancestor_without_erasing_review(
        research, overrides, qualification):
    observation = qualified(research)
    db, service, contract = research
    idea = next(v for v in observation['research']['artifacts'] if v['kind'] == 'idea')
    method = next(v for v in observation['research']['artifacts'] if v['kind'] == 'method')
    original_review = deepcopy(service.eligibility(idea['version_id']))
    changed = service.create_version(VersionRequest(artifact_id=method['artifact_id'], kind='method',
        expected_head=method['version_id'], dependency_version_ids=tuple(d['version_id'] for d in method['dependencies']),
        topic_contract_version=contract['version_id'], idempotency_key='new-method-boundary',
        reason='Develop a concrete downstream comparison.', execution_context=ExecutionContext(source='test', actor='author'),
        payload={**method['payload'], 'steps': [*method['payload']['steps'], 'Compare the previously untested boundary.']}))
    assert not reopening.candidates(db.conn, idea['version_id'])  # Unreviewed text is not an independent finding.
    negative = approve(db, service, changed, overrides=overrides)
    assert negative['qualification'] == qualification and negative['review_completed']
    source, = reopening.candidates(db.conn, idea['version_id'])
    assert source['trigger_kind'] == 'review_finding' and source['trigger_ref'] == negative['review_bundle_id']
    observation = view(research) | {'qualified_reopen_protocol': reopening.RESEARCH_PROTOCOL}
    _, _, decision = reopened(observation, idea['version_id'], source, 'mechanism')
    stored = reopening.source_for_basis(db.conn, decision.parameters['reopen_basis'])
    assert stored['body']['binding']['version_id'] == changed['version_id']
    assert service.eligibility(idea['version_id']) == original_review
    assert service.eligibility(changed['version_id']) == negative
    offers = offers_from_view(observation)
    assert any(o.enabled and o.operation == 'revise' and o.target_version == changed['version_id'] for o in offers)


def test_explicit_human_change_uses_existing_request_binding(research):
    observation = qualified(research)
    db, _, _ = research
    from edara.framework.policy.science import PolicyScienceService
    science = PolicyScienceService(db.conn)
    target = next(v['version_id'] for v in observation['research']['artifacts'] if v['kind'] == 'idea')
    with execution_scope(db, kind='research_response', source='human', actor='fixture-user', config={'mode': 'fake'}):
        request = science.request_user_input({'status': 'needs_user_decision', 'question': 'Change this exact research definition?',
            'reason': 'An explicit scientific choice is requested.', 'expected_mandate_version': science.mandate()['mandate_version'],
            'plan_version_id': target, 'idempotency_key': 'explicit-research-change'})
        response = science.respond(request['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
            idempotency_key='human-research-change', actor='fixture-user',
            answer={'resolution': 'revise_research', 'reason': 'Change the declared comparison boundary.'})
    source, = reopening.candidates(db.conn, target)
    assert source['trigger_kind'] == 'user_change' and source['trigger_ref'] == response['response_id']


@pytest.mark.parametrize('kind,field', [('idea', 'mechanism'), ('method', 'steps'), ('proposal', 'validation')])
def test_reopening_dispatch_consumes_own_admission_and_new_version_requires_independent_review(research, kind, field):
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.research.fake import FakeStageClient, fake_reviewers
    from tests.framework.test_policy_actions import dispatch
    observation = qualified(research)
    db, service, _ = research
    target = next(v for v in observation['research']['artifacts'] if v['kind'] == kind)
    before = deepcopy(service.get_version(target['version_id']))
    saved_reviews = [dict(r) for r in db.fetchall('SELECT * FROM research_review_attempts ORDER BY rowid')]
    new_evidence(db, 'new-content', claim='An independently admitted observation with a new boundary.')
    source, = reopening.candidates(db.conn, target['version_id'])
    observation = view(research) | {'qualified_reopen_protocol': reopening.RESEARCH_PROTOCOL}
    _, _, decision = reopened(observation, target['version_id'], source, field)
    class Author(FakeStageClient):
        def response(self, packet):
            assert packet['reopen_source']['trigger_ref'] == 'new-content'
            value = deepcopy(packet['target'])
            if isinstance(value[field], list):
                value[field].append('Evaluate the new observation under its explicit boundary.')
            else:
                value[field] += ' Evaluate the new observation under its explicit boundary.'
            return value
    author = Author(db)
    dispatcher = Dispatcher(db.path.parent, mode='fake', p2_clients={'idea': author, 'method': author},
                            p3_editor=author, reviewers=fake_reviewers(db))
    result = dispatch(db, dispatcher, decision, key='new-fact-reopen')
    assert result['status'] == 'done', result
    assert len(author.requests) == 1
    changed = service.get_version(result['version_id'])
    assert changed['version_id'] != target['version_id'] and changed['parent_version_id'] == target['version_id']
    assert service.eligibility(changed['version_id'])['qualification'] == 'undetermined'
    assert [dict(r) for r in db.fetchall('SELECT * FROM research_review_attempts ORDER BY rowid')] == saved_reviews
    assert service.get_version(target['version_id']) == before
    assert approve(db, service, changed, overrides={'rq:rq-1': 'partial'})['qualification'] == 'ineligible'
    assert [dict(r) for r in db.fetchall('SELECT * FROM research_review_attempts ORDER BY rowid')][:len(saved_reviews)] == saved_reviews
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions WHERE json_extract(data_json,'$.decision.parameters.reopen_basis.trigger_ref')='new-content'")['n'] == 1
