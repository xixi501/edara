import json

import pytest

from edara.llm.response_diagnostics import diagnose_response


def stream(*, content='', reasoning='', finish='stop', omit_finish=False, index=0, done=True):
    choice = dict(index=index, delta=dict(content=content, reasoning_content=reasoning))
    if not omit_finish:
        choice['finish_reason'] = finish
    events = [dict(id='fixture-id', model='fixture-model', choices=[choice]),
              dict(id='fixture-id', model='fixture-model', choices=[], usage=dict(
                  prompt_tokens=9, completion_tokens=8, total_tokens=17,
                  completion_tokens_details=dict(reasoning_tokens=0)))]
    raw = b''.join(b'data: ' + json.dumps(e).encode() + b'\n\n' for e in events)
    return raw + (b'data: [DONE]\n\n' if done else b'')


def test_reasoning_only_without_finish_is_not_a_completed_answer():
    raw = stream(reasoning='private reasoning', omit_finish=True)
    report, response = diagnose_response(raw, streaming=True, transfer={'status': 'complete'})
    assert report['transport_status'] == 'complete' and report['sse_terminated']
    assert report['generation_status'] == 'unknown'
    assert report['output_category'] == 'final_missing'
    assert report['finish_reason_missing_count'] == 1 and report['finish_reason_null_count'] == 0
    assert not report['completed_answer_candidate']
    assert response['choices'][0]['message']['content'] == ''
    assert report['reasoning_chars'] == 17
    assert 'completion_tokens_details.reasoning_tokens_zero_with_reasoning' in report['accounting_warnings']
    assert 'private reasoning' not in json.dumps(report)


@pytest.mark.parametrize('finish,content,thought,category,generation', [
    ('length', '', 'thinking', 'truncated', 'truncated'),
    ('stop', '', '', 'empty', 'completed'),
    (None, '{"probe":"ok"}', '', 'answer_present', 'unknown'),
    ('content_filter', '', '', 'empty', 'filtered'),
    ('stop', '{"probe":"ok"}', 'thinking', 'answer_present', 'completed'),
])
def test_delivery_dimensions_are_separate(finish,content,thought,category,generation):
    report, _ = diagnose_response(stream(content=content,reasoning=thought,finish=finish),streaming=True)
    assert report['output_category'] == category and report['generation_status'] == generation
    assert report['completed_answer_candidate'] is (finish == 'stop' and bool(content))
    assert report['task_validation'] == 'not_performed'


@pytest.mark.parametrize('kind,expected', [
    ('missing_done', 'missing_done'), ('duplicate_done', 'duplicate_done'),
    ('wrong_index', 'unexpected_choice_index'), ('after_done', 'event_after_done'),
    ('bad_json', 'invalid_event_json'), ('mixed_id', 'mixed_response_ids'),
])
def test_structural_errors_do_not_become_answers(kind,expected):
    raw = stream(content='{"probe":"ok"}',index=7 if kind=='wrong_index' else 0,done=kind!='missing_done')
    if kind == 'duplicate_done': raw += b'data: [DONE]\n\n'
    if kind == 'after_done': raw += b'data: {"model":"fixture-model","choices":[]}\n\n'
    if kind == 'bad_json': raw = b'data: malformed\n\n' + raw
    if kind == 'mixed_id': raw = raw.replace(b'fixture-id', b'other-id', 1)
    report, _ = diagnose_response(raw,streaming=True)
    assert expected in report['anomalies'] and not report['completed_answer_candidate']


def test_valid_nonstream_and_partial_stream_stay_distinct():
    raw = json.dumps(dict(model='fixture-model',choices=[dict(finish_reason='stop',
        message=dict(content='{"probe":"ok"}'))])).encode()
    report, response = diagnose_response(raw,streaming=False)
    assert report['completed_answer_candidate'] and report['usage'] is None
    assert 'usage_missing' in report['accounting_warnings']
    report, _ = diagnose_response(stream(content='{"probe":"ok"}'),streaming=True,
        transfer={'status':'interrupted'})
    assert report['generation_status']=='completed' and not report['completed_answer_candidate']


def test_terminal_provider_error_is_not_generated_text():
    raw = stream(reasoning='partial',done=False,omit_finish=True)+b'data: {"error":{"code":503}}\n\n'
    report, response = diagnose_response(raw,streaming=True,transfer={'status':'interrupted'})
    assert report['provider_error_events']==1 and report['generation_status']=='provider_error'
    assert response['choices'][0]['message']['content']==''
