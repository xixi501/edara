from __future__ import annotations

import base64
import json
import hashlib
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


PARAMETERS = {"max_tokens", "temperature", "json_mode", "request_options", "response_format_json"}


class ProviderOutputTruncated(StateStoreError):
    """A saved and accounted response exhausted its output allowance."""


class ProviderOutputEmpty(StateStoreError):
    """The provider returned no usable answer; the raw delivery remains saved."""

    code = 'model_output_empty'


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
    if not isinstance(config, dict) or config.get('schema_version') != 'edara.api-research-config/v2':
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


class JournalModelTransport:
    def __init__(self, journal: ModelCallJournal, *, client: LLMClient, identity, ledger=None):
        self.journal = journal
        self.client = client
        self.identity = dict(identity)
        self.ledger = ledger
        self._client_settings = (client.base_url, client.model, client.api_key_env,
                                 client.response_format_json, client.billing_mode)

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
        if (client.max_retries != 0 or client.runtime_instruction
                or client.request_options != parameters["request_options"]):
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

    def _obtain_once(self, call_id: str) -> tuple[str, dict[str, int] | None]:
        record = self.journal.record(call_id)
        request = self.journal.store.read_object(ObjectRef.parse(record["request_ref"]))
        self._validate_client(request)
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger, CampaignLedger):
            from .policy_evidence_need import allowance_at_call, query_at_call
            allowance = allowance_at_call(self.journal.store, record)
            self.ledger.bind_request(call_id, record['request_ref']['sha256'], research_allowance=allowance,
                research_query_id=query_at_call(self.journal.store, record))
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
                self.journal.save_response(call_id, canonical_bytes(envelope), usage=_provider_usage(normalized))

            def transfer_diagnostic(diagnostic, partial):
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
        response, attempt = read_provider_delivery(saved, model_id=self.identity["model_id"], usage=usage,
            view=self.journal.store.view())
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger,CampaignLedger):
            self.ledger.check_request(attempt,request_id=call_id,request_sha256=record['request_ref']['sha256'])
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

    def research_goal(self):
        from .design_context_coverage import goal_context
        return goal_context(self.transport.journal.store.view())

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

    def call_proposal_part(self, *, system: str, prompt: str, max_tokens: int):
        """One journaled part; the compositor owns bounded structural recovery."""
        if self.role != 'proposer' or max_tokens not in {32768, 65536, 131072}:
            raise StateStoreError('Proposal part output capacity is not authorized.')
        view = self.transport.journal.store.view()
        prepared = view.get('skill_invocations', self._operation_prefix)
        versions = {('proposal.experiment.design', 'v7'): 'proposal-parts/v1',
                    ('proposal.design.revise', 'v3'): 'proposal-parts/v1',
                    ('proposal.experiment.design', 'v8'): 'proposal-parts/v2',
                    ('proposal.design.revise', 'v4'): 'proposal-parts/v2',
                    ('proposal.experiment.design', 'v9'): 'proposal-parts/v3',
                    ('proposal.design.revise', 'v5'): 'proposal-parts/v3',
                    ('proposal.experiment.design', 'v10'): 'proposal-parts/v4',
                    ('proposal.design.revise', 'v6'): 'proposal-parts/v4'}
        expected = None if prepared is None else versions.get((
            prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']))
        if expected is None:
            raise StateStoreError('Proposal parts require the versioned composite Skill.')
        body = json.loads(prompt)
        if (not body.get('operation', '').startswith('proposal.composition.')
                or body.get('inputs', {}).get('composition', {}).get('implementation') != expected):
            raise StateStoreError('Proposal part lacks its frozen composition request.')
        return self.call(system=system, prompt=prompt, _proposal_max_tokens=max_tokens)

    def call(self, *, system: str, prompt: str, _operation=None, _captured=None, _proposal_max_tokens=None):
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
        from .research_revision import revision_system
        if _operation is None:
            system = revision_system(view, self._operation_prefix, system, role=self.role)
        feedback = None if prepared is None or _operation is not None or _proposal_max_tokens is not None else repair_feedback(view, prepared['invocation'])
        capacity_feedback = None
        if _proposal_max_tokens is not None and _proposal_max_tokens > self.parameters['max_tokens']:
            if not self.call_ids:
                raise StateStoreError('Proposal capacity increase lacks its preceding truncated call.')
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
        if feedback is not None:
            from .output_composition import reuse_output
            reused = reuse_output(view,feedback,role=self.role,ordinal=self._ordinal,
                invocation_id=self._operation_prefix,system=system,prompt=prompt,identity=self.transport.identity)
            if reused is not None:
                payload,receipt,record = reused
                self.reuses.append(journal.store.put_object('output_reuse',record))
                self.receipts.append(receipt)
                self.last_receipt,self.last_payload = receipt,payload
                self.last_usage = dict(cost_microusd=0,model_calls=0,executor_calls=1,network_requests=0)
                self.usages.append(dict(self.last_usage))
                self._ordinal += 1
                return payload,dict(receipt),dict(self.last_usage)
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
        existing = journal.find_operation(operation)
        if existing is None:
            from .research_memory import ContextBudgetExceeded
            from .context_management import managed_context
            try:
                context = _captured or managed_context(journal.store.view(), operation, system=system, prompt=prompt)
                if context is None:
                    context = context_for(journal.store.view(), operation)
                if context is None:
                    context = self.context_factory(journal.store.view(), role=self.role, system=system,
                                                   prompt=prompt, identity=self.transport.identity)
            except ContextBudgetExceeded as error:
                error.management.update(operation_id=operation, role=self.role, system=system, prompt=prompt)
                raise
        else:
            request = journal.store.read_object(ObjectRef.parse(existing["request_ref"]))
            context = journal.store.read_object(ObjectRef.parse(request["context_ref"]))
        # Reusing a result must preserve the original task prompt and all
        # selected sources; do not rebuild context against a later commit.
        from .context_encoding import prompt_matches
        managed = False
        input_managed = False
        from .context_management import merged_prompt
        for key, ref in journal.store.view().references('context_plans'):
            plan = journal.store.read_object(ref)
            if (plan['cause'] == 'input_capacity' and plan['operation_id'] == operation and plan['system'] == system and plan['prompt'] == prompt
                    and journal.store.view().reference('context_resolutions', key) is not None):
                input_managed = True
                managed = context_query(context) == merged_prompt(journal.store.view(), ref)
        if ':output:' in operation and not input_managed:
            managed = (context_query(context) == context_query(context_for(journal.store.view(), operation))
                       and scientific_prompt(journal.store.view(), {'operation_id': operation}) == prompt)
        if (context["role"] != self.role or context["messages"][0]["content"] != system
                or not (managed or prompt_matches(context, prompt))):
            raise StateStoreError("Research prompt differs from its captured operation context.")
        from .model_budget_state import repair_parameters, repair_audit, affordable_parameters
        parameters = (request['parameters'] if existing is not None else
            repair_parameters(journal.store.view(),self.parameters,role=self.role,
                feedback=feedback or capacity_feedback))
        if existing is None:
            if _proposal_max_tokens is not None:
                parameters = dict(parameters, max_tokens=min(parameters['max_tokens'], _proposal_max_tokens))
            parameters = affordable_parameters(self.transport,context,operation,parameters,
                default_limit=self.parameters['max_tokens'])
        if _proposal_max_tokens is not None:
            self.last_request_max_tokens = parameters['max_tokens']
            if existing is None and capacity_feedback is not None:
                prior = view.get('model_calls', capacity_feedback['call_ids'][-1])
                prior_request = view.read_object(ObjectRef.parse(prior['request_ref']))
                if parameters['max_tokens'] <= prior_request['parameters']['max_tokens']:
                    from .proposal_composition import PartCapacityUnavailable
                    raise PartCapacityUnavailable('No larger Proposal leaf request fits its frozen capacity and remaining budget.')
        capacity_adjustment = repair_audit(view, parameters, role=self.role,
            feedback=capacity_feedback)
        call_id = journal.prepare(operation, context, parameters=parameters,
            parameter_adjustment=capacity_adjustment)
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
            raise ModelOutputError("Research response content is not exact JSON.") from error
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
        self.last_payload = payload
        return payload, dict(receipt), dict(self.last_usage)
