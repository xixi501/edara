"""Explicit, credential-free configuration for the native Agent entry point."""
from __future__ import annotations
import copy
import json
from pathlib import Path
from .model_budget_state import AUTHORIZATION_SCHEMA, validate_model_authorization
from .provider_failure import RESEARCH_REVIEWER_IDENTITY
from .run_control import CONFIG_SCHEMA
from .store_v2 import StateStoreError

SCHEMA = 'edara.api-research-config/v1'
PAPER_RUNTIME_SCHEMA = 'edara.paper-runtime-config/v1'
ROLES = ('policy', 'proposer', 'scientific_reviewer')


def template(target='exploratory-experiment', *, proposal_rubrics=False, policy_source_context=False, preparation_workspace=False, resource_discovery=False, prepared_subject_data=False):
    if target not in {'evidence-prefix', 'proposal-prefix', 'exploratory-experiment', 'resource-preparation'}:
        raise StateStoreError('Unknown native task target.')
    # Real W11 observations showed that the original profile could exhaust its
    # non-monetary envelope before the first independent atom review.  Keep a
    # generous bounded envelope; the separately persisted campaign ledger is
    # still the authority for paid-call spending.
    multiplier = 4 if target == 'evidence-prefix' else 8
    role_limits = dict(max_calls=72*multiplier, max_input_tokens=900000*multiplier,
        max_output_tokens=300000*multiplier, request_input_token_bound=120000,
        request_output_token_bound=32768, model_context_window=131072,
        output_reserve=32768, safety_margin=2048, context_batch_target=6000)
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
        # New runs use the bounded three-source discovery set. Historical
        # configs remain frozen and continue to validate with their captured
        # provider subset.
        literature_sources=['arxiv','openalex','crossref'],
        memory=dict(mode='hybrid', model_root=None, resource_manifest_sha256=None),
        parser=dict(artifacts_path=None, resource_manifest_sha256=None, version='2.113.0'),
        analysis=dict(container=None, timeout_seconds=1800),
        paper=dict(schema_version=PAPER_RUNTIME_SCHEMA, language='en',
            tectonic_executable=None),
        research_cycle=dict(schema_version='edara.research-cycle-config/v1', completion='policy_stop'),
        research=dict(intent={
            'evidence-prefix': 'Build reviewed, source-bound evidence and identify remaining research gaps.',
            'proposal-prefix': 'Develop a research question, hypotheses, methods and experimental design with joint independent review.',
            'exploratory-experiment': 'Produce an independently verified API experiment and an English paper.',
            'resource-preparation': 'Discover public data and binary dependencies and independently verify their preparation.',
        }[target],
            constraints=['Stay within the captured topic and frozen permissions.'],
            uncertainties=['Scientific feasibility requires independent review.']), billing_policy=None, campaign=None)
    from .model_recovery import AUTOMATIC_POLICY
    result['model_call_recovery'] = copy.deepcopy(AUTOMATIC_POLICY)
    if proposal_rubrics:
        if target not in {'proposal-prefix', 'exploratory-experiment'}:
            raise StateStoreError('Rubrics requires a Proposal task target.')
        from .proposal_rubrics import configuration
        from .research_work_policy import FULL_POLICY
        from .proposal_consumer import JOINT
        result.update(proposal_rubrics=configuration(), work_policy=copy.deepcopy(FULL_POLICY),
                      proposal_consumer=JOINT)
    if policy_source_context:
        from .policy_source_context import configuration
        result['policy_source_context'] = configuration()
    if preparation_workspace or target=='resource-preparation':
        from .preparation_workspace import configuration
        if target not in {'exploratory-experiment','resource-preparation'}:
            raise StateStoreError('Preparation workspace requires the experiment target.')
        result['preparation_workspace']=configuration()
    if resource_discovery or target=='resource-preparation':
        from .resource_discovery import configuration
        result['resource_discovery']=configuration()
        result['control']['limits'].update(max_network_requests=400,max_download_bytes=1024**3)
    if target=='resource-preparation':
        result['memory']=dict(mode='lexical_baseline',model_root=None,resource_manifest_sha256=None)
        result['control']['limits'].update(max_network_requests=400,max_download_bytes=1024**3)
    if prepared_subject_data:
        from .prepared_subject_data import configuration
        if target != 'exploratory-experiment' or not (proposal_rubrics and preparation_workspace and resource_discovery):
            raise StateStoreError('Prepared Subject data requires Rubrics, discovery and preparation in an experiment task.')
        result['prepared_subject_data'] = configuration()
        from .first_result_boundary import CONFIG as FIRST_RESULT_CONFIG
        result['research_cycle'] = dict(FIRST_RESULT_CONFIG)
        result['research']['intent'] = 'Complete one independently reviewed API experiment, analyze it independently, save the Policy next-step decision, and pause.'
    return result


def maximum_capacity_template(profile, *, billing_policy, campaign, config=None):
    """Opt in with explicit endpoint facts; never infer capacity from old limits.

    The caller may supply an unstarted configuration with explicit role bindings.
    Existing role parameters remain the defaults for other stages and old paths;
    response delivery v3 selects scientific request capacity separately.
    """
    from .model_capacity import validate_profile, PROFILE_V3
    from .condition_aware_proposal import CONFIG
    if validate_profile(profile)['schema_version'] != PROFILE_V3:
        raise StateStoreError('Maximum-capacity template requires a v3 endpoint profile.')
    result = (template('proposal-prefix', proposal_rubrics=True) if config is None
              else copy.deepcopy(config))
    if result.get('control', {}).get('target') != 'proposal-prefix':
        raise StateStoreError('Maximum-capacity template requires the research-Proposal target.')
    from .proposal_rubrics import configuration
    from .research_work_policy import FULL_POLICY
    from .proposal_consumer import JOINT
    result.setdefault('proposal_rubrics', configuration())
    result.setdefault('work_policy', copy.deepcopy(FULL_POLICY))
    result.setdefault('proposal_consumer', JOINT)
    result.setdefault('condition_aware_proposal', dict(schema_version=CONFIG,
        delivery='research_proposal', requirements=[
            'Produce two source-grounded candidates, an independent comparison, and the selected method and research plan.']))
    result.update(model_capacity=copy.deepcopy(profile),
        billing_policy=copy.deepcopy(billing_policy), campaign=copy.deepcopy(campaign))
    result['hard_budget']['max_cost_microusd'] = billing_policy['max_cost_microusd']
    return validate_config(result)


def model_authorization(config):
    from edara.llm.budget import policy_sha256
    from .model_budget_state import AUTHORIZATION_SCHEMA_V2
    priced = config['billing_policy'] is not None
    value = dict(schema_version=AUTHORIZATION_SCHEMA,
        billing_policy_sha256=policy_sha256(config['billing_policy']) if priced else None,
        roles={role: dict(identity=setting['identity'], base_url=setting['base_url'],
            billing_mode='priced' if priced else 'unpriced_authorized', **setting['limits'])
            for role, setting in config['roles'].items()})
    if 'decision_services' in config:
        value.update(schema_version=AUTHORIZATION_SCHEMA_V2, services=config['decision_services'])
    baseline = validate_model_authorization(value)
    if 'model_capacity' in config:
        from .model_capacity import _after, validate_profile, PROFILE_V3
        profile = validate_profile(config['model_capacity'])
        # v3 is request-scoped; Policy and historical role authority stay frozen.
        if profile['schema_version'] != PROFILE_V3:
            return _after(baseline, profile)
    return baseline


def validate_config(value, *, target=None):
    from edara.agent.model_transport import PARAMETERS
    from edara.network_policy import load_network_policy
    from edara.llm.budget import validate_budget_policy
    fields = set(template('evidence-prefix')) - {'model_call_recovery'}
    if isinstance(value, dict) and 'condition_aware_proposal' in value:
        from .condition_aware_proposal import validate_config as validate_condition_aware
        validate_condition_aware(value['condition_aware_proposal'])
        if (value.get('control', {}).get('target') != 'proposal-prefix'
                or not value.get('proposal_rubrics')):
            raise StateStoreError('Condition-aware Proposal requires proposal-prefix and frozen Rubrics.')
        fields.add('condition_aware_proposal')
    if isinstance(value, dict) and 'fixed_literature' in value:
        from .fixed_literature import validate as validate_fixed_literature
        validate_fixed_literature(value['fixed_literature'])
        if not value.get('condition_aware_proposal'):
            raise StateStoreError('Fixed literature requires the explicit research-proposal profile.')
        fields.add('fixed_literature')
    if isinstance(value, dict) and 'prepared_subject_data' in value:
        from .prepared_subject_data import validate_config as validate_data
        validate_data(value['prepared_subject_data'])
        if (value.get('control', {}).get('target') != 'exploratory-experiment'
                or not all(value.get(k) for k in ('proposal_rubrics', 'resource_discovery', 'preparation_workspace'))):
            raise StateStoreError('Prepared Subject data requires its complete research consumers.')
        fields.add('prepared_subject_data')
    if isinstance(value,dict) and 'resource_discovery' in value:
        from .resource_discovery import validate_config as validate_discovery
        setting=validate_discovery(value['resource_discovery'])
        if value.get('control',{}).get('target') not in {'exploratory-experiment','resource-preparation'} or not value.get('preparation_workspace'):
            raise StateStoreError('Discovery requires an enabled preparation workspace and supported target.')
        limits=value['control']['limits']
        if limits['max_download_bytes']>setting['max_download_bytes'] or limits['max_network_requests']>setting['max_network_requests']:
            raise StateStoreError('Task network limits exceed the discovery allocation.')
        fields.add('resource_discovery')
    if value.get('control',{}).get('target')=='resource-preparation' and not value.get('resource_discovery'):
        raise StateStoreError('Resource preparation requires explicit discovery authority.')
    if isinstance(value,dict) and 'preparation_workspace' in value:
        from .preparation_workspace import validate_config as validate_workspace
        validate_workspace(value['preparation_workspace'])
        if value.get('control',{}).get('target') not in {'exploratory-experiment','resource-preparation'}:
            raise StateStoreError('Preparation workspace requires the experiment target.')
        fields.add('preparation_workspace')
    if isinstance(value, dict) and 'policy_source_context' in value:
        from .policy_source_context import validate_config as validate_source_context
        validate_source_context(value['policy_source_context'])
        fields.add('policy_source_context')
    if isinstance(value, dict) and 'proposal_rubrics' in value:
        from .proposal_rubrics import validate_config as validate_rubrics
        from .research_work_policy import full_input
        from .proposal_consumer import JOINT
        validate_rubrics(value['proposal_rubrics'])
        if (not full_input(value.get('work_policy'))
                or value.get('proposal_consumer') != JOINT
                or value.get('control', {}).get('target') not in {'proposal-prefix', 'exploratory-experiment'}):
            raise StateStoreError('Rubrics requires the full-input work policy and joint Proposal consumer.')
        fields.add('proposal_rubrics')
    if isinstance(value, dict) and 'model_capacity' in value:
        from .model_capacity import validate_profile, PROFILE_V2, PROFILE_V3
        from edara.llm.budget import cost_only
        profile = validate_profile(value['model_capacity'])
        if (profile['schema_version'] not in {PROFILE_V2, PROFILE_V3}
                or value.get('work_policy') is None or value.get('campaign') is None
                or not cost_only(value.get('billing_policy') or {})):
            raise StateStoreError('Generic capacity requires development work and a shared monetary policy.')
        if profile['schema_version'] == PROFILE_V3:
            if value.get('condition_aware_proposal', {}).get('delivery') != 'research_proposal':
                raise StateStoreError('Maximum capacity requires the four-stage research-Proposal boundary.')
            for role, capability in profile['roles'].items():
                setting = value.get('roles', {}).get(role, {})
                if any(capability[key] != setting.get(key) for key in ('identity', 'base_url')):
                    raise StateStoreError('Maximum capacity differs from the configured endpoint identity.')
        fields.add('model_capacity')
    if isinstance(value, dict) and 'context_wire_encoding' in value:
        from .context_wire_policy import validate as validate_wire
        validate_wire(value['context_wire_encoding'])
        fields.add('context_wire_encoding')
    if isinstance(value, dict) and 'work_policy' in value:
        from .research_work_policy import validate as validate_work_policy
        validate_work_policy(value['work_policy'])
        fields.add('work_policy')
    if isinstance(value, dict) and 'proposal_consumer' in value:
        from .proposal_consumer import validate as validate_consumer
        validate_consumer(value['proposal_consumer'])
        fields.add('proposal_consumer')
    if isinstance(value, dict) and 'model_call_recovery' in value:
        from .model_recovery import validate_policy
        validate_policy(value['model_call_recovery'])
        fields.add('model_call_recovery')
    if isinstance(value,dict) and 'response_model_exception' in value:
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        if (value['schema_version'] not in {SCHEMA, 'edara.api-research-config/v2'}
                or value['response_model_exception'] != RESPONSE_MODEL_EXCEPTION
                or value.get('campaign') is None):
            raise StateStoreError('Temporary model response exception requires its exact authorized campaign configuration.')
        fields.add('response_model_exception')
    if isinstance(value, dict) and 'subject_api' in value:
        from .subject_api import validate_subject_catalog
        validate_subject_catalog(value['subject_api'])
        fields.add('subject_api')
    if isinstance(value, dict) and value.get('schema_version') == 'edara.api-research-config/v2':
        from .decisions import SERVICE, validate_service
        fields.add('decision_services')
        if not isinstance(value.get('decision_services'), dict) or set(value['decision_services']) != {SERVICE}:
            raise StateStoreError('New configuration requires its explicit decision service.')
        validate_service(value['decision_services'][SERVICE])
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] not in {SCHEMA, 'edara.api-research-config/v2'}:
        raise StateStoreError('API research requires its current configuration; use the frozen runtime for old runs.')
    config = copy.deepcopy(value)
    from .research_cycle import validate_cycle_config
    validate_cycle_config(config['research_cycle'])
    setting = config['paper']
    if (not isinstance(setting, dict) or set(setting) != set(template()['paper'])
            or setting['schema_version'] != PAPER_RUNTIME_SCHEMA
            or setting['language'] != 'en'
            or setting['tectonic_executable'] is not None and (
                not isinstance(setting['tectonic_executable'], str) or not setting['tectonic_executable'])):
        raise StateStoreError('Paper runtime configuration is incomplete.')
    sources = config.get('literature_sources',['arxiv','openalex','crossref'])
    if not isinstance(sources,list) or not sources or any(s not in {'arxiv','openalex','crossref','semantic_scholar'} for s in sources) or len(set(sources))!=len(sources):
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
        autodl_reviewer = (role == 'scientific_reviewer'
            and (config['schema_version'] == 'edara.api-research-config/v2'
                 or config.get('resource_discovery') is not None
                 or config.get('condition_aware_proposal') is not None)
            and item['base_url'] == 'https://www.autodl.art/api/v1'
            and item['identity'] == dict(adapter_id='openai-compatible-research-reviewer-v1',
                model_id='GLM-5.3-flash', provider_endpoint_id='autodl-openai')
            and item['api_key_env'] == 'AUTODL_API_KEY')
        is_autodl_binding = (item['api_key_env'] == 'AUTODL_API_KEY'
            or item['base_url'] == 'https://www.autodl.art/api/v1'
            or item['identity'].get('provider_endpoint_id') == 'autodl-openai')
        if ((is_autodl_binding and not autodl_reviewer) or
                (not is_autodl_binding and item['api_key_env'] != defaults['roles'][role]['api_key_env'])):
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
    analysis = config['analysis']
    if (not isinstance(analysis, dict) or set(analysis) != {'container', 'timeout_seconds'}
            or type(analysis['timeout_seconds']) is not int
            or not 1 <= analysis['timeout_seconds'] <= 86400):
        raise StateStoreError('Analysis runtime configuration is invalid.')
    container = analysis['container']
    if frozen_target=='resource-preparation' and container is None:
        raise StateStoreError('Resource preparation requires its frozen target container.')
    if container is not None:
        if not isinstance(container, dict) or set(container) != {
                'executable', 'context', 'image', 'cpus', 'memory_bytes', 'pids_limit'}:
            raise StateStoreError('Frozen analysis container parameters are incomplete.')
        from .container_execution import DockerExperimentExecutor
        DockerExperimentExecutor(**{**container, 'executable': Path(container['executable']),
                                    'timeout_seconds': analysis['timeout_seconds']})
    if frozen_target == 'exploratory-experiment' and config['network']['mode'] != 'offline':
        if container is None or config.get('subject_api') is None:
            raise StateStoreError('Live API research requires Subject ports and a frozen offline analysis container.')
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
    if config.get('prepared_subject_data'):
        from .first_result_boundary import CONFIG as FIRST_RESULT_CONFIG
        if config['research_cycle'] != FIRST_RESULT_CONFIG:
            raise StateStoreError('Prepared Subject tasks require the frozen first-result stop boundary.')
        if config['network']['mode'] != 'offline':
            if config['campaign'] is None:
                raise StateStoreError('Prepared Subject tasks require one campaign for every role and Subject.')
            from .subject_api import subject_api_ports
            ledger = Path(config['campaign']['directory']) / 'research.json'
            if any(s['billing_policy'] != config['billing_policy'] or Path(s['ledger_path']) != ledger
                    for _, s in subject_api_ports(config['subject_api'])):
                raise StateStoreError('Prepared Subjects must use the same frozen campaign ledger and prices.')
    model_authorization(config)
    return config


def load_config(path, *, target=None):
    import yaml
    return validate_config(yaml.safe_load(Path(path).read_text(encoding='utf-8')), target=target)
