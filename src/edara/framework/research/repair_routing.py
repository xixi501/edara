"""Typed routing metadata for downstream-caused Plan repair.

Routing is not a scientific verdict. It only tells Policy which existing
mechanism can act on an independently reviewed blocking finding.
"""
from __future__ import annotations

from copy import deepcopy
import json


PROTOCOL = 'plan-repair-routing/v1'
DESIGN_PROTOCOL = 'design-repair-routing/v1'
DESIGN_V2 = 'design-repair-routing/v2'
DESIGN_V3 = 'design-repair-routing/v3'
DESIGN_V4 = 'design-repair-routing/v4'
FIELD_BOUND_PROTOCOLS = (DESIGN_V2, DESIGN_V3, DESIGN_V4)
FIELD_DIRECTORY_PROTOCOLS = (DESIGN_V3, DESIGN_V4)
DESIGN_PROTOCOLS = (DESIGN_PROTOCOL, DESIGN_V2, DESIGN_V3, DESIGN_V4)
PROTOCOLS = (PROTOCOL, *DESIGN_PROTOCOLS)
ROUTING_PROTOCOLS = PROTOCOLS
CONFIRMATION_PROTOCOL = 'external-limit-confirmation/v1'
ACTIONS = (
    'plan_local',
    'evidence_search',
    'external_limit',
    'upstream_change',
    'user_scope',
)
PRIORITY = (
    'user_scope',
    'upstream_change',
    'plan_local',
    'evidence_search',
    'external_limit',
)
BLOCKER_FIELDS = {
    'criterion',
    'action',
    'responsible_version',
    'affected_fields',
    'conflict_refs',
    'reason',
}
TOPIC_SCOPE_PREFIXES = (
    'packet:/topic/questions',
    'packet:/topic/user_constraints',
    'packet:/topic/exclusion',
    'packet:/topic/scope_rq_ids',
    'packet:/topic/validation_requirements',
    'packet:/topic/optional_extensions',
    'packet:/topic/problem_scope',
)
EXTERNAL_LIMIT_FIELDS = {
    'conditions',
    'data',
    'limitations',
    'protocol',
    'resource_requirements',
    'sampling_plan',
}


def _payload_ref(prefix, field):
    return prefix.rstrip('/') + '/' + field


def _target_fields(packet):
    from ..policy.reopening import editable_fields
    payload = (packet.get('target') or {}).get('payload') or {}
    allowed = editable_fields((packet.get('target') or {}).get('kind'))
    return sorted(field for field in payload if field in allowed)


def _responsible_index(packet, version_id):
    target = packet.get('target') or {}
    if target.get('version_id') == version_id:
        return 0
    for index, upstream in enumerate(packet.get('upstream') or [], 1):
        if upstream.get('version_id') == version_id:
            return index
    return None


def _ref_field(ref, packet):
    """Return (version index, top-level field) for a material pointer."""
    parts = ref[len('packet:/'):].split('/') if ref.startswith('packet:/') else []
    if len(parts) >= 3 and parts[:2] == ['target', 'payload']:
        return 0, parts[2]
    if len(parts) >= 4 and parts[0] == 'upstream' and parts[2] == 'payload':
        try:
            index = int(parts[1])
        except ValueError:
            return None
        if 0 <= index < len(packet.get('upstream') or []):
            return index + 1, parts[3]
    return None


def _topic_ref(ref):
    return any(ref == prefix or ref.startswith(prefix + '/') for prefix in TOPIC_SCOPE_PREFIXES)


def _fallback(packet, criterion, item, reason):
    from ..policy.reopening import editable_fields
    target = packet['target']
    fields = _target_fields(packet)
    if not fields:
        fields = sorted(editable_fields(target['kind']))
    refs = [_payload_ref('packet:/target/payload', field) for field in fields]
    return {
        'criterion': criterion,
        'action': 'plan_local',
        'responsible_version': target['version_id'],
        'affected_fields': fields,
        'conflict_refs': refs,
        'reason': ('Routing metadata was missing or invalid; conservatively '
                   'confine repair to the current Plan. ' + reason)[:2000],
    }


def _valid_blob(value):
    return (isinstance(value, dict) and set(value) == BLOCKER_FIELDS
            and isinstance(value.get('criterion'), str)
            and value.get('action') in ACTIONS
            and isinstance(value.get('responsible_version'), str)
            and isinstance(value.get('affected_fields'), list)
            and value['affected_fields']
            and all(isinstance(field, str) and field for field in value['affected_fields'])
            and len(value['affected_fields']) == len(set(value['affected_fields']))
            and isinstance(value.get('conflict_refs'), list)
            and value['conflict_refs']
            and all(isinstance(ref, str) and ref for ref in value['conflict_refs'])
            and len(value['conflict_refs']) == len(set(value['conflict_refs']))
            and isinstance(value.get('reason'), str) and value['reason'].strip())


def _validate_blocker(value, packet, criteria, nonpass, item):
    from .reviews import _valid_ref
    from ..policy.reopening import editable_fields

    extra = {}
    if packet.get('review_routing_protocol') in DESIGN_PROTOCOLS and isinstance(value, dict):
        extra = {key: value.get(key) for key in ('epistemic_status', 'verification_stage')}
        if (extra['epistemic_status'] not in {'fact', 'inference', 'hypothesis', 'design_requirement'}
                or extra['verification_stage'] != 'design'):
            return None
        value = {key: item for key, item in value.items() if key not in extra}
    if not _valid_blob(value) or value['criterion'] not in criteria:
        return None
    criterion = value['criterion']
    if criterion not in nonpass:
        return None
    responsible = _responsible_index(packet, value['responsible_version'])
    if responsible is None:
        return None
    action = value['action']
    target = packet['target']
    upstream = packet.get('upstream') or []
    version = target if responsible == 0 else upstream[responsible - 1]
    allowed_fields = editable_fields(version['kind'])
    fields = value['affected_fields']
    refs = value['conflict_refs']
    if (not set(fields) <= allowed_fields
            or any(not _valid_ref(ref, packet) for ref in refs)):
        return None
    rubric = item.get('rubric') if isinstance(item, dict) else None
    if action == 'upstream_change' and not rubric and packet.get('review_routing_protocol') != DESIGN_V4:
        return None
    if rubric and rubric.get('responsible_version') != version['version_id']:
        return None

    if action in {'plan_local', 'evidence_search', 'external_limit'}:
        if responsible != 0:
            return None
        if action == 'external_limit' and not set(fields) <= EXTERNAL_LIMIT_FIELDS:
            return None
        responsible_prefix = 'packet:/target/payload/'
    elif action == 'upstream_change':
        if responsible == 0:
            return None
        responsible_prefix = f'packet:/upstream/{responsible - 1}/payload/'
        if not any(_topic_ref(ref) or (
                _ref_field(ref, packet) or (None, None))[0] == 0 for ref in refs):
            return None
    elif action == 'user_scope':
        if not any(_topic_ref(ref) for ref in refs):
            return None
        responsible_prefix = (f'packet:/upstream/{responsible - 1}/payload/'
                              if responsible else 'packet:/target/payload/')
    else:
        return None

    if not any(ref.startswith(responsible_prefix) for ref in refs):
        return None
    cited = {
        field for ref in refs
        for identity, field in [_ref_field(ref, packet) or (None, None)]
        if identity == responsible and field
    }
    if not set(fields) <= cited:
        return None
    return {**deepcopy(value), **extra}


def required_routes(output, packet):
    from .policy import LEGACY_POLICY, blocking_finding

    protocol = packet.get('review_routing_protocol')
    return {
        criterion for criterion, item in output.get('items', {}).items()
        if isinstance(item, dict) and item.get('verdict') != 'pass'
        and (protocol not in FIELD_DIRECTORY_PROTOCOLS or blocking_finding(
            packet['target']['kind'], criterion, item.get('verdict'),
            packet.get('review_policy_version', LEGACY_POLICY), packet, finding=item))
    }


def field_directory(packet):
    from ..policy.reopening import editable_fields
    from .reviews import _valid_ref

    result = {}
    for index, version in enumerate([packet['target'], *packet.get('upstream', [])]):
        prefix = 'packet:/target/payload/' if index == 0 else f'packet:/upstream/{index - 1}/payload/'
        result[version['version_id']] = {
            field: prefix + field for field in editable_fields(version['kind'])
            if _valid_ref(prefix + field, packet)
        }
    return result


def bind_route_fields(route, packet):
    """Resolve already named editable locations; keep supporting references verbatim."""
    from .reviews import _valid_ref

    if not isinstance(route, dict) or not _valid_blob(
            {k: v for k, v in route.items() if k not in {'epistemic_status', 'verification_stage'}}):
        return route
    owner = _responsible_index(packet, route['responsible_version'])
    if owner is None or any(not _valid_ref(ref, packet) for ref in route['conflict_refs']):
        return route
    prefix = 'packet:/target/payload/' if owner == 0 else f'packet:/upstream/{owner - 1}/payload/'
    fields = [field.removeprefix(prefix) for field in route['affected_fields']]
    directory = field_directory(packet)[route['responsible_version']]
    if len(set(fields)) != len(fields) or not set(fields) <= directory.keys():
        return route
    refs = list(route['conflict_refs'])
    refs.extend(directory[field] for field in fields if not any(
        ref == directory[field] or ref.startswith(directory[field] + '/') for ref in refs))
    return {**route, 'affected_fields': fields, 'conflict_refs': refs}


def normalize_review_output(output, packet):
    """Add or sanitize routing without rewriting any scientific judgment."""
    if packet.get('review_routing_protocol') not in PROTOCOLS:
        return output
    if not isinstance(output, dict) or not isinstance(output.get('items'), dict):
        return output
    criteria = set(packet.get('required_criteria') or ())
    nonpass = required_routes(output, packet)
    raw = output.get('repair_routing')
    supplied = raw.get('blockers') if isinstance(raw, dict) and raw.get('protocol') == packet.get('review_routing_protocol') else []
    supplied = supplied if isinstance(supplied, list) else []
    accepted = []
    for value in supplied:
        if packet.get('review_routing_protocol') in FIELD_DIRECTORY_PROTOCOLS:
            value = bind_route_fields(value, packet)
        item = output['items'].get(value.get('criterion')) if isinstance(value, dict) else None
        if not isinstance(item, dict):
            continue
        valid = _validate_blocker(
            value, packet, criteria, nonpass, item)
        if valid is not None:
            accepted.append(valid)

    covered = {value['criterion'] for value in accepted}
    if packet.get('review_routing_protocol') in DESIGN_PROTOCOLS and nonpass - covered:
        from ..domain.contracts import FrameworkError
        specs = routing_reference_specs(output, packet) if packet.get('review_routing_protocol') == DESIGN_V2 else []
        raise FrameworkError('review_output_invalid', 'Every blocking design finding needs a valid evidence-bound route',
            classification='review-reference-completion/v1' if packet.get('review_routing_protocol') in FIELD_BOUND_PROTOCOLS else 'review_contract',
            diagnostics={'uncovered_criteria': sorted(nonpass - covered), 'routing_reference_gaps': specs})
    for criterion in sorted(nonpass - covered):
        item = output['items'][criterion]
        reason = '; '.join(item.get('required_changes') or ()) or item.get('reason') or criterion
        accepted.append(_fallback(packet, criterion, item, reason))

    # A malformed route for one criterion cannot suppress another valid route.
    unique = {}
    for value in accepted:
        key = (
            value['criterion'], value['action'], value['responsible_version'],
            tuple(value['affected_fields']), tuple(value['conflict_refs']), value['reason'],
        )
        unique[key] = value
    output['repair_routing'] = {'protocol': packet['review_routing_protocol'], 'blockers': list(unique.values())}
    return output


def routing_reference_specs(output, packet):
    """Find citation-only repairs; never choose a route or manufacture support."""
    if packet.get('review_routing_protocol') != DESIGN_V2:
        return []
    criteria = set(packet.get('required_criteria') or ())
    nonpass = {k for k, item in output.get('items', {}).items() if item.get('verdict') != 'pass'}
    result = []
    for index, route in enumerate((output.get('repair_routing') or {}).get('blockers', [])):
        if not isinstance(route, dict):
            continue
        owner = _responsible_index(packet, route.get('responsible_version'))
        if owner is None or not isinstance(route.get('affected_fields'), list):
            continue
        prefix = 'packet:/target/payload/' if owner == 0 else f'packet:/upstream/{owner - 1}/payload/'
        refs = route.get('conflict_refs')
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            continue
        missing = [prefix + field for field in route['affected_fields'] if isinstance(field, str)
                   and not any(ref == prefix + field or ref.startswith(prefix + field + '/') for ref in refs)]
        proposed = {**route, 'conflict_refs': [*refs, *missing]}
        item = output.get('items', {}).get(route.get('criterion'))
        if missing and _validate_blocker(proposed, packet, criteria, nonpass, item):
            result.append({'criterion': f'routing:{index}', 'route_index': index,
                'allowed_references': missing, 'finding': deepcopy(item)})
    return result


def blockers(assessment):
    """Read normalized routes from current Review findings."""
    if assessment.get('review_routing_protocol') not in PROTOCOLS:
        return []
    result = []
    blocking = set(assessment.get('blocking_reasons') or ())
    for criterion, item in (assessment.get('items') or {}).items():
        if criterion not in blocking:
            continue
        for vote in item.get('votes') or ():
            if vote.get('verdict') == 'pass':
                continue
            for route in vote.get('repair_routing') or ():
                if route.get('criterion') == criterion:
                    result.append({**deepcopy(route), 'reviewer_id': vote.get('reviewer_id')})
    return result


def summary(assessment):
    routes = blockers(assessment)
    actions = [action for action in PRIORITY
               if any(route.get('action') == action for route in routes)]
    return {
        'protocol': assessment.get('review_routing_protocol'),
        'blockers': routes,
        'actions': actions,
        'priority_action': actions[0] if actions else None,
        'external_only': bool(routes) and all(
            route.get('action') == 'external_limit' for route in routes),
    }


def current_summary(conn, plan, execution_id=None):
    """Return routing for the exact head Plan when its Review is complete."""
    from ..research.service import ResearchService
    from .reviews import evaluate_bundle, get_bundle
    research = ResearchService(conn)
    identity = (plan or {}).get('version_id')
    if not identity:
        return None
    if (research.head(plan.get('artifact_id')) or {}).get('version_id') != identity:
        return None
    qualification = research.eligibility(identity)
    if (not qualification.get('review_completed')
            or not qualification.get('review_bundle_id')
            or qualification.get('qualification') == 'stale'):
        return None
    bundle = get_bundle(conn, qualification['review_bundle_id'])
    if not bundle or bundle['binding'].get('version_id') != identity:
        return None
    if bundle['packet'].get('review_routing_protocol') not in PROTOCOLS:
        return None
    assessment = evaluate_bundle(conn, bundle['bundle_id'])
    return {
        **summary(assessment),
        'plan_version_id': identity,
        'review_bundle_id': bundle['bundle_id'],
        'review_binding': bundle['binding'],
        'execution_id': execution_id,
    }


def external_confirmation(conn, summary):
    """Return the exact post-Review author confirmation for external limits."""
    from ..execution.store import has_table, rows
    identity = (summary or {}).get('plan_version_id')
    review = (summary or {}).get('review_bundle_id')
    if not identity or not review or not summary.get('external_only'):
        return None
    expected_execution = (summary or {}).get('execution_id')
    if has_table(conn, 'execution_commands'):
        for cmd in rows(
            conn,
            "SELECT idempotency_key,execution_id,result_json,created_at "
            "FROM execution_commands WHERE kind='external_limit_confirmation' ORDER BY rowid DESC",
        ):
            if expected_execution and cmd.get('execution_id') != expected_execution:
                continue
            try:
                data = json.loads(cmd['result_json'] or '{}')
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            plan_match = data.get('plan_version_id') == identity
            review_match = data.get('review_bundle_id') == review or data.get('confirmation_review_bundle_id') == review
            if not (plan_match and review_match):
                continue
            if data.get('confirmed') is True or data.get('protocol') == CONFIRMATION_PROTOCOL or data.get('external_limit_confirmation_protocol') == CONFIRMATION_PROTOCOL:
                return {
                    'step_id': data.get('step_id') or cmd['idempotency_key'],
                    'plan_version_id': identity,
                    'review_bundle_id': review,
                    'decision': data.get('decision') or {},
                    'result': data.get('result') or data,
                    'created_at': cmd['created_at'],
                }
    if has_table(conn, 'reopen_triggers'):
        from ..policy.tree_store import is_reopen_trigger_confirmed
        for trg in rows(
            conn,
            "SELECT * FROM reopen_triggers WHERE target_version_id=? ORDER BY rowid DESC",
            (identity,),
        ):
            if expected_execution and trg.get('execution_id') != expected_execution:
                continue
            try:
                payload = json.loads(trg['payload_json'] or '{}')
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            proto = payload.get('external_limit_confirmation_protocol') or payload.get('protocol')
            trg_review = payload.get('confirmation_review_bundle_id') or payload.get('review_bundle_id')
            if proto != CONFIRMATION_PROTOCOL or trg_review != review:
                continue
            if int(trg.get('empirically_validated') or 0) == 0 and trg.get('actor') == 'downstream-experiment' and not is_reopen_trigger_confirmed(conn, trg['trigger_id']):
                continue
            return {
                'step_id': trg['trigger_id'],
                'plan_version_id': identity,
                'review_bundle_id': review,
                'decision': payload.get('decision') or {},
                'result': payload.get('result') or payload,
                'created_at': trg['created_at'],
            }
    if not has_table(conn, 'policy_steps'):
        return None
    for step in rows(conn, "SELECT s.step_id,s.decision_json,s.result_json,s.created_at,j.execution_id "
                           "FROM policy_steps s LEFT JOIN jobs j ON j.job_id=s.action_job_id "
                           "WHERE s.action='author_artifact' AND s.target=? ORDER BY s.step DESC", (identity,)):
        try:
            decision = json.loads(step['decision_json'] or '{}')
            result = json.loads(step['result_json'] or '{}')
        except (TypeError, ValueError):
            continue
        params = decision.get('parameters') or {}
        handoff = result.get('handoff') or {}
        if (expected_execution and step.get('execution_id') != expected_execution):
            continue
        if (params.get('external_limit_confirmation_protocol') != CONFIRMATION_PROTOCOL
                or params.get('confirmation_review_bundle_id') != review
                or result.get('status') != 'needs_policy'
                or result.get('author_result') != 'unchanged'
                or result.get('version_id') != identity
                or handoff.get('base_version_id') != identity
                or handoff.get('needs_policy') != 'evidence_needed'):
            continue
        return {
            'step_id': step['step_id'],
            'plan_version_id': identity,
            'review_bundle_id': review,
            'decision': decision,
            'result': result,
            'created_at': step['created_at'],
        }
    return None
