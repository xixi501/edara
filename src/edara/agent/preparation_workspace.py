"""Frozen multi-file preparation and bounded, source-preserving code revisions."""
from copy import deepcopy
import hashlib
import json
from pathlib import PurePosixPath

from .store_v2 import ObjectRef, StateStoreError, digest
from .contracts import canonical_json_bytes

CONFIG = 'edara.preparation-workspace/v2'
SPEC = 'edara.preparation-spec/v2'
PROGRAM = 'edara.preparation-program/v2'
REQUEST = 'edara.preparation-execution-request/v2'


def configuration():
    return dict(schema_version=CONFIG, max_code_revisions=2,
                max_files=64, max_source_bytes=262144, max_log_input_bytes=1048576)


def validate_config(value):
    if value != configuration():
        raise StateStoreError('Unsupported frozen preparation workspace configuration.')
    return deepcopy(value)


def effective(view):
    root = view.get('task', 'root')
    if root is None:
        return None
    try:
        config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    except (ValueError, UnicodeError):
        return None  # Historical test capsules are not JSON configurations.
    value = config.get('preparation_workspace')
    return None if value is None else validate_config(value)


def enabled(spec):
    return spec.get('schema_version') == SPEC


def files(value):
    from .container_execution import relative_file
    if not isinstance(value, dict) or 'prepare.py' not in value or not 1 <= len(value) <= configuration()['max_files']:
        raise StateStoreError('A preparation snapshot requires prepare.py and a bounded file set.')
    seen = set()
    for path, text in value.items():
        relative_file(path)
        parts = PurePosixPath(path).parts
        if any(p.endswith((' ', '.')) or p.split('.')[0].upper() in
               {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
               for p in parts):
            raise StateStoreError('Preparation filenames must be portable.')
        folded = path.casefold()
        if folded in seen or any(folded.startswith(p + '/') or p.startswith(folded + '/') for p in seen):
            raise StateStoreError('Preparation filenames collide.')
        seen.add(folded)
        if not isinstance(text, str) or '\x00' in text:
            raise StateStoreError('Preparation files must be UTF-8 text without NUL.')
    if not value['prepare.py'].strip() or sum(len(s.encode('utf8')) for s in value.values()) > configuration()['max_source_bytes']:
        raise StateStoreError('Preparation source exceeds its frozen bound or lacks an entrypoint.')
    return value


def program_sources(program, environment, spec=None):
    from .preparation_execution import program_source
    if program['schema_version'] != PROGRAM:
        return {'prepare.py': program_source(program, environment)}
    result = {p: s.encode('utf8') for p, s in files(program['files']).items()}
    prefix = "import sys\nsys.path.insert(0, '/code')\n"
    if environment['details']['files']:
        prefix += "sys.path.insert(0, '/inputs/environment')\n"
    from .resource_usage import enabled as resource_task,wrap
    entry=(wrap(program['files']['prepare.py']) if resource_task(spec) else
           'exec(compile(' + repr(program['files']['prepare.py']) + ", __file__, 'exec'), globals())\n")
    result['prepare.py'] = (prefix+entry).encode('utf8')
    return result


def environment_identity(environment):
    wheels = sorted(({k: v for k, v in row.items() if k != 'resource_id'}
                     for row in environment['wheels']), key=lambda row: row['filename'])
    return digest(dict(image=environment['image'], wheels=wheels))


def environment_ref(program):
    return program.get('environment_sha256', program['previous_sha256'])


def failed_program(read, failure):
    from . import preparation as c
    if failure['schema_version'] == c.REVIEW:
        return read(failure['program_sha256'])
    if failure['schema_version'] == c.RECEIPT:
        request = read(failure['request_sha256'])
    elif failure.get('phase') == 'run':
        request = read(failure['details']['request_sha256'])
    else:
        raise StateStoreError('Code revision requires an actual program review or execution failure.')
    return read(request['program_sha256'])


def generation_metadata(read, spec, previous):
    from .preparation import artifact_sha256
    if previous.get('phase') == 'environment' and previous.get('passed') is True:
        return dict(environment_sha256=artifact_sha256(previous), revision=0)
    if previous.get('approved', previous.get('passed')) is not False:
        raise StateStoreError('Code revision requires a failed frozen predecessor.')
    program = failed_program(read, previous)
    if program['schema_version'] != PROGRAM or program['spec_sha256'] != artifact_sha256(spec):
        raise StateStoreError('Code revision changed its scientific specification.')
    revision = program['revision'] + 1
    if revision > spec['workspace']['max_code_revisions']:
        raise StateStoreError('Preparation code revision allowance is exhausted.')
    return dict(environment_sha256=program['environment_sha256'], revision=revision)


def model_previous(read, read_bytes, spec, previous, capability):
    """Full frozen material, identical for dispatch and context reconstruction."""
    from . import preparation as c
    if capability == 'preparation.review':
        if previous['revision']:
            return dict(previous,revision_context=model_previous(read,read_bytes,spec,
                read(previous['previous_sha256']),'preparation.generate'))
        return previous
    if previous.get('phase') == 'environment':
        return previous
    program = failed_program(read, previous)
    packet = dict(failure=previous, program=program,
                  environment=read(program['environment_sha256']))
    if previous['schema_version'] != c.REVIEW:
        request = read(previous['request_sha256'] if previous['schema_version'] == c.RECEIPT
                       else previous['details']['request_sha256'])
        # The immutable run stage carries logs even when verification failed later.
        operation_sha = previous['operation_sha256'] if previous['schema_version'] == c.RECEIPT else previous['details']['operation_sha256']
        operation = json.loads(read_bytes(operation_sha))
        logs = {}
        for name in ('stdout', 'stderr'):
            raw = read_bytes(operation['result'][name + '_sha256'])
            if len(raw) > spec['workspace']['max_log_input_bytes']:
                raise StateStoreError('Complete preparation logs exceed the frozen input bound; no truncation.')
            logs[name] = raw.decode('utf8', errors='backslashreplace')
        packet.update(request=request, operation=operation, logs=logs)
    return packet


def next_stage(read, spec, phase, record):
    order = ('acquire', 'environment', 'generate', 'review', 'run', 'verify')
    passed = record.get('approved', record.get('passed', True))
    if passed:
        return None if phase == 'verify' else order[order.index(phase) + 1]
    if phase in {'review', 'run', 'verify'}:
        try:
            generation_metadata(read, spec, record)
        except StateStoreError:
            return None
        return 'generate'
    return None


def available_chain(context, spec, dependencies):
    from .execution_state import read_skill_executions
    from .preparation import artifact_sha256
    from .preparation_selection import COLLECTION, binding_key
    view = context.store.view
    executions = read_skill_executions(view)
    read = lambda sha: view.get('research_artifacts', sha)
    phase, previous = 'acquire', '0' * 64
    # Six initial stages and at most two generate/review/run/verify revisions.
    for _ in range(6 + 4 * spec['workspace']['max_code_revisions']):
        cap = 'preparation.' + phase
        key = binding_key(spec, cap, previous)
        node_id = 'node-preparation-' + key
        if view.get(COLLECTION, node_id) is None:
            return dict(spec=spec, capability_id=cap, previous_sha256=previous,
                        dependencies=sorted(dependencies), key=key, node_id=node_id)
        matches = [row for row in executions if row['skill_invocation']['capability_id'] == cap
                   and row['skill_invocation']['inputs'] == dict(spec_sha256=artifact_sha256(spec), previous_sha256=previous)]
        if not matches or matches[-1]['skill_result']['status'] != 'completed':
            return None
        row = matches[-1]
        previous = row['skill_result']['outputs']['record_sha256']
        phase = next_stage(read, spec, phase, read(previous))
        if phase is None:
            retry=environment_timeout_recovery(view,spec,row,dependencies)
            if retry is not None:return retry
            return None
        dependencies = [row['skill_invocation']['plan_node_id']]
    return None


def environment_timeout_recovery(view,spec,row,dependencies):
    """One explicit new-installer attempt for a saved legacy environment timeout."""
    if (row['skill_invocation']['capability_id']!='preparation.environment'
            or row['skill_spec']['skill_version']!='v2'
            or row['skill_result']['outputs'].get('passed') is not False):return None
    from .stage_checkpoints import effective_skill_specs
    current=next(s for s in effective_skill_specs(view) if s['capability_id']=='preparation.environment')
    if current['skill_version']!='v3':return None
    record=view.get('research_artifacts',row['skill_result']['outputs']['record_sha256'])
    operation=json.loads(view.read_blob(view.reference('research_artifacts',record['details']['operation_sha256'])))
    if operation.get('stop_reason')!='timed_out' or operation['result']['oom_killed'] is not False:return None
    from .preparation_selection import COLLECTION,binding_key
    previous=row['skill_invocation']['inputs']['previous_sha256']
    key=digest(dict(original_key=binding_key(spec,'preparation.environment',previous),environment_skill_version='v3'))
    node_id='node-preparation-'+key
    if view.get(COLLECTION,node_id) is not None:return None
    return dict(spec=spec,capability_id='preparation.environment',previous_sha256=previous,
        dependencies=sorted(dependencies),key=key,node_id=node_id)


def unresolved_failures(view, source_ref):
    """Return exhausted failures per specification without hiding sibling obligations."""
    from .execution_state import read_skill_executions
    latest = {}
    for row in read_skill_executions(view):
        call, result = row['skill_invocation'], row['skill_result']
        if not call['capability_id'].startswith('preparation.') or result['status'] != 'completed':
            continue
        spec = view.get('research_artifacts', result['outputs']['spec_sha256'])
        if enabled(spec) and spec['source_ref'] == source_ref.as_dict():
            key=result['outputs']['spec_sha256']
            if key not in latest or call['source_state_ref']['sequence']>latest[key][1]['source_state_ref']['sequence']:
                latest[key]=(spec,call,view.get('research_artifacts',result['outputs']['record_sha256']))
    failures=set()
    for spec,call,record in latest.values():
        if record.get('approved',record.get('passed',True)):
            continue
        if next_stage(lambda sha:view.get('research_artifacts',sha),spec,
                      call['capability_id'].split('.')[1],record)!='generate':
            failures.add(call['invocation_id'])
    return failures


def validate_program_lineage(read, spec, program):
    from .preparation import artifact_sha256
    previous = read(program['previous_sha256'])
    metadata = generation_metadata(read, spec, previous)
    if any(program[k] != v for k, v in metadata.items()):
        raise StateStoreError('Preparation revision differs from its failed predecessor.')
    if metadata['revision']:
        old = failed_program(read, previous)
        while True:
            if files(program['files']) == old['files']:
                raise StateStoreError('Code revision repeated an earlier program unchanged.')
            if not old['revision']:
                break
            old = failed_program(read, read(old['previous_sha256']))
    environment = read(program['environment_sha256'])
    if environment.get('phase') != 'environment' or not environment['passed'] or environment['spec_sha256'] != artifact_sha256(spec):
        raise StateStoreError('Preparation program changed its frozen environment.')


def logs(workspace, operation_root, operation):
    refs = []
    for name in ('stdout', 'stderr'):
        raw = (operation_root / (name + '.log')).read_bytes()
        if hashlib.sha256(raw).hexdigest() != operation['result'][name + '_sha256']:
            raise StateStoreError('Preparation log bytes differ from the collected operation.')
        refs.append(workspace.write_bytes(raw, suffix='experiment')['sha256'])
    return refs
