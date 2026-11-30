"""Immutable, journaled stage reviews; scientific findings are not promotion authority."""
from __future__ import annotations

from ..execution.read_scope import memoized_read

from dataclasses import dataclass
import asyncio
import hashlib
import inspect
import json
import os
import re
import sqlite3
from typing import Any, Sequence

from ..domain.contracts import FrameworkError
from ..p1a.db import now
from .models import POLICY_VERSION, TRANSITIONS
from .policy import POLICIES, is_light, normalize_model_family, reviewer_count, blocking_finding
from .store import canonical as _json, digest as _sha, require_research_job
from ..execution.store import transaction as _write_transaction
from .repair_routing import (
    PROTOCOL as REPAIR_ROUTING_PROTOCOL,
)


VERDICTS = {"pass", "partial", "insufficient", "misaligned"}
BASE_CRITERIA = {"grounding", "alignment", "constraints", "consistency"}
STAGE_CRITERIA = {"idea": "falsifiability", "method": "identifiability", "proposal": "fidelity",
                  "experiment_plan": "experimental_design", "result_assessment": "result_validity",
                  "study_synthesis": "claim_completeness"}
REQUIREMENT_TRANSITIONS = tuple(TRANSITIONS.values())
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_review_bundles (
    bundle_id TEXT PRIMARY KEY,
    binding_sha256 TEXT NOT NULL UNIQUE,
    binding_json TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    stage TEXT NOT NULL,
    policy_json TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_review_attempts (
    attempt_id TEXT PRIMARY KEY,
    bundle_id TEXT NOT NULL REFERENCES research_review_bundles(bundle_id),
    role TEXT NOT NULL CHECK(role IN ('reviewer','arbiter')),
    reviewer_id TEXT NOT NULL,
    model_family TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    status TEXT NOT NULL,
    raw_json TEXT,
    result_json TEXT,
    call_ids_json TEXT NOT NULL DEFAULT '[]',
    error_code TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE(bundle_id,role,reviewer_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS research_review_one_arbiter
ON research_review_attempts(bundle_id) WHERE role='arbiter';
"""

REVIEW_SYSTEM = """You independently review one immutable research artifact at its stated stage.
You are blind to other reviewers and prior votes. Use only the supplied packet.
Return a JSON object shaped {"items":{"criterion_id":{"verdict":"pass|partial|insufficient|misaligned",
"reason":"...","evidence_ids":[],"required_changes":[]}}}.
Cover every required_criteria key exactly once and no others. pass means the item is met at this
stage and has no required changes. partial means a substantive part is missing; insufficient
means supplied information cannot support judgment; misaligned means a demonstrated mismatch.
For rq:<id>, pass means direct coverage of that question. Respect constraints and exclusion.
For validation:<id>, pass means the artifact commits to the generic validation duty at this stage; at Method it must
define the comparison/control, and at Proposal it must integrate it. Do not require observed results.
Grounding concerns supplied support for the research motivation and claims, not proof that a
prospective hypothesis is true. A grounding pass must cite at least one supplied evidence ID.
Do not invent evidence IDs or claim an experiment occurred.
At idea stage assess relevance, conceptual coherence and falsifiability; do not require final
power, licensed resources, credentials, executable code or a complete ExperimentPlan.
At method stage assess identifiable comparison, units, measures, confounds and falsification.
Distinguish an unavailable but scientifically defined resource from an undefined design premise.
Identify the task population, what each central measure means, its supplied definition/source,
and any unresolved assumption. A resource may remain a disclosed acquisition prerequisite;
a promise to define a missing population or scoring basis later is not an existing definition.
Assess any resulting inability to answer a required RQ or identify the basic comparison under
that actual criterion, with non-pass findings and exact missing content; do not treat it only
as execution readiness. Do not demand final per-task implementation or completed acquisition
when the current-stage scientific definition is already identifiable. At proposal stage assess faithful
presentation of the bound design, claims and carried limitations, not execution readiness.
Future carried_limits are obligations for later transitions, not current rejection grounds.
You may additionally return "carried_limits":[{"text":"...","required_by":"...",
"evidence_refs":["packet:/target/payload/field"]}] for new nonblocking future obligations.
The ordered transitions are idea_to_method, method_to_proposal, proposal_to_plan_design,
plan_to_execution, result_to_synthesis, study_to_writing. Each new obligation must be due strictly after the current stage transition
(at idea: method_to_proposal or later; at method: proposal_to_plan_design or later; at proposal: plan_to_execution, result_to_synthesis, or study_to_writing ONLY — NEVER proposal_to_plan_design; at experiment_plan: result_to_synthesis or study_to_writing ONLY, NEVER plan_to_execution unless plan_design/v1 explicitly permits plan_to_execution).
At idea, method, and proposal stages, assign external acquisition, live dataset/checkpoint availability confirmation, release tag or SHA256 checksum pinning, license/DUA verification, or hardware/VRAM profiling obligations to plan_to_execution (NEVER to method_to_proposal or proposal_to_plan_design). At experiment_plan stage, unless plan_design/v1 is explicitly active, NEVER set carried_limits[*].required_by to plan_to_execution — use result_to_synthesis or study_to_writing only.
When judging an existing requirement:rql-* criterion at prospective design stages (idea, method, proposal, experiment_plan), separate scientific design definition from external acquisition receipts: if a requirement asks to confirm live external resource availability, release tags, SHA256 checksums, licenses/DUAs, or hardware profiling that offline prose cannot verify, and the artifact names the target resource and commits to verifying those receipts in Preparation before execution without fabricating unverified attestations, mark it pass rather than rejecting the design.
Every obligation must cite an existing evidence ID or packet JSON pointer. Never defer a
current blocking requirement into carried_limits; keep that criterion non-pass with required_changes.
"""

REVIEW_SYSTEM += """
At experiment_plan stage inspect the actual experimental question subset, independent units,
sampling, comparisons, missingness, stopping, analysis and result exposure. Seeds and API calls
do not create independent samples. Availability is separate from scientific design eligibility.
At result_assessment stage distinguish execution facts, computation verification and scientific
interpretation; check deviations and exact claim-to-result support. Failure, invalid data and
unknown outcomes cannot substantiate a positive or negative empirical claim. Negative and
inconclusive valid findings are legitimate; never demand a desired sign or statistical significance.
At study_synthesis stage verify all relevant experiments and mandatory disclosures, each proposed
claim and its limitations, required questions and reproducibility. Writing readiness is scoped
evidence readiness, not proof that a hypothesis is true or that a journal will publish it.
"""

ARBITER_SYSTEM = """Adjudicate only the listed disputed criteria in this immutable review packet.
You receive all three independent reviews. Do not rewrite the artifact or add evidence.
For each disputed criterion evaluate every non-pass objection. Return exactly
{"items":{"criterion_id":{"decision":"upheld|dismissed|unresolved","reason":"...",
"evidence_refs":["packet:/target/payload/field"]}}}.
dismissed means all non-pass objections on this criterion are demonstrably mistaken from the
supplied packet. It requires a substantive reason and at least one existing evidence ID or
packet JSON pointer. upheld means a substantive objection remains; unresolved means the
packet cannot settle it. A vote count alone is not grounds for dismissal. No other criteria.
Apply only the stated stage requirements, not complete execution readiness to an idea.
At prospective design stages (idea, method, proposal, experiment_plan), dismiss objections demanding unperformable external acquisition receipts (such as live dataset/checkpoint availability confirmation, exact release tags, SHA256 checksums, verified DUA/license files, or hardware profiling) whenever the artifact specifies the target resource and commits to verifying those receipts in Preparation (plan_to_execution) without fabricating unverified attestations.
"""

REVIEW_DELIVERY_SYSTEM = """
The packet's review_output_requirements govern this Review deliverable, not the artifact's content.
For each review_output:<id> item also return review_refs (other scientific criterion IDs in this response)
and artifact_refs (existing packet:/target/payload/... pointers). State how the cited review findings
and artifact fields address the requested duty. Do not equate delivering a finding with that finding
being positive: the scientific item may be partial, insufficient or misaligned. A delivery pass
requires nonempty valid references to both the scientific findings and the target fields.
Never invent absent evidence or silently reinterpret the requested obligation.
"""

LIGHT_REVIEW_SYSTEM = """
The frozen lightweight policy separates stage progress from scientific perfection.
Judge grounding as authentic support for motivation and existing claims, not direct proof
of the proposed hypothesis. At Idea/Method stage, metrics, falsifiers, confounds, precision,
resources and presentation may need improvement without preventing the next design step.
Keep such items partial or insufficient with their actual reasons; do not turn them into pass.
For consistency, use misaligned only when the research object, basic hypothesis or comparison
cannot be coherently identified, or the output represents unobserved results as observations.
Use partial for remediable contradictions or incomplete detail. User constraints, core alignment
and required RQs remain mandatory. Review-output duties are advisory completeness findings;
they do not replace scientific judgments. Cite the supplied typed short references when present.
At Proposal stage give the complete independent scientific judgment. Three valid opinions
complete the review workflow even if the design remains disputed or needs revision.
"""

PLAN_DESIGN_SYSTEM = """
This packet has purpose plan_design/v1. Judge the complete scientific design, not whether
preparation or execution has already occurred. Require computable estimands, outcome and
scoring definitions, identifiable comparisons and units, sampling, multiplicity, missingness,
stopping and interpretation rules. Check related definitions together rather than only the
last edited sentence. Material acquisition, environment installation, actual synthetic checks,
authorized subject slots and price quotes are verified by preparation_ready from real receipts;
their absence alone is not a scientific design objection and prose cannot satisfy them.
The packet separates typed readiness_requirements from current design requirements.
Unclassified legacy requirements retain their original text and authority; do not guess their
stage or declare them fulfilled by a promise. Identify what needs explicit Designer classification.
For requirement_interpretations, independently judge under constraints whether all declared
parts preserve the entire original obligation without omission, weakening or moving a scientific
design requirement into a runtime-only stage. The original text and all parts are supplied.
Author interpretations are proposals, never proof of readiness. A constraints pass is required
before the preparation consumer may use this exact version's interpretations.
New carried_limits must include verification_stage (design, preparation or execution).
A preparation/execution obligation may be due at plan_to_execution; it is not a current
design rejection. A design obligation must still be due after the current transition.
"""

PLAN_REPAIR_ROUTING_SYSTEM = """
This Plan Review also reports repair_routing (plan-repair-routing/v1).
For every non-pass item, add at least one blocker that routes each concrete required change:
- plan_local: the current Plan can satisfy it by changing its own fields.
- evidence_search: a bounded search or source admission is required before repair.
- external_limit: only an exact external dataset, model revision, license, compute capability
  or similar external binding remains unavailable after the supplied evidence/search state.
- upstream_change: an exact supplied upstream version defines a requirement that makes every
  compliant Plan impossible. Name that version, its editable affected_fields, and cite both
  its payload field and the conflicting target/topic field in conflict_refs.
- user_scope: the Topic or user constraints themselves conflict with the requested research.
  Cite the topic scope/constraint and the conflicting target or upstream field.
Use plan_local conservatively when the routing basis is incomplete. Routing never changes the
scientific verdict, required_changes or qualification. Do not route a downstream implementation
gap upstream unless the supplied upstream field is itself the cause of an impossibility.
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_review_bundle_{operation.lower()} "
                     f"BEFORE {operation} ON research_review_bundles BEGIN "
                     "SELECT RAISE(ABORT,'immutable review bundle'); END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS immutable_review_attempt_delete "
                 "BEFORE DELETE ON research_review_attempts BEGIN "
                 "SELECT RAISE(ABORT,'immutable review attempt'); END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS immutable_review_attempt_terminal "
                 "BEFORE UPDATE ON research_review_attempts WHEN OLD.status != 'reserved' BEGIN "
                 "SELECT RAISE(ABORT,'immutable completed review attempt'); END")
    if not _has_table(conn, "research_commands"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS research_commands ("
            "idempotency_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, kind TEXT NOT NULL, "
            "job_id TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        for operation in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS immutable_research_commands_{operation.lower()} "
                f"BEFORE {operation} ON research_commands BEGIN "
                "SELECT RAISE(ABORT,'immutable research record'); END"
            )


def _has_table(conn, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone() is not None


def _op_phase(conn, op_id: str) -> str:
    from ..execution.operations import OperationService
    op = OperationService(conn).get(op_id)
    if not op or not op.get("attempts"):
        return "prepared"
    return {
        "dispatching": "dispatching",
        "not_sent": "not_sent",
        "outcome_unknown": "unknown",
        "response_captured": "received" if op["billing_status"] == "settled" else "received_raw",
    }.get(op["transport_status"], "prepared")


def _call_by_id(conn, call_id: str) -> dict | None:
    if _has_table(conn, "execution_operations"):
        op = _row(conn, "SELECT * FROM execution_operations WHERE operation_id=?", (call_id,))
        if op is not None:
            return {
                "call_id": op["operation_id"],
                "job_id": op["job_id"],
                "phase": _op_phase(conn, op["operation_id"]),
                "provider": op.get("provider") or "live",
                "request_json": op["request_json"],
            }
    if _has_table(conn, "events"):
        ev = _row(
            conn,
            "SELECT payload FROM events WHERE kind='fake_call' AND reference=? ORDER BY rowid DESC LIMIT 1",
            (call_id,),
        )
        if ev is not None:
            p = json.loads(ev["payload"] or "{}")
            return {
                "call_id": call_id,
                "job_id": p.get("job_id"),
                "phase": p.get("phase", "fake"),
                "provider": p.get("provider", "fake"),
                "request_json": p.get("request_json"),
            }
    if _has_table(conn, "execution_commands"):
        cmd = _row(
            conn,
            "SELECT result_json FROM execution_commands WHERE kind='fake_call' AND idempotency_key=?",
            (f"fake-call:{call_id}",),
        )
        if cmd is not None:
            p = json.loads(cmd["result_json"] or "{}")
            return {
                "call_id": call_id,
                "job_id": p.get("job_id"),
                "phase": p.get("phase", "fake"),
                "provider": p.get("provider", "fake"),
                "request_json": p.get("request_json"),
            }
    if _has_table(conn, "calls"):
        c = _row(conn, "SELECT call_id,job_id,phase,provider,request_json FROM calls WHERE call_id=?", (call_id,))
        if c is not None:
            return c
    return None


def _continuation_links_for_jobs(conn, job_ids: tuple[str, ...]) -> list[tuple[str, str]]:
    if not job_ids:
        return []
    marks = ",".join("?" for _ in job_ids)
    links: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    if _has_table(conn, "execution_continuations"):
        for rec in _rows(
            conn,
            f"SELECT operation_id, job_id FROM execution_continuations WHERE job_id IN ({marks}) ORDER BY rowid",
            job_ids,
        ):
            op_id, target_jid = rec.get("operation_id"), rec.get("job_id")
            if op_id and target_jid and (op_id, target_jid) not in seen_pairs:
                seen_pairs.add((op_id, target_jid))
                links.append((op_id, target_jid))
    if _has_table(conn, "execution_commands"):
        for cmd in _rows(
            conn,
            f"SELECT result_json FROM execution_commands WHERE kind='operation_continuation' "
            f"AND json_extract(result_json,'$.job_id') IN ({marks}) ORDER BY rowid",
            job_ids,
        ):
            if not cmd.get("result_json"):
                continue
            try:
                parsed = json.loads(cmd["result_json"])
            except (TypeError, ValueError):
                continue
            op_id, target_jid = parsed.get("operation_id"), parsed.get("job_id")
            if op_id and target_jid and (op_id, target_jid) not in seen_pairs:
                seen_pairs.add((op_id, target_jid))
                links.append((op_id, target_jid))
    return links


def _fallback_child_info(conn, op_job_id: str | None) -> tuple[str | None, str | None]:
    if not op_job_id or not _has_table(conn, "jobs"):
        return None, None
    jrow = _row(conn, "SELECT payload FROM jobs WHERE job_id=?", (op_job_id,))
    if not jrow or not jrow.get("payload"):
        return None, None
    try:
        payload = json.loads(jrow["payload"])
    except (TypeError, ValueError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    return payload.get("parent_job_id"), payload.get("fallback_of")


def _op_is_unsettled(op: dict | None) -> bool:
    if not op:
        return False
    attempts = op.get("attempts") or []
    captured_nums = {r.get("attempt_number") for r in (op.get("responses") or [])}
    if any(
        att.get("transport_status") in {"outcome_unknown", "dispatching"}
        and att.get("number") not in captured_nums
        for att in attempts
    ):
        return True
    if op.get("transport_status") in {"outcome_unknown", "dispatching"} and op.get("raw") is None:
        return True
    return False


def _calls_for_jobs(conn, job_ids) -> list[dict]:
    jobs = sorted({jid for jid in job_ids if jid})
    if not jobs:
        return []
    marks = ",".join("?" for _ in jobs)
    args = tuple(jobs)
    found: list[dict] = []
    seen: set[str] = set()
    if _has_table(conn, "execution_operations"):
        from ..execution.operations import OperationService

        ops_service = OperationService(conn)
        direct_by_job: dict[str, list[dict]] = {jid: [] for jid in jobs}
        for op in _rows(conn, f"SELECT * FROM execution_operations WHERE job_id IN ({marks}) ORDER BY rowid", args):
            direct_by_job.setdefault(op["job_id"], []).append(op)

        cont_by_job: dict[str, list[dict]] = {jid: [] for jid in jobs}
        for op_id, target_jid in _continuation_links_for_jobs(conn, args):
            op = _row(conn, "SELECT * FROM execution_operations WHERE operation_id=?", (op_id,))
            if op is not None and op["job_id"] != target_jid:
                cont_by_job.setdefault(target_jid, []).append(op)

        for jid in jobs:
            direct_ops = direct_by_job.get(jid, [])
            cont_ops = cont_by_job.get(jid, [])
            known_op_ids = {op["operation_id"] for op in direct_ops} | {op["operation_id"] for op in cont_ops}
            fb_children: list[dict] = []
            superseded_ids: set[str] = set()
            non_fb_cont: list[dict] = []
            for op in cont_ops:
                parent_jid, fb_of = _fallback_child_info(conn, op.get("job_id"))
                if parent_jid == jid and fb_of and fb_of in known_op_ids:
                    fb_children.append(op)
                    superseded_ids.add(fb_of)
                else:
                    non_fb_cont.append(op)

            chosen_fb: dict | None = None
            if fb_children:
                loaded_fb = [(op, ops_service.get(op["operation_id"])) for op in fb_children]
                chosen_fb = next((op for op, full in reversed(loaded_fb) if _op_is_unsettled(full)), None)
                if chosen_fb is None:
                    chosen_fb = next(
                        (
                            op for op, _ in reversed(loaded_fb)
                            if ops_service.retry_state(op["operation_id"], schedule=True)["status"] == "response_ready"
                        ),
                        None,
                    )
                if chosen_fb is None:
                    chosen_fb = next((op for op, full in reversed(loaded_fb) if full and full.get("raw") is not None), None)
                if chosen_fb is None:
                    chosen_fb = fb_children[-1]

            ordered_ops = [op for op in direct_ops if op["operation_id"] not in superseded_ids]
            ordered_ops.extend(op for op in non_fb_cont if op["operation_id"] not in superseded_ids)
            if chosen_fb is not None:
                ordered_ops.append(chosen_fb)

            for op in ordered_ops:
                cid = op["operation_id"]
                if cid not in seen:
                    seen.add(cid)
                    found.append({
                        "call_id": cid,
                        "job_id": op["job_id"],
                        "phase": _op_phase(conn, cid),
                        "provider": op.get("provider") or "live",
                        "request_json": op["request_json"],
                    })
    if _has_table(conn, "events"):
        for ev in _rows(
            conn,
            f"SELECT payload FROM events WHERE kind='fake_call' AND json_extract(payload,'$.job_id') IN ({marks}) ORDER BY rowid",
            args,
        ):
            p = json.loads(ev["payload"] or "{}")
            cid = p.get("call_id")
            if cid and cid not in seen:
                seen.add(cid)
                found.append({
                    "call_id": cid,
                    "job_id": p.get("job_id"),
                    "phase": p.get("phase", "fake"),
                    "provider": p.get("provider", "fake"),
                    "request_json": p.get("request_json"),
                })
    if _has_table(conn, "execution_commands"):
        for cmd in _rows(
            conn,
            f"SELECT result_json FROM execution_commands WHERE kind='fake_call' AND json_extract(result_json,'$.job_id') IN ({marks}) ORDER BY rowid",
            args,
        ):
            p = json.loads(cmd["result_json"] or "{}")
            cid = p.get("call_id")
            if cid and cid not in seen:
                seen.add(cid)
                found.append({
                    "call_id": cid,
                    "job_id": p.get("job_id"),
                    "phase": p.get("phase", "fake"),
                    "provider": p.get("provider", "fake"),
                    "request_json": p.get("request_json"),
                })
    if _has_table(conn, "calls"):
        for c in _rows(conn, f"SELECT call_id,job_id,phase,provider,request_json FROM calls WHERE job_id IN ({marks}) ORDER BY rowid", args):
            cid = c["call_id"]
            if cid not in seen:
                seen.add(cid)
                found.append(c)
    return found


def _row(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    value = cursor.fetchone()
    return dict(zip((item[0] for item in cursor.description), value)) if value is not None else None


def _rows(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, value)) for value in cursor.fetchall()]


def _fail(code: str, message: str):
    raise FrameworkError(code, message)


@dataclass(frozen=True)
class Reviewer:
    reviewer_id: str
    model_family: str
    config_hash: str
    client: Any

    def descriptor(self) -> dict:
        return {"reviewer_id": self.reviewer_id, "model_family": self.model_family,
                "config_hash": self.config_hash}


PANEL_RESILIENCE_PROTOCOL = "panel-resilience/v1"


def review_policy(reviewers: Sequence[Reviewer], *, required_criteria: Sequence[str],
                  author_id: str, arbiter: Reviewer | None = None,
                  carried_limits: Sequence[dict] = (), policy_version=POLICY_VERSION,
                  author_model_family: str | None = None,
                  require_cross_family: bool = False,
                  panel_resilience: str | None = None,
                  panel_role_protocol: str | None = None,
                  standby_reviewers: Sequence[Reviewer] = ()) -> dict:
    policy = {"policy_version": policy_version, "required_criteria": list(required_criteria),
              "author_id": author_id, "reviewers": [item.descriptor() for item in reviewers],
              "arbiter": arbiter.descriptor() if arbiter else None,
              "carried_limits": list(carried_limits)}
    if author_model_family:
        policy["author_model_family"] = author_model_family
    if require_cross_family:
        policy["require_cross_family"] = True
    if panel_resilience:
        policy["panel_resilience"] = panel_resilience
        policy["degraded_quorum_transition"] = "study_to_writing"
    if panel_role_protocol:
        policy["panel_role_protocol"] = panel_role_protocol
    if standby_reviewers:
        policy["standby_reviewers"] = [item.descriptor() for item in standby_reviewers]
    return policy


def _validate_policy(policy: dict, packet: dict, stage: str) -> None:
    version = policy.get("policy_version", POLICY_VERSION)
    if version not in POLICIES:
        _fail("review_policy_invalid", "Unsupported stage review policy")
    criteria = policy.get("required_criteria")
    if (not isinstance(criteria, list) or not criteria or
            any(not isinstance(item, str) or not item for item in criteria) or
            len(set(criteria)) != len(criteria) or criteria != packet.get("required_criteria")):
        _fail("review_policy_invalid", "Required criteria must exactly match the projected packet")
    from .rubrics import criteria_for
    expected = set(criteria_for(packet, BASE_CRITERIA | {STAGE_CRITERIA[stage]}))
    expected |= {"rq:" + rq for rq in packet.get("topic", {}).get("required_rq_ids", [])}
    expected |= {"validation:" + validation for validation in packet.get("topic", {}).get("required_validation_ids", [])}
    if not expected <= set(criteria):
        _fail("review_policy_invalid", "The packet omits required stage criteria")
    from .rubrics import validate_packet
    validate_packet(packet)
    if policy.get('rubric_protocol') != (packet.get('canonical_rubrics') or {}).get('protocol'):
        _fail('review_policy_invalid', 'Canonical rubric policy must match its complete frozen packet')
    candidate = packet.get('candidate_evidence')
    if policy.get('candidate_evidence_protocol') != (candidate or {}).get('protocol'):
        _fail('review_policy_invalid', 'Candidate evidence policy must match its exact packet')
    if candidate and not {c['criterion'] for c in candidate['checklist']} <= set(criteria):
        _fail('review_policy_invalid', 'Candidate dependency checks cannot be omitted')
    if policy.get("carried_limits", []) != packet.get("carried_limits", []):
        _fail("review_policy_invalid", "Carried limits must match the packet")
    if policy.get('review_purpose') != packet.get('review_purpose') or (
            packet.get('review_purpose') is not None and (packet['review_purpose'] != 'plan_design/v1'
                or stage != 'experiment_plan' or packet.get('target', {}).get('payload', {}).get('design_contract') not in {'plan-design/v1','plan-design/v2'})):
        _fail('review_policy_invalid', 'Plan review purpose must match the exact version and system packet')
    if policy.get('review_change_protocol') != (packet.get('change_context') or {}).get('protocol'):
        _fail('review_policy_invalid','Change context must match the frozen review policy')
    if policy.get('review_routing_protocol') != packet.get('review_routing_protocol'):
        _fail('review_policy_invalid', 'Repair routing protocol must match the frozen Review packet')
    if packet.get("review_output_requirements") and policy.get("review_output_protocol") != "review-delivery/v1":
        _fail("review_policy_invalid", "Review delivery duties need their explicit output protocol")
    reviewers = policy.get("reviewers")
    count = reviewer_count(stage, version)
    if not isinstance(reviewers, list) or len(reviewers) != count:
        _fail("review_configuration_missing", f"Exactly {count} independent reviewer instances are required")
    author = policy.get("author_id")
    if not isinstance(author, str) or not author.strip():
        _fail("review_configuration_missing", "The author role must be identified")
    if policy.get("panel_resilience") not in (None, PANEL_RESILIENCE_PROTOCOL):
        _fail("review_policy_invalid", "Unsupported review panel resilience protocol")
    if policy.get("panel_role_protocol") not in (None, PANEL_ROLE_PROTOCOL):
        _fail("review_policy_invalid", "Unsupported review panel role protocol")
    standby = policy.get("standby_reviewers")
    if standby is not None and not isinstance(standby, list):
        _fail("review_policy_invalid", "Standby reviewers must be a list of descriptors")
    identities = []
    descriptors = reviewers + ([policy["arbiter"]] if policy.get("arbiter") is not None else []) + list(standby or [])
    for item in descriptors:
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip()
                                             for key in ("reviewer_id", "model_family", "config_hash")):
            _fail("review_configuration_missing", "Every reviewer needs an identity, family and config hash")
        identities.append(item["reviewer_id"])
    if len(set(identities)) != len(identities) or author in identities:
        _fail("review_independence", "Reviewer, arbiter and author identities must be distinct")
    if policy.get("require_cross_family") is not None and not bool(policy.get("require_cross_family")):
        _fail("review_independence", "Cross-family review cannot be disabled")
    author_family = policy.get("author_model_family")
    if policy.get("mode") == "live" and (not isinstance(author_family, str) or not author_family.strip()):
        _fail("review_independence", "Live reviews require non-empty author_model_family for cross-family verification")
    if author_family is not None:
        if not isinstance(author_family, str) or not author_family.strip():
            _fail("review_configuration_missing", "The author model family must be a non-empty string")
        norm_author = normalize_model_family(author_family)
        if not any(normalize_model_family(item["model_family"]) != norm_author for item in reviewers):
            _fail("review_independence",
                  "At least one reviewer from a different model family than the author is required")


CANDIDATE_EVIDENCE_PROTOCOLS = frozenset({
    "candidate-evidence/v1",
    "candidate-evidence/v2",
    "candidate-evidence/v3",
    "candidate-evidence/v4",
    "candidate-evidence/v5",
    "candidate-evidence/v6",
})


PANEL_ROLE_PROTOCOL = "review-panel-roles/v1"
REVIEWER_SEAT_ROLES = (
    "novelty_advocate",
    "rigor_falsifiability",
    "feasibility_pilot_auditor",
)
REVIEWER_ROLE_DIRECTIVES: dict[str, str] = {
    "novelty_advocate": (
        "PANEL ROLE LENS [novelty_advocate]: You still evaluate ALL required_criteria strictly from the packet, "
        "with primary scrutiny on non-obviousness, scenario/mechanism novelty, and anti-conservative-collapse "
        "(prb-02, contribution_novelty, prb-01). Check whether the core claim genuinely goes beyond the nearest "
        "admitted prior works in packet.evidence/source_library rather than repackaging a single-paper diagnostic "
        "or trivial ablation. When change_context is present, explicitly check for conservative_collapse: if a "
        "revision erased a distinctive mechanism or unconventional test scenario solely to look safer, flag it "
        "with concrete required_changes that preserve the novel delta while maintaining rigor."
    ),
    "rigor_falsifiability": (
        "PANEL ROLE LENS [rigor_falsifiability]: You still evaluate ALL required_criteria strictly from the packet, "
        "with primary scrutiny on causal identifiability, confound isolation, non-circular measurement, quantitative "
        "Popperian falsifiability, and split-leakage hygiene (att-01, att-02, mea-01, dat-01, dat-02, ana-01, "
        "val-01, val-02). Verify that every alternative explanation has a discriminating arm or test, that "
        "thresholds and polarities align, and that any pilot_probe split is strictly disjoint from confirmatory evaluation."
    ),
    "feasibility_pilot_auditor": (
        "PANEL ROLE LENS [feasibility_pilot_auditor]: You still evaluate ALL required_criteria strictly from the "
        "packet, with primary scrutiny on compute/VRAM realism, lean Core Decisive Test scoping, and symmetric "
        "pilot_probe auditing (res-01, res-02, bas-02, ana-02). Verify that core_decisive_test stays crisp "
        "(2-4 decisive arms within budget, offloading secondary ablations/sweeps to optional extended_ablations). "
        "Audit pilot_probe symmetrically on Value of Information: (a) reject with 'unnecessary_pilot_shortcut' if "
        "an attached pilot merely tests a trivial or literature-known detail or attempts to substitute for "
        "confirmatory evaluation; (b) conversely, when an expensive full confirmatory run rests on an unverified "
        "empirical cliff (e.g., calibration/convergence threshold, data-construction SNR, or throughput/VRAM "
        "scaling) that cannot be settled from literature alone, proactively recommend a bounded 5-15% (<=20%) "
        "disjoint-split pilot_probe with quantitative Go/Pivot/Kill gates."
    ),
}
ROLE_PANEL_SCHEMA_GUARD = (
    "STRICT JSON SCHEMA GUARD: "
    "(1) Return one raw JSON object with top-level key 'items' as a JSON OBJECT (never a list) mapping every "
    "exact required_criteria string to {verdict, reason, evidence_ids, required_changes}. "
    "(2) Inside items[*].evidence_ids, include ONLY admitted 'ev-...' IDs present in packet.evidence (NEVER "
    "'packet:/...' pointers; use [] if none apply). "
    "(3) Optional 'carried_limits' items must set 'required_by' strictly AFTER packet.target.kind and MUST include "
    "a non-empty 'evidence_refs' array (>=1 valid 'ev-...' or 'packet:/target/payload/...' reference; never []): at "
    "experiment_plan stage (unless review_purpose=='plan_design/v1'), 'required_by' MUST ONLY be "
    "'result_to_synthesis' or 'study_to_writing' (NEVER 'plan_to_execution'); omit 'carried_limits' or return [] "
    "if none apply."
)
ROLE_BALANCED_ARBITER_CLAUSE = (
    "\nROLE-BALANCED ARBITRATION: Reviewers hold distinct specialized lenses (novelty_advocate, "
    "rigor_falsifiability, feasibility_pilot_auditor) over the identical blind packet. Weigh substantiated "
    "objections symmetrically: do NOT dismiss a substantiated novelty_advocate prior-claim overlap or "
    "conservative_collapse finding merely because the design is safe/executable, and do NOT dismiss a "
    "substantiated unnecessary_pilot_shortcut finding merely because a pilot is inexpensive."
)


def seat_role_for_reviewer(policy: dict, reviewer_id: str | None) -> str | None:
    """Deterministically map a reviewer_id to its frozen panel seat role under review-panel-roles/v1 or stage-rubrics/v11."""
    from .rubrics import ROLE_BALANCED_PROTOCOLS

    role_enabled = (
        policy.get("panel_role_protocol") == PANEL_ROLE_PROTOCOL
        or policy.get("rubric_protocol") in ROLE_BALANCED_PROTOCOLS
    )
    if not reviewer_id or not role_enabled:
        return None
    for idx, item in enumerate(policy.get("reviewers") or ()):
        if isinstance(item, dict) and item.get("reviewer_id") == reviewer_id:
            return REVIEWER_SEAT_ROLES[idx % len(REVIEWER_SEAT_ROLES)]
    for idx, item in enumerate(policy.get("standby_reviewers") or ()):
        if isinstance(item, dict) and item.get("reviewer_id") == reviewer_id:
            return REVIEWER_SEAT_ROLES[idx % len(REVIEWER_SEAT_ROLES)]
    return REVIEWER_SEAT_ROLES[0]


def _freeze_prompts(policy: dict) -> dict:
    from .design_oversight import NOVELTY_CRITERION
    from .repair_routing import DESIGN_PROTOCOLS, DESIGN_V4, FIELD_DIRECTORY_PROTOCOLS, ROUTING_PROTOCOLS
    from .rubrics import PROTOCOLS, ROLE_BALANCED_PROTOCOLS, STAGE_SYSTEM, STAGED_PROTOCOLS

    stage_duties = policy.get("rubric_protocol") in STAGED_PROTOCOLS
    if policy.get("rubric_protocol") and policy["rubric_protocol"] not in PROTOCOLS:
        _fail("review_policy_invalid", "Unknown canonical rubric policy")
    if policy.get("candidate_evidence_protocol"):
        if policy["candidate_evidence_protocol"] not in CANDIDATE_EVIDENCE_PROTOCOLS:
            _fail("review_policy_invalid", "Unknown candidate evidence protocol")

    reviewer_system = STAGE_SYSTEM if stage_duties else REVIEW_SYSTEM
    arbiter_system = ARBITER_SYSTEM
    if policy.get("review_output_protocol") == "review-delivery/v1":
        reviewer_system += REVIEW_DELIVERY_SYSTEM
    if is_light(policy.get("policy_version")) and not stage_duties:
        reviewer_system += LIGHT_REVIEW_SYSTEM

    clauses: list[str] = []
    if policy.get("candidate_evidence_protocol"):
        clauses.append("Cite supplied source_library/work_library evidence_ids directly; do not invent citations.")
    if policy.get("review_purpose") == "plan_design/v1":
        clauses.append("Purpose plan_design/v1: judge complete design computability, units, sampling, and interpretation rules; keep readiness receipts in preparation.")
    routing_proto = policy.get("review_routing_protocol")
    if routing_proto in ROUTING_PROTOCOLS:
        if routing_proto in FIELD_DIRECTORY_PROTOCOLS:
            clauses.append(
                f"Routing ({routing_proto}): route each current blocker via plan_local|evidence_search|external_limit|upstream_change|user_scope "
                "with editable affected_fields and conflict_refs; keep advisory/future obligations unrouted."
            )
        else:
            clauses.append(
                f"Routing ({routing_proto}): route each non-pass item via plan_local|evidence_search|external_limit|upstream_change|user_scope."
            )
        if routing_proto in DESIGN_PROTOCOLS:
            clauses.append("Include epistemic_status and verification_stage=design on each blocker.")
        if routing_proto == DESIGN_V4:
            clauses.append("Partial idea source applicability/counterevidence findings with required_changes carry forward without a blocker route.")
    if policy.get("review_change_protocol") == "review-field-changes/v1":
        clauses.append("Judge the complete current artifact independently using change_context; cite nonempty packet:/target/payload/... artifact_refs for non-pass items.")
    if NOVELTY_CRITERION in policy.get("required_criteria", []):
        clauses.append("Judge contribution_novelty strictly from supplied related work; misaligned only for cited duplicates.")
    if clauses:
        reviewer_system += "\n" + "\n".join(clauses)
    role_balanced = (
        policy.get("panel_role_protocol") == PANEL_ROLE_PROTOCOL
        or policy.get("rubric_protocol") in ROLE_BALANCED_PROTOCOLS
    )
    if role_balanced:
        arbiter_system += ROLE_BALANCED_ARBITER_CLAUSE
    if routing_proto == DESIGN_V4:
        json_footer = (
            '\nOUTPUT FORMAT: Respond with strictly one valid raw JSON object matching '
            'output_schema (beginning with "{" and ending with "}"). Do not emit '
            'Markdown headings, prose preambles, or code fences.'
        )
        reviewer_system += json_footer
        arbiter_system += json_footer

    prompts: dict[str, Any] = {
        role: {"text": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        for role, text in (("reviewer", reviewer_system), ("arbiter", arbiter_system))
    }
    if role_balanced:
        role_prompts: dict[str, dict[str, str]] = {}
        for seat_role in REVIEWER_SEAT_ROLES:
            role_text = reviewer_system + "\n" + REVIEWER_ROLE_DIRECTIVES[seat_role] + "\n" + ROLE_PANEL_SCHEMA_GUARD
            role_prompts[seat_role] = {
                "text": role_text,
                "sha256": hashlib.sha256(role_text.encode("utf-8")).hexdigest(),
            }
        prompts["reviewer_roles"] = role_prompts
    if "prompts" in policy and policy["prompts"] != prompts:
        _fail("review_policy_invalid", "Caller cannot replace the stage-review system instructions")
    return {**policy, "prompts": prompts}


def _frozen_system(bundle: dict, role: str, *, reviewer_id: str | None = None) -> str:
    prompts = bundle["policy"].get("prompts", {})
    if role == "reviewer" and reviewer_id is not None and isinstance(prompts.get("reviewer_roles"), dict):
        seat_role = seat_role_for_reviewer(bundle["policy"], reviewer_id)
        if seat_role is not None:
            role_prompt = prompts["reviewer_roles"].get(seat_role, {})
            r_text = role_prompt.get("text")
            if not isinstance(r_text, str) or not r_text or role_prompt.get("sha256") != hashlib.sha256(r_text.encode("utf-8")).hexdigest():
                _fail("review_policy_unbound", "The role-specific review system instructions are missing or unbound")
            return r_text
    prompt = prompts.get(role, {})
    text = prompt.get("text")
    if not isinstance(text, str) or not text or prompt.get("sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest():
        _fail("review_policy_unbound", "The review system instructions are missing or unbound")
    return text


def create_bundle(conn: sqlite3.Connection, *, binding: dict, packet: dict, stage: str,
                  policy: dict) -> str:
    """Freeze inputs and queue a parent job. No model call or scientific acceptance occurs."""
    if stage not in STAGE_CRITERIA or packet.get("target", {}).get("kind") != stage:
        _fail("review_binding_invalid", "Stage differs from the projected target")
    target = packet["target"]
    if (not binding.get("version_id") or binding.get("version_id") != target.get("version_id") or
            not binding.get("content_hash") or binding.get("content_hash") != target.get("content_hash") or
            not binding.get("topic_contract_version") or
            binding.get("topic_contract_version") != packet.get("topic", {}).get("version_id") or
            binding.get("packet_hash") != _sha(packet) or binding.get("policy_version") != policy.get("policy_version", POLICY_VERSION)):
        _fail("review_binding_invalid", "Version, contract, packet or policy binding does not match")
    from ..policy.research_rounds import active_id
    round_id = active_id(conn)
    if round_id and (binding.get("round_id") != round_id or packet.get("round_id") != round_id):
        _fail("research_round_review_mismatch", "A new Review must bind the active round and its exact packet")
    _validate_policy(policy, packet, stage)
    policy = _freeze_prompts({**policy, "policy_version": policy.get("policy_version", POLICY_VERSION)})
    ensure_schema(conn)
    binding_hash = _sha({"binding": binding, "policy": _effective_policy(policy)})
    bundle_id = "rrb-" + binding_hash[:32]
    existing = get_bundle(conn, bundle_id)
    if existing:
        if existing["packet"] != packet or not _same_policy(existing["policy"], policy) or existing["binding"] != binding:
            _fail("review_binding_conflict", "An existing binding cannot change its packet or review configuration")
        return bundle_id
    owns_transaction = not conn.in_transaction
    job_id = "job-" + bundle_id
    try:
        if owns_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?)", (job_id, "research", "research_review_bundle", "research_review",
                     "queued", _json({"bundle_id": bundle_id, "binding": binding}), binding_hash, 1, now()))
        conn.execute("INSERT INTO research_review_bundles VALUES(?,?,?,?,?,?,?,?)",
                     (bundle_id, binding_hash, _json(binding), _json(packet), stage, _json(policy), job_id, now()))
        if owns_transaction:
            conn.commit()
    except sqlite3.IntegrityError:
        if owns_transaction:
            conn.rollback()
        existing = get_bundle(conn, bundle_id)
        if (existing and existing["packet"] == packet and _same_policy(existing["policy"], policy)
                and existing["binding"] == binding):
            return bundle_id
        _fail("review_binding_conflict", "A competing review changed this binding")
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise
    return bundle_id


def _same_policy(left: dict, right: dict) -> bool:
    # A changed execution ceiling cannot buy another scientific review of the same binding.
    return _effective_policy(left) == _effective_policy(right)


def _effective_policy(policy: dict) -> dict:
    result = {
        key: value
        for key, value in policy.items()
        if key not in {"budget_microusd", "execution_context", "degraded_quorum_transition"}
    }
    result["reviewers"] = sorted(result["reviewers"], key=lambda item: item["reviewer_id"])
    if "standby_reviewers" in result and isinstance(result["standby_reviewers"], list):
        result["standby_reviewers"] = sorted(result["standby_reviewers"], key=lambda item: item["reviewer_id"])
    return result


@memoized_read
def get_bundle(conn: sqlite3.Connection, bundle_id: str) -> dict | None:
    """Read a bundle without initializing or updating any schema or record."""
    if not _row(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_review_bundles'"):
        return None
    row = _row(conn, "SELECT * FROM research_review_bundles WHERE bundle_id=?", (bundle_id,))
    if row is None:
        return None
    job = _row(conn, "SELECT status,error FROM jobs WHERE job_id=?", (row["job_id"],))
    return {**{key: value for key, value in row.items() if not key.endswith("_json")},
            "binding": json.loads(row["binding_json"]), "packet": json.loads(row["packet_json"]),
            "policy": json.loads(row["policy_json"]), "status": job["status"] if job else "unavailable",
            "error": job["error"] if job else "review_job_missing", "attempts": _attempts(conn, bundle_id)}


def _evidence_ids(value) -> set[str]:
    result = set()
    if isinstance(value, dict):
        if isinstance(value.get("evidence_id"), str):
            result.add(value["evidence_id"])
        for item in value.values():
            result.update(_evidence_ids(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_evidence_ids(item))
    return result


def _material_path(parts) -> bool:
    """The same allowed-scope rule for catalog traversal and reference checking."""
    return ((len(parts) >= 3 and parts[:2] == ["target", "payload"]) or
                (len(parts) >= 2 and parts[0] == "topic" and parts[1] == "problem_scope") or
                (len(parts) >= 3 and parts[0] == "topic" and parts[1] in {
                    "questions", "user_constraints", "exclusion",
                    "validation_requirements", "optional_extensions", "constraint_records",
                }) or
                (len(parts) >= 2 and parts[0] in {"requirements", "carried_limits"}) or
                (len(parts) >= 3 and parts[0] == "evidence" and parts[2] in {"claim", "quote", "payload"}) or
                (len(parts) >= 4 and parts[0] in {"upstream", "materials"} and parts[2] == "payload"))


def _citable_value(value) -> bool:
    return value is not None and (not isinstance(value, (str, list, dict)) or bool(value))


def _valid_ref(reference: str, packet: dict, *, evidence_ids=None) -> bool:
    # Resolve a valid scoped pointer directly. Rewalking every evidence record
    # for each artifact citation makes receipt replay quadratic in packet size.
    if reference.startswith("packet:/") and reference != "packet:/":
        parts = [part.replace("~1", "/").replace("~0", "~") for part in reference[len("packet:/"):].split("/")]
        if _material_path(parts):
            value = packet
            try:
                for key in parts:
                    value = value[int(key)] if isinstance(value, list) else value[key]
                if _citable_value(value):
                    return True
            except (KeyError, IndexError, TypeError, ValueError):
                pass
    # Preserve exact evidence-ID acceptance, including unusual IDs that happen
    # to use pointer syntax, and the caller's already scoped evidence inventory.
    return reference in (_evidence_ids(packet) if evidence_ids is None else evidence_ids)


def _validate_or_complete_references(db, client, raw, criteria, packet, *, job_id, operation_id=None, arbiter=False):
    return _validate_output(raw, criteria, packet, arbiter=arbiter)


def _validate_output(raw: Any, criteria: Sequence[str], packet: dict, *, arbiter: bool) -> dict:
    from .references import normalize_review_output
    raw = normalize_review_output(raw, packet)
    if not arbiter:
        from .repair_routing import normalize_review_output as normalize_repair_routing
        raw = normalize_repair_routing(raw, packet)
    from .repair_routing import ROUTING_PROTOCOLS
    top_level = {"items", "carried_limits"}
    if packet.get('review_routing_protocol') in ROUTING_PROTOCOLS:
        top_level.add('repair_routing')
    if (not isinstance(raw, dict) or "items" not in raw or
            not set(raw) <= ({"items"} if arbiter else top_level) or
            not isinstance(raw["items"], dict)):
        _fail("review_output_invalid", "Response contains fields outside its frozen Review protocol")
    if set(raw["items"]) != set(criteria):
        _fail("review_output_invalid", "Review must cover the exact assigned criteria")
    evidence_ids = _evidence_ids(packet)
    for criterion, item in raw["items"].items():
        fields = {"decision", "reason", "evidence_refs"} if arbiter else {
            "verdict", "reason", "evidence_ids", "required_changes"}
        delivery = not arbiter and criterion.startswith("review_output:")
        field_changes = not arbiter and (packet.get('change_context') or {}).get('protocol') == 'review-field-changes/v1'
        from .rubrics import check_for as rubric_for, validate_finding
        rubric = not arbiter and rubric_for(packet, criterion)
        if rubric: fields |= {'rubric', 'artifact_refs'}
        if delivery:
            fields |= {"review_refs", "artifact_refs"}
        if field_changes: fields.add('artifact_refs')
        if not isinstance(item, dict) or set(item) != fields:
            _fail("review_output_invalid", f"Invalid fields for {criterion}")
        if not isinstance(item["reason"], str) or not item["reason"].strip():
            _fail("review_output_invalid", f"A reason is required for {criterion}")
        if arbiter:
            refs = item["evidence_refs"]
            if (item["decision"] not in {"upheld", "dismissed", "unresolved"} or not isinstance(refs, list) or
                    any(not isinstance(ref, str) or not _valid_ref(ref, packet) for ref in refs) or
                    (item["decision"] == "dismissed" and not refs)):
                _fail("review_output_invalid", f"Invalid or unsupported arbitration for {criterion}")
        else:
            from .references import finding_reference_domains
            refs = item["evidence_ids"]
            if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                _fail("review_output_invalid", f"Invalid finding references for {criterion}")
            allowed, required = finding_reference_domains(packet, criterion, evidence_ids=evidence_ids,
                packet_refs={ref for ref in refs if _valid_ref(ref, packet, evidence_ids=evidence_ids)})
            if (item["verdict"] not in VERDICTS or not set(refs) <= allowed or
                    (item["verdict"] == "pass" and required is not None and not required.intersection(refs)) or
                    not isinstance(item["required_changes"], list) or
                    any(not isinstance(change, str) or not change.strip() for change in item["required_changes"]) or
                    (item["verdict"] == "pass" and item["required_changes"])):
                _fail("review_output_invalid", f"Contradictory or invalid finding for {criterion}")
            from .design_oversight import NOVELTY_CRITERION, novelty_sources
            if (criterion == NOVELTY_CRITERION and item["verdict"] in {"pass", "misaligned"}
                    and not novelty_sources(packet).intersection(refs)):
                _fail("review_output_invalid", "Novelty acceptance or duplication requires admitted related work")
            if rubric:
                validate_finding(item, packet, criterion=criterion)
            if field_changes and not rubric:
                refs = item['artifact_refs']
                if (not isinstance(refs,list) or any(not isinstance(ref,str) or not ref.startswith('packet:/target/payload/')
                    or not _valid_ref(ref,packet) for ref in refs) or item['verdict']!='pass' and not refs):
                    _fail('review_output_invalid','Non-pass findings need current in-scope artifact field references')
            if delivery:
                reviews, artifacts = item["review_refs"], item["artifact_refs"]
                if (not isinstance(reviews, list) or not isinstance(artifacts, list)
                        or any(not isinstance(ref, str) or ref not in raw["items"] or ref.startswith("review_output:") for ref in reviews)
                        or any(not isinstance(ref, str) or not ref.startswith("packet:/target/payload/") or not _valid_ref(ref, packet) for ref in artifacts)
                        or item["verdict"] == "pass" and (not reviews or not artifacts)):
                    _fail("review_output_invalid", "Review delivery needs actual scientific findings and target-field references")
    if not arbiter:
        limits = raw.get("carried_limits", [])
        current = REQUIREMENT_TRANSITIONS.index(TRANSITIONS[packet["target"]["kind"]])
        if not isinstance(limits, list):
            _fail("review_output_invalid", "Future carried_limits must be a list")
        for limit in limits:
            from .rubrics import staged
            stage_duties = staged(packet)
            typed = packet.get('review_purpose') == 'plan_design/v1' or stage_duties
            fields = ({'text', 'required_by', 'evidence_refs'} | ({'verification_stage'} if typed else set())
                      | ({'responsible_version'} if stage_duties else set()))
            ready = (typed and packet['target']['kind'] == 'experiment_plan' and isinstance(limit, dict)
                     and limit.get('verification_stage') in {'preparation', 'execution'})
            if (not isinstance(limit, dict) or set(limit) != fields or
                    (stage_duties and limit.get('responsible_version') not in
                     {v['version_id'] for v in [packet['target'], *packet.get('upstream', [])]}) or
                    (typed and limit.get('verification_stage') not in {'design', 'preparation', 'execution'}) or
                    not isinstance(limit["text"], str) or len(limit["text"].strip()) < 3 or
                    limit["required_by"] not in REQUIREMENT_TRANSITIONS or
                    REQUIREMENT_TRANSITIONS.index(limit["required_by"]) < current or
                    (REQUIREMENT_TRANSITIONS.index(limit["required_by"]) == current and not ready) or
                    not isinstance(limit["evidence_refs"], list) or not limit["evidence_refs"] or
                    any(not isinstance(ref, str) or not _valid_ref(ref, packet) for ref in limit["evidence_refs"])):
                _fail("review_output_invalid", "A carried limit needs a later transition and existing packet evidence")
    return raw


_DETERMINISTIC_INVALID_OUTPUT_CODES = frozenset({
    "output_contract_blocked",
    "review_output_invalid",
    "model_json_shape",
    "invalid_model_output",
    "model_output_truncated",
    "response_model_mismatch",
})

_DETERMINISTIC_UNAVAILABLE_CODES = frozenset({
    "model_context_exceeded",
    "capacity_recovery_exhausted",
    "model_http_error",
    "provider_http_error",
    "authentication_error",
    "invalid_api_key",
    "credential_missing",
    "model_not_ready",
    "invalid_provider",
    "circuit_breaker_open",
    "not_sent",
    "not_sent_retry_exhausted",
    "model_retry_exhausted",
    "operation_profile_not_authorized",
    "output_capability_invalid",
    "capacity_override",
})


def _attempt_has_captured_raw(conn, operation_id: str, attempt_number: int) -> bool:
    if not _has_table(conn, "execution_raw_responses"):
        return False
    cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_raw_responses)")}
    if "attempt_number" in cols:
        return (
            _row(
                conn,
                "SELECT 1 FROM execution_raw_responses WHERE operation_id=? AND attempt_number=? LIMIT 1",
                (operation_id, attempt_number),
            )
            is not None
        )
    return (
        _row(
            conn,
            "SELECT 1 FROM execution_raw_responses WHERE operation_id=? LIMIT 1",
            (operation_id,),
        )
        is not None
    )


def _has_unsettled_transport_attempt(conn, call_ids: list[str], *, calls: list[dict] | None = None) -> bool:
    """True when any attempt is genuinely in-flight or outcome_unknown without a captured raw response."""
    has_attempts = _has_table(conn, "execution_attempts")
    has_ops = _has_table(conn, "execution_operations")
    op_ids: set[str] = set()
    if has_ops and call_ids:
        marks = ",".join("?" for _ in call_ids)
        op_ids = {
            r["operation_id"]
            for r in _rows(conn, f"SELECT operation_id FROM execution_operations WHERE operation_id IN ({marks})", tuple(call_ids))
        }
    if has_attempts and call_ids:
        for cid in call_ids:
            for att in _rows(
                conn,
                "SELECT number, transport_status FROM execution_attempts WHERE operation_id=? ORDER BY number",
                (cid,),
            ):
                if att.get("transport_status") in {"dispatching", "outcome_unknown"}:
                    if not _attempt_has_captured_raw(conn, cid, int(att.get("number") or 0)):
                        return True
    if calls:
        for call in calls:
            cid = call.get("call_id")
            if cid in op_ids and has_attempts:
                continue
            if call.get("phase") in {"dispatching", "unknown"}:
                return True
    return False


def _has_captured_2xx_raw(conn, call_ids: list[str]) -> bool:
    if not call_ids or not _has_table(conn, "execution_raw_responses"):
        return False
    if _has_unsettled_transport_attempt(conn, call_ids):
        return False
    for cid in call_ids:
        raw_row = _row(conn, "SELECT raw_json FROM execution_raw_responses WHERE operation_id=? ORDER BY rowid DESC LIMIT 1", (cid,))
        if not raw_row or not raw_row.get("raw_json"):
            return False
        try:
            raw_obj = json.loads(raw_row["raw_json"])
        except ValueError:
            return False
        status_code = raw_obj.get("status_code")
        if not isinstance(status_code, int) or not (200 <= status_code < 300):
            return False
    return True


def _is_confirmed_unbilled(conn, call_ids: list[str]) -> bool:
    """True only when every operation is confirmed never-sent/unbilled with zero settled or held microusd."""
    if not call_ids or not _has_table(conn, "execution_operations"):
        return False
    from ..execution.operations import OperationService
    operations = OperationService(conn)
    for cid in call_ids:
        op = operations.get(cid)
        if op is None or op.get("raw") is not None:
            return False
        attempts = op.get("attempts") or []
        if any(a.get("transport_status") in {"dispatching", "outcome_unknown", "response_captured"} for a in attempts):
            return False
        if sum(int(a.get("cost_microusd") or 0) for a in attempts) != 0:
            return False
        if sum(int(a.get("held_microusd") or 0) for a in attempts) != 0:
            return False
        if any(a.get("billing_status") not in {"not_due", "not_reserved"} for a in attempts):
            return False
    return True


def _captured_http_error(conn, call_ids: list[str]) -> bool:
    """True when every call in the slot captured a terminal non-2xx HTTP error response and has no unsettled attempt."""
    if not call_ids or not _row(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_raw_responses'"):
        return False
    if _has_unsettled_transport_attempt(conn, call_ids):
        return False
    for cid in call_ids:
        raw_row = _row(conn, "SELECT raw_json FROM execution_raw_responses WHERE operation_id=? ORDER BY rowid DESC LIMIT 1", (cid,))
        if not raw_row or not raw_row.get("raw_json"):
            return False
        try:
            raw_obj = json.loads(raw_row["raw_json"])
        except ValueError:
            return False
        status_code = raw_obj.get("status_code")
        if not isinstance(status_code, int) or status_code < 400:
            return False
    return True


def _attempts(conn, bundle_id: str) -> list[dict]:
    rows = _rows(conn, "SELECT * FROM research_review_attempts WHERE bundle_id=? ORDER BY created_at,attempt_id",
                 (bundle_id,))
    result = [{**row, "result": json.loads(row["result_json"]) if row["result_json"] else None,
               "call_ids": json.loads(row["call_ids_json"])} for row in rows]
    bundle_row = _row(conn, "SELECT policy_json FROM research_review_bundles WHERE bundle_id=?", (bundle_id,))
    resilient = bool(bundle_row and json.loads(bundle_row["policy_json"] or "{}").get("panel_resilience") == PANEL_RESILIENCE_PROTOCOL)
    recoveries_by_attempt: dict[str, dict] = {}
    if _has_table(conn, "research_commands"):
        for cmd in _rows(conn, "SELECT result_json FROM research_commands WHERE kind='review_recovery' ORDER BY rowid DESC"):
            rec = json.loads(cmd["result_json"] or "{}")
            aid = rec.get("attempt_id")
            if aid and aid not in recoveries_by_attempt:
                recoveries_by_attempt[aid] = rec
    has_legacy_rec = _has_table(conn, "research_review_recoveries")
    for item in result:
        rec = recoveries_by_attempt.get(item["attempt_id"])
        if rec is not None:
            item.update(
                original_status=item["status"],
                status="complete",
                recovery_id=rec["recovery_id"],
                recovery_job_id=rec["job_id"],
                recovery_receipt=rec["receipt"],
                result=rec["result"],
                call_ids=[rec["operation_id"]],
            )
            continue
        if has_legacy_rec:
            recovered = _row(conn, "SELECT * FROM research_review_recoveries WHERE attempt_id=? ORDER BY rowid DESC LIMIT 1",
                             (item["attempt_id"],))
            if recovered:
                item.update(original_status=item["status"], status="complete", recovery_id=recovered["recovery_id"],
                            recovery_job_id=recovered["job_id"], recovery_receipt=json.loads(recovered["receipt_json"]),
                            result=json.loads(recovered["result_json"]), call_ids=[recovered["operation_id"]])
                continue
        if resilient and item["status"] == "unknown":
            call_ids = item.get("call_ids") or []
            if not _has_unsettled_transport_attempt(conn, call_ids):
                if _captured_http_error(conn, call_ids):
                    item.update(original_status="unknown", status="unavailable")
                elif item.get("error_code") in _DETERMINISTIC_INVALID_OUTPUT_CODES and _has_captured_2xx_raw(conn, call_ids):
                    item.update(original_status="unknown", status="invalid_output")
                elif item.get("error_code") in {"operation_not_processed", "output_not_processed"} and _is_confirmed_unbilled(conn, call_ids):
                    item.update(original_status="unknown", status="unavailable")
    return result


DISPATCH_PROTOCOL = "edara.operation-journal-before-send/v1"


def _dispatches(conn, attempt_id):
    found = []
    seen = set()
    if _has_table(conn, "research_commands"):
        for cmd in _rows(
            conn,
            "SELECT result_json FROM research_commands WHERE kind='review_dispatch' "
            "AND json_extract(result_json,'$.attempt_id')=? ORDER BY rowid",
            (attempt_id,),
        ):
            rec = json.loads(cmd["result_json"] or "{}")
            did = rec.get("dispatch_id")
            if did and did not in seen:
                seen.add(did)
                found.append(rec)
    if _has_table(conn, "research_review_dispatches"):
        for item in _rows(conn, "SELECT * FROM research_review_dispatches WHERE attempt_id=? ORDER BY rowid", (attempt_id,)):
            if item["dispatch_id"] not in seen:
                seen.add(item["dispatch_id"])
                found.append({**item, "binding": json.loads(item["binding_json"])})
    return found


def _slot_calls(conn, attempt):
    jobs = {attempt["job_id"], *(item["job_id"] for item in _dispatches(conn, attempt["attempt_id"]))}
    return _calls_for_jobs(conn, jobs)


def _record_dispatch(conn, attempt_id, job_id, context, request, profile, proof):
    from ..execution.service import RuntimeService
    execution = RuntimeService(conn).get_execution(context["execution_id"])
    binding = {"protocol": DISPATCH_PROTOCOL, "request": request, "profile": profile,
               "recovery_policy": execution["config"]["recovery_policy"],
               "owner_token": context["owner_token"], "control_revision": context["control_revision"], "proof": proof}
    digest_val = _sha([attempt_id, job_id])
    identity = "rrd-" + digest_val[:32]
    stamp = now()
    record = {
        "dispatch_id": identity,
        "attempt_id": attempt_id,
        "job_id": job_id,
        "execution_id": context["execution_id"],
        "binding": binding,
        "created_at": stamp,
    }
    conn.execute(
        "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (f"review_dispatch:{digest_val}", _sha(record), "review_dispatch", job_id, _json(record), stamp),
    )


def _is_verified_fallback_call(conn, attempt: dict, call: dict, request: dict) -> bool:
    parent_jid, fb_of = _fallback_child_info(conn, call.get("job_id"))
    if parent_jid != attempt.get("job_id") or not fb_of:
        return False
    if not _has_table(conn, "execution_operations"):
        return False
    origin = _row(conn, "SELECT job_id FROM execution_operations WHERE operation_id=?", (fb_of,))
    if not origin or origin.get("job_id") != attempt["job_id"]:
        return False
    from ..execution.operations import get_continuation
    if get_continuation(conn, call["call_id"], attempt["job_id"]) is None:
        return False
    req_pair = {"system": request.get("system"), "user": request.get("user")}
    return any(
        item.get("job_id") == attempt["job_id"]
        and (item.get("binding") or {}).get("request") == req_pair
        for item in _dispatches(conn, attempt["attempt_id"])
    )


def _profile_matches_attempt(conn, attempt: dict, op_profile: Any, *, call: dict | None = None, request: dict | None = None) -> bool:
    profile_hash, family = _profile_identity(op_profile)
    if profile_hash == attempt["config_hash"] and family == attempt["model_family"]:
        return True
    for item in _dispatches(conn, attempt["attempt_id"]):
        if item.get("job_id") != attempt["job_id"]:
            continue
        fb_profiles = (item.get("binding") or {}).get("proof", {}).get("fallback_profiles") or []
        for fb in fb_profiles:
            try:
                fb_hash, fb_family = _profile_identity(fb)
            except Exception:
                continue
            if fb_hash == profile_hash and fb_family == family:
                if call is None or call.get("job_id") == attempt["job_id"]:
                    return True
                if request is not None and _is_verified_fallback_call(conn, attempt, call, request):
                    return True
    return False


def _dispatch_identity(conn, attempt, call, request):
    if call["job_id"] == attempt["job_id"]:
        return True
    if _is_verified_fallback_call(conn, attempt, call, request):
        return True
    dispatch = next((item for item in _dispatches(conn, attempt["attempt_id"])
                     if item["job_id"] == call["job_id"]), None)
    if not dispatch or not attempt.get("recovery_id"):
        return False
    binding = dispatch["binding"]
    return (binding.get("protocol") == DISPATCH_PROTOCOL and
            binding.get("proof", {}).get("kind") == "never_started" and
            binding.get("request") == {"system": request.get("system"), "user": request.get("user")} and
            _profile_identity(binding["profile"]) == (attempt["config_hash"], attempt["model_family"]))


def _panel_resilience_state(bundle: dict, attempts: list[dict]) -> dict | None:
    """Evaluate bounded panel-resilience/v1 failover, degraded quorum, or conservative arbiter fallback.

    Preserves zero-blind-resend and frozen billing holds on `outcome_unknown` (status='unknown'):
    an unsettled `unknown` reviewer attempt is NEVER resent, yet under panel-resilience/v1 it no
    longer fatally blocks independent standby failover or a completed 2/3 cross-family quorum.
    If the arbiter itself fails or times out after reviewers completed, conservatively uphold
    non-pass reviewer findings (triggering author revision, never auto-passing).
    """
    policy = bundle["policy"]
    version = policy.get("policy_version", POLICY_VERSION)
    required = reviewer_count(bundle["stage"], version)
    standby_cfg = policy.get("standby_reviewers") or []
    if policy.get("panel_resilience") != PANEL_RESILIENCE_PROTOCOL:
        return None
    if required < 3 and not standby_cfg:
        return None
    primary_ids = {item["reviewer_id"] for item in policy.get("reviewers", [])}
    reviewer_attempts = [row for row in attempts if row["role"] == "reviewer"]
    complete = [row for row in reviewer_attempts if row["status"] == "complete"]
    # Only genuinely in-flight `reserved` attempts block evaluation.
    in_flight = [row for row in attempts if row["status"] == "reserved"]
    if in_flight:
        return None
    reviewer_unknown = [row for row in reviewer_attempts if row["status"] == "unknown"]
    arbiter_failures = [row for row in attempts if row["role"] == "arbiter" and row["status"] not in {"complete", "reserved"}]
    failed = [row for row in reviewer_attempts if row["status"] not in {"complete", "reserved", "unknown"}]
    if not failed and not reviewer_unknown and not arbiter_failures:
        return None
    attempted_ids = {row["reviewer_id"] for row in reviewer_attempts}
    all_primary_attempted = primary_ids <= attempted_ids
    norm_author = normalize_model_family(policy.get("author_model_family"))
    cross_ok = (not norm_author or any(normalize_model_family(row["model_family"]) != norm_author for row in complete))
    failed_seats = [
        {"attempt_id": row["attempt_id"], "reviewer_id": row["reviewer_id"],
         "model_family": row["model_family"], "status": row["status"],
         "error_code": row["error_code"]}
        for row in [*failed, *reviewer_unknown]
    ]
    failed_arbiter = [
        {"attempt_id": row["attempt_id"], "reviewer_id": row["reviewer_id"],
         "model_family": row["model_family"], "status": row["status"],
         "error_code": row["error_code"]}
        for row in arbiter_failures
    ]
    arbiter_meta = {"arbiter_fallback": True, "failed_arbiter": failed_arbiter} if failed_arbiter else {}
    if len(complete) == required and cross_ok:
        standby_seats = [
            {"attempt_id": row["attempt_id"], "reviewer_id": row["reviewer_id"],
             "model_family": row["model_family"]}
            for row in complete if row["reviewer_id"] not in primary_ids
        ]
        if standby_seats or failed_seats:
            return {
                "protocol": PANEL_RESILIENCE_PROTOCOL,
                "mode": "standby_failover",
                "completed_reviewers": len(complete),
                "required_reviewers": required,
                "failed_seats": failed_seats,
                "standby_seats": standby_seats,
                **arbiter_meta,
            }
        return {
            "protocol": PANEL_RESILIENCE_PROTOCOL,
            "mode": "arbiter_fallback",
            "completed_reviewers": len(complete),
            "required_reviewers": required,
            "failed_seats": [],
            **arbiter_meta,
        }
    if required >= 3 and len(complete) == required - 1 and len(complete) >= 2 and all_primary_attempted and cross_ok:
        return {
            "protocol": PANEL_RESILIENCE_PROTOCOL,
            "mode": "degraded_quorum",
            "completed_reviewers": len(complete),
            "required_reviewers": required,
            "failed_seats": failed_seats,
            **arbiter_meta,
        }
    remaining_primary = len(primary_ids - attempted_ids)
    standby_ids = {item["reviewer_id"] for item in standby_cfg}
    remaining_standby = len(standby_ids - attempted_ids)
    min_quorum = max(2, required - 1) if required >= 3 else required
    if (not all_primary_attempted or remaining_standby > 0) and (
            len(complete) + remaining_primary + remaining_standby >= min_quorum):
        return {
            "protocol": PANEL_RESILIENCE_PROTOCOL,
            "mode": "in_progress",
            "completed_reviewers": len(complete),
            "required_reviewers": required,
            "failed_seats": failed_seats,
        }
    return None


def _findings(bundle: dict, attempts: list[dict]) -> tuple[dict, list[str], list[str]]:
    reviewers = [row for row in attempts if row["role"] == "reviewer" and row["status"] == "complete"]
    items, conflicts, consensus_blockers = {}, [], []
    required = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
    panel = _panel_resilience_state(bundle, attempts)
    if len(reviewers) != required and not (panel and panel["mode"] == "degraded_quorum"):
        return items, conflicts, consensus_blockers
    from .repair_routing import ROUTING_PROTOCOLS
    for criterion in bundle["policy"]["required_criteria"]:
        votes = []
        for row in reviewers:
            vote = {"reviewer_id": row["reviewer_id"], **row["result"]["items"][criterion]}
            if bundle["packet"].get('review_routing_protocol') in ROUTING_PROTOCOLS:
                vote["repair_routing"] = [
                    route for route in
                    (row["result"].get("repair_routing") or {}).get("blockers", [])
                    if route.get("criterion") == criterion
                ]
            votes.append(vote)
        verdicts = {vote["verdict"] for vote in votes}
        items[criterion] = {"votes": votes, "passed": verdicts == {"pass"}}
        if len(verdicts) > 1:
            conflicts.append(criterion)
        elif verdicts != {"pass"}:
            consensus_blockers.append(criterion)
    return items, conflicts, consensus_blockers


def _receipt_problem(conn, bundle: dict, attempts: list[dict]) -> str | None:
    """Scientific findings remain usable only with their actual settled, distinct requests."""
    seen = set()
    mode = bundle["policy"].get("mode")
    for attempt in attempts:
        if attempt["status"] != "complete":
            continue
        try:
            system = _frozen_system(bundle, attempt["role"], reviewer_id=attempt.get("reviewer_id"))
        except FrameworkError as error:
            return error.code
        if not attempt["call_ids"]:
            return "review_call_missing"
        if not _row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (attempt["job_id"],)):
            return "review_job_missing"
        for call_id in attempt["call_ids"]:
            if call_id in seen:
                return "review_call_not_independent"
            seen.add(call_id)
            call = _call_by_id(conn, call_id)
            if call is None:
                return "review_call_missing"
            if mode and call["provider"] != mode:
                return "review_call_mode"
            try:
                request = json.loads(call["request_json"])
                delivered = json.loads(request["user"])
            except (ValueError, KeyError, TypeError):
                return "review_request_unbound"
            if not _dispatch_identity(conn, attempt, call, request):
                return "review_call_identity"
            if (request.get("system") != system or not isinstance(delivered, dict) or
                    delivered.get("packet") != bundle["packet"] or delivered.get("stage") != bundle["stage"] or
                    delivered.get("role") != attempt["role"]):
                return "review_request_unbound"
            from ..execution.operations import OperationService
            operations = OperationService(conn)
            operation = operations.get(call_id)
            if operation is not None:
                try:
                    if not _profile_matches_attempt(conn, attempt, operation["profile"], call=call, request=request):
                        return "review_profile_mismatch"
                    from ..execution.correction import consumed_output_receipt
                    receipt = consumed_output_receipt(conn, call_id,
                        job_id=attempt.get("recovery_job_id", attempt["job_id"]))
                    criteria = list(attempt["result"]["items"]) if attempt["role"] == "arbiter" else bundle["policy"]["required_criteria"]
                    output = _validate_output(receipt["result"], criteria, bundle["packet"], arbiter=attempt["role"] == "arbiter")
                    if output != attempt["result"]:
                        return "review_response_unbound"
                    saved = attempt.get("recovery_receipt")
                    if saved and any(saved[key] != receipt[key] for key in ("raw_id", "processing_id", "raw_hash")):
                        return "review_response_unbound"
                except FrameworkError as error:
                    return error.code
            elif mode == "live":
                return "review_profile_unbound"
            elif call["phase"] not in {"received", "fake"}:
                return "review_call_unsettled"
    return None


@memoized_read
def evaluate_bundle(conn: sqlite3.Connection, bundle_id: str) -> dict:
    """Derive review findings only. The research service owns stage eligibility and promotion."""
    bundle = get_bundle(conn, bundle_id)
    result = {"bundle_id": bundle_id, "status": "unavailable", "blocking_reasons": [],
              "open_requirements": [], "carried_limits": [], "review_ids": [], "items": {}}
    if bundle is None:
        return {**result, "blocking_reasons": ["review_bundle_missing"]}
    required = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
    result.update(review_policy_version=bundle["policy"].get("policy_version", POLICY_VERSION),
                  required_reviewers=required, completed_reviewers=0, review_completed=False,
                  advisory_findings=[],
                  review_routing_protocol=bundle["packet"].get('review_routing_protocol'))
    result.update(job_id=bundle["job_id"], binding=bundle["binding"],
                  carried_limits=bundle["packet"].get("carried_limits", []))
    if bundle["status"] == "unavailable":
        return {**result, "blocking_reasons": ["review_job_missing"]}
    attempts = _attempts(conn, bundle_id)
    result["review_ids"] = [item["attempt_id"] for item in attempts if item["status"] == "complete"]
    failures = [item for item in attempts if item["status"] not in {"complete", "reserved"}]
    receipt_problem = _receipt_problem(conn, bundle, attempts)
    if receipt_problem:
        return {**result, "blocking_reasons": [receipt_problem]}
    completed = sum(item["status"] == "complete" and item["role"] == "reviewer" for item in attempts)
    panel = _panel_resilience_state(bundle, attempts)
    resilient_quorum = bool(panel and panel["mode"] in {"standby_failover", "degraded_quorum", "arbiter_fallback"})
    result.update(completed_reviewers=completed, review_completed=(completed == required or resilient_quorum))
    if panel and panel["mode"] == "in_progress":
        return {**result, "status": "pending", "blocking_reasons": ["review_incomplete"]}
    if failures and not resilient_quorum:
        result["blocking_reasons"] = [item["error_code"] or item["status"] for item in failures]
        return result
    if panel and panel["mode"] == "standby_failover":
        result["panel_resilience"] = panel
    elif panel and panel["mode"] == "degraded_quorum":
        result["panel_degradation"] = panel
    if panel and panel.get("arbiter_fallback"):
        result["arbiter_fallback"] = panel.get("failed_arbiter") or []
    limits = list(result["carried_limits"])
    limit_ids = {item.get("requirement_id") for item in limits}
    if panel and panel["mode"] == "degraded_quorum":
        failed_desc = ", ".join(
            f"{seat['reviewer_id']}({seat['model_family']}:{seat['error_code'] or seat['status']})"
            for seat in panel["failed_seats"]
        )
        identity = "rql-" + _sha([bundle_id, PANEL_RESILIENCE_PROTOCOL, failed_desc])[:24]
        if identity not in limit_ids:
            explicit_transition = bundle["policy"].get("degraded_quorum_transition")
            degraded_required_by = (
                str(explicit_transition)
                if explicit_transition in REQUIREMENT_TRANSITIONS
                else (
                    "plan_to_execution"
                    if bundle["stage"] in {"proposal", "experiment_plan"}
                    else TRANSITIONS[bundle["stage"]]
                )
            )
            degraded_verification_stage = (
                "preparation"
                if (explicit_transition or bundle["stage"] in {"proposal", "experiment_plan"})
                else "design"
            )
            limits.append({
                "requirement_id": identity,
                "text": f"degraded_panel_quorum ({panel['completed_reviewers']}/{panel['required_reviewers']}): unavailable review seat(s) {failed_desc}",
                "required_by": degraded_required_by,
                "verification_stage": degraded_verification_stage,
                "responsible_version": bundle["packet"]["target"]["version_id"],
                "source_ref": bundle_id,
            })
            limit_ids.add(identity)
    for attempt in attempts:
        if attempt["status"] != "complete" or attempt["role"] != "reviewer":
            continue
        from .rubrics import future_limits
        for derived in future_limits(attempt):
            if derived['requirement_id'] not in limit_ids:
                limits.append(derived); limit_ids.add(derived['requirement_id'])
        if is_light(bundle["policy"].get("policy_version")):
            from .policy import source_conditional_carry
            for criterion, item in attempt["result"].get("items", {}).items():
                if not source_conditional_carry(bundle["stage"], criterion, item.get("verdict"), bundle["packet"], finding=item):
                    continue
                identity = "rql-" + _sha([attempt["attempt_id"], criterion, item])[:24]
                if identity not in limit_ids:
                    limits.append({
                        "requirement_id": identity,
                        "text": criterion + ": " + "; ".join(item["required_changes"]),
                        "required_by": "method_to_proposal",
                        "verification_stage": "design",
                        "responsible_version": bundle["packet"]["target"]["version_id"],
                        "source_ref": attempt["attempt_id"],
                    })
                    limit_ids.add(identity)
        for limit in attempt["result"].get("carried_limits", []):
            identity = "rql-" + _sha([attempt["attempt_id"], limit["text"], limit["required_by"]]
                                    + ([limit['verification_stage']] if 'verification_stage' in limit else [])
                                    + ([limit['responsible_version']] if 'responsible_version' in limit else []))[:24]
            if identity not in limit_ids:
                limits.append({"requirement_id": identity, "text": limit["text"],
                               "required_by": limit["required_by"], "source_ref": attempt["attempt_id"],
                               **({'responsible_version': limit['responsible_version']} if 'responsible_version' in limit else {}),
                               **({'verification_stage': limit['verification_stage']} if 'verification_stage' in limit else {})})
                limit_ids.add(identity)
    result["carried_limits"] = limits
    if any(item["status"] == "reserved" for item in attempts):
        return {**result, "status": "pending", "blocking_reasons": ["review_attempt_unsettled"]}
    if is_light(bundle["policy"].get("policy_version")):
        evaluated = _light_assessment(bundle, attempts, result)
        return _apply_substance_before_style_gate(bundle, evaluated)
    if any(item["role"] == "reviewer" and item["status"] == "complete"
           and any(key.startswith("review_output:") and finding["verdict"] != "pass"
                   for key, finding in item["result"]["items"].items()) for item in attempts):
        return {**result, "blocking_reasons": ["review_output_requirements_incomplete"]}
    items, conflicts, consensus = _findings(bundle, attempts)
    result["items"] = items
    if not items:
        if attempts and all(item["status"] == "complete" for item in attempts):
            return {**result, "status": "pending", "blocking_reasons": ["review_incomplete"]}
        job = _row(conn, "SELECT error FROM jobs WHERE job_id=?", (bundle["job_id"],))
        return {**result, "status": "unavailable" if job and job["error"] else "pending",
                "blocking_reasons": [job["error"] if job and job["error"] else "review_incomplete"]}
    arbitration = next((row for row in attempts if row["role"] == "arbiter" and row["status"] == "complete"), None)
    if arbitration:
        for criterion, resolution in arbitration["result"]["items"].items():
            items[criterion]["arbitration"] = resolution
            items[criterion]["passed"] = resolution["decision"] == "dismissed"
    if all(item["passed"] for item in items.values()):
        return _apply_substance_before_style_gate(bundle, {**result, "status": "pass"})
    unresolved = [criterion for criterion, item in items.items() if not item["passed"]]
    result["blocking_reasons"] = unresolved
    result["open_requirements"] = [criterion.removeprefix("requirement:") for criterion in unresolved
                                   if criterion.startswith("requirement:")]
    if conflicts and not consensus and bundle["policy"].get("arbiter") and arbitration is None and not (panel and panel.get("arbiter_fallback")):
        return {**result, "status": "pending", "blocking_reasons": ["arbitration_required", *unresolved]}
    verdicts = {vote["verdict"] for criterion in unresolved for vote in items[criterion]["votes"]}
    if any(items[key].get("arbitration", {}).get("decision") == "unresolved" for key in unresolved):
        status = "insufficient"
    elif "misaligned" in verdicts:
        status = "blocked"
    elif "insufficient" in verdicts:
        status = "insufficient"
    else:
        status = "needs_revision"
    return _apply_substance_before_style_gate(bundle, {**result, "status": status})


_NEGATION_LOOKBACK_RE = re.compile(
    r"(?:^|[.;:!?]\s*|\b)(?:"
    r"(?:no|not(?!\s+(?:only|just|merely|simply)\b)|without|zero|never|neither|nor)"
    r"(?!\s+(?:address|addressed|addressing|resolve|resolved|resolving|mitigate|mitigated|mitigating|"
    r"fix|fixed|fixing|check|checked|checking|evaluate|evaluated|evaluating|"
    r"verify|verified|verifying|validate|validated|validating|test|tested|testing|"
    r"control|controlled|controlling|correct|corrected|correcting|"
    r"eliminate|eliminated|eliminating|remove|removed|removing|"
    r"handle|handled|handling|remedy|remedied|remedying)\b)|"
    r"free\s+of|absence\s+of|lack\s+of|"
    r"(?<!\bnot\s)(?<!\bnever\s)(?<!\bwithout\s)(?<!\bcannot\s)"
    r"(?<!\bdidn't\s)(?<!\bdoesn't\s)(?<!\bdon't\s)(?<!\bshould\s)(?<!\bmust\s)"
    r"(?<!\bfailed\sto\s)(?<!\bfails\sto\s)(?<!\bfail\sto\s)(?<!\bunable\sto\s)"
    r"(?:resolves?|resolved|addresses?|addressed|mitigates?|mitigated)|"
    r"(?:avoids?|avoided)(?!\s+(?:addressing|checking|evaluating|fixing|handling|resolving|mitigating|testing|discussing|mentioning|considering|explaining|correcting|investigating|verifying|validating|acknowledging|confronting|assessing|examining|measuring|controlling)\b)"
    r")\s+(?:(?!(?:only|just|merely|simply|address\w*|resolv\w*|mitigat\w*|fix\w*|check\w*|evaluat\w*|verif\w*|validat\w*|test\w*|control\w*|correct\w*|eliminat\w*|remov\w*|handl\w*|remed\w*)\b)[a-z]+\s+){0,4}$",
    re.IGNORECASE,
)

_NEGATED_RESOLUTION_PREFIX_RE = re.compile(
    r"\b(?:not|never|cannot|can't|couldn't|didn't|doesn't|don't|without|fail(?:s|ed)?\s+to|unable\s+to|should|must|need(?:s)?\s+to)\s+(?:[a-z]+\s+){0,2}$",
    re.IGNORECASE,
)

_HARD_DEFECT_NOUN_RE = re.compile(
    r"(?:\b(?:fatal|critical|major|severe|fundamental|serious|unresolvable|blocking|disqualifying|unsound)\s+"
    r"(?:flaw|flaws|defect|defects|gap|gaps|error|errors|contradiction|contradictions|omission|omissions|"
    r"mismatch|mismatches|confound|confounds|leakage|bias|failure|failures|shortcoming|shortcomings|"
    r"weakness|weaknesses|issue|issues|concern|concerns|limitation|limitations|problem|problems)\b|"
    r"\b(?:fabricated|hallucinated|invented|unverified)\s+"
    r"(?:claim|claims|citation|citations|result|results|evidence|data|metric|metrics|reference|references)\b)",
    re.IGNORECASE,
)

_HARD_DEFECT_ACTION_RE = re.compile(
    r"(?:\b(?:cannot|can\s+not|could\s+not|unable\s+to|impossible\s+to|fail(?:s|ed)?\s+to)\s+"
    r"(?:(?:be\s+)?(?:verified|substantiated|supported|justified|reproduced|falsified|validated|"
    r"established|grounded|accepted|approved|passed)|"
    r"pass|accept|approve|substantiate|support|justify|verify|reproduce|falsify|distinguish|meet|satisfy|"
    r"address|define|control|ground|validate|establish)\b|"
    r"\b(?:(?:does|do|did)\s+not|(?:doesn't|don't|didn't))\s+"
    r"(?:substantiate|support|justify|verify|reproduce|falsify|validate|establish|ground|"
    r"pass|satisfy|meet)\b|"
    r"\b(?:should|must)\s+(?:be\s+rejected|not\s+(?:be\s+)?(?:pass|accept|approve|accepted|approved|passed))\b)",
    re.IGNORECASE,
)

_SOFT_DEFECT_LACK_RE = re.compile(
    r"(?:\b(?:lack|lacks|lacking|absence)\s+(?:of\s+)?(?:a\s+|an\s+|any\s+|the\s+)?"
    r"(?:evidence|grounding|control|controls|baseline|baselines|comparison|comparisons|"
    r"falsification|definition|definitions|metric|metrics|validity|justification|support|validation|ablation|ablations)\b|"
    r"\b(?:missing|absent|omits|omitted|without)\s+(?:a\s+|an\s+|any\s+|the\s+)?"
    r"(?:(?:required|essential|critical|core|primary|key|valid|necessary)\s+)?"
    r"(?:control|controls|baseline|baselines|comparison|comparisons|evidence|grounding|"
    r"justification|support|validation|ablation|ablations)\b|"
    r"\b(?:missing|absent|omits|omitted|without)\s+(?:a\s+|an\s+|any\s+|the\s+)?"
    r"(?:required|essential|critical|core|primary|key|valid|necessary)\s+"
    r"(?:metric|metrics|definition|definitions|component|components)\b|"
    r"\bnot\s+(?:falsifiable|identifiable|grounded|reproducible|verifiable|verified|reproduced|validated|established|valid|supported|justified|met|satisfied|coherent|substantiated)\b|"
    r"\b(?:unsubstantiated|unverified|unjustified|unsupported|ungrounded)\b)",
    re.IGNORECASE,
)

_MINOR_SUGGESTION_RE = re.compile(
    r"\b(?:minor|cosmetic|stylistic|editorial|optional|non-blocking|nonblocking|would\s+strengthen|nice\s+to\s+have)\b",
    re.IGNORECASE,
)

_SOFT_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[.;!?]+|\b(?:however|but|although|though|while|whereas|yet)\b)",
    re.IGNORECASE,
)

_CONTRASTIVE_AVOIDANCE_RE = re.compile(
    r"\b(?:rather\s+than|instead\s+of|without|avoids?|avoiding|refrains?\s+from|"
    r"(?:does|do|did)\s+not|(?:doesn't|don't|didn't)|not|never|no)\s+"
    r"(?:(?:making|asserting|claiming|relying\s+on|rely\s+on|introducing|using|inventing|"
    r"fabricating|assuming|including|leaving|having|exhibiting|suffering\s+from|"
    r"citing|referencing|adding|admitting|presenting|reporting|providing|supplying|"
    r"emitting|outputting|generating|submitting|showing|"
    r"assert|claim|make|assume|invent|fabricate|introduce|cite|reference|present|report|provide|supply|emit|generate)\s+)?"
    r"(?:(?:[a-z-]+\s+){1,4}(?:or|nor)\s+)?"
    r"(?:(?:a|an|any|the|newer|new|future|external|additional|other|extra)\s+){0,2}$",
    re.IGNORECASE,
)

_FALSIFIER_CONTEXT_RE = re.compile(
    r"\b(?:falsif(?:ier|ication|ying|ied|y)|refut(?:e|es|ed|ation)|disconfirm(?:s|ed|ing|ation)?|"
    r"rejection|"
    r"(?:claim|hypothesis|mechanism|method|idea)\s+(?:is|will\s+be|would\s+be|to\s+be|gets?)\s+(?:[a-z]+\s+)?rejected|"
    r"reject(?:s|ed|ing)?\s+(?:the\s+)?(?:(?:central|primary|main|proposed|core|null)\s+)?(?:claim|hypothesis|mechanism|method|idea)|"
    r"stop(?:ping)?\s+(?:rule|rules|condition|conditions|criteria|criterion)|"
    r"decision\s+(?:rule|rules)|trigger(?:s|ed)?\s+when)\b",
    re.IGNORECASE,
)

_CONDITIONAL_CLAUSE_RE = re.compile(
    r"\b(?:if|when|whenever|unless|whether)\b",
    re.IGNORECASE,
)

_FALSIFIER_ENUM_RE = re.compile(
    r"(?:\b(?:falsification|failure|stop(?:ping)?|rejection|refutation|disconfirmation)\s+"
    r"(?:condition|conditions|criteria|criterion|mode|modes|rule|rules|test|tests|check|checks)"
    r"(?:\s+(?:covering|including|such\s+as|for|testing|checking|spanning|with|that|where)\b|\s*[:(])|"
    r"\b(?:test|tests|testing|check|checks|checking|detect|detects|detecting|evaluate|evaluates|evaluating|"
    r"determine|determines|determining|assess|assesses|assessing|probe|probes|probing|diagnose|diagnoses|diagnosing)\s+"
    r"(?:if|whether)\b)",
    re.IGNORECASE,
)

_CONTRASTIVE_PIVOT_RE = re.compile(
    r"\b(?:however|but|yet|although|though)\b",
    re.IGNORECASE,
)

_HONEST_DISCLOSURE_CONTEXT_RE = re.compile(
    r"(?:\b(?:gap(?:'s)?(?:\s+statement|\s+boundary(?:\s+condition)?)?|boundary(?:\s+condition|\s+rule)?|falsifier|limitations?|unknowns?)\b[^.;!?]{0,60}"
    r"\b(?:correctly|accurately|explicitly|honestly|appropriately|transparently|clearly)\s+"
    r"(?:notes?|acknowledges?|characterizes?|discloses?|states?|reflects?|preserves?|distinguishes?|documents?|lists?|identifies?|specifies?)\b|"
    r"\b(?:explicit(?:ly)?)\s+(?:boundary|rule|condition|caveat|qualification|limitation|statement|note)\s+that\b|"
    r"\b(?:correctly|accurately|explicitly|honestly|appropriately|transparently|also)\s+"
    r"(?:notes?|acknowledges?|characterizes?|discloses?|states?|specifies?|documents?|lists?|warns?)\s+"
    r"(?:that\b|(?:its\s+|the\s+|that\s+)?(?:limitations?|unknowns?|gaps?|what\s+(?:the\s+)?evidence\s+(?:does\s+and\s+)?does\s+not)\b)|"
    r"\b(?:cited|documented|reported|known|supplied|admitted)\s+(?:limitation|limitations|gap|gaps|caveat|caveats)\s+that\b|"
    r"\b(?:grounded\s+in|motivated\s+by|evidence\s+that|shows?\s+that|notes?\s+that|acknowledges?\s+that)\b[^.;!?]{0,200}"
    r"\b(?:prior|existing|previous|earlier)\s+(?:[a-z0-9_-]+\s+){0,2}"
    r"(?:work|works|studies|study|literature|methods?|baselines?|evaluations?|approaches?|experiments?)\b|"
    r"\b(?:offline\s+(?:prose|text|design|plan|review|stage)|prospective\s+(?:design|stage|stages|plan)|"
    r"external\s+(?:acquisition|access|execution|runtime|verification)\s+(?:receipt|check|checks|attestation|requirement|step)s?)\b)",
    re.IGNORECASE,
)


def _in_conditional_falsifier_or_disclosure(clause_before: str) -> bool:
    subclauses = _CONTRASTIVE_PIVOT_RE.split(clause_before)
    tail = subclauses[-1] if subclauses else clause_before
    if _CONDITIONAL_CLAUSE_RE.search(tail) and _FALSIFIER_CONTEXT_RE.search(tail):
        return True
    if _FALSIFIER_ENUM_RE.search(tail):
        return True
    if _HONEST_DISCLOSURE_CONTEXT_RE.search(tail):
        return True
    return False


def _has_unnegated_soft_defect(clause: str) -> bool:
    for match in _SOFT_DEFECT_LACK_RE.finditer(clause):
        before = clause[: match.start()]
        if _in_conditional_falsifier_or_disclosure(before):
            continue
        prefix = before[-80:]
        avoid_match = _CONTRASTIVE_AVOIDANCE_RE.search(prefix)
        if avoid_match:
            matched_prefix = avoid_match.group(0).lstrip().casefold()
            if matched_prefix.startswith(("avoid", "refrain")) and _NEGATED_RESOLUTION_PREFIX_RE.search(
                prefix[: avoid_match.start()]
            ):
                return True
            continue
        return True
    return False


_STOP_CONDITION_SUFFIX_RE = re.compile(
    r"^\s+(?:condition|conditions|mode|modes|rule|rules|criterion|criteria|"
    r"trigger|triggers|gate|gates|threshold|thresholds|fallback|fallbacks|"
    r"protocol|handling|policy|policies)\b",
    re.IGNORECASE,
)

_POSITIVE_SPEC_PREFIX_RE = re.compile(
    r"\b(?:defines?|specifies?|sets?|enforces?|includes?|commits?\s+to|"
    r"provides?|establishes?|incorporates?|reports?|triggers?|flags?)\b",
    re.IGNORECASE,
)


def _has_unnegated_match(
    pattern: re.Pattern[str],
    text: str,
    *,
    allow_negation_lookback: bool,
    allow_falsifier_or_disclosure: bool = False,
    allow_stop_condition_spec: bool = False,
) -> bool:
    for match in pattern.finditer(text):
        clause_start = max(
            text.rfind(".", 0, match.start()),
            text.rfind(";", 0, match.start()),
            text.rfind("!", 0, match.start()),
            text.rfind("?", 0, match.start()),
        )
        prefix = text[clause_start + 1 : match.start()]
        suffix = text[match.end() :]
        if allow_stop_condition_spec and _STOP_CONDITION_SUFFIX_RE.match(suffix) and _POSITIVE_SPEC_PREFIX_RE.search(prefix):
            continue
        if allow_falsifier_or_disclosure and _in_conditional_falsifier_or_disclosure(prefix):
            continue
        if allow_negation_lookback:
            tail = prefix[-60:]
            neg_match = _NEGATION_LOOKBACK_RE.search(tail)
            if neg_match:
                matched_text = neg_match.group(0).lstrip(".;:!? ").casefold()
                if matched_text.startswith(("resolve", "address", "mitigate")) and _NEGATED_RESOLUTION_PREFIX_RE.search(tail[:neg_match.start()]):
                    return True
                continue
        return True
    return False


def _vote_concern_acceptance_conflict(vote: dict) -> str | None:
    """Detect domain-agnostic structural or semantic concern-acceptance conflicts on a 'pass' vote."""
    if not isinstance(vote, dict) or vote.get("verdict") != "pass":
        return None
    if vote.get("required_changes"):
        return "misaligned"
    if any(vote.get(k) for k in ("blocking_concerns", "fatal_flaws", "blockers", "critical_issues")):
        return "misaligned"
    if vote.get("blocking") is True:
        return "misaligned"
    if vote.get("repair_routing"):
        return "misaligned"
    rubric = vote.get("rubric")
    if isinstance(rubric, dict):
        if rubric.get("level") in {"not_met", "major_gap", "pending"} or rubric.get("applicability") == "future":
            return "insufficient" if rubric.get("level") == "pending" else "misaligned"
    sub_assess = str(vote.get("substance_assessment") or "").strip().casefold()
    if sub_assess in {"not_met", "major_gap", "fail", "failed", "blocked", "insufficient", "misaligned"}:
        return "insufficient" if sub_assess == "insufficient" else "misaligned"

    reason = str(vote.get("reason") or "").strip()
    if not reason:
        return None
    hard_match = _has_unnegated_match(
        _HARD_DEFECT_NOUN_RE,
        reason,
        allow_negation_lookback=True,
        allow_falsifier_or_disclosure=True,
        allow_stop_condition_spec=True,
    ) or _has_unnegated_match(
        _HARD_DEFECT_ACTION_RE, reason, allow_negation_lookback=False, allow_falsifier_or_disclosure=True
    )
    if hard_match:
        return "misaligned"
    for clause in _SOFT_CLAUSE_SPLIT_RE.split(reason):
        if _has_unnegated_soft_defect(clause) and not _MINOR_SUGGESTION_RE.search(clause):
            return "insufficient"
    return None


def _apply_substance_before_style_gate(bundle: dict, evaluated: dict) -> dict:
    """Enforce deterministic Substance-before-Style gate before accepting 'pass'."""
    from ..design.rubrics import CORE_CRITERIA_BY_STAGE, substantive_blocking_criteria

    stage = bundle["stage"]
    packet = bundle.get("packet") or {}
    items = evaluated.get("items") or {}
    substantive = set(substantive_blocking_criteria(stage)) | {
        "rubric:" + cid for cid in CORE_CRITERIA_BY_STAGE.get(stage, ())
    }
    blockers = list(evaluated.get("blocking_reasons") or [])
    new_verdicts: set[str] = set()

    preflight = packet.get("preflight_audit") or {}
    if preflight.get("blocking_issues"):
        if "preflight_blocking_issues" not in blockers:
            blockers.append("preflight_blocking_issues")
        new_verdicts.add("misaligned")

    for criterion, item in items.items():
        votes = item.get("votes") or []
        dismissed = (item.get("arbitration") or {}).get("decision") == "dismissed"
        if criterion in substantive and not dismissed:
            nonpass = [v for v in votes if v.get("verdict") in {"partial", "insufficient", "misaligned"}]
            if nonpass or not item.get("passed", True):
                item["passed"] = False
                item["blocking"] = True
                if criterion not in blockers:
                    blockers.append(criterion)
                new_verdicts.update(v.get("verdict", "partial") for v in nonpass)
        if not dismissed:
            for vote in votes:
                conflict_verdict = _vote_concern_acceptance_conflict(vote)
                if conflict_verdict:
                    item["passed"] = False
                    item["blocking"] = True
                    if criterion not in blockers:
                        blockers.append(criterion)
                    new_verdicts.add(conflict_verdict)
        if criterion.startswith("rubric:") and not dismissed:
            for vote in votes:
                if vote.get("verdict") == "pass":
                    has_art = bool(vote.get("artifact_refs"))
                    needs_ev = criterion == "rubric:dat-01"
                    has_ev = (not needs_ev) or bool(vote.get("evidence_ids"))
                    if not has_art or not has_ev:
                        item["passed"] = False
                        item["blocking"] = True
                        if criterion not in blockers:
                            blockers.append(criterion)
                        new_verdicts.add("insufficient")
        elif criterion == "grounding" and not dismissed:
            for vote in votes:
                if vote.get("verdict") == "pass" and not vote.get("evidence_ids"):
                    item["passed"] = False
                    item["blocking"] = True
                    if criterion not in blockers:
                        blockers.append(criterion)
                    new_verdicts.add("insufficient")

    current_status = evaluated.get("status")
    status_rank = {"pass": 0, "needs_revision": 1, "insufficient": 2, "blocked": 3}
    if blockers and current_status in status_rank:
        gate_status = (
            "blocked" if "misaligned" in new_verdicts
            else "insufficient" if "insufficient" in new_verdicts
            else "needs_revision"
        )
        target_status = (
            gate_status
            if status_rank[gate_status] > status_rank[current_status]
            else current_status
        )
        if target_status != current_status or blockers != evaluated.get("blocking_reasons"):
            return {**evaluated, "status": target_status, "blocking_reasons": blockers}
        return evaluated
    return {**evaluated, "blocking_reasons": blockers} if blockers != evaluated.get("blocking_reasons") else evaluated


def _light_assessment(bundle, attempts, result):
    """Apply stage rules to complete opinions without rewriting any finding."""
    items, _, _ = _findings(bundle, attempts)
    if not items:
        return {**result, "status": "pending", "blocking_reasons": ["review_incomplete"]}
    blocking, advisory = [], []
    for criterion, item in items.items():
        nonpass = [vote for vote in item["votes"] if vote["verdict"] != "pass"]
        if bundle['packet'].get('change_context'):
            from .review_changes import classify_finding
            for vote in nonpass: vote['change_relation'] = classify_finding(vote,bundle['packet']['change_context'])
        hard = [vote for vote in nonpass if blocking_finding(bundle["stage"], criterion, vote["verdict"],
                bundle["policy"]["policy_version"], bundle["packet"], finding=vote)]
        item["blocking"] = bool(hard)
        if hard:
            blocking.append(criterion)
        elif nonpass:
            advisory.append({"criterion": criterion, "votes": nonpass, "status": "open", "blocking": False})
    verdicts = {vote["verdict"] for key in blocking for vote in items[key]["votes"] if vote["verdict"] != "pass"}
    status = ("pass" if not blocking else "blocked" if "misaligned" in verdicts else
              "insufficient" if "insufficient" in verdicts else "needs_revision")
    return {**result, "status": status, "items": items, "blocking_reasons": blocking,
            "advisory_findings": advisory,
            "open_requirements": [key.split(":", 1)[1] for key, item in items.items()
                                  if key.startswith(("requirement:", "review_output:")) and not item["passed"]]}


def _profile_identity(profile):
    from ..domain.live import ModelProfile
    value = ModelProfile.model_validate(profile)
    return (hashlib.sha256(json.dumps(value.model_dump(mode="json"), sort_keys=True).encode("utf-8")).hexdigest(),
            value.model_family)


def _check_client(db, reviewer: Reviewer, mode: str | None) -> None:
    client_db = getattr(reviewer.client, "db", None)
    if client_db is None or str(client_db.path.resolve()) != str(db.path.resolve()):
        _fail("review_client_unjournaled", "Review clients must journal calls to this research database")
    client_mode = "live" if getattr(reviewer.client, "profile", None) is not None else getattr(reviewer.client, "provider_mode", None)
    if mode is not None and mode != client_mode:
        _fail("review_client_mode", "The client mode differs from the frozen review mode")
    if client_mode == "live":
        profile_hash, family = _profile_identity(reviewer.client.profile)
        if profile_hash != reviewer.config_hash or family != reviewer.model_family:
            _fail("review_profile_mismatch", "Reviewer descriptor differs from the actual frozen profile")


def _perform(db, bundle: dict, reviewer: Reviewer, *, role: str, disputes: list[str] = ()) -> None:
    conn = db.conn
    attempt_id = "rra-" + _sha([bundle["bundle_id"], role, reviewer.reviewer_id])[:32]
    job_id = "job-" + attempt_id
    criteria = list(disputes) if role == "arbiter" else bundle["policy"]["required_criteria"]
    user = {"stage": bundle["stage"], "packet": bundle["packet"], "role": role}
    if role == "arbiter":
        user["disputed_criteria"] = criteria
        user["reviews"] = [{"reviewer_id": item["reviewer_id"], "items": item["result"]["items"]}
                           for item in _attempts(conn, bundle["bundle_id"])
                           if item["role"] == "reviewer" and item["status"] == "complete"]
    system = _frozen_system(bundle, role, reviewer_id=reviewer.reviewer_id)
    seat_role = seat_role_for_reviewer(bundle["policy"], reviewer.reviewer_id) if role == "reviewer" else None
    phase = getattr(reviewer.client, "phase", "research_review")
    request = _json(user)
    with conn:
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)", (job_id, "research", "research_" + role, phase, "running",
                     _json({"bundle_id": bundle["bundle_id"], "parent_job_id": bundle.get("execution_parent_job_id", bundle["job_id"]),
                            "reviewer": reviewer.descriptor(), **({"seat_role": seat_role} if seat_role else {})}),
                     _sha([system, user]), 1, now(), now()))
        conn.execute("INSERT INTO research_review_attempts(attempt_id,bundle_id,role,reviewer_id,model_family,"
                     "config_hash,job_id,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (attempt_id, bundle["bundle_id"], role, reviewer.reviewer_id, reviewer.model_family,
                      reviewer.config_hash, job_id, "reserved", now()))
        context = require_research_job(conn, job_id)
        from ..p1a.client import LiveModelClient
        if context and type(reviewer.client) is LiveModelClient:
            proof: dict[str, Any] = {"kind": "reserved_before_client"}
            if reviewer.client.fallback_profiles:
                proof["fallback_profiles"] = [fb.model_dump(mode="json") for fb in reviewer.client.fallback_profiles]
            _record_dispatch(conn, attempt_id, job_id, context, {"system": system, "user": request},
                             reviewer.client.profile.model_dump(mode="json"), proof)
    raw, output, status, code, error = None, None, "complete", None, None
    try:
        raw = reviewer.client.complete_json(system, request, job_id=job_id, kind="research_" + role)
        output = _verify_and_validate_perform(
            db, conn, bundle, reviewer, role=role, criteria=criteria,
            system=system, request=request, job_id=job_id, raw=raw,
        )
    except Exception as exc:
        status, code, error, calls = _classify_seat_exception(conn, job_id, exc)
    else:
        calls = _calls_for_jobs(conn, (job_id,))
    _record_perform_result(conn, reviewer, attempt_id, job_id, raw=raw, output=output,
                           status=status, code=code, error=error, calls=calls)


async def _aperform(db, bundle: dict, reviewer: Reviewer, *, role: str, disputes: list[str] = ()) -> None:
    conn = db.conn
    attempt_id = "rra-" + _sha([bundle["bundle_id"], role, reviewer.reviewer_id])[:32]
    job_id = "job-" + attempt_id
    criteria = list(disputes) if role == "arbiter" else bundle["policy"]["required_criteria"]
    user = {"stage": bundle["stage"], "packet": bundle["packet"], "role": role}
    if role == "arbiter":
        user["disputed_criteria"] = criteria
        user["reviews"] = [{"reviewer_id": item["reviewer_id"], "items": item["result"]["items"]}
                           for item in _attempts(conn, bundle["bundle_id"])
                           if item["role"] == "reviewer" and item["status"] == "complete"]
    system = _frozen_system(bundle, role, reviewer_id=reviewer.reviewer_id)
    seat_role = seat_role_for_reviewer(bundle["policy"], reviewer.reviewer_id) if role == "reviewer" else None
    phase = getattr(reviewer.client, "phase", "research_review")
    request = _json(user)
    with conn:
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)", (job_id, "research", "research_" + role, phase, "running",
                     _json({"bundle_id": bundle["bundle_id"], "parent_job_id": bundle.get("execution_parent_job_id", bundle["job_id"]),
                            "reviewer": reviewer.descriptor(), **({"seat_role": seat_role} if seat_role else {})}),
                     _sha([system, user]), 1, now(), now()))
        conn.execute("INSERT INTO research_review_attempts(attempt_id,bundle_id,role,reviewer_id,model_family,"
                     "config_hash,job_id,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (attempt_id, bundle["bundle_id"], role, reviewer.reviewer_id, reviewer.model_family,
                      reviewer.config_hash, job_id, "reserved", now()))
        context = require_research_job(conn, job_id)
        from ..p1a.client import LiveModelClient
        if context and type(reviewer.client) is LiveModelClient:
            proof: dict[str, Any] = {"kind": "reserved_before_client"}
            if reviewer.client.fallback_profiles:
                proof["fallback_profiles"] = [fb.model_dump(mode="json") for fb in reviewer.client.fallback_profiles]
            _record_dispatch(conn, attempt_id, job_id, context, {"system": system, "user": request},
                             reviewer.client.profile.model_dump(mode="json"), proof)
    raw, output, status, code, error = None, None, "complete", None, None
    try:
        from ..execution.correction import acomplete_validated
        raw = await acomplete_validated(
            reviewer.client,
            system,
            request,
            job_id=job_id,
            kind="research_" + role,
            validator=lambda payload: payload,
            output_contract=None,
            allow_truncation_retry=True,
        )
        output = _verify_and_validate_perform(
            db, conn, bundle, reviewer, role=role, criteria=criteria,
            system=system, request=request, job_id=job_id, raw=raw,
        )
    except Exception as exc:
        status, code, error, calls = _classify_seat_exception(conn, job_id, exc)
    else:
        calls = _calls_for_jobs(conn, (job_id,))
    _record_perform_result(conn, reviewer, attempt_id, job_id, raw=raw, output=output,
                           status=status, code=code, error=error, calls=calls)


def _verify_and_validate_perform(db, conn, bundle, reviewer, *, role, criteria, system, request, job_id, raw):
    calls = _calls_for_jobs(conn, (job_id,))
    if not calls:
        _fail("review_call_missing", "The client returned without a durable call record")
    if bundle["policy"].get("mode") and any(row["provider"] != bundle["policy"]["mode"] for row in calls):
        _fail("review_call_mode", "Provider receipts differ from the frozen review mode")
    from ..execution.operations import OperationService
    operations = OperationService(conn)
    for call in calls:
        origin_op = operations.get(call["call_id"])
        if origin_op is not None:
            from ..execution.correction import consumed_output_receipt
            if origin_op["request"].get("system") != system or origin_op["request"].get("user") != request:
                _fail("review_request_unbound", "Actual request differs from expected review input")
            receipt = consumed_output_receipt(conn, call["call_id"], job_id=job_id)
            if receipt["result"] != raw:
                _fail("review_response_unbound", "Reviewer output differs from the captured response")
        elif call["phase"] not in {"received", "fake"}:
            _fail("review_call_unsettled", "An unsettled call cannot support scientific review")
    try:
        return _validate_or_complete_references(db, reviewer.client, raw, criteria, bundle["packet"],
            job_id=job_id, arbiter=role == "arbiter")
    except FrameworkError as exc:
        from ..execution.output_catalog import semantic_failure
        raise semantic_failure(db, reviewer.client, exc, "research-review/v1") from exc


def _record_perform_result(conn, reviewer, attempt_id, job_id, *, raw, output, status, code, error, calls):
    try:
        original = getattr(reviewer.client, "last_raw_result", None)
        captured = original if original is not None else raw
        raw_json = _json(captured) if captured is not None else None
    except (ValueError, TypeError):
        raw_json = _json({"invalid_python_type": type(raw).__name__})
    with _write_transaction(conn):
        conn.execute("UPDATE research_review_attempts SET status=?,raw_json=?,result_json=?,call_ids_json=?,"
                     "error_code=?,error=?,finished_at=? WHERE attempt_id=?",
                     (status, raw_json, _json(output) if output else None,
                      _json([row["call_id"] for row in calls]), code, error, now(), attempt_id))
        conn.execute("UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=?",
                     ("done" if status == "complete" else "blocked" if status == "unknown" or code == "output_contract_blocked" else "failed",
                      _json(output) if output else None, error, now(), job_id))


def _finalize_seat_attempt(conn, db, client, seat: dict, *, raw=None, output=None,
                           status: str = "complete", code: str | None = None,
                           error: str | None = None, calls: list[dict] | None = None) -> None:
    if calls is None:
        calls = _calls_for_jobs(conn, (seat["job_id"],))
    try:
        original = getattr(client, "last_raw_result", None)
        captured = original if original is not None else raw
        raw_json = _json(captured) if captured is not None else None
    except (ValueError, TypeError):
        raw_json = _json({"invalid_python_type": type(raw).__name__})
    with _write_transaction(conn):
        conn.execute(
            "UPDATE research_review_attempts SET status=?,raw_json=?,result_json=?,call_ids_json=?,"
            "error_code=?,error=?,finished_at=? WHERE attempt_id=?",
            (status, raw_json, _json(output) if output else None,
             _json([row["call_id"] for row in calls]), code, error, now(), seat["attempt_id"]),
        )
        conn.execute(
            "UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=?",
            ("done" if status == "complete" else "blocked" if status == "unknown" or code == "output_contract_blocked" else "failed",
             _json(output) if output else None, error, now(), seat["job_id"]),
        )


def _classify_seat_exception(conn, job_id: str, exc: Exception) -> tuple[str, str, str, list[dict]]:
    from ..execution.output_contract import OutputIssue
    code = getattr(exc, "code", "review_client_failed")
    if code in {"retry_waiting", "resource_capacity_wait", "budget_exceeded"} or code.startswith("runtime_"):
        from ..policy.entrypoints import raise_if_control
        raise_if_control(exc)
    error = str(exc)
    calls = _calls_for_jobs(conn, (job_id,))
    call_ids = [row["call_id"] for row in calls]
    if code == "outcome_unknown" or _has_unsettled_transport_attempt(conn, call_ids, calls=calls):
        return "unknown", "review_call_unsettled", error, calls
    if (isinstance(exc, OutputIssue) or code in _DETERMINISTIC_INVALID_OUTPUT_CODES) and (
        not calls
        or all(row.get("provider") == "fake" for row in calls)
        or _has_captured_2xx_raw(conn, call_ids)
    ):
        return "invalid_output", code, error, calls
    if (
        _captured_http_error(conn, call_ids)
        or code in _DETERMINISTIC_UNAVAILABLE_CODES
        or (code in {"operation_not_processed", "output_not_processed"} and _is_confirmed_unbilled(conn, call_ids))
        or not calls
        or all(row["phase"] in {"prepared", "not_sent"} for row in calls)
    ):
        return "unavailable", code, error, calls
    return "unknown", "review_call_unsettled", error, calls


def _abort_unsent_claimed_seats(conn, operations, seats_to_abort: Sequence[dict[str, Any]]) -> None:
    """Settle claimed-but-unsent seats as confirmed not_sent and release their capacity gates."""
    pre_send_error = FrameworkError(
        "not_sent",
        json.dumps({
            "rule_version": "edara.connect-before-http/v1",
            "phase": "connect",
            "exception_class": "ConnectError",
        }),
    )
    for seat in seats_to_abort:
        claim = seat.get("claim") or {}
        call_id = seat.get("call_id")
        gate = seat.get("gate")
        if claim.get("status") == "granted" and call_id is not None:
            operations.record_failure(call_id, claim["attempt_number"], pre_send_error)
            if gate and seat.get("gate_acquired"):
                gate[0].release(conn, call_id)
                seat["gate_acquired"] = False
        elif gate and seat.get("gate_acquired") and call_id is not None:
            gate[0].release(conn, call_id, unclaimed=True)
            seat["gate_acquired"] = False


def _prepare_live_seats_3phase(db, bundle: dict, reviewers: Sequence[Reviewer], *, role: str = "reviewer"):
    """Phase 1a + 1b of the SQLite WAL 3-phase live seat execution."""
    from ..execution.context import require_job
    from ..execution.operations import OperationService
    from ..execution.service import RuntimeControlError
    from ..execution.shared_capacity import model_gate
    from ..p1a.client import LiveModelClient
    from ..providers import live as providers_live

    conn = db.conn
    conn.execute("PRAGMA busy_timeout=30000")
    criteria = bundle["policy"]["required_criteria"]
    kind = "research_" + role
    parent_job_id = bundle.get("execution_parent_job_id", bundle["job_id"])

    seats: list[dict[str, Any]] = []
    for reviewer in reviewers:
        attempt_id = "rra-" + _sha([bundle["bundle_id"], role, reviewer.reviewer_id])[:32]
        job_id = "job-" + attempt_id
        user = {"stage": bundle["stage"], "packet": bundle["packet"], "role": role}
        request_str = _json(user)
        phase = getattr(reviewer.client, "phase", "research_review")
        seat_system = _frozen_system(bundle, role, reviewer_id=reviewer.reviewer_id)
        seat_role = seat_role_for_reviewer(bundle["policy"], reviewer.reviewer_id) if role == "reviewer" else None
        seats.append({
            "reviewer": reviewer,
            "client": reviewer.client,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "kind": kind,
            "phase": phase,
            "seat_role": seat_role,
            "system": seat_system,
            "user": user,
            "request_str": request_str,
            "criteria": criteria,
            "call_id": None,
            "prepared": None,
            "gate": None,
            "gate_acquired": False,
            "claim": None,
            "prep_error": None,
        })

    # Phase 1a: Single short BEGIN IMMEDIATE transaction for all missing seats'
    # jobs, reserved attempts, and dispatch provenance.
    with _write_transaction(conn):
        stamp = now()
        for seat in seats:
            reviewer = seat["reviewer"]
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (seat["job_id"], "research", seat["kind"], seat["phase"], "running",
                 _json({"bundle_id": bundle["bundle_id"], "parent_job_id": parent_job_id,
                        "reviewer": reviewer.descriptor(), **({"seat_role": seat["seat_role"]} if seat.get("seat_role") else {})}),
                 _sha([seat["system"], seat["user"]]), 1, stamp, stamp),
            )
            conn.execute(
                "INSERT INTO research_review_attempts(attempt_id,bundle_id,role,reviewer_id,model_family,"
                "config_hash,job_id,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (seat["attempt_id"], bundle["bundle_id"], role, reviewer.reviewer_id, reviewer.model_family,
                 reviewer.config_hash, seat["job_id"], "reserved", stamp),
            )
            context = require_research_job(conn, seat["job_id"])
            if context:
                _record_dispatch(
                    conn, seat["attempt_id"], seat["job_id"], context,
                    {"system": seat["system"], "user": seat["request_str"]},
                    reviewer.client.profile.model_dump(mode="json"),
                    {"kind": "reserved_before_client"},
                )

    # Phase 1b: Prepare and claim each operation sequentially on the owning thread.
    operations = OperationService(conn)
    operations.initialize()
    claimed_seats: list[dict[str, Any]] = []
    early_control_error: Exception | None = None

    try:
        for seat in seats:
            client = seat["client"]
            try:
                _, call_id, prepared = client._prepare_operation_slot(
                    seat["system"], seat["request_str"], job_id=seat["job_id"], kind=seat["kind"]
                )
                seat["call_id"] = call_id
                seat["prepared"] = prepared
                gate = model_gate(conn, seat["job_id"], client.profile)
                seat["gate"] = gate

                recovery = operations.retry_state(call_id, schedule=True)
                if recovery["status"] == "response_ready":
                    seat["claim"] = {"status": "received", "operation_id": call_id}
                    claimed_seats.append(seat)
                    continue
                if recovery["status"] in {"retry_exhausted", "not_retryable"}:
                    detail = recovery.get("last_failure") or {}
                    if recovery["status"] == "not_retryable" and detail.get("http_status"):
                        seat["claim"] = {"status": "received", "operation_id": call_id}
                        claimed_seats.append(seat)
                        continue
                    raise RuntimeControlError(
                        "not_sent_retry_exhausted" if detail.get("code") == "not_sent" else "outcome_unknown",
                        json.dumps(recovery, sort_keys=True),
                    )

                require_job(conn, seat["job_id"], publish=True)
                if gate:
                    queue, binding, resources = gate
                    queue.acquire(
                        conn, call_id, len(operations.get(call_id)["attempts"]) + 1,
                        resources, binding, job_id=seat["job_id"],
                    )
                    seat["gate_acquired"] = True
                try:
                    claim = operations.claim(call_id, job_id=seat["job_id"])
                except BaseException:
                    if gate and seat.get("gate_acquired"):
                        gate[0].release(conn, call_id, unclaimed=True)
                        seat["gate_acquired"] = False
                    raise
                seat["claim"] = claim
                claimed_seats.append(seat)
            except Exception as exc:
                code = getattr(exc, "code", "review_client_failed")
                if code in {"retry_waiting", "resource_capacity_wait", "budget_exceeded"} or code.startswith("runtime_"):
                    if not claimed_seats:
                        from ..policy.entrypoints import raise_if_control
                        raise_if_control(exc)
                    early_control_error = exc
                    break
                seat["prep_error"] = exc
    except BaseException:
        _abort_unsent_claimed_seats(conn, operations, claimed_seats)
        raise

    if early_control_error is not None:
        _abort_unsent_claimed_seats(conn, operations, claimed_seats)
        claimed_seats = [
            seat for seat in claimed_seats
            if (seat.get("claim") or {}).get("status") == "received"
        ]

    async def _async_phases() -> tuple[list[dict[str, Any]], BaseException | None]:
        from ..execution.correction import consumed_output_receipt
        from ..execution.output import process_captured
        from ..execution.output_contract import OutputIssue
        db_lock = asyncio.Lock()
        deferred_recovery: list[dict[str, Any]] = []
        fatal_error: BaseException | None = None

        async def _dispatch_seat(seat: dict[str, Any]):
            # Lock-free async network I/O: ZERO SQLite connection access allowed here.
            if seat["claim"]["status"] == "received":
                return ("already_received", None)
            raw = await LiveModelClient._invoke_send_raw(
                providers_live, seat["prepared"], seat["client"].profile, skip_verify=True
            )
            return ("sent", raw)

        async def _run_batch(batch: list[dict[str, Any]]) -> list[Any]:
            if not batch:
                return []
            # Phase 2: Lock-free concurrent I/O via asyncio.gather.
            return await asyncio.gather(*(_dispatch_seat(seat) for seat in batch), return_exceptions=True)

        pending_batch = list(claimed_seats)
        while pending_batch:
            outcomes = await _run_batch(pending_batch)
            retry_candidates: list[tuple[dict[str, Any], float | None]] = []

            # Phase 3: Serialized micro-transactions on owning thread under asyncio.Lock.
            for seat, outcome in zip(pending_batch, outcomes):
                gate = seat["gate"]
                async with db_lock:
                    try:
                        if isinstance(outcome, BaseException):
                            operations.record_failure(seat["call_id"], seat["claim"]["attempt_number"], outcome)
                            if gate and seat.get("gate_acquired"):
                                gate[0].release(conn, seat["call_id"])
                                seat["gate_acquired"] = False
                            if not isinstance(outcome, Exception) or getattr(outcome, "complete_raw_response", None) is not None:
                                if fatal_error is None:
                                    fatal_error = outcome
                                continue
                            recovery = operations.retry_state(seat["call_id"], schedule=True)
                            if recovery["status"] in {"ready", "retry_ready", "retry_waiting"}:
                                retry_candidates.append((seat, recovery.get("retry_at")))
                                continue
                            detail = recovery.get("last_failure") or {}
                            if recovery["status"] == "not_retryable" and detail.get("http_status"):
                                pass  # Fall through to process saved HTTP error envelope.
                            else:
                                raise RuntimeControlError(
                                    "not_sent_retry_exhausted" if detail.get("code") == "not_sent" else "outcome_unknown",
                                    json.dumps(recovery, sort_keys=True),
                                )
                        else:
                            kind_tag, raw_obj = outcome
                            if kind_tag == "sent":
                                operations.capture_raw(seat["call_id"], seat["claim"]["attempt_number"], raw_obj)
                                if gate and raw_obj.status_code == 429:
                                    headers = {str(k).lower(): v for k, v in raw_obj.headers.items()}
                                    gate[0].cooldown(gate[2][0], headers.get("retry-after"))
                            if gate and seat.get("gate_acquired"):
                                gate[0].release(conn, seat["call_id"], unclaimed=(kind_tag == "already_received"))
                                seat["gate_acquired"] = False

                        if fatal_error is not None:
                            continue

                        calls = _calls_for_jobs(conn, (seat["job_id"],))
                        if not calls:
                            _fail("review_call_missing", "The client returned without a durable call record")
                        if bundle["policy"].get("mode") and any(r["provider"] != bundle["policy"]["mode"] for r in calls):
                            _fail("review_call_mode", "Provider receipts differ from the frozen review mode")

                        try:
                            receipt = process_captured(conn, seat["call_id"], job_id=seat["job_id"])
                            seat["client"].last_output_receipt = receipt
                            seat["client"].last_raw_result = receipt.get("raw_result", receipt["result"])
                            raw_val = seat["client"]._consume(receipt["result"], job_id=seat["job_id"], kind=seat["kind"])
                            for call in calls:
                                origin_op = operations.get(call["call_id"])
                                if origin_op is not None:
                                    if (
                                        origin_op["request"].get("system") != seat["system"]
                                        or origin_op["request"].get("user") != seat["request_str"]
                                    ):
                                        _fail("review_request_unbound", "Actual request differs from expected review input")
                                    bound = consumed_output_receipt(conn, call["call_id"], job_id=seat["job_id"])
                                    if bound["result"] != raw_val:
                                        _fail("review_response_unbound", "Reviewer output differs from the captured response")
                            output = _validate_output(
                                raw_val, seat["criteria"], bundle["packet"], arbiter=(role == "arbiter")
                            )
                            _finalize_seat_attempt(
                                conn, db, seat["client"], seat, raw=raw_val, output=output,
                                status="complete", calls=calls,
                            )
                        except (OutputIssue, FrameworkError) as rec_exc:
                            rec_code = str(getattr(rec_exc, "code", ""))
                            if (isinstance(rec_exc, RuntimeControlError)
                                    or rec_code in {"retry_waiting", "resource_capacity_wait", "budget_exceeded"}
                                    or rec_code.startswith("runtime_")):
                                raise
                            # Defer recovery/semantic_failure handling until outside the event loop
                            # so legacy recovery helpers that invoke sync complete_json() work cleanly.
                            seat["deferred_error"] = rec_exc
                            deferred_recovery.append(seat)
                    except Exception as exc:
                        try:
                            status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
                        except Exception as ctrl_exc:
                            if fatal_error is None:
                                fatal_error = ctrl_exc
                            continue
                        _finalize_seat_attempt(
                            conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
                        )

            if fatal_error is not None or not retry_candidates:
                break

            pre_ready_candidates: list[tuple[dict[str, Any], float | None]] = []
            async with db_lock:
                for seat, retry_at in retry_candidates:
                    try:
                        require_job(conn, seat["job_id"], publish=True)
                        pre_ready_candidates.append((seat, retry_at))
                    except Exception as exc:
                        try:
                            status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
                        except Exception as ctrl_exc:
                            if fatal_error is None:
                                fatal_error = ctrl_exc
                            break
                        _finalize_seat_attempt(
                            conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
                        )
            if fatal_error is not None:
                break

            for seat, retry_at in pre_ready_candidates:
                while retry_at is not None and operations.clock() < retry_at:
                    async with db_lock:
                        try:
                            require_job(conn, seat["job_id"], publish=True)
                        except Exception as exc:
                            try:
                                status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
                            except Exception as ctrl_exc:
                                if fatal_error is None:
                                    fatal_error = ctrl_exc
                                break
                            _finalize_seat_attempt(
                                conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
                            )
                            seat["_retry_aborted"] = True
                            break
                    if fatal_error is not None:
                        break
                    remaining = retry_at - operations.clock()
                    if remaining > 0:
                        await asyncio.sleep(min(1.0, remaining))
                if fatal_error is not None:
                    break
            if fatal_error is not None:
                break

            next_batch: list[dict[str, Any]] = []
            async with db_lock:
                claimable: list[dict[str, Any]] = []
                for seat, _ in pre_ready_candidates:
                    if seat.pop("_retry_aborted", False):
                        continue
                    try:
                        require_job(conn, seat["job_id"], publish=True)
                        claimable.append(seat)
                    except Exception as exc:
                        try:
                            status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
                        except Exception as ctrl_exc:
                            if fatal_error is None:
                                fatal_error = ctrl_exc
                            break
                        _finalize_seat_attempt(
                            conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
                        )
                if fatal_error is None:
                    try:
                        for seat in claimable:
                            try:
                                from ..providers.credentials import credential_configured
                                if not credential_configured(seat["client"].profile.credential_env):
                                    raise FrameworkError("credential_missing", "The explicitly referenced model credential is unavailable")
                                gate = seat["gate"]
                                if gate:
                                    gate[0].acquire(
                                        conn, seat["call_id"], len(operations.get(seat["call_id"])["attempts"]) + 1,
                                        gate[2], gate[1], job_id=seat["job_id"],
                                    )
                                    seat["gate_acquired"] = True
                                try:
                                    seat["claim"] = operations.claim(seat["call_id"], job_id=seat["job_id"])
                                except BaseException:
                                    if gate and seat.get("gate_acquired"):
                                        gate[0].release(conn, seat["call_id"], unclaimed=True)
                                        seat["gate_acquired"] = False
                                    raise
                                next_batch.append(seat)
                            except Exception as exc:
                                try:
                                    status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
                                except Exception as ctrl_exc:
                                    if fatal_error is None:
                                        fatal_error = ctrl_exc
                                    break
                                _finalize_seat_attempt(
                                    conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
                                )
                    except BaseException:
                        _abort_unsent_claimed_seats(conn, operations, next_batch)
                        next_batch.clear()
                        raise
                if fatal_error is not None and next_batch:
                    _abort_unsent_claimed_seats(conn, operations, next_batch)
                    next_batch.clear()
            if fatal_error is not None:
                break
            pending_batch = next_batch

        return deferred_recovery, fatal_error

    return conn, operations, seats, early_control_error, _async_phases


async def _afinalize_live_seats_3phase(
    db,
    conn,
    operations,
    bundle: dict,
    role: str,
    seats: list[dict[str, Any]],
    deferred_recovery: list[dict[str, Any]],
    fatal_error: BaseException | None,
    early_control_error: Exception | None,
) -> None:
    from ..execution.context import job_scope
    from ..execution.correction import (
        _clean_json_payload,
        _mark_repair_job_done,
        _prepare_db_truncation_retry,
        _record_processing_hop,
        _resolve_operation_id,
        consumed_output_receipt,
    )
    if fatal_error is not None:
        raise fatal_error

    for seat in deferred_recovery:
        client = seat["client"]
        try:
            deferred_exc = seat.get("deferred_error")
            raw_val = None
            if getattr(deferred_exc, "code", None) == "model_output_truncated":
                prepared_retry = _prepare_db_truncation_retry(
                    client,
                    seat["call_id"],
                    seat["system"],
                    seat["request_str"],
                    job_id=seat["job_id"],
                    kind=seat["kind"],
                    output_contract=None,
                )
                if prepared_retry is not None:
                    origin_op, trunc_job, new_system, new_user, trunc_contract, upscaled_limit = prepared_retry
                    try:
                        with job_scope(db, trunc_job, reference_existing=True):
                            call_kwargs: dict[str, Any] = {"job_id": trunc_job, "kind": seat["kind"]}
                            if trunc_contract is not None:
                                call_kwargs["output_contract"] = trunc_contract
                            if upscaled_limit is not None:
                                try:
                                    sig_params = inspect.signature(client.acomplete_json).parameters
                                    if "output_limit" in sig_params or any(
                                        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                                    ):
                                        call_kwargs["output_limit"] = upscaled_limit
                                except (TypeError, ValueError):
                                    pass
                            raw_val = await client.acomplete_json(new_system, new_user, **call_kwargs)
                        trunc_op = _resolve_operation_id(
                            client,
                            getattr(client, "last_call_id", None),
                            job_id=trunc_job,
                            kind=seat["kind"],
                            system=new_system,
                            user=new_user,
                        )
                        if trunc_op and trunc_op != seat["call_id"]:
                            op_trunc = operations.get(trunc_op)
                            if (
                                op_trunc
                                and op_trunc.get("raw")
                                and (op_trunc.get("processing") or {}).get("error_code") != "model_output_truncated"
                            ):
                                _record_processing_hop(
                                    client,
                                    seat["call_id"],
                                    origin_op,
                                    processor_version="truncation-retry/v1:1",
                                    child_op=trunc_op,
                                )
                                _mark_repair_job_done(client, trunc_job)
                    finally:
                        client.last_call_id = seat["call_id"]
            if raw_val is None:
                raw_val = client._processed(operations, seat["call_id"], job_id=seat["job_id"], kind=seat["kind"])
            raw_val = _clean_json_payload(raw_val)
            calls = _calls_for_jobs(conn, (seat["job_id"],))
            for call in calls:
                origin_op = operations.get(call["call_id"])
                if origin_op is not None:
                    if (
                        origin_op["request"].get("system") != seat["system"]
                        or origin_op["request"].get("user") != seat["request_str"]
                    ):
                        _fail("review_request_unbound", "Actual request differs from expected review input")
                    bound = consumed_output_receipt(conn, call["call_id"], job_id=seat["job_id"])
                    if bound["result"] != raw_val:
                        _fail("review_response_unbound", "Reviewer output differs from the captured response")
            try:
                output = _validate_or_complete_references(
                    db, client, raw_val, seat["criteria"], bundle["packet"],
                    job_id=seat["job_id"], arbiter=(role == "arbiter"),
                )
            except FrameworkError as exc:
                from ..execution.output_catalog import semantic_failure
                raise semantic_failure(db, client, exc, "research-review/v1") from exc
            _finalize_seat_attempt(
                conn, db, client, seat, raw=raw_val, output=output, status="complete", calls=calls,
            )
        except Exception as exc:
            status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], exc)
            _finalize_seat_attempt(
                conn, db, client, seat, status=status, code=code, error=err_msg, calls=err_calls
            )

    for seat in seats:
        if seat["prep_error"] is not None:
            status, code, err_msg, err_calls = _classify_seat_exception(conn, seat["job_id"], seat["prep_error"])
            _finalize_seat_attempt(
                conn, db, seat["client"], seat, status=status, code=code, error=err_msg, calls=err_calls
            )

    if early_control_error is not None:
        from ..policy.entrypoints import raise_if_control
        raise_if_control(early_control_error)


def _finalize_live_seats_3phase(db, conn, operations, bundle: dict, role: str, seats: list[dict[str, Any]],
                                deferred_recovery: list[dict[str, Any]], fatal_error: BaseException | None,
                                early_control_error: Exception | None) -> None:
    asyncio.run(
        _afinalize_live_seats_3phase(
            db, conn, operations, bundle, role, seats, deferred_recovery, fatal_error, early_control_error
        )
    )


async def _arun_live_seats_3phase(db, bundle: dict, reviewers: Sequence[Reviewer], *, role: str = "reviewer") -> None:
    """Async entrypoint for WAL 3-phase concurrent live seat execution on an active event loop."""
    conn, operations, seats, early_control_error, _async_phases = _prepare_live_seats_3phase(
        db, bundle, reviewers, role=role
    )
    deferred_recovery, fatal_error = await _async_phases()
    await _afinalize_live_seats_3phase(
        db, conn, operations, bundle, role, seats, deferred_recovery, fatal_error, early_control_error
    )


def _run_live_seats_3phase(db, bundle: dict, reviewers: Sequence[Reviewer], *, role: str = "reviewer") -> None:
    """Execute missing LiveModelClient seats using the SQLite WAL 3-phase pattern:

    1. Phase 1: Short BEGIN IMMEDIATE pre-reservation (jobs, attempts, dispatches)
       followed by OperationService.prepare() + OperationService.claim() per seat.
    2. Phase 2: Lock-free concurrent async HTTP I/O via asyncio.gather (zero SQLite
       connection access inside async HTTP tasks).
    3. Phase 3: Serialized micro-transactions on the owning thread under asyncio.Lock
       (capture_raw / record_failure, process_captured, _validate_output, and final updates).
    """
    conn, operations, seats, early_control_error, _async_phases = _prepare_live_seats_3phase(
        db, bundle, reviewers, role=role
    )

    async def _run_all() -> None:
        deferred_recovery, fatal_error = await _async_phases()
        await _afinalize_live_seats_3phase(
            db, conn, operations, bundle, role, seats, deferred_recovery, fatal_error, early_control_error
        )

    asyncio.run(_run_all())


def _prepare_bundle_run(db, bundle_id: str, reviewers: Sequence[Reviewer],
                        arbiter: Reviewer | None, standby_reviewers: Sequence[Reviewer]):
    conn = db.conn
    conn.execute("PRAGMA busy_timeout=30000")
    bundle = get_bundle(conn, bundle_id)
    if bundle is None:
        _fail("review_bundle_missing", "No frozen review bundle exists")
    light = is_light(bundle["policy"].get("policy_version"))
    required_count = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
    has_standby = bool(bundle["policy"].get("standby_reviewers"))
    resilient = (bundle["policy"].get("panel_resilience") == PANEL_RESILIENCE_PROTOCOL
                 and (required_count >= 3 or has_standby))
    if light:
        available = {item.reviewer_id: item for item in reviewers}
        if resilient and not standby_reviewers and has_standby:
            standby_reviewers = [available[item["reviewer_id"]] for item in bundle["policy"]["standby_reviewers"]
                                 if item["reviewer_id"] in available]
        reviewers = [available[item["reviewer_id"]] for item in bundle["policy"]["reviewers"]
                     if item["reviewer_id"] in available]
        arbiter = None
        if not resilient:
            standby_reviewers = ()
    try:
        _frozen_system(bundle, "reviewer")
        _frozen_system(bundle, "arbiter")
        if [item.descriptor() for item in reviewers] != bundle["policy"]["reviewers"]:
            _fail("review_configuration_missing", "Reviewer configuration differs from the frozen bundle")
        if (arbiter.descriptor() if arbiter else None) != bundle["policy"].get("arbiter"):
            _fail("review_configuration_missing", "Arbiter configuration differs from the frozen bundle")
        expected_standby = bundle["policy"].get("standby_reviewers") or []
        if (not light or resilient) and ([item.descriptor() for item in standby_reviewers] != expected_standby):
            _fail("review_configuration_missing", "Standby reviewer configuration differs from the frozen bundle")
        for reviewer in list(reviewers) + list(standby_reviewers) + ([arbiter] if arbiter else []):
            _check_client(db, reviewer, bundle["policy"].get("mode"))
    except FrameworkError as error:
        with conn:
            conn.execute("UPDATE jobs SET error=? WHERE job_id=? AND status='queued'", (error.code, bundle["job_id"]))
        return None, evaluate_bundle(conn, bundle_id)
    return (conn, bundle, light, resilient, reviewers, arbiter, standby_reviewers), None


def _begin_bundle_execution(conn, bundle_id: str, bundle: dict, attempts: list[dict],
                            reviewers: Sequence[Reviewer], light: bool, resilient: bool):
    from ..execution.context import current_context
    result = evaluate_bundle(conn, bundle_id)
    unstarted = {item.reviewer_id for item in reviewers} - {item["reviewer_id"] for item in attempts}
    unsettled = (
        any(item["status"] == "reserved" for item in attempts)
        if resilient
        else any(item["status"] in {"reserved", "unknown"} for item in attempts)
    )
    if attempts and not (light and unstarted) and not (resilient and result["status"] == "pending" and not unsettled) and (
            result["status"] != "pending" or any(item["status"] != "complete" for item in attempts)):
        if result["status"] != "pending":
            _settle_parent(conn, bundle, result)
        return None, result
    context = current_context(conn)
    original_job = _row(conn, "SELECT * FROM jobs WHERE job_id=?", (bundle["job_id"],))
    if original_job is None:
        return None, evaluate_bundle(conn, bundle_id)
    parent_job_id = bundle["job_id"]
    if context and (original_job.get("execution_id") not in {None, context["execution_id"]} or
                    original_job["status"] not in {"queued", "running"}):
        parent_job_id = "job-review-continuation-" + _sha([bundle_id, context["execution_id"], context["control_revision"]])[:24]
        with _write_transaction(conn):
            conn.execute("INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,attempt,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?)", (parent_job_id, "research", "review_bundle_continuation", "research_review",
                         "queued", _json({"bundle_id": bundle_id, "origin_job_id": bundle["job_id"]}), 1, now()))
            require_research_job(conn, parent_job_id)
        bundle = {**bundle, "execution_parent_job_id": parent_job_id}
    with _write_transaction(conn):
        require_research_job(conn, parent_job_id)
        statuses = "('queued','running')" if context else "('queued')"
        changed = conn.execute("UPDATE jobs SET status='running',started_at=COALESCE(started_at,?),error=NULL "
                               f"WHERE job_id=? AND status IN {statuses}", (now(), parent_job_id)).rowcount
    if not changed:
        return None, evaluate_bundle(conn, bundle_id)
    return bundle, None


def _standby_candidates(bundle: dict, attempts: list[dict], standby_reviewers: Sequence[Reviewer]) -> list[Reviewer]:
    required = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
    complete_reviewers = [a for a in attempts if a["role"] == "reviewer" and a["status"] == "complete"]
    has_reserved = any(a["status"] == "reserved" for a in attempts if a["role"] == "reviewer")
    if len(complete_reviewers) >= required or has_reserved:
        return []
    used_ids = {a["reviewer_id"] for a in attempts}
    used_families = {normalize_model_family(a["model_family"]) for a in complete_reviewers}
    norm_author = normalize_model_family(bundle["policy"].get("author_model_family"))
    candidates = [s for s in standby_reviewers if s.reviewer_id not in used_ids]
    candidates.sort(key=lambda s: (
        0 if ((not norm_author or normalize_model_family(s.model_family) != norm_author)
              and normalize_model_family(s.model_family) not in used_families)
        else 1 if (not norm_author or normalize_model_family(s.model_family) != norm_author)
        else 2
    ))
    return candidates


def run_bundle(db, bundle_id: str, reviewers: Sequence[Reviewer],
               arbiter: Reviewer | None = None,
               standby_reviewers: Sequence[Reviewer] = ()) -> dict:
    """Dispatch once per binding; unresolved, invalid or interrupted attempts never silently resend."""
    prepared, early = _prepare_bundle_run(db, bundle_id, reviewers, arbiter, standby_reviewers)
    if early is not None:
        return early
    conn, bundle, light, resilient, reviewers, arbiter, standby_reviewers = prepared
    attempts = _attempts(conn, bundle_id)
    if attempts:
        existing_eval = evaluate_bundle(conn, bundle_id)
        if existing_eval["status"] in {"pass", "needs_revision", "insufficient", "blocked"}:
            _settle_parent(conn, bundle, existing_eval)
            return existing_eval
    from ..execution.context import current_context
    if attempts and any(item["status"] != "complete" for item in attempts) and current_context(conn):
        try:
            recover_bundle(db, bundle_id, reviewers=[*reviewers, *standby_reviewers], arbiter=arbiter, retry_not_sent=True)
        except FrameworkError as error:
            from ..execution.service import RuntimeControlError
            if resilient and error.code == "outcome_unknown":
                pass
            elif isinstance(error, RuntimeControlError) or error.code in {"outcome_unknown", "budget_exceeded", "retry_waiting"}:
                raise
            elif not light and not resilient:
                return {**evaluate_bundle(conn, bundle_id), "recovery_error": {"code": error.code, "message": str(error)}}
        attempts = _attempts(conn, bundle_id)
    bundle, early = _begin_bundle_execution(conn, bundle_id, bundle, attempts, reviewers, light, resilient)
    if early is not None:
        return early
    try:
        completed = {item["reviewer_id"] for item in attempts if item["status"] == "complete"}
        attempted_ids = {item["reviewer_id"] for item in attempts}
        missing_reviewers = [
            reviewer for reviewer in reviewers
            if not (reviewer.reviewer_id in completed or ((light or resilient) and reviewer.reviewer_id in attempted_ids))
        ]
        from ..p1a.client import LiveModelClient
        from ..providers.credentials import credential_configured
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False
        can_async_live = (
            (light or resilient)
            and not in_running_loop
            and len(missing_reviewers) > 1
            and all(
                type(r.client) is LiveModelClient
                and "complete_json" not in r.client.__dict__
                and not getattr(r.client, "fallback_profiles", ())
                and credential_configured(r.client.profile.credential_env)
                for r in missing_reviewers
            )
        )
        if can_async_live:
            _run_live_seats_3phase(db, bundle, missing_reviewers, role="reviewer")
        else:
            for reviewer in missing_reviewers:
                _perform(db, bundle, reviewer, role="reviewer")
                if not light and not resilient and evaluate_bundle(conn, bundle_id)["status"] == "unavailable":
                    break
        attempts = _attempts(conn, bundle_id)
        if resilient and standby_reviewers:
            required = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
            norm_author = normalize_model_family(bundle["policy"].get("author_model_family"))
            complete_reviewers = [a for a in attempts if a["role"] == "reviewer" and a["status"] == "complete"]
            for standby in _standby_candidates(bundle, attempts, standby_reviewers):
                if len(complete_reviewers) >= required:
                    break
                if (bundle["policy"].get("require_cross_family", True) and norm_author
                        and not any(normalize_model_family(a["model_family"]) != norm_author for a in complete_reviewers)
                        and normalize_model_family(standby.model_family) == norm_author):
                    continue
                _perform(db, bundle, standby, role="reviewer")
                attempts = _attempts(conn, bundle_id)
                complete_reviewers = [a for a in attempts if a["role"] == "reviewer" and a["status"] == "complete"]
                if any(a["status"] == "reserved" for a in attempts if a["role"] == "reviewer"):
                    break
        _, conflicts, consensus = _findings(bundle, attempts)
        arbiter_done = any(
            a["role"] == "arbiter" and (resilient or a["status"] == "complete")
            for a in attempts
        )
        if not light and conflicts and not consensus and arbiter is not None and not arbiter_done:
            _perform(db, bundle, arbiter, role="arbiter", disputes=conflicts)
        result = evaluate_bundle(conn, bundle_id)
    except Exception:
        # Durable reserved attempts and the running parent remain evidence of interruption.
        # A later caller observes pending and must not create another model call.
        raise
    _settle_parent(conn, bundle, result)
    return result


async def arun_bundle(db, bundle_id: str, reviewers: Sequence[Reviewer],
                      arbiter: Reviewer | None = None,
                      standby_reviewers: Sequence[Reviewer] = ()) -> dict:
    """Async bundle runner executing live 3-seat reviews concurrently on the active event loop."""
    prepared, early = _prepare_bundle_run(db, bundle_id, reviewers, arbiter, standby_reviewers)
    if early is not None:
        return early
    conn, bundle, light, resilient, reviewers, arbiter, standby_reviewers = prepared
    attempts = _attempts(conn, bundle_id)
    if attempts:
        existing_eval = evaluate_bundle(conn, bundle_id)
        if existing_eval["status"] in {"pass", "needs_revision", "insufficient", "blocked"}:
            _settle_parent(conn, bundle, existing_eval)
            return existing_eval
    from ..execution.context import current_context
    if attempts and any(item["status"] != "complete" for item in attempts) and current_context(conn):
        try:
            await arecover_bundle(db, bundle_id, reviewers=[*reviewers, *standby_reviewers], arbiter=arbiter, retry_not_sent=True)
        except FrameworkError as error:
            from ..execution.service import RuntimeControlError
            if resilient and error.code == "outcome_unknown":
                pass
            elif isinstance(error, RuntimeControlError) or error.code in {"outcome_unknown", "budget_exceeded", "retry_waiting"}:
                raise
            elif not light and not resilient:
                return {**evaluate_bundle(conn, bundle_id), "recovery_error": {"code": error.code, "message": str(error)}}
        attempts = _attempts(conn, bundle_id)
    bundle, early = _begin_bundle_execution(conn, bundle_id, bundle, attempts, reviewers, light, resilient)
    if early is not None:
        return early
    try:
        completed = {item["reviewer_id"] for item in attempts if item["status"] == "complete"}
        attempted_ids = {item["reviewer_id"] for item in attempts}
        missing_reviewers = [
            reviewer for reviewer in reviewers
            if not (reviewer.reviewer_id in completed or ((light or resilient) and reviewer.reviewer_id in attempted_ids))
        ]
        from ..p1a.client import LiveModelClient
        from ..providers.credentials import credential_configured
        can_async_live = (
            (light or resilient)
            and len(missing_reviewers) > 1
            and all(
                type(r.client) is LiveModelClient
                and "complete_json" not in r.client.__dict__
                and not getattr(r.client, "fallback_profiles", ())
                and credential_configured(r.client.profile.credential_env)
                for r in missing_reviewers
            )
        )
        if can_async_live:
            await _arun_live_seats_3phase(db, bundle, missing_reviewers, role="reviewer")
        else:
            for reviewer in missing_reviewers:
                await _aperform(db, bundle, reviewer, role="reviewer")
                if not light and not resilient and evaluate_bundle(conn, bundle_id)["status"] == "unavailable":
                    break
        attempts = _attempts(conn, bundle_id)
        if resilient and standby_reviewers:
            required = reviewer_count(bundle["stage"], bundle["policy"].get("policy_version", POLICY_VERSION))
            norm_author = normalize_model_family(bundle["policy"].get("author_model_family"))
            complete_reviewers = [a for a in attempts if a["role"] == "reviewer" and a["status"] == "complete"]
            for standby in _standby_candidates(bundle, attempts, standby_reviewers):
                if len(complete_reviewers) >= required:
                    break
                if (bundle["policy"].get("require_cross_family", True) and norm_author
                        and not any(normalize_model_family(a["model_family"]) != norm_author for a in complete_reviewers)
                        and normalize_model_family(standby.model_family) == norm_author):
                    continue
                await _aperform(db, bundle, standby, role="reviewer")
                attempts = _attempts(conn, bundle_id)
                complete_reviewers = [a for a in attempts if a["role"] == "reviewer" and a["status"] == "complete"]
                if any(a["status"] == "reserved" for a in attempts if a["role"] == "reviewer"):
                    break
        _, conflicts, consensus = _findings(bundle, attempts)
        arbiter_done = any(
            a["role"] == "arbiter" and (resilient or a["status"] == "complete")
            for a in attempts
        )
        if not light and conflicts and not consensus and arbiter is not None and not arbiter_done:
            await _aperform(db, bundle, arbiter, role="arbiter", disputes=conflicts)
        result = evaluate_bundle(conn, bundle_id)
    except Exception:
        raise
    _settle_parent(conn, bundle, result)
    return result


def _settle_parent(conn, bundle: dict, result: dict) -> None:
    # Workflow completion requires every independently validated reviewer slot.
    # Disagreement can finish the review job while retaining a non-pass result.
    completed_review = (is_light(bundle["policy"].get("policy_version"))
                        and result.get("review_completed") is True
                        and (result.get("completed_reviewers") == result.get("required_reviewers")
                             or bool(result.get("panel_degradation")))
                        and result["status"] not in {"unavailable", "pending"})
    with conn:
        conn.execute("UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=? "
                     "AND status IN ('queued','running')",
                     ("done" if result["status"] == "pass" or completed_review else "failed" if result["status"] == "unavailable" else "blocked",
                      _json(result), None if result["status"] == "pass" else ",".join(result["blocking_reasons"]),
                      now(), bundle.get("execution_parent_job_id", bundle["job_id"])))


def fail_bundle(db, bundle_id: str, error: Exception | str) -> dict:
    """Persist worker/configuration failure without manufacturing a scientific rejection."""
    bundle = get_bundle(db.conn, bundle_id)
    if bundle is None:
        _fail("review_bundle_missing", "No frozen review bundle exists")
    code = getattr(error, "code", "review_worker_failed")
    with db.conn:
        db.conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=? "
                        "AND status IN ('queued','running')",
                        (code + ": " + str(error), now(), bundle["job_id"]))
    return evaluate_bundle(db.conn, bundle_id)


def recover_bundle(db, bundle_id: str, *, job_id: str | None = None, reviewers=(), arbiter=None,
                   retry_not_sent: bool = False) -> dict:
    """Consume saved raw under a new execution; never resend or replace an old vote."""
    from ..execution.context import current_context, require_job
    import uuid

    conn = db.conn
    if current_context(conn) is None:
        _fail("recovery_execution_required", "Saved review recovery requires an explicit execution")
    bundle = get_bundle(conn, bundle_id)
    if bundle is None:
        _fail("review_bundle_missing", "No frozen review bundle exists")
    if job_id is None:
        job_id = "job-review-recovery-" + uuid.uuid4().hex
        with conn:
            conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,attempt,created_at,started_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (job_id, "research", "research_review_recovery", "research_review",
                         "running", _json({"bundle_id": bundle_id}), 1, now(), now()))
            require_job(conn, job_id, publish=True)
    try:
        return _recover_bundle(db, bundle, job_id, reviewers=reviewers, arbiter=arbiter, retry_not_sent=retry_not_sent)
    except BaseException as error:
        code = getattr(error, "code", "review_recovery_failed")
        status = "blocked" if code in {"outcome_unknown", "budget_exceeded", "retry_waiting",
                                       "runtime_paused", "runtime_stopped", "runtime_control_changed"} else "failed"
        with _write_transaction(conn):
            conn.execute("UPDATE jobs SET status=?,error=?,finished_at=? WHERE status='running' "
                         "AND kind<>'execution_root' AND (job_id=? OR json_extract(payload,'$.parent_job_id')=?)",
                         (status, code + ": " + str(error), now(), job_id, job_id))
        raise


async def arecover_bundle(db, bundle_id: str, *, job_id: str | None = None, reviewers=(), arbiter=None,
                          retry_not_sent: bool = False) -> dict:
    """Async variant of recover_bundle safe inside an active event loop."""
    from ..execution.context import current_context, require_job
    import uuid

    conn = db.conn
    if current_context(conn) is None:
        _fail("recovery_execution_required", "Saved review recovery requires an explicit execution")
    bundle = get_bundle(conn, bundle_id)
    if bundle is None:
        _fail("review_bundle_missing", "No frozen review bundle exists")
    if job_id is None:
        job_id = "job-review-recovery-" + uuid.uuid4().hex
        with conn:
            conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,attempt,created_at,started_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (job_id, "research", "research_review_recovery", "research_review",
                         "running", _json({"bundle_id": bundle_id}), 1, now(), now()))
            require_job(conn, job_id, publish=True)
    try:
        return await _arecover_bundle(db, bundle, job_id, reviewers=reviewers, arbiter=arbiter, retry_not_sent=retry_not_sent)
    except BaseException as error:
        code = getattr(error, "code", "review_recovery_failed")
        status = "blocked" if code in {"outcome_unknown", "budget_exceeded", "retry_waiting",
                                       "runtime_paused", "runtime_stopped", "runtime_control_changed"} else "failed"
        with _write_transaction(conn):
            conn.execute("UPDATE jobs SET status=?,error=?,finished_at=? WHERE status='running' "
                         "AND kind<>'execution_root' AND (job_id=? OR json_extract(payload,'$.parent_job_id')=?)",
                         (status, code + ": " + str(error), now(), job_id, job_id))
        raise


def _recovery_consumer(conn, bundle_id, attempt, parent_job_id):
    from ..execution.context import current_context, require_job
    from ..execution.service import RuntimeService
    consumer = "job-review-recovery-slot-" + _sha([parent_job_id, attempt["attempt_id"]])[:24]
    with _write_transaction(conn):
        conn.execute("INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,attempt,created_at,started_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?)", (consumer, "research", "research_review_recovery_slot", "research_review",
                     "running", _json({"bundle_id": bundle_id, "attempt_id": attempt["attempt_id"],
                                       "parent_job_id": parent_job_id, "origin_job_id": attempt["job_id"],
                                       "reviewer": {key: attempt[key] for key in ("reviewer_id", "model_family", "config_hash")}}),
                     1, now(), now()))
        RuntimeService(conn).bind_job(consumer, current_context(conn)["execution_id"], parent_job_id=parent_job_id)
        require_job(conn, consumer)
    return consumer


def _prepare_never_started(db, bundle, attempt, consumer, source):
    """Prove a journaled slot never entered transport before its first actual call."""
    from ..execution.context import require_job
    from ..execution.service import RuntimeService
    from ..p1a.client import LiveModelClient
    conn = db.conn
    if source is None or type(source.client) is not LiveModelClient:
        _fail("review_protocol_unbound", "Only the journal-before-send client can continue an unstarted slot")
    _check_client(db, source, bundle["policy"].get("mode"))
    if source.descriptor() != {key: attempt[key] for key in ("reviewer_id", "model_family", "config_hash")}:
        _fail("review_configuration_missing", "Recovery cannot change the frozen reviewer")
    with _write_transaction(conn):
        context = require_job(conn, consumer)
        dispatches = _dispatches(conn, attempt["attempt_id"])
        original = next((item for item in dispatches if item["job_id"] == attempt["job_id"]), None)
        if not original or original["binding"].get("proof", {}).get("kind") != "reserved_before_client":
            _fail("review_protocol_unbound", "Legacy slots have no durable proof that all sends require a journaled claim")
        if (attempt["status"] not in {"reserved", "unavailable"} or attempt.get("raw_json") is not None
                or attempt.get("result_json") is not None or attempt["call_ids"]):
            _fail("review_slot_already_observed", "An existing response or scientific opinion cannot be resampled")
        binding = original["binding"]
        request = binding["request"]
        delivered = json.loads(request["user"])
        if (request["system"] != _frozen_system(bundle, attempt["role"], reviewer_id=attempt.get("reviewer_id")) or delivered.get("packet") != bundle["packet"]
                or delivered.get("stage") != bundle["stage"] or delivered.get("role") != attempt["role"]
                or binding["profile"] != source.client.profile.model_dump(mode="json")):
            _fail("review_request_unbound", "The original request/profile no longer matches the frozen slot")
        if _slot_calls(conn, attempt):
            _fail("review_operation_exists", "Continue the already journaled operation")
        fenced = []
        runtime = RuntimeService(conn)
        if binding.get("recovery_policy") != runtime.get_execution(context["execution_id"])["config"]["recovery_policy"]:
            _fail("review_configuration_missing", "An unstarted slot retains its original recovery policy")
        for dispatch in dispatches:
            saved = dispatch["binding"]
            if (saved.get("protocol") != DISPATCH_PROTOCOL or saved["request"] != request
                    or saved["profile"] != binding["profile"] or saved.get("recovery_policy") != binding["recovery_policy"]
                    or not runtime.get_execution(dispatch["execution_id"])):
                _fail("review_protocol_unbound", "Dispatch provenance is incomplete")
            for table in ("execution_operations", "execution_attempts"):
                if _row(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)) and _row(
                        conn, f"SELECT 1 FROM {table} WHERE job_id=? LIMIT 1", (dispatch["job_id"],)):
                    _fail("review_operation_exists", "A send claim or operation already exists for this slot")
            try:
                runtime.assert_dispatch(dispatch["execution_id"], saved["owner_token"], saved["control_revision"])
            except FrameworkError as error:
                if error.code not in {"runtime_lease_lost", "runtime_paused", "runtime_stopped", "runtime_control_changed"}:
                    raise
                fenced.append({"dispatch_id": dispatch["dispatch_id"], "reason": error.code})
            else:
                _fail("review_slot_active", "The earlier slot owner must be fenced before continuation")
        _record_dispatch(conn, attempt["attempt_id"], consumer, context, request, binding["profile"],
                         {"kind": "never_started", "fenced_dispatches": fenced,
                          "call_count": 0, "operation_count": 0, "send_claim_count": 0})
    return request


def _start_never_started(db, bundle, attempt, consumer, source):
    request = _prepare_never_started(db, bundle, attempt, consumer, source)
    source.client.complete_json(request["system"], request["user"], job_id=consumer, kind="research_" + attempt["role"])


async def _astart_never_started(db, bundle, attempt, consumer, source):
    request = _prepare_never_started(db, bundle, attempt, consumer, source)
    if hasattr(source.client, "acomplete_json") and "complete_json" not in source.client.__dict__:
        await source.client.acomplete_json(request["system"], request["user"], job_id=consumer, kind="research_" + attempt["role"])
    else:
        source.client.complete_json(request["system"], request["user"], job_id=consumer, kind="research_" + attempt["role"])


def _recover_bundle(db, bundle, job_id, *, reviewers=(), arbiter=None, retry_not_sent=False):
    from ..execution.operations import OperationService
    conn, bundle_id = db.conn, bundle["bundle_id"]
    operations = OperationService(conn)
    recovered = []
    for attempt in _attempts(conn, bundle_id):
        if attempt["status"] == "complete":
            continue
        source = next((reviewer for reviewer in [*reviewers, *([arbiter] if arbiter else [])]
                       if reviewer.reviewer_id == attempt["reviewer_id"]), None)
        calls = _slot_calls(conn, attempt)
        consumer = None
        if not calls and retry_not_sent:
            consumer = _recovery_consumer(conn, bundle_id, attempt, job_id)
            _start_never_started(db, bundle, attempt, consumer, source)
            calls = _slot_calls(conn, attempt)
        if len(calls) != 1:
            _fail("review_call_missing", "Recovery needs exactly one original operation for this reviewer")
        call = calls[0]
        operation = operations.get(call["call_id"])
        if operation is None:
            _fail("review_profile_unbound", "Historical calls without a frozen R2 profile cannot acquire recovery qualification")
        original = json.loads(call["request_json"])
        if not _profile_matches_attempt(conn, attempt, operation["profile"], call=call, request=original):
            _fail("review_profile_mismatch", "The saved operation belongs to another reviewer configuration")
        delivered = json.loads(original["user"])
        if (original.get("system") != _frozen_system(bundle, attempt["role"], reviewer_id=attempt.get("reviewer_id")) or
                delivered.get("packet") != bundle["packet"] or delivered.get("stage") != bundle["stage"] or
                delivered.get("role") != attempt["role"]):
            _fail("review_request_unbound", "Original review request no longer matches the packet")
        consumer = consumer or _recovery_consumer(conn, bundle_id, attempt, job_id)
        if operation.get("raw") is None and retry_not_sent:
            if source is None or not hasattr(source.client, "resume_operation"):
                _fail("review_recovery_client_missing", "An exact original reviewer client is required for not_sent recovery")
            if source.descriptor() != {key: attempt[key] for key in ("reviewer_id", "model_family", "config_hash")}:
                _fail("review_configuration_missing", "Recovery cannot change the frozen reviewer")
            _check_client(db, source, bundle["policy"].get("mode"))
            source.client.resume_operation(call["call_id"], job_id=consumer)
        from ..execution.output import process_captured
        from ..execution.correction import consumed_output_receipt
        from ..execution.output_contract import OutputIssue
        with _write_transaction(conn):
            operations._binding(operation, consumer, publish=True)
        try:
            # A completed field repair is part of the original response's
            # consumer receipt, not a replacement independent opinion.
            receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        except FrameworkError as error:
            if isinstance(error, OutputIssue) and source is not None and hasattr(source.client, 'resume_operation'):
                source.client.resume_operation(call["call_id"], job_id=consumer)
            elif getattr(error, 'code', None) in {'operation_not_processed', 'output_not_processed'}:
                process_captured(conn, call["call_id"], job_id=consumer)
            else:
                raise
            receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        criteria = delivered.get("disputed_criteria", []) if attempt["role"] == "arbiter" else bundle["policy"]["required_criteria"]
        output = _validate_or_complete_references(db, source.client if source else None, receipt["result"], criteria,
            bundle["packet"], job_id=consumer, operation_id=call["call_id"], arbiter=attempt["role"] == "arbiter")
        receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        digest_val = _sha([attempt["attempt_id"], receipt["raw_id"], receipt["processing_id"]])
        recovery_id = "rrr-" + digest_val[:32]
        stamp = now()
        rec_record = {
            "recovery_id": recovery_id,
            "attempt_id": attempt["attempt_id"],
            "operation_id": call["call_id"],
            "raw_id": receipt["raw_id"],
            "processing_id": receipt["processing_id"],
            "job_id": consumer,
            "result": output,
            "receipt": receipt,
            "created_at": stamp,
        }
        with _write_transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"review_recovery:{digest_val}", _sha(rec_record), "review_recovery", consumer, _json(rec_record), stamp),
            )
            conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                         (_json(receipt), stamp, consumer))
        recovered.append(recovery_id)
    result = {**evaluate_bundle(conn, bundle_id), "recovery_ids": recovered, "recovery_job_id": job_id}
    with conn:
        conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                     (_json(result), now(), job_id))
    return result


async def _arecover_bundle(db, bundle, job_id, *, reviewers=(), arbiter=None, retry_not_sent=False):
    from ..execution.operations import OperationService
    conn, bundle_id = db.conn, bundle["bundle_id"]
    operations = OperationService(conn)
    recovered = []
    for attempt in _attempts(conn, bundle_id):
        if attempt["status"] == "complete":
            continue
        source = next((reviewer for reviewer in [*reviewers, *([arbiter] if arbiter else [])]
                       if reviewer.reviewer_id == attempt["reviewer_id"]), None)
        calls = _slot_calls(conn, attempt)
        consumer = None
        if not calls and retry_not_sent:
            consumer = _recovery_consumer(conn, bundle_id, attempt, job_id)
            await _astart_never_started(db, bundle, attempt, consumer, source)
            calls = _slot_calls(conn, attempt)
        if len(calls) != 1:
            _fail("review_call_missing", "Recovery needs exactly one original operation for this reviewer")
        call = calls[0]
        operation = operations.get(call["call_id"])
        if operation is None:
            _fail("review_profile_unbound", "Historical calls without a frozen R2 profile cannot acquire recovery qualification")
        original = json.loads(call["request_json"])
        if not _profile_matches_attempt(conn, attempt, operation["profile"], call=call, request=original):
            _fail("review_profile_mismatch", "The saved operation belongs to another reviewer configuration")
        delivered = json.loads(original["user"])
        if (original.get("system") != _frozen_system(bundle, attempt["role"], reviewer_id=attempt.get("reviewer_id")) or
                delivered.get("packet") != bundle["packet"] or delivered.get("stage") != bundle["stage"] or
                delivered.get("role") != attempt["role"]):
            _fail("review_request_unbound", "Original review request no longer matches the packet")
        consumer = consumer or _recovery_consumer(conn, bundle_id, attempt, job_id)
        if operation.get("raw") is None and retry_not_sent:
            if source is None or not (hasattr(source.client, "aresume_operation") or hasattr(source.client, "resume_operation")):
                _fail("review_recovery_client_missing", "An exact original reviewer client is required for not_sent recovery")
            if source.descriptor() != {key: attempt[key] for key in ("reviewer_id", "model_family", "config_hash")}:
                _fail("review_configuration_missing", "Recovery cannot change the frozen reviewer")
            _check_client(db, source, bundle["policy"].get("mode"))
            if hasattr(source.client, "aresume_operation"):
                await source.client.aresume_operation(call["call_id"], job_id=consumer)
            else:
                source.client.resume_operation(call["call_id"], job_id=consumer)
        from ..execution.output import process_captured
        from ..execution.correction import consumed_output_receipt
        from ..execution.output_contract import OutputIssue
        with _write_transaction(conn):
            operations._binding(operation, consumer, publish=True)
        try:
            receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        except FrameworkError as error:
            if isinstance(error, OutputIssue) and source is not None and (hasattr(source.client, "aresume_operation") or hasattr(source.client, "resume_operation")):
                if hasattr(source.client, "aresume_operation"):
                    await source.client.aresume_operation(call["call_id"], job_id=consumer)
                else:
                    source.client.resume_operation(call["call_id"], job_id=consumer)
            elif getattr(error, 'code', None) in {'operation_not_processed', 'output_not_processed'}:
                process_captured(conn, call["call_id"], job_id=consumer)
            else:
                raise
            receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        criteria = delivered.get("disputed_criteria", []) if attempt["role"] == "arbiter" else bundle["policy"]["required_criteria"]
        output = _validate_or_complete_references(db, source.client if source else None, receipt["result"], criteria,
            bundle["packet"], job_id=consumer, operation_id=call["call_id"], arbiter=attempt["role"] == "arbiter")
        receipt = consumed_output_receipt(conn, call["call_id"], job_id=consumer)
        digest_val = _sha([attempt["attempt_id"], receipt["raw_id"], receipt["processing_id"]])
        recovery_id = "rrr-" + digest_val[:32]
        stamp = now()
        rec_record = {
            "recovery_id": recovery_id,
            "attempt_id": attempt["attempt_id"],
            "operation_id": call["call_id"],
            "raw_id": receipt["raw_id"],
            "processing_id": receipt["processing_id"],
            "job_id": consumer,
            "result": output,
            "receipt": receipt,
            "created_at": stamp,
        }
        with _write_transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"review_recovery:{digest_val}", _sha(rec_record), "review_recovery", consumer, _json(rec_record), stamp),
            )
            conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                         (_json(receipt), stamp, consumer))
        recovered.append(recovery_id)
    result = {**evaluate_bundle(conn, bundle_id), "recovery_ids": recovered, "recovery_job_id": job_id}
    with conn:
        conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                     (_json(result), now(), job_id))
    return result
