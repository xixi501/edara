"""Registered readable delivery; historical representations remain unchanged."""
from copy import deepcopy

from .proposal_parts_v9 import OwnedRunner as PreviousRunner, full_binding
from .proposal_parts_v5 import encode_inputs, decode_inputs
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest
from .work_successor import PROFILE

IMPLEMENTATION = 'proposal-parts/v10'
CONTRACT = 'edara.proposal-part-contract/v8'


def projected_inputs(authority):
    meta = authority['composition']
    if meta.get('implementation') != IMPLEMENTATION or meta.get('delivery_profile') != PROFILE:
        raise StateStoreError('Readable delivery requires its registered profile.')
    from .research_work_policy import validate_progress
    validate_progress(meta.get('work_progress'))
    if meta['node_id'].startswith('procedures/') and (
            authority.get('input_selection') != full_binding(authority) or authority.get('dependency_proofs')):
        raise StateStoreError('Readable procedures require the complete original source inventory.')
    # Exercise the same escaping, hash and cycle checks before exposing literal values.
    result = decode_inputs(encode_inputs(authority))
    if result != authority:
        raise StateStoreError('Readable projection changed original scientific material.')
    return result


class OwnedRunner(PreviousRunner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT

    def _inherit(self, seed):
        super()._inherit(seed)
        for value in self.pending_repairs.values():
            # A registered new representation authors a complete part; old failed
            # candidates remain diagnostic, never a one-field shortcut to acceptance.
            value.update(field_repair=None, unvalidated_candidate=None, status='invalid')

    def decorate_authority(self, authority):
        super().decorate_authority(authority)
        authority['composition']['delivery_profile'] = PROFILE
        return authority

    def admit_authority(self, authority):
        from .research_work_policy import admit
        old_ids = set(self.inherited_call_ids)
        admit(authority['composition']['work_progress'],
              [row for row in self.attempts if row['call_id'] not in old_ids])

    def encode_request(self, logical):
        meta = logical['composition']
        meta.update(role='proposer', purpose='part', accounting_owner=meta['node_id'])
        if meta['node_id'].startswith('procedures/'):
            meta.update(input_mode='full', selection_reason='registered_complete_readable_material')
            logical['input_selection'] = full_binding(logical)
        self.decorate_authority(logical)
        self.admit_authority(logical)
        encoded = projected_inputs(logical)
        self.authorities[digest(encoded)] = logical
        return encoded

    def _procedure_request(self, node, work, dependencies, *, capacity_view=None):
        from .proposal_model_ports import _PROPOSER_SYSTEM
        from .proposal_part_contract import describe_authoring
        from .proposal_parts_v5 import scientific_instructions
        from .model_capacity import output_limit
        authority = dict(original_inputs=deepcopy(self.inputs), dependencies=deepcopy(dependencies),
            composition=self._metadata(node, dependencies), work=deepcopy(work))
        authority['composition']['requested_output_tokens'] = output_limit(self.port.model) or 32768
        encoded = self.encode_request(authority)
        contract = describe_authoring('procedures', dependencies=dependencies, work=work)
        output = dict(scientific_instructions=scientific_instructions('procedures', {}),
            authoring_contract=contract, response_contract=contract)
        if self.inputs.get('authoring_capabilities') is not None:
            output['available_capabilities'] = deepcopy(self.inputs['authoring_capabilities'])
        return self.port.prepare_call(system=_PROPOSER_SYSTEM, operation='proposal.composition.procedures',
            contract=output, inputs=encoded,
            instruction='Resolve source_objects references as exact complete JSON values. Generate only owned '
                'scientific fields described by the authoring contract. The Harness copies inherited definitions. '
                'For field repair, keep the complete source candidate and apply only allowed replacements; '
                'an empty replacement list is permitted only after explicitly confirming the frozen dependencies. '
                'Do not change original goals, comparison scope, investments or frozen identities. '
                'If a scientific change is necessary, return {scientific_revision_required: reason}.')

    def prepare_procedures(self, manifest, dependencies):
        # Capacity can split the work list, never remove scientific materials.
        for first in range(0, len(manifest['procedure_manifest']), 4):
            node = 'procedures/' + str(first)
            self.procedure_batches[node] = self._plan_batches(node, manifest['procedure_manifest'][first:first + 4], dependencies)

    def composition(self, payload):
        result = super().composition(payload)
        result['schema_version'] = 'edara.proposal-composition/v7'
        return result
