from __future__ import annotations

import hashlib
from typing import Mapping, Sequence
from edara.agent.contracts import canonical_json_bytes
from edara.agent.research_contracts import build_research_scope
from edara.agent.research_evidence_contracts import build_candidate_review_v2
from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
from edara.errors import SearchAPIError

ZERO_USAGE = {
    "cost_microusd": 0,
    "executor_calls": 1,
    "model_calls": 0,
    "network_requests": 0,
}


def _receipt(role: str, ordinal: int) -> dict[str, object]:
    return {
        "schema_version": "edara.test-model-receipt/v1",
        "role": role,
        "ordinal": ordinal,
    }


class FakeDiscoveryProposer:
    def frame(self, topic: Mapping[str, object]):
        return (
            build_research_scope(
                topic=topic["topic"],
                intent=topic["intent"],
                objects=["iterative generative model"],
                tasks=["test-time error suppression"],
                methods=["iterative correction"],
                mechanisms=["contraction stability"],
                constraints=["immutable weights"],
                unknowns=["failure boundary"],
                include=["source-bound empirical or theoretical results"],
                exclude=["training-time-only remedies"],
            ),
            _receipt("scope_proposer", 1),
            ZERO_USAGE,
        )

    def plan_queries(
        self,
        *,
        scope: Mapping[str, object],
        revision: int,
        parent_plan: Mapping[str, object] | None,
        evidence_gap: Mapping[str, object] | None,
        revision_source: Mapping[str, object] | None,
        prior_model_failure: Mapping[str, object] | None,
        research_intent: Mapping[str, object] | None = None,
    ):
        assert scope["topic"]
        assert prior_model_failure is None
        if research_intent is not None and revision > 1:
            assert parent_plan is not None
            return ([dict(text=f'diffusion stability alternative mechanism {revision}',
                purpose='feedback_repair', providers=['arxiv'],
                coverage_targets=list(research_intent['evidence_goals']),
                parent_query_id=parent_plan['queries'][0]['query_id'])],
                _receipt('query_proposer', revision), ZERO_USAGE)
        if revision == 1:
            queries = [
                {
                    "text": "iterative diffusion accumulated error test time correction",
                    "purpose": "direct_validation",
                    "providers": ["arxiv", "openalex"],
                    "coverage_targets": ["test-time correction"],
                    "parent_query_id": None,
                },
                {
                    "text": "diffusion trajectory contraction stability boundary",
                    "purpose": "boundary_condition",
                    "providers": ["arxiv"],
                    "coverage_targets": ["failure boundary"],
                    "parent_query_id": None,
                },
            ]
        else:
            assert parent_plan is not None
            assert (evidence_gap is None) != (revision_source is None)
            request = (
                None
                if revision_source is None
                else revision_source["revision_requests"][0]
            )
            queries = [
                {
                    "text": (
                        "test time diffusion correction instability failure boundary"
                        if evidence_gap is not None
                        else "bounded test time diffusion trajectory correction"
                    ),
                    "purpose": (
                        "conflict_failure"
                        if evidence_gap is not None
                        else "screening_revision"
                    ),
                    "providers": ["openalex", "arxiv"],
                    "coverage_targets": [
                        str(
                            evidence_gap["required_relation"]
                            if evidence_gap is not None
                            else request["coverage_target"]
                        )
                    ],
                    "parent_query_id": (
                        parent_plan["queries"][0]["query_id"]
                        if request is None
                        else request["query_id"]
                    ),
                }
            ]
        return queries, _receipt("query_proposer", revision), ZERO_USAGE


def _row(
    *,
    provider: str,
    title: str,
    doi: str | None,
    arxiv_id: str | None,
    openalex_id: str | None,
) -> dict[str, object]:
    locations = []
    if arxiv_id:
        locations.append(
            {
                "provider": "arxiv",
                "location_type": "arxiv_pdf",
                "locator": f"https://arxiv.org/pdf/{arxiv_id}",
                "version": "submitted",
                "license": "https://arxiv.org/licenses/nonexclusive-distrib/1.0/",
            }
        )
    if openalex_id:
        locations.append(
            {
                "provider": "openalex",
                "location_type": "openalex_oa_pdf",
                "locator": f"https://open.example/{openalex_id}.pdf",
                "version": "published",
                "license": "https://creativecommons.org/licenses/by/4.0/",
            }
        )
    return {
        "provider_id": arxiv_id or openalex_id,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "openalex_id": openalex_id,
        "title": title,
        "authors": ["A. Researcher"],
        "year": 2025,
        "abstract": "Test-time iterative correction stabilizes accumulated diffusion approximation error.",
        "access_locations": locations,
    }


class FakeProviderSearch:
    def __init__(self, *, inject_once: bool = False) -> None:
        self.inject_once = inject_once
        self.injected = False
        self.calls: list[tuple[str, str]] = []

    def search(self, provider: str, query: Mapping[str, object]):
        self.calls.append((provider, str(query["query_id"])))
        purpose = str(query["purpose"])
        if purpose == "conflict_failure" and self.inject_once and not self.injected:
            self.injected = True
            error = SearchAPIError("provider_unavailable_validation_fault")
            error.category = "provider_unavailable_validation_fault"
            raise error
        if purpose == "direct_validation":
            if provider == "arxiv":
                return [
                    _row(
                        provider=provider,
                        title="Test-Time Correction of Diffusion Trajectories",
                        doi="10.1000/trajectory.1",
                        arxiv_id="2501.01234",
                        openalex_id=None,
                    )
                ]
            return [
                _row(
                    provider=provider,
                    title="Test-Time Correction of Diffusion Trajectories",
                    doi="10.1000/trajectory.1",
                    arxiv_id=None,
                    openalex_id="W1001",
                )
            ]
        if purpose == "boundary_condition" and provider == "arxiv":
            return [
                _row(
                    provider=provider,
                    title="Stability Limits for Accelerated Diffusion",
                    doi=None,
                    arxiv_id="2502.02345",
                    openalex_id=None,
                )
            ]
        if purpose == "conflict_failure" and provider == "openalex":
            return [
                _row(
                    provider=provider,
                    title="Failure Regimes of Iterative Denoising Correction",
                    doi="10.1000/trajectory.3",
                    arxiv_id=None,
                    openalex_id="W1003",
                )
            ]
        return []


class FakeDiscoveryReviewer:
    identity = {
        "adapter_id": "deterministic-evidence-reviewer-v1",
        "model_id": "deterministic-evidence-reviewer",
        "provider_endpoint_id": "offline-evaluator",
    }

    def review(
        self, *, scope: Mapping[str, object], candidate_set: Mapping[str, object], query_context=None
    ):
        assert scope["intent"]
        items = [
            {
                "candidate_id": item["candidate_id"],
                "verdict": "accepted",
                "reason_code": "topic_and_query_aligned",
            }
            for item in candidate_set["candidates"]
        ]
        from edara.agent.research_evidence_contracts import build_candidate_review_v2

        return (
            build_candidate_review_v2(
                candidate_set_sha256=hashlib.sha256(
                    canonical_json_bytes(candidate_set)
                ).hexdigest(),
                reviewer_identity=self.identity,
                items=items,
                revision_requests=[],
                status="accepted",
                reason_code="bounded_candidates_accepted",
            ),
            _receipt("shortlist_reviewer", 1),
            ZERO_USAGE,
        )


class FakeAcquisition:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def fetch(
        self,
        *,
        candidate: Mapping[str, object],
        route: Mapping[str, object],
        max_bytes: int,
    ):
        self.calls.append((str(candidate["candidate_id"]), str(route["provider"])))
        if candidate["doi"] == "10.1000/trajectory.1" and route["provider"] == "arxiv":
            raise SearchAPIError("arxiv_route_unavailable")
        data = (
            "%PDF-1.7\nfixture research document "
            + str(candidate["candidate_id"])
            + "\n%%EOF"
        ).encode("utf-8")
        assert len(data) < max_bytes
        return {
            "data": data,
            "media_type": "application/pdf",
            "license": route["license"],
        }


class FakeAtomProposer:
    def plan_atoms(
        self,
        *,
        scope: Mapping[str, object],
        shortlist: Mapping[str, object],
        parsed_papers: Sequence[Mapping[str, object]],
        selections: Sequence[Mapping[str, object]],
        evidence_gap: Mapping[str, object] | None,
        remaining_budget: Mapping[str, int],
    ):
        assert evidence_gap is None and (remaining_budget["model_calls"] is None or remaining_budget["model_calls"] >= 0)
        assignments = []
        candidates_by_chunk_index = {
            str(item["chunk_index_sha256"]): str(item["candidate_id"])
            for item in parsed_papers
            if item["status"] == "parsed"
        }
        for selection in selections:
            candidate_id = candidates_by_chunk_index[
                str(selection["chunk_index_sha256"])
            ]
            assignments.append(
                {
                    "candidate_id": candidate_id,
                    "passage_selection_sha256": hashlib.sha256(
                        canonical_json_bytes(selection)
                    ).hexdigest(),
                    "roles": ["core_mechanism"],
                    "max_atoms": 1,
                    "reason": "One source-bound mechanism addresses the synthetic research gap.",
                }
            )
        return assignments, _receipt("atom_planner", 1), ZERO_USAGE

    def extract_atoms(
        self,
        *,
        candidate: Mapping[str, object],
        roles: Sequence[str],
        chunks: Sequence[Mapping[str, object]],
        max_atoms: int,
        previous_atoms=(),
    ):
        chunk = chunks[0]
        clause = str(chunk["text"])
        from edara.agent.research_list import single_batch
        return single_batch(
            [
                {
                    "chunk_id": chunk["chunk_id"],
                    "atom_role": roles[0],
                    "category": "Diffusion stability",
                    "condition": "Under bounded iterative diffusion perturbations",
                    "cross_domain_hooks": "The stability argument transfers to iterative solvers.",
                    "design_rationale": "Local correction targets accumulated trajectory error.",
                    "detail_spec": "Apply a correction only during immutable-model inference.",
                    "evidence_need": "high",
                    "evidence_priority": "high",
                    "expected_effect": "Iterative correction reduces accumulated diffusion error",
                    "extraction_confidence": 0.95,
                    "limitation_notes": "The guarantee depends on a bounded or contractive update.",
                    "mechanism": "Iterative test-time correction reduces accumulated diffusion error",
                    "priority_rationale": "The mechanism directly addresses the research intent.",
                    "proposal_priority": "high",
                    "source_clause": clause,
                    "technical_keyword": "iterative correction",
                    "topic_relevance": "high",
                    "transfer_value": "high",
                }
            ][:max_atoms],
            _receipt("atom_proposer", 1),
            ZERO_USAGE,
        )


class FakeAtomReviewer:
    def review_atoms(self, atom_set: Mapping[str, object]):
        from edara.agent.research_list import single_batch
        return single_batch(
            [
                {
                    "atom_id": item["atom_id"],
                    "verdict": "accepted",
                    "reason_code": "source_span_entails_atomic_statement",
                }
                for item in atom_set["atoms"]
            ],
            _receipt("atom_reviewer", 1),
            ZERO_USAGE,
        )


class FakeEvidenceProposer:
    def plan_evidence(
        self,
        *,
        focus_portfolio: Mapping[str, object],
        atom_set: Mapping[str, object],
    ):
        assert focus_portfolio["core"]
        needs = []
        for atom_id in focus_portfolio["core"]:
            needs.extend(
                [
                    {
                        "atom_id": atom_id,
                        "need": "direct_validation",
                        "priority": "high",
                        "search_hint": "independent test-time diffusion correction result",
                    },
                    {
                        "atom_id": atom_id,
                        "need": "boundary_condition",
                        "priority": "high",
                        "search_hint": "instability or non-contractive failure boundary",
                    },
                    {
                        "atom_id": atom_id,
                        "need": "conflict_failure",
                        "priority": "high",
                        "search_hint": "failure case contradicting the atomic statement",
                    },
                ]
            )
        return needs, _receipt("evidence_planner", 1), ZERO_USAGE

    def extract_statements(
        self,
        *,
        evidence_plan: Mapping[str, object],
        atom_set: Mapping[str, object],
        parsed_papers: Sequence[Mapping[str, object]],
        chunk_indexes: Sequence[Mapping[str, object]],
        evidence_gap: Mapping[str, object] | None = None,
    ):
        assert evidence_plan["needs"] and atom_set["atoms"]
        statements = []
        for parsed, index in zip(parsed_papers, chunk_indexes, strict=False):
            chunk = index["chunks"][0]
            quote = str(chunk["text"])
            statements.append(
                {
                    "candidate_id": parsed["candidate_id"],
                    "chunk_id": chunk["chunk_id"],
                    "statement": "The source reports test-time iterative correction behavior and its stability conditions.",
                    "qualifiers": ["iterative diffusion", "test time"],
                    "exact_quote": quote,
                    "char_start": chunk["char_start"],
                    "char_end": chunk["char_end"],
                }
            )
        from edara.agent.research_list import single_batch
        return single_batch(
            statements,
            _receipt("statement_proposer", len(parsed_papers)),
            ZERO_USAGE,
        )


class FakeEvidenceReviewer:
    identity = FakeDiscoveryReviewer.identity

    def __init__(self) -> None:
        self.calls = 0

    def review_relations(
        self,
        *,
        evidence_plan: Mapping[str, object],
        atom_set: Mapping[str, object],
        statements: Sequence[Mapping[str, object]],
    ):
        self.calls += 1
        results = []
        planned = {
            (str(item["atom_id"]), str(item["need"]))
            for item in evidence_plan["needs"]
        }
        for atom in atom_set["atoms"]:
            different = next(
                item
                for item in statements
                if item["candidate_id"] != atom["candidate_id"]
            )
            if (str(atom["atom_id"]), "direct_validation") in planned:
                results.append(
                    {
                        "target_atom_id": atom["atom_id"],
                        "statement_sha256": different["artifact_sha256"],
                        "requested_need": "direct_validation",
                        "relation": "supports",
                        "status": "accepted",
                        "quote_location_accurate": True,
                        "proposition_supported": True,
                        "condition_mechanism_sufficient": True,
                        "cross_sentence_complete": True,
                        "reason_code": "independent_source_supports_atom",
                    }
                )
            if (str(atom["atom_id"]), "conflict_failure") in planned:
                results.append(
                    {
                        "target_atom_id": atom["atom_id"],
                        "statement_sha256": different["artifact_sha256"],
                        "requested_need": "conflict_failure",
                        "relation": "contradicts",
                        "status": "accepted",
                        "quote_location_accurate": True,
                        "proposition_supported": True,
                        "condition_mechanism_sufficient": True,
                        "cross_sentence_complete": True,
                        "reason_code": "independent_source_contradicts_atom",
                    }
                )
            if (str(atom["atom_id"]), "boundary_condition") in planned and (
                self.calls > 1
                or (str(atom["atom_id"]), "direct_validation") not in planned
            ):
                boundary = statements[-1]
                results.append(
                    {
                        "target_atom_id": atom["atom_id"],
                        "statement_sha256": boundary["artifact_sha256"],
                        "requested_need": "boundary_condition",
                        "relation": "bounds",
                        "status": "accepted",
                        "quote_location_accurate": True,
                        "proposition_supported": True,
                        "condition_mechanism_sufficient": True,
                        "cross_sentence_complete": True,
                        "reason_code": "independent_source_bounds_atom",
                    }
                )
        from edara.agent.research_list import single_batch
        return single_batch(results, _receipt("evidence_reviewer", self.calls), ZERO_USAGE)
