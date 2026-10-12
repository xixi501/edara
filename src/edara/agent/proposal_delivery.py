"""A reviewed research design is a deliverable, never an executed experiment."""
import json
from copy import deepcopy

from edara.errors import ArtifactValidationError
from . import proposal_contracts as pc
from . import proposal_conditions as conditions
from .store_v2 import ObjectRef, StateRef, StateStoreError

PLAN = 'edara.research-proposal-plan/v1'
COMPLETION = 'edara.research-proposal-completion/v1'
PLAN_V2 = 'edara.research-proposal-plan/v2'
COMPLETION_V2 = 'edara.research-proposal-completion/v2'
TEXT_FIELDS = {'research_question', 'claim', 'development_split', 'analysis_plan',
               'resource_budget', 'success_rule', 'failure_interpretation', 'inconclusive_interpretation'}
LIST_FIELDS = {'baselines', 'ablations', 'independent_variables', 'dependent_variables',
               'control_variables', 'metrics', 'procedures', 'stop_conditions', 'unknowns'}
PAYLOAD_FIELDS = TEXT_FIELDS | LIST_FIELDS | {'condition_tests'}
PAYLOAD_FIELDS_V2 = PAYLOAD_FIELDS | {'interaction_tests'}
MATERIALS = {'anchor', 'candidates', 'comparison', 'candidate', 'method',
             'experiment_plan', 'issue_ledger', 'evidence_view'}


def enabled(view):
    root = view.get('task', 'root')
    if root is None:
        return False
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    return (config.get('condition_aware_proposal', {}).get('delivery') == 'research_proposal'
            and config.get('control', {}).get('target') == 'proposal-prefix')


def validate_plan(value):
    schema = value.get('schema_version') if isinstance(value, dict) else None
    extra = {'interaction_tests', 'comparison_sha256'} if schema == PLAN_V2 else set()
    raw = pc._exact(value, PAYLOAD_FIELDS | extra | {'schema_version', 'plan_id', 'candidate_sha256',
        'method_sha256', 'evidence_view_sha256', 'experiment_status'}, 'Research proposal plan')
    if raw['schema_version'] not in {PLAN, PLAN_V2} or raw['experiment_status'] != 'not_run':
        raise ArtifactValidationError('A research proposal plan cannot claim experiment execution.')
    for key in ('candidate_sha256', 'method_sha256', 'evidence_view_sha256'):
        pc._sha(raw[key], 'Research plan ' + key)
    for key in TEXT_FIELDS:
        pc._text(raw[key], 'Research plan ' + key)
    for key in LIST_FIELDS:
        pc._texts(raw[key], 'Research plan ' + key, allow_empty=key in {'unknowns', 'ablations'})
    if not isinstance(raw['condition_tests'], list) or not raw['condition_tests']:
        raise ArtifactValidationError('Research plan must address its adopted conditions.')
    ids = []
    for test in raw['condition_tests']:
        pc._exact(test, {'use_id', 'test', 'supports', 'falsifies', 'inconclusive'}, 'Condition test')
        ids.append(pc._identifier(test['use_id'], 'Tested material use'))
        for key in ('test', 'supports', 'falsifies', 'inconclusive'):
            pc._text(test[key], 'Condition test ' + key)
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError('Research plan repeats a condition test.')
    if schema == PLAN_V2:
        pc._sha(raw['comparison_sha256'], 'Research plan comparison')
        if not isinstance(raw['interaction_tests'], list):
            raise ArtifactValidationError('Research plan interaction tests must be a list.')
        pairs = []
        for test in raw['interaction_tests']:
            pc._exact(test, {'from_use_id', 'to_use_id', 'test', 'supports', 'falsifies', 'inconclusive'}, 'Interaction test')
            pair = (test['from_use_id'], test['to_use_id'])
            for endpoint in pair:
                pc._identifier(endpoint, 'Tested interaction endpoint')
            if pair[0] == pair[1]:
                raise ArtifactValidationError('Interaction test requires distinct uses.')
            pairs.append(pair)
            for key in ('test', 'supports', 'falsifies', 'inconclusive'):
                pc._text(test[key], 'Interaction test ' + key)
        if len(pairs) != len(set(pairs)):
            raise ArtifactValidationError('Research plan repeats an interaction test.')
    return pc._content_bound(deepcopy(raw), id_field='plan_id', prefix='research-proposal-plan')


def build_plan(*, schema_version=PLAN, **fields):
    body = dict(fields, schema_version=schema_version, experiment_status='not_run')
    return validate_plan(dict(body, plan_id=pc._derived('research-proposal-plan', body)))


def bind_plan(plan, *, candidate, method, evidence_view, comparison=None):
    plan = validate_plan(plan)
    candidate = conditions.validate_candidate(candidate)
    method = pc.validate_method_design(method)
    pc.validate_proposal_evidence_view(evidence_view)
    from .proposal_skills import _validate_design_chain
    _validate_design_chain(candidate=candidate, method=method, experiment=plan, evidence_view=evidence_view)
    if candidate['status'] != 'selected' or plan['evidence_view_sha256'] != pc._digest(evidence_view):
        raise ArtifactValidationError('Research plan requires the selected candidate and current Evidence.')
    if {row['use_id'] for row in plan['condition_tests']} != {row['use_id'] for row in candidate['material_uses']}:
        raise ArtifactValidationError('Research plan omitted a selected mechanism condition.')
    if plan['schema_version'] == PLAN_V2:
        comparison = conditions.validate_comparison(comparison)
        if (candidate['schema_version'] != conditions.CANDIDATE_V3
                or comparison['schema_version'] != conditions.COMPARISON_V2
                or comparison['outcome'] != 'selected'
                or pc._digest(comparison) != plan['comparison_sha256']
                or comparison['evidence_view_sha256'] != pc._digest(evidence_view)
                or comparison['selected_candidate_id'] != candidate['parent_candidate_id']):
            raise ArtifactValidationError('Research plan must bind the actual selected composition comparison.')
        assessment = next(row for row in comparison['assessments']
                          if row['candidate_id'] == comparison['selected_candidate_id'])
        conditions.bind_interaction_checks(assessment['interaction_checks'], candidate=candidate, evidence_view=evidence_view)
        expected = {(row['from_use_id'], row['to_use_id']) for row in assessment['interaction_checks']
                    if row['status'] != 'no_interaction'}
        actual = {(row['from_use_id'], row['to_use_id']) for row in plan['interaction_tests']}
        if actual != expected:
            raise ArtifactValidationError('Research plan must test the independently checked interactions, including author omissions.')
    elif candidate['schema_version'] == conditions.CANDIDATE_V3:
        raise ArtifactValidationError('Composition candidates require a versioned composition plan.')
    return plan


def validate_completion(value):
    pc._exact(value, {'schema_version', 'source_state_ref', 'material_refs', 'verdict',
        'review_status', 'experiment_status'}, 'Research proposal completion')
    if (value['schema_version'] not in {COMPLETION, COMPLETION_V2} or value['verdict'] != 'research_proposal_reviewed'
            or value['review_status'] not in {'accepted', 'open_issues'} or value['experiment_status'] != 'not_run'):
        raise StateStoreError('Research proposal completion cannot assert executed or accepted science.')
    state = StateRef.parse(value['source_state_ref'])
    if set(value['material_refs']) != MATERIALS:
        raise StateStoreError('Research proposal completion omitted its decision provenance.')
    for key, reference in value['material_refs'].items():
        ref = ObjectRef.parse(reference)
        if ref.kind != 'research_artifact' or ref.run_id != state.run_id:
            raise StateStoreError('Research proposal completion crossed run boundaries.')
    return deepcopy(value)


def read_selection(read, comparison_sha256, *, candidate, evidence_view, rubrics):
    comparison = conditions.validate_comparison(read(comparison_sha256))
    if pc._digest(comparison) != comparison_sha256:
        raise StateStoreError('Selection record differs from its bound hash.')
    candidates = conditions.validate_set(read(comparison['hypothesis_set_sha256']))
    anchor = conditions.validate_anchor(read(candidates['anchor_sha256']))
    from .proposal_condition_runtime import comparison_parent
    parents = comparison_parent(read, candidates, comparison.get('previous_comparison_sha256') or pc.ZERO_SHA256)
    conditions.bind_comparison(comparison, candidates=candidates, anchor=anchor,
                               evidence_view=evidence_view, rubrics=rubrics, **parents)
    if comparison['outcome'] != 'selected' or candidate['status'] != 'selected' or candidate['parent_candidate_id'] != comparison['selected_candidate_id']:
        raise StateStoreError('Downstream design must consume the actual selected candidate.')
    original = next(c for c in candidates['candidates'] if c['candidate_id'] == comparison['selected_candidate_id'])
    changing = {'candidate_id', 'revision', 'parent_candidate_id', 'status', 'trigger_reason'}
    if any(candidate[k] != original[k] for k in candidate if k not in changing):
        raise StateStoreError('Selection changed the scientific candidate after comparison.')
    return comparison


def derive_completion(view):
    """Use the actual active skills and independent Review, including its failures."""
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .proposal_skills import DESIGN_REVIEW_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY
    from .completion_checks import validate_review_causality
    from .native_proposal_state import derive_native_evidence_view
    from .proposal_rubrics import effective as frozen_from_view
    if not enabled(view):
        raise StateStoreError('Research proposal delivery was not part of this frozen task.')
    graph = read_plan(view)
    nodes = {n['node_id']: n for n in graph['nodes']}
    executions = [e for e in read_skill_executions(view)
        if nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified'
        and e['skill_result']['status'] == 'completed']
    reviews = [e for e in executions if e['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY]
    if not reviews:
        from .run_control import CompletionMaterialsUnavailable
        raise CompletionMaterialsUnavailable('Research proposal delivery requires a committed independent Review.')
    review = reviews[-1]
    inputs = review['skill_invocation']['inputs']
    hashes = {key: inputs[key + '_sha256'] for key in ('candidate', 'method', 'experiment_plan', 'evidence_view')}
    hashes['issue_ledger'] = review['skill_result']['outputs']['ledger_sha256']
    def read(sha):
        ref = view.reference('research_artifacts', sha)
        if ref is None:
            raise StateStoreError('Research proposal delivery lacks an active artifact.')
        return view.read_object(ref)
    candidate, method, plan, evidence = (read(hashes[k]) for k in ('candidate', 'method', 'experiment_plan', 'evidence_view'))
    selections = [e for e in executions if e['skill_invocation']['capability_id'] == HYPOTHESIS_SELECT_CAPABILITY
        and e['skill_result']['outputs'].get('selected_candidate_sha256') == hashes['candidate']]
    if len(selections) != 1:
        raise StateStoreError('Research proposal delivery needs one actual selected candidate decision.')
    selection = selections[0]
    hashes['comparison'] = selection['skill_result']['outputs']['comparison_sha256']
    if inputs.get('comparison_sha256') != hashes['comparison']:
        raise StateStoreError('Research proposal Review did not consume the selected condition checks.')
    comparison = conditions.validate_comparison(read(hashes['comparison']))
    hashes['candidates'] = comparison['hypothesis_set_sha256']
    candidates = conditions.validate_set(read(hashes['candidates']))
    hashes['anchor'] = candidates['anchor_sha256']
    anchor = conditions.validate_anchor(read(hashes['anchor']))
    read_selection(read, hashes['comparison'], candidate=candidate, evidence_view=evidence,
        rubrics=frozen_from_view(view)['specification'])
    bind_plan(plan, candidate=candidate, method=method, evidence_view=evidence, comparison=comparison)
    from .condition_aware_proposal import composition_enabled
    if (plan['schema_version'] == PLAN_V2) != composition_enabled(view):
        raise StateStoreError('Research plan contract differs from the frozen delivery profile.')
    if comparison['outcome'] != 'selected' or candidate['parent_candidate_id'] != comparison['selected_candidate_id']:
        raise StateStoreError('Delivered candidate is not the independently selected source.')
    original = next(c for c in candidates['candidates'] if c['candidate_id'] == comparison['selected_candidate_id'])
    changing = {'candidate_id', 'revision', 'parent_candidate_id', 'status', 'trigger_reason'}
    if any(candidate[k] != original[k] for k in candidate if k not in changing):
        raise StateStoreError('Selection changed the scientific candidate after comparison.')
    if evidence != derive_native_evidence_view(view, evidence['completion_ref'], source_state_ref=evidence['source_state_ref']):
        raise StateStoreError('Research proposal delivery uses stale Evidence.')
    ledger = pc.validate_proposal_issue_ledger(read(hashes['issue_ledger']))
    if ledger['candidate_sha256'] != hashes['candidate']:
        raise StateStoreError('Research proposal Review assessed another candidate.')
    validate_review_causality(plan=graph, executions=executions,
        attempts=[view.read_object(ref) for _, ref in view.references('action_attempts')],
        review=ledger, review_sha256=hashes['issue_ledger'],
        receipt=read(ledger['reviewer_receipt_sha256']), capability=DESIGN_REVIEW_CAPABILITY,
        output_name='ledger_sha256', state_view=view)
    return validate_completion(dict(schema_version=COMPLETION_V2 if plan['schema_version'] == PLAN_V2 else COMPLETION,
        source_state_ref=view.state_ref.as_dict(),
        material_refs={key: view.reference('research_artifacts', sha).as_dict() for key, sha in hashes.items()},
        verdict='research_proposal_reviewed', review_status='open_issues' if any(i['status'] == 'open' for i in ledger['issues']) else 'accepted',
        experiment_status='not_run'))


def load_packet(view):
    """Only the active source-bound delivery can enter benchmark export."""
    completion = derive_completion(view)
    materials = {key: view.read_object(ObjectRef.parse(ref)) for key, ref in completion['material_refs'].items()}
    if any(pc._digest(materials[key]) != ref['sha256'] for key, ref in completion['material_refs'].items()):
        raise StateStoreError('Delivered research material differs from its source reference.')
    return dict(completion=completion, materials=materials, state_ref=view.state_ref.as_dict())


def validate_author_request(view, prepared, request):
    """Check the actual prospective-plan request at the native journal boundary."""
    from .proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
    call = prepared['invocation']
    if call['capability_id'] != EXPERIMENT_DESIGN_CAPABILITY or not enabled(view):
        return False
    from .output_context import scientific_prompt
    from .research_workspace_v2 import ResearchArtifactReadView
    from .proposal_evidence_v5 import model_input, verify_sources
    from . import proposal_rubrics as rubrics
    from .proposal_rubrics_native import author_coverage
    source = view.at(StateRef.parse(call['source_state_ref']))
    read = ResearchArtifactReadView(source).read_json
    inputs = call['inputs']
    evidence = verify_sources(read(inputs['evidence_view_sha256']), source.read_object)
    candidate, method = (read(inputs[k + '_sha256']) for k in ('candidate', 'method'))
    comparison = read_selection(read, inputs['comparison_sha256'], candidate=candidate,
        evidence_view=evidence, rubrics=rubrics.effective(source)['specification'])
    expected = dict(candidate=candidate, method=method, evidence_view=model_input(evidence), comparison=comparison)
    body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
    if (body.get('operation') != 'design_research_plan' or body.get('inputs') != expected
            or body.get('proposal_rubrics') != rubrics.stage_view(rubrics.effective(source), 'experiment')
            or body.get('upstream_coverage') != author_coverage(view, call, dict(candidate=candidate, method=method))):
        raise StateStoreError('Research plan request changed its selected materials or frozen standard.')
    return True


def validate_author_execution(view, batch, call, done):
    """Rebuild the plan from its consumed response, preserving author coverage."""
    from .proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
    if call['capability_id'] != EXPERIMENT_DESIGN_CAPABILITY or done['status'] != 'completed' or not enabled(view):
        return False
    from . import proposal_rubrics as rubrics
    from .proposal_rubrics_native import consumed_payloads
    from .proposal_evidence_v5 import verify_sources
    refs = {r.sha256: r for _, r in view.references('research_artifacts')}
    refs.update({r.sha256: r for r in batch.audit_refs if r.kind == 'research_artifact'})
    refs.update({u.key: u.value for u in batch.updates if u.collection == 'research_artifacts'})
    def read(key):
        if key not in refs:
            raise StateStoreError('Research plan lost a bound input or output.')
        return view.read_object(refs[key])
    outputs = [read(key) for key in done['output_artifact_sha256']]
    alignments = [value for value in outputs if value['schema_version'] == rubrics.ALIGNMENT]
    if len(alignments) != 1:
        raise StateStoreError('Research plan requires one actual author alignment.')
    alignment = alignments[0]
    if alignment['model_receipt_sha256'] not in done['output_artifact_sha256']:
        raise StateStoreError('Research plan omitted its actual model receipt.')
    receipt = read(alignment['model_receipt_sha256'])
    answers = consumed_payloads(view, batch, call, receipt)
    if len(answers) != 1:
        raise StateStoreError('Research plan requires one actual consumed response.')
    inputs = call['inputs']
    evidence = verify_sources(read(inputs['evidence_view_sha256']), view.read_object)
    payload, rows = rubrics.unpack_author(answers[0], evidence_ids=[r['evidence_id'] for r in evidence['evidence']])
    from .condition_aware_proposal import composition_enabled
    composition = composition_enabled(view)
    pc._exact(payload, PAYLOAD_FIELDS_V2 if composition else PAYLOAD_FIELDS, 'Research plan response')
    expected = build_plan(schema_version=PLAN_V2 if composition else PLAN,
        **({'comparison_sha256': inputs['comparison_sha256']} if composition else {}),
        **payload, candidate_sha256=inputs['candidate_sha256'],
        method_sha256=inputs['method_sha256'], evidence_view_sha256=inputs['evidence_view_sha256'])
    candidate, method = (read(inputs[k + '_sha256']) for k in ('candidate', 'method'))
    comparison = read_selection(read, inputs['comparison_sha256'], candidate=candidate,
        evidence_view=evidence, rubrics=rubrics.effective(view)['specification'])
    bind_plan(expected, candidate=candidate, method=method, evidence_view=evidence, comparison=comparison)
    if read(done['outputs']['experiment_plan_sha256']) != expected or alignment['rows'] != rows:
        raise StateStoreError('Research plan changed the actual authored design or coverage.')
    rubrics.verify_alignment(alignment, stage=rubrics.stage_view(rubrics.effective(view), 'experiment'),
        artifact=expected, payload=payload, evidence_view=evidence, receipt=receipt)
    return True
