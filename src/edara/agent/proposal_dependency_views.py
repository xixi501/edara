"""Exact source packets and reviewed dependency projections for Proposal v6."""
from copy import deepcopy
from .skill_contracts import canonical_sha256 as digest
from .store_v2 import StateStoreError

INVENTORY = 'edara.proposal-source-inventory/v1'
DECLARATION = 'edara.proposal-dependency-declaration/v1'
COVERAGE = 'edara.proposal-dependency-coverage/v1'
TASK_VIEW = 'edara.proposal-step-task-view/v1'


def inventory(original_inputs, dependencies):
    """Partition schema-owned values, never infer scientific relevance from prose."""
    deps = deepcopy(dependencies)
    units = []
    def add(path, value, intrinsic=()):
        units.append(dict(source_id='s' + str(len(units)), path=path,
            value_sha256=digest(value), value=deepcopy(value), intrinsic_steps=list(intrinsic)))
    design = deps['design']
    if 'analysis_plan' in design:
        add(['design', 'analysis_plan'], design.pop('analysis_plan'))
    for index, row in enumerate(design.pop('measurements', [])):
        add(['design', 'measurements', index], row)
    subject = design.get('subject_api')
    if subject is not None:
        design.pop('subject_api')
        protocol = {k: v for k, v in subject.items() if k != 'items'}
        add(['design', 'subject_api'], protocol)
        for index, row in enumerate(subject.get('items', [])):
            add(['design', 'subject_api', 'items', index], row)
    execution = deps['execution_manifest']
    steps = deepcopy(execution['procedure_manifest'])
    for field in ('assets', 'resource_requirements', 'expected_artifacts', 'procedure_manifest'):
        for index, row in enumerate(execution[field]):
            intrinsic = [row['step_id']] if field == 'procedure_manifest' else []
            add(['execution_manifest', field, index], row, intrinsic)
    execution_global = {key: deepcopy(value) for key, value in execution.items()
        if key not in {'assets', 'resource_requirements', 'expected_artifacts', 'procedure_manifest'}}
    deps['execution_manifest'] = dict(execution_global, procedure_manifest=[
        {k: deepcopy(row[k]) for k in ('step_id', 'operation', 'depends_on', 'outputs')}
        for row in steps])
    body = dict(schema_version=INVENTORY, original_inputs_sha256=digest(original_inputs),
        dependencies_sha256=digest(dependencies), global_dependencies=deps,
        steps=steps, sources=units)
    body['inventory_sha256'] = digest(body)
    return body


def validate_inventory(value, original_inputs, dependencies):
    if value != inventory(original_inputs, dependencies):
        raise StateStoreError('Proposal source inventory differs from its complete authority.')
    return value


def registry(value):
    return [{k: deepcopy(row[k]) for k in ('source_id', 'path', 'value_sha256', 'intrinsic_steps')}
        for row in value['sources']]


def source_packet(value, original_inputs, dependencies, source_ids):
    if len(set(source_ids)) != len(source_ids):
        raise StateStoreError('Dependency source packet repeats an identity.')
    table = {r['source_id']: r for r in value['sources']}
    if not source_ids or any(key not in table for key in source_ids):
        raise StateStoreError('Dependency source packet has an unknown or empty identity set.')
    # All step instructions remain visible while relevance is being decided.
    global_deps = deepcopy(value['global_dependencies'])
    global_deps['execution_manifest'] = deepcopy(dependencies['execution_manifest'])
    return dict(original_inputs=deepcopy(original_inputs), dependencies=global_deps,
        source_inventory_sha256=value['inventory_sha256'], source_registry=registry(value),
        source_packet=[deepcopy(table[key]) for key in source_ids])


def declaration_contract(source_ids):
    return dict(schema_version=DECLARATION, bindings='One {source_id,scope,step_ids,requires} per supplied source in order. '
        'scope is global or steps. For global, step_ids is []; otherwise list a nonempty unique subset of frozen step_id values. '
        'requires lists source_id dependencies. If relevance or cross-source effects are uncertain, choose global. '
        'Never change source values or frozen step responsibilities.', source_ids=list(source_ids))


def validate_declaration(payload, value, source_ids):
    if not isinstance(payload, dict) or set(payload) != {'bindings'} or not isinstance(payload['bindings'], list):
        raise StateStoreError('Dependency declaration requires exactly bindings.')
    rows = payload['bindings']
    if [r.get('source_id') if isinstance(r, dict) else None for r in rows] != list(source_ids):
        raise StateStoreError('Dependency declaration must cover its exact source packet in order.')
    table = {r['source_id']: r for r in value['sources']}
    steps = {r['step_id'] for r in value['steps']}
    for row in rows:
        if set(row) != {'source_id', 'scope', 'step_ids', 'requires'} or row['scope'] not in {'global', 'steps'}:
            raise StateStoreError('Dependency declaration fields differ.')
        for field, allowed in (('step_ids', steps), ('requires', set(table))):
            items = row[field]
            if not isinstance(items, list) or any(not isinstance(x, str) or x not in allowed for x in items) or len(set(items)) != len(items):
                raise StateStoreError('Dependency declaration contains an invalid reference.')
        if (row['scope'] == 'global') != (row['step_ids'] == []):
            raise StateStoreError('Dependency scope and consumer identities differ.')
        if row['scope'] == 'steps' and not set(table[row['source_id']]['intrinsic_steps']) <= set(row['step_ids']):
            raise StateStoreError('A step must receive its complete frozen instruction.')
    return payload


def coverage_contract(source_ids):
    return dict(schema_version=COVERAGE, exact_fields=['checked_ids', 'issues'],
        checked_ids=list(source_ids), issues='List of {source_id,reason}. Assess each complete source against all frozen step '
        'responsibilities, globals and the candidate declaration. Missing consumers, missing cross-source dependencies, '
        'unresolved scientific relevance or unavailable necessary sources are blocking issues. Do not rewrite the declaration. '
        'An empty issue list attests that every listed source has sufficient consumers and dependencies.')


def validate_coverage(payload, source_ids):
    if (not isinstance(payload, dict) or set(payload) != {'checked_ids', 'issues'}
            or payload['checked_ids'] != list(source_ids) or not isinstance(payload['issues'], list)):
        raise StateStoreError('Dependency coverage must explicitly inspect every source once in order.')
    for row in payload['issues']:
        if (not isinstance(row, dict) or set(row) != {'source_id', 'reason'}
                or row['source_id'] not in source_ids or not isinstance(row['reason'], str) or not row['reason'].strip()):
            raise StateStoreError('Dependency coverage finding differs.')
    return payload


def reviewed_bindings(value, proofs):
    rows = []
    expected = [r['source_id'] for r in value['sources']]
    for proof in proofs:
        source_ids = proof['source_ids']
        validate_declaration(proof['declaration'], value, source_ids)
        validate_coverage(proof['coverage'], source_ids)
        if proof['coverage']['issues']:
            raise StateStoreError('Dependency coverage has unresolved scientific findings.')
        if proof['inventory_sha256'] != value['inventory_sha256']:
            raise StateStoreError('Dependency coverage belongs to another authority.')
        rows.extend(proof['declaration']['bindings'])
    if [r['source_id'] for r in rows] != expected:
        raise StateStoreError('Reviewed declarations do not cover the entire frozen source inventory.')
    return rows


def task_view(value, proofs, step_ids):
    steps = {r['step_id'] for r in value['steps']}
    if not step_ids or len(set(step_ids)) != len(step_ids) or not set(step_ids) <= steps:
        raise StateStoreError('Task view work identities differ.')
    rows = reviewed_bindings(value, proofs)
    selected = {r['source_id'] for r in rows if r['scope'] == 'global' or set(r['step_ids']) & set(step_ids)}
    by_id = {r['source_id']: r for r in rows}
    while True:
        expanded = selected | {key for source_id in selected for key in by_id[source_id]['requires']}
        if expanded == selected:
            break
        selected = expanded
    sources = [deepcopy(r) for r in value['sources'] if r['source_id'] in selected]
    return dict(schema_version=TASK_VIEW, inventory_sha256=value['inventory_sha256'],
        dependencies_sha256=value['dependencies_sha256'], step_ids=list(step_ids),
        global_dependencies=deepcopy(value['global_dependencies']), selected_sources=sources,
        coverage_sha256=digest(proofs))


def validate_task_view(view, value, proofs, step_ids):
    if view != task_view(value, proofs, step_ids):
        raise StateStoreError('Step task view omits or alters a reviewed dependency.')
    return view


def task_view_capacity_bound(value, step_ids, *, all_sources=False, known_bindings=None):
    """Pure capacity envelope, never a declaration or coverage authorization."""
    known = known_bindings or {}
    selected_ids = {row['source_id'] for row in value['sources']
        if all_sources or set(row['intrinsic_steps']) & set(step_ids)}
    selected_ids |= {key for key,row in known.items() if row['scope'] == 'global' or set(row['step_ids']) & set(step_ids)}
    while True:
        expanded = selected_ids | {source for key in selected_ids if key in known for source in known[key]['requires']}
        if expanded == selected_ids:
            break
        selected_ids = expanded
    selected = [deepcopy(row) for row in value['sources'] if row['source_id'] in selected_ids]
    return dict(schema_version=TASK_VIEW, inventory_sha256=value['inventory_sha256'],
        dependencies_sha256=value['dependencies_sha256'], step_ids=list(step_ids),
        global_dependencies=deepcopy(value['global_dependencies']), selected_sources=selected,
        coverage_sha256='0' * 64)
