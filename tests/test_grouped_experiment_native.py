import json
from copy import deepcopy
import pytest
import os
import grouped_experiment_fixture as f
from edara.agent.runtime import create_run
from edara.agent.runtime_export import export_payload
from edara.agent.experiment_input import derive_adoption,validate_bundle
from edara.agent.store_v2 import StateRef,StateStoreError


@pytest.mark.parametrize('bypass_output_check', [False, True])
def test_unchanged_measurement_revision_keeps_qualification_and_returns_to_case_review(tmp_path, monkeypatch, bypass_output_check):
    from edara.agent.execution_state import read_skill_executions
    from edara.errors import ArtifactValidationError
    import edara.agent.output_feedback as feedback_module
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    original=f.Transport.response
    unchanged=[]
    def response(transport,text):
        payload=original(transport,text)
        prompt=json.loads(text.split('\n<output_correction>',1)[0])
        if prompt['operation']=='experiment.measurement.plan' and 'previous_measurement_plan' in prompt['inputs']:
            payload=deepcopy(prompt['inputs']['previous_measurement_plan']['payload'])
            unchanged.append(payload)
        return payload
    monkeypatch.setattr(f.Transport,'response',response)
    if bypass_output_check:
        validate=feedback_module.validate_generated
        def bypass(model,validator,**fields):
            try:return validate(model,validator,**fields)
            except ArtifactValidationError as error:
                if 'Measurement revision has no content change' not in str(error):raise
                return deepcopy(unchanged[-1])
        monkeypatch.setattr(feedback_module,'validate_generated',bypass)
    def choose(view,default):
        order=(['proposal.method.design','experiment.measurement.review','experiment.checker.generate','experiment.code.generate']
            if unchanged else ['proposal.method.design','experiment.code.generate','experiment.measurement.plan','experiment.checker.generate'])
        for cap in order:
            found=next((a for a in view['legal_actions'] if a['capability_id']==cap),None)
            if found:return found
        return default
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(choose_action=choose,missing_checker_output_once=True)) as task:
        if bypass_output_check:
            with pytest.raises(ArtifactValidationError,match='Measurement revision has no content change'):
                f.advance_until(task,'experiment.result.review')
        else:
            f.advance_until(task,'experiment.result.review')
        executions=read_skill_executions(task.store.view())
        plans=[e for e in executions if e['skill_invocation']['capability_id']=='experiment.measurement.plan']
        completed=[e for e in plans if e['skill_result']['status']=='completed']
        assert len(completed)==1 and unchanged
        assert len([e for e in executions if e['skill_invocation']['capability_id']=='experiment.code.generate'])==1
        if not bypass_output_check:
            assert len(plans)==2 and plans[-1]['skill_result']['reason_code']=='model_output_invalid'
            feedback=[task.store.view().read_object(ref) for _,ref in task.store.view().references('output_feedback')]
            assert any('Measurement revision has no content change' in str(row['errors']) for row in feedback)
            reviews=[e for e in executions if e['skill_invocation']['capability_id']=='experiment.measurement.review']
            assert len(reviews)==2
            original_plan=completed[0]['skill_result']['outputs']['measurement_plan_sha256']
            assert all(e['skill_invocation']['inputs']['measurement_plan_sha256']==original_plan for e in reviews)
        assert task.store.verify()['verdict']=='passed'


def test_repairable_measurement_revision_reuses_code_as_draft(tmp_path,monkeypatch):
    from edara.agent.execution_state import read_skill_executions
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    original=f.Transport.response
    def response(transport,text):
        payload=original(transport,text)
        prompt=json.loads(text.split('\n<output_correction>',1)[0])
        if prompt['operation']=='experiment.measurement.plan' and 'previous_measurement_plan' in prompt['inputs']:
            # Explicit synthetic definition change, accepted independently by the fake Reviewer.
            payload['metrics'][0]['definition']+=' Count unique sample identities, not intermediate steps.'
        return payload
    monkeypatch.setattr(f.Transport,'response',response)
    original_turn=f.GroupedCoding.turn
    drafts=[]
    def turn(coder,**kwargs):
        draft=kwargs['bundle'].get('previous_draft')
        if draft:
            assert draft['files'] and draft['qualification'].startswith('draft_only')
            drafts.append(draft['implementation_sha256'])
        return original_turn(coder,**kwargs)
    monkeypatch.setattr(f.GroupedCoding,'turn',turn)
    def choose(view,default):
        for cap in ['proposal.method.design','experiment.measurement.plan','experiment.code.generate','experiment.checker.generate']:
            found=next((a for a in view['legal_actions'] if a['capability_id']==cap),None)
            if found:return found
        return default
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(choose_action=choose,missing_checker_output_once=True)) as task:
        f.advance_until(task,'experiment.result.review')
        executions=read_skill_executions(task.store.view())
        codes=[e for e in executions if e['skill_invocation']['capability_id']=='experiment.code.generate']
        assert len(codes)==2 and drafts
        old_sha=codes[0]['skill_result']['outputs']['implementation_sha256']
        assert set(drafts)=={old_sha}
        assert codes[1]['skill_invocation']['inputs']['previous_implementation_sha256']==old_sha
        assert codes[0]['skill_invocation']['inputs']['measurement_plan_sha256']!=codes[1]['skill_invocation']['inputs']['measurement_plan_sha256']
        reviews=[e for e in executions if e['skill_invocation']['capability_id']=='experiment.implementation.review']
        assert len(reviews)==1 and reviews[0]['skill_invocation']['inputs']['implementation_sha256']==codes[1]['skill_result']['outputs']['implementation_sha256']
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.parametrize('code_first',[True,False])
def test_repairable_checker_re_review_and_early_code_join(tmp_path,code_first):
    from edara.agent.execution_state import read_skill_executions
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    def choose(view,default):
        order=['proposal.method.design','experiment.measurement.review']
        order+=['experiment.code.generate','experiment.checker.generate'] if code_first else ['experiment.checker.generate','experiment.code.generate']
        for cap in order:
            found=next((a for a in view['legal_actions'] if a['capability_id']==cap),None)
            if found:return found
        return default
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(choose_action=choose,missing_checker_output_once=True)) as task:
        f.advance_until(task,'experiment.result.review')
        executions=[e for e in read_skill_executions(task.store.view()) if e['skill_result']['status']=='completed']
        caps=[e['skill_invocation']['capability_id'] for e in executions]
        assert caps.count('experiment.code.generate')==1
        assert caps.count('experiment.measurement.review')==2
        assert caps.count('experiment.checker.generate')==2
        assert caps.count('experiment.run.local')==1
        assert (caps.index('experiment.code.generate')<caps.index('experiment.checker.generate'))==code_first
        impl=next(e for e in executions if e['skill_invocation']['capability_id']=='experiment.code.generate')
        implementation=task.store.view().get('research_artifacts',impl['skill_result']['outputs']['implementation_sha256'])
        assert implementation['schema_version']=='edara.experiment-implementation/v4'
        assert 'checker_sha256' not in implementation
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.skipif(not os.environ.get('EDARA_GROUPED_DOCKER_CONFIG'),reason='Requires explicit local Docker test configuration')
def test_repairable_actual_container_case_correction_and_formal_data(tmp_path,monkeypatch):
    from pathlib import Path
    from edara.agent.execution_state import read_skill_executions
    import grouped_calculation_fixture as calculations
    frozen=json.loads(Path(os.environ['EDARA_GROUPED_DOCKER_CONFIG']).read_bytes())
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    config['exploration']['container']=frozen['exploration']['container']
    for role in config['roles']:
        config['roles'][role]['limits']['request_input_token_bound']=frozen['roles'][role]['limits']['request_input_token_bound']
    original=f.Transport.response
    injected=[]
    def response(transport,text):
        prompt=json.loads(text.split('\n<output_correction>',1)[0])
        payload=original(transport,text)
        if prompt['operation']=='experiment.measurement.review' and prompt.get('review_part')!='design':
            if not injected:
                payload['validation_cases'][0]['expected_measurements'][0]['value']+=1
                injected.append(True)
            for disposition in payload.get('dispositions',[]):
                disposition.update(action='case_corrected',reason='The injected reference error is corrected to the fixed independently derived fixture value.')
        return payload
    monkeypatch.setattr(f.Transport,'response',response)
    def choose(view,default):
        for cap in ['proposal.method.design','experiment.code.generate','experiment.measurement.review','experiment.checker.generate']:
            found=next((a for a in view['legal_actions'] if a['capability_id']==cap),None)
            if found:return found
        return default
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(actual_container=True,measurement_case=calculations,choose_action=choose)) as task:
        f.advance_until(task,'experiment.result.review')
        completed=[e for e in read_skill_executions(task.store.view()) if e['skill_result']['status']=='completed']
        caps=[e['skill_invocation']['capability_id'] for e in completed]
        assert caps.count('experiment.code.generate')==caps.count('experiment.run.local')==1
        assert caps.count('experiment.checker.generate')==caps.count('experiment.measurement.review')==2
        values=[r['value'] for r in export_payload(task.store)['materials']]
        reviews=[v for v in values if v['schema_version']=='edara.experiment-measurement-review/v3']
        revised=next(v for v in reviews if v['previous_review_sha256'])
        assert any(p['source_review_sha256'] is not None for p in revised['part_sources'])
        checked=next(v for v in values if v['schema_version']=='edara.experiment-result/v3' and v['verification_sha256'])
        assert checked['execution_validity']=='valid' and len(checked['measurements'])==162
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.parametrize('repairable,problem',[(False,'truncation'),(True,'truncation'),(True,'disposition')])
def test_partitioned_review_reuses_design_after_truncation_and_restart(tmp_path,monkeypatch,repairable,problem):
    import base64
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.research_memory import context_query
    from edara.agent.output_feedback import feedbacks
    from edara.agent.runtime import resume_run
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.grouped_measurements import PARTITIONED_REVIEW_SCHEMA
    config,topic,basis=f.config_and_inputs(tmp_path)
    if repairable:config['schema_version']='edara.agent-runtime-config/v9'
    config['roles']['scientific_reviewer']['parameters']['max_tokens']=64
    config['roles']['scientific_reviewer']['limits']['request_output_token_bound']=128
    original=ModelCallJournal.save_response
    injected=[]
    def truncated_once(journal,call_id,raw,*,usage):
        request=journal.store.read_object(ObjectRef.parse(journal.record(call_id)['request_ref']))
        query=context_query(request)
        if '"review_part"' in query:
            prompt=json.loads(query.split('\n<output_correction>',1)[0])
            if prompt['review_part']!='design' and not injected:
                envelope=json.loads(raw)
                response=json.loads(base64.b64decode(envelope['provider_response_base64']))
                if problem=='truncation':
                    response['choices'][0]['finish_reason']='length'
                    response['choices'][0]['message']['content']='{"verdict":'
                else:
                    payload=json.loads(response['choices'][0]['message']['content'])
                    payload['dispositions']=[dict(problem_id='feedback-format-error',action='case_corrected',
                        reason='Incorrectly treating an output feedback ID as a case problem.')]
                    response['choices'][0]['message']['content']=json.dumps(payload)
                envelope['provider_response_base64']=base64.b64encode(f.canonical_json_bytes(response)).decode()
                raw=f.canonical_json_bytes(envelope);injected.append(call_id)
        return original(journal,call_id,raw,usage=usage)
    monkeypatch.setattr(ModelCallJournal,'save_response',truncated_once)
    path=tmp_path/'run'
    with create_run(path,topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports()) as task:
        for _ in range(60):
            task.loop.step(created_at=f.c.NOW,policy_model=task.policy)
            if feedbacks(task.store.view()):break
        assert len(injected)==1 and len(feedbacks(task.store.view()))==1
        if problem=='disposition':
            assert 'return dispositions=[]' in json.dumps(feedbacks(task.store.view()))
        source=task.store.head()
        assert task.store.verify()['verdict']=='passed'
    with resume_run(path,ports_builder=f.ports()) as task:
        review=f.advance_until(task,'experiment.measurement.review')
        artifact=task.store.view().get('research_artifacts',review['skill_result']['outputs']['measurement_review_sha256'])
        assert artifact['schema_version']==('edara.experiment-measurement-review/v3' if repairable else PARTITIONED_REVIEW_SCHEMA) and artifact['verdict']=='accepted'
        assert len(artifact['part_receipt_sha256s'])==2
        assert review['skill_result']['usage']['model_calls']==1
        assert len(task.store.view().references('output_reuses'))==1
        requests=[task.store.read_object(r) for _,r in task.store.view().references('model_requests')]
        parts=[r for r in requests if '"review_part"' in context_query(r)]
        assert len(parts)==3
        assert sorted(r['parameters']['max_tokens'] for r in parts)==([64,64,128] if problem=='truncation' else [64,64,64])
        if problem=='disposition':
            assert 'disposition_problem_ids' in context_query(parts[-1])
            assert 'return dispositions=[]' in context_query(parts[-1])
        assert len(task.store.view(source).references('output_reuses'))==0
        assert task.store.verify()['verdict']=='passed'


def test_partitioned_review_rejects_missing_and_wrong_part():
    from edara.agent.measurement_skills import merge_review_parts,validate_review_part
    from edara.errors import ArtifactValidationError
    inputs=dict(measurement_plan={'payload':f.plan_payload()},method={},experiment_plan={})
    design=dict(verdict='accepted',issues=[],validation_cases=[])
    with pytest.raises(ArtifactValidationError,match='omits critical'):
        merge_review_parts(inputs,[design])
    with pytest.raises(ArtifactValidationError,match='must not include'):
        validate_review_part(dict(design,validation_cases=[{}]),inputs,'design')


@pytest.mark.parametrize('repairable',[False,True])
@pytest.mark.parametrize('wrong_formal',[False,True])
def test_grouped_native_execution_and_audit(tmp_path,wrong_formal,monkeypatch,repairable):
    config,topic,basis=f.config_and_inputs(tmp_path)
    if repairable:config['schema_version']='edara.agent-runtime-config/v9'
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(wrong_formal=wrong_formal)) as task:
        from dataclasses import replace
        commit=task.store.commit
        rejected=[]
        def checked_commit(head,batch):
            verification=[u.value for u in batch.updates if u.value.object_schema=='edara.experiment-verification/v1']
            if verification:
                removed={r.sha256 for r in verification}
                broken=replace(batch,updates=tuple(u for u in batch.updates if u.value.sha256 not in removed),
                    audit_refs=tuple(r for r in batch.audit_refs if r.sha256 not in removed))
                with pytest.raises((StateStoreError,ValueError)):
                    commit(head,broken)
                assert task.store.head()==head
                rejected.append(True)
            return commit(head,batch)
        monkeypatch.setattr(task.store,'commit',checked_commit)
        f.advance_until(task,'experiment.result.review')
        assert rejected
        values=[r['value'] for r in export_payload(task.store)['materials']]
        results=[v for v in values if v['schema_version']=='edara.experiment-result/v3']
        assert len(results)==2
        raw=next(v for v in results if v['verification_sha256'] is None)
        checked=next(v for v in results if v['verification_sha256'] is not None)
        assert raw['execution_validity']=='unverified'
        assert checked['execution_validity']==('invalid' if wrong_formal else 'valid')
        assert raw['raw_artifacts']==checked['raw_artifacts']
        assert len(checked['measurements'])==2
        assert not any(v['schema_version'].startswith('edara.experiment-feedback-decision/') for v in values)
        from edara.agent.container_execution import DockerExperimentExecutor
        def no_execution(*args,**kwargs):raise AssertionError('Historical audit executed generated code.')
        monkeypatch.setattr(DockerExperimentExecutor,'execute',no_execution)
        assert task.store.verify()['verdict']=='passed'
        reports=list((task.store.run_dir/'reports').glob('x4-a-*/experiments/*/experiment.json'))
        assert len(reports)==2
        assert any(json.loads(p.read_text())['x4_a']=='verification_pending' for p in reports)


@pytest.mark.parametrize('needs_revision',[False,True])
def test_design_adoption_uses_original_review_without_control(tmp_path,needs_revision):
    import importlib.util
    from pathlib import Path
    module_spec=importlib.util.spec_from_file_location('input_export',Path(__file__).parents[1]/'tools/export_reviewed_experiment_input.py')
    module=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(module)
    config,topic,basis=f.config_and_inputs(tmp_path)
    with create_run(tmp_path/'source',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports()) as source:
        card=f.advance_until(source,'proposal.execution_card.compile')['skill_result']['outputs']['execution_card_sha256']
        bundle=module.export_input(source.store,card)
        validate_bundle(bundle)
        reference=source.store.head()
    path=tmp_path/'reviewed-input.json';path.write_bytes(f.canonical_json_bytes(bundle))
    with create_run(tmp_path/'adopted',topic_path=topic,config=config,target='exploratory-experiment',experiment_input_path=path,
                    ports_builder=f.ports(measurement_design_problem_once=needs_revision)) as adopted:
        execution=f.advance_until(adopted,'experiment.measurement.review')
        assert execution['skill_result']['outputs']['accepted'] is not needs_revision
        values=[r['value'] for r in export_payload(adopted.store)['materials']]
        assert len([v for v in values if v['schema_version']=='edara.experiment-design-adoption/v1'])==1
        assert not any(v['schema_version']=='edara.proposal-issue-ledger/v1' for v in values)
        assert adopted.store.head().run_id!=reference.run_id
        if needs_revision:
            f.advance_until(adopted,'experiment.result.review')
        assert adopted.store.verify()['verdict']=='passed'


@pytest.mark.parametrize('problem',['measurement_design_problem_once','implementation_problem_once'])
def test_review_feedback_reaches_real_repair_inputs(tmp_path,problem):
    from edara.agent.execution_state import read_skill_executions
    config,topic,basis=f.config_and_inputs(tmp_path)
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(**{problem:True})) as task:
        f.advance_until(task,'experiment.result.review')
        executions=read_skill_executions(task.store.view())
        capability='proposal.experiment.minimum.design' if problem=='measurement_design_problem_once' else 'experiment.code.generate'
        matches=[e for e in executions if e['skill_invocation']['capability_id']==capability]
        assert len(matches)==2
        assert task.store.verify()['verdict']=='passed'


def test_missing_checker_output_commits_failure_and_returns_to_repair(tmp_path):
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.research_memory import context_query
    config,topic,basis=f.config_and_inputs(tmp_path)
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(missing_checker_output_once=True)) as task:
        first=f.advance_until(task,'experiment.checker.generate')
        assert first['skill_result']['outputs']['checks_passed'] is False
        failed=task.store.view().get('research_artifacts',first['skill_result']['outputs']['checker_sha256'])
        assert 'verification_process_failed' in failed['validation_runs'][0]['comparison']['errors']
        assert "verification_output_invalid: 'recomputed.json'" in failed['validation_runs'][0]['comparison']['errors']
        before=task.store.head()
        assert task.store.verify()['verdict']=='passed'
        f.advance_until(task,'experiment.code.generate')
        checks=[e for e in read_skill_executions(task.store.view()) if e['skill_invocation']['capability_id']=='experiment.checker.generate']
        assert len(checks)==2 and checks[1]['skill_result']['outputs']['checks_passed'] is True
        assert task.store.view(before).get('research_artifacts',first['skill_result']['outputs']['checker_sha256'])==failed
        requests=[task.store.read_object(r) for _,r in task.store.view().references('model_requests')]
        repair=[json.loads(context_query(r)) for r in requests if '"previous_checker"' in context_query(r)]
        assert len(repair)==1
        diagnostic=repair[0]['inputs']['previous_checker']['diagnostics'][0]
        assert diagnostic['exit_code']==1 and 'stderr' in diagnostic
        assert diagnostic['raw_files'] and diagnostic['queries']
        assert diagnostic['observed_outputs']==[]
        assert all('value' not in row and 'undefined_reason' not in row for row in diagnostic['queries'])
        assert 'expected_measurements' not in diagnostic and 'explanation' not in diagnostic
        assert task.store.verify()['verdict']=='passed'


def test_checker_failure_repairs_and_reverifies_without_repeating_experiment(tmp_path):
    from edara.agent.execution_state import read_skill_executions
    config,topic,basis=f.config_and_inputs(tmp_path)
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(checker_failure_once=True)) as task:
        f.advance_until(task,'experiment.result.review')
        executions=read_skill_executions(task.store.view())
        assert len([e for e in executions if e['skill_invocation']['capability_id']=='experiment.run.local'])==1
        values=[r['value'] for r in export_payload(task.store)['materials']]
        results=[v for v in values if v['schema_version']=='edara.experiment-result/v3']
        assert len(results)==3
        assert {r['execution_validity'] for r in results}=={'unverified','invalid','valid'}
        assert all(r['raw_artifacts']==results[0]['raw_artifacts'] for r in results)
        assert len([v for v in values if v['schema_version']=='edara.experiment-checker/v1'])==2
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.skipif(not os.environ.get('EDARA_GROUPED_DOCKER_CONFIG'),reason='Explicit existing Docker image configuration required.')
@pytest.mark.parametrize('complex_case',[False,True],ids=['paired-basic','parameter-grid'])
def test_actual_container_grouped_native_chain(tmp_path,complex_case):
    from pathlib import Path
    from edara.agent.contracts import canonical_json_bytes
    frozen=json.loads(Path(os.environ['EDARA_GROUPED_DOCKER_CONFIG']).read_bytes())
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['exploration']['container']=frozen['exploration']['container']
    for role in config['roles']:
        config['roles'][role]['limits']['request_input_token_bound']=frozen['roles'][role]['limits']['request_input_token_bound']
    import grouped_calculation_fixture as calculations
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(actual_container=True,measurement_case=calculations if complex_case else None)) as task:
        f.advance_until(task,'experiment.result.review')
        payload=export_payload(task.store)
        results=[r['value'] for r in payload['materials'] if r['ref']['object_schema']=='edara.experiment-result/v3']
        assert len(results)==2
        checked=next(r for r in results if r['verification_sha256'])
        assert checked['execution_validity']=='valid'
        if complex_case:
            assert len(checked['measurements'])==162
            assert len([c for c in checked['metric_checks'] if c['status']=='not_checked'])==20
        assert task.store.verify()['verdict']=='passed'
        destination=os.environ.get('EDARA_GROUPED_DOCKER_REPORT')
        if destination:
            from edara.agent.runtime_export import export_run
            export_run(task.store,Path(destination)/('parameter-grid' if complex_case else 'paired-basic'),reference=task.store.head())
