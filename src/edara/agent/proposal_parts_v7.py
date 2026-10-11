"""Development Proposal work with the same complete scientific inputs and receipts."""
from copy import deepcopy
from .proposal_parts_v6 import OwnedRunner as SourceRunner
from .research_work_policy import for_model, request_progress, admit
from .store_v2 import digest, StateStoreError

IMPLEMENTATION = 'proposal-parts/v7'
CONTRACT = 'edara.proposal-part-contract/v5'


class OwnedRunner(SourceRunner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT
    development = True

    def __init__(self, port, operation, inputs):
        self.work_policy = for_model(port.model)
        if self.work_policy is None:
            raise StateStoreError('Development Proposal requires an explicitly frozen work policy.')
        super().__init__(port, operation, inputs)

    def decorate_authority(self, authority):
        meta = authority['composition']
        meta['work_policy'] = deepcopy(self.work_policy)
        meta['work_progress'] = authority_progress(authority, self.operation)
        return authority

    def admit_authority(self, authority):
        admit(authority['composition']['work_progress'], self.attempts)

    def encode_request(self, logical):
        logical['composition'].update(role='proposer', purpose='part', accounting_owner=logical['composition']['node_id'])
        self.decorate_authority(logical)
        self.admit_authority(logical)
        return super().encode_request(logical)

    def augment_attempt(self, row, logical):
        row = super().augment_attempt(row, logical)
        return dict(row, work_progress=deepcopy(logical['composition']['work_progress']))

    def _aux_request(self, *args, **kwargs):
        request = super()._aux_request(*args, **kwargs)
        authority = request['authority']
        meta = authority['composition']
        port = self.port.dependency_reviewer if kwargs.get('coverage') else self.port
        previous = next((row for row in reversed(self.attempts) if row['node_id'] == meta['node_id']), None)
        from .model_capacity import output_limit
        maximum = output_limit(port.model, previous=previous)
        if maximum is not None:
            meta['capacity_policy'] = 'shared_cost_only/v1'
            meta['requested_output_tokens'] = maximum
            if previous and previous['status'] in {'truncated', 'invalid'}:
                authority['previous_error'] = dict(status=previous['status'], diagnostic=previous['error'],
                    diagnostics=deepcopy(self.history.get(meta['node_id'], [])))
            self.decorate_authority(authority)
        return request

    def _aux_call(self, port, request):
        from .proposal_composition import CompositeOutputExhausted, LIMITS
        request = deepcopy(request)
        while True:
            try:
                return super()._aux_call(port, request)
            except CompositeOutputExhausted:
                authority = request['authority']; old = authority['composition']
                row = self.attempts[-1]
                if row['status'] not in {'invalid', 'truncated'}:
                    raise
                requested = row['requested_max_tokens']
                from .model_capacity import output_limit
                selected = output_limit(port.model, previous=row)
                if selected is not None:
                    requested = selected
                elif row['status'] == 'truncated' and old['role'] == 'proposer':
                    requested = LIMITS[min(LIMITS.index(requested) + 1, len(LIMITS) - 1)]
                authority['composition'] = self._metadata(old['node_id'], authority['dependencies'],
                    purpose=old['purpose'], role=old['role'],
                    attempt=row['attempt'] + 1 if old['role'] == 'scientific_reviewer' else None)
                authority['composition']['requested_output_tokens'] = requested
                if selected is not None:
                    authority['composition']['capacity_policy'] = 'shared_cost_only/v1'
                authority['previous_error'] = dict(status=row['status'], diagnostic=row['error'],
                    diagnostics=deepcopy(self.history.get(old['node_id'], [])))
                authority['error_history'] = deepcopy(self.history.get(old['node_id'], []))
                self.decorate_authority(authority)

    def augment_auxiliary_attempt(self, row, authority):
        return dict(row, work_progress=deepcopy(authority['composition']['work_progress']))

    def draft_context(self, request_inputs):
        return dict(super().draft_context(request_inputs), work_policy=deepcopy(self.work_policy))

    def composition(self, payload):
        result = super().composition(payload)
        result.update(schema_version='edara.proposal-composition/v4', work_policy=deepcopy(self.work_policy))
        return result


def authority_progress(authority, operation):
    """Derive admission independently from frozen authority, never sender counters."""
    meta = authority['composition']
    node = meta['node_id']; purpose = meta.get('purpose', 'part')
    bindings = dict(dependencies=authority['dependencies'])
    if authority.get('input_selection') is not None:
        bindings['input_selection'] = authority['input_selection']
    per_item = None
    if purpose != 'part':
        identities = authority['source_ids']
        if purpose == 'dependency_coverage':
            per_item = {r['source_id']: r for r in authority['candidate_declaration']['bindings']}
            if 'dependency_recheck' in authority:
                from .proposal_dependency_recheck import duties
                identities, per_item = duties(authority)
                if not identities:
                    from .proposal_composition import PartCapacityUnavailable
                    raise PartCapacityUnavailable('development_no_progress: dependency recheck has no changed or unresolved source duty.')
        issues = authority.get('coverage_feedback', {}).get('issues', [])
        action = 'repair_dependency' if issues else purpose
        previous = authority.get('previous_error', {})
        if previous:
            issues = previous.get('diagnostics', [])
            action = ('expand_output/' + str(meta['requested_output_tokens']) if previous['status'] == 'truncated'
                and (meta['role'] == 'proposer' or 'capacity_policy' in meta) else 'compact_output' if previous['status'] == 'truncated' else 'repair_format')
    else:
        work = authority.get('work')
        kind = node.split('/')[0]
        if work:
            identities = []
            per_item = {}
            for row in work:
                key = next((str(row[k]) for k in ('step_id', 'item_id', 'id') if k in row), None)
                if key is None:
                    raise StateStoreError('Development work lacks its stable object identity.')
                identity = kind + '/' + key
                identities.append(identity); per_item[identity] = row
        else:
            identities = [kind]
        previous = authority.get('previous_error', {})
        issues = previous.get('diagnostics', [])
        action = 'repair_fields' if authority.get('field_repair') else 'repair_format' if previous else 'generate'
        if work and meta.get('parent_id') is not None and not previous:
            action = 'generate_split/' + str(len(work))
        if previous.get('status') == 'truncated':
            action = 'expand_output/' + str(meta['requested_output_tokens'])
    if purpose=='part' and authority['original_inputs'].get('scientific_preflight_repair') and action=='generate':
        action='repair_dependency'
        issues=authority['original_inputs']['scientific_preflight_repair']['diagnostics']
    if 'literal_context_repair' in authority:
        from .context_readability_repair import validate
        validate(authority['literal_context_repair'])
        if purpose != 'dependency_coverage':
            raise StateStoreError('Literal review remedy cannot change another work role.')
        if previous.get('status') == 'truncated' and 'capacity_policy' in meta:
            action = 'literal_context/expand_output/' + str(meta['requested_output_tokens'])
        else:
            action = 'literal_context'
    if meta['implementation'] in {'proposal-parts/v10', 'proposal-parts/v11'} and authority.get('previous_error', {}).get('status') == 'truncated':
        action = 'repair_format/truncated'
    return request_progress(lineage=digest(dict(operation=operation, original_inputs=authority['original_inputs'])),
        role=meta.get('role', 'proposer'), purpose=purpose, identities=identities,
        bindings=bindings, per_item=per_item, action=action, obligations=issues, policy=meta.get('work_policy'))
