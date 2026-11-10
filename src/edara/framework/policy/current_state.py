"""One current Plan/task projection; historical reasons never become new findings."""
from __future__ import annotations

from copy import deepcopy
import json

from ..execution.store import digest, has_table, row

PROJECTION = 'current-task/v1'


def _reference(value, kind, identity):
    return {'kind':kind, 'identity':identity, 'content_sha256':digest(value),
            'detail_ref':{'action':'inspect', 'target':identity}, 'applicability':'historical'}


def _focus_origin(conn, focus):
    result = _reference(focus, 'focus_origin', focus.get('version_id'))
    result.update(source_status='unknown', source_step_id=None, source_target_version=None)
    if conn is None or not has_table(conn, 'policy_science_commands') or not has_table(conn, 'jobs'): return result
    receipt = row(conn, "SELECT idempotency_key,result_json FROM policy_science_commands "
        "WHERE idempotency_key LIKE '%:focus' AND json_extract(result_json,'$.revision')=? "
        "AND json_extract(result_json,'$.version_id')=? ORDER BY rowid DESC LIMIT 1", (focus.get('revision'),focus.get('version_id')))
    if not receipt: return result
    value = json.loads(receipt['result_json'])
    if value.get('reason') != focus.get('reason'): return result
    job_id = receipt['idempotency_key'][:-len(':focus')]
    job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (job_id,))
    if not job: return result
    payload = json.loads(job['payload']); decision = payload.get('decision') or {}
    result.update(source_status='verified_receipt', source_job_id=job_id, source_step_id=payload.get('step_id'),
                  source_target_version=decision.get('target_version'), source_receipt=receipt['idempotency_key'],
                  detail_ref={'action':'inspect','target':job_id})
    return result


def _dependencies(observation, target_version):
    current = observation.get('current_task') or {}
    if current.get('plan_version_id') == target_version:
        return {target_version, *current.get('dependency_version_ids', [])}
    versions = {v['version_id']:v for v in observation.get('research', {}).get('artifacts', [])}
    seen, queue = set(), [target_version]
    while queue:
        identity = queue.pop()
        if not identity or identity in seen: continue
        seen.add(identity)
        queue.extend(d['version_id'] for d in versions.get(identity, {}).get('dependencies', []))
    return seen


def scoped_pending(observation, *, target_version, execution_id=None):
    """Only proven-unrelated technical work is removed; financial state is untouched."""
    dependencies = _dependencies(observation, target_version)
    task = observation.get('current_task') or {}
    related_jobs = set(task.get('related_job_ids', [])) if task.get('plan_version_id') == target_version else set()
    result = {'output_pending':[], 'technical_pending':[], 'historical_pending':[]}
    for name in ('output_pending', 'technical_pending'):
        for item in observation.get(name, []):
            decision = item.get('decision') or {}
            target = item.get('version_id') or item.get('plan_version_id') or decision.get('target_version')
            owner = item.get('execution_id') or item.get('origin_execution_id')
            unrelated = bool(target and target not in dependencies)
            if not target and owner and execution_id and owner != execution_id:
                unrelated = True
            if related_jobs & {item.get('job_id'), item.get('action_job_id'), item.get('origin_job_id')}:
                unrelated = False  # A published head may still await its original consumer receipt.
            # Unknown/pending money remains enforced by R2 even for unrelated work.
            result['historical_pending' if unrelated else name].append(deepcopy(item))
    return result


def _plan(conn, observation):
    artifacts = observation.get('research', {}).get('artifacts', [])
    plans = [v for v in artifacts if v.get('kind') == 'experiment_plan']
    mandate = observation.get('mandate') or {}
    seed = mandate.get('preparation_plan_version_id')
    if seed and conn is not None and has_table(conn, 'research_versions'):
        original = row(conn, 'SELECT artifact_id FROM research_versions WHERE version_id=?', (seed,))
        if original: plans = [p for p in plans if p.get('artifact_id') == original['artifact_id']]
    if not seed and mandate.get('target_stage') != 'experiment_plan': return None
    if len(plans) != 1: return None
    selected = deepcopy(plans[0])
    tree = observation.get('research_tree') or {}
    if (tree.get('enabled') and tree.get('authorization_scope') == mandate.get('authorization_scope')
            and mandate.get('authorization_scope') in {'research_plan', 'research_preparation'}
            and set(mandate.get('allowed_artifact_kinds', [])) & {'idea', 'method', 'proposal'}
            and selected.get('eligibility', {}).get('qualification') == 'stale'):
        # A superseded or unqualified upstream dependency makes this Plan a
        # historical work object, not a scope filter for current research.
        # Only fresh observations enter here; frozen packets keep wire_view.
        return None
    if conn is not None:
        from ..research.service import ResearchService
        saved = ResearchService(conn).get_version(selected['version_id'])
        if saved: selected = {**saved, **selected, 'requirements':saved['requirements'], 'payload':saved['payload']}
    return selected


def current_review_items(conn, plan):
    """Read only this exact completed bundle, never rebuild the whole observation."""
    qualification = plan.get('eligibility', {})
    bundle_id = qualification.get('review_bundle_id')
    if conn is None or not bundle_id or not qualification.get('review_completed'): return {}
    from ..research.reviews import get_bundle, evaluate_bundle
    bundle = get_bundle(conn, bundle_id)
    if not bundle or bundle['binding']['version_id'] != plan['version_id']:
        return {}
    return evaluate_bundle(conn, bundle_id).get('items', {})


def _requirement_states(plan, review_items=None):
    """Aggregate exact current part judgments without pretending readiness is complete."""
    from ..research.obligations import plan_requirements
    from ..research.models import TRANSITIONS
    projected = plan_requirements(plan)
    qualification = plan.get('eligibility', {})
    review_items = review_items or {}
    judgments = {x['criterion'].removeprefix('requirement:'):x.get('status')
                 for x in qualification.get('requirement_applicability', []) if x.get('criterion', '').startswith('requirement:')}
    result = {}
    parts = [*projected['design_requirements'], *projected['readiness_requirements']]
    order = list(TRANSITIONS.values()); deadline = order.index('plan_to_execution')
    blocking = qualification.get('blocking_reasons', [])
    for original in plan.get('requirements', []):
        identity = original['requirement_id']
        children = [p for p in parts if p.get('original_requirement_id', p['requirement_id']) == identity]
        design = [p for p in children if p.get('verification_stage') not in {'preparation','execution'}]
        statuses = [judgments.get(p['requirement_id']) for p in design]
        state = ('not_applicable' if not design else 'satisfied' if statuses and all(s == 'satisfied' for s in statuses)
                 else 'open' if any(s == 'open' for s in statuses) else
                 'awaiting_review' if not qualification.get('review_completed') else 'not_in_current_review')
        future = order.index(original['required_by']) > deadline
        if future: state = 'not_due'
        result[identity] = {'original_requirement_id':identity, 'source_ref':original.get('source_ref'),
            'text':original['text'], 'required_by':original['required_by'], 'design_status':state,
            'design_parts':[{'requirement_id':p['requirement_id'], 'status':judgments.get(p['requirement_id'], 'not_in_current_review'),
                             'source_version':plan['version_id'], 'source_review':qualification.get('review_bundle_id'),
                             'criterion':'requirement:' + p['requirement_id'],
                             'blocking_current':'requirement:' + p['requirement_id'] in blocking,
                             'votes':deepcopy([vote for vote in review_items.get('requirement:' + p['requirement_id'], {}).get('votes', [])
                                               if vote.get('verdict') != 'pass'])}
                            for p in design],
            'preparation_status':'pending' if any(p.get('verification_stage') == 'preparation' for p in children) else 'not_applicable',
            'execution_status':'pending_authorization' if any(p.get('verification_stage') == 'execution' for p in children) else 'not_applicable',
            'unclassified':any(p.get('verification_stage') is None for p in children),
            'review_bundle_id':qualification.get('review_bundle_id'), 'target_version':plan['version_id']}
        result[identity]['blocking_current'] = not future and any('requirement:' + p['requirement_id'] in blocking for p in design)
    for requirement in qualification.get('carried_limits', []):
        identity = requirement['requirement_id']
        if identity in result: continue
        result[identity] = {'original_requirement_id':identity, 'source_ref':requirement.get('source_ref'),
            'text':requirement['text'], 'required_by':requirement['required_by'], 'design_status':'not_due',
            'design_parts':[], 'blocking_current':False,
            'preparation_status':'pending' if requirement.get('verification_stage')=='preparation' else 'not_applicable',
            'execution_status':'pending_authorization' if requirement.get('verification_stage')=='execution' else 'not_applicable',
            'unclassified':requirement.get('verification_stage') is None,
            'review_bundle_id':qualification.get('review_bundle_id'), 'target_version':plan['version_id']}
    return result


def _project_requirement(problem, requirements, plan_id):
    """Map original/part IDs while preserving each exact subfinding and its votes."""
    value = deepcopy(problem)
    criterion = value.get('criterion', '')
    identity = criterion.removeprefix('requirement:') if criterion.startswith('requirement:') else None
    state = requirements.get(identity)
    selected = None
    if state is None and identity:
        for candidate in requirements.values():
            selected = [part for part in candidate['design_parts'] if part['requirement_id'] == identity]
            if selected:
                state = candidate
                break
    if state is None: return value
    parts = state['design_parts'] if selected is None else selected
    status = state['design_status'] if selected is None else parts[0]['status']
    blocking = state['blocking_current'] if selected is None else parts[0]['blocking_current']
    value['requirement_state'] = deepcopy(state)
    value['feedback'] = [{'source_version':plan_id, 'target_version':plan_id,
        'source_review':part['source_review'], 'criterion':part['criterion'],
        'original_requirement_id':state['original_requirement_id'],
        'passed':part['status']=='satisfied', 'blocking_current':part['blocking_current'],
        'votes':deepcopy(part['votes'])} for part in parts]
    value['blocking_current'] = blocking
    value['applicability'] = ('current_blocker' if blocking else 'advisory' if status=='open'
                             else 'design_resolved' if status in {'satisfied','not_applicable'} else status)
    value['status'] = 'resolved' if value['applicability']=='design_resolved' else status
    if not blocking: value['required_action'] = None
    return value


def author_feedback(plan, problems, *, review_items=None):
    """Pure current-author input, sharing the task view's exact requirement mapping."""
    from .review_feedback import current_packet
    states = _requirement_states(plan, review_items)
    projected = [_project_requirement(p, states, plan['version_id']) for p in problems]
    for value in projected:
        if value.get('family_id')=='topic' and value.get('criterion','').startswith('rq:'):
            value.update(applicability='historical', required_action=None)
    result = current_packet(projected)
    referenced = {p.get('criterion','').removeprefix('requirement:') for p in problems
                  if p.get('criterion','').startswith('requirement:')}
    result['requirement_states'] = [s for identity,s in states.items() if identity in referenced
                                   or any(p['requirement_id'] in referenced for p in s['design_parts'])]
    return result


def problem_ids_for_criteria(observation, criteria, *, target_version):
    """Resolve current derived criteria to existing problem identities for dispatch."""
    task = observation.get('current_task') or {}
    problems = task.get('current_findings', []) if task.get('plan_version_id') == target_version else observation.get('problems', [])
    result = []
    for problem in problems:
        if not problem.get('blocking_current'): continue
        feedback = problem.get('feedback', [])
        current = [f for f in feedback if (f.get('target_version') or f.get('source_version')) == target_version]
        if feedback and not current: continue
        if problem.get('criterion') in criteria or any(f.get('criterion') in criteria for f in current):
            if problem['problem_id'] not in result: result.append(problem['problem_id'])
    return result


def enrich(conn, observation, *, execution_id=None, include_reopen_candidates=True):
    """Read-model addition for current snapshots, never called on old frozen replay."""
    result = deepcopy(observation)
    plan = _plan(conn, result)
    if plan is None: return result
    # Recovery CAS keeps the immutable focus fact; the model/UI use its locator.
    result['binding_focus'] = deepcopy(result.get('binding_focus', result.get('focus')))
    if execution_id is None:
        from ..execution.context import current_context
        context = current_context(conn) if conn is not None else None
        execution_id = (context or {}).get('execution_id')
    if execution_id is None:
        active = [e['execution_id'] for e in result.get('runtime', {}).get('executions', [])
                  if e.get('status') in {'queued','running','waiting','paused','draining'}]
        if len(active) == 1: execution_id = active[0]
    if conn is not None and execution_id and has_table(conn, 'execution_state'):
        from ..experiments.responsibility import enabled, design_tasks, POLICY, GUIDANCE
        if enabled(conn, execution_id):
            result['preparation_responsibility'] = POLICY
            result['preparation_guidance'] = GUIDANCE
            from ..experiments.tasks import active_view, PROTOCOL as TASK_PROTOCOL
            result['preparation_task_runtime'] = TASK_PROTOCOL
            if 'preparation_tasks' not in result:
                result['preparation_tasks'] = [t for t in active_view(conn) if t.get('execution_id') == execution_id]
            result['preparation_design_tasks'] = design_tasks(conn, plan['version_id'], execution_id=execution_id)
    if (result.get('focus') or {}).get('reason'):
        result['focus_history_reference'] = _focus_origin(conn, result['focus'])
    dependencies = set(); queue = [d['version_id'] for d in plan.get('dependencies', [])]
    versions = {v['version_id']:v for v in result.get('research', {}).get('artifacts', [])}
    while queue:
        identity = queue.pop()
        if identity in dependencies: continue
        dependencies.add(identity)
        value = versions.get(identity)
        if conn is not None and (value is None or not value.get('job_id')):
            from ..research.service import ResearchService
            value = ResearchService(conn).get_version(identity)
        if value is not None: versions[identity] = value
        queue.extend(d['version_id'] for d in (value or {}).get('dependencies', []))
    requirements = _requirement_states(plan, current_review_items(conn, plan))
    related_jobs = set()
    origins = [plan.get('job_id'), *(versions.get(identity, {}).get('job_id') for identity in dependencies)]
    for origin in origins:
        while origin and origin not in related_jobs:
            related_jobs.add(origin)
            job = row(conn, 'SELECT parent_job_id FROM jobs WHERE job_id=?', (origin,)) if conn is not None and has_table(conn, 'jobs') else None
            origin = job.get('parent_job_id') if job else None
    result['current_task'] = {'projection':PROJECTION, 'execution_id':execution_id,
        'plan_version_id':plan['version_id'], 'artifact_id':plan['artifact_id'],
        'dependency_version_ids':sorted(dependencies), 'qualification':deepcopy(plan.get('eligibility', {})),
        'related_job_ids':sorted(related_jobs),
        'requirements':list(requirements.values()),
        'preparation_tasks':[deepcopy(t) for t in result.get('preparation_tasks', [])
            if t.get('plan_version_id') == plan['version_id'] and (not execution_id or t.get('execution_id') == execution_id)]}
    result['projection'] = PROJECTION
    pending = scoped_pending(result, target_version=plan['version_id'], execution_id=execution_id)
    result.update({k:pending[k] for k in ('output_pending','technical_pending')})
    result['historical_pending'] = [_reference(p, 'technical_history', p.get('operation_id') or p.get('version_id') or p.get('step_id')
                                              or p.get('execution_id') or p.get('origin_execution_id'))
                                    for p in pending['historical_pending']]
    result['current_task']['output_pending'] = deepcopy(pending['output_pending'])
    result['current_task']['technical_pending'] = deepcopy(pending['technical_pending'])
    if conn is not None and include_reopen_candidates:
        from .reopening import candidates
        result['plan_reopen_candidates'] = candidates(conn, plan['version_id'], execution_id=execution_id)
    if conn is not None:
        from ..research.repair_routing import current_summary
        result['plan_repair_routing'] = current_summary(
            conn, plan, execution_id=execution_id)
    # Business validators still have the original identity catalogue. The UI's
    # current_task and every new model packet use the same current interpretation.
    current = wire_view(result)
    result['current_task'] = current['current_task']
    result['focus'] = current['focus']
    result['historical_context'] = current['historical_context']
    return result


def wire_view(observation):
    """One new wire projection for focus, old goals, stale tasks and history prose."""
    result = deepcopy(observation)
    result.pop('binding_focus', None)
    task = result.get('current_task')
    if not task: return result
    plan_id = task['plan_version_id']; scope = {plan_id, *task['dependency_version_ids']}
    requirements = {r['original_requirement_id']:r for r in task['requirements']}
    history = deepcopy(result.get('historical_context', []))
    focus = result.get('focus') or {}
    if focus.get('reason'):
        history.append(result.pop('focus_history_reference', _focus_origin(None, focus)))
    result['focus'] = {'version_id':plan_id, 'revision':focus.get('revision'), 'meaning':'current_work_object'}
    goals, problems = deepcopy(result.get('research_goals', task.get('research_goals', []))), []
    for original in result.get('problems', []):
        problem = deepcopy(original)
        if problem.get('family_id') == 'topic' and problem.get('criterion', '').startswith('rq:'):
            topic = (result.get('research') or {}).get('topic_contract') or {}
            questions = {q['rq_id']:q for q in (topic.get('payload') or {}).get('questions', [])}
            rq = problem.get('rq_id') or problem['criterion'].split(':',1)[1]
            if questions and rq not in questions:
                history.append(_reference(original, 'retired_research_goal', problem['problem_id']))
                continue
            goal = {k:problem[k] for k in ('problem_id','rq_id','question','source_contract_version') if k in problem}
            if rq in questions:
                goal.update(question=questions[rq]['question'],source_contract_version=topic.get('version_id'))
            goals.append(goal | {'kind':'research_goal', 'design_defect':False})
            continue
        criterion = problem.get('criterion', '')
        identity = criterion.removeprefix('requirement:') if criterion.startswith('requirement:') else None
        problem = _project_requirement(problem, requirements, plan_id)
        linked = {f.get('target_version') for f in problem.get('feedback', [])}
        background = (problem.get('family_id') == 'topic' or bool(linked and not linked & scope)
                      or problem.get('stage') not in {None, 'experiment_plan'})
        if background or problem.get('applicability') in {'resolved','historical','design_resolved'} or problem.get('status')=='resolved':
            history.append(_reference(original, 'problem_history', problem['problem_id']))
        else:
            problems.append(problem)
    goals = list({g['problem_id']:g for g in goals}.values())
    result['research_goals'] = goals
    result['problems'] = problems
    result['research_blockers'] = [p for p in result.get('research_blockers', []) if not p.get('version_id') or p['version_id'] in scope]
    tasks = []
    for original in result.get('preparation_tasks', []):
        if original.get('plan_version_id') == plan_id and original.get('effective_state') != 'superseded':
            tasks.append(original)
        else:
            history.append(_reference(original, 'preparation_history', original['task_id']))
    result['preparation_tasks'] = tasks
    result['preparation_design_tasks'] = [p for p in result.get('preparation_design_tasks', []) if p.get('plan_version_id') == plan_id]
    for artifact in result.get('research', {}).get('artifacts', []):
        payload = artifact.get('payload') or {}
        if payload.get('design_contract') == 'plan-design/v2' and payload.get('requirement_interpretations'):
            legacy = payload.pop('requirement_interpretations')
            history.append(_reference({'version_id':artifact['version_id'],'legacy_interpretations':legacy},
                                      'legacy_requirement_interpretations', artifact['version_id']))
    for key, identity in [('outcomes','step_id'), ('recent_steps','step_id'), ('strategy_windows','window_id')]:
        cleaned = []
        for original in result.get(key, []):
            value = {k:deepcopy(original[k]) for k in (identity,'step','action','status','family_id','closed','closure_reason',
                'completed_checked_rounds','no_progress_streak') if k in original}
            ref = original.get(identity) or (original.get('material_changes') or {}).get('version_id')
            value.update(history_scope='original_record', content_sha256=digest(original))
            if ref: value['detail_ref'] = {'action':'inspect','target':ref}
            cleaned.append(value)
        result[key] = cleaned
    result['historical_context'] = list({digest(item):item for item in history}.values())
    result['feedback_projection'] = PROJECTION
    if 'plan_repair_routing' in observation:
        result['plan_repair_routing'] = deepcopy(observation['plan_repair_routing'])
    task['current_findings'] = deepcopy(problems)
    task['research_goals'] = deepcopy(goals)
    task['preparation_tasks'] = deepcopy(tasks)
    return result
