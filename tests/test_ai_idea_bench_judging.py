"""Real priced transport and persistence, with synthetic HTTP only."""
from copy import deepcopy
import io
import json

import pytest

from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.store_v2 import StateStoreError
from edara.llm.client import LLMClient
from evaluation import ai_idea_bench as bench
from evaluation import ai_idea_bench_judging as judging
from budget_fixture import _policy, BASE_URL
from test_ai_idea_bench import case, packet, evidence_diagnostics, specificity_diagnostics


@pytest.fixture(autouse=True)
def legacy_recovery_context(monkeypatch):
    """This suite uses saved synthetic submissions; native attribution is separate."""
    from evaluation import proposal_response_diagnostics as response_diagnostics
    monkeypatch.setattr(response_diagnostics, 'development_context',
        lambda view: dict(response_recoveries=[]))


def setup(tmp_path, monkeypatch, *, unknown=False, invalid=False, scope=6_000_000):
    policy = _policy(max_calls=30, max_cost=30_000_000, max_tokens=2_000_000)
    policy['pricing'].append(dict(policy['pricing'][0], model='model-b', response_model_aliases=['model-b', 'MODEL-B']))
    binding = create_usd_campaign(tmp_path/'campaign', policy=policy,
        scope_limits_microusd={judging.SCOPE:scope, 'generation':24_000_000})
    def setting(model):
        return dict(base_url=BASE_URL, api_key_env='BENCH_TEST_KEY', identity=dict(model_id=model),
            parameters=dict(max_tokens=400, temperature=0, request_options={}, response_format_json=True))
    config = dict(campaign=binding, billing_policy=policy, network=dict(mode='strict', proxy=dict(mode='direct')),
        roles=dict(judge_a=setting('model-a'), judge_b=setting('model-b')),
        benchmark_judges=[dict(judge_id='judge-a', model_family='family-a', role='judge_a'),
                          dict(judge_id='judge-b', model_family='family-b', role='judge_b')])
    p = packet()
    projected = bench.project_packet_unchecked(p)
    submission = dict(schema_version=bench.SUBMISSION, output={k:projected[k] for k in ('Motivation', 'Experiment')},
        source_evidence=projected['source_evidence'], review_status='open_issues', selected_candidate_id='selected')
    monkeypatch.setattr(judging, 'build_submission', lambda view:deepcopy(submission))
    sent = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw); self.headers = {'Content-Length':str(len(raw))}
    def live(self, request, url, trace):
        trace.begin(); trace.finish('success'); trace.before_write()
        payload = json.loads(request.data)
        sent.append(payload)
        if unknown:
            raise TimeoutError('Synthetic missing response')
        instruction = payload['messages'][0]['content']
        if '"motivation_similarity"' in instruction:
            diagnostics = evidence_diagnostics('no_issues_found')
            if payload['model'] == 'model-a':
                diagnostics['evidence_use'].update(status='issues_found', findings=[dict(claim='Mechanism transfers',
                    use_id='use-main', evidence_ids=['evidence-a'], reason='Source condition is missing from target claim')])
            answer = dict(motivation_similarity=dict(rating=0 if invalid else 2, explanation='motivation'), diagnostics=diagnostics)
        elif '"experiment_plan_similarity"' in instruction:
            answer = dict(experiment_plan_similarity=dict(rating=4, explanation='method'), diagnostics=specificity_diagnostics())
        else:
            answer = dict(motivation=dict(alignment=3, comments='topic'), experiment_plan=dict(alignment=4, comments='topic'))
        return Response(json.dumps(dict(model='MODEL-B' if payload['model']=='model-b' else payload['model'],
            choices=[dict(finish_reason='stop', message=dict(content=json.dumps(answer)))],
            usage=dict(prompt_tokens=100, completion_tokens=80, total_tokens=180))).encode())
    monkeypatch.setenv('BENCH_TEST_KEY', 'fake-only')
    monkeypatch.setattr(LLMClient, '_open_live', live)
    return config, sent, submission


def run(case, config, tmp_path, **kwargs):
    public, private = bench.prepare_case(case)
    with CampaignLedger(config['campaign'], scope_id=judging.SCOPE) as ledger:
        return judging.evaluate(public, private, view='synthetic', config=config, ledger=ledger,
            root=tmp_path/'evaluation', **kwargs)


def test_two_families_six_scores_alias_and_replay_without_new_billing(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch)
    report = run(case, config, tmp_path)
    assert report['status'] == 'completed' and report['scored_calls'] == report['planned_calls'] == 6
    assert len(sent) == 6
    assert report['review_status'] == 'open_issues' and report['experiment_status'] == 'not_run'
    assert report['outcomes'][1]['score']['motivation_similarity']['rating'] == 2
    assert report['outcomes'][2]['score']['experiment_plan_similarity']['rating'] == 4
    assert report['outcomes'][1]['score']['diagnostics']['evidence_use']['status'] == 'issues_found'
    assert report['outcomes'][4]['score']['diagnostics']['evidence_use']['status'] == 'no_issues_found'
    replay = run(case, config, tmp_path, replay_only=True)
    assert replay['status'] == 'completed' and len(sent) == 6
    assert all(o['observations'][0]['response_reused'] for o in replay['outcomes'])
    assert LLMClient._budget_ledger is None


def test_invalid_scores_are_retained_in_denominator(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch, invalid=True)
    report = run(case, config, tmp_path)
    assert report['status'] == 'incomplete' and report['scored_calls'] == 4 and len(report['outcomes']) == 6
    assert len(sent) == 6
    raw = json.loads((tmp_path/'evaluation/scores/judge-a-motivation_similarity-raw.json').read_bytes())
    assert raw['motivation_similarity']['rating'] == 0
    assert len(list((tmp_path/'evaluation/reports').glob('*.json'))) == 1


def test_unknown_dispatch_is_charged_and_never_automatically_retried(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch, unknown=True)
    report = run(case, config, tmp_path)
    assert report['scored_calls'] == 0 and len(sent) == 6
    report = run(case, config, tmp_path)
    assert report['scored_calls'] == 0 and len(sent) == 6
    with CampaignLedger(config['campaign'], scope_id=judging.SCOPE) as ledger:
        assert ledger.receipt()['totals']['charged_cost_microusd'] > 0
        assert all(a['status']=='billing_uncertain' for a in ledger.receipt()['attempts'])


def test_entire_chain_admission_before_first_call(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch, scope=1)
    report = run(case, config, tmp_path)
    assert report['scored_calls'] == 0 and len(report['outcomes']) == 6 and sent == []
    assert all(r['status']=='not_sent' and r['code']=='benchmark_chain_budget' for r in report['outcomes'])


def test_replay_only_missing_response_cannot_send(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch)
    report = run(case, config, tmp_path, replay_only=True)
    assert report['status'] == 'incomplete' and sent == []


def test_family_and_public_answer_binding_fail_before_call(case, tmp_path, monkeypatch):
    config, sent, submission = setup(tmp_path, monkeypatch)
    public, private = bench.prepare_case(case)
    config['benchmark_judges'][1]['model_family'] = 'family-a'
    with pytest.raises(StateStoreError, match='distinct'):
        judging.preview(public, private, submission, config)
    public['topic'] = 'Changed topic'
    with pytest.raises(StateStoreError, match='binding'):
        judging.judge_messages(public, private, submission, 'topic_alignment')
    assert sent == []


def test_missing_native_completion_is_an_incomplete_case_not_filtered(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch)
    def missing(view):
        raise StateStoreError('Synthetic review is unfinished')
    monkeypatch.setattr(judging, 'build_submission', missing)
    report = run(case, config, tmp_path)
    assert report['generation_status'] == 'no_verified_submission'
    assert report['planned_calls'] == 6 and report['scored_calls'] == 0
    assert len(report['outcomes']) == 6 and sent == []
    assert report['metric_types'] == list(judging.METRICS) and report['judge_count'] == 2
    assert all('score' not in r for r in report['outcomes'])
    assert report['budget']['attempted_calls'] == 0


def test_chain_admission_uses_every_applicable_ancestor_allocation(case, tmp_path, monkeypatch):
    config, sent, _ = setup(tmp_path, monkeypatch)
    summary = dict(scope_id=judging.SCOPE, allocations=[
        dict(owner_scope=judging.SCOPE, limit_microusd=6000000, charged_cost_microusd=0,
            member_scopes=[judging.SCOPE]),
        dict(owner_scope='ancestor', limit_microusd=6000000, charged_cost_microusd=6000000,
            member_scopes=['ancestor', judging.SCOPE])])
    monkeypatch.setattr(CampaignLedger, 'scope_budget_summary', lambda ledger: deepcopy(summary))
    report = run(case, config, tmp_path)
    assert sent == [] and report['scored_calls'] == 0
    assert all(r['status']=='not_sent' and r['code']=='benchmark_chain_budget' for r in report['outcomes'])
    assert report['scope_budget'] == summary
