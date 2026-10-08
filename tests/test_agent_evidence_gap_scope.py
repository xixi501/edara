"""Gap-bound model scope without narrowing the authoritative coverage plan."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

import evidence_fixture as f
import research_fixture as r
from proposal_fixture import MemoryWorkspace, _execute
from edara.errors import ArtifactValidationError
from edara.agent.evidence_scope import model_evidence_scope
from edara.agent.research_evidence_contracts import (
    build_evidence_gap, build_evidence_graph, build_evidence_relation,
    build_research_artifact_collection,
)
from edara.agent.research_evidence_skills import (
    EvidenceStatementExtractSkill, EvidenceRelationReviewSkill,
    EvidenceGraphBuildSkill, EvidenceCoverageInspectSkill, ZERO_SHA256,
    EVIDENCE_STATEMENT_CAPABILITY, EVIDENCE_RELATION_CAPABILITY,
)
from edara.agent.research_model_ports import DeepSeekEvidenceProposer, GLMEvidenceReviewer
from edara.agent.skill_contracts import build_skill_spec, build_skill_invocation, canonical_sha256
from edara.agent.store_v2 import StateRef, ObjectRef


@pytest.fixture(scope="module")
def source_bundle(tmp_path_factory):
    with f.open_store(tmp_path_factory.mktemp("scope"), create=True) as store:
        registry, reviewer, _ = f.setup(store, initialize=True)
        for _ in range(40):
            skill, call, prepared = f.next_invocation(store, registry)
            if call["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY:
                values = {sha: store.read_object(ref)
                          for sha, ref in store.view().references("research_artifacts")
                          if ref.kind == "research_artifact"}
                return values, call["inputs"]
            f.execute(store, skill, call, prepared, reviewer)
        pytest.fail("Synthetic source prefix did not reach extraction")


@pytest.fixture
def source(source_bundle):
    workspace = MemoryWorkspace()
    workspace.values, inputs = deepcopy(source_bundle)
    plan = workspace.read_json(inputs["evidence_plan_sha256"])
    atom_set = workspace.read_json(inputs["atom_set_sha256"])
    need = next(n for n in plan["needs"] if n["need"] == "conflict_failure")
    gap = build_evidence_gap(atom_id=need["atom_id"], required_relation=need["need"],
        description="Find a source-bound counterexample for the selected mechanism",
        graph_sha256="e" * 64, status="open")
    inputs["evidence_gap_sha256"] = workspace.write_json(gap)["sha256"]
    return workspace, inputs, plan, atom_set, gap


class RecordingProposer(r.FakeEvidenceProposer):
    def __init__(self):
        self.queries = []

    def extract_statements(self, **kwargs):
        _, messages = DeepSeekEvidenceProposer(object()).statement_messages(
            evidence_plan=kwargs["evidence_plan"], atom_set=kwargs["atom_set"],
            chunk_indexes=kwargs["chunk_indexes"], evidence_gap=kwargs.get("evidence_gap"))
        self.queries.append(json.loads(messages["prompt"]))
        return super().extract_statements(**kwargs)


class FakeReviewModel:
    def __init__(self, *, accept=False):
        self.queries, self.accept = [], accept

    def call(self, **messages):
        query = json.loads(messages["prompt"])
        self.queries.append(query)
        rows = [dict(target_atom_id=p["target_atom"]["atom_id"],
            statement_sha256=p["statement"]["statement_sha256"], requested_need=p["requested_need"],
            relation=p["expected_relation"] if self.accept else "insufficient",
            status="accepted" if self.accept else "insufficient", quote_location_accurate=True,
            proposition_supported=self.accept, condition_mechanism_sufficient=self.accept,
            cross_sentence_complete=True, reason_code="synthetic_scope_test") for p in query["pairs"]]
        return {"relations": rows}, r._receipt("reviewer", len(self.queries)), r.ZERO_USAGE


def extract(source, *, scoped=True):
    workspace, inputs, _, _, _ = source
    proposer = RecordingProposer()
    skill = EvidenceStatementExtractSkill(workspace, proposer, native_gaps=True)
    inputs = dict(inputs, evidence_gap_sha256=inputs["evidence_gap_sha256"] if scoped else ZERO_SHA256)
    result = _execute(skill, inputs)
    relation_inputs = {key: inputs[key] for key in
                      ("atom_set_sha256", "evidence_plan_sha256", "evidence_gap_sha256")}
    relation_inputs["statement_index_sha256"] = result["outputs"]["statement_index_sha256"]
    return proposer, result, relation_inputs


@pytest.mark.parametrize("scoped", [True, False])
def test_extraction_and_review_receive_only_the_explicit_scope(source, scoped):
    workspace, _, plan, atoms, gap = source
    proposer, result, inputs = extract(source, scoped=scoped)
    expected_needs = [n for n in plan["needs"] if
        n["atom_id"] == gap["atom_id"] and n["need"] == gap["required_relation"]] if scoped else plan["needs"]
    expected_atoms = {gap["atom_id"]} if scoped else {a["atom_id"] for a in atoms["atoms"]}
    assert proposer.queries
    for query in proposer.queries:
        assert query["evidence_plan"]["needs"] == expected_needs
        assert {a["atom_id"] for a in query["target_atoms"]} == expected_atoms
        assert query["evidence_gap"] == (gap if scoped else None)
    index = workspace.read_json(result["outputs"]["statement_index_sha256"])
    assert index["source_sha256"] == inputs["evidence_plan_sha256"]
    assert workspace.read_json(inputs["evidence_plan_sha256"]) == plan
    assert workspace.read_json(inputs["atom_set_sha256"]) == atoms
    model = FakeReviewModel()
    reviewer = GLMEvidenceReviewer(model)
    skill = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True)
    reviewed = _execute(skill, inputs)
    pairs = model.queries[0]["pairs"]
    assert model.queries[0]["evidence_plan"]["needs"] == expected_needs
    assert {(p["target_atom"]["atom_id"], p["requested_need"]) for p in pairs} == {
        (n["atom_id"], n["need"]) for n in expected_needs}
    assert len(pairs) == min(3, len(index["items"])) * len(expected_needs)
    assert reviewed["outputs"]["accepted_count"] == 0


@pytest.mark.parametrize("invalid", ["unplanned_atom", "unplanned_need", "resolved", "missing_atom"])
@pytest.mark.parametrize("stage", ["extract", "review"])
def test_invalid_supplement_scope_is_rejected_before_any_model_call(source, invalid, stage):
    workspace, inputs, plan, atoms, gap = source
    _, _, relation_inputs = extract(source, scoped=False)
    changed = {k: v for k, v in gap.items() if k not in {"gap_id", "schema_version"}}
    if invalid == "unplanned_atom":
        changed["atom_id"] = "technical-atom-not-planned"
    elif invalid == "unplanned_need":
        changed["required_relation"] = "extension_transfer"
    elif invalid == "resolved":
        changed["status"] = "resolved"
    else:
        # The need still exists in the full plan, but its target is absent.
        from edara.agent.research_evidence_contracts import build_technical_atom_set
        fields = {k: v for k, v in atoms.items() if k != "atom_set_id"}
        fields["atoms"] = [a for a in atoms["atoms"] if a["atom_id"] != gap["atom_id"]]
        assert fields["atoms"]
        if "assignment_atoms" in fields:
            fields["assignment_atoms"] = {k: [a for a in ids if a != gap["atom_id"]]
                                           for k, ids in fields["assignment_atoms"].items()}
        atom_sha = workspace.write_json(build_technical_atom_set(**fields))["sha256"]
        inputs["atom_set_sha256"] = relation_inputs["atom_set_sha256"] = atom_sha
    gap_sha = workspace.write_json(build_evidence_gap(**changed))["sha256"]
    if stage == "extract":
        model = RecordingProposer()
        skill = EvidenceStatementExtractSkill(workspace, model, native_gaps=True)
        selected = dict(inputs, evidence_gap_sha256=gap_sha)
    else:
        model = FakeReviewModel()
        reviewer = GLMEvidenceReviewer(model)
        skill = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True)
        selected = dict(relation_inputs, evidence_gap_sha256=gap_sha)
    before = deepcopy(workspace.values)
    if stage == "extract":
        result = _execute(skill, selected)
        assert result["status"] == "failed"
        assert result["reason_code"] == "evidence_gap_scope_invalid"
        assert result["outcome"] == "not_assessed" and result["failure_class"] == "plan_error"
        assert result["outputs"] == {} and result["output_artifact_sha256"] == []
        assert result["usage"] == dict(executor_calls=1, model_calls=0, network_requests=0, cost_microusd=0)
    else:
        with pytest.raises(ArtifactValidationError, match="one open, planned atom"):
            _execute(skill, selected)
    assert workspace.values == before
    assert model.queries == []


def test_review_rejects_a_statement_collection_from_another_plan(source):
    workspace, _, _, _, _ = source
    _, _, inputs = extract(source)
    index = workspace.read_json(inputs["statement_index_sha256"])
    wrong = build_research_artifact_collection(collection_kind="evidence_statements",
        source_sha256="f" * 64, items=index["items"])
    inputs["statement_index_sha256"] = workspace.write_json(wrong)["sha256"]
    model = FakeReviewModel()
    reviewer = GLMEvidenceReviewer(model)
    with pytest.raises(ArtifactValidationError, match="another complete evidence plan"):
        _execute(EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True), inputs)
    assert not model.queries


def test_scoped_review_retains_other_relations_and_coverage_checks_the_full_plan(source, monkeypatch):
    workspace, original, plan, _, gap = source
    _, _, inputs = extract(source)
    statements = workspace.read_json(inputs["statement_index_sha256"])["items"]
    prior_need = next(n for n in plan["needs"] if n["atom_id"] != gap["atom_id"] and n["need"] == "direct_validation")
    reviewer = GLMEvidenceReviewer(FakeReviewModel())
    prior_relation = build_evidence_relation(target_atom_id=prior_need["atom_id"], statement_sha256=statements[0],
        requested_need="direct_validation", relation="supports", status="accepted",
        quote_location_accurate=True, proposition_supported=True, condition_mechanism_sufficient=True,
        cross_sentence_complete=True, reason_code="prior_independent_support", reviewer_identity=reviewer.identity,
        reviewer_receipt_sha256="d" * 64)
    prior_sha = workspace.write_json(prior_relation)["sha256"]
    nei_fields = {k: v for k, v in prior_relation.items() if k not in {"relation_id", "schema_version"}}
    nei_fields.update(requested_need="boundary_condition", relation="insufficient", status="insufficient",
        proposition_supported=False, condition_mechanism_sufficient=False, reason_code="prior_missing_boundary")
    prior_nei = build_evidence_relation(**nei_fields)
    prior_nei_sha = workspace.write_json(prior_nei)["sha256"]
    workspace.active_evidence_relation_sha256s = lambda: {prior_sha}
    prior_graph = build_evidence_graph(focus_portfolio_sha256=plan["focus_portfolio_sha256"],
        statement_sha256=statements, accepted_relation_sha256=[prior_sha], insufficient_relation_sha256=[prior_nei_sha])
    prior_graph_sha = workspace.write_json(prior_graph)["sha256"]
    result = _execute(EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True), inputs)
    graph_result = _execute(EvidenceGraphBuildSkill(workspace), dict(
        evidence_plan_sha256=original["evidence_plan_sha256"], focus_portfolio_sha256=plan["focus_portfolio_sha256"],
        prior_evidence_graph_sha256=prior_graph_sha, relation_index_sha256=result["outputs"]["relation_index_sha256"],
        statement_index_sha256=inputs["statement_index_sha256"]))
    graph_sha = graph_result["outputs"]["evidence_graph_sha256"]
    graph = workspace.read_json(graph_sha)
    assert graph["accepted_relation_sha256"] == [prior_sha]
    assert graph["insufficient_relation_sha256"]
    assert prior_nei_sha not in graph["insufficient_relation_sha256"]
    assert workspace.read_json(prior_nei_sha) == prior_nei
    assert workspace.read_json(prior_graph_sha)["insufficient_relation_sha256"] == [prior_nei_sha]
    before_coverage = _execute(EvidenceCoverageInspectSkill(workspace), dict(
        evidence_graph_sha256=prior_graph_sha, evidence_plan_sha256=original["evidence_plan_sha256"]))
    coverage_result = _execute(EvidenceCoverageInspectSkill(workspace), dict(
        evidence_graph_sha256=graph_sha, evidence_plan_sha256=original["evidence_plan_sha256"]))
    coverage = workspace.read_json(coverage_result["outputs"]["coverage_sha256"])
    assert {(row["atom_id"], need) for row in coverage["items"] for need in row["required_relations"]} == {
        (n["atom_id"], n["need"]) for n in plan["needs"]}
    open_gaps = [workspace.read_json(sha) for sha in coverage["open_gap_sha256"]]
    assert any(g["atom_id"] == gap["atom_id"] for g in open_gaps)
    assert coverage_result["outputs"]["open_gap_count"] > 0
    from edara.agent.evidence_planning import _coverage_accepted_pairs, supplementation_exhausted
    before = workspace.read_json(before_coverage["outputs"]["coverage_sha256"])
    assert _coverage_accepted_pairs(before) == _coverage_accepted_pairs(coverage)
    history = [dict(skill_invocation=dict(capability_id="evidence.coverage.inspect"),
                    skill_result=result) for result in (before_coverage, coverage_result, coverage_result)]
    monkeypatch.setattr("edara.agent.research_capability_routing.execution_history", lambda _: history)
    assert supplementation_exhausted(SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(references=lambda _: (), get=lambda *_: None)), workspace=workspace))


def test_relation_route_uses_its_extraction_dependency_not_latest_gap(monkeypatch):
    from edara.agent import research_capability_routing as routing
    bound = dict(atom_set_sha256="a" * 64, evidence_plan_sha256="b" * 64, evidence_gap_sha256="c" * 64)
    producer = dict(skill_invocation=dict(capability_id=EVIDENCE_STATEMENT_CAPABILITY,
        plan_node_id="selected-extract", inputs=bound),
        skill_result=dict(status="completed", outputs=dict(statement_index_sha256="d" * 64)))
    other = deepcopy(producer)
    other["skill_invocation"].update(plan_node_id="later-extract", inputs={k: "f" * 64 for k in bound})
    context = SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(get=lambda *_: {"status": "running"})),
        plan={"nodes": []})
    monkeypatch.setattr(routing, "_validated_store", lambda _: context.store)
    monkeypatch.setattr(routing, "outputs_by_node", lambda _: {})
    monkeypatch.setattr(routing, "execution_history", lambda _: [producer, other])
    monkeypatch.setattr(routing, "latest_output", lambda *_: pytest.fail("Must not follow latest output"))
    node = dict(node_id="review", capability_id=EVIDENCE_RELATION_CAPABILITY, dependencies=["selected-extract"])
    assert routing.EvidenceGraphCoordinator().prepare_invocation(context, node) == {
        **bound, "statement_index_sha256": "d" * 64}
    monkeypatch.setattr(routing, "latest_output", lambda _store, _cap, field: {
        "atom_set_sha256": "1" * 64, "evidence_plan_sha256": "2" * 64,
        "statement_index_sha256": "3" * 64}[field])
    assert routing.EvidenceGraphCoordinator().prepare_invocation(context, node, relation_version="v2") == {
        "atom_set_sha256": "1" * 64, "evidence_plan_sha256": "2" * 64,
        "statement_index_sha256": "3" * 64}
    with pytest.raises(ArtifactValidationError, match="unsupported"):
        routing.EvidenceGraphCoordinator().prepare_invocation(context, node, relation_version="v99")
    for deps in ([], ["selected-extract", "later-extract"]):
        with pytest.raises(ArtifactValidationError, match="unique completed extraction"):
            routing.EvidenceGraphCoordinator().prepare_invocation(context, dict(node, dependencies=deps))


def test_old_skill_contracts_remain_self_contained_in_current_consumer(source):
    from edara.agent.execution_state import validate_prepared_skill
    from edara.agent.resume_state import prepared_consumer
    workspace, inputs, _, _, _ = source
    extract_skill = EvidenceStatementExtractSkill(workspace, RecordingProposer(), native_gaps=True)
    fields = {k: v for k, v in extract_skill.skill_spec.items() if k not in {"schema_version", "skill_spec_id"}}
    fields["skill_version"] = "v3"
    old_extract = build_skill_spec(**fields)
    assert canonical_sha256(old_extract) == "88ce53defc236f1b4431e7b593e5a4927c08b0ac0fcd3a0fa93e6f3b42b9f4d2"
    reviewer = GLMEvidenceReviewer(FakeReviewModel())
    old_review = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity).skill_spec
    assert canonical_sha256(old_review) == "80efc02dd5399a040d2020c482a8374eb6c5768c5a6c7492d5899a8594c145cc"
    _, _, relation_inputs = extract(source)
    relation_inputs.pop("evidence_gap_sha256")
    new_review = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True)
    for old, new, bound in [(old_extract, extract_skill, inputs), (old_review, new_review, relation_inputs)]:
        call = build_skill_invocation(skill_spec=old, source_state_ref=StateRef("legacy", 1, "a" * 64).as_dict(),
            plan_node_id="legacy-node", inputs=bound, granted_permissions=old["required_permissions"], created_at=f.NOW)
        prepared = dict(schema_version="edara.agent-prepared-skill/v2", skill_spec=old, invocation=call,
            node_ref=ObjectRef("legacy", "plan_node", "edara.agent-plan-node/v2", "b" * 64, 100).as_dict())
        assert validate_prepared_skill(prepared) == prepared
        current_spec = deepcopy(new.skill_spec)
        original = deepcopy(prepared)
        consumer = prepared_consumer(new, prepared)
        assert consumer.skill_spec == old
        assert new.skill_spec == current_spec
        assert prepared == original



def test_result_audit_rejects_an_unrequested_pair_but_preserves_old_contracts(source):
    from edara.agent.evidence_scope import validate_result_scope
    workspace, _, plan, _, gap = source
    _, _, inputs = extract(source)
    reviewer = GLMEvidenceReviewer(FakeReviewModel())
    skill = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True)
    result = _execute(skill, inputs)
    prepared = dict(invocation=dict(capability_id=EVIDENCE_RELATION_CAPABILITY, inputs=inputs),
                    skill_spec=skill.skill_spec)
    validate_result_scope(prepared, result, workspace.read_json)
    index = workspace.read_json(result["outputs"]["relation_index_sha256"])
    relation = workspace.read_json(index["items"][0])
    outside = next(n for n in plan["needs"] if n["need"] != gap["required_relation"])
    fields = {k: v for k, v in relation.items() if k not in {"schema_version", "relation_id"}}
    fields.update(target_atom_id=outside["atom_id"], requested_need=outside["need"])
    wrong = workspace.write_json(build_evidence_relation(**fields))["sha256"]
    forged_index = workspace.write_json(build_research_artifact_collection(
        collection_kind="evidence_relations", source_sha256=index["source_sha256"], items=[wrong]))["sha256"]
    forged_result = deepcopy(result)
    forged_result["outputs"]["relation_index_sha256"] = forged_index
    with pytest.raises(ArtifactValidationError, match="exceeds its explicit supplement scope"):
        validate_result_scope(prepared, forged_result, workspace.read_json)
    # The original v2 broad contract has no gap scope; it remains auditable by
    # its existing full-plan and original Reviewer-response validators.
    legacy = dict(prepared, skill_spec=dict(prepared["skill_spec"], skill_version="v2"))
    def old_indexes_only(sha):
        assert sha in {inputs["statement_index_sha256"], forged_index}
        return workspace.read_json(sha)
    validate_result_scope(legacy, forged_result, old_indexes_only)


@pytest.mark.parametrize("mutation", ["missing", "duplicate_pair", "unselected_statement", "false_count"])
def test_new_review_result_requires_all_frozen_pairs(source, mutation):
    from edara.agent.evidence_scope import validate_result_scope
    from edara.agent.research_evidence_contracts import build_evidence_statement
    workspace, _, _, _, _ = source
    _, _, inputs = extract(source)
    index = workspace.read_json(inputs["statement_index_sha256"])
    items = list(index["items"])
    # More statements than the top-three rule admits; an allowed source is not
    # necessarily one of this call's frozen candidate pairs.
    original = workspace.read_json(items[0])
    for i in range(5):
        fields = {k: v for k, v in original.items() if k not in {"statement_id", "schema_version"}}
        fields["qualifiers"] = [*fields["qualifiers"], f"synthetic_variant_{i}"]
        items.append(workspace.write_json(build_evidence_statement(**fields))["sha256"])
    inputs["statement_index_sha256"] = workspace.write_json(build_research_artifact_collection(
        collection_kind="evidence_statements", source_sha256=index["source_sha256"], items=items))["sha256"]
    reviewer = GLMEvidenceReviewer(FakeReviewModel())
    skill = EvidenceRelationReviewSkill(workspace, reviewer, reviewer.identity, native_gaps=True)
    result = _execute(skill, inputs)
    prepared = dict(invocation=dict(capability_id=EVIDENCE_RELATION_CAPABILITY, inputs=inputs), skill_spec=skill.skill_spec)
    validate_result_scope(prepared, result, workspace.read_json)
    relation_index = workspace.read_json(result["outputs"]["relation_index_sha256"])
    refs = list(relation_index["items"])
    assert len(refs) == 3
    if mutation == "missing":
        refs.pop()
    elif mutation in {"duplicate_pair", "unselected_statement"}:
        row = workspace.read_json(refs[0])
        fields = {k: v for k, v in row.items() if k not in {"relation_id", "schema_version"}}
        if mutation == "duplicate_pair":
            fields["reviewer_receipt_sha256"] = "f" * 64
        else:
            selected = {workspace.read_json(sha)["statement_sha256"] for sha in refs}
            fields["statement_sha256"] = next(sha for sha in items if sha not in selected)
        refs[-1] = workspace.write_json(build_evidence_relation(**fields))["sha256"]
    else:
        result["outputs"]["accepted_count"] = 1
    result["outputs"]["relation_index_sha256"] = workspace.write_json(build_research_artifact_collection(
        collection_kind="evidence_relations", source_sha256=inputs["statement_index_sha256"], items=refs))["sha256"]
    with pytest.raises(ArtifactValidationError, match="every frozen candidate pair|accepted count differs"):
        validate_result_scope(prepared, result, workspace.read_json)


def test_historical_native_preparation_uses_its_persisted_spec(tmp_path):
    import control_fixture as control
    from edara.agent.execution_state import validate_prepared_skill
    from edara.agent.native_proposal_state import validate_native_proposal_transition
    from edara.agent.research_kernel import native_kernel
    from edara.agent.store_v2 import CommitBatch, StateUpdate, StateStoreError
    with control.open_store(tmp_path, create=True) as store:
        loop, policy, _, reviewer, _ = control.setup(store, initialize=True)
        for _ in range(45):
            loop.step(created_at=control.NOW, policy_model=policy)
            rows = [store.read_object(ref) for _, ref in store.view().references("skill_invocations")]
            matches = [row for row in rows if row["invocation"]["capability_id"] == EVIDENCE_RELATION_CAPABILITY]
            if matches:
                prepared = matches[0]
                break
        else:
            pytest.fail("Native fixture did not reach relation preparation")
        source_ref = StateRef.parse(prepared["invocation"]["source_state_ref"])
        source_view = store.view(source_ref)
        fields = {k: v for k, v in prepared["skill_spec"].items() if k not in {"schema_version", "skill_spec_id"}}
        fields["skill_version"] = "v2"
        fields["input_schema"] = {k: v for k, v in fields["input_schema"].items() if k != "evidence_gap_sha256"}
        old_spec = build_skill_spec(**fields)
        old_inputs = {k: v for k, v in prepared["invocation"]["inputs"].items() if k != "evidence_gap_sha256"}
        old_call = build_skill_invocation(skill_spec=old_spec, source_state_ref=source_ref.as_dict(),
            plan_node_id=prepared["invocation"]["plan_node_id"], inputs=old_inputs,
            granted_permissions=old_spec["required_permissions"], created_at=control.NOW)
        old = validate_prepared_skill(dict(prepared, skill_spec=old_spec, invocation=old_call))
        old_ref = store.put_object("prepared_skill", old)
        batch = CommitBatch((StateUpdate("skill_invocations", old_call["invocation_id"], old_ref),))
        validate_native_proposal_transition(store.view(source_ref, staged_refs=(old_ref,)), batch)
        # Current v3 must still derive and enforce the producer's explicit gap.
        new_ref = store.put_object("prepared_skill", prepared)
        validate_native_proposal_transition(store.view(source_ref, staged_refs=(new_ref,)),
            CommitBatch((StateUpdate("skill_invocations", prepared["invocation"]["invocation_id"], new_ref),)))
        kernel = native_kernel(source_view)
        args = dict(view=source_view, capability_id=EVIDENCE_RELATION_CAPABILITY,
                    plan_node_id=old_call["plan_node_id"])
        assert "evidence_gap_sha256" not in kernel.prepare_native_invocation(**args, skill_spec=old_spec).inputs
        assert "evidence_gap_sha256" in kernel.prepare_native_invocation(**args, skill_spec=prepared["skill_spec"]).inputs
        with pytest.raises(ArtifactValidationError, match="capability differs"):
            kernel.prepare_native_invocation(**dict(args, capability_id=EVIDENCE_STATEMENT_CAPABILITY), skill_spec=old_spec)
        unknown = build_skill_spec(**dict(fields, skill_version="v99"))
        with pytest.raises(ArtifactValidationError, match="unsupported"):
            kernel.prepare_native_invocation(**args, skill_spec=unknown)
        assert all(store.read_object(ref).get("role") != "subject" for _, ref in store.view().references("model_requests"))


@pytest.mark.parametrize("replacement", ["literature.atom.focus", "evidence.query.plan"])
@pytest.mark.parametrize("legacy", [False, True])
def test_current_gap_does_not_reuse_coverage_before_replacement(source, monkeypatch, replacement, legacy):
    from edara.agent import evidence_planning as planning, research_capability_routing as routing
    from edara.agent.runtime import package_sources
    workspace, inputs, _, _, gap = source
    coverage = workspace.write_json({"open_gap_sha256": [inputs["evidence_gap_sha256"]]})["sha256"]
    history = [dict(skill_invocation=dict(capability_id="evidence.coverage.inspect", plan_node_id="coverage"),
                    skill_result=dict(status="completed", outputs=dict(open_gap_count=1, coverage_sha256=coverage))),
               dict(skill_invocation=dict(capability_id=replacement, plan_node_id="replacement"),
                    skill_result=dict(status="completed", outputs={}))]
    monkeypatch.setattr(routing, "execution_history", lambda _: history)
    sources = dict(package_sources())
    if legacy:
        sources["agent/evidence_planning.py"] = "0" * 64
    context = SimpleNamespace(workspace=workspace, plan={"nodes": []},
        store=SimpleNamespace(source_manifest={"package_sources": sources}))
    before = deepcopy(history)
    assert planning.current_gap(context) == (gap if legacy else None)
    history.append(deepcopy(history[0]))
    assert planning.current_gap(context) == gap
    assert history[:-1] == before
