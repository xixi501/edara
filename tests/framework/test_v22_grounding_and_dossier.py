"""E-DARA v2.2 Step 3 Tests: Paper-enriched authoring grounding context & Pilot/Tiered Human Dossier rendering."""
from __future__ import annotations

from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import transaction
from edara.framework.experiments import store as exp_store
from edara.framework.p1a.db import now
from edara.framework.policy.tree_engine import TreePipelineEngine
from edara.framework.research.models import VersionRequest
from edara.framework.ui.human_dossier import (
    assemble_canonical_dossier,
    render_dossier_html,
    render_dossier_markdown,
)
from tests.framework.test_downstream_handoff import _chain
from tests.framework.test_research_versions import approve, research
from tests.framework.test_v22_pilot_probe_and_tiers import _tiered_pilot_plan_payload


def test_authoring_grounding_context_joins_paper_titles_and_citation_labels(research, tmp_path):
    db, svc, contract = research
    stamp = now()
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p-alpha", "Adaptive Routing Under Budget Constraints", "a.pdf", "h1", "a.pdf", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p-beta", "Calibration Drift in Multi-Step Inference", "b.pdf", "h2", "b.pdf", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS scout_hits (hit_id TEXT PRIMARY KEY, admitted_paper_id TEXT, title TEXT, authors TEXT, year INTEGER)"
        )
        db.conn.execute(
            "INSERT OR REPLACE INTO scout_hits(hit_id, admitted_paper_id, title, authors, year) VALUES(?,?,?,?,?)",
            ("sh-1", "p-alpha", "Adaptive Routing Under Budget Constraints", "Alice Smith, Bob Lee", 2025),
        )
        db.conn.execute(
            "INSERT OR REPLACE INTO scout_hits(hit_id, admitted_paper_id, title, authors, year) VALUES(?,?,?,?,?)",
            ("sh-2", "p-beta", "Calibration Drift in Multi-Step Inference", "Carol Chen", 2026),
        )

    engine = TreePipelineEngine(tmp_path, db=db, execution_id="exec-ctx", round_id="default", config={"mode": "fake"})
    ctx = engine._authoring_grounding_context(
        stage_kind="method",
        contract=contract,
        admitted_evidence=[
            {"evidence_id": "ev-aaaa1111", "paper_id": "p-alpha", "kind": "result", "claim": "Routing saves 30% compute."},
            {"evidence_id": "ev-bbbb2222", "paper_id": "p-beta", "kind": "limitation", "claim": "Calibration degrades past depth 4."},
        ],
    )
    assert "paper_directory" in ctx
    assert len(ctx["paper_directory"]) == 2
    labels = {entry["paper_id"]: entry["citation_label"] for entry in ctx["paper_directory"]}
    assert "Smith et al. (2025, Adaptive Routing Under Budget Constraints)" == labels["p-alpha"]
    assert "Chen et al. (2026, Calibration Drift in Multi-Step Inference)" == labels["p-beta"]
    assert ctx["admitted_evidence"][0]["citation_label"] == labels["p-alpha"]
    assert ctx["admitted_evidence"][1]["citation_label"] == labels["p-beta"]


def test_human_dossier_renders_pilot_probe_tiered_arms_and_three_tier_budget(research, tmp_path):
    db, svc, contract = research
    chain = _chain(research, "DossierV22", with_plan=False)
    proposal, mandate = chain["proposal"], chain["mandate"]
    exp_store.initialize(db.conn)
    RuntimeService(db.conn).initialize()

    plan = svc.create_version(
        VersionRequest(
            artifact_id="plan-dossier-v22",
            kind="experiment_plan",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(proposal["version_id"],),
            idempotency_key="plan-dossier-v22",
            reason="Render pilot_probe and tiered execution in human dossier",
            execution_context={"source": "test", "actor": "designer"},
            payload=_tiered_pilot_plan_payload(proposal["version_id"], mandate["mandate_version"]),
        )
    )
    assert approve(db, svc, plan)["qualification"] == "eligible"

    dossier = assemble_canonical_dossier(
        db.conn,
        run_id="run-v22",
        state_snap={"round_id": "default"},
        workspace_path=tmp_path,
        read_only=True,
    )
    block_ids = {b["block_id"] for b in dossier["blocks"]}
    assert {"s5_pilot_target", "s5_pilot_gates", "s5_tier_core", "s5_tier_extended", "s7_tiered_budget"} <= block_ids
    assert dossier["pilot_probe_summary"]["pilot_split_id"] == "split-pilot-dev-v1"
    assert len(dossier["tiered_budget_rows"]) == 3

    arm_tiers = {
        b["meta"]["arm_name"]: b["meta"].get("tier")
        for b in dossier["blocks"]
        if b["kind"] == "condition"
    }
    assert arm_tiers["baseline_compute_matched"] == "core"
    assert arm_tiers["calibrated_gating_proposed"] == "core"
    assert arm_tiers["depth_sweep_extended"] == "extended"

    md = render_dossier_markdown(dossier, lang="bilingual")
    assert "Upfront Exploratory Pilot Probe" in md
    assert "`[Core]`" in md
    assert "`[Extended]`" in md
    assert "Tiered Compute Budget Ledger" in md
    assert "split-pilot-dev-v1" in md

    html_out = render_dossier_html(dossier, lang="bilingual")
    assert "callout-pilot" in html_out
    assert "tier-badge core" in html_out
    assert "tier-badge ext" in html_out
    assert "Tiered Compute Budget Ledger" in html_out
