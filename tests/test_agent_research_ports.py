from __future__ import annotations

from pathlib import Path
import json

import pytest

from edara.agent.research_model_ports import DeepSeekEvidenceProposer, compact_atom_set_for_model, evidence_query_messages
from edara.agent.research_context import evidence_query_capacity_diagnostic, request_token_upper_bound

from edara.agent.research_model_ports import GLMEvidenceReviewer

from edara.agent.research_providers import LiveFullTextAcquisition

from edara.agent.research_providers import LiveLiteratureProvider

from edara.agent.research_model_ports import _source_clause_options

from edara.agent.research_model_ports import _source_span_for_statement

from edara.errors import ArtifactValidationError

from edara.errors import SearchAPIError

from edara.search.adapter import SearchPaper

from edara.search.openalex_fulltext import OpenAlexOaPdfError


def _atom_fixture(count=21):
    return {
        'atoms': [
            {
                'atom_id': f'atom-{i:02d}',
                'candidate_id': f'candidate-{i:02d}',
                'source_quote': 'private source text ' * 200,
                'source_quote_sha256': 'f' * 64,
                'technical_atom': {
                    'atom_role': 'core' if i < 3 else 'supporting',
                    'technical_keyword': f'keyword-{i}',
                    'condition': 'Development data only.',
                    'mechanism': 'A bounded mechanism.',
                    'expected_effect': 'A measurable effect.',
                    'evidence_need': 'direct validation',
                    'evidence_priority': 'high' if i < 3 else 'medium',
                    'limitation_notes': 'No causal inference.',
                    'proposal_priority': 'primary' if i < 3 else 'secondary',
                    'source_clause': 'clause-1',
                    'source_hash': 'e' * 64,
                },
            }
            for i in range(count)
        ]
    }


def test_evidence_query_uses_compact_source_bound_projection_and_capacity_preflight():
    atoms = _atom_fixture()
    focus = {
        'core_atom_ids': ['atom-00', 'atom-01', 'atom-02'],
        'supporting_atom_ids': ['atom-03'],
        'context_atom_ids': ['atom-04'],
    }
    messages = evidence_query_messages(focus, atoms)
    body = json.loads(messages['prompt'])
    assert [row['atom_id'] for row in body['atoms']] == [f'atom-{i:02d}' for i in range(21)]
    assert all('source_quote' not in row and 'source_quote_sha256' not in row for row in body['atoms'])
    assert all('source_hash' not in row for row in body['atoms'])
    bound = request_token_upper_bound([
        {'role': 'system', 'content': messages['system']},
        {'role': 'user', 'content': messages['prompt']},
    ])
    assert bound < 96256
    assert evidence_query_capacity_diagnostic(messages, 96256) is None
    diagnostic = evidence_query_capacity_diagnostic(messages, bound - 1)
    assert diagnostic == {
        'capability': 'evidence.query.plan',
        'request_token_upper_bound': bound,
        'frozen_input_limit': bound - 1,
        'unshardable_fields': ['system', 'instructions', 'required_sources', 'atoms[*]'],
        'shardable_fields': ['atoms', 'focus_portfolio.core', 'focus_portfolio.supporting', 'focus_portfolio.context'],
        'next_route': 'deterministically shard atoms by stable atom_id, generate needs per shard, then merge and validate coverage',
    }


def test_evidence_statement_uses_the_same_compact_atom_projection():
    atoms = _atom_fixture()
    port = DeepSeekEvidenceProposer(object())
    chunks = [{
        'chunk_id': f'chunk-{i}',
        'text': ('A source-bound result with the stated condition. ' * 40),
    } for i in range(4)]
    _chunks, messages = port.statement_messages(
        evidence_plan={'needs': [{'atom_id': 'atom-00', 'need': 'direct_validation'}]},
        atom_set=atoms,
        chunk_indexes=[{'candidate_id': 'candidate-00', 'chunks': chunks}],
    )
    body = json.loads(messages['prompt'])
    assert len(body['target_atoms']) == 21
    assert all('source_quote' not in row and 'source_hash' not in row for row in body['target_atoms'])
    assert request_token_upper_bound([
        {'role': 'system', 'content': messages['system']},
        {'role': 'user', 'content': messages['prompt']},
    ]) < 96256

class _SearchAdapter:
    def __init__(self, *, pdf_url="https://oa.example/paper.pdf") -> None:
        self.calls: list[tuple[str, str]] = []
        self.pdf_url = pdf_url

    def search_provider(
        self,
        provider: str,
        query: str,
        *,
        limit: int,
        year_to: int,
    ) -> list[SearchPaper]:
        self.calls.append((provider, query))
        return [
            SearchPaper(
                arxiv_id="",
                title="A provider-bound test paper",
                authors=["A. Researcher", " A. Researcher "],
                year=2025,
                abstract="A bounded source for testing.",
                provider=provider,
                provider_record_id="W1",
                pdf_url=self.pdf_url,
                license_uri="cc-by",
            ),
            SearchPaper(
                title="A corrupted provider record",
                authors=["B. Researcher"],
                year=2025,
                abstract="x" * 8193,
                provider=provider,
                provider_record_id="W2",
            ),
        ]


@pytest.mark.parametrize("pdf_url", [
    "http://oa.example/paper.pdf",
    "https://user@oa.example/paper.pdf",
    "https://oa.example/paper.pdf#fragment",
])
def test_live_provider_drops_unsafe_pdf_locator_but_keeps_candidate(pdf_url) -> None:
    rows = LiveLiteratureProvider(_SearchAdapter(pdf_url=pdf_url)).search(
        "openalex", {"text": "bounded source"}
    )
    assert len(rows) == 1
    assert rows[0]["access_locations"] == []


def _revision_query() -> dict[str, object]:
    return {
        "text": "failure boundary for iterative correction",
        "purpose": "conflict_failure",
        "parent_query_id": "query-parent",
    }


def test_live_provider_fault_is_explicit_and_one_shot() -> None:
    adapter = _SearchAdapter()
    provider = LiveLiteratureProvider(adapter, inject_targeted_fault=True)

    with pytest.raises(
        SearchAPIError, match="provider_unavailable_validation_fault"
    ) as captured:
        provider.search("openalex", _revision_query())
    assert captured.value.category == "provider_unavailable_validation_fault"

    rows = provider.search("openalex", _revision_query())
    assert provider.injected is True
    assert adapter.calls == [("openalex", "failure boundary for iterative correction")]
    assert rows[0]["openalex_id"] == "W1"
    assert len(rows) == 1
    assert rows[0]["authors"] == ["A. Researcher"]
    assert rows[0]["access_locations"] == [
        {
            "provider": "openalex",
            "location_type": "openalex_oa_pdf",
            "locator": "https://oa.example/paper.pdf",
            "version": None,
            "license": "cc-by",
        }
    ]


def test_evidence_statement_source_span_is_copied_deterministically() -> None:
    text = (
        "This sentence concerns an unrelated baseline.\n"
        "Iterative test-time correction reduces accumulated diffusion error under a contraction condition.\n"
        "The guarantee fails outside that condition."
    )

    quote, start, end = _source_span_for_statement(
        text, "Test-time correction reduces diffusion error under contraction."
    )

    assert quote == (
        "Iterative test-time correction reduces accumulated diffusion error under a contraction condition."
    )
    assert text[start:end] == quote


def test_atom_batches_keep_non_clause_chunks_across_context_splits() -> None:
    class _Model:
        def context_fits(self, **kwargs):
            return len(kwargs["prompt"]) < 500

    chunks = [
        {"chunk_id": "first", "text": "A valid mechanism improves calibration accuracy."},
        {"chunk_id": "image", "text": "<!-- image -->"},
        {"chunk_id": "last", "text": "A second mechanism changes the scoring rule."},
    ]

    batches = DeepSeekEvidenceProposer(_Model()).atom_batches(
        candidate={}, roles=["core_mechanism"], chunks=chunks, max_atoms=2
    )

    assert [chunk for group, _ in batches for chunk in group] == chunks
    assert len(batches) == 2


@pytest.mark.parametrize("omit_keyword", [False, True])
@pytest.mark.parametrize("defect", [None, "missing_condition", "extra_field", "invalid_clause"])
def test_atom_extraction_uses_indexed_exact_clause_and_string_fields(omit_keyword, defect) -> None:
    captured: dict[str, object] = {}
    exact_clause = "Iterative correction reduces accumulated approximation error."

    class _Model:
        def call(self, **kwargs):
            captured.update(kwargs)
            result = (
                {
                    "atoms": [
                        {
                            "chunk_id": "chunk-one",
                            "atom_role": "core_mechanism",
                            "category": "test-time correction",
                            "condition": "Under iterative inference",
                            "cross_domain_hooks": "iterative solvers",
                            "design_rationale": "Suppress accumulated error",
                            "detail_spec": "Apply a bounded correction per step",
                            "evidence_need": "direct_validation",
                            "evidence_priority": "high",
                            "expected_effect": "correction reduces accumulated error",
                            "extraction_confidence": 0.8,
                            "limitation_notes": "Only the stated inference setting",
                            "priority_rationale": "Directly tests the mechanism",
                            "proposal_priority": "high",
                            "source_clause_index": 0,
                            "technical_keyword": "iterative correction",
                            "topic_relevance": "high",
                            "transfer_value": "medium",
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )
            atom = result[0]["atoms"][0]
            if omit_keyword:
                atom.pop("technical_keyword")
            if defect == "missing_condition":
                atom.pop("condition")
            elif defect == "extra_field":
                atom["invented"] = "unbound"
            elif defect == "invalid_clause":
                atom["source_clause_index"] = 99
            return result

    if defect:
        with pytest.raises(ArtifactValidationError, match="fields are invalid|invalid source clause"):
            DeepSeekEvidenceProposer(_Model()).extract_atoms(
                candidate={}, roles=["core_mechanism"],
                chunks=[{"chunk_id": "chunk-one", "text": exact_clause}], max_atoms=1,
            )
        return
    batches = DeepSeekEvidenceProposer(_Model()).extract_atoms(
        candidate={},
        roles=["core_mechanism"],
        chunks=[{"chunk_id": "chunk-one", "text": exact_clause}],
        max_atoms=1,
    )

    proposals = batches[0].rows
    assert proposals[0]["source_clause"] == exact_clause
    assert proposals[0]["mechanism"] == exact_clause
    assert proposals[0]["technical_keyword"] == (
        "Iterative correction reduces accumulated approximation" if omit_keyword else "iterative correction"
    )
    assert "source_clause_index" not in proposals[0]
    assert "cross_domain_hooks" in str(captured["prompt"])
    assert "never an array or object" in str(captured["prompt"])
    assert "choose source_clause_index" in str(captured["prompt"])
    assert "do not emit source_clause or mechanism" in str(captured["prompt"])


def test_glm_atom_review_uses_bounded_scientific_projection() -> None:
    captured: dict[str, object] = {}

    class FakeModel:
        def call(self, *, system: str, prompt: str):
            captured.update(system=system, prompt=prompt)
            return (
                {
                    "items": [
                        {
                            "atom_id": "technical-atom-a",
                            "verdict": "accepted",
                            "reason_code": "source_clause_entails_atom",
                        }
                    ]
                },
                {"schema_version": "edara.research-model-call/v1"},
                {"model_calls": 1, "network_requests": 1},
            )

    reviewer = GLMEvidenceReviewer(FakeModel())  # type: ignore[arg-type]
    batches = reviewer.review_atoms(
        {
            "schema_version": "edara.technical-atom-set/v1",
            "atom_set_id": "atom-set-a",
            "extraction_plan_sha256": "a" * 64,
            "atoms": [
                {
                    "atom_id": "technical-atom-a",
                    "candidate_id": "candidate-a",
                    "chunk_id": "chunk-a",
                    "parsed_paper_sha256": "b" * 64,
                    "technical_atom": {
                        "atom_role": "core_mechanism",
                        "condition": "under accelerated sampling",
                        "mechanism": "the exact source mechanism",
                        "expected_effect": "iteration error is bounded",
                        "source_clause": "the exact source mechanism",
                        "limitation_notes": "only the reported setting",
                        "detail_spec": "must not be sent to the reviewer",
                        "design_rationale": "must not be sent to the reviewer",
                    },
                }
            ],
        }
    )

    items = batches[0].rows
    assert items[0]["atom_id"] == "technical-atom-a"
    assert "Do not perform extended analysis" in str(captured["system"])
    assert "the exact source mechanism" in str(captured["prompt"])
    assert "detail_spec" not in str(captured["prompt"])
    assert "design_rationale" not in str(captured["prompt"])


def test_glm_screen_uses_compact_source_bound_projection() -> None:
    messages = GLMEvidenceReviewer.screen_messages(
        scope={"research_question": "scope"},
        candidate_set={
            "candidates": [{
                "candidate_id": "candidate-a",
                "title": "A paper",
                "year": 2024,
                "abstract": "A bounded abstract.",
                "retrieval_origins": [{"provider": "arxiv", "provider_id": "secret-id"}],
            }]
        },
        query_context=[{"query_id": "q0", "text": "query", "purpose": "validation",
                        "coverage_targets": ["direct_validation"]}],
    )
    assert messages["system"]
    assert '"candidate_id":"candidate-a"' in messages["prompt"]
    assert '"retrieval_providers":["arxiv"]' in messages["prompt"]
    assert "secret-id" not in messages["prompt"]


def test_glm_screen_returns_a_receipt_for_every_list_partition() -> None:
    class Model:
        call_ids = []

        def list_calls(self, *, system, prompt):
            body = json.loads(prompt)
            candidates = body["candidates"]
            for index, selected in enumerate((candidates[:2], candidates[2:])):
                partition = dict(body, candidates=selected)
                yield (
                    partition,
                    {
                        "items": [
                            {
                                "candidate_id": item["candidate_id"],
                                "verdict": "support_only",
                                "reason_code": "transferable_mechanism",
                            }
                            for item in selected
                        ],
                        "revision_requests": [],
                        "status": "accepted",
                        "reason_code": "screening_completed",
                    },
                    {"partition": index},
                    {"cost_microusd": 0, "model_calls": 1, "executor_calls": 0, "network_requests": 1},
                )

    candidates = [
        {
            "candidate_id": f"candidate-{index}",
            "title": f"Paper {index}",
            "year": 2024,
            "abstract": "A transferable mechanism.",
            "retrieval_origins": [],
        }
        for index in range(4)
    ]
    review, receipts, usage = GLMEvidenceReviewer(Model()).review(
        scope={}, candidate_set={"candidates": candidates}, query_context=[]
    )

    assert review["status"] == "accepted"
    assert len(review["items"]) == 4
    assert receipts == [{"partition": 0}, {"partition": 1}]
    assert usage["model_calls"] == 2


def test_atom_source_clause_choices_require_two_informative_grounding_terms() -> None:
    choices = _source_clause_options(
        "MRI.\nIterative correction reduces accumulated approximation error."
    )

    assert choices == [
        "Iterative correction reduces accumulated approximation error."
    ]


def test_relation_review_uses_bounded_payload_and_exact_statement_coverage() -> None:
    captured: dict[str, object] = {}

    class _Model:
        def call(self, **kwargs):
            captured.update(kwargs)
            return (
                {
                    "relations": [
                        {
                            "target_atom_id": "atom-a",
                            "statement_sha256": "a" * 64,
                            "requested_need": "direct_validation",
                            "relation": "supports",
                            "status": "accepted",
                            "quote_location_accurate": True,
                            "proposition_supported": True,
                            "condition_mechanism_sufficient": True,
                            "cross_sentence_complete": True,
                            "reason_code": "direct_support",
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    batches = GLMEvidenceReviewer(_Model()).review_relations(
        evidence_plan={"needs": [{"atom_id": "atom-a", "need": "direct_validation"}]},
        atom_set={
            "atoms": [
                {
                    "atom_id": "atom-a",
                    "technical_atom": {
                        "atom_role": "core_mechanism",
                        "condition": "during iterative inference",
                        "mechanism": "correction reduces accumulated error",
                        "expected_effect": "improved trajectory stability",
                        "source_clause": "Correction reduces accumulated error.",
                        "detail_spec": "must-not-enter-the-review-prompt",
                    },
                }
            ]
        },
        statements=[
            {
                "artifact_sha256": "a" * 64,
                "candidate_id": "paper-a",
                "statement": "Correction reduces accumulated error.",
                "qualifiers": ["iterative inference"],
                "exact_quote": "Correction reduces accumulated error.",
                "document_text_sha256": "b" * 64,
            }
        ],
    )

    prompt = str(captured["prompt"])
    assert len(batches[0].rows) == 1
    assert "must-not-enter-the-review-prompt" not in prompt
    assert "document_text_sha256" not in prompt
    assert "exactly one assessment for every shown pair" in prompt
    assert '"target_atom":{"atom_id":"atom-a"' in prompt
    assert '"expected_relation":"supports"' in prompt
    assert '"requested_need":"direct_validation"' in prompt


def test_relation_review_rejects_accepted_relation_outside_requested_need() -> None:
    class _Model:
        def call(self, **_kwargs):
            return (
                {
                    "relations": [
                        {
                            "target_atom_id": "atom-a",
                            "statement_sha256": "a" * 64,
                            "requested_need": "boundary_condition",
                            "relation": "supports",
                            "status": "accepted",
                            "quote_location_accurate": True,
                            "proposition_supported": True,
                            "condition_mechanism_sufficient": True,
                            "cross_sentence_complete": True,
                            "reason_code": "wrong_relation_for_need",
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    with pytest.raises(
        ArtifactValidationError, match="outside the requested need"
    ):
        GLMEvidenceReviewer(_Model()).review_relations(
            evidence_plan={
                "needs": [{"atom_id": "atom-a", "need": "boundary_condition"}]
            },
            atom_set={
                "atoms": [
                    {
                        "atom_id": "atom-a",
                        "technical_atom": {
                            "atom_role": "core_mechanism",
                            "condition": "during iterative inference",
                            "mechanism": "correction reduces accumulated error",
                            "expected_effect": "improved trajectory stability",
                            "source_clause": "Correction reduces accumulated error.",
                        },
                    }
                ]
            },
            statements=[
                {
                    "artifact_sha256": "a" * 64,
                    "candidate_id": "paper-a",
                    "statement": "Correction reduces accumulated error.",
                    "qualifiers": ["iterative inference"],
                    "exact_quote": "Correction reduces accumulated error.",
                }
            ],
        )


def test_statement_candidate_identity_is_derived_from_selected_chunk() -> None:
    class _Model:
        def call(self, **_kwargs):
            return (
                {
                    "statements": [
                        {
                            "source_index": 0,
                            "statement": "Correction reduces diffusion error.",
                            "qualifiers": ["test_time"],
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    batches = DeepSeekEvidenceProposer(_Model()).extract_statements(
        evidence_plan={"needs": []},
        atom_set={"atoms": []},
        parsed_papers=[],
        chunk_indexes=[
            {
                "candidate_id": "paper-a",
                "chunks": [
                    {
                        "chunk_id": "chunk-a",
                        "text": "Test-time correction reduces accumulated diffusion error.",
                        "char_start": 40,
                    }
                ],
            }
        ],
    )

    proposals = batches[0].rows
    assert proposals[0]["candidate_id"] == "paper-a"
    assert proposals[0]["char_start"] >= 40


@pytest.mark.parametrize(
    "qualifiers,expected",
    [
        ("condition: test-time", ["condition: test-time"]),
        (["condition: test-time", "condition: test-time", "bounded"],
         ["condition: test-time", "bounded"]),
        (
            {"condition": "test-time", "limitation_notes": "bounded setting"},
            ["condition: test-time", "limitation_notes: bounded setting"],
        ),
        ({"a": "b: c", "a: b": "c"}, ["a: b: c"]),
        (
            [{"condition": "bounded setting"}, {"condition": "bounded setting"}],
            ["condition: bounded setting"],
        ),
        (
            ["test-time", {"condition": "bounded setting"}],
            ["test-time", "condition: bounded setting"],
        ),
        (None, []),
    ],
)
def test_statement_qualifiers_normalize_without_losing_content(
    qualifiers, expected
) -> None:
    class _Model:
        def call(self, **_kwargs):
            return (
                {
                    "statements": [
                        {
                            "source_index": 0,
                            "statement": "Correction reduces diffusion error.",
                            "qualifiers": qualifiers,
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    batches = DeepSeekEvidenceProposer(_Model()).extract_statements(
        evidence_plan={"needs": []},
        atom_set={"atoms": []},
        parsed_papers=[],
        chunk_indexes=[
            {
                "candidate_id": "paper-a",
                "chunks": [
                    {
                        "chunk_id": "chunk-a",
                        "text": "Test-time correction reduces accumulated diffusion error.",
                        "char_start": 0,
                    }
                ],
            }
        ],
    )

    proposals = batches[0].rows
    assert proposals[0]["qualifiers"] == expected


@pytest.mark.parametrize("invalid", [
    {"qualifiers": [{"condition": {"nested": "unsupported"}}]},
    {"qualifiers": ["x" * 2049]},
    {"qualifiers": ["bounded\u0000invalid"]},
    {"statement": "x" * 1201},
    {"statement": "bounded\u0000invalid"},
    {"statement": {"invalid": "shape"}},
    {"source_index": True},
    {"source_index": 1},
    {"source_index": 46},
    {"unexpected": "field"},
])
def test_statement_qualifier_shape_error_is_model_output_error(invalid) -> None:
    from edara.agent.output_feedback import ModelOutputError

    class _Model:
        call_ids = ["saved-call"]

        def call(self, **_kwargs):
            return (
                {
                    "statements": [
                        {
                            "source_index": 0,
                            "statement": "Correction reduces diffusion error.",
                            "qualifiers": ["bounded"],
                            **invalid,
                        }
                    ]
                },
                None,
                {"cost_microusd": 0, "model_calls": 1, "network_requests": 1},
            )

    with pytest.raises(ModelOutputError) as captured:
        DeepSeekEvidenceProposer(_Model()).extract_statements(
            evidence_plan={"needs": []},
            atom_set={"atoms": []},
            parsed_papers=[],
            chunk_indexes=[
                {
                    "candidate_id": "paper-a",
                    "chunks": [
                        {
                            "chunk_id": "chunk-a",
                            "text": "Test-time correction reduces accumulated diffusion error.",
                            "char_start": 0,
                        }
                    ],
                }
            ],
        )
    assert set(captured.value.errors) == {"statements.0"}
    if "source_index" in invalid:
        assert "current query.chunks source_index values: [0]" in captured.value.errors["statements.0"]
        assert "outer retrieval sources" in captured.value.errors["statements.0"]


def test_evidence_content_contract_still_rejects_duplicate_qualifiers():
    from edara.agent.research_evidence_contracts import validate_evidence_statement_content
    with pytest.raises(ArtifactValidationError, match="duplicates"):
        validate_evidence_statement_content("Bounded observation.", ["bounded", "bounded"])


def test_statement_source_binding_failure_is_not_model_output_error(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import research_model_ports
    model = SimpleNamespace(call_ids=['saved-call'], call=lambda **kwargs: (
        {'statements': [{'source_index': 0, 'statement': 'Bounded observation.',
                         'qualifiers': ['bounded']}]}, None, {}))

    def broken_binding(*args):
        raise ArtifactValidationError('Source binding invariant failed.')

    monkeypatch.setattr(research_model_ports, '_source_span_for_statement', broken_binding)
    with pytest.raises(ArtifactValidationError, match='Source binding') as captured:
        DeepSeekEvidenceProposer(model).extract_statements(
            evidence_plan={'needs': []}, atom_set={'atoms': []}, parsed_papers=[],
            chunk_indexes=[{'candidate_id': 'source-a', 'chunks': [
                {'chunk_id': 'chunk-a', 'text': 'Bounded observation.', 'char_start': 0}]}])
    assert type(captured.value) is ArtifactValidationError


def test_evidence_gap_query_revision_accepts_two_bounded_queries() -> None:
    class _Model:
        def call(self, **_kwargs):
            query = {
                "text": "bounded diffusion correction failure",
                "purpose": "conflict_failure",
                "providers": ["arxiv"],
                "coverage_targets": ["failure_boundary"],
                "parent_query_id": "query-parent",
            }
            return (
                {"queries": [query, {**query, "text": "diffusion contraction limit"}]},
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    queries, _receipt, _usage = DeepSeekEvidenceProposer(_Model()).plan_queries(
        scope={"topic": "diffusion"},
        revision=2,
        parent_plan={"queries": [{"query_id": "query-parent"}]},
        evidence_gap={"required_relation": "bounds"},
        revision_source=None,
        prior_model_failure=None,
    )

    assert len(queries) == 2


def test_query_planner_receives_user_reference_leads_as_unverified_context() -> None:
    class _Model:
        def __init__(self):
            self.prompt = None

        def call(self, **kwargs):
            self.prompt = kwargs["prompt"]
            query = {
                "text": "low probability risk decision aggregation",
                "purpose": "direct_validation",
                "providers": ["arxiv"],
                "coverage_targets": ["interaction mechanism"],
                "parent_query_id": None,
            }
            return (
                {"queries": [query]},
                None,
                {"cost_microusd": 0, "model_calls": 0, "network_requests": 0},
            )

    model = _Model()
    DeepSeekEvidenceProposer(model, providers=["arxiv"]).plan_queries(
        scope={
            "topic": "low probability risk decision",
            "reference_leads": [{
                "url": "https://example.org/lead-paper",
                "kind": "paper",
                "note": "user supplied starting point",
                "status": "unverified_user_lead",
            }],
        },
        revision=1,
        parent_plan=None,
        evidence_gap=None,
        revision_source=None,
        prior_model_failure=None,
    )
    assert "https://example.org/lead-paper" in model.prompt
    assert "unverified" in model.prompt.lower()


def test_query_planner_uses_the_current_provider_capability_view() -> None:
    class _Model:
        def __init__(self):
            self.calls = 0

        def call(self, **_kwargs):
            self.calls += 1
            query = {
                "text": "bounded retrieval",
                "purpose": "direct_validation",
                "providers": ["arxiv"],
                "coverage_targets": ["mechanism"],
                "parent_query_id": None,
            }
            return {"queries": [query]}, None, {}

    model = _Model()
    proposer = DeepSeekEvidenceProposer(
        model,
        providers=["arxiv", "openalex", "crossref"],
        provider_availability=lambda: ("arxiv",),
    )
    queries, _, _ = proposer.plan_queries(
        scope={"topic": "bounded retrieval"}, revision=1, parent_plan=None,
        evidence_gap=None, revision_source=None, prior_model_failure=None,
    )
    assert queries[0]["providers"] == ["arxiv"]
    assert proposer.available_providers() == ("arxiv",)

    proposer.provider_availability = lambda: ()
    queries, _, _ = proposer.plan_queries(
        scope={"topic": "bounded retrieval"}, revision=2,
        parent_plan={"queries": []}, evidence_gap=None,
        revision_source=None, prior_model_failure=None,
    )
    assert queries == []
    assert model.calls == 1


def test_live_fulltext_reads_only_run_mounted_local_pdf(tmp_path: Path) -> None:
    local = tmp_path / "local-pdf"
    local.mkdir()
    content = b"%PDF-1.7\nlocal fixture\n%%EOF"
    (local / "paper.pdf").write_bytes(content)
    acquisition = LiveFullTextAcquisition(_SearchAdapter(), tmp_path)

    result = acquisition.fetch(
        candidate={"candidate_id": "paper-local"},
        route={
            "provider": "local",
            "location_type": "local_pdf",
            "locator": "local-pdf/paper.pdf",
            "license": "CC-BY-4.0",
        },
        max_bytes=1024,
    )

    assert result == {
        "data": content,
        "media_type": "application/pdf",
        "license": "CC-BY-4.0",
    }


def test_live_fulltext_normalizes_openalex_provider_error() -> None:
    class _OpenAlex403Adapter(_SearchAdapter):
        def fetch_openalex_oa_pdf(self, locator: str, *, max_bytes: int):
            raise OpenAlexOaPdfError("provider_error")

    acquisition = LiveFullTextAcquisition(
        _OpenAlex403Adapter(), Path("."), allowed_hosts=frozenset({"oa.example"})
    )
    with pytest.raises(SearchAPIError) as raised:
        acquisition.fetch(
            candidate={"candidate_id": "paper-openalex"},
            route={
                "provider": "openalex",
                "location_type": "openalex_oa_pdf",
                "locator": "https://oa.example/paper.pdf",
                "license": "CC-BY-4.0",
            },
            max_bytes=1024,
        )
    assert raised.value.category == "provider_error"


def test_live_fulltext_blocks_unapproved_publisher_hosts() -> None:
    class _FailIfCalledAdapter(_SearchAdapter):
        def fetch_openalex_oa_pdf(self, locator: str, *, max_bytes: int):
            raise AssertionError("policy must reject the route before network access")

    acquisition = LiveFullTextAcquisition(_FailIfCalledAdapter(), Path("."))
    with pytest.raises(SearchAPIError) as raised:
        acquisition.fetch(
            candidate={"candidate_id": "paper-blocked"},
            route={
                "provider": "openalex",
                "location_type": "openalex_oa_pdf",
                "locator": "https://www.jneurosci.org/content/paper.full.pdf",
                "license": "CC-BY-4.0",
            },
            max_bytes=1024,
        )
    assert raised.value.category == "route_host_not_allowed"
    assert raised.value.phase == "policy"
