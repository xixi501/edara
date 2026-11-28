"""One-command E-DARA v2.2 onboarding launcher (offline smoke, Workbench, or CLI closed-loop run).

Zero plaintext secrets are ever written to disk or ProfileStore; models reference API
keys strictly by environment variable name (`credential_env`).

Subcommands:
  1. offline-smoke  Zero-cost fake-mode Stage 0->5b + verify-ledger + downstream-export check.
  2. workbench      Seed verified 4-tier profile from JSON template, mount optional demo workspace,
                    and start the writable E-DARA Workbench (edara-ui).
  3. run            Bootstrap and run a single live closed-loop topic end-to-end from CLI, then
                    run verify-ledger --full and export downstream_handoff_v2.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from edara.framework.domain.live import ModelProfile  # noqa: E402
from edara.framework.experiments.downstream_handoff import export_handoff  # noqa: E402
from edara.framework.p1a.client import FakeModelClient, heuristic_fake_atomizer, heuristic_fake_linker  # noqa: E402
from edara.framework.p1a.runner import SliceRunner  # noqa: E402
from edara.framework.policy import verify_ledger  # noqa: E402
from edara.framework.policy.bootstrap import bootstrap  # noqa: E402
from edara.framework.policy.runtime import build_reviewers, build_tree_engine, freeze_runtime_config, load_profile  # noqa: E402
from edara.framework.research.policy import LEGACY_POLICY  # noqa: E402
from edara.framework.ui import cli as ui_cli  # noqa: E402
from edara.framework.ui.human_dossier import dossier_cache_dir, translation_cache_root  # noqa: E402
from edara.framework.ui.profiles import ProfileStore  # noqa: E402

DEFAULT_TEMPLATE = REPO_ROOT / "tools" / "live_config_template.json"


def load_live_template(path: Path) -> dict[str, Any]:
    """Load a live config template JSON, stripping editorial _guide metadata."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Live config template must be a JSON object: {path}")
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def load_parser_config(path: Path | None) -> dict[str, Any] | None:
    """Load flat or wrapped {'parser_config': {...}} JSON file."""
    if path is None:
        return None
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("parser_config"), dict):
        return dict(raw["parser_config"])
    if isinstance(raw, dict):
        return dict(raw)
    raise ValueError(f"Invalid parser config JSON: {path}")


def build_runtime_config(
    template: dict[str, Any],
    *,
    parser_config: dict[str, Any] | None = None,
    budget_microusd: int | None = None,
    execution_profile: str | None = None,
) -> dict[str, Any]:
    """Build a freeze_runtime_config()-compatible dict from live_config_template.json."""
    models = template.get("models") or {}
    for req in ("author_reasoning", "fast_extract", "review_panel", "arbiter"):
        if req not in models or not models[req]:
            raise ValueError(f"Missing required models.{req} section in live config template")

    # Validate every ModelProfile strictly up front
    author = ModelProfile.model_validate(models["author_reasoning"]).model_dump(mode="json")
    fast_extract = ModelProfile.model_validate(models["fast_extract"]).model_dump(mode="json")
    arbiter = ModelProfile.model_validate(models["arbiter"]).model_dump(mode="json")
    verifier = (
        ModelProfile.model_validate(models["verifier"]).model_dump(mode="json")
        if models.get("verifier")
        else arbiter
    )
    review_panel = [ModelProfile.model_validate(m).model_dump(mode="json") for m in models["review_panel"]]
    standby_panel = [
        ModelProfile.model_validate(m).model_dump(mode="json")
        for m in (models.get("standby_review_panel") or ())
    ]

    exec_prof = execution_profile or template.get("execution_profile") or "linear_fast"
    tree_cfg = dict(template.get("research_tree") or {})
    tree_cfg.setdefault("protocol", "tree-pipeline/v2")
    tree_cfg["execution_profile"] = exec_prof
    tree_cfg.setdefault("completion_target", "plan_delivered")

    cfg: dict[str, Any] = {
        "mode": template.get("mode", "live"),
        "engine": template.get("engine", "tree"),
        "policy_protocol": template.get("policy_protocol", "tree-pipeline/v2"),
        "execution_profile": exec_prof,
        "authorization_scope": template.get("authorization_scope", "research_plan"),
        "budget_microusd": int(budget_microusd if budget_microusd is not None else template.get("budget_microusd", 1_500_000)),
        "min_papers": int(template.get("min_papers", 4)),
        "max_papers": int(template.get("max_papers", 6)),
        "max_sections": int(template.get("max_sections", 3)),
        "initial_ideas": int(template.get("initial_ideas", 3)),
        "max_local_stage_revisions": int(template.get("max_local_stage_revisions", 3)),
        "supplement_source": template.get("supplement_source", "arxiv,openalex,crossref,semantic_scholar"),
        "supplement_admission_mode": template.get("supplement_admission_mode", "live"),
        "author_reasoning": author,
        "fast_extract": fast_extract,
        "verifier_model_config": verifier,
        "review_panel": review_panel,
        "arbiter": arbiter,
        "review_panel_resilience": template.get("review_panel_resilience", "panel-resilience/v1"),
        "final_plan_review_required": bool(template.get("final_plan_review_required", True)),
        "plan_closeout_policy": template.get("plan_closeout_policy", "budget-reserve/v1"),
        "research_tree": tree_cfg,
    }
    if standby_panel:
        cfg["standby_review_panel"] = standby_panel
    if parser_config is not None:
        cfg["parser_config"] = parser_config
        cfg["p2_parser_config"] = parser_config
    # Verify invariants via freeze_runtime_config before touching any workspace
    freeze_runtime_config(cfg)
    return cfg


def required_credential_envs(template: dict[str, Any]) -> list[str]:
    models = template.get("models") or {}
    envs: set[str] = set()
    for key in ("author_reasoning", "fast_extract", "verifier", "arbiter"):
        spec = models.get(key)
        if isinstance(spec, dict) and spec.get("credential_env"):
            envs.add(str(spec["credential_env"]).strip())
    for key in ("review_panel", "standby_review_panel"):
        for spec in models.get(key) or ():
            if isinstance(spec, dict) and spec.get("credential_env"):
                envs.add(str(spec["credential_env"]).strip())
    return sorted(e for e in envs if e)


def seed_workbench_profile(data_root: Path, template: dict[str, Any]) -> str:
    """Register the 4-tier live execution profile into ProfileStore without storing any secret."""
    data_root.mkdir(parents=True, exist_ok=True)
    store = ProfileStore(data_root)
    profile_name = str(template.get("profile_name") or "edara-v22-verified-live")
    existing_exec = [e for e in store.list_executions() if e.get("profile_id") == profile_name]
    if existing_exec:
        return str(existing_exec[0]["version_id"])

    models = template["models"]
    all_specs: list[dict[str, Any]] = [
        models["author_reasoning"],
        models["fast_extract"],
        models["arbiter"],
        *list(models["review_panel"]),
        *list(models.get("standby_review_panel") or ()),
    ]
    existing_models = {m["profile_id"]: m["version_id"] for m in store.list_models()}
    ver_by_id: dict[str, str] = {}
    for spec in all_specs:
        validated = ModelProfile.model_validate(spec).model_dump(mode="json")
        pid = validated["profile_id"]
        if pid in ver_by_id:
            continue
        if pid in existing_models:
            ver_by_id[pid] = existing_models[pid]
        else:
            saved = store.save_model(pid, validated, expected_version=None, idempotency_key=f"quickstart-model:{pid}")
            ver_by_id[pid] = saved["version_id"]

    roles: dict[str, Any] = {
        "fast_extract": ver_by_id[models["fast_extract"]["profile_id"]],
        "author_reasoning": ver_by_id[models["author_reasoning"]["profile_id"]],
        "review_panel": [ver_by_id[m["profile_id"]] for m in models["review_panel"]],
        "arbiter": ver_by_id[models["arbiter"]["profile_id"]],
    }
    if models.get("standby_review_panel"):
        roles["standby_review_panel"] = [ver_by_id[m["profile_id"]] for m in models["standby_review_panel"]]

    exec_payload = {
        "mode": template.get("mode", "live"),
        "execution_profile": template.get("execution_profile", "linear_fast"),
        "authorization_scope": template.get("authorization_scope", "research_plan"),
        "final_plan_review_required": bool(template.get("final_plan_review_required", True)),
        "plan_closeout_policy": template.get("plan_closeout_policy", "budget-reserve/v1"),
        "review_panel_resilience": template.get("review_panel_resilience", "panel-resilience/v1"),
        "settings": {
            "supplement_source": template.get("supplement_source", "arxiv,openalex,crossref,semantic_scholar"),
            "min_papers": int(template.get("min_papers", 4)),
            "max_papers": int(template.get("max_papers", 6)),
        },
        "research_tree": dict(
            template.get("research_tree")
            or {
                "protocol": "tree-pipeline/v2",
                "execution_profile": template.get("execution_profile", "linear_fast"),
                "completion_target": "plan_delivered",
            }
        ),
        "roles": roles,
    }
    saved_exec = store.save_execution(
        profile_name,
        exec_payload,
        expected_version=None,
        idempotency_key=f"quickstart-exec:{profile_name}",
    )
    return str(saved_exec["version_id"])


def copy_demo_translation_cache(data_root: Path, demo_workspace: Path, cache_src: Path | None) -> int:
    """Copy pre-translated Human Dossier cache files into data_root without modifying demo_workspace."""
    if cache_src is None or not cache_src.is_dir():
        return 0
    cache_root = translation_cache_root(data_root)
    if cache_root is None:
        return 0
    dest_dir = dossier_cache_dir(demo_workspace, cache_root=cache_root)
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for jf in cache_src.rglob("human-dossier-*.json"):
        dst = dest_dir / jf.name
        if not dst.exists():
            shutil.copy2(jf, dst)
            copied += 1
    return copied


def run_offline_smoke(work_dir: Path) -> dict[str, Any]:
    """Run a zero-cost fake-mode Stage 0->5b closed loop + ledger verification + v2 handoff export."""
    root = Path(work_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    seed_dir = root / "seed_inputs"
    seed_dir.mkdir(parents=True, exist_ok=True)

    papers = [
        (
            "seed_01.md",
            "Adaptive Sparse Attention under Fixed Memory Budgets",
            "We evaluate uniform token eviction against entropy-gated sparse KV allocation on long-context reasoning benchmarks. "
            "Uniform truncation degrades recall by 14% at 32k context under equal VRAM, whereas hysteresis gating preserves recall.",
        ),
        (
            "seed_02.md",
            "Budget-Matched Verification Overhead in Reasoning Models",
            "Step-level verifier scoring improves math accuracy when compute is scaled adaptively, but naive uncalibrated scores "
            "waste up to 35% of inference FLOPs on already-solved prompts.",
        ),
    ]
    seed_files: list[Path] = []
    seed_titles: dict[str, str] = {}
    for fname, title, body in papers:
        p = seed_dir / fname
        p.write_text(f"# {title}\n\n## Abstract\n{body}\n", encoding="utf-8")
        seed_files.append(p)
        seed_titles[hashlib.sha256(p.read_bytes()).hexdigest()] = title

    class _OfflineStartupClient:
        def __init__(self, db: Any, payload: dict[str, Any]) -> None:
            self.db = db
            self._payload = payload

        def complete_json(self, _system: str, _user: str, *, job_id: str, kind: str, **_kwargs: Any) -> dict[str, Any]:
            return dict(self._payload)

    smoke_plan = {
        "topic": "Adaptive compute-optimal gating under matched GPU-hour budgets",
        "problem_scope": (
            "Design a controlled prospective study comparing adaptive sparse gating against uniform baselines "
            "under a fixed <=100 GPU-hour compute ceiling; no live GPU execution in this round."
        ),
        "problem_questions": [
            "Does adaptive gating improve long-context recall under matched GPU-hour budgets?",
            "Under what compute regime does gating outperform uniform eviction?",
        ],
        "validation_requirements": [
            "Any comparative claim requires matched compute baselines and quantitative falsifiers.",
        ],
        "optional_extensions": ["Additional context lengths are optional extended ablations."],
        "query_directions": [{"name": "adaptive gating", "queries": ["adaptive sparse KV gating"]}],
        "inclusion": ["Peer-reviewed or arXiv controlled empirical studies."],
        "exclusion": ["Do not claim unperformed experiments."],
        "min_papers": 2,
        "max_papers": 4,
    }
    smoke_audit = {"verdict": "approve", "reason": "Offline smoke scope and validation duties are cleanly separated."}

    start = bootstrap(
        root / "topics",
        smoke_plan["topic"],
        files=seed_files,
        mode="fake",
        planner_factory=lambda db, _budget: _OfflineStartupClient(db, smoke_plan),
        audit_factory=lambda db, _budget: _OfflineStartupClient(db, smoke_audit),
        budget_microusd=500_000,
        idempotency_key="quickstart-offline-smoke-v22",
        min_papers=2,
        max_papers=4,
        user_constraints=["Total compute budget <= 100 GPU-hours on 1x A100 80GB."],
        out_of_scope=["Executing live GPU training runs."],
        seed_document_titles=seed_titles,
        startup_contract_version="startup-contract/v2",
        scope_guidance_version=None,
        idea_portfolio=None,
        scope_audit_protocol=None,
        require_supplementary_search=False,
        evidence_search_policy=None,
    )
    if start.get("status") != "bootstrapped":
        raise RuntimeError(f"Offline smoke bootstrap failed: {start}")
    ws = Path(start["workspace"])
    for idx, (seed_path, (_fname, title, _body)) in enumerate(zip(seed_files, papers), 1):
        runner = SliceRunner(ws, paper_path=seed_path, title=title, client=None, mode="fake", budget_microusd=100_000)
        try:
            runner.client = FakeModelClient(
                runner.db,
                atomizer=heuristic_fake_atomizer,
                linker=heuristic_fake_linker,
            )
            runner.run()
        finally:
            runner.close()
    cfg = {
        "mode": "fake",
        "engine": "tree",
        "topic": start["topic"],
        "execution_profile": "linear_fast",
        "authorization_scope": "research_plan",
        "min_papers": 2,
        "max_papers": 4,
        "initial_ideas": 3,
        "budget_microusd": 500_000,
        "research_tree": {
            "protocol": "tree-pipeline/v2",
            "execution_profile": "linear_fast",
            "completion_target": "plan_delivered",
        },
    }
    class _OfflineSmokeAuthorClient:
        """Deterministic offline fixture author exercising full v2.2 Stage 3->5b contracts."""

        def __init__(self, fallback_ev_ids: list[str]) -> None:
            self._fallback_ev_ids = list(fallback_ev_ids)
            self._mechs = (
                "Entropy-calibrated hysteresis KV gating under matched VRAM budget",
                "Two-stage step-verifier marginal-value allocation controller",
                "Gradient-free quantile routing across sparse memory buckets",
            )

        async def acomplete_json(self, _system: str, user: str, *, job_id: str, kind: str, **_kwargs: Any) -> dict[str, Any]:
            return self.complete_json(_system, user, job_id=job_id, kind=kind)

        def complete_json(self, _system: str, user: str, *, job_id: str, kind: str, **_kwargs: Any) -> dict[str, Any]:
            payload = json.loads(user)
            if "evidence_items" in payload:
                evs = payload.get("evidence_items") or []
                if len(evs) >= 2:
                    return {
                        "contradictions": [
                            {
                                "claim_a_id": evs[0]["evidence_id"],
                                "claim_b_id": evs[1]["evidence_id"],
                                "conflict_summary": "Adaptive gating preserves recall while uniform eviction degrades.",
                                "condition_gap": "Matched VRAM ceiling under high-entropy prompts.",
                            }
                        ]
                    }
                return {"contradictions": []}
            if "orthogonal_directive" in payload:
                idx = int(payload.get("candidate_index", 0))
                raw_evs = payload.get("admitted_evidence") or payload.get("evidence") or payload.get("evidence_ids") or []
                evs = [
                    str(e.get("evidence_id") or e.get("id")) if isinstance(e, dict) else str(e)
                    for e in raw_evs
                    if (isinstance(e, dict) and (e.get("evidence_id") or e.get("id"))) or (isinstance(e, str) and e)
                ][:2] or self._fallback_ev_ids[:2]
                mech = self._mechs[idx % len(self._mechs)]
                return {
                    "gap_id": f"gap-smoke-{idx + 1}",
                    "title": f"Offline Smoke Idea {idx + 1}: {mech[:36]}",
                    "operator": "novel_mechanism",
                    "mechanism": mech,
                    "prediction": f"Raises long-context recall by >= 3.0% at matched GPU-hours (variant {idx + 1}).",
                    "falsifier": f"Refuted if paired recall delta < 1.0% across matched seeds (variant {idx + 1}).",
                    "evidence_ids": evs,
                    "mechanism_ids": [],
                    "rq_ids": ["rq-1"],
                    "experiment": None,
                }
            if "candidate_A" in payload and "candidate_B" in payload:
                return {
                    "winner": "A",
                    "rationale": "Stronger quantitative falsifier and matched-budget control.",
                    "contrast_basis": {
                        "covered_by_prior_work": "Uniform token eviction",
                        "new_prediction_or_test": "Matched-VRAM crossover evaluation",
                        "research_value": "Prevents high-entropy recall collapse",
                        "boundary": "Fixed <=100 GPU-hour compute ceiling",
                    },
                }
            if "elo_score" in payload and "candidate" in payload:
                cand = dict(payload["candidate"])
                cand["mechanism"] = str(cand.get("mechanism") or "Adaptive gating") + " with bounded hysteresis threshold"
                cand.setdefault("operator", "novel_mechanism")
                cand.setdefault("mechanism_ids", [])
                cand.setdefault("rq_ids", ["rq-1"])
                cand.setdefault("experiment", None)
                return cand
            if payload.get("stage") == "method":
                ev_ids = list(payload.get("evidence_ids") or ())[:2]
                cites = " ".join(f"({eid})" for eid in ev_ids)
                return {
                    "title": "Matched-Budget Adaptive Hysteresis Gating Method",
                    "steps": [
                        f"Evaluate uniform eviction baseline vs adaptive hysteresis gating under equal VRAM {cites}.",
                        "Include an uncalibrated raw-score control arm and measure paired recall across 3 seeds.",
                    ],
                    "validation": ["Paired recall delta with 95% bootstrap CI and matched GPU-hour parity."],
                    "risks": ["Threshold drift across prompt entropy distributions."],
                    "required_evidence": ev_ids,
                }
            if payload.get("stage") == "proposal":
                ev_ids = list(payload.get("evidence_ids") or ())[:2]
                cites = " ".join(f"({eid})" for eid in ev_ids)
                method = payload.get("method") or {}
                return {
                    "title": "Adaptive Compute-Optimal Gating Proposal",
                    "problem": payload.get("topic") or "Adaptive sparse gating",
                    "gap": f"Prior uniform eviction baselines degrade under high-entropy contexts {cites}.",
                    "idea": "Apply entropy-calibrated hysteresis gating under matched <=100 GPU-hour compute.",
                    "method": list(method.get("steps") or ["Compare uniform vs adaptive gating."]),
                    "validation": list(method.get("validation") or ["Paired recall delta with 95% CI."]),
                    "risks": list(method.get("risks") or ["Entropy threshold sensitivity."]),
                    "unknowns": ["Optimal hysteresis width on unseen prompt lengths."],
                    "rq_coverage": {rq: "addressed" for rq in (payload.get("scope_rq_ids") or ["rq-1"])},
                    "claims": [
                        {
                            "section": "method",
                            "text": f"Adaptive hysteresis gating improves recall at matched VRAM {cites}.",
                            "evidence_ids": ev_ids[:1],
                        }
                    ],
                }
            if payload.get("stage") == "experiment_plan":
                return {
                    "proposal_version_id": payload["proposal_version_id"],
                    "mandate_version": payload["mandate_version"],
                    "rq_ids": list(payload.get("rq_ids") or ["rq-1"]),
                    "purpose": "confirmatory",
                    "objective": "Prospectively test whether adaptive hysteresis gating outperforms uniform eviction within 100 GPU-hours.",
                    "hypothesis": "Adaptive hysteresis gating raises paired recall by >= 3.0% over uniform eviction at matched compute.",
                    "alternative_explanations": [
                        "Gain comes from raw score magnitude rather than calibrated hysteresis (isolated via uncalibrated_control)."
                    ],
                    "conditions": ["uniform_baseline", "adaptive_hysteresis", "uncalibrated_control", "ext_long_context"],
                    "falsification": "Refuted if paired recall delta <= 0.5% or 95% CI lower bound <= 0.",
                    "independent_unit": "prompt_item",
                    "sampling_plan": "n=200 paired prompts across 3 seeds on frozen test split.",
                    "sample_size_rationale": "Power >= 0.85 for 3.0% paired recall difference.",
                    "units": ["recall_at_k", "gpu_hours"],
                    "randomization": "stratified_by_prompt_length_and_seed",
                    "seeds": [0, 1, 2],
                    "protocol": [
                        {"node_id": "pilot-probe", "kind": "compute", "purpose": "Measure entropy-threshold stability on disjoint pilot split.", "dependencies": []},
                        {"node_id": "core-eval", "kind": "compute", "purpose": "Run primary 3-arm decisive test on frozen confirmatory split.", "dependencies": ["pilot-probe"]},
                        {"node_id": "ext-ablation", "kind": "compute", "purpose": "Optional long-context extension after core test passes.", "dependencies": ["core-eval"]},
                    ],
                    "data": [],
                    "analysis": {
                        "estimand": "paired_recall_difference",
                        "metrics": ["recall_at_k"],
                        "independent_unit": "prompt_item",
                        "aggregation": "mean",
                        "missing_rule": "error",
                        "exclusion_rules": [],
                        "uncertainty_method": "bootstrap",
                        "interpretation_rules": ["Support if paired delta >= 3.0% and lower 95% CI > 0."],
                        "tolerance": 1e-9,
                        "result_informed": False,
                        "exposed_result_ids": [],
                    },
                    "resource_requirements": {
                        "model_api": [],
                        "compute": [{"name": "a100-cluster", "minimum": {"gpu_hours": 80.0, "vram_gb": 80.0}}],
                        "access": [],
                    },
                    "stop_conditions": ["gpu_hours > 100", "pilot_kill_triggered"],
                    "decision_rules": ["Support if paired recall gain >= 3.0% and lower 95% CI > 0."],
                    "exposed_result_ids": [],
                    "result_informed": False,
                    "limitations": ["Single-architecture evaluation within 100 GPU-hour envelope."],
                    "validation_independence": "Frozen test split never used during pilot calibration.",
                    "dataset_split_id": "smoke-confirmatory-test-v1",
                    "pilot_probe": {
                        "uncertainty_target": "Whether entropy threshold exhibits non-trivial variance across prompt lengths.",
                        "voi_rationale": "Avoids committing 50 core GPU-hours if gate signal degenerates on pilot split.",
                        "pilot_split_id": "smoke-pilot-cal-disjoint-v1",
                        "pilot_gpu_hours": 10.0,
                        "budget_share_pct": 12.5,
                        "probe_protocol_node_ids": ["pilot-probe"],
                        "go_criterion": "Proceed to core confirmatory test when entropy-gate variance >= 0.05 and pilot recall gain >= 1.5%.",
                        "pivot_criterion": "Revise gating calibration if variance >= 0.02 and variance < 0.05 with pilot recall gain < 1.5%.",
                        "kill_criterion": "Abort and refute hypothesis if gate fails to separate strata (variance < 0.02) or causes negative recall loss <= -0.5%.",
                        "pivot_target_kind": "method",
                        "kill_target_kind": "idea",
                    },
                    "execution_tiers": {
                        "core_decisive_test": {
                            "condition_ids": ["uniform_baseline", "adaptive_hysteresis", "uncalibrated_control"],
                            "protocol_node_ids": ["core-eval"],
                            "gpu_hours": 45.0,
                            "objective_summary": "Lean 3-arm primary test falsifying/supporting calibrated hysteresis gating.",
                        },
                        "extended_ablations": {
                            "condition_ids": ["ext_long_context"],
                            "protocol_node_ids": ["ext-ablation"],
                            "gpu_hours": 25.0,
                            "trigger_condition": "Run only if core_decisive_test achieves paired recall gain >= 3.0%.",
                        },
                    },
                }
            raise ValueError(f"Unexpected offline smoke payload keys: {sorted(payload)}")

    eng = build_tree_engine(ws, cfg)
    db_ev_ids = [str(r["evidence_id"]) for r in eng.db.fetchall("SELECT evidence_id FROM evidence WHERE status='admitted' ORDER BY rowid")]
    eng.author_client = _OfflineSmokeAuthorClient(db_ev_ids)
    fake_reviewers, fake_arbiter = build_reviewers(eng.db, cfg, mode="fake", budget_microusd=500_000, policy_version=LEGACY_POLICY)
    eng.reviewers = list(fake_reviewers)
    eng.arbiter = fake_arbiter
    try:
        run_res = eng.run(idempotency_key="quickstart-offline-smoke-tree-v22")
    finally:
        eng.close()

    ledger = verify_ledger.verify_ledger(ws, full=True)
    handoff_path = ws / "deliverables_check" / "downstream_handoff_v2.json"
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    export_handoff(ws, handoff_path)
    handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
    return {
        "status": run_res.get("status"),
        "workspace": str(ws),
        "ledger_ok": bool(ledger.get("ok")),
        "ledger_issues": ledger.get("issues") or [],
        "handoff_schema": handoff.get("schema_version"),
        "handoff_path": str(handoff_path),
    }


def run_cli_live_topic(
    *,
    workspace_root: Path,
    topic: str,
    config_path: Path,
    parser_config_path: Path | None,
    seed_files: list[Path],
    budget_usd: float,
    execution_profile: str,
    constraints: list[str],
) -> dict[str, Any]:
    template = load_live_template(config_path)
    missing_env = [env for env in required_credential_envs(template) if not os.environ.get(env)]
    if missing_env:
        raise RuntimeError(f"Missing required API key environment variables: {missing_env}")
    os.environ.setdefault("EDARA_PARSER_SLOTS", "3")
    os.environ.setdefault("OPENALEX_MAILTO", "edara-research@example.org")
    os.environ.setdefault("CROSSREF_MAILTO", "edara-research@example.org")

    parser_cfg = load_parser_config(parser_config_path)
    cfg = build_runtime_config(
        template,
        parser_config=parser_cfg,
        budget_microusd=int(round(budget_usd * 1_000_000)),
        execution_profile=execution_profile,
    )
    root = Path(workspace_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    seed_titles = {
        hashlib.sha256(p.read_bytes()).hexdigest(): p.stem.replace("_", " ")
        for p in seed_files
        if p.is_file()
    }
    run_key = f"quickstart-live-{int(time.time())}"
    t0 = time.monotonic()
    start = bootstrap(
        root / "topics",
        topic,
        files=seed_files,
        mode="live",
        budget_microusd=cfg["budget_microusd"],
        idempotency_key=f"bootstrap:{run_key}",
        min_papers=cfg["min_papers"],
        max_papers=cfg["max_papers"],
        user_constraints=constraints or ["Deliver one concrete, falsifiable design with a matched baseline and quantitative falsifier."],
        out_of_scope=["Executing live experiments or claiming unperformed results."],
        seed_document_titles=seed_titles or None,
        startup_contract_version="startup-contract/v2",
        scope_guidance_version=None,
        idea_portfolio=None,
        scope_audit_protocol=None,
        require_supplementary_search=not bool(seed_files),
        evidence_search_policy=None,
        planner_profile=load_profile(cfg["author_reasoning"]),
        audit_profile=load_profile(cfg["verifier_model_config"]),
    )
    if start.get("status") != "bootstrapped":
        raise RuntimeError(f"Live bootstrap failed: {start}")
    ws = Path(start["workspace"])
    eng = build_tree_engine(ws, {**cfg, "topic": start["topic"]})
    try:
        res = eng.run(idempotency_key=f"tree:{run_key}")
    finally:
        eng.close()

    elapsed = round(time.monotonic() - t0, 1)
    ledger = verify_ledger.verify_ledger(ws, full=True)
    handoff_path = None
    if res.get("status") in {"plan_delivered", "plan_reviewed", "proposal_reviewed"}:
        hp = ws / "deliverables_check" / "downstream_handoff_v2.json"
        hp.parent.mkdir(parents=True, exist_ok=True)
        export_handoff(ws, hp)
        handoff_path = str(hp)
    return {
        "status": res.get("status"),
        "elapsed_sec": elapsed,
        "workspace": str(ws),
        "ledger_ok": bool(ledger.get("ok")),
        "ledger_issues": ledger.get("issues") or [],
        "handoff_path": handoff_path,
        "engine_result": res,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="E-DARA v2.2 quickstart launcher (offline-smoke / workbench / run).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_smoke = sub.add_parser("offline-smoke", help="Zero-cost fake-mode end-to-end verification")
    p_smoke.add_argument("--work-dir", type=Path, default=Path("./.edara_offline_smoke"))

    p_wb = sub.add_parser("workbench", help="Seed verified 4-tier profile and launch writable Workbench")
    p_wb.add_argument("--data-root", type=Path, default=Path("./workspaces"))
    p_wb.add_argument("--config", type=Path, default=DEFAULT_TEMPLATE)
    p_wb.add_argument("--parser-config", type=Path, default=None)
    p_wb.add_argument("--demo-workspace", type=Path, action="append", default=[])
    p_wb.add_argument("--demo-translation-cache", type=Path, default=None)
    p_wb.add_argument("--host", default="127.0.0.1")
    p_wb.add_argument("--port", type=int, default=8765)

    p_run = sub.add_parser("run", help="Run a single live closed-loop topic from CLI")
    p_run.add_argument("--workspace-root", type=Path, default=Path("./runs"))
    p_run.add_argument("--topic", required=True)
    p_run.add_argument("--config", type=Path, default=DEFAULT_TEMPLATE)
    p_run.add_argument("--parser-config", type=Path, default=None)
    p_run.add_argument("--seed-file", type=Path, action="append", default=[])
    p_run.add_argument("--budget-usd", type=float, default=1.50)
    p_run.add_argument("--execution-profile", default="linear_fast", choices=("linear_fast", "tree_research", "rsi_closed_loop"))
    p_run.add_argument("--constraint", action="append", default=[])

    args = ap.parse_args(argv)

    if args.cmd == "offline-smoke":
        out = run_offline_smoke(args.work_dir)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["status"] == "plan_delivered" and out["ledger_ok"] else 2

    if args.cmd == "workbench":
        os.environ.setdefault("EDARA_PARSER_SLOTS", "3")
        os.environ.setdefault("OPENALEX_MAILTO", "edara-research@example.org")
        os.environ.setdefault("CROSSREF_MAILTO", "edara-research@example.org")
        template = load_live_template(args.config)
        data_root = args.data_root.resolve()
        exec_ver = seed_workbench_profile(data_root, template)
        missing_env = [env for env in required_credential_envs(template) if not os.environ.get(env)]
        if missing_env:
            print(
                f"[quickstart] WARNING: API key env var(s) not set: {missing_env}. "
                "Workbench will start for read-only/demo browsing; set them before launching live topics.",
                file=sys.stderr,
            )
        ui_argv = ["--host", args.host, "--port", str(args.port), "--data-root", str(data_root)]
        if args.parser_config is not None:
            pcfg = load_parser_config(args.parser_config)
            norm_path = data_root / ".workbench" / "parser_config.json"
            norm_path.parent.mkdir(parents=True, exist_ok=True)
            norm_path.write_text(json.dumps(pcfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            ui_argv.extend(["--parser-config", str(norm_path), "--p2-parser-config", str(norm_path)])
        for ws in args.demo_workspace:
            ws_res = ws.resolve()
            copied = copy_demo_translation_cache(data_root, ws_res, args.demo_translation_cache)
            if copied:
                print(f"[quickstart] preloaded {copied} translation cache file(s) for {ws_res.name}", flush=True)
            ui_argv.extend(["--workspace", str(ws_res)])
        print(
            f"[quickstart] seeded profile={template.get('profile_name')} ({exec_ver[:14]}) "
            f"data_root={data_root} url=http://{args.host}:{args.port}",
            flush=True,
        )
        return ui_cli.main(ui_argv)

    if args.cmd == "run":
        out = run_cli_live_topic(
            workspace_root=args.workspace_root,
            topic=args.topic,
            config_path=args.config,
            parser_config_path=args.parser_config,
            seed_files=list(args.seed_file or []),
            budget_usd=args.budget_usd,
            execution_profile=args.execution_profile,
            constraints=list(args.constraint or []),
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["status"] == "plan_delivered" and out["ledger_ok"] else 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
