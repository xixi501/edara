"""Offline deterministic tests for Milestone M2.2 TreePipelineEngine & integrations."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from edara.framework.bench import ideabench_run
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.epistemic import validate_epistemic_tags
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.execution.store import canonical, digest, transaction
from edara.framework.experiments.models import AnalysisDefinition
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.scout.models import WorkItem
from edara.framework.scout.db import ensure_schema as ensure_scout_schema
from edara.framework.policy import cli as policy_cli
from edara.framework.policy import runtime as policy_runtime, tree_store, verify_ledger
from edara.framework.policy.tree_engine import (
    LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS,
    LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS,
    PROTOCOL,
    WORLD_STATE_MAX_BYTES,
    ExecutionProfileLimits,
    TreePipelineEngine,
    build_world_state_summary,
    compute_stage_dependency_digest,
)
from edara.framework.providers import live as providers_live
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext, VersionRequest
from edara.framework.research.policy import LIGHT_POLICY
from edara.framework.research.reviews import Reviewer
from edara.framework.research.service import ResearchService


# ---------------------------------------------------------------------------
# Offline Counting Fake Clients & Seed Helpers
# ---------------------------------------------------------------------------


def _seed_gap(conn, gap_id: str, motif: str = "missing_bridge", claim: str = "Claim") -> None:
    gap_data = {
        "gap_id": gap_id,
        "motif": motif,
        "claim": claim,
        "evidence_ids": ["e-1"],
        "mechanism_ids": [],
        "conditions": [],
        "reason": "Reason",
        "rq_ids": ["rq-1"],
    }
    conn.execute(
        "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
        (
            f"material:gap:{gap_id}",
            digest(gap_data),
            "research_material",
            "fixture",
            canonical({"material_kind": "gap", "material_id": gap_id, "data": gap_data}),
            now(),
        ),
    )


class CountingSearchClient:
    """Deterministic offline search client with call counter."""

    def __init__(self) -> None:
        self.calls = 0
        self.queries: list[str] = []

    def clone(self) -> "CountingSearchClient":
        return self

    async def asearch(self, query: str, max_results: int = 10) -> list[WorkItem]:
        self.calls += 1
        self.queries.append(query)
        works: list[WorkItem] = []
        for idx in range(min(5, max_results)):
            works.append(
                WorkItem(
                    source="openalex",
                    external_id=f"oa-{idx}",
                    title=f"Adaptive Sparse Attention Study {idx}",
                    year="2023",
                    url=f"https://example.org/paper/{idx}",
                    abstract=(
                        f"Study {idx} evaluates adaptive sparse routing and KV budget allocation "
                        "across controlled benchmarks with bounded latency."
                    ),
                )
            )
        return works


class CountingAdmissionRunner:
    """Offline admission runner that persists admitted papers/evidence and counts extractor calls."""

    def __init__(self, db: Database, *, evidence_per_paper: int = 1) -> None:
        self.db = db
        self.workspace = db.path.parent
        self.evidence_per_paper = evidence_per_paper
        self.extractor_calls = 0
        self.triage_calls = 0

    async def arun(self, work: dict, **kwargs) -> dict:
        if self.triage_calls == 0:
            self.triage_calls += 1  # 1 CorpusTriage pass on first batch
        self.extractor_calls += 1
        paper_id = f"paper-{work['hit_id']}"
        sec_id = f"sec-{paper_id}"
        stamp = now()
        ev_items: list[dict] = []
        with transaction(self.db.conn):
            self.db.conn.execute(
                "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    paper_id,
                    work.get("title") or paper_id,
                    "openalex",
                    digest({"paper_id": paper_id}),
                    f"raw/{paper_id}",
                    "fake",
                    "parsed",
                    stamp,
                ),
            )
            self.db.conn.execute(
                "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    sec_id,
                    paper_id,
                    1,
                    "Results",
                    f"Empirical study {paper_id} shows bounded accuracy gain.",
                    digest({"sec": sec_id}),
                    stamp,
                ),
            )
            for idx in range(self.evidence_per_paper):
                ev_id = f"ev-{paper_id}-{idx}"
                claim = f"Claim {idx} from {work.get('title', paper_id)}: controlled routing improves accuracy."
                quote = f"Empirical study {paper_id} shows bounded accuracy gain."
                self.db.conn.execute(
                    "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (ev_id, paper_id, sec_id, "atom", claim, "{}", quote, "admitted", "accepted", stamp),
                )
                ev_items.append(
                    {
                        "evidence_id": ev_id,
                        "paper_id": paper_id,
                        "section_id": sec_id,
                        "kind": "atom",
                        "claim": claim,
                        "quote": quote,
                        "status": "admitted",
                        "review_status": "accepted",
                    }
                )
        return {"status": "admitted", "paper_id": paper_id, "evidence_items": ev_items}


class CountingVerifierClient:
    """Offline batched EntailmentVerifier client counting batched calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "") -> dict:
        self.calls += 1
        req = json.loads(user)
        items = req.get("items") or []
        return {
            "checks": [
                {
                    "evidence_id": item["evidence_id"],
                    "verdict": "entailed",
                    "rationale": "Quote directly supports claim.",
                    "hedged_claim": None,
                }
                for item in items
            ]
        }


class CountingAuthorClient:
    """Deterministic offline author/ideation/planner client counting every call."""

    def __init__(self, *, model_family: str = "author-family") -> None:
        self.profile = SimpleNamespace(model_family=model_family)
        self.db = None
        self.calls: list[dict] = []
        self._idea_counter = 0
        self._stage_seq = 0
        self._stage_counts: dict[str, int] = {}

    def complete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "") -> dict:
        self.calls.append({"method": "complete_json", "kind": kind, "job_id": job_id})
        payload = json.loads(user)
        if kind == "topic_plan":
            return {
                "topic": payload["topic"],
                "scope": "Controlled comparative research scope.",
                "research_questions": [
                    "Does adaptive allocation outperform fixed allocation?",
                    "Under what context budget does the gain hold?",
                ],
                "scope_question_indices": [1, 2],
                "required_question_indices_by_stage": {
                    "idea": [1],
                    "method": [1],
                    "proposal": [1],
                },
                "query_directions": [
                    {"name": "primary", "queries": ["adaptive routing allocation"]}
                ],
                "inclusion": ["controlled empirical studies"],
                "exclusion": ["non-empirical opinion pieces"],
                "min_papers": 4,
                "max_papers": 6,
            }
        if kind == "contracrow_extract":
            evs = payload.get("evidence_items") or []
            if len(evs) >= 2:
                return {
                    "contradictions": [
                        {
                            "claim_a_id": evs[0]["evidence_id"],
                            "claim_b_id": evs[1]["evidence_id"],
                            "conflict_summary": "Gain holds at short context but degrades under overflow.",
                            "condition_gap": "Context length regime differs across papers.",
                        }
                    ]
                }
            return {"contradictions": []}
        if kind == "divergent_ideation":
            self._idea_counter += 1
            idx = self._idea_counter
            mechanisms = (
                "Dynamic entropy-threshold head pruning with hysteresis gate",
                "Gradient-free quantile routing across sparse memory buckets",
                "Two-stage token-importance calibration under latency cap",
                "Spectral low-rank residual gating per transformer block",
            )
            mech = mechanisms[(idx - 1) % len(mechanisms)]
            return {
                "gap_id": f"gap-div-{idx}",
                "title": f"Orthogonal Idea {idx}: {mech[:36]}",
                "evidence_ids": list((payload.get("evidence_ids") or [])[:2]),
                "mechanism": mech,
                "prediction": f"Raises matched benchmark accuracy by >= 2% under design {idx}.",
                "falsifier": f"Refuted if matched accuracy delta <= 0 across seeds for design {idx}.",
            }
        if kind == "pairwise_elo":
            return {
                "winner": "A",
                "rationale": "Stronger quantitative falsifier and boundary clarity.",
                "contrast_basis": {
                    "covered_by_prior_work": "Fixed uniform allocation baselines",
                    "new_prediction_or_test": "Controlled regime crossover test",
                    "research_value": "Resolves context-overflow trade-off",
                    "boundary": "Bounded to matched compute budget",
                },
            }
        if kind == "evolution_refine":
            cand = dict(payload.get("candidate") or {})
            cand["mechanism"] = str(cand.get("mechanism") or "Refined mechanism") + " with explicit crossover bound"
            return cand
        return {"ok": True}

    def generate_json(self, payload: dict) -> dict:
        stage = payload.get("stage") or "unknown"
        self.calls.append({"method": "generate_json", "kind": stage})
        if stage == "method":
            self._stage_seq += 1
            idx = self._stage_counts.get("method", 0)
            self._stage_counts["method"] = idx + 1
            idea_title = str((payload.get("idea") or {}).get("title") or "base")
            variants = (
                {
                    "title": f"Entropy-Threshold Head Pruning Protocol ({idea_title})",
                    "steps": [
                        "Compute per-head Shannon entropy over key-value attention maps during prefill.",
                        "Prune low-entropy attention heads dynamically with hysteresis guardrails.",
                    ],
                    "validation": ["Measure perplexity vs sparsity Pareto frontier on long sequences."],
                    "risks": ["Sudden pruning oscillation near threshold boundary."],
                },
                {
                    "title": f"Walsh-Hadamard Spectral Sketching Pipeline ({idea_title})",
                    "steps": [
                        "Project residual hidden states onto orthogonal Walsh-Hadamard frequency buckets.",
                        "Reconstruct dominant spectral components via quantile threshold decoding.",
                    ],
                    "validation": ["Evaluate needle-in-haystack retrieval recall across 32k context windows."],
                    "risks": ["Spectral aliasing under non-stationary prompt distributions."],
                },
                {
                    "title": f"Bayesian Token-Utility Eviction Schedule ({idea_title})",
                    "steps": [
                        "Maintain posterior variance estimates of token saliency across transformer layers.",
                        "Evict redundant cached tokens sequentially under strict latency SLA constraints.",
                    ],
                    "validation": ["Track tail latency p99 and downstream exact-match QA score."],
                    "risks": ["Posterior drift during multi-turn conversational shifts."],
                },
                {
                    "title": f"Hierarchical Wavelet KV-Segment Compression ({idea_title})",
                    "steps": [
                        "Decompose historical key-value segments using Haar wavelet multiresolution filters.",
                        "Retain coarse approximation coefficients while quantizing detail subbands.",
                    ],
                    "validation": ["Compare throughput tokens-per-second and ROUGE-L fidelity on summarization."],
                    "risks": ["Boundary artifacts at segment transition checkpoints."],
                },
            )
            chosen = dict(variants[idx % len(variants)])
            chosen["required_evidence"] = list((payload.get("evidence_ids") or ())[:2])
            return chosen
        if stage == "proposal":
            self._stage_seq += 1
            idx = self._stage_counts.get("proposal", 0)
            self._stage_counts["proposal"] = idx + 1
            method_in = payload.get("method") or {}
            ev_refs = list((payload.get("evidence_ids") or ())[:2])
            variants = (
                {
                    "title": "Hysteresis Entropy Pruning Study",
                    "problem": payload.get("topic") or "Dense multi-head attention exhausts GPU memory under long horizons.",
                    "gap": "Static head masks ignore query-dependent entropy shifts.",
                    "idea": "Gate redundant heads dynamically using smoothed Shannon entropy thresholds.",
                },
                {
                    "title": "Orthogonal Hadamard Sketching Study",
                    "problem": "Full-rank KV tensors create bandwidth bottlenecks during autoregressive decoding.",
                    "gap": "Low-rank SVD projections require expensive per-step eigendecomposition.",
                    "idea": "Apply fast Walsh-Hadamard transforms with sparse quantile sketch recovery.",
                },
                {
                    "title": "Bayesian Saliency Eviction Study",
                    "problem": "Heuristic FIFO cache eviction drops pivotal early-context anchor tokens.",
                    "gap": "Deterministic L1 norms neglect epistemic uncertainty over future attention.",
                    "idea": "Score token retention via Bayesian posterior utility under strict latency caps.",
                },
                {
                    "title": "Multiresolution Wavelet KV Study",
                    "problem": "Uniform quantization degrades fine-grained local syntax near recent tokens.",
                    "gap": "Single-scale compression treats distant and recent memory identically.",
                    "idea": "Compress stale segments with hierarchical Haar wavelets and mixed-precision subbands.",
                },
            )
            chosen = dict(variants[idx % len(variants)])
            chosen["method"] = list(method_in.get("steps") or ["Compare baseline vs treatment across controlled runs."])
            chosen["validation"] = list(method_in.get("validation") or ["Paired delta evaluation across seeds."])
            chosen["risks"] = list(method_in.get("risks") or [])
            chosen["unknowns"] = []
            chosen["rq_coverage"] = {"rq-1": "addressed"}
            chosen["claims"] = [
                {
                    "section": "method",
                    "text": chosen["idea"],
                    "evidence_ids": ev_refs,
                }
            ]
            return chosen
        if stage == "experiment_plan":
            idx = self._stage_counts.get("experiment_plan", 0)
            self._stage_counts["experiment_plan"] = idx + 1
            variants = (
                {
                    "objective": "Benchmark Shannon entropy head-pruning thresholds across long-context perplexity slices.",
                    "hypothesis": "Hysteresis entropy gating reduces KV footprint by 35% without perplexity degradation.",
                    "alternative_explanations": ["Layer-norm scale drift confounds entropy estimates"],
                    "conditions": ["dense_baseline", "entropy_hysteresis_pruning"],
                    "falsification": "Refuted if held-out perplexity increases by more than 0.5 points.",
                    "sampling_plan": "n=120 long-document sequences stratified by length bucket.",
                    "sample_size_rationale": "Power > 0.85 for 0.5 perplexity margin.",
                    "decision_rules": ["Accept if KV footprint <= 65% and perplexity delta <= 0.5."],
                    "protocol": [
                        {
                            "node_id": "eval-entropy-1",
                            "kind": "compute",
                            "purpose": "Evaluate dense baseline vs entropy hysteresis pruning on long sequences",
                            "dependencies": [],
                        }
                    ],
                },
                {
                    "objective": "Evaluate Walsh-Hadamard spectral sketching on 32k needle-in-haystack retrieval benchmarks.",
                    "hypothesis": "Orthogonal frequency sketching preserves 99% retrieval recall at half memory bandwidth.",
                    "alternative_explanations": ["Positional RoPE phase collision reduces recall"],
                    "conditions": ["full_kv_baseline", "hadamard_quantile_sketch"],
                    "falsification": "Refuted if needle retrieval recall drops below dense baseline by > 1%.",
                    "sampling_plan": "n=160 synthetic needle prompts across 4 depth quartiles.",
                    "sample_size_rationale": "Power > 0.90 for 1% recall difference.",
                    "decision_rules": ["Accept if recall >= 99% of dense baseline across all quartiles."],
                    "protocol": [
                        {
                            "node_id": "eval-hadamard-2",
                            "kind": "compute",
                            "purpose": "Benchmark Hadamard quantile sketch retrieval across 32k depth quartiles",
                            "dependencies": [],
                        }
                    ],
                },
                {
                    "objective": "Measure p99 tail latency and QA exact-match under Bayesian token-utility eviction.",
                    "hypothesis": "Posterior saliency eviction cuts p99 decoding latency by 25% at fixed accuracy.",
                    "alternative_explanations": ["Batch padding variance dominates tail latency"],
                    "conditions": ["fifo_eviction_baseline", "bayesian_utility_eviction"],
                    "falsification": "Refuted if QA F1 drops or p99 latency reduction < 15%.",
                    "sampling_plan": "n=200 multi-turn QA dialogues across 3 random seeds.",
                    "sample_size_rationale": "Power > 0.80 for 15% latency improvement.",
                    "decision_rules": ["Accept if p99 latency drops >= 15% and QA F1 delta >= 0."],
                    "protocol": [
                        {
                            "node_id": "eval-bayesian-3",
                            "kind": "compute",
                            "purpose": "Measure p99 decoding latency and QA exact match across multi-turn seeds",
                            "dependencies": [],
                        }
                    ],
                },
                {
                    "objective": "Quantify generation throughput and ROUGE-L fidelity for Haar wavelet KV compression.",
                    "hypothesis": "Hierarchical wavelet subband quantization doubles throughput on multi-doc summarization.",
                    "alternative_explanations": ["Short-context warmup overhead masks throughput gains"],
                    "conditions": ["fp16_cache_baseline", "haar_wavelet_kv_quant"],
                    "falsification": "Refuted if ROUGE-L drops > 1% or throughput gain < 1.5x.",
                    "sampling_plan": "n=150 multi-document summarization clusters.",
                    "sample_size_rationale": "Power > 0.85 for 1% ROUGE-L equivalence bound.",
                    "decision_rules": ["Accept if throughput >= 1.5x and ROUGE-L delta >= -1%."],
                    "protocol": [
                        {
                            "node_id": "eval-wavelet-4",
                            "kind": "compute",
                            "purpose": "Profile Haar wavelet KV compression throughput and ROUGE-L scores",
                            "dependencies": [],
                        }
                    ],
                },
            )
            chosen = dict(variants[idx % len(variants)])
            return {
                **({"proposal_version_id": payload["proposal_version_id"]} if payload.get("proposal_version_id") else {}),
                **({"mandate_version": payload["mandate_version"]} if payload.get("mandate_version") else {}),
                "rq_ids": list(payload.get("rq_ids") or ["rq-1"]),
                "purpose": "exploratory",
                "independent_unit": "trial_seed",
                "units": ["accuracy"],
                "randomization": "stratified_by_seed",
                "seeds": [0, 1, 2],
                "dataset_split_id": "split-dev-v1",
                "stop_conditions": ["max_epochs_reached", "budget_exhausted"],
                "analysis": {
                    "estimand": "paired_difference",
                    "metrics": ["accuracy"],
                    "independent_unit": "trial_seed",
                    "aggregation": "mean",
                    "missing_rule": "error",
                    "uncertainty_method": "bootstrap",
                    "interpretation_rules": ["Accept if lower CI bound > 0"],
                },
                "resource_requirements": {"model_api": [], "compute": [], "access": []},
                **chosen,
            }
        return {}


class CountingFakeReviewerClient(FakeStageClient):
    def __init__(self, db: Database, *, counter: list[int], **kwargs) -> None:
        super().__init__(db, **kwargs)
        self._counter = counter

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        self._counter.append(1)
        return super().complete_json(system, user, job_id=job_id, kind=kind)


def _cross_family_reviewers(db: Database, counter: list[int]) -> list[Reviewer]:
    families = ("reviewer-claude", "reviewer-gemini", "reviewer-gpt")
    return [
        Reviewer(
            reviewer_id=f"rev-{idx}",
            model_family=fam,
            config_hash=hashlib.sha256(f"rev-{fam}".encode()).hexdigest(),
            client=CountingFakeReviewerClient(db, counter=counter),
        )
        for idx, fam in enumerate(families)
    ]


def _setup_workspace(tmp_path: Path, *, adopt_light_policy: bool = True) -> tuple[Path, Database]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db = Database(ws / "research.db")
    rt = RuntimeService(db.conn)
    rt.initialize()
    svc = ResearchService(db.conn)
    svc.initialize()
    ensure_scout_schema(db)
    tree_store.ensure_tree_schema(db.conn)
    if adopt_light_policy:
        preview = svc.review_policy_preview(LIGHT_POLICY)
        svc.apply_review_policy(
            preview,
            idempotency_key="init-light",
            execution_context={"source": "test", "actor": "setup"},
        )
    return ws, db


def _seed_stage0_2_data(db: Database, svc: ResearchService) -> tuple[dict, str]:
    contract = svc.register_contract(
        {
            "topic": "Adaptive routing under bounded memory",
            "rq_ids": ["rq-1", "rq-2"],
            "research_questions": [
                "Does adaptive routing outperform fixed baselines?",
                "Under what context budget does the gain hold?",
            ],
            "scope_rq_ids": ["rq-1", "rq-2"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        }
    )
    stamp = now()
    with transaction(db.conn):
        db.conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("p-1", "Paper 1", "fixture", "raw-p1", "raw/p1", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s-1", "p-1", 1, "Results", "Adaptive routing beats uniform allocation.", "sec-p1", stamp),
        )
        for eid in ("e-1", "e-2", "e-3"):
            db.conn.execute(
                "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    "p-1",
                    "s-1",
                    "atom",
                    f"Evidence {eid} supports calibrated gain.",
                    "{}",
                    "Adaptive routing beats uniform allocation.",
                    "admitted",
                    "accepted",
                    stamp,
                ),
            )
    return contract, "e-1"


def _sample_plan_payload(proposal_version_id: str, mandate_version: str, **overrides) -> dict:
    payload = {
        "proposal_version_id": proposal_version_id,
        "mandate_version": mandate_version,
        "rq_ids": ["rq-1"],
        "purpose": "exploratory",
        "dataset_split_id": "split-dev-v1",
        "objective": "Measure paired accuracy delta over baseline.",
        "hypothesis": "Calibrated routing improves accuracy by >= 2%.",
        "alternative_explanations": ["Seed variance across runs"],
        "conditions": ["baseline", "calibrated_routing"],
        "falsification": "Refuted if accuracy gain < 2% on paired items.",
        "independent_unit": "item",
        "sampling_plan": "n=100 paired items per condition",
        "sample_size_rationale": "Power > 0.8 for paired delta",
        "units": ["accuracy"],
        "randomization": "stratified_by_seed",
        "seeds": [0, 1, 2],
        "protocol": [
            {
                "node_id": "eval-1",
                "kind": "compute",
                "purpose": "Evaluate baseline vs treatment across seeds to control seed variance",
                "dependencies": [],
            }
        ],
        "data": [],
        "analysis": AnalysisDefinition(
            estimand="Mean accuracy delta",
            metrics=("accuracy",),
            independent_unit="item",
            aggregation="mean",
            missing_rule="error",
            uncertainty_method="bootstrap",
            interpretation_rules=("Accept if delta >= 2% and p < 0.05",),
        ).model_dump(mode="json"),
        "resource_requirements": {"model_api": [], "compute": [], "access": []},
        "stop_conditions": ["budget_exhausted"],
        "decision_rules": ["Accept if accuracy gain >= 2% and p < 0.05"],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. ExecutionProfileLimits
# ---------------------------------------------------------------------------


def test_execution_profile_limits_matrix_and_validation():
    lf = ExecutionProfileLimits.for_profile("linear_fast")
    assert (lf.max_branches_per_run, lf.max_backtrack_depth, lf.per_lineage_reopen_limit) == (1, 0, 0)
    assert (lf.allow_waiting_design, lf.allow_waiting_downstream, lf.max_local_repairs) == (False, False, 1)

    tr = ExecutionProfileLimits.for_profile("tree_research")
    assert (tr.max_branches_per_run, tr.max_backtrack_depth, tr.per_lineage_reopen_limit) == (6, 2, 2)
    assert (tr.allow_waiting_design, tr.allow_waiting_downstream, tr.max_local_repairs) == (True, False, 1)

    rsi_default = ExecutionProfileLimits.for_profile("rsi_closed_loop")
    assert (rsi_default.max_branches_per_run, rsi_default.max_backtrack_depth, rsi_default.per_lineage_reopen_limit) == (6, 2, 2)
    assert (rsi_default.allow_waiting_design, rsi_default.allow_waiting_downstream) == (True, True)

    rsi_high = ExecutionProfileLimits.for_profile("rsi_closed_loop", {"high_budget_authorized": True})
    assert (rsi_high.max_branches_per_run, rsi_high.max_backtrack_depth, rsi_high.per_lineage_reopen_limit) == (10, 3, 2)
    assert (rsi_high.allow_waiting_design, rsi_high.allow_waiting_downstream) == (True, True)

    # Non-boolean high_budget_authorized must be rejected strictly.
    with pytest.raises(FrameworkError) as exc_bool:
        policy_runtime.freeze_runtime_config({"execution_profile": "rsi_closed_loop", "high_budget_authorized": 1})
    assert exc_bool.value.code == "execution_config_invalid"

    with pytest.raises(FrameworkError) as exc_prof:
        ExecutionProfileLimits.for_profile("unknown_profile")
    assert exc_prof.value.code == "tree_profile_invalid"


# ---------------------------------------------------------------------------
# 2. linear_fast End-to-End Stage 0 -> Stage 5 Call Budget Verification
# ---------------------------------------------------------------------------


def test_linear_fast_stage0_to_stage5_end_to_end_llm_budget(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        search_client = CountingSearchClient()
        admission_runner = CountingAdmissionRunner(db, evidence_per_paper=1)
        verifier_client = CountingVerifierClient()
        author_client = CountingAuthorClient(model_family="author-family")
        review_calls: list[int] = []
        reviewers = _cross_family_reviewers(db, review_calls)

        engine = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            budget_microusd=100_000,
            config={
                "topic": "Adaptive KV budget allocation",
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "min_papers": 4,
                "max_papers": 5,
                "initial_ideas": 4,
                "enable_evolution": True,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": "proposal_reviewed",
                },
            },
            search_client=search_client,
            admission_runner=admission_runner,
            verifier_client=verifier_client,
            fast_extract_client=author_client,
            author_client=author_client,
            reviewers=reviewers,
        )
        result = engine.run(idempotency_key="linear-fast-e2e-1")
        assert result["status"] == "proposal_reviewed"
        assert result["control_menu_calls"] == 0
        assert engine.control_menu_calls == 0

        # Stage 1 search uses 0 LLM calls.
        assert search_client.calls >= 1
        # Verify genuine model call invocations across all offline mock clients under locked LEGACY_POLICY:
        # Stage 0 (1) + Stage 2 (triage=1 + extractor=5 + verifier=1 + contracrow=1 = 8)
        # + Stage 3 (4 divergent + 3..6 Elo + 1 evo + 2..3 targeted novelty + 3 reviewers)
        # + Stage 4 (1+3) + Stage 5 (1+3)
        stage0_2_calls = (
            sum(1 for c in author_client.calls if c["kind"] in {"topic_plan", "contracrow_extract"})
            + admission_runner.triage_calls
            + admission_runner.extractor_calls
            + verifier_client.calls
        )
        stage3_5_author_calls = sum(
            1 for c in author_client.calls if c["kind"] not in {"topic_plan", "contracrow_extract"}
        )
        genuine_total_calls = stage0_2_calls + stage3_5_author_calls + len(review_calls)
        assert 28 <= genuine_total_calls <= 36, (
            f"Expected 28-36 typical LLM calls under LEGACY_POLICY + Stage 3 novelty search, got {genuine_total_calls} "
            f"(stage0_2={stage0_2_calls}, stage3_5_author={stage3_5_author_calls}, reviews={len(review_calls)})"
        )
        assert len(review_calls) == 9
        assert engine.total_llm_calls == genuine_total_calls
        assert engine.total_llm_calls <= LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS == 100
        assert LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS == 20
        assert engine._linear_fast_can_afford(stage="stage_5", stage_author_calls=1, extra_calls=60) is True
        assert engine._linear_fast_can_afford(stage="stage_5b", stage_author_calls=1, extra_calls=80) is True
        engine_override = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "linear_fast_stage_0_to_5_max_calls": 110,
                "linear_fast_stage_5b_extra_max_calls": 25,
            },
        )
        assert engine_override._linear_fast_stage_0_to_5_max_calls() == 110
        assert engine_override._linear_fast_stage_5b_extra_max_calls() == 25

        # Offline read-only verify-ledger passes on the produced DB.
        ledger = verify_ledger.verify_ledger(ws, full=True)
        assert ledger["ok"] is True, ledger["issues"]
        assert ledger["summary"]["tree_branches"] == 1
        assert ledger["summary"]["tree_checkpoints"] >= 4
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Stage 5b / Stage 6 fork_branch + Stage 0-2 Zero-Cost Reuse & Incremental
# ---------------------------------------------------------------------------


def test_stage5b_and_stage6_fork_reuse_stage0_to_2_and_incremental_triggers(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        search_calls = 0
        stage0_calls = 0
        stage12_calls = 0

        async def stage_0(eng: TreePipelineEngine, _exec_ctx: ExecutionContext):
            nonlocal stage0_calls
            stage0_calls += 1
            contract = eng.research.current_contract()
            if contract is None or stage0_calls > 1:
                contract = eng.research.register_contract(
                    {
                        "topic": f"Adaptive routing contract v{stage0_calls}",
                        "rq_ids": ["rq-1"],
                        "research_questions": ["Does calibrated routing improve accuracy?"],
                        "scope_rq_ids": ["rq-1"],
                        "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
                    }
                )
            from edara.framework.experiments.responsibility import (
                EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy, save_mandate,
            )
            from edara.framework.policy.bootstrap import _ensure_mandate
            m = _ensure_mandate(eng.conn, contract["version_id"])
            if "experiment_plan" not in m.get("allowed_artifact_kinds", ()):
                pol = MandatePolicy.model_validate({k: m[k] for k in MandatePolicy.model_fields if k in m}).model_dump(mode="json")
                pol.update(
                    active=True,
                    authorization_scope="full_research",
                    target_stage="writing_ready",
                    allowed_actions=list(dict.fromkeys([*m["allowed_actions"], *EXPERIMENT_ACTIONS])),
                    allowed_artifact_kinds=list(dict.fromkeys([*m["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
                )
                with transaction(eng.conn):
                    save_mandate(eng.conn, {**pol, "topic_contract_version": contract["version_id"]}, m["mandate_version"])
            return {"contract": contract, "llm_calls": 1}

        async def stage_1_2(eng: TreePipelineEngine, contract: dict, _exec_ctx: ExecutionContext):
            nonlocal search_calls, stage12_calls
            search_calls += 1
            stage12_calls += 1
            stamp = now()
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    ("p-1", "Paper 1", "fixture", "raw-p1", "raw/p1", "fake", "parsed", stamp),
                )
                db.conn.execute(
                    "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("s-1", "p-1", 1, "Results", "Adaptive routing beats uniform allocation.", "sec-p1", stamp),
                )
                for eid in ("e-1", "e-2"):
                    db.conn.execute(
                        "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (eid, "p-1", "s-1", "atom", f"Evidence {eid} supports calibrated gain.", "{}", "Adaptive routing beats uniform allocation.", "admitted", "accepted", stamp),
                    )
            return {
                "evidence_bundle_sha256": digest(["bundle", contract["version_id"], "e-1"]),
                "admitted_evidence_ids": ["e-1", "e-2"],
                "contradictions": [],
                "llm_calls": 6,
            }

        author = CountingAuthorClient(model_family="author-fam")
        stage5b_attempts = 0
        stage6_attempts = 0
        s3_counter = 0

        async def stage_3(eng: TreePipelineEngine, ctx: dict):
            nonlocal s3_counter
            s3_counter += 1
            contract_v = ctx["contract"]
            gap_id = f"gap-s3-{s3_counter}"
            with transaction(eng.conn):
                _seed_gap(eng.conn, gap_id, "missing_bridge", "Claim")
            idea_variants = (
                {
                    "title": "Entropy-Gated Head Pruning Hypothesis",
                    "mechanism": "Dynamic Shannon entropy threshold gates redundant attention heads with hysteresis",
                    "prediction": "Cuts KV cache memory by 35% while maintaining long-context perplexity.",
                    "falsifier": "Refuted if perplexity rises above 0.5 points on held-out passages.",
                },
                {
                    "title": "Walsh-Hadamard Spectral Projection Hypothesis",
                    "mechanism": "Orthogonal Walsh-Hadamard frequency sketching compresses residual key tensors",
                    "prediction": "Preserves 99% needle retrieval recall across 32k token benchmarks.",
                    "falsifier": "Refuted if retrieval recall falls below dense transformer baseline.",
                },
                {
                    "title": "Bayesian Utility Cache Eviction Hypothesis",
                    "mechanism": "Posterior variance utility scoring prioritizes uncertain anchor tokens under SLA",
                    "prediction": "Reduces p99 decoding latency by 25% without exact-match QA degradation.",
                    "falsifier": "Refuted if QA F1 drops significantly under matched compute.",
                },
                {
                    "title": "Hierarchical Wavelet Segment Compression Hypothesis",
                    "mechanism": "Multiresolution Haar wavelet decomposition quantizes distant KV detail subbands",
                    "prediction": "Doubles generation throughput on multi-document summarization tasks.",
                    "falsifier": "Refuted if ROUGE-L declines beyond 1% relative to uncompressed cache.",
                },
            )
            chosen_idea = idea_variants[(s3_counter - 1) % len(idea_variants)]
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=contract_v["version_id"],
                dependencies=(),
                payload={
                    **chosen_idea,
                    "gap_id": gap_id,
                    "evidence_ids": ["e-1"],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"Stage 3 idea {s3_counter}",
                admitted_evidence_ids=ctx.get("admitted_evidence_ids") or (),
            )
            revs = [
                Reviewer(f"r-s3-{i}", f"fam-{i}", hashlib.sha256(f"r-{i}".encode()).hexdigest(), FakeStageClient(eng.db))
                for i in range(3)
            ]
            rev = eng._review_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"], reviewers=revs)
            return {"version": ver, "review": rev, "llm_calls": 9}

        async def stage_5b(eng: TreePipelineEngine, ctx: dict):
            nonlocal stage5b_attempts
            stage5b_attempts += 1
            res = await eng._default_stage_5b(eng, ctx)
            if stage5b_attempts == 1:
                # First Stage 5b fails preflight and forks back to Stage 4 (method).
                method_ver = eng.research.get_version(ctx["proposal"]["dependencies"][0]["version_id"])
                trg = tree_store.insert_reopen_trigger(
                    eng.conn,
                    execution_id=eng.execution_id,
                    round_id=eng.round_id,
                    source_version_id=res["version"]["version_id"],
                    target_version_id=method_ver["version_id"],
                    target_kind="method",
                    trigger_kind="review_finding",
                    trigger_ref="preflight-s5b-1",
                    source_sha256=digest({"stage": "5b"}),
                    affected_fields=["steps"],
                    failure_attribution="method_design",
                    empirically_validated=True,
                    payload={"summary": "Stage 5b preflight found missing control condition."},
                    actor="preflight",
                )
                return {
                    **res,
                    "preflight_failed": True,
                    "fork_target": {
                        "target_version_id": method_ver["version_id"],
                        "target_stage": "stage_4",
                        "target_kind": "method",
                        "trigger_id": trg["trigger_id"],
                        "fork_reason": "review_finding",
                        "failure_attribution": "method_design",
                        "constraint_summary": "Add matched baseline control arm.",
                    },
                }
            return res

        async def stage_6(eng: TreePipelineEngine, ctx: dict):
            nonlocal stage6_attempts
            stage6_attempts += 1
            if stage6_attempts == 1:
                # Stage 6 Tier A empirical falsification forks back to Stage 3 (idea).
                idea_branch = next(
                    b for b in tree_store.list_branches(eng.conn, eng.execution_id) if b["kind"] == "idea"
                )
                s3_ckpt = next(
                    c
                    for c in tree_store.list_checkpoints(eng.conn, execution_id=eng.execution_id)
                    if c["stage"] == "stage_3" and c["branch_id"] == idea_branch["branch_id"]
                )
                trg = tree_store.insert_reopen_trigger(
                    eng.conn,
                    execution_id=eng.execution_id,
                    round_id=eng.round_id,
                    source_version_id=ctx["experiment_plan"]["version_id"],
                    target_version_id=s3_ckpt["version_id"],
                    target_kind="idea",
                    trigger_kind="experiment_feedback",
                    trigger_ref="tier-a-manifest-1",
                    source_sha256=digest({"tier": "A"}),
                    affected_fields=["mechanism"],
                    failure_attribution="core_hypothesis",
                    empirically_validated=True,
                    payload={"summary": "Tier A empirical run falsified primary mechanism."},
                    actor="downstream-host",
                )
                return {
                    "fork_target": {
                        "target_version_id": s3_ckpt["version_id"],
                        "target_stage": "stage_3",
                        "target_kind": "idea",
                        "trigger_id": trg["trigger_id"],
                        "fork_reason": "experiment_feedback",
                        "failure_attribution": "core_hypothesis",
                        "constraint_summary": "Hysteresis threshold failed under high load.",
                    }
                }
            return {"outcome_disposition": "positive"}

        engine = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "topic": "Adaptive routing",
                "execution_profile": "rsi_closed_loop",
                "authorization_scope": "full_research",
            },
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={
                "stage_0": stage_0,
                "stage_1_2": stage_1_2,
                "stage_3": stage_3,
                "stage_5b": stage_5b,
                "stage_6": stage_6,
            },
        )
        result = engine.run(idempotency_key="rsi-reuse-1")
        assert result["status"] == "completed"
        assert stage5b_attempts == 3
        assert stage6_attempts == 2
        # Stage 0 and Stage 1-2 executed ONCE; both forks reused evidence_bundle_sha256 with 0 search & 0 Stage 0-2 LLM calls.
        assert stage0_calls == 1
        assert stage12_calls == 1
        assert search_calls == 1

        branches = tree_store.list_branches(db.conn, engine.execution_id)
        assert len(branches) == 3  # initial + s5b fork + s6 fork
        ckpts = tree_store.list_checkpoints(db.conn, execution_id=engine.execution_id)
        bundle_shas = {c["evidence_bundle_sha256"] for c in ckpts if c["evidence_bundle_sha256"]}
        assert len(bundle_shas) == 1
        assert any(c["stage_status"] == "invalidated" for c in ckpts)

        # Now test incremental `new_evidence` trigger via aresume() AND `user_scope` recompile.
        # Add e-3 and fire a confirmed new_evidence trigger on an active waiting execution.
        ws2, db2 = _setup_workspace(tmp_path / "inc")
        try:
            contract2, _ = _seed_stage0_2_data(db2, ResearchService(db2.conn))
            stage0_inc = 0
            stage12_inc = 0

            async def s0_inc(eng: TreePipelineEngine, _ctx: ExecutionContext):
                nonlocal stage0_inc
                stage0_inc += 1
                cur_c = eng.research.current_contract()
                from edara.framework.experiments.responsibility import (
                    EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy, save_mandate,
                )
                from edara.framework.policy.bootstrap import _ensure_mandate
                m_inc = _ensure_mandate(eng.conn, cur_c["version_id"])
                if "experiment_plan" not in m_inc.get("allowed_artifact_kinds", ()):
                    pol_inc = MandatePolicy.model_validate({k: m_inc[k] for k in MandatePolicy.model_fields if k in m_inc}).model_dump(mode="json")
                    pol_inc.update(
                        active=True,
                        authorization_scope="full_research",
                        target_stage="writing_ready",
                        allowed_actions=list(dict.fromkeys([*m_inc["allowed_actions"], *EXPERIMENT_ACTIONS])),
                        allowed_artifact_kinds=list(dict.fromkeys([*m_inc["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
                    )
                    with transaction(eng.conn):
                        save_mandate(eng.conn, {**pol_inc, "topic_contract_version": cur_c["version_id"]}, m_inc["mandate_version"])
                return {"contract": cur_c, "llm_calls": 1}

            async def s12_inc(eng: TreePipelineEngine, _contract: dict, _ctx: ExecutionContext):
                nonlocal stage12_inc
                stage12_inc += 1
                return {
                    "evidence_bundle_sha256": digest(["init-bundle"]),
                    "admitted_evidence_ids": ["e-1"],
                    "contradictions": [],
                    "llm_calls": 4,
                }

            async def s5b_wait(eng: TreePipelineEngine, ctx: dict):
                res = await eng._default_stage_5b(eng, ctx)
                if ctx["branch"]["fork_reason"] == "initial":
                    return {**res, "waiting_design": False}
                return res

            async def s6_wait(eng: TreePipelineEngine, ctx: dict):
                if ctx["branch"]["fork_reason"] == "initial":
                    return {"waiting_downstream": True}
                return {"outcome_disposition": "positive"}

            eng2 = TreePipelineEngine(
                ws2,
                db=db2,
                mode="fake",
                config={
                    "execution_profile": "rsi_closed_loop",
                    "authorization_scope": "full_research",
                    "new_evidence_ids": ["e-3"],
                },
                author_client=CountingAuthorClient(),
                reviewers=_cross_family_reviewers(db2, []),
                stage_adapters={"stage_0": s0_inc, "stage_1_2": s12_inc, "stage_3": stage_3, "stage_6": s6_wait},
            )
            wres = eng2.run(idempotency_key="inc-wait")
            assert wres["status"] == "waiting_downstream"
            assert stage0_inc == 1 and stage12_inc == 1

            init_ckpt = tree_store.get_checkpoint(db2.conn, wres["checkpoint_id"])
            old_sha = init_ckpt["evidence_bundle_sha256"]

            trg_ev = tree_store.insert_reopen_trigger(
                db2.conn,
                execution_id=eng2.execution_id,
                source_version_id=wres["final_version_id"],
                target_version_id=wres["final_version_id"],
                target_kind="experiment_plan",
                trigger_kind="new_evidence",
                trigger_ref="e-3",
                source_sha256=digest({"evidence_id": "e-3"}),
                affected_fields=["protocol"],
                failure_attribution="plan_protocol",
                empirically_validated=True,
                payload={"summary": "New admitted evidence e-3 added."},
                actor="scout",
            )
            resumed = eng2.resume(eng2.execution_id)
            assert resumed["status"] == "completed"
            # Full Stage 0 and Stage 1-2 did NOT re-run on new_evidence!
            assert stage0_inc == 1
            assert stage12_inc == 1
            final_ckpt = tree_store.get_checkpoint(db2.conn, resumed["checkpoint_id"])
            assert final_ckpt["evidence_bundle_sha256"] != old_sha
            assert set(final_ckpt["world_state_summary"]["admitted_evidence_ids"]) == {"e-1", "e-3"}

            # Test user_scope trigger path recompiles Stage 0 while preserving Stage 1-2 evidence.
            res_scope = eng2._run_coro_sync if hasattr(eng2, "_run_coro_sync") else None
            _ = res_scope
            import asyncio

            async def _check_user_scope():
                nonlocal stage0_inc, stage12_inc
                # Submit a fresh execution or check _run_pipeline_from directly for user_scope Stage 0 recompile
                before_s0 = stage0_inc
                before_s12 = stage12_inc
                out = await eng2._run_pipeline_from(
                    start_stage="stage_5",
                    branch=tree_store.get_branch(db2.conn, resumed["branch_id"]),
                    checkpoint=final_ckpt,
                    exec_ctx=ExecutionContext(source="system", actor="test", execution_id=eng2.execution_id),
                    trigger_kind="user_scope",
                )
                assert stage0_inc == before_s0 + 1
                assert stage12_inc == before_s12
                return out

            # Re-open execution to running briefly via a fresh engine on a non-terminal branch to test user_scope
            eng3 = TreePipelineEngine(
                ws2,
                db=db2,
                mode="fake",
                config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
                author_client=CountingAuthorClient(),
                reviewers=_cross_family_reviewers(db2, []),
                stage_adapters={"stage_0": s0_inc, "stage_1_2": s12_inc},
            )
            exec3 = eng3._ensure_execution(idempotency_key="user-scope-exec")
            owner3 = eng3.runtime.claim_owner("owner-u3", ttl_seconds=120)
            eng3._owner_token = owner3
            eng3.runtime.start(exec3["execution_id"], owner3)
            try:
                b3 = tree_store.insert_branch(
                    db2.conn,
                    branch_id="br-us-1",
                    execution_id=exec3["execution_id"],
                    artifact_id="art-us-1",
                    kind="proposal",
                    fork_reason="initial",
                )
                c3 = tree_store.insert_checkpoint(
                    db2.conn,
                    checkpoint_id="ckpt-us-1",
                    execution_id=exec3["execution_id"],
                    branch_id=b3["branch_id"],
                    stage="stage_5",
                    stage_status="active",
                    evidence_bundle_sha256="sha-keep",
                    stage_dependency_digest=compute_stage_dependency_digest(contract2["version_id"], "sha-keep"),
                    world_state_summary=build_world_state_summary(
                        topic_contract_version=contract2["version_id"],
                        admitted_evidence_ids=["e-1", "e-2"],
                        evidence_bundle_sha256="sha-keep",
                    ),
                )
                before_s0, before_s12 = stage0_inc, stage12_inc
                from edara.framework.execution.context import inherited_execution_context

                with inherited_execution_context(
                    {
                        "database": str((ws2 / "research.db").resolve()),
                        "execution_id": exec3["execution_id"],
                        "owner_token": owner3,
                        "control_revision": exec3["control_revision"],
                    }
                ):
                    # Stage 5 needs method in versions_by_kind; inject minimal method in summary.
                    with transaction(db2.conn):
                        _seed_gap(db2.conn, "g-us", "missing_bridge", "Claim")
                    svc2 = ResearchService(db2.conn)
                    ectx_us = ExecutionContext(source="test", actor="test", execution_id=exec3["execution_id"])
                    idea_v = eng3._create_prospective_version(
                        kind="idea",
                        artifact_id="art-us-idea",
                        contract_version=contract2["version_id"],
                        dependencies=(),
                        payload={
                            "title": "Idea US",
                            "gap_id": "g-us",
                            "mechanism": "Dynamic routing",
                            "prediction": "Higher accuracy",
                            "falsifier": "Fails if delta <= 0",
                            "evidence_ids": ["e-1"],
                            "rq_ids": ["rq-1"],
                        },
                        exec_ctx=ectx_us,
                        reason="seed idea",
                    )
                    eng3._review_version(idea_v, stage="stage_3", exec_ctx=ectx_us)
                    meth_v = eng3._create_prospective_version(
                        kind="method",
                        artifact_id="art-us-meth",
                        contract_version=contract2["version_id"],
                        dependencies=(idea_v["version_id"],),
                        payload={
                            "title": "Method US",
                            "steps": ["Compare arms"],
                            "validation": ["Paired delta"],
                            "required_evidence": ["e-1"],
                        },
                        exec_ctx=ectx_us,
                        reason="seed method",
                    )
                    eng3._review_version(meth_v, stage="stage_4", exec_ctx=ectx_us)
                    c3_with_anc = tree_store.insert_checkpoint(
                        db2.conn,
                        checkpoint_id="ckpt-us-2",
                        execution_id=exec3["execution_id"],
                        branch_id=b3["branch_id"],
                        parent_checkpoint_id=c3["checkpoint_id"],
                        stage="stage_5",
                        stage_status="active",
                        evidence_bundle_sha256="sha-keep",
                        stage_dependency_digest=compute_stage_dependency_digest(contract2["version_id"], "sha-keep"),
                        world_state_summary=build_world_state_summary(
                            topic_contract_version=contract2["version_id"],
                            admitted_evidence_ids=["e-1", "e-2"],
                            evidence_bundle_sha256="sha-keep",
                            active_ancestor_versions=[
                                {"kind": "idea", "version_id": idea_v["version_id"]},
                                {"kind": "method", "version_id": meth_v["version_id"]},
                            ],
                        ),
                    )
                    out_us = asyncio.run(
                        eng3._run_pipeline_from(
                            start_stage="stage_5",
                            branch=b3,
                            checkpoint=c3_with_anc,
                            exec_ctx=ExecutionContext(source="test", actor="test", execution_id=exec3["execution_id"]),
                            trigger_kind="user_scope",
                        )
                    )
                assert out_us["status"] == "plan_reviewed"
                assert stage0_inc == before_s0 + 1  # TopicContract recompiled
                assert stage12_inc == before_s12  # Stage 1-2 NOT re-run
            finally:
                if eng3._owner_token is not None:
                    eng3.runtime.release(eng3._owner_token)
                    eng3._owner_token = None
        finally:
            db2.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. 4D Circuit Breakers & Forbidden Backtrack Attributions
# ---------------------------------------------------------------------------


def test_4d_circuit_breakers_and_forbidden_backtrack_attributions(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            budget_microusd=1_000,
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        ex = eng._ensure_execution(idempotency_key="breakers-exec")
        root = tree_store.insert_branch(
            db.conn,
            branch_id="br-root",
            execution_id=ex["execution_id"],
            artifact_id="art-root",
            kind="idea",
            fork_reason="initial",
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-root",
            execution_id=ex["execution_id"],
            branch_id=root["branch_id"],
            stage="stage_3",
            stage_status="active",
            evidence_bundle_sha256="sha-r",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-r"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"], admitted_evidence_ids=[ev1]),
        )

        # Hard rejection of technical / infra / budget / outcome_unknown triggers.
        for attr in ("execution_infra", "budget_exceeded", "outcome_unknown"):
            with pytest.raises(FrameworkError) as exc:
                eng.fork_branch(
                    origin_branch_id="br-root",
                    target_stage="stage_3",
                    target_kind="idea",
                    fork_reason="review_finding",
                    failure_attribution=attr,
                )
            assert exc.value.code == "research_tree_backtrack_forbidden"

            bad_trg = tree_store.insert_reopen_trigger(
                db.conn,
                execution_id=ex["execution_id"],
                source_version_id="v-src",
                target_version_id="v-tgt",
                target_kind="idea",
                trigger_kind="review_finding",
                trigger_ref=f"bad-{attr}",
                source_sha256="sha",
                affected_fields=["mechanism"],
                failure_attribution=attr,
                empirically_validated=True,
                actor="system",
            )
            with pytest.raises(FrameworkError) as exc_trg:
                eng.fork_branch(
                    origin_branch_id="br-root",
                    target_stage="stage_3",
                    target_kind="idea",
                    fork_reason="review_finding",
                    reopen_trigger_id=bad_trg["trigger_id"],
                )
            assert exc_trg.value.code == "research_tree_backtrack_forbidden"

        # D4: RuntimeService.check_budget rejects fork exceeding available budget.
        with pytest.raises(RuntimeControlError) as exc_budget:
            eng.fork_branch(
                origin_branch_id="br-root",
                target_stage="stage_3",
                target_kind="idea",
                fork_reason="divergent_candidate",
                estimated_cost_microusd=1_001,
            )
        assert exc_budget.value.code == "budget_exceeded"

        # D2 & D3: max_backtrack_depth=2 and per_lineage_reopen_limit=2 under tree_research.
        t1 = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=ex["execution_id"],
            source_version_id="v1",
            target_version_id="v0",
            target_kind="idea",
            trigger_kind="review_finding",
            trigger_ref="trg-d1",
            source_sha256="s1",
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            actor="review",
        )
        f1 = eng.fork_branch(
            origin_branch_id="br-root",
            target_stage="stage_3",
            target_kind="idea",
            fork_reason="review_finding",
            reopen_trigger_id=t1["trigger_id"],
        )
        t2 = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=ex["execution_id"],
            source_version_id="v2",
            target_version_id="v0",
            target_kind="idea",
            trigger_kind="review_finding",
            trigger_ref="trg-d2",
            source_sha256="s2",
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            actor="review",
        )
        f2 = eng.fork_branch(
            origin_branch_id=f1["branch"]["branch_id"],
            target_stage="stage_3",
            target_kind="idea",
            fork_reason="review_finding",
            reopen_trigger_id=t2["trigger_id"],
        )
        t3 = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=ex["execution_id"],
            source_version_id="v3",
            target_version_id="v0",
            target_kind="idea",
            trigger_kind="review_finding",
            trigger_ref="trg-d3",
            source_sha256="s3",
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            actor="review",
        )
        # Depth along f2 is 2 == max_backtrack_depth -> blocked.
        with pytest.raises(FrameworkError) as exc_depth:
            eng.fork_branch(
                origin_branch_id=f2["branch"]["branch_id"],
                target_stage="stage_3",
                target_kind="idea",
                fork_reason="review_finding",
                reopen_trigger_id=t3["trigger_id"],
            )
        assert exc_depth.value.code == "tree_backtrack_depth_exceeded"

        # Forking from br-root (depth=0) hits per_lineage_reopen_limit=2 because lineage already consumed 2 triggers!
        with pytest.raises(FrameworkError) as exc_reopen:
            eng.fork_branch(
                origin_branch_id="br-root",
                target_stage="stage_3",
                target_kind="idea",
                fork_reason="review_finding",
                reopen_trigger_id=t3["trigger_id"],
            )
        assert exc_reopen.value.code == "tree_lineage_reopen_limit_exceeded"

        # D1: max_branches_per_run=6 counts ALL branches (including abandoned, invalidated, exhausted).
        # Currently 3 branches (br-root invalidated, f1 invalidated, f2 active). Add 3 divergent branches with mixed statuses.
        for idx, st in enumerate(("abandoned", "invalidated", "exhausted"), 1):
            div = eng.fork_branch(
                origin_branch_id="br-root",
                target_stage="stage_3",
                target_kind="idea",
                fork_reason="divergent_candidate",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id=f"ckpt-term-{idx}",
                execution_id=ex["execution_id"],
                branch_id=div["branch"]["branch_id"],
                parent_checkpoint_id=div["checkpoint"]["checkpoint_id"],
                stage="stage_3",
                stage_status=st,
                evidence_bundle_sha256="sha-r",
                stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-r"),
                world_state_summary=div["world_state_summary"],
            )
        assert tree_store.total_branches(db.conn, ex["execution_id"]) == 6
        with pytest.raises(FrameworkError) as exc_total:
            eng.fork_branch(
                origin_branch_id="br-root",
                target_stage="stage_3",
                target_kind="idea",
                fork_reason="divergent_candidate",
            )
        assert exc_total.value.code == "tree_branch_limit_exceeded"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. Ping-Pong Circuit Breaker (5 Homogeneous Oscillating Triggers)
# ---------------------------------------------------------------------------


def test_ping_pong_5_homogeneous_oscillating_triggers_halted_deterministically(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        ex = eng._ensure_execution(idempotency_key="pingpong-exec")
        root = tree_store.insert_branch(
            db.conn,
            branch_id="br-pp-0",
            execution_id=ex["execution_id"],
            artifact_id="art-pp-0",
            kind="idea",
            fork_reason="initial",
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-pp-0",
            execution_id=ex["execution_id"],
            branch_id=root["branch_id"],
            stage="stage_3",
            stage_status="active",
            evidence_bundle_sha256="sha-pp",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-pp"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"], admitted_evidence_ids=[ev1]),
        )

        # Simulate 5 consecutive homogeneous oscillating triggers (cos >= 0.82 / same lineage).
        origin_payload = {
            "title": "Oscillating Idea",
            "mechanism": "Static threshold routing with fixed weight decay across layers",
            "prediction": "Improves accuracy on matched datasets",
            "falsifier": "Fails if delta <= 0",
        }
        cosmetic_candidate = {
            "title": "Oscillating Idea Variant",
            "mechanism": "Static threshold routing using fixed weight decay across layers",
            "prediction": "Improves accuracy on matched datasets",
            "falsifier": "Fails if delta <= 0",
        }
        halted_codes: list[str] = []
        abandoned_count = 0
        current_bid = root["branch_id"]

        for idx in range(5):
            trg = tree_store.insert_reopen_trigger(
                db.conn,
                execution_id=ex["execution_id"],
                source_version_id=f"rv-src-{idx}",
                target_version_id="rv-tgt-0",
                target_kind="idea",
                trigger_kind="review_finding" if idx % 2 == 0 else "experiment_feedback",
                trigger_ref=f"pp-osc-{idx}",
                source_sha256=digest({"osc": idx}),
                affected_fields=["mechanism"],
                failure_attribution="core_hypothesis",
                empirically_validated=True,
                actor="review_panel",
            )
            try:
                forked = eng.fork_branch(
                    origin_branch_id=current_bid,
                    target_stage="stage_3",
                    target_kind="idea",
                    fork_reason=trg["trigger_kind"],
                    reopen_trigger_id=trg["trigger_id"],
                )
            except FrameworkError as exc:
                halted_codes.append(exc.code)
                continue

            # ShinkaEvolve rejects cosmetic paraphrase oscillation on the forked branch.
            nov = eng.check_novelty_rejection_sampling(
                cosmetic_candidate,
                origin_branch_id=current_bid,
                candidate_branch_id=forked["branch"]["branch_id"],
                trigger=trg,
                origin_payload=origin_payload,
                failed_siblings=[origin_payload],
            )
            if nov["abandoned"]:
                abandoned_count += 1
            current_bid = forked["branch"]["branch_id"]

        assert abandoned_count >= 1
        assert len(halted_codes) >= 3  # Remaining triggers strictly blocked by lineage_reopen_limit / backtrack_depth
        assert all(
            c in {"tree_lineage_reopen_limit_exceeded", "tree_backtrack_depth_exceeded", "tree_branch_limit_exceeded"}
            for c in halted_codes
        )
        assert tree_store.total_branches(db.conn, ex["execution_id"]) <= eng.limits.max_branches_per_run
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. ShinkaEvolve 2-Stage Novelty Sampling & plan_protocol Exemption
# ---------------------------------------------------------------------------


def test_shinkaevolve_novelty_rejection_sampling_and_plan_protocol_exemption(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        svc = ResearchService(db.conn)
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        ex = eng._ensure_execution(idempotency_key="shinka-exec")
        br = tree_store.insert_branch(
            db.conn,
            branch_id="br-shinka-1",
            execution_id=ex["execution_id"],
            artifact_id="art-shinka-1",
            kind="idea",
            fork_reason="initial",
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-shinka-1",
            execution_id=ex["execution_id"],
            branch_id=br["branch_id"],
            stage="stage_3",
            stage_status="active",
            evidence_bundle_sha256="sha-sh",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-sh"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"], admitted_evidence_ids=[ev1]),
        )

        failed_sib = {
            "title": "Adaptive KV Cache Compression",
            "mechanism": "Evict low-attention keys every decoding step using running L1 norm",
            "prediction": "Reduces memory footprint by 40% with <1% perplexity loss",
            "falsifier": "Refuted if perplexity rises > 1%",
        }

        # Case A: Stage 1 orthogonal candidate (cos < 0.82) accepted with 0 fast_extract calls.
        fast_calls = 0

        class FastJudge:
            def __init__(self, *, substantive: bool) -> None:
                self.substantive = substantive

            def complete_json(self, _sys: str, _user: str, **_kw) -> dict:
                nonlocal fast_calls
                fast_calls += 1
                return {
                    "substantive_resolution": self.substantive,
                    "is_cosmetic_paraphrase": not self.substantive,
                    "reason": "Judge verdict",
                }

        orthogonal = {
            "title": "Spectral Quantized Sketching",
            "mechanism": "Project residual states onto orthogonal Walsh-Hadamard subspaces",
            "prediction": "Preserves long-range retrieval recall on synthetic needles",
            "falsifier": "Refuted if retrieval recall drops below dense baseline",
        }
        res_orth = eng.check_novelty_rejection_sampling(
            orthogonal,
            origin_branch_id=br["branch_id"],
            origin_payload=failed_sib,
            failed_siblings=[failed_sib],
            trigger={"target_kind": "idea", "affected_fields": ["mechanism"]},
            fast_extract_client=FastJudge(substantive=True),
        )
        assert res_orth["accepted"] is True and res_orth["stage"] == 1
        assert fast_calls == 0

        # Case B: High cosine (>= 0.82) triggers Stage 2 fast_extract; if cosmetic even after retry -> abandoned.
        paraphrase = {
            "title": "Adaptive KV Cache Compression v2",
            "mechanism": "Evict low-attention keys at every decoding step via running L1 norm",
            "prediction": "Reduces memory footprint by 40% with <1% perplexity loss",
            "falsifier": "Refuted if perplexity rises > 1%",
        }
        retries = 0

        def _retry_still_cosmetic(_info: dict) -> dict:
            nonlocal retries
            retries += 1
            return {**paraphrase, "title": "Adaptive KV Cache Compression v3"}

        res_rej = eng.check_novelty_rejection_sampling(
            paraphrase,
            origin_branch_id=br["branch_id"],
            candidate_branch_id=br["branch_id"],
            origin_payload=failed_sib,
            failed_siblings=[failed_sib],
            trigger={"target_kind": "idea", "affected_fields": ["mechanism"]},
            fast_extract_client=FastJudge(substantive=False),
            retry_author_fn=_retry_still_cosmetic,
        )
        assert res_rej["accepted"] is False and res_rej["abandoned"] is True and res_rej["stage"] == 2
        assert retries == 1
        assert fast_calls == 2
        latest = tree_store.latest_checkpoint(db.conn, br["branch_id"], execution_id=ex["execution_id"])
        assert latest["stage_status"] == "abandoned"

        # Case C: High cosine accepted if Stage 2 fast_extract judges substantive_resolution=True.
        res_acc = eng.check_novelty_rejection_sampling(
            paraphrase,
            origin_branch_id=br["branch_id"],
            origin_payload=failed_sib,
            failed_siblings=[failed_sib],
            trigger={"target_kind": "idea", "affected_fields": ["mechanism"]},
            fast_extract_client=FastJudge(substantive=True),
            record_abandoned_on_reject=False,
        )
        assert res_acc["accepted"] is True and res_acc["stage"] == 2

        # Case D: plan_protocol exemption on numeric/resource fields of experiment_plan validated via preflight v2.
        before_exempt_calls = fast_calls
        origin_plan = _sample_plan_payload("prop-1", "mandate-1")
        revised_plan = {
            **origin_plan,
            "sampling_plan": "n=250 paired items per condition across 5 seeds",
            "seeds": [0, 1, 2, 3, 4],
            "units": ["accuracy", "latency_ms"],
            "resource_requirements": {"model_api": [], "compute": [{"gpu_hours": 4}], "access": []},
        }
        exempt_trg = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=ex["execution_id"],
            source_version_id="plan-1",
            target_version_id="plan-1",
            target_kind="experiment_plan",
            trigger_kind="experiment_feedback",
            trigger_ref="tier-a-plan-protocol",
            source_sha256="sha-pp",
            affected_fields=["sampling_plan", "resource_requirements", "protocol", "units"],
            failure_attribution="plan_protocol",
            empirically_validated=True,
            actor="downstream-host",
        )
        res_exempt = eng.check_novelty_rejection_sampling(
            revised_plan,
            origin_branch_id=br["branch_id"],
            origin_payload=origin_plan,
            failed_siblings=[origin_plan],
            trigger=exempt_trg,
            fast_extract_client=FastJudge(substantive=False),
        )
        assert res_exempt["accepted"] is True and res_exempt["exempted"] is True
        assert res_exempt["preflight"]["protocol"] == "preflight-audit/v3"
        assert fast_calls == before_exempt_calls  # 0 fast_extract calls!

        # If preflight v2 blocks (e.g. missing dataset_split_id), exemption blocks cleanly.
        bad_plan = {**revised_plan, "dataset_split_id": ""}
        res_bad = eng.check_novelty_rejection_sampling(
            bad_plan,
            origin_branch_id=br["branch_id"],
            origin_payload=origin_plan,
            failed_siblings=[origin_plan],
            trigger=exempt_trg,
        )
        assert res_bad["accepted"] is False and res_bad["stage"] == "plan_protocol_preflight_v2"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. WorldStateSummary <= 16KB Compression & Epistemic [OBSERVED_DATA] Ban
# ---------------------------------------------------------------------------


def test_world_state_summary_compression_and_epistemic_observed_data_rejection(tmp_path):
    huge_evidence = [
        {"evidence_id": f"ev-{i:04d}", "claim": f"Detailed literature claim {i} " + ("x" * 120)}
        for i in range(600)
    ]
    constraints = [
        {
            "branch_id": "br-fail-1",
            "stage": "stage_6",
            "failure_attribution": "core_hypothesis",
            "falsified_mechanism_or_constraint": "[OBSERVED_DATA] Static gating degraded latency by 2x.",
            "evidence_or_manifest_ref": "manifest-1",
        }
    ]
    summary = build_world_state_summary(
        topic_contract_version="rtc-1",
        scope_rq_ids=["rq-1", "rq-2"],
        evidence_bundle_sha256="sha-bundle",
        admitted_evidence_ids=huge_evidence,
        exposed_result_ids=["res-exposed-1"],
        exposed_dataset_split_ids=["split-dev-v1"],
        failed_branch_constraints=constraints,
    )
    encoded = canonical(summary).encode("utf-8")
    assert len(encoded) <= WORLD_STATE_MAX_BYTES
    assert summary["exposed_result_ids"] == ["res-exposed-1"]
    assert summary["exposed_dataset_split_ids"] == ["split-dev-v1"]
    assert len(summary["failed_branch_constraints"]) == 1
    assert "[OBSERVED_DATA]" not in summary["failed_branch_constraints"][0]["falsified_mechanism_or_constraint"]
    assert "[PRIOR_RUN_CONSTRAINT]" in summary["failed_branch_constraints"][0]["falsified_mechanism_or_constraint"]

    # validate_epistemic_tags & TreePipelineEngine._create_prospective_version hard-reject [OBSERVED_DATA]
    for stage_kind in ("idea", "method", "proposal", "experiment_plan"):
        with pytest.raises(FrameworkError) as exc:
            validate_epistemic_tags(
                stage_kind,
                {"title": "Test", "claim": "[OBSERVED_DATA] Already observed 95% accuracy."},
                admitted_evidence_ids={"e-1"},
                is_reopen_draft=True,
            )
        assert exc.value.code == "epistemic_observed_data_forbidden"

    ws, db = _setup_workspace(tmp_path)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        eng = TreePipelineEngine(ws, db=db, mode="fake")
        ex = eng._ensure_execution(idempotency_key="ep-exec")
        with pytest.raises(FrameworkError) as exc_eng:
            eng._create_prospective_version(
                kind="idea",
                artifact_id="art-bad-ep",
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": "Bad Epistemic Idea",
                    "gap_id": "g1",
                    "mechanism": "[OBSERVED_DATA] Measured 99% accuracy in test.",
                    "prediction": "Beats baseline",
                    "falsifier": "Fails if delta <= 0",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ExecutionContext(source="test", actor="tester", execution_id=ex["execution_id"]),
                reason="reopen draft check",
                admitted_evidence_ids=[ev1],
                is_reopen_draft=True,
            )
        assert exc_eng.value.code == "epistemic_observed_data_forbidden"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 8. DGM + LATS forward_candidates, lineage_id, Dual-Mode dependency_repair
# ---------------------------------------------------------------------------


def test_dgm_lats_forward_candidates_lineage_id_and_dual_mode_dependency_repair(tmp_path):
    ws, db = _setup_workspace(tmp_path)
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "rsi_closed_loop", "authorization_scope": "full_research"},
        )
        ex = eng._ensure_execution(idempotency_key="dgm-exec")
        owner = eng.runtime.claim_owner("dgm-owner", ttl_seconds=120)
        eng._owner_token = owner
        eng.runtime.start(ex["execution_id"], owner)
        try:
            # Build 2 root lineages: br-a (high base, 0 failed offspring) and br-b (with 1 abandoned child + 1 offspring)
            b_a = tree_store.insert_branch(
                db.conn,
                branch_id="br-a",
                execution_id=ex["execution_id"],
                artifact_id="art-a",
                kind="idea",
                fork_reason="initial",
            )
            assert b_a["lineage_id"] == "br-a"
            b_b = tree_store.insert_branch(
                db.conn,
                branch_id="br-b",
                execution_id=ex["execution_id"],
                parent_branch_id="br-a",
                artifact_id="art-b",
                kind="idea",
                fork_reason="divergent_candidate",
            )
            # Divergent candidate mints a fresh lineage_id == branch_id.
            assert b_b["lineage_id"] == "br-b"
            b_b_child = tree_store.insert_branch(
                db.conn,
                branch_id="br-b-fail",
                execution_id=ex["execution_id"],
                parent_branch_id="br-b",
                artifact_id="art-b-fail",
                kind="method",
                fork_reason="review_finding",
            )
            # Upstream reopen inherits origin lineage_id.
            assert b_b_child["lineage_id"] == "br-b"

            summary = build_world_state_summary(topic_contract_version=contract["version_id"], admitted_evidence_ids=[ev1])
            dep = compute_stage_dependency_digest(contract["version_id"], "sha-dgm")
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-a",
                execution_id=ex["execution_id"],
                branch_id="br-a",
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
                score_metrics={"base_score": 0.9},
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-b",
                execution_id=ex["execution_id"],
                branch_id="br-b",
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
                score_metrics={"base_score": 0.9},
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-b-fail",
                execution_id=ex["execution_id"],
                branch_id="br-b-fail",
                stage="stage_4",
                stage_status="abandoned",
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )

            ranked = eng.forward_candidates()
            assert [r["branch_id"] for r in ranked] == ["br-a", "br-b"]
            # br-b-fail (dist=2 from br-a, dist=1 from br-b) propagates 0.25*0.6=0.15 to br-a and 0.25 to br-b.
            assert ranked[0]["lats_failure_penalty"] == pytest.approx(0.15)
            assert ranked[0]["weight"] == pytest.approx(0.375)
            assert ranked[1]["lats_failure_penalty"] == pytest.approx(0.25)
            assert ranked[1]["weight"] == pytest.approx(0.325)

            # Dual-mode dependency_repair:
            # Mode (a): same-artifact_id head revision along active_path -> selective invalidation preserving parallel sibling.
            from edara.framework.execution.context import inherited_execution_context

            with transaction(db.conn):
                _seed_gap(db.conn, "g-dgm", "gap", "Claim")
            ectx = ExecutionContext(source="test", actor="tester", execution_id=ex["execution_id"])
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": ex["execution_id"],
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                idea_v1 = eng._create_prospective_version(
                    kind="idea",
                    artifact_id="art-main-idea",
                    contract_version=contract["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Main Idea v1",
                        "gap_id": "g-dgm",
                        "mechanism": "Dynamic gating",
                        "prediction": "Improves accuracy",
                        "falsifier": "Fails if delta <= 0",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ectx,
                    reason="seed idea v1",
                )
                revs = _cross_family_reviewers(db, [])
                eng._review_version(idea_v1, stage="stage_3", exec_ctx=ectx, reviewers=revs)
                meth_v1 = eng._create_prospective_version(
                    kind="method",
                    artifact_id="art-main-meth",
                    contract_version=contract["version_id"],
                    dependencies=(idea_v1["version_id"],),
                    payload={
                        "title": "Main Method",
                        "steps": ["Step 1"],
                        "validation": ["Val 1"],
                        "required_evidence": [ev1],
                    },
                    exec_ctx=ectx,
                    reason="seed method v1",
                )
            # Unaffected parallel sibling branch
            sib = tree_store.insert_branch(
                db.conn,
                branch_id="br-sib-ok",
                execution_id=ex["execution_id"],
                artifact_id="art-sib-ok",
                kind="idea",
                fork_reason="divergent_candidate",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-sib-ok",
                execution_id=ex["execution_id"],
                branch_id=sib["branch_id"],
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )

            br_main_idea = tree_store.insert_branch(
                db.conn,
                branch_id="br-main-idea",
                execution_id=ex["execution_id"],
                artifact_id="art-main-idea",
                kind="idea",
                fork_reason="divergent_candidate",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-main-idea",
                execution_id=ex["execution_id"],
                branch_id=br_main_idea["branch_id"],
                stage="stage_3",
                stage_status="active",
                version_id=idea_v1["version_id"],
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_main_meth = tree_store.insert_branch(
                db.conn,
                branch_id="br-main-meth",
                execution_id=ex["execution_id"],
                parent_branch_id=br_main_idea["branch_id"],
                artifact_id="art-main-meth",
                kind="method",
                fork_reason="review_finding",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-main-meth",
                execution_id=ex["execution_id"],
                branch_id=br_main_meth["branch_id"],
                stage="stage_4",
                stage_status="active",
                version_id=meth_v1["version_id"],
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            eng.runtime.update_tree_cursor(
                ex["execution_id"],
                active_branch_id=br_main_meth["branch_id"],
                active_checkpoint_id="ckpt-main-meth",
            )

            # Revise idea_v1 in-place (same artifact_id -> meth_v1 gets version_superseded).
            from edara.framework.execution.context import inherited_execution_context

            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": ex["execution_id"],
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                svc.create_version(
                    VersionRequest(
                        artifact_id="art-main-idea",
                        kind="idea",
                        expected_head=idea_v1["version_id"],
                        topic_contract_version=contract["version_id"],
                        dependency_version_ids=(),
                        payload={**idea_v1["payload"], "prediction": "Revised prediction v2"},
                        idempotency_key="rev-idea-v2",
                        reason="Head revision",
                        execution_context=ectx,
                    )
                )
            rep_a = eng.dependency_repair()
            assert rep_a["scientific_rejection"] is False
            assert br_main_meth["branch_id"] in rep_a["invalidated_branch_ids"]
            assert tree_store.latest_checkpoint(db.conn, sib["branch_id"])["stage_status"] == "active"

            # Mode (b): fork=True direct subtree invalidation preserves parallel sibling.
            br_child_prop = tree_store.insert_branch(
                db.conn,
                branch_id="br-sib-child",
                execution_id=ex["execution_id"],
                parent_branch_id=sib["branch_id"],
                artifact_id="art-sib-child",
                kind="method",
                fork_reason="review_finding",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-sib-child",
                execution_id=ex["execution_id"],
                branch_id=br_child_prop["branch_id"],
                stage="stage_4",
                stage_status="active",
                evidence_bundle_sha256="sha-dgm",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            rep_b = eng.dependency_repair(origin_branch_id=sib["branch_id"], origin_version_id=None)
            assert rep_b["scientific_rejection"] is False
            assert br_child_prop["branch_id"] in rep_b["invalidated_branch_ids"]
            assert tree_store.latest_checkpoint(db.conn, "br-a")["stage_status"] == "active"
        finally:
            if eng._owner_token is not None:
                eng.runtime.release(eng._owner_token)
                eng._owner_token = None
    finally:
        db.close()


def test_cli_runtime_batch_ideabench_and_verify_ledger_tree_v2_integration(tmp_path, capsys):
    # 1. runtime.freeze_runtime_config + runtime.build_tree_engine (fake mode)
    ws, db = _setup_workspace(tmp_path / "int")
    try:
        author = CountingAuthorClient()
        review_calls: list[int] = []
        _seed_stage0_2_data(db, ResearchService(db.conn))
        db.close()

        eng = policy_runtime.build_tree_engine(
            ws,
            {
                "mode": "fake",
                "engine": "tree",
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": "plan_reviewed",
                },
            },
        )
        eng.author_client = author
        eng.reviewers = _cross_family_reviewers(eng.db, review_calls)
        try:
            async def _fake_s12(e, contract, _ctx):
                return {
                    "evidence_bundle_sha256": digest(["int-b", contract["version_id"]]),
                    "admitted_evidence_ids": ["e-1", "e-2"],
                    "contradictions": [],
                    "llm_calls": 6,
                }

            async def _fake_s3(e, ctx):
                with transaction(e.conn):
                    _seed_gap(e.conn, "g-int", "missing_bridge", "Claim")
                v = e._create_prospective_version(
                    kind="idea",
                    artifact_id=ctx["branch"]["artifact_id"],
                    contract_version=ctx["contract"]["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Integration Idea",
                        "gap_id": "g-int",
                        "mechanism": "Calibrated routing",
                        "prediction": "Higher accuracy",
                        "falsifier": "Refuted if delta <= 0",
                        "evidence_ids": ["e-1"],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ctx["execution_context"],
                    reason="Integration stage 3",
                )
                rev = e._review_version(v, stage="stage_3", exec_ctx=ctx["execution_context"])
                return {"version": v, "review": rev, "llm_calls": 9}

            eng.stage_adapters["stage_1_2"] = _fake_s12
            eng.stage_adapters["stage_3"] = _fake_s3
            res = eng.run(idempotency_key="rt-build-1")
            assert res["status"] == "plan_reviewed"
            final_plan_id = res["final_version_id"]
            exec_id = res["execution_id"]
        finally:
            eng.close()

        # 2. CLI verify-ledger --full
        rc = policy_cli.main(["verify-ledger", "--workspace", str(ws), "--full"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["summary"]["tree_branches"] == 1

        # 3. CLI run --engine tree --mode fake --resume <execution_id> (already terminal -> returns 0 cleanly)
        rc_resume = policy_cli.main(
            ["run", "--workspace", str(ws), "--engine", "tree", "--mode", "fake", "--resume", exec_id]
        )
        assert rc_resume == 0
        resumed_out = json.loads(capsys.readouterr().out)
        assert resumed_out["status"] == "plan_reviewed"

        # 4. BatchService tree-pipeline/v2 normalize + snapshot projection
        batch = BatchService(tmp_path / "batch-reg.db")
        manifest = {
            "batch_id": "v2-batch",
            "authorized_total_microusd": 100_000,
            "max_active_topics": 1,
            "entries": [
                {
                    "entry_id": "topic-v2",
                    "workspace": str(ws),
                    "allocation_microusd": 100_000,
                    "config": {
                        "mode": "fake",
                        "execution_profile": "linear_fast",
                        "authorization_scope": "research_plan",
                        "research_tree": {
                            "protocol": PROTOCOL,
                            "completion_target": "plan_reviewed",
                        },
                    },
                }
            ],
        }
        norm = batch._normalize(manifest)
        entry_cfg = norm["entries"][0]["config"]
        assert entry_cfg["policy_protocol"] == PROTOCOL
        assert entry_cfg["engine"] == "tree"
        projected = batch._topic(
            norm,
            {
                "entry_id": "topic-v2",
                "workspace": str(ws),
                "execution_id": exec_id,
                "status": "completed",
                "error": None,
                "desired_control": "run",
            },
        )
        assert projected["current_branch_id"] is not None
        assert projected["stage"] == "experiment_plan"
        assert projected["final_version_id"] == final_plan_id
        assert projected["reported_completion"] == "plan_reviewed"
        assert projected["plan_reviewed_verified"] is True
        assert projected["goal_verified"] is True
        assert len(projected["deliverables"]) == 1

        # 5. ideabench_run.case_config tree-pipeline/v2
        ib_cfg = ideabench_run.case_config(
            {
                "source_boundary": {
                    "protocol": "literature-boundary/v1",
                    "forbidden_identity_hashes": [digest("forbidden-title")],
                    "cutoff_date": "2024-12-31",
                    "seed_document_sha256s": [digest("seed-doc")],
                }
            },
            {
                "protocol": PROTOCOL,
                "execution_profile": "tree_research",
                "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
            },
            mode="fake",
        )
        assert ib_cfg["engine"] == "tree"
        assert ib_cfg["execution_profile"] == "tree_research"
        assert ib_cfg["authorization_scope"] == "research_plan"
        assert ib_cfg["research_tree"]["protocol"] == PROTOCOL
    finally:
        if not db.conn:
            pass


# ---------------------------------------------------------------------------
# 9. Wave 2 Regression Tests: LiveModelClient E2E, Novelty Gate, 4D Exhaust, aresume Ancestor Fork
# ---------------------------------------------------------------------------


def _live_profile(profile_id: str, model_family: str) -> dict:
    return ModelProfile(
        profile_id=profile_id,
        account_id=f"acct-{model_family}",
        rate_group="default",
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
        credential_env="DEEPSEEK_API_KEY",
        context_window=128_000,
        max_output_tokens=8_192,
        context_margin=4_096,
        capability_source="offline-fixture",
        capability_verified=True,
        capability_basis="endpoint",
        model_family=model_family,
        pricing=PriceProfile(
            version="offline-fixture-v1",
            input_microusd_per_million=100,
            output_microusd_per_million=200,
            cached_input_microusd_per_million=50,
            source_url="https://example.invalid/pricing",
            checked_on="2026-10-20",
            verified=True,
        ),
        parameters={"thinking": {"type": "disabled"}, "max_tokens": 2048},
    ).model_dump(mode="json")


def test_live_mode_build_tree_engine_stage0_to_stage5b_arun_bundle_and_stage2_telemetry(tmp_path, monkeypatch):
    """Wave 2: build_tree_engine(mode='live') runs Stage 0->5b + 3-seat arun_bundle with exact Stage 2 telemetry."""
    ws, db = _setup_workspace(tmp_path / "live")
    db.close()

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")
    sent_calls: list[dict] = []
    stage_seq = {"idea": 0, "method": 0, "proposal": 0}
    mechanisms = (
        "Dynamic entropy-threshold head pruning with hysteresis gate",
        "Gradient-free quantile routing across sparse memory buckets",
        "Two-stage token-importance calibration under latency cap",
        "Spectral low-rank residual gating per transformer block",
    )

    async def offline_send_raw(prepared, profile):
        user_msg = prepared.body["messages"][-1]["content"]
        payload = json.loads(user_msg)
        role_tag = "unknown"

        if "packet" in payload and "role" in payload:
            role_tag = f"research_{payload['role']}"
            out = FakeStageClient(None).response(payload)
            routing_proto = (payload.get("packet") or {}).get("review_routing_protocol")
            if payload["role"] == "reviewer" and routing_proto:
                out["repair_routing"] = {"protocol": routing_proto, "blockers": []}
        elif "topic" in payload and "min_papers" in payload and "stage" not in payload:
            role_tag = "topic_plan"
            out = {
                "topic": payload["topic"],
                "scope": "Controlled comparative study of adaptive routing.",
                "research_questions": [
                    "Does adaptive routing outperform uniform baselines?",
                    "Under what budget regime does the gain hold?",
                ],
                "scope_question_indices": [1, 2],
                "required_question_indices_by_stage": {
                    "idea": [1],
                    "method": [1],
                    "proposal": [1],
                },
                "query_directions": [
                    {"name": "primary", "queries": ["adaptive sparse routing allocation"]}
                ],
                "inclusion": ["controlled empirical studies"],
                "exclusion": ["non-empirical commentary"],
                "min_papers": 4,
                "max_papers": 6,
            }
        elif "items" in payload and isinstance(payload["items"], list):
            role_tag = "entailment_verify"
            out = {
                "checks": [
                    {
                        "evidence_id": item["evidence_id"],
                        "verdict": "entailed",
                        "rationale": "Quote directly supports claim.",
                        "hedged_claim": None,
                    }
                    for item in payload["items"]
                ]
            }
        elif "evidence_items" in payload:
            role_tag = "contracrow_extract"
            evs = payload.get("evidence_items") or []
            out = {
                "contradictions": [
                    {
                        "claim_a_id": evs[0]["evidence_id"],
                        "claim_b_id": evs[1]["evidence_id"],
                        "conflict_summary": "Gain holds under bounded budget but degrades under overflow.",
                        "condition_gap": "Context budget regime differs across papers.",
                    }
                ]
            } if len(evs) >= 2 else {"contradictions": []}
        elif "orthogonal_directive" in payload:
            role_tag = "divergent_ideation"
            idx = int(payload.get("candidate_index", 0))
            stage_seq["idea"] += 1
            mech = mechanisms[idx % len(mechanisms)]
            ev_ids = [
                str(e.get("evidence_id") or "")
                for e in (payload.get("admitted_evidence") or [])
                if isinstance(e, dict) and e.get("evidence_id")
            ][:2]
            out = {
                "gap_id": f"gap-live-{idx + 1}",
                "title": f"Orthogonal Live Idea {idx + 1}: {mech[:28]}",
                "operator": "novel_mechanism",
                "mechanism": mech,
                "prediction": f"Raises matched accuracy by >= 2% under design {idx + 1}.",
                "falsifier": f"Refuted if accuracy delta <= 0 across seeds for design {idx + 1}.",
                "evidence_ids": ev_ids,
                "mechanism_ids": [],
                "rq_ids": ["rq-1"],
                "experiment": None,
            }
        elif "candidate_A" in payload and "candidate_B" in payload:
            role_tag = "pairwise_elo"
            out = {
                "winner": "A",
                "rationale": "Stronger quantitative falsifier and controlled boundary.",
                "contrast_basis": {
                    "covered_by_prior_work": "Static uniform routing",
                    "new_prediction_or_test": "Matched-budget crossover test",
                    "research_value": "Resolves overflow degradation",
                    "boundary": "Bounded compute budget",
                },
            }
        elif "elo_score" in payload and "candidate" in payload:
            role_tag = "evolution_refine"
            cand = dict(payload["candidate"])
            cand["mechanism"] = str(cand.get("mechanism") or "Mechanism") + " with explicit hysteresis bound"
            cand.setdefault("operator", "novel_mechanism")
            cand.setdefault("mechanism_ids", [])
            cand.setdefault("rq_ids", ["rq-1"])
            cand.setdefault("experiment", None)
            out = cand
        elif payload.get("stage") == "method":
            role_tag = "policy_author_method"
            stage_seq["method"] += 1
            ev_ids = list(payload.get("evidence_ids") or ())[:2]
            out = {
                "title": f"Controlled Live Method #{stage_seq['method']}",
                "steps": [
                    "Evaluate baseline and calibrated routing across matched splits.",
                    "Record latency and accuracy per seed.",
                ],
                "validation": ["Paired accuracy delta with 95% bootstrap CI."],
                "risks": ["Random seed variance."],
                "required_evidence": ev_ids,
            }
        elif payload.get("stage") == "proposal":
            role_tag = "policy_author_proposal"
            stage_seq["proposal"] += 1
            ev_ids = list(payload.get("evidence_ids") or ())[:1]
            method = payload.get("method") or {}
            out = {
                "title": f"Controlled Live Proposal #{stage_seq['proposal']}",
                "problem": payload.get("topic") or "Adaptive routing trade-off",
                "gap": "Prior uniform baselines degrade under budget overflow.",
                "idea": "Apply dynamic hysteresis gating to bound overflow latency.",
                "method": list(method.get("steps") or ["Compare baseline vs treatment."]),
                "validation": list(method.get("validation") or ["Paired accuracy delta."]),
                "risks": list(method.get("risks") or []),
                "unknowns": [],
                "rq_coverage": {"rq-1": "addressed"},
                "claims": [
                    {
                        "section": "method",
                        "text": "Calibrated routing improves accuracy under bounded budget.",
                        "evidence_ids": ev_ids,
                    }
                ],
            }
        elif payload.get("stage") == "experiment_plan":
            role_tag = "policy_author_experiment_plan"
            out = {
                "proposal_version_id": payload["proposal_version_id"],
                "mandate_version": payload["mandate_version"],
                "rq_ids": ["rq-1"],
                "purpose": "exploratory",
                "objective": "Measure paired accuracy delta over baseline.",
                "hypothesis": "Calibrated routing improves accuracy by >= 2%.",
                "alternative_explanations": ["Random seed variance"],
                "conditions": ["baseline", "calibrated_routing"],
                "falsification": "Refuted if accuracy improvement < 2% on paired items.",
                "independent_unit": "trial_seed",
                "sampling_plan": "n=100 paired items per condition across 3 seeds.",
                "sample_size_rationale": "Power > 0.8 for 2% effect.",
                "units": ["accuracy"],
                "randomization": "stratified_by_seed",
                "seeds": [0, 1, 2],
                "protocol": [
                    {
                        "node_id": "eval-1",
                        "kind": "compute",
                        "purpose": "Evaluate baseline vs treatment across seeds",
                        "profile_version": None,
                        "max_calls": 0,
                        "system": "",
                        "user": "",
                        "dependencies": [],
                    }
                ],
                "data": [],
                "analysis": {
                    "estimand": "paired_difference",
                    "metrics": ["accuracy"],
                    "independent_unit": "trial_seed",
                    "aggregation": "mean",
                    "missing_rule": "error",
                    "exclusion_rules": [],
                    "uncertainty_method": "bootstrap",
                    "interpretation_rules": ["Accept if lower CI bound > 0"],
                    "tolerance": 1e-9,
                    "result_informed": False,
                    "exposed_result_ids": [],
                },
                "resource_requirements": {"model_api": [], "compute": [], "access": []},
                "stop_conditions": ["max_epochs_reached", "budget_exhausted"],
                "decision_rules": ["Accept if accuracy gain >= 2% and p < 0.05."],
                "exposed_result_ids": [],
                "result_informed": False,
                "limitations": [],
                "validation_independence": "",
                "dataset_split_id": "split-dev-v1",
            }
        elif "candidates" in payload and "topic" in payload:
            role_tag = "scout_abstract_relevance"
            out = {
                "scores": [
                    {"idx": int(c.get("idx", i)), "score": 5, "reason": "direct match"}
                    for i, c in enumerate(payload.get("candidates") or ())
                ]
            }
        else:
            raise AssertionError(f"Unexpected live send_raw payload keys: {sorted(payload)}")

        sent_calls.append({"role": role_tag, "model_family": profile.model_family})
        body = {
            "model": profile.model,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 50, "total_tokens": 100},
        }
        return RawModelResponse(
            status_code=200,
            headers={},
            request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
        )

    monkeypatch.setattr(providers_live, "send_raw", offline_send_raw)

    cfg = {
        "mode": "live",
        "engine": "tree",
        "topic": "Adaptive KV budget allocation",
        "execution_profile": "linear_fast",
        "authorization_scope": "research_plan",
        "min_papers": 4,
        "max_papers": 5,
        "initial_ideas": 4,
        "enable_evolution": True,
        "budget_microusd": 500_000,
        "author_model_config": _live_profile("prof-author", "author-deepseek"),
        "fast_extract_model_config": _live_profile("prof-extract", "extract-qwen"),
        "verifier_model_config": _live_profile("prof-verifier", "verifier-mistral"),
        "review_model_configs": [
            _live_profile("prof-rev-1", "reviewer-claude"),
            _live_profile("prof-rev-2", "reviewer-gemini"),
            _live_profile("prof-rev-3", "reviewer-gpt"),
        ],
        "review_arbiter_model_config": _live_profile("prof-arbiter", "arbiter-llama"),
        "research_tree": {
            "protocol": PROTOCOL,
            "execution_profile": "linear_fast",
            "completion_target": "plan_reviewed",
        },
    }
    eng = policy_runtime.build_tree_engine(ws, cfg)
    try:
        assert isinstance(eng.author_client, LiveModelClient)
        assert isinstance(eng.fast_extract_client, LiveModelClient)
        assert isinstance(eng.verifier_client, LiveModelClient)
        assert len(eng.reviewers) == 3
        assert all(isinstance(r.client, LiveModelClient) for r in eng.reviewers)

        search_client = CountingSearchClient()
        admission_runner = CountingAdmissionRunner(eng.db, evidence_per_paper=1)
        eng.search_client = search_client
        eng.admission_runner = admission_runner

        res = eng.run(idempotency_key="live-mode-e2e-1")
        assert res["status"] == "plan_reviewed"

        # Verify Stage 2 + Stage 3 admission/entailment telemetry equals actual calls (zero double-counting).
        verifier_calls = sum(1 for c in sent_calls if c["role"] == "entailment_verify")
        contracrow_calls = sum(1 for c in sent_calls if c["role"] == "contracrow_extract")
        ideation_calls = sum(
            1 for c in sent_calls if c["role"] in {"divergent_ideation", "pairwise_elo", "evolution_refine"}
        )
        assert verifier_calls >= 2  # Stage 2 breadth + Stage 3 targeted novelty
        assert contracrow_calls == 1
        relevance_calls = sum(1 for c in sent_calls if c["role"] == "scout_abstract_relevance")
        assert relevance_calls == 2
        assert eng.llm_calls_by_stage["stage_2"] >= 7  # 1 triage + 5 extract + >=1 verify + 1 contracrow
        assert (
            eng.llm_calls_by_stage["stage_2"] + eng.llm_calls_by_stage["stage_3"]
            == admission_runner.triage_calls
            + admission_runner.extractor_calls
            + verifier_calls
            + contracrow_calls
            + relevance_calls
            + ideation_calls
            + 3  # LEGACY_POLICY 3 review seats in Stage 3
        )

        # Verify Stage 3 checkpoint recorded novelty_verified=True from real novelty_grounding_status.
        ckpts = tree_store.list_checkpoints(eng.conn, execution_id=eng.execution_id)
        s3_ckpt = next(c for c in ckpts if c["stage"] == "stage_3")
        assert s3_ckpt["score_metrics"].get("novelty_verified") is True

        # Verify 3-seat arun_bundle executed across Stages 3/4/5/5b under locked LEGACY_POLICY (3 * 4 = 12).
        reviewer_calls = [c for c in sent_calls if c["role"] == "research_reviewer"]
        assert len(reviewer_calls) == 12
        assert len({c["model_family"] for c in reviewer_calls}) == 3
        assert eng.llm_calls_by_stage["stage_4"] == 4   # 1 method author + 3 concurrent review seats
        assert eng.llm_calls_by_stage["stage_5"] == 4   # 1 proposal author + 3 concurrent review seats
        assert eng.llm_calls_by_stage["stage_5b"] == 4  # 1 experiment_plan author + 3 concurrent review seats

        ledger = verify_ledger.verify_ledger(ws, full=True)
        assert ledger["ok"] is True, ledger["issues"]
    finally:
        eng.close()


def test_automatic_novelty_gate_and_4d_limit_exhaustion_in_arun(tmp_path, monkeypatch):
    """Wave 2: ShinkaEvolve novelty gate runs automatically on reopen and 4D limit exhaustion terminates cleanly."""
    # Part A: Cosmetic paraphrase oscillation rejected automatically by acheck_novelty_rejection_sampling.
    ws_a, db_a = _setup_workspace(tmp_path / "nov_reject")
    try:
        contract_a, ev_a = _seed_stage0_2_data(db_a, ResearchService(db_a.conn))
        novelty_calls_a = 0
        orig_novelty = TreePipelineEngine.acheck_novelty_rejection_sampling

        async def spy_novelty(self, *args, **kwargs):
            nonlocal novelty_calls_a
            novelty_calls_a += 1
            return await orig_novelty(self, *args, **kwargs)

        monkeypatch.setattr(TreePipelineEngine, "acheck_novelty_rejection_sampling", spy_novelty)

        class RejectingFastJudge:
            async def acomplete_json(self, _sys: str, _user: str, **_kw) -> dict:
                return {
                    "substantive_resolution": False,
                    "is_cosmetic_paraphrase": True,
                    "reason": "Cosmetic paraphrase without structural change.",
                }

        s3_seq = 0

        async def s0_a(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract_a, "llm_calls": 1}

        async def s12_a(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["nov-a"]),
                "admitted_evidence_ids": [ev_a],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s3_cosmetic(eng: TreePipelineEngine, ctx: dict):
            nonlocal s3_seq
            s3_seq += 1
            with transaction(eng.conn):
                _seed_gap(eng.conn, f"g-cos-{s3_seq}", "missing_bridge", "Claim")
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=f"{ctx['branch']['artifact_id']}-s3-{s3_seq}",
                contract_version=contract_a["version_id"],
                dependencies=(),
                payload={
                    "title": "Oscillating Static Threshold Idea",
                    "gap_id": f"g-cos-{s3_seq}",
                    "mechanism": "Static threshold routing with fixed weight decay across layers",
                    "prediction": "Improves accuracy on matched datasets",
                    "falsifier": "Fails if delta <= 0",
                    "evidence_ids": [ev_a],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"cosmetic attempt {s3_seq}",
            )
            rev = await eng._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        async def s4_upstream_blocker(eng: TreePipelineEngine, ctx: dict):
            idea_ver = ctx["idea"]
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"art-meth-cos-{ctx['branch']['branch_id']}",
                contract_version=contract_a["version_id"],
                dependencies=(idea_ver["version_id"],),
                payload={
                    "title": "Method A",
                    "steps": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "required_evidence": [ev_a],
                },
                exec_ctx=ctx["execution_context"],
                reason="method",
            )
            return {
                "version": ver,
                "review": {
                    "bundle_id": f"b-s4-{ver['version_id']}",
                    "status": "fail",
                    "routing_summary": {
                        "priority_action": "upstream_change",
                        "blockers": [
                            {
                                "action": "upstream_change",
                                "responsible_version": idea_ver["version_id"],
                                "affected_fields": ["mechanism"],
                                "reason": "Static threshold mechanism fails under overflow.",
                            }
                        ],
                    },
                },
                "llm_calls": 1,
            }

        eng_a = TreePipelineEngine(
            ws_a,
            db=db_a,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
            fast_extract_client=RejectingFastJudge(),
            reviewers=_cross_family_reviewers(db_a, []),
            stage_adapters={"stage_0": s0_a, "stage_1_2": s12_a, "stage_3": s3_cosmetic, "stage_4": s4_upstream_blocker},
        )
        res_a = eng_a.run(idempotency_key="auto-nov-reject")
        assert novelty_calls_a >= 1
        assert res_a["status"] == "exhausted"
        ex_a = eng_a.runtime.get_execution(eng_a.execution_id)
        assert ex_a["status"] == "failed"
        assert ex_a["tree_status"] == "exhausted"
        ckpts_a = tree_store.list_checkpoints(db_a.conn, execution_id=eng_a.execution_id)
        assert any(c["stage_status"] == "abandoned" for c in ckpts_a)
    finally:
        db_a.close()

    # Part B: Distinct reopened drafts hit 4D max_backtrack_depth=2 and terminate cleanly (not stuck 'running').
    ws_b, db_b = _setup_workspace(tmp_path / "limit_4d")
    try:
        contract_b, ev_b = _seed_stage0_2_data(db_b, ResearchService(db_b.conn))
        novelty_calls_b = 0

        async def spy_novelty_b(self, *args, **kwargs):
            nonlocal novelty_calls_b
            novelty_calls_b += 1
            return await orig_novelty(self, *args, **kwargs)

        monkeypatch.setattr(TreePipelineEngine, "acheck_novelty_rejection_sampling", spy_novelty_b)

        distinct_mechs = (
            "Adaptive entropy-guided layer skipping with sliding window memory",
            "Orthogonal Walsh-Hadamard spectral projection with quantile bucketing",
            "Bayesian token-utility pruning under explicit latency budget constraint",
            "Hierarchical wavelet compression across key-value cache segments",
        )
        s3_b_seq = 0

        async def s0_b(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract_b, "llm_calls": 1}

        async def s12_b(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["nov-b"]),
                "admitted_evidence_ids": [ev_b],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s3_distinct(eng: TreePipelineEngine, ctx: dict):
            nonlocal s3_b_seq
            s3_b_seq += 1
            mech = distinct_mechs[(s3_b_seq - 1) % len(distinct_mechs)]
            with transaction(eng.conn):
                _seed_gap(eng.conn, f"g-dist-{s3_b_seq}", "missing_bridge", mech)
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=f"{ctx['branch']['artifact_id']}-d-{s3_b_seq}",
                contract_version=contract_b["version_id"],
                dependencies=(),
                payload={
                    "title": f"Distinct Paradigm {s3_b_seq}: {mech[:20]}",
                    "gap_id": f"g-dist-{s3_b_seq}",
                    "mechanism": mech,
                    "prediction": f"Variant {s3_b_seq} raises accuracy by >= {s3_b_seq}%.",
                    "falsifier": f"Variant {s3_b_seq} fails if delta <= 0.",
                    "evidence_ids": [ev_b],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"distinct attempt {s3_b_seq}",
            )
            rev = await eng._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        async def s4_always_fork(eng: TreePipelineEngine, ctx: dict):
            idea_ver = ctx["idea"]
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"art-meth-dist-{ctx['branch']['branch_id']}",
                contract_version=contract_b["version_id"],
                dependencies=(idea_ver["version_id"],),
                payload={
                    "title": f"Method {ctx['branch']['branch_id']}",
                    "steps": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "required_evidence": [ev_b],
                },
                exec_ctx=ctx["execution_context"],
                reason="method",
            )
            return {
                "version": ver,
                "review": {
                    "bundle_id": f"b-s4-{ver['version_id']}",
                    "status": "fail",
                    "routing_summary": {
                        "priority_action": "upstream_change",
                        "blockers": [
                            {
                                "action": "upstream_change",
                                "responsible_version": idea_ver["version_id"],
                                "affected_fields": ["mechanism"],
                                "reason": "Mechanism still fails matched stress test.",
                            }
                        ],
                    },
                },
                "llm_calls": 1,
            }

        eng_b = TreePipelineEngine(
            ws_b,
            db=db_b,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
            reviewers=_cross_family_reviewers(db_b, []),
            stage_adapters={"stage_0": s0_b, "stage_1_2": s12_b, "stage_3": s3_distinct, "stage_4": s4_always_fork},
        )
        res_b = eng_b.run(idempotency_key="auto-4d-exhaust")
        assert novelty_calls_b == 2  # Executed automatically on both depth-1 and depth-2 reopened drafts.
        assert res_b["status"] == "exhausted"
        assert res_b["reason"] == "tree_backtrack_depth_exceeded"
        ex_b = eng_b.runtime.get_execution(eng_b.execution_id)
        assert ex_b["status"] == "failed"
        assert ex_b["tree_status"] == "exhausted"
        assert tree_store.total_branches(db_b.conn, eng_b.execution_id) <= eng_b.limits.max_branches_per_run
    finally:
        db_b.close()


def test_aresume_resolves_ancestor_branch_for_version_and_runs_novelty_gate(tmp_path, monkeypatch):
    """Wave 2: aresume() resolves ancestor br-idea via branch_for_version, invalidates br-idea & br-plan, and runs novelty gate."""
    ws, db = _setup_workspace(tmp_path / "anc_resume")
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "rsi_closed_loop",
                "authorization_scope": "full_research",
                "research_tree": {"protocol": PROTOCOL, "completion_target": "completed"},
            },
            author_client=CountingAuthorClient(),
            reviewers=_cross_family_reviewers(db, []),
        )
        ex = eng._ensure_execution(idempotency_key="anc-resume-exec")
        eid = ex["execution_id"]
        owner = eng.runtime.claim_owner("anc-owner", ttl_seconds=120)
        eng._owner_token = owner
        eng.runtime.start(eid, owner)
        try:
            with transaction(db.conn):
                _seed_gap(db.conn, "g-anc", "missing_bridge", "Claim")
            ectx = ExecutionContext(source="test", actor="setup", execution_id=eid)
            from edara.framework.execution.context import inherited_execution_context

            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                idea_v = eng._create_prospective_version(
                    kind="idea",
                    artifact_id="art-anc-idea",
                    contract_version=contract["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Ancestor Idea",
                        "gap_id": "g-anc",
                        "mechanism": "Fixed static threshold KV eviction across heads",
                        "prediction": "Reduces memory usage by 30%",
                        "falsifier": "Refuted if perplexity rises > 1%",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ectx,
                    reason="ancestor idea",
                )
                eng._review_version(idea_v, stage="stage_3", exec_ctx=ectx)
                meth_v = eng._create_prospective_version(
                    kind="method",
                    artifact_id="art-anc-meth",
                    contract_version=contract["version_id"],
                    dependencies=(idea_v["version_id"],),
                    payload={"title": "Anc Method", "steps": ["Compare arms"], "validation": ["Paired delta"], "required_evidence": [ev1]},
                    exec_ctx=ectx,
                    reason="ancestor method",
                )
                eng._review_version(meth_v, stage="stage_4", exec_ctx=ectx)
                prop_v = eng._create_prospective_version(
                    kind="proposal",
                    artifact_id="art-anc-prop",
                    contract_version=contract["version_id"],
                    dependencies=(meth_v["version_id"],),
                    payload={
                        "title": "Anc Proposal",
                        "problem": "Memory budget",
                        "gap": "Static eviction fails",
                        "idea": "Fixed static threshold KV eviction",
                        "method": ["Compare arms"],
                        "validation": ["Paired delta"],
                        "rq_coverage": {"rq-1": "direct"},
                        "claims": [{"section": "method", "text": "Grounded claim", "evidence_ids": [ev1]}],
                    },
                    exec_ctx=ectx,
                    reason="ancestor proposal",
                )
                eng._review_version(prop_v, stage="stage_5", exec_ctx=ectx)
                mandate = eng._ensure_mandate_for_scope(contract)
                from edara.framework.experiments.responsibility import (
                    EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy, save_mandate,
                )

                pol = MandatePolicy.model_validate({k: mandate[k] for k in MandatePolicy.model_fields if k in mandate}).model_dump(mode="json")
                pol.update(
                    active=True,
                    authorization_scope="full_research",
                    target_stage="writing_ready",
                    allowed_actions=list(dict.fromkeys([*mandate["allowed_actions"], *EXPERIMENT_ACTIONS])),
                    allowed_artifact_kinds=list(dict.fromkeys([*mandate["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
                )
                with transaction(db.conn):
                    mandate = save_mandate(db.conn, {**pol, "topic_contract_version": contract["version_id"]}, mandate["mandate_version"])
                plan_v = eng._create_prospective_version(
                    kind="experiment_plan",
                    artifact_id="art-anc-plan",
                    contract_version=contract["version_id"],
                    dependencies=(prop_v["version_id"],),
                    payload=_sample_plan_payload(prop_v["version_id"], mandate["mandate_version"]),
                    exec_ctx=ectx,
                    reason="leaf plan",
                )

            br_idea = tree_store.insert_branch(
                db.conn,
                branch_id="br-idea",
                execution_id=eid,
                artifact_id="art-anc-idea",
                kind="idea",
                fork_reason="initial",
            )
            br_plan = tree_store.insert_branch(
                db.conn,
                branch_id="br-plan",
                execution_id=eid,
                parent_branch_id=br_idea["branch_id"],
                artifact_id="art-anc-plan",
                kind="experiment_plan",
                fork_reason="review_finding",
            )
            summary = build_world_state_summary(
                topic_contract_version=contract["version_id"],
                scope_rq_ids=["rq-1"],
                evidence_bundle_sha256="sha-anc",
                admitted_evidence_ids=[ev1],
            )
            dep = compute_stage_dependency_digest(contract["version_id"], "sha-anc")
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-anc-idea",
                execution_id=eid,
                branch_id=br_idea["branch_id"],
                stage="stage_3",
                stage_status="active",
                version_id=idea_v["version_id"],
                evidence_bundle_sha256="sha-anc",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            ckpt_plan = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-anc-plan",
                execution_id=eid,
                branch_id=br_plan["branch_id"],
                stage="waiting_downstream",
                stage_status="waiting_downstream",
                version_id=plan_v["version_id"],
                evidence_bundle_sha256="sha-anc",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            eng.runtime.update_tree_cursor(
                eid,
                active_branch_id=br_plan["branch_id"],
                active_checkpoint_id=ckpt_plan["checkpoint_id"],
                tree_status="waiting_downstream",
            )
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                eng.runtime.finish(eid, status="waiting", result={"status": "waiting_downstream"})
        finally:
            if eng._owner_token is not None:
                eng.runtime.release(eng._owner_token)
                eng._owner_token = None

        # Confirmed reopen trigger targeting ancestor idea_v while active cursor is on leaf br-plan.
        tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=eid,
            source_version_id=plan_v["version_id"],
            target_version_id=idea_v["version_id"],
            target_kind="idea",
            trigger_kind="experiment_feedback",
            trigger_ref="tier-a-anc-1",
            source_sha256=digest({"anc": 1}),
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            payload={"summary": "Downstream Tier A execution falsified ancestor static KV eviction."},
            actor="downstream-host",
        )

        novelty_calls = 0
        orig_nov = TreePipelineEngine.acheck_novelty_rejection_sampling

        async def spy_nov(self, *args, **kwargs):
            nonlocal novelty_calls
            novelty_calls += 1
            return await orig_nov(self, *args, **kwargs)

        monkeypatch.setattr(TreePipelineEngine, "acheck_novelty_rejection_sampling", spy_nov)

        async def s3_reopened(eng_obj: TreePipelineEngine, ctx: dict):
            with transaction(eng_obj.conn):
                _seed_gap(eng_obj.conn, "g-anc-reopen", "missing_bridge", "Claim")
            ver = eng_obj._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=ctx["contract"]["version_id"],
                dependencies=(),
                payload={
                    "title": "Spectral Orthogonal Quantization Reopen Idea",
                    "gap_id": "g-anc-reopen",
                    "mechanism": "Project keys onto orthogonal Walsh-Hadamard subspaces dynamically",
                    "prediction": "Preserves long-context retrieval recall within 0.2% of dense",
                    "falsifier": "Refuted if retrieval recall drops > 0.5% on matched slices",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="reopened ancestor idea",
            )
            rev = await eng_obj._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        async def s6_done(_eng_obj: TreePipelineEngine, _ctx: dict):
            return {"outcome_disposition": "positive"}

        eng.stage_adapters["stage_3"] = s3_reopened
        eng.stage_adapters["stage_6"] = s6_done

        res = asyncio.run(eng.aresume(eid))
        assert res["status"] == "completed"
        assert novelty_calls >= 1
        assert tree_store.latest_checkpoint(db.conn, "br-idea", execution_id=eid)["stage_status"] == "invalidated"
        assert tree_store.latest_checkpoint(db.conn, "br-plan", execution_id=eid)["stage_status"] == "invalidated"
        reopened_branch = tree_store.get_branch(db.conn, res["branch_id"])
        assert reopened_branch is not None
        assert reopened_branch["parent_branch_id"] == "br-idea"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 10. Wave 3 Regression Tests: 1st/Ancestor Reopen Novelty & Review Status Guard
# ---------------------------------------------------------------------------


def test_first_reopen_cosmetic_paraphrase_rejected_without_explicit_failed_siblings(tmp_path, monkeypatch):
    """Wave 3: 1st reopen (br-0 -> br-1) rejects cosmetic paraphrase (cos >= 0.82) without failed_siblings."""
    ws, db = _setup_workspace(tmp_path / "w3_first_reopen")
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        nov_records: list[tuple[dict, dict]] = []
        orig_nov = TreePipelineEngine.acheck_novelty_rejection_sampling

        async def spy_nov(self, *args, **kwargs):
            res = await orig_nov(self, *args, **kwargs)
            nov_records.append((dict(kwargs), dict(res)))
            return res

        monkeypatch.setattr(TreePipelineEngine, "acheck_novelty_rejection_sampling", spy_nov)

        fast_calls = 0

        class RejectingFastJudge:
            async def acomplete_json(self, _sys: str, _user: str, **_kw) -> dict:
                nonlocal fast_calls
                fast_calls += 1
                return {
                    "substantive_resolution": False,
                    "is_cosmetic_paraphrase": True,
                    "reason": "Cosmetic paraphrase without substantive change.",
                }

        s3_seq = 0
        received_feedbacks: list[dict] = []

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["w3-first-reopen"]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s3(eng: TreePipelineEngine, ctx: dict):
            nonlocal s3_seq
            s3_seq += 1
            if ctx.get("novelty_feedback") is not None:
                received_feedbacks.append(dict(ctx["novelty_feedback"]))
            with transaction(eng.conn):
                _seed_gap(eng.conn, f"g-w3-a-{s3_seq}", "missing_bridge", "Claim")
            variants = (
                (
                    "Dynamic Entropy Head Pruning",
                    "Dynamic entropy-threshold head pruning with hysteresis gate across layers",
                ),
                (
                    "Dynamic Entropy Head Pruning Variant",
                    "Dynamic entropy-threshold head pruning using hysteresis gate across layers",
                ),
                (
                    "Dynamic Entropy Head Pruning Revision",
                    "Dynamic entropy-threshold head pruning via hysteresis gate across layers",
                ),
            )
            title, mech = variants[min(s3_seq - 1, len(variants) - 1)]
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=f"{ctx['branch']['artifact_id']}-w3a-{s3_seq}",
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": title,
                    "gap_id": f"g-w3-a-{s3_seq}",
                    "mechanism": mech,
                    "prediction": "Improves accuracy on matched datasets",
                    "falsifier": "Fails if delta <= 0",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"w3 first reopen attempt {s3_seq}",
            )
            rev = await eng._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        async def s4(eng: TreePipelineEngine, ctx: dict):
            idea_ver = ctx["idea"]
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"art-meth-w3a-{ctx['branch']['branch_id']}",
                contract_version=contract["version_id"],
                dependencies=(idea_ver["version_id"],),
                payload={
                    "title": "Method W3A",
                    "steps": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "required_evidence": [ev1],
                },
                exec_ctx=ctx["execution_context"],
                reason="method",
            )
            return {
                "version": ver,
                "review": {
                    "bundle_id": f"b-w3a-{ver['version_id']}",
                    "status": "fail",
                    "routing_summary": {
                        "priority_action": "upstream_change",
                        "blockers": [
                            {
                                "action": "upstream_change",
                                "responsible_version": idea_ver["version_id"],
                                "affected_fields": ["mechanism"],
                                "reason": "Static threshold mechanism fails under overflow.",
                            }
                        ],
                    },
                },
                "llm_calls": 1,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
            fast_extract_client=RejectingFastJudge(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_0": s0, "stage_1_2": s12, "stage_3": s3, "stage_4": s4},
        )
        res = asyncio.run(eng.arun(idempotency_key="w3-first-reopen-cos"))
        assert res["status"] == "exhausted"
        assert len(nov_records) == 1
        nov_kwargs, nov_res = nov_records[0]
        assert nov_kwargs.get("failed_siblings") is None
        assert nov_res["max_cosine"] >= 0.82
        assert nov_res["accepted"] is False
        assert nov_res["abandoned"] is True
        assert nov_res["stage"] == 2
        assert nov_res["attempts"] == 2
        assert fast_calls == 2
        assert len(received_feedbacks) == 1
        assert received_feedbacks[0]["max_cosine"] >= 0.82

        branches = tree_store.list_branches(db.conn, eng.execution_id)
        assert len(branches) == 2  # br-0 -> br-1 (1st reopen)
        br1 = next(b for b in branches if b["parent_branch_id"] is not None)
        ckpt_br1 = tree_store.latest_checkpoint(db.conn, br1["branch_id"], execution_id=eng.execution_id)
        assert ckpt_br1 is not None and ckpt_br1["stage_status"] == "abandoned"
        assert ckpt_br1["score_metrics"]["max_cosine"] >= 0.82
    finally:
        db.close()


def test_ancestor_reopen_aresume_cosmetic_paraphrase_rejected_without_explicit_failed_siblings(tmp_path, monkeypatch):
    """Wave 3: aresume() ancestor reopen rejects cosmetic paraphrase of target ancestor without failed_siblings."""
    ws, db = _setup_workspace(tmp_path / "w3_anc_reopen")
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        fast_calls = 0

        class RejectingFastJudge:
            async def acomplete_json(self, _sys: str, _user: str, **_kw) -> dict:
                nonlocal fast_calls
                fast_calls += 1
                return {
                    "substantive_resolution": False,
                    "is_cosmetic_paraphrase": True,
                    "reason": "Cosmetic paraphrase of invalidated ancestor idea.",
                }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "rsi_closed_loop",
                "authorization_scope": "full_research",
                "research_tree": {"protocol": PROTOCOL, "completion_target": "completed"},
            },
            author_client=CountingAuthorClient(),
            fast_extract_client=RejectingFastJudge(),
            reviewers=_cross_family_reviewers(db, []),
        )
        ex = eng._ensure_execution(idempotency_key="w3-anc-exec")
        eid = ex["execution_id"]
        owner = eng.runtime.claim_owner("w3-anc-owner", ttl_seconds=120)
        eng._owner_token = owner
        eng.runtime.start(eid, owner)
        try:
            with transaction(db.conn):
                _seed_gap(db.conn, "g-w3-anc", "missing_bridge", "Claim")
            ectx = ExecutionContext(source="test", actor="setup", execution_id=eid)
            from edara.framework.execution.context import inherited_execution_context

            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                idea_v = eng._create_prospective_version(
                    kind="idea",
                    artifact_id="art-w3-anc-idea",
                    contract_version=contract["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Ancestor Static Eviction Idea",
                        "gap_id": "g-w3-anc",
                        "mechanism": "Fixed static threshold KV eviction across attention heads",
                        "prediction": "Reduces memory usage by 30%",
                        "falsifier": "Refuted if perplexity rises > 1%",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ectx,
                    reason="ancestor idea",
                )
                eng._review_version(idea_v, stage="stage_3", exec_ctx=ectx)
                meth_v = eng._create_prospective_version(
                    kind="method",
                    artifact_id="art-w3-anc-meth",
                    contract_version=contract["version_id"],
                    dependencies=(idea_v["version_id"],),
                    payload={"title": "W3 Anc Method", "steps": ["Compare arms"], "validation": ["Paired delta"], "required_evidence": [ev1]},
                    exec_ctx=ectx,
                    reason="ancestor method",
                )
                eng._review_version(meth_v, stage="stage_4", exec_ctx=ectx)
                prop_v = eng._create_prospective_version(
                    kind="proposal",
                    artifact_id="art-w3-anc-prop",
                    contract_version=contract["version_id"],
                    dependencies=(meth_v["version_id"],),
                    payload={
                        "title": "W3 Anc Proposal",
                        "problem": "Memory budget",
                        "gap": "Static eviction fails",
                        "idea": "Fixed static threshold KV eviction",
                        "method": ["Compare arms"],
                        "validation": ["Paired delta"],
                        "rq_coverage": {"rq-1": "direct"},
                        "claims": [{"section": "method", "text": "Grounded claim", "evidence_ids": [ev1]}],
                    },
                    exec_ctx=ectx,
                    reason="ancestor proposal",
                )
                eng._review_version(prop_v, stage="stage_5", exec_ctx=ectx)
                mandate = eng._ensure_mandate_for_scope(contract)
                from edara.framework.experiments.responsibility import (
                    EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy, save_mandate,
                )

                pol = MandatePolicy.model_validate({k: mandate[k] for k in MandatePolicy.model_fields if k in mandate}).model_dump(mode="json")
                pol.update(
                    active=True,
                    authorization_scope="full_research",
                    target_stage="writing_ready",
                    allowed_actions=list(dict.fromkeys([*mandate["allowed_actions"], *EXPERIMENT_ACTIONS])),
                    allowed_artifact_kinds=list(dict.fromkeys([*mandate["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
                )
                with transaction(db.conn):
                    mandate = save_mandate(db.conn, {**pol, "topic_contract_version": contract["version_id"]}, mandate["mandate_version"])
                plan_v = eng._create_prospective_version(
                    kind="experiment_plan",
                    artifact_id="art-w3-anc-plan",
                    contract_version=contract["version_id"],
                    dependencies=(prop_v["version_id"],),
                    payload=_sample_plan_payload(prop_v["version_id"], mandate["mandate_version"]),
                    exec_ctx=ectx,
                    reason="leaf plan",
                )

            br_idea = tree_store.insert_branch(
                db.conn, branch_id="br-idea", execution_id=eid, artifact_id="art-w3-anc-idea", kind="idea", fork_reason="initial"
            )
            br_plan = tree_store.insert_branch(
                db.conn,
                branch_id="br-plan",
                execution_id=eid,
                parent_branch_id=br_idea["branch_id"],
                artifact_id="art-w3-anc-plan",
                kind="experiment_plan",
                fork_reason="review_finding",
            )
            summary = build_world_state_summary(
                topic_contract_version=contract["version_id"],
                scope_rq_ids=["rq-1"],
                evidence_bundle_sha256="sha-w3-anc",
                admitted_evidence_ids=[ev1],
            )
            dep = compute_stage_dependency_digest(contract["version_id"], "sha-w3-anc")
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-w3-idea",
                execution_id=eid,
                branch_id=br_idea["branch_id"],
                stage="stage_3",
                stage_status="active",
                version_id=idea_v["version_id"],
                evidence_bundle_sha256="sha-w3-anc",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            ckpt_plan = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-w3-plan",
                execution_id=eid,
                branch_id=br_plan["branch_id"],
                stage="waiting_downstream",
                stage_status="waiting_downstream",
                version_id=plan_v["version_id"],
                evidence_bundle_sha256="sha-w3-anc",
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            eng.runtime.update_tree_cursor(
                eid,
                active_branch_id=br_plan["branch_id"],
                active_checkpoint_id=ckpt_plan["checkpoint_id"],
                tree_status="waiting_downstream",
            )
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                eng.runtime.finish(eid, status="waiting", result={"status": "waiting_downstream"})
        finally:
            if eng._owner_token is not None:
                eng.runtime.release(eng._owner_token)
                eng._owner_token = None

        tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=eid,
            source_version_id=plan_v["version_id"],
            target_version_id=idea_v["version_id"],
            target_kind="idea",
            trigger_kind="experiment_feedback",
            trigger_ref="tier-a-w3-anc-1",
            source_sha256=digest({"w3_anc": 1}),
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            payload={"summary": "Downstream Tier A execution falsified ancestor static KV eviction."},
            actor="downstream-host",
        )

        nov_records: list[tuple[dict, dict]] = []
        orig_nov = TreePipelineEngine.acheck_novelty_rejection_sampling

        async def spy_nov(self, *args, **kwargs):
            res = await orig_nov(self, *args, **kwargs)
            nov_records.append((dict(kwargs), dict(res)))
            return res

        monkeypatch.setattr(TreePipelineEngine, "acheck_novelty_rejection_sampling", spy_nov)

        s3_attempt = 0

        async def s3_paraphrase(eng_obj: TreePipelineEngine, ctx: dict):
            nonlocal s3_attempt
            s3_attempt += 1
            with transaction(eng_obj.conn):
                _seed_gap(eng_obj.conn, f"g-w3-anc-re-{s3_attempt}", "missing_bridge", "Claim")
            ver = eng_obj._create_prospective_version(
                kind="idea",
                artifact_id=f"{ctx['branch']['artifact_id']}-p-{s3_attempt}",
                contract_version=ctx["contract"]["version_id"],
                dependencies=(),
                payload={
                    "title": f"Ancestor Static Eviction Idea v{s3_attempt + 1}",
                    "gap_id": f"g-w3-anc-re-{s3_attempt}",
                    "mechanism": "Fixed static threshold KV eviction over attention heads",
                    "prediction": "Reduces memory usage by 30%",
                    "falsifier": "Refuted if perplexity rises > 1%",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"cosmetic ancestor reopen {s3_attempt}",
            )
            rev = await eng_obj._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        eng.stage_adapters["stage_3"] = s3_paraphrase
        res = asyncio.run(eng.aresume(eid))
        assert res["status"] == "exhausted"
        assert len(nov_records) == 1
        nov_kwargs, nov_res = nov_records[0]
        assert nov_kwargs.get("failed_siblings") is None
        assert nov_res["max_cosine"] >= 0.82
        assert nov_res["stage"] == 2
        assert nov_res["abandoned"] is True
        assert fast_calls == 2
        assert tree_store.latest_checkpoint(db.conn, "br-idea", execution_id=eid)["stage_status"] == "invalidated"
        assert tree_store.latest_checkpoint(db.conn, "br-plan", execution_id=eid)["stage_status"] == "invalidated"
        reopened = tree_store.get_branch(db.conn, res["branch_id"])
        assert reopened is not None and reopened["branch_id"] not in {"br-idea", "br-plan"}
        assert reopened["parent_branch_id"] == "br-idea"
        assert tree_store.latest_checkpoint(db.conn, reopened["branch_id"], execution_id=eid)["stage_status"] == "abandoned"
    finally:
        db.close()


@pytest.mark.parametrize("fail_stage", ["stage_3", "stage_4", "stage_5", "stage_5b"])
def test_non_pass_review_status_guard_stages_3_to_5b(tmp_path, monkeypatch, fail_stage):
    """Wave 3: non-'pass' review status ('unavailable') in Stages 3/4/5/5b routes to exhausted/review_unavailable."""
    ws, db = _setup_workspace(tmp_path / f"w3_guard_{fail_stage}")
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        author = CountingAuthorClient(model_family="author-family")

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["w3-guard", fail_stage]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        completion_target = "proposal_reviewed" if fail_stage == "stage_5" else "plan_reviewed"
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "initial_ideas": 2,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": completion_target,
                },
            },
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_0": s0, "stage_1_2": s12},
        )

        orig_areview = eng._areview_version

        async def guarded_areview(version, *, stage: str, exec_ctx: ExecutionContext, reviewers=None, arbiter=None):
            if stage == fail_stage:
                return {
                    "bundle_id": f"b-unavail-{stage}",
                    "status": "unavailable",
                    "review_completed": False,
                    "blocking_reasons": ["output_contract_blocked"],
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                }
            return await orig_areview(version, stage=stage, exec_ctx=exec_ctx, reviewers=reviewers, arbiter=arbiter)

        monkeypatch.setattr(eng, "_areview_version", guarded_areview)

        res = asyncio.run(eng.arun(idempotency_key=f"w3-guard-{fail_stage}"))
        assert res["status"] == "exhausted"
        assert res["reason"] == "review_unavailable"
        assert res["status"] not in {"completed", "proposal_reviewed", "plan_reviewed"}

        ex = eng.runtime.get_execution(eng.execution_id)
        assert ex["status"] == "failed"
        assert ex["tree_status"] == "exhausted"
        latest = tree_store.latest_checkpoint(db.conn, ex["active_branch_id"], execution_id=eng.execution_id)
        assert latest is not None and latest["stage_status"] == "exhausted"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 11. Wave 4 Regression Tests: Preflight Blocked & Empty Review Dict Guards
# ---------------------------------------------------------------------------


class _PreflightBlockedPlanAuthor(CountingAuthorClient):
    """Author client whose experiment_plan declares an unaddressed confound triggering preflight v2 block."""

    def generate_json(self, payload: dict) -> dict:
        out = super().generate_json(payload)
        if payload.get("stage") == "experiment_plan":
            out["alternative_explanations"] = ["Unmitigated hardware thermal throttling artifact"]
        return out


def _authorize_full_research_mandate(eng: TreePipelineEngine, contract: dict) -> None:
    from edara.framework.experiments.responsibility import (
        EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy, save_mandate,
    )
    from edara.framework.policy.bootstrap import _ensure_mandate

    mandate = _ensure_mandate(eng.conn, contract["version_id"])
    if "experiment_plan" not in mandate.get("allowed_artifact_kinds", ()):
        pol = MandatePolicy.model_validate(
            {k: mandate[k] for k in MandatePolicy.model_fields if k in mandate}
        ).model_dump(mode="json")
        pol.update(
            active=True,
            authorization_scope="full_research",
            target_stage="writing_ready",
            allowed_actions=list(dict.fromkeys([*mandate["allowed_actions"], *EXPERIMENT_ACTIONS])),
            allowed_artifact_kinds=list(dict.fromkeys([*mandate["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
        )
        with transaction(eng.conn):
            save_mandate(eng.conn, {**pol, "topic_contract_version": contract["version_id"]}, mandate["mandate_version"])


@pytest.mark.parametrize(
    ("execution_profile", "authorization_scope", "completion_target"),
    [
        ("linear_fast", "research_plan", "plan_reviewed"),
        ("tree_research", "research_plan", "plan_reviewed"),
        ("tree_research", "full_research", "stage_6"),
    ],
)
def test_stage5b_preflight_blocked_prevents_plan_reviewed_and_stage6_across_profiles(
    tmp_path,
    execution_profile: str,
    authorization_scope: str,
    completion_target: str,
):
    """Wave 4: real _default_stage_5b preflight_v2 block routes to exhausted/preflight_blocked without plan_reviewed or stage_6."""
    ws, db = _setup_workspace(tmp_path / f"w4_preflight_{execution_profile}_{authorization_scope}")
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        author = _PreflightBlockedPlanAuthor(model_family="author-family")
        stage6_entries = 0

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            if authorization_scope == "full_research":
                _authorize_full_research_mandate(eng, contract)
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["w4-preflight", execution_profile, authorization_scope]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s6_forbidden(_eng: TreePipelineEngine, _ctx: dict):
            nonlocal stage6_entries
            stage6_entries += 1
            pytest.fail("stage_6 must never run on preflight_blocked plan")

        stage_adapters = {"stage_0": s0, "stage_1_2": s12}
        if authorization_scope == "full_research":
            stage_adapters["stage_6"] = s6_forbidden

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": execution_profile,
                "authorization_scope": authorization_scope,
                "initial_ideas": 2,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": execution_profile,
                    "completion_target": completion_target,
                },
            },
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters=stage_adapters,
        )

        res = asyncio.run(eng.arun(idempotency_key=f"w4-preflight-{execution_profile}-{authorization_scope}"))
        assert res["status"] == "exhausted"
        assert res["reason"] == "preflight_blocked"
        assert res["status"] not in {"plan_reviewed", "completed", "proposal_reviewed", "stage_6"}
        assert stage6_entries == 0

        exec_state = eng.runtime.get_execution(eng.execution_id)
        assert exec_state is not None
        assert exec_state["status"] == "failed"
        assert exec_state["tree_status"] == "exhausted"

        ckpts = tree_store.list_checkpoints(db.conn, execution_id=eng.execution_id)
        assert sum(1 for c in ckpts if c["stage_status"] == "completed") == 0
        assert sum(1 for c in ckpts if c["stage"] == "stage_6") == 0
        latest = tree_store.latest_checkpoint(db.conn, exec_state["active_branch_id"], execution_id=eng.execution_id)
        assert latest is not None and latest["stage_status"] == "exhausted"

        plan_row = db.conn.execute(
            "SELECT version_id FROM research_versions WHERE kind='experiment_plan' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        assert plan_row is not None
        elig = ResearchService(db.conn).eligibility(plan_row["version_id"])
        assert elig["review_completed"] is False
        assert elig["qualification"] != "eligible"
        assert any(b.get("code") == "reviews_missing" for b in (elig.get("blocking_reasons") or ()))
    finally:
        db.close()


@pytest.mark.parametrize("fail_stage", ["stage_3", "stage_4", "stage_5", "stage_5b"])
def test_empty_review_dict_with_reviewers_configured_does_not_advance_stages_3_to_5b(
    tmp_path,
    fail_stage: str,
):
    """Wave 4: adapter returning 'review': {} with reviewers configured routes to exhausted/review_missing."""
    ws, db = _setup_workspace(tmp_path / f"w4_empty_review_{fail_stage}")
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        author = CountingAuthorClient(model_family="author-family")
        auth_scope = "full_research" if fail_stage == "stage_5b" else "research_plan"
        completion_target = "stage_6" if fail_stage == "stage_5b" else "plan_reviewed"

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            if auth_scope == "full_research":
                _authorize_full_research_mandate(eng, contract)
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["w4-empty-review", fail_stage]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s3_empty(eng: TreePipelineEngine, ctx: dict):
            with transaction(eng.conn):
                _seed_gap(eng.conn, "g-w4-empty-s3", "missing_bridge", "Claim")
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=f"{ctx['branch']['artifact_id']}-empty-s3",
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": "Empty Review Idea",
                    "gap_id": "g-w4-empty-s3",
                    "mechanism": "Dynamic entropy threshold gating",
                    "prediction": "Improves accuracy on matched datasets",
                    "falsifier": "Fails if delta <= 0",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="stage_3 empty review fixture",
                admitted_evidence_ids=[ev1],
            )
            return {"version": ver, "review": {}, "llm_calls": 1}

        async def s4_empty(eng: TreePipelineEngine, ctx: dict):
            idea_ver = ctx["idea"]
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"{ctx['branch']['artifact_id']}-empty-s4",
                contract_version=contract["version_id"],
                dependencies=(idea_ver["version_id"],),
                payload={
                    "title": "Empty Review Method",
                    "steps": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "required_evidence": [ev1],
                },
                exec_ctx=ctx["execution_context"],
                reason="stage_4 empty review fixture",
                admitted_evidence_ids=[ev1],
            )
            return {"version": ver, "review": {}, "llm_calls": 1}

        async def s5_empty(eng: TreePipelineEngine, ctx: dict):
            meth_ver = ctx["method"]
            ver = eng._create_prospective_version(
                kind="proposal",
                artifact_id=f"{ctx['branch']['artifact_id']}-empty-s5",
                contract_version=contract["version_id"],
                dependencies=(meth_ver["version_id"],),
                payload={
                    "title": "Empty Review Proposal",
                    "problem": "Memory budget",
                    "gap": "Static eviction fails",
                    "idea": "Dynamic entropy gating",
                    "method": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "method", "text": "Grounded claim", "evidence_ids": [ev1]}],
                },
                exec_ctx=ctx["execution_context"],
                reason="stage_5 empty review fixture",
                admitted_evidence_ids=[ev1],
            )
            return {"version": ver, "review": {}, "llm_calls": 1}

        async def s5b_empty(eng: TreePipelineEngine, ctx: dict):
            prop_ver = ctx["proposal"]
            mandate = eng._ensure_mandate_for_scope(contract)
            ver = eng._create_prospective_version(
                kind="experiment_plan",
                artifact_id=f"{ctx['branch']['artifact_id']}-empty-s5b",
                contract_version=contract["version_id"],
                dependencies=(prop_ver["version_id"],),
                payload=_sample_plan_payload(prop_ver["version_id"], mandate["mandate_version"]),
                exec_ctx=ctx["execution_context"],
                reason="stage_5b empty review fixture",
                admitted_evidence_ids=[ev1],
            )
            return {"version": ver, "review": {}, "llm_calls": 1}

        def _forbid_stage(stage_name: str):
            async def _forbidden(_eng: TreePipelineEngine, _ctx: dict):
                pytest.fail(f"{stage_name} must never run after empty review in {fail_stage}")
            return _forbidden

        stage_adapters = {"stage_0": s0, "stage_1_2": s12}
        if fail_stage == "stage_3":
            stage_adapters["stage_3"] = s3_empty
            stage_adapters["stage_4"] = _forbid_stage("stage_4")
        elif fail_stage == "stage_4":
            stage_adapters["stage_4"] = s4_empty
            stage_adapters["stage_5"] = _forbid_stage("stage_5")
        elif fail_stage == "stage_5":
            stage_adapters["stage_5"] = s5_empty
            stage_adapters["stage_5b"] = _forbid_stage("stage_5b")
        else:
            stage_adapters["stage_5b"] = s5b_empty
            stage_adapters["stage_6"] = _forbid_stage("stage_6")

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "authorization_scope": auth_scope,
                "initial_ideas": 2,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": completion_target,
                },
            },
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters=stage_adapters,
        )

        res = asyncio.run(eng.arun(idempotency_key=f"w4-empty-review-{fail_stage}"))
        assert res["status"] == "exhausted"
        assert res["reason"] == "review_missing"
        assert res["status"] not in {"completed", "proposal_reviewed", "plan_reviewed", "stage_6"}

        exec_state = eng.runtime.get_execution(eng.execution_id)
        assert exec_state is not None
        assert exec_state["status"] == "failed"
        assert exec_state["tree_status"] == "exhausted"

        ckpts = tree_store.list_checkpoints(db.conn, execution_id=eng.execution_id)
        assert sum(1 for c in ckpts if c["stage_status"] == "completed") == 0
        latest = tree_store.latest_checkpoint(db.conn, exec_state["active_branch_id"], execution_id=eng.execution_id)
        assert latest is not None and latest["stage_status"] == "exhausted"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 12. M4 Regression Tests: D0.1/D0.2/D0.3/D0.4/D0.6 Wiring & Guardrails
# ---------------------------------------------------------------------------


def test_m4_prepare_db_truncation_retry_heterogeneous_profiles(tmp_path, monkeypatch):
    """D0.3: _prepare_db_truncation_retry uses op['profile'] and clamps safely against primary fallback_profiles."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.correction import _prepare_db_truncation_retry
    from edara.framework.execution.operations import OperationService
    from edara.framework.providers.live import prepare_call

    ws, db = _setup_workspace(tmp_path / "m4_trunc", adopt_light_policy=False)
    try:
        monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")

        # Case A: large primary (8192) + smaller active fallback (1024, truncated at 512) -> upscales to 1024 (not 2560).
        base_dict = _live_profile("prof-big", "deepseek")
        primary_big = ModelProfile.model_validate(
            {**base_dict, "max_output_tokens": 8192, "parameters": {"max_tokens": 512}}
        )
        fallback_small = primary_big.model_copy(
            update={"profile_id": "prof-small", "max_output_tokens": 1024, "parameters": {"max_tokens": 512}}
        )
        client_a = LiveModelClient(db, primary_big, budget_microusd=100_000, fallback_profiles=[fallback_small])
        msgs = [SystemMessage(content="sys"), HumanMessage(content="usr")]

        with execution_scope(db, kind="policy", budget_microusd=100_000):
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-trunc-orig-a", "execution", "policy_author_method", "author", "running", "{}", now()),
                )
            with job_scope(db, "job-trunc-orig-a"):
                ops = OperationService(db.conn)
                ops.initialize()
                prep_small = prepare_call(
                    fallback_small,
                    msgs,
                    [],
                    output_limit=512,
                )
                ops.prepare(
                    "op-trunc-a",
                    job_id="job-trunc-orig-a",
                    kind="policy_author_method",
                    profile=fallback_small,
                    prepared=prep_small,
                    request={"system": "sys", "user": "usr", "prepared": prep_small.model_dump(mode="json")},
                )
                ops.claim("op-trunc-a")
                ops.capture_raw(
                    "op-trunc-a",
                    1,
                    RawModelResponse(
                        status_code=200,
                        headers={},
                        request_fingerprint=prep_small.request_fingerprint,
                        body_base64=base64.b64encode(
                            json.dumps(
                                {
                                    "model": fallback_small.model,
                                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "{"}}],
                                    "usage": {"prompt_tokens": 10, "completion_tokens": 512, "total_tokens": 522},
                                }
                            ).encode("utf-8")
                        ).decode("ascii"),
                    ),
                )
                try:
                    ops.process_saved("op-trunc-a")
                except FrameworkError as proc_err:
                    assert proc_err.code == "model_output_truncated"
                res_a = _prepare_db_truncation_retry(
                    client_a,
                    "op-trunc-a",
                    "sys",
                    "usr",
                    job_id="job-trunc-orig-a",
                    kind="policy_author_method",
                    output_contract=None,
                )
                assert res_a is not None
                assert res_a[5] == 1024

        # Case B: maximum-capacity primary + fixed fallback -> upscaled_limit clamped to None so primary doesn't capacity_override.
        primary_max = ModelProfile.model_validate(
            {
                **base_dict,
                "profile_id": "prof-max",
                "model": "deepseek-reasoner",
                "capacity_policy": "max_available/v1",
                "max_output_tokens": 8192,
                "parameters": {},
            }
        )
        client_b = LiveModelClient(db, primary_max, budget_microusd=100_000, fallback_profiles=[fallback_small])
        with execution_scope(db, kind="policy", budget_microusd=100_000):
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-trunc-orig-b", "execution", "policy_author_method", "author", "running", "{}", now()),
                )
            with job_scope(db, "job-trunc-orig-b"):
                prep_b = prepare_call(
                    fallback_small,
                    [SystemMessage(content="sys-b"), HumanMessage(content="usr-b")],
                    [],
                    output_limit=512,
                )
                ops.prepare(
                    "op-trunc-b",
                    job_id="job-trunc-orig-b",
                    kind="policy_author_method",
                    profile=fallback_small,
                    prepared=prep_b,
                    request={"system": "sys-b", "user": "usr-b", "prepared": prep_b.model_dump(mode="json")},
                )
                ops.claim("op-trunc-b")
                ops.capture_raw(
                    "op-trunc-b",
                    1,
                    RawModelResponse(
                        status_code=200,
                        headers={},
                        request_fingerprint=prep_b.request_fingerprint,
                        body_base64=base64.b64encode(
                            json.dumps(
                                {
                                    "model": fallback_small.model,
                                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "{"}}],
                                    "usage": {"prompt_tokens": 10, "completion_tokens": 512, "total_tokens": 522},
                                }
                            ).encode("utf-8")
                        ).decode("ascii"),
                    ),
                )
                try:
                    ops.process_saved("op-trunc-b")
                except FrameworkError as proc_err:
                    assert proc_err.code == "model_output_truncated"
                res_b = _prepare_db_truncation_retry(
                    client_b,
                    "op-trunc-b",
                    "sys-b",
                    "usr-b",
                    job_id="job-trunc-orig-b",
                    kind="policy_author_method",
                    output_contract=None,
                )
                assert res_b is not None
                assert res_b[5] is None
    finally:
        db.close()


def test_m4_build_tree_engine_rejects_same_family_verifier_and_wires_resilience(tmp_path, monkeypatch):
    """D0.1 & D0.4: build_tree_engine forbids fast_extract self-review and wires standby/resilience/admission/fallbacks."""
    from edara.framework.scout.admission import AdmissionRunner

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")
    same_family_cfg = {
        "mode": "live",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
        "fast_extract_model_config": _live_profile("prof-ext", "qwen"),
        "verifier_model_config": _live_profile("prof-ver", "qwen"),
    }
    with pytest.raises(FrameworkError) as exc_same:
        policy_runtime.build_tree_engine(tmp_path / "same_fam", same_family_cfg)
    assert exc_same.value.code == "review_independence"

    no_ver_cfg = {
        "mode": "live",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
        "fast_extract_model_config": _live_profile("prof-ext", "qwen"),
    }
    with pytest.raises(FrameworkError) as exc_none:
        policy_runtime.build_tree_engine(tmp_path / "no_ver", no_ver_cfg)
    assert exc_none.value.code == "review_independence"

    full_cfg = {
        "mode": "live",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
        "budget_microusd": 100_000,
        "author_model_config": _live_profile("prof-auth", "deepseek"),
        "author_fallback_profiles": [_live_profile("prof-auth-fb", "deepseek-v3")],
        "fast_extract_model_config": _live_profile("prof-ext", "qwen"),
        "verifier_model_config": _live_profile("prof-ver", "mistral"),
        "review_model_configs": [
            _live_profile("prof-r1", "claude"),
            _live_profile("prof-r2", "gemini"),
            _live_profile("prof-r3", "gpt"),
        ],
        "standby_review_model_configs": [_live_profile("prof-sb1", "cohere")],
        "review_arbiter_model_config": _live_profile("prof-arb", "llama"),
        "parser_config": {"python": "/usr/bin/python3", "resources": "/tmp/res", "resources_sha256": "0" * 64},
    }
    eng = policy_runtime.build_tree_engine(tmp_path / "full_wire", full_cfg)
    try:
        assert isinstance(eng.admission_runner, AdmissionRunner)
        assert eng._owned_admission_runner is eng.admission_runner
        assert eng.model_config is not None and eng.model_config["model_family"] == "qwen"
        assert eng.parser_config == full_cfg["parser_config"]
        assert eng.panel_resilience == "panel-resilience/v1"
        assert len(eng.standby_reviewers) == 1
        assert len(eng.author_client.fallback_profiles) == 1
        # Replacing admission_runner with a mock lacking .close() must not break eng.close().
        eng.admission_runner = SimpleNamespace(arun=None)
    finally:
        eng.close()


def test_m4_empty_reviewer_pool_rejected_and_legacy_policy_locked(tmp_path):
    """D0.4: empty reviewer pool auto-pass is forbidden and LEGACY_POLICY is locked even on LIGHT_POLICY DBs."""
    from edara.framework.research.policy import LEGACY_POLICY, active_policy

    ws, db = _setup_workspace(tmp_path / "m4_empty_pool", adopt_light_policy=True)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        with transaction(db.conn):
            _seed_gap(db.conn, "g-m4-pool", "missing_bridge", "Claim")
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "linear_fast", "authorization_scope": "research_plan"},
            reviewers=(),
        )
        ex = eng._ensure_execution(idempotency_key="m4-pool-exec")
        from edara.framework.execution.context import inherited_execution_context

        owner = eng.runtime.claim_owner("m4-owner", ttl_seconds=60)
        try:
            eng.runtime.start(ex["execution_id"], owner)
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": ex["execution_id"],
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                exec_ctx = ExecutionContext(source="system", actor="test", execution_id=ex["execution_id"])
                ver = eng._create_prospective_version(
                    kind="idea",
                    artifact_id="art-m4-pool",
                    contract_version=contract["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Pool Rejection Idea",
                        "gap_id": "g-m4-pool",
                        "mechanism": "Dynamic entropy threshold gating",
                        "prediction": "Improves accuracy over baseline.",
                        "falsifier": "Fails if delta <= 0.",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=exec_ctx,
                    reason="test empty pool",
                    admitted_evidence_ids=[ev1],
                )
                with pytest.raises(FrameworkError) as exc_pool:
                    eng._review_version(ver, stage="stage_3", exec_ctx=exec_ctx)
                assert exc_pool.value.code == "review_panel_required"
                with pytest.raises(FrameworkError) as exc_apool:
                    asyncio.run(eng._areview_version(ver, stage="stage_3", exec_ctx=exec_ctx))
                assert exc_apool.value.code == "review_panel_required"

                # Calling _ensure_mandate_for_scope locks LEGACY_POLICY instead of PLAN_POLICY/LIGHT_POLICY.
                eng._ensure_mandate_for_scope(contract)
                assert active_policy(db.conn) == LEGACY_POLICY
        finally:
            eng.runtime.release(owner)
    finally:
        db.close()


@pytest.mark.parametrize("blocked_stage", ["stage_3", "stage_4", "stage_5"])
def test_m4_preflight_v2_blocks_stages_3_4_5_before_review(tmp_path, blocked_stage: str):
    """D0.3: preflight.validate_preflight_v2 blocks Stages 3, 4, and 5 cleanly before review."""
    ws, db = _setup_workspace(tmp_path / f"m4_pf_{blocked_stage}", adopt_light_policy=False)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        review_counter: list[int] = []

        class _PreflightBlockClient(CountingAuthorClient):
            def complete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "") -> dict:
                out = super().complete_json(system, user, job_id=job_id, kind=kind)
                if blocked_stage == "stage_3" and kind == "divergent_ideation":
                    out["prediction"] = "We have already validated the full benchmark and achieved 99%."
                return out

            def generate_json(self, payload: dict) -> dict:
                out = super().generate_json(payload)
                if blocked_stage == "stage_4" and payload.get("stage") == "method":
                    out["steps"] = ["We have already validated the training pipeline on held-out test sets."]
                elif blocked_stage == "stage_5" and payload.get("stage") == "proposal":
                    out["idea"] = "Results already verified and pre-registered externally."
                return out

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["m4-pf", blocked_stage]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "initial_ideas": 2,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": "plan_reviewed",
                },
            },
            author_client=_PreflightBlockClient(model_family="author-family"),
            reviewers=_cross_family_reviewers(db, review_counter),
            stage_adapters={"stage_0": s0, "stage_1_2": s12},
        )
        res = asyncio.run(eng.arun(idempotency_key=f"m4-pf-{blocked_stage}"))
        assert res["status"] == "exhausted"
        assert res["reason"] == "preflight_blocked"
        expected_reviews = {"stage_3": 0, "stage_4": 3, "stage_5": 6}[blocked_stage]
        assert len(review_counter) == expected_reviews
    finally:
        db.close()


def test_m4_downstream_handoff_reads_stage3_novelty_verified_from_leaf_ckpt(tmp_path):
    """D0.1: build_handoff on a Stage 5b leaf checkpoint reads ancestor Stage 3 novelty_verified."""
    from edara.framework.experiments.downstream_handoff import build_handoff

    ws, db = _setup_workspace(tmp_path / "m4_handoff", adopt_light_policy=False)
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        search_client = CountingSearchClient()
        admission_runner = CountingAdmissionRunner(db, evidence_per_paper=1)
        verifier_client = CountingVerifierClient()
        author = CountingAuthorClient(model_family="author-family")
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            budget_microusd=100_000,
            config={
                "topic": "Adaptive KV budget allocation",
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "min_papers": 4,
                "max_papers": 5,
                "initial_ideas": 2,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": "plan_reviewed",
                },
            },
            search_client=search_client,
            admission_runner=admission_runner,
            verifier_client=verifier_client,
            fast_extract_client=author,
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
        )
        res = eng.run(idempotency_key="m4-handoff-e2e")
        assert res["status"] == "plan_reviewed"

        handoff = build_handoff(db.conn, target_version_id=res["final_version_id"])
        assert handoff["checkpoint_id"].startswith("ckpt-s5b-")
        assert handoff["novelty_verified"] is True
    finally:
        db.close()


def test_m4_invoke_author_json_diff_repair_via_acomplete_validated(tmp_path, monkeypatch):
    """D0.3: _invoke_author_json routes LiveModelClient through acomplete_validated 1-shot diff repair."""
    from edara.framework.execution.context import execution_scope
    from edara.framework.research.models import MethodDraft

    ws, db = _setup_workspace(tmp_path / "m4_repair", adopt_light_policy=False)
    try:
        monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")
        profile = ModelProfile.model_validate(_live_profile("prof-auth-rep", "author-deepseek"))
        client = LiveModelClient(db, profile, budget_microusd=100_000, phase="author")
        seen_users: list[str] = []

        async def fake_send(prepared, prof):
            user_msg = prepared.body["messages"][-1]["content"]
            seen_users.append(user_msg)
            if len(seen_users) == 1:
                # Missing required 'validation' field -> triggers 1-shot ValidationError diff repair.
                out = {"title": "Repaired Method", "steps": ["Step 1"], "risks": []}
            else:
                req = json.loads(user_msg)
                assert req["protocol"] == "output-correction/v1"
                assert "validation" in json.dumps(req["errors"])
                out = {
                    "title": "Repaired Method",
                    "steps": ["Step 1"],
                    "validation": ["Measure paired accuracy delta."],
                    "risks": [],
                    "required_evidence": [],
                }
            body = {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(out)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40},
            }
            return RawModelResponse(
                status_code=200,
                headers={},
                request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send)
        eng = TreePipelineEngine(ws, db=db, mode="live", author_client=client)
        with execution_scope(db, kind="policy", budget_microusd=100_000) as ex:
            eng.execution_id = ex["execution_id"]
            res = asyncio.run(
                eng._invoke_author_json(
                    client,
                    "Return JSON only.",
                    {"stage": "method", "topic": "Adaptive routing"},
                    job_id="job-m4-repair-1",
                    kind="policy_author_method",
                    phase="method",
                    validator=lambda v: MethodDraft.model_validate(v).model_dump(mode="json"),
                )
            )
            assert len(seen_users) == 2
            assert res["validation"] == ["Measure paired accuracy delta."]
    finally:
        db.close()


def test_m4_r2_3b_active_round_review_policy_guard(tmp_path):
    """3b: active research_round freezing PLAN_POLICY is rejected, while review_policy_version=None locks meta to LEGACY_POLICY."""
    from edara.framework.research.policy import LEGACY_POLICY, PLAN_POLICY, active_policy

    # Case A: active round with PLAN_POLICY must raise review_policy_mismatch in _ensure_legacy_review_policy and arun().
    ws_a, db_a = _setup_workspace(tmp_path / "m4_3b_plan", adopt_light_policy=False)
    try:
        contract_a, _ = _seed_stage0_2_data(db_a, ResearchService(db_a.conn))
        round_rec_a = {
            "protocol": "research-round/v1",
            "round_id": "round-3b-plan",
            "topic_contract_version": contract_a["version_id"],
            "review_policy_version": PLAN_POLICY,
            "created_at": now(),
        }
        with transaction(db_a.conn):
            db_a.conn.execute(
                "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("round:round-3b-plan", digest(round_rec_a), "research_round", "@round", canonical(round_rec_a), now()),
            )
        assert active_policy(db_a.conn) == PLAN_POLICY
        eng_a = TreePipelineEngine(
            ws_a,
            db=db_a,
            mode="fake",
            config={"execution_profile": "linear_fast", "authorization_scope": "research_plan", "round_id": "round-3b-plan"},
            reviewers=_cross_family_reviewers(db_a, []),
        )
        with pytest.raises(FrameworkError) as exc_ensure:
            eng_a._ensure_legacy_review_policy()
        assert exc_ensure.value.code == "review_policy_mismatch"
        with pytest.raises(FrameworkError) as exc_arun:
            asyncio.run(eng_a.arun(idempotency_key="m4-3b-arun"))
        assert exc_arun.value.code == "review_policy_mismatch"
        assert active_policy(db_a.conn) == PLAN_POLICY
    finally:
        db_a.close()

    # Case B: active round with review_policy_version=None on a LIGHT_POLICY DB locks meta to LEGACY_POLICY.
    ws_b, db_b = _setup_workspace(tmp_path / "m4_3b_none", adopt_light_policy=True)
    try:
        contract_b, _ = _seed_stage0_2_data(db_b, ResearchService(db_b.conn))
        round_rec_b = {
            "protocol": "research-round/v1",
            "round_id": "round-3b-none",
            "topic_contract_version": contract_b["version_id"],
            "review_policy_version": None,
            "created_at": now(),
        }
        with transaction(db_b.conn):
            db_b.conn.execute(
                "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("round:round-3b-none", digest(round_rec_b), "research_round", "@round", canonical(round_rec_b), now()),
            )
        assert active_policy(db_b.conn) == LIGHT_POLICY
        eng_b = TreePipelineEngine(
            ws_b,
            db=db_b,
            mode="fake",
            config={"execution_profile": "linear_fast", "authorization_scope": "research_plan", "round_id": "round-3b-none"},
            reviewers=_cross_family_reviewers(db_b, []),
        )
        from edara.framework.execution.context import inherited_execution_context

        ex_b = eng_b._ensure_execution(idempotency_key="m4-3b-none-exec")
        owner_b = eng_b.runtime.claim_owner("m4-3b-owner", ttl_seconds=60)
        try:
            eng_b.runtime.start(ex_b["execution_id"], owner_b)
            with inherited_execution_context(
                {
                    "database": str((ws_b / "research.db").resolve()),
                    "execution_id": ex_b["execution_id"],
                    "owner_token": owner_b,
                    "control_revision": ex_b["control_revision"],
                }
            ):
                eng_b._ensure_legacy_review_policy()
                assert active_policy(db_b.conn) == LEGACY_POLICY
        finally:
            eng_b.runtime.release(owner_b)
    finally:
        db_b.close()


def test_m4_r2_2f_verifier_fallback_cross_family_and_persistence(tmp_path, monkeypatch):
    """2f: global same-family fallbacks are stripped for verifier, explicit same-family verifier fallbacks fail, and failover family persists."""
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.p1a.entailment import EntailmentVerifier

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")

    # (a) build_tree_engine strips fast_extract family from global fallback_profiles for verifier while keeping author same-family fallbacks.
    cfg_global = {
        "mode": "live",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
        "budget_microusd": 100_000,
        "author_model_config": _live_profile("prof-2f-auth", "deepseek"),
        "author_fallback_profiles": [_live_profile("prof-2f-auth-fb", "deepseek")],
        "fast_extract_model_config": _live_profile("prof-2f-ext", "qwen"),
        "verifier_model_config": _live_profile("prof-2f-ver", "mistral"),
        "fallback_profiles": [
            _live_profile("prof-2f-fb-qwen", "Qwen"),
            _live_profile("prof-2f-fb-claude", "claude"),
        ],
        "review_model_configs": [
            _live_profile("prof-2f-r1", "claude"),
            _live_profile("prof-2f-r2", "gemini"),
            _live_profile("prof-2f-r3", "gpt"),
        ],
        "review_arbiter_model_config": _live_profile("prof-2f-arb", "llama"),
    }
    eng = policy_runtime.build_tree_engine(tmp_path / "m4_2f_global", cfg_global)
    try:
        assert [p.model_family for p in eng.verifier_client.fallback_profiles] == ["claude"]
        assert [p.model_family for p in eng.author_client.fallback_profiles] == ["deepseek", "Qwen", "claude"]
    finally:
        eng.close()

    # (b) Explicit verifier_fallback_profiles / verify_fallback_profiles carrying extractor family must raise review_independence.
    for fb_key in ("verifier_fallback_profiles", "verify_fallback_profiles"):
        cfg_explicit = {
            "mode": "live",
            "authorization_scope": "research_plan",
            "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
            "fast_extract_model_config": _live_profile("prof-2f-ext2", "qwen"),
            "verifier_model_config": _live_profile("prof-2f-ver2", "mistral"),
            fb_key: [_live_profile("prof-2f-bad-fb", "QWEN")],
        }
        with pytest.raises(FrameworkError) as exc_exp:
            policy_runtime.build_tree_engine(tmp_path / f"m4_2f_{fb_key}", cfg_explicit)
        assert exc_exp.value.code == "review_independence"

    cfg_empty_fam = {
        "mode": "live",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": PROTOCOL, "completion_target": "plan_reviewed"},
        "fast_extract_model_config": _live_profile("prof-2f-ext3", "qwen"),
        "verifier_model_config": _live_profile("prof-2f-ver3", "mistral"),
        "verifier_fallback_profiles": [_live_profile("prof-2f-empty-fb", "")],
    }
    with pytest.raises(FrameworkError) as exc_empty_fb:
        policy_runtime.build_tree_engine(tmp_path / "m4_2f_empty_fb", cfg_empty_fam)
    assert exc_empty_fb.value.code == "review_independence"

    # (c) Direct EntailmentVerifier.verify_batch / averify_batch rejects same-family fallback_profiles and records failover family.
    ws, db = _setup_workspace(tmp_path / "m4_2f_entail", adopt_light_policy=False)
    try:
        with transaction(db.conn):
            db.conn.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("p-2f", "Paper 2f", "fixture", digest(["p-2f"]), "raw/p-2f", "live", "parsed", now()),
            )
            db.conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ("sec-2f", "p-2f", 1, "methods", "Verbatim quote here.", digest(["sec-2f"]), now()),
            )
            for ev_id in ("ev-2f-sync", "ev-2f-async"):
                db.conn.execute(
                    "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (ev_id, "p-2f", "sec-2f", "atom", "Claim 2f", "{}", "Verbatim quote here.", "admitted", "pending", now()),
                )

        mistral_prof = ModelProfile.model_validate(_live_profile("prof-2f-mistral", "mistral"))
        qwen_fb = ModelProfile.model_validate(_live_profile("prof-2f-qwen-fb", "qwen"))
        claude_fb = ModelProfile.model_validate(_live_profile("prof-2f-claude-fb", "claude"))

        bad_client = LiveModelClient(
            db,
            mistral_prof,
            budget_microusd=100_000,
            phase="verify",
            fallback_profiles=[qwen_fb],
        )
        verifier = EntailmentVerifier()
        with pytest.raises(FrameworkError) as exc_sync:
            verifier.verify_batch(db, [{"evidence_id": "ev-2f-sync"}], verifier_client=bad_client, extractor_family="qwen")
        assert exc_sync.value.code == "review_independence"
        with pytest.raises(FrameworkError) as exc_async:
            asyncio.run(
                verifier.averify_batch(db, [{"evidence_id": "ev-2f-async"}], verifier_client=bad_client, extractor_family="qwen")
            )
        assert exc_async.value.code == "review_independence"

        good_client = LiveModelClient(
            db,
            mistral_prof,
            budget_microusd=100_000,
            phase="verify",
            fallback_profiles=[claude_fb],
        )
        called_families: list[str] = []

        async def fake_send_failover(prepared, prof):
            called_families.append(prof.model_family)
            if prof.model_family == "mistral":
                return RawModelResponse(
                    status_code=503,
                    headers={},
                    request_fingerprint=prepared.request_fingerprint,
                    body_base64=base64.b64encode(json.dumps({"error": "upstream_503"}).encode("utf-8")).decode("ascii"),
                )
            user_payload = json.loads(prepared.body["messages"][-1]["content"])
            checks = [
                {
                    "evidence_id": item["evidence_id"],
                    "verdict": "entailed",
                    "rationale": "Quote entails claim.",
                    "hedged_claim": None,
                }
                for item in user_payload["items"]
            ]
            body = {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"checks": checks})}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 20, "total_tokens": 35},
            }
            return RawModelResponse(
                status_code=200,
                headers={},
                request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send_failover)
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"recovery_policy": {"model_transport": {"enabled": False}}}):
            with transaction(db.conn):
                for jid in ("job-2f-sync", "job-2f-async"):
                    db.conn.execute(
                        "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                        (jid, "execution", "entailment_verify", "verify", "running", "{}", now()),
                    )
            with job_scope(db, "job-2f-sync"):
                res_sync = verifier.verify_batch(
                    db,
                    [{"evidence_id": "ev-2f-sync"}],
                    verifier_client=good_client,
                    extractor_family="qwen",
                    job_id="job-2f-sync",
                )
            with job_scope(db, "job-2f-async"):
                res_async = asyncio.run(
                    verifier.averify_batch(
                        db,
                        [{"evidence_id": "ev-2f-async"}],
                        verifier_client=good_client,
                        extractor_family="qwen",
                        job_id="job-2f-async",
                    )
                )

        assert res_sync["verifier_family"] == "claude"
        assert res_async["verifier_family"] == "claude"
        assert "claude" in called_families
        for ev_id in ("ev-2f-sync", "ev-2f-async"):
            ev_row = db.conn.execute(
                "SELECT payload FROM events WHERE kind='entailment_verified' AND reference=? ORDER BY rowid DESC LIMIT 1",
                (ev_id,),
            ).fetchone()
            assert ev_row is not None
            assert json.loads(ev_row[0])["verifier_family"] == "claude"
            status_row = db.conn.execute(
                "SELECT review_status FROM evidence WHERE evidence_id=?",
                (ev_id,),
            ).fetchone()
            assert status_row is not None and status_row[0] == "accepted"
    finally:
        db.close()


@pytest.mark.parametrize("max_policy", ["max_available/v1", "max_available/v2"])
def test_m4_r2_1d_option_b_truncation_failover_max_available_parity(tmp_path, monkeypatch, max_policy: str):
    """1d Option B: fixed primary truncates -> Call 2 primary 503 -> max_available/v1|v2 fallback succeeds without capacity_override."""
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.correction import acomplete_validated

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")
    ws, db = _setup_workspace(tmp_path / f"m4_1d_{max_policy.replace('/', '_')}", adopt_light_policy=False)
    try:
        tag = max_policy.replace("/", "_")
        fixed_primary = ModelProfile.model_validate(
            {
                **_live_profile(f"prof-1d-fixed-{tag}", "deepseek"),
                "rate_group": f"rg-1d-fixed-{tag}",
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}, "max_tokens": 512},
            }
        )
        valid_method_json = json.dumps(
            {
                "title": "Method 1d",
                "steps": ["Step 1"],
                "validation": ["Measure delta"],
                "risks": [],
                "required_evidence": [],
            }
        )
        max_fallback = ModelProfile.model_validate(
            {
                **_live_profile(f"prof-1d-max-{tag}", "deepseek"),
                "rate_group": f"rg-1d-max-{tag}",
                "capacity_policy": max_policy,
                "capability_source": "https://example.invalid/capabilities",
                "capability_checked_on": "2026-10-20",
                "reasoning_in_output": True,
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}},
            }
        )
        client = LiveModelClient(db, fixed_primary, budget_microusd=100_000, fallback_profiles=[max_fallback])
        recorded_calls: list[tuple[str, int | None]] = []

        async def fake_send_1d(prepared, prof):
            max_tok = prepared.body.get("max_tokens")
            recorded_calls.append((prof.profile_id, max_tok))
            if len(recorded_calls) == 1:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title":'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 512, "total_tokens": 522},
                }
                status = 200
            elif prof.profile_id == fixed_primary.profile_id:
                body = {"error": "primary_503"}
                status = 503
            else:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": valid_method_json}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
                }
                status = 200
            return RawModelResponse(
                status_code=status,
                headers={},
                request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send_1d)
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"recovery_policy": {"model_transport": {"enabled": False}}}):
            jid = f"job-1d-{tag}"
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    (jid, "execution", "policy_author_method", "author", "running", "{}", now()),
                )
            with job_scope(db, jid):
                res = asyncio.run(
                    acomplete_validated(
                        client,
                        "Return JSON",
                        "Payload",
                        job_id=jid,
                        kind="policy_author_method",
                        validator=lambda v: v,
                        allow_truncation_retry=True,
                    )
                )
        assert res["title"] == "Method 1d"
        assert recorded_calls == [
            (fixed_primary.profile_id, 512),
            (fixed_primary.profile_id, 2560),
            (max_fallback.profile_id, 8192),
        ]
    finally:
        db.close()


def test_m4_r2_1d_healthy_primary_preserves_upscaling_and_v2_1e_parity(tmp_path, monkeypatch):
    """1d-healthy: healthy fixed primary still upscales to 2560; 1e: max_available/v2 primary CB closed + fixed truncates cleanly."""
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.correction import acomplete_validated

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-live-fixture")
    ws, db = _setup_workspace(tmp_path / "m4_1d_healthy_1e", adopt_light_policy=False)
    try:
        valid_method_json = json.dumps(
            {
                "title": "Method Healthy",
                "steps": ["Step 1"],
                "validation": ["Measure delta"],
                "risks": [],
                "required_evidence": [],
            }
        )
        # 1d-healthy: fixed 8192 primary + max_available/v1 fallback; primary truncates on Call 1 and is healthy on Call 2 -> max_tokens == 2560.
        healthy_primary = ModelProfile.model_validate(
            {
                **_live_profile("prof-1d-healthy-fixed", "deepseek"),
                "rate_group": "rg-1d-healthy-fixed",
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}, "max_tokens": 512},
            }
        )
        max_v1_fb = ModelProfile.model_validate(
            {
                **_live_profile("prof-1d-healthy-maxv1", "deepseek"),
                "rate_group": "rg-1d-healthy-maxv1",
                "capacity_policy": "max_available/v1",
                "capability_source": "https://example.invalid/capabilities",
                "capability_checked_on": "2026-10-20",
                "reasoning_in_output": True,
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}},
            }
        )
        client_healthy = LiveModelClient(db, healthy_primary, budget_microusd=100_000, fallback_profiles=[max_v1_fb])
        healthy_calls: list[tuple[str, int | None]] = []

        async def fake_send_healthy(prepared, prof):
            healthy_calls.append((prof.profile_id, prepared.body.get("max_tokens")))
            if len(healthy_calls) == 1:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title":'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 512, "total_tokens": 522},
                }
            else:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": valid_method_json}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                }
            return RawModelResponse(
                status_code=200,
                headers={},
                request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send_healthy)
        with execution_scope(db, kind="policy", budget_microusd=100_000):
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-1d-healthy", "execution", "policy_author_method", "author", "running", "{}", now()),
                )
            with job_scope(db, "job-1d-healthy"):
                res_healthy = asyncio.run(
                    acomplete_validated(
                        client_healthy,
                        "Return JSON",
                        "Payload healthy",
                        job_id="job-1d-healthy",
                        kind="policy_author_method",
                        validator=lambda v: v,
                        allow_truncation_retry=True,
                    )
                )
        assert res_healthy["title"] == "Method Healthy"
        assert healthy_calls == [
            (healthy_primary.profile_id, 512),
            (healthy_primary.profile_id, 2560),
        ]

        # 1e (max_available/v2 parity): max_available/v2 primary CB closed + fixed fallback truncates -> Call 2 runs max_available/v2 cleanly.
        max_v2_primary = ModelProfile.model_validate(
            {
                **_live_profile("prof-1e-v2-max", "deepseek"),
                "rate_group": "rg-1e-v2-max",
                "capacity_policy": "max_available/v2",
                "capability_source": "https://example.invalid/capabilities",
                "capability_checked_on": "2026-10-20",
                "reasoning_in_output": True,
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}},
            }
        )
        fixed_fb_1e = ModelProfile.model_validate(
            {
                **_live_profile("prof-1e-v2-fixed", "deepseek"),
                "rate_group": "rg-1e-v2-fixed",
                "max_output_tokens": 8192,
                "parameters": {"thinking": {"type": "disabled"}, "max_tokens": 512},
            }
        )
        client_1e = LiveModelClient(db, max_v2_primary, budget_microusd=100_000, fallback_profiles=[fixed_fb_1e])
        calls_1e: list[tuple[str, int | None]] = []

        async def fake_send_1e(prepared, prof):
            calls_1e.append((prof.profile_id, prepared.body.get("max_tokens")))
            if len(calls_1e) == 1:
                body = {"error": "primary_503"}
                status = 503
            elif len(calls_1e) == 2:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title":'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 512, "total_tokens": 522},
                }
                status = 200
            else:
                body = {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": valid_method_json}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
                }
                status = 200
            return RawModelResponse(
                status_code=status,
                headers={},
                request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send_1e)
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"recovery_policy": {"model_transport": {"enabled": False}}}):
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-1e-v2", "execution", "policy_author_method", "author", "running", "{}", now()),
                )
            with job_scope(db, "job-1e-v2"):
                # Direct prepare_json on max_available/v2 primary with output_limit must still reject capacity_override.
                with pytest.raises(FrameworkError) as cap_exc:
                    client_1e.prepare_json("sys", "usr", job_id="job-1e-v2", kind="policy_author_method", output_limit=2048)
                assert cap_exc.value.code == "capacity_override"

                res_1e = asyncio.run(
                    acomplete_validated(
                        client_1e,
                        "Return JSON",
                        "Payload 1e",
                        job_id="job-1e-v2",
                        kind="policy_author_method",
                        validator=lambda v: v,
                        allow_truncation_retry=True,
                    )
                )
        assert res_1e["title"] == "Method Healthy"
        assert calls_1e == [
            (max_v2_primary.profile_id, 8192),
            (fixed_fb_1e.profile_id, 512),
            (max_v2_primary.profile_id, 8192),
        ]
    finally:
        db.close()


def test_stage4_authoring_grounds_due_requirements_and_bounded_local_revision(tmp_path):
    """Stage 4 passes contract constraints + upstream carried_limits and executes bounded 1-round local revision."""
    ws, db = _setup_workspace(tmp_path / "stage4_grounded_local_rev")
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        # Seed gap material + idea version + a completed Stage 3 review emitting a carried_limit due at method_to_proposal.
        gap_data = {
            "gap_id": "g-1",
            "motif": "contradiction_or_open_question",
            "claim": "Dynamic gating reduces memory overhead under matched latency.",
            "evidence_ids": [ev1],
            "mechanism_ids": [],
            "conditions": [],
            "reason": "Seed gap",
            "rq_ids": ["rq-1"],
        }
        with transaction(db.conn):
            db.conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                ("material:gap:g-1", digest(gap_data), "research_material", "seed-gap", canonical({"material_kind": "gap", "material_id": "g-1", "data": gap_data}), now()),
            )
        exec_ctx = ExecutionContext(source="system", actor="test")
        idea_ver = svc.create_version(
            VersionRequest(
                artifact_id="idea-grounded-1",
                kind="idea",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                idempotency_key="idea-grounded-1-v1",
                reason="Seed idea",
                execution_context=exec_ctx,
                payload={
                    "title": "Grounded Candidate Idea",
                    "gap_id": "g-1",
                    "operator": "novel_mechanism",
                    "mechanism": "Dynamic gating reduces memory overhead under matched latency.",
                    "prediction": "Improves accuracy by >= 2% under matched memory.",
                    "falsifier": "Falsified if accuracy gain < 2% under matched memory.",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
            )
        )
        seen_prompts: list[dict] = []

        class RevisingMethodAuthor:
            model_family = "author-family"

            async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **_kw):
                payload = json.loads(user)
                seen_prompts.append(payload)
                if payload.get("review_feedback"):
                    return {
                        "title": "Revised Grounded Method v2",
                        "steps": [
                            "Compute exact normalized entropy H_norm = H(p)/log(L) on calibration prefix N=256.",
                            "Compare against matched baseline within 200 GPU-hours budget.",
                        ],
                        "validation": ["Paired accuracy delta >= 2% with 95% bootstrap CI."],
                        "risks": ["Calibration prefix variance."],
                        "required_evidence": [ev1],
                    }
                return {
                    "title": "Initial Method v1",
                    "steps": ["Evaluate dynamic gating against baseline."],
                    "validation": ["Compare accuracy."],
                    "risks": ["Seed variance."],
                    "required_evidence": [ev1],
                }

        review_calls: list[str] = []

        async def mock_review(_eng, ver, stage, _ctx):
            review_calls.append(ver["version_id"])
            if len(review_calls) == 1:
                return {
                    "status": "insufficient",
                    "blocking_reasons": ["requirement:rql-demo-formula"],
                    "open_requirements": ["rql-demo-formula"],
                    "items": {
                        "requirement:rql-demo-formula": {
                            "passed": False,
                            "votes": [
                                {
                                    "reviewer_id": "r1",
                                    "verdict": "insufficient",
                                    "reason": "Missing exact normalized entropy formula.",
                                    "required_changes": ["Provide exact normalized entropy formula and prefix length."],
                                }
                            ],
                        }
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            return {
                "status": "pass",
                "blocking_reasons": [],
                "open_requirements": [],
                "items": {},
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                "llm_calls": 3,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "linear_fast", "authorization_scope": "research_plan"},
            author_client=RevisingMethodAuthor(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"review": mock_review},
        )
        # Inject upstream carried_limit via eligibility mock so Stage 4 sees due_requirements.
        orig_elig = eng.research.eligibility

        def fake_elig(vid: str):
            if vid == idea_ver["version_id"]:
                return {
                    "qualification": "eligible",
                    "carried_limits": [
                        {
                            "requirement_id": "rql-demo-formula",
                            "required_by": "method_to_proposal",
                            "text": "Define exact normalized entropy formula and calibration prefix length.",
                        }
                    ],
                }
            return orig_elig(vid)

        eng.research.eligibility = fake_elig
        branch = {"branch_id": "br-s4-test", "kind": "idea", "fork_reason": "initial", "lineage_id": "br-s4-test"}
        ctx = {
            "contract": contract,
            "branch": branch,
            "checkpoint": None,
            "idea": idea_ver,
            "admitted_evidence_ids": [ev1],
            "execution_context": exec_ctx,
        }
        res = asyncio.run(eng._default_stage_4(eng, ctx))
        assert len(seen_prompts) == 2
        assert seen_prompts[0]["due_requirements"][0]["requirement_id"] == "rql-demo-formula"
        assert seen_prompts[0]["admitted_evidence"][0]["evidence_id"] == ev1
        assert seen_prompts[0]["questions"]
        assert seen_prompts[1]["review_feedback"]["status"] == "insufficient"
        assert seen_prompts[1]["review_feedback"]["non_pass_findings"][0]["criterion"] == "requirement:rql-demo-formula"
        assert seen_prompts[1]["previous_draft"]["title"] == "Initial Method v1"
        assert len(review_calls) == 2
        assert res["review"]["status"] == "pass"
        assert res["version"]["revision_number"] == 2
        assert res["version"]["payload"]["title"] == "Revised Grounded Method v2"
        # Both v1 and v2 are preserved immutably in research_versions.
        versions = db.conn.execute(
            "SELECT revision_number FROM research_versions WHERE kind='method' ORDER BY revision_number"
        ).fetchall()
        assert [r["revision_number"] for r in versions] == [1, 2]
    finally:
        db.close()


def test_stage3_bounded_local_revision_resolves_needs_revision_immutably(tmp_path):
    """Stage 3 executes 1 bounded local revision on needs_revision without repeating ideation/novelty search."""
    ws, db = _setup_workspace(tmp_path / "stage3_local_rev")
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        exec_ctx = ExecutionContext(source="system", actor="test")
        seen_kinds: list[str] = []

        class RevisingIdeaAuthor:
            model_family = "author-family"

            async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **_kw):
                seen_kinds.append(kind)
                payload = json.loads(user)
                if kind == "p2_idea_revision":
                    assert payload["review_feedback"]["status"] == "needs_revision"
                    return {
                        "title": "Revised Grounded Idea v2",
                        "gap_id": payload["idea"]["gap_id"],
                        "operator": payload["idea"]["operator"],
                        "mechanism": "Head-stratified routing generalizes across model families and decoding workloads.",
                        "prediction": "Improves accuracy across two model families and both prefill/decode workloads.",
                        "falsifier": "Falsified if accuracy gain < 2% on either model family or workload.",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    }
                return {
                    "title": "Initial Idea v1",
                    "gap_id": "gap-init-1",
                    "operator": "novel_mechanism",
                    "mechanism": "Head-stratified routing cuts KV memory on single model.",
                    "prediction": "Improves accuracy by >= 2% at 32K context.",
                    "falsifier": "Falsified if accuracy gain < 2%.",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                }

        review_calls: list[str] = []

        async def mock_review(_eng, ver, stage, _ctx):
            review_calls.append(ver["version_id"])
            if len(review_calls) == 1:
                return {
                    "status": "needs_revision",
                    "blocking_reasons": ["rq:rq-1"],
                    "open_requirements": [],
                    "items": {
                        "rq:rq-1": {
                            "passed": False,
                            "votes": [
                                {
                                    "reviewer_id": "r1",
                                    "verdict": "partial",
                                    "reason": "Missing generalization across model families.",
                                    "required_changes": ["Address generalization across model families."],
                                }
                            ],
                        }
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            return {
                "status": "pass",
                "blocking_reasons": [],
                "open_requirements": [],
                "items": {},
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                "llm_calls": 3,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "initial_ideas": 1,
                "enable_evolution": False,
            },
            author_client=RevisingIdeaAuthor(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"review": mock_review},
        )
        branch = {
            "branch_id": "br-s3-rev",
            "artifact_id": "research-idea-s3-rev",
            "kind": "idea",
            "fork_reason": "initial",
            "lineage_id": "br-s3-rev",
        }
        ctx = {
            "contract": contract,
            "branch": branch,
            "checkpoint": None,
            "contradictions": [],
            "admitted_evidence_ids": [ev1],
            "execution_context": exec_ctx,
        }
        res = asyncio.run(eng._default_stage_3(eng, ctx))
        assert "p2_idea_revision" in seen_kinds
        assert len(review_calls) == 2
        assert res["review"]["status"] == "pass"
        assert res["version"]["revision_number"] == 2
        assert res["version"]["payload"]["title"] == "Revised Grounded Idea v2"
        versions = db.conn.execute(
            "SELECT revision_number FROM research_versions WHERE kind='idea' ORDER BY revision_number"
        ).fetchall()
        assert [r["revision_number"] for r in versions] == [1, 2]
    finally:
        db.close()


def test_experiment_plan_without_design_contract_pops_classifications_and_renders_requirement_states():
    """Plans without plan-design/v2 omit requirement_classifications in schema and render cleanly in UI _requirement_states."""
    from edara.framework.execution.output_catalog import contract_for_call
    from edara.framework.ui.current import _requirement_states

    contract = contract_for_call("policy_author_experiment_plan", json.dumps({"stage": "experiment_plan"}))
    props = contract.output_schema.get("properties") or {}
    assert "design_contract" not in props
    assert "requirement_interpretations" not in props
    assert "requirement_classifications" not in props

    # Even if an existing plan payload carries legacy requirement_classifications without design_contract,
    # _requirement_states must project inherited requirements without raising requirement_classification_unbound.
    plan = {
        "version_id": "rv-plan-1",
        "kind": "experiment_plan",
        "payload": {
            "requirement_classifications": [
                {"requirement_id": "rql-1", "verification_stage": "design", "reason": "Legacy field"}
            ]
        },
        "requirements": [
            {"requirement_id": "rql-1", "text": "Match compute budget.", "required_by": "plan_to_execution"}
        ],
        "eligibility": {
            "review_completed": True,
            "review_bundle_id": "rrb-1",
            "blocking_reasons": [],
            "requirement_applicability": [{"criterion": "requirement:rql-1", "status": "satisfied"}],
        },
    }
    states = _requirement_states(plan)
    assert states["rql-1"]["design_status"] == "satisfied"


def test_stage3_three_local_revisions_and_stagnation_early_exit(tmp_path):
    """Tier 1: Stage 3 defaults to 3 local revisions (v1->v2->v3->v4), injects revision hygiene, and exits early on stagnation."""
    # Part A: Passing on v3 (rev #2) when v1 fails consistency+grounding and v2 fixes those but has a minor falsifiability note.
    ws_a, db_a = _setup_workspace(tmp_path / "stage3_three_revs_pass")
    try:
        svc = ResearchService(db_a.conn)
        contract, ev1 = _seed_stage0_2_data(db_a, svc)
        exec_ctx = ExecutionContext(source="system", actor="test")
        rev_systems: list[str] = []
        rev_counter = [0]

        class ProgressiveIdeaAuthor:
            model_family = "author-family"

            async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **_kw):
                payload = json.loads(user)
                if kind == "p2_idea_revision":
                    rev_systems.append(system)
                    rev_counter[0] += 1
                    n = rev_counter[0] + 1
                    return {
                        "title": f"Progressive Idea v{n}",
                        "gap_id": payload["idea"]["gap_id"],
                        "operator": payload["idea"]["operator"],
                        "mechanism": f"Mechanism v{n} defines all thresholds inline (alpha=0.25) across workloads.",
                        "prediction": f"Prediction v{n} improves accuracy by >= 3% over matched baseline.",
                        "falsifier": f"Falsifier v{n} rejects if gain < 3% or CI includes zero.",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    }
                return {
                    "title": "Progressive Idea v1",
                    "gap_id": "gap-prog-1",
                    "operator": "novel_mechanism",
                    "mechanism": "Initial draft v1 mechanism.",
                    "prediction": "Improves accuracy by >= 2%.",
                    "falsifier": "Falsified if gain < 2%.",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                }

        review_calls_a: list[str] = []

        async def progressive_review(_eng, ver, stage, _ctx):
            review_calls_a.append(ver["version_id"])
            idx = len(review_calls_a)
            if idx == 1:
                return {
                    "status": "needs_revision",
                    "blocking_reasons": ["consistency", "grounding"],
                    "open_requirements": [],
                    "items": {
                        "consistency": {"passed": False, "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Formula mismatch.", "required_changes": ["Fix formula."]}]},
                        "grounding": {"passed": False, "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Add citation.", "required_changes": ["Cite evidence."]}]},
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            if idx == 2:
                return {
                    "status": "needs_revision",
                    "blocking_reasons": ["falsifiability"],
                    "open_requirements": [],
                    "items": {
                        "falsifiability": {"passed": False, "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Define threshold inline.", "required_changes": ["Define threshold alpha."]}]},
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            return {
                "status": "pass",
                "blocking_reasons": [],
                "open_requirements": [],
                "items": {},
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                "llm_calls": 3,
            }

        eng_a = TreePipelineEngine(
            ws_a,
            db=db_a,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_plan",
                "initial_ideas": 1,
                "enable_evolution": False,
            },
            author_client=ProgressiveIdeaAuthor(),
            reviewers=_cross_family_reviewers(db_a, []),
            stage_adapters={"review": progressive_review},
        )
        branch_a = {
            "branch_id": "br-s3-prog",
            "artifact_id": "research-idea-s3-prog",
            "kind": "idea",
            "fork_reason": "initial",
            "lineage_id": "br-s3-prog",
        }
        res_a = asyncio.run(eng_a._default_stage_3(eng_a, {
            "contract": contract,
            "branch": branch_a,
            "checkpoint": None,
            "contradictions": [],
            "admitted_evidence_ids": [ev1],
            "execution_context": exec_ctx,
        }))
        assert res_a["review"]["status"] == "pass"
        assert res_a["version"]["revision_number"] == 3
        assert len(review_calls_a) == 3
        assert rev_systems and all("Revision Hygiene:" in s for s in rev_systems)
    finally:
        db_a.close()

    # Part B: Stagnation guard breaks early after 2 consecutive identical non-pass signatures (stops at v3 instead of v4).
    ws_b, db_b = _setup_workspace(tmp_path / "stage3_stagnation_guard")
    try:
        svc_b = ResearchService(db_b.conn)
        contract_b, ev_b = _seed_stage0_2_data(db_b, svc_b)
        exec_ctx_b = ExecutionContext(source="system", actor="test")
        rev_n = [0]

        class StagnantIdeaAuthor:
            model_family = "author-family"

            async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **_kw):
                payload = json.loads(user)
                if kind == "p2_idea_revision":
                    rev_n[0] += 1
                    n = rev_n[0] + 1
                    return {
                        "title": f"Stagnant Idea v{n}",
                        "gap_id": payload["idea"]["gap_id"],
                        "operator": payload["idea"]["operator"],
                        "mechanism": f"Still unfixed mechanism variant {n}.",
                        "prediction": f"Prediction variant {n}.",
                        "falsifier": f"Falsifier variant {n}.",
                        "evidence_ids": [ev_b],
                        "rq_ids": ["rq-1"],
                    }
                return {
                    "title": "Stagnant Idea v1",
                    "gap_id": "gap-stag-1",
                    "operator": "novel_mechanism",
                    "mechanism": "Initial unfixed mechanism.",
                    "prediction": "Initial prediction.",
                    "falsifier": "Initial falsifier.",
                    "evidence_ids": [ev_b],
                    "rq_ids": ["rq-1"],
                }

        review_calls_b: list[str] = []

        async def always_same_fail(_eng, ver, stage, _ctx):
            review_calls_b.append(ver["version_id"])
            return {
                "status": "needs_revision",
                "blocking_reasons": ["grounding"],
                "open_requirements": [],
                "items": {
                    "grounding": {"passed": False, "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Still ungrounded.", "required_changes": ["Ground mechanism."]}]},
                },
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                "llm_calls": 3,
            }

        eng_b = TreePipelineEngine(
            ws_b,
            db=db_b,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_plan",
                "initial_ideas": 1,
                "enable_evolution": False,
            },
            author_client=StagnantIdeaAuthor(),
            reviewers=_cross_family_reviewers(db_b, []),
            stage_adapters={"review": always_same_fail},
        )
        branch_b = {
            "branch_id": "br-s3-stag",
            "artifact_id": "research-idea-s3-stag",
            "kind": "idea",
            "fork_reason": "initial",
            "lineage_id": "br-s3-stag",
        }
        res_b = asyncio.run(eng_b._default_stage_3(eng_b, {
            "contract": contract_b,
            "branch": branch_b,
            "checkpoint": None,
            "contradictions": [],
            "admitted_evidence_ids": [ev_b],
            "execution_context": exec_ctx_b,
        }))
        assert res_b["review"]["status"] == "needs_revision"
        # v1 (initial) + rev#1 (v2, streak=1) + rev#2 (v3, streak=2 -> stagnation break before v4)
        assert len(review_calls_b) == 3
        assert rev_n[0] == 2
    finally:
        db_b.close()


def test_stage3_runner_up_candidate_fallback_promotes_rank2(tmp_path):
    """Tier 2: When Stage 3 Elo Rank #1 fails scientific review, runner-up Rank #2 is promoted and reviewed cleanly."""
    ws, db = _setup_workspace(tmp_path / "stage3_runner_up")
    try:
        svc = ResearchService(db.conn)
        contract, ev1 = _seed_stage0_2_data(db, svc)
        exec_ctx = ExecutionContext(source="system", actor="test")
        seen_lessons: list[list[dict]] = []
        idea_idx = [0]

        class TwoCandidateAuthor:
            model_family = "author-family"

            async def acomplete_json(self, system: str, user: str, *, job_id: str = "", kind: str = "", **_kw):
                payload = json.loads(user)
                if kind == "p2_pairwise_elo" or ("candidate_A" in payload and "candidate_B" in payload):
                    return {"winner": "A", "rationale": "Candidate A has higher initial novelty."}
                if kind == "p2_idea_revision":
                    if payload.get("prior_candidate_lessons"):
                        seen_lessons.append(payload["prior_candidate_lessons"])
                    base = payload["idea"]
                    return {
                        "title": base["title"] + " (rev)",
                        "gap_id": base["gap_id"],
                        "operator": base["operator"],
                        "mechanism": base["mechanism"] + " Revised detail.",
                        "prediction": base["prediction"],
                        "falsifier": base["falsifier"],
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    }
                idea_idx[0] += 1
                if idea_idx[0] == 1:
                    return {
                        "title": "Alpha Fragile Hypothesis",
                        "gap_id": "gap-alpha",
                        "operator": "novel_mechanism",
                        "mechanism": "Alpha fragile route relying on uncalibrated heuristic scaling across sparse layers.",
                        "prediction": "Alpha predicts 5% latency reduction under narrow conditions.",
                        "falsifier": "Falsified if alpha latency reduction < 5%.",
                        "evidence_ids": [ev1],
                        "rq_ids": ["rq-1"],
                    }
                return {
                    "title": "Beta Grounded Architecture",
                    "gap_id": "gap-beta",
                    "operator": "structural_decomposition",
                    "mechanism": "Beta uses deterministic variance-bounded factorization grounded directly in admitted evidence.",
                    "prediction": "Beta predicts >= 4% accuracy gain across matched compute budgets.",
                    "falsifier": "Falsified if beta accuracy gain < 4% or CI spans zero.",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                }

        reviewed_titles: list[str] = []

        async def rank2_passes_review(_eng, ver, stage, _ctx):
            title = str(ver["payload"]["title"])
            reviewed_titles.append(title)
            if title.startswith("Alpha"):
                return {
                    "status": "needs_revision",
                    "blocking_reasons": ["consistency"],
                    "open_requirements": [],
                    "items": {
                        "consistency": {
                            "passed": False,
                            "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Alpha mechanism is contradictory.", "required_changes": ["Eliminate heuristic scaling contradiction."]}],
                        }
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            if title == "Beta Grounded Architecture":
                # Trigger 1 revision on Beta so we also assert prior_candidate_lessons propagation!
                return {
                    "status": "needs_revision",
                    "blocking_reasons": ["falsifiability"],
                    "open_requirements": [],
                    "items": {
                        "falsifiability": {
                            "passed": False,
                            "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Add explicit CI rule.", "required_changes": ["Specify CI rule."]}],
                        }
                    },
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    "llm_calls": 3,
                }
            return {
                "status": "pass",
                "blocking_reasons": [],
                "open_requirements": [],
                "items": {},
                "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                "llm_calls": 3,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_plan",
                "initial_ideas": 2,
                "enable_evolution": False,
                "max_local_stage_revisions": 1,
            },
            author_client=TwoCandidateAuthor(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"review": rank2_passes_review},
        )
        branch = {
            "branch_id": "br-s3-ru",
            "artifact_id": "research-idea-s3-ru",
            "kind": "idea",
            "fork_reason": "initial",
            "lineage_id": "br-s3-ru",
        }
        res = asyncio.run(eng._default_stage_3(eng, {
            "contract": contract,
            "branch": branch,
            "checkpoint": None,
            "contradictions": [],
            "admitted_evidence_ids": [ev1],
            "execution_context": exec_ctx,
        }))
        assert res["review"]["status"] == "pass"
        assert res["version"]["payload"]["title"].startswith("Beta Grounded Architecture")
        summary = res["score_metrics"]["ideation_summary"]
        assert summary["selected_rank"] == 2
        assert any(c["rank"] == 2 and c["selected"] is True for c in summary["candidates"])
        assert any(c["rank"] == 1 and c["selected"] is False for c in summary["candidates"])
        assert summary["matches"]
        for m in summary["matches"]:
            assert m["a_title"] and m["b_title"]
            assert m["winner"] in {"A", "B", "tie"}
        assert sum(c["wins"] + c["losses"] + c["ties"] for c in summary["candidates"]) == 2 * len(summary["matches"])
        assert len(summary["candidate_attempts"]) == 2
        assert summary["candidate_attempts"][0]["outcome"] == "needs_revision"
        assert summary["candidate_attempts"][1]["outcome"] == "pass"
        assert seen_lessons and seen_lessons[0][0]["title"].startswith("Alpha")
    finally:
        db.close()


def test_tree_research_auto_backtracks_upstream_on_stage4_exhaustion(tmp_path, monkeypatch):
    """Tier 3: tree_research automatically forks upstream on Stage 4 scientific review exhaustion and delivers on branch #2."""
    ws, db = _setup_workspace(tmp_path / "tree_auto_bt_s4")
    try:
        contract, ev1 = _seed_stage0_2_data(db, ResearchService(db.conn))
        author = CountingAuthorClient(model_family="author-family")

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["auto-bt-s4"]),
                "admitted_evidence_ids": [ev1],
                "contradictions": [],
                "llm_calls": 2,
            }

        s3_calls: list[dict] = []
        s4_calls: list[str] = []

        async def s3_adapter(eng: TreePipelineEngine, ctx: dict):
            s3_calls.append(dict(ctx.get("world_state_summary") or {}))
            idx = len(s3_calls)
            branch = ctx["branch"]
            gap_id = f"gap-bt-{idx}"
            gap_data = {
                "gap_id": gap_id,
                "motif": "contradiction_or_open_question",
                "claim": f"Gap claim for branch {idx}.",
                "evidence_ids": [ev1],
                "mechanism_ids": [],
                "conditions": [],
                "reason": "Seed gap for backtrack test",
                "rq_ids": ["rq-1"],
                "status": "proposed",
                "created_at": now(),
            }
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (f"material:gap:{gap_id}", digest(gap_data), "research_material", f"seed-{gap_id}", canonical({"material_kind": "gap", "material_id": gap_id, "data": gap_data}), now()),
                )
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=branch["artifact_id"],
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": f"Orthogonal Hypothesis Branch {idx}",
                    "gap_id": gap_id,
                    "operator": "novel_mechanism" if idx == 1 else "structural_decomposition",
                    "mechanism": (
                        "Branch 1 uses single-stage heuristic pruning."
                        if idx == 1
                        else "Branch 2 uses spectral low-rank projection with provable variance bounds."
                    ),
                    "prediction": f"Branch {idx} improves accuracy by >= 3%.",
                    "falsifier": f"Branch {idx} falsified if gain < 3%.",
                    "evidence_ids": [ev1],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason=f"Stage 3 branch {idx}",
                admitted_evidence_ids=[ev1],
            )
            rev = await eng._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {
                "version": ver,
                "preflight": {"status": "pass"},
                "preflight_failed": False,
                "review": rev,
                "llm_calls": 2,
                "_novelty_checked": True,
            }

        async def s4_adapter(eng: TreePipelineEngine, ctx: dict):
            branch = ctx["branch"]
            idea = ctx["idea"]
            s4_calls.append(branch["branch_id"])
            is_first = len(s4_calls) == 1
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"research-method-{branch['branch_id']}",
                contract_version=contract["version_id"],
                dependencies=(idea["version_id"],),
                payload={
                    "title": f"Method for {branch['branch_id']}",
                    "steps": ["Step 1 grounded.", "Step 2 controlled baseline."],
                    "validation": ["Compare on matched compute budget."],
                    "required_evidence": [ev1],
                },
                exec_ctx=ctx["execution_context"],
                reason="Stage 4 test",
                admitted_evidence_ids=[ev1],
            )
            if is_first:
                # Exhausted with needs_revision and NO explicit upstream_change routing!
                return {
                    "version": ver,
                    "preflight": {"status": "pass"},
                    "preflight_failed": False,
                    "review": {
                        "bundle_id": "rrb-s4-exh-1",
                        "status": "needs_revision",
                        "blocking_reasons": ["consistency"],
                        "items": {
                            "consistency": {
                                "passed": False,
                                "votes": [{"reviewer_id": "r1", "verdict": "partial", "reason": "Pruning conflicts with memory bound.", "required_changes": ["Replace pruning with low-rank factorization."]}],
                            }
                        },
                        "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                    },
                    "llm_calls": 2,
                    "_novelty_checked": True,
                }
            rev = await eng._areview_version(ver, stage="stage_4", exec_ctx=ctx["execution_context"])
            return {
                "version": ver,
                "preflight": {"status": "pass"},
                "preflight_failed": False,
                "review": rev,
                "llm_calls": 2,
                "_novelty_checked": True,
            }

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_plan",
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "tree_research",
                    "completion_target": "proposal_reviewed",
                },
            },
            author_client=author,
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_0": s0, "stage_1_2": s12, "stage_3": s3_adapter, "stage_4": s4_adapter},
        )
        res = asyncio.run(eng.arun(idempotency_key="auto-bt-s4-run"))
        assert res["status"] == "proposal_reviewed"
        assert len(s3_calls) == 2
        assert len(s4_calls) == 2
        assert s4_calls[0] != s4_calls[1]
        # Branch #2's Stage 3 world_state_summary must carry the failed Stage 4 constraint!
        b2_constraints = s3_calls[1].get("failed_branch_constraints") or []
        assert any("stage_4 exhausted" in str(c.get("falsified_mechanism_or_constraint") or "") for c in b2_constraints)
        triggers = tree_store.list_reopen_triggers(db.conn, eng.execution_id, round_id=eng.round_id)
        assert len(triggers) == 1
        assert triggers[0]["trigger_kind"] == "review_finding"
        assert triggers[0]["target_kind"] == "idea"
    finally:
        db.close()

    # Negative check: linear_fast (max_backtrack_depth=0) MUST NOT auto-backtrack and must leave 0 reopen_triggers.
    ws2, db2 = _setup_workspace(tmp_path / "linear_fast_no_auto_bt")
    try:
        contract2, ev2 = _seed_stage0_2_data(db2, ResearchService(db2.conn))
        author2 = CountingAuthorClient(model_family="author-family")

        async def s0_lf(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract2, "llm_calls": 1}

        async def s12_lf(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["lf-no-bt"]),
                "admitted_evidence_ids": [ev2],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s4_fail_lf(eng: TreePipelineEngine, ctx: dict):
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"research-method-{ctx['branch']['branch_id']}",
                contract_version=contract2["version_id"],
                dependencies=(ctx["idea"]["version_id"],),
                payload={"title": "LF Method", "steps": ["S1"], "validation": ["V1"], "required_evidence": [ev2]},
                exec_ctx=ctx["execution_context"],
                reason="LF Stage 4 fail",
                admitted_evidence_ids=[ev2],
            )
            return {
                "version": ver,
                "preflight": {"status": "pass"},
                "preflight_failed": False,
                "review": {
                    "status": "needs_revision",
                    "blocking_reasons": ["consistency"],
                    "routing_summary": {"actions": [], "priority_action": None, "blockers": []},
                },
                "llm_calls": 2,
                "_novelty_checked": True,
            }

        eng2 = TreePipelineEngine(
            ws2,
            db=db2,
            mode="fake",
            config={
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "initial_ideas": 1,
                "enable_evolution": False,
                "research_tree": {
                    "protocol": PROTOCOL,
                    "execution_profile": "linear_fast",
                    "completion_target": "proposal_reviewed",
                },
            },
            author_client=author2,
            reviewers=_cross_family_reviewers(db2, []),
            stage_adapters={"stage_0": s0_lf, "stage_1_2": s12_lf, "stage_4": s4_fail_lf},
        )
        res2 = asyncio.run(eng2.arun(idempotency_key="lf-no-bt-run"))
        assert res2["status"] == "exhausted"
        assert res2["reason"] == "review_needs_revision"
        assert tree_store.list_reopen_triggers(db2.conn, eng2.execution_id, round_id=eng2.round_id) == []
    finally:
        db2.close()




