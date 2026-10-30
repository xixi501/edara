"""Core consumers use the R2 body and continuation proofs, not raw echo fields."""
from copy import deepcopy

import pytest
from edara.framework.policy import topic_core as core
from edara.framework.policy.core_review_completion import resolved_job
from edara.framework.policy.entrypoints import start_job,finish_job
from edara.framework.execution.context import job_scope
from edara.framework.execution.store import canonical,transaction
from edara.framework.execution.operations import OperationService
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.offers import offers_from_view
from tests.framework.test_topic_core_gate import harness,research
from tests.framework.test_core_source_selection import selected_round
from tests.framework.test_retained_liabilities import liability_rows
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService


def test_restored_packet_metadata_is_not_a_scientific_field(harness):
    packet=core.action_packet(harness.db.conn,'paper_selection')
    expected=harness.response('paper_selection',packet)
    harness.outputs.append({**expected,'packet_id':packet['packet_id']})
    job=start_job(harness.db,kind='topic_paper_selection',phase='topic_core',payload={'purpose':'metadata fixture'})
    with job_scope(harness.db,job):
        from edara.framework.execution.output_contract import OutputContract
        from edara.framework.policy.topic_core_contracts import output_schema
        contract=OutputContract(role='topic_paper_selection',schema=output_schema('paper_selection',packet),semantic_validator='topic_paper_selection/v1',metadata_echoes={'packet_id':packet['packet_id']},wire_version='schema-only/v1')
        raw=harness.client.complete_json(core.SYSTEMS['paper_selection'],canonical(packet),job_id=job,kind='topic_paper_selection',output_contract=contract)
        call=harness.client.last_call_id
        before=OperationService(harness.db.conn).get(call)
        receipt=core.record_output(harness.db.conn,operation='paper_selection',packet=packet,result=raw,job_id=job,call_id=call)
        finish_job(harness.db,job,result=receipt)
    after=OperationService(harness.db.conn).get(call)
    assert before['raw']==after['raw'] and before['request_json']==after['request_json']
    saved=core.records(harness.db.conn,kind='paper_selection')[-1]
    assert saved['result']==expected and 'packet_id' not in saved['result']
    assert resolved_job(harness.db.conn,job)


def test_verified_new_consumer_can_publish_saved_unpublished_core_output(harness):
    packet,result,original_job,call=harness.capture('paper_selection')
    consumer=start_job(harness.db,kind='topic_paper_selection',phase='topic_core',payload={'recovery_of':original_job})
    with job_scope(harness.db,consumer):
        operations=OperationService(harness.db.conn)
        with transaction(harness.db.conn):operations._binding(operations.get(call),consumer,publish=True)
        saved=core.record_output(harness.db.conn,operation='paper_selection',packet=packet,result=result,job_id=consumer,call_id=call)
        finish_job(harness.db,consumer,result=saved)
    assert saved['status']=='recorded'
    assert core.records(harness.db.conn,kind='paper_selection')[-1]['call_id']==call
    assert len(harness.outputs)==1


def test_same_core_task_is_disabled_while_original_output_is_blocked(harness):
    view=snapshot(harness.db.conn,budget_microusd=1000000)
    original=next(o for o in offers_from_view(view) if o.action=='organize_evidence')
    view['output_pending']=[{'status':'blocked','operation_id':'saved-origin','decision':{
        'action':'organize_evidence','contract_version':view['research']['topic_contract']['version_id'],
        'parameters':dict(original.parameters)}}]
    offers=[o for o in offers_from_view(view) if o.action=='organize_evidence']
    assert offers and all(not o.enabled and 'original_output_contract_blocked' in o.blocking_reasons for o in offers)


def capture_source_output_without_defaults(h):
    h.selected_ids={"carried-paper:p","carried-paper:auxiliary-paper-0"}
    h.publish("paper_selection")
    packet=core.action_packet(h.db.conn,"core_sources_draft")
    body=h.response("core_sources_draft",packet)
    for item in body["items"]:item.pop("limitations")
    body["coverage_gaps"]=[{"rq_id":packet["review_packet"]["allowed_rq_ids"][0],
                           "reason":"A source condition remains unresolved."}]
    h.outputs.append(body)
    job=start_job(h.db,kind=core.ROLES["core_sources_draft"],phase="topic_core",
                  payload={"fixture":"Saved source response before interrupted publication"})
    with job_scope(h.db,job):
        result=h.client.complete_json(core.SYSTEMS["core_sources_draft"],canonical(packet),job_id=job,
                                      kind=core.ROLES["core_sources_draft"])
        call=h.client.last_call_id
        finish_job(h.db,job,status="failed",error="Fixture publication interrupted after response capture")
    assert all("limitations" not in item for item in result["items"])
    return packet,job,call


def test_unpublished_sparse_source_response_is_published_without_another_send(selected_round):
    h=selected_round
    packet,original_job,call=capture_source_output_without_defaults(h)
    originals=liability_rows(h.db.conn,call)
    failed_job=dict(h.db.fetchone("SELECT * FROM jobs WHERE job_id=?",(original_job,)))
    calls=h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    budget=RuntimeService(h.db.conn).budget()
    pending=core.unpublished_output(h.db.conn,"core_sources_draft",packet)
    assert pending["call_id"]==call and pending["model_calls_required"]==0
    assert not resolved_job(h.db.conn,original_job)
    assert all(item["limitations"]==[] for item in pending["result"]["items"])
    consumer=start_job(h.db,kind=core.ROLES["core_sources_draft"],phase="topic_core",
                       payload={"recovery_of":original_job})
    with job_scope(h.db,consumer):
        operations=OperationService(h.db.conn)
        with transaction(h.db.conn):
            operations._binding(operations.get(call),consumer,publish=True)
        saved=core.record_output(h.db.conn,operation="core_sources_draft",packet=packet,
                                 result=pending["result"],job_id=consumer,call_id=call)
        replayed=core.record_output(h.db.conn,operation="core_sources_draft",packet=packet,
                                   result=pending["result"],job_id=consumer,call_id=call)
        assert replayed["replayed"]
        finish_job(h.db,consumer,result=saved)
    records=core.records(h.db.conn,kind="core_sources_draft")
    assert len(records)==1 and records[0]["call_id"]==call and records[0]["result"]==pending["result"]
    assert saved["status"]=="recorded" and saved["scientific_acceptance"] is False
    assert core.projection(h.db.conn)["stage"]=="core_sources_review"
    assert core.approved_sources(h.db.conn) is None
    assert resolved_job(h.db.conn,original_job)  # Technical recovery does not approve the source draft.
    assert liability_rows(h.db.conn,call)==originals
    assert dict(h.db.fetchone("SELECT * FROM jobs WHERE job_id=?",(original_job,)))==failed_job
    assert h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==calls
    assert RuntimeService(h.db.conn).budget()==budget
    assert len(h.outputs)==2  # Original selection + original source author; consumption sends nothing.


@pytest.mark.parametrize("field",["reason","candidate_id","role","rq_ids","coverage_gaps"])
def test_normalized_source_publication_still_rejects_scientific_edits(selected_round,field):
    h=selected_round
    packet,original_job,call=capture_source_output_without_defaults(h)
    pending=core.unpublished_output(h.db.conn,"core_sources_draft",packet)
    changed=deepcopy(pending["result"])
    if field=="coverage_gaps":
        changed[field][0]["reason"]="A substituted scientific gap."
    elif field=="candidate_id":
        changed["items"][1][field]="carried-paper:auxiliary-paper-1"
    elif field=="role":
        changed["items"][1][field]="auxiliary"
    elif field=="rq_ids":
        changed["items"][1][field]=[]
    else:
        changed["items"][0][field]="A substituted scientific selection reason."
    originals=liability_rows(h.db.conn,call)
    calls=h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    budget=RuntimeService(h.db.conn).budget()
    consumer=start_job(h.db,kind=core.ROLES["core_sources_draft"],phase="topic_core",
                       payload={"recovery_of":original_job,"fixture_change":field})
    with job_scope(h.db,consumer):
        operations=OperationService(h.db.conn)
        with transaction(h.db.conn):
            operations._binding(operations.get(call),consumer,publish=True)
        with pytest.raises(FrameworkError) as rejected:
            core.record_output(h.db.conn,operation="core_sources_draft",packet=packet,
                               result=changed,job_id=consumer,call_id=call)
        assert rejected.value.code==("topic_core_contract_invalid" if field=="rq_ids" else "topic_core_output_mismatch")
        finish_job(h.db,consumer,status="failed",error="Expected scientific edit rejection")
    assert core.records(h.db.conn,kind="core_sources_draft")==[]
    assert not resolved_job(h.db.conn,original_job)
    assert liability_rows(h.db.conn,call)==originals
    assert h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==calls
    assert RuntimeService(h.db.conn).budget()==budget
