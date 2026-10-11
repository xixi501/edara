"""Deterministic execution diagnostics; no provider calls or scientific verdicts."""
from __future__ import annotations

from collections import Counter
import re

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256
from .subject_api import validate_collection_plan, subject_api_ports
from .subject_grid import observation_grid, request_identity

SCHEMA = 'edara.experiment-preflight/v1'


def _input_fields(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'input_field' and isinstance(child, str):
                yield child
            elif key == 'input_fields' and isinstance(child, list):
                yield from (field for field in child if isinstance(field, str))
            else:
                yield from _input_fields(child)
    elif isinstance(value, list):
        for child in value:
            yield from _input_fields(child)


def execution_preflight(experiment, *, subject_config=None, reusable_request_keys=(), experiment_commitment=None,
                        effective_budget=None, allocation_spent=None):
    """Counts are exact; token-based prices remain explicitly conditional estimates."""
    result = dict(schema_version=SCHEMA, experiment_sha256=canonical_sha256(experiment),
        execution_target=experiment.get('execution_target', 'local_code'),
        observation_count=0, unique_request_count=0, reusable_request_count=0,
        new_request_count=0, ports=[], estimated_new_cost_microusd=None,
        cost_is_guarantee=False, estimate_assumptions=[], issues=[], analysis_capability=None)
    if result['execution_target'] != 'subject_api':
        return result
    from .api_analysis import oracle_capability
    plan = validate_collection_plan(experiment['subject_api'])
    conditions = [dict(row, rounds=row.get('rounds', plan['rounds'])) for row in plan['conditions']]
    grid = list(observation_grid(items=[row['item_id'] for row in plan['items']],
        conditions=conditions, agents=[row['agent_id'] for row in plan['agents']],
        repetitions=plan['repetitions']))
    requests = {request_identity(row, shared_initial_judgments=plan['shared_initial_judgments']) for row in grid}
    from .subject_schedule import SCHEMAS as SCHEDULE_SCHEMAS, enumerate_calls
    scheduled = list(enumerate_calls(plan)) if plan['schema_version'] in SCHEDULE_SCHEMAS else None
    if scheduled is not None:
        requests = {row['physical_key'] for row in scheduled}
    reused = set(reusable_request_keys)
    if not reused <= requests:
        raise ArtifactValidationError('Preflight reuse contains a request outside the frozen experiment grid.')
    result.update(observation_count=len(grid), unique_request_count=len(requests),
        reusable_request_count=len(reused), new_request_count=len(requests - reused),
        analysis_capability=oracle_capability(experiment['analysis_plan']))
    if not result['analysis_capability']['supported']:
        result['issues'].append(dict(kind='analysis_capability_gap',
            reason=result['analysis_capability']['reason'], blocks='collection'))
    from .probability_analysis import REGISTRY_ID
    from .probability_analysis_v2 import REGISTRY_ID as REGISTRY_V2
    registry_id = experiment['analysis_plan'].get('oracle_registry_id')
    if registry_id in {REGISTRY_ID, REGISTRY_V2} and result['analysis_capability']['supported']:
        definitions = experiment['analysis_plan']['oracle_parameters']
        population = {r['item_id']:{k:r[k] for k in ('outcome','generative_probability')} for r in definitions['population']}
        actual = {r['item_id']:r['ground_truth'] for r in plan['items']}
        if population != actual:
            result['issues'].append(dict(kind='probability_population_truth_mismatch',blocks='design'))
        expected = set(grid)
        for analysis in definitions['analyses']:
            for arm in analysis['arms']:
                selected = ({(item,m['condition_id'],m['replicate'],m['agent_id'],m['round'])
                    for item in population for m in arm['members']} if registry_id == REGISTRY_V2 else
                    {(item,arm['condition_id'],replicate,arm['agent_id'],arm['round'])
                    for item in population for replicate in arm['replicates']})
                if not selected <= expected:
                    result['issues'].append(dict(kind='analysis_arm_not_collected',analysis_id=analysis['analysis_id'],
                        arm_id=arm['arm_id'],blocks='design'))
    outputs = plan.get('response_fields')
    if outputs is not None:
        for field in sorted(set(_input_fields(experiment['analysis_plan'].get('oracle_parameters', {})))):
            if field.startswith('model_content.') and field.split('.')[1] not in outputs:
                result['issues'].append(dict(kind='analysis_input_not_produced', field=field, blocks='design'))
    texts = [('prompt_template', plan['prompt_template'])]
    texts += [('items.' + row['item_id'] + '.prompt', row['prompt']) for row in plan['items']]
    texts += [('conditions.' + row['condition_id'] + '.instruction', row['instruction']) for row in conditions]
    for path, text in texts:
        placeholders = sorted(set(re.findall(r'(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)\}(?!\})', text)))
        if placeholders:
            result['issues'].append(dict(kind='unresolved_prompt_parameters', field=path,
                parameters=placeholders, blocks='design'))
    agents = {row['agent_id']: row for row in plan['agents']}
    counts = Counter(agents[row[3]]['port'] for row in requests - reused)
    settings = dict(subject_api_ports(subject_config)) if subject_config is not None else {}
    if subject_config is not None:
        for port in sorted({a['port'] for a in plan['agents']} - settings.keys()):
            result['issues'].append(dict(kind='subject_port_unavailable', port=port, blocks='design'))
    estimate = 0
    priced = True
    for port, count in sorted(counts.items()):
        row = dict(port=port, new_request_count=count, output_token_limit=plan['random_parameters']['max_tokens'],
            input_token_assumption=None, estimated_cost_microusd=None)
        output_total = count * row['output_token_limit']
        if scheduled is not None:
            parameters = {r['physical_key']:r['parameters'] for r in scheduled
                if r['physical_key'] in requests-reused and r['agent']['port']==port}
            row['output_token_limit'] = max(p['max_tokens'] for p in parameters.values())
            output_total = sum(p['max_tokens'] for p in parameters.values())
        setting = settings.get(port)
        if setting is None:
            priced = False
        else:
            from edara.llm.budget import _policy_price_index, _priced_microusd
            row['input_token_assumption'] = setting['limits']['request_input_token_bound']
            price = _policy_price_index(setting['billing_policy'])[(setting['base_url'], setting['identity']['model_id'])]
            row['estimated_cost_microusd'] = (count *
                _priced_microusd(row['input_token_assumption'], price['input_microusd_per_million_tokens'])
                + (sum(_priced_microusd(p['max_tokens'], price['output_microusd_per_million_tokens'])
                       for p in parameters.values()) if scheduled is not None else
                   count * _priced_microusd(row['output_token_limit'], price['output_microusd_per_million_tokens'])))
            estimate += row['estimated_cost_microusd']
            if row['output_token_limit'] > setting['limits']['request_output_token_bound']:
                result['issues'].append(dict(kind='subject_output_exceeds_port_limit', port=port, blocks='design'))
        result['ports'].append(row)
    if priced:
        result['estimated_new_cost_microusd'] = estimate
    if experiment_commitment is not None:
        from .experiment_commitment import validate_commitment
        grant = validate_commitment(experiment_commitment['commitment'])
        result['experiment_commitment'] = experiment_commitment
        if result['unique_request_count'] > grant['collection_call_limit']:
            result['issues'].append(dict(kind='experiment_call_limit_exceeded', blocks='design'))
        if (result['estimated_new_cost_microusd'] is not None
                and result['estimated_new_cost_microusd'] > grant['collection_cost_limit_microusd']):
            result['issues'].append(dict(kind='experiment_estimate_exceeds_allocation', blocks='design'))
    if effective_budget is not None:
        from .effective_budget import admission_issues, validate_projection
        result['effective_budget'] = validate_projection(effective_budget)
        spent = allocation_spent or dict(model_calls=0, cost_microusd=0)
        result['issues'].extend(dict(kind=kind, blocks='design') for kind in
            admission_issues(result, effective_budget, experiment_commitment, spent))
    result['estimate_assumptions'] = [
        'Use frozen port prices, configured input assumptions and planned output limits.',
        'Later transcript lengths and retries are unknown; actual request reservations remain authoritative.',
        'Shared initial judgments count once per item, replicate and participating agent.',
    ]
    return result


def frozen_subject_config(view):
    import json
    from .task_state import read_task_root
    from .store_v2 import ObjectRef
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule']))).get('subject_api')


def retained_request_keys(view, card):
    """Only responses bound to this exact card can satisfy its request grid."""
    from .store_v2 import ObjectRef
    from .subject_grid import DIMENSIONS
    keys, issues = set(), []
    for _, ref in view.references('subject_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if request['execution_card_sha256'] != canonical_sha256(card):
            continue
        if call['phase'] == 'received':
            response = view.read_object(ObjectRef.parse(call['response_ref']))
            keys.add(request_identity(tuple(request[k] for k in DIMENSIONS),
                shared_initial_judgments=card['subject_api']['shared_initial_judgments']))
            if response['status'] != 'completed':
                issues.append(dict(kind='retained_subject_failure', request_id=call['request_id'],
                    status=response['status'], blocks='collection'))
        elif call['phase'] in {'dispatched', 'captured'}:
            issues.append(dict(kind='subject_response_pending', request_id=call['request_id'], blocks='collection'))
    return keys, issues


def current_preflight(view):
    """The same read-only projection for Policy, status and exported design packages."""
    from .experiment_commitment import enabled, commitment_for_inputs
    if view.get('task', 'root') is None or not enabled(view):
        return None
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    plan = read_plan(view)
    if plan is None:
        return None
    active = {n['node_id'] for n in plan['nodes'] if n['state'] == 'verified'}
    values = []
    cards = []
    for execution in read_skill_executions(view):
        call, result = execution['skill_invocation'], execution['skill_result']
        if call['plan_node_id'] not in active or result['status'] != 'completed':
            continue
        for key in ('experiment_plan_sha256', 'revised_experiment_sha256'):
            if key in result['outputs']:
                sha = result['outputs'][key]
                values.append(view.read_object(view.reference('research_artifacts', sha)))
        if 'execution_card_sha256' in result['outputs']:
            sha = result['outputs']['execution_card_sha256']
            cards.append(view.read_object(view.reference('research_artifacts', sha)))
    if not values:
        return None
    experiment = values[-1]
    card = next((c for c in reversed(cards) if c.get('experiment_plan_sha256') == canonical_sha256(experiment)), None)
    reused, issues = retained_request_keys(view, card) if card is not None else ((), [])
    from .effective_budget import budget_arguments
    report = execution_preflight(experiment, subject_config=frozen_subject_config(view),
        reusable_request_keys=reused, experiment_commitment=commitment_for_inputs(view, experiment),
        **budget_arguments(view, experiment))
    report['execution_card_sha256'] = None if card is None else canonical_sha256(card)
    report['issues'].extend(issues)
    return report
