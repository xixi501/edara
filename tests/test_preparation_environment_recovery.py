"""A new installer may recover one recorded timeout without resetting authority."""
import json
from pathlib import Path

import pytest


@pytest.mark.parametrize('succeed',[False,True])
def test_native_environment_timeout_recovery_is_once_and_replays(tmp_path,succeed):
    import resource_discovery_fixture as fixture
    from edara.agent import runtime
    from edara.agent.preparation_authority import specs
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.native_routing import native_routing_context
    from edara.agent.preparation_selection import candidates
    underlying,http,docker=fixture.complete_ports(tmp_path)
    modern=False;starts=[];wrapped=False
    def ports(*args):
        nonlocal wrapped
        registry,policy,models,network=underlying(*args)
        skill=registry.resolve('preparation.environment')
        if modern:skill._spec=next(s for s in specs(version='v2',environment_version='v3') if s['capability_id']=='preparation.environment')
        if not wrapped:
            wrapped=True;original=skill.executor.run_command
            def command(cmd,**kwargs):
                args=cmd[3:]
                if args[1]=='create':
                    mount=next(x for x in args if x.startswith('type=bind,source=') and ',target=/code,' in x)
                    code=Path(mount.split('source=',1)[1].split(',target=')[0])/'prepare.py'
                    installer='--target' in code.read_text()
                    docker.timeout=installer and (not starts or not succeed)
                    if installer:starts.append(code.read_bytes())
                return original(cmd,**kwargs)
            skill.executor.run_command=command
        return registry,policy,models,network
    topic=tmp_path/'topic.md';topic.write_text('Profile fixture data.',encoding='utf8')
    def environments(task):
        return [e for e in read_skill_executions(task.store.view()) if e['skill_invocation']['capability_id']=='preparation.environment']
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=fixture.configuration(),target='resource-preparation',ports_builder=ports) as task:
        for _ in range(30):
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if environments(task):break
        old=environments(task)
        assert len(old)==1 and old[0]['skill_result']['outputs']['passed'] is False
        assert candidates(native_routing_context(task.store.view()))==[]
        task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
        assert task.store.verify()['verdict']=='passed'
    before_http=list(http);modern=True
    with runtime.resume_run(tmp_path/'run',ports_builder=ports) as task:
        menu=candidates(native_routing_context(task.store.view()))
        assert len(menu)==1 and 'One v3 recovery' in menu[0]['description']
        for _ in range(6):
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            if len(environments(task))==2:break
        rows=environments(task)
        assert len(rows)==2 and rows[0]==old[0]
        assert rows[1]['skill_result']['outputs']['passed'] is succeed
        assert rows[0]['skill_invocation']['inputs']==rows[1]['skill_invocation']['inputs']
        assert [r['skill_spec']['skill_version'] for r in rows]==['v2','v3']
        assert len(starts)==2 and starts[0]!=starts[1]
        assert b"os.environ['TMPDIR']" not in starts[0] and b"'/outputs/.pip-staging'" in starts[1]
        view=task.store.view();operations=[]
        for r in rows:
            stage=view.get('research_artifacts',r['skill_result']['outputs']['record_sha256'])
            operations.append(json.loads(view.read_blob(view.reference('research_artifacts',stage['details']['operation_sha256']))))
        assert operations[0]['stop_reason']=='timed_out'
        assert operations[0]['binding_sha256']!=operations[1]['binding_sha256']
        for name in ('image','cpus','memory_bytes','pids_limit','timeout_seconds','input_files'):
            assert operations[0]['binding'][name]==operations[1]['binding'][name]
        assert http==before_http
        assert not any(r['capability_id']=='preparation.environment' for r in candidates(native_routing_context(view)))
        task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
        before=(list(http),list(docker.calls),task.store.head())
        assert task.store.verify()['verdict']=='passed'
        assert before==(http,docker.calls,task.store.head())
