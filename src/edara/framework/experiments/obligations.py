"""Preparation obligations use the existing independent verifier and stored facts."""
from ..domain.contracts import FrameworkError
from ..research.obligations import plan_requirements
from . import store


def projected(service, plan):
    if plan['payload'].get('design_contract') not in {'plan-design/v1','plan-design/v2'}: return None
    from ..research.reviews import evaluate_bundle
    from ..research.models import TRANSITIONS
    eligibility = service.research.eligibility(plan['version_id'])
    assessment = evaluate_bundle(service.conn, eligibility['review_bundle_id']) if eligibility.get('review_bundle_id') else {}
    if eligibility['qualification'] != 'eligible' or not assessment.get('items', {}).get('constraints', {}).get('passed'):
        raise FrameworkError('plan_ineligible', 'Requirement interpretations need the exact independent design qualification')
    order = list(TRANSITIONS.values()); current = order.index('plan_to_execution')
    due = [n for n in plan.get('requirements', []) if order.index(n['required_by']) <= current]
    result = plan_requirements(plan, due)
    existing = {n['requirement_id'] for n in result['readiness_requirements']}
    result['readiness_requirements'].extend(n for n in eligibility.get('carried_limits', [])
        if n.get('verification_stage') in {'preparation','execution'} and order.index(n['required_by']) <= current
        and n['requirement_id'] not in existing)
    return result


def verifier_material(service, plan, bundle, checks):
    value = projected(service, plan)
    if value is None: return {}
    needs = [n for n in value['readiness_requirements'] if n['verification_stage'] == 'preparation']
    if not needs: return {}
    from .resources import ResourceService
    resources = ResourceService(service.conn, service.root)
    from .effects import EffectService
    effects = EffectService(service.conn)
    evidence = {}
    for check in checks:
        identity = check.get('effect_id')
        effect = effects.get(identity) if identity else None
        if not effect or effect['definition']['kind'] != 'docker':
            raise FrameworkError('preparation_requirement_evidence', 'A successful check flag needs its original execution receipt')
        wire = effect['request'].get('program', {})
        expected_kind = ('analysis' if bundle['implementation'].get('analysis_definition') else 'smoke') if check['kind']=='smoke' else (
            'reference' if check['kind']=='reference' else 'analysis')
        reference = check['kind']=='reference'
        implementation = bundle['reference'] if reference else bundle['implementation']
        case = None if check['kind']=='smoke' else bundle['implementation']['known_answer_cases'][check['case']]
        expected_input = bundle['implementation']['smoke_input'] if case is None else case['input']
        if (wire.get('plan_version_id') != plan['version_id'] or wire.get('implementation_id') != bundle['id']
                or wire.get('task_kind') != expected_kind or wire.get('files') != implementation['files']
                or wire.get('input_data') != expected_input):
            raise FrameworkError('preparation_requirement_evidence', 'Check proof belongs to different frozen preparation inputs')
        proof = effects.receipt(identity, job_id=effect['job_id'], request=effect['request'])
        if proof['billing_status'] != 'settled' or proof['result'].get('status') != 'succeeded' or not check.get('passed'):
            raise FrameworkError('preparation_requirement_evidence', 'Pending or failed execution cannot satisfy preparation obligations')
        if proof['result'].get('output') != check.get('output'):
            raise FrameworkError('preparation_requirement_evidence', 'Check output differs from its original receipt')
        evidence[check['check_id']] = {**check, 'raw_id':proof['raw_id'], 'processing_id':proof['processing_id']}
    for item in [*plan['payload']['data'], *bundle['implementation'].get('resource_inputs', [])]:
        resource = resources.get(item['resource_id'])
        if not resource or resource['sha256'] != item['content_hash']:
            raise FrameworkError('resource_changed', item['resource_id'])
        evidence['resource:' + item['resource_id']] = {'resource_id':item['resource_id'], 'sha256':resource['sha256'],
                                                     'consumer':item['consumer']}
    environment_id = bundle['implementation'].get('environment', {}).get('environment_id')
    if environment_id:
        env = store.get(service.conn, environment_id)
        if env: evidence['environment:' + environment_id] = store.public(env)
    for fact in store.values(service.conn, 'preflight_checks', implementation_id=bundle['id']):
        effect = effects.get(fact['effect_id'])
        wire = effect['request'].get('program', {}) if effect else {}
        if (not effect or wire.get('plan_version_id')!=plan['version_id']
                or wire.get('implementation_id')!=bundle['id']
                or store.digest(wire.get('input_data',{}))!=fact['input_sha256']):
            raise FrameworkError('preparation_requirement_evidence','Preflight proof belongs to another binding')
        proof = effects.receipt(fact['effect_id'],job_id=effect['job_id'],request=effect['request'])
        if proof['billing_status']!='settled' or proof['result'].get('status')!='succeeded':
            raise FrameworkError('preparation_requirement_evidence','Preflight proof is not settled success')
        evidence['preflight:' + fact['id']] = store.public(fact)
    return {'preparation_requirements':needs, 'requirement_evidence':evidence}


def verified(review, material):
    needs = material.get('preparation_requirements', [])
    if not needs: return True
    answers = review.get('requirement_results', [])
    expected = {n['requirement_id'] for n in needs}
    if len(answers) != len(expected) or {a.get('requirement_id') for a in answers} != expected: return False
    return all(a.get('verdict') == 'satisfied' and isinstance(a.get('reason'), str) and a['reason'].strip()
               and a.get('evidence_refs') and set(a['evidence_refs']) <= set(material['requirement_evidence']) for a in answers)


def require_ready(service, plan, validation):
    value = projected(service, plan)
    if value is None: return {}
    if value['unclassified_requirements']:
        raise FrameworkError('preparation_requirement_unclassified', 'Designer must explicitly split the retained mixed requirements')
    material = validation.get('requirement_material', {})
    expected = [n for n in value['readiness_requirements'] if n['verification_stage'] == 'preparation']
    if expected != material.get('preparation_requirements', []) or not verified(validation.get('technical_review', {}), material):
        raise FrameworkError('preparation_requirements_open', 'Preparation obligations require independent checks against actual stored facts')
    if expected:
        bundle = service.get(validation['implementation_id'])
        if material != verifier_material(service, plan, bundle, validation['checks']):
            raise FrameworkError('preparation_requirement_evidence','Original verified preparation evidence changed')
    return {'verified_preparation_requirements':[n['requirement_id'] for n in expected],
            'execution_requirements':[n for n in value['readiness_requirements'] if n['verification_stage'] == 'execution']}
