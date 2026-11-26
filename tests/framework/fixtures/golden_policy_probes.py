"""Self-contained synthetic Golden fixtures for policy budget & liveness tests.

These builders construct deterministic in-tmp_path SQLite databases and
observation dicts using the real ResearchService, RuntimeService, and
PolicyScienceService schemas, with zero dependency on external run directories.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from edara.framework.domain.live import FocusedResearchScope
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.db import Database, now
from edara.framework.p2.db import ensure_schema as ensure_p2
from edara.framework.policy import research_tree
from edara.framework.policy.db import ensure_schema as ensure_policy
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, ReviewRequest, VersionRequest
from edara.framework.research.policy import LIGHT_POLICY, META_KEY as REVIEW_POLICY_META_KEY
from edara.framework.research.reviews import run_bundle
from edara.framework.research.service import ResearchService


def budget_stage_observation() -> dict[str, Any]:
    """Build a deterministic observation exercising closing_reserve and atom_evidence_batch."""
    scope = FocusedResearchScope().model_dump(mode="json")
    targets = [
        {
            "atom_id": f"ev-atom-{idx:024d}",
            "atom_sha256": digest({"atom": idx}),
            "proposition": f"Synthetic proposition {idx} for atom evidence budget cap.",
            "limits": {"max_queries": 2, "max_results_per_query": 5},
        }
        for idx in (1, 2, 3)
    ]
    evidence = [
        {"evidence_id": item["atom_id"], "claim": item["proposition"]}
        for item in targets
    ]
    return {
        "offer_contract_version": "offer-input/v3",
        "observation_id": "obs-golden-budget-01",
        "scientific_snapshot_token": "snap-golden-budget-01",
        "research_scope": scope,
        "atom_evidence_limits": {
            "max_rounds": 2,
            "max_queries": 2,
            "max_reads": 2,
            "max_candidates": 3,
            "max_results_per_query": 5,
            "max_sections": 2,
            "max_atoms_per_section": 4,
            "max_statements_per_section": 4,
            "max_no_progress_rounds": 2,
        },
        "core_evidence_budget": {
            "stage": "idea",
            "search_allowed": {item["atom_id"]: True for item in targets},
            "usage": {},
        },
        "atom_evidence_targets": targets,
        "atom_evidence_needs": [],
        "evidence": evidence,
        "problems": [
            {"problem_id": "prob-golden-1", "family_id": "topic", "question": "Does X improve Y?"}
        ],
        "families": [],
        "mandate": {
            "active": True,
            "version_id": "mandate-golden-01",
            "allowed_actions": [
                "seek_evidence",
                "admit_evidence",
                "assess_evidence",
                "author_artifact",
                "inspect",
                "request_user_input",
            ],
            "allowed_artifact_kinds": ["idea", "method", "proposal"],
        },
        "research": {
            "topic_contract": {
                "version_id": "tc-golden-01",
                "payload": {
                    "topic": "Synthetic budget-stage verification topic",
                    "scope_rq_ids": ["rq-1"],
                    "questions": [{"rq_id": "rq-1", "question": "Does X improve Y?"}],
                },
            },
            "artifacts": [],
            "selection_revision": 0,
            "current_selection": None,
        },
        "budget": {
            "limit_microusd": 7_000_000,
            "available_microusd": 5_000_000,
            "remaining_microusd": 5_000_000,
        },
        "search_availability": {"available": True},
    }


def _seed_base_research(db_path: Path, *, review_policy: str = LIGHT_POLICY) -> tuple[Database, ResearchService, dict[str, Any], dict[str, Any]]:
    db = Database(db_path)
    ensure_p2(db)
    ensure_policy(db)
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    research = ResearchService(db.conn)
    research.initialize()
    db.meta_set(REVIEW_POLICY_META_KEY, review_policy)
    db.meta_set("author_review_routing", "author-review/v1")

    contract = research.register_contract(
        {
            "topic": "Synthetic policy liveness probe",
            "rq_ids": ["rq-1"],
            "research_questions": ["Can bounded portfolio routing remain live?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
        }
    )
    stamp = now()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("paper-g1", "Golden Probe Paper", "fixture", "sha-g1", "fixture", "fake", "parsed", stamp),
        )
        conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("sec-g1", "paper-g1", 1, "Results", "Observed bounded probe signal.", "sha-sec-g1", stamp),
        )
        for eid in ("ev-golden-1", "ev-golden-2"):
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    "paper-g1",
                    "sec-g1",
                    "atom",
                    f"Claim for {eid}.",
                    "{}",
                    "Observed bounded probe signal.",
                    "admitted",
                    "accepted",
                    stamp,
                ),
            )
        conn.execute(
            "INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("gap-g1", "missing_bridge", "Bridge gap", '["ev-golden-1"]', "[]", "[]", "Missing contrast", '["rq-1"]', stamp),
        )

    science = PolicyScienceService(db.conn)
    science.initialize()
    base_mandate = science.ensure_mandate(
        contract["version_id"],
        idea_portfolio={"protocol": "idea-portfolio/v1"},
    )
    with db.transaction():
        mandate = science._save_mandate(
            {
                **{
                    k: v
                    for k, v in base_mandate.items()
                    if k not in {"mandate_version", "version_id", "previous_version", "created_at"}
                },
                "allowed_actions": [
                    "inspect",
                    "request_user_input",
                    "seek_evidence",
                    "admit_evidence",
                    "assess_evidence",
                    "author_artifact",
                    "review_version",
                    "review_portfolio",
                    "select_candidate",
                    "focus_candidate",
                    "conclude",
                ],
                "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
                "target_stage": "experiment_plan",
            },
            base_mandate["mandate_version"],
        )
    return db, research, contract, mandate


def _create_idea(
    research: ResearchService,
    contract: dict[str, Any],
    *,
    artifact_id: str,
    title: str,
    mechanism: str,
    key: str,
) -> dict[str, Any]:
    return research.create_version(
        VersionRequest(
            artifact_id=artifact_id,
            kind="idea",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            idempotency_key=key,
            reason=f"Create {artifact_id}",
            execution_context=ExecutionContext(source="test", actor="author"),
            payload={
                "title": title,
                "gap_id": "gap-g1",
                "operator": "measurement",
                "mechanism": f"Measure bounded mechanism ({mechanism}) across conditions.",
                "prediction": f"Prediction for {artifact_id}.",
                "falsifier": f"Falsifier for {artifact_id}.",
                "evidence_ids": ["ev-golden-1", "ev-golden-2"],
                "mechanism_ids": [],
                "rq_ids": ["rq-1"],
            },
        )
    )


def _review_idea(db: Database, research: ResearchService, version: dict[str, Any], *, verdict: str, key: str) -> None:
    reviewers = fake_reviewers(db, overrides={"verdict": verdict})
    policy = research.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers[:1]])
    bundle = research.prepare_review(
        ReviewRequest(
            version_id=version["version_id"],
            expected_head=version["version_id"],
            expected_topic_contract_version=version["topic_contract_version"],
            idempotency_key=key,
            mode="fake",
            execution_context=ExecutionContext(source="test", actor="operator"),
        ),
        policy,
    )
    run_bundle(db, bundle["bundle_id"], reviewers[:1])


def _artifact_entry(research: ResearchService, version: dict[str, Any]) -> dict[str, Any]:
    elig = research.eligibility(version["version_id"])
    return {
        "version_id": version["version_id"],
        "artifact_id": version["artifact_id"],
        "kind": version["kind"],
        "payload": version["payload"],
        "dependencies": version.get("dependencies") or [],
        "eligibility": elig,
    }


def _portfolio_observation(
    *,
    contract: dict[str, Any],
    mandate: dict[str, Any],
    artifacts: list[dict[str, Any]],
    portfolio: dict[str, Any],
    tree: dict[str, Any] | None = None,
    problems: list[dict[str, Any]] | None = None,
    families: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    obs: dict[str, Any] = {
        "offer_contract_version": "offer-input/v3",
        "observation_id": "obs-golden-portfolio",
        "scientific_snapshot_token": "snap-golden-portfolio",
        "review_policy_version": LIGHT_POLICY,
        "mandate": {
            "active": True,
            "version_id": mandate["mandate_version"],
            "mandate_version": mandate["mandate_version"],
            "allowed_actions": [
                "inspect",
                "request_user_input",
                "seek_evidence",
                "admit_evidence",
                "assess_evidence",
                "author_artifact",
                "review_version",
                "review_portfolio",
                "select_candidate",
                "focus_candidate",
                "conclude",
            ],
            "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
        },
        "research": {
            "topic_contract": {
                "version_id": contract["version_id"],
                "payload": contract["payload"],
            },
            "artifacts": artifacts,
            "selection_revision": 0,
            "current_selection": None,
        },
        "idea_portfolio": portfolio,
        "evidence": [
            {"evidence_id": "ev-golden-1", "claim": "Claim for ev-golden-1."},
            {"evidence_id": "ev-golden-2", "claim": "Claim for ev-golden-2."},
        ],
        "problems": problems or [{"problem_id": "prob-topic-1", "family_id": "topic", "question": "Topic question"}],
        "families": families or [],
        "budget": {
            "limit_microusd": 5_000_000,
            "available_microusd": 3_000_000,
            "remaining_microusd": 3_000_000,
        },
        "search_availability": {"available": True},
    }
    if tree is not None:
        obs["research_tree"] = tree
    if extra:
        obs.update(extra)
    return obs


def build_synthetic_r7_db(db_path: Path) -> Path:
    """Create a self-contained synthetic r7 database in db_path."""
    db, research, contract, mandate = _seed_base_research(db_path)
    try:
        v1 = _create_idea(research, contract, artifact_id="idea-r7-1", title="Direction 1", mechanism="Mech 1", key="r7-i1")
        v2 = _create_idea(research, contract, artifact_id="idea-r7-2", title="Direction 2", mechanism="Mech 2", key="r7-i2")
        v3 = _create_idea(research, contract, artifact_id="idea-r7-3", title="Direction 3", mechanism="Mech 3", key="r7-i3")
        _review_idea(db, research, v1, verdict="accepted", key="r7-rev-1")
        _review_idea(db, research, v2, verdict="accepted", key="r7-rev-2")
        _review_idea(db, research, v3, verdict="rejected", key="r7-rev-3")

        runtime = RuntimeService(db.conn)
        config = {
            "mode": "fake",
            "authorization_scope": "research_plan",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "plan_reviewed"},
        }
        execution = runtime.submit(
            {"kind": "policy", "topic_contract_version": contract["version_id"]},
            idempotency_key="r7-exec-1",
            source="test",
            actor="tester",
            budget_microusd=1_000_000,
            config=config,
        )
        exec_id = execution["execution_id"]
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,config_json,execution_id,status,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("prun-r7", str(db_path.parent), "fake", "fake", None, 40, 1_000_000, digest(config), canonical(config), exec_id, "running", now()),
            )

        research_tree.configure(db.conn, config, execution_id=exec_id)
        for ver in (v2, v3, v1):
            research_tree.register_version(db.conn, ver, fork=True)

        tree_view = research_tree.view(db.conn)
        tree_obs = {
            **tree_view,
            "active_version_ids": [v1["version_id"], v2["version_id"], v3["version_id"]],
        }
        a1 = _artifact_entry(research, v1)
        a2 = _artifact_entry(research, v2)
        a3 = _artifact_entry(research, v3)
        a1_unreviewed = {**a1, "eligibility": {"qualification": "undetermined", "review_completed": False}}
        a2_unreviewed = {**a2, "eligibility": {"qualification": "undetermined", "review_completed": False}}
        artifacts = [a1, a2, a3]

        obs_16 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=[a1_unreviewed, a2, a3],
            tree=tree_obs,
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": False, "qualification": "undetermined"},
                    {"version_id": v2["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v3["version_id"], "review_completed": True, "qualification": "eligible"},
                ],
                "repairs_remaining": [],
            },
        )
        obs_17 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=[a1, a2_unreviewed, a3],
            tree=tree_obs,
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v2["version_id"], "review_completed": False, "qualification": "undetermined"},
                    {"version_id": v3["version_id"], "review_completed": True, "qualification": "eligible"},
                ],
                "repairs_remaining": [],
            },
        )
        obs_19 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=artifacts,
            tree=tree_obs,
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v2["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v3["version_id"], "review_completed": True, "qualification": "ineligible"},
                ],
                "repairs_remaining": [v3["version_id"]],
            },
        )
        candidate_ids = [v1["version_id"], v2["version_id"], v3["version_id"]]
        obs_23 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=artifacts,
            tree=tree_obs,
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v2["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v3["version_id"], "review_completed": True, "qualification": "ineligible"},
                ],
                "repairs_remaining": [],
                "review_ready": True,
                "review_candidate_ids": candidate_ids,
                "portfolio_id": None,
            },
        )
        decision_23 = {
            "action": "review_portfolio",
            "parent_versions": candidate_ids,
            "parameters": {"candidate_version_ids": candidate_ids},
            "reason": "Compare frozen candidates",
        }
        steps = [
            (16, "review_version", "{}", obs_16),
            (17, "review_version", "{}", obs_17),
            (19, "author_artifact", "{}", obs_19),
            (23, "review_portfolio", canonical(decision_23), obs_23),
        ]
        with db.transaction() as conn:
            for step_num, act, dec_json, obs in steps:
                conn.execute(
                    "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,observation_json,action,decision_json,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"step-r7-{step_num}",
                        "prun-r7",
                        step_num,
                        f"k-r7-{step_num}",
                        1,
                        digest(obs),
                        canonical(obs),
                        act,
                        dec_json,
                        "done",
                        now(),
                    ),
                )
        return db_path
    finally:
        db.close()


def build_synthetic_r12_db(db_path: Path) -> Path:
    """Create a self-contained synthetic r12 database in db_path."""
    db, research, contract, mandate = _seed_base_research(db_path)
    try:
        v1 = _create_idea(research, contract, artifact_id="idea-r12-1", title="Candidate A", mechanism="Mech A", key="r12-i1")
        v2 = _create_idea(research, contract, artifact_id="idea-r12-2", title="Candidate B", mechanism="Mech B", key="r12-i2")
        v3 = _create_idea(research, contract, artifact_id="idea-r12-3", title="Candidate C", mechanism="Mech C", key="r12-i3")

        runtime = RuntimeService(db.conn)
        config = {
            "mode": "fake",
            "authorization_scope": "research_plan",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "plan_reviewed"},
        }
        execution = runtime.submit(
            {"kind": "policy", "topic_contract_version": contract["version_id"]},
            idempotency_key="r12-exec-1",
            source="test",
            actor="tester",
            budget_microusd=1_000_000,
            config=config,
        )
        exec_id = execution["execution_id"]
        research_tree.configure(db.conn, config, execution_id=exec_id)
        for ver in (v2, v3, v1):
            research_tree.register_version(db.conn, ver, fork=True)

        fam1 = "fam-r12-1"
        fam2 = "fam-r12-2"
        fam3 = "fam-r12-3"
        foreign_problem = "problem-7ec8868397810597ff645dd6f5109764e7ca6968735b4180fcefccc3854dc9cf"
        local_problem = "problem-local-r12-fam1"
        topic_problem = "problem-topic-r12"
        stamp = now()
        with db.transaction() as conn:
            for fid, vid in ((fam1, v1["version_id"]), (fam2, v2["version_id"]), (fam3, v3["version_id"])):
                conn.execute(
                    "INSERT INTO policy_science_families(family_id,origin_version_id,fingerprint,created_at) VALUES(?,?,?,?)",
                    (fid, vid, digest({"family_id": fid, "origin_version_id": vid}), stamp),
                )
                conn.execute(
                    "INSERT INTO policy_science_family_bindings(version_id,family_id,origin_version_id,reason,created_at) VALUES(?,?,?,?,?)",
                    (vid, fid, vid, "initial_candidate", stamp),
                )
            for pid, fid in ((topic_problem, "topic"), (local_problem, fam1), (foreign_problem, fam2)):
                conn.execute(
                    "INSERT INTO policy_science_problems(problem_id,family_id,fingerprint,data_json,created_at) VALUES(?,?,?,?,?)",
                    (pid, fid, digest({"problem": pid}), canonical({"problem_id": pid, "family_id": fid}), stamp),
                )

        artifacts = [_artifact_entry(research, v) for v in (v1, v2, v3)]
        problems = [
            {"problem_id": topic_problem, "family_id": "topic", "question": "Topic problem"},
            {"problem_id": local_problem, "family_id": fam1, "question": "Family 1 problem"},
            {"problem_id": foreign_problem, "family_id": fam2, "question": "Foreign family 2 problem"},
        ]
        families = [
            {"family_id": fam1, "version_ids": [v1["version_id"]]},
            {"family_id": fam2, "version_ids": [v2["version_id"]]},
            {"family_id": fam3, "version_ids": [v3["version_id"]]},
        ]
        obs_25 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=artifacts,
            problems=problems,
            families=families,
            tree=research_tree.view(db.conn),
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": True, "qualification": "ineligible"},
                    {"version_id": v2["version_id"], "review_completed": True, "qualification": "eligible"},
                    {"version_id": v3["version_id"], "review_completed": True, "qualification": "eligible"},
                ],
                "repairs_remaining": [v1["version_id"]],
            },
        )
        decision_25 = {
            "action": "author_artifact",
            "artifact_kind": "idea",
            "target_version": v1["version_id"],
            "expected_head": v1["version_id"],
            "family_id": fam1,
            "mandate_version": mandate["mandate_version"],
            "contract_version": contract["version_id"],
            "review_policy_version": LIGHT_POLICY,
            "problem_ids": [local_problem, foreign_problem],
            "proposed_change": "Refine mechanism with bounded evidence.",
            "strategy": {"kind": "author_artifact", "mechanism": "Refined contrast"},
            "reason": "Bounded author revision on candidate 1",
        }
        job_id = "job-r12-step25"
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    job_id,
                    "topic",
                    "policy_author_idea",
                    "policy_actions",
                    "paused",
                    canonical({"step_id": "step-r12-25", "decision": decision_25}),
                    stamp,
                ),
            )
            runtime.bind_job(job_id, exec_id)
            conn.execute(
                "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,config_json,execution_id,status,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("prun-r12", str(db_path.parent), "fake", "fake", None, 40, 1_000_000, digest(config), canonical(config), exec_id, "running", stamp),
            )
            conn.execute(
                "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,observation_json,action,decision_json,action_job_id,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "step-r12-25",
                    "prun-r12",
                    25,
                    "k-r12-25",
                    1,
                    digest(obs_25),
                    canonical(obs_25),
                    "author_artifact",
                    canonical(decision_25),
                    job_id,
                    "done",
                    stamp,
                ),
            )
        return db_path
    finally:
        db.close()


def build_synthetic_r14_db(db_path: Path) -> Path:
    """Create a synthetic r14 database where step 3 locks the menu to atom_evidence_batch."""
    db, research, contract, mandate = _seed_base_research(db_path)
    try:
        v1 = _create_idea(research, contract, artifact_id="idea-r14-1", title="Idea R14", mechanism="Mech R14", key="r14-i1")
        runtime = RuntimeService(db.conn)
        config = {
            "mode": "fake",
            "authorization_scope": "research_plan",
            "author_review_routing": "author-review/v1",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "plan_reviewed"},
        }
        execution = runtime.submit(
            {"kind": "policy", "topic_contract_version": contract["version_id"]},
            idempotency_key="r14-exec-1",
            source="test",
            actor="tester",
            budget_microusd=1_000_000,
            config=config,
        )
        exec_id = execution["execution_id"]
        research_tree.configure(db.conn, config, execution_id=exec_id)
        research_tree.register_version(db.conn, v1, fork=True)

        a1 = _artifact_entry(research, v1)
        a1["eligibility"] = {
            **a1["eligibility"],
            "blocking_reasons": [{"code": "atom_search_required", "message": "Mandatory atom search pending"}],
        }
        obs_3 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=[a1],
            tree=research_tree.view(db.conn),
            portfolio={
                "protocol": "idea-portfolio/v1",
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": False, "qualification": "undetermined"},
                ],
                "repairs_remaining": [],
            },
            extra={
                "research_scope": FocusedResearchScope().model_dump(mode="json"),
                "atom_evidence_limits": {
                    "max_rounds": 2,
                    "max_queries": 2,
                    "max_reads": 2,
                    "max_candidates": 3,
                    "max_results_per_query": 5,
                    "max_sections": 2,
                    "max_atoms_per_section": 4,
                    "max_statements_per_section": 4,
                    "max_no_progress_rounds": 2,
                },
                "core_evidence_budget": {
                    "stage": "idea",
                    "search_allowed": {"ev-golden-1": True},
                    "usage": {},
                },
                "atom_evidence_targets": [
                    {
                        "atom_id": "ev-golden-1",
                        "atom_sha256": digest({"atom": 1}),
                        "proposition": "Claim for ev-golden-1.",
                        "limits": {"max_queries": 2, "max_results_per_query": 5},
                    }
                ],
                "atom_evidence_needs": [],
                "search_obligations": {
                    "protocol": "idea-first-evidence/v3",
                    "topic_search": {"status": "completed", "completed": True},
                    "atoms": {"targets": [{"atom_id": "ev-golden-1", "completed": False}]},
                },
            },
        )
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,config_json,execution_id,status,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("prun-r14", str(db_path.parent), "fake", "fake", None, 40, 1_000_000, digest(config), canonical(config), exec_id, "running", stamp),
            )
            conn.execute(
                "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,observation_json,action,decision_json,result_json,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "step-r14-3",
                    "prun-r14",
                    3,
                    "k-r14-3",
                    1,
                    digest(obs_3),
                    canonical(obs_3),
                    "author_artifact",
                    canonical({"action": "author_artifact", "artifact_kind": "idea"}),
                    canonical({"version_id": v1["version_id"]}),
                    "done",
                    stamp,
                ),
            )
        return db_path
    finally:
        db.close()


def build_synthetic_r16_db(db_path: Path) -> Path:
    """Create a synthetic r16 database where step 23 has one eligible portfolio candidate."""
    db, research, contract, mandate = _seed_base_research(db_path)
    try:
        v1 = _create_idea(research, contract, artifact_id="idea-r16-1", title="Single Candidate", mechanism="Mech S1", key="r16-i1")
        _review_idea(db, research, v1, verdict="accepted", key="r16-rev-1")

        runtime = RuntimeService(db.conn)
        config = {
            "mode": "fake",
            "authorization_scope": "research_plan",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "plan_reviewed"},
        }
        execution = runtime.submit(
            {"kind": "policy", "topic_contract_version": contract["version_id"]},
            idempotency_key="r16-exec-1",
            source="test",
            actor="tester",
            budget_microusd=1_000_000,
            config=config,
        )
        research_tree.configure(db.conn, config, execution_id=execution["execution_id"])
        research_tree.register_version(db.conn, v1, fork=True)

        obs_23 = _portfolio_observation(
            contract=contract,
            mandate=mandate,
            artifacts=[_artifact_entry(research, v1)],
            tree=research_tree.view(db.conn),
            portfolio={
                "protocol": "idea-portfolio/v1",
                "direction_target": 1,
                "candidates": [
                    {"version_id": v1["version_id"], "review_completed": True, "qualification": "eligible"},
                ],
                "repairs_remaining": [],
                "review_ready": True,
                "review_candidate_ids": [v1["version_id"]],
                "portfolio_id": None,
            },
        )
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,config_json,execution_id,status,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("prun-r16", str(db_path.parent), "fake", "fake", None, 40, 1_000_000, digest(config), canonical(config), execution["execution_id"], "running", stamp),
            )
            conn.execute(
                "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,observation_json,action,decision_json,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "step-r16-23",
                    "prun-r16",
                    23,
                    "k-r16-23",
                    1,
                    digest(obs_23),
                    canonical(obs_23),
                    "review_portfolio",
                    "{}",
                    "done",
                    stamp,
                ),
            )
        return db_path
    finally:
        db.close()
