"""32-table-core research-round scope helpers over execution_state, research_contracts, research_commands, and events."""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
from ..domain.contracts import FrameworkError
from ..execution.read_scope import memoized_read
from ..execution.store import digest, has_table, row, rows
PROTOCOL, POLICY, CANDIDATE_PROTOCOL, FRESH_PROCESSING, FIELD = (
    'research-round/v1', 'topic-core-first-atom/v2', 'idea-first-evidence/v3', 'fresh-derived/v1', 'round_id')
_ACTIVE_SCOPE, _read_scope = object(), ContextVar('research_round_read_scope', default=None)
def read_scope_key(conn): return ('selected', s['round_id']) if (s := _read_scope.get()) and s['connection'] is conn else ('active',)
def scope_id(conn): return s['round_id'] if (s := _read_scope.get()) and s['connection'] is conn else active_id(conn)
@contextmanager
def historical_scope(conn, round_id):
    tok = _read_scope.set({'connection': conn, 'round_id': round_id})
    try: yield
    finally: _read_scope.reset(tok)
def version_scope(fn):
    @wraps(fn)
    def _wrap(svc, version_id, *a, **kw):
        with historical_scope(svc.conn, version_round(svc.get_version(version_id))): return fn(svc, version_id, *a, **kw)
    return _wrap
def list_rounds(conn):
    return list({i[FIELD]: i for x in rows(conn, "SELECT result_json FROM research_commands WHERE kind='research_round' ORDER BY rowid") if (i := json.loads(x['result_json'])).get(FIELD)}.values()) if has_table(conn, 'research_commands') else []
def get(conn, round_id):
    return json.loads(s['result_json']) if round_id and has_table(conn, 'research_commands') and (s := row(conn, "SELECT result_json FROM research_commands WHERE kind='research_round' AND (idempotency_key=? OR json_extract(result_json,'$.round_id')=?)", (f'round:{round_id}', round_id))) else None
def active(conn): return items[-1] if (items := list_rounds(conn)) else None
def active_id(conn): return (active(conn) or {}).get(FIELD)
def effective_policy(conn, round_id=None): return (get(conn, round_id or scope_id(conn)) or {}).get('evidence_search_policy')
def processing_scope(conn, *, round_id=_ACTIVE_SCOPE): return rid if (get(conn, rid := scope_id(conn) if round_id is _ACTIVE_SCOPE else round_id) or {}).get('processing_policy') == FRESH_PROCESSING else None
def original_inputs(conn, *, round_id=_ACTIVE_SCOPE): return list((get(conn, scope_id(conn) if round_id is _ACTIVE_SCOPE else round_id) or {}).get('original_inputs', []))
def carried_materials(conn): return (get(conn, scope_id(conn)) or {}).get('materials', {'papers': [], 'documents': []})
def contract_binding(conn, round_id):
    return json.loads(s['result_json']) if has_table(conn, 'research_commands') and (s := row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_round_contract'", (f'round-contract:{round_id}',))) else None
def contract_version(conn):
    if (rid := scope_id(conn)) is None: return vals[0]['topic_contract_version'] if (vals := list_rounds(conn)) else None
    if (cur := get(conn, rid)) is None: return None
    am = row(conn, "SELECT reference FROM events WHERE paper_id='research' AND kind='research_contract_selected' AND json_extract(payload,'$.round_id')=? AND json_extract(payload,'$.amendment_protocol')='round-contract-amendment/v1' ORDER BY rowid DESC LIMIT 1", (rid,))
    return am['reference'] if am else ((contract_binding(conn, rid) or {}).get('contract_version') if cur.get('processing_policy') == FRESH_PROCESSING else cur['topic_contract_version'])
def version_round(version): return (version or {}).get('provenance', {}).get(FIELD)
def belongs(conn, version): return (aid := active_id(conn)) is None or version_round(version) == aid
def execution_round(conn, execution_id):
    return json.loads(s['config_json']).get(FIELD) if execution_id and has_table(conn, 'execution_state') and (s := row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (execution_id,))) else None
def job_in_round(conn, job_id): return True if (aid := active_id(conn)) is None else bool((s := row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))) and execution_round(conn, s['execution_id']) == aid)
def stamp(conn, value): return {FIELD: aid, **value} if (aid := active_id(conn)) else dict(value)
def version_predicate(conn, alias='v'): return (f"json_extract({alias}.provenance_json,'$.round_id') IS ?", (scope_id(conn),)) if active_id(conn) is not None else ('1', ())
def scoped_job(conn, job_id): return True if active_id(conn) is None else bool((s := row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))) and execution_round(conn, s['execution_id']) == scope_id(conn))
@memoized_read
def paper_processing_scope(conn, paper_id):
    if not has_table(conn, 'events') or not (p := row(conn, 'SELECT raw_sha256 FROM papers WHERE paper_id=?', (paper_id,))): return None
    for ev in rows(conn, "SELECT payload FROM events WHERE kind='paper_ingested' AND reference=? ORDER BY rowid", (paper_id,)):
        v = json.loads(ev['payload']); rid, ex = v.get('processing_scope'), v.get('execution_id')
        if rid and v.get('raw_sha256') == p['raw_sha256'] and (j := row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (v.get('job_id'),))) and j['execution_id'] == ex and execution_round(conn, ex) == rid and processing_scope(conn, round_id=rid) == rid: return rid
    return None
def _has_admission(conn, paper_id, rid):
    if not rid or not has_table(conn, 'execution_state') or not (p := row(conn, 'SELECT paper_id,raw_sha256,mode FROM papers WHERE paper_id=?', (paper_id,))): return False
    for j in rows(conn, "SELECT j.job_id,j.kind,j.parent_job_id,j.payload,e.config_json,json_extract(j.result,'$.status') st,json_extract(j.result,'$.source_state.paper_id') sp,COALESCE(json_extract(j.result,'$.source_state.document_sha256'),json_extract(j.result,'$.paper_sha256'),json_extract(j.result,'$.document_sha256')) sha FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id WHERE j.status='done' AND j.kind IN ('policy_admit_evidence','atom_evidence_source','core_source_batch_item','novelty_evidence_source','entry_admission') AND json_extract(e.config_json,'$.round_id')=? AND json_extract(j.result,'$.paper_id')=?", (rid, paper_id)):
        cfg = json.loads(j['config_json'])
        if j['st'] != 'admitted' or j['sp'] not in (None, paper_id) or j['sha'] != p['raw_sha256'] or cfg.get('mode') != p['mode']: continue
        if j['kind'] == 'policy_admit_evidence':
            ok = (json.loads(j['payload'] or '{}').get('decision', {}).get('action') == 'admit_evidence' and row(conn, "SELECT 1 FROM events WHERE kind='source_action_completed' AND reference=? AND json_extract(payload,'$.result.paper_id')=? LIMIT 1", (j['job_id'], paper_id)))
        elif j['kind'] == 'entry_admission':
            ok = bool((cfg.get('policy_protocol') == 'tree-pipeline/v2' or cfg.get('engine') == 'tree') and row(conn, "WITH RECURSIVE a(job_id,parent_job_id,kind) AS (SELECT job_id,parent_job_id,kind FROM jobs WHERE job_id=? UNION SELECT j.job_id,j.parent_job_id,j.kind FROM jobs j JOIN a ON j.job_id=a.parent_job_id) SELECT 1 FROM a WHERE kind IN ('execution_root','policy_seek_evidence','policy_organize_evidence','novelty_search') LIMIT 1", (j['parent_job_id'],)))
        else:
            ok = row(conn, "WITH RECURSIVE a(job_id,parent_job_id,kind) AS (SELECT job_id,parent_job_id,kind FROM jobs WHERE job_id=? UNION SELECT j.job_id,j.parent_job_id,j.kind FROM jobs j JOIN a ON j.job_id=a.parent_job_id) SELECT 1 FROM a WHERE kind IN ('policy_seek_evidence','policy_organize_evidence') LIMIT 1", (j['parent_job_id'],))
        if ok and not (has_table(conn, 'execution_operations') and has_table(conn, 'execution_attempts') and row(conn, "WITH RECURSIVE o(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j JOIN o p ON j.parent_job_id=p.job_id) SELECT 1 FROM execution_attempts a JOIN execution_operations op ON op.operation_id=a.operation_id JOIN o ON o.job_id=op.job_id WHERE a.transport_status IN ('prepared','dispatching','unknown','received_raw','not_sent') LIMIT 1", (j['job_id'],))): return True
    return False
@memoized_read
def _allows_paper(conn, paper_id, rid):
    if rid is None: return True
    if not (cur := get(conn, rid)) or not (p := row(conn, 'SELECT raw_sha256 FROM papers WHERE paper_id=?', (paper_id,))): return False
    if cur.get('processing_policy') == FRESH_PROCESSING: return paper_processing_scope(conn, paper_id) == rid and _has_admission(conn, paper_id, rid)
    return any(x['paper_id'] == paper_id and x['raw_sha256'] == p['raw_sha256'] for x in cur['materials']['papers']) or p['raw_sha256'] in {d['document_sha256'] for d in cur['materials']['documents']} or _has_admission(conn, paper_id, rid)
def allows_paper(conn, paper_id, *, round_id=_ACTIVE_SCOPE): return _allows_paper(conn, paper_id, active_id(conn) if round_id is _ACTIVE_SCOPE else round_id)
def allows_evidence(conn, evidence_id, *, round_id=_ACTIVE_SCOPE): return bool((s := row(conn, 'SELECT paper_id FROM evidence WHERE evidence_id=?', (evidence_id,))) and allows_paper(conn, s['paper_id'], round_id=round_id))
def allows_gap(conn, gap_id, *, round_id=_ACTIVE_SCOPE):
    if (rid := active_id(conn) if round_id is _ACTIVE_SCOPE else round_id) is None: return True
    if not has_table(conn, 'events') or not has_table(conn, 'research_commands') or not (s := row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_material'", (f'material:gap:{gap_id}',))): return False
    d = json.loads(s['result_json']).get('data') or {}; h = digest({k: d[k] for k in ('motif', 'claim', 'evidence_ids', 'mechanism_ids', 'conditions', 'reason', 'rq_ids') if k in d})
    return any((p := json.loads(ev['payload'])).get('round_id') == rid and execution_round(conn, p.get('execution_id')) == rid and p.get('material_sha256') == h and (j := row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (p.get('job_id'),))) and j['execution_id'] == p.get('execution_id') for ev in rows(conn, "SELECT payload FROM events WHERE kind='research_motivation_proposed' AND reference=? ORDER BY rowid", (gap_id,)))
def require_source_scope(conn, evidence, materials=()):
    if active_id(conn) is None: return
    eids = {e['evidence_id'] for e in evidence}
    for m in materials:
        p = m.get('payload', {})
        if m.get('kind') == 'gap' and not allows_gap(conn, m['id']): raise FrameworkError('research_round_gap_unbound', 'Scientific motivation needs a current-round generation receipt')
        eids.update(p.get('evidence_ids', []) + p.get('required_evidence', []))
        for mid in set(p.get('mechanism_ids', [])) | ({m['id']} if m.get('kind') == 'mechanism' else set()):
            if has_table(conn, 'research_commands') and (sm := row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_material'", (f'material:mechanism:{mid}',))): eids.update((json.loads(sm['result_json']).get('data') or {}).get('evidence_ids') or ())
    if bad := sorted(i for i in eids if not allows_evidence(conn, i)): raise FrameworkError('research_round_material_unbound', 'Scientific inputs need explicit carried sources or same-round consumed admission receipts: ' + ','.join(bad))
def require_active_execution(conn, execution):
    if (cur := active_id(conn)) is not None and execution.get('config', {}).get(FIELD) != cur: raise FrameworkError('research_round_inactive', 'Historical executions cannot dispatch or publish into the active research round')
    return cur
def filter_collection(conn, collection, values):
    if active_id(conn) is None: return values
    if (rid := scope_id(conn)) is None: return [x for x in values if x.get('created_at', '') < list_rounds(conn)[0]['created_at']] if collection not in {'executions', 'outcomes', 'strategy_windows'} else ([] if collection != 'executions' else [x for x in values if x.get('config', {}).get(FIELD) is None])
    if collection == 'literature_hits':
        hits = {x['hit_id'] for x in rows(conn, "SELECT DISTINCT h.value AS hit_id FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id, json_each(j.result,'$.hit_ids') h WHERE j.kind='scout_query' AND json_extract(e.config_json,'$.round_id')=? AND j.result IS NOT NULL", (rid,))}
        return [x for x in values if x['hit_id'] in hits or (x.get('admitted_paper_id') and allows_paper(conn, x['admitted_paper_id'], round_id=rid))]
    pred = {'executions': lambda x: x.get('config', {}).get(FIELD) == rid, 'outcomes': lambda x: x.get(FIELD) == rid, 'strategy_windows': lambda x: x.get(FIELD) == rid, 'gaps': lambda x: allows_gap(conn, x['gap_id'], round_id=rid), 'evidence': lambda x: allows_evidence(conn, x['evidence_id'], round_id=rid), 'sources': lambda x: allows_paper(conn, x['paper_id'], round_id=rid), 'sections': lambda x: allows_paper(conn, x['paper_id'], round_id=rid), 'search_history': lambda x: scoped_job(conn, x['job_id'])}.get(collection)
    return [x for x in values if pred(x)] if pred else values
def validate_config(config, *, require_round=False):
    from . import research_scope
    scope, sp = research_scope.validate(config.get('research_scope')), config.get('source_selection_policy')
    if sp is not None and (not isinstance(sp, dict) or set(sp) != {'protocol', 'max_sources'} or sp.get('protocol') != 'topic-core-sources/v1' or type(sp.get('max_sources')) is not int or not 1 <= sp['max_sources'] <= 12): raise FrameworkError('source_selection_policy_invalid', 'Freeze a core-source paper limit between one and twelve')
    if scope is not None and config.get('evidence_search_policy') != CANDIDATE_PROTOCOL and (sp is None or sp['max_sources'] != scope['max_core_sources'] or config.get('max_parallel_tasks') != 3): raise FrameworkError('research_round_scope_conflict', 'Focused research scope must match the frozen core source limit and parallel tasks')
    if (rid := config.get(FIELD)) is not None and (not isinstance(rid, str) or not rid.startswith('round-')): raise FrameworkError('research_round_invalid', 'A round identity must name its exact stored start receipt')
    if require_round and config.get('evidence_search_policy') in {POLICY, CANDIDATE_PROTOCOL} and not rid: raise FrameworkError('research_round_required', 'Start a research round before submitting the new Topic-core Policy')
    return rid
def validate_submission(conn, command, config):
    rid, cur, kind = validate_config(config, require_round=command.get('kind') == 'policy'), active(conn), command.get('kind')
    if config.get('mainline_transition'): raise FrameworkError('legacy_continuation_retired', 'Legacy mainline_transition is retired in v2')
    if kind != 'policy':
        if kind == 'topic_bootstrap' and rid and (not cur or rid != cur[FIELD] or processing_scope(conn) != rid or config.get('processing_policy') != FRESH_PROCESSING or command.get('request', {}).get('round_id') != rid): raise FrameworkError('research_round_startup_invalid', 'Fresh startup must retain its exact round authority')
        if cur is not None and kind in {'research_review', 'research_review_recovery'} and rid != cur[FIELD]: raise FrameworkError('research_round_changed', 'Review submission must retain the draft round binding')
        return
    if cur is not None and rid != cur[FIELD]: raise FrameworkError('research_round_inactive', 'A new Policy must explicitly bind the active round')
    if rid:
        if not (stored := get(conn, rid)) or rid != active_id(conn): raise FrameworkError('research_round_invalid', 'Policy round does not match an active stored receipt')
        if stored.get('processing_policy') == FRESH_PROCESSING and not contract_binding(conn, rid): raise FrameworkError('research_round_startup_required', 'Re-run Topic planning and independent startup Audit before Policy')
        if config.get('processing_policy') != stored.get('processing_policy') or config.get('evidence_search_policy') != effective_policy(conn, rid): raise FrameworkError('research_round_policy_conflict', 'The execution must retain its frozen round policies')