"""Trust-constrained Idea portfolio search and deterministic convergence.

The reviewer supplies structured, reference-bound judgments.  This module owns
the search gate, direction grouping, frontier calculation and selection rule.
No model output can directly promote an Idea or rewrite an existing Review.
"""
from __future__ import annotations

import itertools
import hashlib
import json
import sqlite3
from typing import Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..p1a.db import now
from .store import canonical, digest, has_table, transaction


PROTOCOL = "idea-portfolio/v1"
REVIEW_PROTOCOL = "idea-portfolio-review/v1"
RECEIPT_PROTOCOL = "idea-portfolio-receipt/v1"
REPORT_PROTOCOL = "idea-portfolio-report/v1"
SELECTION_RULE = "bottleneck-then-novelty/v1"
NOVELTY_FIELDS = (
    "problem_reframing",
    "mechanism_distinctiveness",
    "nearest_work_contrast",
    "grounded_information_gain",
)
ACTIONABILITY_FIELDS = (
    "decisive_test",
    "metric",
    "dependency_path",
    "falsifier",
)
RELATIONS = ("duplicate", "variant", "related", "distinct")


REVIEW_SYSTEM = """You independently compare a frozen set of research Idea candidates.
Use only the supplied topic, candidate payloads, evidence, nearest-work materials and completed Idea Review summaries.
Do not infer the identity of the generating system, costs, prior selections or historical votes.
For each anonymous candidate score, from 0 to 4:
- problem_reframing: whether it changes a problem assumption, boundary or explanatory target rather than paraphrasing a known idea;
- mechanism_distinctiveness: whether the causal or methodological mechanism differs materially from nearest work;
- nearest_work_contrast: whether the supplied contrast is specific, evidence-consistent and non-trivial;
- grounded_information_gain: whether a discriminating test would reduce a valuable uncertainty;
- decisive_test, metric, dependency_path and falsifier: whether the Idea is sufficiently actionable for the next design stage.
Novelty is relative to the supplied literature boundary, not a claim of global originality.
A legitimate unresolved resource or empirical dependency with a resolution path is not a hard failure.
Hard fail only for misleading supplied evidence, unsupported factual claims, fabricated execution/results, hidden material
uncertainty that changes the claim, or internally contradictory definitions. Every hard failure must cite exact supplied
evidence IDs and/or candidate fields using candidate:<alias>/<field-path> references.
Return exactly one JSON object:
{"protocol":"idea-portfolio-review/v1",
 "candidates":[{"candidate_ref":"A","problem_reframing":0-4,"mechanism_distinctiveness":0-4,
 "nearest_work_contrast":0-4,"grounded_information_gain":0-4,"decisive_test":0-4,
 "metric":0-4,"dependency_path":0-4,"falsifier":0-4,"hard_fail":false,
 "hard_fail_reasons":[{"reason":"...","evidence_refs":[],"artifact_refs":["candidate:A/payload/mechanism"]}],
 "reason":"..."}],
 "pairings":[{"left_ref":"A","right_ref":"B",
 "relation":"duplicate|variant|related|distinct","core_difference":"...","reason":"..."}]}
Assess every candidate exactly once and every unordered candidate pair exactly once. When exactly one candidate is
supplied, return an empty pairings array. Do not return a weighted total, a winner, a selection, a promotion or a
revised candidate. The program computes those from this frozen response.
"""


class IdeaPortfolioConfig(Contract):
    protocol: Literal["idea-portfolio/v1"]
    direction_target: Literal[3] = 3
    repair_limit_per_lineage: Literal[1, 2] = 2
    winner_reselection_limit: Literal[1] = 1
    novelty_floor: int = Field(default=3, ge=0, le=4, strict=True)
    actionability_floor: int = Field(default=3, ge=0, le=4, strict=True)
    selection_rule: Literal["bottleneck-then-novelty/v1"] = SELECTION_RULE
    max_supplementary_papers: int | None = Field(default=None, ge=2, strict=True, exclude_if=lambda v: v is None)


class HardFail(Contract):
    reason: str = Field(min_length=3)
    evidence_refs: tuple[str, ...] = ()
    artifact_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def supported(self):
        if not self.evidence_refs and not self.artifact_refs:
            raise ValueError("hard failures require an evidence or artifact reference")
        return self


class CandidateAssessment(Contract):
    candidate_ref: str = Field(pattern=r"^[A-Z]$")
    problem_reframing: int = Field(ge=0, le=4, strict=True)
    mechanism_distinctiveness: int = Field(ge=0, le=4, strict=True)
    nearest_work_contrast: int = Field(ge=0, le=4, strict=True)
    grounded_information_gain: int = Field(ge=0, le=4, strict=True)
    decisive_test: int = Field(ge=0, le=4, strict=True)
    metric: int = Field(ge=0, le=4, strict=True)
    dependency_path: int = Field(ge=0, le=4, strict=True)
    falsifier: int = Field(ge=0, le=4, strict=True)
    hard_fail: bool = False
    hard_fail_reasons: tuple[HardFail, ...] = ()
    reason: str = Field(min_length=3)

    @model_validator(mode="after")
    def coherent_failure(self):
        if self.hard_fail != bool(self.hard_fail_reasons):
            raise ValueError("hard_fail and hard_fail_reasons must be set together")
        return self


class CandidateRelation(Contract):
    left_ref: str = Field(pattern=r"^[A-Z]$")
    right_ref: str = Field(pattern=r"^[A-Z]$")
    relation: Literal["duplicate", "variant", "related", "distinct"]
    core_difference: str = Field(min_length=3)
    reason: str = Field(min_length=3)

    @model_validator(mode="after")
    def ordered(self):
        if self.left_ref >= self.right_ref:
            raise ValueError("candidate pair references must be distinct and sorted")
        return self


class PortfolioReviewOutput(Contract):
    protocol: Literal["idea-portfolio-review/v1"]
    # A single-eligible fallback reviews its only admissible direction; the
    # pairings list is then empty because there is no unordered pair to judge.
    candidates: tuple[CandidateAssessment, ...] = Field(min_length=1)
    pairings: tuple[CandidateRelation, ...] = ()


def ensure_schema(conn: sqlite3.Connection) -> None:
    from .store import ensure_schema as ensure_r1_schema
    ensure_r1_schema(conn)


def config_from_mandate(mandate: dict | None) -> IdeaPortfolioConfig | None:
    value = (mandate or {}).get("idea_portfolio")
    if isinstance(value, dict) and value.get('protocol') == 'candidate-comparison/v2':
        return None
    return IdeaPortfolioConfig.model_validate(value) if value else None


def parse_config(value):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    if isinstance(value, dict) and value.get('protocol') == 'candidate-comparison/v2':
        from .candidate_comparison import CandidateComparisonConfig
        return CandidateComparisonConfig.model_validate(value)
    return IdeaPortfolioConfig.model_validate(value)


def active(conn) -> bool:
    """Whether the active research round freezes an Idea portfolio protocol."""
    if has_table(conn, "research_commands"):
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC"
        ):
            try:
                data = json.loads(cmd["result_json"] or "{}")
                if data.get("idea_portfolio"):
                    return True
            except (ValueError, TypeError):
                continue
    if has_table(conn, "policy_science_mandates"):
        from ..experiments.responsibility import read_mandate
        mandate = read_mandate(conn)
        return bool(mandate and mandate.get("idea_portfolio"))
    return False


def candidate_versions(research, artifacts: list[dict]) -> list[dict]:
    result = []
    for artifact in artifacts:
        if artifact.get("kind") != "idea":
            continue
        head = research.head(artifact["artifact_id"])
        if not head:
            continue
        version = research.get_version(head["version_id"])
        if version:
            result.append(version)
    return sorted(result, key=lambda item: digest(item["version_id"]))


def review_complete(research, version: dict) -> bool:
    return bool(research.eligibility(version["version_id"]).get("review_completed"))


def _reviewed_parent(research, version_id: str, cache: dict) -> bool:
    """Whether an ancestor version already completed an independent Review.

    A revision made before any Review exists is a source-boundary revision and
    does not consume the per-lineage scientific repair quota. Any post-Review
    revision does, regardless of the verdict that triggered it.
    """
    if version_id in cache:
        return cache[version_id]
    conn = research.conn
    found = False
    if has_table(conn, "research_review_bundles"):
        from .reviews import evaluate_bundle

        for saved in conn.execute(
            "SELECT bundle_id FROM research_review_bundles "
            "WHERE json_extract(binding_json,'$.version_id')=? ORDER BY rowid DESC",
            (version_id,),
        ):
            assessment = evaluate_bundle(conn, saved["bundle_id"])
            if assessment.get("review_completed"):
                found = True
                break
    cache[version_id] = found
    return found


def repair_history(research, version: dict) -> tuple[int, int]:
    """Scientific repairs and pre-review source revisions are different budgets.

    Only a revision whose immediate parent completed an independent Review with
    a non-pass outcome consumes ``repair_limit_per_lineage``. Revisions made to
    escape exhausted source searches before any Review are bounded separately.
    """
    scientific = source = 0
    cache: dict = {}
    seen: set[str] = set()
    count_source = True
    parent_id = version.get("parent_version_id")
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = research.get_version(parent_id)
        if not parent:
            break
        if _reviewed_parent(research, parent_id, cache):
            scientific += 1
            # Source-boundary revisions belong to the current unreviewed cycle
            # only; history before the latest completed Review is not charged.
            count_source = False
        elif count_source:
            source += 1
        parent_id = parent.get("parent_version_id")
    return scientific, source


def _candidate_rows(research, candidates: list[dict], config: IdeaPortfolioConfig):
    rows, repairs_remaining = [], []
    for version in candidates:
        qualification = research.eligibility(version["version_id"])
        repairs, source_revisions = repair_history(research, version)
        row = {
            "version_id": version["version_id"],
            "artifact_id": version["artifact_id"],
            "content_hash": version["content_hash"],
            "operator": version["payload"].get("operator"),
            "revision_number": version["revision_number"],
            "repairs_used": repairs,
            "source_revisions": source_revisions,
            "review_completed": bool(qualification.get("review_completed")),
            "qualification": qualification.get("qualification"),
            "review_bundle_id": qualification.get("review_bundle_id"),
        }
        rows.append(row)
        if (
            row["review_completed"]
            and row["qualification"] != "eligible"
            and repairs < config.repair_limit_per_lineage
        ):
            repairs_remaining.append(version["version_id"])
    return rows, repairs_remaining


def _exploration(rows: list[dict], repairs_remaining: list[str], config: IdeaPortfolioConfig) -> dict:
    """Deterministic direction exhaustion used by readiness and packet binding.

    Three reviewed directions with no remaining repair define the exploration
    phase as exhausted. One eligible direction then degrades gracefully to a
    single-candidate portfolio instead of blocking every legal action.
    """
    reviewed = bool(rows) and all(row["review_completed"] for row in rows)
    eligible = [row for row in rows if row["qualification"] == "eligible"]
    exhausted = (
        len(rows) >= config.direction_target and reviewed and not repairs_remaining
    )
    single = exhausted and len(eligible) == 1
    return {
        "all_reviewed": reviewed,
        "eligible_count": len(eligible),
        "exploration_exhausted": exhausted,
        "single_eligible_fallback": single,
        "review_candidate_ids": (
            [eligible[0]["version_id"]] if single else [row["version_id"] for row in rows]
        ),
    }


def _saved_selection_jobs(conn):
    if not has_table(conn, "jobs"):
        return
    for saved in conn.execute(
        "SELECT payload FROM jobs WHERE status='done' ORDER BY rowid DESC"
    ):
        try:
            payload = json.loads(saved["payload"] or "{}")
        except (TypeError, ValueError):
            continue
        decision = payload.get("decision") or payload
        if decision.get("action") == "select_candidate":
            yield decision


def selected_receipt(conn, research) -> dict | None:
    """Return the successful portfolio selection that still owns current selection."""
    selection = research.current_selection()
    if not selection:
        return None
    for decision in _saved_selection_jobs(conn):
        portfolio_id = (decision.get("parameters") or {}).get("portfolio_id")
        if not portfolio_id or decision.get("target_version") != selection.get("version_id"):
            continue
        value = get(conn, portfolio_id)
        if value and value["receipt"].get("winner_version_id") == selection["version_id"]:
            return value
    return None


def winner_invalidation(conn, research, selected: dict | None) -> dict | None:
    """Describe exact facts that make a previously selected winner unusable."""
    if selected is None:
        return None
    receipt = selected["receipt"]
    winner = receipt.get("winner_version_id")
    version = research.get_version(winner) if winner else None
    qualification = research.eligibility(winner) if version else {}
    score = (receipt.get("scores") or {}).get(winner) or {}
    head = research.head(version["artifact_id"]) if version else None
    contract = research.current_contract() or {}
    reasons = []
    if receipt.get("topic_contract_version") != contract.get("version_id"):
        reasons.append("topic_contract_changed")
    if not version:
        reasons.append("winner_missing")
    elif not head or head.get("version_id") != winner:
        reasons.append("winner_version_superseded")
    if version and receipt.get("candidate_hashes", {}).get(winner) != version.get("content_hash"):
        reasons.append("winner_content_changed")
    if version and (
        score.get("review_completed") != bool(qualification.get("review_completed"))
        or score.get("review_qualification") != qualification.get("qualification")
        or score.get("review_bundle_id") != qualification.get("review_bundle_id")
        or score.get("review_binding_fingerprint") != qualification.get("binding_fingerprint")
    ):
        reasons.append("winner_review_changed")
    if not reasons:
        return None
    facts = {
        "protocol": "idea-portfolio-invalidation/v1",
        "portfolio_id": receipt["portfolio_id"],
        "winner_version_id": winner,
        "current_head_version_id": head.get("version_id") if head else None,
        "current_head_content_hash": head.get("content_hash") if head else None,
        "current_head_artifact_id": head.get("artifact_id") if head else None,
        "topic_contract_version": contract.get("version_id"),
        "review_completed": bool(qualification.get("review_completed")),
        "review_qualification": qualification.get("qualification"),
        "review_bundle_id": qualification.get("review_bundle_id"),
        "review_binding_fingerprint": qualification.get("binding_fingerprint"),
        "reasons": reasons,
    }
    return {
        **facts,
        "supersedes_portfolio_id": receipt["portfolio_id"],
        "invalidated_winner_version_id": winner,
        "invalidation_ref": "idea-portfolio-invalidation-" + digest(facts)[:24],
        "reselect_generation": int(receipt.get("reselect_generation") or 0) + 1,
        "reselect_reason": ", ".join(reasons),
    }


def project_status(conn, research, mandate: dict | None, artifacts: list[dict]) -> dict | None:
    config = config_from_mandate(mandate)
    if config is None:
        return None
    candidates = candidate_versions(research, artifacts)
    used_operators = [item["payload"].get("operator") for item in candidates]
    operators_unique = len(used_operators) == len(set(used_operators))
    remaining_operators = [
        operator
        for operator in (
            "transfer",
            "combine",
            "resolve_conflict",
            "boundary_test",
            "measurement",
            "substitute",
        )
        if operator not in used_operators
    ]
    rows, repairs_remaining = _candidate_rows(research, candidates, config)
    candidate_ids = [row["version_id"] for row in rows]
    exploration = _exploration(rows, repairs_remaining, config)
    all_reviewed = exploration["all_reviewed"]
    eligible_count = exploration["eligible_count"]
    exploration_exhausted = exploration["exploration_exhausted"]
    single_eligible_fallback = exploration["single_eligible_fallback"]
    review_candidate_ids = exploration["review_candidate_ids"]
    latest = latest_for_candidates(conn, review_candidate_ids)
    if latest:
        current = latest["receipt"].get("candidate_version_ids") == review_candidate_ids
        current = current and latest["receipt"].get("candidate_hashes") == {
            row["version_id"]: row["content_hash"] for row in rows
            if row["version_id"] in review_candidate_ids
        }
    else:
        current = False
    if latest and current:
        try:
            require_current(conn, research, latest["portfolio_id"])
        except FrameworkError:
            current = False
    selected = selected_receipt(conn, research)
    invalidation = winner_invalidation(conn, research, selected)
    selected_valid = bool(selected and invalidation is None)
    if latest and not current:
        latest = None
    if selected_valid:
        active = selected
    else:
        active = latest
    reselect_exhausted = bool(
        invalidation
        and active is None
        and invalidation["reselect_generation"] > config.winner_reselection_limit
    )
    invalidated_ids = {
        version_id
        for version_id in (
            invalidation.get("invalidated_winner_version_id") if invalidation else None,
            (active or {}).get("receipt", {}).get("winner_version_id"),
            (selected or {}).get("receipt", {}).get("winner_version_id") if selected_valid else None,
        )
        if version_id
    }
    for row in rows:
        if (
            row["version_id"] == (invalidation or {}).get("current_head_version_id")
            and row["artifact_id"] == (invalidation or {}).get("current_head_artifact_id")
        ):
            row["portfolio_state"] = "invalidated_winner_lineage"
        elif row["version_id"] == (invalidation or {}).get("invalidated_winner_version_id"):
            row["portfolio_state"] = "invalidated_winner"
        elif row["version_id"] in invalidated_ids:
            row["portfolio_state"] = (
                "selected_winner"
                if selected_valid and row["version_id"] == selected["receipt"]["winner_version_id"]
                else "portfolio_winner"
            )
        elif row["qualification"] == "eligible":
            row["portfolio_state"] = "eligible"
        else:
            row["portfolio_state"] = row["qualification"] or "unreviewed"
    review_failure = None
    if has_table(conn, "jobs"):
        for job in conn.execute(
            "SELECT job_id,status,error,payload FROM jobs "
            "WHERE kind='policy_review_portfolio' AND status IN ('failed','blocked') "
            "ORDER BY rowid DESC"
        ):
            try:
                decision = json.loads(job["payload"]).get("decision") or {}
            except (TypeError, ValueError):
                continue
            requested = (decision.get("parameters") or {}).get("candidate_version_ids")
            if (isinstance(requested, list) and len(requested) == len(set(requested))
                    and set(requested) == set(review_candidate_ids)):
                review_failure = {
                    "job_id": job["job_id"],
                    "status": job["status"],
                    "error": job["error"],
                }
                break
    if active:
        review_failure = None
    review_ready = (
        len(rows) == config.direction_target
        and all_reviewed
        and not repairs_remaining
        and (eligible_count >= 2 or (exploration_exhausted and eligible_count == 1))
        and operators_unique
        and active is None
        and not reselect_exhausted
        and review_failure is None
    )
    # Zero admissible directions after every repair need a clean, auditable
    # exit instead of unbounded evidence acquisition. A failed exact portfolio
    # review has no remaining legal alternative once exploration is exhausted.
    portfolio_exhausted = False
    exhaustion_reason = None
    if exploration_exhausted and active is None and selected is None:
        if eligible_count == 0:
            portfolio_exhausted = True
            exhaustion_reason = "no_eligible_direction_after_repairs"
        elif review_failure is not None:
            portfolio_exhausted = True
            exhaustion_reason = "portfolio_review_failed_after_repairs"
    selection_ready = bool(active and active["receipt"].get("winner_version_id"))
    supp_extra = {}
    if config.max_supplementary_papers is not None:
        from .design_oversight import supplementary_admitted_paper_ids
        supp_extra = {"supplementary_admitted_count": len(supplementary_admitted_paper_ids(conn))}
    return {
        "protocol": PROTOCOL,
        "config": config.model_dump(mode="json"),
        **supp_extra,
        "initial_candidate_count": len(rows),
        "direction_target": config.direction_target,
        "remaining_operators": remaining_operators,
        "operators_unique": operators_unique,
        "candidates": rows,
        "repairs_remaining": repairs_remaining,
        "eligible_count": eligible_count,
        "exploration_exhausted": exploration_exhausted,
        "single_eligible_fallback": single_eligible_fallback,
        "review_candidate_ids": review_candidate_ids,
        "review_ready": review_ready,
        "review_failure": review_failure,
        "portfolio_exhausted": portfolio_exhausted,
        "exhaustion_reason": exhaustion_reason,
        "portfolio_id": active["portfolio_id"] if active else None,
        "selection_ready": selection_ready,
        "winner_version_id": active["receipt"].get("winner_version_id") if active else None,
        "novelty_limited": active["receipt"].get("novelty_limited") if active else None,
        "actionability_limited": active["receipt"].get("actionability_limited") if active else None,
        "trusted_yield": active["receipt"].get("trusted_yield") if active else 0,
        "selected_portfolio_id": selected["portfolio_id"] if selected else None,
        "selected_portfolio_valid": selected_valid,
        "winner_reopen_available": bool(
            selected_valid
            and int(selected["receipt"].get("reselect_generation") or 0)
            < config.winner_reselection_limit
        ),
        "invalidated_portfolio_id": invalidation["supersedes_portfolio_id"] if invalidation else None,
        "invalidated_winner_version_id": invalidation.get("invalidated_winner_version_id") if invalidation else None,
        "invalidation_ref": invalidation.get("invalidation_ref") if invalidation else None,
        "reselect_required": bool(invalidation and active is None),
        "reselect_exhausted": reselect_exhausted,
        "reselect_generation": int((active or selected or {}).get("receipt", {}).get(
            "reselect_generation"
        ) or 0),
        "coverage_missing": len(rows) < config.direction_target,
    }


def candidate_cost(conn, version: dict) -> int:
    jobs = {version.get("job_id")} if version.get("job_id") else set()
    if has_table(conn, "research_review_bundles"):
        for bundle in conn.execute(
            "SELECT job_id FROM research_review_bundles "
            "WHERE json_extract(binding_json,'$.version_id')=?",
            (version["version_id"],),
        ):
            jobs.add(bundle["job_id"])
    if has_table(conn, "research_review_attempts"):
        for attempt in conn.execute(
            "SELECT a.job_id FROM research_review_attempts a "
            "JOIN research_review_bundles b ON b.bundle_id=a.bundle_id "
            "WHERE json_extract(b.binding_json,'$.version_id')=?",
            (version["version_id"],),
        ):
            jobs.add(attempt["job_id"])
    jobs = {job for job in jobs if job}
    if not jobs:
        return 0
    marks = ",".join("?" for _ in jobs)
    if has_table(conn, "calls"):
        row = conn.execute(
            "SELECT COALESCE(SUM(COALESCE(cost_microusd,0)+COALESCE(held_microusd,0)),0) "
            "FROM calls WHERE job_id IN (" + marks + ")",
            tuple(sorted(jobs)),
        ).fetchone()
        return int(row[0] or 0)
    if has_table(conn, "execution_attempts"):
        row = conn.execute(
            "SELECT COALESCE(SUM(COALESCE(cost_microusd,0)+COALESCE(held_microusd,0)),0) "
            "FROM execution_attempts WHERE job_id IN (" + marks + ")",
            tuple(sorted(jobs)),
        ).fetchone()
        return int(row[0] or 0)
    return 0


def _review_summary(conn, version: dict) -> dict:
    qualification = version.get("eligibility") or {}
    bundle_id = qualification.get("review_bundle_id")
    # Scientific review findings are visible; the portfolio reviewer does not
    # see the program's eligibility label or the final selection state.
    result = {"items": {}}
    if not bundle_id or not has_table(conn, "research_review_bundles"):
        return result
    from .reviews import evaluate_bundle

    assessed = evaluate_bundle(conn, bundle_id)
    for criterion, item in assessed.get("items", {}).items():
        result["items"][criterion] = {
            "passed": item.get("passed"),
            "verdicts": [
                {
                    "verdict": vote.get("verdict"),
                    "reason": vote.get("reason"),
                    "required_changes": vote.get("required_changes", []),
                }
                for vote in item.get("votes", [])
            ],
        }
    return result


def build_packet(conn, research, mandate: dict, artifacts: list[dict]) -> dict:
    config = config_from_mandate(mandate)
    if config is None:
        raise FrameworkError("idea_portfolio_not_enabled", "This mandate has no Idea portfolio protocol")
    candidates = candidate_versions(research, artifacts)
    rows, repairs_remaining = _candidate_rows(research, candidates, config)
    exploration = _exploration(rows, repairs_remaining, config)
    if exploration["single_eligible_fallback"]:
        # Graceful fallback (user decision: Option A): the only admissible
        # direction is reviewed as a one-candidate portfolio with no pairings.
        admitted = set(exploration["review_candidate_ids"])
        candidates = [item for item in candidates if item["version_id"] in admitted]
    if len(candidates) not in {1, config.direction_target}:
        raise FrameworkError("idea_portfolio_incomplete", "The portfolio needs every frozen Idea direction")
    selected = selected_receipt(conn, research)
    invalidation = winner_invalidation(conn, research, selected)
    if invalidation and invalidation["reselect_generation"] > config.winner_reselection_limit:
        raise FrameworkError(
            "idea_portfolio_reselection_limit",
            "The selected winner was invalidated again after one automatic reselection; request a user decision",
        )
    scope = set((research.current_contract() or {}).get("payload", {}).get("scope_rq_ids", []))
    aliases = {}
    cards = []
    for index, version in enumerate(candidates):
        alias = chr(ord("A") + index)
        aliases[alias] = version["version_id"]
        qualification = research.eligibility(version["version_id"])
        evidence = []
        for item in version.get("evidence", []):
            evidence.append(
                {
                    "evidence_id": item.get("evidence_id"),
                    "claim": item.get("claim"),
                    "quote": item.get("quote"),
                    "conditions": (item.get("payload") or {}).get("conditions", []),
                    "limitations": (item.get("payload") or {}).get("limitations", []),
                }
            )
        cards.append(
            {
                "candidate_ref": alias,
                "payload": version["payload"],
                "evidence": evidence,
                "review": _review_summary(conn, {**version, "eligibility": qualification}),
                "lineage_id": version["lineage_id"],
                "revision_number": version["revision_number"],
            }
        )
    contract = research.current_contract()
    packet = {
        "protocol": REVIEW_PROTOCOL,
        "selection_rule": SELECTION_RULE,
        "topic": {
            "version_id": contract["version_id"],
            "topic": contract["payload"]["topic"],
            "scope_rq_ids": contract["payload"]["scope_rq_ids"],
            "questions": [
                item
                for item in contract["payload"]["questions"]
                if item["rq_id"] in scope
            ],
        },
        "candidates": cards,
        "thresholds": {
            "novelty_floor": config.novelty_floor,
            "actionability_floor": config.actionability_floor,
            "trusted_yield_k": config.novelty_floor,
        },
        "boundary": {
            "global_novelty_claim": False,
            "trust_gate": "Only candidates with completed Review eligibility and no supported hard fail are admissible.",
            "unknown_policy": "A disclosed unresolved dependency with a resolution path is not a hard fail.",
        },
    }
    if invalidation:
        receipt = selected["receipt"]
        packet["portfolio_lineage"] = {
            "protocol": "idea-portfolio-lineage/v1",
            "supersedes_portfolio_id": receipt["portfolio_id"],
            "invalidation_ref": invalidation["invalidation_ref"],
            "invalidated_winner_version_id": invalidation["invalidated_winner_version_id"],
            "reselect_reason": invalidation["reselect_reason"],
            "reselect_generation": invalidation["reselect_generation"],
        }
    packet["candidate_mapping"] = aliases
    packet["packet_sha256"] = digest(
        {key: value for key, value in packet.items() if key != "candidate_mapping"}
    )
    return packet


def _pointer_parts(reference: str) -> tuple[str, list[str]]:
    if not reference.startswith("candidate:"):
        raise FrameworkError("idea_portfolio_reference_invalid", "Artifact references must start with candidate:")
    rest = reference[len("candidate:") :]
    alias, separator, path = rest.partition("/")
    if not separator or not alias or not path:
        raise FrameworkError("idea_portfolio_reference_invalid", "A candidate artifact reference needs an alias and field path")
    return alias, [part for part in path.split("/") if part]


def _validate_reference(packet: dict, reference: str, *, evidence: bool) -> None:
    if evidence:
        allowed = {
            item.get("evidence_id")
            for card in packet["candidates"]
            for item in card.get("evidence", [])
        }
        if reference not in allowed:
            raise FrameworkError("idea_portfolio_reference_invalid", "A hard fail cited evidence outside the portfolio packet")
        return
    alias, parts = _pointer_parts(reference)
    card = next((item for item in packet["candidates"] if item["candidate_ref"] == alias), None)
    if card is None:
        raise FrameworkError("idea_portfolio_reference_invalid", "A hard fail cited an unknown candidate")
    value = card
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise FrameworkError("idea_portfolio_reference_invalid", "A hard fail cited a missing candidate field")


def validate_output(packet: dict, raw: dict) -> PortfolioReviewOutput:
    try:
        output = PortfolioReviewOutput.model_validate(raw)
    except Exception as error:
        raise FrameworkError("idea_portfolio_output_invalid", str(error)) from error
    aliases = {card["candidate_ref"] for card in packet["candidates"]}
    found = [item.candidate_ref for item in output.candidates]
    if len(found) != len(set(found)) or set(found) != aliases:
        raise FrameworkError("idea_portfolio_output_invalid", "Every supplied candidate must be assessed exactly once")
    expected_pairs = {
        tuple(sorted(pair))
        for pair in itertools.combinations(sorted(aliases), 2)
    }
    actual_pairs = {(item.left_ref, item.right_ref) for item in output.pairings}
    if actual_pairs != expected_pairs:
        raise FrameworkError("idea_portfolio_output_invalid", "Every candidate pair must have exactly one diversity relation")
    for candidate in output.candidates:
        for failure in candidate.hard_fail_reasons:
            for reference in failure.evidence_refs:
                _validate_reference(packet, reference, evidence=True)
            for reference in failure.artifact_refs:
                _validate_reference(packet, reference, evidence=False)
    return output


def _candidate_score(conn, research, version: dict, assessment: CandidateAssessment) -> dict:
    novelty = min(getattr(assessment, field) for field in NOVELTY_FIELDS)
    actionability = min(getattr(assessment, field) for field in ACTIONABILITY_FIELDS)
    qualification = research.eligibility(version["version_id"])
    trust_pass = qualification.get("qualification") == "eligible" and not assessment.hard_fail
    return {
        "version_id": version["version_id"],
        "artifact_id": version["artifact_id"],
        "content_hash": version["content_hash"],
        "candidate_ref": assessment.candidate_ref,
        "operator": version["payload"].get("operator"),
        "novelty": novelty,
        "actionability": actionability,
        "grounded_information_gain": assessment.grounded_information_gain,
        "trust_pass": trust_pass,
        "review_qualification": qualification.get("qualification"),
        "review_completed": bool(qualification.get("review_completed")),
        "review_bundle_id": qualification.get("review_bundle_id"),
        "review_binding_fingerprint": qualification.get("binding_fingerprint"),
        "hard_fail": assessment.hard_fail,
        "hard_fail_reasons": [item.model_dump(mode="json") for item in assessment.hard_fail_reasons],
        "cost_microusd": candidate_cost(conn, version),
        "reason": assessment.reason,
    }


def _direction_groups(candidate_ids: list[str], pairings: tuple[CandidateRelation, ...], aliases: dict) -> list[list[str]]:
    by_alias = {alias: identity for alias, identity in aliases.items()}
    parent = {identity: identity for identity in candidate_ids}

    def find(value):
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    for pairing in pairings:
        if pairing.relation not in {"duplicate", "variant"}:
            continue
        left, right = by_alias[pairing.left_ref], by_alias[pairing.right_ref]
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a
    groups = {}
    for identity in candidate_ids:
        groups.setdefault(find(identity), []).append(identity)
    return sorted((sorted(values) for values in groups.values()), key=lambda values: digest(values))


def _selection_key(candidate: dict):
    return (
        -min(candidate["novelty"], candidate["actionability"]),
        -candidate["novelty"],
        -candidate["grounded_information_gain"],
        candidate["cost_microusd"],
        candidate["version_id"],
    )


def _largest_distinct_set(
    groups: list[list[str]],
    scores: dict,
    pairings: tuple[CandidateRelation, ...],
    aliases: dict,
    novelty_floor: int,
    actionability_floor: int,
) -> list[str]:
    alias_by_id = {identity: alias for alias, identity in aliases.items()}
    relation = {
        tuple(sorted((item.left_ref, item.right_ref))): item.relation
        for item in pairings
    }
    eligible = []
    for group in groups:
        trusted = [scores[identity] for identity in group if scores[identity]["trust_pass"]]
        if not trusted:
            continue
        champion = min(trusted, key=_selection_key)
        if (champion["novelty"] >= novelty_floor
                and champion["actionability"] >= actionability_floor):
            eligible.append((group, champion))

    def compatible(left, right):
        return all(
            relation[tuple(sorted((alias_by_id[a], alias_by_id[b])))]
            in {"related", "distinct"}
            for a in left[0]
            for b in right[0]
        )

    best = []
    for size in range(len(eligible), 0, -1):
        for subset in itertools.combinations(sorted(eligible), size):
            if all(compatible(left, right) for left, right in itertools.combinations(subset, 2)):
                best = [champion["version_id"] for _, champion in subset]
                break
        if best:
            break
    return best


def analyze(conn, research, packet: dict, output: PortfolioReviewOutput) -> dict:
    versions = {
        version["version_id"]: version
        for version in (
            research.get_version(identity)
            for identity in packet["candidate_mapping"].values()
        )
    }
    assessment_by_alias = {item.candidate_ref: item for item in output.candidates}
    scores = {}
    for alias, identity in packet["candidate_mapping"].items():
        scores[identity] = _candidate_score(
            conn, research, versions[identity], assessment_by_alias[alias]
        )
    groups = _direction_groups(sorted(scores), output.pairings, packet["candidate_mapping"])
    champions = []
    for group in groups:
        trusted = [scores[identity] for identity in group if scores[identity]["trust_pass"]]
        champion = min(trusted, key=_selection_key) if trusted else scores[group[0]]
        champions.append(champion)
    selectable = [item for item in champions if item["trust_pass"]]
    nondominated = []
    for candidate in selectable:
        dominated = any(
            other["novelty"] >= candidate["novelty"]
            and other["actionability"] >= candidate["actionability"]
            and (
                other["novelty"] > candidate["novelty"]
                or other["actionability"] > candidate["actionability"]
            )
            for other in selectable
            if other["version_id"] != candidate["version_id"]
        )
        if not dominated:
            nondominated.append(candidate)
    winner = min(nondominated, key=_selection_key) if nondominated else None
    thresholds = packet["thresholds"]
    yield_ids = _largest_distinct_set(
        groups,
        scores,
        output.pairings,
        packet["candidate_mapping"],
        thresholds["novelty_floor"],
        thresholds["actionability_floor"],
    )
    return {
        "scores": scores,
        "direction_groups": groups,
        "direction_champions": champions,
        "frontier_version_ids": [item["version_id"] for item in nondominated],
        "winner_version_id": winner["version_id"] if winner else None,
        "winner_artifact_id": winner["artifact_id"] if winner else None,
        "novelty_limited": bool(
            winner and winner["novelty"] < thresholds["novelty_floor"]
        ),
        "actionability_limited": bool(
            winner
            and winner["actionability"] < thresholds["actionability_floor"]
        ),
        "trusted_yield": len(yield_ids),
        "trusted_yield_version_ids": yield_ids,
        "coverage_missing": len(groups) < 3,
    }


def create_or_reuse(
    conn,
    *,
    research,
    packet: dict,
    output: PortfolioReviewOutput,
    reviewer: dict,
    job_id: str,
    call_ids: tuple[str, ...],
    cost_microusd: int,
) -> dict:
    ensure_schema(conn)
    lineage = packet.get("portfolio_lineage")
    if lineage:
        prior = get(conn, lineage.get("supersedes_portfolio_id"))
        observed = winner_invalidation(conn, research, selected_receipt(conn, research))
        if (
            prior is None
            or observed is None
            or lineage.get("protocol") != "idea-portfolio-lineage/v1"
            or lineage.get("invalidation_ref") != observed.get("invalidation_ref")
            or lineage.get("invalidated_winner_version_id")
            != observed.get("invalidated_winner_version_id")
            or lineage.get("reselect_generation") != observed.get("reselect_generation")
            or prior["receipt"].get("winner_version_id")
            != lineage.get("invalidated_winner_version_id")
            or int(prior["receipt"].get("reselect_generation") or 0) + 1
            != lineage.get("reselect_generation")
        ):
            raise FrameworkError(
                "idea_portfolio_lineage_invalid",
                "The reselection lineage does not match the selected winner's invalidation",
            )
    candidate_ids = [
        packet["candidate_mapping"][alias]
        for alias in sorted(packet["candidate_mapping"])
    ]
    candidate_hashes = {
        identity: research.get_version(identity)["content_hash"]
        for identity in candidate_ids
    }
    binding = {
        "protocol": PROTOCOL,
        "review_protocol": REVIEW_PROTOCOL,
        "topic_contract_version": packet["topic"]["version_id"],
        "candidate_version_ids": candidate_ids,
        "candidate_hashes": candidate_hashes,
        "packet_sha256": packet["packet_sha256"],
        "reviewer": reviewer,
        "thresholds": packet["thresholds"],
        "selection_rule": SELECTION_RULE,
        "portfolio_lineage": lineage,
    }
    binding_hash = digest(binding)
    portfolio_id = "idea-portfolio-" + binding_hash[:24]
    existing = get(conn, portfolio_id)
    if existing:
        return existing
    analysis = analyze(conn, research, packet, output)
    receipt = {
        "schema_version": RECEIPT_PROTOCOL,
        "portfolio_id": portfolio_id,
        "binding_sha256": binding_hash,
        "protocol": PROTOCOL,
        "review_protocol": REVIEW_PROTOCOL,
        "topic_contract_version": packet["topic"]["version_id"],
        "candidate_version_ids": candidate_ids,
        "candidate_hashes": candidate_hashes,
        "candidate_mapping": packet["candidate_mapping"],
        "packet_sha256": packet["packet_sha256"],
        "result_sha256": digest(output.model_dump(mode="json")),
        "reviewer": reviewer,
        "job_id": job_id,
        "call_ids": list(call_ids),
        "cost_microusd": int(cost_microusd),
        "thresholds": packet["thresholds"],
        "selection_rule": SELECTION_RULE,
        "supersedes_portfolio_id": (lineage or {}).get("supersedes_portfolio_id"),
        "invalidation_ref": (lineage or {}).get("invalidation_ref"),
        "invalidated_winner_version_id": (lineage or {}).get(
            "invalidated_winner_version_id"
        ),
        "reselect_reason": (lineage or {}).get("reselect_reason"),
        "reselect_generation": int((lineage or {}).get("reselect_generation") or 0),
        "created_at": now(),
        **analysis,
    }
    record = {
        "portfolio_id": portfolio_id,
        "binding_sha256": binding_hash,
        "binding": binding,
        "packet": packet,
        "result": output.model_dump(mode="json"),
        "receipt": receipt,
        "job_id": job_id,
        "created_at": receipt["created_at"],
    }
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                f"idea_portfolio:{binding_hash}",
                binding_hash,
                "idea_portfolio",
                job_id,
                canonical(record),
                receipt["created_at"],
            ),
        )
    return get(conn, portfolio_id)


def get(conn, portfolio_id: str) -> dict | None:
    if has_table(conn, "research_commands"):
        cmd = conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='idea_portfolio' "
            "AND json_extract(result_json,'$.portfolio_id')=? ORDER BY rowid DESC LIMIT 1",
            (portfolio_id,),
        ).fetchone()
        if cmd is not None:
            data = json.loads(cmd["result_json"])
            return {
                "portfolio_id": data["portfolio_id"],
                "binding_sha256": data["binding_sha256"],
                "job_id": data["job_id"],
                "created_at": data["created_at"],
                "binding": data["binding"],
                "packet": data["packet"],
                "result": data["result"],
                "receipt": data["receipt"],
            }
    if not has_table(conn, "research_idea_portfolios"):
        return None
    row = conn.execute(
        "SELECT * FROM research_idea_portfolios WHERE portfolio_id=?",
        (portfolio_id,),
    ).fetchone()
    if row is None:
        return None
    names = [item[0] for item in conn.execute(
        "SELECT * FROM research_idea_portfolios LIMIT 0"
    ).description]
    value = dict(zip(names, row))
    return {
        **{key: value[key] for key in value if not key.endswith("_json")},
        "binding": json.loads(value["binding_json"]),
        "packet": json.loads(value["packet_json"]),
        "result": json.loads(value["result_json"]),
        "receipt": json.loads(value["receipt_json"]),
    }


def latest_for_candidates(conn, candidate_ids: list[str]) -> dict | None:
    if not candidate_ids:
        return None
    if has_table(conn, "research_commands"):
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='idea_portfolio' ORDER BY rowid DESC"
        ):
            value = json.loads(cmd["result_json"])
            stored = value.get("receipt", {}).get("candidate_version_ids", [])
            if len(stored) == len(set(stored)) and set(stored) == set(candidate_ids):
                return {
                    "portfolio_id": value["portfolio_id"],
                    "binding_sha256": value["binding_sha256"],
                    "job_id": value["job_id"],
                    "created_at": value["created_at"],
                    "binding": value["binding"],
                    "packet": value["packet"],
                    "result": value["result"],
                    "receipt": value["receipt"],
                }
    if not has_table(conn, "research_idea_portfolios"):
        return None
    for row in conn.execute(
        "SELECT portfolio_id FROM research_idea_portfolios ORDER BY rowid DESC"
    ):
        value = get(conn, row["portfolio_id"])
        stored = value["receipt"].get("candidate_version_ids", []) if value else []
        if value and len(stored) == len(set(stored)) and set(stored) == set(candidate_ids):
            return value
    return None


def require_current(conn, research, portfolio_id: str) -> dict:
    value = get(conn, portfolio_id)
    if value is None:
        raise FrameworkError("idea_portfolio_missing", "The selected Idea portfolio receipt does not exist")
    receipt = value["receipt"]
    contract = research.current_contract() or {}
    if receipt.get("topic_contract_version") != contract.get("version_id"):
        raise FrameworkError("idea_portfolio_stale", "The topic contract changed after portfolio review")
    for identity in receipt["candidate_version_ids"]:
        version = research.get_version(identity)
        head = research.head(version["artifact_id"]) if version else None
        if not version or not head or head["version_id"] != identity:
            raise FrameworkError("idea_portfolio_stale", "A portfolio candidate is no longer the current Idea")
        if receipt["candidate_hashes"].get(identity) != version["content_hash"]:
            raise FrameworkError("idea_portfolio_stale", "A portfolio candidate changed after review")
        score = receipt.get("scores", {}).get(identity) or {}
        qualification = research.eligibility(identity)
        if (
            score.get("review_completed") != bool(qualification.get("review_completed"))
            or score.get("review_qualification") != qualification.get("qualification")
            or score.get("review_bundle_id") != qualification.get("review_bundle_id")
            or score.get("review_binding_fingerprint") != qualification.get("binding_fingerprint")
        ):
            raise FrameworkError(
                "idea_portfolio_stale",
                "A portfolio candidate's Review qualification changed after portfolio review",
            )
    return value


def report(receipt: dict, result: dict) -> dict:
    scores = receipt["scores"]
    return {
        "schema_version": REPORT_PROTOCOL,
        "portfolio_id": receipt["portfolio_id"],
        "topic_contract_version": receipt["topic_contract_version"],
        "candidate_mapping": receipt["candidate_mapping"],
        "thresholds": receipt["thresholds"],
        "selection_rule": receipt["selection_rule"],
        "supersedes_portfolio_id": receipt.get("supersedes_portfolio_id"),
        "invalidation_ref": receipt.get("invalidation_ref"),
        "invalidated_winner_version_id": receipt.get("invalidated_winner_version_id"),
        "reselect_reason": receipt.get("reselect_reason"),
        "reselect_generation": int(receipt.get("reselect_generation") or 0),
        "trusted_yield": receipt["trusted_yield"],
        "direction_count": len(receipt["direction_groups"]),
        "coverage_missing": receipt["coverage_missing"],
        "novelty_limited": receipt["novelty_limited"],
        "actionability_limited": receipt["actionability_limited"],
        "winner_version_id": receipt["winner_version_id"],
        "candidates": [
            {
                **score,
                "candidate_ref": next(
                    alias
                    for alias, identity in receipt["candidate_mapping"].items()
                    if identity == version_id
                ),
            }
            for version_id, score in sorted(
                scores.items(),
                key=lambda item: next(
                    alias
                    for alias, identity in receipt["candidate_mapping"].items()
                    if identity == item[0]
                ),
            )
        ],
        "pairings": result["pairings"],
        "reviewer": receipt["reviewer"],
        "cost_microusd": receipt["cost_microusd"],
    }


def heuristic_review(packet: dict) -> dict:
    aliases = [item["candidate_ref"] for item in packet["candidates"]]
    candidates = []
    for index, alias in enumerate(aliases):
        base = max(1, 4 - index)
        candidates.append(
            {
                "candidate_ref": alias,
                "problem_reframing": base,
                "mechanism_distinctiveness": base,
                "nearest_work_contrast": base,
                "grounded_information_gain": base,
                "decisive_test": max(2, base),
                "metric": max(2, base),
                "dependency_path": max(2, base),
                "falsifier": max(2, base),
                "hard_fail": False,
                "hard_fail_reasons": [],
                "reason": "Deterministic offline portfolio fixture; not a scientific judgment.",
            }
        )
    pairings = []
    for left, right in itertools.combinations(sorted(aliases), 2):
        relation = "related" if {left, right} == {"B", "C"} else "distinct"
        pairings.append(
            {
                "left_ref": left,
                "right_ref": right,
                "relation": relation,
                "core_difference": "Fixture mechanism and test signatures differ.",
                "reason": "Deterministic offline relation; not a scientific judgment.",
            }
        )
    return {
        "protocol": REVIEW_PROTOCOL,
        "candidates": candidates,
        "pairings": pairings,
    }


class FakeIdeaPortfolioClient:
    """Zero-cost deterministic reviewer used only by offline fixed-provider runs."""

    def __init__(self, db, response_factory=None):
        self.db = db
        self.phase = "policy_actions"
        self.provider_mode = "fake"
        self.response_factory = response_factory or heuristic_review
        self._custom_response_factory = response_factory is not None
        self.last_call_id = None
        self.requests = []

    def complete_json(self, system, user, *, job_id, kind):
        packet = json.loads(user)
        self.requests.append(packet)
        if kind == "research_candidate_comparator" and not self._custom_response_factory:
            from .candidate_comparison import fixture_unknown_output
            result = fixture_unknown_output(packet)
        else:
            result = self.response_factory(packet)
        raw = canonical(result)
        req_json = canonical({"system": system, "user": user})
        req_sha = hashlib.sha256((system + "\n" + user).encode("utf-8")).hexdigest()
        stamp = now()
        call_id = "call-fake-" + hashlib.sha256(
            (job_id + ":idea-portfolio").encode()
        ).hexdigest()[:24]
        conn = self.db.conn if hasattr(self.db, "conn") else self.db
        if has_table(conn, "calls"):
            conn.execute(
                "INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,"
                "request_json,response_json,cost_microusd,held_microusd,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    call_id,
                    job_id,
                    kind,
                    "fake",
                    "idea-portfolio-fixture",
                    "fake",
                    1,
                    req_json,
                    raw,
                    0,
                    0,
                    stamp,
                    stamp,
                ),
            )
        payload = {
            "call_id": call_id,
            "job_id": job_id,
            "kind": kind,
            "provider": "fake",
            "model": "idea-portfolio-fixture",
            "phase": "fake",
            "attempt": 1,
            "cost_microusd": 0,
            "held_microusd": 0,
            "request_json": req_json,
            "response_json": raw,
        }
        payload_json = canonical(payload)
        if has_table(conn, "events"):
            conn.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                ("research", "fake_call", call_id, payload_json, stamp),
            )
        if has_table(conn, "execution_state") and has_table(conn, "execution_commands"):
            exec_row = conn.execute("SELECT execution_id FROM jobs WHERE job_id=?", (job_id,)).fetchone() if has_table(conn, "jobs") else None
            exec_id = exec_row[0] if exec_row else None
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"fake-call:{call_id}", req_sha, "fake_call", exec_id, payload_json, stamp),
            )
        conn.commit()
        self.last_call_id = call_id
        self.last_raw_result = result
        return result
