"""Valid empty gap observations keep paid calls and unresolved science intact."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import native_proposal_fixture as native
import research_fixture as research
from proposal_fixture import _execute
from test_agent_evidence_gap_scope import source, source_bundle
from test_agent_evidence_planning import _reach_gap

from edara.errors import ArtifactValidationError
from edara.agent.evidence_scope import validate_result_scope
from edara.agent.research_evidence_contracts import (
    RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
    build_research_artifact_collection, validate_research_artifact_collection,
)
from edara.agent.research_evidence_skills import (
    EvidenceStatementExtractSkill, EvidenceRelationReviewSkill, EvidenceGraphBuildSkill,
    EVIDENCE_STATEMENT_CAPABILITY, EVIDENCE_RELATION_CAPABILITY,
    EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY, ZERO_SHA256,
)
from edara.agent.research_list import single_batch


class EmptyProposer:
    def extract_statements(self, **kwargs):
        return single_batch([], None, research.ZERO_USAGE)


class NoReviewer:
    def review_relations(self, **kwargs):
        pytest.fail("An empty candidate set must not call Reviewer.")


def empty_results(source):
    workspace, inputs, _, _, _ = source
    extraction = EvidenceStatementExtractSkill(workspace, EmptyProposer(), native_gaps=True)
    extracted = _execute(extraction, inputs)
    review_inputs = {key: inputs[key] for key in (
        "atom_set_sha256", "evidence_plan_sha256", "evidence_gap_sha256")}
    review_inputs["statement_index_sha256"] = extracted["outputs"]["statement_index_sha256"]
    reviewer = EvidenceRelationReviewSkill(
        workspace, NoReviewer(), native.c.f.IDENTITY, native_gaps=True)
    reviewed = _execute(reviewer, review_inputs)
    return [(extraction, inputs, extracted), (reviewer, review_inputs, reviewed)]


@pytest.mark.parametrize("kind", ["evidence_statements", "evidence_relations"])
def test_empty_collection_requires_its_new_explicit_contract(kind):
    fields = dict(collection_kind=kind, source_sha256="a" * 64, items=[])
    with pytest.raises(ArtifactValidationError):
        build_research_artifact_collection(**fields)
    value = build_research_artifact_collection(
        **fields, schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA)
    assert validate_research_artifact_collection(value) == value
    assert value["items"] == []
    for invalid in (None, {}, (), ""):
        with pytest.raises(ArtifactValidationError):
            validate_research_artifact_collection(dict(value, items=invalid))


@pytest.mark.parametrize("kind", [
    "atom_reviews", "fulltext_receipts", "parsed_papers", "passage_selections",
])
def test_new_collection_version_does_not_expand_other_kinds(kind):
    with pytest.raises(ArtifactValidationError):
        build_research_artifact_collection(
            schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
            collection_kind=kind, source_sha256="a" * 64, items=["b" * 64])


def test_empty_scope_is_inconclusive_and_review_has_no_model_work(source):
    workspace, _, _, _, _ = source
    for skill, inputs, result in empty_results(source):
        assert result["status"] == "completed" and result["outcome"] == "inconclusive"
        assert result["failure_class"] is None and result["evidence_status"] == "not_assessed"
        is_extract = skill.skill_spec["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
        assert skill.skill_spec["skill_version"] == ("v5" if is_extract else "v4")
        assert result["reason_code"] == (
            "no_source_bound_statement_candidates" if is_extract else "no_statement_candidates_to_review")
        count, field = ("statement_count", "statement_index_sha256") if is_extract else (
            "accepted_count", "relation_index_sha256")
        assert result["outputs"][count] == 0
        index = workspace.read_json(result["outputs"][field])
        assert index["schema_version"] == RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA
        assert index["items"] == []
        validate_result_scope(dict(invocation=dict(
            capability_id=skill.skill_spec["capability_id"], inputs=inputs),
            skill_spec=skill.skill_spec), result, workspace.read_json)
        if not is_extract:
            assert result["usage"] == dict(
                model_calls=0, network_requests=0, cost_microusd=0, executor_calls=1)


@pytest.mark.parametrize("stage", [0, 1])
@pytest.mark.parametrize("mutation", ["count", "positive", "no_gap", "old_version", "wrong_plan"])
def test_empty_results_cannot_forge_progress_or_old_scope_contracts(source, stage, mutation):
    workspace, _, _, _, _ = source
    skill, inputs, result = empty_results(source)[stage]
    prepared = dict(invocation=dict(capability_id=skill.skill_spec["capability_id"],
                                   inputs=deepcopy(inputs)),
                    skill_spec=deepcopy(skill.skill_spec))
    result = deepcopy(result)
    if mutation == "count":
        result["outputs"]["statement_count" if stage == 0 else "accepted_count"] = 1
    elif mutation == "positive":
        result["outcome"] = "positive"
    elif mutation == "no_gap":
        prepared["invocation"]["inputs"]["evidence_gap_sha256"] = ZERO_SHA256
    elif mutation == "old_version":
        prepared["skill_spec"]["skill_version"] = "v4" if stage == 0 else "v3"
    else:
        field = "statement_index_sha256" if stage == 0 else "relation_index_sha256"
        old = workspace.read_json(result["outputs"][field])
        forged = build_research_artifact_collection(
            schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
            collection_kind=old["collection_kind"], source_sha256="f" * 64, items=[])
        result["outputs"][field] = workspace.write_json(forged)["sha256"]
    with pytest.raises(ArtifactValidationError):
        validate_result_scope(prepared, result, workspace.read_json)


def test_empty_extraction_without_gap_and_graph_without_prior_are_rejected(source):
    workspace, inputs, plan, _, _ = source
    with pytest.raises(ArtifactValidationError):
        _execute(EvidenceStatementExtractSkill(workspace, EmptyProposer(), native_gaps=True),
                 dict(inputs, evidence_gap_sha256=ZERO_SHA256))
    (_, _, extracted), (_, _, reviewed) = empty_results(source)
    with pytest.raises(ArtifactValidationError):
        _execute(EvidenceGraphBuildSkill(workspace), dict(
            evidence_plan_sha256=inputs["evidence_plan_sha256"],
            focus_portfolio_sha256=plan["focus_portfolio_sha256"],
            prior_evidence_graph_sha256=ZERO_SHA256,
            statement_index_sha256=extracted["outputs"]["statement_index_sha256"],
            relation_index_sha256=reviewed["outputs"]["relation_index_sha256"]))


def test_empty_review_cannot_claim_paid_or_independent_model_work(source):
    workspace, _, _, _, _ = source
    skill, inputs, result = empty_results(source)[1]
    prepared = dict(invocation=dict(capability_id=EVIDENCE_RELATION_CAPABILITY, inputs=inputs),
                    skill_spec=skill.skill_spec)
    for field in ("model_calls", "cost_microusd", "network_requests"):
        forged = deepcopy(result)
        forged["usage"][field] = 1
        with pytest.raises(ArtifactValidationError):
            validate_result_scope(prepared, forged, workspace.read_json)


@pytest.mark.parametrize("members", [[], ["b" * 64]])
def test_new_collection_keeps_plan_and_member_invalidation_dependencies(members):
    from edara.agent.research_impact import input_versions, revision_impact
    from test_joint_proposal_control import execution, plan_node
    values = {}
    def collection(kind, source_sha, items):
        value = build_research_artifact_collection(
            schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
            collection_kind=kind, source_sha256=source_sha, items=items)
        from edara.agent.skill_contracts import canonical_sha256
        sha = canonical_sha256(value)
        values[sha] = value
        return sha
    inner = collection("evidence_statements", "a" * 64, members)
    outer = collection("evidence_relations", inner, [])
    view = SimpleNamespace(
        reference=lambda _collection, sha: SimpleNamespace(
            sha256=sha, object_schema=values[sha]["schema_version"]) if sha in values else None,
        read_object=lambda ref: values[ref.sha256])
    consumer = execution("graph", "graph", {"graph_sha256": "d" * 64},
                         {"collection_sha256": outer})
    assert input_versions(consumer, view) == {
        "collection_sha256": sorted({outer, inner, "a" * 64, *members})}
    for target in ["a" * 64, *members]:
        impact = revision_impact([consumer], {"graph": plan_node("graph", "graph")},
                                 [target], view=view)
        assert impact["invalidated_nodes"] == ["graph"]
        assert impact["affected_artifacts"] == ["d" * 64]


def test_priced_empty_supplements_commit_receipts_and_return_bounded_policy(tmp_path, monkeypatch):
    """Only fake HTTP is used; every empty model response is still charged."""
    from budget_fixture import _policy, BASE_URL, MODEL
    from test_agent_model_transport import fake_http, IDENTITY, PARAMETERS
    from edara.llm.budget import LLMBudgetLedger, policy_sha256
    from edara.llm.client import LLMClient
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.model_budget_state import model_budget_usage
    from edara.agent.model_transport import JournalModelTransport, NativeResearchJSONModel
    from edara.agent.native_routing import native_routing_context
    from edara.agent.plan_state import read_plan
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    from edara.agent.research_contracts import RESEARCH_MODEL_CALL_SCHEMA_V2
    from edara.agent.evidence_planning import supplementation_exhausted
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA

    price = _policy(max_calls=64)
    original_initialize = native.initialize_task
    def initialize_priced(store, root):
        authorization = json.loads(store.read_blob(ObjectRef.parse(root["budget_capsule"])))
        authorization["roles"]["proposer"].update(
            identity=IDENTITY, base_url=BASE_URL, billing_mode="priced")
        # The existing fake policy/reviewer roles remain unpriced. The run's
        # frozen cost projection still requires an explicit zero-rate row.
        for role in authorization["roles"].values():
            identity = role["identity"]["model_id"]
            if not any(row["model"] == identity and row["base_url"] == role["base_url"]
                       for row in price["pricing"]):
                price["pricing"].append(dict(price["pricing"][0], model=identity,
                    base_url=role["base_url"], response_model_aliases=[identity],
                    input_microusd_per_million_tokens=0, output_microusd_per_million_tokens=0))
        authorization["billing_policy_sha256"] = policy_sha256(price)
        config = json.loads(store.read_blob(ObjectRef.parse(root["config_capsule"])))
        config["billing_policy"] = price
        root["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        root["budget_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(authorization)).as_dict()
        root["hard_budget"]["max_cost_microusd"] = price["max_cost_microusd"]
        original_initialize(store, root)

    requests = []
    raw = canonical_json_bytes(dict(model=MODEL,
        choices=[dict(message=dict(content='{"statements":[]}'))],
        usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7)))
    fake_http(monkeypatch, raw, requests)
    LLMClient.clear_budget()
    try:
        with native.open_store(tmp_path, create=True) as store:
            with patch.object(native, "initialize_task", initialize_priced):
                loop, policy, _ = native.setup(store, initialize=True)
            reviewer = loop.registry.resolve(EVIDENCE_RELATION_CAPABILITY).reviewer
            _reach_gap(loop, policy, reviewer)
            def latest(capability):
                return [row for row in read_skill_executions(store.view())
                        if row["skill_invocation"]["capability_id"] == capability][-1]
            def artifact(sha):
                return store.read_object(store.object_ref(sha))
            before_graph = artifact(latest(EVIDENCE_GRAPH_CAPABILITY)[
                "skill_result"]["outputs"]["evidence_graph_sha256"])
            before_coverage = artifact(latest(EVIDENCE_COVERAGE_CAPABILITY)[
                "skill_result"]["outputs"]["coverage_sha256"])
            assert before_graph["accepted_relation_sha256"] and before_coverage["open_gap_sha256"]
            reviewer_sends = reviewer.model.transport.sends
            evidence_before = dict(store.view().references("evidence"))
            proposer_usage_before = model_budget_usage(store.view())["proposer"]
            ledger = LLMBudgetLedger(price, tmp_path / "empty-billing.json")
            LLMClient.configure_budget(ledger)
            transport = JournalModelTransport(ModelCallJournal(store), client=LLMClient(
                BASE_URL, "fake-key", MODEL, max_retries=0), identity=IDENTITY, ledger=ledger)
            model = NativeResearchJSONModel(transport, role="proposer",
                context_factory=native.context_factory, parameters=PARAMETERS)
            loop.registry.resolve(EVIDENCE_STATEMENT_CAPABILITY).proposer = DeepSeekEvidenceProposer(model)
            loop.model_ports = (*loop.model_ports, model)
            def choose_empty_supplement(view, _default):
                material = next(item for item in view["materials"]
                                if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY)
                action = next(item for item in view["legal_actions"]
                              if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY)
                return action | {"_material_ids": [material["material_id"]]}
            policy.transport.choose_action = choose_empty_supplement
            consumed = []
            for round_index in range(2):
                loop.step(created_at=native.NOW, policy_model=policy)
                loop.step(created_at=native.NOW, policy_model=policy)
                extraction = latest(EVIDENCE_STATEMENT_CAPABILITY)["skill_result"]
                assert extraction["outputs"]["statement_count"] == 0
                assert extraction["status"] == "completed" and extraction["outcome"] == "inconclusive"
                calls = list(model.call_ids)
                assert calls and not set(calls) & set(consumed)
                consumed.extend(calls)
                assert extraction["usage"]["model_calls"] == len(calls)
                assert extraction["usage"]["cost_microusd"] == 9 * len(calls)
                receipts = [artifact(sha) for sha in extraction["output_artifact_sha256"]
                            if store.object_ref(sha).object_schema == RESEARCH_MODEL_CALL_SCHEMA_V2]
                assert len(receipts) == len(calls)
                assert all(receipt["cost_status"] == "priced" and receipt["cost_microusd"] == 9
                           for receipt in receipts)
                for call_id in calls:
                    call = ModelCallJournal(store).record(call_id)
                    assert call["phase"] == "committed"
                    assert call["usage"] == dict(input_tokens=5, output_tokens=2, total_tokens=7)
                    saved = store.read_blob(ObjectRef.parse(call["response_ref"]))
                    assert json.loads(saved)["budget_attempt"] is not None
                loop.step(created_at=native.NOW, policy_model=policy)
                review = latest(EVIDENCE_RELATION_CAPABILITY)["skill_result"]
                assert review["outputs"]["accepted_count"] == 0
                assert review["reason_code"] == "no_statement_candidates_to_review"
                assert review["usage"] == dict(
                    model_calls=0, network_requests=0, cost_microusd=0, executor_calls=1)
                loop.step(created_at=native.NOW, policy_model=policy)
                loop.step(created_at=native.NOW, policy_model=policy)
                graph = artifact(latest(EVIDENCE_GRAPH_CAPABILITY)[
                    "skill_result"]["outputs"]["evidence_graph_sha256"])
                coverage = artifact(latest(EVIDENCE_COVERAGE_CAPABILITY)[
                    "skill_result"]["outputs"]["coverage_sha256"])
                assert graph["accepted_relation_sha256"] == before_graph["accepted_relation_sha256"]
                assert graph["statement_sha256"] == before_graph["statement_sha256"]
                assert coverage["items"] == before_coverage["items"]
                assert len(coverage["open_gap_sha256"]) == len(before_coverage["open_gap_sha256"])
                assert reviewer.model.transport.sends == reviewer_sends
                assert dict(store.view().references("evidence")) == evidence_before
                assert supplementation_exhausted(native_routing_context(store.view())) == (round_index == 1)
            assert not store.view().references("output_feedback")
            assert ledger.receipt()["totals"]["charged_cost_microusd"] == 9 * len(consumed)
            assert len(requests) == len(consumed)
            usage = model_budget_usage(store.view())["proposer"]
            assert usage["calls"] - proposer_usage_before["calls"] == len(consumed)
            assert usage["input_tokens"] - proposer_usage_before["input_tokens"] == 5 * len(consumed)
            assert usage["output_tokens"] - proposer_usage_before["output_tokens"] == 2 * len(consumed)
            offered = loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
            assert any(action["action_id"] == "agent.proposal.admit" for action in offered)
            assert not any(action["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY for action in offered)
            assert not store.view().references("subject_calls")
            assert store.verify()["verdict"] == "passed"
    finally:
        LLMClient.clear_budget()


@pytest.mark.parametrize(("stage", "version"), [(0, "v1"), (0, "v3"), (1, "v2")])
def test_old_broad_contracts_reject_new_empty_indexes(source, stage, version):
    workspace, _, _, _, _ = source
    skill, inputs, result = empty_results(source)[stage]
    prepared = dict(invocation=dict(capability_id=skill.skill_spec["capability_id"], inputs=inputs),
                    skill_spec=dict(skill.skill_spec, skill_version=version))
    with pytest.raises(ArtifactValidationError, match="Historical evidence contracts"):
        validate_result_scope(prepared, result, workspace.read_json)
