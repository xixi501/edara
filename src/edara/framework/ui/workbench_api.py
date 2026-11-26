"""R4 read projections and explicit human commands over the R1/R2/R3 services."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException, Query
from fastapi.responses import Response
from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..execution.read_scope import scoped_read
from ..research.models import ExecutionContext, VersionRequest
from ..research.service import ResearchService, contract_payload
from ..topic.models import CONSTRAINT_POLICY, DESIGN_TARGETS, TopicConstraint
from .execution_api import http_execution_view
from .research_api import _local_command, _read_service, _require_human_command, _write_service, historical_read


class ContractQuestion(Contract):
    rq_id: str = Field(min_length=1)
    question: str = Field(min_length=1)


class ConstraintInput(TopicConstraint):
    # New human commands do not choose their provenance; existing exact records
    # may carry their original source through a preview without reinterpretation.
    source_ref: str | None = None


class TopicContractPayload(Contract):
    topic: str = Field(min_length=1)
    questions: tuple[ContractQuestion, ...] = Field(min_length=1)
    scope_rq_ids: tuple[str, ...] = Field(min_length=1)
    required_rq_ids_by_stage: dict[Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"], tuple[str, ...]]
    user_constraints: tuple[str, ...] = ()
    exclusion: tuple[str, ...] = ()
    constraint_policy_version: Literal["topic-constraints/v2"] | None = None
    constraint_records: tuple[ConstraintInput, ...] | None = None

    @model_validator(mode="after")
    def explicit_scope(self):
        ids = [item.rq_id for item in self.questions]
        scope = set(self.scope_rq_ids)
        if len(ids) != len(set(ids)) or not scope <= set(ids):
            raise ValueError("Questions must have unique IDs and scope must name supplied questions")
        if not {"idea", "method", "proposal"} <= set(self.required_rq_ids_by_stage) or any(
                not values or not set(values) <= scope for values in self.required_rq_ids_by_stage.values()):
            raise ValueError("Each stage needs an explicit nonempty required-RQ subset of scope")
        return self

    def service_input(self):
        value = {"topic": self.topic, "rq_ids": [q.rq_id for q in self.questions],
                "research_questions": [q.question for q in self.questions], "scope_rq_ids": self.scope_rq_ids,
                "required_rq_ids_by_stage": self.required_rq_ids_by_stage,
                "user_constraints": self.user_constraints, "out_of_scope": self.exclusion}
        if self.constraint_records is not None:
            value["constraint_records"] = [item.model_dump(mode="json") for item in self.constraint_records]
        return value


class TopicContractCommand(Contract):
    payload: TopicContractPayload
    expected_version: str | None
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3)
    execution_context: ExecutionContext


class RoundStartCommand(Contract):
    preview: dict
    idempotency_key: str = Field(min_length=1, max_length=200)
    execution_context: ExecutionContext


def _round_summary(record):
    return {key:record[key] for key in ('round_id','previous_round_id','created_at','evidence_search_policy',
        'material_manifest_sha256','science_inheritance','start_execution_id') if key in record}


def _round_inputs(conn):
    from ..policy import research_rounds
    from ..policy.science import PolicyScienceService
    research = ResearchService(conn)
    contract, mandate = research.current_contract(), PolicyScienceService(conn).mandate()
    latest = row(conn, "SELECT s.execution_id,s.control_revision,j.status,"
        "json_extract(s.config_json,'$.retained_billing_liabilities') AS retention "
        "FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' ORDER BY j.rowid DESC LIMIT 1") if has_table(conn, 'execution_state') else None
    return {'expected_round_id':research_rounds.active_id(conn),
        'expected_topic_contract_version':(contract or {}).get('version_id'),
        'expected_mandate_version':(mandate or {}).get('mandate_version'),
        'predecessor_execution_id':(latest or {}).get('execution_id'),
        'expected_control_revision':(latest or {}).get('control_revision'),
        'evidence_search_policy':'idea-first-evidence/v3',
        'retained_billing_liabilities':json.loads(latest['retention']) if latest and latest['retention'] else None,
        'material_carryover':{'paper_ids':[], 'document_sha256s':[]}}


def _action(name, enabled, refs, reason=None):
    return {"action": name, "enabled": bool(enabled), "reason": None if enabled else reason, "refs": refs}


def _version_actions(service, version, research, *, review_configured=False):
    from ..policy import research_rounds
    if historical_read(service.conn) or (research_rounds.active_id(service.conn) is not None
            and research_rounds.version_round(version) != research_rounds.active_id(service.conn)):
        return []
    contract = research["topic_contract"]
    current = service.head(version["artifact_id"])
    is_head = current and current["version_id"] == version["version_id"]
    qualification = service.eligibility(version["version_id"])
    identity = version["version_id"]
    refs = {"artifact_id": version["artifact_id"], "kind": version["kind"], "expected_head": (current or {}).get("version_id"),
            "topic_contract_version": (contract or {}).get("version_id"),
            "dependency_version_ids": [p["version_id"] for p in version["dependencies"]]}
    actions = [_action("edit", is_head and contract, refs, "historical_version_requires_restore")]
    mode_mismatch = any((item.get("code") if isinstance(item, dict) else item) == "mode_mismatch"
                        for item in qualification["blocking_reasons"])
    can_review = (is_head and contract and version["evidence"] and not service._version_issues(version)
                  and qualification["qualification"] != "stale"
                  and (not qualification.get("review_bundle_id") or mode_mismatch))
    from ..research.policy import active_policy, is_light
    policy_version = active_policy(service.conn)
    key = version["kind"] if is_light(policy_version) and version["kind"] in {"idea", "method", "proposal"} else "legacy"
    ready = (review_configured.get(key, False) if isinstance(review_configured, dict) else review_configured) or not service._workspace_live()
    actions.append(_action("review", can_review and ready,
        {"version_id": identity, "expected_head": identity, "expected_topic_contract_version": (contract or {}).get("version_id")},
        "review_configuration_required" if can_review and not ready else "review_existing_binding_or_revise"))
    if version["kind"] == "idea":
        selected = research["current_selection"]
        actions.append(_action("promote", is_head and qualification["qualification"] == "eligible" and
                               (selected or {}).get("version_id") != identity,
            {"candidate_version_id": identity, "expected_candidate_head": identity,
             "expected_topic_contract_version": (contract or {}).get("version_id"),
             "expected_selection_revision": research["selection_revision"],
             "review_bundle_id": qualification.get("review_bundle_id"), "binding_fingerprint": qualification.get("binding_fingerprint")},
            "already_selected" if (selected or {}).get("version_id") == identity else "candidate_ineligible"))
    restore_refs = {"source_version_id": identity, "expected_head": (current or {}).get("version_id"),
                    "topic_contract_version": (contract or {}).get("version_id")}
    allowed, reason = False, "source_is_current"
    if not is_head and current and contract:
        try:
            preview = service.preview_restore({**restore_refs, "reason": "Inspect restoration of this historical version"})
            allowed = preview["applicable"]
            reason = ",".join(str(item) for item in preview["blocking_reasons"]) or None
        except FrameworkError as error:
            reason = error.code
    actions.append(_action("restore", allowed, restore_refs, reason))
    return actions


@scoped_read
def workbench_snapshot(conn, *, review_configured=False):
    from .current import snapshot
    return snapshot(conn, review_configured=review_configured)


@scoped_read
def full_workbench_snapshot(conn, *, review_configured=False):
    """One read transaction; human commands are separate from Policy's action menu."""
    from ..execution.service import RuntimeService
    from ..policy.science import PolicyScienceService
    from .current import snapshot as current_snapshot
    owns = not conn.in_transaction
    if owns:
        conn.execute("BEGIN")
    try:
        current = current_snapshot(conn, review_configured=review_configured)
        service = ResearchService(conn)
        research_full = service.snapshot()
        science_full = PolicyScienceService(conn).observation(include_history=True)
        runtime_service = RuntimeService(conn)
        exec_list = (
            [http_execution_view(conn, item) for item in runtime_service.executions()]
            if has_table(conn, "execution_state")
            else []
        )
        budget = runtime_service.budget()
        runtime = {"schema_version": "execution-state/v1", "executions": exec_list, "budget": budget}
        active_cands = set(science_full.get("active_candidate_artifact_ids", []))
        research = {
            **research_full,
            "candidates": [{**v, "active": v["artifact_id"] in active_cands} for v in research_full["artifacts"] if v["kind"] == "idea"],
        }
        contract = research["topic_contract"]
        actions = [_action("edit_topic_contract", True, {"expected_version": (contract or {}).get("version_id")})]
        for version in research["artifacts"]:
            actions.extend(_version_actions(service, version, research, review_configured=review_configured))
        rollback_refs = {"target_version_id": None, "expected_selection_revision": research["selection_revision"],
                         "expected_topic_contract_version": (contract or {}).get("version_id")}
        preview = service.preview_rollback({**rollback_refs, "reason": "Inspect withdrawal of the current selection"}) if contract and research["current_selection"] else None
        actions.append(_action("rollback", preview and preview["applicable"], rollback_refs,
                               ",".join(str(item) for item in preview["blocking_reasons"]) if preview else "selection_missing"))
        for execution in runtime["executions"]:
            for action in ("pause", "resume", "stop"):
                actions.append(_action(action, action in execution["available_actions"],
                    {"execution_id": execution["execution_id"], "expected_control_revision": execution["control_revision"]},
                    "cli_resume_required" if action == "resume" and not execution["http_resume_supported"] else "control_not_available"))
        current_policy = current.get("policy") or {}
        current_task = current_policy.get("current_task")
        policy_view = {
            "mandate": science_full.get("mandate"),
            "focus": current_policy.get("focus") or science_full.get("focus"),
            "families": science_full.get("families", []),
            "problems": (current_task or {}).get("current_findings", science_full.get("problems", [])),
            "strategy_windows": science_full.get("strategy_windows", []),
            "requests": science_full.get("requests", []),
            "conclusions": science_full.get("conclusions", []),
            "author_review_routing": current_policy.get("author_review_routing"),
            "pending_author_reviews": [],
            "outcomes": science_full.get("outcomes", []),
            "current_task": current_task,
            "historical_context": [],
            "atom_evidence_needs": [],
            "research_tree": current_policy.get("research_tree"),
        }
        if current_task:
            policy_view["research_goals"] = current_task.get("research_goals", [])
        return {
            "schema_version": "workbench/v1",
            "research": research,
            "requires_live_mode": service._workspace_live(),
            "policy": policy_view,
            "runtime": runtime,
            "budget": budget,
            "snapshot_token": current["snapshot_token"],
            "ui_actions": actions,
        }
    finally:
        if owns:
            conn.rollback()


def _review_configured(app):
    if getattr(app.state, "research_review_factory", None):
        return True
    ready = {key: False for key in ("idea", "method", "proposal", "legacy")}
    store = getattr(app.state, "profile_store", None)
    if store:
        entries = store.list_executions()
        entries = entries.get("items", entries.get("profiles", [])) if isinstance(entries, dict) else entries
        for entry in entries:
            payload = entry.get("payload", entry)
            if payload.get("mode") != "live":
                continue
            for key in ready:
                result = store.validate_execution(payload, purpose="review_" + key)
                ready[key] |= bool(result.get("valid") and result.get("ready"))
    config = getattr(app.state, "policy_defaults", {}) or {}
    from ..policy.runtime import load_profile
    from ..research.policy import LIGHT_POLICY, reviewer_count
    from .profiles import validate_model
    try:
        profiles = config.get("review_model_configs", [])
        checks = [validate_model(load_profile(value).model_dump(mode="json"))["ready"] for value in profiles]
        for stage in ("idea", "method", "proposal"):
            count = reviewer_count(stage, LIGHT_POLICY)
            ready[stage] |= len(checks) >= count and all(checks[:count])
        arbiter = config.get("review_arbiter_model_config")
        ready["legacy"] |= bool(len(checks) == 3 and all(checks) and arbiter and
                                validate_model(load_profile(arbiter).model_dump(mode="json"))["ready"])
    except (FrameworkError, OSError, ValueError, TypeError):
        pass
    return ready


def _diff(before, after, path=""):
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        result = []
        for key in sorted(set(before) | set(after)):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before or key not in after:
                result.append({"path": child, "op": "add" if key not in before else "remove", "before": before.get(key), "after": after.get(key)})
            else:
                result.extend(_diff(before[key], after[key], child))
        return result
    return [{"path": path or "/", "op": "replace", "before": before, "after": after}]


def _affected(research, seeds):
    from ..research.rollback import _downstream
    identities = _downstream(research["artifacts"], set(seeds))
    return [{key: item[key] for key in ("version_id", "artifact_id", "kind")} for item in research["artifacts"] if item["version_id"] in identities]


def _contract_preview(service, request):
    current = service.current_contract()
    if (current or {}).get("version_id") != request.expected_version:
        raise FrameworkError("stale_snapshot", "Research contract changed; refresh before editing")
    payload = contract_payload(_contract_input(service, request))
    identity = service.contract_identity(payload)
    changed = identity != (current or {}).get("version_id")
    research = service.snapshot()
    return {"expected_version": request.expected_version, "proposed_version_id": identity, "payload": payload,
            "changed": changed, "diff": _diff((current or {}).get("payload", {}), payload),
            "affected_versions": [{key: a[key] for key in ("version_id", "artifact_id", "kind")} for a in research["artifacts"] if changed],
            "qualification": "not_evaluated", "snapshot_token": research["snapshot_token"]}


def _contract_input(service, request):
    """Bind new edits to their actual human command; preserve exact old sources."""
    value = request.payload.service_input()
    current = service.current_contract()
    old_payload = (current or {}).get("payload") or {}
    previous = old_payload.get("constraint_records", [])
    if current and old_payload.get("constraint_policy_version") != CONSTRAINT_POLICY and not previous:
        # This is a read projection for an explicit edit, not a migration or a
        # claim that the old mixed flat fields were supplied by the human.
        previous = [TopicConstraint(text=text, kind=kind, origin="legacy_unspecified", strength="required",
            applies_to=("legacy_unscoped",), source_ref="contract:" + current["version_id"] + ":" + field).model_dump(mode="json")
            for kind, field in (("requirement", "user_constraints"), ("exclusion", "exclusion"))
            for text in dict.fromkeys(old_payload.get(field, []))]
    if request.payload.constraint_records is None:
        supplied = [item for item in previous if item["origin"] == "planner" or item["strength"] != "required"
                    or item["origin"] != "legacy_unspecified" and not set(item["applies_to"]) & set(DESIGN_TARGETS)
                    or item["text"] in (value["user_constraints"] if item["kind"] == "requirement" else value["out_of_scope"])]
    else:
        supplied = value["constraint_records"]
    records = []
    for index, item in enumerate(supplied):
        if item in previous:
            records.append(item)
            continue
        if item["origin"] != "user":
            raise FrameworkError("constraint_origin_not_authorized", "A human edit cannot invent a planner or review source")
        records.append({**item, "source_ref": "workbench-contract:" + request.idempotency_key + f":constraint_records:{index}"})
    represented = {(item["kind"], item["text"]) for item in records if item["origin"] in {"user", "legacy_unspecified"}}
    for kind, field in (("requirement", "user_constraints"), ("exclusion", "out_of_scope")):
        for text in value[field]:
            if (kind, text) not in represented:
                records.append(TopicConstraint(text=text, kind=kind, origin="user", strength="required", applies_to=DESIGN_TARGETS,
                    source_ref="workbench-contract:" + request.idempotency_key + ":" + field).model_dump(mode="json"))
    return {**value, "constraint_policy_version": CONSTRAINT_POLICY, "constraint_records": records}


def _source(conn, paper_id, prefix):
    paper = row(conn, "SELECT * FROM papers WHERE paper_id=?", (paper_id,)) if has_table(conn, "papers") else None
    if not paper:
        raise HTTPException(404, {"code": "source_missing", "message": "Unknown registered source"})
    return paper, {"paper_id": paper_id, "title": paper["title"], "raw_sha256": paper["raw_sha256"],
                   "content_url": prefix + "/sources/" + quote(paper_id, safe="") + "/content"}


def _section(conn, paper_id, section_id):
    section = row(conn, "SELECT * FROM sections WHERE paper_id=? AND section_id=?", (paper_id, section_id)) if has_table(conn, "sections") else None
    if not section:
        raise HTTPException(404, {"code": "section_missing", "message": "Section does not belong to this source"})
    return section


def evidence_location(evidence, section, *, context_chars=160):
    text, value = section["text"], evidence["quote"]
    failure = {"located": False, "before": "", "quote": value, "after": ""}
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != section["text_sha256"]:
        return {**failure, "reason": "section_hash_mismatch"}
    start, end = evidence.get("quote_start"), evidence.get("quote_end")
    reason = "stored_offsets_verified"
    if start is None and end is None and value and text.count(value) == 1:
        start, end = text.index(value), text.index(value) + len(value)
        reason = "unique_quote_located_without_stored_offsets"
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text) or text[start:end] != value:
        return {**failure, "reason": "quote_offsets_missing_or_mismatched"}
    return {"located": True, "reason": reason, "quote_start": start, "quote_end": end,
            "offset_unit": "unicode_codepoint", "before": text[max(0, start - context_chars):start],
            "quote": text[start:end], "after": text[end:end + context_chars]}


def _version_rqs(service, version, seen=None):
    seen = set() if seen is None else seen
    if version["version_id"] in seen:
        return set()
    seen.add(version["version_id"])
    result = set(version["payload"].get("rq_ids", [])) | set(version["payload"].get("rq_coverage", {}))
    for parent in version["dependencies"]:
        value = service.get_version(parent["version_id"])
        if value:
            result.update(_version_rqs(service, value, seen))
    return result


def _browse_evidence(service, *, rq_id=None, version_id=None, relation=None, status=None, q=None, cursor=None, limit=50):
    conn = service.conn
    filters = {"rq_id": rq_id, "version_id": version_id, "relation": relation, "status": status, "q": q}
    after = None
    if cursor:
        try:
            token = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            if token["filters"] != digest(filters) or not isinstance(token["after"], str):
                raise ValueError("Cursor filter mismatch")
            after = token["after"]
        except (ValueError, TypeError, KeyError, UnicodeError) as error:
            raise FrameworkError("invalid_cursor", "Evidence cursor does not match these filters") from error
    if not has_table(conn, "evidence"):
        return {"items": [], "next_cursor": None, "total": 0, "filters": filters}
    clauses, values = [], []
    constrained = None
    if version_id:
        version = service.get_version(version_id)
        if not version:
            raise HTTPException(404, {"code": "version_missing", "message": "Unknown scientific version"})
        constrained = {item["evidence_id"] for item in version["evidence"]}
    related = set()
    if rq_id or relation:
        research_snap = service.snapshot()
        if rq_id:
            topic = (research_snap["topic_contract"] or {}).get("payload", {})
            if rq_id not in topic.get("scope_rq_ids", []):
                raise FrameworkError("invalid_scope", "Evidence question filter must be in the current contract scope")
            linked = set()
            for artifact in research_snap["artifacts"]:
                if rq_id in _version_rqs(service, artifact):
                    linked.update(e["evidence_id"] for e in artifact["evidence"])
            constrained = linked if constrained is None else constrained & linked
    if constrained is not None:
        clauses.append("e.evidence_id IN (" + ",".join("?" for _ in constrained) + ")" if constrained else "0")
        values.extend(sorted(constrained))
    if relation:
        parts = []
        for table, left, right in (("relations", "atom_id", "statement_id"), ("p2_cross_edges", "src_evidence", "dst_evidence")):
            if has_table(conn, table):
                parts.append(f"EXISTS(SELECT 1 FROM {table} r WHERE r.relation=? AND r.status='admitted' AND (r.{left}=e.evidence_id OR r.{right}=e.evidence_id))")
                values.append(relation)
        if related:
            parts.append("e.evidence_id IN (" + ",".join("?" for _ in related) + ")")
            values.extend(sorted(related))
        clauses.append("(" + " OR ".join(parts) + ")" if parts else "0")
    if status:
        clauses.append("e.status=?")
        values.append(status)
    if q:
        clauses.append("(instr(lower(e.claim),lower(?))>0 OR instr(lower(e.quote),lower(?))>0 OR instr(lower(p.title),lower(?))>0)")
        values.extend([q, q, q])
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    base = " FROM evidence e JOIN papers p ON p.paper_id=e.paper_id"
    total = conn.execute("SELECT COUNT(*)" + base + where, values).fetchone()[0]
    if after:
        where += (" AND " if where else " WHERE ") + "e.evidence_id>?"
        values.append(after)
    records = rows(conn, "SELECT e.*,p.title AS paper_title" + base + where + " ORDER BY e.evidence_id LIMIT ?", (*values, limit + 1))
    items = records[:limit]
    for item in items:
        item["payload"] = json.loads(item["payload"])
    next_cursor = base64.urlsafe_b64encode(canonical({"after": items[-1]["evidence_id"], "filters": digest(filters)}).encode()).decode() if len(records) > limit else None
    return {"items": items, "next_cursor": next_cursor, "total": total, "filters": filters,
            "rq_link_semantics": "Explicit artifact/assessment links; not proof of scientific support"}


def get_cached_workbench_snapshot(
    workspace,
    *,
    view: Literal["current", "full"] = "current",
    review_configured=False,
    selected_round: str | None = None,
) -> dict:
    """Thread-safe shared snapshot cache reused by /workbench-state, /reader-bundle, and /human-dossier."""
    lock = getattr(workspace, "_cache_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        fp = workspace.db_fingerprint()
        ttl_bucket = int(time.monotonic() / 0.8) if workspace._cached_active_running() else 0
        cache_key = (view, selected_round, repr(review_configured), ttl_bucket)
        cached_map = getattr(workspace, "_state_cache", None)
        if fp[1] > 0 and cached_map is not None and cache_key in cached_map and cached_map[cache_key][0] == fp:
            return copy.deepcopy(cached_map[cache_key][1])
        with _read_service(workspace) as service:
            fp = workspace.db_fingerprint(service.conn)
            project = full_workbench_snapshot if view == "full" else workbench_snapshot
            value = project(service.conn, review_configured=review_configured)
            from .current import round_metadata
            value = {**value, **round_metadata(service.conn)}
            if value["historical"]:
                value["ui_actions"] = []
                value["runtime"] = {
                    **value["runtime"],
                    "executions": [
                        {**item, "available_actions": [], "runtime_available_actions": []}
                        for item in value["runtime"]["executions"]
                    ],
                }
            execs = (value.get("runtime") or {}).get("executions") or []
            workspace._last_active_running = any(e.get("status") in ("running", "queued", "draining") for e in execs)
            if cached_map is not None:
                if len(cached_map) > 12:
                    cached_map.clear()
                cached_map[cache_key] = (fp, copy.deepcopy(value))
            return value
    finally:
        if lock is not None:
            lock.release()


def register_workbench_routes(app, get_workspace):
    prefix = "/api/runs/{run_id}"

    @app.get(prefix + "/workbench-state")
    def state(run_id: str, view: Literal['current', 'full'] = 'current'):
        from .research_api import read_round_selector
        workspace = get_workspace(run_id)
        rev_cfg = _review_configured(app) if view == 'full' else False
        selected_round = read_round_selector.get()
        return get_cached_workbench_snapshot(
            workspace,
            view=view,
            review_configured=rev_cfg,
            selected_round=selected_round,
        )

    @app.get(prefix + '/rounds')
    def round_index(run_id: str):
        from ..policy import research_rounds
        with _read_service(get_workspace(run_id)) as service:
            with research_rounds.historical_scope(service.conn, research_rounds.active_id(service.conn)):
                inputs = _round_inputs(service.conn)
            return {'active_round_id':research_rounds.active_id(service.conn),
                'rounds':[_round_summary(value) for value in research_rounds.list_rounds(service.conn)],
                'legacy_available':has_table(service.conn, 'research_versions') and bool(row(service.conn,
                    "SELECT 1 FROM research_versions WHERE json_extract(provenance_json,'$.round_id') IS NULL LIMIT 1")),
                'start_inputs':inputs, 'model_calls_required':0}

    @app.get(prefix + '/rounds/materials')
    def round_materials(run_id: str, cursor: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
        from ..policy.materials import staged_documents
        with _read_service(get_workspace(run_id)) as service:
            conn = service.conn
            total = conn.execute('SELECT COUNT(*) FROM papers').fetchone()[0] if has_table(conn, 'papers') else 0
            papers = rows(conn, 'SELECT paper_id,title,raw_sha256 FROM papers ORDER BY rowid LIMIT ? OFFSET ?', (limit,cursor)) if total else []
            documents = [{key:item[key] for key in ('document_sha256','title','exists') if key in item}
                         for item in staged_documents(conn)]
            return {'papers':papers,'documents':documents,'total':total,'cursor':cursor,
                    'next_cursor':cursor+limit if cursor+limit<total else None}

    @app.get(prefix + '/rounds/{round_id}')
    def round_record(run_id: str, round_id: str):
        from ..policy import research_rounds
        with _read_service(get_workspace(run_id)) as service:
            value = research_rounds.get(service.conn, round_id)
            if value is None:
                raise HTTPException(404, 'unknown research round')
            return value

    @app.post(prefix + '/rounds/preview')
    def round_preview(run_id: str, request: dict):
        from ..policy import research_rounds
        with _read_service(get_workspace(run_id)) as service:
            inputs = _round_inputs(service.conn)
            if not inputs['expected_topic_contract_version'] or not inputs['expected_mandate_version']:
                return {'applicable':False,'blocking_reasons':['bootstrap_required'],
                        'model_calls_required':0,'budget_granted':False,'execution_authorized':False}
            return research_rounds.preview(service.conn, request)

    @app.post(prefix + '/rounds/start')
    def round_start(run_id: str, request: RoundStartCommand):
        from ..policy import research_rounds
        from ..execution.context import current_context
        _require_human_command(request)
        with _write_service(get_workspace(run_id)) as (service, db):
            def perform():
                context = current_context(db.conn) or {}
                return research_rounds.start(db.conn, request.preview, idempotency_key=request.idempotency_key,
                    execution_context={**request.execution_context.model_dump(mode='json'),
                                       'execution_id':context.get('execution_id')})
            return _local_command(service, db, request, 'research_round_start', perform)

    @app.get(prefix + '/topic-core')
    def topic_core_detail(run_id: str):
        from ..policy import research_rounds
        with _read_service(get_workspace(run_id)) as service:
            return {
                'protocol': 'idea-first-evidence/v3',
                'round_id': research_rounds.scope_id(service.conn),
                'core_set_id': None,
                'status': 'retired',
                'stage': 'retired',
                'usable_for_idea': False,
                'members': [],
                'operations': [],
                'blocking_reasons': [],
            }

    @app.get(prefix + '/workbench-history')
    def history(run_id: str, collection: str = 'decisions', cursor: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        from .current import history_page
        with _read_service(get_workspace(run_id)) as service:
            return history_page(service.conn, collection, cursor, limit)

    @app.get(prefix + '/workbench-history/{collection}/{identity}')
    def historical_record(run_id: str, collection: str, identity: str):
        from .current import history_detail
        with _read_service(get_workspace(run_id)) as service:
            return history_detail(service.conn, collection, identity)

    @app.get(prefix + '/atom-evidence')
    def atom_evidence(run_id: str):
        with _read_service(get_workspace(run_id)) as service:
            needs = []
            if has_table(service.conn, 'policy_evidence_needs'):
                from ..policy import research_rounds
                scope = research_rounds.scope_id(service.conn)
                for item in rows(service.conn, 'SELECT need_id, target_json, created_at FROM policy_evidence_needs ORDER BY created_at, need_id'):
                    target = json.loads(item['target_json'])
                    if scope is not None and not research_rounds.allows_evidence(service.conn, target['atom_id'], round_id=scope):
                        continue
                    rounds_rows = (
                        rows(
                            service.conn,
                            'SELECT job_id, ordinal, status, result_json FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal',
                            (target['need_id'],),
                        )
                        if has_table(service.conn, 'policy_evidence_rounds')
                        else []
                    )
                    needs.append({
                        'need_id': target.get('need_id', item['need_id']),
                        'target': target,
                        'rounds': len(rounds_rows),
                        'status': 'retired',
                        'history': [
                            {**{k: v for k, v in r.items() if k != 'result_json'}, 'result': json.loads(r['result_json'] or '{}')}
                            for r in rounds_rows
                        ],
                    })
            return {'needs': needs}

    @app.get(prefix + "/versions/{version_id}")
    def version_detail(run_id: str, version_id: str):
        with _read_service(get_workspace(run_id)) as service:
            version = service.get_version(version_id)
            if not version:
                raise HTTPException(404, "unknown scientific version")
            return {"version": version, "eligibility": service.eligibility(version_id),
                    "ui_actions": _version_actions(service, version, {
                        'topic_contract': service.current_contract(), 'current_selection': service.current_selection(),
                        'selection_revision': service.selection_revision()}, review_configured=_review_configured(app))}

    @app.get(prefix + "/versions/{version_id}/review-packet")
    def review_packet(run_id: str, version_id: str):
        with _read_service(get_workspace(run_id)) as service:
            if not service.get_version(version_id):
                raise HTTPException(404, "unknown scientific version")
            return service.review_packet(version_id)

    @app.get(prefix + "/versions/{version_id}/reviews")
    def version_reviews(run_id: str, version_id: str):
        from ..research.reviews import get_bundle
        with _read_service(get_workspace(run_id)) as service:
            if not service.get_version(version_id):
                raise HTTPException(404, "unknown scientific version")
            bindings = rows(service.conn, "SELECT bundle_id FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=? ORDER BY rowid DESC",
                            (version_id,)) if has_table(service.conn, "research_review_bundles") else []
            bundles = [get_bundle(service.conn, item["bundle_id"]) for item in bindings]
            return {"version_id": version_id, "bundles": bundles,
                    "current_eligibility": service.eligibility(version_id)}

    @app.post(prefix + "/artifacts/{artifact_id}/versions/preview")
    def version_preview(run_id: str, artifact_id: str, request: VersionRequest):
        _require_human_command(request)
        if artifact_id != request.artifact_id:
            raise HTTPException(409, "artifact path and request differ")
        with _read_service(get_workspace(run_id)) as service:
            previous, content = service._prepare_version(request)
            research = service.snapshot()
            changed = digest(content) != (previous or {}).get("content_hash")
            return {"artifact_id": artifact_id, "expected_head": request.expected_head,
                    "topic_contract_version": request.topic_contract_version, "changed": changed,
                    "diff": _diff({key: previous.get(key) for key in content} if previous else {}, content),
                    "affected_versions": _affected(research, [previous["version_id"]]) if previous and changed else [],
                    "expected_refs": {"head": request.expected_head, "contract": request.topic_contract_version,
                                      "parent_versions": list(request.dependency_version_ids), "selection_revision": research["selection_revision"]},
                    "qualification": "not_evaluated", "review_required": changed,
                    "snapshot_token": research["snapshot_token"]}

    @app.get(prefix + "/topic-contract/versions")
    def contract_versions(run_id: str):
        with _read_service(get_workspace(run_id)) as service:
            versions = rows(service.conn, "SELECT * FROM research_contracts ORDER BY rowid DESC") if has_table(service.conn, "research_contracts") else []
            for version in versions:
                version["payload"] = json.loads(version.pop("payload_json"))
            return {"current": service.current_contract(), "versions": versions}

    @app.post(prefix + "/topic-contract/preview")
    def contract_preview(run_id: str, request: TopicContractCommand):
        _require_human_command(request)
        with _read_service(get_workspace(run_id)) as service:
            return _contract_preview(service, request)

    @app.post(prefix + "/topic-contract/versions")
    def save_contract(run_id: str, request: TopicContractCommand):
        from ..execution.context import current_context, require_job
        from ..policy.science import PolicyScienceService
        _require_human_command(request)
        with _write_service(get_workspace(run_id)) as (service, db):
            science = PolicyScienceService(db.conn)
            science.initialize()
            command = request.model_dump(mode="json")
            key = "workbench-contract:" + request.idempotency_key
            def perform():
                with transaction(db.conn):
                    replay = service._replay(key, command)
                    if replay is not None:
                        return replay
                    _contract_preview(service, request)
                    identity = current_context(db.conn)["execution_id"]
                    require_job(db.conn, identity, publish=True)
                    contract = service.register_contract(_contract_input(service, request), expected_version=request.expected_version)
                    mandate = science.ensure_mandate(contract["version_id"])
                    result = {"version": contract, "mandate": mandate, "job_id": identity,
                              "unchanged": contract["version_id"] == request.expected_version}
                    db.conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                        ("workbench", "workbench_contract_saved", contract["version_id"],
                         canonical({"source": "human", "job_id": identity, "previous_version": request.expected_version,
                                    "version_id": contract["version_id"]}), now()))
                    service._receipt(key, command, "research_contract", identity, result)
                    return result
            return _local_command(service, db, request, "research_contract", perform)

    @app.get(prefix + "/evidence-browser")
    def evidence_browser(run_id: str, rq_id: str | None = None, version_id: str | None = None,
                         relation: str | None = None, status: Literal["admitted", "rejected"] | None = None,
                         q: str | None = None, cursor: str | None = None, limit: int = Query(default=50, ge=1, le=200)):
        with _read_service(get_workspace(run_id)) as service:
            return _browse_evidence(service, rq_id=rq_id, version_id=version_id, relation=relation, status=status, q=q, cursor=cursor, limit=limit)

    @app.get(prefix + "/evidence/{evidence_id}")
    def evidence_detail(run_id: str, evidence_id: str):
        with _read_service(get_workspace(run_id)) as service:
            evidence = row(service.conn, "SELECT * FROM evidence WHERE evidence_id=?", (evidence_id,)) if has_table(service.conn, "evidence") else None
            if not evidence:
                raise HTTPException(404, "unknown evidence")
            _, source = _source(service.conn, evidence["paper_id"], "/api/runs/" + quote(run_id, safe=""))
            section = _section(service.conn, evidence["paper_id"], evidence["section_id"])
            location = evidence_location(evidence, section)
            evidence["payload"] = json.loads(evidence["payload"])
            return {"evidence": evidence, "source": source, "section": {key: section[key] for key in ("section_id", "title", "text_sha256")}, "location": location}

    @app.get(prefix + "/sources/{paper_id}/sections/{section_id}")
    def section_detail(run_id: str, paper_id: str, section_id: str):
        with _read_service(get_workspace(run_id)) as service:
            _, source = _source(service.conn, paper_id, "/api/runs/" + quote(run_id, safe=""))
            section = _section(service.conn, paper_id, section_id)
            if hashlib.sha256(section["text"].encode()).hexdigest() != section["text_sha256"]:
                raise FrameworkError("section_hash_mismatch", "Registered section text no longer matches its recorded hash")
            return {"section": section, "source": source}

    @app.get(prefix + "/sources/{paper_id}/content")
    def source_content(run_id: str, paper_id: str):
        workspace = get_workspace(run_id)
        with _read_service(workspace) as service:
            paper, _ = _source(service.conn, paper_id, "/api/runs/" + quote(run_id, safe=""))
            raw_path = Path(paper["raw_path"])
            if not raw_path.is_absolute() and (raw_path.name != str(raw_path) or raw_path.name in {".", ".."}):
                raise FrameworkError("source_path_invalid", "Registered blob identity must be a single file name")
            registered = raw_path if raw_path.is_absolute() else workspace.path / "blobs" / raw_path
            selected = registered if registered.is_file() else Path(paper["source_path"])
            if not selected.is_file():
                raise HTTPException(404, {"code": "source_content_missing", "message": "The registered source bytes are unavailable"})
            raw = selected.read_bytes()
            if hashlib.sha256(raw).hexdigest() != paper["raw_sha256"]:
                raise FrameworkError("source_hash_mismatch", "Source bytes differ from their registered content hash")
            if selected.suffix.lower() == ".pdf" and not raw.startswith(b"%PDF-"):
                raise FrameworkError("source_pdf_invalid", "Registered PDF bytes do not contain a PDF header")
            media_type = "application/pdf" if raw.startswith(b"%PDF-") else (
                "text/plain" if selected.suffix.lower() in {".md", ".markdown", ".txt", ".json", ".csv", ".tex"} else "application/octet-stream")
            return Response(raw, media_type=media_type, headers={"Content-Disposition": "inline; filename*=UTF-8''" + quote(selected.name, safe=""),
                                                               "X-Content-Type-Options": "nosniff"})
