import json
from pathlib import Path

import pytest

from edara.agent.codex_container import ContainerCodex, DockerCodingExecutor
from edara.agent.codex_container_worker import command
from edara.agent.runtime_config import template, validate_config
from edara.agent.store_v2 import StateStoreError
from isolated_experiment_fixture import Coding, Containers


def test_authentication_resume_retries_only_failed_operation(tmp_path):
    from edara.agent.codex_coding import CodingUnavailable
    bundle=dict(execution_card_sha256='b'*64,resource_preparation=dict(items=[]),
        execution_card=dict(measurements=[dict(metric='error')],procedures=[dict(step_id='measure')],
            expected_artifacts=[dict(artifact_id='raw',produced_by='measure')]))
    payload=Coding().turn(directory=tmp_path/'fake-provider',bundle=bundle,previous={})
    class Transport(Containers):
        def __call__(self,cmd,**kwargs):
            result=super().__call__(cmd,**kwargs)
            if cmd[4]=='wait':
                if self.started==1:
                    self.container['State']['ExitCode']=1
                    (self.outputs/'events.jsonl').write_text(json.dumps(dict(type='error',message='refresh token was already used')))
                else:
                    (self.outputs/'response.json').write_text(json.dumps(payload))
                    (self.outputs/'events.jsonl').write_text('{"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":3}}')
                (self.outputs/'stderr.log').write_text('')
            return result
    transport=Transport(network='bridge')
    runner=executor(tmp_path,transport)
    args=dict(directory=tmp_path/'turn',bundle=bundle)
    for _ in range(2):
        with pytest.raises(CodingUnavailable,match='authentication|subscription login'):
            ContainerCodex(runner).turn(**args)
    assert transport.started==1
    old=(tmp_path/'turn/operation/operation.json').read_bytes()
    (runner.subscription_directory/'auth.json').write_text('{"tokens":"updated-synthetic-secret"}')
    assert ContainerCodex(runner).turn(**args)==payload
    assert ContainerCodex(runner).turn(**args)==payload and transport.started==2
    assert (tmp_path/'turn/operation/operation.json').read_bytes()==old
    history=json.loads((tmp_path/'turn/operation-history.json').read_bytes())
    assert [r['operation']['result']['exit_code'] for r in history['operations']]==[1,0]
    assert 'synthetic-secret' not in json.dumps(history)


def test_model_capacity_resume_retries_only_failed_operation(tmp_path):
    from edara.agent.codex_coding import CodingUnavailable

    bundle = {
        "execution_card_sha256": "b" * 64,
        "resource_preparation": {"items": []},
        "execution_card": {
            "measurements": [{"metric": "error"}],
            "procedures": [{"step_id": "measure"}],
            "expected_artifacts": [{"artifact_id": "raw", "produced_by": "measure"}],
        },
    }
    payload = Coding().turn(directory=tmp_path / "fake-provider", bundle=bundle, previous={})

    class Transport(Containers):
        def __call__(self, cmd, **kwargs):
            result = super().__call__(cmd, **kwargs)
            if cmd[4] == "wait":
                if self.started == 1:
                    self.container["State"]["ExitCode"] = 1
                    (self.outputs / "events.jsonl").write_text(
                        '{"type":"error","message":"Selected model is at capacity. Please try a different model."}'
                    )
                else:
                    (self.outputs / "response.json").write_text(json.dumps(payload))
                    (self.outputs / "events.jsonl").write_text(
                        '{"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":3}}'
                    )
                (self.outputs / "stderr.log").write_text("")
            return result

    transport = Transport(network="bridge")
    coder = ContainerCodex(executor(tmp_path, transport))
    args = dict(directory=tmp_path / "turn", bundle=bundle)
    with pytest.raises(CodingUnavailable, match="capacity"):
        coder.turn(**args)
    assert coder.turn(**args) == payload
    assert transport.started == 2
    history = json.loads((tmp_path / "turn/operation-history.json").read_bytes())
    assert [row["operation"]["result"]["exit_code"] for row in history["operations"]] == [1, 0]


def executor(tmp_path, transport):
    auth = tmp_path / 'subscription'
    auth.mkdir()
    (auth / 'auth.json').write_text('{"tokens":"synthetic-secret"}')
    return DockerCodingExecutor(subscription_directory=auth, executable=Path('docker'),
        context='desktop-linux', image='sha256:'+'a'*64, cpus=2,
        memory_bytes=1024**3, pids_limit=128, timeout_seconds=30, run_command=transport)


@pytest.mark.parametrize('proxy', [None, 'http://host.docker.internal:7897'])
def test_container_handoff_reuses_response_without_exporting_login(tmp_path, monkeypatch, proxy):
    bundle = dict(execution_card_sha256='b'*64, resource_preparation=dict(items=[]),
        execution_card=dict(measurements=[dict(metric='error')], procedures=[dict(step_id='measure')],
            expected_artifacts=[dict(artifact_id='raw',produced_by='measure')]))
    payload = Coding().turn(directory=tmp_path/'fake-provider',bundle=bundle,previous={})
    class Transport(Containers):
        def __call__(self, cmd, **kwargs):
            result = super().__call__(cmd, **kwargs)
            if cmd[4]=='wait':
                (self.outputs/'response.json').write_text(json.dumps(payload))
                (self.outputs/'events.jsonl').write_text('{"type":"thread.started","thread_id":"fixture"}\n')
                (self.outputs/'stderr.log').write_text('')
            return result
    transport = Transport(network='bridge')
    coder = ContainerCodex(executor(tmp_path, transport))
    coder.executor.https_proxy = proxy
    args = dict(directory=tmp_path/'turn',bundle=bundle)
    assert coder.turn(**args)==payload
    assert coder.turn(**args)==payload and transport.started==1
    record = json.loads((tmp_path/'turn/operation/operation.json').read_bytes())
    assert record['binding']['execution_profile']['network']=='bridge'
    assert record['binding']['execution_profile'].get('https_proxy') == proxy
    request = json.loads((tmp_path/'turn/request.json').read_bytes())
    schema = json.loads((tmp_path/'turn/entry/schema.json').read_bytes())
    assert 'execution_card.measurements[].metric' in schema['description']
    reference = schema['properties']['metric_checks']['items']['properties']['reference_column']
    assert 'rmse' in reference['description'] and 'zero reference column' in reference['description']
    from edara.agent.codex_container_worker import coding_environment
    monkeypatch.setenv('HTTPS_PROXY', 'http://unconfigured.example:9999')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'must-not-inherit')
    environment = coding_environment(request.get('https_proxy'))
    assert environment.get('HTTPS_PROXY') == proxy
    assert environment.get('HTTP_PROXY') == proxy
    assert 'DEEPSEEK_API_KEY' not in environment
    assert 'synthetic-secret' not in json.dumps(record)
    assert not any('auth' in item['path'] for item in record['result']['output_files'])
    from edara.agent.isolated_experiment import validate_collected_operation
    from edara.errors import ArtifactValidationError
    with pytest.raises(ArtifactValidationError,match='coding container cannot supply'):
        validate_collected_operation(record)
    with pytest.raises(StateStoreError, match='different inputs'):
        coder.turn(**{**args,'previous':{'changed':True}})
    coder.executor.https_proxy = 'http://changed.example:8080'
    with pytest.raises(StateStoreError, match='different inputs'):
        coder.turn(**args)


def test_coding_profile_rejects_shared_auth_mount_and_formal_execution(tmp_path):
    runner = executor(tmp_path, Containers())
    with pytest.raises(StateStoreError,match='separate'):
        runner._profile((tmp_path,))
    with pytest.raises(StateStoreError,match='formal'):
        runner.execute(kind='formal')
    (runner.subscription_directory/'config.toml').write_text('')
    with pytest.raises(StateStoreError,match='only explicitly'):
        runner._profile((tmp_path/'code',))


def test_v7_does_not_reinterpret_v6_or_change_model():
    old = template('exploratory-experiment',joint_review=True)
    new = template('exploratory-experiment',joint_review=True,coding_container=True)
    assert old['schema_version']=='edara.agent-runtime-config/v6'
    assert new['schema_version']=='edara.agent-runtime-config/v7'
    new['network']['mode']='offline'
    new['experiment']['resource_root']='resources'
    new['exploration']['coding']=dict(subscription_directory='subscription',image='sha256:'+'a'*64,max_rounds=5)
    assert validate_config(new)==new
    new['exploration']['coding']['https_proxy'] = 'http://host.docker.internal:7897'
    assert validate_config(new)==new
    for invalid in ('https://user:secret@example.org:443', 'file:///tmp/x', 'http://host:bad', ''):
        new['exploration']['coding']['https_proxy'] = invalid
        with pytest.raises(StateStoreError, match='proxy requires'):
            validate_config(new)
    new['exploration']['coding'].pop('https_proxy')
    new['schema_version']=old['schema_version']
    with pytest.raises(StateStoreError,match='coding turn configuration'):
        validate_config(new)
    args = command()
    assert args[args.index('--model')+1]=='gpt-5.6-luna'
    assert 'model_reasoning_effort="medium"' in args and 'service_tier="default"' in args
    assert '--ignore-user-config' in args and '--ignore-rules' in args
