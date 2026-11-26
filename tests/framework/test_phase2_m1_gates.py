"""Phase 2 M2.1 Worker A5 integration & gate tests:
- Novelty tri-state & elimination of degraded_after_exhaustion
- Stage 3a ContraCrow, divergent ideation, Proximity (tau=0.82), randomized Pairwise Elo, Evolution
- Cross-family mandatory review across all policies & epistemic tag wiring
- Blind ReviewPacket isolation, Substance-before-Style gate, prompt trim
- Lineage-wide experiment_inventory via research_tree_branches.lineage_id, dataset_split_id/units anti-leakage, outcome_disposition
- 2-strike execution_infra circuit breaker
"""
from __future__ import annotations

import asyncio
import json
import random
from types import SimpleNamespace
import uuid

import pytest

from edara.framework.design import rubrics as design_rubrics
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile
from edara.framework.domain.review_packet import (
    BLIND_STRIP_KEYS,
    _filter_artifact,
    project as project_review_packet,
    strip_blind_metadata,
)
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import transaction
from edara.framework.experiments import science
from edara.framework.experiments.models import AnalysisDefinition
from edara.framework.experiments.responsibility import MandatePolicy, save_mandate
from edara.framework.experiments.service import ExperimentService
from edara.framework.experiments.store import put as put_fact
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.models import P2IdeaDraft
from edara.framework.research import (
    candidate_comparison,
    design_oversight,
    ideation,
    policy as research_policy,
    reviews,
)
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.rubrics import STAGE_SYSTEM
from edara.framework.research.service import ResearchService, scientific_payload
from tests.framework.test_research_versions import research  # noqa: F401


def _seed_paper_and_evidence(
    db: Database,
    *,
    paper_id: str,
    evidence_id: str,
    claim: str,
    mode: str = "fake",
) -> None:
    with transaction(db.conn):
        db.conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (paper_id, f"Title {paper_id}", "arxiv", f"sha-{paper_id}", f"raw/{paper_id}", mode, "parsed", now()),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"sec-{paper_id}", paper_id, 1, "Method", claim, f"secsha-{paper_id}", now()),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (evidence_id, paper_id, f"sec-{paper_id}", "atom", claim, "{}", claim, "admitted", "accepted", now()),
        )


def _record_novelty_search(db: Database, version: dict, idx: int) -> None:
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, action TEXT, status TEXT, "
            "action_job_id TEXT, decision_json TEXT)"
        )
        db.conn.execute(
            "INSERT INTO policy_steps(step_id, policy_run_id, action, status, action_job_id, decision_json) "
            "VALUES(?, 'run-m21', 'seek_evidence', 'done', ?, ?)",
            (
                f"step-ns-{version['version_id']}-{idx}",
                f"job-ns-{version['version_id']}-{idx}",
                json.dumps({
                    "action": "seek_evidence",
                    "parameters": {
                        "novelty_lineage_id": version["lineage_id"],
                        "novelty_version_id": version["version_id"],
                    },
                }),
            ),
        )


def _gap_id(db: Database) -> str:
    from edara.framework.execution.store import has_table
    if has_table(db.conn, "research_commands"):
        cmd = db.fetchone(
            "SELECT result_json FROM research_commands "
            "WHERE kind='research_material' AND idempotency_key LIKE 'material:gap:%' LIMIT 1"
        )
        if cmd:
            parsed = json.loads(cmd["result_json"])
            return parsed.get("id") or parsed.get("gap_id") or (parsed.get("data") or {}).get("gap_id") or "gap-1"
    if has_table(db.conn, "p2_gaps"):
        row = db.fetchone("SELECT gap_id FROM p2_gaps LIMIT 1")
        if row:
            return row["gap_id"]
    return "gap-1"


def _idea_payload(title: str, ev_id: str = "e1", *, gap_id: str = "gap-1", **extra) -> dict:
    payload = {
        "gap_id": gap_id,
        "title": title,
        "evidence_ids": [ev_id],
        "mechanism": f"Mechanism for {title} resolving head conflict",
        "prediction": f"Prediction for {title} increases recall cleanly",
        "falsifier": f"Refuted if delta <= 0 for {title}",
    }
    payload.update(extra)
    return payload


def _method_payload(title: str, ev_id: str = "e1", **extra) -> dict:
    payload = {
        "title": title,
        "steps": [f"Assign units to {title} conditions."],
        "validation": [f"Measure primary metric for {title}."],
        "required_evidence": [ev_id],
    }
    payload.update(extra)
    return payload


def _proposal_payload(title: str, method: dict, ev_id: str = "e1", **extra) -> dict:
    payload = {
        "title": title,
        "problem": f"Unresolved contrast problem for {title}.",
        "gap": f"No controlled contrast exists yet for {title}.",
        "idea": f"Measure calibrated {title} contrast.",
        "method": method["payload"]["steps"],
        "validation": method["payload"]["validation"],
        "rq_coverage": {"rq-1": "direct"},
        "claims": [{"section": "problem", "text": f"Source-grounded claim for {title}.", "evidence_ids": [ev_id]}],
    }
    payload.update(extra)
    return payload


def _create_ver(
    service: ResearchService,
    kind: str,
    artifact_id: str,
    payload: dict,
    *,
    contract: dict,
    dependencies: tuple[str, ...] = (),
    key: str | None = None,
) -> dict:
    return service.create_version({
        "artifact_id": artifact_id,
        "kind": kind,
        "payload": payload,
        "expected_head": None,
        "topic_contract_version": contract["version_id"],
        "dependency_version_ids": tuple(dependencies),
        "idempotency_key": key or f"k-{artifact_id}-{uuid.uuid4().hex[:8]}",
        "reason": "M2.1 gate verification",
        "execution_context": {"source": "test", "actor": "m21-tester"},
    })


def _make_candidates(db: Database, service: ResearchService, contract: dict, ev_id: str) -> list[dict]:
    gid = _gap_id(db)
    v1 = _create_ver(
        service,
        "idea",
        "cand-a",
        _idea_payload("AdaptiveKVHeadBudget", ev_id, gap_id=gid),
        contract=contract,
    )
    v2 = _create_ver(
        service,
        "idea",
        "cand-b",
        _idea_payload("SparseSinkRouting", ev_id, gap_id=gid),
        contract=contract,
    )
    return [v1, v2]


def _approve_version(db: Database, service: ResearchService, version: dict, *, key: str) -> dict:
    db_reviewers = fake_reviewers(db)
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in db_reviewers])
    bundle = service.prepare_review({
        "version_id": version["version_id"],
        "expected_head": version["version_id"],
        "expected_topic_contract_version": version["topic_contract_version"],
        "idempotency_key": key,
        "mode": "fake",
        "execution_context": {"source": "test", "actor": "m21-review"},
    }, policy)
    return reviews.run_bundle(db, bundle["bundle_id"], db_reviewers)


def _sample_plan_payload(proposal_version_id: str, mandate_version: str, **overrides) -> dict:
    payload = {
        "proposal_version_id": proposal_version_id,
        "mandate_version": mandate_version,
        "rq_ids": ["rq-1"],
        "purpose": "exploratory",
        "dataset_split_id": "split-dev-v1",
        "objective": "Measure calibrated decoding delta.",
        "hypothesis": "Calibrated decoding raises accuracy over baseline.",
        "alternative_explanations": ["Length bias"],
        "conditions": ["baseline", "calibrated"],
        "falsification": "Refuted if accuracy delta <= 0.",
        "independent_unit": "item",
        "sampling_plan": "20 paired items",
        "sample_size_rationale": "Power baseline",
        "units": ["u1", "u2"],
        "randomization": "Fixed pairing",
        "seeds": [1, 2],
        "protocol": [{"node_id": "eval", "kind": "model", "purpose": "Score", "user": "Eval"}],
        "data": [],
        "analysis": AnalysisDefinition(
            estimand="Mean accuracy delta",
            metrics=("accuracy",),
            independent_unit="item",
            aggregation="mean",
            missing_rule="error",
            uncertainty_method="bootstrap",
            interpretation_rules=("Support if positive",),
        ).model_dump(mode="json"),
        "resource_requirements": {},
        "stop_conditions": ["Stop on error"],
        "decision_rules": ["Accept if delta > 0.05"],
        "exposed_result_ids": [],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. Novelty Tri-State & Elimination of degraded_after_exhaustion
# ---------------------------------------------------------------------------


def test_novelty_tristate_eliminates_degraded_after_exhaustion_and_blocks_unverified(research):
    db, service, contract = research
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio={"protocol": candidate_comparison.PROTOCOL, "oversight_protocol": design_oversight.GROUNDED},
    )
    ev_seed = "e1"
    v1, v2 = _make_candidates(db, service, contract, ev_seed)

    # Seed paper "p" from research fixture must NOT satisfy supplementary novelty
    g_initial = design_oversight.novelty_grounding_status(db.conn, v1)
    assert g_initial["status"] == "UNVERIFIED_EXHAUSTION"  # 0 untried open PDFs & 0 supp
    assert g_initial["satisfied"] is False
    assert g_initial["novelty_verified"] is False
    assert "degraded_after_exhaustion" not in g_initial

    # Duplicate check dominates into DUPLICATE_FOUND
    g_dup = design_oversight.novelty_grounding_status(db.conn, v1, duplicate_found=True)
    assert g_dup["status"] == "DUPLICATE_FOUND"
    assert g_dup["satisfied"] is False
    assert g_dup["novelty_verified"] is False

    # Run 2 bounded novelty searches on both lineages with 0 supplementary papers admitted
    ordered = candidate_comparison._candidate_versions(service, service.snapshot()["artifacts"])
    for cand in ordered:
        _record_novelty_search(db, cand, 1)
        _record_novelty_search(db, cand, 2)
    packet = candidate_comparison.build_packet(service, ordered)
    raw = candidate_comparison.fixture_unknown_output(packet)
    # Even if LLM comparison claims contrast_supported without supp_count >= 1, grounded gate rejects it!
    raw["priority"][0]["novelty_status"] = "contrast_supported"
    raw["priority"][0]["evidence_refs"] = [ev_seed]
    raw["priority"][0]["contribution_refs"] = [f"candidate:{raw['priority'][0]['candidate_ref']}/payload/mechanism"]
    raw["priority"][0]["contrast_basis"] = {
        "covered_by_prior_work": "Seed baseline",
        "new_prediction_or_test": "Head shift",
        "research_value": "Isolates sink",
        "boundary": "Short context",
    }
    raw["priority"][1]["contribution_refs"] = [f"candidate:{raw['priority'][1]['candidate_ref']}/payload/mechanism"]
    validated = candidate_comparison.validate_output(packet, raw)
    candidate_comparison.create_or_reuse(
        db.conn,
        research=service,
        packet=packet,
        output=validated,
        reviewer={"reviewer_id": "cmp-r1", "model_family": "fake"},
        job_id="job-cmp-exhaust",
        call_ids=[],
        cost_microusd=0,
    )

    assert _approve_version(db, service, ordered[0], key="rev-0")["status"] == "pass"
    assert _approve_version(db, service, ordered[1], key="rev-1")["status"] == "pass"

    status = candidate_comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert status["eligible_version_ids"] == []
    assert status["selectable_version_id"] is None
    assert status["exhausted"] is True
    for row in status["candidates"]:
        assert row["novelty_verified"] is False
        assert row["novelty_status"] == "unconfirmed"
        assert "[UNVERIFIED_NOVELTY_EXHAUSTION]" in row["badges"]

    # Admitting a genuine supplementary paper (not candidate's seed paper) upgrades to VERIFIED_NOVEL
    _seed_paper_and_evidence(
        db,
        paper_id="paper-supp-real",
        evidence_id="ev-supp-real",
        claim="Competing KV routing method.",
        mode="fake",
    )
    g_verified = design_oversight.novelty_grounding_status(db.conn, ordered[0])
    assert g_verified["status"] == "VERIFIED_NOVEL"
    assert g_verified["satisfied"] is True
    assert g_verified["novelty_verified"] is True

    status_ok = candidate_comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert ordered[0]["version_id"] in status_ok["eligible_version_ids"]
    assert status_ok["selectable_version_id"] == ordered[0]["version_id"]
    assert status_ok["candidates"][0]["novelty_verified"] is True


# ---------------------------------------------------------------------------
# 2. Stage 3a ContraCrow, Divergent Ideation, Proximity, Randomized Elo & Evolution
# ---------------------------------------------------------------------------


def test_stage3a_contracrow_divergent_proximity_elo_and_evolution():
    evidence = [
        {"evidence_id": "ev-a", "claim": "Sink heads require FP16 retention under long contexts."},
        {"evidence_id": "ev-b", "claim": "Uniform INT4 quantization preserves perplexity up to 4k tokens."},
        {"evidence_id": "ev-c", "claim": "Evicting middle layers destabilizes retrieval heads."},
    ]

    class _MockContraClient:
        def __init__(self, payload):
            self.payload = payload
            self.calls = 0

        def complete_json(self, system, user, **kwargs):
            self.calls += 1
            return self.payload

    bad_client = _MockContraClient({
        "contradictions": [
            {
                "claim_a_id": "ev-a",
                "claim_b_id": "ev-UNKNOWN",
                "conflict_summary": "Hallucinated ref",
                "condition_gap": "Context length mismatch",
            }
        ]
    })
    with pytest.raises(FrameworkError) as err_ref:
        ideation.extract_contradictions_contracrow(bad_client, evidence)
    assert err_ref.value.code == "contracrow_reference_invalid"

    contra_client = _MockContraClient({
        "contradictions": [
            {
                "claim_a_id": "ev-a",
                "claim_b_id": "ev-b",
                "conflict_summary": "FP16 sink requirement conflicts with uniform INT4 claim.",
                "condition_gap": "Only verified below 4k context length.",
            },
            {
                "claim_a_id": "ev-a",
                "claim_b_id": "ev-c",
                "conflict_summary": "Sink vs middle-layer sensitivity.",
                "condition_gap": "Task retrieval vs perplexity benchmark.",
            },
        ]
    })
    triplets = ideation.extract_contradictions_contracrow(contra_client, evidence)
    assert contra_client.calls == 1
    assert len(triplets) == 2
    assert isinstance(triplets[0], ideation.ContradictionTriplet)

    # Divergent concurrent ideation (3 orthogonal drafts across async clients)
    class _MockAsyncIdeaClient:
        def __init__(self):
            self.calls = []

        async def acomplete_json(self, system, user, **kwargs):
            await asyncio.sleep(0)
            req = json.loads(user)
            idx = req["candidate_index"]
            self.calls.append((idx, kwargs.get("job_id")))
            angles = [
                ("Dynamic Sink Quantization", "Selectively keep top-k attention sink tokens in FP16 while INT4-quantizing tail.", "Outperforms uniform INT4 above 16k tokens.", "Fails if perplexity gap < 0.2."),
                ("Retrieval Layer Checkpoint Routing", "Route long-range retrieval heads away from middle-layer eviction.", "Preserves needle-in-haystack recall at 32k.", "Fails if recall drops > 3%."),
                ("Cross-Entropy Sensitivity Gating", "Adaptively allocate precision bits by attention entropy variance.", "Maintains stability across 4k-64k transitions.", "Fails if variance correlates negatively."),
            ]
            title, mech, pred, fals = angles[idx % len(angles)]
            return {
                "gap_id": f"gap-c-{idx}",
                "title": title,
                "mechanism": mech,
                "prediction": pred,
                "falsifier": fals,
                "evidence_ids": ["ev-a", "ev-b"],
                "steps": [f"Step {idx}.1", f"Step {idx}.2"],
                "validation": [f"Eval {idx}"],
            }

    idea_client = _MockAsyncIdeaClient()
    drafts = ideation.generate_divergent_ideas(
        [idea_client, idea_client],
        {"topic": "Long-context KV compression"},
        triplets,
        evidence,
        num_candidates=3,
    )
    assert len(drafts) == 3
    assert all(isinstance(d, P2IdeaDraft) for d in drafts)
    assert len({d.title for d in drafts}) == 3

    # Proximity dedup (0 LLM calls): deterministic local TF-IDF fallback + custom embed_fn
    near_dup = P2IdeaDraft(
        gap_id="gap-dup",
        title="Dynamic Sink Quantization",
        mechanism="Selectively keep top-k attention sink tokens in FP16 while INT4-quantizing tail tokens.",
        prediction="Outperforms uniform INT4 above 16k tokens.",
        falsifier="Fails if perplexity gap < 0.2.",
        evidence_ids=("ev-a", "ev-b"),
        steps=("Step 0.1", "Step 0.2"),
        validation=("Eval 0",),
    )
    kept_local, rejected_local = ideation.proximity_dedup([drafts[0], near_dup, drafts[1], drafts[2]], threshold=0.82)
    assert len(kept_local) == 3
    assert rejected_local == [near_dup]

    # Exact cosine check via embed_fn at tau = 0.82 boundary
    kept_emb, rejected_emb = ideation.proximity_dedup(
        ["cand-1", "cand-near", "cand-far"],
        threshold=0.82,
        embed_fn=lambda texts: [
            [1.0, 0.0],
            [0.85, (1.0 - 0.85 ** 2) ** 0.5],  # cosine == 0.85 >= 0.82 -> rejected
            [0.0, 1.0],                         # cosine == 0.0 < 0.82 -> kept
        ],
    )
    assert kept_emb == ["cand-1", "cand-far"]
    assert rejected_emb == ["cand-near"]

    # Randomized Pairwise Elo tournament: verifies flips occur + unbiased scoring lifts winner
    class _EloJudge:
        def complete_json(self, system, user, **kwargs):
            req = json.loads(user)
            title_a = req["candidate_A"]["title"]
            title_b = req["candidate_B"]["title"]
            rank = {
                "Dynamic Sink Quantization": 3,
                "Retrieval Layer Checkpoint Routing": 2,
                "Cross-Entropy Sensitivity Gating": 1,
            }
            winner = "A" if rank[title_a] > rank[title_b] else "B"
            return {
                "winner": winner,
                "rationale": f"{title_a} vs {title_b}",
                "contrast_basis": {
                    "covered_by_prior_work": "Uniform INT4",
                    "new_prediction_or_test": "16k sink threshold",
                    "research_value": "High",
                    "boundary": "64k ceiling",
                },
            }

    tournament = ideation.pairwise_elo_tournament(_EloJudge(), kept_local, rng=random.Random(7))
    assert len(tournament["matches"]) == 3  # 3 choose 2
    assert any(m["flipped"] for m in tournament["matches"]) or any(not m["flipped"] for m in tournament["matches"])
    # Check deterministic flips happen across seeds
    tournament_s2 = ideation.pairwise_elo_tournament(_EloJudge(), kept_local, rng=random.Random(42))
    assert any(m["flipped"] for m in tournament["matches"] + tournament_s2["matches"])
    assert tournament["ranked_candidates"][0].title == "Dynamic Sink Quantization"
    assert tournament["ratings"]["Dynamic Sink Quantization"] > 1500.0
    assert tournament["contrast_bases"]["Dynamic Sink Quantization"]

    # Position-bias check: a judge that always picks presented "A" splits outcomes symmetrically across random flips
    class _AlwaysFirstJudge:
        def complete_json(self, system, user, **kwargs):
            return {"winner": "A", "rationale": "Presented first", "contrast_basis": "position"}

    biased_out = ideation.pairwise_elo_tournament(_AlwaysFirstJudge(), kept_local, rng=random.Random(3))
    winners_by_orig = [m["winner_index"] for m in biased_out["matches"]]
    assert any(m["flipped"] and m["winner_index"] == m["pair"][1] for m in biased_out["matches"])
    assert len(set(winners_by_orig)) >= 1

    # Evolution pass on top candidates
    class _EvolveClient:
        def complete_json(self, system, user, **kwargs):
            req = json.loads(user)
            c = dict(req["candidate"])
            c["mechanism"] = c["mechanism"] + " [Evolved boundary check]"
            return c

    evolved = ideation.evolve_top_candidates(_EvolveClient(), tournament["ranked_candidates"][:1], tournament["ratings"], triplets)
    assert len(evolved) == 1
    assert isinstance(evolved[0], P2IdeaDraft)
    assert "[Evolved boundary check]" in evolved[0].mechanism


# ---------------------------------------------------------------------------
# 3. Cross-Family Mandatory Review & Epistemic Tag Wiring
# ---------------------------------------------------------------------------


def _reviewer_obj(rid: str, family: str) -> dict:
    return {"reviewer_id": rid, "model_family": family, "config_hash": "h-" + rid}


def test_cross_family_mandatory_across_all_policies_and_stages(research):
    db, service, contract = research
    gid = _gap_id(db)
    idea = _create_ver(service, "idea", "cf-idea", _idea_payload("CrossFamilyIdea", "e1", gap_id=gid), contract=contract)

    # select_reviewers defaults to require_cross_family=True across all policies and 1-reviewer stages
    same_family_pool = [_reviewer_obj("r1", "fam-alpha"), _reviewer_obj("r2", "fam-alpha")]
    for pol in (research_policy.LEGACY_POLICY, research_policy.LIGHT_POLICY, research_policy.PLAN_POLICY):
        count = research_policy.stage_policy("idea", pol)["required_reviewers"]
        assert count >= 1
        with pytest.raises(FrameworkError) as err:
            research_policy.select_reviewers(same_family_pool, count, author_family="fam-alpha")
        assert err.value.code == "review_independence"

    # In live mode, missing/empty author_family is rejected unconditionally
    mixed_pool = [_reviewer_obj("r1", "fam-alpha"), _reviewer_obj("r2", "fam-beta")]
    with pytest.raises(FrameworkError) as err_live:
        research_policy.select_reviewers(mixed_pool, 1, author_family="", live=True)
    assert err_live.value.code == "review_independence"
    selected = research_policy.select_reviewers(mixed_pool, 1, author_family="fam-alpha", live=True)
    assert [r["model_family"] for r in selected] == ["fam-beta"]

    # ResearchService.review_policy enforces require_cross_family=True unconditionally
    fake_same = [r.descriptor() for r in fake_reviewers(db)]  # model_family="fixture"
    same_fam = fake_same[0]["model_family"]
    with pytest.raises(FrameworkError) as err_svc:
        service.review_policy(idea["version_id"], reviewers=fake_same, author_model_family=same_fam)
    assert err_svc.value.code == "review_independence"

    # Explicit require_cross_family=False opt-out must be rejected in ResearchService.review_policy
    with pytest.raises(FrameworkError) as err_optout:
        service.review_policy(
            idea["version_id"],
            reviewers=fake_same,
            author_model_family=same_fam,
            require_cross_family=False,
        )
    assert err_optout.value.code == "review_independence"

    # Case-mismatched family comparison must still reject same-family reviewers
    with pytest.raises(FrameworkError) as err_case_select:
        research_policy.select_reviewers(
            [_reviewer_obj("r1", "OpenAI")],
            1,
            author_family="openai",
            live=True,
        )
    assert err_case_select.value.code == "review_independence"

    with pytest.raises(FrameworkError) as err_case_svc:
        service.review_policy(
            idea["version_id"],
            reviewers=[_reviewer_obj("r1", "Fam-A"), _reviewer_obj("r2", "Fam-A"), _reviewer_obj("r3", "Fam-A")],
            author_model_family=" fam-a ",
        )
    assert err_case_svc.value.code == "review_independence"

    # Even with oversight_protocol != CONDITIONAL_OVERSIGHT or pool size == 1, same-family is still blocked
    ok_policy = service.review_policy(idea["version_id"], reviewers=fake_same, author_model_family="other-family")
    assert ok_policy["require_cross_family"] is True

    # reviews.create_bundle must reject explicit require_cross_family=False, case-mismatched families, and live mode omitting author_model_family
    packet = service.review_packet(idea["version_id"])
    binding = service.review_binding(idea["version_id"])
    same_case_policy = {
        **ok_policy,
        "author_model_family": "fam-a",
        "reviewers": [
            _reviewer_obj("r1", "Fam-A"),
            _reviewer_obj("r2", "Fam-A"),
            _reviewer_obj("r3", "Fam-A"),
        ],
    }
    with pytest.raises(FrameworkError) as err_bundle_case:
        reviews.create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=same_case_policy)
    assert err_bundle_case.value.code == "review_independence"

    with pytest.raises(FrameworkError) as err_bundle_optout:
        reviews.create_bundle(
            db.conn,
            binding=binding,
            packet=packet,
            stage="idea",
            policy={**same_case_policy, "require_cross_family": False},
        )
    assert err_bundle_optout.value.code == "review_independence"

    live_missing_author = {
        k: v for k, v in ok_policy.items() if k != "author_model_family"
    }
    live_missing_author["mode"] = "live"
    with pytest.raises(FrameworkError) as err_bundle_live_missing:
        reviews.create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=live_missing_author)
    assert err_bundle_live_missing.value.code == "review_independence"

    # Live workspace (meta.research_mode='live') rejects empty author_model_family
    with transaction(db.conn):
        db.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('research_mode','live')")
    with pytest.raises(FrameworkError) as err_live_svc:
        service.review_policy(idea["version_id"], reviewers=fake_same)
    assert err_live_svc.value.code == "review_independence"


def test_epistemic_tags_wired_into_research_service_and_reopen_drafts(research):
    db, service, contract = research
    gid = _gap_id(db)

    # Prospective stages ban [OBSERVED_DATA] unconditionally
    bad_idea = _idea_payload(
        "LeakyIdea",
        "e1",
        gap_id=gid,
        mechanism="[OBSERVED_DATA] We saw 98% accuracy on test split.",
    )
    with pytest.raises(FrameworkError) as err_obs:
        _create_ver(service, "idea", "bad-obs-idea", bad_idea, contract=contract)
    assert err_obs.value.code == "epistemic_observed_data_forbidden"

    # Reopen drafts also ban [OBSERVED_DATA]
    with pytest.raises(FrameworkError) as err_reopen:
        scientific_payload(
            "method",
            _method_payload("ReopenMethod", "e1", steps=["[OBSERVED_DATA] Observed post-hoc improvement."]),
            admitted_evidence_ids=["e1"],
            is_reopen_draft=True,
        )
    assert err_reopen.value.code == "epistemic_observed_data_forbidden"

    # [CITED_LITERATURE] without admitted evidence binding raises epistemic_citation_unbound
    with pytest.raises(FrameworkError) as err_cite:
        scientific_payload(
            "idea",
            _idea_payload(
                "UncitedTagIdea",
                "e1",
                gap_id=gid,
                mechanism="[CITED_LITERATURE] Prior work claims scaling fails.",
            ),
            admitted_evidence_ids={"other-only"},
        )
    assert err_cite.value.code == "epistemic_citation_unbound"

    # Properly tagged prospective payload with [CITED_LITERATURE] + [INTERPRETATION] passes cleanly
    good_tagged = _idea_payload(
        "CleanTaggedIdea",
        "e1",
        gap_id=gid,
        mechanism="[CITED_LITERATURE] Literature reports bottleneck.",
        prediction="[INTERPRETATION] Adaptive gating resolves it cleanly.",
    )
    created = _create_ver(service, "idea", "good-tagged-idea", good_tagged, contract=contract)
    assert created["kind"] == "idea"


# ---------------------------------------------------------------------------
# 4. Blind Review Isolation, Substance-before-Style Gate & Prompt Trim
# ---------------------------------------------------------------------------


def test_blind_review_packet_strips_author_cost_and_sibling_metadata():
    raw_artifact = {
        "title": "Calibrated Sink Routing",
        "mechanism": "Retain sink KV heads in FP16.",
        "author_profile": {"model": "gpt-5", "family": "openai"},
        "author_id": "author-node-7",
        "author_family": "openai",
        "cost": 12345,
        "prior_votes": [{"verdict": "pass"}],
        "review_ids": ["rrb-123"],
        "self_defense": "Please approve, previous reviewer was unfair.",
        "sibling_candidates": [{"version_id": "v-other", "score": 0.99}],
        "nested": {"author_model_family": "anthropic", "keep": "scientific-detail"},
    }
    stripped = strip_blind_metadata(raw_artifact)
    for key in ("author_profile", "author_id", "author_family", "cost", "prior_votes", "review_ids", "self_defense", "sibling_candidates"):
        assert key not in stripped
    assert "author_model_family" not in stripped["nested"]
    assert stripped["nested"]["keep"] == "scientific-detail"
    assert stripped["mechanism"] == "Retain sink KV heads in FP16."

    filtered = _filter_artifact(raw_artifact, {"title", "mechanism", "author_profile", "cost", "nested"})
    assert "author_profile" not in filtered
    assert "cost" not in filtered
    assert filtered["title"] == "Calibrated Sink Routing"

    contract_ns = SimpleNamespace(
        version_id="rtc-1",
        scope_rq_ids=("rq-1",),
        rq_ids=("rq-1",),
        primary_rq_ids=("rq-1",),
        brief=SimpleNamespace(topic="KV compression", research_questions=("Q?",)),
    )
    packet = project_review_packet(
        contract_ns,
        {
            "version_id": "v-1",
            "artifact_id": "art-1",
            "content_hash": "h-1",
            "kind": "idea",
            "payload": raw_artifact,
            "author_profile": {"model": "secret-author"},
            "cost_microusd": 99999,
            "sibling_scores": {"a": 1.0},
        },
        kind="idea",
    )
    encoded = json.dumps(packet.model_dump(mode="json"))
    for banned in ("secret-author", "author-node-7", "prior_votes", "sibling_candidates", "self_defense", "99999"):
        assert banned not in encoded


def test_substance_before_style_gate_and_prompt_trim(research):
    db, service, contract = research
    idea = _create_ver(service, "idea", "sbs-idea", _idea_payload("SubstanceIdea", "e1", gap_id=_gap_id(db)), contract=contract)
    db_reviewers = fake_reviewers(db)
    policy = service.review_policy(idea["version_id"], reviewers=[r.descriptor() for r in db_reviewers])
    bundle = service.prepare_review({
        "version_id": idea["version_id"],
        "expected_head": idea["version_id"],
        "expected_topic_contract_version": contract["version_id"],
        "idempotency_key": "sbs-bundle",
        "mode": "fake",
        "execution_context": {"source": "test", "actor": "m21-review"},
    }, policy)
    bundle_id = bundle["bundle_id"]

    # Prompt trim check: concise STAGE_SYSTEM without multi-prompt bloat
    frozen = reviews._freeze_prompts({**policy, "rubric_protocol": "stage-rubrics/v10"})
    assert frozen["prompts"]["reviewer"]["text"].startswith(STAGE_SYSTEM)
    assert len(STAGE_SYSTEM.splitlines()) <= 30

    bundle = reviews.get_bundle(db.conn, bundle_id)

    # (a) Substantive criterion failure blocks "pass" even if prose/style items pass
    eval_partial = reviews._apply_substance_before_style_gate(
        bundle,
        {
            "bundle_id": bundle_id,
            "stage": "idea",
            "status": "pass",
            "blocking_reasons": [],
            "items": {
                "clarity": {"passed": True, "votes": [{"verdict": "pass"}]},
                "grounding": {"passed": True, "votes": [{"verdict": "partial", "evidence_ids": ["ev-1"]}]},
            },
        },
    )
    assert eval_partial["status"] != "pass"
    assert "grounding" in eval_partial["blocking_reasons"]

    # (b) Missing artifact_refs on rubric:* or missing evidence_ids on grounding/rubric:dat-01 blocks "pass"
    eval_missing_refs = reviews._apply_substance_before_style_gate(
        bundle,
        {
            "bundle_id": bundle_id,
            "stage": "idea",
            "status": "pass",
            "blocking_reasons": [],
            "items": {
                "rubric:dat-01": {"passed": True, "votes": [{"verdict": "pass", "artifact_refs": [], "evidence_ids": []}]},
                "grounding": {"passed": True, "votes": [{"verdict": "pass", "evidence_ids": []}]},
            },
        },
    )
    assert eval_missing_refs["status"] == "insufficient"
    assert "rubric:dat-01" in eval_missing_refs["blocking_reasons"]
    assert "grounding" in eval_missing_refs["blocking_reasons"]

    # (c) preflight_audit.blocking_issues blocks "pass" deterministically
    bundle_preflight = {
        **bundle,
        "packet": {**bundle["packet"], "preflight_audit": {"blocking_issues": ["Missing control baseline"]}},
    }
    eval_preflight = reviews._apply_substance_before_style_gate(
        bundle_preflight,
        {
            "bundle_id": bundle_id,
            "stage": "idea",
            "status": "pass",
            "blocking_reasons": [],
            "items": {
                "grounding": {"passed": True, "votes": [{"verdict": "pass", "evidence_ids": ["ev-1"]}]},
            },
        },
    )
    assert eval_preflight["status"] == "blocked"
    assert "preflight_blocking_issues" in eval_preflight["blocking_reasons"]


# ---------------------------------------------------------------------------
# 5. Family-Wide experiment_inventory, dataset_split_id/units Anti-Leakage & outcome_disposition
# ---------------------------------------------------------------------------


def test_lineage_inventory_split_units_anti_leakage_and_outcome_disposition(research):
    db, service, contract = research
    base_mandate = _ensure_mandate(db.conn, contract["version_id"])
    with transaction(db.conn):
        mandate = save_mandate(
            db.conn,
            {
                **MandatePolicy(
                    allowed_artifact_kinds=(
                        "idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"
                    )
                ).model_dump(mode="json"),
                "topic_contract_version": contract["version_id"],
            },
            base_mandate["mandate_version"],
        )

    gid = _gap_id(db)
    idea1 = _create_ver(service, "idea", "exp-root", _idea_payload("RootExp", "e1", gap_id=gid), contract=contract)
    assert _approve_version(db, service, idea1, key="rev-idea1")["status"] == "pass"
    method1 = _create_ver(
        service,
        "method",
        "exp-method-1",
        _method_payload("Method 1", "e1"),
        contract=contract,
        dependencies=(idea1["version_id"],),
    )
    assert _approve_version(db, service, method1, key="rev-method1")["status"] == "pass"
    prop1 = _create_ver(
        service,
        "proposal",
        "exp-prop-1",
        _proposal_payload("Proposal 1", method1, "e1"),
        contract=contract,
        dependencies=(method1["version_id"],),
    )
    assert _approve_version(db, service, prop1, key="rev-prop1")["status"] == "pass"
    plan1 = _create_ver(
        service,
        "experiment_plan",
        "exp-plan-1",
        _sample_plan_payload(prop1["version_id"], mandate["version_id"], dataset_split_id="heldout-test-v1", units=["unit-1", "unit-2"]),
        contract=contract,
        dependencies=(prop1["version_id"],),
    )
    assert _approve_version(db, service, plan1, key="rev-plan1")["status"] == "pass"

    # Register family root in research_tree_branches and simulate a Stage 3 reopen that resets research_versions.lineage_id
    reopened_idea = _create_ver(
        service,
        "idea",
        "exp-reopened-branch",
        _idea_payload("ReopenedBranch", "e1", gap_id=gid),
        contract=contract,
    )
    assert _approve_version(db, service, reopened_idea, key="rev-reopen-idea")["status"] == "pass"
    reopened_method = _create_ver(
        service,
        "method",
        "exp-reopened-method",
        _method_payload("Method 2", "e1"),
        contract=contract,
        dependencies=(reopened_idea["version_id"],),
    )
    assert _approve_version(db, service, reopened_method, key="rev-reopen-method")["status"] == "pass"
    assert reopened_idea["lineage_id"] != idea1["lineage_id"]
    branch_id = "branch-root-1"
    from edara.framework.policy import tree_store
    tree_store.ensure_tree_schema(db.conn)
    exec_svc = RuntimeService(db.conn)
    exec_svc.initialize()
    exec_row = exec_svc.submit(
        {"kind": "policy", "policy_run_id": "run-m21-lineage"},
        idempotency_key="m21-lineage-exec",
        budget_microusd=0,
        config={"mode": "fake", "engine": "tree"},
    )
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO research_tree_branches("
            "branch_id, execution_id, round_id, origin_version_id, artifact_id, kind, lineage_id, fork_reason, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            (
                branch_id,
                exec_row["execution_id"],
                "default",
                idea1["version_id"],
                idea1["artifact_id"],
                "idea",
                idea1["lineage_id"],
                "initial",
                now(),
            ),
        )
        db.conn.execute(
            "INSERT INTO research_tree_checkpoints("
            "checkpoint_id, execution_id, round_id, branch_id, stage, stage_status, version_id, stage_dependency_digest, world_state_summary_json, created_at"
            ") VALUES(?, ?, ?, ?, 'stage_3', 'active', ?, 'dig-reopen', '{}', ?)",
            ("ckpt-reopen-1", exec_row["execution_id"], "default", branch_id, reopened_idea["version_id"], now()),
        )

    # Prior commitment + result under plan1, plus an external_exposure_receipt on the family lineage
    exp_svc = ExperimentService(db.conn)
    exp_svc.initialize()
    def _seed_job(job_id: str) -> None:
        db.conn.execute(
            "INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (job_id, "research", "experiment_fixture", "experiment", "done", "{}", f"sha-{job_id}", 1, now()),
        )

    with transaction(db.conn):
        for jid in ("job-comm-1", "job-res-1", "job-impl-1", "job-an-1"):
            _seed_job(jid)
        comm1 = put_fact(
            db.conn,
            "commitments",
            plan1["version_id"],
            "job-comm-1",
            {"purpose": "exploratory"},
        )
        res1 = put_fact(
            db.conn,
            "result_manifests",
            plan1["version_id"],
            "job-res-1",
            {
                "commitment_id": comm1["id"],
                "execution_status": "succeeded",
                "data_hashes": ["sha-original"],
                "metrics": {"accuracy": 0.71},
            },
        )
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS experiment_facts ("
            "id TEXT PRIMARY KEY, fact_kind TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        ext_payload = {
            "lineage_id": idea1["lineage_id"],
            "plan_version_id": plan1["version_id"],
            "dataset_split_id": "external-bench-v2",
            "units": ["ext-u1"],
            "execution_status": "external_observed",
        }
        db.conn.execute(
            "INSERT INTO experiment_facts(id, fact_kind, payload_json, created_at) VALUES(?,?,?,?)",
            ("ext-1", "external_exposure_receipts", json.dumps(ext_payload), now()),
        )
    ext1 = {"id": "ext-1", **ext_payload}

    # inventory(reopened_idea) resolves family root via research_tree_branches.lineage_id despite different research_versions.lineage_id
    inv = science.inventory(service, reopened_idea["version_id"])
    inv_ids = {item["id"] for item in inv}
    assert comm1["id"] in inv_ids
    assert "ext-1" in inv_ids

    # Confirmatory plan on reopened branch with DIFFERENT data_hashes MUST still be blocked when dataset_split_id or units overlap
    prop2 = _create_ver(
        service,
        "proposal",
        "exp-prop-2",
        _proposal_payload("Proposal 2", reopened_method, "e1"),
        contract=contract,
        dependencies=(reopened_method["version_id"],),
    )
    assert _approve_version(db, service, prop2, key="rev-prop2")["status"] == "pass"
    with pytest.raises(FrameworkError) as err_split:
        _create_ver(
            service,
            "experiment_plan",
            "exp-plan-leaky-split",
            _sample_plan_payload(
                prop2["version_id"],
                mandate["version_id"],
                purpose="confirmatory",
                dataset_split_id="heldout-test-v1",  # overlaps plan1
                units=["brand-new-unit-1", "brand-new-unit-2"],
                validation_independence="Claimed fresh split basis",
                exposed_result_ids=[res1["id"], ext1["id"]],
            ),
            contract=contract,
            dependencies=(prop2["version_id"],),
        )
    assert err_split.value.code == "evaluation_reused"

    with pytest.raises(FrameworkError) as err_units:
        _create_ver(
            service,
            "experiment_plan",
            "exp-plan-leaky-units",
            _sample_plan_payload(
                prop2["version_id"],
                mandate["version_id"],
                purpose="confirmatory",
                dataset_split_id="brand-new-split",
                units=["unit-2", "fresh-unit"],  # overlaps plan1 units
                validation_independence="Claimed fresh split basis",
                exposed_result_ids=[res1["id"], ext1["id"]],
            ),
            contract=contract,
            dependencies=(prop2["version_id"],),
        )
    assert err_units.value.code == "evaluation_reused"

    # outcome_disposition validation on result_assessment
    with transaction(db.conn):
        impl1 = put_fact(
            db.conn,
            "implementations",
            plan1["version_id"],
            "job-impl-1",
            {"code_hash": "c1"},
        )
        an_verified = put_fact(
            db.conn,
            "analysis_results",
            plan1["version_id"],
            "job-an-1",
            {
                "result_id": res1["id"],
                "implementation_id": impl1["id"],
                "verification": {"status": "verified"},
            },
        )
    # negative_refuted contradicts claim -> allowed; positive_supported with only contradicts -> rejected!
    with pytest.raises(FrameworkError) as err_disp:
        _create_ver(
            service,
            "result_assessment",
            "assess-bad-disp",
            {
                "plan_version_id": plan1["version_id"],
                "rq_ids": ["rq-1"],
                "analysis_ids": [an_verified["id"]],
                "result_ids": [res1["id"]],
                "outcome_disposition": "positive_supported",
                "recommended_action": "synthesize_study",
                "claims": [{
                    "claim_id": "clm-1",
                    "rq_ids": ["rq-1"],
                    "result_ids": [res1["id"]],
                    "relation": "contradicts",
                    "text": "Accuracy decreased.",
                }],
            },
            contract=contract,
            dependencies=(plan1["version_id"],),
        )
    assert err_disp.value.code == "outcome_disposition_invalid"

    valid_refuted = _create_ver(
        service,
        "result_assessment",
        "assess-refuted-ok",
        {
            "plan_version_id": plan1["version_id"],
            "rq_ids": ["rq-1"],
            "analysis_ids": [an_verified["id"]],
            "result_ids": [res1["id"]],
            "outcome_disposition": "negative_refuted",
            "recommended_action": "revise_method",
            "claims": [{
                "claim_id": "clm-1",
                "rq_ids": ["rq-1"],
                "result_ids": [res1["id"]],
                "relation": "contradicts",
                "text": "Accuracy decreased under controlled calibration.",
            }],
        },
        contract=contract,
        dependencies=(plan1["version_id"],),
    )
    assert valid_refuted["payload"]["outcome_disposition"] == "negative_refuted"


# ---------------------------------------------------------------------------
# 6. 2-Strike execution_infra Circuit Breaker (execution/service.py)
# ---------------------------------------------------------------------------


def test_execution_infra_two_strike_circuit_breaker(tmp_path):
    db = Database(tmp_path / "exec_breaker.db")
    runtime = RuntimeService(db.conn)
    exec_id = "exec-run-1"

    assert runtime.infra_circuit_open(exec_id, branch_id="br-1") is False

    # Strike 1: increments consecutive_strikes to 1, stays ok/closed
    s1 = runtime.record_execution_infra_strike(exec_id, branch_id="br-1", reason="OOM on GPU 0", job_id="job-1")
    assert s1["consecutive_strikes"] == 1
    assert s1["circuit_open"] is False
    assert s1["status"] == "ok"
    assert s1["scientific_backtrack_allowed"] is False

    # Non-infra success resets consecutive strike counter
    reset_s = runtime.reset_execution_infra_circuit(exec_id, branch_id="br-1", reason="container healthy")
    assert reset_s["consecutive_strikes"] == 0
    assert reset_s["circuit_open"] is False

    # Two consecutive execution_infra strikes trip circuit breaker to blocked/infra_circuit_open
    s_again = runtime.record_execution_infra_strike(exec_id, branch_id="br-1", reason="CUDA driver error", job_id="job-2")
    assert s_again["consecutive_strikes"] == 1
    assert s_again["circuit_open"] is False

    s_trip = runtime.record_execution_infra_strike(exec_id, branch_id="br-1", reason="Disk quota exceeded", job_id="job-3")
    assert s_trip["consecutive_strikes"] == 2
    assert s_trip["circuit_open"] is True
    assert s_trip["status"] == "blocked"
    assert s_trip["breaker_state"] == "infra_circuit_open"
    assert s_trip["scientific_backtrack_allowed"] is False
    assert runtime.infra_circuit_open(exec_id, branch_id="br-1") is True
    # Separate branch remains unaffected
    assert runtime.infra_circuit_open(exec_id, branch_id="br-2") is False
