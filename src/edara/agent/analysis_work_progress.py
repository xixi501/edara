"""Source-bound analysis repair under the frozen v1 or v2 work policy."""
import json
from .store_v2 import ObjectRef, StateStoreError, digest
from .research_work_policy import POLICY, FULL_POLICY, effective, request_progress, admit
from .proposal_contracts import ZERO_SHA256


def progress(view, call, *, format_feedback=None):
    policy = effective(view, call)
    if policy not in (POLICY, FULL_POLICY):
        raise StateStoreError('Development analysis requires its frozen work policy.')
    inputs = call['inputs']
    from . import api_analysis as contract
    plan = contract.validate_plan(view.get('research_artifacts', inputs['analysis_plan_sha256']))
    if plan['schema_version'] != contract.PLAN_SCHEMA_V2:
        raise StateStoreError('Development analysis requires explicit structured metric definitions.')
    collection = view.get('research_artifacts', inputs['collection_sha256'])
    # Required material is still sent in full. This projection only decides
    # whether executable definitions or actual observations changed; wording,
    # receipt IDs and looser comparison tolerances cannot authorize a retry.
    bindings = dict(oracle_registry_id=plan['oracle_registry_id'],
        oracle_parameters=plan['oracle_parameters'],
        required_outputs=sorted([{k:row[k] for k in ('key','unit')}
            for row in plan['critical_quantities']], key=digest),
        validation_observations=sorted([case['observations']
            for case in plan['external_validation_cases'] or ()],key=digest),
        observations=sorted(collection['responses'],key=digest))
    role = 'independent' if call['capability_id']=='analysis.independent.generate' else 'primary'
    reference = inputs['revision_feedback_sha256']
    issues=[]
    if reference != ZERO_SHA256:
        feedback = view.get('research_artifacts', reference)
        if feedback is None:
            raise StateStoreError('Analysis repair feedback is absent.')
        from . import api_analysis as contract
        schema=feedback['schema_version']
        if schema==contract.VERIFICATION_SCHEMA:
            issues=[dict(path=row['key'],code=row['reason'] or 'verification_failed')
                for row in feedback['checks'] if not row['passed']]
        elif schema==contract.EXECUTION_SCHEMA:
            issues=[dict(path=row['key'],code=row['reason'] or 'case_failed')
                for case in feedback['known_case_checks'] if not case['passed']
                for row in case['checks'] if not row['passed']]
            if not issues:
                issues=[dict(path='execution',code='execution_failed')]
        elif schema==contract.CODE_REVIEW_SCHEMA:
            issues=[dict(path='code_review',code='review_rejected')]
        else:
            raise StateStoreError('Unsupported analysis repair obligation.')
    action = 'generate' if reference == ZERO_SHA256 else 'repair_analysis'
    if format_feedback is not None:
        # Typed validator obligations are source-bound; changing diagnostic prose,
        # receipt IDs or output hashes does not constitute a different remedy.
        issues = [dict(path=key, code='invalid_format') for key in format_feedback['errors']]
        action = 'repair_format'
    return request_progress(lineage=view.state_ref.run_id,role=role,purpose='analysis_implementation',
        identities=['code'],bindings=bindings,action=action,obligations=issues,policy=policy)


def format_recovery_enabled(view, call):
    if call['capability_id'] not in {'analysis.primary.generate','analysis.independent.generate'}:
        return False
    prepared = view.get('skill_invocations', call['invocation_id'])
    return (prepared is not None and prepared['skill_spec']['skill_version'] == 'v3'
        and effective(view, call) in (POLICY, FULL_POLICY))


def invocation_progress(view, call):
    from .output_feedback import repair_feedback
    feedback = repair_feedback(view, call) if format_recovery_enabled(view, call) else None
    return progress(view, call, format_feedback=feedback)


def prior_attempts(view, call):
    from .output_context import scientific_prompt
    for key,ref in view.references('model_requests'):
        request=view.read_object(ref)
        invocation_id=request['operation_id'].split(':model:',1)[0]
        if invocation_id==call['invocation_id']:
            continue  # This invocation replays its own journal before sending.
        prepared=view.get('skill_invocations',invocation_id)
        if (prepared is None or prepared['skill_spec']['skill_version'] not in {'v2','v3'}
                or prepared['invocation']['capability_id']!=call['capability_id']):
            continue
        record=view.get('model_calls',key)
        if record is None or record['phase']=='prepared':
            continue
        body=json.loads(scientific_prompt(view,request).split('\n<output_correction>',1)[0])
        old=body.get('material',{}).get('work_progress')
        if old is None or old!=invocation_progress(view,prepared['invocation']):
            raise StateStoreError('Historical analysis work progress differs from its sources.')
        yield dict(work_progress=old)


def admitted_material(view,call):
    value=invocation_progress(view,call)
    admit(value,prior_attempts(view,call))
    return dict(work_policy=effective(view,call),work_progress=value)


def validate_request(view,request,call):
    from .output_context import scientific_prompt
    body=json.loads(scientific_prompt(view,request).split('\n<output_correction>',1)[0])
    expected=admitted_material(view,call)
    if any(body.get('material',{}).get(k)!=v for k,v in expected.items()):
        raise StateStoreError('Analysis request changed its source-bound work admission.')
