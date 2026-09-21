"""Read-only history and execution provenance from the authoritative store."""
from __future__ import annotations

import json
import hashlib

from .execution_state import read_skill_executions
from .research_impact import artifact_impact, input_versions
from .store_v2 import ObjectRef, StateStoreError


def execution_provenance(view):
    bindings = {}
    for turn_id, prepared_ref in view.references('turn_invocations'):
        bindings.setdefault(prepared_ref.sha256, []).append(turn_id)
    records = []
    for item in read_skill_executions(view):
        call, result = item['skill_invocation'], item['skill_result']
        prepared = view.reference('skill_invocations', call['invocation_id'])
        node = view.get('plan_nodes', call['plan_node_id'])
        inputs = input_versions(item, view)
        turns = bindings.get(prepared.sha256, [])
        records.append(dict(
            invocation_id=call['invocation_id'], capability_id=call['capability_id'],
            plan_node_id=call['plan_node_id'],
            execution_ref=view.reference('executions', call['invocation_id']).as_dict(),
            source_state_ref=call['source_state_ref'], input_versions=inputs,
            outputs=result['output_artifact_sha256'],
            execution_status=result['status'], failure_class=result['failure_class'],
            applicability=None if node is None else node['node']['state'],
            scientific_outcome=result['outcome'], usage=result['usage'],
            output_bindings=result['outputs'],
            decisions=[view.get('turn_decisions', key) for key in sorted(turns)],
        ))
    return records


def execution_impact(view, targets, *, producer_nodes=None):
    """Follow actual invocation inputs; scientific relevance needs separate review."""
    from .plan_state import read_plan
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']} if producer_nodes is not None else None
    return artifact_impact(execution_provenance(view), targets, producer_nodes=producer_nodes, nodes=nodes)


def context_provenance(view, sha256=None):
    records = []
    for key, ref in view.references('context_plans'):
        plan = view.read_object(ref)
        batches, summaries, results = [], [], []
        for collection, output in (('context_batches', batches), ('context_summaries', summaries),
                                   ('context_management', results)):
            for _, child_ref in view.references(collection):
                child = view.read_object(child_ref)
                if child['plan_ref'] == ref.as_dict():
                    output.append(dict(artifact_ref=child_ref.as_dict(), **child))
        related = {ref.sha256, *plan['source_hashes'],
                   *(item['artifact_ref']['sha256'] for item in batches + summaries + results)}
        if sha256 is not None and sha256 not in related:
            continue
        calls = []
        for call_id in sorted({call_id for item in results
                               for call_id in (item['call_id'], item.get('coverage_call_id')) if call_id is not None}):
            call = view.get('model_calls', call_id)
            calls.append(dict(call_id=call_id, phase=call['phase'], request_ref=call['request_ref'],
                              response_ref=call['response_ref'], usage=call['usage']))
        from .context_list_batches import records as list_records, frontier
        from .context_list_work import work
        frozen = work(plan)
        coverage = None
        if frozen is not None and list_records(view, ref):
            pending, completed = frontier(view, ref, plan)
            coverage = dict(total_work_items=len(frozen['work_ids']),
                completed_work_ids=[identity for row in completed for identity in row['work_ids']],
                remaining_work_ids=[identity for start, end in pending for identity in frozen['work_ids'][start:end]],
                pending_partitions=[list(interval) for interval in pending],
                parent_prepared_ref=plan['prepared_ref'], original_request_sha256=hashlib.sha256(plan['prompt'].encode()).hexdigest())
        records.append(dict(plan_ref=ref.as_dict(), source_state_ref=plan['state_ref'],
            turn_id=plan['turn_id'], capability_id=plan['capability_id'], operation_id=plan['operation_id'],
            source_hashes=plan['source_hashes'], budget=plan['budget'],
            capacity_diagnostic=plan.get('capacity_diagnostic'),
            resolved=view.reference('context_resolutions', key) is not None,
            batches=sorted(batches, key=lambda item: item['sequence']),
            summaries=sorted(summaries, key=lambda item: item['sequence']), results=results, calls=calls, work_coverage=coverage))
    return records


def history_report(store, reference=None):
    view = store.view(reference)
    events = store.history(view.state_ref)
    previous = {}
    rows = []
    for event in events:
        changes = []
        for item in event['updates']:
            identity = item['collection'], item['key']
            changes.append(dict(item, replaces=previous.get(identity)))
            previous[identity] = item['value']
        rows.append(dict(state_ref=event['state_ref'], reason=event['reason'],
                         terminal=event['terminal'], changes=changes,
                         audit_refs=event['audit_refs']))
    return dict(schema_version='edara.research-history/v1', state_ref=view.state_ref.as_dict(),
                integrity_scope='fixed_state_and_requested_objects; full_audit_not_run',
                events=rows, executions=execution_provenance(view), context_management=context_provenance(view))


def diff_report(store, from_ref, to_ref):
    before, after = store.view(from_ref), store.view(to_ref)
    collections = sorted({item['collection'] for event in store.history(to_ref)
                          for item in event['updates']})
    changes = []
    for group, key in store.changed_keys(from_ref, to_ref, collections):
        old, new = before.reference(group, key), after.reference(group, key)
        changes.append(dict(collection=group, key=key,
                            before=None if old is None else old.as_dict(),
                            after=None if new is None else new.as_dict(),
                            net_changed=old != new))
    return dict(schema_version='edara.research-diff/v1', from_ref=from_ref.as_dict(),
                to_ref=to_ref.as_dict(), changes=changes)


def explain_report(store, sha256, reference=None):
    view = store.view(reference)
    occurrences = []
    target = None
    for event in store.history(view.state_ref):
        refs = [item['value'] for item in event['updates']] + event['audit_refs']
        matching = [ref for ref in refs if ref['sha256'] == sha256]
        if matching:
            target = ObjectRef.parse(matching[0])
            occurrences.append(dict(state_ref=event['state_ref'], reason=event['reason']))
    if target is None:
        raise StateStoreError('Artifact is not committed at the requested StateRef.')
    executions = execution_provenance(view)
    return dict(schema_version='edara.research-explanation/v1', state_ref=view.state_ref.as_dict(),
                artifact_ref=target.as_dict(), committed_occurrences=occurrences,
                producers=[item for item in executions if sha256 in item['outputs']],
                impact=execution_impact(view, [sha256]), context_management=context_provenance(view, sha256))


def render_report(report):
    """Readable navigation over the same authoritative facts as JSON output."""
    schema = report.get('schema_version')
    if schema == 'edara.research-revision-preview/v1' or 'request' in report and 'impact' in report:
        submitted = report.get('request')
        request = submitted or report
        impact = report['impact']
        rows = ['Revision submitted' if submitted else 'Revision preview (read-only)',
                'StateRef: ' + json.dumps(report['state_ref'], sort_keys=True),
                'Target: ' + request['target_ref']['sha256'],
                'Producer: ' + request['execution_ref']['sha256'],
                'Instructions: ' + request['instructions'],
                'Affected executions:']
        rows.extend('  ' + item['invocation_id'] + ': ' + ', '.join(item['affected_inputs'])
                    for item in impact['affected_executions'])
        rows.extend(['Reusable by recorded dependencies:',
                     *('  ' + key for key in impact['unaffected_executions']),
                     'Scientific reassessment: evidence sufficiency and revised design review remain required.'])
        return '\n'.join(rows)
    if schema not in {'edara.research-history/v1', 'edara.research-diff/v1',
                      'edara.research-explanation/v1'}:
        return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    def state(value):
        return str(value['sequence']) + ' ' + value['sha256']
    def reference(value):
        return '(none)' if value is None else value['kind'] + ':' + value['sha256']
    rows = [schema]
    if 'state_ref' in report:
        rows.append('State: ' + state(report['state_ref']))
    if schema == 'edara.research-diff/v1':
        rows.extend(['From: ' + state(report['from_ref']), 'To: ' + state(report['to_ref'])])
        for change in report['changes']:
            rows.extend(['', change['collection'] + '/' + change['key'],
                         '  Before: ' + reference(change['before']),
                         '  After:  ' + reference(change['after']),
                         '  Net changed: ' + str(change['net_changed'])])
        return '\n'.join(rows)
    if schema == 'edara.research-history/v1':
        rows.append('Integrity: ' + report['integrity_scope'])
        for event in report['events']:
            rows.extend(['', 'Commit ' + state(event['state_ref']) + ' [' + event['reason'] + ']'])
            for change in event['changes']:
                rows.append('  ' + change['collection'] + '/' + change['key'] + ': '
                            + reference(change['replaces']) + ' -> ' + reference(change['value']))
        executions = report['executions']
    else:
        rows.append('Artifact: ' + reference(report['artifact_ref']))
        for event in report['committed_occurrences']:
            rows.append('Committed: ' + state(event['state_ref']) + ' [' + event['reason'] + ']')
        impact = report['impact']
        rows.extend(['Impact scope: ' + impact['scope'],
                     'Needs scientific reassessment: ' + str(impact['scientific_reassessment_required']),
                     'Affected executions: ' + ', '.join(e['invocation_id'] for e in impact['affected_executions']),
                     'Executions without affected recorded inputs: ' + ', '.join(impact['unaffected_executions'])])
        executions = report['producers']
    for entry in report.get('context_management', []):
        rows.extend(['', 'Context plan ' + entry['plan_ref']['sha256'],
                     '  Original operation: ' + entry['operation_id'],
                     '  Batches: ' + str(len(entry['summaries'])) + '/' + str(len(entry['batches'])),
                     '  Resolved: ' + str(entry['resolved']),
                     '  Calls: ' + json.dumps(entry['calls'], sort_keys=True)])
        coverage = entry.get('work_coverage')
        if coverage is not None:
            rows.append('  Frozen list work: ' + json.dumps(coverage, sort_keys=True))
        for result in entry['results']:
            if 'batch_id' in result:
                rows.append('  List batch ' + result['batch_id'] + ': ' + result['batch_status']
                            + '; partition=' + json.dumps(result['partition'])
                            + '; call=' + str(result['call_id']))
    for entry in executions:
        rows.extend(['', 'Execution ' + entry['invocation_id'] + ' [' + entry['capability_id'] + ']',
                     '  Result: ' + entry['execution_status'] + '; applicability: ' + str(entry['applicability']),
                     '  Scientific outcome: ' + entry['scientific_outcome'],
                     '  Inputs: ' + json.dumps(entry['input_versions'], sort_keys=True),
                     '  Outputs: ' + json.dumps(entry['output_bindings'], sort_keys=True),
                     '  Usage: ' + json.dumps(entry['usage'], sort_keys=True),
                     '  Decisions: ' + json.dumps(entry['decisions'], sort_keys=True)])
    return '\n'.join(rows)
