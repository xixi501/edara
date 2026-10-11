"""Exact, independently source-checked preparation data for Subject collection."""
from copy import deepcopy
import csv
import hashlib
import io
import json

from .store_v2 import ObjectRef, StateRef, StateStoreError
from .resources import exact, string
from .preparation import sha, artifact_sha256
from .contracts import canonical_json_bytes

CONFIG = 'edara.prepared-subject-data-config/v1'
SCHEMA = 'edara.prepared-subject-data/v1'
SUBJECT_SCHEMA = 'edara.subject-api-experiment/v4'
BINDING = 'edara.prepared-subject-binding/v1'


def configuration():
    return dict(schema_version=CONFIG, data_schema=SCHEMA, max_items=256,
        max_bytes=1048576, source_formats=['csv', 'tsv', 'json', 'jsonl'])


def validate_config(value):
    if value != configuration():
        raise StateStoreError('Unsupported prepared Subject data configuration.')
    return deepcopy(value)


def effective(view):
    root = view.get('task', 'root')
    if root is None:
        return None
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    value = config.get('prepared_subject_data')
    return None if value is None else validate_config(value)


def contract(*, limits=False):
    result = dict(schema_version=SCHEMA,
        requirement='The Method must declare exactly one JSON output with this schema, required_before=experiment_design, '
            'visibility=authors_only, and a json_equals acceptance for pointer [schema_version]. '
            'Use acquired source files. Choose the sample, visible information and label mapping scientifically; '
            'do not invent outcomes or per-item probabilities. Preparation must independently preserve source rows.',
        fields=dict(materials='Nonempty list of Subject-visible strings without labels.',
            items='1..256 unique {item_id,prompt}; these are copied exactly into collection.',
            truth_kind='observed_binary_outcome or known_generative_probability',
            truths='One {item_id,outcome,generative_probability,source} per item, in the same order. '
                'outcome is 0/1. generative_probability must be null for observed labels.',
            source='Exactly {input_path,format,row_index,outcome_column,outcome_mapping,probability_column}. '
                'format is csv/tsv/json/jsonl; JSON must contain a list of row objects. row_index is zero-based '
                'excluding CSV header. outcome_mapping is a list of {value,outcome}; preserve source value types. '
                'probability_column is null for observed labels, otherwise an existing numeric source column.'))
    if limits:
        result['limits'] = {key:configuration()[key] for key in ('max_bytes','max_items')}
    return result


def explicit_limits_recovery(view, feedback):
    """One new author contract for the previously undisclosed byte ceiling."""
    capability = 'proposal.method.design'
    if (feedback.get('capability_id') != capability or feedback.get('prepared_ref') is None
            or feedback['errors'].get('response') != 'Prepared Subject data must be bounded JSON, authors_only, required before experiment_design.'):
        return False
    prepared = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
    if prepared['skill_spec']['skill_version'] != 'v3':return False
    from .stage_checkpoints import effective_skill_specs
    if not any(s['capability_id']==capability and s['skill_version'] in {'v4','v5'} for s in effective_skill_specs(view)):return False
    from .output_feedback import previous_output
    value = previous_output(view, feedback)
    if not isinstance(value,dict) or not isinstance(value.get('payload'),dict):return False
    matches = [(r,path) for r in value['payload'].get('preparation_requirements',[])
        for path in declared_paths({'requirement':r})]
    if len(matches)!=1:return False
    requirement,path=matches[0]
    output=next(row for row in requirement['outputs'] if row['path']==path)
    if (requirement['required_before']!='experiment_design' or requirement['visibility']!='authors_only'
            or output['format']!='json' or type(output['max_bytes']) is not int
            or output['max_bytes']<=configuration()['max_bytes']):return False
    from .execution_state import read_skill_executions
    return not any(e['skill_invocation']['capability_id']==capability
        and e['skill_spec']['skill_version'] in {'v4','v5'}
        and e['skill_invocation']['inputs']==prepared['invocation']['inputs'] for e in read_skill_executions(view))


def validate(value):
    from .subject_api import _name
    from .probability_analysis_v2 import TRUTH_KINDS
    exact(value, {'schema_version', 'materials', 'items', 'truth_kind', 'truths'}, 'Prepared Subject data')
    if value['schema_version'] != SCHEMA or value['truth_kind'] not in TRUTH_KINDS:
        raise StateStoreError('Prepared Subject data has an unsupported schema or truth kind.')
    if len(canonical_json_bytes(value)) > configuration()['max_bytes']:
        raise StateStoreError('Prepared Subject data exceeds its frozen byte bound.')
    if not isinstance(value['materials'], list) or not 1 <= len(value['materials']) <= 256:
        raise StateStoreError('Subject-visible materials must be explicit.')
    for text in value['materials']:
        string(text, 'Subject material')
    if not isinstance(value['items'], list) or not 1 <= len(value['items']) <= 256:
        raise StateStoreError('Prepared Subject items must be bounded and nonempty.')
    ids = []
    for row in value['items']:
        exact(row, {'item_id', 'prompt'}, 'Prepared Subject item')
        _name(row['item_id']); string(row['prompt'], 'Subject prompt')
        ids.append(row['item_id'])
    if len(ids) != len(set(ids)) or not isinstance(value['truths'], list) or len(value['truths']) != len(ids):
        raise StateStoreError('Prepared Subject IDs and truths must have one-to-one coverage.')
    source_rows = set()
    for item_id, row in zip(ids, value['truths']):
        exact(row, {'item_id', 'outcome', 'generative_probability', 'source'}, 'Prepared truth')
        if row['item_id'] != item_id or type(row['outcome']) is not int or row['outcome'] not in {0, 1}:
            raise StateStoreError('Prepared truth identity or binary label differs.')
        source = row['source']
        exact(source, {'input_path', 'format', 'row_index', 'outcome_column', 'outcome_mapping', 'probability_column'}, 'Truth source')
        from .container_execution import relative_file
        relative_file(source['input_path']); string(source['outcome_column'], 'Outcome column')
        if (source['format'] not in configuration()['source_formats']
                or type(source['row_index']) is not int or source['row_index'] < 0):
            raise StateStoreError('Prepared truth needs a supported exact source row.')
        location = (source['input_path'], source['row_index'])
        if location in source_rows:
            raise StateStoreError('Prepared items cannot present one source row as distinct samples.')
        source_rows.add(location)
        mapping = source['outcome_mapping']
        if not isinstance(mapping, list) or not mapping:
            raise StateStoreError('Outcome mapping must be explicit.')
        seen = set()
        for pair in mapping:
            exact(pair, {'value', 'outcome'}, 'Outcome mapping')
            if type(pair['outcome']) is not int or pair['outcome'] not in {0, 1}:
                raise StateStoreError('Outcome mapping requires binary labels.')
            key = canonical_json_bytes(pair['value'])
            if key in seen:
                raise StateStoreError('Outcome mapping repeats a source value.')
            seen.add(key)
        if value['truth_kind'] == 'observed_binary_outcome':
            if row['generative_probability'] is not None or source['probability_column'] is not None:
                raise StateStoreError('Observed labels cannot be assigned invented generative probabilities.')
        else:
            from .probability_statistics import _probability
            _probability(row['generative_probability'], 'Source probability')
            string(source['probability_column'], 'Source probability column')
    return deepcopy(value)


def declared_paths(spec):
    return sorted({rule['path'] for rule in spec['requirement']['acceptance']
        if rule['kind'] == 'json_equals' and rule['pointer'] == ['schema_version'] and rule['expected'] == SCHEMA})


def validate_method(method):
    from edara.errors import ArtifactValidationError
    matches = [(requirement, path) for requirement in method.get('preparation_requirements', [])
        for path in declared_paths({'requirement': requirement})]
    if len(matches) != 1:
        raise ArtifactValidationError('Method must declare exactly one prepared Subject data output with its schema acceptance.')
    requirement, path = matches[0]
    output = next(row for row in requirement['outputs'] if row['path'] == path)
    if (requirement['required_before'] != 'experiment_design' or requirement['visibility'] != 'authors_only'
            or output['format'] != 'json' or output['max_bytes'] > configuration()['max_bytes']):
        raise ArtifactValidationError('Prepared Subject data must be bounded JSON, authors_only, required before experiment_design.')
    return method


def check_sources(spec, payload, read_blob):
    checks = []
    inputs = {row['path']: row for row in spec['requirement']['inputs']}
    for path in declared_paths(spec):
        try:
            data = validate(json.loads(payload[path]))
            cache = {}
            for truth in data['truths']:
                source = truth['source']; key = (source['input_path'], source['format'])
                if key not in cache:
                    entry = inputs[source['input_path']]
                    raw = read_blob(entry['sha256'])
                    if len(raw) != entry['size_bytes'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
                        raise StateStoreError('Source input bytes differ from the declared acquisition.')
                    text = raw.decode('utf-8-sig')
                    if source['format'] in {'csv', 'tsv'}:
                        reader = csv.DictReader(io.StringIO(text), delimiter='\t' if source['format'] == 'tsv' else ',')
                        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
                            raise StateStoreError('Source columns are missing or duplicated.')
                        cache[key] = list(reader)
                    else:
                        cache[key] = json.loads(text) if source['format'] == 'json' else [json.loads(line) for line in text.splitlines() if line.strip()]
                    if not isinstance(cache[key], list) or not all(isinstance(row, dict) for row in cache[key]):
                        raise StateStoreError('Source data must contain explicit row objects.')
                row = cache[key][source['row_index']]
                value = row[source['outcome_column']]
                mapped = [pair['outcome'] for pair in source['outcome_mapping']
                    if canonical_json_bytes(pair['value']) == canonical_json_bytes(value)]
                if mapped != [truth['outcome']]:
                    raise StateStoreError('Prepared outcome differs from its exact source label.')
                if data['truth_kind'] == 'known_generative_probability':
                    if isinstance(row[source['probability_column']], bool) or float(row[source['probability_column']]) != truth['generative_probability']:
                        raise StateStoreError('Prepared probability differs from its source column.')
            passed, detail = True, 'Exact source rows independently match every prepared truth.'
        except (KeyError, IndexError, TypeError, ValueError, UnicodeError, StateStoreError) as error:
            passed, detail = False, 'Prepared Subject source verification failed: ' + str(error)
        checks.append(dict(rule_id='prepared-subject-source:' + path, passed=passed, detail=detail))
    return checks


def validate_binding(value):
    exact(value, {'schema_version', 'source_design_ref', 'requirement_id', 'receipt_sha256', 'output_path', 'artifact_sha256'}, 'Prepared Subject binding')
    if value['schema_version'] != BINDING:
        raise StateStoreError('Unsupported prepared Subject binding.')
    ObjectRef.parse(value['source_design_ref']); string(value['requirement_id'], 'Preparation requirement')
    from .container_execution import relative_file
    relative_file(value['output_path'])
    for field in ['receipt_sha256', 'artifact_sha256']:
        sha(value[field], field)
    return value


def available(view, invocation):
    source = view.at(StateRef.parse(invocation['source_state_ref']))
    if effective(source) is None:
        return None
    from .preparation_materials import material_view
    matches = []
    for material in material_view(view, invocation, 'proposer') or []:
        for file in material['files']:
            if file['format'] != 'json' or file.get('content_withheld'):
                continue
            value = json.loads(file['content_utf8'])
            if not isinstance(value, dict) or value.get('schema_version') != SCHEMA:
                continue
            binding = dict(schema_version=BINDING, source_design_ref=material['source_design_ref'],
                requirement_id=material['requirement_id'], receipt_sha256=material['receipt_sha256'],
                output_path=file['path'], artifact_sha256=file['sha256'])
            from .preparation_planning import artifact
            _, receipt = artifact(source, binding['receipt_sha256'])
            if not any(c['rule_id'] == 'prepared-subject-source:' + file['path'] and c['passed'] for c in receipt['checks']):
                raise StateStoreError('Prepared Subject data lacks independent source verification.')
            matches.append(dict(binding=validate_binding(binding), data=validate(value)))
    if len(matches) != 1:
        raise StateStoreError('The current Method must supply exactly one verified prepared Subject data output.')
    return matches[0]


def population(data):
    return [{key: row[key] for key in ('item_id', 'outcome', 'generative_probability')} for row in data['truths']]


def items(data):
    return [dict(row, ground_truth={key: truth[key] for key in ('outcome', 'generative_probability')})
        for row, truth in zip(data['items'], data['truths'])]


def admit_card(view, card):
    plan = card.get('subject_api') or {}
    if plan.get('schema_version') != SUBJECT_SCHEMA:
        if effective(view) is not None:
            raise StateStoreError('This task requires exact prepared Subject data binding.')
        return
    context = available(view, dict(source_state_ref=view.state_ref.as_dict(),
        inputs={'experiment_plan_sha256': card['experiment_plan_sha256']}))
    if (context is None or plan['data_binding'] != context['binding'] or plan['items'] != items(context['data'])
            or plan['materials'] != context['data']['materials']):
        raise StateStoreError('Subject collection differs from its independently prepared data.')
    parameters = card['analysis_plan']['oracle_parameters']
    from .probability_analysis_v2 import REGISTRY_ID
    if (card['analysis_plan']['oracle_registry_id'] != REGISTRY_ID
            or parameters.get('population') != population(context['data'])
            or parameters.get('truth_kind') != context['data']['truth_kind']):
        raise StateStoreError('Analysis population differs from the bound Subject truths.')


def validate_subject_plan(plan):
    from .subject_schedule import validate as validate_schedule, SCHEMA as schedule_schema
    validate_binding(plan['data_binding'])
    legacy = {k: deepcopy(v) for k, v in plan.items() if k != 'data_binding'}
    legacy['schema_version'] = schedule_schema
    validate_schedule(legacy)
    return plan
