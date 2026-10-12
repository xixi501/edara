"""Material-driven Stage 2 supplementation choices."""
from __future__ import annotations

import json

from .contracts import canonical_json_bytes
from .research_evidence_contracts import validate_evidence_coverage, validate_evidence_gap
from .research_evidence_skills import (
    ATOM_FOCUS_CAPABILITY,
    ATOM_REVIEW_CAPABILITY,
    EVIDENCE_COVERAGE_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY,
    EVIDENCE_STATEMENT_CAPABILITY,
    PDF_PARSE_CAPABILITY,
    QUERY_PLAN_CAPABILITY,
    TOPIC_FRAME_CAPABILITY,
)


CAPABILITIES = frozenset(
    {QUERY_PLAN_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY, ATOM_FOCUS_CAPABILITY}
)

# A missing relation is a scientific limitation, not an unlimited retrieval
# loop.  Count revisions by the semantic gap (atom + required relation), not
# by the content hash: every new graph produces a new gap artifact hash.
MAX_EVIDENCE_GAP_QUERY_REVISIONS = 3
MAX_EVIDENCE_GAP_NO_PROGRESS_INSPECTIONS = 2


def _coverage_accepted_pairs(coverage):
    """Return the accepted atom/relation pairs represented by coverage."""
    return frozenset(
        (str(item["atom_id"]), str(relation))
        for item in coverage["items"]
        for relation in item["accepted_relations"]
    )


def _targeted_facts(workspace, coverage, gap):
    """New source observations for this need, not new graph/receipt identities."""
    from .research_evidence_contracts import (
        validate_evidence_graph, validate_evidence_relation, validate_evidence_statement,
    )
    relevant = {
        'direct_validation': {'supports', 'contradicts', 'bounds'},
        'extension_transfer': {'extends', 'contradicts', 'bounds'},
        'boundary_condition': {'bounds'},
        'conflict_failure': {'contradicts'},
    }[gap['required_relation']]
    graph = validate_evidence_graph(workspace.read_json(coverage['graph_sha256']))
    facts = set()
    for sha in graph['accepted_relation_sha256']:
        relation = validate_evidence_relation(workspace.read_json(sha))
        if (relation['status'] != 'accepted' or relation['target_atom_id'] != gap['atom_id']
                or relation['relation'] not in relevant):
            continue
        statement = validate_evidence_statement(workspace.read_json(relation['statement_sha256']))
        facts.add((statement['document_text_sha256'], statement['char_start'], statement['char_end'],
            statement['quote_sha256'], relation['target_atom_id'], relation['relation'], relation['requested_need']))
    return facts


def evidence_gap_query_revision_count(context, gap):
    """Return completed supplemental query plans for the current gap."""

    key = (str(gap["atom_id"]), str(gap["required_relation"]))
    count = 0
    for execution in _supplementation_history(context):
        call = execution["skill_invocation"]
        result = execution["skill_result"]
        if (call["capability_id"] != QUERY_PLAN_CAPABILITY
                or result["status"] != "completed"):
            continue
        bound = call.get("inputs", {}).get("evidence_gap_sha256")
        if not bound or bound == "0" * 64:
            continue
        prior = validate_evidence_gap(context.workspace.read_json(str(bound)))
        if (str(prior["atom_id"]), str(prior["required_relation"])) == key:
            count += 1
    return count


def _supplementation_history(context):
    """A real replacement focus/plan starts a new need; prose changes do not."""
    from .condition_aware_proposal import composition_enabled
    from .research_capability_routing import execution_history
    history = execution_history(context.store)
    if composition_enabled(getattr(context.store, 'view', None)):
        for index in range(len(history) - 1, -1, -1):
            execution = history[index]
            if (execution['skill_result']['status'] == 'completed'
                    and execution['skill_invocation']['capability_id']
                    in {ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY}):
                return history[index + 1:]
    return history


def evidence_gap_query_revision_available(context, gap):
    return evidence_gap_query_revision_count(context, gap) < MAX_EVIDENCE_GAP_QUERY_REVISIONS


def supplementation_exhausted(context):
    """Bound repeated unresolved coverage as well as query-only loops."""
    from .policy_evidence_need import developing_pending
    if developing_pending(context.store.view):
        return False

    from .condition_aware_proposal import composition_enabled
    targeted = composition_enabled(context.store.view)
    gap = current_gap(context) if targeted else None
    if targeted and gap is None:
        return False
    best_accepted = set()
    no_progress = 0
    for execution in _supplementation_history(context):
        call, result = execution["skill_invocation"], execution["skill_result"]
        if (call["capability_id"] != EVIDENCE_COVERAGE_CAPABILITY
                or result["status"] != "completed"):
            continue
        coverage = validate_evidence_coverage(
            context.workspace.read_json(result["outputs"]["coverage_sha256"])
        )
        if targeted and not any(item['atom_id'] == gap['atom_id']
                and gap['required_relation'] in item['required_relations'] for item in coverage['items']):
            continue
        accepted = (_targeted_facts(context.workspace, coverage, gap) if targeted
                    else _coverage_accepted_pairs(coverage))
        if accepted - best_accepted:
            best_accepted.update(accepted)
            no_progress = 0
        else:
            no_progress += 1
    if no_progress >= MAX_EVIDENCE_GAP_NO_PROGRESS_INSPECTIONS:
        return True

    gap = gap if targeted else current_gap(context)
    if gap is None:
        return False
    return not evidence_gap_query_revision_available(context, gap)


def _current_implementation(context):
    manifest = getattr(context.store, 'source_manifest', None)
    if manifest is None:
        return False
    from .runtime import package_sources
    # Replay saved menus with their original implementation semantics.
    return manifest.get('package_sources', {}).get('agent/evidence_planning.py') in {package_sources()['agent/evidence_planning.py'],
        'e203f6817fd492f45216c1a1c406ff27a0319e3948a0cff315ba4b46fca6e886',
        '978e3026ef59a543424f35f8d9a5a01aec754180fd6ada0cffc70b0b4047357f'}


def _latest_gap(context):
    """Return the latest unresolved coverage gap and its content hash."""

    from .research_capability_routing import execution_history

    current_source = _current_implementation(context)
    for execution in reversed(execution_history(context.store)):
        call = execution["skill_invocation"]
        result = execution["skill_result"]
        # Coverage from before a replacement focus/plan cannot describe its needs.
        if (current_source and result["status"] == "completed"
                and call["capability_id"] in {ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY}):
            return None
        if (call['plan_node_id'].startswith('node-proposal-request-evidence-')
                and result['status'] == 'completed'
                and any(n['node_id'] == call['plan_node_id'] and n['state'] == 'verified'
                        for n in context.plan['nodes'])):
            gap_sha = call['inputs']['evidence_gap_sha256']
            return gap_sha, validate_evidence_gap(context.workspace.read_json(gap_sha))
        if (
            call["capability_id"] == EVIDENCE_COVERAGE_CAPABILITY
            and result["status"] == "completed"
            and int(result["outputs"]["open_gap_count"]) > 0
        ):
            gaps = [
                (
                    gap_sha,
                    validate_evidence_gap(context.workspace.read_json(gap_sha)),
                )
                for gap_sha in context.workspace.read_json(
                    result["outputs"]["coverage_sha256"]
                )["open_gap_sha256"]
            ]
            if not gaps:
                return None
            return min(
                gaps,
                key=lambda item: (
                    str(item[1]["atom_id"]),
                    str(item[1]["required_relation"]),
                    item[0],
                ),
            )
        if (
            call["capability_id"] == EVIDENCE_COVERAGE_CAPABILITY
            and result["status"] == "completed"
        ):
            return None
    return None


def current_gap(context):
    latest = _latest_gap(context)
    return None if latest is None else latest[1]


def current_gap_sha256(context):
    latest = _latest_gap(context)
    return None if latest is None else latest[0]


def active_supplementation(context):
    if context.store.view.get("run_control", "current") is None:
        return False
    if any(
        node["state"] in {"ready", "pending"} for node in context.plan["nodes"]
    ):
        return False
    return current_gap(context) is not None


def _statement_exhausted(context, node):
    """Use the execution guard on the actual inputs, not Policy intent wording."""
    manifest = getattr(context.store, 'source_manifest', None) or {}
    # The previous implementation already filtered exhausted statements.
    prior_filter = manifest.get('package_sources', {}).get('agent/evidence_planning.py') in {'3d159eb491fd7e4454389774df6a1e4578d7b199ab34f234095a3e92ade2d7f6',
        '978e3026ef59a543424f35f8d9a5a01aec754180fd6ada0cffc70b0b4047357f'}
    if not (_current_implementation(context) or prior_filter):
        return False
    from .research_capability_routing import EvidenceGraphCoordinator
    from .stage_checkpoints import effective_skill_specs
    from .skill_contracts import canonical_sha256
    from .output_feedback import exhausted_feedback, exhausted_operation
    view = context.store.view
    spec = next(s for s in effective_skill_specs(view)
                if s['capability_id'] == EVIDENCE_STATEMENT_CAPABILITY)
    invocation = dict(invocation_id=node['node_id'], capability_id=EVIDENCE_STATEMENT_CAPABILITY,
                      skill_spec_sha256=canonical_sha256(spec),
                      inputs=EvidenceGraphCoordinator().prepare_invocation(context, node))
    from .scientific_action_progress import repeated
    from .condition_aware_proposal import composition_enabled
    bound = composition_enabled(view)
    if bound:
        invocation['source_state_ref'] = view.state_ref.as_dict()
    return (repeated(view, EVIDENCE_STATEMENT_CAPABILITY, invocation['inputs'],
                    invocation=invocation if bound else None) is not None
            or exhausted_feedback(view, invocation) is not None
            or exhausted_operation(view, invocation) is not None)

def choices(context):
    """Offer concrete gap/material bindings without scheduling a route."""

    if not active_supplementation(context):
        return []
    from .research_capability_routing import outputs_by_node, research_node
    from .discovery_planning import proposal_recovery_nodes, active_discovery, choices as discovery_choices
    from .research_evidence_skills import FULLTEXT_ACQUIRE_CAPABILITY

    recovery = proposal_recovery_nodes(context.plan)
    recovery_choices = []
    if recovery:
        if active_discovery(context.plan):
            recovery_choices = discovery_choices(context, after_shortlist=True)
        else:
            from .atomization_planning import choices as atomization_choices
            recovery_choices = [choice for choice in atomization_choices(context, supplement=True)
                                if choice['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY]

    plan = context.plan
    outputs = outputs_by_node(context.store)
    nodes = {node["node_id"]: node for node in plan["nodes"]}
    active = {
        key: node
        for key, node in nodes.items()
        if node["state"] == "verified"
    }
    latest = _latest_gap(context)
    assert latest is not None
    gap_sha, gap = latest
    focus_nodes = [
        key
        for key, node in active.items()
        if node["capability_id"] == ATOM_FOCUS_CAPABILITY
    ]
    focus_node = focus_nodes[-1] if focus_nodes else None
    if focus_node is None:
        return []
    focus_sha = outputs[focus_node]["focus_portfolio_sha256"]
    evidence_query_nodes = [
        key
        for key, node in active.items()
        if node["capability_id"] == EVIDENCE_QUERY_CAPABILITY
    ]
    evidence_query_node = (
        evidence_query_nodes[-1] if evidence_query_nodes else None
    )
    topic_nodes = [
        key
        for key, node in active.items()
        if node["capability_id"] == TOPIC_FRAME_CAPABILITY
    ]
    topic_node = topic_nodes[-1] if topic_nodes else None
    offered = recovery_choices

    def add(capability, dependencies, description, materials):
        node = research_node(
            capability,
            dependencies,
            {
                "evidence_revision": plan["revision"],
                "gap_sha256": gap_sha,
                "material_ids": list(materials),
            },
        )
        node["node_id"] = node["node_id"].replace(
            "node-", "node-evidence-supplement-", 1
        )
        fields = {
            key: node[key]
            for key in ("node_id", "capability_id", "dependencies", "state")
        }
        if capability == EVIDENCE_STATEMENT_CAPABILITY and _statement_exhausted(context, fields):
            return
        offered.append(
            {
                "action_type": "propose_plan_delta",
                "capability_id": capability,
                "plan_node_id": node["node_id"],
                "description": description
                + "\n<node>\n"
                + canonical_json_bytes(fields).decode().strip()
                + "\n</node>\n<materials>\n"
                + json.dumps(list(materials))
                + "\n</materials>",
            }
        )

    compact_gap = json.dumps(
        {
            "atom_id": gap["atom_id"],
            "required_relation": gap["required_relation"],
            "description": gap["description"],
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )
    from .policy_evidence_need import query_available
    if query_available(context.store.view) and evidence_gap_query_revision_available(context, gap):
        add(
            QUERY_PLAN_CAPABILITY,
            sorted({node for node in (topic_node, focus_node) if node is not None}
                   | {key for key in recovery if nodes[key]['capability_id'] == QUERY_PLAN_CAPABILITY}),
            "Search for new literature that directly addresses this reviewed coverage gap: "
            + compact_gap,
            ["gap:" + gap_sha],
        )
    for key, node in active.items():
        if node["capability_id"] != PDF_PARSE_CAPABILITY:
            continue
        parsed_sha = outputs[key]["parsed_index_sha256"]
        papers = [context.workspace.read_json(sha)
                  for sha in context.workspace.read_json(parsed_sha)["items"]]
        sources = [{"candidate_id": paper["candidate_id"], "status": paper["status"],
                    "sections": sorted({chunk["section"] for chunk in
                        context.workspace.read_json(paper["chunk_index_sha256"])["chunks"]})
                    if paper["status"] == "parsed" else []}
                   for paper in papers]
        add(
            EVIDENCE_STATEMENT_CAPABILITY,
            sorted({node for node in (key, evidence_query_node) if node is not None}
                   | {item for item in recovery if nodes[item]['capability_id'] == QUERY_PLAN_CAPABILITY}),
            "Reinspect this already parsed source collection and revise source-bound statements for the gap: "
            + compact_gap + " Sources: "
            + json.dumps(sources, ensure_ascii=True, separators=(",", ":")),
            ["gap:" + gap_sha, "parsed:" + parsed_sha],
        )

    current_focus = context.workspace.read_json(str(focus_sha))
    current_atoms = set(current_focus["core"] + current_focus["supporting"])
    for key, node in active.items():
        if node["capability_id"] != ATOM_REVIEW_CAPABILITY:
            continue
        review = context.workspace.read_json(outputs[key]["atom_review_sha256"])
        atoms = context.workspace.read_json(review["atom_set_sha256"])["atoms"]
        accepted = {
            item["atom_id"]
            for item in review["items"]
            if item["verdict"] == "accepted"
        }
        for atom in atoms:
            atom_id = atom["atom_id"]
            if atom_id not in accepted or atom_id in current_atoms:
                continue
            technical = atom["technical_atom"]
            add(
                ATOM_FOCUS_CAPABILITY,
                [key],
                "Choose this independently reviewed atom as a replacement focus when the current claim is not supportable: "
                + json.dumps(
                    {
                        "atom_id": atom_id,
                        "role": technical["atom_role"],
                        "mechanism": technical["mechanism"],
                        "condition": technical["condition"],
                    },
                    ensure_ascii=True,
                    separators=(",", ":"),
                ),
                ["gap:" + gap_sha, "atom:" + atom_id],
            )
    return [
        option
        for option in offered
        if option["capability_id"] in context.task_root["allowed_capabilities"]
    ]
