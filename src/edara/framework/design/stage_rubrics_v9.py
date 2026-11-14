"""Conditional-carry rubric duties: lock core gates and allow explicit future carry on non-core items."""
from copy import deepcopy

from .stage_rubrics_v8 import AUTHOR_GUIDANCE as PREVIOUS_AUTHOR, CALIBRATION, QUESTIONS as PREVIOUS_QUESTIONS, SPEC as PREVIOUS_SPEC

CORE_CRITERIA_BY_STAGE = {
    'idea': ('prb-01', 'att-01', 'dat-01'),
    'method': ('bas-01', 'att-01', 'mea-01'),
    'proposal': ('prb-01', 'dat-01'),
    'experiment_plan': ('mea-01', 'ana-01', 'val-02', 'dat-02'),
}

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['idea']['prb-02'] += (
    ' 若非 core 问题仍属合理的前瞻性范围或后期细化义务，可在 `rubric.applicability="future"` (`level="pending"`) 中记录清晰的后续 `required_by` 责任，而不是阻断当前 Idea。'
)
QUESTIONS['idea']['val-02'] += (
    ' 若证伪阈值或定量判据的精细校准属于 Method/Proposal/Plan 阶段细化而非当前机制缺口，可通过 `applicability="future"` (`level="pending"`) 带入后续阶段。'
)

AUTHOR_GUIDANCE = {kind: value for kind, value in PREVIOUS_AUTHOR.items()}
AUTHOR_GUIDANCE['idea'] += (
    ' Core Idea duties (prb-01, att-01, dat-01) remain current gates; non-core scope or quantitative '
    'refinements should be framed honestly so downstream Method/Proposal work can resolve carried obligations.'
)

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v9', version='v9')
SPEC['approval'] = {
    'decision': 'approved_conditional_carry_rubric_duties',
    'date': '2026-11-14',
    'scope': (
        'Explicit adoption only; core stage duties remain locked current gates while non-core criteria '
        'may emit explicit future obligations that convert to carried_limits.'
    ),
}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['authoring_guidance'] = AUTHOR_GUIDANCE
SPEC['stage_policy']['core_criterion_ids'] = {stage: list(keys) for stage, keys in CORE_CRITERIA_BY_STAGE.items()}


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE.get(stage, CALIBRATION)}
    policy['core_criterion_ids'] = {stage: list(CORE_CRITERIA_BY_STAGE.get(stage, ()))}
    return value
