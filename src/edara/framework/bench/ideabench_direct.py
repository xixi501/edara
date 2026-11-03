"""One direct hypothesis request through the existing R2 client and ledger."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .ideabench import load_case, publish, CONCISE_OUTPUT_REQUIREMENT, CONCISE_OUTPUT_VERSION
from ..domain.contracts import FrameworkError
from ..execution.store import digest

EXPORT = 'ideabench-direct-export/v1'
SYSTEM = ('Propose one research hypothesis from the supplied public task and three background abstracts. '
          'Use their insights without copying their ideas. Return only JSON with exactly one key '
          '"hypotheses", whose value is a list containing one English paragraph. ' + CONCISE_OUTPUT_REQUIREMENT)


def parse(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as error:
        raise FrameworkError('benchmark_direct_invalid', 'Direct reply is not a JSON object') from error
    if (not isinstance(value, dict) or set(value) != {'hypotheses'}
            or not isinstance(value['hypotheses'], list) or len(value['hypotheses']) != 1
            or not isinstance(value['hypotheses'][0], str) or not value['hypotheses'][0].strip()):
        raise FrameworkError('benchmark_direct_invalid', 'Exactly one nonempty hypothesis is required')
    return [' '.join(value['hypotheses'][0].split())]


def run_direct(case_path, root, profile, *, source_revision, budget_microusd=1_000_000):
    from ..execution.context import execution_scope, job_scope
    from ..execution.service import RuntimeService
    from ..p1a.db import Database
    from ..p1a.client import LiveModelClient
    from ..policy.entrypoints import start_job, finish_job
    case = load_case(case_path)
    if (not re.fullmatch(r'[a-f0-9]{40}', source_revision or '') or type(budget_microusd) is not int
            or not 0 < budget_microusd <= 1_000_000):
        raise FrameworkError('benchmark_config_invalid', 'Direct arm requires a source commit and bounded explicit budget')
    user = json.dumps({'task': case['topic'], 'references': case['references']}, ensure_ascii=False, sort_keys=True)
    request = {'protocol': 'ideabench-direct-attempt/v1', 'arm': 'direct', 'public_case': case,
        'system': SYSTEM, 'user': user, 'output_guidance_version': CONCISE_OUTPUT_VERSION,
        'profile': profile.model_dump(mode='json'), 'source_revision': source_revision, 'budget_microusd': budget_microusd}
    root = Path(root)/case['case_id']
    publish(root/'request.json', request)
    if (root/'result.json').exists():
        result = json.loads((root/'result.json').read_text())
        if result.get('request_sha256') != digest(request):
            raise FrameworkError('benchmark_input_changed', 'Saved direct response has a different frozen request')
        return result
    result = {'schema_version': EXPORT, 'arm': 'direct', 'case_id': case['case_id'],
        'public_case_sha256': digest(case), 'setting': case['setting'], 'request_sha256': digest(request),
        'source_revision': source_revision, 'request': request, 'status': 'missing', 'hypotheses': [],
        'scientifically_reviewed': False}
    db = Database(root/'research.db')
    try:
        runtime = RuntimeService(db.conn); runtime.initialize()
        key = 'ideabench-direct:' + case['case_id']
        prior = db.fetchone('SELECT execution_id FROM execution_commands WHERE idempotency_key=?', (key,))
        if prior:
            saved = runtime.get_execution(prior['execution_id'])
            if saved['status'] == 'completed' and saved['result']:
                publish(root/'result.json', saved['result'])
                return saved['result']
        with execution_scope(db, kind='ideabench_direct', source='cli', actor='ideabench-direct',
                config={'mode': 'live', 'model': profile.model_dump(mode='json'), 'request_sha256': digest(request)},
                budget_microusd=budget_microusd, idempotency_key=key,
                execution_id=prior['execution_id'] if prior else None) as execution:
            job = start_job(db, kind='ideabench_direct', phase='benchmark_direct',
                            payload={'request_sha256': digest(request)}, reuse_terminal=True)
            client = LiveModelClient(db, profile, budget_microusd=budget_microusd, phase='benchmark_direct')
            try:
                with job_scope(db, job):
                    raw = client.complete_text(SYSTEM, user, job_id=job, kind='ideabench_direct')
                    result.update(raw=raw, raw_sha256=digest(raw), call_id=client.last_call_id,
                                  response_model=client.last_output_receipt['response_model'])
                    result.update(hypotheses=parse(raw), status='generated')
                    finish_job(db, job, result={'status': 'generated', 'call_id': client.last_call_id})
            except FrameworkError as error:
                result.update(reason=error.code, call_id=client.last_call_id)
                finish_job(db, job, status='blocked', error=error, result={'status': 'missing', 'reason': error.code})
            result.update(execution_id=execution['execution_id'], budget=runtime.budget())
            runtime.finish(execution['execution_id'], result=result)
            publish(root/'result.json', result)
            return result
    finally:
        db.close()


def validate_export(exported, case_id, public_sha256):
    request = exported.get('request', {})
    public = load_case(request.get('public_case'))
    expected_user = json.dumps({'task': public['topic'], 'references': public['references']}, ensure_ascii=False, sort_keys=True)
    if (exported.get('schema_version') != EXPORT or exported.get('arm') != 'direct'
            or exported.get('case_id') != case_id or exported.get('public_case_sha256') != public_sha256
            or exported.get('scientifically_reviewed') is not False or exported.get('status') not in {'generated', 'missing'}
            or exported.get('request_sha256') != digest(request) or request.get('arm') != 'direct'
            or digest(public) != public_sha256 or request.get('system') != SYSTEM or request.get('user') != expected_user
            or exported.get('source_revision') != request.get('source_revision')):
        raise FrameworkError('benchmark_evaluation_invalid', 'Direct candidate binding differs')
    if exported['status'] == 'generated':
        if (exported.get('raw_sha256') != digest(exported.get('raw'))
                or exported.get('hypotheses') != parse(exported.get('raw'))):
            raise FrameworkError('benchmark_evaluation_invalid', 'Direct hypothesis differs from its exact response')
    elif exported.get('hypotheses') != []:
        raise FrameworkError('benchmark_evaluation_invalid', 'Missing direct output cannot supply a hypothesis')
