"""Reading eligibility preserves per-paper verdicts and unresolved retrieval needs."""
from __future__ import annotations

from edara.errors import ArtifactValidationError
from .store_v2 import StateRef, digest

SCHEMA = 'edara.reading-selection/v1'


def validate_reading_selection(value):
    fields = {'schema_version','selection_id','source_state_ref','candidate_set_sha256',
              'review_sha256','query_plan_sha256','items','unresolved_gaps'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA:
        raise ArtifactValidationError('Reading selection fields differ.')
    StateRef.parse(value['source_state_ref'])
    from .research_evidence_contracts import _sha, _identifier
    for key in ('candidate_set_sha256','review_sha256','query_plan_sha256'):
        _sha(value[key], key)
    if not isinstance(value['items'], list) or not isinstance(value['unresolved_gaps'], list):
        raise ArtifactValidationError('Reading selection materials are invalid.')
    ids = []
    for item in value['items']:
        if (not isinstance(item, dict) or set(item) != {'candidate_id','verdict','reason_code'}
                or item['verdict'] not in {'accepted','support_only','rejected'}):
            raise ArtifactValidationError('Reading selection must preserve the original paper verdict.')
        ids.append(_identifier(item['candidate_id'], 'Reading candidate'))
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError('Reading candidates are duplicated.')
    if value['selection_id'] != 'reading-' + digest({k:v for k,v in value.items() if k != 'selection_id'}):
        raise ArtifactValidationError('Reading selection identity differs.')
    return value


def build_reading_selection(*, source_state_ref, candidate_set_sha256, review_sha256, query_plan_sha256, review):
    if review['candidate_set_sha256'] != candidate_set_sha256:
        raise ArtifactValidationError('Reading review belongs to another candidate set.')
    body = dict(schema_version=SCHEMA, source_state_ref=source_state_ref,
                candidate_set_sha256=candidate_set_sha256, review_sha256=review_sha256,
                query_plan_sha256=query_plan_sha256, items=review['items'],
                unresolved_gaps=review['revision_requests'])
    return validate_reading_selection(dict(selection_id='reading-' + digest(body), **body))


def reading_ids(value):
    if value.get('schema_version') == SCHEMA:
        return [i['candidate_id'] for i in validate_reading_selection(value)['items']
                if i['verdict'] in {'accepted','support_only'}]
    from .research_evidence_contracts import validate_literature_shortlist_v2
    return validate_literature_shortlist_v2(value)['accepted']


def read_selection(workspace, sha):
    value = workspace.read_json(sha)
    if value.get('schema_version') != SCHEMA:
        from .research_evidence_contracts import validate_literature_shortlist_v2
        return validate_literature_shortlist_v2(value)
    value = validate_reading_selection(value)
    from .research_evidence_contracts import validate_candidate_review_v2, validate_paper_candidate_set_v2
    review = validate_candidate_review_v2(workspace.read_json(value['review_sha256']))
    candidates = validate_paper_candidate_set_v2(workspace.read_json(value['candidate_set_sha256']))
    if (review['candidate_set_sha256'] != value['candidate_set_sha256']
            or review['items'] != value['items'] or review['revision_requests'] != value['unresolved_gaps']
            or {i['candidate_id'] for i in value['items']} != {i['candidate_id'] for i in candidates['candidates']}):
        raise ArtifactValidationError('Reading selection differs from its reviewed source materials.')
    return value


def existing_atom_summaries(workspace, request):
    if request is None or not hasattr(workspace, 'store'):
        return []  # Explicit standalone Skill fixture has no native research history.
    from .plan_state import read_plan
    from .store_v2 import ObjectRef
    view = workspace.store.view(StateRef.parse(request['source_state_ref']))
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    reviews = {}
    for _,ref in view.references('research_artifacts'):
        if ref.object_schema == 'edara.atom-review/v1':
            for item in view.read_object(ref)['items']:
                reviews.setdefault(item['atom_id'], []).append(dict(review_ref=ref.as_dict(), **item))
    result = {}
    for _,ref in view.references('executions'):
        execution = view.read_object(ref)
        call = view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']
        if call['capability_id'] != 'literature.atom.extract' or nodes[call['plan_node_id']]['state'] != 'verified':
            continue
        atom_set = view.read_object(view.reference('research_artifacts',execution['skill_result']['outputs']['atom_set_sha256']))
        for atom in atom_set['atoms']:
            result[atom['atom_id']] = dict(atom_id=atom['atom_id'],candidate_id=atom['candidate_id'],
                mechanism=atom['technical_atom']['mechanism'],condition=atom['technical_atom']['condition'],
                role=atom['technical_atom']['atom_role'], reviews=reviews.get(atom['atom_id'], []))
    return [result[k] for k in sorted(result)]


def selected_reading_candidates(workspace, request):
    """Retain each chosen paper's review binding when candidate sets overlap."""
    if request is None or 'source_materials' not in request:
        return None
    from .store_v2 import ObjectRef
    from .research_capability_routing import outputs_by_node
    from .native_routing import native_routing_context
    view = workspace.store.view(StateRef.parse(request['source_state_ref']))
    committed = workspace.store.view()
    turn = committed.read_object(ObjectRef.parse(request['turn_ref']))
    policy_view = committed.read_object(ObjectRef.parse(turn['policy_view_ref']))
    chosen = set(turn['policy_decision']['material_ids'])
    outputs = outputs_by_node(native_routing_context(view).store)
    result = {}
    for material in policy_view['materials']:
        if material['material_id'] in chosen:
            for node_id in material['binding']['dependencies']:
                sha = outputs[node_id]['shortlist_sha256']
                result.setdefault(sha, set()).update(material['binding']['material_ids'])
    return result
