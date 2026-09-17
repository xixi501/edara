from __future__ import annotations

from edara.errors import ArtifactValidationError

from .discovery_planning import current_intent
from .call_journal import ModelCallJournal, validate_call_transition
from .evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from .execution_state import prepare_skill, read_skill_executions, validate_execution_transition
from .plan_state import read_plan, prepare_plan_updates, validate_plan_transition
from .research_kernel import native_kernel, minimum_research_evidence_nodes
from .policy import POLICY_VIEW_V3_SCHEMA, POLICY_VIEW_V4_SCHEMA, validate_agent_policy_view_v3
from .research_execution_state import prepare_research_execution_batch, validate_research_execution_transition
from .skill_contracts import build_skill_invocation
from .store_v2 import CommitBatch, ObjectRef, StateStoreError
from .task_state import read_task_root, validate_task_transition
from .turn_state import pending_turn, prepare_turn_batch, validate_turn_transition
from .output_feedback import ModelOutputError, prepare_feedback, prior_policy_failure

class NativeResearchLoop:
    """Selection and completion remain Kernel-owned; this executes one pending turn.

The run factory supplies frozen Skills, model ports and external resource limits.
No writer fallback, implicit provider creation, or unbounded run loop is provided.
    """

    def __init__(self, store, *, registry, model_ports=(), network_transport=None,
                 research_context=None, projection_coordinator=None):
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
        self.projection_coordinator = projection_coordinator
        if store.view().get('run_control', 'current') is not None:
            from .run_control import control_config
            from .native_proposal_state import validate_native_proposal_transition, PROPOSAL_CODECS
            if control_config(store.view())['target'] in {'proposal-prefix', 'exploratory-experiment'}:
                if (validate_native_proposal_transition not in store._validators.values() or any(
                        store._codecs.get((codec.kind, codec.schema)) != codec for codec in PROPOSAL_CODECS)):
                    raise StateStoreError('Native Proposal lacks its frozen codecs and domain validator.')
        if research_context is not None:
            from .research_memory_sources import validate_native_memory_transition
            from .research_context import validate_native_context_transition
            if any(v not in store._validators.values() for v in
                   (validate_native_memory_transition, validate_native_context_transition)):
                raise StateStoreError('Native memory lacks its source and context validators.')

    @property
    def kernel(self):
        return native_kernel(self.store.view())

    def initialize_plan(self, *, created_at, checkpoint=None):
        view = self.store.view()
        if read_plan(view) is not None:
            raise StateStoreError("Native research initialization requires an absent plan.")
        root = read_task_root(view)
        from .run_control import control_config
        target = control_config(view)['target']
        if checkpoint is not None:
            from .research_checkpoint import checkpoint_plan_node

            frame = checkpoint_plan_node(checkpoint)
        elif target == 'exploratory-experiment':
            from .exploration_basis import EXPLORATION_BIND_CAPABILITY
            from .research_capability_routing import research_node
            adopted = view.reference('experiment_inputs', 'current')
            reference = adopted or view.reference('exploration_basis', 'current')
            if reference is None:
                # New research starts from the captured topic. Explicit basis
                # and reviewed-input imports remain available for historical
                # continuation, but are not a prerequisite for a new topic.
                frame = minimum_research_evidence_nodes()[0]
                frame["state"] = "ready"
            else:
                frame = research_node('experiment.design.adopt' if adopted is not None else EXPLORATION_BIND_CAPABILITY, [],
                                      {('input_bundle_sha256' if adopted is not None else 'basis_sha256'): reference.sha256}, state='ready')
        else:
            frame = minimum_research_evidence_nodes()[0]
            frame["state"] = "ready"
        updates = prepare_plan_updates(self.store, expected_head=view.state_ref,
            plan_id="plan-" + root["task_id"].removeprefix("task-"), nodes=[frame], created_at=created_at)
        return self.store.commit(view.state_ref, CommitBatch(updates, reason="research_plan_initialized"))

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
        if (set(remaining_budget) != {"cost_microusd", "input_tokens", "output_tokens", "model_calls", "steps"}
                or any(type(value) is not int or value < 0 for value in remaining_budget.values())
                or remaining_budget["steps"] == 0):
            raise StateStoreError("Native selection requires remaining step budget.")
        from .output_feedback import repeated_failure
        if repeated_failure(view) is not None:
            self.pause(created_at=created_at, reason_code="model_output_stagnation")
            return None
        plan = read_plan(view)
        if plan is None:
            raise StateStoreError("Initialize the native research plan before selecting work.")
        prepared = self.kernel.prepare_turn(plan=plan)
        from .research_progress import strategy_stagnated

        if strategy_stagnated(view):
            from .research_evidence_skills import QUERY_PLAN_CAPABILITY

            stale = [
                node for node in plan['nodes']
                if node['state'] in {'ready', 'pending'}
                and node['capability_id'] == QUERY_PLAN_CAPABILITY
            ]
            if stale:
                stale_ids = {node['node_id'] for node in stale}
                nodes = [
                    {**node, 'state': 'invalidated'} if node['node_id'] in stale_ids else node
                    for node in plan['nodes']
                ]
                self.store.commit(
                    view.state_ref,
                    CommitBatch(
                        prepare_plan_updates(
                            self.store,
                            expected_head=view.state_ref,
                            plan_id=plan['plan_id'],
                            nodes=nodes,
                            created_at=created_at,
                        ),
                        reason='stagnation_query_plan_retired',
                    ),
                )
                view = self.store.view()
                plan = read_plan(view)
                prepared = self.kernel.prepare_turn(plan=plan)
                if prepared.auto_action is None and not prepared.legal_actions:
                    self.pause(
                        created_at=created_at,
                        reason_code='policy_strategy_stagnation',
                    )
                    return None
            else:
                non_pause = [
                    action for action in prepared.legal_actions
                    if action.get('capability_id') != QUERY_PLAN_CAPABILITY
                    and action.get('action_type') != 'pause'
                ]
                auto = prepared.auto_action
                if (
                    not non_pause
                    and (auto is None or auto.get('capability_id') == QUERY_PLAN_CAPABILITY)
                ):
                    self.pause(
                        created_at=created_at,
                        reason_code='policy_strategy_stagnation',
                    )
                    return None
        if prepared.auto_action is not None:
            batch = prepare_turn_batch(self.store, source_state_ref=view.state_ref, created_at=created_at,
                selected_action=prepared.auto_action, auto_rule_id=prepared.auto_rule_id)
            self.store.commit(view.state_ref, batch)
        else:
            if policy_model is None:
                raise StateStoreError("A scientific choice requires the run's explicit Policy model.")
            root = read_task_root(view)
            fields = ("observation_id", "plan_node_id", "status", "outcome", "failure_class",
                      "reason_code", "outputs", "evidence_status")
            observations = [{key: item["observation"][key] for key in fields}
                            for item in read_skill_executions(view)[-8:]]
            saved_view = policy_model.pending_view()
            policy_view = saved_view or validate_agent_policy_view_v3({"schema_version": POLICY_VIEW_V4_SCHEMA if prepared.materials is not None else POLICY_VIEW_V3_SCHEMA,
                **({"materials":list(prepared.materials)} if prepared.materials is not None else {}),
                "source_state_ref": view.state_ref.as_dict(),
                **{key: root[key] for key in ("objective", "constraints", "stop_conditions", "uncertainties")},
                "plan_node": {key: prepared.plan_node[key] for key in ("node_id", "capability_id", "state")},
                "observations": observations, "legal_actions": list(prepared.legal_actions),
                "remaining_budget": dict(remaining_budget), "prior_policy_failure": prior_policy_failure(view),
                "research_intent": current_intent(view),
                "obligations": self.kernel.policy_obligations(prepared)})
            if policy_view['prior_policy_failure'] is not None and policy_view['prior_policy_failure'].get('unchanged_attempts',0) >= 3:
                self.pause(created_at=created_at, reason_code='policy_output_stagnation')
                return None
            try:
                decision = policy_model.decide(policy_view)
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
                    created_at=created_at, call_ids=[policy_model.last_call_id], policy_view=policy_view)
                ModelCallJournal(self.store).commit_science(policy_model.last_call_id, (update,),
                    audit_refs=(update.value,), expected_head=self.store.head())
                return None
            selected = next(action for action in policy_view["legal_actions"]
                            if action["action_id"] == decision["selected_action_id"])
            from .store_v2 import StateRef

            batch = prepare_turn_batch(self.store, source_state_ref=StateRef.parse(policy_view["source_state_ref"]), created_at=created_at,
                selected_action=selected, policy_view=policy_view, policy_decision=decision,
                model_call_id=policy_model.last_call_id)
            ModelCallJournal(self.store).commit_science(policy_model.last_call_id, batch.updates,
                audit_refs=batch.audit_refs, expected_head=self.store.head())
        return pending_turn(self.store.view())

    def execute_pending(self, *, created_at):
        view = self.store.view()
        turn = pending_turn(view)
        if turn is None or turn["selected_action"]["action_type"] != "execute_skill":
            raise StateStoreError("Native execution requires a durably selected Skill turn.")
        selected = turn["selected_action"]
        skill = self.registry.resolve(selected["capability_id"])
        prepared_ref = view.reference("turn_invocations", turn["turn_id"])
        if prepared_ref is None:
            inputs = self.kernel.prepare_native_invocation(view=view, capability_id=selected["capability_id"],
                                                           plan_node_id=selected["plan_node_id"]).inputs
            root = read_task_root(view)
            permissions = skill.skill_spec["required_permissions"]
            if any(root["permission_ceiling"].get(permission) is not True for permission in permissions):
                raise StateStoreError("Selected Skill exceeds the task permission ceiling.")
            invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=view.state_ref.as_dict(),
                plan_node_id=selected["plan_node_id"], granted_permissions=permissions, inputs=inputs, created_at=created_at)
            prepared_ref = prepare_skill(self.store, skill_spec=skill.skill_spec, invocation=invocation, turn_id=turn["turn_id"])
        prepared = self.store.read_object(prepared_ref)
        if prepared["skill_spec"] != skill.skill_spec:
            raise StateStoreError("Resumed Skill differs from its durable preparation.")
        invocation = prepared["invocation"]
        for model in self.model_ports:
            model.bind_execution(invocation["invocation_id"])
        if self.network_transport is not None:
            self.network_transport.bind_execution(invocation['invocation_id'])
        feedback_updates, diagnostic_refs = (), ()
        try:
            from .output_feedback import exhausted_feedback
            blocked = exhausted_feedback(self.store.view(), invocation)
            if blocked is None:
                result = skill.execute(invocation)
            else:
                from .skill_contracts import build_skill_result
                diagnostic_refs = (self.store.view().reference('output_feedback', blocked['feedback_id']),)
                result = build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                    status='failed', outcome='not_assessed', failure_class='plan_error',
                    reason_code='unchanged_input_exhausted_choose_other_materials_or_strategy', outputs={},
                    output_artifact_sha256=[], usage=dict(cost_microusd=0,model_calls=0,network_requests=0,executor_calls=1),
                    created_at=created_at)
        except ArtifactValidationError as error:
            from .skill_contracts import build_skill_result
            models = [m for m in self.model_ports if m.call_ids]
            if not models:
                raise
            if not isinstance(error, ModelOutputError):
                error = ModelOutputError(str(error))
            receipts = [r for m in models for r in m.receipts]
            diagnostic_refs = tuple(self.store.put_object('research_artifact', r) for r in receipts)
            usages = [u for m in models for u in m.usages]
            usage = {k: sum(u[k] for u in usages) for k in ('cost_microusd','model_calls','network_requests')}
            usage['executor_calls'] = 1
            result = build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                status='failed', outcome='not_assessed', failure_class='plan_error',
                reason_code='model_output_invalid', outputs={}, output_artifact_sha256=[], usage=usage, created_at=created_at)
            _, update = prepare_feedback(self.store, error, role=models[-1].role, capability=selected['capability_id'],
                created_at=created_at, call_ids=[c for m in models for c in m.call_ids],
                receipts=diagnostic_refs, prepared_ref=prepared_ref)
            from .store_v2 import StateUpdate
            feedback_updates = (update, *(StateUpdate('output_receipts', ref.sha256, ref) for ref in diagnostic_refs
                if self.store.view().reference('output_receipts', ref.sha256) is None))
            diagnostic_refs = (*diagnostic_refs, update.value)
        source = self.store.head()
        from .store_v2 import StateUpdate
        formats = [pair for model in self.model_ports for pair in getattr(model,'format_calls',())]
        if formats and not feedback_updates:
            from .skill_contracts import build_skill_result
            refs = tuple(self.store.put_object('research_artifact',receipt) for receipt,_ in formats)
            usage = dict(result['usage'])
            for key in ('cost_microusd','model_calls','network_requests'):
                usage[key] += sum(item[key] for _,item in formats)
            result = build_skill_result(skill_spec=skill.skill_spec,invocation=invocation,
                status=result['status'],outcome=result['outcome'],failure_class=result['failure_class'],
                reason_code=result['reason_code'],outputs=result['outputs'],
                output_artifact_sha256=[*result['output_artifact_sha256'],*(ref.sha256 for ref in refs)],
                usage=usage,created_at=result['created_at'])
            diagnostic_refs = (*diagnostic_refs,*refs)
        compositions = tuple(ref for m in self.model_ports for ref in getattr(m,'compositions',()))
        reuses = tuple(ref for m in self.model_ports for ref in getattr(m,'reuses',()))
        diagnostic_refs = (*diagnostic_refs,*compositions,*reuses)
        batch = prepare_research_execution_batch(self.store, prepared_ref=prepared_ref, result=result, audit_refs=diagnostic_refs)
        composition_updates = tuple(StateUpdate('output_compositions',self.store.read_object(ref)['call_id'],ref) for ref in compositions)
        reuse_updates = []
        for ref in reuses:
            value = self.store.read_object(ref)
            call = self.store.view().get('model_calls',value['call_id'])
            request = self.store.read_object(ObjectRef.parse(call['request_ref']))
            key = invocation['invocation_id']+':'+request['operation_id'].split(':model:',1)[1]
            reuse_updates.append(StateUpdate('output_reuses',key,ref))
        batch = CommitBatch((*batch.updates, *feedback_updates, *composition_updates, *reuse_updates), batch.audit_refs, batch.reason, batch.terminal)
        calls = []
        from .model_recovery import active_calls
        for key, record in active_calls(self.store.view()):
            request = self.store.read_object(ObjectRef.parse(record["request_ref"]))
            if request["operation_id"].startswith(invocation["invocation_id"] + ":model:"):
                calls.append(key)
        if calls:
            return ModelCallJournal(self.store).commit_science(calls, batch.updates,
                audit_refs=batch.audit_refs, expected_head=source)
        return self.store.commit(source, batch)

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

    def pause(self, *, created_at, reason_code='user_paused'):
        from .run_control import control_batch
        if self.status()['status'] == 'running':
            self.store.commit(self.store.head(), control_batch(self.store, status='paused',
                reason_code=reason_code, created_at=created_at))
        return self.status()

    def resume(self, *, created_at, verify=True):
        from .run_control import control_batch
        from .connection_recovery import connection_status
        if verify:
            self.store.verify()
        status=self.status()['status']
        if status == 'paused' or status == 'running' and connection_status(self.store.view()):
            self.store.commit(self.store.head(), control_batch(self.store, status='running',
                reason_code='resumed', created_at=created_at))
        return self.status()

    def step(self, *, created_at, policy_model=None):
        from .codex_coding import CodingUnavailable
        from .connection_recovery import ConnectionUnavailable
        from .model_budget_state import ModelBudgetExceeded
        from .network_state import NetworkBudgetExceeded
        from .research_memory import ContextBudgetExceeded
        from edara.llm.budget import LLMBudgetError
        from .model_transport import ProviderOutputTruncated, ProviderOutputEmpty
        from .container_execution import ExecutorUnavailable
        from .paper_skills import PaperCompileUnavailable
        try:
            result = self._step(created_at=created_at, policy_model=policy_model)
        except CodingUnavailable as error:
            return self._finish(self.pause(created_at=created_at, reason_code=error.reason_code), created_at)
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
        except ContextBudgetExceeded:
            return self._finish(self.pause(created_at=created_at, reason_code='required_context_exceeds_budget'), created_at)
        except ProviderOutputTruncated:
            return self._finish(self.pause(created_at=created_at, reason_code='model_output_truncated'), created_at)
        except ProviderOutputEmpty:
            return self._finish(self.pause(created_at=created_at, reason_code='model_output_empty'), created_at)
        except LLMBudgetError as error:
            if error.code != 'budget_exhausted':
                raise
            reason = {'calls':'campaign_call_limit_reached', 'tokens':'campaign_token_limit_reached'}.get(
                error.limit, 'monetary_budget_exhausted')
            return self._finish(self.pause(created_at=created_at, reason_code=reason), created_at)
        except Exception:
            # An uncertain delivery is a persisted external-call fact. Other
            # exceptions, especially integrity failures, remain failures.
            if self._uncertain_delivery() is None:
                raise
            return self._finish(
                self.pause(created_at=created_at, reason_code=self._uncertain_delivery()),
                created_at,
            )
        return self._finish(result, created_at)

    def _finish(self, result, created_at):
        if self.projection_coordinator is None:
            return result
        try:
            self.projection_coordinator.sync()
        except StateStoreError:
            if result['status'] == 'running':
                return self.pause(created_at=created_at, reason_code='projection_pending')
        return result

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
        from .run_control import control_batch, control_config, derive_completion
        state = self.status()
        if state['status'] != 'running':
            return state
        if self._uncertain_delivery() is not None:
            return self.pause(created_at=created_at, reason_code=self._uncertain_delivery())
        from .output_feedback import repeated_failure
        if repeated_failure(self.store.view()) is not None:
            return self.pause(created_at=created_at, reason_code="model_output_stagnation")
        turn = pending_turn(self.store.view())
        if turn is None:
            if self.research_context is not None and not (policy_model and policy_model.pending_view()):
                self.research_context.synchronize(self.store)
            if state['remaining']['steps'] == 0:
                return self.pause(created_at=created_at, reason_code='step_budget_exhausted')
            prepared = self.kernel.prepare_turn(plan=read_plan(self.store.view()))
            if prepared.auto_action is None and all(a['action_type'] == 'pause' for a in prepared.legal_actions):
                return self.pause(created_at=created_at, reason_code='no_legal_action')
            turn = self.select_next(created_at=created_at, policy_model=policy_model)
            if turn is None:
                return self.status()
        action = turn['selected_action']['action_type']
        if action == 'execute_skill':
            if (state['remaining']['executor_calls'] == 0
                    and self.store.view().reference('turn_invocations', turn['turn_id']) is None):
                return self.pause(created_at=created_at, reason_code='executor_budget_exhausted')
            self.execute_pending(created_at=created_at)
            if turn['selected_action']['capability_id'] in {'experiment.run.local','experiment.result.verify'}:
                from .experiment_export import export_new_formal_result
                outcome = self.store.view().reference('turn_outcomes',turn['turn_id'])
                export_new_formal_result(self.store,self.store.read_object(outcome))
        elif action == 'pause':
            self.store.commit(self.store.head(), control_batch(self.store, status='paused',
                reason_code='policy_paused', created_at=created_at, turn_id=turn['turn_id']))
        elif action == 'propose_plan_delta':
            from .discovery_planning import prepare_discovery_batch
            self.store.commit(self.store.head(), prepare_discovery_batch(self.store, turn, created_at=created_at))
        elif action == 'propose_finish':
            from .native_proposal_state import target_completion, completion_status
            completion = target_completion(self.store.view())
            target = control_config(self.store.view())['target']
            status = completion_status(completion, target)
            reason = 'completed' if status == 'completed' else ('evidence_gate_passed' if status == 'running' else 'completion_rejected')
            self.store.commit(self.store.head(), control_batch(self.store, status=status,
                reason_code=reason, created_at=created_at, turn_id=turn['turn_id'], completion=completion))
        else:
            raise StateStoreError('Selected control action is not connected: ' + action)
        return self.status()

    def run(self, *, clock, policy_model=None, stop_requested=lambda: False):
        state = self.status()
        while state['status'] == 'running':
            if stop_requested():
                return self.pause(created_at=clock(), reason_code='user_paused')
            state = self.step(created_at=clock(), policy_model=policy_model)
        return state
