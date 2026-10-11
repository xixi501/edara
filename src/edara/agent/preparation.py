"""Source-bound preparation contracts; execution is never evidence by itself."""
from copy import deepcopy
import re
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, digest
from .resources import exact, string, strings
from .container_execution import relative_file

SPEC = 'edara.preparation-spec/v1'
REQUEST = 'edara.preparation-execution-request/v1'
RECEIPT = 'edara.preparation-receipt/v1'
PROGRAM = 'edara.preparation-program/v1'
REVIEW = 'edara.preparation-review/v1'
RULES = {'sha256', 'json_equals', 'json_count', 'json_unique', 'json_range'}


def artifact_sha256(value):
    """Content identity uses the registered artifact encoding, not state JSON."""
    import hashlib
    from .contracts import canonical_json_bytes
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()

def sha(value, field):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise StateStoreError(field + ' must be a SHA256.')
    return value


def positive(value, field, *, zero=False):
    if type(value) is not int or value < (0 if zero else 1):
        raise StateStoreError(field + ' must be an explicit bounded integer.')
    return value


def acceptance_rule(rule, output_paths):
    exact(rule, {'rule_id','path','kind','pointer','expected'}, 'acceptance rule')
    string(rule['rule_id'], 'acceptance.rule_id')
    if rule['path'] not in output_paths or rule['kind'] not in RULES:
        raise StateStoreError('Acceptance rule is not bound to a registered output check.')
    if not isinstance(rule['pointer'], list) or any(type(v) not in (str,int) for v in rule['pointer']):
        raise StateStoreError('Acceptance JSON pointer must be an explicit path.')
    if rule['kind']=='sha256': sha(rule['expected'],'acceptance.expected')
    if rule['kind']=='json_count': positive(rule['expected'],'acceptance.expected',zero=True)
    if rule['kind']=='json_unique' and rule['expected'] is not True:
        raise StateStoreError('Uniqueness must be explicit.')
    if rule['kind']=='json_range':
        bounds=rule['expected']
        if not isinstance(bounds,list) or len(bounds)!=2 or any(type(v) not in (int,float) for v in bounds) or not -float('inf')<bounds[0]<=bounds[1]<float('inf'):
            raise StateStoreError('Range check requires finite ordered bounds.')


def requirement(value):
    exact(value, {'requirement_id', 'description', 'scientific_rules', 'inputs', 'environment',
        'outputs', 'acceptance', 'required_before', 'randomness', 'visibility', 'resources'}, 'preparation requirement')
    for k in ('requirement_id', 'description', 'scientific_rules'):
        string(value[k], 'requirement.' + k)
    if value['required_before'] not in {'experiment_design', 'analysis', 'collection'}:
        raise StateStoreError('Preparation stage must be explicit.')
    if value['visibility'] not in {'authors_only', 'reviewers_only', 'subject_visible'}:
        raise StateStoreError('Preparation visibility must be explicit.')
    strings(value['resources'], None, 'requirement.resources')
    r=value['randomness']
    exact(r, {'mode', 'seeds', 'repetitions'}, 'preparation randomness')
    if r['mode'] not in {'deterministic', 'seeded'} or not isinstance(r['seeds'], list):
        raise StateStoreError('Preparation randomness is undefined.')
    positive(r['repetitions'], 'randomness.repetitions')
    if r['mode']=='deterministic' and (r['seeds'] or r['repetitions']!=1):
        raise StateStoreError('Deterministic preparation requires seeds=[] and repetitions=1.')
    if r['mode']=='seeded' and (not r['seeds'] or any(type(s) is not int for s in r['seeds'])):
        raise StateStoreError('Seeded preparation requires explicit integer seeds.')
    if not isinstance(value['inputs'], list) or not isinstance(value['outputs'], list) or not value['outputs']:
        raise StateStoreError('Preparation inputs/outputs must be declared.')
    for item in value['inputs']:
        exact(item, {'path', 'resource_id', 'sha256', 'size_bytes'}, 'preparation input')
        relative_file(item['path']);string(item['resource_id'], 'input.resource_id')
        sha(item['sha256'], 'input.sha256');positive(item['size_bytes'], 'input.size_bytes', zero=True)
    for item in value['outputs']:
        exact(item, {'path', 'format', 'max_bytes'}, 'preparation output')
        relative_file(item['path']);positive(item['max_bytes'], 'output.max_bytes')
        if item['format'] not in {'json', 'text', 'binary'}:
            raise StateStoreError('Unsupported output format; request a registered adapter.')
    for name in ('inputs', 'outputs'):
        if len({i['path'] for i in value[name]}) != len(value[name]):
            raise StateStoreError('Preparation contains duplicate file paths.')
    environment=value['environment']
    exact(environment, {'resource_id', 'image', 'wheels', 'cpus', 'memory_bytes', 'pids_limit', 'timeout_seconds'}, 'environment')
    string(environment['resource_id'], 'environment.resource_id')
    if not isinstance(environment['image'], str) or re.fullmatch(r'(?:[\w./:-]+@)?sha256:[0-9a-f]{64}', environment['image']) is None:
        raise StateStoreError('Preparation environment requires a pinned image.')
    for name in ('memory_bytes','pids_limit','timeout_seconds'):
        positive(environment[name], 'environment.'+name)
    if type(environment['cpus']) not in (int,float) or not 0 < environment['cpus'] < float('inf'):
        raise StateStoreError('CPU limit must be explicit.')
    if not isinstance(environment['wheels'], list):
        raise StateStoreError('Wheels must be a complete pinned set.')
    for wheel in environment['wheels']:
        exact(wheel, {'name', 'version', 'filename', 'resource_id', 'sha256', 'size_bytes'}, 'wheel')
        for k in ('name', 'version', 'resource_id'): string(wheel[k], 'wheel.'+k)
        relative_file(wheel['filename']);sha(wheel['sha256'], 'wheel.sha256')
        positive(wheel['size_bytes'], 'wheel.size_bytes')
        if not wheel['filename'].endswith('.whl'):
            raise StateStoreError('Only pinned binary wheels are supported; source builds require an environment request.')
    rules=value['acceptance']
    if not isinstance(rules,list) or not rules:
        raise StateStoreError('Preparation must declare independent acceptance checks.')
    for rule in rules:
        acceptance_rule(rule, {i['path'] for i in value['outputs']})
    if len({r['rule_id'] for r in rules}) != len(rules):
        raise StateStoreError('Acceptance check identities must be unique.')
    return deepcopy(value)



def acceptance_diagnostics(declared):
    """Read-only rule diagnostics for a saved, unvalidated author candidate."""
    errors, notes = [], []
    if not isinstance(declared, list):
        return dict(errors=errors, notes=notes)
    for i, row in enumerate(declared):
        if not isinstance(row, dict) or not isinstance(row.get('acceptance'), list):
            continue
        outputs = row.get('outputs')
        paths = [r.get('path') for r in outputs if isinstance(r, dict)] if isinstance(outputs, list) else []
        for j, rule in enumerate(row['acceptance']):
            path = f'preparation_requirements[{i}].acceptance[{j}]'
            try:
                acceptance_rule(rule, paths)
            except StateStoreError as error:
                errors.append(dict(path=path, message=str(error)))
            if isinstance(rule, dict) and isinstance(rule.get('pointer'), list) and '*' in rule['pointer']:
                notes.append(dict(path=path+'.pointer', message=
                    'Every string is a literal object key. "*" does not select or map array elements; '
                    'an array requires an explicit integer index. Author a supported path and output '
                    'layout while retaining the independent scientific acceptance condition.'))
    return dict(errors=errors, notes=notes)


def validate_spec(value):
    from . import preparation_workspace as workspace
    fields={'schema_version','spec_id','source_ref','requirement','resource_refs','created_at'}
    if value.get('schema_version')==workspace.SPEC:
        fields.add('workspace');workspace.validate_config(value.get('workspace'))
    exact(value, fields, 'PreparationSpec')
    if value['schema_version'] not in {SPEC,workspace.SPEC}: raise StateStoreError('Unsupported preparation spec.')
    ObjectRef.parse(value['source_ref']);requirement(value['requirement'])
    if not isinstance(value['resource_refs'],dict): raise StateStoreError('Preparation resource bindings missing.')
    for ref in value['resource_refs'].values(): ObjectRef.parse(ref)
    body={k:v for k,v in value.items() if k not in {'spec_id','created_at'}}
    if value['spec_id']!='preparation-'+digest(body): raise StateStoreError('Preparation identity mismatch.')
    return value


def build_spec(source_ref, declared, resource_refs, *, created_at, workspace=None):
    body=dict(schema_version=SPEC,source_ref=source_ref.as_dict(),requirement=requirement(declared),resource_refs=resource_refs)
    if workspace is not None:
        from .preparation_workspace import SPEC as version,validate_config
        body.update(schema_version=version,workspace=validate_config(workspace))
    return validate_spec(dict(body,spec_id='preparation-'+digest(body),created_at=created_at))


def validate_program(value):
    from . import preparation_workspace as workspace
    fields={'schema_version','spec_sha256','previous_sha256','files','model_receipt_sha256'}
    if value.get('schema_version')==workspace.PROGRAM:
        fields|={'environment_sha256','revision'}
    exact(value, fields, 'PreparationProgram')
    if value['schema_version'] not in {PROGRAM,workspace.PROGRAM}: raise StateStoreError('Unsupported preparation program.')
    sha(value['previous_sha256'],'program.previous');sha(value['spec_sha256'],'program.spec');sha(value['model_receipt_sha256'],'program.model_receipt')
    if value['schema_version']==workspace.PROGRAM:
        sha(value['environment_sha256'],'program.environment')
        if type(value['revision']) is not int or not 0<=value['revision']<=workspace.configuration()['max_code_revisions']:
            raise StateStoreError('Preparation program revision is outside its frozen limit.')
        workspace.files(value['files'])
        return value
    if not isinstance(value['files'],dict) or set(value['files'])!={'prepare.py'}:
        raise StateStoreError('Preparation program requires the fixed prepare.py interface.')
    string(value['files']['prepare.py'],'program.prepare.py')
    return value


def validate_review(value):
    exact(value, {'schema_version','spec_sha256','program_sha256','approved','issues','model_receipt_sha256'}, 'PreparationReview')
    if value['schema_version']!=REVIEW or type(value['approved']) is not bool:
        raise StateStoreError('Invalid preparation review.')
    for k in ('spec_sha256','program_sha256','model_receipt_sha256'): sha(value[k],'review.'+k)
    strings(value['issues'],None,'review.issues')
    if value['approved'] and value['issues']: raise StateStoreError('Open preparation issues block execution.')
    return value


def validate_execution_request(value):
    exact(value, {'schema_version','spec_sha256','program_sha256','review_sha256','input_files',
        'environment','resource_refs','invocation','limits'}, 'PreparationExecutionRequest')
    from .preparation_workspace import REQUEST as request_v2
    if value['schema_version'] not in {REQUEST,request_v2}: raise StateStoreError('Unsupported preparation execution.')
    for k in ('spec_sha256','program_sha256','review_sha256'): sha(value[k],'execution.'+k)
    from .skill_contracts import validate_skill_invocation
    from .preparation_authority import specs
    spec=next(s for s in specs(version='v2' if value['schema_version']==request_v2 else 'v1') if s['capability_id']=='preparation.run')
    validate_skill_invocation(value['invocation'],skill_spec=spec)
    if value['invocation']['capability_id']!='preparation.run':
        raise StateStoreError('Preparation execution requires its native invocation.')
    if value['invocation']['inputs']['spec_sha256']!=value['spec_sha256']:
        raise StateStoreError('Preparation invocation uses another specification.')
    if not isinstance(value['resource_refs'],dict): raise StateStoreError('Execution resource references missing.')
    for ref in value['resource_refs'].values(): ObjectRef.parse(ref)
    exact(value['limits'], {'max_cost_microusd','max_output_bytes'}, 'preparation limits')
    for k in value['limits']: positive(value['limits'][k],'limits.'+k,zero=k=='max_cost_microusd')
    return value


def validate_receipt(value):
    exact(value, {'schema_version','spec_sha256','request_sha256','operation_sha256','files',
        'checks','passed','consumption','created_at'}, 'PreparationReceipt')
    if value['schema_version']!=RECEIPT or type(value['passed']) is not bool:
        raise StateStoreError('Invalid preparation receipt.')
    for k in ('spec_sha256','request_sha256','operation_sha256'): sha(value[k],'receipt.'+k)
    if not isinstance(value['files'],list) or not isinstance(value['checks'],list) or not value['checks']:
        raise StateStoreError('Preparation receipt lacks actual validation.')
    for item in value['files']:
        exact(item, {'path','sha256','size_bytes'}, 'receipt file')
        relative_file(item['path']);sha(item['sha256'],'file.sha256');positive(item['size_bytes'],'file.size',zero=True)
    for check in value['checks']:
        exact(check, {'rule_id','passed','detail'}, 'receipt check')
        if type(check['passed']) is not bool: raise StateStoreError('Check result must be boolean.')
        string(check['rule_id'],'check.rule_id');string(check['detail'],'check.detail')
    if value['passed'] != all(c['passed'] for c in value['checks']):
        raise StateStoreError('Preparation receipt disagrees with its checks.')
    return value


VALIDATORS={SPEC:validate_spec,PROGRAM:validate_program,REVIEW:validate_review,
            REQUEST:validate_execution_request,RECEIPT:validate_receipt}
from . import preparation_workspace as _workspace
VALIDATORS.update({_workspace.SPEC:validate_spec,_workspace.PROGRAM:validate_program,
                   _workspace.REQUEST:validate_execution_request})


def validate_resource_effect(view, batch, update, record):
    from .preparation_resources import validate_transition
    validate_transition(view, batch, update, record)


def requirement_contract():
    """Shared author-facing contract for exactly the fields validated above."""
    return dict(type='array',empty='Return [] explicitly only when no precomputed materials are required.',
        items=dict(requirement_id='Stable identifier for the scientific requirement.',description='Why this material is required.',
            scientific_rules='Complete algorithm, encoding, units, aggregation, missing handling and interpretation. No undefined choices.',
            inputs=[dict(path='Portable input filename',resource_id='Declared data resource ID',sha256='Exact input SHA256',size_bytes='Integer bytes')],
            environment=dict(resource_id='Authorized environment ID',image='Approved image pinned by sha256 digest',
                wheels=[dict(name='Package',version='Exact version',filename='Binary .whl filename',resource_id='Authorized source ID',sha256='Exact wheel SHA256',size_bytes='Exact integer bytes')],
                cpus='Positive number',memory_bytes='Positive integer',pids_limit='Positive integer',timeout_seconds='Positive integer'),
            outputs=[dict(path='Portable output filename',format='json|text|binary',max_bytes='Positive integer')],
            acceptance=[dict(rule_id='Stable check ID',path='Declared output filename',kind='sha256|json_equals|json_count|json_unique|json_range',
                pointer='Literal JSON path of string object keys or integer array indices; [] means root. No wildcard, projection, or array mapping.',
                expected='For sha256: an independently known literal 64-character lowercase hex digest; no future-assignment placeholder. For json_equals: an independent literal reference. For json_count: an integer. For json_unique: true. For json_range: [minimum,maximum]. Output file hashes are recorded automatically in the execution receipt; that provenance record does not establish correctness. Do not invent a digest, use the same generated program to produce its own reference, or replace an independent condition with a self-reported success flag. Preserve the scientific acceptance obligation using supported checks; request a missing independent reference or adapter when needed.')],
            required_before='experiment_design|analysis|collection',
            randomness=dict(mode='deterministic|seeded',seeds='Explicit integer array; empty only for deterministic.',repetitions='Positive integer; deterministic requires 1.'),
            visibility='authors_only|reviewers_only|subject_visible',resources='Explicit resource ID array. Unknown resources require a resource request, not fabricated availability.'))

STAGE_RECORD = 'edara.preparation-stage/v1'


def validate_stage(value):
    exact(value, {'schema_version','phase','spec_sha256','previous_sha256','details','passed','created_at'}, 'PreparationStage')
    if value['schema_version']!=STAGE_RECORD or value['phase'] not in {'acquire','environment','run'} or type(value['passed']) is not bool:
        raise StateStoreError('Invalid preparation stage.')
    sha(value['spec_sha256'],'stage.spec');sha(value['previous_sha256'],'stage.previous')
    if not isinstance(value['details'],dict): raise StateStoreError('Preparation stage requires frozen details.')
    return value


VALIDATORS[STAGE_RECORD]=validate_stage

def requirements(values, *, experiment=False):
    if not isinstance(values,list):
        raise StateStoreError('preparation_requirements must explicitly be an array.')
    result=[requirement(row) for row in values]
    if len({row['requirement_id'] for row in result})!=len(result):
        raise StateStoreError('preparation_requirements contains duplicate identities.')
    if experiment and any(row['required_before']!='collection' for row in result):
        raise StateStoreError('An experiment cannot introduce inputs needed before its own design. Revise the method to declare those prerequisites.')
    return result
