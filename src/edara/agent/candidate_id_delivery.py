"""One-use, zero-model delivery of a source-bound initial candidate response."""
from copy import deepcopy
import json

from edara.errors import ArtifactValidationError
from .store_v2 import ObjectRef, StateStoreError, digest

PROFILE = 'conditioned-id-delivery/v1'
TRANSFORM = 'edara.candidate-id-canonicalization/v1'
REUSE = 'edara.model-output-reuse/v3'
CAPABILITY = 'proposal.hypothesis.compose'
ZERO_USAGE = dict(cost_microusd=0, executor_calls=1, model_calls=0, network_requests=0)
DELIVERY_FIELDS = {'transform', 'source_call_id', 'source_call_ref', 'request_ref', 'response_ref',
    'receipt_ref', 'payload_sha256', 'normalized_sha256', 'hypothesis_set_sha256', 'mapping'}


def enabled(view):
    from .resume_state import current, CONTINUATION_CONTRACT
    row = current(view)
    return (row is not None and row.get('continuation_contract') == CONTINUATION_CONTRACT
            and 'agent/candidate_id_delivery.py' in row['package_sources'])


def normalize(response, *, anchor, evidence):
    """Change only candidate-local IDs; scientific content is never repaired here."""
    from .proposal_condition_runtime import build_candidates
    if not isinstance(response, dict) or set(response) != {'candidates'} or not isinstance(response['candidates'], list) or len(response['candidates']) != 2:
        raise ArtifactValidationError('ID delivery requires exactly two complete candidate envelopes.')
    value, mapping = deepcopy(response), []
    rows = {row['evidence_id']: row for row in evidence['evidence']}
    for ci, candidate in enumerate(value['candidates']):
        if not isinstance(candidate, dict) or not isinstance(candidate.get('payload'), dict):
            raise ArtifactValidationError('ID delivery requires complete candidate payload objects.')
        payload = candidate.get('payload', {})
        uses = payload.get('material_uses')
        if 'interactions' in payload or not isinstance(uses, list) or not uses:
            raise ArtifactValidationError('ID delivery only supports initial candidates without interactions.')
        for ui, use in enumerate(uses):
            if (not isinstance(use, dict) or not isinstance(use.get('use_id'), str)
                    or not isinstance(use.get('atom_id'), str)):
                raise ArtifactValidationError('ID delivery requires an explicit original use identifier.')
            ids = use.get('evidence_ids')
            if not isinstance(ids, list) or not ids or any(not isinstance(key, str) or key not in rows for key in ids):
                raise ArtifactValidationError('ID delivery cannot invent or replace Evidence.')
            cited = [rows[key] for key in ids]
            targets = {row['target_atom_id'] for row in cited}
            if len(targets) != 1:
                raise ArtifactValidationError('ID delivery requires one exact cited atom target.')
            target = next(iter(targets))
            if (use.get('atom_id') not in {target, 'atom:' + target}
                    or any(use.get('source_condition') != row.get('source_context', {}).get('atom', {}).get('technical_atom', {}).get('condition') for row in cited)):
                raise ArtifactValidationError('ID delivery cannot change the scientific atom or its condition.')
            new_id = 'material-use-' + str(ui + 1)
            mapping.append(dict(candidate_index=ci, use_index=ui, old_use_id=use['use_id'], new_use_id=new_id,
                                old_atom_id=use['atom_id'], new_atom_id=target))
            use.update(use_id=new_id, atom_id=target)
    candidates, _ = build_candidates(value, anchor=anchor, view=evidence)
    return value, mapping, candidates


def strategy_key(view, prepared):
    from .output_feedback import research_failure_key
    call = prepared['invocation']
    operation = research_failure_key(view, call['capability_id'], 'operation', call['inputs'],
        skill_spec_sha256='0' * 64, invocation_id=call['invocation_id'])
    return digest(dict(profile=PROFILE, capability=CAPABILITY, operation=operation))


def binding(view, feedback):
    """Derive the sole latest compatible failure; never select a nicer old answer."""
    from .work_successor import _Ineligible, COLLECTION
    from .condition_aware_proposal import effective, CONFIG
    from .resume_state import continuation_enabled
    from .output_feedback import feedbacks, feedback_applicable, exhausted_operation
    from .plan_state import read_plan
    from .review_cycle import dependency_refs
    from .research_revision import node_request
    config = effective(view)
    if not continuation_enabled(view) or config is None or config['schema_version'] != CONFIG or feedback.get('prepared_ref') is None:
        raise _Ineligible('implementation_or_source_not_bound')
    prepared = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
    call = prepared['invocation']
    if (call['capability_id'] != CAPABILITY or prepared['skill_spec']['skill_version'] not in {'condition-aware-v1', 'condition-aware-v2'}
            or call['inputs'].get('hypothesis_set_sha256') != '0' * 64 or call['inputs'].get('comparison_sha256') != '0' * 64
            or view.get(COLLECTION, call['plan_node_id']) is not None):
        raise _Ineligible('not_initial_conditioned_compose')
    key = strategy_key(view, prepared)
    related = []
    for item in feedbacks(view):
        if item.get('prepared_ref') is None or item['capability_id'] != CAPABILITY:
            continue
        other = view.read_object(ObjectRef.parse(item['prepared_ref']))
        if strategy_key(view, other) == key:
            related.append(item)
    if (not related or max(related, key=lambda f: f['source_state_ref']['sequence']) != feedback
            or exhausted_operation(view, call) is None):
        raise _Ineligible('not_latest_exhausted_candidate_failure')
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    node = nodes.get(call['plan_node_id'])
    if (node is None or node['state'] != 'failed' or not feedback_applicable(view, feedback, nodes)
            or any(nodes[n]['state'] != 'verified' for n in node['dependencies'])):
        raise _Ineligible('source_or_recursive_dependencies_not_current')
    execution = view.reference('executions', call['invocation_id'])
    result = None if execution is None else view.read_object(execution)['skill_result']
    if result is None or result['status'] != 'failed' or result['reason_code'] != 'model_output_invalid':
        raise _Ineligible('failure_execution_not_committed')
    from .stage_checkpoints import effective_skill_specs
    if prepared['skill_spec'] not in effective_skill_specs(view):
        raise _Ineligible('registered_strategy_not_installed')
    from .model_transport import ProviderOutputEmpty, ProviderOutputTruncated
    try:
        delivery, _, _ = source_delivery(view, prepared, feedback)
    except (ArtifactValidationError, json.JSONDecodeError, ProviderOutputEmpty, ProviderOutputTruncated):
        raise _Ineligible('saved_candidate_not_compatible') from None
    try:
        ancestors = dependency_refs(view, call['plan_node_id'])
    except StateStoreError:
        raise _Ineligible('source_or_recursive_dependencies_not_current') from None
    parent = node_request(view, call['plan_node_id'])
    return dict(source_execution_ref=execution.as_dict(), source_prepared_ref=feedback['prepared_ref'],
        feedback_ref=view.reference('output_feedback', feedback['feedback_id']).as_dict(),
        parent_ref=None if parent is None else view.reference('revision_requests', parent['request_id']).as_dict(),
        capability_id=CAPABILITY, inputs=deepcopy(call['inputs']), dependencies=list(node['dependencies']),
        dependency_refs=ancestors, delivery_profile=PROFILE,
        required_outputs=sorted(k for k, v in prepared['skill_spec']['output_schema'].items() if v == 'sha256'),
        strategy_key=key, delivery=delivery)


def source_delivery(view, prepared, feedback):
    from .output_composition import effective_payload
    from .model_transport import research_request_sha256
    from .research_workspace_v2 import ResearchArtifactReadView
    from .proposal_contracts import _digest
    call_id = feedback['candidate_source_call_id']
    call = view.get('model_calls', call_id)
    if feedback['call_ids'] != [call_id] or call is None or call['phase'] != 'committed' or call['response_ref'] is None:
        raise ArtifactValidationError('ID delivery requires the complete latest committed candidate response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    if request['operation_id'] != prepared['invocation']['invocation_id'] + ':model:proposer:0':
        raise ArtifactValidationError('ID delivery source is not its original candidate author call.')
    request_hash = research_request_sha256(request['model_identity'], request['messages'])
    receipts = [ObjectRef.parse(ref) for ref in feedback['receipt_refs']
                if view.read_object(ObjectRef.parse(ref))['request_sha256'] == request_hash]
    if len(receipts) != 1:
        raise ArtifactValidationError('ID delivery requires its unique original paid receipt.')
    reader = ResearchArtifactReadView(view)
    inp = prepared['invocation']['inputs']
    payload = effective_payload(view, call_id)
    normalized, mapping, candidates = normalize(payload, anchor=reader.read_json(inp['anchor_sha256']),
                                               evidence=reader.read_json(inp['evidence_view_sha256']))
    return dict(transform=TRANSFORM, source_call_id=call_id, source_call_ref=view.reference('model_calls', call_id).as_dict(),
        request_ref=call['request_ref'], response_ref=call['response_ref'], receipt_ref=receipts[0].as_dict(),
        payload_sha256=digest(payload), normalized_sha256=digest(normalized),
        hypothesis_set_sha256=_digest(candidates), mapping=mapping), normalized, view.read_object(receipts[0])


def validate_delivery(value):
    if (not isinstance(value, dict) or set(value) != DELIVERY_FIELDS or value['transform'] != TRANSFORM
            or not isinstance(value['source_call_id'], str) or not isinstance(value['mapping'], list)):
        raise StateStoreError('Candidate ID delivery contract differs.')
    for key in ('source_call_ref', 'request_ref', 'response_ref', 'receipt_ref'):
        ObjectRef.parse(value[key])
    for key in ('payload_sha256', 'normalized_sha256', 'hypothesis_set_sha256'):
        if not isinstance(value[key], str) or len(value[key]) != 64:
            raise StateStoreError('Candidate ID delivery digest is invalid.')
    for row in value['mapping']:
        if (not isinstance(row, dict) or set(row) != {'candidate_index', 'use_index', 'old_use_id', 'new_use_id', 'old_atom_id', 'new_atom_id'}
                or any(type(row[k]) is not int or row[k] < 0 for k in ('candidate_index', 'use_index'))
                or any(not isinstance(row[k], str) for k in ('old_use_id', 'new_use_id', 'old_atom_id', 'new_atom_id'))):
            raise StateStoreError('Candidate ID mapping is invalid.')


def selected(view, invocation):
    from .work_successor import for_node, inputs
    row = for_node(view, invocation['plan_node_id'])
    if row is None or row['binding']['delivery_profile'] != PROFILE:
        return None
    b = row['binding']
    if invocation['capability_id'] != CAPABILITY or invocation['inputs'] != b['inputs']:
        raise StateStoreError('ID delivery invocation changed selected scientific inputs.')
    from .plan_state import read_plan
    node = next(n for n in read_plan(view)['nodes'] if n['node_id'] == invocation['plan_node_id'])
    inputs(view, node)  # Recheck recursive dependencies at execution and replay.
    prepared = view.read_object(ObjectRef.parse(b['source_prepared_ref']))
    if invocation['skill_spec_sha256'] != prepared['invocation']['skill_spec_sha256']:
        raise StateStoreError('ID delivery cannot change the original compose Skill contract.')
    delivery, payload, receipt = source_delivery(view, prepared, view.read_object(ObjectRef.parse(b['feedback_ref'])))
    if delivery != b['delivery'] or strategy_key(view, prepared) != b['strategy_key']:
        raise StateStoreError('ID delivery changed its selected source, mapping or scientific work.')
    return row, payload, receipt


def reuse_record(view, call):
    material = selected(view, call)
    if material is None:
        return None
    row, payload, receipt = material
    from .output_context import scientific_prompt
    b = row['binding']; d = b['delivery']
    request = view.read_object(ObjectRef.parse(d['request_ref']))
    record = dict(schema_version=REUSE, invocation_id=call['invocation_id'], call_id=d['source_call_id'],
        feedback_ref=b['feedback_ref'], receipt_ref=d['receipt_ref'],
        prompt_sha256=digest(scientific_prompt(view, request)),
        successor_ref=view.reference('work_successor_selections', call['plan_node_id']).as_dict())
    return payload, receipt, record


def reuse_for_skill(proposer, call):
    model = getattr(proposer, 'model', None)
    journal = getattr(getattr(model, 'transport', None), 'journal', None)
    if journal is None:
        return None
    result = reuse_record(journal.store.view(), call)
    if result is None:
        return None
    payload, receipt, record = result
    model.reuses.append(journal.store.put_object('output_reuse', record))
    return payload, receipt, dict(ZERO_USAGE)


def require_consumer(skill, store):
    """Fail before entering any author port when this no-send profile is selected."""
    model = getattr(getattr(skill, 'proposer', None), 'model', None)
    journal = getattr(getattr(model, 'transport', None), 'journal', None)
    if journal is None or journal.store is not store or not isinstance(getattr(model, 'reuses', None), list):
        raise StateStoreError('Selected ID delivery requires its bound native journal; model fallback is forbidden.')


def replay_payload(view, batch, call, response):
    result = reuse_record(view, call)
    if result is None:
        return response
    payload, _, expected = result
    reuses = [view.read_object(u.value) for u in batch.updates if u.collection == 'output_reuses'
              and view.read_object(u.value)['invocation_id'] == call['invocation_id']]
    if reuses != [expected] or digest(response) != selected(view, call)[0]['binding']['delivery']['payload_sha256']:
        raise StateStoreError('ID delivery lacks its exact saved response reuse.')
    return payload


def validate_reuse(view, batch, update, value):
    prepared = view.get('skill_invocations', value['invocation_id'])
    if prepared is None:
        raise StateStoreError('ID reuse lacks its prepared successor.')
    call = prepared['invocation']
    result = reuse_record(view, call)
    executions = [view.read_object(u.value) for u in batch.updates if u.collection == 'executions'
                  and view.read_object(u.value)['prepared_ref'] == view.reference('skill_invocations', call['invocation_id']).as_dict()]
    if (result is None or value != result[2] or update.key != call['invocation_id'] + ':proposer:0'
            or view.reference('output_reuses', update.key) is not None or len(executions) != 1
            or executions[0]['skill_result']['status'] != 'completed' or executions[0]['skill_result']['usage'] != ZERO_USAGE
            or any(u.collection == 'model_calls' for u in batch.updates)
            or any(view.read_object(ref)['operation_id'].startswith(call['invocation_id'] + ':model:') for _, ref in view.references('model_requests'))):
        raise StateStoreError('ID delivery must consume its saved source once with zero new model work.')
    row = selected(view, call)[0]
    if executions[0]['skill_result']['outputs'].get('hypothesis_set_sha256') != row['binding']['delivery']['hypothesis_set_sha256']:
        raise StateStoreError('ID delivery changed its fully validated candidate set.')
