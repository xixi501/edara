"""Reviewed, source-complete dependency packets and bounded step task views."""
from copy import deepcopy
from . import proposal_dependency_views as views
from .proposal_parts_v5 import OwnedRunner as V5Runner, encode_inputs, decode_inputs
from .proposal_parts_v5 import scientific_instructions
from .proposal_part_contract import describe_authoring
from .proposal_composition import MAX_EXTRA, LIMITS, PartCapacityUnavailable
from .skill_contracts import canonical_sha256 as digest
from .store_v2 import StateStoreError
from .output_feedback import ModelOutputError
from edara.errors import ArtifactValidationError

IMPLEMENTATION = 'proposal-parts/v6'
CONTRACT = 'edara.proposal-part-contract/v4'


def materialize_response(node, raw, inputs):
    from .proposal_parts_v5 import materialize_response as old
    if (inputs['composition']['implementation'] == 'proposal-parts/v10'
            and node.split('/')[0] == 'analysis' and isinstance(raw, dict)):
        from .probability_analysis import REGISTRY_ID, validate_authoring_shape
        plan = raw.get('analysis_plan')
        if isinstance(plan, dict) and plan.get('oracle_registry_id') == REGISTRY_ID:
            validate_authoring_shape(plan.get('oracle_parameters'))
    purpose = inputs['composition'].get('purpose', 'part')
    if purpose in {'dependency_declaration', 'dependency_coverage'} and inputs['composition']['implementation'] in {'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
        from .proposal_dependency_format import normalize
        return deepcopy(raw), normalize(raw, inputs)
    if purpose == 'dependency_declaration':
        inv = views.inventory(inputs['original_inputs'], inputs['dependencies'])
        return deepcopy(raw), views.validate_declaration(raw, inv, inputs['source_ids'])
    if purpose == 'dependency_coverage':
        return deepcopy(raw), views.validate_coverage(raw, inputs['source_ids'])
    return old(node, raw, inputs)


def projected_inputs(authority):
    """Send a proven projection; retain the exact authority separately in the draft."""
    if authority['composition']['implementation'] == 'proposal-parts/v11':
        from .proposal_parts_v11 import projected_inputs as rubric_inputs
        return rubric_inputs(authority)
    if authority['composition']['implementation'] == 'proposal-parts/v10':
        from .proposal_parts_v10 import projected_inputs as readable_inputs
        return readable_inputs(authority)
    if authority.get('input_selection') is not None:
        if authority['composition']['implementation'] != 'proposal-parts/v9':
            raise StateStoreError('Full input requires its versioned production contract.')
        from .proposal_parts_v9 import projected_inputs as full_inputs
        return full_inputs(authority)
    result = deepcopy(authority)
    purpose = result['composition'].get('purpose', 'part')
    if purpose in {'dependency_declaration', 'dependency_coverage'}:
        inv = views.inventory(result['original_inputs'], result['dependencies'])
        packet = views.source_packet(inv, result['original_inputs'], result['dependencies'], result['source_ids'])
        packet['composition'] = result['composition']
        if 'candidate_declaration' in result:
            packet['candidate_declaration'] = result['candidate_declaration']
        if 'dependency_recheck' in result:
            packet['dependency_recheck'] = deepcopy(result['dependency_recheck'])
        if 'coverage_feedback' in result:
            packet['coverage_feedback'] = result['coverage_feedback']
        if result['composition']['implementation'] in {'proposal-parts/v7', 'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
            for key in ('previous_error', 'error_history', 'literal_context_repair'):
                if key in result:
                    packet[key] = deepcopy(result[key])
        result = packet
    elif result['composition']['node_id'].startswith('procedures/'):
        inv = views.inventory(result['original_inputs'], result['dependencies'])
        task = views.task_view(inv, result['dependency_proofs'], [r['step_id'] for r in result['work']])
        result['task_view'] = task
        result['dependencies'] = deepcopy(inv['global_dependencies'])
        result.pop('dependency_proofs')
    return encode_inputs(result)


class OwnedRunner(V5Runner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT

    def __init__(self, port, operation, inputs):
        self.authorities = {}
        self.dependency_proofs = []
        self.auxiliary_cache = {}
        self.coverage_ordinal = 0
        self.procedure_batches = {}
        super().__init__(port, operation, inputs)

    def decorate_authority(self, authority):
        return authority

    def admit_authority(self, authority):
        return None

    def augment_auxiliary_attempt(self, row, authority):
        return row

    def inherit_auxiliary(self, entry):
        row = entry['row']
        if row.get('purpose', 'part') == 'part':
            return False
        self.auxiliary_cache[row['node_id']] = deepcopy(entry)
        return True

    def encode_request(self, logical):
        logical = deepcopy(logical)
        logical['composition'].update(role='proposer', purpose='part', accounting_owner=logical['composition']['node_id'])
        if logical['composition']['node_id'].startswith('procedures/'):
            logical['dependency_proofs'] = deepcopy(self.dependency_proofs)
        encoded = projected_inputs(logical)
        self.authorities[digest(encoded)] = logical
        return encoded

    def augment_attempt(self, row, logical):
        return dict(row, role='proposer', purpose='part', accounting_owner=row['node_id'])

    def draft_context(self, request_inputs):
        authority = self.authorities[digest(request_inputs)]
        meta = authority['composition']
        return dict(role=meta['role'], purpose=meta['purpose'], accounting_owner=meta['accounting_owner'],
            authority_inputs=deepcopy(authority))

    def composition(self, payload):
        result = super().composition(payload)
        result['schema_version'] = 'edara.proposal-composition/v3'
        return result

    def _metadata(self, node, dependencies, *, purpose='part', role='proposer', attempt=None):
        owner = 'execution' if purpose != 'part' else node
        return dict(implementation=self.implementation, root_sha256=self.root, node_id=node,
            attempt=attempt if attempt is not None else self.counts.get(owner, 0) + 1,
            parent_id=None, dependencies_sha256=digest(dependencies), compound_ordinal=len(self.attempts),
            model_ordinal=self.model_ordinal if role == 'proposer' else self.coverage_ordinal,
            feedback_version='owned-field-repair/v1', repair_seed_sha256=digest(self.seed) if self.seed else None,
            role=role, purpose=purpose, accounting_owner=owner)

    def _request(self, port, *, system, operation, contract, authority, instruction):
        prepare = getattr(port, 'prepare_call', None)
        if not callable(prepare):
            raise StateStoreError('Proposal v6 requires its shared exact request builder.')
        return prepare(system=system, operation=operation, contract=contract,
            inputs=projected_inputs(authority), instruction=instruction)

    def _fits(self, port, **kwargs):
        request = self._request(port, **kwargs)
        check = getattr(port.model, 'context_fits', None)
        if not callable(check):
            raise StateStoreError('Proposal v6 requires a bound pure capacity probe.')
        return check(**request)

    def _aux_request(self, dependencies, ids, *, coverage=False, declaration=None, feedback=None, packet_index=0):
        from .proposal_model_ports import _PROPOSER_SYSTEM, _REVIEWER_SYSTEM
        purpose = 'dependency_coverage' if coverage else 'dependency_declaration'
        role = 'scientific_reviewer' if coverage else 'proposer'
        node = 'execution_dependencies/' + str(packet_index) + ('/review' if coverage else '')
        authority = dict(original_inputs=deepcopy(self.inputs), dependencies=deepcopy(dependencies),
            source_ids=list(ids), composition=self._metadata(node, dependencies, purpose=purpose, role=role,
                attempt=(self.auxiliary_cache.get(node, {}).get('row', {}).get('attempt', 0) + 1)
                    if coverage else self.counts.get('execution', 0) + 1))
        if coverage:
            authority['candidate_declaration'] = deepcopy(declaration)
        if feedback is not None:
            authority['coverage_feedback'] = deepcopy(feedback)
        authority = self.decorate_authority(authority)
        return dict(system=_REVIEWER_SYSTEM if coverage else _PROPOSER_SYSTEM,
            operation='proposal.composition.' + purpose,
            contract=views.coverage_contract(ids) if coverage else views.declaration_contract(ids), authority=authority,
            instruction='Resolve every source reference exactly. Full frozen step responsibilities and global constraints '
                'are supplied. Inspect complete source values, not only identifiers. Never change science or infer missing '
                'sources from names. Uncertain cross-source relevance must remain global or be a blocking finding.')

    def _aux_call(self, port, request):
        from .research_memory import ContextBudgetExceeded
        authority = request['authority']
        meta = authority['composition']
        coverage = meta['role'] == 'scientific_reviewer'
        if not self.development and (self.extra >= MAX_EXTRA or meta['attempt'] > 3
                or not coverage and self.counts.get('execution', 0) >= 3):
            raise PartCapacityUnavailable('Dependency work exhausted its inherited execution or compound allowance.')
        if not self._fits(port, **request):
            raise PartCapacityUnavailable('Complete dependency packet exceeds its frozen role input allowance.')
        self.admit_authority(authority)
        encoded = projected_inputs(authority)
        self.authorities[digest(encoded)] = deepcopy(authority)
        limit = meta.get('requested_output_tokens', LIMITS[0]) if self.development else LIMITS[0]
        payload = raw = authored = None
        issues = []
        status, error = 'completed', None
        received = False
        try:
            kwargs = {k: v for k, v in request.items() if k != 'authority'}
            raw, receipt, usage = port._call(**kwargs, inputs=encoded,
                max_tokens=limit)
            received = True
            authored, payload = materialize_response(meta['node_id'], raw, authority)
        except ContextBudgetExceeded as exc:
            if exc.management.get('cause') != 'output_truncated':
                raise
            status, error = 'truncated', 'provider_output_truncated'
            receipt, usage = port.model.last_receipt, port.model.last_usage
        except (ModelOutputError, ArtifactValidationError) as exc:
            if isinstance(exc, StateStoreError) and not received:
                raise
            status, error = 'invalid', str(exc)
            receipt, usage = port.model.last_receipt, port.model.last_usage
            issues = [dict(path='/', code='dependency_contract', message=error, owner='execution', kind='structural')]
        if not isinstance(receipt, dict) or not isinstance(usage, dict):
            raise StateStoreError('Dependency work lacks its actual provider delivery.')
        self.receipts.append(dict(receipt)); self.usages.append(dict(usage))
        self.extra += 1
        if not coverage:
            self.counts['execution'] = meta['attempt']
            self.model_ordinal += 1
        else:
            self.coverage_ordinal += 1
        calls = getattr(port.model, 'call_ids', ())
        row = dict(ordinal=len(self.attempts), model_ordinal=meta['model_ordinal'], node_id=meta['node_id'],
            attempt=meta['attempt'], parent_id=None, dependencies_sha256=meta['dependencies_sha256'],
            requested_max_tokens=limit, actual_max_tokens=getattr(port.model, 'last_request_max_tokens', limit),
            call_id=calls[-1] if calls else receipt['call_id'], receipt_sha256=digest(receipt),
            payload_sha256=None if payload is None else digest(payload), status=status, error=error, extra=True,
            role=meta['role'], purpose=meta['purpose'], accounting_owner='execution')
        row = self.augment_auxiliary_attempt(row, authority)
        self.attempts.append(row)
        self.history[meta['node_id']] = [*(authority.get('error_history', []) if self.development else []),
            *(dict(i, call_id=row['call_id']) for i in issues)]
        # Draft storage is on the actual role adapter, never a fabricated proposer receipt.
        original = self.port
        try:
            self.port = port
            draft = self._save_owned(meta['node_id'], authority['dependencies'], None, raw, authored, payload,
                'validated' if status == 'completed' else 'unvalidated', issues, row, receipt, encoded)
        finally:
            self.port = original
        self.auxiliary_cache[meta['node_id']] = dict(row=deepcopy(row), candidate=deepcopy(payload),
            authority_inputs=deepcopy(authority), reusable=status == 'completed', draft_ref=dict(sha256=draft))
        if status != 'completed':
            self.fail('Dependency request was invalid or truncated; its inherited allowance remains spent.')
        return payload, draft

    def plan_dependency_packets(self, dependencies):
        reviewer = getattr(self.port, 'dependency_reviewer', None)
        if reviewer is None:
            raise StateStoreError('Proposal v6 requires the independently bound dependency Reviewer.')
        inv = views.inventory(self.inputs, dependencies)
        ids = [r['source_id'] for r in inv['sources']]
        packets, current = [], []
        if self.development:
            inherited = sorted((int(node.split('/')[1]), entry) for node,entry in self.auxiliary_cache.items()
                if not node.endswith('/review'))
            for index, entry in inherited:
                authority = entry.get('authority_inputs')
                if index != len(packets) or authority is None or authority['dependencies'] != dependencies:
                    raise StateStoreError('Inherited source work changed its authority or ordering.')
                packets.append(list(authority['source_ids']))
            consumed = [key for packet in packets for key in packet]
            if consumed != ids[:len(consumed)]:
                raise StateStoreError('Inherited source packets are not the original complete prefix.')
            ids_to_send = ids[len(consumed):]
        else:
            ids_to_send = ids
        def packet_fits(selected, index):
            proposed = self._aux_request(dependencies, selected, packet_index=index)
            if not self._fits(self.port, **proposed):
                return False
            largest = dict(bindings=[dict(source_id=source_id, scope='steps',
                step_ids=[step['step_id'] for step in inv['steps']], requires=list(ids)) for source_id in selected])
            reviewed = self._aux_request(dependencies, selected, coverage=True, declaration=largest, packet_index=index)
            return self._fits(reviewer, **reviewed)
        for key in ids_to_send:
            candidate = current + [key]
            if packet_fits(candidate, len(packets)):
                current = candidate
                continue
            if not current:
                raise PartCapacityUnavailable('An indivisible dependency source exceeds the input allowance.')
            packets.append(current); current = [key]
            if not packet_fits(current, len(packets)):
                raise PartCapacityUnavailable('An indivisible dependency source exceeds the input allowance.')
        if current:
            packets.append(current)
        return inv, packets

    def dependency_proof(self, **fields):
        return fields

    def prepare_procedures(self, manifest, dependencies):
        reviewer = self.port.dependency_reviewer
        inv = views.inventory(self.inputs, dependencies)
        known = {}
        if self.implementation in {'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
            for node,review in self.auxiliary_cache.items():
                if (not node.endswith('/review') or not review['reusable'] or review['candidate']['issues']):
                    continue
                declaration = self.auxiliary_cache.get(node.removesuffix('/review'))
                if (declaration and declaration['reusable'] and
                        review['authority_inputs']['candidate_declaration'] == declaration['candidate']):
                    if review['authority_inputs']['dependencies'] != dependencies:
                        raise StateStoreError('Known coverage has different source dependencies.')
                    views.validate_declaration(declaration['candidate'], inv, review['authority_inputs']['source_ids'])
                    known.update({row['source_id']:row for row in declaration['candidate']['bindings']})
        # Known-impossible single-step global/intrinsic views stop before any
        # dependency generation. These bounds confer no scientific read set.
        for index, step in enumerate(manifest['procedure_manifest']):
            if not self._procedure_fits('procedures/' + str(index), [step], dependencies,
                    capacity_view=views.task_view_capacity_bound(inv, [step['step_id']], known_bindings=known)):
                raise PartCapacityUnavailable('A proven mandatory single-step task view exceeds its input allowance.' if known else 'A global and intrinsic single-step task view exceeds its input allowance.')
        inv, packets = self.plan_dependency_packets(dependencies)
        generations = reviews = 0
        for index in range(len(packets)):
            node = 'execution_dependencies/' + str(index)
            declaration = self.auxiliary_cache.get(node)
            review = self.auxiliary_cache.get(node + '/review')
            rejected = bool(review and review['reusable'] and review['candidate']['issues'])
            generate = declaration is None or not declaration['reusable'] or rejected
            inspect = generate or review is None or not review['reusable']
            if not self.development and inspect and review is not None and review['row']['attempt'] >= 3:
                raise PartCapacityUnavailable('Dependency coverage exhausted its inherited three-call allowance.')
            generations += int(generate); reviews += int(inspect)
        if not self.development and (self.counts.get('execution', 0) + generations > 3 or self.extra + generations + reviews > MAX_EXTRA):
            raise PartCapacityUnavailable('Complete dependency packets exceed the inherited execution generation allowance.')
        proofs = []
        for index, packet in enumerate(packets):
            node = 'execution_dependencies/' + str(index)
            inherited = self.auxiliary_cache.get(node)
            if inherited is not None and inherited['reusable']:
                authority = inherited.get('authority_inputs')
                if authority is None or authority['source_ids'] != packet or authority['dependencies'] != dependencies:
                    raise StateStoreError('Inherited dependency packet binding differs.')
                declaration, declared_ref = inherited['candidate'], inherited['draft_ref']['sha256']
            else:
                declaration, declared_ref = self._aux_call(self.port, self._aux_request(dependencies, packet, packet_index=index))
            views.validate_declaration(declaration, inv, packet)
            review = self.auxiliary_cache.get(node + '/review')
            # A newer saved declaration needs a new independent review after repair.
            # Keep the old review as the source of unresolved duties, never as its proof.
            stale_review = bool(self.implementation in {'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'} and review
                and review.get('authority_inputs', {}).get('candidate_declaration') != declaration)
            if review is not None and review['reusable'] and not stale_review:
                authority = review.get('authority_inputs')
                if authority is None or authority.get('candidate_declaration') != declaration:
                    raise StateStoreError('Inherited dependency review binds another declaration.')
                coverage, reviewed_ref = review['candidate'], review['draft_ref']['sha256']
            else:
                coverage, reviewed_ref = self._aux_call(reviewer, self._aux_request(dependencies, packet,
                    coverage=True, declaration=declaration, packet_index=index))
            while coverage['issues']:
                remaining_packets = len(packets) - index - 1
                if not self.development and (self.counts.get('execution', 0) + 1 + remaining_packets > 3 or self.extra + 2 + 2 * remaining_packets > MAX_EXTRA):
                    raise PartCapacityUnavailable('Dependency coverage rejected the declaration; inherited repair allowance is exhausted.')
                declaration, declared_ref = self._aux_call(self.port, self._aux_request(dependencies, packet,
                    feedback=coverage, packet_index=index))
                coverage, reviewed_ref = self._aux_call(reviewer, self._aux_request(dependencies, packet,
                    coverage=True, declaration=declaration, packet_index=index))
            proofs.append(self.dependency_proof(inventory_sha256=inv['inventory_sha256'], source_ids=packet,
                declaration=declaration, coverage=coverage, declaration_draft_sha256=declared_ref,
                coverage_draft_sha256=reviewed_ref))
        views.reviewed_bindings(inv, proofs)
        self.dependency_proofs = proofs
        for first in range(0, len(manifest['procedure_manifest']), 4):
            node = 'procedures/' + str(first)
            work = manifest['procedure_manifest'][first:first + 4]
            self.procedure_batches[node] = self._plan_batches(node, work, dependencies)

    def _procedure_request(self, node, work, dependencies, *, capacity_view=None):
        from .proposal_model_ports import _PROPOSER_SYSTEM
        authority = dict(original_inputs=deepcopy(self.inputs), dependencies=deepcopy(dependencies),
            composition=self._metadata(node, dependencies), work=deepcopy(work), dependency_proofs=deepcopy(self.dependency_proofs))
        authority = self.decorate_authority(authority)
        contract = describe_authoring('procedures', dependencies=dependencies, work=work)
        output = dict(scientific_instructions=scientific_instructions('procedures', {}),
            authoring_contract=contract, response_contract=contract)
        if capacity_view is None:
            encoded = projected_inputs(authority)
        else:
            authority.pop('dependency_proofs')
            authority['dependencies'] = deepcopy(capacity_view['global_dependencies'])
            authority['task_view'] = deepcopy(capacity_view)
            encoded = encode_inputs(authority)
        return self.port.prepare_call(system=_PROPOSER_SYSTEM, operation='proposal.composition.procedures',
            contract=output, inputs=encoded,
            instruction='Resolve source_objects references as exact complete JSON values. Generate only owned '
                'scientific fields described by the authoring contract. The Harness copies inherited definitions. '
                'For field repair, keep the complete source candidate and apply only allowed replacements; '
                'an empty replacement list is permitted only after explicitly confirming the frozen dependencies. '
                'Do not change original goals, comparison scope, investments or frozen identities. '
                'If a scientific change is necessary, return {scientific_revision_required: reason}.')

    def _procedure_fits(self, node, work, dependencies, *, capacity_view=None):
        request = self._procedure_request(node, work, dependencies, capacity_view=capacity_view)
        return self.port.model.context_fits(**request)

    def _plan_batches(self, node, work, dependencies):
        if self._procedure_fits(node, work, dependencies):
            return [(node, work)]
        if len(work) == 1:
            raise PartCapacityUnavailable('A reviewed complete single-step task view exceeds its input allowance.')
        middle = len(work) // 2
        return self._plan_batches(node + '/0', work[:middle], dependencies) + self._plan_batches(node + '/1', work[middle:], dependencies)

    def batches(self, node, field, work, dependencies, validator, *, parent=None):
        if field != 'procedures' or node not in self.procedure_batches:
            return super().batches(node, field, work, dependencies, validator, parent=parent)
        planned = self.procedure_batches.pop(node)
        result = []
        for leaf, selected in planned:
            result.extend(super().batches(leaf, field, selected, dependencies, validator,
                parent=parent if leaf == node else node))
        return result


def validate_composition_v6(value):
    readable = isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-composition/v7'
    full = readable or isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-composition/v6'
    normalized = full or isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-composition/v5'
    development = normalized or isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-composition/v4'
    fields = {'schema_version', 'implementation', 'operation', 'inputs_sha256', 'attempts',
        'recovery_call_ids', 'extra_attempts', 'payload_sha256', 'inherited_call_ids', 'repair_seed_sha256'}
    if development:
        from .research_work_policy import validate, validate_progress, admit
        fields.add('work_policy')
        validate(value['work_policy'])
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != ('edara.proposal-composition/v7' if readable else 'edara.proposal-composition/v6' if full else 'edara.proposal-composition/v5' if normalized else 'edara.proposal-composition/v4' if development else 'edara.proposal-composition/v3')
            or value['implementation'] != ('proposal-parts/v10' if readable else 'proposal-parts/v9' if full else 'proposal-parts/v8' if normalized else 'proposal-parts/v7' if development else IMPLEMENTATION) or value['operation'] not in {'design_experiment', 'revise_linked_design'}
            or not isinstance(value['attempts'], list) or not value['attempts']):
        raise ArtifactValidationError('Proposal v6 composition fields differ.')
    inherited = value['inherited_call_ids']
    if not isinstance(inherited, list) or len(set(inherited)) != len(inherited):
        raise ArtifactValidationError('Proposal v6 inherited calls differ.')
    seed = value['repair_seed_sha256']
    if bool(inherited) != (isinstance(seed, str) and len(seed) == 64) or not inherited and seed is not None:
        raise ArtifactValidationError('Proposal v6 inherited provenance differs.')
    for key in ('inputs_sha256', 'payload_sha256'):
        if not isinstance(value[key], str) or len(value[key]) != 64:
            raise ArtifactValidationError('Proposal v6 composition hash differs.')
    counters, coverage_counts, ordinals, seen, recovery, extra = {}, {}, {}, set(), [], 0
    for ordinal, row in enumerate(value['attempts']):
        row_fields = {'ordinal', 'node_id', 'attempt', 'parent_id', 'dependencies_sha256',
            'requested_max_tokens', 'actual_max_tokens', 'call_id', 'receipt_sha256',
            'payload_sha256', 'status', 'error', 'extra'}
        if development and isinstance(row, dict) and 'work_progress' in row:
            row_fields.add('work_progress')
            validate_progress(row['work_progress'])
            prior = value['attempts'][:ordinal]
            if readable and ordinal >= len(inherited):
                prior = [old for old in prior if old['call_id'] not in inherited]
            admit(row['work_progress'], prior)
        elif development and ordinal >= len(inherited):
            raise ArtifactValidationError('Development Proposal lacks work progress provenance.')
        if isinstance(row, dict) and 'model_ordinal' in row:
            row_fields.add('model_ordinal')
        if isinstance(row, dict) and 'role' in row:
            row_fields.update({'role', 'purpose', 'accounting_owner'})
        if (not isinstance(row, dict) or set(row) != row_fields
                or type(row['attempt']) is not int or type(row['extra']) is not bool
                or (not development and row['requested_max_tokens'] not in LIMITS)
                or type(row['requested_max_tokens']) is not int or row['requested_max_tokens'] <= 0
                or type(row['actual_max_tokens']) is not int
                or not 0 < row['actual_max_tokens'] <= row['requested_max_tokens']
                or not isinstance(row['call_id'], str)
                or ordinal >= len(inherited) and 'role' not in row):
            raise ArtifactValidationError('Proposal v6 attempt fields differ.')
        role = row.get('role', 'proposer'); purpose = row.get('purpose', 'part')
        owner = row.get('accounting_owner', row['node_id'])
        if (row['ordinal'] != ordinal or row['call_id'] in seen or role not in {'proposer', 'scientific_reviewer'}
                or purpose not in {'part', 'dependency_declaration', 'dependency_coverage'}
                or row['status'] not in {'completed', 'invalid', 'truncated'} or row['attempt'] < 1
                or not development and row['attempt'] > 3):
            raise ArtifactValidationError('Proposal v6 attempt identity differs.')
        if ordinal < len(inherited):
            if row['call_id'] != inherited[ordinal]:
                raise ArtifactValidationError('Proposal inherited call order differs.')
        else:
            if row.get('model_ordinal') != ordinals.get(role, 0):
                raise ArtifactValidationError('Proposal v6 role ordinal differs.')
            ordinals[role] = ordinals.get(role, 0) + 1
        if role == 'proposer':
            if row['attempt'] != counters.get(owner, 0) + 1:
                raise ArtifactValidationError('Proposal v6 resets an inherited generation owner.')
            counters[owner] = row['attempt']
        if purpose == 'dependency_coverage':
            if row['attempt'] != coverage_counts.get(row['node_id'], 0) + 1:
                raise ArtifactValidationError('Proposal v6 resets a coverage attempt counter.')
            coverage_counts[row['node_id']] = row['attempt']
        expected_role = 'scientific_reviewer' if purpose == 'dependency_coverage' else 'proposer'
        if role != expected_role or purpose == 'part' and owner != row['node_id']:
            raise ArtifactValidationError('Proposal v6 role and accounting owner differ.')
        if row['extra'] != (purpose != 'part' or row['attempt'] > 1 or row['parent_id'] is not None):
            raise ArtifactValidationError('Proposal v6 compound attempt accounting differs.')
        if purpose != 'part' and (owner != 'execution' or not row['extra']):
            raise ArtifactValidationError('Dependency work must spend the original compound allowance.')
        if purpose == 'dependency_coverage' and role != 'scientific_reviewer':
            raise ArtifactValidationError('Dependency coverage must use the independent Reviewer.')
        seen.add(row['call_id']); extra += int(row['extra'])
        if row['status'] != 'completed':
            recovery.append(row['call_id'])
    if extra != value['extra_attempts'] or (not development and extra > MAX_EXTRA) or recovery != value['recovery_call_ids']:
        raise ArtifactValidationError('Proposal v6 recovery accounting differs.')
    return value
