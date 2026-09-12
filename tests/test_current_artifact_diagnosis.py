import json

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import StateStoreError
from evaluation.current_artifact_diagnosis import digest, packet_from_export, score_response, judge_messages
from test_arac_proposal_rules import _judge_payload


def exported_fixture():
    state = dict(schema_version='edara.agent-state-ref/v2', run_id='synthetic', sequence=1, sha256='a'*64)
    rows = []
    def material(schema, **fields):
        value = dict(schema_version=schema, **fields)
        raw = canonical_json_bytes(value)
        ref = dict(schema_version='edara.agent-object-ref/v2', run_id='synthetic', kind='research_artifact',
                   object_schema=schema, sha256=digest(raw), size_bytes=len(raw))
        rows.append(dict(ref=ref, value=value, stage='test'))
        return ref['sha256']
    view = material('edara.proposal-evidence-view/v3', materials=['Evidence one.'])
    candidate = material('edara.hypothesis-candidate/v1', evidence_view_sha256=view, claim='Evidence one.')
    method = material('edara.method-design/v1', candidate_sha256=candidate, evidence_view_sha256=view)
    plan = material('edara.minimum-experiment-plan/v2', candidate_sha256=candidate, method_sha256=method,
                    datasets='Use DatasetA.')
    material('edara.diagnostic-execution-card/v2', candidate_sha256=candidate, method_sha256=method,
             experiment_plan_sha256=plan, evidence_view_sha256=view)
    material('edara.experiment-checker/v2', forbidden='CHECKER_SCORE_SENTINEL')
    material('edara.experiment-implementation/v4', forbidden='TRIAL_RESULT_SENTINEL')
    exported = dict(state_ref=state, materials=rows, status={'status': 'paused'}, completion=None)
    verdict = dict(state_ref=state, audit=dict(head=state, verdict='passed'))
    return exported, verdict


def test_partial_design_packet_excludes_results_and_rejects_changed_bindings(tmp_path):
    exported, verdict = exported_fixture()
    packet = packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))
    assert 'CHECKER_SCORE_SENTINEL' not in packet['proposal']
    assert 'TRIAL_RESULT_SENTINEL' not in packet['proposal']
    assert packet['target_status'] == 'partial_exploratory_design'
    assert packet['related_work']['score'] is None
    scored = score_response(packet, _judge_payload(packet['proposal'], 'full'))
    assert scored['assessed_score'] == 30 and scored['proposal_total'] is None
    assert scored['total_100'] is None and scored['experiment']['score'] is None
    for name, text in {'GivenTopic-Inspiration.md': 'Original topic', 'IdeaDetails.md': 'EVALUATOR_ONLY_SENTINEL',
                       'Principle.md': '\n'.join(f'## Principle {i}: Principle\nDefinition' for i in range(1, 6)),
                       'Benchmark.json': '{}'}.items():
        (tmp_path/name).write_text(text, encoding='utf-8')
    messages = judge_messages(packet, tmp_path)
    assert 'EVALUATOR_ONLY_SENTINEL' in json.dumps(messages)
    assert 'EVALUATOR_ONLY_SENTINEL' not in json.dumps(packet)
    exported['materials'][0]['value']['materials'] = ['changed']
    with pytest.raises(StateStoreError, match='original reference'):
        packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))
    exported, verdict = exported_fixture()
    verdict['audit']['head'] = dict(verdict['state_ref'], sequence=2)
    with pytest.raises(StateStoreError, match='matching recorded'):
        packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))


def test_fixed_design_rejects_invented_score_evidence():
    exported, verdict = exported_fixture()
    packet = packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))
    response = _judge_payload(packet['proposal'], 'full')
    response['principles'][0]['evidence'] = ['Invented improvement after formal experiment.']
    with pytest.raises(ValueError, match='evidence'):
        score_response(packet, response)


def test_unaccepted_diagnosis_preserves_model_score_and_excludes_affected_sections():
    from evaluation.current_artifact_diagnosis import inspect_unaccepted_response, render_html, render_markdown
    exported, verdict = exported_fixture()
    packet = packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))
    response = _judge_payload(packet['proposal'], 'full')
    response['diagnostics'] = response['proposal_details'].pop('diagnostics')
    response['principles'][1]['evidence'] = ['Evidence.']
    before = canonical_json_bytes(response)
    report = inspect_unaccepted_response(packet, response)
    assert canonical_json_bytes(response) == before
    assert report['original_judge'] == response
    assert report['original_model_score'] == 30
    assert report['assessed_score'] is None and report['strict_validation'] == 'not_passed'
    assert report['citation_checked_score'] == report['citation_checked_maximum'] == 27
    assert report['section_audit'][1]['status'] == 'citation_review_needed'
    assert report['section_audit'][1]['citations'][0]['original_quote'] == 'Evidence.'
    assert report['format_projections'][0]['source'] == '/diagnostics'
    assert 'preliminary-score.json' in render_html(report)
    assert '严格引用验收未通过' in render_markdown(report)
    with pytest.raises(ValueError):
        score_response(packet, report['judge'])
    response['principles'][0]['score'] = 100
    with pytest.raises(ValueError):
        inspect_unaccepted_response(packet, response)


@pytest.mark.parametrize('malformed_first', [False, True])
def test_real_entry_repairs_only_format_and_never_retries_a_low_score(tmp_path, monkeypatch, malformed_first):
    from tools import diagnose_current_artifact as tool
    exported, verdict = exported_fixture()
    packet = packet_from_export(canonical_json_bytes(exported), canonical_json_bytes(verdict))
    raw = canonical_json_bytes(packet)
    messages = [{'role': 'user', 'content': packet['proposal']}]
    message_raw = canonical_json_bytes(messages)
    (tmp_path/'packet.json').write_bytes(raw)
    (tmp_path/'messages.json').write_bytes(message_raw)
    (tmp_path/'freeze.json').write_bytes(canonical_json_bytes(dict(packet_sha256=digest(raw), messages_sha256=digest(message_raw))))
    calls = []
    def fake_probe(**kwargs):
        calls.append(kwargs)
        assert kwargs['expected_bucket'] == 'judge'
        assert kwargs['campaign']['bucket'] == 'judge'
        if kwargs['schema'].endswith('probe/v1'):
            return dict(status='passed')
        directory = kwargs['directory']
        directory.mkdir(exist_ok=True)
        if malformed_first and directory.name == 'judge-1':
            (directory/'response.bin').write_text(json.dumps(dict(choices=[dict(message=dict(content='{bad'))])), encoding='utf-8')
            return dict(status='failed', reason_code='JSONDecodeError')
        decision = kwargs['validate_content'](json.dumps(_judge_payload(packet['proposal'], 'none')))
        return dict(status='passed', decision=decision, response_model='deepseek-flash',
                    request_sha256='a'*64, response_sha256='b'*64, budget={'bucket':'judge'})
    monkeypatch.setattr(tool, '_probe', fake_probe)
    result = tool.run(tmp_path, dict(campaign={'bucket':'judge'}, model='deepseek-flash',
        base_url='https://api.deepseek.com', api_key_env='DEEPSEEK_API_KEY',
        parameters={'max_tokens':16384}))
    assert result['status'] == 'passed' and result['score'] == 0
    assert len(calls) == (3 if malformed_first else 2)
    saved = json.loads((tmp_path/'score.json').read_bytes())
    assert saved['proposal_total'] is None and saved['scoring_calls'] == (2 if malformed_first else 1)
