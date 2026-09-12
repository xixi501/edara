"""Adopt one immutable reviewed design; never migrate its control or completion."""
from __future__ import annotations

import base64
import hashlib
import json

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .experiment_cycle import _content_id, _sha
from .grouped_measurements import _fields
from .exploration_basis import validate_exploration_basis, build_exploration_view
from .proposal_skills import _ProposalSkill
from .skill_contracts import canonical_sha256, build_skill_spec
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError

BUNDLE_SCHEMA = 'edara.reviewed-experiment-input/v1'
ADOPTION_SCHEMA = 'edara.experiment-design-adoption/v1'
ADOPT_CAPABILITY = 'experiment.design.adopt'


def bundle_objects(bundle):
    return {row['ref']['sha256']: row for row in bundle['objects']}


def bundle_read(bundle, digest):
    row = bundle_objects(bundle).get(digest)
    if row is None or row['encoding'] != 'json':
        raise ArtifactValidationError('Experiment input lacks a required original JSON object.')
    return row['value']


def validate_bundle(bundle):
    if bundle.get('schema_version') == 'edara.reviewed-experiment-continuation/v1':
        from .experiment_continuation import validate_capture
        return validate_capture(bundle)
    if bundle.get('schema_version') in {'edara.reviewed-experiment-input/v2','edara.reviewed-experiment-input/v3'}:
        from .experiment_continuation import validate_continuation
        return validate_continuation(bundle)
    from . import proposal_contracts as c
    _fields(bundle, 'schema_version bundle_id source_state_ref source_code_identity topic_sha256 roots objects review_proof created_at', 'Reviewed experiment input')
    if bundle['schema_version'] != BUNDLE_SCHEMA:
        raise ArtifactValidationError('Unsupported reviewed experiment input.')
    state = StateRef.parse(bundle['source_state_ref'])
    _sha(bundle['topic_sha256'], 'Input topic')
    if not isinstance(bundle['source_code_identity'], dict) or not isinstance(bundle['objects'], list):
        raise ArtifactValidationError('Experiment input lacks its frozen code and source objects.')
    seen = set()
    for row in bundle['objects']:
        _fields(row, 'ref encoding value', 'Original input object')
        ref = ObjectRef.parse(row['ref'])
        if ref.run_id != state.run_id or ref.sha256 in seen:
            raise ArtifactValidationError('Experiment input contains another run or duplicate source object.')
        seen.add(ref.sha256)
        if row['encoding'] == 'json':
            raw = canonical_json_bytes(row['value'])
        elif row['encoding'] == 'base64':
            raw = base64.b64decode(row['value'], validate=True)
        else:
            raise ArtifactValidationError('Unsupported source object encoding.')
        if hashlib.sha256(raw).hexdigest() != ref.sha256 or len(raw) != ref.size_bytes:
            raise ArtifactValidationError('Original experiment input bytes differ from their source hash.')
    roots = _fields(bundle['roots'], 'candidate method experiment_plan execution_card evidence_view basis design_review', 'Design input roots')
    values = {key: bundle_read(bundle, sha) for key, sha in roots.items()}
    c.validate_hypothesis_candidate(values['candidate'])
    c.validate_method_design(values['method'])
    c.validate_complete_experiment_plan(values['experiment_plan'])
    c.validate_complete_execution_card(values['execution_card'])
    c.validate_proposal_evidence_view(values['evidence_view'])
    validate_exploration_basis(values['basis'])
    ledger = c.validate_proposal_issue_ledger(values['design_review'])
    card, plan, method = values['execution_card'], values['experiment_plan'], values['method']
    if (card['candidate_sha256'] != roots['candidate'] or card['method_sha256'] != roots['method']
            or card['experiment_plan_sha256'] != roots['experiment_plan'] or card['evidence_view_sha256'] != roots['evidence_view']
            or method['candidate_sha256'] != roots['candidate'] or method['evidence_view_sha256'] != roots['evidence_view']
            or plan['candidate_sha256'] != roots['candidate'] or plan['method_sha256'] != roots['method']
            or values['candidate']['evidence_view_sha256'] != roots['evidence_view']
            or values['evidence_view']['basis_sha256'] != roots['basis'] or values['basis']['topic_sha256'] != bundle['topic_sha256']):
        raise ArtifactValidationError('Adopted design components are cross-bound.')
    proof = _fields(bundle['review_proof'], 'invocation request request_ref response_ref usage', 'Original review proof')
    invocation = proof['invocation']
    if (invocation['capability_id'] != 'proposal.design.review'
            or any(invocation['inputs'][key+'_sha256'] != roots[key] for key in ('candidate','method','experiment_plan','evidence_view'))):
        raise ArtifactValidationError('Original design review belongs to different materials.')
    request = proof['request']
    request_ref=ObjectRef.parse(proof['request_ref'])
    request_row=bundle_objects(bundle).get(request_ref.sha256)
    if (request_row is None or request_row['ref']!=proof['request_ref']
            or json.loads(base64.b64decode(request_row['value']))!=request):
        raise ArtifactValidationError('Original review request bytes are missing or differ.')
    context_ref=ObjectRef.parse(request['context_ref'])
    if context_ref.sha256 not in bundle_objects(bundle):
        raise ArtifactValidationError('Original review context capsule is missing.')
    if not request['operation_id'].startswith(invocation['invocation_id']+':model:scientific_reviewer:'):
        raise ArtifactValidationError('Source review request belongs to a different operation.')
    response_ref = ObjectRef.parse(proof['response_ref'])
    response_row = bundle_objects(bundle).get(response_ref.sha256)
    if response_row is None or response_row['ref'] != proof['response_ref'] or response_row['encoding'] != 'base64':
        raise ArtifactValidationError('Source review original response bytes are missing.')
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from edara.llm.client import parse_json_response
    response, _ = read_provider_delivery(base64.b64decode(response_row['value']),
        model_id=request['model_identity']['model_id'], usage=proof['usage'])
    payload, _ = parse_json_response(provider_response_content(response))
    if payload != {'issues': []} or ledger['issues']:
        raise ArtifactValidationError('The adopted design lacks an accepted original joint review.')
    receipt = bundle_read(bundle, ledger['reviewer_receipt_sha256'])
    if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
            or receipt['response_sha256'] != hashlib.sha256(provider_response_content(response).encode()).hexdigest()
            or receipt['role'] != 'research_reviewer' or receipt['configured_model'] != request['model_identity']['model_id']):
        raise ArtifactValidationError('Original review receipt differs from its actual request and response.')
    body = {k: v for k, v in bundle.items() if k != 'bundle_id'}
    if bundle['bundle_id'] != _content_id('reviewed-experiment-input', body):
        raise ArtifactValidationError('Reviewed input identity differs.')
    return dict(bundle)


def derive_adoption(bundle, *, source_state_ref):
    from . import proposal_contracts as c
    validate_bundle(bundle)
    if bundle['schema_version'] in {'edara.reviewed-experiment-input/v2','edara.reviewed-experiment-input/v3','edara.reviewed-experiment-continuation/v1'}:
        original=bundle['continuation'].get('original_design',bundle['continuation'].get('design_input'))
        if original.get('schema_version')=='edara.reviewed-experiment-continuation/v1':
            original=original['continuation']['original_design']
        current={k:bundle_read(bundle,bundle['roots'][k]) for k in (
            'evidence_view','candidate','method','experiment_plan','execution_card')}
        body=dict(schema_version=ADOPTION_SCHEMA,source_state_ref=source_state_ref,
            input_bundle_sha256=canonical_sha256(bundle),original_state_ref=bundle['source_state_ref'],
            original_review_sha256=original['roots']['design_review'],
            mapping={k:dict(original_sha256=bundle['roots'][k],current_sha256=canonical_sha256(v)) for k,v in current.items()})
        return dict(body,adoption_id=_content_id('experiment-adoption',body)),current
    roots = bundle['roots']
    old = {key: bundle_read(bundle, sha) for key, sha in roots.items()}
    view = build_exploration_view(basis=old['basis'], source_state_ref=source_state_ref)
    candidate = c.build_hypothesis_candidate(**{k: v for k, v in old['candidate'].items() if k not in {'candidate_id','schema_version','evidence_view_sha256'}}, evidence_view_sha256=canonical_sha256(view))
    method = c.build_method_design(**{k: v for k, v in old['method'].items() if k not in {'method_id','schema_version','candidate_sha256','evidence_view_sha256'}},
        candidate_sha256=canonical_sha256(candidate), evidence_view_sha256=canonical_sha256(view))
    plan = c.build_complete_experiment_plan(**{k: v for k, v in old['experiment_plan'].items() if k not in {'plan_id','schema_version','candidate_sha256','method_sha256'}},
        candidate_sha256=canonical_sha256(candidate), method_sha256=canonical_sha256(method))
    card = c.compile_complete_execution_card(candidate_sha256=canonical_sha256(candidate), method_sha256=canonical_sha256(method),
        evidence_view_sha256=canonical_sha256(view), experiment_plan=plan)
    current = dict(evidence_view=view, candidate=candidate, method=method, experiment_plan=plan, execution_card=card)
    body = dict(schema_version=ADOPTION_SCHEMA, source_state_ref=source_state_ref,
        input_bundle_sha256=canonical_sha256(bundle), original_state_ref=bundle['source_state_ref'],
        original_review_sha256=roots['design_review'],
        mapping={name: dict(original_sha256=roots[name], current_sha256=canonical_sha256(value)) for name, value in current.items()})
    adoption = dict(body, adoption_id=_content_id('experiment-adoption', body))
    return adoption, current


def validate_adoption(value):
    _fields(value, 'schema_version adoption_id source_state_ref input_bundle_sha256 original_state_ref original_review_sha256 mapping', 'Design adoption')
    if value['schema_version'] != ADOPTION_SCHEMA:
        raise ArtifactValidationError('Unsupported design adoption.')
    StateRef.parse(value['source_state_ref'])
    StateRef.parse(value['original_state_ref'])
    _sha(value['input_bundle_sha256'], 'Adoption source bundle')
    _sha(value['original_review_sha256'], 'Original design review')
    _fields(value['mapping'], 'candidate method experiment_plan execution_card evidence_view', 'Adoption mapping')
    for row in value['mapping'].values():
        _fields(row, 'original_sha256 current_sha256', 'Adoption object mapping')
        for sha in row.values():
            _sha(sha, 'Adoption object')
    body = {k: v for k, v in value.items() if k != 'adoption_id'}
    if value['adoption_id'] != _content_id('experiment-adoption', body):
        raise ArtifactValidationError('Adoption identity differs.')
    return dict(value)


class AdoptExperimentDesignSkill(_ProposalSkill):
    def __init__(self, workspace):
        super().__init__(workspace)
        self._spec = build_skill_spec(skill_id='skill.'+ADOPT_CAPABILITY, skill_version='v1', capability_id=ADOPT_CAPABILITY,
            input_schema={'input_bundle_sha256':'sha256'}, output_schema={k+'_sha256':'sha256' for k in ('adoption','execution_card','experiment_plan','method','candidate','evidence_view')},
            required_permissions=['filesystem_read','filesystem_write'], evidence_requirement='independent_evaluator',
            failure_classes=['plan_error','harness_failure'], idempotency='content_hash', compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        view = self.workspace.store.view()
        ref = view.reference('experiment_inputs', 'current')
        if ref is None or ref.sha256 != call['inputs']['input_bundle_sha256']:
            raise StateStoreError('Adoption must use this run\'s captured design input.')
        adoption, current = derive_adoption(view.read_object(ref), source_state_ref=call['source_state_ref'])
        refs = {key+'_sha256': self.workspace.write_json(value)['sha256'] for key, value in current.items()}
        refs['adoption_sha256'] = self.workspace.write_json(adoption)['sha256']
        return self._complete(call, reason='reviewed_design_adopted_without_control_state', outputs=refs,
            artifacts=list(refs.values()))


def validate_adoption_transition(view, batch):
    executions = [u for u in batch.updates if u.collection == 'executions']
    for update in batch.updates:
        if update.collection == 'experiment_inputs':
            if view.get('experiment_inputs', 'current') is not None or update.key != 'current':
                raise StateStoreError('Cannot replace a captured experiment design input.')
            from .task_state import read_task_root
            topic = view.read_object(ObjectRef.parse(read_task_root(view)['initial_input_capsules'][0]))
            captured=validate_bundle(view.read_object(update.value))
            if captured['schema_version']=='edara.reviewed-experiment-continuation/v1':
                from .experiment_continuation import validate_capture_proof
                proof=ObjectRef.parse(captured['proof_ref'])
                if proof not in batch.audit_refs or proof.run_id!=view.state_ref.run_id:
                    raise StateStoreError('Captured continuation must commit its complete local proof.')
                validate_capture_proof(captured,view.read_blob)
            if captured['topic_sha256'] != topic['source_sha256']:
                raise StateStoreError('Design input belongs to another captured topic.')
        if update.collection == 'research_artifacts' and update.value.object_schema == ADOPTION_SCHEMA and not executions:
            raise StateStoreError('Design adoption cannot bypass its native Skill.')
    for update in executions:
        execution = view.read_object(update.value)
        prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
        call, result = prepared['invocation'], execution['skill_result']
        if call['capability_id'] != ADOPT_CAPABILITY or result['status'] != 'completed':
            continue
        ref = view.reference('experiment_inputs', 'current')
        if ref is None or ref.sha256 != call['inputs']['input_bundle_sha256']:
            raise StateStoreError('Adoption uses a different captured input.')
        adoption, current = derive_adoption(view.read_object(ref), source_state_ref=call['source_state_ref'])
        expected = {key+'_sha256': value for key, value in {**current,'adoption':adoption}.items()}
        refs = {r.sha256:r for r in batch.audit_refs}
        if set(result['outputs']) != set(expected):
            raise StateStoreError('Adoption outputs differ.')
        for key, value in expected.items():
            sha = canonical_sha256(value)
            if result['outputs'][key] != sha or sha not in refs or view.read_object(refs[sha]) != value:
                raise StateStoreError('Adoption changes scientific contents or original source bindings.')


CODECS = (ObjectCodec('experiment_input', BUNDLE_SCHEMA, validate_bundle, 'artifact_json'),
          ObjectCodec('experiment_input', 'edara.reviewed-experiment-continuation/v1', validate_bundle, 'artifact_json'),
          ObjectCodec('research_artifact', ADOPTION_SCHEMA, validate_adoption, 'artifact_json'))
