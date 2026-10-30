"""Automatic completion uses the existing correction slots and original Gate."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.operations import OperationService
from edara.framework.policy import core_review_completion as completion, topic_core
from edara.framework.policy.entrypoints import start_job
from tests.framework.test_core_review_completion import completion_case, completion_factory
from tests.framework.test_execution_operations import _raw
from tests.framework.test_research_rounds import research, CAP


def install(case, monkeypatch, *, missing_twice=False, negative=False, wrong_reference=False,
            first_complete=False,metadata_echo=False):
    packets=[]
    async def send(prepared,profile):
        case['sent'].append(prepared)
        packet=json.loads(prepared.body['messages'][-1]['content'])
        packets.append(packet)
        checks=packet['review_task']['missing_checks']
        selected=checks[:1] if len(packets)==1 and not first_complete else checks
        if missing_twice:selected=[]
        result={'findings':[{'check_id':c['check_id'],'verdict':'needs_revision' if negative else 'accepted',
                            'reason':'Independent supplementary finding','source_refs':c['source_material_refs']}
                           for c in selected]}
        if wrong_reference and len(packets)==1:
            result['findings'][0]['source_refs']=[]
        if metadata_echo:
            result.update(packet_id=case['packet']['packet_id'],protocol=packet['protocol'],
                          origin_operation_id=case['origin'])
        return _raw(prepared,model=profile.model,content=json.dumps(result))
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    return packets


@pytest.mark.parametrize('first_complete',[True,False])
def test_metadata_echoes_preserve_one_or_two_round_publication(completion_factory,monkeypatch,first_complete):
    c=completion_factory(metadata_echo=True);db=c['db']
    packets=install(c,monkeypatch,first_complete=first_complete,metadata_echo=True)
    with execution_scope(db,kind='policy',config=c['config'],budget_microusd=CAP):
        result=recover(c)
        assert result['status']=='accepted'
        assert len(packets)==(1 if first_complete else 2)
        if not first_complete:
            assert packets[1]['review_task']['missing_checks']==packets[0]['review_task']['missing_checks'][1:]
        receipt=consumed_output_receipt(db.conn,c['origin'])
        assert receipt['result']['findings'][:5]==c['original_report']['findings']
        assert len(receipt['result']['findings'])==8
        assert topic_core.approved_set(db.conn) is not None


def test_paid_complete_review_survives_publication_failure_and_new_consumer(completion_factory,monkeypatch):
    from edara.framework.execution import correction
    from edara.framework.execution.service import RuntimeService
    from tests.framework.test_core_review_completion_execution import original_evidence
    def omitted_defaults(report):
        for finding in report['findings']:
            if finding['criterion'] in {'relevance','deduplication','coverage'}:
                finding.pop('source_refs')
    c=completion_factory(metadata_echo=True,mutate=omitted_defaults);db=c['db'];old=original_evidence(c)
    packets=install(c,monkeypatch,first_complete=True,metadata_echo=True)
    with execution_scope(db,kind='policy',config=c['config'],budget_microusd=CAP) as failed:
        with monkeypatch.context() as crash:
            def fail_publish(*args,**kwargs):
                raise FrameworkError('fixture_publication_interrupted','Saved supplement awaiting consumer')
            crash.setattr(topic_core,'record_output',fail_publish)
            with pytest.raises(FrameworkError,match='Saved supplement'):
                completion.drain_pending(db,failed['execution_id'])
        RuntimeService(db.conn).finish(failed['execution_id'],'failed')
    assert len(packets)==1 and topic_core.approved_set(db.conn) is None
    state=completion.progress(db.conn,c['origin'])
    assert state['status']=='review_ready_for_gate' and state['remaining_checks']==[]
    proof=consumed_output_receipt(db.conn,c['origin'])
    child=OperationService(db.conn).get(proof['correction_operation_id'])
    money=RuntimeService(db.conn).budget()
    count=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    for field in ('previous_output_sha256','source_raw_hash','review_task'):
        forged=deepcopy(child['request']);material=json.loads(forged['user'])
        material[field]={} if field=='review_task' else '0'*64
        forged['user']=correction.canonical(material)
        with pytest.raises(FrameworkError):
            correction.validate_correction_request(db.conn,child['job_id'],forged)
    async def no_send(*args,**kwargs):
        pytest.fail('Paid completion must never be sent again')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',no_send)
    config={**c['config'],'engineering_predecessor_execution_id':failed['execution_id']}
    with execution_scope(db,kind='policy',config=config,budget_microusd=CAP) as resumed:
        assert completion.drain_pending(db,resumed['execution_id'])[0]['status']=='accepted'
        assert completion.drain_pending(db,resumed['execution_id'])==[]
    assert topic_core.approved_set(db.conn) is not None
    blocked=db.fetchone("SELECT job_id FROM jobs WHERE kind='core_review_completion_consumer' AND status='blocked'")
    assert completion.resolved_job(db.conn,blocked['job_id'])
    assert consumed_output_receipt(db.conn,c['origin'])==proof
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==count
    assert RuntimeService(db.conn).budget()==money
    assert RuntimeService(db.conn).get_execution(failed['execution_id'])['status']=='failed'
    after=original_evidence(c)
    original_processing=old['operation'].pop('processing');new_processing=after['operation'].pop('processing')
    assert all(item in new_processing for item in original_processing)
    assert after==old


def recover(case):
    job=start_job(case['db'],kind='core_review_completion_consumer',phase='technical_repair',payload={})
    with job_scope(case['db'],job):
        return completion.recover_review(case['db'],case['origin'],job,client=case['client'])


def test_shape_completion_and_coverage_share_two_original_slots(completion_factory,monkeypatch):
    c=completion_factory(mutate=lambda report:report['findings'][0].pop('reason'),repair_field=True)
    db=c['db']
    from edara.framework.execution.shape_recovery import receipt as shape_receipt
    shaped=shape_receipt(db.conn,c['origin'])
    assert shaped['correction_number']==1
    packets=install(c,monkeypatch,first_complete=True)
    with execution_scope(db,kind='policy',config=c['config'],budget_microusd=CAP):
        assert recover(c)['status']=='accepted'
        proof=consumed_output_receipt(db.conn,c['origin'])
        assert proof['correction_number']==2
        assert proof['result']['findings'][:5]==shaped['result']['findings']
        assert len(packets)==1 and packets[0]['correction_number']==2
        assert 'ORIGINAL_REPORT_FINDING_' not in json.dumps(packets)
        assert topic_core.approved_set(db.conn) is not None


def test_two_round_completion_preserves_valid_findings(completion_case,monkeypatch):
    c=completion_case;db=c['db'];packets=install(c,monkeypatch)
    original=deepcopy(OperationService(db.conn).get(c['origin'])['responses'])
    with execution_scope(db,kind='policy',config=c['config'],budget_microusd=CAP):
        result=recover(c)
        assert result['status']=='accepted'
        assert len(packets)==2
        first=packets[0]['review_task']['missing_checks']
        assert packets[1]['review_task']['missing_checks']==first[1:]
        assert all('ORIGINAL_REPORT_FINDING_' not in json.dumps(p) for p in packets)
        receipt=consumed_output_receipt(db.conn,c['origin'])
        assert receipt['correction_number']==2
        assert receipt['result']['findings'][:5]==c['original_report']['findings']
        assert len(receipt['result']['findings'])==8
        assert consumed_output_receipt(db.conn,c['origin'])==receipt
        assert topic_core.approved_set(db.conn) is not None
        assert OperationService(db.conn).get(c['origin'])['responses']==original


def test_two_incomplete_rounds_stop_with_no_new_slots(completion_case,monkeypatch):
    c=completion_case;packets=install(c,monkeypatch,missing_twice=True)
    with execution_scope(c['db'],kind='policy',config=c['config'],budget_microusd=CAP):
        for _ in range(2):
            with pytest.raises(OutputIssue):recover(c)
        assert len(packets)==2 and topic_core.approved_set(c['db'].conn) is None
        before=c['db'].conn.total_changes
        state=completion.progress(c['db'].conn,c['origin'])
        assert state['status']=='review_incomplete' and state['remaining_rounds']==0
        assert state['remaining_checks']==packets[-1]['review_task']['missing_checks']
        assert c['db'].conn.total_changes==before


def test_valid_negative_requires_revision_without_resampling(completion_case,monkeypatch):
    c=completion_case;packets=install(c,monkeypatch,negative=True)
    with execution_scope(c['db'],kind='policy',config=c['config'],budget_microusd=CAP):
        result=recover(c)
        assert result['status']=='needs_revision' and len(packets)==1
        assert topic_core.approved_set(c['db'].conn) is None
        assert consumed_output_receipt(c['db'].conn,c['origin'])['result']['verdict']=='needs_revision'


def test_wrong_source_reference_remains_in_next_round(completion_case,monkeypatch):
    c=completion_case;packets=install(c,monkeypatch,wrong_reference=True)
    with execution_scope(c['db'],kind='policy',config=c['config'],budget_microusd=CAP):
        assert recover(c)['status']=='accepted'
        assert packets[1]['review_task']['missing_checks']==packets[0]['review_task']['missing_checks']


def test_pending_review_drains_before_policy_decision(completion_case,monkeypatch):
    c=completion_case;packets=install(c,monkeypatch)
    with execution_scope(c['db'],kind='policy',config=c['config'],budget_microusd=CAP) as execution:
        results=completion.drain_pending(c['db'],execution['execution_id'])
        assert len(results)==1 and results[0]['status']=='accepted'
        assert completion.drain_pending(c['db'],execution['execution_id'])==[]
        assert len(packets)==2


def test_missing_rubric_dimensions_receive_explicit_portfolio_checks(completion_factory,monkeypatch):
    def omit(report):
        report['findings']=[f for f in report['findings'] if f['criterion'] in {'source_semantics','relevance'}]
    c=completion_factory(mutate=omit);packets=install(c,monkeypatch)
    with execution_scope(c['db'],kind='policy',config=c['config'],budget_microusd=CAP):
        assert recover(c)['status']=='accepted'
        checks=packets[0]['review_task']['missing_checks']
        assert {v['criterion'] for v in checks}=={'source_semantics','unit_conditions','relevance','deduplication','coverage'}
        assert [v['proposed_role'] for v in checks if v['criterion'] in {'deduplication','coverage'}]==['portfolio','portfolio']
        assert all(v['atom_ids']==['e1','e2','e3'] for v in checks if v['proposed_role']=='portfolio')


def test_supplement_transport_exhaustion_never_allocates_a_second_review_round(completion_case,monkeypatch):
    from tests.framework.test_model_transport_recovery import config,http
    from edara.framework.execution.correction import _history
    c=completion_case;sent=[]
    async def fail(prepared,profile):
        sent.append(prepared)
        return http(prepared)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',fail)
    with execution_scope(c['db'],kind='policy',config={**c['config'],**config()},budget_microusd=CAP):
        for _ in range(2):
            with pytest.raises(FrameworkError) as error:recover(c)
            assert error.value.code=='model_retry_exhausted'
        assert len(sent)==4 and len(_history(c['db'].conn,c['origin']))==1
        assert topic_core.approved_set(c['db'].conn) is None
