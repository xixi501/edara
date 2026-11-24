"""Versioned Topic-first and source-atom search obligations over existing receipts.

This module only reads existing contracts, scientific bindings and R2 facts. It
never creates a search, a need, a Review or a second scientific ledger.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table, row, rows
from ..execution.read_scope import memoized_read

PROTOCOL = 'topic-first-atom/v1'
CORE_PROTOCOL = 'topic-core-first-atom/v2'
CANDIDATE_PROTOCOL = 'idea-first-evidence/v3'
POLICIES = {PROTOCOL, CORE_PROTOCOL, CANDIDATE_PROTOCOL}
GATE_CODES = {'topic_search_required', 'atom_search_required', 'technical_basis_unbound',
              'atom_search_technical_pending', 'atom_search_unknown'}


def mandate(conn):
    from .science import PolicyScienceService
    return PolicyScienceService(conn).mandate() or {}


def current_policy(conn, version=None):
    if version is not None:
        return version.get('provenance', {}).get('evidence_search_policy')
    return mandate(conn).get('evidence_search_policy')


def enabled(conn, version=None):
    return current_policy(conn, version) in POLICIES


def validate_policy(value):
    if value is not None and value not in POLICIES:
        raise FrameworkError('evidence_search_policy_invalid', 'Unknown frozen evidence search policy')
    return value


def topic_state(conn):
    from .run_requirements import completion
    value = completion(conn, mandate(conn))
    searches = value.get('searches', [])
    complete = bool(searches) and value.get('search_completed') is True
    return {'completed': complete, 'count': len(searches),
            'status': ('searched_with_results' if any(s.get('hit_ids') for s in searches) else 'searched_no_hits') if complete else 'topic_search_required',
            'searches': [{k: s[k] for k in ('job_id', 'original_search_job_id', 'query_key', 'response_hash')} for s in searches]}


def require_topic(conn):
    if enabled(conn) and not topic_state(conn)['completed']:
        raise FrameworkError('topic_search_required', 'Complete an ordinary Topic search before authoring an Idea; seeds and atom searches cannot replace it')


def dependency_paths(conn, basis):
    """Explain original dependency owners without changing their scientific closure."""
    from ..research.service import ResearchService
    service = ResearchService(conn)
    result = []

    def evidence(identity, path, owner):
        try:
            item = service._evidence(identity)
            kind = 'statement' if item['kind'] != 'atom' else 'atom'
        except FrameworkError:
            kind = 'evidence'
        location = path + [kind + ':' + identity]
        result.append({'source_ref': kind + ':' + identity, 'path': location,
                       'owner_kind': owner[0], 'owner_id': owner[1]})
        if kind == 'statement':
            links = rows(conn, "SELECT atom_id FROM relations WHERE statement_id=? AND status='admitted' AND review_status IN ('accepted','accepted_with_limits')", (identity,)) if has_table(conn, 'relations') else []
            linked = {link['atom_id'] for link in links} | set(reviewed_cross_atoms(conn, identity))
            for atom in sorted(linked):
                result.append({'source_ref': 'atom:' + atom, 'path': location + ['atom:' + atom],
                               'owner_kind': owner[0], 'owner_id': owner[1]})

    def material(value, path):
        kind, identity = value['kind'], value['id']
        location = path + [kind + ':' + identity]
        data = value.get('payload', {})
        for source in data.get('evidence_ids', []):
            evidence(source, location, (kind, identity))
        mechanisms = list(data.get('mechanism_ids', []))
        if kind == 'mechanism':
            mechanisms.append(identity)
        for mechanism in dict.fromkeys(mechanisms):
            links = rows(conn, 'SELECT evidence_id FROM p2_mechanism_links WHERE mechanism_id=?',
                         (mechanism,)) if has_table(conn, 'p2_mechanism_links') else []
            for link in links:
                evidence(link['evidence_id'], location + ['mechanism:' + mechanism], ('mechanism', mechanism))

    def visit(item, path, ancestors):
        identity = item.get('version_id')
        if identity and identity in ancestors:
            return
        location = path + (['version:' + identity] if identity else ['draft'])
        data = item.get('payload', item.get('target') or {})
        refs = [e['evidence_id'] for e in item.get('evidence', []) if e.get('evidence_id')]
        refs += list(data.get('evidence_ids', [])) + list(data.get('required_evidence', []))
        for claim in data.get('claims', []):
            refs += list(claim.get('evidence_ids', []))
        for ref in dict.fromkeys(refs):
            evidence(ref, location + ['payload'], ('version', identity))
        materials = list(item.get('materials', []))
        for kind, key in [('gap', 'gap_id')]:
            if data.get(key):
                try:
                    materials.append(service._material(kind, data[key]))
                except FrameworkError:
                    pass  # required_atoms retains the authoritative missing-object error.
        for mechanism in data.get('mechanism_ids', []):
            materials.append({'kind':'mechanism', 'id':mechanism, 'payload':{}})
        for entry in materials:
            material(entry, location)
        for parent in [*item.get('dependencies', []), *item.get('upstream', [])]:
            parent_id = parent.get('version_id')
            value = service.get_version(parent_id) if parent_id else None
            if value:
                visit(value, location + ['upstream'], ancestors | ({identity} if identity else set()))

    visit(basis, [], set())
    return list({digest(value): value for value in result}.values())


def require_repairable_owners(conn, packet, recovery):
    """A child writer cannot edit immutable upstream inputs on its own."""
    repairs = recovery.get('dependency_repairs', [])
    owned = {p['source_ref'] for p in repairs if p['owner_kind'] != 'version' or 'upstream' in p['path']}
    if not owned:
        return
    basis = {'materials': packet.get('materials', []), 'upstream': packet.get('upstream', [])}
    targets, unbound = required_atoms(conn, basis)
    blocked = set(unbound) | {'atom:' + t['atom_id'] for t in targets if not _atom_status(conn, t)['completed']}
    retained = owned & blocked
    if retained:
        error = FrameworkError('revision_no_progress', 'Repair the responsible motivation/mechanism/upstream before buying a child rewrite: ' + ', '.join(sorted(retained)))
        error.diagnostics = {'dependency_repairs': repairs, 'remaining_sources': sorted(retained)}
        raise error


def source_repair_progress(conn, packet, version):
    recovery = packet.get('source_recovery')
    if not recovery:
        return {}
    before = {u.get('source_ref') or 'atom:' + u['atom_id'] for u in recovery['unavailable_dependencies']}
    value = basis_projection(conn, version)
    after = set(value['atoms'].get('unbound', []))
    after.update('atom:' + a['atom_id'] for a in value['atoms']['targets'] if not a['completed'])
    return {'source_repair_progress': {'resolved': sorted(before - after), 'retained': sorted(before & after),
            'introduced': sorted(after - before), 'scientific_acceptance': False}}


def required_atoms(conn, basis):
    """Conservative closure of all actual technical source dependencies.

    No caller-controlled critical flag can remove a parent, gap or mechanism
    dependency. Prospective hypotheses are never inserted as source evidence.
    """
    from ..research.service import ResearchService
    from .atom_evidence import atom_binding
    service = ResearchService(conn)
    pending, visited, evidence_ids, mechanisms, unresolved = [basis], set(), set(), set(), []
    while pending:
        item = pending.pop()
        identity = item.get('version_id')
        if identity:
            if identity in visited:
                continue
            visited.add(identity)
        payload = item.get('payload', item.get('target') or {})
        evidence_ids.update(e['evidence_id'] for e in item.get('evidence', []) if e.get('evidence_id'))
        evidence_ids.update(payload.get('evidence_ids', []))
        evidence_ids.update(payload.get('required_evidence', []))
        for claim in payload.get('claims', []):
            evidence_ids.update(claim.get('evidence_ids', []))
        mechanisms.update(payload.get('mechanism_ids', []))
        materials = list(item.get('materials', []))
        if payload.get('gap_id'):
            try:
                materials.append(service._material('gap', payload['gap_id']))
            except FrameworkError:
                unresolved.append('gap:' + str(payload['gap_id']))
        for material in materials:
            data = material.get('payload', {})
            evidence_ids.update(data.get('evidence_ids', []))
            mechanisms.update(data.get('mechanism_ids', []))
            if material.get('kind') == 'mechanism':
                mechanisms.add(material['id'])
        for parent in [*item.get('dependencies', []), *item.get('upstream', [])]:
            identity = parent.get('version_id')
            value = service.get_version(identity) if identity else None
            if value:
                pending.append(value)
            elif identity:
                unresolved.append('version:' + identity)
    for identity in mechanisms:
        links = rows(conn, 'SELECT evidence_id FROM p2_mechanism_links WHERE mechanism_id=?', (identity,)) if has_table(conn, 'p2_mechanism_links') else []
        if not links:
            unresolved.append('mechanism:' + identity)
        evidence_ids.update(x['evidence_id'] for x in links)
    targets = {}
    for identity in sorted(evidence_ids):
        try:
            evidence = service._evidence(identity)
            if evidence['kind'] == 'atom':
                targets[identity] = atom_binding(conn, identity)
                continue
            links = rows(conn, "SELECT atom_id FROM relations WHERE statement_id=? AND status='admitted' AND review_status IN ('accepted','accepted_with_limits')", (identity,)) if has_table(conn, 'relations') else []
            links.extend({'atom_id': atom_id} for atom_id in reviewed_cross_atoms(conn, identity))
            if not links:
                unresolved.append('statement:' + identity)
            for link in links:
                targets[link['atom_id']] = atom_binding(conn, link['atom_id'])
        except FrameworkError:
            unresolved.append('evidence:' + identity)
    return list(targets.values()), sorted(set(unresolved))


def _search_boundary(conn, atom_id):
    """Return the frozen reason that makes further atom search impossible."""
    from .research_scope import current as current_scope, core_usage, stage_usage, query_contract
    scope = current_scope(conn)
    if not scope:
        return None
    usage = core_usage(conn, atom_id)
    bounds = query_contract(scope, usage, stage_usage(conn))
    if bounds.get("blocking_reason") == "atom_evidence_core_round_limit" and usage["rounds"] > 0:
        return "atom_evidence_core_round_limit"
    if bounds.get("blocking_reason") == "atom_evidence_query_limit" and (
            usage["queries"] > 0 or bounds.get("stage_remaining", 1) < 1):
        return "atom_evidence_query_limit"
    if usage["queries"] > 0 and has_table(conn, "jobs"):
        exhausted = row(conn, "SELECT 1 AS present FROM jobs WHERE kind='scout_query' AND status='failed' "
                              "AND (error LIKE '%429%' OR error LIKE '%403%') "
                              "AND json_extract(payload,'$.search_input.evidence_target.atom_id')=? LIMIT 1",
                        (atom_id,))
        if exhausted:
            return "source_task_exhausted"
    return None


@memoized_read
def _atom_status(conn, binding, *, policy=None):
    from ..execution.retained_liabilities import unresolved
    from .run_requirements import _query, _under
    found = []
    candidate = (policy or current_policy(conn)) == CANDIDATE_PROTOCOL
    if has_table(conn, 'policy_evidence_needs'):
        for need in rows(conn, 'SELECT need_id,target_json FROM policy_evidence_needs ORDER BY created_at,need_id'):
            target = json.loads(need['target_json'])
            if all(target.get(k) == v for k, v in binding.items()):
                found.append((need['need_id'], target))
    result = {**binding, 'status': 'atom_search_required', 'need_ids': [n for n, _ in found],
              'last_outcome': None, 'blocking_reasons': ['atom_search_required'], 'receipts': []}
    jobs = {}
    technical, unknown, pending = False, False, False
    for need_id, target in found:
        rounds = rows(conn, 'SELECT * FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal', (need_id,))
        roots = [r['job_id'] for r in rounds]
        if roots:
            marks = ','.join('?' for _ in roots)
            for saved in rows(conn, 'WITH RECURSIVE needed(job_id) AS (SELECT job_id FROM jobs WHERE job_id IN (' + marks + ') UNION SELECT j.job_id FROM jobs j JOIN needed n ON j.parent_job_id=n.job_id) SELECT j.* FROM jobs j JOIN needed n ON n.job_id=j.job_id', tuple(roots)):
                jobs[saved['job_id']] = saved
            missing = [json.loads(j.get('result') or '{}').get('reused_from') for j in list(jobs.values())]
            while missing:
                identity = missing.pop()
                if identity and identity not in jobs:
                    original = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (identity,))
                    if original:
                        jobs[identity] = original
                        missing.append(json.loads(original.get('result') or '{}').get('reused_from'))
        unknown |= bool(unresolved(conn, job_ids=jobs))
        for turn in rounds:
            request = json.loads(turn['request_json'])
            value = json.loads(turn['result_json'] or '{}')
            parent = jobs.get(turn['job_id'])
            if turn['status'] != 'done':
                pending = True
                technical = True
                if not candidate:
                    continue
            if (not parent or request.get('target') != target or not candidate and (parent.get('status') != 'done'
                    or value.get('protocol') != 'atom-evidence/v1' or value.get('evidence_target') != target)):
                technical = True
                continue
            receipts = []
            for query in jobs.values():
                if query.get('kind') != 'scout_query' or not _under(query, parent, jobs):
                    continue
                inputs = json.loads(query.get('payload') or '{}').get('search_input', {})
                if inputs.get('evidence_target') != target or inputs.get('query') not in request.get('queries', []):
                    continue
                try:
                    receipts.append(_query(query, jobs, research_mode(conn)))
                except (FrameworkError, ValueError, TypeError, KeyError):
                    continue
            if not receipts:
                technical = True
                continue
            if not candidate and value.get('acquisition_failures') and not any(r.get('status') == 'admitted' for r in value.get('reads', [])):
                technical = True
                continue
            result['last_outcome'] = value.get('search_outcome')
            result['receipts'].append({'need_id': need_id, 'job_id': turn['job_id'],
                'result_sha256': digest(value), 'query_jobs': [q['job_id'] for q in receipts],
                'search_outcome': value.get('search_outcome'), 'limitations': value.get('unread_source_refs', [])})
    if unknown:
        result.update(status='atom_search_unknown', blocking_reasons=['atom_search_unknown'])
    elif pending and not (candidate and result['receipts']):
        result.update(status='atom_search_technical_pending', blocking_reasons=['atom_search_technical_pending'])
    elif result['receipts']:
        result.update(status='searched', blocking_reasons=[])
    elif technical:
        result.update(status='atom_search_technical_pending', blocking_reasons=['atom_search_technical_pending'])
    result['completed'] = result['status'] == 'searched'
    if not result['completed'] and (technical or pending or unknown):
        boundary = _search_boundary(conn, binding['atom_id'])
        if boundary:
            # The search cannot continue and no executable evidence offer
            # remains. The draft proceeds to independent Review with its
            # declared limitations instead of a user decision or endless wait.
            result.update(status='searched_bounded', completed=True, blocking_reasons=[],
                          bounded_by_search_limit=boundary)
    return result


def basis_projection(conn, basis, *, required=True, policy=None):
    policy = policy or current_policy(conn)
    if policy not in POLICIES:
        return {'protocol': None, 'status': 'not_required', 'topic_search': {'completed': False, 'count': 0, 'status': 'not_required'},
                'atoms': {'required': 0, 'completed': 0, 'pending': 0, 'targets': []}, 'blocking_reasons': []}
    topic = topic_state(conn)
    targets, unresolved = required_atoms(conn, basis) if basis is not None else ([], [])
    states = [_atom_status(conn, target, policy=policy) for target in targets]
    reasons = [] if topic['completed'] else ['topic_search_required']
    if required and basis is not None and (unresolved or not targets):
        reasons.append('technical_basis_unbound')
    reasons.extend(code for state in states for code in state['blocking_reasons'])
    reasons = list(dict.fromkeys(reasons))
    completed = sum(s['status'] in {'searched', 'searched_bounded'} for s in states)
    return {'protocol': policy, 'status': reasons[0] if reasons else 'ready', 'topic_search': topic,
            'atoms': {'required': len(states), 'completed': completed, 'pending': len(states) - completed,
                      'targets': states, 'unbound': unresolved}, 'blocking_reasons': reasons,
            'dependency_paths': dependency_paths(conn, basis) if basis is not None else [],
            'scientific_sufficiency': 'not_determined', 'support_gap_closed': False}


def projection(conn, *, version_id=None):
    if not enabled(conn):
        return basis_projection(conn, None)
    from ..research.service import ResearchService
    version = ResearchService(conn).get_version(version_id) if version_id else None
    if version is not None and not enabled(conn, version):
        return {'protocol': None, 'status': 'not_required', 'topic_search': {'completed': False, 'count': 0, 'status': 'not_required'},
                'atoms': {'required': 0, 'completed': 0, 'pending': 0, 'targets': []}, 'blocking_reasons': []}
    return basis_projection(conn, version, policy=current_policy(conn, version) if version else None)


def require_basis(conn, basis, *, draft=False):
    if current_policy(conn) == CORE_PROTOCOL:
        from .topic_core import require_ready
        require_ready(conn)
    value = basis_projection(conn, basis)
    if draft and current_policy(conn) == CANDIDATE_PROTOCOL:
        require_topic(conn)
        # Draft publication grants no eligibility. The saved version's complete
        # closure must still finish its searches before independent Review.
        return {**value, 'draft_only': True, 'scientific_acceptance': False}
    if value['blocking_reasons']:
        raise FrameworkError(value['blocking_reasons'][0], 'Complete the frozen Topic and source-atom search obligations before using this scientific basis')
    return value


def require_version(conn, version_id):
    value = projection(conn, version_id=version_id)
    if value['blocking_reasons']:
        raise FrameworkError(value['blocking_reasons'][0], 'This version still has mandatory evidence-search work before Review or delivery')
    return value


def validate_preferences(value):
    if value is None or value == {}:
        return {}
    from datetime import date
    keys = {'preferred_year_start', 'allow_older_foundations', 'as_of'}
    if not isinstance(value, dict) or set(value) != keys:
        raise FrameworkError('literature_preferences_invalid', 'Use preferred_year_start, allow_older_foundations and as_of')
    year = value['preferred_year_start']
    try:
        cutoff = date.fromisoformat(value['as_of'])
    except (TypeError, ValueError):
        raise FrameworkError('literature_preferences_invalid', 'as_of must be an ISO date')
    if type(year) is not int or not 1 <= year <= cutoff.year or type(value['allow_older_foundations']) is not bool:
        raise FrameworkError('literature_preferences_invalid', 'Literature preferences need a valid year and explicit foundation flag')
    return dict(value)


def research_mode(conn):
    recorded = row(conn, "SELECT value FROM meta WHERE key='research_mode'") if has_table(conn, 'meta') else None
    if recorded:
        return recorded['value']
    run = row(conn, 'SELECT mode FROM policy_runs ORDER BY rowid DESC LIMIT 1') if has_table(conn, 'policy_runs') else None
    return run['mode'] if run else 'live'


def metadata_disposition(conn, job_id):
    """Program receipt: queried metadata is retained, never represented as read."""
    descendants = rows(conn, "WITH RECURSIVE needed(job_id) AS (SELECT job_id FROM jobs WHERE job_id=? UNION SELECT j.job_id FROM jobs j JOIN needed n ON j.parent_job_id=n.job_id) SELECT j.* FROM jobs j JOIN needed n ON n.job_id=j.job_id WHERE j.kind='scout_query' ORDER BY j.job_id", (job_id,))
    summaries = []
    for query in descendants:
        payload = json.loads(query['payload'] or '{}')
        if payload.get('search_input', {}).get('evidence_target'):
            continue
        result = json.loads(query.get('result') or '{}')
        good = query['status'] in {'done', 'partial'} and not query.get('error')
        summaries.append({'job_id': query['job_id'], 'query_key': payload.get('query_key'),
                          'result_sha256': digest(result), 'status': query['status'],
                          'outcome': ('metadata_only' if result.get('hit_ids') else 'no_hits') if good else 'transport_failed',
                          'returned_count': len(result.get('hit_ids', [])), 'fulltext_read': False})
    return {'protocol': 'topic-search-disposition/v1', 'queries': summaries, 'scientific_acceptance': False}


def core_phase_errors(view, action, operation):
    """Shared phase preconditions; no menu recursion or new task authority."""
    core = view.get('topic_core') or {}
    if (core.get('protocol') != CORE_PROTOCOL or core.get('core_set_id') or core.get('usable_for_idea')
            or action not in {'seek_evidence','assess_evidence'}
            or action == 'seek_evidence' and operation == 'atom_evidence'):
        return []
    stage = core.get('stage')
    if core.get('source_recovery') and stage in {'core_sources_revision','core_sources_review'}:
        return list(core.get('blocking_reasons') or ['source_access_revision_required'])
    searched = core.get('topic_search') or (view.get('search_obligations') or {}).get('topic_search') or {}
    if stage in {'topic_search','startup_required','core_revision','core_sources_revision'}:
        return []
    if action == 'seek_evidence' and searched.get('status') == 'searched_no_hits':
        return []
    pending = core.get('pending_sources') or []
    if pending:
        identities = {item.get('candidate_id') for item in pending}
        paper_ids = {item.get('paper_id') for item in pending if item.get('paper_id')}
        document_ids = {identity.split(':',1)[1] for identity in identities if isinstance(identity,str)
                        and identity.startswith(('input-document:','carried-document:'))}
        available = waiting = False
        for hit in view.get('literature_hits',[]):
            if hit.get('hit_id') in identities and not hit.get('admission_status'):
                waiting |= bool(hit.get('recovery_pending'))
                available |= not hit.get('recovery_pending')
        for document in view.get('staged_documents',[]):
            if document.get('document_sha256') in document_ids and not document.get('processed'):
                blocked = document.get('recovery_pending') or not document.get('exists',True)
                waiting |= bool(blocked)
                available |= not blocked
        for paper in view.get('source_states',[]):
            if paper.get('paper_id') in paper_ids and any(not section.get('atomized') for section in paper.get('sections',[])):
                waiting |= bool(paper.get('recovery_pending'))
                available |= not paper.get('recovery_pending')
        if available:
            return ['topic_source_reading_required']
        if waiting:
            return ['topic_source_recovery_required']
        # Required material can be on another existing directory page. Its
        # omission is not evidence that another broad query is needed.
        return ['topic_source_directory_required']
    if core.get('operations') and stage in {'paper_selection','core_sources_selection','core_sources_review','core_selection','core_review'}:
        return list(core.get('blocking_reasons') or ['topic_core_stage_required'])
    return []  # No readable selected material or current core task: a source gap remains.


def _deferred_author_basis(view, core):
    available = sum(not str(view.get('evidence_bindings',{}).get(item['evidence_id'],'unavailable:missing')).startswith('unavailable:')
                    for item in view.get('evidence',[]))
    return {'protocol':'author-basis/v1','evidence':{},'versions':{},
            'available_evidence_count':available,'ready_evidence_ids':[],
            'status':'deferred_until_core_exploration','stage':core.get('stage')}


def observation_projection(conn, view):
    """Current obligations and legal author subsets share the same source closure."""
    if not enabled(conn):
        return basis_projection(conn, None)
    if current_policy(conn) == CANDIDATE_PROTOCOL:
        from .topic_core import projection as core_projection
        view['topic_core'] = core_projection(conn)
        current = (view.get('research_tree') or {}).get('active_version_ids', [])
        value = projection(conn, version_id=current[-1]) if current else basis_projection(conn, None)
        value['author_basis'] = author_basis_projection(conn, view)
        value['stage_guidance'] = (
            'Create a grounded candidate Idea before exhaustive exploration. A draft is not scientific acceptance. '
            'Then complete targeted searches for its entire actual dependency closure, including gap, mechanism '
            'and parent sources, and independently review the candidate before advancing. Preserve relevant '
            'counterevidence and disclosed unknowns. A reported source result is not independent replication; '
            'a prospective hypothesis is not an observed fact. Unrelated portfolio members do not block this path. '
            'When required searches cannot run under recorded limits and Review has not started, use the '
            'source_recovery author offer to revise the candidate within a feasible evidence basis before '
            'concluding. This preserves limits, all original findings and the mandatory independent Review.')
        return value
    if current_policy(conn) == CORE_PROTOCOL:
        from .topic_core import projection as core_projection
        view['topic_core'] = core_projection(conn)
        core = view['topic_core']
        if not core.get('usable_for_idea'):
            basis = ({'evidence':[{'evidence_id':item['atom_id']} for item in core.get('members',[])]}
                     if core.get('core_set_id') else None)
            value = basis_projection(conn,basis,required=bool(basis))
            value.update(stage=core.get('stage'),status=(core.get('blocking_reasons') or ['topic_core_not_ready'])[0],
                         blocking_reasons=list(core.get('blocking_reasons') or ['topic_core_not_ready']),
                         author_basis=_deferred_author_basis(view,core),
                         stage_guidance=('Explore each frozen core through its atom-targeted evidence Offers; source units do not expand the core set. '
                             'A current independently validated sufficient or scoped gap assessment satisfies that core\'s stage requirement; retain gaps as unresolved questions with their explicit limitations. '
                             'Prioritize cores still unreviewed, needs_more, or technical_wait before optional refinement of qualified cores. '
                             'When an independent core_exploration Offer is enabled for a core, obtain that assessment before spending on further searches for that core. '
                             'Use its needs_more feedback to choose additional evidence work; do not exhaust every relation type or search allowance first. '
                             'A searched receipt means the search duty is complete, not that exploration is scientifically sufficient. '
                             'Only independent assessment and the all-core Gate establish readiness for Idea.'
                             if core.get('core_set_id') else
                             'Complete this stage: select Topic sources, read selected sources, then form and independently review the core set. '
                             'Citation-atom search duties are not active before core membership is established. '
                             'Broad Topic search or generic assessment cannot replace available required source reading; inspect its directory if omitted. '
                             'Further retrieval remains available for no-result searches, genuine source gaps or independent Core revision feedback.'))
            if not core.get('core_set_id'):
                value['atoms']['status']='not_active_before_core_review'
            return value
    current = (view.get('research_tree') or {}).get('active_version_ids', [])
    if current:
        value = projection(conn, version_id=current[-1])
    else:
        assessed = {e for a in view.get('evidence_assessments', []) if a.get('applicable')
                    for item in a.get('assessments', []) for e in item.get('evidence_refs', [])}
        evidence = [e for e in view.get('evidence', []) if e['evidence_id'] in assessed]
        value = basis_projection(conn, {'evidence': evidence}, required=bool(evidence))
    value['author_basis'] = author_basis_projection(conn, view)
    if not current and value['status'] == 'ready' and value['author_basis']['available_evidence_count'] and not value['author_basis']['ready_evidence_ids']:
        value['status'] = 'atom_search_required'
        value['blocking_reasons'] = ['atom_search_required']
    return value


LEGACY_SOURCE_RECOVERY = 'candidate-source-revision/v1'
SOURCE_RECOVERY = 'candidate-source-revision/v2'


def source_revision(view, version_id):
    """An unsent Review may yield when its source duties cannot proceed.

    This grants authoring only. It neither satisfies a search duty nor changes
    a scientific verdict, a source allowance or the subsequent Review gate.
    Frozen observations without this protocol retain their original contract.
    """
    protocol = view.get('search_recovery_protocol')
    if (protocol not in {LEGACY_SOURCE_RECOVERY, SOURCE_RECOVERY}
            or ((view.get('budget') or {}).get('available_microusd') or 0) <= 0):
        return None
    pending = next((p for p in view.get('pending_author_reviews', []) if p['version_id'] == version_id), None)
    if not pending or any(p.get('version_id') == version_id for p in view.get('technical_pending', [])):
        return None
    qualification = pending['qualification']
    reasons = {b['code'] for b in qualification.get('blocking_reasons', [])}
    allowed = {'atom_search_required'}
    if protocol == SOURCE_RECOVERY:
        allowed.update({'technical_basis_unbound', 'atom_search_technical_pending'})
    if (qualification.get('review_bundle_id') or qualification.get('review_completed')
            or not reasons or not reasons <= allowed):
        return None
    from .failure_recovery import blocked
    if blocked(view, 'author_artifact', pending['kind'], [version_id]):
        return None
    from .research_scope import CANDIDATE_SCOPE, query_contract
    scope = view.get('research_scope') or {}
    budget = view.get('core_evidence_budget') or {}
    if scope.get('protocol') != CANDIDATE_SCOPE or not budget.get('stage'):
        return None
    unavailable = []
    atoms = qualification.get('search_obligations', {}).get('atoms', {})
    if 'technical_basis_unbound' in reasons:
        if not atoms.get('unbound'):
            return None  # No concrete source diagnosis to repair.
        unavailable.extend({'source_ref': ref, 'reason': 'technical_basis_unbound'} for ref in atoms['unbound'])
    for target in atoms.get('targets', []):
        usage = budget.get('usage', {}).get(target['atom_id'])
        if target.get('completed') or usage is None:
            continue
        bounds = query_contract(scope, usage, budget['stage'])
        if bounds['blocking_reason'] in {'atom_evidence_query_limit', 'atom_evidence_core_round_limit'}:
            unavailable.append({'atom_id': target['atom_id'], 'atom_sha256': target['atom_sha256'],
                                'reason': bounds['blocking_reason'], 'query_contract': bounds})
    if protocol == SOURCE_RECOVERY:
        for failure in view.get('task_failures', []):
            if (failure.get('side_effects') == 'recorded' and failure.get('next_action') in {'isolate_and_replan','alternate_source'}
                    and (failure.get('task') or {}).get('action') == 'seek_evidence'):
                for target in atoms.get('targets', []):
                    if target['atom_id'] in failure.get('targets', []):
                        unavailable.append({'atom_id':target['atom_id'], 'reason':'source_task_exhausted', 'failure_id':failure['failure_id']})
        if view.get('search_availability', {}).get('available') is False:
            recorded_atoms = {u.get('atom_id') for u in unavailable if u.get('atom_id')}
            for target in atoms.get('targets', []):
                if not target.get('completed') and target['atom_id'] not in recorded_atoms:
                    unavailable.append({'atom_id': target['atom_id'], 'atom_sha256': target['atom_sha256'],
                                        'reason': 'search_rate_limited'})
    basis = (view.get('search_obligations') or {}).get('author_basis') or {}
    searched = sorted(k for k, v in basis.get('evidence', {}).items() if v.get('search_completed'))
    if not unavailable or (protocol == LEGACY_SOURCE_RECOVERY and not searched):
        return None
    paths = qualification.get('search_obligations', {}).get('dependency_paths', [])
    unavailable_refs = {u.get('source_ref') or 'atom:' + u['atom_id'] for u in unavailable}
    repairs = [p for p in paths if p['source_ref'] in unavailable_refs]
    return {'protocol': protocol, 'target_version': version_id,
            **({'dependency_repairs': repairs} if repairs else {}),
            'unavailable_dependencies': unavailable, 'searched_evidence_ids': searched,
            'next_action': 'revise_draft_then_independent_review',
            'scientific_acceptance': False, 'reset_search_allowance': False}


def author_basis_projection(conn, view):
    """Readiness of each selectable reference, not an all-corpus prerequisite."""
    from ..research.service import ResearchService
    core = view.get('topic_core') or {}
    if core.get('protocol') == CORE_PROTOCOL and not core.get('usable_for_idea'):
        return _deferred_author_basis(view,core)
    def summarize(value):
        draft = current_policy(conn) == CANDIDATE_PROTOCOL
        unbound = bool(value['atoms'].get('unbound'))
        reasons = list(value['blocking_reasons'])
        if unbound and 'technical_basis_unbound' not in reasons:
            reasons.append('technical_basis_unbound')
        bounded = [a['atom_id'] for a in value['atoms']['targets']
                   if a.get('bounded_by_search_limit')]
        return {'ready': (not unbound) and (draft or not reasons),
                'atom_ids': [a['atom_id'] for a in value['atoms']['targets']],
                'blocking_reasons': [] if draft and not unbound else reasons,
                **({'search_completed': not reasons,
                    'unsearched_atom_ids': [a['atom_id'] for a in value['atoms']['targets'] if not a['completed']],
                    'bounded_atom_ids': bounded,
                    'unbound_atom_ids': list(value['atoms'].get('unbound') or [])}
                   if draft else {}),
                'binding_fingerprint': digest(value)}
    evidence = {}
    for item in view.get('evidence', []):
        identity = item['evidence_id']
        if str(view.get('evidence_bindings', {}).get(identity, 'unavailable:missing')).startswith('unavailable:'):
            continue
        evidence[identity] = summarize(basis_projection(conn, {'evidence': [{'evidence_id': identity}]}))
    versions = {}
    service = ResearchService(conn)
    for item in view.get('research', {}).get('artifacts', []):
        version = service.get_version(item['version_id'])
        if version:
            versions[version['version_id']] = summarize(basis_projection(conn, version))
    ready = sorted(k for k, v in evidence.items() if v['ready'])
    # When another evidence item already has a completed search, do not put a
    # search-bound atom back into the default revision menu. The existing draft
    # and its Review may still cite it; this only stops re-selection.
    if any(v.get('search_completed') and not v.get('bounded_atom_ids')
           for v in evidence.values()):
        ready = [identity for identity in ready
                 if not evidence[identity].get('bounded_atom_ids')]
    return {'protocol': 'author-basis/v1', 'evidence': evidence, 'versions': versions,
            'available_evidence_count': len(evidence),
            'ready_evidence_ids': ready}


def author_offer_basis(view, *, target=None, parents=()):
    """Pure frozen-observation check used by both menu and selection contracts."""
    saved = (view.get('search_obligations') or {}).get('author_basis')
    if not saved or saved.get('protocol') != 'author-basis/v1':
        return None  # Previously frozen observations retain their exact old menu.
    fixed = sorted({v for v in (target, *parents) if v})
    core = view.get('topic_core') or {}
    if core.get('protocol') == CORE_PROTOCOL and not core.get('usable_for_idea'):
        return {'protocol':'author-basis/v1','ready_evidence_ids':[],'fixed_version_bindings':{},
                'blocking_reasons':list(core.get('blocking_reasons') or ['topic_core_not_ready'])}
    reasons, bindings = [], {}
    for identity in fixed:
        binding = saved['versions'].get(identity)
        if not binding:
            reasons.append('technical_basis_unbound')
        else:
            bindings[identity] = binding['binding_fingerprint']
            reasons.extend(binding['blocking_reasons'])
    core = view.get('topic_core')
    if core and core.get('protocol') == CORE_PROTOCOL and not core.get('usable_for_idea'):
        reasons.extend(core.get('blocking_reasons') or ['topic_core_not_ready'])
    ready = saved['ready_evidence_ids']
    if not fixed and not ready:
        reasons.append('atom_search_required' if saved['available_evidence_count'] else 'body_evidence_required')
    return {'protocol': 'author-basis/v1', 'ready_evidence_ids': ready, 'fixed_version_bindings': bindings,
            'blocking_reasons': list(dict.fromkeys(reasons))}


def reviewed_cross_atoms(conn, statement_id):
    """Resolve a supplemented Statement only through its exact independent Review."""
    from ..p1b.agents import _sha, _canonical
    from .atom_evidence import validate_target
    if not all(has_table(conn, t) for t in ('p2_target_edge_bindings', 'p2_cross_edges', 'reviews')):
        return []
    found = []
    for edge in rows(conn, "SELECT edge_id,src_evidence,dst_evidence,relation,reason,conditions FROM p2_cross_edges WHERE src_evidence=? AND status='admitted'", (statement_id,)):
        saved = row(conn, 'SELECT target_json,assessment_json FROM p2_target_edge_bindings WHERE edge_id=?', (edge['edge_id'],))
        if not saved:
            continue
        try:
            target = validate_target(conn, json.loads(saved['target_json']))
            if edge['dst_evidence'] != target['atom_id']:
                continue
            endpoints = []
            for identity in (edge['src_evidence'], edge['dst_evidence']):
                endpoint = row(conn, "SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.payload,e.quote,e.quote_start,e.quote_end,p.raw_sha256,s.text_sha256,s.title section_title FROM evidence e JOIN papers p ON p.paper_id=e.paper_id JOIN sections s ON s.section_id=e.section_id WHERE e.evidence_id=? AND e.status='admitted'", (identity,))
                if endpoint is None:
                    break
                endpoint['payload'] = json.loads(endpoint['payload'])
                endpoints.append(endpoint)
            if len(endpoints) != 2:
                continue
            artifact = {'evidence_target': target, 'relation': {**edge, 'conditions': json.loads(edge['conditions'])},
                        'assessment': json.loads(saved['assessment_json']), 'endpoints': endpoints}
            reviewed = row(conn, "SELECT review_id FROM reviews WHERE target_kind='cross_relation' AND target_id=? AND target_sha256=? AND reviewer='independent-critic/v1' AND verdict IN ('accepted','accepted_with_limits')", (edge['edge_id'], _sha(_canonical(artifact))))
            if reviewed:
                found.append(target['atom_id'])
        except (FrameworkError, ValueError, KeyError, TypeError):
            continue
    return sorted(set(found))
