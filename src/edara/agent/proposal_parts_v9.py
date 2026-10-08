"""Complete-input procedures, with reviewed projection only when necessary."""
from copy import deepcopy

from .proposal_parts_v8 import OwnedRunner as PreviousRunner
from .proposal_parts_v5 import encode_inputs
from .proposal_parts_v6 import projected_inputs as previous_inputs
from .proposal_dependency_views import inventory, registry
from .proposal_composition import PartCapacityUnavailable
from .store_v2 import StateStoreError

IMPLEMENTATION = 'proposal-parts/v9'
CONTRACT = 'edara.proposal-part-contract/v7'


def full_binding(authority):
    catalog = inventory(authority['original_inputs'], authority['dependencies'])
    return dict(mode='full', inventory_sha256=catalog['inventory_sha256'],
                sources=registry(catalog))


def projected_inputs(authority):
    selection = authority.get('input_selection')
    if selection is None:
        return previous_inputs(authority)
    if selection != full_binding(authority) or authority.get('dependency_proofs'):
        raise StateStoreError('Complete input differs from its full source inventory.')
    return encode_inputs(authority)


class OwnedRunner(PreviousRunner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT

    def __init__(self, *args, **kwargs):
        self.full_procedures = False
        super().__init__(*args, **kwargs)
        from .research_work_policy import full_input
        if not full_input(self.work_policy):
            raise StateStoreError('Complete input requires its explicitly selected work policy.')

    def encode_request(self, logical):
        if logical['composition']['node_id'].startswith('procedures/'):
            logical['composition'].update(input_mode='full' if self.full_procedures else 'dependency_scoped',
                selection_reason='complete_step_batch_fits' if self.full_procedures else 'complete_single_step_exceeds_capacity')
        if not self.full_procedures or not logical['composition']['node_id'].startswith('procedures/'):
            return super().encode_request(logical)
        logical['composition'].update(role='proposer', purpose='part',
                                      accounting_owner=logical['composition']['node_id'])
        logical['input_selection'] = full_binding(logical)
        self.decorate_authority(logical)
        self.admit_authority(logical)
        encoded = projected_inputs(logical)
        from .skill_contracts import canonical_sha256 as digest
        self.authorities[digest(encoded)] = logical
        return encoded

    def _procedure_request(self, node, work, dependencies, *, capacity_view=None):
        if not self.full_procedures:
            return super()._procedure_request(node, work, dependencies, capacity_view=capacity_view)
        from .proposal_model_ports import _PROPOSER_SYSTEM
        from .proposal_part_contract import describe_authoring
        from .proposal_parts_v5 import scientific_instructions
        authority = dict(original_inputs=deepcopy(self.inputs), dependencies=deepcopy(dependencies),
                         composition=self._metadata(node, dependencies), work=deepcopy(work))
        authority['input_selection'] = full_binding(authority)
        authority['composition'].update(input_mode='full', selection_reason='complete_step_batch_fits')
        from .model_capacity import output_limit
        from .proposal_composition import LIMITS
        authority['composition']['requested_output_tokens'] = output_limit(self.port.model) or LIMITS[0]
        self.decorate_authority(authority)
        contract = describe_authoring('procedures', dependencies=dependencies, work=work)
        output = dict(scientific_instructions=scientific_instructions('procedures', {}),
                      authoring_contract=contract, response_contract=contract)
        return self.port.prepare_call(system=_PROPOSER_SYSTEM, operation='proposal.composition.procedures',
            contract=output, inputs=projected_inputs(authority),
            instruction='Resolve source_objects references as exact complete JSON values. Generate only owned '
                'scientific fields described by the authoring contract. The Harness copies inherited definitions. '
                'For field repair, keep the complete source candidate and apply only allowed replacements; '
                'an empty replacement list is permitted only after explicitly confirming the frozen dependencies. '
                'Do not change original goals, comparison scope, investments or frozen identities. '
                'If a scientific change is necessary, return {scientific_revision_required: reason}.')

    def prepare_procedures(self, manifest, dependencies):
        self.full_procedures = True
        batches = {}
        try:
            for first in range(0, len(manifest['procedure_manifest']), 4):
                node = 'procedures/' + str(first)
                batches[node] = self._plan_batches(node, manifest['procedure_manifest'][first:first + 4], dependencies)
        except PartCapacityUnavailable:
            self.full_procedures = False
            return super().prepare_procedures(manifest, dependencies)
        self.procedure_batches = batches

    def composition(self, payload):
        result = super().composition(payload)
        result['schema_version'] = 'edara.proposal-composition/v6'
        return result
