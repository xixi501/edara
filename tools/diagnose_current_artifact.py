"""Freeze and independently score one partial research design; never run research."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import provider_response_content
from edara.agent.research_context import request_token_upper_bound
from edara.artifacts import atomic_write_bytes, atomic_write_json
from edara.llm.client import decode_chat_response
from evaluation.acceptance_probe import _probe, MESSAGES
from evaluation.arac_proposal_rules import AracEvaluationError
from evaluation.current_artifact_diagnosis import (
    digest, packet_from_export, judge_messages, score_response, render_markdown, render_html,
    inspect_unaccepted_response,
)


def write_once(path, raw):
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError('Frozen diagnosis file changed: ' + path.name)
    else:
        atomic_write_bytes(path, raw)


def prepare(output, exported, verdict, case_root):
    output.mkdir(parents=True, exist_ok=True)
    export_raw, verdict_raw = exported.read_bytes(), verdict.read_bytes()
    packet = packet_from_export(export_raw, verdict_raw)
    case = output / 'case'
    case.mkdir(exist_ok=True)
    files = {}
    for name in ('GivenTopic-Inspiration.md', 'IdeaDetails.md', 'Principle.md', 'Benchmark.json'):
        raw = (case_root / name).read_bytes()
        write_once(case / name, raw)
        files[name] = dict(sha256=digest(raw), size_bytes=len(raw))
    messages = judge_messages(packet, case)
    write_once(output / 'packet.json', canonical_json_bytes(packet))
    write_once(output / 'messages.json', canonical_json_bytes(messages))
    source = dict(schema_version='edara.current-artifact-diagnosis-freeze/v1',
        packet_sha256=digest(canonical_json_bytes(packet)),
        messages_sha256=digest(canonical_json_bytes(messages)), case_files=files,
        request_input_bound=request_token_upper_bound(messages),
        source_export_sha256=digest(export_raw), source_verdict_sha256=digest(verdict_raw),
        source_state_ref=packet['source_state_ref'])
    write_once(output / 'freeze.json', canonical_json_bytes(source))
    return source


def run(output, config):
    frozen = json.loads((output / 'freeze.json').read_bytes())
    packet_raw, messages_raw = (output / 'packet.json').read_bytes(), (output / 'messages.json').read_bytes()
    if digest(packet_raw) != frozen['packet_sha256'] or digest(messages_raw) != frozen['messages_sha256']:
        raise ValueError('Diagnosis input changed after freezing.')
    packet, messages = json.loads(packet_raw), json.loads(messages_raw)
    if config['campaign']['bucket'] != 'judge' or config['model'] != 'deepseek-flash':
        raise ValueError('Current diagnosis uses the explicitly selected Flash judge and original judge allocation.')
    write_once(output / 'judge-config.json', canonical_json_bytes(config))
    common = {key: config[key] for key in ('campaign', 'model', 'base_url', 'api_key_env')}
    def probe_check(text):
        if json.loads(text) != {'probe': 'ok'}:
            raise ValueError('Judge capability response differs.')
        return {'probe': 'ok'}
    probe_parameters = dict(config['parameters'], max_tokens=1024,
        request_options={'thinking': {'type': 'disabled'}})
    probe = _probe(directory=output/'probe', **common, parameters=probe_parameters,
        messages=MESSAGES, schema='edara.current-artifact-judge-probe/v1',
        validate_content=probe_check, observation_id='isolated-judge-capability',
        expected_bucket='judge', input_bound=4096)
    if probe['status'] != 'passed':
        return {'status': 'probe_failed', 'reason_code': probe['reason_code']}
    result = None
    for index in (1, 2):
        directory = output / f'judge-{index}'
        def validate(text):
            return score_response(packet, json.loads(text))
        result = _probe(directory=directory, **common, parameters=config['parameters'],
            messages=messages, schema='edara.current-artifact-judge-call/v1',
            validate_content=validate, observation_id='partial-proposal-'+str(index),
            expected_bucket='judge', input_bound=request_token_upper_bound(messages), timeout=300)
        if result['status'] == 'passed':
            report = dict(result['decision'], judge_identity=dict(model=config['model'],
                reported_model=result['response_model'], version='DeepSeek-V4.1-Flash'),
                judge_request_sha256=result['request_sha256'], judge_response_sha256=result['response_sha256'],
                judge_budget=result['budget'], scoring_calls=index, capability_probe_calls=1)
            write_once(output/'score.json', canonical_json_bytes(report))
            write_once(output/'说明.md', render_markdown(report).encode())
            write_once(output/'说明.html', render_html(report).encode())
            return dict(status='passed', score=report['assessed_score'], maximum=30,
                        source_state_ref=report['source_state_ref'], budget=result['budget'])
        if index == 2 or not (directory/'response.bin').exists():
            break
        response = decode_chat_response((directory/'response.bin').read_bytes(), streaming=False)
        content = provider_response_content(response)
        try:
            validate(content)
        except (json.JSONDecodeError, AracEvaluationError) as error:
            # Only correct a malformed evaluation response. Never retry a low score,
            # an unavailable provider, an unknown delivery, or a billing error.
            messages = messages + [dict(role='assistant', content=content),
                dict(role='user', content='Correct only this output-contract error: '+str(error)
                    +'\nKeep the same frozen source and rubric. Return the complete strict JSON object.')]
        else:
            break
    summary = dict(status='unavailable', reason_code=result['reason_code'] if result else 'not_run')
    atomic_write_json(output/'unavailable.json', summary)
    return summary


def inspect_saved(output):
    """Produce an explicitly unaccepted diagnosis without any model call."""
    frozen = json.loads((output/'freeze.json').read_bytes())
    raw = (output/'packet.json').read_bytes()
    if digest(raw) != frozen['packet_sha256']:
        raise ValueError('Diagnosis packet changed after freezing.')
    packet = json.loads(raw)
    directory = output/'judge-2' if (output/'judge-2'/'response.bin').exists() else output/'judge-1'
    receipt = json.loads((directory/'result.json').read_bytes())
    response_raw = (directory/'response.bin').read_bytes()
    if digest(response_raw) != receipt['response_sha256']:
        raise ValueError('Saved judge response differs from its receipt.')
    response = decode_chat_response(response_raw, streaming=False)
    payload = json.loads(provider_response_content(response))
    report = inspect_unaccepted_response(packet, payload)
    report.update(judge_identity=dict(configured_model=receipt['configured_model'],
        reported_model=receipt['response_model'], version='DeepSeek-V4.1-Flash'),
        judge_request_sha256=receipt['request_sha256'], judge_response_sha256=receipt['response_sha256'],
        judge_budget=receipt['budget'], scoring_calls=int(directory.name.rsplit('-', 1)[1]),
        capability_probe_calls=1, offline_inspection=True)
    write_once(output/'preliminary-score.json', canonical_json_bytes(report))
    write_once(output/'说明.md', render_markdown(report).encode())
    write_once(output/'说明.html', render_html(report).encode())
    return dict(status=report['status'], original_model_score=report['original_model_score'],
                citation_checked_score=report['citation_checked_score'],
                citation_checked_maximum=report['citation_checked_maximum'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    freeze = sub.add_parser('prepare')
    freeze.add_argument('--export', dest='exported', type=Path, required=True)
    freeze.add_argument('--verdict', type=Path, required=True)
    freeze.add_argument('--case-root', type=Path, required=True)
    freeze.add_argument('--output', type=Path, required=True)
    score = sub.add_parser('score')
    score.add_argument('--output', type=Path, required=True)
    score.add_argument('--config', type=Path, required=True)
    inspect = sub.add_parser('inspect', help='Inspect retained responses without calling a model.')
    inspect.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == 'prepare':
        result = prepare(args.output, args.exported, args.verdict, args.case_root)
    elif args.action == 'inspect':
        result = inspect_saved(args.output)
    else:
        result = run(args.output, json.loads(args.config.read_bytes()))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('status', 'passed') == 'passed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
