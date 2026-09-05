from __future__ import annotations

import json
from .contracts import canonical_json_bytes
from .policy import _RESEARCH_POLICY_SYSTEM_PROMPT, _RESEARCH_POLICY_USER_TEMPLATE, validate_agent_policy_view_v3, validate_policy_decision_v2
from .store_v2 import ObjectRef, StateRef, StateStoreError, digest
from .task_state import read_task_root

POLICY_PROMPT_BYTES = (_RESEARCH_POLICY_SYSTEM_PROMPT + "\n\0\n" + _RESEARCH_POLICY_USER_TEMPLATE).encode()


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
        for _, ref in journal.store.view().references("model_calls"):
            call = journal.store.read_object(ref)
            if call["phase"] == "committed":
                continue
            request = journal.store.read_object(ObjectRef.parse(call["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
            if context["role"] != "policy":
                continue
            query = json.loads(context["messages"][1]["content"])["query"]
            try:
                encoded = query.split("<policy_view>\n", 1)[1].rsplit("\n</policy_view>", 1)[0]
                view = validate_agent_policy_view_v3(json.loads(encoded))
            except (ValueError, IndexError, TypeError) as error:
                raise StateStoreError("Pending Policy request lacks its original decision view.") from error
            if (request["operation_id"] != "policy:" + digest(view)
                    or query != _RESEARCH_POLICY_USER_TEMPLATE.format(policy_view_json=canonical_json_bytes(view).decode())):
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
        prompt = _RESEARCH_POLICY_USER_TEMPLATE.format(policy_view_json=canonical_json_bytes(view).decode())
        operation = "policy:" + digest(view)
        existing = journal.find_operation(operation)
        if existing is None:
            source = StateRef.parse(view["source_state_ref"])
            if source != journal.store.head():
                raise StateStoreError("New Policy decision requires the current fixed state.")
            context = self.context_factory(journal.store.view(source), role="policy",
                system=_RESEARCH_POLICY_SYSTEM_PROMPT, prompt=prompt, identity=self.transport.identity)
        else:
            request = journal.store.read_object(ObjectRef.parse(existing["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
        if (context["role"] != "policy" or context["state_ref"] != view["source_state_ref"]
                or context["messages"][0]["content"] != _RESEARCH_POLICY_SYSTEM_PROMPT
                or json.loads(context["messages"][1]["content"])["query"] != prompt):
            raise StateStoreError("Policy context differs from its fixed decision view.")
        self.last_call_id = journal.prepare(operation, context, parameters=self.parameters)
        content, usage = self.transport.obtain(self.last_call_id)
        if usage is None:
            raise StateStoreError("Policy response usage is unavailable; its raw response remains saved.")
        try:
            response = json.loads(content)
        except ValueError as error:
            raise StateStoreError("Policy response content is not exact JSON.") from error
        return validate_policy_decision_v2(response, view=view)
