"""Versioned stage duties through the existing R1 review and adoption receipts."""
from copy import deepcopy
import json

from ..design.rubrics_data import SPEC
from ..design.stage_rubrics import SPEC as STAGE_SPEC, QUESTIONS, MERGED_CRITERIA, projection
from ..design.stage_rubrics_v3 import SPEC as CALIBRATED_SPEC, QUESTIONS as CALIBRATED_QUESTIONS, projection as calibrated_projection
from ..design.stage_rubrics_v4 import SPEC as EXPLAINED_SPEC, QUESTIONS as EXPLAINED_QUESTIONS, projection as explained_projection
from ..design.stage_rubrics_v5 import SPEC as TIMED_SPEC, QUESTIONS as TIMED_QUESTIONS, projection as timed_projection
from ..design.stage_rubrics_v6 import SPEC as INTEGRITY_SPEC, QUESTIONS as INTEGRITY_QUESTIONS, projection as integrity_projection
from ..design.stage_rubrics_v7 import SPEC as RECOVERY_SPEC, QUESTIONS as RECOVERY_QUESTIONS, projection as recovery_projection
from ..design.stage_rubrics_v8 import SPEC as IDEA_SCOPE_SPEC, QUESTIONS as IDEA_SCOPE_QUESTIONS, projection as idea_scope_projection
from ..design.stage_rubrics_v9 import CORE_CRITERIA_BY_STAGE, SPEC as CONDITIONAL_CARRY_SPEC, QUESTIONS as CONDITIONAL_CARRY_QUESTIONS, projection as conditional_carry_projection
from ..design.stage_rubrics_v10 import CORE_CRITERIA_BY_STAGE as PREFLIGHT_CORE_CRITERIA, SPEC as PREFLIGHT_SPEC, QUESTIONS as PREFLIGHT_QUESTIONS, projection as preflight_projection
from ..domain.contracts import FrameworkError
from .models import TRANSITIONS
from .store import digest, has_table

LEGACY_PROTOCOL = 'stage-rubrics/v1'
PROTOCOL = 'stage-rubrics/v2'
CALIBRATED_PROTOCOL = 'stage-rubrics/v3'
EXPLAINED_PROTOCOL = 'stage-rubrics/v4'
TIMED_PROTOCOL = 'stage-rubrics/v5'
INTEGRITY_PROTOCOL = 'stage-rubrics/v6'
RECOVERY_PROTOCOL = 'stage-rubrics/v7'
IDEA_SCOPE_PROTOCOL = 'stage-rubrics/v8'
CONDITIONAL_CARRY_PROTOCOL = 'stage-rubrics/v9'
PREFLIGHT_PROTOCOL = 'stage-rubrics/v10'
CONDITIONAL_CARRY_PROTOCOLS = (CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
STAGED_PROTOCOLS = (PROTOCOL, CALIBRATED_PROTOCOL, EXPLAINED_PROTOCOL, TIMED_PROTOCOL, INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
CALIBRATED_PROTOCOLS = (CALIBRATED_PROTOCOL, EXPLAINED_PROTOCOL, TIMED_PROTOCOL, INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
EXPLAINED_PROTOCOLS = (EXPLAINED_PROTOCOL, TIMED_PROTOCOL, INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
TIMED_PROTOCOLS = (TIMED_PROTOCOL, INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
INTEGRITY_PROTOCOLS = (INTEGRITY_PROTOCOL, RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
RECOVERY_PROTOCOLS = (RECOVERY_PROTOCOL, IDEA_SCOPE_PROTOCOL, CONDITIONAL_CARRY_PROTOCOL, PREFLIGHT_PROTOCOL)
PROTOCOLS = (LEGACY_PROTOCOL, *STAGED_PROTOCOLS)
PREFIX = 'rubric:'
STAGES = {'idea', 'method', 'proposal', 'experiment_plan'}
IDS = tuple(item['criterion_id'] for item in SPEC['criteria'])
LEVELS = [*SPEC['rating_policy']['levels'], *SPEC['rating_policy']['additional']]

SYSTEM = """
The canonical_rubrics packet binds the original fourteen v1 criteria, anchors and
stage_policy. Assess every rubric:* item explicitly at the target's current stage.
These duties supplement topic alignment, required RQs, constraints and source checks.
Do not replace the rubric with a total score or infer acceptance from complete fields.
Each rubric item also needs artifact_refs to actual target/upstream fields and a rubric
object: level, applicability (current|future|not_applicable), responsible_version,
required_by, verification_stage. Use only version identities in responsibility_versions.
For current adequate items use stage_adequate/well_supported and pass; deadline and
verification_stage are null. For a current gap use not_met/major_gap, a non-pass verdict,
concrete required_changes, the current transition, and verification_stage design.
For a genuinely future duty use pending, applicability future, verdict insufficient,
concrete required_changes and a later transition. A Plan preparation/execution duty may
be due at plan_to_execution with that verification_stage. These remain visible obligations,
not current scientific rejections or claims of completion. For justified inapplicability
use not_applicable, pass, no required_changes and null deadline/verification_stage.
Every choice needs its substantive reason. Stage adequacy concerns prospective design,
not evidence that unperformed experiments succeeded. Do not classify missing scientific
definitions or an unanswered required RQ as future resource acquisition. A resource
with a clear scientific definition can be acquired later; its missing definition cannot.
Locate a gap in the earliest supplied version that defines it. Do not rewrite its content,
weaken a current duty into a future one, or assume all fourteen duties have identical maturity
requirements. Preserve meaningful negative, inconclusive and unknown possibilities.
"""

STAGE_SYSTEM = """You independently review one immutable research artifact at its stated stage.
You are blind to other reviewers and prior votes. Use only the system-projected packet.
Return {"items":{"criterion_id":{"verdict":"pass|partial|insufficient|misaligned",
"reason":"...","evidence_ids":[],"required_changes":[]}}} with exactly required_criteria.
pass means adequate at this stage with no required_changes; partial means a substantive gap;
insufficient means the supplied material cannot support judgment; misaligned means a mismatch.
Use canonical_rubrics.spec.stage_policy.acceptance_questions for this exact stage. Score only
assigned rubric items, never the whole library. Each assigned duty is current and mandatory;
do not use future/not_applicable or compensate one gap with another item's high score.
Each rubric item also has artifact_refs locating actual target/upstream fields and a rubric
object with level, applicability=current, responsible_version, required_by, verification_stage.
Use stage_adequate/well_supported with pass and null deadline/verification_stage; otherwise use
not_met/major_gap, a non-pass verdict, concrete required_changes, current_transition and design.
responsible_version must be supplied in responsibility_versions; cite its actual fields.
Locate newly discovered upstream defects at the earliest supplied responsible version. Exact
inherited eligibility does not excuse a newly visible defect. Never accept an inherited duty
on the basis of an unbound version, changed evidence or a different rubric policy.
constraints checks user RQ/scope/exclusions and explicit requirements, truthful observations
and source use across all stages. A semantic change to the research population or question
cannot be approved as a wording change. rq:<id> requires direct coverage of that question.
For rubric:dat-01 a pass must cite supplied source evidence, not just the artifact's own text.
Never invent evidence IDs, resources, observations or results. Source checklists remain binding.
Apply the actual research type: descriptive, replication, method comparison or causal claims.
Do not impose causal identification on descriptive work or novelty on legitimate replication.
Design adequacy does not assert that an unperformed experiment succeeded. Negative and
inconclusive valid results are legitimate; failed execution and unknown data are not results.
Future obligations are separate carried_limits, each with text, required_by, evidence_refs,
verification_stage (design|preparation|execution) and responsible_version from this packet.
The ordered transitions are idea_to_method, method_to_proposal, proposal_to_plan_design,
plan_to_execution, result_to_synthesis, study_to_writing. An obligation must be due later,
except Plan preparation/execution duties may be due at plan_to_execution. Never defer a
current scientific gap into this list. A later duty does not make its parent criterion pass.
Preparation verifies exact Plan engineering requirements from actual receipts; author prose
does not satisfy readiness and scientific Plan approval does not authorize execution.
"""

CALIBRATED_SYSTEM = """
Use the projected calibration_examples to distinguish current design sufficiency from later
acquisition. At prospective stages RQ coverage means that the proposed mechanism/comparison/
measurement could address the question; an observed result is not required. An undefined
comparison, unsupported proxy or silently narrowed question still lacks current coverage.
For each resource objection distinguish missing scientific definition or verifiable existence/
acquisition basis from missing actual possession, installation, permission or execution receipts.
Require the former when assigned now; record the latter at its proper readiness stage. For new
data collection or construction, judge the defined procedure and grounded feasibility rather
than requiring future data to exist already. A name, owner, deadline or promised future check
does not supply missing scientific content. A current duty may pass when its actual stage
requirements are met while distinct later obligations remain in carried_limits; this does not
defer any current requirement or assert readiness. These examples calibrate the stated duties,
not the desired outcome, and never override explicit user constraints or independent evidence.
"""

EXPLAINED_SYSTEM = """
For a resource-related non-pass finding, use the existing reason to identify the missing
information, its concrete consequence for judgment at this stage, and the latest stage
where it must be established. A grounded deterministic resource-selection or collection
procedure can be sufficient without actual acquisition receipts; vague future choices cannot.
Do not substitute device names, recruitment locations or receipts for the scientific question
of whether the stated design can be evaluated. Require such specifics when they materially
determine measurement, comparability or feasibility, and explain that dependence.
Proposal integrates its bound Idea, Method and authorized questions; neither extra unsupported
promises nor deletion of required validation establishes coverage. Concise hypothesis wording
does not remove definitions in the rest of the Plan. Do not judge feasibility by whether all
predicted effects must occur: a well-defined negative result can still be valid research.
"""

TIMED_SYSTEM = """
Use artifact_completion_transitions to assign each future obligation to completion of the
artifact that can actually satisfy it. proposal_to_plan_design reviews the Proposal before
Plan authoring; it does not verify a final Plan. A duty about the final Plan or Plan.hypothesis
belongs to plan_to_execution with verification_stage=design, where Plan design is reviewed
before any execution. Actual possession/access/calibration receipts remain preparation duties.
Do not require a not-yet-authored downstream artifact as a prerequisite to author that artifact.
Distinguish this from a current missing mechanism, measure, comparison or scope definition;
those remain scientific blockers even if a later artifact will describe them in more detail.
Keep explicit user deadlines and saved requirement bindings; do not silently reinterpret an
already due obligation as future or claim it was satisfied. If a saved deadline contradicts
its text, explain that inconsistency instead of requesting fictional downstream evidence.
Do not add another carried_limit for an unchanged obligation already in the packet. Suggested
hypothesis length is expression guidance, not a scientific gate; assess its mechanism,
testability, necessary conditions and fidelity without requiring preliminary stages to supply
the final hypothesis field or demanding an observed positive result.
"""


INTEGRITY_SYSTEM = """
Assess provenance as well as numerical plausibility. Distinguish design assumptions,
reproducible analytic derivations, planned simulations and completed computations supported
by actual supplied inputs, methods and output evidence. Precise numbers and an author's
claim of execution are not receipts. Do not pass an unsupported completed-result claim
merely because the revised numbers look consistent; state the missing evidence in the
existing constraints finding and, for Plan analysis, ana-01. Do not require an unperformed
simulation when a justified analytic estimate or explicit prospective validation suffices.
Check effect assumptions, independent units, sidedness, error rates/critical values,
intervals, multiplicity, stopping/adaptation and decision rules together. Non-significance
or a nonpositive point estimate alone does not establish refutation. Separate an exact
mathematical claim from robustness or power concerns; a claim of impossibility needs its
stated assumptions or derivation, not a more confident adjective.
Keep source conditions and distinct papers separate when assessing counterevidence. An
abstract may inspire a self-contained new method without proving faithful replication of
the original implementation. Missing full text blocks claims that actually depend on it;
explain that dependence instead of imposing a universal full-text requirement.
For each NEW carried limit, reconcile its text, responsible_version, verification_stage
and required_by. Final Plan design is plan_to_execution/design, not proposal_to_plan_design;
actual access or installation is preparation. Do not duplicate an inherited obligation,
change its old deadline or use this guidance to waive it. An inconsistent inherited duty
needs explicit accountable revision. requirement_owner_context identifies exact ancestors
projected by the system; an unprojected owner is a context limitation, not proof that the
version never existed. Never infer scientific adequacy from prior review narratives in
an author's text, or add mandatory resources without a current scientific justification.
"""


RECOVERY_SYSTEM = """
In existing reason/required_changes/carried_limits fields, distinguish a current logical,
evidence or definition defect from a prospective hypothesis needing an informative test
and from an optional enhancement. State its impact, earliest responsible stage and next
action. Do not demand an observed positive result for a prospective claim, impose optional
work as mandatory, or forgive a false citation merely because limitations are disclosed.
For Method, reason through constant decisions, extreme parameters and removing the core
mechanism: can the objective still be optimized without testing the claim? Explain a real
degeneracy or ineffective control; this check does not require executing experiments or
adding a fixed number of ablations. Compare counterevidence across source and proposed
task, object, conditions and conclusion scope. An unsupported transfer remains disputed,
not automatic universal refutation or an automatic new mandatory validation requirement.
design_comparison indexes exact scope-projected upstream definitions and target fields.
Its literal differences are navigation aids, not inferred scientific contradictions. Check
faithful elaboration, new commitments and conflicting definitions independently; an author's
claim that a repair worked is not proof. Apply the same acceptance criteria during delivery:
complete output and disclosed limitations never automatically make an artifact eligible.
"""


def _spec_pair(protocol):
    return {
        PROTOCOL: (STAGE_SPEC, QUESTIONS),
        CALIBRATED_PROTOCOL: (CALIBRATED_SPEC, CALIBRATED_QUESTIONS),
        EXPLAINED_PROTOCOL: (EXPLAINED_SPEC, EXPLAINED_QUESTIONS),
        TIMED_PROTOCOL: (TIMED_SPEC, TIMED_QUESTIONS),
        INTEGRITY_PROTOCOL: (INTEGRITY_SPEC, INTEGRITY_QUESTIONS),
        RECOVERY_PROTOCOL: (RECOVERY_SPEC, RECOVERY_QUESTIONS),
        IDEA_SCOPE_PROTOCOL: (IDEA_SCOPE_SPEC, IDEA_SCOPE_QUESTIONS),
        CONDITIONAL_CARRY_PROTOCOL: (CONDITIONAL_CARRY_SPEC, CONDITIONAL_CARRY_QUESTIONS),
        PREFLIGHT_PROTOCOL: (PREFLIGHT_SPEC, PREFLIGHT_QUESTIONS),
    }[protocol]


CONDITIONAL_CARRY_SYSTEM = """
When canonical_rubrics.protocol is stage-rubrics/v9 or stage-rubrics/v10, core criteria for the
current stage (canonical_rubrics.spec.stage_policy.core_criterion_ids[stage]) are mandatory current
gates: keep applicability=current on them. Non-core rubric criteria may use applicability=future
with level=pending, verdict=partial or insufficient, concrete required_changes, a strictly later
transition in required_by (or plan_to_execution with preparation/execution for experiment_plan),
and verification_stage in design|preparation|execution when the obligation can be resolved in a
later stage; the system records them automatically in carried_limits. Never use future on core
gates, on pass findings, or on misaligned findings.
"""

PREFLIGHT_SYSTEM = """
When canonical_rubrics.protocol=stage-rubrics/v10 and packet.preflight_audit is supplied, verify
every reported entry in unverified_entities, consistency_issues, and confound_gaps against the
exact projected artifact and admitted evidence. preflight_audit supplies machine-checked clues,
not final verdicts: confirm whether an unverified entity lacks admitted provenance or explicit
hedging, whether threshold/falsifier rules conflict, and whether ExperimentPlan alternative_explanations
map into discriminating conditions, protocol steps, or analysis metrics under rubric:att-02.
Also check three concrete experimental rigor anchors at Method/Proposal/Plan stages: (1) total compute/memory
accounting includes auxiliary probe/routing/verifier overhead and matches comparator arms fairly within user
resource bounds; (2) dataset interaction modality matches what the proposed operator manipulates; and (3) primary
evaluation metrics are non-circular (independent of the method's own internal scoring signal) and establish a
specific, testable mechanism contrast when multiple related-work papers are supplied in packet.evidence.
Verify that multi-paper citations establish genuine same-domain technical contrast rather than padding with
tangential cross-disciplinary references.
Reference-format rule: in every rubric item, artifact_refs must contain ONLY exact packet:/target/payload/...
or packet:/upstream/... pointers (never packet:/evidence/..., packet:/materials/..., or packet:/topic/...);
place cited evidence IDs (ev-...) in evidence_ids.
"""


def descriptor(protocol=PROTOCOL):
    if protocol == LEGACY_PROTOCOL:
        return {'protocol': protocol, 'spec_version': SPEC['schema_version'],
                'spec_sha256': digest(SPEC), 'criterion_ids': list(IDS)}
    if protocol not in STAGED_PROTOCOLS:
        raise FrameworkError('rubric_policy_invalid', 'Unknown stage rubric protocol')
    spec, questions = _spec_pair(protocol)
    return {'protocol': protocol, 'spec_version': spec['schema_version'],
            'spec_sha256': digest(spec),
            'library_criterion_ids': [item['criterion_id'] for item in spec['criteria']],
            'stage_criterion_ids': {stage: list(keys) for stage, keys in questions.items()}}


def staged(packet):
    return (packet.get('canonical_rubrics') or {}).get('protocol') in STAGED_PROTOCOLS


def supports_future(packet, criterion=None):
    """Return whether explicit future carry (`applicability='future'`) is allowed."""
    value = packet.get('canonical_rubrics') or {}
    if not staged(packet):
        return True
    protocol = value.get('protocol')
    if protocol not in CONDITIONAL_CARRY_PROTOCOLS:
        return False
    if criterion is None:
        return True
    stage = value.get('stage') or (packet.get('target') or {}).get('kind')
    core = PREFLIGHT_CORE_CRITERIA if protocol == PREFLIGHT_PROTOCOL else CORE_CRITERIA_BY_STAGE
    return criterion.removeprefix(PREFIX) not in core.get(stage, ())


def criteria_for(packet, criteria):
    """Remove duplicated broad scores, preserving user duties and source checklists."""
    return [key for key in criteria if not staged(packet) or key not in MERGED_CRITERIA]


def _content(protocol, stage):
    projections = {
        PROTOCOL: (QUESTIONS, projection),
        CALIBRATED_PROTOCOL: (CALIBRATED_QUESTIONS, calibrated_projection),
        EXPLAINED_PROTOCOL: (EXPLAINED_QUESTIONS, explained_projection),
        TIMED_PROTOCOL: (TIMED_QUESTIONS, timed_projection),
        INTEGRITY_PROTOCOL: (INTEGRITY_QUESTIONS, integrity_projection),
        RECOVERY_PROTOCOL: (RECOVERY_QUESTIONS, recovery_projection),
        IDEA_SCOPE_PROTOCOL: (IDEA_SCOPE_QUESTIONS, idea_scope_projection),
        CONDITIONAL_CARRY_PROTOCOL: (CONDITIONAL_CARRY_QUESTIONS, conditional_carry_projection),
        PREFLIGHT_PROTOCOL: (PREFLIGHT_QUESTIONS, preflight_projection),
    }
    if protocol == LEGACY_PROTOCOL:
        return {'spec': deepcopy(SPEC)} if stage in STAGES else None
    entry = projections.get(protocol)
    if entry and stage in entry[0]:
        return {'spec': entry[1](stage), 'criterion_ids': list(entry[0][stage])}
    return None


def active(conn):
    """Read an explicit adoption in this round; never mutate a frozen round/config."""
    from ..policy.research_rounds import scope_id, get
    scope = scope_id(conn)
    commands = (conn.execute("SELECT idempotency_key,result_json FROM research_commands "
                             "WHERE kind='review_policy_change' ORDER BY rowid DESC")
                if has_table(conn, 'research_commands') else [])
    for record in commands:
        value = json.loads(record[1])
        if value.get('rubric_policy') and value.get('rubric_round_id') == scope:
            if value['rubric_policy'] != descriptor(value['rubric_policy'].get('protocol')):
                raise FrameworkError('rubric_policy_changed', 'The adopted frozen rubric definition differs')
            return {**value['rubric_policy'], 'adoption_id': record[0], 'round_id': scope}
    # A newly approved round freezes its default in its existing start receipt.
    # Older rounds lacking this field do not silently acquire a new contract.
    current = get(conn, scope) or {}
    if current.get('rubric_policy'):
        value = current['rubric_policy']
        if value != descriptor(value.get('protocol')):
            raise FrameworkError('rubric_policy_changed', 'The round rubric definition differs')
        return {**value, 'adoption_id': current['idempotency_key'], 'round_id': scope}
    return None


def packet(conn, stage, target, upstream):
    value = author_packet(conn, stage)
    if not value:
        return None
    return {**value,
        'responsibility_versions': [{'version_id':v['version_id'], 'kind':v['kind']}
                                    for v in [target, *upstream]]}


def author_packet(conn, stage):
    adopted = active(conn)
    if not adopted:
        return None
    content = _content(adopted['protocol'], stage)
    if not content:
        return None
    return {**adopted, **content, 'stage': stage,
            'current_transition': TRANSITIONS[stage]}


def check_for(packet, criterion):
    value = packet.get('canonical_rubrics')
    return value if (value and value.get('protocol') in PROTOCOLS
                     and criterion in {PREFIX + key for key in value['criterion_ids']}) else None


def validate_packet(packet):
    value = packet.get('canonical_rubrics')
    if not value:
        if any(c.startswith(PREFIX) for c in packet.get('required_criteria', [])):
            raise FrameworkError('rubric_policy_unbound', 'Rubric findings require the canonical packet')
        return
    expected = descriptor(value.get('protocol'))
    content = _content(value.get('protocol'), packet['target']['kind'])
    if not content:
        raise FrameworkError('rubric_policy_unbound', 'The rubric does not cover this stage')
    expected.update(content)
    if (any(value.get(key) != item for key, item in expected.items())
            or value.get('stage') != packet['target']['kind']
            or value.get('current_transition') != TRANSITIONS[packet['target']['kind']]
            or {c for c in packet['required_criteria'] if c.startswith(PREFIX)} != {PREFIX+k for k in expected['criterion_ids']}
            or staged(packet) and any(key in MERGED_CRITERIA for key in packet['required_criteria'])
            or value.get('responsibility_versions') != [{'version_id':v['version_id'], 'kind':v['kind']}
                for v in [packet['target'], *packet.get('upstream', [])]]):
        raise FrameworkError('rubric_policy_unbound', 'The unchanged assigned rubric duties and exact stage must be bound')


def properties(packet, criterion=None):
    value = packet['canonical_rubrics']
    nullable = lambda values: {'anyOf': [{'enum': values}, {'type': 'null'}]}
    is_staged = staged(packet)
    future_ok = supports_future(packet, criterion)
    order = list(TRANSITIONS.values())
    current = TRANSITIONS[value['stage']]
    later = order[order.index(current) + 1:]
    if not is_staged:
        levels = LEVELS
        applicabilities = ['current', 'future', 'not_applicable']
        due_values = order
        stage_values = ['design', 'preparation', 'execution']
    elif future_ok:
        levels = [*SPEC['rating_policy']['levels'], 'pending']
        applicabilities = ['current', 'future']
        due_values = [current, *later] if value['stage'] == 'experiment_plan' else [current, *later]
        stage_values = ['design', 'preparation', 'execution']
    else:
        levels = SPEC['rating_policy']['levels']
        applicabilities = ['current']
        due_values = [current]
        stage_values = ['design']
    fields = {
        'level': {'enum': levels},
        'applicability': {'enum': applicabilities},
        'responsible_version': {'enum': [v['version_id'] for v in value['responsibility_versions']]},
        'required_by': nullable(due_values),
        'verification_stage': nullable(stage_values),
    }
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def validate_finding(item, packet, *, criterion=None):
    from .reviews import _valid_ref
    value = item.get('rubric')
    if not isinstance(value, dict) or set(value) != set(properties(packet, criterion=criterion)['properties']):
        raise FrameworkError('review_output_invalid', 'Each canonical rubric needs its complete stage judgment')
    version = value['responsible_version']
    versions = [packet['target'], *packet.get('upstream', [])]
    matches = [index for index, v in enumerate(versions) if v['version_id'] == version]
    if not matches:
        raise FrameworkError('review_output_invalid', 'Rubric responsibility must name an in-scope version')
    prefix = 'packet:/target/payload/' if matches[0] == 0 else f'packet:/upstream/{matches[0]-1}/payload/'
    refs = item.get('artifact_refs')
    if (not isinstance(refs, list) or not refs or any(not isinstance(r,str) or not _valid_ref(r,packet) for r in refs)):
        raise FrameworkError('review_output_invalid', 'Rubric findings need actual fields of the responsible version')
    if not any(r.startswith(prefix) for r in refs):
        from ..execution.review_reference_recovery import PROTOCOL as REFERENCE_PROTOCOL
        error = FrameworkError('review_output_invalid', 'Rubric findings need actual fields of the responsible version')
        error.diagnostics = {'classification': REFERENCE_PROTOCOL, 'responsible_version': version, 'required_prefix': prefix}
        raise error
    applicability, level = value['applicability'], value['level']
    if staged(packet) and applicability != 'current':
        if applicability != 'future' or not supports_future(packet, criterion):
            raise FrameworkError('review_output_invalid', 'An assigned current rubric cannot be deferred or marked inapplicable')
    passed = item['verdict'] == 'pass'
    current = TRANSITIONS[packet['target']['kind']]
    order = list(TRANSITIONS.values())
    if applicability == 'current':
        valid = (level in SPEC['rating_policy']['levels'] and
                 passed == (level in {'stage_adequate','well_supported'}) and
                 ((passed and value['required_by'] is None and value['verification_stage'] is None)
                  or (not passed and bool(item['required_changes']) and value['required_by'] == current
                      and value['verification_stage'] == 'design')))
    elif applicability == 'future':
        due = value['required_by']
        ready = (packet['target']['kind'] == 'experiment_plan' and due == current
                 and value['verification_stage'] in {'preparation','execution'})
        cond_carry = (packet.get('canonical_rubrics') or {}).get('protocol') in CONDITIONAL_CARRY_PROTOCOLS
        allowed_verdicts = {'partial', 'insufficient'} if cond_carry else {'insufficient'}
        valid = (level == 'pending' and item['verdict'] in allowed_verdicts and bool(item['required_changes'])
                 and due in order and (order.index(due) > order.index(current) or ready)
                 and value['verification_stage'] in {'design','preparation','execution'})
    elif applicability == 'not_applicable':
        valid = (level == 'not_applicable' and passed and not item['required_changes']
                 and value['required_by'] is None and value['verification_stage'] is None)
    else:
        valid = False
    if not valid:
        raise FrameworkError('review_output_invalid', 'Rubric level, stage duty, deadline and verdict conflict')


def blocking(item):
    """Unknown/absent metadata cannot silently excuse a non-pass judgment."""
    return item.get('verdict') != 'pass' and (item.get('rubric') or {}).get('applicability') != 'future'


def future_limits(attempt):
    for criterion, item in attempt['result'].get('items', {}).items():
        value = item.get('rubric') or {}
        if criterion.startswith(PREFIX) and value.get('applicability') == 'future':
            yield {'requirement_id':'rql-'+digest([attempt['attempt_id'],criterion,item])[:24],
                'text': criterion + ': ' + '; '.join(item['required_changes']),
                'required_by':value['required_by'], 'verification_stage':value['verification_stage'],
                'source_ref':attempt['attempt_id']}
