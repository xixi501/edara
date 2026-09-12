from copy import deepcopy
import json

import pytest

from edara.errors import ArtifactValidationError
from edara.agent.contracts import canonical_json_bytes
from edara.agent.experiment_review_context import (
    implementation_review_parts, merge_implementation_reviews, project_review_inputs,
)


def review_inputs():
    cases = [dict(case_id=f'part-{i // 2}:case-{i}', explanation='independent derivation ' + 'x'*900,
                  raw_files=[dict(path='raw.csv', content=f'value\n{i}\n')],
                  expected_measurements=[dict(metric='error', value=i)]) for i in range(8)]
    operation = dict(binding_sha256='a'*64, state='removed', result=dict(exit_code=0,error='',
        oom_killed=False,source_unchanged=True,output_files=[]))
    return dict(execution_card=dict(steps=['formula'],claim='limited'),experiment_plan=dict(steps=['formula']),
        method=dict(formula='not omitted'),implementation=dict(code_identity='kept'),
        source_files=[dict(path='experiment.py',content='complete experiment')],
        checker_source_files=[dict(path='checker.py',content='independent checker')],
        measurement_plan=dict(scientific_rules=['units','samples','tolerance']),
        measurement_review=dict(validation_cases=cases),
        checker=dict(validation_runs=[dict(case_id=c['case_id'],operation=deepcopy(operation),
            comparison=dict(valid=True),records=[]) for c in cases]))


def test_partition_preserves_all_cases_science_and_reconstructable_files():
    inputs=review_inputs()
    before=deepcopy(inputs)
    parts=implementation_review_parts(inputs,input_limit=6000)
    assert len(parts)>1 and inputs==before
    seen=[]
    for index,part in enumerate(parts):
        assert len(canonical_json_bytes(part))<6500
        assert part['review_partition']['index']==index
        for key in ('method','experiment_plan','measurement_plan','implementation','source_files','checker_source_files'):
            assert part[key]==inputs[key]
        for case in part['measurement_review']['validation_cases']:
            original=next(c for c in inputs['measurement_review']['validation_cases'] if c['case_id']==case['case_id'])
            restored=deepcopy(case)
            restored['raw_files']=[part['measurement_review']['raw_files_by_ref'][key] for key in restored.pop('raw_file_refs')]
            assert restored==original
            seen.append(case['case_id'])
    assert seen==[c['case_id'] for c in inputs['measurement_review']['validation_cases']]
    accepted=dict(verdict='accepted',issues=[])
    assert merge_implementation_reviews(parts,[accepted]*len(parts))==accepted
    with pytest.raises(ArtifactValidationError,match='omits'):
        merge_implementation_reviews(parts,[accepted]*(len(parts)-1))
    rejected=dict(verdict='revision_required',issues=[dict(code='numeric',message='Explain rounding drift.',scientific_change=False,paths=['experiment.py'])])
    assert merge_implementation_reviews(parts,[rejected])==rejected


def test_incomplete_checker_coverage_and_unsplittable_case_are_explicit():
    inputs=review_inputs()
    inputs['checker']['validation_runs'].pop()
    with pytest.raises(ArtifactValidationError,match='coverage'):
        implementation_review_parts(inputs)
    with pytest.raises(ArtifactValidationError,match='complete.*case'):
        implementation_review_parts(review_inputs(),input_limit=100)


def test_request_port_uses_bound_part_and_keeps_trial_scope():
    from edara.agent.proposal_model_ports import ExperimentModelReviewer
    class Model:
        def call(self,**kwargs):
            self.request=kwargs
            return dict(verdict='accepted',issues=[]),{},{}
    model=Model()
    inputs=review_inputs()
    inputs['trial_diagnostics']=[dict(scientific_status='unreviewed_trial_output',diagnostics=[dict(value=dict(core_support=False))])]
    part=implementation_review_parts(inputs,input_limit=6500)[0]
    port=ExperimentModelReviewer(model,{})
    port.review_implementation(**inputs,review_part=part)
    request=json.loads(model.request['prompt'])
    assert request['inputs']==part
    assert request['inputs']['trial_diagnostics'][0]['diagnostics'][0]['value']['core_support'] is False
    assert 'do not change scientific thresholds' in request['instruction']


def test_bound_trial_diagnostics_preserve_historical_code_and_reject_wrong_bytes(tmp_path):
    from edara.agent.experiment_continuation import _export_coding_draft
    from edara.agent.experiment_cycle import EXPERIMENT_CODECS
    from edara.agent.experiment_review_context import implementation_review_inputs
    from edara.agent.research_workspace_v2 import RESEARCH_CODECS,ResearchWorkspaceV2
    from edara.agent.store_v2 import AgentStateStoreV2,CommitBatch,StateUpdate,ObjectRef
    from test_isolated_experiment import setup,fixture_transition
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'review-trial'}) as store:
        workspace=ResearchWorkspaceV2(store,input_refs=[])
        _,_,original,_,_=setup(tmp_path,store.head().as_dict(),workspace)
        ref=store.put_object('research_artifact',original)
        store.commit(store.head(),CommitBatch((StateUpdate('research_artifacts',ref.sha256,ref),)))
        directory=tmp_path/'implementation'
        rounds=json.loads((directory/'coding-rounds.json').read_bytes())['rounds']
        draft=_export_coding_draft(store,store.view(),directory,rounds,rounds[-1])
        implementation=deepcopy(original)
        implementation['measurement_plan_sha256']='plan'
        def bind_request(value):
            request=workspace.write_bytes(canonical_json_bytes(dict(bundle=dict(coding_draft=value))),suffix='experiment')
            for turn in implementation['coding_rounds']:
                for row in turn['records']:
                    if row['path']=='request.json':row['object_ref']=request
        bind_request(draft)
        objects={'impl':implementation,'checker':dict(measurement_review_sha256='review',source_artifacts=[]),
                 'plan':{},'review':{},'card':{},'experiment':{},'method':{}}
        call=dict(inputs=dict(implementation_sha256='impl',checker_sha256='checker',execution_card_sha256='card',
                             experiment_plan_sha256='experiment',method_sha256='method'))
        inputs=implementation_review_inputs(call,objects.__getitem__,store.read_blob)
        history=[r for r in inputs['trial_diagnostics'] if r['source_kind']=='historical_trial']
        assert len(history)==1
        assert history[0]['scientific_status']=='unreviewed_historical_trial_output'
        assert history[0]['source_implementation_ref']==ref.as_dict()
        assert history[0]['source_files']==original['coding_rounds'][0]['source_files']
        current=next(r for r in inputs['trial_diagnostics'] if r['source_kind']=='current_coding_trial')
        assert current['diagnostics'][0]['value']==history[0]['diagnostics'][0]['value']
        bad=deepcopy(draft)
        bad['trial_sources'][0]['files'][0]['content_base64']='e30='
        bind_request(bad)
        with pytest.raises(ArtifactValidationError,match='bytes differ'):
            implementation_review_inputs(call,objects.__getitem__,store.read_blob)


def test_native_partitioned_implementation_review_reuses_completed_part_after_restart(tmp_path,monkeypatch):
    import base64
    import grouped_experiment_fixture as f
    import edara.agent.experiment_review_context as context
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.output_feedback import feedbacks
    from edara.agent.research_memory import context_query
    from edara.agent.runtime import create_run,resume_run
    from edara.agent.store_v2 import ObjectRef
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    response=f.Transport.response
    def two_cases(transport,text):
        result=response(transport,text)
        prompt=json.loads(text.split('\n<output_correction>',1)[0])
        if prompt['operation']=='experiment.measurement.review' and result.get('validation_cases'):
            case=deepcopy(result['validation_cases'][0])
            result['validation_cases'][0]['explanation']+=' Independent hand calculation. '*50
            case['case_id']+='-repeat'
            case['explanation']+=' Same known calculation with separately identified fixture. '*30
            result['validation_cases'].append(case)
        return result
    monkeypatch.setattr(f.Transport,'response',two_cases)
    build_parts=context.implementation_review_parts
    def small_parts(inputs,**kwargs):
        size=len(canonical_json_bytes(project_review_inputs(inputs)))
        parts=build_parts(inputs,input_limit=size-800)
        assert len(parts)==2
        return parts
    monkeypatch.setattr(context,'implementation_review_parts',small_parts)
    save_response=ModelCallJournal.save_response
    injected=[]
    def malformed_second_part(journal,call_id,raw,*,usage):
        request=journal.store.read_object(ObjectRef.parse(journal.record(call_id)['request_ref']))
        query=context_query(request)
        if '"review_partition"' not in query:
            return save_response(journal,call_id,raw,usage=usage)
        prompt=json.loads(query.split('\n<output_correction>',1)[0])
        partition=prompt.get('inputs',{}).get('review_partition')
        if prompt['operation']=='review_experiment_implementation' and partition['index']==1 and not injected:
            envelope=json.loads(raw)
            provider=json.loads(base64.b64decode(envelope['provider_response_base64']))
            provider['choices'][0]['message']['content']=json.dumps(dict(verdict='accepted',issues=[],unexpected=True))
            envelope['provider_response_base64']=base64.b64encode(canonical_json_bytes(provider)).decode()
            raw=canonical_json_bytes(envelope)
            injected.append(call_id)
        return save_response(journal,call_id,raw,usage=usage)
    monkeypatch.setattr(ModelCallJournal,'save_response',malformed_second_part)
    path=tmp_path/'run'
    with create_run(path,topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports()) as task:
        for _ in range(80):
            task.loop.step(created_at=f.c.NOW,policy_model=task.policy)
            if feedbacks(task.store.view()):break
            assert task.loop.status()['status']=='running',task.loop.status()
        assert len(injected)==1 and len(feedbacks(task.store.view()))==1
        before=task.store.head()
        assert task.store.verify()['verdict']=='passed'
    with resume_run(path,ports_builder=f.ports()) as task:
        from edara.agent.isolated_experiment import _validate_partitioned_implementation_review
        from edara.agent.experiment_cycle import _content_id
        from edara.agent.store_v2 import StateStoreError
        commit=task.store.commit
        rejected=[]
        def reject_false_bindings(head,batch):
            refs={r.sha256:r for r in batch.audit_refs}
            review_refs=[u.value for u in batch.updates if u.value.object_schema==context.PARTITIONED_REVIEW_SCHEMA]
            if review_refs:
                record=next(task.store.read_object(u.value) for u in batch.updates if u.collection=='executions')
                call=task.store.read_object(ObjectRef.parse(record['prepared_ref']))['invocation']
                view=task.store.view(head,staged_refs=[*(u.value for u in batch.updates),*batch.audit_refs])
                def read(sha):return task.store.read_object(refs.get(sha) or view.reference('research_artifacts',sha))
                review_sha=review_refs[0].sha256
                for kind in ('input','receipt','omission'):
                    bad=deepcopy(read(review_sha))
                    if kind=='input':bad['review_parts'][0]['input_sha256']='f'*64
                    elif kind=='receipt':bad['review_parts'][0]['receipt_sha256']=bad['review_parts'][1]['receipt_sha256']
                    else:
                        bad['review_parts']=bad['review_parts'][1:]
                        bad['review_parts'][0]['index']=0
                    bad['review_id']=_content_id('implementation-review',{k:v for k,v in bad.items() if k!='review_id'})
                    with pytest.raises(StateStoreError,match='part|omits|receipt'):
                        _validate_partitioned_implementation_review(view,call,record['skill_result'],
                            lambda sha:bad if sha==review_sha else read(sha),batch)
                    rejected.append(kind)
            return commit(head,batch)
        monkeypatch.setattr(task.store,'commit',reject_false_bindings)
        execution=f.advance_until(task,'experiment.implementation.review')
        result=execution['skill_result']
        review=task.store.view().get('research_artifacts',result['outputs']['implementation_review_sha256'])
        assert review['schema_version']==context.PARTITIONED_REVIEW_SCHEMA
        assert review['verdict']=='accepted' and len(review['review_parts'])==2
        assert result['usage']['model_calls']==1
        assert len(task.store.view().references('output_reuses'))==1
        requests=[task.store.read_object(r) for _,r in task.store.view().references('model_requests')]
        prompts=[json.loads(context_query(r).split('\n<output_correction>',1)[0]) for r in requests
                 if '"review_partition"' in context_query(r)]
        reviewed=[p for p in prompts if p['operation']=='review_experiment_implementation']
        assert len(reviewed)==3
        assert [p['inputs']['review_partition']['index'] for p in reviewed].count(0)==1
        assert any(t['diagnostic_status']=='available' for t in reviewed[-1]['inputs']['trial_diagnostics'])
        assert len(task.store.view(before).references('output_reuses'))==0
        assert rejected==['input','receipt','omission']
        assert task.store.verify()['verdict']=='passed'
