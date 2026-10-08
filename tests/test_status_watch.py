from test_resource_interaction import task
from edara.agent.status_watch import StatusReader,render,_budget
from edara.agent import operator_commands as commands,resources
import json


def test_unchanged_snapshot_does_not_rebuild_history(task,tmp_path):
    process={'status':'observed_absent','observed_at':'2026-01-01T00:00:00Z','pids':[]}
    reader=StatusReader(task.store.run_dir,process_probe=lambda _:dict(process))
    first,changed=reader.read();assert changed and reader.rebuilds==1
    assert first['control']['reason_code']=='user_paused'
    assert reader.read()[1] is False and reader.rebuilds==1
    process.update(status='observed_running',pids=[123])
    assert reader.read()[1] and reader.rebuilds==2
    assert 'observed_running' in render(reader.value)
    value=dict(resource_id='unknown-data',kind='data',description='Unavailable',locator='D:/missing',identity='x',available='unavailable')
    c=commands.command(task.store.view(),'resource.import',dict(schema_version=resources.PROFILE,resources=[value]))
    commands.submit(task.store.run_dir,c)
    assert reader.read()[0]['queued_operator_commands']==1
    assert reader.read()[1] is False


def test_budget_separates_unknown_and_reserved(tmp_path):
    path=tmp_path/'research.json';path.write_text(json.dumps(dict(
        attempts=[dict(status='completed',charged_cost_microusd=7),dict(status='billing_uncertain',charged_cost_microusd=3),
                  dict(status='reserved',charged_cost_microusd=2)],
        totals={'charged_cost_microusd':12},policy={'max_cost_microusd':20})))
    value=_budget(path)
    assert (value['settled_microusd'],value['uncertain_microusd'],value['reserved_microusd'],value['remaining_microusd'])==(7,3,2,8)


def test_process_identity_includes_native_resource_wakeup_but_not_readers(tmp_path):
    from edara.agent.status_watch import native_run_command
    prefix=['python.exe','-m','edara.agent.cli','research']
    assert native_run_command(prefix+['resume','--run-dir',str(tmp_path)],tmp_path)
    assert native_run_command(prefix+['requests','respond','--run-dir',str(tmp_path)],tmp_path)
    assert native_run_command(prefix+['resources','probe','--run-dir',str(tmp_path)],tmp_path)
    assert not native_run_command(prefix+['resources','show','--run-dir',str(tmp_path)],tmp_path)
    assert not native_run_command(prefix+['status','--watch','--run-dir',str(tmp_path)],tmp_path)
    assert not native_run_command(prefix+['resume','--run-dir',str(tmp_path/'different')],tmp_path)
