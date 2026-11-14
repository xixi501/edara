"""Opt-in independent necessity checks; structure never proves scientific necessity."""
from typing import Literal
from pydantic import Field
from ..domain.contracts import Contract, FrameworkError

PROTOCOL = 'minimal-scope-audit/v1'
CLAIM_BOUND_PROTOCOL = 'minimal-scope-audit/v2'
PROTOCOLS = (PROTOCOL, CLAIM_BOUND_PROTOCOL)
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
(user_required|minimum_claim|optional), source_refs, reason. For source_refs, cite upstream
provenance keys from plan.requirement_basis_inputs (user_topic, user_constraints:N, or a seed
reference_id) or distinct upstream plan.requirement_basis keys tracing to them; never include
duty_ref itself in source_refs. Cover scope and every required
question and validation duty. For minimum_claim explain why removing this dimension prevents
a faithful test of the smallest selected claim. Broad words such as reliability or robustness
alone do not require every compatible measurement or distribution shift. Trace necessity to
the original request and the minimal claim; do not first enlarge the claim to justify a duty.
Preserve explicit user multi-goal requirements. Background insight can motivate a chosen
focus without making every possible validation axis mandatory. Mark separable additions
optional and request revision of the required duties. An approve verdict cannot retain any
optional dimension in a required duty. Field completeness is not scientific approval.
'''

CLAIM_BOUND_PLANNER_GUIDANCE = '''
Choose one open, minimal question the candidates can answer with a concrete, testable prediction.
Formulate rq-1 around one core manipulated or studied factor and one primary outcome under fixed
background conditions; do not bind a background condition (such as dataset regime or budget) into
a multi-factor interaction or ratio inside rq-1 unless the user explicitly asked to vary both.
Keep separable outcomes, populations, efficiency dimensions, and variation of a fixed condition
out of that question unless the user explicitly requests them. Put all separable additions and
optional secondary descriptors exclusively in optional_extensions; never leave optional dimensions
or clauses such as "may optionally be reported" inside problem_scope or required questions.
Preserve explicit additional user objectives as separate questions with exact user provenance and
required stage references. Treat validation_requirements as design suggestions. The chosen Idea's
mechanism and prediction will determine which comparisons, measures, and controls Method and Plan
need. A background condition can define a fixed setting without requiring an additional study of
its effects.
'''

CLAIM_BOUND_AUDIT_GUIDANCE = '''
Judge the primary question against the original request before evaluating any proposed tests.
Inspect every variable and relational phrase ("relative to", "across regimes", "jointly with")
inside rq-1 itself: if rq-1 turns a background condition into a second varying factor alongside the
main factor when one fixed condition would still fulfill the request, return verdict="revise" so
rq-1 isolates a single primary factor.
Ask whether a narrower claim under one fixed condition could still fulfill that request. A seed
can motivate a focus without making its other outcomes or factors indispensable. Reject bundled
claims when the user's request can be answered without the additional commitments. Keep every
explicit user objective in scope and verify each required secondary question directly against the
user's words. A quotation that merely mentions the topic is insufficient.
Never cite duty_ref in its own source_refs (for example, a scope check cites user_topic,
user_constraints:N, or a seed reference_id rather than "scope"; an rq:rq-1 check cites scope
or original inputs rather than "rq:rq-1"); every required duty check must trace back to
plan.requirement_basis_inputs.
Planner validation_requirements are already deferred archived suggestions (required_validation_ids_by_stage
is empty). Do not emit validation:* scope_checks for deferred suggestions or return verdict="revise"
to modify validation_requirements; audit only scope, scope:*, and required rq:* duties. When asking
to remove an optional dimension from problem_scope or a required question, instruct deleting it
from that required field and keeping it solely in optional_extensions rather than calling it optional
inside problem_scope.
'''


def defer_candidate_duties(plan):
    """Freeze the primary question and directly sourced additional user objectives."""
    required = plan['required_rq_ids_by_stage']
    user_questions = {q['rq_id'] for q in plan['questions']
                      if plan['requirement_basis'].get('rq:' + q['rq_id'], {}).get('origin') == 'user_requirement'}
    for stage, ids in required.items():
        required[stage] = sorted((set(ids) if stage == 'idea' else set(ids) | user_questions)
                                 & (user_questions | {'rq-1'}))
    plan['scope_rq_ids'] = sorted({identity for ids in required.values() for identity in ids})
    required_questions = {q['question'] for q in plan['questions'] if q['rq_id'] in plan['scope_rq_ids']}
    plan['optional_extensions'] = list(dict.fromkeys([
        *(text for text in plan['optional_extensions'] if text not in required_questions),
        *(q['question'] for q in plan['questions'] if q['rq_id'] not in plan['scope_rq_ids'])]))
    plan['required_validation_ids_by_stage'] = {stage: [] for stage in required}
    plan['scope_audit_protocol'] = CLAIM_BOUND_PROTOCOL


def validate_claim_bound_contract(plan):
    if plan.get('scope_audit_protocol') != CLAIM_BOUND_PROTOCOL:
        return
    required = plan['required_rq_ids_by_stage']
    in_scope = {identity for ids in required.values() for identity in ids}
    basis = plan.get('requirement_basis', {})
    user_questions = {q['rq_id'] for q in plan['questions']
                      if basis.get('rq:' + q['rq_id'], {}).get('origin') == 'user_requirement'}
    if (plan.get('requirement_basis_protocol') != 'requirement-basis/v1'
            or any('rq-1' not in ids for ids in required.values())
            or set(plan['scope_rq_ids']) != in_scope
            or not in_scope <= user_questions | {'rq-1'}
            or any(not user_questions <= set(required[stage]) for stage in ('method', 'proposal'))
            or any(plan['required_validation_ids_by_stage'].values())):
        raise FrameworkError('invalid_scope', 'Claim-bound startup requires a primary question, direct user objectives, and deferred design suggestions')
    visible = design_basis(plan)
    if not {'scope', *('rq:' + identity for identity in in_scope)} <= visible.keys():
        raise FrameworkError('invalid_scope', 'Required scope cannot depend on a deferred suggestion')


def design_basis(plan):
    """Expose provenance that resolves without consulting deferred work."""
    basis = plan['requirement_basis']
    allowed = {'scope', *('rq:' + identity for identity in plan['scope_rq_ids']),
               *(key for key in basis if key.startswith('scope:'))}
    visible = {key: value for key, value in basis.items() if key in allowed}
    while True:
        hidden = {key for key, entry in visible.items()
                  if entry['source_ref'] in basis and entry['source_ref'] not in visible}
        if not hidden:
            return visible
        for key in hidden:
            del visible[key]

class ScopeCheck(Contract):
    duty_ref: str = Field(
        min_length=1,
        description="Duty key from plan.requirement_basis being audited (scope, scope:LABEL, rq:ID, or validation:ID).",
    )
    dimension: str = Field(min_length=3)
    necessity: Literal['user_required', 'minimum_claim', 'optional']
    source_refs: tuple[str, ...] = Field(
        min_length=1,
        description=(
            "Upstream provenance keys from plan.requirement_basis_inputs (e.g. user_topic, user_constraints:0, "
            "or a seed reference_id) or distinct upstream plan.requirement_basis keys tracing to them; never cite duty_ref itself."
        ),
    )
    reason: str = Field(min_length=10)


def _reaches_original_input(ref, basis, original_inputs, excluded):
    """Return True when provenance reaches an original input without passing through excluded keys."""
    seen = set(excluded)
    current = ref
    while True:
        if current in original_inputs:
            return True
        if current in seen or current not in basis:
            return False
        seen.add(current)
        current = basis[current]['source_ref']


def required_duties(plan):
    return {'scope', *('rq:'+q for values in plan['required_rq_ids_by_stage'].values() for q in values),
            *('validation:'+v for values in plan['required_validation_ids_by_stage'].values() for v in values)}


def validate(audit, plan):
    required = required_duties(plan)
    original_inputs = set(plan.get('requirement_basis_inputs', {}))
    directory = original_inputs | set(plan['requirement_basis'])
    claim_bound = plan.get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL
    required_sources = (original_inputs | design_basis(plan).keys()
                        if claim_bound else directory)
    covered = set()
    dimensions = set()
    for check in audit.scope_checks:
        source_directory = required_sources if check.duty_ref in required else directory
        if check.duty_ref not in plan['requirement_basis'] or not set(check.source_refs) <= source_directory:
            raise FrameworkError('startup_scope_audit_invalid', 'Scope audit cites an unknown original input or duty')
        identity = (check.duty_ref, check.dimension)
        if identity in dimensions:
            raise FrameworkError('startup_scope_audit_invalid', 'Duplicate scope dimension')
        dimensions.add(identity); covered.add(check.duty_ref)
        if audit.verdict == 'approve' and check.duty_ref in required and check.necessity == 'optional':
            raise FrameworkError('startup_scope_audit_invalid', 'Approval contradicts an optional dimension in a required duty')
        if audit.verdict == 'approve' and claim_bound and check.duty_ref in required:
            if check.duty_ref in check.source_refs or not any(
                    _reaches_original_input(ref, plan['requirement_basis'], original_inputs, {check.duty_ref})
                    for ref in check.source_refs):
                raise FrameworkError('startup_scope_audit_invalid',
                                     'Required scope duties must trace to original inputs without citing themselves')
            if (check.duty_ref.startswith('rq:') and check.duty_ref != 'rq:rq-1'
                    and (check.necessity != 'user_required' or
                         plan['requirement_basis'][check.duty_ref]['source_ref'] not in check.source_refs)):
                raise FrameworkError('startup_scope_audit_invalid',
                                     'Required secondary questions must be independently traced to the original user request')
    if not required <= covered:
        raise FrameworkError('startup_scope_audit_invalid', 'Scope audit missed required duties: '+str(sorted(required-covered)))
