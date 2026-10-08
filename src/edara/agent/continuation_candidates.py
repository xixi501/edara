"""Collect existing source-bound options without defining a second scheduler."""


def collect(context, *, parent_ref=None):
    from .research_revision import choices
    from .work_successor import candidates
    # Revision choices already delegate material acquisition to discovery. Each
    # option keeps that producer's input binding and ordinary native executor.
    return choices(context) + candidates(context, parent_ref=parent_ref)


def obligations(view):
    from .research_revision import active_requests
    from .plan_state import read_plan
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    result = []
    for request in active_requests(view):
        selected = [dict(node_id=key, state=nodes[key]['state'],
                         capability_id=nodes[key]['capability_id'])
            for key, ref in view.references('revision_selections')
            if view.read_object(ref)['request_id'] == request['request_id'] and key in nodes]
        dependencies = request.get('consumer', {}).get('dependencies', [])
        blocked = [key for key in dependencies if nodes.get(key, {}).get('state') != 'verified']
        reason = ('dependencies_not_current' if blocked else 'selected_work_pending'
                  if any(n['state'] in {'pending', 'ready', 'verified'} for n in selected)
                  else 'evaluate_unused_revision_and_material_bindings')
        result.append(dict(request_ref=view.reference('revision_requests', request['request_id']).as_dict(),
            target_ref=request['target_ref'], selected_work=selected, blocked_dependencies=blocked,
            next_condition=reason))
    return result
