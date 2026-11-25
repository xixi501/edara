from __future__ import annotations

from copy import deepcopy
import json
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.authoring import (
    AUTHOR_SYSTEM,
    GROUNDED_AUTHOR_SYSTEM,
    author_system_for_packet,
    validate_author_payload,
)
from edara.framework.policy.design_preservation import extract_gpu_hour_ceiling, validate_preservation
from edara.framework.policy.guidance import GROUNDED_VERSION, RECOVERY_VERSION, system_prompt, validate_version
from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view
from edara.framework.policy.program_schedule import next_program_obligation
from edara.framework.research import candidate_comparison as comparison
from edara.framework.research.design_oversight import (
    CONDITIONAL,
    GROUNDED,
    is_conditional,
    is_exploratory,
    is_oversight,
    novelty_grounding_status,
)
from edara.framework.scout.admission import _pdf_url, is_open_pdf_candidate
from edara.framework.scout.sources import CrossrefClient, OpenAlexClient, _extract_arxiv_id, _normalize_work_url
from tests.framework.test_candidate_comparison import _save, candidates
from tests.framework.test_research_versions import approve, research  # noqa: F401


def test_open_pdf_url_extraction_and_scholarly_redirect_upgrade():
    assert _extract_arxiv_id("10.48550/arXiv.2406.15786v2") == "2406.15786v2"
    assert _normalize_work_url("https://doi.org/10.48550/arXiv.2406.15786") == "https://arxiv.org/abs/2406.15786"

    assert is_open_pdf_candidate("https://arxiv.org/abs/2406.15786", "crossref") is True
    assert is_open_pdf_candidate("https://openreview.net/pdf?id=abc123", "openalex") is True
    assert is_open_pdf_candidate("https://proceedings.mlr.press/v235/paper24a.pdf", "crossref") is True
    assert is_open_pdf_candidate("https://doi.org/10.52202/085713-2883", "crossref") is False

    assert _pdf_url("http://proceedings.mlr.press/v235/paper24a.pdf", redirect=True) == (
        "https://proceedings.mlr.press/v235/paper24a.pdf"
    )
    assert _pdf_url("http://example.org/paper.pdf", redirect=True) == "http://example.org/paper.pdf"

    oa_client = OpenAlexClient()
    oa_client._fetch = lambda url, query: {
        "results": [
            {
                "id": "https://openalex.org/W1",
                "title": "ShadowKV: KV Cache in Shadows",
                "publication_year": 2024,
                "ids": {"arxiv": "https://arxiv.org/abs/2410.21465"},
                "best_oa_location": {"landing_page_url": "https://doi.org/10.48550/arxiv.2410.21465"},
                "authorships": [],
            },
            {
                "id": "https://openalex.org/W2",
                "title": "Direct OA PDF Work",
                "publication_year": 2024,
                "ids": {},
                "best_oa_location": {"pdf_url": "https://aclanthology.org/2024.acl-long.10.pdf"},
                "authorships": [],
            },
        ]
    }
    oa_works = oa_client._search("kv cache", max_results=5)
    assert oa_works[0].url == "https://arxiv.org/abs/2410.21465"
    assert oa_works[1].url == "https://aclanthology.org/2024.acl-long.10.pdf"

    cr_client = CrossrefClient()
    cr_client._fetch = lambda url, query: {
        "status": "ok",
        "message": {
            "items": [
                {
                    "DOI": "10.48550/arXiv.2407.11550",
                    "URL": "https://doi.org/10.48550/arXiv.2407.11550",
                    "title": ["Ada-KV: Optimizing KV Cache Eviction"],
                    "issued": {"date-parts": [[2024]]},
                },
                {
                    "DOI": "10.18653/v1/2024.emnlp-main.42",
                    "URL": "https://doi.org/10.18653/v1/2024.emnlp-main.42",
                    "title": ["EMNLP Open PDF"],
                    "issued": {"date-parts": [[2024]]},
                    "link": [{"URL": "https://aclanthology.org/2024.emnlp-main.42.pdf", "content-type": "application/pdf"}],
                },
            ]
        },
    }
    cr_works = cr_client._search("kv cache", max_results=5)
    assert cr_works[0].url == "https://arxiv.org/abs/2407.11550"
    assert cr_works[1].url == "https://aclanthology.org/2024.emnlp-main.42.pdf"


def test_offers_prioritize_open_pdf_only_under_v4_preserving_v3_replay():
    base_view = {
        "observation_id": "obs-1",
        "scientific_snapshot_token": "tok-1",
        "mandate": {
            "version_id": "m-1",
            "active": True,
            "allowed_actions": ["inspect", "admit_evidence", "request_user_input"],
            "idea_portfolio": {"protocol": "candidate-comparison/v2", "oversight_protocol": "research-design/v3"},
        },
        "research": {"topic_contract": {"version_id": "tc-1"}, "selection_revision": 0, "artifacts": []},
        "budget": {"remaining_microusd": 1_000_000, "available_microusd": 1_000_000, "limit_microusd": 2_000_000},
        "literature_hits": [
            {"hit_id": "hit-doi", "title": "Landing Only Paper", "url": "https://doi.org/10.52202/085713-2883", "source": "crossref"},
            {"hit_id": "hit-arxiv", "title": "ArXiv Open Paper", "url": "https://arxiv.org/abs/2406.15786", "source": "arxiv"},
        ],
    }
    v3_reads = [o for o in offers_from_view(base_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert [o.parameters["hit_id"] for o in v3_reads] == ["hit-doi", "hit-arxiv"]
    assert all(not o.summary.startswith("Read source [open-pdf]: ") for o in v3_reads)

    v4_view = deepcopy(base_view)
    v4_view["mandate"]["idea_portfolio"]["oversight_protocol"] = "research-design/v4"
    v4_reads = [o for o in offers_from_view(v4_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert [o.parameters["hit_id"] for o in v4_reads] == ["hit-arxiv", "hit-doi"]
    assert v4_reads[0].summary.startswith("Read source [open-pdf]: ")
    assert v4_reads[1].summary == "Read source: Landing Only Paper"


def test_research_design_v4_gates_unconfirmed_candidate_and_gracefully_degrades_without_deadlock(research):
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.execution.store import transaction

    db, service, contract = research
    assert is_oversight(GROUNDED) and is_exploratory(GROUNDED) and is_conditional(GROUNDED)
    assert is_conditional(CONDITIONAL)

    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate_v4 = science.ensure_mandate(
        contract["version_id"],
        idea_portfolio={"protocol": comparison.PROTOCOL, "oversight_protocol": "research-design/v4"},
    )
    candidates(research)
    ordered = comparison._candidate_versions(service, service.snapshot()["artifacts"])

    # Build unconfirmed comparison output WITH hypothetical contrast_basis
    packet = comparison.build_packet(service, ordered)
    raw = comparison.fixture_unknown_output(packet)
    for p in raw["priority"]:
        p["contribution_refs"] = [f"candidate:{p['candidate_ref']}/payload/mechanism"]
        p["contrast_basis"] = {
            "covered_by_prior_work": "Seed baseline covers uniform eviction.",
            "new_prediction_or_test": "Dynamic head budget shifts needle recall.",
            "research_value": "Isolates per-head sink allocation.",
            "boundary": "Nearest autoregressive KV-cache works not yet read in full.",
        }
    _save(db, service, packet, raw)
    approve(db, service, ordered[0], key="idea-a-review")

    status_v4 = comparison.project_status(db.conn, service, mandate_v4, service.snapshot()["artifacts"])
    assert ordered[0]["version_id"] not in status_v4["eligible_version_ids"]
    assert status_v4["selectable_version_id"] is None
    assert status_v4["first_unresolved_version_id"] == ordered[0]["version_id"]

    # Program schedule deterministically requests counterexample novelty_search first
    obligation = next_program_obligation({
        "idea_portfolio": status_v4,
        "research_tree": {"active_version_ids": [ordered[0]["version_id"]]},
    })
    assert obligation["action"] == "seek_evidence"
    assert obligation["operation"] == "novelty_search"
    assert obligation["target"] == ordered[0]["version_id"]

    # Simulate bounded exhaustion (2 novelty_search steps completed on lineage with 0 open PDFs available) -> zero deadlock!
    lineage_id = ordered[0]["lineage_id"]
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, action TEXT, status TEXT, "
            "action_job_id TEXT, decision_json TEXT)"
        )
        for idx in (1, 2):
            db.conn.execute(
                "INSERT INTO policy_steps(step_id, policy_run_id, action, status, action_job_id, decision_json) "
                "VALUES(?, 'run-1', 'seek_evidence', 'done', ?, ?)",
                (
                    f"step-ns-{idx}",
                    f"job-ns-{idx}",
                    json.dumps({
                        "action": "seek_evidence",
                        "parameters": {"novelty_lineage_id": lineage_id, "novelty_version_id": ordered[0]["version_id"]},
                    }),
                ),
            )

    grounding_after = novelty_grounding_status(db.conn, ordered[0])
    assert grounding_after["satisfied"] is True
    assert grounding_after["novelty_searches"] == 2
    assert grounding_after["degraded_after_exhaustion"] is True

    status_after = comparison.project_status(db.conn, service, mandate_v4, service.snapshot()["artifacts"])
    assert ordered[0]["version_id"] in status_after["eligible_version_ids"]
    assert status_after["selectable_version_id"] == ordered[0]["version_id"]
    next_obl = next_program_obligation({
        "idea_portfolio": status_after,
        "research_tree": {"active_version_ids": [ordered[0]["version_id"]]},
    })
    assert next_obl["action"] == "select_candidate"


def test_design_preservation_v1_hard_specs_and_correctable_diagnostics():
    # 1. Idea revision citation drop & mechanism erosion
    packet_idea = {
        "design_oversight_protocol": "research-design/v4",
        "design_preservation_protocol": "design-preservation/v1",
        "evidence": [
            {"evidence_id": "ev-1", "paper_id": "paper-1"},
            {"evidence_id": "ev-2", "paper_id": "paper-2"},
            {"evidence_id": "ev-3", "paper_id": "paper-2"},
        ],
        "materials": [{"kind": "gap", "id": "gap-1"}],
        "topic": {"scope_rq_ids": ["rq-1"]},
        "target": {
            "title": "Spectral Sink Eviction",
            "gap_id": "gap-1",
            "operator": "substitute",
            "mechanism": (
                "Compute per-head spectral singular-value decay across prefill attention matrices "
                "and allocate heterogeneous KV retention quotas inversely proportional to effective rank."
            ),
            "prediction": "Improves 128K multi-turn needle retrieval recall by >= 8% at 20% KV budget.",
            "falsifier": "Fails if recall gain is < 2% or p >= 0.05 under matched VRAM.",
            "evidence_ids": ["ev-1", "ev-2", "ev-3"],
            "rq_ids": ["rq-1"],
        },
    }
    eroded_idea = {
        **packet_idea["target"],
        "mechanism": "Use a simple heuristic to compress KV cache.",
    }
    with pytest.raises(FrameworkError) as exc_info:
        validate_author_payload("idea", eroded_idea, packet_idea)
    assert exc_info.value.code == "design_preservation_violated"
    assert exc_info.value.diagnostics["correctable"] is True

    dropped_cites_idea = {
        **packet_idea["target"],
        "evidence_ids": ["ev-1"],
    }
    with pytest.raises(FrameworkError) as exc_cite:
        validate_author_payload("idea", dropped_cites_idea, packet_idea)
    assert exc_cite.value.code == "design_preservation_violated"
    assert exc_cite.value.diagnostics["correctable"] is True

    # 2. Method multi-paper grounding requirement when >=2 papers supplied
    packet_method = {
        "design_oversight_protocol": "research-design/v4",
        "evidence": [
            {"evidence_id": "ev-seed", "paper_id": "paper-seed"},
            {"evidence_id": "ev-near", "paper_id": "paper-nearest"},
        ],
        "topic": {"scope_rq_ids": ["rq-1"]},
    }
    single_paper_method = {
        "title": "Spectral KV Method",
        "steps": ["Step 1: Estimate rank via randomized SVD on prefill keys.", "Step 2: Allocate per-head cache slots."],
        "validation": ["Compare against uniform H2O and SnapKV under equal total VRAM including SVD probe buffers."],
        "risks": ["SVD overhead on short prompts."],
        "required_evidence": ["ev-seed"],
    }
    with pytest.raises(FrameworkError) as exc_mp:
        validate_author_payload("method", single_paper_method, packet_method)
    assert exc_mp.value.code == "design_preservation_violated"
    assert exc_mp.value.diagnostics["correctable"] is True

    grounded_method = {**single_paper_method, "required_evidence": ["ev-seed", "ev-near"]}
    assert set(validate_author_payload("method", grounded_method, packet_method)["required_evidence"]) == {"ev-seed", "ev-near"}

    # 3. ExperimentPlan GPU-hour ceiling & quantitative contrasting falsification
    assert extract_gpu_hour_ceiling({"user_constraints": ["Total compute budget <= 200 GPU-hours on A100."]}) == 200.0
    plan_packet = {
        "design_oversight_protocol": "research-design/v4",
        "mandate_version": "mandate-1",
        "upstream": [{"kind": "proposal", "version_id": "prop-1"}],
        "experimental_materials": {"target_rq_ids": ["rq-1"]},
        "topic": {
            "scope_rq_ids": ["rq-1"],
            "user_constraints": ["Total compute must stay within 200 GPU-hours including baselines."],
        },
        "evidence": [],
    }
    base_plan = {
        "proposal_version_id": "prop-1",
        "mandate_version": "mandate-1",
        "rq_ids": ["rq-1"],
        "purpose": "confirmatory",
        "objective": "Evaluate spectral per-head KV allocation against equal-VRAM baselines.",
        "hypothesis": "Spectral rank allocation increases multi-turn retrieval accuracy by >= 6.0% over SnapKV at 20% cache.",
        "alternative_explanations": ["Latency or auxiliary SVD FLOPs explain the effective throughput difference."],
        "conditions": ["full_kv", "snapkv_matched_vram", "spectral_kv_with_svd_flops_counted"],
        "falsification": "Refuted if accuracy improvement over SnapKV is <= 1.5% (one-sided bootstrap p >= 0.05) or total latency exceeds 1.10x.",
        "independent_unit": "conversation_id",
        "sampling_plan": "500 multi-turn conversations from SCBench.",
        "sample_size_rationale": "80% power at alpha=0.05 for 3% effect.",
        "units": ["conv-1", "conv-2"],
        "randomization": "Fixed pre-specified seeds across all arms.",
        "seeds": [42, 43, 44],
        "protocol": [{"node_id": "eval_run", "kind": "compute", "purpose": "Run matched VRAM benchmark"}],
        "analysis": {
            "estimand": "Paired accuracy difference",
            "metrics": ["exact_match_accuracy", "total_wall_clock_ms"],
            "independent_unit": "conversation_id",
            "aggregation": "Mean across conversations",
            "missing_rule": "error",
            "uncertainty_method": "Paired bootstrap 95% CI",
            "interpretation_rules": ["Support requires >= 6.0% gain with 95% CI > 1.5%."],
        },
        "resource_requirements": {"compute": [{"minimum": {"gpus": 2, "gpu_hours": 120}}]},
        "stop_conditions": ["Abort if OOM occurs on 80GB A100."],
        "decision_rules": ["Confirm hypothesis if delta >= 6.0% and p < 0.05; refute if delta <= 1.5%."],
    }
    assert validate_author_payload("experiment_plan", base_plan, plan_packet)["proposal_version_id"] == "prop-1"

    over_budget_plan = deepcopy(base_plan)
    over_budget_plan["resource_requirements"] = {"compute": [{"minimum": {"gpus": 4, "gpu_hours": 260}}]}
    with pytest.raises(FrameworkError) as exc_gpu:
        validate_author_payload("experiment_plan", over_budget_plan, plan_packet)
    assert exc_gpu.value.diagnostics["correctable"] is True
    assert exc_gpu.value.diagnostics["failures"][0]["field_path"] == "resource_requirements"

    vague_falsifier_plan = deepcopy(base_plan)
    vague_falsifier_plan["falsification"] = "The hypothesis is falsified if our method performs poorly compared to baselines."
    with pytest.raises(FrameworkError) as exc_vague:
        validate_author_payload("experiment_plan", vague_falsifier_plan, plan_packet)
    assert exc_vague.value.diagnostics["correctable"] is True
    assert exc_vague.value.diagnostics["failures"][0]["field_path"] == "falsification"

    mirror_falsifier_plan = deepcopy(base_plan)
    mirror_falsifier_plan["falsification"] = (
        "Spectral rank allocation fails to increase multi-turn retrieval accuracy by >= 6.0% over SnapKV at 20% cache."
    )
    with pytest.raises(FrameworkError) as exc_mirror:
        validate_author_payload("experiment_plan", mirror_falsifier_plan, plan_packet)
    assert exc_mirror.value.diagnostics["correctable"] is True

    # Emergency closing draft bypasses strict v4 gate without blocking
    closing_packet = {**plan_packet, "plan_completion": {"protocol": "plan-completion/v1"}}
    validate_preservation("experiment_plan", over_budget_plan, closing_packet)


def test_guidance_v7_and_author_system_selection_and_supplementary_offer_binding():
    assert validate_version(GROUNDED_VERSION) == "goal-context/v7"
    prompt_v7 = system_prompt({}, GROUNDED_VERSION)
    prompt_v6 = system_prompt({}, RECOVERY_VERSION)
    assert "[open-pdf]" in prompt_v7 and "counterexample queries" in prompt_v7
    assert "[open-pdf]" not in prompt_v6

    assert author_system_for_packet({"design_oversight_protocol": "research-design/v3"}) == AUTHOR_SYSTEM
    assert author_system_for_packet({"design_oversight_protocol": "research-design/v4"}) == GROUNDED_AUTHOR_SYSTEM

    # Verify compile_selection requires supplementary_evidence_ids on v4 Method when available
    view = {
        "observation_id": "obs-supp",
        "scientific_snapshot_token": "tok-supp",
        "offer_contract_version": "offer-input/v3",
        "mandate": {
            "version_id": "m-supp",
            "active": True,
            "allowed_actions": ["inspect", "author_artifact", "request_user_input"],
            "allowed_artifact_kinds": ["idea", "method", "proposal"],
            "idea_portfolio": {"protocol": "candidate-comparison/v2", "oversight_protocol": "research-design/v4"},
        },
        "research": {
            "topic_contract": {"version_id": "tc-1", "payload": {"scope_rq_ids": ["rq-1"], "questions": [{"rq_id": "rq-1", "question": "Q1"}]}},
            "selection_revision": 1,
            "current_selection": {"version_id": "idea-1"},
            "artifacts": [
                {"version_id": "idea-1", "artifact_id": "art-idea-1", "kind": "idea", "dependencies": [], "eligibility": {"qualification": "eligible"}},
            ],
        },
        "idea_portfolio": {
            "protocol": "candidate-comparison/v2",
            "comparison_performed": True,
            "selected_candidate_valid": True,
            "eligible_version_ids": ["idea-1"],
            "selectable_version_id": "idea-1",
            "candidates": [{"version_id": "idea-1", "lineage_id": "lin-1", "qualification": "eligible", "review_completed": True}],
        },
        "problems": [{"problem_id": "prob-1", "family_id": "fam-1", "status": "open", "question": "Test problem"}],
        "families": [{"family_id": "fam-1", "version_ids": ["idea-1"], "active": True}],
        "staged_documents": [{"document_sha256": "f" * 64, "title": "Seed Survey", "processed": True, "exists": True}],
        "source_states": [
            {"paper_id": "paper-seed", "document_sha256": "f" * 64, "title": "Seed Survey", "sections": []},
            {"paper_id": "paper-near", "document_sha256": "e" * 64, "title": "Nearest ArXiv Work", "sections": []},
        ],
        "evidence": [
            {"evidence_id": "ev-seed", "paper_id": "paper-seed", "claim": "Seed claim"},
            {"evidence_id": "ev-near", "paper_id": "paper-near", "claim": "Nearest work claim"},
        ],
        "budget": {"remaining_microusd": 1_000_000, "available_microusd": 1_000_000, "limit_microusd": 2_000_000},
    }
    method_offer = next(
        o for o in offers_from_view(view)
        if o.action == "author_artifact" and o.artifact_kind == "method" and o.operation == "create"
    )
    assert method_offer.enabled
    assert method_offer.parameters.get("supplementary_evidence_ids") == ["ev-near"]
    seed_alias = next(k for k, v in method_offer.catalog.items() if v.get("id") == "ev-seed")
    near_alias = next(k for k, v in method_offer.catalog.items() if v.get("id") == "ev-near")
    prob_alias = next(k for k, v in method_offer.catalog.items() if v.get("id") == "prob-1")

    with pytest.raises(FrameworkError) as exc_sel:
        compile_selection(
            method_offer,
            OfferSelection(
                offer_id=method_offer.offer_id,
                reason="Draft method",
                research_task={
                    "problem_refs": [prob_alias],
                    "evidence_refs": [seed_alias],
                    "change": "Create method",
                    "approach": "Design steps",
                    "expected_information": "Testable protocol",
                },
            ),
        )
    assert exc_sel.value.diagnostics["failures"][0]["correctable"] is True

    valid_decision = compile_selection(
        method_offer,
        OfferSelection(
            offer_id=method_offer.offer_id,
            reason="Draft method grounded in seed and nearest work",
            research_task={
                "problem_refs": [prob_alias],
                "evidence_refs": [seed_alias, near_alias],
                "change": "Create method",
                "approach": "Design steps",
                "expected_information": "Testable protocol",
            },
        ),
    )
    assert set(valid_decision.evidence_refs) == {"ev-seed", "ev-near"}

    # Verify novelty_search offer reserves paid action budget under v4 while preserving 0 under v3
    view_ns_v4 = {
        **view,
        "mandate": {
            **view["mandate"],
            "allowed_actions": ["inspect", "seek_evidence", "author_artifact", "request_user_input"],
        },
        "idea_portfolio": {
            **view["idea_portfolio"],
            "novelty_search_remaining": {"lin-1": 2},
        },
    }
    ns_offer_v4 = next(
        o for o in offers_from_view(view_ns_v4)
        if o.action == "seek_evidence" and o.operation == "novelty_search"
    )
    assert ns_offer_v4.enabled
    assert ns_offer_v4.budget_microusd == 1_000_000

    view_ns_v3 = {
        **view_ns_v4,
        "mandate": {
            **view_ns_v4["mandate"],
            "idea_portfolio": {"protocol": "candidate-comparison/v2", "oversight_protocol": "research-design/v3"},
        },
    }
    ns_offer_v3 = next(
        o for o in offers_from_view(view_ns_v3)
        if o.action == "seek_evidence" and o.operation == "novelty_search"
    )
    assert ns_offer_v3.budget_microusd == 0


def test_review_reference_completion_nested_route_const_projection():
    from edara.framework.execution.output_contract import OutputContract, decode_output

    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["additions"],
        "properties": {
            "additions": {
                "type": "array",
                "minItems": 1,
                "maxItems": 1,
                "items": {
                    "oneOf": [
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["criterion", "route"],
                            "properties": {
                                "criterion": {"const": "route:rubric:prb-01"},
                                "route": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["criterion", "action", "responsible_version", "affected_fields", "conflict_refs", "reason"],
                                    "properties": {
                                        "criterion": {"const": "rubric:prb-01"},
                                        "action": {"enum": ["upstream_change", "plan_local"]},
                                        "responsible_version": {"const": "rv-idea-1"},
                                        "affected_fields": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                                        "conflict_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                                        "reason": {"type": "string", "minLength": 3},
                                    },
                                },
                            },
                        }
                    ]
                },
            }
        },
    }
    contract = OutputContract(
        role="output_correction",
        schema=schema,
        semantic_validator="review-reference-completion/v1",
    )
    raw = {
        "additions": [
            {
                "criterion": "route:rubric:prb-01",
                "route": {
                    "action": "upstream_change",
                    "affected_fields": ["experiment"],
                    "conflict_refs": ["packet:/upstream/1/payload/experiment"],
                    "reason": "Checkpoint mismatch with upstream Idea.",
                },
            }
        ]
    }
    decoded = decode_output(raw, contract)
    route = decoded["payload"]["additions"][0]["route"]
    assert route["criterion"] == "rubric:prb-01"
    assert route["responsible_version"] == "rv-idea-1"


def test_candidate_evidence_v5_compacts_large_multi_paper_packet():
    from edara.framework.policy.candidate_evidence import COMPACT_V4_PROTOCOL, COMPACT_V5_PROTOCOL, _compact_v5_projection

    synthetic_v4 = {
        "protocol": COMPACT_V4_PROTOCOL,
        "scientific_acceptance": False,
        "closure_sha256": "a" * 64,
        "checklist": [
            {"criterion": "source:ev-1:applicability", "atom_id": "ev-1", "dimension": "applicability", "allowed_evidence_ids": ["ev-1", "ev-2"]},
        ],
        "source_library": {
            f"ev-{i}": {
                "evidence_id": f"ev-{i}",
                "paper_id": f"paper-{i}",
                "claim": f"Claim {i}",
                "quote": "Q" * 500,
                "raw_sha256": "b" * 64,
                "text_sha256": "c" * 64,
                "quote_start": 10,
                "quote_end": 510,
            }
            for i in range(1, 50)
        },
        "work_library": {
            f"w{i}": {"title": f"Work {i}", "abstract": "A" * 280, "external_id": f"ext-{i}"}
            for i in range(1, 40)
        },
        "dependencies": [
            {
                "target": {"atom_id": "ev-1"},
                "source": {"source_ref": "ev-1"},
                "allowed_evidence_ids": ["ev-1", "ev-2"],
                "related_records": [
                    {"relation_id": f"rel-{i}", "evidence_id": f"ev-{(i % 5) + 1}", "relation": "contradicts" if i == 20 else "supports", "reason": "R" * 350, "scientific_acceptance": False}
                    for i in range(25)
                ],
                "exploration": {
                    "assessments": [
                        {"assessment_ref": f"ass-{i}", "evidence_id": "ev-2", "actual_relation": "contradicts" if i == 19 else "supports", "reason": "S" * 350, "job_id": "job-1", "target_sha256": "d" * 64}
                        for i in range(25)
                    ],
                    "facts": [],
                    "queries": [
                        {"query": f"q-{q}", "works": [{"work_ref": f"w{k}"} for k in range(1, 15)]}
                        for q in range(10)
                    ],
                    "limitations": [],
                },
            }
        ],
    }
    v5 = _compact_v5_projection(synthetic_v4)
    assert v5["protocol"] == COMPACT_V5_PROTOCOL
    assert len(json.dumps(v5)) < len(json.dumps(synthetic_v4)) * 0.35
    dep = v5["dependencies"][0]
    assert dep["related_records_total_count"] == 25
    assert len(dep["related_records"]) == 8
    # Counterevidence prioritized to index 0
    assert dep["related_records"][0]["relation"] == "contradicts"
    assert dep["exploration"]["assessments_total_count"] == 25
    assert dep["exploration"]["assessments"][0]["actual_relation"] == "contradicts"
    assert "ev-1" in v5["source_library"] and "ev-2" in v5["source_library"]
    assert "ev-49" not in v5["source_library"]
    assert "raw_sha256" not in v5["source_library"]["ev-1"]


def test_captured_http_error_projected_as_unavailable_under_panel_resilience(tmp_path):
    from edara.framework.execution.store import transaction
    from edara.framework.p1a.db import Database
    from edara.framework.research.reviews import _captured_http_error

    db = Database(tmp_path / "http401.db")
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE execution_raw_responses (raw_id TEXT PRIMARY KEY, operation_id TEXT, raw_json TEXT)"
        )
        db.conn.execute(
            "INSERT INTO execution_raw_responses VALUES ('raw-1', 'call-401', ?)",
            (json.dumps({"status_code": 401, "body_base64": "e30="}),),
        )
        db.conn.execute(
            "INSERT INTO execution_raw_responses VALUES ('raw-2', 'call-200', ?)",
            (json.dumps({"status_code": 200, "body_base64": "e30="}),),
        )
    assert _captured_http_error(db.conn, ["call-401"]) is True
    assert _captured_http_error(db.conn, ["call-200"]) is False
    assert _captured_http_error(db.conn, []) is False
    db.close()


def test_retained_panel_resilience_rejection_keeps_hold_without_blocking_unresolved(tmp_path, monkeypatch):
    from edara.framework.execution import retained_liabilities
    from edara.framework.execution.store import transaction
    from edara.framework.p1a.db import Database
    from edara.framework.research.reviews import PANEL_RESILIENCE_PROTOCOL

    db = Database(tmp_path / "panel_retained.db")
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE research_review_bundles (bundle_id TEXT PRIMARY KEY, policy_json TEXT)"
        )
        db.conn.execute(
            "CREATE TABLE research_review_attempts (attempt_id TEXT PRIMARY KEY, bundle_id TEXT, job_id TEXT, call_ids_json TEXT)"
        )
        db.conn.execute(
            "INSERT INTO research_review_bundles VALUES ('rrb-1', ?)",
            (json.dumps({"panel_resilience": PANEL_RESILIENCE_PROTOCOL}),),
        )
        db.conn.execute(
            "INSERT INTO research_review_attempts VALUES ('rra-3', 'rrb-1', 'job-rra-3', ?)",
            (json.dumps(["call-401"]),),
        )

    fake_op = {
        "operation_id": "call-401",
        "job_id": "job-rra-3",
        "profile": {},
        "request": {"output_contract": {"role": "research_reviewer"}},
        "attempts": [
            {
                "number": 1,
                "transport_status": "response_captured",
                "billing_status": "billing_unknown",
                "quote_microusd": 108156,
                "held_microusd": 108156,
            }
        ],
        "raw": {
            "raw_id": "raw-401",
            "raw_json": json.dumps({"status_code": 401, "body_base64": "e30="}),
        },
        "processing": {
            "raw_id": "raw-401",
            "status": "invalid",
            "error_code": "provider_http_error",
            "result_json": None,
        },
    }

    monkeypatch.setattr(
        "edara.framework.research.reviews.evaluate_bundle",
        lambda conn, bundle_id: {
            "bundle_id": bundle_id,
            "review_completed": True,
            "panel_degradation": {
                "protocol": PANEL_RESILIENCE_PROTOCOL,
                "mode": "degraded_quorum",
                "failed_seats": [{"attempt_id": "rra-3", "status": "unavailable"}],
            },
        },
    )
    assert retained_liabilities.retained_panel_resilience_rejection(db.conn, fake_op) is True

    # If the review bundle has NOT completed, the HTTP 401 liability remains blocking.
    monkeypatch.setattr(
        "edara.framework.research.reviews.evaluate_bundle",
        lambda conn, bundle_id: {"bundle_id": bundle_id, "review_completed": False},
    )
    assert retained_liabilities.retained_panel_resilience_rejection(db.conn, fake_op) is False

    # If an attempt is still outcome_unknown / in-flight, it is never exempted.
    monkeypatch.setattr(
        "edara.framework.research.reviews.evaluate_bundle",
        lambda conn, bundle_id: {
            "bundle_id": bundle_id,
            "review_completed": True,
            "panel_resilience": {
                "protocol": PANEL_RESILIENCE_PROTOCOL,
                "mode": "standby_failover",
                "failed_seats": [{"attempt_id": "rra-3", "status": "unavailable"}],
            },
        },
    )
    assert retained_liabilities.retained_panel_resilience_rejection(db.conn, fake_op) is True
    inflight_op = {
        **fake_op,
        "attempts": [{**fake_op["attempts"][0], "transport_status": "outcome_unknown"}],
    }
    assert retained_liabilities.retained_panel_resilience_rejection(db.conn, inflight_op) is False
    db.close()


def test_bounded_decision_v3_multi_paper_compaction_shrinks_reopen_and_author_basis():
    from edara.framework.policy.observation_projection import compact_bounded_decision_v2

    obs = {
        "research": {
            "artifacts": [
                {"version_id": "rv-plan", "kind": "experiment_plan", "evidence_refs": ["ev-0", "ev-1"], "payload": {}}
            ]
        },
        "plan_reopen_candidates": [
            {"trigger_ref": f"dt-{i}", "trigger_kind": "evidence", "target_version": "rv-idea", "summary": "X" * 350, "source_sha256": "a" * 64}
            for i in range(300)
        ],
        "search_obligations": {
            "author_basis": {
                "evidence": {
                    f"ev-{i}": {"evidence_id": f"ev-{i}", "ready": True, "status": "ready", "blob": "Y" * 500}
                    for i in range(150)
                }
            },
            "atoms": {
                "targets": [{"atom_id": f"at-{i}", "completed": True, "blob": "Z" * 200} for i in range(40)]
            },
        },
        "evidence": [
            {"evidence_id": f"ev-{i}", "claim": "C" * 350, "kind": "finding", "paper_id": "p1", "section_id": "s1", "status": "admitted"}
            for i in range(160)
        ],
        "atom_evidence_needs": [
            {"target": {"atom_id": f"at-{i}"}, "status": "done", "closed": True, "history": [{"job_id": f"j-{i}", "result": {"notes": "N" * 400}}]}
            for i in range(20)
        ],
    }
    v2_bytes = len(json.dumps(compact_bounded_decision_v2(json.loads(json.dumps(obs)), multi_paper=False)))
    v3_obs = compact_bounded_decision_v2(json.loads(json.dumps(obs)), multi_paper=True)
    v3_bytes = len(json.dumps(v3_obs))
    assert v3_bytes < v2_bytes * 0.25
    assert v3_obs["plan_reopen_candidates_total_count"] == 300
    assert len(v3_obs["plan_reopen_candidates"]) == 12
    assert v3_obs["search_obligations"]["author_basis"]["evidence_count"] == 150
    assert v3_obs["search_obligations"]["author_basis"]["evidence"] == {}
    assert v3_obs["evidence_total_count"] == 160
    assert len(v3_obs["evidence"]) == 96
    kept_ids = {item["evidence_id"] for item in v3_obs["evidence"]}
    assert "ev-0" in kept_ids and "ev-1" in kept_ids


def test_supplementary_paper_soft_cap_blocks_read_source_and_preserves_replay():
    base_view = {
        "observation_id": "obs-cap",
        "scientific_snapshot_token": "tok-cap",
        "mandate": {
            "version_id": "m-cap",
            "active": True,
            "allowed_actions": ["inspect", "admit_evidence", "request_user_input"],
            "idea_portfolio": {"protocol": "candidate-comparison/v2", "oversight_protocol": "research-design/v4"},
        },
        "idea_portfolio": {"protocol": "candidate-comparison/v2", "supplementary_admitted_count": 10},
        "research": {"topic_contract": {"version_id": "tc-1"}, "selection_revision": 0, "artifacts": []},
        "budget": {"remaining_microusd": 1_000_000, "available_microusd": 1_000_000, "limit_microusd": 2_000_000},
        "literature_hits": [
            {"hit_id": "hit-open-1", "title": "Paper One", "url": "https://arxiv.org/abs/2406.15786", "source": "arxiv"},
        ],
    }
    # Without max_supplementary_papers configured, offer remains enabled (v1-v21 replay invariance).
    unconfigured = [o for o in offers_from_view(base_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert len(unconfigured) == 1 and unconfigured[0].enabled is True
    assert unconfigured[0].blocking_reasons == ()

    # With max_supplementary_papers=10 and 10 admitted papers, read_source is softly blocked.
    capped_view = deepcopy(base_view)
    capped_view["mandate"]["idea_portfolio"]["max_supplementary_papers"] = 10
    capped = [o for o in offers_from_view(capped_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert len(capped) == 1 and capped[0].enabled is False
    assert "supplementary_paper_soft_cap_reached" in capped[0].blocking_reasons

    # When below cap (9 < 10), read_source remains enabled.
    below_view = deepcopy(capped_view)
    below_view["idea_portfolio"]["supplementary_admitted_count"] = 9
    below = [o for o in offers_from_view(below_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert len(below) == 1 and below[0].enabled is True

    # When an active review repair routing explicitly demands evidence_search, soft cap yields.
    routed_view = deepcopy(capped_view)
    routed_view["plan_repair_routing"] = {"priority_action": "evidence_search"}
    routed = [o for o in offers_from_view(routed_view) if o.action == "admit_evidence" and o.operation == "read_source"]
    assert len(routed) == 1 and routed[0].enabled is True

    # Config schema preserves exclude_if=None for replay compatibility.
    cfg_none = comparison.CandidateComparisonConfig(protocol="candidate-comparison/v2", oversight_protocol="research-design/v4")
    assert "max_supplementary_papers" not in cfg_none.model_dump(mode="json")
    cfg_ten = comparison.CandidateComparisonConfig(
        protocol="candidate-comparison/v2",
        oversight_protocol="research-design/v4",
        max_supplementary_papers=10,
    )
    assert cfg_ten.model_dump(mode="json")["max_supplementary_papers"] == 10


def test_v22_blocker_fixes_gap_id_deadlock_supervision_protocol_sort_and_multi_error():
    from edara.framework.policy.author_contract import IDEA_AUTHOR_CONTRACT, idea_output_schema
    from edara.framework.policy.supervision import evidence_stagnation

    # 1. Idea revision with new Policy-delegated motivation gap_id must not deadlock
    packet_idea = {
        "author_contract_version": IDEA_AUTHOR_CONTRACT,
        "design_oversight_protocol": "research-design/v4",
        "design_preservation_protocol": "design-preservation/v1",
        "evidence": [
            {"evidence_id": "ev-1", "paper_id": "paper-1"},
            {"evidence_id": "ev-2", "paper_id": "paper-2"},
        ],
        "materials": [{"kind": "gap", "id": "gap-new-delegated"}],
        "topic": {"scope_rq_ids": ["rq-1"]},
        "target": {
            "title": "Dual-Gate Calibration",
            "gap_id": "gap-old-parent",
            "operator": "substitute",
            "mechanism": (
                "Compute calibrated per-layer uncertainty gates over streaming visual tokens and route "
                "high-entropy frames through a fixed-memory residual refinement buffer."
            ),
            "prediction": "Improves long-horizon accuracy by >= 6% under matched FLOPs.",
            "falsifier": "Refuted if accuracy gain is < 2% or p >= 0.05 under matched FLOPs.",
            "evidence_ids": ["ev-1", "ev-2"],
            "rq_ids": ["rq-1"],
        },
    }
    schema = idea_output_schema(packet_idea)
    assert schema["properties"]["gap_id"] == {"type": "string", "enum": ["gap-new-delegated"]}
    revised = {**packet_idea["target"], "gap_id": "gap-new-delegated"}
    assert validate_author_payload("idea", revised, packet_idea)["gap_id"] == "gap-new-delegated"

    # Dropping/hallucinating gap_id outside delegated materials still fails cleanly
    with pytest.raises(FrameworkError):
        validate_author_payload("idea", {**packet_idea["target"], "gap_id": "gap-hallucinated"}, packet_idea)

    # 2. Supervision must credit seek_evidence auto_admitted_papers and atom-evidence members
    base_obs = {
        "research": {"artifacts": []},
        "problems": [],
        "allowed": [],
        "evidence_bindings": {"ev-seed": "admitted"},
        "evidence": [{"evidence_id": "ev-seed", "paper_id": "p-seed"}],
    }
    next_obs = {
        **base_obs,
        "evidence": [
            {"evidence_id": "ev-seed", "paper_id": "p-seed"},
            {"evidence_id": "ev-auto-1", "paper_id": "p-auto-1"},
        ],
    }
    progress_records = [
        {
            "action": "seek_evidence",
            "observation": base_obs,
            "decision": {"action": "seek_evidence", "parameters": {"novelty_lineage_id": "lin-1", "queries": ["q1"]}},
            "result": {"status": "done", "auto_admitted_papers": [{"paper_id": "p-auto-1", "evidence_count": 4}]},
        },
        {
            "action": "seek_evidence",
            "observation": next_obs,
            "decision": {"action": "seek_evidence", "parameters": {"novelty_lineage_id": "lin-1", "queries": ["q2"]}},
            "result": {"status": "done", "auto_admitted_papers": [{"paper_id": "p-auto-2", "evidence_count": 3}]},
        },
        {
            "action": "seek_evidence",
            "observation": next_obs,
            "decision": {"action": "seek_evidence", "parameters": {"novelty_lineage_id": "lin-1", "queries": ["q3"]}},
            "result": {"status": "done", "auto_admitted_papers": [{"paper_id": "p-auto-3", "evidence_count": 2}]},
        },
        {
            "action": "seek_evidence",
            "observation": next_obs,
            "decision": {"action": "seek_evidence", "parameters": {"members": [{"evidence_target": {"need_id": "n-1", "atom_id": "ev-seed"}}]}},
            "result": {"status": "done", "members": [{"evidence_target": {"atom_id": "ev-seed"}, "new_fact_count": 5}]},
        },
        {
            "action": "seek_evidence",
            "observation": next_obs,
            "decision": {"action": "seek_evidence", "parameters": {"members": [{"evidence_target": {"need_id": "n-1", "atom_id": "ev-seed"}}]}},
            "result": {"status": "done", "members": [{"evidence_target": {"atom_id": "ev-seed"}, "new_fact_count": 4}]},
        },
    ]
    assert evidence_stagnation(progress_records, next_obs) is None

    # Empty non-progress searches on the same obligation still trigger stagnation
    stalled_records = [
        {
            "action": "seek_evidence",
            "observation": base_obs,
            "decision": {"action": "seek_evidence", "parameters": {"novelty_lineage_id": "lin-empty", "queries": [f"q{i}"]}},
            "result": {"status": "done", "auto_admitted_papers": []},
        }
        for i in range(4)
    ]
    stagnated = evidence_stagnation(stalled_records, base_obs)
    assert stagnated is not None and stagnated["code"] == "evidence_progress_unconfirmed"

    # 3. ExperimentPlan strips accidental data resource_id deps, toposorts acyclic DAG, and aggregates multiple errors
    plan_packet = {
        "design_oversight_protocol": "research-design/v4",
        "mandate_version": "mandate-1",
        "upstream": [{"kind": "proposal", "version_id": "prop-1"}],
        "experimental_materials": {"target_rq_ids": ["rq-1"]},
        "topic": {"scope_rq_ids": ["rq-1"]},
        "evidence": [],
    }
    raw_plan = {
        "proposal_version_id": "prop-1",
        "mandate_version": "mandate-1",
        "rq_ids": ["rq-1"],
        "purpose": "confirmatory",
        "objective": "Evaluate matched-compute streaming operator against baselines.",
        "hypothesis": "Structured gating improves event detection F1 by >= 5.0% over uniform baseline.",
        "alternative_explanations": ["Extra wall-clock compute accounts for the F1 shift."],
        "conditions": ["baseline_matched_flops", "structured_gating"],
        "falsification": "Refuted if F1 gain is <= 1.5% (paired bootstrap p >= 0.05) under matched FLOPs.",
        "independent_unit": "sequence_id",
        "sampling_plan": "200 disjoint test sequences.",
        "sample_size_rationale": "90% power at alpha=0.05 for 5% F1 lift.",
        "units": ["seq-1", "seq-2"],
        "randomization": "Fixed seeds across arms.",
        "seeds": [1, 2, 3],
        "data": [
            {"resource_id": "data-prep-license", "content_hash": "a" * 64, "consumer": "executor", "purpose": "Dataset checksum verification"}
        ],
        "protocol": [
            {"node_id": "run_eval", "kind": "compute", "purpose": "Evaluate all arms", "dependencies": ["prepare_splits", "data-prep-license"]},
            {"node_id": "prepare_splits", "kind": "compute", "purpose": "Freeze sequence splits", "dependencies": ["data-prep-license"]},
        ],
        "analysis": {
            "estimand": "Paired F1 difference",
            "metrics": ["macro_f1"],
            "independent_unit": "sequence_id",
            "aggregation": "Mean over sequences",
            "missing_rule": "error",
            "uncertainty_method": "Paired bootstrap 95% CI",
            "interpretation_rules": ["Confirm if gain >= 5.0% and lower 95% CI > 1.5%."],
        },
        "resource_requirements": {"compute": [{"minimum": {"gpus": 2, "gpu_hours": 60}}]},
        "stop_conditions": ["Abort if calibration checksum fails."],
        "decision_rules": ["Confirm if delta >= 5.0% and p < 0.05; refute if delta <= 1.5%."],
    }
    normalized = validate_author_payload("experiment_plan", raw_plan, plan_packet)
    assert [n["node_id"] for n in normalized["protocol"]] == ["prepare_splits", "run_eval"]
    assert normalized["protocol"][0]["dependencies"] == []
    assert normalized["protocol"][1]["dependencies"] == ["prepare_splits"]

    # Multiple errors (mismatched analysis unit + unknown protocol dep) are aggregated in one pass
    multi_err_plan = deepcopy(raw_plan)
    multi_err_plan["analysis"]["independent_unit"] = "wrong_unit"
    multi_err_plan["protocol"] = [
        {"node_id": "run_eval", "kind": "compute", "purpose": "Evaluate all arms", "dependencies": ["nonexistent_node"]},
    ]
    with pytest.raises(FrameworkError) as exc_multi:
        validate_author_payload("experiment_plan", multi_err_plan, plan_packet)
    failures = exc_multi.value.diagnostics["failures"]
    rule_ids = {f["rule_id"] for f in failures}
    assert rule_ids == {"plan_analysis_unit", "plan_protocol_dependencies"}
    assert all(f["correctable"] for f in failures)


def test_v4_deterministic_portfolio_routing_inspect_trimming_and_v8_guidance(research):
    from edara.framework.policy.author_review import _choose_v4_portfolio, verified_route
    from edara.framework.policy.guidance import NOVELTY_VERSION
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.execution.store import transaction

    # 1. goal-context/v8 keeps v7 prefix and adds Track A / Track B + same-domain + concise prose guidance
    assert validate_version(NOVELTY_VERSION) == "goal-context/v8"
    p7 = system_prompt({}, GROUNDED_VERSION)
    p8 = system_prompt({}, NOVELTY_VERSION)
    assert p8.startswith(p7)
    assert "Track A" in p8 and "Track B" in p8 and "same-domain" in p8

    # 2. v4 offers trim redundant inspect when progression offers are enabled and pagination is absent
    base_v4_view = {
        "observation_id": "obs-trim",
        "scientific_snapshot_token": "tok-trim",
        "offer_contract_version": "offer-input/v3",
        "mandate": {
            "version_id": "m-trim",
            "active": True,
            "allowed_actions": ["inspect", "author_artifact", "request_user_input"],
            "allowed_artifact_kinds": ["idea"],
            "idea_portfolio": {"protocol": "candidate-comparison/v2", "oversight_protocol": "research-design/v4"},
        },
        "research": {
            "topic_contract": {"version_id": "tc-1", "payload": {"scope_rq_ids": ["rq-1"], "questions": [{"rq_id": "rq-1", "question": "Q1"}]}},
            "selection_revision": 0,
            "artifacts": [],
        },
        "problems": [{"problem_id": "prob-1", "family_id": "topic", "status": "open", "question": "Q1"}],
        "evidence": [{"evidence_id": "ev-1", "paper_id": "p-1", "claim": "Claim 1"}],
        "evidence_bindings": {"ev-1": "admitted"},
        "budget": {"remaining_microusd": 1_000_000, "available_microusd": 1_000_000, "limit_microusd": 2_000_000},
    }
    v4_offers = offers_from_view(base_v4_view)
    assert any(o.enabled and o.action == "author_artifact" for o in v4_offers)
    assert not any(o.action == "inspect" for o in v4_offers)

    paginated_v4 = deepcopy(base_v4_view)
    paginated_v4["pagination"] = {"evidence": {"next_cursor": "10", "limit": 10}}
    assert any(o.action == "inspect" for o in offers_from_view(paginated_v4))

    v3_view = deepcopy(base_v4_view)
    v3_view["mandate"]["idea_portfolio"]["oversight_protocol"] = "research-design/v3"
    assert any(o.action == "inspect" for o in offers_from_view(v3_view))

    # 3. Deterministic _choose_v4_portfolio routes compare_candidates -> review_version -> select_candidate cleanly
    from edara.framework.policy.db import ensure_schema
    from edara.framework.p1a.db import now as db_now

    db, service, contract = research
    ensure_schema(db)
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(
        contract["version_id"],
        idea_portfolio={"protocol": comparison.PROTOCOL, "oversight_protocol": "research-design/v4"},
    )
    candidates(research)
    science.sync_families()
    stamp = db_now()

    def _insert_step(step_id, step_num, *, action="decide", status="deciding", decision=None):
        with transaction(db.conn):
            db.conn.execute(
                "INSERT INTO policy_steps(step_id, policy_run_id, step, idempotency_key, attempt, "
                "observation_sha256, observation_json, action, decision_json, status, cost_microusd, created_at) "
                "VALUES(?, 'run-1', ?, ?, 0, 'sha', '{}', ?, ?, ?, 0, ?)",
                (step_id, step_num, f"step:{step_num}", action, json.dumps(decision or {}), status, stamp),
            )

    _insert_step("step-cmp", 1)

    class _FakeLoop:
        def __init__(self, db_obj):
            self.db = db_obj
            self.config = {"author_review_routing": "author-review/v1"}

        def _budget(self):
            return {"available_microusd": 1_000_000}

    fake_loop = _FakeLoop(db)
    obs_cmp = snapshot(db.conn, budget_microusd=1_000_000)
    step_cmp = {"step_id": "step-cmp", "policy_run_id": "run-1", "decision_job_id": None, "audit_job_id": None}
    dec_cmp = _choose_v4_portfolio(fake_loop, step_cmp, obs_cmp)
    assert dec_cmp is not None and dec_cmp.action == "compare_candidates"
    assert verified_route(db.conn, step_cmp, dec_cmp.model_dump(mode="json")) is True

    # After comparison completes with contrast_supported, deterministic route picks review_version on top candidate
    ordered = comparison._candidate_versions(service, service.snapshot()["artifacts"])
    packet = comparison.build_packet(service, ordered)
    raw = comparison.fixture_unknown_output(packet)
    ev_id = ordered[0]["evidence"][0]["evidence_id"]
    raw["priority"][0]["novelty_status"] = "contrast_supported"
    raw["priority"][0]["evidence_refs"] = [ev_id]
    raw["priority"][0]["contribution_refs"] = ["candidate:A/payload/mechanism"]
    raw["priority"][0]["contrast_basis"] = {
        "covered_by_prior_work": "Seed baseline applies uniform weighting.",
        "new_prediction_or_test": "Adaptive gating isolates causal boundary.",
        "research_value": "Separates confound from operator effect.",
        "boundary": "Limited to bounded open-source test suite.",
    }
    _save(db, service, packet, raw)
    # Mark novelty grounding satisfied via bounded search count so review_version is next obligation
    _insert_step("step-ns-1", 2, action="seek_evidence", status="done",
                 decision={"action": "seek_evidence", "parameters": {"novelty_lineage_id": ordered[0]["lineage_id"]}})
    _insert_step("step-ns-2", 3, action="seek_evidence", status="done",
                 decision={"action": "seek_evidence", "parameters": {"novelty_lineage_id": ordered[0]["lineage_id"]}})
    _insert_step("step-rev", 4)
    obs_rev = snapshot(db.conn, budget_microusd=1_000_000)
    step_rev = {"step_id": "step-rev", "policy_run_id": "run-1", "decision_job_id": None, "audit_job_id": None}
    dec_rev = _choose_v4_portfolio(fake_loop, step_rev, obs_rev)
    assert dec_rev is not None and dec_rev.action == "review_version" and dec_rev.target_version == ordered[0]["version_id"]
    assert verified_route(db.conn, step_rev, dec_rev.model_dump(mode="json")) is True

    # After independent review passes, deterministic route picks select_candidate
    approve(db, service, ordered[0], key="v4-route-approve")
    _insert_step("step-sel", 5)
    obs_sel = snapshot(db.conn, budget_microusd=1_000_000)
    step_sel = {"step_id": "step-sel", "policy_run_id": "run-1", "decision_job_id": None, "audit_job_id": None}
    dec_sel = _choose_v4_portfolio(fake_loop, step_sel, obs_sel)
    assert dec_sel is not None and dec_sel.action == "select_candidate" and dec_sel.target_version == ordered[0]["version_id"]
    assert verified_route(db.conn, step_sel, dec_sel.model_dump(mode="json")) is True
