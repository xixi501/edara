"""Priority DFS routing over immutable R1 versions and the existing R2 owner.

This is a route journal, not a second execution engine or budget authority.
Versions, reviews, failures and spending stay in their original tables.
"""
from __future__ import annotations

from ..execution.read_scope import read_scope, scoped_read

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.service import ResearchService
from . import research_rounds

PROTOCOL = 'priority-dfs/v1'
V2_PROTOCOL = 'tree-pipeline/v2'
REPAIR_PROTOCOL = 'research-route-repair/v1'
SCOPE = 'research_preparation'
PLAN_SCOPE = 'research_plan'
TARGETS = {SCOPE: 'preparation_ready', PLAN_SCOPE: 'plan_reviewed'}
TERMINAL_TARGETS = frozenset({*TARGETS.values(), 'plan_delivered'})
ROUTE_KINDS = {'idea', 'method', 'proposal', 'experiment_plan'}


def validate_config(config):
    if 'final_plan_review_required' in config and type(config['final_plan_review_required']) is not bool:
        raise FrameworkError('research_tree_authorization_invalid', 'Final Plan Review constraint must be an explicit boolean')
    settings = config.get('research_tree')
    scope = config.get('authorization_scope')
    is_v2 = config.get('protocol') == V2_PROTOCOL or (isinstance(settings, dict) and settings.get('protocol') == V2_PROTOCOL)
    if is_v2:
        if scope == PLAN_SCOPE and any(config.get(key) for key in
                ('preparation', 'experiment', 'experiment_config', 'resource_grants', 'preparation_resources', 'preparation_sources')):
            raise FrameworkError('research_plan_authorization_invalid',
                'Research Plan authority cannot include preparation, execution Backend or resource grants')
        return True
    if settings is None and scope != PLAN_SCOPE:
        return False
    target = TARGETS.get(scope)
    if scope == PLAN_SCOPE and (settings or {}).get('completion_target') == 'plan_delivered':
        target = 'plan_delivered'
    if target is None or settings != {'protocol': PROTOCOL, 'completion_target': target}:
        raise FrameworkError('research_tree_authorization_invalid',
            'DFS requires explicit research_preparation/preparation_ready or research_plan/plan_reviewed authority')
    if scope == PLAN_SCOPE and any(config.get(key) for key in
            ('preparation', 'experiment', 'experiment_config', 'resource_grants', 'preparation_resources', 'preparation_sources')):
        raise FrameworkError('research_plan_authorization_invalid',
            'Research Plan authority cannot include preparation, execution Backend or resource grants')
    return True


_DEFAULT_CURSOR = {
    'revision': 0,
    'active_branch_id': None,
    'status': 'selecting',
    'states': {},
    'priority': {},
    'final_version_id': None,
}


def _round_tree(conn):
    if not has_table(conn, 'policy_research_round_tree'):
        return None
    identity = research_rounds.scope_id(conn)
    return row(conn, 'SELECT * FROM policy_research_round_tree WHERE round_id=?', (identity,)) if identity else None


def _legacy_singleton_matches_scope(conn):
    if not has_table(conn, 'policy_research_tree_config'):
        return False
    cfg_row = row(conn, 'SELECT data_json FROM policy_research_tree_config WHERE singleton=1')
    if not cfg_row:
        return False
    identity = research_rounds.scope_id(conn)
    if identity is None:
        return True
    try:
        cfg = json.loads(cfg_row['data_json'])
    except (TypeError, ValueError):
        return False
    if cfg.get('round_id') == identity:
        return True
    exec_id = cfg.get('execution_id')
    return bool(exec_id and research_rounds.execution_round(conn, exec_id) == identity)


def _active_round_tree_config(conn):
    identity = research_rounds.scope_id(conn)
    if not identity:
        return None
    round_record = research_rounds.get(conn, identity)
    if not round_record:
        return None
    if has_table(conn, 'policy_science_mandates'):
        from .science import PolicyScienceService
        mandate = PolicyScienceService(conn).mandate()
        if mandate and mandate.get('round_id') == identity and isinstance(mandate.get('research_tree'), dict):
            tree_cfg = dict(mandate['research_tree'])
            exec_id = (mandate.get('authorization') or {}).get('execution_id')
            res = {
                **tree_cfg,
                'authorization_scope': mandate.get('authorization_scope') or PLAN_SCOPE,
                'execution_id': exec_id,
            }
            if mandate.get('final_plan_review_required'):
                res['final_plan_review_required'] = True
            return res
    req = round_record.get('request') or {}
    target = req.get('completion_target')
    if not target:
        return None
    return {
        'protocol': PROTOCOL,
        'completion_target': target,
        'authorization_scope': PLAN_SCOPE,
        'execution_id': None,
    }


def _has_legacy_tree(conn):
    return bool(
        _round_tree(conn)
        or _legacy_singleton_matches_scope(conn)
    )


def _v2_context(conn):
    active_round = research_rounds.active_id(conn)
    round_id = research_rounds.scope_id(conn) if active_round is not None else None
    exec_row = None
    if has_table(conn, 'execution_state'):
        cols = {item[1] for item in conn.execute('PRAGMA table_info(execution_state)')}
        if 'active_branch_id' in cols:
            if round_id is not None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL "
                    "AND json_extract(config_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1",
                    (round_id,),
                )
            elif active_round is not None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL "
                    "AND json_extract(config_json,'$.round_id') IS NULL ORDER BY rowid DESC LIMIT 1",
                )
            else:
                exec_row = row(
                    conn,
                    'SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1',
                )
    has_branches = False
    branch_cols = set()
    if has_table(conn, 'research_tree_branches'):
        branch_cols = {item[1] for item in conn.execute('PRAGMA table_info(research_tree_branches)')}
        if round_id is not None and 'round_id' in branch_cols:
            has_branches = bool(row(conn, 'SELECT 1 FROM research_tree_branches WHERE round_id=? LIMIT 1', (round_id,)))
        elif active_round is not None and 'round_id' in branch_cols:
            has_branches = bool(row(conn, "SELECT 1 FROM research_tree_branches WHERE round_id IN ('default', '') OR round_id IS NULL LIMIT 1"))
        else:
            has_branches = bool(row(conn, 'SELECT 1 FROM research_tree_branches LIMIT 1'))
    if exec_row is None and not has_branches:
        return None
    if exec_row is not None:
        execution_id = exec_row['execution_id']
        try:
            config_dict = json.loads(exec_row.get('config_json') or '{}')
        except (TypeError, ValueError):
            config_dict = {}
        branch_round = config_dict.get('round_id') or None
        return {
            'execution_id': execution_id,
            'round_id': branch_round,
            'config': config_dict,
            'exec_row': exec_row,
        }
    latest = None
    if round_id is not None and 'round_id' in branch_cols:
        latest = row(
            conn,
            'SELECT execution_id, round_id FROM research_tree_branches WHERE round_id=? ORDER BY rowid DESC LIMIT 1',
            (round_id,),
        )
    elif active_round is not None and 'round_id' in branch_cols:
        latest = row(
            conn,
            "SELECT execution_id, round_id FROM research_tree_branches WHERE round_id IN ('default', '') OR round_id IS NULL ORDER BY rowid DESC LIMIT 1",
        )
    else:
        latest = row(conn, 'SELECT execution_id, round_id FROM research_tree_branches ORDER BY rowid DESC LIMIT 1')
    if not latest:
        return None
    exec_fallback = None
    if has_table(conn, 'execution_state'):
        exec_fallback = row(conn, 'SELECT * FROM execution_state WHERE execution_id=?', (latest['execution_id'],))
    try:
        config_dict = json.loads((exec_fallback or {}).get('config_json') or '{}')
    except (TypeError, ValueError):
        config_dict = {}
    return {
        'execution_id': latest['execution_id'],
        'round_id': latest.get('round_id') or config_dict.get('round_id'),
        'config': config_dict,
        'exec_row': exec_fallback,
    }


def _use_v2_tree(conn):
    if _v2_context(conn) is None:
        return False
    if _round_tree(conn):
        return False
    if has_table(conn, 'policy_research_branches') and row(conn, 'SELECT 1 FROM policy_research_branches LIMIT 1'):
        return False
    return True


def _v2_configuration(conn):
    ctx = _v2_context(conn)
    if not ctx:
        return None
    cfg = ctx['config']
    rt = cfg.get('research_tree') if isinstance(cfg.get('research_tree'), dict) else {}
    origin = ctx['execution_id']
    scope = cfg.get('authorization_scope')
    result = {
        'protocol': rt.get('protocol') or cfg.get('protocol') or V2_PROTOCOL,
        'completion_target': rt.get('completion_target') or cfg.get('completion_target') or TARGETS.get(scope, 'plan_reviewed'),
        'authorization_scope': scope,
        'execution_id': origin,
        'origin_execution_id': origin,
    }
    if cfg.get('final_plan_review_required'):
        result['final_plan_review_required'] = True
    return result


def _v2_cursor(conn):
    ctx = _v2_context(conn)
    if not ctx:
        return {**_DEFAULT_CURSOR, 'states': {}, 'priority': {}}
    from . import tree_store
    execution_id = ctx['execution_id']
    round_id = ctx['round_id']
    exec_row = ctx['exec_row'] or {}
    branches = tree_store.list_branches(conn, execution_id, round_id=round_id)
    if not branches:
        branches = tree_store.list_branches(conn, execution_id)
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=round_id)
    if not checkpoints:
        checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id)
    active_branch_id = exec_row.get('active_branch_id') or (branches[-1]['branch_id'] if branches else None)
    try:
        states = json.loads(exec_row.get('branch_states_json') or '{}')
    except (TypeError, ValueError):
        states = {}
    latest_by_branch = {}
    for ckpt in checkpoints:
        latest_by_branch[ckpt['branch_id']] = ckpt
    for branch in branches:
        bid = branch['branch_id']
        if bid not in states:
            ck = latest_by_branch.get(bid)
            states[bid] = (ck or {}).get('stage_status') or ('active' if bid == active_branch_id else 'unexplored')
    try:
        priority = json.loads(exec_row.get('priority_json') or '{}')
    except (TypeError, ValueError):
        priority = {}
    final_version_id = None
    status = exec_row.get('tree_status') or ('active' if active_branch_id else 'selecting')
    if has_table(conn, 'jobs'):
        job_row = row(conn, 'SELECT status, result FROM jobs WHERE job_id=?', (execution_id,))
        if job_row and job_row.get('result'):
            try:
                res_obj = json.loads(job_row['result'])
            except (TypeError, ValueError):
                res_obj = {}
            if isinstance(res_obj, dict):
                if res_obj.get('final_version_id'):
                    final_version_id = res_obj['final_version_id']
                if res_obj.get('status') in TERMINAL_TARGETS | {'inconclusive'}:
                    status = res_obj['status']
    if final_version_id is None and active_branch_id and active_branch_id in latest_by_branch:
        ck = latest_by_branch[active_branch_id]
        if ck.get('stage_status') == 'completed':
            final_version_id = ck.get('version_id')
    revision = exec_row.get('state_seq')
    if revision is None:
        revision = len(checkpoints)
    return {
        'revision': int(revision),
        'active_branch_id': active_branch_id,
        'status': status,
        'states': states,
        'priority': priority,
        'final_version_id': final_version_id,
    }


def _v2_branches(conn):
    ctx = _v2_context(conn)
    if not ctx:
        return []
    from . import tree_store
    found = tree_store.list_branches(conn, ctx['execution_id'], round_id=ctx['round_id'])
    if not found:
        found = tree_store.list_branches(conn, ctx['execution_id'])
    return [{**b, 'parent_id': b.get('parent_branch_id')} for b in found]


def current_cursor(conn):
    if _use_v2_tree(conn):
        return _v2_cursor(conn)
    scoped = _round_tree(conn)
    if scoped:
        return json.loads(scoped['cursor_json'])
    if (research_rounds.scope_id(conn) is None or _legacy_singleton_matches_scope(conn)) and has_table(conn, 'policy_research_tree_cursor'):
        saved = row(conn, 'SELECT data_json FROM policy_research_tree_cursor WHERE singleton=1')
        if saved:
            return json.loads(saved['data_json'])
    if _v2_context(conn) is not None:
        return _v2_cursor(conn)
    return {**_DEFAULT_CURSOR, 'states': {}, 'priority': {}}


def _write_cursor(conn, value):
    scoped = _round_tree(conn)
    if scoped:
        conn.execute('UPDATE policy_research_round_tree SET cursor_json=? WHERE round_id=?', (canonical(value), scoped['round_id']))
    elif has_table(conn, 'policy_research_tree_cursor'):
        conn.execute('UPDATE policy_research_tree_cursor SET data_json=? WHERE singleton=1', (canonical(value),))


def _branches(conn):
    if _use_v2_tree(conn):
        return _v2_branches(conn)
    if not has_table(conn, 'policy_research_branches'):
        return []
    values = rows(conn, 'SELECT * FROM policy_research_branches ORDER BY rowid')
    identity = research_rounds.scope_id(conn)
    if research_rounds.active_id(conn) is not None and has_table(conn, 'research_versions'):
        values = [b for b in values if row(conn, "SELECT 1 FROM research_versions WHERE artifact_id=? AND json_extract(provenance_json,'$.round_id') IS ? LIMIT 1", (b['artifact_id'], identity))]
    return values


def _events(conn):
    if not has_table(conn, 'policy_research_tree_events'):
        return []
    identity = research_rounds.scope_id(conn)
    query = 'SELECT result_json FROM policy_research_tree_events'
    if research_rounds.active_id(conn) is not None:
        return rows(conn, query + " WHERE json_extract(request_json,'$.round_id') IS ? ORDER BY rowid", (identity,))
    return rows(conn, query + ' ORDER BY rowid')


def configuration(conn):
    if not enabled(conn):
        return None
    saved = None
    scoped = _round_tree(conn)
    if scoped:
        saved = json.loads(scoped['config_json'])
    elif _legacy_singleton_matches_scope(conn):
        cfg_row = row(conn, 'SELECT data_json FROM policy_research_tree_config WHERE singleton=1')
        if cfg_row:
            saved = json.loads(cfg_row['data_json'])
    if saved is None:
        saved = _v2_configuration(conn)
    if saved is None:
        saved = _active_round_tree_config(conn)
    if saved is None:
        return None
    from .preparation_handoff import latest as latest_handoff
    stage = latest_handoff(conn, research_rounds.scope_id(conn))
    if stage and stage.get('route_handoff') and stage.get('route_config'):
        saved = stage['route_config']
    origin = saved.get('execution_id')
    return {**saved, 'origin_execution_id': origin, 'execution_id': origin}


def completion_target(state):
    return state.get('completion_target', TARGETS[SCOPE])


def _same_authority(saved, config):
    if not saved:
        return False
    rt = config.get('research_tree') if isinstance(config.get('research_tree'), dict) else {}
    cfg_proto = rt.get('protocol') or config.get('protocol')
    cfg_target = rt.get('completion_target') or config.get('completion_target')
    if saved.get('protocol') == V2_PROTOCOL or cfg_proto == V2_PROTOCOL:
        return (saved.get('protocol') == cfg_proto
                and saved.get('authorization_scope') == config.get('authorization_scope')
                and (not cfg_target or not saved.get('completion_target') or saved.get('completion_target') == cfg_target)
                and (not saved.get('execution_id')
                     or saved.get('final_plan_review_required', False) == config.get('final_plan_review_required', False)))
    return (saved.get('protocol') == rt.get('protocol') and
            saved.get('completion_target') == rt.get('completion_target') and
            saved.get('authorization_scope') == config.get('authorization_scope') and
            (not saved.get('execution_id') or
             saved.get('final_plan_review_required', False) == config.get('final_plan_review_required', False)))


def enabled(conn):
    return bool(_has_legacy_tree(conn) or _v2_context(conn) is not None or _active_round_tree_config(conn) is not None)


def in_execution(conn):
    if not enabled(conn):
        return False
    from ..execution.context import current_context
    from ..execution.service import RuntimeService
    context = current_context(conn)
    if not context:
        return True
    execution = RuntimeService(conn).get_execution(context['execution_id'])
    if research_rounds.active_id(conn) and execution:
        research_rounds.require_active_execution(conn, execution)
    if not execution or not validate_config(execution['config']):
        cfg = configuration(conn) or {}
        if (cfg.get('authorization_scope') == PLAN_SCOPE
                and (not execution or execution.get('command', {}).get('kind') == 'policy')):
            raise FrameworkError('research_tree_authorization_conflict', 'An existing Plan route requires the same frozen execution authority')
        return False
    if not _same_authority(configuration(conn), execution['config']):
        raise FrameworkError('research_tree_authorization_conflict', 'The frozen execution cannot change this Topic route goal or scope')
    return True


def configure(conn, config, execution_id=None):
    if research_rounds.scope_id(conn) != research_rounds.active_id(conn):
        raise FrameworkError('research_round_read_only', 'Historical round projections cannot mutate route state')
    if not validate_config(config):
        return None
    tree_cfg = config.get('research_tree') if isinstance(config.get('research_tree'), dict) else {'protocol': config.get('protocol', V2_PROTOCOL)}
    if execution_id:
        from ..execution.service import RuntimeService
        execution = RuntimeService(conn).get_execution(execution_id)
        if (not execution or not validate_config(execution['config'])
                or config.get('research_tree') != execution['config'].get('research_tree')
                or config.get('authorization_scope') != execution['config'].get('authorization_scope')
                or config.get('final_plan_review_required', False) != execution['config'].get('final_plan_review_required', False)):
            raise FrameworkError('research_tree_authorization_invalid', 'The current execution must freeze the same route goal and scope')
    saved = configuration(conn)
    if saved and not _same_authority(saved, config):
        raise FrameworkError('research_tree_authorization_conflict', 'An existing research tree cannot change its goal or scope')
    conn.executescript('''
      CREATE TABLE IF NOT EXISTS policy_research_tree_config (singleton INTEGER PRIMARY KEY CHECK(singleton=1), data_json TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS policy_research_branches (branch_id TEXT PRIMARY KEY, parent_id TEXT, artifact_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL, origin_version_id TEXT, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS policy_research_tree_versions (version_id TEXT PRIMARY KEY, branch_id TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS policy_research_tree_events (event_key TEXT PRIMARY KEY, request_json TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS policy_research_tree_cursor (singleton INTEGER PRIMARY KEY CHECK(singleton=1), data_json TEXT NOT NULL);
    ''')
    with transaction(conn):
        scoped = _round_tree(conn)
        if scoped:
            if config.get('round_id') != scoped['round_id']:
                raise FrameworkError('research_round_inactive', 'Tree configuration must bind the active round')
            original = json.loads(scoped['config_json'])
            if original.get('execution_id') is None and execution_id:
                original['execution_id'] = execution_id
                if config.get('final_plan_review_required'):
                    original['final_plan_review_required'] = True
                conn.execute('UPDATE policy_research_round_tree SET config_json=? WHERE round_id=?', (canonical(original), scoped['round_id']))
        else:
            conn.execute('INSERT OR IGNORE INTO policy_research_tree_config VALUES(1,?)', (canonical({**tree_cfg, 'authorization_scope': config.get('authorization_scope'), 'execution_id': execution_id,
                **({'final_plan_review_required':True} if config.get('final_plan_review_required') else {})}),))
            conn.execute('INSERT OR IGNORE INTO policy_research_tree_cursor VALUES(1,?)',
                (canonical({'revision': 0, 'active_branch_id': None, 'status': 'selecting', 'states': {}, 'priority': {}, 'final_version_id': None}),))
        for table in ('policy_research_branches', 'policy_research_tree_versions', 'policy_research_tree_events'):
            for action in ('UPDATE', 'DELETE'):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable research route'); END")
    return view(conn)


def branch_for(conn, version_id):
    if not version_id:
        return None
    if research_rounds.active_id(conn) is not None and research_rounds.version_round(ResearchService(conn).get_version(version_id)) != research_rounds.scope_id(conn):
        return None
    if has_table(conn, 'policy_research_tree_versions'):
        binding = row(conn, 'SELECT branch_id FROM policy_research_tree_versions WHERE version_id=?', (version_id,))
        if binding:
            return binding['branch_id']
    from . import tree_store
    v2_branch = tree_store.branch_for_version(conn, version_id)
    return v2_branch['branch_id'] if v2_branch else None


def _portfolio_unselected(conn):
    """Portfolio exploration before a winner exists, for root Idea routes only."""
    from ..research import idea_portfolio
    if not idea_portfolio.active(conn):
        return False
    from .science import PolicyScienceService
    if (PolicyScienceService(conn).mandate() or {}).get('idea_portfolio', {}).get('protocol') == 'candidate-comparison/v2':
        from ..research.candidate_comparison import project_status
        service = ResearchService(conn)
        status = project_status(conn, service, PolicyScienceService(conn).mandate(), service.snapshot()['artifacts'])
        return not status['selected_candidate_valid']
    return idea_portfolio.selected_receipt(conn, ResearchService(conn)) is None


def _root_switch_available(conn, branch):
    """Only a root Idea that still needs its own review may take the focus."""
    from ..research import idea_portfolio
    from .science import PolicyScienceService
    mandate = PolicyScienceService(conn).mandate()
    from ..research.candidate_comparison import config_from_mandate
    config = config_from_mandate(mandate) or idea_portfolio.config_from_mandate(mandate)
    if not config or branch['kind'] != 'idea' or branch['parent_id'] is not None:
        return False
    service = ResearchService(conn)
    head = service.head(branch['artifact_id'])
    if not head:
        return False
    qualification = service.eligibility(head['version_id'])
    if not qualification.get('review_completed'):
        return True
    if qualification.get('qualification') == 'eligible':
        return False
    repairs, _ = idea_portfolio.repair_history(service, head)
    return repairs < config.repair_limit_per_lineage


def _path(branches, leaf):
    path = []
    while leaf:
        if leaf in path or leaf not in branches:
            raise FrameworkError('research_tree_corrupt', 'Route ancestry must be acyclic and present')
        path.append(leaf)
        leaf = branches[leaf]['parent_id']
    return list(reversed(path))


def _v2_view(conn):
    ctx = _v2_context(conn)
    if not ctx:
        return {}
    from . import tree_store
    execution_id = ctx['execution_id']
    round_id = ctx['round_id']
    cursor = _v2_cursor(conn)
    branches = _v2_branches(conn)
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=round_id)
    if not checkpoints:
        checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id)
    triggers = tree_store.list_reopen_triggers(conn, execution_id, round_id=round_id)
    by_id = {b['branch_id']: b for b in branches}
    active_branch_id = cursor.get('active_branch_id')
    if active_branch_id and active_branch_id in by_id:
        path = _path(by_id, active_branch_id)
    else:
        path = []
    ckpts_by_branch = {}
    for ckpt in checkpoints:
        ckpts_by_branch.setdefault(ckpt['branch_id'], []).append(ckpt)
    service = ResearchService(conn)
    has_versions = has_table(conn, 'research_versions')
    active = []
    for branch in branches:
        bid = branch['branch_id']
        b_ckpts = ckpts_by_branch.get(bid, [])
        seen_v = []
        for ckpt in b_ckpts:
            vid = ckpt.get('version_id')
            if vid and vid not in seen_v:
                seen_v.append(vid)
        if not seen_v and branch.get('origin_version_id'):
            seen_v.append(branch['origin_version_id'])
        versions = [v for v in (service.get_version(vid) for vid in seen_v) if v is not None] if has_versions else []
        heads = [v for v in versions if (service.head(v['artifact_id']) or {}).get('version_id') == v['version_id']]
        order = cursor['priority'].get(branch['parent_id'] or 'root', [])
        branch.update(
            state=cursor['states'].get(bid, 'unexplored'),
            active=bid in path,
            version_ids=[v['version_id'] for v in versions] or seen_v,
            current_version_ids=[v['version_id'] for v in heads],
            route_version_ids=[v['version_id'] for v in heads if v['kind'] == branch['kind']],
            parent_qualifications={
                d['version_id']: service.eligibility(d['version_id'])['qualification']
                for v in heads if v['kind'] == branch['kind'] for d in v['dependencies']
            },
            qualifications={v['version_id']: service.eligibility(v['version_id']) for v in heads},
            evidence_refs=sorted({e['evidence_id'] for v in heads for e in v['evidence']}),
            parent_branch_id=branch.get('parent_branch_id'),
            status=cursor['states'].get(bid, 'unexplored'),
            version_id=(heads[-1]['version_id'] if heads else (seen_v[-1] if seen_v else None)),
            priority=order.index(bid) + 1 if bid in order else None,
        )
        if branch['active']:
            active.extend(branch['current_version_ids'] or seen_v)
    settings = configuration(conn) or {}
    result = {
        **cursor,
        'protocol': settings.get('protocol') or V2_PROTOCOL,
        'completion_target': settings.get('completion_target') or TARGETS[SCOPE],
        'authorization_scope': settings.get('authorization_scope'),
        'execution_id': execution_id,
        'round_id': round_id,
        'active_path_revision': cursor['revision'],
        'active_path': path,
        'active_version_ids': active,
        'branches': branches,
        'checkpoints': checkpoints,
        'reopen_triggers': triggers,
        'total_branches': len(branches),
        'events': [json.loads(e['result_json']) for e in _events(conn)],
    }
    if final_review_required(conn):
        result['final_plan_review_required'] = True
    return result


@scoped_read
def view(conn):
    if not enabled(conn):
        return {}
    if _use_v2_tree(conn):
        return _v2_view(conn)
    cursor = current_cursor(conn)
    branches = _branches(conn)
    by_id = {b['branch_id']: b for b in branches}
    path = _path(by_id, cursor['active_branch_id'])
    service = ResearchService(conn)
    has_legacy_versions = has_table(conn, 'policy_research_tree_versions')
    active = []
    for branch in branches:
        versions = (
            [service.get_version(r['version_id']) for r in rows(conn,
                'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=? ORDER BY rowid', (branch['branch_id'],))]
            if has_legacy_versions else []
        )
        versions = [v for v in versions if v is not None]
        heads = [v for v in versions if (service.head(v['artifact_id']) or {}).get('version_id') == v['version_id']]
        branch.update(state=cursor['states'].get(branch['branch_id'], 'unexplored'),
                      active=branch['branch_id'] in path, version_ids=[v['version_id'] for v in versions],
                      current_version_ids=[v['version_id'] for v in heads],
                      route_version_ids=[v['version_id'] for v in heads if v['kind'] == branch['kind']],
                      parent_qualifications={d['version_id']: service.eligibility(d['version_id'])['qualification']
                          for v in heads if v['kind'] == branch['kind'] for d in v['dependencies']},
                      qualifications={v['version_id']: service.eligibility(v['version_id']) for v in heads},
                      evidence_refs=sorted({e['evidence_id'] for v in heads for e in v['evidence']}))
        branch['root_switch_available'] = bool(
            _portfolio_unselected(conn) and _root_switch_available(conn, branch))
        order = cursor['priority'].get(branch['parent_id'] or 'root', [])
        branch.update(parent_branch_id=branch['parent_id'], status=branch['state'],
                      version_id=(heads[-1]['version_id'] if heads else None),
                      priority=order.index(branch['branch_id']) + 1 if branch['branch_id'] in order else None)
        if branch['active']:
            active.extend(branch['current_version_ids'])
    settings = configuration(conn)
    if settings is None:
        return {}
    ready = {}
    if settings['authorization_scope'] == PLAN_SCOPE and cursor['status'] not in TERMINAL_TARGETS:
        from .science import PolicyScienceService
        from ..research.policy import PLAN_POLICY
        from ..research.design_oversight import is_exploratory, protocol
        exploratory = is_exploratory(protocol(conn))
        mandate = PolicyScienceService(conn).mandate() or {}
        search_done = not mandate.get('require_supplementary_search') or bool(
            has_table(conn, 'jobs') and row(conn, "SELECT 1 FROM jobs WHERE kind='scout_query' AND status='done' LIMIT 1")
        )
        for branch in branches:
            if not branch['active']:
                continue
            for identity in branch['current_version_ids']:
                version = service.get_version(identity)
                qualification = branch['qualifications'][identity]
                if (version['kind'] == 'experiment_plan' and qualification.get('qualification') == 'eligible'
                        and qualification.get('review_policy_version') == PLAN_POLICY and qualification.get('review_completed')
                        and qualification.get('required_reviewers') == qualification.get('completed_reviewers') == 1
                        and version['payload']['mandate_version'] == mandate.get('mandate_version')
                        and version['payload']['proposal_version_id'] == mandate.get('plan_proposal_version_id')
                        and (settings['completion_target'] == 'plan_delivered'
                             or not exploratory or qualification.get('novelty_status') == 'contrast_supported')
                        and search_done):
                    ready = {'goal_ready_version_id': identity}
                    break
    result = {**cursor, **ready, 'protocol': PROTOCOL, 'completion_target': settings['completion_target'],
            'authorization_scope': settings['authorization_scope'], 'active_path_revision': cursor['revision'], 'active_path': path,
            'active_version_ids': active, 'branches': branches,
            'events': [json.loads(e['result_json']) for e in _events(conn)]}
    if final_review_required(conn):
        result['final_plan_review_required'] = True
    if settings['completion_target'] == 'plan_delivered' and (
            cursor.get('delivery') or ready and is_exploratory(protocol(conn))):
        for identity in active:
            version = service.get_version(identity)
            if version['kind'] == 'experiment_plan' and completeness(conn, identity)['complete']:
                result['goal_ready_version_id'] = identity
            elif result.get('goal_ready_version_id') == identity:
                result.pop('goal_ready_version_id')
    result['portfolio_unselected'] = _portfolio_unselected(conn)
    repair = dependency_repair(result)
    if repair:
        result['pending_repair'] = repair
    return result


def dependency_repair(state):
    """Find the first route bound to a superseded version on its ancestor path.

    A version change invalidates dependent work; it is not a scientific rejection.
    The proof uses immutable version identities, never Policy prose or scores.
    """
    if state.get('status') in TERMINAL_TARGETS | {'inconclusive'}:
        return None
    branches = {b['branch_id']: b for b in state.get('branches', [])}
    path = state.get('active_path', [])
    superseded = set()
    for index, identity in enumerate(path):
        branch = branches[identity]
        affected = []
        for version in branch['route_version_ids']:
            qualification = branch['qualifications'][version]
            reasons = [r for r in qualification.get('blocking_reasons', [])
                       if isinstance(r, dict) and r.get('code') == 'version_superseded' and r.get('target') in superseded]
            if qualification.get('qualification') == 'stale' and reasons:
                affected.append({'version_id': version, 'blocking_reasons': reasons})
        if affected and index:
            return {'protocol': REPAIR_PROTOCOL, 'expected_active_path_revision': state['active_path_revision'],
                    'from_branch_id': path[-1], 'ancestor_branch_id': path[index - 1],
                    'ancestor_version_ids': branches[path[index - 1]]['current_version_ids'],
                    'invalidated_branch_ids': path[index:], 'affected_versions': affected}
        superseded.update(set(branch['version_ids']) - set(branch['current_version_ids']))
    return None


def repair_path(conn, repair):
    """Append an exact, idempotent rewind without changing artifacts or Reviews."""
    request = {'operation': 'repair_dependencies', 'repair': repair}
    def change(cursor):
        if dependency_repair(view(conn)) != repair:
            raise FrameworkError('research_tree_repair_stale', 'Recompute repair from the current exact dependency path')
        for identity in repair['invalidated_branch_ids']:
            cursor['states'][identity] = 'invalidated'
        ancestor = repair['ancestor_branch_id']
        cursor.update(active_branch_id=ancestor, status='active')
        cursor['states'][ancestor] = 'active'
        return {'status': 'active', 'branch_id': ancestor, 'scientific_rejection': False,
                'invalidated_branch_ids': repair['invalidated_branch_ids']}
    return _event(conn, 'repair-dependencies:' + digest(repair), request, change)


def forward_candidates(conn, state):
    """Current direct children whose exact parents permit stage work.

    A Method branch may also contain an obsolete Proposal. Only its route head
    determines whether the Method itself can be selected and independently reviewed.
    """
    service = ResearchService(conn)
    candidates = []
    for branch in state.get('branches', []):
        if branch['parent_id'] != state.get('active_branch_id') or branch['state'] not in {'unexplored', 'invalidated'}:
            continue
        versions = [service.get_version(v) for v in branch['route_version_ids']]
        delivery = state.get('delivery')
        if (not versions or any(service._version_issues(v) for v in versions)
                or not delivery and (any(branch['qualifications'][v['version_id']]['qualification'] == 'stale' for v in versions)
                or any(service.eligibility(d['version_id'])['qualification'] != 'eligible'
                       for v in versions for d in v['dependencies']))):
            continue
        candidates.append(branch)
    return candidates


def _event(conn, key, request, mutate, *, stage_handoff=False):
    if research_rounds.scope_id(conn) != research_rounds.active_id(conn):
        raise FrameworkError('research_round_read_only', 'Historical round projections cannot mutate route state')
    if not has_table(conn, 'policy_research_tree_events'):
        raise FrameworkError('research_tree_uninitialized', 'Legacy research tree event table is not initialized')
    if research_rounds.active_id(conn):
        key = research_rounds.active_id(conn) + ':' + key
        request = research_rounds.stamp(conn, request)
    with transaction(conn), read_scope(conn, stable_transaction=True):
        saved = row(conn, 'SELECT * FROM policy_research_tree_events WHERE event_key=?', (key,))
        if saved:
            if saved['request_json'] != canonical(request):
                raise FrameworkError('idempotency_conflict', 'A route event cannot change its original decision')
            return json.loads(saved['result_json'])
        cursor = current_cursor(conn)
        if cursor['status'] in TERMINAL_TARGETS and not stage_handoff:
            raise FrameworkError('research_tree_complete', 'The first qualified route already completed this Topic')
        result = mutate(cursor)
        cursor['revision'] += 1
        result = {**request, **result, 'active_path_revision': cursor['revision']}
        _write_cursor(conn, cursor)
        conn.execute('INSERT INTO policy_research_tree_events VALUES(?,?,?,?)', (key, canonical(request), canonical(result), now()))
        return result


def begin_preparation(conn, receipt):
    """Append a stage event; preserve the prior terminal cursor in its receipt."""
    from .preparation_handoff import latest
    if latest(conn, research_rounds.scope_id(conn)) != receipt or not receipt['route_handoff']:
        raise FrameworkError('preparation_handoff_invalid', 'An original R2 stage receipt is required')
    request = {'operation': 'begin_preparation', 'execution_id': receipt['successor_execution_id'],
               'predecessor_execution_id': receipt['predecessor_execution_id'],
               'plan_version_id': receipt['plan_version_id']}
    def change(cursor):
        if cursor['status'] != 'plan_reviewed' or cursor['final_version_id'] != receipt['plan_version_id']:
            raise FrameworkError('preparation_handoff_invalid', 'The delivered route changed')
        previous = json.loads(canonical(cursor))
        cursor.update(status='active', final_version_id=None)
        cursor['states'][cursor['active_branch_id']] = 'active'
        return {'status': 'active', 'previous_cursor': previous}
    return _event(conn, 'preparation:' + receipt['successor_execution_id'], request, change, stage_handoff=True)


def register_version(conn, version, origin_version_id=None, fork=False):
    if research_rounds.scope_id(conn) != research_rounds.active_id(conn):
        raise FrameworkError('research_round_read_only', 'Historical round projections cannot register versions')
    if not enabled(conn):
        return None
    service = ResearchService(conn)
    version = service.get_version(version) if isinstance(version, str) else version
    if not research_rounds.belongs(conn, version):
        raise FrameworkError('research_round_inactive', 'Historical versions remain outside the new research tree')
    bound = branch_for(conn, version['version_id'])
    if bound:
        return bound
    if _use_v2_tree(conn) or not has_table(conn, 'policy_research_branches') or not has_table(conn, 'policy_research_tree_versions'):
        return None
    with transaction(conn):
        existing = row(conn, 'SELECT branch_id FROM policy_research_branches WHERE artifact_id=?', (version['artifact_id'],))
        parents = [branch_for(conn, d['version_id']) for d in version['dependencies']]
        parent = next((p for p in parents if p), None)
        if version['kind'] in ROUTE_KINDS:
            identity = existing['branch_id'] if existing else 'branch-' + digest(version['artifact_id'])[:28]
            if not existing:
                # Same-stage alternatives are siblings; a normal version keeps its node.
                if fork and origin_version_id:
                    origin = branch_for(conn, origin_version_id)
                    if not origin:
                        raise FrameworkError('research_tree_origin_missing', 'A scientific alternative needs its exact originating route')
                    parent = row(conn, 'SELECT parent_id FROM policy_research_branches WHERE branch_id=?', (origin,))['parent_id']
                conn.execute('INSERT INTO policy_research_branches VALUES(?,?,?,?,?,?)',
                    (identity, parent, version['artifact_id'], version['kind'], origin_version_id, now()))
        else:
            identity = parent
            if not identity:
                raise FrameworkError('research_tree_parent_missing', 'Stage outputs must retain their exact route')
        conn.execute('INSERT INTO policy_research_tree_versions VALUES(?,?)', (version['version_id'], identity))
        # A new independent root Idea becomes the reviewed focus while the
        # portfolio is still exploring. The previous qualified root keeps its
        # active state; only the review focus moves, so nothing is abandoned.
        if (version['kind'] == 'idea' and parent is None and not existing
                and _portfolio_unselected(conn)):
            cursor = current_cursor(conn)
            cursor['active_branch_id'] = identity
            cursor['states'][identity] = 'active'
            cursor['status'] = 'active'
            cursor['revision'] = int(cursor.get('revision') or 0) + 1
            _write_cursor(conn, cursor)
    return identity


def sync(conn):
    if not enabled(conn):
        return
    if _use_v2_tree(conn) or not has_table(conn, 'policy_research_branches') or not has_table(conn, 'policy_research_tree_versions'):
        return
    if not has_table(conn, 'research_versions'):
        return
    service = ResearchService(conn)
    predicate, parameters = research_rounds.version_predicate(conn, 'v')
    for item in rows(conn, 'SELECT version_id FROM research_versions v WHERE ' + predicate + ' ORDER BY rowid', parameters):
        if not branch_for(conn, item['version_id']):
            register_version(conn, service.get_version(item['version_id']))


def _stopped_obsolete_design(conn, job_id):
    """Legacy compatibility predicate (no longer coupled to retained_liabilities)."""
    return False


def activate(conn, branch_or_version, *, reason, idempotency_key, priority=(), program=False):
    branch_id = branch_for(conn, branch_or_version) or branch_or_version
    request = {'operation': 'activate', 'branch_id': branch_id, 'reason': reason, 'priority': list(priority), 'program': program}
    def change(cursor):
        branch = next((b for b in _branches(conn) if b['branch_id'] == branch_id), None)
        if not branch or len(reason.strip()) < 3:
            raise FrameworkError('research_tree_branch_invalid', 'Choose a persisted route and record its scientific basis')
        current = cursor['active_branch_id']
        if current == branch_id and cursor['status'] == 'active':
            raise FrameworkError('research_tree_path_active', 'The chosen route already owns the active research path')
        root_switch = _root_switch_available(conn, branch)
        if current and current != branch_id and branch['parent_id'] != current and not root_switch:
            raise FrameworkError('research_tree_path_active', 'Finish or scientifically backtrack the current path before another route')
        if cursor['states'].get(branch_id) in {'abandoned', 'exhausted'}:
            raise FrameworkError('research_tree_branch_closed', 'An abandoned route cannot be silently reopened')
        service = ResearchService(conn)
        route = service.head(branch['artifact_id'])
        if not route or service._version_issues(route):
            raise FrameworkError('research_tree_stale_branch', 'Revise the exact dependencies before selecting an invalidated route')
        if not cursor.get('delivery') and any(service.eligibility(d['version_id'])['qualification'] != 'eligible' for d in route['dependencies']):
            raise FrameworkError('parent_ineligible', 'Requalify the exact ancestor before selecting its descendant')
        ordered = [branch_for(conn, v) or v for v in priority]
        siblings = [b for b in _branches(conn) if b['parent_id'] == branch['parent_id']]
        ids = {b['branch_id'] for b in siblings}
        if len(ordered) != len(set(ordered)) or set(ordered) - ids:
            raise FrameworkError('research_tree_priority_invalid', 'Priority may contain distinct siblings only')
        if ordered and ordered[0] != branch_id:
            raise FrameworkError('research_tree_priority_invalid', 'The selected route must have first priority')
        cursor['priority'][branch['parent_id'] or 'root'] = [branch_id, *[v for v in ordered if v != branch_id],
            *[b['branch_id'] for b in siblings if b['branch_id'] not in {branch_id, *ordered}]]
        cursor.update(active_branch_id=branch_id, status='active')
        cursor['states'][branch_id] = 'active'
        return {'status': 'active', 'branch_id': branch_id}
    return _event(conn, idempotency_key, request, change)


def scientific_basis(conn, branch_id, basis):
    service = ResearchService(conn)
    if has_table(conn, 'policy_research_tree_versions') and not _use_v2_tree(conn):
        versions = [service.get_version(r['version_id']) for r in rows(conn,
            'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=?', (branch_id,))]
    elif has_table(conn, 'research_tree_checkpoints'):
        versions = [service.get_version(r['version_id']) for r in rows(conn,
            'SELECT DISTINCT version_id FROM research_tree_checkpoints WHERE branch_id=? AND version_id IS NOT NULL', (branch_id,))]
    else:
        versions = []
    versions = [v for v in versions if v is not None]
    kind, reference = basis.get('kind'), basis.get('reference')
    if kind == 'review_rejection':
        from ..research.reviews import get_bundle, evaluate_bundle
        bundle = get_bundle(conn, reference)
        matching = next((v for v in versions if bundle and v['version_id'] == bundle['binding']['version_id']), None)
        assessment = evaluate_bundle(conn, reference) if matching else {}
        qualification = service.eligibility(matching['version_id']) if matching else {}
        # Insufficient evidence and ordinary revision requests are not route rejection.
        rejected = {'misaligned', 'contradicted', 'reject', 'rejected', 'invalid'}
        judgments = [item.get('verdict') for attempt in (bundle or {}).get('attempts', [])
                     for item in (attempt.get('result') or {}).get('items', {}).values()]
        if (not matching or service._version_issues(matching) or not assessment.get('review_completed')
                or qualification.get('qualification') != 'ineligible' or qualification.get('review_bundle_id') != reference
                or assessment.get('status') != 'blocked' or not set(judgments) & rejected):
            raise FrameworkError('research_tree_scientific_basis_invalid', 'An exact independent explicit rejection is required')
    elif kind == 'stagnation':
        from .science import PolicyScienceService
        science = PolicyScienceService(conn)
        window = next((w for w in science.progress()['strategy_windows'] if w['window_id'] == reference), None)
        if not window or not window['closed'] or window['family_id'] not in {science.family_for(v['version_id']) for v in versions}:
            raise FrameworkError('research_tree_scientific_basis_invalid', 'Use an existing independently checked closed strategy window')
    elif kind == 'new_evidence':
        from .science import PolicyScienceService
        science = PolicyScienceService(conn)
        saved = row(conn, "SELECT result FROM jobs WHERE job_id=? AND kind='policy_assess_evidence' AND phase='policy_actions' AND status='done'", (reference,)) if has_table(conn, 'jobs') else None
        assessment = json.loads(saved['result']) if saved and saved['result'] else None
        binding = (assessment or {}).get('binding', {})
        if (not assessment or not science._assessment_content(assessment)
                or binding.get('contract_version') != (service.current_contract() or {}).get('version_id')
                or binding.get('target_version') and binding['target_version'] not in {v['version_id'] for v in versions}):
            raise FrameworkError('research_tree_scientific_basis_invalid', 'Use a current stored evidence assessment for the exact route')
        from .science import _normalize, EVIDENCE_IDENTITIES
        fingerprint = lambda evidence: digest(_normalize(evidence, strip=EVIDENCE_IDENTITIES))
        known = {fingerprint(e) for v in versions for e in v['evidence']}
        if not assessment or not any(a.get('verdict') == 'contradicts' and any(fingerprint(service._evidence(e)) not in known for e in a.get('evidence_refs', [])) for a in assessment.get('assessments', [])):
            raise FrameworkError('research_tree_scientific_basis_invalid', 'New contradictory evidence must have a stored assessment against this route')
        allowed = {science.family_for(v['version_id']) for v in versions}
        problems = {p['problem_id'] for p in science._values('policy_science_problems') if p.get('family_id') in allowed}
        if not any(a.get('problem_id') in problems for a in assessment['assessments']):
            raise FrameworkError('research_tree_scientific_basis_invalid', 'Evidence assessment must address this route')
    else:
        raise FrameworkError('research_tree_scientific_basis_invalid', 'Technical, resource, budget and unknown waits never authorize scientific backtracking')
    return basis


def backtrack(conn, *, reason, basis, idempotency_key):
    request = {'operation': 'backtrack', 'reason': reason, 'basis': basis}
    def change(cursor):
        current = cursor['active_branch_id']
        if not current or len(reason.strip()) < 3:
            raise FrameworkError('research_tree_branch_invalid', 'Backtracking needs the current path and scientific rationale')
        scientific_basis(conn, current, basis)
        branches = {b['branch_id']: b for b in _branches(conn)}
        state = view(conn)
        abandoned = current
        while current:
            cursor['states'][current] = 'abandoned' if current == abandoned else 'exhausted'
            parent = branches[current]['parent_id']
            frontier = {**state, 'active_branch_id': parent, 'branches': [
                {**b, 'state': cursor['states'].get(b['branch_id'], 'unexplored')} for b in state['branches']]}
            siblings = [b['branch_id'] for b in forward_candidates(conn, frontier)]
            ranked = cursor['priority'].get(parent or 'root', [])
            siblings.sort(key=lambda b: ranked.index(b) if b in ranked else len(ranked) + list(branches).index(b))
            if siblings:
                selected = siblings[0]
                cursor.update(active_branch_id=selected, status='active')
                cursor['states'][selected] = 'active'
                return {'status': 'active', 'abandoned_branch_id': abandoned, 'branch_id': selected, 'backtracked_to': parent}
            current = parent
        cursor.update(active_branch_id=None, status='inconclusive')
        return {'status': 'inconclusive', 'abandoned_branch_id': abandoned, 'branch_id': None}
    return _event(conn, idempotency_key, request, change)


def focus_selected_winner(conn, version_id, *, step_id=None):
    """Point the active path at the portfolio winner selected by policy.

    The selection promotion is already committed when this runs. Re-focusing
    the route is therefore a deterministic follow-up rather than a dispatch of
    new work, and it is recorded as an immutable route event.
    """
    branch_id = branch_for(conn, version_id)
    if not branch_id:
        raise FrameworkError('research_tree_branch_missing', 'The selected portfolio winner needs an exact research route')
    # The request stays stable across crash retries; the first observed step
    # remains in the frozen event result for audit.
    request = {'operation': 'select_portfolio_winner', 'version_id': version_id}

    def change(cursor):
        cursor.update(active_branch_id=branch_id, status='active')
        cursor['states'][branch_id] = 'active'
        return {'status': 'active', 'branch_id': branch_id, 'version_id': version_id,
                'step_id': step_id}

    return _event(conn, 'select-portfolio-winner:' + version_id, request, change)


def complete(conn, conclusion):
    request = {'operation': 'complete', 'conclusion_id': conclusion['conclusion_id'], 'version_id': conclusion.get('version_id')}
    def change(cursor):
        stored = row(conn, 'SELECT data_json FROM policy_science_conclusions WHERE conclusion_id=?', (conclusion['conclusion_id'],)) if has_table(conn, 'policy_science_conclusions') else None
        state = view(conn)
        target = completion_target(state)
        if not stored or json.loads(stored['data_json']) != conclusion or conclusion.get('status') != target:
            raise FrameworkError('research_tree_completion_invalid', 'Completion must use the authoritative conclusion for the frozen route goal')
        if conclusion.get('version_id') not in state['active_version_ids']:
            raise FrameworkError('research_tree_completion_invalid', 'Only the active exact path may complete')
        from .science import PolicyScienceService
        science = PolicyScienceService(conn)
        if not science._conclusion_applicable(conclusion):
            raise FrameworkError('research_tree_completion_invalid', 'The frozen route goal must still pass its exact Gate')
        if target == 'plan_reviewed':
            from ..research.policy import PLAN_POLICY
            research = ResearchService(conn)
            plan = research.get_version(conclusion['version_id'])
            mandate = science.mandate() or {}
            qualification = research.eligibility(conclusion['version_id'])
            if (not plan or plan['kind'] != 'experiment_plan' or research._version_issues(plan)
                    or plan['payload']['mandate_version'] != mandate.get('mandate_version')
                    or plan['payload']['proposal_version_id'] != mandate.get('plan_proposal_version_id')
                    or qualification.get('review_policy_version') != PLAN_POLICY
                    or qualification.get('qualification') != 'eligible' or not qualification.get('review_completed')
                    or qualification.get('required_reviewers') != 1 or qualification.get('completed_reviewers') != 1
                    or qualification.get('review_bundle_id') != conclusion.get('review_bundle_id')):
                raise FrameworkError('research_tree_completion_invalid', 'Plan completion retains its exact qualified version and independent Review')
        cursor.update(status=target, final_version_id=conclusion['version_id'])
        cursor['states'][cursor['active_branch_id']] = target
        return {'status': target, 'version_id': conclusion['version_id']}
    return _event(conn, 'complete:' + conclusion['conclusion_id'], request, change)


def action_errors(state, decision):
    if not state:
        return []
    action, params = decision.get('action'), decision.get('parameters') or {}
    if state['status'] in TERMINAL_TARGETS:
        return [] if action == 'inspect' else ['research_tree_complete']
    if action == 'conclude' and state.get('pending_repair'):
        return ['research_tree_repair_required']
    target = completion_target(state)
    if state.get('goal_ready_version_id'):
        if action == 'inspect' or (action == 'conclude' and params.get('status') == target
                and decision.get('target_version') == state['goal_ready_version_id']):
            return []
        return ['research_tree_goal_ready']
    if target in {'plan_reviewed', 'plan_delivered'}:
        from .science_models import EXPERIMENT_ACTIONS
        if action in EXPERIMENT_ACTIONS or action == 'author_artifact' and decision.get('artifact_kind') in {'result_assessment', 'study_synthesis'}:
            return ['research_tree_plan_only']
    if action == 'focus_candidate':
        if params.get('tree_operation') == 'backtrack':
            return [] if state['active_branch_id'] else ['research_tree_branch_invalid']
        branch = next((b for b in state['branches'] if decision.get('target_version') in b['current_version_ids']), None)
        if (branch and state.get('active_branch_id') == branch['branch_id']
                and state.get('status') == 'active'):
            return ['research_tree_path_active']
        root_switch = bool(state.get('portfolio_unselected') and branch
                           and branch.get('root_switch_available'))
        states = {'unexplored', 'invalidated', 'active'} if root_switch else {'unexplored', 'invalidated'}
        if (not branch or branch['state'] not in states
                or (state['active_branch_id'] and branch['parent_id'] != state['active_branch_id']
                    and not root_switch)):
            return ['research_tree_path_active']
        if any(branch['qualifications'][v]['qualification'] == 'stale'
               for v in branch.get('route_version_ids', branch['current_version_ids'])):
            return ['stale_dependencies']
        return ['parent_ineligible'] if any(q != 'eligible' for q in branch.get('parent_qualifications', {}).values()) else []
    if action in {'inspect', 'request_user_input', 'seek_evidence', 'admit_evidence', 'assess_evidence', 'organize_evidence'}:
        return []
    if action in {'review_portfolio', 'compare_candidates'}:
        current = {
            version_id
            for branch in state.get('branches', [])
            if branch.get('state') not in {'abandoned', 'exhausted'}
            for version_id in branch.get('current_version_ids', [])
        }
        parents = set(decision.get('parent_versions', []))
        single_fallback = bool(state.get('portfolio_unselected') and len(parents) == 1)
        if not parents or not parents <= current or (len(parents) < 2 and not single_fallback):
            return ['research_tree_inactive_path']
        return []
    if action == 'author_artifact' and decision.get('artifact_kind') == 'idea' and not decision.get('target_version'):
        return [] if state['status'] != 'inconclusive' else ['research_tree_exhausted']
    if (action == 'select_candidate' and params.get('operation') != 'withdraw'
            and state.get('portfolio_unselected')):
        # The deterministic portfolio winner can be selected while another
        # root Idea is the review focus; its eligibility and winner identity
        # are enforced by the action contract and the promotion service.
        branch = next((b for b in state['branches']
                       if decision.get('target_version') in b['current_version_ids']), None)
        if (branch and branch['kind'] == 'idea' and branch['parent_id'] is None
                and branch['state'] not in {'abandoned', 'exhausted'}):
            return []
    scope = {v for v in [decision.get('target_version'), *decision.get('parent_versions', [])] if v}
    if scope and not scope <= set(state['active_version_ids']):
        return ['research_tree_inactive_path']
    if action == 'conclude':
        status = params.get('status')
        if status in {'proposal_reviewed', 'design_ready', 'plan_reviewed', 'plan_delivered', 'preparation_ready', 'direction_abandoned'} and status != target:
            return ['research_tree_continue_to_preparation' if target == 'preparation_ready' else 'research_tree_continue_to_plan']
    return [] if state['active_branch_id'] or action == 'conclude' else ['research_tree_select_path']


def check_action(conn, decision):
    if not in_execution(conn):
        return
    state = view(conn)
    if decision.get('expected_active_path_revision') is not None and decision['expected_active_path_revision'] != state['revision']:
        raise FrameworkError('stale_snapshot', 'The active research path changed')
    errors = action_errors(state, decision)
    if errors:
        raise FrameworkError(errors[0], 'Policy must advance one active research path')
    if decision.get('action') == 'author_artifact' and decision.get('parameters', {}).get('fork'):
        from .science import PolicyScienceService
        origin = branch_for(conn, decision.get('target_version'))
        branch = next((b for b in state['branches'] if b['branch_id'] == origin), None)
        siblings = [b for b in state['branches'] if branch and b['parent_id'] == branch['parent_id'] and b['state'] not in {'abandoned','exhausted'}]
        if len(siblings) >= (PolicyScienceService(conn).mandate() or {}).get('candidate_max', 3):
            raise FrameworkError('candidate_capacity', 'Scientific alternatives share the existing candidate capacity')


def branch_metadata(conn):
    """Round-scoped route directory without eligibility or history bodies."""
    return _branches(conn)


def v2_view(conn, execution_id: str, *, round_id: str | None = None) -> dict:
    """Thin compatibility facade exposing tree-pipeline/v2 state from tree_store."""
    from . import tree_store
    tree_store.ensure_tree_schema(conn)
    branches = tree_store.list_branches(conn, execution_id, round_id=round_id)
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=round_id)
    triggers = tree_store.list_reopen_triggers(conn, execution_id, round_id=round_id)
    return {
        'protocol': V2_PROTOCOL,
        'execution_id': execution_id,
        'round_id': round_id,
        'branches': branches,
        'checkpoints': checkpoints,
        'reopen_triggers': triggers,
        'total_branches': len(branches),
    }


def create_v2_engine(workspace, config=None, **kwargs):
    """Thin facade factory constructing TreePipelineEngine."""
    from .tree_engine import TreePipelineEngine
    return TreePipelineEngine(workspace, config=config, **kwargs)


RESERVE_POLICY = 'budget-reserve/v1'
DELIVERY_KINDS = ('idea', 'method', 'proposal', 'experiment_plan')


def validate_closeout_config(config):
    policy = (config or {}).get('plan_closeout_policy')
    if policy is not None and (
        policy != RESERVE_POLICY
        or config.get('authorization_scope') != 'research_plan'
        or (config.get('research_tree') or {}).get('completion_target') != 'plan_delivered'
        or config.get('final_plan_review_required') is not True
    ):
        raise FrameworkError(
            'plan_closeout_authorization_invalid',
            'Budget reserve closeout requires explicit complete delivery and final independent Review',
        )


def final_review_required(conn):
    """Read only the owning execution's explicit frozen delivery constraint."""
    return bool((configuration(conn) or {}).get('final_plan_review_required'))


def closing(conn):
    return current_cursor(conn).get('delivery') if enabled(conn) else None


def compatible_chain(versions):
    """A draft may be unqualified; its exact upstream identities must agree."""
    by_kind = {
        v['kind']: v
        for v in versions
        if v.get('eligibility', {}).get('qualification') != 'stale'
        or (
            v.get('eligibility', {}).get('blocking_reasons')
            and all(
                isinstance(reason, dict) and reason.get('code') == 'parent_ineligible'
                for reason in v.get('eligibility', {}).get('blocking_reasons', [])
            )
        )
    }
    result = {}
    for index, kind in enumerate(DELIVERY_KINDS):
        version = by_kind.get(kind)
        if not version:
            break
        if index:
            parents = {d['version_id'] for d in version.get('dependencies', [])}
            if result[DELIVERY_KINDS[index - 1]]['version_id'] not in parents or not parents <= {
                v['version_id'] for v in result.values()
            }:
                break
        result[kind] = version
    return result


def current_chain(conn):
    if not enabled(conn):
        return {}
    cursor = current_cursor(conn)
    branches = {b['branch_id']: b for b in _branches(conn)}
    path = _path(branches, cursor['active_branch_id'])
    service, result = ResearchService(conn), {}
    has_legacy_versions = has_table(conn, 'policy_research_tree_versions') and not _use_v2_tree(conn)
    for identity in path:
        if has_legacy_versions:
            version_ids = [
                binding[0]
                for binding in conn.execute(
                    'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=? ORDER BY rowid',
                    (identity,),
                )
            ]
        elif has_table(conn, 'research_tree_checkpoints'):
            version_ids = [
                binding[0]
                for binding in conn.execute(
                    'SELECT version_id FROM research_tree_checkpoints WHERE branch_id=? AND version_id IS NOT NULL ORDER BY rowid',
                    (identity,),
                )
            ]
        else:
            version_ids = []
        for vid in version_ids:
            version = service.get_version(vid)
            if version and not service._version_issues(version):
                result[version['kind']] = version
    return compatible_chain(result.values())


def draft_authority(conn, kind, parents, *, execution_id=None):
    """Only the next missing stage in this frozen closing route may use drafts."""
    from ..execution.context import current_context

    receipt = closing(conn)
    context = current_context(conn)
    if not receipt or not context or context['execution_id'] != receipt['execution_id']:
        return None
    if execution_id and execution_id != context['execution_id']:
        return None
    if current_cursor(conn)['status'] in TERMINAL_TARGETS:
        return None
    chain = current_chain(conn)
    missing = next((k for k in DELIVERY_KINDS if k not in chain), None)
    if kind != missing or kind == 'idea':
        return None
    expected = chain[DELIVERY_KINDS[DELIVERY_KINDS.index(kind) - 1]]['version_id']
    return receipt if list(parents) == [expected] else None


def completeness(conn, version_id):
    from ..experiments.models import ExperimentPlan

    service, chain, pending = ResearchService(conn), {}, [version_id]
    while pending:
        identity = pending.pop()
        version = service.get_version(identity)
        if not version or service._version_issues(version):
            return {'complete': False, 'reason': 'missing_or_stale_version', 'version_id': identity}
        if version['kind'] in chain:
            if chain[version['kind']]['version_id'] != identity:
                return {'complete': False, 'reason': 'incompatible_scientific_chain'}
            continue
        chain[version['kind']] = version
        pending.extend(d['version_id'] for d in version['dependencies'])
    if set(chain) != set(DELIVERY_KINDS):
        return {'complete': False, 'reason': 'incomplete_author_chain'}
    plan = ExperimentPlan.model_validate(chain['experiment_plan']['payload']).model_dump(mode='json')
    required = ('objective', 'hypothesis', 'conditions', 'protocol', 'analysis', 'decision_rules', 'resource_requirements')
    if any(not plan.get(k) for k in required) or not chain['proposal']['payload'].get('method'):
        return {'complete': False, 'reason': 'missing_plan_section'}
    qualifications = {k: service.eligibility(v['version_id']) for k, v in chain.items()}
    from ..research.design_oversight import is_exploratory, novelty_review, protocol

    exploratory = is_exploratory(protocol(conn))
    plan_qualification = qualifications['experiment_plan']
    if (exploratory or final_review_required(conn)) and not plan_qualification.get('review_completed'):
        return {'complete': False, 'reason': 'final_plan_review_required'}
    novelty = plan_qualification.get('novelty_status', 'unconfirmed')
    if exploratory and 'novelty_status' not in plan_qualification:
        from ..research.reviews import evaluate_bundle

        novelty = novelty_review(evaluate_bundle(conn, plan_qualification.get('review_bundle_id')))
    if exploratory and (novelty == 'duplicate' or qualifications['method'].get('novelty_status') == 'duplicate'):
        return {'complete': False, 'reason': 'duplicate_contribution'}
    if exploratory:
        from .science import PolicyScienceService
        from ..research.candidate_comparison import project_status

        status = project_status(conn, service, PolicyScienceService(conn).mandate(), service.snapshot()['artifacts'])
        if not status or chain['idea']['version_id'] not in status['eligible_version_ids']:
            return {'complete': False, 'reason': 'candidate_comparison_selection_required'}
    return {
        'complete': True,
        'version_id': version_id,
        'chain': {k: v['version_id'] for k, v in chain.items()},
        **({'novelty_status': novelty, 'innovation_supported': novelty == 'contrast_supported'} if exploratory else {}),
        'scientific_qualification': qualifications['experiment_plan']['qualification'],
        'review_completed': bool(qualifications['experiment_plan'].get('review_completed')),
        'unresolved': [
            {
                'kind': k,
                'version_id': chain[k]['version_id'],
                'qualification': q,
                'requirements': chain[k]['requirements'],
                'limitations': chain[k]['payload'].get('limitations', []),
            }
            for k, q in qualifications.items()
        ],
        'execution_authorized': False,
        'empirically_validated': False,
    }
