from copy import deepcopy
import gzip
import importlib.util
import json
from pathlib import Path

import pytest

import grouped_experiment_fixture as f
from edara.agent.codex_coding import CodingUnavailable, coding_schema
from edara.agent.coding_contract import coding_contract, contract_files, bind_handoff, validate_trial_groups
from edara.agent.experiment_continuation import export_continuation, validate_continuation
from edara.agent.experiment_input import validate_bundle
from edara.agent.runtime import create_run, resume_run


def test_frozen_labels_and_artifact_binding_do_not_change_computed_values():
    plan=dict(payload=f.plan_payload())
    plan['payload']['metrics'][0]['groups']=[dict(dimensions={'r':['0.9','1.0']},expected_count=2)]
    contract=coding_contract(dict(measurement_plan=plan,measurement_plan_sha256='a'*64,
        execution_card_sha256='b'*64,execution_card=dict(expected_artifacts=[dict(artifact_id='raw',produced_by='measure')])) )
    assert set(contract_files(contract))=={'edara_contract.py','edara_contract.json'}
    raw=dict(output_bindings=[dict(path='raw.csv',artifact_ids=['raw'],step_ids=['mistyped'])])
    assert bind_handoff(raw,contract)['output_bindings'][0]['step_ids']==['measure']
    assert raw['output_bindings'][0]['step_ids']==['mistyped']
    rows=[dict(f.row('a',0.2),dimensions={'r':r}) for r in ['0.90000000000000002','1.0']]
    result=validate_trial_groups(f.canonical_json_bytes(dict(schema_version=f.GROUPED_OUTPUT_SCHEMA,measurements=rows)),plan)
    assert not result['valid'] and result['missing_count']==result['extra_count']==1
    assert rows[0]['value']==0.2 and rows[0]['dimensions']['r']=='0.90000000000000002'


@pytest.mark.parametrize('grouped',[False,True])
def test_artifact_enum_does_not_restrict_step_ids_paths_or_arguments(grouped):
    schema=json.loads(json.dumps(coding_schema(grouped=grouped,
        contract={'artifact_producers':{'results':'measure'}})))
    properties=schema['properties']
    binding=properties['output_bindings']['items']['properties']
    assert binding['artifact_ids']['items']['enum']==['results']
    for field in (binding['step_ids'],properties['arguments'],properties['checks'],
                  properties['correspondence']['items']['properties']['paths']):
        assert field=={'type':'array','items':{'type':'string'}}


def test_historical_trial_carries_original_small_json_and_rejects_cross_binding(tmp_path):
    import base64
    import hashlib
    from edara.agent.experiment_continuation import _export_coding_draft, validate_trial_source
    from edara.agent.experiment_cycle import EXPERIMENT_CODECS
    from edara.agent.research_workspace_v2 import RESEARCH_CODECS, ResearchWorkspaceV2
    from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate
    from test_isolated_experiment import setup, fixture_transition
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'historical-trial'}) as store:
        _,_,implementation,_,_=setup(tmp_path,store.head().as_dict(),ResearchWorkspaceV2(store,input_refs=[]))
        ref=store.put_object('research_artifact',implementation)
        store.commit(store.head(),CommitBatch((StateUpdate('research_artifacts',ref.sha256,ref),)))
        directory=tmp_path/'implementation'
        rounds=json.loads((directory/'coding-rounds.json').read_bytes())['rounds']
        draft=_export_coding_draft(store,store.view(),directory,rounds,rounds[-1])
        assert draft['qualification']=='unreviewed_draft'
        assert len(draft['trial_sources'])==1
        source=validate_trial_source(draft['trial_sources'][0])
        assert source['source_implementation']['ref']==ref.as_dict()
        assert source['source_state_ref']==store.head().as_dict()
        assert [row['path'] for row in source['files']]==['metrics.json']
        row=source['files'][0]
        raw=(directory/'trials/1/outputs/metrics.json').read_bytes()
        assert base64.b64decode(row['content_base64'])==raw
        assert row['sha256']==hashlib.sha256(raw).hexdigest()
        for kind in ('bytes','omission','round','source'):
            bad=deepcopy(source)
            if kind=='bytes':bad['files'][0]['content_base64']=base64.b64encode(b'{}').decode()
            elif kind=='omission':bad['files']=[]
            elif kind=='round':bad['round']=2
            else:bad['source_implementation']['ref']['sha256']='0'*64
            with pytest.raises(Exception,match='differ|omits'):
                validate_trial_source(bad)
        (directory/'trials/1/outputs/metrics.json').write_bytes(b'{}')
        with pytest.raises(Exception,match='bytes differ'):
            _export_coding_draft(store,store.view(),directory,rounds,rounds[-1])


def test_adopted_measurements_and_coding_resume_do_not_recall_upstream(tmp_path,monkeypatch):
    from edara.agent.execution_state import read_skill_executions
    spec=importlib.util.spec_from_file_location('input_export',Path(__file__).parents[1]/'tools/export_reviewed_experiment_input.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    def choose(view,default):
        return next((a for a in view['legal_actions'] if a['capability_id']=='experiment.code.generate'),default)
    with create_run(tmp_path/'design',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(choose_action=choose)) as source:
        card=f.advance_until(source,'proposal.execution_card.compile')['skill_result']['outputs']['execution_card_sha256']
        original=module.export_input(source.store,card)
    path=tmp_path/'design.json';path.write_bytes(f.canonical_json_bytes(original))
    with create_run(tmp_path/'source',topic_path=topic,config=config,target='exploratory-experiment',experiment_input_path=path,
                    ports_builder=f.ports(choose_action=choose)) as source:
        f.advance_until(source,'experiment.code.generate')
        work=next((source.store.run_dir/'experiments').glob('implementation-*'))
        continued=export_continuation(source.store,work)
        validate_bundle(continued)
        old_head=source.store.head()
        assert source.store.verify()['verdict']=='passed'
    for field in ('review_calls','coding_draft'):
        bad=deepcopy(continued)
        if field=='review_calls':bad['continuation'][field].pop()
        else:bad['continuation'][field]['files'][0]['content']+='changed'
        with pytest.raises(Exception,match='omits|differ'):
            validate_continuation(bad)
    path=tmp_path/'continuation.json.gz';path.write_bytes(gzip.compress(f.canonical_json_bytes(continued),mtime=0))
    calls=[];failed=[];upstream=[]
    original_turn=f.GroupedCoding.turn
    original_response=f.Transport.response
    def response(transport,text):
        operation=json.loads(text.split('\n<output_correction>',1)[0])['operation']
        upstream.append(operation)
        return original_response(transport,text)
    def turn(coder,**kwargs):
        directory=kwargs['directory'];directory.mkdir(parents=True,exist_ok=True)
        saved=directory/'response.json'
        if saved.exists():return json.loads(saved.read_bytes())
        (directory/'request.json').write_bytes(f.canonical_json_bytes(dict(bundle=kwargs['bundle'],previous=kwargs['previous'])))
        if directory.name=='2' and not failed:
            failed.append(True)
            raise CodingUnavailable('coding_authentication_required','Synthetic expired login; preserve current turn.')
        calls.append(directory.name)
        payload=original_turn(coder,**kwargs)
        payload['status']='request_trial' if directory.name=='1' else 'ready_for_review'
        if directory.name=='2':payload['files']=[] # Metadata-only repair retains the validated source snapshot.
        saved.write_bytes(f.canonical_json_bytes(payload))
        return payload
    monkeypatch.setattr(f.GroupedCoding,'turn',turn)
    monkeypatch.setattr(f.Transport,'response',response)
    target=tmp_path/'continued'
    with create_run(target,topic_path=topic,config=config,target='exploratory-experiment',experiment_input_path=path,
                    ports_builder=f.ports(choose_action=choose)) as task:
        from edara.agent import experiment_continuation as continuation
        from edara.agent.experiment_cycle import _content_id
        from edara.errors import ArtifactValidationError
        captured=task.store.view().get('experiment_inputs','current')
        assert captured['schema_version']==continuation.CAPTURE_SCHEMA
        assert all(r['encoding']=='json' for r in captured['objects'])
        with monkeypatch.context() as hot:
            hot.setattr(continuation,'validate_continuation',lambda _:pytest.fail('Hot read reparses original streams'))
            assert task.store.view().get('experiment_inputs','current')==captured
        bad=deepcopy(captured)
        bad['continuation']['coding_draft']['prior_feedback'].append({'error':'invented'})
        bad['bundle_id']=_content_id('experiment-continuation',{k:v for k,v in bad.items() if k!='bundle_id'})
        with pytest.raises(ArtifactValidationError,match='projection differs'):
            continuation.validate_capture_proof(bad,task.store.read_blob)
        with pytest.raises(ArtifactValidationError,match='proof bytes differ'):
            continuation.validate_capture_proof(captured,lambda _:gzip.compress(f.canonical_json_bytes(continued)+b' '))
        for _ in range(30):
            task.loop.step(created_at=f.c.NOW,policy_model=task.policy)
            if task.loop.status()['status']=='paused':break
        assert task.loop.status()['reason_code']=='coding_authentication_required'
        used=task.loop.status()['usage']
        operations=list(target.glob('experiments/*/trials/*/operation.json'))
        assert len(operations)==1
        trial=operations[0].read_bytes()
        assert upstream==[] and calls==['1']
    with resume_run(target,ports_builder=f.ports(choose_action=choose)) as task:
        result=f.advance_until(task,'experiment.code.generate')
        assert calls==['1','2'] and upstream==[]
        assert task.loop.status()['usage']==used
        assert operations[0].read_bytes()==trial
        implementation=task.store.view().get('research_artifacts',result['skill_result']['outputs']['implementation_sha256'])
        assert implementation['measurement_review_sha256']==continued['continuation']['measurement_review_sha256']
        assert task.store.head().run_id!=old_head.run_id
        assert task.store.verify()['verdict']=='passed'
        # The third export reuses a prior measurement; it must not invent a
        # fresh review request against this run's unrelated adoption identity.
        work=next((target/'experiments').glob('implementation-*'))
        exported=export_continuation(task.store,work)
        validate_continuation(exported)
        assert exported['source_state_ref']==continued['source_state_ref']
        assert exported['continuation']['review_calls']==continued['continuation']['review_calls']
        assert exported['continuation']['coding_draft']['source_state_ref']==task.store.head().as_dict()
        historical=exported['continuation']['coding_draft']['trial_sources']
        assert len(historical)==1 and historical[0]['files']
        executions=read_skill_executions(task.store.view())
        for e in executions:
            if e['skill_invocation']['capability_id'] in {'experiment.measurement.plan','experiment.measurement.review'}:
                assert 'reused_without_model_call' in e['skill_result']['reason_code']
        f.advance_until(task,'experiment.result.review')
        assert not set(upstream)&{'experiment.measurement.plan','experiment.measurement.review',
                                   'design_method','design_experiment','review_design'}
        assert task.store.verify()['verdict']=='passed'
    # Adopt that third-generation bundle, then actually re-review a failed
    # checker group. The immediate adopted input differs from the first design.
    reexported=tmp_path/'reexported.json.gz'
    reexported.write_bytes(gzip.compress(f.canonical_json_bytes(exported),mtime=0))
    upstream.clear()
    def review_first(view,default):
        for capability in ('experiment.measurement.review','experiment.checker.generate'):
            selected=next((a for a in view['legal_actions'] if a['capability_id']==capability),None)
            if selected:return selected
        return default
    with create_run(tmp_path/'third-generation',topic_path=topic,config=config,target='exploratory-experiment',
            experiment_input_path=reexported,ports_builder=f.ports(choose_action=review_first,missing_checker_output_once=True)) as task:
        captured=task.store.view().get('experiment_inputs','current')
        immediate=captured['continuation']['adoption_input']
        assert immediate['input_sha256']==captured['continuation']['design_adoption']['input_bundle_sha256']
        from edara.agent.experiment_continuation import _adoption_input_projection
        next_input=_adoption_input_projection(captured)
        assert next_input['input_sha256']!=captured['continuation']['original_design']['input_sha256']
        for _ in range(50):
            task.loop.step(created_at=f.c.NOW,policy_model=task.policy)
            reviews=[e for e in read_skill_executions(task.store.view())
                     if e['skill_invocation']['capability_id']=='experiment.measurement.review'
                     and e['skill_result']['status']=='completed'
                     and e['skill_invocation']['inputs'].get('previous_review_sha256','0'*64)!='0'*64]
            if reviews:break
            assert task.loop.status()['status']=='running',task.loop.status()
        assert reviews and 'experiment.measurement.review' in upstream
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.skipif(not __import__('os').environ.get('EDARA_GROUPED_DOCKER_CONFIG'),reason='Explicit local Docker fixture only')
def test_frozen_label_helper_runs_under_container_isolated_python(tmp_path):
    import os
    from edara.agent.container_execution import DockerExperimentExecutor,file_manifest
    frozen=json.loads(Path(os.environ['EDARA_GROUPED_DOCKER_CONFIG']).read_bytes())
    executor=DockerExperimentExecutor(**frozen['exploration']['container'],timeout_seconds=60)
    plan=dict(payload=f.plan_payload())
    plan['payload']['metrics'][0]['groups']=[dict(dimensions={'r':['0.9','1.0']},expected_count=2)]
    contract=coding_contract(dict(measurement_plan=plan,measurement_plan_sha256='a'*64,execution_card_sha256='b'*64,
        execution_card=dict(expected_artifacts=[dict(artifact_id='raw',produced_by='measure')])))
    source=tmp_path/'source';source.mkdir()
    inputs=tmp_path/'inputs';inputs.mkdir()
    for name,content in contract_files(contract).items():(source/name).write_text(content,encoding='utf-8')
    (source/'probe.py').write_text('import json,runpy\nfrom pathlib import Path\n'
        'm=runpy.run_path(str(Path(__file__).with_name("edara_contract.py")))\n'
        'Path("/outputs/labels.json").write_text(json.dumps(list(m["measurements"]())))\n',encoding='utf-8')
    operation=tmp_path/'operation'
    record=executor.execute(operation_directory=operation,operation_id='frozen-label-test',source_directory=source,
        source_files=file_manifest(source),input_directory=inputs,entrypoint='probe.py',arguments=[],kind='trial',card_sha256='b'*64)
    assert record['state']=='removed' and record['result']['exit_code']==0
    rows=json.loads((operation/'outputs/labels.json').read_bytes())
    assert [r['dimensions']['r'] for r in rows]==['0.9','1.0']
    assert all('value' not in r for r in rows)


def test_corrected_case_review_continues_with_complete_prior_proof(tmp_path,monkeypatch):
    spec=importlib.util.spec_from_file_location('input_export',Path(__file__).parents[1]/'tools/export_reviewed_experiment_input.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v9'
    def choose(view,default):
        for cap in ['proposal.method.design','experiment.measurement.review','experiment.checker.generate','experiment.code.generate']:
            action=next((a for a in view['legal_actions'] if a['capability_id']==cap),None)
            if action:return action
        return default
    with create_run(tmp_path/'design',topic_path=topic,config=config,target='exploratory-experiment',basis_path=basis,
                    ports_builder=f.ports(choose_action=choose)) as source:
        card=f.advance_until(source,'proposal.execution_card.compile')['skill_result']['outputs']['execution_card_sha256']
        original=module.export_input(source.store,card)
    path=tmp_path/'design.json';path.write_bytes(f.canonical_json_bytes(original))
    with create_run(tmp_path/'source',topic_path=topic,config=config,target='exploratory-experiment',experiment_input_path=path,
                    ports_builder=f.ports(choose_action=choose,missing_checker_output_once=True)) as source:
        f.advance_until(source,'experiment.code.generate')
        continued=export_continuation(source.store,next((source.store.run_dir/'experiments').glob('implementation-*')))
        validate_continuation(continued)
        assert len(continued['continuation']['review_history'])==1
        assert source.store.verify()['verdict']=='passed'
    for mutation in ['missing_history','changed_diagnostics','missing_call']:
        bad=deepcopy(continued)
        if mutation=='missing_history':bad['continuation']['review_history']=[]
        elif mutation=='changed_diagnostics':bad['continuation']['review_inputs']['case_failures'][0]['exit_code']=987
        else:bad['continuation']['review_history'][0]['review_calls'].pop()
        with pytest.raises(Exception,match='prior|diagnostics|omits'):
            validate_continuation(bad)
    path=tmp_path/'continued.json.gz';path.write_bytes(gzip.compress(f.canonical_json_bytes(continued),mtime=0))
    upstream=[];original_response=f.Transport.response
    def response(transport,text):
        upstream.append(json.loads(text.split('\n<output_correction>',1)[0])['operation'])
        return original_response(transport,text)
    monkeypatch.setattr(f.Transport,'response',response)
    with create_run(tmp_path/'continued',topic_path=topic,config=config,target='exploratory-experiment',experiment_input_path=path,
                    ports_builder=f.ports(choose_action=choose)) as task:
        f.advance_until(task,'experiment.result.review')
        assert not set(upstream)&{'experiment.measurement.plan','experiment.measurement.review'}
        assert task.store.verify()['verdict']=='passed'
