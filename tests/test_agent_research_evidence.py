import hashlib

import pytest

from edara.agent.research_evidence_contracts import (build_atom_extraction_plan,
    build_evidence_graph, build_evidence_query_plan, build_evidence_relation,
    build_evidence_statement, build_literature_query, build_literature_query_plan_v2,
    build_paper_candidate_v2, build_research_artifact_collection,
    build_research_model_failure, validate_literature_query_plan_v2,
    validate_research_model_failure)

from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY, match_local_pdf_location

from edara.errors import ArtifactValidationError


def test_prior_evidence_graph_merge_drops_retired_relations():
    from edara.agent.research_evidence_skills import _active_prior_relation_hashes

    prior = {
        "accepted_relation_sha256": ["active", "retired"],
        "insufficient_relation_sha256": ["insufficient-retired", "insufficient-active"],
    }
    accepted, insufficient = _active_prior_relation_hashes(
        prior, {"active", "insufficient-active"}
    )
    assert accepted == ["active"]
    assert insufficient == ["insufficient-active"]


def _graph_merge_fixture(*, current_needs, prior_active=False):
    from edara.agent.research_evidence_skills import EvidenceGraphBuildSkill
    from proposal_fixture import MemoryWorkspace, _execute

    workspace = MemoryWorkspace()
    quote = "The bounded correction supports direct validation."
    statement = build_evidence_statement(
        candidate_id="candidate-fixture", parsed_paper_sha256="1" * 64,
        chunk_id="chunk-fixture", document_text_sha256="2" * 64,
        statement=quote, qualifiers=["bounded"], exact_quote=quote,
        quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),
        char_start=0, char_end=len(quote),
    )
    statement_ref = workspace.write_json(statement)["sha256"]
    statement_index = build_research_artifact_collection(
        collection_kind="evidence_statements", source_sha256="3" * 64,
        items=[statement_ref])
    statement_index_ref = workspace.write_json(statement_index)["sha256"]
    relation = build_evidence_relation(
        target_atom_id="atom-a", statement_sha256=statement_ref,
        requested_need="direct_validation", relation="supports", status="accepted",
        quote_location_accurate=True, proposition_supported=True,
        condition_mechanism_sufficient=True, cross_sentence_complete=True,
        reason_code="reviewed", reviewer_identity={
            "adapter_id": "reviewer", "model_id": "reviewer-model",
            "provider_endpoint_id": "reviewer-endpoint"},
        reviewer_receipt_sha256="4" * 64,
    )
    relation_ref = workspace.write_json(relation)["sha256"]
    insufficient = build_evidence_relation(
        target_atom_id="atom-a", statement_sha256=statement_ref,
        requested_need="direct_validation", relation="insufficient", status="insufficient",
        quote_location_accurate=False, proposition_supported=False,
        condition_mechanism_sufficient=False, cross_sentence_complete=False,
        reason_code="insufficient_quote", reviewer_identity={
            "adapter_id": "reviewer", "model_id": "reviewer-model",
            "provider_endpoint_id": "reviewer-endpoint"},
        reviewer_receipt_sha256="6" * 64,
    )
    insufficient_ref = workspace.write_json(insufficient)["sha256"]
    relation_index = build_research_artifact_collection(
        collection_kind="evidence_relations", source_sha256=statement_index_ref,
        items=[insufficient_ref])
    relation_index_ref = workspace.write_json(relation_index)["sha256"]
    plan = build_evidence_query_plan(
        focus_portfolio_sha256="5" * 64,
        needs=[{"atom_id": atom, "need": need, "priority": "high", "search_hint": "fixture"}
               for atom, need in current_needs],
    )
    plan_ref = workspace.write_json(plan)["sha256"]
    prior = build_evidence_graph(
        focus_portfolio_sha256="5" * 64, statement_sha256=[statement_ref],
        accepted_relation_sha256=[relation_ref], insufficient_relation_sha256=[],
    )
    prior_ref = workspace.write_json(prior)["sha256"]
    workspace.active_evidence_relation_sha256s = lambda: {relation_ref} if prior_active else set()
    skill = EvidenceGraphBuildSkill(workspace)
    result = _execute(skill, {
        "evidence_plan_sha256": plan_ref, "focus_portfolio_sha256": "5" * 64,
        "prior_evidence_graph_sha256": prior_ref,
        "relation_index_sha256": relation_index_ref,
        "statement_index_sha256": statement_index_ref,
    })
    return workspace, result, relation_ref


def test_evidence_graph_merge_keeps_invalidated_history_only_for_current_pairs():
    workspace, result, relation_ref = _graph_merge_fixture(
        current_needs=[("atom-a", "direct_validation")])
    graph = workspace.read_json(result["outputs"]["evidence_graph_sha256"])
    assert graph["accepted_relation_sha256"] == [relation_ref]


@pytest.mark.parametrize("current_needs", [
    [("atom-b", "direct_validation")], [("atom-a", "boundary_condition")],
])
@pytest.mark.parametrize("prior_active", [False, True])
def test_evidence_graph_merge_drops_history_when_atom_or_need_leaves_plan(current_needs, prior_active):
    workspace, result, relation_ref = _graph_merge_fixture(
        current_needs=current_needs, prior_active=prior_active)
    graph = workspace.read_json(result["outputs"]["evidence_graph_sha256"])
    assert relation_ref not in graph["accepted_relation_sha256"]


def candidate_record(doi=None, arxiv_id=None, openalex_id=None, query='query-a'):
    return build_paper_candidate_v2(doi=doi, arxiv_id=arxiv_id, openalex_id=openalex_id,
        title='Source-bound refinement', authors=['Ada Researcher'], year=2026,
        abstract='A synthetic source with stable retrieval identities.',
        retrieval_origins=[dict(provider='openalex', provider_id=openalex_id or doi or arxiv_id,
                                query_ids=[query], ordinal=1)], access_locations=[],
        identity_verified=True, merge_basis='provider_identifier')


def test_candidate_merge_keeps_distinct_publications_and_duplicate_database_records():
    from edara.agent.research_evidence_skills import merge_paper_candidates
    preprint = candidate_record(doi='10.1000/preprint', openalex_id='W100')
    publication = candidate_record(doi='10.1000/published', openalex_id='W200')
    duplicate = candidate_record(openalex_id='W300')
    repeated = candidate_record(doi='10.1000/preprint', openalex_id='W100', query='query-b')
    merged = merge_paper_candidates([preprint, publication, duplicate, repeated])
    assert {m['candidate_id'] for m in merged} == {r['candidate_id'] for r in [preprint, publication, duplicate]}
    kept = next(m for m in merged if m['candidate_id'] == preprint['candidate_id'])
    assert kept['retrieval_origins'][0]['query_ids'] == ['query-a', 'query-b']


def test_supplement_state_deduplicates_cross_provider_candidate_ids():
    from edara.agent.research_evidence_skills import _supplement_candidate_ids

    first = candidate_record(doi='10.1000/shared', openalex_id='W100')
    duplicate_provider_row = dict(first)
    duplicate_provider_row['retrieval_origins'] = [
        dict(first['retrieval_origins'][0], provider='crossref', provider_id='10.1000/shared')
    ]
    second = candidate_record(doi='10.1000/other', openalex_id='W200')

    assert _supplement_candidate_ids([first, duplicate_provider_row, second]) == sorted({
        first['candidate_id'], second['candidate_id']
    })


def test_candidate_merge_weak_bridge_does_not_join_incompatible_identities():
    from edara.agent.research_evidence_skills import merge_paper_candidates
    a = candidate_record(doi='10.1000/a')
    b = candidate_record(doi='10.1000/b')
    bridge = candidate_record(openalex_id='W300')
    assert len(merge_paper_candidates([a, b, bridge])) == 3


def test_candidate_merge_exact_identity_conflict_remains_an_error():
    from edara.agent.research_evidence_skills import merge_paper_candidates
    with pytest.raises(ArtifactValidationError, match='conflicting stable identities'):
        merge_paper_candidates([candidate_record(doi='10.1000/a', openalex_id='W100'),
                                candidate_record(doi='10.1000/a', openalex_id='W200')])

def test_query_plan_ids_are_content_derived_and_tamper_rejected() -> None:
    query = build_literature_query(
        text="test time diffusion correction",
        purpose="direct_validation",
        providers=["arxiv", "openalex"],
        coverage_targets=["mechanism"],
        parent_query_id=None,
    )
    plan = build_literature_query_plan_v2(
        scope_sha256="a" * 64,
        revision=1,
        parent_plan_sha256=None,
        evidence_gap_sha256=None,
        revision_source_sha256=None,
        queries=[query],
        max_queries=4,
        date_boundary="published through execution date",
        inclusion=["source-bound result"],
        exclusion=["training-only remedy"],
    )
    changed = dict(plan)
    changed["queries"] = [{**plan["queries"][0], "text": "fabricated query"}]
    with pytest.raises(ArtifactValidationError, match="content-derived"):
        validate_literature_query_plan_v2(changed)


def test_conflicting_system_revision_sources_fail_before_proposer_call(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.research_evidence_skills import QueryPlanV2Skill
    from research_fixture import FakeDiscoveryProposer
    scope, _, _ = FakeDiscoveryProposer().frame({'topic':'A research topic', 'intent':'test a mechanism'})
    calls = []
    proposer = SimpleNamespace(plan_queries=lambda **kwargs: calls.append(kwargs))
    skill = QueryPlanV2Skill(SimpleNamespace(read_json=lambda sha: scope), proposer)
    monkeypatch.setattr(skill, '_call', lambda invocation: invocation)
    with pytest.raises(ArtifactValidationError, match='exactly one revision source before model invocation'):
        skill.execute({'inputs':dict(scope_sha256='a'*64, discovery_request_sha256='0'*64,
            revision=2, parent_plan_sha256='b'*64, evidence_gap_sha256='c'*64,
            revision_source_sha256='d'*64, prior_model_failure_sha256='0'*64)})
    assert calls == []

def test_research_model_failure_is_hash_bound() -> None:
    failure = build_research_model_failure(
        capability_id=QUERY_PLAN_CAPABILITY,
        invocation_sha256="a" * 64,
        failure_class="model_output_invalid",
        reason_code="query_revision_repeats_prior_text",
        message_sha256="b" * 64,
        model_call_sha256="c" * 64,
        retryable=True,
    )
    assert validate_research_model_failure(failure) == failure
    changed = dict(failure)
    changed["reason_code"] = "different_reason"
    with pytest.raises(ArtifactValidationError, match="content-derived"):
        validate_research_model_failure(changed)

def test_atom_plan_builder_canonicalizes_model_role_order() -> None:
    plan = build_atom_extraction_plan(
        scope_sha256="a" * 64,
        shortlist_sha256="b" * 64,
        evidence_gap_sha256=None,
        remaining_budget={"tokens": 10, "model_calls": 1, "cost_microusd": 0},
        assignments=[
            {
                "candidate_id": "paper-a",
                "parsed_paper_sha256": "c" * 64,
                "passage_selection_sha256": "d" * 64,
                "roles": ["supporting_component", "core_mechanism"],
                "max_atoms": 2,
            }
        ],
    )

    assert plan["assignments"][0]["roles"] == [
        "core_mechanism",
        "supporting_component",
    ]

def test_local_pdf_match_requires_one_exact_or_strong_identity() -> None:
    candidate = build_paper_candidate_v2(
        doi="10.1000/mapf",
        arxiv_id=None,
        openalex_id="W12047",
        title="Bounded Communication for Multi-Agent Path Finding",
        authors=["Ada Researcher", "Bo Scientist"],
        year=2025,
        abstract="A source-bound test fixture.",
        retrieval_origins=[
            {
                "provider": "openalex",
                "provider_id": "W12047",
                "query_ids": ["query-mapf"],
                "ordinal": 1,
            }
        ],
        access_locations=[],
        identity_verified=True,
        merge_basis="provider_identifier",
    )
    entry = {
        "doi": "10.1000/MAPF",
        "arxiv_id": None,
        "title": "Different metadata title",
        "authors": ["Different Author"],
        "year": 2024,
        "locator": "local-pdf/12047-mapf.pdf",
        "version": "author-manuscript",
        "license": "CC-BY-4.0",
    }
    assert match_local_pdf_location(candidate, [entry]) == {
        "provider": "local",
        "location_type": "local_pdf",
        "locator": "local-pdf/12047-mapf.pdf",
        "version": "author-manuscript",
        "license": "CC-BY-4.0",
    }
    with pytest.raises(ArtifactValidationError, match="ambiguous"):
        match_local_pdf_location(
            candidate, [entry, {**entry, "locator": "local-pdf/copy.pdf"}]
        )
