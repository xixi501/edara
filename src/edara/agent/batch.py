"""A bounded process launcher for native research; scientific scheduling stays native."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
from urllib.parse import urlsplit

from edara.artifacts import atomic_write_json
from .contracts import canonical_json_bytes
from .store_v2 import StateStoreError, _checked_path
from .account_queue import process_lock, lock_owned

SCHEMA = 'edara.research-batch/v1'
BINDING = 'edara.research-batch-binding/v1'


def _hash(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _path(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise StateStoreError('Batch paths must be explicit absolute paths.')
    return _checked_path(Path(value)).resolve()


def _overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def _config(entry):
    from .runtime_config import load_config
    return load_config(_path(entry['config']))


def validate_manifest(value):
    fields = {'schema_version','batch_id','source_root','python','batch_dir','shared_root','accounts','entries'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA:
        raise StateStoreError('Batch manifest schema differs.')
    if not isinstance(value['batch_id'], str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', value['batch_id']):
        raise StateStoreError('Batch identity is invalid.')
    for key in ('source_root','batch_dir','shared_root'):
        _path(value[key])
    # A venv interpreter can be an explicit symlink; it is an executable input,
    # never a mutable StateStore directory. Keep its venv path when launching.
    if (not isinstance(value['python'],str) or not Path(value['python']).is_absolute()
            or not Path(value['python']).is_file()
            or not (_path(value['source_root']) / 'src/edara/agent/cli.py').is_file()):
        raise StateStoreError('Batch Python or source root is unavailable.')
    entries, accounts = value['entries'], value['accounts']
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2 or not isinstance(accounts, list) or not accounts:
        raise StateStoreError('Batch supports one or two isolated native runs.')
    account_keys, account_limits = set(), {}
    for row in accounts:
        if (not isinstance(row, dict) or set(row) - {'base_url','api_key_env','account_id','max_requests'}
                or not {'base_url','api_key_env','account_id'} <= set(row)
                or any(not isinstance(row[k],str) or not row[k] for k in ('base_url','api_key_env','account_id'))
                or type(row.get('max_requests',2)) is not int or row.get('max_requests',2) not in (1,2)
                or not row['base_url'].startswith('https://')
                or not re.fullmatch('[A-Za-z0-9_-]{1,80}', row['account_id'])
                or not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', row['api_key_env'])):
            raise StateStoreError('Batch account metadata is invalid; use credential names only.')
        endpoint = urlsplit(row['base_url'])
        if (not endpoint.netloc or endpoint.username is not None or endpoint.password is not None
                or endpoint.query or endpoint.fragment):
            raise StateStoreError('Account endpoints must not contain credentials or query values.')
        key = row['base_url'].rstrip('/'), row['api_key_env']
        if key in account_keys:
            raise StateStoreError('A provider credential must have one account identity.')
        account_keys.add(key)
        limit = row.get('max_requests',2)
        if account_limits.setdefault(row['account_id'],limit) != limit:
            raise StateStoreError('Aliases for one shared account must use the same request limit.')
    roots = [('batch', _path(value['batch_dir'])), ('shared', _path(value['shared_root']))]
    ids = set()
    for row in entries:
        if (not isinstance(row, dict) or set(row) != {'id','topic','config','run_dir','campaign_dir','budget_microusd'}
                or not isinstance(row['id'],str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', row['id'])
                or row['id'] in ids or type(row['budget_microusd']) is not int or row['budget_microusd'] <= 0):
            raise StateStoreError('Batch entry fields or allocation are invalid.')
        ids.add(row['id'])
        for key in ('topic','config','run_dir','campaign_dir'):
            _path(row[key])
        if not _path(row['topic']).is_file():
            raise StateStoreError('Topic file is unavailable.')
        config = _config(row)
        if config['control']['target'] not in {'proposal-prefix','exploratory-experiment'}:
            raise StateStoreError('Batch runs must target a reviewed design.')
        campaign = config.get('campaign')
        if campaign is None or _path(campaign['directory']) != _path(row['campaign_dir']):
            raise StateStoreError('Batch entry differs from its frozen campaign binding.')
        report = _budget(campaign)
        if report.get('max_cost_microusd') != row['budget_microusd']:
            raise StateStoreError('Batch allocation differs from the campaign ceiling.')
        settings = [*config['roles'].values(), *config.get('decision_services',{}).values()]
        if config.get('subject_api') is not None:
            from .subject_api import subject_api_ports
            ports = list(subject_api_ports(config['subject_api']))
            settings.extend(s for _, s in ports)
            for _, setting in ports:
                ledger = _path(setting['ledger_path'])
                run = _path(row['run_dir'])
                if ledger != _path(row['campaign_dir'])/(campaign['bucket']+'.json') and run not in ledger.parents:
                    raise StateStoreError('Subject ledgers must use their own campaign or remain inside their run.')
        if any((s['base_url'].rstrip('/'),s['api_key_env']) not in account_keys for s in settings):
            raise StateStoreError('Every configured model needs an explicit shared-account mapping.')
        from edara.network_policy import load_network_policy
        run = _path(row['run_dir'])
        cache = load_network_policy(config, config_dir=run).cache_root.resolve()
        if cache != run and run not in cache.parents:
            raise StateStoreError('Batch network caches must stay inside their own run.')
        roots.extend([(row['id'] + '-run', run), (row['id'] + '-campaign', _path(row['campaign_dir']))])
    for index, (name, root) in enumerate(roots):
        if any(_overlap(root, other) for _, other in roots[index + 1:]):
            raise StateStoreError('Batch run, campaign, log and queue roots must not overlap: ' + name)
    return value


def _budget(campaign):
    from .campaign_budget import _effective_campaign, _report
    root = _path(campaign['directory'])
    raw = _checked_path(root/'campaign.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != campaign['manifest_sha256']:
        raise StateStoreError('Frozen campaign manifest changed.')
    manifest = json.loads(raw)
    receipt = json.loads(_checked_path(root/(campaign['bucket']+'.json')).read_bytes())
    _, fen = _effective_campaign(root,manifest,campaign,receipt)
    report = _report(manifest,campaign,receipt,fen)
    amounts = dict(settled_microusd=0, unknown_microusd=0, reserved_microusd=0)
    for row in receipt['attempts']:
        key = ('reserved_microusd' if row['status']=='reserved' else 'unknown_microusd'
               if row['status'] in {'billing_uncertain','estimated'} else 'settled_microusd')
        amounts[key] += row['charged_cost_microusd']
    return dict(report, **amounts)


def _capture(manifest):
    from .runtime import package_sources
    return dict(schema_version=BINDING, manifest=manifest, manifest_sha256=_hash(manifest),
                package_sources=package_sources(),
                input_hashes={row['id']: {key: hashlib.sha256(_path(row[key]).read_bytes()).hexdigest()
                                         for key in ('topic','config')} for row in manifest['entries']})


def read_binding(path):
    value = json.loads(_checked_path(Path(path)).read_bytes())
    if (not isinstance(value, dict) or set(value) != {'schema_version','manifest','manifest_sha256','package_sources','input_hashes'}
            or value['schema_version'] != BINDING or _hash(value['manifest']) != value['manifest_sha256']):
        raise StateStoreError('Batch launch binding changed.')
    return value


def verify_sources(binding):
    from .runtime import package_sources
    root = Path(__file__).resolve().parents[3]
    if root != _path(binding['manifest']['source_root']) or package_sources() != binding['package_sources']:
        raise StateStoreError('Batch source changed; pause workers before rebinding a new version.')


def _verify_inputs(binding):
    for row in binding['manifest']['entries']:
        for key in ('topic','config'):
            if hashlib.sha256(_path(row[key]).read_bytes()).hexdigest() != binding['input_hashes'][row['id']][key]:
                raise StateStoreError('Batch frozen topic or configuration changed.')


def _binding(manifest_path, *, create=False):
    manifest = validate_manifest(json.loads(_checked_path(Path(manifest_path)).read_bytes()))
    root = _path(manifest['batch_dir'])
    path = root / 'binding.json'
    if path.exists():
        binding = read_binding(path)
        if binding['manifest'] != manifest:
            raise StateStoreError('Existing batch manifest is immutable.')
    elif create:
        if root.exists() and any(p.name != '.control.lock' for p in root.iterdir()):
            raise StateStoreError('A new batch requires an empty directory.')
        binding = _capture(manifest)
        atomic_write_json(path, binding)
    else:
        raise StateStoreError('Batch has not been started.')
    return binding


def _worker_lock(manifest, identifier):
    return _path(manifest['batch_dir']) / ('worker-' + identifier + '.lock')


def _spawn(command, *, cwd, env, stdout, stderr):
    options = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, close_fds=True)
    if os.name == 'nt':
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = subprocess.SW_HIDE
        options.update(startupinfo=info, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        options['start_new_session'] = True
    return subprocess.Popen(command, **options)


def launch(manifest_path, *, mode):
    if mode not in {'start','resume'}:
        raise StateStoreError('Unknown batch launch mode.')
    value = validate_manifest(json.loads(Path(manifest_path).read_bytes()))
    root = _path(value['batch_dir'])
    root.mkdir(parents=True, exist_ok=True)
    launched = []
    with process_lock(root / '.control.lock'):
        binding = _binding(manifest_path, create=mode == 'start')
        verify_sources(binding)
        _verify_inputs(binding)
        for row in value['entries']:
            run = _path(row['run_dir'])
            if mode == 'start' and run.exists() and any(run.iterdir()) and not lock_owned(_worker_lock(value,row['id'])):
                raise StateStoreError('Start cannot replace an existing run; use batch resume.')
            if mode == 'resume' and not run.is_dir():
                raise StateStoreError('Resume requires every original run directory.')
        # A resume never resets a run or its campaign; completed boundaries remain paused.
        for row in value['entries']:
            if lock_owned(_worker_lock(value, row['id'])):
                continue
            attempts = root / 'attempts' / row['id']
            latest = sorted(attempts.glob('*/launch.json'), key=lambda p: p.stat().st_mtime_ns) if attempts.exists() else []
            if latest and not latest[-1].with_name('result.json').exists():
                launch_row = json.loads(latest[-1].read_bytes())
                if (launch_row.get('process_identity') is not None
                        and _process_identity(launch_row['pid']) == launch_row['process_identity']):
                    # PID is conservative here only; the worker lock remains the ownership proof.
                    continue
            run = _path(row['run_dir'])
            if mode == 'start' and run.exists() and any(run.iterdir()):
                raise StateStoreError('Start cannot replace an existing run; use batch resume.')
            if mode == 'resume':
                from .runtime import open_store
                with open_store(run, audit_on_open=False) as store:
                    from .runtime import stored_config
                    if stored_config(store) != _config(row) or (run/'inputs/topic.md').read_bytes() != _path(row['topic']).read_bytes():
                        raise StateStoreError('Resume differs from the original run topic or configuration.')
                    control = store.view().get('run_control','current') or {}
                    if control.get('reason_code') == 'stage_boundary_reached' or control.get('status') == 'completed':
                        continue
            identifier = uuid.uuid4().hex
            target = attempts / identifier
            target.mkdir(parents=True)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=str(_path(value['source_root']) / 'src'),
                       EDARA_BATCH_BINDING=str(root / 'binding.json'), EDARA_BATCH_RUN_DIR=row['run_dir'])
            command = [value['python'], '-m', 'edara.agent.batch', '--binding', str(root/'binding.json'),
                       '--entry', row['id'], '--attempt', identifier, '--mode', mode]
            record = dict(schema_version='edara.batch-launch/v1', entry=row['id'], mode=mode,
                          attempt=identifier, pid=None, command=command, run_dir=row['run_dir'],
                          stdout=str(target/'stdout.log'), stderr=str(target/'stderr.log'))
            atomic_write_json(target/'launch.json', record)
            (root/'pause.json').unlink(missing_ok=True)
            try:
                with (target/'stdout.log').open('xb') as out, (target/'stderr.log').open('xb') as err:
                    process = _spawn(command, cwd=value['source_root'], env=env, stdout=out, stderr=err)
                record['pid'] = process.pid
                record['process_identity'] = _process_identity(process.pid)
                atomic_write_json(target/'launch.json', record)
            except Exception as error:
                atomic_write_json(target/'result.json', dict(status='launch_failed', error_type=type(error).__name__))
                raise
            launched.append(record)
    return dict(schema_version='edara.batch-action/v1', action=mode, launched=launched)


def _process_identity(pid):
    # Only the brief launch-to-worker-lock handoff uses this identity. A reused
    # PID cannot block a later resume; ongoing ownership is always the OS lock.
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            created = times[0].dwLowDateTime | times[0].dwHighDateTime << 32
            return str(pid) + ':' + str(created)
        finally:
            kernel.CloseHandle(handle)
    try:
        raw = Path('/proc', str(pid), 'stat').read_text()
        fields = raw[raw.rindex(')')+2:].split()
        return None if fields[0] == 'Z' else str(pid) + ':' + fields[19]
    except (OSError, ValueError, IndexError):
        return None


def status(manifest_path):
    binding = _binding(manifest_path)
    rows = []
    from .runtime import open_store
    from .run_control import run_status
    for row in binding['manifest']['entries']:
        item = dict(id=row['id'], run_dir=row['run_dir'],
                    worker_owned=lock_owned(_worker_lock(binding['manifest'], row['id'])))
        try:
            with open_store(row['run_dir'], audit_on_open=False) as store:
                item.update(run=run_status(store.view(), fast=True), state_ref=store.head().as_dict())
        except (OSError, StateStoreError) as error:
            item['run'] = dict(status='unavailable', error_type=type(error).__name__, message=str(error))
        item['budget'] = _budget(_config(row)['campaign'])
        attempts = _path(binding['manifest']['batch_dir'])/'attempts'/row['id']
        launches = sorted(attempts.glob('*/launch.json'),key=lambda p:p.stat().st_mtime_ns) if attempts.exists() else []
        if launches:
            latest = launches[-1]
            item['launch'] = json.loads(latest.read_bytes())
            item['result'] = json.loads(latest.with_name('result.json').read_bytes()) if latest.with_name('result.json').exists() else None
        rows.append(item)
    queue_path = _path(binding['manifest']['shared_root'])/'slots.sqlite3'
    queue = None
    if queue_path.exists():
        import sqlite3
        with sqlite3.connect(queue_path.as_uri()+'?mode=ro', uri=True) as db:
            queue = dict(waiting=db.execute("SELECT count(*) FROM tickets WHERE phase='waiting'").fetchone()[0],
                         active=db.execute("SELECT count(*) FROM tickets WHERE phase='active'").fetchone()[0],
                         cooldowns=dict(db.execute('SELECT resource,until_time FROM cooldowns')))
    return dict(schema_version='edara.batch-status/v1', batch_id=binding['manifest']['batch_id'], entries=rows, queue=queue)


def pause(manifest_path, *, reason):
    binding = _binding(manifest_path)
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Batch pause requires a reason.')
    root = _path(binding['manifest']['batch_dir'])
    requested = []
    from .runtime import open_store
    from .cooperative_pause import request_pause
    with process_lock(root / '.control.lock'):
        atomic_write_json(root/'pause.json', dict(reason=reason))
        for row in binding['manifest']['entries']:
            if not _path(row['run_dir']).exists():
                continue
            try:
                with open_store(row['run_dir'], audit_on_open=False) as store:
                    requested.append(request_pause(row['run_dir'], run_id=store.run_id, reason=reason))
            except StateStoreError:
                # A starting worker checks the persisted batch pause before opening its run.
                if not lock_owned(_worker_lock(binding['manifest'], row['id'])):
                    raise
    return dict(schema_version='edara.batch-action/v1', action='pause', requests=requested)


def worker(binding_path, entry, attempt, mode):
    binding = read_binding(binding_path)
    manifest = binding['manifest']
    row = next((r for r in manifest['entries'] if r['id'] == entry), None)
    if row is None or not re.fullmatch('[0-9a-f]{32}', attempt) or mode not in {'start','resume'}:
        raise StateStoreError('Batch worker identity is invalid.')
    target = _path(manifest['batch_dir']) / 'attempts' / entry / attempt
    os.environ['EDARA_BATCH_BINDING'] = str(binding_path)
    os.environ['EDARA_BATCH_RUN_DIR'] = row['run_dir']
    result, code = dict(status='failed'), 1
    with process_lock(_worker_lock(manifest, entry)):
        try:
            verify_sources(binding)
            _verify_inputs(binding)
            if (_path(manifest['batch_dir'])/'pause.json').exists():
                result, code = dict(status='paused', reason='batch_pause_before_start'), 2
            else:
                from . import cli
                command = ['research', 'run' if mode == 'start' else 'resume', '--run-dir', row['run_dir'], '--until', 'design_ready']
                if mode == 'start':
                    command.extend(['--topic',row['topic'],'--config',row['config']])
                result, code = cli.execute(cli.parser().parse_args(command))
            return code
        except Exception as error:
            result = dict(status='failed', error_type=type(error).__name__, message=str(error))
            raise
        finally:
            atomic_write_json(target/'result.json', dict(schema_version='edara.batch-worker-result/v1',
                              entry=entry, pid=os.getpid(), exit_code=code, result=result))


def add_parsers(commands):
    batch = commands.add_parser('batch', help='One or two isolated native topic processes')
    sub = batch.add_subparsers(dest='batch_command', required=True)
    for name in ('start','resume','status','pause'):
        command = sub.add_parser(name)
        command.add_argument('--manifest', type=Path, required=True)
        if name == 'pause':
            command.add_argument('--reason', required=True)


def handle(args):
    if args.batch_command in {'start','resume'}:
        return launch(args.manifest, mode=args.batch_command), 0
    if args.batch_command == 'pause':
        return pause(args.manifest, reason=args.reason), 0
    return status(args.manifest), 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binding', type=Path, required=True)
    parser.add_argument('--entry', required=True)
    parser.add_argument('--attempt', required=True)
    parser.add_argument('--mode', choices=('start','resume'), required=True)
    args = parser.parse_args()
    return worker(args.binding,args.entry,args.attempt,args.mode)


if __name__ == '__main__':
    raise SystemExit(main())
