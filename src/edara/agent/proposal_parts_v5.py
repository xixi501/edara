"""Authoring-only Proposal parts and provenance-bound field repairs (v5)."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256 as digest
from .store_v2 import StateStoreError
from .proposal_composition import (_DraftRunner, LIMITS, MAX_EXTRA, PartCapacityUnavailable,
    CompositeScientificRevisionRequired)
from .proposal_part_contract import (VERSION_V3, describe_authoring, materialize_part,
    authoring_projection, field_repair_plan, apply_field_replacements, PartContractError)
from .output_feedback import ModelOutputError

IMPLEMENTATION = 'proposal-parts/v5'
VIEW_SCHEMA = 'edara.proposal-part-input-view/v1'
FEEDBACK_VERSION = 'owned-field-repair/v1'


def encode_inputs(logical):
    """Reference identical scientific objects once; retain all original content."""
    counts, objects = Counter(), {}
    def count(value):
        if isinstance(value, (dict, list)):
            key = digest(value)
            if len(str(value)) >= 256:
                counts[key] += 1
                objects[key] = value
            for child in (value.values() if isinstance(value, dict) else value):
                count(child)
    count(logical)
    selected = {key for key, count in counts.items() if count > 1}
    def encode(value, *, defining=None):
        if isinstance(value, (dict, list)) and digest(value) in selected and digest(value) != defining:
            return {'source_object_sha256': digest(value)}
        if isinstance(value, dict):
            if set(value) in ({'source_object_sha256'}, {'literal_source_object'}):
                return {'literal_source_object': [[key, encode(child)] for key, child in value.items()]}
            return {key: encode(child) for key, child in value.items()}
        if isinstance(value, list):
            return [encode(child) for child in value]
        return value
    return dict(composition=deepcopy(logical['composition']), view_schema=VIEW_SCHEMA,
        source_objects={key: encode(objects[key], defining=key) for key in sorted(selected)},
        body=encode({key: value for key, value in logical.items() if key != 'composition'}))


def decode_inputs(value):
    if not isinstance(value, dict) or value.get('view_schema') != VIEW_SCHEMA:
        return value
    if set(value) != {'composition', 'view_schema', 'source_objects', 'body'}:
        raise StateStoreError('Proposal input view fields differ.')
    objects = value['source_objects']
    if not isinstance(objects, dict):
        raise StateStoreError('Proposal source object table is invalid.')
    def expand(node, active=()):
        if isinstance(node, dict) and set(node) == {'literal_source_object'}:
            pairs = node['literal_source_object']
            if (not isinstance(pairs, list) or any(not isinstance(row, list) or len(row) != 2
                    or not isinstance(row[0], str) for row in pairs)
                    or len({row[0] for row in pairs}) != len(pairs)):
                raise StateStoreError('Literal Proposal source object is invalid.')
            return {key: expand(child, active) for key, child in pairs}
        if isinstance(node, dict) and set(node) == {'source_object_sha256'}:
            key = node['source_object_sha256']
            if key not in objects or key in active:
                raise StateStoreError('Proposal source object reference is missing or cyclic.')
            result = expand(objects[key], (*active, key))
            if digest(result) != key:
                raise StateStoreError('Proposal source object identity differs.')
            return result
        if isinstance(node, dict):
            return {key: expand(child, active) for key, child in node.items()}
        if isinstance(node, list):
            return [expand(child, active) for child in node]
        return node
    logical = dict(expand(value['body']), composition=deepcopy(value['composition']))
    if encode_inputs(logical) != value:
        raise StateStoreError('Proposal input view is not the canonical complete source view.')
    return logical


def scientific_instructions(kind, contract):
    """Keep scientific duties while removing obsolete echo requirements."""
    instructions = deepcopy(contract)
    if kind == 'analysis':
        # The legacy explanatory text is shared; its response-shape prefix is
        # superseded by the authoring schema, never shown as a second schema.
        instructions['analysis_plan'] = ('Use the frozen analysis unit and metric definitions. '
            + 'Define the scientific question, '
            + contract['analysis_plan'].split('Define the scientific question, ', 1)[1])
        instructions['measurements'] = ('One owned measurement row per frozen metric in order. '
            'Keep the metric reference; define inputs, aggregation and interpretation consistently '
            'with the frozen definition. The Harness adds that definition.')
    elif kind == 'protocol':
        instructions['protocol'] = contract['protocol'].replace(
            'Exactly {schema_version,protocol,', 'Exactly {protocol,').replace(
            'schema_version=edara.subject-api-experiment/v2. ', '')
        instructions['protocol'] += (' Synchronous rounds see only the previous round; sequential '
            'rounds update history in listed agent order. Ground truth is analysis-only and '
            'must never be included in Subject prompts.')
    elif kind == 'procedures':
        instructions['procedures'] = ('Cover every supplied step_id once in its frozen order. '
            'Generate only inputs, procedure and parameters alongside that identity. The Harness '
            'copies operation, depends_on and outputs; preserve their meaning and the step instruction.')
    return instructions


def materialize_response(kind, raw, inputs):
    if inputs['composition']['implementation'] == 'proposal-parts/v11':
        from .proposal_parts_v11 import materialize_response as rubric_response
        return rubric_response(kind, raw, inputs)
    if isinstance(raw, dict) and set(raw) == {'scientific_revision_required'}:
        reason = raw['scientific_revision_required']
        if not isinstance(reason, str) or not reason.strip():
            raise PartContractError([dict(path='/', code='invalid_scientific_revision_request',
                message='Scientific revision requires a nonempty reason string.',
                owner=kind.split('/')[0], kind='structural')])
        raise PartContractError([dict(path='/', code='scientific_revision_required',
            message=reason, owner=None, kind='scientific_revision')])
    repair = inputs.get('field_repair')
    authored = apply_field_replacements(kind, raw, repair) if repair is not None else deepcopy(raw)
    if (inputs['composition']['implementation'] == 'proposal-parts/v10'
            and kind.split('/')[0] == 'analysis' and isinstance(authored, dict)):
        from .probability_analysis import REGISTRY_ID, validate_authoring_shape
        plan = authored.get('analysis_plan')
        if isinstance(plan, dict) and plan.get('oracle_registry_id') == REGISTRY_ID:
            validate_authoring_shape(plan.get('oracle_parameters'))
    payload = materialize_part(kind, authored, inputs['dependencies'], work=inputs.get('work'))
    return authored, payload


class OwnedRunner(_DraftRunner):
    development = False
    implementation_version = IMPLEMENTATION
    authoring_version = VERSION_V3

    def encode_request(self, logical):
        return encode_inputs(logical)

    def augment_attempt(self, row, logical):
        return row

    def draft_context(self, request_inputs):
        return {}

    def inherit_auxiliary(self, entry):
        return False

    def __init__(self, port, operation, inputs):
        super().__init__(port, operation, inputs)
        self.implementation, self.contract_version = self.implementation_version, self.authoring_version
        self.root = digest(dict(implementation=self.implementation, operation=operation, inputs=inputs))
        hook = getattr(port.model, 'proposal_repair_seed', None)
        self.seed = hook() if callable(hook) else None
        self.model_ordinal = 0
        self.inherited_call_ids = []
        if self.seed is not None:
            self._inherit(self.seed)

    def _inherit(self, seed):
        from .proposal_repair_seed import validate_adaptation, dependency_rebinding
        validate_adaptation(seed)
        if seed['operation'] != self.operation or seed['original_inputs_sha256'] != digest(self.inputs):
            raise StateStoreError('Proposal repair continuation differs from the original scientific inputs.')
        self.seed = deepcopy(seed)
        self.counts = deepcopy(seed['counts'])
        self.extra = seed['extra_attempts']
        for entry in seed['entries']:
            row = deepcopy(entry['row'])
            self.attempts.append(row)
            self.receipts.append(deepcopy(entry['receipt']))
            self.usages.append(dict(cost_microusd=0, executor_calls=1, model_calls=0, network_requests=0))
            self.inherited_call_ids.append(row['call_id'])
            node = row['node_id']
            if self.inherit_auxiliary(entry):
                continue
            self.history[node] = deepcopy(entry['error_history'])
            if entry['reusable']:
                self.pending_repairs.pop(node, None)
                authored = authoring_projection(node, entry['candidate'])
                # The old candidate keeps its original provenance. Only complete
                # final-equivalent parts may become an inherited cache entry.
                if node.split('/')[0] == 'analysis':
                    # Historical analysis schema v1 is not silently migrated.
                    if entry['candidate']['analysis_plan']['schema_version'] != 'edara.api-analysis-plan/v2':
                        raise StateStoreError('Inherited validated analysis uses an incompatible public schema.')
                materialized = materialize_part(node, authored, entry['dependencies'], work=entry['work'])
                if materialized != entry['candidate']:
                    raise StateStoreError('Inherited part changes under the new authoring representation.')
                self.cache[node] = dict(binding=(digest(entry['dependencies']), digest(entry['work'])),
                    payload=deepcopy(materialized), authored=authored, dependencies=deepcopy(entry['dependencies']),
                    work=deepcopy(entry['work']), row=row, receipt=deepcopy(entry['receipt']),
                    draft=entry['draft_ref']['sha256'], inherited=True)
            else:
                self.cache.pop(node, None)
                rebinding = dependency_rebinding(entry)
                if rebinding:
                    # An accepted response to obsolete dependencies is neither
                    # reusable nor a malformed candidate for field replacement.
                    self.pending_repairs[node] = dict(status='invalid',
                        diagnostic='Frozen upstream dependencies changed.',
                        diagnostics=deepcopy(entry['diagnostics']), unvalidated_candidate=None,
                        regenerate_dependencies_sha256=rebinding,
                        candidate_source_call_id=row['call_id'], requested_max_tokens=row['requested_max_tokens'])
                    continue
                self.pending_repairs[node] = dict(status=row['status'], diagnostic=row['error'],
                    diagnostics=deepcopy(entry['diagnostics']), unvalidated_candidate=deepcopy(entry['candidate']),
                    candidate_source_call_id=row['call_id'], requested_max_tokens=row['requested_max_tokens'],
                    inherited_confirmation=node.split('/')[0] == 'analysis' and entry['candidate'] is not None
                    and entry['source_contract_version'] == 'edara.proposal-part-contract/v2'
                    and all(i['code'] == 'frozen_binding' and i['path'] in {'/analysis_plan/unit_of_analysis', '/measurements'}
                            for i in entry['diagnostics']) and not entry.get('field_repair'),
                    assembly_repair=row['status'] == 'completed',
                    materialized_base=entry['source_contract_version'] == 'edara.proposal-part-contract/v2',
                    field_repair=deepcopy(entry.get('field_repair')))
                if row['status'] == 'truncated' and entry['work'] and len(entry['work']) > 1:
                    self.splits[node] = (digest(entry['dependencies']), digest(entry['work']))

    def composition(self, payload):
        value = super().composition(payload)
        value.update(schema_version='edara.proposal-composition/v2',
            inherited_call_ids=list(self.inherited_call_ids), repair_seed_sha256=digest(self.seed) if self.seed else None)
        return value

    def _save_owned(self, node, dependencies, work, raw, authored, payload, status, issues, row,
                    receipt, request_inputs, *, previous=None):
        record = dict(contract_version=self.contract_version, root_sha256=self.root, node_id=node,
            ordinal=row['ordinal'], model_ordinal=row['model_ordinal'], attempt=row['attempt'],
            dependencies_sha256=digest(dependencies), work_sha256=digest(work), call_id=row['call_id'],
            raw_output=deepcopy(raw), raw_output_sha256=None if raw is None else digest(raw),
            authored_candidate=deepcopy(authored), candidate=deepcopy(payload),
            candidate_sha256=None if payload is None else digest(payload), status=status,
            diagnostics=deepcopy(issues), error_history=deepcopy(self.history.get(node, [])),
            request_inputs_sha256=digest(request_inputs), previous_draft_sha256=previous, attempt_row=deepcopy(row),
            **self.draft_context(request_inputs))
        hook = getattr(self.port.model, 'save_proposal_draft', None)
        return hook(record, receipt=receipt) if callable(hook) else digest(record)

    def part(self, node, contract, dependencies, validate, *, work=None, parent=None):
        from .proposal_model_ports import _PROPOSER_SYSTEM
        from .research_memory import ContextBudgetExceeded
        kind = node.split('/')[0]
        if kind == 'protocol':
            dependencies = dict(dependencies, subject_api_catalog=self.inputs.get('subject_api_catalog', []))
        binding = (digest(dependencies), digest(work))
        cached = self.cache.get(node)
        if cached is not None and cached['binding'] == binding:
            return deepcopy(cached['payload'])
        if cached is not None:
            self._invalidate(node, cached, [dict(path='/', code='dependency_changed',
                message='A frozen upstream dependency changed.', owner=kind, kind='dependency',
                new_dependencies_sha256=binding[0])])
            del self.cache[node]
        previous = self.pending_repairs.pop(node, None)
        if (previous and previous.get('regenerate_dependencies_sha256')
                and previous['regenerate_dependencies_sha256'] != binding[0]):
            raise StateStoreError('Inherited dependency regeneration differs from its recorded new binding.')
        limit = previous.pop('requested_max_tokens', LIMITS[0]) if previous else LIMITS[0]
        from .model_capacity import output_limit
        generic_limit = output_limit(self.port.model, previous=None if previous is None else dict(previous, requested_max_tokens=limit, status='invalid')) if self.development else None
        if generic_limit is not None:
            limit = generic_limit
        elif self.implementation in {'proposal-parts/v10', 'proposal-parts/v11'}:
            limit = min(limit, LIMITS[0])
        repair = previous.get('field_repair') if previous else None
        if self.implementation == 'proposal-parts/v11':
            repair = None
            if previous:
                previous = {k:v for k,v in previous.items() if k not in {'field_repair','unvalidated_candidate'}}
        if repair is None and previous and previous.get('unvalidated_candidate') is not None:
            try:
                repair = field_repair_plan(kind, previous['unvalidated_candidate'],
                    previous['diagnostics'], source_call_id=previous['candidate_source_call_id'],
                    dependencies=dependencies, work=work,
                    inherited_confirmation=previous.get('inherited_confirmation', False),
                    materialized_base=previous.get('assembly_repair', False) or previous.get('materialized_base', False))
            except ArtifactValidationError as error:
                self.fail(str(error))
        while self.development or self.counts.get(node, 0) < 3:
            attempt = self.counts.get(node, 0) + 1
            extra = attempt > 1 or parent is not None
            if not self.development and extra and self.extra >= MAX_EXTRA:
                self.fail('Proposal composition exhausted its twelve extra recovery calls.')
            if previous and previous['status'] == 'truncated':
                generic = output_limit(self.port.model, previous=dict(previous, requested_max_tokens=limit)) if self.development else None
                limit = (generic if generic is not None else limit if self.implementation in {'proposal-parts/v10', 'proposal-parts/v11'}
                         else LIMITS[min(LIMITS.index(limit) + 1, len(LIMITS)-1)])
            logical = dict(original_inputs=self.inputs, dependencies=dependencies,
                composition=dict(implementation=self.implementation, root_sha256=self.root, node_id=node,
                    attempt=attempt, parent_id=parent, dependencies_sha256=digest(dependencies),
                    compound_ordinal=len(self.attempts), model_ordinal=self.model_ordinal,
                    feedback_version=FEEDBACK_VERSION,
                    repair_seed_sha256=digest(self.seed) if self.seed else None))
            if work is not None:
                logical['work'] = work
            if repair is not None:
                logical['field_repair'] = repair
            if previous:
                logical['previous_error'] = {k: deepcopy(v) for k,v in previous.items()
                    if k not in {'unvalidated_candidate', 'requested_max_tokens', 'repair_baseline'}}
            if self.history.get(node):
                logical['error_history'] = deepcopy(self.history[node])
            if self.development:
                logical['composition']['requested_output_tokens'] = limit
            try:
                encoded = self.encode_request(logical)
            except PartCapacityUnavailable as exc:
                if not self.attempts:
                    raise
                # Accounted deliveries exhausted an existing remedy. Commit its
                # ordinary failed output instead of leaving an unfinished invocation.
                self.fail(str(exc))
            authoring = describe_authoring(kind, dependencies=dependencies, work=work)
            response_contract = (dict(schema_version='edara.proposal-field-repair/v1',
                exact_fields=['base_candidate_sha256', 'replacements', 'remove_paths', 'confirmed_frozen_dependencies'],
                replacements='List of exactly {path,value}. Each path must be in field_repair.allowed_paths.',
                remove_paths='Only explicitly allowed_removals; never use null to delete.',
                confirmed_frozen_dependencies='true after checking all frozen bindings; request scientific revision if inconsistent.')
                if repair is not None else authoring)
            output = dict(scientific_instructions=scientific_instructions(kind, contract),
                authoring_contract=authoring, response_contract=response_contract)
            capabilities = self.inputs.get('authoring_capabilities')
            if capabilities is not None:
                output['available_capabilities'] = deepcopy(capabilities)
                if kind == 'protocol':
                    output['scientific_instructions']['protocol'] = capabilities['collection_contract']
            raw = authored = payload = None
            status, error, issues = 'completed', None, []
            try:
                raw, receipt, usage = self.port._call(system=_PROPOSER_SYSTEM,
                    operation='proposal.composition.' + kind, contract=output, inputs=encoded, max_tokens=limit,
                    instruction='Resolve source_objects references as exact complete JSON values. Generate only owned '
                        'scientific fields described by the authoring contract. The Harness copies inherited definitions. '
                        'For field repair, keep the complete source candidate and apply only allowed replacements; '
                        'an empty replacement list is permitted only after explicitly confirming the frozen dependencies. '
                        'Do not change original goals, comparison scope, investments or frozen identities. '
                        'If a scientific change is necessary, return {scientific_revision_required: reason}.')
                authored, payload = materialize_response(kind, raw, logical)
                validate(payload)
            except PartCapacityUnavailable as exc:
                self.fail(str(exc))
            except ContextBudgetExceeded as exc:
                if exc.management.get('cause') != 'output_truncated':
                    raise
                raw = authored = payload = None
                status, error = 'truncated', 'provider_output_truncated'
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            except StateStoreError:
                raise
            except ModelOutputError as exc:
                status, error = 'invalid', str(exc)
                issues = [dict(path='/', code='unparseable', message=error, owner=kind, kind='structural')]
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            except ArtifactValidationError as exc:
                status, error = 'invalid', str(exc)
                issues = deepcopy(exc.issues) if isinstance(exc, PartContractError) else [dict(
                    path='/', code='repair_contract' if repair else 'part_contract',
                    message=error, owner=kind if repair else None, kind='structural')]
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            if not isinstance(receipt, dict) or not isinstance(usage, dict):
                raise StateStoreError('Proposal part lacks its actual provider receipt and usage.')
            self.receipts.append(dict(receipt)); self.usages.append(dict(usage))
            calls = getattr(self.port.model, 'call_ids', ())
            call_id = calls[-1] if calls else receipt['call_id']
            self.counts[node] = attempt
            self.extra += int(extra)
            row = dict(ordinal=len(self.attempts), model_ordinal=self.model_ordinal,
                node_id=node, attempt=attempt, parent_id=parent, dependencies_sha256=digest(dependencies),
                requested_max_tokens=limit, actual_max_tokens=getattr(self.port.model, 'last_request_max_tokens', limit),
                call_id=call_id, receipt_sha256=digest(receipt), payload_sha256=None if payload is None else digest(payload),
                status=status, error=error, extra=extra)
            row = self.augment_attempt(row, logical)
            self.model_ordinal += 1
            self.attempts.append(row)
            if issues:
                self.history.setdefault(node, []).extend(dict(issue, call_id=call_id) for issue in issues)
            draft = self._save_owned(node, dependencies, work, raw, authored, payload,
                'validated' if status == 'completed' else 'unvalidated', issues, row, receipt, encoded)
            scientific = [issue for issue in issues if issue['kind'] == 'scientific_revision']
            if scientific:
                raise CompositeScientificRevisionRequired(composition=self.composition({}),
                    receipts=self.receipts, usages=self.usages, node_id=node,
                    draft_sha256=draft, diagnostics=scientific,
                    source_kind='model_refusal' if isinstance(raw,dict) and set(raw)=={'scientific_revision_required'}
                        else 'part_diagnostic')
            if any(issue.get('owner') is None or issue['kind'] != 'structural' for issue in issues):
                self.fail('Proposal part has an unowned contract error: ' + str(issues))
            if status == 'completed':
                self.cache[node] = dict(binding=binding, payload=deepcopy(payload), authored=deepcopy(authored),
                    raw=deepcopy(raw), inputs=encoded, dependencies=deepcopy(dependencies), work=deepcopy(work),
                    row=row, receipt=dict(receipt), draft=draft, inherited=False)
                return payload
            if status == 'truncated' and work is not None and len(work) > 1:
                self.splits[node] = binding
                return None
            previous = dict(status=status, diagnostic=error, diagnostics=issues, candidate_source_call_id=call_id)
            if self.development:
                previous['requested_max_tokens'] = limit
            if repair is None and raw is not None and self.implementation != 'proposal-parts/v11':
                try:
                    repair = field_repair_plan(kind, raw, issues, source_call_id=call_id,
                        dependencies=dependencies, work=work)
                except ArtifactValidationError as exc:
                    self.fail(str(exc))
            elif repair is not None:
                previous['rejected_repair_response'] = deepcopy(raw)
        self.fail(f'Proposal part {node} exhausted three cumulative generation attempts.')

    def _invalidate(self, node, cached, issues):
        if cached.get('inherited'):
            # Its immutable source record remains valid in its original branch;
            # the continuation seed and new repair request carry the supersession.
            return
        self._save_owned(node, cached['dependencies'], cached['work'], cached['raw'],
            cached['authored'], cached['payload'], 'invalidated', issues,
            cached['row'], cached['receipt'], cached['inputs'], previous=cached['draft'])

    def reopen(self, issues, *, candidate=None, assembly_kind=None, assembly_inputs=None):
        scientific = [issue for issue in issues if issue['kind'] == 'scientific_revision']
        if scientific:
            if candidate is None or assembly_kind not in {'experiment', 'linked_revision'}:
                raise StateStoreError('Scientific assembly escalation lacks its complete unvalidated candidate.')
            components = [dict(node_id=node, draft_sha256=part['draft'], call_id=part['row']['call_id'],
                dependencies_sha256=digest(part['dependencies']), work_sha256=digest(part['work']),
                payload_sha256=digest(part['payload']))
                for node,part in sorted(self.cache.items(), key=lambda item:item[1]['row']['ordinal'])]
            assembly = dict(schema_version='edara.proposal-assembly-recipe/v1',kind=assembly_kind,
                original_inputs=deepcopy(self.inputs),assembly_inputs=deepcopy(assembly_inputs),
                candidate=deepcopy(candidate),components=components)
            raise CompositeScientificRevisionRequired(composition=self.composition(candidate),
                receipts=self.receipts,usages=self.usages,node_id=None,draft_sha256=None,
                diagnostics=scientific,source_kind='assembly_diagnostic',assembly=assembly)
        owners = {issue.get('owner') for issue in issues}
        if not owners or None in owners or any(issue.get('kind') != 'structural' for issue in issues):
            self.fail('Assembled Proposal requires scientific revision or has an unowned contract error: ' + str(issues))
        nodes = [node for node in self.cache if node.split('/')[0] in owners]
        if not nodes:
            self.fail('Assembled Proposal error has no generated responsible part.')
        for node in sorted(nodes):
            cached = self.cache.pop(node)
            local = [issue for issue in issues if issue['owner'] == node.split('/')[0]]
            self.history.setdefault(node, []).extend(dict(issue, call_id=cached['row']['call_id']) for issue in local)
            self._invalidate(node, cached, local)
            self.pending_repairs[node] = dict(status='invalid', diagnostic='Final assembly field conflict',
                diagnostics=local, unvalidated_candidate=deepcopy(cached['payload']),
                candidate_source_call_id=cached['row']['call_id'], assembly_repair=True,
                requested_max_tokens=cached['row']['requested_max_tokens'])
