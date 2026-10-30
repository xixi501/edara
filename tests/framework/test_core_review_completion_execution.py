"""Missing Core Review checks use one original-profile R2 child and the unchanged gate."""
from contextlib import contextmanager
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution import correction as c2
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import transaction
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import core_review_completion as completion, topic_core as core, topic_core_contracts as contracts
from edara.framework.policy.entrypoints import start_job, finish_job
from tests.framework.test_core_review_completion import completion_factory, completion_case, supplement, grouped_report
from tests.framework.test_research_rounds import research, CAP
from tests.framework.test_retained_liabilities import liability_rows


def original_evidence(case):
    conn = case['db'].conn
    return {'operation': liability_rows(conn, case['origin']),
        'failures': [dict(row) for row in conn.execute(
            "SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid' ORDER BY rowid", (case['origin'],))],
        'original_job': dict(conn.execute("SELECT * FROM jobs WHERE job_id=?", (case['original_job'],)).fetchone()),
        'grants': [dict(row) for row in conn.execute("SELECT * FROM execution_grants ORDER BY rowid")]}


@contextmanager
def repair(case, *, authority=None, key='core-review-completion'):
    db = case['db'];origin = case['origin']
    authority = authority or c2.build_core_review_completion_authorization(db.conn, origin)
    config = {**case['config'], c2.REVIEW_COMPLETION_FIELD: authority}
    command = {'kind': 'output_correction', 'origin_operation_id': origin}
    runtime = RuntimeService(db.conn)
    execution = runtime.submit(command, idempotency_key=key, source='human', actor='fixture-user',
                               budget_microusd=CAP, config=config)
    with execution_scope(db, kind='output_correction', execution_id=execution['execution_id']):
        job = start_job(db, kind='output_correction_consumer', phase='technical_repair',
                        payload={'origin_operation_id':origin})
        with job_scope(db, job):
            with transaction(db.conn):
                OperationService(db.conn)._binding(OperationService(db.conn).get(origin), job, publish=True)
            yield job, execution
            finish_job(db, job, result={'missing_checks_processed': True})
        runtime.finish(execution['execution_id'], result={'completion_processed':True})


def complete(case, job, *, client=None):
    return c2.correct_output(client or case['client'], case['origin'], job_id=job,
        validator=lambda value: contracts.validate_core_review(value, case['packet']).model_dump(mode='json'),
        error=FrameworkError('topic_core_contract_invalid', 'Missing original independent Review checks'))


@pytest.mark.parametrize('negative', [False, True])
def test_original_profile_completion_preserves_science_and_reaches_exact_core_gate(completion_case, negative):
    c=completion_case;db=c['db'];original=original_evidence(c);before_sends=len(c['sent'])
    assert core.approved_set(db.conn) is None
    basis=completion.completion_basis(db.conn,c['origin'])
    before=db.conn.total_changes
    preview=c2.core_review_completion_preflight(db.conn,c['origin'])
    assert preview['missing_check_count']==3 and not preview['execution_or_slot_created']
    assert db.conn.total_changes==before and len(c['sent'])==before_sends
    assert c2.correction_preview(db.conn,c['origin'])['status']=='forbidden'
    c['responses'].append(supplement(basis,negative=negative))
    with repair(c) as (job,execution):
        actual=c2.core_review_completion_preflight(db.conn,c['origin'],completion_execution_id=execution['execution_id'])
        assert not actual['authority_is_draft'] and not actual['budget_blockers']
        result=complete(c,job)
        assert result['findings'][:5]==c['original_report']['findings']
        assert result['verdict']==('needs_revision' if negative else 'accepted')
        assert complete(c,job)==result and len(c['sent'])==before_sends+1
        wire=c['sent'][-1].body
        text=json.dumps(wire)
        assert 'ORIGINAL_REPORT_FINDING_' not in text
        material=json.loads(wire['messages'][-1]['content'])
        assert material['protocol']==c2.REVIEW_COMPLETION_PROTOCOL
        assert material['mode']=='review_completion'
        assert material['review_task']==completion.model_packet(basis)
        assert material['review_task']['original_packet']==c['packet']
        assert 'original_output' not in material and 'previous_output' not in material
        assert material['output_schema']==completion.completion_schema(basis)
        child=OperationService(db.conn).get(c['client'].last_output_receipt['correction_operation_id'])
        assert child['profile']==c['profile'].model_dump(mode='json')
        forged=deepcopy(child['request']);changed=json.loads(forged['user'])
        changed['review_task']['missing_checks']=changed['review_task']['missing_checks'][:-1]
        forged['user']=c2.canonical(changed)
        with pytest.raises(FrameworkError):c2.validate_correction_request(db.conn,child['job_id'],forged)
        forged=deepcopy(child['request'])
        forged['output_contract']['schema']['properties']['findings']['minItems']=0
        with pytest.raises(FrameworkError):c2.validate_correction_request(db.conn,child['job_id'],forged)
        assert len(material['output_schema']['properties']['findings']['prefixItems'])==3
    receipt=c2.consumed_output_receipt(db.conn,c['origin'])
    assert receipt['result']==result and receipt['requires']==['original_core_review_gate']
    assert core.approved_set(db.conn) is None
    pending=core.unpublished_output(db.conn,'core_review',c['packet'])
    assert pending['model_calls_required']==0 and pending['result']==result
    with execution_scope(db,kind='core-completion-consumer',config=c['config'],budget_microusd=0):
        consumer=start_job(db,kind='topic_core_review',phase='topic_core',payload={'recovery_of':c['original_job']})
        with job_scope(db,consumer):
            with transaction(db.conn):
                OperationService(db.conn)._binding(OperationService(db.conn).get(c['origin']),consumer,publish=True)
            altered=deepcopy(result);altered['findings'][0]['reason']='A replaced original opinion'
            with pytest.raises(FrameworkError) as rejected:
                core.record_output(db.conn,operation='core_review',packet=c['packet'],result=altered,
                                   job_id=consumer,call_id=c['origin'])
            assert rejected.value.code=='topic_core_output_mismatch'
            published=core.record_output(db.conn,operation='core_review',packet=c['packet'],result=result,
                                         job_id=consumer,call_id=c['origin'])
            assert core.record_output(db.conn,operation='core_review',packet=c['packet'],result=result,
                                      job_id=consumer,call_id=c['origin'])['replayed']
            finish_job(db,consumer,result=published)
    assert (core.approved_set(db.conn) is not None)==(not negative)
    assert c2.consumed_output_receipt(db.conn,c['origin'])['result']==result
    after=original_evidence(c)
    original_processing=original['operation'].pop('processing')
    after_processing=after['operation'].pop('processing')
    assert all(item in after_processing for item in original_processing)
    assert len({item['processing_id'] for item in after_processing})==len(after_processing)
    assert after==original and len(c['sent'])==before_sends+1
    assert c2.correction_preview(db.conn,c['origin'])['remaining_attempts']==0


@pytest.mark.parametrize('field,value', [('raw_hash','0'*64),('original_report_sha256','0'*64),
                                         ('max_attempts',2),('missing_checks',[])])
def test_review_completion_authority_cannot_be_widened(completion_case,field,value):
    c=completion_case;auth=c2.build_core_review_completion_authorization(c['db'].conn,c['origin'])
    auth[field]=value;before=len(c['sent'])
    with pytest.raises(FrameworkError):
        with repair(c,authority=auth):pass
    assert len(c['sent'])==before


def test_v6_metadata_echoes_keep_the_original_projected_receipt_contract(completion_factory):
    case=completion_factory(metadata_echo=True)
    test_original_profile_completion_preserves_science_and_reaches_exact_core_gate(case,False)


@pytest.mark.parametrize('negative',[False,True])
def test_grouped_completion_preserves_original_response_and_normal_gate(completion_factory,negative):
    case=completion_factory(mutate=grouped_report)
    test_original_profile_completion_preserves_science_and_reaches_exact_core_gate(case,negative)


def test_independent_review_cannot_use_paper_authority_or_another_profile(completion_case):
    c=completion_case;db=c['db'];before=len(c['sent'])
    authority=c2.build_core_review_completion_authorization(db.conn,c['origin'])
    with pytest.raises(FrameworkError):
        RuntimeService(db.conn).submit({'kind':'output_correction','origin_operation_id':c['origin']},
            idempotency_key='wrong-draft-authority',config={**c['config'],c2.COMPLETION_FIELD:authority},budget_microusd=CAP)
    with repair(c) as (job,_):
        wrong=LiveModelClient(db,c['profile'].model_copy(update={'profile_id':'different-author'}),budget_microusd=CAP)
        with pytest.raises(FrameworkError) as mismatch:complete(c,job,client=wrong)
        assert mismatch.value.code=='review_completion_profile_invalid'
    assert len(c['sent'])==before


def test_unknown_review_supplement_never_creates_another_slot(completion_case,monkeypatch):
    c=completion_case;before=len(c['sent'])
    async def unknown(prepared,profile):
        c['sent'].append(prepared)
        raise FrameworkError('uncertain','Fixture transport cannot establish delivery')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',unknown)
    with repair(c) as (job,_):
        for _ in range(2):
            with pytest.raises(FrameworkError) as failure:complete(c,job)
            assert failure.value.code=='outcome_unknown'
        preview=c2.correction_preview(c['db'].conn,c['origin'])
        assert preview['status']=='waiting_original_correction' and preview['remaining_attempts']==0
    assert len(c['sent'])==before+1
    assert c['db'].fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")['n']==1
    assert core.approved_set(c['db'].conn) is None


def test_supplement_cannot_reassess_existing_checks_or_acquire_second_attempt(completion_case):
    c=completion_case;before=len(c['sent'])
    basis=completion.completion_basis(c['db'].conn,c['origin'])
    bad=supplement(basis);bad['findings'][0]['check_id']='already-reviewed-source-semantics-e1'
    c['responses'].append(bad)
    with repair(c) as (job,_):
        for _ in range(2):
            with pytest.raises(OutputIssue):complete(c,job)
        assert c2.correction_preview(c['db'].conn,c['origin'])['remaining_attempts']==0
    assert len(c['sent'])==before+1 and core.approved_set(c['db'].conn) is None
