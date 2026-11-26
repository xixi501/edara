"""Phase 2 M2.1 unit tests: schema flattening, disposition/split contracts, operator unlock, and epistemic tags."""
from __future__ import annotations

import json
import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.epistemic import (
    EPISTEMIC_TAGS,
    PROSPECTIVE_STAGES,
    validate_epistemic_tags,
)
from edara.framework.domain.proposal_output import draft_schema as proposal_draft_schema
from edara.framework.domain.science_output import draft_schema as science_draft_schema
from edara.framework.domain.screening_output import validate_screenings
from edara.framework.execution.output_catalog import (
    _card,
    _exact_assessments,
    _review,
    _union,
    contract_for_call,
    preparation_output_schema,
)
from edara.framework.experiments.models import (
    AnalysisDefinition,
    ExperimentPlan,
    OutcomeDisposition,
    ProtocolNode,
    RequirementClassification,
    ResultAssessment,
    StudySynthesis,
)
from edara.framework.experiments.preparation_tools import tool_schemas
from edara.framework.research.models import P2IdeaDraft
from edara.framework.policy.author_contract import (
    IDEA_AUTHOR_CONTRACT,
    PLAN_AUTHOR_CONTRACT,
    idea_output_schema,
    plan_output_schema,
)
from edara.framework.policy.plan_revision import (
    PLAN_REVISION_CONTRACT,
    PLAN_SOURCE_CONTRACT,
    assemble_plan,
    configure_plan_packet,
)
from edara.framework.research import candidate_comparison
from edara.framework.topic.requirement_basis import Basis, validate as validate_basis

COMBINATOR_TOKENS = ('"oneOf"', '"allOf"', '"if"', '"then"', '"contains"')


def _assert_no_combinators(schema: dict, *, allow_anyof: bool = True) -> None:
    encoded = json.dumps(schema, ensure_ascii=False)
    for token in COMBINATOR_TOKENS:
        assert token not in encoded, f"Forbidden schema keyword {token} found in {encoded[:300]}"
    if not allow_anyof:
        assert '"anyOf"' not in encoded, f"Forbidden schema keyword anyOf found in {encoded[:300]}"


def _base_plan_payload() -> dict:
    return {
        "proposal_version_id": "prop-1",
        "mandate_version": "mandate-1",
        "rq_ids": ["rq-1"],
        "purpose": "exploratory",
        "objective": "Test a bounded prospective contrast.",
        "hypothesis": "Treatment changes the primary metric under controlled conditions.",
        "conditions": ["control", "treatment"],
        "falsification": "Metric delta <= 0 across repeated units refutes the hypothesis.",
        "independent_unit": "item",
        "sampling_plan": "Sample 20 balanced items per condition.",
        "sample_size_rationale": "20 items provides adequate baseline precision.",
        "units": ["u1", "u2"],
        "randomization": "Stratified random assignment per unit.",
        "protocol": [
            {"node_id": "run", "kind": "model", "purpose": "Run subject prompt", "user": "Evaluate item."}
        ],
        "analysis": AnalysisDefinition(
            estimand="Mean difference between treatment and control.",
            metrics=("accuracy",),
            independent_unit="item",
            aggregation="mean",
            missing_rule="error",
            uncertainty_method="bootstrap",
            interpretation_rules=("Support if lower CI > 0.",),
        ).model_dump(mode="json"),
        "resource_requirements": {},
        "stop_conditions": ["Budget exhausted"],
        "decision_rules": ["Support if accuracy improves by >= 5%."],
    }


def _plan_packet(*, revision: bool = False, version: str = PLAN_SOURCE_CONTRACT, retain: bool = False) -> dict:
    target = _base_plan_payload() if revision else None
    packet = {
        "topic": {"scope_rq_ids": ["rq-1"]},
        "upstream": [{"kind": "proposal", "version_id": "prop-1"}],
        "mandate_version": "mandate-1",
        "target": target,
        "experimental_materials": {
            "target_rq_ids": ["rq-1"],
            "resources": [],
            "resource_inventory": {"entries": [{"id": "model-1", "kind": "model"}]},
        },
        "plan_requirements": [{"requirement_id": "req-1", "text": "Define metric. Verify output."}],
    }
    if version == PLAN_AUTHOR_CONTRACT:
        packet["author_contract_version"] = PLAN_AUTHOR_CONTRACT
        if retain:
            packet["retain_plan_version"] = "plan-v1"
        return packet
    if retain:
        packet["retain_plan_version"] = "plan-v1"
    return configure_plan_packet(
        packet,
        base_version_id="plan-v1" if revision else None,
        retain_plan_eligible=retain,
        version=version,
    )


def _comparison_packet(*, oversight: str | None = None) -> dict:
    packet = {
        "protocol": candidate_comparison.PROTOCOL,
        "candidates": [
            {
                "candidate_ref": "A",
                "payload": {"mechanism": "Mech A", "prediction": "Pred A", "falsifier": "Fals A"},
                "evidence": [{"evidence_id": "ev-a", "paper_id": "paper-1"}],
            },
            {
                "candidate_ref": "B",
                "payload": {"mechanism": "Mech B", "prediction": "Pred B", "falsifier": "Fals B"},
                "evidence": [{"evidence_id": "ev-b", "paper_id": "paper-1"}],
            },
        ],
    }
    if oversight:
        packet["oversight_protocol"] = oversight
    return packet


def test_model_json_schemas_have_no_non_linear_combinators():
    for model in (
        ProtocolNode,
        RequirementClassification,
        ExperimentPlan,
        ResultAssessment,
        StudySynthesis,
        Basis,
        P2IdeaDraft,
    ):
        _assert_no_combinators(model.model_json_schema(), allow_anyof=True)


def test_candidate_comparison_output_schema_is_completely_flat():
    for oversight in (None, "research-design/v1", "research-design/v4"):
        packet = _comparison_packet(oversight=oversight)
        schema = candidate_comparison.output_schema(packet)
        _assert_no_combinators(schema, allow_anyof=False)
        priority = schema["$defs"]["Priority"]
        assert priority["properties"]["candidate_ref"]["enum"] == ["A", "B"]
        pair = schema["$defs"]["PairComparison"]
        assert pair["properties"]["left_ref"]["enum"] == ["A", "B"]
        assert pair["properties"]["right_ref"]["enum"] == ["A", "B"]
        assert schema["properties"]["priority"]["minItems"] == 2
        assert schema["properties"]["priority"]["maxItems"] == 2
        assert schema["properties"]["pairings"]["minItems"] == 1
        assert schema["properties"]["pairings"]["maxItems"] == 1
        if oversight:
            assert "contrast_basis" in priority["properties"]
            assert "contrast_basis" not in priority.get("required", [])
        else:
            assert "contrast_basis" not in priority["properties"]


def test_plan_output_schema_has_no_combinators_or_anyof():
    for version in (PLAN_AUTHOR_CONTRACT, PLAN_REVISION_CONTRACT, PLAN_SOURCE_CONTRACT):
        for revision in (False, True):
            if version == PLAN_AUTHOR_CONTRACT and revision:
                continue
            for retain in (False, True) if revision else (False,):
                packet = _plan_packet(revision=revision, version=version, retain=retain)
                schema = plan_output_schema(packet)
                _assert_no_combinators(schema, allow_anyof=False)


def test_screening_and_output_catalog_schemas_have_no_combinators():
    _assert_no_combinators(proposal_draft_schema("check_candidate"), allow_anyof=True)
    _assert_no_combinators(science_draft_schema("acquire"), allow_anyof=True)
    _assert_no_combinators(_card(), allow_anyof=False)

    rev_pkt = {
        "packet": {
            "target": {"kind": "idea", "version_id": "v1", "payload": {"prediction": "P"}},
            "evidence": [{"evidence_id": "ev-1"}],
            "required_criteria": ["grounding", "rq:1"],
        }
    }
    _assert_no_combinators(_review(rev_pkt, False), allow_anyof=False)
    _assert_no_combinators(_review({**rev_pkt, "disputed_criteria": ["rq:1"]}, True), allow_anyof=False)

    exact = {
        "$defs": {"Item": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
        "type": "object",
        "properties": {"assessments": {"type": "array", "items": {"$ref": "#/$defs/Item"}}},
    }
    _exact_assessments(exact, "Item", "id", ["a", "b"])
    _assert_no_combinators(exact, allow_anyof=False)

    union_schema = _union([
        {"type": "object", "properties": {"offer_id": {"enum": ["o1"]}, "reason": {"type": "string"}, "research_task": {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}}, "required": ["offer_id", "reason", "research_task"], "additionalProperties": False},
        {"type": "object", "properties": {"offer_id": {"enum": ["o2"]}, "reason": {"type": "string"}, "research_task": {"type": "object", "properties": {"b": {"type": "integer"}}, "required": [], "additionalProperties": False}}, "required": ["offer_id", "reason", "research_task"], "additionalProperties": False},
    ])
    _assert_no_combinators(union_schema, allow_anyof=False)

    prep_pkt = {
        "protocol": "experiment-preparation/v1",
        "plan_version_id": "plan-1",
        "plan": {"protocol": [{"node_id": "n1", "kind": "compute"}]},
        "tool_schemas": tool_schemas(),
    }
    _assert_no_combinators(preparation_output_schema(prep_pkt), allow_anyof=True)

    for retired_role in ("policy_evidence_assessment", "policy_selection"):
        with pytest.raises(FrameworkError) as exc:
            contract_for_call(retired_role, json.dumps({}))
        assert exc.value.code == "output_contract_missing"

    from edara.framework.execution.output_catalog import _AUTHORS, _MODELS
    for role in sorted(_MODELS):
        if role in {"edge_critic_batch", "atom_evidence_relations", "atom_evidence_sections", "preparation_step"}:
            continue
        _assert_no_combinators(contract_for_call(role, json.dumps({})).output_schema, allow_anyof=True)
    for role in sorted(_AUTHORS):
        if role == "idea":
            p = {"author_contract_version": "idea-evidence/v1", "evidence": [{"evidence_id": "e1"}]}
        else:
            p = {}
        _assert_no_combinators(contract_for_call(f"policy_author_{role}", json.dumps(p)).output_schema, allow_anyof=True)

    ripr = contract_for_call(
        "research_idea_portfolio_reviewer",
        json.dumps({"protocol": "idea-portfolio-review/v1", "candidates": [{"candidate_ref": "A"}, {"candidate_ref": "B"}]}),
    ).output_schema
    _assert_no_combinators(ripr, allow_anyof=False)


def test_python_validators_still_reject_invalid_inputs():
    with pytest.raises(ValidationError):
        ProtocolNode(node_id="n1", kind="model", purpose="Run model", user="   ")
    assert ProtocolNode(node_id="n2", kind="compute", purpose="Run script").kind == "compute"

    with pytest.raises(ValidationError):
        RequirementClassification(
            requirement_id="r1",
            reason="Invalid both forms",
            verification_stage="design",
            parts=[{"verification_stage": "design", "quote": "Define metric."}],
        )
    with pytest.raises(ValidationError):
        RequirementClassification(requirement_id="r1", reason="Invalid neither form")
    assert RequirementClassification(requirement_id="r1", reason="Valid whole form", verification_stage="design").verification_stage == "design"

    with pytest.raises(FrameworkError, match="non-user source_ref"):
        validate_basis(
            {"scope": {"origin": "user_requirement", "source_ref": "source_context", "quote": "q", "reason": "valid reason"}},
            {"scope"},
            {"scope"},
            {"user_topic": "q", "source_context": "q"},
        )

    with pytest.raises(FrameworkError, match="nonempty actual source spans"):
        validate_screenings([{"source_id": "s1", "judgment": "relevant", "basis": "read_spans", "span_ids": []}], "sources")
    with pytest.raises(FrameworkError, match="empty array"):
        validate_screenings([{"source_id": "s1", "judgment": "excluded", "basis": "catalog", "span_ids": ["sp1"]}], "sources")
    with pytest.raises(FrameworkError, match="only permits excluded"):
        validate_screenings([{"source_id": "s1", "judgment": "relevant", "basis": "catalog", "span_ids": []}], "sources", reviewer=False)
    validate_screenings([{"source_id": "s1", "judgment": "relevant", "basis": "catalog", "span_ids": []}], "sources", reviewer=True)


def test_candidate_comparison_validate_output_enforces_all_conditional_rules():
    packet = _comparison_packet(oversight="research-design/v1")
    valid = {
        "protocol": candidate_comparison.OUTPUT_PROTOCOL,
        "confidence": "supported",
        "priority": [
            {
                "candidate_ref": "A",
                "rationale": "Grounded contrast.",
                "evidence_refs": ["ev-a"],
                "novelty_status": "contrast_supported",
                "contribution_refs": ["candidate:A/payload/mechanism"],
                "contrast_basis": {
                    "covered_by_prior_work": "Prior work covers static case.",
                    "new_prediction_or_test": "Predicts dynamic threshold.",
                    "research_value": "Separates mechanisms.",
                    "boundary": "Within supplied evidence.",
                },
            },
            {
                "candidate_ref": "B",
                "rationale": "Grounded contrast B.",
                "evidence_refs": ["ev-b"],
                "novelty_status": "contrast_supported",
                "contribution_refs": ["candidate:B/payload/mechanism"],
                "contrast_basis": {
                    "covered_by_prior_work": "Prior work covers static case.",
                    "new_prediction_or_test": "Predicts second threshold.",
                    "research_value": "Separates second mechanism.",
                    "boundary": "Within supplied evidence.",
                },
            },
        ],
        "pairings": [
            {
                "left_ref": "A",
                "right_ref": "B",
                "relation": "distinct",
                "left_work_refs": ["ev-a"],
                "right_work_refs": ["ev-b"],
                "reason": "Different mechanisms.",
            }
        ],
    }
    assert candidate_comparison.validate_output(packet, valid).confidence == "supported"

    missing_basis = json.loads(json.dumps(valid))
    missing_basis["priority"][0].pop("contrast_basis")
    with pytest.raises(FrameworkError, match="supported difference"):
        candidate_comparison.validate_output(packet, missing_basis)

    bad_work_ref = json.loads(json.dumps(valid))
    bad_work_ref["pairings"][0]["right_work_refs"] = ["ev-a"]
    with pytest.raises(FrameworkError, match="not bound"):
        candidate_comparison.validate_output(packet, bad_work_ref)

    bad_contrib = json.loads(json.dumps(valid))
    bad_contrib["priority"][0]["contribution_refs"] = ["candidate:A/payload/operator"]
    with pytest.raises(FrameworkError, match="substantive"):
        candidate_comparison.validate_output(packet, bad_contrib)


def test_plan_revision_mutual_exclusion_and_mode_validation():
    packet = _plan_packet(revision=True, version=PLAN_SOURCE_CONTRACT, retain=True)
    mixed_policy = {
        "base_version_id": "plan-v1",
        "replacements": {"objective": "Changed objective."},
        "needs_policy": "scope_change",
        "reason": "Cannot mix both modes.",
    }
    with pytest.raises(FrameworkError, match="combine"):
        assemble_plan(mixed_policy, packet)

    mixed_keep = {
        "keep_plan": True,
        "plan_version_id": "plan-v1",
        "replacements": {"objective": "Changed objective."},
        "reason": "Cannot mix keep and edit.",
    }
    with pytest.raises(FrameworkError, match="combine"):
        assemble_plan(mixed_keep, packet)

    no_mode = {"base_version_id": "plan-v1", "reason": "Missing mode selection."}
    with pytest.raises(FrameworkError, match="explicit replacements, needs_policy, or keep_plan"):
        assemble_plan(no_mode, packet)

    keep_ok = {"keep_plan": True, "plan_version_id": "plan-v1", "reason": "Retain qualified plan."}
    assert assemble_plan(keep_ok, packet) == keep_ok


def test_experiment_plan_split_id_outcome_disposition_and_operator_unlock():
    plan_default = ExperimentPlan.model_validate(_base_plan_payload())
    assert plan_default.dataset_split_id == "default"

    plan_split = ExperimentPlan.model_validate({**_base_plan_payload(), "dataset_split_id": "dev_split_1"})
    assert plan_split.dataset_split_id == "dev_split_1"

    with pytest.raises(ValidationError):
        ExperimentPlan.model_validate({**_base_plan_payload(), "dataset_split_id": ""})

    claim = {
        "claim_id": "c1",
        "rq_ids": ["rq-1"],
        "text": "Observed outcome matches null hypothesis.",
        "relation": "bounds",
        "result_ids": ["res-1"],
    }
    for disp in ("positive_supported", "negative_refuted", "null_no_effect", "inconclusive_underpowered", "execution_failed"):
        ra = ResultAssessment(
            plan_version_id="plan-1",
            rq_ids=["rq-1"],
            result_ids=["res-1"],
            claims=[claim],
            outcome_disposition=disp,
            recommended_action="synthesize_study",
        )
        ss = StudySynthesis(
            proposal_version_id="prop-1",
            rq_ids=["rq-1"],
            assessment_version_ids=["ra-1"],
            experiment_ids=["exp-1"],
            claims=[claim],
            disclosures=[{"experiment_id": "exp-1"}],
            outcome_disposition=disp,
            reproducibility="Frozen seed and config.",
        )
        assert ra.outcome_disposition == disp
        assert ss.outcome_disposition == disp

    with pytest.raises(ValidationError):
        ResultAssessment(
            plan_version_id="plan-1",
            rq_ids=["rq-1"],
            result_ids=["res-1"],
            claims=[claim],
            outcome_disposition="invalid_disposition",
            recommended_action="conclude",
        )

    transfer = P2IdeaDraft(
        title="Transfer operator idea",
        gap_id="g1",
        operator="transfer",
        mechanism="Cross-domain transfer mechanism.",
        prediction="Transfer prediction.",
        falsifier="Transfer falsifier.",
    )
    assert transfer.operator == "transfer"
    custom = P2IdeaDraft(
        title="Custom operator idea",
        gap_id="g1",
        operator="custom_mechanism",
        mechanism="Custom causal mechanism.",
        prediction="Custom prediction.",
        falsifier="Custom falsifier.",
    )
    assert custom.operator == "custom_mechanism"
    schema = idea_output_schema({"author_contract_version": IDEA_AUTHOR_CONTRACT, "evidence": [{"evidence_id": "ev-1"}]})
    assert "enum" not in schema["properties"]["operator"]


def test_epistemic_tags_prospective_ban_grounding_and_counts():
    assert EPISTEMIC_TAGS == ("[OBSERVED_DATA]", "[CITED_LITERATURE]", "[INTERPRETATION]")
    assert PROSPECTIVE_STAGES == frozenset({"idea", "method", "proposal", "experiment_plan"})

    for stage in sorted(PROSPECTIVE_STAGES):
        with pytest.raises(FrameworkError) as exc:
            validate_epistemic_tags(
                stage,
                {"nested": {"note": "Contains [OBSERVED_DATA] metric=0.95"}},
                admitted_evidence_ids={"ev-1"},
            )
        assert exc.value.code == "epistemic_observed_data_forbidden"

    # Reopen drafts ban [OBSERVED_DATA] even on retrospective stage names.
    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "result_assessment",
            {"summary": "[OBSERVED_DATA] accuracy=0.91"},
            admitted_evidence_ids={"ev-1"},
            observed_result_ids={"res-1"},
            is_reopen_draft=True,
        )
    assert exc.value.code == "epistemic_observed_data_forbidden"

    # Retrospective non-reopen allows [OBSERVED_DATA].
    counts = validate_epistemic_tags(
        "result_assessment",
        {
            "summary": "[OBSERVED_DATA] Accuracy 0.91. [OBSERVED_DATA] Loss 0.12.",
            "claims": [
                {
                    "text": "[CITED_LITERATURE] Baseline was 0.80. [INTERPRETATION] Improvement is consistent.",
                    "supporting_refs": ["ev-1", "res-1"],
                    "falsification_link": "Refuted if control matches 0.91.",
                }
            ],
        },
        admitted_evidence_ids={"ev-1"},
        observed_result_ids={"res-1"},
        is_reopen_draft=False,
    )
    assert counts == {"observed_data": 2, "cited_literature": 1, "interpretation": 1}

    # Unbound [CITED_LITERATURE] in flat or nested claim object raises epistemic_citation_unbound.
    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "idea",
            {"mechanism": "[CITED_LITERATURE] Prior study showed X.", "evidence_ids": ["unadmitted"]},
            admitted_evidence_ids={"ev-1"},
        )
    assert exc.value.code == "epistemic_citation_unbound"

    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "proposal",
            {
                "evidence_ids": ["ev-1"],
                "claims": [{"text": "[CITED_LITERATURE] Claim without own ref.", "evidence_ids": []}],
            },
            admitted_evidence_ids={"ev-1"},
        )
    assert exc.value.code == "epistemic_citation_unbound"

    # Ungrounded [INTERPRETATION] (missing supporting_refs or missing falsification) raises epistemic_interpretation_ungrounded.
    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "idea",
            {
                "prediction": "[INTERPRETATION] X improves Y.",
                "supporting_refs": [],
                "falsifier": "Refuted if Y drops.",
            },
            admitted_evidence_ids={"ev-1"},
        )
    assert exc.value.code == "epistemic_interpretation_ungrounded"

    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "experiment_plan",
            {
                "hypothesis": "[INTERPRETATION] X improves Y.",
                "evidence_ids": ["ev-1"],
                "falsification": "   ",
            },
            admitted_evidence_ids={"ev-1"},
        )
    assert exc.value.code == "epistemic_interpretation_ungrounded"

    # Valid prospective payload with [CITED_LITERATURE] and [INTERPRETATION].
    prospective_counts = validate_epistemic_tags(
        "idea",
        {
            "mechanism": "[CITED_LITERATURE] Prior work establishes A.",
            "prediction": "[INTERPRETATION] Under B, A yields C.",
            "falsifier": "If C <= baseline under B, falsified.",
            "evidence_ids": ["ev-1"],
        },
        admitted_evidence_ids={"ev-1"},
    )
    assert prospective_counts == {"observed_data": 0, "cited_literature": 1, "interpretation": 1}


def test_epistemic_tags_reject_dict_key_observed_data_and_unbound_key_citations():
    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "experiment_plan",
            {"resource_requirements": {"[OBSERVED_DATA]": {"gpu_hours": 1}}},
            admitted_evidence_ids={"ev-1"},
        )
    assert exc.value.code == "epistemic_observed_data_forbidden"

    with pytest.raises(FrameworkError) as reopen_exc:
        validate_epistemic_tags(
            "result_assessment",
            {"notes": {"[OBSERVED_DATA] leaked": "val"}},
            admitted_evidence_ids={"ev-1"},
            observed_result_ids={"res-1"},
            is_reopen_draft=True,
        )
    assert reopen_exc.value.code == "epistemic_observed_data_forbidden"

    with pytest.raises(FrameworkError) as key_cit_exc:
        validate_epistemic_tags(
            "idea",
            {"[CITED_LITERATURE] key": "claim", "evidence_ids": []},
            admitted_evidence_ids={"ev-1"},
        )
    assert key_cit_exc.value.code == "epistemic_citation_unbound"


def test_epistemic_tags_catch_whitespace_and_case_variants_in_values_keys_and_service():
    from edara.framework.research.service import scientific_payload

    for variant in (
        "[observed_data]",
        "[Observed_Data]",
        "[ OBSERVED_DATA ]",
        "[OBSERVED DATA]",
        "[  observed  data  ]",
    ):
        with pytest.raises(FrameworkError) as val_exc:
            validate_epistemic_tags(
                "experiment_plan",
                {"objective": f"{variant} accuracy=0.95"},
                admitted_evidence_ids={"ev-1"},
            )
        assert val_exc.value.code == "epistemic_observed_data_forbidden"

        with pytest.raises(FrameworkError) as key_exc:
            validate_epistemic_tags(
                "experiment_plan",
                {"resource_requirements": {variant: {"acc": 0.95}}},
                admitted_evidence_ids={"ev-1"},
            )
        assert key_exc.value.code == "epistemic_observed_data_forbidden"

    # End-to-end through scientific_payload
    with pytest.raises(FrameworkError) as svc_exc:
        scientific_payload(
            "experiment_plan",
            {**_base_plan_payload(), "objective": "[observed_data] We observed 99% accuracy on heldout set."},
            admitted_evidence_ids={"ev-seed"},
        )
    assert svc_exc.value.code == "epistemic_observed_data_forbidden"

    for cit_variant in ("[cited_literature]", "[ CITED_LITERATURE ]", "[cited literature]", "[Cited_Literature]"):
        with pytest.raises(FrameworkError) as cit_exc:
            validate_epistemic_tags(
                "idea",
                {"mechanism": f"{cit_variant} x", "evidence_ids": []},
                admitted_evidence_ids={"ev-1"},
            )
        assert cit_exc.value.code == "epistemic_citation_unbound"

        with pytest.raises(FrameworkError) as cit_key_exc:
            validate_epistemic_tags(
                "idea",
                {f"{cit_variant} key": "x", "evidence_ids": []},
                admitted_evidence_ids={"ev-1"},
            )
        assert cit_key_exc.value.code == "epistemic_citation_unbound"

    for int_variant in ("[interpretation]", "[ INTERPRETATION ]", "[Interpretation]"):
        with pytest.raises(FrameworkError) as int_exc:
            validate_epistemic_tags(
                "idea",
                {"prediction": f"{int_variant} x"},
                admitted_evidence_ids={"ev-1"},
            )
        assert int_exc.value.code == "epistemic_interpretation_ungrounded"

        with pytest.raises(FrameworkError) as int_key_exc:
            validate_epistemic_tags(
                "idea",
                {f"{int_variant} key": "x", "evidence_ids": ["ev-1"]},
                admitted_evidence_ids={"ev-1"},
            )
        assert int_key_exc.value.code == "epistemic_interpretation_ungrounded"

    # Retrospective non-reopen counts normalized variants properly when grounded.
    retro_counts = validate_epistemic_tags(
        "result_assessment",
        {
            "summary": "[observed_data] a=1. [ OBSERVED DATA ] b=2.",
            "evidence_ids": ["ev-1"],
            "falsification": "Refuted if delta <= 0.",
            "notes": {
                "[ cited_literature ]": "Prior study.",
                "[ INTERPRETATION ]": "Consistent.",
            },
        },
        admitted_evidence_ids={"ev-1"},
        observed_result_ids={"res-1"},
    )
    assert retro_counts == {"observed_data": 2, "cited_literature": 1, "interpretation": 1}


def test_epistemic_tags_block_claims_dict_parent_ref_inheritance():
    # Claim dict omitting evidence_ids must NOT inherit root payload["evidence_ids"].
    with pytest.raises(FrameworkError) as exc:
        validate_epistemic_tags(
            "proposal",
            {
                "evidence_ids": ["e1"],
                "claims": [{"section": "problem", "text": "[CITED_LITERATURE] unbound"}],
            },
            admitted_evidence_ids={"e1"},
        )
    assert exc.value.code == "epistemic_citation_unbound"

    # Nested dict inside a claim dict without own refs must NOT inherit root payload["evidence_ids"].
    with pytest.raises(FrameworkError) as nested_exc:
        validate_epistemic_tags(
            "proposal",
            {
                "evidence_ids": ["e1"],
                "claims": [{"section": "problem", "details": {"text": "[CITED_LITERATURE] nested unbound"}}],
            },
            admitted_evidence_ids={"e1"},
        )
    assert nested_exc.value.code == "epistemic_citation_unbound"

    # Bare string directly inside claims list must NOT inherit root payload["evidence_ids"].
    with pytest.raises(FrameworkError) as bare_exc:
        validate_epistemic_tags(
            "proposal",
            {"evidence_ids": ["e1"], "claims": ["[CITED_LITERATURE] bare string"]},
            admitted_evidence_ids={"e1"},
        )
    assert bare_exc.value.code == "epistemic_citation_unbound"

    # [INTERPRETATION] inside claim dict without own supporting refs must NOT inherit root refs.
    with pytest.raises(FrameworkError) as interp_exc:
        validate_epistemic_tags(
            "proposal",
            {
                "evidence_ids": ["e1"],
                "falsification": "Refuted if control matches.",
                "claims": [{"section": "problem", "text": "[INTERPRETATION] unbound"}],
            },
            admitted_evidence_ids={"e1"},
        )
    assert interp_exc.value.code == "epistemic_interpretation_ungrounded"

    # Claim dict with its own unadmitted evidence_ids cannot fall back to root admitted evidence_ids.
    with pytest.raises(FrameworkError) as own_bad_exc:
        validate_epistemic_tags(
            "proposal",
            {
                "evidence_ids": ["e1"],
                "claims": [{"evidence_ids": ["e2"], "details": {"text": "[CITED_LITERATURE] wrong own ref"}}],
            },
            admitted_evidence_ids={"e1"},
        )
    assert own_bad_exc.value.code == "epistemic_citation_unbound"

    # Claim dict with its own admitted evidence_ids passes (including nested dict inside the claim).
    ok_counts = validate_epistemic_tags(
        "proposal",
        {
            "evidence_ids": ["e1"],
            "claims": [
                {"evidence_ids": ["e1"], "text": "[CITED_LITERATURE] bound"},
                {"evidence_ids": ["e2"], "details": {"text": "[CITED_LITERATURE] nested bound"}},
            ],
        },
        admitted_evidence_ids={"e1", "e2"},
    )
    assert ok_counts == {"observed_data": 0, "cited_literature": 2, "interpretation": 0}


def test_p2_idea_revision_contract_handles_unlocked_optional_operator_and_locked_fields():
    from edara.framework.execution.output_contract import OutputIssue, decode_output

    unbound = contract_for_call("p2_idea_revision", json.dumps({}))
    _assert_no_combinators(unbound.output_schema, allow_anyof=True)
    assert "operator" not in unbound.output_schema.get("required", [])

    bound = contract_for_call(
        "p2_idea_revision",
        json.dumps({"idea": {"gap_id": "gap-1", "operator": "transfer"}}),
    )
    _assert_no_combinators(bound.output_schema, allow_anyof=True)
    assert bound.output_schema["properties"]["gap_id"] == {"const": "gap-1"}
    assert bound.output_schema["properties"]["operator"] == {"const": "transfer"}

    valid_payload = {
        "title": "Transfer mechanism test",
        "gap_id": "gap-1",
        "operator": "transfer",
        "mechanism": "Apply the mechanism to a bounded target domain.",
        "prediction": "Measured contrast remains positive under transfer.",
        "falsifier": "Contrast disappears under the transferred domain.",
    }
    assert decode_output(valid_payload, bound)["payload"] == valid_payload
    with pytest.raises(OutputIssue):
        decode_output({**valid_payload, "operator": "combine"}, bound)


def test_candidate_comparison_output_schema_enforces_flat_union_reference_enums():
    import jsonschema

    packet = _comparison_packet()
    schema = candidate_comparison.output_schema(packet)
    _assert_no_combinators(schema, allow_anyof=False)
    priority = schema["$defs"]["Priority"]
    pair = schema["$defs"]["PairComparison"]
    assert priority["properties"]["evidence_refs"]["items"] == {"type": "string", "enum": ["ev-a", "ev-b"]}
    assert priority["properties"]["contribution_refs"]["items"] == {
        "type": "string",
        "enum": [
            "candidate:A/payload/falsifier",
            "candidate:A/payload/mechanism",
            "candidate:A/payload/prediction",
            "candidate:B/payload/falsifier",
            "candidate:B/payload/mechanism",
            "candidate:B/payload/prediction",
        ],
    }
    assert pair["properties"]["left_work_refs"]["items"] == {"type": "string", "enum": ["ev-a"]}
    assert pair["properties"]["right_work_refs"]["items"] == {"type": "string", "enum": ["ev-b"]}

    valid = candidate_comparison.fixture_unknown_output(packet)
    jsonschema.validate(valid, schema)

    foreign_ev = json.loads(json.dumps(valid))
    foreign_ev["priority"][0]["evidence_refs"] = ["unbound-evidence"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(foreign_ev, schema)

    wrong_side_work = json.loads(json.dumps(valid))
    wrong_side_work["pairings"][0]["right_work_refs"] = ["ev-a"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(wrong_side_work, schema)
