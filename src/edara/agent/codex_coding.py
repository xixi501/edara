"""Code-only Codex turns. The Harness owns files, trials and container access."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

from .container_execution import relative_file
from .contracts import canonical_json_bytes
from .experiment_cycle import CODEX_MODEL, CODEX_REASONING_EFFORT, _d_directory
from .store_v2 import StateStoreError


DISABLED_FEATURES = (
    'shell_tool', 'unified_exec', 'code_mode', 'code_mode_host', 'code_mode_only',
    'deferred_executor', 'apps', 'browser_use', 'browser_use_external',
    'browser_use_full_cdp_access', 'computer_use', 'in_app_browser',
    'multi_agent', 'multi_agent_v2', 'enable_fanout', 'hooks', 'plugins',
    'plugin_sharing', 'remote_plugin', 'workspace_dependencies',
    'skill_mcp_dependency_install', 'tool_suggest', 'image_generation',
    'artifact', 'goals', 'fast_mode', 'shell_snapshot',
)


class InvalidCodingHandoff(StateStoreError):
    """A received candidate is invalid; transport and stored bytes are intact."""
    def __init__(self, message, raw_text):
        super().__init__(message)
        self.raw_text = raw_text


class CodingUnavailable(StateStoreError):
    """A saved coding operation can wait without discarding its pending Skill."""

    def __init__(self, reason_code, message):
        super().__init__(message)
        self.reason_code = reason_code


def coding_command(executable: Path, *, directory: Path, schema: Path | None = None,
                   output: Path | None = None) -> list[str]:
    command = [str(executable), '--ask-for-approval', 'never', 'exec', '--ephemeral',
        '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check', '--sandbox', 'read-only',
        '--model', CODEX_MODEL, '--config', f'model_reasoning_effort="{CODEX_REASONING_EFFORT}"',
        '--config', 'web_search="disabled"', '--config', 'tools.view_image=false',
        '--config', 'mcp_servers={}', '--config', 'shell_environment_policy.inherit="none"',
        '--config', 'service_tier="default"',
        '--cd', str(directory), '--json']
    for feature in DISABLED_FEATURES:
        command += ['--disable', feature]
    if schema is not None:
        command += ['--output-schema', str(schema)]
    if output is not None:
        command += ['--output-last-message', str(output)]
    return command


def coding_environment(home: Path, temporary: Path):
    home, temporary = _d_directory(home), _d_directory(temporary, create=True)
    # An explicitly prepared task home contains only subscription authentication,
    # not the user's executable plugins, skills, hooks or configuration.
    if any((home / name).exists() for name in ('config.toml', 'skills', 'plugins', 'hooks', 'rules')):
        raise StateStoreError('Coding home contains inherited configuration or tools.')
    allowed = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'PATH',
               'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS'}
    environment = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    environment.update(CODEX_HOME=str(home), HOME=str(home), USERPROFILE=str(home),
                       TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary))
    return environment


def coding_schema(*, grouped=False, contract=None):
    string = {'type': 'string'}
    strings = {'type': 'array', 'items': string}
    def obj(properties):
        return dict(type='object', additionalProperties=False,
                    required=list(properties), properties=properties)
    schema = obj(dict(
        status={'type':'string', 'enum':['request_trial', 'ready_for_review', 'design_revision_required', 'resource_required']},
        summary=string,
        files={'type':'array', 'items':obj(dict(path=string, content=string))},
        entrypoint=string, arguments=strings, metrics_path=string,
        correspondence={'type':'array', 'items':obj(dict(step_id=string, paths=strings, description=string))},
        dependency_requests={'type':'array', 'items':obj(dict(name=string, version=string, reason=string))},
        checks=strings,
        metric_checks={'type':'array', 'items':obj(dict(
            metric=string, raw_file=string, column=string,
            reference_column={'type':['string','null'], 'description':
                'Required nonempty CSV column name for mean_difference, mae and rmse. '
                'The checker subtracts this column from column before reduction. '
                'For RMSE against a known zero, write an explicit zero reference column in the raw CSV. '
                'For mean, sum, min, max and count this must be null.'},
            reduction={'type':'string','enum':['mean','sum','min','max','count','mean_difference','mae','rmse']},
            unit=string, expected_count={'type':'integer'},
            where={'type':'array','items':obj(dict(column=string,value=string))},
            absolute_tolerance={'type':'number'}, relative_tolerance={'type':'number'}))},
        output_bindings={'type':'array','items':obj(dict(path=string, step_ids=strings, artifact_ids=strings, description=string))}))
    schema['description'] = (
        'The handoff must preserve the reviewed experiment. For ready_for_review, correspondence '
        'must cover every execution_card.procedures[].step_id and output_bindings must cover every '
        'execution_card.expected_artifacts[].artifact_id with its declared produced_by step. '
        'metric_checks[].metric uses the exact execution_card.measurements[].metric identifiers, '
        'not renamed condition labels. The current scalar result file has the form '
        '{"measurements":[{"metric":"exact identifier","value":0.5,"unit":"declared unit"}]}; '
        'each metric occurs once. CSV filters select exact string column values and expected_count '
        'counts the filtered original samples. Do not manufacture an aggregate row to imitate '
        'independent raw-data verification. If the required measurement cannot be represented by '
        'this contract, explain the specific incompatibility instead of silently averaging conditions '
        'or changing the reviewed metric. Request a trial to check actual execution; do not claim '
        'unexecuted checks have passed.')
    if grouped:
        del schema['properties']['metric_checks']
        schema['required'].remove('metric_checks')
        schema['description'] = (
            'Implement the reviewed design and measurement_plan.payload exactly. The metrics file contains '
            '{"schema_version":"edara.grouped-measurements/v1","measurements":['
            '{"metric":"declared metric","component":"declared component","dimensions":{"condition":"declared value"},'
            '"value":0.5,"unit":"declared unit","sample_count":2,"undefined_reason":null}]}. '
            'Identity is metric + component + dimensions. Emit every declared result group, including descriptive metrics. '
            'Preserve raw CSV tables in the exact reviewed column order and sample identities. Independent recomputation '
            'is performed separately by the Harness: do not provide scalar metric_checks, choose key metrics, fabricate '
            'reference columns, or average away parameter groups. For ready_for_review cover all card procedures and '
            'expected_artifacts in correspondence/output_bindings, and all measurement-plan raw paths. A request_trial '
            'may have unfinished final bindings; return runnable code and use actual feedback before declaring readiness. '
            'Science changes require design_revision_required. Do not claim unexecuted checks passed.')
    if contract is not None:
        properties=schema['properties']['output_bindings']['items']['properties']
        # Other string arrays describe paths, arguments and step IDs, not artifacts.
        properties['artifact_ids']={'type':'array','items':{
            'type':'string','enum':sorted(contract['artifact_producers'])}}
        properties['artifact_ids']['description']=(
            'Only execution-card artifact IDs. A reviewed raw-table path is not an artifact ID; '
            'use [] for auxiliary raw/metric files which have no declared card artifact.')
    return schema


def validate_coding_result(result, *, grouped=False):
    fields = set(coding_schema(grouped=grouped)['properties'])
    if not isinstance(result, dict) or set(result) != fields:
        raise StateStoreError('Codex handoff fields differ.')
    if result['status'] not in coding_schema()['properties']['status']['enum']:
        raise StateStoreError('Codex handoff status is invalid.')
    if not isinstance(result['summary'], str) or not result['summary'].strip():
        raise StateStoreError('Codex must explain its handoff.')
    paths = []
    if not isinstance(result['files'], list):
        raise StateStoreError('Codex files must be structured data.')
    for row in result['files']:
        if not isinstance(row, dict) or set(row) != {'path','content'} or not isinstance(row['content'], str):
            raise StateStoreError('Codex file payload is invalid.')
        paths.append(relative_file(row['path']))
    if len({p.casefold() for p in paths}) != len(paths):
        raise StateStoreError('Codex code files have duplicate portable paths.')
    for group in ('arguments', 'checks'):
        if not isinstance(result[group], list) or any(not isinstance(v, str) or '\x00' in v for v in result[group]):
            raise StateStoreError('Codex program arguments or checks are invalid.')
    if result['status'] in {'request_trial','ready_for_review'}:
        entrypoint = relative_file(result['entrypoint'])
        if not entrypoint.endswith('.py'):
            raise StateStoreError('Codex must provide a relative Python entrypoint.')
        relative_file(result['metrics_path'])
    if not isinstance(result['correspondence'], list) or not isinstance(result['dependency_requests'], list):
        raise StateStoreError('Codex correspondence and dependency requests must be lists.')
    for row in result['correspondence']:
        if (not isinstance(row, dict) or set(row) != {'step_id','paths','description'}
                or not isinstance(row['paths'], list) or not row['paths']
                or any(not isinstance(row[k], str) or not row[k] for k in ('step_id','description'))):
            raise StateStoreError('Codex code correspondence is incomplete.')
        for path in row['paths']:
            relative_file(path)
    for row in result['dependency_requests']:
        if (not isinstance(row, dict) or set(row) != {'name','version','reason'}
                or any(not isinstance(v, str) or not v for v in row.values())):
            raise StateStoreError('Codex dependency request must name a version and reason.')
    from .experiment_measurements import validate_metric_spec
    from edara.errors import ArtifactValidationError
    if (not grouped and not isinstance(result['metric_checks'],list)) or not isinstance(result['output_bindings'],list):
        raise StateStoreError('Codex metric and output bindings must be lists.')
    metric_errors = []
    for index, item in enumerate([] if grouped else result['metric_checks']):
        try:
            validate_metric_spec(metric_specification(item))
            if item['raw_file'] == result['metrics_path'] or not item['raw_file'].endswith('.csv'):
                raise StateStoreError('Metric checks require original CSV rows, not the aggregate metrics file.')
        except (ArtifactValidationError, StateStoreError) as error:
            identity = ({k:item.get(k) for k in ('metric','reduction','reference_column')}
                        if isinstance(item,dict) else item)
            metric_errors.append(f'metric_checks[{index}] {identity!r}: {error}')
    if metric_errors:
        raise StateStoreError('Invalid metric checks:\n' + '\n'.join(metric_errors))
    for row in result['output_bindings']:
        if (not isinstance(row,dict) or set(row) != {'path','step_ids','artifact_ids','description'}
                or not isinstance(row['step_ids'],list) or not row['step_ids']
                or any(not isinstance(s,str) or not s for s in row['step_ids'])
                or not isinstance(row['artifact_ids'],list)
                or any(not isinstance(s,str) or not s for s in row['artifact_ids'])
                or not isinstance(row['description'],str) or not row['description']):
            raise StateStoreError('Codex output correspondence is invalid.')
        relative_file(row['path'])
    return result


def metric_specification(item):
    if not isinstance(item,dict) or not isinstance(item.get('where'),list):
        raise StateStoreError('Metric filter must be a structured list.')
    filters = item['where']
    if any(not isinstance(r,dict) or set(r) != {'column','value'}
           or any(not isinstance(v,str) for v in r.values()) for r in filters):
        raise StateStoreError('Metric filter fields differ.')
    if len({r['column'] for r in filters}) != len(filters):
        raise StateStoreError('Metric filter repeats a column.')
    return {**item, 'where':{r['column']:r['value'] for r in filters}}


def coding_usage(directory):
    """Report only identities and counters emitted by the CLI; missing is unknown."""
    path = Path(directory)/'events.jsonl'
    session, usage = None, None
    history=Path(directory)/'operation-history.json'
    if history.is_file():
        records=json.loads(history.read_bytes())['operations']
        known=[]
        for record in records:
            counters=None
            for line in record['logs'].get('events.jsonl','').splitlines():
                try:event=json.loads(line)
                except json.JSONDecodeError:continue
                if not isinstance(event,dict):continue
                if event.get('type')=='thread.started':session=event.get('thread_id')
                values=event.get('usage')
                if (event.get('type')=='turn.completed' and isinstance(values,dict) and values
                        and all(type(v) is int and v>=0 for v in values.values())):
                    counters={k:(counters or {}).get(k,0)+v for k,v in values.items()}
            known.append(counters)
        if known and all(v is not None for v in known):
            usage={}
            for counters in known:
                for key,value in counters.items():usage[key]=usage.get(key,0)+value
        return dict(session_id=session,usage=usage)
    if not path.is_file():
        return dict(session_id=session,usage=usage)
    for line in path.read_text(encoding='utf-8',errors='replace').splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event,dict):
            continue
        if event.get('type')=='thread.started' and isinstance(event.get('thread_id'),str):
            session = event['thread_id']
        if event.get('type')=='turn.completed' and isinstance(event.get('usage'),dict):
            counters = event['usage']
            if counters and all(type(v) is int and v>=0 for v in counters.values()):
                usage = {key:(usage or {}).get(key,0)+value for key,value in counters.items()}
    return dict(session_id=session,usage=usage)


class CodeOnlyCodex:
    def __init__(self, *, executable: Path, home: Path, tool_attestation: dict, timeout_seconds: int):
        self.executable, self.home = Path(executable), _d_directory(home)
        if (tool_attestation.get('executable_sha256') != hashlib.sha256(self.executable.read_bytes()).hexdigest()
                or tool_attestation.get('disabled_features') != list(DISABLED_FEATURES)
                or tool_attestation.get('execution_tools_absent') is not True
                or tool_attestation.get('forced_execution_rejected') is not True):
            raise StateStoreError('Coding CLI lacks a verified code-only tool boundary.')
        declared = tool_attestation.get('tools')
        if not isinstance(declared,list) or any(t.get('name') != 'update_plan' or t.get('type') != 'function' for t in declared):
            raise StateStoreError('Coding attestation still exposes executable or undeclared tools.')
        self.timeout_seconds = timeout_seconds

    def turn(self, *, directory: Path, bundle: dict, previous: dict | None = None):
        grouped = 'measurement_plan' in bundle
        root = _d_directory(directory, create=True)
        response, schema = root / 'response.json', root / 'schema.json'
        if (root / 'request.json').exists():
            if json.loads((root / 'request.json').read_bytes()) != dict(bundle=bundle, previous=previous):
                raise StateStoreError('Cannot reinterpret a saved coding turn with different inputs.')
            if response.exists():
                return validate_coding_result(json.loads(response.read_bytes()), grouped=grouped)
            raise StateStoreError('An unresolved coding turn must not be blindly repeated.')
        request = dict(bundle=bundle, previous=previous)
        (root / 'request.json').write_bytes(canonical_json_bytes(request))
        schema.write_bytes(canonical_json_bytes(coding_schema(grouped=grouped)))
        prompt = ('Return code as structured file contents. You have no execution tools. '
                  'The Harness writes snapshots and runs trials in the frozen environment. '
                  'Use /inputs for supplied resources, /outputs for outputs, /tmp for temporary files. '
                  'Follow the full reviewed scientific design; request design revision if it must change. '
                  'Do not claim unobserved checks passed. To debug, request_trial with a Python entrypoint '
                  'and program arguments; the next turn receives the actual logs. Files are additions or '
                  'complete replacements relative to the previous snapshot. Never delete trial evidence.\n'
                  + canonical_json_bytes(request).decode())
        command = coding_command(self.executable, directory=root, schema=schema, output=response)
        environment = coding_environment(self.home, root / 'temporary')
        try:
            result = subprocess.run([*command, '-'], input=prompt.encode(), capture_output=True,
                cwd=root, env=environment, timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired as error:
            self._logs(root, error.stdout, error.stderr)
            raise StateStoreError('Codex turn timed out; its partial output remains available.') from error
        self._logs(root, result.stdout, result.stderr)
        if result.returncode or not response.is_file():
            raise StateStoreError('Codex did not finish its structured code-only turn.')
        return validate_coding_result(json.loads(response.read_bytes()), grouped=grouped)

    @staticmethod
    def _logs(root, stdout, stderr):
        for name, value in (('events.jsonl',stdout), ('stderr.log',stderr)):
            data = value.encode('utf-8') if isinstance(value, str) else value or b''
            (root / name).write_bytes(data)
