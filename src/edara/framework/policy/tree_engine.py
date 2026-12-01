"""Bounded Checkpoint-Tree pipeline engine (tree-pipeline/v2).

Replaces bureaucratic per-step PolicyLoop/Offers/policy_audit menus with a
deterministic fork-only SQLite Checkpoint DAG (`policy/tree_store.py`),
3 execution profiles (`linear_fast`, `tree_research`, `rsi_closed_loop`),
4D hard circuit breakers, Stage 0-2 content-addressed reuse, DGM+LATS
candidate selection, ShinkaEvolve 2-stage novelty rejection sampling,
compressed <=16KB WorldStateSummary inheritance, and full RuntimeService
long-horizon lease/heartbeat/drain/waiting/reconcile integration.
"""
from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import inspect
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

from ..domain.contracts import FrameworkError
from ..domain.epistemic import PROSPECTIVE_STAGES, validate_epistemic_tags
from ..execution.context import current_context, inherited_execution_context
from ..execution.correction import acomplete_validated
from ..execution.operations import OperationService
from ..execution.output_catalog import contract_for_call
from ..execution.output_contract import OutputContract
from ..execution.read_scope import frozen_read, read_scope
from ..execution.service import RuntimeControlError, RuntimeService, TERMINAL
from ..execution.shared_capacity import AsyncAccountLimiter
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..experiments import science as exp_science
from ..experiments import store as exp_store
from ..experiments import tasks as exp_tasks
from ..experiments.models import ExperimentPlan
from ..experiments.resources import ResourceService
from ..experiments.responsibility import deny_plan_execution
from ..p1a.db import Database
from ..p1a.entailment import EntailmentVerifier
from ..providers.resilience import EndpointCircuitBreaker
from ..research import design_oversight, ideation, policy as research_policy, preflight, repair_routing
from ..research.models import (
    TRANSITIONS,
    ExecutionContext,
    MethodDraft,
    P2IdeaDraft,
    ProposalDraft,
    ReviewRequest,
    VersionRequest,
)
from ..research.reviews import Reviewer, arun_bundle, evaluate_bundle, run_bundle
from ..research.service import ResearchService, scientific_payload
from ..scout.db import ensure_schema as ensure_scout_schema
from ..scout.fake import heuristic_search
from ..scout.sources import FakeSearchClient, build_default_multi_search_client
from ..topic.planner import TopicPlanner
from . import authoring, reopening, research_rounds, tree_store
from .unified_evidence import (
    arun_breadth_search,
    arun_targeted_novelty_search,
    compute_evidence_bundle_sha256,
)

PROTOCOL = "tree-pipeline/v2"
PROFILES = ("linear_fast", "tree_research", "rsi_closed_loop")
AUTHORIZATION_SCOPES = frozenset({"full_research", "research_plan", "research_preparation"})
STAGE_ORDER = ("stage_0", "stage_1", "stage_2", "stage_3", "stage_4", "stage_5", "stage_5b", "stage_6")
STAGE_TO_KIND = {
    "stage_3": "idea",
    "stage_4": "method",
    "stage_5": "proposal",
    "stage_5b": "experiment_plan",
}
KIND_TO_STAGE = {v: k for k, v in STAGE_TO_KIND.items()}
FORBIDDEN_BACKTRACK_ATTRIBUTIONS = frozenset({"execution_infra", "budget_exceeded", "outcome_unknown"})
PLAN_PROTOCOL_EXEMPT_FIELDS = frozenset({
    "sampling_plan",
    "sample_size_rationale",
    "resource_requirements",
    "protocol",
    "conditions",
    "seeds",
    "stop_conditions",
    "units",
})
WORLD_STATE_MAX_BYTES = 16_384
PROXIMITY_THRESHOLD = ideation.DEFAULT_PROXIMITY_THRESHOLD  # 0.82
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 30.0
DEFAULT_LEASE_TTL_SECONDS = 120
LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS = 100
LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS = 20
DEFAULT_MAX_LOCAL_STAGE_REVISIONS = 3
_REVISION_HYGIENE_GUIDANCE = (
    "\nRevision Hygiene: Preserve every already-passing element, equation, baseline, citation, and constraint "
    "from previous_draft unless review_feedback explicitly requires replacing it. Every newly introduced "
    "hyperparameter, mathematical symbol, threshold, or metric abbreviation MUST be defined inline with its "
    "exact meaning and default value or formula in the same field so no new ambiguity or missing-specification "
    "finding is introduced."
)

_DESIGN_ACTIONS = (
    "organize_evidence",
    "inspect",
    "seek_evidence",
    "admit_evidence",
    "assess_evidence",
    "author_artifact",
    "focus_candidate",
    "review_version",
    "review_portfolio",
    "select_candidate",
    "conclude",
    "request_user_input",
)
_MANDATE_POLICY_FIELDS = frozenset({
    "target_stage",
    "candidate_target",
    "candidate_max",
    "stagnation_limit",
    "allowed_actions",
    "allowed_artifact_kinds",
    "scientific_caps",
    "require_supplementary_search",
    "evidence_search_policy",
    "idea_portfolio",
    "active",
    "plan_proposal_version_id",
    "preparation_plan_version_id",
    "authorization_scope",
    "research_tree",
})


def _design_actions(idea_portfolio: Any = None) -> tuple[str, ...]:
    if hasattr(idea_portfolio, "model_dump"):
        idea_portfolio = idea_portfolio.model_dump(mode="json")
    if isinstance(idea_portfolio, Mapping) and idea_portfolio.get("protocol") == "candidate-comparison/v2":
        return tuple(a for a in _DESIGN_ACTIONS if a != "review_portfolio") + ("compare_candidates",)
    return _DESIGN_ACTIONS


@dataclass(frozen=True)
class ExecutionProfileLimits:
    profile: str
    max_branches_per_run: int
    max_backtrack_depth: int
    per_lineage_reopen_limit: int
    allow_waiting_design: bool
    allow_waiting_downstream: bool
    max_local_repairs: int = 1

    @classmethod
    def for_profile(
        cls,
        profile: str,
        config: Mapping[str, Any] | None = None,
    ) -> "ExecutionProfileLimits":
        cfg = config or {}
        if profile == "linear_fast":
            return cls(
                profile="linear_fast",
                max_branches_per_run=1,
                max_backtrack_depth=0,
                per_lineage_reopen_limit=0,
                allow_waiting_design=False,
                allow_waiting_downstream=False,
                max_local_repairs=1,
            )
        if profile == "tree_research":
            return cls(
                profile="tree_research",
                max_branches_per_run=6,
                max_backtrack_depth=2,
                per_lineage_reopen_limit=2,
                allow_waiting_design=True,
                allow_waiting_downstream=False,
                max_local_repairs=1,
            )
        if profile == "rsi_closed_loop":
            high_budget = cfg.get("high_budget_authorized") is True
            return cls(
                profile="rsi_closed_loop",
                max_branches_per_run=10 if high_budget else 6,
                max_backtrack_depth=3 if high_budget else 2,
                per_lineage_reopen_limit=2,
                allow_waiting_design=True,
                allow_waiting_downstream=True,
                max_local_repairs=1,
            )
        raise FrameworkError("tree_profile_invalid", f"Unknown execution_profile: {profile!r}")


def limits_for_profile(
    profile: str,
    config: Mapping[str, Any] | None = None,
) -> ExecutionProfileLimits:
    return ExecutionProfileLimits.for_profile(profile, config)


def compute_stage_dependency_digest(
    topic_contract_version: str | None,
    evidence_bundle_sha256: str | None,
    ancestor_version_ids: Sequence[str] = (),
    *,
    code_protocol_version: str = PROTOCOL,
) -> str:
    return digest(
        {
            "protocol": code_protocol_version,
            "topic_contract_version": str(topic_contract_version or ""),
            "evidence_bundle_sha256": str(evidence_bundle_sha256 or ""),
            "ancestors": sorted({str(v) for v in ancestor_version_ids if v}),
        }
    )


def _strip_observed_data_tag(text: str) -> str:
    if not isinstance(text, str):
        return str(text)
    return text.replace("[OBSERVED_DATA]", "[PRIOR_RUN_CONSTRAINT]").replace("[observed_data]", "[PRIOR_RUN_CONSTRAINT]")


def build_world_state_summary(
    *,
    topic_contract_version: str | None,
    scope_rq_ids: Sequence[str] = (),
    evidence_bundle_sha256: str | None = None,
    admitted_evidence_ids: Sequence[Any] = (),
    active_ancestor_versions: Sequence[Mapping[str, Any]] | Mapping[str, Any] = (),
    exposed_result_ids: Sequence[str] = (),
    exposed_dataset_split_ids: Sequence[str] = (),
    failed_branch_constraints: Sequence[Mapping[str, Any]] = (),
    max_bytes: int = WORLD_STATE_MAX_BYTES,
) -> dict[str, Any]:
    """Build a compressed <=16,384 UTF-8 byte WorldStateSummary without full history."""
    normalized_evidence: list[Any] = []
    for item in admitted_evidence_ids or ():
        if isinstance(item, Mapping):
            ev_id = str(item.get("evidence_id") or item.get("id") or "").strip()
            if not ev_id:
                continue
            compact = {"evidence_id": ev_id}
            if item.get("claim"):
                compact["claim"] = _strip_observed_data_tag(str(item["claim"])[:160])
            normalized_evidence.append(compact)
        elif isinstance(item, str) and item.strip():
            normalized_evidence.append(item.strip())

    if isinstance(active_ancestor_versions, Mapping):
        ancestors: Any = {str(k): v for k, v in active_ancestor_versions.items()}
    else:
        ancestors = [
            {
                k: item[k]
                for k in ("kind", "version_id", "artifact_id")
                if isinstance(item, Mapping) and k in item
            }
            for item in (active_ancestor_versions or ())
        ]

    constraints: list[dict[str, Any]] = []
    for entry in failed_branch_constraints or ():
        if not isinstance(entry, Mapping):
            continue
        constraints.append(
            {
                "branch_id": str(entry.get("branch_id") or ""),
                "stage": str(entry.get("stage") or ""),
                "failure_attribution": str(entry.get("failure_attribution") or "none"),
                "falsified_mechanism_or_constraint": _strip_observed_data_tag(
                    str(entry.get("falsified_mechanism_or_constraint") or "")
                ),
                "evidence_or_manifest_ref": str(entry.get("evidence_or_manifest_ref") or ""),
            }
        )

    summary: dict[str, Any] = {
        "topic_contract_version": str(topic_contract_version or ""),
        "scope_rq_ids": [str(r) for r in (scope_rq_ids or ())],
        "evidence_bundle_sha256": str(evidence_bundle_sha256 or ""),
        "admitted_evidence_ids": normalized_evidence,
        "active_ancestor_versions": ancestors,
        "exposed_result_ids": sorted({str(r) for r in (exposed_result_ids or ()) if r}),
        "exposed_dataset_split_ids": sorted({str(s) for s in (exposed_dataset_split_ids or ()) if s}),
        "failed_branch_constraints": constraints,
    }

    def _encoded_len(obj: Mapping[str, Any]) -> int:
        return len(canonical(obj).encode("utf-8"))

    if _encoded_len(summary) <= max_bytes:
        return summary

    # Step 1: Strip optional metadata from admitted_evidence_ids to bare IDs.
    summary["admitted_evidence_ids"] = [
        item["evidence_id"] if isinstance(item, Mapping) else item
        for item in summary["admitted_evidence_ids"]
    ]
    if _encoded_len(summary) <= max_bytes:
        return summary

    # Step 2: Drop oldest admitted_evidence_ids while preserving failed_branch_constraints & exposed_*.
    ev_list = list(summary["admitted_evidence_ids"])
    while ev_list and _encoded_len({**summary, "admitted_evidence_ids": ev_list}) > max_bytes:
        # Drop half at a time when very large for O(log N) convergence, else one by one.
        drop = max(1, len(ev_list) // 4) if len(ev_list) > 16 else 1
        ev_list = ev_list[drop:]
    summary["admitted_evidence_ids"] = ev_list
    if _encoded_len(summary) <= max_bytes:
        return summary

    # Step 3: Trim constraint prose lengths monotonically while preserving structure & exposed_* sets.
    for limit in (512, 256, 128, 64, 32):
        for c in summary["failed_branch_constraints"]:
            c["falsified_mechanism_or_constraint"] = c["falsified_mechanism_or_constraint"][:limit]
        if _encoded_len(summary) <= max_bytes:
            return summary

    # Step 4: Drop oldest failed_branch_constraints entries if still over ceiling.
    while summary["failed_branch_constraints"] and _encoded_len(summary) > max_bytes:
        summary["failed_branch_constraints"].pop(0)
    if _encoded_len(summary) <= max_bytes:
        return summary

    # Step 5: Final fallback trimming scope/exposed lists only if extreme input exceeds 16KB alone.
    while summary["scope_rq_ids"] and _encoded_len(summary) > max_bytes:
        summary["scope_rq_ids"].pop()
    while summary["exposed_result_ids"] and _encoded_len(summary) > max_bytes:
        summary["exposed_result_ids"].pop(0)
    while summary["exposed_dataset_split_ids"] and _encoded_len(summary) > max_bytes:
        summary["exposed_dataset_split_ids"].pop(0)
    return summary


@frozen_read
def _cached_tree_projection(conn: sqlite3.Connection, execution_id: str, round_id: str | None) -> dict[str, Any]:
    branches = tree_store.list_branches(conn, execution_id, round_id=round_id)
    checkpoints = tree_store.list_checkpoints(conn, execution_id=execution_id, round_id=round_id)
    return {"branches": branches, "checkpoints": checkpoints}


def _normalized_base_score(score_metrics: Mapping[str, Any] | None) -> float:
    metrics = score_metrics or {}
    if isinstance(metrics.get("base_score"), (int, float)):
        return max(0.0, min(1.0, float(metrics["base_score"])))
    if isinstance(metrics.get("score"), (int, float)):
        val = float(metrics["score"])
        return max(0.0, min(1.0, val / 5.0 if val > 1.0 else val))
    components: list[float] = []
    if isinstance(metrics.get("review_score"), (int, float)):
        rs = float(metrics["review_score"])
        components.append(max(0.0, min(1.0, rs / 5.0 if rs > 1.0 else rs)))
    if isinstance(metrics.get("elo"), (int, float)):
        elo = float(metrics["elo"])
        components.append(max(0.0, min(1.0, 0.5 + (elo - 1500.0) / 400.0)))
    elif isinstance(metrics.get("elo_score"), (int, float)):
        elo = float(metrics["elo_score"])
        components.append(max(0.0, min(1.0, 0.5 + (elo - 1500.0) / 400.0)))
    if isinstance(metrics.get("preflight_score"), (int, float)):
        components.append(max(0.0, min(1.0, float(metrics["preflight_score"]))))
    if components:
        return sum(components) / len(components)
    return 0.5


def score_forward_candidates(
    conn: sqlite3.Connection,
    execution_id: str,
    *,
    round_id: str | None = None,
    blocked_branch_ids: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Rank eligible active/unexplored branches using DGM offspring decay + LATS failure propagation."""
    proj = _cached_tree_projection(conn, execution_id, round_id)
    branches = [dict(b) for b in proj["branches"]]
    if not branches:
        return []
    latest_by_branch: dict[str, dict[str, Any]] = {}
    for ckpt in proj["checkpoints"]:
        latest_by_branch[ckpt["branch_id"]] = dict(ckpt)

    children_by_parent: dict[str | None, list[str]] = {}
    for b in branches:
        children_by_parent.setdefault(b.get("parent_branch_id"), []).append(b["branch_id"])

    failed_statuses = {"abandoned", "exhausted", "inconclusive"}
    blocked_set = set(blocked_branch_ids or ())

    def _lats_failure_penalty(branch_id: str) -> float:
        penalty = 0.0
        queue: deque[tuple[str, int]] = deque((cid, 1) for cid in children_by_parent.get(branch_id, ()))
        seen: set[str] = {branch_id}
        while queue:
            cid, dist = queue.popleft()
            if cid in seen:
                continue
            seen.add(cid)
            ck = latest_by_branch.get(cid)
            if ck and ck.get("stage_status") in failed_statuses:
                penalty += 0.25 * (0.6 ** (dist - 1))
            for grandchild in children_by_parent.get(cid, ()):
                queue.append((grandchild, dist + 1))
        return penalty

    candidates: list[dict[str, Any]] = []
    for b in branches:
        bid = b["branch_id"]
        if bid in blocked_set:
            continue
        ck = latest_by_branch.get(bid)
        status = ck.get("stage_status") if ck else "unexplored"
        if status in {"abandoned", "exhausted", "invalidated", "inconclusive", "completed"}:
            continue
        base = _normalized_base_score(ck.get("score_metrics") if ck else {})
        offspring = len(children_by_parent.get(bid, ()))
        penalty = _lats_failure_penalty(bid)
        weight = max(0.0, base - penalty) / (1.0 + offspring)
        candidates.append(
            {
                "branch_id": bid,
                "branch": b,
                "latest_checkpoint": ck,
                "stage": ck.get("stage") if ck else KIND_TO_STAGE.get(b["kind"], "stage_3"),
                "stage_status": status,
                "base_score": base,
                "lats_failure_penalty": penalty,
                "offspring_count": offspring,
                "weight": weight,
            }
        )

    candidates.sort(
        key=lambda item: (
            -item["weight"],
            item["branch"].get("created_at") or "",
            item["branch_id"],
        )
    )
    return candidates


def _run_coro_sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _invoke_json_sync_or_async(client: Any, system: str, user_payload: Any, *, job_id: str, kind: str) -> Any:
    return ideation._invoke_client_sync(client, system, user_payload, job_id=job_id, kind=kind)


async def _ainvoke_json(client: Any, system: str, user_payload: Any, *, job_id: str, kind: str) -> Any:
    return await ideation._invoke_client_async(client, system, user_payload, job_id=job_id, kind=kind)


_IDEATION_KIND_MAP = {
    "p2_divergent_ideation": "divergent_ideation",
    "p2_pairwise_elo": "pairwise_elo",
    "p2_evolve_candidate": "evolution_refine",
}


def _wrap_ideation_client(
    client: Any,
    *,
    engine: "TreePipelineEngine | None" = None,
    branch_id: str | None = None,
) -> Any:
    """Adapt ideation.py internal kind tags cleanly to stage-client kind expectations."""
    if client is None:
        return None
    has_async = hasattr(client, "acomplete_json") and "complete_json" not in getattr(client, "__dict__", {})
    has_sync = hasattr(client, "complete_json")
    is_callable = callable(client) and not has_sync and not has_async

    class _Proxy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    if has_async:
        async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **kwargs: Any) -> Any:
            mapped = _IDEATION_KIND_MAP.get(kind, kind)
            if engine is not None and job_id:
                engine._ensure_stage_job(job_id, kind=mapped, phase="p2", payload={"branch_id": branch_id, "kind": mapped})
            try:
                out = await engine._call_with_resilience_async(
                    self._inner,
                    lambda: self._inner.acomplete_json(system, user, job_id=job_id, kind=mapped, **kwargs),
                ) if engine is not None else await self._inner.acomplete_json(system, user, job_id=job_id, kind=mapped, **kwargs)
            except TypeError:
                out = await engine._call_with_resilience_async(
                    self._inner,
                    lambda: self._inner.acomplete_json(system, user),
                ) if engine is not None else await self._inner.acomplete_json(system, user)
            if engine is not None and job_id:
                engine._finish_stage_job(job_id, status="done", result=out)
            return out

        _Proxy.acomplete_json = acomplete_json
    if has_sync:
        def complete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **kwargs: Any) -> Any:
            mapped = _IDEATION_KIND_MAP.get(kind, kind)
            if engine is not None and job_id and getattr(self._inner, "db", None) is not None:
                engine._ensure_stage_job(job_id, kind=mapped, phase="p2", payload={"branch_id": branch_id, "kind": mapped})
            try:
                out = self._inner.complete_json(system, user, job_id=job_id, kind=mapped, **kwargs)
            except TypeError:
                out = self._inner.complete_json(system, user)
            if engine is not None and job_id and getattr(self._inner, "db", None) is not None:
                engine._finish_stage_job(job_id, status="done", result=out)
            return out

        _Proxy.complete_json = complete_json
    if is_callable:
        def __call__(self, system: str, user: str, *, job_id: str = "", kind: str = "", **kwargs: Any) -> Any:
            mapped = _IDEATION_KIND_MAP.get(kind, kind)
            try:
                return self._inner(system, user, job_id=job_id, kind=mapped, **kwargs)
            except TypeError:
                return self._inner(system, user)

        _Proxy.__call__ = __call__
    return _Proxy(client)


class TreePipelineEngine:
    """Deterministic Checkpoint-Tree pipeline engine (tree-pipeline/v2)."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        config: Mapping[str, Any] | None = None,
        mode: str | None = None,
        budget_microusd: int | None = None,
        execution_id: str | None = None,
        owner_id: str | None = None,
        round_id: str | None = None,
        stage_adapters: Mapping[str, Any] | None = None,
        search_client: Any = None,
        admission_runner: Any = None,
        model_config: Any = None,
        parser_config: Mapping[str, Any] | None = None,
        verifier_client: Any = None,
        fast_extract_client: Any = None,
        author_client: Any = None,
        reviewers: Sequence[Reviewer] = (),
        standby_reviewers: Sequence[Reviewer] = (),
        arbiter: Reviewer | None = None,
        panel_resilience: str | None = None,
        db: Database | None = None,
        circuit_breaker: EndpointCircuitBreaker | None = None,
    ) -> None:
        self.workspace = Path(workspace)
        self._owns_db = db is None
        self.db = db if db is not None else Database(self.workspace / "research.db")
        self.conn = self.db.conn
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.runtime = RuntimeService(self.conn)
        self.runtime.initialize()
        self.research = ResearchService(self.conn)
        self.research.initialize()
        ensure_scout_schema(self.db)
        tree_store.ensure_tree_schema(self.conn)
        self.operations = OperationService(self.conn)
        self.operations.initialize()
        exp_store.initialize(self.conn)
        ResourceService(self.conn, self.workspace / "experiment-assets").initialize()

        self.execution_id = execution_id
        loaded_exec = self.runtime.get_execution(execution_id) if execution_id else None
        raw_cfg = dict(config or (loaded_exec["config"] if loaded_exec else {}))
        self.config = raw_cfg
        self.mode = mode or raw_cfg.get("mode") or "fake"
        self.budget_microusd = int(
            budget_microusd if budget_microusd is not None else raw_cfg.get("budget_microusd", 50_000)
        )
        self.execution_profile = str(
            raw_cfg.get("execution_profile")
            or (raw_cfg.get("research_tree") or {}).get("execution_profile")
            or "linear_fast"
        )
        self.authorization_scope = str(raw_cfg.get("authorization_scope") or "full_research")
        if self.authorization_scope not in AUTHORIZATION_SCOPES:
            raise FrameworkError(
                "research_tree_authorization_invalid",
                f"Unsupported authorization_scope: {self.authorization_scope!r}",
            )
        self.limits = ExecutionProfileLimits.for_profile(self.execution_profile, self.config)
        self.round_id = round_id or raw_cfg.get("round_id") or "default"
        self.owner_id = owner_id or f"tree-engine-{uuid.uuid4().hex[:12]}"
        self.heartbeat_interval_seconds = float(
            raw_cfg.get("heartbeat_interval_seconds", DEFAULT_HEARTBEAT_INTERVAL_SECONDS)
        )
        self.lease_ttl_seconds = int(raw_cfg.get("lease_ttl_seconds", DEFAULT_LEASE_TTL_SECONDS))

        self.stage_adapters = dict(stage_adapters or {})
        self.search_client = search_client
        self.admission_runner = admission_runner
        self._owned_admission_runner: Any = None
        resolved_model_cfg = (
            model_config
            if model_config is not None
            else (
                raw_cfg.get("fast_extract")
                or raw_cfg.get("fast_extract_model_config")
                or raw_cfg.get("model_config")
                or raw_cfg.get("coverage_model_config")
            )
        )
        self.model_config = dict(resolved_model_cfg) if isinstance(resolved_model_cfg, Mapping) else resolved_model_cfg
        resolved_parser_cfg = (
            parser_config
            if parser_config is not None
            else (raw_cfg.get("parser_config") or raw_cfg.get("p2_parser_config"))
        )
        self.parser_config = dict(resolved_parser_cfg) if isinstance(resolved_parser_cfg, Mapping) else resolved_parser_cfg
        self.verifier_client = verifier_client
        self.fast_extract_client = fast_extract_client
        self.author_client = author_client
        self.reviewers = list(reviewers or ())
        self.standby_reviewers = list(standby_reviewers or ())
        self.arbiter = arbiter
        self.panel_resilience = (
            panel_resilience
            if panel_resilience is not None
            else (
                str(raw_cfg.get("review_panel_resilience") or raw_cfg.get("panel_resilience") or "panel-resilience/v1")
                if self.mode == "live"
                else None
            )
        )
        self.circuit_breaker = circuit_breaker or EndpointCircuitBreaker()

        # Single-process runs without batch_binding use in-process AsyncAccountLimiter.
        self.account_limiter: AsyncAccountLimiter | None = (
            None if raw_cfg.get("batch_binding") else AsyncAccountLimiter(default_capacity=6)
        )

        self._inflight_tasks: set[asyncio.Task[Any]] = set()
        self._lease_lost = False
        self._owner_token: dict[str, Any] | None = None
        self.llm_calls_by_stage: dict[str, int] = {s: 0 for s in STAGE_ORDER}
        self.control_menu_calls = 0

    def close(self) -> None:
        owned_runner = getattr(self, "_owned_admission_runner", None)
        if owned_runner is not None:
            close_fn = getattr(owned_runner, "close", None)
            if callable(close_fn):
                close_fn()
            self._owned_admission_runner = None
        if self._owns_db:
            self.db.close()

    def _resolve_extractor_family(self) -> str:
        fast_cfg = self.config.get("fast_extract")
        fast_cfg_fam = fast_cfg.get("model_family") if isinstance(fast_cfg, Mapping) else None
        model_cfg_fam = (
            self.model_config.get("model_family")
            if isinstance(self.model_config, Mapping)
            else getattr(self.model_config, "model_family", None)
        )
        return str(
            self.config.get("extractor_family")
            or fast_cfg_fam
            or (self.config.get("fast_extract_model_config") or {}).get("model_family")
            or model_cfg_fam
            or getattr(getattr(self.fast_extract_client, "profile", None), "model_family", None)
            or ""
        )

    def _ensure_legacy_review_policy(self) -> None:
        if research_policy.active_policy(self.conn) == research_policy.LEGACY_POLICY:
            return
        active_round = research_rounds.active(self.conn)
        if active_round is not None and active_round.get("review_policy_version") is not None:
            raise FrameworkError(
                "review_policy_mismatch",
                f"Active research round {active_round.get('round_id')} freezes review policy "
                f"{active_round.get('review_policy_version')!r}; TreePipelineEngine requires {research_policy.LEGACY_POLICY!r}",
            )
        preview = self.research.review_policy_preview(research_policy.LEGACY_POLICY)
        dfs_uninitialized = (
            (self.config.get("research_tree") or {}).get("protocol") == "priority-dfs/v1"
            and not tree_store.tree_enabled(self.conn)
        )
        if preview["applicable"] and not dfs_uninitialized:
            self.research.apply_review_policy(
                preview,
                idempotency_key="tree-legacy-review-policy:" + str(self.execution_id or "scope"),
                execution_context={
                    "source": "system",
                    "actor": "tree-engine-legacy-policy",
                    **({"execution_id": self.execution_id} if self.execution_id else {}),
                },
            )
            if research_policy.active_policy(self.conn) != research_policy.LEGACY_POLICY:
                raise FrameworkError(
                    "review_policy_mismatch",
                    f"Active review policy {research_policy.active_policy(self.conn)!r} could not be locked to "
                    f"{research_policy.LEGACY_POLICY!r}",
                )
            return
        blockers = list(preview["blocking_reasons"] or ())
        if not dfs_uninitialized and (blockers != ["runtime_not_quiescent"] or not self.execution_id):
            raise FrameworkError("review_policy_change_blocked", canonical(blockers))
        if self.execution_id and self.runtime.inflight(self.execution_id) != 0:
            raise FrameworkError("review_policy_change_blocked", canonical(blockers))
        others = [
            item
            for item in self.runtime.executions()
            if item["execution_id"] != self.execution_id
            and item["status"] not in TERMINAL
            and (item["inflight"] or (item["desired_control"] == "run" and item["status"] == "running"))
        ]
        if others:
            raise FrameworkError("review_policy_change_blocked", canonical(blockers))
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (research_policy.META_KEY, research_policy.LEGACY_POLICY),
            )
        if research_policy.active_policy(self.conn) != research_policy.LEGACY_POLICY:
            raise FrameworkError(
                "review_policy_mismatch",
                f"Active review policy {research_policy.active_policy(self.conn)!r} could not be locked to "
                f"{research_policy.LEGACY_POLICY!r}",
            )

    @property
    def total_llm_calls(self) -> int:
        return sum(self.llm_calls_by_stage.values())

    def _record_llm_call(self, stage: str, count: int = 1, *, operation_id: str | None = None, job_id: str | None = None) -> None:
        self.llm_calls_by_stage[stage] = self.llm_calls_by_stage.get(stage, 0) + int(count)
        if operation_id and has_table(self.conn, "execution_operations"):
            op = self.operations.get(operation_id)
            if op and op.get("raw") and op.get("processing") and op["processing"].get("status") == "valid":
                self.operations.commit_receipt(operation_id, job_id=job_id or op.get("job_id"))

    def _ensure_stage_job(
        self,
        job_id: str,
        *,
        kind: str,
        phase: str,
        payload: Mapping[str, Any] | None = None,
    ) -> str:
        if not self.execution_id or current_context(self.conn) is None or not has_table(self.conn, "jobs"):
            return job_id
        existing = row(self.conn, "SELECT job_id, execution_id FROM jobs WHERE job_id=?", (job_id,))
        if not existing:
            stamp = now()
            encoded = canonical(dict(payload or {"kind": kind, "phase": phase}))
            with transaction(self.conn):
                self.conn.execute(
                    "INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (job_id, "research", kind, phase, "running", encoded, digest(encoded), 1, stamp, stamp),
                )
            existing = row(self.conn, "SELECT job_id, execution_id FROM jobs WHERE job_id=?", (job_id,))
        if existing and not existing.get("execution_id"):
            self.runtime.bind_job(job_id, self.execution_id)
        return job_id

    def _finish_stage_job(
        self,
        job_id: str,
        *,
        status: str = "done",
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        if not self.execution_id or current_context(self.conn) is None or not has_table(self.conn, "jobs"):
            return
        encoded = canonical(result) if result is not None else None
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=? AND status='running'",
                (status, encoded, str(error) if error else None, now(), job_id),
            )

    def _client_resilience_key(self, client: Any) -> str | None:
        profile = getattr(client, "profile", None)
        if profile is None:
            return None
        pid = getattr(profile, "profile_id", None) or getattr(profile, "base_url", None)
        return str(pid) if pid else None

    async def _call_with_resilience_async(self, client: Any, fn: Callable[[], Any]) -> Any:
        key = self._client_resilience_key(client)
        if key and self.circuit_breaker.is_open(key):
            raise RuntimeControlError("infra_circuit_open", f"Endpoint circuit breaker open for {key}")

        async def _run_call() -> Any:
            try:
                res = fn()
                if inspect.isawaitable(res):
                    res = await res
                if key:
                    self.circuit_breaker.record_success(key)
                    if self.account_limiter is not None:
                        self.account_limiter.record_success(key)
                return res
            except Exception as exc:
                if key:
                    self.circuit_breaker.record_failure(key)
                    if self.account_limiter is not None and "429" in str(exc):
                        self.account_limiter.record_rate_limit(key)
                raise

        if key and self.account_limiter is not None:
            async with self.account_limiter.acquire(key):
                return await _run_call()
        return await _run_call()

    async def _invoke_author_json(
        self,
        client: Any,
        system: str,
        user_payload: Any,
        *,
        job_id: str,
        kind: str,
        phase: str = "author",
        branch_id: str | None = None,
        output_contract: OutputContract | None = None,
        validator: Callable[[Any], Any] | None = None,
        allow_truncation_retry: bool = True,
    ) -> Any:
        """Invoke author client through acomplete_validated with bounded truncation/diff repair."""
        user_str = user_payload if isinstance(user_payload, str) else canonical(dict(user_payload))
        has_async = hasattr(client, "acomplete_json") and "complete_json" not in getattr(client, "__dict__", {})
        has_generate = not has_async and hasattr(client, "generate_json")
        has_sync = not has_async and not has_generate and hasattr(client, "complete_json")
        is_callable = not has_async and not has_generate and not has_sync and callable(client)
        if not (has_async or has_generate or has_sync or is_callable):
            raise FrameworkError(
                "author_client_invalid",
                "Author client must expose acomplete_json, complete_json, or generate_json",
            )

        effective_contract = output_contract
        if effective_contract is None and kind.startswith("policy_author_"):
            try:
                effective_contract = contract_for_call(kind, user_str)
            except (FrameworkError, KeyError, ValueError):
                effective_contract = None

        engine = self

        class _AuthorProxy:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def __getattr__(self, name: str) -> Any:
                return getattr(self._inner, name)

            async def acomplete_json(
                self,
                sys_arg: str,
                user_arg: str,
                *,
                job_id: str = "",
                kind: str = "",
                output_contract: Any = None,
                output_limit: int | None = None,
            ) -> Any:
                if has_async:
                    fn = self._inner.acomplete_json
                    params = inspect.signature(fn).parameters
                    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
                    kwargs: dict[str, Any] = {}
                    if accepts_kw or "job_id" in params:
                        kwargs["job_id"] = job_id
                    if accepts_kw or "kind" in params:
                        kwargs["kind"] = kind
                    if output_contract is not None and (accepts_kw or "output_contract" in params):
                        kwargs["output_contract"] = output_contract
                    if output_limit is not None and (accepts_kw or "output_limit" in params):
                        kwargs["output_limit"] = output_limit
                    return await engine._call_with_resilience_async(
                        self._inner,
                        lambda: fn(sys_arg, user_arg, **kwargs),
                    )
                if has_generate:
                    if user_arg == user_str and not isinstance(user_payload, str):
                        arg_obj = user_payload
                    else:
                        try:
                            arg_obj = json.loads(user_arg)
                        except (TypeError, ValueError):
                            arg_obj = user_arg
                    res = self._inner.generate_json(arg_obj)
                    return await res if inspect.isawaitable(res) else res
                if has_sync:
                    fn = self._inner.complete_json
                    params = inspect.signature(fn).parameters
                    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
                    kwargs = {}
                    if accepts_kw or "job_id" in params:
                        kwargs["job_id"] = job_id
                    if accepts_kw or "kind" in params:
                        kwargs["kind"] = kind
                    if output_contract is not None and (accepts_kw or "output_contract" in params):
                        kwargs["output_contract"] = output_contract
                    if output_limit is not None and (accepts_kw or "output_limit" in params):
                        kwargs["output_limit"] = output_limit
                    res = fn(sys_arg, user_arg, **kwargs)
                    return await res if inspect.isawaitable(res) else res
                res = self._inner(sys_arg, user_arg, job_id=job_id, kind=kind)
                return await res if inspect.isawaitable(res) else res

        proxy = _AuthorProxy(client)
        manage_stage_job = has_async or (has_sync and getattr(client, "db", None) is not None)
        if manage_stage_job:
            self._ensure_stage_job(
                job_id,
                kind=kind,
                phase=phase,
                payload={"branch_id": branch_id, "kind": kind},
            )
        try:
            out = await acomplete_validated(
                proxy,
                system,
                user_str,
                job_id=job_id,
                kind=kind,
                validator=validator or (lambda value: value),
                output_contract=effective_contract,
                allow_truncation_retry=allow_truncation_retry,
            )
            if manage_stage_job:
                self._finish_stage_job(job_id, status="done", result=out)
            return out
        except Exception as exc:
            if manage_stage_job:
                self._finish_stage_job(job_id, status="failed", error=exc)
            raise

    def _resolve_origin_branch_and_ckpt(
        self,
        *,
        fallback_branch: Mapping[str, Any],
        fallback_ckpt: Mapping[str, Any] | None,
        target_version_id: str | None,
    ) -> tuple[str, str | None]:
        """Resolve origin branch/checkpoint via tree_store.branch_for_version for ancestor forks."""
        if target_version_id and self.execution_id:
            target_branch = tree_store.branch_for_version(
                self.conn, str(target_version_id), execution_id=self.execution_id
            )
            if target_branch is not None:
                t_ckpt = tree_store.latest_checkpoint(
                    self.conn, target_branch["branch_id"], execution_id=self.execution_id
                )
                return target_branch["branch_id"], (t_ckpt["checkpoint_id"] if t_ckpt else None)
        return str(fallback_branch["branch_id"]), (str(fallback_ckpt["checkpoint_id"]) if fallback_ckpt else None)

    def _sqlite_main_db_path(self) -> str | None:
        try:
            db_rows = self.conn.execute("PRAGMA database_list").fetchall()
            for row_item in db_rows:
                name = row_item[1] if not isinstance(row_item, sqlite3.Row) else row_item["name"]
                file_path = row_item[2] if not isinstance(row_item, sqlite3.Row) else row_item["file"]
                if name == "main":
                    if file_path and str(file_path) != ":memory:":
                        return str(file_path)
                    return None
        except sqlite3.Error:
            pass
        db_attr = getattr(self.db, "path", None)
        if db_attr is not None and str(db_attr) != ":memory:":
            return str(db_attr)
        return None

    def _heartbeat_once_with_retry(
        self,
        owner_token: dict[str, Any],
        *,
        db_path: str | None = None,
        max_retries: int = 3,
    ) -> None:
        for attempt in range(max_retries):
            hb_conn: sqlite3.Connection | None = None
            try:
                if db_path:
                    hb_conn = sqlite3.connect(db_path, timeout=30.0, check_same_thread=True)
                    hb_conn.row_factory = sqlite3.Row
                    hb_conn.execute("PRAGMA foreign_keys=ON")
                    hb_conn.execute("PRAGMA busy_timeout=30000")
                    RuntimeService(hb_conn, clock=self.runtime.clock).heartbeat(
                        owner_token,
                        ttl_seconds=self.lease_ttl_seconds,
                    )
                else:
                    self.runtime.heartbeat(owner_token, ttl_seconds=self.lease_ttl_seconds)
                return
            except sqlite3.OperationalError as exc:
                if ("locked" in str(exc).lower() or "busy" in str(exc).lower()) and attempt + 1 < max_retries:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise
            finally:
                if hb_conn is not None:
                    hb_conn.close()

    async def _heartbeat_loop(self, owner_token: dict[str, Any], stop_event: asyncio.Event) -> None:
        interval = max(0.01, float(self.heartbeat_interval_seconds))
        db_path = self._sqlite_main_db_path()
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            if stop_event.is_set():
                break
            try:
                if db_path:
                    await asyncio.to_thread(self._heartbeat_once_with_retry, owner_token, db_path=db_path)
                else:
                    self._heartbeat_once_with_retry(owner_token, db_path=None)
            except RuntimeControlError as exc:
                if exc.code in {"runtime_lease_lost", "execution_owner_not_found"}:
                    self._lease_lost = True
                    stop_event.set()
                    return
                raise
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    continue
                raise

    def _ensure_execution(self, *, idempotency_key: str | None = None) -> dict[str, Any]:
        if self.execution_id:
            existing = self.runtime.get_execution(self.execution_id)
            if not existing:
                raise FrameworkError("execution_missing", self.execution_id)
            return existing
        key = idempotency_key or f"tree-run:{digest([str(self.workspace.resolve()), self.round_id, self.execution_profile, uuid.uuid4().hex])[:24]}"
        cfg = {
            **self.config,
            "mode": self.mode,
            "execution_profile": self.execution_profile,
            "authorization_scope": self.authorization_scope,
            "research_tree": {
                **(self.config.get("research_tree") if isinstance(self.config.get("research_tree"), dict) else {}),
                "protocol": PROTOCOL,
                "execution_profile": self.execution_profile,
                "completion_target": (self.config.get("research_tree") or {}).get(
                    "completion_target",
                    "plan_reviewed" if self.authorization_scope == "research_plan" else (
                        "preparation_ready" if self.authorization_scope == "research_preparation" else "completed"
                    ),
                ),
            },
        }
        submitted = self.runtime.submit(
            {
                "kind": "policy",
                "protocol": PROTOCOL,
                "execution_profile": self.execution_profile,
                "authorization_scope": self.authorization_scope,
            },
            idempotency_key=key,
            source="cli",
            actor="tree-engine",
            budget_microusd=self.budget_microusd,
            config=cfg,
        )
        self.execution_id = submitted["execution_id"]
        self.config = submitted["config"]
        return submitted

    def _completion_target(self) -> str:
        rt = self.config.get("research_tree")
        if isinstance(rt, Mapping) and rt.get("completion_target"):
            return str(rt["completion_target"])
        if self.authorization_scope == "research_plan":
            return "plan_reviewed"
        if self.authorization_scope == "research_preparation":
            return "preparation_ready"
        return "completed"

    def _should_stop(self) -> str | None:
        if self._lease_lost:
            return "runtime_lease_lost"
        if not self.execution_id:
            return None
        state = self.runtime.get_execution(self.execution_id)
        if not state:
            return "execution_missing"
        if state["desired_control"] in {"pause", "stop"}:
            return state["desired_control"]
        return None

    async def _drain_inflight_tasks(self) -> None:
        if not self.execution_id:
            return
        self.runtime.begin_branch_drain(self.execution_id)
        pending = [t for t in list(self._inflight_tasks) if not t.done()]
        if pending:
            # Never task.cancel() in-flight HTTP tasks; await settlement so receipts land.
            await asyncio.gather(*pending, return_exceptions=True)
        for t in list(self._inflight_tasks):
            if t.done():
                self._inflight_tasks.discard(t)
        if self.runtime.inflight(self.execution_id) != 0:
            raise RuntimeControlError(
                "runtime_not_quiescent",
                "In-flight operations remain non-zero after awaiting tasks during branch drain",
            )

    def _failed_branch_constraints(self, execution_id: str, round_id: str) -> list[dict[str, Any]]:
        constraints: list[dict[str, Any]] = []
        triggers_by_id = {
            t["trigger_id"]: t
            for t in tree_store.list_reopen_triggers(self.conn, execution_id, round_id=round_id)
        }
        ckpts = tree_store.list_checkpoints(self.conn, execution_id=execution_id, round_id=round_id)
        seen_keys: set[tuple[str, str]] = set()
        for ck in ckpts:
            if ck.get("stage_status") not in {"abandoned", "exhausted", "invalidated", "inconclusive"}:
                continue
            metrics = ck.get("score_metrics") or {}
            trg = triggers_by_id.get(ck.get("reopen_trigger_id") or "")
            attr = str(
                metrics.get("failure_attribution")
                or (trg or {}).get("failure_attribution")
                or "none"
            )
            reason = str(
                metrics.get("constraint_summary")
                or ((trg or {}).get("payload") or {}).get("summary")
                or f"Branch {ck['branch_id']} {ck['stage_status']} at {ck['stage']}"
            )
            ref = str(
                metrics.get("evidence_or_manifest_ref")
                or ck.get("reopen_trigger_id")
                or ck.get("version_id")
                or ck["checkpoint_id"]
            )
            key = (ck["branch_id"], ck["stage"])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            constraints.append(
                {
                    "branch_id": ck["branch_id"],
                    "stage": ck["stage"],
                    "failure_attribution": attr,
                    "falsified_mechanism_or_constraint": _strip_observed_data_tag(reason),
                    "evidence_or_manifest_ref": ref,
                }
            )
        return constraints

    def _family_exposures(self, version_id: str | None) -> tuple[list[str], list[str]]:
        if not version_id:
            return [], []
        try:
            items = exp_science.inventory(self.research, version_id)
        except Exception:
            return [], []
        res_ids: set[str] = set()
        split_ids: set[str] = set()
        for entry in items:
            for rid in entry.get("result_ids") or ():
                if rid:
                    res_ids.add(str(rid))
            for r in entry.get("results") or ():
                if isinstance(r, Mapping) and r.get("dataset_split_id"):
                    split_ids.add(str(r["dataset_split_id"]))
            if entry.get("dataset_split_id"):
                split_ids.add(str(entry["dataset_split_id"]))
            plan_id = entry.get("plan_version_id")
            if plan_id:
                plan = self.research.get_version(plan_id)
                if plan and (plan.get("payload") or {}).get("dataset_split_id"):
                    split_ids.add(str(plan["payload"]["dataset_split_id"]))
        return sorted(res_ids), sorted(split_ids)

    def _subtree_branches_and_jobs(
        self,
        execution_id: str,
        round_id: str,
        origin_branch_id: str | None,
        origin_version_id: str | None,
    ) -> tuple[list[dict[str, Any]], set[str], list[str]]:
        """Identify affected downstream branches and bound jobs along active_path / subtree."""
        all_branches = tree_store.list_branches(self.conn, execution_id, round_id=round_id)
        by_id = {b["branch_id"]: b for b in all_branches}
        exec_state = self.runtime.get_execution(execution_id) or {}
        active_branch_id = exec_state.get("active_branch_id")
        active_path = (
            tree_store.active_path(self.conn, execution_id, active_branch_id, round_id=round_id)
            if active_branch_id and active_branch_id in by_id
            else []
        )

        affected_branch_ids: list[str] = []
        affected_set: set[str] = set()
        if origin_branch_id and origin_branch_id in by_id:
            # All strict descendants of origin_branch_id along active_path + subtree rooted at origin_branch_id's children.
            children: dict[str | None, list[str]] = {}
            for b in all_branches:
                children.setdefault(b.get("parent_branch_id"), []).append(b["branch_id"])
            queue: deque[str] = deque(children.get(origin_branch_id, ()))
            while queue:
                bid = queue.popleft()
                if bid in affected_set:
                    continue
                affected_set.add(bid)
                affected_branch_ids.append(bid)
                for cid in children.get(bid, ()):
                    queue.append(cid)
            if active_path and any(b["branch_id"] == origin_branch_id for b in active_path):
                idx = next(i for i, b in enumerate(active_path) if b["branch_id"] == origin_branch_id)
                for b in active_path[idx + 1:]:
                    if b["branch_id"] not in affected_set:
                        affected_set.add(b["branch_id"])
                        affected_branch_ids.append(b["branch_id"])
            # Also include origin_branch_id if origin_version_id belongs to a downstream stage inside origin_branch_id.
            if origin_version_id:
                ckpts = tree_store.list_checkpoints(self.conn, execution_id=execution_id, branch_id=origin_branch_id)
                if any(c.get("version_id") == origin_version_id for c in ckpts):
                    if origin_branch_id not in affected_set:
                        affected_set.add(origin_branch_id)
                        affected_branch_ids.insert(0, origin_branch_id)

        # Collect versions and jobs bound to affected branches ONLY (branch-scoped).
        affected_versions: set[str] = set()
        for bid in affected_branch_ids:
            for ck in tree_store.list_checkpoints(self.conn, execution_id=execution_id, branch_id=bid):
                if ck.get("version_id"):
                    affected_versions.add(ck["version_id"])
        if origin_version_id:
            # Find any downstream versions depending on origin_version_id inside this execution's checkpoints.
            all_ckpts = tree_store.list_checkpoints(self.conn, execution_id=execution_id, round_id=round_id)
            for ck in all_ckpts:
                vid = ck.get("version_id")
                if not vid or ck["branch_id"] not in affected_set:
                    continue
                ver = self.research.get_version(vid)
                if ver and any(d.get("version_id") == origin_version_id for d in ver.get("dependencies") or ()):
                    affected_versions.add(vid)

        scoped_jobs: list[str] = []
        if has_table(self.conn, "jobs"):
            job_rows = rows(
                self.conn,
                "SELECT job_id, kind, status, payload FROM jobs WHERE execution_id=? AND job_id<>? ORDER BY rowid ASC",
                (execution_id, execution_id),
            )
            for jr in job_rows:
                resolved_bid = self.runtime._resolve_job_branch_id(execution_id, jr["job_id"])
                if resolved_bid and resolved_bid in affected_set:
                    scoped_jobs.append(jr["job_id"])
                    continue
                try:
                    payload = json.loads(jr.get("payload") or "{}")
                except (TypeError, ValueError):
                    payload = {}
                pver = payload.get("plan_version_id") or payload.get("version_id")
                if pver and pver in affected_versions:
                    scoped_jobs.append(jr["job_id"])

        return [by_id[bid] for bid in affected_branch_ids if bid in by_id], affected_versions, scoped_jobs

    def dependency_repair(
        self,
        origin_branch_id: str | None = None,
        origin_version_id: str | None = None,
        *,
        upstream_trigger_id: str | None = None,
        owner_token: dict[str, Any] | None = None,
        control_revision: int | None = None,
    ) -> dict[str, Any]:
        """Dual-mode selective subtree invalidation without touching parallel siblings.

        Mode (a): origin_branch_id is None and origin_version_id is None -> scan active_path
                  for ResearchService._version_issues() 'version_superseded'.
        Mode (b): fork=True direct subtree invalidation along active_path / descendants of
                  (origin_branch_id, origin_version_id).
        """
        if not self.execution_id:
            return {"scientific_rejection": False, "invalidated_branch_ids": [], "superseded_plan_versions": []}
        exec_state = self.runtime.get_execution(self.execution_id) or {}
        active_branch_id = exec_state.get("active_branch_id")
        token = owner_token or self._owner_token
        rev = control_revision if control_revision is not None else exec_state.get("control_revision")

        invalidated_branches: list[dict[str, Any]] = []
        affected_versions: set[str] = set()
        scoped_jobs: list[str] = []

        if origin_branch_id is None and origin_version_id is None:
            # Mode (a): same-artifact_id head revision -> scan active_path root-to-leaf.
            if active_branch_id:
                path = tree_store.active_path(self.conn, self.execution_id, active_branch_id, round_id=self.round_id)
                superseded_found = False
                for idx, branch in enumerate(path):
                    latest = tree_store.latest_checkpoint(self.conn, branch["branch_id"], execution_id=self.execution_id)
                    vid = latest.get("version_id") if latest else None
                    if not superseded_found and vid:
                        ver = self.research.get_version(vid)
                        issues = self.research._version_issues(ver) if ver else []
                        if any(i.get("code") == "version_superseded" for i in issues):
                            superseded_found = True
                    if superseded_found:
                        invalidated_branches.append(branch)
                        if vid:
                            affected_versions.add(vid)
                for b in invalidated_branches:
                    _, _, jobs_for_b = self._subtree_branches_and_jobs(
                        self.execution_id, self.round_id, b["branch_id"], None
                    )
                    scoped_jobs.extend(j for j in jobs_for_b if j not in scoped_jobs)
        else:
            # Mode (b): fork=True direct subtree invalidation.
            invalidated_branches, affected_versions, scoped_jobs = self._subtree_branches_and_jobs(
                self.execution_id, self.round_id, origin_branch_id, origin_version_id
            )

        # Branch-scoped check of execution_attempts / execution_operations ONLY inside affected subtree.
        if scoped_jobs and has_table(self.conn, "execution_attempts"):
            marks = ",".join("?" for _ in scoped_jobs)
            unknown_rows = rows(
                self.conn,
                f"SELECT operation_id, number, job_id, transport_status FROM execution_attempts "
                f"WHERE execution_id=? AND job_id IN ({marks}) AND transport_status IN ('sending','dispatching','outcome_unknown')",
                (self.execution_id, *scoped_jobs),
            )
            for att in unknown_rows:
                op = self.operations.get(att["operation_id"])
                if att["transport_status"] == "outcome_unknown" and self.runtime._is_panel_resilience_superseded_unknown(op):
                    continue
                if not op or not op.get("raw"):
                    raise RuntimeControlError(
                        "outcome_unknown",
                        f"Subtree job {att['job_id']} has unresolved {att['transport_status']} operation {att['operation_id']}",
                    )

        # Resolve any needs_design tasks bound to invalidated experiment_plans FIRST
        # (resolve_superseded_design handles supersede_scientific_work for its task job).
        superseded_plans: list[str] = []
        superseded_jobs: list[str] = []
        resolved_prep_jobs: set[str] = set()
        if has_table(self.conn, "jobs"):
            prep_tasks = exp_tasks.active_view(self.conn)
            for task in prep_tasks:
                if task.get("execution_id") != self.execution_id:
                    continue
                pvid = task.get("plan_version_id")
                if pvid in affected_versions:
                    existing_res = exp_store.values(self.conn, "design_resolutions", plan_version_id=pvid)
                    already_resolved = any(
                        r.get("disposition") == "superseded_by_upstream"
                        and r.get("execution_id") in {None, self.execution_id}
                        and r.get("task_id") in {None, task.get("task_id")}
                        for r in existing_res
                    )
                    if not already_resolved and (
                        task.get("effective_state") != "superseded" or task.get("wait_reason") == "design"
                    ):
                        exp_tasks.resolve_superseded_design(
                            self.conn,
                            self.execution_id,
                            pvid,
                            upstream_trigger_id=upstream_trigger_id or f"dep-repair:{origin_branch_id or 'head'}",
                            job_id=task["task_id"],
                            owner_token=token,
                            control_revision=rev,
                        )
                        superseded_plans.append(pvid)
                        resolved_prep_jobs.add(task["task_id"])
                        superseded_jobs.append(task["task_id"])

        # Supersede remaining active jobs in that subtree.
        if scoped_jobs and token is not None and rev is not None:
            for jid in scoped_jobs:
                if jid in resolved_prep_jobs:
                    continue
                jrow = row(self.conn, "SELECT status FROM jobs WHERE job_id=?", (jid,))
                if jrow and jrow["status"] not in {"done", "partial", "failed", "completed", "stopped", "cancelled"}:
                    self.runtime.supersede_scientific_work(
                        jid,
                        token,
                        rev,
                        reason="dependency_repair:invalidated_subtree",
                    )
                    superseded_jobs.append(jid)

        # Append stage_status='invalidated' checkpoints (scientific_rejection=False).
        invalidated_ids: list[str] = []
        branch_states = dict(exec_state.get("branch_states") or {})
        for branch in invalidated_branches:
            bid = branch["branch_id"]
            latest = tree_store.latest_checkpoint(self.conn, bid, execution_id=self.execution_id)
            if latest and latest.get("stage_status") == "invalidated":
                invalidated_ids.append(bid)
                branch_states[bid] = "invalidated"
                continue
            stage = latest["stage"] if latest else KIND_TO_STAGE.get(branch["kind"], "stage_3")
            summary = latest["world_state_summary"] if latest else build_world_state_summary(
                topic_contract_version=(self.research.current_contract() or {}).get("version_id"),
            )
            ckpt_id = "ckpt-inv-" + digest([self.execution_id, bid, latest["checkpoint_id"] if latest else "init", now()])[:20]
            tree_store.insert_checkpoint(
                self.conn,
                checkpoint_id=ckpt_id,
                execution_id=self.execution_id,
                round_id=self.round_id,
                branch_id=bid,
                parent_checkpoint_id=latest["checkpoint_id"] if latest else None,
                stage=stage,
                stage_status="invalidated",
                version_id=latest.get("version_id") if latest else None,
                evidence_bundle_sha256=latest.get("evidence_bundle_sha256") if latest else None,
                stage_dependency_digest=latest.get("stage_dependency_digest") if latest else compute_stage_dependency_digest(None, None),
                world_state_summary=summary,
                score_metrics={
                    "scientific_rejection": False,
                    "invalidated_from_branch_id": origin_branch_id,
                    "upstream_trigger_id": upstream_trigger_id,
                },
            )
            invalidated_ids.append(bid)
            branch_states[bid] = "invalidated"

        if invalidated_ids:
            self.runtime.update_tree_cursor(self.execution_id, branch_states=branch_states)

        return {
            "scientific_rejection": False,
            "invalidated_branch_ids": invalidated_ids,
            "superseded_jobs": superseded_jobs,
            "superseded_plan_versions": sorted(set(superseded_plans)),
        }

    def forward_candidates(self, *, execution_id: str | None = None, round_id: str | None = None) -> list[dict[str, Any]]:
        eid = execution_id or self.execution_id
        if not eid:
            return []
        rid = round_id if round_id is not None else self.round_id
        exec_state = self.runtime.get_execution(eid) or {}
        blocked = set(exec_state.get("blocked_branch_ids") or ())
        for bid, st in (exec_state.get("branch_states") or {}).items():
            if st in {"blocked", "outcome_unknown", "isolated"}:
                blocked.add(bid)
        return score_forward_candidates(
            self.conn,
            eid,
            round_id=rid,
            blocked_branch_ids=sorted(blocked),
        )

    def _prepare_fork_branch(
        self,
        *,
        origin_branch_id: str,
        origin_checkpoint_id: str | None = None,
        origin_version_id: str | None = None,
        target_stage: str,
        target_kind: str,
        fork_reason: str,
        reopen_trigger_id: str | None = None,
        trigger_kind: str | None = None,
        affected_fields: Sequence[str] = (),
        estimated_cost_microusd: int = 0,
        action_scope_id: str | None = None,
        failure_attribution: str | None = None,
    ) -> dict[str, Any]:
        if not self.execution_id:
            raise FrameworkError("execution_missing", "TreePipelineEngine requires an execution_id before fork_branch")
        if target_stage not in tree_store.STAGES:
            raise FrameworkError("research_tree_invalid_stage", f"Unsupported target_stage: {target_stage}")
        if target_kind not in tree_store.BRANCH_KINDS:
            raise FrameworkError("research_tree_invalid_kind", f"Unsupported target_kind: {target_kind}")
        if failure_attribution in FORBIDDEN_BACKTRACK_ATTRIBUTIONS or fork_reason in FORBIDDEN_BACKTRACK_ATTRIBUTIONS:
            raise FrameworkError(
                "research_tree_backtrack_forbidden",
                f"Technical/infra/budget/unknown failure ({failure_attribution or fork_reason}) cannot trigger scientific backtrack",
            )

        if self.authorization_scope == "research_plan" and target_stage == "stage_6":
            raise FrameworkError("research_plan_only", "research_plan scope cannot fork into Stage 6 execution")

        origin_branch = tree_store.get_branch(self.conn, origin_branch_id)
        if not origin_branch or origin_branch["execution_id"] != self.execution_id:
            raise FrameworkError("research_tree_branch_missing", f"Origin branch not found: {origin_branch_id}")

        trigger_rec = None
        resolved_trigger_kind = trigger_kind
        resolved_fields = list(affected_fields or ())
        if reopen_trigger_id is not None:
            trigger_rec = tree_store.get_reopen_trigger(self.conn, reopen_trigger_id)
            if not trigger_rec:
                raise FrameworkError("reopen_trigger_missing", f"Unknown reopen_trigger_id: {reopen_trigger_id}")
            if trigger_rec.get("failure_attribution") in FORBIDDEN_BACKTRACK_ATTRIBUTIONS:
                raise FrameworkError(
                    "research_tree_backtrack_forbidden",
                    f"Trigger attribution {trigger_rec['failure_attribution']} forbids scientific backtrack",
                )
            if int(trigger_rec.get("empirically_validated") or 0) == 0 and not tree_store.is_reopen_trigger_confirmed(
                self.conn, reopen_trigger_id
            ):
                raise FrameworkError(
                    "reopen_trigger_unconfirmed",
                    "Tier B reopen trigger requires explicit execution_commands confirmation before forking",
                )
            used = row(
                self.conn,
                "SELECT checkpoint_id FROM research_tree_checkpoints WHERE reopen_trigger_id=? LIMIT 1",
                (reopen_trigger_id,),
            )
            if used:
                raise FrameworkError(
                    "qualified_plan_reopen_consumed",
                    f"Reopen trigger {reopen_trigger_id} was already consumed by {used['checkpoint_id']}",
                )
            resolved_trigger_kind = resolved_trigger_kind or trigger_rec.get("trigger_kind")
            if not resolved_fields:
                resolved_fields = list(trigger_rec.get("affected_fields") or ())

        if resolved_fields:
            allowed_fields = reopening.editable_fields(target_kind)
            invalid_fields = [f for f in resolved_fields if f not in allowed_fields]
            if invalid_fields:
                raise FrameworkError(
                    "qualified_plan_reopen_scope_invalid",
                    f"Locked or non-editable fields for {target_kind}: {invalid_fields}",
                )

        # 4D Circuit Breakers:
        # D1: total_branches (counting ALL branches incl. abandoned/invalidated/exhausted) < max_branches_per_run
        branch_total = tree_store.total_branches(self.conn, self.execution_id, self.round_id)
        if branch_total >= self.limits.max_branches_per_run:
            raise FrameworkError(
                "tree_branch_limit_exceeded",
                f"Branch count {branch_total} reached profile limit {self.limits.max_branches_per_run}",
            )

        new_branch_id = "br-" + digest([self.execution_id, self.round_id, origin_branch_id, reopen_trigger_id or fork_reason, branch_total])[:24]
        lineage_id = tree_store.resolve_branch_lineage_id(
            self.conn,
            branch_id=new_branch_id,
            fork_reason=fork_reason,
            origin_branch_id=origin_branch_id,
        )

        # D2: lineage_backtrack_depth < max_backtrack_depth
        if fork_reason not in tree_store.FRESH_LINEAGE_REASONS:
            depth = tree_store.lineage_backtrack_depth(
                self.conn,
                lineage_id,
                execution_id=self.execution_id,
                round_id=self.round_id,
                branch_id=origin_branch_id,
            )
            if depth >= self.limits.max_backtrack_depth:
                raise FrameworkError(
                    "tree_backtrack_depth_exceeded",
                    f"Lineage backtrack depth {depth} reached profile limit {self.limits.max_backtrack_depth}",
                )

        # D3: lineage_reopen_count < per_lineage_reopen_limit
        if reopen_trigger_id is not None or fork_reason not in tree_store.FRESH_LINEAGE_REASONS:
            reopen_count = tree_store.lineage_reopen_count(
                self.conn,
                lineage_id,
                execution_id=self.execution_id,
                round_id=self.round_id,
            )
            if reopen_count >= self.limits.per_lineage_reopen_limit:
                raise FrameworkError(
                    "tree_lineage_reopen_limit_exceeded",
                    f"Lineage reopen count {reopen_count} reached limit {self.limits.per_lineage_reopen_limit}",
                )

        # D4: RuntimeService.check_budget
        scope_to_check = action_scope_id or f"run:{self.execution_id}"
        if estimated_cost_microusd > 0 or self.runtime.budget("topic")["initialized"]:
            self.runtime.check_budget(self.execution_id, scope_to_check, int(estimated_cost_microusd))

        return {
            "origin_branch": origin_branch,
            "origin_branch_id": origin_branch_id,
            "origin_checkpoint_id": origin_checkpoint_id,
            "origin_version_id": origin_version_id,
            "target_stage": target_stage,
            "target_kind": target_kind,
            "fork_reason": fork_reason,
            "reopen_trigger_id": reopen_trigger_id,
            "trigger_rec": trigger_rec,
            "resolved_trigger_kind": resolved_trigger_kind,
            "branch_total": branch_total,
            "new_branch_id": new_branch_id,
            "lineage_id": lineage_id,
        }

    def _commit_fork_branch(
        self,
        prep: Mapping[str, Any],
        *,
        draining: bool,
        failure_attribution: str | None = None,
        constraint_summary: str | None = None,
        evidence_bundle_sha256: str | None = None,
        admitted_evidence_ids: Sequence[Any] | None = None,
        score_metrics: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        origin_branch = prep["origin_branch"]
        origin_branch_id = prep["origin_branch_id"]
        origin_checkpoint_id = prep["origin_checkpoint_id"]
        origin_version_id = prep["origin_version_id"]
        target_stage = prep["target_stage"]
        target_kind = prep["target_kind"]
        fork_reason = prep["fork_reason"]
        reopen_trigger_id = prep["reopen_trigger_id"]
        trigger_rec = prep["trigger_rec"]
        resolved_trigger_kind = prep["resolved_trigger_kind"]
        branch_total = prep["branch_total"]
        new_branch_id = prep["new_branch_id"]
        lineage_id = prep["lineage_id"]

        prior_exec = self.runtime.get_execution(self.execution_id) or {}
        prev_active_bid = prior_exec.get("active_branch_id")
        prev_active_ckpt = (
            tree_store.latest_checkpoint(self.conn, prev_active_bid, execution_id=self.execution_id)
            if prev_active_bid and prev_active_bid != origin_branch_id
            else None
        )

        # Selective subtree invalidation.
        self.dependency_repair(
            origin_branch_id=origin_branch_id,
            origin_version_id=origin_version_id,
            upstream_trigger_id=reopen_trigger_id,
        )

        origin_ckpt = (
            tree_store.get_checkpoint(self.conn, origin_checkpoint_id)
            if origin_checkpoint_id
            else tree_store.latest_checkpoint(self.conn, origin_branch_id, execution_id=self.execution_id)
        )
        prior_summary = (origin_ckpt or {}).get("world_state_summary") or {}
        contract = self.research.current_contract()
        contract_version = (
            prior_summary.get("topic_contract_version")
            or (contract or {}).get("version_id")
            or ""
        )
        scope_rqs = prior_summary.get("scope_rq_ids") or ((contract or {}).get("payload") or {}).get("scope_rq_ids") or ()

        # Zero-cost content-addressed Stage 0-2 reuse unless trigger_kind in {'new_evidence', 'user_scope'}.
        reused_bundle_sha = evidence_bundle_sha256 or (origin_ckpt or {}).get("evidence_bundle_sha256")
        reused_evidence_ids = list(
            admitted_evidence_ids
            if admitted_evidence_ids is not None
            else (prior_summary.get("admitted_evidence_ids") or ())
        )
        if resolved_trigger_kind == "new_evidence" and admitted_evidence_ids:
            existing_ids = list(prior_summary.get("admitted_evidence_ids") or ())
            for eid in admitted_evidence_ids:
                if eid not in existing_ids:
                    existing_ids.append(eid)
            reused_evidence_ids = existing_ids
            if evidence_bundle_sha256 is None:
                ev_dicts = [{"evidence_id": str(e)} for e in existing_ids]
                reused_bundle_sha = compute_evidence_bundle_sha256(contract_version, [], ev_dicts)

        exposed_res, exposed_splits = self._family_exposures(origin_version_id)
        for summary_src in (prior_summary, (prev_active_ckpt or {}).get("world_state_summary") or {}):
            for rid in summary_src.get("exposed_result_ids") or ():
                if rid not in exposed_res:
                    exposed_res.append(rid)
            for sid in summary_src.get("exposed_dataset_split_ids") or ():
                if sid not in exposed_splits:
                    exposed_splits.append(sid)

        constraints = self._failed_branch_constraints(self.execution_id, self.round_id)
        if constraint_summary:
            constraints.append(
                {
                    "branch_id": origin_branch_id,
                    "stage": (origin_ckpt or {}).get("stage") or target_stage,
                    "failure_attribution": str(failure_attribution or (trigger_rec or {}).get("failure_attribution") or "none"),
                    "falsified_mechanism_or_constraint": _strip_observed_data_tag(constraint_summary),
                    "evidence_or_manifest_ref": str(reopen_trigger_id or origin_version_id or origin_branch_id),
                }
            )

        reconstructed_ancestors = self._reconstruct_versions_by_kind(
            origin_branch,
            origin_ckpt,
            prior_summary,
            origin_version_id=origin_version_id,
        )
        target_stage_idx = STAGE_ORDER.index(target_stage)
        kept_ancestors = {
            k: v
            for k, v in reconstructed_ancestors.items()
            if k in KIND_TO_STAGE and STAGE_ORDER.index(KIND_TO_STAGE[k]) < target_stage_idx
        }
        summary = build_world_state_summary(
            topic_contract_version=contract_version,
            scope_rq_ids=scope_rqs,
            evidence_bundle_sha256=reused_bundle_sha,
            admitted_evidence_ids=reused_evidence_ids,
            active_ancestor_versions=self._ancestor_entries_from_versions(kept_ancestors),
            exposed_result_ids=exposed_res,
            exposed_dataset_split_ids=exposed_splits,
            failed_branch_constraints=constraints,
        )

        # Mint unique sibling artifact_id to satisfy UNIQUE(execution_id, round_id, artifact_id).
        artifact_id = f"research-{target_kind}-{digest([origin_version_id, reopen_trigger_id or fork_reason, branch_total])[:20]}"
        branch = tree_store.insert_branch(
            self.conn,
            branch_id=new_branch_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
            parent_branch_id=origin_branch_id,
            origin_checkpoint_id=origin_ckpt["checkpoint_id"] if origin_ckpt else origin_checkpoint_id,
            origin_version_id=origin_version_id,
            artifact_id=artifact_id,
            kind=target_kind,
            fork_reason=fork_reason,
            lineage_id=lineage_id,
        )

        dep_digest = compute_stage_dependency_digest(
            contract_version,
            reused_bundle_sha,
            [origin_version_id] if origin_version_id else (),
        )
        new_ckpt_id = "ckpt-" + digest([self.execution_id, new_branch_id, target_stage, reopen_trigger_id or fork_reason])[:24]
        checkpoint = tree_store.insert_checkpoint(
            self.conn,
            checkpoint_id=new_ckpt_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
            branch_id=new_branch_id,
            parent_checkpoint_id=origin_ckpt["checkpoint_id"] if origin_ckpt else None,
            stage=target_stage,
            stage_status="active",
            version_id=None,
            evidence_bundle_sha256=reused_bundle_sha,
            stage_dependency_digest=dep_digest,
            reopen_trigger_id=reopen_trigger_id,
            world_state_summary=summary,
            score_metrics=dict(score_metrics or {}),
        )

        exec_state = self.runtime.get_execution(self.execution_id) or {}
        branch_states = dict(exec_state.get("branch_states") or {})
        branch_states[new_branch_id] = "active"
        new_depth = tree_store.lineage_backtrack_depth(
            self.conn,
            lineage_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
            branch_id=new_branch_id,
        )
        new_total = tree_store.total_branches(self.conn, self.execution_id, self.round_id)
        if draining:
            self.runtime.finish_branch_drain(
                self.execution_id,
                branch_id=new_branch_id,
                checkpoint_id=new_ckpt_id,
                tree_status="active",
                branch_count=new_total,
                backtrack_depth=new_depth,
                branch_states=branch_states,
            )
        else:
            self.runtime.update_tree_cursor(
                self.execution_id,
                active_branch_id=new_branch_id,
                active_checkpoint_id=new_ckpt_id,
                tree_status="active",
                branch_count=new_total,
                backtrack_depth=new_depth,
                branch_states=branch_states,
            )

        return {
            "branch": branch,
            "checkpoint": checkpoint,
            "stage_0_to_2_reused": resolved_trigger_kind not in {"new_evidence", "user_scope"},
            "evidence_bundle_sha256": reused_bundle_sha,
            "world_state_summary": summary,
        }

    def fork_branch(
        self,
        *,
        origin_branch_id: str,
        origin_checkpoint_id: str | None = None,
        origin_version_id: str | None = None,
        target_stage: str,
        target_kind: str,
        fork_reason: str,
        reopen_trigger_id: str | None = None,
        trigger_kind: str | None = None,
        affected_fields: Sequence[str] = (),
        estimated_cost_microusd: int = 0,
        action_scope_id: str | None = None,
        failure_attribution: str | None = None,
        constraint_summary: str | None = None,
        evidence_bundle_sha256: str | None = None,
        admitted_evidence_ids: Sequence[Any] | None = None,
        score_metrics: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create an append-only fork branch + checkpoint under 4D circuit breakers (sync)."""
        prep = self._prepare_fork_branch(
            origin_branch_id=origin_branch_id,
            origin_checkpoint_id=origin_checkpoint_id,
            origin_version_id=origin_version_id,
            target_stage=target_stage,
            target_kind=target_kind,
            fork_reason=fork_reason,
            reopen_trigger_id=reopen_trigger_id,
            trigger_kind=trigger_kind,
            affected_fields=affected_fields,
            estimated_cost_microusd=estimated_cost_microusd,
            action_scope_id=action_scope_id,
            failure_attribution=failure_attribution,
        )
        draining = False
        if self._inflight_tasks or self.runtime.inflight(self.execution_id) > 0:
            _run_coro_sync(self._drain_inflight_tasks())
            draining = True
        return self._commit_fork_branch(
            prep,
            draining=draining,
            failure_attribution=failure_attribution,
            constraint_summary=constraint_summary,
            evidence_bundle_sha256=evidence_bundle_sha256,
            admitted_evidence_ids=admitted_evidence_ids,
            score_metrics=score_metrics,
        )

    async def afork_branch(
        self,
        *,
        origin_branch_id: str,
        origin_checkpoint_id: str | None = None,
        origin_version_id: str | None = None,
        target_stage: str,
        target_kind: str,
        fork_reason: str,
        reopen_trigger_id: str | None = None,
        trigger_kind: str | None = None,
        affected_fields: Sequence[str] = (),
        estimated_cost_microusd: int = 0,
        action_scope_id: str | None = None,
        failure_attribution: str | None = None,
        constraint_summary: str | None = None,
        evidence_bundle_sha256: str | None = None,
        admitted_evidence_ids: Sequence[Any] | None = None,
        score_metrics: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Async fork_branch draining in-flight tasks directly on the running event loop."""
        prep = self._prepare_fork_branch(
            origin_branch_id=origin_branch_id,
            origin_checkpoint_id=origin_checkpoint_id,
            origin_version_id=origin_version_id,
            target_stage=target_stage,
            target_kind=target_kind,
            fork_reason=fork_reason,
            reopen_trigger_id=reopen_trigger_id,
            trigger_kind=trigger_kind,
            affected_fields=affected_fields,
            estimated_cost_microusd=estimated_cost_microusd,
            action_scope_id=action_scope_id,
            failure_attribution=failure_attribution,
        )
        draining = False
        if self._inflight_tasks or self.runtime.inflight(self.execution_id) > 0:
            await self._drain_inflight_tasks()
            draining = True
        return self._commit_fork_branch(
            prep,
            draining=draining,
            failure_attribution=failure_attribution,
            constraint_summary=constraint_summary,
            evidence_bundle_sha256=evidence_bundle_sha256,
            admitted_evidence_ids=admitted_evidence_ids,
            score_metrics=score_metrics,
        )

    def _prepare_novelty_sampling(
        self,
        candidate_payload: Mapping[str, Any],
        *,
        origin_branch_id: str,
        candidate_branch_id: str | None = None,
        trigger: Mapping[str, Any] | None = None,
        origin_payload: Mapping[str, Any] | None = None,
        failed_siblings: Sequence[Mapping[str, Any]] | None = None,
        embed_fn: Callable[[Any], Any] | None = None,
        preflight_packet: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        trigger_dict = dict(trigger or {})
        target_kind = str(trigger_dict.get("target_kind") or "idea")
        failure_attr = trigger_dict.get("failure_attribution")
        affected_fields = list(trigger_dict.get("affected_fields") or ())
        trigger_id = trigger_dict.get("trigger_id")
        confirmed = int(trigger_dict.get("empirically_validated") or 0) == 1 or (
            bool(trigger_id) and tree_store.is_reopen_trigger_confirmed(self.conn, str(trigger_id))
        )

        # Resolve origin payload if not passed explicitly.
        if origin_payload is None:
            target_vid = trigger_dict.get("target_version_id")
            if target_vid:
                ver = self.research.get_version(str(target_vid))
                origin_payload = (ver or {}).get("payload")
            if origin_payload is None and trigger_dict.get("target_kind") and self.execution_id:
                target_stage_hint = KIND_TO_STAGE.get(target_kind)
                if target_stage_hint:
                    orig_ckpts = tree_store.list_checkpoints(
                        self.conn, execution_id=self.execution_id, branch_id=origin_branch_id
                    )
                    for ck in reversed(orig_ckpts):
                        if ck.get("stage") == target_stage_hint and ck.get("version_id"):
                            ver = self.research.get_version(ck["version_id"])
                            if ver and isinstance(ver.get("payload"), Mapping):
                                origin_payload = ver["payload"]
                                break
            orig_branch = tree_store.get_branch(self.conn, origin_branch_id)
            if origin_payload is None and orig_branch and orig_branch.get("origin_version_id"):
                ver = self.research.get_version(orig_branch["origin_version_id"])
                origin_payload = (ver or {}).get("payload")
            if origin_payload is None and self.execution_id:
                ck = tree_store.latest_checkpoint(self.conn, origin_branch_id, execution_id=self.execution_id)
                if ck and ck.get("version_id"):
                    ver = self.research.get_version(ck["version_id"])
                    origin_payload = (ver or {}).get("payload")

        # Exemption: confirmed plan_protocol tweak on numeric/resource fields of experiment_plan.
        if (
            failure_attr == "plan_protocol"
            and target_kind == "experiment_plan"
            and confirmed
            and (set(affected_fields) & PLAN_PROTOCOL_EXEMPT_FIELDS)
        ):
            exempt_fields = set(affected_fields) & PLAN_PROTOCOL_EXEMPT_FIELDS
            if origin_payload is not None and not any(
                candidate_payload.get(f) != origin_payload.get(f) for f in exempt_fields
            ):
                return {
                    "early_result": {
                        "accepted": False,
                        "exempted": True,
                        "abandoned": False,
                        "stage": "plan_protocol_structural_diff",
                        "reason": "Exempted plan_protocol fields did not change relative to origin payload",
                    }
                }
            pf = preflight.validate_preflight_v2(
                "experiment_plan",
                dict(candidate_payload),
                packet=dict(preflight_packet) if preflight_packet else None,
                raise_on_block=False,
                require_dataset_split_id="dataset_split_id" in candidate_payload,
            )
            if pf.get("status") == "blocked":
                return {
                    "early_result": {
                        "accepted": False,
                        "exempted": True,
                        "abandoned": False,
                        "stage": "plan_protocol_preflight_v2",
                        "reason": "Preflight v2 blocked revised experiment_plan",
                        "preflight": pf,
                    }
                }
            return {
                "early_result": {
                    "accepted": True,
                    "exempted": True,
                    "abandoned": False,
                    "stage": "plan_protocol_structural_diff",
                    "preflight": pf,
                }
            }

        # Collect failed sibling payloads and origin payload under same parent/lineage.
        sibling_payloads: list[dict[str, Any]] = []
        seen_canon: set[str] = set()

        def _add_sibling_payload(payload: Any) -> None:
            if not isinstance(payload, Mapping):
                return
            d = dict(payload)
            c = canonical(d)
            if c not in seen_canon:
                seen_canon.add(c)
                sibling_payloads.append(d)

        for item in (failed_siblings or ()):
            _add_sibling_payload(item)
        if isinstance(origin_payload, Mapping):
            _add_sibling_payload(origin_payload)

        if self.execution_id:
            orig_branch = tree_store.get_branch(self.conn, origin_branch_id)
            if orig_branch:
                target_stage = KIND_TO_STAGE.get(target_kind) if trigger_dict.get("target_kind") else None
                for br in tree_store.list_branches(self.conn, self.execution_id, round_id=self.round_id):
                    if candidate_branch_id is not None and br["branch_id"] == candidate_branch_id:
                        continue
                    same_group = (
                        br.get("parent_branch_id") == orig_branch.get("parent_branch_id")
                        or br.get("lineage_id") == orig_branch.get("lineage_id")
                    )
                    if not same_group:
                        continue
                    br_ckpts = tree_store.list_checkpoints(
                        self.conn, execution_id=self.execution_id, branch_id=br["branch_id"]
                    )
                    latest_ck = br_ckpts[-1] if br_ckpts else None
                    if latest_ck and latest_ck.get("stage_status") in {"abandoned", "exhausted", "invalidated", "inconclusive"}:
                        matched_vid = None
                        for c in reversed(br_ckpts):
                            vid = c.get("version_id")
                            if not vid:
                                continue
                            if target_stage and c.get("stage") == target_stage:
                                matched_vid = vid
                                break
                        if matched_vid is None and not trigger_dict.get("target_kind"):
                            matched_vid = latest_ck.get("version_id")
                        elif matched_vid is None and latest_ck.get("version_id"):
                            ver_tmp = self.research.get_version(latest_ck["version_id"])
                            if ver_tmp and ver_tmp.get("kind") == target_kind:
                                matched_vid = latest_ck["version_id"]
                        if matched_vid:
                            ver = self.research.get_version(matched_vid)
                            if ver and isinstance(ver.get("payload"), Mapping):
                                _add_sibling_payload(ver["payload"])

        constraints = (
            self._failed_branch_constraints(self.execution_id, self.round_id)
            if self.execution_id
            else []
        )

        def _stage1_eval(cand: Mapping[str, Any]) -> tuple[bool, float, str | None]:
            if origin_payload is not None and affected_fields:
                if not any(cand.get(f) != origin_payload.get(f) for f in affected_fields):
                    return False, 1.0, "affected_fields_unchanged"
            if origin_payload is not None and canonical(dict(cand)) == canonical(dict(origin_payload)):
                return False, 1.0, "identical_to_origin"
            if not sibling_payloads:
                return True, 0.0, None
            cand_text = ideation._candidate_text(cand)
            max_cos = 0.0
            if embed_fn is not None:
                texts = [cand_text, *[ideation._candidate_text(s) for s in sibling_payloads]]
                try:
                    vecs = embed_fn(texts)
                except TypeError:
                    vecs = [embed_fn(t) for t in texts]
                c_vec, s_vecs = vecs[0], vecs[1:]
                for sv in s_vecs:
                    max_cos = max(max_cos, ideation._dense_cosine(c_vec, sv))
            else:
                c_toks = ideation._tokenize_ngrams(cand_text)
                for sib in sibling_payloads:
                    s_toks = ideation._tokenize_ngrams(ideation._candidate_text(sib))
                    max_cos = max(max_cos, ideation._sparse_cosine(c_toks, s_toks))
            return max_cos < PROXIMITY_THRESHOLD, max_cos, ("high_cosine_similarity" if max_cos >= PROXIMITY_THRESHOLD else None)

        return {
            "early_result": None,
            "affected_fields": affected_fields,
            "sibling_payloads": sibling_payloads,
            "constraints": constraints,
            "stage1_eval": _stage1_eval,
        }

    def _record_novelty_abandoned(
        self,
        *,
        origin_branch_id: str,
        candidate_branch_id: str | None,
        attempt: int,
        max_cos: float,
        s1_reason: str | None,
        client: Any,
        record_abandoned_on_reject: bool,
    ) -> dict[str, Any]:
        target_abandoned_id = candidate_branch_id or origin_branch_id
        if record_abandoned_on_reject and self.execution_id:
            branch = tree_store.get_branch(self.conn, target_abandoned_id)
            if branch:
                latest = tree_store.latest_checkpoint(self.conn, target_abandoned_id, execution_id=self.execution_id)
                stage = (latest or {}).get("stage") or KIND_TO_STAGE.get(branch["kind"], "stage_3")
                summary = (latest or {}).get("world_state_summary") or build_world_state_summary(
                    topic_contract_version=(self.research.current_contract() or {}).get("version_id")
                )
                ab_ckpt_id = "ckpt-abn-" + digest([self.execution_id, target_abandoned_id, attempt, max_cos, now()])[:20]
                tree_store.insert_checkpoint(
                    self.conn,
                    checkpoint_id=ab_ckpt_id,
                    execution_id=self.execution_id,
                    round_id=self.round_id,
                    branch_id=target_abandoned_id,
                    parent_checkpoint_id=(latest or {}).get("checkpoint_id"),
                    stage=stage,
                    stage_status="abandoned",
                    version_id=(latest or {}).get("version_id"),
                    evidence_bundle_sha256=(latest or {}).get("evidence_bundle_sha256"),
                    stage_dependency_digest=(latest or {}).get("stage_dependency_digest")
                    or compute_stage_dependency_digest(None, None),
                    world_state_summary=summary,
                    score_metrics={
                        "rejection_sampling": "rejected",
                        "max_cosine": round(max_cos, 6),
                        "constraint_summary": f"Rejected by ShinkaEvolve novelty sampling ({s1_reason})",
                    },
                )
                exec_state = self.runtime.get_execution(self.execution_id) or {}
                b_states = dict(exec_state.get("branch_states") or {})
                b_states[target_abandoned_id] = "abandoned"
                self.runtime.update_tree_cursor(self.execution_id, branch_states=b_states)
        return {
            "accepted": False,
            "exempted": False,
            "abandoned": True,
            "stage": 1 if (client is None or s1_reason in {"affected_fields_unchanged", "identical_to_origin"}) else 2,
            "max_cosine": round(max_cos, 6),
            "attempts": attempt + 1,
            "reason": s1_reason or "cosmetic_paraphrase",
        }

    def check_novelty_rejection_sampling(
        self,
        candidate_payload: Mapping[str, Any],
        *,
        origin_branch_id: str,
        candidate_branch_id: str | None = None,
        trigger: Mapping[str, Any] | None = None,
        origin_payload: Mapping[str, Any] | None = None,
        failed_siblings: Sequence[Mapping[str, Any]] | None = None,
        fast_extract_client: Any = None,
        embed_fn: Callable[[Any], Any] | None = None,
        retry_author_fn: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
        preflight_packet: Mapping[str, Any] | None = None,
        record_abandoned_on_reject: bool = True,
    ) -> dict[str, Any]:
        """ShinkaEvolve 2-Stage Novelty Rejection Sampling with plan_protocol exemption (sync)."""
        prep = self._prepare_novelty_sampling(
            candidate_payload,
            origin_branch_id=origin_branch_id,
            candidate_branch_id=candidate_branch_id,
            trigger=trigger,
            origin_payload=origin_payload,
            failed_siblings=failed_siblings,
            embed_fn=embed_fn,
            preflight_packet=preflight_packet,
        )
        if prep["early_result"] is not None:
            return prep["early_result"]

        client = fast_extract_client or self.fast_extract_client
        affected_fields = prep["affected_fields"]
        sibling_payloads = prep["sibling_payloads"]
        constraints = prep["constraints"]
        _stage1_eval = prep["stage1_eval"]

        current_cand = dict(candidate_payload)
        for attempt in range(2):
            stage1_ok, max_cos, s1_reason = _stage1_eval(current_cand)
            if stage1_ok:
                return {
                    "accepted": True,
                    "exempted": False,
                    "abandoned": False,
                    "stage": 1,
                    "max_cosine": round(max_cos, 6),
                    "attempts": attempt + 1,
                    "candidate": current_cand,
                }
            # Stage 2: fast_extract semantic resolution check when Stage 1 flags high similarity.
            if s1_reason not in {"affected_fields_unchanged", "identical_to_origin"} and client is not None:
                prompt = {
                    "candidate": current_cand,
                    "failed_branch_constraints": constraints,
                    "failed_siblings": sibling_payloads[:4],
                    "max_cosine": round(max_cos, 4),
                    "instruction": (
                        "Determine whether candidate provides a substantive resolution of "
                        "failed_branch_constraints rather than a cosmetic paraphrase. "
                        'Return JSON: {"substantive_resolution":bool,"is_cosmetic_paraphrase":bool,"reason":"..."}.'
                    ),
                }
                verdict = _invoke_json_sync_or_async(
                    client,
                    "You are a fast scientific novelty equivalence judge. Return JSON only.",
                    prompt,
                    job_id=f"shinka-s2-{attempt + 1}",
                    kind="novelty_rejection_sampling",
                )
                if (
                    isinstance(verdict, Mapping)
                    and verdict.get("substantive_resolution") is True
                    and verdict.get("is_cosmetic_paraphrase") is not True
                ):
                    return {
                        "accepted": True,
                        "exempted": False,
                        "abandoned": False,
                        "stage": 2,
                        "max_cosine": round(max_cos, 6),
                        "attempts": attempt + 1,
                        "judge_reason": verdict.get("reason"),
                        "candidate": current_cand,
                    }

            if attempt == 0 and retry_author_fn is not None:
                current_cand = dict(
                    retry_author_fn(
                        {
                            "reason": s1_reason or "cosmetic_paraphrase",
                            "max_cosine": round(max_cos, 4),
                            "failed_branch_constraints": constraints,
                            "affected_fields": affected_fields,
                        }
                    )
                )
                continue

            return self._record_novelty_abandoned(
                origin_branch_id=origin_branch_id,
                candidate_branch_id=candidate_branch_id,
                attempt=attempt,
                max_cos=max_cos,
                s1_reason=s1_reason,
                client=client,
                record_abandoned_on_reject=record_abandoned_on_reject,
            )
        raise AssertionError("unreachable")

    async def acheck_novelty_rejection_sampling(
        self,
        candidate_payload: Mapping[str, Any],
        *,
        origin_branch_id: str,
        candidate_branch_id: str | None = None,
        trigger: Mapping[str, Any] | None = None,
        origin_payload: Mapping[str, Any] | None = None,
        failed_siblings: Sequence[Mapping[str, Any]] | None = None,
        fast_extract_client: Any = None,
        embed_fn: Callable[[Any], Any] | None = None,
        retry_author_fn: Callable[[dict[str, Any]], Any] | None = None,
        preflight_packet: Mapping[str, Any] | None = None,
        record_abandoned_on_reject: bool = True,
    ) -> dict[str, Any]:
        """Async ShinkaEvolve 2-Stage Novelty Rejection Sampling safe inside an active event loop."""
        prep = self._prepare_novelty_sampling(
            candidate_payload,
            origin_branch_id=origin_branch_id,
            candidate_branch_id=candidate_branch_id,
            trigger=trigger,
            origin_payload=origin_payload,
            failed_siblings=failed_siblings,
            embed_fn=embed_fn,
            preflight_packet=preflight_packet,
        )
        if prep["early_result"] is not None:
            return prep["early_result"]

        client = fast_extract_client or self.fast_extract_client
        affected_fields = prep["affected_fields"]
        sibling_payloads = prep["sibling_payloads"]
        constraints = prep["constraints"]
        _stage1_eval = prep["stage1_eval"]

        current_cand = dict(candidate_payload)
        for attempt in range(2):
            stage1_ok, max_cos, s1_reason = _stage1_eval(current_cand)
            if stage1_ok:
                return {
                    "accepted": True,
                    "exempted": False,
                    "abandoned": False,
                    "stage": 1,
                    "max_cosine": round(max_cos, 6),
                    "attempts": attempt + 1,
                    "candidate": current_cand,
                }
            if s1_reason not in {"affected_fields_unchanged", "identical_to_origin"} and client is not None:
                prompt = {
                    "candidate": current_cand,
                    "failed_branch_constraints": constraints,
                    "failed_siblings": sibling_payloads[:4],
                    "max_cosine": round(max_cos, 4),
                    "instruction": (
                        "Determine whether candidate provides a substantive resolution of "
                        "failed_branch_constraints rather than a cosmetic paraphrase. "
                        'Return JSON: {"substantive_resolution":bool,"is_cosmetic_paraphrase":bool,"reason":"..."}.'
                    ),
                }
                job_id = f"job-shinka-{self.execution_id or 'local'}-{candidate_branch_id or origin_branch_id}-{attempt + 1}"
                if getattr(client, "db", None) is not None:
                    self._ensure_stage_job(
                        job_id,
                        kind="novelty_rejection_sampling",
                        phase="p2",
                        payload={"branch_id": candidate_branch_id or origin_branch_id, "kind": "novelty_rejection_sampling"},
                    )
                verdict = await self._call_with_resilience_async(
                    client,
                    lambda: _ainvoke_json(
                        client,
                        "You are a fast scientific novelty equivalence judge. Return JSON only.",
                        prompt,
                        job_id=job_id,
                        kind="novelty_rejection_sampling",
                    ),
                )
                if getattr(client, "db", None) is not None:
                    self._finish_stage_job(job_id, status="done", result=verdict)
                if (
                    isinstance(verdict, Mapping)
                    and verdict.get("substantive_resolution") is True
                    and verdict.get("is_cosmetic_paraphrase") is not True
                ):
                    return {
                        "accepted": True,
                        "exempted": False,
                        "abandoned": False,
                        "stage": 2,
                        "max_cosine": round(max_cos, 6),
                        "attempts": attempt + 1,
                        "judge_reason": verdict.get("reason"),
                        "candidate": current_cand,
                    }

            if attempt == 0 and retry_author_fn is not None:
                retried = retry_author_fn(
                    {
                        "reason": s1_reason or "cosmetic_paraphrase",
                        "max_cosine": round(max_cos, 4),
                        "failed_branch_constraints": constraints,
                        "affected_fields": affected_fields,
                    }
                )
                if inspect.isawaitable(retried):
                    retried = await retried
                current_cand = dict(retried)
                continue

            return self._record_novelty_abandoned(
                origin_branch_id=origin_branch_id,
                candidate_branch_id=candidate_branch_id,
                attempt=attempt,
                max_cos=max_cos,
                s1_reason=s1_reason,
                client=client,
                record_abandoned_on_reject=record_abandoned_on_reject,
            )
        raise AssertionError("unreachable")

    @staticmethod
    def _is_reopen_target(branch: Mapping[str, Any] | None, checkpoint: Mapping[str, Any] | None, stage: str) -> bool:
        if not branch:
            return False
        is_reopen = bool((checkpoint or {}).get("reopen_trigger_id")) or (
            branch.get("fork_reason") not in tree_store.FRESH_LINEAGE_REASONS
        )
        return is_reopen and KIND_TO_STAGE.get(branch.get("kind", "")) == stage

    async def _run_reopen_novelty_gate(
        self,
        candidate_payload: Mapping[str, Any],
        *,
        branch: Mapping[str, Any],
        checkpoint: Mapping[str, Any] | None,
        retry_author_fn: Callable[[dict[str, Any]], Any] | None = None,
        record_abandoned_on_reject: bool = True,
    ) -> dict[str, Any]:
        origin_bid = str(branch.get("parent_branch_id") or branch["branch_id"])
        trg_id = (checkpoint or {}).get("reopen_trigger_id")
        trigger = tree_store.get_reopen_trigger(self.conn, str(trg_id)) if trg_id else {"target_kind": branch["kind"]}
        origin_vid = branch.get("origin_version_id") or (trigger or {}).get("target_version_id")
        origin_ver = self.research.get_version(str(origin_vid)) if origin_vid else None
        origin_payload = (origin_ver or {}).get("payload")
        return await self.acheck_novelty_rejection_sampling(
            candidate_payload,
            origin_branch_id=origin_bid,
            candidate_branch_id=str(branch["branch_id"]),
            trigger=trigger,
            origin_payload=origin_payload,
            retry_author_fn=retry_author_fn,
            record_abandoned_on_reject=record_abandoned_on_reject,
        )

    def _handle_exhausted_limit(
        self,
        *,
        current_branch: Mapping[str, Any] | None,
        current_ckpt: Mapping[str, Any] | None,
        reason_code: str,
        error: BaseException | str,
        already_abandoned: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Mark branch exhausted (unless already abandoned), try forward_candidates, or finish cleanly."""
        bid = current_branch["branch_id"] if current_branch else None
        ckpt_id = current_ckpt["checkpoint_id"] if current_ckpt else None
        exec_state = self.runtime.get_execution(self.execution_id) or {}
        b_states = dict(exec_state.get("branch_states") or {})

        if bid and not already_abandoned:
            latest = tree_store.latest_checkpoint(self.conn, bid, execution_id=self.execution_id)
            if not latest or latest.get("stage_status") not in {"abandoned", "exhausted", "invalidated"}:
                stage = (latest or {}).get("stage") or KIND_TO_STAGE.get(current_branch["kind"], "stage_3")
                summary = (latest or {}).get("world_state_summary") or build_world_state_summary(
                    topic_contract_version=(self.research.current_contract() or {}).get("version_id")
                )
                ex_ckpt_id = "ckpt-exh-" + digest([self.execution_id, bid, reason_code, now()])[:20]
                tree_store.insert_checkpoint(
                    self.conn,
                    checkpoint_id=ex_ckpt_id,
                    execution_id=self.execution_id,
                    round_id=self.round_id,
                    branch_id=bid,
                    parent_checkpoint_id=(latest or {}).get("checkpoint_id"),
                    stage=stage,
                    stage_status="exhausted",
                    version_id=(latest or {}).get("version_id"),
                    evidence_bundle_sha256=(latest or {}).get("evidence_bundle_sha256"),
                    stage_dependency_digest=(latest or {}).get("stage_dependency_digest")
                    or compute_stage_dependency_digest(None, None),
                    world_state_summary=summary,
                    score_metrics={
                        "limit_exceeded": reason_code,
                        "constraint_summary": f"Branch exhausted ({reason_code}): {error}",
                    },
                )
                ckpt_id = ex_ckpt_id
            b_states[bid] = "exhausted"
            self.runtime.update_tree_cursor(self.execution_id, branch_states=b_states)

        if reason_code != "budget_exceeded":
            candidates = self.forward_candidates()
            if candidates:
                return candidates[0], None

        self.runtime.update_tree_cursor(
            self.execution_id,
            active_branch_id=bid,
            active_checkpoint_id=ckpt_id,
            tree_status="exhausted",
            branch_states=b_states if b_states else None,
        )
        result = {
            "protocol": PROTOCOL,
            "status": "exhausted",
            "reason": reason_code,
            "error": str(error),
            "execution_id": self.execution_id,
            "branch_id": bid,
            "checkpoint_id": ckpt_id,
            "llm_calls": self.total_llm_calls,
            "control_menu_calls": self.control_menu_calls,
        }
        self.runtime.finish(self.execution_id, status="failed", result=result, error=error)
        return None, result

    def _enter_waiting_checkpoint(
        self,
        *,
        branch_id: str,
        parent_checkpoint_id: str | None,
        stage: str,
        wait_status: str,
        version_id: str | None,
        evidence_bundle_sha256: str | None,
        world_state_summary: Mapping[str, Any],
        result_payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist waiting_design/waiting_downstream checkpoint, finish(status='waiting'), and release owner lease."""
        assert wait_status in {"waiting_design", "waiting_downstream"}
        ckpt_id = "ckpt-wait-" + digest([self.execution_id, branch_id, stage, wait_status, now()])[:20]
        dep_digest = compute_stage_dependency_digest(
            world_state_summary.get("topic_contract_version"),
            evidence_bundle_sha256,
            [version_id] if version_id else (),
        )
        ckpt = tree_store.insert_checkpoint(
            self.conn,
            checkpoint_id=ckpt_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
            branch_id=branch_id,
            parent_checkpoint_id=parent_checkpoint_id,
            stage="waiting_downstream" if wait_status == "waiting_downstream" else stage,
            stage_status=wait_status,
            version_id=version_id,
            evidence_bundle_sha256=evidence_bundle_sha256,
            stage_dependency_digest=dep_digest,
            world_state_summary=dict(world_state_summary),
        )
        exec_state = self.runtime.get_execution(self.execution_id) or {}
        b_states = dict(exec_state.get("branch_states") or {})
        b_states[branch_id] = wait_status
        self.runtime.update_tree_cursor(
            self.execution_id,
            active_branch_id=branch_id,
            active_checkpoint_id=ckpt_id,
            tree_status=wait_status,
            branch_states=b_states,
        )
        final_result = {
            **dict(result_payload),
            "protocol": PROTOCOL,
            "execution_id": self.execution_id,
            "status": wait_status,
            "branch_id": branch_id,
            "checkpoint_id": ckpt_id,
        }
        self.runtime.finish(self.execution_id, status="waiting", result=final_result)
        if self._owner_token is not None:
            self.runtime.release(self._owner_token)
            self._owner_token = None
        return {**final_result, "checkpoint": ckpt}

    def _emit_needs_resources_request(
        self,
        *,
        stage: str,
        branch: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": "needs_resources",
            "execution_id": self.execution_id,
            "stage": stage,
        }
        if branch is not None:
            result["branch_id"] = branch["branch_id"]

        if self.execution_id and has_table(self.conn, "jobs") and has_table(self.conn, "execution_state") and has_table(self.conn, "execution_commands"):
            existing_requests = self._list_research_requests()
            open_request = next((q for q in existing_requests if not q.get("answered")), None)
            if open_request is not None:
                result["request_id"] = open_request["request_id"]
            else:
                bound_job = row(
                    self.conn,
                    "SELECT job_id FROM jobs WHERE job_id=? AND execution_id=?",
                    (self.execution_id, self.execution_id),
                )
                if bound_job is None:
                    bound_job = row(
                        self.conn,
                        "SELECT job_id FROM jobs WHERE execution_id=? ORDER BY rowid DESC LIMIT 1",
                        (self.execution_id,),
                    )
                if bound_job is not None:
                    mandate = self._read_mandate()
                    if mandate is None:
                        contract = self.research.current_contract()
                        if contract is not None:
                            mandate = self._ensure_mandate_for_scope(contract)
                    expected_mandate_version = mandate.get("mandate_version") if mandate else None
                    request_seq = len(existing_requests)
                    created = self._create_research_request(
                        {
                            "status": "needs_resources",
                            "question": f"Configure required model or stage resources for {stage} ({self.execution_id}).",
                            "reason": f"No model or stage adapter is configured for {stage} (mode={self.mode}).",
                            "expected_mandate_version": expected_mandate_version,
                            "idempotency_key": f"tree-needs-resources:{self.execution_id}:{stage}:{request_seq}",
                            "job_id": bound_job["job_id"],
                        }
                    )
                    result["request_id"] = created["request_id"]

        if self.execution_id and self._owner_token is not None and current_context(self.conn) is not None:
            self.runtime.finish(self.execution_id, status="waiting", result=result)
        return result

    def _admitted_evidence_subset(
        self,
        candidate_ids: Sequence[str],
        *,
        fallback_ids: Sequence[str] = (),
        referenced_texts: Sequence[str] = (),
        limit: int = 16,
        fallback_limit: int = 4,
    ) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        prose_ids: list[str] = []
        if referenced_texts and fallback_ids:
            blob = "\n".join(str(t or "") for t in referenced_texts)
            for raw_id in fallback_ids:
                eid = str(raw_id or "").strip()
                if eid and eid in blob:
                    prose_ids.append(eid)
        for source in (candidate_ids, prose_ids):
            for raw_id in source or ():
                eid = str(raw_id or "").strip()
                if not eid or eid in seen:
                    continue
                try:
                    self.research._evidence(eid)
                except FrameworkError:
                    continue
                seen.add(eid)
                out.append(eid)
                if len(out) >= limit:
                    return out
        pad_cap = min(limit, max(0, int(fallback_limit)))
        if len(out) < pad_cap:
            for raw_id in fallback_ids or ():
                eid = str(raw_id or "").strip()
                if not eid or eid in seen:
                    continue
                try:
                    self.research._evidence(eid)
                except FrameworkError:
                    continue
                seen.add(eid)
                out.append(eid)
                if len(out) >= pad_cap:
                    break
        return out

    @staticmethod
    def _ancestor_entries_from_versions(
        versions_by_kind: Mapping[str, Mapping[str, Any]],
    ) -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        for kind in ("idea", "method", "proposal", "experiment_plan"):
            ver = versions_by_kind.get(kind)
            if isinstance(ver, Mapping) and ver.get("version_id"):
                item = {"kind": kind, "version_id": str(ver["version_id"])}
                if ver.get("artifact_id"):
                    item["artifact_id"] = str(ver["artifact_id"])
                entries.append(item)
        return entries

    def _summary_with_ancestors(
        self,
        summary: Mapping[str, Any],
        versions_by_kind: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        return build_world_state_summary(
            topic_contract_version=summary.get("topic_contract_version"),
            scope_rq_ids=summary.get("scope_rq_ids") or (),
            evidence_bundle_sha256=summary.get("evidence_bundle_sha256"),
            admitted_evidence_ids=summary.get("admitted_evidence_ids") or (),
            active_ancestor_versions=self._ancestor_entries_from_versions(versions_by_kind),
            exposed_result_ids=summary.get("exposed_result_ids") or (),
            exposed_dataset_split_ids=summary.get("exposed_dataset_split_ids") or (),
            failed_branch_constraints=summary.get("failed_branch_constraints") or (),
        )

    def _reconstruct_versions_by_kind(
        self,
        branch: Mapping[str, Any] | None,
        checkpoint: Mapping[str, Any] | None,
        summary: Mapping[str, Any] | None,
        *,
        origin_version_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        versions_by_kind: dict[str, dict[str, Any]] = {}
        visited: set[str] = set()

        def _walk_version_and_deps(version_id: str | None) -> None:
            if not version_id:
                return
            stack = [str(version_id)]
            while stack:
                vid = stack.pop()
                if not vid or vid in visited:
                    continue
                visited.add(vid)
                ver = self.research.get_version(vid)
                if not ver:
                    continue
                vkind = ver.get("kind")
                if vkind and vkind not in versions_by_kind:
                    versions_by_kind[str(vkind)] = ver
                for dep in ver.get("dependencies") or ():
                    if isinstance(dep, Mapping) and dep.get("version_id"):
                        stack.append(str(dep["version_id"]))

        # 1) Explicit summary active_ancestor_versions (list or mapping).
        raw_ancestors = (summary or {}).get("active_ancestor_versions")
        if isinstance(raw_ancestors, Mapping):
            for val in raw_ancestors.values():
                if isinstance(val, Mapping) and val.get("version_id"):
                    _walk_version_and_deps(str(val["version_id"]))
                elif isinstance(val, str):
                    _walk_version_and_deps(val)
        elif isinstance(raw_ancestors, Sequence) and not isinstance(raw_ancestors, (str, bytes)):
            for item in raw_ancestors:
                if isinstance(item, Mapping) and item.get("version_id"):
                    _walk_version_and_deps(str(item["version_id"]))

        # 2) Direct checkpoint / origin version + dependency chain.
        if isinstance(checkpoint, Mapping) and checkpoint.get("version_id"):
            _walk_version_and_deps(str(checkpoint["version_id"]))
        if origin_version_id:
            _walk_version_and_deps(str(origin_version_id))
        if isinstance(branch, Mapping) and branch.get("origin_version_id"):
            _walk_version_and_deps(str(branch["origin_version_id"]))

        # 3) Branch checkpoint chain (active_path + list_checkpoints + parent_checkpoint_id).
        if branch and self.execution_id and branch.get("branch_id"):
            try:
                path_branches = tree_store.active_path(
                    self.conn,
                    self.execution_id,
                    str(branch["branch_id"]),
                    round_id=self.round_id,
                )
            except FrameworkError:
                path_branches = [dict(branch)]
            for br in reversed(path_branches):
                ckpts = tree_store.list_checkpoints(
                    self.conn,
                    execution_id=self.execution_id,
                    branch_id=br["branch_id"],
                )
                for ck in reversed(ckpts):
                    if ck.get("stage_status") != "invalidated" and ck.get("version_id"):
                        _walk_version_and_deps(str(ck["version_id"]))
                for ck in reversed(ckpts):
                    if ck.get("version_id"):
                        _walk_version_and_deps(str(ck["version_id"]))

        curr_pid = (checkpoint or {}).get("parent_checkpoint_id") if isinstance(checkpoint, Mapping) else None
        seen_ckpts: set[str] = set()
        while curr_pid and curr_pid not in seen_ckpts:
            seen_ckpts.add(str(curr_pid))
            pckpt = tree_store.get_checkpoint(self.conn, str(curr_pid))
            if not pckpt:
                break
            if pckpt.get("version_id"):
                _walk_version_and_deps(str(pckpt["version_id"]))
            curr_pid = pckpt.get("parent_checkpoint_id")

        return versions_by_kind

    def _adapter_or_default(self, name: str):
        custom = self.stage_adapters.get(name)
        if custom is not None:
            return custom
        if name in {"stage_3", "stage_4", "stage_5", "stage_5b"} and self.author_client is not None:
            return getattr(self, f"_default_{name}")
        return None

    async def _default_stage_3(self, _engine: "TreePipelineEngine", ctx: Mapping[str, Any]) -> dict[str, Any]:
        contract = ctx["contract"]
        branch = ctx["branch"]
        checkpoint = ctx.get("checkpoint")
        contradictions = list(ctx.get("contradictions") or ())
        admitted_ids = list(ctx.get("admitted_evidence_ids") or ())
        exec_ctx: ExecutionContext = ctx["execution_context"]
        idea_client = self.stage_adapters.get("idea_client") or self.author_client
        ideation_client = _wrap_ideation_client(idea_client, engine=self, branch_id=branch["branch_id"])
        num_ideas = max(1, int(self.config.get("initial_ideas", 4)))
        admitted_evidence: list[dict[str, Any]] = []
        for eid in admitted_ids:
            try:
                admitted_evidence.append(self.research._evidence(str(eid)))
            except FrameworkError:
                admitted_evidence.append({"evidence_id": str(eid)})
        world_state_summary = ctx.get("world_state_summary")
        ideation_contract: Mapping[str, Any] = contract
        if isinstance(world_state_summary, Mapping):
            failed_constraints = [
                dict(item)
                for item in (world_state_summary.get("failed_branch_constraints") or ())
                if isinstance(item, Mapping)
            ]
            if failed_constraints:
                ideation_contract = dict(contract)
                ideation_contract["failed_branch_constraints"] = failed_constraints[-6:]
        candidates = await ideation.agenerate_divergent_ideas(
            ideation_client,
            ideation_contract,
            contradictions,
            admitted_evidence,
            num_candidates=num_ideas,
            job_prefix=f"job-ideation-{self.execution_id}-{branch['branch_id']}",
        )
        llm_calls = len(candidates)
        kept, _rejected = ideation.proximity_dedup(candidates, threshold=PROXIMITY_THRESHOLD)
        pool = kept or candidates
        tournament: dict[str, Any] = {}
        ranked = list(pool)
        if len(pool) >= 2:
            tournament = await ideation.apairwise_elo_tournament(
                ideation_client,
                pool,
                job_prefix=f"job-elo-{self.execution_id}-{branch['branch_id']}",
            )
            llm_calls += len(tournament.get("matches") or ())
            ranked = list(tournament.get("ranked_candidates") or pool)
        top_idea = ranked[0]
        if self.config.get("enable_evolution", True):
            evolved = await ideation.aevolve_top_candidates(
                ideation_client,
                [top_idea],
                tournament.get("ratings"),
                contradictions,
                job_prefix=f"job-evolve-{self.execution_id}-{branch['branch_id']}",
            )
            llm_calls += 1
            if evolved:
                top_idea = evolved[0]

        def _build_idea_payload(cand_obj: Any) -> dict[str, Any]:
            top_dict = cand_obj.model_dump(mode="json") if hasattr(cand_obj, "model_dump") else dict(cand_obj)
            title = str(top_dict.get("title") or "").strip()
            mechanism = str(top_dict.get("mechanism") or "").strip()
            prediction = str(top_dict.get("prediction") or "").strip()
            falsifier = str(top_dict.get("falsifier") or "").strip()
            scope_rqs = list(contract["payload"].get("scope_rq_ids") or ())
            raw_rqs = list(top_dict.get("rq_ids") or ())
            rq_ids = [r for r in raw_rqs if r in set(scope_rqs)] or scope_rqs
            gap_id = str(top_dict.get("gap_id") or f"gap-{digest([self.execution_id, title])[:12]}")
            ev_subset = self._admitted_evidence_subset(
                list(top_dict.get("evidence_ids") or ()),
                fallback_ids=admitted_ids,
                referenced_texts=(title, mechanism, prediction, falsifier),
                limit=16,
            )
            candidate_payload = {
                "title": title,
                "gap_id": gap_id,
                "operator": str(top_dict.get("operator") or "novel_mechanism"),
                "mechanism": mechanism,
                "prediction": prediction,
                "falsifier": falsifier,
                "evidence_ids": ev_subset,
                "rq_ids": rq_ids,
            }
            validated = P2IdeaDraft.model_validate(candidate_payload).model_dump(mode="json", exclude_none=True)
            gap_stamp = now()
            gap_dict = {
                "gap_id": gap_id,
                "motif": "contradiction_or_open_question",
                "claim": mechanism,
                "evidence_ids": ev_subset,
                "mechanism_ids": [],
                "conditions": [],
                "reason": "Stage 3 ideation gap",
                "rq_ids": rq_ids,
                "status": "proposed",
                "created_at": gap_stamp,
            }
            mat_key = f"material:gap:{gap_id}"
            with transaction(self.conn):
                if has_table(self.conn, "research_commands") and not row(
                    self.conn,
                    "SELECT 1 FROM research_commands WHERE idempotency_key=?",
                    (mat_key,),
                ):
                    mat_payload = {"material_kind": "gap", "material_id": gap_id, "data": gap_dict}
                    self.conn.execute(
                        "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (
                            mat_key,
                            digest(mat_payload),
                            "research_material",
                            str(self.execution_id or "@stage3"),
                            canonical(mat_payload),
                            gap_stamp,
                        ),
                    )
                if has_table(self.conn, "events") and self.execution_id:
                    from . import research_rounds as _rr

                    active_rid = _rr.active_id(self.conn)
                    if active_rid:
                        mat_hash = digest(
                            {
                                k: gap_dict[k]
                                for k in ("motif", "claim", "evidence_ids", "mechanism_ids", "conditions", "reason", "rq_ids")
                                if k in gap_dict
                            }
                        )
                        motiv_payload = canonical(
                            {
                                "round_id": active_rid,
                                "execution_id": self.execution_id,
                                "job_id": self.execution_id,
                                "material_sha256": mat_hash,
                            }
                        )
                        self.conn.execute(
                            "INSERT INTO events(paper_id, kind, reference, payload, created_at) VALUES(?,?,?,?,?)",
                            ("research", "research_motivation_proposed", gap_id, motiv_payload, gap_stamp),
                        )
                if has_table(self.conn, "p2_gaps") and not row(
                    self.conn,
                    "SELECT gap_id FROM p2_gaps WHERE gap_id=?",
                    (gap_id,),
                ):
                    self.conn.execute(
                        "INSERT INTO p2_gaps(gap_id, motif, claim, evidence_ids, mechanism_ids, conditions, reason, rq_ids, status, created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            gap_id,
                            "contradiction_or_open_question",
                            mechanism,
                            json.dumps(ev_subset),
                            json.dumps([]),
                            json.dumps([]),
                            "Stage 3 ideation gap",
                            json.dumps(rq_ids),
                            "proposed",
                            gap_stamp,
                        ),
                    )
            return {
                "title": validated["title"],
                "gap_id": validated["gap_id"],
                "operator": validated["operator"],
                "mechanism": validated["mechanism"],
                "prediction": validated["prediction"],
                "falsifier": validated["falsifier"],
                "evidence_ids": list(validated.get("evidence_ids") or ()),
                "rq_ids": list(validated.get("rq_ids") or ()),
            }

        novelty_client = (
            self.stage_adapters.get("novelty_client")
            or self.search_client
            or (build_default_multi_search_client() if self.mode == "live" else None)
        )
        scope_rqs = list(contract["payload"].get("scope_rq_ids") or ())
        max_revs = self._default_max_local_revisions("stage_3")

        def _summarize_candidate_lesson(
            cand_rank: int,
            cand_payload: Mapping[str, Any],
            cand_pf_failed: bool,
            cand_pf_res: Mapping[str, Any],
            cand_rev: Mapping[str, Any],
        ) -> dict[str, Any]:
            if cand_pf_failed:
                pf_fb = self._format_preflight_feedback(cand_pf_res)
                return {
                    "rank": cand_rank,
                    "title": str(cand_payload.get("title") or "")[:160],
                    "outcome": "preflight_blocked",
                    "blocking_reasons": list(pf_fb.get("blocking_reasons") or ())[:6],
                    "required_changes": list(pf_fb.get("required_changes") or ())[:6],
                }
            rev_fb = self._extract_review_revision_feedback(cand_rev) if isinstance(cand_rev, Mapping) else {}
            req_changes: list[str] = []
            for finding in rev_fb.get("non_pass_findings") or ():
                if not isinstance(finding, Mapping):
                    continue
                for ch in finding.get("required_changes") or ():
                    cs = str(ch or "").strip()
                    if cs and cs not in req_changes:
                        req_changes.append(cs[:200])
            return {
                "rank": cand_rank,
                "title": str(cand_payload.get("title") or "")[:160],
                "outcome": str((cand_rev or {}).get("status") or "failed"),
                "blocking_reasons": list(rev_fb.get("blocking_reasons") or ())[:6],
                "required_changes": req_changes[:6],
            }

        async def _evaluate_idea_candidate(
            cand_obj: Any,
            *,
            cand_rank: int,
            prior_lessons: Sequence[Mapping[str, Any]] = (),
        ) -> dict[str, Any]:
            nonlocal llm_calls
            cand_tag = "" if cand_rank == 1 else f"-c{cand_rank}"
            cand_payload = _build_idea_payload(cand_obj)
            if self._is_reopen_target(branch, checkpoint, "stage_3"):
                async def _retry_idea(_feedback: dict[str, Any]) -> dict[str, Any]:
                    nonlocal llm_calls
                    evolved_retry = await ideation.aevolve_top_candidates(
                        ideation_client,
                        [cand_obj],
                        tournament.get("ratings"),
                        contradictions,
                        job_prefix=f"job-evolve-retry{cand_tag}-{self.execution_id}-{branch['branch_id']}",
                    )
                    llm_calls += 1
                    cand = evolved_retry[0] if evolved_retry else cand_obj
                    return _build_idea_payload(cand)

                nov_res = await self._run_reopen_novelty_gate(
                    cand_payload,
                    branch=branch,
                    checkpoint=checkpoint,
                    retry_author_fn=_retry_idea,
                    record_abandoned_on_reject=(cand_rank == 1),
                )
                if nov_res.get("abandoned") or not nov_res.get("accepted"):
                    return {
                        "novelty_rejected": True,
                        "novelty": nov_res,
                    }
                if isinstance(nov_res.get("candidate"), Mapping):
                    cand_payload = dict(nov_res["candidate"])

            cand_ver = self._create_prospective_version(
                kind="idea",
                artifact_id=branch["artifact_id"],
                contract_version=contract["version_id"],
                dependencies=(),
                payload=cand_payload,
                exec_ctx=exec_ctx,
                reason="Stage 3 ideation" if cand_rank == 1 else f"Stage 3 runner-up candidate #{cand_rank}",
                admitted_evidence_ids=admitted_ids,
            )
            if cand_rank >= 2 and cand_ver.get("unchanged"):
                return {"skipped_duplicate": True}

            if novelty_client is not None:
                extractor_family = self._resolve_extractor_family()
                novelty_job_id = f"job-novelty{cand_tag}-{self.execution_id}-{branch['branch_id']}"
                has_verifier_db = self.verifier_client is not None and getattr(self.verifier_client, "db", None) is not None
                if has_verifier_db:
                    self._ensure_stage_job(
                        novelty_job_id,
                        kind="novelty_search",
                        phase="ideation",
                        payload={
                            "branch_id": branch["branch_id"],
                            "lineage_id": branch["lineage_id"],
                            "artifact_id": branch["artifact_id"],
                            "version_id": cand_ver["version_id"],
                            "candidate_rank": cand_rank,
                        },
                    )
                novelty_rel_client = self.fast_extract_client if self.mode == "live" else None
                novelty_rel_job_id = f"job-novelty-rel{cand_tag}-{self.execution_id}-{branch['branch_id']}"
                has_rel_db = novelty_rel_client is not None and getattr(novelty_rel_client, "db", None) is not None
                if has_rel_db:
                    self._ensure_stage_job(
                        novelty_rel_job_id,
                        kind="scout_abstract_relevance",
                        phase="ideation",
                        payload={
                            "branch_id": branch["branch_id"],
                            "version_id": cand_ver["version_id"],
                            "candidate_rank": cand_rank,
                        },
                    )
                try:
                    novelty_max_papers = int(
                        self.config.get(
                            "novelty_max_papers",
                            1 if self.execution_profile == "linear_fast" else 2,
                        )
                    )
                    novelty_res = await arun_targeted_novelty_search(
                        self.conn,
                        cand_obj,
                        max_papers=max(1, novelty_max_papers),
                        search_client=novelty_client,
                        admission_runner=self.admission_runner,
                        model_config=self.model_config,
                        parser_config=self.parser_config,
                        verifier_client=self.verifier_client,
                        relevance_client=novelty_rel_client,
                        relevance_job_id=novelty_rel_job_id,
                        extractor_family=extractor_family,
                        mode=self.mode,
                        budget_microusd=self.budget_microusd,
                        job_id=novelty_job_id,
                        workspace=self.workspace if (self.mode == "live" or self.admission_runner is not None) else None,
                        lineage_id=branch["lineage_id"],
                        branch_id=branch["branch_id"],
                        artifact_id=branch["artifact_id"],
                        version_id=cand_ver["version_id"],
                    )
                except Exception as exc:
                    if has_rel_db:
                        self._finish_stage_job(novelty_rel_job_id, status="failed", error=exc)
                    if has_verifier_db:
                        self._finish_stage_job(novelty_job_id, status="failed", error=exc)
                    raise
                if has_rel_db:
                    self._finish_stage_job(
                        novelty_rel_job_id,
                        status="done",
                        result={"excluded": len((novelty_res or {}).get("relevance_exclusions") or ())},
                    )
                if has_verifier_db:
                    self._finish_stage_job(novelty_job_id, status="done", result=novelty_res.get("entailment"))
                llm_calls += int((novelty_res or {}).get("llm_calls", 0))

            cand_pf_res = preflight.validate_preflight_v2(
                "idea",
                cand_payload,
                packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence},
                raise_on_block=False,
            )
            cand_pf_failed = cand_pf_res.get("status") == "blocked"

            async def _revise_idea_once(feedback: Mapping[str, Any], *, job_suffix: str) -> dict[str, Any]:
                nonlocal llm_calls
                grounding_ctx = self._authoring_grounding_context(
                    stage_kind="idea",
                    contract=contract,
                    admitted_evidence=admitted_evidence,
                    upstream_version=None,
                    world_state_summary=world_state_summary,
                )
                idea_rev_system = (
                    authoring.GROUNDED_AUTHOR_SYSTEM
                    + "\nStage 3 (Idea Revision): Revise the candidate idea strictly to resolve every item in "
                    "review_feedback (covering all required research questions in questions and respecting "
                    "user_constraints and exclusion) while keeping gap_id and operator fixed, preserving the core "
                    "falsifiable mechanism, and citing only supplied evidence_ids."
                    + _REVISION_HYGIENE_GUIDANCE
                )

                def _validate_revised_idea(raw_out: Any) -> dict[str, Any]:
                    if not isinstance(raw_out, Mapping):
                        raise FrameworkError("invalid_scientific_payload", "Idea revision payload must be a JSON object")
                    merged = dict(raw_out)
                    merged["gap_id"] = cand_payload["gap_id"]
                    merged["operator"] = cand_payload["operator"]
                    raw_rqs = list(merged.get("rq_ids") or ())
                    merged["rq_ids"] = [r for r in raw_rqs if r in set(scope_rqs)] or scope_rqs
                    merged["evidence_ids"] = self._admitted_evidence_subset(
                        list(merged.get("evidence_ids") or ()),
                        fallback_ids=list(cand_payload.get("evidence_ids") or ()) + list(admitted_ids),
                        referenced_texts=(
                            str(merged.get("title") or ""),
                            str(merged.get("mechanism") or ""),
                            str(merged.get("prediction") or ""),
                            str(merged.get("falsifier") or ""),
                        ),
                        limit=16,
                    )
                    validated = P2IdeaDraft.model_validate(merged).model_dump(mode="json", exclude_none=True)
                    return {
                        "title": validated["title"],
                        "gap_id": validated["gap_id"],
                        "operator": validated["operator"],
                        "mechanism": validated["mechanism"],
                        "prediction": validated["prediction"],
                        "falsifier": validated["falsifier"],
                        "evidence_ids": list(validated.get("evidence_ids") or ()),
                        "rq_ids": list(validated.get("rq_ids") or ()),
                    }

                user_rev_payload: dict[str, Any] = {
                    "stage": "idea",
                    "topic": contract["payload"]["topic"],
                    "idea": cand_payload,
                    "previous_draft": cand_payload,
                    "review_feedback": dict(feedback),
                    "evidence_ids": admitted_ids,
                    **grounding_ctx,
                }
                if prior_lessons:
                    user_rev_payload["prior_candidate_lessons"] = [dict(x) for x in prior_lessons[-4:]]
                llm_calls += 1
                return await self._invoke_author_json(
                    idea_client,
                    idea_rev_system,
                    user_rev_payload,
                    job_id=f"job-stage3-{job_suffix}-{self.execution_id}-{branch['branch_id']}",
                    kind="p2_idea_revision",
                    phase="ideation",
                    branch_id=branch["branch_id"],
                    validator=_validate_revised_idea,
                    allow_truncation_retry=True,
                )

            if cand_pf_failed and self.mode == "live" and max_revs > 0:
                pf_feedback = self._format_preflight_feedback(cand_pf_res)
                if self._can_local_stage_revise(
                    stage="stage_3",
                    rev={"status": "blocked", "blocking_reasons": pf_feedback["blocking_reasons"]},
                    stage_author_calls=llm_calls,
                ):
                    pf_suffix = "pf-1" if cand_rank == 1 else f"c{cand_rank}-pf-1"
                    revised_payload = await _revise_idea_once(pf_feedback, job_suffix=pf_suffix)
                    ver_pf = self._create_prospective_version(
                        kind="idea",
                        artifact_id=branch["artifact_id"],
                        contract_version=contract["version_id"],
                        dependencies=(),
                        payload=revised_payload,
                        exec_ctx=exec_ctx,
                        reason=(
                            "Stage 3 local preflight revision #1"
                            if cand_rank == 1
                            else f"Stage 3 candidate #{cand_rank} local preflight revision #1"
                        ),
                        admitted_evidence_ids=admitted_ids,
                    )
                    if not ver_pf.get("unchanged"):
                        cand_payload = revised_payload
                        cand_ver = ver_pf
                        cand_pf_res = preflight.validate_preflight_v2(
                            "idea",
                            cand_payload,
                            packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence},
                            raise_on_block=False,
                        )
                        cand_pf_failed = cand_pf_res.get("status") == "blocked"

            cand_rev: dict[str, Any] = {}
            if not cand_pf_failed:
                cand_rev = await self._areview_version(cand_ver, stage="stage_3", exec_ctx=exec_ctx)
                if max_revs > 0 and self._can_local_stage_revise(stage="stage_3", rev=cand_rev, stage_author_calls=llm_calls):
                    prev_sig = self._review_non_pass_signature(cand_rev)
                    stagnant_streak = 0
                    for rev_idx in range(max_revs):
                        if not self._can_local_stage_revise(stage="stage_3", rev=cand_rev, stage_author_calls=llm_calls):
                            break
                        rev_suffix = f"rev-{rev_idx + 1}" if cand_rank == 1 else f"c{cand_rank}-rev-{rev_idx + 1}"
                        revised_payload = await _revise_idea_once(
                            self._extract_review_revision_feedback(cand_rev),
                            job_suffix=rev_suffix,
                        )
                        ver_v2 = self._create_prospective_version(
                            kind="idea",
                            artifact_id=branch["artifact_id"],
                            contract_version=contract["version_id"],
                            dependencies=(),
                            payload=revised_payload,
                            exec_ctx=exec_ctx,
                            reason=(
                                f"Stage 3 local review revision #{rev_idx + 1}"
                                if cand_rank == 1
                                else f"Stage 3 candidate #{cand_rank} local review revision #{rev_idx + 1}"
                            ),
                            admitted_evidence_ids=admitted_ids,
                        )
                        if ver_v2.get("unchanged"):
                            break
                        cand_payload = revised_payload
                        cand_ver = ver_v2
                        cand_pf_res = preflight.validate_preflight_v2(
                            "idea",
                            cand_payload,
                            packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence},
                            raise_on_block=False,
                        )
                        cand_pf_failed = cand_pf_res.get("status") == "blocked"
                        if cand_pf_failed:
                            cand_rev = {}
                            break
                        cand_rev = await self._areview_version(cand_ver, stage="stage_3", exec_ctx=exec_ctx)
                        curr_sig = self._review_non_pass_signature(cand_rev)
                        is_stagnant, stagnant_streak = self._is_local_revision_stagnant(
                            prev_sig, curr_sig, stagnant_streak
                        )
                        prev_sig = curr_sig
                        if is_stagnant:
                            break
            return {
                "version": cand_ver,
                "payload": cand_payload,
                "preflight": cand_pf_res,
                "preflight_failed": cand_pf_failed,
                "review": cand_rev,
            }

        first_eval = await _evaluate_idea_candidate(top_idea, cand_rank=1)
        if first_eval.get("novelty_rejected"):
            return {
                "novelty_rejected": True,
                "novelty": first_eval["novelty"],
                "llm_calls": llm_calls,
                "_novelty_checked": True,
            }

        ver = first_eval["version"]
        payload = first_eval["payload"]
        preflight_res = first_eval["preflight"]
        preflight_failed = bool(first_eval["preflight_failed"])
        rev: dict[str, Any] = dict(first_eval.get("review") or {})
        selected_rank = 1
        candidate_attempts: list[dict[str, Any]] = [
            {
                "rank": 1,
                "title": str(payload.get("title") or "")[:160],
                "outcome": "preflight_blocked" if preflight_failed else str(rev.get("status") or "unknown"),
            }
        ]

        # Tier 2: Automatic runner-up candidate fallback from the Stage 3 Elo pool when Rank #1 fails scientifically.
        should_try_runner_ups = (
            (preflight_failed or rev.get("status") not in {"pass", "unavailable"})
            and len(ranked) > 1
            and not self._should_stop()
        )
        if should_try_runner_ups:
            default_fallbacks = 1 if self.execution_profile == "linear_fast" else 2
            max_fallbacks = max(0, int(self.config.get("stage3_runner_up_fallbacks", default_fallbacks)))
            prior_lessons: list[dict[str, Any]] = [
                _summarize_candidate_lesson(1, payload, preflight_failed, preflight_res, rev)
            ]
            review_seats = (
                research_policy.reviewer_count("idea", research_policy.LEGACY_POLICY)
                if self.reviewers
                else 1
            )
            runner_up_est = (1 if novelty_client is not None else 0) + review_seats
            for cand_rank, runner_up in enumerate(ranked[1 : 1 + max_fallbacks], start=2):
                if self._should_stop():
                    break
                if not self._linear_fast_can_afford(
                    stage="stage_3",
                    stage_author_calls=llm_calls,
                    extra_calls=runner_up_est,
                ):
                    break
                next_eval = await _evaluate_idea_candidate(
                    runner_up,
                    cand_rank=cand_rank,
                    prior_lessons=prior_lessons,
                )
                if next_eval.get("skipped_duplicate") or next_eval.get("novelty_rejected"):
                    candidate_attempts.append(
                        {
                            "rank": cand_rank,
                            "title": str(getattr(runner_up, "title", "") if hasattr(runner_up, "title") else (runner_up.get("title") if isinstance(runner_up, Mapping) else ""))[:160],
                            "outcome": "skipped_duplicate" if next_eval.get("skipped_duplicate") else "novelty_rejected",
                        }
                    )
                    continue
                cand_ver = next_eval["version"]
                cand_payload = next_eval["payload"]
                cand_pf_res = next_eval["preflight"]
                cand_pf_failed = bool(next_eval["preflight_failed"])
                cand_rev = dict(next_eval.get("review") or {})
                cand_outcome = "preflight_blocked" if cand_pf_failed else str(cand_rev.get("status") or "unknown")
                candidate_attempts.append(
                    {
                        "rank": cand_rank,
                        "title": str(cand_payload.get("title") or "")[:160],
                        "outcome": cand_outcome,
                    }
                )
                if not cand_pf_failed and cand_rev.get("status") == "pass":
                    ver = cand_ver
                    payload = cand_payload
                    preflight_res = cand_pf_res
                    preflight_failed = False
                    rev = cand_rev
                    selected_rank = cand_rank
                    break
                if cand_rev.get("status") == "unavailable":
                    ver = cand_ver
                    payload = cand_payload
                    preflight_res = cand_pf_res
                    preflight_failed = cand_pf_failed
                    rev = cand_rev
                    selected_rank = cand_rank
                    break
                if preflight_failed and not cand_pf_failed:
                    ver = cand_ver
                    payload = cand_payload
                    preflight_res = cand_pf_res
                    preflight_failed = False
                    rev = cand_rev
                    selected_rank = cand_rank
                prior_lessons.append(
                    _summarize_candidate_lesson(cand_rank, cand_payload, cand_pf_failed, cand_pf_res, cand_rev)
                )

        grounding = design_oversight.novelty_grounding_status(
            self.conn,
            {**ver, "lineage_id": branch["lineage_id"]},
        )
        score_metrics: dict[str, Any] = {
            "novelty_verified": bool(grounding.get("novelty_verified")),
            "preflight_score": 0.0 if preflight_failed else 1.0,
        }
        if rev:
            score_metrics["review_score"] = 5.0 if rev.get("status") == "pass" else 0.0
        if tournament.get("rankings"):
            rank_idx = min(max(0, selected_rank - 1), len(tournament["rankings"]) - 1)
            sel_elo = tournament["rankings"][rank_idx].get("elo")
            if sel_elo is not None:
                score_metrics["elo_score"] = float(sel_elo)
        if pool:
            _elo_by_idx = dict(tournament.get("scores_by_index") or {})
            _wins: dict[int, int] = {}
            _losses: dict[int, int] = {}
            _ties: dict[int, int] = {}
            _match_notes: list[dict[str, Any]] = []
            def _pool_title(idx: Any) -> str:
                if isinstance(idx, int) and 0 <= idx < len(pool):
                    item = pool[idx]
                    return str(item.get("title", "") if isinstance(item, Mapping) else getattr(item, "title", ""))[:140]
                return ""

            for _m in (tournament.get("matches") or ()):
                _presented = _m.get("presented_order") or _m.get("pair")
                _ai = _m.get("a_index")
                _bi = _m.get("b_index")
                if _ai is None and isinstance(_presented, (list, tuple)) and len(_presented) == 2:
                    _ai = _presented[0]
                if _bi is None and isinstance(_presented, (list, tuple)) and len(_presented) == 2:
                    _bi = _presented[1]
                _w = _m.get("winner") if _m.get("winner") is not None else _m.get("presented_winner")
                if _w == "A" and _ai is not None and _bi is not None:
                    _wins[_ai] = _wins.get(_ai, 0) + 1
                    _losses[_bi] = _losses.get(_bi, 0) + 1
                elif _w == "B" and _ai is not None and _bi is not None:
                    _wins[_bi] = _wins.get(_bi, 0) + 1
                    _losses[_ai] = _losses.get(_ai, 0) + 1
                elif _w == "tie" and _ai is not None and _bi is not None:
                    _ties[_ai] = _ties.get(_ai, 0) + 1
                    _ties[_bi] = _ties.get(_bi, 0) + 1
                _match_notes.append({
                    "a_title": _pool_title(_ai),
                    "b_title": _pool_title(_bi),
                    "winner": _w,
                    "rationale": str(_m.get("rationale") or "")[:360],
                })
            _order = [r["index"] for r in (tournament.get("rankings") or ())] or list(range(len(pool)))
            _cand_summaries: list[dict[str, Any]] = []
            for _rank, _idx in enumerate(_order[:8], start=1):
                _c = pool[_idx]
                _cd = _c.model_dump(mode="json") if hasattr(_c, "model_dump") else dict(_c)
                _cand_summaries.append({
                    "rank": _rank,
                    "selected": _rank == selected_rank,
                    "title": str(_cd.get("title") or "")[:200],
                    "operator": str(_cd.get("operator") or ""),
                    "mechanism": str(_cd.get("mechanism") or "")[:500],
                    "prediction": str(_cd.get("prediction") or "")[:300],
                    "falsifier": str(_cd.get("falsifier") or "")[:300],
                    "elo": round(float(_elo_by_idx[_idx]), 1) if _idx in _elo_by_idx else None,
                    "wins": _wins.get(_idx, 0),
                    "losses": _losses.get(_idx, 0),
                    "ties": _ties.get(_idx, 0),
                })
            score_metrics["ideation_summary"] = {
                "generated_count": len(candidates),
                "dedup_kept_count": len(pool),
                "matches_count": len(tournament.get("matches") or ()),
                "evolved": bool(self.config.get("enable_evolution", True)),
                "selected_rank": selected_rank,
                "candidate_attempts": candidate_attempts,
                "promoted_title": str(payload.get("title") or "")[:200],
                "candidates": _cand_summaries,
                "matches": _match_notes[:12],
            }
        return {
            "version": ver,
            "preflight": preflight_res,
            "preflight_failed": preflight_failed,
            "review": rev,
            "llm_calls": llm_calls,
            "score_metrics": score_metrics,
            "_novelty_checked": True,
        }

    def _authoring_grounding_context(
        self,
        *,
        stage_kind: str,
        contract: Mapping[str, Any],
        admitted_evidence: Sequence[Mapping[str, Any]],
        upstream_version: Mapping[str, Any] | None = None,
        world_state_summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Project contract scope, constraints, evidence summaries, and inherited due requirements for stage authors."""
        cp = contract.get("payload") or {}
        scope_rqs = list(cp.get("scope_rq_ids") or ())
        allowed_rqs = set(scope_rqs)
        questions: list[dict[str, Any]] = []
        for q in cp.get("questions") or ():
            if not isinstance(q, Mapping):
                continue
            rq_id = q.get("rq_id")
            if allowed_rqs and rq_id not in allowed_rqs:
                continue
            questions.append(dict(q))

        paper_ids = sorted(
            {
                str(ev.get("paper_id") or "").strip()
                for ev in list(admitted_evidence)[:24]
                if isinstance(ev, Mapping) and str(ev.get("paper_id") or "").strip()
            }
        )
        paper_meta_by_id: dict[str, dict[str, Any]] = {}
        if paper_ids and has_table(self.conn, "papers"):
            marks = ",".join("?" for _ in paper_ids)
            for prow in rows(
                self.conn,
                f"SELECT paper_id, title FROM papers WHERE paper_id IN ({marks})",
                tuple(paper_ids),
            ):
                pid = str(prow.get("paper_id") or "").strip()
                if pid:
                    paper_meta_by_id[pid] = {"paper_id": pid, "title": str(prow.get("title") or "").strip()}
        if paper_ids and has_table(self.conn, "scout_hits"):
            marks = ",".join("?" for _ in paper_ids)
            for hrow in rows(
                self.conn,
                f"SELECT admitted_paper_id, title, authors, year FROM scout_hits WHERE admitted_paper_id IN ({marks})",
                tuple(paper_ids),
            ):
                pid = str(hrow.get("admitted_paper_id") or "").strip()
                if not pid:
                    continue
                meta = paper_meta_by_id.setdefault(pid, {"paper_id": pid, "title": ""})
                if not meta.get("title") and hrow.get("title"):
                    meta["title"] = str(hrow["title"]).strip()
                if hrow.get("authors") and not meta.get("authors"):
                    meta["authors"] = str(hrow["authors"]).strip()
                if hrow.get("year") and not meta.get("year"):
                    meta["year"] = hrow["year"]

        paper_directory: list[dict[str, Any]] = []
        for pid in paper_ids:
            meta = paper_meta_by_id.get(pid) or {"paper_id": pid, "title": ""}
            title = str(meta.get("title") or "").strip()
            authors = str(meta.get("authors") or "").strip()
            year = meta.get("year")
            first_author = ""
            if authors:
                first_chunk = authors.split(",")[0].split(";")[0].strip()
                parts = first_chunk.split()
                if parts:
                    first_author = parts[-1]
            short_title = title[:80].rstrip(" .:") if title else pid
            if first_author and year:
                label = f"{first_author} et al. ({year}, {short_title})"
            elif first_author:
                label = f"{first_author} et al. ({short_title})"
            elif year:
                label = f"{short_title} ({year})"
            else:
                label = short_title
            meta["citation_label"] = label
            paper_meta_by_id[pid] = meta
            dir_entry: dict[str, Any] = {
                "paper_id": pid,
                "citation_label": label,
                "title": title or pid,
            }
            if authors:
                dir_entry["authors"] = authors[:120]
            if year:
                dir_entry["year"] = year
            paper_directory.append(dir_entry)

        compact_evidence: list[dict[str, Any]] = []
        for ev in list(admitted_evidence)[:24]:
            if not isinstance(ev, Mapping):
                continue
            item: dict[str, Any] = {"evidence_id": str(ev.get("evidence_id") or "")}
            pid = str(ev.get("paper_id") or "").strip()
            if pid:
                item["paper_id"] = pid
                if pid in paper_meta_by_id:
                    item["citation_label"] = paper_meta_by_id[pid]["citation_label"]
            if ev.get("kind"):
                item["kind"] = str(ev["kind"])
            if ev.get("claim"):
                item["claim"] = str(ev["claim"])[:280]
            if ev.get("quote"):
                item["quote"] = str(ev["quote"])[:220]
            if item["evidence_id"]:
                compact_evidence.append(item)

        inherited_by_id: dict[str, dict[str, Any]] = {}
        if isinstance(upstream_version, Mapping):
            for req in upstream_version.get("requirements") or ():
                if isinstance(req, Mapping) and req.get("requirement_id"):
                    inherited_by_id[str(req["requirement_id"])] = dict(req)
            up_vid = upstream_version.get("version_id")
            if up_vid:
                try:
                    elig = self.research.eligibility(str(up_vid))
                except FrameworkError:
                    elig = {}
                for req in (elig or {}).get("carried_limits") or ():
                    if isinstance(req, Mapping) and req.get("requirement_id"):
                        inherited_by_id.setdefault(str(req["requirement_id"]), dict(req))

        due_requirements: list[dict[str, Any]] = []
        upcoming_requirements: list[dict[str, Any]] = []
        order = list(TRANSITIONS.values())
        current_transition = TRANSITIONS.get(stage_kind)
        current_idx = order.index(current_transition) if current_transition in order else len(order) - 1
        for rid in sorted(inherited_by_id):
            req = inherited_by_id[rid]
            entry: dict[str, Any] = {
                "requirement_id": rid,
                "required_by": req.get("required_by"),
                "text": str(req.get("text") or ""),
            }
            if req.get("verification_stage"):
                entry["verification_stage"] = req["verification_stage"]
            req_by = req.get("required_by")
            if req_by in order and order.index(req_by) <= current_idx:
                due_requirements.append(entry)
            else:
                upcoming_requirements.append(entry)

        out: dict[str, Any] = {}
        if cp.get("problem_scope"):
            out["problem_scope"] = cp["problem_scope"]
        if questions:
            out["questions"] = questions
        if cp.get("validation_requirements"):
            out["validation_requirements"] = list(cp["validation_requirements"])
        if cp.get("user_constraints"):
            out["user_constraints"] = list(cp["user_constraints"])
        if cp.get("exclusion"):
            out["exclusion"] = list(cp["exclusion"])
        if paper_directory:
            out["paper_directory"] = paper_directory
        if compact_evidence:
            out["admitted_evidence"] = compact_evidence
        if due_requirements:
            out["due_requirements"] = due_requirements
        if upcoming_requirements:
            out["upcoming_requirements"] = upcoming_requirements
        if isinstance(world_state_summary, Mapping):
            failed_constraints = [
                dict(item)
                for item in (world_state_summary.get("failed_branch_constraints") or ())
                if isinstance(item, Mapping)
            ]
            if failed_constraints:
                out["failed_branch_constraints"] = failed_constraints[-6:]
        return out

    @staticmethod
    def _format_preflight_feedback(preflight_res: Mapping[str, Any]) -> dict[str, Any]:
        """Format preflight_v2 blocking_issues into structured local author revision feedback."""
        raw_issues = list(
            preflight_res.get("blocking_issues")
            or preflight_res.get("errors")
            or preflight_res.get("blocking_reasons")
            or ()
        )
        formatted = [
            (
                f"[{item.get('field') or item.get('kind') or 'preflight'}] "
                f"{item.get('reason') or item.get('message') or item}"
            )
            if isinstance(item, Mapping)
            else str(item)
            for item in raw_issues
        ]
        blockers = formatted or ["preflight_blocked"]
        return {
            "status": "preflight_blocked",
            "blocking_reasons": blockers,
            "required_changes": [f"Fix preflight blocker: {issue}" for issue in blockers],
        }

    @staticmethod
    def _extract_review_revision_feedback(rev: Mapping[str, Any]) -> dict[str, Any]:
        """Extract concrete non-pass reviewer findings and required changes for bounded local revision."""
        findings: list[dict[str, Any]] = []
        items = rev.get("items")
        if isinstance(items, Mapping):
            for criterion, entry in items.items():
                if not isinstance(entry, Mapping) or entry.get("passed") is True:
                    continue
                verdicts: list[str] = []
                reasons: list[str] = []
                changes: list[str] = []
                for vote in entry.get("votes") or ():
                    if not isinstance(vote, Mapping) or vote.get("verdict") == "pass":
                        continue
                    v = str(vote.get("verdict") or "")
                    if v and v not in verdicts:
                        verdicts.append(v)
                    r = str(vote.get("reason") or "").strip()
                    if r and r not in reasons:
                        reasons.append(r[:360])
                    for ch in vote.get("required_changes") or ():
                        cs = str(ch or "").strip()
                        if cs and cs not in changes:
                            changes.append(cs[:320])
                findings.append({
                    "criterion": str(criterion),
                    "verdicts": verdicts,
                    "reasons": reasons[:3],
                    "required_changes": changes[:8],
                })
        return {
            "status": rev.get("status"),
            "blocking_reasons": list(rev.get("blocking_reasons") or ()),
            "open_requirements": list(rev.get("open_requirements") or ()),
            "non_pass_findings": findings,
        }

    def _default_max_local_revisions(self, stage: str) -> int:
        if "max_local_stage_revisions" in self.config and self.config["max_local_stage_revisions"] is not None:
            return max(0, int(self.config["max_local_stage_revisions"]))
        return DEFAULT_MAX_LOCAL_STAGE_REVISIONS

    @staticmethod
    def _review_non_pass_signature(rev: Mapping[str, Any] | None) -> tuple[str, tuple[str, ...]]:
        if not isinstance(rev, Mapping):
            return ("", ())
        status = str(rev.get("status") or "")
        failed: list[str] = []
        items = rev.get("items")
        if isinstance(items, Mapping):
            for crit, entry in items.items():
                if isinstance(entry, Mapping) and entry.get("passed") is not True:
                    failed.append(str(crit))
        if not failed:
            for br in rev.get("blocking_reasons") or ():
                s = str(br or "").strip()
                if s:
                    failed.append(s)
        return (status, tuple(sorted(set(failed))))

    @staticmethod
    def _is_local_revision_stagnant(
        prev_sig: tuple[str, tuple[str, ...]],
        curr_sig: tuple[str, tuple[str, ...]],
        stagnant_streak: int,
    ) -> tuple[bool, int]:
        if curr_sig[0] in {"", "pass", "unavailable"}:
            return False, 0
        if curr_sig == prev_sig and curr_sig[1]:
            next_streak = stagnant_streak + 1
            return next_streak >= 2, next_streak
        return False, 0

    def _linear_fast_stage_0_to_5_max_calls(self) -> int:
        raw = self.config.get("linear_fast_stage_0_to_5_max_calls")
        if raw is None:
            raw = (self.config.get("research_tree") or {}).get("linear_fast_stage_0_to_5_max_calls")
        if raw is not None:
            try:
                val = int(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
        return LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS

    def _linear_fast_stage_5b_extra_max_calls(self) -> int:
        raw = self.config.get("linear_fast_stage_5b_extra_max_calls")
        if raw is None:
            raw = (self.config.get("research_tree") or {}).get("linear_fast_stage_5b_extra_max_calls")
        if raw is not None:
            try:
                val = int(raw)
                if val >= 0:
                    return val
            except (TypeError, ValueError):
                pass
        return LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS

    def _linear_fast_can_afford(self, *, stage: str, stage_author_calls: int, extra_calls: int) -> bool:
        if self.execution_profile != "linear_fast":
            return True
        s0_to_5_cap = self._linear_fast_stage_0_to_5_max_calls()
        s5b_extra_cap = self._linear_fast_stage_5b_extra_max_calls()
        projected = self.total_llm_calls + stage_author_calls + max(0, int(extra_calls))
        if stage == "stage_3":
            # Reserve minimum 4 calls each for Stage 4 and Stage 5 inside Stage 0->5 cap.
            reserve_s4_s5 = 2 * (1 + (
                research_policy.reviewer_count("method", research_policy.LEGACY_POLICY)
                if self.reviewers
                else 1
            ))
            return (projected + reserve_s4_s5) <= s0_to_5_cap
        if stage == "stage_4":
            # Reserve minimum 1 author + 3 review calls for Stage 5 inside Stage 0->5 cap.
            reserve_s5 = 1 + (
                research_policy.reviewer_count("proposal", research_policy.LEGACY_POLICY)
                if self.reviewers
                else 1
            )
            return (projected + reserve_s5) <= s0_to_5_cap
        if stage == "stage_5":
            return projected <= s0_to_5_cap
        if stage == "stage_5b":
            return projected <= (s0_to_5_cap + s5b_extra_cap)
        return True

    def _can_local_stage_revise(
        self,
        *,
        stage: str,
        rev: Mapping[str, Any],
        stage_author_calls: int,
    ) -> bool:
        if self._default_max_local_revisions(stage) <= 0:
            return False
        if self._should_stop():
            return False
        if not isinstance(rev, Mapping) or rev.get("status") not in {"insufficient", "needs_revision", "blocked"}:
            return False
        # Preserve upstream-fork routing when backtracking is enabled.
        routing_summary = rev.get("routing_summary") or repair_routing.summary(rev)
        if routing_summary.get("priority_action") == "upstream_change" and self.limits.max_backtrack_depth > 0:
            return False
        if self.execution_profile == "linear_fast":
            stage_kind = STAGE_TO_KIND[stage]
            review_seats = (
                research_policy.reviewer_count(stage_kind, research_policy.LEGACY_POLICY)
                if self.reviewers
                else 1
            )
            return self._linear_fast_can_afford(
                stage=stage,
                stage_author_calls=stage_author_calls,
                extra_calls=1 + review_seats,
            )
        return True

    async def _default_stage_4(self, _engine: "TreePipelineEngine", ctx: Mapping[str, Any]) -> dict[str, Any]:
        contract = ctx["contract"]
        branch = ctx["branch"]
        checkpoint = ctx.get("checkpoint")
        idea = ctx["idea"]
        admitted_ids = list(ctx.get("admitted_evidence_ids") or ())
        exec_ctx: ExecutionContext = ctx["execution_context"]
        method_client = self.stage_adapters.get("method_client") or self.author_client
        admitted_evidence: list[dict[str, Any]] = []
        for eid in admitted_ids:
            try:
                admitted_evidence.append(self.research._evidence(str(eid)))
            except FrameworkError:
                admitted_evidence.append({"evidence_id": str(eid)})
        grounding_ctx = self._authoring_grounding_context(
            stage_kind="method",
            contract=contract,
            admitted_evidence=admitted_evidence,
            upstream_version=idea,
            world_state_summary=ctx.get("world_state_summary"),
        )
        method_system = (
            authoring.GROUNDED_AUTHOR_SYSTEM
            + "\nStage 4 (Method): Design a concrete, identifiable, falsifiable methodology strictly satisfying "
            "every item in due_requirements, validation_requirements, questions, and user_constraints (including "
            "all hardware, GPU-hour, wall-clock, and cost envelopes). Provide exact mathematical/algorithmic "
            "definitions, calibration/parameterization details, concrete baseline/comparator implementations "
            "grounded in admitted_evidence, and quantitative validation steps. Explicitly name the closest prior "
            "works in third person inside your steps/validation prose using citation_label and (ev-...) from "
            "paper_directory/admitted_evidence (covering at least 2 distinct paper_ids when >=2 papers are admitted). "
            "Explicitly enumerate exact task/benchmark populations or subsets, per-task official metrics, "
            "normalization, and composite or confidence-interval aggregation rules so every central measure is fully "
            "identifiable. Verify dimensional and mathematical consistency of every equation, and ensure every "
            "ablation or control arm holds all non-target factors (such as scheduling, eviction, optimization, or "
            "sampling policy) strictly identical to treatment so causal attribution is unconfounded. Structure the "
            "evaluation into a lean Core Decisive Test of 2-4 decisive arms (primary method, strongest baseline, and "
            "1-2 direct mechanism or failure-mode ablations), deferring secondary sweeps or auxiliary comparators to "
            "conditional extended ablations so downstream Stage 5b experiment plans remain consistent. Cite only "
            "supplied evidence_ids in required_evidence."
        )
        llm_calls = 0

        def _validate_method(raw_out: Any) -> dict[str, Any]:
            if not isinstance(raw_out, Mapping):
                raise FrameworkError("invalid_scientific_payload", "Method payload must be a JSON object")
            model = MethodDraft.model_validate(dict(raw_out))
            return scientific_payload(
                "method",
                model.model_dump(mode="json"),
                admitted_evidence_ids=admitted_ids,
            )

        async def _author_method(
            feedback: dict[str, Any] | None = None,
            *,
            review_feedback: dict[str, Any] | None = None,
            previous_draft: Mapping[str, Any] | None = None,
        ) -> dict[str, Any]:
            nonlocal llm_calls
            llm_calls += 1
            suffix = f"rev-{llm_calls}" if review_feedback else (f"retry-{llm_calls}" if feedback else "1")
            user_payload: dict[str, Any] = {
                "stage": "method",
                "topic": contract["payload"]["topic"],
                "idea": idea["payload"],
                "evidence_ids": admitted_ids,
                **grounding_ctx,
            }
            if feedback:
                user_payload["novelty_feedback"] = feedback
            if review_feedback:
                user_payload["review_feedback"] = review_feedback
            if previous_draft is not None:
                user_payload["previous_draft"] = dict(previous_draft)
            sys_prompt = method_system + (_REVISION_HYGIENE_GUIDANCE if review_feedback else "")
            return await self._invoke_author_json(
                method_client,
                sys_prompt,
                user_payload,
                job_id=f"job-stage4-{self.execution_id}-{branch['branch_id']}-{suffix}",
                kind="policy_author_method",
                phase="method",
                branch_id=branch["branch_id"],
                validator=_validate_method,
                allow_truncation_retry=True,
            )

        payload = await _author_method()
        if self._is_reopen_target(branch, checkpoint, "stage_4"):
            nov_res = await self._run_reopen_novelty_gate(
                payload,
                branch=branch,
                checkpoint=checkpoint,
                retry_author_fn=_author_method,
            )
            if nov_res.get("abandoned") or not nov_res.get("accepted"):
                return {
                    "novelty_rejected": True,
                    "novelty": nov_res,
                    "llm_calls": llm_calls,
                    "_novelty_checked": True,
                }
            if isinstance(nov_res.get("candidate"), Mapping):
                payload = dict(nov_res["candidate"])

        art_id = "research-method-" + digest([self.execution_id, branch["branch_id"], idea["version_id"]])[:20]
        ver = self._create_prospective_version(
            kind="method",
            artifact_id=art_id,
            contract_version=contract["version_id"],
            dependencies=(idea["version_id"],),
            payload=payload,
            exec_ctx=exec_ctx,
            reason="Stage 4 method authoring",
            admitted_evidence_ids=admitted_ids,
        )
        preflight_res = preflight.validate_preflight_v2(
            "method",
            payload,
            packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": [idea]},
            raise_on_block=False,
            enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
        )
        preflight_failed = preflight_res.get("status") == "blocked"
        max_revs = self._default_max_local_revisions("stage_4")
        if preflight_failed and self.mode == "live" and max_revs > 0:
            pf_feedback = self._format_preflight_feedback(preflight_res)
            if self._can_local_stage_revise(
                stage="stage_4",
                rev={"status": "blocked", "blocking_reasons": pf_feedback["blocking_reasons"]},
                stage_author_calls=llm_calls,
            ):
                revised_payload = await _author_method(review_feedback=pf_feedback, previous_draft=payload)
                ver_pf = self._create_prospective_version(
                    kind="method",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(idea["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason="Stage 4 local preflight revision #1",
                    admitted_evidence_ids=admitted_ids,
                )
                if not ver_pf.get("unchanged"):
                    payload = revised_payload
                    ver = ver_pf
                    preflight_res = preflight.validate_preflight_v2(
                        "method",
                        payload,
                        packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": [idea]},
                        raise_on_block=False,
                        enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
                    )
                    preflight_failed = preflight_res.get("status") == "blocked"
        rev: dict[str, Any] = {}
        if not preflight_failed:
            rev = await self._areview_version(ver, stage="stage_4", exec_ctx=exec_ctx)
            prev_sig = self._review_non_pass_signature(rev)
            stagnant_streak = 0
            for rev_idx in range(max_revs):
                if not self._can_local_stage_revise(stage="stage_4", rev=rev, stage_author_calls=llm_calls):
                    break
                revised_payload = await _author_method(
                    review_feedback=self._extract_review_revision_feedback(rev),
                    previous_draft=payload,
                )
                ver_v2 = self._create_prospective_version(
                    kind="method",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(idea["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason=f"Stage 4 local review revision #{rev_idx + 1}",
                    admitted_evidence_ids=admitted_ids,
                )
                if ver_v2.get("unchanged"):
                    break
                payload = revised_payload
                ver = ver_v2
                preflight_res = preflight.validate_preflight_v2(
                    "method",
                    payload,
                    packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": [idea]},
                    raise_on_block=False,
                    enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
                )
                preflight_failed = preflight_res.get("status") == "blocked"
                if preflight_failed:
                    rev = {}
                    break
                rev = await self._areview_version(ver, stage="stage_4", exec_ctx=exec_ctx)
                curr_sig = self._review_non_pass_signature(rev)
                is_stagnant, stagnant_streak = self._is_local_revision_stagnant(
                    prev_sig, curr_sig, stagnant_streak
                )
                prev_sig = curr_sig
                if is_stagnant:
                    break
        score_metrics: dict[str, Any] = {
            "preflight_score": 0.0 if preflight_failed else 1.0,
        }
        if rev:
            score_metrics["review_score"] = 5.0 if rev.get("status") == "pass" else 0.0
        return {
            "version": ver,
            "preflight": preflight_res,
            "preflight_failed": preflight_failed,
            "review": rev,
            "llm_calls": llm_calls,
            "score_metrics": score_metrics,
            "_novelty_checked": True,
        }

    async def _default_stage_5(self, _engine: "TreePipelineEngine", ctx: Mapping[str, Any]) -> dict[str, Any]:
        contract = ctx["contract"]
        branch = ctx["branch"]
        checkpoint = ctx.get("checkpoint")
        method = ctx["method"]
        idea = ctx.get("idea")
        if idea is None:
            for dep in method.get("dependencies") or ():
                if isinstance(dep, Mapping) and dep.get("kind") == "idea" and dep.get("version_id"):
                    idea = self.research.get_version(str(dep["version_id"]))
                    break
        admitted_ids = list(ctx.get("admitted_evidence_ids") or ())
        exec_ctx: ExecutionContext = ctx["execution_context"]
        proposal_client = self.stage_adapters.get("proposal_client") or self.author_client
        rq_ids = list(contract["payload"].get("scope_rq_ids") or ())
        scope_rq_set = set(rq_ids)
        admitted_evidence: list[dict[str, Any]] = []
        for eid in admitted_ids:
            try:
                admitted_evidence.append(self.research._evidence(str(eid)))
            except FrameworkError:
                admitted_evidence.append({"evidence_id": str(eid)})
        grounding_ctx = self._authoring_grounding_context(
            stage_kind="proposal",
            contract=contract,
            admitted_evidence=admitted_evidence,
            upstream_version=method,
            world_state_summary=ctx.get("world_state_summary"),
        )
        upstream_list = [u for u in (idea, method) if isinstance(u, Mapping)]
        proposal_system = (
            authoring.GROUNDED_AUTHOR_SYSTEM
            + "\nStage 5 (Proposal): Synthesize the approved idea and method into a complete research proposal "
            "strictly satisfying every item in due_requirements, validation_requirements, questions, and "
            "user_constraints (including all hardware, GPU-hour, wall-clock, and cost envelopes). Cover every "
            "rq_id in scope_rq_ids inside rq_coverage, preserve all concrete mathematical/algorithmic definitions, "
            "novelty contrasts, baselines, and resource accounting from the method, list explicit risks and "
            "unknowns, and ground every literature contrast in problem/gap/idea/method prose with explicit "
            "third-person prior-work citations using citation_label and (ev-...) from paper_directory/admitted_evidence "
            "(covering at least 2 distinct paper_ids when >=2 papers are admitted). Keep the Core Decisive Test "
            "lean at 2-4 decisive arms (primary method, strongest baseline, and 1-2 direct mechanism ablations) and "
            "assign secondary sensitivity sweeps or auxiliary baselines to conditional extended ablations."
        )
        llm_calls = 0

        def _validate_proposal(raw_out: Any) -> dict[str, Any]:
            if not isinstance(raw_out, Mapping):
                raise FrameworkError("invalid_scientific_payload", "Proposal payload must be a JSON object")
            model = ProposalDraft.model_validate(dict(raw_out))
            norm = scientific_payload(
                "proposal",
                model.model_dump(mode="json"),
                admitted_evidence_ids=admitted_ids,
            )
            covered = set(norm.get("rq_coverage") or {})
            if scope_rq_set and not covered <= scope_rq_set:
                raise FrameworkError(
                    "invalid_scope",
                    "Proposal rq_coverage cites research questions outside delegated scope",
                )
            return norm

        async def _author_proposal(
            feedback: dict[str, Any] | None = None,
            *,
            review_feedback: dict[str, Any] | None = None,
            previous_draft: Mapping[str, Any] | None = None,
        ) -> dict[str, Any]:
            nonlocal llm_calls
            llm_calls += 1
            suffix = f"rev-{llm_calls}" if review_feedback else (f"retry-{llm_calls}" if feedback else "1")
            user_payload: dict[str, Any] = {
                "stage": "proposal",
                "topic": contract["payload"]["topic"],
                "scope_rq_ids": rq_ids,
                "method": method["payload"],
                "evidence_ids": admitted_ids,
                **grounding_ctx,
            }
            if isinstance(idea, Mapping) and isinstance(idea.get("payload"), Mapping):
                user_payload["idea"] = idea["payload"]
            if feedback:
                user_payload["novelty_feedback"] = feedback
            if review_feedback:
                user_payload["review_feedback"] = review_feedback
            if previous_draft is not None:
                user_payload["previous_draft"] = dict(previous_draft)
            sys_prompt = proposal_system + (_REVISION_HYGIENE_GUIDANCE if review_feedback else "")
            return await self._invoke_author_json(
                proposal_client,
                sys_prompt,
                user_payload,
                job_id=f"job-stage5-{self.execution_id}-{branch['branch_id']}-{suffix}",
                kind="policy_author_proposal",
                phase="proposal",
                branch_id=branch["branch_id"],
                validator=_validate_proposal,
                allow_truncation_retry=True,
            )

        payload = await _author_proposal()
        if self._is_reopen_target(branch, checkpoint, "stage_5"):
            nov_res = await self._run_reopen_novelty_gate(
                payload,
                branch=branch,
                checkpoint=checkpoint,
                retry_author_fn=_author_proposal,
            )
            if nov_res.get("abandoned") or not nov_res.get("accepted"):
                return {
                    "novelty_rejected": True,
                    "novelty": nov_res,
                    "llm_calls": llm_calls,
                    "_novelty_checked": True,
                }
            if isinstance(nov_res.get("candidate"), Mapping):
                payload = dict(nov_res["candidate"])

        art_id = "research-proposal-" + digest([self.execution_id, branch["branch_id"], method["version_id"]])[:20]
        ver = self._create_prospective_version(
            kind="proposal",
            artifact_id=art_id,
            contract_version=contract["version_id"],
            dependencies=(method["version_id"],),
            payload=payload,
            exec_ctx=exec_ctx,
            reason="Stage 5 proposal authoring",
            admitted_evidence_ids=admitted_ids,
        )
        preflight_res = preflight.validate_preflight_v2(
            "proposal",
            payload,
            packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
            raise_on_block=False,
            enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
        )
        preflight_failed = preflight_res.get("status") == "blocked"
        max_revs = self._default_max_local_revisions("stage_5")
        if preflight_failed and self.mode == "live" and max_revs > 0:
            pf_feedback = self._format_preflight_feedback(preflight_res)
            if self._can_local_stage_revise(
                stage="stage_5",
                rev={"status": "blocked", "blocking_reasons": pf_feedback["blocking_reasons"]},
                stage_author_calls=llm_calls,
            ):
                revised_payload = await _author_proposal(review_feedback=pf_feedback, previous_draft=payload)
                ver_pf = self._create_prospective_version(
                    kind="proposal",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(method["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason="Stage 5 local preflight revision #1",
                    admitted_evidence_ids=admitted_ids,
                )
                if not ver_pf.get("unchanged"):
                    payload = revised_payload
                    ver = ver_pf
                    preflight_res = preflight.validate_preflight_v2(
                        "proposal",
                        payload,
                        packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
                        raise_on_block=False,
                        enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
                    )
                    preflight_failed = preflight_res.get("status") == "blocked"
        rev: dict[str, Any] = {}
        if not preflight_failed:
            rev = await self._areview_version(ver, stage="stage_5", exec_ctx=exec_ctx)
            prev_sig = self._review_non_pass_signature(rev)
            stagnant_streak = 0
            for rev_idx in range(max_revs):
                if not self._can_local_stage_revise(stage="stage_5", rev=rev, stage_author_calls=llm_calls):
                    break
                revised_payload = await _author_proposal(
                    review_feedback=self._extract_review_revision_feedback(rev),
                    previous_draft=payload,
                )
                ver_v2 = self._create_prospective_version(
                    kind="proposal",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(method["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason=f"Stage 5 local review revision #{rev_idx + 1}",
                    admitted_evidence_ids=admitted_ids,
                )
                if ver_v2.get("unchanged"):
                    break
                payload = revised_payload
                ver = ver_v2
                preflight_res = preflight.validate_preflight_v2(
                    "proposal",
                    payload,
                    packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
                    raise_on_block=False,
                    enforce_inline_citations=bool(self.config.get("enforce_inline_citations", False)),
                )
                preflight_failed = preflight_res.get("status") == "blocked"
                if preflight_failed:
                    rev = {}
                    break
                rev = await self._areview_version(ver, stage="stage_5", exec_ctx=exec_ctx)
                curr_sig = self._review_non_pass_signature(rev)
                is_stagnant, stagnant_streak = self._is_local_revision_stagnant(
                    prev_sig, curr_sig, stagnant_streak
                )
                prev_sig = curr_sig
                if is_stagnant:
                    break
        score_metrics: dict[str, Any] = {
            "preflight_score": 0.0 if preflight_failed else 1.0,
        }
        if rev:
            score_metrics["review_score"] = 5.0 if rev.get("status") == "pass" else 0.0
        return {
            "version": ver,
            "preflight": preflight_res,
            "preflight_failed": preflight_failed,
            "review": rev,
            "llm_calls": llm_calls,
            "score_metrics": score_metrics,
            "_novelty_checked": True,
        }

    async def _default_stage_5b(self, _engine: "TreePipelineEngine", ctx: Mapping[str, Any]) -> dict[str, Any]:
        contract = ctx["contract"]
        branch = ctx["branch"]
        checkpoint = ctx.get("checkpoint") or {}
        proposal = ctx["proposal"]
        method = ctx.get("method")
        if method is None:
            for dep in proposal.get("dependencies") or ():
                if isinstance(dep, Mapping) and dep.get("kind") == "method" and dep.get("version_id"):
                    method = self.research.get_version(str(dep["version_id"]))
                    break
        idea = ctx.get("idea")
        if idea is None and isinstance(method, Mapping):
            for dep in method.get("dependencies") or ():
                if isinstance(dep, Mapping) and dep.get("kind") == "idea" and dep.get("version_id"):
                    idea = self.research.get_version(str(dep["version_id"]))
                    break
        admitted_ids = list(ctx.get("admitted_evidence_ids") or ())
        exec_ctx: ExecutionContext = ctx["execution_context"]
        plan_client = self.stage_adapters.get("plan_client") or self.author_client
        trigger_id = checkpoint.get("reopen_trigger_id")
        trigger_rec = tree_store.get_reopen_trigger(self.conn, str(trigger_id)) if trigger_id else None
        rq_ids = list(contract["payload"].get("scope_rq_ids") or ())
        scope_rq_set = set(rq_ids)
        active_mandate = self._ensure_mandate_for_scope(contract)
        art_id = "research-experiment_plan-" + digest([self.execution_id, branch["branch_id"], proposal["version_id"]])[:20]
        admitted_evidence: list[dict[str, Any]] = []
        for eid in admitted_ids:
            try:
                admitted_evidence.append(self.research._evidence(str(eid)))
            except FrameworkError:
                admitted_evidence.append({"evidence_id": str(eid)})
        grounding_ctx = self._authoring_grounding_context(
            stage_kind="experiment_plan",
            contract=contract,
            admitted_evidence=admitted_evidence,
            upstream_version=proposal,
            world_state_summary=ctx.get("world_state_summary"),
        )
        upstream_list = [u for u in (idea, method, proposal) if isinstance(u, Mapping)]
        plan_system = (
            authoring.GROUNDED_AUTHOR_SYSTEM
            + "\nStage 5b (ExperimentPlan): Author a complete, executable prospective ExperimentPlan strictly "
            "satisfying every item in due_requirements, validation_requirements, questions, and user_constraints. "
            "Hard structural and scientific requirements: "
            "(1) analysis.independent_unit must match independent_unit exactly; "
            "(2) protocol[].dependencies may reference only earlier protocol[].node_id values (never data[].resource_id); "
            "(3) resource_requirements.compute total gpu_hours must stay strictly within any user_constraints GPU-hour "
            "ceiling and account for all auxiliary, calibration, routing, and evaluation passes; "
            "(4) conditions must include concrete comparator baselines plus a matched control/confound arm isolating "
            "alternative_explanations; "
            "(5) falsification and decision_rules must specify consistent quantitative thresholds and polarities "
            "without degenerate overlap; "
            "(6) specify an explicit dataset_split_id and concrete seeds; "
            "(7) preserve exact proposal_version_id, mandate_version, and rq_ids from the packet; "
            "(8) include ALL required top-level JSON properties, explicitly closing resource_requirements "
            "before emitting stop_conditions, decision_rules, alternative_explanations (mandatory non-empty "
            "whenever purpose='confirmatory'), limitations, seeds, validation_independence, and a non-empty "
            "dataset_split_id as root-level keys; "
            "(9) in protocol[], use kind='compute' for all local code, GPU, or neural-network "
            "training/inference/evaluation steps; use kind='model' ONLY for LLM API prompt calls, "
            "always provide a non-empty 'user' prompt string, and ensure max_calls >= scheduled_calls "
            "(len(conditions) * len(seeds) unless explicitly scoped via condition_ids/per_condition/per_seed); "
            "(10) TIERED CONFIRMATORY STRUCTURE (execution_tiers): populate top-level 'execution_tiers' with "
            "'core_decisive_test' ({condition_ids (STRICTLY 2-4 crisp decisive arms: primary method, strongest "
            "baseline, and essential confound/attribution control; NEVER >4), protocol_node_ids, gpu_hours "
            "(targeting <=50-60% of total compute, max <=65% when extended_ablations is present), objective_summary}) "
            "and optional 'extended_ablations' ({condition_ids, protocol_node_ids, gpu_hours, trigger_condition}) "
            "for all secondary variants, sensitivity sweeps, or cross-domain stress tests so the primary falsifying "
            "test stays razor-sharp while pilot + core + extended gpu_hours <= declared total compute; "
            "(11) OPTIONAL BOUNDED PILOT PROBE (pilot_probe): explicitly evaluate whether the confirmatory plan "
            "depends on a concrete, literature-unresolvable empirical uncertainty or feasibility cliff (e.g., "
            "calibration stability, synthetic/dataset construction SNR, verifier signal separation, or small-scale "
            "compute/VRAM throughput boundary). When such a high Value-of-Information uncertainty exists, proactively "
            "attach a compact pilot_probe object ({uncertainty_target, voi_rationale, pilot_split_id, "
            "pilot_gpu_hours, budget_share_pct (typically 5.0-15.0, hard max <=20.0), probe_protocol_node_ids, "
            "go_criterion, pivot_criterion, kill_criterion, pivot_target_kind, kill_target_kind}) with "
            "purpose='confirmatory', pilot_split_id strictly disjoint from dataset_split_id, and explicit "
            "quantitative Go/Pivot/Kill bounds; otherwise set 'pilot_probe' to null (do NOT attach gratuitous "
            "pilots for trivially known setups, which will be rejected as unnecessary_pilot_shortcut); "
            "(12) ground baseline/metric motivations inline using citation_label and (ev-...) from paper_directory."
        )
        llm_calls = 0

        def _validate_plan(raw_out: Any) -> dict[str, Any]:
            if not isinstance(raw_out, Mapping):
                raise FrameworkError("invalid_scientific_payload", "ExperimentPlan payload must be a JSON object")
            merged = dict(raw_out)
            merged["proposal_version_id"] = proposal["version_id"]
            merged["mandate_version"] = str(merged.get("mandate_version") or active_mandate["mandate_version"])
            merged["rq_ids"] = list(merged.get("rq_ids") or rq_ids)
            if scope_rq_set and not set(merged["rq_ids"]) <= scope_rq_set:
                raise FrameworkError(
                    "invalid_scope",
                    "ExperimentPlan rq_ids cite research questions outside delegated scope",
                )
            merged = authoring._normalize_experiment_plan_protocol(merged)
            plan_model = ExperimentPlan.model_validate(merged)
            return scientific_payload(
                "experiment_plan",
                plan_model.model_dump(mode="json"),
                admitted_evidence_ids=admitted_ids,
            )

        async def _author_plan(
            feedback: dict[str, Any] | None = None,
            *,
            review_feedback: dict[str, Any] | None = None,
            previous_draft: Mapping[str, Any] | None = None,
        ) -> dict[str, Any]:
            nonlocal llm_calls
            llm_calls += 1
            suffix = f"rev-{llm_calls}" if review_feedback else (f"retry-{llm_calls}" if feedback else "1")
            user_payload: dict[str, Any] = {
                "stage": "experiment_plan",
                "topic": contract["payload"]["topic"],
                "proposal": proposal["payload"],
                "proposal_version_id": proposal["version_id"],
                "mandate_version": active_mandate["mandate_version"],
                "rq_ids": rq_ids,
                "admitted_evidence_ids": admitted_ids,
                "fork_reason": branch.get("fork_reason"),
                **grounding_ctx,
                **({"reopen_trigger": trigger_rec} if trigger_rec else {}),
            }
            if isinstance(method, Mapping) and isinstance(method.get("payload"), Mapping):
                mp = method["payload"]
                user_payload["method"] = {
                    k: mp[k] for k in ("title", "steps", "validation", "required_evidence") if k in mp
                }
            if isinstance(idea, Mapping) and isinstance(idea.get("payload"), Mapping):
                ip = idea["payload"]
                user_payload["idea"] = {
                    k: ip[k] for k in ("title", "mechanism", "prediction", "falsifier", "rq_ids") if k in ip
                }
            if feedback:
                user_payload["novelty_feedback"] = feedback
            if review_feedback:
                user_payload["review_feedback"] = review_feedback
            if previous_draft is not None:
                user_payload["previous_draft"] = dict(previous_draft)
            sys_prompt = plan_system + (_REVISION_HYGIENE_GUIDANCE if review_feedback else "")
            built = await self._invoke_author_json(
                plan_client,
                sys_prompt,
                user_payload,
                job_id=f"job-stage5b-{self.execution_id}-{branch['branch_id']}-{suffix}",
                kind="policy_author_experiment_plan",
                phase="experiment_plan",
                branch_id=branch["branch_id"],
                validator=_validate_plan,
                allow_truncation_retry=True,
            )
            origin_vid = branch.get("origin_version_id")
            if (
                origin_vid
                and self.research.head(art_id) is None
                and (trigger_rec or {}).get("trigger_kind") in {"new_evidence", "user_scope"}
            ):
                origin_ver = self.research.get_version(origin_vid)
                if origin_ver and origin_ver.get("kind") == "experiment_plan":
                    try:
                        cand_norm = scientific_payload("experiment_plan", built, admitted_evidence_ids=admitted_ids)
                    except FrameworkError:
                        cand_norm = built
                    if cand_norm == origin_ver.get("payload"):
                        affected = list((trigger_rec or {}).get("affected_fields") or ())
                        tag = str(
                            (trigger_rec or {}).get("trigger_ref")
                            or (trigger_rec or {}).get("trigger_kind")
                            or branch.get("fork_reason")
                            or branch["branch_id"]
                        )
                        if "sampling_plan" in affected:
                            built["sampling_plan"] = f"{built['sampling_plan']} [{tag}]"
                        elif "hypothesis" in affected:
                            built["hypothesis"] = f"{built['hypothesis']} [{tag}]"
                        else:
                            proto = [dict(node) if isinstance(node, Mapping) else node for node in built["protocol"]]
                            if proto and isinstance(proto[0], dict):
                                ev_note = ", ".join(str(e) for e in admitted_ids[:4]) if admitted_ids else tag
                                proto[0]["purpose"] = f"{proto[0].get('purpose', 'Evaluate')} (reopened {tag}: {ev_note})"
                            built["protocol"] = proto
            return built

        payload = await _author_plan()
        if self._is_reopen_target(branch, checkpoint, "stage_5b"):
            nov_res = await self._run_reopen_novelty_gate(
                payload,
                branch=branch,
                checkpoint=checkpoint,
                retry_author_fn=_author_plan,
            )
            if nov_res.get("abandoned") or (
                not nov_res.get("accepted") and nov_res.get("stage") != "plan_protocol_preflight_v2"
            ):
                return {
                    "novelty_rejected": True,
                    "novelty": nov_res,
                    "llm_calls": llm_calls,
                    "_novelty_checked": True,
                }
            if isinstance(nov_res.get("candidate"), Mapping):
                payload = dict(nov_res["candidate"])

        ver = self._create_prospective_version(
            kind="experiment_plan",
            artifact_id=art_id,
            contract_version=contract["version_id"],
            dependencies=(proposal["version_id"],),
            payload=payload,
            exec_ctx=exec_ctx,
            reason="Stage 5b experiment plan authoring",
            admitted_evidence_ids=admitted_ids,
        )
        preflight_res = preflight.validate_preflight_v2(
            "experiment_plan",
            payload,
            packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
            raise_on_block=False,
        )
        preflight_failed = preflight_res.get("status") == "blocked"
        max_revs = self._default_max_local_revisions("stage_5b")
        if preflight_failed and self.mode == "live" and max_revs > 0:
            pf_feedback = self._format_preflight_feedback(preflight_res)
            if self._can_local_stage_revise(
                stage="stage_5b",
                rev={"status": "blocked", "blocking_reasons": pf_feedback["blocking_reasons"]},
                stage_author_calls=llm_calls,
            ):
                revised_payload = await _author_plan(
                    review_feedback=pf_feedback,
                    previous_draft=payload,
                )
                ver_pf = self._create_prospective_version(
                    kind="experiment_plan",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(proposal["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason="Stage 5b local preflight revision #1",
                    admitted_evidence_ids=admitted_ids,
                )
                if not ver_pf.get("unchanged"):
                    payload = revised_payload
                    ver = ver_pf
                    preflight_res = preflight.validate_preflight_v2(
                        "experiment_plan",
                        payload,
                        packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
                        raise_on_block=False,
                    )
                    preflight_failed = preflight_res.get("status") == "blocked"
        rev: dict[str, Any] = {}
        if not preflight_failed:
            rev = await self._areview_version(ver, stage="stage_5b", exec_ctx=exec_ctx)
            prev_sig = self._review_non_pass_signature(rev)
            stagnant_streak = 0
            for rev_idx in range(max_revs):
                if not self._can_local_stage_revise(stage="stage_5b", rev=rev, stage_author_calls=llm_calls):
                    break
                revised_payload = await _author_plan(
                    review_feedback=self._extract_review_revision_feedback(rev),
                    previous_draft=payload,
                )
                ver_v2 = self._create_prospective_version(
                    kind="experiment_plan",
                    artifact_id=art_id,
                    contract_version=contract["version_id"],
                    dependencies=(proposal["version_id"],),
                    payload=revised_payload,
                    exec_ctx=exec_ctx,
                    reason=f"Stage 5b local review revision #{rev_idx + 1}",
                    admitted_evidence_ids=admitted_ids,
                )
                if ver_v2.get("unchanged"):
                    break
                payload = revised_payload
                ver = ver_v2
                preflight_res = preflight.validate_preflight_v2(
                    "experiment_plan",
                    payload,
                    packet={"topic": contract.get("payload") or {}, "evidence": admitted_evidence, "upstream": upstream_list},
                    raise_on_block=False,
                )
                preflight_failed = preflight_res.get("status") == "blocked"
                if preflight_failed:
                    rev = {}
                    break
                rev = await self._areview_version(ver, stage="stage_5b", exec_ctx=exec_ctx)
                curr_sig = self._review_non_pass_signature(rev)
                is_stagnant, stagnant_streak = self._is_local_revision_stagnant(
                    prev_sig, curr_sig, stagnant_streak
                )
                prev_sig = curr_sig
                if is_stagnant:
                    break
        score_metrics: dict[str, Any] = {
            "preflight_score": 0.0 if preflight_failed else 1.0,
        }
        if rev:
            score_metrics["review_score"] = 5.0 if rev.get("status") == "pass" else 0.0
        return {
            "version": ver,
            "preflight": preflight_res,
            "preflight_failed": preflight_failed,
            "review": rev,
            "llm_calls": llm_calls,
            "score_metrics": score_metrics,
            "_novelty_checked": True,
        }

    def _read_mandate(self) -> dict[str, Any] | None:
        if not has_table(self.conn, "research_commands"):
            return None
        active_round = research_rounds.active_id(self.conn)
        scope = research_rounds.scope_id(self.conn) if active_round is not None else None
        for saved in rows(self.conn, "SELECT result_json, created_at FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC"):
            item = json.loads(saved["result_json"])
            mid = item.get("mandate_version") or item.get("version_id")
            if not mid:
                continue
            if active_round is not None and item.get("round_id") != scope:
                continue
            return {**item, "mandate_version": mid, "version_id": mid, "created_at": item.get("created_at") or saved["created_at"]}
        return None

    def _save_mandate(self, body: Mapping[str, Any], previous: str | None = None, *, job_id: str | None = None) -> dict[str, Any]:
        stamped = research_rounds.stamp(self.conn, dict(body))
        identity = "mandate-" + digest([previous, stamped])
        stamp = now()
        result = {**stamped, "mandate_version": identity, "version_id": identity, "previous_version": previous, "created_at": stamp}
        if has_table(self.conn, "research_commands"):
            self.conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (f"mandate:{identity}", digest(stamped), "research_mandate", str(job_id or "@mandate"), canonical(result), stamp),
            )
        return result

    def _list_research_requests(self) -> list[dict[str, Any]]:
        resp_by_req: dict[str, dict[str, Any]] = {}
        for tbl in ("research_commands", "execution_commands"):
            if has_table(self.conn, tbl):
                for saved in rows(self.conn, f"SELECT result_json, created_at FROM {tbl} WHERE kind='research_response' ORDER BY rowid"):
                    val = json.loads(saved["result_json"])
                    rid = val.get("request_id")
                    if rid:
                        resp_by_req[rid] = {**val, "created_at": val.get("created_at") or saved["created_at"]}
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for tbl in ("research_commands", "execution_commands"):
            if has_table(self.conn, tbl):
                for saved in rows(self.conn, f"SELECT result_json, created_at FROM {tbl} WHERE kind='research_request' ORDER BY rowid"):
                    raw = json.loads(saved["result_json"])
                    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
                    merged = {**payload, **{k: v for k, v in raw.items() if k != "payload"}}
                    merged.setdefault("created_at", saved["created_at"])
                    rid = merged.get("request_id")
                    if not rid:
                        continue
                    if rid not in by_id:
                        order.append(rid)
                    by_id[rid] = merged
        out: list[dict[str, Any]] = []
        for rid in order:
            value = by_id[rid]
            eid = value.get("execution_id")
            if not eid and value.get("job_id") and has_table(self.conn, "jobs"):
                jrow = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (value["job_id"],))
                eid = (jrow or {}).get("execution_id")
            if self.execution_id and eid != self.execution_id:
                continue
            answer = resp_by_req.get(rid)
            out.append({**value, "request_id": rid, "execution_id": eid, "answered": bool(answer), "response": answer})
        return out

    def _create_research_request(self, request_dict: Mapping[str, Any]) -> dict[str, Any]:
        req = research_rounds.stamp(self.conn, dict(request_dict))
        req_hash = digest(req)
        with transaction(self.conn):
            for tbl in ("execution_commands", "research_commands"):
                if has_table(self.conn, tbl):
                    old = row(
                        self.conn,
                        f"SELECT request_hash, result_json FROM {tbl} WHERE kind='research_request' "
                        "AND (idempotency_key=? OR json_extract(result_json,'$.idempotency_key')=?) LIMIT 1",
                        (f"research-req:{req['idempotency_key']}", req["idempotency_key"]),
                    )
                    if old:
                        if old["request_hash"] != req_hash:
                            raise FrameworkError("idempotency_conflict", "Research request idempotency key reused with different inputs")
                        return json.loads(old["result_json"])
            identity = "question-" + digest(req)
            stamp = now()
            record = {
                **req,
                "request_id": identity,
                "job_id": req.get("job_id"),
                "execution_id": self.execution_id,
                "status": req["status"],
                "request_kind": req["status"],
                "payload": req,
                "answered": False,
                "created_at": stamp,
            }
            if has_table(self.conn, "execution_commands") and (self.execution_id is not None or not has_table(self.conn, "research_commands")):
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (f"research-req:{identity}", req_hash, "research_request", self.execution_id, canonical(record), stamp),
                )
            elif has_table(self.conn, "research_commands"):
                self.conn.execute(
                    "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (f"research-req:{identity}", req_hash, "research_request", str(req.get("job_id") or "@request"), canonical(record), stamp),
                )
            return record

    def _ensure_mandate_for_scope(self, contract: Mapping[str, Any]) -> dict[str, Any]:
        with transaction(self.conn):
            mandate = self._read_mandate()
            if (self.research.current_contract() or {}).get("version_id") != contract["version_id"]:
                raise FrameworkError("stale_snapshot", "No current R1 contract matches the mandate")
            if not mandate:
                mandate = self._save_mandate(
                    {
                        "target_stage": "proposal",
                        "candidate_target": 2,
                        "candidate_max": 3,
                        "stagnation_limit": 5,
                        "allowed_actions": list(_design_actions(None)),
                        "allowed_artifact_kinds": ["idea", "method", "proposal"],
                        "scientific_caps": {},
                        "require_supplementary_search": False,
                        "active": True,
                        "topic_contract_version": contract["version_id"],
                    },
                    None,
                    job_id=self.execution_id,
                )
            elif mandate["topic_contract_version"] != contract["version_id"]:
                policy = {k: mandate[k] for k in _MANDATE_POLICY_FIELDS if k in mandate}
                mandate = self._save_mandate(
                    {
                        **policy,
                        "topic_contract_version": contract["version_id"],
                        "contract_change": {
                            "previous_contract_version": mandate["topic_contract_version"],
                            "authorized_current_contract_version": contract["version_id"],
                        },
                    },
                    mandate["mandate_version"],
                    job_id=self.execution_id,
                )

        self._ensure_legacy_review_policy()
        if self.authorization_scope in {"research_plan", "research_preparation"}:
            if (
                "execute_experiment" in (mandate.get("allowed_actions") or ())
                and "experiment_plan" in (mandate.get("allowed_artifact_kinds") or ())
                and mandate.get("topic_contract_version") == contract["version_id"]
                and mandate.get("active")
            ):
                return mandate
            if mandate.get("authorization_scope") != self.authorization_scope:
                if "execute_experiment" in (mandate.get("allowed_actions") or ()):
                    if (
                        "experiment_plan" in (mandate.get("allowed_artifact_kinds") or ())
                        and mandate.get("topic_contract_version") == contract["version_id"]
                        and mandate.get("active")
                    ):
                        return mandate
                    raise FrameworkError(
                        "research_tree_authorization_invalid",
                        "Explicitly narrow existing experimental authority before DFS",
                    )
                policy = {k: mandate[k] for k in _MANDATE_POLICY_FIELDS if k in mandate}
                is_tree_v2 = (
                    self.config.get("policy_protocol") == PROTOCOL
                    or (self.config.get("research_tree") or {}).get("protocol") == PROTOCOL
                )
                # TreePipelineEngine (tree-pipeline/v2) owns Stage 3 ideation, cross-family review,
                # and targeted novelty search per branch; inheriting legacy research/v1
                # candidate-comparison/v2 idea_portfolio into the mandate would deadlock Stage 4 on
                # require_contrast (which expects a multi-artifact compare_candidates receipt).
                requested_portfolio = (
                    None
                    if is_tree_v2
                    else (self.config.get("idea_portfolio") or mandate.get("idea_portfolio"))
                )
                policy.update(
                    authorization_scope=self.authorization_scope,
                    research_tree=self.config.get("research_tree"),
                    target_stage="experiment_plan",
                    allowed_actions=list(_design_actions(requested_portfolio))
                    + (
                        ["prepare_resources", "implement_experiment", "verify_implementation"]
                        if self.authorization_scope == "research_preparation"
                        else []
                    ),
                    allowed_artifact_kinds=["idea", "method", "proposal", "experiment_plan"],
                    active=True,
                )
                if requested_portfolio:
                    from ..research.idea_portfolio import parse_config
                    policy["idea_portfolio"] = parse_config(requested_portfolio).model_dump(mode="json")
                    is_comparison = (requested_portfolio or {}).get("protocol") == "candidate-comparison/v2"
                    policy["candidate_target"] = 2 if is_comparison else 3
                    policy["candidate_max"] = 3
                else:
                    policy.pop("idea_portfolio", None)
                    policy["allowed_actions"] = [
                        item for item in policy["allowed_actions"]
                        if item not in {"review_portfolio", "compare_candidates"}
                    ]
                policy.pop("plan_proposal_version_id", None)
                policy.pop("preparation_plan_version_id", None)
                with transaction(self.conn):
                    mandate = self._save_mandate(
                        {
                            **policy,
                            "topic_contract_version": mandate["topic_contract_version"],
                            "authorization": {
                                "source": "frozen_execution",
                                "scope": self.authorization_scope,
                                "execution_id": self.execution_id,
                                "budget_granted": False,
                                "execution_authorized": False,
                            },
                        },
                        mandate["mandate_version"],
                        job_id=self.execution_id,
                    )
        return mandate

    async def _run_stage_0(self, exec_ctx: ExecutionContext) -> dict[str, Any]:
        adapter = self._adapter_or_default("stage_0")
        if adapter is not None:
            res = adapter(self, exec_ctx)
            if inspect.isawaitable(res):
                res = await res
            self._record_llm_call("stage_0", int(res.get("llm_calls", 1)))
            return dict(res)
        existing = self.research.current_contract()
        if existing:
            return {"contract": existing, "llm_calls": 0}
        planner_client = self.stage_adapters.get("topic_client") or self.author_client
        planner = TopicPlanner(
            planner_client,
            min_papers=int(self.config.get("min_papers", 4)),
            max_papers=int(self.config.get("max_papers", 6)),
        )
        topic = str(self.config.get("topic") or "Research topic").strip()
        stage0_job_id = f"job-stage0-{self.execution_id}"
        if planner_client is not None and getattr(planner_client, "db", None) is not None:
            self._ensure_stage_job(stage0_job_id, kind="topic_plan", phase="topic")
        brief = await self._call_with_resilience_async(
            planner_client,
            lambda: planner.aplan(topic, job_id=stage0_job_id),
        )
        if planner_client is not None and getattr(planner_client, "db", None) is not None:
            self._finish_stage_job(stage0_job_id, status="done", result={"topic": getattr(brief, "topic", topic)})
        if planner_client is not None:
            self._record_llm_call("stage_0", 1, operation_id=getattr(planner_client, "last_call_id", None))
        questions = list(getattr(brief, "research_questions", ()) or (topic,))
        rq_ids = [f"rq-{i + 1}" for i in range(len(questions))]
        contract = self.research.register_contract(
            {
                "topic": brief.topic,
                "rq_ids": rq_ids,
                "research_questions": questions,
                "scope_rq_ids": rq_ids,
                "required_rq_ids_by_stage": {s: rq_ids for s in ("idea", "method", "proposal")},
                "user_constraints": list(self.config.get("user_constraints") or ()),
                "out_of_scope": list(self.config.get("out_of_scope") or ()),
            }
        )
        return {"contract": contract, "llm_calls": 1 if planner_client is not None else 0}

    async def _run_stage_1_and_2(self, contract: Mapping[str, Any], exec_ctx: ExecutionContext) -> dict[str, Any]:
        adapter = self._adapter_or_default("stage_1_2")
        if adapter is not None:
            res = adapter(self, contract, exec_ctx)
            if inspect.isawaitable(res):
                res = await res
            self._record_llm_call("stage_2", int(res.get("llm_calls", 0)))
            return dict(res)

        client = self.search_client or (
            build_default_multi_search_client()
            if self.mode == "live"
            else FakeSearchClient(heuristic_search)
        )
        verifier_job_id = f"job-entailment-{self.execution_id}"
        if self.verifier_client is not None and getattr(self.verifier_client, "db", None) is not None:
            self._ensure_stage_job(verifier_job_id, kind="entailment_verify", phase="entailment")
        relevance_client = self.fast_extract_client if self.mode == "live" else None
        relevance_job_id = f"job-relevance-{self.execution_id}"
        if relevance_client is not None and getattr(relevance_client, "db", None) is not None:
            self._ensure_stage_job(relevance_job_id, kind="scout_abstract_relevance", phase="scout")
        cfg_min_papers = int(self.config.get("min_papers", 4))
        cfg_max_papers = int(self.config.get("max_papers", 6))
        if self.execution_profile == "linear_fast":
            # linear_fast enforces a strict 64-call Stage 0->5 cap; cap Stage 2 intake to <=6 papers
            # even when a shared Workbench profile sets max_papers=10 for tree_research.
            cfg_max_papers = min(cfg_max_papers, 6)
            cfg_min_papers = min(cfg_min_papers, cfg_max_papers)
        breadth = await arun_breadth_search(
            self.conn,
            contract,
            min_papers=max(1, cfg_min_papers),
            max_papers=max(1, cfg_max_papers),
            search_client=client,
            admission_runner=self.admission_runner,
            model_config=self.model_config,
            parser_config=self.parser_config,
            verifier_client=self.verifier_client,
            relevance_client=relevance_client,
            relevance_job_id=relevance_job_id,
            extractor_family=self._resolve_extractor_family(),
            mode=self.mode,
            budget_microusd=self.budget_microusd,
            job_id=verifier_job_id,
            workspace=self.workspace if (self.mode == "live" or self.admission_runner is not None) else None,
        )
        if relevance_client is not None and getattr(relevance_client, "db", None) is not None:
            self._finish_stage_job(
                relevance_job_id,
                status="done",
                result={"excluded": len(breadth.get("relevance_exclusions") or ())},
            )
        if self.verifier_client is not None and getattr(self.verifier_client, "db", None) is not None:
            self._finish_stage_job(verifier_job_id, status="done", result=breadth.get("entailment"))
        breadth_calls = int(breadth.get("llm_calls", 0))
        if breadth_calls > 0:
            self._record_llm_call("stage_2", breadth_calls)
        evidence_items = list(breadth.get("evidence_items") or ())
        contradictions: list[Any] = []
        cc_client = self.stage_adapters.get("contracrow_client") or self.fast_extract_client
        if cc_client is not None and len(evidence_items) >= 2:
            cc_job_id = f"job-contracrow-{self.execution_id}"
            if getattr(cc_client, "db", None) is not None:
                self._ensure_stage_job(cc_job_id, kind="contracrow_extract", phase="ideation")
            contradictions = await self._call_with_resilience_async(
                cc_client,
                lambda: ideation.aextract_contradictions_contracrow(
                    cc_client,
                    evidence_items,
                    job_id=cc_job_id,
                ),
            )
            if getattr(cc_client, "db", None) is not None:
                self._finish_stage_job(cc_job_id, status="done", result={"count": len(contradictions)})
            self._record_llm_call("stage_2", 1, operation_id=getattr(cc_client, "last_call_id", None))
        return {
            **breadth,
            "llm_calls": breadth_calls + (1 if (cc_client is not None and len(evidence_items) >= 2) else 0),
            "contradictions": [
                c.model_dump(mode="json") if hasattr(c, "model_dump") else dict(c)
                for c in contradictions
            ],
        }

    def _create_prospective_version(
        self,
        *,
        kind: str,
        artifact_id: str,
        contract_version: str,
        dependencies: Sequence[str],
        payload: Mapping[str, Any],
        exec_ctx: ExecutionContext,
        reason: str,
        admitted_evidence_ids: Sequence[str] = (),
        is_reopen_draft: bool = False,
    ) -> dict[str, Any]:
        validate_epistemic_tags(
            kind,
            dict(payload),
            admitted_evidence_ids=set(admitted_evidence_ids),
            observed_result_ids=frozenset(),
            is_reopen_draft=is_reopen_draft,
        )
        head = self.research.head(artifact_id)
        head_id = head["version_id"] if head else None
        return self.research.create_version(
            VersionRequest(
                artifact_id=artifact_id,
                kind=kind,
                expected_head=head_id,
                topic_contract_version=contract_version,
                dependency_version_ids=tuple(dependencies),
                payload=dict(payload),
                idempotency_key=f"tree-ver:{self.execution_id}:{artifact_id}:{digest([payload, head_id, exec_ctx.actor])[:16]}",
                reason=reason,
                execution_context=exec_ctx,
            )
        )

    def _review_version(
        self,
        version: Mapping[str, Any],
        *,
        stage: str,
        exec_ctx: ExecutionContext,
        reviewers: Sequence[Reviewer] | None = None,
        arbiter: Reviewer | None = None,
    ) -> dict[str, Any]:
        custom = self._adapter_or_default("review")
        if custom is not None:
            out = custom(self, version, stage, exec_ctx)
            self._record_llm_call(stage, int(out.get("llm_calls", len(reviewers or self.reviewers) or 1)))
            return dict(out)
        pool = list(reviewers if reviewers is not None else self.reviewers)
        if not pool:
            raise FrameworkError(
                "review_panel_required",
                f"Stage {stage} requires configured reviewers; empty reviewer pool auto-pass is forbidden",
            )
        existing_elig = self.research.eligibility(version["version_id"])
        if existing_elig.get("review_completed") is True and existing_elig.get("qualification") == "eligible":
            return {
                "bundle_id": existing_elig.get("review_bundle_id"),
                "status": "pass",
                "review_completed": True,
                "blocking_reasons": [],
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
            }
        self._ensure_legacy_review_policy()
        req_count = research_policy.reviewer_count(
            version["kind"],
            research_policy.LEGACY_POLICY,
        )
        author_family = str(
            self.config.get("author_model_family")
            or getattr(getattr(self.author_client, "profile", None), "model_family", None)
            or ""
        )
        selected = research_policy.select_reviewers(
            pool,
            req_count,
            author_family=author_family or None,
            require_cross_family=True,
            live=(self.mode == "live"),
        )
        policy = self.research.review_policy(
            version["version_id"],
            reviewers=[r.descriptor() for r in selected],
            arbiter=(arbiter or self.arbiter).descriptor() if (arbiter or self.arbiter) else None,
            author_model_family=author_family or None,
            require_cross_family=True,
            panel_resilience=self.panel_resilience,
            panel_role_protocol=self.config.get("panel_role_protocol", "review-panel-roles/v1"),
            standby_reviewers=[r.descriptor() for r in self.standby_reviewers] if self.standby_reviewers else None,
        )
        bundle = self.research.prepare_review(
            ReviewRequest(
                version_id=version["version_id"],
                expected_head=version["version_id"],
                expected_topic_contract_version=version["topic_contract_version"],
                idempotency_key=f"tree-rev:{self.execution_id}:{version['version_id']}:{exec_ctx.actor}",
                mode=self.mode,
                budget_microusd=self.budget_microusd,
                execution_context=exec_ctx,
            ),
            policy,
        )
        assessment = run_bundle(
            self.db,
            bundle["bundle_id"],
            selected,
            arbiter=arbiter or self.arbiter,
            standby_reviewers=self.standby_reviewers,
        )
        self._record_llm_call(stage, len(selected))
        routing_summary = repair_routing.summary(assessment)
        return {**assessment, "routing_summary": routing_summary}

    async def _areview_version(
        self,
        version: Mapping[str, Any],
        *,
        stage: str,
        exec_ctx: ExecutionContext,
        reviewers: Sequence[Reviewer] | None = None,
        arbiter: Reviewer | None = None,
    ) -> dict[str, Any]:
        custom = self._adapter_or_default("review")
        if custom is not None:
            out = custom(self, version, stage, exec_ctx)
            if inspect.isawaitable(out):
                out = await out
            self._record_llm_call(stage, int(out.get("llm_calls", len(reviewers or self.reviewers) or 1)))
            return dict(out)
        pool = list(reviewers if reviewers is not None else self.reviewers)
        if not pool:
            raise FrameworkError(
                "review_panel_required",
                f"Stage {stage} requires configured reviewers; empty reviewer pool auto-pass is forbidden",
            )
        existing_elig = self.research.eligibility(version["version_id"])
        if existing_elig.get("review_completed") is True and existing_elig.get("qualification") == "eligible":
            return {
                "bundle_id": existing_elig.get("review_bundle_id"),
                "status": "pass",
                "review_completed": True,
                "blocking_reasons": [],
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
            }
        self._ensure_legacy_review_policy()
        req_count = research_policy.reviewer_count(
            version["kind"],
            research_policy.LEGACY_POLICY,
        )
        author_family = str(
            self.config.get("author_model_family")
            or getattr(getattr(self.author_client, "profile", None), "model_family", None)
            or ""
        )
        selected = research_policy.select_reviewers(
            pool,
            req_count,
            author_family=author_family or None,
            require_cross_family=True,
            live=(self.mode == "live"),
        )
        policy = self.research.review_policy(
            version["version_id"],
            reviewers=[r.descriptor() for r in selected],
            arbiter=(arbiter or self.arbiter).descriptor() if (arbiter or self.arbiter) else None,
            author_model_family=author_family or None,
            require_cross_family=True,
            panel_resilience=self.panel_resilience,
            panel_role_protocol=self.config.get("panel_role_protocol", "review-panel-roles/v1"),
            standby_reviewers=[r.descriptor() for r in self.standby_reviewers] if self.standby_reviewers else None,
        )
        bundle = self.research.prepare_review(
            ReviewRequest(
                version_id=version["version_id"],
                expected_head=version["version_id"],
                expected_topic_contract_version=version["topic_contract_version"],
                idempotency_key=f"tree-rev:{self.execution_id}:{version['version_id']}:{exec_ctx.actor}",
                mode=self.mode,
                budget_microusd=self.budget_microusd,
                execution_context=exec_ctx,
            ),
            policy,
        )
        assessment = await arun_bundle(
            self.db,
            bundle["bundle_id"],
            selected,
            arbiter=arbiter or self.arbiter,
            standby_reviewers=self.standby_reviewers,
        )
        self._record_llm_call(stage, len(selected))
        routing_summary = repair_routing.summary(assessment)
        return {**assessment, "routing_summary": routing_summary}

    def _route_review_blocker(
        self,
        assessment: Mapping[str, Any],
        *,
        branch: Mapping[str, Any],
        checkpoint: Mapping[str, Any],
        version: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        summary = assessment.get("routing_summary") or repair_routing.summary(assessment)
        priority_action = summary.get("priority_action")
        if not priority_action:
            return None
        blockers = [b for b in summary.get("blockers") or () if b.get("action") == priority_action]
        if not blockers:
            return None
        top = blockers[0]
        if priority_action == "upstream_change" and top.get("responsible_version"):
            resp_ver = self.research.get_version(top["responsible_version"])
            if resp_ver and resp_ver["kind"] in KIND_TO_STAGE:
                target_stage = KIND_TO_STAGE[resp_ver["kind"]]
                trg = tree_store.insert_reopen_trigger(
                    self.conn,
                    execution_id=self.execution_id,
                    round_id=self.round_id,
                    source_version_id=version["version_id"],
                    target_version_id=resp_ver["version_id"],
                    target_kind=resp_ver["kind"],
                    trigger_kind="review_finding",
                    trigger_ref=str(assessment.get("bundle_id") or version["version_id"]),
                    source_sha256=digest(dict(assessment)),
                    affected_fields=top.get("affected_fields") or (),
                    failure_attribution="core_hypothesis" if resp_ver["kind"] == "idea" else "method_design",
                    empirically_validated=True,
                    payload={"summary": top.get("reason") or "Upstream review finding", "blocker": top},
                    actor="review_panel",
                )
                return {
                    "action": "fork_upstream",
                    "target_stage": target_stage,
                    "target_kind": resp_ver["kind"],
                    "target_version_id": resp_ver["version_id"],
                    "trigger": trg,
                }
        return {"action": priority_action, "blocker": top}

    async def _enforce_reopen_novelty_after_adapter(
        self,
        *,
        stage: str,
        res: Mapping[str, Any],
        branch: Mapping[str, Any] | None,
        checkpoint: Mapping[str, Any] | None,
        retry_adapter_fn: Callable[..., Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        out_res = dict(res)
        if out_res.get("novelty_rejected"):
            nov = dict(out_res.get("novelty") or {})
            if not nov:
                nov = {"accepted": False, "abandoned": False, "reason": "novelty_rejected"}
            return out_res, nov
        if out_res.get("_novelty_checked") or not self._is_reopen_target(branch, checkpoint, stage):
            return out_res, None
        ver = out_res.get("version")
        if not isinstance(ver, Mapping) or not isinstance(ver.get("payload"), Mapping):
            return out_res, None
        assert branch is not None

        retried_holder: list[dict[str, Any] | None] = [None]

        async def _retry_fn(feedback: dict[str, Any]) -> dict[str, Any]:
            if retry_adapter_fn is None:
                return dict(ver["payload"])
            try:
                sig = inspect.signature(retry_adapter_fn)
                accepts_arg = any(
                    p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.VAR_POSITIONAL,
                    )
                    for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                accepts_arg = False
            r2 = retry_adapter_fn(feedback) if accepts_arg else retry_adapter_fn()
            if inspect.isawaitable(r2):
                r2 = await r2
            r2_dict = dict(r2)
            self._record_llm_call(stage, int(r2_dict.get("llm_calls", 0)))
            retried_holder[0] = r2_dict
            v2 = r2_dict.get("version")
            if isinstance(v2, Mapping) and isinstance(v2.get("payload"), Mapping):
                return dict(v2["payload"])
            return dict(ver["payload"])

        nov_res = await self._run_reopen_novelty_gate(
            ver["payload"],
            branch=branch,
            checkpoint=checkpoint,
            retry_author_fn=_retry_fn if retry_adapter_fn is not None else None,
        )
        if retried_holder[0] is not None:
            out_res = dict(retried_holder[0])
        if nov_res.get("abandoned") or (
            not nov_res.get("accepted") and nov_res.get("stage") != "plan_protocol_preflight_v2"
        ):
            return out_res, nov_res
        return out_res, None

    @staticmethod
    def _preflight_block_error(res: Mapping[str, Any], *, stage: str) -> str:
        pf = res.get("preflight")
        if isinstance(pf, Mapping):
            issues = pf.get("blocking_issues") or ()
            if issues and isinstance(issues[0], Mapping) and issues[0].get("reason"):
                return f"{stage} preflight blocked: {issues[0]['reason']}"
        return f"{stage} preflight blocked"

    def _review_failure(self, res: Mapping[str, Any], *, stage_label: str) -> tuple[str, str] | None:
        if "review" not in res:
            return None
        review = res.get("review")
        if isinstance(review, Mapping) and "status" in review:
            status = review.get("status")
            if status != "pass":
                return f"review_{status}", f"{stage_label} review did not pass (status={status})"
            return None
        has_review_gate = bool(self.reviewers) or (self.stage_adapters.get("review") is not None)
        if has_review_gate and (not isinstance(review, Mapping) or not review or "status" not in review):
            return (
                "preflight_blocked" if res.get("preflight_failed") else "review_missing",
                f"{stage_label} review missing or incomplete while reviewers are configured",
            )
        return None

    async def _try_exhaustion_upstream_backtrack(
        self,
        *,
        stage: str,
        reason_code: str,
        err_msg: str,
        review: Mapping[str, Any] | None,
        failed_version: Mapping[str, Any] | None,
        current_branch: Mapping[str, Any],
        current_ckpt: Mapping[str, Any] | None,
        versions_by_kind: Mapping[str, Mapping[str, Any]],
    ) -> tuple[str, dict[str, Any]] | None:
        """Tier 3: Fork one stage upstream on genuine scientific review exhaustion when backtracking is enabled."""
        if self.limits.max_backtrack_depth <= 0:
            return None
        if not bool(self.config.get("auto_backtrack_on_stage_exhaustion", True)):
            return None
        if reason_code not in {"review_needs_revision", "review_insufficient", "review_blocked"}:
            return None
        if self._should_stop():
            return None

        upstream_map = {
            "stage_4": ("stage_3", "idea", "core_hypothesis"),
            "stage_5": ("stage_4", "method", "method_design"),
            "stage_5b": ("stage_5", "proposal", "method_design"),
        }
        spec = upstream_map.get(stage)
        if spec is None:
            return None
        target_stage, target_kind, failure_attr = spec
        target_ver = versions_by_kind.get(target_kind)
        if not isinstance(target_ver, Mapping) or not target_ver.get("version_id"):
            return None
        target_version_id = str(target_ver["version_id"])

        # Pre-check 4D circuit breakers before inserting a reopen_trigger so exhausted runs leave zero orphan triggers.
        branch_total = tree_store.total_branches(self.conn, self.execution_id, self.round_id)
        if branch_total >= self.limits.max_branches_per_run:
            return None
        orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
            fallback_branch=current_branch,
            fallback_ckpt=current_ckpt,
            target_version_id=target_version_id,
        )
        orig_branch = tree_store.get_branch(self.conn, orig_bid)
        if not orig_branch:
            return None
        orig_lineage_id = str(orig_branch["lineage_id"])
        depth = tree_store.lineage_backtrack_depth(
            self.conn,
            orig_lineage_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
            branch_id=orig_bid,
        )
        if depth >= self.limits.max_backtrack_depth:
            return None
        reopen_count = tree_store.lineage_reopen_count(
            self.conn,
            orig_lineage_id,
            execution_id=self.execution_id,
            round_id=self.round_id,
        )
        if reopen_count >= self.limits.per_lineage_reopen_limit:
            return None
        if self.runtime.budget("topic")["initialized"]:
            try:
                self.runtime.check_budget(self.execution_id, f"run:{self.execution_id}", 0)
            except FrameworkError:
                return None

        fb = self._extract_review_revision_feedback(review) if isinstance(review, Mapping) else {}
        blocking = [str(b) for b in (fb.get("blocking_reasons") or ()) if str(b).strip()][:4]
        req_changes: list[str] = []
        for item in fb.get("non_pass_findings") or ():
            if not isinstance(item, Mapping):
                continue
            for ch in item.get("required_changes") or ():
                cs = str(ch or "").strip()
                if cs and cs not in req_changes:
                    req_changes.append(cs[:180])
        detail_parts = [f"{stage} exhausted ({reason_code})"]
        if blocking:
            detail_parts.append("blocking=" + ", ".join(blocking))
        if req_changes:
            detail_parts.append("changes=" + "; ".join(req_changes[:3]))
        elif err_msg:
            detail_parts.append(str(err_msg)[:200])
        constraint_summary = " | ".join(detail_parts)[:500]

        trg = tree_store.insert_reopen_trigger(
            self.conn,
            execution_id=self.execution_id,
            round_id=self.round_id,
            source_version_id=str((failed_version or {}).get("version_id") or target_version_id),
            target_version_id=target_version_id,
            target_kind=target_kind,
            trigger_kind="review_finding",
            trigger_ref=str((review or {}).get("bundle_id") or (failed_version or {}).get("version_id") or target_version_id),
            source_sha256=digest(
                {
                    "stage": stage,
                    "reason_code": reason_code,
                    "branch_id": current_branch["branch_id"],
                    "version_id": (failed_version or {}).get("version_id"),
                    "review": dict(review) if isinstance(review, Mapping) else {},
                }
            ),
            affected_fields=(),
            failure_attribution=failure_attr,
            empirically_validated=True,
            payload={
                "summary": constraint_summary,
                "stage": stage,
                "reason_code": reason_code,
                "auto_backtrack_on_stage_exhaustion": True,
            },
            actor="review_panel",
        )
        try:
            forked = await self.afork_branch(
                origin_branch_id=orig_bid,
                origin_checkpoint_id=orig_ckid,
                origin_version_id=target_version_id,
                target_stage=target_stage,
                target_kind=target_kind,
                fork_reason="review_finding",
                reopen_trigger_id=trg["trigger_id"],
                failure_attribution=failure_attr,
                constraint_summary=constraint_summary,
            )
        except FrameworkError as exc:
            if exc.code in {
                "tree_branch_limit_exceeded",
                "tree_backtrack_depth_exceeded",
                "tree_lineage_reopen_limit_exceeded",
                "budget_exceeded",
                "qualified_plan_reopen_consumed",
            }:
                return None
            raise
        return target_stage, forked

    async def _run_pipeline_from(
        self,
        *,
        start_stage: str,
        branch: dict[str, Any] | None,
        checkpoint: dict[str, Any] | None,
        exec_ctx: ExecutionContext,
        trigger_kind: str | None = None,
        new_evidence_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        target_goal = self._completion_target()
        contract = self.research.current_contract()
        summary = (checkpoint or {}).get("world_state_summary") or {}
        evidence_bundle_sha = (checkpoint or {}).get("evidence_bundle_sha256") or summary.get("evidence_bundle_sha256")
        admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or ())
        contradictions: list[dict[str, Any]] = []

        # Recompile TopicContract on user_scope trigger while preserving Stage 1-2 reuse.
        if trigger_kind == "user_scope" and STAGE_ORDER.index(start_stage) > STAGE_ORDER.index("stage_2"):
            s0 = await self._run_stage_0(exec_ctx)
            contract = s0["contract"]
            summary = build_world_state_summary(
                topic_contract_version=contract["version_id"],
                scope_rq_ids=contract["payload"]["scope_rq_ids"],
                evidence_bundle_sha256=evidence_bundle_sha,
                admitted_evidence_ids=admitted_evidence_ids,
                active_ancestor_versions=summary.get("active_ancestor_versions") or (),
                exposed_result_ids=summary.get("exposed_result_ids") or (),
                exposed_dataset_split_ids=summary.get("exposed_dataset_split_ids") or (),
                failed_branch_constraints=summary.get("failed_branch_constraints") or (),
            )
        elif trigger_kind == "new_evidence" and STAGE_ORDER.index(start_stage) > STAGE_ORDER.index("stage_2"):
            extra_ids = list(new_evidence_ids or self.config.get("new_evidence_ids") or ())
            if not extra_ids and contract is not None and self.stage_adapters.get("stage_1_2") is not None:
                s12 = await self._run_stage_1_and_2(contract, exec_ctx)
                extra_ids = list(s12.get("admitted_evidence_ids") or ())
            seen_ev = set(admitted_evidence_ids)
            for eid in extra_ids:
                if eid and eid not in seen_ev:
                    seen_ev.add(eid)
                    admitted_evidence_ids.append(eid)
            ev_dicts = [
                item if isinstance(item, Mapping) else {"evidence_id": str(item)}
                for item in admitted_evidence_ids
            ]
            evidence_bundle_sha = compute_evidence_bundle_sha256(
                str((contract or {}).get("version_id") or summary.get("topic_contract_version") or ""),
                [],
                ev_dicts,
            )
            summary = build_world_state_summary(
                topic_contract_version=(contract or {}).get("version_id") or summary.get("topic_contract_version") or "",
                scope_rq_ids=(contract or {}).get("payload", {}).get("scope_rq_ids") or summary.get("scope_rq_ids") or (),
                evidence_bundle_sha256=evidence_bundle_sha,
                admitted_evidence_ids=admitted_evidence_ids,
                active_ancestor_versions=summary.get("active_ancestor_versions") or (),
                exposed_result_ids=summary.get("exposed_result_ids") or (),
                exposed_dataset_split_ids=summary.get("exposed_dataset_split_ids") or (),
                failed_branch_constraints=summary.get("failed_branch_constraints") or (),
            )

        # Stage 0-2: skipped cleanly with 0 LLM / 0 search calls when starting at stage_3+.
        if STAGE_ORDER.index(start_stage) <= STAGE_ORDER.index("stage_2"):
            stop_reason = self._should_stop()
            if stop_reason:
                return {"status": stop_reason, "execution_id": self.execution_id}
            if start_stage == "stage_0" or contract is None:
                s0 = await self._run_stage_0(exec_ctx)
                contract = s0["contract"]
            self._ensure_mandate_for_scope(contract)
            s12 = await self._run_stage_1_and_2(contract, exec_ctx)
            evidence_bundle_sha = s12.get("evidence_bundle_sha256")
            admitted_evidence_ids = list(s12.get("admitted_evidence_ids") or ())
            contradictions = list(s12.get("contradictions") or ())
            if branch is None:
                b_id = "br-" + digest([self.execution_id, self.round_id, "initial", 0])[:24]
                art_id = "research-idea-" + digest([self.execution_id, self.round_id, "initial"])[:20]
                branch = tree_store.insert_branch(
                    self.conn,
                    branch_id=b_id,
                    execution_id=self.execution_id,
                    round_id=self.round_id,
                    artifact_id=art_id,
                    kind="idea",
                    fork_reason="initial",
                )
            summary = build_world_state_summary(
                topic_contract_version=contract["version_id"],
                scope_rq_ids=contract["payload"]["scope_rq_ids"],
                evidence_bundle_sha256=evidence_bundle_sha,
                admitted_evidence_ids=admitted_evidence_ids,
                failed_branch_constraints=self._failed_branch_constraints(self.execution_id, self.round_id),
            )
            ckpt_id = "ckpt-s2-" + digest([self.execution_id, branch["branch_id"], evidence_bundle_sha])[:20]
            checkpoint = tree_store.insert_checkpoint(
                self.conn,
                checkpoint_id=ckpt_id,
                execution_id=self.execution_id,
                round_id=self.round_id,
                branch_id=branch["branch_id"],
                parent_checkpoint_id=checkpoint["checkpoint_id"] if checkpoint else None,
                stage="stage_2",
                stage_status="active",
                evidence_bundle_sha256=evidence_bundle_sha,
                stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], evidence_bundle_sha),
                world_state_summary=summary,
            )
            self.runtime.update_tree_cursor(
                self.execution_id,
                active_branch_id=branch["branch_id"],
                active_checkpoint_id=ckpt_id,
                tree_status="active",
                branch_count=tree_store.total_branches(self.conn, self.execution_id, self.round_id),
            )
            start_stage = "stage_3"

        current_branch = branch
        current_ckpt = checkpoint
        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
        if contract is not None and STAGE_ORDER.index(start_stage) > STAGE_ORDER.index("stage_2"):
            self._ensure_mandate_for_scope(contract)

        stage_idx = STAGE_ORDER.index(start_stage)
        while stage_idx < len(STAGE_ORDER):
            stop_reason = self._should_stop()
            if stop_reason:
                return {"status": stop_reason, "execution_id": self.execution_id}

            # Check branch-scoped outcome_unknown isolation before advancing.
            exec_state = self.runtime.get_execution(self.execution_id) or {}
            blocked_branches = set(exec_state.get("blocked_branch_ids") or ()) | {
                bid
                for bid, st in (exec_state.get("branch_states") or {}).items()
                if st in {"blocked", "outcome_unknown", "isolated"}
            }
            if current_branch and current_branch["branch_id"] in blocked_branches:
                candidates = self.forward_candidates()
                if not candidates:
                    wait_summary = self._summary_with_ancestors(summary, versions_by_kind)
                    return self._enter_waiting_checkpoint(
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage=STAGE_ORDER[stage_idx],
                        wait_status="waiting_downstream" if self.limits.allow_waiting_downstream else "waiting_design",
                        version_id=(current_ckpt or {}).get("version_id"),
                        evidence_bundle_sha256=evidence_bundle_sha,
                        world_state_summary=wait_summary,
                        result_payload={"status": "inconclusive", "reason": "outcome_unknown"},
                    )
                chosen = candidates[0]
                current_branch = chosen["branch"]
                current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                if current_ckpt:
                    summary = current_ckpt.get("world_state_summary") or summary
                    evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                    admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                stage_idx = STAGE_ORDER.index(chosen["stage"])
                continue

            stage = STAGE_ORDER[stage_idx]
            try:
                if stage == "stage_3":
                    adapter = self._adapter_or_default("stage_3")
                    if adapter is None:
                        return self._emit_needs_resources_request(stage="stage_3", branch=current_branch)
                    stage3_ctx = {
                        "contract": contract,
                        "branch": current_branch,
                        "checkpoint": current_ckpt,
                        "world_state_summary": summary,
                        "contradictions": contradictions,
                        "admitted_evidence_ids": admitted_evidence_ids,
                        "execution_context": exec_ctx,
                    }
                    res = adapter(self, stage3_ctx)
                    if inspect.isawaitable(res):
                        res = await res
                    self._record_llm_call("stage_3", int(res.get("llm_calls", 9)))
                    res, nov_reject = await self._enforce_reopen_novelty_after_adapter(
                        stage="stage_3",
                        res=res,
                        branch=current_branch,
                        checkpoint=current_ckpt,
                        retry_adapter_fn=lambda fb=None: adapter(
                            self, {**stage3_ctx, "novelty_feedback": fb} if fb else stage3_ctx
                        ),
                    )
                    if nov_reject is not None:
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=str(nov_reject.get("reason") or "novelty_rejected"),
                            error=str(nov_reject.get("reason") or "Novelty rejection sampling rejected reopen candidate"),
                            already_abandoned=bool(nov_reject.get("abandoned")),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    if res.get("preflight_failed"):
                        if res.get("fork_target") and self.limits.max_backtrack_depth > 0:
                            ft = res["fork_target"]
                            orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                                fallback_branch=current_branch,
                                fallback_ckpt=current_ckpt,
                                target_version_id=ft.get("target_version_id"),
                            )
                            forked = await self.afork_branch(
                                origin_branch_id=orig_bid,
                                origin_checkpoint_id=orig_ckid,
                                origin_version_id=ft["target_version_id"],
                                target_stage=ft["target_stage"],
                                target_kind=ft["target_kind"],
                                fork_reason=ft.get("fork_reason", "review_finding"),
                                reopen_trigger_id=ft.get("trigger_id"),
                                failure_attribution=ft.get("failure_attribution", "core_hypothesis"),
                                constraint_summary=ft.get("constraint_summary"),
                            )
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(ft["target_stage"])
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code="preflight_blocked",
                            error=self._preflight_block_error(res, stage="stage_3"),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    ver = res["version"]
                    rev_fail = self._review_failure(res, stage_label="Stage 3")
                    if rev_fail is not None:
                        reason_code, err_msg = rev_fail
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=reason_code,
                            error=err_msg,
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    versions_by_kind = {"idea": ver}
                    summary = self._summary_with_ancestors(summary, versions_by_kind)
                    ckpt_id = "ckpt-s3-" + digest([self.execution_id, current_branch["branch_id"], ver["version_id"]])[:20]
                    current_ckpt = tree_store.insert_checkpoint(
                        self.conn,
                        checkpoint_id=ckpt_id,
                        execution_id=self.execution_id,
                        round_id=self.round_id,
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage="stage_3",
                        stage_status="active",
                        version_id=ver["version_id"],
                        evidence_bundle_sha256=evidence_bundle_sha,
                        stage_dependency_digest=compute_stage_dependency_digest(
                            contract["version_id"], evidence_bundle_sha, [ver["version_id"]]
                        ),
                        world_state_summary=summary,
                        score_metrics=res.get("score_metrics") or {},
                    )
                    self.runtime.update_tree_cursor(
                        self.execution_id,
                        active_branch_id=current_branch["branch_id"],
                        active_checkpoint_id=ckpt_id,
                    )
                    stage_idx += 1
                    continue

                if stage == "stage_4":
                    adapter = self._adapter_or_default("stage_4")
                    if adapter is None:
                        return self._emit_needs_resources_request(stage="stage_4", branch=current_branch)
                    stage4_ctx = {
                        "contract": contract,
                        "branch": current_branch,
                        "checkpoint": current_ckpt,
                        "world_state_summary": summary,
                        "idea": versions_by_kind.get("idea"),
                        "admitted_evidence_ids": admitted_evidence_ids,
                        "execution_context": exec_ctx,
                    }
                    res = adapter(self, stage4_ctx)
                    if inspect.isawaitable(res):
                        res = await res
                    self._record_llm_call("stage_4", int(res.get("llm_calls", 2)))
                    res, nov_reject = await self._enforce_reopen_novelty_after_adapter(
                        stage="stage_4",
                        res=res,
                        branch=current_branch,
                        checkpoint=current_ckpt,
                        retry_adapter_fn=lambda fb=None: adapter(
                            self, {**stage4_ctx, "novelty_feedback": fb} if fb else stage4_ctx
                        ),
                    )
                    if nov_reject is not None:
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=str(nov_reject.get("reason") or "novelty_rejected"),
                            error=str(nov_reject.get("reason") or "Novelty rejection sampling rejected reopen candidate"),
                            already_abandoned=bool(nov_reject.get("abandoned")),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    ver = res.get("version")
                    if isinstance(ver, Mapping):
                        versions_by_kind["method"] = dict(ver)
                        versions_by_kind.pop("proposal", None)
                        versions_by_kind.pop("experiment_plan", None)
                        summary = self._summary_with_ancestors(summary, versions_by_kind)
                    if res.get("preflight_failed"):
                        if res.get("fork_target") and self.limits.max_backtrack_depth > 0:
                            ft = res["fork_target"]
                            orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                                fallback_branch=current_branch,
                                fallback_ckpt=current_ckpt,
                                target_version_id=ft.get("target_version_id"),
                            )
                            forked = await self.afork_branch(
                                origin_branch_id=orig_bid,
                                origin_checkpoint_id=orig_ckid,
                                origin_version_id=ft["target_version_id"],
                                target_stage=ft["target_stage"],
                                target_kind=ft["target_kind"],
                                fork_reason=ft.get("fork_reason", "review_finding"),
                                reopen_trigger_id=ft.get("trigger_id"),
                                failure_attribution=ft.get("failure_attribution", "method_design"),
                                constraint_summary=ft.get("constraint_summary"),
                            )
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(ft["target_stage"])
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code="preflight_blocked",
                            error=self._preflight_block_error(res, stage="stage_4"),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    if ver is None:
                        ver = res["version"]
                    review = res.get("review")
                    route = (
                        self._route_review_blocker(
                            review, branch=current_branch, checkpoint=current_ckpt, version=ver
                        )
                        if isinstance(review, Mapping) and review
                        else None
                    )
                    if route and route["action"] == "fork_upstream" and self.limits.max_backtrack_depth > 0:
                        orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                            fallback_branch=current_branch,
                            fallback_ckpt=current_ckpt,
                            target_version_id=route["target_version_id"],
                        )
                        forked = await self.afork_branch(
                            origin_branch_id=orig_bid,
                            origin_checkpoint_id=orig_ckid,
                            origin_version_id=route["target_version_id"],
                            target_stage=route["target_stage"],
                            target_kind=route["target_kind"],
                            fork_reason="review_finding",
                            reopen_trigger_id=route["trigger"]["trigger_id"],
                            failure_attribution="core_hypothesis",
                        )
                        current_branch = forked["branch"]
                        current_ckpt = forked["checkpoint"]
                        summary = forked["world_state_summary"]
                        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                        stage_idx = STAGE_ORDER.index(route["target_stage"])
                        continue
                    rev_fail = self._review_failure(res, stage_label="Stage 4")
                    if rev_fail is not None:
                        reason_code, err_msg = rev_fail
                        auto_bt = await self._try_exhaustion_upstream_backtrack(
                            stage="stage_4",
                            reason_code=reason_code,
                            err_msg=err_msg,
                            review=review,
                            failed_version=ver,
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            versions_by_kind=versions_by_kind,
                        )
                        if auto_bt is not None:
                            bt_target_stage, forked = auto_bt
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(bt_target_stage)
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=reason_code,
                            error=err_msg,
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    ckpt_id = "ckpt-s4-" + digest([self.execution_id, current_branch["branch_id"], ver["version_id"]])[:20]
                    current_ckpt = tree_store.insert_checkpoint(
                        self.conn,
                        checkpoint_id=ckpt_id,
                        execution_id=self.execution_id,
                        round_id=self.round_id,
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage="stage_4",
                        stage_status="active",
                        version_id=ver["version_id"],
                        evidence_bundle_sha256=evidence_bundle_sha,
                        stage_dependency_digest=compute_stage_dependency_digest(
                            contract["version_id"], evidence_bundle_sha, [ver["version_id"]]
                        ),
                        world_state_summary=summary,
                        score_metrics=res.get("score_metrics") or {},
                    )
                    self.runtime.update_tree_cursor(
                        self.execution_id,
                        active_branch_id=current_branch["branch_id"],
                        active_checkpoint_id=ckpt_id,
                    )
                    stage_idx += 1
                    continue

                if stage == "stage_5":
                    adapter = self._adapter_or_default("stage_5")
                    if adapter is None:
                        return self._emit_needs_resources_request(stage="stage_5", branch=current_branch)
                    stage5_ctx = {
                        "contract": contract,
                        "branch": current_branch,
                        "checkpoint": current_ckpt,
                        "world_state_summary": summary,
                        "idea": versions_by_kind.get("idea"),
                        "method": versions_by_kind.get("method"),
                        "admitted_evidence_ids": admitted_evidence_ids,
                        "execution_context": exec_ctx,
                    }
                    res = adapter(self, stage5_ctx)
                    if inspect.isawaitable(res):
                        res = await res
                    self._record_llm_call("stage_5", int(res.get("llm_calls", 4)))
                    s0_to_5_max = self._linear_fast_stage_0_to_5_max_calls()
                    if self.execution_profile == "linear_fast" and self.total_llm_calls > s0_to_5_max:
                        raise FrameworkError(
                            "linear_fast_budget_exceeded",
                            f"linear_fast Stage 0->5 LLM calls ({self.total_llm_calls}) exceeded max {s0_to_5_max}",
                        )
                    res, nov_reject = await self._enforce_reopen_novelty_after_adapter(
                        stage="stage_5",
                        res=res,
                        branch=current_branch,
                        checkpoint=current_ckpt,
                        retry_adapter_fn=lambda fb=None: adapter(
                            self, {**stage5_ctx, "novelty_feedback": fb} if fb else stage5_ctx
                        ),
                    )
                    if nov_reject is not None:
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=str(nov_reject.get("reason") or "novelty_rejected"),
                            error=str(nov_reject.get("reason") or "Novelty rejection sampling rejected reopen candidate"),
                            already_abandoned=bool(nov_reject.get("abandoned")),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    ver = res.get("version")
                    if isinstance(ver, Mapping):
                        versions_by_kind["proposal"] = dict(ver)
                        versions_by_kind.pop("experiment_plan", None)
                        summary = self._summary_with_ancestors(summary, versions_by_kind)
                    if res.get("preflight_failed"):
                        if res.get("fork_target") and self.limits.max_backtrack_depth > 0:
                            ft = res["fork_target"]
                            orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                                fallback_branch=current_branch,
                                fallback_ckpt=current_ckpt,
                                target_version_id=ft.get("target_version_id"),
                            )
                            forked = await self.afork_branch(
                                origin_branch_id=orig_bid,
                                origin_checkpoint_id=orig_ckid,
                                origin_version_id=ft["target_version_id"],
                                target_stage=ft["target_stage"],
                                target_kind=ft["target_kind"],
                                fork_reason=ft.get("fork_reason", "review_finding"),
                                reopen_trigger_id=ft.get("trigger_id"),
                                failure_attribution=ft.get("failure_attribution", "method_design"),
                                constraint_summary=ft.get("constraint_summary"),
                            )
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(ft["target_stage"])
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code="preflight_blocked",
                            error=self._preflight_block_error(res, stage="stage_5"),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    if ver is None:
                        ver = res["version"]
                    review = res.get("review")
                    route = (
                        self._route_review_blocker(
                            review, branch=current_branch, checkpoint=current_ckpt, version=ver
                        )
                        if isinstance(review, Mapping) and review
                        else None
                    )
                    if route and route["action"] == "fork_upstream" and self.limits.max_backtrack_depth > 0:
                        orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                            fallback_branch=current_branch,
                            fallback_ckpt=current_ckpt,
                            target_version_id=route["target_version_id"],
                        )
                        forked = await self.afork_branch(
                            origin_branch_id=orig_bid,
                            origin_checkpoint_id=orig_ckid,
                            origin_version_id=route["target_version_id"],
                            target_stage=route["target_stage"],
                            target_kind=route["target_kind"],
                            fork_reason="review_finding",
                            reopen_trigger_id=route["trigger"]["trigger_id"],
                            failure_attribution="method_design" if route["target_kind"] == "method" else "core_hypothesis",
                        )
                        current_branch = forked["branch"]
                        current_ckpt = forked["checkpoint"]
                        summary = forked["world_state_summary"]
                        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                        stage_idx = STAGE_ORDER.index(route["target_stage"])
                        continue
                    rev_fail = self._review_failure(res, stage_label="Stage 5")
                    if rev_fail is not None:
                        reason_code, err_msg = rev_fail
                        auto_bt = await self._try_exhaustion_upstream_backtrack(
                            stage="stage_5",
                            reason_code=reason_code,
                            err_msg=err_msg,
                            review=review,
                            failed_version=ver,
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            versions_by_kind=versions_by_kind,
                        )
                        if auto_bt is not None:
                            bt_target_stage, forked = auto_bt
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(bt_target_stage)
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=reason_code,
                            error=err_msg,
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res
                    is_terminal = target_goal in {"proposal_reviewed", "design_ready"}
                    ckpt_id = "ckpt-s5-" + digest([self.execution_id, current_branch["branch_id"], ver["version_id"]])[:20]
                    current_ckpt = tree_store.insert_checkpoint(
                        self.conn,
                        checkpoint_id=ckpt_id,
                        execution_id=self.execution_id,
                        round_id=self.round_id,
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage="stage_5",
                        stage_status="completed" if is_terminal else "active",
                        version_id=ver["version_id"],
                        evidence_bundle_sha256=evidence_bundle_sha,
                        stage_dependency_digest=compute_stage_dependency_digest(
                            contract["version_id"], evidence_bundle_sha, [ver["version_id"]]
                        ),
                        world_state_summary=summary,
                        score_metrics=res.get("score_metrics") or {},
                    )
                    self.runtime.update_tree_cursor(
                        self.execution_id,
                        active_branch_id=current_branch["branch_id"],
                        active_checkpoint_id=ckpt_id,
                        tree_status="completed" if is_terminal else "active",
                    )
                    if is_terminal:
                        result = {
                            "protocol": PROTOCOL,
                            "status": target_goal,
                            "execution_id": self.execution_id,
                            "branch_id": current_branch["branch_id"],
                            "checkpoint_id": ckpt_id,
                            "final_version_id": ver["version_id"],
                            "llm_calls": self.total_llm_calls,
                            "control_menu_calls": self.control_menu_calls,
                        }
                        self.runtime.finish(self.execution_id, status="completed", result=result)
                        return result
                    stage_idx += 1
                    continue

                if stage == "stage_5b":
                    adapter = self._adapter_or_default("stage_5b")
                    if adapter is None:
                        return self._emit_needs_resources_request(stage="stage_5b", branch=current_branch)
                    stage5b_ctx = {
                        "contract": contract,
                        "branch": current_branch,
                        "checkpoint": current_ckpt,
                        "world_state_summary": summary,
                        "proposal": versions_by_kind.get("proposal"),
                        "admitted_evidence_ids": admitted_evidence_ids,
                        "execution_context": exec_ctx,
                    }
                    res = adapter(self, stage5b_ctx)
                    if inspect.isawaitable(res):
                        res = await res
                    self._record_llm_call("stage_5b", int(res.get("llm_calls", 2)))
                    s5b_max = self._linear_fast_stage_0_to_5_max_calls() + self._linear_fast_stage_5b_extra_max_calls()
                    if (
                        self.execution_profile == "linear_fast"
                        and self.total_llm_calls > s5b_max
                    ):
                        raise FrameworkError(
                            "linear_fast_budget_exceeded",
                            f"linear_fast Stage 0->5b LLM calls ({self.total_llm_calls}) exceeded max {s5b_max}",
                        )

                    if not (res.get("preflight_failed") and res.get("fork_target")):
                        res, nov_reject = await self._enforce_reopen_novelty_after_adapter(
                            stage="stage_5b",
                            res=res,
                            branch=current_branch,
                            checkpoint=current_ckpt,
                            retry_adapter_fn=lambda fb=None: adapter(
                                self, {**stage5b_ctx, "novelty_feedback": fb} if fb else stage5b_ctx
                            ),
                        )
                        if nov_reject is not None:
                            chosen, term_res = self._handle_exhausted_limit(
                                current_branch=current_branch,
                                current_ckpt=current_ckpt,
                                reason_code=str(nov_reject.get("reason") or "novelty_rejected"),
                                error=str(nov_reject.get("reason") or "Novelty rejection sampling rejected reopen candidate"),
                                already_abandoned=bool(nov_reject.get("abandoned")),
                            )
                            if chosen is not None:
                                current_branch = chosen["branch"]
                                current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                                if current_ckpt:
                                    summary = current_ckpt.get("world_state_summary") or summary
                                    evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                    admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                                versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                                stage_idx = STAGE_ORDER.index(chosen["stage"])
                                continue
                            return term_res

                    ver = res.get("version")
                    if isinstance(ver, Mapping):
                        versions_by_kind["experiment_plan"] = dict(ver)
                        summary = self._summary_with_ancestors(summary, versions_by_kind)

                    if res.get("preflight_failed"):
                        if res.get("fork_target") and self.limits.max_backtrack_depth > 0:
                            ft = res["fork_target"]
                            orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                                fallback_branch=current_branch,
                                fallback_ckpt=current_ckpt,
                                target_version_id=ft.get("target_version_id"),
                            )
                            forked = await self.afork_branch(
                                origin_branch_id=orig_bid,
                                origin_checkpoint_id=orig_ckid,
                                origin_version_id=ft["target_version_id"],
                                target_stage=ft["target_stage"],
                                target_kind=ft["target_kind"],
                                fork_reason=ft.get("fork_reason", "review_finding"),
                                reopen_trigger_id=ft.get("trigger_id"),
                                failure_attribution=ft.get("failure_attribution", "plan_protocol"),
                                constraint_summary=ft.get("constraint_summary"),
                            )
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(ft["target_stage"])
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code="preflight_blocked",
                            error=self._preflight_block_error(res, stage="stage_5b"),
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res

                    if ver is None:
                        ver = res["version"]
                    if res.get("waiting_design") and self.limits.allow_waiting_design and self.authorization_scope == "research_preparation":
                        return self._enter_waiting_checkpoint(
                            branch_id=current_branch["branch_id"],
                            parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                            stage="stage_5b",
                            wait_status="waiting_design",
                            version_id=ver["version_id"],
                            evidence_bundle_sha256=evidence_bundle_sha,
                            world_state_summary=summary,
                            result_payload={"final_version_id": ver["version_id"]},
                        )

                    review = res.get("review")
                    route = (
                        self._route_review_blocker(
                            review, branch=current_branch, checkpoint=current_ckpt, version=ver
                        )
                        if isinstance(review, Mapping) and review
                        else None
                    )
                    if route and route["action"] == "fork_upstream" and self.limits.max_backtrack_depth > 0:
                        orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                            fallback_branch=current_branch,
                            fallback_ckpt=current_ckpt,
                            target_version_id=route["target_version_id"],
                        )
                        forked = await self.afork_branch(
                            origin_branch_id=orig_bid,
                            origin_checkpoint_id=orig_ckid,
                            origin_version_id=route["target_version_id"],
                            target_stage=route["target_stage"],
                            target_kind=route["target_kind"],
                            fork_reason="review_finding",
                            reopen_trigger_id=route["trigger"]["trigger_id"],
                            failure_attribution="method_design" if route["target_kind"] in {"method", "proposal"} else "core_hypothesis",
                        )
                        current_branch = forked["branch"]
                        current_ckpt = forked["checkpoint"]
                        summary = forked["world_state_summary"]
                        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                        stage_idx = STAGE_ORDER.index(route["target_stage"])
                        continue
                    rev_fail = self._review_failure(res, stage_label="Stage 5b")
                    if rev_fail is not None:
                        reason_code, err_msg = rev_fail
                        auto_bt = await self._try_exhaustion_upstream_backtrack(
                            stage="stage_5b",
                            reason_code=reason_code,
                            err_msg=err_msg,
                            review=review,
                            failed_version=ver,
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            versions_by_kind=versions_by_kind,
                        )
                        if auto_bt is not None:
                            bt_target_stage, forked = auto_bt
                            current_branch = forked["branch"]
                            current_ckpt = forked["checkpoint"]
                            summary = forked["world_state_summary"]
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(bt_target_stage)
                            continue
                        chosen, term_res = self._handle_exhausted_limit(
                            current_branch=current_branch,
                            current_ckpt=current_ckpt,
                            reason_code=reason_code,
                            error=err_msg,
                        )
                        if chosen is not None:
                            current_branch = chosen["branch"]
                            current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                            if current_ckpt:
                                summary = current_ckpt.get("world_state_summary") or summary
                                evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                                admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                            versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                            stage_idx = STAGE_ORDER.index(chosen["stage"])
                            continue
                        return term_res

                    is_terminal = (
                        self.authorization_scope in {"research_plan", "research_preparation"}
                        or target_goal in {"plan_reviewed", "plan_delivered", "preparation_ready"}
                    )
                    ckpt_id = "ckpt-s5b-" + digest(
                        [self.execution_id, current_branch["branch_id"], ver["version_id"], (current_ckpt or {}).get("checkpoint_id")]
                    )[:20]
                    current_ckpt = tree_store.insert_checkpoint(
                        self.conn,
                        checkpoint_id=ckpt_id,
                        execution_id=self.execution_id,
                        round_id=self.round_id,
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage="stage_5b",
                        stage_status="completed" if is_terminal else "active",
                        version_id=ver["version_id"],
                        evidence_bundle_sha256=evidence_bundle_sha,
                        stage_dependency_digest=compute_stage_dependency_digest(
                            contract["version_id"], evidence_bundle_sha, [ver["version_id"]]
                        ),
                        world_state_summary=summary,
                        score_metrics=res.get("score_metrics") or {},
                    )
                    self.runtime.update_tree_cursor(
                        self.execution_id,
                        active_branch_id=current_branch["branch_id"],
                        active_checkpoint_id=ckpt_id,
                        tree_status="completed" if is_terminal else "active",
                    )
                    if is_terminal:
                        result = {
                            "protocol": PROTOCOL,
                            "status": target_goal,
                            "execution_id": self.execution_id,
                            "branch_id": current_branch["branch_id"],
                            "checkpoint_id": ckpt_id,
                            "final_version_id": ver["version_id"],
                            "llm_calls": self.total_llm_calls,
                            "control_menu_calls": self.control_menu_calls,
                        }
                        self.runtime.finish(self.execution_id, status="completed", result=result)
                        return result
                    stage_idx += 1
                    continue

                if stage == "stage_6":
                    deny_plan_execution(self.conn, config=self.config)
                    if self.authorization_scope != "full_research":
                        raise FrameworkError(
                            "experiment_not_authorized",
                            f"authorization_scope={self.authorization_scope!r} cannot enter Stage 6 execution",
                        )
                    adapter = self._adapter_or_default("stage_6")
                    if adapter is None:
                        if self.limits.allow_waiting_downstream:
                            wait_summary = self._summary_with_ancestors(summary, versions_by_kind)
                            return self._enter_waiting_checkpoint(
                                branch_id=current_branch["branch_id"],
                                parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                                stage="stage_6",
                                wait_status="waiting_downstream",
                                version_id=(current_ckpt or {}).get("version_id"),
                                evidence_bundle_sha256=evidence_bundle_sha,
                                world_state_summary=wait_summary,
                                result_payload={"final_version_id": (current_ckpt or {}).get("version_id")},
                            )
                        return self._emit_needs_resources_request(stage="stage_6", branch=current_branch)
                    res = adapter(
                        self,
                        {
                            "contract": contract,
                            "branch": current_branch,
                            "checkpoint": current_ckpt,
                            "world_state_summary": summary,
                            "experiment_plan": versions_by_kind.get("experiment_plan"),
                            "execution_context": exec_ctx,
                        },
                    )
                    if inspect.isawaitable(res):
                        res = await res
                    if res.get("waiting_downstream") and self.limits.allow_waiting_downstream:
                        wait_summary = self._summary_with_ancestors(summary, versions_by_kind)
                        return self._enter_waiting_checkpoint(
                            branch_id=current_branch["branch_id"],
                            parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                            stage="stage_6",
                            wait_status="waiting_downstream",
                            version_id=(current_ckpt or {}).get("version_id"),
                            evidence_bundle_sha256=evidence_bundle_sha,
                            world_state_summary=wait_summary,
                            result_payload={"final_version_id": (current_ckpt or {}).get("version_id")},
                        )
                    if res.get("fork_target") and self.limits.max_backtrack_depth > 0:
                        ft = res["fork_target"]
                        orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                            fallback_branch=current_branch,
                            fallback_ckpt=current_ckpt,
                            target_version_id=ft.get("target_version_id"),
                        )
                        forked = await self.afork_branch(
                            origin_branch_id=orig_bid,
                            origin_checkpoint_id=orig_ckid,
                            origin_version_id=ft["target_version_id"],
                            target_stage=ft["target_stage"],
                            target_kind=ft["target_kind"],
                            fork_reason=ft.get("fork_reason", "experiment_feedback"),
                            reopen_trigger_id=ft.get("trigger_id"),
                            failure_attribution=ft.get("failure_attribution"),
                            constraint_summary=ft.get("constraint_summary"),
                        )
                        current_branch = forked["branch"]
                        current_ckpt = forked["checkpoint"]
                        summary = forked["world_state_summary"]
                        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                        stage_idx = STAGE_ORDER.index(ft["target_stage"])
                        continue
                    ver = res.get("version") or versions_by_kind.get("experiment_plan")
                    summary = self._summary_with_ancestors(summary, versions_by_kind)
                    ckpt_id = "ckpt-s6-" + digest([self.execution_id, current_branch["branch_id"], (ver or {}).get("version_id")])[:20]
                    current_ckpt = tree_store.insert_checkpoint(
                        self.conn,
                        checkpoint_id=ckpt_id,
                        execution_id=self.execution_id,
                        round_id=self.round_id,
                        branch_id=current_branch["branch_id"],
                        parent_checkpoint_id=current_ckpt["checkpoint_id"] if current_ckpt else None,
                        stage="stage_6",
                        stage_status="completed",
                        version_id=(ver or {}).get("version_id"),
                        evidence_bundle_sha256=evidence_bundle_sha,
                        stage_dependency_digest=compute_stage_dependency_digest(
                            contract["version_id"], evidence_bundle_sha, [(ver or {}).get("version_id") or ""]
                        ),
                        world_state_summary=summary,
                        score_metrics=res.get("score_metrics") or {},
                    )
                    self.runtime.update_tree_cursor(
                        self.execution_id,
                        active_branch_id=current_branch["branch_id"],
                        active_checkpoint_id=ckpt_id,
                        tree_status="completed",
                    )
                    result = {
                        "protocol": PROTOCOL,
                        "status": target_goal if target_goal != "completed" else "completed",
                        "execution_id": self.execution_id,
                        "branch_id": current_branch["branch_id"],
                        "checkpoint_id": ckpt_id,
                        "final_version_id": (ver or {}).get("version_id"),
                        "outcome_disposition": res.get("outcome_disposition"),
                        "llm_calls": self.total_llm_calls,
                        "control_menu_calls": self.control_menu_calls,
                    }
                    self.runtime.finish(self.execution_id, status="completed", result=result)
                    return result
            except (FrameworkError, RuntimeControlError) as exc:
                if exc.code in {
                    "tree_branch_limit_exceeded",
                    "tree_backtrack_depth_exceeded",
                    "tree_lineage_reopen_limit_exceeded",
                    "budget_exceeded",
                    "linear_fast_budget_exceeded",
                }:
                    chosen, term_res = self._handle_exhausted_limit(
                        current_branch=current_branch,
                        current_ckpt=current_ckpt,
                        reason_code=exc.code,
                        error=exc,
                        already_abandoned=False,
                    )
                    if chosen is not None:
                        current_branch = chosen["branch"]
                        current_ckpt = chosen["latest_checkpoint"] or current_ckpt
                        if current_ckpt:
                            summary = current_ckpt.get("world_state_summary") or summary
                            evidence_bundle_sha = current_ckpt.get("evidence_bundle_sha256") or evidence_bundle_sha
                            admitted_evidence_ids = list(summary.get("admitted_evidence_ids") or admitted_evidence_ids)
                        versions_by_kind = self._reconstruct_versions_by_kind(current_branch, current_ckpt, summary)
                        stage_idx = STAGE_ORDER.index(chosen["stage"])
                        continue
                    return term_res
                raise

            stage_idx += 1

        return {"protocol": PROTOCOL, "status": "completed", "execution_id": self.execution_id}

    async def arun(self, *, idempotency_key: str | None = None) -> dict[str, Any]:
        self._lease_lost = False
        exec_state = self._ensure_execution(idempotency_key=idempotency_key)
        self.execution_id = exec_state["execution_id"]
        if exec_state["status"] in TERMINAL:
            return exec_state.get("result") or {"protocol": PROTOCOL, "status": exec_state["status"], "execution_id": self.execution_id}

        owner_token = self.runtime.claim_owner(self.owner_id, ttl_seconds=self.lease_ttl_seconds)
        self._owner_token = owner_token
        stop_event = asyncio.Event()
        hb_task: asyncio.Task[Any] | None = None
        try:
            snap = {
                "database": str((self.workspace / "research.db").resolve()),
                "execution_id": self.execution_id,
                "owner_token": owner_token,
                "control_revision": exec_state["control_revision"],
            }
            with inherited_execution_context(snap):
                # Must call reconcile(execution_id) FIRST before any dispatch.
                exec_state = self.runtime.reconcile(self.execution_id)
                if exec_state["status"] in TERMINAL or exec_state["desired_control"] in {"pause", "stop"}:
                    return exec_state.get("result") or {"protocol": PROTOCOL, "status": exec_state["status"], "execution_id": self.execution_id}
                if exec_state["status"] == "waiting":
                    self.runtime._unsuspend_waiting_jobs(self.execution_id)
                if exec_state["status"] in {"queued", "waiting"}:
                    exec_state = self.runtime.start(self.execution_id, owner_token)
                hb_task = asyncio.create_task(self._heartbeat_loop(owner_token, stop_event))

                active_branch_id = exec_state.get("active_branch_id")
                branch = tree_store.get_branch(self.conn, active_branch_id) if active_branch_id else None
                ckpt = (
                    tree_store.latest_checkpoint(self.conn, active_branch_id, execution_id=self.execution_id)
                    if active_branch_id
                    else None
                )
                start_stage = (ckpt or {}).get("stage") or "stage_0"
                if start_stage == "waiting_downstream":
                    start_stage = "stage_6"
                exec_ctx = ExecutionContext(
                    source="system",
                    actor="tree-engine",
                    execution_id=self.execution_id,
                )
                return await self._run_pipeline_from(
                    start_stage=start_stage,
                    branch=branch,
                    checkpoint=ckpt,
                    exec_ctx=exec_ctx,
                )
        except RuntimeControlError as exc:
            if exc.code == "runtime_lease_lost":
                self._lease_lost = True
                return {"status": "runtime_lease_lost", "execution_id": self.execution_id}
            raise
        finally:
            stop_event.set()
            if hb_task is not None:
                await asyncio.gather(hb_task, return_exceptions=True)
            if self._owner_token is not None:
                try:
                    if self.execution_id and not self._lease_lost:
                        try:
                            self.runtime.acknowledge(self.execution_id)
                        except Exception:
                            pass
                    self.runtime.release(self._owner_token)
                finally:
                    self._owner_token = None

    def run(self, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return _run_coro_sync(self.arun(idempotency_key=idempotency_key))

    async def aresume(self, execution_id: str) -> dict[str, Any]:
        self.execution_id = execution_id
        self._lease_lost = False
        exec_state = self.runtime.get_execution(execution_id)
        if not exec_state:
            raise FrameworkError("execution_missing", execution_id)
        if exec_state["status"] in TERMINAL:
            return exec_state.get("result") or {"protocol": PROTOCOL, "status": exec_state["status"], "execution_id": execution_id}

        owner_token = self.runtime.claim_owner(self.owner_id, ttl_seconds=self.lease_ttl_seconds)
        self._owner_token = owner_token
        stop_event = asyncio.Event()
        hb_task: asyncio.Task[Any] | None = None
        try:
            snap = {
                "database": str((self.workspace / "research.db").resolve()),
                "execution_id": execution_id,
                "owner_token": owner_token,
                "control_revision": exec_state["control_revision"],
            }
            with inherited_execution_context(snap):
                exec_state = self.runtime.reconcile(execution_id)
                if exec_state["status"] in TERMINAL or exec_state["desired_control"] in {"pause", "stop"}:
                    return exec_state.get("result") or {"protocol": PROTOCOL, "status": exec_state["status"], "execution_id": execution_id}
                if exec_state["status"] in {"waiting", "paused", "queued"}:
                    existing_contract = self.research.current_contract()
                    if existing_contract is not None:
                        self._ensure_mandate_for_scope(existing_contract)
                    if exec_state["status"] == "paused":
                        self.runtime.control(
                            execution_id,
                            "resume",
                            expected_control_revision=exec_state["control_revision"],
                            idempotency_key=f"tree-resume:{execution_id}:{exec_state['control_revision']}",
                            reason="TreePipelineEngine resume",
                        )
                    exec_state = self.runtime.start(execution_id, owner_token)
                hb_task = asyncio.create_task(self._heartbeat_loop(owner_token, stop_event))

                # Restore from latest checkpoint + WorldStateSummary (never full conversation history).
                active_branch_id = exec_state.get("active_branch_id")
                branch = tree_store.get_branch(self.conn, active_branch_id) if active_branch_id else None
                ckpt = (
                    tree_store.latest_checkpoint(self.conn, active_branch_id, execution_id=execution_id)
                    if active_branch_id
                    else None
                )
                start_stage = (ckpt or {}).get("stage") or "stage_0"
                if start_stage == "waiting_downstream":
                    start_stage = "stage_6"

                # Check if confirmed unconsumed reopen_triggers exist for this execution.
                confirmed_triggers = tree_store.list_reopen_triggers(
                    self.conn, execution_id, round_id=self.round_id, confirmed_only=True
                )
                consumed_ids = {
                    c["reopen_trigger_id"]
                    for c in tree_store.list_checkpoints(self.conn, execution_id=execution_id, round_id=self.round_id)
                    if c.get("reopen_trigger_id")
                }
                pending_trigger = next(
                    (
                        t for t in confirmed_triggers
                        if t["trigger_id"] not in consumed_ids
                        and t.get("failure_attribution") not in FORBIDDEN_BACKTRACK_ATTRIBUTIONS
                    ),
                    None,
                )
                active_trigger_kind: str | None = None
                extra_evidence_ids: list[str] = []
                if pending_trigger is not None and branch is not None:
                    active_trigger_kind = str(pending_trigger["trigger_kind"])
                    if active_trigger_kind == "new_evidence" and pending_trigger.get("trigger_ref"):
                        extra_evidence_ids.append(str(pending_trigger["trigger_ref"]))
                    target_stage = KIND_TO_STAGE[pending_trigger["target_kind"]]
                    orig_bid, orig_ckid = self._resolve_origin_branch_and_ckpt(
                        fallback_branch=branch,
                        fallback_ckpt=ckpt,
                        target_version_id=pending_trigger.get("target_version_id"),
                    )
                    try:
                        forked = await self.afork_branch(
                            origin_branch_id=orig_bid,
                            origin_checkpoint_id=orig_ckid,
                            origin_version_id=pending_trigger["target_version_id"],
                            target_stage=target_stage,
                            target_kind=pending_trigger["target_kind"],
                            fork_reason="experiment_feedback" if pending_trigger["trigger_kind"] == "experiment_feedback" else pending_trigger["trigger_kind"],
                            reopen_trigger_id=pending_trigger["trigger_id"],
                            trigger_kind=pending_trigger["trigger_kind"],
                            affected_fields=pending_trigger.get("affected_fields") or (),
                            failure_attribution=pending_trigger.get("failure_attribution"),
                        )
                        branch = forked["branch"]
                        ckpt = forked["checkpoint"]
                        start_stage = target_stage
                    except (FrameworkError, RuntimeControlError) as exc:
                        if exc.code in {
                            "tree_branch_limit_exceeded",
                            "tree_backtrack_depth_exceeded",
                            "tree_lineage_reopen_limit_exceeded",
                            "budget_exceeded",
                        }:
                            chosen, term_res = self._handle_exhausted_limit(
                                current_branch=branch,
                                current_ckpt=ckpt,
                                reason_code=exc.code,
                                error=exc,
                                already_abandoned=False,
                            )
                            if chosen is not None:
                                branch = chosen["branch"]
                                ckpt = chosen["latest_checkpoint"] or ckpt
                                start_stage = chosen["stage"]
                            else:
                                return term_res
                        else:
                            raise

                exec_ctx = ExecutionContext(
                    source="system",
                    actor="tree-engine-resume",
                    execution_id=execution_id,
                )
                return await self._run_pipeline_from(
                    start_stage=start_stage,
                    branch=branch,
                    checkpoint=ckpt,
                    exec_ctx=exec_ctx,
                    trigger_kind=active_trigger_kind,
                    new_evidence_ids=extra_evidence_ids,
                )
        except RuntimeControlError as exc:
            if exc.code == "runtime_lease_lost":
                self._lease_lost = True
                return {"status": "runtime_lease_lost", "execution_id": self.execution_id}
            raise
        finally:
            stop_event.set()
            if hb_task is not None:
                await asyncio.gather(hb_task, return_exceptions=True)
            if self._owner_token is not None:
                try:
                    if self.execution_id and not self._lease_lost:
                        try:
                            self.runtime.acknowledge(self.execution_id)
                        except Exception:
                            pass
                    self.runtime.release(self._owner_token)
                finally:
                    self._owner_token = None

    def resume(self, execution_id: str) -> dict[str, Any]:
        return _run_coro_sync(self.aresume(execution_id))
