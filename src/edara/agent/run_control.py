"""Persistent native run control; scientific completion is independently derived."""
from __future__ import annotations

import json
from .contracts import _created_at
from .completion_checks import evaluate_evidence_state
from .model_budget_state import model_budget_usage
from .plan_state import read_plan
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .task_state import read_task_root

CONFIG_SCHEMA = "edara.agent-control-config/v1"
CONTROL_SCHEMA = "edara.agent-run-control/v2"
COMPLETION_SCHEMA = "edara.agent-completion/v1"
LIMITS = ("max_steps", "max_executor_calls", "max_network_requests", "max_download_bytes")


def control_config(view):
    root = read_task_root(view)
    try:
        value = json.loads(view.read_blob(ObjectRef.parse(root["config_capsule"])))['control']
    except (ValueError, KeyError, TypeError) as error:
        raise StateStoreError("Run lacks its frozen control configuration.") from error
    if (set(value) != {"schema_version", "target", "limits"} or value['schema_version'] != CONFIG_SCHEMA
            or value['target'] not in {"evidence-prefix", "proposal-prefix", "exploratory-experiment"}
            or set(value['limits']) != set(LIMITS)
            or any(type(value['limits'][k]) is not int or value['limits'][k] < 0 for k in LIMITS)
            or value['limits']['max_steps'] == 0):
        raise StateStoreError("Invalid native control limits or target.")
    return value


def validate_control(value):
    fields = {"schema_version", "control_id", "source_state_ref", "previous_ref", "created_at",
              "status", "reason_code", "turn_id", "completion_ref", "diagnostic"}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != CONTROL_SCHEMA:
        raise StateStoreError("Run control fields differ.")
    StateRef.parse(value['source_state_ref'])
    _created_at(value['created_at'], 'Control creation time')
    if value['status'] not in {"running", "paused", "completed"} or not value['reason_code']:
        raise StateStoreError("Run control status or reason is invalid.")
    diagnostic = value['diagnostic']
    if value['reason_code'] == 'engineering_failure':
        if (value['status'] != 'paused' or not isinstance(diagnostic, dict)
                or set(diagnostic) != {'error_type', 'message'}
                or not isinstance(diagnostic['error_type'], str) or not diagnostic['error_type']
                or not isinstance(diagnostic['message'], str)):
            raise StateStoreError('Engineering pause requires its error diagnosis.')
    elif diagnostic is not None:
        raise StateStoreError('Error diagnosis must belong to an engineering pause.')
    for field in ('previous_ref', 'completion_ref'):
        if value[field] is not None:
            ObjectRef.parse(value[field])
    if value['control_id'] != 'control-' + digest({k: v for k, v in value.items() if k != 'control_id'}):
        raise StateStoreError("Run control identity differs.")
    return value


def validate_completion(value):
    fields = {"schema_version", "source_state_ref", "graph_ref", "coverage_ref", "evidence_refs",
              "evaluator_identity", "verdict"}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != COMPLETION_SCHEMA:
        raise StateStoreError("Completion fields differ.")
    StateRef.parse(value['source_state_ref'])
    for ref in [value['graph_ref'], value['coverage_ref'], *value['evidence_refs']]:
        ObjectRef.parse(ref)
    return value


CONTROL_CODECS = (ObjectCodec('run_control', CONTROL_SCHEMA, validate_control, 'artifact_json'),
                  ObjectCodec('completion', COMPLETION_SCHEMA, validate_completion, 'artifact_json'))


def run_usage(view):
    from .network_state import network_usage
    models = model_budget_usage(view) if read_task_root(view)['permission_ceiling']['model_calls'] else {}
    subjects = subject_budget_usage(view)
    network = network_usage(view)
    network['network_requests'] += subjects['calls']
    return {'steps': len(view.references('turn_decisions')),
            'executor_calls': len(view.references('skill_invocations')),
            **network,
            **{key: subjects[key] + sum(row[key] for row in models.values())
               for key in ('calls', 'input_tokens', 'output_tokens')}}


def subject_request_reservation(view, request):
    from edara.llm.budget import _priced_microusd
    from .subject_api import subject_api_ports
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    ports = dict(subject_api_ports(config['subject_api']))
    setting = ports.get(request['port'])
    if setting is None or setting['identity'] != request['model_identity']:
        raise StateStoreError('Subject request differs from its frozen port identity.')
    output_tokens = request['parameters']['max_tokens']
    if output_tokens > setting['limits']['request_output_token_bound']:
        from .model_budget_state import ModelBudgetExceeded
        raise ModelBudgetExceeded('Subject request exceeds its output token reservation.')
    input_tokens = setting['limits']['request_input_token_bound']
    price = next(p for p in setting['billing_policy']['pricing']
                 if p['model'] == request['model_identity']['model_id'] and p['base_url'] == setting['base_url'])
    cost = _priced_microusd(input_tokens, price['input_microusd_per_million_tokens'])
    cost += _priced_microusd(output_tokens, price['output_microusd_per_million_tokens'])
    return dict(calls=1, input_tokens=input_tokens, output_tokens=output_tokens, cost_microusd=cost)


def subject_budget_usage(view):
    """Count stable requests once; unresolved delivery retains its reservation."""
    total = dict(calls=0, input_tokens=0, output_tokens=0, cost_microusd=0)
    for _, ref in view.references('subject_calls'):
        call = view.read_object(ref)
        response = (None if call['response_ref'] is None
                    else view.read_object(ObjectRef.parse(call['response_ref'])))
        if response is not None and response['usage'] is not None and response['status'] != 'uncertain':
            usage = dict(response['usage'])
            usage['calls'] = usage.pop('model_calls')
        else:
            usage = subject_request_reservation(view, view.read_object(ObjectRef.parse(call['request_ref'])))
            if response is not None and response['usage'] is not None:
                for key in usage:
                    usage[key] = max(usage[key], response['usage']['model_calls' if key == 'calls' else key])
        for key in total:
            total[key] += usage[key]
    return total


def remaining_budget(view):
    limits = control_config(view)['limits']
    used = run_usage(view)
    root = read_task_root(view)
    result = {k.removeprefix('max_'): max(0, limit - used[k.removeprefix('max_')]) for k, limit in limits.items()}
    result.update(model_calls=max(0, root['hard_budget']['max_model_calls'] - used['calls']),
                  input_tokens=max(0, root['hard_budget']['max_input_tokens'] - used['input_tokens']),
                  output_tokens=max(0, root['hard_budget']['max_output_tokens'] - used['output_tokens']),
                  cost_microusd=max(0,root['hard_budget']['max_cost_microusd']-run_model_cost(view)))
    return result


def run_model_cost(view):
    """This run's frozen-view charge bound; the shared ledger also gates sends."""
    from edara.llm.budget import _priced_microusd
    from .model_budget_state import read_model_authorization
    root=read_task_root(view)
    config=json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    policy=config.get('billing_policy')
    total=subject_budget_usage(view)['cost_microusd']
    if policy is None:
        return total
    authorization=read_model_authorization(view,root)
    for _,ref in view.references('model_calls'):
        call=view.read_object(ref)
        request=view.read_object(ObjectRef.parse(call['request_ref']))
        context=view.read_object(ObjectRef.parse(request['context_ref']))
        role=authorization['roles'][context['role']]
        price=next(p for p in policy['pricing'] if p['model']==request['model_identity']['model_id'] and p['base_url']==role['base_url'])
        usage=call['usage'] or dict(input_tokens=role['request_input_token_bound'],output_tokens=request['parameters']['max_tokens'])
        total+=_priced_microusd(usage['input_tokens'],price['input_microusd_per_million_tokens'])
        total+=_priced_microusd(usage['output_tokens'],price['output_microusd_per_million_tokens'])
    return total


def run_status(view, *, fast=False):
    from .connection_recovery import connection_status
    from .model_recovery import recovery_status
    record = view.get('run_control', 'current')
    result = {'state_ref': view.state_ref.as_dict(), 'status': 'uninitialized' if record is None else record['status'],
            'reason_code': None if record is None else record['reason_code'],
            'connections': connection_status(view),
            'model_recoveries': recovery_status(view)}
    if record is not None and record['diagnostic'] is not None:
        result['engineering_failure'] = record['diagnostic']
    if not fast:
        result.update(usage=run_usage(view), remaining=remaining_budget(view))
    return result


def completion_materials(view):
    """Select the current terminal W11 graph, never an arbitrary caller subset."""
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    results = {}
    for _, ref in view.references('action_attempts'):
        attempt = view.read_object(ref)
        node = nodes[attempt['plan_node_id']]
        capability = attempt['action_type']
        if capability not in {EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY}:
            continue
        gap_coverage = (
            capability == EVIDENCE_COVERAGE_CAPABILITY
            and attempt['result']['state'] == 'rejected'
            and attempt['result']['reason_code']
            == 'evidence_coverage_gap_requires_plan_revision'
        )
        if node['state'] != 'verified' and not (
            gap_coverage and node['state'] == 'invalidated'
        ):
            continue
        if attempt['result']['state'] != 'completed' and not gap_coverage:
            continue
        execution = view.read_object(ObjectRef.parse(attempt['source_execution']))
        outputs = execution['skill_result']['outputs']
        field = 'evidence_graph_sha256' if capability == EVIDENCE_GRAPH_CAPABILITY else 'coverage_sha256'
        sha = outputs[field]
        candidates = [ObjectRef.parse(r) for r in attempt['output_artifacts'] if r['sha256'] == sha]
        if len(candidates) != 1:
            raise StateStoreError("Completion output lacks its committed artifact.")
        results.setdefault(capability, []).append(
            (
                StateRef.parse(attempt['source_state_ref']).sequence,
                candidates[0],
            )
        )
    if len(results.get(EVIDENCE_GRAPH_CAPABILITY, [])) != 1:
        raise StateStoreError("Completion requires one active graph.")
    if not results.get(EVIDENCE_COVERAGE_CAPABILITY):
        raise StateStoreError("Completion requires active EvidenceCoverage.")
    graph = results[EVIDENCE_GRAPH_CAPABILITY][0][1]
    matching = [(sequence, ref) for sequence, ref in results[EVIDENCE_COVERAGE_CAPABILITY]
                if view.read_object(ref)['graph_sha256'] == graph.sha256]
    if not matching:
        raise StateStoreError('Completion requires EvidenceCoverage for the active graph.')
    coverage = max(matching, key=lambda item: item[0])[1]
    return graph, coverage


def derive_completion(view):
    from .evidence_state import read_evidence
    graph, coverage = completion_materials(view)
    evaluator = read_task_root(view)['reviewer_identity']
    verdict = evaluate_evidence_state(view, graph_ref=graph.as_dict(), coverage_ref=coverage.as_dict(), evaluator_identity=evaluator)
    evidence = read_evidence(view)
    refs = [view.reference('evidence', item['evidence_id']).as_dict() for item in evidence]
    return {'schema_version': COMPLETION_SCHEMA, 'source_state_ref': view.state_ref.as_dict(),
            'graph_ref': graph.as_dict(), 'coverage_ref': coverage.as_dict(), 'evidence_refs': refs,
            'evaluator_identity': evaluator, 'verdict': verdict}


def control_batch(store, *, status, reason_code, created_at, turn_id=None, completion=None, diagnostic=None):
    view = store.view()
    previous = view.reference('run_control', 'current')
    completion_ref = None if completion is None else store.put_object('completion', completion)
    body = dict(schema_version=CONTROL_SCHEMA, source_state_ref=view.state_ref.as_dict(),
                previous_ref=None if previous is None else previous.as_dict(), created_at=created_at,
                status=status, reason_code=reason_code, turn_id=turn_id,
                completion_ref=None if completion_ref is None else completion_ref.as_dict(), diagnostic=diagnostic)
    record = validate_control(body | {'control_id': 'control-' + digest(body)})
    ref = store.put_object('run_control', record)
    updates = [StateUpdate('run_control', 'current', ref), StateUpdate('control_events', record['control_id'], ref)]
    if turn_id is not None:
        updates.append(StateUpdate('turn_outcomes', turn_id, ref))
    if completion_ref is not None:
        updates.append(StateUpdate('completions', completion_ref.sha256, completion_ref))
        if status == 'running':
            from .native_proposal_state import evidence_gate_nodes
            from .plan_state import prepare_plan_updates
            updates.extend(prepare_plan_updates(store, expected_head=view.state_ref,
                plan_id=read_plan(view)['plan_id'],
                nodes=evidence_gate_nodes(view, completion_ref, completion=completion),
                created_at=created_at))
    return CommitBatch(tuple(updates), reason=reason_code)


def validate_control_transition(view, batch):
    from .turn_state import pending_turn
    if view.get('task', 'root') is None:
        return  # The task validator owns the single immutable initialization.
    config = control_config(view)
    old = view.get('run_control', 'current')
    controls = [u for u in batch.updates if u.collection == 'run_control']
    events = [u for u in batch.updates if u.collection == 'control_events']
    completions = [u for u in batch.updates if u.collection == 'completions']
    revision = any(u.collection == 'revision_requests' for u in batch.updates)
    if old is not None and old['status'] == 'completed' and not revision:
        raise StateStoreError('Completed research only accepts an explicit revision request.')
    if controls:
        if len(controls) != 1 or controls[0].key != 'current' or controls[0].value.kind != 'run_control':
            raise StateStoreError("Control update has an invalid collection binding.")
        record = validate_control(view.read_object(controls[0].value))
        previous = view.reference('run_control', 'current')
        if (record['source_state_ref'] != view.state_ref.as_dict()
                or record['previous_ref'] != (None if previous is None else previous.as_dict())
                or len(events) != 1 or events[0].value != controls[0].value or events[0].key != record['control_id']
                or view.reference('control_events', record['control_id']) is not None):
            raise StateStoreError("Control does not extend its current source and event chain.")
        if old is None:
            if record['status'] != 'running' or record['reason_code'] != 'initialized' or record['turn_id'] is not None:
                raise StateStoreError("Initial control must start the frozen task.")
        elif record['status'] == 'running':
            gate = (old['status'] == 'running' and config['target'] in {
                        'proposal-prefix',
                        'exploratory-experiment',
                    }
                    and record['completion_ref'] is not None and record['reason_code'] == 'evidence_gate_passed')
            from .connection_recovery import connection_status
            interrupted = (old['status']=='running' and record['reason_code']=='resumed'
                and record['turn_id'] is None and record['completion_ref'] is None and bool(connection_status(view)))
            if not gate and not interrupted and (old['status'] != 'paused' or record['reason_code'] != 'resumed' or record['turn_id'] is not None):
                raise StateStoreError("Resume requires a paused run or an interrupted unsent connection.")
        elif revision and record['status'] == 'paused' and record['reason_code'] == 'revision_requested':
            if old['status'] not in {'paused', 'completed'}:
                raise StateStoreError('Revision requires a durable pause or completion.')
        elif old['status'] != 'running':
            raise StateStoreError("Only a running task can pause or finish.")
        turn = pending_turn(view)
        if record['turn_id'] is not None:
            bindings = [u for u in batch.updates if u.collection == 'turn_outcomes']
            if (turn is None or turn['turn_id'] != record['turn_id'] or len(bindings) != 1
                    or bindings[0].key != record['turn_id'] or bindings[0].value != controls[0].value):
                raise StateStoreError("Control outcome does not consume its pending decision.")
            action = turn['selected_action']['action_type']
            if action not in {'pause', 'propose_finish'}:
                raise StateStoreError("A Skill turn cannot be consumed as a control outcome.")
            if action == 'pause' and (record['status'] != 'paused' or completions):
                raise StateStoreError("Pause cannot claim scientific completion.")
        if record['completion_ref'] is not None:
            from .research_revision import pending_requests
            if record['status'] == 'completed' and pending_requests(view):
                raise StateStoreError('Unresolved human revisions prevent completion.')
            ref = ObjectRef.parse(record['completion_ref'])
            if (len(completions) != 1 or completions[0].value != ref or completions[0].key != ref.sha256
                    or turn is None or turn['selected_action']['action_type'] != 'propose_finish'
                    or record['turn_id'] != turn['turn_id']):
                raise StateStoreError("Completion lacks its atomic finish decision.")
            from .native_proposal_state import target_completion, completion_status
            expected = target_completion(view)
            if view.read_object(ref) != expected:
                raise StateStoreError("Completion differs from independently verified current materials.")
            expected_status = completion_status(expected, config['target'])
            if record['status'] != expected_status:
                raise StateStoreError("Completion status differs from its independent verdict.")
            if expected_status == 'running':
                from .native_proposal_state import evidence_gate_nodes
                nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
                nodes.update({u.key:view.read_object(u.value)['node'] for u in batch.updates if u.collection == 'plan_nodes'})
                if [nodes[k] for k in sorted(nodes)] != evidence_gate_nodes(
                    view,
                    ref,
                    completion=expected,
                ):
                    raise StateStoreError('Non-terminal W11 gate has an unexpected Proposal continuation.')
        elif completions or record['status'] == 'completed':
            raise StateStoreError("Completion must be independently checked and atomically recorded.")
        if batch.terminal:
            raise StateStoreError('Scientific completion does not seal the research history.')
    elif events or completions or batch.terminal:
        raise StateStoreError("Control events and completion cannot bypass the control transaction.")
    for update in batch.updates:
        if update.collection == 'subject_calls' and view.reference('subject_calls', update.key) is None:
            if old is None or old['status'] != 'running':
                raise StateStoreError('Only an initialized running task may request a subject model.')
            root = read_task_root(view)
            if not root['permission_ceiling'].get('subject_api'):
                raise StateStoreError('Subject model calls are not authorized for this task.')
            call = view.read_object(update.value)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            reserved = subject_request_reservation(view, request)
            used = run_usage(view)
            from .model_budget_state import ModelBudgetExceeded
            for field in ('calls', 'input_tokens', 'output_tokens'):
                limit = 'max_model_calls' if field == 'calls' else 'max_' + field
                if used[field] + reserved[field] > root['hard_budget'][limit]:
                    raise ModelBudgetExceeded('Task subject ' + field + ' budget is exhausted.')
            if run_model_cost(view) + reserved['cost_microusd'] > root['hard_budget']['max_cost_microusd']:
                raise ModelBudgetExceeded('Task subject monetary budget is exhausted.')
            if used['network_requests'] + 1 > config['limits']['max_network_requests']:
                from .network_state import NetworkBudgetExceeded
                raise NetworkBudgetExceeded('Subject network request budget is exhausted.')
        if update.collection == 'plan':
            if view.read_object(update.value)['revision'] > read_task_root(view)['hard_budget']['max_plan_deltas']:
                raise StateStoreError('Run plan revision budget is exhausted.')
        if update.collection in {'turn_decisions', 'executions'}:
            used = run_usage(view)
            if any(used[k] > config['limits']['max_' + k] for k in ('network_requests', 'download_bytes')):
                raise StateStoreError('Network usage exceeded the frozen run budget.')
        if update.collection == 'model_calls':
            call = view.read_object(update.value)
            if call['phase'] == 'prepared' and (old is None or old['status'] != 'running'):
                raise StateStoreError('Only an initialized running task may request a model.')
            if call['phase'] in {'prepared', 'committed'}:
                from .model_budget_state import ModelBudgetExceeded, read_model_authorization
                from edara.llm.budget import _priced_microusd
                root = read_task_root(view)
                total_cost = run_model_cost(view)
                if call['phase'] == 'prepared':
                    request = view.read_object(ObjectRef.parse(call['request_ref']))
                    context = view.read_object(ObjectRef.parse(request['context_ref']))
                    limits = read_model_authorization(view, root)['roles'][context['role']]
                    if limits['billing_mode'] == 'priced':
                        frozen = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
                        price = next(p for p in frozen['billing_policy']['pricing']
                                     if p['model'] == request['model_identity']['model_id'] and p['base_url'] == limits['base_url'])
                        input_bound = limits['request_input_token_bound']
                        total_cost += _priced_microusd(input_bound, price['input_microusd_per_million_tokens'])
                        total_cost += _priced_microusd(request['parameters']['max_tokens'], price['output_microusd_per_million_tokens'])
                if total_cost > root['hard_budget']['max_cost_microusd']:
                    raise ModelBudgetExceeded('Task model monetary budget is exhausted.')
        if update.collection in {'turn_decisions', 'skill_invocations'}:
            if old is None or old['status'] != 'running':
                raise StateStoreError("Only an initialized running task may schedule work.")
            metric = 'steps' if update.collection == 'turn_decisions' else 'executor_calls'
            if run_usage(view)[metric] >= config['limits']['max_' + metric]:
                raise StateStoreError("Run " + metric + " budget is exhausted.")
