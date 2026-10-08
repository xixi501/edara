import json
from pathlib import Path
import pytest
from edara.agent import cli,runtime
from edara.agent.runtime_config import validate_config
from edara.agent.runtime_export import export_payload
from edara.agent.store_v2 import StateStoreError
import runtime_fixture as f


def inputs(tmp_path,target='proposal-prefix'):
    import os,hashlib
    topic = tmp_path/'topic.md'
    topic.write_text('# Error correction\nStudy bounded test-time iterative correction.\n',encoding='utf-8')
    config = tmp_path/'runtime.json'
    value=f.configuration(target)
    if os.environ.get('EDARA_CLI_BGE_RESOURCE'):
        model_root=Path(os.environ['EDARA_CLI_BGE_RESOURCE'])
        value['memory']=dict(mode='hybrid',model_root=str(model_root),resource_manifest_sha256=
            hashlib.sha256((model_root/'resource-manifest.json').read_bytes()).hexdigest())
    config.write_text(json.dumps(value),encoding='utf-8')
    return topic,config


def test_cli_full_native_run_readonly_history_export_and_rebuild(tmp_path,monkeypatch,capsys):
    create_context = runtime.create_context
    monkeypatch.setattr(runtime,'build_live_ports',f.build_ports)
    topic,config = inputs(tmp_path)
    root = tmp_path/'run'
    assert cli.main(['research','run','--topic',str(topic),'--config',str(config),'--run-dir',str(root)])==0
    result = json.loads(capsys.readouterr().out)
    assert result['status']=='completed'
    with runtime.open_store(root) as store:
        source = store.view().get('run_control','current')['source_state_ref']
        head = store.head()
        assert (root/'inputs/topic.md').read_bytes()==topic.read_bytes()
    def forbidden(*args,**kwargs):
        raise AssertionError('Read-only operations must not assemble models or resources.')
    monkeypatch.setattr(runtime,'build_live_ports',forbidden)
    monkeypatch.setattr(runtime,'create_context',forbidden)
    for command in [['status'],['audit','--state-ref',json.dumps(source)],['export','--output',str(tmp_path/'export')]]:
        assert cli.main(['research',*command,'--run-dir',str(root)])==0
        capsys.readouterr()
    exported = json.loads((tmp_path/'export/agent-export.json').read_bytes())
    assert exported['completeness']=='completed'
    assert exported['completion']['verdict']=='proposal_design_completed'
    assert all('source_snapshot_sha256' not in json.dumps(item) for item in exported['materials'])
    assert (tmp_path/'export/agent-export.html').is_file()
    monkeypatch.setattr(runtime,'create_context',create_context)
    assert cli.main(['rebuild-index','--run-dir',str(root),'--role','policy'])==0
    index = json.loads(capsys.readouterr().out)
    assert index['mode']==json.loads(config.read_bytes())['memory']['mode'] and Path(index['path']).is_file()
    index_path = Path(index['path'])
    index_bytes = index_path.read_bytes()
    assert cli.main(['rebuild-index','--run-dir',str(root),'--state-ref',json.dumps(source)])==0
    historical_index = json.loads(capsys.readouterr().out)
    assert historical_index['temporary'] and historical_index['path'] is None
    assert historical_index['state_ref'] == source
    assert index_path.read_bytes() == index_bytes
    index_path.write_bytes(b'broken disposable index')
    assert cli.main(['research','audit','--run-dir',str(root)])==0
    capsys.readouterr()
    assert cli.main(['rebuild-index','--run-dir',str(root)])==0
    assert json.loads(capsys.readouterr().out)['index_sha256'] == index['index_sha256']
    index_path.unlink()
    assert cli.main(['research','audit','--run-dir',str(root)])==0
    capsys.readouterr()
    with runtime.open_store(root) as store:
        assert store.head()==head
        assert export_payload(store)['state_ref']==exported['state_ref']
        from evaluation.native_proposal import build_packet
        packet=build_packet(store)
        assert packet['status']=='ready' and packet['independent_quality_status']=='not_run'
        assert packet['proposal'] and packet['retrieved_titles']


def test_runtime_resume_preserves_task_and_configuration(tmp_path):
    import subprocess,sys
    topic,_ = inputs(tmp_path,'evidence-prefix')
    config = f.configuration('evidence-prefix')
    root = tmp_path/'run'
    with runtime.create_run(root,topic_path=topic,config=config,target='evidence-prefix',ports_builder=f.build_ports) as task:
        task.loop.step(created_at=runtime.now(),policy_model=task.policy)
        task.loop.pause(created_at=runtime.now())
        before = task.loop.status()['usage']
        task_ref = task.store.view().reference('task','root')
        calls=dict(task.store.view().references('model_calls'))
    code='import sys;from edara.agent import cli,runtime;import runtime_fixture;runtime.build_live_ports=runtime_fixture.build_ports;sys.exit(cli.main(sys.argv[1:]))'
    result=subprocess.run([sys.executable,'-c',code,'research','resume','--run-dir',str(root)],
        cwd=Path(__file__).parent,capture_output=True,text=True)
    assert result.returncode==0,(result.stdout,result.stderr)
    assert json.loads(result.stdout)['status']=='completed'
    with runtime.open_store(root) as store:
        from edara.agent.run_control import run_usage
        assert store.view().reference('task','root')==task_ref
        assert all(store.view().reference('model_calls',key)==ref for key,ref in calls.items())
        assert run_usage(store.view())['calls']>=before['calls']
    (root/'inputs/topic.md').write_text('changed',encoding='utf-8')
    with pytest.raises(StateStoreError,match='Captured original topic'):
        runtime.open_store(root)


def test_windows_non_ascii_run_rejected_before_state_or_calls(tmp_path,monkeypatch,capsys):
    from types import SimpleNamespace

    topic,config = inputs(tmp_path,'evidence-prefix')
    root = tmp_path/'run-\u4e2d\u6587'
    monkeypatch.setattr(runtime,'sys',SimpleNamespace(platform='win32'))
    monkeypatch.setattr(runtime,'local_directory',lambda *args,**kwargs:root)

    def forbidden(*args,**kwargs):
        raise AssertionError('Invalid parser paths must fail before runtime assembly.')

    monkeypatch.setattr(runtime,'create_context',forbidden)
    assert cli.main([
        'research','run','--topic',str(topic),'--config',str(config),'--run-dir',str(root),
    ]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['error_type'] == 'StateStoreError'
    assert 'ASCII' in result['message']
    assert not root.exists()


def test_cli_pauses_unhandled_engineering_failure(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(runtime,'build_live_ports',f.build_ports)
    topic,config = inputs(tmp_path,'evidence-prefix')
    root = tmp_path/'engineering-failure'

    def fail(_self, **_kwargs):
        raise RuntimeError('synthetic engineering defect')

    monkeypatch.setattr(runtime.NativeResearchLoop,'run',fail)
    assert cli.main([
        'research','run',
        '--topic',str(topic),
        '--config',str(config),
        '--run-dir',str(root),
    ]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'paused'
    assert result['reason_code'] == 'engineering_failure'
    assert result['engineering_failure'] == {
        'error_type':'RuntimeError',
        'message':'synthetic engineering defect',
    }
    with runtime.open_store(root) as store:
        from edara.agent.run_control import run_status

        assert run_status(store.view())['reason_code'] == 'engineering_failure'
        assert run_status(store.view())['engineering_failure'] == result['engineering_failure']
        paused = store.head()
    with runtime.open_store(root, writable=True) as store:
        from edara.agent.run_control import control_batch
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed',
                                                created_at=runtime.now()))
        assert 'engineering_failure' not in run_status(store.view())
        assert run_status(store.view(paused))['engineering_failure'] == result['engineering_failure']


def test_resume_records_changed_source_without_rewriting_history(tmp_path,monkeypatch):
    topic,config = inputs(tmp_path,'evidence-prefix')
    config_value = json.loads(config.read_text(encoding='utf-8'))
    root = tmp_path/'source-update'
    with runtime.create_run(
        root,
        topic_path=topic,
        config=config_value,
        target='evidence-prefix',
        ports_builder=f.build_ports,
    ) as task:
        task.loop.pause(created_at=runtime.now(),reason_code='engineering_failure',
                        diagnostic={'error_type': 'RuntimeError', 'message': 'fixture interruption'})

    original = runtime.package_sources()
    changed = dict(original)
    changed['codex_engineering_fix.py'] = '0' * 64
    monkeypatch.setattr(runtime,'package_sources',lambda:changed)
    with runtime.resume_run(root,ports_builder=f.build_ports) as task:
        assert task.store.view().source_manifest['package_sources'] == changed
        assert task.store.view().reference('resume_implementation', 'current') is not None
    with runtime.open_store(root) as store:
        assert store.verify()['verdict'] == 'passed'


def test_runtime_captures_explicit_reference_leads_without_legacy_basis(tmp_path):
    topic = tmp_path / 'topic.md'
    topic.write_text('# Risk aggregation\nCompare independent and interactive forecasts.\n', encoding='utf-8')
    config = f.configuration('evidence-prefix')
    root = tmp_path / 'run'
    with runtime.create_run(root, topic_path=topic, config=config, target='evidence-prefix',
                            reference_urls=['https://arxiv.org/abs/1234.5678'],
                            ports_builder=f.build_ports) as task:
        captured = task.store.read_object(task.store.view().reference('inputs',
            task.store.view().get('task', 'root')['initial_input_capsules'][0]['sha256']))
        assert captured['schema_version'] == 'edara.research-topic-input/v3'
        assert captured['references'] == [{
            'url': 'https://arxiv.org/abs/1234.5678', 'kind': 'paper',
            'note': 'https://arxiv.org/abs/1234.5678',
        }]


def test_exploratory_topic_can_start_without_legacy_basis(tmp_path):
    topic = tmp_path / 'topic.md'
    topic.write_text('# Risk aggregation\nStart from the captured topic.\n', encoding='utf-8')
    config = f.configuration('exploratory-experiment')
    root = tmp_path / 'run'
    with runtime.create_run(root, topic_path=topic, config=config,
                            target='exploratory-experiment', ports_builder=f.build_ports) as task:
        from edara.agent.plan_state import read_plan
        plan = read_plan(task.store.view())
        assert plan['nodes'][0]['capability_id'] == 'research.topic.frame'
        assert task.store.view().reference('exploration_basis', 'current') is None


def test_research_entry_uses_one_store_and_reads_fixed_history(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    topic, config = inputs(tmp_path, 'evidence-prefix')
    root = tmp_path / 'research-run'
    assert cli.main([
        'research', 'run',
        '--topic', str(topic),
        '--config', str(config),
        '--run-dir', str(root),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'completed'
    assert 'projections' not in result
    assert not (root / 'control/science').exists()
    assert not (root / 'control/context').exists()
    with runtime.open_store(root) as store:
        source = store.view().get('run_control', 'current')['source_state_ref']
        from edara.agent.run_control import run_status
        from edara.agent.store_v2 import StateRef
        expected = run_status(store.view(StateRef.parse(source)), fast=True)
    assert cli.main(['research', 'status', '--run-dir', str(root),
                     '--state-ref', json.dumps(source)]) == 0
    historical = json.loads(capsys.readouterr().out)
    assert historical['state_ref'] == source
    assert historical['status'] == expected['status'] != 'completed'
    assert 'usage' not in historical
    assert 'current_campaign_budget' not in historical
    assert 'full_audit_not_run' in historical['integrity_scope']

    assert cli.main(['research', 'status', '--run-dir', str(root)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['status'] == 'completed'
    assert 'projections' not in status


def test_runtime_configuration_refuses_implicit_live_or_budget_expansion():
    config = f.configuration()
    config['network']['mode']='strict'
    with pytest.raises(StateStoreError,match='priced billing'):
        validate_config(config)
    config = f.configuration()
    config['control']['limits']['max_steps'] += 1
    with pytest.raises(StateStoreError,match='approved target'):
        validate_config(config)
    with pytest.raises(StateStoreError,match='target differs'):
        validate_config(f.configuration(),target='evidence-prefix')


def test_runtime_profiles_leave_non_monetary_headroom_without_expanding_cost():
    from edara.agent.runtime_config import template
    evidence = template('evidence-prefix')
    proposal = template('proposal-prefix')
    assert evidence['control']['limits'] == {
        'max_steps':384, 'max_executor_calls':352,
        'max_network_requests':480, 'max_download_bytes':17179869184}
    assert evidence['hard_budget'] == {
        'max_model_calls':288, 'max_input_tokens':3600000,
        'max_output_tokens':1200000, 'max_plan_nodes':1200,
        'max_plan_deltas':768, 'max_cost_microusd':0}
    for field in ('max_steps','max_executor_calls','max_network_requests','max_download_bytes'):
        assert proposal['control']['limits'][field] == 2 * evidence['control']['limits'][field]
    for field in ('max_model_calls','max_input_tokens','max_output_tokens','max_plan_nodes','max_plan_deltas'):
        assert proposal['hard_budget'][field] == 2 * evidence['hard_budget'][field]
    assert proposal['hard_budget']['max_cost_microusd'] == evidence['hard_budget']['max_cost_microusd'] == 0


def test_live_ports_are_explicit_without_calls_or_hidden_cache(tmp_path,monkeypatch):
    from edara.agent.runtime_config import template
    from edara.llm.client import LLMClient
    from edara.llm.budget import POLICY_SCHEMA_VERSION
    import importlib.metadata
    topic,_ = inputs(tmp_path)
    config = template('proposal-prefix')
    config['memory']['mode']='lexical_baseline'
    resources = tmp_path/'parser';resources.mkdir()
    config['parser']['artifacts_path']=str(resources)
    from edara.stage1_docling import PARSER_RESOURCE_FILES
    import hashlib
    entries=[]
    for name in PARSER_RESOURCE_FILES:
        path=resources/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture')
        entries.append(dict(path=name,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest=resources/'resource-manifest.json'
    manifest.write_text(json.dumps(dict(docling_version='2.113.0',files=entries)))
    config['parser']['resource_manifest_sha256']=hashlib.sha256(manifest.read_bytes()).hexdigest()
    config['hard_budget']['max_cost_microusd']=1000000
    prices={(s['base_url'],s['identity']['model_id']) for s in config['roles'].values()}
    config['billing_policy']=dict(schema_version=POLICY_SCHEMA_VERSION,currency='USD',max_calls=144,
        max_cost_microusd=1000000,max_total_tokens=2400000,pricing=[dict(base_url=url,model=model,
        response_model_aliases=[model],input_microusd_per_million_tokens=1000000,
        output_microusd_per_million_tokens=2000000,source_checked_on='2026-09-06',
        source_url='https://offline.invalid/synthetic-pricing') for url,model in sorted(prices)])
    real_version=importlib.metadata.version
    monkeypatch.setattr(importlib.metadata,'version',lambda name:'2.113.0' if name=='docling' else real_version(name))
    monkeypatch.setattr(LLMClient,'_require_api_key',lambda *a:pytest.fail('Assembly must not read credentials.'))
    # Live assembly is intentionally refused until a frozen campaign binding
    # is supplied; constructing providers without an auditable budget is not a
    # valid offline test path.
    with pytest.raises(StateStoreError, match='frozen campaign'):
        runtime.create_run(tmp_path/'run',topic_path=topic,config=config,target='proposal-prefix')
    assert LLMClient._budget_ledger is None


def test_autodl_reviewer_requires_exact_explicit_binding():
    import copy
    from edara.agent.runtime_config import template, validate_config
    from edara.agent.decisions import SERVICE, service_config
    from edara.agent.research_model_ports import GLMEvidenceReviewer
    from budget_fixture import _policy
    config = template('evidence-prefix')
    config.update(schema_version='edara.api-research-config/v2',
        decision_services={SERVICE:service_config()}, billing_policy=_policy())
    config['network']['mode'] = 'offline'
    config['hard_budget']['max_cost_microusd'] = config['billing_policy']['max_cost_microusd']
    role = config['roles']['scientific_reviewer']
    identity = dict(adapter_id='openai-compatible-research-reviewer-v1', model_id='GLM-5.3-flash',
        provider_endpoint_id='autodl-openai')
    role.update(base_url='https://www.autodl.art/api/v1', api_key_env='AUTODL_API_KEY', identity=identity)
    assert validate_config(config)['roles']['scientific_reviewer'] == role
    assert GLMEvidenceReviewer(object(), identity=identity).identity == identity
    for key, value in [('base_url','https://other.invalid'),('api_key_env','GLM_API_KEY'),
            ('identity',dict(identity, model_id='another-model'))]:
        bad = copy.deepcopy(config); bad['roles']['scientific_reviewer'][key] = value
        with pytest.raises(StateStoreError, match='credential names'):
            validate_config(bad)
    bad = copy.deepcopy(config)
    bad['roles']['proposer'].update(base_url=role['base_url'],api_key_env=role['api_key_env'],identity=identity)
    with pytest.raises(StateStoreError):
        validate_config(bad)


def test_new_run_arms_design_boundary_before_first_scheduling(tmp_path, monkeypatch, capsys):
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent.stage_boundary import status
    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    topic, config = inputs(tmp_path, target='evidence-prefix')
    called = []
    def inspect_first_schedule(loop, **kwargs):
        view = loop.store.view()
        boundary = status(view)
        assert boundary['enabled'] and boundary['until'] == 'design_ready'
        assert boundary['state'] == 'waiting_for_design'
        assert not view.references('subject_calls')
        assert not view.references('model_calls')
        called.append(loop.store.head())
        return loop.pause(created_at=runtime.now(), reason_code='user_paused')
    monkeypatch.setattr(NativeResearchLoop, 'run', inspect_first_schedule)
    root = tmp_path/'new-run'
    assert cli.main(['research', 'run', '--topic', str(topic), '--config', str(config),
                     '--run-dir', str(root), '--until', 'design_ready']) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'paused' and len(called) == 1
    with runtime.open_store(root, audit_on_open=False) as store:
        assert status(store.view())['enabled']
        assert not store.view().references('subject_calls')


def test_new_run_rejects_invalid_boundary_before_creation(tmp_path):
    root = tmp_path/'invalid-run'
    with pytest.raises(StateStoreError, match='Unknown research stage boundary'):
        runtime.create_run(root, topic_path=tmp_path/'missing', config={},
                           target='evidence-prefix', until='data_collected')
    assert not root.exists()
