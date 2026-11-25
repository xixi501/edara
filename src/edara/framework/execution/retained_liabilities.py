"""Explicit retention of an exact captured rejection's unconfirmed bill.

Pure validation/projection only. No attempt, response, settlement, hold or budget
is changed. Normal operation concurrency remains owned by the existing R2 rules.
"""
from __future__ import annotations

import base64
import json
import re

from ..domain.contracts import FrameworkError
from .store import digest, has_table, row, rows
from .read_scope import memoized_read
from ..policy.preparation_handoff import FIELD as PREPARATION_HANDOFF

PROTOCOL = 'retained-rejected-billing/v1'
FIELD = 'retained_billing_liabilities'
TOP_KEYS = {'protocol', 'authorization_id', 'authorization_sha256', 'topic_budget_limit_microusd', 'operations'}
ITEM_KEYS = {'operation_id', 'attempt_number', 'origin_execution_id', 'request_sha256',
             'request_fingerprint', 'raw_id', 'raw_sha256', 'held_microusd', 'http_status'}


def _fail(message):
    raise FrameworkError('retained_billing_authorization_invalid', message)


def validate_config(config):
    value = config.get(FIELD)
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != TOP_KEYS or value.get('protocol') != PROTOCOL:
        _fail('Use the exact versioned retained-billing authorization schema')
    if not isinstance(value['authorization_id'], str) or not value['authorization_id'].strip():
        _fail('An explicit user authorization identity is required')
    if not isinstance(value['authorization_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', value['authorization_sha256']):
        _fail('The user authorization must have a content hash')
    if type(value['topic_budget_limit_microusd']) is not int or value['topic_budget_limit_microusd'] <= 0:
        _fail('Retain the original positive Topic budget cap')
    if not isinstance(value['operations'], list) or not value['operations']:
        _fail('Authorize exact operations, not a blanket unknown exception')
    seen = set()
    for item in value['operations']:
        if not isinstance(item, dict) or set(item) != ITEM_KEYS:
            _fail('Each operation must bind its original attempt, request, raw and full hold')
        if any(not isinstance(item[k], str) or not item[k] for k in ('operation_id','origin_execution_id','raw_id')):
            _fail('Operation, origin and raw identities must be explicit')
        if any(not isinstance(item[k], str) or not re.fullmatch('[0-9a-f]{64}', item[k]) for k in ('request_sha256','request_fingerprint','raw_sha256')):
            _fail('Request and raw fingerprints must be complete SHA256 values')
        if type(item['attempt_number']) is not int or item['attempt_number'] < 1 or type(item['held_microusd']) is not int or item['held_microusd'] < 0:
            _fail('Attempt and hold must be exact nonnegative integer identities')
        if type(item['http_status']) is not int or item['http_status'] != 400:
            _fail('This version only supports a captured HTTP 400 context rejection')
        if item['operation_id'] in seen:
            _fail('An operation cannot be authorized twice')
        seen.add(item['operation_id'])
    return value


def _execution(conn, identity):
    if not has_table(conn, 'execution_state'):
        return None
    value = row(conn, 'SELECT s.execution_id,s.source,s.config_json,s.config_sha256,s.desired_control,s.owner_epoch,j.status,j.payload FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?', (identity,))
    if value:
        value['config'] = json.loads(value['config_json'])
        value['command'] = json.loads(value['payload'])
        if digest(value['config']) != value['config_sha256']:
            _fail('The frozen execution configuration hash is invalid')
    return value


def ancestor_ids(conn, predecessor):
    result, cursor = [], predecessor
    while cursor:
        if cursor in result:
            _fail('Engineering predecessor chain contains a cycle')
        execution = _execution(conn, cursor)
        if execution is None or execution['command'].get('kind') != 'policy':
            _fail('The engineering ancestor must be an existing Policy execution')
        result.append(cursor)
        cursor = (execution['config'].get('engineering_predecessor_execution_id')
                  or execution['config'].get('scientific_predecessor_execution_id'))
    return result


def describe(conn, operation_id):
    from .operations import OperationService
    operation = OperationService(conn).get(operation_id)
    if not operation or not operation['raw']:
        _fail('A complete captured response is required')
    raw = operation['raw'];response = json.loads(raw['raw_json'])
    attempt = next((a for a in operation['attempts'] if a['number'] == raw['attempt_number']), None)
    if not attempt:
        _fail('Captured response has no original attempt')
    return {'operation_id': operation_id, 'attempt_number': attempt['number'],
            'origin_execution_id': operation['execution_id'], 'request_sha256': operation['request_hash'],
            'request_fingerprint': operation['prepared']['request_fingerprint'],
            'raw_id': raw['raw_id'], 'raw_sha256': raw['raw_hash'],
            'held_microusd': attempt['held_microusd'], 'http_status': response.get('status_code')}


def _validate_named(conn, authorization, ancestors, *, context_statuses=(400,)):
    """Exact immutable liability proof shared by engineering and round admission."""
    from .service import RuntimeService
    if not RuntimeService(conn).retains_budget_limit('topic', authorization['topic_budget_limit_microusd']):
        _fail('Retain the original Topic budget or its explicitly receipted grants; liability authorization cannot change it')
    # The budget check remains live. Only the record proof is shared inside the
    # existing read snapshot; any write/phase change forces its full validation.
    return _validate_named_records(conn, authorization, tuple(sorted(ancestors)), context_statuses)


@memoized_read
def _validate_named_records(conn, authorization, ancestors, context_statuses):
    from .operations import OperationService
    covered = set()
    for item in authorization['operations']:
        operation = OperationService(conn).get(item['operation_id'])
        if not operation or operation['execution_id'] not in ancestors or describe(conn, item['operation_id']) != item:
            _fail('The named liability does not match its frozen origin/request/raw/hold')
        if any(a['number'] != item['attempt_number'] and (a['transport_status'] in {'dispatching','outcome_unknown'} or a['billing_status'] == 'billing_unknown') for a in operation['attempts']):
            _fail('An exact attempt authorization cannot cover another unresolved attempt')
        raw = operation['raw'];response = json.loads(raw['raw_json'])
        attempt = next(a for a in operation['attempts'] if a['number'] == item['attempt_number'])
        if (attempt['transport_status'] != 'response_captured' or attempt['billing_status'] != 'billing_unknown'
                or attempt['held_microusd'] != attempt['quote_microusd']
                or digest(operation['request']) != operation['request_hash']
                or operation['request'].get('prepared') != operation['prepared']
                or digest(response) != raw['raw_hash']
                or response.get('request_fingerprint') != item['request_fingerprint']):
            _fail('Only the unchanged full hold of a captured rejection may be carried')
        try:
            body = json.loads(base64.b64decode(response['body_base64'], validate=True))
        except (ValueError, TypeError, KeyError):
            _fail('Captured rejection must have a complete structured error body')
        processing = operation.get('original_processing') or operation.get('processing') or {}
        if (response.get('status_code') not in context_statuses or not isinstance(body, dict)
                or not isinstance(body.get('error'), dict) or not body['error']
                or any(body.get(key) for key in ('choices','output','content','candidates'))
                or processing.get('raw_id') != raw['raw_id'] or processing.get('status') != 'invalid'
                or processing.get('error_code') != 'model_context_exceeded' or processing.get('result_json') is not None):
            _fail('A scientific rejection or an uncertain delivery is not a captured context rejection')
        settlement = row(conn, "SELECT raw_id FROM execution_settlements WHERE operation_id=? AND attempt_number=? AND status='billing_unknown'", (item['operation_id'], item['attempt_number']))
        if not settlement or settlement['raw_id'] != raw['raw_id']:
            _fail('The original unconfirmed settlement must remain bound to this raw response')
        covered.add(item['operation_id'])
    return covered



def validated_operation_ids(conn, config):
    """Validate the exact exception; neither rounds nor recovery release money."""
    authorization = validate_config(config)
    if authorization is None:
        return set()
    if config.get(PREPARATION_HANDOFF) is not None:
        from ..policy.preparation_handoff import parent_binding
        predecessor = parent_binding(conn, config)
        # The completed research execution already proved these exact immutable
        # requests. Preparation extends purpose, never the list or the liability.
        return validated_operation_ids(conn, predecessor['config'])
    if config.get('authorization_scope') != 'research_plan' or config.get('research_tree', {}).get('completion_target') != 'plan_reviewed':
        _fail('Retained rejection authority is limited to research ending at plan_reviewed')
    if config.get('round_id'):
        from ..policy import research_rounds
        stored = research_rounds.get(conn, config['round_id'])
        if not stored or stored.get('retained_billing_liabilities') != authorization:
            _fail('The round must carry this exact original liability authorization')
        ancestors = research_rounds.liability_origins(conn, config['round_id'])
    else:
        predecessor = config.get('engineering_predecessor_execution_id')
        if not isinstance(predecessor, str) or not predecessor:
            _fail('Retained billing requires an explicit engineering predecessor or round receipt')
        ancestors = set(ancestor_ids(conn, predecessor))
    return _validate_named(conn, authorization, ancestors)


def carryover_preview(conn, authorization, predecessor_execution_id):
    """Read-only scientific-round carryover; no fictitious failed predecessor."""
    result = {'authorized_operation_ids': [], 'origin_execution_ids': [], 'retained_hold_microusd': 0, 'blocking_reasons': []}
    try:
        authorization = validate_config({FIELD: authorization})
        origins = set()
        if predecessor_execution_id:
            predecessor = _execution(conn, predecessor_execution_id)
            if not predecessor or predecessor['command'].get('kind') != 'policy':
                _fail('A research-round predecessor must be an existing Policy execution')
            origins.update(ancestor_ids(conn, predecessor_execution_id))
            if predecessor['config'].get('round_id'):
                from ..policy.research_rounds import liability_origins
                origins.update(liability_origins(conn, predecessor['config']['round_id']))
        covered = _validate_named(conn, authorization, origins) if authorization is not None else set()
        result.update(authorized_operation_ids=sorted(covered), origin_execution_ids=sorted(origins),
            retained_hold_microusd=sum(x['held_microusd'] for x in authorization['operations']) if authorization else 0,
            blocking_reasons=unresolved(conn, covered=covered, include_not_sent=True))
    except (FrameworkError, ValueError, KeyError, TypeError) as error:
        result['blocking_reasons'] = [{'code':getattr(error,'code','retained_billing_authorization_invalid'),'message':str(error)}]
    return result


def unresolved(conn, *, covered=(), include_not_sent=False, job_ids=None):
    """State-based checks include zero-cost unknowns; money is never the predicate."""
    covered = set(covered);result = []
    scoped = None
    if job_ids is not None:
        job_ids = tuple(job_ids)
        if not job_ids:
            return []
        marks = ','.join('?' for _ in job_ids)
        scoped = set()
        if has_table(conn, 'execution_operations'):
            scoped.update(x['operation_id'] for x in rows(conn,
                'SELECT operation_id FROM execution_operations WHERE job_id IN (' + marks + ')', job_ids))
        if has_table(conn, 'execution_continuations'):
            scoped.update(x['operation_id'] for x in rows(conn,
                'SELECT operation_id FROM execution_continuations WHERE job_id IN (' + marks + ')', job_ids))
        if has_table(conn, 'calls'):
            scoped.update(x['call_id'] for x in rows(conn,
                'SELECT call_id FROM calls WHERE job_id IN (' + marks + ')', job_ids))
    if has_table(conn, 'execution_operations'):
        for item in rows(conn,"SELECT DISTINCT operation_id FROM execution_attempts WHERE billing_status='billing_unknown' "
                              "OR transport_status IN ('dispatching','outcome_unknown')"):
            if scoped is not None and item['operation_id'] not in scoped:
                continue
            if _retention_proof(conn, item['operation_id']):
                covered.add(item['operation_id'])
    if has_table(conn, 'execution_attempts'):
        statuses = "'dispatching','outcome_unknown'" + (",'not_sent'" if include_not_sent else '')
        for item in rows(conn, 'SELECT operation_id,number,transport_status,billing_status,held_microusd FROM execution_attempts WHERE transport_status IN (' + statuses + ") OR billing_status='billing_unknown'"):
            if scoped is not None and item['operation_id'] not in scoped:
                continue
            if item['operation_id'] in covered:
                continue
            if item['transport_status'] == 'not_sent' and row(conn, 'SELECT 1 FROM execution_raw_responses WHERE operation_id=? AND attempt_number>?', (item['operation_id'], item['number'])):
                continue  # An earlier confirmed-unsent retry was already resolved by its original operation.
            result.append({'code':'unresolved_operation', **item})
    if has_table(conn, 'calls'):
        phases = "'unknown','dispatching','received_raw'" + (",'prepared','not_sent'" if include_not_sent else '')
        for item in rows(conn, 'SELECT call_id,phase FROM calls WHERE phase IN (' + phases + ')'):
            if scoped is not None and item['call_id'] not in scoped:
                continue
            if item['phase'] == 'prepared' and has_table(conn, 'execution_operations'):
                from .service import RuntimeService
                operation = row(conn, 'SELECT job_id FROM execution_operations WHERE operation_id=?', (item['call_id'],))
                if (operation and RuntimeService(conn).supersession(operation['job_id'])
                        and not row(conn, 'SELECT 1 FROM execution_attempts WHERE operation_id=?', (item['call_id'],))):
                    continue  # Durable cancellation is not an unresolved transport or a released charge.
            if item['call_id'] not in covered and not any(r.get('operation_id') == item['call_id'] for r in result):
                result.append({'code':'unresolved_call','operation_id':item['call_id'],'phase':item['phase']})
    return result


@memoized_read
def _retention_proof(conn, operation_id):
    """Reuse the small verdict, not copies of multi-megabyte frozen requests."""
    from .operations import OperationService
    from .model_recovery import retained_transport
    operation = OperationService(conn).get(operation_id)
    return (retained_transport(conn, operation)
            or retained_schema_rejection(conn, operation)
            or retained_panel_resilience_rejection(conn, operation))


def retained_panel_resilience_rejection(conn, operation):
    """A captured HTTP >=400 error on an absorbed panel-resilience/v1 seat keeps its full hold without blocking routes."""
    if not operation or operation['profile'].get('effect_type'):
        return False
    role = (operation['request'].get('output_contract') or {}).get('role')
    if role not in {'research_reviewer', 'output_correction'}:
        return False
    attempts = operation.get('attempts') or []
    if not attempts or any(a['transport_status'] in {'dispatching', 'outcome_unknown'} for a in attempts):
        return False
    if any(
        a['billing_status'] == 'billing_unknown'
        and (a['transport_status'] != 'response_captured' or a['held_microusd'] != a['quote_microusd'])
        for a in attempts
    ):
        return False
    raw = operation.get('raw') or {}
    try:
        response = json.loads(raw.get('raw_json') or '{}')
    except ValueError:
        return False
    status_code = response.get('status_code')
    processing = operation.get('original_processing') or operation.get('processing') or {}
    if not (
        isinstance(status_code, int)
        and status_code >= 400
        and processing.get('raw_id') == raw.get('raw_id')
        and processing.get('status') == 'invalid'
        and processing.get('error_code') == 'provider_http_error'
        and processing.get('result_json') is None
    ):
        return False
    if not (has_table(conn, 'research_review_attempts') and has_table(conn, 'research_review_bundles')):
        return False
    job_ids = {operation['job_id']}
    if has_table(conn, 'jobs') and any(r['name'] == 'parent_job_id' for r in rows(conn, 'PRAGMA table_info(jobs)')):
        ancestors = rows(
            conn,
            'WITH RECURSIVE a(job_id, parent_job_id) AS ('
            'SELECT job_id, parent_job_id FROM jobs WHERE job_id=? '
            'UNION ALL SELECT j.job_id, j.parent_job_id FROM jobs j JOIN a ON j.job_id=a.parent_job_id'
            ') SELECT job_id FROM a',
            (operation['job_id'],),
        )
        job_ids.update(item['job_id'] for item in ancestors)
    marks = ','.join('?' for _ in job_ids)
    rra_rows = rows(
        conn,
        f'SELECT attempt_id, bundle_id, job_id, call_ids_json FROM research_review_attempts WHERE job_id IN ({marks})',
        tuple(sorted(job_ids)),
    )
    if not rra_rows:
        return False
    from ..research.reviews import PANEL_RESILIENCE_PROTOCOL, evaluate_bundle
    for rra in rra_rows:
        try:
            call_ids = json.loads(rra.get('call_ids_json') or '[]')
        except ValueError:
            call_ids = []
        if rra['job_id'] != operation['job_id'] and operation['operation_id'] not in call_ids:
            continue
        bundle_row = row(conn, 'SELECT policy_json FROM research_review_bundles WHERE bundle_id=?', (rra['bundle_id'],))
        if not bundle_row:
            continue
        try:
            policy = json.loads(bundle_row['policy_json'] or '{}')
        except ValueError:
            continue
        if policy.get('panel_resilience') != PANEL_RESILIENCE_PROTOCOL:
            continue
        verdict = evaluate_bundle(conn, rra['bundle_id'])
        if not verdict.get('review_completed'):
            continue
        panel = verdict.get('panel_resilience') or verdict.get('panel_degradation') or {}
        if panel.get('protocol') != PANEL_RESILIENCE_PROTOCOL or panel.get('mode') not in {'standby_failover', 'degraded_quorum'}:
            continue
        if any(seat.get('attempt_id') == rra['attempt_id'] for seat in panel.get('failed_seats') or ()):
            return True
    return False


def retained_schema_rejection(conn, operation):
    """A verified correction failure keeps its full hold without blocking work.

    The existing correction receipt supplies the scope and finite allowance;
    unrelated unknowns and uncertain deliveries remain blocking.
    """
    from .capacity_recovery import retained_rejection
    from .wire_downgrade import retained_rejection as retained_wire_rejection
    from .service import RuntimeService
    if retained_rejection(conn, operation):
        authority = {'topic_budget_limit_microusd': RuntimeService(conn).budget()['limit_microusd'],
                     'operations': [describe(conn, operation['operation_id'])]}
        _validate_named(conn, authority, {operation['execution_id']}, context_statuses=(400, 413, 422))
        return True
    if retained_wire_rejection(conn, operation):
        raw = operation.get('raw') or {}
        response = json.loads(raw.get('raw_json') or '{}')
        processing = operation.get('original_processing') or operation.get('processing') or {}
        if (response.get('status_code') == 400
                and processing.get('raw_id') == raw.get('raw_id')
                and processing.get('status') == 'invalid'
                and processing.get('error_code') == 'provider_http_error'
                and processing.get('result_json') is None
                and not any(a['transport_status'] in {'dispatching', 'outcome_unknown'} for a in operation.get('attempts', []))):
            return True
        return False
    from .correction import captured_capacity_failure
    from .shape_recovery import PROTOCOLS as SHAPES, validate_request, validate_profile
    from ..domain.live import ModelProfile
    if (not operation or operation['request'].get('output_contract', {}).get('role') != 'output_correction'
            or not captured_capacity_failure(conn, operation)):
        return False
    material = json.loads(operation['request']['user'])
    if material.get('protocol') not in SHAPES or material.get('mode') != 'schema_repair':
        return False
    number = material.get('correction_number')
    fact = row(conn, "SELECT result_json,status FROM execution_processing WHERE operation_id=? AND processor_version=?",
               (material.get('origin_operation_id'), f'output-correction/v1:{number}'))
    if not fact or fact['status'] != 'invalid':
        return False
    value = json.loads(fact['result_json'])
    if value.get('capacity_failure') != captured_capacity_failure(conn, operation):
        return False
    validate_request(conn, operation['job_id'], operation['request'])
    validate_profile(conn, operation['request'], ModelProfile.model_validate(operation['profile']))
    authority = {'topic_budget_limit_microusd': RuntimeService(conn).budget()['limit_microusd'],
                 'operations': [describe(conn, operation['operation_id'])]}
    _validate_named(conn, authority, {operation['execution_id']}, context_statuses=(400, 413, 422))
    return True



REPLACEMENT_PROTOCOL = "unstarted-policy-replacement/v1"
REPLACEMENT_FIELD = "unstarted_execution_replacement"
REPLACEMENT_REQUEST_FIELDS = {"predecessor_execution_id","predecessor_config_sha256",
    "expected_control_revision","round_id","authorization_id","authorization_sha256","reason"}
REPLACEMENT_FIELDS = REPLACEMENT_REQUEST_FIELDS | {"protocol","predecessor_command_sha256",
    "topic_budget_revision","run_budget_limit_microusd"}


def _replacement_command(parent_command, marker):
    return {**parent_command,"policy_run_id":"policy-"+digest([REPLACEMENT_PROTOCOL,marker])[:16]}


def validate_unstarted_replacement(conn, command, config, *, source=None, budget_microusd=None):
    """An unstarted Policy identity may change; its scientific and money scope may not."""
    from .service import RuntimeService
    from ..policy import research_rounds
    marker=config.get(REPLACEMENT_FIELD)
    if not isinstance(marker,dict) or set(marker)!=REPLACEMENT_FIELDS or marker.get("protocol")!=REPLACEMENT_PROTOCOL:
        _fail("Use the exact unstarted-execution replacement binding")
    if source is not None and source not in {"human","cli"}:
        _fail("Unstarted replacement needs an explicit human or CLI command")
    if any(not isinstance(marker[k],str) or not marker[k].strip() for k in
           ("predecessor_execution_id","round_id","authorization_id","reason")):
        _fail("Replacement authority, predecessor and round must be explicit")
    for key in ("predecessor_config_sha256","predecessor_command_sha256","authorization_sha256","topic_budget_revision"):
        if not isinstance(marker[key],str) or not re.fullmatch("[0-9a-f]{64}",marker[key]):
            _fail("Replacement must bind exact original configuration and authorization hashes")
    runtime=RuntimeService(conn);parent=runtime.get_execution(marker["predecessor_execution_id"])
    if (not parent or parent["command"].get("kind")!="policy" or parent["status"]!="queued"
            or parent["desired_control"]!="run" or parent["started_at"] is not None
            or parent["owner_epoch"] is not None or parent["inflight"]):
        _fail("Only an unstarted queued Policy with no worker ownership may be replaced")
    if (type(marker["expected_control_revision"]) is not int
            or parent["control_revision"]!=marker["expected_control_revision"]
            or parent["config_sha256"]!=marker["predecessor_config_sha256"]
            or digest(parent["config"])!=parent["config_sha256"]
            or digest(parent["command"])!=marker["predecessor_command_sha256"]):
        _fail("The original queued control/configuration binding changed")
    identity=marker["round_id"]
    if identity!=research_rounds.active_id(conn) or identity!=research_rounds.scope_id(conn) or parent["config"].get("round_id")!=identity:
        _fail("Replacement must remain in its exact active research round")
    if row(conn,"SELECT 1 FROM jobs WHERE execution_id=? AND job_id<>? LIMIT 1",(parent["execution_id"],parent["execution_id"])):
        _fail("A queued execution with child work is not an unstarted replacement")
    for table in ("policy_runs","execution_operations","execution_attempts"):
        if has_table(conn,table) and row(conn,"SELECT 1 FROM "+table+" WHERE execution_id=? LIMIT 1",(parent["execution_id"],)):
            _fail("A recorded Policy run or prepared/attempted operation prevents replacement")
    owner=row(conn,"SELECT * FROM execution_owner WHERE singleton=1")
    import time
    if owner and owner.get("owner_id") and (owner.get("expires_at") or 0)>time.time():
        _fail("Release the topic owner lease before replacing queued work")
    expected=dict(parent["config"])
    activation=expected.pop("source_selection_transition",None)
    if activation is not None:
        saved=row(conn,"SELECT result_json FROM execution_commands WHERE execution_id=? AND kind='submit'",(parent["execution_id"],))
        proof=(json.loads(saved["result_json"]).get("source_selection_transition") or {}) if saved else {}
        if (proof.get("successor_execution_id")!=parent["execution_id"]
                or proof.get("successor_config_sha256")!=parent["config_sha256"]
                or proof.get("predecessor_execution_id")!=activation.get("predecessor_execution_id")):
            _fail("Removing a one-time activation marker requires its exact original handoff receipt")
    expected.pop(REPLACEMENT_FIELD,None)
    expected.update(engineering_predecessor_execution_id=parent["execution_id"],**{REPLACEMENT_FIELD:marker})
    if config!=expected or command!=_replacement_command(parent["command"],marker):
        _fail("Replacement may change only Policy run identity and the exact predecessor binding")
    if has_table(conn,"policy_runs") and row(conn,"SELECT 1 FROM policy_runs WHERE policy_run_id=?",(command["policy_run_id"],)):
        _fail("The replacement Policy run identity is already in use")
    budget=runtime.budget();run_limit=parent["budget"]["limit_microusd"]
    if (type(marker["run_budget_limit_microusd"]) is not int or marker["run_budget_limit_microusd"]!=run_limit
            or budget_microusd is not None and budget_microusd!=run_limit
            or budget["budget_revision"]!=marker["topic_budget_revision"] or budget["blocked"]
            or budget["available_microusd"] is None or budget["available_microusd"]<0):
        _fail("An execution replacement cannot reset budgets or discard liabilities")
    covered=validated_operation_ids(conn,config)
    pending=unresolved(conn,covered=covered,include_not_sent=True)
    if pending:
        _fail("Resolve unrelated uncertain operations before replacement: "+json.dumps(pending,sort_keys=True))
    others=rows(conn,"SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(e.config_json,'$.round_id')=? AND json_extract(j.payload,'$.kind')='policy' "
        "AND e.execution_id<>? AND e.desired_control='run' AND j.status IN ('queued','running','draining','paused','waiting')",
        (identity,parent["execution_id"]))
    if others:
        _fail("Another Policy execution still has dispatch authority in this round")
    return {"protocol":REPLACEMENT_PROTOCOL,"predecessor_execution_id":parent["execution_id"],
        "predecessor_config_sha256":parent["config_sha256"],"predecessor_control_revision":parent["control_revision"],
        "predecessor_policy_run_id":parent["command"].get("policy_run_id"),
        "successor_policy_run_id":command["policy_run_id"],"round_id":identity,
        "authorization_id":marker["authorization_id"],"authorization_sha256":marker["authorization_sha256"],
        "topic_budget":budget,"run_budget_limit_microusd":run_limit,"holds_released":False,"budget_granted":False}


def unstarted_replacement_preview(conn, request):
    from .service import RuntimeService
    if not isinstance(request,dict) or set(request)!=REPLACEMENT_REQUEST_FIELDS:
        _fail("Specify the queued predecessor, exact revision, round and replacement authorization")
    runtime=RuntimeService(conn);parent=runtime.get_execution(request["predecessor_execution_id"])
    if not parent:_fail("The queued predecessor does not exist")
    marker={**request,"protocol":REPLACEMENT_PROTOCOL,
        "predecessor_command_sha256":digest(parent["command"]),
        "topic_budget_revision":runtime.budget()["budget_revision"],
        "run_budget_limit_microusd":parent["budget"]["limit_microusd"]}
    config={k:v for k,v in parent["config"].items() if k not in {"source_selection_transition",REPLACEMENT_FIELD}}
    config.update(engineering_predecessor_execution_id=parent["execution_id"],**{REPLACEMENT_FIELD:marker})
    command=_replacement_command(parent["command"],marker)
    proof=validate_unstarted_replacement(conn,command,config,source="cli",budget_microusd=parent["budget"]["limit_microusd"])
    body={"protocol":REPLACEMENT_PROTOCOL,"request":request,"command":command,"config":config,
          "budget_microusd":parent["budget"]["limit_microusd"],"proof":proof,"model_calls_required":0,"applicable":True}
    return {**body,"preview_id":digest(body)}


def apply_unstarted_replacement(conn, proposed, *, idempotency_key, actor="user"):
    from .service import RuntimeService
    from .store import transaction
    if proposed.get("preview_id")!=digest({k:v for k,v in proposed.items() if k!="preview_id"}):
        _fail("The unstarted-replacement preview hash changed")
    runtime=RuntimeService(conn)
    request={"command":proposed["command"],"source":"cli","actor":actor,
             "budget_microusd":proposed["budget_microusd"],"config":proposed["config"]}
    with transaction(conn):
        old=runtime._command(idempotency_key,request)
        if old:
            if not old.get(REPLACEMENT_FIELD):_fail("The command did not publish an execution replacement")
            return old
        if unstarted_replacement_preview(conn,proposed["request"])!=proposed:
            _fail("The unstarted-replacement preview is stale")
        runtime.submit(proposed["command"],idempotency_key=idempotency_key,source="cli",actor=actor,
            config=proposed["config"],budget_microusd=proposed["budget_microusd"])
        return runtime._command(idempotency_key,request)


def record_unstarted_replacement(runtime, proof, successor_id, *, idempotency_key, reason):
    stopped=runtime.control(proof["predecessor_execution_id"],"stop",
        expected_control_revision=proof["predecessor_control_revision"],
        idempotency_key="unstarted-replacement-stop:"+idempotency_key,reason=reason)
    receipt={**proof,"successor_execution_id":successor_id,"successor_config_sha256":
        runtime.get_execution(successor_id)["config_sha256"],"predecessor_control":stopped}
    runtime._event("unstarted_execution_replaced",proof["predecessor_execution_id"],receipt)
    return receipt

def preview(conn, config):
    from .service import RuntimeService
    budget = RuntimeService(conn).budget()
    result = {'valid':False,'authorized_operation_ids':[],'retained_hold_microusd':0,
              'topic_budget':budget,'blocking_reasons':[],'protocol':PROTOCOL}
    try:
        covered = validated_operation_ids(conn, config)
        authorization = config.get(FIELD)
        predecessor_id = config.get('engineering_predecessor_execution_id')
        predecessor = _execution(conn, predecessor_id) if predecessor_id else None
        if predecessor_id:
            if config.get('research_route_continuation') is not None:
                from ..policy.route_continuation import validate_retention
                validate_retention(conn, config)
            elif config.get('mainline_transition') is not None:
                from ..policy.mainline_transition import validate_submission
                if not predecessor:
                    _fail('The mainline policy predecessor is missing')
                command = {**predecessor['command'], 'policy_run_id': 'policy-' + digest(config['mainline_transition'])[:16]}
                validate_submission(conn, command, config)
            elif config.get(REPLACEMENT_FIELD) is not None:
                if not predecessor:_fail('The unstarted replacement predecessor is missing')
                validate_unstarted_replacement(conn,_replacement_command(predecessor['command'],config[REPLACEMENT_FIELD]),config)
            elif config.get('source_selection_transition') is not None:
                from ..policy.research_rounds import validate_source_selection_transition, _source_transition_command
                if not predecessor:
                    _fail('The source-policy transition predecessor is missing')
                validate_source_selection_transition(conn,_source_transition_command(predecessor['command'],config),config)
            elif not predecessor or predecessor['status'] != 'failed' or predecessor['desired_control'] != 'run':
                _fail('Engineering continuation needs an inactive failed predecessor with run intent')
            owner = row(conn, 'SELECT * FROM execution_owner WHERE singleton=1') if has_table(conn, 'execution_owner') else None
            import time
            if owner and owner.get('owner_id') and owner.get('epoch') == predecessor.get('owner_epoch') and (owner.get('expires_at') or 0) > time.time():
                _fail('The predecessor still has an active owner lease')
        result.update(authorized_operation_ids=sorted(covered),
            retained_hold_microusd=sum(x['held_microusd'] for x in authorization['operations']) if authorization else 0)
        result['blocking_reasons'] = unresolved(conn, covered=covered, include_not_sent=True)
        if budget['blocked'] or (authorization is not None and budget['available_microusd'] is None) or (budget['available_microusd'] is not None and budget['available_microusd'] < 0):
            result['blocking_reasons'].append({'code':'budget_unavailable'})
        result['valid'] = not result['blocking_reasons']
    except (FrameworkError, ValueError, TypeError, KeyError) as error:
        result['blocking_reasons'] = [{'code':getattr(error,'code','retained_billing_authorization_invalid'),'message':str(error)}]
    return result


def active_config(conn):
    from .context import current_context
    context = current_context(conn)
    if context:
        execution = _execution(conn, context['execution_id'])
        return execution['config'] if execution else {}
    # Read-only availability projection uses the actual latest Policy control record.
    if has_table(conn, 'policy_runs'):
        recent = row(conn, 'SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1')
        execution = _execution(conn, recent['execution_id']) if recent else None
        if execution:
            return execution['config']
    return {}


def reject_original_request(conn, config, *, work_key, request_fingerprint, operation_id=None):
    from .operations import OperationService
    for identity in validated_operation_ids(conn, config):
        original = OperationService(conn).get(identity)
        if identity == operation_id or original['work_key'] == work_key or original['prepared']['request_fingerprint'] == request_fingerprint:
            raise FrameworkError('retained_rejection_replay_forbidden', 'The carried rejection is audit-only; never resend or repurpose its original request')


@memoized_read
def effective_execution_id(conn, origin):
    """Resolve a current descendant without rewriting the original tree config."""
    if not origin or not has_table(conn, 'execution_state'):
        return origin
    original = _execution(conn, origin)
    # Drive this lookup from executions. A jobs-first plan decodes every task's
    # potentially large payload merely to find the few execution roots.
    for item in rows(conn, "SELECT s.execution_id,s.config_json FROM execution_state s CROSS JOIN jobs j ON j.job_id=s.execution_id WHERE json_extract(j.payload,'$.kind')='policy' ORDER BY j.rowid DESC"):
        configuration = json.loads(item['config_json'])
        predecessor = (configuration.get('engineering_predecessor_execution_id')
                       or configuration.get('scientific_predecessor_execution_id'))
        if original and any(configuration.get(k) != original['config'].get(k) for k in ('research_tree','authorization_scope','mode')):
            continue
        if item['execution_id'] == origin:
            return origin
        if predecessor:
            try:
                if origin in ancestor_ids(conn, predecessor):
                    return item['execution_id']
            except FrameworkError:
                continue
    return origin


def observation(conn, config):
    if config.get(FIELD) is None:
        return None
    covered = validated_operation_ids(conn, config)
    authorization = config[FIELD]
    return {'protocol': PROTOCOL, 'authorization_id': authorization['authorization_id'],
            'authorization_sha256': authorization['authorization_sha256'],
            'operations': [{'operation_id': x['operation_id'], 'attempt_number': x['attempt_number'],
                            'origin_execution_id': x['origin_execution_id'], 'held_microusd': x['held_microusd']}
                           for x in authorization['operations']],
            'authorized_operation_ids': sorted(covered),
            'retained_hold_microusd': sum(x['held_microusd'] for x in authorization['operations']),
            'liability_does_not_block_new_research': True, 'billing_status': 'billing_unknown',
            'holds_released': False, 'original_request_replay_allowed': False,
            'future_unknown_operations_authorized': False,
            'guidance': 'The user authorized retaining these exact captured-rejection liabilities within the Topic budget, including separately receipted explicit grants. This liability authorization does not itself grant funds. Do not resend the rejected requests, treat their responses as scientific output, or release their holds. Other uncertain operations keep their original recovery gates.'}
