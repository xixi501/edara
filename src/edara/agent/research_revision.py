"""Human revision requests consumed by the existing Policy and execution loop."""
from __future__ import annotations

import json

from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .execution_state import read_skill_execution

SCHEMA = 'edara.research-revision-request/v1'
SELECTION_SCHEMA = 'edara.research-revision-selection/v2'
OUTCOME_SCHEMA = 'edara.research-revision-outcome/v1'


def validate_request(value):
    fields = {'schema_version', 'request_id', 'source_state_ref', 'target_ref',
              'execution_ref', 'instructions', 'created_at'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA:
        raise StateStoreError('Revision request fields differ.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['target_ref'])
    if ObjectRef.parse(value['execution_ref']).kind != 'skill_execution':
        raise StateStoreError('Revision requires its producing execution.')
    from .contracts import _created_at
    _created_at(value['created_at'], 'Revision time')
    if not isinstance(value['instructions'], str) or not value['instructions'].strip():
        raise StateStoreError('Revision instructions are required.')
    if value['request_id'] != 'revision-' + digest({k:v for k,v in value.items() if k != 'request_id'}):
        raise StateStoreError('Revision identity differs.')
    return value


def validate_selection(value):
    from .discovery_planning import validate_discovery_request, REQUEST_SCHEMA
    if set(value) != {'schema_version', 'request_id', 'purpose', 'turn_ref', 'source_state_ref', 'research_intent'} or value['schema_version'] != SELECTION_SCHEMA:
        raise StateStoreError('Revision selection fields differ.')
    if value['purpose'] not in {'revise', 'supplement'}:
        raise StateStoreError('Revision selection purpose differs.')
    validate_discovery_request({k:v for k,v in value.items() if k not in {'request_id', 'purpose'}} | {'schema_version': REQUEST_SCHEMA})
    return value


def validate_outcome(value):
    if set(value) != {'schema_version', 'request_id', 'execution_ref', 'replacements', 'impact'} or value['schema_version'] != OUTCOME_SCHEMA:
        raise StateStoreError('Revision outcome fields differ.')
    ObjectRef.parse(value['execution_ref'])
    return value


CODECS = (ObjectCodec('revision_request', SCHEMA, validate_request),
          ObjectCodec('revision_outcome', OUTCOME_SCHEMA, validate_outcome))


def pending_requests(view):
    return [view.read_object(ref) for key, ref in view.references('revision_requests')
            if view.reference('revision_outcomes', key) is None]


def preview(view, target, instructions, *, execution_id=None):
    from .research_history import execution_provenance
    from .execution_state import read_skill_executions
    from .research_impact import revision_impact
    from .research_capability_routing import RESEARCH_PRIMARY_OUTPUT
    from .proposal_capability_routing import PROPOSAL_PRIMARY_OUTPUT
    if not isinstance(instructions, str) or not instructions.strip():
        raise StateStoreError('Revision instructions are required.')
    ref = view.reference('research_artifacts', target)
    if ref is None:
        raise StateStoreError('Revision target is not a committed research artifact.')
    primary = {**RESEARCH_PRIMARY_OUTPUT, **PROPOSAL_PRIMARY_OUTPUT}
    candidates = [row for row in execution_provenance(view)
        if row['applicability'] == 'verified' and row['execution_status'] == 'completed'
        and row['output_bindings'].get(primary.get(row['capability_id'])) == target
        and target not in {sha for values in row['input_versions'].values() for sha in values}
        and (execution_id is None or row['invocation_id'] == execution_id)]
    if len(candidates) != 1:
        raise StateStoreError('Revision requires one active producing execution; select --execution when ambiguous.')
    producer = candidates[0]
    execution = read_skill_execution(view, ObjectRef.parse(producer['execution_ref']))
    if 'model_calls' not in execution['skill_spec']['required_permissions']:
        raise StateStoreError('Immutable sources and deterministic outputs require revising their upstream input.')
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    if any(nodes[key]['state'] != 'verified' for key in nodes[producer['plan_node_id']]['dependencies']):
        raise StateStoreError('Target inputs are no longer current; revise the active upstream artifact.')
    return dict(schema_version='edara.research-revision-preview/v1',
        state_ref=view.state_ref.as_dict(), target_ref=ref.as_dict(),
        execution_ref=producer['execution_ref'], instructions=instructions.strip(),
        impact=revision_impact(read_skill_executions(view), nodes, [target],
            replaced_nodes=[producer['plan_node_id']], producer_nodes=[producer['plan_node_id']], view=view),
        scientific_judgment=['Whether new evidence is needed', 'Whether the revised design passes review'])


def apply(store, *, expected, target, instructions, created_at, execution_id=None):
    from .run_control import control_batch
    if store.head() != expected:
        raise StateStoreError('Revision StateRef changed; preview the current state again.')
    report = preview(store.view(), target, instructions, execution_id=execution_id)
    body = dict(schema_version=SCHEMA, source_state_ref=expected.as_dict(),
        target_ref=report['target_ref'], execution_ref=report['execution_ref'],
        instructions=report['instructions'], created_at=created_at)
    request = validate_request(body | {'request_id':'revision-' + digest(body)})
    batch = control_batch(store, status='paused', reason_code='revision_requested', created_at=created_at)
    ref = store.put_object('revision_request', request)
    store.commit(expected, CommitBatch((*batch.updates,
        StateUpdate('revision_requests', request['request_id'], ref)), reason='revision_requested'))
    return dict(request=request, state_ref=store.head().as_dict(), impact=report['impact'])


def choices(context):
    view = context.store.view
    selected = {view.read_object(ref)['request_id'] for _,ref in view.references('revision_selections')}
    result = []
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    for request in pending_requests(view):
        if request['request_id'] in selected:
            continue
        old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
        if any(nodes[key]['state'] != 'verified' for key in nodes[old['plan_node_id']]['dependencies']):
            continue
        node = dict(node_id='node-' + request['request_id'], capability_id=old['capability_id'],
            dependencies=nodes[old['plan_node_id']]['dependencies'], state='pending')
        result.append(dict(action_type='propose_plan_delta', capability_id=node['capability_id'],
            plan_node_id=node['node_id'], description='Requested local revision: ' + request['instructions']
            + '\n<node>\n' + json.dumps(node) + '\n</node>\n<materials>\n'
            + json.dumps(['revision:' + request['request_id']]) + '\n</materials>'))
        if old['capability_id'].startswith('proposal.'):
            from .discovery_planning import choices as discovery_choices
            for option in discovery_choices(context, after_shortlist=True):
                if option['capability_id'] != 'literature.query.plan':
                    continue
                result.append({**option, 'description': 'Supplement evidence for the requested revision: '
                    + request['instructions'] + '\n' + option['description'] + '\n<materials>\n'
                    + json.dumps(['supplement:' + request['request_id']]) + '\n</materials>'})
    return result


def node_request(view, node_id):
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    found, seen, pending = {}, set(), [node_id]
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        selected = view.get('revision_selections', key)
        if selected is not None:
            found[selected['request_id']] = view.get('revision_requests', selected['request_id'])
        else:
            pending.extend(nodes[key]['dependencies'])
    unresolved = {key:value for key,value in found.items()
                  if view.reference('revision_outcomes', key) is None}
    if len(unresolved) > 1:
        raise StateStoreError('Revision execution has ambiguous request ancestry.')
    if unresolved:
        return next(iter(unresolved.values()))
    return max(found.values(), key=lambda value:value['source_state_ref']['sequence'], default=None)


def supplementing(view):
    from .plan_state import read_plan
    from .discovery_planning import proposal_recovery_nodes
    recovery = proposal_recovery_nodes(read_plan(view))
    from .policy_evidence_need import pending
    if recovery and pending(view):
        return True
    return bool(recovery) and any(view.read_object(ref)['purpose'] == 'supplement'
               and view.reference('revision_outcomes', view.read_object(ref)['request_id']) is None
               for key, ref in view.references('revision_selections'))


def supplement_impact(view, execution, *, output_refs=()):
    call, result = execution['skill_invocation'], execution['skill_result']
    from .research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
    if call['capability_id'] != EVIDENCE_COVERAGE_CAPABILITY or result['status'] != 'completed':
        return None
    from .policy_evidence_need import terminal_result
    terminal = terminal_result(view, node_id=call['plan_node_id'], capability=call['capability_id'], result=result,output_refs=output_refs)
    policy_evidence = terminal is not None and bool(terminal['evidence_refs'])
    if (call['capability_id'] != EVIDENCE_COVERAGE_CAPABILITY or result['status'] != 'completed'
            or (node_request(view, call['plan_node_id']) is None and not policy_evidence)):
        return None
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .research_impact import revision_impact
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    executions = read_skill_executions(view)
    bindings = [e for e in executions if e['skill_invocation']['capability_id'] == 'proposal.evidence.bind'
                and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified']
    return revision_impact(executions, nodes,
        [e['skill_result']['outputs']['evidence_view_sha256'] for e in bindings],
        replaced_nodes=[e['skill_invocation']['plan_node_id'] for e in bindings],
        producer_nodes=[e['skill_invocation']['plan_node_id'] for e in bindings], view=view)


def invocation_request(view, invocation_id):
    seen = set()
    while invocation_id not in seen:
        seen.add(invocation_id)
        prepared = view.get('skill_invocations', invocation_id)
        if prepared is None:
            return None
        node_id = prepared['invocation']['plan_node_id']
        repair = view.get('repair_requests', node_id)
        if repair is None:
            return node_request(view, node_id)
        feedback = view.get('output_feedback', repair['feedback_id'])
        original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
        invocation_id = original['invocation']['invocation_id']
    raise StateStoreError('Revision repair ancestry contains a cycle.')


def revision_system(view, invocation_id, system, *, role):
    if role != 'proposer':
        return system
    request = invocation_request(view, invocation_id)
    if request is None:
        return system
    return system + '\n\nHuman revision request (does not override source validity or scientific review):\n' + json.dumps(
        {k:request[k] for k in ('request_id', 'target_ref', 'instructions')}, ensure_ascii=True, sort_keys=True)


def derive_outcome(view, execution_ref):
    execution = read_skill_execution(view, execution_ref)
    call, result = execution['skill_invocation'], execution['skill_result']
    request = invocation_request(view, call['invocation_id'])
    if (request is None or result['status'] != 'completed'
            or view.reference('revision_outcomes', request['request_id']) is not None):
        return None
    old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))
    if call['capability_id'] != old['skill_invocation']['capability_id']:
        return None
    replacements = {value:result['outputs'][key] for key,value in old['skill_result']['outputs'].items()
        if old['skill_spec']['output_schema'][key] == 'sha256' and key in result['outputs']
        and result['outputs'][key] != value}
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .research_impact import revision_impact
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    impact = revision_impact(read_skill_executions(view), nodes, replacements,
        replaced_nodes=[old['skill_invocation']['plan_node_id']],
        producer_nodes=[old['skill_invocation']['plan_node_id']], view=view)
    return dict(schema_version=OUTCOME_SCHEMA, request_id=request['request_id'],
        execution_ref=execution_ref.as_dict(), replacements=replacements, impact=impact)


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection == 'revision_selections':
            selection = validate_selection(view.read_object(update.value))
            request = view.get('revision_requests', selection['request_id'])
            if (request is None or view.reference('revision_selections', update.key) is not None
                    or view.reference('revision_outcomes', selection['request_id']) is not None):
                raise StateStoreError('Revision selection requires an unresolved request and cannot be overwritten.')
    requests = [u for u in batch.updates if u.collection == 'revision_requests']
    outcomes = [u for u in batch.updates if u.collection == 'revision_outcomes']
    if requests:
        from .turn_state import pending_turn
        from .model_recovery import active_calls
        control = view.get('run_control', 'current')
        if (control is None or control['status'] not in {'paused', 'completed'} or pending_turn(view) is not None
                or pending_requests(view) or any(c['phase'] != 'committed' for _,c in active_calls(view))):
            raise StateStoreError('Revision requires a durable idle pause or completion with no unresolved requests.')
        if len(requests) != 1 or batch.terminal:
            raise StateStoreError('Submit one revision request per paused state.')
        update = requests[0]
        request = validate_request(view.read_object(update.value))
        old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
        expected = preview(view, request['target_ref']['sha256'], request['instructions'], execution_id=old['invocation_id'])
        if (request['source_state_ref'] != view.state_ref.as_dict() or request['target_ref'] != expected['target_ref']
                or request['execution_ref'] != expected['execution_ref'] or request['request_id'] != update.key
                or view.reference('revision_requests', update.key) is not None):
            raise StateStoreError('Revision request differs from its current preview.')
        allowed = {
            ('revision_requests', update.key), ('run_control', 'current'),
            *[(u.collection, u.key) for u in batch.updates if u.collection == 'control_events'],
            *[(u.collection, u.key) for u in batch.updates if u.collection == 'run_summaries'],
        }
        if {(u.collection,u.key) for u in batch.updates} != allowed:
            raise StateStoreError('Revision submission cannot modify research artifacts.')
        controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
        if len(controls) != 1 or controls[0]['status'] != 'paused' or controls[0]['reason_code'] != 'revision_requested':
            raise StateStoreError('Revision must atomically enter a pending paused state.')
    expected_outcomes = {}
    for update in batch.updates:
        if update.collection == 'executions':
            outcome = derive_outcome(view, update.value)
            if outcome is not None:
                expected_outcomes[outcome['request_id']] = outcome
    if {u.key:view.read_object(u.value) for u in outcomes} != expected_outcomes:
        raise StateStoreError('Revision outcome differs from its actual execution and dependency impact.')
    if any(view.reference('revision_outcomes', u.key) is not None for u in outcomes):
        raise StateStoreError('Revision outcomes cannot be overwritten.')
