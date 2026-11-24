"""Tests for stage-rubrics/v9, research-design/v3, design-repair-routing/v4, candidate-evidence/v3 and cross-family single-reviewer selection."""
from copy import deepcopy
import json

import jsonschema
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import _review
from edara.framework.execution.review_reference_recovery import _recovery_original_request
from edara.framework.policy.candidate_evidence import (
    COMPACT_PROTOCOL,
    PROTOCOL as EVIDENCE_V2_PROTOCOL,
    _compact_projection,
    _query_projection,
)
from edara.framework.policy.observation_projection import (
    RESEARCH_ONLY_PROJECTION,
    compact_decision_observation,
)
from edara.framework.policy.offers import independent_output_work, offers_from_view
from edara.framework.policy.runtime import build_reviewers, stage_author_family
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.selection_packet import selection_packet, visible_offers
from edara.framework.research import candidate_comparison, rubrics
from edara.framework.research.design_oversight import CONDITIONAL
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, ReviewRequest
from edara.framework.research.policy import LIGHT_POLICY, PLAN_POLICY, select_reviewers
from edara.framework.research.repair_routing import DESIGN_V3, DESIGN_V4, normalize_review_output
from edara.framework.research.reviews import (
    Reviewer,
    _evidence_ids,
    _freeze_prompts,
    _sha,
    create_bundle,
    evaluate_bundle,
    run_bundle,
)
from tests.framework.test_atom_policy_projection import history_fixture
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_repair_routing import blocker as routing_blocker, finding as routing_finding, packet as routing_packet
from tests.framework.test_policy_selection_packet import _view
from tests.framework.test_research_versions import idea_request, research
from tests.framework.test_stage_rubrics import adopt, review


def _enable_v3(db, contract):
    science = PolicyScienceService(db.conn)
    science.initialize()
    return science.ensure_mandate(
        contract["version_id"],
        idea_portfolio={"protocol": candidate_comparison.PROTOCOL, "oversight_protocol": CONDITIONAL},
    )


def _reviewer_desc(reviewer_id, family, model="model"):
    return {"reviewer_id": reviewer_id, "model_family": family, "config_hash": f"hash-{reviewer_id}-{family}"}


def test_select_reviewers_prefers_cross_family_over_same_family():
    pool = [
        _reviewer_desc("r1", "deepseek"),
        _reviewer_desc("r2", "deepseek"),
        _reviewer_desc("r3", "glm"),
    ]
    chosen = select_reviewers(pool, 1, author_family="deepseek", require_cross_family=False)
    assert [item["reviewer_id"] for item in chosen] == ["r3"]

    fallback = select_reviewers(pool[:2], 1, author_family="deepseek", require_cross_family=False)
    assert [item["reviewer_id"] for item in fallback] == ["r1"]

    with pytest.raises(FrameworkError, match="different model family"):
        select_reviewers(pool[:2], 1, author_family="deepseek", require_cross_family=True)


def test_build_reviewers_selects_cross_family_and_enforces_v3_independence(research, tmp_path):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key="light-policy-cross-family",
        execution_context=ExecutionContext(source="test", actor="user"),
    )
    deep_a = _profile().model_copy(update={"profile_id": "deep-a", "model_family": "deepseek"})
    deep_b = _profile().model_copy(update={"profile_id": "deep-b", "model_family": "deepseek"})
    glm = _profile().model_copy(update={"profile_id": "glm-a", "model_family": "glm", "credential_env": "GLM_API_KEY"})
    p_deep_a = tmp_path / "deep-a.json"
    p_deep_b = tmp_path / "deep-b.json"
    p_glm = tmp_path / "glm.json"
    p_deep_a.write_text(deep_a.model_dump_json(), encoding="utf-8")
    p_deep_b.write_text(deep_b.model_dump_json(), encoding="utf-8")
    p_glm.write_text(glm.model_dump_json(), encoding="utf-8")

    cfg = {
        "p2_model_config": str(p_deep_a),
        "review_model_configs": [str(p_deep_a), str(p_deep_b), str(p_glm)],
        "arbiter_model_config": str(p_glm),
    }
    assert stage_author_family(cfg, "idea") == "deepseek"
    selected, arbiter = build_reviewers(db, cfg, mode="live", budget_microusd=100_000, stage="idea")
    assert arbiter is None
    assert [item.model_family for item in selected] == ["glm"]

    _enable_v3(db, contract)
    with pytest.raises(FrameworkError, match="different model family"):
        build_reviewers(
            db,
            {**cfg, "review_model_configs": [str(p_deep_a), str(p_deep_b), str(p_deep_a)]},
            mode="live",
            budget_microusd=100_000,
            stage="idea",
        )


def test_review_policy_validates_cross_family_requirement(research):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key="light-policy-validate-family",
        execution_context=ExecutionContext(source="test", actor="user"),
    )
    idea = service.create_version(idea_request(contract))
    same = _reviewer_desc("r1", "deepseek")
    cross = _reviewer_desc("r2", "glm")
    packet = service.review_packet(idea["version_id"])
    with pytest.raises(FrameworkError, match="different model family"):
        service.review_policy(
            idea["version_id"],
            reviewers=[same],
            author_model_family="deepseek",
            require_cross_family=True,
        )
    good_policy = service.review_policy(
        idea["version_id"],
        reviewers=[cross],
        author_model_family="deepseek",
        require_cross_family=True,
    )
    assert good_policy["author_model_family"] == "deepseek"
    assert good_policy["require_cross_family"] is True
    binding = {
        "version_id": idea["version_id"],
        "content_hash": idea["content_hash"],
        "topic_contract_version": idea["topic_contract_version"],
        "packet_hash": _sha(packet),
        "policy_version": good_policy["policy_version"],
    }
    with pytest.raises(FrameworkError, match="different model family"):
        create_bundle(
            db.conn,
            binding=binding,
            packet=packet,
            stage="idea",
            policy={**good_policy, "reviewers": [same], "mode": "live"},
        )
    bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy={**good_policy, "mode": "live"})
    assert bundle_id


def test_v9_preserves_older_prompts_and_activates_conditional_carry_guidance():
    v7 = _freeze_prompts({"rubric_protocol": rubrics.RECOVERY_PROTOCOL})
    v8 = _freeze_prompts({"rubric_protocol": rubrics.IDEA_SCOPE_PROTOCOL})
    assert v8["prompts"] == v7["prompts"]

    v9 = _freeze_prompts({"rubric_protocol": rubrics.CONDITIONAL_CARRY_PROTOCOL})
    assert "core criteria" in v9["prompts"]["reviewer"]["text"]
    assert rubrics.CORE_CRITERIA_BY_STAGE["idea"] == ("prb-01", "att-01", "dat-01")


def test_v9_locks_core_criteria_and_allows_non_core_future_carry(research):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(PLAN_POLICY),
        idempotency_key="plan-policy-v9",
        execution_context=ExecutionContext(source="test", actor="fixture"),
    )
    adopt(service, key="adopt-v9", protocol=rubrics.CONDITIONAL_CARRY_PROTOCOL)
    idea = service.create_version(idea_request(contract))
    packet = service.review_packet(idea["version_id"])

    assert not rubrics.supports_future(packet, "rubric:prb-01")
    assert not rubrics.supports_future(packet, "rubric:att-01")
    assert not rubrics.supports_future(packet, "rubric:dat-01")
    assert rubrics.supports_future(packet, "rubric:val-02")
    assert rubrics.supports_future(packet, "rubric:prb-02")

    schema = _review({"packet": packet}, False)
    reviewers = fake_reviewers(db)
    base_output = reviewers[0].client.response({"role": "reviewer", "packet": packet})

    carried = deepcopy(base_output)
    carried["items"]["rubric:val-02"].update(
        verdict="partial",
        required_changes=["Specify the downstream falsification threshold in Method/Proposal."],
    )
    carried["items"]["rubric:val-02"]["rubric"].update(
        level="pending",
        applicability="future",
        required_by="method_to_proposal",
        verification_stage="design",
    )
    jsonschema.validate(carried, schema)

    bundle, result, _ = review(db, service, idea, lambda raw, pkt: carried, key="v9-non-core-future")
    assert result["status"] == "pass"
    assert any("Specify the downstream falsification threshold" in item["text"] for item in result["carried_limits"])

    bad_core = deepcopy(base_output)
    bad_core["items"]["rubric:prb-01"].update(verdict="partial", required_changes=["Still unclear."])
    bad_core["items"]["rubric:prb-01"]["rubric"].update(
        level="pending",
        applicability="future",
        required_by="method_to_proposal",
        verification_stage="design",
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_core, schema)

    bad_misaligned = deepcopy(carried)
    bad_misaligned["items"]["rubric:val-02"]["verdict"] = "misaligned"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_misaligned, schema)


def test_light_idea_source_partial_applicability_and_counterevidence_carry_under_v3(research):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key="light-v3-source",
        execution_context=ExecutionContext(source="test", actor="user"),
    )
    _enable_v3(db, contract)
    from edara.framework.research.references import review_catalog

    reviewer = fake_reviewers(db)[0]

    base_payload = dict(idea_request(contract).payload)

    def run_source_verdict(key, *, criterion, verdict, dimension_other=None):
        ver = service.create_version(
            idea_request(
                contract,
                artifact=f"idea-{key}",
                key=f"req-{key}",
                payload={**base_payload, "prediction": f"Distinct contrast prediction for {key}."},
            )
        )
        base_packet = service.review_packet(ver["version_id"])
        checklist = [
            {"criterion": "source:e1:applicability", "atom_id": "e1", "dimension": "applicability", "allowed_evidence_ids": ["e1"]},
            {"criterion": "source:e1:counterevidence", "atom_id": "e1", "dimension": "counterevidence", "allowed_evidence_ids": ["e1"]},
        ]
        extra_criteria = ["source:e1:applicability", "source:e1:counterevidence"]
        if dimension_other:
            extra_criteria.append(dimension_other)
            checklist.append(
                {"criterion": dimension_other, "atom_id": "e1", "dimension": dimension_other.rsplit(":", 1)[-1], "allowed_evidence_ids": ["e1"]}
            )
        pkt = {
            **base_packet,
            "design_oversight_protocol": CONDITIONAL,
            "review_routing_protocol": DESIGN_V4,
            "required_criteria": [*base_packet["required_criteria"], *extra_criteria],
            "candidate_evidence": {"protocol": COMPACT_PROTOCOL, "checklist": checklist},
        }
        pkt["reference_catalog"] = review_catalog(pkt)
        output = deepcopy(reviewer.client.response({"role": "reviewer", "packet": base_packet}))
        output["items"]["source:e1:applicability"] = {
            "verdict": verdict if criterion == "source:e1:applicability" else "pass",
            "reason": "Bounded condition transfer check.",
            "evidence_ids": ["e1"],
            "required_changes": ["Verify cross-regime boundary in Method."] if (criterion == "source:e1:applicability" and verdict != "pass") else [],
        }
        output["items"]["source:e1:counterevidence"] = {
            "verdict": verdict if criterion == "source:e1:counterevidence" else "pass",
            "reason": "Negative replication edge check.",
            "evidence_ids": ["e1"],
            "required_changes": ["Control for negative confounder in Method."] if (criterion == "source:e1:counterevidence" and verdict != "pass") else [],
        }
        if dimension_other:
            output["items"][dimension_other] = {
                "verdict": "partial",
                "reason": "Direct semantic issue.",
                "evidence_ids": ["e1"],
                "required_changes": ["Correct the misstated source claim now."],
            }
            output["repair_routing"] = {
                "protocol": DESIGN_V4,
                "blockers": [{
                    "criterion": dimension_other,
                    "action": "plan_local",
                    "responsible_version": ver["version_id"],
                    "affected_fields": ["mechanism"],
                    "conflict_refs": ["packet:/target/payload/mechanism"],
                    "reason": "Correct the misstated source claim now.",
                    "epistemic_status": "fact",
                    "verification_stage": "design",
                }],
            }
        else:
            output["repair_routing"] = {"protocol": DESIGN_V4, "blockers": []}
        policy = service.review_policy(ver["version_id"], reviewers=[reviewer.descriptor()])
        policy["candidate_evidence_protocol"] = COMPACT_PROTOCOL
        policy["required_criteria"] = list(pkt["required_criteria"])
        bundle_id = create_bundle(
            db.conn,
            binding={
                "version_id": ver["version_id"],
                "content_hash": ver["content_hash"],
                "topic_contract_version": ver["topic_contract_version"],
                "packet_hash": _sha(pkt),
                "policy_version": policy["policy_version"],
            },
            packet=pkt,
            stage="idea",
            policy=policy,
        )
        orig = reviewer.client.response
        reviewer.client.response = lambda req: output
        try:
            res = run_bundle(db, bundle_id, [reviewer])
        finally:
            reviewer.client.response = orig
        return res

    res_app = run_source_verdict("app-partial", criterion="source:e1:applicability", verdict="partial")
    assert res_app["status"] == "pass"
    assert not res_app["items"]["source:e1:applicability"]["blocking"]
    assert any(item["required_by"] == "method_to_proposal" and "source:e1:applicability" in item["text"]
               for item in res_app["carried_limits"])

    res_ctr = run_source_verdict("ctr-partial", criterion="source:e1:counterevidence", verdict="partial")
    assert res_ctr["status"] == "pass"
    assert any("source:e1:counterevidence" in item["text"] for item in res_ctr["carried_limits"])

    res_ins = run_source_verdict("app-insufficient-noroute", criterion="source:e1:applicability", verdict="insufficient")
    assert res_ins["status"] != "pass" and res_ins["blocking_reasons"]

    res_sem = run_source_verdict("sem-partial", criterion="source:e1:applicability", verdict="pass", dimension_other="source:e1:semantics")
    assert res_sem["status"] == "needs_revision"
    assert res_sem["items"]["source:e1:semantics"]["blocking"]


def test_design_v4_allows_upstream_change_on_non_rubric_criteria_and_skips_carried_source_routes():
    pkt = routing_packet()
    pkt["target"]["kind"] = "method"
    pkt["target"]["version_id"] = "method-v1"
    pkt["upstream"] = [{"version_id": "idea-v1", "kind": "idea", "payload": {"mechanism": "Upstream mechanism."}}]
    pkt["review_routing_protocol"] = DESIGN_V4
    pkt["review_policy_version"] = LIGHT_POLICY
    pkt["required_criteria"] = ["source:e1:applicability", "contribution_novelty"]

    up_route = {
        **routing_blocker(
            "source:e1:applicability",
            "upstream_change",
            ["mechanism"],
            ["packet:/upstream/0/payload/mechanism", "packet:/target/payload/objective"],
            version="idea-v1",
        ),
        "epistemic_status": "fact",
        "verification_stage": "design",
    }
    raw = {
        "items": {
            "source:e1:applicability": {**routing_finding("source:e1:applicability", verdict="insufficient"), "evidence_ids": []},
            "contribution_novelty": routing_finding("contribution_novelty", verdict="partial"),
        },
        "repair_routing": {"protocol": DESIGN_V4, "blockers": [up_route]},
    }
    normalized = normalize_review_output(deepcopy(raw), pkt)
    assert normalized["repair_routing"]["blockers"][0]["action"] == "upstream_change"
    assert normalized["repair_routing"]["blockers"][0]["responsible_version"] == "idea-v1"

    # Non-blocking source:*:applicability partial at light idea stage under v4 needs no blocker route.
    idea_pkt = deepcopy(pkt)
    idea_pkt["target"]["kind"] = "idea"
    idea_pkt["required_criteria"] = ["source:e1:applicability"]
    idea_raw = {
        "items": {"source:e1:applicability": routing_finding("source:e1:applicability", verdict="partial")},
        "repair_routing": {"protocol": DESIGN_V4, "blockers": []},
    }
    idea_norm = normalize_review_output(deepcopy(idea_raw), idea_pkt)
    assert idea_norm["repair_routing"]["blockers"] == []
    from edara.framework.research.reviews import _freeze_prompts
    v4_prompts = _freeze_prompts({"review_routing_protocol": DESIGN_V4, "required_criteria": []})["prompts"]
    assert "OUTPUT FORMAT: Respond with strictly one valid raw JSON object" in v4_prompts["reviewer"]["text"]
    assert "OUTPUT FORMAT: Respond with strictly one valid raw JSON object" in v4_prompts["arbiter"]["text"]
    v3_prompts = _freeze_prompts({"review_routing_protocol": DESIGN_V3, "required_criteria": []})["prompts"]
    assert "OUTPUT FORMAT:" not in v3_prompts["reviewer"]["text"]


def test_recovery_original_request_compacts_bulky_candidate_queries_only_for_v3_or_v4():
    bulky_work = {"title": "Paper A", "abstract": "X" * 5000}
    user_payload = {
        "packet": {
            "review_routing_protocol": DESIGN_V4,
            "target": {"version_id": "idea-1", "kind": "idea", "payload": {"mechanism": "M"}},
            "candidate_evidence": {
                "protocol": COMPACT_PROTOCOL,
                "source_library": {"e1": {"evidence_id": "e1", "claim": "Claim"}},
                "dependencies": [{
                    "target": {"atom_id": "e1", "atom_sha256": "sha1"},
                    "source": {"source_ref": "e1"},
                    "exploration": {
                        "facts": [{"fact_ref": "e1", "evidence_id": "e1"}],
                        "queries": [{
                            "job_id": "q1",
                            "query": "bounded query",
                            "status": "done",
                            "works": [bulky_work],
                            "source_results": [{"source": "s2", "status": "done", "works": [bulky_work]}],
                        }],
                    },
                }],
            },
        }
    }
    compacted = _recovery_original_request({"system": "sys", "user": json.dumps(user_payload)})
    parsed = json.loads(compacted["user"])
    q = parsed["packet"]["candidate_evidence"]["dependencies"][0]["exploration"]["queries"][0]
    assert "works" not in q
    assert q["source_results"] == [{"source": "s2", "status": "done", "work_count": 1}]
    assert parsed["packet"]["candidate_evidence"]["source_library"]["e1"]["evidence_id"] == "e1"

    legacy_payload = deepcopy(user_payload)
    legacy_payload["packet"]["review_routing_protocol"] = DESIGN_V3
    legacy_payload["packet"]["candidate_evidence"]["protocol"] = EVIDENCE_V2_PROTOCOL
    legacy = _recovery_original_request({"system": "sys", "user": json.dumps(legacy_payload)})
    assert json.loads(legacy["user"])["packet"]["candidate_evidence"]["dependencies"][0]["exploration"]["queries"][0]["works"] == [bulky_work]


def test_candidate_evidence_v3_compacts_works_and_dedupes_source_library():
    long_abs = "A" * 400
    shared_src = {"evidence_id": "e1", "claim": "Claim 1", "quote": "Quote 1"}
    v2 = {
        "protocol": EVIDENCE_V2_PROTOCOL,
        "dependencies": [{
            "target": {"atom_id": "e1", "atom_sha256": "sha1"},
            "source": deepcopy(shared_src),
            "source_check_reuse": None,
            "related_records": [{"relation_id": "rel1", "evidence_id": "e1", "source": deepcopy(shared_src)}],
            "allowed_evidence_ids": ["e1"],
            "exploration": {
                "facts": [{"evidence_id": "e1", "quote": "Quote 1"}],
                "queries": [{
                    "job_id": "q1",
                    "status": "partial",
                    "transport_receipts": [{"raw": "huge"}],
                    "deferred_works": [{"title": "Deferred", "abstract": long_abs}],
                    "source_results": [{"source": "openalex", "status": "done", "works": [{"title": "Hit", "abstract": long_abs}]}],
                }],
            },
        }],
        "checklist": [{"criterion": "source:e1:applicability", "atom_id": "e1", "dimension": "applicability", "allowed_evidence_ids": ["e1"]}],
        "closure_sha256": "abc",
        "scientific_acceptance": False,
    }
    v3 = _compact_projection(v2)
    assert v3["protocol"] == COMPACT_PROTOCOL
    assert list(v3["source_library"]) == ["e1"]
    assert v3["dependencies"][0]["source"] == {"source_ref": "e1"}
    assert v3["dependencies"][0]["related_records"][0]["source"] == {"source_ref": "e1"}
    assert "e1" in _evidence_ids(v3)
    q = v3["dependencies"][0]["exploration"]["queries"][0]
    assert "transport_receipts" not in q
    work = q["source_results"][0]["works"][0]
    assert work["abstract"].endswith("...") and len(work["abstract"]) <= 284 and work["abstract_compacted"] is True
    assert q["deferred_works"][0]["abstract_compacted"] is True


def test_candidate_evidence_v4_compacts_losslessly_and_preserves_evidence_ids():
    from edara.framework.policy.candidate_evidence import COMPACT_V4_PROTOCOL, _compact_v4_projection
    shared_src = {"evidence_id": "e1", "claim": "Claim 1", "quote": "Exact verbatim quote 1"}
    shared_work = {"title": "Shared Paper", "abstract": "A" * 400, "url": "https://arxiv.org/abs/2401.00001"}
    target = {"atom_id": "e1", "atom_sha256": "sha1"}
    assess = {
        "assessment_ref": "assessment-1", "edge_id": "xe-1", "evidence_id": "e1",
        "actual_relation": "supports", "conditions": ["long context"], "limitations": ["small N"],
        "reason": "Direct match", "independence": "not_established", "paper_id": "p1",
        "quote": "Exact verbatim quote 1",
    }
    fact_dup = {**assess, "fact_ref": "fact-1"}
    fact_dup.pop("assessment_ref")
    v2 = {
        "protocol": EVIDENCE_V2_PROTOCOL,
        "dependencies": [{
            "target": deepcopy(target),
            "source": deepcopy(shared_src),
            "source_check_reuse": None,
            "related_records": [{"relation_id": "rel1", "evidence_id": "e1", "source": deepcopy(shared_src)}],
            "allowed_evidence_ids": ["e1"],
            "exploration": {
                "assessments": [deepcopy(assess)],
                "facts": [deepcopy(fact_dup)],
                "limitations": [{"acquisition_failure": {"outcome": {"error_code": "resource_url_invalid", "evidence_target": deepcopy(target)}}}],
                "queries": [{
                    "job_id": "q1", "status": "done",
                    "transport_receipts": [{"raw": "top"}],
                    "deferred_works": [deepcopy(shared_work)],
                    "source_results": [{
                        "source": "openalex", "status": "done",
                        "transport_receipts": [{"raw": "nested"}],
                        "boundary_exclusions": [{"reason": "after_cutoff", "identity_hashes": ["h1", "h2", "h3"]}],
                        "works": [deepcopy(shared_work)],
                    }],
                }],
            },
        }],
        "checklist": [{"criterion": "source:e1:applicability", "atom_id": "e1", "dimension": "applicability", "allowed_evidence_ids": ["e1"]}],
        "closure_sha256": "abc",
        "scientific_acceptance": False,
    }
    v3 = _compact_projection(v2)
    v4 = _compact_v4_projection(v3)
    assert v4["protocol"] == COMPACT_V4_PROTOCOL
    assert _evidence_ids(v4) == _evidence_ids(v3) == {"e1"}
    assert len(v4["work_library"]) == 1
    q = v4["dependencies"][0]["exploration"]["queries"][0]
    sr = q["source_results"][0]
    assert "transport_receipts" not in sr
    assert sr["boundary_exclusions"] == [{"reason": "after_cutoff", "excluded_count": 3}]
    assert sr["works"] == [{"work_ref": "w1"}] and q["deferred_works"] == [{"work_ref": "w1"}]
    assert v4["dependencies"][0]["exploration"]["facts"] == [
        {"fact_ref": "fact-1", "assessment_ref": "assessment-1", "edge_id": "xe-1", "evidence_id": "e1"}
    ]
    assert "quote" not in v4["dependencies"][0]["exploration"]["assessments"][0]
    assert v4["dependencies"][0]["exploration"]["limitations"][0]["acquisition_failure"]["outcome"]["evidence_target"] == {"target_ref": "e1"}


def test_review_schema_defs_hoisting_preserves_validation_and_reference_recovery():
    from edara.framework.execution.output_catalog import _hoist_repeated_schema_defs
    from edara.framework.execution.output_contract import OutputContract, decode_output
    from edara.framework.execution.review_reference_recovery import _inline_refs
    big_enum = [f"packet:/target/payload/field_{i}" for i in range(40)]
    item_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
            "reason": {"type": "string", "minLength": 1},
            "evidence_ids": {"type": "array", "items": {"type": "string", "enum": big_enum}},
            "artifact_refs": {"type": "array", "items": {"type": "string", "enum": big_enum}},
            "required_changes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["verdict", "reason", "evidence_ids", "artifact_refs", "required_changes"],
    }
    raw_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {"items": {"type": "object", "additionalProperties": False,
                                 "properties": {f"c{i}": deepcopy(item_schema) for i in range(12)},
                                 "required": [f"c{i}" for i in range(12)]}},
        "required": ["items"],
    }
    hoisted = _hoist_repeated_schema_defs(raw_schema)
    assert "$defs" in hoisted
    assert len(json.dumps(hoisted)) < len(json.dumps(raw_schema)) * 0.25
    contract = OutputContract(role="research_reviewer", schema=hoisted, semantic_validator="research_reviewer/v2")
    valid_payload = {"items": {f"c{i}": {"verdict": "pass", "reason": "ok", "evidence_ids": [big_enum[0]],
                                         "artifact_refs": [big_enum[1]], "required_changes": []} for i in range(12)}}
    decoded = decode_output(valid_payload, contract)
    assert decoded["payload"] == valid_payload
    inlined = _inline_refs(contract.output_schema["properties"]["items"]["properties"]["c0"], contract.output_schema)
    assert "$ref" not in json.dumps(inlined)
    assert inlined["properties"]["artifact_refs"]["items"]["enum"] == big_enum


def test_atom_research_memory_compacts_closed_needs_while_preserving_open_needs():
    open_need = history_fixture(50)
    open_need["need_id"] = "need-open"
    open_need["stop_reason"] = None
    open_need["target"]["atom_id"] = "atom-open"

    closed_need = history_fixture(50)
    closed_need["need_id"] = "need-closed"
    closed_need["stop_reason"] = "round_limit"
    closed_need["target"]["atom_id"] = "atom-closed"

    view = _view()
    view["research_scope"] = {"protocol": "edara.research-scope/candidate-v1"}
    view["atom_evidence_needs"] = [open_need, closed_need]
    projected = compact_decision_observation(view)
    assert projected["model_projection"]["version"] == RESEARCH_ONLY_PROJECTION

    open_mem, closed_mem = projected["atom_evidence_needs"]
    assert open_mem["history"][0]["cards"][0]["actual_relation"] == "contradicts"
    assert len(open_mem["history"][0]["reads"]) == 1
    assert "cards" not in closed_mem["history"][0]
    assert "reads" not in closed_mem["history"][0]
    assert closed_mem["history"][0]["read_count"] == 1
    assert closed_mem["history"][0]["card_refs"][0]["evidence_id"] == "evidence-fixture"
    assert "closed_need_details" in closed_mem["history"][0]["omitted"]


def test_selection_packet_hides_closed_atom_history_offers_and_tightens_stale_hits():
    open_need = history_fixture(10)
    open_need["need_id"] = "need-open"
    open_need["stop_reason"] = None
    open_need["history"][0]["job_id"] = "job-open-round"
    open_need["history"][0]["result"]["search"]["query_results"][0]["job_id"] = "job-open-query"

    closed_need = history_fixture(10)
    closed_need["need_id"] = "need-closed"
    closed_need["stop_reason"] = "no_new_facts"
    closed_need["history"][0]["job_id"] = "job-closed-round"
    closed_need["history"][0]["result"]["search"]["query_results"][0]["job_id"] = "job-closed-query"
    closed_need["history"][0]["result"]["cards"][0]["evidence_id"] = "ev-closed-card"

    view = _view()
    view["research_scope"] = {"protocol": "edara.research-scope/candidate-v1"}
    view["atom_evidence_needs"] = [open_need, closed_need]
    offers = offers_from_view(view)
    visible = visible_offers(offers, view)
    visible_targets = {
        offer.parameters.get("identity")
        for offer in visible
        if offer.action == "inspect" and offer.operation == "atom_history"
    }
    assert "job-open-round" in visible_targets
    assert "job-open-query" in visible_targets
    assert "job-closed-round" not in visible_targets
    assert "job-closed-query" not in visible_targets
    packet = selection_packet(offers, view)
    packet_offer_ids = {item["offer_id"] for item in packet["offers"]}
    assert packet_offer_ids == {item.offer_id for item in visible}

    stale_view = {
        **_view(),
        "research_scope": {"protocol": "edara.research-scope/candidate-v1"},
        "search_obligations": {"protocol": "idea-first-evidence/v3", "status": "ready"},
        "topic_core": {"protocol": "topic-core-first-atom/v2", "usable_for_idea": True},
        "atom_evidence_needs": [closed_need],
        "literature_hits": [{"hit_id": "stale-hit", "title": "Leftover hit"}],
    }
    assert independent_output_work(stale_view) is False
    # Verify _bound_source_admission_work rejects stale hits once scoped obligations are settled,
    # while explicit uploads or open obligations still count.
    from edara.framework.policy.offers import _bound_source_admission_work

    stale_offer = next(o for o in offers_from_view(stale_view) if o.action == "admit_evidence" and o.parameters.get("hit_id") == "stale-hit")
    assert _bound_source_admission_work(stale_view, stale_offer) is False

    upload_view = {**stale_view, "staged_documents": [{"document_sha256": "doc-sha", "title": "User PDF"}]}
    upload_offer = next(
        o for o in offers_from_view(upload_view)
        if o.action == "admit_evidence" and o.operation == "read_upload"
    )
    assert _bound_source_admission_work(upload_view, upload_offer) is True
    assert independent_output_work(upload_view) is True

    open_obligation_view = {**stale_view, "search_obligations": {"protocol": "idea-first-evidence/v3", "status": "atom_search_required"}}
    assert _bound_source_admission_work(open_obligation_view, stale_offer) is True
    assert independent_output_work(open_obligation_view) is True


def test_entrypoint_case_config_defaults_rubric_policy_to_v9():
    from edara.framework.bench import aiib, ideabench_run
    from edara.framework.research import rubrics

    case = {
        "case_id": "case-v9-default",
        "source_boundary": {
            "protocol": "literature-boundary/v1",
            "forbidden_identity_hashes": ["a" * 64],
            "cutoff_date": "2024-05-07",
            "seed_document_sha256s": ["b" * 64],
        },
    }
    assert rubrics.PROTOCOL == "stage-rubrics/v2"
    assert ideabench_run.case_config(case, {}, mode="fake")["rubric_policy"] == "stage-rubrics/v9"
    assert aiib.case_config(case, {}, mode="fake")["rubric_policy"] == "stage-rubrics/v9"
    assert ideabench_run.case_config(case, {"rubric_policy": "stage-rubrics/v6"}, mode="fake")["rubric_policy"] == "stage-rubrics/v6"
    assert ideabench_run.case_config(case, {"rubric_policy": "stage-rubrics/v8"}, mode="fake")["rubric_policy"] == "stage-rubrics/v8"
    assert aiib.case_config(case, {"rubric_policy": "stage-rubrics/v6"}, mode="fake")["rubric_policy"] == "stage-rubrics/v6"
    assert aiib.case_config(case, {"rubric_policy": "stage-rubrics/v7"}, mode="fake")["rubric_policy"] == "stage-rubrics/v7"


def test_research_design_v3_downstream_wiring(tmp_path):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.p1a.db import Database, now
    from edara.framework.p2.db import ensure_schema
    from edara.framework.policy import plan_completion
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.research import candidate_comparison, design_oversight
    from edara.framework.research.service import ResearchService
    from tests.framework.experiment_fixture import make_version
    from tests.framework.test_research_versions import approve, idea_request, promotion

    def approve_novelty(version, *, novelty_verdict="pass"):
        from edara.framework.research.fake import FakeStageClient
        from edara.framework.research.models import ExecutionContext, ReviewRequest
        from edara.framework.research.reviews import Reviewer, run_bundle

        class NoveltyClient(FakeStageClient):
            def response(self, request):
                data = super().response(request)
                if request.get("role") == "reviewer" and "contribution_novelty" in data.get("items", {}):
                    data["items"]["contribution_novelty"]["verdict"] = novelty_verdict
                    data["items"]["contribution_novelty"]["evidence_ids"] = ["e1"]
                return data

        reviewers = [
            Reviewer(
                f"fixture-reviewer-{idx}",
                "fixture",
                f"cfg-novelty-{idx}",
                NoveltyClient(db),
            )
            for idx in range(3)
        ]
        policy = svc.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
        bundle = svc.prepare_review(
            ReviewRequest(
                version_id=version["version_id"],
                expected_head=version["version_id"],
                expected_topic_contract_version=version["topic_contract_version"],
                idempotency_key="review-novelty-" + version["version_id"],
                mode="fake",
                execution_context=ExecutionContext(source="test", actor="operator"),
            ),
            policy,
        )
        run_bundle(db, bundle["bundle_id"], reviewers)
        return svc.eligibility(version["version_id"])

    assert design_oversight.is_exploratory("research-design/v3") is True
    assert design_oversight.is_exploratory("research-design/v1") is False

    db = Database(tmp_path / "research.db")
    try:
        ensure_schema(db)
        svc = ResearchService(db.conn)
        svc.initialize()
        contract = svc.register_contract({
            "topic": "Test research-design/v3 downstream wiring",
            "rq_ids": ["rq-1", "rq-2"],
            "research_questions": ["Does the contrast explain the outcome?", "Can it generalize?"],
            "scope_rq_ids": ["rq-1", "rq-2"],
            "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
        })
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("p", "Paper", "fixture", "raw-hash", "fixture", "fake", "parsed", stamp),
            )
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ("s", "p", 1, "Result", "Observed a bounded effect.", "section-hash", stamp),
            )
            for identity in ("e1", "e2"):
                conn.execute(
                    "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (identity, "p", "s", "atom", "A bounded effect was observed.", "{}", "Observed a bounded effect.", "admitted", "accepted_with_limits", stamp),
                )
            conn.execute(
                "INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("g", "missing_bridge", "The bridge has not been evaluated.", '["e1","e2"]', "[]", "[]", "A cross-condition comparison is missing.", '["rq-1"]', stamp),
            )
        from edara.framework.execution.context import execution_scope
        from edara.framework.experiments.service import ExperimentService
        science = PolicyScienceService(db.conn)
        science.initialize()
        initial_mandate = science.ensure_mandate(
            contract["version_id"],
            idea_portfolio={
                "protocol": "candidate-comparison/v2",
                "oversight_protocol": "research-design/v3",
                "supervision_protocol": "bounded-design/v2",
            },
        )
        experiments = ExperimentService(db.conn)
        experiments.initialize()
        with execution_scope(db, kind="experiment_authorize", source="human", config={"mode": "local"}) as execution:
            mandate = experiments.authorize({
                "job_id": execution["execution_id"],
                "expected_mandate_version": initial_mandate["mandate_version"],
                "idempotency_key": "authorize-v3-plan",
                "reason": "Authorize controlled experiment plan under research-design/v3",
            })["mandate"]
        idea_a = svc.create_version(idea_request(contract))
        idea_b = svc.create_version(
            idea_request(
                contract,
                artifact="idea-b",
                key="create-b",
                payload={**idea_a["payload"], "title": "Alternative bounded contrast"},
            )
        )
        assert approve(db, svc, idea_a, overrides={"contribution_novelty": "pass"})["qualification"] == "eligible"
        assert approve(db, svc, idea_b, overrides={"contribution_novelty": "pass"})["qualification"] == "eligible"

        with pytest.raises(FrameworkError) as promote_err:
            svc.promote(promotion(svc, idea_a))
        assert promote_err.value.code == "novelty_contrast_required"

        packet = candidate_comparison.build_packet(
            svc, candidate_comparison._candidate_versions(svc, svc.snapshot()["artifacts"])
        )
        assert packet["oversight_protocol"] == "research-design/v3"
        first_candidate_id = packet["candidate_mapping"]["A"]
        cmp_output = candidate_comparison.ComparisonOutput.model_validate({
            "protocol": "candidate-comparison-result/v2",
            "confidence": "uncertain",
            "priority": [
                {
                    "candidate_ref": "A",
                    "rationale": "Candidate A states a distinct falsifiable contrast hypothesis.",
                    "evidence_refs": [],
                    "novelty_status": "unconfirmed",
                    "contribution_refs": ["candidate:A/payload/mechanism"],
                    "contrast_basis": {
                        "covered_by_prior_work": "Prior observations measure baseline reserve levels.",
                        "new_prediction_or_test": "Prospective paired contrast on bridge mechanism.",
                        "research_value": "Resolves causal sensitivity under resource caps.",
                        "boundary": "Unconfirmed until paired test runs.",
                    },
                },
                {
                    "candidate_ref": "B",
                    "rationale": "Secondary comparison baseline.",
                    "evidence_refs": [],
                    "novelty_status": "unconfirmed",
                    "contribution_refs": [],
                },
            ],
            "pairings": [
                {
                    "left_ref": "A",
                    "right_ref": "B",
                    "relation": "distinct",
                    "left_work_refs": [],
                    "right_work_refs": [],
                    "reason": "Different operational mechanisms.",
                }
            ],
        })
        candidate_comparison.create_or_reuse(
            db.conn,
            research=svc,
            packet=packet,
            output=cmp_output,
            reviewer="fixture-comparator",
            job_id="job-cmp-v3",
            call_ids=[],
            cost_microusd=0,
        )
        svc.promote(promotion(svc, svc.get_version(first_candidate_id)))

        method = make_version(
            svc, contract, "method",
            {"title": "Measure the contrast", "steps": ["Measure each independent unit."],
             "validation": ["Compare the prespecified unit-level measurements."], "required_evidence": ["e1"]},
            [first_candidate_id],
        )
        method_elig = approve_novelty(method, novelty_verdict="pass")
        assert method_elig["qualification"] == "eligible"
        assert method_elig["novelty_status"] == "contrast_supported"

        proposal = make_version(
            svc, contract, "proposal",
            {"title": "A bounded measurement study", "problem": "The contrast is not measured.",
             "gap": "The empirical difference is unknown.", "idea": "Measure a bounded contrast prospectively.",
             "method": ["Measure independent units."], "validation": ["Report all declared observations."],
             "rq_coverage": {"rq-1": "direct"}},
            [method["version_id"]],
        )
        assert approve(db, svc, proposal)["qualification"] == "eligible"

        plan = make_version(
            svc, contract, "experiment_plan",
            {"proposal_version_id": proposal["version_id"], "mandate_version": mandate["mandate_version"], "rq_ids": ["rq-1"],
             "purpose": "exploratory", "objective": "Measure the contrast", "hypothesis": "The contrast changes measurements",
             "conditions": ["observed"], "falsification": "Measurements fail to show a difference", "independent_unit": "case_id",
             "sampling_plan": "Use all fixed independent cases once", "sample_size_rationale": "Feasibility observation",
             "units": ["u1", "u2"], "randomization": "Fixed order",
             "protocol": [{"node_id": "measure", "kind": "compute", "purpose": "Read independent measurements"}],
             "analysis": {"estimand": "Mean observed measurement", "metrics": ["measurement"], "independent_unit": "case_id",
                          "aggregation": "Mean over independent cases", "missing_rule": "error", "uncertainty_method": "Descriptive only",
                          "interpretation_rules": ["Report observations"]},
             "resource_requirements": {"cpu": True}, "stop_conditions": ["Stop at declared resource bounds"],
             "decision_rules": ["Decide whether a stronger design is needed"]},
            [proposal["version_id"]],
        )
        plan_elig = approve_novelty(plan, novelty_verdict="pass")
        assert plan_elig["qualification"] == "eligible"
        assert plan_elig["novelty_status"] == "contrast_supported"
        comp = plan_completion.completeness(db.conn, plan["version_id"])
        assert comp["complete"] is True
        assert comp["novelty_status"] == "contrast_supported"
        assert comp["innovation_supported"] is True
    finally:
        db.close()
