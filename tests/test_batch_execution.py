"""Two actual child processes, fake providers and independent native state."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from edara.agent import batch
from edara.agent.account_queue import SharedQueue, RequestGate, process_lock, lock_owned
from edara.agent.campaign_budget import create_usd_campaign
from edara.agent.cooperative_pause import PauseRequested
from edara.agent.store_v2 import StateStoreError
from budget_fixture import _policy
import runtime_fixture

ROOT = Path(__file__).resolve().parents[1]


def manifest(tmp_path, count=2):
    value = dict(schema_version=batch.SCHEMA, batch_id='fake-two-topics', source_root=str(ROOT),
                 python=sys.executable, batch_dir=str(tmp_path/'batch'), shared_root=str(tmp_path/'shared'),
                 accounts=[], entries=[])
    for index in range(count):
        prefix = tmp_path/('topic'+str(index))
        prefix.mkdir()
        topic = prefix/'topic.md'
        topic.write_text('# Independent synthetic correction '+str(index), encoding='utf-8')
        config = runtime_fixture.configuration()
        policy = _policy(max_calls=1000,max_tokens=10000000,max_cost=2000000)
        policy['pricing'] += [dict(policy['pricing'][0],base_url=setting['base_url'],model=setting['identity']['model_id'],response_model_aliases=[setting['identity']['model_id']]) for setting in config['roles'].values()]
        config['campaign'] = create_usd_campaign(prefix/'campaign',policy=policy,scope_limits_microusd={})
        config['billing_policy'] = policy
        config['hard_budget']['max_cost_microusd'] = policy['max_cost_microusd']
        path = prefix/'config.json'
        path.write_text(json.dumps(config), encoding='utf-8')
        for setting in config['roles'].values():
            row = dict(base_url=setting['base_url'],api_key_env=setting['api_key_env'],account_id='shared-fake')
            if row not in value['accounts']:
                value['accounts'].append(row)
        value['entries'].append(dict(id='topic'+str(index), topic=str(topic),config=str(path),
            run_dir=str(prefix/'run'),campaign_dir=str(prefix/'campaign'),budget_microusd=2000000))
    path = tmp_path/'batch.json'
    path.write_text(json.dumps(value),encoding='utf-8')
    return path,value


def wait_for(predicate, *, timeout=20):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=predicate()
        if value:return value
        time.sleep(.05)
    raise AssertionError('Timed out waiting for fake child process evidence.')


def child(code,*args):
    return subprocess.Popen([sys.executable,'-c',code,*map(str,args)],cwd=ROOT/'tests',
        env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)


def finish(process):
    out,err=process.communicate(timeout=30)
    assert process.returncode==0,(out,err)


SLOT_CHILD = """
import os,sys,time
from pathlib import Path
from edara.agent.account_queue import SharedQueue
root,run,resource,marker,release=sys.argv[1:]
with SharedQueue(Path(root)).acquire(run,resource):
    Path(marker).write_text(str(os.getpid()))
    while not Path(release).exists():time.sleep(.03)
"""


def test_manifest_isolation_and_campaign_cap(tmp_path):
    path,value=manifest(tmp_path)
    assert batch.validate_manifest(value)==value
    single=copy.deepcopy(value);single['entries']=single['entries'][:1]
    assert batch.validate_manifest(single)==single
    for change in ('shared-campaign','overlap-run','wrong-cap','shared-cache','too-many'):
        bad=copy.deepcopy(value)
        if change=='shared-campaign':
            bad['entries'][1]['campaign_dir']=bad['entries'][0]['campaign_dir']
        elif change=='overlap-run':
            bad['entries'][1]['run_dir']=bad['entries'][0]['run_dir']
        elif change=='wrong-cap':bad['entries'][0]['budget_microusd']+=1
        elif change=='shared-cache':bad['shared_root']=bad['entries'][0]['run_dir']
        else:bad['entries'].append(bad['entries'][0])
        with pytest.raises(StateStoreError):batch.validate_manifest(bad)
    assert not Path(value['batch_dir']).exists()


def test_batch_binding_source_and_input_immutability(tmp_path,monkeypatch):
    path,value=manifest(tmp_path,1)
    binding=batch._binding(path,create=True)
    batch.verify_sources(binding)
    batch._verify_inputs(binding)
    changed=copy.deepcopy(binding);changed['package_sources']=[]
    with pytest.raises(StateStoreError,match='source changed'):batch.verify_sources(changed)
    Path(value['entries'][0]['topic']).write_text('changed',encoding='utf-8')
    with pytest.raises(StateStoreError,match='configuration changed'):batch._verify_inputs(binding)


def test_queue_two_accounts_per_run_fairness_cooling_and_crash(tmp_path):
    queue=SharedQueue(tmp_path/'queue')
    # Real concurrent owners occupy both provider slots; a second request for
    # the same run cannot bypass its first request through another account.
    release=tmp_path/'release'
    markers=[tmp_path/('m'+str(i)) for i in range(4)]
    procs=[child(SLOT_CHILD,queue.root,'run-a','account:one',markers[0],release),
           child(SLOT_CHILD,queue.root,'run-b','account:two',markers[1],release)]
    wait_for(lambda:all(p.exists() for p in markers[:2]))
    procs.append(child(SLOT_CHILD,queue.root,'run-a','account:three',markers[2],release))
    procs.append(child(SLOT_CHILD,queue.root,'run-c','account:four',markers[3],release))
    wait_for(lambda:len([x for x in queue.snapshot()['tickets'] if x['phase']=='waiting'])==2)
    assert not any(p.exists() for p in markers[2:])
    release.touch()
    for process in procs:finish(process)
    assert all(p.exists() for p in markers)
    active=[x for x in queue.snapshot()['tickets'] if x['phase'] in {'waiting','active'}]
    assert active==[]
    # OS release on an abnormal exit reclaims occupancy, without a ledger path.
    crash=child("from pathlib import Path;import os,sys;from edara.agent.account_queue import SharedQueue;q=SharedQueue(Path(sys.argv[1]));c=q.acquire('dead','account:one');c.__enter__();os._exit(0)",queue.root)
    finish(crash)
    with queue.acquire('survivor','account:one'):pass
    assert any(r['phase']=='abandoned' for r in queue.snapshot()['tickets'])
    clock=[100.]
    def advance(seconds):clock[0]+=seconds
    timed=SharedQueue(tmp_path/'timed',clock=lambda:clock[0],sleep=advance)
    timed.cooldown('account:one','1')
    with timed.acquire('run','account:one'):assert clock[0]>=101
    assert clock[0]<101.2


def test_heavy_work_serial_and_queue_pause_does_not_bill(tmp_path):
    queue=SharedQueue(tmp_path/'queue')
    release=tmp_path/'release';first=tmp_path/'first';second=tmp_path/'second'
    a=child(SLOT_CHILD,queue.root,'run-a','heavy',first,release)
    wait_for(first.exists)
    b=child(SLOT_CHILD,queue.root,'run-b','heavy',second,release)
    wait_for(lambda:len(queue.snapshot()['tickets'])==2)
    assert not second.exists()
    release.touch();finish(a);finish(b)
    from edara.llm.client import LLMClient
    from edara.llm.budget import LLMBudgetLedger
    ledger=LLMBudgetLedger(_policy(),tmp_path/'receipt.json')
    LLMClient.configure_budget(ledger)
    client=LLMClient('https://provider.test/v1','fake',model='model-a',max_retries=0)
    def pause():raise PauseRequested('synthetic operator pause while queued')
    client.request_gate=RequestGate(queue,'run-a','one',check=pause)
    before=ledger.receipt()
    try:
        with pytest.raises(PauseRequested):client.chat([dict(role='user',content='x')])
        assert ledger.receipt()==before
        assert not ledger.receipt()['attempts']
    finally:LLMClient.clear_budget()


def test_account_identity_cannot_split_existing_queue(tmp_path):
    queue=SharedQueue(tmp_path/'queue')
    row=dict(base_url='https://provider.test/v1',api_key_env='FAKE_KEY',account_id='a')
    queue.register_accounts([row]);queue.register_accounts([row])
    with pytest.raises(StateStoreError,match='mapping differs'):
        queue.register_accounts([dict(row,account_id='b')])


def test_native_batch_two_process_pause_resume_and_separate_ledgers(tmp_path,monkeypatch):
    path,value=manifest(tmp_path)
    original=batch._spawn
    def fake_spawn(command,**kwargs):
        # Test-only ports live outside production registration. Everything else
        # goes through the real batch worker and research CLI create/resume.
        code="import sys;sys.path.insert(0,sys.argv.pop(1));import batch_fixture;batch_fixture.install();from edara.agent.batch import main;sys.exit(main())"
        command=[command[0],'-c',code,str(ROOT/'tests'),*command[3:]]
        return original(command,**kwargs)
    monkeypatch.setattr(batch,'_spawn',fake_spawn)
    started=batch.launch(path,mode='start')
    assert len(started['launched'])==2
    assert len({r['pid'] for r in started['launched']})==2
    root=Path(value['batch_dir'])
    wait_for(lambda:all((Path(r['run_dir'])/'fake-port-ready').exists() for r in value['entries']),timeout=90)
    assert batch.launch(path,mode='start')['launched']==[]
    requested=batch.pause(path,reason='fake dual process checkpoint')
    assert len(requested['requests'])==2
    def done():
        return all(Path(r['stdout']).with_name('result.json').exists() for r in started['launched'])
    wait_for(done,timeout=90)
    first=batch.status(path)
    assert all(not r['worker_owned'] and r['run']['status']=='paused' for r in first['entries']),first
    assert all(r['budget']['attempted_calls']==0 for r in first['entries'])
    heads=[r['state_ref'] for r in first['entries']]
    for r in value['entries']:
        run=Path(r['run_dir'])
        assert json.loads((run/'control/pause-request.json').read_bytes())['request_id']==json.loads((run/'control/pause-acknowledged.json').read_bytes())['request_id']
    resumed=batch.launch(path,mode='resume')
    assert len(resumed['launched'])==2
    wait_for(lambda:all((Path(r['run_dir'])/'fake-resume-ready').exists() for r in value['entries']),timeout=90)
    batch.pause(path,reason='fake resumed checkpoint')
    wait_for(lambda:all(Path(r['stdout']).with_name('result.json').exists() for r in resumed['launched']),timeout=90)
    final=batch.status(path)
    assert all(r['run']['status']=='paused' and not r['worker_owned'] for r in final['entries']),final
    assert all(r['state_ref']!=h for r,h in zip(final['entries'],heads))
    from edara.agent import runtime,stage_boundary
    run_ids=[]
    for row in value['entries']:
        with runtime.open_store(row['run_dir']) as store:
            run_ids.append(store.run_id)
            assert stage_boundary.status(store.view())['until']=='design_ready'
            assert not store.view().references('subject_calls')
            assert store.verify()['verdict']=='passed'
        receipt=json.loads((Path(row['campaign_dir'])/'research.json').read_bytes())
        assert receipt['attempts']==[]
    assert len(set(run_ids))==2
    assert len(list(root.glob('attempts/*/*/stdout.log')))==4


def test_two_native_fake_topics_reach_reviewed_stage_boundary(tmp_path,monkeypatch):
    from batch_fixture import ready_configuration
    path,value=manifest(tmp_path)
    for row in value['entries']:
        config_path=Path(row['config'])
        config=ready_configuration(json.loads(config_path.read_bytes()))
        # Readiness prices collection against the explicitly frozen subject role;
        # no Subject request will be executed at this operator boundary.
        config_path.write_text(json.dumps(config),encoding='utf-8')
        for setting in config['subject_api']['ports'].values():
            account=dict(base_url=setting['base_url'],api_key_env=setting['api_key_env'],account_id='subject-fake')
            if account not in value['accounts']:value['accounts'].append(account)
    path.write_text(json.dumps(value),encoding='utf-8')
    original=batch._spawn
    def fake_spawn(command,**kwargs):
        code="import sys;sys.path.insert(0,sys.argv.pop(1));import batch_fixture;batch_fixture.install_ready();from edara.agent.batch import main;sys.exit(main())"
        return original([command[0],'-c',code,str(ROOT/'tests'),*command[3:]],**kwargs)
    monkeypatch.setattr(batch,'_spawn',fake_spawn)
    launched=batch.launch(path,mode='start')['launched']
    assert len({row['pid'] for row in launched})==2
    # Native scientific fixture execution is deliberately not replaced by a
    # pre-populated state, fake boundary, or an always-true readiness check.
    wait_for(lambda:all(Path(row['stdout']).with_name('result.json').exists() for row in launched),timeout=1800)
    report=batch.status(path)
    for entry in report['entries']:
        assert not entry['worker_owned'],entry
        assert entry['run']['status']=='paused',entry
        assert entry['run']['reason_code']=='stage_boundary_reached',entry
        from edara.agent import runtime,stage_boundary
        from test_agent_stage_boundary import CODECS,VALIDATORS
        from edara.agent.store_v2 import AgentStateStoreV2
        with AgentStateStoreV2.open(entry['run_dir'],codecs=CODECS,validators=VALIDATORS,allow_codec_superset=True) as store:
            boundary=stage_boundary.status(store.view())
            assert boundary['state']=='awaiting_release'
            assert boundary['design']['oracle']['supported']
            assert boundary['readiness']['ready']
            assert not store.view().references('subject_calls')
            assert store.verify()['verdict']=='passed'
    from edara.agent.runtime import package_sources
    if package_sources()==batch._binding(path)['package_sources']:
        assert batch.launch(path,mode='resume')['launched']==[]
    else:
        # Independent development may change the shared checkout while this
        # long fixture runs; the batch must then preserve its frozen-source gate.
        with pytest.raises(StateStoreError,match='source changed'):
            batch.launch(path,mode='resume')


def test_provider_configuration_can_reduce_shared_limit_to_one(tmp_path):
    queue=SharedQueue(tmp_path/'queue')
    account=dict(base_url='https://provider.test/v1',api_key_env='FAKE_KEY',account_id='one',max_requests=1)
    queue.register_accounts([account])
    first,second,release=tmp_path/'first',tmp_path/'second',tmp_path/'release'
    a=child(SLOT_CHILD,queue.root,'run-a','account:one',first,release)
    wait_for(first.exists)
    b=child(SLOT_CHILD,queue.root,'run-b','account:one',second,release)
    wait_for(lambda:len(queue.snapshot()['tickets'])==2)
    assert not second.exists()
    release.touch();finish(a);finish(b)
    assert second.exists()
    with pytest.raises(StateStoreError,match='limit differs'):
        queue.register_accounts([dict(account,max_requests=2)])


def test_http_retry_after_is_shared_without_extra_billing_attempt(tmp_path,monkeypatch):
    import io
    import urllib.error
    from edara.llm.client import LLMClient
    from edara.llm.budget import LLMBudgetLedger
    from edara.errors import LLMError
    clock=[100.]
    queue=SharedQueue(tmp_path/'queue',clock=lambda:clock[0],sleep=lambda seconds:clock.__setitem__(0,clock[0]+seconds))
    ledger=LLMBudgetLedger(_policy(),tmp_path/'receipt.json')
    LLMClient.configure_budget(ledger)
    a=LLMClient('https://provider.test/v1','fake',model='model-a',max_retries=0)
    a.request_gate=RequestGate(queue,'a','shared')
    def rejected(*args):
        raise urllib.error.HTTPError('https://provider.test/v1/chat/completions',429,'limited',{'Retry-After':'.5'},io.BytesIO(b'limited'))
    monkeypatch.setattr(a,'_open_live',rejected)
    try:
        with pytest.raises(LLMError):a.chat([dict(role='user',content='fake')])
        assert ledger.receipt()['attempts'][0]['status']=='billing_uncertain'
        assert queue.snapshot()['cooldowns']['account:shared']==100.5
        b=LLMClient('https://provider.test/v1','fake',model='model-a',max_retries=0)
        b.request_gate=RequestGate(queue,'b','shared')
        raw=json.dumps(dict(model='model-a',choices=[dict(message=dict(content='{}'))],usage=dict(prompt_tokens=1,completion_tokens=1,total_tokens=2))).encode()
        def accepted(*args):
            assert clock[0]>=100.5
            return io.BytesIO(raw)
        monkeypatch.setattr(b,'_open_live',accepted)
        assert b.chat([dict(role='user',content='fake')]).content=='{}'
        assert len(ledger.receipt()['attempts'])==2
        assert ledger.receipt()['attempts'][1]['status']=='completed'
    finally:LLMClient.clear_budget()


BILLING_CHILD = """
import io,json,sys,time,urllib.error
from pathlib import Path
from edara.agent.account_queue import SharedQueue,RequestGate
from edara.agent.campaign_budget import CampaignLedger
from edara.llm.client import LLMClient
from edara.errors import LLMError
binding,queue,run,marker,release,outcome=sys.argv[1:]
with CampaignLedger(json.loads(binding),scope_id=run) as ledger:
    ledger.bind_request('fake-call','a'*64)
    LLMClient.configure_budget(ledger)
    client=LLMClient('https://provider.test/v1','fake',model='model-a',max_retries=0)
    client.request_gate=RequestGate(SharedQueue(Path(queue)),run,'shared')
    def send(*args):
        Path(marker).write_text('fake provider entered')
        while not Path(release).exists():time.sleep(.03)
        if outcome=='failure':raise urllib.error.HTTPError('https://provider.test/v1',429,'fake',{'Retry-After':'.1'},io.BytesIO(b'limited'))
        return io.BytesIO(json.dumps(dict(model='model-a',choices=[dict(message=dict(content='{}'))],usage=dict(prompt_tokens=1,completion_tokens=1,total_tokens=2))).encode())
    client._open_live=send
    try:client.chat([dict(role='user',content='fake')])
    except LLMError:
        if outcome!='failure':raise
    finally:LLMClient.clear_budget()
"""


def test_two_process_fake_provider_costs_remain_in_separate_campaigns(tmp_path):
    bindings=[create_usd_campaign(tmp_path/('campaign'+str(i)),policy=_policy(),scope_limits_microusd={}) for i in range(2)]
    markers=[tmp_path/'one',tmp_path/'two'];release=tmp_path/'release'
    procs=[child(BILLING_CHILD,json.dumps(binding),tmp_path/'queue','run'+str(i),markers[i],release,
                 'failure' if i==0 else 'success') for i,binding in enumerate(bindings)]
    wait_for(lambda:all(p.exists() for p in markers))
    release.touch()
    for p in procs:finish(p)
    receipts=[json.loads((Path(b['directory'])/'research.json').read_bytes()) for b in bindings]
    assert [len(r['attempts']) for r in receipts]==[1,1]
    assert receipts[0]['attempts'][0]['status']=='billing_uncertain'
    assert receipts[1]['attempts'][0]['status']=='completed'
    before=(Path(bindings[0]['directory'])/'research.json').read_bytes()
    with SharedQueue(tmp_path/'queue').acquire('next','account:shared'):pass
    assert (Path(bindings[0]['directory'])/'research.json').read_bytes()==before


def test_fifo_is_global_across_provider_accounts(tmp_path):
    queue=SharedQueue(tmp_path/'queue')
    paths=[tmp_path/('m'+str(i)) for i in range(4)]
    releases=[tmp_path/('r'+str(i)) for i in range(4)]
    procs=[]
    try:
        for i in range(2):
            procs.append(child(SLOT_CHILD,queue.root,'run'+str(i),'account:'+str(i),paths[i],releases[i]))
        wait_for(lambda:all(p.exists() for p in paths[:2]))
        procs.append(child(SLOT_CHILD,queue.root,'run2','account:two',paths[2],releases[2]))
        wait_for(lambda:len(queue.snapshot()['tickets'])==3)
        procs.append(child(SLOT_CHILD,queue.root,'run3','account:three',paths[3],releases[3]))
        wait_for(lambda:len(queue.snapshot()['tickets'])==4)
        releases[0].touch()
        wait_for(paths[2].exists)
        assert not paths[3].exists()
        releases[2].touch()
        wait_for(paths[3].exists)
    finally:
        for release in releases:release.touch()
        for process in procs:finish(process)


def test_decisions_wait_precedes_reservation_and_connection(tmp_path):
    from types import SimpleNamespace
    from edara.agent.decision_transport import NativeDecisionModel
    queue=SharedQueue(tmp_path/'queue')
    def pause():raise PauseRequested('pause before any Decisions reservation')
    selector=NativeDecisionModel.__new__(NativeDecisionModel)
    selector.client=SimpleNamespace(request_gate=RequestGate(queue,'run','account',check=pause))
    def forbidden(*args):raise AssertionError('No reserve, recovery or send while queued.')
    selector._send_in_slot=forbidden
    with pytest.raises(PauseRequested):selector._send('fake-call',{})
    assert queue.snapshot()['tickets'][0]['phase']=='finished'


def test_manifest_maps_decisions_and_isolates_subject_receipts(tmp_path):
    from edara.agent.decisions import SERVICE,service_config
    from batch_fixture import ready_configuration
    path,value=manifest(tmp_path,1)
    row=value['entries'][0]
    config_path=Path(row['config'])
    config=ready_configuration(json.loads(config_path.read_bytes()))
    subject=config['subject_api']['ports']['subject-a']
    account=dict(base_url=subject['base_url'],api_key_env=subject['api_key_env'],account_id='subject-fake')
    value['accounts'].append(account)
    config_path.write_text(json.dumps(config),encoding='utf-8')
    batch.validate_manifest(value)
    subject['ledger_path']=str(tmp_path/'shared-subject.json')
    config_path.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(StateStoreError,match='Subject ledgers'):batch.validate_manifest(value)
    subject['ledger_path']=str(Path(row['campaign_dir'])/'research.json')
    config['schema_version']='edara.api-research-config/v2'
    config['decision_services']={SERVICE:service_config()}
    config_path.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(StateStoreError,match='account mapping'):batch.validate_manifest(value)
    setting=config['decision_services'][SERVICE]
    value['accounts'].append(dict(base_url=setting['base_url'],api_key_env=setting['api_key_env'],account_id='decision-fake'))
    batch.validate_manifest(value)


def test_launch_handoff_identity_does_not_keep_an_exited_process(tmp_path):
    marker=tmp_path/'ready';release=tmp_path/'release'
    code="import sys,time;from pathlib import Path;Path(sys.argv[1]).touch();\nwhile not Path(sys.argv[2]).exists():time.sleep(.03)"
    process=child(code,marker,release)
    try:
        wait_for(marker.exists)
        identity=batch._process_identity(process.pid)
        assert identity is not None
        assert batch._process_identity(process.pid)==identity
    finally:
        release.touch();finish(process)
    assert batch._process_identity(process.pid) is None
