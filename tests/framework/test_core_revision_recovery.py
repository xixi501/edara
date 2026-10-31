"""Reviewed revisions publish through the original scientific and R2 consumers."""
import json
from copy import deepcopy
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import topic_core as core
from edara.framework.policy.core_revision import context, validate_change
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.failure_recovery import capture
from tests.framework.test_topic_core_gate import harness, ATOMS
from tests.framework.test_research_rounds import research


def isolate(h):
    accepted = core.approved_set(h.db.conn)
    job = start_job(h.db, kind='fixture_task', phase='research', payload={'target': 'e1'})
    view = {'topic_core': {'round_id': accepted['round_id'], 'core_set_id': accepted['record_id']}}
    with job_scope(h.db, job):
        failure = capture(h.db.conn, {'action': 'seek_evidence', 'target': 'e1'}, view,
                          RuntimeError('Unknown local defect with no unrecorded effects'), job_id=job)
        finish_job(h.db, job, status='failed', result=failure)
    return failure


@pytest.mark.parametrize('accepted', [True, False])
@pytest.mark.parametrize('wording', [False, True])
def test_revision_keeps_old_review_and_compatible_assessments(harness, monkeypatch, accepted, wording):
    h = harness
    h.portfolio()
    h.publish('core_exploration', 'e1', verdict='needs_more')
    for atom in ('e2', 'e3'): h.publish('core_exploration', atom)
    old = core.approved_set(h.db.conn)
    before = core.records(h.db.conn)
    isolate(h)
    assert context(h.db.conn, old)['remaining_proposals'] == 2
    response = h.response
    def revised(operation, packet, **kw):
        value = response(operation, packet, **kw)
        if operation == 'core_draft' and packet['review_packet']['artifact'].get('core_recovery'):
            value['items'][0]['role'] = 'supporting'
            value['items'][0]['reason'] = 'Keep source evidence but remove an unresolved technical dependency; this is not refutation'
            if wording:
                for item in value['items'][1:]:
                    item['reason'] = 'Retained in the reviewed revised portfolio; the scientific target is unchanged'
        return value
    monkeypatch.setattr(h, 'response', revised)
    draft = h.publish('core_draft')
    assert core.approved_set(h.db.conn)['record_id'] == old['record_id']
    h.publish('core_review', draft['record_id'], verdict='accepted' if accepted else 'needs_revision')
    current = core.approved_set(h.db.conn)
    assert current['record_id'] == (draft['record_id'] if accepted else old['record_id'])
    assert all(r in core.records(h.db.conn) for r in before)
    assert len(core.records(h.db.conn, kind='core_review')) == 2
    if accepted:
        ready = core.require_ready(h.db.conn)
        assert {m['atom_id'] for m in ready['members']} == {'e2', 'e3'}
        assert h.db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='core_assessment_reuse'")['n'] == 2
        assert len(core.records(h.db.conn, kind='core_exploration')) == 3
        assert core.approved_set(h.db.conn, core_set_id=old['record_id'])['review'] == old['review']
        # A restart reads the same explicit reuse receipts and original votes.
        receipts = [dict(r) for r in h.db.fetchall("SELECT * FROM execution_commands WHERE kind='core_assessment_reuse'")]
        assert core.require_ready(h.db.conn) == ready
        assert [dict(r) for r in h.db.fetchall("SELECT * FROM execution_commands WHERE kind='core_assessment_reuse'")] == receipts
    else:
        assert context(h.db.conn, old)['remaining_proposals'] == 1
        with pytest.raises(FrameworkError): core.require_ready(h.db.conn)
    with pytest.raises(FrameworkError, match='membership'):
        validate_change(old['result'], {'previous_draft': old['result'], 'proposal_number': 2})


def test_changed_member_limitations_require_a_new_assessment(harness, monkeypatch):
    h = harness; h.portfolio()
    h.publish('core_exploration', 'e1', verdict='needs_more')
    for atom in ('e2', 'e3'): h.publish('core_exploration', atom)
    old = core.approved_set(h.db.conn); isolate(h); response = h.response
    def revised(operation, packet, **kw):
        value = response(operation, packet, **kw)
        if operation == 'core_draft' and packet['review_packet']['artifact'].get('core_recovery'):
            value['items'][0]['role'] = 'supporting'
            value['items'][1]['limitations'] = ['A new scientific restriction changes the permitted use']
            value['items'][2]['reason'] = 'Reviewed portfolio explanation changed, with the same science'
        return value
    monkeypatch.setattr(h, 'response', revised)
    draft = h.publish('core_draft'); h.publish('core_review', draft['record_id'])
    view = core.projection(h.db.conn)
    assert {m['atom_id']:m['state'] for m in view['members']} == {'e2':'unreviewed','e3':'sufficient'}
    assert len(core.records(h.db.conn, kind='core_exploration')) == 3
    assert core.approved_set(h.db.conn, core_set_id=old['record_id'])['review'] == old['review']
    with pytest.raises(FrameworkError): core.require_ready(h.db.conn)


@pytest.mark.parametrize('change', ['target', 'exploration', 'source', 'topic', 'questions', 'portfolio'])
def test_reuse_still_rejects_changed_scientific_material(harness, change):
    from edara.framework.policy.core_revision import _compatible
    h = harness; h.portfolio(); h.publish('core_exploration', 'e2')
    original = core.records(h.db.conn, kind='core_exploration')[0]['packet']
    altered = deepcopy(original); packet = altered['review_packet']; material = packet['artifact']
    if change == 'questions': packet['allowed_rq_ids'] = ['changed-question']
    elif change == 'topic': packet['topic'] = {'topic':'changed-topic'}
    elif change == 'source': material['sources'][0]['sections'][0]['text'] += ' Changed content.'
    else: material[{'portfolio':'core_portfolio'}.get(change,change)] = {'changed':True}
    assert not _compatible(original, altered)


def test_revision_count_and_uncovered_question_are_hard_boundaries():
    before = {'items': [{'atom_id': 'a', 'role': 'core', 'rq_ids': ['q1']},
                        {'atom_id': 'b', 'role': 'core', 'rq_ids': ['q2']}]}
    after = deepcopy(before); after['items'][0]['role'] = 'supporting'; after['coverage_gaps'] = []
    with pytest.raises(FrameworkError, match='question'):
        validate_change(after, {'previous_draft': before, 'proposal_number': 1})
    after['coverage_gaps'] = [{'rq_id': 'q1', 'reason': 'Unresolved; access failure is not scientific denial'}]
    validate_change(after, {'previous_draft': before, 'proposal_number': 2})
    with pytest.raises(FrameworkError, match='both'):
        validate_change(after, {'previous_draft': before, 'proposal_number': 3})


def test_recovery_membership_must_discharge_all_frozen_blockers():
    before = {'items': [{'atom_id': 'a', 'role': 'core', 'rq_ids': ['q1']},
                        {'atom_id': 'b', 'role': 'core', 'rq_ids': ['q2']},
                        {'atom_id': 'c', 'role': 'supporting', 'rq_ids': ['q1']}]}
    after = deepcopy(before); after['items'][2]['role'] = 'core'; after['coverage_gaps'] = []
    original = {'previous_draft': before, 'proposal_number': 2}
    # Old accepted/frozen proposals keep their original contract; upgrading
    # cannot invalidate their review or return their spent proposal slots.
    validate_change(after, original)
    current = {**original, 'required_noncore_ids': ['a', 'b']}
    with pytest.raises(FrameworkError, match='Exhausted or isolated'):
        validate_change(after, current)
    after['items'][0]['role'] = 'supporting'
    with pytest.raises(FrameworkError, match='Exhausted or isolated'):
        validate_change(after, current)
    after['items'][1]['role'] = 'excluded'
    with pytest.raises(FrameworkError, match='question'):
        validate_change(after, current)
    after['coverage_gaps'] = [{'rq_id': 'q2', 'reason': 'No usable route; not a scientific refutation'}]
    validate_change(after, current)


def test_no_progress_receipt_survives_restart_without_new_scientific_review(harness, monkeypatch):
    h = harness; h.portfolio(); isolate(h)
    old = core.approved_set(h.db.conn)
    assert context(h.db.conn, old)['required_noncore_ids'] == ['e1']
    original = h.response
    def unrelated_change(operation, packet, **kwargs):
        result = original(operation, packet, **kwargs)
        if operation == 'core_draft':
            # A change to a healthy member leaves the frozen blocker required.
            result['items'][1]['role'] = 'supporting'
        return result
    monkeypatch.setattr(h, 'response', unrelated_change)
    for remaining in (1, 0):
        with pytest.raises(FrameworkError, match='Exhausted or isolated'):
            h.publish('core_draft')
        assert context(h.db.conn, old)['remaining_proposals'] == remaining
        assert core.approved_set(h.db.conn)['record_id'] == old['record_id']
    assert len(core.records(h.db.conn, kind='core_review')) == 1
    receipts = [dict(r) for r in h.db.fetchall("SELECT * FROM execution_commands WHERE kind='core_proposal_rejected'")]
    assert len(receipts) == 2
    with pytest.raises(FrameworkError): core.action_packet(h.db.conn, 'core_draft')
    assert [dict(r) for r in h.db.fetchall("SELECT * FROM execution_commands WHERE kind='core_proposal_rejected'")] == receipts


def test_unchanged_paid_proposals_cannot_restart_the_revision_counter(harness):
    h=harness;h.portfolio();isolate(h)
    old=core.approved_set(h.db.conn)
    for remaining in (1,0):
        with pytest.raises(FrameworkError,match='membership'):
            h.publish('core_draft')
        assert context(h.db.conn,old)['remaining_proposals']==remaining
        assert core.approved_set(h.db.conn)['record_id']==old['record_id']
    with pytest.raises(FrameworkError):core.action_packet(h.db.conn,'core_draft')
    assert len(core.records(h.db.conn,kind='core_review'))==1


def test_recovered_task_does_not_trigger_core_replacement(harness):
    h=harness;h.portfolio();failure=isolate(h)
    old=core.approved_set(h.db.conn)
    assert context(h.db.conn,old)
    finish_job(h.db,failure['job_id'],result={'status':'done'})
    assert context(h.db.conn,old) is None


@pytest.mark.parametrize('covered_rounds', [0, 1, 2])
def test_revision_waits_for_actual_search_coverage_not_one_assessment_per_round(harness, monkeypatch, covered_rounds):
    from edara.framework.policy import research_scope
    h = harness; h.portfolio()
    h.traces['e1']['reuse_manifest'] = {'target_sha256': h.traces['e1']['queries'][0]['target_sha256'],
        'needs': [{'need_id': 'need-e1', 'rounds': [
            {'job_id': 'search-'+str(i), 'status': 'done'} for i in range(covered_rounds)]}]}
    h.publish('core_exploration', 'e1', verdict='needs_more')
    monkeypatch.setattr(research_scope, 'current', lambda *a, **kw: research_scope.focused())
    monkeypatch.setattr(research_scope, 'core_usage', lambda conn, atom, **kw:
        dict(queries=7, rounds=2, evaluations=1, latest_verdict='needs_more') if atom == 'e1' else
        dict(queries=0, rounds=0, evaluations=0, latest_verdict=None))
    monkeypatch.setattr(research_scope, 'stage_usage', lambda *a, **kw: {'queries': 7})
    result = context(h.db.conn, core.approved_set(h.db.conn))
    if covered_rounds == 2:
        assert result['reasons'][0]['atom_id'] == 'e1'
        assert result['reasons'][0]['reason'] == 'atom_evidence_core_round_limit'
        assert result['reasons'][0]['scientific_rejection'] is False
    else:
        assert result is None


def test_exhausted_initial_search_cannot_wait_for_an_ineligible_evaluation(harness, monkeypatch):
    from edara.framework.policy import research_scope
    h = harness; h.portfolio()
    monkeypatch.setattr(research_scope, 'current', lambda *a, **kw: research_scope.focused())
    monkeypatch.setattr(research_scope, 'core_usage', lambda conn, atom, **kw:
        dict(queries=3, rounds=2, evaluations=0, latest_verdict=None) if atom == 'e1' else
        dict(queries=0, rounds=0, evaluations=0, latest_verdict=None))
    monkeypatch.setattr(research_scope, 'stage_usage', lambda *a, **kw: {'queries': 3})
    result = context(h.db.conn, core.approved_set(h.db.conn))
    assert result['reasons'][0]['atom_id'] == 'e1'
    assert result['reasons'][0]['scientific_rejection'] is False
    assert not research_scope.evaluation_allowed(h.db.conn, 'e1')
