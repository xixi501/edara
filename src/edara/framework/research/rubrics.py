"""Versioned stage duties through R1 review and adoption receipts."""
from __future__ import annotations

from copy import deepcopy
import json

from ..design.rubrics import (
    CORE_CRITERIA_BY_STAGE,
    MERGED_CRITERIA,
    QUESTIONS,
    REVIEWER_SEAT_ROLES,
    SPEC as STAGE_SPEC,
    SUBSTANTIVE_CRITERIA_BY_STAGE,
    V1_SPEC as SPEC,
    V11_QUESTIONS,
    V11_SPEC,
    projection,
    substantive_blocking_criteria,
)
from ..domain.contracts import FrameworkError
from .models import TRANSITIONS
from .store import digest, has_table

LEGACY_PROTOCOL = 'stage-rubrics/v1'
PROTOCOL = 'stage-rubrics/v2'
CALIBRATED_PROTOCOL = 'stage-rubrics/v3'
EXPLAINED_PROTOCOL = 'stage-rubrics/v4'
TIMED_PROTOCOL = 'stage-rubrics/v5'
INTEGRITY_PROTOCOL = 'stage-rubrics/v6'
RECOVERY_PROTOCOL = 'stage-rubrics/v7'
IDEA_SCOPE_PROTOCOL = 'stage-rubrics/v8'
CONDITIONAL_CARRY_PROTOCOL = 'stage-rubrics/v9'
PREFLIGHT_PROTOCOL = 'stage-rubrics/v10'
ROLE_BALANCED_PROTOCOL = 'stage-rubrics/v11'

PREFLIGHT_SPEC = STAGE_SPEC
PREFLIGHT_QUESTIONS = QUESTIONS
PREFLIGHT_CORE_CRITERIA = CORE_CRITERIA_BY_STAGE

PREFLIGHT_PROTOCOLS = (PREFLIGHT_PROTOCOL, ROLE_BALANCED_PROTOCOL)
ROLE_BALANCED_PROTOCOLS = (ROLE_BALANCED_PROTOCOL,)
CONDITIONAL_CARRY_PROTOCOLS = (CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL, ROLE_BALANCED_PROTOCOL)
STAGED_PROTOCOLS = (
    PROTOCOL, CALIBRATED_PROTOCOL, EXPLAINED_PROTOCOL, TIMED_PROTOCOL,
    INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL,
    CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL, ROLE_BALANCED_PROTOCOL,
)
CALIBRATED_PROTOCOLS = STAGED_PROTOCOLS[1:]
EXPLAINED_PROTOCOLS = STAGED_PROTOCOLS[2:]
TIMED_PROTOCOLS = STAGED_PROTOCOLS[3:]
INTEGRITY_PROTOCOLS = STAGED_PROTOCOLS[4:]
RECOVERY_PROTOCOLS = STAGED_PROTOCOLS[5:]
PROTOCOLS = (LEGACY_PROTOCOL, *STAGED_PROTOCOLS)

PREFIX = 'rubric:'
STAGES = {'idea', 'method', 'proposal', 'experiment_plan'}
IDS = tuple(item['criterion_id'] for item in SPEC['criteria'])
LEVELS = [*SPEC['rating_policy']['levels'], *SPEC['rating_policy']['additional']]

STAGE_SYSTEM = """You independently review one immutable research artifact at its stated stage.
You are blind to other reviewers, sibling drafts, and prior votes. Use only the system-projected packet.
Return {"items":{"criterion_id":{"evidence_ids":[],"reason":"...","required_changes":[],
"verdict":"pass|partial|insufficient|misaligned"}}} covering exactly required_criteria.
Cite evidence, write your analytical reason, list any required_changes, and fill rubric fields BEFORE
choosing verdict; emit verdict="pass" ONLY when required_changes is empty and no substantive defect remains.
Use canonical_rubrics.spec.stage_policy.acceptance_questions for this exact stage; do not compensate
one substantive gap with prose quality or another item's score (Substance-before-Style).
Each rubric item needs artifact_refs pointing ONLY to exact packet:/target/payload/... or packet:/upstream/...
fields (place cited evidence IDs ev-... in evidence_ids) and a rubric object with level, applicability,
responsible_version (from responsibility_versions), required_by, and verification_stage.
Core criteria (core_criterion_ids[stage]) are mandatory current gates (applicability=current; pass requires
stage_adequate/well_supported and null deadline/verification_stage; non-pass requires not_met/major_gap,
concrete required_changes, current_transition, and verification_stage=design). Non-core items may use
applicability=future, level=pending, verdict in {partial,insufficient}, concrete required_changes, and a
strictly later transition (or plan_to_execution with preparation/execution for experiment_plan).
Locate upstream defects at the earliest supplied responsible version. Separate prospective design from
unperformed experimental results; never invent evidence, receipts, or observations. Negative and
inconclusive valid outcomes are legitimate; failed execution and unknown data are not scientific evidence.
Verify packet.preflight_audit entries (unverified_entities, consistency_issues, confound_gaps) against the
exact artifact and admitted evidence, including rubric:att-02 confound discrimination, total compute/VRAM
accounting, dataset modality match, and non-circular evaluation metrics."""

# Legacy prompt constants collapsed into STAGE_SYSTEM (retained empty for transitional callers).
SYSTEM = ""
CALIBRATED_SYSTEM = ""
EXPLAINED_SYSTEM = ""
TIMED_SYSTEM = ""
INTEGRITY_SYSTEM = ""
RECOVERY_SYSTEM = ""
CONDITIONAL_CARRY_SYSTEM = ""
PREFLIGHT_SYSTEM = ""


def _spec_for_protocol(protocol: str) -> dict:
    if protocol == ROLE_BALANCED_PROTOCOL:
        return V11_SPEC
    if protocol == PREFLIGHT_PROTOCOL:
        return STAGE_SPEC
    spec = deepcopy(STAGE_SPEC)
    spec.update(schema_version=f'edara.{protocol}', version=protocol.split('/')[-1])
    return spec


def descriptor(protocol: str = PROTOCOL) -> dict:
    if protocol == LEGACY_PROTOCOL:
        return {
            'protocol': protocol,
            'spec_version': SPEC['schema_version'],
            'spec_sha256': digest(SPEC),
            'criterion_ids': list(IDS),
        }
    if protocol not in STAGED_PROTOCOLS:
        raise FrameworkError('rubric_policy_invalid', 'Unknown stage rubric protocol')
    spec = _spec_for_protocol(protocol)
    return {
        'protocol': protocol,
        'spec_version': spec['schema_version'],
        'spec_sha256': digest(spec),
        'library_criterion_ids': [item['criterion_id'] for item in spec['criteria']],
        'stage_criterion_ids': {stage: list(keys) for stage, keys in QUESTIONS.items()},
    }


def staged(packet: dict) -> bool:
    return (packet.get('canonical_rubrics') or {}).get('protocol') in STAGED_PROTOCOLS


def supports_future(packet: dict, criterion: str | None = None) -> bool:
    """Return whether explicit future carry (`applicability='future'`) is allowed."""
    value = packet.get('canonical_rubrics') or {}
    if not staged(packet):
        return True
    if value.get('protocol') not in CONDITIONAL_CARRY_PROTOCOLS:
        return False
    if criterion is None:
        return True
    stage = value.get('stage') or (packet.get('target') or {}).get('kind')
    return criterion.removeprefix(PREFIX) not in CORE_CRITERIA_BY_STAGE.get(stage, ())


def criteria_for(packet: dict, criteria: list[str]) -> list[str]:
    """Remove duplicated broad scores, preserving user duties and source checklists."""
    return [key for key in criteria if not staged(packet) or key not in MERGED_CRITERIA]


def _content(protocol: str, stage: str) -> dict | None:
    if protocol == LEGACY_PROTOCOL:
        return {'spec': deepcopy(SPEC)} if stage in STAGES else None
    if protocol not in STAGED_PROTOCOLS or stage not in QUESTIONS:
        return None
    if protocol == ROLE_BALANCED_PROTOCOL:
        spec = projection(stage, version='v11')
        return {'spec': spec, 'criterion_ids': list(V11_QUESTIONS[stage])}
    spec = projection(stage)
    if protocol != PREFLIGHT_PROTOCOL:
        spec.update(schema_version=f'edara.{protocol}', version=protocol.split('/')[-1])
    return {'spec': spec, 'criterion_ids': list(QUESTIONS[stage])}


def _conn_is_query_only(conn) -> bool:
    try:
        row = conn.execute("PRAGMA query_only").fetchone()
        return bool(row and row[0])
    except Exception:
        return False


def _matches_current_descriptor(value: dict) -> bool:
    protocol = value.get('protocol')
    if protocol != LEGACY_PROTOCOL and protocol not in STAGED_PROTOCOLS:
        return False
    return value == descriptor(protocol)


def active(conn, *, allow_historical_rubric_drift: bool | None = None):
    """Read an explicit adoption in this round; never mutate a frozen round/config."""
    from ..policy.research_rounds import scope_id, get
    scope = scope_id(conn)
    current = get(conn, scope) if scope else None
    if scope is None and has_table(conn, 'policy_research_rounds'):
        from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
        adapter = LegacyReadOnlyAdapter(conn)
        rounds_list = adapter.rounds_projection()
        if rounds_list:
            current = rounds_list[-1]
            scope = current.get('round_id')
    allow_drift = (
        _conn_is_query_only(conn)
        if allow_historical_rubric_drift is None
        else bool(allow_historical_rubric_drift)
    )
    commands = (
        conn.execute("SELECT idempotency_key,result_json FROM research_commands "
                     "WHERE kind='review_policy_change' ORDER BY rowid DESC")
        if has_table(conn, 'research_commands') else []
    )
    for record in commands:
        value = json.loads(record[1])
        if value.get('rubric_policy') and value.get('rubric_round_id') == scope:
            policy_val = value['rubric_policy']
            if not _matches_current_descriptor(policy_val):
                if not allow_drift:
                    raise FrameworkError('rubric_policy_changed', 'The adopted frozen rubric definition differs')
                return {**policy_val, 'adoption_id': record[0], 'round_id': scope, 'historical_rubric_drift': True}
            return {**policy_val, 'adoption_id': record[0], 'round_id': scope}
    current = current or {}
    if current.get('rubric_policy'):
        value = current['rubric_policy']
        if not _matches_current_descriptor(value):
            if not allow_drift:
                raise FrameworkError('rubric_policy_changed', 'The round rubric definition differs')
            return {**value, 'adoption_id': current.get('idempotency_key'), 'round_id': scope, 'historical_rubric_drift': True}
        return {**value, 'adoption_id': current.get('idempotency_key'), 'round_id': scope}
    return None


def packet(conn, stage: str, target: dict, upstream: list[dict]) -> dict | None:
    value = author_packet(conn, stage)
    if not value:
        return None
    return {
        **value,
        'responsibility_versions': [{'version_id': v['version_id'], 'kind': v['kind']}
                                    for v in [target, *upstream]],
    }


def author_packet(conn, stage: str) -> dict | None:
    adopted = active(conn)
    if not adopted:
        return None
    content = _content(adopted['protocol'], stage)
    if not content:
        return None
    return {**adopted, **content, 'stage': stage, 'current_transition': TRANSITIONS[stage]}


def check_for(packet: dict, criterion: str):
    value = packet.get('canonical_rubrics')
    return value if (value and value.get('protocol') in PROTOCOLS
                     and criterion in {PREFIX + key for key in value['criterion_ids']}) else None


def validate_packet(packet: dict) -> None:
    value = packet.get('canonical_rubrics')
    if not value:
        if any(c.startswith(PREFIX) for c in packet.get('required_criteria', [])):
            raise FrameworkError('rubric_policy_unbound', 'Rubric findings require the canonical packet')
        return
    expected = descriptor(value.get('protocol'))
    content = _content(value.get('protocol'), packet['target']['kind'])
    if not content:
        raise FrameworkError('rubric_policy_unbound', 'The rubric does not cover this stage')
    expected.update(content)
    if (any(value.get(key) != item for key, item in expected.items())
            or value.get('stage') != packet['target']['kind']
            or value.get('current_transition') != TRANSITIONS[packet['target']['kind']]
            or {c for c in packet['required_criteria'] if c.startswith(PREFIX)} != {PREFIX + k for k in expected['criterion_ids']}
            or staged(packet) and any(key in MERGED_CRITERIA for key in packet['required_criteria'])
            or value.get('responsibility_versions') != [{'version_id': v['version_id'], 'kind': v['kind']}
                for v in [packet['target'], *packet.get('upstream', [])]]):
        raise FrameworkError('rubric_policy_unbound', 'The unchanged assigned rubric duties and exact stage must be bound')


def properties(packet: dict, criterion: str | None = None) -> dict:
    value = packet['canonical_rubrics']
    nullable = lambda values: {'anyOf': [{'enum': values}, {'type': 'null'}]}
    is_staged = staged(packet)
    future_ok = supports_future(packet, criterion)
    order = list(TRANSITIONS.values())
    current = TRANSITIONS[value['stage']]
    later = order[order.index(current) + 1:]
    if not is_staged:
        levels, applicabilities, due_values, stage_values = LEVELS, ['current', 'future', 'not_applicable'], order, ['design', 'preparation', 'execution']
    elif future_ok:
        levels, applicabilities, due_values, stage_values = [*SPEC['rating_policy']['levels'], 'pending'], ['current', 'future'], [current, *later], ['design', 'preparation', 'execution']
    else:
        levels, applicabilities, due_values, stage_values = SPEC['rating_policy']['levels'], ['current'], [current], ['design']
    fields = {
        'level': {'enum': levels},
        'applicability': {'enum': applicabilities},
        'responsible_version': {'enum': [v['version_id'] for v in value['responsibility_versions']]},
        'required_by': nullable(due_values),
        'verification_stage': nullable(stage_values),
    }
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def validate_finding(item: dict, packet: dict, *, criterion: str | None = None) -> None:
    from .reviews import _valid_ref
    value = item.get('rubric')
    if not isinstance(value, dict) or set(value) != set(properties(packet, criterion=criterion)['properties']):
        raise FrameworkError('review_output_invalid', 'Each canonical rubric needs its complete stage judgment')
    version = value['responsible_version']
    versions = [packet['target'], *packet.get('upstream', [])]
    matches = [index for index, v in enumerate(versions) if v['version_id'] == version]
    if not matches:
        raise FrameworkError('review_output_invalid', 'Rubric responsibility must name an in-scope version')
    prefix = 'packet:/target/payload/' if matches[0] == 0 else f'packet:/upstream/{matches[0]-1}/payload/'
    refs = item.get('artifact_refs')
    if not isinstance(refs, list) or not refs or any(not isinstance(r, str) or not _valid_ref(r, packet) for r in refs):
        raise FrameworkError('review_output_invalid', 'Rubric findings need actual fields of the responsible version')
    if not any(r.startswith(prefix) for r in refs):
        error = FrameworkError('review_output_invalid', 'Rubric findings need actual fields of the responsible version')
        error.diagnostics = {'classification': 'review_output_invalid', 'responsible_version': version, 'required_prefix': prefix}
        raise error
    applicability, level = value['applicability'], value['level']
    if staged(packet) and applicability != 'current':
        if applicability != 'future' or not supports_future(packet, criterion):
            raise FrameworkError('review_output_invalid', 'An assigned current rubric cannot be deferred or marked inapplicable')
    passed = item['verdict'] == 'pass'
    current = TRANSITIONS[packet['target']['kind']]
    order = list(TRANSITIONS.values())
    if applicability == 'current':
        valid = (level in SPEC['rating_policy']['levels']
                 and passed == (level in {'stage_adequate', 'well_supported'})
                 and ((passed and value['required_by'] is None and value['verification_stage'] is None)
                      or (not passed and bool(item['required_changes']) and value['required_by'] == current
                          and value['verification_stage'] == 'design')))
    elif applicability == 'future':
        due = value['required_by']
        ready = (packet['target']['kind'] == 'experiment_plan' and due == current
                 and value['verification_stage'] in {'preparation', 'execution'})
        cond_carry = (packet.get('canonical_rubrics') or {}).get('protocol') in CONDITIONAL_CARRY_PROTOCOLS
        allowed_verdicts = {'partial', 'insufficient'} if cond_carry else {'insufficient'}
        valid = (level == 'pending' and item['verdict'] in allowed_verdicts and bool(item['required_changes'])
                 and due in order and (order.index(due) > order.index(current) or ready)
                 and value['verification_stage'] in {'design', 'preparation', 'execution'})
    elif applicability == 'not_applicable':
        valid = (level == 'not_applicable' and passed and not item['required_changes']
                 and value['required_by'] is None and value['verification_stage'] is None)
    else:
        valid = False
    if not valid:
        raise FrameworkError('review_output_invalid', 'Rubric level, stage duty, deadline and verdict conflict')


def blocking(item: dict) -> bool:
    """Unknown/absent metadata cannot silently excuse a non-pass judgment."""
    return item.get('verdict') != 'pass' and (item.get('rubric') or {}).get('applicability') != 'future'


def future_limits(attempt: dict):
    for criterion, item in attempt['result'].get('items', {}).items():
        value = item.get('rubric') or {}
        if criterion.startswith(PREFIX) and value.get('applicability') == 'future':
            yield {
                'requirement_id': 'rql-' + digest([attempt['attempt_id'], criterion, item])[:24],
                'text': criterion + ': ' + '; '.join(item['required_changes']),
                'required_by': value['required_by'],
                'verification_stage': value['verification_stage'],
                'source_ref': attempt['attempt_id'],
            }
