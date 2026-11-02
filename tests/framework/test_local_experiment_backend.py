"""Same R2 authority and recovery contracts across local and Docker backends."""
import copy
import hashlib
import json
import os
from pathlib import Path

import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.experiments.backend import backend_for, validate_experiment_config
from edara.framework.experiments.local_backend import NsJailBackend
from tests.framework.test_experiment_effects import db, job


@pytest.fixture
def fixture_backend(db, tmp_path, monkeypatch):
    root=tmp_path/'base';root.mkdir();(root/'python').write_bytes(b'fixture executable')
    manifest={'protocol':'nsjail-rootfs/v1','interpreter':'python','python_home':'/lib',
              'files':{'python':{'sha256':hashlib.sha256(b'fixture executable').hexdigest(),'executable':True}}}
    path=tmp_path/'manifest.json';path.write_text(canonical(manifest))
    config={'endpoint':'nsjail:///explicit/nsjail','nsjail_sha256':'1'*64,'rootfs_path':str(root),
            'rootfs_manifest_path':str(path),'image_id':'sha256:'+digest(manifest),
            'environment_id':'fixture-env','cost_per_hour_microusd':3600}
    backend=NsJailBackend(db.conn,tmp_path/'effects',config);backend.initialize()
    monkeypatch.setattr(backend,'probe',lambda: {'ready':True})
    monkeypatch.setattr(os,'chown',lambda *args: None)
    starts=[]
    def run(identity,job_id,program,*args,**kwargs):
        starts.append(identity)
        return {'effect_id':identity,'status':'succeeded','exit_code':0,'output':{'answer':6},
                'resource_usage':{'elapsed_seconds':1}}
    monkeypatch.setattr(backend,'_execute',run)
    return backend,config,starts


def program(config, *, task_kind='smoke', node='one', files=None):
    return {'commitment_id':'frozen-check','node_id':node,'task_kind':task_kind,
        'environment_id':config['environment_id'],'image_id':config['image_id'],
        'entrypoint':'main.py','files':files or {'main.py':'print("synthetic")'},'input_data':{},
        'limits':config.get('limits',{})}


def test_saved_local_result_reuses_one_attempt_cost_and_receipt(db,fixture_backend):
    backend,config,starts=fixture_backend
    with execution_scope(db,kind='experiment',budget_microusd=1000):
        identity=job(db)
        backend.fault=lambda b,i: (_ for _ in ()).throw(RuntimeError('crash')) if b=='after_output_saved' else None
        with pytest.raises(RuntimeError):backend.run(identity,program(config))
        backend.fault=lambda *a: None
        result=backend.run(identity,program(config))
        assert backend.run(identity,program(config))==result
        assert len(starts)==1 and result['output']=={'answer':6}
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n']==1
        assert RuntimeService(db.conn).budget()['settled_cost_microusd']==1
        assert backend.effects.receipt(result['effect_id'])['result']==result


def test_unconfirmed_local_launch_is_not_resent(db,fixture_backend):
    backend,config,starts=fixture_backend
    with execution_scope(db,kind='experiment',budget_microusd=1000):
        identity=job(db)
        backend.fault=lambda b,i: (_ for _ in ()).throw(RuntimeError('crash')) if b=='after_start_claim' else None
        with pytest.raises(RuntimeError):backend.run(identity,program(config))
        backend.fault=lambda *a: None
        with pytest.raises(FrameworkError,match='never launch'):backend.run(identity,program(config))
        assert not starts
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n']==1
        assert RuntimeService(db.conn).budget()['outstanding_hold_microusd']==120


@pytest.mark.parametrize('scope,task',[('research_plan','smoke'),('preparation','experiment'),('preparation','analysis')])
def test_local_backend_uses_same_scientific_scope_guards(db,fixture_backend,scope,task):
    backend,config,starts=fixture_backend
    with execution_scope(db,kind='experiment',budget_microusd=1000,config={'authorization_scope':scope}):
        with pytest.raises(FrameworkError):backend.run(job(db),program(config,task_kind=task))
        assert not starts
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n']==0


def test_local_precondition_is_rechecked_before_launch(db,fixture_backend):
    backend,config,starts=fixture_backend
    def check():raise FrameworkError('stale_snapshot','Plan changed')
    with execution_scope(db,kind='experiment',budget_microusd=1000):
        with pytest.raises(FrameworkError,match='Plan changed'):backend.run(job(db),program(config),precondition=check)
        assert not starts


def test_local_manifest_and_resource_changes_are_not_accepted(db,fixture_backend):
    backend,config,starts=fixture_backend
    with execution_scope(db,kind='experiment',budget_microusd=1000):
        (Path(config['rootfs_path'])/'python').write_text('changed')
        with pytest.raises(FrameworkError,match='frozen sandbox file changed'):backend.run(job(db),program(config))
        assert not starts


@pytest.mark.parametrize('change',[{'gpu_devices':['0']},{'endpoint':'nsjail://relative'}, {'rootfs_path':'/'}, {'nsjail_sha256':'unknown'}])
def test_local_configuration_never_silently_grants_extra_capabilities(fixture_backend,change):
    _,config,_=fixture_backend
    with pytest.raises(ValueError):validate_experiment_config(config|change)


def test_same_backend_factory_serves_preparation_and_execution(db,fixture_backend,tmp_path):
    _,config,_=fixture_backend
    assert isinstance(backend_for(db.conn,tmp_path,validate_experiment_config(config)),NsJailBackend)


@pytest.fixture
def actual_local(db,tmp_path):
    path=os.environ.get('EDARA_TEST_NSJAIL_CONFIG')
    if not path:pytest.skip('Explicit isolated NsJail test runtime not configured')
    config=json.loads(Path(path).read_text())
    backend=NsJailBackend(db.conn,tmp_path/'actual-local',config);backend.initialize()
    return backend,config


def test_actual_python_isolation_and_r2_replay(db,actual_local):
    backend,config=actual_local
    script="""import json,os,socket,sys,concurrent.futures
def denied(f):
 try:f()
 except OSError:return True
 return False
checks={'nonroot':os.getuid()!=0,'network_denied':denied(socket.socket),
 'fork_denied':denied(os.fork),'input_readonly':denied(lambda:open('/input/data.json','w')),
 'extra_output_denied':denied(lambda:open('/output/other','w')),
 'outside_absent':not os.path.exists('/workspace'),'privilege_denied':denied(lambda:os.setuid(0))}
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:checks['threads_work']=list(ex.map(abs,[-1,2]))==[1,2]
json.dump(checks,open(sys.argv[2],'w'))
"""
    with execution_scope(db,kind='experiment',budget_microusd=0):
        identity=job(db);request=program(config,files={'main.py':script})
        result=backend.run(identity,request)
        assert result['status']=='succeeded',result
        assert all(result['output'].values())
        assert backend.run(identity,request)==result
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n']==1


@pytest.mark.parametrize('case',['timeout','output'])
def test_actual_process_limits_terminate_and_settle(db,actual_local,case):
    backend,config=actual_local
    script='while True:pass' if case=='timeout' else 'import sys\nf=open(sys.argv[2],"w")\nwhile True:f.write("x"*65536)\n'
    request=program(config,files={'main.py':script})
    request['limits']={**config['limits'],'timeout_seconds':1}
    with execution_scope(db,kind='experiment',budget_microusd=0):
        result=backend.run(job(db),request)
        assert result['status']=='failed',result
        assert result['resource_usage']['elapsed_seconds']<6
        assert backend.effects.receipt(result['effect_id'])['billing_status']=='settled'


def test_actual_environment_verification_uses_original_effects(db,actual_local):
    from edara.framework.experiments.environment import EnvironmentService
    backend,config=actual_local
    prep={'schema_version':'experiment-preparation/v1','public_sources':True,'max_download_bytes':2**29,'max_storage_bytes':2**29,'max_item_bytes':2**28}
    with execution_scope(db,kind='experiment',budget_microusd=0,config={'authorization_scope':'preparation','experiment':config,'preparation':prep}):
        identity=job(db)
        interpreter=backend.probe_python(identity,config['image_id'])
        assert interpreter['status']=='succeeded',interpreter
        assert interpreter['output']['target_tags']
        assert interpreter['output']['actual_image_id']==config['image_id']
        result=EnvironmentService(db.conn,backend.root).prepare_recipe(identity,{'image_reference':config['image_id'],'imports':['json'],'limits':config['limits']},backend=backend)
        assert result['installation_verified']
        for effect in result['verification_effect_ids']:assert backend.effects.receipt(effect)['result']['status']=='succeeded'
        bad={'base_image_id':config['image_id'],'input_binding':'changed','imports':['does_not_exist'],'limits':config['limits']}
        assert not backend.build_environment(identity,bad,{})['installation_verified']
        probe=backend.probe_resources(identity)
        assert probe['status']=='succeeded',probe
        assert probe['capabilities']['gpu_count']==0
        assert probe['capabilities']['nonroot']
        assert probe['capabilities']['memory_bytes']==config['limits']['memory_bytes']


def test_actual_pause_cancels_process_and_keeps_terminal_receipt(db,actual_local):
    backend,config=actual_local
    with execution_scope(db,kind='experiment',budget_microusd=0) as execution:
        def pause(boundary,identity):
            if boundary=='after_process_started':
                runtime=RuntimeService(db.conn)
                current=runtime.get_execution(execution['execution_id'])
                runtime.control(execution['execution_id'],'pause',expected_control_revision=current['control_revision'],
                    idempotency_key='pause-owned-local-test',reason='Verify bounded local cancellation')
        backend.fault=pause
        result=backend.run(job(db),program(config,files={'main.py':'while True:pass'}))
        assert result['status']=='cancelled',result
        assert result['diagnostic']=='control_pause'
        assert backend.effects.receipt(result['effect_id'])['billing_status']=='settled'
