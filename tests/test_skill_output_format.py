"""Formatting is an audited subcall, not a new research decision or free retry."""
import base64
import json

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.output_format import normalize, structure_problem, SCHEMA


def test_normalization_removes_only_exact_request_metadata():
    prompt=dict(operation='review',output_contract=dict(verdict='accepted | rejected',issues=[]))
    payload,steps=normalize('```json\n{"verdict":"rejected","issues":["missing method"],"operation":"review","unknown":7}\n```',prompt)
    assert payload==dict(verdict='rejected',issues=['missing method'],unknown=7)
    assert steps==['markdown_fence_removed','exact_request_metadata_removed:operation']
    assert 'extra' in structure_problem(payload,prompt['output_contract'])
    assert structure_problem(dict(verdict='accepted',issues=[]),dict(prompt['output_contract'],exact_fields=['verdict','issues'])) is None
    with pytest.raises(ValueError):
        normalize('{"verdict":"accepted","issues":[]}\nBut the method is not defined.',prompt)


@pytest.mark.parametrize('interrupt',[False,True])
def test_native_format_repair_commits_once_and_resumes_saved_response(tmp_path,monkeypatch,interrupt):
    import grouped_experiment_fixture as f
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.output_feedback import feedbacks
    from edara.agent.research_memory import context_query
    from edara.agent.runtime import create_run,resume_run
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.output_format import is_format_operation

    class Interrupted(Exception):
        pass

    original_save=ModelCallJournal.save_response
    sent=[]
    def save(journal,call_id,raw,*,usage):
        request=journal.store.read_object(ObjectRef.parse(journal.record(call_id)['request_ref']))
        if ':model:' not in request['operation_id']:
            return original_save(journal,call_id,raw,usage=usage)
        prompt=json.loads(context_query(request).split('\n<output_correction>',1)[0])
        is_definition=prompt.get('operation')=='experiment.measurement.definition.review'
        if is_definition:
            envelope=json.loads(raw)
            provider=json.loads(base64.b64decode(envelope['provider_response_base64']))
            provider['choices'][0]['message']['content']+='\nDesign review notes: This synthetic experiment does not establish real model quality.'
            envelope['provider_response_base64']=base64.b64encode(canonical_json_bytes(provider)).decode()
            raw=canonical_json_bytes(envelope)
        result=original_save(journal,call_id,raw,usage=usage)
        if is_definition or is_format_operation(request['operation_id']):
            sent.append(request)
        if interrupt and is_format_operation(request['operation_id']):
            raise Interrupted('Saved formatting response before scientific commit.')
        return result
    monkeypatch.setattr(ModelCallJournal,'save_response',save)
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v10'
    path=tmp_path/'run'
    with create_run(path,topic_path=topic,config=config,target='exploratory-experiment',
            basis_path=basis,ports_builder=f.ports()) as task:
        if interrupt:
            with pytest.raises(Interrupted):
                f.advance_until(task,'experiment.measurement.definition.review')
        else:
            f.advance_until(task,'experiment.measurement.definition.review')
    with resume_run(path,ports_builder=f.ports()) as task:
        if interrupt:
            f.advance_until(task,'experiment.measurement.definition.review')
        assert len(sent)==2
        assert not feedbacks(task.store.view())
        execution=next(e for e in read_skill_executions(task.store.view())
            if e['skill_invocation']['capability_id']=='experiment.measurement.definition.review')
        assert execution['skill_result']['usage']['model_calls']==2
        definition=task.store.view().get('research_artifacts',execution['skill_result']['outputs']['definition_review_sha256'])
        assert definition['verdict']=='accepted'
        context=task.store.read_object(ObjectRef.parse(sent[-1]['context_ref']))
        assert context['source_refs']==[] and context['required_ids']==[]
        short=json.loads(context_query(context))
        assert set(short)=={'original_call_id','original_response_sha256','output_contract','saved_response','format_problem'}
        records=[task.store.read_object(ref) for _,ref in task.store.view().references('output_compositions')]
        assert len(records)==1 and records[0]['schema_version']==SCHEMA
        assert 'does not establish real model quality' in records[0]['retained_explanation']
        assert task.store.verify()['verdict']=='passed'
