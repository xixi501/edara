"""Material-driven Stage 0 choices, using the existing Policy and plan transaction."""
from __future__ import annotations

import json

from .contracts import canonical_json_bytes
from .research_autonomy import default_research_plan_intent, validate_research_plan_intent
from .research_evidence_skills import (
    TOPIC_FRAME_CAPABILITY, QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY,
    IDENTITY_MERGE_CAPABILITY, SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY,
)
from .store_v2 import ObjectRef, StateRef, StateStoreError

REQUEST_SCHEMA = 'edara.discovery-request/v1'
CAPABILITIES = frozenset({QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY,
                         IDENTITY_MERGE_CAPABILITY, SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY})
MAX_QUERY_PLAN_REVISIONS_PER_SCREEN = 3


def validate_discovery_request(value):
    if (not isinstance(value, dict) or set(value) != {
            'schema_version', 'turn_ref', 'source_state_ref', 'research_intent'}
            or value['schema_version'] != REQUEST_SCHEMA):
        raise StateStoreError('Discovery request fields differ.')
    if ObjectRef.parse(value['turn_ref']).kind != 'turn_decision':
        raise StateStoreError('Discovery request lacks its Policy decision.')
    StateRef.parse(value['source_state_ref'])
    validate_research_plan_intent(value['research_intent'])
    return value


def current_intent(view):
    requests = [view.read_object(r) for collection in ('discovery_requests', 'atomization_requests', 'repair_requests', 'research_design_requests')
                for _, r in view.references(collection)]
    requests.extend(dict(source_state_ref=turn['source_state_ref'], research_intent=turn['policy_decision']['research_intent'])
        for _, ref in view.references('turn_decisions')
        if (turn := view.read_object(ref)).get('policy_decision') is not None
        and turn['policy_decision'].get('research_intent') is not None)
    return (default_research_plan_intent() if not requests else
            max(requests, key=lambda r:r['source_state_ref']['sequence'])['research_intent'])


def active_discovery(plan):
    """A verified shortlist or supplemental evidence check finishes discovery."""
    recovery = proposal_recovery_nodes(plan)
    if recovery:
        from .research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
        return not any(n['node_id'] in recovery and n['capability_id'] in {
                           SHORTLIST_VERIFY_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY}
                       and n['state'] == 'verified' for n in plan['nodes'])
    return not any(n['capability_id'] == SHORTLIST_VERIFY_CAPABILITY and n['state'] == 'verified'
                   for n in plan['nodes']) and not any(
        n['capability_id'].startswith('proposal.') and n['state'] not in {'invalidated','superseded'}
        for n in plan['nodes'])


def proposal_recovery_nodes(plan):
    """Current supplemental search branch, preserving the original atom focus."""
    active = [n for n in plan['nodes'] if n['state'] not in {'invalidated','superseded'}]
    def descendants(roots):
        while True:
            expanded = roots | {n['node_id'] for n in active if roots.intersection(n['dependencies'])}
            if expanded == roots:
                return roots
            roots = expanded

    human = descendants({n['node_id'] for n in active if n['node_id'].startswith(('node-human-supplement-', 'node-policy-supplement-'))})
    if any(n['capability_id'].startswith('proposal.') for n in active):
        if not human or any(n['node_id'] in human and n['capability_id'].startswith('proposal.') for n in active):
            return set()
    recovery = descendants({n['node_id'] for n in active if n['capability_id'] == QUERY_PLAN_CAPABILITY
        and (n['node_id'].startswith(('node-proposal-request-evidence-', 'node-evidence-supplement-'))
             or n['node_id'] in human)})
    queries = {n['node_id'] for n in active if n['node_id'] in recovery
               and n['capability_id'] == QUERY_PLAN_CAPABILITY}
    current = {query for query in queries if not (descendants({query}) - {query}) & queries}
    return descendants(current)


def query_plan_revision_available(history):
    """Bound repeated query rewrites without prescribing a workflow."""

    revisions = 0
    for execution in reversed(history):
        invocation = execution['skill_invocation']
        result = execution['skill_result']
        if result['status'] != 'completed':
            continue
        capability = invocation['capability_id']
        if capability == SCREEN_CAPABILITY:
            break
        if capability == QUERY_PLAN_CAPABILITY:
            revisions += 1
    return revisions < MAX_QUERY_PLAN_REVISIONS_PER_SCREEN


def _search_retry_exhausted(receipts):
    """Bound retries by query outcome, not unstable provider error wording.

    Provider reason codes are diagnostic evidence and may change between
    attempts (for example ``provider_error`` versus ``provider_quarantined``).
    They must not reset the retry circuit for the same query.  Candidate
    results, successful non-empty legs, and a genuinely empty receipt remain
    meaningful progress and therefore keep their existing routes.
    """
    if len(receipts) < 3:
        return False
    for receipt in receipts[-3:]:
        attempts = receipt['provider_attempts']
        if (receipt['candidates'] or not attempts
                or any(p['status'] not in {'unavailable', 'failed', 'zero_results'} for p in attempts)
                or not any(p['status'] in {'unavailable', 'failed'} for p in attempts)):
            return False
    return True


def _retry_circuit_enabled(context):
    """Do not reinterpret historical turns after a source change."""
    manifest = getattr(context.store, 'source_manifest', None)
    if manifest is None:
        return True
    from .runtime import package_sources
    return (manifest.get('package_sources', {}).get('agent/discovery_planning.py')
            in {package_sources()['agent/discovery_planning.py'],
                # First implementation of the retired-outage predicate.
                '0c9c81d14b497d563e2b48bee73297c2bb4978af787902c8b51de426cf453455',
                # Frozen continuation implementation with the same predicate.
                'f03132b299ff0d690a5f12e8e4f5ddc3f0197a20c223a941aa261c3dd8210c3f'})


def choices(context, *, after_shortlist=False):
    """Offer runnable capabilities from committed inputs, not a fixed successor table.

    A node in the offer is an input binding, not an already scheduled task.
    Only the Policy-selected node is added to the plan.
    """
    from .research_capability_routing import research_node, outputs_by_node, execution_history
    plan, reader = context.plan, context.store
    if not active_discovery(plan) and not after_shortlist:
        return []
    nodes = {n['node_id']: n for n in plan['nodes']}
    if any(n['state'] in {'ready', 'pending'} for n in nodes.values()):
        return []
    outputs = outputs_by_node(reader)
    active = {k: n for k, n in nodes.items() if n['state'] == 'verified'}
    recovery = proposal_recovery_nodes(plan)
    topics = [k for k, n in active.items() if n['capability_id'] == TOPIC_FRAME_CAPABILITY]
    if not topics:
        return []
    topic = topics[-1]
    offered = []
    existing_ids = set(nodes)
    proposed_ids = set()

    def add(capability, dependencies, explanation, *, index=None):
        node = research_node(capability, dependencies, {'discovery_revision': plan['revision'], 'index': index})
        node['node_id'] = node['node_id'].replace('node-', 'node-discovery-', 1)
        if index is not None:
            node['node_id'] += f'-q{index}'
        # A completed query plan remains in the active plan as history.  A
        # later Policy-selected revision must get a fresh node identity;
        # otherwise the reducer treats the selection as a no-op.
        base_id = node['node_id']
        suffix = 1
        while node['node_id'] in existing_ids or node['node_id'] in proposed_ids:
            node['node_id'] = f'{base_id}-r{suffix}'
            suffix += 1
        proposed_ids.add(node['node_id'])
        fields = {k: node[k] for k in ('node_id', 'capability_id', 'dependencies', 'state')}
        action = dict(action_type='propose_plan_delta', capability_id=capability,
                      plan_node_id=node['node_id'], description=explanation + '\n<node>\n'
                      + canonical_json_bytes(fields).decode().strip() + '\n</node>')
        offered.append(action)

    # Planning is legal after a genuine zero-result search.  A provider outage is
    # handled first by retrying the same query; it must not be presented as a
    # scientific reason to rewrite the query.
    feedback = []
    provider_retry_pending = False
    zero_result_feedback = False
    current_routes_only = _retry_circuit_enabled(context)
    for k, n in nodes.items():
        if k not in outputs or (current_routes_only and n['state'] in {'superseded', 'invalidated'}):
            continue
        if n['capability_id'] == SEARCH_CAPABILITY:
            receipt = context.workspace.read_json(outputs[k]['search_receipt_sha256'])
            attempts = receipt['provider_attempts']
            statuses = {str(item['status']) for item in attempts}
            provider_retry_pending = provider_retry_pending or bool(statuses & {'unavailable', 'failed'})
            # A provider returning successfully with zero records is a real
            # query result, even when the adapter records the provider-level
            # status as ``ok``.  Keep it distinct from an unavailable or
            # rate-limited provider: only the former is evidence for query
            # revision.  In a mixed receipt this makes revision available as
            # an optional Policy route while retry/fallback remains available.
            zero_result_feedback = zero_result_feedback or any(
                str(item['status']) == 'zero_results'
                or (str(item['status']) in {'ok', 'completed'}
                    and int(item.get('result_count', item.get('returned_count', 0))) == 0)
                or str(item.get('reason_code', '')).lower() in {
                    'zero_results', 'no_results', 'provider_zero_results'
                }
                for item in attempts
            )
            # Older provider receipts may omit the per-provider count.  If a
            # provider completed successfully and the whole receipt has no
            # candidates, that successful leg is still a confirmed empty
            # result; a concurrent failed/rate-limited leg remains retryable.
            if not receipt.get('candidates') and any(
                    str(item['status']) in {'ok', 'completed', 'zero_results'}
                    for item in attempts):
                zero_result_feedback = True
            feedback.append({'node_id': k, 'query': receipt['query_text'],
                             'providers': receipt['provider_attempts'],
                             'titles': [c['title'] for c in receipt['candidates']]})
        elif n['capability_id'] == SCREEN_CAPABILITY:
            feedback.append({'node_id': k, 'review': context.workspace.read_json(outputs[k]['review_sha256'])})
    from .policy_evidence_need import query_available, developing_pending
    if (
        query_available(reader.view)
        and (developing_pending(reader.view) or query_plan_revision_available(execution_history(reader)))
        and (not provider_retry_pending or zero_result_feedback)
    ):
        lineage = sorted(k for k in recovery if nodes[k]['capability_id'] == QUERY_PLAN_CAPABILITY)
        add(QUERY_PLAN_CAPABILITY, [topic, *lineage], 'Plan or revise executable queries for your current information need. '
            'Only completed zero-result searches are evidence for query revision; '
            'an unavailable provider has not evaluated the query. '
            'Explain what should change in research_intent. Committed retrieval feedback: '
            + json.dumps(feedback, ensure_ascii=True, separators=(',', ':')))

    history = execution_history(reader)
    current_query_nodes = [
        item['skill_invocation']['plan_node_id']
        for item in history
        if item['skill_invocation']['capability_id'] == QUERY_PLAN_CAPABILITY
        and item['skill_invocation']['plan_node_id'] in active
    ]
    current_query_node = current_query_nodes[-1] if current_query_nodes else None
    for key, node in active.items():
        if node['capability_id'] != QUERY_PLAN_CAPABILITY or key != current_query_node:
            continue
        query_plan = context.workspace.read_json(outputs[key]['query_plan_sha256'])
        for index, query in enumerate(query_plan['queries']):
            previous = [item['skill_invocation']['plan_node_id'] for item in history
                        if item['skill_invocation']['capability_id'] == SEARCH_CAPABILITY
                        and (k := item['skill_invocation']['plan_node_id']) in outputs
                        and k in nodes and key in nodes[k]['dependencies'] and k.endswith(f'-q{index}')]
            if previous:
                receipts = [context.workspace.read_json(outputs[k]['search_receipt_sha256']) for k in previous]
                statuses = {str(p['status']) for r in receipts for p in r['provider_attempts']}
                if 'completed' in statuses or ('zero_results' in statuses and not ({'unavailable', 'failed'} & statuses)):
                    continue
                # Three consecutive equivalent outages exhaust this unchanged
                # query route. Request hashes can differ without any recovery;
                # other queries and committed material routes remain available.
                if _retry_circuit_enabled(context) and _search_retry_exhausted(receipts):
                    continue
            explanation = ('Retry the same query after the provider backoff, then use the other enabled '
                           'providers if the current provider remains unavailable: '
                           if previous else 'Execute this query: ')
            add(SEARCH_CAPABILITY, [key], explanation
                + json.dumps(query, ensure_ascii=True, separators=(',', ':')), index=index)

    sources = [k for k, n in active.items() if n['capability_id'] in {SEARCH_CAPABILITY, IDENTITY_MERGE_CAPABILITY}
               and (not recovery or k in recovery)
               and outputs[k].get('candidate_count', 0) > 0]

    for key in sources:
        source = context.workspace.read_json(outputs[key][
            'search_receipt_sha256' if nodes[key]['capability_id'] == SEARCH_CAPABILITY else 'candidate_set_sha256'])
        summary = {'candidates': [{field: candidate[field] for field in ('candidate_id', 'title')}
                                  for candidate in source['candidates']]}
        if nodes[key]['capability_id'] == SEARCH_CAPABILITY:
            summary['query'] = source['query_text']
        add(IDENTITY_MERGE_CAPABILITY, [key], 'Candidate source for normalization or merging: '
            + json.dumps(summary, ensure_ascii=True, separators=(',', ':')))
    for key in sources:
        if nodes[key]['capability_id'] != IDENTITY_MERGE_CAPABILITY:
            continue
        if not any(n['capability_id'] == SCREEN_CAPABILITY and key in n['dependencies'] for n in nodes.values()):
            candidates = context.workspace.read_json(outputs[key]['candidate_set_sha256'])
            add(SCREEN_CAPABILITY, [key], 'Request independent relevance review of these candidates: '
                + json.dumps([c['title'] for c in candidates['candidates']], ensure_ascii=True))
    for key, node in active.items():
        if ((not recovery or key in recovery) and node['capability_id'] == SCREEN_CAPABILITY
                and any(i['verdict'] in {'accepted','support_only'} for i in context.workspace.read_json(outputs[key]['review_sha256'])['items'])
                and not any(n['capability_id'] == SHORTLIST_VERIFY_CAPABILITY and key in n['dependencies']
                            and n['state'] == 'verified' for n in nodes.values())):
            review = context.workspace.read_json(outputs[key]['review_sha256'])
            candidates = context.workspace.read_json(review['candidate_set_sha256'])['candidates']
            verdicts = {item['candidate_id']: item['verdict'] for item in review['items']}
            readable = [dict(candidate_id=candidate['candidate_id'], title=candidate['title'],
                             verdict=verdicts[candidate['candidate_id']]) for candidate in candidates
                        if verdicts[candidate['candidate_id']] in {'accepted', 'support_only'}]
            add(SHORTLIST_VERIFY_CAPABILITY, [key], 'Verify the reviewed shortlist and hand it to full-text acquisition. Sources: '
                + json.dumps(readable, ensure_ascii=True, separators=(',', ':')))
    return [a for a in offered if a['capability_id'] in context.task_root['allowed_capabilities']]


def selected_node(action):
    return json.loads(action['description'].split('<node>\n', 1)[1].split('\n</node>', 1)[0])


def _retire_plan_nodes(
    nodes,
    *,
    retire,
    selected_capability,
    retirable_capabilities,
    preserve_completed=frozenset(),
):
    return [
        item if item['state'] == 'invalidated'
        else {**item, 'state': 'superseded'} if (
            item['node_id'] in retire
            or item['state'] == 'failed'
            and item['node_id'] not in preserve_completed
            and item['capability_id'] in (
                retirable_capabilities | {selected_capability}
            )
        )
        else item
        for item in nodes
    ]


def plan_nodes(view, turn):
    from .plan_state import read_plan
    plan = read_plan(view)
    from .atomization_planning import CAPABILITIES as ATOM_CAPABILITIES
    from .evidence_planning import CAPABILITIES as EVIDENCE_CAPABILITIES
    action = turn['selected_action']
    if turn['policy_decision']['schema_version'] == 'edara.agent-policy-decision/v3':
        from .parameterized_planning import bind_selection
        fixed = view.read_object(ObjectRef.parse(turn['policy_view_ref']))
        node, _ = bind_selection(fixed, action, turn['policy_decision']['material_ids'])
    else:
        node = selected_node(action)
    # v3 decisions are bound to the current parameterized catalogue.  Older
    # decisions may be resumed against a later derived view (for example
    # after a feedback node was consumed); preserve their historical action
    # semantics and validate the committed node below instead of requiring it
    # to remain in today's menu.
    # bind_selection has already validated the selected capability and fixed
    # material identities.  Do not require the derived live menu to retain a
    # historical v3 action after the run has advanced and resumed.
    if turn['policy_decision']['add_nodes'] != [node]:
        raise StateStoreError('Discovery selection must schedule only its selected capability and exact inputs.')
    retire = set()
    from .direction_feedback import planning_materials
    directions = planning_materials(view, turn)
    if directions:
        from .task_control import research_request_for_node
        retire = {n['node_id'] for n in plan['nodes'] if n['state'] == 'ready'
                  and n['capability_id'] == 'agent.plan.extend'
                  and (req := research_request_for_node(view, n['node_id'])) is not None
                  and req['request_id'] in directions}
        if len(directions) != 1 or len(retire) != 1:
            raise StateStoreError('Successor selection lost its unique direction request.')
    if (node['node_id'].startswith('node-evidence-supplement-')
            and node['capability_id'] == 'literature.atom.focus'):
        retire = {n['node_id'] for n in plan['nodes']
                  if n['state'] == 'verified' and n['capability_id'] == 'literature.atom.focus'}
        changed = True
        while changed:
            changed = False
            for current in plan['nodes']:
                if current['node_id'] not in retire and set(current['dependencies']) & retire:
                    retire.add(current['node_id'])
                    changed = True
    # A completed discussion can correctly remain scientifically unapproved.
    # Its later exchanges still depend on that formal record; selecting another
    # round must not retire it as though it were an abandoned delivery failure.
    preserve_completed = set()
    from .scientific_dialogue import CAPABILITIES as DIALOGUE_CAPABILITIES
    if node['capability_id'] in DIALOGUE_CAPABILITIES:
        from .execution_state import read_skill_executions
        preserve_completed = {row['skill_invocation']['plan_node_id']
            for row in read_skill_executions(view)
            if row['skill_invocation']['capability_id'] == node['capability_id']
            and row['skill_result']['status'] == 'completed'
            and row['skill_result']['outputs'].get('passed') is False}
    preserved = _retire_plan_nodes(
        plan['nodes'],
        retire=retire,
        selected_capability=node['capability_id'],
        retirable_capabilities=CAPABILITIES | ATOM_CAPABILITIES | EVIDENCE_CAPABILITIES,
        preserve_completed=preserve_completed,
    )
    return [*preserved, {**node, 'state': 'ready', 'compatibility_stage_hint': None, 'legacy_step_id': None}]


def prepare_discovery_batch(store, turn, *, created_at):
    from .plan_state import read_plan, prepare_plan_updates
    from .store_v2 import CommitBatch, StateUpdate
    view = store.view()
    nodes = plan_nodes(view, turn)
    updates = list(prepare_plan_updates(store, expected_head=view.state_ref, plan_id=read_plan(view)['plan_id'],
                                      nodes=nodes, created_at=created_at))
    for collection, key, request in selected_requests(view, turn):
        ref = store.put_object('research_artifact', request)
        updates.extend((StateUpdate(collection, key, ref), StateUpdate('research_artifacts', ref.sha256, ref)))
    updates.append(StateUpdate('turn_outcomes', turn['turn_id'], updates[0].value))
    batch = CommitBatch(tuple(updates), reason='discovery_capability_selected')
    from .evidence_state import prepare_evidence_updates

    updates.extend(prepare_evidence_updates(store, batch))
    return CommitBatch(tuple(updates), reason=batch.reason)


def selected_requests(view, turn):
    requests = [selected_request(view, turn)]
    if requests[0][0]=='resource_selections':
        from .preparation import artifact_sha256
        request=requests[0][2]['request']
        requests.append(('resource_requests_native',artifact_sha256(request),request))
    if requests[0][0]=='scientific_selections':
        from .preparation import artifact_sha256
        data=requests[0][2]['input']
        requests.append(('scientific_inputs',artifact_sha256(data),data))
    if requests[0][0]=='preparation_selections':
        from .store_v2 import digest
        spec=requests[0][2]['spec']
        from .preparation import artifact_sha256
        requests.append(('preparation_specs',artifact_sha256(spec),spec))
    node_id = turn['policy_decision']['add_nodes'][0]['node_id']
    if node_id.startswith('node-human-supplement-'):
        from .parameterized_planning import turn_materials
        from .research_revision import SELECTION_SCHEMA, validate_selection
        body = requests[0][2]
        requests.append(('revision_selections', node_id, validate_selection({**body,
            'schema_version': SELECTION_SCHEMA, 'purpose': 'supplement',
            'request_id': turn_materials(view, turn)[0].removeprefix('supplement:')})))
    from .direction_feedback import planning_materials
    directions = planning_materials(view, turn)
    if directions:
        from .task_control import read_research_request
        requests.append(('research_request_bindings', node_id, read_research_request(view, directions[0])))
    return requests


def selected_request(view, turn):
    body = dict(turn_ref=view.reference('turn_decisions', turn['turn_id']).as_dict(),
                source_state_ref=turn['source_state_ref'], research_intent=turn['policy_decision']['research_intent'])
    action = turn['selected_action']
    node_id = turn['policy_decision']['add_nodes'][0]['node_id']
    if node_id.startswith('node-resource-'):
        from .resource_selection import COLLECTION,selection
        return COLLECTION,node_id,selection(view,turn)
    if node_id.startswith('node-science-'):
        from .scientific_feasibility import COLLECTION,selection
        return COLLECTION,node_id,selection(view,turn)
    if node_id.startswith('node-preparation-'):
        from .preparation_selection import COLLECTION,selection
        return COLLECTION,node_id,selection(view,turn)
    if node_id.startswith('node-continuation-'):
        from .work_successor import COLLECTION, selection
        return COLLECTION, node_id, selection(view, turn)
    if node_id.startswith('node-revision-'):
        from .parameterized_planning import turn_materials
        from .research_revision import SELECTION_SCHEMA, validate_selection
        from .research_revision import parse_revision_material
        request_id, _ = parse_revision_material(turn_materials(view, turn)[0])
        return 'revision_selections', node_id, validate_selection(dict(
            schema_version=SELECTION_SCHEMA, request_id=request_id, purpose='revise', **body))
    from .research_design import CAPABILITY as DESIGN_BIND, REQUEST_SCHEMA as DESIGN_REQUEST, validate_request as validate_design_request
    if action['capability_id'] == DESIGN_BIND:
        from .parameterized_planning import turn_materials
        return 'research_design_requests', node_id, validate_design_request(dict(
            schema_version=DESIGN_REQUEST, material_ids=turn_materials(view, turn), **body))
    if node_id.startswith('node-repair-'):
        from .parameterized_planning import turn_materials
        from .output_feedback import REQUEST_SCHEMA as SCHEMA, validate_request
        feedback_id = turn_materials(view, turn)[0].removeprefix('repair:')
        return 'repair_requests', node_id, validate_request(dict(schema_version=SCHEMA, feedback_id=feedback_id, **body))
    if node_id.startswith(('node-atomization-', 'node-evidence-supplement-')) and action['capability_id'] in {
            'literature.fulltext.acquire', 'literature.passage.rank', 'literature.atom.plan', 'literature.atom.focus'}:
        from .atomization_planning import REQUEST_SCHEMA as SCHEMA, validate_atomization_request, selected_materials
        from .parameterized_planning import turn_materials
        materials = turn_materials(view, turn) if turn['policy_decision']['schema_version'].endswith('/v3') else selected_materials(action)
        if node_id.startswith('node-evidence-supplement-'):
            materials = sorted(value.removeprefix('atom:') for value in materials if value.startswith('atom:'))
        from .atomization_planning import REQUEST_V2_SCHEMA
        from .parameterized_planning import selected_sources
        extra = dict(source_materials=selected_sources(view, turn['policy_decision']['add_nodes'][0]))
        return ('atomization_requests', node_id, validate_atomization_request(
            dict(schema_version=REQUEST_V2_SCHEMA, material_ids=materials, **extra, **body)))
    return 'discovery_requests', 'current', validate_discovery_request(dict(schema_version=REQUEST_SCHEMA, **body))
