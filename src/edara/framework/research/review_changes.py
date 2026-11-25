"""Exact field changes and post-review attribution; no scientific verdict inference."""
from ..domain.review_packet import _filter_artifact
from .preflight import audit_confound_coverage, audit_design_consistency

PROTOCOL = 'review-field-changes/v1'
PRESERVATION_PROTOCOL = 'design-preservation/v1'

_COUPLED_REVISION_MAP = {
    'experiment_plan': {
        'att-02': ('alternative_explanations', 'conditions', 'protocol', 'analysis', 'falsification', 'decision_rules'),
        'bas-01': ('conditions', 'protocol', 'analysis'),
        'bas-02': ('conditions', 'protocol', 'data', 'limitations'),
        'ana-01': ('hypothesis', 'sampling_plan', 'sample_size_rationale', 'analysis', 'decision_rules', 'stop_conditions'),
        'val-02': ('hypothesis', 'falsification', 'decision_rules', 'stop_conditions', 'analysis'),
        'dat-01': ('hypothesis', 'objective', 'limitations'),
    },
    'idea': {
        'att-01': ('mechanism', 'prediction', 'experiment'),
        'att-02': ('mechanism', 'prediction', 'falsifier', 'experiment'),
        'val-02': ('prediction', 'falsifier', 'experiment'),
        'dat-01': ('mechanism', 'prediction', 'evidence_ids'),
    },
    'method': {
        'att-02': ('steps', 'validation', 'risks'),
        'bas-01': ('steps', 'validation'),
        'mea-01': ('steps', 'validation'),
    },
    'proposal': {
        'prb-01': ('problem', 'gap', 'idea', 'rq_coverage'),
        'dat-01': ('idea', 'claims', 'unknowns', 'risks'),
        'ana-02': ('idea', 'method', 'validation', 'risks', 'unknowns'),
    },
}


def changed_paths(before, after, path=''):
    if type(before) is not type(after): return [path]
    if isinstance(before, dict):
        result = []
        for key in sorted(set(before) | set(after)):
            child = path + '/' + key.replace('~', '~0').replace('/', '~1')
            result.extend([child] if key not in before or key not in after else changed_paths(before[key], after[key], child))
        return result
    if isinstance(before, list):
        if len(before) != len(after): return [path]
        return [p for i, (left, right) in enumerate(zip(before, after)) for p in changed_paths(left, right, path+'/'+str(i))]
    return [] if before == after else [path]


def review_context(version, previous, allowed):
    """Only in-scope payloads contribute; prior verdicts and author claims are absent."""
    source = _filter_artifact(version.get('source_payload', version['payload']), allowed)
    current = _filter_artifact(version['payload'], allowed)
    return {'protocol':PROTOCOL, 'base_version_id':previous['version_id'] if previous else None,
            'target_version_id':version['version_id'],
            'source_changed_paths':changed_paths(_filter_artifact(previous.get('source_payload',previous['payload']),allowed),source) if previous else [''],
            'resolved_changed_paths':changed_paths(_filter_artifact(previous['payload'],allowed),current) if previous else [''],
            'interpretation':'Program-computed field differences, not evidence that a scientific change is correct or that prior reviewers agreed.'}


def classify_finding(finding, context):
    refs = finding.get('artifact_refs', [])
    prefix = 'packet:/target/payload'
    if (not context or context.get('protocol') != PROTOCOL or not context.get('base_version_id')
            or not refs or any(not isinstance(r,str) or not r.startswith(prefix+'/') for r in refs)):
        return 'unclassified'
    paths = [r[len(prefix):] for r in refs]
    if any(not changed or p == changed or p.startswith(changed+'/') or changed.startswith(p+'/')
           for p in paths for changed in context['resolved_changed_paths']):
        return 'change_related'
    return 'new_finding_on_unchanged_content'


def recommended_revision_fields(kind, problems=(), preflight=None):
    """Suggest cohesive editable field groups for multi-field scientific repairs."""
    mapping = _COUPLED_REVISION_MAP.get(kind, {})
    fields = []
    seen = set()
    def add(field):
        base = str(field).split('.', 1)[0].split('[', 1)[0]
        if base and base not in seen:
            seen.add(base)
            fields.append(base)
    for problem in problems or ():
        criterion = str(problem.get('criterion') or '').removeprefix('rubric:')
        for field in mapping.get(criterion, ()):
            add(field)
        for feedback in problem.get('feedback') or ():
            for target in feedback.get('artifact_refs') or ():
                if isinstance(target, str) and target.startswith('packet:/target/payload/'):
                    add(target[len('packet:/target/payload/'):].split('/', 1)[0])
    if isinstance(preflight, dict):
        if preflight.get('confound_gaps'):
            for field in mapping.get('att-02', ()):
                add(field)
        if preflight.get('consistency_issues'):
            for item in preflight['consistency_issues']:
                add(item.get('field', ''))
            for field in mapping.get('val-02', ()):
                add(field)
        for item in preflight.get('unverified_entities') or ():
            add(item.get('field', ''))
    return fields


def check_design_preservation(kind, base_payload, candidate_payload, *, allow_scope_change=False, allowed_gap_ids=None):
    """Ensure targeted revisions keep core design anchors and avoid regressions."""
    if not isinstance(base_payload, dict) or not isinstance(candidate_payload, dict):
        return {'protocol': PRESERVATION_PROTOCOL, 'preserved': True, 'removed_anchors': [], 'introduced_regressions': []}
    removed = []
    if kind == 'idea':
        delegated_gaps = set(allowed_gap_ids or ())
        base_gap = base_payload.get('gap_id')
        cand_gap = candidate_payload.get('gap_id')
        if base_gap and cand_gap != base_gap and (not cand_gap or cand_gap not in delegated_gaps):
            removed.append({'field': 'gap_id', 'reason': 'Bound gap_id cannot be dropped during an Idea revision.'})
        if not allow_scope_change and not set(base_payload.get('rq_ids') or ()) <= set(candidate_payload.get('rq_ids') or ()):
            removed.append({'field': 'rq_ids', 'reason': 'Authorized rq_ids were silently narrowed during revision.'})
        if base_payload.get('mechanism_ids') and not candidate_payload.get('mechanism_ids'):
            removed.append({'field': 'mechanism_ids', 'reason': 'Bound mechanism_ids were emptied during revision.'})
        base_exp = base_payload.get('experiment') or {}
        cand_exp = candidate_payload.get('experiment') or {}
        if isinstance(base_exp, dict) and isinstance(cand_exp, dict) and base_exp and cand_exp:
            if not allow_scope_change and base_exp.get('analysis_unit') and cand_exp.get('analysis_unit') != base_exp.get('analysis_unit'):
                removed.append({'field': 'experiment.analysis_unit', 'reason': 'Experiment analysis_unit changed without scope authorization.'})
            base_factors = {f.get('name') for f in base_exp.get('factors') or () if isinstance(f, dict) and f.get('name')}
            cand_factors = {f.get('name') for f in cand_exp.get('factors') or () if isinstance(f, dict) and f.get('name')}
            if not allow_scope_change and not base_factors <= cand_factors:
                removed.append({'field': 'experiment.factors', 'reason': 'Core experimental factors were removed during revision.'})
    elif kind == 'method':
        for field in ('steps', 'validation'):
            if base_payload.get(field) and not candidate_payload.get(field):
                removed.append({'field': field, 'reason': f'Core Method {field} were emptied during revision.'})
    elif kind == 'proposal':
        if not allow_scope_change:
            base_cov = set(base_payload.get('rq_coverage') or {})
            cand_cov = set(candidate_payload.get('rq_coverage') or {})
            if not base_cov <= cand_cov:
                removed.append({'field': 'rq_coverage', 'reason': 'Bound RQ coverage entries were dropped during Proposal revision.'})
        for field in ('method', 'validation'):
            if base_payload.get(field) and not candidate_payload.get(field):
                removed.append({'field': field, 'reason': f'Proposal {field} were emptied during revision.'})
    elif kind == 'experiment_plan':
        if not allow_scope_change and not set(base_payload.get('rq_ids') or ()) <= set(candidate_payload.get('rq_ids') or ()):
            removed.append({'field': 'rq_ids', 'reason': 'Delegated Plan rq_ids cannot be narrowed.'})
        if (not allow_scope_change and base_payload.get('independent_unit')
                and candidate_payload.get('independent_unit') != base_payload.get('independent_unit')):
            removed.append({'field': 'independent_unit', 'reason': 'Plan independent_unit changed without explicit reopening.'})
        if base_payload.get('alternative_explanations') and not candidate_payload.get('alternative_explanations'):
            removed.append({'field': 'alternative_explanations', 'reason': 'Declared alternative_explanations were erased during revision.'})
        if (len(base_payload.get('conditions') or ()) >= 2
                and candidate_payload.get('purpose') in {'exploratory', 'confirmatory'}
                and len(candidate_payload.get('conditions') or ()) < 2):
            removed.append({'field': 'conditions', 'reason': 'Discriminating comparison conditions cannot shrink below 2.'})

    base_sigs = {
        (item['kind'], item.get('field'))
        for item in (*audit_confound_coverage(kind, base_payload), *audit_design_consistency(kind, base_payload))
    }
    regressions = [
        item for item in (*audit_confound_coverage(kind, candidate_payload), *audit_design_consistency(kind, candidate_payload))
        if (item['kind'], item.get('field')) not in base_sigs
    ]
    return {
        'protocol': PRESERVATION_PROTOCOL,
        'preserved': not removed and not regressions,
        'removed_anchors': removed,
        'introduced_regressions': regressions,
    }
