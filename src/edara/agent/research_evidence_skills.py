from __future__ import annotations
from .store_v2 import StateStoreError

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Mapping, Protocol, Sequence
from edara.errors import ArtifactValidationError, SearchAPIError
from .contracts import canonical_json_bytes
from .research_contracts import validate_research_model_call, validate_research_scope
from .research_evidence_contracts import build_atom_extraction_plan, build_atom_focus_portfolio, build_atom_record, build_atom_review, build_evidence_coverage, build_evidence_gap, build_evidence_graph, build_evidence_query_plan, build_evidence_relation, build_evidence_statement, build_fulltext_acquisition_plan, build_fulltext_receipt_v2, build_literature_query, build_literature_query_plan_v2, build_literature_search_receipt_v2, build_literature_shortlist_v2, build_paper_candidate_set_v2, build_paper_candidate_v2, build_parsed_paper, build_passage_selection, build_research_artifact_collection, build_source_chunk, build_source_chunk_index, build_technical_atom_set, build_literature_retrieval_request_v2, build_supplement_retrieval_state_v2, validate_atom_extraction_plan, validate_atom_focus_portfolio, validate_atom_review, validate_candidate_review_v2, validate_evidence_graph, validate_evidence_query_plan, validate_evidence_relation, validate_evidence_statement, validate_fulltext_receipt, validate_literature_query_plan_v2, validate_literature_search_receipt_v2, validate_literature_shortlist_v2, validate_paper_candidate_set_v2, validate_paper_candidate_v2, validate_parsed_paper, validate_passage_selection, validate_research_artifact_collection, validate_research_model_failure, validate_source_chunk_index, validate_technical_atom_set, validate_evidence_gap
from .research_evidence_contracts import RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA
from .retrieval_availability import record_decision
from .skill import SkillPort
from .skill_contracts import build_skill_result, build_skill_spec, validate_skill_invocation
from .output_feedback import validate_generated
from .research_list import ListBatch

TOPIC_FRAME_CAPABILITY = "research.topic.frame"


QUERY_PLAN_CAPABILITY = "literature.query.plan"


SEARCH_CAPABILITY = "literature.search"


IDENTITY_MERGE_CAPABILITY = "literature.identity.merge"


SCREEN_CAPABILITY = "literature.screen"


SHORTLIST_VERIFY_CAPABILITY = "literature.shortlist.verify"


FULLTEXT_ACQUIRE_CAPABILITY = "literature.fulltext.acquire"


PDF_PARSE_CAPABILITY = "literature.pdf.parse"


PASSAGE_RANK_CAPABILITY = "literature.passage.rank"


ATOM_PLAN_CAPABILITY = "literature.atom.plan"


ATOM_EXTRACT_CAPABILITY = "literature.atom.extract"


ATOM_REVIEW_CAPABILITY = "literature.atom.review"


ATOM_FOCUS_CAPABILITY = "literature.atom.focus"


EVIDENCE_QUERY_CAPABILITY = "evidence.query.plan"


EVIDENCE_STATEMENT_CAPABILITY = "evidence.statement.extract"


EVIDENCE_RELATION_CAPABILITY = "evidence.relation.review"


EVIDENCE_GRAPH_CAPABILITY = "evidence.graph.build"


EVIDENCE_COVERAGE_CAPABILITY = "evidence.coverage.inspect"


def _validate_evidence_plan_binding(plan, focus, atom_set) -> None:
    """Validate model needs against the exact, full source-bound atom set."""
    atom_ids = {str(atom["atom_id"]) for atom in atom_set["atoms"]}
    focus_groups = {
        name: {str(atom_id) for atom_id in focus[name]}
        for name in ("core", "supporting", "context")
    }
    if any(group - atom_ids for group in focus_groups.values()):
        raise ArtifactValidationError("Evidence focus portfolio references an unknown atom.")
    seen = set()
    by_atom = {}
    for item in plan["needs"]:
        key = (str(item["atom_id"]), str(item["need"]))
        if key in seen:
            raise ArtifactValidationError("Evidence query plan contains duplicate needs.")
        seen.add(key)
        atom_id = str(item["atom_id"])
        if atom_id not in atom_ids:
            raise ArtifactValidationError("Evidence query plan references an unknown atom.")
        by_atom.setdefault(atom_id, set()).add(str(item["need"]))
    for atom_id in sorted(focus_groups["core"]):
        needs = by_atom.get(atom_id, set())
        if "direct_validation" not in needs or not ({"boundary_condition", "conflict_failure"} & needs):
            raise ArtifactValidationError(
                f"Evidence query plan lacks required core coverage for {atom_id}."
            )


RESEARCH_TOPIC_INPUT_SCHEMA = "edara.research-topic-input/v2"
RESEARCH_TOPIC_INPUT_SCHEMA_V3 = "edara.research-topic-input/v3"
_TOPIC_INPUT_SCHEMAS = {RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3}


ZERO_SHA256 = "0" * 64


def build_research_topic_input(
    *,
    topic: str,
    intent: str,
    source_id: str,
    source_sha256: str,
    source_text: str,
    references: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    payload = {
        "schema_version": RESEARCH_TOPIC_INPUT_SCHEMA_V3 if references else RESEARCH_TOPIC_INPUT_SCHEMA,
        "source_id": source_id,
        "source_sha256": source_sha256,
        "source_text": source_text,
        "topic": topic,
        "intent": intent,
    }
    if references:
        payload["references"] = [dict(item) for item in references]
    return validate_research_topic_input(payload)


def validate_research_topic_input(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) not in ({
        "intent",
        "schema_version",
        "source_id",
        "source_sha256",
        "source_text",
        "topic",
    }, {
        "intent",
        "references",
        "schema_version",
        "source_id",
        "source_sha256",
        "source_text",
        "topic",
    }):
        raise ArtifactValidationError("Research topic input fields are invalid.")
    schema = value["schema_version"]
    if not isinstance(schema, str) or schema not in _TOPIC_INPUT_SCHEMAS:
        raise ArtifactValidationError("Research topic input schema is unsupported.")
    if schema == RESEARCH_TOPIC_INPUT_SCHEMA_V3 and "references" not in value:
        raise ArtifactValidationError("Research topic references are required for v3.")
    if schema == RESEARCH_TOPIC_INPUT_SCHEMA and "references" in value:
        raise ArtifactValidationError("Research topic references require v3.")
    source_id = str(value["source_id"])
    if re.fullmatch(r"[a-z][a-z0-9._:-]{0,159}", source_id) is None:
        raise ArtifactValidationError("Research topic source ID is invalid.")
    source_sha = str(value["source_sha256"])
    if re.fullmatch(r"[0-9a-f]{64}", source_sha) is None:
        raise ArtifactValidationError("Research topic source hash is invalid.")
    topic = value["topic"]
    intent = value["intent"]
    source_text = value["source_text"]
    if not isinstance(topic, str) or topic != topic.strip() or not topic:
        raise ArtifactValidationError("Research topic is invalid.")
    if not isinstance(intent, str) or intent != intent.strip() or not intent:
        raise ArtifactValidationError("Research intent is invalid.")
    if (
        not isinstance(source_text, str)
        or not source_text.strip()
        or source_text != source_text.strip()
        or len(source_text) > 64_000
    ):
        raise ArtifactValidationError("Research source text is invalid.")
    if schema == RESEARCH_TOPIC_INPUT_SCHEMA_V3:
        references = value["references"]
        if not isinstance(references, list) or len(references) > 32:
            raise ArtifactValidationError("Research topic references are invalid.")
        for item in references:
            if not isinstance(item, Mapping) or set(item) != {"url", "kind", "note"}:
                raise ArtifactValidationError("Research topic reference fields are invalid.")
            url, kind, note = item["url"], item["kind"], item["note"]
            if (not isinstance(url, str) or not re.fullmatch(r"https?://[^\s]{1,2048}", url)
                    or not isinstance(kind, str) or kind not in {"paper", "blog", "project", "dataset", "other"}
                    or not isinstance(note, str) or len(note) > 2000):
                raise ArtifactValidationError("Research topic reference is invalid.")
        if len({item["url"] for item in references}) != len(references):
            raise ArtifactValidationError("Research topic references are duplicated.")
    return dict(value)


class ResearchWorkspace(Protocol):
    def read_json(self, digest: str) -> dict[str, object]: ...
    def write_json(self, value: Mapping[str, object]) -> Mapping[str, object]: ...
    def read_topic(self, digest: str) -> dict[str, object]: ...
    def write_bytes(self, data: bytes, *, suffix: str) -> Mapping[str, object]: ...
    def read_bytes(self, digest: str, *, suffix: str) -> bytes: ...
    def byte_path(self, digest: str, *, suffix: str) -> Path: ...

    def active_evidence_relation_sha256s(self) -> set[str]: ...


def _active_prior_relation_hashes(
    prior_graph: Mapping[str, object], active_relation_sha256s: set[str]
) -> tuple[list[str], list[str]]:
    """Keep only prior graph relations still represented by active Evidence."""
    accepted = [
        str(item)
        for item in prior_graph["accepted_relation_sha256"]
        if str(item) in active_relation_sha256s
    ]
    insufficient = [
        str(item)
        for item in prior_graph["insufficient_relation_sha256"]
        if str(item) in active_relation_sha256s
    ]
    return accepted, insufficient


def _prior_accepted_relation_hashes_for_pairs(
    prior_graph: Mapping[str, object],
    current_pairs: set[tuple[str, str]],
    read_json,
) -> list[str]:
    """Keep historical accepted relations whose atom/need is still in scope."""
    retained = []
    for reference in prior_graph["accepted_relation_sha256"]:
        relation = validate_evidence_relation(read_json(str(reference)))
        pair = (str(relation["target_atom_id"]), str(relation["requested_need"]))
        if pair in current_pairs:
            retained.append(str(reference))
    return sorted(set(retained))


class DiscoveryProposerPort(Protocol):
    def frame(
        self, topic: Mapping[str, object]
    ) -> tuple[
        Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]
    ]: ...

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
    ) -> tuple[
        Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]
    ]: ...


class ProviderSearchPort(Protocol):
    def search(
        self, provider: str, query: Mapping[str, object]
    ) -> Sequence[Mapping[str, object]]: ...


class DiscoveryReviewerPort(Protocol):
    def review(
        self,
        *,
        scope: Mapping[str, object],
        candidate_set: Mapping[str, object],
        query_context=None,
    ) -> tuple[
        Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]
    ]: ...


class _EvidenceSkill:
    adapter_mode = "registered_research_evidence"

    def __init__(self, workspace: ResearchWorkspace) -> None:
        self.workspace = workspace
        self.call_count = 0

    @property
    def skill_spec(self) -> Mapping[str, object]:
        return dict(self._spec)

    def _call(self, invocation: Mapping[str, object]) -> dict[str, object]:
        self._reset_model_call_state()
        parsed = validate_skill_invocation(invocation, skill_spec=self._spec)
        self.call_count += 1
        return parsed

    def _model(self) -> object | None:
        for role in ("proposer", "reviewer"):
            adapter = getattr(self, role, None)
            model = getattr(adapter, "model", None)
            if model is not None:
                return model
        return None

    def _reset_model_call_state(self) -> None:
        model = self._model()
        if model is not None:
            setattr(model, "last_receipt", None)
            setattr(model, "last_usage", None)

    def failed_model_call(
        self,
    ) -> tuple[dict[str, object], dict[str, int]] | None:
        model = self._model()
        receipt = None if model is None else getattr(model, "last_receipt", None)
        usage = None if model is None else getattr(model, "last_usage", None)
        if not isinstance(receipt, Mapping) or not isinstance(usage, Mapping):
            return None
        return dict(receipt), {str(key): int(value) for key, value in usage.items()}

    @staticmethod
    def _usage(
        *, model_calls: int = 0, network_requests: int = 0, cost_microusd: int = 0
    ) -> dict[str, int]:
        return {
            "cost_microusd": cost_microusd,
            "executor_calls": 1,
            "model_calls": model_calls,
            "network_requests": network_requests,
        }

    def _complete(
        self,
        call: Mapping[str, object],
        *,
        reason: str,
        outputs: Mapping[str, object],
        artifacts: Sequence[str],
        outcome: str = "not_assessed",
        usage: Mapping[str, int] | None = None,
    ) -> dict[str, object]:
        return build_skill_result(
            skill_spec=self._spec,
            invocation=call,
            status="completed",
            outcome=outcome,
            failure_class=None,
            reason_code=reason,
            outputs=outputs,
            output_artifact_sha256=sorted(set(artifacts)),
            usage=self._usage() if usage is None else usage,
            created_at=str(call["created_at"]),
        )


class TopicFrameV2Skill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: DiscoveryProposerPort
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self._spec = build_skill_spec(
            skill_id="skill.research.topic-frame-v2",
            skill_version="v2",
            capability_id=TOPIC_FRAME_CAPABILITY,
            input_schema={"topic_sha256": "sha256"},
            output_schema={"scope_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        topic = self.workspace.read_topic(str(call["inputs"]["topic_sha256"]))
        context = None
        if 'research_request_sha256' in call['inputs']:
            request = self.workspace.read_json(call['inputs']['research_request_sha256'])
            from .experiment_commitment import enabled
            if request['request_kind'] == 'research_revision' and enabled(self.workspace.store.view()):
                from .direction_feedback import history
                from .discovery_planning import current_intent
                context = dict(request=request, research_intent=current_intent(self.workspace.store.view()),
                               direction_feedback=history(self.workspace.store.view()))
        scope, receipt, usage = self.proposer.frame(topic, **({'request_context': context} if context is not None else {}))
        scope = validate_research_scope(scope)
        if scope["topic"] != topic["topic"] or scope["intent"] != topic["intent"]:
            raise ArtifactValidationError(
                "Research scope changes the captured topic or intent."
            )
        # User supplied links are research leads, not evidence. Preserve them
        # in the committed scope so query planning and reviewers can decide
        # whether to fetch and verify them, without granting scientific status.
        references = topic.get("references", [])
        if references:
            scope = {
                **scope,
                "schema_version": "edara.research-scope/v2",
                "reference_leads": [
                    {**dict(item), "status": "unverified_user_lead"}
                    for item in references
                ],
            }
            scope["scope_id"] = hashlib.sha256(canonical_json_bytes({
                key: value for key, value in scope.items() if key != "scope_id"
            })).hexdigest()
            scope["scope_id"] = "research-scope-" + scope["scope_id"]
            scope = validate_research_scope(scope)
        scope_ref = self.workspace.write_json(scope)
        artifacts = [str(scope_ref["sha256"])]
        if receipt is not None:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        return self._complete(
            call,
            reason="research_scope_created",
            outputs={"scope_sha256": scope_ref["sha256"]},
            artifacts=artifacts,
            usage=usage,
        )


class QueryPlanV2Skill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: DiscoveryProposerPort
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self._spec = build_skill_spec(
            skill_id="skill.research.query-plan-v2",
            skill_version="v2",
            capability_id=QUERY_PLAN_CAPABILITY,
            input_schema={
                "discovery_request_sha256": "sha256",
                "evidence_gap_sha256": "sha256",
                "parent_plan_sha256": "sha256",
                "prior_model_failure_sha256": "sha256",
                "revision": "integer",
                "revision_source_sha256": "sha256",
                "scope_sha256": "sha256",
            },
            output_schema={"query_count": "integer", "query_plan_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        scope_sha = str(inputs["scope_sha256"])
        scope = validate_research_scope(self.workspace.read_json(scope_sha))
        from .discovery_planning import validate_discovery_request, REQUEST_SCHEMA
        request_sha = inputs['discovery_request_sha256']
        request = None if request_sha == ZERO_SHA256 else validate_discovery_request(self.workspace.read_json(request_sha))
        if inputs.get('research_request_sha256'):
            from .policy_evidence_need import modern
            bound_need = self.workspace.read_json(inputs['research_request_sha256'])
            if modern(bound_need):
                from .research_autonomy import build_research_plan_intent
                need_intent = build_research_plan_intent(question=bound_need['question'],
                    evidence_goals=bound_need['completion_conditions'], priorities=[bound_need['purpose']],
                    strategy='mechanism_first', uncertainties=[bound_need['question']])
                request = {'research_intent':need_intent}
        revision = int(inputs["revision"])
        parent_sha = str(inputs["parent_plan_sha256"])
        gap_sha = str(inputs["evidence_gap_sha256"])
        revision_source_sha = str(inputs["revision_source_sha256"])
        prior_failure_sha = str(inputs["prior_model_failure_sha256"])
        if (revision == 1) != (parent_sha == ZERO_SHA256):
            raise ArtifactValidationError("Query revision and parent differ before model invocation.")
        if revision == 1 and (gap_sha != ZERO_SHA256 or revision_source_sha != ZERO_SHA256):
            raise ArtifactValidationError("Initial query plan cannot bind a revision source.")
        if revision > 1 and ((gap_sha == ZERO_SHA256) == (revision_source_sha == ZERO_SHA256)):
            raise ArtifactValidationError("A query revision must bind exactly one revision source before model invocation.")
        parent = (
            None
            if parent_sha == ZERO_SHA256
            else validate_literature_query_plan_v2(self.workspace.read_json(parent_sha))
        )
        gap = None if gap_sha == ZERO_SHA256 else self.workspace.read_json(gap_sha)
        if gap is not None:
            from .research_evidence_contracts import validate_evidence_gap
            validate_evidence_gap(gap)
        if parent is not None and (parent['scope_sha256'] != scope_sha or revision != parent['revision'] + 1):
            raise ArtifactValidationError("Query revision does not follow its scope and parent.")
        revision_source = (
            None
            if revision_source_sha == ZERO_SHA256
            else self.workspace.read_json(revision_source_sha)
        )
        prior_model_failure = (
            None
            if prior_failure_sha == ZERO_SHA256
            else validate_research_model_failure(
                self.workspace.read_json(prior_failure_sha)
            )
        )
        if (
            prior_model_failure is not None
            and prior_model_failure["capability_id"] != QUERY_PLAN_CAPABILITY
        ):
            raise ArtifactValidationError(
                "Prior model failure belongs to another capability."
            )
        if prior_model_failure is not None:
            validate_research_model_call(
                self.workspace.read_json(
                    str(prior_model_failure["model_call_sha256"])
                )
            )
        if revision_source is not None:
            if revision_source.get('schema_version') == REQUEST_SCHEMA:
                validate_discovery_request(revision_source)
                if request != revision_source:
                    raise ArtifactValidationError('Query revision differs from its selected Policy request.')
            elif revision_source.get('schema_version') == 'edara.research-artifact-collection/v1':
                revision_source = validate_research_artifact_collection(revision_source)
                if revision_source['collection_kind'] != 'fulltext_receipts':
                    raise ArtifactValidationError('Query revision source is not a full-text failure collection.')
                receipts = [validate_fulltext_receipt(self.workspace.read_json(item))
                            for item in revision_source['items']]
                if not receipts or all(item['status'] == 'acquired' for item in receipts):
                    raise ArtifactValidationError('Query revision source contains no full-text failure.')
                revision_source = {'schema_version':'edara.fulltext-revision-context/v1',
                                   'receipts':receipts}
            else:
                validate_candidate_review_v2(revision_source)
        if (revision_source is not None and revision_source.get('schema_version') not in {
                REQUEST_SCHEMA, 'edara.fulltext-revision-context/v1'} and not revision_source["revision_requests"]):
            raise ArtifactValidationError(
                "Query revision source contains no screening request."
            )
        queries, receipt, usage = self.proposer.plan_queries(
            scope=scope,
            revision=revision,
            parent_plan=parent,
            evidence_gap=gap,
            revision_source=revision_source,
            prior_model_failure=prior_model_failure,
            **({'research_intent': request['research_intent']} if request is not None else {}),
        )
        built_queries = [build_literature_query(**dict(item)) for item in queries]
        old_text: set[str] = set()
        if parent is not None:
            cursor = parent
            visited: set[str] = set()
            while cursor is not None:
                cursor_hash = hashlib.sha256(canonical_json_bytes(cursor)).hexdigest()
                if cursor_hash in visited:
                    raise ArtifactValidationError(
                        "Query plan ancestry contains a cycle."
                    )
                visited.add(cursor_hash)
                old_text.update(
                    " ".join(str(item["text"]).casefold().split())
                    for item in cursor["queries"]
                )
                ancestor_sha = cursor["parent_plan_sha256"]
                cursor = (
                    None
                    if ancestor_sha is None
                    else validate_literature_query_plan_v2(
                        self.workspace.read_json(str(ancestor_sha))
                    )
                )
        unique_queries = []
        for item in built_queries:
            normalized = " ".join(str(item["text"]).casefold().split())
            if normalized not in old_text:
                unique_queries.append(item)
                old_text.add(normalized)
        deduplicated = len(unique_queries) != len(built_queries)
        built_queries = unique_queries
        if not built_queries:
            # No new plan is published. Keep the prior plan and the model receipt
            # as diagnostic references; research assessment rejects this attempt.
            artifacts = [parent_sha]
            if receipt is not None:
                artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
            availability = getattr(self.proposer, "available_providers", None)
            no_provider = callable(availability) and not tuple(availability())
            return self._complete(
                call,
                reason="inconclusive_provider" if no_provider else "query_plan_no_new_queries",
                outcome="inconclusive",
                outputs={"query_count": 0, "query_plan_sha256": parent_sha},
                artifacts=artifacts, usage=usage,
            )
        plan = validate_generated(getattr(self.proposer, "model", None), build_literature_query_plan_v2,
            scope_sha256=scope_sha,
            revision=revision,
            parent_plan_sha256=None if parent is None else parent_sha,
            evidence_gap_sha256=None if gap is None else gap_sha,
            revision_source_sha256=(
                None if revision_source is None else revision_source_sha
            ),
            queries=built_queries,
            max_queries=8,
            date_boundary="published through task execution date",
            inclusion=list(scope["include"]),
            exclusion=list(scope["exclude"]),
        )
        plan_ref = self.workspace.write_json(plan)
        artifacts = [str(plan_ref["sha256"])]
        if receipt is not None:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        return self._complete(
            call,
            reason="literature_query_plan_deduplicated" if deduplicated else "literature_query_plan_created",
            outputs={
                "query_count": len(built_queries),
                "query_plan_sha256": plan_ref["sha256"],
            },
            artifacts=artifacts,
            usage=usage,
        )


def _paper_from_provider_row(
    row: Mapping[str, object], *, provider: str, query_id: str
) -> dict[str, object]:
    expected = {
        "abstract",
        "access_locations",
        "arxiv_id",
        "authors",
        "doi",
        "openalex_id",
        "provider_id",
        "title",
        "year",
    }
    if set(row) != expected or row["provider_id"] in {None, ""}:
        raise ArtifactValidationError("Search provider row fields are invalid.")
    return build_paper_candidate_v2(
        doi=row["doi"],
        arxiv_id=row["arxiv_id"],
        openalex_id=row["openalex_id"],
        title=row["title"],
        authors=list(row["authors"]),
        year=row["year"],
        abstract=row["abstract"],
        retrieval_origins=[
            {
                "provider": provider,
                "provider_id": row["provider_id"],
                "query_ids": [query_id],
                "ordinal": 1,
            }
        ],
        access_locations=list(row["access_locations"]),
        identity_verified=True,
        merge_basis="provider_identifier" if str(row["abstract"]).strip() else "metadata_only",
    )


def _supplement_candidate_ids(candidates: Sequence[Mapping[str, object]]) -> list[str]:
    """Return unique identities for the append-only supplement state.

    Provider rows remain unchanged in the search receipt so identity merge can
    retain provenance.  The supplement state is an identity set and therefore
    must not repeat a paper returned by multiple providers.
    """
    return sorted({str(item["candidate_id"]) for item in candidates})


class LiteratureSearchV2Skill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, search_port: ProviderSearchPort
    ) -> None:
        super().__init__(workspace)
        self.search_port = search_port
        self._spec = build_skill_spec(
            skill_id="skill.research.literature-search-v2",
            skill_version="v2",
            capability_id=SEARCH_CAPABILITY,
            input_schema={"query_index": "integer", "query_plan_sha256": "sha256"},
            output_schema={
                "candidate_count": "integer",
                "search_receipt_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "network"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "permission_denied",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=QUERY_PLAN_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        plan_sha = str(call["inputs"]["query_plan_sha256"])
        plan = validate_literature_query_plan_v2(self.workspace.read_json(plan_sha))
        index = int(call["inputs"]["query_index"])
        if not 0 <= index < len(plan["queries"]):
            raise ArtifactValidationError("Literature search query index is invalid.")
        query = plan["queries"][index]
        from .retrieval_ladder import citation_expansion_queries, query_variants, should_expand

        attempts = []
        candidates = []
        injected = False
        network_requests = 0
        for provider in query["providers"]:
            availability = getattr(self.search_port, "is_provider_available", None)
            if callable(availability) and not availability(str(provider)):
                request_sha = hashlib.sha256(canonical_json_bytes(
                    {"provider": provider, "queries": [], "purpose": query["purpose"],
                     "reason": "provider_quarantined"}
                )).hexdigest()
                attempts.append({
                    "provider": provider,
                    "status": "unavailable",
                    "result_count": 0,
                    "failure_class": "resource_unavailable",
                    "reason_code": "provider_quarantined",
                    "request_sha256": request_sha,
                })
                continue
            variants = query_variants(query)
            provider_rows: list[Mapping[str, object]] = []
            last_error: SearchAPIError | None = None
            used_variants = []
            for variant_index, variant in enumerate(variants):
                used_variants.append(str(variant["text"]))
                variant_query = dict(query)
                variant_query["text"] = variant["text"]
                network_requests += 1
                try:
                    rows = list(self.search_port.search(str(provider), variant_query))
                    provider_rows.extend(rows)
                    if rows or not should_expand(
                        result_count=len(rows), attempt_index=variant_index, max_variants=len(variants)
                    ):
                        break
                except SearchAPIError as error:
                    last_error = error
                    category = str(getattr(error, "category", str(error)))
                    injected = injected or category == "provider_unavailable_validation_fault"
                    # A provider failure is not a zero-result signal; move to the
                    # next provider and preserve the failure class in the receipt.
                    break
            if last_error is None and provider_rows and str(query["purpose"]) == "citation_expansion":
                expand = getattr(self.search_port, "expand_citations", None)
                if callable(expand):
                    seeds = [_paper_from_provider_row(row, provider=str(provider), query_id=str(query["query_id"]))
                             for row in provider_rows]
                    for citation_query in citation_expansion_queries(seeds, limit=1):
                        network_requests += 1
                        try:
                            provider_rows.extend(expand(str(provider), citation_query))
                        except SearchAPIError as error:
                            last_error = error
            unique_rows: list[Mapping[str, object]] = []
            seen_rows: set[tuple[str, str, str]] = set()
            for row in provider_rows:
                key = (str(row.get("doi") or "").casefold(),
                       str(row.get("arxiv_id") or "").casefold(),
                       re.sub(r"[^a-z0-9]", "", str(row.get("title") or "").casefold()))
                if key in seen_rows:
                    continue
                seen_rows.add(key)
                unique_rows.append(row)
            provider_candidates = [
                _paper_from_provider_row(row, provider=str(provider), query_id=str(query["query_id"]))
                for row in unique_rows
            ]
            candidates.extend(provider_candidates)
            request_sha = hashlib.sha256(canonical_json_bytes(
                {"provider": provider, "queries": used_variants, "purpose": query["purpose"]}
            )).hexdigest()
            if last_error is not None:
                category = str(getattr(last_error, "category", str(last_error)))
                attempts.append({
                    "provider": provider,
                    "status": "completed" if unique_rows else "unavailable",
                    "result_count": len(unique_rows),
                    "failure_class": None if unique_rows else "resource_unavailable",
                    "reason_code": "query_ladder_partial" if unique_rows else (
                        category if re.fullmatch(r"[a-z][a-z0-9._:-]{0,159}", category)
                        else "provider_unavailable"
                    ),
                    "request_sha256": request_sha,
                })
            else:
                attempts.append({
                    "provider": provider,
                    "status": "completed" if unique_rows else "zero_results",
                    "result_count": len(unique_rows),
                    "failure_class": None,
                    "reason_code": "query_ladder_completed" if unique_rows else "query_ladder_exhausted",
                    "request_sha256": request_sha,
                })
        receipt = build_literature_search_receipt_v2(
            query_plan_sha256=plan_sha,
            query_id=query["query_id"],
            query_text=query["text"],
            provider_attempts=attempts,
            validation_injected=injected,
            candidates=candidates,
        )
        receipt_ref = self.workspace.write_json(receipt)
        availability_artifacts = []
        snapshot = getattr(self.search_port, "availability_snapshot", None)
        if callable(snapshot):
            snapshot_value = snapshot(query["providers"])
            if snapshot_value is not None:
                availability_artifacts = record_decision(
                    self.workspace,
                    snapshot=snapshot_value,
                    plan_sha=plan_sha,
                    receipt=receipt,
                )
        supplement_artifacts: list[str] = []
        evidence_gap_sha = plan.get("evidence_gap_sha256")
        if evidence_gap_sha is not None:
            gap = validate_evidence_gap(self.workspace.read_json(str(evidence_gap_sha)))
            usage_scope = "evidence" if str(query["purpose"]) == "evidence_support" else "triage"
            request_purpose = str(query["purpose"])
            if request_purpose not in {"query_refinement", "candidate_discovery", "evidence_support", "citation_expansion"}:
                request_purpose = "evidence_support" if usage_scope == "evidence" else "candidate_discovery"
            from .task_state import read_task_root
            request = build_literature_retrieval_request_v2(
                gap_id=str(gap["gap_id"]),
                parent_state_sha256=str(evidence_gap_sha),
                parent_task_id=str(read_task_root(self.workspace.store.view())["task_id"]),
                direction_id=plan["query_plan_id"],
                target_artifact_kind="evidence_gap",
                target_artifact_sha256=str(evidence_gap_sha),
                evidence_gap_sha256=str(evidence_gap_sha),
                source_state_ref=call["source_state_ref"],
                purpose=request_purpose,
                usage_scope=usage_scope,
                required_evidence_level="source_bound" if usage_scope == "evidence" else "metadata",
                allowed_providers=list(query["providers"]),
                query_revision=int(plan["revision"]),
                max_attempts=2,
                max_citation_hops=1,
            )
            request_ref = self.workspace.write_json(request)
            unavailable = any(item["status"] == "unavailable" for item in attempts)
            status = "candidates_found" if candidates else (
                "inconclusive_provider" if unavailable else "no_seed_found"
            )
            state = build_supplement_retrieval_state_v2(
                gap_id=str(gap["gap_id"]),
                request_sha256=str(request_ref["sha256"]),
                source_state_ref=call["source_state_ref"],
                status=status,
                # A query may receive the same paper from more than one
                # provider.  Keep every provider row in the receipt for
                # identity merge, but bind each supplement state to a unique
                # candidate identity as required by its contract.
                candidate_ids=_supplement_candidate_ids(candidates),
                # Screening and shortlist verification decide which candidates
                # may carry evidence responsibility; discovery never promotes
                # a metadata hit by itself.
                evidence_candidate_ids=[],
                failure_class=("provider_unavailable" if status == "inconclusive_provider" else "no_seed_found" if status == "no_seed_found" else None),
            )
            state_ref = self.workspace.write_json(state)
            supplement_artifacts.extend([str(request_ref["sha256"]), str(state_ref["sha256"])])
        return self._complete(
            call,
            reason="literature_provider_attempts_recorded",
            outputs={
                "candidate_count": len(candidates),
                "search_receipt_sha256": receipt_ref["sha256"],
            },
            artifacts=[str(receipt_ref["sha256"]), *availability_artifacts, *supplement_artifacts],
            outcome="inconclusive" if not candidates else "not_assessed",
            usage=self._usage(network_requests=network_requests),
        )


def _title_key(candidate: Mapping[str, object]) -> tuple[str, str, int]:
    title = re.sub(r"[^a-z0-9]", "", str(candidate["title"]).casefold())
    author = re.sub(r"[^a-z0-9]", "", str(candidate["authors"][0]).casefold())
    return title, author, int(candidate["year"])


def _shares_identity(
    left: Mapping[str, object], right: Mapping[str, object]
) -> tuple[bool, str]:
    for name in ("doi", "arxiv_id", "openalex_id"):
        if left[name] is not None and left[name] == right[name]:
            return True, name
    if _title_key(left) == _title_key(right):
        return True, "title_author_year"
    return False, ""


def match_local_pdf_location(
    candidate_value: Mapping[str, object],
    catalog: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Resolve one run-mounted PDF without exposing or guessing host paths."""

    candidate = validate_paper_candidate_v2(candidate_value)
    exact: list[Mapping[str, object]] = []
    strong: list[Mapping[str, object]] = []
    for item in catalog:
        if not isinstance(item, Mapping) or set(item) != {
            "arxiv_id",
            "authors",
            "doi",
            "license",
            "locator",
            "title",
            "version",
            "year",
        }:
            raise ArtifactValidationError("Local PDF catalog fields are invalid.")
        locator = item["locator"]
        if (
            not isinstance(locator, str)
            or not locator.startswith("local-pdf/")
            or "\\" in locator
            or ".." in PurePosixPath(locator).parts
        ):
            raise ArtifactValidationError("Local PDF catalog locator is unsafe.")
        if (
            not isinstance(item["title"], str)
            or not item["title"].strip()
            or not isinstance(item["authors"], list)
            or not item["authors"]
            or not all(
                isinstance(author, str) and author.strip() for author in item["authors"]
            )
            or isinstance(item["year"], bool)
            or not isinstance(item["year"], int)
            or any(
                item[name] is not None and not isinstance(item[name], str)
                for name in ("arxiv_id", "doi", "license", "version")
            )
        ):
            raise ArtifactValidationError("Local PDF catalog identity is invalid.")
        identifiers_match = any(
            candidate[name] is not None
            and item[name] is not None
            and str(candidate[name]).casefold() == str(item[name]).casefold()
            for name in ("doi", "arxiv_id")
        )
        if identifiers_match:
            exact.append(item)
            continue
        if _title_key(candidate) == _title_key(
            {
                "title": item["title"],
                "authors": item["authors"],
                "year": item["year"],
            }
        ):
            strong.append(item)
    matches = exact or strong
    if not matches:
        return None
    if len(matches) != 1:
        raise ArtifactValidationError("Local PDF identity is ambiguous.")
    match = matches[0]
    return {
        "provider": "local",
        "location_type": "local_pdf",
        "locator": str(match["locator"]),
        "version": match["version"],
        "license": match["license"],
    }


def merge_paper_candidates(
    candidates: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    groups: list[list[dict[str, object]]] = []
    for candidate_value in candidates:
        candidate = validate_paper_candidate_v2(candidate_value)
        matching = [
            group
            for group in groups
            if any(_shares_identity(candidate, member)[0] for member in group)
        ]
        exact = [group for group in matching if any(
            _shares_identity(candidate, member)[1] in {'doi', 'arxiv_id', 'openalex_id'}
            for member in group)]
        if exact:
            matching = exact
        else:
            # Equal titles can describe distinct publication/database records.
            # Weak metadata must not join incompatible stable identities.
            def compatible(members):
                return all(len({m[name] for m in members if m[name] is not None}) <= 1
                           for name in ('doi', 'arxiv_id', 'openalex_id'))
            matching = [group for group in matching if compatible([*group, candidate])]
            if not compatible([candidate, *(m for group in matching for m in group)]):
                matching = []
        if len(matching) > 1:
            destination = matching[0]
            for extra in matching[1:]:
                destination.extend(extra)
                groups.remove(extra)
            destination.append(candidate)
        elif matching:
            matching[0].append(candidate)
        else:
            groups.append([candidate])
    merged = []
    for group in groups:
        identifiers: dict[str, set[str]] = {
            name: set() for name in ("doi", "arxiv_id", "openalex_id")
        }
        for member in group:
            for name in identifiers:
                if member[name] is not None:
                    identifiers[name].add(str(member[name]))
        if any(len(values) > 1 for values in identifiers.values()):
            raise ArtifactValidationError(
                "Candidate merge has conflicting stable identities."
            )
        origins, locations = [], []
        query_ids: dict[tuple[str, str], set[str]] = {}
        for member in group:
            for origin in member["retrieval_origins"]:
                key = (str(origin["provider"]), str(origin["provider_id"]))
                query_ids.setdefault(key, set()).update(
                    str(item) for item in origin["query_ids"]
                )
            for location in member["access_locations"]:
                if location not in locations:
                    locations.append(dict(location))
        for ordinal, ((provider, provider_id), queries) in enumerate(
            query_ids.items(), 1
        ):
            origins.append(
                {
                    "provider": provider,
                    "provider_id": provider_id,
                    "query_ids": sorted(queries),
                    "ordinal": ordinal,
                }
            )
        primary = group[0]
        merged.append(
            build_paper_candidate_v2(
                doi=next(iter(identifiers["doi"]), None),
                arxiv_id=next(iter(identifiers["arxiv_id"]), None),
                openalex_id=next(iter(identifiers["openalex_id"]), None),
                title=primary["title"],
                authors=primary["authors"],
                year=primary["year"],
                abstract=max((str(item["abstract"]) for item in group), key=len),
                retrieval_origins=origins,
                access_locations=locations,
                identity_verified=True,
                merge_basis=("metadata_only" if not any(str(item["abstract"]).strip() for item in group) else (
                    "provider_identifier"
                    if any(
                        _shares_identity(group[0], item)[1]
                        in {"doi", "arxiv_id", "openalex_id"}
                        for item in group[1:]
                    )
                    else (
                        "title_author_year" if len(group) > 1 else "provider_identifier"
                    )
                )),
            )
        )
    return sorted(merged, key=lambda item: str(item["candidate_id"]))


class IdentityMergeV2Skill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.research.identity-merge-v3",
            skill_version="v3",
            capability_id=IDENTITY_MERGE_CAPABILITY,
            input_schema={"sources_sha256": "sha256_list"},
            output_schema={
                "candidate_count": "integer",
                "candidate_set_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="none",
            failure_classes=["harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        source_hashes = call['inputs']['sources_sha256']
        candidates = []
        for digest in source_hashes:
            artifact = self.workspace.read_json(digest)
            schema = artifact.get("schema_version")
            if schema == "edara.literature-search-receipt/v2":
                source = validate_literature_search_receipt_v2(artifact)
            elif schema == "edara.paper-candidate-set/v2":
                source = validate_paper_candidate_set_v2(artifact)
            else:
                raise ArtifactValidationError(
                    "Identity merge source must be a search receipt or candidate set."
                )
            candidates.extend(source["candidates"])
        merged = merge_paper_candidates(candidates)
        if self.workspace.local_pdf_catalog:
            with_local = []
            for candidate in merged:
                location = match_local_pdf_location(
                    candidate, self.workspace.local_pdf_catalog
                )
                locations = [dict(item) for item in candidate["access_locations"]]
                if location is not None and location not in locations:
                    locations.append(location)
                with_local.append(
                    build_paper_candidate_v2(
                        doi=candidate["doi"],
                        arxiv_id=candidate["arxiv_id"],
                        openalex_id=candidate["openalex_id"],
                        title=candidate["title"],
                        authors=candidate["authors"],
                        year=candidate["year"],
                        abstract=candidate["abstract"],
                        retrieval_origins=candidate["retrieval_origins"],
                        access_locations=locations,
                        identity_verified=True,
                        merge_basis=candidate["merge_basis"],
                    )
                )
            merged = with_local
        if not merged:
            raise ArtifactValidationError(
                "Candidate merge cannot publish an empty set."
            )
        artifact = build_paper_candidate_set_v2(
            source_receipt_sha256=source_hashes,
            candidates=merged,
        )
        reference = self.workspace.write_json(artifact)
        return self._complete(
            call,
            reason="provider_identities_merged",
            outputs={
                "candidate_count": len(merged),
                "candidate_set_sha256": reference["sha256"],
            },
            artifacts=[str(reference["sha256"])],
        )


class LiteratureScreenV2Skill(_EvidenceSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        *,
        reviewer: DiscoveryReviewerPort,
        reviewer_identity: Mapping[str, object],
    ) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.reviewer_identity = dict(reviewer_identity)
        self._spec = build_skill_spec(
            skill_id="skill.research.screen-v2",
            skill_version="v2",
            capability_id=SCREEN_CAPABILITY,
            input_schema={"candidate_set_sha256": "sha256", "scope_sha256": "sha256"},
            output_schema={
                "accepted_count": "integer",
                "revision_count": "integer",
                "review_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=[
                "budget_exhausted",
                "gate_rejected",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=QUERY_PLAN_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        set_sha, scope_sha = str(call["inputs"]["candidate_set_sha256"]), str(
            call["inputs"]["scope_sha256"]
        )
        candidate_set = validate_paper_candidate_set_v2(
            self.workspace.read_json(set_sha)
        )
        scope = validate_research_scope(self.workspace.read_json(scope_sha))
        query_context, seen, pending = {}, set(), list(candidate_set['source_receipt_sha256'])
        while pending:
            digest = pending.pop()
            if digest in seen:
                continue
            seen.add(digest)
            source = self.workspace.read_json(digest)
            if source.get('schema_version') == 'edara.paper-candidate-set/v2':
                pending.extend(validate_paper_candidate_set_v2(source)['source_receipt_sha256'])
            else:
                source = validate_literature_search_receipt_v2(source)
                plan = validate_literature_query_plan_v2(self.workspace.read_json(source['query_plan_sha256']))
                query = next(q for q in plan['queries'] if q['query_id'] == source['query_id'])
                query_context[query['query_id']] = {k: query[k] for k in ('query_id', 'text', 'purpose', 'coverage_targets')}
        review, receipt, usage = self.reviewer.review(
            scope=scope, candidate_set=candidate_set, query_context=list(query_context.values())
        )
        review = validate_candidate_review_v2(review)
        if (
            review["candidate_set_sha256"] != set_sha
            or review["reviewer_identity"] != self.reviewer_identity
        ):
            raise ArtifactValidationError(
                "Candidate review changes its set or reviewer identity."
            )
        if {item["candidate_id"] for item in review["items"]} != {
            item["candidate_id"] for item in candidate_set["candidates"]
        }:
            raise ArtifactValidationError(
                "Candidate review does not cover the exact candidate set."
            )
        reference = self.workspace.write_json(review)
        artifacts = [str(reference["sha256"])]
        if receipt is not None:
            receipts = receipt if isinstance(receipt, (list, tuple)) else [receipt]
            for item in receipts:
                if item is not None:
                    artifacts.append(str(self.workspace.write_json(item)["sha256"]))
        accepted = sum(item["verdict"] == "accepted" for item in review["items"])
        from .supplement_lifecycle import advance_for_call
        supplement_artifacts = advance_for_call(
                self.workspace, call,
                status="screened",
                candidate_ids=sorted(str(item["candidate_id"]) for item in candidate_set["candidates"]),
            )

        return self._complete(
            call,
            reason="candidate_screening_completed",
            outputs={
                "accepted_count": accepted,
                "revision_count": len(review["revision_requests"]),
                "review_sha256": reference["sha256"],
            },
            artifacts=artifacts + supplement_artifacts,
            outcome="negative" if review["revision_requests"] else "positive",
            usage=usage,
        )


class ShortlistVerifyV2Skill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.research.reading-selection",
            skill_version="v1",
            capability_id=SHORTLIST_VERIFY_CAPABILITY,
            input_schema={
                "candidate_set_sha256": "sha256",
                "parent_shortlist_sha256": "sha256",
                "query_plan_sha256": "sha256",
                "review_sha256": "sha256",
                "revision": "integer",
            },
            output_schema={"accepted_count": "integer", "readable_count": "integer", "shortlist_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=QUERY_PLAN_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        set_sha, review_sha = str(inputs["candidate_set_sha256"]), str(
            inputs["review_sha256"]
        )
        candidate_set = validate_paper_candidate_set_v2(
            self.workspace.read_json(set_sha)
        )
        review = validate_candidate_review_v2(self.workspace.read_json(review_sha))
        from .reading_selection import build_reading_selection, reading_ids
        if {item['candidate_id'] for item in review['items']} != {item['candidate_id'] for item in candidate_set['candidates']}:
            raise ArtifactValidationError('Reading review must cover its exact candidate set.')
        shortlist = build_reading_selection(source_state_ref=call['source_state_ref'],
            candidate_set_sha256=set_sha, review_sha256=review_sha,
            query_plan_sha256=str(inputs['query_plan_sha256']), review=review)
        if not reading_ids(shortlist):
            raise ArtifactValidationError('Reading selection has no individually qualified source.')
        reference = self.workspace.write_json(shortlist)
        from .supplement_lifecycle import advance_for_call
        accepted_ids = [str(item["candidate_id"]) for item in shortlist["items"]
                        if item["verdict"] == "accepted"]
        supplement_artifacts = advance_for_call(
                self.workspace, call,
                status="evidence_pending",
                evidence_candidate_ids=accepted_ids,
            )

        return self._complete(
            call,
            reason="literature_shortlist_verified",
            outputs={
                "accepted_count": sum(i["verdict"] == "accepted" for i in shortlist["items"]),
                "readable_count": len(reading_ids(shortlist)),
                "shortlist_sha256": reference["sha256"],
            },
            artifacts=[str(reference["sha256"])] + supplement_artifacts,
            outcome="positive",
        )


class FullTextAcquisitionPort(Protocol):
    def fetch(
        self,
        *,
        candidate: Mapping[str, object],
        route: Mapping[str, object],
        max_bytes: int,
    ) -> Mapping[str, object]: ...


class DocumentParserPort(Protocol):
    def parse(self, pdf_path: Path) -> Mapping[str, object]: ...


class AtomProposerPort(Protocol):
    def plan_atoms(
        self,
        *,
        scope: Mapping[str, object],
        shortlist: Mapping[str, object],
        parsed_papers: Sequence[Mapping[str, object]],
        selections: Sequence[Mapping[str, object]],
        evidence_gap: Mapping[str, object] | None,
        remaining_budget: Mapping[str, int],
    ) -> tuple[
        Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]
    ]: ...

    def extract_atoms(
        self,
        *,
        candidate: Mapping[str, object],
        roles: Sequence[str],
        chunks: Sequence[Mapping[str, object]],
        max_atoms: int,
        previous_atoms: Sequence[Mapping[str, object]] = (),
    ) -> list[ListBatch]: ...


class AtomReviewerPort(Protocol):
    def review_atoms(
        self, atom_set: Mapping[str, object]
    ) -> list[ListBatch]: ...


from .account_queue import heavy_work


class DoclingDocumentParser:
    """Pinned local Python-SDK parser; it never accepts a URL or shell command."""

    def __init__(self, process_root=None):
        self.process_root=process_root

    @heavy_work
    def parse(self, pdf_path: Path) -> Mapping[str, object]:
        from edara.stage1_docling import DoclingConfig
        from edara.pdf_process import parse_isolated_pdf

        result = parse_isolated_pdf(
            pdf_path,
            DoclingConfig(max_chars=750_000),
            process_root=self.process_root,
        )
        return {
            "document_text": result.text,
            "error_code": result.error,
            "page_count": None,
            "parser": "docling",
            "parser_version": result.parser_version or "unknown",
            "status": "parsed" if result.usable else result.status,
        }


def _origin_first_routes(candidate: Mapping[str, object]) -> list[dict[str, object]]:
    provider_order = [str(item["provider"]) for item in candidate["retrieval_origins"]]
    order = {provider: index for index, provider in enumerate(provider_order)}
    return sorted(
        (dict(item) for item in candidate["access_locations"]),
        key=lambda item: (
            order.get(str(item["provider"]), len(order)),
            str(item["location_type"]),
            str(item["locator"]),
        ),
    )


def _atomization_request(workspace, call):
    from .atomization_planning import validate_atomization_request
    sha = call['inputs']['atomization_request_sha256']
    return None if sha == ZERO_SHA256 else validate_atomization_request(workspace.read_json(sha))


def _source_refs(request, kind, primary):
    if request is not None and 'source_materials' in request:
        refs = request['source_materials'][kind]
        if primary not in refs:
            raise ArtifactValidationError('Skill input is outside its selected source materials.')
        return refs
    return [primary]


def _collection_items(workspace, refs, kind):
    result = set()
    for ref in refs:
        collection = validate_research_artifact_collection(workspace.read_json(ref))
        if collection['collection_kind'] != kind:
            raise ArtifactValidationError('Selected collection has another material kind.')
        result.update(collection['items'])
    return sorted(result)


class FullTextAcquireSkill(_EvidenceSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        acquisition: FullTextAcquisitionPort,
        *,
        max_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        super().__init__(workspace)
        self.acquisition = acquisition
        self.max_bytes = max_bytes
        self._spec = build_skill_spec(
            skill_id="skill.research.fulltext-acquire",
            skill_version="v2",
            capability_id=FULLTEXT_ACQUIRE_CAPABILITY,
            input_schema={"atomization_request_sha256": "sha256",
                "candidate_set_sha256": "sha256",
                "prior_fulltext_index_sha256": "sha256",
                "shortlist_sha256": "sha256",
            },
            output_schema={
                "acquired_count": "integer",
                "fulltext_index_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "network"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "permission_denied",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=SEARCH_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        request = _atomization_request(self.workspace, call)
        set_sha, shortlist_sha = str(call["inputs"]["candidate_set_sha256"]), str(
            call["inputs"]["shortlist_sha256"]
        )
        prior_index_sha = str(call["inputs"]["prior_fulltext_index_sha256"])
        candidate_set = validate_paper_candidate_set_v2(
            self.workspace.read_json(set_sha)
        )
        from .reading_selection import read_selection, reading_ids

        shortlist = read_selection(self.workspace, shortlist_sha)
        if shortlist["candidate_set_sha256"] != set_sha:
            raise ArtifactValidationError(
                "Full-text shortlist differs from its candidate set."
            )
        reading_refs = _source_refs(request, 'reading', shortlist_sha)
        from .reading_selection import selected_reading_candidates
        selected_bindings = selected_reading_candidates(self.workspace, request)
        candidates, source_by_candidate = {}, {}
        for reading_sha in reading_refs:
            selection = read_selection(self.workspace, reading_sha)
            selected_set = validate_paper_candidate_set_v2(self.workspace.read_json(selection['candidate_set_sha256']))
            for candidate in selected_set['candidates']:
                key = candidate['candidate_id']
                if key in reading_ids(selection) and (selected_bindings is None or key in selected_bindings.get(reading_sha, set())):
                    candidates[key] = candidate
                    source_by_candidate.setdefault(key, reading_sha)
        prior_by_candidate: dict[str, str] = {}
        if prior_index_sha != ZERO_SHA256:
            prior = validate_research_artifact_collection(
                self.workspace.read_json(prior_index_sha)
            )
            if prior["collection_kind"] != "fulltext_receipts":
                raise ArtifactValidationError(
                    "Prior full-text index has the wrong kind."
                )
            for reference in prior["items"]:
                prior_receipt = validate_fulltext_receipt(
                    self.workspace.read_json(str(reference))
                )
                if prior_receipt["status"] == "acquired":
                    prior_by_candidate[str(prior_receipt["candidate_id"])] = str(
                        reference
                    )
        receipt_refs, artifact_hashes = [], []
        acquired_candidate_ids: set[str] = set()
        attempted_candidate_ids: set[str] = set()
        acquired_count = 0
        network_requests = 0
        selected_ids = sorted(candidates) if request is None else request['material_ids']
        if not selected_ids or not set(selected_ids) <= set(candidates):
            raise ArtifactValidationError('Selected full texts must belong to the independently reviewed shortlist.')
        for candidate_id in selected_ids:
            candidate = candidates.get(str(candidate_id))
            if candidate is None:
                raise ArtifactValidationError(
                    "Full-text shortlist contains an unknown candidate."
                )
            if str(candidate_id) in prior_by_candidate:
                reference = prior_by_candidate[str(candidate_id)]
                receipt_refs.append(reference)
                artifact_hashes.append(reference)
                acquired_count += 1
                acquired_candidate_ids.add(str(candidate_id))
                attempted_candidate_ids.add(str(candidate_id))
                continue
            routes = _origin_first_routes(candidate)
            plan = build_fulltext_acquisition_plan(
                shortlist_sha256=source_by_candidate[candidate_id],
                candidate_id=candidate_id,
                routes=routes,
                max_bytes=self.max_bytes,
            )
            plan_ref = self.workspace.write_json(plan)
            artifact_hashes.append(str(plan_ref["sha256"]))
            attempts, selected, pdf_ref = [], None, None
            selected_license = None
            for route_index, route in enumerate(routes):
                attempted_candidate_ids.add(str(candidate_id))
                if route["location_type"] != "local_pdf":
                    network_requests += 1
                try:
                    response = self.acquisition.fetch(
                        candidate=candidate, route=route, max_bytes=self.max_bytes
                    )
                    if set(response) != {
                        "data",
                        "license",
                        "media_type",
                    } or not isinstance(response["data"], bytes):
                        raise ArtifactValidationError(
                            "Full-text acquisition response is invalid."
                        )
                    data = response["data"]
                    if (
                        not data.startswith(b"%PDF-")
                        or len(data) > self.max_bytes
                        or response["media_type"] != "application/pdf"
                    ):
                        raise ArtifactValidationError(
                            "Full-text acquisition did not return a bounded PDF."
                        )
                    pdf_ref = self.workspace.write_bytes(data, suffix="pdf")
                    attempts.append(
                        {
                            "route": route,
                            "status": "acquired",
                            "failure_class": None,
                            "reason_code": "pdf_acquired",
                            "diagnostic": None,
                        }
                    )
                    selected = route_index
                    selected_license = (
                        response["license"]
                        if response["license"] is not None
                        else route["license"]
                    )
                    acquired_count += 1
                    acquired_candidate_ids.add(str(candidate_id))
                    artifact_hashes.append(str(pdf_ref["sha256"]))
                    break
                except StateStoreError:
                    raise
                except (SearchAPIError, OSError) as error:
                    category = str(getattr(error, "category", "resource_unavailable"))
                    attempts.append(
                        {
                            "route": route,
                            "status": "unavailable",
                            "failure_class": "resource_unavailable",
                            "reason_code": (
                                category
                                if re.fullmatch(r"[a-z][a-z0-9._:-]{0,159}", category)
                                else "fulltext_route_unavailable"
                            ),
                            "diagnostic": {
                                "phase": str(getattr(error, "phase", None) or "unknown"),
                                "http_status": getattr(error, "http_status", None),
                                "retry_after": getattr(error, "retry_after", None),
                            },
                        }
                    )
            status = (
                "acquired"
                if pdf_ref is not None
                else "unavailable" if routes else "identity_unresolved"
            )
            receipt = build_fulltext_receipt_v2(
                plan_sha256=plan_ref["sha256"],
                candidate_id=candidate_id,
                status=status,
                attempts=attempts,
                selected_route_index=selected,
                pdf_sha256=None if pdf_ref is None else pdf_ref["sha256"],
                size_bytes=0 if pdf_ref is None else pdf_ref["size_bytes"],
                media_type=None if pdf_ref is None else "application/pdf",
                license=selected_license if pdf_ref is not None else None,
            )
            receipt_ref = self.workspace.write_json(receipt)
            receipt_refs.append(str(receipt_ref["sha256"]))
            artifact_hashes.append(str(receipt_ref["sha256"]))
        collection = build_research_artifact_collection(
            collection_kind="fulltext_receipts",
            source_sha256=shortlist_sha,
            items=receipt_refs,
        )
        index_ref = self.workspace.write_json(collection)
        artifact_hashes.append(str(index_ref["sha256"]))
        from .supplement_lifecycle import advance_for_call
        supplement_artifacts = advance_for_call(
            self.workspace, call, acquired_candidate_ids=acquired_candidate_ids,
            attempted_candidate_ids=attempted_candidate_ids)

        artifact_hashes.extend(supplement_artifacts)
        return self._complete(
            call,
            reason="fulltext_routes_exhausted_or_acquired",
            outputs={
                "acquired_count": acquired_count,
                "fulltext_index_sha256": index_ref["sha256"],
            },
            artifacts=artifact_hashes,
            outcome="positive" if acquired_count else "inconclusive",
            usage=self._usage(network_requests=network_requests),
        )


def _chunks_from_text(text: str, *, document_sha256: str) -> list[dict[str, object]]:
    chunks = []
    section = "document"
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("#"):
            section = stripped.lstrip("#").strip() or section
        if stripped and not stripped.startswith("#"):
            start = offset + len(line) - len(line.lstrip())
            fragment = stripped
            for local_start in range(0, len(fragment), 3500):
                chunk_text = fragment[local_start : local_start + 3500]
                chunks.append(
                    build_source_chunk(
                        document_text_sha256=document_sha256,
                        section=section,
                        page=None,
                        char_start=start + local_start,
                        text=chunk_text,
                    )
                )
        offset += len(line)
    if not chunks and text.strip():
        start = text.index(text.strip())
        chunks.append(
            build_source_chunk(
                document_text_sha256=document_sha256,
                section="document",
                page=None,
                char_start=start,
                text=text.strip()[:3500],
            )
        )
    return chunks


class PdfParseSkill(_EvidenceSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        parser: DocumentParserPort | None = None,
    ) -> None:
        super().__init__(workspace)
        self.parser = parser or DoclingDocumentParser()
        self._spec = build_skill_spec(
            skill_id="skill.research.pdf-parse",
            skill_version="v1",
            capability_id=PDF_PARSE_CAPABILITY,
            input_schema={
                "fulltext_index_sha256": "sha256",
                "prior_parsed_index_sha256": "sha256",
            },
            output_schema={"parsed_count": "integer", "parsed_index_sha256": "sha256", "parser_config_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="none",
            failure_classes=[
                "environment_failure",
                "harness_failure",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=FULLTEXT_ACQUIRE_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        from edara.pdf_process import parser_config_fingerprint

        call = self._call(invocation)
        source_sha = str(call["inputs"]["fulltext_index_sha256"])
        prior_index_sha = str(call["inputs"]["prior_parsed_index_sha256"])
        collection = validate_research_artifact_collection(
            self.workspace.read_json(source_sha)
        )
        if collection["collection_kind"] != "fulltext_receipts":
            raise ArtifactValidationError("PDF parse requires full-text receipts.")
        prior_by_candidate: dict[str, str] = {}
        if prior_index_sha != ZERO_SHA256:
            prior = validate_research_artifact_collection(
                self.workspace.read_json(prior_index_sha)
            )
            if prior["collection_kind"] != "parsed_papers":
                raise ArtifactValidationError("Prior parsed index has the wrong kind.")
            for reference in prior["items"]:
                prior_parsed = validate_parsed_paper(
                    self.workspace.read_json(str(reference))
                )
                if prior_parsed["status"] == "parsed":
                    prior_by_candidate[str(prior_parsed["candidate_id"])] = str(
                        reference
                    )
        parsed_refs, artifact_hashes, parsed_count = [], [], 0
        for receipt_sha in collection["items"]:
            receipt = validate_fulltext_receipt(
                self.workspace.read_json(str(receipt_sha))
            )
            if receipt["status"] != "acquired":
                continue
            if str(receipt["candidate_id"]) in prior_by_candidate:
                reference = prior_by_candidate[str(receipt["candidate_id"])]
                parsed_refs.append(reference)
                artifact_hashes.append(reference)
                parsed_count += 1
                continue
            pdf_sha = str(receipt["pdf_sha256"])
            response = dict(
                self.parser.parse(self.workspace.byte_path(pdf_sha, suffix="pdf"))
            )
            if set(response) != {
                "document_text",
                "error_code",
                "page_count",
                "parser",
                "parser_version",
                "status",
            }:
                raise ArtifactValidationError("Document parser response is invalid.")
            parsed_status = response["status"]
            if (
                parsed_status == "parsed"
                and isinstance(response["document_text"], str)
                and response["document_text"].strip()
            ):
                text = response["document_text"]
                text_ref = self.workspace.write_bytes(
                    text.encode("utf-8"), suffix="txt"
                )
                chunks = _chunks_from_text(
                    text, document_sha256=str(text_ref["sha256"])
                )
                index = build_source_chunk_index(
                    candidate_id=receipt["candidate_id"],
                    pdf_sha256=pdf_sha,
                    document_text_sha256=text_ref["sha256"],
                    chunks=chunks,
                )
                index_ref = self.workspace.write_json(index)
                parsed = build_parsed_paper(
                    candidate_id=receipt["candidate_id"],
                    pdf_sha256=pdf_sha,
                    parser=response["parser"],
                    parser_version=response["parser_version"],
                    status="parsed",
                    document_text_sha256=text_ref["sha256"],
                    chunk_index_sha256=index_ref["sha256"],
                    page_count=response["page_count"],
                    section_count=len({item["section"] for item in chunks}),
                    error_code=None,
                )
                artifact_hashes.extend(
                    [str(text_ref["sha256"]), str(index_ref["sha256"])]
                )
                parsed_count += 1
            else:
                parsed = build_parsed_paper(
                    candidate_id=receipt["candidate_id"],
                    pdf_sha256=pdf_sha,
                    parser=str(response["parser"]),
                    parser_version=str(response["parser_version"]),
                    status=(
                        "failed" if parsed_status != "unavailable" else "unavailable"
                    ),
                    document_text_sha256=None,
                    chunk_index_sha256=None,
                    page_count=response["page_count"],
                    section_count=0,
                    error_code=str(response["error_code"] or "parse_failed"),
                )
            parsed_ref = self.workspace.write_json(parsed)
            parsed_refs.append(str(parsed_ref["sha256"]))
            artifact_hashes.append(str(parsed_ref["sha256"]))
        if not parsed_refs:
            raise ArtifactValidationError(
                "No acquired full text was available to parse."
            )
        index = build_research_artifact_collection(
            collection_kind="parsed_papers", source_sha256=source_sha, items=parsed_refs
        )
        index_ref = self.workspace.write_json(index)
        artifact_hashes.append(str(index_ref["sha256"]))
        return self._complete(
            call,
            reason="pdf_parse_attempts_recorded",
            outputs={
                "parsed_count": parsed_count,
                "parsed_index_sha256": index_ref["sha256"],
                "parser_config_sha256": parser_config_fingerprint(),
            },
            artifacts=artifact_hashes,
            outcome="positive" if parsed_count else "inconclusive",
        )


def _rank_chunks(
    chunks: Sequence[Mapping[str, object]], query: str, *, limit: int = 6
) -> list[str]:
    tokens = {
        token for token in re.findall(r"[a-z0-9]+", query.casefold()) if len(token) > 3
    }
    scored = []
    for chunk in chunks:
        text_tokens = set(re.findall(r"[a-z0-9]+", str(chunk["text"]).casefold()))
        scored.append((len(tokens & text_tokens), str(chunk["chunk_id"])))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [chunk_id for _, chunk_id in scored[:limit]]


class PassageRankSkill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace, selector=None) -> None:
        super().__init__(workspace)
        self.selector = selector
        self._spec = build_skill_spec(
            skill_id="skill.research.passage-rank",
            skill_version="v3" if selector is not None else "v2",
            capability_id=PASSAGE_RANK_CAPABILITY,
            input_schema={"atomization_request_sha256": "sha256",
                "evidence_gap_sha256": "sha256",
                "parsed_index_sha256": "sha256",
                "scope_sha256": "sha256",
            },
            output_schema={
                "selection_count": "integer",
                "selection_index_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls", "network"] if selector is not None else ["filesystem_read", "filesystem_write"],
            evidence_requirement="none",
            failure_classes=["harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=PDF_PARSE_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        request = _atomization_request(self.workspace, call)
        if self.selector is not None and (request is None or not request["material_ids"]):
            from .passage_decisions import execute_selection
            return execute_selection(self, call)
        parsed_index_sha = str(call["inputs"]["parsed_index_sha256"])
        parsed_items = _collection_items(self.workspace, _source_refs(request, 'parsed', parsed_index_sha), 'parsed_papers')
        scope = validate_research_scope(
            self.workspace.read_json(str(call["inputs"]["scope_sha256"]))
        )
        gap_sha = str(call["inputs"]["evidence_gap_sha256"])
        gap = None if gap_sha == ZERO_SHA256 else self.workspace.read_json(gap_sha)
        query = " ".join(
            [
                str(scope["topic"]),
                str(scope["intent"]),
                "" if gap is None else str(gap.get("description", "")),
            ]
        ).strip()
        if request is not None:
            intent = request['research_intent']
            query = ' '.join([intent['question'], *intent['evidence_goals'], *intent['priorities']])
        selections, artifacts = [], []
        consumed_sections = set()
        for parsed_sha in parsed_items:
            parsed = validate_parsed_paper(self.workspace.read_json(str(parsed_sha)))
            if parsed["status"] != "parsed":
                continue
            chunk_sha = str(parsed["chunk_index_sha256"])
            chunks = validate_source_chunk_index(self.workspace.read_json(chunk_sha))
            if request is not None and request['material_ids']:
                from .atomization_planning import section_id
                selected = []
                for chunk in chunks['chunks']:
                    sid = section_id(chunk_sha, chunk['section'])
                    if sid in request['material_ids']:
                        consumed_sections.add(sid)
                        selected.append(chunk['chunk_id'])
                if not selected:
                    continue
            else:
                selected = _rank_chunks(chunks['chunks'], query)
            selection = build_passage_selection(
                chunk_index_sha256=chunk_sha,
                evidence_gap_sha256=None if gap is None else gap_sha,
                query=query,
                selected_chunk_ids=selected,
            )
            selection_ref = self.workspace.write_json(selection)
            selections.append(str(selection_ref["sha256"]))
            artifacts.append(str(selection_ref["sha256"]))
        if request is not None and set(request['material_ids']) != consumed_sections:
            raise ArtifactValidationError('Selected section is outside the bound parsed sources.')
        if not selections:
            raise ArtifactValidationError("Passage ranking found no parsed paper.")
        index = build_research_artifact_collection(
            collection_kind="passage_selections",
            source_sha256=parsed_index_sha,
            items=selections,
        )
        index_ref = self.workspace.write_json(index)
        artifacts.append(str(index_ref["sha256"]))
        return self._complete(
            call,
            reason="question_bound_passages_ranked",
            outputs={
                "selection_count": len(selections),
                "selection_index_sha256": index_ref["sha256"],
            },
            artifacts=artifacts,
        )


class AtomPlanSkill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: AtomProposerPort
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self._spec = build_skill_spec(
            skill_id="skill.research.atom-plan",
            skill_version="v2",
            capability_id=ATOM_PLAN_CAPABILITY,
            input_schema={"atomization_request_sha256": "sha256",
                "evidence_gap_sha256": "sha256",
                "parsed_index_sha256": "sha256",
                "remaining_cost_microusd": "integer",
                "remaining_model_calls": "integer",
                "remaining_tokens": "integer",
                "scope_sha256": "sha256",
                "selection_index_sha256": "sha256",
                "shortlist_sha256": "sha256",
            },
            output_schema={"assignment_count": "integer", "atom_plan_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=PASSAGE_RANK_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        request = _atomization_request(self.workspace, call)
        inputs = call["inputs"]
        scope = validate_research_scope(
            self.workspace.read_json(str(inputs["scope_sha256"]))
        )
        from .reading_selection import read_selection

        shortlist = read_selection(self.workspace, str(inputs["shortlist_sha256"]))
        reading_refs = _source_refs(request, 'reading', str(inputs['shortlist_sha256']))
        readings = [read_selection(self.workspace, sha) for sha in reading_refs]
        parsed_items = _collection_items(self.workspace, _source_refs(request, 'parsed', str(inputs['parsed_index_sha256'])), 'parsed_papers')
        selection_items = _collection_items(self.workspace, _source_refs(request, 'selections', str(inputs['selection_index_sha256'])), 'passage_selections')
        parsed = [
            validate_parsed_paper(self.workspace.read_json(str(item)))
            for item in parsed_items
        ]
        selections = [
            validate_passage_selection(self.workspace.read_json(str(item)))
            for item in selection_items
        ]
        gap_sha = str(inputs["evidence_gap_sha256"])
        gap = None if gap_sha == ZERO_SHA256 else self.workspace.read_json(gap_sha)
        budget = {
            "cost_microusd": int(inputs["remaining_cost_microusd"]),
            "model_calls": None if inputs["remaining_model_calls"] == -1 else int(inputs["remaining_model_calls"]),
            "tokens": None if inputs["remaining_tokens"] == -1 else int(inputs["remaining_tokens"]),
        }
        plan_schema = ('edara.atom-extraction-plan/v4' if budget['tokens'] is None
                       or budget['model_calls'] is None else 'edara.atom-extraction-plan/v3')
        candidates = {}
        for sha in reading_refs:
            candidates.update(_candidate_map(self.workspace, sha))
        overview = []
        for selection in selections:
            index = validate_source_chunk_index(self.workspace.read_json(selection['chunk_index_sha256']))
            candidate_id = next(p['candidate_id'] for p in parsed if p.get('chunk_index_sha256') == selection['chunk_index_sha256'])
            candidate = candidates[candidate_id]
            overview.append(dict(candidate_id=candidate_id, title=candidate['title'], abstract=candidate['abstract'],
                passages=[dict(chunk_id=c['chunk_id'], section=c['section'], preview=c['text'][:600], preview_only=True)
                          for c in index['chunks'] if c['chunk_id'] in selection['selected_chunk_ids']]))
        from .reading_selection import existing_atom_summaries
        scope = {**scope, 'planning_materials':overview,
                 'existing_atoms':existing_atom_summaries(self.workspace, request)}
        assignments, receipt, usage = self.proposer.plan_atoms(
            scope=scope if request is None else {**scope, 'research_intent': request['research_intent']},
            shortlist={"reading_selections": readings},
            parsed_papers=parsed,
            selections=selections,
            evidence_gap=gap,
            remaining_budget=budget,
        )
        seen_tasks = set()
        def validate_assignment(assignment):
            if (not isinstance(assignment, Mapping) or set(assignment) != {
                    'candidate_id','passage_selection_sha256','roles','max_atoms','reason'}
                    or not isinstance(assignment['roles'], list)):
                raise ArtifactValidationError("Assignment requires candidate_id, passage_selection_sha256, roles list, max_atoms and reason.")
            candidate_id = str(assignment.get("candidate_id", ""))
            selection_sha = assignment.get('passage_selection_sha256')
            if selection_sha not in selection_items:
                raise ArtifactValidationError('Atom plan used an unselected passage selection.')
            selected_passages = selections[selection_items.index(selection_sha)]
            matches = [sha for sha,paper in zip(parsed_items, parsed, strict=True)
                       if paper['candidate_id'] == candidate_id and paper.get('chunk_index_sha256') == selected_passages['chunk_index_sha256']]
            parsed_sha = matches[0] if len(matches) == 1 else None
            if parsed_sha is None:
                raise ArtifactValidationError(
                    "Atom plan assignment lacks a parsed candidate."
                )
            from .research_evidence_contracts import atom_assignment_key
            # A singleton contract check gives precise item feedback, including
            # malformed roles/quotas, before any cross-item duplicate check.
            single = build_atom_extraction_plan(schema_version=plan_schema,
                reading_selections_sha256=reading_refs, scope_sha256=inputs['scope_sha256'],
                shortlist_sha256=inputs['shortlist_sha256'], evidence_gap_sha256=None if gap is None else gap_sha,
                remaining_budget=budget, assignments=[{**dict(assignment), 'parsed_paper_sha256':parsed_sha}])
            item = single['assignments'][0]
            key = atom_assignment_key(item)
            if key in seen_tasks:
                raise ArtifactValidationError('Duplicate source/passage/role task: select different passages or roles; reason and quota alone do not create a new task.')
            seen_tasks.add(key)
            return item
        from .output_feedback import validate_items
        normalized_assignments = validate_items(getattr(self.proposer, 'model', None),
            'assignments', assignments, validate_assignment)
        plan = validate_generated(getattr(self.proposer, "model", None), build_atom_extraction_plan,
            schema_version=plan_schema, reading_selections_sha256=reading_refs,
            scope_sha256=inputs["scope_sha256"],
            shortlist_sha256=inputs["shortlist_sha256"],
            evidence_gap_sha256=None if gap is None else gap_sha,
            remaining_budget=budget,
            assignments=normalized_assignments,
        )
        plan_ref = self.workspace.write_json(plan)
        artifacts = [str(plan_ref["sha256"])]
        if receipt is not None:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        return self._complete(
            call,
            reason="dynamic_atom_plan_created",
            outputs={
                "assignment_count": len(plan["assignments"]),
                "atom_plan_sha256": plan_ref["sha256"],
            },
            artifacts=artifacts,
            usage=usage,
        )


def _candidate_map(
    workspace: ResearchWorkspace, shortlist_sha: str
) -> dict[str, Mapping[str, object]]:
    from .reading_selection import read_selection

    shortlist = read_selection(workspace, shortlist_sha)
    candidate_set = validate_paper_candidate_set_v2(
        workspace.read_json(str(shortlist["candidate_set_sha256"]))
    )
    from .reading_selection import reading_ids
    return {str(item["candidate_id"]): item for item in candidate_set["candidates"] if item["candidate_id"] in reading_ids(shortlist)}


def _technical_atom_payload(
    proposal: Mapping[str, object],
    *,
    candidate: Mapping[str, object],
    chunk: Mapping[str, object],
    ordinal: int,
    document_sha256: str,
) -> dict[str, object]:
    required = {
        "atom_role",
        "category",
        "condition",
        "cross_domain_hooks",
        "design_rationale",
        "detail_spec",
        "evidence_need",
        "evidence_priority",
        "expected_effect",
        "extraction_confidence",
        "limitation_notes",
        "mechanism",
        "priority_rationale",
        "proposal_priority",
        "source_clause",
        "technical_keyword",
        "topic_relevance",
        "transfer_value",
    }
    if set(proposal) != required:
        raise ArtifactValidationError("Atom proposer fields are invalid.")
    clause = proposal["source_clause"]
    if (
        not isinstance(clause, str)
        or clause != clause.strip()
        or clause not in chunk["text"]
    ):
        raise ArtifactValidationError(
            "Atom proposer clause is not an exact selected passage span."
        )
    quote = str(chunk["text"])
    quote_start = int(chunk["char_start"])
    clause_start = quote_start + quote.index(clause)
    from edara.stage1_atoms import (
        source_clause_occurrence_key,
        source_quote_occurrence_key,
    )

    quote_id = f"Q{ordinal:03d}"
    return {
        **dict(proposal),
        "principle_tags": ["Source Grounding"],
        "source_paper": {
            "arxiv_id": str(candidate["arxiv_id"] or ""),
            "title": str(candidate["title"]),
        },
        "source_quote": quote,
        "source_quote_id": quote_id,
        "source_quote_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
        "source_quote_occurrence_key": source_quote_occurrence_key(
            document_sha256, quote_start, quote_start + len(quote), quote
        ),
        "source_text_sha256": document_sha256,
        "source_char_start": quote_start,
        "source_char_end": quote_start + len(quote),
        "source_clause": clause,
        "source_clause_id": f"{quote_id}-C01",
        "source_clause_sha256": hashlib.sha256(clause.encode("utf-8")).hexdigest(),
        "source_clause_occurrence_key": source_clause_occurrence_key(
            document_sha256, clause_start, clause_start + len(clause), clause
        ),
        "source_clause_start": clause_start,
        "source_clause_end": clause_start + len(clause),
    }


class AtomExtractSkill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: AtomProposerPort
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self._spec = build_skill_spec(
            skill_id="skill.research.atom-extract",
            skill_version="v1",
            capability_id=ATOM_EXTRACT_CAPABILITY,
            input_schema={"atom_plan_sha256": "sha256"},
            output_schema={"atom_count": "integer", "atom_set_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=ATOM_PLAN_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        plan_sha = str(call["inputs"]["atom_plan_sha256"])
        plan = validate_atom_extraction_plan(self.workspace.read_json(plan_sha))
        candidates = {}
        for reading in plan.get("reading_selections_sha256", [plan["shortlist_sha256"]]):
            candidates.update(_candidate_map(self.workspace, reading))
        from .research_evidence_contracts import atom_assignment_id, validate_atom_assignment_bindings
        atom_records, artifact_hashes = [], []
        assignment_atoms = {atom_assignment_id(a):[] for a in plan['assignments']}
        seen_atom_ids = set()
        total_usage = self._usage()
        ordinal = 1
        for assignment in plan["assignments"]:
            if assignment["max_atoms"] == 0:
                continue
            candidate = candidates.get(str(assignment["candidate_id"]))
            if candidate is None:
                raise ArtifactValidationError(
                    "Atom plan contains an unknown candidate."
                )
            selection = validate_passage_selection(
                self.workspace.read_json(str(assignment["passage_selection_sha256"]))
            )
            chunk_index = validate_source_chunk_index(
                self.workspace.read_json(str(selection["chunk_index_sha256"]))
            )
            parsed_sha = str(assignment["parsed_paper_sha256"])
            parsed = validate_parsed_paper(self.workspace.read_json(parsed_sha))
            if (
                parsed["candidate_id"] != candidate["candidate_id"]
                or parsed["chunk_index_sha256"] != selection["chunk_index_sha256"]
            ):
                raise ArtifactValidationError(
                    "Atom plan parsed paper and selected passages differ."
                )
            chunk_map = {str(item["chunk_id"]): item for item in chunk_index["chunks"]}
            chunks = [
                chunk_map[item]
                for item in selection["selected_chunk_ids"]
                if item in chunk_map
            ]
            def build_candidate(indexed):
                index, proposal_value = indexed
                if (
                    not isinstance(proposal_value, Mapping)
                    or "chunk_id" not in proposal_value
                ):
                    raise ArtifactValidationError(
                        "Atom proposer output lacks a selected chunk identity."
                    )
                chunk_id = str(proposal_value["chunk_id"])
                if proposal_value.get('atom_role') not in assignment['roles']:
                    raise ArtifactValidationError('Atom role is outside this selected extraction assignment.')
                if (
                    chunk_id not in chunk_map
                    or chunk_id not in {str(chunk['chunk_id']) for chunk in batch_chunks}
                ):
                    raise ArtifactValidationError(
                        "Atom proposer used an unselected source chunk."
                    )
                proposal = {
                    key: value
                    for key, value in proposal_value.items()
                    if key != "chunk_id"
                }
                technical = _technical_atom_payload(
                    proposal,
                    candidate=candidate,
                    chunk=chunk_map[chunk_id],
                    ordinal=ordinal+index,
                    document_sha256=str(chunk_index["document_text_sha256"]),
                )
                record = build_atom_record(
                        candidate_id=str(candidate["candidate_id"]),
                        parsed_paper_sha256=parsed_sha,
                        chunk_id=chunk_id,
                        technical_atom={**technical, "schema_version":"edara.technical-atom/v5"},
                    )
                if record["atom_id"] in seen_atom_ids:
                    raise ArtifactValidationError(
                        "Atom duplicates a source clause already extracted by an "
                        "earlier assignment; choose a different exact source clause."
                    )
                seen_atom_ids.add(record["atom_id"])
                return record
            partition = getattr(self.proposer, 'atom_batches', None)
            arguments = dict(candidate=candidate, roles=assignment['roles'], chunks=chunks,
                             max_atoms=int(assignment['max_atoms']), previous_atoms=[
                dict(chunk_id=record['chunk_id'], **{key: record['technical_atom'][key]
                     for key in ('condition', 'mechanism', 'expected_effect')})
                for record in atom_records if record['candidate_id'] == candidate['candidate_id']
                and record['parsed_paper_sha256'] == parsed_sha])
            batches = partition(**arguments) if partition is not None else [(chunks, arguments['max_atoms'])]
            if ([chunk for group, _ in batches for chunk in group] != chunks
                    or any(type(limit) is not int or limit <= 0 for _, limit in batches)
                    or sum(limit for _, limit in batches) != arguments['max_atoms']):
                raise ArtifactValidationError('Atom batches changed selected sources or the total extraction limit.')
            for batch_chunks, batch_limit in batches:
                responses = self.proposer.extract_atoms(
                    **dict(arguments, chunks=batch_chunks, max_atoms=batch_limit))
                proposals = [row for response in responses for row in response.rows]
                if len(proposals) > batch_limit:
                    from .output_feedback import ModelOutputError
                    raise ModelOutputError('Atom proposer exceeded the selected batch limit; reduce this output batch.')
                from .output_feedback import validate_items
                model = getattr(self.proposer, 'model', None)
                for response in responses:
                    raw = response.raw
                    records = validate_items(model, 'atoms', list(enumerate(response.rows)), build_candidate,
                        raw_rows=raw['atoms'] if isinstance(raw,dict) and 'atoms' in raw else response.rows,
                        candidate_source_call_id=response.call_id)
                    atom_records.extend(records)
                    assignment_atoms[atom_assignment_id(assignment)].extend(r['atom_id'] for r in records)
                    ordinal += len(records)
                    if response.receipt is not None:
                        artifact_hashes.append(str(self.workspace.write_json(response.receipt)['sha256']))
                    for name in total_usage:
                        total_usage[name] += int(response.usage[name]) - (1 if name == 'executor_calls' else 0)
        atom_set = build_technical_atom_set(
            schema_version="edara.technical-atom-set/v3", extraction_plan_sha256=plan_sha, atoms=atom_records,
            assignment_atoms=assignment_atoms,
        )
        validate_atom_assignment_bindings(atom_set, plan, self.workspace.read_json)
        atom_ref = self.workspace.write_json(atom_set)
        artifact_hashes.append(str(atom_ref["sha256"]))
        return self._complete(
            call,
            reason="source_bound_atoms_extracted" if atom_records else "no_source_bound_atoms",
            outputs={
                "atom_count": len(atom_records),
                "atom_set_sha256": atom_ref["sha256"],
            },
            artifacts=artifact_hashes,
            outcome="positive",
            usage=total_usage,
        )


class AtomReviewSkill(_EvidenceSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        reviewer: AtomReviewerPort,
        reviewer_identity: Mapping[str, object],
    ) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.reviewer_identity = dict(reviewer_identity)
        self._spec = build_skill_spec(
            skill_id="skill.research.atom-review",
            skill_version="v1",
            capability_id=ATOM_REVIEW_CAPABILITY,
            input_schema={"atom_set_sha256": "sha256"},
            output_schema={"accepted_count": "integer", "atom_review_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=[
                "budget_exhausted",
                "gate_rejected",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=ATOM_EXTRACT_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        atom_set_sha = str(call["inputs"]["atom_set_sha256"])
        atom_set = validate_technical_atom_set(self.workspace.read_json(atom_set_sha))
        from .research_list import collect
        items, receipts, usage = collect(self.reviewer.review_atoms(atom_set))
        if {
            str(item.get("atom_id")) for item in items if isinstance(item, Mapping)
        } != {str(item["atom_id"]) for item in atom_set["atoms"]}:
            raise ArtifactValidationError(
                "Atom review does not cover the exact atom set."
            )
        review = validate_generated(getattr(self.reviewer, "model", None), build_atom_review,
            atom_set_sha256=atom_set_sha,
            reviewer_identity=self.reviewer_identity,
            items=list(items),
            status=(
                "accepted"
                if any(item["verdict"] == "accepted" for item in items)
                else "revision_required"
            ),
        )
        review_ref = self.workspace.write_json(review)
        artifacts = [str(review_ref["sha256"])]
        for receipt in receipts:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        accepted = sum(item["verdict"] == "accepted" for item in review["items"])
        from .supplement_lifecycle import advance_for_call
        supplement_artifacts = advance_for_call(
                self.workspace, call,
                status="evidence_pending",
                candidate_ids=sorted({str(item["candidate_id"]) for item in atom_set["atoms"]}),
            )

        return self._complete(
            call,
            reason="technical_atoms_independently_reviewed",
            outputs={
                "accepted_count": accepted,
                "atom_review_sha256": review_ref["sha256"],
            },
            artifacts=artifacts + supplement_artifacts,
            outcome="positive" if accepted else "negative",
            usage=usage,
        )


class AtomFocusSkill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.research.atom-focus",
            skill_version="v2",
            capability_id=ATOM_FOCUS_CAPABILITY,
            input_schema={"atomization_request_sha256": "sha256","atom_review_sha256": "sha256", "atom_set_sha256": "sha256"},
            output_schema={"core_count": "integer", "focus_portfolio_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure"],
            idempotency="content_hash",
            compensation_action=ATOM_REVIEW_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        request = _atomization_request(self.workspace, call)
        atom_set_sha, review_sha = str(call["inputs"]["atom_set_sha256"]), str(
            call["inputs"]["atom_review_sha256"]
        )
        atom_set = validate_technical_atom_set(self.workspace.read_json(atom_set_sha))
        review = validate_atom_review(self.workspace.read_json(review_sha))
        if review["atom_set_sha256"] != atom_set_sha:
            raise ArtifactValidationError("Atom focus inputs differ.")
        accepted = {
            str(item["atom_id"])
            for item in review["items"]
            if item["verdict"] == "accepted"
        }
        roles = {
            str(item["atom_id"]): str(item["technical_atom"]["atom_role"])
            for item in atom_set["atoms"]
        }
        core = sorted(
            item
            for item in accepted
            if roles[item]
            in {"core_mechanism", "boundary_constraint", "evaluation_protocol"}
        )
        supporting = sorted(
            item
            for item in accepted
            if roles[item] in {"supporting_component", "training_strategy"}
        )
        if request is not None:
            selected = request['material_ids']
            if not selected or not set(selected) <= set(core):
                raise ArtifactValidationError('Selected focus must consist of independently accepted eligible atoms.')
            core = sorted(selected)
        context = sorted(accepted - set(core) - set(supporting))
        portfolio = build_atom_focus_portfolio(
            atom_set_sha256=atom_set_sha,
            review_sha256=review_sha,
            core=core,
            supporting=supporting,
            context=context,
        )
        portfolio_ref = self.workspace.write_json(portfolio)
        return self._complete(
            call,
            reason="technical_atom_focus_created",
            outputs={
                "core_count": len(core),
                "focus_portfolio_sha256": portfolio_ref["sha256"],
            },
            artifacts=[str(portfolio_ref["sha256"])],
            outcome="positive",
        )


@dataclass(frozen=True)
class FullTextAtomizationCapabilityPack:
    workspace: ResearchWorkspace
    acquisition: FullTextAcquisitionPort
    atom_proposer: AtomProposerPort
    atom_reviewer: AtomReviewerPort
    reviewer_identity: Mapping[str, object]
    parser: DocumentParserPort | None = None

    def skills(self) -> tuple[SkillPort, ...]:
        return (
            FullTextAcquireSkill(self.workspace, self.acquisition),
            PdfParseSkill(self.workspace, self.parser),
            PassageRankSkill(self.workspace),
            AtomPlanSkill(self.workspace, self.atom_proposer),
            AtomExtractSkill(self.workspace, self.atom_proposer),
            AtomReviewSkill(self.workspace, self.atom_reviewer, self.reviewer_identity),
            AtomFocusSkill(self.workspace),
        )


class EvidenceProposerPort(Protocol):
    def plan_evidence(
        self,
        *,
        focus_portfolio: Mapping[str, object],
        atom_set: Mapping[str, object],
    ) -> tuple[
        Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]
    ]: ...

    def extract_statements(
        self,
        *,
        evidence_plan: Mapping[str, object],
        atom_set: Mapping[str, object],
        parsed_papers: Sequence[Mapping[str, object]],
        chunk_indexes: Sequence[Mapping[str, object]],
        evidence_gap: Mapping[str, object] | None = None,
    ) -> list[ListBatch]: ...


class EvidenceReviewerPort(Protocol):
    def review_relations(
        self,
        *,
        evidence_plan: Mapping[str, object],
        atom_set: Mapping[str, object],
        statements: Sequence[Mapping[str, object]],
    ) -> list[ListBatch]: ...


class EvidenceQueryPlanSkill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: EvidenceProposerPort
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self._spec = build_skill_spec(
            skill_id="skill.research.evidence-query-plan",
            skill_version="v1",
            capability_id=EVIDENCE_QUERY_CAPABILITY,
            input_schema={
                "atom_set_sha256": "sha256",
                "focus_portfolio_sha256": "sha256",
            },
            output_schema={"evidence_plan_sha256": "sha256", "need_count": "integer"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=ATOM_FOCUS_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        atom_set_sha = str(call["inputs"]["atom_set_sha256"])
        focus_sha = str(call["inputs"]["focus_portfolio_sha256"])
        atom_set = validate_technical_atom_set(self.workspace.read_json(atom_set_sha))
        focus = self.workspace.read_json(focus_sha)
        from .research_evidence_contracts import validate_atom_focus_portfolio

        focus = validate_atom_focus_portfolio(focus)
        if focus["atom_set_sha256"] != atom_set_sha:
            raise ArtifactValidationError("Evidence plan inputs differ.")
        needs, receipt, usage = self.proposer.plan_evidence(
            focus_portfolio=focus, atom_set=atom_set
        )
        plan = validate_generated(getattr(self.proposer, "model", None), build_evidence_query_plan,
            focus_portfolio_sha256=focus_sha, needs=list(needs)
        )
        _validate_evidence_plan_binding(plan, focus, atom_set)
        plan_ref = self.workspace.write_json(plan)
        artifacts = [str(plan_ref["sha256"])]
        if receipt is not None:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        return self._complete(
            call,
            reason="evidence_needs_planned",
            outputs={
                "evidence_plan_sha256": plan_ref["sha256"],
                "need_count": len(plan["needs"]),
            },
            artifacts=artifacts,
            usage=usage,
        )


class EvidenceStatementExtractSkill(_EvidenceSkill):
    def __init__(
        self, workspace: ResearchWorkspace, proposer: EvidenceProposerPort, *, native_gaps: bool = False
    ) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.native_gaps = native_gaps
        self._spec = build_skill_spec(
            skill_id="skill.research.evidence-statement-extract",
            skill_version="v6" if native_gaps else "v1",
            capability_id=EVIDENCE_STATEMENT_CAPABILITY,
            input_schema={
                "atom_set_sha256": "sha256",
                "evidence_plan_sha256": "sha256",
                "parsed_index_sha256": "sha256",
            } | ({"evidence_gap_sha256": "sha256", "parsed_index_sha256s": "sha256_list"} if native_gaps else {}),
            output_schema={
                "statement_count": "integer",
                "statement_index_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="none",
            failure_classes=[
                "budget_exhausted",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=PASSAGE_RANK_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        gap = None
        if self.native_gaps and inputs['evidence_gap_sha256'] != ZERO_SHA256:
            from .research_evidence_contracts import validate_evidence_gap
            gap = validate_evidence_gap(self.workspace.read_json(inputs['evidence_gap_sha256']))
        plan = validate_evidence_query_plan(
            self.workspace.read_json(str(inputs["evidence_plan_sha256"]))
        )
        atom_set = validate_technical_atom_set(
            self.workspace.read_json(str(inputs["atom_set_sha256"]))
        )
        if self.native_gaps:
            from .evidence_scope import model_evidence_scope
            try:
                plan, atom_set = model_evidence_scope(plan, atom_set, gap)
            except ArtifactValidationError:
                # Preserve an already prepared invalid binding as a failed attempt.
                # Do not broaden its scope or send a model request on recovery.
                return build_skill_result(
                    skill_spec=self._spec, invocation=call, status="failed",
                    outcome="not_assessed", failure_class="plan_error",
                    reason_code="evidence_gap_scope_invalid", outputs={},
                    output_artifact_sha256=[], usage=self._usage(),
                    created_at=str(call["created_at"]))
        source_indexes = inputs["parsed_index_sha256s"] if self.native_gaps else [inputs["parsed_index_sha256"]]
        if inputs["parsed_index_sha256"] not in source_indexes:
            raise ArtifactValidationError("Evidence primary source is outside its explicit source pool.")
        parsed_items = _collection_items(self.workspace, source_indexes, "parsed_papers")
        parsed_papers = [
            validate_parsed_paper(self.workspace.read_json(str(item)))
            for item in parsed_items
        ]
        chunk_indexes = [
            validate_source_chunk_index(
                self.workspace.read_json(str(item["chunk_index_sha256"]))
            )
            for item in parsed_papers
            if item["status"] == "parsed"
        ]
        evidence_query = " ".join(
            [str(item["search_hint"]) for item in plan["needs"]]
            + [
                " ".join(
                    [
                        str(item["technical_atom"].get("technical_keyword", "")),
                        str(item["technical_atom"].get("mechanism", "")),
                        str(item["technical_atom"].get("condition", "")),
                    ]
                )
                for item in atom_set["atoms"]
            ]
        )
        relevant_indexes = []
        if gap is not None:
            evidence_query += ' ' + gap['description']
        for index in chunk_indexes:
            selected = set(_rank_chunks(index["chunks"], evidence_query, limit=4))
            relevant_indexes.append(
                {
                    **index,
                    "chunks": [
                        item for item in index["chunks"] if item["chunk_id"] in selected
                    ],
                    "chunk_count": len(selected),
                }
            )
        # Extraction is source-local; cross-source scientific assessment belongs
        # to the subsequent relation review. Stable source order also preserves
        # each journal operation's identity when a later source is interrupted.
        proposals, receipts = [], []
        usage = self._usage()
        partition = getattr(self.proposer, 'statement_batches', None)
        batches = relevant_indexes if partition is None else partition(
            evidence_plan=plan, atom_set=atom_set, chunk_indexes=relevant_indexes, evidence_gap=gap)
        expected = [(index['candidate_id'], chunk) for index in relevant_indexes for chunk in index['chunks']]
        actual = [(index['candidate_id'], chunk) for index in batches for chunk in index['chunks']]
        if actual != expected:
            raise ArtifactValidationError('Evidence partitions must preserve every selected chunk exactly once and in order.')
        for index in batches:
            source_papers = [paper for paper in parsed_papers
                             if paper['candidate_id'] == index['candidate_id']]
            responses = self.proposer.extract_statements(
                evidence_plan=plan,
                atom_set=atom_set,
                parsed_papers=source_papers,
                chunk_indexes=[index],
                **({'evidence_gap':gap} if self.native_gaps else {}),
            )
            from .research_list import collect
            batch, batch_receipts, batch_usage = collect(responses)
            source_chunks = {chunk['chunk_id'] for chunk in index['chunks']}
            if any(not isinstance(item, Mapping)
                   or item.get('candidate_id') != index['candidate_id']
                   or item.get('chunk_id') not in source_chunks for item in batch):
                raise ArtifactValidationError('Evidence batch changed its selected source binding.')
            proposals.extend(batch)
            receipts.extend(batch_receipts)
            for name in usage:
                if name != 'executor_calls':
                    usage[name] += int(batch_usage[name])
        parsed_by_candidate = {
            str(item["candidate_id"]): (str(parsed_items[index]), item)
            for index, item in enumerate(parsed_papers)
        }
        chunks = {
            str(chunk["chunk_id"]): (index, chunk)
            for index in relevant_indexes
            for chunk in index["chunks"]
        }
        statement_refs: list[str] = []
        artifacts: list[str] = []
        for proposal in proposals:
            if not isinstance(proposal, Mapping) or set(proposal) != {
                "candidate_id",
                "char_end",
                "char_start",
                "chunk_id",
                "exact_quote",
                "qualifiers",
                "statement",
            }:
                raise ArtifactValidationError(
                    "Evidence statement proposal fields are invalid."
                )
            candidate_id = str(proposal["candidate_id"])
            chunk_id = str(proposal["chunk_id"])
            parsed_entry = parsed_by_candidate.get(candidate_id)
            chunk_entry = chunks.get(chunk_id)
            if (
                parsed_entry is None
                or chunk_entry is None
                or chunk_entry[0]["candidate_id"] != candidate_id
            ):
                raise ArtifactValidationError(
                    "Evidence statement source identity is invalid."
                )
            parsed_sha, parsed = parsed_entry
            chunk = chunk_entry[1]
            quote = str(proposal["exact_quote"])
            start = int(proposal["char_start"])
            end = int(proposal["char_end"])
            local_start = start - int(chunk["char_start"])
            local_end = end - int(chunk["char_start"])
            if (
                local_start < 0
                or local_end > len(str(chunk["text"]))
                or str(chunk["text"])[local_start:local_end] != quote
            ):
                raise ArtifactValidationError(
                    "Evidence statement quote is not an exact chunk span."
                )
            statement = build_evidence_statement(
                candidate_id=candidate_id,
                parsed_paper_sha256=parsed_sha,
                chunk_id=chunk_id,
                document_text_sha256=parsed["document_text_sha256"],
                statement=proposal["statement"],
                qualifiers=list(proposal["qualifiers"]),
                exact_quote=quote,
                quote_sha256=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                char_start=start,
                char_end=end,
            )
            reference = self.workspace.write_json(statement)
            statement_refs.append(str(reference["sha256"]))
            artifacts.append(str(reference["sha256"]))
        if not statement_refs and gap is None:
            raise ArtifactValidationError(
                "Evidence statement extraction produced no source-bound statement."
            )
        collection = build_research_artifact_collection(
            collection_kind="evidence_statements",
            source_sha256=str(inputs["evidence_plan_sha256"]),
            items=statement_refs,
            **({"schema_version": RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA} if not statement_refs else {}),
        )
        collection_ref = self.workspace.write_json(collection)
        artifacts.append(str(collection_ref["sha256"]))
        for receipt in receipts:
            artifacts.append(str(self.workspace.write_json(receipt)["sha256"]))
        return self._complete(
            call,
            reason="source_bound_evidence_statements_extracted" if statement_refs else "no_source_bound_statement_candidates",
            outputs={
                "statement_count": len(statement_refs),
                "statement_index_sha256": collection_ref["sha256"],
            },
            artifacts=artifacts,
            outcome="not_assessed" if statement_refs else "inconclusive",
            usage=usage,
        )


class EvidenceRelationReviewSkill(_EvidenceSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        reviewer: EvidenceReviewerPort,
        reviewer_identity: Mapping[str, object],
        *, native_gaps: bool = False,
    ) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.reviewer_identity = dict(reviewer_identity)
        self.native_gaps = native_gaps
        self._spec = build_skill_spec(
            skill_id="skill.research.evidence-relation-review",
            skill_version="v5" if native_gaps else "v2",
            capability_id=EVIDENCE_RELATION_CAPABILITY,
            input_schema={
                "atom_set_sha256": "sha256",
                "evidence_plan_sha256": "sha256",
                "statement_index_sha256": "sha256",
            } | ({"evidence_gap_sha256": "sha256"} if native_gaps else {}),
            output_schema={
                "accepted_count": "integer",
                "relation_index_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=[
                "budget_exhausted",
                "gate_rejected",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=EVIDENCE_STATEMENT_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        plan = validate_evidence_query_plan(
            self.workspace.read_json(str(inputs["evidence_plan_sha256"]))
        )
        atom_set = validate_technical_atom_set(
            self.workspace.read_json(str(inputs["atom_set_sha256"]))
        )
        statement_index = validate_research_artifact_collection(
            self.workspace.read_json(str(inputs["statement_index_sha256"]))
        )
        if statement_index["collection_kind"] != "evidence_statements":
            raise ArtifactValidationError(
                "Evidence relation review requires statements."
            )
        gap = None
        if self.native_gaps:
            from .evidence_scope import model_evidence_scope
            from .research_evidence_contracts import validate_evidence_gap
            if statement_index["source_sha256"] != inputs["evidence_plan_sha256"]:
                raise ArtifactValidationError("Evidence statements belong to another complete evidence plan.")
            gap_sha = inputs["evidence_gap_sha256"]
            gap = None if gap_sha == ZERO_SHA256 else validate_evidence_gap(self.workspace.read_json(gap_sha))
            plan, atom_set = model_evidence_scope(plan, atom_set, gap)
        if not statement_index["items"]:
            if (gap is None or statement_index["schema_version"] != RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA):
                raise ArtifactValidationError("Empty evidence review requires a gap-bound v2 statement collection.")
            collection = build_research_artifact_collection(
                schema_version=RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
                collection_kind="evidence_relations",
                source_sha256=str(inputs["statement_index_sha256"]), items=[],
            )
            reference = self.workspace.write_json(collection)
            return self._complete(
                call, reason="no_statement_candidates_to_review",
                outputs={"accepted_count": 0, "relation_index_sha256": reference["sha256"]},
                artifacts=[str(reference["sha256"])], outcome="inconclusive",
            )
        statements = [
            {
                **validate_evidence_statement(self.workspace.read_json(str(item))),
                "artifact_sha256": str(item),
            }
            for item in statement_index["items"]
        ]
        responses = self.reviewer.review_relations(
            evidence_plan=plan, atom_set=atom_set, statements=statements
        )
        from .research_list import collect
        _, _, usage = collect(responses)
        assessments = [(item, self.workspace.write_json(response.receipt))
                       for response in responses for item in response.rows]
        statement_hashes = set(statement_index["items"])
        atom_ids = {str(item["atom_id"]) for item in atom_set["atoms"]}
        relation_refs: list[str] = []
        artifacts = list(dict.fromkeys(str(ref['sha256']) for _, ref in assessments))
        planned_pairs = {
            (str(item["atom_id"]), str(item["need"]))
            for item in plan["needs"]
        }
        seen_pairs: set[tuple[str, str, str]] = set()
        for item, receipt_ref in assessments:
            if not isinstance(item, Mapping):
                raise ArtifactValidationError(
                    "Evidence relation assessment is invalid."
                )
            if (
                str(item.get("statement_sha256")) not in statement_hashes
                or str(item.get("target_atom_id")) not in atom_ids
            ):
                raise ArtifactValidationError(
                    "Evidence relation assessment references unknown evidence."
                )
            pair = (
                str(item.get("target_atom_id")),
                str(item.get("statement_sha256")),
                str(item.get("requested_need")),
            )
            if (pair[0], pair[2]) not in planned_pairs or pair in seen_pairs:
                raise ArtifactValidationError(
                    "Evidence relation assessment references an unplanned or repeated pair."
                )
            seen_pairs.add(pair)
            relation = build_evidence_relation(
                **dict(item),
                reviewer_identity=self.reviewer_identity,
                reviewer_receipt_sha256=receipt_ref["sha256"],
            )
            relation_ref = self.workspace.write_json(relation)
            relation_refs.append(str(relation_ref["sha256"]))
            artifacts.append(str(relation_ref["sha256"]))
        if not relation_refs:
            raise ArtifactValidationError("Evidence reviewer returned no assessment.")
        collection = build_research_artifact_collection(
            collection_kind="evidence_relations",
            source_sha256=str(inputs["statement_index_sha256"]),
            items=relation_refs,
        )
        collection_ref = self.workspace.write_json(collection)
        artifacts.append(str(collection_ref["sha256"]))
        accepted = sum(
            validate_evidence_relation(self.workspace.read_json(item))["status"]
            == "accepted"
            for item in relation_refs
        )
        from .supplement_lifecycle import advance_for_call
        supplement_artifacts = advance_for_call(
                self.workspace, call,
                status="evidence_reviewed",
            )

        return self._complete(
            call,
            reason="evidence_relations_independently_reviewed",
            outputs={
                "accepted_count": accepted,
                "relation_index_sha256": collection_ref["sha256"],
            },
            artifacts=artifacts + supplement_artifacts,
            outcome="positive" if accepted else "inconclusive",
            usage=usage,
        )


class EvidenceGraphBuildSkill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.research.evidence-graph-build",
            skill_version="v2",
            capability_id=EVIDENCE_GRAPH_CAPABILITY,
            input_schema={
                "evidence_plan_sha256": "sha256",
                "focus_portfolio_sha256": "sha256",
                "prior_evidence_graph_sha256": "sha256",
                "relation_index_sha256": "sha256",
                "statement_index_sha256": "sha256",
            },
            output_schema={
                "accepted_relation_count": "integer",
                "evidence_graph_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure"],
            idempotency="content_hash",
            compensation_action=EVIDENCE_RELATION_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        statements = validate_research_artifact_collection(
            self.workspace.read_json(str(inputs["statement_index_sha256"]))
        )
        relations = validate_research_artifact_collection(
            self.workspace.read_json(str(inputs["relation_index_sha256"]))
        )
        evidence_plan = validate_evidence_query_plan(
            self.workspace.read_json(str(inputs["evidence_plan_sha256"]))
        )
        if (
            statements["collection_kind"] != "evidence_statements"
            or relations["collection_kind"] != "evidence_relations"
            or relations["source_sha256"] != inputs["statement_index_sha256"]
        ):
            raise ArtifactValidationError("Evidence graph inputs are inconsistent.")
        accepted, insufficient = [], []
        for reference in relations["items"]:
            relation = validate_evidence_relation(
                self.workspace.read_json(str(reference))
            )
            (accepted if relation["status"] == "accepted" else insufficient).append(
                str(reference)
            )
        statement_refs = list(statements["items"])
        prior_graph_sha = str(inputs["prior_evidence_graph_sha256"])
        if prior_graph_sha != ZERO_SHA256:
            prior_graph = validate_evidence_graph(
                self.workspace.read_json(prior_graph_sha)
            )
            active_relations = getattr(self.workspace, "active_evidence_relation_sha256s", None)
            if active_relations is None:
                active_relations = set(prior_graph["accepted_relation_sha256"])
            elif callable(active_relations):
                active_relations = active_relations()
            _, prior_insufficient = _active_prior_relation_hashes(
                prior_graph, active_relations
            )
            accepted.extend(
                _prior_accepted_relation_hashes_for_pairs(
                    prior_graph,
                    {
                        (str(item["atom_id"]), str(item["need"]))
                        for item in evidence_plan["needs"]
                    },
                    self.workspace.read_json,
                )
            )
            insufficient.extend(prior_insufficient)
            statement_refs.extend(str(item) for item in prior_graph["statement_sha256"])
        accepted = sorted(set(accepted))
        insufficient = sorted(set(insufficient) - set(accepted))
        statement_refs = sorted(set(statement_refs))
        if not accepted and not insufficient:
            raise ArtifactValidationError(
                "Canonical EvidenceGraph requires a reviewed relation."
            )
        graph = build_evidence_graph(
            focus_portfolio_sha256=str(inputs["focus_portfolio_sha256"]),
            statement_sha256=statement_refs,
            accepted_relation_sha256=accepted,
            insufficient_relation_sha256=insufficient,
        )
        graph_ref = self.workspace.write_json(graph)
        return self._complete(
            call,
            reason="canonical_evidence_graph_built",
            outputs={
                "accepted_relation_count": len(accepted),
                "evidence_graph_sha256": graph_ref["sha256"],
            },
            artifacts=[str(graph_ref["sha256"])],
            outcome="positive" if accepted else "inconclusive",
        )


_RELATION_TO_NEED = {
    "bounds": "boundary_condition",
    "contradicts": "conflict_failure",
    "extends": "extension_transfer",
    "supports": "direct_validation",
}


class EvidenceCoverageInspectSkill(_EvidenceSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.research.evidence-coverage-inspect",
            skill_version="v1",
            capability_id=EVIDENCE_COVERAGE_CAPABILITY,
            input_schema={
                "evidence_graph_sha256": "sha256",
                "evidence_plan_sha256": "sha256",
            },
            output_schema={
                "complete_atom_count": "integer",
                "coverage_sha256": "sha256",
                "first_gap_sha256": "sha256",
                "open_gap_count": "integer",
            },
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=EVIDENCE_QUERY_CAPABILITY,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        graph_sha = str(call["inputs"]["evidence_graph_sha256"])
        graph = validate_evidence_graph(self.workspace.read_json(graph_sha))
        plan = validate_evidence_query_plan(
            self.workspace.read_json(str(call["inputs"]["evidence_plan_sha256"]))
        )
        accepted_by_atom: dict[str, set[str]] = {}
        accepted_needs_by_atom: dict[str, set[str]] = {}
        for reference in graph["accepted_relation_sha256"]:
            relation = validate_evidence_relation(
                self.workspace.read_json(str(reference))
            )
            accepted_by_atom.setdefault(str(relation["target_atom_id"]), set()).add(
                str(relation["relation"])
            )
            accepted_needs_by_atom.setdefault(
                str(relation["target_atom_id"]), set()
            ).add(str(relation["requested_need"]))
        required_by_atom: dict[str, set[str]] = {}
        for need in plan["needs"]:
            required_by_atom.setdefault(str(need["atom_id"]), set()).add(
                str(need["need"])
            )
        items, gaps, artifacts = [], [], []
        for atom_id in sorted(required_by_atom):
            accepted = sorted(accepted_by_atom.get(atom_id, set()))
            required = sorted(required_by_atom[atom_id])
            satisfied = set(accepted_needs_by_atom.get(atom_id, set()))
            complete = set(required).issubset(satisfied)
            items.append(
                {
                    "atom_id": atom_id,
                    "required_relations": required,
                    "accepted_relations": accepted,
                    "complete": complete,
                }
            )
            if not complete:
                missing = next(item for item in required if item not in satisfied)
                gap = build_evidence_gap(
                    atom_id=atom_id,
                    required_relation=missing,
                    description=f"Missing {missing} evidence for {atom_id}",
                    graph_sha256=graph_sha,
                    exhausted_query_ids=[],
                    status="open",
                )
                gap_ref = self.workspace.write_json(gap)
                gaps.append(str(gap_ref["sha256"]))
                artifacts.append(str(gap_ref["sha256"]))
        coverage = build_evidence_coverage(
            graph_sha256=graph_sha, items=items, open_gap_sha256=gaps
        )
        coverage_ref = self.workspace.write_json(coverage)
        artifacts.append(str(coverage_ref["sha256"]))
        from .supplement_lifecycle import advance_for_call
        supplement_artifacts = advance_for_call(
                self.workspace, call,
                status="closed" if not gaps else "evidence_reviewed",
            )

        artifacts.extend(supplement_artifacts)
        return self._complete(
            call,
            reason="evidence_coverage_inspected",
            outputs={
                "complete_atom_count": sum(bool(item["complete"]) for item in items),
                "coverage_sha256": coverage_ref["sha256"],
                "first_gap_sha256": gaps[0] if gaps else ZERO_SHA256,
                "open_gap_count": len(gaps),
            },
            artifacts=artifacts,
            outcome="positive" if not gaps else "inconclusive",
        )


@dataclass(frozen=True)
class EvidenceGraphCapabilityPack:
    workspace: ResearchWorkspace
    proposer: EvidenceProposerPort
    reviewer: EvidenceReviewerPort
    reviewer_identity: Mapping[str, object]
    native_gaps: bool = False

    def skills(self) -> tuple[SkillPort, ...]:
        return (
            EvidenceQueryPlanSkill(self.workspace, self.proposer),
            EvidenceStatementExtractSkill(self.workspace, self.proposer, native_gaps=self.native_gaps),
            EvidenceRelationReviewSkill(
                self.workspace, self.reviewer, self.reviewer_identity, native_gaps=self.native_gaps
            ),
            EvidenceGraphBuildSkill(self.workspace),
            EvidenceCoverageInspectSkill(self.workspace),
        )


@dataclass(frozen=True)
class LiteratureDiscoveryCapabilityPack:
    workspace: ResearchWorkspace
    proposer: DiscoveryProposerPort
    search_port: ProviderSearchPort
    reviewer: DiscoveryReviewerPort
    reviewer_identity: Mapping[str, object]

    def skills(self) -> tuple[SkillPort, ...]:
        return (
            TopicFrameV2Skill(self.workspace, self.proposer),
            QueryPlanV2Skill(self.workspace, self.proposer),
            LiteratureSearchV2Skill(self.workspace, self.search_port),
            IdentityMergeV2Skill(self.workspace),
            LiteratureScreenV2Skill(
                self.workspace,
                reviewer=self.reviewer,
                reviewer_identity=self.reviewer_identity,
            ),
            ShortlistVerifyV2Skill(self.workspace),
        )
