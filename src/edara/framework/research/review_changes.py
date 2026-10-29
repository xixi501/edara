"""Exact field changes and post-review attribution; no scientific verdict inference."""
from ..domain.review_packet import _filter_artifact

PROTOCOL = 'review-field-changes/v1'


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
