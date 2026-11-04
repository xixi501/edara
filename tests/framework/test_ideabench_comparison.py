"""Paired development arms retain raw outputs, missing cases and native costs."""
from copy import deepcopy
import json
import pytest

from edara.framework.bench import ideabench as ib, ideabench_eval as ev
from edara.framework.bench.ideabench_direct import run_direct, validate_export
from edara.framework.bench.ideabench_comparison import prepare_comparison
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from tests.framework.test_ideabench import case, fixture_release
from tests.framework.test_ideabench_eval import bundle, protocol
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_max_capacity import maximum_profile


@pytest.mark.parametrize('failure', [None, 'invalid', 'unknown', 'budget'])
def test_direct_one_request_missing_and_zero_charge_replay(case, tmp_path, monkeypatch, failure):
    profile = maximum_profile(model='deepseek-flash')
    monkeypatch.setenv(profile.credential_env, 'fixture')
    sent = []
    async def send(prepared, configured):
        sent.append(prepared.body)
        if failure == 'unknown':
            raise FrameworkError('outcome_unknown', 'Lost fixture response')
        text = '{broken' if failure == 'invalid' else json.dumps({'hypotheses': ['A  prospective\nmechanism.']})
        return _raw(prepared, content=text, model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    cap = 1 if failure == 'budget' else 1_000_000
    result = run_direct(case, tmp_path, profile, source_revision='a'*40, budget_microusd=cap)
    assert len(sent) == (0 if failure == 'budget' else 1)
    assert result['status'] == ('generated' if failure is None else 'missing')
    assert result['hypotheses'] == (['A prospective mechanism.'] if failure is None else [])
    validate_export(result, case['case_id'], digest(case))
    before = len(sent)
    monkeypatch.delenv(profile.credential_env)
    assert run_direct(case, tmp_path, profile, source_revision='a'*40, budget_microusd=cap) == result
    assert len(sent) == before
    if failure == 'unknown': assert result['budget']['unknown_hold_microusd'] > 0
    with pytest.raises(FrameworkError):
        run_direct(case, tmp_path, profile, source_revision='b'*40, budget_microusd=cap)


@pytest.mark.parametrize('metric,raw,valid,score', [
    ('idea_overlap','**Rating:** 4\n**Explanation:** An observed distinction.',True,4),
    ('idea_overlap','**Rating:** 11\n**Explanation:** Outside.',False,None),
    ('idea_overlap','**Rating:** 7 or 8\n**Explanation:** Ambiguous.',False,None),
    ('idea_overlap','Rating: 7',False,None),
    ('novelty','1. Hypothesis B: Distinct.\n2. Hypothesis A: Reference.',True,1),
    ('feasibility','1. **Hypothesis A** Reference.\n2. **Hypothesis B** Candidate.',True,0),
    ('novelty','1. Hypothesis A: First.\n2. Hypothesis A: Repeated.',False,None),
    ('novelty','1. Hypothesis B: Truncated.',False,None),
])
def test_dual_parser_retains_official_result_without_accepting_ambiguous_scores(metric, raw, valid, score):
    parsed = ev.parse_dual(metric, raw)
    assert parsed['status'] == ('valid' if valid else 'invalid')
    assert parsed.get('score') == score
    assert 'official' in parsed and 'strict' in parsed


@pytest.mark.parametrize('rating,valid,score', [
    ('2', True, 2), ('3/10', True, 3), ('7.5/10', True, 7),
    ('11', False, None), ('0', False, None), ('7 or 8', False, None),
    ('7; confidence 8', False, None), ('NaN', False, None),
])
def test_whole_bold_rating_is_opt_in_and_preserves_official_extraction(rating, valid, score):
    raw = '**Rating: '+rating+'**\n\n**Explanation:** A **bounded** distinction.'
    old = ev.parse_dual('idea_overlap', raw)
    new = ev.parse_dual('idea_overlap', raw, parser_version=ev.MARKDOWN_PARSER)
    assert old['status'] == 'invalid' and old['parser_version'] == ev.DUAL_PARSER
    assert new['status'] == ('valid' if valid else 'invalid')
    assert new.get('score') == score
    assert new['official'] == old['official']
    assert ev.parse_dual('idea_overlap', raw) == old
    if valid:
        assert new['strict']['score'] == float(rating.split('/')[0])
        assert new['strict']['explanation'] == 'A **bounded** distinction.'


@pytest.mark.parametrize('raw', [
    '**Rating: 4\n**Explanation:** Unclosed rating.',
    '**Rating: 4**\n**Rating: 5**\n**Explanation:** Duplicate.',
    '**Rating: 4**\nNo explanation label.',
    '**Rating: 4**\n**Explanation:**',
])
def test_markdown_parser_does_not_repair_ambiguous_or_truncated_answers(raw):
    assert ev.parse_dual('idea_overlap', raw, parser_version=ev.MARKDOWN_PARSER)['status'] == 'invalid'


def test_markdown_reparse_does_not_change_ranking_validation():
    for raw in ('1. Hypothesis B: First.\n2. Hypothesis A: Second.',
                '1. Hypothesis B: First.\n2. Hypothesis B: Repeated.',
                '1. Hypothesis A: Only.'):
        old = ev.parse_dual('novelty', raw)
        new = ev.parse_dual('novelty', raw, parser_version=ev.MARKDOWN_PARSER)
        assert {k:v for k,v in new.items() if k != 'parser_version'} == {
            k:v for k,v in old.items() if k != 'parser_version'}
    with pytest.raises(FrameworkError, match='Unknown parser'):
        ev.parse_dual('idea_overlap', 'Rating: 4\nExplanation: Valid.', parser_version='unknown')


def test_comparison_binding_budget_and_arm_isolation(bundle, protocol, tmp_path, monkeypatch):
    cases, _, _ = ib.build_sample(*fixture_release())
    for case in cases: ib.publish(tmp_path/'frozen/public'/(case['case_id']+'.json'), case)
    comparison = prepare_comparison(tmp_path/'frozen', tmp_path/'subset', [1,2], prior_consumed_microusd=40_715_541)
    assert comparison['planned_per_arm'] == 2
    with pytest.raises(FrameworkError):
        prepare_comparison(tmp_path/'frozen', tmp_path/'too-expensive', list(range(1,13)), prior_consumed_microusd=40_715_541)
    system = ev.freeze_evaluation(tmp_path/'subset', tmp_path/'exports', tmp_path/'system-eval', source=tmp_path/'official', arm='system')
    assert ev.load_bundle(system)['planned_denominator'] == 2
    assert system['budget_microusd'] == 1_000_000
    profile = maximum_profile(model='deepseek-flash'); monkeypatch.setenv(profile.credential_env, 'fixture')
    sent = []
    async def send(prepared, configured):
        sent.append(prepared.body)
        return _raw(prepared, content='{"hypotheses":["An exact baseline."]}', model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    for case in cases[:2]:
        result = run_direct(case, tmp_path/'direct', profile, source_revision='a'*40)
        ib.publish(tmp_path/'direct-exports'/(case['case_id']+'.json'), result)
    direct = ev.freeze_evaluation(tmp_path/'subset', tmp_path/'direct-exports', tmp_path/'direct-eval', source=tmp_path/'official', arm='direct')
    assert all(c['status'] == 'generated' and c['arm'] == 'direct' for c in ev.load_bundle(direct)['cases'])
    altered = deepcopy(direct); altered['cases'][0]['arm'] = 'system'
    with pytest.raises(FrameworkError): ev.load_bundle(altered)
    root = tmp_path/'judge'
    judge = maximum_profile(model='alternate-judge'); monkeypatch.setenv(judge.credential_env, 'fixture')
    async def judge_send(prepared, configured):
        text = '**Rating:** 4\n**Explanation:** Fixed.' if prepared.body['messages'][0]['content'].startswith('Rating') else '1. Hypothesis B: First.\n2. Hypothesis A: Second.'
        return _raw(prepared, content=text, model=judge.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', judge_send)
    evaluated = ev.judge_bundle(direct, protocol, judge, root, alternate_judge_model=judge.model)
    assert len(evaluated) == 2 and evaluated[0]['scores']['idea_overlap']['score'] == 4
    assert json.loads((root/'batch.json').read_text())['per_case_cap_microusd'] == 500_000
    with pytest.raises(FrameworkError):
        ev.judge_bundle(system, protocol, judge, root, alternate_judge_model=judge.model)
    exported = json.loads((tmp_path/'direct-exports'/(cases[0]['case_id']+'.json')).read_text())
    exported['hypotheses'] = ['Edited after generation.']
    with pytest.raises(FrameworkError): validate_export(exported, cases[0]['case_id'], digest(cases[0]))
