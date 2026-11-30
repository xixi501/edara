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
from edara.framework.research.preflight import (
    PROTOCOL as PREFLIGHT_V2_PROTOCOL,
    extract_gpu_hour_ceiling,
    validate_preflight_v2,
)
from edara.framework.policy.guidance import GROUNDED_VERSION, RECOVERY_VERSION, system_prompt, validate_version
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
    from edara.framework.scout.rerank import hybrid_rerank

    hits = [
        {"hit_id": "hit-doi", "title": "Landing Only Calibration Study", "abstract": "Calibration baseline.", "url": "https://doi.org/10.52202/085713-2883", "source": "crossref", "is_open_pdf_candidate": False},
        {"hit_id": "hit-arxiv", "title": "ArXiv Open Calibration Study", "abstract": "Calibration baseline.", "url": "https://arxiv.org/abs/2406.15786", "source": "arxiv"},
    ]
    assert is_open_pdf_candidate(hits[0]["url"], hits[0]["source"]) is False
    assert is_open_pdf_candidate(hits[1]["url"], hits[1]["source"]) is True
    ranked = hybrid_rerank("calibration baseline", hits)
    assert [item["hit_id"] for item in ranked] == ["hit-arxiv", "hit-doi"]
    assert not is_conditional("research-design/v2")
    assert is_conditional("research-design/v3") and is_conditional("research-design/v4")


def test_research_design_v4_gates_unconfirmed_candidate_and_gracefully_degrades_without_deadlock(research):
    from edara.framework.policy.bootstrap import _ensure_mandate
    from edara.framework.execution.store import transaction

    db, service, contract = research
    assert is_oversight(GROUNDED) and is_exploratory(GROUNDED) and is_conditional(GROUNDED)
    assert is_conditional(CONDITIONAL)

    mandate_v4 = _ensure_mandate(
        db.conn,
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
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
            "attempt INTEGER, observation_sha256 TEXT, observation_json TEXT, action TEXT, "
            "decision_json TEXT, status TEXT, action_job_id TEXT, cost_microusd INTEGER, created_at TEXT)"
        )
        for idx in (1, 2):
            for cand in ordered:
                db.conn.execute(
                    "INSERT INTO policy_steps(step_id, policy_run_id, action, status, action_job_id, decision_json) "
                    "VALUES(?, 'run-1', 'seek_evidence', 'done', ?, ?)",
                    (
                        f"step-ns-{cand['artifact_id']}-{idx}",
                        f"job-ns-{cand['artifact_id']}-{idx}",
                        json.dumps({
                            "action": "seek_evidence",
                            "parameters": {"novelty_lineage_id": cand["lineage_id"], "novelty_version_id": cand["version_id"]},
                        }),
                    ),
                )

    grounding_after = novelty_grounding_status(db.conn, ordered[0])
    assert grounding_after["status"] == "UNVERIFIED_EXHAUSTION"
    assert grounding_after["satisfied"] is False
    assert grounding_after["novelty_verified"] is False
    assert "degraded_after_exhaustion" not in grounding_after
    assert grounding_after["novelty_searches"] == 2
    assert grounding_after["search_exhausted"] is True

    status_after = comparison.project_status(db.conn, service, mandate_v4, service.snapshot()["artifacts"])
    assert ordered[0]["version_id"] not in status_after["eligible_version_ids"]
    assert status_after["selectable_version_id"] is None
    assert status_after["candidates"][0]["novelty_verified"] is False
    assert "[UNVERIFIED_NOVELTY_EXHAUSTION]" in status_after["candidates"][0]["badges"]
    assert status_after["exhausted"] is False  # ordered[1] review_completed is still False

    # Completing ordered[1]'s review without supplementary evidence leaves all candidates unverified -> exhausted=True
    approve(db, service, ordered[1], key="idea-b-review")
    status_all_exhausted = comparison.project_status(db.conn, service, mandate_v4, service.snapshot()["artifacts"])
    assert not status_all_exhausted["eligible_version_ids"]
    assert status_all_exhausted["selectable_version_id"] is None
    assert status_all_exhausted["exhausted"] is True

    # Admitting a genuine supplementary paper upgrades tri-state to VERIFIED_NOVEL and unlocks eligibility.
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES('paper-supp','Nearest Competing Paper','arxiv','b'*64,'supp','fake','parsed','2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES('sec-supp','paper-supp',1,'Method','Competing KV eviction method.','c'*64,'2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES('ev-supp','paper-supp','sec-supp','atom','Competing claim','{}','Competing KV eviction method.','admitted','accepted','2026-01-01T00:00:00Z')"
        )
    grounding_verified = novelty_grounding_status(db.conn, ordered[0])
    assert grounding_verified["status"] == "VERIFIED_NOVEL"
    assert grounding_verified["satisfied"] is True
    assert grounding_verified["novelty_verified"] is True
    status_verified = comparison.project_status(db.conn, service, mandate_v4, service.snapshot()["artifacts"])
    assert ordered[0]["version_id"] in status_verified["eligible_version_ids"]
    assert status_verified["selectable_version_id"] == ordered[0]["version_id"]
    assert status_verified["candidates"][0]["novelty_verified"] is True
    next_obl = next_program_obligation({
        "idea_portfolio": status_verified,
        "research_tree": {"active_version_ids": [ordered[0]["version_id"]]},
    })
    assert next_obl["action"] == "select_candidate"


def test_design_preservation_v1_hard_specs_and_correctable_diagnostics():
    # 1. Idea revision without fragile length-shrinkage rejection; multi-paper method still checks grounding.
    packet_idea = {
        "design_oversight_protocol": "research-design/v4",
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
    concise_idea = {
        **packet_idea["target"],
        "mechanism": "Allocate per-head KV budgets inversely to prefill attention effective rank.",
    }
    assert validate_author_payload("idea", concise_idea, packet_idea)["title"] == "Spectral Sink Eviction"

    # 2. Method & ExperimentPlan deterministic preflight v2 hard gates (no correctable=True loop)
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
        "dataset_split_id": "scbench-v1-test",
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
    assert validate_preflight_v2("experiment_plan", base_plan, plan_packet)["protocol"] == PREFLIGHT_V2_PROTOCOL

    over_budget_plan = deepcopy(base_plan)
    over_budget_plan["resource_requirements"] = {"compute": [{"minimum": {"gpus": 4, "gpu_hours": 260}}]}
    with pytest.raises(FrameworkError) as exc_gpu:
        validate_preflight_v2("experiment_plan", over_budget_plan, plan_packet)
    assert exc_gpu.value.code == "preflight_blocked"

    vague_falsifier_plan = deepcopy(base_plan)
    vague_falsifier_plan["falsification"] = "The hypothesis is falsified if our method performs poorly compared to baselines."
    with pytest.raises(FrameworkError) as exc_vague:
        validate_preflight_v2("experiment_plan", vague_falsifier_plan, plan_packet)
    assert exc_vague.value.code == "preflight_blocked"

    mirror_falsifier_plan = deepcopy(base_plan)
    mirror_falsifier_plan["falsification"] = (
        "Spectral rank allocation fails to increase multi-turn retrieval accuracy by >= 6.0% over SnapKV at 20% cache."
    )
    with pytest.raises(FrameworkError) as exc_mirror:
        validate_preflight_v2("experiment_plan", mirror_falsifier_plan, plan_packet)
    assert exc_mirror.value.code == "preflight_blocked"


def test_guidance_v7_and_author_system_selection_and_supplementary_grounding(research):
    from edara.framework.execution.store import transaction
    from edara.framework.policy.bootstrap import _ensure_mandate
    from edara.framework.research.design_oversight import require_novelty_search

    assert validate_version(GROUNDED_VERSION) == "goal-context/v7"
    prompt_v7 = system_prompt({}, GROUNDED_VERSION)
    prompt_v6 = system_prompt({}, RECOVERY_VERSION)
    assert "[open-pdf]" in prompt_v7 and "counterexample queries" in prompt_v7
    assert "[open-pdf]" not in prompt_v6

    assert author_system_for_packet({"design_oversight_protocol": "research-design/v3"}) == AUTHOR_SYSTEM
    assert author_system_for_packet({"design_oversight_protocol": "research-design/v4"}) == GROUNDED_AUTHOR_SYSTEM

    db, service, contract = research
    _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio={"protocol": comparison.PROTOCOL, "oversight_protocol": "research-design/v4"},
    )
    idea = candidates(research)[0]
    require_novelty_search(service, {"novelty_version_id": idea["version_id"], "novelty_lineage_id": idea["lineage_id"]})
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps (step_id TEXT PRIMARY KEY, action TEXT, action_job_id TEXT, decision_json TEXT)"
        )
        for i in (1, 2):
            db.conn.execute(
                "INSERT INTO policy_steps VALUES (?, 'seek_evidence', ?, ?)",
                (f"ns-{i}", f"job-ns-{i}", json.dumps({"parameters": {"novelty_lineage_id": idea["lineage_id"], "novelty_version_id": idea["version_id"]}})),
            )
    with pytest.raises(FrameworkError) as exc_ex:
        require_novelty_search(service, {"novelty_version_id": idea["version_id"], "novelty_lineage_id": idea["lineage_id"]})
    assert exc_ex.value.code == "novelty_search_exhausted"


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


def test_output_correction_hoists_unclosed_open_dict_trailing_keys():
    """output_correction must still hoist top-level required/optional keys trapped inside an unclosed open dict."""
    from edara.framework.execution.output_contract import OutputContract, decode_output

    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["hypothesis", "resource_requirements", "stop_conditions", "decision_rules"],
        "properties": {
            "hypothesis": {"type": "string"},
            "resource_requirements": {"type": "object", "additionalProperties": True},
            "stop_conditions": {"type": "array", "items": {"type": "string"}},
            "decision_rules": {"type": "array", "items": {"type": "string"}},
            "pilot_probe": {"type": ["object", "null"]},
        },
    }
    contract = OutputContract(
        role="output_correction",
        schema=schema,
        semantic_validator="experiment-plan-author/v1",
    )
    raw = {
        "hypothesis": "Dual-signal abstention reduces hallucination.",
        "resource_requirements": {
            "compute": {"gpu_hours": 120},
            "stop_conditions": ["Stop if budget exceeds 160 GPU-hours."],
            "decision_rules": ["Support if hallucination drops >= 5% with <= 5% over-refusal."],
            "pilot_probe": None,
        },
    }
    decoded = decode_output(raw, contract)
    assert decoded["payload"]["stop_conditions"] == ["Stop if budget exceeds 160 GPU-hours."]
    assert decoded["payload"]["decision_rules"] == ["Support if hallucination drops >= 5% with <= 5% over-refusal."]
    assert decoded["payload"]["pilot_probe"] is None
    assert decoded["payload"]["resource_requirements"] == {"compute": {"gpu_hours": 120}}
    assert any(c.get("rule") == "hoist_unclosed_open_dict" for c in decoded["changes"])


def test_reviewer_carried_limit_earlier_stage_boundary_advances_deterministically():
    """Earlier canonical stage boundaries in carried_limits[].required_by advance to the nearest allowed downstream boundary."""
    import pytest
    from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output

    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "carried_limits"],
        "properties": {
            "verdict": {"enum": ["approve", "revise", "reject"]},
            "carried_limits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "required_by"],
                    "properties": {
                        "text": {"type": "string"},
                        "required_by": {"enum": ["result_to_synthesis", "study_to_writing"]},
                    },
                },
            },
        },
    }
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="review/v1")
    raw = {
        "verdict": "approve",
        "carried_limits": [
            {"text": "Verify GPU throughput on target cluster.", "required_by": "plan_to_execution"},
        ],
    }
    decoded = decode_output(raw, contract)
    assert decoded["payload"]["carried_limits"][0]["required_by"] == "result_to_synthesis"
    assert decoded.get("recovery_protocol") == "output-carried-limit-boundary/v1"
    assert any(c.get("rule") == "carried_limit_boundary_advance" for c in decoded["changes"])

    # Unknown non-canonical strings must still be strictly rejected.
    bad = {"verdict": "approve", "carried_limits": [{"text": "x", "required_by": "sometime_later"}]}
    with pytest.raises(OutputIssue):
        decode_output(bad, contract)


def test_reviewer_top_level_criteria_wrapped_into_items_deterministically():
    """Review payloads placing exact required criteria at top level (omitting 'items') wrap cleanly without altering verdicts."""
    import pytest
    from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output

    item_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
        "properties": {
            "verdict": {"enum": ["pass", "revise", "reject"]},
            "reason": {"type": "string"},
            "evidence_ids": {"type": "array", "items": {"type": "string"}},
            "required_changes": {"type": "array", "items": {"type": "string"}},
        },
    }
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["grounding", "alignment"],
                "properties": {
                    "grounding": item_schema,
                    "alignment": item_schema,
                },
            },
            "carried_limits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "required_by"],
                    "properties": {
                        "text": {"type": "string"},
                        "required_by": {"enum": ["result_to_synthesis", "study_to_writing"]},
                    },
                },
            },
        },
    }
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="review/v1")
    unwrapped = {
        "grounding": {"verdict": "pass", "reason": "Grounded.", "evidence_ids": ["ev-1"], "required_changes": []},
        "alignment": {"verdict": "pass", "reason": "Aligned.", "evidence_ids": [], "required_changes": []},
        "carried_limits": [{"text": "Check license.", "required_by": "result_to_synthesis"}],
    }
    decoded = decode_output(unwrapped, contract)
    assert set(decoded["payload"]["items"].keys()) == {"grounding", "alignment"}
    assert decoded["payload"]["items"]["grounding"]["verdict"] == "pass"
    assert len(decoded["payload"]["carried_limits"]) == 1
    assert decoded.get("recovery_protocol") == "output-review-items-envelope/v1"
    assert any(c.get("rule") == "wrap_top_level_review_items" for c in decoded["changes"])

    # Unknown extraneous top-level keys must still be rejected.
    bad = {**unwrapped, "unexpected_hallucinated_key": {"verdict": "pass"}}
    with pytest.raises(OutputIssue):
        decode_output(bad, contract)

    # Echoed {'role', 'stage', 'payload': {'items': ...}} envelope unwraps cleanly with its own protocol version.
    enveloped = {
        "role": "research_reviewer",
        "stage": "method",
        "payload": {"items": decoded["payload"]["items"]},
    }
    decoded_env = decode_output(enveloped, contract)
    assert set(decoded_env["payload"]["items"].keys()) == {"grounding", "alignment"}
    assert decoded_env.get("recovery_protocol") == "output-payload-envelope/v1"
    assert any(c.get("rule") == "unwrap_payload_envelope" for c in decoded_env["changes"])

    # Envelope with unknown extra top-level keys must still be rejected.
    with pytest.raises(OutputIssue):
        decode_output({**enveloped, "extra_junk": 1}, contract)


def test_review_output_contract_recovers_unique_ev_typo_topic_root_and_pass_empty_lists():
    """Verify strict 1-to-1 ev-hash typo recovery, non-catalog topic root drop, and pass empty list fill without weakening grounding."""
    from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output

    allowed_refs = [
        "ev-afecf7508a3bfaf3f0011ed6",
        "ev-17d3501a98619b715d99d0b8",
        "ev-09a534475067f9de10e71a77",
        "packet:/target/payload/mechanism",
        "packet:/topic/questions/0",
    ]
    item_grounding = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
        "properties": {
            "verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
            "reason": {"type": "string"},
            "evidence_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"enum": allowed_refs}},
            "required_changes": {"type": "array", "items": {"type": "string"}},
        },
    }
    item_consistency = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
        "properties": {
            "verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
            "reason": {"type": "string"},
            "evidence_ids": {"type": "array", "uniqueItems": True, "items": {"enum": allowed_refs}},
            "required_changes": {"type": "array", "items": {"type": "string"}},
        },
    }
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["grounding", "consistency"],
                "properties": {"grounding": item_grounding, "consistency": item_consistency},
            }
        },
    }
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="review/v1")

    # 1. Exact real-world 2-char typo (GLM) + 1-char typo (Kimi) + packet:/topic/topic + omitted consistency evidence_ids on pass
    payload = {
        "items": {
            "grounding": {
                "verdict": "pass",
                "reason": "Grounded.",
                "evidence_ids": [
                    "ev-afecf7508a3bf3f0011ed6",  # 2-char drop ('af')
                    "ev-17d3501a98619b71599d0b8",  # 1-char drop ('d')
                    "packet:/topic/topic",         # non-catalog root alias alongside valid refs
                ],
                "required_changes": [],
            },
            "consistency": {
                "verdict": "pass",
                "reason": "Consistent.",
                "required_changes": [],
                # evidence_ids omitted on passing non-grounding criterion
            },
        }
    }
    decoded = decode_output(payload, contract)
    assert decoded["payload"]["items"]["grounding"]["evidence_ids"] == [
        "ev-afecf7508a3bfaf3f0011ed6",
        "ev-17d3501a98619b715d99d0b8",
    ]
    assert decoded["payload"]["items"]["consistency"]["evidence_ids"] == []
    rules = {c["rule"] for c in decoded["changes"]}
    assert {"review_unique_evidence_id_typo", "drop_noncatalog_topic_root_ref", "review_pass_empty_lists"} <= rules

    # 2. Grounding omitting evidence_ids MUST STILL FAIL because minItems=1 is enforced!
    missing_grounding_ev = {
        "items": {
            "grounding": {"verdict": "pass", "reason": "No ev.", "required_changes": []},
            "consistency": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(missing_grounding_ev, contract)

    # 3. Fabricated/hallucinated evidence_id (far edit distance) MUST STILL FAIL!
    fabricated = {
        "items": {
            "grounding": {
                "verdict": "pass",
                "reason": "Fake.",
                "evidence_ids": ["ev-deadbeefdeadbeefdeadbeef"],
                "required_changes": [],
            },
            "consistency": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(fabricated, contract)

    # 4. Non-pass verdict omitting evidence_ids MUST STILL FAIL!
    non_pass_missing = {
        "items": {
            "grounding": {
                "verdict": "pass",
                "reason": "Ok.",
                "evidence_ids": ["ev-09a534475067f9de10e71a77"],
                "required_changes": [],
            },
            "consistency": {"verdict": "partial", "reason": "Needs work.", "required_changes": ["Fix X"]},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(non_pass_missing, contract)

    # 5. packet:/topic/topic as the ONLY reference in grounding MUST STILL FAIL (never empties required refs)!
    only_topic_root = {
        "items": {
            "grounding": {
                "verdict": "pass",
                "reason": "Only topic.",
                "evidence_ids": ["packet:/topic/topic"],
                "required_changes": [],
            },
            "consistency": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(only_topic_root, contract)


def test_autodl_single_key_defaults_avoid_glm_kimi_unbounded_thinking():
    """AutoDL preset must put zero-timeout Qwen/Kimi/MiniMax as primary panel + Qwen arbiter, and relegate GLM to standby."""
    from edara.framework.ui.reader_and_quickstart import QUICK_PRESETS

    preset = next(p for p in QUICK_PRESETS if p["preset_id"] == "autodl_single_key")
    models = preset["models"]
    assert [m["model_family"] for m in models] == ["deepseek", "qwen", "moonshot", "minimax", "glm"]
    by_slug = {m["slug"]: m for m in models}
    assert by_slug["qs-autodl-deepseek"]["deep_parameters"]["reasoning_effort"] == "medium"
    assert by_slug["qs-autodl-qwen"]["parameters"]["reasoning_effort"] == "low"
    assert by_slug["qs-autodl-kimi"]["parameters"]["thinking"] == {"type": "disabled"}
    assert by_slug["qs-autodl-kimi"]["parameters"]["temperature"] == 0.6
    assert by_slug["qs-autodl-kimi"]["structured_mode"] == "json_schema"
    assert by_slug["qs-autodl-minimax-standby"]["parameters"]["reasoning_effort"] == "low"
    assert by_slug["qs-autodl-glm"]["parameters"]["thinking"] == {"type": "disabled"}
    assert by_slug["qs-autodl-glm"]["structured_mode"] == "json_schema"


def test_review_output_contract_recovers_unique_requirement_rql_key_typo_and_ellipsis():
    """Recover unique 1-2 char typo or >=12-hex-char ellipsis truncation on requirement:rql-* keys without altering verdicts."""
    from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output

    item_s = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
        "properties": {
            "verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
            "reason": {"type": "string"},
            "evidence_ids": {"type": "array", "items": {"type": "string"}},
            "required_changes": {"type": "array", "items": {"type": "string"}},
        },
    }
    rql_a = "requirement:rql-34aee02fd4caa05ec82f75e9"
    rql_b = "requirement:rql-961a801ea39344d34e81a7e1"
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["grounding", rql_a, rql_b],
                "properties": {"grounding": item_s, rql_a: item_s, rql_b: item_s},
            }
        },
    }
    contract = OutputContract(role="research_reviewer", schema=schema, semantic_validator="review/v1")

    # Exact real-world GLM Stage 5b ellipsis truncation + 1-char typo on rql_b
    payload = {
        "items": {
            "grounding": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
            "requirement:rql-34aee02fd4caa05e02...": {"verdict": "pass", "reason": "Addressed A.", "evidence_ids": [], "required_changes": []},
            "requirement:rql-961a801ea39344d34e81a7e": {"verdict": "partial", "reason": "Partial B.", "evidence_ids": [], "required_changes": ["Fix B"]},
        }
    }
    decoded = decode_output(payload, contract)
    assert set(decoded["payload"]["items"].keys()) == {"grounding", rql_a, rql_b}
    assert decoded["payload"]["items"][rql_a]["reason"] == "Addressed A."
    assert decoded["payload"]["items"][rql_b]["verdict"] == "partial"
    assert decoded.get("recovery_protocol") == "output-review-rql-key-typo/v1"

    # Short/ambiguous ellipsis prefix (<12 hex chars) MUST still fail
    short_ellipsis = {
        "items": {
            "grounding": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
            "requirement:rql-34aee02f...": {"verdict": "pass", "reason": "Too short.", "evidence_ids": [], "required_changes": []},
            rql_b: {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(short_ellipsis, contract)


def test_review_gate_does_not_false_positive_on_defined_blocking_failure_condition():
    """Praising a plan for defining a blocking failure condition / stop rule must not override a pass vote."""
    from edara.framework.research.reviews import _vote_concern_acceptance_conflict

    ok_vote = {
        "verdict": "pass",
        "reason": "The plan defines the search space for alpha, the tolerance levels, and the blocking failure condition if matching fails.",
        "evidence_ids": [],
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(ok_vote) is None

    # A genuine accusation of a blocking failure in the artifact itself must still be caught.
    bad_vote = {
        "verdict": "pass",
        "reason": "This plan suffers from a blocking failure in its control arm design.",
        "evidence_ids": [],
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(bad_vote) == "misaligned"

    # Praising enumerated falsification conditions or control tests for whether a premise is unsupported must pass.
    ok_enum = {
        "verdict": "pass",
        "reason": "The falsifier is unusually thorough: seven enumerated falsification conditions covering regularizer failure, clean-accuracy regression, and unsupported mechanism premise.",
        "evidence_ids": [],
        "required_changes": [],
    }
    ok_probe = {
        "verdict": "pass",
        "reason": "It also includes control conditions to test if regularizers are unnecessary or if the mechanism premise is unsupported.",
        "evidence_ids": [],
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(ok_enum) is None
    assert _vote_concern_acceptance_conflict(ok_probe) is None

    # Direct accusation that the mechanism is unsupported must still be caught.
    bad_unsup = {
        "verdict": "pass",
        "reason": "The mechanism premise is unsupported by any supplied evidence.",
        "evidence_ids": [],
        "required_changes": [],
    }
    assert _vote_concern_acceptance_conflict(bad_unsup) == "insufficient"


def test_stage2_breadth_search_discovers_and_prioritizes_uploaded_seed_pdfs(tmp_path):
    """User-uploaded PDFs in workspace/inputs must always be discovered and admitted first in Stage 2."""
    import asyncio
    from pathlib import Path
    from edara.framework.policy.unified_evidence import arun_breadth_search
    from edara.framework.topic import service as topic_svc

    seed_pdf = tmp_path / "seed_uxnet.pdf"
    seed_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")
    created = topic_svc.create(
        tmp_path / "topics",
        "Volumetric medical image segmentation with large kernels",
        mode="upload",
        files=[seed_pdf],
    )
    ws_dir = Path(created["workspace"])

    admitted_calls = []

    class _FakeSearch:
        def search(self, query, max_results=10):
            return [
                {
                    "hit_id": "sh-online-1",
                    "source": "arxiv",
                    "external_id": "2301.00001",
                    "title": "Online Large Kernel Medical Segmentation",
                    "abstract": "Volumetric medical image segmentation with large kernels.",
                    "url": "https://arxiv.org/pdf/2301.00001.pdf",
                }
            ]

    class _FakeAdmit:
        async def arun(self, hit_id, document=None, **kwargs):
            admitted_calls.append({"hit_id": hit_id, "document": document})
            return {"status": "admitted", "paper_id": f"paper-{len(admitted_calls)}", "evidence": []}

    res = asyncio.run(
        arun_breadth_search(
            None,
            "Volumetric medical image segmentation with large kernels",
            min_papers=1,
            max_papers=2,
            search_client=_FakeSearch(),
            admission_runner=_FakeAdmit(),
            workspace=ws_dir,
            mode="fake",
        )
    )
    assert len(admitted_calls) >= 2
    assert admitted_calls[0]["document"] is not None
    assert Path(admitted_calls[0]["document"]).name == "paper-01.pdf"
    assert Path(admitted_calls[0]["document"]).is_file()
    assert len(res["admitted_papers"]) >= 2


def test_probe_400_steps_adaptive_thinking_down_to_low_instead_of_unbounded():
    """Endpoints rejecting thinking=disabled/reasoning_effort=none must step to reasoning_effort='low' first."""
    from edara.framework.providers.probe import _adapt_parameters_on_400

    params = {"max_tokens": 16384, "temperature": 0.1, "thinking": {"type": "disabled"}, "reasoning_effort": "none"}
    err = 'invalid params, model "MiniMax-M3.1-Flash" requires adaptive thinking; thinking.type="disabled" (including reasoning.effort=none) is not allowed (2013)'
    p1, notes1 = _adapt_parameters_on_400(params, err)
    assert "thinking" not in p1
    assert p1["reasoning_effort"] == "low"
    assert "stepped_thinking_to_low" in notes1

    # If a gateway does not recognize reasoning_effort at all on the subsequent attempt, drop it cleanly.
    p2, notes2 = _adapt_parameters_on_400(p1, "unknown field: reasoning_effort")
    assert "reasoning_effort" not in p2
    assert "stripped_reasoning_effort" in notes2


def test_panel_resilience_timeout_failover_and_conservative_arbiter_fallback(tmp_path):
    """Under panel-resilience/v1, reviewer ReadTimeout (unknown) enables standby failover or 2/3 quorum while preserving frozen holds; arbiter timeout conservatively upholds objections (never auto-passing)."""
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database
    from edara.framework.research.reviews import (
        PANEL_RESILIENCE_PROTOCOL,
        _panel_resilience_state,
        _standby_candidates,
    )

    bundle = {
        "stage": "method",
        "policy": {
            "policy_version": "research-stage/v1",
            "panel_resilience": PANEL_RESILIENCE_PROTOCOL,
            "author_model_family": "deepseek",
            "reviewers": [
                {"reviewer_id": "rev-1", "model_family": "glm", "config_hash": "h1"},
                {"reviewer_id": "rev-2", "model_family": "moonshot", "config_hash": "h2"},
                {"reviewer_id": "rev-3", "model_family": "qwen", "config_hash": "h3"},
            ],
            "standby_reviewers": [
                {"reviewer_id": "standby-1", "model_family": "minimax", "config_hash": "h4"},
            ],
            "arbiter": {"reviewer_id": "arb-1", "model_family": "qwen", "config_hash": "ha"},
        },
    }
    # 1. Optional standby timeout still falls back monotonically to 2/3 degraded quorum
    standby_timeout_attempts = [
        {"attempt_id": "a1", "role": "reviewer", "reviewer_id": "rev-1", "model_family": "glm", "status": "complete", "error_code": None},
        {"attempt_id": "a2", "role": "reviewer", "reviewer_id": "rev-2", "model_family": "moonshot", "status": "invalid_output", "error_code": "output_contract_blocked"},
        {"attempt_id": "a3", "role": "reviewer", "reviewer_id": "rev-3", "model_family": "qwen", "status": "complete", "error_code": None},
        {"attempt_id": "a4", "role": "reviewer", "reviewer_id": "standby-1", "model_family": "minimax", "status": "unknown", "error_code": "review_call_unsettled"},
    ]
    res = _panel_resilience_state(bundle, standby_timeout_attempts)
    assert res is not None and res["mode"] == "degraded_quorum" and res["completed_reviewers"] == 2
    assert {s["reviewer_id"] for s in res["failed_seats"]} == {"rev-2", "standby-1"}

    # 2. Primary reviewer timeout (unknown) allows standby dispatch + standby_failover (3/3) or 2/3 degraded quorum!
    primary_timeout_2of3 = [
        {"attempt_id": "a1", "role": "reviewer", "reviewer_id": "rev-1", "model_family": "glm", "status": "unknown", "error_code": "review_call_unsettled"},
        {"attempt_id": "a2", "role": "reviewer", "reviewer_id": "rev-2", "model_family": "moonshot", "status": "complete", "error_code": None},
        {"attempt_id": "a3", "role": "reviewer", "reviewer_id": "rev-3", "model_family": "qwen", "status": "complete", "error_code": None},
    ]
    res_p = _panel_resilience_state(bundle, primary_timeout_2of3)
    assert res_p is not None and res_p["mode"] == "degraded_quorum" and res_p["completed_reviewers"] == 2

    class _FakeStandby:
        reviewer_id = "standby-1"
        model_family = "minimax"

    cands = _standby_candidates(bundle, primary_timeout_2of3, [_FakeStandby()])
    assert [c.reviewer_id for c in cands] == ["standby-1"]

    primary_timeout_standby_ok = [
        *primary_timeout_2of3,
        {"attempt_id": "a4", "role": "reviewer", "reviewer_id": "standby-1", "model_family": "minimax", "status": "complete", "error_code": None},
    ]
    res_sf = _panel_resilience_state(bundle, primary_timeout_standby_ok)
    assert res_sf is not None and res_sf["mode"] == "standby_failover" and res_sf["completed_reviewers"] == 3

    # 3. Arbiter timeout after 3/3 reviewers completed produces arbiter_fallback (never unavailable crash, never auto-pass)
    arbiter_timeout = [
        *primary_timeout_standby_ok,
        {"attempt_id": "a5", "role": "arbiter", "reviewer_id": "arb-1", "model_family": "qwen", "status": "unknown", "error_code": "review_call_unsettled"},
    ]
    res_af = _panel_resilience_state(bundle, arbiter_timeout)
    assert res_af is not None and res_af["arbiter_fallback"] is True and res_af["mode"] == "standby_failover"

    # 4. Non-resilient bundle still strictly returns None on primary timeout; reserved in-flight still returns None
    non_resilient = {**bundle, "policy": {**bundle["policy"], "panel_resilience": None}}
    assert _panel_resilience_state(non_resilient, primary_timeout_2of3) is None
    reserved_in_flight = [
        {"attempt_id": "a1", "role": "reviewer", "reviewer_id": "rev-1", "model_family": "glm", "status": "reserved", "error_code": None},
        {"attempt_id": "a2", "role": "reviewer", "reviewer_id": "rev-2", "model_family": "moonshot", "status": "complete", "error_code": None},
        {"attempt_id": "a3", "role": "reviewer", "reviewer_id": "rev-3", "model_family": "qwen", "status": "complete", "error_code": None},
    ]
    assert _panel_resilience_state(bundle, reserved_in_flight) is None

    # 5. RuntimeService._is_panel_resilience_superseded_unknown allows branch progress ONLY when hold is strictly frozen
    from edara.framework.research.reviews import ensure_schema
    db = Database(tmp_path / "pr_unknown_hold.db")
    try:
        rt = RuntimeService(db.conn)
        rt.initialize()
        ensure_schema(db.conn)
        with db.conn:
            for jid, kind in (("job-b", "research_review_bundle"), ("job-rra-1", "research_reviewer")):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) "
                    "VALUES(?,'research',?,'research_review','running','{}','sha',1,'2026-11-30T10:00:00+00:00')",
                    (jid, kind),
                )
            db.conn.execute("INSERT INTO research_review_bundles(bundle_id,binding_sha256,binding_json,packet_json,stage,policy_json,job_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                            ("rrb-1", "sha", "{}", "{}", "method", json.dumps({"panel_resilience": PANEL_RESILIENCE_PROTOCOL}), "job-b", "2026-11-30T10:00:00+00:00"))
            db.conn.execute("INSERT INTO research_review_attempts(attempt_id,bundle_id,role,reviewer_id,model_family,config_hash,job_id,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            ("rra-1", "rrb-1", "reviewer", "rev-1", "glm", "h1", "job-rra-1", "unknown", "2026-11-30T10:00:01+00:00"))
        frozen_op = {
            "job_id": "job-rra-1",
            "profile": {},
            "request": {"output_contract": {"role": "research_reviewer"}},
            "attempts": [{"transport_status": "outcome_unknown", "billing_status": "billing_unknown", "quote_microusd": 25000, "held_microusd": 25000}],
        }
        assert rt._is_panel_resilience_superseded_unknown(frozen_op) is True
        # Released hold MUST NOT be exempted!
        unheld_op = {**frozen_op, "attempts": [{**frozen_op["attempts"][0], "held_microusd": 0}]}
        assert rt._is_panel_resilience_superseded_unknown(unheld_op) is False
        # Author outcome_unknown MUST NOT be exempted!
        author_op = {**frozen_op, "request": {"output_contract": {"role": "policy_author_method"}}}
        assert rt._is_panel_resilience_superseded_unknown(author_op) is False
    finally:
        db.close()


def test_end_to_end_bundle_failover_on_primary_and_arbiter_outcome_unknown(tmp_path):
    """Real run_bundle() end-to-end test:
    (A) Primary seat outcome_unknown triggers standby failover -> status='pass' with 0 resends of timed-out seat.
    (B) Arbiter outcome_unknown after 2-pass/1-partial conservatively yields status='needs_revision' (never unavailable, never auto-pass).
    (C) Non-resilient bundle with primary outcome_unknown STILL blocks as status='unavailable' (zero silent bypass).
    """
    import hashlib
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.p1a.db import Database
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.reviews import (
        PANEL_RESILIENCE_PROTOCOL,
        POLICY_VERSION,
        Reviewer,
        create_bundle,
        review_policy,
        run_bundle,
    )

    class _TimeoutStageClient(FakeStageClient):
        def __init__(self, db):
            super().__init__(db)
            self.calls = 0

        def complete_json(self, system, user, *, job_id, kind):
            self.calls += 1
            raise FrameworkError("outcome_unknown", "Simulated 480s ReadTimeout")

    def _canonical_hash(obj):
        return hashlib.sha256(
            json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    db = Database(tmp_path / "e2e_failover.db")
    try:
        criteria = ["grounding", "alignment", "constraints", "consistency", "falsifiability", "rq:rq-1"]
        packet = {
            "target": {
                "version_id": "ver-idea-1",
                "artifact_id": "art-idea-1",
                "kind": "idea",
                "content_hash": "a" * 64,
                "payload": {"title": "Idea 1", "mechanism": "M", "prediction": "P", "falsifier": "F"},
                "dependencies": [],
            },
            "topic": {
                "version_id": "topic-1",
                "required_rq_ids": ["rq-1"],
                "scope_rq_ids": ["rq-1"],
                "questions": [{"rq_id": "rq-1", "question": "Q1?"}],
            },
            "evidence": [{"evidence_id": "ev-111111111111111111111111", "claim": "Claim 1", "quote": "Quote 1"}],
            "required_criteria": criteria,
            "requirements": [],
            "carried_limits": [],
        }

        # Scenario A: Primary reviewer-1 hits outcome_unknown -> standby fills in -> 3/3 PASS!
        c_timeout = _TimeoutStageClient(db)
        c_ok2 = FakeStageClient(db, verdict="pass")
        c_ok3 = FakeStageClient(db, verdict="pass")
        c_standby = FakeStageClient(db, verdict="pass")
        c_arb = FakeStageClient(db, arbiter_decision="dismissed")
        revs_a = [
            Reviewer("rev-1", "glm", "cfg-1", c_timeout),
            Reviewer("rev-2", "moonshot", "cfg-2", c_ok2),
            Reviewer("rev-3", "qwen", "cfg-3", c_ok3),
        ]
        st_a = [Reviewer("standby-1", "minimax", "cfg-s", c_standby)]
        arb_a = Reviewer("arb-1", "qwen", "cfg-a", c_arb)
        policy_a = review_policy(
            revs_a,
            required_criteria=criteria,
            author_id="author-1",
            arbiter=arb_a,
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=PANEL_RESILIENCE_PROTOCOL,
            standby_reviewers=st_a,
        )
        binding_a = {
            "version_id": "ver-idea-1",
            "content_hash": "a" * 64,
            "topic_contract_version": "topic-1",
            "packet_hash": _canonical_hash(packet),
            "policy_version": POLICY_VERSION,
            "case": "A",
        }
        bid_a = create_bundle(db.conn, binding=binding_a, packet=packet, stage="idea", policy=policy_a)
        res_a = run_bundle(db, bid_a, revs_a, arbiter=arb_a, standby_reviewers=st_a)
        assert res_a["status"] == "pass", res_a
        assert res_a["panel_resilience"]["mode"] == "standby_failover"
        assert c_timeout.calls == 1  # ZERO resend!
        assert len(c_standby.requests) == 1
        # Re-running the completed bundle reuses verdict with 0 extra calls!
        assert run_bundle(db, bid_a, revs_a, arbiter=arb_a, standby_reviewers=st_a)["status"] == "pass"
        assert c_timeout.calls == 1 and len(c_standby.requests) == 1

        # Scenario B: 2 pass + 1 partial -> arbiter hits outcome_unknown -> conservatively returns needs_revision (NOT unavailable, NOT pass)!
        c_b1 = FakeStageClient(db, verdict="pass")
        c_b2 = FakeStageClient(db, verdict="pass")
        c_b3 = FakeStageClient(db, verdict="pass", overrides={"falsifiability": "partial"})
        c_arb_timeout = _TimeoutStageClient(db)
        revs_b = [
            Reviewer("rev-b1", "qwen", "cfg-b1", c_b1),
            Reviewer("rev-b2", "moonshot", "cfg-b2", c_b2),
            Reviewer("rev-b3", "minimax", "cfg-b3", c_b3),
        ]
        arb_b = Reviewer("arb-b1", "qwen", "cfg-ba", c_arb_timeout)
        policy_b = review_policy(
            revs_b,
            required_criteria=criteria,
            author_id="author-1",
            arbiter=arb_b,
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=PANEL_RESILIENCE_PROTOCOL,
        )
        binding_b = {**binding_a, "case": "B"}
        bid_b = create_bundle(db.conn, binding=binding_b, packet=packet, stage="idea", policy=policy_b)
        res_b = run_bundle(db, bid_b, revs_b, arbiter=arb_b)
        assert res_b["status"] == "needs_revision", res_b
        assert res_b.get("arbiter_fallback")
        assert c_arb_timeout.calls == 1  # ZERO resend!
        # Re-running returns cached needs_revision with 0 extra calls!
        assert run_bundle(db, bid_b, revs_b, arbiter=arb_b)["status"] == "needs_revision"
        assert c_arb_timeout.calls == 1

        # Scenario C: Non-resilient bundle still strictly fails unavailable on primary timeout
        c_nr_timeout = _TimeoutStageClient(db)
        revs_c = [
            Reviewer("rev-c1", "glm", "cfg-c1", c_nr_timeout),
            Reviewer("rev-c2", "moonshot", "cfg-c2", FakeStageClient(db, verdict="pass")),
            Reviewer("rev-c3", "qwen", "cfg-c3", FakeStageClient(db, verdict="pass")),
        ]
        policy_c = review_policy(
            revs_c,
            required_criteria=criteria,
            author_id="author-1",
            author_model_family="deepseek",
            require_cross_family=True,
            panel_resilience=None,
        )
        bid_c = create_bundle(db.conn, binding={**binding_a, "case": "C"}, packet=packet, stage="idea", policy=policy_c)
        res_c = run_bundle(db, bid_c, revs_c)
        assert res_c["status"] == "unavailable", res_c
        assert c_nr_timeout.calls == 1
    finally:
        db.close()


def test_world_state_summary_compacts_large_evidence_and_preserves_constraints():
    from edara.framework.policy.tree_engine import WORLD_STATE_MAX_BYTES, build_world_state_summary
    from edara.framework.policy.unified_evidence import compute_evidence_bundle_sha256

    bundle_sha = compute_evidence_bundle_sha256("tc-1", [{"evidence_id": f"ev-{i}"} for i in range(1, 50)])
    assert len(bundle_sha) == 64
    summary = build_world_state_summary(
        topic_contract_version="tc-1",
        scope_rq_ids=["rq-1"],
        evidence_bundle_sha256=bundle_sha,
        admitted_evidence_ids=[{"evidence_id": f"ev-{i}", "claim": "Claim " + ("Q" * 150)} for i in range(1, 220)],
        exposed_result_ids=["res-1"],
        exposed_dataset_split_ids=["split-1"],
        failed_branch_constraints=[
            {
                "branch_id": "br-fail-1",
                "stage": "stage_6",
                "failure_attribution": "core_hypothesis",
                "falsified_mechanism_or_constraint": "Mechanism failed [OBSERVED_DATA] check.",
                "evidence_or_manifest_ref": "manifest-1",
            }
        ],
    )
    encoded = json.dumps(summary, ensure_ascii=False, sort_keys=True).encode("utf-8")
    assert len(encoded) <= WORLD_STATE_MAX_BYTES
    assert summary["exposed_result_ids"] == ["res-1"]
    assert summary["exposed_dataset_split_ids"] == ["split-1"]
    assert summary["failed_branch_constraints"][0]["branch_id"] == "br-fail-1"
    assert "[OBSERVED_DATA]" not in summary["failed_branch_constraints"][0]["falsified_mechanism_or_constraint"]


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
    from edara.framework.storage import legacy_ro_adapter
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
    assert legacy_ro_adapter.retained_panel_resilience_rejection(db.conn, fake_op) is True

    # If the review bundle has NOT completed, the HTTP 401 liability remains blocking.
    monkeypatch.setattr(
        "edara.framework.research.reviews.evaluate_bundle",
        lambda conn, bundle_id: {"bundle_id": bundle_id, "review_completed": False},
    )
    assert legacy_ro_adapter.retained_panel_resilience_rejection(db.conn, fake_op) is False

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
    assert legacy_ro_adapter.retained_panel_resilience_rejection(db.conn, fake_op) is True
    inflight_op = {
        **fake_op,
        "attempts": [{**fake_op["attempts"][0], "transport_status": "outcome_unknown"}],
    }
    assert legacy_ro_adapter.retained_panel_resilience_rejection(db.conn, inflight_op) is False
    db.close()


def test_world_state_summary_monotonic_compaction_under_extreme_constraints():
    from edara.framework.policy.tree_engine import WORLD_STATE_MAX_BYTES, build_world_state_summary

    summary = build_world_state_summary(
        topic_contract_version="tc-1",
        scope_rq_ids=["rq-1"],
        evidence_bundle_sha256="a" * 64,
        admitted_evidence_ids=[f"ev-{i}" for i in range(300)],
        exposed_result_ids=["res-a", "res-b"],
        exposed_dataset_split_ids=["split-a"],
        failed_branch_constraints=[
            {
                "branch_id": f"br-{i}",
                "stage": "stage_5b",
                "failure_attribution": "method_design",
                "falsified_mechanism_or_constraint": "X" * 800,
                "evidence_or_manifest_ref": f"ref-{i}",
            }
            for i in range(25)
        ],
    )
    encoded = json.dumps(summary, ensure_ascii=False, sort_keys=True).encode("utf-8")
    assert len(encoded) <= WORLD_STATE_MAX_BYTES
    assert summary["exposed_result_ids"] == ["res-a", "res-b"]
    assert summary["exposed_dataset_split_ids"] == ["split-a"]


def test_supplementary_paper_cap_config_and_admitted_count(research):
    from edara.framework.execution.store import transaction
    from edara.framework.research.design_oversight import supplementary_admitted_paper_ids

    db, _, _ = research
    before_papers = supplementary_admitted_paper_ids(db.conn)
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES('paper-supp-cap','Supplementary Paper','arxiv','e'*64,'supp','fake','parsed','2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES('sec-supp-cap','paper-supp-cap',1,'Method','Text','f'*64,'2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES('ev-supp-cap','paper-supp-cap','sec-supp-cap','atom','Claim','{}','Text','admitted','accepted','2026-01-01T00:00:00Z')"
        )
    assert supplementary_admitted_paper_ids(db.conn) == before_papers | {"paper-supp-cap"}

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


def test_v4_deterministic_portfolio_routing_and_v8_guidance(research):
    from edara.framework.policy.guidance import NOVELTY_VERSION
    from edara.framework.policy.bootstrap import _ensure_mandate
    from edara.framework.execution.store import transaction

    # 1. goal-context/v8 keeps v7 prefix and adds Track A / Track B + same-domain + concise prose guidance
    assert validate_version(NOVELTY_VERSION) == "goal-context/v8"
    p7 = system_prompt({}, GROUNDED_VERSION)
    p8 = system_prompt({}, NOVELTY_VERSION)
    assert p8.startswith(p7)
    assert "Track A" in p8 and "Track B" in p8 and "same-domain" in p8

    # 2. Deterministic v4 portfolio schedule: compare_candidates -> review_version -> select_candidate
    db, service, contract = research
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio={"protocol": comparison.PROTOCOL, "oversight_protocol": "research-design/v4"},
    )
    candidates(research)

    st_cmp = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    obl_cmp = next_program_obligation({"idea_portfolio": st_cmp})
    assert obl_cmp is not None and obl_cmp["action"] == "compare_candidates"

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
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES('paper-supp-v4','Supplementary Competing Work','arxiv','b'*64,'supp','fake','parsed','2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES('sec-supp-v4','paper-supp-v4',1,'Method','Competing KV method.','c'*64,'2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES('ev-supp-v4','paper-supp-v4','sec-supp-v4','atom','Competing claim','{}','Competing KV method.','admitted','accepted','2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
            "attempt INTEGER, observation_sha256 TEXT, observation_json TEXT, action TEXT, "
            "decision_json TEXT, status TEXT, action_job_id TEXT, cost_microusd INTEGER, created_at TEXT)"
        )
        for idx in (1, 2):
            db.conn.execute(
                "INSERT INTO policy_steps(step_id, policy_run_id, step, idempotency_key, attempt, "
                "observation_sha256, observation_json, action, decision_json, status, cost_microusd, created_at) "
                "VALUES (?, 'run-1', ?, ?, 0, 'sha', '{}', 'seek_evidence', ?, 'done', 0, '2026-01-01T00:00:00Z')",
                (f"step-ns-{idx}", idx, f"ns:{idx}", json.dumps({"action": "seek_evidence", "parameters": {"novelty_lineage_id": ordered[0]["lineage_id"]}})),
            )

    st_rev = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    obl_rev = next_program_obligation({"idea_portfolio": st_rev, "research_tree": {"active_version_ids": [ordered[0]["version_id"]]}})
    assert obl_rev is not None and obl_rev["action"] == "review_version" and obl_rev["target"] == ordered[0]["version_id"]

    approve(db, service, ordered[0], key="v4-route-approve")
    st_sel = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    obl_sel = next_program_obligation({"idea_portfolio": st_sel, "research_tree": {"active_version_ids": [ordered[0]["version_id"]]}})
    assert obl_sel is not None and obl_sel["action"] == "select_candidate" and obl_sel["target"] == ordered[0]["version_id"]
