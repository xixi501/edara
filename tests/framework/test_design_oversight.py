from copy import deepcopy

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.bootstrap import _brief_payload_v2
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.research import candidate_comparison as comparison
from edara.framework.research.design_oversight import require_contrast
from edara.framework.research.repair_routing import normalize_review_output
from edara.framework.topic.models import StartupBriefV2
from tests.framework.test_candidate_comparison import candidates, _save, _supported
from tests.framework.test_research_versions import research, approve  # noqa: F401
from tests.framework.test_plan_repair_routing import packet, finding, blocker

PLAN = {
    "topic": "Prospective 3D segmentation design",
    "problem_scope": (
        "Public 3D CT/MRI segmentation under a fixed annotation and training budget; "
        "accuracy, parameter and FLOP trade-offs; no experiment execution."
    ),
    "problem_questions": [
        "Which architectural design choices improve the accuracy-efficiency trade-off under matched training?",
        "Under what data conditions does the improvement persist?",
    ],
    "validation_requirements": [
        "Any comparative claim needs matched baselines and disclosed measurement conditions.",
        "Any claimed component needs a matched component ablation.",
    ],
    "optional_extensions": ["Additional modalities are optional."],
    "query_directions": [{"name": "large kernel segmentation", "queries": ["3D large kernel segmentation"]}],
    "inclusion": ["Use peer-reviewed or arXiv sources."],
    "exclusion": ["Do not claim unperformed experiments."],
    "min_papers": 3,
    "max_papers": 12,
}


def enable(db, contract, protocol='research-design/v1'):
    science = PolicyScienceService(db.conn)
    science.initialize()
    return science.ensure_mandate(contract['version_id'], idea_portfolio={
        'protocol': comparison.PROTOCOL, 'oversight_protocol': protocol})


def test_scoped_questions_do_not_promote_every_background_task():
    brief = StartupBriefV2.model_validate({**PLAN,
        'required_question_indices_by_stage': {'idea':[1], 'method':[1], 'proposal':[1]}})
    result = _brief_payload_v2(brief)
    assert result['required_rq_ids_by_stage']['method'] == ['rq-1']
    assert len(result['questions']) == 2
    assert result['scope_rq_ids'] == ['rq-1']
    assert _brief_payload_v2(StartupBriefV2.model_validate(PLAN))['required_rq_ids_by_stage']['method'] == ['rq-1','rq-2']


def test_secondary_requirements_need_auditable_necessity():
    value = {**PLAN, 'required_question_indices_by_stage': {'idea':[1], 'method':[1,2], 'proposal':[1,2]}}
    with pytest.raises(ValidationError):
        StartupBriefV2.model_validate(value)
    brief = StartupBriefV2.model_validate({**value, 'question_requirement_reasons':{'2':'The user explicitly requests both populations.'}})
    assert _brief_payload_v2(brief)['required_rq_ids_by_stage']['proposal'] == ['rq-1','rq-2']


def test_unknown_novelty_blocks_even_independently_qualified_idea(research):
    db, service, contract = research
    values = candidates(research)
    enable(db, contract)
    approve(db, service, values[0], key='qualified')
    cards = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    _save(db, service, cards, comparison.fixture_unknown_output(cards))
    with pytest.raises(FrameworkError, match='Method requires'):
        require_contrast(service, values[0]['version_id'])


def test_supported_difference_requires_substance_and_qualification(research):
    db, service, contract = research
    values = candidates(research)
    enable(db, contract)
    approve(db, service, values[0], key='qualified')
    cards = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    raw = _supported(cards)
    with pytest.raises(FrameworkError, match='supported difference'):
        comparison.validate_output(cards, raw)
    for item in raw['priority']:
        item['contrast_basis'] = {'covered_by_prior_work':'Existing evidence covers the reference condition.',
            'new_prediction_or_test':'The controlled test discriminates the conditional prediction.',
            'research_value':'Identifies when the explanation fails.', 'boundary':'Only supplied literature.'}
    _save(db, service, cards, raw)
    require_contrast(service, values[0]['version_id'])
    with pytest.raises(FrameworkError):
        require_contrast(service, values[1]['version_id'])


def test_missing_route_cannot_silently_buy_another_local_rewrite():
    material = packet()
    material['review_routing_protocol'] = 'design-repair-routing/v1'
    material['target']['kind'] = 'method'
    value = {'items':{'rubric:ana-01':finding('rubric:ana-01')}}
    with pytest.raises(FrameworkError, match='valid evidence-bound route'):
        normalize_review_output(deepcopy(value), material)
    assert 'repair_routing' not in value


def test_method_can_return_bound_missing_input_without_a_draft():
    material = {'design_oversight_protocol':'research-design/v1', 'base_version_id':'method-1', 'target':{'steps':['Define the test.']}}
    value = {'base_version_id':'method-1','needs_policy':'evidence_needed','reason':'Official resource metadata is missing.'}
    assert validate_author_payload('method', value, material) == value
    with pytest.raises(FrameworkError):
        validate_author_payload('method', {**value,'base_version_id':'other'}, material)


def test_same_problem_progress_survives_strategy_rewording():
    class State:
        def mandate(self):
            return {'stagnation_limit':5, 'idea_portfolio':{'oversight_protocol':'research-design/v1'}}

        def _values(self, table):
            if table == 'policy_science_windows':
                return [{'window_id':f'w{i}', 'family_id':'same-lineage', 'strategy_hash':f'reworded-{i}',
                         'problem_ids':['resource-definition']} for i in range(5)]
            if table == 'policy_science_outcomes':
                return [{'strategy_window_id':f'w{i}', 'step_id':f's{i}', 'admission_id':f'a{i}',
                         'problem_ids':['resource-definition'], 'execution_result':'partial',
                         'independently_checked':True, 'scientific_round_id':f'r{i}',
                         'resolved_problem_ids':[]} for i in range(5)]
            return []
    result = PolicyScienceService._window_progress(State(), 'w4')
    assert result['closed']
    assert result['no_progress_streak'] == 5


def test_novelty_search_budget_follows_lineage_not_version_or_attempt():
    import json
    import sqlite3
    from edara.framework.research.design_oversight import novelty_search_count
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE policy_steps(step_id TEXT,action TEXT,action_job_id TEXT,decision_json TEXT)')
    for step, job, version in [('s1','j1','v1'),('s2','j2','v2'),('resume','j2','v2')]:
        conn.execute('INSERT INTO policy_steps VALUES(?,?,?,?)', (step,'seek_evidence',job,
            json.dumps({'parameters':{'novelty_lineage_id':'lineage','novelty_version_id':version}})))
    assert novelty_search_count(conn, 'lineage') == 2
    assert novelty_search_count(conn, 'other') == 0
    assert novelty_search_count(conn, 'lineage', exclude_job='j2') == 1
    conn.close()


def test_design_routes_are_typed_and_preparation_is_not_a_current_rejection():
    material = packet()
    material['review_routing_protocol'] = 'design-repair-routing/v1'
    route = blocker('rubric:ana-01', 'plan_local', ['analysis'], ['packet:/target/payload/analysis'])
    route.update(epistemic_status='design_requirement', verification_stage='design')
    value = {'items':{'rubric:ana-01':finding('rubric:ana-01')},
        'repair_routing':{'protocol':'design-repair-routing/v1','blockers':[route]}}
    assert normalize_review_output(deepcopy(value), material)['repair_routing']['blockers'][0]['epistemic_status'] == 'design_requirement'
    value['repair_routing']['blockers'][0]['verification_stage'] = 'preparation'
    with pytest.raises(FrameworkError):
        normalize_review_output(value, material)


def test_oversight_bootstrap_cannot_fall_back_to_inflated_legacy_mapping():
    with pytest.raises(FrameworkError, match='explicit stage coverage'):
        _brief_payload_v2(StartupBriefV2.model_validate(PLAN), require_explicit_stage_scope=True)


def test_unknown_novelty_does_not_force_another_author_round():
    from edara.framework.policy.program_schedule import next_program_obligation
    view = {'idea_portfolio':{'protocol':'candidate-comparison/v2',
        'config':{'oversight_protocol':'research-design/v1'}, 'comparison_performed':True,
        'first_unresolved_version_id':'v1', 'candidates':[
            {'version_id':'v1','review_completed':True,'novelty_status':'unconfirmed'},
            {'version_id':'v2','review_completed':False,'novelty_status':'unconfirmed'}]}}
    assert next_program_obligation(view) is None


@pytest.mark.parametrize('protocol', ['research-design/v1', 'research-design/v2'])
def test_supported_receipt_cannot_follow_a_revised_contribution(research, protocol):
    from tests.framework.test_research_versions import idea_request
    db, service, contract = research
    values = candidates(research)
    enable(db, contract, protocol)
    approve(db, service, values[0], key='before-revision')
    cards = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    raw = _supported(cards)
    for item in raw['priority']:
        item['contrast_basis'] = {'covered_by_prior_work':'Source covers the reference.',
            'new_prediction_or_test':'Discriminate the conditional reversal.', 'research_value':'Identify its boundary.', 'boundary':'Supplied literature.'}
    _save(db, service, cards, raw)
    old = values[0]
    revised = service.create_version(idea_request(contract, artifact=old['artifact_id'], head=old['version_id'], key='new-prediction',
        payload={**old['payload'],'prediction':'A different mechanism predicts a different outcome.'}))
    approve(db, service, service.get_version(revised['version_id']), key='after-revision')
    with pytest.raises(FrameworkError) as rejected:
        require_contrast(service, revised['version_id'])
    assert rejected.value.code == 'novelty_contrast_required'


def test_exploratory_progress_distinguishes_a_cited_duplicate_from_unknown(research):
    db, service, contract = research
    ideas = candidates(research)
    mandate = enable(db, contract, 'research-design/v2')
    for i, idea in enumerate(ideas):
        approve(db, service, idea, key=f'qualified-{i}')
    cards = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    raw = comparison.fixture_unknown_output(cards)
    a, b = raw['priority']
    a.update(novelty_status='duplicate', evidence_refs=[cards['candidates'][0]['evidence'][0]['evidence_id']],
             contribution_refs=['candidate:A/payload/mechanism'])
    b.update(contribution_refs=['candidate:B/payload/mechanism'],
             contrast_basis={'covered_by_prior_work': 'Earlier work studies the reference setting.',
                             'new_prediction_or_test': 'Test whether the effect reverses across the boundary.',
                             'research_value': 'Discriminate the two explanations.',
                             'boundary': 'The relevant result has not been established.'})
    _save(db, service, cards, raw)
    state = comparison.project_status(db.conn, service, mandate, service.snapshot()['artifacts'])
    duplicate, exploratory = state['candidate_version_ids']
    assert state['duplicate_version_ids'] == [duplicate]
    assert state['eligible_version_ids'] == [exploratory]
    assert state['candidates'][1]['novelty_status'] == 'unconfirmed'
    assert not state['may_create_third_candidate']
    with pytest.raises(FrameworkError):
        require_contrast(service, duplicate)
    require_contrast(service, exploratory)


def test_large_correction_payload_is_rejected_before_transport_with_counted_policy():
    from langchain_core.messages import HumanMessage
    from edara.framework.providers.live import prepare_call
    from tests.framework.test_p1a_max_capacity import maximum_profile, snapshot
    with pytest.raises(FrameworkError):
        prepare_call(maximum_profile(), [HumanMessage(content='x' * 2_700_000)], [], capacity_budget=snapshot(7_000_000))


def test_unconfirmed_candidates_exhaust_without_a_selectable_method(research, monkeypatch):
    db, service, contract = research
    candidates(research)
    mandate = enable(db, contract)
    cards = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    _save(db, service, cards, comparison.fixture_unknown_output(cards))
    original = comparison._candidate_snapshot
    def exhausted(*args):
        return [{**row,'repairs_used':row['repair_limit']} for row in original(*args)]
    monkeypatch.setattr(comparison, '_candidate_snapshot', exhausted)
    monkeypatch.setattr('edara.framework.research.design_oversight.novelty_search_count', lambda *args:2)
    state = comparison.project_status(db.conn, service, mandate, service.snapshot()['artifacts'])
    assert state['exhausted']
    assert state['exhaustion_reason'] == 'novelty_unconfirmed_after_bounded_exploration'
    assert not state['eligible_version_ids']
    from edara.framework.policy.program_schedule import next_program_obligation
    assert next_program_obligation({'idea_portfolio':state})['action'] == 'conclude'


def test_method_missing_evidence_preserves_evidence_search_route():
    from edara.framework.research.repair_routing import summary

    material = packet()
    material['review_routing_protocol'] = 'design-repair-routing/v1'
    material['target']['kind'] = 'method'
    material['target']['payload'] = {'steps': ['Define the test.']}
    route = blocker('rubric:ana-01', 'evidence_search', ['steps'], ['packet:/target/payload/steps'])
    route.update(epistemic_status='design_requirement', verification_stage='design')
    raw = {
        'items': {'rubric:ana-01': finding('rubric:ana-01')},
        'repair_routing': {'protocol': 'design-repair-routing/v1', 'blockers': [route]},
    }
    normalized = normalize_review_output(deepcopy(raw), material)
    assert normalized['repair_routing']['blockers'][0]['action'] == 'evidence_search'
    assessment = {
        'review_routing_protocol': 'design-repair-routing/v1',
        'blocking_reasons': ['rubric:ana-01'],
        'items': {
            'rubric:ana-01': {
                'votes': [{
                    'reviewer_id': 'r1',
                    'verdict': 'partial',
                    'repair_routing': normalized['repair_routing']['blockers'],
                }]
            }
        },
    }
    assert summary(assessment)['priority_action'] == 'evidence_search'
