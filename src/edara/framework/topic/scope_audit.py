"""Opt-in independent necessity checks; structure never proves scientific necessity."""
from typing import Literal
from pydantic import Field
from ..domain.contracts import Contract, FrameworkError

PROTOCOL = 'minimal-scope-audit/v1'
PLANNER_GUIDANCE = '''
Choose the smallest self-contained research claim faithful to the original request.
Do not add independently measurable outcomes, shifts or populations merely because they
fit a broad word in the scope or a Planner-generated inclusion criterion. Backgrounds
may inspire a focus but do not require covering all their axes. Put separable additions
in optional_extensions; retain explicit user multi-goal requirements. Explain why each
required duty is indispensable to evaluating the minimal claim.
'''
GUIDANCE = '''
Audit the minimum faithful research claim, not the maximal coherent proposal.
Planner inclusion/exclusion criteria, optional extensions, and the expanded proposal itself
are not independent authority for requiring extra outcomes, populations, conditions or tasks.
Decompose each required duty into its separable dimensions. For every dimension report a
scope_checks entry: duty_ref (scope, rq:ID or validation:ID), dimension, necessity
(user_required|minimum_claim|optional), source_refs, reason. Cover scope and every required
question and validation duty. For minimum_claim explain why removing this dimension prevents
a faithful test of the smallest selected claim. Broad words such as reliability or robustness
alone do not require every compatible measurement or distribution shift. Trace necessity to
the original request and the minimal claim; do not first enlarge the claim to justify a duty.
Preserve explicit user multi-goal requirements. Background insight can motivate a chosen
focus without making every possible validation axis mandatory. Mark separable additions
optional and request revision of the required duties. An approve verdict cannot retain any
optional dimension in a required duty. Field completeness is not scientific approval.
'''

class ScopeCheck(Contract):
    duty_ref: str = Field(min_length=1)
    dimension: str = Field(min_length=3)
    necessity: Literal['user_required', 'minimum_claim', 'optional']
    source_refs: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=10)


def required_duties(plan):
    return {'scope', *('rq:'+q for values in plan['required_rq_ids_by_stage'].values() for q in values),
            *('validation:'+v for values in plan['required_validation_ids_by_stage'].values() for v in values)}


def validate(audit, plan):
    required = required_duties(plan)
    directory = set(plan['requirement_basis_inputs']) | set(plan['requirement_basis'])
    covered = set()
    dimensions = set()
    for check in audit.scope_checks:
        if check.duty_ref not in plan['requirement_basis'] or not set(check.source_refs) <= directory:
            raise FrameworkError('startup_scope_audit_invalid', 'Scope audit cites an unknown original input or duty')
        identity = (check.duty_ref, check.dimension)
        if identity in dimensions:
            raise FrameworkError('startup_scope_audit_invalid', 'Duplicate scope dimension')
        dimensions.add(identity); covered.add(check.duty_ref)
        if audit.verdict == 'approve' and check.duty_ref in required and check.necessity == 'optional':
            raise FrameworkError('startup_scope_audit_invalid', 'Approval contradicts an optional dimension in a required duty')
    if not required <= covered:
        raise FrameworkError('startup_scope_audit_invalid', 'Scope audit missed required duties: '+str(sorted(required-covered)))
