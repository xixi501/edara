"""Stage 1 material choices within the existing Policy/plan transaction."""
from __future__ import annotations

import json

from .contracts import canonical_json_bytes
from .research_evidence_skills import (
    SHORTLIST_VERIFY_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY,
    PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY, ATOM_EXTRACT_CAPABILITY,
    ATOM_REVIEW_CAPABILITY, ATOM_FOCUS_CAPABILITY,
)
from .store_v2 import StateStoreError, digest

REQUEST_SCHEMA = 'edara.atomization-request/v1'
REQUEST_V2_SCHEMA = 'edara.atomization-request/v2'
CAPABILITIES = frozenset({FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY,
    PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY, ATOM_EXTRACT_CAPABILITY,
    ATOM_REVIEW_CAPABILITY, ATOM_FOCUS_CAPABILITY})
REQUEST_CAPABILITIES = frozenset({FULLTEXT_ACQUIRE_CAPABILITY, PASSAGE_RANK_CAPABILITY,
                                ATOM_PLAN_CAPABILITY, ATOM_FOCUS_CAPABILITY})


def active_atomization(plan, *, source=None):
    manifest = getattr(source, 'source_manifest', None)
    if manifest is not None:
        from .runtime import package_sources
        current = manifest.get('package_sources', {}).get('agent/atomization_planning.py') == package_sources()['agent/atomization_planning.py']
    else:
        current = True
    # Retired downstream work belongs to a previous direction. Keep the old
    # predicate for saved source-bound decisions, without rewriting their plan.
    if current:
        plan = dict(plan, nodes=[n for n in plan['nodes']
                               if n['state'] not in {'invalidated', 'superseded'}])
    return (any(n['capability_id'] == SHORTLIST_VERIFY_CAPABILITY and n['state'] == 'verified'
                for n in plan['nodes']) and not any(
        (n['capability_id'] == ATOM_FOCUS_CAPABILITY and n['state'] == 'verified')
        or n['capability_id'].startswith(('evidence.', 'proposal.')) for n in plan['nodes']))


def validate_atomization_request(value):
    from .discovery_planning import validate_discovery_request, REQUEST_SCHEMA as DISCOVERY_SCHEMA
    version2 = isinstance(value, dict) and value.get('schema_version') == REQUEST_V2_SCHEMA
    if not isinstance(value, dict) or set(value) != ({
            'schema_version', 'turn_ref', 'source_state_ref', 'research_intent', 'material_ids'} | ({'source_materials'} if version2 else set())):
        raise StateStoreError('Atomization request fields differ.')
    if value['schema_version'] not in {REQUEST_SCHEMA, REQUEST_V2_SCHEMA}:
        raise StateStoreError('Atomization request schema differs.')
    validate_discovery_request({k: DISCOVERY_SCHEMA if k == 'schema_version' else v
                               for k, v in value.items() if k not in {'material_ids','source_materials'}})
    ids = value['material_ids']
    if not isinstance(ids, list) or any(not isinstance(s, str) or not s for s in ids) or len(ids) != len(set(ids)):
        raise StateStoreError('Selected material identities are invalid.')
    if version2:
        from .research_evidence_contracts import _sha
        if not isinstance(value['source_materials'], dict) or set(value['source_materials']) != {'reading','parsed','selections','reviews','atoms'}:
            raise StateStoreError('Selected source material groups differ.')
        for refs in value['source_materials'].values():
            if not isinstance(refs, list) or len(refs) != len(set(refs)):
                raise StateStoreError('Selected source references are invalid.')
            for ref in refs:
                _sha(ref, 'Selected source reference')
    return value


def selected_materials(action):
    return json.loads(action['description'].split('<materials>\n', 1)[1].split('\n</materials>', 1)[0])


def section_id(chunk_index_sha256, section):
    return 'section-' + digest(dict(chunk_index_sha256=chunk_index_sha256, section=section))


def _completed_passage_bindings(context):
    """Return successful fixed inputs that cannot yield a new passage selection."""
    from .research_capability_routing import execution_history

    view = context.store.view
    nodes = {node['node_id']: node for node in context.plan['nodes']}
    bindings = []
    for execution in execution_history(context.store):
        invocation = execution['skill_invocation']
        if (invocation['capability_id'] != PASSAGE_RANK_CAPABILITY
                or execution['skill_result']['status'] != 'completed'):
            continue
        node = nodes.get(invocation['plan_node_id'])
        request = view.get('atomization_requests', invocation['plan_node_id'])
        if node is None or request is None:
            continue
        bindings.append({
            'dependencies': sorted(node['dependencies']),
            'material_ids': sorted(request['material_ids']),
            'research_intent': request['research_intent'],
        })
    return bindings


def repeats_completed_passage_request(view, policy_view, decision):
    """Whether a valid Policy response would repeat an identical completed read."""
    if (decision.get('decision_type') != 'plan_delta'
            or decision.get('research_intent') is None):
        return False
    selected = next((action for action in policy_view['legal_actions']
                     if action['action_id'] == decision['selected_action_id']), None)
    if selected is None or selected['capability_id'] != PASSAGE_RANK_CAPABILITY:
        return False
    from .parameterized_planning import bind_selection
    from .native_routing import native_routing_context

    node, materials = bind_selection(
        policy_view, selected, decision.get('material_ids', [])
    )
    expected = {
        'dependencies': sorted(node['dependencies']),
        'material_ids': sorted(materials),
        'research_intent': decision['research_intent'],
    }
    return expected in _completed_passage_bindings(native_routing_context(view))


def _source_retry_allowed(candidate, prior):
    """Return whether a prior fulltext attempt has a meaningful retry path."""
    if prior is None:
        return True
    locations = candidate.get('access_locations') or []
    if prior['status'] == 'identity_unresolved' and not locations:
        return False
    if prior['status'] != 'unavailable':
        return True
    reasons = set(prior.get('failure_reasons', ()))
    if not reasons or not reasons <= {'route_host_not_allowed', 'route_locator_unsafe', 'route_not_allowed'}:
        return True
    attempted = set(prior.get('route_keys', ()))
    current = {
        (str(route.get('provider')), str(route.get('location_type')), str(route.get('locator')))
        for route in locations if isinstance(route, dict)
    }
    return bool(current - attempted)


def _parse_failure_fingerprints(context, dependency_id):
    """Return prior parse failure identities for one frozen full-text input.

    A failed parser attempt is evidence, not a disposable planning hint.  The
    same PDF/error/runtime identity may be offered once for an explicit Policy
    retry, but a second identical failure cannot create another node.  A new
    parser fingerprint or changed input produces a new identity and remains a
    valid route.
    """
    from .research_capability_routing import execution_history
    from .research_capability_routing import outputs_by_node
    target = outputs_by_node(context.store).get(dependency_id, {}).get('fulltext_index_sha256')
    fingerprints = []
    for item in execution_history(context.store):
        invocation = item['skill_invocation']
        if invocation['capability_id'] != PDF_PARSE_CAPABILITY:
            continue
        if target is not None and invocation.get('inputs', {}).get('fulltext_index_sha256') != target:
            continue
        result = item.get('skill_result', {})
        outputs = result.get('outputs', {}) if isinstance(result, dict) else {}
        config_sha = outputs.get('parser_config_sha256')
        if not isinstance(config_sha, str):
            continue
        index_sha = outputs.get('parsed_index_sha256')
        if not isinstance(index_sha, str):
            continue
        try:
            index = context.workspace.read_json(index_sha)
            papers = [context.workspace.read_json(ref) for ref in index['items']]
        except (KeyError, TypeError, ValueError, OSError):
            continue
        for paper in papers:
            if paper.get('status') in {'failed', 'unavailable'}:
                fingerprints.append((paper.get('pdf_sha256'), paper.get('parser_version'),
                                     paper.get('error_code'), target, config_sha,
                                     invocation.get('source_state_ref', {}).get('sha256')))
    return tuple(fingerprints)


def _retry_parse_allowed(context, dependency_id):
    """Permit a retry only while it can add new evidence about the failure."""
    prior = _parse_failure_fingerprints(context, dependency_id)
    if not prior:
        return True
    from .research_capability_routing import outputs_by_node
    fulltext = outputs_by_node(context.store).get(dependency_id, {})
    index_sha = fulltext.get('fulltext_index_sha256')
    if not isinstance(index_sha, str):
        return False
    try:
        index = context.workspace.read_json(index_sha)
        receipts = [context.workspace.read_json(ref) for ref in index['items']]
    except (KeyError, TypeError, ValueError, OSError):
        return False
    from edara.pdf_process import parser_config_fingerprint, parser_fingerprint
    current_parser = 'runtime-' + parser_fingerprint()[:32]
    current_config = parser_config_fingerprint()
    # A matching PDF, fulltext input, parser fingerprint, config and source
    # StateRef is terminal. Any audited identity change is a new route.
    for receipt in receipts:
        if receipt.get('status') != 'acquired':
            continue
        pdf_sha = receipt.get('pdf_sha256')
        if not any(key[0] == pdf_sha and key[1] == current_parser
                   and key[3] == index_sha and key[4] == current_config
                   for key in prior):
            return True
    return False


def choices(context, *, supplement=False):
    from .research_capability_routing import research_node, outputs_by_node
    from .discovery_planning import choices as discovery_choices
    plan = context.plan
    if (not active_atomization(plan, source=context.store) and not supplement) or any(n['state'] in {'ready', 'pending'} for n in plan['nodes']):
        return []
    outputs = outputs_by_node(context.store)
    completed_passages = _completed_passage_bindings(context)
    nodes = {n['node_id']: n for n in plan['nodes']}
    active = {k:n for k,n in nodes.items() if n['state'] == 'verified'}
    offered = discovery_choices(context, after_shortlist=True)
    feedback = []
    for key, n in nodes.items():
        if key not in outputs:
            continue
        if n['capability_id'] == ATOM_REVIEW_CAPABILITY:
            feedback.append(context.workspace.read_json(outputs[key]['atom_review_sha256']))
        elif n['capability_id'] in {FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY, ATOM_EXTRACT_CAPABILITY}:
            item = dict(node_id=key, state=n['state'], outputs=outputs[key])
            if n['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY:
                index = context.workspace.read_json(outputs[key]['fulltext_index_sha256'])
                item['source_attempts'] = [{
                    'candidate_id': receipt['candidate_id'],
                    'status': receipt['status'],
                    'attempts': receipt['attempts'],
                } for receipt in (context.workspace.read_json(sha) for sha in index['items'])]
            feedback.append(item)

    def add(capability, dependencies, description, materials=()):
        if capability == PASSAGE_RANK_CAPABILITY:
            previous = sum(
                item['dependencies'] == sorted(dependencies)
                and item['material_ids'] == sorted(materials)
                for item in completed_passages
            )
            if previous:
                description += (
                    f' This exact source binding has already completed {previous} time(s). '
                    'Choose it again only with a substantively changed research_intent; '
                    'an identical request is returned as corrective feedback.'
                )
        node = research_node(capability, dependencies,
            dict(atomization_revision=plan['revision'], material_ids=list(materials)))
        node['node_id'] = node['node_id'].replace('node-', 'node-atomization-', 1)
        fields = {k:node[k] for k in ('node_id','capability_id','dependencies','state')}
        offered.append(dict(action_type='propose_plan_delta', capability_id=capability,
            plan_node_id=node['node_id'], description=description
            + '\n<node>\n' + canonical_json_bytes(fields).decode().strip() + '\n</node>'
            + '\n<materials>\n' + json.dumps(list(materials)) + '\n</materials>'))

    acquired = set()
    source_attempts = {}
    for key,n in nodes.items():
        if n['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY and key in outputs:
            index = context.workspace.read_json(outputs[key]['fulltext_index_sha256'])
            for receipt in (context.workspace.read_json(s) for s in index['items']):
                source_attempts[receipt['candidate_id']] = {
                    'status': receipt['status'], 'attempts': receipt['attempts'],
                    'route_keys': [
                        (str(a['route'].get('provider')), str(a['route'].get('location_type')),
                         str(a['route'].get('locator')))
                        for a in receipt['attempts'] if isinstance(a.get('route'), dict)
                    ],
                    'failure_reasons': [str(a.get('reason_code')) for a in receipt['attempts']],
                }
                if receipt['status'] == 'acquired' and key in active:
                    acquired.add(receipt['candidate_id'])

    for key,n in active.items():
        capability = n['capability_id']
        if capability == SHORTLIST_VERIFY_CAPABILITY:
            shortlist = context.workspace.read_json(outputs[key]['shortlist_sha256'])
            candidates = context.workspace.read_json(shortlist['candidate_set_sha256'])['candidates']
            from .reading_selection import reading_ids
            remaining = [c for c in candidates if c['candidate_id'] in reading_ids(shortlist)
                         and c['candidate_id'] not in acquired
                         and _source_retry_allowed(c, source_attempts.get(c['candidate_id']))]
            groups = [[c] for c in remaining]
            for group in groups:
                descriptions = []
                for candidate in group:
                    item = {k:candidate[k] for k in ('candidate_id','title','abstract')}
                    if candidate['candidate_id'] in source_attempts:
                        item['prior_source_attempts'] = source_attempts[candidate['candidate_id']]
                    descriptions.append(item)
                add(FULLTEXT_ACQUIRE_CAPABILITY, [key],
                    'Read these reviewed sources for the current question: '
                    + json.dumps(descriptions, ensure_ascii=True, separators=(',', ':')),
                    [c['candidate_id'] for c in group])
        elif capability == PDF_PARSE_CAPABILITY:
            index = context.workspace.read_json(outputs[key]['parsed_index_sha256'])
            papers = [context.workspace.read_json(s) for s in index['items']]
            add(PASSAGE_RANK_CAPABILITY, [key], 'Select or revise the reading question in research_intent. '
                'Rank source passages for that question; the atom proposer then chooses exact passages and scope. Sources: '
                + json.dumps([p['candidate_id'] for p in papers]))
            for paper in papers:
                if paper['status'] != 'parsed':
                    continue
                chunk_sha = paper['chunk_index_sha256']
                index = context.workspace.read_json(chunk_sha)
                for section in sorted({c['section'] for c in index['chunks']}):
                    add(PASSAGE_RANK_CAPABILITY, [key], 'Read this complete source section for atom extraction: '
                        + json.dumps(dict(candidate_id=paper['candidate_id'], section=section), ensure_ascii=True),
                        [section_id(chunk_sha, section)])
        elif capability == PASSAGE_RANK_CAPABILITY:
            selections = [context.workspace.read_json(sha) for sha in
                          context.workspace.read_json(outputs[key]['selection_index_sha256'])['items']]
            passages = []
            for selection in selections:
                chunks = context.workspace.read_json(selection['chunk_index_sha256'])
                passages.append(dict(candidate_id=chunks['candidate_id'], query=selection['query'],
                    sections=sorted({chunk['section'] for chunk in chunks['chunks']
                                     if chunk['chunk_id'] in selection['selected_chunk_ids']})))
            add(ATOM_PLAN_CAPABILITY, [key], 'Plan source-bound atoms from these selected passages. '
                'Use research_intent to address the original question or the concrete review feedback. Sources: '
                + json.dumps(passages, ensure_ascii=True, separators=(',', ':')))
        elif capability == ATOM_REVIEW_CAPABILITY:
            review = context.workspace.read_json(outputs[key]['atom_review_sha256'])
            atoms = context.workspace.read_json(review['atom_set_sha256'])['atoms']
            accepted = {i['atom_id'] for i in review['items'] if i['verdict'] == 'accepted'}
            core = [a for a in atoms if a['atom_id'] in accepted and a['technical_atom']['atom_role']
                    in {'core_mechanism','boundary_constraint','evaluation_protocol'}]
            groups = [[a] for a in core]
            for group in groups:
                add(ATOM_FOCUS_CAPABILITY, [key], 'Select the reviewed research focus for evidence gathering. '
                    'Other accepted atoms remain available as supporting/context material. Atoms: '
                    + json.dumps([dict(atom_id=a['atom_id'], candidate_id=a['candidate_id'],
                        **{k:a['technical_atom'][k] for k in ('atom_role','mechanism','condition','limitation_notes')})
                        for a in group], ensure_ascii=True, separators=(',', ':')), [a['atom_id'] for a in group])
        elif capability == FULLTEXT_ACQUIRE_CAPABILITY and any(
                p['capability_id'] == PDF_PARSE_CAPABILITY and key in p['dependencies'] and p['state'] == 'failed'
                for p in nodes.values()) and _retry_parse_allowed(context, key):
            receipts = [context.workspace.read_json(sha) for sha in
                        context.workspace.read_json(outputs[key]['fulltext_index_sha256'])['items']]
            sources = [dict(candidate_id=receipt['candidate_id'], status=receipt['status'],
                            acquisition_reason_codes=[attempt['reason_code'] for attempt in receipt['attempts']])
                       for receipt in receipts]
            add(PDF_PARSE_CAPABILITY, [key], 'Retry parsing this saved source only if the failure is now resolvable. Sources: '
                + json.dumps(sources, ensure_ascii=True, separators=(',', ':')))
    if offered:
        offered[0]['description'] += '\nStage 1 feedback: ' + json.dumps(feedback, ensure_ascii=True, separators=(',', ':'))
    return [a for a in offered if a['capability_id'] in context.task_root['allowed_capabilities']]


def request_for_node(context, node):
    """Find the selection committed for this exact planning node."""
    ref = context.store.view.reference('atomization_requests', node['node_id'])
    return '0' * 64 if ref is None else ref.sha256
