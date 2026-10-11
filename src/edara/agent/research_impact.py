"""Deterministic impact of replacing explicitly bound artifact versions."""
from __future__ import annotations


def input_versions(execution, view=None):
    call = execution['skill_invocation']
    bindings = {field: ([call['inputs'][field]] if kind == 'sha256'
                       else list(call['inputs'][field]))
            for field, kind in execution['skill_spec']['input_schema'].items()
            if kind in {'sha256', 'sha256_list'}}
    if view is None:
        return bindings
    from .research_evidence_contracts import RESEARCH_ARTIFACT_COLLECTION_SCHEMA, RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA
    for field, values in bindings.items():
        expanded = set(values)
        pending = list(values)
        while pending:
            ref = view.reference('research_artifacts', pending.pop())
            if ref is not None and ref.object_schema in {'edara.scientific-feasibility-input/v1', 'edara.scientific-feasibility-input/v2'}:
                material=view.read_object(ref)
                members={r['sha256'] for r in material['sources'].values()} - expanded
                expanded.update(members);pending.extend(members)
                continue
            if ref is None or ref.object_schema not in {RESEARCH_ARTIFACT_COLLECTION_SCHEMA, RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA}:
                continue
            collection = view.read_object(ref)
            members = {collection['source_sha256'], *collection['items']} - expanded
            expanded.update(members)
            pending.extend(members)
        bindings[field] = sorted(expanded)
    return bindings


def artifact_impact(executions, targets, *, producer_nodes=None, nodes=None):
    """Keep execution identities distinct even when their output bytes match."""
    targets = set(targets)
    affected = set(targets)
    selected = {}
    lineage = None
    roots = set(producer_nodes or ())
    if producer_nodes is not None:
        lineage = {}
        for key in nodes:
            ancestors, pending = set(), list(nodes[key]['dependencies'])
            while pending:
                parent = pending.pop()
                if parent not in ancestors:
                    ancestors.add(parent)
                    pending.extend(nodes[parent]['dependencies'])
            lineage[key] = ancestors
        occurrences = {(sha, owner) for owner in roots for sha in targets}

    def causes_for(item):
        used = {sha for values in item['input_versions'].values() for sha in values}
        if lineage is None:
            return used & affected
        return {sha for sha, owner in occurrences
                if sha in used and owner in lineage[item['plan_node_id']]}

    while True:
        before = len(selected)
        for item in executions:
            used = {sha for values in item['input_versions'].values() for sha in values}
            causes = sorted(causes_for(item))
            if causes and item['invocation_id'] not in selected:
                selected[item['invocation_id']] = dict(item, affected_inputs=causes)
                affected.update(set(item['outputs']) - used)
                if lineage is not None:
                    occurrences.update((sha, item['plan_node_id']) for sha in set(item['outputs']) - used)
        if len(selected) == before:
            break
    # Recompute causes after closure so report details do not depend on row order.
    for item in selected.values():
        item['affected_inputs'] = sorted(causes_for(item))
    return dict(scope='recorded_execution_inputs' if lineage is None else 'recorded_execution_lineage', targets=sorted(targets),
                affected_artifacts=sorted(affected - targets),
                affected_executions=list(selected.values()),
                unaffected_executions=[item['invocation_id'] for item in executions
                                       if item['invocation_id'] not in selected
                                       and item.get('plan_node_id') not in roots],
                scientific_reassessment_required=True)


def revision_impact(executions, nodes, targets, *, replaced_nodes=(), producer_nodes=None, view=None):
    """Executed work follows input bindings; queued work follows plan dependencies."""
    rows = [dict(invocation_id=e['skill_invocation']['invocation_id'],
                 plan_node_id=e['skill_invocation']['plan_node_id'],
                 input_versions=input_versions(e, view),
                 outputs=e['skill_result']['output_artifact_sha256']) for e in executions]
    impact = artifact_impact(rows, targets, producer_nodes=producer_nodes, nodes=nodes)
    affected = set(replaced_nodes)
    affected.update(row['plan_node_id'] for row in impact['affected_executions'])
    affected.update(row['plan_node_id'] for row in rows if set(targets) & set(row['outputs'])
                    and (producer_nodes is None or row['plan_node_id'] in producer_nodes))
    while True:
        queued = {key for key, node in nodes.items()
                  if node['state'] not in {'verified', 'invalidated', 'superseded'}
                  and affected.intersection(node['dependencies'])}
        if queued <= affected:
            break
        affected.update(queued)
    impact['invalidated_nodes'] = sorted(key for key in affected if key in nodes
                                         and nodes[key]['state'] not in {'invalidated', 'superseded'})
    return impact


def invalidate_pending_dependencies(nodes):
    """A retired revision process can still have valid replacement outputs."""
    while True:
        invalid = {key for key, node in nodes.items()
                   if node['state'] in {'invalidated', 'superseded'}}
        queued = {key for key, node in nodes.items()
                  if node['state'] not in {'verified', 'invalidated', 'superseded'}
                  and invalid.intersection(node['dependencies'])}
        if not queued:
            return
        for key in queued:
            nodes[key]['state'] = 'invalidated'
