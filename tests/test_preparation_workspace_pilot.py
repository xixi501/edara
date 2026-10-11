"""Offline component orchestration, source binding and repair evidence."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evaluation import preparation_workspace_pilot as p
from edara.agent.contracts import canonical_json_bytes
from edara.agent.container_execution import file_manifest
from edara.agent.store_v2 import StateStoreError


META = dict(name='numpy', version='2.2.6', filename='numpy.whl', sha256='a'*64,
            size_bytes=1, url='https://files.pythonhosted.org/numpy.whl')
IMAGE = 'sha256:' + 'b'*64


class Calls:
    def __init__(self):
        self.config = {'roles': {role: dict(base_url='https://example.org', identity={'model_id':role},
            parameters=dict(max_tokens=4000, temperature=0, request_options={}, response_format_json=False))
            for role in ('proposer', 'scientific_reviewer')}}
        self.observations = []; self.prompts = []; self.saved = {}

    def call(self, name, setting, *, messages):
        body = json.loads(messages[1]['content']); self.prompts.append(body)
        if body['operation'] == 'preparation.review':
            result = dict(approved=True, issues=[])
        else:
            result = dict(files={'prepare.py': 'from helper import main\nmain()\n',
                'helper.py': 'def main():\n    pass\n'})
        if name in self.saved:
            assert self.saved[name] == messages
        self.saved[name] = messages
        self.observations.append(dict(response_sha256=p.sha(canonical_json_bytes(result))))
        return result


class Executor:
    image = IMAGE

    def _docker(self, *args):
        return SimpleNamespace(stdout=json.dumps([dict(Id=IMAGE, RepoDigests=[IMAGE])]).encode())

    def execute(self, *, operation_directory, operation_id, source_directory, source_files,
                input_directory, entrypoint, arguments, kind, preparation_spec_sha256):
        root = operation_directory; (root/'outputs').mkdir(parents=True, exist_ok=True)
        failed = 'fault-r0' in operation_id
        stdout = b''; stderr = b"TypeError: list indices must be integers or slices, not str\n" if failed else b''
        p.write_fixed(root/'stdout.log', stdout); p.write_fixed(root/'stderr.log', stderr)
        if not failed:
            p.write_fixed(root/'outputs/result.json', canonical_json_bytes(dict(groups=[
                dict(group='a', count=2, total=10), dict(group='b', count=2, total=3)])))
        binding = dict(operation_id=operation_id, kind=kind, purpose=kind,
            preparation_spec_sha256=preparation_spec_sha256, image=IMAGE, entrypoint=entrypoint,
            arguments=arguments, source_files=source_files, input_files=file_manifest(input_directory),
            cpus=1, memory_bytes=1024**3, pids_limit=64, timeout_seconds=120)
        return dict(binding=binding, binding_sha256=p.sha(canonical_json_bytes(binding)), state='collected',
            result=dict(exit_code=int(failed), source_unchanged=True, oom_killed=False,
                        stdout_sha256=p.sha(stdout), stderr_sha256=p.sha(stderr), output_files=file_manifest(root/'outputs')))


@pytest.mark.parametrize('name', ['stdlib', 'fault'])
def test_component_generation_review_execution_and_resume(tmp_path, monkeypatch, name):
    monkeypatch.setattr(p, 'budget_pair', lambda calls, key, *args: {key+'-generate':p.INPUT_LIMIT, key+'-review':p.INPUT_LIMIT})
    artifacts = p.Artifacts(tmp_path); case = p.cases(IMAGE, META)[name]
    env = p.environment(Executor(), tmp_path/'environment', case['spec'], META, artifacts)
    calls = Calls()
    result = p.task(calls, Executor(), tmp_path, name, case, env, artifacts)
    assert result['passed']
    assert len(result['attempts']) == (2 if name == 'fault' else 1)
    if name == 'fault':
        generation = next(v for v in calls.prompts if v['operation'] == 'preparation.generate')
        assert 'TypeError' in generation['previous']['logs']['stderr']
        assert generation['previous']['program']['revision'] == 0
        review = next(v for v in calls.prompts if v['operation'] == 'preparation.review')
        assert review['previous']['revision'] == 1
        assert 'TypeError' in review['previous']['revision_context']['logs']['stderr']
    assert p.task(calls, Executor(), tmp_path, name, case, env, artifacts) == result


def test_runner_manifest_is_consumed_with_native_randomness_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(p, 'budget_pair', lambda calls, key, *args: {key+'-generate':p.INPUT_LIMIT, key+'-review':p.INPUT_LIMIT})
    consumed = []
    class ManifestConsumer(Executor):
        def execute(self, **kwargs):
            root = kwargs['input_directory']
            manifest = json.loads((root/'manifest.json').read_bytes())
            random = manifest['randomness']
            assert random['mode'] == 'deterministic' and random['seeds'] == []
            for _ in range(random['repetitions']):
                for item in manifest['inputs']:
                    raw = (root/'data'/item['path']).read_bytes()
                    assert p.sha(raw) == item['sha256'] and len(raw) == item['size_bytes']
                    consumed.append(json.loads(raw))
            return super().execute(**kwargs)
    artifacts = p.Artifacts(tmp_path); case = p.cases(IMAGE, META)['stdlib']; executor = ManifestConsumer()
    env = p.environment(executor, tmp_path/'environment', case['spec'], META, artifacts)
    assert p.task(Calls(), executor, tmp_path, 'stdlib', case, env, artifacts)['passed']
    assert consumed == [case['input']]


def test_artifact_and_spec_changes_are_rejected(tmp_path):
    artifacts = p.Artifacts(tmp_path); key = artifacts.put({'fixed': 1})
    (artifacts.root/key).write_text('{"fixed":2}')
    with pytest.raises(StateStoreError, match='changed'):
        artifacts.read(key)
    with pytest.raises(StateStoreError, match='official NumPy'):
        p.cases(IMAGE, dict(META, version='2.3.0'))


def test_preflight_includes_followup_review_and_all_logs(tmp_path, monkeypatch):
    from budget_fixture import _policy
    captured = []
    config = dict(roles={r: dict(base_url='https://example.org', identity={'model_id': r},
                               parameters=dict(max_tokens=4000, temperature=0, request_options={}, response_format_json=False))
                         for r in ('proposer', 'scientific_reviewer')})
    policy = _policy()
    policy['pricing'] = [dict(base_url='https://example.org', model=r, input_microusd_per_million_tokens=1,
        output_microusd_per_million_tokens=2, response_model_aliases=[r],
        source_checked_on='2026-10-09', source_url='https://example.org/pricing') for r in config['roles']]
    ledger = SimpleNamespace(receipt=lambda: dict(policy=policy))
    monkeypatch.setattr(p, '_admit', lambda plans, ledger, root: captured.extend(plans))
    calls = SimpleNamespace(config=config, ledger=ledger, root=tmp_path)
    payload = dict(system='fixed', prompt='full logs '*2000)
    p.budget_pair(calls, 'm3-fault-r1', payload, {}, {}, None)
    assert len(captured) == 2
    assert captured[1]['input_token_upper_bound'] == min(p.DEFAULT_INPUT_LIMIT, p.token_bound(payload) + 6*p.SOURCE_LIMIT + 16384)
    config['roles']['scientific_reviewer']['limits'] = {'request_input_token_bound': 512000}
    captured.clear()
    p.budget_pair(calls, 'm3-fault-r1', payload, {}, {}, None)
    assert captured[1]['input_token_upper_bound'] > p.DEFAULT_INPUT_LIMIT
    assert captured[1]['input_token_upper_bound'] <= 512000


def test_public_download_is_bound_and_never_resends_unknown(tmp_path):
    from urllib.request import Request
    download = p.Download(tmp_path)
    class Opener:
        def open(self, *args, **kwargs):
            raise OSError('interrupted')
    with pytest.raises(OSError):
        with download.open(Opener(), Request(META['url']), timeout=1, max_bytes=5):
            pass
    with pytest.raises(StateStoreError, match='unknown'):
        with download.open(Opener(), Request(META['url']), timeout=1, max_bytes=5):
            pass


def test_numpy_numeric_encodings_and_exact_shapes():
    from edara.agent.preparation_execution import check_output_bytes
    spec = p.cases(IMAGE, META)['numpy']['spec']
    result = dict(sums=[9.0, 12.0], means=[3.0, 4.0], row_norm_squared=[5.0, 25.0, 61.0], variances=[8/3, 8/3])
    def checked(value):
        raw = canonical_json_bytes(value)
        operation = dict(state='collected', result=dict(exit_code=0, source_unchanged=True, oom_killed=False,
            output_files=[dict(path='result.json', sha256=p.sha(raw), size_bytes=len(raw))]))
        return check_output_bytes(spec, {'result.json':raw}, operation)['passed']
    assert checked(result)
    assert not checked(dict(result, means=[3.0, 4.0, 7.0]))
    assert not checked(dict(result, means=[3.0, 4.1]))


def test_preflight_blocks_complete_request_before_send():
    calls = Calls(); payload = dict(system='fixed', prompt='complete request')
    with pytest.raises(StateStoreError, match='preflight'):
        p.chat(calls, 'bounded', 'proposer', payload, 1)
    assert not calls.saved
    setting = calls.config['roles']['proposer']
    setting['limits'] = {'request_input_token_bound':1}
    with pytest.raises(StateStoreError, match='capacity'):
        p.chat(calls, 'bounded', 'proposer', payload, p.INPUT_LIMIT)
    assert not calls.saved


def test_failure_reports_remain_after_later_success(tmp_path):
    failed = dict(completed=False, error='first failure')
    completed = dict(completed=True)
    p.save_report(tmp_path, failed); p.save_report(tmp_path, completed)
    assert json.loads((tmp_path/'reports'/(p.digest(failed)+'.json')).read_bytes()) == failed
    assert json.loads((tmp_path/'report.json').read_bytes())['report_sha256'] == p.digest(completed)


def test_environment_log_hashes_are_archived(tmp_path, monkeypatch):
    raw = b'w'; metadata = dict(META, sha256=p.sha(raw))
    artifacts = p.Artifacts(tmp_path); case = p.cases(IMAGE, metadata)['numpy']
    class Acquirer:
        def acquire(self, view, **kwargs):
            p.write_fixed(kwargs['destination'], raw)
            return dict(resource_id='numpy-wheel', sha256=p.sha(raw), size_bytes=1, reused=False)
    def execute(executor, root, *args, **kwargs):
        (root/'operation/outputs/environment').mkdir(parents=True)
        p.write_fixed(root/'operation/outputs/environment/numpy.py', b'pass')
        p.write_fixed(root/'operation/stdout.log', b'full install log')
        p.write_fixed(root/'operation/stderr.log', b'full warning')
        return dict(state='removed',result=dict(exit_code=0,source_unchanged=True,oom_killed=False,
            stdout_sha256=p.sha(b'full install log'),stderr_sha256=p.sha(b'full warning')))
    monkeypatch.setattr(p, 'execute', execute)
    env = p.environment(None, tmp_path/'environment', case['spec'], metadata, artifacts, acquirer=Acquirer())
    assert artifacts.read_bytes(p.sha(b'full install log')) == b'full install log'
    assert artifacts.read_bytes(p.sha(b'full warning')) == b'full warning'
    assert env['details']['files'][0]['path'] == 'numpy.py'


@pytest.mark.parametrize('outcome,alias', [('length', False), ('length', True), ('unknown', False)])
def test_same_root_output_growth_keeps_original_and_never_resends_unknown(tmp_path, monkeypatch, outcome, alias):
    import io
    from budget_fixture import _policy, BASE_URL, MODEL
    from edara.agent.campaign_budget import create_usd_campaign, CampaignLedger
    from edara.agent.model_transport import ProviderOutputTruncated
    from edara.llm.client import LLMClient, LLMError
    from evaluation.passage_pilot import PilotCalls
    policy = _policy(max_calls=12)
    response_model = 'explicit-model-alias' if alias else MODEL
    policy['pricing'][0]['response_model_aliases'] = [MODEL, response_model] if alias else [MODEL]
    binding = create_usd_campaign(tmp_path/'campaign', policy=policy, scope_limits_microusd={p.SCOPE:1000000})
    setting = dict(base_url=BASE_URL, api_key_env='PILOT_FIXTURE_ONLY', identity=dict(model_id=MODEL),
        parameters=dict(max_tokens=16, temperature=0, request_options={}, response_format_json=True),
        limits=dict(request_input_token_bound=120000, request_output_token_bound=16))
    config = dict(campaign=binding, billing_policy=policy, network=dict(mode='strict', proxy=dict(mode='direct')),
                  roles={'proposer':setting, 'scientific_reviewer':setting})
    sends = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw); self.headers = {'content-length':str(len(raw))}
    def open_live(self, request, url, trace):
        trace.begin(); trace.finish('success'); trace.before_write()
        trace.request_write_started=True; trace.stage('request_write'); sends.append(json.loads(request.data))
        if outcome == 'unknown':
            raise TimeoutError('fixed unknown outcome')
        finish = 'length' if len(sends)==1 else 'stop'
        return Response(json.dumps(dict(model=response_model, choices=[dict(finish_reason=finish,
            message=dict(content='' if finish=='length' else '{"ok":true}'))],
            usage=dict(prompt_tokens=5, completion_tokens=16, total_tokens=21))).encode())
    monkeypatch.setenv('PILOT_FIXTURE_ONLY', 'fake-not-a-credential')
    monkeypatch.setattr(LLMClient, '_open_live', open_live)
    root=tmp_path/'pilot'; name='m3-stdlib-r0-review' if alias else 'm3-stdlib-r0-generate'
    payload=dict(system='fixed', prompt='fixed scientific input')
    with CampaignLedger(binding, scope_id=p.SCOPE) as ledger:
        LLMClient.configure_budget(ledger)
        try:
            first=PilotCalls(root, config, ledger, canonical_chat=True, native_encoding=p.UTF8_ENCODING)
            with pytest.raises(ProviderOutputTruncated if outcome=='length' else LLMError):
                p.chat(first, name, 'scientific_reviewer' if alias else 'proposer', payload, 120000)
            preserved={f.name:f.read_bytes() for f in (root/'calls'/name).iterdir()}
            second=PilotCalls(root, config, ledger, canonical_chat=True, native_encoding=p.UTF8_ENCODING,
                              replay_from=root, completion_limits={name:32})
            if outcome=='length':
                captured=[]
                monkeypatch.setattr(p, '_admit', lambda plans, ledger, root: captured.extend(plans))
                bounds=p.budget_pair(second, 'm3-stdlib-r0', payload, {}, {}, None)
                changed=next(row for row in captured if row['original_name']==name)
                assert changed['name']==name+'-output-32' and changed['output_token_limit']==32
                assert any(row['original_name'].endswith('-review') for row in captured)
                assert p.chat(second, name, 'scientific_reviewer' if alias else 'proposer', payload, bounds[name])=={'ok':True}
                assert p.chat(second, name, 'scientific_reviewer' if alias else 'proposer', payload, bounds[name])=={'ok':True}
                assert second.observations[-1]['response_reused'] and len(sends)==2
                assert sends[1]['max_tokens']==32
                assert sends[0]['messages']==sends[1]['messages']
            else:
                with pytest.raises(StateStoreError, match='existing saved response'):
                    p.chat(second, name, 'proposer', payload, 120000)
                assert len(sends)==1
            assert preserved=={f.name:f.read_bytes() for f in (root/'calls'/name).iterdir()}
        finally:
            LLMClient.clear_budget()


def test_continuation_keeps_manifest_and_production_sources(tmp_path):
    manifest=dict(schema_version=p.SCHEMA, input_sha256='i', config_sha256='c', package_sources={'fixed':'old'},
                  pilot_sha256='first', scope=p.SCOPE)
    p.capture_manifest(tmp_path, manifest, {})
    original=(tmp_path/'manifest.json').read_bytes()
    name='m3-stdlib-r0-generate'; call=tmp_path/'calls'/name
    p.freeze(call/'request.json', {'fixed':'request'})
    p.freeze(call/'delivery.json', {'fixed':'response'})
    current=dict(manifest, pilot_sha256='second')
    key=p.capture_manifest(tmp_path, current, {name:16384})
    continuation=json.loads(next((tmp_path/'continuations').glob('*.json')).read_bytes())
    assert continuation['original_manifest_sha256']==p.sha(original)
    assert continuation['current_manifest']['pilot_sha256']=='second'
    assert (tmp_path/'manifest.json').read_bytes()==original
    assert key==p.capture_manifest(tmp_path, current, {name:16384})
    with pytest.raises(StateStoreError, match='production sources'):
        p.capture_manifest(tmp_path, dict(current, package_sources={'fixed':'changed'}), {name:16384})
    with pytest.raises(StateStoreError, match='unknown or absent'):
        p.capture_manifest(tmp_path, current, {'m3-numpy-r0-generate':16384})


def test_new_output_limit_cannot_skip_an_unknown_replacement(tmp_path):
    name='m3-stdlib-r0-generate'
    p.freeze(tmp_path/'calls'/name/'delivery.json', {'saved':'original'})
    p.freeze(tmp_path/'calls'/(name+'-output-16384')/'request.json', {'unknown':'replacement'})
    calls=SimpleNamespace(root=tmp_path, completion_limits={name:32768})
    with pytest.raises(StateStoreError, match='unknown outcome'):
        p.completion_output(calls, name, {'parameters':{'max_tokens':8192}})


def test_explicit_file_map_repair_preserves_code_response_and_revision(tmp_path):
    name='m3-numpy-r0-generate'
    original={'prepare.py':'from helper import main\nmain()\n','helper.py':'def main():\n    print(1)\n'}
    raw=canonical_json_bytes(original)
    p.freeze(tmp_path/'calls'/name/'delivery.json',{'original':original})
    preserved=(tmp_path/'calls'/name/'delivery.json').read_bytes()
    calls=SimpleNamespace(root=tmp_path,format_repairs={name},format_repair_uses=set(),
        observations=[dict(response_sha256='a'*64)])
    artifacts=p.Artifacts(tmp_path)
    repaired=p.wrap_files(calls,name,original,artifacts)
    assert repaired=={'files':original} and canonical_json_bytes(original)==raw
    assert (tmp_path/'calls'/name/'delivery.json').read_bytes()==preserved
    record=json.loads((tmp_path/'format-repairs'/(name+'.json')).read_bytes())
    assert record['code_revision_delta']==record['additional_model_calls']==0
    assert artifacts.read(record['original_content_sha256'])==original
    assert artifacts.read(record['repaired_content_sha256'])==repaired
    assert p.wrap_files(calls,name,original,artifacts)==repaired
    assert p.wrap_files(SimpleNamespace(),name,original,artifacts) is original
    with pytest.raises(StateStoreError):
        p.wrap_files(calls,name,dict(original, **{'../bad.py':'x'}),artifacts)


def test_file_map_continuation_requires_saved_generation_and_same_inputs(tmp_path):
    manifest=dict(schema_version=p.SCHEMA,input_sha256='i',config_sha256='c',
        package_sources={'fixed':'old'},pilot_sha256='first',scope=p.SCOPE)
    p.capture_manifest(tmp_path,manifest,{})
    name='m3-numpy-r0-generate'; call=tmp_path/'calls'/name
    current=dict(manifest,pilot_sha256='wrapper-support')
    with pytest.raises(StateStoreError,match='saved, validated'):
        p.capture_manifest(tmp_path,current,{},[name])
    p.freeze(call/'request.json',{'request':'fixed'})
    p.freeze(call/'delivery.json',{'response':'fixed'})
    p.freeze(call/'validated.json',{'content':{'prepare.py':'print(1)\n'}})
    original=(tmp_path/'manifest.json').read_bytes()
    key=p.capture_manifest(tmp_path,current,{},[name])
    assert key==p.capture_manifest(tmp_path,current,{},[name])
    assert (tmp_path/'manifest.json').read_bytes()==original
    with pytest.raises(StateStoreError,match='inputs, configuration'):
        p.capture_manifest(tmp_path,dict(current,input_sha256='changed'),{},[name])


def test_binding_order_continuation_is_exact_and_preserves_original_manifest(tmp_path):
    manifest=dict(schema_version=p.SCHEMA,input_sha256='i',config_sha256='c',scope=p.SCOPE,
        pilot_sha256='first',package_sources={p.BINDING_ORDER_SOURCE:p.BINDING_ORDER_BEFORE,'other':'fixed'})
    p.capture_manifest(tmp_path,manifest,{})
    preserved=(tmp_path/'manifest.json').read_bytes()
    changed=dict(manifest,pilot_sha256='compatibility',
        package_sources={p.BINDING_ORDER_SOURCE:p.BINDING_ORDER_AFTER,'other':'fixed'})
    with pytest.raises(StateStoreError,match='production sources'):
        p.capture_manifest(tmp_path,changed,{})
    p.capture_manifest(tmp_path,changed,{},binding_order_fix=True)
    assert (tmp_path/'manifest.json').read_bytes()==preserved
    continuation=json.loads(next((tmp_path/'continuations').glob('*.json')).read_bytes())
    assert continuation['compatible_source_change']['before']==p.BINDING_ORDER_BEFORE
    for sources in ({p.BINDING_ORDER_SOURCE:'wrong','other':'fixed'},
                    {p.BINDING_ORDER_SOURCE:p.BINDING_ORDER_AFTER,'other':'changed'}):
        with pytest.raises(StateStoreError,match='exact tested validator'):
            p.capture_manifest(tmp_path,dict(changed,package_sources=sources),{},binding_order_fix=True)


def test_file_map_repair_binds_saved_expanded_response(tmp_path):
    manifest=dict(schema_version=p.SCHEMA,input_sha256='i',config_sha256='c',
        package_sources={'fixed':'old'},pilot_sha256='first',scope=p.SCOPE)
    p.capture_manifest(tmp_path,manifest,{})
    name='m3-fault-r1-generate'; original=tmp_path/'calls'/name
    expanded=tmp_path/'calls'/(name+'-output-32768')
    for folder,content in ((original,{'truncated':True}),(expanded,{'files':'received'})):
        p.freeze(folder/'request.json',content)
        p.freeze(folder/'delivery.json',content)
    p.freeze(expanded/'validated.json',{'content':{'prepare.py':'print(1)\n'}})
    p.capture_manifest(tmp_path,dict(manifest,pilot_sha256='repair-support'),{name:32768},[name])
    record=json.loads(next((tmp_path/'continuations').glob('*.json')).read_bytes())['format_repairs'][name]
    assert record['actual_call_name']==name+'-output-32768'
    assert record['delivery_sha256']==p.sha((expanded/'delivery.json').read_bytes())
