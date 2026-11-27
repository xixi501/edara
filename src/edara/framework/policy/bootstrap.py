"""Idempotent topic startup over R1 contracts and the existing R2 journal.

The archived task/receipt pattern is adapted without another run or fee store:
one frozen root command, two real child jobs, saved calls and one R1 receipt.
Seed files are only staged; startup never manufactures evidence or research.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Literal

from pydantic import Field, model_validator

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import Contract, FrameworkError
from ..execution.context import execution_scope, job_scope, require_job
from ..execution.operations import OperationService
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..experiments import store as exp_store
from ..experiments.resources import ResourceService
from ..p1a.client import LiveModelClient
from ..p1a.db import Database
from ..research.service import ResearchService
from ..scout.db import ensure_schema as ensure_scout
from ..storage.readonly import readonly_connection
from ..topic.models import (CONSTRAINT_POLICY, DESIGN_TARGETS, LEGACY_STARTUP_CONTRACT, STARTUP_CONTRACT, STARTUP_CONTRACTS,
                            STARTUP_STAGES, StartupBriefV2, TopicBrief, TopicConstraint)
from ..topic.planner import TopicPlanner
from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL, PROTOCOLS as SCOPE_AUDIT_PROTOCOLS
from ..topic.service import slug
from . import research_rounds, tree_store
from .entrypoints import finish_job, start_job
from .materials import _publish_snapshot, _snapshot_bytes


_DESIGN_ACTIONS = (
    "organize_evidence", "inspect", "seek_evidence", "admit_evidence", "assess_evidence",
    "author_artifact", "focus_candidate", "review_version", "review_portfolio",
    "select_candidate", "conclude", "request_user_input",
)
_MANDATE_POLICY_FIELDS = (
    "target_stage", "candidate_target", "candidate_max", "stagnation_limit",
    "allowed_actions", "allowed_artifact_kinds", "scientific_caps",
    "require_supplementary_search", "evidence_search_policy", "idea_portfolio",
    "active", "plan_proposal_version_id", "preparation_plan_version_id",
    "authorization_scope", "research_tree",
)


def _design_actions(idea_portfolio=None):
    if hasattr(idea_portfolio, "model_dump"):
        idea_portfolio = idea_portfolio.model_dump(mode="json")
    if (idea_portfolio or {}).get("protocol") == "candidate-comparison/v2":
        return tuple(a for a in _DESIGN_ACTIONS if a != "review_portfolio") + ("compare_candidates",)
    return _DESIGN_ACTIONS


def _read_mandate(conn) -> dict | None:
    if not has_table(conn, "research_commands"):
        return None
    items = []
    for saved in rows(conn, "SELECT result_json, created_at FROM research_commands WHERE kind='research_mandate' ORDER BY rowid"):
        item = json.loads(saved["result_json"])
        mid = item.get("mandate_version") or item.get("version_id")
        if mid:
            items.append({**item, "mandate_version": mid, "version_id": mid, "created_at": item.get("created_at") or saved["created_at"]})
    if research_rounds.active_id(conn) is not None:
        scope = research_rounds.scope_id(conn)
        items = [v for v in items if v.get("round_id") == scope]
    return {**items[-1], "version_id": items[-1]["mandate_version"]} if items else None


def _save_mandate(conn, body: dict, previous: str | None = None, *, job_id: str | None = None) -> dict:
    stamped = research_rounds.stamp(conn, body)
    identity = "mandate-" + digest([previous, stamped])
    stamp = now()
    result = {**stamped, "mandate_version": identity, "version_id": identity, "previous_version": previous, "created_at": stamp}
    if has_table(conn, "research_commands"):
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
            (f"mandate:{identity}", digest(stamped), "research_mandate", str(job_id or "@mandate"), canonical(result), stamp),
        )
    return result


def _ensure_mandate(conn, contract_version: str, *, require_supplementary_search=None, evidence_search_policy=None, idea_portfolio=None, job_id: str | None = None) -> dict:
    if hasattr(idea_portfolio, "model_dump"):
        idea_portfolio = idea_portfolio.model_dump(mode="json")
    with transaction(conn):
        existing = _read_mandate(conn)
        if (ResearchService(conn).current_contract() or {}).get("version_id") != contract_version:
            raise FrameworkError("stale_snapshot", "No current R1 contract matches the mandate")
        if existing:
            if evidence_search_policy is not None and existing.get("evidence_search_policy") != evidence_search_policy:
                raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace the frozen search policy")
            if require_supplementary_search is not None and existing.get("require_supplementary_search", False) != require_supplementary_search:
                raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace an existing run requirement")
            if idea_portfolio is not None and existing.get("idea_portfolio") != idea_portfolio:
                raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace an existing Idea portfolio policy")
            if existing["topic_contract_version"] != contract_version:
                policy = {key: existing[key] for key in _MANDATE_POLICY_FIELDS if key in existing}
                return _save_mandate(conn, {
                    **policy,
                    "topic_contract_version": contract_version,
                    "contract_change": {
                        "previous_contract_version": existing["topic_contract_version"],
                        "authorized_current_contract_version": contract_version,
                    },
                }, existing["mandate_version"], job_id=job_id)
            return existing
        is_comparison = isinstance(idea_portfolio, dict) and idea_portfolio.get("protocol") == "candidate-comparison/v2"
        policy = {
            "target_stage": "proposal",
            "candidate_target": 2 if is_comparison else 3 if idea_portfolio else 2,
            "candidate_max": 3,
            "stagnation_limit": 5,
            "allowed_actions": list(_design_actions(idea_portfolio)),
            "allowed_artifact_kinds": ["idea", "method", "proposal"],
            "scientific_caps": {},
            "require_supplementary_search": bool(require_supplementary_search),
            **({"evidence_search_policy": evidence_search_policy} if evidence_search_policy is not None else {}),
            **({"idea_portfolio": idea_portfolio} if idea_portfolio is not None else {}),
            "active": True,
            "topic_contract_version": contract_version,
        }
        return _save_mandate(conn, policy, None, job_id=job_id)


def _bind_startup_contract(conn, *, round_id, contract_version, execution_id, planner_job_id, audit_job_id):
    from ..research.service import contract_payload
    current = research_rounds.get(conn, round_id)
    if not current or round_id != research_rounds.active_id(conn) or research_rounds.processing_scope(conn) != round_id:
        raise FrameworkError("research_round_inactive", "Only the active fresh round can publish its startup contract")
    owned = require_job(conn, audit_job_id, publish=True)
    execution = RuntimeService(conn).get_execution(execution_id)
    if (owned["execution_id"] != execution_id or execution["command"].get("kind") != "topic_bootstrap"
            or execution["config"].get("round_id") != round_id or execution["command"].get("request", {}).get("round_id") != round_id):
        raise FrameworkError("research_round_startup_invalid", "The contract requires its actual round-owned startup command")
    planned, _ = startup_role_result(conn, execution, planner_job_id, "planner")
    reviewed, audit_request = startup_role_result(conn, execution, audit_job_id, "audit")
    audit = StartupAudit.model_validate(reviewed)
    if audit.verdict != "approve":
        raise FrameworkError("research_round_startup_rejected", "Independent startup approval is required")
    proposed = json.loads(audit_request["user"])
    req = execution["command"]["request"]
    brief = TopicPlanner(None, min_papers=req["min_papers"], max_papers=req["max_papers"]).parse(planned).model_copy(update={"topic": req["topic"]})
    contract = ResearchService(conn)._contract(contract_version)
    if (proposed.get("brief") != brief.model_dump(mode="json")
            or contract_payload(proposed["plan"]) != contract["payload"]
            or proposed.get("user_topic") != req["topic"]):
        raise FrameworkError("research_round_startup_mismatch", "The approved contract must come from the original new planner and audit")
    value = {"round_id": round_id, "contract_version": contract_version, "contract_sha256": contract["content_hash"],
             "execution_id": execution_id, "planner_job_id": planner_job_id, "audit_job_id": audit_job_id,
             "planner_result_sha256": digest(planned), "audit_result_sha256": digest(reviewed), "created_at": now()}
    with transaction(conn):
        previous = research_rounds.contract_binding(conn, round_id)
        if previous:
            if {k: v for k, v in previous.items() if k != "created_at"} != {k: v for k, v in value.items() if k != "created_at"}:
                raise FrameworkError("research_round_startup_conflict", "A round has one exact startup contract binding")
            return previous
        if has_table(conn, "research_commands"):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"round-contract:{round_id}", digest(value), "research_round_contract", audit_job_id, canonical(value), value["created_at"]),
            )
    return value


STARTUP_AUDIT_SYSTEM = """You are an independent startup auditor. Check whether the proposed research contract faithfully
represents the user's topic and constraints, remains neutral about unobserved outcomes, and has a coherent nonempty scope.
Return one JSON object:
{"verdict":"approve|revise|reject","coverage":"...","issues":[{"code":"...","message":"..."}],
 "required_changes":["..."],"reason":"..."}
Assess the meaning of the questions and the proposed required coverage at each stage. One question and zero seed papers
are valid. Do not require all scoped questions at every stage by default. Do not invent evidence or a preferred answer.
Do not produce database identities, replacement mappings, budgets, executable prerequisites or authorization.
Use revise for a correctable semantic mismatch and reject for a substantive departure from the user's intent.
Approval must not include required changes. Your audit does not establish scientific results.
Planner inclusion/exclusion are advisory source-screening suggestions. They are not user research-design constraints.
Check each constraint's declared origin and applicable objects; do not promote a suggestion into user authority.
"""
STARTUP_VALIDATION_AUDIT = """validation_requirements are generic duties (matched comparison, valid measurement, falsification, matched ablation
  for any claimed component), not a preselected dataset, baseline, metric value or implementation."""
STARTUP_VALIDATION_STAGE = '  Validation duties apply at Method/Proposal, not Idea.\n'

STARTUP_AUDIT_SYSTEM_V2 = f"""You are an independent startup auditor for a problem-and-validation contract.
Check whether the proposed contract faithfully represents the user's topic and constraints, remains neutral about
unobserved outcomes, and does not preselect a solution. Return one JSON object:
{{"verdict":"approve|revise|reject","coverage":"...","issues":[{{"code":"...","message":"..."}}],
 "required_changes":["..."],"reason":"..."}}
Check:
- problem_scope states the problem, objects/data, outcome measures, boundaries and explicit non-goals; a scope that
  names a preferred mechanism, candidate component, kernel, architecture or a specific ablation list is a defect.
- Distinguish current execution authorization from future research design. "Do not run an experiment in this round"
  is not a literature-only scope constraint and must not prevent designing a future experiment. Require literature-only
  methods only when the user explicitly imposed that research-method restriction; literature used for grounding does
  not itself imply literature-only research.
- Preserve explicit user constraints on future methods and scope; do not broaden them or silently reinterpret them.
- problem_questions are open, uncertainty-reducing and mechanism-agnostic; "does our proposed X..." or a list of
  candidate components is a defect. The first question is primary.
- {STARTUP_VALIDATION_AUDIT}
- optional_extensions are explicitly non-binding. When explicit stage indices leave a secondary question outside
  plan.scope_rq_ids, the system deterministically copies that non-scoped question into plan.optional_extensions
  as a non-binding extension; that expected normalization is not optional_extension contamination.
- When explicit stage indices are supplied, check every required secondary question's necessity reason against
  the original user request. Backgrounds from multiple tasks do not require studying all those tasks. Preserve
  explicit user multi-objective requirements. Without explicit indices the historical stage mapping applies.
{STARTUP_VALIDATION_STAGE}- Do not invent evidence, a preferred answer, database identities, budgets or authorization.
Use revise for a correctable semantic mismatch and reject for a substantive departure from the user's intent.
Approval must not include required changes. Your audit does not establish scientific results.
"""

PROTOCOL = "research/offers-v2"
_UNSET = object()


class StartupAudit(Contract):
    verdict: Literal["approve", "revise", "reject"]
    coverage: str = ""
    issues: tuple[dict, ...] = ()
    required_changes: tuple[str, ...] = ()
    reason: str = Field(min_length=3)

    @model_validator(mode="after")
    def consistent(self):
        if self.verdict == "approve" and self.required_changes:
            raise ValueError("Startup approval cannot retain required changes")
        return self


from ..topic.scope_audit import ScopeCheck

class StartupScopeAudit(StartupAudit):
    scope_checks: tuple[ScopeCheck, ...] = Field(min_length=1)


def _brief_payload(brief: TopicBrief, user_constraints=(), out_of_scope=(), scope_rq_ids=None, *,
                   legacy_constraints=False, user_source_ref="bootstrap-input", planner_source_ref="topic-planner-output",
                     require_explicit_stage_scope=False) -> dict:
    questions = [q.strip() for q in brief.research_questions]
    if not questions or any(not q for q in questions) or len(set(questions)) != len(questions):
        raise FrameworkError("startup_rq_incomplete", "Planner must propose distinct nonempty research questions")
    if brief.scope_question_indices is None or brief.required_question_indices_by_stage is None:
        raise FrameworkError("startup_stage_requirements_missing", "New startup requires explicit scope and all three stage requirements")
    ids = [f"rq-{index + 1}" for index in range(len(questions))]
    proposed = [ids[index - 1] for index in brief.scope_question_indices]
    scope = list(scope_rq_ids) if scope_rq_ids is not None else proposed
    required = {stage: [ids[index - 1] for index in indices]
                for stage, indices in brief.required_question_indices_by_stage.items()}
    if not scope or len(set(scope)) != len(scope) or not set(scope) <= set(proposed) or any(not set(v) <= set(scope) for v in required.values()):
        raise FrameworkError("invalid_scope", "Explicit scope must preserve proposed stage requirements; revise instead of silently clipping them")
    result = {"topic": brief.topic, "rq_ids": ids, "research_questions": questions,
            "scope_rq_ids": scope, "required_rq_ids_by_stage": required,
            "user_constraints": list(dict.fromkeys(user_constraints)), "out_of_scope": list(dict.fromkeys(out_of_scope))}
    if legacy_constraints:
        result["user_constraints"] = list(dict.fromkeys([*user_constraints, *brief.inclusion]))
        result["out_of_scope"] = list(dict.fromkeys([*out_of_scope, *brief.exclusion]))
        return result
    records = []
    for origin, strength, applies, source, fields in (
            ("user", "required", DESIGN_TARGETS, user_source_ref,
             (("requirement", "user_constraints", user_constraints), ("exclusion", "out_of_scope", out_of_scope))),
            ("planner", "advisory", ("source_selection",), planner_source_ref,
             (("requirement", "inclusion", brief.inclusion), ("exclusion", "exclusion", brief.exclusion)))):
        for kind, field, texts in fields:
            records.extend(TopicConstraint(text=text, kind=kind, origin=origin, strength=strength,
                applies_to=applies, source_ref=source + ":" + field).model_dump(mode="json") for text in dict.fromkeys(texts))
    return {**result, "constraint_policy_version": CONSTRAINT_POLICY, "constraint_records": records}


def _brief_payload_v2(brief: StartupBriefV2, user_constraints=(), out_of_scope=(), *,
                     user_source_ref="bootstrap-input", planner_source_ref="topic-planner-output",
                     require_explicit_stage_scope=False) -> dict:
    """Normalize a v2 problem/validation brief; stage mapping is program-owned."""
    if require_explicit_stage_scope and brief.required_question_indices_by_stage is None:
        raise FrameworkError('startup_rq_incomplete', 'Design oversight needs explicit stage coverage and necessity reasons')
    questions = [q.strip() for q in brief.problem_questions]
    validations = [v.strip() for v in brief.validation_requirements]
    if (not brief.problem_scope.strip() or not questions or any(not q for q in questions)
            or len(set(questions)) != len(questions)
            or not validations or any(not v for v in validations) or len(set(validations)) != len(validations)):
        raise FrameworkError("startup_rq_incomplete", "Planner must propose a problem scope, distinct questions and validation duties")
    ids = [f"rq-{index + 1}" for index in range(len(questions))]
    validation_ids = [f"val-{index + 1}" for index in range(len(validations))]
    required = {stage: list(ids) for stage in STARTUP_STAGES}
    required["idea"] = ids[:1]
    if brief.required_question_indices_by_stage is not None:
        required = {stage: [ids[i - 1] for i in positions]
                    for stage, positions in brief.required_question_indices_by_stage.items()}
    validation_stages = {stage: list(validation_ids) if stage in {"method", "proposal"} else []
                         for stage in STARTUP_STAGES}
    result = {
        "startup_contract_version": STARTUP_CONTRACT,
        "topic": brief.topic,
        "problem_scope": brief.problem_scope.strip(),
        "questions": [{"rq_id": identity, "question": question} for identity, question in zip(ids, questions)],
        "scope_rq_ids": ids,
        "required_rq_ids_by_stage": {stage: sorted(set(values)) for stage, values in required.items()},
        "validation_requirements": [
            {"validation_id": identity, "text": text} for identity, text in zip(validation_ids, validations)],
        "required_validation_ids_by_stage": {stage: values for stage, values in validation_stages.items()},
        "optional_extensions": list(dict.fromkeys(brief.optional_extensions)),
        "user_constraints": list(dict.fromkeys(user_constraints)),
        "out_of_scope": list(dict.fromkeys(out_of_scope)),
    }
    records = []
    for origin, strength, applies, source, fields in (
            ("user", "required", DESIGN_TARGETS, user_source_ref,
             (("requirement", "user_constraints", user_constraints), ("exclusion", "out_of_scope", out_of_scope))),
            ("planner", "advisory", ("source_selection",), planner_source_ref,
             (("requirement", "inclusion", brief.inclusion), ("exclusion", "exclusion", brief.exclusion)))):
        for kind, field, texts in fields:
            records.extend(TopicConstraint(text=text, kind=kind, origin=origin, strength=strength,
                applies_to=applies, source_ref=source + ":" + field).model_dump(mode="json") for text in dict.fromkeys(texts))
    if brief.required_question_indices_by_stage is not None:
        result["question_requirement_reasons"] = dict(brief.question_requirement_reasons)
        result['scope_rq_ids'] = sorted({identity for stage in required.values() for identity in stage})
        result['optional_extensions'] = list(dict.fromkeys([
            *result['optional_extensions'],
            *(q['question'] for q in result['questions'] if q['rq_id'] not in result['scope_rq_ids']),
        ]))
    result["constraint_policy_version"] = CONSTRAINT_POLICY
    result["constraint_records"] = records
    result["user_constraints"] = list(dict.fromkeys(item["text"] for item in records
        if item["origin"] == "user" and item["strength"] == "required" and item["kind"] == "requirement"
        and set(item["applies_to"]) & set(DESIGN_TARGETS)))
    result["exclusion"] = list(dict.fromkeys(item["text"] for item in records
        if item["origin"] == "user" and item["strength"] == "required" and item["kind"] == "exclusion"
        and set(item["applies_to"]) & set(DESIGN_TARGETS)))
    return result


def _publish_request(path, value):
    """Use the archived flushed-inode, no-replace publication rule for intake."""
    raw = canonical(value).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".startup-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    if path.is_symlink() or path.read_bytes() != raw:
        raise FrameworkError("idempotency_conflict", "This workspace's startup inputs cannot be replaced")


def _round_record(workspace, round_id):
    if round_id is None:return None
    from . import research_rounds
    if Path(round_id).name!=round_id or round_id in {'.','..'}:
        raise FrameworkError('research_round_invalid','Use an exact stored round identity')
    database=Path(workspace)/'research.db'
    with readonly_connection(database) as conn:
        record=research_rounds.get(conn,round_id)
        if research_rounds.active_id(conn)!=round_id or not record or record.get('processing_policy')!=research_rounds.FRESH_PROCESSING:
            raise FrameworkError('research_round_inactive','Fresh startup must bind the active raw-input-only round')
        return record


def _publication_root(workspace, round_id):
    return Path(workspace)/'research-rounds'/round_id if round_id else Path(workspace)


def _intake(root, topic, files, request):
    workspace = Path(root).resolve() / slug(topic)
    round_id=request.get('round_id')
    round_record=_round_record(workspace,round_id)
    publication=_publication_root(workspace,round_id)
    marker = publication / "bootstrap-request.json"
    if workspace.is_symlink():
        raise FrameworkError("startup_existing_workspace", "Startup cannot follow a workspace link")
    if not round_id and workspace.exists() and not marker.is_file() and any(workspace.iterdir()):
        raise FrameworkError("startup_existing_workspace", "Startup cannot adopt or resume a historical workspace")
    if round_record and files is None:
        files=[Path(x['path']) for x in round_record['original_inputs']]
    sources = []
    for source in files or []:
        source = Path(source).resolve()
        if not source.is_file() or source.suffix.lower() not in {".pdf", ".md", ".txt", ".html", ".htm"}:
            raise FrameworkError("unsupported_document", str(source))
        raw = source.read_bytes()
        sources.append((source, raw, hashlib.sha256(raw).hexdigest()))
    seed_inputs = [{"source": str(path), "title": request.get("seed_document_titles", {}).get(sha, path.stem), "sha256": sha} for path, _, sha in sources]
    if marker.is_file() and files is None:
        seed_inputs = json.loads(marker.read_text(encoding="utf-8"))["seed_inputs"]
    if round_record and sorted(x['sha256'] for x in seed_inputs)!=round_record['request']['input_document_sha256s']:
        raise FrameworkError('research_round_input_changed','Fresh startup must use exactly the authorized original PDF bytes')
    if not set(request.get('seed_document_titles', {})) <= {item['sha256'] for item in seed_inputs}:
        raise FrameworkError('startup_input_invalid', 'Seed titles must bind exactly staged document hashes')
    frozen = {**request, "seed_inputs": seed_inputs}
    _publish_request(marker, frozen)
    documents = []
    for index, item in enumerate(seed_inputs):
        source = Path(item["source"])
        selected = {"path": str(source), "document_sha256": item["sha256"]}
        snapshot = workspace / "inputs" / "admitted" / (item["sha256"] + source.suffix.lower())
        raw = sources[index][1] if sources else _snapshot_bytes({**selected, "path": str(snapshot if snapshot.exists() else source)})
        target = _publish_snapshot(workspace, selected, raw)
        documents.append({"path": str(target), "title": item["title"], "sha256": item["sha256"]})
    topic_file = publication / "topic.json"
    if not topic_file.exists():
        atomic_write_bytes(topic_file, (canonical({"topic": topic, "mode": "upload" if documents else "scout",
                                                 "documents": documents, "created_at": now()}) + "\n").encode())
    else:
        previous = json.loads(topic_file.read_text(encoding="utf-8"))
        if previous.get("topic") != topic or previous.get("documents") != documents:
            raise FrameworkError("startup_input_changed", "Staged topic manifest differs from frozen startup inputs")
    return workspace, frozen, documents


def _client(db, supplied, factory, profile, mode, budget, role):
    if supplied is not None:
        client = supplied
    elif factory is not None:
        client = factory(db, budget)
    elif profile is not None and mode == "live":
        client = LiveModelClient(db, profile, budget_microusd=budget, phase="startup")
    else:
        raise FrameworkError("startup_model_required", "Startup requires an explicitly configured " + role)
    if getattr(client, "db", None) is not db:
        raise FrameworkError("startup_client_unbound", "Startup clients must use the actual workspace database")
    if mode == "live" and not isinstance(client, LiveModelClient):
        raise FrameworkError("startup_live_client_required", "Live startup requires the R2 journaled model client")
    if mode == "fake" and (isinstance(client, LiveModelClient) or getattr(client, "profile", None) is not None):
        raise FrameworkError("mode_mismatch", "Fixture startup cannot dispatch a live model")
    return client


def _live_role_receipt(conn, operation_id, expected, profile, *, job_id=None):
    """Consume a verified correction while retaining the original role binding."""
    from ..execution.correction import consumed_output_receipt
    original = OperationService(conn).get(operation_id)
    if (not original or original['profile'] != profile
            or any(original['request'].get(k) != v for k, v in expected.items())):
        raise FrameworkError('startup_receipt_mismatch', 'Startup request/profile differs from its frozen role')
    return consumed_output_receipt(conn, operation_id, job_id=job_id)


def _startup_calls(conn, job_id, kind=None):
    found = {}
    order = []

    def _add(item):
        cid = item["call_id"]
        if cid not in found:
            order.append(cid)
        found[cid] = item

    if has_table(conn, "execution_operations"):
        cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
        if "kind" in cols:
            sql = "SELECT operation_id AS call_id, job_id, kind, provider, model, request_json FROM execution_operations WHERE job_id=?" + (" AND kind=?" if kind else "") + " ORDER BY rowid"
            args = (job_id, kind) if kind else (job_id,)
            for item in rows(conn, sql, args):
                if item["call_id"] not in found:
                    raw = row(conn, "SELECT raw_json FROM execution_raw_responses WHERE operation_id=? ORDER BY attempt_number DESC LIMIT 1", (item["call_id"],)) if has_table(conn, "execution_raw_responses") else None
                    _add({**item, "response_json": raw["raw_json"] if raw else None})
    if has_table(conn, "execution_commands"):
        for item in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='fake_call' AND json_extract(result_json,'$.job_id')=? ORDER BY rowid", (job_id,)):
            data = json.loads(item["result_json"])
            if kind and data.get("kind") != kind:
                continue
            req_val = data["request"] if "request" in data else data.get("request_json")
            resp_val = data["response"] if "response" in data else data.get("response_json")
            _add({
                "call_id": data["call_id"],
                "job_id": data["job_id"],
                "kind": data["kind"],
                "provider": data.get("provider", "fake"),
                "model": data.get("model", "startup-fixture"),
                "request_json": req_val if isinstance(req_val, str) else canonical(req_val),
                "response_json": resp_val if isinstance(resp_val, str) else canonical(resp_val),
            })
    return [found[cid] for cid in order]


def _call(db, execution, client, system, user, kind, mode, fault):
    identity = "startup-job-" + digest([execution["execution_id"], kind, system, user])[:32]
    payload = {"protocol": "operation-journal-before-send/v1", "system": system, "user": user}
    with transaction(db.conn):
        existing = row(db.conn, "SELECT * FROM jobs WHERE job_id=?", (identity,))
        if existing and json.loads(existing["payload"]) != payload:
            raise FrameworkError("startup_job_conflict", "Startup child input changed")
        if not existing:
            db.conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,created_at) VALUES(?,?,?,?,?,?,?,?)",
                            (identity, "topic", kind, "startup", "running", canonical(payload), digest(payload), now()))
        RuntimeService(db.conn).bind_job(identity, execution["execution_id"], parent_job_id=execution["execution_id"])
    with job_scope(db, identity):
        fault("after_" + kind + "_job", identity)
        calls = _startup_calls(db.conn, identity, kind)
        if len(calls) > 1:
            raise FrameworkError("startup_call_conflict", "One startup role must retain one logical call")
        operations = OperationService(db.conn)
        if mode == "live" and calls:
            saved = operations.get(calls[0]["call_id"])
            if not saved or saved["profile"] != client.profile.model_dump(mode="json") or saved["request"].get("system") != system or saved["request"].get("user") != user:
                raise FrameworkError("startup_call_conflict", "Saved call lacks this frozen role/profile/input")
            value = client.resume_operation(saved["operation_id"], job_id=identity)
        elif mode == "fake" and calls:
            call = calls[0]
            if call["provider"] != "fake" or json.loads(call["request_json"]) != {"system": system, "user": user}:
                raise FrameworkError("startup_call_conflict", "Fixture call does not prove the frozen startup input")
            value = json.loads(call["response_json"])
        else:
            if existing and existing["result"]:
                raise FrameworkError("startup_receipt_missing", "A job result without its journal cannot authorize another model call")
            value = client.complete_json(system, user, job_id=identity, kind=kind)
            if mode == "fake" and not _startup_calls(db.conn, identity):
                fake_id = "startup-fake-" + digest(identity)[:32]
                fake_req = {"system": system, "user": user}
                stamp = now()
                with transaction(db.conn):
                    fake_rec = {"call_id": fake_id, "job_id": identity, "kind": kind, "provider": "fake",
                                "model": "startup-fixture", "phase": "fake", "attempt": 1,
                                "request": fake_req, "response": value}
                    if has_table(db.conn, "execution_commands"):
                        db.conn.execute(
                            "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                            (f"fake-call:{fake_id}", digest(fake_req), "fake_call", execution["execution_id"], canonical(fake_rec), stamp),
                        )
                    if has_table(db.conn, "events"):
                        db.conn.execute(
                            "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                            ("topic", "model_call_completed", identity, canonical(fake_rec), stamp),
                        )
        calls = _startup_calls(db.conn, identity, kind)
        if len(calls) != 1:
            raise FrameworkError("startup_receipt_missing", "Startup requires one actual role call")
        if mode == "live":
            receipt = _live_role_receipt(db.conn, calls[0]["call_id"],
                {"system": system, "user": user}, client.profile.model_dump(mode="json"), job_id=identity)
            client.last_call_id = calls[0]["call_id"]
            if receipt["result"] != value:
                raise FrameworkError("startup_receipt_mismatch", "Client result differs from saved raw")
        elif (calls[0]["provider"] != "fake" or json.loads(calls[0]["response_json"]) != value
              or json.loads(calls[0]["request_json"]) != {"system": system, "user": user}):
            raise FrameworkError("startup_receipt_mismatch", "Fixture result differs from its journal")
        fault("after_" + kind + "_result", identity)
        if existing and existing["result"] and json.loads(existing["result"]) != value:
            raise FrameworkError("startup_receipt_mismatch", "Saved job result differs from original response")
        if not existing or existing["result"] is None:
            finish_job(db, identity, result=value)
        return value, identity


def startup_role_result(conn, execution, job_id, role):
    child=row(conn,'SELECT * FROM jobs WHERE job_id=?',(job_id,))
    calls=_startup_calls(conn, job_id)
    planner_kind = 'topic_plan_v2' if execution['config'].get('startup_contract_version') == STARTUP_CONTRACT else 'topic_plan'
    expected_kind={'planner':planner_kind,'audit':'startup_audit'}[role]
    if (not child or len(calls)!=1 or child['execution_id']!=execution['execution_id']
            or child['result'] is None or child['kind']!=expected_kind or calls[0]['kind']!=expected_kind):
        raise FrameworkError('startup_receipt_missing','Startup role lost its actual round-owned job and call')
    material=json.loads(child['payload']);expected={k:material[k] for k in ('system','user')}
    if execution['config']['mode']=='live':
        proof=_live_role_receipt(conn,calls[0]['call_id'],expected,execution['config']['profiles'][role],job_id=job_id)
        value=proof['result']
    else:
        if calls[0]['provider']!='fake' or json.loads(calls[0]['request_json'])!=expected:
            raise FrameworkError('startup_receipt_mismatch','Fixture role lost its frozen request')
        value=json.loads(calls[0]['response_json'])
    if value!=json.loads(child['result']):
        raise FrameworkError('startup_receipt_mismatch','Startup role result differs from its original call')
    return value,expected


def _saved_manifest(db, research, key, request, execution):
    manifest = research._replay("bootstrap:" + key, request)
    if manifest is None:
        raise FrameworkError("startup_receipt_missing", "Completed startup has no immutable publication receipt")
    if execution["result"] is not None and execution["result"] != manifest:
        raise FrameworkError("startup_receipt_mismatch", "Root result differs from its immutable receipt")
    for field, role in (("planner_job_id", "planner"), ("audit_job_id", "audit")):
        child = row(db.conn, "SELECT * FROM jobs WHERE job_id=?", (manifest[field],))
        calls = _startup_calls(db.conn, manifest[field])
        if not child or len(calls) != 1 or child["execution_id"] != execution["execution_id"] or child["result"] is None:
            raise FrameworkError("startup_receipt_missing", "Startup role lost its actual job/call")
        material = json.loads(child["payload"])
        expected = {"system": material["system"], "user": material["user"]}
        if request["mode"] == "live":
            proof = _live_role_receipt(db.conn, calls[0]["call_id"], expected,
                execution["config"]["profiles"][role], job_id=manifest[field])
            value = proof["result"]
        else:
            if calls[0]["provider"] != "fake" or json.loads(calls[0]["request_json"]) != expected:
                raise FrameworkError("startup_receipt_mismatch", "Fixture role lost its frozen request")
            value = json.loads(calls[0]["response_json"])
        if value != json.loads(child["result"]):
            raise FrameworkError("startup_receipt_mismatch", "Startup role result differs from its original call")
    return manifest


def bootstrap(root: str | Path, topic: str, *, files: list[Path] | None = None,
              planner_client=None, audit_client=None, planner_profile=None, audit_profile=None,
              planner_factory=None, audit_factory=None, user_constraints=(), out_of_scope=(),
              scope_rq_ids=None, budget_microusd: int = 0, min_papers: int = 3, max_papers: int = 12,
              mode: Literal["fake", "live"] = "fake", idempotency_key: str | None = None,
              execution_id: str | None = None, resume: bool = False, fault=None,
              require_supplementary_search: bool | None = None,
              evidence_search_policy=_UNSET, literature_preferences=None, round_id=None, planning_context=None,
              scope_guidance_version=None, seed_document_titles=None, idea_portfolio=None,
              startup_contract_version=None, control_cost_policy=None, dispatch_deadline_epoch=None, scope_audit_protocol=None) -> dict:
    """Start/replay one explicit workspace command; never adopt historical runs."""
    from .guidance import SCOPE_VERSIONS, scope_prompt
    if scope_guidance_version not in (None, *SCOPE_VERSIONS):
        raise FrameworkError('startup_input_invalid', 'Unsupported scope guidance')
    topic = " ".join(str(topic).split())
    if len(topic) < 3 or mode not in {"fake", "live"}:
        raise FrameworkError("startup_input_invalid", "An explicit topic and supported mode are required")
    if type(budget_microusd) is not int or budget_microusd < 0 or mode == "live" and budget_microusd == 0:
        raise FrameworkError("startup_budget_required", "Live startup needs an explicit positive integer budget")
    if not 1 <= min_papers <= 50 or not min_papers <= max_papers <= 100:
        raise FrameworkError("startup_input_invalid", "Paper collection bounds are inconsistent")
    intended_workspace=Path(root).resolve()/slug(topic)
    round_record=_round_record(intended_workspace,round_id)
    marker = _publication_root(intended_workspace,round_id) / "bootstrap-request.json"
    SEARCH_POLICY = "idea-first-evidence/v3"
    _SEARCH_POLICIES = {"topic-first-atom/v1", "topic-core-first-atom/v2", SEARCH_POLICY}

    def validate_policy(value):
        if value is not None and value not in _SEARCH_POLICIES:
            raise FrameworkError("evidence_search_policy_invalid", "Unknown frozen evidence search policy")
        return value

    def validate_preferences(value):
        if value is None or value == {}:
            return {}
        from datetime import date
        keys = {"preferred_year_start", "allow_older_foundations", "as_of"}
        if not isinstance(value, dict) or set(value) != keys:
            raise FrameworkError("literature_preferences_invalid", "Use preferred_year_start, allow_older_foundations and as_of")
        year = value["preferred_year_start"]
        try:
            cutoff = date.fromisoformat(value["as_of"])
        except (TypeError, ValueError):
            raise FrameworkError("literature_preferences_invalid", "as_of must be an ISO date")
        if type(year) is not int or not 1 <= year <= cutoff.year or type(value["allow_older_foundations"]) is not bool:
            raise FrameworkError("literature_preferences_invalid", "Literature preferences need a valid year and explicit foundation flag")
        return dict(value)
    previous_request = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
    if scope_audit_protocol is None and previous_request is not None:
        scope_audit_protocol = previous_request.get('scope_audit_protocol')
    if scope_audit_protocol not in (None, *SCOPE_AUDIT_PROTOCOLS):
        raise FrameworkError('execution_config_invalid', 'Unknown scope audit protocol')
    claim_bound = scope_audit_protocol == CLAIM_BOUND_PROTOCOL
    if dispatch_deadline_epoch is None and previous_request is not None:
        dispatch_deadline_epoch = previous_request.get('dispatch_deadline_epoch')
    from ..execution.dispatch_deadline import validate as validate_deadline
    validate_deadline({'dispatch_deadline_epoch': dispatch_deadline_epoch})
    if control_cost_policy is None and previous_request is not None:
        control_cost_policy = previous_request.get('control_cost_policy')
    from ..execution.control_cost import validate as validate_control_cost
    validate_control_cost({'control_cost_policy': control_cost_policy})
    if startup_contract_version is None:
        startup_contract_version = (previous_request.get('startup_contract_version')
                                    if previous_request is not None else None)
    if startup_contract_version is None:
        startup_contract_version = STARTUP_CONTRACT if mode == "live" else LEGACY_STARTUP_CONTRACT
    if startup_contract_version not in STARTUP_CONTRACTS:
        raise FrameworkError('startup_input_invalid', 'Unsupported startup contract')
    if claim_bound and startup_contract_version != STARTUP_CONTRACT:
        raise FrameworkError('startup_input_invalid', 'Claim-bound scope audit requires startup-contract/v2')
    if startup_contract_version == STARTUP_CONTRACT and scope_guidance_version is not None:
        raise FrameworkError('startup_input_invalid', 'startup-contract/v2 owns its scope prompt')
    if seed_document_titles is None and previous_request is not None:
        seed_document_titles = previous_request.get('seed_document_titles')
    if seed_document_titles is not None and (not isinstance(seed_document_titles, dict) or any(
            not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key)
            or not isinstance(title, str) or not title.strip()
            for key, title in seed_document_titles.items())):
        raise FrameworkError('startup_input_invalid', 'Seed titles need sha256 keys and nonempty explicit titles')
    if planning_context is None and previous_request is not None:
        planning_context = previous_request.get('planning_context')
    if planning_context is not None and (not isinstance(planning_context, str) or not planning_context.strip()):
        raise FrameworkError('startup_input_invalid', 'Planning context must be explicit nonempty source text')
    if idea_portfolio is None and previous_request is not None:
        idea_portfolio = previous_request.get("idea_portfolio")
    if idea_portfolio is not None:
        from ..research.idea_portfolio import parse_config

        idea_portfolio = parse_config(idea_portfolio).model_dump(mode="json")
    basis_required = claim_bound or (idea_portfolio or {}).get('supervision_protocol') in {'bounded-design/v1', 'bounded-design/v2'}
    if evidence_search_policy is _UNSET:
        evidence_search_policy = (previous_request.get('evidence_search_policy') if previous_request is not None
                                  else round_record['evidence_search_policy'] if round_record else SEARCH_POLICY)
    validate_policy(evidence_search_policy)
    if literature_preferences is None and previous_request is not None:
        literature_preferences = previous_request.get('literature_preferences')
    literature_preferences = validate_preferences(literature_preferences)
    if require_supplementary_search is None:
        require_supplementary_search = previous_request.get('require_supplementary_search', False) if previous_request is not None else bool(evidence_search_policy)
    if evidence_search_policy and not require_supplementary_search:
        raise FrameworkError('startup_input_invalid', 'Topic-first-atom cannot disable required searching')
    if type(require_supplementary_search) is not bool:
        raise FrameworkError("startup_input_invalid", "The supplementary-search requirement must be explicit boolean")
    request = {"protocol": PROTOCOL, "topic": topic, "mode": mode, "budget_microusd": budget_microusd,
               "min_papers": min_papers, "max_papers": max_papers, "user_constraints": list(user_constraints),
               "out_of_scope": list(out_of_scope), "scope_rq_ids": list(scope_rq_ids) if scope_rq_ids is not None else None,
               "require_supplementary_search": require_supplementary_search}
    if planning_context is not None:
        request['planning_context'] = planning_context
    if scope_audit_protocol is not None:
        request['scope_audit_protocol'] = scope_audit_protocol
    if dispatch_deadline_epoch is not None:
        request['dispatch_deadline_epoch'] = dispatch_deadline_epoch
    if control_cost_policy is not None:
        request['control_cost_policy'] = control_cost_policy
    if idea_portfolio is not None:
        request['idea_portfolio'] = idea_portfolio
    if scope_guidance_version is not None:
        request['scope_guidance_version'] = scope_guidance_version
    if startup_contract_version == STARTUP_CONTRACT:
        request['startup_contract_version'] = STARTUP_CONTRACT
    if seed_document_titles is not None:
        request['seed_document_titles'] = dict(seed_document_titles)
    if evidence_search_policy:
        request['evidence_search_policy'] = evidence_search_policy
    if literature_preferences:
        request['literature_preferences'] = literature_preferences
    if round_record:
        request.update(round_id=round_id,processing_policy=round_record['processing_policy'])
        if evidence_search_policy != round_record['evidence_search_policy']:
            raise FrameworkError('research_round_policy_invalid','Fresh startup retains its frozen research policy')
    key = idempotency_key or "topic-bootstrap:" + digest(topic) + (':round:'+round_id if round_id else '')
    request["idempotency_key"] = key
    workspace, request, documents = _intake(root, topic, files, request)
    publication=_publication_root(workspace,round_id)
    fault = fault or (lambda boundary, identity: None)
    db = Database(workspace / "research.db")
    try:
        research, runtime = ResearchService(db.conn), RuntimeService(db.conn)
        research.initialize(); runtime.initialize(); OperationService(db.conn).initialize()
        ensure_scout(db); tree_store.ensure_tree_schema(db.conn)
        exp_store.initialize(db.conn)
        ResourceService(db.conn, workspace / "experiment-assets").initialize()
        prior_command = row(db.conn, "SELECT execution_id FROM execution_commands WHERE idempotency_key=?", (key,))
        previous = runtime.get_execution(prior_command["execution_id"]) if prior_command else None
        if execution_id and (not previous or previous["execution_id"] != execution_id):
            raise FrameworkError("startup_execution_conflict", "Only this startup command's execution can be resumed")
        if previous and previous["command"] != {"kind": "topic_bootstrap", "request": request}:
            raise FrameworkError("idempotency_conflict", "Startup command inputs differ")
        if previous and previous["status"] == "completed" and previous["result"]:
            for name, profile in (("planner", planner_profile), ("audit", audit_profile)):
                if profile is not None:
                    actual = profile.model_dump(mode="json") if hasattr(profile, "model_dump") else profile
                    if previous["config"]["profiles"].get(name) != actual:
                        raise FrameworkError("idempotency_conflict", "Replay cannot change a frozen startup profile")
            return _saved_manifest(db, research, key, request, previous)
        if previous and mode == "live":
            planner_profile = planner_profile or previous["config"]["profiles"].get("planner")
            audit_profile = audit_profile or previous["config"]["profiles"].get("audit")
        planner = _client(db, planner_client, planner_factory, planner_profile, mode, budget_microusd, "planner")
        auditor = _client(db, audit_client, audit_factory, audit_profile, mode, budget_microusd, "auditor")
        planner_api = TopicPlanner(planner, min_papers=min_papers, max_papers=max_papers,
                                   scope_guidance_version=None if startup_contract_version == STARTUP_CONTRACT else scope_guidance_version,
                                   startup_contract_version=startup_contract_version)
        from ..topic.requirement_basis import input_directory
        planner_system, planner_user = planner_api.request(topic, context={"user_constraints": list(user_constraints), "out_of_scope": list(out_of_scope),
                                                                         **({'requirement_basis_protocol': 'requirement-basis/v1', 'requirement_basis_sources': input_directory(topic, user_constraints, planning_context, out_of_scope)} if basis_required else {}),
                                                                         **({'scope_audit_protocol': scope_audit_protocol} if claim_bound else {}),
                                                                         "requested_scope_rq_ids": list(scope_rq_ids) if scope_rq_ids is not None else None,
                                                                         "seed_documents": [{"title": item["title"], "sha256": item["sha256"]} for item in documents],
                                                                          **({"literature_preferences": literature_preferences} if literature_preferences else {}),
                                                                          **({'source_context': planning_context} if planning_context is not None else {})})
        prompts = ({"planner_system": planner_system, "planner_user": planner_user,
                    "audit_system": (STARTUP_AUDIT_SYSTEM_V2 if startup_contract_version == STARTUP_CONTRACT
                                     else STARTUP_AUDIT_SYSTEM + scope_prompt(scope_guidance_version))}
                   if previous is None else previous["config"]["prompts"])
        if previous is None and basis_required:
            from ..topic.requirement_basis import AUDIT_GUIDANCE
            prompts['audit_system'] += AUDIT_GUIDANCE
        if previous is None and scope_audit_protocol:
            from ..topic.scope_audit import GUIDANCE as scope_audit_guidance, PLANNER_GUIDANCE
            prompts['audit_system'] += scope_audit_guidance
            if claim_bound:
                from ..topic.scope_audit import CLAIM_BOUND_AUDIT_GUIDANCE
                prompts['audit_system'] = prompts['audit_system'].replace(
                    STARTUP_VALIDATION_AUDIT, 'validation_requirements are archived design suggestions.')
                prompts['audit_system'] = prompts['audit_system'].replace(STARTUP_VALIDATION_STAGE, '')
                prompts['audit_system'] += CLAIM_BOUND_AUDIT_GUIDANCE
            else:
                prompts['planner_system'] += PLANNER_GUIDANCE
        config = {"mode": mode, "protocol": PROTOCOL, "policy_protocol": PROTOCOL, "startup_request": request, "prompts": prompts,
                  **({'control_cost_policy': control_cost_policy} if control_cost_policy is not None else {}),
                  **({'dispatch_deadline_epoch': dispatch_deadline_epoch} if dispatch_deadline_epoch is not None else {}),
                  **({'scope_audit_protocol': scope_audit_protocol} if scope_audit_protocol else {}),
                  "startup_contract_version": startup_contract_version,
                  "profiles": {name: getattr(client, "profile").model_dump(mode="json")
                               for name, client in (("planner", planner), ("audit", auditor)) if getattr(client, "profile", None) is not None}}
        if evidence_search_policy:
            config['evidence_search_policy'] = evidence_search_policy
        if idea_portfolio is not None:
            config['idea_portfolio'] = idea_portfolio
        if literature_preferences:
            config['literature_preferences'] = literature_preferences
        if round_record:
            from ..research.policy import active_policy
            target = (round_record.get("request") or {}).get("completion_target", "plan_reviewed")
            config.update(round_id=round_id, processing_policy=round_record["processing_policy"],
                          authorization_scope="research_plan",
                          research_tree={"protocol": "tree-pipeline/v2", "completion_target": target},
                          retained_billing_liabilities=round_record.get("retained_billing_liabilities"))
            config["review_policy_version"] = active_policy(db.conn)
        elif previous is None:
            from ..research.policy import LIGHT_POLICY
            config["review_policy_version"] = LIGHT_POLICY
        elif previous["config"].get("review_policy_version"):
            config["review_policy_version"] = previous["config"]["review_policy_version"]
        if previous is None or previous["config"].get("constraint_policy_version"):
            config["constraint_policy_version"] = (previous["config"]["constraint_policy_version"] if previous else CONSTRAINT_POLICY)
        execution = runtime.submit({"kind": "topic_bootstrap", "request": request}, idempotency_key=key,
                                   source="cli", actor="topic-bootstrap", budget_microusd=budget_microusd, config=config)
        if execution["status"] != "queued":
            if not resume:
                error = FrameworkError("startup_resume_required", "Explicit resume is required for interrupted startup: " + execution["execution_id"])
                error.execution_id = execution["execution_id"]
                raise error
            if "resume" not in execution["available_actions"]:
                raise FrameworkError("startup_not_resumable", "Stopped, completed or actively owned startup cannot be resumed")
            runtime.control(execution["execution_id"], "resume", expected_control_revision=execution["control_revision"],
                            idempotency_key=key + ":resume:" + str(execution["control_revision"]), reason="Explicit bootstrap continuation")
        with execution_scope(db, kind="topic_bootstrap", config=execution["config"], execution_id=execution["execution_id"], budget_microusd=budget_microusd):
            cached = research._replay("bootstrap:" + key, request)
            if cached:
                cached = _saved_manifest(db, research, key, request, execution)
                atomic_write_bytes(publication / "bootstrap.json", (json.dumps(cached, ensure_ascii=False, indent=2) + "\n").encode())
                runtime.finish(execution["execution_id"], result=cached)
                return cached
            planner_kind = "topic_plan_v2" if startup_contract_version == STARTUP_CONTRACT else "topic_plan"
            attempts = []
            brief = payload = audit = None
            planner_job = audit_job = None
            revision_user = None

            def _revision_user(previous, audit_value, error):
                base = json.loads(prompts["planner_user"])
                base["revision"] = {
                    "previous_output": (previous.model_dump(mode="json")
                                        if hasattr(previous, "model_dump") else previous),
                    "startup_audit": (audit_value.model_dump(mode="json")
                                      if hasattr(audit_value, "model_dump") else audit_value),
                    "validation_error": (None if error is None else
                                         {"code": getattr(error, "code", type(error).__name__),
                                          "message": str(error)}),
                    "instruction": ("Return one complete corrected JSON object for the same startup contract. "
                                    "Change only what the audit or validation error requires."),
                }
                return json.dumps(base, ensure_ascii=False, sort_keys=True)

            last_audit = None
            prev_contract_key = None
            max_attempts = 3 if (startup_contract_version == STARTUP_CONTRACT and scope_audit_protocol) else 2
            for attempt_index in range(max_attempts):
                planner_user = prompts["planner_user"] if attempt_index == 0 else revision_user
                for plan_repair in range(2):
                    raw, planner_job = _call(db, execution, planner, prompts["planner_system"], planner_user,
                                             planner_kind, mode, fault)
                    try:
                        brief = planner_api.parse(raw).model_copy(update={"topic": topic})
                        constraint_policy = execution["config"].get("constraint_policy_version")
                        if constraint_policy not in {None, CONSTRAINT_POLICY}:
                            raise FrameworkError("invalid_constraint_policy", "Frozen startup uses an unsupported constraint policy")
                        legacy_constraints = constraint_policy is None
                        from ..research.design_oversight import is_oversight
                        explicit_stage_oversight = is_oversight((idea_portfolio or {}).get('oversight_protocol'))
                        if startup_contract_version == STARTUP_CONTRACT:
                            if legacy_constraints:
                                raise FrameworkError("startup_input_invalid", "startup-contract/v2 requires the constraint policy")
                            payload = _brief_payload_v2(brief, user_constraints, out_of_scope,
                                user_source_ref="execution:" + execution["execution_id"] + ":startup_request",
                                planner_source_ref="job:" + planner_job,
                                require_explicit_stage_scope=claim_bound or explicit_stage_oversight)
                        else:
                            payload = _brief_payload(brief, user_constraints, out_of_scope, scope_rq_ids,
                                legacy_constraints=legacy_constraints, user_source_ref="execution:" + execution["execution_id"] + ":startup_request",
                                planner_source_ref="job:" + planner_job,
                                require_explicit_stage_scope=explicit_stage_oversight)
                        if basis_required and startup_contract_version == STARTUP_CONTRACT:
                            from ..topic.requirement_basis import validate as validate_basis
                            from ..topic.requirement_basis import input_directory
                            inputs = input_directory(topic, user_constraints, planning_context, out_of_scope)
                            keys = {'scope', *('rq:' + q['rq_id'] for q in payload['questions']),
                                    *('validation:' + v['validation_id'] for v in payload['validation_requirements'])}
                            required = {'scope', *('rq:' + q for ids in payload['required_rq_ids_by_stage'].values() for q in ids),
                                        *('validation:' + v for ids in payload['required_validation_ids_by_stage'].values() for v in ids)}
                            payload['requirement_basis'] = validate_basis(brief.requirement_basis, keys,
                                {'scope', 'rq:rq-1'} if claim_bound else required, inputs)
                            payload['requirement_basis_inputs'] = inputs
                            payload['requirement_basis_protocol'] = 'requirement-basis/v1'
                            if claim_bound:
                                from ..topic.scope_audit import defer_candidate_duties, validate_claim_bound_contract
                                defer_candidate_duties(payload)
                                validate_claim_bound_contract(payload)
                        break
                    except (ValueError, FrameworkError) as error:
                        attempts.append({"attempt": attempt_index + 1, "planner_job_id": planner_job,
                                         "planner_kind": planner_kind, "audit_job_id": None, "verdict": None,
                                         "issues": [], "required_changes": [],
                                         "error": {"code": getattr(error, "code", type(error).__name__),
                                                   "message": str(error)}})
                        if plan_repair == 0 and startup_contract_version == STARTUP_CONTRACT:
                            planner_user = _revision_user(raw, last_audit, error)
                            continue
                        from ..execution.output_catalog import semantic_failure
                        blocked = semantic_failure(db, planner, error, "topic-brief/v2" if startup_contract_version == STARTUP_CONTRACT else "topic-brief/v1")
                        if blocked is not error:
                            finish_job(db, planner_job, status="blocked", error=blocked)
                        raise blocked from error
                brief_id = "tbrief-" + digest(planner_job)[:32]
                brief_data = brief.model_dump(mode="json")
                with transaction(db.conn):
                    existing_brief = row(
                        db.conn,
                        "SELECT request_hash, result_json FROM research_commands WHERE idempotency_key=?",
                        (f"topic-brief:{brief_id}",),
                    )
                    if existing_brief:
                        prev_data = json.loads(existing_brief["result_json"])
                        if prev_data.get("brief") != brief_data or prev_data.get("model") != "topic-planner":
                            raise FrameworkError("topic_brief_conflict", "Saved planning identity cannot be replaced")
                    else:
                        db.conn.execute(
                            "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                            (
                                f"topic-brief:{brief_id}",
                                digest(brief_data),
                                "topic_brief",
                                planner_job,
                                canonical({"brief_id": brief_id, "topic": brief.topic, "model": "topic-planner", "brief": brief_data}),
                                now(),
                            ),
                        )
                audit_payload = {"user_topic": topic, "user_constraints": list(user_constraints), "out_of_scope": list(out_of_scope),
                                 "plan": payload, "brief": brief.model_dump(mode="json"),
                                 **({"scope_audit_protocol": scope_audit_protocol} if scope_audit_protocol else {}),
                                 **({'source_context': planning_context} if planning_context is not None else {})}
                audit_user = canonical(audit_payload)
                for audit_attempt in range(2):
                    audit_raw, audit_job = _call(db, execution, auditor, prompts["audit_system"], audit_user, "startup_audit", mode, fault)
                    try:
                        audit = (StartupScopeAudit if scope_audit_protocol else StartupAudit).model_validate(audit_raw)
                        if scope_audit_protocol:
                            from ..topic.scope_audit import validate as validate_scope_audit
                            validate_scope_audit(audit, payload)
                        break
                    except (ValueError, FrameworkError) as error:
                        if audit_attempt == 0 and startup_contract_version == STARTUP_CONTRACT:
                            audit_user = canonical({
                                **audit_payload,
                                "audit_repair": {
                                    "previous_output": audit_raw,
                                    "validation_error": {"code": getattr(error, "code", type(error).__name__), "message": str(error)},
                                    "instruction": ("Return one complete corrected JSON audit object for the same startup contract. "
                                                    "Fix only the validation error (never include duty_ref in its own source_refs; "
                                                    "cite upstream keys from plan.requirement_basis_inputs or distinct upstream plan.requirement_basis keys)."),
                                },
                            })
                            continue
                        from ..execution.output_catalog import semantic_failure
                        blocked = semantic_failure(db, auditor, error, "startup-audit/v1")
                        if blocked is not error:
                            finish_job(db, audit_job, status="blocked", error=blocked)
                        raise blocked from error
                attempts.append({"attempt": attempt_index + 1, "planner_job_id": planner_job,
                                 "planner_kind": planner_kind, "audit_job_id": audit_job,
                                 "verdict": audit.verdict, "issues": list(audit.issues),
                                 "required_changes": list(audit.required_changes)})
                if audit.verdict == "approve":
                    break
                if (audit.verdict == "revise" and attempt_index + 1 < max_attempts
                        and startup_contract_version == STARTUP_CONTRACT):
                    contract_key = canonical({
                        "problem_scope": payload.get("problem_scope"),
                        "questions": payload.get("questions"),
                        "validation_requirements": payload.get("validation_requirements"),
                        "optional_extensions": payload.get("optional_extensions"),
                        "required_rq_ids_by_stage": payload.get("required_rq_ids_by_stage"),
                        "required_validation_ids_by_stage": payload.get("required_validation_ids_by_stage"),
                        "requirement_basis": payload.get("requirement_basis"),
                    })
                    if prev_contract_key is not None and contract_key == prev_contract_key:
                        break
                    prev_contract_key = contract_key
                    last_audit = audit
                    revision_user = _revision_user(brief, audit, None)
                    continue
                break
            if audit is None:
                raise FrameworkError("startup_audit_missing", "Startup did not produce an audit verdict")
            manifest = {"schema_version": "topic-proposal-bootstrap/v2", "protocol": PROTOCOL, "policy_protocol": PROTOCOL, "topic": topic,
                        "workspace": str(workspace), "execution_id": execution["execution_id"], "idempotency_key": key,
                        "startup_contract_version": startup_contract_version, "startup_attempts": attempts,
                        "planner_job_id": planner_job, "audit_job_id": audit_job, "startup_audit": audit.model_dump(mode="json"),
                        "seed_documents": documents, "source": "topic-bootstrap", "created_at": now()}
            if startup_contract_version == STARTUP_CONTRACT:
                manifest["problem_scope"] = payload["problem_scope"]
                manifest["validation_requirements"] = payload["validation_requirements"]
            policy_job = None
            if not round_id and audit.verdict == "approve" and execution["config"].get("review_policy_version"):
                policy_job = start_job(db, kind="research_policy_change", phase="research",
                    payload={"startup_execution_id": execution["execution_id"], "startup_audit_job_id": audit_job,
                             "review_policy_version": execution["config"]["review_policy_version"]}, action_budget_microusd=0)
            with transaction(db.conn):
                require_job(db.conn, audit_job, publish=True)
                if audit.verdict == "approve":
                    contract = research.register_contract(payload, legacy_constraints=legacy_constraints)
                    if round_id:
                        manifest["round_contract_binding"] = _bind_startup_contract(
                            db.conn,
                            round_id=round_id,
                            contract_version=contract["version_id"],
                            execution_id=execution["execution_id"],
                            planner_job_id=planner_job,
                            audit_job_id=audit_job,
                        )
                    mandate = _ensure_mandate(
                        db.conn,
                        contract["version_id"],
                        require_supplementary_search=require_supplementary_search,
                        evidence_search_policy=evidence_search_policy,
                        idea_portfolio=idea_portfolio,
                        job_id=audit_job,
                    )
                    policy_version = execution["config"].get("review_policy_version")
                    if round_id:
                        manifest['review_policy_version']=policy_version
                    elif policy_version:
                        preview = research.review_policy_preview(policy_version=policy_version)
                        policy_receipt = research.apply_review_policy(preview, idempotency_key="bootstrap-policy:" + key,
                            execution_context={"source": "system", "actor": "topic-bootstrap", "job_id": policy_job, "execution_id": execution["execution_id"]})
                        manifest["review_policy_version"] = policy_version
                        manifest["review_policy_receipt"] = policy_receipt
                    manifest.update(status="bootstrapped", contract_version=contract["version_id"], contract=contract,
                                    mandate_version=mandate["version_id"], mandate=mandate)
                else:
                    manifest.update(status="startup_revision_required" if audit.verdict == "revise" else "startup_rejected")
                research._receipt("bootstrap:" + key, request, "topic_bootstrap", execution["execution_id"], manifest)
            if policy_job:
                finish_job(db, policy_job, result=policy_receipt)
            fault("after_contract_receipt", execution["execution_id"])
            atomic_write_bytes(publication / "bootstrap.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
            runtime.finish(execution["execution_id"], result=manifest)
            return manifest
    except BaseException as error:
        if "execution" in locals():
            error.execution_id = execution["execution_id"]
        raise
    finally:
        db.close()


def bootstrap_from_manifest(root: str | Path, manifest_path: str | Path, *, planner_client=None, audit_client=None,
                            min_papers: int = 3, max_papers: int = 12, **options) -> dict:
    payload = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    for key in ("evidence_search_policy", "literature_preferences", "require_supplementary_search",
                "startup_contract_version"):
        if key in payload:
            options.setdefault(key, payload[key])
    return bootstrap(root, payload["topic"], files=[Path(item) for item in payload.get("files", [])],
                     planner_client=planner_client, audit_client=audit_client, min_papers=min_papers,
                     max_papers=max_papers, **options)
