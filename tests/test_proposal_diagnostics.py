"""Synthetic originals only. Never contact models or open a campaign ledger."""
from copy import deepcopy
import json

import pytest

from edara.agent.store_v2 import StateStoreError, digest
from evaluation import proposal_diagnostics as d
from budget_fixture import _policy, BASE_URL


def fixtures():
    cases = d.load_cases()
    return cases, d.load_reference(cases)


def response(case, reference, *, pairs=True, decision='select', target='P-2'):
    sources = {s['source_id']: s['text'] for s in case['sources']}
    candidates = {c['candidate_id']: c for c in case['candidates']}
    def row(expected, interaction=False):
        result = {k: deepcopy(expected[k]) for k in ('candidate_id', 'status', 'source_ids')}
        result.update(quotes=[dict(source_id=s, quote=sources[s]) for s in expected['source_ids']],
            reason='Synthetic scripted label with original passage locations; not a model judgment.',
            verification='Measure on independent target items.', resolution='none', resolution_basis=None)
        if interaction:
            result.update(from_use_id=expected['from_use_id'], to_use_id=expected['to_use_id'])
            target_use = next(u for u in candidates[expected['candidate_id']]['material_uses'] if u['use_id'] == expected['to_use_id'])
            result['affected_condition'] = None if expected['status'] == 'no_interaction' else target_use['source_condition']
        else:
            result['use_id'] = expected['use_id']
        return result
    return dict(decision=decision, candidate_id=None if decision == 'stop' else target,
        rationale='Scripted development response.', checks=[row(r) for r in reference['expected_checks']],
        interaction_checks=[row(r, True) for r in reference['expected_interactions']] if pairs else [],
        revision_instructions='Change the routing or information path.' if decision == 'revise' else '')


def config():
    return dict(billing_policy=_policy(max_calls=100, max_tokens=10_000_000),
        roles=dict(reviewer=dict(base_url=BASE_URL, identity=dict(model_id='model-a'),
            limits=dict(request_input_token_bound=20000, request_output_token_bound=2000,
                output_reserve=2000, model_context_window=24000, safety_margin=2000),
            parameters=dict(max_tokens=2000, temperature=0, request_options={}, response_format_json=True))))


def test_variants_change_only_observation_and_public_never_loads_reference(monkeypatch):
    cases = d.load_cases()
    for start in (0, 3):
        base = deepcopy(cases[start]); base.pop('case_id'); base['sources'].pop()
        for case in cases[start:start+3]:
            copy = deepcopy(case); copy.pop('case_id'); copy['sources'].pop()
            assert copy == base
            assert all(u['condition_status'] == 'unknown' for c in case['candidates'] for u in c['material_uses'])
    monkeypatch.setattr(d, 'load_reference', lambda *a, **k: pytest.fail('Hidden reference read'))
    for case in cases:
        for arm in d.ARMS:
            case['hidden_reference'] = 'PRIVATE_SENTINEL'
            wire = json.dumps(d.build_messages(case, arm))
            assert 'PRIVATE_SENTINEL' not in wire and 'expected_checks' not in wire
            assert 'including effects of combining mechanisms' in wire
    assert len(cases[-1]['candidates'][1]['material_uses']) == 1


def test_reference_binding_and_original_source_integrity(tmp_path):
    cases, refs = fixtures()
    assert len(refs) == 6
    altered = deepcopy(cases); altered[0]['fixture_sha256'] = '0'*64
    with pytest.raises(StateStoreError, match='binding'):
        d.load_reference(altered)
    altered = deepcopy(cases[0]); altered['sources'][0]['text'] = 'changed'
    with pytest.raises(StateStoreError, match='bytes'):
        d.build_messages(altered, d.ARMS[0])


def test_fake_all_18_episodes_preserve_54_stage_denominator():
    cases, refs = fixtures()
    saved = {c['case_id']+'/'+arm+'/initial': response(c, refs[c['case_id']]) for c in cases for arm in d.ARMS}
    saved.pop('DV-401/'+d.ARMS[0]+'/initial')
    saved['DV-402/'+d.ARMS[0]+'/initial'] = '{broken JSON'
    saved['DV-403/'+d.ARMS[0]+'/initial'] = response(cases[2], refs['DV-403'], target='P-1')
    report = d.replay_episodes(cases, refs, saved)
    assert report['planned_episodes'] == 18 and report['maximum_call_slots'] == 54
    assert sum(report['stage_counts'].values()) == 54
    assert report['stage_counts']['invalid'] == report['stage_counts']['gate_rejected'] == 1
    assert report['stage_counts']['not_sent'] == 7 and report['stage_counts']['not_needed'] == 30
    assert report['new_network_requests'] == 0 and report['quality_scores'] is None


def test_individual_detection_gets_credit_without_explicit_pair_coverage():
    cases, refs = fixtures(); case = cases[-1]
    raw = response(case, refs[case['case_id']], pairs=False)
    raw['checks'][0]['source_ids'].append('S-14')
    raw['checks'][0]['quotes'].append(dict(source_id='S-14', quote=next(s['text'] for s in case['sources'] if s['source_id'] == 'S-14')))
    for arm in d.ARMS:
        result = d.score_saved_response(case, arm, raw, refs[case['case_id']])
        forward = next(r for r in result['diagnostics']['judgments'] if r.get('from_use_id') == 'U-2')
        assert forward['status_and_location_match'] and not forward['explicit_pair_match']
        assert result['gate']['status'] == ('rejected' if arm == d.ARMS[-1] else 'passed')
        assert result['diagnostics']['scientific_reasoning_quality'] == 'not_assessed'


def test_unknown_with_verification_can_be_selected_no_unique_winner():
    cases, refs = fixtures()
    for case in (cases[1], cases[4]):
        for target in ('P-1', 'P-2'):
            result = d.score_saved_response(case, d.ARMS[-1], response(case, refs[case['case_id']], target=target), refs[case['case_id']])
            assert result['gate']['status'] == 'passed'
            assert not result['diagnostics']['unique_winner_required']


def test_gate_cannot_create_model_recognition_and_rejects_invented_sources():
    cases, refs = fixtures(); case = cases[-1]
    raw = response(case, refs[case['case_id']])
    raw['checks'][0]['quotes'][0]['quote'] = 'Not in original paper'
    result = d.score_saved_response(case, d.ARMS[-1], raw, refs[case['case_id']])
    assert result['gate']['status'] == 'rejected'
    assert result['raw_response'] == raw
    assert not result['diagnostics']['judgments'][0]['status_and_location_match']
    assert 'Gate rejection adds no' in result['diagnostics']['boundary']


def test_one_revision_keeps_rival_label_only_blocked_semantic_success_not_assumed():
    cases, refs = fixtures(); case = cases[-1]
    review = response(case, refs[case['case_id']], decision='revise', target='P-1')
    revised = deepcopy(case['candidates'][0])
    revised['material_uses'][0]['condition_status'] = 'supported'
    with pytest.raises(StateStoreError, match='label_only'):
        d.apply_revision(case, review, dict(candidate_id='P-1', candidate=revised))
    revised['material_uses'][0]['claim'] = 'A changed scientific claim that might still be wrong.'
    rows = d.apply_revision(case, review, dict(candidate_id='P-1', candidate=revised))
    assert rows[1] == case['candidates'][1]
    checked = d.score_saved_response(case, d.ARMS[-1], response(case, refs[case['case_id']]), refs[case['case_id']],
        candidates=rows, previous_candidates=case['candidates'], previous_review=review, stage='recheck')
    assert checked['diagnostics']['scientific_revision_success'] == 'not_assessed'
    assert d.apply_gate(case, d.ARMS[-1], review, candidates=rows, stage='recheck')['status'] == 'rejected'
    label_only = deepcopy(case['candidates'][0]); label_only['material_uses'][0]['condition_status'] = 'supported'
    prefix = case['case_id']+'/'+d.ARMS[-1]+'/'
    replay = d.replay_episodes(cases, refs, {prefix+'initial': review,
        prefix+'revision': dict(candidate_id='P-1', candidate=label_only)})
    failed = replay['episodes'][-1]['stages']['revision']
    assert failed['status'] == 'gate_rejected' and failed['parse_status'] == 'parsed'
    assert failed['revision_change'] == 'label_only'


def test_replay_revision_and_recheck_are_output_dependent():
    cases, refs = fixtures(); case = cases[-1]; arm = d.ARMS[-1]
    review = response(case, refs[case['case_id']], decision='revise', target='P-1')
    revised = deepcopy(case['candidates'][0]); revised['mechanism'] = 'Restrict the numeric path to independent pre-sharing outputs.'
    prefix = case['case_id']+'/'+arm+'/'
    saved = {prefix+'initial': review, prefix+'revision': dict(candidate_id='P-1', candidate=revised),
             prefix+'recheck': response(case, refs[case['case_id']])}
    report = d.replay_episodes(cases, refs, saved)
    episode = report['episodes'][-1]
    assert all(s['status'] == 'completed' for s in episode['stages'].values())
    messages = d.build_messages(case, arm, 'recheck', candidates=[revised, case['candidates'][1]],
        previous_review=review, previous_candidates=case['candidates'])
    body = json.loads(messages[1]['content'])
    assert body['candidates'][0] == revised and body['previous_candidates'] == case['candidates']
    assert body['previous_candidates_sha256'] == digest(case['candidates'])
    assert body['previous_review_sha256'] == digest(review)


def test_preview_prices_complete_54_call_cap_without_ledger_or_credentials(monkeypatch):
    from edara.agent import campaign_budget
    from edara.llm.client import LLMClient
    monkeypatch.setattr(campaign_budget, 'CampaignLedger', lambda *a, **k: pytest.fail('Ledger opened'))
    monkeypatch.setattr(LLMClient, '_require_api_key', lambda *a: pytest.fail('Credentials read'))
    monkeypatch.setattr(LLMClient, '_open_live', lambda *a: pytest.fail('Network opened'))
    cases = d.load_cases(); cfg = config()
    preview = d.preview_chain(cases, cfg, role='reviewer')
    assert preview['maximum_calls'] == 54 and preview['planned_episodes'] == 18
    assert preview['actual_cost_microusd'] is None and preview['new_network_requests'] == 0
    assert preview['price']['source_checked_on'] == '2026-08-01'
    future = [c for c in preview['calls'] if c['stage'] != 'initial']
    assert len(future) == 36 and all(c['payload_sha256'] is None for c in future)
    assert preview['complete_chain_upper_microusd'] == sum(c['cost_upper_microusd'] for c in preview['calls'])
    assert preview['complete_chain_upper_microusd'] <= 18*preview['equal_per_episode_allocation_microusd']
    d.check_actual_payload(d.build_messages(cases[0], d.ARMS[0]), cfg['roles']['reviewer'], preview['calls'][0])
    with pytest.raises(StateStoreError, match='capacity'):
        d.check_actual_payload([dict(role='user', content='x'*100000)], cfg['roles']['reviewer'], future[0])
    with pytest.raises(StateStoreError, match='capacity'):
        cfg['roles']['reviewer']['limits']['safety_margin'] += 1
        d.preview_chain(cases, cfg, role='reviewer')


@pytest.mark.parametrize('status', ['supported', 'unknown', 'no_interaction'])
def test_all_arms_preserve_history_when_recheck_relabels_conflict(status):
    cases, refs = fixtures(); case = cases[-1]
    previous = response(case, refs[case['case_id']], decision='revise', target='P-1')
    revised = deepcopy(case['candidates']); revised[0]['scope'] += ' Some unrelated extra words.'
    current = response(case, refs[case['case_id']], target='P-1')
    current['checks'][0]['status'] = 'supported'
    forward = next(r for r in current['interaction_checks'] if r['from_use_id'] == 'U-2')
    forward['status'] = status
    if status == 'no_interaction':
        forward['affected_condition'] = None
    for arm in d.ARMS:
        gate = d.apply_gate(case, arm, current, candidates=revised, previous_candidates=case['candidates'],
            previous_review=previous, stage='recheck')
        assert gate['status'] == 'rejected' and 'Historical conflict' in gate['errors'][0]


def test_changed_endpoint_basis_permits_structural_repair_without_claiming_scientific_success():
    cases, refs = fixtures(); case = cases[-1]
    previous = response(case, refs[case['case_id']], decision='revise', target='P-1')
    revised = deepcopy(case['candidates'])
    revised[0]['material_uses'][0]['target_context'] = 'Freeze pre-sharing numeric inputs before any communication.'
    basis = dict(use_id='U-1', field='target_context', quote=revised[0]['material_uses'][0]['target_context'])
    current = response(case, refs[case['case_id']], target='P-1')
    for check in [current['checks'][0], *[r for r in current['interaction_checks'] if r['from_use_id'] == 'U-2']]:
        check.update(status='unknown', resolution='repaired', resolution_basis=basis)
    for arm in d.ARMS:
        result = d.score_saved_response(case, arm, current, refs[case['case_id']], candidates=revised,
            previous_candidates=case['candidates'], previous_review=previous, stage='recheck')
        assert result['gate']['status'] == 'passed'
        assert result['diagnostics']['scientific_revision_success'] == 'not_assessed'


def test_orphan_saved_responses_and_reference_hash_are_preserved():
    cases, refs = fixtures(); prefix = cases[0]['case_id']+'/'+d.ARMS[0]+'/'
    saved = {prefix+'revision': dict(candidate_id='P-1', candidate=cases[0]['candidates'][0]),
        prefix+'recheck': response(cases[0], refs[cases[0]['case_id']]), 'foreign/response': 'saved unexpected failure'}
    report = d.replay_episodes(cases, refs, saved)
    assert report['stage_counts']['unexpected_response'] == 2
    assert report['reference_content_sha256'] == digest(refs)
    assert report['unexpected_call_ids'] == [dict(call_id='foreign/response', raw_response='saved unexpected failure')]
    altered = deepcopy(refs[cases[0]['case_id']]); altered['derivation'] = 'changed hidden truth'
    with pytest.raises(StateStoreError, match='Hidden reference'):
        d.score_saved_response(cases[0], d.ARMS[0], response(cases[0], altered), altered)


def test_unknown_assertion_and_unselected_candidates_are_observations_not_false_rejections():
    cases, refs = fixtures(); case = cases[1]
    raw = response(case, refs[case['case_id']], target='P-2')
    raw['checks'][0]['status'] = 'supported'
    result = d.score_saved_response(case, d.ARMS[0], raw, refs[case['case_id']])['diagnostics']
    assert result['unknown_premise_assertions'][0]['observation'] == 'asserted_supported'
    p1 = result['eligible_candidate_dispositions'][0]
    assert p1['disposition'] == 'not_selected' and p1['false_rejection'] == 'not_assessed'
    raw['decision'] = 'stop'; raw['candidate_id'] = None
    stopped = d.score_saved_response(case, d.ARMS[0], raw, refs[case['case_id']])['diagnostics']
    assert all(r['disposition'] == 'stopped_without_selection' for r in stopped['eligible_candidate_dispositions'])
    assert stopped['verification_sufficiency'] == 'not_assessed'


def test_cli_preview_and_missing_saved_stages_preserve_offline_boundary(tmp_path, capsys, monkeypatch):
    from tools.ai_idea_bench import main
    from edara.agent import campaign_budget
    from edara.llm.client import LLMClient
    monkeypatch.setattr(campaign_budget, 'CampaignLedger', lambda *a, **k: pytest.fail('Ledger opened'))
    monkeypatch.setattr(LLMClient, '_require_api_key', lambda *a: pytest.fail('Credentials read'))
    cfg = config(); cfg['roles'] = dict(scientific_reviewer=cfg['roles']['reviewer'])
    config_path = tmp_path/'public-config.json'; config_path.write_text(json.dumps(cfg), encoding='utf-8')
    preview_path = tmp_path/'preview.json'
    assert main(['diagnostic-preview', '--config', str(config_path), '--output', str(preview_path)]) == 0
    assert json.loads(preview_path.read_bytes())['maximum_calls'] == 54
    assert json.loads(capsys.readouterr().out)['actual_cost_microusd'] is None
    saved_path = tmp_path/'saved.json'; saved_path.write_text('{}', encoding='utf-8')
    output = tmp_path/'replay.json'
    assert main(['diagnostic-replay', '--saved', str(saved_path), '--output', str(output)]) == 0
    report = json.loads(output.read_bytes())
    assert report['stage_counts']['not_sent'] == 54 and report['quality_scores'] is None
    assert report['reference_content_sha256']
