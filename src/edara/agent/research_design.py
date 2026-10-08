"""Policy-selected design material binding from the current native research state."""
from __future__ import annotations

from .contracts import canonical_json_bytes
from .store_v2 import ObjectRef, StateRef, StateStoreError, digest

CAPABILITY = 'proposal.research.bind'
REQUEST_SCHEMA = 'edara.research-design-request/v1'


def create_research_request(**kwargs):
    """Proposal-stage safe point for the shared active-information contract."""
    from .task_control import research_request_batch, research_request_entrypoint
    store = kwargs.pop('store', None)
    plan_node_id = kwargs.pop('plan_node_id', None)
    request = research_request_entrypoint('proposal', **kwargs)
    if store is not None:
        store.commit(store.head(), research_request_batch(store, request, plan_node_id=plan_node_id))
    return request


def validate_request(value):
    from .discovery_planning import validate_discovery_request, REQUEST_SCHEMA as BASE_SCHEMA
    fields = {'schema_version', 'turn_ref', 'source_state_ref', 'research_intent', 'material_ids'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != REQUEST_SCHEMA:
        raise StateStoreError('Research design request fields differ.')
    validate_discovery_request({k: BASE_SCHEMA if k == 'schema_version' else v
                                for k, v in value.items() if k != 'material_ids'})
    ids = value['material_ids']
    if (not isinstance(ids, list) or not ids or any(not isinstance(v, str) or not v for v in ids)
            or len(ids) != len(set(ids))):
        raise StateStoreError('Research design requires distinct selected material identities.')
    return value


def material_options(view):
    """Only committed producers supply materials; retrieval is not scientific acceptance.

    Legacy runs retain their historical mixed-material menu.  A projected
    research run may bind design only to the independently reviewed evidence
    chain: accepted technical atoms and accepted Evidence.
    """
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .evidence_state import read_evidence
    nodes = {n['node_id']: n for n in (read_plan(view) or {'nodes': []})['nodes']}
    executions = [e for e in read_skill_executions(view)
                  if nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified'
                  and e['skill_result']['status'] == 'completed']
    options = {}

    def add(ref, path, content, *, dependencies, kind, status, title, quote, locator, review=None):
        key = 'material-' + digest({'source': ref.as_dict(), 'path': path,
                                    'review': review.as_dict() if review else None})
        options[key] = dict(dependencies=sorted(set(dependencies)), material=dict(
            material_id=key, kind=kind, artifact_sha256=ref.sha256,
            review_sha256=review.sha256 if review else None, scientific_status=status,
            title=title, summary=quote, source_quote=quote, source_locator=locator,
            content={'source_ref': ref.as_dict(), 'source_path': path, 'value': content}))

    for execution in executions:
        call, outputs = execution['skill_invocation'], execution['skill_result']['outputs']
        capability = call['capability_id']
        if capability == 'literature.search':
            ref = view.reference('research_artifacts', outputs['search_receipt_sha256'])
            receipt = view.read_object(ref)
            for index, candidate in enumerate(receipt['candidates']):
                if candidate['doi']:
                    locator = 'https://doi.org/' + candidate['doi']
                elif candidate['arxiv_id']:
                    locator = 'https://arxiv.org/abs/' + candidate['arxiv_id']
                else:
                    locator = 'https://openalex.org/' + candidate['openalex_id']
                add(ref, f'/candidates/{index}', candidate, dependencies=[call['plan_node_id']],
                    kind='source_statement', status='unreviewed', title=candidate['title'],
                    quote=candidate['abstract'], locator=locator)
            if receipt.get('status') == 'inconclusive_provider':
                providers = sorted({str(attempt.get('provider')) for attempt in receipt.get('attempts', [])})
                add(ref, '/availability', receipt,
                    dependencies=[call['plan_node_id']], kind='unresolved_question',
                    status='uncertain', title='Literature coverage is inconclusive',
                    quote=('All configured literature providers were unavailable during this run. '
                           'The result does not establish that no relevant literature exists. '
                           'Unavailable providers: ' + ', '.join(providers) + '.'),
                    locator='provider://availability/' + ref.sha256)
        elif capability == 'literature.atom.review':
            review_ref = view.reference('research_artifacts', outputs['atom_review_sha256'])
            review = view.read_object(review_ref)
            ref = view.reference('research_artifacts', review['atom_set_sha256'])
            verdicts = {item['atom_id']: item['verdict'] for item in review['items']}
            for index, atom in enumerate(view.read_object(ref)['atoms']):
                technical = atom['technical_atom']
                verdict = verdicts[atom['atom_id']]
                add(ref, f'/atoms/{index}', atom, dependencies=[call['plan_node_id']],
                    kind='technical_atom', status=verdict if verdict in {'accepted', 'rejected'} else 'uncertain',
                    title=technical.get('technical_keyword') or atom['atom_id'],
                    quote=technical['source_clause'], locator=atom['candidate_id'], review=review_ref)
    for evidence in read_evidence(view):
        ref = ObjectRef.parse(evidence['bindings']['statement'])
        statement = view.read_object(ref)
        review_ref = ObjectRef.parse(evidence['artifact'])
        add(ref, '', {'statement': statement, 'evidence': evidence},
            dependencies=evidence['dependency_node_ids'], kind='evidence', status='accepted',
            title=evidence['evidence_id'], quote=statement['exact_quote'],
            locator=statement['candidate_id'] + ':' + statement['chunk_id'], review=review_ref)
    if view.get('run_control', 'current') is not None:
        options = {
            key: option
            for key, option in options.items()
            if (
                option['material']['kind'] == 'evidence'
                or (
                    option['material']['kind'] == 'technical_atom'
                    and option['material']['scientific_status'] == 'accepted'
                )
                or option['material']['kind'] == 'unresolved_question'
            )
        }
    return options


def _projected_evidence_chain_ready(context):
    """Require current independently reviewed evidence, allowing explicit gaps."""

    if context.store.view.get('run_control', 'current') is None:
        return True
    from .run_control import derive_completion

    try:
        completion = derive_completion(context.store.view)
    except StateStoreError:
        return False
    return completion['verdict']['status'] in {'accepted', 'accepted_with_open_questions'}


def choices(context):
    """Offer design alongside reading/search; no design is created until Policy chooses."""
    from .research_capability_routing import research_node
    from .run_control import control_config
    view, plan = context.store.view, context.plan
    if (CAPABILITY not in context.task_root['allowed_capabilities']
            or control_config(view)['target'] not in {'proposal-prefix', 'exploratory-experiment'}
            or any(n['state'] in {'ready', 'pending'} for n in plan['nodes'])
            or any(n['capability_id'].startswith('proposal.') and n['state'] not in {'superseded', 'invalidated'}
                   for n in plan['nodes'])):
        return []
    projected = view.get('run_control', 'current') is not None
    options = material_options(view)
    has_provider_inconclusive = any(
        option['material']['kind'] == 'unresolved_question'
        for option in options.values()
    )
    if projected and not _projected_evidence_chain_ready(context) and not has_provider_inconclusive:
        return []
    scopes = [n['node_id'] for n in plan['nodes'] if n['state'] == 'verified'
              and n['capability_id'] == 'research.topic.frame']
    if len(scopes) != 1:
        return []
    offered = []
    for key, option in sorted(options.items()):
        node = research_node(CAPABILITY, sorted(set([scopes[0], *option['dependencies']])), key)
        node['node_id'] = node['node_id'].replace('node-', 'node-discovery-', 1)
        material = option['material']
        description = (
            'Use the current independently reviewed evidence chain to draft a research design. '
            'In research_intent, state the evidence basis, remaining uncertainties, and bounded research question. '
            'Open evidence gaps remain limitations for the joint design review. '
            if projected else
            'Use selected current materials to draft a research design. '
            'Full W11 coverage is not required; preserve source status and limitations. '
        )
        description += (
            material['title'] + '; status=' + material['scientific_status'] + '; '
            + material['summary'][:800]
        )
        fields = {k: node[k] for k in ('node_id', 'capability_id', 'dependencies', 'state')}
        offered.append(dict(action_type='propose_plan_delta', capability_id=CAPABILITY,
            plan_node_id=node['node_id'], description=description + '\n<node>\n'
            + canonical_json_bytes(fields).decode().strip() + '\n</node>\n<materials>\n'
            + canonical_json_bytes([key]).decode().strip() + '\n</materials>'))
    return offered


def binding_inputs(view, node):
    request = view.reference('research_design_requests', node['node_id'])
    if request is None:
        raise StateStoreError('Research design binding lacks its Policy selection.')
    from .execution_state import read_skill_executions
    scopes = [e['skill_result']['outputs']['scope_sha256'] for e in read_skill_executions(view)
              if e['skill_invocation']['capability_id'] == 'research.topic.frame'
              and e['skill_invocation']['plan_node_id'] in node['dependencies']]
    if len(scopes) != 1:
        raise StateStoreError('Research design does not bind exactly one scope.')
    return dict(request_sha256=request.sha256, scope_sha256=scopes[0])


def derive_binding(view, call):
    from .exploration_basis import build_exploration_basis, build_exploration_view
    from .task_state import read_task_root
    from .research_contracts import validate_research_scope
    request_ref = view.reference('research_design_requests', call['plan_node_id'])
    if request_ref is None or request_ref.sha256 != call['inputs']['request_sha256']:
        raise StateStoreError('Research design request differs from its selected node.')
    request = validate_request(view.read_object(request_ref))
    available = material_options(view)
    if any(key not in available for key in request['material_ids']):
        raise StateStoreError('Selected design material is no longer current.')
    scope_ref = view.reference('research_artifacts', call['inputs']['scope_sha256'])
    scope = validate_research_scope(view.read_object(scope_ref))
    root = read_task_root(view)
    topic = view.read_object(ObjectRef.parse(root['initial_input_capsules'][0]))
    if scope['topic'] != topic['topic']:
        raise StateStoreError('Research design scope differs from the captured topic.')
    from .resume_state import current
    source_identity = (view.reference('resume_implementation', 'current').sha256
                       if current(view) is not None else root['kernel_capsule']['sha256'])
    basis = build_exploration_basis(source_run_id=view.state_ref.run_id,
        source_state_ref=request['source_state_ref'], source_code_identity=source_identity,
        topic_sha256=topic['source_sha256'], created_at=call['created_at'],
        materials=[available[key]['material'] for key in sorted(request['material_ids'])])
    bound = build_exploration_view(basis=basis, source_state_ref=call['source_state_ref'])
    return basis, bound, scope
