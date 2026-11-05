"""Task retirement and fixed screening packets, with no external transports."""
import json
import time

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile
from edara.framework.execution.context import current_context, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.shared_capacity import model_gate
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.output_diagnostics import schema_leaf_diagnostics
from edara.framework.policy.atom_evidence import SCREEN_SYSTEM, _call, _screen_checkpoint
from edara.framework.policy.entrypoints import start_job
from edara.framework.providers.live import prepare_call
from tests.framework.test_shared_execution_capacity import batch, entry_scope, sql
from tests.framework.test_output_correction import env
from tests.framework.test_author_raw_correction import raw_env


def prepare_shared(db, job, entry, identity):
    profile = ModelProfile.model_validate(entry['config']['fixture_model_config'])
    prepared = prepare_call(profile, [SystemMessage(content='system'), HumanMessage(content='user')], [], output_limit=4096)
    ops = OperationService(db.conn); ops.initialize()
    ops.prepare(identity, job_id=job, kind='fixture', profile=profile, prepared=prepared,
                request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
    return ops, model_gate(db.conn, job, profile)


def test_retired_unsent_head_releases_other_topic_and_fences_late_claim(tmp_path):
    service, workers, _ = batch(tmp_path, count=2)
    a, b = workers.entries['0'], workers.entries['1']
    with entry_scope(a) as (db_a, job_a):
        context_a = current_context(db_a.conn)
        ops_a, (queue_a, binding_a, resources_a) = prepare_shared(db_a, job_a, a, 'retired')
        queue_a.cooldown(resources_a[0], '1')
        with pytest.raises(FrameworkError, match='account_cooldown'):
            queue_a.acquire(db_a.conn, 'retired', 1, resources_a, binding_a, job_id=job_a)
        with entry_scope(b) as (db_b, job_b):
            ops_b, (queue_b, binding_b, resources_b) = prepare_shared(db_b, job_b, b, 'independent')
            queue_b.clock = lambda: time.time() + 10
            with pytest.raises(FrameworkError) as waiting:
                queue_b.acquire(db_b.conn, 'independent', 1, resources_b, binding_b, job_id=job_b)
            assert waiting.value.diagnostics['shared_capacity']['reason'] == 'fifo_wait'
            assert waiting.value.diagnostics['shared_capacity']['blocked_by'][0]['entry_id'] == '0'
            RuntimeService(db_a.conn).supersede_scientific_work(job_a, context_a['owner_token'],
                context_a['control_revision'], reason='The failed branch has no executable successor')
            queue_b.acquire(db_b.conn, 'independent', 1, resources_b, binding_b, job_id=job_b)
            assert ops_b.claim('independent', job_id=job_b)['status'] == 'granted'
        assert not ops_a.get('retired')['attempts']
        with pytest.raises(FrameworkError) as retired:
            ops_a.claim('retired', job_id=job_a)
        assert retired.value.code == 'execution_job_superseded'
        assert RuntimeService(db_a.conn).budget()['outstanding_hold_microusd'] == 0
    ticket = sql(service.path, "SELECT * FROM sc_tickets WHERE operation_id='retired'")[0]
    assert ticket['release_reason'] == 'superseded_unsent'


def test_claim_retirement_race_preserves_exact_send_and_liability(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from edara.framework.execution.context import inherited_execution_context
    from edara.framework.p1a.db import Database
    service, workers, _ = batch(tmp_path, count=2)
    a, b = workers.entries['0'], workers.entries['1']
    with entry_scope(a) as (db_a, job_a):
        authority = current_context(db_a.conn)
        ops_a, (queue_a, binding_a, resources_a) = prepare_shared(db_a, job_a, a, 'racing')
        queue_a.acquire(db_a.conn, 'racing', 1, resources_a, binding_a, job_id=job_a)
        ready = threading.Barrier(2)
        def race(action):
            connection = Database(db_a.path)
            try:
                with inherited_execution_context(authority):
                    ready.wait(timeout=10)
                    if action == 'claim':
                        OperationService(connection.conn).claim('racing', job_id=job_a)
                    else:
                        RuntimeService(connection.conn).supersede_scientific_work(job_a,
                            authority['owner_token'], authority['control_revision'], reason='Retire this branch')
                return 'ok'
            except FrameworkError as error:
                return error.code
            finally:
                connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            claim, retire = pool.submit(race, 'claim'), pool.submit(race, 'retire')
            result = claim.result(timeout=15), retire.result(timeout=15)
        assert result in {('ok','outcome_unknown'), ('execution_job_superseded','ok')}
        claimed = result[0] == 'ok'
        if claimed:
            ops_a.record_failure('racing', 1, FrameworkError('outcome_unknown', 'The original receipt is unresolved'))
        with entry_scope(b) as (db_b, job_b):
            _, (queue_b, binding_b, resources_b) = prepare_shared(db_b, job_b, b, 'after-race')
            if claimed:
                with pytest.raises(FrameworkError) as waiting:
                    queue_b.acquire(db_b.conn, 'after-race', 1, resources_b, binding_b, job_id=job_b)
                assert waiting.value.code == 'retry_waiting'
            else:
                queue_b.acquire(db_b.conn, 'after-race', 1, resources_b, binding_b, job_id=job_b)
        assert len(ops_a.get('racing')['attempts']) == int(claimed)
        assert bool(RuntimeService(db_a.conn).budget()['unknown_hold_microusd']) == claimed
        with pytest.raises(FrameworkError) as repeated:
            ops_a.claim('racing', job_id=job_a)
        assert repeated.value.code == ('outcome_unknown' if claimed else 'execution_job_superseded')
    service.close()


@pytest.mark.parametrize('phase', ['prepared','waiting','completed'])
def test_screen_checkpoint_retains_original_packet_and_defers_new_hits(env, phase):
    db, client, responses, sent, _ = env
    packet = {'evidence_target': {'atom_id':'original'}, 'topic_background':'A general research task',
              'candidates':[{'hit_id':'one', 'title':'First source'}]}
    result = {'assessments':[{'hit_id':'one','relevant':False,'reason':'Different measurement','limitations':[]}]}
    with job_scope(db, 'origin'):
        child = start_job(db, kind='atom_evidence_screen', phase='policy_actions',
                          payload={'system':SCREEN_SYSTEM,'user':packet}, reuse_terminal=True)
    if phase == 'waiting':
        from edara.framework.policy.entrypoints import finish_job
        finish_job(db, child, status='waiting', result={'status':'shared_capacity_wait'})
    if phase == 'completed':
        responses.append(result)
        assert _call(db, client, 'origin', 'atom_evidence_screen', SCREEN_SYSTEM, packet, lambda x:x) == result
    hits = [*packet['candidates'], {'hit_id':'two','title':'Newly returned source'}]
    checkpoint = _screen_checkpoint(db.conn, 'origin', packet['evidence_target'], packet['topic_background'], hits)
    assert checkpoint['job_id'] == child and checkpoint['candidates'] == packet['candidates']
    assert checkpoint['deferred_hits'] == [hits[1]]
    if phase != 'completed':
        responses.append(result)
        assert _call(db, client, 'origin', 'atom_evidence_screen', SCREEN_SYSTEM,
                     {**packet,'candidates':checkpoint['candidates']}, lambda x:x) == result
    assert len(sent) == 1
    hits[0] = {**hits[0], 'title':'An incompatible source identity'}
    with pytest.raises(FrameworkError, match='metadata changed'):
        _screen_checkpoint(db.conn, 'origin', packet['evidence_target'], packet['topic_background'], hits)


def test_raw_source_draft_uses_existing_bounded_correction(raw_env):
    from edara.framework.execution.correction import complete_validated, consumed_output_receipt
    db, client, responses, sent, _ = raw_env
    packet = {'candidates':[{'hit_id':'one'}]}
    good = {'assessments':[{'hit_id':'one','relevant':False,'reason':'Different measurement','limitations':[]}]}
    responses.extend(['{"assessments": [', good])
    frozen = contract_for_call('atom_evidence_screen', json.dumps(packet))
    assert complete_validated(client, SCREEN_SYSTEM, json.dumps(packet), job_id='origin',
        kind='atom_evidence_screen', output_contract=frozen, validator=lambda x:x) == good
    assert len(sent) == 2
    receipt = consumed_output_receipt(db.conn, client.last_call_id)
    assert receipt['result'] == good and 'source_fidelity_review' in receipt['requires']


def test_schema_feedback_selects_matching_item_and_reports_exact_allowed_ids():
    schema = {'type':'object','properties':{'items':{'type':'array','items':{'oneOf':[
        {'type':'object','properties':{'criterion':{'const':criterion},
         'evidence_ids':{'type':'array','items':{'enum':[allowed]}}},'required':['criterion','evidence_ids']}
        for criterion, allowed in [('support','allowed-support'),('counterevidence','allowed-counter')]]}}}}
    contract = OutputContract(role='fixture', schema=schema, semantic_validator='fixture/v1')
    errors = schema_leaf_diagnostics({'items':[{'criterion':'counterevidence','evidence_ids':['foreign']}]}, contract)
    assert len(errors) == 1
    assert errors[0]['field_path'] == ['items',0,'evidence_ids',0]
    assert errors[0]['actual'] == 'foreign' and errors[0]['expected'] == ['allowed-counter']
