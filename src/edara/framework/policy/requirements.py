"""Append-only, artifact-scoped output conditions from approved Policy audits.

This binds conditions to R1 versions; it neither judges their satisfaction nor
owns a budget or rewrites any review. Read methods never initialize schema.
"""
from __future__ import annotations

import hashlib
import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.models import Requirement, TRANSITIONS
from ..research.store import require_research_job
from .models import AuditDecision


TABLE = "policy_artifact_requirements"


def initialize(conn):
    with transaction(conn):
        existing = row(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (TABLE,))
        if existing and "CHECK(kind IN ('idea','method','proposal'))" in existing["sql"]:
            # Migrate the storage constraint without changing one historical condition.
            conn.execute(f"CREATE TABLE {TABLE}_expanded (requirement_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, "
                         "kind TEXT NOT NULL, requirement_json TEXT NOT NULL, audit_job_id TEXT NOT NULL, "
                         "recorded_job_id TEXT NOT NULL, step_id TEXT NOT NULL, audit_sha256 TEXT NOT NULL, created_at TEXT NOT NULL)")
            conn.execute(f"INSERT INTO {TABLE}_expanded SELECT * FROM {TABLE}")
            conn.execute(f"DROP TABLE {TABLE}")
            conn.execute(f"ALTER TABLE {TABLE}_expanded RENAME TO {TABLE}")
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            requirement_id TEXT PRIMARY KEY,
            artifact_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            requirement_json TEXT NOT NULL,
            audit_job_id TEXT NOT NULL,
            recorded_job_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            audit_sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL)""")
        conn.execute(f"CREATE INDEX IF NOT EXISTS policy_requirements_artifact ON {TABLE}(artifact_id,kind)")
        for action in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{TABLE}_{action.lower()} BEFORE {action} ON {TABLE} "
                         "BEGIN SELECT RAISE(ABORT,'immutable audit output requirement'); END")


def verified_source(conn, *, job_id, step_id, readonly=False):
    """Prove one saved audit, including raw-to-semantic compilation in live mode."""
    if not has_table(conn, "policy_steps") or not has_table(conn, "policy_runs"):
        raise FrameworkError("audit_requirement_source_missing", "The original Policy step must exist")
    step = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (step_id,))
    if not step or not step.get("audit_job_id") or not step.get("audit_json"):
        raise FrameworkError("audit_requirement_source_missing", "The original Policy step has no completed audit")
    audit_job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (step["audit_job_id"],))
    recording_job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
    run = row(conn, "SELECT * FROM policy_runs WHERE policy_run_id=?", (step["policy_run_id"],))
    if (not audit_job or audit_job["phase"] != "policy_audit" or audit_job["status"] != "done"
            or not audit_job.get("result") or not recording_job or not run):
        raise FrameworkError("audit_requirement_source_invalid", "An approved, completed audit and actual recording job are required")
    if (audit_job.get("execution_id") != run.get("execution_id") or
            recording_job.get("execution_id") != run.get("execution_id")):
        raise FrameworkError("audit_requirement_source_invalid", "The audit, step and recording job must share their original execution")
    if not readonly:
        require_research_job(conn, job_id, publish=True)
    try:
        audit = AuditDecision.model_validate(json.loads(audit_job["result"])).model_dump(mode="json")
        frozen = AuditDecision.model_validate(json.loads(step["audit_json"])).model_dump(mode="json")
        decision = json.loads(step["decision_json"])
        audit_input = json.loads(audit_job["payload"])
    except (ValueError, TypeError) as error:
        raise FrameworkError("audit_requirement_source_invalid", "Saved audit input and output must be valid typed records") from error
    if (audit["verdict"] != "approve" or audit != frozen or
            audit_input.get("step_id") != step_id or
            audit_input.get("policy_run_id") != step["policy_run_id"] or
            audit_input.get("decision") != decision):
        raise FrameworkError("audit_requirement_not_approved", "The original audit must approve this exact persisted decision")
    if run["mode"] == "live":
        from ..execution.operations import OperationService
        verified = False
        consumer = "c.job_id=?"
        consumers = (audit_job["job_id"],)
        if has_table(conn, "execution_continuations"):
            consumer += " OR EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=c.call_id AND x.job_id=?)"
            consumers += (audit_job["job_id"],)
        for call in rows(conn, "SELECT c.call_id,c.job_id FROM calls c WHERE c.kind='policy_audit' AND c.provider='live' "
                "AND (" + consumer + ")", consumers):
            try:
                if audit.get("compilation"):
                    from .audit import COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER, LEGACY_COMPILER, build_audit_packet, compile_audit
                    from .model import audit_system
                    protocol = audit["compilation"].get("version")
                    if protocol not in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER, LEGACY_COMPILER}:
                        continue
                    if audit["compilation"].get("conclusion_recovery") or audit["compilation"].get("artifact_requirement_recovery"):
                        from .audit_recovery import verified_contract_audit
                        observation = audit_input.get("observation") or json.loads(step.get("observation_json") or "{}")
                        compiled = verified_contract_audit(conn, call["call_id"], decision=decision, observation=observation, job_id=audit_job["job_id"])
                        verified |= compiled is not None and compiled.model_dump(mode="json") == audit
                        continue
                    if audit_input.get("audit_protocol", protocol) != protocol:
                        continue
                    observation = audit_input.get("observation") or json.loads(step.get("observation_json") or "{}")
                    packet = build_audit_packet(decision, observation, protocol=protocol)
                    receipt = OperationService(conn).saved_result(call["call_id"], request={
                        "system": audit_system(protocol), "user": json.dumps(packet, ensure_ascii=False, sort_keys=True)})
                    if audit["compilation"].get("output_processing"):
                        from ..execution.output import processed_receipt
                        from .audit import compile_processed_audit
                        from .audit_recovery import legacy_output_contract
                        receipt = processed_receipt(conn, call["call_id"], job_id=audit_job["job_id"],
                            request={"system": audit_system(protocol), "user": json.dumps(packet, ensure_ascii=False, sort_keys=True)},
                            legacy_contract=legacy_output_contract(conn, call["call_id"]))
                        compiled = compile_processed_audit(receipt, decision, observation, protocol=protocol)
                        if call["job_id"] != audit_job["job_id"]:
                            source = audit_input.get("recovered_from_step")
                            command = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='policy_audit_recovery'",
                                          ("policy-audit-recovery:" + str(source),))
                            restored = json.loads(command["result_json"]) if command else {}
                            if (restored.get("step_id") != step_id or restored.get("execution_id") != run["execution_id"] or
                                    restored.get("processing_id") != receipt["processing_id"]):
                                continue
                    elif audit["compilation"].get("representation_recovery"):
                        from .audit import recover_empty_audit
                        from .audit_recovery import verify_processing
                        compiled = recover_empty_audit(receipt["result"], decision, observation, protocol=protocol)
                        processing_id = verify_processing(conn, receipt, compiled)
                        if call["job_id"] != audit_job["job_id"]:
                            source = audit_input.get("recovered_from_step")
                            command = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='policy_audit_recovery'",
                                          ("policy-audit-recovery:" + str(source),))
                            restored = json.loads(command["result_json"]) if command else {}
                            if (restored.get("step_id") != step_id or restored.get("execution_id") != run["execution_id"] or
                                    restored.get("processing_id") != processing_id):
                                continue
                    else:
                        if call["job_id"] != audit_job["job_id"]:
                            continue
                        compiled = compile_audit(receipt["result"], decision, observation, protocol=protocol)
                    if step.get("audit_raw_json") and json.loads(step["audit_raw_json"]) != receipt.get("raw_result", receipt["result"]):
                        continue
                else:
                    # Explicit historical machine-form audits remain decodable.
                    # No field stripping, deadline guessing or prefix-based repair.
                    receipt = OperationService(conn).saved_result(call["call_id"])
                    compiled = AuditDecision.model_validate(receipt["result"])
                verified |= compiled.model_dump(mode="json") == audit
            except (FrameworkError, ValueError, TypeError, KeyError):
                continue
        if not verified:
            raise FrameworkError("audit_requirement_receipt_missing", "Live audit requirements need a valid original operation receipt")
    return audit_job, audit, decision, audit_input


def _source(conn, *, artifact_id, kind, job_id, step_id):
    if kind not in TRANSITIONS or not artifact_id:
        raise FrameworkError("audit_requirement_target_invalid", "An exact scientific artifact and kind are required")
    audit_job, audit, decision, _ = verified_source(conn, job_id=job_id, step_id=step_id)
    if decision.get("artifact_kind") and decision["artifact_kind"] != kind:
        raise FrameworkError("audit_requirement_target_invalid", "Audit conditions cannot be moved to another artifact kind")
    if decision.get("target_version") and has_table(conn, "research_versions"):
        target = row(conn, "SELECT artifact_id,kind FROM research_versions WHERE version_id=?", (decision["target_version"],))
        if not target or target["kind"] != kind or (target["artifact_id"] != artifact_id and not (decision.get("parameters") or {}).get("fork")):
            raise FrameworkError("audit_requirement_target_invalid", "Audit conditions cannot be moved to an unrelated artifact")
    source_ref = "policy-step:" + step_id
    supplied = [*audit["output_requirements"], *audit["carried_limits"]]
    authorized = []
    transition = decision.get("transition") or TRANSITIONS[kind]
    if transition not in TRANSITIONS.values():
        raise FrameworkError("audit_requirement_target_invalid", "Offer transition is not a valid research transition")
    for index, item in enumerate(supplied):
        if item.get("target_type") in {"problem", "conclusion", "review_output"}:
            continue
        if item.get("artifact_kind") not in {None, kind}:
            raise FrameworkError("audit_requirement_target_invalid", "Compiled output kind differs from its actual artifact")
        text = item["text"]
        delivery = item.get("delivery_deadline")
        if delivery is not None and (delivery != "action_completion" or decision.get("action") != "author_artifact"
                or index >= len(audit["output_requirements"]) or item.get("required_by") != TRANSITIONS[kind]):
            raise FrameworkError("audit_deadline_invalid", "Delivery cannot be deferred beyond the current authored artifact's Review")
        authorized.append(Requirement(
            requirement_id="audit-" + hashlib.sha256((source_ref + str(index) + text).encode()).hexdigest()[:24],
            text=text, required_by=item.get("required_by") or transition, source_ref=source_ref,
            **({"delivery_deadline": delivery} if delivery is not None else {})))
    return audit_job, audit, authorized


def record(conn, requirements, *, artifact_id, kind, job_id, step_id):
    """Persist only exact conditions authorized by the original approved audit."""
    values = [item if isinstance(item, Requirement) else Requirement.model_validate(item) for item in requirements]
    if not values:
        return []
    if not has_table(conn, TABLE):
        raise FrameworkError("audit_requirements_schema_missing", "Explicitly initialize audit output requirements before recording")
    with transaction(conn):
        audit_job, audit, authorized = _source(conn, artifact_id=artifact_id, kind=kind, job_id=job_id, step_id=step_id)
        allowed = {item.requirement_id: item.model_dump(mode="json") for item in authorized}
        for requirement in values:
            value = requirement.model_dump(mode="json")
            if allowed.get(requirement.requirement_id) != value:
                raise FrameworkError("audit_requirement_not_authorized", "Requirement text, deadline and source must match the original audit")
            saved = row(conn, f"SELECT * FROM {TABLE} WHERE requirement_id=?", (requirement.requirement_id,))
            if saved:
                if (saved["artifact_id"] != artifact_id or saved["kind"] != kind or
                        json.loads(saved["requirement_json"]) != value or saved["audit_job_id"] != audit_job["job_id"] or
                        saved["step_id"] != step_id or saved["audit_sha256"] != digest(audit)):
                    raise FrameworkError("audit_requirement_conflict", "A recorded audit condition cannot change content, source or target")
                continue
            conn.execute(f"INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?,?,?)",
                         (requirement.requirement_id, artifact_id, kind, canonical(value), audit_job["job_id"],
                          job_id, step_id, digest(audit), now()))
    return values


def applicable(conn, version):
    """Exact artifact scope; siblings and read-only legacy databases are unaffected."""
    if not version or not has_table(conn, TABLE):
        return []
    from .review_output_recovery import redirected_requirements
    redirected = redirected_requirements(conn, artifact_id=version.get("artifact_id"))
    return [Requirement.model_validate_json(item["requirement_json"]) for item in rows(conn,
            f"SELECT requirement_id,requirement_json FROM {TABLE} WHERE artifact_id=? AND kind=? ORDER BY requirement_id",
            (version.get("artifact_id"), version.get("kind"))) if item["requirement_id"] not in redirected]


def review_output_values(audit, decision, step_id, kind):
    """Review-delivery duties are exact-version obligations, never draft content."""
    if decision.get("action") not in {"review_version", "review_result"}:
        return []
    source = "policy-step:" + step_id
    supplied = [*audit.get("output_requirements", []), *audit.get("carried_limits", [])]
    values = []
    for index, item in enumerate(supplied):
        if item.get("target_type") != "review_output":
            continue
        if item.get("target_version") != decision.get("target_version") or item.get("required_by") != TRANSITIONS[kind]:
            raise FrameworkError("review_requirement_unbound", "Review delivery must bind its exact version and transition")
        values.append(Requirement(requirement_id="audit-" + hashlib.sha256((source + str(index) + item["text"]).encode()).hexdigest()[:24],
            text=item["text"], required_by=TRANSITIONS[kind], source_ref=source).model_dump(mode="json"))
    if (audit.get("compilation") or {}).get("version") == "semantic-policy-audit/v7":
        for index, text in enumerate(audit.get("required_changes", [])):
            values.append(Requirement(requirement_id="audit-change-" + digest([source, index, text])[:24],
                text=text, required_by=TRANSITIONS[kind], source_ref=source).model_dump(mode="json"))
    return values


def record_review_outputs(conn, *, version, job_id, step_id):
    audit_job, audit, decision, _ = verified_source(conn, job_id=job_id, step_id=step_id)
    from .review_output_recovery import effective_audit, redirected_requirements
    audit = effective_audit(conn, step_id, audit)
    if decision.get("target_version") != version["version_id"]:
        raise FrameworkError("review_requirement_unbound", "The audit reviews another version")
    values = review_output_values(audit, decision, step_id, version["kind"])
    with transaction(conn):
        for value in values:
            existing = row(conn, f"SELECT * FROM {TABLE} WHERE requirement_id=?", (value["requirement_id"],))
            if existing:
                if value["requirement_id"] in redirected_requirements(conn, artifact_id=version["artifact_id"]):
                    if json.loads(existing["requirement_json"]) != value:
                        raise FrameworkError("audit_requirement_conflict", "The recovered duty must retain its original wording")
                    continue
                if (existing["artifact_id"] != version["version_id"] or existing["kind"] != "review_output"
                        or existing["requirement_json"] != canonical(value) or existing["audit_sha256"] != digest(audit)):
                    raise FrameworkError("audit_requirement_conflict", "Review obligation already belongs to different immutable evidence")
                continue
            conn.execute(f"INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?,?,?)", (value["requirement_id"], version["version_id"],
                "review_output", canonical(value), audit_job["job_id"], job_id, step_id, digest(audit), now()))
    return values


def review_outputs(conn, version):
    if not version or not has_table(conn, TABLE):
        return []
    from .review_output_recovery import recovered_review_outputs
    values = {item["requirement_id"]: json.loads(item["requirement_json"]) for item in rows(conn,
              f"SELECT * FROM {TABLE} WHERE artifact_id=? AND kind='review_output'", (version["version_id"],))}
    for item in recovered_review_outputs(conn, version["version_id"]):
        values[item["requirement_id"]] = item
    return [values[key] for key in sorted(values)]


def review_reference_sets(conn, version, requirements):
    """Resolve audit aliases only to material already allowed in this Review."""
    from .audit import _catalog
    from ..research.service import ResearchService
    permitted = {"version": {version["version_id"]},
                 "evidence": {item["evidence_id"] for item in version["evidence"]},
                 "requirement": {item["requirement_id"] for item in version["requirements"]},
                 "rq": set(ResearchService(conn)._contract(version["topic_contract_version"])["payload"]["scope_rq_ids"])}
    result = {}
    for source in sorted({item["source_ref"] for item in requirements}):
        step_id = source.removeprefix("policy-step:")
        step = row(conn, "SELECT audit_job_id FROM policy_steps WHERE step_id=?", (step_id,))
        job = row(conn, "SELECT payload FROM jobs WHERE job_id=?", (step["audit_job_id"],)) if step else None
        if not job:
            raise FrameworkError("review_requirement_source_missing", "Review obligations need their frozen audit reference packet")
        catalog = _catalog(json.loads(job["payload"])["observation"])
        result[source] = {alias: item for alias, item in catalog.items() if item["id"] in permitted.get(item["kind"], set())}
    return result


def missing(conn, version):
    """Missing binding is a structural blocker, never a finding of scientific failure."""
    required = applicable(conn, version)
    if not required:
        return []
    bound = {}
    for item in version.get("requirements", []):
        value = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        bound[value.get("requirement_id")] = value
    blockers = []
    for item in required:
        value = item.model_dump(mode="json")
        if bound.get(item.requirement_id) == value:
            continue
        blockers.append({"code": "policy_requirement_mismatch" if item.requirement_id in bound else "policy_requirement_missing",
                         "text": item.text,
                         "target": version.get("version_id"), "artifact_id": version["artifact_id"],
                         "requirement_id": item.requirement_id, "source_ref": item.source_ref,
                         "required_by": item.required_by})
    return blockers
