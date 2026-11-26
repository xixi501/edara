"""Current workbench reads over R1/R2; no historical Policy packet construction."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from urllib.parse import quote

from ..domain.contracts import FrameworkError
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService
from ..execution.store import digest, has_table, row, rows
from ..research.service import ResearchService


HISTORY = {
    'families': ('policy_science_families', 'family_id', None),
    'admissions': ('policy_science_admissions', 'admission_id', 'data_json'),
    'outcomes': ('policy_science_outcomes', 'step_id', 'data_json'),
    'strategy_windows': ('policy_science_windows', 'window_id', 'data_json'),
    'conclusions': ('policy_science_conclusions', 'conclusion_id', 'data_json'),
    'executions': ('execution_state', 'execution_id', None),
    'versions': ('research_versions', 'version_id', 'payload_json'),
    'decisions': ('policy_steps', 'step_id', None),
    'operations': ('execution_operations', 'operation_id', None),
    'calls': ('calls', 'call_id', None),
}


def prefix(conn):
    from .server import _run_id
    database = next((item[2] for item in conn.execute('PRAGMA database_list') if item[1] == 'main'), '')
    return '/api/runs/' + _run_id(Path(database).parent)


def history_link(base, collection, identity):
    encoded = quote(str(identity), safe='')
    route = {'families': '/families/'+encoded+'/progress', 'executions': '/executions/'+encoded,
             'versions': '/versions/'+encoded, 'decisions': '/policy/decisions/'+encoded,
             'operations':'/operations/'+encoded}.get(collection)
    return base + (route or '/workbench-history/'+collection+'/'+encoded)


def _history_scope(conn, collection, alias=''):
    # Scope metadata by its original R1/R2 identity, without loading saved bodies.
    from ..policy import research_rounds
    if research_rounds.active_id(conn) is None:
        return '', ()
    identity = research_rounds.scope_id(conn)
    alias = alias or HISTORY[collection][0]+'.'
    def execution(field):
        return "(SELECT json_extract(e.config_json,'$.round_id') FROM execution_state e WHERE e.execution_id="+field+") IS ?"
    def job(field):
        return "(SELECT json_extract(e.config_json,'$.round_id') FROM jobs j LEFT JOIN execution_state e ON e.execution_id=j.execution_id WHERE j.job_id="+field+") IS ?"
    if collection == 'versions':
        condition = "json_extract("+alias+"provenance_json,'$.round_id') IS ?"
    elif collection == 'executions':
        condition = "json_extract("+alias+"config_json,'$.round_id') IS ?"
    elif collection == 'operations':
        condition = execution(alias+'execution_id')
    elif collection in {'calls','admissions'}:
        condition = job(alias+'job_id')
    elif collection == 'decisions':
        condition = "(SELECT json_extract(e.config_json,'$.round_id') FROM policy_runs p LEFT JOIN execution_state e ON e.execution_id=p.execution_id WHERE p.policy_run_id="+alias+"policy_run_id) IS ?"
    elif collection == 'families':
        condition = "(SELECT json_extract(v.provenance_json,'$.round_id') FROM research_versions v WHERE v.version_id="+alias+"origin_version_id) IS ?"
    elif collection == 'outcomes':
        condition = "(SELECT json_extract(e.config_json,'$.round_id') FROM policy_science_admissions a JOIN jobs j ON j.job_id=a.job_id LEFT JOIN execution_state e ON e.execution_id=j.execution_id WHERE a.admission_id="+alias+"admission_id) IS ?"
    else:
        condition = "json_extract("+alias+"data_json,'$.round_id') IS ?"
    return ' WHERE '+condition, (identity,)


def _history_total(conn, collection):
    table = HISTORY[collection][0]
    where, parameters = _history_scope(conn, collection)
    return conn.execute('SELECT COUNT(*) FROM '+table+where, parameters).fetchone()[0] if has_table(conn, table) else 0


def history_index(conn):
    base = prefix(conn)
    return {'projection': 'history-index/v1', 'collections': [
        {'collection': name, 'total': _history_total(conn, name),
         'url': base+'/workbench-history?collection='+name+'&cursor=0&limit=20'}
        for name, (table, _, _) in HISTORY.items()],
        'full_view_url': base+'/workbench-state?view=full', 'experiment_url': base+'/experiment-state',
        'tree_url': base+'/research-tree', 'atom_evidence_url': base+'/atom-evidence',
        'research_requests_url':base+'/research-requests', 'contract_versions_url':base+'/topic-contract/versions',
        'ledger_url':base+'/ledger'}


@scoped_read
def history_page(conn, collection, cursor=0, limit=20):
    if collection not in HISTORY or type(cursor) is not int or cursor < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise FrameworkError('history_page_invalid', 'Use a known collection, nonnegative cursor and bounded page size')
    table, key, body = HISTORY[collection]
    total = _history_total(conn, collection)
    where, parameters = _history_scope(conn, collection)
    selected = []
    if total:
        # Only bounded metadata crosses this route. Full stored JSON is read by ID.
        if body:
            fields = ",json_extract("+body+",'$.title','$.status','$.reason','$.created_at','$.decision.action','$.result.status','$.objective','$.execution_result') AS summary"
            if 'created_at' in {c[1] for c in conn.execute('PRAGMA table_info('+table+')')}:
                fields += ',created_at'
        elif collection == 'executions':
            fields = ",desired_control AS status,created_at"
        elif collection == 'decisions':
            fields = ",action AS title,status,created_at"
        elif collection == 'calls':
            fields = ',kind AS title,phase AS status,created_at'
        else:
            fields = ',created_at'
        query = 'SELECT '+key+' AS id'+fields+' FROM '+table+where+' ORDER BY rowid DESC LIMIT ? OFFSET ?'
        if collection == 'executions':
            where, parameters = _history_scope(conn, collection, 's.')
            query = "SELECT s.execution_id AS id,j.status,json_extract(j.payload,'$.kind') AS title,s.created_at FROM execution_state s LEFT JOIN jobs j ON j.job_id=s.execution_id"+where+" ORDER BY s.rowid DESC LIMIT ? OFFSET ?"
        elif collection == 'operations':
            where, parameters = _history_scope(conn, collection, 'o.')
            query = "SELECT o.operation_id AS id,c.kind AS title,o.created_at,(SELECT a.transport_status FROM execution_attempts a WHERE a.operation_id=o.operation_id ORDER BY a.number DESC LIMIT 1) AS status FROM execution_operations o LEFT JOIN calls c ON c.call_id=o.operation_id ORDER BY o.rowid DESC LIMIT ? OFFSET ?"
            query = query.replace(" ORDER BY o.rowid", where+" ORDER BY o.rowid")
        for item in rows(conn, query, (*parameters, limit, cursor)):
            summary = json.loads(item.pop('summary') or '[null,null,null,null,null,null,null,null]') if body else [None]*8
            title = item.get('title') or summary[0] or summary[6] or summary[4] or summary[2] or item['id']
            selected.append({'id':item['id'], 'title':str(title)[:240], 'title_truncated':len(str(title))>240,
                'status':item.get('status') or summary[1] or summary[5] or summary[7], 'created_at':item.get('created_at') or summary[3],
                'detail_url':history_link(prefix(conn), collection, item['id'])})
    return {'collection':collection,'total':total,'items':selected,'cursor':cursor,'limit':limit,'order':'newest_first',
            'cursor_scope':'current_collection_order; refresh to include newly appended records',
            'next_cursor':cursor+limit if cursor+limit<total else None}


@scoped_read
def history_detail(conn, collection, identity):
    if collection not in HISTORY:
        raise FrameworkError('history_page_invalid', 'Unknown historical collection')
    table, key, body = HISTORY[collection]
    value = row(conn, 'SELECT * FROM '+table+' WHERE '+key+'=?', (identity,)) if has_table(conn, table) else None
    if value is None:
        raise FrameworkError('history_item_missing', 'The exact historical record does not exist')
    return {'collection':collection,'id':identity,'record':json.loads(value[body]) if body else value,
            'stored_record':value}


def _tree(conn):
    if has_table(conn, 'research_tree_branches') and row(conn, 'SELECT 1 FROM research_tree_branches LIMIT 1'):
        from ..policy import research_rounds, tree_store
        exec_row = None
        round_id = research_rounds.scope_id(conn) if research_rounds.active_id(conn) is not None else None
        if has_table(conn, 'execution_state'):
            cols = {item[1] for item in conn.execute('PRAGMA table_info(execution_state)')}
            if 'active_branch_id' in cols:
                if round_id is not None:
                    exec_row = row(
                        conn,
                        "SELECT execution_id, active_branch_id, config_json FROM execution_state "
                        "WHERE active_branch_id IS NOT NULL AND json_extract(config_json,'$.round_id') IS ? "
                        "ORDER BY rowid DESC LIMIT 1",
                        (round_id,),
                    )
                if exec_row is None:
                    exec_row = row(
                        conn,
                        "SELECT execution_id, active_branch_id, config_json FROM execution_state "
                        "WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                    )
        if exec_row is not None:
            execution_id = exec_row['execution_id']
            config_dict = json.loads(exec_row.get('config_json') or '{}')
            branch_round = config_dict.get('round_id') or None
            branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
            if not branches:
                branches = tree_store.list_branches(conn, execution_id)
            active_branch_id = exec_row.get('active_branch_id')
        else:
            latest_branch = row(conn, 'SELECT execution_id, round_id FROM research_tree_branches ORDER BY rowid DESC LIMIT 1')
            execution_id = latest_branch['execution_id']
            branch_round = latest_branch.get('round_id')
            branches = tree_store.list_branches(conn, execution_id, round_id=branch_round)
            active_branch_id = branches[-1]['branch_id'] if branches else None
            config_dict = {}
        if branches:
            path_branches = tree_store.active_path(conn, execution_id, active_branch_id, round_id=branch_round) if active_branch_id else []
            path = [b['branch_id'] for b in path_branches]
            checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=branch_round if branch_round is not None else None)
            if not checkpoints:
                checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id)
            by_branch = {}
            for ckpt in checkpoints:
                by_branch.setdefault(ckpt['branch_id'], []).append(ckpt)
            versions, seen_versions = [], set()
            for bid in path:
                for ckpt in by_branch.get(bid, []):
                    vid = ckpt.get('version_id')
                    if vid and vid not in seen_versions:
                        seen_versions.add(vid)
                        versions.append(vid)
            latest_active = by_branch.get(active_branch_id, [])[-1] if active_branch_id and by_branch.get(active_branch_id) else None
            tree_cfg = config_dict.get('research_tree') if isinstance(config_dict.get('research_tree'), dict) else {}
            return {
                'enabled': True,
                'protocol': 'tree-pipeline/v2',
                'status': (latest_active or {}).get('stage_status') or ('active' if active_branch_id else 'selecting'),
                'active_version_ids': versions,
                'completion_target': tree_cfg.get('completion_target') or config_dict.get('completion_target'),
                'authorization_scope': config_dict.get('authorization_scope'),
                'active_branch_id': active_branch_id,
                'active_path_revision': len(checkpoints),
                'final_version_id': (latest_active or {}).get('version_id') if (latest_active or {}).get('stage_status') == 'completed' else None,
                'detail_url': prefix(conn) + '/research-tree',
            }

    from ..policy import research_tree
    if not research_tree.enabled(conn):
        return None
    cursor = research_tree.current_cursor(conn)
    settings = research_tree.configuration(conn) or {}
    branches = {item['branch_id']: item['parent_id'] for item in research_tree.branch_metadata(conn)}
    path, identity = [], cursor.get('active_branch_id')
    while identity and identity not in path:
        path.append(identity)
        identity = branches.get(identity)
    versions = []
    if path and has_table(conn, 'policy_research_tree_versions') and has_table(conn, 'research_heads'):
        versions = [item[0] for item in conn.execute(
            'SELECT t.version_id FROM policy_research_tree_versions t JOIN research_heads h ON h.version_id=t.version_id '
            'WHERE t.branch_id IN (' + ','.join('?' for _ in path) + ') ORDER BY t.rowid', tuple(path))]
    return {'enabled': True, 'status': cursor['status'], 'active_version_ids': versions,
            'completion_target': settings.get('completion_target'), 'authorization_scope': settings.get('authorization_scope'),
            'active_branch_id': cursor.get('active_branch_id'), 'active_path_revision': cursor['revision'],
            'final_version_id': cursor.get('final_version_id'), 'detail_url': prefix(conn) + '/research-tree'}


def _plan(conn, observation):
    artifacts = observation.get('research', {}).get('artifacts', [])
    plans = [v for v in artifacts if v.get('kind') == 'experiment_plan']
    mandate = observation.get('mandate') or {}
    seed = mandate.get('preparation_plan_version_id')
    if seed and conn is not None and has_table(conn, 'research_versions'):
        original = row(conn, 'SELECT artifact_id FROM research_versions WHERE version_id=?', (seed,))
        if original:
            plans = [p for p in plans if p.get('artifact_id') == original['artifact_id']]
    if not seed and mandate.get('target_stage') != 'experiment_plan':
        return None
    if len(plans) != 1:
        return None
    selected = deepcopy(plans[0])
    tree = observation.get('research_tree') or {}
    if (tree.get('enabled') and tree.get('authorization_scope') == mandate.get('authorization_scope')
            and mandate.get('authorization_scope') in {'research_plan', 'research_preparation'}
            and set(mandate.get('allowed_artifact_kinds', [])) & {'idea', 'method', 'proposal'}
            and selected.get('eligibility', {}).get('qualification') == 'stale'):
        return None
    if conn is not None:
        saved = ResearchService(conn).get_version(selected['version_id'])
        if saved:
            selected = {**saved, **selected, 'requirements': saved['requirements'], 'payload': saved['payload']}
    return selected


def _current_review_items(conn, plan):
    qualification = plan.get('eligibility', {})
    bundle_id = qualification.get('review_bundle_id')
    if conn is None or not bundle_id or not qualification.get('review_completed'):
        return {}
    from ..research.reviews import evaluate_bundle, get_bundle
    bundle = get_bundle(conn, bundle_id)
    if not bundle or bundle['binding']['version_id'] != plan['version_id']:
        return {}
    return evaluate_bundle(conn, bundle_id).get('items', {})


def _requirement_states(plan, review_items=None):
    from ..research.models import TRANSITIONS
    from ..research.obligations import plan_requirements
    projected = plan_requirements(plan)
    qualification = plan.get('eligibility', {})
    review_items = review_items or {}
    judgments = {x['criterion'].removeprefix('requirement:'): x.get('status')
                 for x in qualification.get('requirement_applicability', []) if x.get('criterion', '').startswith('requirement:')}
    result = {}
    parts = [*projected['design_requirements'], *projected['readiness_requirements']]
    order = list(TRANSITIONS.values())
    deadline = order.index('plan_to_execution')
    blocking = qualification.get('blocking_reasons', [])
    for original in plan.get('requirements', []):
        identity = original['requirement_id']
        children = [p for p in parts if p.get('original_requirement_id', p['requirement_id']) == identity]
        design = [p for p in children if p.get('verification_stage') not in {'preparation', 'execution'}]
        statuses = [judgments.get(p['requirement_id']) for p in design]
        state = ('not_applicable' if not design else 'satisfied' if statuses and all(s == 'satisfied' for s in statuses)
                 else 'open' if any(s == 'open' for s in statuses) else
                 'awaiting_review' if not qualification.get('review_completed') else 'not_in_current_review')
        future = order.index(original['required_by']) > deadline
        if future:
            state = 'not_due'
        result[identity] = {
            'original_requirement_id': identity, 'source_ref': original.get('source_ref'),
            'text': original['text'], 'required_by': original['required_by'], 'design_status': state,
            'design_parts': [{
                'requirement_id': p['requirement_id'],
                'status': judgments.get(p['requirement_id'], 'not_in_current_review'),
                'source_version': plan['version_id'],
                'source_review': qualification.get('review_bundle_id'),
                'criterion': 'requirement:' + p['requirement_id'],
                'blocking_current': 'requirement:' + p['requirement_id'] in blocking,
                'votes': deepcopy([vote for vote in review_items.get('requirement:' + p['requirement_id'], {}).get('votes', [])
                                   if vote.get('verdict') != 'pass']),
            } for p in design],
            'preparation_status': 'pending' if any(p.get('verification_stage') == 'preparation' for p in children) else 'not_applicable',
            'execution_status': 'pending_authorization' if any(p.get('verification_stage') == 'execution' for p in children) else 'not_applicable',
            'unclassified': any(p.get('verification_stage') is None for p in children),
            'review_bundle_id': qualification.get('review_bundle_id'),
            'target_version': plan['version_id'],
        }
        result[identity]['blocking_current'] = not future and any('requirement:' + p['requirement_id'] in blocking for p in design)
    for requirement in qualification.get('carried_limits', []):
        identity = requirement['requirement_id']
        if identity in result:
            continue
        result[identity] = {
            'original_requirement_id': identity, 'source_ref': requirement.get('source_ref'),
            'text': requirement['text'], 'required_by': requirement['required_by'], 'design_status': 'not_due',
            'design_parts': [], 'blocking_current': False,
            'preparation_status': 'pending' if requirement.get('verification_stage') == 'preparation' else 'not_applicable',
            'execution_status': 'pending_authorization' if requirement.get('verification_stage') == 'execution' else 'not_applicable',
            'unclassified': requirement.get('verification_stage') is None,
            'review_bundle_id': qualification.get('review_bundle_id'),
            'target_version': plan['version_id'],
        }
    return result


def _project_requirement(problem, requirements, plan_id):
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
    if state is None:
        return value
    parts = state['design_parts'] if selected is None else selected
    status = state['design_status'] if selected is None else parts[0]['status']
    blocking = state['blocking_current'] if selected is None else parts[0]['blocking_current']
    value['requirement_state'] = deepcopy(state)
    value['feedback'] = [{
        'source_version': plan_id, 'target_version': plan_id,
        'source_review': part['source_review'], 'criterion': part['criterion'],
        'original_requirement_id': state['original_requirement_id'],
        'passed': part['status'] == 'satisfied', 'blocking_current': part['blocking_current'],
        'votes': deepcopy(part['votes']),
    } for part in parts]
    value['blocking_current'] = blocking
    value['applicability'] = ('current_blocker' if blocking else 'advisory' if status == 'open'
                              else 'design_resolved' if status in {'satisfied', 'not_applicable'} else status)
    value['status'] = 'resolved' if value['applicability'] == 'design_resolved' else status
    if not blocking:
        value['required_action'] = None
    return value


def _scoped_pending(observation, *, target_version, dependencies, related_jobs, execution_id=None):
    scope = {target_version, *dependencies}
    result = {'output_pending': [], 'technical_pending': []}
    for name in ('output_pending', 'technical_pending'):
        for item in observation.get(name, []):
            decision = item.get('decision') or {}
            target = item.get('version_id') or item.get('plan_version_id') or decision.get('target_version')
            owner = item.get('execution_id') or item.get('origin_execution_id')
            unrelated = bool(target and target not in scope)
            if not target and owner and execution_id and owner != execution_id:
                unrelated = True
            if related_jobs & {item.get('job_id'), item.get('action_job_id'), item.get('origin_job_id')}:
                unrelated = False
            if not unrelated:
                result[name].append(deepcopy(item))
    return result


def _enrich_current(conn, observation, *, execution_id=None):
    result = deepcopy(observation)
    plan = _plan(conn, result)
    if plan is None:
        return result
    if execution_id is None:
        from ..execution.context import current_context
        context = current_context(conn) if conn is not None else None
        execution_id = (context or {}).get('execution_id')
    if execution_id is None:
        active = [e['execution_id'] for e in result.get('runtime', {}).get('executions', [])
                  if e.get('status') in {'queued', 'running', 'waiting', 'paused', 'draining'}]
        if len(active) == 1:
            execution_id = active[0]
    dependencies = set()
    queue = [d['version_id'] for d in plan.get('dependencies', [])]
    versions = {v['version_id']: v for v in result.get('research', {}).get('artifacts', [])}
    while queue:
        identity = queue.pop()
        if identity in dependencies:
            continue
        dependencies.add(identity)
        value = versions.get(identity)
        if conn is not None and (value is None or not value.get('job_id')):
            value = ResearchService(conn).get_version(identity)
        if value is not None:
            versions[identity] = value
        queue.extend(d['version_id'] for d in (value or {}).get('dependencies', []))
    requirements = _requirement_states(plan, _current_review_items(conn, plan))
    related_jobs = set()
    origins = [plan.get('job_id'), *(versions.get(identity, {}).get('job_id') for identity in dependencies)]
    has_jobs = conn is not None and has_table(conn, 'jobs')
    for origin in origins:
        while origin and origin not in related_jobs:
            related_jobs.add(origin)
            job = row(conn, 'SELECT parent_job_id FROM jobs WHERE job_id=?', (origin,)) if has_jobs else None
            origin = job.get('parent_job_id') if job else None
    pending = _scoped_pending(
        result,
        target_version=plan['version_id'],
        dependencies=dependencies,
        related_jobs=related_jobs,
        execution_id=execution_id,
    )
    req_list = list(requirements.values())
    req_by_id = {r['original_requirement_id']: r for r in req_list}
    plan_id = plan['version_id']
    scope = {plan_id, *dependencies}
    goals = deepcopy(result.get('research_goals', []))
    problems = []
    for original in result.get('problems', []):
        problem = deepcopy(original)
        if problem.get('family_id') == 'topic' and problem.get('criterion', '').startswith('rq:'):
            topic = (result.get('research') or {}).get('topic_contract') or {}
            questions = {q['rq_id']: q for q in (topic.get('payload') or {}).get('questions', [])}
            rq = problem.get('rq_id') or problem['criterion'].split(':', 1)[1]
            if questions and rq not in questions:
                continue
            goal = {k: problem[k] for k in ('problem_id', 'rq_id', 'question', 'source_contract_version') if k in problem}
            if rq in questions:
                goal.update(question=questions[rq]['question'], source_contract_version=topic.get('version_id'))
            goals.append(goal | {'kind': 'research_goal', 'design_defect': False})
            continue
        problem = _project_requirement(problem, req_by_id, plan_id)
        linked = {f.get('target_version') for f in problem.get('feedback', [])}
        background = (problem.get('family_id') == 'topic' or bool(linked and not linked & scope)
                      or problem.get('stage') not in {None, 'experiment_plan'})
        if not (background or problem.get('applicability') in {'resolved', 'historical', 'design_resolved'} or problem.get('status') == 'resolved'):
            problems.append(problem)
    goals = list({g['problem_id']: g for g in goals}.values())
    focus = result.get('focus') or {}
    result['focus'] = {'version_id': plan_id, 'revision': focus.get('revision'), 'meaning': 'current_work_object'}
    result['research_goals'] = goals
    result['problems'] = problems
    result['current_task'] = {
        'projection': 'current-task/v1',
        'execution_id': execution_id,
        'plan_version_id': plan_id,
        'artifact_id': plan['artifact_id'],
        'dependency_version_ids': sorted(dependencies),
        'qualification': deepcopy(plan.get('eligibility', {})),
        'related_job_ids': sorted(related_jobs),
        'requirements': req_list,
        'output_pending': deepcopy(pending['output_pending']),
        'technical_pending': deepcopy(pending['technical_pending']),
        'current_findings': deepcopy(problems),
        'research_goals': deepcopy(goals),
        'preparation_tasks': [deepcopy(t) for t in result.get('preparation_tasks', [])
                              if t.get('plan_version_id') == plan_id and t.get('effective_state') != 'superseded'
                              and (not execution_id or t.get('execution_id') == execution_id)],
    }
    return result


def _execution_failure(conn, execution):
    result = execution.get('result') or {}
    message = str(execution.get('error') or result.get('error') or '')
    value = {'status':result.get('status') or 'failed', 'message':message[:1200],
             'message_truncated':len(message)>1200}
    if not has_table(conn, 'execution_attempts'):
        return value
    operation = row(conn, "SELECT operation_id,number,transport_status,billing_status,cost_microusd,held_microusd "
        "FROM execution_attempts WHERE execution_id=? ORDER BY rowid DESC LIMIT 1", (execution['execution_id'],))
    if operation:
        if has_table(conn, 'execution_processing'):
            processed = row(conn, "SELECT status AS processing_status,error_code FROM execution_processing "
                "WHERE operation_id=? ORDER BY rowid DESC LIMIT 1", (operation['operation_id'],))
            operation.update(processed or {})
        if has_table(conn, 'execution_raw_responses'):
            response = row(conn, "SELECT json_extract(raw_json,'$.status_code') AS http_status FROM execution_raw_responses "
                "WHERE operation_id=? AND attempt_number=?", (operation['operation_id'],operation['number']))
            operation.update(response or {})
        from ..providers.resilience import state, transport_view
        operation['transport_recovery'] = state(conn,transport_view(conn,operation['operation_id']))
        operation['detail_url'] = prefix(conn)+'/operations/'+operation['operation_id']
        value['latest_operation'] = operation
    return value


def _runtime(conn, research, science):
    service = RuntimeService(conn)
    if not has_table(conn, 'execution_state'):
        return {'schema_version':'execution-state/v1','executions':[],'budget':service.budget()}, None
    # Root identity/control are small and current; no old config/result/job bodies.
    roots = rows(conn, "SELECT s.execution_id,j.status,s.desired_control,s.control_revision,"
        "json_extract(j.payload,'$.kind') AS command_kind,json_extract(s.config_json,'$.round_id') AS round_id FROM execution_state s "
        "JOIN jobs j ON j.job_id=s.execution_id ORDER BY s.rowid DESC")
    from ..policy import research_rounds
    if research_rounds.active_id(conn) is not None or research_rounds.scope_id(conn) is not None:
        roots = [value for value in roots if value['round_id'] == research_rounds.scope_id(conn)]
    unfinished = [v for v in roots if v['status'] in {'running','queued','draining','paused','waiting'}]
    plan = _plan(conn, {'research':research,'mandate':science.get('mandate')})
    proven = set()
    if plan:
        origin = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (plan.get('job_id'),))
        if origin:
            proven.add(origin['execution_id'])
        proven.update(r[0] for r in conn.execute("SELECT execution_id FROM jobs WHERE kind='experiment_preparation' "
            "AND json_extract(payload,'$.plan_version_id')=?", (plan['version_id'],)))
    matches = [v for v in unfinished if v['execution_id'] in proven]
    current = matches[0] if len(matches)==1 else unfinished[0] if len(unfinished)==1 else None
    failed_fallback = False
    if not unfinished:
        relevant = [value for value in roots
            if value['command_kind'] in {'policy','topic_bootstrap','research_review','research_review_recovery','experiment'}]
        latest = relevant[0] if relevant else None
        if latest and latest['status'] == 'failed':
            current, failed_fallback = latest, True
    full = service.get_execution(current['execution_id'], _job_rows=[]) if current else None
    from .execution_api import http_execution_view
    execution = http_execution_view(conn, full, recovery_detail=False) if full else None
    keep = ('execution_id','job_id','status','desired_control','control_revision','acknowledged_revision','worker_acknowledged_revision',
            'pending_control','owner_epoch','worker','budget','inflight','blocking_reasons','available_actions','runtime_available_actions',
            'resume_channel','http_resume_supported','resume_target','error','created_at','started_at','finished_at','recovery_state')
    values = []
    if execution:
        values.append({k:execution[k] for k in keep if k in execution} | {'summary':True,
            'command':{k:execution['command'][k] for k in ('kind','policy_run_id') if k in execution['command']},
            'detail_url':prefix(conn)+'/executions/'+execution['execution_id']})
        if failed_fallback:
            values[-1].update(current_task_binding='latest_failed_root', failure=_execution_failure(conn, execution))
    elif len(unfinished)>1:
        values = [{**v,'summary':True,'current_task_binding':'ambiguous',
                   'detail_url':prefix(conn)+'/executions/'+v['execution_id']} for v in unfinished]
    return {'schema_version':'execution-state/v1','executions':values,'budget':service.budget(),
            'current_execution_ambiguous':len(unfinished)>1 and current is None,
            'execution_count':len(roots),'other_unfinished_count':sum(v['status'] in {'running','queued','draining','paused','waiting'} and v!=current for v in roots)}, None if failed_fallback else execution


def _technical(conn, research):
    result = []
    from ..research.reviews import get_bundle, evaluate_bundle
    service = ResearchService(conn)
    versions, queue = {}, list(research['artifacts'])
    while queue:
        version = queue.pop()
        if not version or version['version_id'] in versions:
            continue
        versions[version['version_id']] = version
        queue.extend(service.get_version(d['version_id']) for d in version['dependencies'])
    if has_table(conn, 'research_review_bundles'):
        for identity in versions:
            if service.eligibility(identity).get('review_completed'):
                continue
            for saved in rows(conn, "SELECT bundle_id FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=?", (identity,)):
                bundle = get_bundle(conn, saved['bundle_id'])
                assessed = evaluate_bundle(conn, bundle['bundle_id'])
                if assessed['status'] in {'pending','unavailable'}:
                    result.append({'version_id':identity,'bundle_id':bundle['bundle_id'],
                        'attempt_id':None,'status':assessed['status'],'required_action':'recover_original_review_operation'})
                result.extend({'version_id':identity,'bundle_id':bundle['bundle_id'], 'attempt_id':a['attempt_id'],
                    'status':a['status'],'error_code':a['error_code'],'required_action':'recover_original_review_operation'}
                    for a in bundle['attempts'] if a['status']!='complete')
    table = 'experiment_result_manifests'
    if has_table(conn, table):
        confirmed = {v[0] for v in conn.execute("SELECT json_extract(payload_json,'$.commitment_id') FROM "+table+
            " WHERE json_extract(payload_json,'$.execution_status') IN ('succeeded','failed','cancelled')")}
        for item in rows(conn, "SELECT id,plan_version_id,payload_json FROM "+table+" WHERE json_extract(payload_json,'$.execution_status')='unknown'"):
            value = {**item, **json.loads(item['payload_json'])}
            if value.get('commitment_id') not in confirmed:
                result.append({'version_id':value['plan_version_id'],'result_id':value.get('id'),'status':'unknown',
                    'required_action':'recover_original_experiment_operation'})
    return result


def _search_summary(value):
    # Only serialize current obligations here. Exact query/atom receipts remain
    # in the authoritative Gate and lazy version/evidence detail endpoints.
    return {key:value[key] for key in ('protocol','status','blocking_reasons','scientific_sufficiency','support_gap_closed') if key in value} | {
        'topic_search':{key:value['topic_search'][key] for key in ('completed','count','status') if key in value.get('topic_search',{})},
        'atoms':{key:value['atoms'][key] for key in ('required','completed','pending') if key in value.get('atoms',{})}}


def _qualification_summary(value):
    if 'search_obligations' not in value:
        return value
    return {**value, 'search_obligations':_search_summary(value['search_obligations'])}


def _summary(version):
    fields = ('artifact_id','version_id','kind','revision_number','parent_version_id','lineage_id','dependencies',
              'topic_contract_version','content_hash','created_at')
    return {k:version[k] for k in fields if k in version} | {'summary':True,
        **({'eligibility':_qualification_summary(version['eligibility'])} if 'eligibility' in version else {}),
        'payload':{k:version['payload'][k] for k in ('title','objective') if k in version['payload']},
        'evidence':[{'evidence_id':e['evidence_id']} for e in version.get('evidence',[])]}


def round_metadata(conn):
    from ..policy import research_rounds
    from .research_api import historical_read
    identity = research_rounds.scope_id(conn)
    record = research_rounds.get(conn, identity)
    summary = ({key:record[key] for key in ('round_id','previous_round_id','created_at',
        'evidence_search_policy','material_manifest_sha256','science_inheritance','start_execution_id') if key in record}
        if record else {'round_id':None, 'evidence_search_policy':None})
    return {'round_id':identity, 'active_round_id':research_rounds.active_id(conn),
            'effective_evidence_search_policy':research_rounds.effective_policy(conn, identity),
            'historical':historical_read(conn), 'research_round':summary}


@scoped_read
def snapshot(conn, *, review_configured=False):
    from ..policy.science import PolicyScienceService
    from ..execution.output import pending_outputs
    from .workbench_api import _action
    research_service = ResearchService(conn)
    research = research_service.snapshot()
    science = PolicyScienceService(conn).observation(include_history=False)
    runtime, execution = _runtime(conn, research, science)
    execution_id = execution['execution_id'] if execution else None
    seed = {'research':research, **science,'runtime':runtime,'output_pending':pending_outputs(conn),
            'technical_pending':_technical(conn,research), 'budget':runtime['budget']}
    current = _enrich_current(conn, seed, execution_id=execution_id)
    contract = research['topic_contract']
    actions = [_action('edit_topic_contract',True,{'expected_version':(contract or {}).get('version_id')})]
    rollback = {'target_version_id':None,'expected_selection_revision':research['selection_revision'],
                'expected_topic_contract_version':(contract or {}).get('version_id')}
    actions.append(_action('rollback_preview',bool(contract and research['current_selection']),rollback,
                           'preview_required' if research['current_selection'] else 'selection_missing'))
    if execution:
        for action in ('pause','resume','stop'):
            actions.append(_action(action,action in execution['available_actions'],
                {'execution_id':execution_id,'expected_control_revision':execution['control_revision']},
                'cli_resume_required' if action=='resume' and not execution['http_resume_supported'] else 'control_not_available'))
    artifacts = [_summary(v) for v in research['artifacts']]
    active = set(science.get('active_candidate_artifact_ids',[]))
    research_view = {k:research[k] for k in ('schema_version','topic_contract','current_selection','selection_revision','review_policy_version','legacy_unbound','snapshot_token')}
    research_view.update(artifacts=artifacts,candidates=[{**v,'active':v['artifact_id'] in active} for v in artifacts if v['kind']=='idea'])
    current_plan = (current.get('current_task') or {}).get('plan_version_id')
    reports = [r for r in science['conclusions'] if r.get('current_applicable') is True
               and (not current_plan or r.get('version_id') == current_plan)]
    conclusions = [{k:r[k] for k in ('conclusion_id','status','version_id','reason','scope','current_applicable','empirically_validated','design_qualification') if k in r} |
        {'detail_url':history_link(prefix(conn),'conclusions',r['conclusion_id']),'summary':True} for r in reports[-1:]]
    policy = {k:current.get(k) for k in ('mandate','focus','current_task','research_goals','author_review_routing')}
    if policy['current_task']:
        policy['current_task'] = {**policy['current_task'],
            'qualification':_qualification_summary(policy['current_task'].get('qualification',{}))}
    tree = _tree(conn)
    task = current.get('current_task') or {}
    pending_authors = current.get('pending_author_reviews') or []
    version_id = (task.get('target_version') or task.get('version_id') or task.get('plan_version_id')
                  or ((tree or {}).get('active_version_ids') or [None])[-1]
                  or (pending_authors[-1].get('version_id') if pending_authors else None)
                  or (current.get('focus') or {}).get('version_id')
                  or (research.get('current_selection') or {}).get('version_id'))
    version_match = next((v for v in research['artifacts'] if v['version_id'] == version_id), None) if version_id else None
    raw_obligations = (version_match or {}).get('eligibility', {}).get('search_obligations')
    if isinstance(raw_obligations, dict):
        obligations = {**_search_summary(raw_obligations), 'version_id': version_id, 'detail_url': prefix(conn) + '/atom-evidence'}
    else:
        search_count = conn.execute('SELECT COUNT(*) FROM scout_queries').fetchone()[0] if has_table(conn, 'scout_queries') else 0
        evidence_ok = bool(has_table(conn, 'evidence') and row(conn, "SELECT 1 FROM evidence WHERE status='admitted' LIMIT 1"))
        obligations = {
            'protocol': 'unified-evidence/v1',
            'status': 'ready' if evidence_ok else 'not_started',
            'topic_search': {
                'completed': search_count > 0,
                'count': search_count,
                'status': 'searched_with_results' if search_count > 0 else 'not_started',
            },
            'atoms': {'required': 0, 'completed': 0, 'pending': 0},
            'version_id': version_id,
            'detail_url': prefix(conn) + '/atom-evidence',
        }
    metadata = round_metadata(conn)
    selector = metadata['round_id'] or 'legacy'
    core = {
        'protocol': 'idea-first-evidence/v3',
        'round_id': metadata['round_id'],
        'core_set_id': None,
        'status': 'retired',
        'usable_for_idea': False,
        'detail_url': prefix(conn) + '/topic-core?round_id=' + quote(selector, safe=''),
    }
    if metadata['historical']:
        actions = []
        runtime = {**runtime, 'executions':[{**item, 'available_actions':[], 'runtime_available_actions':[]} for item in runtime['executions']]}
    policy.update(problems=(current.get('current_task') or {}).get('current_findings',current.get('problems',[])),
        requests=[r for r in science['requests'] if not r.get('answered')],conclusions=conclusions,
        outcomes=science['outcomes'],research_tree=tree,search_obligations=obligations,topic_core=core)
    token = digest({'research':research['snapshot_token'],'mandate':(science.get('mandate') or {}).get('version_id'),
                    'focus':science.get('focus'),'tree':policy['research_tree'],'search_obligations':obligations,'round':metadata,'topic_core':core})
    return {'schema_version':'workbench/v2',**metadata,'research':research_view,'policy':policy,'runtime':runtime,
            'budget':runtime['budget'],'requires_live_mode':research_service._workspace_live(),
            'snapshot_token':token,'ui_actions':actions,'history':history_index(conn)}
