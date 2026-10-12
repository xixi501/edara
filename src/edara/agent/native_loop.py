from __future__ import annotations

from dataclasses import replace

from edara.errors import ArtifactValidationError

from .discovery_planning import current_intent
from .call_journal import ModelCallJournal, validate_call_transition
from .evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from .execution_state import prepare_skill, read_skill_executions, validate_execution_transition
from .plan_state import read_plan, prepare_plan_updates, validate_plan_transition
from .research_kernel import native_kernel, minimum_research_evidence_nodes
from .policy import POLICY_VIEW_V3_SCHEMA, POLICY_VIEW_V4_SCHEMA, POLICY_VIEW_V5_SCHEMA, POLICY_VIEW_V6_SCHEMA, validate_agent_policy_view_v3
from .research_execution_state import prepare_research_execution_batch, validate_research_execution_transition
from .skill_contracts import build_skill_invocation
from .store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate
from .task_state import read_task_root, validate_task_transition
from .turn_state import pending_turn, prepare_turn_batch, validate_turn_transition
from .output_feedback import ModelOutputError, prepare_feedback, prior_policy_failure


def _safety_pause_reason(blockers):
    for blocker, reason in (
        ("unknown_send", "model_response_uncertain"),
        ("state_integrity", "state_integrity_blocked"),
        ("not_authorized", "permission_denied"),
        ("budget_insufficient", "budget_insufficient"),
    ):
        if blocker in blockers:
            return reason
    return None


def _policy_focus(prepared, plan, executions):
    """Describe current work without relabeling historical actions or observations."""
    focus = prepared.plan_node
    if prepared.materials is not None and focus['state'] in {'superseded', 'invalidated'}:
        nodes = {node['node_id']: node for node in plan['nodes']}
        for execution in reversed(executions):
            node = nodes[execution['skill_invocation']['plan_node_id']]
            if node['state'] not in {'superseded', 'invalidated'}:
                focus = node
                break
    return {key: focus[key] for key in ('node_id', 'capability_id', 'state')}


class NativeResearchLoop:
    """Selection and completion remain Kernel-owned; this executes one pending turn.

The run factory supplies frozen Skills, model ports and external resource limits.
No writer fallback, implicit provider creation, or unbounded run loop is provided.
    """

    def __init__(self, store, *, registry, model_ports=(), network_transport=None,
                 research_context=None):
        required = (validate_task_transition, validate_plan_transition, validate_execution_transition,
                    validate_research_execution_transition, validate_turn_transition, validate_call_transition, validate_evidence_transition)
        if any(validator not in store._validators.values() for validator in required):
            raise StateStoreError("Native research loop lacks its required state validators.")
        if store._codecs.get((EVIDENCE_CODEC.kind, EVIDENCE_CODEC.schema)) != EVIDENCE_CODEC:
            raise StateStoreError("Native research loop lacks its Evidence codec.")
        self.store, self.registry = store, registry
        self.model_ports = tuple(model_ports)
        self.network_transport = network_transport
        self.research_context = research_context
        if store.view().get('run_control', 'current') is not None:
            from .run_control import control_config
            from .native_proposal_state import validate_native_proposal_transition, PROPOSAL_CODECS
            if control_config(store.view())['target'] in {'proposal-prefix', 'exploratory-experiment'}:
                if (validate_native_proposal_transition not in store._validators.values() or any(
                        store._codecs.get((codec.kind, codec.schema)) != codec for codec in PROPOSAL_CODECS)):
                    raise StateStoreError('Native Proposal lacks its frozen codecs and domain validator.')
        if research_context is not None:
            from .research_memory import CAPSULE_V4_CODEC, validate_context_transition
            from .research_context import validate_native_context_transition
            if (any(v not in store._validators.values() for v in
                    (validate_context_transition, validate_native_context_transition))
                    or store._codecs.get((CAPSULE_V4_CODEC.kind, CAPSULE_V4_CODEC.schema)) != CAPSULE_V4_CODEC):
                raise StateStoreError('Native retrieval lacks its source-bound context codec and validators.')

    @property
    def kernel(self):
        return native_kernel(self.store.view())

    def initialize_plan(self, *, created_at):
        view = self.store.view()
        if read_plan(view) is not None:
            raise StateStoreError("Native research initialization requires an absent plan.")
        root = read_task_root(view)
        frame = minimum_research_evidence_nodes()[0]
        from .run_control import control_config
        extra=[]
        if control_config(view)['target']=='resource-preparation':
            from .resource_selection import initial_node
            frame,request=initial_node(view)
            ref=self.store.put_object('research_artifact',request)
            extra=[StateUpdate('resource_requests_native','initial',ref),StateUpdate('research_artifacts',ref.sha256,ref)]
        frame["state"] = "ready"
        updates = prepare_plan_updates(self.store, expected_head=view.state_ref,
            plan_id="plan-" + root["task_id"].removeprefix("task-"), nodes=[frame], created_at=created_at)
        return self.store.commit(view.state_ref, CommitBatch(tuple(updates)+tuple(extra), reason="research_plan_initialized"))

    def initialize_direction(self, *, created_at):
        """Register the first active direction without changing the frozen task root."""
        from .task_control import active_direction, build_direction
        view = self.store.view()
        if active_direction(view) is not None:
            raise StateStoreError('The task already has an active direction.')
        root = read_task_root(view)
        direction = build_direction(parent_objective_ref=root['task_id'], source_state_ref=view.state_ref.as_dict(),
                                    created_at=created_at)
        ref = self.store.put_object('research_artifact', direction)
        return self.store.commit(view.state_ref, CommitBatch(
            (StateUpdate('directions', direction['direction_id'], ref),), reason='direction_initialized'))

    def select_next(self, *, remaining_budget=None, created_at, policy_model=None):
        view = self.store.view()
        from .run_control import validate_control_transition, remaining_budget as persisted_budget
        if validate_control_transition in self.store._validators.values():
            if view.get('run_control', 'current')['status'] != 'running':
                raise StateStoreError('Only an initialized running task may select work.')
            remaining_budget = {k:v for k,v in persisted_budget(view).items()
                                if k in {'cost_microusd','input_tokens','output_tokens','model_calls','steps'}}
        pending = pending_turn(view)
        if pending is not None:
            return pending
        from .model_capacity import cost_only
        if (set(remaining_budget) != {"cost_microusd", "input_tokens", "output_tokens", "model_calls", "steps"}
                or any(not (type(value) is int and value >= 0) and not (value is None and key in {'model_calls','input_tokens','output_tokens'} and cost_only(view)) for key, value in remaining_budget.items())
                or remaining_budget["steps"] == 0):
            raise StateStoreError("Native selection requires remaining step budget.")
        plan = read_plan(view)
        if plan is None:
            raise StateStoreError("Initialize the native research plan before selecting work.")
        prepared = self.kernel.prepare_turn(plan=plan)
        from .task_control import (
            diagnose_actions,
            execution_safety_blockers,
            with_safety_blockers,
        )
        safety_blockers = execution_safety_blockers(
            view,
            actions=prepared.legal_actions,
            registry=self.registry,
        )
        if safety_blockers and prepared.auto_rule_id in {
                'unique-context-list-action/v1', 'unique-context-reencode-action/v1'}:
            prepared = replace(prepared, auto_action=None, auto_rule_id=None)
        if safety_blockers:
            directions = [
                action for action in prepared.legal_actions
                if action.get("action_type") == "task_control"
            ]
            if directions and prepared.auto_action is None:
                prepared = replace(
                    prepared,
                    legal_actions=tuple(
                        action for action in prepared.legal_actions
                        if action.get("action_type") != "task_control"
                    ),
                    diagnostics=with_safety_blockers(prepared.diagnostics, safety_blockers),
                )
            else:
                prepared = replace(
                    prepared,
                    diagnostics=with_safety_blockers(prepared.diagnostics, safety_blockers),
                )
            if {"unknown_send", "state_integrity"} & set(safety_blockers):
                import json
                diagnostic = {
                    'error_type': 'no_legal_action_diagnostic',
                    'message': json.dumps(prepared.diagnostics, ensure_ascii=True, sort_keys=True),
                }
                self.pause(
                    created_at=created_at,
                    reason_code=_safety_pause_reason(safety_blockers),
                    diagnostic=diagnostic,
                )
                return None
        if prepared.auto_action is None and (not prepared.legal_actions or
                all(a['action_type'] == 'pause' and not a.get('cycle_action') for a in prepared.legal_actions)):
            import json
            diagnostic_payload = prepared.diagnostics
            from .resume_state import continuation_enabled
            if continuation_enabled(view):
                from .failed_work import project
                diagnostic_payload = dict(diagnostic_payload or {}, failed_work_view=project(view))
            if safety_blockers:
                diagnostic_payload = with_safety_blockers(
                    diagnose_actions(
                        prepared.legal_actions,
                        blockers=safety_blockers,
                        route_exhausted=True,
                    ),
                    safety_blockers,
                )
            diagnostic = None if diagnostic_payload is None else {
                'error_type': 'no_legal_action_diagnostic',
                'message': json.dumps(diagnostic_payload, ensure_ascii=True, sort_keys=True),
            }
            from .context_management import pending_plans
            from .preparation_resources import waiting
            resource_wait = waiting(view) if not safety_blockers and not pending_plans(view) else []
            if resource_wait:
                diagnostic = dict(error_type='resource_waiting', message=json.dumps(dict(request_ids=resource_wait,
                    next_condition='Validate supplied resources, then replan under the existing continuation grant.')))
            self.pause(
                created_at=created_at,
                reason_code=_safety_pause_reason(safety_blockers) or (
                    'context_management_blocked' if pending_plans(view) else 'resource_waiting' if resource_wait else 'no_legal_action'
                ),
                diagnostic=diagnostic,
            )
            return None
        if safety_blockers and prepared.auto_action is not None:
            import json
            self.pause(
                created_at=created_at,
                reason_code=_safety_pause_reason(safety_blockers),
                diagnostic={
                    'error_type': 'no_legal_action_diagnostic',
                    'message': json.dumps(prepared.diagnostics, ensure_ascii=True, sort_keys=True),
                },
            )
            return None
        if prepared.auto_action is not None:
            from .research_cycle import build_cycle_record_for_action
            cycle = build_cycle_record_for_action(
                view,
                prepared.auto_action,
                created_at=created_at,
            )
            batch = prepare_turn_batch(self.store, source_state_ref=view.state_ref, created_at=created_at,
                selected_action=prepared.auto_action, auto_rule_id=prepared.auto_rule_id,
                research_cycle=cycle)
            from .run_control import summary_updates
            batch = batch if any(u.collection == 'run_control' for u in batch.updates) else CommitBatch((*batch.updates, *summary_updates(self.store, created_at=created_at, lightweight=True,
                                                                  pending_updates=batch.updates)),
                                batch.audit_refs, batch.reason, batch.terminal)
            self.store.commit(view.state_ref, batch)
        else:
            if policy_model is None:
                raise StateStoreError("A scientific choice requires the run's explicit Policy model.")
            root = read_task_root(view)
            fields = ("observation_id", "plan_node_id", "status", "outcome", "failure_class",
                      "reason_code", "outputs", "evidence_status")
            executions = read_skill_executions(view)
            observations = [{key: item["observation"][key] for key in fields}
                            for item in executions[-8:]]
            saved_view = policy_model.pending_view()
            effective_budget = None
            if saved_view is None:
                from .effective_budget import capture
                ledger = getattr(getattr(policy_model, 'transport', None), 'ledger', None)
                effective_budget = capture(self.store, ledger)
                if effective_budget is not None:
                    view = self.store.view()
                    remaining_budget = effective_budget['remaining_budget']
            result_review = None
            if any(action.get("cycle_action") for action in prepared.legal_actions):
                from .research_cycle import result_review_policy_input
                result_review = result_review_policy_input(
                    view,
                    completion_conditions=root["stop_conditions"],
                )
            from .resume_state import continuation_enabled
            from .failed_work import project
            from .preparation_authority import current as preparation_enabled
            from .resources import snapshot as resource_snapshot
            with_resources = preparation_enabled(view) is not None
            with_failures = with_resources or (prepared.materials is not None and continuation_enabled(view))
            policy_view = saved_view or validate_agent_policy_view_v3({"schema_version": POLICY_VIEW_V6_SCHEMA if with_resources else POLICY_VIEW_V5_SCHEMA if with_failures else POLICY_VIEW_V4_SCHEMA if prepared.materials is not None else POLICY_VIEW_V3_SCHEMA,
                **({'failed_work_view': project(view)} if with_failures else {}),
                **({'resource_view': resource_snapshot(view,model_visible=True)} if with_resources else {}),
                **({"materials":list(prepared.materials or ())} if prepared.materials is not None or with_resources else {}),
                **({"result_review": result_review} if result_review is not None else {}),
                "source_state_ref": view.state_ref.as_dict(),
                **{key: root[key] for key in ("objective", "constraints", "stop_conditions", "uncertainties")},
                "plan_node": _policy_focus(prepared, plan, executions),
                "observations": observations, "legal_actions": list(prepared.legal_actions),
                "remaining_budget": dict(remaining_budget), "prior_policy_failure": prior_policy_failure(view),
                **({"effective_budget": effective_budget} if effective_budget is not None else {}),
                "research_intent": current_intent(view),
                "obligations": self.kernel.policy_obligations(prepared)})
            if policy_view['prior_policy_failure'] is not None and policy_view['prior_policy_failure'].get('unchanged_attempts',0) >= 3:
                self.pause(created_at=created_at, reason_code='policy_output_stagnation')
                return None
            try:
                decision = policy_model.decide(policy_view)
                from .output_feedback import exhausted_selection
                if exhausted_selection(view, policy_view, decision):
                    raise ModelOutputError('This operation failed three times with these fixed inputs.',
                        errors={'selection': 'Choose different materials, change the research question or strategy, '
                                            'select another legal capability, or pause.'})
                from .atomization_planning import repeats_completed_passage_request
                if repeats_completed_passage_request(view, policy_view, decision):
                    raise ModelOutputError(
                        'This passage selection already completed for the same fixed '
                        'sources and research intent.',
                        errors={'selection': (
                            'Choose another material or Skill, or materially change the '
                            'research question, evidence goals, priorities, strategy, or '
                            'uncertainties before reading this source binding again.'
                        )},
                    )
            except ModelOutputError as error:
                _, update = prepare_feedback(self.store, error, role='policy', capability='agent.policy',
                    created_at=created_at, call_ids=policy_model.last_call_ids, policy_view=policy_view)
                ModelCallJournal(self.store).commit_science(policy_model.last_call_ids, (update,),
                    audit_refs=(update.value,), expected_head=self.store.head())
                return None
            selected = next(action for action in policy_view["legal_actions"]
                            if action["action_id"] == decision["selected_action_id"])
            from .research_cycle import build_cycle_record_for_action
            cycle = build_cycle_record_for_action(
                view,
                selected,
                created_at=created_at,
                policy_decision=decision,
            )
            batch = prepare_turn_batch(
                self.store,
                source_state_ref=StateRef.parse(policy_view["source_state_ref"]),
                created_at=created_at,
                selected_action=selected,
                policy_view=policy_view,
                policy_decision=decision,
                model_call_id=policy_model.last_call_id,
                research_cycle=cycle,
            )
            from .run_control import summary_updates
            batch = batch if any(u.collection == 'run_control' for u in batch.updates) else CommitBatch((*batch.updates, *summary_updates(self.store, created_at=created_at, lightweight=True,
                                                                  pending_updates=batch.updates)),
                                batch.audit_refs, batch.reason, batch.terminal)
            ModelCallJournal(self.store).commit_science(policy_model.last_call_ids, batch.updates,
                audit_refs=batch.audit_refs, expected_head=self.store.head())
        if self.store.view().get('run_control', 'current')['status'] == 'paused':
            return None
        return pending_turn(self.store.view())

    def execute_pending(self, *, created_at, repair=None):
        view = self.store.view()
        turn = (pending_turn(view) if repair is None else
                view.read_object(ObjectRef.parse(repair["source_turn_ref"])))
        if turn is None or turn["selected_action"]["action_type"] != "execute_skill":
            raise StateStoreError("Native execution requires a durably selected Skill turn.")
        selected = turn["selected_action"]
        skill = self.registry.resolve(selected["capability_id"])
        prepared_ref = (view.reference("turn_invocations", turn["turn_id"]) if repair is None else
            None if repair["prepared_ref"] is None else ObjectRef.parse(repair["prepared_ref"]))
        if repair is not None and skill.skill_spec != repair["target_spec"]:
            raise StateStoreError("Engineering repair registry differs from its frozen target Skill.")
        if prepared_ref is None:
            inputs = (self.kernel.prepare_native_invocation(view=view, capability_id=selected["capability_id"],
                plan_node_id=selected["plan_node_id"]).inputs if repair is None else repair["original_inputs"])
            root = read_task_root(view)
            permissions = skill.skill_spec["required_permissions"]
            if any(root["permission_ceiling"].get(permission) is not True for permission in permissions):
                raise StateStoreError("Selected Skill exceeds the task permission ceiling.")
            invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=view.state_ref.as_dict(),
                plan_node_id=selected["plan_node_id"], granted_permissions=permissions, inputs=inputs, created_at=created_at)
            prepared_ref = prepare_skill(self.store, skill_spec=skill.skill_spec, invocation=invocation,
                turn_id=turn["turn_id"] if repair is None else None)
        prepared = self.store.read_object(prepared_ref)
        from .resume_state import prepared_consumer
        skill = prepared_consumer(skill, prepared)
        invocation = prepared["invocation"]
        for model in self.model_ports:
            model.bind_execution(invocation["invocation_id"])
        if self.network_transport is not None:
            self.network_transport.bind_execution(invocation['invocation_id'])
        feedback_updates, diagnostic_refs = (), ()
        escalation_updates = ()
        bounded_response_stop = None
        from .research_memory import ContextBudgetExceeded
        try:
            from .output_feedback import exhausted_feedback, exhausted_operation
            blocked = exhausted_feedback(self.store.view(), invocation)
            failed_operation = exhausted_operation(self.store.view(), invocation)
            from .scientific_action_progress import repeated
            repeated_action = repeated(self.store.view(), invocation['capability_id'], invocation['inputs'], invocation=invocation)
            from .candidate_id_delivery import selected as id_delivery, require_consumer
            if id_delivery(self.store.view(), invocation) is not None:
                require_consumer(skill, self.store)
                result = skill.execute(invocation)
            elif repeated_action is not None:
                from .scientific_action_progress import exclusion
                diagnostic_refs = (self.store.put_object('research_artifact', exclusion(invocation, repeated_action)),)
                from .skill_contracts import build_skill_result
                result = build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                    status='failed', outcome='not_assessed', failure_class='plan_error',
                    reason_code='scientific_action_not_executed_unchanged_materials', outputs={},
                    output_artifact_sha256=[diagnostic_refs[0].sha256], usage=dict(cost_microusd=0,model_calls=0,network_requests=0,executor_calls=1),
                    created_at=created_at)
            elif blocked is None and failed_operation is None:
                result = skill.execute(invocation)
            else:
                from .skill_contracts import build_skill_result
                diagnostic_refs = (failed_operation if failed_operation is not None else
                                   self.store.view().reference('output_feedback', blocked['feedback_id']),)
                result = build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                    status='failed', outcome='not_assessed', failure_class='plan_error',
                    reason_code='unchanged_input_exhausted_choose_other_materials_or_strategy', outputs={},
                    output_artifact_sha256=[], usage=dict(cost_microusd=0,model_calls=0,network_requests=0,executor_calls=1),
                    created_at=created_at)
        except ContextBudgetExceeded as error:
            from .context_management import suspend
            return suspend(self.store, turn, prepared_ref, error)
        except ModelOutputError as error:
            from .skill_contracts import build_skill_result
            models = [m for m in self.model_ports if m.call_ids]
            if not models:
                raise
            from .proposal_response_protocol import recovery_enabled
            if (invocation['capability_id'] == 'proposal.hypothesis.select'
                    and 'fixed_comparison_incomplete' in error.errors
                    and recovery_enabled(self.store.view())):
                bounded_response_stop = dict(error_type='fixed_comparison_incomplete',
                    message=error.errors['fixed_comparison_incomplete'])
            receipts = [r for m in models for r in m.receipts]
            diagnostic_refs = tuple(self.store.put_object('research_artifact', r) for r in receipts)
            usages = [u for m in models for u in m.usages]
            usage = {k: sum(u[k] for u in usages) for k in ('cost_microusd','model_calls','network_requests')}
            usage['executor_calls'] = 1
            result = build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                status='failed', outcome='not_assessed', failure_class='plan_error',
                reason_code=('proposal_scientific_revision_required' if 'proposal_scientific_revision_required' in error.errors else 'model_output_invalid'),
                outputs={}, output_artifact_sha256=[], usage=usage, created_at=created_at)
            _, update = prepare_feedback(self.store, error, role=models[-1].role, capability=selected['capability_id'],
                created_at=created_at, call_ids=[c for m in models for c in m.call_ids],
                receipts=diagnostic_refs, prepared_ref=prepared_ref)
            from .store_v2 import StateUpdate
            feedback_updates = (update, *(StateUpdate('output_receipts', ref.sha256, ref) for ref in diagnostic_refs
                if self.store.view().reference('output_receipts', ref.sha256) is None))
            diagnostic_refs = (*diagnostic_refs, update.value)
            from .proposal_composition import CompositeScientificRevisionRequired
            if isinstance(error, CompositeScientificRevisionRequired):
                from .proposal_escalation import build_record, COLLECTION
                escalation = self.store.put_object('proposal_escalation',
                    build_record(self.store.view(),invocation,error))
                escalation_updates = (StateUpdate(COLLECTION,escalation.sha256,escalation),)
                diagnostic_refs = (*diagnostic_refs,escalation)
        source = self.store.head()
        from .store_v2 import StateUpdate
        compositions = tuple(ref for m in self.model_ports for ref in getattr(m,'compositions',()))
        reuses = tuple(ref for m in self.model_ports for ref in getattr(m,'reuses',()))
        diagnostic_refs = (*diagnostic_refs,*compositions,*reuses)
        batch = prepare_research_execution_batch(self.store, prepared_ref=prepared_ref, result=result, audit_refs=diagnostic_refs)
        from .task_control import prepare_research_request_result_updates
        request_updates = prepare_research_request_result_updates(
            self.store,
            plan_node_id=invocation["plan_node_id"],
            capability_id=invocation["capability_id"],
            result=result,
            created_at=created_at,
            output_refs=batch.audit_refs,
        )
        if request_updates:
            batch = CommitBatch(
                (*batch.updates, *request_updates),
                batch.audit_refs,
                batch.reason,
                batch.terminal,
            )
        composition_updates = tuple(StateUpdate('output_compositions',self.store.read_object(ref)['call_id'],ref) for ref in compositions)
        reuse_updates = []
        for ref in reuses:
            value = self.store.read_object(ref)
            call = self.store.view().get('model_calls',value['call_id'])
            request = self.store.read_object(ObjectRef.parse(call['request_ref']))
            from .output_context import scientific_suffix
            key = invocation['invocation_id']+':'+scientific_suffix(request['operation_id'])
            reuse_updates.append(StateUpdate('output_reuses',key,ref))
        batch = CommitBatch((*batch.updates, *feedback_updates, *escalation_updates, *composition_updates, *reuse_updates), batch.audit_refs, batch.reason, batch.terminal)
        from .run_control import summary_updates
        summary = summary_updates(self.store, created_at=created_at, lightweight=True,
                                  pending_updates=batch.updates)
        batch = CommitBatch((*batch.updates, *summary), batch.audit_refs, batch.reason, batch.terminal)
        calls = []
        from .output_context import consumed_calls
        managed_calls = consumed_calls(self.store.view())
        from .model_recovery import active_calls
        for key, record in active_calls(self.store.view()):
            request = self.store.read_object(ObjectRef.parse(record["request_ref"]))
            if request["operation_id"].startswith(invocation["invocation_id"] + ":model:") and key not in managed_calls:
                calls.append(key)
        if calls:
            committed = ModelCallJournal(self.store).commit_science(calls, batch.updates,
                audit_refs=batch.audit_refs, expected_head=source)
        else:
            committed = self.store.commit(source, batch)
        if bounded_response_stop is not None:
            self.pause(created_at=created_at, reason_code='model_output_invalid',
                diagnostic=bounded_response_stop)
            return self.store.head()
        if result['status'] == 'failed' and calls:
            from .proposal_delivery_admission import response_repair_available
            view = self.store.view()
            last = view.get('model_calls', calls[-1])
            request = view.read_object(ObjectRef.parse(last['request_ref']))
            if response_repair_available(view, request) is False:
                self.pause(created_at=created_at, reason_code='model_output_invalid',
                    diagnostic=dict(error_type='response_remedy_exhausted',
                        message='The stage remedy is exhausted; preserve the failed output and stop.'))
                return self.store.head()
        from .research_revision import record_pending_autonomous_request
        if record_pending_autonomous_request(self.store, created_at=created_at):
            return self.store.head()
        return committed

    def initialize_control(self, *, created_at):
        from .run_control import control_batch, validate_control_transition
        if validate_control_transition not in self.store._validators.values():
            raise StateStoreError("Continuous operation requires the run control validator.")
        if self.store.view().get('run_control', 'current') is None:
            self.store.commit(self.store.head(), control_batch(self.store, status='running',
                reason_code='initialized', created_at=created_at))

    def status(self, *, fast=False):
        from .run_control import run_status
        return run_status(self.store.view(), fast=fast)

    def pause(self, *, created_at, reason_code='user_paused', diagnostic=None):
        from .run_control import control_batch
        if self.status()['status'] == 'running':
            self.store.commit(self.store.head(), control_batch(self.store, status='paused',
                reason_code=reason_code, created_at=created_at, diagnostic=diagnostic))
        return self.status()

    def _boundary_budget_ledger(self):
        ledgers = {id(ledger): ledger for model in self.model_ports
                   if (ledger := getattr(getattr(model, 'transport', None), 'ledger', None)) is not None}
        if len(ledgers) > 1:
            raise StateStoreError('Design readiness requires one shared campaign ledger across model ports.')
        return next(iter(ledgers.values()), None)

    def resume(self, *, created_at, verify=False):
        from .run_control import control_batch
        from .connection_recovery import connection_status
        if verify:
            self.store.verify()
        from .model_recovery import active_calls
        if any(call['phase'] == 'dispatched' for _, call in active_calls(self.store.view())):
            return self.pause(created_at=created_at, reason_code='model_response_uncertain')
        from .stage_boundary import pause_if_reached
        if pause_if_reached(self.store, created_at=created_at, budget_ledger=self._boundary_budget_ledger()):
            return self.status()
        status=self.status()['status']
        if status == 'paused' or status == 'running' and connection_status(self.store.view()):
            self.store.commit(self.store.head(), control_batch(self.store, status='running',
                reason_code='resumed', created_at=created_at))
        return self.status()

    def step(self, *, created_at, policy_model=None):
        from .cooperative_pause import PauseRequested
        from .stage_boundary import StageBoundaryReached
        from .call_journal import CallOutcomeUnknown
        from .connection_recovery import ConnectionUnavailable
        from .model_budget_state import ModelBudgetExceeded
        from .network_state import NetworkBudgetExceeded
        from .research_memory import ContextBudgetExceeded
        from edara.llm.budget import LLMBudgetError
        from .model_transport import ProviderOutputTruncated, ProviderOutputEmpty
        from .container_execution import ExecutorUnavailable
        from .api_analysis import OracleUnavailable
        from .decisions import DecisionFailure
        from .paper_skills import PaperCompileUnavailable
        from .policy_output_context import PolicyOutputManagementBlocked
        from .proposal_composition import PartCapacityUnavailable
        from .proposal_review_readable import ReviewTrialFailed
        from .preparation_delivery import PreparationBudgetUnavailable
        try:
            result = self._step(created_at=created_at, policy_model=policy_model)
        except PreparationBudgetUnavailable as error:
            return self._finish(self.pause(created_at=created_at,reason_code='preparation_budget_insufficient',
                diagnostic=dict(error_type=type(error).__name__,message=str(error))),created_at)
        except ReviewTrialFailed as error:
            return self._finish(self.pause(created_at=created_at, reason_code='model_output_invalid',
                diagnostic=dict(error_type=error.category, message=str(error))), created_at)
        except StageBoundaryReached:
            return self._finish(self.pause(created_at=created_at, reason_code='stage_boundary_reached'), created_at)
        except PauseRequested:
            return self._finish(self.pause(created_at=created_at, reason_code='user_paused'), created_at)
        except ExecutorUnavailable as error:
            return self._finish(self.pause(created_at=created_at, reason_code=error.reason_code), created_at)
        except PaperCompileUnavailable:
            return self._finish(self.pause(created_at=created_at, reason_code='paper_compile_failed'), created_at)
        except ConnectionUnavailable:
            return self._finish(self.pause(created_at=created_at, reason_code='connection_unavailable'), created_at)
        except ModelBudgetExceeded:
            return self._finish(self.pause(created_at=created_at, reason_code='model_budget_exhausted'), created_at)
        except NetworkBudgetExceeded:
            return self._finish(self.pause(created_at=created_at, reason_code='network_budget_exhausted'), created_at)
        except PolicyOutputManagementBlocked:
            return self._finish(self.pause(created_at=created_at,
                reason_code='context_management_blocked'), created_at)
        except PartCapacityUnavailable as error:
            return self._finish(self.pause(created_at=created_at,
                reason_code='context_management_blocked',
                diagnostic=dict(error_type=type(error).__name__, message=str(error))), created_at)
        except ContextBudgetExceeded:
            # No selected scientific invocation exists here (usually Policy).
            # Never spin without a durable change or repeat an identical request.
            return self._finish(self.pause(created_at=created_at,
                reason_code='context_management_blocked'), created_at)
        except CallOutcomeUnknown as error:
            recovered = self._recover_pending_models(created_at=created_at)
            if recovered is not None:
                return self._finish(recovered, created_at)
            return self._finish(self.pause(
                created_at=created_at,
                reason_code='model_response_uncertain',
                diagnostic={'error_type': type(error).__name__, 'message': str(error)},
            ), created_at)
        except OracleUnavailable as error:
            return self._finish(self.pause(created_at=created_at, reason_code="analysis_capability_unavailable",
                diagnostic=dict(error_type=type(error).__name__, message=str(error))), created_at)
        except DecisionFailure as error:
            return self._finish(self.pause(created_at=created_at, reason_code="decision_service_failed",
                diagnostic=dict(error_type=type(error).__name__, message=str(error))), created_at)
        except ProviderOutputTruncated:
            return self._finish(self.pause(created_at=created_at, reason_code='model_output_truncated'), created_at)
        except ProviderOutputEmpty:
            return self._finish(self.pause(created_at=created_at, reason_code='model_output_empty'), created_at)
        except LLMBudgetError as error:
            from .experiment_commitment import BUDGET_STOP_CODES
            if error.code in BUDGET_STOP_CODES | {'research_request_budget_exhausted','research_request_query_exhausted'}:
                return self._finish(self.pause(created_at=created_at, reason_code=error.code), created_at)
            if error.code != 'budget_exhausted':
                raise
            reason = {'calls':'campaign_call_limit_reached', 'tokens':'campaign_token_limit_reached'}.get(
                error.limit, 'monetary_budget_exhausted')
            return self._finish(self.pause(created_at=created_at, reason_code=reason), created_at)
        except Exception as error:
            from .model_recovery import is_recovery_error
            # A pending call must not hide an unrelated storage or validation
            # failure. Only a classified transport error can enter recovery.
            if not is_recovery_error(error):
                raise
            recovered = self._recover_pending_models(created_at=created_at)
            if recovered is not None:
                return self._finish(recovered, created_at)
            if self._uncertain_delivery() is None:
                raise
            return self._finish(
                self.pause(created_at=created_at, reason_code=self._uncertain_delivery()),
                created_at,
            )
        return self._finish(result, created_at)

    def _finish(self, result, created_at):
        from .stage_checkpoints import record_latest
        from .stage_boundary import pause_if_reached
        record_latest(self.store)
        if pause_if_reached(self.store, created_at=created_at, budget_ledger=self._boundary_budget_ledger()):
            return self.status()
        return result

    def _recover_pending_models(self, *, created_at):
        from .cooperative_pause import check_pause, PauseRequested
        from .model_budget_state import ModelBudgetExceeded
        from edara.llm.budget import LLMBudgetError
        from .model_recovery import active_calls, auto_prepare
        from .stage_boundary import pause_if_reached
        try:
            check_pause()
        except PauseRequested:
            return self.pause(created_at=created_at, reason_code='user_paused')
        if self.store.view().get('run_control', 'current')['status'] != 'running':
            return None
        if pause_if_reached(self.store, created_at=created_at, budget_ledger=self._boundary_budget_ledger()):
            return self.status()
        from .review_handoff import stop_reason
        trial_stop = stop_reason(self.store.view())
        if trial_stop:
            return self.pause(created_at=created_at, reason_code='model_response_uncertain',
                diagnostic=dict(error_type=trial_stop, message='Review continuation reached its authorized handoff; inspect saved delivery and revision state before another request.'))
        changed = False
        for key, call in active_calls(self.store.view()):
            if call['phase'] != 'dispatched':
                continue
            try:
                result = auto_prepare(self.store, key)
            except PauseRequested:
                return self.pause(created_at=created_at, reason_code='user_paused')
            except ModelBudgetExceeded:
                return self.pause(created_at=created_at, reason_code='model_budget_exhausted')
            except LLMBudgetError as error:
                if error.code != 'budget_exhausted':
                    raise
                reason = {'calls': 'campaign_call_limit_reached', 'tokens': 'campaign_token_limit_reached'}.get(
                    error.limit, 'monetary_budget_exhausted')
                return self.pause(created_at=created_at, reason_code=reason)
            if result['status'] == 'ineligible':
                return self.pause(created_at=created_at, reason_code=result['pause_reason'],
                                  diagnostic=result['diagnostic'])
            if result['status'] == 'exhausted':
                return self.pause(created_at=created_at, reason_code='model_recovery_exhausted')
            changed = changed or result['status'] == 'prepared'
        return self.status() if changed else None

    def _uncertain_delivery(self):
        view = self.store.view()
        from .model_recovery import active_calls
        if any(call['phase'] == 'dispatched' for _,call in active_calls(view)):
            return 'model_response_uncertain'
        if any((row:=view.read_object(ref))['phase'] == 'prepared'
               and not (view.get('connection_recovery',row['invocation_id']) is not None
                        and view.get('model_calls',row['invocation_id'])['phase']=='prepared')
               for _,ref in view.references('network_operations')):
            return 'network_response_uncertain'
        return None

    def _step(self, *, created_at, policy_model=None):
        from .operator_commands import consume_pending
        consume_pending(self.store)
        from .run_control import control_batch, control_config, derive_completion
        state = self.status()
        if state['status'] != 'running':
            return state
        from .review_handoff import stop_reason
        trial_stop = stop_reason(self.store.view())
        if trial_stop:
            return self.pause(created_at=created_at, reason_code='user_paused',
                diagnostic=dict(error_type=trial_stop, message='Review continuation reached its authorized handoff; inspect saved delivery and revision state before another request.'))
        from .retained_review import awaiting_capacity, consumption_complete
        if awaiting_capacity(self.store.view()) and consumption_complete(self.store.view()):
            return self.pause(created_at=created_at, reason_code='capacity_reauthorization_required')
        from .cooperative_pause import check_pause
        from .stage_boundary import pause_if_reached
        check_pause()
        if pause_if_reached(self.store, created_at=created_at, budget_ledger=self._boundary_budget_ledger()):
            return self.status()
        from .research_revision import record_pending_autonomous_request
        record_pending_autonomous_request(self.store, created_at=created_at)
        from .preparation_resources import reconcile
        from .resource_state import reconcile as reconcile_resources
        reconcile_resources(self.store)
        reconcile(self.store)
        # Resolve unknown transmissions before suspending unsent downstream work.
        recovered = self._recover_pending_models(created_at=created_at)
        if recovered is not None:
            return recovered
        if self._uncertain_delivery() is not None:
            return self.pause(created_at=created_at, reason_code=self._uncertain_delivery())
        from .preparation_holds import reconcile as hold_prepared_dependencies
        if hold_prepared_dependencies(self.store):
            return self.status()
        from .scientific_revision import reconcile as request_scientific_revision
        if request_scientific_revision(self.store,created_at=created_at):
            return self.status()
        from .preparation_revision import reconcile as request_preparation_contract
        if request_preparation_contract(self.store, created_at=created_at):
            return self.status()
        from .engineering_repair import pending_repair
        from .context_management import pending_plans
        repair = pending_repair(self.store.view())
        if repair is not None and not pending_plans(self.store.view()):
            if state['remaining']['steps'] == 0:
                return self.pause(created_at=created_at, reason_code='step_budget_exhausted')
            if state['remaining']['executor_calls'] == 0 and repair['prepared_ref'] is None:
                return self.pause(created_at=created_at, reason_code='executor_budget_exhausted')
            self.execute_pending(created_at=created_at, repair=repair)
            return self.status()
        turn = pending_turn(self.store.view())
        if turn is None:
            if self.research_context is not None and not (policy_model and policy_model.pending_view()):
                self.research_context.synchronize(self.store)
            if state['remaining']['steps'] == 0:
                return self.pause(created_at=created_at, reason_code='step_budget_exhausted')
            turn = self.select_next(created_at=created_at, policy_model=policy_model)
            if turn is None:
                return self.status()
        action = turn['selected_action']['action_type']
        if action == 'execute_skill':
            if (state['remaining']['executor_calls'] == 0
                    and self.store.view().reference('turn_invocations', turn['turn_id']) is None):
                return self.pause(created_at=created_at, reason_code='executor_budget_exhausted')
            self.execute_pending(created_at=created_at)
        elif action == 'pause':
            self.store.commit(self.store.head(), control_batch(self.store, status='paused',
                reason_code='policy_paused', created_at=created_at, turn_id=turn['turn_id']))
        elif action == 'propose_plan_delta':
            from .discovery_planning import prepare_discovery_batch
            self.store.commit(self.store.head(), prepare_discovery_batch(self.store, turn, created_at=created_at))
        elif action == 'propose_finish':
            from .native_proposal_state import target_completion, completion_status
            from .run_control import CompletionMaterialsUnavailable
            try:
                completion = target_completion(self.store.view())
            except CompletionMaterialsUnavailable as error:
                self.store.commit(self.store.head(), control_batch(self.store, status='paused',
                    reason_code='completion_materials_unavailable', created_at=created_at,
                    turn_id=turn['turn_id'],
                    diagnostic={'error_type': type(error).__name__, 'message': str(error)}))
                return self.status()
            target = control_config(self.store.view())['target']
            status = completion_status(completion, target)
            reason = 'completed' if status == 'completed' else ('evidence_gate_passed' if status == 'running' else 'completion_rejected')
            self.store.commit(self.store.head(), control_batch(self.store, status=status,
                reason_code=reason, created_at=created_at, turn_id=turn['turn_id'], completion=completion))
        elif action == 'research_request':
            from .task_control import prepare_research_request_batch
            self.store.commit(
                self.store.head(),
                prepare_research_request_batch(
                    self.store,
                    turn=turn,
                    created_at=created_at,
                ),
            )
        elif action == 'proposal_adjudicate':
            from .proposal_w06 import prepare_adjudication_batch
            selected_decision = turn['selected_action'].get('adjudication_decision', 'accept_limited')
            if turn.get('policy_decision') is not None:
                reason = str(turn['policy_decision'].get('reason_code', ''))
                if reason.startswith('adjudicate_'):
                    selected_decision = reason.removeprefix('adjudicate_')
            self.store.commit(self.store.head(), prepare_adjudication_batch(
                self.store, turn=turn, created_at=created_at, decision=selected_decision))
        elif action == 'task_control':
            from .task_control import (
                active_direction,
                prepare_direction_control_batch,
            )
            view = self.store.view()
            current = active_direction(view)
            if current is None:
                raise StateStoreError('Direction control requires one active direction.')
            kind = turn['selected_action'].get('control_kind')
            if kind not in {'reconsider_direction', 'close_direction', 'switch_direction', 'finish_exploration'}:
                raise StateStoreError('Selected direction control is unknown.')
            selected = turn['selected_action']
            self.store.commit(self.store.head(), prepare_direction_control_batch(
                self.store,
                turn_id=turn['turn_id'],
                current_direction=current,
                control_kind=kind,
                reason_code=str(selected.get('reason_code', kind)),
                created_at=created_at,
                summary=str(selected.get('summary', '')),
                limitations=selected.get('limitations', ()),
                preserved_refs=selected.get('preserved_refs'),
                outcome=str(selected.get('outcome', 'exploration_finished')),
            ))
        elif action == 'context_management':
            self._commit_context_management(turn=turn, created_at=created_at)
        else:
            raise StateStoreError('Selected control action is not connected: ' + action)
        return self.status()

    def _commit_context_management(self, *, turn, created_at):
        from .context_management import execute_management
        return execute_management(self, turn)

    def run(self, *, clock, policy_model=None, stop_requested=lambda: False):
        state = self.status()
        while state['status'] == 'running':
            if stop_requested():
                return self.pause(created_at=clock(), reason_code='user_paused')
            state = self.step(created_at=clock(), policy_model=policy_model)
        return state
