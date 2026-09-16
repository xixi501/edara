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
    assert cli.main(['run','--target','proposal-prefix','--topic',str(topic),'--config',str(config),'--run-dir',str(root)])==0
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
        assert cli.main([*command,'--run-dir',str(root)])==0
        capsys.readouterr()
    exported = json.loads((tmp_path/'export/agent-export.json').read_bytes())
    assert exported['completeness']=='completed'
    assert exported['completion']['verdict']['status']=='ready_for_diagnostic'
    assert all('source_snapshot_sha256' not in json.dumps(item) for item in exported['materials'])
    assert (tmp_path/'export/agent-export.html').is_file()
    monkeypatch.setattr(runtime,'create_context',create_context)
    assert cli.main(['rebuild-index','--run-dir',str(root),'--role','policy'])==0
    index = json.loads(capsys.readouterr().out)
    assert index['mode']==json.loads(config.read_bytes())['memory']['mode'] and Path(index['path']).is_file()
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
    result=subprocess.run([sys.executable,'-c',code,'resume','--run-dir',str(root)],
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
    config['experiment']['python_executable'] = str(Path(__file__).parents[1] / '.venv' / 'Scripts' / 'python.exe')
    config['experiment']['resource_root'] = str(tmp_path / 'resources')
    root = tmp_path / 'run'
    with runtime.create_run(root, topic_path=topic, config=config,
                            target='exploratory-experiment', ports_builder=f.build_ports) as task:
        from edara.agent.plan_state import read_plan
        plan = read_plan(task.store.view())
        assert plan['nodes'][0]['capability_id'] == 'research.topic.frame'
        assert task.store.view().reference('exploration_basis', 'current') is None


def test_research_entry_uses_three_stores_and_exposes_projection_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    topic, config = inputs(tmp_path)
    root = tmp_path / 'research-run'
    assert cli.main([
        'research', 'run',
        '--topic', str(topic),
        '--config', str(config),
        '--run-dir', str(root),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'completed'
    assert result['projections']['current'] is True
    assert (root / 'control/science/v1/science.sqlite3').is_file()
    assert (root / 'control/context/v1/context.sqlite3').is_file()

    assert cli.main(['projection-status', '--run-dir', str(root)]) == 0
    projection = json.loads(capsys.readouterr().out)
    assert projection['current'] is True
    assert projection['audit_sequence'] == result['state_ref']['sequence']

    assert cli.main(['research', 'status', '--run-dir', str(root)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['status'] == 'completed'
    assert status['projections']['current'] is True


def test_research_source_migration_copies_verified_prefix(tmp_path, monkeypatch, capsys):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    topic, _ = inputs(tmp_path, 'evidence-prefix')
    config = f.configuration('evidence-prefix')
    current_sources = runtime.package_sources
    monkeypatch.setattr(
        runtime,
        'package_sources',
        lambda: {'src/edara/agent/old.py': 'a' * 64},
    )
    try:
        with runtime.create_run(
            source,
            topic_path=topic,
            config=config,
            target='evidence-prefix',
            ports_builder=f.build_ports,
        ) as task:
            task.loop.step(
                created_at=runtime.now(),
                policy_model=task.policy,
            )
            task.loop.pause(created_at=runtime.now(), reason_code='fixture_pause')
            source_head = task.store.head()
            source_calls = dict(task.store.view().references('model_calls'))
    finally:
        monkeypatch.setattr(runtime, 'package_sources', current_sources)

    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    assert cli.main([
        'research',
        'migrate',
        '--source-run-dir',
        str(source),
        '--target-run-dir',
        str(target),
        '--reason',
        'Continue after a compatible context-binding fix.',
    ]) == 0
    migrated = json.loads(capsys.readouterr().out)
    assert migrated['source_head'] == source_head.as_dict()

    with runtime.open_store(
        target,
        writable=True,
        allow_source_migration=True,
    ) as store:
        migration_ref = store.view().reference('source_migrations', 'current')
        assert migration_ref is not None
        migration = store.read_object(migration_ref)
        assert migration['source_head'] == source_head.as_dict()
        assert migration['target_source_manifest']['package_sources'] == current_sources()
        assert dict(store.view().references('model_calls')) == source_calls


def test_research_resume_requires_registered_source_migration(tmp_path):
    topic, _ = inputs(tmp_path, 'evidence-prefix')
    config = f.configuration('evidence-prefix')
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    current_sources = runtime.package_sources
    try:
        runtime.package_sources = lambda: {'src/edara/agent/old.py': 'b' * 64}
        with runtime.create_run(
            source,
            topic_path=topic,
            config=config,
            target='evidence-prefix',
            ports_builder=f.build_ports,
        ):
            pass
    finally:
        runtime.package_sources = current_sources
    from edara.agent.runtime_migration import migrate_run
    migrate_run(
        source,
        target,
        reason='Verify explicit migration guard.',
        created_at=runtime.now(),
    )
    with runtime.resume_run(
        target,
        ports_builder=f.build_ports,
        allow_source_migration=True,
    ):
        pass
    with pytest.raises(StateStoreError, match='code migration'):
        runtime.resume_run(target, ports_builder=f.build_ports)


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
