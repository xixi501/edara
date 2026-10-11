from __future__ import annotations

import json
from edara.llm.client import parse_json_response
from .contracts import _created_at
from .model_transport import read_provider_delivery, provider_response_content
from .native_policy import POLICY_PROMPT_BYTES
from .plan_state import read_plan
from .policy import POLICY_VIEW_V3_SCHEMA, POLICY_VIEW_V4_SCHEMA, POLICY_VIEW_V5_SCHEMA, POLICY_VIEW_V6_SCHEMA, _RESEARCH_POLICY_SYSTEM_PROMPT, _RESEARCH_POLICY_USER_TEMPLATE, validate_agent_policy_view_v3, validate_policy_decision_v2
from .research_kernel import ResearchEvidenceAgentKernel
from .skill_contracts import canonical_sha256
from .research_memory import context_query
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .policy import policy_messages
from .task_state import read_task_root
from .contracts import canonical_json_bytes

TURN_SCHEMA = "edara.agent-turn-decision/v2"


def validate_turn_decision(value):
    fields = {"schema_version", "turn_id", "created_at", "source_state_ref", "plan_ref", "mode",
              "selected_action", "auto_rule_id", "policy_view_ref", "policy_decision", "model_call_id"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != TURN_SCHEMA:
        raise StateStoreError("Native turn decision fields differ.")
    _created_at(value["created_at"], "Turn creation time")
    StateRef.parse(value["source_state_ref"])
    if ObjectRef.parse(value["plan_ref"]).kind != "plan_header":
        raise StateStoreError("Turn lacks its fixed plan identity.")
    if value["mode"] not in {"kernel_auto", "policy"} or not isinstance(value["selected_action"], dict):
        raise StateStoreError("Turn selection mode is invalid.")
    if value["mode"] == "kernel_auto":
        if (not isinstance(value["auto_rule_id"], str)
                or any(value[key] is not None for key in ("policy_view_ref", "policy_decision", "model_call_id"))):
            raise StateStoreError("Automatic turn cannot claim a Policy call.")
    else:
        if (value["auto_rule_id"] is not None or not isinstance(value["model_call_id"], str)
                or ObjectRef.parse(value["policy_view_ref"]).kind != "policy_view"):
            raise StateStoreError("Policy turn lacks its model and view binding.")
    if value["turn_id"] != "turn-" + canonical_sha256({k: v for k, v in value.items() if k != "turn_id"}):
        raise StateStoreError("Turn identity is not content-derived.")
    return value


def policy_materials_match(actual, expected, legal_actions) -> bool:
    if actual == expected:
        return True
    if actual is None or expected is None:
        return False
    capabilities = {
        action["capability_id"] for action in legal_actions
    }
    return [
        material for material in actual
        if material.get("capability_id") in capabilities
    ] == expected


TURN_CODECS = (ObjectCodec("turn_decision", TURN_SCHEMA, validate_turn_decision, "artifact_json"),
               ObjectCodec("policy_view", POLICY_VIEW_V3_SCHEMA, validate_agent_policy_view_v3, "artifact_json"),
               ObjectCodec("policy_view", POLICY_VIEW_V4_SCHEMA, validate_agent_policy_view_v3, "artifact_json"),
               ObjectCodec("policy_view", POLICY_VIEW_V5_SCHEMA, validate_agent_policy_view_v3, "artifact_json"),
               ObjectCodec("policy_view", POLICY_VIEW_V6_SCHEMA, validate_agent_policy_view_v3, "artifact_json"))


def pending_turn(view):
    from .context_management import suspended_turns
    from .engineering_repair import superseded_turns
    from .review_trial_closure import closed_turns
    from .preparation_holds import held_turns
    suspended = suspended_turns(view) | superseded_turns(view) | closed_turns(view) | held_turns(view)
    turns = [(key, ref) for key, ref in view.references("turn_decisions")
             if view.reference("turn_outcomes", key) is None and key not in suspended]
    if len(turns) > 1:
        raise StateStoreError("Native run contains multiple unfinished decisions.")
    return None if not turns else view.read_object(turns[0][1])


def validate_turn_transition(view, batch):
    from .policy_input_context import validate_catalogues
    validate_catalogues(view, batch)
    decisions = [update for update in batch.updates if update.collection == "turn_decisions"]
    policy_views = [update for update in batch.updates if update.collection == "policy_views"]
    from .discovery_planning import current_intent
    from .discovery_planning import active_discovery
    from .atomization_planning import active_atomization
    from .evidence_planning import active_supplementation
    from .native_routing import native_routing_context
    plan = read_plan(view)
    if (view.get('run_control', 'current') is not None and plan is not None and
            (active_discovery(plan) or active_atomization(plan, source=view) or
             active_supplementation(native_routing_context(view)))
            and any(u.collection == 'plan_nodes' for u in batch.updates)
            and not any(u.collection == 'run_control' for u in batch.updates)):
        planning = any(u.collection == 'turn_outcomes' and view.get('turn_decisions', u.key) is not None
                       and view.get('turn_decisions', u.key)['selected_action']['action_type'] == 'propose_plan_delta'
                       for u in batch.updates)
        if decisions or not (planning or any(u.collection == 'executions' for u in batch.updates)):
            raise StateStoreError('Native discovery plan changes require a selected capability or its execution.')
    if decisions:
        if len(decisions) != 1 or pending_turn(view) is not None:
            raise StateStoreError("Complete the pending turn before selecting another action.")
        update = decisions[0]
        turn = validate_turn_decision(view.read_object(update.value))
        if update.value.kind != "turn_decision" or update.key != turn["turn_id"]:
            raise StateStoreError("Turn collection identity differs.")
        if view.reference("plan", "current") != ObjectRef.parse(turn["plan_ref"]):
            raise StateStoreError("Plan changed before the decision could commit.")
        from .research_kernel import native_kernel
        prepared = native_kernel(view).prepare_turn(plan=read_plan(view))
        if turn["mode"] == "kernel_auto":
            if (turn["source_state_ref"] != view.state_ref.as_dict() or policy_views
                    or turn["selected_action"] != prepared.auto_action or turn["auto_rule_id"] != prepared.auto_rule_id):
                raise StateStoreError("Automatic decision differs from the Kernel's legal action.")
        else:
            policy_ref = ObjectRef.parse(turn["policy_view_ref"])
            if len(policy_views) != 1 or policy_views[0].value != policy_ref or policy_views[0].key != turn["turn_id"]:
                raise StateStoreError("Policy turn must capture its complete decision view.")
            policy_view = validate_agent_policy_view_v3(view.read_object(policy_ref))
            if policy_view['schema_version'] in {POLICY_VIEW_V5_SCHEMA, POLICY_VIEW_V6_SCHEMA}:
                from .failed_work import project
                source = view.at(StateRef.parse(policy_view['source_state_ref']))
                if policy_view['failed_work_view'] != project(source):
                    raise StateStoreError('Policy failure facts differ from their captured state.')
            if policy_view['schema_version'] == POLICY_VIEW_V6_SCHEMA:
                from .resources import snapshot
                from .preparation_authority import current
                source = view.at(StateRef.parse(policy_view['source_state_ref']))
                if current(source) is None or policy_view['resource_view'] != snapshot(source,model_visible=True):
                    raise StateStoreError('Policy resources differ from the enabled source state.')
            from .effective_budget import validate_policy_binding
            validate_policy_binding(view, policy_view)
            from .output_feedback import prior_policy_failure
            if policy_view['prior_policy_failure'] != prior_policy_failure(view):
                raise StateStoreError('Policy correction differs from its committed feedback.')
            root = read_task_root(view)
            expected_materials = (
                list(prepared.materials) if prepared.materials is not None else None
            )
            if policy_view['schema_version']==POLICY_VIEW_V6_SCHEMA and expected_materials is None:
                # v6 always carries an explicit catalogue, including an empty
                # list on already-bound execution choices.
                expected_materials=[]
            actual_materials = policy_view.get("materials")
            # A source-updated decision may carry materials for a capability
            # that the halt guard has since removed from the legal actions.
            # Keep those historical materials only when no remaining action
            # depends on them; current actionable materials must match exactly.
            materials_match = policy_materials_match(
                actual_materials,
                expected_materials,
                prepared.legal_actions,
            )
            if any(action.get("cycle_action") for action in prepared.legal_actions):
                from .research_cycle import result_review_policy_input
                expected_result_review = result_review_policy_input(
                    view,
                    completion_conditions=root["stop_conditions"],
                )
            else:
                expected_result_review = None
            if (policy_view["research_intent"] != current_intent(view)
                    or policy_view["source_state_ref"] != turn["source_state_ref"]
                    or not materials_match
                    or policy_view.get("result_review") != expected_result_review
                    or policy_view["legal_actions"] != sorted(prepared.legal_actions, key=lambda item: item["action_id"])
                    or any(policy_view[key] != root[key] for key in ("objective", "constraints", "stop_conditions", "uncertainties"))):
                raise StateStoreError("Policy view differs from the current task or legal actions.")
            call = view.get("model_calls", turn["model_call_id"])
            if call is None or call["phase"] != "received":
                raise StateStoreError("Policy decision lacks its unconsumed source-bound response.")
            request = view.read_object(ObjectRef.parse(call["request_ref"]))
            context = view.read_object(ObjectRef.parse(request["context_ref"]))
            from .policy_output_context import call_chain
            policy_calls = call_chain(view, turn['model_call_id'], policy_view)
            from .exploration_design import native_policy_messages
            system, prompt = native_policy_messages(view, policy_view)
            if (request["model_identity"] != root["policy_identity"] or context["role"] != "policy"
                    or view.read_blob(ObjectRef.parse(root["prompt_capsule"])) != POLICY_PROMPT_BYTES
                    or context["messages"][0]["content"] != system):
                raise StateStoreError("Policy response belongs to another role, prompt or view.")
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call["response_ref"])),
                model_id=root["policy_identity"]["model_id"], usage=call["usage"], view=view)
            payload,_ = parse_json_response(provider_response_content(response))
            from .policy import validate_policy_decision_v2
            query = json.loads(context_query(context))
            if 'catalogue_page' in query:
                from .policy_input_context import selection_view
                validate_policy_decision_v2(payload, view=selection_view(view, context_query(context)))
            decision = validate_policy_decision_v2(payload, view=policy_view)
            from .output_feedback import exhausted_selection
            if exhausted_selection(view, policy_view, decision):
                raise StateStoreError('Policy selected an exhausted operation with unchanged materials and intent.')
            selected = next(item for item in policy_view["legal_actions"] if item["action_id"] == decision["selected_action_id"])
            consumed = [item for item in batch.updates if item.collection == "model_calls"]
            if (turn["policy_decision"] != decision or turn["selected_action"] != selected
                    or {item.key for item in consumed} != set(policy_calls)
                    or any(view.read_object(item.value)['phase'] != 'committed' for item in consumed)):
                raise StateStoreError("Policy selection and response consumption must commit together.")
    elif policy_views:
        raise StateStoreError("Policy view has no corresponding decision.")
    cycles = [update for update in batch.updates if update.collection == "research_cycles"]
    if decisions:
        from .result_action_intent import resolved_action
        selected_action = resolved_action(turn["selected_action"], turn.get("policy_decision"))
        from .direction_feedback import record_for_turn
        record_for_turn(view, turn)
        cycle_action = selected_action.get("cycle_action")
        if cycle_action is None:
            if cycles:
                raise StateStoreError("A non-cycle turn cannot commit a research cycle record.")
        else:
            if len(cycles) != 1:
                raise StateStoreError("A result-follow-up turn requires one research cycle record.")
            from .research_cycle import CONTINUATION_ACTIONS, validate_cycle_record
            cycle_update = cycles[0]
            cycle = validate_cycle_record(view.read_object(cycle_update.value))
            expected_reason = (
                selected_action.get("cycle_reason")
                or selected_action.get("description")
                or cycle_action
            )
            expected_conditions = selected_action.get("cycle_completion_conditions", [])
            checks = {
                "cycle_key": cycle_update.key == cycle["cycle_id"],
                "source_state": cycle["source_state_ref"] == turn["source_state_ref"],
                "action": cycle["action"] == cycle_action,
                "parent_review": cycle["parent_result_review_sha256"]
                == selected_action.get("cycle_parent_result_review_sha256"),
                "reason": cycle["reason"] == expected_reason,
                "next_objective": cycle["next_objective"]
                == selected_action.get("next_objective"),
                "preserved_prefix": cycle["preserved_prefix"]
                == selected_action.get("cycle_preserved_prefix", []),
                "invalidated_suffix": cycle["invalidated_suffix"]
                == selected_action.get("cycle_invalidated_suffix", []),
                "completion_conditions": cycle["completion_conditions"]
                == expected_conditions,
                "continuation_conditions": (
                    cycle_action not in CONTINUATION_ACTIONS
                    or bool(cycle["completion_conditions"])
                ),
                "artifact_binding": any(
                    update.collection == "research_artifacts"
                    and update.key == cycle_update.value.sha256
                    and update.value == cycle_update.value
                    for update in batch.updates
                ),
                "new_cycle": view.reference("research_cycles", cycle["cycle_id"]) is None,
            }
            if not all(checks.values()):
                raise StateStoreError(
                    "Research cycle record is not atomically bound to its selected turn: "
                    + ", ".join(name for name, valid in checks.items() if not valid)
                )
    for update in batch.updates:
        if update.collection in {"turn_invocations", "turn_outcomes"}:
            if view.reference(update.collection, update.key) is not None:
                raise StateStoreError("Turn bindings cannot be overwritten.")
            turn = view.get("turn_decisions", update.key)
            if turn is None:
                raise StateStoreError("Turn binding lacks a selected action.")
            if turn["selected_action"]["action_type"] == "propose_plan_delta":
                from .discovery_planning import plan_nodes, selected_requests
                expected_nodes = plan_nodes(view, turn)
                nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
                nodes.update({u.key: view.read_object(u.value)['node'] for u in batch.updates if u.collection == 'plan_nodes'})
                headers = [u for u in batch.updates if u.collection == 'plan']
                expected_requests = {(collection, key): body for collection, key, body in selected_requests(view, turn)}
                requests = [u for u in batch.updates if u.collection in {'discovery_requests', 'atomization_requests', 'repair_requests', 'research_design_requests', 'revision_selections', 'research_request_bindings', 'work_successor_selections', 'preparation_selections', 'preparation_specs', 'scientific_selections', 'scientific_inputs','resource_selections','resource_requests_native'}]
                if (update.collection != 'turn_outcomes' or len(headers) != 1 or headers[0].value != update.value
                        or sorted(nodes.values(), key=lambda n:n['node_id']) != sorted(expected_nodes, key=lambda n:n['node_id'])
                        or len(requests) != len(expected_requests)
                        or {(u.collection,u.key) for u in requests} != set(expected_requests)):
                    raise StateStoreError('Discovery choice and plan must commit atomically.')
                for request in requests:
                    if view.read_object(request.value) != expected_requests[(request.collection, request.key)]:
                        raise StateStoreError('Discovery intent differs from the captured Policy decision.')
                    if not any(u.collection == 'research_artifacts' and u.key == request.value.sha256
                               and u.value == request.value for u in batch.updates):
                        raise StateStoreError('Discovery request is not bound for subsequent Skills.')
                continue
            if turn["selected_action"]["action_type"] == "context_management":
                management = [u for u in batch.updates if u.collection == "context_management"]
                if (update.collection != "turn_outcomes" or len(management) != 1
                        or update.value != management[0].value):
                    raise StateStoreError("Context-management decision requires its atomic management outcome.")
                item = view.read_object(management[0].value)
                from .context_management import validate_result, pending_plans, management_routes
                validate_result(item)
                if item["state_ref"] != view.state_ref.as_dict():
                    raise StateStoreError("Context-management outcome uses another decision state.")
                plans = pending_plans(view)
                if (len(plans) != 1 or plans[0][1].as_dict() != item['plan_ref']
                        or turn['selected_action']['capability_id'] not in management_routes(view, plans[0][1], plans[0][2])):
                    raise StateStoreError('Context-management outcome belongs to another pending request.')
                selected_mode = {
                    "context.summarize": "summarize",
                    "context.continue": "continue",
                    "context.output_compact": "output_compact",
                    "context.retain_source": "retain_source",
                    "context.reuse": "reuse",
                    "context.split": "list_split",
                    "context.continue_batch": "list_continue",
                    "context.list_compact": "list_compact",
                }.get(turn["selected_action"]["capability_id"])
                if selected_mode is not None and item["mode"] != selected_mode:
                    raise StateStoreError("Context-management outcome differs from the selected route.")
                continue
            if turn["selected_action"]["action_type"] != "execute_skill":
                if turn["selected_action"]["action_type"] == "proposal_adjudicate":
                    adjudications = [u for u in batch.updates if u.collection == "proposal_adjudications"]
                    if len(adjudications) != 1:
                        raise StateStoreError("Proposal adjudication requires one atomic artifact.")
                    from .proposal_contracts import validate_proposal_adjudication_v2
                    adjudication = validate_proposal_adjudication_v2(view.read_object(adjudications[0].value))
                    if (adjudications[0].key != adjudication["adjudication_id"]
                            or adjudication["source_state_ref"] != view.state_ref.as_dict()):
                        raise StateStoreError("Proposal adjudication is not bound to the selected StateRef.")
                if (update.collection != "turn_outcomes" or update.value.kind != "run_control"
                        or not any(item.collection == "run_control" and item.value == update.value for item in batch.updates)):
                    raise StateStoreError("Non-Skill decision requires its atomic control outcome.")
                continue
            if update.collection == "turn_invocations":
                selected = turn["selected_action"]
                preparation = view.read_object(update.value)
                invocation = preparation["invocation"]
                matching = [item for item in batch.updates if item.collection == "skill_invocations"
                            and item.value == update.value and item.key == invocation["invocation_id"]]
                if (len(matching) != 1 or view.reference("plan", "current") != ObjectRef.parse(turn["plan_ref"])
                        or any(invocation[key] != selected[key] for key in ("capability_id", "plan_node_id"))):
                    raise StateStoreError("Skill preparation differs from its committed decision.")
            else:
                record = view.read_object(update.value)
                if (update.value.kind != "skill_execution"
                        or ObjectRef.parse(record["prepared_ref"]) != view.reference("turn_invocations", update.key)
                        or not any(item.collection == "executions" and item.value == update.value for item in batch.updates)):
                    raise StateStoreError("Turn outcome lacks its atomic Skill result.")
    if any(u.collection in {'discovery_requests', 'atomization_requests', 'repair_requests', 'research_design_requests', 'revision_selections'} for u in batch.updates) and not any(
            u.collection == 'turn_outcomes' and view.get('turn_decisions', u.key)['selected_action']['action_type'] == 'propose_plan_delta'
            for u in batch.updates):
        raise StateStoreError('Discovery intent requires its selected planning turn.')
    for collection, binding in (("skill_invocations", "turn_invocations"), ("executions", "turn_outcomes")):
        for update in batch.updates:
            if update.collection == collection and sum(item.collection == binding and item.value == update.value
                                                       for item in batch.updates) != 1:
                from .engineering_repair import match_new_invocation
                record = view.read_object(update.value)
                prepared = (record if collection == "skill_invocations" else
                    view.read_object(ObjectRef.parse(record["prepared_ref"])))
                if not match_new_invocation(view, prepared["invocation"]):
                    raise StateStoreError("Native execution lacks its decision binding.")


def prepare_turn_batch(store, *, source_state_ref, selected_action, created_at, auto_rule_id=None,
                       policy_view=None, policy_decision=None, model_call_id=None,
                       research_cycle=None):
    if validate_turn_transition not in store._validators.values():
        raise StateStoreError("The run lacks its turn decision validator.")
    view = store.view(source_state_ref)
    policy_ref = None if policy_view is None else store.put_object("policy_view", policy_view)
    body = {"schema_version": TURN_SCHEMA, "created_at": created_at, "source_state_ref": source_state_ref.as_dict(),
        "plan_ref": view.reference("plan", "current").as_dict(), "mode": "kernel_auto" if policy_ref is None else "policy",
        "selected_action": dict(selected_action), "auto_rule_id": auto_rule_id,
        "policy_view_ref": None if policy_ref is None else policy_ref.as_dict(),
        "policy_decision": policy_decision, "model_call_id": model_call_id}
    turn = validate_turn_decision(body | {"turn_id": "turn-" + canonical_sha256(body)})
    ref = store.put_object("turn_decision", turn)
    updates = [StateUpdate("turn_decisions", turn["turn_id"], ref)]
    if policy_ref is not None:
        updates.append(StateUpdate("policy_views", turn["turn_id"], policy_ref))
    if research_cycle is not None:
        from .research_cycle import validate_cycle_record
        cycle = validate_cycle_record(dict(research_cycle))
        cycle_ref = store.put_object("research_artifact", cycle)
        updates.append(StateUpdate("research_artifacts", cycle_ref.sha256, cycle_ref))
        updates.append(StateUpdate("research_cycles", cycle["cycle_id"], cycle_ref))
        from .first_result_boundary import decision_updates
        updates.extend(decision_updates(store, turn, cycle, created_at=created_at, pending_updates=updates))
    return CommitBatch(tuple(updates), reason="turn_selected")
