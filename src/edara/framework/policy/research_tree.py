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
REPAIR_PROTOCOL = 'research-route-repair/v1'
SCOPE = 'research_preparation'
PLAN_SCOPE = 'research_plan'
TARGETS = {SCOPE: 'preparation_ready', PLAN_SCOPE: 'plan_reviewed'}
TERMINAL_TARGETS = frozenset({*TARGETS.values(), 'plan_delivered'})
ROUTE_KINDS = {'idea', 'method', 'experiment_plan'}


def validate_config(config):
    if 'final_plan_review_required' in config and type(config['final_plan_review_required']) is not bool:
        raise FrameworkError('research_tree_authorization_invalid', 'Final Plan Review constraint must be an explicit boolean')
    settings = config.get('research_tree')
    scope = config.get('authorization_scope')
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


def _round_tree(conn):
    identity = research_rounds.scope_id(conn)
    return row(conn, 'SELECT * FROM policy_research_round_tree WHERE round_id=?', (identity,)) if identity else None


def current_cursor(conn):
    scoped = _round_tree(conn)
    saved = scoped['cursor_json'] if scoped else row(conn, 'SELECT data_json FROM policy_research_tree_cursor WHERE singleton=1')['data_json']
    return json.loads(saved)


def _write_cursor(conn, value):
    scoped = _round_tree(conn)
    if scoped:
        conn.execute('UPDATE policy_research_round_tree SET cursor_json=? WHERE round_id=?', (canonical(value), scoped['round_id']))
    else:
        conn.execute('UPDATE policy_research_tree_cursor SET data_json=? WHERE singleton=1', (canonical(value),))


def _branches(conn):
    if not has_table(conn, 'policy_research_branches'):
        return []
    values = rows(conn, 'SELECT * FROM policy_research_branches ORDER BY rowid')
    identity = research_rounds.scope_id(conn)
    if research_rounds.active_id(conn) is not None:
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
    scoped = _round_tree(conn)
    saved = json.loads(scoped['config_json'] if scoped else row(conn, 'SELECT data_json FROM policy_research_tree_config WHERE singleton=1')['data_json'])
    from .preparation_handoff import latest
    stage = latest(conn, research_rounds.scope_id(conn))
    if stage and stage['route_handoff']:
        saved = stage['route_config']
    from ..execution.retained_liabilities import effective_execution_id
    origin = saved.get('execution_id')
    return {**saved, 'origin_execution_id': origin, 'execution_id': effective_execution_id(conn, origin)}


def completion_target(state):
    return state.get('completion_target', TARGETS[SCOPE])


def _same_authority(saved, config):
    return (saved.get('protocol') == config['research_tree']['protocol'] and
            saved.get('completion_target') == config['research_tree']['completion_target'] and
            saved.get('authorization_scope') == config['authorization_scope'] and
            (not saved.get('execution_id') or
             saved.get('final_plan_review_required', False) == config.get('final_plan_review_required', False)))


def enabled(conn):
    return bool(_round_tree(conn) or has_table(conn, 'policy_research_tree_config') and row(conn, 'SELECT 1 FROM policy_research_tree_config'))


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
        if (configuration(conn)['authorization_scope'] == PLAN_SCOPE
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
    if execution_id:
        from ..execution.service import RuntimeService
        execution = RuntimeService(conn).get_execution(execution_id)
        if (not execution or not validate_config(execution['config'])
                or config['research_tree'] != execution['config']['research_tree']
                or config['authorization_scope'] != execution['config']['authorization_scope']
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
            conn.execute('INSERT OR IGNORE INTO policy_research_tree_config VALUES(1,?)', (canonical({**config['research_tree'], 'authorization_scope': config['authorization_scope'], 'execution_id': execution_id,
                **({'final_plan_review_required':True} if config.get('final_plan_review_required') else {})}),))
            conn.execute('INSERT OR IGNORE INTO policy_research_tree_cursor VALUES(1,?)',
                (canonical({'revision': 0, 'active_branch_id': None, 'status': 'selecting', 'states': {}, 'priority': {}, 'final_version_id': None}),))
        for table in ('policy_research_branches', 'policy_research_tree_versions', 'policy_research_tree_events'):
            for action in ('UPDATE', 'DELETE'):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable research route'); END")
    return view(conn)


def branch_for(conn, version_id):
    if research_rounds.active_id(conn) is not None and research_rounds.version_round(ResearchService(conn).get_version(version_id)) != research_rounds.scope_id(conn):
        return None
    binding = row(conn, 'SELECT branch_id FROM policy_research_tree_versions WHERE version_id=?', (version_id,)) if enabled(conn) else None
    return binding['branch_id'] if binding else None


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


@scoped_read
def view(conn):
    if not enabled(conn):
        return {}
    cursor = current_cursor(conn)
    branches = _branches(conn)
    by_id = {b['branch_id']: b for b in branches}
    path = _path(by_id, cursor['active_branch_id'])
    service = ResearchService(conn)
    active = []
    for branch in branches:
        versions = [service.get_version(r['version_id']) for r in rows(conn,
            'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=? ORDER BY rowid', (branch['branch_id'],))]
        heads = [v for v in versions if service.head(v['artifact_id'])['version_id'] == v['version_id']]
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
    ready = {}
    if settings['authorization_scope'] == PLAN_SCOPE and cursor['status'] not in TERMINAL_TARGETS:
        from .science import PolicyScienceService
        from .run_requirements import completion
        from ..research.policy import PLAN_POLICY
        from ..research.design_oversight import is_exploratory, protocol
        exploratory = is_exploratory(protocol(conn))
        mandate = PolicyScienceService(conn).mandate() or {}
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
                        and (not mandate.get('require_supplementary_search') or completion(conn, mandate)['search_completed'])):
                    ready = {'goal_ready_version_id': identity}
                    break
    result = {**cursor, **ready, 'protocol': PROTOCOL, 'completion_target': settings['completion_target'],
            'authorization_scope': settings['authorization_scope'], 'active_path_revision': cursor['revision'], 'active_path': path,
            'active_version_ids': active, 'branches': branches,
            'events': [json.loads(e['result_json']) for e in _events(conn)]}
    from .plan_completion import final_review_required
    if final_review_required(conn):
        result['final_plan_review_required'] = True
    if settings['completion_target'] == 'plan_delivered' and (
            cursor.get('delivery') or ready and is_exploratory(protocol(conn))):
        from .plan_completion import completeness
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
        _no_pending(conn)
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
    service = ResearchService(conn)
    predicate, parameters = research_rounds.version_predicate(conn, 'v')
    for item in rows(conn, 'SELECT version_id FROM research_versions v WHERE ' + predicate + ' ORDER BY rowid', parameters):
        if not branch_for(conn, item['version_id']):
            register_version(conn, service.get_version(item['version_id']))


def _resolved_source_failure(conn, job):
    """Recognize completed repair or reviewed exclusion; retain original errors."""
    if job['kind'] == 'admission_download':
        from .topic_core_materials import reviewed_source_exclusion
        from .source_reading import resolved_acquisition_failure
        return reviewed_source_exclusion(conn,job['job_id']) or resolved_acquisition_failure(conn,job['job_id'])
    if job['kind'] not in {'link', 'policy_admit_evidence'}:
        return False
    descendants = rows(conn, 'WITH RECURSIVE owned(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j JOIN owned p ON j.parent_job_id=p.job_id) SELECT j.* FROM jobs j JOIN owned o ON o.job_id=j.job_id', (job['job_id'],))
    ids = tuple(x['job_id'] for x in descendants)
    if not ids:
        return False
    from ..execution.retained_liabilities import unresolved
    if unresolved(conn, job_ids=ids, include_not_sent=True):
        return False
    blocked = [x for x in descendants if x['status'] in {'blocked','waiting'}]
    if any(x['kind'] not in {'link','policy_admit_evidence'} for x in blocked):
        return False
    links = [x for x in blocked if x['kind'] == 'link']
    if not links:
        return False
    from ..p1a.agents import source_relation_repair_status
    for link in links:
        calls = rows(conn, 'SELECT operation_id FROM execution_operations WHERE job_id=?', (link['job_id'],))
        if not calls:
            return False
        for call in calls:
            proof = source_relation_repair_status(conn, call['operation_id'])
            if not proof or proof.get('status') != 'resolved_by_new_task':
                return False
            if job['kind'] == 'policy_admit_evidence':
                cursor, seen, admitted = proof.get('new_job_id'), set(), False
                while cursor and cursor not in seen:
                    seen.add(cursor)
                    current = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (cursor,))
                    if not current:
                        break
                    result = json.loads(current.get('result') or '{}')
                    if (current['kind'] == 'policy_admit_evidence' and current['status'] == 'done'
                            and result.get('status') == 'admitted' and result.get('paper_id') == link['paper_id']):
                        admitted = True
                        break
                    cursor = current.get('parent_job_id')
                if not admitted:
                    return False
    return True


def _stopped_obsolete_design(conn, job_id):
    """A prior contract's stopped design work cannot qualify or block new science."""
    from ..execution.service import RuntimeService
    from ..execution.retained_liabilities import unresolved
    from ..execution.store import has_table
    if not has_table(conn, 'execution_state'):
        return False
    action = row(conn, 'WITH RECURSIVE a AS (SELECT * FROM jobs WHERE job_id=? UNION ALL '
        'SELECT j.* FROM jobs j JOIN a ON j.job_id=a.parent_job_id AND j.execution_id=a.execution_id) '
        "SELECT * FROM a WHERE kind IN ('policy_author_artifact','policy_review_version') LIMIT 1", (job_id,))
    if not action:
        return False
    owner = RuntimeService(conn).get_execution(action['execution_id'])
    if (not owner or owner['status'] != 'stopped' or owner['desired_control'] != 'stop'
            or owner['control_revision'] != owner['acknowledged_revision'] or owner['inflight']
            or owner['budget']['outstanding_hold_microusd']):
        return False
    decision = json.loads(action['payload']).get('decision') or {}
    service = ResearchService(conn)
    target = service.get_version(decision.get('target_version')) if decision.get('target_version') else None
    if (not target or target['kind'] not in {'idea','method','proposal','experiment_plan'}
            or decision.get('contract_version') != target['topic_contract_version']
            or not any(i.get('code') == 'contract_superseded' for i in service._version_issues(target))):
        return False
    branch = rows(conn, 'WITH RECURSIVE b AS (SELECT * FROM jobs WHERE job_id=? UNION ALL '
        'SELECT j.* FROM jobs j JOIN b ON j.parent_job_id=b.job_id) SELECT * FROM b', (action['job_id'],))
    if any(j['execution_id'] != owner['execution_id'] or j['status'] in {'running','queued','reserved'} for j in branch):
        return False
    ids = [j['job_id'] for j in branch]
    if unresolved(conn, include_not_sent=True, job_ids=ids):
        return False
    marks = ','.join('?' for _ in ids)
    return not row(conn, f'SELECT 1 FROM calls WHERE job_id IN ({marks}) AND held_microusd>0 LIMIT 1', tuple(ids))


def _no_pending(conn, *, retained_review_jobs=()):
    from ..execution.retained_liabilities import active_config, validated_operation_ids, unresolved
    covered = validated_operation_ids(conn, active_config(conn))
    if unresolved(conn, covered=covered):
        raise FrameworkError('research_tree_waiting', 'Recover the original unknown operation before changing research routes')
    delivery = (current_cursor(conn).get('delivery')
                if research_rounds.scope_id(conn) == research_rounds.active_id(conn) and enabled(conn) else None)
    retained_review_jobs = set(retained_review_jobs) | {
        j['job_id'] for d in (delivery or {}).get('deferred_reviews', []) for j in d['jobs']}
    def superseded_design_task(job):
        if job['kind'] != 'experiment_preparation' or not has_table(conn, 'experiment_design_resolutions'):
            return False
        from ..experiments.tasks import active_view
        from ..experiments import store as experiment_store
        task = next((item for item in active_view(conn) if item['task_id'] == job['job_id']), None)
        if not task or task['effective_state'] != 'superseded' or task.get('wait_reason') != 'design':
            return False
        service = ResearchService(conn)
        original = service.get_version(task['plan_version_id'])
        if not original:
            return False
        head, lineage = service.head(original['artifact_id']), set()
        while head and head['version_id'] not in lineage:
            lineage.add(head['version_id'])
            head = service.get_version(head['parent_version_id']) if head.get('parent_version_id') else None
        resolved = any(item.get('disposition') == 'new_plan' and item.get('task_id') == job['job_id']
            and item.get('plan_version_id') == task['plan_version_id']
            and item.get('source_job_id') == (task.get('outcome') or {}).get('source_job_id')
            and item.get('version_id') in lineage - {task['plan_version_id']}
            for item in experiment_store.values(conn, 'design_resolutions', task_id=job['job_id']))
        if not resolved:
            return False
        owned = {item['job_id'] for item in rows(conn, 'WITH RECURSIVE owned(job_id) AS (SELECT ? '
            'UNION SELECT j.job_id FROM jobs j JOIN owned p ON j.parent_job_id=p.job_id) '
            'SELECT job_id FROM owned', (job['job_id'],))}
        placeholders = ','.join('?' for _ in owned)
        if has_table(conn, 'execution_attempts') and row(conn,
                'SELECT 1 FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id '
                f'WHERE (a.job_id IN ({placeholders}) OR o.job_id IN ({placeholders})) AND a.held_microusd>0 LIMIT 1',
                (*owned, *owned)):
            return False
        if has_table(conn, 'calls') and row(conn,
                f'SELECT 1 FROM calls WHERE job_id IN ({placeholders}) AND held_microusd>0 LIMIT 1', tuple(owned)):
            return False
        return True

    if has_table(conn, 'jobs'):
        # Older R1-only journals have direct Review jobs but no R2 parent column.
        # Read that exact job without migrating the historical database.
        parent = 'parent_job_id' if any(r['name'] == 'parent_job_id' for r in rows(conn, 'PRAGMA table_info(jobs)')) else 'NULL'
        for job in rows(conn, "SELECT job_id,kind FROM jobs WHERE status IN ('blocked','waiting')"):
            if job['job_id'] in retained_review_jobs:
                continue  # Only an exact human delivery transition supplies this checked set.
            if not research_rounds.job_in_round(conn, job['job_id']):
                continue
            if parent != 'NULL' and _stopped_obsolete_design(conn, job['job_id']):
                continue
            bundle = row(conn, f'WITH RECURSIVE a(job_id,parent_job_id,kind,payload) AS (SELECT job_id,{parent},kind,payload FROM jobs WHERE job_id=? '
                f"UNION SELECT j.job_id,{'j.parent_job_id' if parent != 'NULL' else 'NULL'},j.kind,j.payload FROM jobs j JOIN a ON j.job_id=a.parent_job_id) "
                "SELECT b.bundle_id FROM research_review_bundles b LEFT JOIN research_review_attempts r ON r.bundle_id=b.bundle_id "
                "JOIN a ON a.job_id=b.job_id OR a.job_id=r.job_id OR (a.kind='review_bundle_continuation' "
                "AND json_extract(a.payload,'$.origin_job_id')=b.job_id AND json_extract(a.payload,'$.bundle_id')=b.bundle_id)",
                (job['job_id'],)) if has_table(conn, 'research_review_bundles') else None
            if not bundle and parent != 'NULL' and job['kind'] == 'policy_review_version':
                # R1 recovery completes its exact Review, not the failed Policy
                # wrappers above it. Recognize that immutable completion without
                # rewriting wrappers or accepting an unrelated sibling Review.
                saved = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (job['job_id'],))
                target = (json.loads(saved['payload']).get('decision') or {}).get('target_version') if saved else None
                matches = rows(conn, 'WITH RECURSIVE child(job_id) AS (SELECT ? UNION SELECT j.job_id '
                    'FROM jobs j JOIN child ON j.parent_job_id=child.job_id) '
                    'SELECT b.bundle_id FROM research_review_bundles b JOIN child ON b.job_id=child.job_id '
                    "WHERE json_extract(b.binding_json,'$.version_id')=? "
                    "AND json_extract(b.binding_json,'$.round_id') IS ?",
                    (job['job_id'], target, research_rounds.scope_id(conn))) if target else []
                if len(matches) == 1:
                    bundle = matches[0]
            if bundle:
                from ..research.reviews import evaluate_bundle
                if evaluate_bundle(conn, bundle['bundle_id']).get('review_completed'):
                    continue
            from .core_review_completion import resolved_job
            from .failure_recovery import isolated_branch
            from .mainline_transition import parked_job
            if (superseded_design_task(job) or _resolved_source_failure(conn, job)
                    or resolved_job(conn,job['job_id']) or isolated_branch(conn,job['job_id']) or parked_job(conn, job['job_id'])):
                continue
            raise FrameworkError('research_tree_waiting', 'A blocked original operation needs technical recovery: ' + job['job_id'],
                                 diagnostics={'job_id': job['job_id'], 'kind': job['kind']})


def activate(conn, branch_or_version, *, reason, idempotency_key, priority=(), program=False):
    branch_id = branch_for(conn, branch_or_version) or branch_or_version
    request = {'operation': 'activate', 'branch_id': branch_id, 'reason': reason, 'priority': list(priority), 'program': program}
    def change(cursor):
        _no_pending(conn)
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
    versions = [service.get_version(r['version_id']) for r in rows(conn,
        'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=?', (branch_id,))]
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
        saved = row(conn, "SELECT result FROM jobs WHERE job_id=? AND kind='policy_assess_evidence' AND phase='policy_actions' AND status='done'", (reference,))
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
        _no_pending(conn)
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
        stored = row(conn, 'SELECT data_json FROM policy_science_conclusions WHERE conclusion_id=?', (conclusion['conclusion_id'],))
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
