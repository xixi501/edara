from __future__ import annotations

import json
from edara.llm.client import parse_json_response
from .contracts import canonical_json_bytes
from .policy import _RESEARCH_POLICY_SYSTEM_PROMPT, _RESEARCH_POLICY_USER_TEMPLATE, validate_agent_policy_view_v3, validate_policy_decision_v2
from .policy import policy_messages, _PARAMETERIZED_SYSTEM, _PARAMETERIZED_TEMPLATE
from .research_memory import context_query
from .store_v2 import ObjectRef, StateRef, StateStoreError, digest
from .task_state import read_task_root
from .exploration_design import native_policy_messages

POLICY_PROMPT_BYTES = (_RESEARCH_POLICY_SYSTEM_PROMPT + "\n\0\n" + _RESEARCH_POLICY_USER_TEMPLATE + "\n\0\n" + _PARAMETERIZED_SYSTEM + "\n\0\n" + _PARAMETERIZED_TEMPLATE).encode()


class NativePolicyModel:
    """The Kernel supplies the view; the Loop commits the validated decision."""

    def __init__(self, transport, *, context_factory, parameters):
        self.transport = transport
        self.context_factory = context_factory
        self.parameters = dict(parameters)
        self.last_call_id = None

    def pending_view(self):
        journal = self.transport.journal
        pending = []
        from .model_recovery import active_calls
        for _, call in active_calls(journal.store.view()):
            if call["phase"] == "committed":
                continue
            request = journal.store.read_object(ObjectRef.parse(call["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
            if context["role"] != "policy":
                continue
            query = context_query(context)
            try:
                encoded = query.split("<policy_view>\n", 1)[1].rsplit("\n</policy_view>", 1)[0]
                view = validate_agent_policy_view_v3(json.loads(encoded))
            except (ValueError, IndexError, TypeError) as error:
                raise StateStoreError("Pending Policy request lacks its original decision view.") from error
            if (request["operation_id"] != "policy:" + digest(view)
                    or query != native_policy_messages(journal.store.view(), view)[1]):
                raise StateStoreError("Pending Policy request differs from its captured view.")
            pending.append(view)
        if len(pending) > 1:
            raise StateStoreError("Resolve the existing Policy call before requesting another decision.")
        return None if not pending else pending[0]

    def decide(self, value):
        view = validate_agent_policy_view_v3(value)
        journal = self.transport.journal
        root = read_task_root(journal.store.view())
        if (root["policy_identity"] != self.transport.identity
                or journal.store.read_blob(ObjectRef.parse(root["prompt_capsule"])) != POLICY_PROMPT_BYTES):
            raise StateStoreError("Policy identity or prompt differs from the frozen TaskRoot.")
        system, prompt = native_policy_messages(journal.store.view(), view)
        operation = "policy:" + digest(view)
        existing = journal.find_operation(operation)
        if existing is None:
            source = StateRef.parse(view["source_state_ref"])
            if source != journal.store.head():
                raise StateStoreError("New Policy decision requires the current fixed state.")
            context = self.context_factory(journal.store.view(source), role="policy",
                system=system, prompt=prompt, identity=self.transport.identity)
        else:
            request = journal.store.read_object(ObjectRef.parse(existing["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
        if (context["role"] != "policy" or context["state_ref"] != view["source_state_ref"]
                or context["messages"][0]["content"] != system
                or context_query(context) != prompt):
            raise StateStoreError("Policy context differs from its fixed decision view.")
        from .model_budget_state import repair_parameters, affordable_parameters
        from .output_feedback import feedbacks
        failures = [f for f in feedbacks(journal.store.view()) if f['role']=='policy']
        feedback = max(failures,key=lambda f:f['source_state_ref']['sequence']) if failures else None
        # Only the current failed decision is eligible, not an unrelated old call.
        if feedback is not None and feedback['feedback_id'] not in prompt:
            feedback = None
        parameters = (request['parameters'] if existing is not None else
            repair_parameters(journal.store.view(),self.parameters,role='policy',feedback=feedback))
        if existing is None:
            parameters = affordable_parameters(self.transport,context,operation,parameters,
                default_limit=self.parameters['max_tokens'])
        self.last_call_id = journal.prepare(operation, context, parameters=parameters)
        from .model_transport import ProviderOutputEmpty,ProviderOutputTruncated
        from .output_feedback import ModelOutputError
        try:
            content, usage = self.transport.obtain(self.last_call_id)
        except (ProviderOutputEmpty,ProviderOutputTruncated) as error:
            self.last_call_id = journal.latest(self.last_call_id)['call_id']
            if journal.record(self.last_call_id)['phase']!='received':
                raise
            raise ModelOutputError(str(error)) from error
        self.last_call_id = journal.latest(self.last_call_id)['call_id']
        if usage is None:
            raise StateStoreError("Policy response usage is unavailable; its raw response remains saved.")
        try:
            response, _ = parse_json_response(content)
        except ValueError as error:
            from .output_feedback import ModelOutputError
            raise ModelOutputError("Policy response content is not exact JSON.") from error
        from edara.errors import ArtifactValidationError
        from .output_feedback import ModelOutputError
        try:
            from .experiment_feedback import validate_native_selection
            return validate_native_selection(journal.store.view(),response,view=view)
        except ArtifactValidationError as error:
            raise ModelOutputError(str(error)) from error
