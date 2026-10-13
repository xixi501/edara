from __future__ import annotations

import base64
import json
import hashlib
import math
from contextlib import contextmanager
from edara.llm.budget import BudgetReservation
from edara.llm.client import LLMClient, parse_json_response
from .call_journal import ModelCallJournal
from .model_budget_state import read_model_authorization
from .task_state import read_task_root
from .contracts import canonical_json_bytes
from .research_contracts import build_research_model_call
from .research_memory import context_query
from .store_v2 import ObjectRef, StateStoreError, canonical_bytes

DELIVERY_SCHEMA = "edara.agent-provider-delivery/v1"
STREAM_DELIVERY_SCHEMA = "edara.agent-provider-delivery/v2"
TIMED_DELIVERY_SCHEMA = "edara.agent-provider-delivery/v3"


PARAMETERS = {"max_tokens", "temperature", "json_mode", "request_options", "response_format_json"}


class ProviderOutputTruncated(StateStoreError):
    """A saved and accounted response exhausted its output allowance."""


class ProviderOutputEmpty(StateStoreError):
    """The provider returned no usable answer; the raw delivery remains saved."""

    code = 'model_output_empty'


def actual_capacity_audit(view, parameters, *, role, feedback=None):
    """Audit the final send parameters, not an increase later capped by the Skill."""
    if feedback is not None:
        call = view.get('model_calls', feedback['call_ids'][-1])
        if call is not None:
            source = view.read_object(ObjectRef.parse(call['request_ref']))
            if parameters == source['parameters']:
                return None
    from .model_budget_state import repair_audit
    return repair_audit(view, parameters, role=role, feedback=feedback)


def _provider_usage(raw: bytes):
    try:
        value = json.loads(raw)
        usage = value.get("usage") if isinstance(value, dict) else None
        if not isinstance(usage, dict):
            return None
        values = [usage.get(name) for name in ("prompt_tokens", "completion_tokens", "total_tokens")]
        if any(type(item) is not int or item < 0 for item in values) or values[0] + values[1] != values[2]:
            return None
        return dict(zip(("input_tokens", "output_tokens", "total_tokens"), values))
    except (ValueError, UnicodeError):
        return None


def _frozen_response_alias(view, *, base_url, model_id, response_model):
    try:
        config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    except (ValueError, UnicodeError):
        return False
    if not isinstance(config, dict) or not (
            config.get('schema_version') == 'edara.api-research-config/v2'
            or config.get('schema_version') == 'edara.api-research-config/v1'
            and (config.get('resource_discovery') is not None
                 or config.get('condition_aware_proposal') is not None)):
        return False
    # A campaign may grow, but only this run's captured role and aliases authorize consumption.
    if not any(role['base_url'] == base_url and role['identity']['model_id'] == model_id
               for role in config['roles'].values()):
        return False
    policy = config.get('billing_policy') or {}
    return any(row['base_url'] == base_url and row['model'] == model_id
               and response_model in row.get('response_model_aliases', [model_id])
               for row in policy.get('pricing', []))


def reviewer_response_matches(view, identity, response_model):
    if response_model == identity['model_id']:
        return True
    if view is None:
        return False
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    role = config.get('roles', {}).get('scientific_reviewer')
    return (role is not None and role['identity'] == identity
            and _frozen_response_alias(view, base_url=role['base_url'], model_id=identity['model_id'],
                                       response_model=response_model))


def read_provider_delivery(saved: bytes, *, model_id: str, usage, view=None):
    """Validate saved bytes identically during response reuse and state audit."""
    try:
        envelope = json.loads(saved)
        if not isinstance(envelope, dict):
            raise ValueError("delivery fields")
        if envelope.get("schema_version") == DELIVERY_SCHEMA:
            if set(envelope) != {"schema_version", "provider_response_base64", "budget_attempt"}:
                raise ValueError("delivery fields")
        elif envelope.get("schema_version") == STREAM_DELIVERY_SCHEMA:
            if set(envelope) != {"schema_version", "provider_transport_base64", "provider_response_base64", "budget_attempt"}:
                raise ValueError("delivery fields")
            base64.b64decode(envelope["provider_transport_base64"], validate=True)
        elif envelope.get("schema_version") == TIMED_DELIVERY_SCHEMA:
            fields = {"schema_version", "provider_response_base64", "budget_attempt", "transfer_elapsed_milliseconds"}
            if "provider_transport_base64" in envelope:
                fields.add("provider_transport_base64")
                base64.b64decode(envelope["provider_transport_base64"], validate=True)
            if (set(envelope) != fields or type(envelope["transfer_elapsed_milliseconds"]) is not int
                    or envelope["transfer_elapsed_milliseconds"] < 0):
                raise ValueError("delivery timing fields")
        else:
            raise ValueError("delivery fields")
        raw = base64.b64decode(envelope["provider_response_base64"], validate=True)
        response = json.loads(raw)
    except (ValueError, TypeError, UnicodeError) as error:
        raise StateStoreError("Saved provider response is not a valid delivery JSON object.") from error
    exception = None
    if (isinstance(response, dict) and response.get('model') != model_id and view is not None
            and isinstance(envelope['budget_attempt'],dict)
            and envelope['budget_attempt'].get('response_model_exception') is not None):
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        root = read_task_root(view)
        config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
        attempt = envelope['budget_attempt']
        if (config.get('response_model_exception') == RESPONSE_MODEL_EXCEPTION
                and isinstance(attempt,dict)
                and attempt.get('response_model_exception') == RESPONSE_MODEL_EXCEPTION
                and attempt.get('base_url') == RESPONSE_MODEL_EXCEPTION['base_url']
                and attempt.get('model') == model_id == RESPONSE_MODEL_EXCEPTION['requested_model']
                and response.get('model') == RESPONSE_MODEL_EXCEPTION['response_model']):
            exception = RESPONSE_MODEL_EXCEPTION
    attempt = envelope['budget_attempt']
    alias = (isinstance(response, dict) and response.get('model') != model_id
        and view is not None and isinstance(attempt, dict)
        and attempt.get('model') == model_id
        and _frozen_response_alias(view, base_url=attempt.get('base_url'), model_id=model_id,
                                   response_model=response.get('model')))
    if not isinstance(response, dict) or response.get("model") != model_id and exception is None and not alias:
        raise StateStoreError("Saved provider response model identity is missing or differs.")
    if _provider_usage(raw) != usage:
        raise StateStoreError("Saved provider usage differs from its journal record.")
    return response, envelope["budget_attempt"]


def provider_response_content(response, *, allow_incomplete=False):
    try:
        choice = response["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise StateStoreError("Saved provider response lacks model content.") from error
    if choice.get("finish_reason") == "length" and not allow_incomplete:
        raise ProviderOutputTruncated("Provider output token limit reached; saved response is incomplete.")
    if not isinstance(content, str):
        raise StateStoreError("Saved model content is not text.")
    if not content.strip() and not allow_incomplete:
        raise ProviderOutputEmpty("Provider returned empty content; saved response has no decision.")
    return content


def research_request_sha256(identity, messages):
    return hashlib.sha256(canonical_json_bytes({"model": identity["model_id"],
        "system": messages[0]["content"], "user": messages[1]["content"], "json_mode": True})).hexdigest()


def activity_milliseconds(view, call_id):
    """Read durable provider activity; missing facts cannot become zero time."""
    call = view.get('model_calls', call_id)
    if call is None:
        raise StateStoreError('Activity lacks its model call.')
    if call['phase'] == 'prepared':
        return 0
    if call['response_ref'] is not None:
        envelope = json.loads(view.read_blob(ObjectRef.parse(call['response_ref'])))
        if envelope.get('schema_version') != TIMED_DELIVERY_SCHEMA:
            return None
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
        return envelope['transfer_elapsed_milliseconds']
    interruption = view.get('model_interruptions', call_id)
    if interruption is None:
        return None
    from .model_recovery import transfer
    diagnostic = transfer(view, interruption)
    elapsed = diagnostic.get('elapsed_seconds')
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        return None
    return math.ceil(elapsed * 1000)


class JournalModelTransport:
    def __init__(self, journal: ModelCallJournal, *, client: LLMClient, identity, ledger=None):
        self.journal = journal
        self.client = client
        self.identity = dict(identity)
        self.ledger = ledger
        self._client_settings = (client.base_url, client.model, client.api_key_env,
                                 client.response_format_json, client.billing_mode)

    def activity_milliseconds(self, call_id):
        return activity_milliseconds(self.journal.store.view(), call_id)

    def _validate_client(self, request):
        client = self.client
        view = self.journal.store.view()
        root = read_task_root(view)
        authorization = read_model_authorization(view, root)
        context = view.read_object(ObjectRef.parse(request["context_ref"]))
        role = authorization["roles"].get(context["role"])
        if (role is None or role["identity"] != self.identity or role["base_url"] != client.base_url
                or role["billing_mode"] != client.billing_mode):
            raise StateStoreError("Transport differs from its frozen task model authorization.")
        from .model_capacity import cost_only as development_cost_only
        from edara.llm.budget import cost_only as ledger_cost_only
        if development_cost_only(view) and self.ledger is not None and not ledger_cost_only(self.ledger.receipt()['policy']):
            raise StateStoreError('Development capacity requires its explicit shared monetary ledger amendment.')
        parameters = request["parameters"]
        if (client.base_url, client.model, client.api_key_env, client.response_format_json, client.billing_mode) != self._client_settings:
            raise StateStoreError("Transport endpoint or configured client identity drifted.")
        if request["model_identity"] != self.identity or client.model != self.identity["model_id"]:
            raise StateStoreError("Transport model identity differs from the prepared request.")
        if (set(parameters) != PARAMETERS or parameters["json_mode"] is not True
                or type(parameters["temperature"]) not in (int, float)
                or not isinstance(parameters["request_options"], dict)
                or type(parameters["response_format_json"]) is not bool
                or parameters["response_format_json"] != client.response_format_json):
            raise StateStoreError("Transport parameters must be explicit and capability-probed.")
        from .work_continuation import permits_stream_options
        from .review_handoff import for_operation
        trial = for_operation(view, request['operation_id'])
        trial_options = bool(trial and parameters == trial['parameters'] and
            parameters['request_options'] == dict(client.request_options, stream=True))
        from .review_cycle import for_operation as cycle_operation
        cycle = cycle_operation(view, request['operation_id'])
        cycle_options = bool(cycle and parameters == cycle['parameters'])
        if (client.max_retries != 0 or client.runtime_instruction
                or (client.request_options != parameters["request_options"]
                    and not permits_stream_options(view, request, client.request_options) and not trial_options and not cycle_options)):
            raise StateStoreError("Transport retry, instructions or request options drifted.")
        payload = client._build_payload(request["messages"], max_tokens=parameters["max_tokens"],
            temperature=parameters["temperature"], json_mode=True,
            request_options_override=parameters["request_options"])
        expected_payload = {"model": self.identity["model_id"], "messages": request["messages"],
            "max_tokens": parameters["max_tokens"], "temperature": parameters["temperature"],
            **parameters["request_options"]}
        if parameters["response_format_json"]:
            expected_payload["response_format"] = {"type": "json_object"}
        if payload != expected_payload:
            raise StateStoreError("Client payload differs from the captured model request.")
        if client._policy_enforced and (client.network_policy.cache_read or client.network_policy.cache_write):
            raise StateStoreError("Native transport requires raw response capture with caches disabled.")
        if client.billing_mode == "unpriced_authorized":
            if self.ledger is not None:
                raise StateStoreError("Unpriced authorization cannot be reported as priced settlement.")
        else:
            from .campaign_budget import CampaignLedger
            shared = isinstance(self.ledger,CampaignLedger) and self.ledger.permits_store(self.journal.store)
            if (self.ledger is None or LLMClient._budget_ledger is not self.ledger
                    or not (shared or self.ledger.receipt_path.absolute().is_relative_to(self.journal.store.run_dir))):
                raise StateStoreError("Priced transport requires its explicitly configured billing ledger.")
        if self.ledger is not None:
            receipt = self.ledger.receipt()
            try:
                config = json.loads(
                    view.read_blob(ObjectRef.parse(root["config_capsule"]))
                )
                frozen_policy = config.get("billing_policy")
            except (ValueError, TypeError, UnicodeError):
                frozen_policy = None
            if frozen_policy is None:
                valid = (
                    receipt["policy_sha256"] == authorization["billing_policy_sha256"]
                    and receipt["policy"].get("max_cost_microusd", float("inf"))
                    <= root["hard_budget"]["max_cost_microusd"]
                )
            else:
                from edara.llm.budget import policy_extends, policy_sha256

                valid = (
                    policy_sha256(frozen_policy)
                    == authorization["billing_policy_sha256"]
                    and policy_extends(frozen_policy, receipt["policy"])
                )
            if not valid:
                raise StateStoreError("Billing ledger differs from the frozen task budget.")

    def obtain(self, call_id: str) -> tuple[str, dict[str, int] | None]:
        from .model_recovery import latest_call, wait_for_call, transfer
        from .call_journal import CallOutcomeUnknown
        call = latest_call(self.journal.store.view(), call_id)
        self.last_call_id = call['call_id']
        if call['phase'] == 'dispatched':
            raise CallOutcomeUnknown('Provider outcome is unknown; explicit replacement is required.')
        if call['phase'] == 'prepared' and call.get('retry') is not None:
            view = self.journal.store.view()
            transfer(view, view.read_object(ObjectRef.parse(call['retry']['interruption_ref'])))
        wait_for_call(call)
        return self._obtain_once(self.last_call_id)

    @contextmanager
    def _recovery_response_timeout(self, record, request=None):
        from .work_continuation import response_timeout
        original = self.client.timeout
        decision = None if request is None else request.get('capacity_decision')
        self.client.timeout = (decision['timeout_seconds'] if decision is not None else
            response_timeout(self.journal.store.view(), record, original))
        try:
            yield
        finally:
            self.client.timeout = original

    @contextmanager
    def _saved_billing_bounds(self, request, recovery):
        """The original unsent reservation owns its bounds, not a new client floor."""
        client = self.client
        from edara.llm.request_wire import ASCII_JSON, encode_request_payload
        previous = (client.billing_prompt_token_upper_bound, client.billing_completion_token_upper_bound,
                    getattr(client, "request_wire_encoding", ASCII_JSON),
                    getattr(client, "request_capacity_decision", None))
        try:
            from .review_cycle import for_operation as cycle_operation
            cycle = cycle_operation(self.journal.store.view(), request['operation_id'])
            client.request_wire_encoding = ASCII_JSON if cycle is None else cycle.get('request_wire_encoding', ASCII_JSON)
            if cycle is not None:
                client.billing_prompt_token_upper_bound = cycle['input_bound']
                client.billing_completion_token_upper_bound = request['parameters']['max_tokens']
            decision = request.get('capacity_decision')
            client.request_capacity_decision = decision
            if decision is not None:
                client.request_wire_encoding = decision['request_wire_encoding']
                client.billing_prompt_token_upper_bound = decision['billing_input_token_upper_bound']
                client.billing_completion_token_upper_bound = decision['billing_output_token_limit']
            identifier = None if recovery is None else recovery.row()['reservation_id']
            if identifier is not None and self.ledger is not None:
                attempts = {item['reservation_id']: item for item in self.ledger.receipt()['attempts']}
                attempt = attempts.get(identifier)
                if attempt is not None:
                    parameters = request['parameters']
                    payload = client._build_payload(request['messages'], max_tokens=parameters['max_tokens'],
                        temperature=parameters['temperature'], json_mode=True,
                        request_options_override=parameters['request_options'])
                    if (attempt['base_url'] != client.base_url or attempt['model'] != client.model
                            or attempt['input_token_upper_bound'] < len(encode_request_payload(payload, client.request_wire_encoding)) + 1024
                            or attempt['output_token_limit'] < parameters['max_tokens']):
                        raise StateStoreError('Saved reservation cannot cover its captured request.')
                    if decision is not None and (attempt['input_token_upper_bound'] != decision['billing_input_token_upper_bound']
                            or attempt['output_token_limit'] != decision['billing_output_token_limit']):
                        raise StateStoreError('Saved maximum-capacity reservation differs from its original decision.')
                    client.billing_prompt_token_upper_bound = attempt['input_token_upper_bound']
                    client.billing_completion_token_upper_bound = attempt['output_token_limit']
            yield
        finally:
            (client.billing_prompt_token_upper_bound, client.billing_completion_token_upper_bound,
             client.request_wire_encoding, client.request_capacity_decision) = previous

    def _obtain_once(self, call_id: str) -> tuple[str, dict[str, int] | None]:
        from .method_document_recovery import excluded_calls
        if call_id in excluded_calls(self.journal.store.view()):
            raise StateStoreError('Document recovery permanently excluded this unsent request.')
        record = self.journal.record(call_id)
        request = self.journal.store.read_object(ObjectRef.parse(record["request_ref"]))
        from .engineering_repair import assert_active_operation, assert_active_scope
        assert_active_operation(self.journal.store.view(), request["operation_id"])
        received = record['phase'] in {'received', 'committed'}
        if not received:
            assert_active_scope(self.journal.store, self.ledger)
            self._validate_client(request)
            # Also fence already-prepared requests and direct transport callers.
            from .proposal_delivery_admission import admit
            from .output_context import scientific_prompt
            admit(self.journal.store.view(), request['operation_id'],
                  scientific_prompt(self.journal.store.view(), request))
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger, CampaignLedger):
            if not received:
                from .proposal_delivery_budget import ensure_paid_segment
                ensure_paid_segment(self.journal.store, ObjectRef.parse(record['request_ref']))
                from .preparation_delivery import ensure_paid_segment as ensure_preparation_segment
                ensure_preparation_segment(self.journal.store,ObjectRef.parse(record['request_ref']))
            from .policy_evidence_need import allowance_at_call, query_at_call
            allowance = allowance_at_call(self.journal.store, record)
            query = query_at_call(self.journal.store, record)
            if not received:
                self.ledger.bind_request(call_id, record['request_ref']['sha256'], research_allowance=allowance,
                    research_query_id=query)
        if record["phase"] not in {"received", "committed"}:
            from .connection_recovery import ConnectionRecovery, validate_recovery_transition
            native = validate_recovery_transition in self.journal.store._validators.values()
            if native and (not self.client._policy_enforced or not self.client.base_url.startswith('https://')):
                raise StateStoreError('Native unsent recovery requires its policy-enforced HTTPS write gate.')
            if record['phase']=='dispatched':
                from .call_journal import CallOutcomeUnknown
                raise CallOutcomeUnknown('Provider outcome is unknown; do not resend.')
            recovery = ConnectionRecovery(self.journal.store,call_id) if native else None
            from .campaign_budget import CampaignLedger
            self.client._require_api_key()
            if not native:
                request = self.journal.dispatch(call_id)

            transfer_activity = {}
            context = self.journal.store.read_object(ObjectRef.parse(request["context_ref"]))
            timed_delivery = context.get("schema_version") == "edara.agent-context-capsule/v5"

            def capture(raw, budget_attempt):
                streaming = parameters["request_options"].get("stream") is True
                normalized = raw
                if streaming:
                    from edara.llm.client import decode_chat_response
                    try:
                        normalized = canonical_json_bytes(
                            decode_chat_response(raw, streaming=True)
                        )
                    except (ValueError, TypeError, UnicodeError):
                        normalized = b""
                    envelope = {
                        "schema_version": STREAM_DELIVERY_SCHEMA,
                        "provider_transport_base64": base64.b64encode(raw).decode("ascii"),
                        "provider_response_base64": base64.b64encode(normalized).decode("ascii"),
                        "budget_attempt": budget_attempt,
                    }
                else:
                    envelope = {"schema_version": DELIVERY_SCHEMA,
                                "provider_response_base64": base64.b64encode(raw).decode("ascii"),
                                "budget_attempt": budget_attempt}
                if timed_delivery:
                    if "milliseconds" not in transfer_activity:
                        raise StateStoreError("New provider delivery lacks its completed transfer timing.")
                    envelope.update(schema_version=TIMED_DELIVERY_SCHEMA,
                        transfer_elapsed_milliseconds=transfer_activity["milliseconds"])
                self.journal.save_response(call_id, canonical_bytes(envelope), usage=_provider_usage(normalized))

            def transfer_diagnostic(diagnostic, partial):
                if diagnostic.get("status") == "complete":
                    elapsed = diagnostic.get("elapsed_seconds")
                    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
                        raise StateStoreError("Completed transfer has invalid elapsed time.")
                    transfer_activity["milliseconds"] = math.ceil(elapsed * 1000)
                from edara.artifacts import atomic_write_json
                from .store_v2 import _checked_path
                path = _checked_path(self.journal.store.run_dir / 'control' / 'model_transfers' / (call_id + '.json'))
                value = dict(diagnostic, call_id=call_id, request_ref=record['request_ref'],
                    partial_response_base64=None if partial is None else base64.b64encode(partial).decode('ascii'))
                if native:
                    path = path.with_name(call_id + '-connection-' + str(recovery.row()['attempts']) + '.json')
                if path.exists():
                    raise StateStoreError('A model transfer diagnostic already exists for this call.')
                atomic_write_json(path, value)
                if native and diagnostic['status'] == 'interrupted':
                    from .model_recovery import record_interruption
                    record_interruption(self.journal.store, value)

            parameters = request["parameters"]
            from .network_state import NetworkJournal, validate_network_transition
            network = (NetworkJournal(self.journal.store) if validate_network_transition
                       in self.journal.store._validators.values() else None)
            connection_keys = {}
            def connection_event(outcome, number):
                if network is None:
                    return
                if outcome == 'prepared':
                    connection_keys[number] = network.prepare(call_id,
                        dict(model_request_ref=record['request_ref'],connection_attempt=number), byte_limit=0)
                else:
                    network.receive(connection_keys[number], byte_count=0, outcome=outcome)
            # The callback persists even malformed JSON before the client tries
            # parsing or reconciling its price ledger. Errors remain errors.
            from edara.errors import LLMError
            try:
                with self._saved_billing_bounds(request, recovery), self._recovery_response_timeout(record, request):
                    self.client.chat(request["messages"], max_tokens=parameters["max_tokens"],
                        temperature=parameters["temperature"], json_mode=True,
                        request_options_override=parameters["request_options"], response_observer=capture,
                        transfer_observer=transfer_diagnostic, connection_observer=None if native else connection_event,
                        connection_recovery=recovery,
                        before_request_write=(lambda:self.journal.dispatch(call_id)) if native else None)
            except LLMError as error:
                # A shared campaign receipt is outside the run directory, so
                # the legacy receipt-path lookup cannot persist these errors.
                # Keep the bounded provider body linked to its native request;
                # it is diagnostic evidence, never a successful model answer.
                diagnostics = getattr(error, 'provider_error_diagnostics', ())
                if diagnostics:
                    from edara.artifacts import atomic_write_json
                    from .store_v2 import _checked_path
                    sample = getattr(error, 'provider_error_body_sample', None)
                    value = dict(call_id=call_id, request_ref=record['request_ref'],
                        diagnostics=list(diagnostics), response_body_sample_base64=(
                            None if sample is None else base64.b64encode(sample).decode('ascii')))
                    path = _checked_path(self.journal.store.run_dir / 'control' /
                        'provider_errors' / (call_id + '.json'))
                    if path.exists():
                        raise StateStoreError('A provider error already exists for this call.') from error
                    atomic_write_json(path, value)
                # Local reservation/persistence failures keep their domain
                # meaning; the client has already retained the billing reserve.
                if isinstance(error.__cause__, StateStoreError):
                    raise error.__cause__
                raise
        saved, usage = self.journal.saved_response(call_id)
        response, attempt = read_provider_delivery(saved, model_id=request['model_identity']["model_id"], usage=usage,
            view=self.journal.store.view())
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger,CampaignLedger):
            if not self.ledger.permits_store(self.journal.store):
                raise StateStoreError('Saved response requires its original campaign binding and lock.')
            self.ledger.check_request(attempt, request_id=call_id, request_sha256=record['request_ref']['sha256'],
                saved_binding={'research_allowance': allowance, 'research_query_id': query} if received else None)
        self._settle(attempt, response['model'], usage)
        return provider_response_content(response), usage

    def _settle(self, attempt, model, usage):
        if self.ledger is None:
            if attempt is not None:
                raise StateStoreError("Saved response requires its original billing ledger.")
            return
        if not isinstance(attempt, dict) or usage is None:
            raise StateStoreError("Saved response cannot settle unconfirmed provider accounting.")
        reservation = BudgetReservation(attempt["reservation_id"])
        current = self.ledger.attempt_record(reservation)
        mutable = {"status", "error_category", "charged_cost_microusd", "completion_tokens", "prompt_tokens", "total_tokens", "response_model"}
        if {k: v for k, v in current.items() if k not in mutable} != {k: v for k, v in attempt.items() if k not in mutable}:
            raise StateStoreError("Saved response belongs to another billing reservation.")
        if current["status"] not in {"completed", "estimated"}:
            self.ledger.reconcile(reservation, response_model=model, prompt_tokens=usage["input_tokens"],
                                  completion_tokens=usage["output_tokens"], total_tokens=usage["total_tokens"])
        elif current['response_model'] != model or any(current[key] != usage[field] for key, field in (
                ("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"), ("total_tokens", "total_tokens"))):
            raise StateStoreError("Settled billing differs from the persisted response.")


class NativeResearchJSONModel:
    """Existing research model port, explicitly scoped to one Skill invocation.

The Harness binds a stable operation prefix before execution. Context creation
is injected so retrieval, tokenizer and required sources remain run-configured.
    """

    def __init__(self, transport: JournalModelTransport, *, role: str, context_factory, parameters):
        if role not in {"proposer", "scientific_reviewer"}:
            raise StateStoreError("Research JSON model role is invalid.")
        self.transport = transport
        self.role = role
        self.context_factory = context_factory
        self.parameters = dict(parameters)
        self._operation_prefix = None
        self._planning_view = None
        self._ordinal = 0
        self.call_ids = []
        self.last_receipt = None
        self.last_usage = None
        self.receipts = []
        self.usages = []
        self.compositions = []
        self.last_payload = None
        self.reuses = []

    def accepts_response_model(self, model):
        if model == self.transport.identity['model_id']:
            return True
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        view = self.transport.journal.store.view()
        config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
        if _frozen_response_alias(view, base_url=self.transport.client.base_url,
                model_id=self.transport.identity['model_id'], response_model=model):
            return True
        return (config.get('response_model_exception') == RESPONSE_MODEL_EXCEPTION
                and self.transport.client.base_url == RESPONSE_MODEL_EXCEPTION['base_url']
                and self.transport.identity['model_id'] == RESPONSE_MODEL_EXCEPTION['requested_model']
                and model == RESPONSE_MODEL_EXCEPTION['response_model'])

    def revision_feedback(self):
        view=self.transport.journal.store.view()
        if self._operation_prefix is None:
            return None
        prepared=view.get('skill_invocations',self._operation_prefix)
        if prepared is None:
            return None
        from .result_action_intent import revision_feedback
        return revision_feedback(view,prepared['invocation'])

    def evidence_feedback(self):
        from .policy_evidence_need import feedback
        return feedback(self.transport.journal.store.view())

    def direction_feedback(self):
        from .direction_feedback import history
        return history(self.transport.journal.store.view())

    def preparation_resources(self):
        """Freeze resource context at invocation preparation, including replay."""
        from .preparation_authority import current
        from .resources import snapshot
        from .store_v2 import StateRef
        view=self.transport.journal.store.view()
        prepared=view.get('skill_invocations',self._operation_prefix)
        if prepared is None:
            return None
        source=view.at(StateRef.parse(prepared['invocation']['source_state_ref']))
        return snapshot(source,model_visible=True) if current(source) is not None else None

    def scientific_repair(self):
        from .scientific_preflight import repair_material
        view=self.transport.journal.store.view()
        prepared=view.get('skill_invocations',self._operation_prefix)
        return None if prepared is None else repair_material(view,prepared['invocation'])

    def scientific_materials(self):
        from .scientific_materials import material_view
        view=self.transport.journal.store.view()
        prepared=view.get('skill_invocations',self._operation_prefix)
        return None if prepared is None else material_view(view,prepared['invocation'])

    def proposal_rubrics_materials(self):
        from .proposal_rubrics_native import review_binding
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        return {} if prepared is None else review_binding(view, prepared['invocation'])

    def proposal_author_coverage(self, materials):
        from .proposal_rubrics_native import author_coverage
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        return {} if prepared is None else author_coverage(view, prepared['invocation'], materials)

    def preparation_materials(self):
        from .preparation_materials import material_view
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        return None if prepared is None else material_view(view, prepared['invocation'], self.role)

    def prepared_subject_config(self):
        from .prepared_subject_data import effective
        return effective(self.transport.journal.store.view())

    def prepared_subject_data(self):
        from .prepared_subject_data import available
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        return None if prepared is None else available(view, prepared['invocation'])

    def research_goal(self):
        from .design_context_coverage import goal_context
        return goal_context(self.transport.journal.store.view())

    def dependency_review_history(self):
        from .proposal_dependency_history import history
        view = self.transport.journal.store.view()
        return history(view, view.get('skill_invocations', self._operation_prefix)['invocation'])

    def research_goal_sources(self):
        """Return full original topic values for versioned whole-design reading."""
        view = self.transport.journal.store.view()
        return [dict(source_ref=ref.as_dict(), value=view.read_object(ref))
                for _, ref in view.references('inputs')
                if ref.object_schema in {'edara.research-topic-input/v2', 'edara.research-topic-input/v3'}]

    def bind_execution(self, invocation_id: str):
        from .store_v2 import _key

        self._operation_prefix = _key(invocation_id)
        self._planning_view = None
        bind = getattr(self.context_factory, 'bind_execution', None)
        if bind is not None:
            bind(invocation_id)
        self._ordinal = 0
        self.call_ids = []
        self.last_receipt = None
        self.last_usage = None
        self.receipts = []
        self.usages = []
        self.compositions = []
        self.last_payload = None
        self.reuses = []

    def literal_context_repair(self, entry):
        from .context_readability_repair import build
        view = self._planning_view or self.transport.journal.store.view()
        invocation = view.get('skill_invocations',self._operation_prefix)['invocation']
        return build(view,invocation,entry)

    def authoring_capabilities(self):
        from .design_capabilities import for_invocation
        view = self._planning_view or self.transport.journal.store.view()
        prepared = view.get('skill_invocations',self._operation_prefix)
        return None if prepared is None else for_invocation(view,prepared['invocation'])

    def context_fits(self, *, system: str, prompt: str, batch_target=False):
        """Read-only capacity probe; it never creates a call or reserves money."""
        if self._operation_prefix is None:
            raise StateStoreError('Context planning requires its bound Skill invocation.')
        from .research_memory import ContextBudgetExceeded
        from .research_revision import revision_system
        if self._planning_view is None:
            store = self.transport.journal.store
            reference = store.introduced_at('skill_invocations', self._operation_prefix)
            if reference is None:
                raise StateStoreError('Context planning requires a committed Skill invocation.')
            self._planning_view = store.view(reference)
        view = self._planning_view
        system = revision_system(view, self._operation_prefix, system, role=self.role)
        from .evidence_need_context import model_system
        system = model_system(self.transport.journal.store,view.get('skill_invocations',self._operation_prefix),system)
        target = None
        if batch_target:
            from .model_budget_state import context_budget_for_role, read_model_authorization
            limit = context_budget_for_role(view, self.role)['input_limit']
            configured = read_model_authorization(view)['roles'][self.role].get('context_batch_target', 6000)
            target = min(configured, max(1, limit // 4))
        factory = getattr(self.context_factory, 'for_capacity', None) if batch_target else None
        try:
            arguments = dict(role=self.role, system=system, prompt=prompt, identity=self.transport.identity)
            context = (factory(view, **arguments, input_limit=target) if factory is not None
                       else self.context_factory(view, **arguments))
        except ContextBudgetExceeded:
            return False
        return target is None or context['token_count'] <= target

    def list_calls(self, *, system: str, prompt: str):
        from .context_list_batches import resolved_calls
        operation = f'{self._operation_prefix}:model:{self.role}:{self._ordinal}'
        resolved = resolved_calls(self.transport.journal.store.view(), operation, prompt)
        if resolved is None:
            yield json.loads(prompt), *self.call(system=system, prompt=prompt)
            return
        ordinal = self._ordinal
        for body, request in resolved:
            captured = self.transport.journal.store.read_object(ObjectRef.parse(request['context_ref']))
            yield body, *self.call(system=request['messages'][0]['content'],
                prompt=context_query(captured),
                _operation=request['operation_id'], _captured=captured)
        self._ordinal = ordinal + 1

    def save_proposal_draft(self, record, *, receipt=None):
        from .proposal_drafts import save
        return save(self, record, receipt=receipt)

    def output_capacity(self):
        from .model_capacity import role_capacity
        return role_capacity(self.transport.journal.store.view(), self.role)

    def research_work_policy(self):
        from .research_work_policy import effective
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        return effective(view, None if prepared is None else prepared['invocation'])

    def proposal_repair_seed(self):
        from .engineering_repair import seed_for_invocation
        view = self.transport.journal.store.view()
        prepared = view.get("skill_invocations", self._operation_prefix)
        return None if prepared is None else seed_for_invocation(view, prepared["invocation"])

    def proposal_response_contract_enabled(self):
        """A prepared invocation owns its source version, including on replay."""
        from .store_v2 import StateRef
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        if prepared is None:
            return False
        source = view.at(StateRef.parse(prepared['invocation']['source_state_ref']))
        from .proposal_delivery import enabled
        return (enabled(source) and
            'agent/proposal_response_protocol.py' in source.source_manifest.get('package_sources', {}))

    def delivery_profile(self):
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        if prepared is not None:
            from .work_successor import readable_skill, PROFILE
            if readable_skill(prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']):
                return PROFILE
        return None

    def _authorized_output(self, amount, *, legacy):
        capacity = self.output_capacity()
        return (amount in legacy if capacity is None else
            type(amount) is int and 0 < amount <= capacity['max_output_tokens'])

    def call_proposal_part(self, *, system: str, prompt: str, max_tokens: int):
        """One journaled part; the compositor owns bounded structural recovery."""
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        versions = {('proposal.experiment.design', 'v7'): 'proposal-parts/v1',
                    ('proposal.design.revise', 'v3'): 'proposal-parts/v1',
                    ('proposal.experiment.design', 'v8'): 'proposal-parts/v2',
                    ('proposal.design.revise', 'v4'): 'proposal-parts/v2',
                    ('proposal.experiment.design', 'v9'): 'proposal-parts/v3',
                    ('proposal.design.revise', 'v5'): 'proposal-parts/v3',
                    ('proposal.experiment.design', 'v10'): 'proposal-parts/v4',
                    ('proposal.design.revise', 'v6'): 'proposal-parts/v4',
                    ('proposal.experiment.design', 'v11'): 'proposal-parts/v5',
                    ('proposal.design.revise', 'v7'): 'proposal-parts/v5',
                    ('proposal.experiment.design', 'v12'): 'proposal-parts/v6',
                    ('proposal.design.revise', 'v8'): 'proposal-parts/v6',
                    ('proposal.experiment.design', 'v13'): 'proposal-parts/v7',
                    ('proposal.design.revise', 'v9'): 'proposal-parts/v7',
                    ('proposal.experiment.design', 'v14'): 'proposal-parts/v8',
                    ('proposal.design.revise', 'v10'): 'proposal-parts/v8',
                    ('proposal.experiment.design', 'v15'): 'proposal-parts/v9',
                    ('proposal.design.revise', 'v11'): 'proposal-parts/v9',
                    ('proposal.experiment.design', 'v16'): 'proposal-parts/v10',
                    ('proposal.design.revise', 'v12'): 'proposal-parts/v10',
                    ('proposal.experiment.design', 'v17'): 'proposal-parts/v11',
                    ('proposal.design.revise', 'v13'): 'proposal-parts/v11'}
        expected = None if prepared is None else versions.get((
            prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']))
        if expected is None:
            raise StateStoreError('Proposal parts require the versioned composite Skill.')
        body = json.loads(prompt)
        composition = body.get('inputs', {}).get('composition', {})
        from .model_capacity import validate_request_capacity
        validate_request_capacity(view, self.role, composition)
        if (not body.get('operation', '').startswith('proposal.composition.')
                or composition.get('implementation') != expected):
            raise StateStoreError('Proposal part lacks its frozen composition request.')
        if expected in {'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'} and (self.research_work_policy() is None or composition.get('work_policy') != self.research_work_policy()):
            raise StateStoreError('Development Proposal lacks its frozen work policy.')
        if expected in {'proposal-parts/v6', 'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'} and composition.get('purpose') == 'dependency_coverage':
            if (self.role != 'scientific_reviewer' or not self._authorized_output(max_tokens, legacy={32768})
                    or composition.get('role') != self.role or composition.get('accounting_owner') != 'execution'):
                raise StateStoreError('Dependency coverage requires its frozen independent Reviewer capacity.')
        elif self.role != 'proposer' or not self._authorized_output(max_tokens, legacy={32768, 65536, 131072}):
            raise StateStoreError('Proposal part output capacity is not authorized.')
        from .proposal_delivery_admission import admit
        admit(view, f'{self._operation_prefix}:model:{self.role}:{self._ordinal}', prompt)
        return self.call(system=system, prompt=prompt, _proposal_max_tokens=max_tokens)

    def saved_review_inputs(self):
        from .proposal_review_v3 import saved_full_inputs
        return saved_full_inputs(self.transport.journal.store.view(), self._operation_prefix)

    def saved_review_calls(self):
        from .proposal_review_v3 import saved_review_calls
        return saved_review_calls(self.transport.journal.store.view(), self._operation_prefix)

    def save_review_inputs(self, frozen):
        from .proposal_review_v3 import save_review_inputs
        save_review_inputs(self.transport.journal.store, self._operation_prefix, frozen)

    def call_staged_review(self, *, phase, variant, system, prompt):
        from .review_cycle import for_operation
        from .proposal_review_staged import expected_messages, operation
        from .research_revision import revision_system
        from .evidence_need_context import model_system
        store = self.transport.journal.store
        operation_id = operation(self._operation_prefix, phase, variant)
        spec = for_operation(store.view(), operation_id)
        if self.role != 'scientific_reviewer' or not spec or dict(system=system, prompt=prompt) != expected_messages(store.view(), self._operation_prefix, phase, variant):
            raise StateStoreError('Staged Review requires its exact frozen phase and observed recovery strategy.')
        system = revision_system(store.view(), self._operation_prefix, system, role=self.role)
        system = model_system(store, store.view().get('skill_invocations', self._operation_prefix), system)
        return self.call(system=system, prompt=prompt, _operation=operation_id, _proposal_max_tokens=spec['parameters']['max_tokens'])

    def call_readable_review(self, *, system, prompt, max_tokens):
        from .review_handoff import current
        from .proposal_review_readable import messages
        view = self.transport.journal.store.view()
        grant = current(view, self._operation_prefix)
        if (not grant or self.role != 'scientific_reviewer' or max_tokens != 131072
                or dict(system=system, prompt=prompt) != messages(self.saved_review_inputs())):
            raise StateStoreError('Readable Review requires its exact one-shot authorization.')
        self._ordinal = int(grant['operation_id'].rsplit(':', 1)[1])
        return self.call(system=system, prompt=prompt, _proposal_max_tokens=max_tokens)

    def call_proposal_review(self, *, system: str, prompt: str, max_tokens: int):
        """A bounded independent review unit using the frozen Reviewer capacity."""
        if self.role != 'scientific_reviewer' or not self._authorized_output(max_tokens, legacy={32768}):
            raise StateStoreError('Whole-design review cannot change its frozen role or output ceiling.')
        prepared = self.transport.journal.store.view().get('skill_invocations', self._operation_prefix)
        body = json.loads(prompt)
        if (prepared is None or prepared['invocation']['capability_id'] != 'proposal.design.review'
                or prepared['skill_spec']['skill_version'] not in {'v3', 'v4', 'v5'}
                or not body.get('operation', '').startswith('proposal.review.')
                or body.get('inputs', {}).get('review_composition', {}).get('implementation') != ('proposal-review/v5' if prepared['skill_spec']['skill_version'] == 'v5' else 'proposal-review/v4' if prepared['skill_spec']['skill_version'] == 'v4' else 'proposal-review/v3')):
            raise StateStoreError('Whole-design review unit lacks its frozen versioned invocation.')
        if prepared['skill_spec']['skill_version'] in {'v4','v5'} and (self.research_work_policy() is None or body['inputs']['review_composition'].get('work_policy') != self.research_work_policy()):
            raise StateStoreError('Development Review lacks its frozen work policy.')
        from .model_capacity import validate_request_capacity
        validate_request_capacity(self.transport.journal.store.view(), self.role, body['inputs']['review_composition'])
        return self.call(system=system, prompt=prompt, _proposal_max_tokens=max_tokens)

    def _prepare_call(self, *, system: str, prompt: str, _operation=None, _captured=None, _proposal_max_tokens=None):
        """Render and admit one request without journaling, reserving or sending."""
        if self._operation_prefix is None:
            raise StateStoreError("Research model lacks its bound Skill invocation.")
        operation = _operation or f"{self._operation_prefix}:model:{self.role}:{self._ordinal}"
        journal = self.transport.journal
        original_operation = operation
        from .output_context import operation_for, context_for, scientific_prompt
        if _operation is None and _proposal_max_tokens is None:
            operation = operation_for(journal.store.view(), operation)
        from .output_feedback import repair_feedback
        view = journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        from .proposal_delivery_admission import response_body, response_progress
        response = response_body(prompt)
        response_seed = None
        if response is not None:
            response['response_delivery'] = response_progress(view, operation, response)
            from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3, REQUEST_REPRESENTATION
            if response['response_delivery']['schema_version'] in {DELIVERY_V2, DELIVERY_V3}:
                response['request_representation'] = REQUEST_REPRESENTATION
            from .engineering_repair import seed_for_invocation
            from .proposal_repair_seed import RESPONSE_SEED, response_seed_input
            seed = seed_for_invocation(view, prepared['invocation'])
            if seed is not None and seed.get('schema_version') == RESPONSE_SEED:
                response_seed = seed
                response['development_feedback'] = response_seed_input(view, seed)
            prompt = json.dumps(response, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        response_version = None if response is None else response.get('response_delivery', {}).get('schema_version')
        from .research_revision import revision_system
        if _operation is None or response is not None and response.get('response_task', {}).get('task_id') in {'h1', 'h2', 'joint'}:
            system = revision_system(view, self._operation_prefix, system, role=self.role)
            from .evidence_need_context import model_system
            system = model_system(journal.store, prepared, system)
        feedback = None if prepared is None or _operation is not None or _proposal_max_tokens is not None else repair_feedback(view, prepared['invocation'])
        if response_seed is not None:
            feedback = None  # The explicit recovery carries one normalized draft and scientific questions.
        capacity_feedback = None
        if response is not None and response.get('response_task', {}).get('task_id') in {'h1', 'h2', 'joint'}:
            reason = response.get('response_attempt', {})
            if reason.get('kind') == 'expand_output':
                capacity_feedback = {'call_ids': [reason['source_call_id']]}
        if _proposal_max_tokens is not None and _proposal_max_tokens > self.parameters['max_tokens'] and self.output_capacity() is None:
            if not self.call_ids:
                seed = self.proposal_repair_seed()
                body = json.loads(prompt)
                node = body['inputs']['composition']['node_id']
                entries = [] if seed is None else [entry for entry in seed['entries']
                    if entry['row']['node_id'] == node]
                if not entries or entries[-1]['row']['status'] != 'truncated':
                    raise StateStoreError('Proposal capacity increase lacks its preceding truncated call.')
                source_id = entries[-1]['row']['call_id']
            else:
                source_id = self.call_ids[-1]
            prior = view.get('model_calls', source_id)
            prior_request = view.read_object(ObjectRef.parse(prior['request_ref']))
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(prior['response_ref'])),
                model_id=prior_request['model_identity']['model_id'], usage=prior['usage'], view=view)
            # A formatting correction keeps the already-authorized larger
            # envelope and its original truncation evidence. It must not
            # misclassify a complete invalid JSON response as truncation.
            if response['choices'][0].get('finish_reason') != 'length':
                adjustment = prior_request.get('parameter_adjustment')
                if adjustment is None:
                    raise StateStoreError('Proposal capacity increase lacks confirmed truncation.')
                source_id = adjustment['source_call_id']
            source = view.get('model_calls', source_id)
            source_request = view.read_object(ObjectRef.parse(source['request_ref']))
            source_prompt = json.loads(scientific_prompt(view, source_request))
            current_prompt = json.loads(prompt)
            before = source_prompt['inputs']['composition']
            after = current_prompt['inputs']['composition']
            if any(before[key] != after[key] for key in ('root_sha256', 'node_id', 'dependencies_sha256')):
                raise StateStoreError('Proposal capacity evidence belongs to another part.')
            capacity_feedback = {'call_ids': [source_id]}
        if ':output:' in operation:
            _original, plan_sha = operation.rsplit(':output:', 1)
            plan_ref = view.reference('context_plans', plan_sha)
            if plan_ref is not None:
                plan = view.read_object(plan_ref)
                if plan.get('cause') == 'output_truncated':
                    capacity_feedback = {'call_ids': [plan['call_id']]}
                    if plan['implementation'] == 'context-manager/v8':
                        from .output_context import regeneration_prompt
                        prompt = regeneration_prompt(view, plan, response_version=response_version)
        if feedback is not None:
            from .output_composition import reuse_output
            reused = reuse_output(view,feedback,role=self.role,ordinal=self._ordinal,
                invocation_id=self._operation_prefix,system=system,prompt=prompt,identity=self.transport.identity)
            if reused is not None:
                return dict(mode='reuse', operation=operation, reused=reused,
                    source_state_ref=prepared['invocation']['source_state_ref'])
            failed = view.get('model_calls',feedback['call_ids'][-1])
            request = view.read_object(ObjectRef.parse(failed['request_ref']))
            from .output_context import scientific_suffix
            if scientific_suffix(request['operation_id']) != f'{self.role}:{self._ordinal}':
                feedback = None
        if feedback is not None:
            request = view.get('repair_requests', prepared['invocation']['plan_node_id'])
            from .output_feedback import corrected_output_prompt, previous_output
            prompt = corrected_output_prompt(prompt, feedback, request, self.role,
                                               previous=previous_output(view, feedback))
            response = response_body(prompt)
            from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
            if response is not None and response.get('response_delivery', {}).get('schema_version') in {DELIVERY_V2, DELIVERY_V3}:
                prior = view.get('model_calls', feedback['call_ids'][-1])
                prior_request = view.read_object(ObjectRef.parse(prior['request_ref']))
                prior_body = response_body(scientific_prompt(view, prior_request))
                paths = sorted({path.split(' [', 1)[0] for path in feedback['errors'] if path.startswith('/')})
                if response.get('output_correction', {}).get('mode') == 'regenerate_no_complete_object':
                    paths = ['/']
                response['response_attempt'] = dict(kind='repair_fields', source_call_id=prior['call_id'],
                    diagnostic_paths=paths,
                    previous_output_limit=prior_request['parameters']['max_tokens'])
                if prior_body is not None and 'response_task' in prior_body:
                    response['response_task'] = dict(prior_body['response_task'], attempt=prior_body['response_task']['attempt'] + 1)
                prompt = json.dumps(response, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        existing = journal.find_operation(operation)
        if existing is None:
            from .research_memory import ContextBudgetExceeded
            from .context_management import managed_context
            try:
                from .proposal_response_protocol import DELIVERY_V3
                context = _captured or (None if response_version == DELIVERY_V3 else
                    managed_context(journal.store.view(), operation, system=system, prompt=prompt))
                if context is None:
                    context = context_for(journal.store.view(), operation, response_version=response_version)
                if context is None:
                    context = self.context_factory(journal.store.view(), role=self.role, system=system,
                                                   prompt=prompt, identity=self.transport.identity)
            except ContextBudgetExceeded as error:
                error.management.update(operation_id=operation, role=self.role, system=system, prompt=prompt)
                raise
        else:
            request = journal.store.read_object(ObjectRef.parse(existing["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
            if (prepared is None or request['operation_id'] != operation
                    or context['role'] != self.role
                    or view.reference('plan_nodes', prepared['invocation']['plan_node_id']) !=
                    ObjectRef.parse(prepared['node_ref'])):
                raise StateStoreError('Saved operation differs from its original prepared work.')
            # Saved input is authoritative. A consumer repair is not a new request.
            system = context['messages'][0]['content']
            prompt = scientific_prompt(view, request)
        # Reusing a result must preserve the original task prompt and all
        # selected sources; do not rebuild context against a later commit.
        from .context_encoding import prompt_matches
        if existing is None:
            managed = False
            input_managed = False
            from .context_regeneration_encoding import context as reencoded_context, SCHEMA as ENCODING_RESOLUTION
            from .proposal_response_protocol import DELIVERY_V3
            encoded = (None if response_version == DELIVERY_V3 else
                reencoded_context(journal.store.view(), operation, system=system, prompt=prompt))
            if encoded is not None:
                input_managed = True
                managed = context == encoded
            from .context_management import merged_prompt
            for key, ref in (() if response_version == DELIVERY_V3 else journal.store.view().references('context_plans')):
                plan = journal.store.read_object(ref)
                if (plan['cause'] == 'input_capacity' and plan['operation_id'] == operation and plan['system'] == system and plan['prompt'] == prompt
                        and journal.store.view().reference('context_resolutions', key) is not None):
                    if journal.store.view().get('context_resolutions', key).get('schema_version') == ENCODING_RESOLUTION:
                        continue
                    input_managed = True
                    managed = context_query(context) == merged_prompt(journal.store.view(), ref)
            if ':output:' in operation and not input_managed:
                managed = (context_query(context) == context_query(context_for(journal.store.view(), operation, response_version=response_version))
                           and scientific_prompt(journal.store.view(), {'operation_id': operation}, response_version=response_version) == prompt)
            if (context["role"] != self.role or context["messages"][0]["content"] != system
                    or not (managed or prompt_matches(context, prompt))):
                raise StateStoreError("Research prompt differs from its captured operation context.")
        from .model_budget_state import repair_parameters, affordable_parameters
        response_request = response_body(prompt)
        from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
        modern_response = response_request is not None and response_request.get('response_delivery', {}).get('schema_version') in {DELIVERY_V2, DELIVERY_V3}
        maximum_response = (response_request is not None and
            response_request.get('response_delivery', {}).get('schema_version') == DELIVERY_V3)
        capacity_decision = request.get('capacity_decision') if existing is not None else None
        if existing is None and maximum_response:
            from .model_budget_state import plan_request_capacity, ModelBudgetExceeded
            try:
                planned = plan_request_capacity(self.transport, context, operation, self.parameters)
            except ModelBudgetExceeded as error:
                from .proposal_composition import PartCapacityUnavailable
                raise PartCapacityUnavailable(str(error)) from error
            parameters, capacity_decision = planned['parameters'], planned['capacity_decision']
        else:
            parameters = (request['parameters'] if existing is not None else
                repair_parameters(journal.store.view(),self.parameters,role=self.role,
                    feedback=capacity_feedback or feedback,
                    **({'attempted_context': context} if modern_response else {})))
            if existing is None:
                if prepared is not None and prepared['invocation']['capability_id'] in {'science.review','science.clarify','science.adjudicate'}:
                    parameters=dict(parameters,max_tokens=16384,request_options=dict(parameters['request_options'],stream=True))
                if _proposal_max_tokens is not None:
                    parameters = dict(parameters, max_tokens=(_proposal_max_tokens if self.output_capacity() is not None else min(parameters['max_tokens'], _proposal_max_tokens)))
                parameters = affordable_parameters(self.transport,context,operation,parameters,
                    default_limit=self.parameters['max_tokens'])
                capacity = self.output_capacity()
                if capacity is not None:
                    available = capacity['model_context_window'] - context['token_count'] - capacity['safety_margin']
                    parameters['max_tokens'] = min(parameters['max_tokens'], available, capacity['max_output_tokens'])
                    if parameters['max_tokens'] <= 0:
                        from .proposal_composition import PartCapacityUnavailable
                        raise PartCapacityUnavailable('No output space remains after the complete required input.')
                    if _proposal_max_tokens is not None:
                        body = json.loads(prompt).get('inputs', {})
                        meta = body.get('composition', body.get('review_composition', {}))
                        action = meta.get('work_progress', {}).get('action', '')
                        if 'expand_output/' in action:
                            ids = []
                            for key in reversed(self.call_ids):
                                prior_call = view.get('model_calls', key)
                                prior_request = view.read_object(ObjectRef.parse(prior_call['request_ref']))
                                source_body = json.loads(scientific_prompt(view, prior_request)).get('inputs', {})
                                source_meta = source_body.get('composition', source_body.get('review_composition', {}))
                                if all(source_meta.get(k) == meta.get(k) for k in ('root_sha256', 'node_id')):
                                    ids = [key]
                                    break
                            if not ids and 'composition' in body:
                                seed = self.proposal_repair_seed()
                                ids = [] if seed is None else [e['row']['call_id'] for e in seed['entries']
                                    if e['row']['node_id'] == meta.get('node_id')]
                            if ids:
                                prior_call = view.get('model_calls', ids[-1])
                                prior_request = view.read_object(ObjectRef.parse(prior_call['request_ref']))
                                if parameters['max_tokens'] <= prior_request['parameters']['max_tokens']:
                                    from .proposal_composition import PartCapacityUnavailable
                                    raise PartCapacityUnavailable('No larger output fits the complete input and remaining budget.')

        if _proposal_max_tokens is not None:
            if existing is None and capacity_feedback is not None:
                prior = view.get('model_calls', capacity_feedback['call_ids'][-1])
                prior_request = view.read_object(ObjectRef.parse(prior['request_ref']))
                if parameters['max_tokens'] <= prior_request['parameters']['max_tokens']:
                    from .proposal_composition import PartCapacityUnavailable
                    raise PartCapacityUnavailable('No larger Proposal leaf request fits its frozen capacity and remaining budget.')
        from .review_handoff import for_operation
        trial = for_operation(view, operation)
        from .review_cycle import for_operation as cycle_operation
        cycle = cycle_operation(view, operation)
        if cycle and existing is None:
            if parameters['max_tokens'] != cycle['parameters']['max_tokens']:
                raise StateStoreError('Staged output does not fit its frozen capacity.')
            parameters = dict(cycle['parameters'])
        if trial and existing is None:
            if parameters['max_tokens'] != trial['parameters']['max_tokens']:
                raise StateStoreError('Complete readable Review exceeds its exact output/budget envelope.')
            parameters = dict(trial['parameters'])
        from .proposal_delivery_admission import admit, check_response_capacity
        admit(view, operation, prompt)
        if existing is None:
            from .proposal_delivery_admission import check_response_attempt
            check_response_attempt(view, response_body(prompt), parameters)
            check_response_capacity(view, operation, prompt, context)
            capacity_adjustment = (None if capacity_decision is not None else
                actual_capacity_audit(view, parameters, role=self.role, feedback=capacity_feedback))
        else:
            capacity_adjustment = request.get('parameter_adjustment')
        return dict(mode='new' if existing is None else 'saved', operation=operation,
            original_operation=original_operation, system=system, prompt=prompt, context=context,
            parameters=parameters, parameter_adjustment=capacity_adjustment, capacity_decision=capacity_decision,
            existing=existing, feedback=feedback,
            source_state_ref=None if prepared is None else prepared['invocation']['source_state_ref'])

    def call_response_task(self, *, system, prompt, preview=False):
        from .proposal_response_protocol import validate_response_task, TASK_IDS
        task = validate_response_task(json.loads(prompt)['response_task'])
        if task['task_id'] == 'full' or not self.proposal_response_recovery_enabled():
            raise StateStoreError('Fixed comparison task lacks its prospective protocol.')
        ordinal = 100 + TASK_IDS.index(task['task_id']) * 2 + task['attempt']
        operation = f'{self._operation_prefix}:model:{self.role}:{ordinal}'
        method = self.preview_call if preview else self.call
        return method(system=system, prompt=prompt, _operation=operation)

    def proposal_response_delivery_version(self):
        from .proposal_response_protocol import delivery_version
        return delivery_version(self.transport.journal.store.view())

    def proposal_response_recovery_enabled(self):
        from .proposal_response_protocol import recovery_enabled
        return recovery_enabled(self.transport.journal.store.view())

    def preview_call(self, *, system: str, prompt: str, _operation=None, _captured=None, _proposal_max_tokens=None):
        """Preview the actual request; no call, ledger reservation or ordinal is created.

        A successful preview does not reserve future budget or guarantee that a
        later correction fits. Sending repeats preparation against current state.
        """
        from .store_v2 import digest
        plan = self._prepare_call(system=system, prompt=prompt, _operation=_operation,
            _captured=_captured, _proposal_max_tokens=_proposal_max_tokens)
        result = dict(mode=plan['mode'], operation_id=plan['operation'],
            source_state_ref=plan['source_state_ref'], model_identity=dict(self.transport.identity))
        if plan['mode'] == 'reuse':
            result['reuse'] = plan['reused'][2]
            return result
        context, parameters = plan['context'], plan['parameters']
        decision = plan['capacity_decision']
        if decision is not None:
            budget = dict(decision['capability'], input_limit=decision['input_limit'])
            result['capacity_decision'] = decision
        else:
            from .model_budget_state import context_budget_for_role
            budget = context_budget_for_role(self.transport.journal.store.view(), self.role)
        result.update(system=plan['system'], prompt=plan['prompt'], context=context,
            parameters=parameters, parameter_adjustment=plan['parameter_adjustment'],
            request_sha256=research_request_sha256(self.transport.identity, context['messages']),
            context_sha256=digest(context), prompt_sha256=hashlib.sha256(plan['prompt'].encode()).hexdigest(),
            capacity=dict(input_count=context['token_count'], input_limit=budget['input_limit'],
                model_context_window=budget['model_context_window'], output_tokens=parameters['max_tokens'],
                safety_margin=budget['safety_margin'],
                remaining_input=budget['input_limit']-context['token_count'], future_remedy='conditional'))
        if decision is not None:
            result['capacity']['capture_input_limit'] = decision['capture_input_limit']
            result['capacity']['limiting_factors'] = decision['limiting_factors']
        return result

    def call(self, *, system: str, prompt: str, _operation=None, _captured=None, _proposal_max_tokens=None):
        plan = self._prepare_call(system=system, prompt=prompt, _operation=_operation,
            _captured=_captured, _proposal_max_tokens=_proposal_max_tokens)
        journal = self.transport.journal
        if plan['mode'] == 'reuse':
            payload, receipt, record = plan['reused']
            self.reuses.append(journal.store.put_object('output_reuse', record))
            self.receipts.append(receipt)
            self.last_receipt, self.last_payload = receipt, payload
            self.last_usage = dict(cost_microusd=0, model_calls=0, executor_calls=1, network_requests=0)
            self.usages.append(dict(self.last_usage))
            self._ordinal += 1
            return payload, dict(receipt), dict(self.last_usage)
        context, parameters = plan['context'], plan['parameters']
        system, prompt = plan['system'], plan['prompt']
        feedback, original_operation = plan['feedback'], plan['original_operation']
        if _proposal_max_tokens is not None:
            self.last_request_max_tokens = parameters['max_tokens']
        call_id = (journal.prepare(plan['operation'], context, parameters=parameters,
            parameter_adjustment=plan['parameter_adjustment'],
            **({'capacity_decision': plan['capacity_decision']} if plan['capacity_decision'] is not None else {})) if plan['mode'] == 'new'
            else plan['existing']['call_id'])
        self.last_receipt = None
        self.last_usage = None
        output_error = None
        truncated = False
        try:
            content, usage = self.transport.obtain(call_id)
        except (ProviderOutputEmpty,ProviderOutputTruncated) as error:
            call_id = journal.latest(call_id)['call_id']
            saved,usage = journal.saved_response(call_id)
            raw,_ = read_provider_delivery(saved,model_id=self.transport.identity['model_id'],usage=usage,view=journal.store.view())
            content = provider_response_content(raw,allow_incomplete=True)
            output_error = str(error)
            truncated = isinstance(error, ProviderOutputTruncated)
        call_id = journal.latest(call_id)['call_id']
        if usage is None:
            raise StateStoreError("Research response usage is unavailable; its raw response remains saved.")
        cost, price_source = None, None
        if self.transport.ledger is not None:
            saved, _ = journal.saved_response(call_id)
            attempt_id = json.loads(saved)["budget_attempt"]["reservation_id"]
            attempt = self.transport.ledger.attempt_record(BudgetReservation(attempt_id))
            cost = attempt["charged_cost_microusd"]
            price_source = "budget-policy-" + self.transport.ledger.receipt()["policy_sha256"]
            if attempt['status']=='estimated':
                price_source = 'user-authorized-estimate:' + price_source
        saved, _ = journal.saved_response(call_id)
        delivered,_ = read_provider_delivery(saved,model_id=self.transport.identity['model_id'],usage=usage,
            view=journal.store.view())
        request_hash = research_request_sha256(self.transport.identity, context["messages"])
        receipt = build_research_model_call(role="research_proposer" if self.role == "proposer" else "research_reviewer",
            endpoint_id=self.transport.identity["provider_endpoint_id"], configured_model=self.transport.identity["model_id"],
            response_model=delivered['model'], request_sha256=request_hash,
            response_sha256=hashlib.sha256(content.encode()).hexdigest(),
            input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
            cost_status="priced" if cost is not None else "unpriced_authorized",
            cost_microusd=cost, pricing_source=price_source, status="completed")
        journal.store.put_object("research_artifact", receipt)
        self.last_receipt = receipt
        view = journal.store.view()
        connection_count = sum(view.read_object(ref)['invocation_id'] == call_id
                               for _, ref in view.references('network_operations'))
        self.last_usage = {"cost_microusd": 0 if cost is None else cost,
                           "executor_calls": 1, "model_calls": 1, "network_requests": connection_count or 1}
        self.call_ids.append(call_id)
        self.receipts.append(receipt)
        self.usages.append(dict(self.last_usage))
        self._ordinal += 1
        if truncated:
            from .research_memory import ContextBudgetExceeded
            raise ContextBudgetExceeded('Output requires compact regeneration.', management=dict(
                cause='output_truncated', call_id=call_id, operation_id=original_operation,
                role=self.role, system=system, prompt=prompt, snapshot=context))
        if output_error is not None:
            from .output_feedback import ModelOutputError
            raise ModelOutputError(output_error, **(dict(field=feedback['field'],accepted=feedback['accepted'],
                errors=feedback['errors'],candidate_source_call_id=feedback['candidate_source_call_id'])
                if feedback is not None and feedback['field'] is not None else {}))
        try:
            payload, _ = parse_json_response(content)
        except ValueError as error:
            from .output_feedback import ModelOutputError
            if feedback is not None and feedback['field'] is not None:
                raise ModelOutputError('Repair response is not exact JSON.',field=feedback['field'],accepted=feedback['accepted'],
                    errors=feedback['errors'],candidate_source_call_id=feedback['candidate_source_call_id']) from error
            from .output_correction_context import syntax_diagnostic
            diagnostic = syntax_diagnostic(content)
            details = {'response': 'Research response content is not exact JSON.'}
            if diagnostic is not None:
                details['json_syntax'] = json.dumps(diagnostic, ensure_ascii=False, sort_keys=True)
            raise ModelOutputError("Research response content is not exact JSON.", errors=details) from error
        if not isinstance(payload, dict) and not (feedback is not None and feedback['field'] is not None):
            from .output_feedback import ModelOutputError
            raise ModelOutputError("Research response content must be a JSON object.")
        if feedback is not None and feedback['field'] is not None:
            from .output_composition import effective_payload, combine, SCHEMA
            base = effective_payload(journal.store.view(),feedback['candidate_source_call_id'])
            payload = combine(base,feedback,payload)
            from .store_v2 import digest
            composition = dict(schema_version=SCHEMA,call_id=call_id,
                feedback_ref=view.reference('output_feedback',feedback['feedback_id']).as_dict(),payload_sha256=digest(payload))
            self.compositions.append(journal.store.put_object('output_composition',composition))
        else:
            from .proposal_response_protocol import VERSION
            try:
                body = json.loads(prompt.split('\n<output_correction>', 1)[0])
            except (ValueError, TypeError):
                body = {}
            if isinstance(body, dict) and body.get('response_contract', {}).get('schema_version') == VERSION:
                from .output_composition import normalized_output
                payload, normalization = normalized_output(journal.store.view(), call_id, body['operation'], feedback=feedback)
                if normalization is not None:
                    self.compositions.append(journal.store.put_object('output_composition', normalization))
                    if normalization.get('repair_scope', {}).get('out_of_scope'):
                        from .output_feedback import ModelOutputError
                        raise ModelOutputError('Response repair changed fields outside its bound diagnosis.',
                            errors={row['path']:'Preserve this unrelated original value.' for row in normalization['repair_scope']['out_of_scope']})
        self.last_payload = payload
        return payload, dict(receipt), dict(self.last_usage)
