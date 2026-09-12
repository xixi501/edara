from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from edara.agent.container_execution import DockerExperimentExecutor
from edara.agent.codex_coding import CodeOnlyCodex, DISABLED_FEATURES
from edara.agent.contracts import canonical_json_bytes
from edara.agent.experiment_cycle import EXPERIMENT_CODECS
from edara.agent.isolated_experiment import IsolatedCodingAdapter, IsolatedExperimentRunner, collect_formal_result
from edara.agent.research_workspace_v2 import RESEARCH_CODECS, ResearchWorkspaceV2
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateUpdate, StateStoreError


from isolated_experiment_fixture import Coding, Containers


def fixture_transition(view, batch):
    # This test exercises CAS, collection and recovery. Native research
    # execution authorization is covered by the complete Agent integration.
    for update in batch.updates:
        if update.value.kind == 'experiment_file':
            assert len(view.read_blob(update.value)) == update.value.size_bytes
        else:
            view.read_object(update.value)


def setup(tmp_path, state, workspace, *, reported=0.5, installed=False):
    containers,coder = Containers(reported=reported),Coding()
    executor = DockerExperimentExecutor(executable=Path('docker'),context='desktop-linux',image='sha256:'+'a'*64,
        cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=20,run_command=containers)
    card = dict(measurements=[dict(metric='error')],procedures=[dict(step_id='measure')],
                expected_artifacts=[dict(artifact_id='raw',produced_by='measure'),dict(artifact_id='aggregate',produced_by='measure')])
    bundle = dict(execution_card=card,resource_preparation=dict(items=[]),execution_card_sha256='b'*64,
                  experiment_plan_sha256='c'*64,method_sha256='d'*64,resource_preparation_sha256='e'*64)
    environment = {'fixture':True}
    if installed:
        from edara.agent.experiment_resources import environment_binding, ENVIRONMENT_RESOURCE_SCHEMA
        environment = dict(schema_version='edara.execution-resource-summary/v1',probe_sha256='f'*64,
                           experiment_container={'numpy':'2.1.3'})
        body = dict(schema_version=ENVIRONMENT_RESOURCE_SCHEMA,execution_card_sha256='b'*64,
                    source_state_ref=state,resource_root=str(tmp_path/'resources'),status='ready_for_coding',
                    items=[],environment=environment_binding(environment,executor.image))
        identifier = 'resource-preparation-'+hashlib.sha256(json.dumps(body,ensure_ascii=True,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        bundle['resource_preparation'] = dict(body,preparation_id=identifier)
    adapter = IsolatedCodingAdapter(coder=coder,executor=executor,environment=environment,max_rounds=3,workspace=workspace)
    implementation = adapter.implement(work_directory=tmp_path/'implementation',bundle=bundle,
                                       python_executable=None,source_state_ref=state)
    return containers,coder,implementation,IsolatedExperimentRunner(executor),card


@pytest.mark.parametrize('reported,expected', [(0.5,'complete'),(0.9,'incomplete')])
def test_trials_formal_bytes_and_independent_recalculation(tmp_path, reported, expected):
    codecs = (*RESEARCH_CODECS,*EXPERIMENT_CODECS)
    validators = {'fixture':fixture_transition}
    with AgentStateStoreV2.create(tmp_path/'run',codecs=codecs,validators=validators,source_manifest={'fixture':'isolated-experiment'}) as store:
        state = store.head().as_dict()
        workspace = ResearchWorkspaceV2(store,input_refs=[])
        containers,coder,implementation,runner,card = setup(tmp_path,state,workspace,reported=reported)
        assert coder.previous[1]['trial']['stdout']=='actual fake-container stdout\n'
        trial = tmp_path/'implementation/trials/1/outputs/raw.csv'
        assert trial.is_file()
        assert {r['path'] for r in implementation['files']}=={'experiment.py'}
        attempt,stdout,stderr = runner.run(implementation=implementation,review_sha256='f'*64,source_state_ref=state)
        result,refs = collect_formal_result(workspace,implementation=implementation,attempt=attempt,source_state_ref=state,card=card)
        assert result['status']==expected
        assert result['metric_checks'][0]['recomputed']==0.5
        assert result['execution_validity']==('valid' if expected=='complete' else 'invalid')
        assert containers.started==2 and trial.is_file()
        assert runner.run(implementation=implementation,review_sha256='f'*64,source_state_ref=state)[0]==attempt
        assert containers.started==2
        all_refs = [store.object_ref(s) for s in refs]
        all_refs += [store.put_object('research_artifact',v) for v in (implementation,attempt,result)]
        all_refs += [ObjectRef.parse(workspace.write_bytes(v,suffix='experiment')) for v in (stdout,stderr)]
        unique = {r.sha256:r for r in all_refs}
        store.commit(store.head(),CommitBatch(tuple(StateUpdate('research_artifacts',s,r) for s,r in unique.items())))
        store.verify()
        raw_ref = next(r['object_ref'] for r in result['raw_artifacts'] if r['path']=='raw.csv')
    with AgentStateStoreV2.open(tmp_path/'run',codecs=codecs,validators=validators) as restored:
        assert restored.read_blob(ObjectRef.parse(raw_ref))==b'prediction,target\n2,1\n3,3\n'
        assert restored.read_blob(restored.object_ref(hashlib.sha256(b'').hexdigest()))==b''


def test_code_only_refuses_failed_real_tool_attestation(tmp_path):
    exe = tmp_path/'codex.exe'
    exe.write_bytes(b'fixture')
    home = tmp_path/'coding-home'
    home.mkdir()
    proof = dict(executable_sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),disabled_features=list(DISABLED_FEATURES),
                 execution_tools_absent=False,forced_execution_rejected=True)
    with pytest.raises(StateStoreError,match='tool boundary'):
        CodeOnlyCodex(executable=exe,home=home,tool_attestation=proof,timeout_seconds=10)


def test_cli_usage_preserves_missing_and_actual_counters(tmp_path):
    from edara.agent.codex_coding import coding_usage
    assert coding_usage(tmp_path)==dict(session_id=None,usage=None)
    events = [dict(type='thread.started',thread_id='actual-cli-thread'),
              dict(type='turn.completed',usage=dict(input_tokens=11,output_tokens=3)),
              dict(type='turn.completed',usage=dict(input_tokens=7,output_tokens=2))]
    (tmp_path/'events.jsonl').write_text('\n'.join(json.dumps(e) for e in events)+'\n{"partial":',encoding='utf-8')
    assert coding_usage(tmp_path)==dict(session_id='actual-cli-thread',usage=dict(input_tokens=18,output_tokens=5))


@pytest.mark.parametrize('invalid_rounds', [1, 3])
def test_coding_output_feedback_preserves_response_and_repairs_only_candidate(tmp_path, monkeypatch, invalid_rounds):
    from edara.agent.codex_coding import InvalidCodingHandoff
    original = Coding.turn
    def turn(self, **kwargs):
        result = original(self, **kwargs)
        if len(self.previous) <= invalid_rounds:
            result['metrics_path'] = '/outputs/metrics.json'
            text = json.dumps(result)
            (kwargs['directory']/'response.json').write_text(text,encoding='utf-8')
            raise InvalidCodingHandoff('metrics_path must be relative to outputs',text)
        assert kwargs['previous']['validation_feedback']['reason']=='metrics_path must be relative to outputs'
        assert json.loads(kwargs['previous']['invalid_handoff'])['metrics_path'].startswith('/')
        return result
    monkeypatch.setattr(Coding, 'turn', turn)
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'coding-feedback'}) as store:
        workspace = ResearchWorkspaceV2(store,input_refs=[])
        if invalid_rounds == 3:
            with pytest.raises(StateStoreError,match='same invalid handoff three times'):
                setup(tmp_path,store.head().as_dict(),workspace)
        else:
            _,_,implementation,_,_ = setup(tmp_path,store.head().as_dict(),workspace)
            assert implementation['coding_rounds'][0]['feedback']['schema_version']=='edara.coding-output-feedback/v1'
            assert implementation['coding_rounds'][1]['source_files']
        response=tmp_path/'implementation/coding/1/response.json'
        assert json.loads(response.read_text())['metrics_path']=='/outputs/metrics.json'


@pytest.mark.parametrize('missing',['files','metric_checks','correspondence','output_bindings','installed_resource','paired_reference','wrong_step_ids'])
def test_incomplete_coding_handoff_is_repaired_before_execution(tmp_path,monkeypatch,missing):
    original = Coding.turn
    def turn(self, **kwargs):
        result = original(self,**kwargs)
        result['status'] = 'ready_for_review'
        result['dependency_requests'] = [dict(name='numpy',version='2.1.3',reason='Required by the code.')]
        if len(self.previous)==1:
            if missing=='installed_resource':
                result['status']='resource_required'
            elif missing=='paired_reference':
                result['metric_checks'][0].update(reduction='rmse',reference_column=None)
                result['metric_checks'].append(dict(result['metric_checks'][0],metric='other',
                    reduction='mean',reference_column='target'))
            elif missing=='wrong_step_ids':
                result['output_bindings'][0].update(artifact_ids=[],step_ids=['raw'])
            else:
                result[missing]=[]
        else:
            assert kwargs['previous']['validation_feedback']['reason']
            prior=json.loads(kwargs['previous']['invalid_handoff'])
            assert prior['dependency_requests']==result['dependency_requests']
            if missing=='paired_reference':
                reason=kwargs['previous']['validation_feedback']['reason']
                assert 'metric_checks[0]' in reason and 'rmse requires' in reason
                assert 'metric_checks[1]' in reason and 'Unpaired metrics cannot' in reason
                assert prior['metric_checks'][0]['reference_column'] is None
            if missing=='wrong_step_ids':
                reason=kwargs['previous']['validation_feedback']['reason']
                assert "output_bindings[0] path='raw.csv'" in reason
                assert "unknown step_ids=['raw']" in reason and 'allowed step_ids=' in reason
        (kwargs['directory']/'response.json').write_text(json.dumps(result),encoding='utf-8')
        return result
    monkeypatch.setattr(Coding,'turn',turn)
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'incomplete-handoff'}) as store:
        workspace=ResearchWorkspaceV2(store,input_refs=[])
        containers,coder,implementation,_,_=setup(tmp_path,store.head().as_dict(),workspace,installed=True)
        assert implementation['status']=='ready_for_review' and len(coder.previous)==2
        assert containers.started==0 and not (tmp_path/'implementation/snapshots/1').exists()
        assert (tmp_path/'implementation/coding/1/feedback.json').is_file()
        assert implementation['coding_rounds'][0]['feedback']


def test_unavailable_dependency_remains_a_real_resource_block(tmp_path,monkeypatch):
    original=Coding.turn
    def turn(self,**kwargs):
        result=original(self,**kwargs)
        result['dependency_requests']=[dict(name='numpy',version='9.0',reason='Unavailable version requested.')]
        result['status']='resource_required'
        return result
    monkeypatch.setattr(Coding,'turn',turn)
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'missing-dependency'}) as store:
        with pytest.raises(StateStoreError,match='design/resource update'):
            setup(tmp_path,store.head().as_dict(),ResearchWorkspaceV2(store,input_refs=[]),installed=True)
        assert not list((tmp_path/'implementation').rglob('feedback.json'))


def test_coding_transport_integrity_error_is_not_output_feedback(tmp_path,monkeypatch):
    def turn(self,**kwargs):
        raise StateStoreError('Frozen coding input changed.')
    monkeypatch.setattr(Coding,'turn',turn)
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'coding-integrity'}) as store:
        with pytest.raises(StateStoreError,match='Frozen coding input changed'):
            setup(tmp_path,store.head().as_dict(),ResearchWorkspaceV2(store,input_refs=[]))
        assert not list((tmp_path/'implementation').rglob('feedback.json'))


def test_v2_program_arguments_can_repeat_values(tmp_path):
    from edara.agent.experiment_cycle import validate_implementation, _content_id
    with AgentStateStoreV2.create(tmp_path/'run',codecs=(*RESEARCH_CODECS,*EXPERIMENT_CODECS),
            validators={'fixture':fixture_transition},source_manifest={'fixture':'repeated-arguments'}) as store:
        workspace = ResearchWorkspaceV2(store,input_refs=[])
        _,_,implementation,_,_ = setup(tmp_path,store.head().as_dict(),workspace)
        implementation['isolation']['arguments'] = ['--seed','1','--repetitions','1']
        implementation['command'] = ['python','-I','/code/experiment.py','--seed','1','--repetitions','1']
        body = {k:v for k,v in implementation.items() if k!='implementation_id'}
        implementation['implementation_id'] = _content_id('experiment-implementation',body)
        assert validate_implementation(implementation)['command']==implementation['command']


def test_isolated_result_cannot_bypass_native_execution(tmp_path):
    from types import SimpleNamespace
    from edara.agent.native_proposal_state import validate_native_proposal_transition
    from edara.agent.experiment_cycle import ISOLATED_RESULT_SCHEMA
    update = SimpleNamespace(collection='research_artifacts',value=SimpleNamespace(object_schema=ISOLATED_RESULT_SCHEMA))
    with pytest.raises(StateStoreError,match='require their native research execution'):
        validate_native_proposal_transition(None,SimpleNamespace(updates=[update]))


def test_feedback_requires_its_own_executed_followup():
    from edara.agent.experiment_feedback import require_executed_followup, FEEDBACK_SCHEMA
    decision = dict(schema_version=FEEDBACK_SCHEMA,action='repair')
    nodes = {'feedback':dict(state='verified',dependencies=[]),
             'unrelated':dict(state='verified',dependencies=[]),
             'run':dict(state='ready',dependencies=['feedback'])}
    def execution(node):
        return dict(skill_invocation=dict(plan_node_id=node,capability_id='experiment.run.local'),
                    skill_result=dict(status='completed',outputs=dict(succeeded=True)))
    with pytest.raises(StateStoreError,match='has not produced'):
        require_executed_followup(decision,'feedback',nodes,[execution('unrelated')])
    nodes['run']['state']='verified'
    require_executed_followup(decision,'feedback',nodes,[execution('run')])
    with pytest.raises(StateStoreError,match='remains open'):
        require_executed_followup(dict(decision,action='supplement_evidence'),'feedback',nodes,[execution('run')])
    require_executed_followup(dict(decision,action='stop'),'feedback',nodes,[])
