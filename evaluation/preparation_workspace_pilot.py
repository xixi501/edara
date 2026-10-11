"""Real-model/Docker component evidence, never a native scientific acceptance."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from evaluation.passage_pilot import PilotCalls, freeze, retained_delivery
from evaluation.policy_context_comparison import _admit
from edara.agent import preparation as c, preparation_workspace as w, resources
from edara.agent.campaign_budget import CampaignLedger
from edara.agent.container_execution import DockerExperimentExecutor, file_manifest
from edara.agent.contracts import canonical_json_bytes
from edara.agent.decisions import UTF8_ENCODING, token_bound
from edara.agent.preparation_acquisition import PreparationAcquirer, ENVIRONMENT_PROGRAM, wheel_lock
from edara.agent.preparation_execution import check_outputs, verify_operation_binding
from edara.agent.preparation_skills import messages, write_fixed
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, digest
from edara.llm.client import LLMClient

SCOPE = 'p222-m3-workspace-20261009'
SCHEMA = 'edara.preparation-workspace-pilot/v1'
NOW = '2026-10-09T00:00:00Z'  # Fixed input version, not an observed execution time.
SOURCE_LIMIT = 16384
INPUT_LIMIT = 512000
DEFAULT_INPUT_LIMIT = 120000
BOUNDARY = 'Component engineering evidence; no native scientific run or StateStore acceptance.'
BINDING_ORDER_SOURCE = 'agent/preparation_execution.py'
BINDING_ORDER_BEFORE = '9ad924a7e72d9974ff8602abb1cd4d1c2d28de4404335f0e28cd77583bc630eb'
BINDING_ORDER_AFTER = '82a2ed56261681e68b6ba5293b473fe62b81dbb52a883229ebaa06792af3d105'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Artifacts:
    def __init__(self, root):
        self.root = root / 'artifacts'

    def put_bytes(self, raw):
        key = sha(raw)
        write_fixed(self.root / key, raw)
        return key

    def put(self, value):
        return self.put_bytes(canonical_json_bytes(value))

    def read_bytes(self, key):
        raw = (self.root / key).read_bytes()
        if sha(raw) != key:
            raise StateStoreError('Pilot artifact content changed.')
        return raw

    def read(self, key):
        return json.loads(self.read_bytes(key))


class ResourceView:
    """Frozen component resource adapter, explicitly not a StateStore history."""
    def __init__(self, metadata):
        self.metadata = metadata
        self.declaration = resources.declaration(dict(resource_id='numpy-wheel', kind='data',
            description='Official NumPy 2.2.6 binary wheel', locator=metadata['url'],
            identity=metadata['sha256'], available='declared'))
        self.ref = SimpleNamespace(sha256=digest(self.declaration))
        self.grant = resources.grant(dict(resource_id='numpy-wheel', declaration_sha256=self.ref.sha256,
            actions=['download'], stages=['design'], max_bytes=metadata['size_bytes'] + 1,
            max_cost_microusd=0, allowed_hosts=['files.pythonhosted.org'], revoked=False))

    def reference(self, collection, key):
        return self.ref if collection == 'resources' and key == 'numpy-wheel' else None

    def get(self, collection, key):
        payload = {'resources': self.declaration, 'resource_grants': self.grant}.get(collection)
        if key != 'numpy-wheel' or payload is None:
            return None
        return dict(schema_version=resources.SCHEMA, collection=collection, key=key, payload=payload,
            source_state_ref=StateRef(SCOPE, 0, digest(self.metadata)).as_dict(), command_id='pilot-explicit-grant')


class Download:
    """One explicitly granted public download; no implicit retries or credentials."""
    def __init__(self, root):
        self.root = root

    @contextmanager
    def open(self, opener, request, *, timeout, max_bytes):
        marker = self.root / 'download-dispatched.json'
        receipt = self.root / 'download-received.json'
        data_path = self.root / 'download.bytes'
        request_record = dict(url=request.full_url, max_bytes=max_bytes, boundary=BOUNDARY)
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            raw = data_path.read_bytes()
            if saved['request'] != request_record or saved['sha256'] != sha(raw):
                raise StateStoreError('Saved public download differs.')
        else:
            if marker.exists():
                raise StateStoreError('Public download outcome is unknown; no automatic resend.')
            freeze(marker, request_record)
            with opener.open(request, timeout=timeout) as response:
                raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise StateStoreError('Public download exceeded its explicit byte limit.')
            write_fixed(data_path, raw)
            freeze(receipt, dict(request=request_record, sha256=sha(raw), size_bytes=len(raw)))
        yield BytesIO(raw)


def cases(image, metadata, *, timeout_seconds=120):
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
        raise StateStoreError('Pilot container time allowance must be between 1 and 600 seconds.')
    if (metadata['name'] != 'numpy' or metadata['version'] != '2.2.6'
            or urlsplit(metadata['url']).hostname != 'files.pythonhosted.org'):
        raise StateStoreError('The pilot requires the frozen official NumPy 2.2.6 wheel.')
    wheel = {k: metadata[k] for k in ('name', 'version', 'filename', 'sha256', 'size_bytes')}
    wheel['resource_id'] = 'numpy-wheel'
    data = [dict(group='b', amount=5), dict(group='a', amount=3), dict(group='b', amount=None),
            dict(group='a', amount=7), dict(group='b', amount=-2)]
    result = {}
    for name in ('stdlib', 'numpy', 'fault'):
        numpy = name == 'numpy'
        source = [[1, 2], [3, 4], [5, 6]] if numpy else data
        rules = ('Load data.json as a numeric 3 by 2 matrix using NumPy 2.2.6. Compute column sums, '
                 'column means, population column variances (ddof=0), and squared Euclidean norm of each row. '
                 'Return JSON keys sums, means, variances, row_norm_squared with arrays in input order.' if numpy else
                 'Load data.json records. Ignore null amounts entirely. Sum numeric amounts per group and count '
                 'the non-null records per group. Return {groups:[{group,count,total},...]} sorted by group ascending. '
                 'Implement the transformation from actual data; do not hardcode expected outputs. Use standard library only.')
        if numpy:
            acceptance = []
            for field, expected in dict(sums=[9, 12], means=[3, 4], row_norm_squared=[5, 25, 61], variances=[None, None]).items():
                acceptance.append(dict(rule_id=field+'-count', path='result.json', kind='json_count', pointer=[field], expected=len(expected)))
                for index, number in enumerate(expected):
                    acceptance.append(dict(rule_id=f'{field}-{index}', path='result.json', kind='json_range', pointer=[field, index],
                        expected=[2.66666666666666, 2.66666666666668] if number is None else [number, number]))
        else:
            acceptance = [dict(rule_id='group-values', path='result.json', kind='json_equals', pointer=[],
                  expected=dict(groups=[dict(group='a', count=2, total=10), dict(group='b', count=2, total=3)]))]
        raw = canonical_json_bytes(source)
        rules += (' Read the actual input and compute every result; never hardcode reference answers. '
                  'Deliver at least two source files including prepare.py and an imported helper module. '
                  'The complete source snapshot must fit 16384 UTF-8 bytes.')
        requirement = dict(requirement_id=name, description='Fixed CPU engineering transformation: ' + name,
            scientific_rules=rules, inputs=[dict(path='data.json', resource_id='fixed-input', sha256=sha(raw), size_bytes=len(raw))],
            environment=dict(resource_id='image', image=image, wheels=[wheel] if numpy else [], cpus=1,
                memory_bytes=1024**3, pids_limit=64, timeout_seconds=timeout_seconds),
            outputs=[dict(path='result.json', format='json', max_bytes=8192)], acceptance=acceptance,
            required_before='analysis', randomness=dict(mode='deterministic', seeds=[], repetitions=1),
            visibility='authors_only', resources=['image', 'fixed-input'] + (['numpy-wheel'] if numpy else []))
        source_ref = ObjectRef(SCOPE, 'pilot_input', SCHEMA, sha(raw), len(raw))
        spec = c.build_spec(source_ref, requirement, {}, created_at=NOW, workspace=w.configuration())
        result[name] = dict(spec=spec, input=source, origin='deliberate_engineering_fault_fixture' if name == 'fault' else 'model_generated')
    return result


def execute(executor, root, spec, source, inputs, *, key):
    for path, raw in source.items():
        write_fixed(root / 'code' / path, raw)
    for path, raw in inputs.items():
        write_fixed(root / 'inputs' / path, raw)
    operation = executor.execute(operation_directory=root / 'operation', operation_id=key,
        source_directory=root / 'code', source_files=file_manifest(root / 'code'), input_directory=root / 'inputs',
        entrypoint='prepare.py', arguments=['--input', '/inputs/manifest.json', '--output', '/outputs/result.json'],
        kind='preparation', preparation_spec_sha256=c.artifact_sha256(spec))
    verify_operation_binding(operation, spec=spec, operation_id=key, sources=source, inputs=file_manifest(root / 'inputs'))
    return operation


def environment(executor, root, spec, metadata, artifacts, *, acquirer=None):
    env = spec['requirement']['environment']
    details = dict(image=env['image'], environment_id=w.environment_identity(env), files=[])
    if env['wheels']:
        view = ResourceView(metadata)
        freeze(root / 'resource-grant.json', dict(declaration=view.declaration, grant=view.grant, metadata=metadata, boundary=BOUNDARY))
        path = root / 'acquired' / metadata['filename']
        acquirer = acquirer or PreparationAcquirer(Download(root))
        acquired = acquirer.acquire(view, resource_id='numpy-wheel', expected_sha256=metadata['sha256'],
            size_bytes=metadata['size_bytes'], adapter='https', destination=path)
        # Reuse is an observation, not part of immutable acquisition identity.
        freeze(root / 'acquired.json', {k: v for k, v in acquired.items() if k != 'reused'})
        operation = execute(executor, root / 'build', spec, {'prepare.py': ENVIRONMENT_PROGRAM.encode()},
            {'manifest.json': b'{}', 'requirements.lock': wheel_lock(env['wheels']).encode(),
             'wheels/' + metadata['filename']: path.read_bytes()}, key='m3-environment-' + details['environment_id'])
        artifacts.put(operation)
        for log in ('stdout', 'stderr'):
            raw = (root / 'build/operation' / (log + '.log')).read_bytes()
            if artifacts.put_bytes(raw) != operation['result'][log + '_sha256']:
                raise StateStoreError('Environment log differs from its frozen operation.')
        if (operation['state'] not in {'collected', 'removed'} or operation['result']['exit_code'] != 0
                or operation['result']['source_unchanged'] is not True
                or operation['result']['oom_killed'] is not False or operation.get('stop_reason')):
            raise StateStoreError('Frozen offline environment installation failed; original logs retained.')
        directory = root / 'build/operation/outputs/environment'
        details['files'] = file_manifest(directory)
        for item in details['files']:
            artifacts.put_bytes((directory / item['path']).read_bytes())
        details['operation_sha256'] = artifacts.put(operation)
    else:
        probe = executor._docker('image', 'inspect', env['image'])
        images = json.loads(probe.stdout)
        if len(images) != 1 or env['image'] not in [images[0]['Id'], *images[0].get('RepoDigests', [])]:
            raise StateStoreError('Pinned Docker image is unavailable or changed.')
        details['image_id'] = images[0]['Id']
    value = c.validate_stage(dict(schema_version=c.STAGE_RECORD, phase='environment', spec_sha256=c.artifact_sha256(spec),
        previous_sha256='0' * 64, details=details, passed=True, created_at=NOW))
    artifacts.put(value)
    freeze(root / 'environment.json', value)
    return value


def budget_pair(calls, name, generated_messages, spec, previous, artifacts):
    from edara.llm.budget import _policy_price_index, _priced_microusd
    prices = _policy_price_index(calls.ledger.receipt()['policy'])
    plans = []
    for role, suffix, upper in [('proposer', 'generate', token_bound(chat_payload(calls.config['roles']['proposer'], generated_messages,
                                     output=completion_output(calls, name+'-generate', calls.config['roles']['proposer'])))),
                                ('scientific_reviewer', 'review', 6 * SOURCE_LIMIT + token_bound(generated_messages) + 16384)]:
        setting = calls.config['roles'][role]
        call_name = name + '-' + suffix
        output = completion_output(calls, call_name, setting)
        limit = min(INPUT_LIMIT, setting.get('limits', {}).get('request_input_token_bound', DEFAULT_INPUT_LIMIT))
        if suffix == 'generate' and upper > limit:
            raise StateStoreError('Complete author request exceeds its frozen input capacity; no truncation.')
        if (output > setting.get('limits', {}).get('request_output_token_bound', output)
                and call_name not in getattr(calls, 'completion_limits', {})):
            raise StateStoreError('Pilot output bound exceeds its frozen role capacity.')
        upper = min(upper, limit)
        price = prices[(setting['base_url'], setting['identity']['model_id'])]
        cost = _priced_microusd(upper, price['input_microusd_per_million_tokens']) + _priced_microusd(output, price['output_microusd_per_million_tokens'])
        actual_name = call_name + '-output-' + str(output) if call_name in getattr(calls, 'completion_limits', {}) else call_name
        plans.append(dict(name=actual_name, original_name=call_name, input_token_upper_bound=upper, output_token_limit=output, cost_microusd=cost))
    _admit(plans, calls.ledger, calls.root)
    return {row['original_name']: row['input_token_upper_bound'] for row in plans}


def completion_output(calls, name, setting):
    base = setting['parameters']['max_tokens']
    limits = getattr(calls, 'completion_limits', {})
    if name not in limits:
        return base
    limit = limits[name]
    for previous in (calls.root / 'calls').glob(name + '-output-*'):
        if (previous / 'request.json').exists() and retained_delivery(previous) is None:
            raise StateStoreError('A previous output replacement has unknown outcome; changing its bound cannot resend it.')
    if (type(limit) is not int or not base < limit <= 32768
            or retained_delivery(calls.root / 'calls' / name) is None):
        raise StateStoreError('Output growth requires an existing saved response and a larger bound within 32768; PilotCalls verifies exact truncation.')
    return limit


def chat_messages(payload):
    return [dict(role='system', content=payload['system']), dict(role='user', content=payload['prompt'])]


def chat_payload(setting, payload, *, output=None):
    parameters = setting['parameters']
    # Pure construction, identical to PilotCalls; no key environment is read.
    client = LLMClient(setting['base_url'], '', model=setting['identity']['model_id'], max_retries=0,
        request_options=parameters['request_options'], response_format_json=parameters['response_format_json'])
    return client._build_payload(chat_messages(payload), max_tokens=parameters['max_tokens'] if output is None else output,
                                 temperature=parameters['temperature'], json_mode=True)


def chat(calls, name, role, payload, input_bound):
    setting = calls.config['roles'][role]
    actual = token_bound(chat_payload(setting, payload, output=completion_output(calls, name, setting)))
    limit = min(INPUT_LIMIT, setting.get('limits', {}).get('request_input_token_bound', DEFAULT_INPUT_LIMIT))
    if actual > min(input_bound, limit):
        raise StateStoreError('Complete pilot request exceeds its preflight reservation or role capacity; no truncation.')
    return calls.call(name, setting, messages=chat_messages(payload))


def wrap_files(calls, name, answer, artifacts):
    """Explicit lossless envelope repair; never edit the provider response or code."""
    if name not in getattr(calls, 'format_repairs', set()):
        return answer
    files = w.files(answer)
    repaired = dict(files=files)
    record = dict(schema_version=SCHEMA, transformation='wrap_complete_file_map', call_name=name,
        response_sha256=calls.observations[-1]['response_sha256'],
        original_content_sha256=artifacts.put(answer), repaired_content_sha256=artifacts.put(repaired),
        file_sha256={path:sha(code.encode('utf-8')) for path, code in files.items()},
        code_revision_delta=0, additional_model_calls=0)
    artifacts.put(record)
    freeze(calls.root/'format-repairs'/(name+'.json'), record)
    calls.format_repair_uses.add(name)
    return repaired


def task(calls, executor, root, name, case, env, artifacts):
    spec = case['spec']; spec_sha = artifacts.put(spec); previous = env; attempts = []
    if artifacts.put_bytes(canonical_json_bytes(case['input'])) != spec['source_ref']['sha256']:
        raise StateStoreError('Frozen pilot input differs from its source reference.')
    for revision in range(3):
        key = 'm3-' + name + '-r' + str(revision)
        payload = messages('preparation.generate', spec, previous, read=artifacts.read, read_bytes=artifacts.read_bytes)
        fixture = name == 'fault' and revision == 0
        if fixture:
            files = {'prepare.py': "from helper import load\nload()\n", 'helper.py':
                     "import json\nfrom pathlib import Path\ndef load():\n    data=json.loads(Path('/inputs/data/data.json').read_text())\n    return data['records']\n"}
            receipt_sha = artifacts.put(dict(origin=case['origin'], files=files))
        else:
            bounds = budget_pair(calls, key, payload, spec, previous, artifacts)
            answer = chat(calls, key + '-generate', 'proposer', payload, bounds[key + '-generate'])
            answer = wrap_files(calls, key + '-generate', answer, artifacts)
            resources.exact(answer, {'files'}, 'pilot generation')
            files = answer['files']; receipt_sha = calls.observations[-1]['response_sha256']
        program = c.validate_program(dict(schema_version=w.PROGRAM, spec_sha256=spec_sha,
            previous_sha256=artifacts.put(previous), files=files, model_receipt_sha256=receipt_sha,
            **w.generation_metadata(artifacts.read, spec, previous)))
        w.validate_program_lineage(artifacts.read, spec, program)
        if len(files) < 2 or sum(len(v.encode()) for v in files.values()) > SOURCE_LIMIT:
            raise StateStoreError('This fixed pilot requires 2+ files and at most 16384 source bytes.')
        program_sha = artifacts.put(program)
        freeze(root / key / 'program.json', program)
        if not fixture:
            review = chat(calls, key + '-review', 'scientific_reviewer',
                messages('preparation.review', spec, program, read=artifacts.read, read_bytes=artifacts.read_bytes), bounds[key + '-review'])
            resources.exact(review, {'approved', 'issues'}, 'pilot review')
            previous = c.validate_review(dict(schema_version=c.REVIEW, spec_sha256=spec_sha,
                program_sha256=program_sha, model_receipt_sha256=calls.observations[-1]['response_sha256'], **review))
            artifacts.put(previous); freeze(root / key / 'review.json', previous)
            if not previous['approved']:
                attempts.append(dict(revision=revision, review_approved=False, program_sha256=program_sha))
                continue
        source = w.program_sources(program, env)
        inputs = {'manifest.json': canonical_json_bytes(dict(inputs=spec['requirement']['inputs'],
                  randomness=spec['requirement']['randomness'])),
                  'data/data.json': canonical_json_bytes(case['input'])}
        for row in env['details']['files']:
            inputs['environment/' + row['path']] = artifacts.read_bytes(row['sha256'])
        operation = execute(executor, root / key, spec, source, inputs, key=key)
        operation_sha = artifacts.put(operation)
        for log in ('stdout', 'stderr'):
            raw = (root / key / 'operation' / (log + '.log')).read_bytes()
            if artifacts.put_bytes(raw) != operation['result'][log + '_sha256']:
                raise StateStoreError('Container log differs from its frozen operation.')
        checked = check_outputs(spec, root / key / 'operation/outputs', operation)
        for row in checked['files']:
            artifacts.put_bytes((root / key / 'operation/outputs' / row['path']).read_bytes())
        # Component request deliberately does not claim a native Skill invocation.
        request_sha = artifacts.put(dict(schema_version=SCHEMA, program_sha256=program_sha,
            spec_sha256=spec_sha, source_files=file_manifest(root / key / 'code'), input_files=file_manifest(root / key / 'inputs'),
            environment_sha256=artifacts.put(env), boundary=BOUNDARY))
        previous = c.validate_receipt(dict(schema_version=c.RECEIPT, spec_sha256=spec_sha,
            request_sha256=request_sha, operation_sha256=operation_sha, **checked, consumption={}, created_at=NOW))
        artifacts.put(previous); freeze(root / key / 'receipt.json', previous)
        attempts.append(dict(revision=revision, program_sha256=program_sha, operation_sha256=operation_sha,
            passed=checked['passed'], checks=checked['checks'], origin='engineering_fixture' if fixture else 'model'))
        if checked['passed']:
            return dict(name=name, passed=True, attempts=attempts)
    return dict(name=name, passed=False, attempts=attempts, exhausted=True)


def save_report(root, report):
    """Every failure/completion remains immutable; the small pointer is replaceable."""
    from edara.artifacts import atomic_write_json
    key = digest(report)
    freeze(root / 'reports' / (key + '.json'), report)
    atomic_write_json(root / 'report.json', dict(schema_version=SCHEMA, latest_report='reports/'+key+'.json', report_sha256=key))


def capture_manifest(root, current, completion_limits, format_repairs=(), binding_order_fix=False):
    """Keep the first manifest and bind an explicit same-input continuation to it."""
    path = root / 'manifest.json'
    if not path.exists():
        if completion_limits or format_repairs or binding_order_fix:
            raise StateStoreError('Saved-response continuation cannot create a fresh pilot.')
        freeze(path, current)
        return sha(path.read_bytes())
    original_raw = path.read_bytes(); original = json.loads(original_raw)
    comparable=dict(current)
    compatibility=None
    if binding_order_fix:
        before=original['package_sources']; after=current['package_sources']
        if (before.get(BINDING_ORDER_SOURCE)!=BINDING_ORDER_BEFORE
                or after.get(BINDING_ORDER_SOURCE)!=BINDING_ORDER_AFTER
                or {k:v for k,v in before.items() if k!=BINDING_ORDER_SOURCE}!=
                   {k:v for k,v in after.items() if k!=BINDING_ORDER_SOURCE}):
            raise StateStoreError('Binding-order continuation permits only the exact tested validator fix.')
        comparable['package_sources']=before
        compatibility=dict(path=BINDING_ORDER_SOURCE,before=BINDING_ORDER_BEFORE,after=BINDING_ORDER_AFTER,
            reason='Compare complete source/input manifests independent of ordering; preserve original binding hash and reject duplicates or content changes.')
    if ({k:v for k,v in original.items() if k!='pilot_sha256'} !=
            {k:v for k,v in comparable.items() if k!='pilot_sha256'}):
        raise StateStoreError('Pilot continuation changed its inputs, configuration, production sources or scope.')
    if original == current and not completion_limits and not format_repairs and not binding_order_fix:
        return sha(original_raw)
    if not completion_limits and not format_repairs and not binding_order_fix:
        raise StateStoreError('Changed pilot source requires an explicit saved-response continuation.')
    responses = {}
    for name, limit in completion_limits.items():
        import re
        if (not re.fullmatch(r'm3-(stdlib|numpy|fault)-r[0-2]-(generate|review)', name)
                or type(limit) is not int or not 0 < limit <= 32768):
            raise StateStoreError('Output growth requires an explicit bounded preparation call name.')
        call_root = root / 'calls' / name
        retained = retained_delivery(call_root)
        if retained is None:
            raise StateStoreError('Output growth cannot resend an unknown or absent response.')
        responses[name] = dict(output_bound=limit, request_sha256=sha((call_root/'request.json').read_bytes()),
                               delivery_sha256=sha((retained/'delivery.json').read_bytes()))
    repairs = {}
    for name in sorted(format_repairs):
        import re
        actual_name=name+'-output-'+str(completion_limits[name]) if name in completion_limits else name
        call_root=root/'calls'/actual_name
        retained=retained_delivery(call_root)
        if (not re.fullmatch(r'm3-(stdlib|numpy|fault)-r[0-2]-generate',name)
                or retained is None or not (call_root/'validated.json').is_file()):
            raise StateStoreError('File-map repair requires a saved, validated generation response.')
        content=json.loads((call_root/'validated.json').read_bytes())['content']
        w.files(content)
        repairs[name]=dict(request_sha256=sha((call_root/'request.json').read_bytes()),
            actual_call_name=actual_name,
            delivery_sha256=sha((retained/'delivery.json').read_bytes()),
            original_content_sha256=sha(canonical_json_bytes(content)),transformation='wrap_complete_file_map')
    from evaluation import passage_pilot
    continuation = dict(schema_version=SCHEMA, original_manifest_sha256=sha(original_raw),
        original_pilot_sha256=original['pilot_sha256'], current_manifest=current,
        support_source_sha256=sha(Path(passage_pilot.__file__).read_bytes()), completion_limits=completion_limits,
        saved_responses=responses, authorization='Explicit per-call output growth; original input, configuration and scope unchanged.')
    if repairs:
        continuation.update(format_repairs=repairs,
            authorization='Explicit saved-response continuation; file-map envelope repair preserves every source byte, input and revision allowance.')
    if compatibility:
        continuation['compatible_source_change']=compatibility
    target = root / 'continuations' / (digest(continuation) + '.json')
    freeze(target, continuation)
    return sha(target.read_bytes())


def run(root, config, bundle, executor, *, names=('stdlib', 'numpy', 'fault'), calls_factory=PilotCalls, acquirer=None,
        completion_limits=None, format_repairs=(), binding_order_fix=False):
    root.mkdir(parents=True, exist_ok=True)
    artifacts = Artifacts(root)
    freeze(root / 'inputs.json', bundle)
    from edara.agent.runtime import package_sources
    limits = dict(completion_limits or {})
    execution_manifest = capture_manifest(root, dict(schema_version=SCHEMA, input_sha256=digest(bundle), config_sha256=digest(config),
        package_sources=package_sources(), pilot_sha256=sha(Path(__file__).read_bytes()), scope=SCOPE,
        boundary=BOUNDARY, max_source_bytes=SOURCE_LIMIT, max_input_token_bound=INPUT_LIMIT, max_code_revisions=2), limits, format_repairs, binding_order_fix)
    with CampaignLedger(config['campaign'], scope_id=SCOPE) as ledger:
        LLMClient.configure_budget(ledger)
        calls = calls_factory(root, config, ledger, canonical_chat=True, native_encoding=UTF8_ENCODING,
            completion_limits=limits, replay_from=root if limits else None)
        calls.format_repairs=set(format_repairs); calls.format_repair_uses=set()
        rows = []
        try:
            for name in names:
                case = bundle['cases'][name]
                env = environment(executor, root / ('environment-' + name), case['spec'], bundle['numpy'], artifacts, acquirer=acquirer)
                row = task(calls, executor, root, name, case, env, artifacts)
                freeze(root / ('result-' + name + '.json'), row); rows.append(row)
            report = dict(schema_version=SCHEMA, completed=all(r['passed'] for r in rows), tasks=rows,
                calls=calls.observations, budget=ledger.report(), boundary=BOUNDARY,
                execution_manifest_sha256=execution_manifest, completion_limits=limits)
            report['format_repairs']=sorted(format_repairs)
            report['binding_order_fix']=binding_order_fix
            if set(limits) != calls.limit_uses:
                raise StateStoreError('A requested output continuation did not match an executed call.')
            if set(format_repairs) != calls.format_repair_uses:
                raise StateStoreError('A requested file-map repair did not match an executed call.')
            save_report(root, report)
            return report
        except Exception as error:
            save_report(root, dict(schema_version=SCHEMA, completed=False, tasks=rows,
                calls=calls.observations, budget=ledger.report(), boundary=BOUNDARY,
                execution_manifest_sha256=execution_manifest, completion_limits=limits,
                format_repairs=sorted(format_repairs),
                binding_order_fix=binding_order_fix,
                failure=dict(type=type(error).__name__, message=str(error))))
            raise
        finally:
            LLMClient.clear_budget()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('config', 'output', 'numpy-resource', 'docker'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--context', required=True); p.add_argument('--image', required=True)
    p.add_argument('--timeout-seconds', type=int, default=120)
    p.add_argument('--prepare-only', action='store_true')
    p.add_argument('--environment-only', action='store_true', help='Acquire the granted wheel and run offline environment builds without models or the campaign writer.')
    p.add_argument('--task', choices=('stdlib', 'numpy', 'fault'), action='append')
    p.add_argument('--completion-limit', action='append', default=[], metavar='NAME=TOKENS')
    p.add_argument('--wrap-files-call', action='append', default=[], metavar='NAME',
                   help='Explicitly wrap a saved complete file map in its missing files envelope; no code edits or new model call.')
    p.add_argument('--binding-order-fix', action='store_true',
                   help='Explicit source-bound continuation for the exact tested manifest-order validator fix; retain original operations.')
    a = p.parse_args(); metadata = json.loads(a.numpy_resource.read_bytes())
    limits = {}
    for item in a.completion_limit:
        name, separator, value = item.partition('=')
        import re
        if (not separator or not re.fullmatch(r'm3-(stdlib|numpy|fault)-r[0-2]-(generate|review)', name)
                or name in limits or not value.isdigit() or not 0 < int(value) <= 32768):
            p.error('Completion limits require distinct existing NAME=TOKENS calls within 32768.')
        limits[name] = int(value)
    bundle = dict(schema_version=SCHEMA, numpy=metadata, cases=cases(a.image, metadata, timeout_seconds=a.timeout_seconds))
    a.output.mkdir(parents=True, exist_ok=True); freeze(a.output / 'inputs.json', bundle)
    if a.prepare_only:
        print(json.dumps(dict(input_sha256=digest(bundle), tasks=list(bundle['cases']), boundary=BOUNDARY))); return
    executor = DockerExperimentExecutor(executable=a.docker, context=a.context, image=a.image, cpus=1,
        memory_bytes=1024**3, pids_limit=64, timeout_seconds=a.timeout_seconds)
    if a.environment_only:
        artifacts = Artifacts(a.output)
        rows = {name: environment(executor, a.output / ('environment-' + name), bundle['cases'][name]['spec'],
                                 metadata, artifacts) for name in a.task or ('stdlib', 'numpy', 'fault')}
        print(json.dumps(dict(environments={name: row['details']['environment_id'] for name, row in rows.items()}, boundary=BOUNDARY)))
        return
    if len(a.wrap_files_call)!=len(set(a.wrap_files_call)):
        p.error('File-map repair call names must be distinct.')
    report = run(a.output, json.loads(a.config.read_bytes()), bundle, executor, names=a.task or ('stdlib', 'numpy', 'fault'), completion_limits=limits,
                 format_repairs=a.wrap_files_call, binding_order_fix=a.binding_order_fix)
    print(json.dumps(dict(completed=report['completed'], tasks=[dict(name=r['name'], passed=r['passed']) for r in report['tasks']], budget=report['budget'])))


if __name__ == '__main__':
    main()
