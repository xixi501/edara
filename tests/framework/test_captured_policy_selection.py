"""Captured selection replay tolerates only unrelated menu evolution, never resends."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.selection_packet import verify_saved_selection
from tests.framework.test_topic_core_gate import harness,research


def captured(harness):
    db=harness.db;view=snapshot(db.conn,budget_microusd=1000000)
    offers=offers_from_view(view);chosen=next(x for x in offers if x.action=='organize_evidence' and x.enabled)
    response={'offer_id':chosen.offer_id,'reason':'Organize this exact Topic source portfolio.',
              'research_task':{'purpose':'Record the current Topic source dispositions.'}}
    harness.outputs.append(response)
    model=PolicyModel(harness.client)
    job=start_job(db,kind='policy',phase='policy',payload={'observation':view})
    with job_scope(db,job):
        selected=model.select([x.model_dump(mode='json') for x in offers],view,job_id=job)
    origin=harness.client.last_call_id
    operation=OperationService(db.conn).get(origin)
    evolved=[x.model_copy(update={'summary':x.summary+' Current unrelated rule description.'})
             if x.offer_id!=chosen.offer_id else x for x in offers]
    with pytest.raises(FrameworkError):verify_saved_selection(operation['request'],evolved,view)
    return db,model,job,origin,operation,view,evolved,chosen,selected


def test_complete_captured_selection_replays_unchanged_selected_offer_without_send(harness):
    db,model,job,origin,operation,view,offers,chosen,selected=captured(harness)
    with job_scope(db,job):
        before=list(db.conn.iterdump());changes=db.conn.total_changes
        replay=model.select([x.model_dump(mode='json') for x in offers],view,job_id=job)
        assert db.conn.total_changes==changes and list(db.conn.iterdump())==before
    assert replay==selected and model.client.last_call_id==origin
    assert model.client.last_output_receipt['operation_id']==origin
    assert len(harness.outputs)==1


@pytest.mark.parametrize('change',['disabled','summary','parameters'])
def test_captured_selection_does_not_restore_changed_selected_offer(harness,change):
    db,model,job,origin,operation,view,offers,chosen,selected=captured(harness)
    altered=chosen.model_copy(update=({'enabled':False,'blocking_reasons':('current_gate',)} if change=='disabled'
        else {'summary':chosen.summary+' Changed selected task.'} if change=='summary'
        else {'parameters':{**chosen.parameters,'round_id':'foreign-round'}}))
    offers=[altered if x.offer_id==chosen.offer_id else x for x in offers]
    with job_scope(db,job):
        before=list(db.conn.iterdump());changes=db.conn.total_changes
        with pytest.raises(FrameworkError):model.select([x.model_dump(mode='json') for x in offers],view,job_id=job)
        assert db.conn.total_changes==changes and list(db.conn.iterdump())==before
    assert len(harness.outputs)==1


@pytest.mark.parametrize('state',['not_sent','outcome_unknown','billing_unknown'])
def test_uncaptured_or_unsettled_selection_never_uses_menu_evolution_replay(harness,state):
    db,model,job,origin,operation,view,offers,chosen,selected=captured(harness)
    db.conn.execute('SAVEPOINT unavailable_original')
    try:
        if state=='billing_unknown':
            db.execute("UPDATE execution_attempts SET billing_status='billing_unknown' WHERE operation_id=?",(origin,))
        else:
            db.execute('DROP TRIGGER immutable_execution_raw_responses_delete')
            # An uncaptured response cannot have a selected-raw receipt. Leaving
            # it behind exercises database corruption before the Policy boundary.
            db.execute('DROP TRIGGER immutable_execution_response_selections_delete')
            db.execute('DELETE FROM execution_response_selections WHERE operation_id=?',(origin,))
            db.execute('DELETE FROM execution_raw_responses WHERE operation_id=?',(origin,))
            db.execute('UPDATE execution_attempts SET transport_status=? WHERE operation_id=?',(state,origin))
        with job_scope(db,job):
            before=db.conn.total_changes;attempts=db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']
            with pytest.raises(FrameworkError):model.select([x.model_dump(mode='json') for x in offers],view,job_id=job)
            assert db.conn.total_changes==before and db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']==attempts
        assert len(harness.outputs)==1
    finally:
        db.conn.execute('ROLLBACK TO unavailable_original');db.conn.execute('RELEASE unavailable_original')


def test_captured_selection_still_requires_current_publish_control(harness,monkeypatch):
    from edara.framework.execution import context
    from edara.framework.execution.service import RuntimeControlError
    db,model,job,origin,operation,view,offers,chosen,selected=captured(harness)
    actual=context.require_job
    def paused(conn,identity,*,publish=False):
        if publish:raise RuntimeControlError('execution_paused','Fixture owner has paused publication')
        return actual(conn,identity,publish=publish)
    with job_scope(db,job):
        monkeypatch.setattr(context,'require_job',paused)
        before=db.conn.total_changes
        with pytest.raises(RuntimeControlError) as blocked:model.select([x.model_dump(mode='json') for x in offers],view,job_id=job)
        assert blocked.value.code=='execution_paused' and db.conn.total_changes==before
    assert len(harness.outputs)==1
