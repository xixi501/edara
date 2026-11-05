"""Targeted supplementation over existing source, Review and R2 authorities.

Adapt the retired evidence_planning/evidence_scope semantics, without their
Kernel, state store or budget ledger. A need survives new queries and jobs.
"""
from __future__ import annotations

import json
import re
from contextlib import nullcontext
from urllib.parse import unquote

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.service import ResearchService

PROTOCOL = "atom-evidence/v1"
NEEDS = ("support", "counterexample", "boundary", "extension")
DEFAULT_LIMITS = {"max_rounds": 3, "max_no_progress_rounds": 2, "max_queries": 24,
                  "max_reads": 12, "max_candidates": 4, "max_results_per_query": 20,
                  "max_sections": 4, "max_atoms_per_section": 4, "max_statements_per_section": 4}


class CandidateAssessment(Contract):
    hit_id: str
    relevant: bool
    reason: str = Field(min_length=3)
    limitations: tuple[str, ...] = ()


class CandidateScreen(Contract):
    assessments: tuple[CandidateAssessment, ...]


SCREEN_SYSTEM = """Select candidate sources against the supplied target atom, not Topic vocabulary.
Mechanism, proposition, conditions and measurement determine relevance. Topic is background only.
Shared Topic words alone are insufficient; another domain can bear directly on the same mechanism.
Keep plausible counterexamples and boundary findings even when requested_need is support.
Metadata selection is not scientific acceptance. Return assessments, exactly one per hit:
{hit_id,relevant:boolean,reason,limitations:[]}. Do not infer independent replication from a new paper."""


def limits(config=None):
    value = {**DEFAULT_LIMITS, **(config or {})}
    if set(value) - set(DEFAULT_LIMITS) or any(type(v) is not int or v < 1 for v in value.values()):
        raise FrameworkError("atom_evidence_bounds_invalid", "Evidence limits must be named positive integers")
    return value


def atom_binding(conn, atom_id):
    atom = ResearchService(conn)._evidence(atom_id)
    if atom["kind"] != "atom":
        raise FrameworkError("atom_evidence_target_invalid", "Target must be an admitted atom")
    payload = atom["payload"]
    return {"atom_id": atom_id, "atom_sha256": atom["content_hash"], "proposition": atom["claim"],
            "mechanism": payload.get("mechanism", payload.get("mechanisms", "")),
            "conditions": payload.get("conditions", []),
            "measurement": payload.get("measurement", payload.get("measurements", payload.get("metrics", [])))}


def make_target(binding, requested_need, search_scope, bounds):
    if requested_need not in NEEDS or not isinstance(search_scope, str) or not search_scope.strip():
        raise FrameworkError("atom_evidence_target_invalid", "An explicit need and search scope are required")
    # Scope prose, query wording and changing operation hashes cannot reset a need.
    identity = "aen-" + digest([binding["atom_id"], requested_need])[:32]
    return {**binding, "need_id": identity, "requested_need": requested_need,
            "search_scope": search_scope, "limits": limits(bounds)}


def validate_target(conn, evidence_target):
    target = dict(evidence_target)
    expected = make_target(atom_binding(conn, target.get("atom_id")), target.get("requested_need"),
                           target.get("search_scope"), target.get("limits"))
    if target != expected:
        raise FrameworkError("atom_evidence_target_stale", "Target content and hash must match the exact admitted atom")
    if has_table(conn, "policy_evidence_needs"):
        saved = row(conn, "SELECT target_json FROM policy_evidence_needs WHERE need_id=?", (target["need_id"],))
        if saved and json.loads(saved["target_json"]) != target:
            raise FrameworkError("atom_evidence_need_conflict", "A saved need keeps its original target, scope and limits")
    return target


def initialize(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS policy_evidence_needs (
      need_id TEXT PRIMARY KEY, target_json TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS policy_evidence_rounds (
      job_id TEXT PRIMARY KEY, need_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
      request_json TEXT NOT NULL, query_count INTEGER NOT NULL, status TEXT NOT NULL,
      result_json TEXT, created_at TEXT NOT NULL, UNIQUE(need_id,ordinal));
    CREATE TABLE IF NOT EXISTS policy_evidence_reads (
      need_id TEXT NOT NULL, source_key TEXT NOT NULL, job_id TEXT NOT NULL,
      hit_id TEXT NOT NULL, result_json TEXT, PRIMARY KEY(need_id,source_key));
    CREATE TABLE IF NOT EXISTS policy_evidence_facts (
      need_id TEXT NOT NULL, fact_key TEXT NOT NULL, card_json TEXT NOT NULL,
      job_id TEXT NOT NULL, PRIMARY KEY(need_id,fact_key));
    """)


def costs(conn, job_ids):
    if not job_ids or not has_table(conn, "execution_operations"):
        return {"settled_microusd": 0, "hold_microusd": 0, "unknown_microusd": 0}
    marks = ",".join("?" for _ in job_ids)
    attempts = rows(conn, "WITH RECURSIVE descendants(job_id) AS (SELECT job_id FROM jobs WHERE job_id IN (" + marks +
        ") UNION SELECT j.job_id FROM jobs j JOIN descendants d ON j.parent_job_id=d.job_id) "
        "SELECT a.* FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id "
        "WHERE o.job_id IN (SELECT job_id FROM descendants)", tuple(job_ids))
    return {"settled_microusd": sum(a.get("cost_microusd") or 0 for a in attempts),
            "hold_microusd": sum(a.get("held_microusd") or 0 for a in attempts),
            "unknown_microusd": sum((a.get("held_microusd") or 0) for a in attempts
                                    if a.get("transport_status") == "outcome_unknown" or a.get('billing_status') == 'billing_unknown')}


def _responsibility_key(conn, target):
    source=row(conn,'SELECT e.quote,e.quote_start,e.quote_end,p.raw_sha256 FROM evidence e JOIN papers p ON p.paper_id=e.paper_id WHERE e.evidence_id=?',(target['atom_id'],))
    if not source:
        raise FrameworkError('atom_evidence_source_missing','Search responsibility requires its original source bytes and exact assertion')
    from ..research.service import _normalize
    return digest(_normalize({**source,**{key:target[key] for key in
        ('proposition','mechanism','conditions','measurement','requested_need')}}))


def _responsibility(conn, target):
    from . import research_rounds
    scope=research_rounds.processing_scope(conn)
    if not scope:return None
    paper=row(conn,'SELECT paper_id FROM evidence WHERE evidence_id=?',(target['atom_id'],))
    if not paper or research_rounds.paper_processing_scope(conn,paper['paper_id'])!=scope:
        raise FrameworkError('fresh_atom_required','A complete rerun explores newly derived atoms, not old targets')
    key=_responsibility_key(conn,target)
    current_ids={target['need_id']};historical_ids=set()
    if has_table(conn,'policy_evidence_needs'):
        for saved in rows(conn,'SELECT need_id,target_json FROM policy_evidence_needs ORDER BY rowid'):
            original=json.loads(saved['target_json'])
            if _responsibility_key(conn,original)!=key:continue
            parent=row(conn,'SELECT paper_id FROM evidence WHERE evidence_id=?',(original['atom_id'],))
            owned=research_rounds.paper_processing_scope(conn,parent['paper_id']) if parent else None
            (current_ids if owned==scope else historical_ids).add(saved['need_id'])
    current=research_rounds.get(conn,scope)
    allowance=current['fresh_search_allowance']
    if target['limits']!=allowance:
        raise FrameworkError('fresh_search_allowance_changed','Full recomputation retains its explicitly frozen work bounds')
    return {'responsibility_key':key,'processing_scope':scope,'current_need_ids':sorted(current_ids),
            'historical_need_ids':sorted(historical_ids),'allowance':allowance}


def _group_rounds(conn, identities):
    if not identities or not has_table(conn,'policy_evidence_rounds'):return []
    return rows(conn,'SELECT * FROM policy_evidence_rounds WHERE need_id IN ('+','.join('?' for _ in identities)+') ORDER BY created_at,job_id',tuple(identities))


def _group_reads(conn, identities):
    if not identities or not has_table(conn,'policy_evidence_reads'):return 0
    return conn.execute('SELECT COUNT(*) FROM policy_evidence_reads WHERE need_id IN ('+','.join('?' for _ in identities)+')',tuple(identities)).fetchone()[0]


def _bind_responsibility(conn, target):
    lineage=_responsibility(conn,target)
    if lineage is None:return
    conn.execute('CREATE TABLE IF NOT EXISTS policy_evidence_need_lineage (need_id TEXT PRIMARY KEY,data_json TEXT NOT NULL)')
    for op in ('UPDATE','DELETE'):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_evidence_need_lineage_{op.lower()} BEFORE {op} ON policy_evidence_need_lineage BEGIN SELECT RAISE(ABORT,'immutable evidence responsibility'); END")
    saved=row(conn,'SELECT data_json FROM policy_evidence_need_lineage WHERE need_id=?',(target['need_id'],))
    binding={key:lineage[key] for key in ('responsibility_key','processing_scope','historical_need_ids','allowance')}
    if saved:
        if json.loads(saved['data_json'])!=binding:
            raise FrameworkError('atom_evidence_responsibility_changed','The original work responsibility and authorization cannot be reset')
    else:
        conn.execute('INSERT INTO policy_evidence_need_lineage VALUES(?,?)',(target['need_id'],canonical(binding)))


def need_state(conn, target):
    rounds = rows(conn, "SELECT * FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal", (target["need_id"],)) if has_table(conn, "policy_evidence_rounds") else []
    lineage=_responsibility(conn,target)
    historical=[]
    if lineage:
        rounds=_group_rounds(conn,lineage['current_need_ids'])
        historical=_group_rounds(conn,lineage['historical_need_ids'])
    no_progress = 0
    for item in reversed(rounds):
        result = json.loads(item["result_json"] or "{}")
        if item["status"] != "done" or result.get("new_fact_count", 0) or result.get("acquisition_failures") or result.get('search_failures'):
            break
        no_progress += 1
    pending = next((r for r in rounds if r["status"] != "done"), None)
    bounds = target["limits"]
    query_count = sum(r["query_count"] for r in rounds)
    read_count = conn.execute("SELECT COUNT(*) FROM policy_evidence_reads WHERE need_id=?", (target["need_id"],)).fetchone()[0] if has_table(conn, "policy_evidence_reads") else 0
    if lineage:
        read_count=_group_reads(conn,lineage['current_need_ids'])
    historical_queries=sum(r['query_count'] for r in historical)
    historical_reads=_group_reads(conn,lineage['historical_need_ids']) if lineage else 0
    spending = costs(conn, [r["job_id"] for r in [*rounds,*historical]])
    reason = ("recover_original_round" if pending else "no_new_facts" if no_progress >= bounds["max_no_progress_rounds"] else
              "round_limit" if len(rounds) >= bounds["max_rounds"] else "query_limit" if query_count >= bounds["max_queries"] else
              "read_limit" if read_count >= bounds["max_reads"] else None)
    result={"need_id": target["need_id"], "target": target, "rounds": len(rounds), "queries": query_count,
            "reads": read_count, "consecutive_no_progress": no_progress, "stop_reason": reason,
            "pending_job_id": pending["job_id"] if pending else None, "costs": spending,
            "scientific_sufficiency": "not_determined", "support_gap_closed": False}
    if lineage:
        result.update(rounds=len(rounds)+len(historical),queries=query_count+historical_queries,
            reads=read_count+historical_reads,responsibility_key=lineage['responsibility_key'],
            processing_scope=lineage['processing_scope'],historical_need_ids=lineage['historical_need_ids'],
            historical_counters={'rounds':len(historical),'queries':historical_queries,'reads':historical_reads},
            current_counters={'rounds':len(rounds),'queries':query_count,'reads':read_count},
            fresh_allowance=bounds,cumulative_limits={'max_rounds':len(historical)+bounds['max_rounds'],
                'max_queries':historical_queries+bounds['max_queries'],'max_reads':historical_reads+bounds['max_reads']})
    return result


def query_contract(target, state):
    """Per-need allowance shared by single-task menus and atomic reservation."""
    bounds = state.get('cumulative_limits', target['limits'])
    return {'min_queries': 1, 'max_queries': max(0, bounds['max_queries'] - state.get('queries', 0)),
            'max_results_per_query': target['limits']['max_results_per_query'],
            'blocking_reason': 'atom_evidence_stopped' if state.get('stop_reason') else None}


def begin_round(conn, target, job_id, queries):
    validate_target(conn, target)
    from .topic_core import require_exploration_target
    from . import research_scope
    require_exploration_target(conn, target['atom_id'], job_id=job_id)
    initialize(conn)
    request = canonical({"target": target, "queries": queries})
    with transaction(conn):
        saved = row(conn, "SELECT * FROM policy_evidence_rounds WHERE job_id=?", (job_id,))
        if saved:
            if saved["request_json"] != request:
                raise FrameworkError("atom_evidence_round_conflict", "Recovery must retain its exact round inputs")
            return saved
        # The persisted round is the reservation. Check under the same write
        # transaction, after idempotent replay, so sibling workers cannot overspend.
        research_scope.query_gate(conn, target['atom_id'], queries)
        state = need_state(conn, target)
        if state["stop_reason"]:
            raise FrameworkError("atom_evidence_stopped", state["stop_reason"])
        defects = research_scope.query_failure(queries, query_contract(target, state))
        if defects:
            error = FrameworkError('atom_evidence_query_limit', 'Queries accumulate within the original need')
            error.diagnostics = {'classification': 'task_contract', 'failures': defects, 'correctable': True}
            raise error
        _bind_responsibility(conn,target)
        conn.execute("INSERT OR IGNORE INTO policy_evidence_needs VALUES(?,?,?)", (target["need_id"], canonical(target), now()))
        conn.execute("INSERT INTO policy_evidence_rounds VALUES(?,?,?,?,?,'running',NULL,?)",
                     (job_id, target["need_id"], state["rounds"] + 1, request, len(queries), now()))
        return row(conn, "SELECT * FROM policy_evidence_rounds WHERE job_id=?", (job_id,))


def source_keys(hit):
    """DOI and arXiv versions identify a source family; hashes join admitted copies."""
    values = [str(hit.get(k) or "") for k in ("doi", "external_id", "url")]
    for value in values:
        value = unquote(value).lower().strip()
        doi = re.search(r"10\.\d{4,9}/[^\s?#]+", value)
        if doi:
            return ["doi:" + doi.group(0).rstrip("./")]
        arxiv = re.search(r"(?:arxiv[:/]|abs/|pdf/)(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", value)
        if arxiv:
            return ["arxiv:" + arxiv.group(1)]
    return [str(hit.get("source", "source")) + ":" + str(hit.get("external_id") or hit.get("url") or hit.get("hit_id"))]


def reserve_read(conn, target, hit, job_id):
    key = source_keys(hit)[0]
    with transaction(conn):
        _bound_round(conn, target, job_id)
        saved = row(conn, "SELECT * FROM policy_evidence_reads WHERE need_id=? AND source_key=?", (target["need_id"], key))
        if saved:
            return saved
        count = conn.execute("SELECT COUNT(*) FROM policy_evidence_reads WHERE need_id=?", (target["need_id"],)).fetchone()[0]
        lineage=_responsibility(conn,target)
        if lineage:count=_group_reads(conn,lineage['current_need_ids'])
        from . import research_scope
        research_scope.reserve_read(conn, target['atom_id'])
        if count >= target["limits"]["max_reads"]:
            raise FrameworkError("atom_evidence_read_limit", "Read capacity is cumulative for this need")
        conn.execute("INSERT INTO policy_evidence_reads VALUES(?,?,?,?,NULL)", (target["need_id"], key, job_id, hit["hit_id"]))
        return row(conn, "SELECT * FROM policy_evidence_reads WHERE need_id=? AND source_key=?", (target["need_id"], key))


def finish_round(conn, target, job_id, result):
    with transaction(conn):
        saved = _bound_round(conn, target, job_id)
        if saved["status"] == "done":
            return json.loads(saved["result_json"])
        added = 0
        for card in result.get("cards", []):
            if card["actual_relation"] == "insufficient" or card.get("review_verdict") not in {"accepted", "accepted_with_limits"}:
                continue
            # A new job, query or paraphrase does not make another observed fact.
            key = digest([card["source_identity"], card["quote"], card["actual_relation"]])
            cursor = conn.execute("INSERT OR IGNORE INTO policy_evidence_facts VALUES(?,?,?,?)",
                (target["need_id"], key, canonical(card), job_id))
            added += cursor.rowcount
        value = {**result, "new_fact_count": added, "support_gap_closed": False, "scientific_sufficiency": "not_determined"}
        conn.execute("UPDATE policy_evidence_rounds SET status='done',result_json=? WHERE job_id=?", (canonical(value), job_id))
        return value


def _bound_round(conn, target, job_id):
    saved = row(conn, 'SELECT * FROM policy_evidence_rounds WHERE job_id=?', (job_id,))
    if not saved or saved['need_id'] != target['need_id'] or json.loads(saved['request_json'])['target'] != target:
        raise FrameworkError('atom_evidence_round_conflict', 'The exact original round owns this need and target')
    return saved


def observation(conn):
    if not has_table(conn, "policy_evidence_needs"):
        return []
    result = []
    for item in rows(conn, "SELECT * FROM policy_evidence_needs ORDER BY created_at,need_id"):
        target = json.loads(item["target_json"])
        from . import research_rounds
        scope=research_rounds.scope_id(conn)
        if scope is not None and not research_rounds.allows_evidence(conn,target['atom_id'],round_id=scope):
            continue  # Filter historical work before evaluating current-round limits.
        rounds = rows(conn, "SELECT job_id,ordinal,status,result_json FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal", (target["need_id"],))
        result.append({**need_state(conn, target), 'history_format': 'atom-evidence-history/v2',
            "history": [{**{k: v for k, v in r.items() if k != 'result_json'},
                         "result": json.loads(r['result_json'] or "{}")} for r in rounds]})
    return result


def _owned_round(conn, action_job, target):
    if not has_table(conn, 'policy_evidence_rounds'):
        return None
    return row(conn, 'WITH RECURSIVE owned(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j '
        'JOIN owned p ON j.parent_job_id=p.job_id) SELECT r.* FROM policy_evidence_rounds r '
        'JOIN owned o ON o.job_id=r.job_id WHERE r.need_id=?', (action_job, target['need_id']))


def pending_source_step(conn, step):
    """Reconsider an unfinished original task; this grants no dispatch authority."""
    if step['status'] != 'stale':
        return False
    saved = row(conn, 'SELECT action_job_id,decision_json FROM policy_steps WHERE step_id=?', (step['step_id'],))
    if not saved or not saved['action_job_id']:
        return False
    decision = json.loads(saved['decision_json'])
    params=decision.get('parameters', {})
    members=params.get('members') or [params]
    if decision.get('action') != 'seek_evidence' or not all(m.get('evidence_target') for m in members):
        return False
    original=[_owned_round(conn,saved['action_job_id'],m['evidence_target']) for m in members]
    return all(r and json.loads(r['request_json'])=={'target':m['evidence_target'],'queries':m['queries']}
               for m,r in zip(members,original)) and any(r['status']!='done' for r in original)


def continuation(conn, action_job, decision, before, after):
    """Bind an unfinished source task to its inputs, not the global inventory."""
    params=decision.get('parameters') or {}
    members=params.get('members') or [params]
    if not all(m.get('evidence_target') for m in members):
        return False
    for member in members:
        target=member['evidence_target'];validate_target(conn,target)
        original = _owned_round(conn, action_job, target)
        if original:
            if json.loads(original['request_json']) != {'target': target, 'queries': member['queries']}:
                return False
        else:
            # A sibling can finish before this member even creates its job.
            # Keep the original decision and require unchanged target usage.
            # An already-blocked need is recorded by the original consumer;
            # compatibility alone never grants a new round or model call.
            job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (action_job,))
            if not job or json.loads(job['payload']).get('decision') != decision:
                return False
            from .technical_recovery import task_binding
            single = {**decision, 'parameters': member}
            prior, current = task_binding(before, single), task_binding(after, single)
            # Sibling reservations consume the shared stage allowance. Compare
            # this target's usage. begin_round still checks the actual cap.
            prior.pop('stage', None); current.pop('stage', None)
            if prior != current:
                return False
    origin, current = before.get('evidence_bindings', {}), after.get('evidence_bindings', {})
    references = {m['evidence_target']['atom_id'] for m in members} | set(decision.get('evidence_refs', []))
    if any(key not in origin or current.get(key) != origin[key] for key in references):
        return False
    from .research_observation import scientific_binding
    old, new = scientific_binding(before), scientific_binding(after)
    if old['research'] != new['research']:
        # Source progress updates an unreviewed candidate's search duties or
        # invalidates its derived ReviewPacket. Versions and original judgments
        # stay frozen; a new Review or other scientific change is distinct.
        job = row(conn, 'SELECT created_at FROM jobs WHERE job_id=?', (action_job,))
        prior_versions = {v['version_id']: v for v in before.get('research', {}).get('artifacts', [])}
        projected = []
        for version in after.get('research', {}).get('artifacts', []):
            prior = prior_versions.get(version['version_id'], {}).get('eligibility', {})
            current = version.get('eligibility', {})
            if prior != current:
                bundle = prior.get('review_bundle_id')
                if (not job or row(conn, "SELECT 1 FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=? "
                        "AND (? IS NULL OR bundle_id<>?) AND created_at>=?",
                        (version['version_id'], bundle, bundle, job['created_at']))):
                    return False
                derived = {'search_obligations', 'blocking_reasons', 'required_actions'}
                search_progress = (prior.get('search_obligations')
                    and prior.get('qualification') == current.get('qualification') == 'undetermined'
                    and bundle is None and current.get('review_bundle_id') is None
                    and not prior.get('review_completed') and not current.get('review_completed')
                    and {k: v for k, v in prior.items() if k not in derived}
                        == {k: v for k, v in current.items() if k not in derived}
                    and (current.get('search_obligations') or current.get('blocking_reasons') == [{'code': 'reviews_missing'}]))
                if not search_progress and (not bundle or not prior.get('review_completed')
                        or current.get('review_bundle_id') is not None
                        or current.get('blocking_reasons') != [{'code': 'reviews_missing'}]):
                    return False
                current = prior
            projected.append((version['version_id'], current))
        keys = ('topic_contract', 'current_selection', 'selection_revision', 'review_policy_version')
        old['research'] = {k: before.get('research', {}).get(k) for k in keys}
        new['research'] = {k: after.get('research', {}).get(k) for k in keys}
        old['research']['artifacts'] = [(v['version_id'], v.get('eligibility', {})) for v in prior_versions.values()]
        new['research']['artifacts'] = projected
    # Another core's assessment changes the global record digest, but not this
    # reserved source task. Freeze the actual round/CoreSet and target instead.
    for view, binding in ((before, old), (after, new)):
        binding.pop('topic_core_material_signature', None)
        binding['core_scope'] = {key: (view.get('topic_core') or {}).get(key) for key in ('round_id','core_set_id')}
    for binding in (old, new):
        binding['evidence_bindings'] = {key: origin[key] for key in references}
        binding.pop('atom_evidence_needs', None)
    return old == new


def _call(db, client, parent_job, kind, system, packet, transform):
    from ..execution.context import job_scope, current_context
    from ..execution.correction import complete_validated
    from ..execution.output_catalog import contract_for_call
    from ..execution.output_contract import decode_output
    from .entrypoints import start_job, finish_job
    with nullcontext() if (current_context(db.conn) or {}).get('parent_job_id') == parent_job else job_scope(db, parent_job):
        child = start_job(db, kind=kind, phase="policy_actions", payload={"system": system, "user": packet}, reuse_terminal=True)
        saved = db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (child,))
        if saved["status"] == "done" and saved["result"]:
            return json.loads(saved["result"])
        with job_scope(db, child):
            user = canonical(packet)
            contract = contract_for_call(kind, user)
            value = complete_validated(client, system, user, job_id=child, kind=kind,
                validator=lambda raw: transform(decode_output(raw, contract)['payload']))
            finish_job(db, child, result=value)
            return value


def _screen_checkpoint(conn, parent_job, target, topic, candidates):
    """Use the original screening packet despite this round's own admissions."""
    from ..execution.correction import consumed_output_receipt
    saved = rows(conn, "SELECT * FROM jobs WHERE parent_job_id=? AND kind='atom_evidence_screen' AND phase='policy_actions' ORDER BY rowid", (parent_job,))
    if not saved:
        return None
    if len(saved) != 1:
        raise FrameworkError('atom_evidence_screen_conflict', 'The round has multiple frozen screening packets')
    job = saved[0]
    packet = json.loads(job['payload'])
    original = packet.get('user') or {}
    if packet.get('system') != SCREEN_SYSTEM or original.get('evidence_target') != target or original.get('topic_background') != topic:
        raise FrameworkError('atom_evidence_screen_conflict', 'The original screening target or scope changed')
    frozen = original.get('candidates', [])
    old = {h['hit_id']: h for h in frozen}
    current = {h['hit_id']: h for h in candidates}
    if len(old) != len(frozen) or len(current) != len(candidates):
        raise FrameworkError('atom_evidence_screen_conflict', 'Screening inputs contain duplicate identities')
    mutable = {'status', 'admitted_paper_id', 'admission_status', 'pdf_path', 'admission_error'}
    for identity in old.keys() & current.keys():
        if ({k: v for k, v in old[identity].items() if k not in mutable}
                != {k: v for k, v in current[identity].items() if k not in mutable}):
            raise FrameworkError('atom_evidence_screen_conflict', 'Scientific source metadata changed after screening')
    deferred = [hit for hit in candidates if hit['hit_id'] not in old]
    if job['status'] != 'done':
        return {'candidates': frozen, 'result': None, 'job_id': job['job_id'], 'deferred_hits': deferred}
    try:
        result = CandidateScreen.model_validate(json.loads(job['result'])).model_dump(mode='json')
        identities = [a['hit_id'] for a in result['assessments']]
        if len(set(identities)) != len(identities) or set(identities) != set(old):
            raise ValueError('screen coverage changed')
        calls = rows(conn, "SELECT * FROM calls WHERE job_id=? AND kind='atom_evidence_screen'", (job['job_id'],)) if has_table(conn, 'calls') else []
        for call in calls:
            request = json.loads(call['request_json'])
            if request.get('system') != SCREEN_SYSTEM or json.loads(request.get('user', '{}')) != original:
                raise ValueError('screen call input changed')
            output = (consumed_output_receipt(conn, call['call_id'], job_id=job['job_id'])['result']
                      if call['provider'] == 'live' else json.loads(call['response_json']))
            if CandidateScreen.model_validate(output).model_dump(mode='json') != result:
                raise ValueError('screen result no longer matches its consumed call')
        if len(calls) != 1:
            from .search_obligations import research_mode
            if calls or research_mode(conn) == 'live':
                raise ValueError('screen call is absent or ambiguous')
    except (ValueError, TypeError, KeyError, FrameworkError) as error:
        raise FrameworkError('atom_evidence_screen_unverified', 'The original screen receipt cannot be verified') from error
    return {'candidates': frozen, 'result': result, 'job_id': job['job_id'], 'deferred_hits': deferred}


def run(actions, decision, job_id):
    """One bounded round; persisted child jobs own all recovery and expenditure."""
    from ..p1b.agents import Critic
    from ..p2.agents import CrossLinker
    from ..scout.admission import AdmissionRunner, project_source_evidence
    from ..scout.runner import ScoutRunner
    from ..execution.context import job_scope, current_context
    from .entrypoints import start_job, finish_job

    db, dispatcher = actions.db, actions.dispatcher
    params = decision["parameters"]
    target = validate_target(db.conn, params["evidence_target"])
    client, queries, requested = actions._search_configuration(decision)
    prior = begin_round(db.conn, target, job_id, queries)
    if prior["status"] == "done":
        return json.loads(prior["result_json"])
    assessor = dispatcher.evidence_assessor or dispatcher.p2_clients.get("cross")
    reviewer = dispatcher.p2_clients.get("critic")
    if assessor is None or reviewer is None:
        raise FrameworkError("atom_evidence_review_required", "Targeted evidence needs a relationship author and independent Critic")
    bounds = target["limits"]
    scout = ScoutRunner(dispatcher.workspace, client, mode=dispatcher.mode,
                         max_queries=len(queries), max_results=min(requested, bounds["max_results_per_query"]))
    try:
        search = scout.run(actions.research.current_contract()["payload"]["topic"], queries, evidence_target=target)
    finally:
        scout.close()
    if search.get('status') != 'done' and not search.get('literature_hits'):
        # Retain the original pending round and query receipts for recovery.
        # An unavailable transport is not an empty scientific search.
        raise FrameworkError('resource_unavailable', 'Evidence search is unavailable; recover the original round',
                             classification='source_unavailable')
    hits, seen, duplicates = [], set(), []
    for hit in search.get("literature_hits", []):
        key = source_keys(hit)[0]
        if key in seen:
            duplicates.append(hit["hit_id"])
        else:
            seen.add(key)
            hits.append(hit)
    checkpoint = _screen_checkpoint(db.conn, job_id, target, actions.research.current_contract()['payload']['topic'], hits)
    if checkpoint:
        hits = checkpoint['candidates']
    def screening(raw):
        return CandidateScreen.model_validate(raw).model_dump(mode="json")
    screen = (checkpoint['result'] if checkpoint and checkpoint['result'] is not None else _call(db, assessor, job_id, "atom_evidence_screen", SCREEN_SYSTEM,
        {"evidence_target": target, "topic_background": actions.research.current_contract()["payload"]["topic"], "candidates": hits}, screening)) if hits else {"assessments": []}
    selected = {a["hit_id"] for a in screen["assessments"] if a["relevant"]}
    chosen = [h for h in hits if h["hit_id"] in selected][:bounds["max_candidates"]]
    cards, failures, reads, reused, unread = [], [], [], [], [h["hit_id"] for h in hits if h["hit_id"] in selected and h not in chosen]
    source_projections = []
    for index, hit in enumerate(chosen):
        try:
            reservation = reserve_read(db.conn, target, hit, job_id)
        except FrameworkError as error:
            if error.code != 'atom_evidence_read_limit':
                raise
            unread.extend(h['hit_id'] for h in chosen[index:])
            break
        if reservation["job_id"] != job_id:
            if reservation["result_json"] is None:
                raise FrameworkError("atom_evidence_recovery_required", "Recover the original source operation before another round")
            reused.append(hit["hit_id"])
            continue
        from ..execution.parallel import keyed_lock
        with keyed_lock(db.conn, reservation["source_key"]):
            with nullcontext() if (current_context(db.conn) or {}).get('parent_job_id') == job_id else job_scope(db, job_id):
                child = start_job(db, kind="atom_evidence_source", phase="policy_actions",
                    payload={"evidence_target": target, "hit_id": hit["hit_id"]}, reuse_terminal=True)
            saved = db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (child,))
            if saved["status"] == "done" and saved["result"]:
                source = json.loads(saved["result"])
            else:
                with job_scope(db, child):
                    from .source_reading import acquisition_failure
                    source = acquisition_failure(db.conn,child,hit['hit_id'])
                    if source is None:
                        admission = AdmissionRunner(dispatcher.workspace)
                        try:
                            source = admission.run(hit["hit_id"], document=dispatcher.supplement_document,
                                mode=dispatcher.admission_mode, model_config=dispatcher.admission_model_config,
                                parser_config=dispatcher.parser_config, budget_microusd=decision["budget_microusd"], evidence_target=target)
                        except FrameworkError as error:
                            from .entrypoints import raise_if_control
                            raise_if_control(error)
                            receipt=getattr(error,'public_source_receipt',None)
                            source=acquisition_failure(db.conn,child,hit['hit_id'],
                                download_job_id=receipt.get('job_id')) if receipt else None
                            if source is None:raise
                        finally:
                            admission.close()
                    finish_job(db, child, result=source)
            if source.get('protocol') == 'atom-source-unavailable/v1':
                from .source_reading import verify_acquisition_failure
                verify_acquisition_failure(db.conn,source)
        db.execute("UPDATE policy_evidence_reads SET result_json=? WHERE need_id=? AND source_key=?",
            (canonical(source), target["need_id"], reservation["source_key"]))
        db.conn.commit()
        reads.append(source)
        if source.get("status") not in {"admitted", "no_relevant_sections", "no_source_bound_evidence"}:
            failures.append({"hit_id": hit["hit_id"], "outcome": source})
            continue
        effective = project_source_evidence(db, source, evidence_target=target)
        projection = {"source_job_id": child, "hit_id": hit["hit_id"], **effective["evidence_projection"]}
        source_projections.append(projection)
        if not db.fetchone("SELECT 1 FROM events WHERE kind='source_endpoints_projected' AND reference=? AND payload=?",
                           (child, json.dumps(projection, ensure_ascii=False, sort_keys=True))):
            db.event(source["paper_id"], "source_endpoints_projected", child, projection)
        if effective["status"] != "admitted":
            continue
        if source['paper_id'] == actions.research._evidence(target['atom_id'])['paper_id']:
            reused.append(hit['hit_id'])
            continue
        evidence_ids = [identity for identity in effective['evidence_ids'] if identity != target['atom_id']]
        if not evidence_ids:
            continue
        relations = CrossLinker(db, assessor).run_target(target, evidence_ids, job_id)
        reviewed = Critic(db, reviewer).run_cross_edges(target, relations["edge_ids"], job_id)
        by_edge = {r["edge_id"]: r for r in reviewed["reviews"]}
        for assessment in relations["assessments"]:
            evidence = actions.research._evidence(assessment["evidence_id"])
            review = by_edge.get(assessment.get("edge_id"), {})
            cards.append({**assessment, "requested_need": target["requested_need"], "need_id": target["need_id"],
                "source_ref": hit["hit_id"], "source_identity": evidence["raw_sha256"], "source_family": reservation["source_key"],
                "paper_id": evidence["paper_id"], "section_id": evidence["section_id"], "quote": evidence["quote"],
                "quote_start": evidence["quote_start"], "quote_end": evidence["quote_end"],
                "measurement": evidence["payload"].get("measurement", evidence["payload"].get("metric", [])),
                "limitations": assessment.get("limitations", []), "review_id": review.get("review_id"),
                "review_verdict": review.get("verdict", "not_reviewed"), "independence": "not_established",
                "detail_ref": {"action": "inspect", "target": evidence["evidence_id"]}})
    result = {"status": "done", "protocol": PROTOCOL, "evidence_target": target, "search": search,
              "screen": screen, "reads": reads, "cards": cards, "acquisition_failures": failures,
              "source_projections": source_projections,
              "deferred_search_hits": checkpoint['deferred_hits'] if checkpoint else [],
              "unread_source_refs": unread, "duplicate_source_refs": duplicates, "reused_source_refs": reused,
              "search_failures": search.get('errors', []),
              "search_outcome": "no_hits" if not hits else "results_returned", "scientific_acceptance": False}
    return finish_round(db.conn, target, job_id, result)


def run_batch(actions, decision, job_id):
    """Execute Policy-selected atom needs as isolated, bounded child jobs."""
    from ..execution.context import current_context, job_scope
    from ..execution.parallel import ParallelTask, run_bounded
    from ..execution.service import RuntimeControlError, RuntimeService
    from .actions import ResearchActions
    from .dispatch import Dispatcher
    from .entrypoints import finish_job, raise_if_control, start_job
    from .runtime import _p2_clients, _search
    from . import research_scope as scope_policy

    members = list((decision.get('parameters') or {}).get('members') or [])
    if not members or len(members) > 3:
        raise FrameworkError('atom_evidence_batch_invalid', 'Select between one and three atom evidence members')
    identities = [item['evidence_target']['atom_id'] for item in members]
    if len(identities) != len(set(identities)):
        raise FrameworkError('atom_evidence_batch_invalid', 'Batch targets must be distinct')
    context = current_context(actions.db.conn)
    execution = RuntimeService(actions.db.conn).get_execution(context['execution_id'])
    max_workers = scope_policy.parallel_workers(execution['config'])
    config = execution['config']

    def worker(worker_db, member):
        budget = int(config.get('budget_microusd', 50_000))
        clients = _p2_clients(worker_db, config, budget)
        fake = config.get('mode', 'fake') == 'fake'
        dispatcher = Dispatcher(actions.dispatcher.workspace, mode=config.get('mode', 'fake'),
            scout_search=(actions.dispatcher.scout_search if fake else _search(config)),
            supplement_search=(actions.dispatcher.supplement_search if fake else _search(config)),
            admission_mode=config.get('supplement_admission_mode', actions.dispatcher.admission_mode),
            admission_model_config=(config.get('supplement_admission_model_config')
                                    or actions.dispatcher.admission_model_config),
            parser_config=config.get('parser_config') or actions.dispatcher.parser_config,
            supplement_document=config.get('supplement_document') or actions.dispatcher.supplement_document,
            p2_clients=clients,
            evidence_assessor=clients.get('cross'))
        child = start_job(worker_db, kind='atom_evidence_batch_item', phase='policy_actions',
                          payload={'evidence_target':member['evidence_target'],
                                   'queries':member['queries'],
                                   'max_results':member.get('max_results', 4)}, reuse_terminal=True, reuse_isolated=True)
        saved = worker_db.fetchone('SELECT status,result FROM jobs WHERE job_id=?', (child,))
        if saved['status'] == 'done' and saved['result']:
            return {'status':'done','job_id':child,'result':json.loads(saved['result'])}
        if saved['status'] == 'blocked' and saved['result']:
            failure = json.loads(saved['result']).get('failure')
            from .technical_recovery import batch_reentry
            if failure and not batch_reentry(worker_db.conn, child, failure):
                return {'status':'isolated','job_id':child,'failure':failure}
        member_decision = {**decision, 'parameters': {**member,
            'evidence_target': member['evidence_target'],
            'queries': member['queries'],
            'max_results': member.get('max_results', 4)}}
        try:
            with job_scope(worker_db, child):
                worker_actions = ResearchActions(dispatcher, worker_db)
                result = run(worker_actions, member_decision, child)
            finish_job(worker_db, child, result=result)
            return {'status':'done','job_id':child,'result':result}
        except Exception as error:
            raise_if_control(error)
            from .failure_recovery import capture
            from .research_observation import snapshot
            view = snapshot(worker_db.conn, research_scope=config.get('research_scope'),
                            include_action_menu=False, include_search_audit=False)
            failure = capture(worker_db.conn, member_decision, view, error, job_id=child)
            finish_job(worker_db, child,
                status='blocked',
                error=error, result={'failure':failure})
            return {'status':'isolated', 'job_id':child, 'failure':failure}

    bundle = run_bounded(actions.db.conn,
        [ParallelTask(item['evidence_target']['atom_id'], lambda db, item=item: worker(db, item)) for item in members],
        max_workers=max_workers)
    results = []
    for identity, outcome in bundle['results'].items():
        if outcome['status'] != 'done':
            error = FrameworkError(outcome.get('code') or 'atom_evidence_batch_failed',
                                   outcome.get('error') or 'Atom evidence worker failed')
            error.diagnostics = outcome.get('diagnostics', {})
            raise error
        wrapped = outcome['result']
        if wrapped.get('status') == 'isolated':
            if wrapped['failure']['next_action'] == 'pause_for_reconciliation':
                raise RuntimeControlError('runtime_integrity_wait', 'A batch member requires reconciliation of its effects')
            results.append({'atom_id': identity, **wrapped})
            continue
        value = wrapped['result']
        results.append({'atom_id':identity, 'job_id':wrapped['job_id'],
                        'status':value.get('status'), 'protocol':value.get('protocol'),
                        'new_fact_count':value.get('new_fact_count', 0),
                        'support_gap_closed':value.get('support_gap_closed', False),
                        'scientific_sufficiency':value.get('scientific_sufficiency')})
    return {'status':'partial' if any(v.get('status') == 'isolated' for v in results) else 'done','protocol':'atom-evidence-batch/v1','members':results,
            'parallel':{'max_workers':bundle['max_workers'],'tasks':len(members)},
            'scientific_acceptance':False}
