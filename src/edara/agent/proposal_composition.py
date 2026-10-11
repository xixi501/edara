"""Bounded, journal-backed generation of complete Proposal parts.

The final object is assembled deterministically; no model rewrites that object.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Mapping

from edara.errors import ArtifactValidationError
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest
from .output_feedback import ModelOutputError

SCHEMA = 'edara.proposal-composition/v1'
IMPLEMENTATION = 'proposal-parts/v1'
IMPLEMENTATION_V2 = 'proposal-parts/v2'
IMPLEMENTATION_V3 = 'proposal-parts/v3'
IMPLEMENTATION_V4 = 'proposal-parts/v4'
IMPLEMENTATION_V5 = 'proposal-parts/v5'
IMPLEMENTATION_V6 = 'proposal-parts/v6'
DRAFT_FEEDBACK_VERSION = 'local-draft/v1'
FEEDBACK_VERSION = 'explicit-contract/v1'
LIMITS = (32768, 65536, 131072)
MAX_EXTRA = 12
CORE = frozenset({'ablations', 'baselines', 'claim', 'comparators', 'control_variables',
    'dependent_variables', 'development_split', 'experiment_kind', 'failure_interpretation',
    'inconclusive_interpretation', 'independent_variables', 'metrics', 'non_goals',
    'repetitions', 'research_question', 'seeds', 'stop_conditions', 'success_rule'})
ANALYSIS = frozenset({'analysis_plan', 'measurements'})
EXECUTION = frozenset({'assets', 'resource_requirements', 'expected_artifacts', 'procedures'})
SHARED = ('metrics', 'repetitions', 'stop_conditions')


@dataclass(frozen=True)
class CompositeProposalResult:
    payload: dict
    receipts: tuple
    usages: tuple
    composition: dict


class PartCapacityUnavailable(StateStoreError):
    """No distinct larger request fits the frozen capacity and budget."""


class CompositeOutputExhausted(ModelOutputError):
    def __init__(self, message, composition):
        super().__init__(message, errors={'proposal_composition_exhausted': message})
        self.composition = composition


class CompositeScientificRevisionRequired(ModelOutputError):
    """A source-bound scientific escalation, never an exhausted JSON repair."""
    def __init__(self, *, composition, receipts, usages, node_id, draft_sha256, diagnostics,
                 source_kind='model_refusal', assembly=None):
        message = '; '.join(item['message'] for item in diagnostics)
        super().__init__(message, errors={'proposal_scientific_revision_required': message})
        self.composition = deepcopy(composition)
        self.receipts, self.usages = tuple(deepcopy(receipts)), tuple(deepcopy(usages))
        self.node_id, self.draft_sha256 = node_id, draft_sha256
        self.diagnostics = deepcopy(diagnostics)
        self.source_kind, self.assembly = source_kind, deepcopy(assembly)


def validate_composition(value):
    if isinstance(value, dict) and value.get('implementation') == 'proposal-parts/v11':
        from .proposal_parts_v11 import validate_composition as validate_rubrics_composition
        return validate_rubrics_composition(value)
    if isinstance(value, dict) and value.get('implementation') in {IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
        from .proposal_parts_v6 import validate_composition_v6
        return validate_composition_v6(value)
    fields = {'schema_version', 'implementation', 'operation', 'inputs_sha256', 'attempts',
              'recovery_call_ids', 'extra_attempts', 'payload_sha256'}
    newer = isinstance(value, dict) and value.get('implementation') == IMPLEMENTATION_V5
    if newer:
        fields |= {'inherited_call_ids', 'repair_seed_sha256'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != ('edara.proposal-composition/v2' if newer else SCHEMA)
            or value['implementation'] not in {IMPLEMENTATION, IMPLEMENTATION_V2, IMPLEMENTATION_V3, IMPLEMENTATION_V4, IMPLEMENTATION_V5}
            or value['operation'] not in {'design_experiment', 'revise_linked_design'}
            or not isinstance(value['attempts'], list) or not value['attempts']
            or type(value['extra_attempts']) is not int or not 0 <= value['extra_attempts'] <= MAX_EXTRA):
        raise ArtifactValidationError('Proposal composition envelope differs.')
    if newer:
        inherited = value['inherited_call_ids']
        seed = value['repair_seed_sha256']
        if (not isinstance(inherited, list) or any(not isinstance(v, str) for v in inherited)
                or len(set(inherited)) != len(inherited)
                or bool(inherited) != (isinstance(seed, str) and len(seed) == 64)
                or not inherited and seed is not None):
            raise ArtifactValidationError('Proposal inherited provenance differs.')
    seen, recovery, extra = set(), [], 0
    for ordinal, row in enumerate(value['attempts']):
        row_fields = {'ordinal', 'node_id', 'attempt', 'parent_id',
                'dependencies_sha256', 'requested_max_tokens', 'actual_max_tokens', 'call_id',
                'receipt_sha256', 'payload_sha256', 'status', 'error', 'extra'}
        if newer and isinstance(row, dict) and 'model_ordinal' in row:
            row_fields.add('model_ordinal')
        if (not isinstance(row, dict) or set(row) != row_fields
                or row['ordinal'] != ordinal or row['status'] not in {'completed', 'invalid', 'truncated'}
                or type(row['attempt']) is not int or not 1 <= row['attempt'] <= 3
                or row['requested_max_tokens'] not in LIMITS
                or type(row['actual_max_tokens']) is not int or row['actual_max_tokens'] <= 0
                or row['actual_max_tokens'] > row['requested_max_tokens']
                or not isinstance(row['call_id'], str) or row['call_id'] in seen
                or type(row['extra']) is not bool):
            raise ArtifactValidationError('Proposal composition attempt differs.')
        if newer:
            offset = len(value['inherited_call_ids'])
            if ordinal < offset:
                if row['call_id'] != value['inherited_call_ids'][ordinal]:
                    raise ArtifactValidationError('Proposal inherited call order differs.')
            elif row.get('model_ordinal') != ordinal - offset:
                raise ArtifactValidationError('Proposal new call ordinal differs from its inherited prefix.')
        seen.add(row['call_id'])
        extra += int(row['extra'])
        if row['status'] != 'completed':
            recovery.append(row['call_id'])
    if value['recovery_call_ids'] != recovery or value['extra_attempts'] != extra:
        raise ArtifactValidationError('Proposal composition recovery accounting differs.')
    for key in ('inputs_sha256', 'payload_sha256'):
        if not isinstance(value[key], str) or len(value[key]) != 64:
            raise ArtifactValidationError('Proposal composition hash differs.')
    return value


def _exact(value, fields, context, *, details=False):
    if not isinstance(value, dict) or set(value) != set(fields):
        detail = ''
        if details:
            detail = (f' Missing fields: {sorted(set(fields) - set(value))}; '
                      f'extra fields: {sorted(set(value) - set(fields))}.' if isinstance(value, dict)
                      else f' Received {type(value).__name__}, expected an object.')
        raise ArtifactValidationError(f'{context} requires exactly {sorted(fields)}.' + detail)
    return value


def _text(value, context):
    if not isinstance(value, str) or not value.strip():
        raise ArtifactValidationError(f'{context} must be nonempty text.')
    return value


def _rows(rows, key, fields, context):
    if not isinstance(rows, list) or not rows:
        raise ArtifactValidationError(f'{context} must be a nonempty list.')
    ids = []
    for row in rows:
        _exact(row, fields, context)
        ids.append(_text(row[key], context))
    if len(set(ids)) != len(ids):
        raise ArtifactValidationError(f'{context} repeats an identity.')
    return rows


def _core(payload, *, strict=False, details=False):
    _exact(payload, CORE | {'upgrade_conditions', 'execution_target', 'scientific_manifest'}, 'Experiment skeleton', details=details)
    if payload['execution_target'] not in {'subject_api', 'local_code'}:
        if details:
            raise ArtifactValidationError(
                f"execution_target received {payload['execution_target']!r}; expected the exact string "
                "'subject_api' or 'local_code'. Put catalog port identities in subject_api.agents[].port, not execution_target.")
        raise ArtifactValidationError('Proposal parts require an explicit supported execution target.')
    lists = {'ablations', 'baselines', 'comparators', 'control_variables', 'dependent_variables',
        'independent_variables', 'metrics', 'non_goals', 'stop_conditions', 'upgrade_conditions'}
    for field in CORE | {'upgrade_conditions'}:
        value = payload[field]
        if field in lists:
            if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
                raise ArtifactValidationError(f'{field} must be a string list.')
        elif field == 'seeds':
            if (not isinstance(value, list) or not 1 <= len(value) <= 16 or any(type(v) is not int or v < 0 for v in value)
                    or len(set(value)) != len(value)):
                raise ArtifactValidationError('seeds must contain 1..16 unique nonnegative integers.')
        elif field == 'repetitions':
            if type(value) is not int or not 1 <= value <= 64:
                raise ArtifactValidationError('repetitions must be in 1..64.')
        else:
            _text(value, field)
    if payload['experiment_kind'] not in {'exploratory', 'validation', 'full'}:
        raise ArtifactValidationError('Experiment kind differs.')
    manifest = _exact(payload['scientific_manifest'], {'conditions', 'sampling', 'measurements'}, 'Scientific manifest')
    conditions = _rows(manifest['conditions'], 'condition_id', {'condition_id', 'definition'}, 'Scientific conditions')
    for row in conditions:
        _text(row['definition'], 'Condition definition')
        if strict:
            _subject_name(row['condition_id'], 'scientific_manifest.conditions.condition_id')
    sampling = _exact(manifest['sampling'], {'unit_of_analysis', 'planned_item_count'}, 'Sampling definition')
    _text(sampling['unit_of_analysis'], 'Analysis unit')
    if type(sampling['planned_item_count']) is not int or not 1 <= sampling['planned_item_count'] <= 256:
        raise ArtifactValidationError('Planned item count must be in 1..256.')
    measures = _rows(manifest['measurements'], 'metric', {'metric', 'definition'}, 'Scientific measurements')
    if [r['metric'] for r in measures] != payload['metrics']:
        raise ArtifactValidationError('Scientific measurement identities differ from the skeleton.')
    for row in measures:
        _text(row['definition'], 'Metric definition')
    return payload


def _analysis(payload, basis, scientific):
    from .api_analysis import validate_plan
    from .proposal_contracts import _complete_measurement
    _exact(payload, ANALYSIS, 'Experiment analysis')
    validate_plan(payload['analysis_plan'])
    if not isinstance(payload['measurements'], list) or not payload['measurements']:
        raise ArtifactValidationError('Measurements must be a nonempty list.')
    for row in payload['measurements']:
        _complete_measurement(row)
    if payload['analysis_plan']['unit_of_analysis'] != scientific['sampling']['unit_of_analysis']:
        raise ArtifactValidationError('Analysis changed its frozen sampling unit.')
    definitions = [{k: row[k] for k in ('metric', 'definition')} for row in payload['measurements']]
    if definitions != scientific['measurements']:
        raise ArtifactValidationError('Analysis changed the frozen metric definitions.')
    names = [row['metric'] for row in payload['measurements']]
    if names != basis['metrics']:
        raise ArtifactValidationError('Measurement order and names must match the frozen metrics.')
    return payload


def _subject_name(value, path):
    from .subject_api import _name
    try:
        return _name(value)
    except ArtifactValidationError as exc:
        raise ArtifactValidationError(f'{path}={value!r}: expected 1..128 characters from [a-z0-9_-].') from exc


def _protocol(payload, basis, catalog, scientific, *, strict=False):
    from .subject_api import validate_subject_experiment
    fields = {'schema_version', 'protocol', 'prompt_template', 'materials', 'conditions', 'agents',
              'rounds', 'shared_initial_judgments', 'random_parameters'}
    _exact(payload, {'protocol', 'item_manifest'}, 'Subject protocol part')
    if strict:
        fields.add('response_fields')
    _exact(payload['protocol'], fields, 'Subject protocol')
    rows = _rows(payload['item_manifest'], 'item_id', {'item_id', 'instruction', 'ground_truth_rule'}, 'Item manifest')
    if len(rows) != scientific['sampling']['planned_item_count']:
        raise ArtifactValidationError('Item manifest differs from the frozen sample count.')
    conditions = payload['protocol']['conditions']
    if strict:
        from .subject_api import SUBJECT_EXPERIMENT_SCHEMA_V2
        scheduled = payload['protocol']['schema_version'] == 'edara.subject-api-experiment/v3'
        if payload['protocol']['schema_version'] not in {SUBJECT_EXPERIMENT_SCHEMA_V2,'edara.subject-api-experiment/v3'}:
            raise ArtifactValidationError('Subject protocol.schema_version must be ' + SUBJECT_EXPERIMENT_SCHEMA_V2)
        if (not isinstance(conditions, list) or len(conditions) != len(scientific['conditions'])
                or any(not isinstance(row, dict) for row in conditions)):
            raise ArtifactValidationError('Protocol must cover every frozen condition in order.')
        for row, frozen in zip(conditions, scientific['conditions']):
            _exact(row, {'condition_id', 'agent_ids', 'protocol', 'rounds'} | ({'turns','repetitions'} if scheduled else set()), 'Condition execution settings')
            if row['condition_id'] != frozen['condition_id']:
                raise ArtifactValidationError('Protocol condition_id differs from its frozen identity.')
        conditions = [dict(row, instruction=frozen['definition'])
                      for row, frozen in zip(conditions, scientific['conditions'])]
        for row in rows:
            _subject_name(row['item_id'], 'item_manifest.item_id')
    if (not isinstance(conditions, list) or any(not isinstance(r, dict) for r in conditions)
            or [(r.get('condition_id'), r.get('instruction')) for r in conditions]
                != [(r['condition_id'], r['definition']) for r in scientific['conditions']]):
        raise ArtifactValidationError('Protocol changed its frozen condition identities, definitions or order.')
    for row in rows:
        _text(row['instruction'], 'Item instruction')
        _text(row['ground_truth_rule'], 'Ground-truth rule')
    body = dict(payload['protocol'], conditions=conditions, **{key: basis[key] for key in SHARED},
        items=[dict(item_id=row['item_id'], prompt=row['instruction'], ground_truth=None) for row in rows])
    validate_subject_experiment(body)
    allowed = {row.get('port', row.get('name')) if isinstance(row, dict) else row[0] if isinstance(row, (list, tuple)) else row for row in catalog}
    # Existing catalogs may describe named ports as objects; the original final
    # experiment/Subject validator remains authoritative for runtime binding.
    if allowed and all(isinstance(v, str) for v in allowed) and any(a['port'] not in allowed for a in body['agents']):
        raise ArtifactValidationError('Subject protocol selected an unavailable port.')
    return payload


def _execution(payload):
    from .proposal_contracts import _complete_asset, _resource_requirement
    _exact(payload, {'assets', 'resource_requirements', 'expected_artifacts', 'procedure_manifest'}, 'Execution manifest')
    if not isinstance(payload['assets'], list) or not payload['assets']:
        raise ArtifactValidationError('Assets must be a nonempty list.')
    for value in payload['assets']:
        _complete_asset(value)
    if not isinstance(payload['resource_requirements'], list) or not payload['resource_requirements']:
        raise ArtifactValidationError('Resource requirements must be nonempty.')
    for value in payload['resource_requirements']:
        _resource_requirement(value)
    rows = _rows(payload['procedure_manifest'], 'step_id',
        {'step_id', 'operation', 'depends_on', 'outputs', 'instruction'}, 'Procedure manifest')
    if len(rows) > 64:
        raise ArtifactValidationError('Procedure manifest exceeds the complete experiment limit of 64.')
    prior = set()
    for row in rows:
        _text(row['instruction'], 'Procedure instruction')
        _text(row['operation'], 'Procedure operation')
        if (not isinstance(row['depends_on'], list) or any(not isinstance(v, str) for v in row['depends_on'])
                or not set(row['depends_on']) <= prior):
            raise ArtifactValidationError('Procedure dependencies must refer to earlier frozen steps.')
        if not isinstance(row['outputs'], list) or any(not isinstance(v, str) for v in row['outputs']):
            raise ArtifactValidationError('Procedure outputs must be strings.')
        prior.add(row['step_id'])
    artifacts = _rows(payload['expected_artifacts'], 'artifact_id', {'artifact_id', 'produced_by', 'contents'}, 'Expected artifacts')
    if any(row['produced_by'] not in prior for row in artifacts):
        raise ArtifactValidationError('Expected artifact refers to an unknown procedure.')
    return payload


class _Runner:
    def __init__(self, port, operation, inputs):
        self.port, self.operation, self.inputs = port, operation, deepcopy(inputs)
        self.implementation = IMPLEMENTATION_V2 if getattr(port, 'parts_version', 'v1') == 'v2' else IMPLEMENTATION
        self.strict = self.implementation == IMPLEMENTATION_V2
        self.explicit_feedback = self.strict and getattr(port, 'composition_feedback_version', FEEDBACK_VERSION) == FEEDBACK_VERSION
        self.attempts, self.receipts, self.usages = [], [], []
        self.extra = 0
        self.root = digest(dict(implementation=self.implementation, operation=operation, inputs=inputs))

    def composition(self, payload):
        return dict(schema_version=SCHEMA, implementation=self.implementation, operation=self.operation,
            inputs_sha256=digest(self.inputs), attempts=deepcopy(self.attempts),
            recovery_call_ids=[r['call_id'] for r in self.attempts if r['status'] != 'completed'],
            extra_attempts=self.extra, payload_sha256=digest(payload))

    def fail(self, message):
        raise CompositeOutputExhausted(message, self.composition({}))

    def part(self, node, contract, dependencies, validate, *, work=None, parent=None):
        from .proposal_model_ports import _PROPOSER_SYSTEM
        from .research_memory import ContextBudgetExceeded
        previous, limit = None, LIMITS[0]
        for attempt in range(1, 4):
            extra = attempt > 1 or parent is not None
            if extra and self.extra >= MAX_EXTRA:
                self.fail('Proposal composition exhausted its twelve extra recovery calls.')
            request_inputs = dict(original_inputs=self.inputs, dependencies=dependencies,
                composition=dict(implementation=self.implementation, root_sha256=self.root, node_id=node,
                    attempt=attempt, parent_id=parent, dependencies_sha256=digest(dependencies)))
            if self.explicit_feedback:
                request_inputs['composition']['feedback_version'] = FEEDBACK_VERSION
            if work is not None:
                request_inputs['work'] = work
            if previous is not None:
                request_inputs['previous_error'] = previous
            if previous and previous['status'] == 'truncated':
                limit = LIMITS[min(LIMITS.index(limit) + 1, len(LIMITS) - 1)]
            payload, status, error = None, 'completed', None
            schema_instruction = ('Include schema_version only where this part contract explicitly requires it; '
                'never add it to other objects or copy a full-artifact schema into a part. ' if self.explicit_feedback
                else 'include all required schema_version fields. ')
            try:
                payload, receipt, usage = self.port._call(system=_PROPOSER_SYSTEM,
                    operation='proposal.composition.' + node.split('/')[0], contract=contract,
                    inputs=request_inputs, max_tokens=limit,
                    instruction='Generate only this complete JSON part. All supplied dependencies, identities, '
                        'shared definitions and scientific boundaries are frozen. Copy shared fields exactly; '
                        'do not change the original goals or claim a completed experiment. Follow any revision '
                        'field authorization; preserve unaffected scientific content. Do not return contract-description metadata such as exact_fields; ' + schema_instruction +
                        'On correction, repair only the reported structural error. A shorter description must '
                        'retain every scientific condition. Return a complete object, never a continuation.')
                validate(payload)
            except PartCapacityUnavailable as exc:
                self.fail(str(exc))
            except ContextBudgetExceeded as exc:
                if exc.management.get('cause') != 'output_truncated':
                    raise
                status, error = 'truncated', 'provider_output_truncated'
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            except StateStoreError:
                raise
            except (ModelOutputError, ArtifactValidationError) as exc:
                status, error = 'invalid', str(exc)
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            if not isinstance(receipt, Mapping) or not isinstance(usage, Mapping):
                raise StateStoreError('Proposal part lacks its actual provider receipt and usage.')
            self.receipts.append(dict(receipt)); self.usages.append(dict(usage))
            call_ids = getattr(self.port.model, 'call_ids', ())
            call_id = call_ids[-1] if call_ids else receipt['call_id']
            actual_limit = getattr(self.port.model, 'last_request_max_tokens', limit)
            self.extra += int(extra)
            self.attempts.append(dict(ordinal=len(self.attempts), node_id=node, attempt=attempt,
                parent_id=parent, dependencies_sha256=digest(dependencies), requested_max_tokens=limit,
                actual_max_tokens=actual_limit, call_id=call_id, receipt_sha256=digest(receipt),
                payload_sha256=None if payload is None else digest(payload), status=status, error=error, extra=extra))
            if status == 'completed':
                return payload
            if status == 'truncated' and work is not None and len(work) > 1:
                return None
            previous = dict(status=status, diagnostic=error)
        self.fail(f'Proposal part {node} exhausted three generation attempts.')

    def batches(self, node, field, work, dependencies, validator, *, parent=None):
        contract = {field: 'One complete object for every supplied work identity, in the same order; '
                    'return no other fields. ' + ('Each item has exactly item_id,prompt,ground_truth.'
                    if field == 'items' else 'Each procedure has exactly step_id,operation,inputs,procedure,parameters,outputs,depends_on.')}
        key = 'item_id' if field == 'items' else 'step_id'
        def check(payload):
            _exact(payload, {field}, node)
            if (not isinstance(payload[field], list)
                    or [v.get(key) if isinstance(v, dict) else None for v in payload[field]] != [v[key] for v in work]):
                raise ArtifactValidationError('Part must cover its frozen identities exactly in order.')
            for supplied, row in zip(work, payload[field]):
                validator(supplied, row)
        result = self.part(node, contract, dependencies, check, work=work, parent=parent)
        if result is not None:
            return result[field]
        middle = len(work) // 2
        return (self.batches(node + '/0', field, work[:middle], dependencies, validator, parent=node)
                + self.batches(node + '/1', field, work[middle:], dependencies, validator, parent=node))

    def result(self, payload):
        composition = validate_composition(self.composition(payload))
        return CompositeProposalResult(payload, tuple(self.receipts), tuple(self.usages), composition)


def _changed_paths(previous, current, path=''):
    """Exact JSON field differences; structural repairs receive no silent field license."""
    if type(previous) is not type(current):
        return [path or '/']
    if isinstance(previous, dict):
        result = []
        for key in sorted(set(previous) | set(current)):
            child = path + '/' + key.replace('~', '~0').replace('/', '~1')
            result.extend([child] if key not in previous or key not in current else
                _changed_paths(previous[key], current[key], child))
        return result
    if isinstance(previous, list):
        if len(previous) != len(current):
            return [path or '/']
        return [p for index, (a, b) in enumerate(zip(previous, current))
            for p in _changed_paths(a, b, path + '/' + str(index))]
    return [] if previous == current else [path or '/']


class _DraftRunner(_Runner):
    """New fixed workflow: retain complete candidates, ownership and call counters."""
    def __init__(self, port, operation, inputs):
        super().__init__(port, operation, inputs)
        from .proposal_part_contract import VERSION, VERSION_V2
        self.implementation = IMPLEMENTATION_V4 if port.parts_version == 'v4' else IMPLEMENTATION_V3
        self.contract_version = VERSION_V2 if self.implementation == IMPLEMENTATION_V4 else VERSION
        self.strict = self.explicit_feedback = True
        self.root = digest(dict(implementation=self.implementation, operation=operation, inputs=inputs))
        self.cache, self.counts, self.history, self.pending_repairs, self.splits = {}, {}, {}, {}, {}

    def _save(self, node, dependencies, work, payload, status, issues, row, receipt, previous=None):
        from .proposal_part_contract import VERSION
        record = dict(contract_version=self.contract_version, root_sha256=self.root, node_id=node,
            ordinal=row['ordinal'], attempt=row['attempt'], dependencies_sha256=digest(dependencies),
            work_sha256=digest(work), call_id=row['call_id'], candidate=deepcopy(payload),
            candidate_sha256=None if payload is None else digest(payload), status=status,
            diagnostics=deepcopy(issues), error_history=deepcopy(self.history.get(node, [])),
            previous_draft_sha256=previous)
        hook = getattr(self.port.model, 'save_proposal_draft', None)
        return hook(record, receipt=receipt) if hook is not None else digest(record)

    def part(self, node, contract, dependencies, validate, *, work=None, parent=None):
        from .proposal_model_ports import _PROPOSER_SYSTEM
        from .proposal_part_contract import describe_part, validate_part, PartContractError
        from .research_memory import ContextBudgetExceeded
        kind = node.split('/')[0]
        if kind == 'protocol':
            dependencies = dict(dependencies, subject_api_catalog=self.inputs.get('subject_api_catalog', []))
        binding = (digest(dependencies), digest(work))
        cached = self.cache.get(node)
        if cached is not None and cached['binding'] == binding:
            return deepcopy(cached['payload'])
        if cached is not None:
            self._save(node, cached['dependencies'], cached['work'], cached['payload'], 'invalidated',
                [dict(path='/', code='dependency_changed', message='A frozen upstream dependency changed.',
                    owner=kind, kind='dependency', new_dependencies_sha256=binding[0])],
                cached['row'], cached['receipt'], previous=cached['draft'])
            del self.cache[node]
        previous = self.pending_repairs.pop(node, None)
        assembly_repair = deepcopy(previous) if previous and previous.get('assembly_repair') else None
        limit = LIMITS[0]
        typed = kind in {'core', 'analysis', 'protocol', 'execution', 'items', 'procedures'} or self.implementation == IMPLEMENTATION_V4
        if typed:
            contract = dict(scientific_instructions=contract,
                structural_contract=describe_part(kind, dependencies=dependencies, work=work,
                    contract_version=self.contract_version))
        if previous is not None:
            limit = previous.pop('requested_max_tokens')
        while self.counts.get(node, 0) < 3:
            attempt = self.counts.get(node, 0) + 1
            extra = attempt > 1 or parent is not None
            if extra and self.extra >= MAX_EXTRA:
                self.fail('Proposal composition exhausted its twelve extra recovery calls.')
            if previous and previous['status'] == 'truncated':
                limit = LIMITS[min(LIMITS.index(limit) + 1, len(LIMITS)-1)]
            body = dict(original_inputs=self.inputs, dependencies=dependencies,
                composition=dict(implementation=self.implementation, root_sha256=self.root, node_id=node,
                    attempt=attempt, parent_id=parent, dependencies_sha256=digest(dependencies),
                    feedback_version=DRAFT_FEEDBACK_VERSION))
            if work is not None:
                body['work'] = work
            if previous is not None:
                body['previous_error'] = previous
            if self.history.get(node):
                body['error_history'] = deepcopy(self.history[node])
            payload, status, error, issues = None, 'completed', None, []
            try:
                payload, receipt, usage = self.port._call(system=_PROPOSER_SYSTEM,
                    operation='proposal.composition.' + kind, contract=contract, inputs=body, max_tokens=limit,
                    instruction='Return only this complete JSON part, obeying structural_contract and the scientific '
                        'instructions. Do not return contract-description metadata. Include schema_version only '
                        'where explicitly required. Shared identities, definitions, scope and dependencies are frozen. '
                        'For repair, start from the complete unvalidated_candidate and resolve the listed field '
                        'diagnostics while retaining corrected fields from error_history. Never return a fragment. '
                        'An assembly repair may change only fields owned by this part and reported diagnostics; '
                        'do not change frozen scientific decisions or experiment commitments.')
                if typed:
                    validate_part(kind, payload, dependencies, work=work, contract_version=self.contract_version)
                validate(payload)
                if assembly_repair is not None:
                    accepted = assembly_repair['unvalidated_candidate']
                    allowed = [i['path'] for i in assembly_repair['diagnostics']]
                    changes = _changed_paths(accepted, payload)
                    if (any(not any(path == permit or path.startswith(permit.rstrip('/') + '/') for permit in allowed) for path in changes)
                            or (kind == 'core' and payload.get('scientific_manifest') != accepted.get('scientific_manifest'))):
                        raise ArtifactValidationError('Assembly repair changed fields outside its reported structural diagnostics; select scientific revision.')
            except PartCapacityUnavailable as exc:
                self.fail(str(exc))
            except ContextBudgetExceeded as exc:
                if exc.management.get('cause') != 'output_truncated':
                    raise
                payload, status, error = None, 'truncated', 'provider_output_truncated'
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            except StateStoreError:
                raise
            except (ModelOutputError, ArtifactValidationError) as exc:
                status, error = 'invalid', str(exc)
                issues = deepcopy(exc.issues) if isinstance(exc, PartContractError) else [dict(
                    path=kind, code='part_contract', message=error, owner=kind, kind='structural')]
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            if not isinstance(receipt, Mapping) or not isinstance(usage, Mapping):
                raise StateStoreError('Proposal part lacks its actual provider receipt and usage.')
            self.receipts.append(dict(receipt)); self.usages.append(dict(usage))
            calls = getattr(self.port.model, 'call_ids', ())
            call_id = calls[-1] if calls else receipt['call_id']
            self.counts[node] = attempt; self.extra += int(extra)
            row = dict(ordinal=len(self.attempts), node_id=node, attempt=attempt, parent_id=parent,
                dependencies_sha256=digest(dependencies), requested_max_tokens=limit,
                actual_max_tokens=getattr(self.port.model, 'last_request_max_tokens', limit),
                call_id=call_id, receipt_sha256=digest(receipt),
                payload_sha256=None if payload is None else digest(payload), status=status, error=error, extra=extra)
            self.attempts.append(row)
            if issues:
                self.history.setdefault(node, []).extend(dict(issue, call_id=call_id) for issue in issues)
            draft = self._save(node, dependencies, work, payload,
                'validated' if status == 'completed' else 'unvalidated', issues, row, receipt)
            if self.implementation == IMPLEMENTATION_V4 and any(i.get('owner') is None or i['kind'] != 'structural' for i in issues):
                self.fail('Proposal part requires scientific revision or has an unowned contract error: ' + str(issues))
            if status == 'completed':
                self.cache[node] = dict(binding=binding, payload=deepcopy(payload), dependencies=deepcopy(dependencies),
                    work=deepcopy(work), row=row, receipt=dict(receipt), draft=draft)
                return payload
            if status == 'truncated' and work is not None and len(work) > 1:
                self.splits[node] = binding
                return None
            previous = dict(status=status, diagnostic=error, diagnostics=issues,
                unvalidated_candidate=deepcopy(payload), candidate_source_call_id=call_id)
            if assembly_repair is not None:
                previous['assembly_repair'] = True
                previous['repair_baseline'] = assembly_repair
        self.fail(f'Proposal part {node} exhausted three cumulative generation attempts.')

    def batches(self, node, field, work, dependencies, validator, *, parent=None):
        if self.splits.get(node) == (digest(dependencies), digest(work)):
            middle = len(work) // 2
            return (self.batches(node + '/0', field, work[:middle], dependencies, validator, parent=node)
                + self.batches(node + '/1', field, work[middle:], dependencies, validator, parent=node))
        return super().batches(node, field, work, dependencies, validator, parent=parent)

    def reopen(self, issues):
        """Return only responsible parts; call ordinals and per-node limits survive reopening."""
        owners = {i.get('owner') for i in issues}
        if not owners or None in owners or any(i.get('kind') != 'structural' for i in issues):
            self.fail('Assembled Proposal requires scientific revision or has an unowned contract error: ' + str(issues))
        matching = {node for node in self.cache if node.split('/')[0] in owners}
        if not matching:
            self.fail('Assembled Proposal error has no generated responsible part: ' + str(issues))
        for node in sorted(matching):
            cached = self.cache.pop(node)
            local = [i for i in issues if i['owner'] == node.split('/')[0]]
            self.history.setdefault(node, []).extend(dict(i, call_id=cached['row']['call_id']) for i in local)
            self._save(node, cached['dependencies'], cached['work'], cached['payload'], 'invalidated',
                local, cached['row'], cached['receipt'], previous=cached['draft'])
            self.pending_repairs[node] = dict(status='invalid', diagnostic='Final assembly field conflict',
                diagnostics=local, unvalidated_candidate=cached['payload'],
                candidate_source_call_id=cached['row']['call_id'], assembly_repair=True,
                requested_max_tokens=cached['row']['requested_max_tokens'])


def _runner(port, operation, inputs):
    if getattr(port, 'parts_version', 'v1') == 'v11':
        from .proposal_parts_v11 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v10':
        from .proposal_parts_v10 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v9':
        from .proposal_parts_v9 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v8':
        from .proposal_parts_v8 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v7':
        from .proposal_parts_v7 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v6':
        from .proposal_parts_v6 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    if getattr(port, 'parts_version', 'v1') == 'v5':
        from .proposal_parts_v5 import OwnedRunner
        return OwnedRunner(port, operation, inputs)
    return (_DraftRunner if getattr(port, 'parts_version', 'v1') in {'v3', 'v4'} else _Runner)(port, operation, inputs)


def scientific_manifest_from_base(base):
    subject = base.get('subject_api') or {}
    return dict(conditions=[dict(condition_id=row['condition_id'], definition=row['instruction'])
        for row in subject.get('conditions', [])], sampling=dict(
            unit_of_analysis=base['analysis_plan']['unit_of_analysis'], planned_item_count=len(subject.get('items', []))),
        measurements=[{k: row[k] for k in ('metric', 'definition')} for row in base['measurements']])


def _shared_revision(value, base, selected, *, strict=False):
    """A revision may update only shared definitions owned by selected fields."""
    old = scientific_manifest_from_base(base)
    _exact(value, {'conditions', 'sampling', 'measurements'}, 'Revised scientific manifest')
    _rows(value['conditions'], 'condition_id', {'condition_id', 'definition'}, 'Revised conditions')
    _exact(value['sampling'], {'unit_of_analysis', 'planned_item_count'}, 'Revised sampling')
    _rows(value['measurements'], 'metric', {'metric', 'definition'}, 'Revised measurements')
    for row in value['conditions']:
        _text(row['definition'], 'Revised condition definition')
        if strict:
            _subject_name(row['condition_id'], 'scientific_manifest.conditions.condition_id')
    for row in value['measurements']:
        _text(row['definition'], 'Revised measurement definition')
    sampling = value['sampling']
    _text(sampling['unit_of_analysis'], 'Revised analysis unit')
    if type(sampling['planned_item_count']) is not int or not 1 <= sampling['planned_item_count'] <= 256:
        raise ArtifactValidationError('Revised sample count must be in 1..256.')
    checks = [('subject_api', value['conditions'], old['conditions']),
        ('subject_api', sampling['planned_item_count'], old['sampling']['planned_item_count']),
        ('analysis_plan', sampling['unit_of_analysis'], old['sampling']['unit_of_analysis']),
        ('measurements', value['measurements'], old['measurements'])]
    for field, new, previous in checks:
        if field not in selected and new != previous:
            raise ArtifactValidationError('Unselected shared scientific definition changed: ' + field)
    if 'metrics' not in selected and [r['metric'] for r in value['measurements']] != base['metrics']:
        raise ArtifactValidationError('Revised metric names differ from the unselected top-level metrics.')
    return value


def _experiment(runner, inputs, *, base=None, authorized=None, scientific_override=None):
    from .proposal_model_ports import _experiment_contract
    from .proposal_contracts import _complete_procedure
    contract = _experiment_contract()
    preparation=inputs.get('preparation_contract')=='native-preparation/v1'
    prepared_data = inputs.get('prepared_subject_data')
    def bind_dependencies(value):
        if prepared_data is not None:
            value = dict(value, prepared_subject_data=deepcopy(prepared_data))
        if preparation:value=dict(value,preparation_contract=inputs['preparation_contract'])
        if inputs.get('authoring_capabilities') is not None:
            value = dict(value,authoring_capabilities=deepcopy(inputs['authoring_capabilities']))
        if runner.implementation in {IMPLEMENTATION_V4, IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
            return dict(value, upstream={key: deepcopy(inputs[key]) for key in ('candidate', 'method')})
        return value
    result = {} if base is None else {k: deepcopy(v) for k, v in base.items()
        if k in CORE | ANALYSIS | EXECUTION | {'subject_api', 'execution_target', 'upgrade_conditions'} | ({'preparation_requirements'} if preparation else set())}
    selected = CORE | ANALYSIS | EXECUTION | {'subject_api', 'execution_target', 'upgrade_conditions'} if authorized is None else set(authorized)
    scientific = (deepcopy(scientific_override) if scientific_override is not None else
                  scientific_manifest_from_base(base) if base is not None else None)
    if selected & (CORE | {'upgrade_conditions', 'execution_target'}):
        core_contract = {k: v for k, v in contract.items() if k in CORE | {'upgrade_conditions', 'execution_target'}}
        core_contract['exact_fields'] = sorted(CORE | {'upgrade_conditions', 'execution_target', 'scientific_manifest'})
        core_contract['scientific_manifest'] = ('Exactly {conditions,sampling,measurements}. conditions is an ordered nonempty '
            'list of {condition_id,definition}; definition specifies each comparison arm, shared initialization, '
            'rounds and scientific protocol. sampling is {unit_of_analysis,planned_item_count}, with 1..256 items. '
            'measurements is one {metric,definition} per top-level metric in the same order. Freeze exact names, '
            'definitions, conditions and sample count; later parts must match. These are internal bindings.')
        if runner.explicit_feedback:
            core_contract['execution_target'] = ('Exactly subject_api or local_code. When choosing subject_api, '
                'require an explicitly listed subject_api_catalog port; never append it to execution_target. '
                'Select that port later in subject_api.agents[].port. This skeleton has no schema_version field.')
        if runner.strict:
            core_contract['scientific_manifest'] += ' condition_id must use 1..128 characters from [a-z0-9_-]. Include only arms selected for this experiment, not optional alternatives.'
        core_contract['string_lists'] = [x for x in contract['string_lists'] if x in CORE]
        def validate_core(payload):
            _core(payload, strict=runner.strict, details=runner.explicit_feedback)
            if prepared_data is not None and (payload['execution_target'] != 'subject_api'
                    or payload['scientific_manifest']['sampling']['planned_item_count'] != len(prepared_data['data']['items'])):
                raise ArtifactValidationError('Core must use the exact prepared Subject sample and API target.')
            if scientific_override is not None and payload['scientific_manifest'] != scientific_override:
                raise ArtifactValidationError('Skeleton changed the authorized revised scientific manifest.')
            if base is not None:
                _shared_revision(payload['scientific_manifest'], base, selected, strict=runner.strict)
                for field in CORE | {'upgrade_conditions', 'execution_target'}:
                    if field not in selected and payload[field] != result.get(field):
                        raise ArtifactValidationError('Unselected core field changed during revision: ' + field)
        core_dependencies = dict(revision_base=result, authorized_fields=sorted(selected))
        core = runner.part('core', core_contract, bind_dependencies(core_dependencies), validate_core)
        scientific = core['scientific_manifest']
        result.update({k: v for k, v in core.items() if k != 'scientific_manifest'})
    if selected & ANALYSIS:
        analysis = runner.part('analysis', {k: contract[k] for k in ANALYSIS}, bind_dependencies(dict(basis=result, scientific_manifest=scientific)),
            lambda p: _analysis(p, result, scientific))
        result.update(analysis)
    if 'subject_api' in selected and result.get('execution_target') == 'subject_api':
        protocol_contract = contract['subject_api']
        if runner.strict:
            protocol_contract = ('Exactly {schema_version,protocol,prompt_template,materials,conditions,agents,rounds,'
                'shared_initial_judgments,random_parameters,response_fields}. schema_version=edara.subject-api-experiment/v2. '
                'protocol is independent, synchronous or sequential. agents are unique {agent_id,port,role_prompt}; '
                'port must be in subject_api_catalog. rounds is 1..16; independent conditions require one round. '
                'shared_initial_judgments is boolean. random_parameters is {temperature,max_tokens,json_mode,request_options}.')
            protocol_contract += (' For this part, conditions contain exactly {condition_id,agent_ids,protocol,rounds}; '
                'do not return instruction: the Harness copies each frozen definition. Select a nonempty ordered '
                'agent_ids subset for each condition. Add response_fields listing the exact JSON output keys '
                'consumed by analysis. prompt_template is literal system text, not an interpolated template; '
                'provide concrete values or refer to the supplied structured item/condition. All item_id values '
                'must use 1..128 characters from [a-z0-9_-].')
        protocol = runner.part('protocol', dict(protocol=protocol_contract +
            ' Omit items, metrics, repetitions and stop_conditions; the Harness adds them.',
            item_manifest='nonempty list of exactly {item_id,instruction,ground_truth_rule}; '
                'freeze every planned item and its truth rule, without omitting any planned comparison.'),
            bind_dependencies(dict(basis=result, scientific_manifest=scientific)), lambda p: _protocol(p, result, inputs.get('subject_api_catalog', ()), scientific, strict=runner.strict))
        if runner.strict:
            protocol = deepcopy(protocol)
            protocol['protocol']['conditions'] = [dict(row, instruction=frozen['definition'])
                for row, frozen in zip(protocol['protocol']['conditions'], scientific['conditions'])]
        def validate_item(supplied, row):
            _exact(row, {'item_id', 'prompt', 'ground_truth'}, 'Subject item')
            _text(row['prompt'], 'Subject prompt')
        items = []
        if prepared_data is not None:
            from .prepared_subject_data import items as prepared_items
            items = prepared_items(prepared_data['data'])
        else:
            for first in range(0, len(protocol['item_manifest']), 4):
                items.extend(runner.batches(f'items/{first}', 'items', protocol['item_manifest'][first:first + 4],
                    bind_dependencies(dict(basis=result, scientific_manifest=scientific, protocol=protocol['protocol'])), validate_item))
        result['subject_api'] = dict(protocol['protocol'], items=items, **{k: deepcopy(result[k]) for k in SHARED})
        if prepared_data is not None:
            from .prepared_subject_data import SUBJECT_SCHEMA
            result['subject_api'].update(schema_version=SUBJECT_SCHEMA, data_binding=prepared_data['binding'])
    if selected & (EXECUTION | ({'preparation_requirements'} if preparation else set())):
        manifest = runner.part('execution', {k: contract[k] for k in EXECUTION if k != 'procedures'} | dict(
            procedure_manifest='ordered nonempty list of exactly {step_id,operation,depends_on,outputs,instruction}; '
                'freeze step identities, dependencies and outputs before the full procedures.'),
            bind_dependencies(dict(design=result, scientific_manifest=scientific)),
            lambda value: _execution({k:v for k,v in value.items() if k!='preparation_requirements'}) if preparation else _execution(value))
        if preparation:
            from .preparation import requirements
            result['preparation_requirements']=requirements(manifest.get('preparation_requirements'),experiment=True)
        def validate_procedure(supplied, row):
            _complete_procedure(row)
            if any(row[k] != supplied[k] for k in ('step_id', 'operation', 'depends_on', 'outputs')):
                raise ArtifactValidationError('Procedure changed its frozen manifest.')
        prepare_procedures = getattr(runner, 'prepare_procedures', None)
        if callable(prepare_procedures):
            prepare_procedures(manifest, bind_dependencies(dict(design=result, scientific_manifest=scientific, execution_manifest=manifest)))
        procedures = []
        for first in range(0, len(manifest['procedure_manifest']), 4):
            procedures.extend(runner.batches(f'procedures/{first}', 'procedures', manifest['procedure_manifest'][first:first + 4],
                bind_dependencies(dict(design=result, scientific_manifest=scientific, execution_manifest=manifest)), validate_procedure))
        result.update({k: manifest[k] for k in EXECUTION if k != 'procedures'}, procedures=procedures)
    if result.get('execution_target') == 'local_code':
        result['subject_api'] = None
    from .proposal_contracts import build_complete_experiment_plan
    checked = {key: value for key, value in result.items() if key not in {'upgrade_conditions','preparation_requirements'}}
    if checked.get('execution_target') == 'local_code':
        checked.pop('execution_target', None)
        checked.pop('subject_api', None)
    try:
        if isinstance(runner, _DraftRunner):
            from .proposal_part_contract import validate_assembled
            validate_assembled(result, candidate_sha256=digest(inputs['candidate']), method_sha256=digest(inputs['method']))
        build_complete_experiment_plan(candidate_sha256=digest(inputs['candidate']),
            method_sha256=digest(inputs['method']), **checked)
    except ArtifactValidationError as error:
        if isinstance(runner, _DraftRunner):
            from .proposal_part_contract import diagnose_assembled
            issues = diagnose_assembled(result, candidate_sha256=digest(inputs['candidate']), method_sha256=digest(inputs['method']))
            if not issues:
                issues = [dict(path='experiment', code='assembly', message=str(error), owner=None, kind='structural')]
            if runner.implementation in {IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
                runner.reopen(issues, candidate=result, assembly_kind='experiment',
                    assembly_inputs=dict(inputs=inputs, base=base,
                        authorized=None if authorized is None else sorted(authorized), scientific_override=scientific_override))
            else:
                runner.reopen(issues)
            return _experiment(runner, inputs, base=base, authorized=authorized, scientific_override=scientific_override)
        runner.fail('Assembled Proposal does not satisfy the complete experiment contract: ' + str(error))
    return result


def design_experiment_parts(port, **inputs):
    data_hook = getattr(port.model, 'prepared_subject_data', None)
    if callable(data_hook) and (data := data_hook()) is not None:
        inputs['prepared_subject_data'] = data
    hook=getattr(port.model,'preparation_resources',None)
    if callable(hook) and hook() is not None:inputs['preparation_contract']='native-preparation/v1'
    hook = getattr(port.model,'authoring_capabilities',None)
    if callable(hook) and (capabilities := hook()) is not None:
        inputs['authoring_capabilities'] = capabilities
    hook=getattr(port.model,'scientific_repair',None)
    repair=hook() if callable(hook) else None
    if repair is not None:inputs['scientific_preflight_repair']=repair
    runner = _runner(port, 'design_experiment', inputs)
    return runner.result(_experiment(runner, inputs,
        base=None if repair is None else repair['experiment'],
        authorized=None if repair is None else repair['fields']))


def revise_linked_parts(port, *, candidate, method, experiment, issues, strategy, subject_api_catalog=None, evidence_view=None):
    from .proposal_skills import _HYPOTHESIS_MODEL_FIELDS, _METHOD_MODEL_FIELDS, _EXPERIMENT_MODEL_FIELDS
    inputs = dict(candidate=candidate, method=method, experiment=experiment, issues=issues, strategy=strategy)
    data_hook = getattr(port.model, 'prepared_subject_data', None)
    if callable(data_hook) and (data := data_hook()) is not None:
        inputs['prepared_subject_data'] = data
    if evidence_view is not None:
        inputs['evidence_view'] = evidence_view
    hook=getattr(port.model,'preparation_resources',None)
    if callable(hook) and hook() is not None:inputs['preparation_contract']='native-preparation/v1'
    hook = getattr(port.model,'authoring_capabilities',None)
    if callable(hook) and (capabilities := hook()) is not None:
        inputs['authoring_capabilities'] = capabilities
    if subject_api_catalog is not None:
        inputs['subject_api_catalog'] = list(subject_api_catalog)
    runner = _runner(port, 'revise_linked_design', inputs)
    allowed = {'hypothesis': _HYPOTHESIS_MODEL_FIELDS, 'method': _METHOD_MODEL_FIELDS, 'experiment': _EXPERIMENT_MODEL_FIELDS - {'experiment_scope', 'scope_reason'}}
    if inputs.get('preparation_contract')=='native-preparation/v1':
        for name in ('method','experiment'):allowed[name]=allowed[name] | {'preparation_requirements'}
    def validate_manifest(value):
        _exact(value, {'changed_fields', 'responses', 'reason'} | ({'scientific_manifest'} if isinstance(value, dict) and 'scientific_manifest' in value else set()), 'Linked revision manifest')
        _exact(value['changed_fields'], allowed, 'Changed fields')
        _text(value['reason'], 'Revision reason')
        for name, fields in allowed.items():
            keys = value['changed_fields'][name]
            if (not isinstance(keys, list) or any(not isinstance(k, str) for k in keys)
                    or len(set(keys)) != len(keys) or not set(keys) <= fields):
                raise ArtifactValidationError('Revision changed fields are invalid.')
        if not any(value['changed_fields'].values()):
            raise ArtifactValidationError('Revision manifest must specify a scientific change.')
        responses = value['responses']
        if (not isinstance(responses, list) or any(not isinstance(r, dict) or set(r) != {'issue_id', 'response'} or not isinstance(r['issue_id'], str) for r in responses)
                or len(responses) != len(issues) or {r['issue_id'] for r in responses} != {i['issue_id'] for i in issues}):
            raise ArtifactValidationError('Revision must respond exactly once to every original issue.')
        for row in responses:
            _text(row['response'], 'Issue response')
        selected = set(value['changed_fields']['experiment'])
        if value.get('scientific_manifest') is not None:
            _shared_revision(value['scientific_manifest'], experiment, selected, strict=runner.strict)
        required = set()
        if value['changed_fields']['hypothesis'] or value['changed_fields']['method']:
            required |= CORE | ANALYSIS | EXECUTION | {'subject_api'}
        if selected & {'metrics', 'success_rule', 'failure_interpretation', 'inconclusive_interpretation'}:
            required |= ANALYSIS | {'subject_api'} | EXECUTION
        if selected & {'repetitions', 'stop_conditions', 'execution_target'}:
            required |= {'subject_api'} | EXECUTION
        if selected & ANALYSIS:
            required |= ANALYSIS
        if selected & EXECUTION:
            required |= EXECUTION
        if not required <= selected:
            raise ArtifactValidationError('Revision must authorize dependent fields: ' + ','.join(sorted(required - selected)))
        return value
    complete_candidate = None
    def generate():
        nonlocal complete_candidate
        manifest = runner.part('revision_manifest', dict(changed_fields={k: sorted(v) for k, v in allowed.items()},
            responses='exactly one {issue_id,response} per original issue', reason='nonempty text',
            scientific_manifest='optional complete revised {conditions,sampling,measurements}, same as the original scientific manifest; '
                'include it when changing an authorized condition, sample count, analysis unit or measurement definition. '
                'Unselected shared definitions must remain exactly unchanged.'),
            dict(originals=inputs), validate_manifest)
        effective = dict(candidate=deepcopy(candidate), method=deepcopy(method))
        payload = dict(hypothesis=None, method=None, experiment=None, responses=manifest['responses'], reason=manifest['reason'])
        for name, source in (('hypothesis', 'candidate'), ('method', 'method')):
            fields = manifest['changed_fields'][name]
            if fields:
                patch = runner.part('revision_' + name, dict(exact_fields=fields,
                    instruction='Return only the complete replacement values for these authorized scientific fields.'),
                    dict(originals=inputs, manifest=manifest, effective=effective), lambda p, f=fields: _exact(p, f, 'Revision patch'))
                payload[name] = patch
                if runner.implementation in {IMPLEMENTATION_V4, IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
                    from .proposal_part_contract import apply_revision_patch, rebind_revision_method
                    effective[source] = apply_revision_patch('revision_' + name, patch,
                        dict(originals=inputs, manifest=manifest, effective=effective))
                    if name == 'hypothesis':
                        effective['method'] = rebind_revision_method(effective['method'], effective['candidate'])
                else:
                    effective[source].update(patch)
        selected = manifest['changed_fields']['experiment']
        if selected:
            # The original authorized ports remain fixed by the experiment; this
            # stage performs design work only and never invokes them.
            experimental_inputs = dict(candidate=effective['candidate'], method=effective['method'],
                original_experiment=experiment, revision_manifest=manifest, issues=issues)
            if inputs.get('preparation_contract') is not None:
                experimental_inputs['preparation_contract'] = inputs['preparation_contract']
            if inputs.get('authoring_capabilities') is not None:
                experimental_inputs['authoring_capabilities'] = inputs['authoring_capabilities']
            if subject_api_catalog is not None:
                experimental_inputs['subject_api_catalog'] = list(subject_api_catalog)
            parts = _experiment(runner, experimental_inputs, base=experiment, authorized=selected,
                scientific_override=manifest.get('scientific_manifest'))
            payload['experiment'] = {key: parts[key] for key in selected if key in parts}
        if runner.implementation in {IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
            body = {key: deepcopy(value) for key, value in experiment.items() if key not in {'plan_id', 'schema_version'}}
            body.update(deepcopy(payload['experiment'] or {}))
            body.update(candidate_sha256=digest(effective['candidate']), method_sha256=digest(effective['method']))
            complete_candidate = dict(hypothesis=deepcopy(effective['candidate']), method=deepcopy(effective['method']),
                experiment=body)
        return payload
    from .exploration_design import revise_linked_design
    while True:
        payload = generate()
        try:
            revise_linked_design(candidate=candidate, method=method, experiment=experiment, payload=payload, issues=issues)
        except StateStoreError:
            raise
        except ArtifactValidationError as error:
            if runner.implementation not in {IMPLEMENTATION_V4, IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
                runner.fail('Assembled linked revision does not satisfy the complete contract: ' + str(error))
            from .proposal_part_contract import diagnose_linked
            diagnostics = diagnose_linked(candidate=candidate, method=method, experiment=experiment,
                payload=payload, issues=issues,
                **({'legacy_unowned_scientific':False} if runner.implementation in {IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'} else {}))
            diagnostics = diagnostics or [dict(path='/', code='linked_contract', message=str(error),
                owner=None, kind='scientific_revision')]
            if runner.implementation in {IMPLEMENTATION_V5, IMPLEMENTATION_V6, 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
                runner.reopen(diagnostics, candidate=complete_candidate, assembly_kind='linked_revision',
                    assembly_inputs=dict(payload=payload))
            else:
                runner.reopen(diagnostics)
            continue
        return runner.result(payload)
