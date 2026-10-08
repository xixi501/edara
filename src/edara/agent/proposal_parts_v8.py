"""Development dependency envelopes with explicit source-bound structural reuse."""
from copy import deepcopy
from .proposal_parts_v7 import OwnedRunner as ProgressRunner
from . import proposal_dependency_format as formats

IMPLEMENTATION = 'proposal-parts/v8'
CONTRACT = 'edara.proposal-part-contract/v6'


class OwnedRunner(ProgressRunner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT

    def inherit_auxiliary(self, entry):
        if not super().inherit_auxiliary(entry):
            return False
        normalization = formats.for_entry(self.seed, entry)
        if normalization is not None:
            # The preserved attempt row remains invalid and still costs a call.
            # Only this explicit successor interpretation becomes reusable.
            cached = self.auxiliary_cache[entry['row']['node_id']]
            cached.update(candidate=deepcopy(normalization['candidate']), reusable=True,
                normalization=deepcopy(normalization))
        return True

    def _aux_request(self, *args, **kwargs):
        request = super()._aux_request(*args, **kwargs)
        authority = request['authority']
        previous = self.auxiliary_cache.get(authority['composition']['node_id'])
        if kwargs.get('coverage') and previous and not previous['reusable'] and self.seed:
            previous = next((entry for entry in reversed(self.seed['entries'])
                if entry['row']['node_id'] == authority['composition']['node_id'] and entry['reusable']), None)
        # Replay follows the versioned envelope actually sent in that old call.
        enabled = getattr(self.port.dependency_reviewer.model, 'dependency_recheck_enabled', lambda: True)
        if kwargs.get('coverage') and previous and previous['reusable'] and enabled():
            from .proposal_dependency_recheck import build
            authority['dependency_recheck'] = build(previous)
            self.decorate_authority(authority)
            request['instruction'] += (' Prior independent findings and the complete earlier declaration are supplied. '
                'Verify the correction against original sources and recheck cross-source effects throughout the packet. '
                'Retain unresolved findings; unchanged neighbors are not evidence that a correction failed.')
        if kwargs.get('coverage') and self.seed:
            failed = next((entry for entry in reversed(self.seed['entries'])
                if entry['row']['node_id'] == authority['composition']['node_id']),None)
            repair = getattr(self.port.dependency_reviewer.model,'literal_context_repair',lambda entry:None)
            remedy = None if failed is None else repair(failed)
            if remedy is not None:
                authority['literal_context_repair'] = remedy
                self.decorate_authority(authority)
        contract = request['contract']
        contract.pop('schema_version')
        contract['exact_fields'] = ['checked_ids', 'issues'] if kwargs.get('coverage') else ['bindings']
        request['instruction'] += ' Return only the exact response fields. Contract metadata is not an output field.'
        return request

    def dependency_proof(self, **kwargs):
        proof = super().dependency_proof(**kwargs)
        for field in ('declaration', 'coverage'):
            ref = proof[field + '_draft_sha256']
            normalized = [entry['normalization'] for entry in self.auxiliary_cache.values()
                if entry.get('normalization') and entry['draft_ref']['sha256'] == ref]
            if normalized:
                proof[field + '_normalization'] = deepcopy(normalized[0])
        return proof

    def composition(self, payload):
        result = super().composition(payload)
        result['schema_version'] = 'edara.proposal-composition/v5'
        return result
