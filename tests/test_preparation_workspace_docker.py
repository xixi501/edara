"""Opt-in actual Docker tests for immutable multi-file workspace versions."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest

from edara.agent import preparation_workspace as workspace
from edara.agent.container_execution import DockerExperimentExecutor,file_manifest
from edara.agent.preparation_acquisition import ENVIRONMENT_PROGRAM,wheel_lock

pytestmark=pytest.mark.skipif(not os.environ.get('EDARA_PREPARATION_DOCKER'),reason='Explicit actual Docker workspace test')


def executor(run_command=subprocess.run):
    return DockerExperimentExecutor(executable=Path(os.environ['EDARA_PREPARATION_DOCKER']),
        context=os.environ['EDARA_PREPARATION_CONTEXT'],image=os.environ['EDARA_PREPARATION_IMAGE'],
        cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=60,run_command=run_command)


def execute(executor,root,key):
    return executor.execute(operation_directory=root/'operation',operation_id=key,
        source_directory=root/'code',source_files=file_manifest(root/'code'),input_directory=root/'inputs',
        entrypoint='prepare.py',arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        kind='preparation',preparation_spec_sha256='a'*64)


def wheel(root,name,version,code,requires):
    filename=f'{name}-{version}-py3-none-any.whl';path=root/filename;info=f'{name}-{version}.dist-info/'
    with zipfile.ZipFile(path,'w') as archive:
        archive.writestr(name+'.py',code)
        archive.writestr(info+'METADATA',f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n'+
                         ''.join('Requires-Dist: '+r+'\n' for r in requires))
        archive.writestr(info+'WHEEL','Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        archive.writestr(info+'RECORD','')
    return dict(name=name,version=version,filename=filename,resource_id=name,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),size_bytes=path.stat().st_size)


def build_environment(executor,root,version,*,conflict=False):
    (root/'code').mkdir(parents=True);(root/'inputs/wheels').mkdir(parents=True)
    (root/'code/prepare.py').write_text(ENVIRONMENT_PROGRAM,encoding='utf8')
    (root/'inputs/manifest.json').write_text('{}',encoding='utf8')
    rows=[wheel(root/'inputs/wheels','fixture_base',version,f'VALUE = {21 if version=="1.0" else 40}',[]),
          wheel(root/'inputs/wheels','fixture_client',version,'from fixture_base import VALUE\ndef '+('answer' if version=='1.0' else 'new_answer')+'(): return 2*VALUE',
                ['fixture-base=='+('1.0' if conflict else version)])]
    (root/'inputs/requirements.lock').write_text(wheel_lock(rows),encoding='utf8')
    result=execute(executor,root,root.name)
    return result,rows


def build_program(root,environment,*,broken=False,version='1'):
    (root/'code').mkdir(parents=True);(root/'inputs').mkdir(parents=True)
    shutil.copytree(environment/'operation/outputs/environment',root/'inputs/environment')
    (root/'inputs/manifest.json').write_text('{}',encoding='utf8')
    program=dict(schema_version=workspace.PROGRAM,files={
        'prepare.py':"from local_helper import value\nfrom pathlib import Path\nimport json\n"+
            ("raise RuntimeError('deliberate revision case')\n" if broken else
             "Path('/outputs/result.json').write_text(json.dumps({'value':value()}))\n"),
        'local_helper.py':'from fixture_client import '+('answer' if version=='1' else 'new_answer')+' as result\ndef value(): return result()\n',
        'config.json':'{"meaning":"independent known-answer case"}'})
    for path,raw in workspace.program_sources(program,{'details':{'files':[{'path':'environment'}]}}).items():
        (root/'code'/path).write_bytes(raw)


def test_actual_multifile_conflicting_versions_and_failed_revision(tmp_path):
    run=executor();first=tmp_path/'env1';second=tmp_path/'env2'
    a,aw=build_environment(run,first,'1.0');b,bw=build_environment(run,second,'2.0')
    assert a['result']['exit_code']==b['result']['exit_code']==0
    before=file_manifest(first/'operation/outputs')
    assert workspace.environment_identity(dict(image=run.image,wheels=aw))!=workspace.environment_identity(dict(image=run.image,wheels=bw))
    wrong,_=build_environment(run,tmp_path/'conflict','2.0',conflict=True)
    assert wrong['result']['exit_code']!=0
    assert (tmp_path/'conflict/operation/stderr.log').read_bytes()
    incompatible=tmp_path/'old-code-new-environment';build_program(incompatible,second,version='1')
    mismatch=execute(run,incompatible,'old-code-new-environment')
    assert mismatch['result']['exit_code']!=0
    assert b'ImportError' in (incompatible/'operation/stderr.log').read_bytes()
    failed=tmp_path/'revision0';build_program(failed,first,broken=True)
    failure=execute(run,failed,'revision0')
    assert failure['result']['exit_code']!=0
    assert b'deliberate revision case' in (failed/'operation/stderr.log').read_bytes()
    for version,environment,answer in [('1',first,42),('2',second,80)]:
        root=tmp_path/('program'+version);build_program(root,environment,version=version)
        result=execute(run,root,'program'+version)
        assert result['result']['exit_code']==0
        assert json.loads((root/'operation/outputs/result.json').read_bytes())=={'value':answer}
        assert execute(run,root,'program'+version)==result
        from edara.agent.store_v2 import StateStoreError
        for path in (root/'code/prepare.py',root/'inputs/environment/fixture_base.py',
                     root/'operation/stdout.log',root/'operation/outputs/result.json'):
            original=path.read_bytes();path.write_bytes(original+b'\nchanged')
            try:
                with pytest.raises(StateStoreError):execute(run,root,'program'+version)
            finally:path.write_bytes(original)
        assert execute(run,root,'program'+version)==result
    assert file_manifest(first/'operation/outputs')==before
    assert execute(run,failed,'revision0')==failure


@pytest.mark.parametrize('crash_after',['create','start'])
def test_actual_docker_resume_keeps_original_container(tmp_path,crash_after):
    root=tmp_path/'resume';(root/'code').mkdir(parents=True);(root/'inputs').mkdir()
    (root/'inputs/manifest.json').write_text('{}')
    (root/'code/prepare.py').write_text("from pathlib import Path\nPath('/outputs/result.json').write_text('42')\n")
    calls=[];crashed=False
    def command(args,**kwargs):
        nonlocal crashed
        result=subprocess.run(args,**kwargs);calls.append(args)
        if args[3:5]==['container',crash_after] and result.returncode==0 and not crashed:
            crashed=True
            raise RuntimeError('simulated caller interruption after actual Docker operation')
        return result
    run=executor(command)
    with pytest.raises(RuntimeError,match='simulated caller'):execute(run,root,'restore-'+crash_after)
    result=execute(run,root,'restore-'+crash_after)
    assert result['result']['exit_code']==0
    assert (root/'operation/outputs/result.json').read_text()=='42'
    assert sum(args[3:5]==['container','create'] for args in calls)==1
    assert sum(args[3:5]==['container','start'] for args in calls)==1
    assert execute(run,root,'restore-'+crash_after)==result


def test_actual_execution_contract_uses_manifest_data_and_local_configuration(tmp_path):
    from test_preparation_workspace_messages import interface_case
    from edara.agent import preparation as contract
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.preparation_execution import check_outputs,verify_operation_binding
    run=executor();frozen,data,author,reviewer=interface_case(dict(image=run.image,timeout_seconds=60))
    interface=author['execution_contract']
    assert reviewer['execution_contract']==interface
    root=tmp_path/'interface';(root/'code/config').mkdir(parents=True);(root/'inputs/data/samples').mkdir(parents=True)
    program=dict(schema_version=workspace.PROGRAM,files={
        'prepare.py':"import argparse,json\nfrom pathlib import Path\nfrom helper import total\n"
            "p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()\n"
            "assert Path.cwd()==Path('/outputs')\nmanifest=json.loads(Path(a.input).read_text())\n"
            "assert manifest['randomness']['mode']=='deterministic'\n"
            "data=json.loads((Path('/inputs/data')/manifest['inputs'][0]['path']).read_text())\n"
            "(Path(a.output).parent/'stats.json').write_text(json.dumps({'total':total(data['values'])}))\n",
        'helper.py':"import json\nfrom pathlib import Path\ndef total(values):\n"
            "    config=json.loads((Path(__file__).parent/'config/settings.json').read_text())\n"
            "    return sum(values)*config['factor']\n",
        'config/settings.json':'{"factor":3}'})
    sources=workspace.program_sources(program,{'details':{'files':[]}})
    for name,raw in sources.items():(root/'code'/name).write_bytes(raw)
    (root/'inputs/manifest.json').write_bytes(canonical_json_bytes(interface['input_manifest']['contents']))
    (root/'inputs/data/samples/data.json').write_bytes(data)
    result=run.execute(operation_directory=root/'operation',operation_id='explicit-interface',source_directory=root/'code',
        source_files=file_manifest(root/'code'),input_directory=root/'inputs',entrypoint='prepare.py',
        arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],kind='preparation',
        preparation_spec_sha256=contract.artifact_sha256(frozen))
    assert result['result']['exit_code']==0
    assert interface['command']==['python','-I','/code/'+result['binding']['entrypoint'],*result['binding']['arguments']]
    verify_operation_binding(result,spec=frozen,operation_id='explicit-interface',sources=sources,inputs=file_manifest(root/'inputs'))
    assert check_outputs(frozen,root/'operation/outputs',result)['passed']
    assert [row['path'] for row in result['result']['output_files']]==['stats.json']
    assert json.loads((root/'operation/outputs/stats.json').read_bytes())=={'total':36}
