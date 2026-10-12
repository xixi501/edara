from __future__ import annotations

from dataclasses import replace
from edara.errors import ArtifactValidationError

from .contracts import _validate_result, canonical_json_bytes
from .execution_state import prepare_skill_execution_batch, validate_execution_record, validate_prepared_skill
from .research_capability_routing import RESEARCH_PRIMARY_OUTPUT
from .proposal_capability_routing import PROPOSAL_PRIMARY_OUTPUT
from .research_evidence_contracts import validate_literature_search_receipt_v2
from .research_evidence_skills import SEARCH_CAPABILITY, SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY, ATOM_EXTRACT_CAPABILITY, ATOM_REVIEW_CAPABILITY, ATOM_FOCUS_CAPABILITY, EVIDENCE_RELATION_CAPABILITY, EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY, QUERY_PLAN_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY, PASSAGE_RANK_CAPABILITY
from .research_workspace_v2 import ResearchArtifactReadView
from .research_pivot_state import PIVOT_CODEC, derive_research_pivot
from .skill_contracts import canonical_sha256, validate_skill_result
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateStoreError, StateUpdate
from .output_feedback import CODEC as FEEDBACK_CODEC
from .output_composition import CODEC as COMPOSITION_CODEC, NORMALIZED_CODEC, SCOPED_CODEC, REUSE_CODEC, DOCUMENT_REUSE_CODEC, ID_REUSE_CODEC

ATTEMPT_SCHEMA = "edara.agent-research-attempt/v2"


def supersede_competing_routes(nodes, *, capability, node_id):
    competing = {QUERY_PLAN_CAPABILITY: {EVIDENCE_STATEMENT_CAPABILITY, PASSAGE_RANK_CAPABILITY, SEARCH_CAPABILITY},
        EVIDENCE_STATEMENT_CAPABILITY: {QUERY_PLAN_CAPABILITY}, PASSAGE_RANK_CAPABILITY: {QUERY_PLAN_CAPABILITY},
        SEARCH_CAPABILITY: {QUERY_PLAN_CAPABILITY}}
    retired = {key for key, node in nodes.items() if key != node_id and node["state"] == "ready"
               and node["capability_id"] in competing.get(capability, set())}
    from .proposal_capability_routing import (REQUEST_EVIDENCE_PREFIX,REOPEN_SEARCH_PREFIX,NARROW_PREFIX,
                                             SWITCH_PREFIX,ACQUIRE_PREFIX,HARD_BLOCK_PREFIX)
    recovery = (REQUEST_EVIDENCE_PREFIX,REOPEN_SEARCH_PREFIX,NARROW_PREFIX,SWITCH_PREFIX,ACQUIRE_PREFIX,HARD_BLOCK_PREFIX)
    if node_id.startswith(recovery):
        retired.update(key for key,node in nodes.items() if key != node_id and node['state']=='ready'
                       and key.startswith(recovery))
    while True:
        descendants = {key for key, node in nodes.items() if node["state"] not in {"invalidated", "superseded"}
                       and retired.intersection(node["dependencies"])}
        if descendants <= retired:
            break
        retired.update(descendants)
    for key in retired:
        nodes[key]["state"] = "superseded"


def assess_research_result(capability, result, read_json, *, discovery=False):
    """Preserve the existing W11 resource, revision and evidence-gap meanings."""
    if result['status'] != 'completed':
        return dict(failed=True, provider_fault=False, screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state='rejected' if result['failure_class']=='plan_error' else result['status'], failure_class=result['failure_class'],
                        outcome='not_assessed', reason_code=result['reason_code'])))
    outputs = result["outputs"]
    if capability.startswith('science.') and outputs.get('passed') is not True:
        return dict(failed=True,provider_fault=False,screen_revision=False,evidence_gap=False,
            result=_validate_result(dict(state='rejected',failure_class='gate_rejected',outcome='not_assessed',reason_code='scientific_feasibility_requires_action')))
    if capability.startswith(('preparation.','resource.')) and outputs.get('passed') is not True:
        return dict(failed=True,provider_fault=False,screen_revision=False,evidence_gap=False,
            result=_validate_result(dict(state='rejected',failure_class='gate_rejected',outcome='not_assessed',reason_code='preparation_validation_failed')))
    if capability == ATOM_EXTRACT_CAPABILITY:
        from .research_evidence_contracts import validate_atom_assignment_bindings
        atoms = read_json(outputs['atom_set_sha256'])
        validate_atom_assignment_bindings(atoms, read_json(atoms['extraction_plan_sha256']), read_json)
    if capability == QUERY_PLAN_CAPABILITY and outputs['query_count'] == 0 and result.get('reason_code') == 'inconclusive_provider':
        return dict(failed=False, provider_fault=False, screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state='completed', failure_class=None,
                        outcome='inconclusive', reason_code='inconclusive_provider')))
    if capability == QUERY_PLAN_CAPABILITY and outputs['query_count'] == 0:
        return dict(failed=True, provider_fault=False, screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state='rejected', failure_class='plan_error',
                        outcome='not_assessed', reason_code='query_plan_no_new_queries')))
    if discovery and capability == ATOM_EXTRACT_CAPABILITY and outputs['atom_count'] == 0:
        return dict(failed=False, provider_fault=False, screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state='completed',failure_class=None,outcome='not_assessed',
                                                 reason_code='no_source_bound_atoms')))
    if discovery and capability == ATOM_REVIEW_CAPABILITY and outputs['accepted_count'] == 0:
        return dict(failed=True, provider_fault=False, screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state='rejected', failure_class='plan_error', outcome='not_assessed',
                                                 reason_code='atom_review_requires_research_decision')))
    if discovery and capability in {SEARCH_CAPABILITY, SCREEN_CAPABILITY}:
        empty = int(outputs['candidate_count' if capability == SEARCH_CAPABILITY else 'accepted_count']) == 0
        failure = None
        state, reason = 'completed', 'screening_feedback_recorded'
        provider_fault = False
        query_revision = False
        if capability == SEARCH_CAPABILITY:
            receipt = validate_literature_search_receipt_v2(read_json(outputs['search_receipt_sha256']))
            attempts = receipt['provider_attempts']
            has_unavailable = any(p['status'] == 'unavailable' for p in attempts)
            has_zero = any(p['status'] == 'zero_results' for p in attempts)
            all_provider_inconclusive = (
                receipt['status'] == 'inconclusive_provider'
                and not receipt['validation_injected']
                and attempts
                and all(p['status'] == 'unavailable' for p in attempts)
            )
            mixed_provider_inconclusive = (
                receipt['status'] == 'inconclusive_provider'
                and not receipt['validation_injected']
                and not all_provider_inconclusive
            )
            if all_provider_inconclusive:
                from .retrieval_availability import terminal_decision
                if result.get('output_artifact_sha256') and terminal_decision(result, read_json) is None:
                    raise ArtifactValidationError(
                        'Inconclusive provider search lacks its complete availability decision.'
                    )
            reason = ('search_candidates_available' if not empty else
                      'inconclusive_provider' if (all_provider_inconclusive or mixed_provider_inconclusive) else
                      'search_provider_unavailable_requires_retry' if has_unavailable else
                      'search_zero_results_requires_query_revision' if has_zero else
                      'search_providers_failed')
            if empty:
                if all_provider_inconclusive or mixed_provider_inconclusive:
                    state, failure, provider_fault = 'completed', None, False
                elif has_unavailable:
                    state, failure, provider_fault = 'failed', 'resource_unavailable', True
                else:
                    state, failure, query_revision = 'rejected', 'plan_error', True
        elif not any(i['verdict'] in {'accepted','support_only'} for i in read_json(outputs['review_sha256'])['items']):
            state, failure, reason = 'rejected', 'plan_error', 'screening_requires_research_decision'
        # Failure remains a failed attempt. A later Policy choice supersedes the
        # unavailable execution node; it never rewrites its receipt or verdict.
        return dict(failed=state != 'completed' and not provider_fault,
                    provider_fault=provider_fault, query_revision=query_revision,
                    screen_revision=False, evidence_gap=False,
                    result=_validate_result(dict(state=state, failure_class=failure,
                        outcome='not_assessed', reason_code=reason)))
    provider_fault = capability == SEARCH_CAPABILITY and bool(validate_literature_search_receipt_v2(
        read_json(outputs["search_receipt_sha256"]))["validation_injected"])
    screen_revision = capability == SCREEN_CAPABILITY and int(outputs["revision_count"]) > 0
    evidence_gap = capability == EVIDENCE_COVERAGE_CAPABILITY and int(outputs["open_gap_count"]) > 0
    checks = {
        SEARCH_CAPABILITY: "candidate_count", SCREEN_CAPABILITY: "accepted_count",
        SHORTLIST_VERIFY_CAPABILITY: "readable_count", FULLTEXT_ACQUIRE_CAPABILITY: "acquired_count",
        PDF_PARSE_CAPABILITY: "parsed_count", ATOM_EXTRACT_CAPABILITY: "atom_count",
        ATOM_REVIEW_CAPABILITY: "accepted_count", ATOM_FOCUS_CAPABILITY: "core_count",
        EVIDENCE_GRAPH_CAPABILITY: "accepted_relation_count",
    }
    if (capability == EVIDENCE_RELATION_CAPABILITY
            and result.get("reason_code") == "no_statement_candidates_to_review"):
        return {"failed": False, "provider_fault": False, "query_revision": False,
                "screen_revision": False, "evidence_gap": False,
                "result": _validate_result({"state": "completed", "failure_class": None,
                    "outcome": "inconclusive", "reason_code": "no_statement_candidates_to_review"})}
    # A completed independent review may legitimately find that every
    # relation is insufficient.  That is a scientific inconclusive result,
    # not a provider or execution failure.
    if (capability in {ATOM_REVIEW_CAPABILITY, EVIDENCE_RELATION_CAPABILITY}
            and int(outputs.get("accepted_count", 0)) == 0
            and result.get("outcome") == "inconclusive"):
        return {"failed": False, "provider_fault": False, "query_revision": False,
                "screen_revision": False, "evidence_gap": False,
                "result": _validate_result({"state": "completed", "failure_class": None,
                    "outcome": "inconclusive", "reason_code": "all_review_relations_insufficient"})}
    if (capability == EVIDENCE_GRAPH_CAPABILITY
            and int(outputs.get("accepted_relation_count", 0)) == 0
            and result.get("outcome") == "inconclusive"):
        return {"failed": False, "provider_fault": False, "query_revision": False,
                "screen_revision": False, "evidence_gap": False,
                "result": _validate_result({"state": "completed", "failure_class": None,
                    "outcome": "inconclusive", "reason_code": "all_review_relations_insufficient"})}
    incomplete = capability in checks and int(outputs[checks[capability]]) < 1
    failure_class = "resource_unavailable"
    if incomplete and capability == PDF_PARSE_CAPABILITY:
        # Preserve the parser's structured observation.  A child import or
        # runtime mismatch is an environment defect; a document conversion
        # failure remains a resource/content failure and can be routed by
        # Policy without pretending the source was scientifically assessed.
        try:
            parsed_index = read_json(outputs['parsed_index_sha256'])
            papers = [read_json(ref) for ref in parsed_index['items']]
            errors = {str(paper.get('error_code') or '') for paper in papers
                      if paper.get('status') in {'failed', 'unavailable'}}
        except (KeyError, TypeError, ValueError, ArtifactValidationError):
            errors = set()
        environment_errors = {'parser_process_failed', 'dependency_missing',
                              'resources_missing', 'parser_process_invalid_result'}
        if errors and errors <= environment_errors:
            failure_class = 'environment_failure'
        elif any(error.startswith('parser_process_invalid_result:') for error in errors):
            failure_class = 'harness_failure'
    failed = incomplete and not screen_revision and not provider_fault
    if failed or provider_fault:
        state, failure, outcome = "failed", failure_class, "not_assessed"
    elif evidence_gap or screen_revision:
        state, failure, outcome = "rejected", "plan_error", "not_assessed"
    else:
        state, failure, outcome = "completed", None, result["outcome"]
    reason = ("research_evidence_capability_incomplete" if failed else
              "evidence_coverage_gap_requires_plan_revision" if evidence_gap else
              "screening_revision_requires_query_repair" if screen_revision else
              "provider_unavailable_requires_route_choice" if provider_fault else result["reason_code"])
    return {"failed": failed, "provider_fault": provider_fault, "query_revision": False,
            "screen_revision": screen_revision,
            "evidence_gap": evidence_gap, "result": _validate_result({"state": state, "failure_class": failure,
                "outcome": outcome, "reason_code": reason})}


def validate_research_attempt(value):
    from .contracts import _created_at, _identifier, _revision
    from .store_v2 import StateRef

    fields = {"schema_version", "attempt_id", "attempt_index", "created_at", "plan_node_id",
              "action_type", "source_state_ref", "source_execution", "result", "output_artifacts", "verifier"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != ATTEMPT_SCHEMA:
        raise StateStoreError("Native research attempt fields differ.")
    for field in ("attempt_id", "plan_node_id", "action_type"):
        _identifier(value[field], field)
    _revision(value["attempt_index"], "Attempt index")
    _created_at(value["created_at"], "Attempt time")
    StateRef.parse(value["source_state_ref"])
    if ObjectRef.parse(value["source_execution"]).kind != "skill_execution":
        raise StateStoreError("Research attempt lacks its durable execution.")
    _validate_result(value["result"])
    if not isinstance(value["output_artifacts"], list):
        raise StateStoreError("Research attempt outputs must be references.")
    for ref in value["output_artifacts"]:
        ObjectRef.parse(ref)
    verifier = value["verifier"]
    if (not isinstance(verifier, dict) or set(verifier) != {"status", "artifact"}
            or verifier["status"] not in {"verified", "not_run"}
            or (verifier["status"] == "not_run") != (verifier["artifact"] is None)):
        raise StateStoreError("Research attempt verifier differs.")
    if verifier["artifact"] is not None:
        ObjectRef.parse(verifier["artifact"])
    if value["attempt_id"] != "research-attempt-" + canonical_sha256(
            {key: item for key, item in value.items() if key != "attempt_id"}):
        raise StateStoreError("Research attempt identity is not content-derived.")
    return value


RESEARCH_EXECUTION_CODECS = (ObjectCodec("action_attempt", ATTEMPT_SCHEMA, validate_research_attempt, "artifact_json"), PIVOT_CODEC, FEEDBACK_CODEC, COMPOSITION_CODEC, NORMALIZED_CODEC, SCOPED_CODEC, REUSE_CODEC, DOCUMENT_REUSE_CODEC, ID_REUSE_CODEC)


def reduce_research_plan(view, execution_ref, output_refs):
    """Use existing coordinators against the fixed source, then apply their delta."""
    from .native_routing import native_routing_context
    from .plan_state import read_plan
    from .research_kernel import native_kernel

    execution = view.read_object(execution_ref)
    prepared = view.read_object(ObjectRef.parse(execution["prepared_ref"]))
    call, result = prepared["invocation"], execution["skill_result"]
    refs = tuple(ref for ref in output_refs if ref.sha256 in result["output_artifact_sha256"])
    context = native_routing_context(view, staged_refs=tuple(ref for ref in refs if ref.kind == "research_artifact"))
    from .discovery_planning import active_discovery
    from .atomization_planning import active_atomization
    discovery = view.get('run_control', 'current') is not None and (active_discovery(context.plan) or active_atomization(context.plan, source=view))
    assessment = assess_research_result(call["capability_id"], result, context.workspace.read_json, discovery=discovery)
    nodes = {node["node_id"]: dict(node) for node in read_plan(view)["nodes"]}
    node_id, capability = call["plan_node_id"], call["capability_id"]
    nodes[node_id]["state"] = "failed" if assessment["failed"] or (discovery and assessment["provider_fault"]) else "verified"
    kernel = native_kernel(view)
    pivot = None
    reduction = None
    if discovery and (assessment["provider_fault"] or assessment.get("query_revision")):
        # Keep the failed attempt and its per-provider receipt.  Discovery
        # choices expose retry and query revision; only Policy schedules either.
        # A ready retry here would suppress the alternative research choices.
        pass
    elif not assessment["failed"]:
        if not discovery:
            supersede_competing_routes(nodes, capability=capability, node_id=node_id)
        pending = list(nodes[node_id]['dependencies'])
        supplement_prefixes = ('node-evidence-supplement-', 'node-human-supplement-', 'node-policy-supplement-')
        supplement_lineage = node_id.startswith(supplement_prefixes)
        while pending and not supplement_lineage:
            dependency_id = pending.pop()
            supplement_lineage = dependency_id.startswith(supplement_prefixes)
            pending.extend(nodes[dependency_id]['dependencies'])
        # A supplemental graph replaces the current projection even while
        # discovery is active. Its prior graph and attempts remain immutable.
        if (supplement_lineage
                and capability in {EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY}):
            for key, prior in nodes.items():
                if (key != node_id and prior['state'] == 'verified'
                        and prior['capability_id'] == capability):
                    prior['state'] = 'superseded'
        reduction = kernel.reduce_native_execution(view=view, invocation_id=call["invocation_id"],
                                                   result=result, output_refs=refs)
        for node in reduction.continuations:
            nodes.setdefault(node["node_id"], dict(node))
        for key, state in reduction.node_states:
            nodes[key]['state'] = state
        owner = kernel.coordinator_for(context, capability)
        from .native_proposal_state import proposal_pivot
        pivot = proposal_pivot(context, call=call, result=result,
                               attempt_sha256=canonical_sha256(_derive_attempt(view, execution_ref, output_refs)))
        if pivot is not None:
            # Its continuations replace the ordinary next-stage drafts for the
            # selected recovery, rather than creating two simultaneous routes.
            for node in reduction.continuations:
                if view.reference('plan_nodes', node['node_id']) is None:
                    nodes.pop(node['node_id'], None)
        elif assessment["evidence_gap"]:
            pivot = owner.evidence_gap_reduction(context, node_id=node_id, gap_sha256=result["outputs"]["first_gap_sha256"])
        elif assessment["screen_revision"]:
            pivot = owner.screen_revision_reduction(context, node_id=node_id, review_sha256=result["outputs"]["review_sha256"])
        elif assessment["provider_fault"]:
            pivot = owner.provider_fault_reduction(context, node_id=node_id,
                                                   fault_sha256=result["outputs"]["search_receipt_sha256"])
        if pivot is not None:
            for key, state in pivot.node_states:
                nodes[key]["state"] = state
            for node in pivot.continuations:
                nodes.setdefault(node["node_id"], dict(node))
    from .policy_evidence_need import terminal_result
    terminal = terminal_result(view, node_id=node_id, capability=capability, result=result, output_refs=output_refs)
    if terminal is not None and not terminal['evidence_refs']:
        from .task_control import research_request_for_lineage
        request = research_request_for_lineage(view, node_id)
        for key, current in nodes.items():
            owner = research_request_for_lineage(view, key)
            if owner is not None and owner['request_id'] == request['request_id']:
                current['state'] = 'superseded'
    from .research_revision import derive_outcome, supplement_impact
    impact = supplement_impact(view, {'skill_invocation': call, 'skill_result': result},output_refs=output_refs)
    if impact is not None:
        for key in impact['invalidated_nodes']:
            nodes[key]['state'] = 'invalidated'
    revision = derive_outcome(view, execution_ref, output_refs=output_refs)
    if revision is not None:
        for key in revision['impact']['invalidated_nodes']:
            if key != node_id:
                nodes[key]['state'] = 'invalidated'
    from .research_impact import invalidate_pending_dependencies
    invalidate_pending_dependencies(nodes)
    if pivot is not None and pivot.invalidation_candidates:
        # The pivot validator compares against nodes that become invalid in
        # this transition only.  Coordinator candidates may include nodes
        # already invalidated by an earlier pivot, so remove those historical
        # entries before persisting the new pivot.
        prior_nodes = read_plan(view)["nodes"]
        prior_states = {item["node_id"]: item["state"] for item in prior_nodes}
        # Recompute from the final reduced graph rather than the loop's last
        # intermediate ``invalid`` set.  Proposal continuations can add or
        # supersede nodes while the closure is being propagated; only nodes
        # that are actually invalidated in the final graph belong in the
        # persisted pivot.
        newly_invalidated = {
            key for key, item in nodes.items()
            if item["state"] == "invalidated"
            and prior_states.get(key) != "invalidated"
        }
        pivot = replace(
            pivot,
            invalidation_candidates=tuple(sorted(newly_invalidated)),
        )
    for node in nodes.values():
        if node["state"] == "pending" and all(nodes[key]["state"] == "verified" for key in node["dependencies"]):
            node["state"] = "ready"
    return [nodes[key] for key in sorted(nodes)], pivot


def _audit_model_consumption(view, batch, execution_ref):
    import hashlib
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .research_contracts import (RESEARCH_MODEL_CALL_SCHEMA_V2, audit_research_model_execution_usage,
                                     validate_research_model_call)

    execution = view.read_object(execution_ref)
    prepared = view.read_object(ObjectRef.parse(execution["prepared_ref"]))
    invocation = prepared["invocation"]["invocation_id"]
    result = execution["skill_result"]
    research_usage = dict(result['usage'])
    if result['reason_code'] == 'scientific_action_not_executed_unchanged_materials':
        from .scientific_action_progress import repeated, exclusion, EXCLUSION_SCHEMA
        call = prepared['invocation']
        prior = repeated(view, call['capability_id'], call['inputs'], invocation=call)
        records = [view.read_object(ref) for ref in batch.audit_refs if ref.object_schema == EXCLUSION_SCHEMA]
        if prior is None or records != [exclusion(call, prior)]:
            raise StateStoreError('Scientific action exclusion lacks its actual prior execution.')
    from .proposal_composition_audit import audit_composition
    proposal_recoveries = audit_composition(view, batch, prepared, result)
    from .proposal_condition_runtime import audit_fixed_comparison
    proposal_recoveries |= audit_fixed_comparison(view, batch, prepared, result)
    if (prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']) in {('proposal.design.review', 'v3'), ('proposal.design.review', 'v4'), ('proposal.design.review', 'v5'), ('proposal.design.review', 'v6')}:
        from .proposal_review_v3 import audit_recovery_calls
        proposal_recoveries |= audit_recovery_calls(view, batch, prepared, result)
    from .subject_api_skills import CAPABILITY as SUBJECT_CAPABILITY, subject_execution_usage
    if prepared['invocation']['capability_id'] == SUBJECT_CAPABILITY:
        refs = {ref.sha256: ref for ref in batch.audit_refs}
        collection = view.read_object(refs[result['outputs']['collection_sha256']])
        subject_usage = subject_execution_usage(view, prepared['invocation'], collection,
            execution_card=view.read_object(refs[prepared['invocation']['inputs']['execution_card_sha256']]))
        if result['usage'] != subject_usage:
            raise StateStoreError('Subject Skill usage differs from its original journaled calls.')
        research_usage.update(model_calls=0, cost_microusd=0, network_requests=0)
    consumed = {update.key: view.read_object(update.value) for update in batch.updates
                if update.collection == "model_calls"}
    calls = {}
    from .output_context import consumed_calls
    managed_calls = consumed_calls(view)
    from .model_recovery import active_calls
    for key, call in active_calls(view):
        request = view.read_object(ObjectRef.parse(call["request_ref"]))
        if request["operation_id"].startswith(invocation + ":model:") and key not in managed_calls:
            calls[key] = (call, request)
    if set(consumed) != set(calls) or len(calls) != research_usage['model_calls']:
        raise StateStoreError("Research execution does not consume exactly its own model calls.")
    feedback = [view.read_object(u.value) for u in batch.updates if u.collection == 'output_feedback']
    diagnostic_receipts = {ObjectRef.parse(ref).sha256 for item in feedback for ref in item['receipt_refs']}
    reused = {ObjectRef.parse(view.read_object(u.value)['receipt_ref']).sha256 for u in batch.updates if u.collection=='output_reuses'}
    from .engineering_repair import seed_for_invocation
    from .proposal_repair_seed import RESPONSE_SEED
    seed = seed_for_invocation(view, prepared['invocation'])
    if seed is not None and seed['schema_version'] != RESPONSE_SEED:
        # audit_composition above independently checks each inherited source.
        # Their receipts stay public; this execution charges only new calls.
        reused |= {entry['row']['receipt_sha256'] for entry in seed['entries']}

    artifacts = {ref.sha256: canonical_json_bytes(view.read_object(ref)) for ref in batch.audit_refs
                 if ref.kind == "research_artifact" and ref.sha256 in (set(result["output_artifact_sha256"]) | diagnostic_receipts) - reused}
    receipts = [validate_research_model_call(view.read_object(ref)) for ref in batch.audit_refs
                if ref.object_schema == RESEARCH_MODEL_CALL_SCHEMA_V2 and ref.sha256 in artifacts]
    tokens = {"input_tokens": 0, "output_tokens": 0}
    for key, (call, request) in calls.items():
        from .evidence_need_context import audit_context
        audit_context(view, prepared, request.get('messages', []), payload=request.get('payload'))
        if call["phase"] != "received" or consumed[key]["phase"] != "committed" or call["usage"] is None:
            raise StateStoreError("Research execution requires confirmed unconsumed model responses.")
        identity = request["model_identity"]
        context = view.read_object(ObjectRef.parse(request["context_ref"]))
        role = {"proposer": "research_proposer", "scientific_reviewer": "research_reviewer"}.get(context["role"])
        from .decisions import PROTOCOL, SERVICE, read_delivery, request_hash, response_hash
        if request.get('protocol') == PROTOCOL:
            from .model_budget_state import read_model_authorization
            setting = read_model_authorization(view)['services'][SERVICE]
            response, _ = read_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
                request=request, usage=call['usage'], setting=setting)
            role, input_hash, output_hash = SERVICE, request_hash(request), response_hash(response)
        else:
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call["response_ref"])),
                                                model_id=identity["model_id"], usage=call["usage"], view=view)
            content = provider_response_content(response,allow_incomplete=result['status']!='completed' or key in proposal_recoveries)
            input_hash, output_hash = research_request_sha256(identity, request["messages"]), hashlib.sha256(content.encode()).hexdigest()
        binding = {"role": role, "configured_model": identity["model_id"], "response_model": response["model"],
            "endpoint_id": identity["provider_endpoint_id"],
            "request_sha256": input_hash,
            "response_sha256": output_hash,
            "input_tokens": call["usage"]["input_tokens"], "output_tokens": call["usage"]["output_tokens"]}
        matches = [receipt for receipt in receipts if all(receipt[field] == value for field, value in binding.items())]
        if len(matches) != 1:
            raise StateStoreError("Research receipt does not bind its original model request and response.")
        receipts.remove(matches[0])
        for field in tokens:
            tokens[field] += call["usage"][field]
    if receipts:
        raise StateStoreError("Research execution contains an unrelated model receipt.")
    from .passage_decisions import audit_selection
    audit_selection(view, batch, prepared, result)
    audit_research_model_execution_usage(artifact_bytes_by_sha256=artifacts,
        skill_usage=research_usage, declared_token_usage=tokens)


def _derive_attempt(view, execution_ref, output_refs):
    execution = validate_execution_record(view.read_object(execution_ref))
    prepared = validate_prepared_skill(view.read_object(ObjectRef.parse(execution["prepared_ref"])))
    call, spec = prepared["invocation"], prepared["skill_spec"]
    result = validate_skill_result(execution["skill_result"], skill_spec=spec, invocation=call)
    from .preparation_authority import CAPABILITIES as PREPARATION_CAPABILITIES
    from .scientific_feasibility import CAPABILITIES as SCIENCE_CAPABILITIES
    from .resource_discovery import CAPABILITIES as RESOURCE_CAPABILITIES
    primary_outputs = RESEARCH_PRIMARY_OUTPUT | PROPOSAL_PRIMARY_OUTPUT | {c:'record_sha256' for c in (*PREPARATION_CAPABILITIES,*SCIENCE_CAPABILITIES,*RESOURCE_CAPABILITIES)}
    from .condition_aware_proposal import COMPOSITION_SKILL_VERSION, composition_enabled
    if (call['capability_id'] == 'proposal.hypothesis.select' and spec['skill_version'] == COMPOSITION_SKILL_VERSION
            and composition_enabled(view) and result['status'] == 'completed'
            and result['outputs']['outcome'] in {'revise', 'stop'}):
        # A completed independent decision need not produce a selected candidate.
        # Its real comparison, never the ZERO sentinel, is the verifier artifact.
        primary_outputs[call['capability_id']] = 'comparison_sha256'
    if call["capability_id"] not in primary_outputs:
        raise StateStoreError("Research attempt capability has no registered result rule.")
    refs = {ref.sha256: ref for ref in output_refs}
    workspace = ResearchArtifactReadView(view, staged_refs=tuple(ref for ref in refs.values()
                                                               if ref.kind == "research_artifact"))
    if primary_outputs.get(call['capability_id']) == 'comparison_sha256':
        from .proposal_conditions import COMPARISON_V2, validate_comparison
        from .proposal_contracts import ZERO_SHA256
        comparison = validate_comparison(workspace.read_json(result['outputs']['comparison_sha256']))
        if (comparison['schema_version'] != COMPARISON_V2 or comparison['outcome'] != result['outputs']['outcome']
                or comparison['hypothesis_set_sha256'] != call['inputs']['hypothesis_set_sha256']
                or result['outputs']['selected_candidate_sha256'] != ZERO_SHA256
                or result['outputs']['selected_hypothesis_set_sha256'] != ZERO_SHA256):
            raise StateStoreError('Unselected comparison result differs from its actual decision or candidates.')
    from .evidence_scope import validate_result_scope
    validate_result_scope(prepared, result, workspace.read_json)
    if result['status'] == 'completed' and call['capability_id'] == QUERY_PLAN_CAPABILITY and result['outputs']['query_count'] == 0:
        if (result['reason_code'] != 'query_plan_no_new_queries'
                or result['outputs']['query_plan_sha256'] != call['inputs']['parent_plan_sha256']):
            raise StateStoreError('Empty query revision must retain its actual parent plan.')
    if result['status'] == 'completed' and call['capability_id'] == SHORTLIST_VERIFY_CAPABILITY:
        from .reading_selection import read_selection, SCHEMA
        reading = read_selection(workspace, result['outputs']['shortlist_sha256'])
        if reading.get('schema_version') == SCHEMA and (
                reading['source_state_ref'] != call['source_state_ref']
                or any(reading[k] != call['inputs'][k] for k in ('candidate_set_sha256','review_sha256','query_plan_sha256'))):
            raise StateStoreError('Reading selection differs from its fixed execution inputs.')
    from .discovery_planning import active_discovery
    from .atomization_planning import active_atomization
    from .plan_state import read_plan
    assessment = assess_research_result(call["capability_id"], result, workspace.read_json,
        discovery=view.get('run_control', 'current') is not None and (active_discovery(read_plan(view)) or active_atomization(read_plan(view), source=view)))
    primary = None if result['status'] != 'completed' else refs[result["outputs"][primary_outputs[call["capability_id"]]]]
    history = [view.read_object(ref) for _, ref in view.references("action_attempts")]
    body = {"schema_version": ATTEMPT_SCHEMA, "plan_node_id": call["plan_node_id"],
        "attempt_index": 1 + max((item["attempt_index"] for item in history
                                  if item["plan_node_id"] == call["plan_node_id"]), default=0),
        "created_at": result["created_at"], "action_type": call["capability_id"],
        "source_state_ref": call["source_state_ref"], "source_execution": execution_ref.as_dict(),
        "result": assessment["result"], "output_artifacts": ([refs[sha].as_dict()
            for sha in sorted(result['output_artifact_sha256'])] if call['capability_id'] in PROPOSAL_PRIMARY_OUTPUT
            else [] if primary is None else [primary.as_dict()]),
        "verifier": {"status": "not_run" if assessment["failed"] else "verified",
                     "artifact": None if assessment["failed"] else primary.as_dict()}}
    if call['capability_id'] in PROPOSAL_PRIMARY_OUTPUT:
        from .native_proposal_state import proposal_observations
        observed = {canonical_sha256(item) for item in proposal_observations(view, execution_ref, output_refs)}
        body['output_artifacts'] = [refs[sha].as_dict() for sha in sorted(set(result['output_artifact_sha256']) | observed)]
    return validate_research_attempt(body | {"attempt_id": "research-attempt-" + canonical_sha256(body)})


def validate_research_execution_transition(view, batch):
    from .proposal_drafts import validate_transition as validate_drafts
    validate_drafts(view, batch)
    from .proposal_escalation import validate_transition as validate_escalation
    validate_escalation(view, batch)
    from .policy_evidence_need import validate_result_transition
    validate_result_transition(view, batch)
    from .supplement_lifecycle import validate_transition as validate_supplement_transition
    validate_supplement_transition(view, batch)
    from .plan_state import read_plan
    from .output_feedback import validate_transition
    validate_transition(view, batch)
    from .output_composition import validate_transition as validate_composition
    validate_composition(view,batch)

    executions = [update for update in batch.updates if update.collection == "executions"]
    attempts = [update for update in batch.updates if update.collection == "action_attempts"]
    pivots = [update for update in batch.updates if update.collection == "pivot_cases"]
    if pivots and not executions:
        raise StateStoreError("Research pivot lacks its atomic triggering execution.")
    if executions or attempts:
        if len(executions) != 1 or len(attempts) != 1:
            raise StateStoreError("Research execution requires its single atomic ActionAttempt.")
        attempt = attempts[0]
        if attempt.value.kind != "action_attempt" or attempt.value.object_schema != ATTEMPT_SCHEMA:
            raise StateStoreError("Research attempt has another object identity.")
        if view.reference("action_attempts", attempt.key) is not None:
            raise StateStoreError("Historical research attempts cannot change.")
        expected = _derive_attempt(view, executions[0].value, batch.audit_refs)
        if attempt.key != expected["attempt_id"] or view.read_object(attempt.value) != expected:
            raise StateStoreError("Research attempt differs from its recorded Skill execution.")
        _audit_model_consumption(view, batch, executions[0].value)
        expected_nodes, pivot = reduce_research_plan(view, executions[0].value, batch.audit_refs)
        nodes = {node["node_id"]: node for node in read_plan(view)["nodes"]}
        nodes.update({update.key: view.read_object(update.value)["node"] for update in batch.updates
                      if update.collection == "plan_nodes"})
        if [nodes[key] for key in sorted(nodes)] != expected_nodes:
            raise StateStoreError("Research plan differs from the coordinator's execution reduction.")
        if pivot is not None:
            headers = [update.value for update in batch.updates if update.collection == "plan" and update.key == "current"]
            if len(pivots) != 1 or len(headers) != 1:
                raise StateStoreError("Research pivot requires its atomic plan and record.")
            expected_pivot = derive_research_pivot(view, attempt_ref=attempt.value, attempt=expected,
                result_plan_ref=headers[0], nodes=expected_nodes, reduction=pivot)
            entry = pivots[0]
            if (view.reference("pivot_cases", entry.key) is not None or entry.key != expected_pivot["pivot_id"]
                    or entry.value.kind != "pivot_case" or view.read_object(entry.value) != expected_pivot):
                raise StateStoreError("Research pivot differs from its execution and preserved prefix.")
        elif pivots:
            raise StateStoreError("Research execution did not trigger a pivot.")
    for update in batch.updates:
        if update.collection != "plan_nodes":
            continue
        node = view.read_object(update.value)["node"]
        prior = view.get("plan_nodes", update.key)
        if prior is None or prior["node"]["state"] == node["state"]:
            continue
        if node["state"] in {"verified", "failed"}:
            if not attempts or expected["plan_node_id"] != update.key:
                raise StateStoreError("Research node terminal state lacks its new execution attempt.")
            allowed = {"completed"} if node["state"] == "verified" else {"failed", "rejected"}
            if expected["result"]["state"] not in allowed:
                raise StateStoreError("Research node terminal state contradicts its attempt.")


def prepare_research_execution_batch(store, *, prepared_ref, result, updates=None, audit_refs=()):
    if validate_research_execution_transition not in store._validators.values():
        raise StateStoreError("The run lacks its research execution validator.")
    batch = prepare_skill_execution_batch(store, prepared_ref=prepared_ref, result=result,
                                         updates=() if updates is None else updates, audit_refs=audit_refs)
    execution_ref = next(update.value for update in batch.updates if update.collection == "executions")
    view = store.view(staged_refs=(execution_ref, *batch.audit_refs))
    from .native_proposal_state import proposal_observations
    observations = tuple(store.put_object('research_artifact', item)
                         for item in proposal_observations(view, execution_ref, batch.audit_refs))
    batch = CommitBatch(batch.updates, (*batch.audit_refs, *observations), batch.reason, batch.terminal)
    view = store.view(staged_refs=(execution_ref, *batch.audit_refs))
    if updates is None:
        from .plan_state import read_plan, prepare_plan_updates

        nodes, _ = reduce_research_plan(view, execution_ref, batch.audit_refs)
        plan_updates = prepare_plan_updates(store, expected_head=view.state_ref, plan_id=read_plan(view)["plan_id"],
                                           nodes=nodes, created_at=result["created_at"])
        artifact_updates = tuple(StateUpdate("research_artifacts", ref.sha256, ref) for ref in batch.audit_refs
                                 if ref.sha256 in result["output_artifact_sha256"] or ref in observations)
        batch = CommitBatch((*plan_updates, *artifact_updates, *batch.updates), batch.audit_refs, batch.reason)
    from .supplement_lifecycle import prepare_cursor_updates
    cursors = prepare_cursor_updates(store, batch)
    batch = CommitBatch((*batch.updates, *cursors), batch.audit_refs, batch.reason, batch.terminal)
    attempt = _derive_attempt(view, execution_ref, batch.audit_refs)
    ref = store.put_object("action_attempt", attempt)
    extra = [StateUpdate("action_attempts", attempt["attempt_id"], ref)]
    from .research_revision import derive_outcome, supplement_return_record
    returned=supplement_return_record(view,execution_ref,output_refs=batch.audit_refs)
    if returned is not None:
        extra.append(StateUpdate('revision_supplement_returns',returned['request_id'],
            store.put_object('revision_supplement_return',returned)))
    revision = derive_outcome(view, execution_ref, output_refs=batch.audit_refs)
    if revision is not None:
        extra.append(StateUpdate('revision_outcomes', revision['request_id'],
            store.put_object('revision_outcome', revision)))
    nodes, pivot = reduce_research_plan(view, execution_ref, batch.audit_refs)
    if pivot is not None:
        header = next(update.value for update in batch.updates if update.collection == "plan" and update.key == "current")
        record = derive_research_pivot(view, attempt_ref=ref, attempt=attempt, result_plan_ref=header, nodes=nodes, reduction=pivot)
        extra.append(StateUpdate("pivot_cases", record["pivot_id"], store.put_object("pivot_case", record)))
    batch = CommitBatch((*batch.updates, *extra), batch.audit_refs, batch.reason, batch.terminal)
    from .evidence_state import validate_evidence_transition, prepare_evidence_updates

    if validate_evidence_transition in store._validators.values():
        evidence = prepare_evidence_updates(store, batch)
        batch = CommitBatch((*batch.updates, *evidence), batch.audit_refs, batch.reason, batch.terminal)
    return batch
