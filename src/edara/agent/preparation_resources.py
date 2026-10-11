"""Resource questions derived from committed preparation requirements.

The native writer reconciles these records at a safe point. A fulfilled resource
question only permits replanning; it never validates a preparation artifact.
"""
from . import resources
from .store_v2 import CommitBatch, StateStoreError, digest


def active_designs(view):
    from .preparation_authority import current
    from .scientific_authority import enabled as science_enabled
    if current(view) is None and not science_enabled(view):return []
    from .native_routing import native_routing_context
    from .research_capability_routing import outputs_by_node
    context=native_routing_context(view);outputs=outputs_by_node(context.store)
    bindings={'proposal.method.design':('method_sha256',),
        'proposal.experiment.design':('experiment_plan_sha256',),
        'proposal.experiment.minimum.design':('experiment_plan_sha256',),
        'proposal.design.revise':('revised_method_sha256','revised_experiment_sha256')}
    from .resource_selection import requirement_sources
    result=requirement_sources(view);seen={ref.sha256 for ref,_,_ in result}
    for node in context.plan['nodes']:
        if node['state']!='verified':continue
        for key in bindings.get(node['capability_id'],()):
            sha=outputs.get(node['node_id'],{}).get(key)
            if not sha or sha in seen:continue
            ref=view.reference('research_artifacts',sha)
            if ref is not None:
                result.append((ref,node,view.read_object(ref)));seen.add(sha)
    # A linked revision retires its producer but transfers exact artifacts to
    # the native review continuation. Use that existing proof, not node liveness
    # as a substitute for scientific source identity.
    from .proposal_capability_routing import ProposalDesignCoordinator, REVISION_CONTINUATION_PREFIX
    router=ProposalDesignCoordinator(context)
    for node in context.plan['nodes']:
        if node['state'] not in {'pending','ready','verified'} or not node['node_id'].startswith(REVISION_CONTINUATION_PREFIX):
            continue
        bound=router.bound_revision_artifacts(head=context.head,plan=context.plan,node=node)
        for key in ('method_sha256','experiment_plan_sha256'):
            sha=bound[key]
            if sha in seen:continue
            ref=view.reference('research_artifacts',sha)
            result.append((ref,node,view.read_object(ref)));seen.add(sha)
    return result


def source_dependencies(node):
    return [node['node_id']] if node['state']=='verified' else list(node['dependencies'])


def requirements(view):
    return [(ref,node['node_id'],requirement) for ref,node,design in active_designs(view)
        if design['schema_version'] in {'edara.method-design/v3','edara.experiment-plan/v2','edara.minimum-experiment-plan/v3','edara.resource-preparation-requirement/v1'}
        for requirement in design['preparation_requirements']]


def missing(view, requirement):
    """Describe concrete missing facts without inferring scientific definitions."""
    result = []
    def need(rid, action, *, identity=None, size=0, verified=True):
        d = resources.get(view, 'resources', rid)
        if d is None or d['available'] == 'unavailable':
            result.append(rid + ': declared available resource required')
            return
        if identity is not None and d['identity'] != identity:
            result.append(rid + ': declared identity differs from the scientific requirement')
        host = None
        if action == 'read' and d['locator'].startswith('https://'):
            from urllib.parse import urlsplit
            action, verified, host = 'download', False, urlsplit(d['locator']).hostname
        if not resources.permitted(view, rid, action, size_bytes=size, host=host, require_verified=verified):
            result.append(rid + ': current ' + action + ' grant' + (' and verification' if verified else '') + ' required')
    for item in requirement['inputs']:
        need(item['resource_id'], 'read', identity=item['sha256'], size=item['size_bytes'])
    env = requirement['environment']
    need(env['resource_id'], 'execute', identity=env['image'])
    for wheel in env['wheels']:
        need(wheel['resource_id'], 'read', identity=wheel['sha256'], size=wheel['size_bytes'])
    covered = {x['resource_id'] for x in requirement['inputs'] + env['wheels']} | {env['resource_id']}
    for rid in requirement['resources']:
        if rid not in covered:
            # No usage or verification semantics are invented for an extra resource.
            d = resources.get(view, 'resources', rid)
            if d is None or d['available'] != 'declared':
                result.append(rid + ': declaration required; author must bind any use to an input or environment')
    return sorted(set(result))


def requirement_fingerprint(requirement):
    # Naming and unrelated changes to the enclosing design are not a new need.
    return digest({k:v for k,v in requirement.items() if k not in {'requirement_id','description'}})


def resource_request_id(requirement):
    return 'resource-request-' + digest(dict(requirement_fingerprint=requirement_fingerprint(requirement)))


def desired_changes(view):
    desired = {};groups={}
    for ref,node_id,requirement in requirements(view):
        fingerprint=requirement_fingerprint(requirement)
        key=resource_request_id(requirement)
        group=groups.setdefault(key,dict(requirement=requirement,refs=[],nodes=[],fingerprint=fingerprint))
        if ref.as_dict() not in group['refs']:group['refs'].append(ref.as_dict())
        if node_id not in group['nodes']:group['nodes'].append(node_id)
    for key,group in groups.items():
        requirement=group['requirement'];absent=missing(view,requirement)
        old=resources.get(view,'resource_requests',key)
        if old is None and not absent:continue
        identity=dict(requirement_id=requirement['requirement_id'],source_refs=group['refs'],
            requirement_fingerprint=group['fingerprint'],affected_nodes=group['nodes'])
        if old is None:
            value=dict(request_id=key,**identity,description=requirement['description'],
                alternatives=['Policy may ask the scientific author for a compatible design using existing resources.',
                    'Provide or authorize the listed resources, decline, or defer this request.'],
                acceptance=absent,cost_microusd=None,status='open',answers=[])
        else:
            value=dict(old,**identity)
            if old['status'] not in {'declined','deferred','withdrawn'}:
                value['status']='fulfilled' if not absent else (
                    'validating' if old['status']=='fulfilled' else
                    'open' if old['status']=='superseded' else old['status'])
        desired[key]=resources.request(value)
    for key,_ in view.references('resource_requests'):
        old=resources.get(view,'resource_requests',key)
        if key not in groups and old['status'] not in {'superseded','withdrawn','declined','deferred'}:
            desired[key]=dict(old,status='superseded')
    return {key:value for key,value in desired.items() if value!=resources.get(view,'resource_requests',key)}


def reconcile(store):
    view = store.view()
    changes = desired_changes(view)
    if not changes:
        return False
    token = 'native-resource-reconciliation-' + digest(view.state_ref.as_dict())
    updates = tuple(resources.update(store, 'resource_requests', row, command_id=token)
                    for _, row in sorted(changes.items()))
    store.commit(view.state_ref, CommitBatch(updates, audit_refs=tuple(u.value for u in updates),
                                            reason='preparation_resource_requests'))
    return True


def validate_transition(view, batch, update, record):
    token = 'native-resource-reconciliation-' + digest(view.state_ref.as_dict())
    changes = desired_changes(view)
    if (record['command_id'] != token or update.collection != 'resource_requests'
            or changes.get(update.key) != record['payload']
            or {u.key for u in batch.updates} != set(changes)
            or any(u.collection != 'resource_requests' for u in batch.updates)):
        raise StateStoreError('Resource request does not match its current scientific requirement and resource facts.')


def waiting(view):
    active={ref.sha256 for ref,_,_ in requirements(view)}
    return [key for key,_ in view.references('resource_requests')
            if (row:=resources.get(view,'resource_requests',key))['status'] in {'open','answered','validating','deferred'}
            and any(ref['sha256'] in active for ref in row['source_refs'])]


def may_resume(view):
    """A resource answer cannot override a human pause or a release boundary."""
    from .preparation_authority import current
    authority=current(view);control=view.get('run_control','current')
    if (authority is None or not authority['auto_resume_resources'] or control is None
            or control['status']!='paused' or control['reason_code']!='resource_waiting'):
        return False
    import json
    try: keys=json.loads((control.get('diagnostic') or {})['message'])['request_ids']
    except (KeyError,ValueError,TypeError):return False
    return bool(keys) and all((row:=resources.get(view,'resource_requests',key)) is not None
                             and row['status']=='fulfilled' for key in keys)
