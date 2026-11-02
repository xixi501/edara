"""System-owned preparation routing over existing R2 and research records."""
from __future__ import annotations

import json
from typing import Literal
from pydantic import Field, model_validator
from ..domain.contracts import Contract, FrameworkError
from ..execution.context import current_context
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService
from ..execution.store import digest, has_table, row, rows, transaction, now
from .catalog import ResourceNeed, match_requirements

POLICY = 'system-preparation/v1'
COMMAND = 'preparation_responsibility_adoption'
RESEARCH_PREPARATION = 'research_preparation'
RESEARCH_PLAN = 'research_plan'
GUIDANCE = ('The user supplies external model APIs, compute hosts/devices and access permissions, not research artifacts. '
    'Designer must propose and justify missing scientific parameters using the actual resource catalogue, then obtain independent Review. '
    'Implementation must acquire or generate materials, implement code, build the environment and run synthetic checks within preparation authority. '
    'Do not invent resources, evidence, approvals or test results. Choosing and validating a prospective design is not inventing empirical facts. '
    'Formal experiment authorization is a later release condition, never a prerequisite for preparation. '
    'Earlier delegated text that assigns preparation deliverables to the user is retained as provenance and superseded by this responsibility policy.')


class DesignTask(Contract):
    question: str = Field(min_length=3)
    required_outputs: tuple[str, ...] = Field(min_length=1)


class ExternalResource(ResourceNeed):
    kind: Literal['model', 'compute']


class ExternalRequest(Contract):
    capability: Literal['model_api', 'compute_host', 'access_permission']
    blocking_action: Literal['model_binding', 'fetch_file', 'fetch_repository', 'probe_environment',
                             'resolve_dependencies', 'prepare_environment', 'run_preflight', 'verify_implementation']
    resource: ExternalResource

    @model_validator(mode='after')
    def external_only(self):
        if self.resource.kind not in {'model', 'compute'}:
            raise ValueError('Only model/compute access capabilities are external resources; design, materials and results are system work')
        if self.capability == 'model_api' and self.resource.kind != 'model':
            raise ValueError('A model API requires model capability')
        if self.capability == 'compute_host' and self.resource.kind != 'compute':
            raise ValueError('A compute host requires compute capability')
        if self.capability == 'access_permission' and not self.resource.candidate_ids:
            raise ValueError('Access permission must identify an actual registered resource')
        return self


def deny_plan_execution(conn, *, config=None, job_id=None):
    """Reject experimental side effects under any participating frozen Plan scope."""
    configs = [config] if config is not None else []
    context = current_context(conn) or {}
    identities = {context.get('execution_id')} - {None}
    if job_id and has_table(conn, 'jobs'):
        job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))
        if job and job.get('execution_id'):
            identities.add(job['execution_id'])
    if has_table(conn, 'execution_state'):
        for identity in identities:
            execution = row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (identity,))
            if execution:
                configs.append(json.loads(execution['config_json']))
    if any(value.get('authorization_scope') == RESEARCH_PLAN for value in configs):
        raise FrameworkError('research_plan_only',
            'Research Plan authority ends at independent Plan Review; implementation, preparation and experiment execution are not authorized')


def adopted(conn, execution_id):
    if not execution_id or not has_table(conn, 'execution_commands'):
        return None
    item = row(conn, 'SELECT result_json FROM execution_commands WHERE kind=? AND execution_id=? ORDER BY rowid DESC LIMIT 1',
               (COMMAND, execution_id))
    return json.loads(item['result_json']) if item else None


@scoped_read
def preparation_authorized(conn, config, *, plan_version_id=None, mandate_version=None, readiness_replay=False):
    """The DFS grant reaches only its exact independently qualified active Plan."""
    if config.get('authorization_scope') == 'preparation':
        return True  # Historical scope keeps its original Plan-lineage checks.
    tree_config = config.get('research_tree') or {}
    if (config.get('authorization_scope') != RESEARCH_PREPARATION
            or tree_config != {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'}):
        return False
    from ..policy.science import PolicyScienceService
    from ..policy import research_tree
    from ..research.service import ResearchService
    mandate = PolicyScienceService(conn).mandate() or {}
    identity = mandate.get('preparation_plan_version_id')
    if (not mandate.get('active') or mandate.get('authorization_scope') != RESEARCH_PREPARATION
            or not identity or plan_version_id is not None and identity != plan_version_id
            or mandate_version is not None and mandate.get('mandate_version') != mandate_version
            or 'implement_experiment' not in mandate.get('allowed_actions', [])
            or 'execute_experiment' in mandate.get('allowed_actions', [])):
        return False
    if not research_tree.enabled(conn):
        return False
    state = research_tree.view(conn)
    replay = (readiness_replay and state.get('status') == 'preparation_ready'
              and state.get('final_version_id') == identity)
    if (state.get('status') != 'active' and not replay
            or identity not in state.get('active_version_ids', [])):
        return False
    research = ResearchService(conn)
    plan = research.get_version(identity)
    return bool(plan and plan['kind'] == 'experiment_plan' and not research._version_issues(plan)
                and research.eligibility(identity)['qualification'] == 'eligible')


@scoped_read
def enabled(conn, execution_id=None):
    context = current_context(conn) or {}
    identity = execution_id or context.get('execution_id')
    if not identity:
        return False
    execution = row(conn, 'SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?', (identity,))
    config = json.loads(execution['config_json']) if execution else {}
    if not execution or not preparation_authorized(conn, config):
        return False
    receipt = adopted(conn, identity)
    if receipt and receipt['config_sha256'] != execution['config_sha256']:
        raise FrameworkError('preparation_policy_binding_changed', 'Adopted responsibility policy lost its frozen execution binding')
    return config.get('preparation', {}).get('responsibility_policy') == POLICY or bool(receipt)


def design_tasks(conn, plan_version_id=None, *, execution_id=None):
    if not has_table(conn, 'experiment_preparation_steps'):
        return []
    identity = execution_id or (current_context(conn) or {}).get('execution_id')
    if not identity:
        return []
    values = [json.loads(r['payload_json'])['outcome'] for r in rows(conn,
        "SELECT p.payload_json FROM experiment_preparation_steps p JOIN jobs j ON j.job_id=p.job_id "
        "WHERE j.execution_id=? AND json_extract(p.payload_json,'$.outcome.status')='needs_design' ORDER BY p.rowid", (identity,))]
    resolved={v['source_job_id'] for v in rows(conn,"SELECT json_extract(payload_json,'$.source_job_id') source_job_id FROM experiment_design_resolutions")} if has_table(conn,'experiment_design_resolutions') else set()
    return [v for v in values if v.get('source_job_id') not in resolved and (plan_version_id is None or v.get('plan_version_id') == plan_version_id)]


def external_gaps(requests, catalog):
    parsed = [ExternalRequest.model_validate(r) for r in requests]
    needs = [r.resource.model_dump(mode='json') for r in parsed]
    matched = match_requirements(needs, catalog)
    if matched['satisfied'] or len(matched['remaining']) != len(needs):
        raise FrameworkError('preparation_resource_already_available', 'Request only independently verified missing capabilities; use the available catalogue first')
    for request in parsed:
        if request.capability == 'access_permission':
            found = [r for r in catalog['entries'] if r['id'] in request.resource.candidate_ids]
            if not found or any(r.get('credential', {}).get('configured') is not False for r in found):
                raise FrameworkError('preparation_access_unverified', 'A missing credential reference is required; do not infer inaccessible resources from absent outputs')
    return needs, matched


def adoption_preview(conn, execution_id, request_id):
    """Read-only admission to a new preparation step, never reinterpret old raw."""
    from ..execution.correction import consumed_output_receipt
    from ..execution.operations import OperationService
    from ..policy.science import PolicyScienceService
    from ..research.service import ResearchService
    rt = RuntimeService(conn)
    execution = rt.get_execution(execution_id)
    def require(value, message):
        if not value: raise FrameworkError('preparation_adoption_blocked', message)
    require(execution and execution['status'] in {'waiting', 'paused'} and execution['desired_control'] != 'stop', 'The original task must be inactive and waiting')
    require(current_context(conn) is None, 'Policy adoption is an explicit human command')
    rt.assert_quiescent()
    require(not (execution.get('worker') or {}).get('lease_valid'), 'The prior owner must be released')
    require(execution['config'].get('authorization_scope') == 'preparation', 'Preparation authority is required')
    require(not adopted(conn, execution_id), 'This execution already adopted the policy')
    record = row(conn, 'SELECT data_json FROM policy_science_requests WHERE request_id=?', (request_id,))
    require(record and not row(conn, 'SELECT 1 FROM policy_science_responses WHERE request_id=?', (request_id,)), 'The original unanswered request is required')
    request = json.loads(record['data_json'])
    require(request.get('status') == 'needs_resources', 'Only a pending resource classification may be reassessed')
    job = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (request.get('job_id'),))
    require(job and job['execution_id'] == execution_id, 'The original preparation step must own this request')
    packet = json.loads(job['payload']).get('packet', {})
    require(packet.get('protocol') == 'experiment-preparation/v1' and not packet.get('responsibility_policy'), 'Only a frozen legacy preparation packet may be adopted')
    calls = rows(conn, 'SELECT o.operation_id,o.job_id FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id '
                 'WHERE o.execution_id=? AND j.parent_job_id=?', (execution_id, job['job_id']))
    require(len(calls) == 1, 'The original author operation must be unambiguous')
    op = OperationService(conn).get(calls[0]['operation_id'])
    proof = consumed_output_receipt(conn, op['operation_id'], job_id=calls[0]['job_id'])
    require(proof['result'].get('action') == 'needs_resources' and proof['result'].get('requirements') == request.get('requirements'),
            'Keep the exact original response and requirement list')
    mandate = PolicyScienceService(conn).mandate()
    require(mandate and mandate['mandate_version'] == request.get('expected_mandate_version') and mandate.get('active'), 'The original mandate must remain active')
    research = ResearchService(conn); plan = research.get_version(request.get('plan_version_id'))
    require(plan and not research._version_issues(plan) and research.eligibility(plan['version_id'])['qualification'] == 'eligible', 'The exact reviewed Plan must remain current')
    budgets = {'topic':rt.budget(),'execution':execution['budget']}
    require(all(b['outstanding_hold_microusd'] == 0 and not b['blocked'] and b['available_microusd'] > 0 for b in budgets.values()), 'Resolve liabilities or exhausted budgets before adoption')
    step = row(conn, "SELECT s.step_id,s.decision_json,s.result_json,s.action_job_id FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id "
                "WHERE r.execution_id=? AND s.status='resource_waiting' ORDER BY s.step DESC LIMIT 1", (execution_id,))
    require(step and json.loads(step['result_json']).get('request_id') == request_id, 'The waiting Policy delegation must bind the original request')
    value = {'policy':POLICY,'execution_id':execution_id,'request_id':request_id,'step_id':step['step_id'],
        'config_sha256':execution['config_sha256'],'control_revision':execution['control_revision'],
        'original_request_sha256':digest(request),'original_packet_sha256':digest(packet),
        'original_operation_id':op['operation_id'],'raw_hash':op['raw']['raw_hash'],'decision_sha256':digest(json.loads(step['decision_json'])),
        'plan_version_id':plan['version_id'],'plan_content_hash':plan['content_hash'],'mandate_version':mandate['mandate_version'],
        'budgets':budgets,'old_classification_preserved':True,'resource_fulfillment_claimed':False,
        'next_action':'system_reassessment_with_new_packet','worker_started':False}
    return {**value,'preview_id':digest(value),'applicable':True}


def adopt(conn, execution_id, request_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user'):
    from ..policy.science import PolicyScienceService
    if not reason.strip(): raise FrameworkError('preparation_adoption_reason', 'Record the explicit user policy change')
    rt = RuntimeService(conn)
    command = dict(execution_id=execution_id,request_id=request_id,expected_preview_id=expected_preview_id,
                   expected_control_revision=expected_control_revision,reason=reason,actor=actor,policy=POLICY)
    with transaction(conn):
        old = rt._command(idempotency_key, command)
        if old: return old
        value = adoption_preview(conn, execution_id, request_id)
        if value['preview_id'] != expected_preview_id or value['control_revision'] != expected_control_revision:
            raise FrameworkError('conflict', 'Preparation adoption preview changed')
        answer = PolicyScienceService(conn).respond(request_id,expected_mandate_version=value['mandate_version'],
            idempotency_key=idempotency_key+':disposition',actor=actor,
            answer={'resolution':'system_preparation','policy':POLICY,'reason':reason,'resources_provided':False})
        receipt = {**value,'status':'adopted_paused','response_id':answer['response_id'],
                   'control_revision':expected_control_revision+1,'original_control_revision':expected_control_revision}
        rt._receipt(idempotency_key,command,COMMAND,execution_id,receipt)
        conn.execute("UPDATE execution_state SET desired_control='pause',control_revision=?,acknowledged_revision=? WHERE execution_id=?",
                     (receipt['control_revision'],receipt['control_revision'],execution_id))
        conn.execute("UPDATE jobs SET status='paused' WHERE job_id=?",(execution_id,))
        conn.execute('INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)',
                     (execution_id,receipt['control_revision'],'preparation_responsibility',reason,now()))
        return receipt
