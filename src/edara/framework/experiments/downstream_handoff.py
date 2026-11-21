"""Decoupled JSON handoff & result-feedback adapter for external AutoResearch executors.

Reuses R1/R2 ResearchService, PolicyScienceService, and qualified-research-reopen/v1
(`policy/reopening.py`) without introducing parallel state tables or bypassing review gates.
"""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any, Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import execution_scope
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService, TERMINAL
from ..execution.store import digest, has_table, rows
from ..p1a.db import Database
from ..policy import reopening, research_rounds
from ..policy.science import PolicyScienceService
from ..research.service import ResearchService

HANDOFF_SCHEMA = "edara.downstream-experiment-handoff/v1"
FEEDBACK_SCHEMA = "edara.downstream-result-feedback/v1"


class ObservedClaim(Contract):
    claim_id: str = Field(min_length=1, max_length=120)
    rq_ids: tuple[str, ...] = Field(min_length=1)
    text: str = Field(min_length=3)
    relation: Literal["supports", "contradicts", "bounds", "inconclusive", "not_assessable"]
    metric_summary: dict[str, Any] = Field(default_factory=dict)
    limitations: tuple[str, ...] = ()


class DownstreamResultFeedback(Contract):
    schema_version: Literal["edara.downstream-result-feedback/v1"] = FEEDBACK_SCHEMA
    handoff_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    target_version_id: str = Field(min_length=1)
    execution_status: Literal["succeeded", "failed", "partial", "resource_blocked"]
    summary: str = Field(min_length=3)
    observed_metrics: dict[str, Any] = Field(default_factory=dict)
    claims: tuple[ObservedClaim, ...] = ()
    deviations: tuple[str, ...] = ()
    affected_fields: tuple[str, ...] = ()
    recommended_action: Literal[
        "revise_plan",
        "revise_proposal",
        "revise_method",
        "revise_idea",
        "conclude_design",
    ] = "revise_plan"
    artifact_uris: tuple[str, ...] = ()


@scoped_read
def build_handoff(conn: sqlite3.Connection, *, run_id: str = "workspace", target_version_id: str | None = None) -> dict[str, Any]:
    """Project the active qualified/latest ExperimentPlan or Proposal into a standalone JSON contract."""
    research = ResearchService(conn)
    snap = research.snapshot()
    contract = snap.get("topic_contract")
    all_versions = snap.get("artifacts") or []
    by_id = {v["version_id"]: v for v in all_versions}

    chosen = None
    if target_version_id:
        chosen = by_id.get(target_version_id) or research.get_version(target_version_id)
        if not chosen:
            raise FrameworkError("version_not_found", f"Target version not found: {target_version_id}")
    else:
        for stage in ("experiment_plan", "proposal", "method", "idea"):
            stage_heads = [
                v for v in all_versions
                if v["kind"] == stage and (research.head(v["artifact_id"]) or {}).get("version_id") == v["version_id"]
            ]
            eligible = [v for v in stage_heads if (v.get("eligibility") or {}).get("qualification") == "eligible"]
            if eligible:
                chosen = eligible[-1]
                break
            if stage_heads and chosen is None:
                chosen = stage_heads[-1]

    if chosen is None:
        raise FrameworkError("handoff_artifact_missing", "No research design artifact is available for downstream export")

    elig = chosen.get("eligibility") or research.eligibility(chosen["version_id"])
    eids = [e["evidence_id"] for e in chosen.get("evidence", []) if isinstance(e, dict) and e.get("evidence_id")]
    cited_evidence = []
    if eids and has_table(conn, "evidence"):
        placeholders = ",".join("?" for _ in eids)
        ev_rows = rows(
            conn,
            f"SELECT e.evidence_id,e.paper_id,e.claim,e.quote,p.title AS paper_title "
            f"FROM evidence e LEFT JOIN papers p ON p.paper_id=e.paper_id WHERE e.evidence_id IN ({placeholders})",
            tuple(eids),
        )
        cited_evidence = [dict(r) for r in ev_rows]

    body = {
        "schema_version": HANDOFF_SCHEMA,
        "run_id": run_id,
        "round_id": research_rounds.scope_id(conn),
        "topic": ((contract or {}).get("payload") or {}).get("topic") or run_id,
        "topic_contract_version": (contract or {}).get("version_id"),
        "source_stage": chosen["kind"],
        "source_version_id": chosen["version_id"],
        "artifact_id": chosen["artifact_id"],
        "qualification": elig.get("qualification"),
        "review_completed": bool(elig.get("review_completed")),
        "empirically_validated": False,
        "payload": chosen["payload"],
        "carried_limits": elig.get("carried_limits") or [],
        "cited_evidence": cited_evidence,
    }
    return {**body, "handoff_sha256": digest(body)}


def export_handoff(workspace: str | Path, output: str | Path | None = None, *, target_version_id: str | None = None) -> dict[str, Any]:
    ws = Path(workspace).resolve()
    db_path = ws / "research.db"
    if not db_path.is_file():
        raise FrameworkError("workspace_missing", f"Missing research.db in {ws}")
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        handoff = build_handoff(conn, run_id=ws.name, target_version_id=target_version_id)
    if output is not None:
        out_path = Path(output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return handoff


def ingest_downstream_feedback(
    conn: sqlite3.Connection,
    feedback_input: dict[str, Any] | DownstreamResultFeedback,
    *,
    idempotency_key: str,
    actor: str = "downstream-experiment",
) -> dict[str, Any]:
    """Validate external experiment feedback and record it as a verifiable R1/R2 reopen trigger."""
    feedback = (
        feedback_input
        if isinstance(feedback_input, DownstreamResultFeedback)
        else DownstreamResultFeedback.model_validate(feedback_input)
    )
    research = ResearchService(conn)
    science = PolicyScienceService(conn)
    science.initialize()

    version = research.get_version(feedback.target_version_id)
    if not version:
        raise FrameworkError("version_not_found", f"Unknown target_version_id: {feedback.target_version_id}")
    head = research.head(version["artifact_id"])
    if not head or head["version_id"] != version["version_id"]:
        raise FrameworkError("stale_snapshot", "Feedback target_version_id is no longer the current artifact head")

    expected_handoff = build_handoff(conn, run_id="workspace", target_version_id=feedback.target_version_id)
    # Match ignoring workspace run_id label if caller exported via UI vs CLI
    normalized_expected = {**expected_handoff}
    normalized_expected.pop("handoff_sha256", None)
    valid_hashes = {expected_handoff["handoff_sha256"]}
    if feedback.handoff_sha256 not in valid_hashes:
        # Also check run_id from DB directory name if bound to file
        db_file = conn.execute("PRAGMA database_list").fetchone()[2]
        if db_file:
            ws_handoff = build_handoff(conn, run_id=Path(db_file).resolve().parent.name, target_version_id=feedback.target_version_id)
            valid_hashes.add(ws_handoff["handoff_sha256"])
    if feedback.handoff_sha256 not in valid_hashes:
        raise FrameworkError("handoff_hash_mismatch", "Downstream feedback handoff_sha256 does not match the frozen artifact handoff")

    if feedback.affected_fields:
        allowed_fields = reopening.editable_fields(version["kind"])
        invalid = [f for f in feedback.affected_fields if f not in allowed_fields]
        if invalid:
            raise FrameworkError("invalid_affected_fields", f"Fields not editable on {version['kind']}: {invalid}")

    mandate = science.mandate()
    mandate_version = (mandate or {}).get("mandate_version")
    is_plan = version["kind"] == "experiment_plan"
    resolution = "revise_plan" if is_plan else "revise_research"

    req = science.request_user_input(
        {
            "status": "needs_user_decision",
            "plan_version_id": version["version_id"],
            "expected_mandate_version": mandate_version,
            "question": f"Downstream experiment feedback for {version['kind']} {version['version_id'][:16]}",
            "reason": feedback.summary,
            "options": [resolution, "keep_current_design"],
            "idempotency_key": f"{idempotency_key}:request",
        }
    )
    answer_payload = {
        "resolution": resolution if feedback.recommended_action != "conclude_design" else "keep_current_design",
        "reason": feedback.summary,
        "recommended_action": feedback.recommended_action,
        "affected_fields": list(feedback.affected_fields),
        "downstream_feedback": feedback.model_dump(mode="json"),
        "empirically_validated": False,
    }
    resp = science.respond(
        req["request_id"],
        expected_mandate_version=mandate_version,
        idempotency_key=f"{idempotency_key}:response",
        answer=answer_payload,
        actor=actor if actor not in {"system", "policy"} else "downstream-experiment",
    )
    reopen_triggers = reopening.candidates(conn, version["version_id"])
    return {
        "status": "recorded",
        "request_id": req["request_id"],
        "response_id": resp["response_id"],
        "target_version_id": version["version_id"],
        "target_kind": version["kind"],
        "empirically_validated": False,
        "reopen_candidates": reopen_triggers,
    }


def ingest_feedback_cli(workspace: str | Path, feedback_file: str | Path, *, idempotency_key: str, actor: str = "downstream-experiment") -> dict[str, Any]:
    ws = Path(workspace).resolve()
    db_path = ws / "research.db"
    if not db_path.is_file():
        raise FrameworkError("workspace_missing", f"Missing research.db in {ws}")
    payload = json.loads(Path(feedback_file).read_text(encoding="utf-8"))
    db = Database(db_path)
    try:
        runtime = RuntimeService(db.conn)
        runtime.initialize()
        round_id = research_rounds.active_id(db.conn)
        cmd = {"kind": "research_response", "subkind": "downstream_result_feedback", "target_version_id": payload.get("target_version_id"), "handoff_sha256": payload.get("handoff_sha256")}
        exec_rec = runtime.submit(
            cmd,
            idempotency_key=f"cli:{idempotency_key}",
            source="cli",
            actor=actor,
            budget_microusd=0,
            config={"mode": "local", **({"round_id": round_id} if round_id else {})},
        )
        if exec_rec["status"] in TERMINAL and exec_rec.get("result"):
            return exec_rec["result"]
        with execution_scope(db, kind="research_response", execution_id=exec_rec["execution_id"]):
            res = ingest_downstream_feedback(db.conn, payload, idempotency_key=idempotency_key, actor=actor)
            runtime.finish(exec_rec["execution_id"], result=res)
            return res
    finally:
        db.close()
