"""Versioned structural contract shared by Proposal parts and their consumers.

These rules describe representation and bindings, never scientific acceptance.
Historical Proposal generators keep their original contract and validation path.
"""
from __future__ import annotations

from copy import deepcopy
import math
import re

from edara.errors import ArtifactValidationError

VERSION = 'edara.proposal-part-contract/v1'
VERSION_V2 = 'edara.proposal-part-contract/v2'
STAGE_DEPENDENCIES = {
    'core': (), 'analysis': ('core',), 'protocol': ('core', 'analysis'),
    'items': ('core', 'analysis', 'protocol'),
    'execution': ('core', 'analysis', 'protocol', 'items'),
    'procedures': ('core', 'analysis', 'protocol', 'items', 'execution'),
}
CORE_FIELDS = frozenset({'ablations', 'baselines', 'claim', 'comparators', 'control_variables',
    'dependent_variables', 'development_split', 'experiment_kind', 'failure_interpretation',
    'inconclusive_interpretation', 'independent_variables', 'metrics', 'non_goals',
    'repetitions', 'research_question', 'seeds', 'stop_conditions', 'success_rule',
    'upgrade_conditions', 'execution_target'})
OWNERS = {**dict.fromkeys(CORE_FIELDS, 'core'), 'scientific_manifest': 'core', 'analysis_plan': 'analysis',
    'measurements': 'analysis', 'subject_api': 'protocol', 'subject_api.items': 'items',
    'assets': 'execution', 'resource_requirements': 'execution',
    'expected_artifacts': 'execution', 'procedures': 'procedures'}


class PartContractError(ArtifactValidationError):
    def __init__(self, issues):
        self.issues = deepcopy(issues)
        super().__init__('; '.join(f"{item['path']}: {item['message']}" for item in issues))


def _text(limit=4096, *, pattern=None, enum=None):
    result = dict(type='string', minLength=1, maxLength=limit, trimmed=True,
                  disallow_control_characters=True)
    if pattern is not None:
        result['pattern'] = pattern
    if enum is not None:
        result['enum'] = list(enum)
    return result


def _array(items, minimum=1, maximum=None, *, unique=False, identity=None):
    result = dict(type='array', items=items, minItems=minimum)
    if maximum is not None:
        result['maxItems'] = maximum
    if unique:
        result['uniqueItems'] = True
    if identity:
        result['identity'] = identity
    return result


def _object(properties, *, required=None):
    return dict(type='object', properties=properties,
        required=sorted(properties if required is None else required), additionalProperties=False)


def _integer(minimum, maximum):
    return dict(type='integer', minimum=minimum, maximum=maximum)


def _nullable(schema):
    return dict(schema, nullable=True)


def _identifier():
    from .proposal_contracts import _IDENTIFIER
    return _text(160, pattern=_IDENTIFIER.pattern)


def _subject_name():
    return dict(type='string', minLength=1, maxLength=128, pattern=r'[a-z0-9_-]+\Z')


def _texts(*, empty=False):
    return _array(_text(2048), 0 if empty else 1, 32, unique=True)


def _subject_text():
    # Subject's public consumer permits surrounding spaces, unlike Proposal text.
    return dict(type='string', minLength=1, maxLength=200000, nonblank=True)


def _measurement():
    return _object(dict(metric=_text(), definition=_text(8192), inputs=_texts(),
        aggregation=_text(), interpretation=_text()))


def _asset():
    return _object(dict(asset_id=_identifier(), role=_text(enum=(
        'dataset', 'model', 'code', 'evaluator', 'dependency', 'input')),
        origin=_text(enum=('local', 'public_https', 'github', 'huggingface', 'generated')),
        identity=_text(), version=_nullable(_text(512)), locator=_nullable(_text(8192)),
        expected_sha256=_nullable(_text(64, pattern=r'[0-9a-f]{64}\Z')),
        required=dict(type='boolean')))


def _resource():
    return _object(dict(resource_type=_text(enum=('cpu', 'gpu', 'memory', 'vram', 'disk', 'duration')),
        amount=_text(), basis=_text(), status=_text(enum=('estimated', 'verified'))))


def _procedure(*, manifest=False):
    shared = dict(step_id=_identifier(), operation=_text(512),
        depends_on=_array(_identifier(), 0, 64, unique=True), outputs=_texts(empty=True))
    if manifest:
        return _object(dict(shared, instruction=_text(8192)))
    return _object(dict(shared, inputs=_texts(empty=True), procedure=_text(8192),
        parameters=_array(_object(dict(name=_text(160), value=_text())), 0, 32, identity='name')))


def _scientific_manifest():
    return _object(dict(
        conditions=_array(_object(dict(condition_id=_subject_name(), definition=_subject_text())),
            1, 64, identity='condition_id'),
        sampling=_object(dict(unit_of_analysis=dict(type='string', minLength=1, nonblank=True), planned_item_count=_integer(1, 256))),
        measurements=_array(_object(dict(metric=_text(), definition=_text(8192))), identity='metric')))


def _core_schema():
    fields = {name: _text() for name in CORE_FIELDS}
    for name in ('ablations', 'baselines', 'comparators', 'control_variables',
                 'dependent_variables', 'independent_variables', 'metrics', 'non_goals',
                 'stop_conditions', 'upgrade_conditions'):
        fields[name] = _texts(empty=name in {'ablations', 'baselines', 'comparators',
            'control_variables', 'non_goals', 'upgrade_conditions'})
    fields.update(experiment_kind=_text(enum=('exploratory', 'validation', 'full')),
        execution_target=_text(enum=('subject_api', 'local_code')),
        seeds=_array(_integer(0, None), 1, 16, unique=True), repetitions=_integer(1, 64),
        scientific_manifest=_scientific_manifest())
    return _object(fields)


def _analysis_schema():
    from .api_analysis import PLAN_SCHEMA, PLAN_SCHEMA_V2
    text = dict(type='string', minLength=1, nonblank=True)
    properties = {key: dict(text) for key in ('question', 'unit_of_analysis', 'metrics',
        'comparisons', 'uncertainty', 'missing_data_rule')}
    properties['critical_quantities'] = _array(_object(dict(key=text, definition=text, unit=text,
        absolute_tolerance=dict(type='number', minimum=0), relative_tolerance=dict(type='number', minimum=0))),
        identity='key')
    observations = _array(dict(type='object'))
    case = dict(name=text, observations=observations)
    old_case = _object(dict(case, expected=dict(type='object')))
    variants = [_object(dict(properties, schema_version=dict(type='string', enum=[PLAN_SCHEMA])))]
    for registry in (False, True):
        old = dict(properties, schema_version=dict(type='string', enum=[PLAN_SCHEMA]),
            external_validation_cases=_nullable(_array(old_case, identity='name')))
        if registry:
            old['oracle_registry_id'] = text
        variants.append(_object(old))
    variants.append(_object(dict(properties, schema_version=dict(type='string', enum=[PLAN_SCHEMA_V2]),
        external_validation_cases=_nullable(_array(_object(case), 0, identity='name')),
        oracle_registry_id=text, oracle_parameters=dict(type='object'))))
    return _object(dict(analysis_plan=dict(oneOf=variants),
        measurements=_array(_measurement(), identity='metric')))


def _subject_schema(*, part=False):
    from .subject_api import SUBJECT_EXPERIMENT_SCHEMA_V2, SUBJECT_PROTOCOLS
    condition = dict(condition_id=_subject_name(), agent_ids=_array(_subject_name(), unique=True),
        protocol=_text(enum=sorted(SUBJECT_PROTOCOLS)), rounds=_integer(1, 16))
    if not part:
        condition['instruction'] = _subject_text()
    parameters = _object(dict(temperature=dict(type='number', minimum=0, maximum=2),
        max_tokens=_integer(1, 131072), json_mode=dict(type='boolean'), request_options=dict(type='object')))
    properties = dict(schema_version=dict(type='string', enum=[SUBJECT_EXPERIMENT_SCHEMA_V2]),
        protocol=_text(enum=sorted(SUBJECT_PROTOCOLS)), prompt_template=_subject_text(),
        materials=_array(_subject_text(), 1, 256), conditions=_array(_object(condition,
            required=set(condition) if part else set(condition) - {'protocol', 'rounds'}), 1, 64, identity='condition_id'),
        agents=_array(_object(dict(agent_id=_subject_name(), port=_subject_name(), role_prompt=_subject_text())),
            1, 16, identity='agent_id'), rounds=_integer(1, 16), shared_initial_judgments=dict(type='boolean'),
        random_parameters=parameters, response_fields=_array(_subject_name(), unique=True))
    if not part:
        properties.update(items=_array(_item(), 1, 256, identity='item_id'),
            metrics=_array(_subject_text(), 1, 256), repetitions=_integer(1, 64),
            stop_conditions=_array(_subject_text(), 1, 256))
    return _object(properties)


def _item():
    return _object(dict(item_id=_subject_name(), prompt=_subject_text(), ground_truth=dict(type='any')))


def _scheduled_subject_schema(*, part=False):
    from .subject_schedule import SCHEMA
    schema = _subject_schema(part=part)
    schema['properties']['schema_version']['enum'] = [SCHEMA]
    schema['properties']['shared_initial_judgments'] = dict(type='boolean',enum=[False])
    reference = _object(dict(condition_id=_subject_name(),agent_id=_subject_name(),round=_integer(0,15),
        replicate=dict(oneOf=[_integer(0,63),dict(type='string',enum=['same'])])))
    turn = _object(dict(agent_id=_subject_name(),round=_integer(0,15),instruction=_subject_text(),
        visible=_array(reference,0,unique=True),dependencies=_array(reference,0,unique=True),
        parameters=deepcopy(schema['properties']['random_parameters']),
        seeds=_array(_nullable(_integer(0,None))),share_with=_nullable(reference)))
    condition = schema['properties']['conditions']['items']
    condition['properties'].update(repetitions=_integer(1,64),turns=_array(turn))
    condition['required'] = sorted([*condition['required'],'repetitions','turns'])
    return schema


def _bound_subject_schema():
    from .prepared_subject_data import SUBJECT_SCHEMA
    schema = _scheduled_subject_schema()
    schema['properties']['schema_version']['enum'] = [SUBJECT_SCHEMA]
    schema['properties']['data_binding'] = dict(type='object', additionalProperties=True)
    schema['required'].append('data_binding')
    return schema


def describe_part(part, *, dependencies=None, work=None, contract_version=VERSION):
    """Return the same machine-readable shape used by initial validation."""
    if contract_version == VERSION_V3:
        return describe_authoring(part, dependencies=dependencies, work=work)
    if contract_version == VERSION_V2:
        return _describe_v2(part, dependencies=dependencies or {}, work=work)
    if contract_version != VERSION:
        raise ArtifactValidationError("Unsupported Proposal part contract version.")
    kind = part.split('/')[0]
    schemas = {
        'core': _core_schema, 'analysis': _analysis_schema,
        'protocol': lambda: _object(dict(protocol=(_scheduled_subject_schema(part=True)
            if (dependencies or {}).get('authoring_capabilities') else _subject_schema(part=True)),
            item_manifest=_array(_object(dict(item_id=_subject_name(), instruction=_subject_text(),
                ground_truth_rule=_subject_text())), 1, 256, identity='item_id'))),
        'execution': lambda: _object(dict(assets=_array(_asset(), 1, 64, identity='asset_id'),
            resource_requirements=_array(_resource(), identity='resource_type'),
            expected_artifacts=_array(_object(dict(artifact_id=_identifier(), produced_by=_identifier(), contents=_text())),
                identity='artifact_id'), procedure_manifest=_array(_procedure(manifest=True), 1, 64, identity='step_id'))),
        'items': lambda: _object(dict(items=_array(_item(), 1, 256, identity='item_id'))),
        'procedures': lambda: _object(dict(procedures=_array(_procedure(), 1, 64, identity='step_id'))),
    }
    if kind not in schemas:
        raise ValueError('Unsupported Proposal part: ' + part)
    schema = schemas[kind]()
    if work is not None and kind in {'items', 'procedures'}:
        schema['properties'][kind].update(minItems=len(work), maxItems=len(work))
    description = dict(schema_version=VERSION, part=kind, output_schema=schema,
        owns=sorted(field for field, owner in OWNERS.items() if owner == kind),
        depends_on=list(STAGE_DEPENDENCIES[kind]),
        acceptance='Structural validity only. The independent scientific review remains required.')
    if kind == 'core':
        description['conditional_requirements'] = [dict(
            when={'experiment_kind': ['validation', 'full']}, nonempty=['baselines', 'comparators'])]
    return description


def _issue(issues, path, code, message, owner, *, kind='structural'):
    issues.append(dict(path=path or '/', code=code, message=message, owner=owner, kind=kind))


def _check(value, schema, path, owner, issues):
    if value is None and schema.get('nullable'):
        return
    if 'oneOf' in schema:
        alternatives = []
        for branch in schema['oneOf']:
            errors = []
            _check(value, branch, path, owner, errors)
            if not errors:
                return
            alternatives.append(errors)
        issues.extend(min(alternatives, key=len))
        return
    kind = schema.get('type', 'any')
    correct = {'object': isinstance(value, dict), 'array': isinstance(value, list),
        'string': isinstance(value, str), 'integer': type(value) is int,
        'number': type(value) in {int, float} and math.isfinite(value),
        'boolean': type(value) is bool, 'any': True}[kind]
    if not correct:
        _issue(issues, path, 'type', f'Expected {kind}; received {type(value).__name__}.', owner)
        return
    if 'enum' in schema and value not in schema['enum']:
        _issue(issues, path, 'enum', f"Received {value!r}; expected one of {schema['enum']!r}.", owner)
    if kind == 'object':
        properties = schema.get('properties', {})
        for name in sorted(set(schema.get('required', ())) - set(value)):
            _issue(issues, path + '/' + name, 'required', 'Required field is missing.', owner)
        if schema.get('additionalProperties') is False:
            for name in sorted(set(value) - set(properties)):
                _issue(issues, path + '/' + name, 'extra_field', 'Field is not part of this object.', owner)
        for name in sorted(set(value) & set(properties)):
            _check(value[name], properties[name], path + '/' + name, owner, issues)
    elif kind == 'array':
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', float('inf')):
            _issue(issues, path, 'count', f"Received {len(value)} items; expected {schema.get('minItems', 0)}..{schema.get('maxItems', 'unbounded')}.", owner)
        for index, item in enumerate(value):
            _check(item, schema['items'], path + '/' + str(index), owner, issues)
        values = value if schema.get('uniqueItems') else [v.get(schema['identity']) for v in value if isinstance(v, dict)] if 'identity' in schema else []
        if any(item in values[:index] for index, item in enumerate(values)):
            _issue(issues, path, 'duplicate', 'Identities or values must be unique.', owner)
    elif kind == 'string':
        valid = (schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', float('inf'))
            and (not schema.get('trimmed') or value == value.strip())
            and (not schema.get('nonblank') or bool(value.strip()))
            and (not schema.get('disallow_control_characters') or not any(ord(c) < 32 and c not in '\n\t' for c in value))
            and (not schema.get('pattern') or re.fullmatch(schema['pattern'], value) is not None))
        if not valid:
            _issue(issues, path, 'string', f"Received {value!r}; expected {schema!r}.", owner)
    elif kind in {'integer', 'number'}:
        if value < schema.get('minimum', -float('inf')) or (schema.get('maximum') is not None and value > schema['maximum']):
            _issue(issues, path, 'range', f"Received {value!r}; expected {schema.get('minimum', '-unbounded')}..{schema.get('maximum', 'unbounded')}.", owner)


def _consumer(issues, function, value, path, owner):
    # These relational rules have a precise structural correction. Keep their
    # diagnostics narrower than the containing scientific asset record.
    if function.__name__ == '_complete_asset':
        before = len(issues)
        if value['origin'] == 'generated' and value['locator'] is not None:
            _issue(issues, path + '/locator', 'generated_locator',
                'A generated asset requires locator=null; retain its declared origin.', owner)
        if value['origin'] in {'public_https', 'github', 'huggingface'} and value['locator'] is None:
            _issue(issues, path + '/locator', 'required_locator',
                'This declared downloadable origin requires a nonempty locator.', owner)
        if value['origin'] in {'github', 'huggingface'} and value['version'] is None:
            _issue(issues, path + '/version', 'required_version',
                'This declared repository origin requires a frozen nonempty version.', owner)
        if len(issues) != before:
            return
    try:
        function(value)
    except (ArtifactValidationError, ValueError) as exc:
        # An opaque consumer exception cannot license edits to its entire row.
        # The ordinary scientific revision path must resolve this uncertainty.
        _issue(issues, path, 'consumer_contract', str(exc), None, kind='scientific_revision')


def _same(issues, actual, expected, path, owner):
    if actual != expected:
        _issue(issues, path, 'frozen_binding', 'Value differs from its frozen dependency.', owner)


def _ordered_steps(issues, rows, path, owner):
    prior = set()
    for index, row in enumerate(rows):
        if not set(row['depends_on']) <= prior:
            _issue(issues, f'{path}/{index}/depends_on', 'reference', 'Dependencies must refer to earlier unique step_id values.', owner)
        prior.add(row['step_id'])
    return prior


def _core_rules(payload, issues):
    from .proposal_contracts import _development_split
    _consumer(issues, lambda value: _development_split(value, 'Development split'),
        payload['development_split'], '/development_split', 'core')
    if payload['experiment_kind'] != 'exploratory':
        for name in ('baselines', 'comparators'):
            if not payload[name]:
                _issue(issues, '/' + name, 'count', 'A validation or full experiment requires a nonempty list.', 'core')
    if payload['execution_target'] == 'subject_api' and not payload['stop_conditions']:
        _issue(issues, '/stop_conditions', 'count', 'Subject collection requires a nonempty stop list.', 'core')


def _protocol_rules(payload, issues, *, owner='protocol', catalog=None):
    from .subject_api import validate_collection_plan
    before = len(issues)
    agents = {row['agent_id'] for row in payload['agents']}
    for index, row in enumerate(payload['conditions']):
        if not set(row['agent_ids']) <= agents:
            _issue(issues, f'/protocol/conditions/{index}/agent_ids', 'reference',
                f'Agent references must belong to the declared agents: {sorted(agents)}.', owner)
        if row.get('protocol', payload['protocol']) == 'independent' and row.get('rounds', payload['rounds']) != 1:
            path = f'/protocol/conditions/{index}/rounds' if 'rounds' in row else '/protocol/rounds'
            _issue(issues, path, 'independent_rounds', 'An independent condition requires exactly one round.', owner)
    forbidden = {'model', 'messages', 'api_key', 'authorization', 'headers', 'base_url'}
    for name in sorted(set(payload['random_parameters']['request_options']) & forbidden):
        _issue(issues, '/protocol/random_parameters/request_options/' + name, 'identity_override',
            'Remove this option: a Subject request cannot override its bound identity or credentials.', owner)
    if len(issues) == before:
        _consumer(issues, validate_collection_plan, payload, '/protocol', owner)
    if catalog is not None:
        allowed = {row.get('port', row.get('name')) if isinstance(row, dict) else row[0]
            if isinstance(row, (list, tuple)) else row for row in catalog}
        for index, row in enumerate(payload['agents']):
            if row['port'] not in allowed:
                _issue(issues, f'/protocol/agents/{index}/port', 'catalog', 'Port must belong to the frozen subject_api_catalog.', owner)


def validate_part(part, payload, dependencies=None, *, work=None, contract_version=VERSION):
    """Validate one complete candidate without changing any supplied object."""
    if contract_version == VERSION_V3:
        return materialize_part(part, payload, dependencies, work=work)
    if contract_version == VERSION_V2:
        return _validate_v2(part, payload, dependencies or {}, work=work)
    if contract_version != VERSION:
        raise ArtifactValidationError("Unsupported Proposal part contract version.")
    kind = part.split('/')[0]
    dependencies = dependencies or {}
    issues = []
    _check(payload, describe_part(kind, dependencies=dependencies, work=work)['output_schema'], '', kind, issues)
    if issues:
        raise PartContractError(issues)
    from .proposal_contracts import _complete_asset, _complete_measurement, _complete_procedure, _resource_requirement
    if kind == 'core':
        _core_rules(payload, issues)
        scientific = payload['scientific_manifest']
        _same(issues, [m['metric'] for m in scientific['measurements']], payload['metrics'],
            '/scientific_manifest/measurements', kind)
        base = dependencies.get('revision_base')
        allowed = dependencies.get('authorized_fields', ())
        if base:
            for name in CORE_FIELDS - set(allowed):
                _same(issues, payload[name], base.get(name), '/' + name, kind)
    elif kind == 'analysis':
        from .api_analysis import validate_plan
        _consumer(issues, validate_plan, payload['analysis_plan'], '/analysis_plan', kind)
        for index, row in enumerate(payload['measurements']):
            _consumer(issues, _complete_measurement, row, f'/measurements/{index}', kind)
        scientific, basis = dependencies['scientific_manifest'], dependencies['basis']
        _same(issues, payload['analysis_plan']['unit_of_analysis'], scientific['sampling']['unit_of_analysis'], '/analysis_plan/unit_of_analysis', kind)
        _same(issues, [{k: r[k] for k in ('metric', 'definition')} for r in payload['measurements']],
            scientific['measurements'], '/measurements', kind)
        _same(issues, [r['metric'] for r in payload['measurements']], basis['metrics'], '/measurements', kind)
    elif kind == 'protocol':
        scientific, basis = dependencies['scientific_manifest'], dependencies['basis']
        protocol, manifest = payload['protocol'], payload['item_manifest']
        _same(issues, [r['condition_id'] for r in protocol['conditions']],
            [r['condition_id'] for r in scientific['conditions']], '/protocol/conditions', kind)
        _same(issues, len(manifest), scientific['sampling']['planned_item_count'], '/item_manifest', kind)
        if not issues:
            assembled = dict(protocol,
                conditions=[dict(row, instruction=frozen['definition']) for row, frozen in zip(protocol['conditions'], scientific['conditions'])],
                items=[dict(item_id=r['item_id'], prompt=r['instruction'], ground_truth=None) for r in manifest],
                **{name: basis[name] for name in ('metrics', 'repetitions', 'stop_conditions')})
            _protocol_rules(assembled, issues, catalog=dependencies.get('subject_api_catalog'))
    elif kind == 'execution':
        for field, consumer in (('assets', _complete_asset), ('resource_requirements', _resource_requirement)):
            for index, row in enumerate(payload[field]):
                _consumer(issues, consumer, row, f'/{field}/{index}', kind)
        steps = _ordered_steps(issues, payload['procedure_manifest'], '/procedure_manifest', kind)
        for index, row in enumerate(payload['expected_artifacts']):
            if row['produced_by'] not in steps:
                _issue(issues, f'/expected_artifacts/{index}/produced_by', 'reference', 'Producer must name a frozen procedure step.', kind)
    elif kind in {'items', 'procedures'}:
        field, identity = ('items', 'item_id') if kind == 'items' else ('procedures', 'step_id')
        if work is None:
            raise ValueError('Batched Proposal validation requires its frozen work manifest.')
        _same(issues, [r[identity] for r in payload[field]], [r[identity] for r in work], '/' + field, kind)
        if kind == 'procedures':
            for index, (row, frozen) in enumerate(zip(payload[field], work)):
                _consumer(issues, _complete_procedure, row, f'/{field}/{index}', kind)
                for name in ('step_id', 'operation', 'depends_on', 'outputs'):
                    _same(issues, row[name], frozen[name], f'/{field}/{index}/{name}', kind)
        else:
            from .skill_contracts import canonical_sha256
            for index, row in enumerate(payload[field]):
                _consumer(issues, canonical_sha256, row['ground_truth'], f'/items/{index}/ground_truth', kind)
    if issues:
        raise PartContractError(issues)
    return payload


def validate_subject_payload(value, *, contract_version=VERSION):
    if contract_version != VERSION:
        raise ArtifactValidationError('Unsupported Proposal part contract version.')
    issues = []
    _check(value, _bound_subject_schema() if value.get('schema_version') == 'edara.subject-api-experiment/v4'
        else _scheduled_subject_schema() if value.get('schema_version') == 'edara.subject-api-experiment/v3'
        else _subject_schema(), '/subject_api', 'protocol', issues)
    if not issues:
        _protocol_rules(value, issues)
    if issues:
        raise PartContractError(issues)
    return value


def affected_parts(fields):
    """Return the deterministic dependency closure, without scheduling work."""
    affected = {OWNERS[field] for field in fields if field in OWNERS}
    changed = True
    while changed:
        added = {part for part, dependencies in STAGE_DEPENDENCIES.items() if set(dependencies) & affected}
        changed = not added <= affected
        affected |= added
    return tuple(part for part in STAGE_DEPENDENCIES if part in affected)


def diagnose_assembled(payload, *, candidate_sha256=None, method_sha256=None):
    """Locate structural errors before the unchanged final artifact builder.

    Unclassified final-consumer failures have no owner: callers must stop rather
    than guess a repair target. No candidate or audit object is persisted here.
    """
    issues = []
    if not isinstance(payload, dict):
        _issue(issues, '/', 'type', 'Expected an assembled object.', None)
        return issues
    if 'preparation_requirements' in payload:
        from .preparation import requirements
        from .store_v2 import StateStoreError
        try:requirements(payload['preparation_requirements'],experiment=True)
        except StateStoreError as error:
            _issue(issues,'/preparation_requirements','preparation_contract',str(error),'execution')
        payload={k:v for k,v in payload.items() if k!='preparation_requirements'}
    metadata = {'schema_version', 'plan_id', 'candidate_sha256', 'method_sha256',
        'experiment_scope', 'scope_reason', 'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256'}
    for name in sorted(set(payload) - (set(OWNERS) - {'scientific_manifest', 'subject_api.items'}) - metadata):
        _issue(issues, '/' + name, 'extra_field', 'Field is not part of the final experiment.', None)
    core = _core_schema()['properties']
    core.pop('scientific_manifest')
    for name, schema in core.items():
        if name not in payload:
            _issue(issues, '/' + name, 'required', 'Required field is missing.', 'core')
        else:
            _check(payload[name], schema, '/' + name, 'core', issues)
    if not issues:
        _core_rules(payload, issues)
    fields = {**_analysis_schema()['properties'],
        'assets': _array(_asset(), 1, 64, identity='asset_id'),
        'resource_requirements': _array(_resource(), identity='resource_type'),
        'expected_artifacts': _array(_object(dict(artifact_id=_identifier(), produced_by=_identifier(), contents=_text())), identity='artifact_id'),
        'procedures': _array(_procedure(), 1, 64, identity='step_id')}
    for name, schema in fields.items():
        if name not in payload:
            _issue(issues, '/' + name, 'required', 'Required field is missing.', OWNERS[name])
        else:
            _check(payload[name], schema, '/' + name, OWNERS[name], issues)
    if payload.get('execution_target') == 'subject_api':
        _check(payload.get('subject_api'), _bound_subject_schema()
            if (payload.get('subject_api') or {}).get('schema_version') == 'edara.subject-api-experiment/v4'
            else _scheduled_subject_schema()
            if (payload.get('subject_api') or {}).get('schema_version') == 'edara.subject-api-experiment/v3'
            else _subject_schema(), '/subject_api', 'protocol', issues)
    elif payload.get('execution_target') == 'local_code' and payload.get('subject_api') is not None:
        _issue(issues, '/subject_api', 'execution_target', 'Local code cannot carry Subject collection settings.', 'protocol')
    if issues:
        return issues
    from .api_analysis import validate_plan
    from .proposal_contracts import _complete_asset, _complete_measurement, _complete_procedure, _resource_requirement, build_complete_experiment_plan
    _consumer(issues, validate_plan, payload['analysis_plan'], '/analysis_plan', 'analysis')
    for name, consumer in (('assets', _complete_asset), ('measurements', _complete_measurement),
            ('procedures', _complete_procedure), ('resource_requirements', _resource_requirement)):
        for index, row in enumerate(payload[name]):
            _consumer(issues, consumer, row, f'/{name}/{index}', OWNERS[name])
    steps = _ordered_steps(issues, payload['procedures'], '/procedures', 'procedures')
    for index, row in enumerate(payload['expected_artifacts']):
        if row['produced_by'] not in steps:
            _issue(issues, f'/expected_artifacts/{index}/produced_by', 'reference', 'Unknown producer step.', 'execution')
    _same(issues, {r['metric'] for r in payload['measurements']}, set(payload['metrics']), '/measurements', 'analysis')
    if payload['execution_target'] == 'subject_api':
        subject = payload['subject_api']
        _protocol_rules(subject, issues)
        for name in ('metrics', 'repetitions', 'stop_conditions'):
            _same(issues, subject[name], payload[name], '/subject_api/' + name, 'protocol')
    if issues:
        return issues
    body = {name: deepcopy(payload[name]) for name in CORE_FIELDS | set(fields) if name != 'upgrade_conditions'}
    if payload['execution_target'] == 'subject_api':
        body['subject_api'] = payload['subject_api']
    else:
        body.pop('execution_target')
    try:
        build_complete_experiment_plan(candidate_sha256=candidate_sha256 or payload.get('candidate_sha256', '0' * 64),
            method_sha256=method_sha256 or payload.get('method_sha256', '0' * 64), **body)
    except ArtifactValidationError as exc:
        _issue(issues, '/', 'final_contract', str(exc), None)
    return issues


def validate_assembled(payload, *, candidate_sha256=None, method_sha256=None):
    issues = diagnose_assembled(payload, candidate_sha256=candidate_sha256, method_sha256=method_sha256)
    if issues:
        raise PartContractError(issues)
    return payload


REVISION_PARTS = frozenset({'revision_manifest', 'revision_hypothesis', 'revision_method'})
REVISION_DEPENDENCIES = {
    'revision_manifest': (), 'revision_hypothesis': ('revision_manifest',),
    'revision_method': ('revision_manifest', 'revision_hypothesis'),
}


def _revision_fields(originals=None):
    from .proposal_skills import _HYPOTHESIS_MODEL_FIELDS, _METHOD_MODEL_FIELDS, _EXPERIMENT_MODEL_FIELDS
    fields = dict(hypothesis=_HYPOTHESIS_MODEL_FIELDS, method=_METHOD_MODEL_FIELDS,
        experiment=_EXPERIMENT_MODEL_FIELDS - {'experiment_scope', 'scope_reason'})
    originals=originals or {}
    if originals.get('preparation_contract')=='native-preparation/v1' or any(
            'preparation_requirements' in originals.get(key,{}) for key in ('method','experiment')):
        for key in ('method','experiment'):fields[key]=fields[key] | {'preparation_requirements'}
    return fields


def _revision_schema(part, dependencies):
    fields = _revision_fields(dependencies.get('originals'))
    if part == 'revision_manifest':
        return _object(dict(changed_fields=_object({name: _array(_text(enum=sorted(keys)), 0,
            len(keys), unique=True) for name, keys in fields.items()}),
            responses=_array(_object(dict(issue_id=_text(), response=_text())), identity='issue_id'),
            reason=_text(), scientific_manifest=_nullable(_scientific_manifest())),
            required={'changed_fields', 'responses', 'reason'})
    group = part.removeprefix('revision_')
    selected = dependencies['manifest']['changed_fields'][group]
    if not isinstance(selected, list) or not selected or not set(selected) <= fields[group]:
        raise ArtifactValidationError('Revision patch lacks a validated nonempty field manifest.')
    schema = {name: _text(65536 if name == 'formalism' else 4096) for name in fields[group]}
    for name in ('assumptions', 'unknowns', 'excluded_complexity', 'inputs', 'outputs'):
        if name in schema:
            schema[name] = _texts(empty=name not in {'inputs', 'outputs'})
    if 'preparation_requirements' in schema:
        schema['preparation_requirements']=_array(dict(type='object'),0)
    return _object({name: schema[name] for name in selected})


def _describe_v2(part, *, dependencies, work):
    kind = part.split('/')[0]
    if kind in REVISION_PARTS:
        schema = _revision_schema(kind, dependencies)
        return dict(schema_version=VERSION_V2, part=kind, output_schema=schema,
            owns=sorted(schema['properties']), depends_on=list(REVISION_DEPENDENCIES[kind]),
            source_bindings=['originals'] if kind == 'revision_manifest' else ['originals', 'manifest', 'effective'],
            harness_owned=['artifact identities', 'lineage', 'candidate_sha256', 'source metadata'],
            acceptance='Structural validity only. The independent scientific review remains required.')
    result = describe_part(kind, dependencies=dependencies, work=work)
    result['schema_version'] = VERSION_V2
    if kind == 'core':
        result['source_bindings'] = ['upstream.candidate', 'upstream.method']
        if dependencies.get('revision_base'):
            result['depends_on'] = ['revision_manifest', 'revision_hypothesis', 'revision_method']
    return result


def _manifest_rules(payload, dependencies, issues):
    owner = 'revision_manifest'
    originals = dependencies['originals']
    expected = [i['issue_id'] for i in originals['issues']]
    actual = [i['issue_id'] for i in payload['responses']]
    if len(actual) != len(expected) or set(actual) != set(expected):
        _issue(issues, '/responses', 'issue_binding', 'Respond exactly once to every original issue ID.', owner)
    changed = payload['changed_fields']
    if not any(changed.values()):
        _issue(issues, '/changed_fields', 'no_scientific_change',
            'The manifest must select an issue-bound scientific change.', None, kind='scientific_revision')
    selected = set(changed['experiment'])
    analysis = {'analysis_plan', 'measurements'}
    execution = {'assets', 'resource_requirements', 'expected_artifacts', 'procedures'}
    required = set()
    if changed['hypothesis'] or changed['method']:
        required |= (CORE_FIELDS - {'execution_target', 'upgrade_conditions'}) | analysis | execution | {'subject_api'}
    if selected & {'metrics', 'success_rule', 'failure_interpretation', 'inconclusive_interpretation'}:
        required |= analysis | {'subject_api'} | execution
    if selected & {'repetitions', 'stop_conditions', 'execution_target'}:
        required |= {'subject_api'} | execution
    if selected & analysis:
        required |= analysis
    if selected & execution:
        required |= execution
    if not required <= selected:
        _issue(issues, '/changed_fields/experiment', 'dependent_fields',
            'The selected revision requires dependent experiment fields: ' + ','.join(sorted(required - selected)), owner)
    scientific = payload.get('scientific_manifest')
    if scientific is None:
        return
    base = originals['experiment']
    from .proposal_composition import scientific_manifest_from_base
    old = scientific_manifest_from_base(base)
    checks = [
        ('subject_api', '/scientific_manifest/conditions', scientific['conditions'], old['conditions']),
        ('subject_api', '/scientific_manifest/sampling/planned_item_count',
            scientific['sampling']['planned_item_count'], old['sampling']['planned_item_count']),
        ('analysis_plan', '/scientific_manifest/sampling/unit_of_analysis',
            scientific['sampling']['unit_of_analysis'], old['sampling']['unit_of_analysis']),
        ('measurements', '/scientific_manifest/measurements', scientific['measurements'], old['measurements']),
        ('metrics', '/scientific_manifest/measurements', [r['metric'] for r in scientific['measurements']], base['metrics']),
    ]
    for field, path, value, frozen in checks:
        if field not in selected:
            _same(issues, value, frozen, path, owner)


def _merged_revision_patch(part, payload, dependencies):
    from .proposal_contracts import (build_hypothesis_candidate, build_method_design,
        validate_hypothesis_candidate, validate_method_design)
    from .skill_contracts import canonical_sha256
    originals = dependencies['originals']
    if part == 'revision_hypothesis':
        original = validate_hypothesis_candidate(originals['candidate'])
        if all(original[name] == value for name, value in payload.items()):
            return deepcopy(original)
        body = {k: deepcopy(v) for k, v in original.items() if k not in {'candidate_id', 'schema_version'}}
        body.update(deepcopy(payload))
        body.update(revision=original['revision'] + 1, parent_candidate_id=original['candidate_id'],
            trigger_reason='issue_bound_revision', status='revised')
        return build_hypothesis_candidate(**body)
    original = validate_method_design(originals['method'])
    candidate = validate_hypothesis_candidate(dependencies['effective']['candidate'])
    body = {k: deepcopy(v) for k, v in original.items() if k not in {'method_id', 'schema_version'}}
    body.update(deepcopy(payload))
    body['candidate_sha256'] = canonical_sha256(candidate)
    return build_method_design(schema_version=original['schema_version'], **body)


def _validate_v2(part, payload, dependencies, *, work):
    kind = part.split('/')[0]
    issues = []
    if kind not in REVISION_PARTS:
        validate_part(kind, payload, dependencies, work=work)
        if kind == 'core':
            from .proposal_contracts import validate_hypothesis_candidate, validate_method_design
            from .skill_contracts import canonical_sha256
            upstream = dependencies.get('upstream')
            if not isinstance(upstream, dict) or set(upstream) != {'candidate', 'method'}:
                _issue(issues, '/upstream', 'source_binding',
                    'The core requires the complete current candidate and method.', None, kind='dependency')
            else:
                _consumer(issues, validate_hypothesis_candidate, upstream['candidate'], '/upstream/candidate', None)
                _consumer(issues, validate_method_design, upstream['method'], '/upstream/method', None)
                if not issues and upstream['method']['candidate_sha256'] != canonical_sha256(upstream['candidate']):
                    _issue(issues, '/upstream/method/candidate_sha256', 'source_binding',
                        'The current method must bind the current complete candidate.', None, kind='dependency')
    else:
        _check(payload, _revision_schema(kind, dependencies), '', kind, issues)
        if not issues:
            if kind == 'revision_manifest':
                _manifest_rules(payload, dependencies, issues)
            else:
                try:
                    _merged_revision_patch(kind, payload, dependencies)
                except ArtifactValidationError as exc:
                    _issue(issues, '/', 'consumer_contract', str(exc), None, kind='scientific_revision')
    if issues:
        raise PartContractError(issues)
    return payload


def apply_revision_patch(part, payload, dependencies):
    """Merge authorized fields and rebuild identities using the final consumers."""
    if part not in {'revision_hypothesis', 'revision_method'}:
        raise ValueError('Only hypothesis and method patches produce upstream artifacts.')
    validate_part(part, payload, dependencies, contract_version=VERSION_V2)
    return _merged_revision_patch(part, payload, dependencies)



def rebind_revision_method(method, candidate):
    """Rebind an unchanged method after a hypothesis patch, without a model call."""
    from .proposal_contracts import build_method_design, validate_method_design, validate_hypothesis_candidate
    from .skill_contracts import canonical_sha256
    original = validate_method_design(method)
    candidate = validate_hypothesis_candidate(candidate)
    body = {k: deepcopy(v) for k, v in original.items() if k not in {'method_id', 'schema_version'}}
    return build_method_design(schema_version=original['schema_version'], **dict(body, candidate_sha256=canonical_sha256(candidate)))


def diagnose_linked(*, candidate, method, experiment, payload, issues, legacy_unowned_scientific=True):
    """Locate only known structural fields; opaque scientific failures have no owner."""
    diagnostics = []
    if not isinstance(payload, dict) or set(payload) != {'hypothesis', 'method', 'experiment', 'responses', 'reason'}:
        _issue(diagnostics, '/', 'linked_shape', 'Linked revision requires its five complete output groups.', None)
        return diagnostics
    originals = dict(candidate=candidate, method=method, experiment=experiment, issues=issues)
    fields = _revision_fields(originals)
    manifest = dict(changed_fields={name: list(value) if isinstance(value, dict) else []
        for name in fields for value in [payload[name]]}, responses=payload['responses'], reason=payload['reason'])
    response_schema = _revision_schema('revision_manifest', {})['properties']
    for field in ('responses', 'reason'):
        _check(payload[field], response_schema[field], '/' + field, 'revision_manifest', diagnostics)
    if not diagnostics and ({r['issue_id'] for r in payload['responses']} != {r['issue_id'] for r in issues}):
        _issue(diagnostics, '/responses', 'issue_binding', 'Respond exactly once to every original issue ID.', 'revision_manifest')
    effective = dict(candidate=deepcopy(candidate), method=deepcopy(method))
    for group, source in (('hypothesis', 'candidate'), ('method', 'method')):
        patch = payload[group]
        if patch is None:
            continue
        owner = 'revision_' + group
        if not isinstance(patch, dict) or not patch:
            _issue(diagnostics, '/', 'patch_shape', 'A selected scientific patch must be a nonempty object.', owner)
            continue
        extras = set(patch) - fields[group]
        for field in sorted(extras):
            _issue(diagnostics, '/' + field, 'extra_field', 'Only authorized scientific fields may be patched.', owner)
        if extras:
            continue
        dep = dict(originals=originals, manifest=manifest, effective=effective)
        try:
            validate_part(owner, patch, dep, contract_version=VERSION_V2)
            effective[source] = _merged_revision_patch(owner, patch, dep)
        except PartContractError as exc:
            diagnostics.extend(exc.issues)
    if diagnostics:
        return diagnostics
    try:
        effective['method'] = rebind_revision_method(effective['method'], effective['candidate'])
    except ArtifactValidationError as exc:
        _issue(diagnostics, '/', 'upstream_contract', str(exc), None, kind='scientific_revision')
        return diagnostics
    patch = payload['experiment']
    if patch is not None and (not isinstance(patch, dict) or not patch or not set(patch) <= fields['experiment']):
        _issue(diagnostics, '/', 'experiment_patch_shape', 'Experiment patch must contain only selected scientific fields.', None)
        return diagnostics
    assembled = dict(deepcopy(experiment), **deepcopy(patch or {}))
    if assembled.get('execution_target') == 'subject_api' and isinstance(assembled.get('subject_api'), dict):
        assembled['subject_api'].update({name: deepcopy(assembled[name]) for name in ('metrics', 'repetitions', 'stop_conditions')})
    from .skill_contracts import canonical_sha256
    found = diagnose_assembled(assembled, candidate_sha256=canonical_sha256(effective['candidate']),
        method_sha256=canonical_sha256(effective['method']))
    diagnostics.extend(dict(row, kind='scientific_revision') if legacy_unowned_scientific and row['owner'] is None else row for row in found)
    if diagnostics:
        return diagnostics
    from .exploration_design import revise_linked_design
    try:
        revise_linked_design(candidate=candidate, method=method, experiment=experiment, payload=payload, issues=issues)
    except ArtifactValidationError as exc:
        _issue(diagnostics, '/', 'linked_contract', str(exc), None, kind='scientific_revision')
    return diagnostics

# V3 keeps authoritative inherited values out of the model's authoring object.
VERSION_V3 = 'edara.proposal-part-contract/v3'
VERSION_V4 = 'edara.proposal-part-contract/v4'
REPAIR_SCHEMA = 'edara.proposal-field-repair/v1'


def _without(schema, names):
    result = deepcopy(schema)
    for name in names:
        result['properties'].pop(name, None)
    result['required'] = [name for name in result['required'] if name not in names]
    return result


def describe_authoring(part, *, dependencies=None, work=None):
    kind = part.split('/')[0]
    result = _describe_v2(kind, dependencies=dependencies or {}, work=work)
    result['schema_version'] = VERSION_V3
    schema = result['output_schema']
    inherited = {}
    if kind == 'analysis':
        # New operations use the native analysis contract; historical variants
        # remain supported by their original part versions.
        schema['properties']['analysis_plan'] = _without(
            _analysis_schema()['properties']['analysis_plan']['oneOf'][-1],
            {'schema_version', 'unit_of_analysis'})
        schema['properties']['measurements']['items'] = _without(_measurement(), {'definition'})
        inherited = {'/analysis_plan/schema_version': 'edara.api-analysis-plan/v2',
            '/analysis_plan/unit_of_analysis': 'scientific_manifest.sampling.unit_of_analysis',
            '/measurements/*/definition': 'scientific_manifest.measurements[metric].definition'}
    elif kind == 'protocol':
        schema['properties']['protocol'] = _without(schema['properties']['protocol'], {'schema_version'})
        inherited = {'/protocol/schema_version': ('edara.subject-api-experiment/v3'
            if (dependencies or {}).get('authoring_capabilities') else 'edara.subject-api-experiment/v2'),
            '/protocol/conditions/*/instruction': 'scientific_manifest.conditions[condition_id].definition'}
    elif kind == 'procedures':
        schema['properties']['procedures']['items'] = _without(
            schema['properties']['procedures']['items'], {'operation', 'depends_on', 'outputs'})
        inherited = {f'/procedures/*/{name}': f'work[step_id].{name}'
            for name in ('operation', 'depends_on', 'outputs')}
    if kind=='execution' and (dependencies or {}).get('preparation_contract')=='native-preparation/v1':
        from .preparation import requirement_contract
        schema['properties']['preparation_requirements']=dict(type='array',minItems=0,
            items=dict(type='object',additionalProperties=True),declaration_contract=requirement_contract(),
            instruction='Declare collection prerequisites only. Missing inputs for this design require method revision.')
        schema['required']=sorted([*schema['required'],'preparation_requirements'])
        result['preparation_contract']='native-preparation/v1'
    result['inherited_bindings'] = inherited
    if (dependencies or {}).get('prepared_subject_data') is not None:
        if kind == 'protocol':
            schema['properties']['protocol'] = _without(schema['properties']['protocol'], {'materials'})
            schema = _without(schema, {'item_manifest'})
            result['output_schema'] = schema
            inherited.update({'/protocol/materials': 'prepared_subject_data.data.materials',
                '/item_manifest': 'prepared_subject_data.data.items'})
        if kind == 'analysis':
            inherited.update({'/analysis_plan/oracle_parameters/population': 'prepared_subject_data.data.truths',
                '/analysis_plan/oracle_parameters/truth_kind': 'prepared_subject_data.data.truth_kind'})
    result['instruction'] = ('Return only authored fields. Inherited fields are materialized by code; '
        'stable IDs are references and must cover the frozen manifest exactly. '
        'Request scientific revision if the frozen definitions cannot support the intended analysis.')
    return result


def authoring_projection(part, candidate):
    """Explicit projection for provenance/recovery; never marks a source valid."""
    kind = part.split('/')[0]
    result = deepcopy(candidate)
    if not isinstance(result, dict):
        return result
    if kind == 'analysis':
        if isinstance(result.get('analysis_plan'), dict):
            for name in ('schema_version', 'unit_of_analysis'):
                result['analysis_plan'].pop(name, None)
        if isinstance(result.get('measurements'), list):
            for row in result['measurements']:
                if isinstance(row, dict):
                    row.pop('definition', None)
    elif kind == 'protocol' and isinstance(result.get('protocol'), dict):
        result['protocol'].pop('schema_version', None)
    elif kind == 'procedures' and isinstance(result.get('procedures'), list):
        for row in result['procedures']:
            if isinstance(row, dict):
                for name in ('operation', 'depends_on', 'outputs'):
                    row.pop(name, None)
    return result


def materialize_part(part, authored, dependencies=None, *, work=None):
    """Validate authoring shape, copy frozen bindings, then use the full consumer."""
    kind = part.split('/')[0]
    dependencies = dependencies or {}
    issues = []
    _check(authored, describe_authoring(kind, dependencies=dependencies, work=work)['output_schema'],
        '', kind, issues)
    if issues:
        raise PartContractError(issues)
    result = deepcopy(authored)
    if kind == 'analysis':
        from .api_analysis import PLAN_SCHEMA_V2
        scientific = dependencies['scientific_manifest']
        expected = [row['metric'] for row in scientific['measurements']]
        actual = [row['metric'] for row in result['measurements']]
        _same(issues, actual, expected, '/measurements', kind)
        if issues:
            raise PartContractError(issues)
        result['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2,
            unit_of_analysis=scientific['sampling']['unit_of_analysis'])
        prepared = dependencies.get('prepared_subject_data')
        if prepared is not None:
            from .prepared_subject_data import population
            from .probability_analysis_v2 import REGISTRY_ID, validate_authoring_shape
            plan = result['analysis_plan']
            if plan['oracle_registry_id'] != REGISTRY_ID or {'population', 'truth_kind'} & plan['oracle_parameters'].keys():
                raise PartContractError([dict(path='/analysis_plan/oracle_parameters', code='prepared_truth_binding',
                    message='Use probability v2 and omit inherited population/truth_kind.', owner=kind, kind='structural')])
            plan['oracle_parameters'].update(population=population(prepared['data']), truth_kind=prepared['data']['truth_kind'])
            validate_authoring_shape(plan['oracle_parameters'])
        for row, frozen in zip(result['measurements'], scientific['measurements']):
            row['definition'] = frozen['definition']
    elif kind == 'protocol':
        from .subject_api import SUBJECT_EXPERIMENT_SCHEMA_V2
        result['protocol']['schema_version'] = ('edara.subject-api-experiment/v3'
            if dependencies.get('authoring_capabilities') else SUBJECT_EXPERIMENT_SCHEMA_V2)
        prepared = dependencies.get('prepared_subject_data')
        if prepared is not None:
            result['protocol']['materials'] = deepcopy(prepared['data']['materials'])
            result['item_manifest'] = [dict(item_id=row['item_id'], instruction=row['prompt'],
                ground_truth_rule='Use the independently source-verified prepared truth.') for row in prepared['data']['items']]
    elif kind == 'procedures':
        expected = [row['step_id'] for row in (work or [])]
        actual = [row['step_id'] for row in result['procedures']]
        _same(issues, actual, expected, '/procedures', kind)
        if issues:
            raise PartContractError(issues)
        for row, frozen in zip(result['procedures'], work):
            row.update({name: deepcopy(frozen[name]) for name in ('operation', 'depends_on', 'outputs')})
    checked=result
    if kind=='execution' and dependencies.get('preparation_contract')=='native-preparation/v1':
        from .preparation import requirements
        from .store_v2 import StateStoreError
        try:requirements(result.get('preparation_requirements'),experiment=True)
        except StateStoreError as error:
            raise PartContractError([dict(path='/preparation_requirements',code='preparation_contract',
                message=str(error),owner='execution',kind='structural')]) from error
        checked={k:v for k,v in result.items() if k!='preparation_requirements'}
    validate_part(kind, checked, dependencies, work=work, contract_version=VERSION_V2)
    return result


def _pointer_parts(path):
    if not isinstance(path, str) or not path.startswith('/') or path == '/':
        raise ArtifactValidationError('Field repair requires a non-root JSON pointer.')
    return [piece.replace('~1', '/').replace('~0', '~') for piece in path[1:].split('/')]


def _pointer_parent(value, path):
    pieces = _pointer_parts(path)
    parent = value
    try:
        for piece in pieces[:-1]:
            parent = parent[int(piece)] if isinstance(parent, list) else parent[piece]
        key = int(pieces[-1]) if isinstance(parent, list) else pieces[-1]
        if not isinstance(parent, (dict, list)):
            raise TypeError()
        return parent, key
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise ArtifactValidationError('Field repair path has no stable parent: ' + path) from exc


def _owned_repair_path(kind, path):
    pieces = _pointer_parts(path)
    if kind == 'analysis':
        if pieces[:2] in (['analysis_plan', 'unit_of_analysis'], ['analysis_plan', 'schema_version']):
            return False
        if len(pieces) >= 3 and pieces[0] == 'measurements' and pieces[2] in {'metric', 'definition'}:
            return False
    if kind == 'protocol' and (pieces[:2] == ['protocol', 'schema_version']
            or len(pieces) >= 4 and pieces[:2] == ['protocol', 'conditions']
                and pieces[3] in {'condition_id', 'instruction'}):
        return False
    if kind == 'procedures' and len(pieces) >= 3 and pieces[2] in {'step_id', 'operation', 'depends_on', 'outputs'}:
        return False
    return True


def _reference_list(kind, dependencies, work):
    if kind == 'analysis' and 'scientific_manifest' in dependencies:
        return '/measurements', 'metric', [r['metric'] for r in dependencies['scientific_manifest']['measurements']]
    if kind == 'protocol' and 'scientific_manifest' in dependencies:
        return '/protocol/conditions', 'condition_id', [r['condition_id'] for r in dependencies['scientific_manifest']['conditions']]
    if kind in {'items', 'procedures'} and work is not None:
        identity = 'item_id' if kind == 'items' else 'step_id'
        return '/' + kind, identity, [r[identity] for r in work]
    return None


def _reference_permissions(base, issue, binding):
    """Diagnosed references can name only the existing authoritative identities."""
    from .skill_contracts import canonical_sha256
    if binding is None:
        return None
    container, identity, expected = binding
    path = issue['path']
    pieces, prefix = _pointer_parts(path), _pointer_parts(container)
    leaf = len(pieces) == len(prefix) + 2 and pieces[:len(prefix)] == prefix and pieces[-1] == identity
    if path != container and not leaf:
        return None
    parent, key = _pointer_parent(base, container)
    rows = parent.get(key) if isinstance(parent, dict) else parent[key]
    if path == container:
        # Correct-position rows remain untouched. A mistyped reference is a
        # leaf replacement; reordering/coverage needs a constrained whole list.
        if (isinstance(rows, list) and len(rows) == len(expected)
                and all(isinstance(row, dict) for row in rows)
                and all(row.get(identity) == wanted or row.get(identity) not in expected
                        for row, wanted in zip(rows, expected))):
            values = {f'{container}/{index}/{identity}': wanted
                for index, (row, wanted) in enumerate(zip(rows, expected)) if row.get(identity) != wanted}
            if values:
                return values, None
        retained = {}
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get(identity) in expected:
                name = row[identity]
                if name in retained:
                    raise ArtifactValidationError('Ambiguous duplicate references require a precise row diagnostic.')
                retained[name] = canonical_sha256(row)
        return {}, dict(path=container, identity=identity, expected=expected, retained=retained)
    if leaf:
        try:
            index = int(pieces[-2])
            wanted = expected[index] if index >= 0 else None
        except (ValueError, IndexError):
            raise ArtifactValidationError('Reference repair index is outside its frozen manifest.')
        if wanted is None:
            raise ArtifactValidationError('Reference repair index is outside its frozen manifest.')
        return {path: wanted}, None
    return None


def field_repair_plan(part, candidate, diagnostics, *, source_call_id, dependencies,
                      work=None, inherited_confirmation=False, materialized_base=False):
    """The executor derives permissions; the model cannot grant itself paths."""
    from .skill_contracts import canonical_sha256
    kind = part.split('/')[0]
    project = inherited_confirmation or materialized_base
    base = authoring_projection(kind, candidate) if project else deepcopy(candidate)
    if not isinstance(base, dict):
        raise ArtifactValidationError('A field repair requires one parsed candidate object.')
    paths, removals = set(), set()
    reference_values, reference_lists = {}, {}
    if inherited_confirmation:
        if kind != 'analysis':
            raise ArtifactValidationError('Legacy inherited-definition confirmation is only defined for analysis.')
        # These are the owned fields whose meaning depends on the frozen unit
        # and metric definitions. Identities, definitions and scope stay fixed.
        paths.update('/analysis_plan/' + name for name in (
            'question', 'metrics', 'comparisons', 'uncertainty', 'missing_data_rule',
            'critical_quantities', 'external_validation_cases', 'oracle_registry_id', 'oracle_parameters'))
        for index, row in enumerate(base.get('measurements', [])):
            if not isinstance(row, dict):
                raise ArtifactValidationError('Inherited analysis has no stable measurement rows.')
            paths.update(f'/measurements/{index}/' + name for name in ('inputs', 'aggregation', 'interpretation'))
    else:
        for issue in diagnostics:
            path = issue.get('path')
            if issue.get('owner') != kind or issue.get('kind') != 'structural' or path in {None, '/', kind}:
                raise ArtifactValidationError('Field repair has no precise structural owner.')
            reference = (_reference_permissions(base, issue, _reference_list(kind, dependencies, work))
                if issue['code'] != 'extra_field' else None)
            if reference is not None:
                values, coverage = reference
                reference_values.update(values)
                paths.update(values)
                if coverage:
                    paths.add(coverage['path'])
                    reference_lists[coverage['path']] = coverage
                continue
            if issue['code'] != 'extra_field' and not _owned_repair_path(kind, path):
                raise ArtifactValidationError('Frozen bindings require their owning scientific revision.')
            _pointer_parent(base, path)
            (removals if issue['code'] == 'extra_field' else paths).add(path)
    # A parent replacement cannot silently open fields independently frozen
    # inside it. The final diff check below also checks every changed leaf.
    all_paths = sorted(paths | removals)
    if any(a != b and b.startswith(a + '/') for a in all_paths for b in all_paths):
        raise ArtifactValidationError('Field repair permissions overlap.')
    return dict(schema_version=REPAIR_SCHEMA, part=kind, base_candidate_sha256=canonical_sha256(candidate),
        candidate_source_call_id=source_call_id, base_candidate=deepcopy(candidate),
        allowed_paths=sorted(paths), allowed_removals=sorted(removals),
        allowed_reference_values=reference_values, reference_list_constraints=reference_lists,
        dependencies_sha256=canonical_sha256(dependencies), work_sha256=canonical_sha256(work),
        confirmation_required=bool(inherited_confirmation), project_materialized_base=bool(project))


def apply_field_replacements(part, response, plan):
    """Apply complete values to an immutable baseline, never partial JSON."""
    from .skill_contracts import canonical_sha256
    from .proposal_composition import _changed_paths
    fields = {'base_candidate_sha256', 'replacements', 'remove_paths', 'confirmed_frozen_dependencies'}
    if not isinstance(response, dict) or set(response) != fields:
        raise ArtifactValidationError('Field repair response requires its four exact fields.')
    if response['base_candidate_sha256'] != plan['base_candidate_sha256']:
        raise ArtifactValidationError('Field repair baseline differs.')
    if canonical_sha256(plan['base_candidate']) != plan['base_candidate_sha256']:
        raise ArtifactValidationError('Field repair baseline hash differs.')
    if type(response['confirmed_frozen_dependencies']) is not bool or not response['confirmed_frozen_dependencies']:
        raise ArtifactValidationError('Field repair must explicitly confirm the frozen dependencies.')
    rows, removals = response['replacements'], response['remove_paths']
    if not isinstance(rows, list) or not isinstance(removals, list):
        raise ArtifactValidationError('Field replacements and removals must be lists.')
    paths = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'path', 'value'} or row['path'] not in plan['allowed_paths']:
            raise ArtifactValidationError('Field repair attempted an unauthorized replacement.')
        paths.append(row['path'])
    if any(path not in plan['allowed_removals'] for path in removals):
        raise ArtifactValidationError('Field repair attempted an unauthorized removal.')
    if len(set([*paths, *removals])) != len(paths) + len(removals):
        raise ArtifactValidationError('Field repair repeats a path.')
    kind = part.split('/')[0]
    base = (authoring_projection(kind, plan['base_candidate']) if plan['project_materialized_base']
            else deepcopy(plan['base_candidate']))
    result = deepcopy(base)
    for row in rows:
        parent, key = _pointer_parent(result, row['path'])
        if isinstance(parent, list) and not 0 <= key < len(parent):
            raise ArtifactValidationError('Field repair cannot extend or reorder a list by index.')
        if row['path'] in plan['allowed_reference_values'] and row['value'] != plan['allowed_reference_values'][row['path']]:
            raise ArtifactValidationError('Reference repair must use the exact frozen identity.')
        coverage = plan['reference_list_constraints'].get(row['path'])
        if coverage:
            replacement = row['value']
            if (not isinstance(replacement, list) or any(not isinstance(item, dict) for item in replacement)
                    or [item.get(coverage['identity']) for item in replacement] != coverage['expected']):
                raise ArtifactValidationError('Reference list repair must cover the frozen identities in order.')
            for item in replacement:
                name = item[coverage['identity']]
                if name in coverage['retained'] and canonical_sha256(item) != coverage['retained'][name]:
                    raise ArtifactValidationError('Reference list repair changed an unaffected scientific row.')
        parent[key] = deepcopy(row['value'])
    for path in removals:
        parent, key = _pointer_parent(result, path)
        if not isinstance(parent, dict) or key not in parent:
            raise ArtifactValidationError('Only an explicitly diagnosed extra object field can be removed.')
        del parent[key]
    if (plan['project_materialized_base'] and kind == 'core'
            and result.get('scientific_manifest') != base.get('scientific_manifest')):
        raise ArtifactValidationError('Accepted scientific scope requires a scientific revision.')
    for path in _changed_paths(base, result):
        reference_change = path in plan['allowed_reference_values'] or any(
            path == permitted or path.startswith(permitted + '/') for permitted in plan['reference_list_constraints'])
        if path not in removals and not reference_change and not _owned_repair_path(kind, path):
            raise ArtifactValidationError('Field repair changed a frozen identity or inherited value.')
        if not any(path == allowed or path.startswith(allowed + '/') for allowed in [*paths, *removals]):
            raise ArtifactValidationError('Field repair changed an unreported field.')
    return result
