from __future__ import annotations

import json

from typing import Mapping, Sequence
from .research_memory import CAPSULE_CODEC, CAPSULE_V2_CODEC, CAPSULE_V3_CODEC, CAPSULE_V4_CODEC, CAPSULE_V5_CODEC, validate_context_capsule, validate_context_transition
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef, StateReadView, StateRef, StateStoreError, StateUpdate, _key, canonical_bytes, digest

REQUEST_SCHEMA = "edara.agent-model-request/v1"
REQUEST_SCHEMA_V2 = "edara.agent-model-request/v2"
REQUEST_SCHEMA_V4 = "edara.agent-model-request/v4"
from .decisions import REQUEST_SCHEMA as DECISIONS_REQUEST_SCHEMA, REQUEST_CODEC as DECISIONS_REQUEST_CODEC


CALL_SCHEMA = "edara.agent-model-call/v1"


RESPONSE_SCHEMA = "edara.agent-model-response-bytes/v1"


PHASES = ("prepared", "dispatched", "received", "committed")


COLLECTIONS = frozenset({"model_calls", "model_requests", "model_responses"})


class CallOutcomeUnknown(StateStoreError):
    """A request may have reached the provider; automatic retransmission is unsafe."""


def _positive(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise StateStoreError("A positive request token bound is required.")
    return value


def validate_usage(value: object) -> dict[str, int] | None:
    # Unknown provider accounting remains unknown, never zero-priced or zero-use.
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"input_tokens", "output_tokens", "total_tokens"}
            or any(type(v) is not int or v < 0 for v in value.values())
            or value["total_tokens"] != value["input_tokens"] + value["output_tokens"]):
        raise StateStoreError("Provider usage is inconsistent.")
    return value


def validate_request(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get("schema_version") == DECISIONS_REQUEST_SCHEMA:
        from .decisions import validate_request as validate_decisions_request
        return validate_decisions_request(value)
    fields = {"schema_version", "operation_id", "context_ref", "model_identity", "messages", "parameters"}
    if not isinstance(value, dict) or value.get("schema_version") not in {REQUEST_SCHEMA, REQUEST_SCHEMA_V2, REQUEST_SCHEMA_V4}:
        raise StateStoreError("Model request fields differ.")
    if value["schema_version"] == REQUEST_SCHEMA_V2:
        fields.add('parameter_adjustment')
    if value["schema_version"] == REQUEST_SCHEMA_V4:
        fields.add('capacity_decision')
    if set(value) != fields:
        raise StateStoreError("Model request fields differ.")
    _key(value["operation_id"])
    ref = ObjectRef.parse(value["context_ref"])
    if ref.kind != "context_capsule" or ref.object_schema not in {CAPSULE_CODEC.schema,CAPSULE_V2_CODEC.schema,CAPSULE_V3_CODEC.schema,CAPSULE_V4_CODEC.schema,CAPSULE_V5_CODEC.schema}:
        raise StateStoreError("Model request lacks its exact ContextCapsule.")
    if not isinstance(value["parameters"], dict) or not isinstance(value["model_identity"], dict):
        raise StateStoreError("Request identity and parameters must be explicit JSON.")
    # Parameters are an already-probed provider payload, not credentials or an
    # alternate message/identity channel. Provider-specific validation is external.
    if set(value["parameters"]) & {"model", "messages", "api_key", "authorization", "headers", "base_url"}:
        raise StateStoreError("Request parameters cannot replace identity, context or authentication.")
    _positive(value["parameters"].get("max_tokens"))
    if value["schema_version"] == REQUEST_SCHEMA_V4:
        from .model_capacity import validate_capacity_decision
        decision = validate_capacity_decision(value['capacity_decision'])
        if (decision['operation_id'] != value['operation_id']
                or decision['max_tokens'] != value['parameters']['max_tokens']
                or decision['messages_sha256'] != digest(value['messages'])
                or decision['capability']['identity'] != value['model_identity']):
            raise StateStoreError('Model capacity decision differs from its request.')
    if value["schema_version"] == REQUEST_SCHEMA_V2:
        adjustment = value['parameter_adjustment']
        if not isinstance(adjustment, dict) or set(adjustment) != {
                'source_call_id', 'source_request_parameters', 'adjusted_parameters',
                'reason', 'role', 'model_identity', 'authorization_bound',
                'context_window', 'safety_margin'}:
            raise StateStoreError('Model parameter adjustment audit is invalid.')
        if adjustment['reason'] != 'provider_confirmed_output_truncation' or not isinstance(adjustment['source_call_id'], str):
            raise StateStoreError('Model parameter adjustment reason is invalid.')
        if (not isinstance(adjustment['source_request_parameters'], dict)
                or not isinstance(adjustment['adjusted_parameters'], dict)
                or not isinstance(adjustment['model_identity'], dict)
                or not isinstance(adjustment['role'], str)
                or type(adjustment['authorization_bound']) is not int
                or adjustment['authorization_bound'] <= 0
                or (adjustment['context_window'] is not None
                    and (type(adjustment['context_window']) is not int or adjustment['context_window'] <= 0))
                or type(adjustment['safety_margin']) is not int
                or adjustment['safety_margin'] <= 0):
            raise StateStoreError('Model parameter adjustment bounds are invalid.')
        if adjustment['adjusted_parameters'] != value['parameters']:
            raise StateStoreError('Model parameter adjustment does not match the request.')
    canonical_bytes(value)
    return value


def validate_call(value: object) -> dict[str, object]:
    fields = {"schema_version", "call_id", "prepared_state_ref", "request_ref", "phase",
              "response_ref", "usage", "science_updates"}
    from .model_recovery import CALL_SCHEMA as RETRY_SCHEMA, _time
    retry = isinstance(value, dict) and value.get('schema_version') == RETRY_SCHEMA
    if retry:
        fields.add('retry')
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] not in {CALL_SCHEMA, RETRY_SCHEMA}:
        raise StateStoreError("Model call fields differ.")
    if retry:
        row = value['retry']
        if not isinstance(row, dict) or set(row) != {'previous_ref', 'interruption_ref', 'authorization_ref', 'index', 'not_before'}:
            raise StateStoreError('Model replacement binding differs.')
        if ObjectRef.parse(row['authorization_ref']).kind != 'model_replacement_authorization':
            raise StateStoreError('Model replacement lacks its explicit authorization.')
        previous, interruption = ObjectRef.parse(row['previous_ref']), ObjectRef.parse(row['interruption_ref'])
        if previous.kind != 'model_call' or interruption.kind != 'model_interruption' or type(row['index']) is not int or row['index'] <= 0:
            raise StateStoreError('Model replacement predecessor or count is invalid.')
        _time(row['not_before'])
    _key(value["call_id"])
    StateRef.parse(value["prepared_state_ref"])
    request = ObjectRef.parse(value["request_ref"])
    if request.kind != "model_request" or request.object_schema not in {REQUEST_SCHEMA, REQUEST_SCHEMA_V2, REQUEST_SCHEMA_V4, DECISIONS_REQUEST_SCHEMA} or value["phase"] not in PHASES:
        raise StateStoreError("Model call request or phase is invalid.")
    has_result = value["phase"] in {"received", "committed"}
    if has_result != (value["response_ref"] is not None):
        raise StateStoreError("Call phase differs from its saved response.")
    if has_result:
        response = ObjectRef.parse(value["response_ref"])
        if response.kind != "model_response" or response.object_schema != RESPONSE_SCHEMA:
            raise StateStoreError("Call response has a different object kind.")
    elif value["usage"] is not None:
        raise StateStoreError("A request without a response cannot claim known usage.")
    validate_usage(value["usage"])
    if not isinstance(value["science_updates"], list) or bool(value["science_updates"]) != (value["phase"] == "committed"):
        raise StateStoreError("Call scientific commit binding is invalid.")
    for update in value["science_updates"]:
        if not isinstance(update, dict) or set(update) != {"collection", "key", "value"}:
            raise StateStoreError("Scientific update fields differ.")
        _key(update["collection"])
        _key(update["key"])
        ObjectRef.parse(update["value"])
    return value


REQUEST_CODEC = ObjectCodec("model_request", REQUEST_SCHEMA, validate_request)
REQUEST_CODEC_V2 = ObjectCodec("model_request", REQUEST_SCHEMA_V2, validate_request)
REQUEST_CODEC_V4 = ObjectCodec("model_request", REQUEST_SCHEMA_V4, validate_request)


CALL_CODEC = ObjectCodec("model_call", CALL_SCHEMA, validate_call)


RESPONSE_CODEC = ObjectCodec("model_response", RESPONSE_SCHEMA, lambda value: value, "bytes")


from .model_recovery import CALL_SCHEMA as RETRY_CALL_SCHEMA
RETRY_CALL_CODEC = ObjectCodec('model_call', RETRY_CALL_SCHEMA, validate_call)
# Keep the original tuple order for callers that use the stable codec slots;
# the additive v2 request codec is appended for read compatibility.
CALL_CODECS = (REQUEST_CODEC, CALL_CODEC, RESPONSE_CODEC, RETRY_CALL_CODEC, REQUEST_CODEC_V2, DECISIONS_REQUEST_CODEC, REQUEST_CODEC_V4)


def _call_id(run_id: str, operation_id: str) -> str:
    return "call-" + digest({"run_id": run_id, "operation_id": operation_id})


def validate_call_transition(view: StateReadView, batch: CommitBatch) -> None:
    updates = [item for item in batch.updates if item.collection in COLLECTIONS]
    if not updates:
        return
    calls = [item for item in updates if item.collection == "model_calls"]
    if len(calls) > 1:
        if len(updates) != len(calls) or any(
            item.value.kind != "model_call" or view.read_object(item.value)["phase"] != "committed"
            for item in calls
        ):
            raise StateStoreError("Only scientific consumption may bind multiple model calls.")
        scientific = tuple(item for item in batch.updates if item.collection not in COLLECTIONS)
        for item in calls:
            validate_call_transition(view, CommitBatch((*scientific, item), batch.audit_refs,
                                                       batch.reason, batch.terminal))
        return
    if len(calls) != 1 or calls[0].value.kind != "model_call":
        raise StateStoreError("A lifecycle event must bind exactly one model call.")
    item = calls[0]
    new = validate_call(view.read_object(item.value))
    old = view.get("model_calls", item.key)
    request_ref = ObjectRef.parse(new["request_ref"])
    request = validate_request(view.read_object(request_ref))
    retry = new['schema_version'] == RETRY_CALL_SCHEMA
    operation = request['operation_id'] + (':transfer-retry:' + str(new['retry']['index']) if retry else '')
    if item.key != new["call_id"] or item.key != _call_id(view.state_ref.run_id, operation):
        raise StateStoreError("Call key differs from its run-bound operation identity.")
    expected_phase = "prepared" if old is None else PHASES[min(PHASES.index(old["phase"]) + 1, 3)]
    if new["phase"] != expected_phase or old is not None and old["phase"] == "committed":
        raise StateStoreError("Call cannot skip, repeat or reverse a lifecycle boundary.")
    if old is not None:
        for field in ("schema_version", "call_id", "prepared_state_ref", "request_ref", *(['retry'] if retry else [])):
            if new[field] != old[field]:
                raise StateStoreError("Prepared request identity cannot change.")
    phase = new["phase"]
    expected = {("model_calls", item.key): item.value}
    if phase == "prepared":
        if retry:
            from .model_recovery import validate_retry
            validate_retry(view, new)
            expected[("model_replacement_authorizations", item.key)] = ObjectRef.parse(
                new["retry"]["authorization_ref"])
        capsule_ref = ObjectRef.parse(request["context_ref"])
        capsule = validate_context_capsule(view.read_object(capsule_ref))
        if (new["prepared_state_ref"] != view.state_ref.as_dict()
                or not retry and capsule["state_ref"] != view.state_ref.as_dict()
                or request["model_identity"] != capsule["model_identity"]
                or (request.get("payload") != capsule.get("payload") if request["schema_version"] == DECISIONS_REQUEST_SCHEMA else request["messages"] != capsule["messages"])):
            raise StateStoreError("Request differs from its captured context or preparation state.")
        expected[("model_requests", item.key)] = request_ref
        if not retry:
            expected[("contexts", capsule["capsule_sha256"])] = capsule_ref
            if capsule['role'] == 'policy':
                from .research_memory import context_query
                try:
                    query = json.loads(context_query(capsule))
                except json.JSONDecodeError:
                    query = None
                binding = query.get('policy_view_ref') if isinstance(query, dict) else None
                if binding is not None:
                    policy_ref = ObjectRef.parse(binding)
                    fixed = view.read_object(policy_ref)
                    key = digest(fixed)
                    if view.reference('policy_catalogues', key) is None:
                        expected[('policy_catalogues', key)] = policy_ref
            validate_context_transition(view, batch)
    elif view.reference("model_requests", item.key) != request_ref:
        raise StateStoreError("Prepared request was replaced or is unavailable.")
    if phase == "received":
        from .model_recovery import latest_call
        if latest_call(view, item.key)['call_id'] != item.key:
            raise StateStoreError('A replaced uncertain call cannot supply the selected response.')
        response_ref = ObjectRef.parse(new["response_ref"])
        view.read_blob(response_ref)
        expected[("model_responses", item.key)] = response_ref
    if phase == "committed":
        if new["response_ref"] != old["response_ref"] or new["usage"] != old["usage"]:
            raise StateStoreError("Saved provider bytes and usage cannot change at scientific commit.")
        if view.reference("model_responses", item.key) != ObjectRef.parse(new["response_ref"]):
            raise StateStoreError("Scientific commit lacks its persisted provider response.")
        scientific = [update for update in batch.updates if update.collection not in COLLECTIONS]
        if new["science_updates"] != [update.as_dict() for update in scientific] or not scientific:
            raise StateStoreError("Scientific commit must atomically bind its exact state updates.")
        expected.update({(update.collection, update.key): update.value for update in scientific})
    if {(update.collection, update.key): update.value for update in batch.updates} != expected:
        raise StateStoreError("Lifecycle event contains unbound or overwritten state updates.")


class ModelCallJournal:
    def __init__(self, store: AgentStateStoreV2) -> None:
        # A similarly named validator is insufficient. The source manifest and
        # remaining scientific validators are still the run factory's contract.
        if validate_call_transition not in store._validators.values():
            raise StateStoreError("The run lacks the required model-call validator.")
        self.store = store

    def find_operation(self, operation_id: str) -> dict[str, object] | None:
        _key(operation_id)
        value = self.store.view().get("model_calls", _call_id(self.store.run_id, operation_id))
        return None if value is None else validate_call(value)

    def prepare(self, operation_id: str, capsule: Mapping[str, object], *,
                parameters: Mapping[str, object], parameter_adjustment: Mapping[str, object] | None = None,
                capacity_decision: Mapping[str, object] | None = None,
                policy_view_ref: ObjectRef | None = None) -> str:
        _key(operation_id)
        capsule = validate_context_capsule(dict(capsule))
        identifier = _call_id(self.store.run_id, operation_id)
        old = self.store.view().get("model_calls", identifier)
        context_ref = self.store.put_object("context_capsule", capsule)
        request = {"schema_version": REQUEST_SCHEMA_V2 if parameter_adjustment is not None else REQUEST_SCHEMA,
            "operation_id": operation_id,
            "context_ref": context_ref.as_dict(), "model_identity": capsule["model_identity"],
            "messages": capsule.get("messages"), "parameters": dict(parameters)}
        if capacity_decision is not None:
            if parameter_adjustment is not None:
                raise StateStoreError('Initial capacity selection is not a truncation adjustment.')
            request.update(schema_version=REQUEST_SCHEMA_V4, capacity_decision=dict(capacity_decision))
        from .decisions import CAPSULE_SCHEMA as DECISIONS_CAPSULE_SCHEMA, PROTOCOL
        if capsule["schema_version"] == DECISIONS_CAPSULE_SCHEMA:
            request = dict(schema_version=DECISIONS_REQUEST_SCHEMA, protocol=PROTOCOL,
                operation_id=operation_id, context_ref=context_ref.as_dict(),
                model_identity=capsule["model_identity"], payload=capsule["payload"],
                output_token_bound=parameters["output_token_bound"])
        elif parameter_adjustment is not None:
            request['parameter_adjustment'] = dict(parameter_adjustment)
        request_ref = self.store.put_object("model_request", request)
        if old is not None:
            if old["request_ref"] != request_ref.as_dict():
                raise StateStoreError("Operation ID was reused for a different request.")
            return identifier
        head = self.store.head()
        record = {"schema_version": CALL_SCHEMA, "call_id": identifier,
            "prepared_state_ref": head.as_dict(), "request_ref": request_ref.as_dict(),
            "phase": "prepared", "response_ref": None, "usage": None, "science_updates": []}
        ref = self.store.put_object("model_call", record)
        updates = [StateUpdate("contexts", capsule["capsule_sha256"], context_ref),
            StateUpdate("model_requests", identifier, request_ref), StateUpdate("model_calls", identifier, ref)]
        if policy_view_ref is not None:
            key = digest(self.store.read_object(policy_view_ref))
            if self.store.view().reference('policy_catalogues', key) is None:
                updates.append(StateUpdate('policy_catalogues', key, policy_view_ref))
        self.store.commit(head, CommitBatch(tuple(updates), reason="model_call_prepared"))
        return identifier

    def record(self, identifier: str) -> dict[str, object]:
        value = self.store.view().get("model_calls", identifier)
        if value is None:
            raise StateStoreError("Model call is not prepared.")
        return validate_call(value)

    def latest(self, identifier: str) -> dict[str, object]:
        from .model_recovery import latest_call
        return latest_call(self.store.view(), identifier)

    def dispatch(self, identifier: str) -> dict[str, object]:
        """Persist dispatch before returning the exact payload to the authorized Loop."""
        from .cooperative_pause import check_pause
        check_pause()
        from .method_document_recovery import excluded_calls
        if identifier in excluded_calls(self.store.view()):
            raise StateStoreError("Document recovery permanently excluded this unsent request.")
        value = self.record(identifier)
        if value["phase"] == "dispatched":
            raise CallOutcomeUnknown("Provider outcome is unknown; do not automatically resend this request.")
        if value["phase"] != "prepared":
            raise StateStoreError("Reuse the saved response instead of dispatching again.")
        request = self.store.read_object(ObjectRef.parse(value["request_ref"]))
        from .engineering_repair import assert_active_operation
        assert_active_operation(self.store.view(), request['operation_id'])
        from .operator_commands import consume_pending
        from .preparation_planning import admit_model_request
        consume_pending(self.store)
        admit_model_request(self.store.view(), request)
        from .preparation_delivery import admit as admit_preparation
        admit_preparation(self.store.view(),request)
        self._advance(value, "dispatched")
        return request

    def save_response(self, identifier: str, raw: bytes, *, usage: Mapping[str, int] | None) -> ObjectRef:
        value = self.record(identifier)
        usage = validate_usage(None if usage is None else dict(usage))
        if value["phase"] in {"received", "committed"}:
            response_ref = ObjectRef.parse(value["response_ref"])
            if self.store.read_blob(response_ref) != raw or value["usage"] != usage:
                raise StateStoreError("A saved provider response cannot be replaced.")
            return response_ref
        if value["phase"] != "dispatched":
            raise StateStoreError("Response has no durable dispatch identity.")
        response_ref = self.store.put_blob("model_response", RESPONSE_SCHEMA, raw)
        value.update(response_ref=response_ref.as_dict(), usage=usage)
        self._advance(value, "received", (StateUpdate("model_responses", identifier, response_ref),))
        return response_ref

    def saved_response(self, identifier: str) -> tuple[bytes, dict[str, int] | None]:
        value = self.record(identifier)
        if value["phase"] not in {"received", "committed"}:
            raise CallOutcomeUnknown("No persisted provider response is available.")
        return self.store.read_blob(ObjectRef.parse(value["response_ref"])), value["usage"]

    def commit_science(self, identifier: str | Sequence[str], updates: Sequence[StateUpdate], *,
                       audit_refs: Sequence[ObjectRef] = (), expected_head: StateRef | None = None) -> StateRef:
        identifiers = (identifier,) if isinstance(identifier, str) else tuple(identifier)
        if not identifiers or len(set(identifiers)) != len(identifiers):
            raise StateStoreError("Scientific consumption requires distinct call identities.")
        values = [self.record(key) for key in identifiers]
        if any(value["phase"] != "received" for value in values):
            raise StateStoreError("Scientific commit requires unconsumed saved responses.")
        if not updates or any(update.collection in COLLECTIONS for update in updates):
            raise StateStoreError("Scientific commit cannot rewrite model-call accounting.")
        consumed = []
        for value in values:
            value.update(phase="committed", science_updates=[update.as_dict() for update in updates])
            consumed.append(StateUpdate("model_calls", value["call_id"], self.store.put_object("model_call", value)))
        return self.store.commit(self.store.head() if expected_head is None else expected_head,
            CommitBatch((*updates, *consumed), tuple(audit_refs), reason="model_call_committed"))

    def _advance(self, value: dict[str, object], phase: str, updates: tuple[StateUpdate, ...] = (),
                 audit_refs: tuple[ObjectRef, ...] = (), *, expected_head: StateRef | None = None) -> StateRef:
        value = {**value, "phase": phase}
        ref = self.store.put_object("model_call", value)
        return self.store.commit(self.store.head() if expected_head is None else expected_head, CommitBatch(
            (*updates, StateUpdate("model_calls", value["call_id"], ref)), audit_refs,
            reason="model_call_" + phase))

    def usage_summary(self) -> dict[str, object]:
        """Each call contributes once; unknown usage remains visible after resume."""
        calls = [self.record(key) for key, _ref in self.store.view().references("model_calls")]
        known = [value["usage"] for value in calls if value["usage"] is not None]
        return {"prepared_calls": len(calls),
            "dispatched_calls": sum(value["phase"] != "prepared" for value in calls),
            "saved_responses": sum(value["phase"] in {"received", "committed"} for value in calls),
            "unknown_usage_calls": sum(value["phase"] != "prepared" and value["usage"] is None for value in calls),
            "known_total_tokens": sum(value["total_tokens"] for value in known)}
