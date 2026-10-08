from __future__ import annotations

import re
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .capability_routing import CapabilityActionDraft, CapabilityCoordinatorRegistry, CapabilityReduction, CapabilityRoutingContext
from .json_objects import _parse_canonical_json
from .research_autonomy import derive_research_obligation_state
from .research_evidence_contracts import RESEARCH_MODEL_FAILURE_SCHEMA, validate_candidate_review_v2, validate_evidence_gap, validate_literature_query_plan_v2, validate_literature_search_receipt_v2, validate_research_artifact_collection
from .research_evidence_skills import ATOM_EXTRACT_CAPABILITY, ATOM_FOCUS_CAPABILITY, ATOM_PLAN_CAPABILITY, ATOM_REVIEW_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY, EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_QUERY_CAPABILITY, EVIDENCE_RELATION_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY, IDENTITY_MERGE_CAPABILITY, PASSAGE_RANK_CAPABILITY, PDF_PARSE_CAPABILITY, QUERY_PLAN_CAPABILITY, SCREEN_CAPABILITY, SEARCH_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY, TOPIC_FRAME_CAPABILITY, ZERO_SHA256, validate_research_topic_input
from .skill_contracts import canonical_sha256
from .store_v2 import ObjectRef, StateReadView
from .native_routing import NativeRoutingState
from .execution_state import read_skill_executions

DISCOVERY_CAPABILITIES = frozenset(
    {
        TOPIC_FRAME_CAPABILITY,
        QUERY_PLAN_CAPABILITY,
        SEARCH_CAPABILITY,
        IDENTITY_MERGE_CAPABILITY,
        SCREEN_CAPABILITY,
        SHORTLIST_VERIFY_CAPABILITY,
    }
)


FULLTEXT_ATOMIZATION_CAPABILITIES = frozenset(
    {
        FULLTEXT_ACQUIRE_CAPABILITY,
        PDF_PARSE_CAPABILITY,
        PASSAGE_RANK_CAPABILITY,
        ATOM_PLAN_CAPABILITY,
        ATOM_EXTRACT_CAPABILITY,
        ATOM_REVIEW_CAPABILITY,
        ATOM_FOCUS_CAPABILITY,
    }
)


EVIDENCE_GRAPH_CAPABILITIES = frozenset(
    {
        EVIDENCE_QUERY_CAPABILITY,
        EVIDENCE_STATEMENT_CAPABILITY,
        EVIDENCE_RELATION_CAPABILITY,
        EVIDENCE_GRAPH_CAPABILITY,
        EVIDENCE_COVERAGE_CAPABILITY,
    }
)


RESEARCH_CAPABILITIES = frozenset(
    DISCOVERY_CAPABILITIES
    | FULLTEXT_ATOMIZATION_CAPABILITIES
    | EVIDENCE_GRAPH_CAPABILITIES
)


RESEARCH_PRIMARY_OUTPUT = {
    TOPIC_FRAME_CAPABILITY: "scope_sha256",
    QUERY_PLAN_CAPABILITY: "query_plan_sha256",
    SEARCH_CAPABILITY: "search_receipt_sha256",
    IDENTITY_MERGE_CAPABILITY: "candidate_set_sha256",
    SCREEN_CAPABILITY: "review_sha256",
    SHORTLIST_VERIFY_CAPABILITY: "shortlist_sha256",
    FULLTEXT_ACQUIRE_CAPABILITY: "fulltext_index_sha256",
    PDF_PARSE_CAPABILITY: "parsed_index_sha256",
    PASSAGE_RANK_CAPABILITY: "selection_index_sha256",
    ATOM_PLAN_CAPABILITY: "atom_plan_sha256",
    ATOM_EXTRACT_CAPABILITY: "atom_set_sha256",
    ATOM_REVIEW_CAPABILITY: "atom_review_sha256",
    ATOM_FOCUS_CAPABILITY: "focus_portfolio_sha256",
    EVIDENCE_QUERY_CAPABILITY: "evidence_plan_sha256",
    EVIDENCE_STATEMENT_CAPABILITY: "statement_index_sha256",
    EVIDENCE_RELATION_CAPABILITY: "relation_index_sha256",
    EVIDENCE_GRAPH_CAPABILITY: "evidence_graph_sha256",
    EVIDENCE_COVERAGE_CAPABILITY: "coverage_sha256",
}


_EXECUTION_MODES = {
    SCREEN_CAPABILITY: "reviewer_gate",
    ATOM_REVIEW_CAPABILITY: "reviewer_gate",
    EVIDENCE_RELATION_CAPABILITY: "reviewer_gate",
    EVIDENCE_COVERAGE_CAPABILITY: "reviewer_gate",
    SEARCH_CAPABILITY: "kernel_auto",
    IDENTITY_MERGE_CAPABILITY: "kernel_auto",
    SHORTLIST_VERIFY_CAPABILITY: "kernel_auto",
    PDF_PARSE_CAPABILITY: "kernel_auto",
    ATOM_EXTRACT_CAPABILITY: "kernel_auto",
    ATOM_FOCUS_CAPABILITY: "kernel_auto",
    EVIDENCE_STATEMENT_CAPABILITY: "kernel_auto",
    EVIDENCE_GRAPH_CAPABILITY: "kernel_auto",
}


_PROPOSAL_REQUEST_EVIDENCE_PREFIX = "node-proposal-request-evidence-"


_PROPOSAL_REOPEN_SEARCH_PREFIX = "node-proposal-reopen-search-"


_PROPOSAL_RECOVERY_SEARCH_PREFIX = "node-proposal-recovery-search-"


_PROPOSAL_RECOVERY_RELATION_PREFIX = "node-proposal-recovery-relation-"


def research_execution_mode(capability_id: str) -> str:
    if capability_id not in RESEARCH_CAPABILITIES:
        raise ArtifactValidationError(
            f"Capability {capability_id} is outside the research coordinators."
        )
    return _EXECUTION_MODES.get(capability_id, "policy_choice")


def research_node_id(
    capability_id: str, dependencies: Sequence[str], qualifier: object
) -> str:
    label = capability_id.replace(".", "-")[:42]
    digest = canonical_sha256(
        {
            "capability_id": capability_id,
            "dependencies": sorted(dependencies),
            "qualifier": qualifier,
        }
    )
    return f"node-{label}-{digest}"


def research_node(
    capability_id: str,
    dependencies: Sequence[str],
    qualifier: object,
    *,
    state: str = "pending",
) -> dict[str, object]:
    return {
        "node_id": research_node_id(capability_id, dependencies, qualifier),
        "capability_id": capability_id,
        "dependencies": sorted(dependencies),
        "state": state,
        "compatibility_stage_hint": None,
        "legacy_step_id": None,
    }


def execution_history(store: StateReadView | NativeRoutingState) -> list[dict[str, object]]:
    return read_skill_executions(store.view if isinstance(store, NativeRoutingState) else store)


def outputs_by_node(store: StateReadView | NativeRoutingState) -> dict[str, dict[str, object]]:
    return {
        str(item["skill_invocation"]["plan_node_id"]): dict(
            item["skill_result"]["outputs"]
        )
        for item in execution_history(store)
        if item["skill_result"]["status"] == "completed"
    }


def latest_output(
    store: StateReadView | NativeRoutingState,
    capability_id: str,
    name: str,
    *,
    before_node: str | None = None,
) -> object:
    result: object | None = None
    for item in execution_history(store):
        invocation = item["skill_invocation"]
        if before_node is not None and invocation["plan_node_id"] == before_node:
            break
        if invocation["capability_id"] == capability_id:
            result = item["skill_result"]["outputs"].get(name)
    if result is None:
        raise ArtifactValidationError(
            f"No completed {capability_id} output {name} exists."
        )
    return result


def _validated_store(context: CapabilityRoutingContext) -> NativeRoutingState:
    if not isinstance(context.store, NativeRoutingState):
        raise ArtifactValidationError("Capability routing requires native fixed state.")
    context.store.validate_context(context)
    return context.store


def _workspace_read_json(context: CapabilityRoutingContext, digest: str) -> object:
    workspace = context.workspace
    if workspace is None or not hasattr(workspace, "read_json"):
        raise ArtifactValidationError("Capability routing lacks its artifact workspace.")
    return workspace.read_json(digest)


def _bound_attempt(
    context: CapabilityRoutingContext, *, digest: str, capability_id: str
) -> Mapping[str, object]:
    store = _validated_store(context)
    if context.head is None:
        raise ArtifactValidationError("Continuation lacks a state head.")
    matches = [
        reference
        for reference in context.head["records"]["action_attempts"]
        if str(reference["sha256"]) == digest
    ]
    if len(matches) != 1:
        raise ArtifactValidationError(
            "Capability continuation does not bind one ActionAttempt."
        )
    attempt = store.read_object(matches[0], expected_kind="action_attempt")
    if attempt["action_type"] != capability_id:
        raise ArtifactValidationError(
            "Capability continuation ActionAttempt differs from its owner."
        )
    return attempt


def _latest_active_typed_artifact(
    context: CapabilityRoutingContext, validator: object
) -> str:
    store = _validated_store(context)
    if context.head is None:
        raise ArtifactValidationError("Typed artifact lookup lacks a state head.")
    active_ids = {
        str(item["node_id"])
        for item in context.plan["nodes"]
        if item["state"] not in {"invalidated", "superseded"}
    }
    attempts = []
    for reference in context.head["records"]["action_attempts"]:
        attempt = store.read_object(reference, expected_kind="action_attempt")
        if str(attempt["plan_node_id"]) in active_ids:
            attempts.append(attempt)
    for attempt in reversed(attempts):
        for artifact in reversed(attempt["output_artifacts"]):
            digest = str(artifact["sha256"])
            try:
                validator(_workspace_read_json(context, digest))  # type: ignore[operator]
            except (ArtifactValidationError, OSError):
                continue
            return digest
    raise ArtifactValidationError("Capability typed dependency artifact is missing.")


def _obligations_for(
    context: CapabilityRoutingContext, capabilities: frozenset[str]
) -> list[dict[str, object]]:
    state = derive_research_obligation_state(context.plan)
    return [
        dict(item)
        for item in state["obligations"]
        if set(item["legal_capabilities"]) <= capabilities
    ]


def query_plan_revision_sources(history: Sequence[Mapping[str, object]]) -> tuple[str, str]:
    """Bind a query-plan revision to one current scientific or retrieval source."""
    latest_gap = next(
        (
            item
            for item in reversed(history)
            if item["skill_invocation"]["capability_id"] == EVIDENCE_COVERAGE_CAPABILITY
            and item["skill_result"]["status"] == "completed"
            and int(item["skill_result"]["outputs"]["open_gap_count"]) > 0
        ),
        None,
    )
    if latest_gap is not None:
        return str(latest_gap["skill_result"]["outputs"]["first_gap_sha256"]), ZERO_SHA256
    latest_screen = next(
        (
            item
            for item in reversed(history)
            if item["skill_invocation"]["capability_id"] == SCREEN_CAPABILITY
            and item["skill_result"]["status"] == "completed"
            and int(item["skill_result"]["outputs"]["revision_count"]) > 0
        ),
        None,
    )
    if latest_screen is not None:
        return ZERO_SHA256, str(
            latest_screen["skill_result"]["outputs"]["review_sha256"]
        )
    latest_retrieval_feedback = next(
        (
            item
            for item in reversed(history)
            if item["skill_invocation"]["capability_id"] == SEARCH_CAPABILITY
            and item["skill_result"]["status"] == "completed"
            and item["skill_result"]["outputs"].get("candidate_count") == 0
        ),
        None,
    )
    if latest_retrieval_feedback is None:
        raise ArtifactValidationError(
            "Query revision lacks a current gap, screening request or retrieval feedback."
        )
    return ZERO_SHA256, str(
        latest_retrieval_feedback["skill_result"]["outputs"]["search_receipt_sha256"]
    )


def _actions_for(
    context: CapabilityRoutingContext, capabilities: frozenset[str]
) -> list[CapabilityActionDraft]:
    all_ready = [
        item for item in context.plan["nodes"] if item["state"] == "ready"
    ]
    drafts = []
    for node in sorted(all_ready, key=lambda item: str(item["node_id"])):
        capability_id = str(node["capability_id"])
        if capability_id not in capabilities:
            continue
        if capability_id == QUERY_PLAN_CAPABILITY and any(
            item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
            for item in all_ready
        ):
            description = (
                "Search for new literature targeted to the unresolved EvidenceGap "
                "while preserving the verified atom prefix."
            )
        elif capability_id == EVIDENCE_STATEMENT_CAPABILITY and any(
            item["capability_id"] == QUERY_PLAN_CAPABILITY for item in all_ready
        ):
            description = (
                "Reinspect already parsed full text for additional source-bound "
                "statements targeting the unresolved EvidenceGap."
            )
        else:
            description = (
                "Choose this dependency-ready research obligation before the other "
                "available scientific continuations."
            )
        drafts.append(
            CapabilityActionDraft(
                action_type="execute_skill",
                capability_id=capability_id,
                plan_node_id=str(node["node_id"]),
                description=description,
                execution_mode=research_execution_mode(capability_id),
            )
        )
    return drafts


class _ResearchCoordinatorBase:
    coordinator_id = ""
    capability_ids: frozenset[str] = frozenset()

    def owns(self, capability_id: str) -> bool:
        return capability_id in self.capability_ids

    def derive_obligations(
        self, context: CapabilityRoutingContext
    ) -> Sequence[Mapping[str, object]]:
        return _obligations_for(context, self.capability_ids)

    def prepare_actions(
        self, context: CapabilityRoutingContext
    ) -> Sequence[CapabilityActionDraft]:
        return _actions_for(context, self.capability_ids)

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction:
        capability_id = str(execution["skill_invocation"]["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError(
                f"Coordinator {self.coordinator_id} cannot reduce {capability_id}."
            )
        return CapabilityReduction()

    @staticmethod
    def _continuation(
        capability_id: str, dependencies: Sequence[str], qualifier: object
    ) -> Mapping[str, object]:
        return research_node(capability_id, dependencies, qualifier)

    @staticmethod
    def _node_and_dependencies(
        context: CapabilityRoutingContext, capability_id: str
    ) -> tuple[NativeRoutingState, Mapping[str, object], dict[str, dict[str, object]]]:
        store = _validated_store(context)
        head = context.head
        if head is None:
            raise ArtifactValidationError("Capability invocation lacks a state head.")
        ready = [
            item
            for item in context.plan["nodes"]
            if item["state"] == "ready" and item["capability_id"] == capability_id
        ]
        if len(ready) != 1:
            raise ArtifactValidationError(
                "Research capability invocation is not the focused ready node."
            )
        return store, ready[0], outputs_by_node(store)

    @staticmethod
    def _dependency_output(
        *,
        plan: Mapping[str, object],
        node: Mapping[str, object],
        by_node: Mapping[str, Mapping[str, object]],
        capability_id: str,
        dependency_capability: str,
        output_name: str,
    ) -> object:
        nodes = {str(item["node_id"]): item for item in plan["nodes"]}
        for dependency in node["dependencies"]:
            dependency_node = nodes[str(dependency)]
            if dependency_node["capability_id"] == dependency_capability:
                return by_node[str(dependency)][output_name]
        raise ArtifactValidationError(
            f"{capability_id} lacks dependency output "
            f"{dependency_capability}:{output_name}."
        )

    @staticmethod
    def _prior_output(
        store: NativeRoutingState, capability_id: str, node_id: str, name: str
    ) -> str:
        try:
            return str(latest_output(store, capability_id, name, before_node=node_id))
        except ArtifactValidationError:
            return ZERO_SHA256


class LiteratureDiscoveryCoordinator(_ResearchCoordinatorBase):
    coordinator_id = "literature-discovery-coordinator-v1"
    capability_ids = DISCOVERY_CAPABILITIES

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction:
        capability_id = str(execution["skill_invocation"]["capability_id"])
        if not self.owns(capability_id):
            return super().reduce_execution(context, execution)
        result = execution["skill_result"]
        from .discovery_planning import active_discovery
        from .atomization_planning import active_atomization
        if (context.store.view.get('run_control', 'current') is not None
                and (active_discovery(context.plan) or active_atomization(context.plan, source=context.store))):
            return CapabilityReduction()
        node_id = str(execution["skill_invocation"]["plan_node_id"])
        nodes = {str(item["node_id"]): item for item in context.plan["nodes"]}
        continuations: list[Mapping[str, object]] = []
        if capability_id == QUERY_PLAN_CAPABILITY:
            plan = validate_literature_query_plan_v2(
                _workspace_read_json(
                    context, str(result["outputs"]["query_plan_sha256"])
                )
            )
            if len(plan["queries"]) not in {1, 2}:
                raise ArtifactValidationError(
                    "W11 executes one or two queries per revision."
                )
            searches = []
            for index, query in enumerate(plan["queries"]):
                item = research_node(
                    SEARCH_CAPABILITY,
                    [node_id],
                    {"query_id": query["query_id"]},
                )
                item["node_id"] = f"{item['node_id']}-q{index}"
                continuations.append(item)
                searches.append(str(item["node_id"]))
            active = {
                key: item
                for key, item in nodes.items()
                if item["state"] == "verified"
            }
            merge_history = [
                str(item["skill_invocation"]["plan_node_id"])
                for item in execution_history(_validated_store(context))
                if item["skill_invocation"]["capability_id"]
                == IDENTITY_MERGE_CAPABILITY
            ]
            active_merges = [item for item in merge_history if item in active]
            if active_merges:
                sources = [active_merges[-1], *searches]
            else:
                preserved = sorted(
                    key
                    for key, item in active.items()
                    if item["capability_id"] == SEARCH_CAPABILITY
                )
                sources = [*preserved, *searches]
            if len(sources) < 2:
                raise ArtifactValidationError(
                    "Query revision leaves too few candidate sources to merge."
                )
            merged = sources[0]
            for ordinal, source in enumerate(sources[1:], 1):
                item = research_node(
                    IDENTITY_MERGE_CAPABILITY,
                    [merged, source],
                    {"query_plan": plan["query_plan_id"], "ordinal": ordinal},
                )
                continuations.append(item)
                merged = str(item["node_id"])
        elif capability_id == IDENTITY_MERGE_CAPABILITY:
            has_successor = any(
                item["capability_id"] == IDENTITY_MERGE_CAPABILITY
                and item["state"] not in {"invalidated", "superseded"}
                and node_id in item["dependencies"]
                for item in nodes.values()
            )
            if not has_successor:
                continuations.append(
                    self._continuation(
                        SCREEN_CAPABILITY,
                        [node_id],
                        result["outputs"]["candidate_set_sha256"],
                    )
                )
        elif capability_id == SCREEN_CAPABILITY:
            if int(result["outputs"]["revision_count"]) == 0:
                continuations.append(
                    self._continuation(
                        SHORTLIST_VERIFY_CAPABILITY,
                        [node_id],
                        result["outputs"]["review_sha256"],
                    )
                )
        elif capability_id == SHORTLIST_VERIFY_CAPABILITY:
            continuations.append(
                self._continuation(
                    FULLTEXT_ACQUIRE_CAPABILITY,
                    [node_id],
                    result["outputs"]["shortlist_sha256"],
                )
            )
        return CapabilityReduction(continuations=tuple(continuations))

    def screen_revision_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        review_sha256: str,
    ) -> CapabilityReduction:
        """Own the exact invalidation and continuation for a screening revision."""

        store = _validated_store(context)
        review = validate_candidate_review_v2(
            _workspace_read_json(context, review_sha256)
        )
        requested = {str(item["query_id"]) for item in review["revision_requests"]}
        outputs = outputs_by_node(store)
        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        matched: dict[str, str] = {}
        invalidated: set[str] = set()
        for candidate_id, candidate in nodes.items():
            if (
                candidate["capability_id"] != SEARCH_CAPABILITY
                or candidate["state"] != "verified"
                or candidate_id not in outputs
            ):
                continue
            receipt_sha = outputs[candidate_id].get("search_receipt_sha256")
            if receipt_sha is None:
                continue
            receipt = validate_literature_search_receipt_v2(
                _workspace_read_json(context, str(receipt_sha))
            )
            query_id = str(receipt["query_id"])
            if query_id in requested:
                matched[query_id] = candidate_id
                invalidated.add(candidate_id)
        if set(matched) != requested:
            raise ArtifactValidationError(
                "Screening revision does not bind active search branches."
            )
        changed = True
        while changed:
            changed = False
            for candidate_id, candidate in nodes.items():
                if (
                    candidate_id not in invalidated
                    and candidate["state"] not in {"invalidated", "superseded"}
                    and invalidated.intersection(
                        str(item) for item in candidate["dependencies"]
                    )
                ):
                    invalidated.add(candidate_id)
                    changed = True
        topic = next(
            item
            for item in nodes.values()
            if item["capability_id"] == TOPIC_FRAME_CAPABILITY
            and item["state"] == "verified"
        )
        query = research_node(
            QUERY_PLAN_CAPABILITY,
            [str(topic["node_id"])],
            {"screen_review": review_sha256},
            state="ready",
        )
        invalidated_ids = tuple(sorted(invalidated))
        return CapabilityReduction(
            node_states=tuple((item, "invalidated") for item in invalidated_ids),
            continuations=(query,),
            invalidation_candidates=invalidated_ids,
            pivot_candidate={
                "pivot_kind": "screening_revision",
                "pivot_node_id": node_id,
                "resolution_reason_code": "reviewed_query_branch_replaced",
            },
        )

    def provider_fault_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        fault_sha256: str,
    ) -> CapabilityReduction:
        """Retry the recorded query before treating provider failure as research feedback.

        A provider outage is an infrastructure event.  The first continuation keeps
        the query text and its material binding unchanged; query revision is only
        created after a subsequent attempt still reports no usable provider.
        """

        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        source_plan_node = str(nodes[node_id]["dependencies"][0])
        retry = research_node(
            SEARCH_CAPABILITY,
            [source_plan_node],
            {"fault": fault_sha256, "strategy": "retry_same_query_after_backoff"},
            state="ready",
        )
        match = re.search(r"-q(\d+)$", node_id)
        if match is None:
            raise ArtifactValidationError(
                "Provider-fault search node lacks its query index."
            )
        retry["node_id"] = f"{retry['node_id']}-q{match.group(1)}"
        invalidated = {node_id}
        while True:
            descendants = {key for key, node in nodes.items()
                if node["state"] not in {"invalidated", "superseded"}
                and invalidated.intersection(node["dependencies"])}
            if descendants <= invalidated:
                break
            invalidated.update(descendants)
        # Existing node dependencies are immutable. Replace only the failed
        # branch's descendants, wiring them to the new provider retry.
        replacements = {node_id: str(retry["node_id"])}
        # Do not rewrite a query while the provider route is still unresolved.
        continuations = [retry]
        pending = invalidated - {node_id}
        while pending:
            ready = sorted(key for key in pending
                if all(dependency not in invalidated or dependency in replacements
                       for dependency in nodes[key]["dependencies"]))
            if not ready:
                raise ArtifactValidationError("Provider recovery descendants are not acyclic.")
            for key in ready:
                replacement = research_node(str(nodes[key]["capability_id"]),
                    [replacements.get(dependency, dependency) for dependency in nodes[key]["dependencies"]],
                    {"fault": fault_sha256, "replaces": key})
                replacements[key] = str(replacement["node_id"])
                continuations.append(replacement)
                pending.remove(key)
        invalidated_ids = tuple(sorted(invalidated))
        return CapabilityReduction(
            node_states=tuple((key, "invalidated") for key in invalidated_ids),
            continuations=tuple(continuations),
            invalidation_candidates=invalidated_ids,
            pivot_candidate={
                "pivot_kind": "provider_fault",
                "pivot_node_id": node_id,
                "resolution_reason_code": "provider_route_alternatives_added",
            },
        )

    def query_revision_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        reason_sha256: str,
    ) -> CapabilityReduction:
        """Replace a genuinely empty search branch with a Policy query revision."""
        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        invalidated = {node_id}
        while True:
            descendants = {
                key for key, node in nodes.items()
                if node["state"] not in {"invalidated", "superseded"}
                and invalidated.intersection(node["dependencies"])
            }
            if descendants <= invalidated:
                break
            invalidated.update(descendants)
        topic = next(
            item for item in nodes.values()
            if item["capability_id"] == TOPIC_FRAME_CAPABILITY
            and item["state"] == "verified"
        )
        query = research_node(
            QUERY_PLAN_CAPABILITY,
            [str(topic["node_id"])],
            {"reason": reason_sha256, "strategy": "revise_query_after_zero_results"},
            state="ready",
        )
        return CapabilityReduction(
            node_states=tuple((key, "invalidated") for key in sorted(invalidated)),
            continuations=(query,),
            invalidation_candidates=tuple(sorted(invalidated)),
            pivot_candidate={
                "pivot_kind": "zero_results",
                "pivot_node_id": node_id,
                "resolution_reason_code": "query_revision_after_zero_results",
            },
        )

    def prepare_invocation(
        self,
        context: CapabilityRoutingContext,
        node: Mapping[str, object],
    ) -> Mapping[str, object]:
        capability_id = str(node["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError("Discovery coordinator does not own capability.")
        store = _validated_store(context)
        head = context.head
        task_root = context.task_root
        if head is None or task_root is None:
            raise ArtifactValidationError("Discovery invocation context is incomplete.")
        by_node = outputs_by_node(store)
        node_id = str(node["node_id"])

        def dependency(capability: str, output: str) -> object:
            return self._dependency_output(
                plan=context.plan,
                node=node,
                by_node=by_node,
                capability_id=capability_id,
                dependency_capability=capability,
                output_name=output,
            )

        def scope_sha256() -> str:
            return str(latest_output(store, TOPIC_FRAME_CAPABILITY, "scope_sha256"))

        if capability_id == TOPIC_FRAME_CAPABILITY:
            topic_capsule = None
            for item in task_root["initial_input_capsules"]:
                try:
                    validate_research_topic_input(
                        _parse_canonical_json(
                            store.read_capsule_bytes(item), "Research topic"
                        )
                    )
                except ArtifactValidationError:
                    continue
                topic_capsule = item
                break
            if topic_capsule is None:
                raise ArtifactValidationError("TaskRoot lacks a research topic capsule.")
            return {"topic_sha256": topic_capsule["sha256"]}

        if capability_id == QUERY_PLAN_CAPABILITY:
            from .policy_evidence_need import modern
            from .task_control import research_request_for_node
            bound_need = research_request_for_node(store.view, node_id)
            if modern(bound_need):
                return dict(scope_sha256=scope_sha256(), revision=1, parent_plan_sha256=ZERO_SHA256,
                    evidence_gap_sha256=ZERO_SHA256, revision_source_sha256=ZERO_SHA256,
                    prior_model_failure_sha256=ZERO_SHA256, discovery_request_sha256=ZERO_SHA256)
            from .discovery_planning import active_discovery
            request = store.view.reference('discovery_requests', 'current')
            selected_request = False
            if request is not None:
                request_body = store.view.read_object(request)
                turn = store.view.read_object(ObjectRef.parse(request_body['turn_ref']))
                selected_request = turn['policy_decision']['add_nodes'][0]['node_id'] == node_id
            if store.view.get('run_control', 'current') is not None and selected_request:
                plans = [e for e in execution_history(store) if e['skill_invocation']['capability_id'] == QUERY_PLAN_CAPABILITY
                         and e['skill_result']['status'] == 'completed' and e['skill_result']['outputs']['query_count'] > 0]
                from .experiment_commitment import enabled
                if enabled(store.view):
                    active_nodes = {n['node_id'] for n in context.plan['nodes'] if n['state'] == 'verified'}
                    plans = [e for e in plans if e['skill_invocation']['plan_node_id'] in active_nodes
                             and e['skill_invocation']['inputs']['scope_sha256'] == scope_sha256()]
                revision_source = request.sha256 if plans else ZERO_SHA256
                parent_plan_sha256 = (
                    str(plans[-1]["skill_result"]["outputs"]["query_plan_sha256"])
                    if plans else ZERO_SHA256
                )
                if not active_discovery(context.plan):
                    failed_fulltext = next((e for e in reversed(execution_history(store))
                        if e['skill_invocation']['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY
                        and e['skill_result']['status'] == 'completed'
                        and int(e['skill_result']['outputs']['acquired_count']) == 0), None)
                    if failed_fulltext is not None:
                        revision_source = str(failed_fulltext['skill_result']['outputs']['fulltext_index_sha256'])
                from .evidence_planning import current_gap_sha256
                gap_sha256 = current_gap_sha256(context)
                if node_id.startswith(_PROPOSAL_REQUEST_EVIDENCE_PREFIX):
                    from .native_proposal_state import proposal_gap_reference
                    gap_sha256 = proposal_gap_reference(store.view, node_id).sha256
                # A gap is the scientific revision source; the Policy request
                # remains separately bound as discovery_request_sha256.
                if gap_sha256 is not None:
                    revision_source = ZERO_SHA256
                if parent_plan_sha256 == ZERO_SHA256:
                    revision = 1
                    gap_sha256 = None
                    revision_source = ZERO_SHA256
                else:
                    parent_plan = validate_literature_query_plan_v2(
                        _workspace_read_json(context, parent_plan_sha256)
                    )
                    revision = int(parent_plan["revision"]) + 1
                return dict(scope_sha256=scope_sha256(),
                    revision=revision,
                    parent_plan_sha256=parent_plan_sha256,
                    evidence_gap_sha256=gap_sha256 or ZERO_SHA256,
                    revision_source_sha256=revision_source,
                    prior_model_failure_sha256=ZERO_SHA256, discovery_request_sha256=request.sha256)
            if node_id.startswith(_PROPOSAL_REQUEST_EVIDENCE_PREFIX):
                parent_sha = str(
                    latest_output(store, QUERY_PLAN_CAPABILITY, "query_plan_sha256")
                )
                parent = validate_literature_query_plan_v2(
                    _workspace_read_json(context, parent_sha)
                )
                from .proposal_consumer import joint
                from .native_proposal_state import proposal_gap_reference
                selected_gap = (proposal_gap_reference(store.view,node_id).sha256 if joint(store.view)
                    else _latest_active_typed_artifact(context,validate_evidence_gap))
                return {
                    "discovery_request_sha256": ZERO_SHA256,
                    "evidence_gap_sha256": selected_gap,
                    "parent_plan_sha256": parent_sha,
                    "prior_model_failure_sha256": ZERO_SHA256,
                    "revision": int(parent["revision"]) + 1,
                    "revision_source_sha256": ZERO_SHA256,
                    "scope_sha256": str(
                        scope_sha256()
                    ),
                }
            history = execution_history(store)
            prior_plans = [
                item
                for item in history
                if item["skill_invocation"]["capability_id"] == QUERY_PLAN_CAPABILITY
                and item["skill_result"]["status"] == "completed"
            ]
            parent_plan_sha256 = (
                str(
                    prior_plans[-1]["skill_result"]["outputs"][
                        "query_plan_sha256"
                    ]
                )
                if prior_plans
                else ZERO_SHA256
            )
            if parent_plan_sha256 != ZERO_SHA256:
                try:
                    gap, revision_source = query_plan_revision_sources(history)
                except ArtifactValidationError:
                    parent_plan_sha256 = ZERO_SHA256
                    gap = ZERO_SHA256
                    revision_source = ZERO_SHA256
            else:
                gap = ZERO_SHA256
                revision_source = ZERO_SHA256
            if parent_plan_sha256 != ZERO_SHA256:
                parent_plan = validate_literature_query_plan_v2(
                    _workspace_read_json(context, parent_plan_sha256)
                )
                revision = int(parent_plan["revision"]) + 1
            else:
                revision = 1
            prior_model_failure = ZERO_SHA256
            for reference in reversed(head["records"]["action_attempts"]):
                attempt = store.read_object(reference, expected_kind="action_attempt")
                if (
                    attempt["plan_node_id"] == node_id
                    and attempt["result"]["reason_code"]
                    == "research_model_output_invalid"
                ):
                    failure_hashes = []
                    for output in attempt["output_artifacts"]:
                        digest = str(output["sha256"])
                        try:
                            artifact = _workspace_read_json(context, digest)
                        except OSError as error:
                            raise ArtifactValidationError(
                                "Research model failure evidence cannot be read."
                            ) from error
                        if (
                            isinstance(artifact, Mapping)
                            and artifact.get("schema_version")
                            == RESEARCH_MODEL_FAILURE_SCHEMA
                        ):
                            failure_hashes.append(digest)
                    if len(failure_hashes) != 1:
                        raise ArtifactValidationError(
                            "Research model failure attempt has invalid evidence."
                        )
                    prior_model_failure = failure_hashes[0]
                    break
            return {
                "discovery_request_sha256": ZERO_SHA256,
                "scope_sha256": scope_sha256(),
                "revision": revision,
                "parent_plan_sha256": parent_plan_sha256,
                "prior_model_failure_sha256": prior_model_failure,
                "evidence_gap_sha256": gap,
                "revision_source_sha256": revision_source,
            }

        if capability_id == SEARCH_CAPABILITY:
            if node_id.startswith(_PROPOSAL_RECOVERY_SEARCH_PREFIX):
                match = re.fullmatch(
                    rf"{re.escape(_PROPOSAL_RECOVERY_SEARCH_PREFIX)}"
                    r"([0-9a-f]{64})-q(\d+)",
                    node_id,
                )
                if match is None:
                    raise ArtifactValidationError(
                        "Proposal recovery search lacks a bound query attempt."
                    )
                query_attempt = _bound_attempt(
                    context,
                    digest=match.group(1),
                    capability_id=QUERY_PLAN_CAPABILITY,
                )
                query_plans = []
                for reference in query_attempt["output_artifacts"]:
                    digest = str(reference["sha256"])
                    try:
                        validate_literature_query_plan_v2(
                            _workspace_read_json(context, digest)
                        )
                    except (ArtifactValidationError, OSError):
                        continue
                    query_plans.append(digest)
                if len(query_plans) != 1:
                    raise ArtifactValidationError(
                        "Proposal recovery search query binding is ambiguous."
                    )
                return {
                    "query_plan_sha256": query_plans[0],
                    "query_index": int(match.group(2)),
                }
            match = re.search(r"-q(\d+)$", node_id)
            if match is None:
                raise ArtifactValidationError("Search node does not encode its query index.")
            return {
                "query_plan_sha256": str(
                    dependency(QUERY_PLAN_CAPABILITY, "query_plan_sha256")
                ),
                "query_index": int(match.group(1)),
            }

        if capability_id == IDENTITY_MERGE_CAPABILITY:
            sources = []
            for dependency_id in node["dependencies"]:
                output = by_node[str(dependency_id)]
                sources.append(
                    output.get("candidate_set_sha256")
                    or output.get("search_receipt_sha256")
                )
            if not sources or any(item is None for item in sources):
                raise ArtifactValidationError(
                    "Identity merge requires committed source materials."
                )
            return {"sources_sha256": sorted(set(sources))}

        if capability_id == SCREEN_CAPABILITY:
            return {
                "candidate_set_sha256": str(
                    dependency(IDENTITY_MERGE_CAPABILITY, "candidate_set_sha256")
                ),
                "scope_sha256": str(
                    latest_output(store, TOPIC_FRAME_CAPABILITY, "scope_sha256")
                ),
            }

        if capability_id == SHORTLIST_VERIFY_CAPABILITY:
            prior = [
                item
                for item in execution_history(store)
                if item["skill_invocation"]["capability_id"]
                == SHORTLIST_VERIFY_CAPABILITY
            ]
            return {
                "candidate_set_sha256": str(validate_candidate_review_v2(_workspace_read_json(context,
                    str(dependency(SCREEN_CAPABILITY, "review_sha256"))))['candidate_set_sha256']),
                "review_sha256": str(dependency(SCREEN_CAPABILITY, "review_sha256")),
                "query_plan_sha256": str(
                    latest_output(store, QUERY_PLAN_CAPABILITY, "query_plan_sha256")
                ),
                "revision": len(prior) + 1,
                "parent_shortlist_sha256": (
                    ZERO_SHA256
                    if not prior
                    else str(
                        prior[-1]["skill_result"]["outputs"]["shortlist_sha256"]
                    )
                ),
            }
        raise ArtifactValidationError("Discovery capability is unsupported.")


class FullTextAtomizationCoordinator(_ResearchCoordinatorBase):
    coordinator_id = "fulltext-atomization-coordinator-v1"
    capability_ids = FULLTEXT_ATOMIZATION_CAPABILITIES

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction:
        capability_id = str(execution["skill_invocation"]["capability_id"])
        if not self.owns(capability_id):
            return super().reduce_execution(context, execution)
        result = execution["skill_result"]
        node_id = str(execution["skill_invocation"]["plan_node_id"])
        nodes = context.plan["nodes"]
        from .atomization_planning import active_atomization
        if context.store.view.get('run_control', 'current') is not None and active_atomization(context.plan, source=context.store):
            # These steps consume an already selected material/plan or request its independent review.
            mechanical = {FULLTEXT_ACQUIRE_CAPABILITY: PDF_PARSE_CAPABILITY,
                          ATOM_PLAN_CAPABILITY: ATOM_EXTRACT_CAPABILITY,
                          ATOM_EXTRACT_CAPABILITY: ATOM_REVIEW_CAPABILITY,
                          ATOM_FOCUS_CAPABILITY: EVIDENCE_QUERY_CAPABILITY}
            successor = mechanical.get(capability_id)
            if capability_id == ATOM_EXTRACT_CAPABILITY and result['outputs']['atom_count'] == 0:
                successor = None
            return CapabilityReduction(continuations=() if successor is None else (
                self._continuation(successor, [node_id], result['outputs'][RESEARCH_PRIMARY_OUTPUT[capability_id]]),))
        continuations: list[Mapping[str, object]] = []
        successor: tuple[str, object] | None = None
        if capability_id == FULLTEXT_ACQUIRE_CAPABILITY:
            successor = (
                PDF_PARSE_CAPABILITY,
                result["outputs"]["fulltext_index_sha256"],
            )
        elif capability_id == PDF_PARSE_CAPABILITY:
            has_atoms = any(
                item["capability_id"] == ATOM_EXTRACT_CAPABILITY
                and item["state"] == "verified"
                for item in nodes
            )
            successor = (
                EVIDENCE_STATEMENT_CAPABILITY
                if has_atoms
                else PASSAGE_RANK_CAPABILITY,
                (
                    {"supplemental_parsed": result["outputs"]["parsed_index_sha256"]}
                    if has_atoms
                    else result["outputs"]["parsed_index_sha256"]
                ),
            )
        elif capability_id == PASSAGE_RANK_CAPABILITY:
            successor = (
                ATOM_PLAN_CAPABILITY,
                result["outputs"]["selection_index_sha256"],
            )
        elif capability_id == ATOM_PLAN_CAPABILITY:
            successor = (
                ATOM_EXTRACT_CAPABILITY,
                result["outputs"]["atom_plan_sha256"],
            )
        elif capability_id == ATOM_EXTRACT_CAPABILITY:
            successor = (
                ATOM_REVIEW_CAPABILITY,
                result["outputs"]["atom_set_sha256"],
            )
        elif capability_id == ATOM_REVIEW_CAPABILITY:
            successor = (
                ATOM_FOCUS_CAPABILITY,
                result["outputs"]["atom_review_sha256"],
            )
        elif capability_id == ATOM_FOCUS_CAPABILITY:
            successor = (
                EVIDENCE_QUERY_CAPABILITY,
                result["outputs"]["focus_portfolio_sha256"],
            )
        if successor is not None:
            dependencies = [node_id]
            if capability_id == PDF_PARSE_CAPABILITY and successor[0] == EVIDENCE_STATEMENT_CAPABILITY:
                # Supplemental statements consume the existing atom/query scope
                # as well as the new parsed source. Record these actual inputs
                # so retiring that scope also retires the downstream Evidence.
                active = {str(item["node_id"]) for item in nodes if item["state"] == "verified"}
                history = execution_history(_validated_store(context))
                for capability in (ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY):
                    owners = [str(item["skill_invocation"]["plan_node_id"]) for item in history
                              if item["skill_invocation"]["capability_id"] == capability
                              and item["skill_invocation"]["plan_node_id"] in active]
                    if not owners:
                        raise ArtifactValidationError("Supplemental source lacks its active atom/query scope.")
                    dependencies.append(owners[-1])
            continuations.append(
                self._continuation(successor[0], dependencies, successor[1])
            )
        return CapabilityReduction(continuations=tuple(continuations))

    def prepare_invocation(self, context, node):
        inputs = dict(self._prepare_material_invocation(context, node))
        from .atomization_planning import REQUEST_CAPABILITIES, request_for_node
        capability = node['capability_id']
        if capability in REQUEST_CAPABILITIES:
            inputs['atomization_request_sha256'] = request_for_node(context, node)
        if node['node_id'].startswith(('node-atomization-', 'node-evidence-supplement-')):
            by_node = outputs_by_node(context.store)
            nodes = {n['node_id']:n for n in context.plan['nodes']}
            def ancestor(capability, output):
                pending = list(node['dependencies'])
                while pending:
                    key = pending.pop()
                    if nodes[key]['capability_id'] == capability:
                        return by_node[key][output]
                    pending.extend(nodes[key]['dependencies'])
                raise ArtifactValidationError('Selected materials lack their source dependency: ' + capability)
            if capability == ATOM_PLAN_CAPABILITY:
                inputs['parsed_index_sha256'] = ancestor(PDF_PARSE_CAPABILITY, 'parsed_index_sha256')
                inputs['shortlist_sha256'] = ancestor(SHORTLIST_VERIFY_CAPABILITY, 'shortlist_sha256')
                from .run_control import remaining_budget
                budget = remaining_budget(context.store.view)
                inputs.update(remaining_cost_microusd=budget['cost_microusd'],
                              remaining_model_calls=-1 if budget['model_calls'] is None else budget['model_calls'],
                              remaining_tokens=-1 if budget['input_tokens'] is None else
                                  budget['input_tokens'] + budget['output_tokens'])
            elif capability == ATOM_FOCUS_CAPABILITY:
                inputs['atom_set_sha256'] = ancestor(ATOM_EXTRACT_CAPABILITY, 'atom_set_sha256')
        return inputs

    def _prepare_material_invocation(
        self,
        context: CapabilityRoutingContext,
        node: Mapping[str, object],
    ) -> Mapping[str, object]:
        capability_id = str(node["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError("Full-text coordinator does not own capability.")
        store = _validated_store(context)
        task_root = context.task_root
        if task_root is None:
            raise ArtifactValidationError("Full-text invocation lacks TaskRoot.")
        by_node = outputs_by_node(store)
        node_id = str(node["node_id"])

        def dependency(capability: str, output: str) -> object:
            return self._dependency_output(
                plan=context.plan,
                node=node,
                by_node=by_node,
                capability_id=capability_id,
                dependency_capability=capability,
                output_name=output,
            )

        if capability_id == FULLTEXT_ACQUIRE_CAPABILITY:
            return {
                "candidate_set_sha256": str(_workspace_read_json(context,
                    str(dependency(SHORTLIST_VERIFY_CAPABILITY, "shortlist_sha256")))['candidate_set_sha256']),
                "shortlist_sha256": str(
                    dependency(SHORTLIST_VERIFY_CAPABILITY, "shortlist_sha256")
                ),
                "prior_fulltext_index_sha256": self._prior_output(
                    store, capability_id, node_id, "fulltext_index_sha256"
                ),
            }
        if capability_id == PDF_PARSE_CAPABILITY:
            return {
                "fulltext_index_sha256": str(
                    dependency(FULLTEXT_ACQUIRE_CAPABILITY, "fulltext_index_sha256")
                ),
                "prior_parsed_index_sha256": self._prior_output(
                    store, capability_id, node_id, "parsed_index_sha256"
                ),
            }
        if capability_id == PASSAGE_RANK_CAPABILITY:
            evidence_gap = ZERO_SHA256
            try:
                evidence_gap = str(
                    latest_output(
                        store, EVIDENCE_COVERAGE_CAPABILITY, "first_gap_sha256"
                    )
                )
            except ArtifactValidationError:
                pass
            return {
                "parsed_index_sha256": str(
                    dependency(PDF_PARSE_CAPABILITY, "parsed_index_sha256")
                ),
                "scope_sha256": str(
                    latest_output(store, TOPIC_FRAME_CAPABILITY, "scope_sha256")
                ),
                "evidence_gap_sha256": evidence_gap,
            }
        if capability_id == ATOM_PLAN_CAPABILITY:
            return {
                "scope_sha256": str(
                    latest_output(store, TOPIC_FRAME_CAPABILITY, "scope_sha256")
                ),
                "shortlist_sha256": str(
                    latest_output(
                        store, SHORTLIST_VERIFY_CAPABILITY, "shortlist_sha256"
                    )
                ),
                "parsed_index_sha256": str(
                    latest_output(store, PDF_PARSE_CAPABILITY, "parsed_index_sha256")
                ),
                "selection_index_sha256": str(
                    dependency(PASSAGE_RANK_CAPABILITY, "selection_index_sha256")
                ),
                "evidence_gap_sha256": ZERO_SHA256,
                "remaining_cost_microusd": int(
                    task_root["hard_budget"]["max_cost_microusd"]
                ),
                "remaining_model_calls": int(
                    task_root["hard_budget"]["max_model_calls"]
                ),
                "remaining_tokens": int(task_root["hard_budget"]["max_input_tokens"])
                + int(task_root["hard_budget"]["max_output_tokens"]),
            }
        if capability_id == ATOM_EXTRACT_CAPABILITY:
            return {
                "atom_plan_sha256": str(
                    dependency(ATOM_PLAN_CAPABILITY, "atom_plan_sha256")
                )
            }
        if capability_id == ATOM_REVIEW_CAPABILITY:
            return {
                "atom_set_sha256": str(
                    dependency(ATOM_EXTRACT_CAPABILITY, "atom_set_sha256")
                )
            }
        if capability_id == ATOM_FOCUS_CAPABILITY:
            return {
                "atom_set_sha256": str(
                    latest_output(store, ATOM_EXTRACT_CAPABILITY, "atom_set_sha256")
                ),
                "atom_review_sha256": str(
                    dependency(ATOM_REVIEW_CAPABILITY, "atom_review_sha256")
                ),
            }
        raise ArtifactValidationError("Full-text capability is unsupported.")


class EvidenceGraphCoordinator(_ResearchCoordinatorBase):
    coordinator_id = "evidence-graph-coordinator-v1"
    capability_ids = EVIDENCE_GRAPH_CAPABILITIES

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction:
        capability_id = str(execution["skill_invocation"]["capability_id"])
        if not self.owns(capability_id):
            return super().reduce_execution(context, execution)
        result = execution["skill_result"]
        node_id = str(execution["skill_invocation"]["plan_node_id"])
        successor: tuple[str, object] | None = None
        if capability_id == EVIDENCE_QUERY_CAPABILITY:
            successor = (
                EVIDENCE_STATEMENT_CAPABILITY,
                result["outputs"]["evidence_plan_sha256"],
            )
        elif capability_id == EVIDENCE_STATEMENT_CAPABILITY:
            successor = (
                EVIDENCE_RELATION_CAPABILITY,
                result["outputs"]["statement_index_sha256"],
            )
        elif capability_id == EVIDENCE_RELATION_CAPABILITY:
            successor = (
                EVIDENCE_GRAPH_CAPABILITY,
                result["outputs"]["relation_index_sha256"],
            )
        elif capability_id == EVIDENCE_GRAPH_CAPABILITY:
            successor = (
                EVIDENCE_COVERAGE_CAPABILITY,
                result["outputs"]["evidence_graph_sha256"],
            )
        dependencies = [node_id]
        if capability_id == EVIDENCE_QUERY_CAPABILITY and context.store.view.get("run_control", "current") is not None:
            # Initial evidence uses the retained, active source pool. Freeze its
            # provenance in the plan; a later source must not replace this pool.
            dependencies.extend(item["node_id"] for item in context.plan["nodes"]
                if item["capability_id"] == PDF_PARSE_CAPABILITY and item["state"] == "verified")
        return CapabilityReduction(
            continuations=(
                ()
                if successor is None
                else (self._continuation(successor[0], dependencies, successor[1]),)
            )
        )

    def evidence_gap_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        gap_sha256: str,
    ) -> CapabilityReduction:
        """Return Stage 2 gap routes to the owning discovery/full-text capabilities."""

        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        if context.store.view.get("run_control", "current") is not None:
            return CapabilityReduction(
                node_states=((node_id, "invalidated"),),
                invalidation_candidates=(node_id,),
                pivot_candidate={
                    "pivot_kind": "evidence_gap",
                    "pivot_node_id": node_id,
                    "resolution_reason_code": "policy_evidence_route_required",
                },
            )
        focus = next(
            (
                item
                for item in nodes.values()
                if item["capability_id"] == ATOM_FOCUS_CAPABILITY
            ),
            None,
        )
        if focus is None:
            raise ArtifactValidationError(
                "Legacy evidence-gap routing requires an atom focus node."
            )
        query = research_node(
            QUERY_PLAN_CAPABILITY,
            [str(focus["node_id"])],
            {"gap": gap_sha256, "strategy": "targeted_search"},
            state="ready",
        )
        node_states: list[tuple[str, str]] = [(node_id, "invalidated")]
        continuations: list[Mapping[str, object]] = []
        existing_query = nodes.get(str(query["node_id"]))
        if existing_query is None:
            continuations.append(query)
        elif existing_query["state"] in {"superseded", "invalidated", "failed"}:
            continuations.append(research_node(
                QUERY_PLAN_CAPABILITY,
                [str(focus["node_id"])],
                {"gap": gap_sha256, "strategy": "targeted_search",
                 "previous_query": str(query["node_id"]), "trigger_node": node_id},
                state="ready",
            ))
        parsed = next(
            (
                item
                for item in reversed(list(nodes.values()))
                if item["capability_id"] == PDF_PARSE_CAPABILITY
                and item["state"] == "verified"
            ),
            None,
        )
        if parsed is not None:
            reread = research_node(
                EVIDENCE_STATEMENT_CAPABILITY,
                [str(parsed["node_id"])],
                {"gap": gap_sha256, "strategy": "reinspect_existing_fulltext"},
                state="ready",
            )
            if str(reread["node_id"]) not in nodes:
                continuations.append(reread)
        return CapabilityReduction(
            node_states=tuple(node_states),
            continuations=tuple(continuations),
            invalidation_candidates=(node_id,),
            pivot_candidate={
                "pivot_kind": "evidence_gap",
                "pivot_node_id": node_id,
                "resolution_reason_code": "targeted_evidence_query_added",
            },
        )

    def prepare_invocation(
        self,
        context: CapabilityRoutingContext,
        node: Mapping[str, object],
        *, relation_version: str | None = None,
    ) -> Mapping[str, object]:
        capability_id = str(node["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError("Evidence coordinator does not own capability.")
        store = _validated_store(context)
        by_node = outputs_by_node(store)
        node_id = str(node["node_id"])

        def dependency(capability: str, output: str) -> object:
            return self._dependency_output(
                plan=context.plan,
                node=node,
                by_node=by_node,
                capability_id=capability_id,
                dependency_capability=capability,
                output_name=output,
            )

        if capability_id == EVIDENCE_QUERY_CAPABILITY:
            focus_sha256 = str(
                dependency(ATOM_FOCUS_CAPABILITY, "focus_portfolio_sha256")
            )
            from .research_evidence_contracts import validate_atom_focus_portfolio
            focus = validate_atom_focus_portfolio(
                _workspace_read_json(context, focus_sha256)
            )
            return {
                "atom_set_sha256": str(focus["atom_set_sha256"]),
                "focus_portfolio_sha256": focus_sha256,
            }
        if capability_id == EVIDENCE_STATEMENT_CAPABILITY:
            # Selected supplemental reads already carry only their selected
            # parse dependency. Initial extraction carries the complete pool.
            parsed_sources = sorted({str(by_node[item["node_id"]]["parsed_index_sha256"])
                for item in context.plan["nodes"] if item["node_id"] in node["dependencies"]
                and item["capability_id"] == PDF_PARSE_CAPABILITY and item["state"] == "verified"})
            native = context.store.view.get("run_control", "current") is not None
            from .evidence_planning import current_gap_sha256
            gap_sha256 = (
                current_gap_sha256(context)
                if node_id.startswith("node-evidence-supplement-")
                else None
            )
            if node_id.startswith(_PROPOSAL_REOPEN_SEARCH_PREFIX):
                from .proposal_consumer import joint
                from .native_proposal_state import proposal_gap_reference
                selected_gap = (proposal_gap_reference(store.view,node_id).sha256 if joint(store.view)
                    else _latest_active_typed_artifact(context,validate_evidence_gap))
                return {
                    "atom_set_sha256": str(
                        latest_output(
                            store, ATOM_EXTRACT_CAPABILITY, "atom_set_sha256"
                        )
                    ),
                    "evidence_plan_sha256": str(
                        latest_output(
                            store,
                            EVIDENCE_QUERY_CAPABILITY,
                            "evidence_plan_sha256",
                        )
                    ),
                    "parsed_index_sha256": str(
                        dependency(PDF_PARSE_CAPABILITY, "parsed_index_sha256")
                    ),
                    "evidence_gap_sha256": selected_gap,
                    **({"parsed_index_sha256s": parsed_sources} if native else {}),
                }
            inputs = {
                "atom_set_sha256": str(
                    latest_output(store, ATOM_EXTRACT_CAPABILITY, "atom_set_sha256")
                ),
                "evidence_plan_sha256": str(
                    dependency(EVIDENCE_QUERY_CAPABILITY, "evidence_plan_sha256")
                    if node_id.startswith("node-evidence-supplement-")
                    else latest_output(
                        store, EVIDENCE_QUERY_CAPABILITY, "evidence_plan_sha256"
                    )
                ),
                "parsed_index_sha256": str(
                    dependency(PDF_PARSE_CAPABILITY, "parsed_index_sha256")
                    if node_id.startswith("node-evidence-supplement-")
                    else latest_output(
                        store, PDF_PARSE_CAPABILITY, "parsed_index_sha256"
                    )
                ),
            }
            if native:
                if not parsed_sources:
                    raise ArtifactValidationError("Native evidence extraction lacks explicit parsed source dependencies.")
                inputs["parsed_index_sha256"] = parsed_sources[0]
                inputs["parsed_index_sha256s"] = parsed_sources
                inputs["evidence_gap_sha256"] = gap_sha256 or ZERO_SHA256
            return inputs
        if capability_id == EVIDENCE_RELATION_CAPABILITY:
            if relation_version not in {None, "v2", "v3", "v4", "v5"}:
                raise ArtifactValidationError("Evidence relation Skill version is unsupported.")
            if (relation_version != "v2"
                    and context.store.view.get("run_control", "current") is not None):
                # Carry the exact extraction binding through this dependency;
                # a later current_gap or unrelated latest plan cannot retarget it.
                producers = [execution for execution in execution_history(store)
                    if execution["skill_invocation"]["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
                    and execution["skill_invocation"]["plan_node_id"] in node["dependencies"]
                    and execution["skill_result"]["status"] == "completed"]
                if len(producers) != 1:
                    raise ArtifactValidationError("Evidence relation review lacks its unique completed extraction dependency.")
                producer = producers[0]
                bound = producer["skill_invocation"]["inputs"]
                return {
                    "atom_set_sha256": str(bound["atom_set_sha256"]),
                    "evidence_plan_sha256": str(bound["evidence_plan_sha256"]),
                    "evidence_gap_sha256": str(bound.get("evidence_gap_sha256", ZERO_SHA256)),
                    "statement_index_sha256": str(producer["skill_result"]["outputs"]["statement_index_sha256"]),
                }
            if node_id.startswith(_PROPOSAL_RECOVERY_RELATION_PREFIX):
                digest = node_id.removeprefix(
                    _PROPOSAL_RECOVERY_RELATION_PREFIX
                )
                if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                    raise ArtifactValidationError(
                        "Proposal recovery relation lacks a bound statement attempt."
                    )
                statement_attempt = _bound_attempt(
                    context,
                    digest=digest,
                    capability_id=EVIDENCE_STATEMENT_CAPABILITY,
                )
                indexes = []
                for reference in statement_attempt["output_artifacts"]:
                    artifact_sha = str(reference["sha256"])
                    try:
                        collection = validate_research_artifact_collection(
                            _workspace_read_json(context, artifact_sha)
                        )
                    except (ArtifactValidationError, OSError):
                        continue
                    if collection["collection_kind"] == "evidence_statements":
                        indexes.append(artifact_sha)
                if len(indexes) != 1:
                    raise ArtifactValidationError(
                        "Proposal recovery relation statement binding is ambiguous."
                    )
                return {
                    "atom_set_sha256": str(
                        latest_output(
                            store, ATOM_EXTRACT_CAPABILITY, "atom_set_sha256"
                        )
                    ),
                    "evidence_plan_sha256": str(
                        latest_output(
                            store,
                            EVIDENCE_QUERY_CAPABILITY,
                            "evidence_plan_sha256",
                        )
                    ),
                    "statement_index_sha256": indexes[0],
                }
            return {
                "atom_set_sha256": str(
                    latest_output(store, ATOM_EXTRACT_CAPABILITY, "atom_set_sha256")
                ),
                "evidence_plan_sha256": str(
                    latest_output(
                        store, EVIDENCE_QUERY_CAPABILITY, "evidence_plan_sha256"
                    )
                ),
                "statement_index_sha256": str(
                    latest_output(
                        store,
                        EVIDENCE_STATEMENT_CAPABILITY,
                        "statement_index_sha256",
                    )
                ),
            }
        if capability_id == EVIDENCE_GRAPH_CAPABILITY:
            return {
                "evidence_plan_sha256": str(
                    latest_output(
                        store,
                        EVIDENCE_QUERY_CAPABILITY,
                        "evidence_plan_sha256",
                    )
                ),
                "focus_portfolio_sha256": str(
                    latest_output(
                        store, ATOM_FOCUS_CAPABILITY, "focus_portfolio_sha256"
                    )
                ),
                "statement_index_sha256": str(
                    latest_output(
                        store,
                        EVIDENCE_STATEMENT_CAPABILITY,
                        "statement_index_sha256",
                    )
                ),
                "relation_index_sha256": str(
                    dependency(EVIDENCE_RELATION_CAPABILITY, "relation_index_sha256")
                ),
                "prior_evidence_graph_sha256": self._prior_output(
                    store, capability_id, node_id, "evidence_graph_sha256"
                ),
            }
        if capability_id == EVIDENCE_COVERAGE_CAPABILITY:
            return {
                "evidence_graph_sha256": str(
                    dependency(EVIDENCE_GRAPH_CAPABILITY, "evidence_graph_sha256")
                ),
                "evidence_plan_sha256": str(
                    latest_output(
                        store, EVIDENCE_QUERY_CAPABILITY, "evidence_plan_sha256"
                    )
                ),
            }
        raise ArtifactValidationError("Evidence capability is unsupported.")


def build_research_coordinator_registry() -> CapabilityCoordinatorRegistry:
    return CapabilityCoordinatorRegistry(
        (
            LiteratureDiscoveryCoordinator(),
            FullTextAtomizationCoordinator(),
            EvidenceGraphCoordinator(),
        ),
        expected_capabilities=sorted(RESEARCH_CAPABILITIES),
    )
