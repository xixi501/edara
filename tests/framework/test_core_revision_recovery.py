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
def test_revision_keeps_old_review_and_compatible_assessments(harness, monkeypatch, accepted):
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
    else:
        assert context(h.db.conn, old)['remaining_proposals'] == 1
        with pytest.raises(FrameworkError): core.require_ready(h.db.conn)
    with pytest.raises(FrameworkError, match='membership'):
        validate_change(old['result'], {'previous_draft': old['result'], 'proposal_number': 2})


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
