"""Read-only research observation over one R1/R2 SQLite snapshot."""
from __future__ import annotations

from . import research_rounds

from ..execution.read_scope import scoped_read

import json
import sqlite3
from pathlib import Path

from ..research.service import ResearchService
from ..research.store import digest, has_table
from ..execution.service import RuntimeService
from ..storage.readonly import open_readonly_sqlite
from .science_models import ACTIONS, EXPERIMENT_ACTIONS, EXPERIMENT_KINDS


def _rows(conn, table, sql, args=()):
    return [dict(row) for row in conn.execute(sql, args)] if has_table(conn, table) else []


COLLECTION_KEYS = {"literature_hits": "hit_id", "evidence": "evidence_id", "sources": "paper_id", "search_history": "job_id",
                   "outcomes": "step_id", "executions": "execution_id", "policy_steps": "step_id",
                   "sections": "section_id", "strategy_windows": "window_id"}
MATERIAL_WINDOW_ACTIONS = 5


def tree_projection(conn):
    """Read branch costs from original jobs; the tree never owns expenditure."""
    from .research_tree import view, TERMINAL_TARGETS
    tree = view(conn)
    if not tree:
        return {}
    from .atom_evidence import costs
    service = ResearchService(conn)
    execution = None
    from .research_tree import configuration
    binding = configuration(conn)
    if binding and binding.get('execution_id'):
        execution = RuntimeService(conn).get_execution(binding['execution_id'])
    for branch in tree['branches']:
        identities = set(branch['version_ids'])
        jobs = {service.get_version(identity)['job_id'] for identity in identities}
        if identities:
            marks = ','.join('?' for _ in identities)
            if has_table(conn, 'research_review_bundles'):
                jobs.update(r[0] for r in conn.execute('SELECT job_id FROM research_review_bundles WHERE '
                    "json_extract(binding_json,'$.version_id') IN ("+marks+')', tuple(identities)))
            jobs.update(r[0] for r in conn.execute("SELECT job_id FROM jobs WHERE json_extract(payload,'$.plan_version_id') IN ("+marks+
                ") OR json_extract(payload,'$.target_version_id') IN ("+marks+')', (*identities, *identities)))
        branch['costs'] = costs(conn, sorted(jobs))
        branch['cost_scope'] = 'original version and exact target jobs; shared planning costs remain in the Topic total'
        event = next((e for e in reversed(tree.get('events', []))
                      if branch['branch_id'] in {e.get('branch_id'), e.get('abandoned_branch_id')}), {})
        branch['reason'] = event.get('reason', '')
        branch['disposition_basis'] = event.get('basis')
        if branch.get('active') and execution and tree['status'] not in TERMINAL_TARGETS:
            if execution.get('desired_control') == 'pause' or execution['status'] == 'paused':
                branch.update(status='paused', wait_reason='paused by original execution control')
            elif execution['status'] == 'waiting':
                branch.update(status='waiting', wait_reason=execution.get('error') or (execution.get('result') or {}).get('status') or 'original execution waiting')
    return {**tree, 'enabled': True}


def scientific_binding(view):
    """The shared recovery CAS projection excludes an action's own source bookkeeping."""
    mandate = view.get("mandate")
    if isinstance(mandate, dict):
        mandate = {key: value for key, value in mandate.items() if key != "execution_window_steps"}
    return {"research": view.get("research", {}).get("snapshot_token"), "mandate": mandate,
            "focus": view.get("binding_focus", view.get("focus")), "evidence_bindings": view.get("evidence_bindings", {}),
            "uploads": [{key: value for key, value in item.items() if key in {"source", "document_sha256", "title", "exists"}}
                        for item in view.get("staged_documents", [])],
            "active_candidate_artifact_ids": sorted(view.get("active_candidate_artifact_ids", [])),
            "assessments": view.get("evidence_assessments", []),
            **({'atom_evidence_needs': [{k: n[k] for k in ('need_id', 'target', 'rounds', 'queries', 'reads', 'stop_reason', 'pending_job_id')}
                                       for n in view['atom_evidence_needs']]} if 'atom_evidence_needs' in view else {}),
            **({'active_path_revision': view['research_tree']['active_path_revision']} if view.get('research_tree') else {}),
            **({'topic_core_material_signature':view['topic_core_material_signature']} if 'topic_core_material_signature' in view else {}),
            **({'search_recovery_protocol': view['search_recovery_protocol']} if 'search_recovery_protocol' in view else {}),
            **({'qualified_reopen_protocol': view['qualified_reopen_protocol']} if 'qualified_reopen_protocol' in view else {}),
            "experimental_inputs": view.get("experiments", {}).get("scientific_snapshot", {})}


def _unscoped_collection(conn, collection):
    if collection == "literature_hits":
        return _rows(conn, "scout_hits", "SELECT * FROM scout_hits ORDER BY rowid DESC,hit_id")
    if collection == "evidence":
        return _rows(conn, "evidence", "SELECT evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status "
                     "FROM evidence WHERE status='admitted' ORDER BY rowid DESC,evidence_id")
    if collection == "sources":
        from .source_reading import sources
        return sources(conn)
    if collection == "search_history":
        from ..scout.runner import search_history
        return [{key: value for key, value in record.items() if key not in {"payload", "result"}}
                for record in search_history(conn)]
    if collection == "sections":
        return [{**section, "paper_id": source["paper_id"], "paper_title": source.get("title")}
                for source in _collection(conn, "sources") for section in source.get("sections", [])]
    if collection == "strategy_windows":
        from .science import PolicyScienceService
        return list(reversed(PolicyScienceService(conn).progress()["strategy_windows"]))
    if collection == "outcomes":
        return [json.loads(item["data_json"]) for item in _rows(conn, "policy_science_outcomes",
                "SELECT data_json FROM policy_science_outcomes ORDER BY rowid DESC")]
    if collection == "executions":
        return [RuntimeService(conn).get_execution(item["execution_id"]) for item in _rows(conn, "execution_state",
                "SELECT execution_id FROM execution_state ORDER BY rowid DESC")]
    if collection == "policy_steps":
        return _rows(conn, "policy_steps", "SELECT * FROM policy_steps ORDER BY rowid DESC")
    from ..domain.contracts import FrameworkError
    raise FrameworkError("inspection_collection_invalid", "Only advertised material collections can be paged")


def _collection(conn, collection):
    values = research_rounds.filter_collection(conn, collection, _unscoped_collection(conn, collection))
    priority_field = {'literature_hits':'hit_ids','sources':'paper_ids','sections':'section_ids'}.get(collection)
    if priority_field:
        from .topic_core_materials import reading_priority
        priority = reading_priority(conn)[priority_field]
        order = {identity:index for index,identity in enumerate(priority)}
        values.sort(key=lambda item:order.get(item[COLLECTION_KEYS[collection]],len(order)))
    if collection == 'literature_hits':
        from ..research.design_oversight import GROUNDED, protocol as oversight_protocol
        if oversight_protocol(conn) == GROUNDED:
            from ..scout.admission import is_open_pdf_candidate
            values.sort(key=lambda item: (
                0 if item.get('status') != 'rejected' and is_open_pdf_candidate(item.get('url', ''), item.get('source', '')) else 1
            ))
    return values


def _page_info(collection, total, offset, limit, visible=0):
    return {"collection": collection, "cursor": str(offset), "limit": limit, "total": total,
            "next_cursor": str(offset + limit) if offset + limit < total else None,
            "previous_cursor": str(max(0, offset - limit)) if offset else None, "first_cursor": "0",
            "visible": visible, "omitted": max(0, total - visible),
            "cursor_scope": "current_collection_order; re-read a page when collection_hash changes",
            "detail_ref": {"target": "collection:" + collection, "collection": collection, "cursor": "0", "limit": limit}}


def _collection_identities(conn, collection):
    # Directory hashes need scope and order, not every execution's jobs,
    # budget and transport diagnostics. Detail pages still load full records.
    if collection == "executions":
        values = [{"execution_id": item["execution_id"], "config": json.loads(item["config_json"])}
                  for item in _rows(conn, "execution_state",
                      "SELECT execution_id,config_json FROM execution_state ORDER BY rowid DESC")]
        values = research_rounds.filter_collection(conn, collection, values)
    elif collection in {'policy_steps', 'outcomes'}:
        table = 'policy_steps' if collection == 'policy_steps' else 'policy_science_outcomes'
        fields = 'step_id,policy_run_id' if collection == 'policy_steps' else "step_id,json_extract(data_json,'$.round_id') AS round_id"
        values = _rows(conn, table, 'SELECT ' + fields + ' FROM ' + table + ' ORDER BY rowid DESC')
        values = research_rounds.filter_collection(conn, collection, values)
    else:
        values = _collection(conn, collection)
    return [item[COLLECTION_KEYS[collection]] for item in values]


def material_page(conn, collection, *, cursor=None, limit=50):
    from ..domain.contracts import FrameworkError
    if type(limit) is not int or not 1 <= limit <= 100 or cursor is not None and (not isinstance(cursor, str) or not cursor.isdigit()):
        raise FrameworkError("inspection_page_invalid", "Use an advertised cursor and a limit between 1 and 100")
    items = _collection(conn, collection)
    offset = int(cursor or "0")
    selected = items[offset:offset + limit]
    return {**_page_info(collection, len(items), offset, limit, len(selected)), "items": selected,
            "page_hash": digest(selected), "collection_hash": digest([item[COLLECTION_KEYS[collection]] for item in items])}


def _material_refs(value):
    """Only declared identifiers retain material; scientific prose is not a filter."""
    keys = {"target", "identity", "hit_id", "paper_id", "source_ref", "evidence_id", "evidence_refs", "atom_id",
            "evidence_ids", "source_refs", "source_ids", "hit_ids", "inspected_source_ids"}
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys:
                found.update(v for v in (item if isinstance(item, (list, tuple)) else [item]) if isinstance(v, str))
            found.update(_material_refs(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.update(_material_refs(item))
    return found


def _unscoped_recent_inspections(conn):
    # Count one dispatch action, not its model/parser child jobs. Standalone
    # historical action jobs have a bounded fallback when no dispatch rows exist.
    actions = _rows(conn, "jobs", "SELECT job_id,rowid AS action_row FROM jobs WHERE phase='policy_dispatch' AND kind LIKE 'policy_%' "
                    "ORDER BY rowid DESC LIMIT ?", (MATERIAL_WINDOW_ACTIONS,))
    parent = bool(actions)
    if not actions:
        actions = _rows(conn, "jobs", "SELECT job_id FROM jobs WHERE phase='policy_actions' AND kind LIKE 'policy_%' "
                        "ORDER BY rowid DESC LIMIT ?", (MATERIAL_WINDOW_ACTIONS,))
    if not actions:
        return []
    if parent and "parent_job_id" not in {column[1] for column in conn.execute("PRAGMA table_info(jobs)")}:
        return _rows(conn, "jobs", "SELECT job_id,result FROM jobs WHERE kind='policy_inspect' AND phase='policy_actions' "
                     "AND status='done' AND result IS NOT NULL AND rowid>=? ORDER BY rowid DESC", (actions[-1]["action_row"],))
    field = "parent_job_id" if parent else "job_id"
    placeholders = ",".join("?" for _ in actions)
    return _rows(conn, "jobs", "SELECT job_id,result FROM jobs WHERE kind='policy_inspect' AND phase='policy_actions' "
                 "AND status='done' AND result IS NOT NULL AND " + field + " IN (" + placeholders + ") ORDER BY rowid DESC",
                 tuple(item["job_id"] for item in actions))


def _recent_inspections(conn):
    return [x for x in _unscoped_recent_inspections(conn) if research_rounds.scoped_job(conn, x['job_id'])]


def _material_views(conn, *, protected=(), compact=False):
    limits = {"literature_hits": 16, "evidence": 60, "sources": 20, "search_history": 20}
    if compact:
        limits = {name: 12 for name in (*limits, "sections", "strategy_windows")}
    full = {name: _collection(conn, name) for name in limits}
    visible = {name: {item[COLLECTION_KEYS[name]]: item for item in full[name][:limit]} for name, limit in limits.items()}
    pages = {name: _page_info(name, len(full[name]), 0, limit) for name, limit in limits.items()}
    for name, table in (("outcomes", "policy_science_outcomes"), ("executions", "execution_state"), ("policy_steps", "policy_steps")):
        identities = _collection_identities(conn, name)
        pages[name] = {**_page_info(name, len(identities), 0, 20), "collection_hash": digest(identities)}
        if compact:
            pages[name] = {**_page_info(name, len(identities), 0, 12), "collection_hash": digest(identities),
                           "item_ids": identities[:12]}
    for name in full:
        pages[name]["collection_hash"] = digest([item[COLLECTION_KEYS[name]] for item in full[name]])
        if compact:
            pages[name]["item_ids"] = [item[COLLECTION_KEYS[name]] for item in full[name][:limits[name]]]
    indexed = {name: {item[COLLECTION_KEYS[name]]: item for item in values} for name, values in full.items()}
    def retain(identities):
        for identity in sorted(identities):
            for name in visible:
                item = indexed[name].get(identity)
                if item is not None:
                    visible[name][identity] = item
                    paper = item.get("paper_id") or item.get("admitted_paper_id")
                    if paper in indexed["sources"]:
                        visible["sources"][paper] = indexed["sources"][paper]
    seen_pages = set()
    for inspection_order, saved in enumerate(_recent_inspections(conn)):
        inspected = json.loads(saved["result"])
        page = inspected.get("page") or {}
        name = page.get("collection")
        if not page:
            retain(_material_refs(inspected))
        if name not in pages or name in seen_pages:
            continue
        seen_pages.add(name)
        for item in page.get("items", []):
            identity = item.get(COLLECTION_KEYS[name])
            if name in visible and identity in indexed[name]:
                visible[name][identity] = indexed[name][identity]
        offset, limit = int(page.get("cursor") or 0), int(page.get("limit") or pages[name]["limit"])
        pages[name] = {**_page_info(name, pages[name]["total"], offset, limit, len(page.get("items", []))),
                       "collection_hash": pages[name]["collection_hash"], "inspected_job_id": saved["job_id"],
                       "inspected_page_hash": page.get("page_hash"), "inspected_collection_hash": page.get("collection_hash"),
                       "cursor_stale": (page["collection_hash"] != pages[name]["collection_hash"]) if page.get("collection_hash") else None}
        if compact:
            pages[name]["item_ids"] = [item[COLLECTION_KEYS[name]] for item in page.get("items", [])
                                       if item.get(COLLECTION_KEYS[name]) and (name not in indexed or
                                           item[COLLECTION_KEYS[name]] in indexed[name])]
            pages[name]["inspected_order"] = inspection_order
    retain(_material_refs(protected))
    for step in _rows(conn, "policy_steps", "SELECT decision_json,audit_json FROM policy_steps WHERE status NOT IN "
                      "('done','done_recovered','stale','dry_run','audit_revise','audit_reject','cancelled','stopped')"):
        retain(_material_refs([json.loads(step["decision_json"] or "{}"), json.loads(step["audit_json"] or "{}")]))
    for job in _rows(conn, "jobs", "SELECT payload FROM jobs WHERE phase IN ('policy_dispatch','policy_actions') "
                     "AND kind LIKE 'policy_%' AND status IN ('queued','running','blocked')"):
        retain(_material_refs(json.loads(job["payload"] or "{}").get("decision", {})))
    for name in pages:
        if name in visible:
            pages[name]["visible"] = len(visible[name])
            pages[name]["omitted"] = len(full[name]) - len(visible[name])
        pages[name]["inspect_window_actions"] = MATERIAL_WINDOW_ACTIONS
    return {name: list(values.values()) for name, values in visible.items()}, pages


def detail(conn, target):
    """Resolve actual stored identities. ID spelling has no routing authority."""
    collections = {"collection:" + name: name for name in COLLECTION_KEYS}
    if target in collections:
        return {"kind": "collection", "item": material_page(conn, collections[target])}
    if has_table(conn, "execution_state"):
        execution = RuntimeService(conn).get_execution(target)
        if execution:
            return {"kind": "execution", "item": execution}
    service = ResearchService(conn)
    version = service.get_version(target) if has_table(conn, "research_versions") else None
    if version:
        return {"kind": version["kind"], "item": version, "eligibility": service.eligibility(target)}
    outcomes = _rows(conn, "policy_science_outcomes", "SELECT data_json FROM policy_science_outcomes WHERE step_id=?", (target,))
    outcome = json.loads(outcomes[0]["data_json"]) if outcomes else None
    for table, key, kind in (("evidence", "evidence_id", "evidence"), ("scout_hits", "hit_id", "literature_hit"),
                             ("p2_gaps", "gap_id", "gap"), ("sections", "section_id", "section"),
                             ("papers", "paper_id", "source"), ("policy_steps", "step_id", "policy_decision"),
                             ("jobs", "job_id", "job")):
        rows = _rows(conn, table, f"SELECT * FROM {table} WHERE {key}=?", (target,))
        if rows:
            if kind == "source":
                from ..scout.admission import source_state
                return {"kind": kind, "item": rows[0], "source_state": source_state(conn, paper_id=target)}
            return {"kind": kind, "item": rows[0], **({"outcome": outcome} if kind == "policy_decision" and outcome else {})}
    if outcome:
        return {"kind": "research_outcome", "item": outcome}
    if has_table(conn, "research_review_bundles"):
        from ..research.reviews import get_bundle
        bundle = get_bundle(conn, target)
        if bundle:
            return {"kind": "review_bundle", "item": bundle}
    from ..experiments.service import ExperimentService
    from .experiment_actions import stored_fact
    experiment = stored_fact(ExperimentService(conn), target)
    if experiment:
        return {"kind": "experiment_fact", "item": experiment}
    return {"kind": "unknown", "item": None}


def _annotate_current_feedback(view):
    """Label facts on a newly built snapshot, never on saved-request replay."""
    for execution in view.get("runtime", {}).get("executions", []):
        if execution.get("result") is not None:
            execution["result_scope"] = ("previous_boundary" if execution.get("status") in
                                         {"running", "queued", "draining"} else "current_boundary")
    for step in view.get("recent_steps", []):
        step["status_scope"] = "step_record"
        result = step.get("result_json")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                continue
        if isinstance(result, dict):
            step["action_outcome"] = {key: result[key] for key in ("status", "code", "error") if key in result}
            if result.get("status") == "not_executed":
                step["action_outcome"]["executed"] = False
    view["search_availability"].update(
        available_scope="attempt_eligibility", current_health="not_probed",
        historical_error_scope="original_query_only",
        interpretation="Available sources may be attempted under recorded controls; this does not confirm service health. "
                       "Historical query errors describe those queries, not a permanent source ban or the health of every source.")
    return view


@scoped_read
def snapshot(conn, *, recent_steps=None, budget_microusd=0, spent_microusd=None,
             protocol="research/offers-v2", search_limits=None, search_sources=None,
             execution_id=None, include_action_menu=True, include_search_audit=True,
             research_scope=None, offline_policy_unconfigured: bool = False):
    from .science import PolicyScienceService
    owns = not conn.in_transaction
    if owns:
        conn.execute("BEGIN")
    try:
        conn.row_factory = sqlite3.Row
        from .research_scope import for_policy
        from .search_obligations import current_policy
        research_scope = for_policy(research_scope, current_policy(conn))
        research = ResearchService(conn).snapshot()
        science = PolicyScienceService(conn).observation()
        from ..experiments.service import ExperimentService
        experiments = ExperimentService(conn).snapshot()
        from .materials import staged_documents
        uploads = [{key: value for key, value in document.items() if key != "path"}
                   for document in staged_documents(conn)]
        if research_rounds.active_id(conn) is not None and research_rounds.scope_id(conn) is not None:
            documents = (research_rounds.original_inputs(conn) if research_rounds.processing_scope(conn)
                         else research_rounds.carried_materials(conn)['documents'])
            carried = {x["document_sha256"] for x in documents}
            uploads = [x for x in uploads if x["document_sha256"] in carried]
        active_candidates = set(science.get("active_candidate_artifact_ids", []))
        contract = research.get("topic_contract")
        artifacts = research["artifacts"]
        problems = list(science.get("problems", []))
        blockers = []
        for artifact in artifacts:
            qualification = artifact["eligibility"]
            for issue in qualification["blocking_reasons"]:
                issue = issue if isinstance(issue, dict) else {"code": "criterion_not_met", "criterion": str(issue)}
                family = next((f["family_id"] for f in science.get("families", []) if artifact["version_id"] in f["version_ids"]), artifact["lineage_id"])
                identity = "problem-" + digest([family, issue.get("criterion", issue.get("code")),
                                                 issue.get("requirement_id")])[:24]
                blockers.append({"problem_id": identity, "version_id": artifact["version_id"], **issue})
            # Keep all open requirements, including future requirements separately.
        history = _rows(conn, "policy_steps", "SELECT step_id,policy_run_id,action,role,status,decision_json,"
                        "audit_json,result_json,error FROM policy_steps ORDER BY rowid DESC LIMIT 20")
        from ..scout.admission import source_pending
        history = [x for x in history if research_rounds.scoped_step(conn, x)]
        from .revision_context import build as revision_context
        revisions = revision_context(conn, artifacts, problems)
        pending_sources = [x for x in source_pending(conn) if research_rounds.scoped_job(conn, x.get("job_id"))]
        from .topic_core import approved_set
        frozen_core = approved_set(conn)
        core_members = [item for item in (frozen_core or {}).get('result', {}).get('items', []) if item['role']=='core']
        material_views, pagination = _material_views(conn, protected=(
            artifacts, [problem for problem in problems if problem.get("status") != "resolved"], pending_sources, core_members),
            compact=protocol == "research/offers-v2")
        hits, evidence = material_views["literature_hits"], material_views["evidence"]
        for item in uploads:
            item["recovery_pending"] = [p for p in pending_sources if p.get("document_sha256") == item["document_sha256"]]
        for item in hits:
            item["recovery_pending"] = [p for p in pending_sources if p.get("source_ref") == item["hit_id"]]
        for item in material_views["sources"]:
            item["recovery_pending"] = [p for p in pending_sources if p.get("paper_id") == item["paper_id"]]
        total_hits, evidence_total = pagination["literature_hits"]["total"], pagination["evidence"]["total"]
        evidence_bindings = {}
        if has_table(conn, "evidence"):
            for record in conn.execute("SELECT evidence_id FROM evidence WHERE status='admitted' ORDER BY evidence_id"):
                try:
                    evidence_bindings[record["evidence_id"]] = ResearchService(conn)._evidence(record["evidence_id"])["content_hash"]
                except Exception as error:
                    from ..domain.contracts import FrameworkError
                    if not isinstance(error, FrameworkError):
                        raise
                    evidence_bindings[record["evidence_id"]] = "unavailable:" + error.code
        assessment = []
        service = ResearchService(conn)
        for job in _rows(conn, "jobs", "SELECT job_id,result FROM jobs WHERE kind='policy_assess_evidence' AND phase='policy_actions' AND status='done' AND result IS NOT NULL ORDER BY rowid DESC"):
            if not research_rounds.scoped_job(conn, job["job_id"]):
                continue
            result = json.loads(job["result"])
            binding = result.get("binding", {})
            valid = binding.get("contract_version") == (contract or {}).get("version_id")
            for identity, fingerprint in binding.get("evidence", {}).items():
                try:
                    valid = valid and digest(service._evidence(identity)) == fingerprint
                except Exception as error:
                    from ..domain.contracts import FrameworkError
                    if not isinstance(error, FrameworkError):
                        raise
                    valid = False
            assessment.append({"job_id": job["job_id"], "binding": binding,
                               "applicable": valid, "assessments": result.get("assessments", [])})
        rq_evidence = []
        for question in ((contract or {}).get("payload") or {}).get("questions", []):
            relevant = {p["problem_id"] for p in problems if p.get("criterion") == "rq:" + question["rq_id"]}
            relations = [{"job_id": a["job_id"], **item} for a in assessment if a["applicable"]
                         for item in a["assessments"] if item["problem_id"] in relevant]
            rq_evidence.append({"rq_id": question["rq_id"], "relations": relations,
                                "status": "assessed" if relations else "unknown"})
        coverage_rows = _rows(conn, "coverage_assessments", "SELECT assessment_id,content_json FROM coverage_assessments ORDER BY rowid DESC")
        if research_rounds.active_id(conn) is not None:
            coverage_rows = []  # Historical metadata coverage is not a new round assessment.
        coverage = None
        coverage_unavailable = False
        for index, item in enumerate(coverage_rows):
            value = json.loads(item["content_json"])
            if "unavailable" in value.get("reason", "").lower():
                coverage_unavailable |= index == 0
                continue
            coverage = {**value, "assessment_id": item["assessment_id"], "input_level": "search_metadata"}
            break
        runtime = RuntimeService(conn).snapshot()
        from ..execution.output import pending_outputs
        output_pending = pending_outputs(conn)
        from ..research.policy import active_policy, is_light
        if is_light(active_policy(conn)):
            output_pending = [{**item, "status": "stale", "stale_reasons": [*item.get("stale_reasons", []), "review_policy_changed"]}
                if item.get("decision", {}).get("action") == "conclude" and item["decision"].get("review_policy_version") != active_policy(conn)
                else item for item in output_pending]
        technical_pending = []
        confirmed = {r["commitment_id"] for r in experiments.get("results", [])
                     if r.get("execution_status") in {"succeeded", "failed", "cancelled"}}
        for result in experiments.get("results", []):
            if result.get("execution_status") == "unknown" and result.get("commitment_id") not in confirmed:
                technical_pending.append({"version_id": result["plan_version_id"], "result_id": result["id"],
                    "status": "unknown", "required_action": "recover_original_experiment_operation"})
        if has_table(conn, "research_review_bundles"):
            from ..research.reviews import get_bundle, evaluate_bundle
            qualifications = {a['version_id']: a['eligibility'] for a in artifacts}
            where, parameters = '', ()
            if research_rounds.active_id(conn) is not None:
                where = " WHERE json_extract(binding_json,'$.round_id') IS ?"
                parameters = (research_rounds.scope_id(conn),)
            for bundle_row in conn.execute("SELECT bundle_id,json_extract(binding_json,'$.version_id') AS version_id "
                                           "FROM research_review_bundles" + where, parameters):
                effective = qualifications.get(bundle_row['version_id'])
                if effective and effective.get('review_completed'):
                    continue
                bundle = get_bundle(conn, bundle_row["bundle_id"])
                assessed = evaluate_bundle(conn, bundle["bundle_id"])
                unfinished = [attempt for attempt in bundle['attempts'] if attempt['status'] != 'complete']
                # A settled positive or negative scientific opinion has no
                # technical task to recover. Do not rebuild its old packet and
                # eligibility just to derive the same empty pending list.
                if assessed['status'] not in {'pending', 'unavailable'} and not unfinished:
                    continue
                if effective is None:
                    effective = service.eligibility(bundle["binding"]["version_id"])
                if effective.get("review_completed"):
                    continue
                if assessed["status"] in {"pending", "unavailable"}:
                    technical_pending.append({"version_id": bundle["binding"]["version_id"],
                        "bundle_id": bundle["bundle_id"], "attempt_id": None, "status": assessed["status"],
                        "required_action": "recover_original_review_operation"})
                for attempt in unfinished:
                    technical_pending.append({"version_id": bundle["binding"]["version_id"],
                        "bundle_id": bundle["bundle_id"], "attempt_id": attempt["attempt_id"],
                        "status": attempt["status"], "error_code": attempt["error_code"],
                        "required_action": "recover_original_review_operation"})
        budget = runtime["budget"] if "budget" in runtime else RuntimeService(conn).budget()
        remaining = budget.get("available_microusd")
        if remaining is None:
            remaining = max(0, budget_microusd - (spent_microusd or 0))
        legal = [{"action": "inspect", "reason": "Read exact version, review, source or evidence detail"}]
        if contract and science.get("mandate"):
            legal += [{"action": name} for name in ACTIONS
                      if name != "inspect"
                      and (name != "review_portfolio" or science.get("idea_portfolio"))]
            mandate = science["mandate"]
            legal = [item for item in legal if item["action"] in mandate["allowed_actions"]]
            if not mandate.get("active", False):
                legal = [item for item in legal if item["action"] == "inspect"]
            for item in legal:
                if item["action"] == "author_artifact":
                    selected = research["current_selection"]
                    item["preconditions"] = {"idea": "A scoped problem and actual permitted materials; candidate capacity or a current revision target",
                        "active_candidate_artifact_ids": sorted(active_candidates),
                        "new_candidate_slots": max(0, mandate["candidate_max"] - len(active_candidates)),
                        "method_parent_versions": [a["version_id"] for a in artifacts if a["kind"] == "idea" and
                            a["eligibility"]["qualification"] == "eligible" and selected and selected["version_id"] == a["version_id"]],
                        "proposal_parent_versions": [a["version_id"] for a in artifacts if a["kind"] == "method" and a["eligibility"]["qualification"] == "eligible"]}
                    item["allowed_artifact_kinds"] = mandate["allowed_artifact_kinds"]
                    for kind, parent_kind in (("experiment_plan", "proposal"), ("result_assessment", "experiment_plan"),
                                              ("study_synthesis", "result_assessment")):
                        if kind in mandate["allowed_artifact_kinds"]:
                            item["preconditions"][kind + "_parent_versions"] = [a["version_id"] for a in artifacts
                                if a["kind"] == parent_kind and a["eligibility"]["qualification"] == "eligible"]
                if item["action"] == "select_candidate":
                    item["eligible_version_ids"] = [a["version_id"] for a in research["candidates"] if a["eligibility"]["qualification"] == "eligible"]
                    item["withdrawal"] = {"available": research["current_selection"] is not None,
                        "operation": "withdraw", "requires": "Independent action audit and a verified R2 maintenance boundary"}
                if item["action"] == "review_version":
                    item["preconditions"] = "Exact current version and frozen review suite; reuse completed results or recover original slots"
                if item["action"] in EXPERIMENT_ACTIONS:
                    item["preconditions"] = "Explicit R5 mandate; exact Plan, resources and implementation bindings; one delegated action"
                    item["eligible_plan_versions"] = [a["version_id"] for a in artifacts if a["kind"] == "experiment_plan"
                                                       and a["eligibility"]["qualification"] == "eligible"]
        else:
            legal.append({"action": "request_user_input", "reason": "A frozen research contract is required"})
        # Exclude budget, transport and log churn from the scientific CAS token.
        # Admissions, window counters and progress projections are checked by
        # their own service. An action's own bookkeeping cannot stale its raw replay.
        binding = {"research": research["snapshot_token"], "mandate": science.get("mandate"),
                   "focus": science.get("focus"), "evidence_bindings": evidence_bindings,
                   "uploads": [{key: value for key, value in item.items() if key in {"source", "document_sha256", "title", "exists"}} for item in uploads],
                   "active_candidate_artifact_ids": sorted(active_candidates),
                    "assessments": assessment}
        if science.get("idea_portfolio"):
            binding["idea_portfolio"] = science["idea_portfolio"]
        # Runtime attempts and partial collection do not stale the original
        # action's recovery. Exact experimental inputs remain bound by R5/R2.
        binding["experimental_inputs"] = experiments.get("scientific_snapshot", {})
        from ..research.policy import active_policy, is_light
        if is_light(active_policy(conn)):
            binding["review_policy_version"] = active_policy(conn)
        core_signature = None
        round_id = research_rounds.scope_id(conn)
        if round_id and has_table(conn, 'policy_topic_core_records'):
            core_records = [dict(r) for r in conn.execute('SELECT rowid,record_id,kind,target_id,packet_sha256,status FROM policy_topic_core_records WHERE round_id=? ORDER BY rowid', (round_id,))]
            if core_records:
                core_signature = {'round_id':round_id,'last_rowid':core_records[-1]['rowid'],'records_sha256':digest(core_records)}
                binding['topic_core_material_signature'] = core_signature
        from .action_contract import TASK_CONSTRAINT_PROTOCOL
        binding['task_constraint_protocol'] = TASK_CONSTRAINT_PROTOCOL
        from .search_obligations import current_policy, CANDIDATE_PROTOCOL, SOURCE_RECOVERY
        if current_policy(conn) == CANDIDATE_PROTOCOL:
            binding['search_recovery_protocol'] = SOURCE_RECOVERY
            from .reopening import RESEARCH_PROTOCOL
            binding['qualified_reopen_protocol'] = RESEARCH_PROTOCOL
        token = digest(binding)
        search_queries, search_directions = [], []
        if has_table(conn, "topic_briefs"):
            brief = conn.execute("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1").fetchone()
            if brief:
                value = json.loads(brief["content_json"])
                for direction in value.get("query_directions", []):
                    search_directions.append(direction)
                    search_queries.extend(direction.get("queries", []))
        search_queries = list(dict.fromkeys(search_queries))
        view = {"schema_version": "policy-research/v1", "task_constraint_protocol": TASK_CONSTRAINT_PROTOCOL,
                **{key: binding[key] for key in ('search_recovery_protocol', 'qualified_reopen_protocol') if key in binding},
                "offer_protocol": protocol, "observation_id": "obs-" + token[:24],
                "material_window_version": "material-window/v1",
                "search_queries": search_queries, "search_directions": search_directions,
                "search_history": material_views["search_history"], "source_states": material_views["sources"], "pagination": pagination,
                **({"section_directory": material_views["sections"]} if "sections" in material_views else {}),
                "source_pending": pending_sources,
                "scientific_snapshot_token": token, "observation_sha256": token,
                "research": research, **science, "experiments": experiments,
                "candidates": [{**candidate, "active": candidate["artifact_id"] in active_candidates} for candidate in research["candidates"]],
                "literature_hits": hits, "evidence": evidence, "evidence_assessments": assessment,
                "evidence_bindings": evidence_bindings, "staged_documents": uploads,
                "rq_evidence": rq_evidence,
                "coverage": coverage, "coverage_unavailable": coverage_unavailable,
                "coverage_scope": "Search metadata only; content relationships require assess_evidence and stage Review",
                "research_blockers": blockers, "problems": problems, "allowed": legal, "legal_actions": legal,
                "runtime": runtime, "technical_pending": technical_pending, "output_pending": output_pending,
                "budget": {**budget, "remaining_microusd": remaining},
                "recent_steps": recent_steps if recent_steps is not None else history,
                "revision_context": revisions,
                "state": {"research_blockers": blockers},
                "omitted": {"literature_hits": max(0, total_hits - len(hits)),
                            "admitted_evidence": max(0, evidence_total - len(evidence)),
                            "history": "latest 20 steps; decision and family detail endpoints retain full history",
                            "active_candidates": 0, "blocking_reasons": 0},
                "detail_template": "inspect exact stored identity or an advertised collection cursor; registered source sections accept paper_id and section_ids"}
        if core_signature is not None:
            view['topic_core_material_signature'] = core_signature
        if offline_policy_unconfigured:
            view['offline_policy_unconfigured'] = True
        view = research_rounds.project_observation(conn, view)
        from .source_reading import public_source_waits, scope_source_requests
        view['source_access_waits'] = public_source_waits(conn)
        view['requests'] = scope_source_requests(view.get('requests',[]),view['source_access_waits'])
        if protocol == "research/offers-v2":
            from .offers import INPUT_CONTRACT
            view["offer_contract_version"] = INPUT_CONTRACT
        from ..experiments.responsibility import enabled, POLICY, GUIDANCE, design_tasks
        if enabled(conn):
            view['preparation_responsibility'] = POLICY
            view['preparation_guidance'] = GUIDANCE
            view['preparation_design_tasks'] = design_tasks(conn)
            from ..experiments.tasks import PROTOCOL as TASK_PROTOCOL, active_view
            view['preparation_task_runtime']=TASK_PROTOCOL
            view['preparation_tasks']=active_view(conn)
        from .run_requirements import completion
        if include_search_audit:
            view["run_requirements"] = completion(conn, science.get("mandate"))
        # A bounded displayed processing example must have a usable inspect Offer,
        # even when its paper falls outside the default source directory page.
        displayed_sources = {s["paper_id"] for g in view.get("run_requirements", {}).get("query_groups", [])
                             for s in g.get("processed_sources", [])}
        missing_sources = displayed_sources - {s["paper_id"] for s in view["source_states"]}
        if missing_sources:
            from .source_reading import sources
            view["source_states"].extend(s for s in sources(conn) if s["paper_id"] in missing_sources)
        from .search_contract import limits, availability
        from ..scout.runner import search_history
        view["research_scope"] = research_scope
        view["search_limits"] = limits({"search_limits": search_limits or {},
                                        "research_scope": research_scope})
        atom_config = {}
        if execution_id and has_table(conn, 'execution_state'):
            config_row = conn.execute('SELECT config_json FROM execution_state WHERE execution_id=?', (execution_id,)).fetchone()
            atom_config = json.loads(config_row[0]) if config_row else {}
        elif has_table(conn, 'policy_runs'):
            config_row = conn.execute('SELECT config_json FROM policy_runs ORDER BY rowid DESC LIMIT 1').fetchone()
            atom_config = json.loads(config_row[0] or '{}') if config_row else {}
        from ..execution.retained_liabilities import observation as retained_billing_observation
        retained = retained_billing_observation(conn, atom_config)
        if retained is not None:
            view['retained_billing_liabilities'] = retained
        if atom_config.get('literature_preferences'):
            view['literature_preferences'] = atom_config['literature_preferences']
        # Dependency obligations need the actual active path, before building
        # search Offers or compacting the observation.
        from .research_tree import enabled as tree_enabled, in_execution as tree_in_execution, validate_config as tree_configured
        display_tree = tree_enabled(conn) and tree_in_execution(conn)
        if execution_id:
            explicit_execution = RuntimeService(conn).get_execution(execution_id)
            display_tree = display_tree and bool(explicit_execution and tree_configured(explicit_execution['config']))
        if display_tree:
            view['research_tree'] = tree_projection(conn)
            from .reopening import RESEARCH_PROTOCOL, UPSTREAM_PROTOCOL
            if view.get('qualified_reopen_protocol') == RESEARCH_PROTOCOL:
                view['upstream_reopen_protocol'] = UPSTREAM_PROTOCOL
        from .search_obligations import observation_projection as search_obligations
        view['search_obligations'] = search_obligations(conn, view)
        if atom_config.get('atom_evidence_limits'):
            from .atom_evidence import atom_binding, observation as evidence_needs, limits as atom_limits
            view['atom_evidence_limits'] = atom_limits(atom_config['atom_evidence_limits'])
            # Extraction may precede RuleReviewer or fail during linking. Keep
            # those rows in source history, but never project them as usable atoms.
            view['atom_evidence_targets'] = [atom_binding(conn, e['evidence_id']) for e in evidence
                if e['kind'] == 'atom' and e['evidence_id'] in evidence_bindings
                and not evidence_bindings[e['evidence_id']].startswith('unavailable:')]
            # Material pagination cannot remove a frozen core's mandatory
            # search operation when supplementary units enter the first page.
            from ..domain.contracts import FrameworkError
            targets = {t['atom_id']:t for t in view['atom_evidence_targets']}
            for member in (view.get('topic_core') or {}).get('members', []):
                if member['atom_id'] not in targets:
                    try:
                        targets[member['atom_id']] = atom_binding(conn,member['atom_id'])
                    except FrameworkError:
                        pass  # The core projection retains its explicit source blocker.
            from .search_obligations import CANDIDATE_PROTOCOL
            obligations = view['search_obligations']
            if obligations.get('protocol') == CANDIDATE_PROTOCOL:
                for required in obligations['atoms']['targets']:
                    identity = required['atom_id']
                    targets[identity] = atom_binding(conn, identity)
                if obligations['atoms']['required']:
                    required_ids = {t['atom_id'] for t in obligations['atoms']['targets']}
                    targets = {key: value for key, value in targets.items() if key in required_ids}
            core = view.get('topic_core') or {}
            if core.get('protocol') == 'topic-core-first-atom/v2' and core.get('stage') == 'core_exploration':
                # Keep completed stage work in history and inspection, outside
                # the actionable directory until the whole portfolio is ready.
                qualified = {m['atom_id'] for m in core['members'] if m['state'] in {'sufficient', 'gap'}}
                targets = {identity: target for identity, target in targets.items() if identity not in qualified}
            view['atom_evidence_targets'] = list(targets.values())
            view['atom_evidence_needs'] = evidence_needs(conn)
            if research_rounds.active_id(conn) is not None:
                view['atom_evidence_needs'] = [n for n in view['atom_evidence_needs'] if research_rounds.allows_evidence(conn,n['target']['atom_id'],round_id=research_rounds.scope_id(conn))]
            if research_scope is not None:
                from . import research_scope as scope_module
                atoms = [item["atom_id"] for item in view["atom_evidence_targets"]]
                view["core_evidence_budget"] = {
                    "topic_queries": scope_module.topic_query_usage(conn, research_rounds.scope_id(conn)),
                    "usage": {atom: scope_module.core_usage(conn, atom) for atom in atoms},
                    "stage": scope_module.stage_usage(conn),
                    "search_allowed": {atom: scope_module.search_allowed(conn, atom) for atom in atoms},
                    "evaluation_allowed": {atom: scope_module.evaluation_allowed(conn, atom) for atom in atoms},
                }
        if search_sources is None and has_table(conn, "policy_runs"):
            latest = conn.execute("SELECT config_json FROM policy_runs ORDER BY rowid DESC LIMIT 1").fetchone()
            search_sources = json.loads(latest[0] or "{}").get("supplement_source") if latest else None
        view["search_availability"] = availability(search_history(conn), sources=search_sources)
        from ..research.policy import active_policy, is_light
        if is_light(active_policy(conn)):
            view["review_policy_version"] = active_policy(conn)
            view["completion_target"] = "preparation_ready" if (science.get("mandate") or {}).get("preparation_plan_version_id") else "plan_reviewed" if (science.get("mandate") or {}).get("plan_proposal_version_id") else "proposal_reviewed"
            from .light import rejected_conclusions
            if include_search_audit:
                view["rejected_conclusions"] = rejected_conclusions(conn, view)
        from .author_review import active as direct_review_active, pending as pending_author_reviews, ROUTING
        if direct_review_active(conn):
            view["author_review_routing"] = ROUTING
            view['plan_revision_routing'] = 'review-designer/v1'
            view["pending_author_reviews"] = pending_author_reviews(conn, ResearchService(conn))
        from .current_state import enrich
        view = enrich(conn, view, execution_id=execution_id)
        if view.get('qualified_reopen_protocol'):
            from .reopening import candidates, KINDS
            view['plan_reopen_candidates'] = [source for version in view.get('research', {}).get('artifacts', [])
                if version['kind'] in KINDS and version.get('eligibility', {}).get('qualification') == 'eligible'
                for source in candidates(conn, version['version_id'], execution_id=execution_id)]
        if display_tree:
            view['completion_target'] = view['research_tree'].get('completion_target', 'preparation_ready')
        from .failure_recovery import current as current_failures
        view['task_failures'] = current_failures(conn, view)
        from .author_review import author_material_waits
        view['author_material_waits'] = author_material_waits(conn, view)
        view['recovery_guidance'] = (
            'Treat task failures as planning input. Preserve valid paid results, scientific judgments and cumulative budgets. '
            'Use remaining bounded correction or an independent executable alternative. Do not repeat isolated tasks. '
            'Public-paper acquisition failure calls for another source or abandoning that source, never user-supplied papers. '
            'Advance qualified research toward the next authorized stage. Reopening a qualified artifact requires '
            'a newly recorded scientific basis; old limitations already accepted by its Review do not justify repeating it. '
            'When new findings or an authorized scope change conflict with a bound design, trace the dependency path '
            'to the earliest artifact that defines the affected task population, comparison or measurement. '
            'Use the existing verified reopening action for that artifact; changing only a downstream description '
            'does not amend its upstream design. Re-review the revised upstream version, then update and independently '
            'review every affected dependent version before delivery. Preserve unaffected nodes and original opinions. '
            'An authorized CoreSet revision requires a new independent review and disclosure of uncovered questions. '
            'Pause only when no legal path remains, or budget, authorization or uncertain side effects require it.')
        if protocol == "research/offers-v2" and include_action_menu:
            from .offers import legal_action_projection
            view["allowed"] = view["legal_actions"] = legal_action_projection(view)
        elif protocol not in {"research/v1", "research/offers-v2"}:
            from ..domain.contracts import FrameworkError
            raise FrameworkError("policy_protocol_invalid", "Use an explicit supported observation protocol")
        from .observation_projection import compact_observation
        return _annotate_current_feedback(compact_observation(view))
    finally:
        if owns:
            conn.rollback()


def build(workspace, *, readonly_static: bool = False, **kwargs):
    path = Path(workspace) / "research.db"
    conn = open_readonly_sqlite(path, readonly_static=readonly_static)
    try:
        return snapshot(conn, **kwargs)
    finally:
        conn.close()
