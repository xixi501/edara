"""Opt-in integration smoke; never substitutes host execution for Docker."""
import os
from pathlib import Path
import pytest
from edara.agent.container_execution import DockerExperimentExecutor,file_manifest
from edara.agent.preparation_execution import check_outputs
from test_preparation_execution import spec

@pytest.mark.skipif(not os.environ.get('EDARA_PREPARATION_DOCKER'),reason='Explicit Docker smoke only')
def test_real_preparation_container(tmp_path):
    source,inputs,operation=[tmp_path/p for p in ('source','inputs','operation')]
    source.mkdir();inputs.mkdir()
    (inputs/'manifest.json').write_text('{"values":[1,2,3]}',encoding='utf8')
    (source/'prepare.py').write_text('''import argparse,json,pathlib
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
v=json.loads(pathlib.Path(a.input).read_text())['values']
pathlib.Path(a.output).with_name('values.json').write_text(json.dumps(v))
''',encoding='utf8')
    executor=DockerExperimentExecutor(executable=Path(os.environ['EDARA_PREPARATION_DOCKER']),
        context=os.environ['EDARA_PREPARATION_CONTEXT'],image=os.environ['EDARA_PREPARATION_IMAGE'],
        cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=30)
    record=executor.execute(operation_directory=operation,operation_id='preparation-offline-smoke',
        source_directory=source,source_files=file_manifest(source),input_directory=inputs,
        entrypoint='prepare.py',arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        kind='preparation',preparation_spec_sha256='a'*64)
    assert check_outputs(spec(),operation/'outputs',record)['passed']

@pytest.mark.skipif(not os.environ.get('EDARA_PREPARATION_DOCKER'),reason='Explicit Docker smoke only')
def test_real_offline_locked_wheel_environment(tmp_path):
    import hashlib, json, zipfile, shutil
    from edara.agent.preparation_acquisition import ENVIRONMENT_PROGRAM, wheel_lock
    source, inputs, operation = [tmp_path/p for p in ('build-source','build-inputs','build-operation')]
    source.mkdir(); (inputs/'wheels').mkdir(parents=True)
    (source/'prepare.py').write_text(ENVIRONMENT_PROGRAM,encoding='utf8')
    (inputs/'manifest.json').write_text('{}',encoding='utf8')
    wheels=[]
    for name, code, requires in (
        ('fixture_base','VALUE = 21',[]),
        ('fixture_client','from fixture_base import VALUE\ndef answer(): return VALUE * 2',['fixture-base==1.0'])):
        filename=name+'-1.0-py3-none-any.whl'; path=inputs/'wheels'/filename
        info=name+'-1.0.dist-info/'
        with zipfile.ZipFile(path,'w') as archive:
            archive.writestr(name+'.py',code)
            archive.writestr(info+'METADATA','Metadata-Version: 2.1\nName: '+name+'\nVersion: 1.0\n'+
                ''.join('Requires-Dist: '+r+'\n' for r in requires))
            archive.writestr(info+'WHEEL','Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
            archive.writestr(info+'RECORD','')
        wheels.append(dict(name=name,version='1.0',filename=filename,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    (inputs/'requirements.lock').write_text(wheel_lock(wheels),encoding='utf8')
    executor=DockerExperimentExecutor(executable=Path(os.environ['EDARA_PREPARATION_DOCKER']),
        context=os.environ['EDARA_PREPARATION_CONTEXT'],image=os.environ['EDARA_PREPARATION_IMAGE'],
        cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=60)
    def execute(key,source,inputs,operation):
        return executor.execute(operation_directory=operation,operation_id=key,source_directory=source,
            source_files=file_manifest(source),input_directory=inputs,entrypoint='prepare.py',
            arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
            kind='preparation',preparation_spec_sha256='a'*64)
    record=execute('locked-wheel-build',source,inputs,operation)
    assert record['result']['exit_code']==0, record['result']
    packages=json.loads((operation/'outputs/result.json').read_text())['packages']
    assert {p['name'].replace('_','-') for p in packages}=={'fixture-base','fixture-client'}
    runsource=tmp_path/'run-source';runinputs=tmp_path/'run-inputs';runop=tmp_path/'run-op'
    runsource.mkdir();runinputs.mkdir()
    shutil.copytree(operation/'outputs/environment',runinputs/'environment')
    (runinputs/'manifest.json').write_text('{}',encoding='utf8')
    (runsource/'prepare.py').write_text("import sys,pathlib\nsys.path.insert(0,'/inputs/environment')\n"
        "from fixture_client import answer\npathlib.Path('/outputs/result.json').write_text(str(answer()))",encoding='utf8')
    result=execute('locked-wheel-use',runsource,runinputs,runop)
    assert result['result']['exit_code']==0,result['result']
    assert (runop/'outputs/result.json').read_text()=='42'
