from copy import deepcopy
import math

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.experiment_review_context import (
    _column_table, _result_tables, expand_result_table, result_review_parts,
    result_review_summary, validate_result_review_payload,
)
from edara.errors import ArtifactValidationError


def inputs():
    metrics = [dict(metric='decision', component='value', purpose='decision', depends_on=['reference::value']),
               dict(metric='reference', component='value', purpose='descriptive', depends_on=[]),
               dict(metric='trajectory', component='value', purpose='descriptive', depends_on=[])]
    rows = [dict(metric=m, component='value', dimensions=dict(k=str(k)), value=1.1+k,
                 unit='unit', sample_count=4, undefined_reason=None)
            for m, count in [('decision', 2), ('reference', 2), ('trajectory', 350)] for k in range(count)]
    checks = [dict(metric=r['metric'], component=r['component'], dimensions=r['dimensions'],
                   reported_value=r['value'], recomputed_value=math.nextafter(r['value'], math.inf),
                   required=r['metric'] != 'trajectory', status='verified', reason='Retained precise difference.') for r in rows]
    return dict(execution_card=dict(question='limited', interpretation_rules=['retain original threshold']),
                measurement_plan=dict(payload=dict(metrics=metrics, decision_rules=[dict(required_metrics=['decision::value'])])),
                result=dict(measurements=deepcopy(rows), metric_checks=deepcopy(checks), execution_validity='valid'),
                verification=dict(recomputed=[dict(r,value=math.nextafter(r['value'],math.inf)) for r in rows],
                                  comparison=dict(checks=deepcopy(checks),errors=[])),stdout_status='',stderr_status='')


def test_result_partition_is_lossless_including_float_bits_and_unexpected_rows():
    original = inputs()
    original['result']['measurements'] += [dict(metric='unexpected',component='value',dimensions={},value=None,
        unit='wrong',sample_count=1,undefined_reason='missing'),dict(metric='unexpected',component='value',
        dimensions=dict(extra='axis'),value=-0.0,unit='other',sample_count=1,undefined_reason=None)]
    original['result']['measurements'] = original['result']['measurements'][::2] + original['result']['measurements'][1::2][::-1]
    before = deepcopy(original)
    parts = result_review_parts(original,input_limit=14000)
    assert len(parts)>1 and original==before
    for path, rows in _result_tables(original).items():
        restored={}
        for part in parts:
            target=part
            for key in path.split('.'):target=target[key]
            positions=target['source_row_indices']
            if isinstance(positions,dict):positions=part['result_columns'][positions['values_ref']]
            for position,row in zip(positions,expand_result_table(target, part['result_columns'])):
                assert position not in restored
                restored[position]=row
        assert canonical_json_bytes([restored[i] for i in range(len(rows))])==canonical_json_bytes(rows)
    table = _column_table([dict(value=1),dict(value=1.0),dict(value=0.0),dict(value=-0.0),dict(extra='present')])
    assert canonical_json_bytes(expand_result_table(table))==canonical_json_bytes([
        dict(value=1),dict(value=1.0),dict(value=0.0),dict(value=-0.0),dict(extra='present')])


def test_final_interpretation_keeps_decision_dependencies_all_failures_and_all_part_findings():
    original=inputs()
    original['verification']['comparison']['checks'][-1].update(status='mismatch',reason='actual disagreement')
    parts=result_review_parts(original,input_limit=14000)
    payloads=[dict(verdict='inconclusive',findings=[f'part {i}'],limitations=['limited']) for i in range(len(parts))]
    final=result_review_summary(original,parts,payloads,input_limit=14000)
    rows=expand_result_table(final['result']['measurements'],final['result_columns'])
    assert len(rows)==5 # Four decision/dependency values and the abnormal descriptive group.
    assert {r['metric'] for r in rows}=={'decision','reference','trajectory'}
    assert final['measurement_plan']==original['measurement_plan']
    assert [x['interpretation'] for x in final['result_partition']['parts']]==payloads
    assert 'actual disagreement' in canonical_json_bytes(final).decode()
    with pytest.raises(ArtifactValidationError,match='all bound'):
        result_review_summary(original,parts,payloads[:-1])
    with pytest.raises(ArtifactValidationError,match='Invalid execution'):
        validate_result_review_payload(payloads[0],execution_validity='invalid')


def test_unverified_empty_results_and_result_port_keep_their_scope():
    original=inputs();original['verification']=None
    original['result'].update(measurements=[],metric_checks=[],execution_validity='invalid')
    parts=result_review_parts(original)
    assert len(parts)==1 and parts[0]['verification'] is None
    from edara.agent.proposal_model_ports import ExperimentModelReviewer
    import json
    class Model:
        def call(self,**kwargs):
            self.request=kwargs
            return dict(verdict='execution_invalid',findings=['missing output'],limitations=[]),{},{}
    model=Model();port=ExperimentModelReviewer(model,{})
    port.review_result(execution_card=original['execution_card'],result=original['result'],stdout='',stderr='',
        measurement_plan=original['measurement_plan'],verification=None,review_part=parts[0])
    assert json.loads(model.request['prompt'])['inputs']==parts[0]
    assert 'Do not vote across parts' in model.request['prompt']


def test_native_result_parts_resume_with_bound_receipts_and_reject_forgery(tmp_path, monkeypatch):
    import base64
    import json
    import grouped_experiment_fixture as f
    import edara.agent.experiment_review_context as context
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.output_feedback import feedbacks
    from edara.agent.research_memory import context_query
    from edara.agent.runtime import create_run, resume_run
    from edara.agent.store_v2 import ObjectRef, StateStoreError
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    build_parts=context.result_review_parts
    def two_parts(inputs,**kwargs):
        # The real partitioner's complete raw-content coverage is tested above;
        # this fixture uses two small groups to exercise multi-request recovery.
        whole=build_parts(inputs)[0]
        groups=[context._result_identity(row) for row in inputs['result']['measurements']]
        assert len(groups)==2
        parts=[]
        for index,identity in enumerate(groups):
            part=context._result_projection(inputs,{identity})
            part['result_partition']={**whole['result_partition'], 'stage':'part','index':index,'total':2,
                'selected_identity_sha256':context._digest([identity]),'selected_identity_count':1}
            parts.append(part)
        return parts
    monkeypatch.setattr(context,'result_review_parts',two_parts)
    save=ModelCallJournal.save_response
    injected=[]
    def malformed_second(journal,call_id,raw,*,usage):
        request=journal.store.read_object(ObjectRef.parse(journal.record(call_id)['request_ref']))
        query=context_query(request)
        if '"result_partition"' in query:
            prompt=json.loads(query.split('\n<output_correction>',1)[0]);part=prompt['inputs']['result_partition']
            if prompt['operation']=='review_experiment_result' and part.get('index')==1 and not injected:
                envelope=json.loads(raw);provider=json.loads(base64.b64decode(envelope['provider_response_base64']))
                value=json.loads(provider['choices'][0]['message']['content']);value['unexpected']=True
                provider['choices'][0]['message']['content']=json.dumps(value)
                envelope['provider_response_base64']=base64.b64encode(canonical_json_bytes(provider)).decode()
                raw=canonical_json_bytes(envelope);injected.append(call_id)
        return save(journal,call_id,raw,usage=usage)
    monkeypatch.setattr(ModelCallJournal,'save_response',malformed_second)
    path=tmp_path/'run'
    with create_run(path,topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports()) as task:
        for _ in range(90):
            task.loop.step(created_at=f.c.NOW,policy_model=task.policy)
            if injected and feedbacks(task.store.view()):break
            assert task.loop.status()['status']=='running',task.loop.status()
        assert len(injected)==1 and len(feedbacks(task.store.view()))==1
        before=task.store.head()
        assert task.store.verify()['verdict']=='passed'
    with resume_run(path,ports_builder=f.ports()) as task:
        from edara.agent.isolated_experiment import _validate_partitioned_result_review
        from edara.agent.experiment_cycle import _content_id
        commit=task.store.commit;rejected=[]
        def reject_false_bindings(head,batch):
            refs={r.sha256:r for r in batch.audit_refs}
            review_refs=[u.value for u in batch.updates if u.value.object_schema==context.PARTITIONED_RESULT_SCHEMA]
            if review_refs:
                execution=next(task.store.read_object(u.value) for u in batch.updates if u.collection=='executions')
                call=task.store.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']
                view=task.store.view(head,staged_refs=tuple(u.value for u in batch.updates if u.value is not None)+tuple(batch.audit_refs))
                def read(sha):return task.store.read_object(refs.get(sha) or view.reference('research_artifacts',sha))
                sha=review_refs[0].sha256
                for kind in ('input','receipt','omission','final_verdict'):
                    bad=deepcopy(read(sha))
                    if kind=='input':bad['review_parts'][0]['input_sha256']='f'*64
                    elif kind=='receipt':bad['review_parts'][0]['receipt_sha256']=bad['review_parts'][1]['receipt_sha256']
                    elif kind=='omission':bad['review_parts'].pop()
                    else:bad['findings']=['An invented scientific assertion.']
                    bad['review_id']=_content_id('experiment-result-review',{k:v for k,v in bad.items() if k!='review_id'})
                    with pytest.raises(StateStoreError,match='part|omits|receipt|interpretation'):
                        _validate_partitioned_result_review(view,call,execution['skill_result'],
                            lambda digest:bad if digest==sha else read(digest),batch)
                    rejected.append(kind)
            return commit(head,batch)
        monkeypatch.setattr(task.store,'commit',reject_false_bindings)
        execution=f.advance_until(task,'experiment.result.review');result=execution['skill_result']
        review=task.store.view().get('research_artifacts',result['outputs']['result_review_sha256'])
        assert review['schema_version']==context.PARTITIONED_RESULT_SCHEMA and len(review['review_parts'])==2
        assert result['usage']['model_calls']==2
        assert len(task.store.view().references('output_reuses'))==1
        assert len(task.store.view(before).references('output_reuses'))==0
        assert rejected==['input','receipt','omission','final_verdict']
        assert task.store.verify()['verdict']=='passed'
