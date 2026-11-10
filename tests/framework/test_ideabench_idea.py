"""Idea-level KDD exports preserve one terminal candidate and missing cases."""
from __future__ import annotations

import json
import sqlite3

from edara.framework.bench import ideabench as ib
from edara.framework.bench import ideabench_eval as ev
from edara.framework.bench.ideabench_idea import (
    CANDIDATE_SCHEMA,
    EXTERNAL_SCHEMA,
    export_idea_case,
    import_external_candidate,
    native_projection,
    select_terminal_idea,
)
from edara.framework.bench.ideabench_idea_report_v2 import build_three_arm_idea_report
from edara.framework.bench.ideabench_maturity import _projection, export_maturity_case
from edara.framework.bench.ideabench_run import workspace_for
from edara.framework.bench.ideabench_idea_report import build_idea_report
from edara.framework.execution.store import digest
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_ideabench import case
from tests.framework.test_research_versions import idea_request, research
from tests.framework.test_dfs_projection import _tree


def _workspace_copy(db, workspace):
    workspace.mkdir(parents=True)
    target = sqlite3.connect(workspace / 'research.db')
    db.conn.backup(target)
    target.close()


def test_export_idea_selects_terminal_authored_head_without_review(case, research, tmp_path):
    db, service, contract = research
    first = service.create_version(idea_request(contract, key='idea-first'))
    second = service.create_version(idea_request(
        contract, head=first['version_id'], key='idea-second',
        payload={**first['payload'], 'prediction': 'The revised contrast changes the revised outcome.'}))
    root = tmp_path / 'runs'
    workspace = workspace_for(case, root)
    _workspace_copy(db, workspace)
    ib.publish(root / case['case_id'] / 'attempt.json', {
        'case_sha256': digest(case), 'source_revision': 'a' * 40,
        'config': {'p2_model_config': {'model': 'deepseek-flash'},
                   'p2_critic_model_config': {'model': 'GLM-5.3-flash'}},
    })
    value = export_idea_case(case, [root], tmp_path / 'exports')
    assert value['status'] == 'available'
    assert value['candidate_version_id'] == second['version_id']
    assert value['candidate_source'] == 'authored-last'
    assert value['candidate_text'] == 'Measure the bridge under two contrasting conditions. The revised contrast changes the revised outcome.'
    assert value['candidate_sha256'] == digest(value['candidate_text'])
    assert value['model_profile']['model'] == 'deepseek-flash'
    assert value['review_profile']['model'] == 'GLM-5.3-flash'
    assert value['qualification']['qualification'] != 'eligible'


def test_export_idea_missing_workspace_is_explicit(case, tmp_path):
    value = export_idea_case(case, [tmp_path / 'empty'], tmp_path / 'exports')
    assert value['schema_version'] == CANDIDATE_SCHEMA
    assert value['status'] == 'missing'
    assert value['missing_reason'] == 'workspace_missing'
    assert value['candidate_text'] == ''


def test_external_candidate_import_is_single_and_hash_bound(case, tmp_path):
    raw = tmp_path / 'raw.json'
    raw.write_text(json.dumps({
        'status': 'available',
        'candidate_text': 'A single external hypothesis.',
        'source_revision': 'b' * 40,
        'model_profile': {'model': 'deepseek-flash'},
        'retrieval_receipts': {'query_count': 1},
        'raw_output': '{"Short Hypothesis": "A single external hypothesis."}',
        'source_commit': 'c' * 40,
    }))
    value = import_external_candidate(case, raw, tmp_path / 'external')
    assert value['schema_version'] == EXTERNAL_SCHEMA
    assert value['status'] == 'available'
    assert value['candidate_sha256'] == digest(value['candidate_text'])
    assert value['raw_output_sha256'] == digest(value['raw_output'])


def test_external_candidate_import_records_ai_scientist_v2_arm(case, tmp_path):
    raw = tmp_path / 'raw.json'
    raw.write_text(json.dumps({
        'status': 'available',
        'candidate_text': 'An AI Scientist hypothesis.',
        'source_revision': 'd' * 40,
        'model_profile': {'model': 'deepseek-flash'},
        'retrieval_receipts': {'query_count': 2},
        'raw_output': '{"Short Hypothesis": "An AI Scientist hypothesis."}',
        'source_commit': 'e' * 40,
    }))
    value = import_external_candidate(
        case, raw, tmp_path / 'external', arm='ai-scientist-v2')
    assert value['arm'] == 'ai-scientist-v2'
    assert value['status'] == 'available'


def test_idea_freeze_accepts_available_and_missing_denominators(case, tmp_path, monkeypatch):
    from tests.framework.test_ideabench import fixture_release
    values = fixture_release(1)
    cases, golds, _ = ib.build_sample(*values, count=1)
    public = cases[0]
    gold = golds[public['case_id']]
    monkeypatch.setattr(ev, 'read_release', lambda _: values)
    batch = tmp_path / 'batch'
    manifest = {
        'schema_version': ib.BATCH_SCHEMA,
        'revision': ib.REVISION,
        'planned_denominator': 1,
        'setting': public['setting'],
        'budget_microusd': {'evaluation': 500_000},
        'cases': [{'case_id': public['case_id'], 'sha256': digest(public)}],
    }
    ib.publish(batch / 'manifest.json', manifest)
    ib.publish(batch / 'private' / (public['case_id'] + '.json'), gold)
    ib.publish(batch / 'public' / (public['case_id'] + '.json'), public)
    text = 'A frozen idea candidate.'
    candidate = {
        'schema_version': CANDIDATE_SCHEMA,
        'case_id': public['case_id'],
        'public_case_sha256': digest(public),
        'setting': public['setting'],
        'split': 'development',
        'arm': 'edara',
        'status': 'available',
        'candidate_text': text,
        'candidate_sha256': digest(text),
        'source_revision': 'a' * 40,
        'candidate_source': 'authored-last',
    }
    exports = tmp_path / 'exports'
    ib.publish(exports / (public['case_id'] + '.json'), candidate)
    bundle = ev.freeze_idea_evaluation(batch, exports, tmp_path / 'bundle', arm='edara', source=tmp_path)
    assert ev.load_bundle(bundle)['cases'][0]['status'] == 'available'
    assert ev.load_bundle(bundle)['cases'][0]['word_count'] == 4
    missing = {**candidate, 'status': 'missing', 'candidate_text': '', 'candidate_sha256': None,
               'missing_reason': 'no_idea'}
    missing_exports = tmp_path / 'missing-exports'
    ib.publish(missing_exports / (public['case_id'] + '.json'), missing)
    bundle = ev.freeze_idea_evaluation(batch, missing_exports, tmp_path / 'missing-bundle', arm='edara', source=tmp_path)
    assert ev.load_bundle(bundle)['cases'][0]['status'] == 'missing'


def test_native_projection_requires_both_native_fields():
    assert native_projection({'mechanism': 'A mechanism.', 'prediction': 'A prediction.'}) == 'A mechanism. A prediction.'
    assert native_projection({'mechanism': 'A mechanism.'}) == ''


def test_terminal_selection_prefers_the_active_route(research):
    db, _, _ = research
    first, second = _tree(research)
    candidate, source, options = select_terminal_idea(db.conn)
    assert source == 'active-path-last'
    assert candidate['version_id'] == first[0]['version_id']
    assert set(options) == {first[0]['version_id'], second[0]['version_id']}


def test_idea_report_pairs_the_same_topic_and_keeps_metrics_separate(case, tmp_path, monkeypatch):
    from tests.framework.test_ideabench import fixture_release
    values = fixture_release(1)
    cases, golds, _ = ib.build_sample(*values, count=1)
    public = cases[0]
    gold = golds[public['case_id']]
    monkeypatch.setattr(ev, 'read_release', lambda _: values)
    batch = tmp_path / 'batch'
    ib.publish(batch / 'manifest.json', {
        'schema_version': ib.BATCH_SCHEMA, 'revision': ib.REVISION, 'planned_denominator': 1,
        'setting': public['setting'], 'budget_microusd': {'evaluation': 500_000},
        'cases': [{'case_id': public['case_id'], 'sha256': digest(public)}],
    })
    ib.publish(batch / 'private' / (public['case_id'] + '.json'), gold)
    bundles = {}
    for arm, text in (('edara', 'An E-DARA hypothesis.'), ('evoscientist', 'An EvoScientist hypothesis.')):
        exports = tmp_path / (arm + '-exports')
        candidate = {
            'schema_version': CANDIDATE_SCHEMA if arm == 'edara' else EXTERNAL_SCHEMA,
            'case_id': public['case_id'], 'public_case_sha256': digest(public),
            'setting': public['setting'], 'split': 'development', 'arm': arm,
            'status': 'available', 'candidate_text': text, 'candidate_sha256': digest(text),
            'source_revision': ('a' if arm == 'edara' else 'b') * 40,
        }
        ib.publish(exports / (public['case_id'] + '.json'), candidate)
        bundles[arm] = ev.freeze_idea_evaluation(
            batch, exports, tmp_path / (arm + '-bundle'), arm=arm, source=tmp_path)
    for arm in ('edara', 'evoscientist'):
        ib.publish(tmp_path / arm / 'judge' / public['case_id'] / 'result.json', {
            'status': 'evaluated',
            'scores': {
                'idea_overlap': {'status': 'valid', 'score': 8 if arm == 'edara' else 4},
                'novelty': {'status': 'valid', 'score': 1 if arm == 'edara' else 0},
                'feasibility': {'status': 'valid', 'score': 1},
            },
        })
        ib.publish(tmp_path / arm / 'semantic' / 'semantic-results.json', {
            'cases': [{'case_id': public['case_id'], 'status': 'valid',
                'bert_score': {'f1': .5}, 'rouge_score': {'rouge1': .2, 'rougeL': .1},
                'bleu_score': {'bleu': 0.0}}],
        })
    report = build_idea_report(
        edara_bundle=bundles['edara'], edara_judge=tmp_path / 'edara' / 'judge',
        edara_semantic=tmp_path / 'edara' / 'semantic',
        evoscientist_bundle=bundles['evoscientist'],
        evoscientist_judge=tmp_path / 'evoscientist' / 'judge',
        evoscientist_semantic=tmp_path / 'evoscientist' / 'semantic',
        output=tmp_path / 'report',
    )
    assert report['paired_denominator'] == 1
    assert report['metrics']['idea_overlap']['left_wins'] == 1
    assert report['metrics']['idea_overlap']['right_wins'] == 0


def test_three_arm_report_keeps_edara_source_cohorts_separate(
        case, tmp_path, monkeypatch):
    from tests.framework.test_ideabench import fixture_release
    values = fixture_release(1)
    cases, golds, _ = ib.build_sample(*values, count=1)
    public = cases[0]
    gold = golds[public['case_id']]
    monkeypatch.setattr(ev, 'read_release', lambda _: values)
    batch = tmp_path / 'batch'
    ib.publish(batch / 'manifest.json', {
        'schema_version': ib.BATCH_SCHEMA, 'revision': ib.REVISION,
        'planned_denominator': 1, 'setting': public['setting'],
        'budget_microusd': {'evaluation': 500_000},
        'cases': [{'case_id': public['case_id'], 'sha256': digest(public)}],
    })
    ib.publish(batch / 'private' / (public['case_id'] + '.json'), gold)
    bundles = {}
    arms = (
        ('edara', 'A source-bound E-DARA hypothesis.'),
        ('evoscientist', 'An EvoScientist hypothesis.'),
        ('ai-scientist-v2', 'An AI Scientist hypothesis.'),
    )
    for index, (arm, text) in enumerate(arms):
        exports = tmp_path / (arm + '-exports')
        candidate = {
            'schema_version': CANDIDATE_SCHEMA if arm == 'edara' else EXTERNAL_SCHEMA,
            'case_id': public['case_id'], 'public_case_sha256': digest(public),
            'setting': public['setting'], 'split': 'development', 'arm': arm,
            'status': 'available', 'candidate_text': text,
            'candidate_sha256': digest(text),
            'source_revision': str(index + 1) * 40,
        }
        ib.publish(exports / (public['case_id'] + '.json'), candidate)
        bundles[arm] = ev.freeze_idea_evaluation(
            batch, exports, tmp_path / (arm + '-bundle'), arm=arm, source=tmp_path)
        ib.publish(tmp_path / arm / 'judge' / public['case_id'] / 'result.json', {
            'status': 'evaluated',
            'scores': {
                'idea_overlap': {'status': 'valid', 'score': 8 - index},
                'novelty': {'status': 'valid', 'score': 1 - (index > 1)},
                'feasibility': {'status': 'valid', 'score': 1},
            },
        })
        ib.publish(tmp_path / arm / 'semantic' / 'semantic-results.json', {
            'cases': [{'case_id': public['case_id'], 'status': 'valid',
                'bert_score': {'f1': .5 - index / 100},
                'rouge_score': {'rouge1': .2 - index / 100,
                                'rougeL': .1 - index / 100},
                'bleu_score': {'bleu': 0.0}}],
        })
    report = build_three_arm_idea_report(
        edara_bundle=bundles['edara'],
        edara_judge=tmp_path / 'edara' / 'judge',
        edara_semantic=tmp_path / 'edara' / 'semantic',
        evoscientist_bundle=bundles['evoscientist'],
        evoscientist_judge=tmp_path / 'evoscientist' / 'judge',
        evoscientist_semantic=tmp_path / 'evoscientist' / 'semantic',
        ai_scientist_v2_bundle=bundles['ai-scientist-v2'],
        ai_scientist_v2_judge=tmp_path / 'ai-scientist-v2' / 'judge',
        ai_scientist_v2_semantic=tmp_path / 'ai-scientist-v2' / 'semantic',
        output=tmp_path / 'report-v2',
    )
    assert report['schema_version'] == 'ideabench-idea-comparison-report/v2'
    assert report['planned_denominator'] == 1
    source = '1' * 40
    assert report['pairings']['edara-evoscientist'][
        'source_cohorts'][source]['paired_denominator'] == 1
    assert report['pairings']['edara-evoscientist'][
        'source_cohorts'][source]['metrics']['idea_overlap']['left_wins'] == 1
    assert report['pairings']['evoscientist-ai-scientist-v2'][
        'paired_denominator'] == 1
    pair_report = build_three_arm_idea_report(
        edara_bundle=bundles['edara'],
        edara_judge=tmp_path / 'edara' / 'judge',
        edara_semantic=tmp_path / 'edara' / 'semantic',
        ai_scientist_v2_bundle=bundles['ai-scientist-v2'],
        ai_scientist_v2_judge=tmp_path / 'ai-scientist-v2' / 'judge',
        ai_scientist_v2_semantic=tmp_path / 'ai-scientist-v2' / 'semantic',
        output=tmp_path / 'report-pair',
    )
    assert pair_report['arms_included'] == ['edara', 'ai-scientist-v2']
    assert set(pair_report['pairings']) == {'edara-ai-scientist-v2'}
    assert 'evoscientist' not in pair_report['arms']


def test_maturity_proposal_projection_uses_parent_idea_prediction(
        case, research, tmp_path):
    db, service, contract = research
    from tests.framework.test_research_versions import approve
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea, key='maturity-idea')
    method = service.create_version(VersionRequest(
        artifact_id='method-mature', kind='method', expected_head=None,
        topic_contract_version=contract['version_id'],
        dependency_version_ids=(idea['version_id'],),
        idempotency_key='method-mature', reason='Design a mature contrast',
        execution_context=ExecutionContext(source='test', actor='designer'),
        payload={
            'title': 'Mature method',
            'steps': ['Assign units to the contrasting conditions.'],
            'validation': ['Compare the preregistered observable.'],
            'required_evidence': ['e1'],
        },
    ))
    approve(db, service, method, key='maturity-method')
    proposal = service.create_version(VersionRequest(
        artifact_id='proposal-mature', kind='proposal', expected_head=None,
        topic_contract_version=contract['version_id'],
        dependency_version_ids=(method['version_id'],),
        idempotency_key='proposal-mature',
        reason='Present the mature design',
        execution_context=ExecutionContext(source='test', actor='editor'),
        payload={
            'title': 'Mature proposal',
            'problem': 'The contrast remains unresolved.',
            'gap': 'No controlled contrast is available.',
            'idea': 'Measure the mature two-condition contrast.',
            'method': method['payload']['steps'],
            'validation': method['payload']['validation'],
            'rq_coverage': {'rq-1': 'direct'},
            'claims': [{
                'section': 'problem',
                'text': 'A bounded source observation motivates the design.',
                'evidence_ids': ['e1'],
            }],
        },
    ))
    root = tmp_path / 'runs'
    workspace = workspace_for(case, root)
    _workspace_copy(db, workspace)
    ib.publish(root / case['case_id'] / 'attempt.json', {
        'case_sha256': digest(case), 'source_revision': 'f' * 40,
        'config': {'proposal_model_config': {'model': 'deepseek-flash'}},
    })
    value = export_maturity_case(
        case, [root], tmp_path / 'maturity', stage='proposal')
    assert value['status'] == 'available'
    assert value['candidate_version_id'] == proposal['version_id']
    assert value['parent_idea_version_id'] == idea['version_id']
    assert value['candidate_text'] == (
        'Measure the mature two-condition contrast. '
        'The contrast changes the observable outcome.'
    )
    assert value['projection'] == (
        'mature/proposal-idea-plus-parent-prediction/v1')


def test_plan_projection_is_the_exact_terminal_hypothesis():
    projected = _projection('plan', {
        'payload': {'hypothesis': '  A mature\n hypothesis.  '},
    }, service=None)
    assert projected['text'] == 'A mature hypothesis.'
    assert projected['projection'] == 'mature/plan-hypothesis/v1'
