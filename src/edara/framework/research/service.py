"""One authority for immutable scientific versions and stage selection.

Construction and all read methods are side-effect free. Schema preparation is
explicit. Version/head/dependency validation adapts the archived proposal_facts
pattern to research.db; it does not revive ScienceRepository or its ledger.
"""
from __future__ import annotations

from ..policy import research_rounds

from ..execution.read_scope import memoized_read, read_scope

import json
import sqlite3
import uuid

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.epistemic import PROSPECTIVE_STAGES, validate_epistemic_tags
from ..domain.proposal import ArtifactRead, RevisionRecord
from ..domain.review_packet import _filter_artifact
from ..p1a.db import now
from ..topic.models import CONSTRAINT_POLICY, DESIGN_TARGETS, TopicConstraint, project_constraints
from .models import (CANONICALIZATION_VERSION, POLICY_VERSION, TRANSITIONS,
                     ExecutionContext, MethodDraft, P2IdeaDraft, PromotionRequest,
                     ProposalDraft, ReviewRequest, VersionRequest)
from .store import canonical, digest, ensure_schema, has_table, transaction
from .policy import LIGHT_POLICY, active_policy, is_light, select_reviewers, stage_policy
from .design_oversight import CONDITIONAL as CONDITIONAL_OVERSIGHT, enabled as design_oversight_enabled, protocol as oversight_protocol, routing_protocol

STAGES = ("idea", "method", "proposal")
EXTRA_CRITERIA = {"idea": "falsifiability", "method": "identifiability", "proposal": "fidelity",
                  "experiment_plan": "experimental_design", "result_assessment": "result_validity",
                  "study_synthesis": "claim_completeness"}
SETS = {"evidence_ids", "mechanism_ids", "rq_ids", "required_evidence", "baseline"}

# ReviewBundle freezes the search-dependent projection at send time. Matching an
# existing bundle must use only the version's intrinsic scientific binding, so
# later evidence searches cannot retroactively invalidate a completed Review.
INTRINSIC_REVIEW_FIELDS = (
    "target", "topic", "evidence", "materials", "upstream", "requirements",
    "carried_limits", "canonical_rubrics", "preflight_audit", "review_purpose",
    "review_routing_protocol", "review_output_requirements", "review_reference_sets",
    "round_id", "core_set_id", "core_assessment_ids",
)


def _intrinsic_review_projection(packet):
    value = {key: packet[key] for key in INTRINSIC_REVIEW_FIELDS if key in packet}
    value["required_criteria"] = [
        criterion for criterion in packet.get("required_criteria", [])
        if not criterion.startswith("source:")
    ]
    return value


def contract_payload(contract, *, legacy_constraints=False):
    """Normalize an explicit R1 contract without reading or writing a database."""
    raw = contract.model_dump(mode="json") if hasattr(contract, "model_dump") else dict(contract)
    if raw.get("startup_contract_version") == "startup-contract/v2":
        STARTUP_CONTRACT = "startup-contract/v2"
        questions = raw.get("questions") or []
        ids = [item.get("rq_id") for item in questions]
        validations = raw.get("validation_requirements") or []
        validation_ids = [item.get("validation_id") for item in validations]
        required = raw.get("required_rq_ids_by_stage") or {}
        required_validation = raw.get("required_validation_ids_by_stage") or {}
        if (not raw.get("problem_scope") or not ids or len(ids) != len(set(ids))
                or len(ids) != len(questions) or any(not isinstance(item.get("question"), str) or not item["question"].strip()
                                                     for item in questions)
                or not validation_ids or len(validation_ids) != len(set(validation_ids))
                or len(validation_ids) != len(validations)
                or any(not isinstance(item.get("text"), str) or not item["text"].strip() for item in validations)
                or set(required) != set(STAGES) or set(required_validation) != set(STAGES)
                or any(not set(required[stage]) <= set(ids) for stage in STAGES)
                or any(not set(required_validation[stage]) <= set(validation_ids) for stage in STAGES)):
            raise FrameworkError("invalid_scope", "startup-contract/v2 needs problem scope, questions and validation duties")
        if legacy_constraints:
            raise FrameworkError("invalid_scope", "startup-contract/v2 requires the constraint policy")
        payload = {**raw, "startup_contract_version": STARTUP_CONTRACT,
                   "questions": [{"rq_id": item["rq_id"], "question": item["question"].strip()} for item in questions],
                   "scope_rq_ids": sorted(set(raw.get("scope_rq_ids") or ids)),
                   "required_rq_ids_by_stage": {stage: sorted(set(required[stage])) for stage in STAGES},
                   "validation_requirements": [{"validation_id": item["validation_id"], "text": item["text"].strip()}
                                               for item in validations],
                   "required_validation_ids_by_stage": {stage: sorted(set(required_validation[stage])) for stage in STAGES},
                   "user_constraints": list(raw.get("user_constraints") or []),
                   "exclusion": list(dict.fromkeys(raw.get("out_of_scope", raw.get("exclusion", []))))}
        if not payload["topic"]:
            raise FrameworkError("invalid_scope", "Contract needs a user research goal")
        if raw.get('requirement_basis_protocol') == 'requirement-basis/v1':
            from ..topic.requirement_basis import validate as validate_basis
            keys = {'scope', *('rq:' + key for key in ids), *('validation:' + key for key in validation_ids)}
            required_keys = {'scope', *('rq:' + key for values in required.values() for key in values),
                             *('validation:' + key for values in required_validation.values() for key in values)}
            payload['requirement_basis'] = validate_basis(raw.get('requirement_basis') or {}, keys,
                required_keys, raw.get('requirement_basis_inputs') or {})
        from ..topic.scope_audit import validate_claim_bound_contract
        validate_claim_bound_contract(payload)
        return payload
    brief = raw.get("brief", {})
    ids = list(raw.get("rq_ids") or [])
    questions = brief.get("research_questions") or raw.get("research_questions") or []
    scope = list(raw.get("scope_rq_ids") or ids)
    required = raw.get("required_rq_ids_by_stage") or {stage: scope for stage in STAGES}
    if not ids or len(ids) != len(questions) or len(ids) != len(set(ids)) or not scope or not set(scope) <= set(ids):
        raise FrameworkError("invalid_scope", "Contract needs unique RQs, their questions and a nonempty allowed scope")
    if set(required) != set(STAGES) or any(not required[s] or not set(required[s]) <= set(scope) for s in STAGES):
        raise FrameworkError("invalid_scope", "Every stage needs an explicit required-RQ subset")
    payload = {"topic": raw.get("user_topic") or brief.get("topic") or raw.get("topic"),
               "questions": [{"rq_id": i, "question": q} for i, q in zip(ids, questions)],
               "scope_rq_ids": sorted(set(scope)),
               "required_rq_ids_by_stage": {s: sorted(set(required[s])) for s in STAGES},
               "user_constraints": list(raw.get("user_constraints") or []),
               "exclusion": list(dict.fromkeys(raw.get("out_of_scope", raw.get("exclusion", []))))}
    if not payload["topic"]:
        raise FrameworkError("invalid_scope", "Contract needs a user research goal")
    if legacy_constraints:
        # Only an explicitly frozen historical bootstrap invokes this path.
        payload["user_constraints"] = list(raw.get("user_constraints") or brief.get("inclusion") or [])
        payload["exclusion"] = list(dict.fromkeys([*brief.get("exclusion", []), *raw.get("out_of_scope", [])]))
        return payload
    if raw.get("constraint_policy_version") not in {None, CONSTRAINT_POLICY}:
        raise FrameworkError("invalid_constraint_policy", "Unsupported constraint provenance policy")
    source = "contract-input:" + digest({"topic": payload["topic"], "user_constraints": payload["user_constraints"], "exclusion": payload["exclusion"]})
    try:
        records = [TopicConstraint.model_validate(item).model_dump(mode="json") for item in raw.get("constraint_records", [])]
        represented = {(item["kind"], item["text"]) for item in records if item["origin"] in {"user", "legacy_unspecified"}}
        for kind, field in (("requirement", "user_constraints"), ("exclusion", "exclusion")):
            for text in payload[field]:
                if (kind, text) not in represented:
                    records.append(TopicConstraint(text=text, kind=kind, origin="user", strength="required",
                        applies_to=DESIGN_TARGETS, source_ref=source + ":" + field).model_dump(mode="json"))
        brief_ref = "topic-brief:" + digest(brief)
        for kind, field in (("requirement", "inclusion"), ("exclusion", "exclusion")):
            for text in brief.get(field, []):
                item = TopicConstraint(text=text, kind=kind, origin="planner", strength="advisory",
                    applies_to=("source_selection",), source_ref=brief_ref + ":" + field).model_dump(mode="json")
                if item not in records:
                    records.append(item)
    except (ValueError, TypeError) as error:
        raise FrameworkError("invalid_constraint", str(error)) from error
    payload.update(constraint_policy_version=CONSTRAINT_POLICY, constraint_records=records)
    # Keep old flat behavior for unresolved historical origins without treating
    # those records as user instructions. New suggestions never enter this list.
    for kind, field in (("requirement", "user_constraints"), ("exclusion", "exclusion")):
        payload[field] = list(dict.fromkeys(item["text"] for item in records if item["kind"] == kind and
            (item["origin"] == "legacy_unspecified" or item["origin"] == "user" and
             item["strength"] == "required" and set(item["applies_to"]) & set(DESIGN_TARGETS))))
    return payload


def _decode(value, default=None):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return default if value is None else value


def _normalize(value, key=""):
    if isinstance(value, dict):
        return {k: _normalize(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        values = [_normalize(v) for v in value]
        return sorted(set(values)) if key in SETS else values
    return value


def scientific_payload(kind, payload, *, admitted_evidence_ids=None, observed_result_ids=None, is_reopen_draft: bool = False):
    from ..experiments.models import PAYLOAD_TYPES
    model = {"idea": P2IdeaDraft, "method": MethodDraft, "proposal": ProposalDraft, **PAYLOAD_TYPES}[kind]
    fields = dict(payload)
    source = None
    if kind == 'experiment_plan':
        from ..experiments.definition_refs import resolve_plan_definitions
        resolved = resolve_plan_definitions(fields)
        if resolved != fields:
            source, fields = fields, resolved
    if kind == "idea" and "experiment_json" in fields:
        card = _decode(fields.pop("experiment_json"))
        if card:
            fields["experiment"] = card
    metadata = {"idea_id", "method_id", "proposal_id", "branch_id", "promoted_branch_id", "status",
                "created_at", "updated_at", "score", "job_id", "call_id", "content_sha256", "content_md",
                "proposal_sha256", "review", "rubric_evaluation", "missing", "dropped_claims", "papers",
                "evidence", "mechanisms", "edges", "version_id", "revision_number"}
    unknown = set(fields) - set(model.model_fields) - metadata
    if unknown:
        raise FrameworkError("invalid_scientific_payload", "Unknown scientific fields: " + ", ".join(sorted(unknown)))
    structured = SETS | {"steps", "validation", "risks", "method", "unknowns", "claims", "rq_coverage", "experiment"}
    selected = {key: (_decode(fields[key]) if key in structured else fields[key])
                for key in model.model_fields if key in fields}
    try:
        normalized = _normalize(model.model_validate(selected, extra="forbid").model_dump(mode="json"))
        if source is not None:
            from ..experiments.definition_refs import retain_plan_definition_sources
            normalized = retain_plan_definition_sources(normalized, source)
    except ValidationError as exc:
        from ..domain.validation import validation_diagnostics
        failure = FrameworkError("invalid_scientific_payload", str(exc))
        failure.diagnostics = validation_diagnostics(exc)
        raise failure from exc
    if admitted_evidence_ids is None:
        ev_ids = set(normalized.get("evidence_ids") or ()) | set(normalized.get("required_evidence") or ())
        for claim in normalized.get("claims") or ():
            if isinstance(claim, dict):
                ev_ids.update(claim.get("evidence_ids") or ())
                ev_ids.update(claim.get("supporting_refs") or ())
    else:
        ev_ids = set(admitted_evidence_ids)
    if observed_result_ids is None:
        obs_ids = (
            set(normalized.get("result_ids") or ()) | set(normalized.get("exposed_result_ids") or ())
            if kind not in PROSPECTIVE_STAGES
            else frozenset()
        )
    else:
        obs_ids = set(observed_result_ids)
    validate_epistemic_tags(
        kind,
        normalized,
        admitted_evidence_ids=ev_ids,
        observed_result_ids=obs_ids,
        is_reopen_draft=is_reopen_draft,
    )
    return normalized


class ResearchService:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row

    def initialize(self):
        ensure_schema(self.conn)
        from .reviews import ensure_schema as review_schema
        review_schema(self.conn)

    def _row(self, sql, parameters=()):
        row = self.conn.execute(sql, parameters).fetchone()
        return dict(row) if row is not None else None

    def _require_schema(self):
        if research_rounds.scope_id(self.conn) != research_rounds.active_id(self.conn):
            raise FrameworkError("research_round_read_only", "Historical R1 projections cannot publish changes")
        if not has_table(self.conn, "research_versions"):
            raise FrameworkError("research_schema_missing", "Explicitly prepare the R1 schema before writing")

    def _event(self, kind, reference, payload):
        self.conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                          ("research", kind, reference, canonical(payload), now()))

    def _context(self, context):
        context = context if isinstance(context, ExecutionContext) else ExecutionContext.model_validate(context)
        from ..policy.research_rounds import active_id, execution_round
        round_id = active_id(self.conn)
        if context.source in {'human', 'cli'} and context.round_id != round_id:
            raise FrameworkError('research_round_changed', 'The command draft belongs to another research round')
        if context.source in {'policy', 'system'} and round_id is not None:
            if not context.execution_id or execution_round(self.conn, context.execution_id) != round_id:
                raise FrameworkError('research_round_inactive', 'The actual owned execution must bind the active round')
            context = context.model_copy(update={'round_id': round_id})
        if context.execution_id:
            from ..execution.context import current_context
            runtime_context = current_context(self.conn)
            if runtime_context is None or runtime_context["execution_id"] != context.execution_id:
                raise FrameworkError("execution_context_invalid", "The supplied execution does not own the current scope")
            if context.job_id:
                bound = self._row("SELECT * FROM jobs WHERE job_id=?", (context.job_id,))
                if bound is None or bound.get("execution_id") not in {None, context.execution_id}:
                    raise FrameworkError("execution_context_invalid", "The supplied job belongs to another execution")
        if context.source == "policy":
            if not context.policy_run_id or not context.policy_step_id:
                raise FrameworkError("execution_context_missing", "Policy operations require their actual run and step")
            if not has_table(self.conn, "policy_steps") or not self._row(
                    "SELECT step_id FROM policy_steps WHERE step_id=? AND policy_run_id=?",
                    (context.policy_step_id, context.policy_run_id)):
                raise FrameworkError("execution_context_invalid", "Policy step does not belong to the supplied run")
            if context.execution_id:
                run = (
                    self._row("SELECT * FROM policy_runs WHERE policy_run_id=?", (context.policy_run_id,))
                    if has_table(self.conn, "policy_runs")
                    else None
                )
                if run is None or run.get("execution_id") != context.execution_id:
                    raise FrameworkError("execution_context_invalid", "Policy run and execution differ")
        if context.decision_id:
            found_decision = False
            for tbl in ("research_promotions", "research_rollbacks"):
                if has_table(self.conn, tbl) and self._row(f"SELECT decision_id FROM {tbl} WHERE decision_id=?", (context.decision_id,)):
                    found_decision = True
                    break
            if not found_decision and has_table(self.conn, "events"):
                if self._row(
                    "SELECT 1 FROM events WHERE reference=? OR json_extract(payload,'$.decision_id')=? LIMIT 1",
                    (context.decision_id, context.decision_id),
                ):
                    found_decision = True
            if not found_decision and has_table(self.conn, "decisions"):
                if self._row("SELECT decision_id FROM decisions WHERE decision_id=?", (context.decision_id,)):
                    found_decision = True
            if not found_decision:
                raise FrameworkError("execution_context_invalid", "Origin decision does not exist")
        return context

    def _job(self, context, kind, phase, payload):
        if context.job_id:
            row = self._row("SELECT * FROM jobs WHERE job_id=?", (context.job_id,))
            if row is None or row["phase"] != phase or row["status"] not in {"queued", "running"}:
                raise FrameworkError("execution_context_invalid", "Origin job is missing, terminal or in another phase")
            self._assert_publication(context.job_id)
            return context.job_id, False
        identity = "job-" + uuid.uuid4().hex
        timestamp = now()
        self.conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (identity, "research", kind, phase, "running", canonical(payload), digest(payload), 1, timestamp, timestamp))
        self._assert_publication(identity)
        return identity, True

    def _assert_publication(self, job_id):
        from .store import require_research_job
        require_research_job(self.conn, job_id, publish=True)

    def _finish(self, job_id, owned, result):
        if owned:
            self.conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                              (canonical(result), now(), job_id))

    def _replay(self, key, request):
        row = self._row("SELECT * FROM research_commands WHERE idempotency_key=?", (key,))
        if row:
            if row["request_hash"] != digest(request):
                raise FrameworkError("idempotency_conflict", "This command key is already bound to different input")
            return json.loads(row["result_json"])
        return None

    def _receipt(self, key, request, kind, job_id, result):
        self.conn.execute("INSERT INTO research_commands VALUES(?,?,?,?,?,?)",
                          (key, digest(request), kind, job_id, canonical(result), now()))

    def contract_identity(self, payload):
        scope = research_rounds.processing_scope(self.conn)
        return 'rtc-' + digest({'round_id':scope,'payload':payload} if scope else payload)

    def register_contract(self, contract, *, expected_version=None, legacy_constraints=False):
        """Explicitly adopt a frozen research contract; never adopt old reviews."""
        from ..execution.store import transaction as atomic_contract
        self._require_schema()
        payload = contract_payload(contract, legacy_constraints=legacy_constraints)
        from ..policy import research_rounds
        scope = research_rounds.processing_scope(self.conn)
        from ..execution.context import current_context
        from ..execution.service import RuntimeService
        context = current_context(self.conn) or {}
        runtime = RuntimeService(self.conn)
        execution = runtime.get_execution(context.get('execution_id')) if context.get('execution_id') else None
        human_amendment = bool(research_rounds.active_id(self.conn) and context.get('local') and execution
            and execution['command'].get('kind') == 'research_contract')
        if scope:
            if not human_amendment and (not execution or execution['command'].get('kind')!='topic_bootstrap' or execution['config'].get('round_id')!=scope):
                raise FrameworkError('research_round_startup_required','Fresh contracts are authored by the round startup command')
        identity = self.contract_identity(payload)
        with atomic_contract(self.conn):
            current = self.current_contract()
            if (current and current['payload'].get('requirement_basis_protocol') == 'requirement-basis/v1'
                    and payload.get('requirement_basis_protocol') != 'requirement-basis/v1'):
                raise FrameworkError('startup_basis_invalid', 'A contract amendment must retain explicit requirement provenance')
            from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL
            if (current and current['payload'].get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL
                    and payload.get('scope_audit_protocol') != CLAIM_BOUND_PROTOCOL):
                raise FrameworkError('invalid_scope', 'A contract amendment must retain the frozen scope audit protocol')
            if expected_version is not None and (current or {}).get("version_id") != expected_version:
                raise FrameworkError("stale_snapshot", "Research contract changed")
            if current and current["version_id"] == identity:
                return current
            if current and expected_version is None:
                raise FrameworkError("stale_snapshot", "Changing the research contract requires its expected current version")
            amendment = {}
            if research_rounds.active_id(self.conn) and current:
                from ..execution.operations import OperationService
                if not human_amendment:
                    raise FrameworkError('research_contract_authority_invalid', 'An active round amendment requires its explicit local human contract command')
                runtime.assert_local_publish(execution['execution_id'], context['control_revision'])
                runtime.assert_quiescent()
                owners = [item for item in runtime.executions() if item['command'].get('kind') == 'policy'
                    and item['status'] not in {'completed','failed','stopped','cancelled'}
                    and item['desired_control'] != 'pause']
                if owners or OperationService.unresolved_operations(self.conn, include_not_sent=True):
                    raise FrameworkError('research_contract_amendment_blocked', 'Pause/drain existing Policy owners and reconcile unresolved operations before amending scope')
                amendment = {'amendment_protocol':'round-contract-amendment/v1',
                    'round_id':research_rounds.active_id(self.conn), 'execution_id':execution['execution_id'],
                    'original_unresolved_rq_ids':sorted(set(current['payload']['scope_rq_ids']) - set(payload['scope_rq_ids'])),
                    'requires_new_bound_science':True, 'scientific_acceptance':False, 'budget_granted':False}
            self.conn.execute("INSERT OR IGNORE INTO research_contracts VALUES(?,?,?,?)", (identity, digest(payload), canonical(payload), now()))
            if research_rounds.active_id(self.conn) is None:
                self.conn.execute("INSERT INTO research_heads VALUES('@contract',?) ON CONFLICT(artifact_id) DO UPDATE SET version_id=excluded.version_id", (identity,))
            self._event("research_contract_selected", identity, {"previous": (current or {}).get("version_id"), **amendment})
        return self._contract(identity)

    def current_contract(self):
        if not has_table(self.conn, "research_contracts"):
            return None
        from ..policy import research_rounds
        if research_rounds.active_id(self.conn) is not None:
            version=research_rounds.contract_version(self.conn)
            return self._contract(version) if version else None
        row = self._row("SELECT c.* FROM research_contracts c JOIN research_heads h ON h.version_id=c.version_id WHERE h.artifact_id='@contract'")
        if row:
            row["payload"] = json.loads(row.pop("payload_json"))
        return row

    def _contract(self, version_id):
        row = self._row("SELECT * FROM research_contracts WHERE version_id=?", (version_id,))
        if not row:
            raise FrameworkError("contract_not_found", "Research contract version is missing")
        row["payload"] = json.loads(row.pop("payload_json"))
        return row

    @memoized_read
    def get_version(self, version_id):
        if not has_table(self.conn, "research_versions"):
            return None
        row = self._row("SELECT * FROM research_versions WHERE version_id=?", (version_id,))
        if row:
            for name in ("payload", "dependencies", "evidence", "materials", "requirements", "provenance"):
                row[name] = json.loads(row.pop(name + "_json"))
            if row['kind'] == 'experiment_plan':
                from ..experiments.definition_refs import resolve_plan_definitions
                resolved = resolve_plan_definitions(row['payload'])
                if resolved != row['payload']:
                    row['source_payload'], row['payload'] = row['payload'], resolved
        return row

    def head(self, artifact_id):
        if not has_table(self.conn, "research_versions"):
            return None
        row = self._row("SELECT version_id FROM research_heads WHERE artifact_id=?", (artifact_id,))
        return self.get_version(row["version_id"]) if row else None

    def versions(self, artifact_id):
        if not has_table(self.conn, "research_versions"):
            return []
        return [self.get_version(row[0]) for row in self.conn.execute(
            "SELECT version_id FROM research_versions WHERE artifact_id=? ORDER BY revision_number", (artifact_id,))]

    @memoized_read
    def _evidence(self, evidence_id):
        row = self._row("SELECT e.*,p.raw_sha256,s.text_sha256 FROM evidence e JOIN papers p ON p.paper_id=e.paper_id "
                        "JOIN sections s ON s.section_id=e.section_id WHERE e.evidence_id=?", (evidence_id,))
        if not row or row["status"] != "admitted" or row["review_status"] not in {"accepted", "accepted_with_limits"}:
            raise FrameworkError("evidence_not_admissible", f"Evidence {evidence_id} is missing or no longer admitted")
        if has_table(self.conn, "p2_excluded_papers") and self._row("SELECT 1 FROM p2_excluded_papers WHERE paper_id=?", (row["paper_id"],)):
            raise FrameworkError("evidence_not_admissible", f"Evidence {evidence_id} belongs to an excluded paper")
        keys = ("evidence_id", "paper_id", "section_id", "kind", "claim", "quote", "quote_start", "quote_end", "raw_sha256", "text_sha256")
        scientific = {k: row[k] for k in keys}
        scientific["payload"] = _decode(row["payload"])
        return {**scientific, "content_hash": digest(scientific)}

    def _material(self, kind, identity):
        if kind.startswith("experiment_"):
            from ..experiments.science import material
            return material(self, kind, identity)
        table, key, fields = {
            "gap": ("p2_gaps", "gap_id", ("motif", "claim", "evidence_ids", "mechanism_ids", "conditions", "reason", "rq_ids")),
            "mechanism": ("p2_mechanisms", "mechanism_id", ("canonical", "aliases")),
        }[kind]
        row = None
        if has_table(self.conn, "research_commands"):
            cmd = self._row(
                "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_material'",
                (f"material:{kind}:{identity}",),
            )
            if cmd:
                parsed = json.loads(cmd["result_json"])
                row = parsed.get("data", parsed)
        if row is None and has_table(self.conn, table):
            row = self._row(f"SELECT * FROM {table} WHERE {key}=?", (identity,))
        if not row:
            raise FrameworkError("dependency_missing", f"{kind} {identity} is missing")
        payload = _normalize({name: _decode(row[name]) for name in fields if name in row})
        return {"kind": kind, "id": identity, "payload": payload, "content_hash": digest(payload)}

    def create_version(self, request):
        self._require_schema()
        request = request if isinstance(request, VersionRequest) else VersionRequest.model_validate(request)
        command = request.model_dump(mode="json")
        context = self._context(request.execution_context)
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            return self._write_version(request, command, context)

    def _prepare_version(self, request):
        """Read-only validation shared by ordinary edits and restoration previews."""
        payload = scientific_payload(request.kind, request.payload)
        if request.artifact_id.startswith("@"):
            raise FrameworkError("invalid_artifact", "Reserved artifact identity")
        previous = self.head(request.artifact_id)
        from ..policy import research_rounds
        round_id = research_rounds.active_id(self.conn)
        if previous and not research_rounds.belongs(self.conn, previous):
            raise FrameworkError("research_round_inactive", "Start a new artifact; historical heads are not revised into another round")
        if (previous or {}).get("version_id") != request.expected_head:
            raise FrameworkError("stale_snapshot", "Candidate head changed")
        if previous and previous["kind"] != request.kind:
            raise FrameworkError("invalid_artifact", "An artifact cannot change kind")
        contract = self.current_contract()
        if not contract or contract["version_id"] != request.topic_contract_version:
            raise FrameworkError("stale_snapshot", "Research contract changed")
        from ..policy.tree_store import draft_authority
        closing_authority = draft_authority(self.conn, request.kind, request.dependency_version_ids, execution_id=request.execution_context.execution_id)
        core_binding = {}
        if round_id:
            from ..execution.context import current_context
            ctx = current_context(self.conn)
            if not ctx or research_rounds.execution_round(self.conn, ctx["execution_id"]) != round_id:
                raise FrameworkError("research_round_inactive", "A scientific version requires its active round execution")
            core_binding = {"round_id": round_id}
            policy_name = research_rounds.effective_policy(self.conn, round_id)
            if policy_name:
                core_binding["evidence_search_policy"] = policy_name
        scope = set(contract["payload"]["scope_rq_ids"])
        if not set(payload.get("rq_ids", [])) <= scope or not set(payload.get("rq_coverage", {})) <= scope:
            raise FrameworkError("invalid_scope", "Scientific payload refers to questions outside its contract")
        card = payload.get("experiment") or {}
        if card.get("primary_rq_id") and card["primary_rq_id"] not in scope:
            raise FrameworkError("invalid_scope", "Experiment primary question is outside the allowed scope")
        dependencies = []
        evidence_ids = set(payload.get("evidence_ids", [])) | set(payload.get("required_evidence", []))
        for claim in payload.get("claims", []):
            evidence_ids.update(claim.get("evidence_ids", []))
        requirements = {r["requirement_id"]: r for r in (previous or {}).get("requirements", [])}
        for identity in sorted(set(request.dependency_version_ids)):
            parent = self.get_version(identity)
            if parent is not None and not research_rounds.belongs(self.conn, parent):
                raise FrameworkError("research_round_dependency_mismatch", "Scientific parents must belong to the active round")
            if parent is None or self._version_issues(parent):
                raise FrameworkError("dependency_stale", "Parent version is missing or stale")
            if parent["topic_contract_version"] != request.topic_contract_version:
                raise FrameworkError("dependency_mismatch", "Parents must use the same research contract")
            read = ArtifactRead(artifact_id=identity, kind=parent["kind"], content_hash=parent["content_hash"])
            dependencies.append({"version_id": read.artifact_id, "kind": read.kind, "content_hash": read.content_hash})
            evidence_ids.update(e["evidence_id"] for e in parent["evidence"])
            for item in parent["requirements"]:
                if item["requirement_id"] in requirements and requirements[item["requirement_id"]] != item:
                    raise FrameworkError("requirement_conflict", "Inherited requirement identity changed")
                requirements[item["requirement_id"]] = item
        expected_parent = {"idea": None, "method": "idea", "proposal": "method",
                           "experiment_plan": "proposal", "result_assessment": "experiment_plan",
                           "study_synthesis": "proposal"}[request.kind]
        allowed_parent_kinds = {"idea": set(), "method": {"idea"}, "proposal": {"idea", "method"},
                                "experiment_plan": {"proposal"}, "result_assessment": {"experiment_plan"},
                                "study_synthesis": {"proposal", "result_assessment"}}[request.kind]
        if any(d["kind"] not in allowed_parent_kinds for d in dependencies) or any(
                sum(d["kind"] == kind for d in dependencies) > 1 for kind in allowed_parent_kinds
                if not (request.kind == "study_synthesis" and kind == "result_assessment")):
            raise FrameworkError("dependency_mismatch", "Stage parents must form one exact forward research chain")
        parents = [d for d in dependencies if d["kind"] == expected_parent]
        if expected_parent and len(parents) != 1:
            raise FrameworkError("dependency_missing", f"{request.kind} needs exactly one {expected_parent} version")
        if request.kind == "idea" and dependencies:
            raise FrameworkError("invalid_dependency", "Idea ancestry belongs in revision lineage, not stage parents")
        if request.kind == "method":
            from .design_oversight import require_contrast
            require_contrast(self, parents[0]["version_id"])
        if expected_parent:
            parent_eligibility = self.eligibility(parents[0]["version_id"])
            if parent_eligibility.get('novelty_status') == 'duplicate':
                raise FrameworkError('duplicate_contribution', 'Revise the cited duplicate before advancing')
            if parent_eligibility["qualification"] != "eligible" and not closing_authority:
                raise FrameworkError("parent_ineligible", "Parent has not qualified for this stage")
            for item in parent_eligibility["carried_limits"]:
                if item["requirement_id"] in requirements and requirements[item["requirement_id"]] != item:
                    raise FrameworkError("requirement_conflict", "An independently reviewed limit cannot be replaced")
                requirements[item["requirement_id"]] = item
        if request.kind == "proposal":
            method = self.get_version(parents[0]["version_id"])
            method_ideas = {d["version_id"] for d in method["dependencies"] if d["kind"] == "idea"}
            if any(d["kind"] == "idea" and d["version_id"] not in method_ideas for d in dependencies):
                raise FrameworkError("dependency_mismatch", "Proposal and method refer to different idea versions")
        for item in request.requirements:
            value = item.model_dump(mode="json")
            if item.requirement_id in requirements and requirements[item.requirement_id] != value:
                raise FrameworkError("requirement_conflict", "An existing requirement cannot be silently rewritten")
            if (item.delivery_deadline and item.requirement_id not in requirements
                    and item.required_by != TRANSITIONS[request.kind]):
                raise FrameworkError("delivery_deadline_invalid", "A new output delivery requirement must be reviewed at the current artifact gate")
            requirements[item.requirement_id] = value
        materials = []
        if request.kind in {"experiment_plan", "result_assessment", "study_synthesis"}:
            from ..experiments.science import validate_version
            materials.extend(validate_version(self, request.kind, payload, dependencies))
        if request.kind == "idea":
            materials.append(self._material("gap", payload["gap_id"]))
            for identity in payload.get("mechanism_ids", []):
                materials.append(self._material("mechanism", identity))
        evidence = [self._evidence(identity) for identity in sorted(evidence_ids)]
        validate_epistemic_tags(
            request.kind,
            payload,
            admitted_evidence_ids={item["evidence_id"] for item in evidence},
            observed_result_ids=(
                set(payload.get("result_ids", [])) | set(payload.get("exposed_result_ids", []))
            ) if request.kind not in PROSPECTIVE_STAGES else frozenset(),
            is_reopen_draft=bool(request.expected_head and request.finding_ids),
        )
        research_rounds.require_source_scope(self.conn, evidence, materials)
        requirements_list = [requirements[k] for k in sorted(requirements)]
        if request.kind == 'experiment_plan' and payload.get('design_contract') in {'plan-design/v1','plan-design/v2'}:
            from .obligations import plan_requirements
            plan_requirements({'payload': payload, 'requirements': requirements_list})
        content = {"kind": request.kind, "payload": payload, "dependencies": dependencies,
                   "evidence": evidence, "materials": materials, "requirements": requirements_list,
                   "topic_contract_version": contract["version_id"], "canonicalization_version": CANONICALIZATION_VERSION}
        content.update(core_binding)
        content_hash = digest(content)
        if previous is None:
            duplicate = self._row("SELECT version_id FROM research_versions WHERE content_hash=? AND artifact_id<>? LIMIT 1",
                                  (content_hash, request.artifact_id))
            if duplicate:
                raise FrameworkError("duplicate_scientific_content", "Reuse the existing candidate lineage: " + duplicate["version_id"])
        return previous, content

    def _write_version(self, request, command, context, *, command_kind="version"):
        """Append one version inside the caller's already-open atomic command."""
        replay = self._replay(request.idempotency_key, command)
        if replay is not None:
            return replay
        previous, content = self._prepare_version(request)
        payload, dependencies = content["payload"], content["dependencies"]
        evidence, materials = content["evidence"], content["materials"]
        requirements_list = content["requirements"]
        evidence_ids = {item["evidence_id"] for item in evidence}
        content_hash = digest(content)
        job, owned = self._job(context, "research_version", "p3" if request.kind == "proposal" else "p2", command)
        if previous and previous["content_hash"] == content_hash:
            result = {**previous, "command_job_id": job, "unchanged": True}
        else:
            number = previous["revision_number"] + 1 if previous else 1
            identity = "rv-" + digest([request.artifact_id, number, content_hash])
            lineage = previous["lineage_id"] if previous else request.artifact_id
            provenance = {"execution_context": context.model_dump(mode="json"), "reason": request.reason,
                          "finding_ids": list(request.finding_ids), "changed_locations": list(request.changed_locations)}
            if not content.get("evidence_search_policy"):
                search_policy = None
                if has_table(self.conn, "research_commands"):
                    for cmd in self.conn.execute(
                        "SELECT result_json FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC"
                    ):
                        try:
                            val = json.loads(cmd["result_json"] or "{}").get("evidence_search_policy")
                            if val:
                                search_policy = val
                                break
                        except (ValueError, TypeError):
                            continue
                if not search_policy and has_table(self.conn, "policy_science_mandates"):
                    from ..experiments.responsibility import read_mandate
                    search_policy = (read_mandate(self.conn) or {}).get("evidence_search_policy")
                if search_policy in {"topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"}:
                    provenance["evidence_search_policy"] = search_policy
            for field in ("round_id", "core_set_id", "core_assessment_ids", "evidence_search_policy"):
                if content.get(field):
                    provenance[field] = content[field]
            from ..policy.tree_store import draft_authority
            closing_authority = draft_authority(self.conn, request.kind, request.dependency_version_ids, execution_id=context.execution_id)
            if closing_authority:
                provenance['plan_completion'] = {'protocol':closing_authority['protocol'], 'trigger':closing_authority['trigger'],
                    'draft_dependencies':list(request.dependency_version_ids), 'scientific_acceptance':False}
            provenance["revision"] = RevisionRecord(
                original_ids=(request.expected_head,) if request.expected_head else (),
                finding_keys=request.finding_ids, changed_locations=request.changed_locations,
                new_evidence_ids=tuple(sorted(evidence_ids - {e["evidence_id"] for e in (previous or {}).get("evidence", [])})),
                expected_resolution=request.reason).model_dump(mode="json")
            self.conn.execute("INSERT INTO research_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (identity, request.artifact_id, request.kind, number, request.expected_head, lineage, content_hash,
                 CANONICALIZATION_VERSION, content["topic_contract_version"], canonical(payload), canonical(dependencies),
                 canonical(evidence), canonical(materials), canonical(requirements_list), canonical(provenance), job, now()))
            self.conn.execute("INSERT INTO research_heads VALUES(?,?) ON CONFLICT(artifact_id) DO UPDATE SET version_id=excluded.version_id",
                              (request.artifact_id, identity))
            self._event("research_version_created", identity, {"artifact_id": request.artifact_id, "parent": request.expected_head, "job_id": job})
            result = self.get_version(identity)
        self._finish(job, owned, {"version_id": result["version_id"]})
        self._receipt(request.idempotency_key, command, command_kind, job, result)
        return result

    def _version_issues(self, version, visited=None):
        visited = set() if visited is None else set(visited)
        identity = version["version_id"]
        if identity in visited:
            return [{"code": "dependency_cycle", "target": identity}]
        visited.add(identity)
        issues = []
        if (self.head(version["artifact_id"]) or {}).get("version_id") != identity:
            issues.append({"code": "version_superseded", "target": identity})
        if (self.current_contract() or {}).get("version_id") != version["topic_contract_version"]:
            issues.append({"code": "contract_superseded", "target": identity})
        for item in version["evidence"]:
            try:
                if self._evidence(item["evidence_id"])["content_hash"] != item["content_hash"]:
                    issues.append({"code": "evidence_changed", "target": item["evidence_id"]})
            except FrameworkError as exc:
                issues.append({"code": exc.code, "target": item["evidence_id"]})
        for item in version["materials"]:
            try:
                if self._material(item["kind"], item["id"])["content_hash"] != item["content_hash"]:
                    issues.append({"code": "material_changed", "target": item["id"]})
            except FrameworkError as exc:
                issues.append({"code": exc.code, "target": item["id"]})
        for dep in version["dependencies"]:
            parent = self.get_version(dep["version_id"])
            if not parent or parent["content_hash"] != dep["content_hash"]:
                issues.append({"code": "dependency_missing", "target": dep["version_id"]})
            else:
                issues.extend(self._version_issues(parent, visited))
        return issues

    def _review_packet_body(self, version_id, *, policy_version=None, dynamic=True):
        version = self.get_version(version_id)
        if not version:
            raise FrameworkError("version_not_found", "No R1 version exists for this target")
        contract = self._contract(version["topic_contract_version"])
        topic = contract["payload"]
        required = (version["payload"]["rq_ids"] if version["kind"] in {"experiment_plan", "result_assessment"}
                    else topic["required_rq_ids_by_stage"].get(version["kind"], topic["required_rq_ids_by_stage"]["proposal"]))
        required_validation = topic.get("required_validation_ids_by_stage", {}).get(version["kind"], [])
        from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL
        claim_bound = topic.get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL
        criteria = ["grounding", "alignment", "constraints", "consistency", EXTRA_CRITERIA[version["kind"]]]
        from .design_oversight import is_exploratory, NOVELTY_CRITERION, protocol
        if is_exploratory(protocol(self.conn)) and version['kind'] in {'method', 'experiment_plan'}:
            criteria.append(NOVELTY_CRITERION)
        criteria.extend("rq:" + identity for identity in required)
        criteria.extend("validation:" + identity for identity in required_validation)
        order = list(TRANSITIONS.values())
        current = order.index(TRANSITIONS[version["kind"]])
        due = [r for r in version["requirements"] if order.index(r["required_by"]) <= current]
        future = [r for r in version["requirements"] if r not in due]
        plan_design = version['kind'] == 'experiment_plan' and version['payload'].get('design_contract') in {'plan-design/v1','plan-design/v2'}
        readiness, unclassified, interpretations = [], [], []
        if plan_design:
            from .obligations import plan_requirements
            projected = plan_requirements(version, due)
            due = projected['design_requirements']
            readiness = projected['readiness_requirements']
            unclassified = projected['unclassified_requirements']
            interpretations = projected['interpretations']
        criteria.extend("requirement:" + r["requirement_id"] for r in due)
        allowed = set(topic["scope_rq_ids"])
        result = {"target": {key: version[key] for key in ("version_id", "artifact_id", "kind", "content_hash", "dependencies")} | {
                    "payload": _filter_artifact(version["payload"], allowed)},
                "topic": {"version_id": contract["version_id"], "content_hash": contract["content_hash"],
                          "topic": topic["topic"], "problem_scope": topic.get("problem_scope"),
                          "scope_rq_ids": topic["scope_rq_ids"], "required_rq_ids": required,
                          "required_validation_ids": required_validation,
                          "validation_requirements": [] if claim_bound else topic.get("validation_requirements", []),
                          "optional_extensions": [] if claim_bound else topic.get("optional_extensions", []),
                          "questions": [q for q in topic["questions"] if q["rq_id"] in allowed],
                          **project_constraints(topic, version["kind"])},
                "evidence": version["evidence"],
                "materials": [{**m, "payload": _filter_artifact(m["payload"], allowed)} for m in version["materials"]],
                "upstream": [{"version_id": d["version_id"], "kind": d["kind"], "content_hash": d["content_hash"],
                              "payload": _filter_artifact(self.get_version(d["version_id"])["payload"], allowed)} for d in version["dependencies"]],
                "required_criteria": criteria, "requirements": due, "carried_limits": future,
                **({'review_purpose': 'plan_design/v1', 'readiness_requirements': readiness,
                    'unclassified_requirements': unclassified, 'requirement_interpretations': interpretations} if plan_design else {}),
                **({'review_routing_protocol': 'plan-repair-routing/v1'}
                   if version['kind'] == 'experiment_plan' else {}),
                **({'review_routing_protocol': routing_protocol(self.conn)}
                   if design_oversight_enabled(self.conn)
                   and (version['kind'] in {'idea', 'method', 'proposal'}
                        or routing_protocol(self.conn) in {'design-repair-routing/v2', 'design-repair-routing/v3', 'design-repair-routing/v4'}) else {})}
        if version['kind']=='experiment_plan' and version['payload'].get('design_contract')=='plan-design/v2':
            from .review_changes import review_context
            result['change_context'] = review_context(version, self.get_version(version['parent_version_id']) if version.get('parent_version_id') else None, allowed)
            legacy = result['target']['payload'].pop('requirement_interpretations', [])
            if legacy:
                result['historical_interpretation_refs'] = [{'version_id':version_id,
                    'field':'requirement_interpretations','content_sha256':digest(legacy),
                    'authority':'historical_author_paraphrase','detail_ref':{'action':'inspect','target':version_id}}]
            if version.get('source_payload'):
                from ..experiments.definition_refs import definition_sources
                result['definition_sources'] = definition_sources(version['source_payload'])
        from ..policy.research_rounds import version_round
        if version_round(version):
            result["round_id"] = version_round(version)
            if version["provenance"].get("core_set_id"):
                result["core_set_id"] = version["provenance"]["core_set_id"]
            if version["provenance"].get("core_assessment_ids"):
                result["core_assessment_ids"] = version["provenance"]["core_assessment_ids"]
        from .rubrics import (packet as rubric_packet, PREFIX, criteria_for, active as active_rubrics,
                             INTEGRITY_PROTOCOLS, RECOVERY_PROTOCOLS, PREFLIGHT_PROTOCOLS)
        active_rubric_proto = (active_rubrics(self.conn) or {}).get('protocol')
        calibration = active_rubric_proto in RECOVERY_PROTOCOLS
        if active_rubric_proto in INTEGRITY_PROTOCOLS:
            from .review_ancestry import requirement_ancestors
            ancestors, unprojected = requirement_ancestors(version, self.get_version,
                include_definitions=calibration and version['kind'] in {'proposal','experiment_plan'})
            result['upstream'].extend({
                'version_id': parent['version_id'], 'kind': parent['kind'],
                'content_hash': parent['content_hash'],
                'payload': _filter_artifact(parent['payload'], allowed)} for parent in ancestors)
            result['requirement_owner_context'] = {
                'protocol': 'exact-requirement-ancestors/v1',
                'added_owner_ids': [parent['version_id'] for parent in ancestors],
                'unprojected_owner_ids': unprojected}
            if calibration:
                owners = {r.get('responsible_version') for r in version['requirements']}
                result['requirement_owner_context']['added_owner_ids'] = [v['version_id'] for v in ancestors if v['version_id'] in owners]
                from .design_comparison import projection as comparison
                result['design_comparison'] = comparison(result['target'], result['upstream'], allowed)
        rubric = rubric_packet(self.conn, version['kind'], result['target'], result['upstream'])
        if rubric:
            result['canonical_rubrics'] = rubric
            result['required_criteria'] = criteria_for(result, result['required_criteria'])
            result['required_criteria'].extend(PREFIX + key for key in rubric['criterion_ids'])
        if active_rubric_proto in PREFLIGHT_PROTOCOLS:
            from .preflight import audit_review_packet
            result['preflight_audit'] = audit_review_packet(result)
        selected = stage_policy(version["kind"], policy_version or active_policy(self.conn))
        if is_light(selected["policy_version"]):
            result["review_policy_version"] = selected["policy_version"]
            if dynamic:
                from .references import with_review_catalog
                result = with_review_catalog(result)
        return result

    def _matching_review_bundles(self, version_id, intrinsic_packet, *, policy_version=None):
        """Newest completed intrinsic match first, then newest recoverable match."""
        from .reviews import get_bundle, evaluate_bundle
        if not has_table(self.conn, "research_review_bundles"):
            return []
        kind = intrinsic_packet["target"]["kind"]
        effective_policy = stage_policy(kind, policy_version or active_policy(self.conn))["policy_version"]
        live = _intrinsic_review_projection(intrinsic_packet)
        candidates = []
        for saved in self.conn.execute(
                "SELECT bundle_id FROM research_review_bundles "
                "WHERE json_extract(binding_json,'$.version_id')=? ORDER BY rowid DESC",
                (version_id,)):
            bundle = get_bundle(self.conn, saved["bundle_id"])
            if not bundle:
                continue
            binding = bundle["binding"]
            if (binding.get("version_id") != version_id
                    or binding.get("content_hash") != intrinsic_packet["target"]["content_hash"]
                    or binding.get("topic_contract_version") != intrinsic_packet["topic"]["version_id"]
                    or binding.get("policy_version") != effective_policy
                    or binding.get("round_id") != intrinsic_packet.get("round_id")):
                continue
            if _intrinsic_review_projection(bundle["packet"]) != live:
                continue
            candidates.append(bundle)
        completed = [bundle for bundle in candidates
                     if evaluate_bundle(self.conn, bundle["bundle_id"]).get("review_completed")]
        return completed + [bundle for bundle in candidates if bundle not in completed]

    def _post_review_evidence(self, version, bundle):
        """Evidence admitted after this Review completed and outside the version."""
        if not has_table(self.conn, "evidence"):
            return []
        boundary = max((attempt.get("finished_at") or "" for attempt in bundle.get("attempts", [])), default="")
        boundary = boundary or bundle.get("created_at")
        if not boundary:
            return []
        referenced = {item["evidence_id"] for item in version.get("evidence", [])}
        found = []
        for saved in self.conn.execute(
                "SELECT evidence_id FROM evidence WHERE created_at>? ORDER BY created_at,rowid",
                (boundary,)):
            identity = saved["evidence_id"]
            if identity in referenced:
                continue
            if not research_rounds.allows_evidence(self.conn, identity):
                continue
            found.append(identity)
        return found

    @memoized_read
    @research_rounds.version_scope
    def review_packet(self, version_id, *, policy_version=None):
        intrinsic = self._review_packet_body(version_id, policy_version=policy_version, dynamic=False)
        matches = self._matching_review_bundles(version_id, intrinsic, policy_version=policy_version)
        if matches:
            # Reuse the exact frozen packet of the bound Review. This keeps
            # packet_hash/review_binding stable across later evidence searches.
            return matches[0]["packet"]
        return self._review_packet_body(version_id, policy_version=policy_version, dynamic=True)

    @memoized_read
    @research_rounds.version_scope
    def review_binding(self, version_id, *, policy_version=None):
        packet = self.review_packet(version_id, policy_version=policy_version)
        version = stage_policy(packet["target"]["kind"], policy_version or active_policy(self.conn))["policy_version"]
        return {"version_id": version_id, "content_hash": packet["target"]["content_hash"],
                "topic_contract_version": packet["topic"]["version_id"], "packet_hash": digest(packet), "policy_version": version,
                **({key: packet[key] for key in ("round_id", "core_set_id", "core_assessment_ids") if key in packet} if packet.get("round_id") else {})}

    def review_policy(self, version_id, *, reviewers, arbiter=None,
                      author_model_family=None, require_cross_family=None,
                      panel_resilience=None, panel_role_protocol=None,
                      standby_reviewers=None):
        packet = self.review_packet(version_id)
        version = self.get_version(version_id)
        strategy = stage_policy(version["kind"], active_policy(self.conn))
        if author_model_family is None:
            author_model_family = ((version.get("provenance") or {}).get("author_profile") or {}).get("model_family")
        if require_cross_family is not None and not bool(require_cross_family):
            raise FrameworkError("review_independence", "Cross-family review cannot be disabled")
        require_cross_family = True
        live_ws = self._workspace_live()
        pool = list(reviewers or [])
        if is_light(strategy["policy_version"]):
            reviewers = select_reviewers(
                pool, strategy["required_reviewers"],
                author_family=author_model_family,
                require_cross_family=bool(require_cross_family),
                live=live_ws,
            )
            arbiter = None
        else:
            reviewers = select_reviewers(
                pool, strategy["required_reviewers"],
                author_family=author_model_family,
                require_cross_family=bool(require_cross_family),
                live=live_ws,
            )
        return {"required_criteria": packet["required_criteria"], "reviewers": reviewers, "arbiter": arbiter,
                "author_id": version["provenance"]["execution_context"]["actor"],
                "carried_limits": packet["carried_limits"], "policy_version": strategy["policy_version"],
                **({"author_model_family": author_model_family} if author_model_family else {}),
                **({"require_cross_family": True} if require_cross_family else {}),
                **({'review_purpose': packet['review_purpose']} if packet.get('review_purpose') else {}),
                **({'review_change_protocol':packet['change_context']['protocol']} if packet.get('change_context') else {}),
                **({'review_routing_protocol':packet['review_routing_protocol']} if packet.get('review_routing_protocol') else {}),
                **({'candidate_evidence_protocol':packet['candidate_evidence']['protocol']} if packet.get('candidate_evidence') else {}),
                **({'rubric_protocol':packet['canonical_rubrics']['protocol']} if packet.get('canonical_rubrics') else {}),
                **({"required_reviewers": strategy["required_reviewers"], "auto_arbitrate": False} if is_light(strategy["policy_version"]) else {}),
                **({"review_output_protocol": "review-delivery/v1"} if packet.get("review_output_requirements") else {}),
                **({"panel_resilience": panel_resilience} if panel_resilience else {}),
                **({"panel_role_protocol": panel_role_protocol} if panel_role_protocol else {}),
                **({"standby_reviewers": list(standby_reviewers)} if standby_reviewers else {})}

    def _workspace_live(self):
        mode = self.conn.execute("SELECT value FROM meta WHERE key='research_mode'").fetchone() if has_table(self.conn, "meta") else None
        if mode and mode[0] == "live":
            return True
        if has_table(self.conn, "meta") and self._row("SELECT 1 FROM meta WHERE key IN ('p2_mode','p3_mode') AND value='live'"):
            return True
        return bool(has_table(self.conn, "papers") and self._row("SELECT 1 FROM papers WHERE mode='live' LIMIT 1"))

    def prepare_review(self, request, policy):
        self._require_schema()
        request = request if isinstance(request, ReviewRequest) else ReviewRequest.model_validate(request)
        context = self._context(request.execution_context)
        if request.mode == "fake" and self._workspace_live():
            raise FrameworkError("mode_mismatch", "Fake assessments cannot qualify a live research workspace")
        if request.mode == "live" and request.budget_microusd <= 0:
            raise FrameworkError("budget_required", "A live review requires an explicit positive budget")
        from .reviews import create_bundle, get_bundle
        command = {"request": request.model_dump(mode="json"), "policy": policy}
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            replay = self._replay(request.idempotency_key, command)
            if replay is not None:
                return get_bundle(self.conn, replay["bundle_id"])
            version = self.get_version(request.version_id)
            if not version or (self.head(version["artifact_id"]) or {}).get("version_id") != request.expected_head or request.expected_head != request.version_id:
                raise FrameworkError("stale_snapshot", "Review target is no longer the expected head")
            if (self.current_contract() or {}).get("version_id") != request.expected_topic_contract_version:
                raise FrameworkError("stale_snapshot", "Research contract changed")
            if not research_rounds.belongs(self.conn, version):
                raise FrameworkError("research_round_inactive", "Historical versions cannot start a new Review in the active round")
            research_rounds.require_source_scope(self.conn, version["evidence"], version["materials"])
            issues = self._version_issues(version)
            if issues:
                raise FrameworkError("dependency_stale", canonical(issues))
            if not version["evidence"]:
                raise FrameworkError("evidence_missing", "No admitted scientific motivation was supplied")
            expected_policy = self.review_policy(
                request.version_id,
                reviewers=policy.get("reviewers", []),
                arbiter=policy.get("arbiter"),
                author_model_family=policy.get("author_model_family"),
                require_cross_family=policy.get("require_cross_family"),
                panel_resilience=policy.get("panel_resilience"),
                panel_role_protocol=policy.get("panel_role_protocol"),
                standby_reviewers=policy.get("standby_reviewers"),
            )
            if is_light(expected_policy["policy_version"]):
                from .policy_transition import pending_original
                original = pending_original(self, version)
                if original:
                    raise FrameworkError("review_recovery_required", "Reuse the original paid review and policy assessment receipt: " + original["bundle_id"])
            for key in ("required_criteria", "author_id", "carried_limits", "policy_version", "review_purpose",
                        "rubric_protocol", "author_model_family", "require_cross_family",
                        "panel_resilience", "panel_role_protocol", "standby_reviewers"):
                if key in policy and policy[key] != expected_policy.get(key):
                    raise FrameworkError("review_policy_mismatch", f"Caller changed required {key}")
            frozen = {**expected_policy, "mode": request.mode, "budget_microusd": request.budget_microusd,
                      "execution_context": context.model_dump(mode="json")}
            bundle_id = create_bundle(self.conn, binding=self.review_binding(request.version_id),
                                      packet=self.review_packet(request.version_id), stage=version["kind"], policy=frozen)
            result = get_bundle(self.conn, bundle_id)
            self._receipt(request.idempotency_key, command, "review", result["job_id"], {"bundle_id": bundle_id})
            return result

    @memoized_read
    @research_rounds.version_scope
    def eligibility(self, version_id, transition=None):
        version = self.get_version(version_id)
        result = {"target_version": version_id, "transition": transition, "qualification": "legacy_unbound",
                  "binding_fingerprint": None, "review_bundle_id": None, "blocking_reasons": [],
                  "open_requirements": [], "carried_limits": [], "required_actions": []}
        if not version:
            result["blocking_reasons"] = [{"code": "version_not_bound"}]
            result["required_actions"] = ["freeze_version", "request_review"]
            return result
        strategy = stage_policy(version["kind"], active_policy(self.conn))
        result.update(review_policy_version=strategy["policy_version"],
                      required_reviewers=strategy["required_reviewers"], completed_reviewers=0,
                      required_reviewer_count=strategy["required_reviewers"], completed_reviewer_count=0,
                      review_completed=False, advisory_findings=[], requirement_applicability=[])
        expected = TRANSITIONS[version["kind"]]
        result["transition"] = expected
        order = list(TRANSITIONS.values())
        due = [r for r in version['requirements'] if order.index(r['required_by']) <= order.index(expected)]
        if version['kind'] == 'experiment_plan' and version['payload'].get('design_contract') in {'plan-design/v1','plan-design/v2'}:
            from .obligations import plan_requirements
            due = plan_requirements(version, due)['design_requirements']
        delivery_due = [r['requirement_id'] for r in due if r.get('delivery_deadline')]
        result["open_requirements"] = delivery_due
        if transition and transition != expected:
            raise FrameworkError("invalid_transition", "Transition does not match the target kind")
        issues = self._version_issues(version)
        if issues:
            result.update(qualification="stale", blocking_reasons=issues, required_actions=["revise_dependencies"])
            return result
        from .reviews import evaluate_bundle
        intrinsic = self._review_packet_body(version_id, dynamic=False)
        matches = self._matching_review_bundles(version_id, intrinsic)
        if not version["evidence"]:
            result.update(qualification="undetermined", blocking_reasons=[{"code": "evidence_missing"}], required_actions=["supply_evidence"])
            return result
        for dep in version["dependencies"]:
            parent = self.eligibility(dep["version_id"])
            if parent["qualification"] != "eligible":
                result.update(qualification="stale", blocking_reasons=[{"code": "parent_ineligible", "target": dep["version_id"]}], required_actions=["review_parent"])
                # Restricted final delivery can receive an independent diagnostic
                # Review without making an unqualified ancestor scientifically valid.
                from ..policy.tree_store import final_review_required, closing
                if version['kind'] == 'experiment_plan' and closing(self.conn) and final_review_required(self.conn) and matches:
                    assessment = evaluate_bundle(self.conn, matches[0]['bundle_id'])
                    result.update(review_bundle_id=matches[0]['bundle_id'],
                        review_completed=assessment.get('review_completed', False),
                        completed_reviewers=assessment.get('completed_reviewers', 0),
                        completed_reviewer_count=assessment.get('completed_reviewers', 0),
                        review_ids=assessment.get('review_ids', []))
                return result
            inherited = {item["requirement_id"]: item for item in version["requirements"]}
            if any(inherited.get(item["requirement_id"]) != item for item in parent["carried_limits"]):
                result.update(qualification="stale", blocking_reasons=[{"code": "inherited_requirements_changed", "target": dep["version_id"]}],
                              required_actions=["revise_requirements"])
                return result
        if not has_table(self.conn, "research_review_bundles"):
            result.update(qualification="undetermined", blocking_reasons=[{"code": "reviews_missing"}], required_actions=["request_review"])
            return result
        binding = self.review_binding(version_id)
        # Completed intrinsic matches stay valid even when a newer pending
        # Review exists; recoverable matches remain available for recovery.
        reassessment = self._compatible_review_assessment(version, binding) if is_light(strategy["policy_version"]) else None
        if not matches and reassessment:
            return self._qualify_assessment(result, reassessment["bundle"], reassessment["assessment"], delivery_due,
                                          reassessment.get("receipt"))
        if not matches and is_light(strategy["policy_version"]):
            from .policy_transition import pending_original
            original = pending_original(self, version)
            if original:
                result.update(qualification="undetermined", review_bundle_id=original["bundle_id"],
                    binding_fingerprint=original["binding_sha256"],
                    blocking_reasons=[{"code": "review_recovery_required"}],
                    required_actions=["recover_original_review", "apply_review_policy_assessment"])
                return result
        if not matches:
            result.update(qualification="undetermined", blocking_reasons=[{"code": "reviews_missing"}], required_actions=["request_review"])
            return result
        bundle = matches[0]
        if self._workspace_live() and bundle["policy"].get("mode") != "live":
            result.update(qualification="undetermined", blocking_reasons=[{"code": "mode_mismatch"}],
                          required_actions=["request_live_review"])
            return result
        assessment = evaluate_bundle(self.conn, bundle["bundle_id"])
        result = self._qualify_assessment(result, bundle, assessment, delivery_due)
        from .design_oversight import is_exploratory, novelty_review, protocol
        if is_exploratory(protocol(self.conn)) and version['kind'] in {'method', 'experiment_plan'}:
            result['novelty_status'] = novelty_review(assessment)
        if result.get("review_completed"):
            evidence_ids = self._post_review_evidence(version, bundle)
            if evidence_ids:
                result["advisory_findings"].append({
                    "code": "post_review_evidence_available", "status": "advisory",
                    "blocking": False, "evidence_ids": evidence_ids})
        return result

    def _qualify_assessment(self, result, bundle, assessment, delivery_due, receipt=None):
        open_delivery = [identity for identity in delivery_due
                         if assessment.get("items", {}).get("requirement:" + identity, {}).get("passed") is not True]
        status = assessment["status"]
        qualification = "eligible" if status == "pass" else ("undetermined" if status in {"pending", "unavailable", "insufficient"} else "ineligible")
        result.update(qualification=qualification, review_bundle_id=bundle["bundle_id"],
                      binding_fingerprint=bundle["binding_sha256"],
                      blocking_reasons=assessment.get("blocking_reasons", assessment.get("blockers", [])),
                      open_requirements=list(dict.fromkeys([*assessment.get("open_requirements", []), *open_delivery])),
                      carried_limits=assessment.get("carried_limits", []),
                      required_actions=[] if qualification == "eligible" else ["supply_evidence" if status == "insufficient" else "revise_or_resolve_review"],
                      review_ids=assessment.get("review_ids", []), mode=bundle["policy"].get("mode"),
                      review_completed=assessment.get("review_completed", False),
                      completed_reviewers=assessment.get("completed_reviewers", 0),
                      completed_reviewer_count=assessment.get("completed_reviewers", 0),
                      advisory_findings=[*result.get("advisory_findings", []), *assessment.get("advisory_findings", [])],
                      requirement_applicability=[{"criterion": key, "blocking": item.get("blocking", not item["passed"]),
                           "status": "satisfied" if item["passed"] else "open"}
                           for key, item in assessment.get("items", {}).items() if key.startswith(("requirement:", "review_output:"))])
        if assessment.get("panel_degradation"):
            result["panel_degradation"] = assessment["panel_degradation"]
        if assessment.get("panel_resilience"):
            result["panel_resilience"] = assessment["panel_resilience"]
        if receipt:
            result["policy_assessment_receipt"] = receipt
            result["binding_fingerprint"] = digest({"source_binding": bundle["binding_sha256"],
                "review_policy_version": result["review_policy_version"], "assessment": receipt["assessment_hash"]})
        return result

    def recovery_target(self, bundle_id, expected_binding_fingerprint):
        from .reviews import get_bundle
        bundle = get_bundle(self.conn, bundle_id)
        if bundle is None:
            raise FrameworkError("review_bundle_missing", "Recovery requires an existing frozen bundle")
        if bundle["binding_sha256"] != expected_binding_fingerprint:
            raise FrameworkError("stale_snapshot", "Review binding differs from the requested recovery")
        return bundle

    def review_policy_preview(self, policy_version=LIGHT_POLICY, *, author_review_routing=None, rubric_policy=None):
        from .policy_transition import preview
        return preview(self, policy_version, author_review_routing=author_review_routing, rubric_policy=rubric_policy)

    def apply_review_policy(self, preview, *, idempotency_key, execution_context):
        from .policy_transition import apply
        return apply(self, preview, idempotency_key=idempotency_key, execution_context=execution_context)

    def _compatible_review_assessment(self, version, binding):
        from .policy_transition import compatible_assessment
        return compatible_assessment(self, version, binding)

    def current_selection(self):
        if not has_table(self.conn, "research_selection"):
            return None
        from ..policy import research_rounds
        active, selected = research_rounds.active_id(self.conn), research_rounds.scope_id(self.conn)
        if active is not None and selected != active:
            following = next((r for r in research_rounds.list_rounds(self.conn) if r.get('previous_round_id') == selected), None)
            if following:
                return following.get('previous_selection')
        value = self._row("SELECT selection_revision,version_id,decision_id FROM research_selection WHERE singleton=1")
        return value if value is None or active is None or research_rounds.version_round(self.get_version(value["version_id"])) == selected else None

    def selection_revision(self):
        values = []
        for table in ("research_promotions", "research_rollbacks"):
            if has_table(self.conn, table):
                values.append(self.conn.execute(f"SELECT COALESCE(MAX(selection_revision),0) FROM {table}").fetchone()[0])
        return max(values, default=0)

    def preview_rollback(self, request):
        from .rollback import preview
        return preview(self, request)

    def apply_rollback(self, request):
        from .rollback import apply
        return apply(self, request)

    def restore_version(self, request):
        from .rollback import restore_version
        return restore_version(self, request)

    def preview_restore(self, request):
        from .rollback import preview_restore
        owns = not self.conn.in_transaction
        if owns:
            self.conn.execute("BEGIN")
        try:
            return preview_restore(self, request)
        finally:
            if owns:
                self.conn.rollback()

    def promote(self, request):
        self._require_schema()
        request = request if isinstance(request, PromotionRequest) else PromotionRequest.model_validate(request)
        command = request.model_dump(mode="json")
        context = self._context(request.execution_context)
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            replay = self._replay(request.idempotency_key, command)
            if replay is not None:
                return replay
            version = self.get_version(request.candidate_version_id)
            if not version or version["kind"] != "idea":
                raise FrameworkError("invalid_promotion", "Only an R1 idea version can be selected for method design")
            if request.expected_candidate_head != version["version_id"] or (self.head(version["artifact_id"]) or {}).get("version_id") != version["version_id"]:
                raise FrameworkError("stale_snapshot", "Candidate changed after the selection was proposed")
            if (self.current_contract() or {}).get("version_id") != request.expected_topic_contract_version:
                raise FrameworkError("stale_snapshot", "Research contract changed")
            if not research_rounds.belongs(self.conn, version):
                raise FrameworkError("research_round_inactive", "Historical candidates cannot be selected in the active round")
            previous = self.current_selection()
            if self.selection_revision() != request.expected_selection_revision:
                raise FrameworkError("stale_snapshot", "Another selection has already committed")
            eligibility = self.eligibility(version["version_id"])
            if eligibility["qualification"] != "eligible":
                raise FrameworkError("candidate_ineligible", canonical(eligibility))
            from .design_oversight import is_exploratory, protocol, require_contrast
            if is_exploratory(protocol(self.conn)):
                require_contrast(self, version["version_id"])
            if eligibility["review_bundle_id"] != request.review_bundle_id or eligibility["binding_fingerprint"] != request.binding_fingerprint:
                raise FrameworkError("stale_snapshot", "The qualifying review bundle changed")
            for identity in request.comparison_refs:
                if not self.get_version(identity):
                    raise FrameworkError("comparison_missing", "Comparison must reference actual frozen versions")
            job, owned = self._job(context, "research_promotion", "p2", command)
            decision_id = "dec-" + uuid.uuid4().hex
            revision = request.expected_selection_revision + 1
            receipt = {"decision_id": decision_id, "job_id": job, "version_id": version["version_id"],
                       "artifact_id": version["artifact_id"], "selection_revision": revision,
                       "previous_selection": previous, "qualification": eligibility,
                       "comparison_refs": list(request.comparison_refs), "reason": request.reason,
                       "execution_context": context.model_dump(mode="json")}
            if has_table(self.conn, "decisions"):
                self.conn.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                                  (decision_id, "research", request.binding_fingerprint, "promote", version["version_id"], request.reason, now()))
            self.conn.execute("INSERT INTO research_promotions VALUES(?,?,?,?,?,?)",
                              (decision_id, version["version_id"], revision, job, canonical(receipt), now()))
            self.conn.execute("INSERT INTO research_selection VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET "
                              "selection_revision=excluded.selection_revision,version_id=excluded.version_id,decision_id=excluded.decision_id",
                              (revision, version["version_id"], decision_id))
            self._event("research_promoted", version["version_id"], receipt)
            self._finish(job, owned, receipt)
            self._receipt(request.idempotency_key, command, "promotion", job, receipt)
            return receipt

    @memoized_read
    def snapshot(self):
        """All related views share a single read transaction, with no DDL."""
        owns = not self.conn.in_transaction
        if owns:
            self.conn.execute("BEGIN")
        try:
            contract = self.current_contract()
            selected = self.current_selection()
            artifacts = []
            if has_table(self.conn, "research_versions"):
                from ..policy.research_rounds import version_predicate
                predicate, parameters = version_predicate(self.conn, "v")
                for row in self.conn.execute("SELECT h.artifact_id FROM research_heads h JOIN research_versions v ON v.version_id=h.version_id WHERE h.artifact_id<>'@contract' AND " + predicate + " ORDER BY h.artifact_id", parameters):
                    version = self.head(row[0])
                    if version:
                        artifact = {**version, "eligibility": self.eligibility(version["version_id"])}
                        if design_oversight_enabled(self.conn) and version['kind'] in {'idea','method','proposal'}:
                            from .repair_routing import current_summary
                            artifact['design_repair_routing'] = current_summary(self.conn, artifact)
                        artifacts.append(artifact)
            selection_revision = self.selection_revision()
            from .rubrics import active as active_rubrics
            rubric = active_rubrics(self.conn)
            rubric_binding = {'review_rubrics': rubric} if rubric else {}
            token = digest({"contract": (contract or {}).get("version_id"), "selection": selected,
                            "review_policy_version": active_policy(self.conn),
                            **rubric_binding,
                            "selection_revision": selection_revision,
                            "artifacts": [(a["version_id"], a["eligibility"]) for a in artifacts]})
            return {"schema_version": "research-state/v1", "snapshot_token": token,
                    **rubric_binding,
                    "review_policy_version": active_policy(self.conn),
                    "topic_contract": contract, "current_selection": selected, "selection_revision": selection_revision,
                    "artifacts": artifacts, "candidates": [a for a in artifacts if a["kind"] == "idea"],
                    "legacy_unbound": contract is None,
                    "available_actions": [{"action": "promote", "version_id": a["version_id"]}
                                          for a in artifacts if a["kind"] == "idea" and a["eligibility"]["qualification"] == "eligible"]}
        finally:
            if owns:
                self.conn.rollback()
