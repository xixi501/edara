"""Bound case-review inputs and provenance, shared by execution and audit."""
from __future__ import annotations

from edara.errors import ArtifactValidationError
from .grouped_measurements import critical_specifications


def validate_plan_revision(payload, inputs, *, read_previous_origin=None):
    """An unchanged definition is feedback, not a new repair qualification."""
    from .grouped_measurements import validate_plan_payload
    from .skill_contracts import canonical_sha256
    content = validate_plan_payload(payload)
    previous = inputs.get('previous_measurement_plan')
    same_context = previous is not None and all(
        previous[name+'_sha256'] == canonical_sha256(inputs[name])
        for name in ('execution_card','experiment_plan','method','resource_summary'))
    if same_context:
        same_origin = previous['design_origin_sha256'] == canonical_sha256(inputs['design_origin'])
        if not same_origin and read_previous_origin is not None:
            from .experiment_input import ADOPTION_SCHEMA
            old = read_previous_origin(previous['design_origin_sha256'])
            current = inputs['design_origin']
            # A new adoption receipt does not change its bound scientific materials.
            same_origin = (old.get('schema_version') == current.get('schema_version') == ADOPTION_SCHEMA
                and old['mapping'] == current['mapping']
                and old['original_review_sha256'] == current['original_review_sha256'])
        same_context = same_origin
    if same_context and content == previous['payload']:
        raise ArtifactValidationError(
            'Measurement revision has no content change: it repeats the bound previous plan. '
            'Changing its identity cannot resolve the supplied review/checker problems. '
            'Keep the previous plan, review and implementation. Policy may request case re-review, '
            'repair the checker, or choose a concrete definition change; do not invent a change just to retry.')
    return content


def all_parts(inputs):
    return ([] if 'definition_review' in inputs else ['design']) + sorted(critical_specifications(inputs['measurement_plan']['payload']))


def failure_context(checker, review, read_bytes):
    cases = {case['case_id']: case for case in review['validation_cases']}
    failures = []
    for run in checker['validation_runs']:
        if run['comparison']['valid']:
            continue
        case = cases[run['case_id']]
        failures.append(dict(case=case, comparison=run['comparison'],
            exit_code=run['operation']['result']['exit_code'],
            records=[dict(path=r['path'], content=read_bytes(r['object_ref']['sha256']).decode('utf-8', errors='replace'))
                     for r in run['records'] if r['path'] in {'stderr.log','outputs/recomputed.json'}]))
    return failures


def qualification_problem(call, read):
    """Read an explicitly selected checker-review or verification problem."""
    sha=call['inputs'].get('qualification_issue_sha256','0'*64)
    if sha=='0'*64:
        return None
    from .experiment_qualification import CHECKER_REVIEW_SCHEMA,validate_checker_review
    from .experiment_checker import validate_verification
    value=read(sha)
    if value.get('schema_version')==CHECKER_REVIEW_SCHEMA:
        validate_checker_review(value)
        rejected=value['verdict']!='accepted'
    else:
        validate_verification(value)
        rejected=not value['comparison']['valid']
    if not rejected:
        raise ArtifactValidationError('Selected qualification has no unresolved issue.')
    plan_sha=call['inputs'].get('measurement_plan_sha256')
    if plan_sha is not None and value['measurement_plan_sha256']!=plan_sha:
        raise ArtifactValidationError('Qualification issue belongs to another definition.')
    return value


def qualification_case_failures(problem, checker, review):
    """Distinguish a review objection from an observed known-answer mismatch."""
    from .skill_contracts import canonical_sha256
    from .experiment_qualification import CHECKER_REVIEW_SCHEMA
    source=canonical_sha256(problem)
    if problem['checker_sha256']!=canonical_sha256(checker) or checker['measurement_review_sha256']!=canonical_sha256(review):
        raise ArtifactValidationError('Case re-review source differs from the checked script and cases.')
    if problem['schema_version']==CHECKER_REVIEW_SCHEMA:
        affected=set(problem['review_parts'][-1]['case_ids'])
        details=dict(kind='independent_checker_review',issues=problem['issues'],rationale=problem['rationale'])
    else:
        failed={(r['metric'],r['component']) for r in problem['comparison']['checks'] if r['status'] in {'invalid','mismatch'}}
        affected={case['case_id'] for case in review['validation_cases'] if any(
            (row['metric'],row['component']) in failed for row in case['expected_measurements'])}
        if not affected:
            # A program failure alone provides no evidence that reference cases are wrong.
            raise ArtifactValidationError('Verification has no numerical case issue; repair the checker program first.')
        details=dict(kind='formal_comparison_dispute',comparison=problem['comparison'])
    return [dict(case=case,comparison=dict(valid=False,checks=[],errors=[],diagnostics=[dict(
        problem_id='qualification-'+canonical_sha256(dict(source=source,case=case['case_id'])),
        kind=details['kind'],source_ref=source,details=details)]),exit_code=None,records=[])
        for case in review['validation_cases'] if case['case_id'] in affected]


def retained_parts(inputs):
    previous = inputs.get('previous_case_review')
    if previous is None:
        return {}
    parts = all_parts(inputs)
    affected = {int(row['case']['case_id'].split(':',1)[0].removeprefix('part-'))
                for row in inputs['case_failures']}
    retained = {}
    for index, part in enumerate(parts):
        # Design is checked again so a bad definition can return to the Proposer.
        if part == 'design' or index in affected:
            continue
        prefix = f'part-{index}:'
        cases = [dict(c, case_id=c['case_id'][len(prefix):])
                 for c in previous['validation_cases'] if c['case_id'].startswith(prefix)]
        retained[part] = dict(verdict='accepted', issues=[], validation_cases=cases, dispositions=[])
    return retained


def active_parts(inputs):
    retained = retained_parts(inputs)
    return [part for part in all_parts(inputs) if part not in retained]


def part_failures(inputs, part):
    failures = inputs.get('case_failures', [])
    if part == 'design':
        return failures
    index = all_parts(inputs).index(part)
    return [r for r in failures if r['case']['case_id'].startswith(f'part-{index}:')]


def validate_dispositions(payload, inputs, part):
    rows = payload.get('dispositions')
    if not isinstance(rows, list):
        raise ArtifactValidationError('Case review requires explicit dispositions.')
    if part=='design' and payload['verdict']=='accepted' and rows:
        raise ArtifactValidationError('Accepted design review leaves case dispositions to their calculation parts.')
    allowed = {d['problem_id'] for f in part_failures(inputs,part)
               for d in f['comparison'].get('diagnostics',[])}
    if rows and not allowed:
        raise ArtifactValidationError(
            f'Review part {part} has no bound case failures: return dispositions=[]. '
            'Output-correction feedback IDs are not case problem IDs; correct the output fields without adding dispositions.')
    seen = set()
    for index, row in enumerate(rows):
        if isinstance(row,dict) and isinstance(row.get('problem_id'),str) and row['problem_id'] not in allowed:
            raise ArtifactValidationError(
                f'Review part {part} dispositions[{index}].problem_id={row["problem_id"]!r} is not a bound case problem. '
                f'Allowed case problem IDs: {sorted(allowed)!r}. Output-correction feedback IDs are not case problem IDs.')
        if (not isinstance(row,dict) or set(row) != {'problem_id','action','reason'}
                or row['problem_id'] not in allowed or row['problem_id'] in seen
                or row['action'] not in {'case_corrected','checker_defect','measurement_revision','design_revision'}
                or not isinstance(row['reason'],str) or not row['reason'].strip()):
            raise ArtifactValidationError(
                f'Review part {part} dispositions[{index}] must contain exactly problem_id, action and a nonempty reason; '
                'use each bound case problem once and a declared action.')
        seen.add(row['problem_id'])
        required = {'measurement_revision':'revision_required', 'design_revision':'design_revision_required'}.get(row['action'])
        if required is not None and payload['verdict'] != required:
            raise ArtifactValidationError('A definition/design revision cannot preserve acceptance.')
    if part != 'design' and seen != allowed:
        raise ArtifactValidationError('Case review omitted a bound failure disposition.')


def part_sources(inputs, receipts):
    """Retained parts reference the prior review, never invent fresh model calls."""
    active = active_parts(inputs)
    if len(receipts) > len(active):
        raise ArtifactValidationError('Extra case-review receipt.')
    fresh = dict(zip(active,receipts))
    previous = inputs.get('previous_case_review')
    result = []
    old = {s['part']:s for s in previous['part_sources']} if previous else {}
    for part in all_parts(inputs):
        if part in fresh:
            result.append(dict(part=part, source_review_sha256=None, receipt_sha256=fresh[part]))
        elif part in retained_parts(inputs):
            result.append(dict(part=part, source_review_sha256=inputs['previous_case_review_sha256'],
                               receipt_sha256=old[part]['receipt_sha256']))
    return result


def checker_repair_allowed(executions, current, read):
    """Three attempts without resolving a concrete error restrict only this route."""
    from .contracts import canonical_json_bytes
    def evidence(execution):
        checker=read(execution['skill_result']['outputs']['checker_sha256'])
        plan=read(checker['measurement_plan_sha256'])
        review=read(checker['measurement_review_sha256'])
        cases=[{k:v for k,v in case.items() if k not in {'case_id','explanation'}} for case in review['validation_cases']]
        signature=canonical_json_bytes(dict(plan=plan['payload'],cases=sorted(cases,key=canonical_json_bytes)))
        problems={d['problem_id'] for run in checker['validation_runs'] for d in run['comparison'].get('diagnostics',[])}
        return signature,problems
    signature,_=evidence(current)
    seen=set();streak=0;previous=None
    for execution in [*executions,current]:
        call=execution['skill_invocation']
        if (call['capability_id']!='experiment.checker.generate' or call['invocation_id'] in seen
                or execution['skill_result']['status']!='completed'):
            continue
        seen.add(call['invocation_id'])
        candidate,problems=evidence(execution)
        if candidate!=signature:
            continue
        if not problems:
            streak=0
        elif previous is not None and problems < previous:
            streak=0
        else:
            streak+=1
        previous=problems
    return streak<3
