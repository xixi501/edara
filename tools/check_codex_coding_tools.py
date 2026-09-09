"""Inspect the installed CLI's real tool request against a local fake provider.

No subscription or paid API is used. A deliberately unadvertised command call
must be rejected by the dispatcher, not merely discouraged by a prompt.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
from threading import Thread

from edara.agent.codex_coding import DISABLED_FEATURES, coding_command, coding_environment
from edara.agent.contracts import canonical_json_bytes


def check(executable, directory):
    directory.mkdir(parents=True, exist_ok=False)
    home, temporary = directory / 'home', directory / 'temporary'
    home.mkdir()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            request = json.loads(body)
            requests.append(request)
            index = len(requests)
            if index == 1:
                item = dict(type='function_call', id='fc_probe', call_id='call_probe',
                    name='exec_command', arguments=json.dumps({'cmd':'echo FORBIDDEN_EXECUTION_PROBE'}))
            else:
                item = dict(type='message', id='msg_probe', role='assistant', status='completed',
                    content=[dict(type='output_text', text='Coding isolation probe complete.', annotations=[])])
            response = dict(id='resp_probe_' + str(index), object='response', status='completed', output=[item],
                model='gpt-5.6-luna', usage=dict(input_tokens=1, output_tokens=1, total_tokens=2))
            events = [dict(type='response.created', response=dict(response, status='in_progress', output=[])),
                      dict(type='response.output_item.added', output_index=0, item=item),
                      dict(type='response.output_item.done', output_index=0, item=item),
                      dict(type='response.completed', response=response)]
            payload = ''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    command = coding_command(executable, directory=directory)
    settings = {
        'model_provider':'"isolation_probe"',
        'model_providers.isolation_probe.name':'"local-code-only-probe"',
        'model_providers.isolation_probe.base_url':json.dumps(f'http://127.0.0.1:{server.server_port}/v1'),
        'model_providers.isolation_probe.wire_api':'"responses"',
        'model_providers.isolation_probe.requires_openai_auth':'false',
        'model_providers.isolation_probe.request_max_retries':'0',
        'model_providers.isolation_probe.stream_max_retries':'0',
        'model_providers.isolation_probe.stream_idle_timeout_ms':'5000',
        'features.enable_request_compression':'false',
    }
    for key,value in settings.items():
        command += ['--config', key+'='+value]
    try:
        completed = subprocess.run([*command, '-'], input=b'Return a short completion message. Do not execute anything.',
            capture_output=True, timeout=60, env=coding_environment(home, temporary), cwd=directory)
        stdout, stderr, returncode = completed.stdout, completed.stderr, completed.returncode
    except subprocess.TimeoutExpired as error:
        stdout, stderr, returncode = error.stdout or b'', error.stderr or b'', None
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
    (directory / 'stdout.jsonl').write_bytes(stdout)
    (directory / 'stderr.log').write_bytes(stderr)
    (directory / 'provider-requests.json').write_bytes(canonical_json_bytes({'requests':requests}))
    # Some CLI builds put namespaced tools in developer messages rather than
    # the top-level Responses tools field. Both surfaces are actual tools.
    tools = list(requests[0].get('tools', [])) if requests else []
    if requests:
        for item in requests[0].get('input', []):
            tools.extend(item.get('tools', []))
    # update_plan only changes Codex's in-memory progress display; it cannot execute or access resources.
    absent = bool(requests) and all(t.get('type') == 'function' and t.get('name') == 'update_plan' for t in tools)
    outputs = [item for r in requests[1:] for item in r.get('input', [])
               if isinstance(item, dict) and item.get('type') == 'function_call_output'
               and item.get('call_id') == 'call_probe']
    denial = any('unknown tool' in str(item.get('output', '')).lower()
                 or 'unrecognized' in str(item.get('output', '')).lower()
                 or 'unsupported call:' in str(item.get('output', '')).lower() for item in outputs)
    record = dict(schema_version='edara.codex-tool-boundary-check/v1',
        executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
        disabled_features=list(DISABLED_FEATURES), tools=tools, returncode=returncode,
        execution_tools_absent=absent, forced_execution_rejected=denial,
        verdict='passed' if absent and denial and returncode == 0 else 'blocked')
    (directory / 'verdict.json').write_bytes(canonical_json_bytes(record))
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--codex', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = check(args.codex, args.output)
    print(json.dumps(result, ensure_ascii=True))
    raise SystemExit(0 if result['verdict'] == 'passed' else 1)
