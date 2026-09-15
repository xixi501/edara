"""Explicit, credential-free configuration for the native Agent entry point."""
from __future__ import annotations
import copy
import json
from pathlib import Path
from .model_budget_state import AUTHORIZATION_SCHEMA, validate_model_authorization
from .provider_failure import RESEARCH_REVIEWER_IDENTITY
from .run_control import CONFIG_SCHEMA
from .store_v2 import StateStoreError

SCHEMA = 'edara.agent-runtime-config/v5'
JOINT_SCHEMA = 'edara.agent-runtime-config/v6'
CONTAINER_CODING_SCHEMA = 'edara.agent-runtime-config/v7'
GROUPED_SCHEMA = 'edara.agent-runtime-config/v8'
REPAIRABLE_SCHEMA = 'edara.agent-runtime-config/v9'
SEPARATED_SCHEMA = 'edara.agent-runtime-config/v10'
PAPER_SCHEMA = 'edara.agent-runtime-config/v11'
CODING_SCHEMAS = {CONTAINER_CODING_SCHEMA, GROUPED_SCHEMA, REPAIRABLE_SCHEMA,
                  SEPARATED_SCHEMA, PAPER_SCHEMA}
JOINT_SCHEMAS = {JOINT_SCHEMA, *CODING_SCHEMAS}
PAPER_RUNTIME_SCHEMA = 'edara.paper-runtime-config/v1'
PREVIOUS_SCHEMAS = {'edara.agent-runtime-config/v3', 'edara.agent-runtime-config/v4'}
ROLES = ('policy', 'proposer', 'scientific_reviewer')


def template(target, *, joint_review=False, coding_container=False, grouped_measurements=False,
             repairable_measurements=False, separated_qualification=False,
             continuous_research=False, paper_phase=False):
    if continuous_research and (not separated_qualification or target != 'exploratory-experiment'):
        raise StateStoreError('Continuous research requires separated exploratory qualification.')
    if paper_phase and not continuous_research:
        raise StateStoreError('The paper phase requires continuous research.')
    if separated_qualification and not repairable_measurements:
        raise StateStoreError('Separate collection qualification requires repairable measurements.')
    if repairable_measurements and not grouped_measurements:
        raise StateStoreError('Repairable measurements require grouped measurements.')
    if grouped_measurements and not coding_container:
        raise StateStoreError('Grouped measurements require container coding.')
    if coding_container and not joint_review:
        raise StateStoreError('Container coding requires joint exploration.')
    if target not in {'evidence-prefix', 'proposal-prefix', 'exploratory-experiment'}:
        raise StateStoreError('Unknown native task target.')
    # Real W11 observations showed that the original profile could exhaust its
    # non-monetary envelope before the first independent atom review.  Keep a
    # generous bounded envelope; the separately persisted campaign ledger is
    # still the authority for paid-call spending.
    multiplier = 4 if target == 'evidence-prefix' else 8
    role_limits = dict(max_calls=72*multiplier, max_input_tokens=900000*multiplier,
        max_output_tokens=300000*multiplier, request_input_token_bound=120000,
        request_output_token_bound=32768)
    roles = {}
    for role in ROLES:
        reviewer = role == 'scientific_reviewer'
        identity = dict(RESEARCH_REVIEWER_IDENTITY) if reviewer else dict(
            adapter_id='openai-compatible-'+role+'-v1', model_id='deepseek-v4-flash',
            provider_endpoint_id='deepseek-official')
        roles[role] = dict(identity=identity, base_url='https://open.bigmodel.cn/api/paas/v4' if reviewer else 'https://api.deepseek.com',
            api_key_env='GLM_API_KEY' if reviewer else 'DEEPSEEK_API_KEY', limits=dict(role_limits),
            parameters=dict(max_tokens=32768, temperature=0, json_mode=True, request_options={}, response_format_json=True))
    result = dict(schema_version=SCHEMA,
        control=dict(schema_version=CONFIG_SCHEMA, target=target, limits=dict(max_steps=96*multiplier,
            max_executor_calls=88*multiplier, max_network_requests=120*multiplier, max_download_bytes=4294967296*multiplier)),
        hard_budget=dict(max_model_calls=72*multiplier, max_input_tokens=900000*multiplier,
            max_output_tokens=300000*multiplier, max_plan_nodes=300*multiplier,
            max_plan_deltas=192*multiplier, max_cost_microusd=0),
        roles=roles, network=dict(mode='strict', proxy=dict(mode='direct'), pdf_max_bytes=536870912),
        literature_sources=['arxiv','openalex'],
        memory=dict(mode='hybrid', model_root=None, resource_manifest_sha256=None),
        parser=dict(artifacts_path=None, resource_manifest_sha256=None, version='2.113.0'),
        experiment=dict(codex_executable='codex', codex_model='gpt-5.6-luna',
            codex_reasoning_effort='medium', python_executable=None,
            coding_timeout_seconds=3600, run_timeout_seconds=86400,
            resource_root=None, local_catalog={}, max_asset_bytes=4294967296),
        research=dict(intent='Produce the first independently accepted minimal research design.',
            constraints=['Stay within the captured topic and frozen permissions.'],
            uncertainties=['Scientific feasibility requires independent review.']), billing_policy=None, campaign=None)
    if joint_review:
        if target != 'exploratory-experiment':
            raise StateStoreError('Joint experimental design is limited to the exploration entry.')
        result['schema_version'] = SEPARATED_SCHEMA if separated_qualification else REPAIRABLE_SCHEMA if repairable_measurements else GROUPED_SCHEMA if grouped_measurements else CONTAINER_CODING_SCHEMA if coding_container else JOINT_SCHEMA
        result['exploration'] = dict(resource_summary=None, container=None, coding=None)
        if continuous_research:
            from .research_cycle import CONFIG_SCHEMA as RESEARCH_CYCLE_SCHEMA
            result['research_cycle'] = dict(schema_version=RESEARCH_CYCLE_SCHEMA, completion='policy_stop')
        if paper_phase:
            result['schema_version'] = PAPER_SCHEMA
            result['paper'] = dict(schema_version=PAPER_RUNTIME_SCHEMA, language='en',
                tectonic_executable=None, max_revision_rounds=1)
    return result


def model_authorization(config):
    from edara.llm.budget import policy_sha256
    priced = config['billing_policy'] is not None
    return validate_model_authorization(dict(schema_version=AUTHORIZATION_SCHEMA,
        billing_policy_sha256=policy_sha256(config['billing_policy']) if priced else None,
        roles={role:dict(identity=value['identity'], base_url=value['base_url'],
            billing_mode='priced' if priced else 'unpriced_authorized', **value['limits'])
            for role,value in config['roles'].items()}))


def validate_config(value, *, target=None):
    from edara.agent.model_transport import PARAMETERS
    from edara.network_policy import load_network_policy
    from edara.llm.budget import validate_budget_policy
    fields = set(template('evidence-prefix'))
    if isinstance(value, dict) and 'research_cycle' in value:
        from .research_cycle import validate_cycle_config
        validate_cycle_config(value['research_cycle'])
        if (value.get('schema_version') not in {SEPARATED_SCHEMA, PAPER_SCHEMA}
                or value.get('control', {}).get('target') != 'exploratory-experiment'):
            raise StateStoreError('Continuous research requires separated exploratory qualification.')
        fields.add('research_cycle')
    if isinstance(value, dict) and value.get('schema_version') == PAPER_SCHEMA:
        if 'research_cycle' not in value:
            raise StateStoreError('Paper runtime requires its continuous research contract.')
        setting = value.get('paper')
        if (not isinstance(setting, dict) or set(setting) != {
                'schema_version', 'language', 'tectonic_executable', 'max_revision_rounds'}
                or setting.get('schema_version') != PAPER_RUNTIME_SCHEMA
                or setting.get('language') != 'en'
                or not isinstance(setting.get('tectonic_executable'), str)
                or not setting.get('tectonic_executable')
                or type(setting.get('max_revision_rounds')) is not int
                or setting.get('max_revision_rounds') != 1):
            raise StateStoreError('Paper runtime configuration is incomplete.')
        fields.add('paper')
    if isinstance(value, dict) and 'model_call_recovery' in value:
        from .model_recovery import validate_policy
        validate_policy(value['model_call_recovery'])
        fields.add('model_call_recovery')
    if isinstance(value,dict) and 'response_model_exception' in value:
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        if (value['schema_version'] not in CODING_SCHEMAS
                or value['response_model_exception'] != RESPONSE_MODEL_EXCEPTION
                or value.get('campaign') is None):
            raise StateStoreError('Temporary model response exception requires its exact authorized campaign configuration.')
        fields.add('response_model_exception')
    if isinstance(value, dict) and 'subject_api' in value:
        from .subject_api import validate_subject_runtime_config
        validate_subject_runtime_config(value['subject_api'])
        fields.add('subject_api')
    if isinstance(value, dict) and value.get('schema_version') in JOINT_SCHEMAS:
        fields.add('exploration')
    if isinstance(value,dict) and value.get('schema_version') in PREVIOUS_SCHEMAS:
        fields.remove('literature_sources')
        if value.get('schema_version') == 'edara.agent-runtime-config/v4':
            fields.add('literature_sources')
        fields.remove('experiment')
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] not in {SCHEMA,*JOINT_SCHEMAS,*PREVIOUS_SCHEMAS}:
        raise StateStoreError('Native runtime configuration fields or schema differ.')
    config = copy.deepcopy(value)
    sources = config.get('literature_sources',['arxiv','openalex'])
    if not isinstance(sources,list) or not sources or any(s not in {'arxiv','openalex'} for s in sources) or len(set(sources))!=len(sources):
        raise StateStoreError('Literature sources must be an explicit nonempty provider subset.')
    frozen_target = config['control']['target']
    if target is not None and target != frozen_target:
        raise StateStoreError('CLI target differs from the frozen configuration.')
    defaults = template(frozen_target)
    control = config['control']
    if (set(control) != set(defaults['control']) or control['schema_version'] != CONFIG_SCHEMA
            or set(control['limits']) != set(defaults['control']['limits'])
            or set(config['hard_budget']) != set(defaults['hard_budget'])):
        raise StateStoreError('Native runtime resource limits are incomplete.')
    for group, ceilings in ((control['limits'], defaults['control']['limits']), (config['hard_budget'], defaults['hard_budget'])):
        for key, amount in group.items():
            if type(amount) is not int or amount < 0 or (key != 'max_cost_microusd' and amount > ceilings[key]):
                raise StateStoreError('Runtime limits exceed the approved target profile.')
    if control['limits']['max_steps'] == 0 or config['hard_budget']['max_plan_nodes'] == 0:
        raise StateStoreError('Runtime requires a nonempty bounded plan.')
    if set(config['roles']) != set(ROLES):
        raise StateStoreError('Runtime requires the three explicit research roles.')
    for role in ROLES:
        item = config['roles'][role]
        if set(item) != set(defaults['roles'][role]) or set(item['parameters']) != PARAMETERS:
            raise StateStoreError('Model role configuration is incomplete.')
        if item['api_key_env'] != defaults['roles'][role]['api_key_env']:
            raise StateStoreError('Runtime credential names differ from the authorized role names.')
        params = item['parameters']
        if (type(params['max_tokens']) is not int or not 0 < params['max_tokens'] <= item['limits']['request_output_token_bound']
                or params['json_mode'] is not True or type(params['response_format_json']) is not bool
                or not isinstance(params['request_options'],dict)):
            raise StateStoreError('Runtime model request parameters are invalid.')
    if set(config['network']) != {'mode','proxy','pdf_max_bytes'} or not 0 < config['network']['pdf_max_bytes'] <= 536870912:
        raise StateStoreError('Runtime network configuration is invalid.')
    load_network_policy(config)
    if set(config['memory']) != {'mode','model_root','resource_manifest_sha256'} or config['memory']['mode'] not in {'hybrid','lexical_baseline'}:
        raise StateStoreError('Runtime memory configuration is invalid.')
    if set(config['parser']) != {'artifacts_path','resource_manifest_sha256','version'} or config['parser']['version'] != '2.113.0':
        raise StateStoreError('Runtime parser differs from the frozen version.')
    if config['schema_version'] in {SCHEMA, *JOINT_SCHEMAS}:
        experiment = config['experiment']
        if (not isinstance(experiment,dict) or set(experiment) != set(defaults['experiment'])
                or experiment['codex_model'] != 'gpt-5.6-luna'
                or experiment['codex_reasoning_effort'] != 'medium'
                or not isinstance(experiment['codex_executable'],str) or not experiment['codex_executable']
                or experiment['python_executable'] is not None and not isinstance(experiment['python_executable'],str)
                or experiment['resource_root'] is not None and not isinstance(experiment['resource_root'],str)
                or not isinstance(experiment['local_catalog'],dict)
                or any(not isinstance(k,str) or not isinstance(v,str) for k,v in experiment['local_catalog'].items())
                or type(experiment['coding_timeout_seconds']) is not int or not 1 <= experiment['coding_timeout_seconds'] <= 7200
                or type(experiment['run_timeout_seconds']) is not int or not 1 <= experiment['run_timeout_seconds'] <= 172800
                or type(experiment['max_asset_bytes']) is not int or not 1 <= experiment['max_asset_bytes'] <= 4294967296):
            raise StateStoreError('Experiment runtime configuration is invalid.')
        if frozen_target == 'exploratory-experiment' and ((experiment['python_executable'] is None and config['schema_version'] not in JOINT_SCHEMAS)
                or experiment['resource_root'] is None):
            raise StateStoreError('Exploratory experiment requires explicit D-drive runtime resources.')
    if config['schema_version'] in JOINT_SCHEMAS:
        if (frozen_target != 'exploratory-experiment' or not isinstance(config['exploration'], dict)
                or set(config['exploration']) != {'resource_summary', 'container', 'coding'}):
            raise StateStoreError('Joint exploration configuration is incomplete.')
        if config['network']['mode'] != 'offline' and any(v is None for v in config['exploration'].values()):
            raise StateStoreError('Live joint exploration requires frozen resources and an isolated container.')
        container = config['exploration']['container']
        if container is not None:
            if not isinstance(container,dict) or set(container) != {'executable','context','image','cpus','memory_bytes','pids_limit'}:
                raise StateStoreError('Frozen container parameters are incomplete.')
            from .container_execution import DockerExperimentExecutor
            DockerExperimentExecutor(**{**container,'executable':Path(container['executable']),
                                        'timeout_seconds':experiment['run_timeout_seconds']})
        coding = config['exploration']['coding']
        if coding is not None:
            fields = {'subscription_directory','image','max_rounds'} if config['schema_version'] in CODING_SCHEMAS else {'home','tool_attestation','max_rounds'}
            optional = {'https_proxy'} if config['schema_version'] in CODING_SCHEMAS else set()
            if (not isinstance(coding,dict) or not fields <= set(coding) or set(coding)-fields-optional
                    or any(not isinstance(coding[k],str) or not coding[k] for k in fields-{'max_rounds'})
                    or type(coding['max_rounds']) is not int or coding['max_rounds'] <= 0):
                raise StateStoreError('Isolated coding turn configuration is incomplete.')
            if 'https_proxy' in coding:
                from .codex_container_worker import validate_proxy_url
                try:
                    validate_proxy_url(coding['https_proxy'])
                except ValueError as error:
                    raise StateStoreError(str(error)) from error
            if config['schema_version'] in CODING_SCHEMAS and container is not None:
                DockerExperimentExecutor(**{**container,'executable':Path(container['executable']),
                    'image':coding['image'],'timeout_seconds':experiment['coding_timeout_seconds']})
    if set(config['research']) != {'intent','constraints','uncertainties'}:
        raise StateStoreError('Runtime research constraints are incomplete.')
    if config['billing_policy'] is not None:
        validate_budget_policy(config['billing_policy'])
        if config['billing_policy']['max_cost_microusd'] > config['hard_budget']['max_cost_microusd']:
            raise StateStoreError('Runtime billing policy exceeds its task ceiling.')
    elif config['network']['mode'] != 'offline':
        raise StateStoreError('Live runtime requires an explicit frozen priced billing policy.')
    if config['campaign'] is not None:
        binding = config['campaign']
        if (set(binding) != {'directory','manifest_sha256','bucket'} or binding['bucket']!='research'
                or config['billing_policy'] is None):
            raise StateStoreError('Research runtime cannot use the independent Judge budget.')
    model_authorization(config)
    return config


def load_config(path, *, target=None):
    import yaml
    return validate_config(yaml.safe_load(Path(path).read_text(encoding='utf-8')), target=target)
