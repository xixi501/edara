"""Frozen authority and artifact contracts for native resource discovery."""
from copy import deepcopy
import json

from .contracts import canonical_json_bytes
from .resources import exact, string
from .store_v2 import ObjectCodec, ObjectRef, StateStoreError
from .preparation import artifact_sha256, requirement
from .skill_contracts import build_skill_spec

CONFIG = 'edara.resource-discovery-config/v1'
RECORD = 'edara.resource-discovery-record/v1'
REQUIREMENT = 'edara.resource-preparation-requirement/v1'
COMPLETION = 'edara.resource-preparation-completion/v1'
TARGET = 'resource-preparation'
REQUEST = 'edara.resource-discovery-request/v1'
SELECTION = 'edara.resource-discovery-selection/v1'
PHASES = ('plan', 'search', 'inspect', 'select', 'resolve', 'acquire', 'prepare')
CAPABILITIES = tuple('resource.' + phase for phase in PHASES)
MODEL_PHASES = {'plan', 'select', 'prepare'}
HF_HOSTS = ('huggingface.co', 'cas-bridge.xethub.hf.co',
            'cas-server.xethub.hf.co', 'cas-server.xethub-eu.hf.co',
            'transfer.xethub.hf.co', 'transfer.xethub-eu.hf.co',
            'us.aws.cdn.hf.co', 'us.gcp.cdn.hf.co',
            'cdn-lfs.huggingface.co', 'cdn-lfs-us-1.hf.co', 'cdn-lfs-eu-1.hf.co')
HOSTS = {'github': ('api.github.com', 'raw.githubusercontent.com'),
         'huggingface': HF_HOSTS, 'pypi': ('pypi.org', 'files.pythonhosted.org')}


def configuration(*, sources=('github', 'huggingface')):
    return dict(schema_version=CONFIG, sources=list(sources),
        allowed_hosts={k:list(v) for k,v in HOSTS.items()},
        max_file_bytes=256*1024*1024, max_download_bytes=1024**3,
        max_network_requests=400, max_search_results=8, max_inspections=6,
        max_rounds=3, max_resolution_rounds=100, max_packages=64,
        metadata_max_bytes=16*1024*1024, max_redirects=5,
        purpose='Public data and binary Python dependencies for independently checked preparation.',
        formats=['csv','tsv','json','jsonl','parquet','txt'],
        public_only=True)


def validate_config(value):
    exact(value, set(configuration()), 'Resource discovery configuration')
    if value['schema_version']!=CONFIG or value['public_only'] is not True:
        raise StateStoreError('Resource discovery requires public source authority v1.')
    if (not isinstance(value['sources'],list) or not value['sources']
            or len(set(value['sources']))!=len(value['sources'])
            or not set(value['sources'])<={'github','huggingface'}):
        raise StateStoreError('Unsupported resource discovery source.')
    if value['allowed_hosts']!={k:list(v) for k,v in HOSTS.items()}:
        raise StateStoreError('Discovery host authority differs from the registered adapters.')
    for key in ('max_file_bytes','max_download_bytes','max_network_requests','max_search_results',
                'max_inspections','max_rounds','max_resolution_rounds','max_packages',
                'metadata_max_bytes','max_redirects'):
        if type(value[key]) is not int or value[key]<1:
            raise StateStoreError('Discovery limits must be positive integers.')
    if value['max_file_bytes']>value['max_download_bytes']:
        raise StateStoreError('Single-file discovery limit exceeds the task allocation.')
    if (not isinstance(value['formats'],list) or not value['formats']
            or not set(value['formats'])<=set(configuration()['formats'])):
        raise StateStoreError('Unsupported discovery data formats.')
    string(value['purpose'],'discovery purpose')
    return value


def effective(view):
    root=view.get('task','root')
    if root is None:return None
    try:config=json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    except (ValueError,UnicodeError):return None
    value=config.get('resource_discovery')
    return None if value is None else validate_config(value)


def specs(*, model_version='v1'):
    if model_version not in {'v1','v2'}:
        raise StateStoreError('Unknown resource author input version.')
    result=[]
    for phase in PHASES:
        permissions=['filesystem_read','filesystem_write']
        if phase in MODEL_PHASES:permissions.append('model_calls')
        if phase in {'search','inspect','resolve','acquire'}:permissions.append('network')
        if phase=='resolve':permissions.append('external_execution')
        result.append(build_skill_spec(skill_id='skill.resource.'+phase,
            skill_version=('v4' if model_version=='v2' and phase=='inspect' else
                'v3' if model_version=='v2' and phase=='select' else
                model_version if phase in MODEL_PHASES else 'v1'),
            capability_id='resource.'+phase,
            input_schema={'request_sha256':'sha256'},
            output_schema={'record_sha256':'sha256','passed':'boolean'},
            required_permissions=permissions,evidence_requirement='independent_evaluator',
            failure_classes=['gate_rejected','harness_failure','plan_error'],
            idempotency='content_hash',compensation_action=None))
    return result


def validate_record(value):
    exact(value, {'schema_version','phase','request_sha256','payload','passed',
                  'model_receipt_sha256','artifacts','created_at'},'Discovery record')
    if value['schema_version']!=RECORD or value['phase'] not in PHASES:
        raise StateStoreError('Unknown discovery record.')
    from .preparation import sha
    sha(value['request_sha256'],'discovery request')
    if value['model_receipt_sha256'] is not None:sha(value['model_receipt_sha256'],'discovery receipt')
    if (value['phase'] in MODEL_PHASES)!=(value['model_receipt_sha256'] is not None):
        raise StateStoreError('Discovery author output requires its actual model receipt.')
    if type(value['passed']) is not bool or not isinstance(value['payload'],dict):
        raise StateStoreError('Discovery record has invalid result.')
    if not isinstance(value['artifacts'],list):raise StateStoreError('Discovery artifacts must be explicit.')
    for item in value['artifacts']:sha(item,'discovery artifact')
    string(value['created_at'],'discovery timestamp')
    return value


def validate_requirement(value):
    exact(value,{'schema_version','request_sha256','acquisition_sha256','model_receipt_sha256',
                 'preparation_requirements'},'Resource preparation requirement')
    if value['schema_version']!=REQUIREMENT:raise StateStoreError('Unknown resource requirement.')
    from .preparation import sha
    for key in ('request_sha256','acquisition_sha256','model_receipt_sha256'):sha(value[key],key)
    if not isinstance(value['preparation_requirements'],list) or len(value['preparation_requirements'])!=1:
        raise StateStoreError('Resource preparation has exactly one source-bound requirement.')
    requirement(value['preparation_requirements'][0])
    return value


def validate_completion(value):
    exact(value,{'schema_version','source_state_ref','requirement_ref','receipt_ref','verdict'},'Resource completion')
    from .store_v2 import StateRef
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['requirement_ref']);ObjectRef.parse(value['receipt_ref'])
    if value['schema_version']!=COMPLETION or value['verdict']!='resource_preparation_verified':
        raise StateStoreError('Resource completion is an engineering verdict only.')
    return value


CODECS=(ObjectCodec('research_artifact',RECORD,validate_record,'artifact_json'),
        ObjectCodec('research_artifact',REQUIREMENT,validate_requirement,'artifact_json'),
        ObjectCodec('completion',COMPLETION,validate_completion,'artifact_json'))


def validate_request(value):
    from .preparation import sha
    exact(value, {'schema_version','phase','round','task_ref','config_ref','history'}, 'Discovery request')
    if value['schema_version']!=REQUEST or value['phase'] not in PHASES or type(value['round']) is not int or value['round']<1:
        raise StateStoreError('Invalid resource request version or phase.')
    ObjectRef.parse(value['task_ref']);ObjectRef.parse(value['config_ref'])
    if not isinstance(value['history'],list):raise StateStoreError('Resource history must be explicit.')
    for item in value['history']:sha(item,'resource history')
    return value


def validate_selection(value):
    from .store_v2 import StateRef
    exact(value,{'schema_version','source_state_ref','turn_ref','request','dependencies','research_intent'},'Resource selection')
    if value['schema_version']!=SELECTION:raise StateStoreError('Invalid resource selection version.')
    StateRef.parse(value['source_state_ref']);ObjectRef.parse(value['turn_ref'])
    validate_request(value['request'])
    return value


VALIDATORS={RECORD:validate_record,REQUIREMENT:validate_requirement,REQUEST:validate_request,SELECTION:validate_selection}
