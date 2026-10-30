"""Source access recovery revises membership through the real independent gate."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import topic_core as core, topic_core_materials as materials
from edara.framework.policy import topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.research_tree import _resolved_source_failure
from tests.framework.test_core_source_selection import selected_round, research


def prepare(h, monkeypatch, *, keep=True):
    blocked='carried-paper:auxiliary-paper-0'
    h.selected_ids={blocked,'carried-paper:p'} if keep else {blocked}
    h.publish('paper_selection')
    draft=h.publish('core_sources_draft')
    h.publish('core_sources_review',draft['record_id'])
    download=start_job(h.db,kind='admission_download',phase='scout',payload={'url':'https://example.org/unavailable.pdf'})
    execution=h.db.fetchone('SELECT execution_id FROM jobs WHERE job_id=?',(download,))['execution_id']
    receipt={'protocol':'public-source-http/v1','classification':'transport_failed',
             'job_id':download,'execution_id':execution,'hit_id':blocked}
    h.db.event('scout','public_source_http_receipt',download,receipt)
    finish_job(h.db,download,status='blocked',error=FrameworkError('public_source_blocked','Unavailable fixture source'))
    waits=[{'source_ref':blocked,'blocking':True,'status':'access_blocked',
            'retry_eligible':False,'requested_url':'https://example.org/unavailable.pdf',
            'download_job_id':download,'receipt':receipt}]
    monkeypatch.setattr('edara.framework.policy.source_reading.public_source_waits',lambda *a,**k:deepcopy(waits))
    return blocked,waits,core.approved_sources(h.db.conn)


@pytest.mark.parametrize('keep',[True,False])
def test_drop_or_replace_requires_new_independent_review_and_keeps_history(selected_round,monkeypatch,keep):
    h=selected_round
    blocked,waits,previous=prepare(h,monkeypatch,keep=keep)
    saved={t:[dict(r) for r in h.db.fetchall('SELECT * FROM '+t)] for t in
           ('policy_topic_core_records','calls','execution_attempts','events')}
    old_budget=RuntimeService(h.db.conn).budget()
    view=core.projection(h.db.conn)
    assert view['stage']=='core_sources_revision'
    assert [x['operation'] for x in view['operations']]==['core_sources_draft']
    packet=core.action_packet(h.db.conn,'core_sources_draft')
    context=packet['review_packet']['artifact']['source_recovery']
    assert context['previous_draft_id']==previous['record_id']
    assert context['blocked_sources'][0]['candidate_id']==blocked
    with pytest.raises(FrameworkError,match='Unavailable sources'):
        contracts.validate_core_sources(h.response('core_sources_draft',packet),packet)
    h.selected_ids={'carried-paper:p'}
    draft=h.publish('core_sources_draft')
    view=core.projection(h.db.conn)
    assert view['stage']=='core_sources_review' and view['source_selection']['status']=='drafted'
    assert core.approved_sources(h.db.conn)['record_id']==previous['record_id']
    failed={'job_id':waits[0]['download_job_id'],'kind':'admission_download'}
    assert not _resolved_source_failure(h.db.conn,failed)
    with pytest.raises(FrameworkError):core.action_packet(h.db.conn,'core_draft')
    review=core.action_packet(h.db.conn,'core_sources_review',draft['record_id'])
    assert review['review_packet']['artifact']['source_recovery']==context
    h.publish('core_sources_review',draft['record_id'])
    assert core.approved_sources(h.db.conn)['record_id']==draft['record_id']
    assert core.projection(h.db.conn)['stage']=='core_selection'
    assert _resolved_source_failure(h.db.conn,failed)
    assert h.db.fetchone('SELECT status FROM jobs WHERE job_id=?',(failed['job_id'],))['status']=='blocked'
    assert core.approved_set(h.db.conn) is None
    for table, rows in saved.items():
        current=[dict(r) for r in h.db.fetchall('SELECT * FROM '+table)]
        assert all(row in current for row in rows)
    budget=RuntimeService(h.db.conn).budget()
    assert budget['limit_microusd']==old_budget['limit_microusd']
    assert budget['settled_cost_microusd']>=old_budget['settled_cost_microusd']
    assert budget['unknown_hold_microusd']==old_budget['unknown_hold_microusd']
    assert waits[0]['blocking'] and waits[0]['status']=='access_blocked'


def test_retry_after_wait_does_not_replace_sources(selected_round,monkeypatch):
    h=selected_round
    _,waits,previous=prepare(h,monkeypatch)
    waits[0].update(status='waiting',retry_eligible=True)
    assert materials.source_recovery(h.db.conn,previous['round_id'],previous) is None
    with pytest.raises(FrameworkError,match='Accepted core sources'):
        core.action_packet(h.db.conn,'core_sources_draft')


def test_all_candidates_unavailable_has_explicit_bounded_stop(selected_round,monkeypatch):
    h=selected_round
    _,waits,previous=prepare(h,monkeypatch)
    waits[:]=[{**waits[0],'source_ref':c['candidate_id']} for c in materials.selection_candidates(h.db.conn,previous['round_id'])]
    view=core.projection(h.db.conn)
    assert view['stage']=='source_reading'
    assert view['source_recovery']['status']=='no_accessible_candidates'
    assert view['source_recovery']['available_candidate_count']==0 and not view['operations']
    assert not view['usable_for_idea']


def test_rejected_replacements_are_bounded_and_never_accepted(selected_round,monkeypatch):
    h=selected_round
    _,_,previous=prepare(h,monkeypatch)
    for number in range(materials.SOURCE_RECOVERY_LIMIT):
        h.selected_ids={'carried-paper:p','carried-paper:auxiliary-paper-'+str(number+1)}
        draft=h.publish('core_sources_draft')
        assert core.projection(h.db.conn)['stage']=='core_sources_review'
        h.publish('core_sources_review',draft['record_id'],verdict='needs_revision')
        assert core.approved_sources(h.db.conn)['record_id']==previous['record_id']
    view=core.projection(h.db.conn)
    assert view['source_recovery']['status']=='exhausted' and not view['operations']
    assert view['stage']=='source_reading' and not view['usable_for_idea']
    with pytest.raises(FrameworkError,match='exhausted'):
        core.action_packet(h.db.conn,'core_sources_draft')


def test_frozen_core_cannot_be_replaced_after_access_failure(selected_round,monkeypatch):
    h=selected_round
    h.publish('paper_selection')
    draft=h.publish('core_sources_draft');h.publish('core_sources_review',draft['record_id'])
    draft=h.publish('core_draft');h.publish('core_review',draft['record_id'])
    with pytest.raises(FrameworkError,match='Accepted core sources'):
        core.action_packet(h.db.conn,'core_sources_draft')
