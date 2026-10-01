"""Read-only checkpoint snapshots and bounded, source-bound evaluation views.

Views define the question being judged. They never summarize a scientific field,
discard counterevidence to fit, or turn partial judgments into a whole-design review.
"""
from __future__ import annotations

from copy import deepcopy
import json

from edara.agent.decisions import MODEL, UTF8_ENCODING, token_bound
from edara.agent.store_v2 import StateStoreError, digest

SNAPSHOT_SCHEMA = 'edara.direction-checkpoint-snapshot/v2'
VIEW_SCHEMA = 'edara.direction-checkpoint-view/v1'
CONTRACT = 'direction-dimensions/v1'
INPUT_LIMIT = 24000
DIMENSIONS = ('uncertainty_reduction', 'feasibility', 'new_information', 'evidence_support')
# Detailed execution material is required for feasibility. Other dimensions judge
# the declared scientific comparison, not the validity of every execution prompt.
COMPARISON_FIELDS = frozenset({
    'research_question', 'claim', 'experiment_kind', 'experiment_scope', 'scope_reason',
    'upgrade_conditions', 'execution_target', 'baselines', 'comparators', 'ablations',
    'control_variables', 'dependent_variables', 'independent_variables', 'measurements',
    'metrics', 'analysis_plan', 'development_split', 'repetitions', 'seeds', 'non_goals',
    'failure_interpretation', 'inconclusive_interpretation', 'stop_conditions', 'success_rule',
})


def capture(view, *, checkpoint_kind, candidates):
    """Retain complete authoritative objects; only contemporary inputs are read."""
    from evaluation.direction_checkpoint import capture as legacy_capture
    from edara.agent.proposal_skills import _EXPERIMENT_MODEL_FIELDS
    from edara.agent.experiment_commitment import commitment_for_inputs
    old = legacy_capture(view, checkpoint_kind=checkpoint_kind, candidates=candidates)
    state = deepcopy(old['model_state'])
    sources = {}
    for key, refs in old['provenance'].items():
        for sha in refs.values():
            ref = view.reference('research_artifacts', sha)
            sources[sha] = dict(reference=ref.as_dict(), value=view.read_object(ref))
        candidate = sources[refs['candidate_sha256']]['value']
        sha = candidate['evidence_view_sha256']
        ref = view.reference('research_artifacts', sha)
        if ref is None:
            raise StateStoreError('Checkpoint evidence is absent at its fixed StateRef.')
        sources[sha] = dict(reference=ref.as_dict(), value=view.read_object(ref))
        if refs.get('experiment_sha256'):
            plan = sources[refs['experiment_sha256']]['value']
            state['candidates'][key]['experiment'] = {k: plan[k] for k in sorted(_EXPERIMENT_MODEL_FIELDS) if k in plan}
            commitment = commitment_for_inputs(view, plan)
            state['candidates'][key]['commitment'] = commitment
            # Do not recompute past analysis capabilities with today's code.
            # Only a preflight already shown in a saved contemporary request is
            # available to a historical shadow evaluator.
            retained = retained_preflight(view, refs['experiment_sha256'])
            state['candidates'][key]['preflight'] = None if retained is None else retained['value']
            if retained is not None:
                state['candidates'][key]['preflight_request_sha256'] = retained['reference']['sha256']
                sources[retained['reference']['sha256']] = dict(reference=retained['reference'], value=retained['request'])
    body = dict(schema_version=SNAPSHOT_SCHEMA, source_state_ref=old['source_state_ref'],
        checkpoint_kind=checkpoint_kind, provenance=old['provenance'], sources=sources,
        scientific_state=state, exclusion=old['exclusion'])
    return dict(body, checkpoint_id=digest(body))


def retained_preflight(view, experiment_sha256):
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.output_context import scientific_prompt
    found, latest = None, -1
    for _, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request_ref = ObjectRef.parse(call['request_ref'])
        request = view.read_object(request_ref)
        if 'messages' not in request or 'execution_preflight' not in json.dumps(request['messages']):
            continue
        try:
            body = json.loads(scientific_prompt(view, request))
        except (ValueError, TypeError):
            continue
        if not isinstance(body, dict):
            continue
        inputs = body.get('inputs')
        value = body.get('execution_preflight')
        if value is None and isinstance(inputs, dict):
            value = inputs.get('execution_preflight')
        if (isinstance(value, dict) and value.get('schema_version') == 'edara.experiment-preflight/v1'
                and value.get('experiment_sha256') == experiment_sha256
                and call['prepared_state_ref']['sequence'] > latest):
            found = dict(value=value, reference=request_ref.as_dict(), request=request)
            latest = call['prepared_state_ref']['sequence']
    return found


def _checked(snapshot):
    if (not isinstance(snapshot, dict) or snapshot.get('schema_version') != SNAPSHOT_SCHEMA
            or snapshot.get('checkpoint_id') != digest({k: v for k, v in snapshot.items() if k != 'checkpoint_id'})
            or snapshot.get('checkpoint_kind') not in {'candidate_selection', 'design_review', 'result_review'}):
        raise StateStoreError('Checkpoint snapshot identity or version differs.')
    state = snapshot['scientific_state']
    if (not isinstance(state.get('candidates'), dict) or not 1 <= len(state['candidates']) <= 4
            or set(state['candidates']) != set(snapshot['provenance'])):
        raise StateStoreError('Checkpoint candidate identities differ.')
    return state


def _candidate(row, dimension):
    result = {k: deepcopy(row[k]) for k in ('hypothesis', 'method', 'analysis') if row.get(k) is not None}
    if row.get('experiment') is not None:
        result['experiment'] = {k: deepcopy(v) for k, v in row['experiment'].items()
            if dimension == 'feasibility' or k in COMPARISON_FIELDS}
    commitment = row.get('commitment')
    if commitment is not None:
        # Earlier scientific allocation is available context; its Policy choice,
        # turn record and action identity are not evaluator inputs.
        result['commitment'] = dict(commitment=deepcopy(commitment['commitment']),
                                    experiment_scope=commitment['experiment_scope'])
    if dimension == 'feasibility' and row.get('preflight') is not None:
        result['preflight'] = {k: deepcopy(v) for k, v in row['preflight'].items() if k != 'experiment_commitment'}
    return result


def _unit(snapshot, key, dimension, criteria):
    state = snapshot['scientific_state']
    row = state['candidates'][key]
    missing = []
    if not row.get('hypothesis'):
        missing.append('hypothesis')
    if dimension == 'feasibility':
        missing += [k for k in ('method', 'experiment', 'preflight') if row.get(k) is None]
        if row.get('commitment') is None and state.get('resources') is None:
            missing.append('commitment_or_frozen_resources')
    if dimension in {'new_information', 'evidence_support'} and not (row.get('evidence') or {}).get('evidence'):
        missing.append('active_evidence')
    if snapshot['checkpoint_kind'] == 'result_review' and row.get('analysis') is None:
        missing.append('analysis')
    question_id = key + '_' + dimension
    projection = _candidate(row, dimension)
    coverage = []
    for material in ('hypothesis', 'method', 'experiment', 'analysis', 'commitment', 'preflight'):
        original = row.get(material)
        if original is None:
            continue
        projected = projection.get(material, {})
        for field in sorted(original):
            included = field in projected
            coverage.append(dict(material=material, field=field, value_sha256=digest(original[field]),
                status='included' if included else 'outside_dimension',
                reason=None if included else 'Administrative binding or execution detail outside this dimension contract.'))
    # Evidence statements, quotes, limitations and open questions stay complete.
    evidence = row.get('evidence')
    sources = {}
    if evidence is not None:
        evidence_key = 'e-' + digest(evidence)
        projection['evidence_ref'] = evidence_key
        sources[evidence_key] = deepcopy(evidence)
        coverage.append(dict(material='evidence', field='*', value_sha256=digest(evidence), status='included', reason=None))
    model_state = dict(question=state['question'], resources=deepcopy(state.get('resources')),
                       candidates={key: projection}, evidence_sources=sources)
    question = dict(type='score', criteria=criteria, instructions=(
        f'Assess candidates.{key} on {dimension} only. Resolve evidence_ref in evidence_sources. '
        'Judge only the declared scientific comparison and supplied contemporary material. '
        'Execution details are required for feasibility; the other dimensions do not certify protocol execution. '
        'Preserve counterevidence, conditions and unresolved questions. Missing support means uncertainty, '
        'not a negative experiment. Keep dimensions separate; do not infer future outcomes or the Policy choice.'))
    requirements = ['hypothesis']
    if dimension == 'feasibility':
        requirements += ['method', 'experiment', 'preflight', 'commitment_or_frozen_resources']
    if dimension in {'new_information', 'evidence_support'}:
        requirements.append('active_evidence')
    if snapshot['checkpoint_kind'] == 'result_review':
        requirements.append('analysis')
    bindings = deepcopy(snapshot['provenance'][key])
    if row.get('preflight_request_sha256'):
        bindings['preflight_request_sha256'] = row['preflight_request_sha256']
    if evidence is not None and evidence.get('source_evidence_view_sha256'):
        bindings['evidence_view_sha256'] = evidence['source_evidence_view_sha256']
    body = dict(question_id=question_id, candidate_id=key, dimension=dimension,
        requirements=requirements, status='missing_material' if missing else 'ready', missing=missing,
        source_bindings=bindings, coverage=coverage, model_state=model_state, question=question)
    return dict(body, unit_id=digest(body))


def _merge(left, right):
    result = deepcopy(left)
    for key, value in right.items():
        if key not in result:
            result[key] = deepcopy(value)
        elif isinstance(value, dict) and isinstance(result[key], dict):
            result[key] = _merge(result[key], value)
        elif result[key] != value:
            raise StateStoreError('Evaluation units disagree on a shared scientific value.')
    return result


def prepare(snapshot, *, input_limit=INPUT_LIMIT, max_questions=16):
    """Freeze whole question units, packing only losslessly compatible inputs."""
    from evaluation.direction_checkpoint import DIMENSIONS as rubrics
    _checked(snapshot)
    if type(input_limit) is not int or not 0 < input_limit <= INPUT_LIMIT:
        raise StateStoreError('Checkpoint input limit exceeds its authorized 24000 bound.')
    if type(max_questions) is not int or not 1 <= max_questions <= 16:
        raise StateStoreError('Checkpoint question count exceeds its service profile.')
    units, batches = [], []
    current = None
    for key in snapshot['scientific_state']['candidates']:
        for dimension in DIMENSIONS:
            unit = _unit(snapshot, key, dimension, rubrics[dimension])
            native = dict(model=MODEL, state=unit['model_state'], questions={unit['question_id']: unit['question']})
            unit['input_token_upper_bound'] = token_bound(native, encoding=UTF8_ENCODING)
            if unit['status'] == 'ready' and unit['input_token_upper_bound'] > input_limit:
                unit['status'] = 'input_capacity_exceeded'
            # unit_id describes the immutable semantic unit; capacity is a
            # separate derived diagnostic, never a smaller replacement input.
            units.append(unit)
            if unit['status'] != 'ready':
                continue
            proposed = native if current is None else _merge(current['payload'], native)
            if current is not None and (token_bound(proposed, encoding=UTF8_ENCODING) > input_limit
                                        or len(proposed['questions']) > max_questions):
                batches.append(current)
                current = None
                proposed = native
            if current is None:
                current = dict(payload=proposed, unit_ids=[], question_ids=[])
            else:
                current['payload'] = proposed
            current['unit_ids'].append(unit['unit_id'])
            current['question_ids'].append(unit['question_id'])
    if current is not None:
        batches.append(current)
    for batch in batches:
        batch['input_token_upper_bound'] = token_bound(batch['payload'], encoding=UTF8_ENCODING)
        batch['batch_id'] = digest(batch)
    body = dict(schema_version=VIEW_SCHEMA, contract=CONTRACT, checkpoint_id=snapshot['checkpoint_id'],
        source_state_ref=snapshot['source_state_ref'], encoding=UTF8_ENCODING, input_limit=input_limit, max_questions=max_questions,
        units=units, batches=batches,
        limits='Independent dimension judgments only. No fragment averaging, automatic closure or whole-design acceptance.')
    return dict(body, view_id=digest(body))


def validate_view(snapshot, value):
    expected = prepare(snapshot, input_limit=value.get('input_limit'), max_questions=value.get('max_questions'))
    if value != expected:
        raise StateStoreError('Evaluation view omits, changes or misbinds required checkpoint material.')
    return value
