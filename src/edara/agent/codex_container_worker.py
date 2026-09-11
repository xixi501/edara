"""Fixed container entry: invoke Codex, preserve its handoff, never control Docker.

This file is copied into the read-only coding snapshot and needs only stdlib.
Authentication remains outside the exported output directory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlsplit


def validate_proxy_url(value):
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.port
                 and parsed.username is None and parsed.password is None
                 and parsed.path in {'', '/'} and not parsed.query and not parsed.fragment
                 and not any(c.isspace() for c in value))
    except (TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValueError('Coding proxy requires an explicit HTTP(S) host and port without credentials.')
    return value


def coding_environment(proxy=None):
    environment = dict(PATH='/usr/local/bin:/usr/bin:/bin', HOME='/tmp/codex-home',
        CODEX_HOME='/tmp/codex-home', TMPDIR='/tmp', PYTHONDONTWRITEBYTECODE='1')
    if validate_proxy_url(proxy) is not None:
        environment.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy)
    return environment


def command():
    args = ['codex', '--ask-for-approval', 'never', 'exec', '--ephemeral',
        '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check',
        '--sandbox', 'danger-full-access', '--model', 'gpt-5.6-luna',
        '--config', 'model_reasoning_effort="medium"', '--config', 'service_tier="default"',
        '--config', 'web_search="disabled"', '--config', 'mcp_servers={}',
        '--cd', '/tmp/work', '--json', '--output-schema', '/code/schema.json',
        '--output-last-message', '/outputs/response.json']
    # Execution tools work inside the container. External integrations do not.
    for feature in ('apps', 'browser_use', 'browser_use_external', 'browser_use_full_cdp_access',
                    'computer_use', 'in_app_browser', 'multi_agent', 'multi_agent_v2',
                    'enable_fanout', 'hooks', 'plugins', 'remote_plugin', 'plugin_sharing',
                    'workspace_dependencies', 'skill_mcp_dependency_install', 'fast_mode', 'shell_snapshot'):
        args += ['--disable', feature]
    return [*args, '-']


def main():
    home, work = Path('/tmp/codex-home'), Path('/tmp/work')
    home.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    auth = Path('/subscription/auth.json')
    original_login = auth.read_bytes()
    shutil.copyfile(auth, home / 'auth.json')
    request = json.loads(Path('/code/request.json').read_bytes())
    prompt = (
        'Implement the reviewed experiment as structured file contents. Your tools are inside '
        'an isolated coding container; you cannot run the formal experiment or control Docker. '
        'The Harness creates source snapshots and executes request_trial in the frozen experiment '
        'environment, then returns its actual logs in the next turn. Use /inputs for resources, '
        '/outputs for experiment outputs and /tmp for scratch paths in generated programs. '
        'Do not change scientific conditions, delete previous evidence or claim unobserved checks. '
        'Return design_revision_required if the scientific design must change; resource_required '
        'for missing dependencies. Files are additions or full replacements relative to previous '
        'files. Return all code through the response schema; scratch work is not a handoff.\n'
        'All handoff path fields are portable relative paths: metrics_path and output_bindings.path '
        'are relative to /outputs; files.path and correspondence.paths refer to source files. '
        'Generated Python may use /inputs and /outputs absolute paths. metric_checks must recompute '
        'from original CSV sample rows, never from metrics.json. Use matching CSV columns, '
        'reduction, units and actual sample count.\n'
        + json.dumps(request, ensure_ascii=False))
    environment = coding_environment(request.get('https_proxy'))
    with Path('/outputs/events.jsonl').open('wb') as stdout, Path('/outputs/stderr.log').open('wb') as stderr:
        try:
            result = subprocess.run(command(), input=prompt.encode(), env=environment,
                                    cwd=work, stdout=stdout, stderr=stderr)
        finally:
            # Preserve subscription refresh without exporting it as research material.
            refreshed = home / 'auth.json'
            if (refreshed.is_file() and not refreshed.is_symlink()
                    and refreshed.read_bytes() != original_login and auth.read_bytes() == original_login):
                temporary = auth.with_suffix('.pending')
                shutil.copyfile(refreshed, temporary)
                os.replace(temporary, auth)
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
