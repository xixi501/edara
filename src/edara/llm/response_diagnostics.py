"""Read-only provider delivery diagnostics; reasoning is never task output.

This prospective diagnostic parser does not change historical response codecs.
It keeps HTTP completion, SSE termination, generation termination, and output
presence separate. Scientific or task validation belongs to the caller.
"""
from __future__ import annotations

import hashlib
import json

SCHEMA = 'edara.provider-delivery-diagnostic/v1'


def diagnose_response(raw: bytes, *, streaming: bool, transfer=None):
    """Return (bounded diagnostic, decoded response or None), preserving facts."""
    anomalies, warnings = [], []
    events, done_count, after_done = [], 0, False
    if streaming:
        try:
            frames, data = [], []
            for line in raw.decode('utf-8').splitlines() + ['']:
                if not line:
                    if data:
                        frames.append('\n'.join(data)); data = []
                elif line.startswith(':'):
                    continue
                elif line.startswith('data:'):
                    data.append(line[5:].lstrip(' '))
                elif line.startswith(('event:', 'id:', 'retry:')):
                    continue
                else:
                    anomalies.append('invalid_sse_field')
            for frame in frames:
                if frame.strip() == '[DONE]':
                    done_count += 1
                    continue
                if done_count:
                    after_done = True
                try:
                    event = json.loads(frame)
                except ValueError:
                    anomalies.append('invalid_event_json'); continue
                if not isinstance(event, dict):
                    anomalies.append('invalid_event_object'); continue
                events.append(event)
        except UnicodeError:
            anomalies.append('invalid_utf8')
        if done_count != 1:
            anomalies.append('missing_done' if not done_count else 'duplicate_done')
        if after_done:
            anomalies.append('event_after_done')
    else:
        try:
            event = json.loads(raw)
            if isinstance(event, dict):
                events = [event]
            else:
                anomalies.append('invalid_response_object')
        except (ValueError, UnicodeError):
            anomalies.append('invalid_response_json')

    models, ids, usage_rows, finishes = [], [], [], []
    content, reasoning = [], []
    missing_finish, null_finish, choice_count, provider_errors = 0, 0, 0, 0
    terminated = False
    for event in events:
        if 'error' in event:
            provider_errors += 1; anomalies.append('provider_error_event')
        model = event.get('model')
        if isinstance(model, str) and model:
            models.append(model)
        if isinstance(event.get('id'), str):
            ids.append(event['id'])
        if isinstance(event.get('usage'), dict):
            usage_rows.append(event['usage'])
        choices = event.get('choices')
        if not isinstance(choices, list):
            anomalies.append('invalid_choices'); continue
        if len(choices) > 1:
            anomalies.append('multiple_choices')
        for choice in choices:
            choice_count += 1
            if not isinstance(choice, dict):
                anomalies.append('invalid_choice'); continue
            if streaming and choice.get('index') != 0 or not streaming and choice.get('index', 0) != 0:
                anomalies.append('unexpected_choice_index')
            message = choice.get('delta' if streaming else 'message')
            if not isinstance(message, dict):
                anomalies.append('invalid_message'); message = {}
            for key, target in [('content', content), ('reasoning_content', reasoning)]:
                text = message.get(key)
                if text is not None:
                    if not isinstance(text, str):
                        anomalies.append('invalid_' + key)
                    else:
                        if terminated and text:
                            anomalies.append('text_after_finish')
                        target.append(text)
            if 'finish_reason' not in choice:
                missing_finish += 1
            elif choice['finish_reason'] is None:
                null_finish += 1
            elif isinstance(choice['finish_reason'], str):
                finishes.append(choice['finish_reason']); terminated = True
            else:
                anomalies.append('invalid_finish_reason')
    if len(set(models)) != 1:
        anomalies.append('model_identity_missing_or_mixed')
    if len(set(ids)) > 1:
        anomalies.append('mixed_response_ids')
    if len(set(finishes)) > 1:
        anomalies.append('conflicting_finish_reasons')
    if not choice_count:
        anomalies.append('missing_choices')
    if not usage_rows:
        warnings.append('usage_missing')
    elif len({json.dumps(row, sort_keys=True) for row in usage_rows}) > 1:
        warnings.append('usage_changed')
    final, thought = ''.join(content), ''.join(reasoning)
    usage = usage_rows[-1] if usage_rows else None
    if thought and isinstance(usage, dict):
        for field in ('completion_tokens_details', 'output_tokens_details'):
            detail = usage.get(field)
            if isinstance(detail, dict) and detail.get('reasoning_tokens') == 0:
                warnings.append(field + '.reasoning_tokens_zero_with_reasoning')
    finish = finishes[-1] if finishes else None
    generation = {'stop': 'completed', 'length': 'truncated', 'content_filter': 'filtered',
                  'tool_calls': 'tool_call', 'function_call': 'tool_call'}.get(finish, 'unknown')
    if provider_errors:
        generation = 'provider_error'
    if len(set(finishes)) > 1:
        generation = 'conflicting'
    category = ('truncated' if generation == 'truncated' else
                'final_missing' if not final.strip() and thought.strip() else
                'empty' if not final.strip() else 'answer_present')
    candidate = (category == 'answer_present' and generation == 'completed' and not anomalies
                 and (transfer or {}).get('status') not in {'interrupted', 'unknown'})
    response = None
    if events and len(set(models)) == 1:
        message = dict(role='assistant', content=final)
        if thought:
            message['reasoning_content'] = thought
        response = dict(model=models[0], choices=[dict(index=0, finish_reason=finish, message=message)])
        if usage is not None:
            response['usage'] = usage
    diagnostic = dict(schema_version=SCHEMA, raw_sha256=hashlib.sha256(raw).hexdigest(),
        raw_bytes=len(raw), transport_status=(transfer or {}).get('status', 'not_observed'),
        streaming=streaming, sse_done_count=done_count if streaming else None,
        sse_terminated=(done_count == 1 and not after_done) if streaming else None,
        event_count=len(events), choice_count=choice_count, provider_error_events=provider_errors,
        finish_reason_missing_count=missing_finish, finish_reason_null_count=null_finish,
        finish_reasons=finishes, generation_status=generation, output_category=category,
        final_chars=len(final), reasoning_chars=len(thought), usage=usage,
        anomalies=sorted(set(anomalies)), accounting_warnings=sorted(set(warnings)),
        completed_answer_candidate=candidate, task_validation='not_performed')
    return diagnostic, response
