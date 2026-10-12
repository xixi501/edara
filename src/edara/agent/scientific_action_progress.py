"""Exclude a repeated scientific action while keeping alternative routes open."""
from .skill_contracts import canonical_sha256 as digest
from .research_work_policy import effective, full_input

CAPABILITIES = {'proposal.design.review', 'proposal.design.revise', 'evidence.statement.extract'}


def statement_progress_enabled(view):
    # Saved Policy menus and historical executions use their original sources.
    from .runtime import package_sources
    return getattr(view, 'source_manifest', {}).get('package_sources', {}).get(
        'agent/scientific_action_progress.py') in {
            package_sources()['agent/scientific_action_progress.py'],
            'd9396bd45228766006fdccc18951248f22794db29b019c2a827d8fb3f68895f6',
        }


def _reusable_statement(view, call, result, spec_sha):
    """Only reuse the same contract's still-current completed extraction."""
    from .plan_state import read_plan
    plan = read_plan(view)
    nodes = {} if plan is None else {n['node_id']: n for n in plan['nodes']}
    node = nodes.get(call['plan_node_id'])
    return (result['status'] == 'completed' and call['skill_spec_sha256'] == spec_sha
        and node is not None and node['state'] == 'verified'
        and all(nodes[key]['state'] == 'verified' for key in node['dependencies'])
        and all(view.reference('research_artifacts', sha) is not None
                for sha in result['output_artifact_sha256']))


def scientific_material(value):
    """Ignore provenance and response prose, preserving scientific field values."""
    if isinstance(value, list):
        return [scientific_material(v) for v in value]
    if not isinstance(value, dict):
        return value
    wrappers = {'schema_version', 'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256',
        'reviewer_receipt_sha256', 'review_sha256', 'reason', 'responses',
        'candidate_id', 'method_id', 'experiment_plan_id', 'candidate_sha256', 'method_sha256', 'evidence_view_sha256'}
    return {k: scientific_material(v) for k, v in value.items()
        if k not in wrappers}


def signature(view, capability, inputs, *, exact_need=False):
    if capability == 'evidence.statement.extract':
        gap_sha = inputs.get('evidence_gap_sha256')
        gap = None if gap_sha in {None, '0'*64} else view.get('research_artifacts', gap_sha)
        bindings = {k:v for k,v in inputs.items() if k != 'evidence_gap_sha256'}
        if gap is not None:
            bindings['evidence_gap'] = {k:gap[k] for k in ('atom_id', 'required_relation', 'status')}
            if exact_need:
                bindings['evidence_gap']['description'] = gap['description']
        return dict(capability=capability, materials=bindings)
    bindings = {}
    for key in ('candidate_sha256', 'method_sha256', 'experiment_plan_sha256'):
        if key in inputs:
            bindings[key] = scientific_material(view.get('research_artifacts', inputs[key]))
    if 'evidence_view_sha256' in inputs:
        from .proposal_w06 import _evidence_facts
        bindings['source_facts'] = sorted(_evidence_facts(view, inputs['evidence_view_sha256']))
    if 'ledger_sha256' in inputs:
        ledger = view.get('research_artifacts', inputs['ledger_sha256'])
        bindings['obligations'] = sorted({digest({k: issue[k] for k in (
            'rule_id','failure_class','owner_path','target_paths','evidence_ids') if k in issue})
            for issue in ledger['issues'] if issue['status'] == 'open'})
    return dict(capability=capability, strategy=inputs.get('strategy_code'), materials=bindings)


def repeated(view, capability, inputs, *, invocation=None):
    if capability not in CAPABILITIES:
        return None
    if capability in {'proposal.design.review', 'proposal.design.revise'}:
        from .scientific_dialogue import enabled
        if enabled(view):
            from .proposal_final_adjudication import terminal_review, allowed_terminal_review
            prior=terminal_review(view, inputs)
            if prior is not None:return prior
            if capability=='proposal.design.review' and allowed_terminal_review(view, inputs):
                return None
    if not full_input(effective(view, invocation)):
        return None
    if capability == 'evidence.statement.extract' and not statement_progress_enabled(view):
        return None
    from .execution_state import read_skill_executions
    spec_sha = None
    if capability == 'evidence.statement.extract':
        from .condition_aware_proposal import composition_enabled
        if composition_enabled(view):
            from .stage_checkpoints import effective_skill_specs
            spec_sha = (invocation['skill_spec_sha256'] if invocation is not None else
                digest(next(s for s in effective_skill_specs(view) if s['capability_id'] == capability)))
    current = signature(view, capability, inputs, exact_need=spec_sha is not None)
    for execution in reversed(read_skill_executions(view)):
        call, result = execution['skill_invocation'], execution['skill_result']
        if call['capability_id'] != capability or (result['status'] != 'completed'
                and result.get('reason_code') != 'proposal_scientific_revision_required'):
            continue
        if capability == 'proposal.design.review' and result['outputs'].get('accepted') is not False:
            continue
        if spec_sha is not None and not _reusable_statement(view, call, result, spec_sha):
            continue
        if signature(view, capability, call['inputs'], exact_need=spec_sha is not None) == current:
            return dict(source_invocation_id=call['invocation_id'], action_signature_sha256=digest(current),
                reason='The same scientific action already used these materials and obligations.')
    return None


EXCLUSION_SCHEMA = 'edara.scientific-action-exclusion/v1'


def exclusion(invocation, prior):
    return dict(schema_version=EXCLUSION_SCHEMA, invocation_id=invocation['invocation_id'],
        source_state_ref=invocation['source_state_ref'], executed=False, **prior)


def validate_exclusion(value):
    from .store_v2 import StateRef, StateStoreError
    if (not isinstance(value,dict) or set(value) != {'schema_version','invocation_id','source_state_ref',
            'executed','source_invocation_id','action_signature_sha256','reason'}
            or value['schema_version'] != EXCLUSION_SCHEMA or value['executed'] is not False
            or not all(isinstance(value[k],str) and value[k] for k in ('invocation_id','source_invocation_id','reason'))
            or len(value['action_signature_sha256']) != 64):
        raise StateStoreError('Scientific action exclusion fields differ.')
    StateRef.parse(value['source_state_ref'])
    return value
