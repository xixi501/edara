"""Rubrics-aware full-input parts, preserving raw envelopes and final locations."""
from copy import deepcopy

from .proposal_parts_v10 import OwnedRunner as PreviousRunner
from .proposal_parts_v9 import full_binding
from .proposal_parts_v5 import decode_inputs, encode_inputs
from .proposal_part_contract import PartContractError
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest
from . import proposal_rubrics as rubrics

IMPLEMENTATION = 'proposal-parts/v11'
CONTRACT = 'edara.proposal-part-contract/v9'
COMPOSITION = 'edara.proposal-composition/v8'


def projected_inputs(authority):
    from .work_successor import PROFILE
    from .research_work_policy import validate_progress
    meta = authority['composition']
    if meta.get('implementation') != IMPLEMENTATION or meta.get('delivery_profile') != PROFILE:
        raise StateStoreError('Rubrics parts require the registered complete input delivery.')
    validate_progress(meta.get('work_progress'))
    rubrics.validate_stage(authority['original_inputs']['proposal_rubrics'])
    if meta['node_id'].startswith('procedures/') and (
            authority.get('input_selection') != full_binding(authority) or authority.get('dependency_proofs')):
        raise StateStoreError('Rubrics procedures require the complete source inventory.')
    result = decode_inputs(encode_inputs(authority))
    if result != authority:
        raise StateStoreError('Rubrics projection changed its original material.')
    return result


def materialize_response(kind, raw, inputs):
    from .proposal_parts_v5 import materialize_response as previous
    legacy = deepcopy(inputs)
    legacy['composition']['implementation'] = 'proposal-parts/v10'
    # Scientific refusal remains a first-class refusal with its original raw answer.
    if isinstance(raw, dict) and set(raw) == {'scientific_revision_required'}:
        return previous(kind, raw, legacy)
    try:
        evidence = inputs['original_inputs']['evidence_view']
        payload, rows = rubrics.unpack_author(raw, evidence_ids=[r['evidence_id'] for r in evidence['evidence']])
        # Generation manifests are instructions, not final scientific content.
        # Coverage must point at persistent authored fields or explain [] instead.
        excluded = {'core': {'scientific_manifest'}, 'execution': {'procedure_manifest'},
                    'protocol': {'item_manifest'}, 'revision_manifest': {'changed_fields', 'scientific_manifest'}}
        for row in rows:
            paths = row['paths'] + [c['path'] for c in row['claims']]
            if any(not p or p.split('/')[1] in excluded.get(kind.split('/')[0], set()) for p in paths):
                raise StateStoreError('Part alignment must locate persistent authored fields, not a generation manifest or root.')
        return previous(kind, payload, legacy)
    except StateStoreError as error:
        raise PartContractError([dict(path='/', code='rubrics_alignment', message=str(error),
            owner=kind.split('/')[0], kind='structural')]) from error


def mapped_path(node, local, authored, final, *, linked):
    """Map only deterministic copied fields; never infer a scientific equivalence."""
    kind = node.split('/')[0]
    prefix = ''
    target = final
    if linked:
        name = ('hypothesis' if kind == 'revision_hypothesis' else 'method' if kind == 'revision_method'
                else None if kind == 'revision_manifest' else 'experiment')
        if name is not None:
            prefix, target = '/' + name, final[name]
    path = local
    if kind == 'protocol':
        path = '/subject_api' + local[len('/protocol'):]
    elif kind in {'items', 'procedures'}:
        pieces = local.split('/')
        if len(pieces) < 3 or not pieces[2].isdigit():
            raise StateStoreError('Batched alignment must name an individual item or step.')
        identity = 'item_id' if kind == 'items' else 'step_id'
        key = authored[kind][int(pieces[2])][identity]
        collection = target['subject_api']['items'] if kind == 'items' else target['procedures']
        indexes = [i for i, row in enumerate(collection) if row[identity] == key]
        if len(indexes) != 1:
            raise StateStoreError('Batched coverage lost its unique final item identity.')
        path = ('/subject_api/items/' if kind == 'items' else '/procedures/') + str(indexes[0])
        path += '/' + '/'.join(pieces[3:]) if len(pieces) > 3 else ''
    from .scientific_definition import pointer
    before, after = pointer(authored, local), pointer(final, prefix + path)
    def preserved(a, b):
        if isinstance(a, dict):
            return isinstance(b, dict) and all(k in b and preserved(v, b[k]) for k, v in a.items())
        if isinstance(a, list):
            return isinstance(b, list) and len(a) == len(b) and all(preserved(x, y) for x, y in zip(a, b))
        return type(a) is type(b) and a == b
    if not preserved(before, after):
        raise StateStoreError('Part coverage no longer matches its final scientific content.')
    return prefix + path


def validate_composition(value):
    from .proposal_parts_v6 import validate_composition_v6
    from .resources import exact
    from .preparation import sha
    old = {k: deepcopy(v) for k, v in value.items()
           if k not in {'proposal_rubrics', 'evidence_view_sha256', 'author_parts'}}
    if value['schema_version'] != COMPOSITION or value['implementation'] != IMPLEMENTATION:
        raise StateStoreError('Unknown Rubrics composition version.')
    old.update(schema_version='edara.proposal-composition/v7', implementation='proposal-parts/v10')
    validate_composition_v6(old)
    rubrics.validate_stage(value['proposal_rubrics'])
    sha(value['evidence_view_sha256'], 'Rubrics composition Evidence')
    if not isinstance(value['author_parts'], list):
        raise StateStoreError('Rubrics composition requires its part coverage records.')
    seen = set()
    for row in value['author_parts']:
        exact(row, {'node_id','receipt_sha256','payload','rows','final_paths'}, 'Rubrics part provenance')
        if row['node_id'] in seen:
            raise StateStoreError('Rubrics composition repeats a part.')
        seen.add(row['node_id'])
        rubrics.validate_alignment_rows(row['rows'], payload=row['payload'])
        paths = {p for item in row['rows'] for p in item['paths'] + [c['path'] for c in item['claims']]}
        if not isinstance(row['final_paths'], dict) or set(row['final_paths']) != paths:
            raise StateStoreError('Part coverage omits its final location mapping.')
        if not any(a['node_id'] == row['node_id'] and a['receipt_sha256'] == row['receipt_sha256']
                   and a['status'] == 'completed' for a in value['attempts']):
            raise StateStoreError('Part coverage lacks its completed model delivery.')
        for path in row['final_paths'].values():
            if not isinstance(path, str) or not path.startswith('/'):
                raise StateStoreError('Final part coverage requires literal material locations.')
    return value


class OwnedRunner(PreviousRunner):
    implementation_version = IMPLEMENTATION
    authoring_version = CONTRACT

    def __init__(self, port, operation, inputs):
        from .proposal_evidence_v5 import validate
        validate(inputs['evidence_view'])
        inputs = dict(inputs, proposal_rubrics=rubrics.stage_view(port.rubrics, 'experiment'))
        super().__init__(port, operation, inputs)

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

    def composition(self, payload):
        value = super().composition(payload)
        parts = []
        if payload:
            for node, entry in sorted(self.cache.items(), key=lambda item: item[1]['row']['ordinal']):
                if entry.get('inherited'):
                    raise StateStoreError('Rubrics coverage cannot be invented for a historical part.')
                raw = entry['raw']
                paths = sorted({p for row in raw['alignment'] for p in row['paths'] + [c['path'] for c in row['claims']]})
                mapping = {p: mapped_path(node, p, raw['payload'], payload,
                    linked=self.operation == 'revise_linked_design') for p in paths}
                parts.append(dict(node_id=node, receipt_sha256=entry['row']['receipt_sha256'],
                    payload=deepcopy(raw['payload']), rows=deepcopy(raw['alignment']), final_paths=mapping))
        value.update(schema_version=COMPOSITION, proposal_rubrics=self.inputs['proposal_rubrics'],
                     evidence_view_sha256=digest(self.inputs['evidence_view']), author_parts=parts)
        return value
