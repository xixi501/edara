"""Explicit acceptance-only faults; never imported by the Agent runtime."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_budget_state import model_budget_usage
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.artifacts import atomic_write_json
from edara.errors import SearchAPIError


class SourceAccessFailure:
    """Fail exactly the first provider access, with a source-bound receipt."""

    def __init__(self, delegate, store, receipt: Path, declaration_sha256: str):
        self.delegate, self.store = delegate, store
        self.receipt, self.declaration_sha256 = receipt, declaration_sha256

    def search(self, provider, query):
        if self.receipt.exists():
            if json.loads(self.receipt.read_bytes())['state_ref']['run_id'] != self.store.run_id:
                raise StateStoreError('Source fault receipt belongs to another run.')
            return self.delegate.search(provider, query)
        request = {'provider':provider, 'query':query}
        atomic_write_json(self.receipt, dict(schema_version='edara.source-fault-receipt/v1',
            declaration_sha256=self.declaration_sha256, state_ref=self.store.head().as_dict(),
            request=request, request_sha256=hashlib.sha256(canonical_json_bytes(request)).hexdigest(),
            reason_code='provider_unavailable_validation_fault', actual_network_dispatched=False))
        error = SearchAPIError('provider_unavailable_validation_fault')
        error.category = 'provider_unavailable_validation_fault'
        raise error


class ProcessInterruptions:
    """Terminate after an Atom commit and a saved Proposal response, once each."""

    def __init__(self, directory: Path, declaration_sha256: str, *, exit_process=os._exit):
        self.directory, self.declaration_sha256 = directory, declaration_sha256
        self.exit_process = exit_process

    def _interrupt(self, store, name, code, **details):
        path = self.directory / (name + '.json')
        if path.exists():
            if json.loads(path.read_bytes())['state_ref']['run_id'] != store.run_id:
                raise StateStoreError('Interruption receipt belongs to another run.')
            return
        view = store.view()
        atomic_write_json(path, dict(schema_version='edara.process-interruption-receipt/v1',
            declaration_sha256=self.declaration_sha256, boundary=name,
            state_ref=view.state_ref.as_dict(), model_usage=model_budget_usage(view),
            evidence_refs={key:ref.as_dict() for key,ref in view.references('evidence')},
            model_calls={key:ref.as_dict() for key,ref in view.references('model_calls')},
            exit_code=code, **details))
        self.exit_process(code)

    def bind_store(self, store):
        original = store.commit
        def commit(expected_head, batch):
            result = original(expected_head, batch)
            atoms = [update.value.as_dict() for update in batch.updates
                     if update.collection == 'research_artifacts'
                     and update.value.object_schema == 'edara.technical-atom-set/v1']
            if atoms:
                self._interrupt(store, 'atom-committed', 86, atom_refs=atoms)
            return result
        store.commit = commit

    def bind_journal(self, journal):
        original = journal.save_response
        def save_response(identifier, raw, *, usage):
            result = original(identifier, raw, usage=usage)
            call = journal.record(identifier)
            request = journal.store.read_object(ObjectRef.parse(call['request_ref']))
            invocation_id = request['operation_id'].split(':model:', 1)[0]
            prepared = journal.store.view().get('skill_invocations', invocation_id)
            if prepared and prepared['invocation']['capability_id'].startswith('proposal.'):
                self._interrupt(journal.store, 'proposal-response-received', 87,
                    call_id=identifier, response_ref=call['response_ref'],
                    context_ref=request['context_ref'], capability_id=prepared['invocation']['capability_id'])
            return result
        journal.save_response = save_response
