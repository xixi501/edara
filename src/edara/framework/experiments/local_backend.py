"""Namespace-free NsJail adapter for an already containerized Linux worker.

No network, fork, shell, writable directory or host Python fallback. The pinned
root contains only declared files. A process may use bounded threads and write
the precreated result/request files. R2 owns intents, costs and recovery.
"""
from __future__ import annotations

import base64
from contextlib import nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import time

from pydantic import Field, model_validator
from ..domain.contracts import Contract, FrameworkError
from ..execution.context import current_context, effect_precondition, require_job
from ..execution.store import canonical, digest, row
from .backend import Limits, ProgramRequest, authorize_program, quote_compute, safe_relative
from .effects import EffectService
from .resources import publish_bytes


POLICY = '''POLICY python {
 ALLOW { read, write, writev, readv, close, close_range, newfstat, newfstatat, newstat, newlstat, statx,
 lseek, open, openat, getdents64, pread64, mmap, mprotect, munmap, mremap, madvise, brk, arch_prctl,
 set_tid_address, set_robust_list, rseq, futex, getrandom, readlink, readlinkat, getcwd,
 getuid, geteuid, getgid, getegid, getpid, getppid, gettid, getpgrp, getgroups,
 clock_gettime, clock_nanosleep, nanosleep, gettimeofday, newuname,
 rt_sigaction, rt_sigprocmask, rt_sigreturn, sigaltstack, pause,
 sched_getaffinity, sched_yield, getrusage, fcntl, access, faccessat, faccessat2,
 poll, ppoll, select, pselect6, epoll_create1, epoll_ctl, epoll_wait, epoll_pwait,
 exit, exit_group, execve, ioctl { cmd == 0x5401 || cmd == 0x5413 || cmd == 0x5451 },
 prlimit64 { pid == 0 && new_rlim == 0 }, prctl { option == 39 },
 clone { (clone_flags & 0x10900) == 0x10900 && (clone_flags & 0x3d0f00) == clone_flags } },
 ERRNO(38) { clone3 }
} USE python DEFAULT ERRNO(1)'''

PYTHON_PROBE_SCRIPT = "import json,sys\nfrom packaging.tags import sys_tags\nfrom packaging.markers import default_environment\njson.dump({'target_tags':[str(x) for x in sys_tags()],'marker_environment':default_environment(),'actual_image_id':json.load(open(sys.argv[1]))['image_id']},open(sys.argv[2],'w'))\n"


class NsJailConfig(Contract):
    endpoint: str
    nsjail_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    launcher_libraries: dict[str, str] = Field(default_factory=dict)
    rootfs_path: str
    rootfs_manifest_path: str
    image_id: str = Field(pattern=r'^sha256:[a-f0-9]{64}$')
    environment_id: str = Field(min_length=1)
    cost_per_hour_microusd: int = Field(ge=0, strict=True)
    gpu_devices: tuple[str, ...] = ()

    @model_validator(mode='after')
    def explicit(self):
        if not self.endpoint.startswith('nsjail:///'):
            raise ValueError('NsJail needs an explicit local executable')
        for name in (self.endpoint[len('nsjail://'):], self.rootfs_path, self.rootfs_manifest_path, *self.launcher_libraries):
            if not Path(name).is_absolute() or '..' in Path(name).parts or name == '/':
                raise ValueError('Local sandbox paths must be explicit absolute paths')
        if self.gpu_devices:
            raise ValueError('This bounded single-process CPU profile does not expose GPU devices')
        if any(len(h) != 64 or any(c not in '0123456789abcdef' for c in h) for h in self.launcher_libraries.values()):
            raise ValueError('Launcher libraries require exact SHA-256 hashes')
        return self


def _file(path, checksum=None):
    path = Path(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents) or not path.is_file():
        raise FrameworkError('environment_identity_conflict', 'Sandbox files must be regular files without symlinks')
    raw = path.read_bytes()
    if checksum and hashlib.sha256(raw).hexdigest() != checksum:
        raise FrameworkError('environment_identity_conflict', 'A frozen sandbox file changed')
    return raw


class NsJailBackend:
    def __init__(self, conn, root, config, *, fault=None):
        config = dict(config)
        self.limits = Limits.model_validate(config.pop('limits', {}))
        self.dependency_environment_id = config.pop('dependency_environment_id', None)
        self.dependency_bytes_limit = config.pop('dependency_bytes_limit', 268435456)
        self.config = NsJailConfig.model_validate(config)
        self.conn, self.root, self.effects = conn, Path(root).resolve(), EffectService(conn)
        self.fault = fault or (lambda *args: None)

    def initialize(self):
        self.effects.initialize()

    def close(self):
        pass

    def _manifest(self):
        value = json.loads(_file(self.config.rootfs_manifest_path))
        if (digest(value) != self.config.image_id.removeprefix('sha256:')
                or set(value) != {'protocol', 'interpreter', 'python_home', 'files'}
                or value['protocol'] != 'nsjail-rootfs/v1' or not value['files']):
            raise FrameworkError('environment_identity_conflict', 'Root filesystem manifest differs from its frozen identity')
        for name, entry in value['files'].items():
            safe_relative(name)
            if name.split('/')[0] in {'code', 'input', 'output', 'exchange', 'tmp', 'proc', 'dev', 'sys'}:
                raise FrameworkError('environment_identity_conflict', 'Root manifest cannot prepopulate task or host interfaces')
            if (not isinstance(entry,dict) or set(entry) != {'sha256', 'executable'} or type(entry['executable']) is not bool
                    or not isinstance(entry['sha256'],str) or len(entry['sha256']) != 64
                    or any(c not in '0123456789abcdef' for c in entry['sha256'])):
                raise FrameworkError('environment_identity_conflict', 'Invalid root file binding')
        if value['interpreter'] not in value['files'] or not value['files'][value['interpreter']]['executable']:
            raise FrameworkError('environment_identity_conflict', 'Root interpreter is not a frozen executable')
        if not value['python_home'].startswith('/'):
            raise FrameworkError('environment_identity_conflict', 'Python home must be rooted in the sandbox')
        safe_relative(value['python_home'][1:])
        return value

    def probe(self):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn)
        if os.name != 'posix' or os.geteuid() != 0:
            raise FrameworkError('environment_unavailable', 'Namespace-free NsJail requires local chroot/setuid capability')
        _file(self.config.endpoint[len('nsjail://'):], self.config.nsjail_sha256)
        for name, checksum in self.config.launcher_libraries.items():
            _file(name, checksum)
        manifest = self._manifest()
        for name, entry in manifest['files'].items():
            _file(Path(self.config.rootfs_path)/name, entry['sha256'])
        return {'ready': True, 'image_id': self.config.image_id, 'environment_id': self.config.environment_id,
                'runner_sha256': digest(POLICY), 'capabilities': {'network': False, 'fork': False, 'gpu': False,
                'output_files': ['result.json'], 'bounded_threads': True}, 'runtime_probe_required': True}

    def _directory(self, identity):
        return self.root/'jobs'/digest(identity)

    def _request(self, identity):
        effect = self.effects._effect(identity)
        if effect['definition']['kind'] != 'local_process' or effect['request']['config'] != self.config.model_dump(mode='json'):
            raise FrameworkError('environment_identity_conflict', 'Original local process has another frozen configuration')
        return effect, ProgramRequest.model_validate(effect['request']['program'])

    def _stage(self, identity, program):
        manifest, work = self._manifest(), self._directory(identity)
        jail = work/'root'
        if any(p.is_symlink() for p in (work, jail, *work.parents)):
            raise FrameworkError('unsafe_path', 'Sandbox staging contains a link')
        jail.mkdir(parents=True, exist_ok=True)
        # A distinct unprivileged UID per operation, outside ordinary login IDs.
        uid = 1_000_000 + int(digest(identity)[:8], 16) % 1_000_000_000
        for name, entry in manifest['files'].items():
            target = jail/name
            publish_bytes(target, _file(Path(self.config.rootfs_path)/name, entry['sha256']))
            target.chmod(0o555 if entry['executable'] else 0o444)
        for name, raw in {**{'code/'+k:v.encode() for k,v in program.files.items()},
                          'input/data.json':canonical(program.input_data).encode()}.items():
            target = jail/name
            publish_bytes(target, raw); target.chmod(0o444)
        for name in ('output', 'exchange', 'tmp'):
            (jail/name).mkdir(exist_ok=True)
        for name, writable in (('output/result.json', True), ('exchange/request.json', True), ('exchange/response.json', False)):
            target = jail/name
            if not target.exists():
                target.touch()
            if target.is_symlink() or not target.is_file():
                raise FrameworkError('unsafe_path', 'Sandbox output is not a regular file')
            os.chown(target, 0, uid); target.chmod(0o660 if writable else 0o444)
        for directory in [jail, *(p for p in jail.rglob('*') if p.is_dir())]:
            directory.chmod(0o555)
        publish_bytes(work/'policy', POLICY.encode())
        return work, jail, uid, manifest

    def _argv(self, work, jail, uid, manifest, program):
        limit = program.limits
        return [self.config.endpoint[len('nsjail://'):], '--quiet', '--chroot', str(jail), '--cwd', '/code',
                '--user', str(uid), '--group', str(uid), '--disable_proc', '--skip_setsid',
                *['--disable_clone_new'+n for n in ('user','ns','pid','net','ipc','uts','cgroup')],
                '--max_cpus', str(max(1, math.floor(limit.cpus))), '--time_limit', str(limit.timeout_seconds),
                '--rlimit_as', str(max(1, limit.memory_bytes//1048576)), '--rlimit_cpu', str(limit.timeout_seconds),
                '--rlimit_fsize', str(max(1, limit.output_bytes//1048576)), '--rlimit_nproc', str(limit.pids),
                '--rlimit_nofile', '64', '--seccomp_policy', str(work/'policy'),
                '--env', 'PYTHONHOME='+manifest['python_home'], '--env', 'PYTHONDONTWRITEBYTECODE=1',
                '--env', 'PYTHONHASHSEED=0', '--env', 'EDARA_BRIDGE_DIR=/exchange',
                '--env', 'OPENBLAS_NUM_THREADS=1', '--env', 'OMP_NUM_THREADS=1', '--env', 'MKL_NUM_THREADS=1',
                '--', '/'+manifest['interpreter'], '-B', '/code/'+program.entrypoint,
                '/input/data.json', '/output/result.json']

    @staticmethod
    def _kill(process):
        # The parent starts a new session; NsJail keeps its child in that group,
        # and the child policy forbids setsid/setpgid and non-thread clones.
        try: os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        process.wait(timeout=5)

    def _execute(self, identity, job_id, program, argv, jail, *, bridge):
        env = {'PATH':'/usr/bin:/bin', 'LD_LIBRARY_PATH':':'.join(sorted({str(Path(p).parent) for p in self.config.launcher_libraries}))}
        started = time.monotonic()
        process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True, close_fds=True)
        logs, total, diagnostic, cancelled = {1:bytearray(), 2:bytearray()}, 0, None, False
        selector = selectors.DefaultSelector()
        for key, pipe in ((1,process.stdout),(2,process.stderr)):
            selector.register(pipe, selectors.EVENT_READ, key)
        try:
            self.fault('after_process_started',identity)
            while selector.get_map() or process.poll() is None:
                context = current_context(self.conn) or {}
                owner = row(self.conn, 'SELECT * FROM execution_owner WHERE singleton=1')
                token = context.get('owner_token') or {}
                if (not owner or owner['owner_id'] != token.get('owner_id') or owner['epoch'] != token.get('epoch')
                        or (owner['expires_at'] or 0) <= self.effects.runtime.clock()):
                    raise FrameworkError('runtime_lease_lost', 'Local process lost its execution owner')
                execution = self.effects.runtime.get_execution(context['execution_id'])
                if process.poll() is None and execution['desired_control'] in {'stop', 'pause'}:
                    self.effects.intent(identity, 'cancel', job_id=job_id)
                    cancelled = True; diagnostic = 'control_'+execution['desired_control']; self._kill(process)
                if process.poll() is None and time.monotonic()-started > program.limits.timeout_seconds+2:
                    diagnostic = 'time_limit'; self._kill(process)
                if bridge is not None and process.poll() is None:
                    bridge.exchange(self, identity, job_id=job_id)
                for key, _ in selector.select(0.1):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk: selector.unregister(key.fileobj); continue
                    total += len(chunk)
                    if total > program.limits.output_bytes:
                        diagnostic = 'output_limit'
                        if process.poll() is None: self._kill(process)
                    else: logs[key.data].extend(chunk)
            code = process.wait()
        finally:
            if process.poll() is None: self._kill(process)
            selector.close(); process.stdout.close(); process.stderr.close()
        raw = _file(jail/'output/result.json')
        if len(raw)+total > program.limits.output_bytes:
            diagnostic, raw = 'output_limit', b''
        try:
            output = json.loads(raw) if raw else None
            if not isinstance(output, dict): output = None
        except (ValueError, UnicodeDecodeError): output, diagnostic = None, 'invalid_result_json'
        return {'effect_id':identity, 'status':'cancelled' if cancelled else 'succeeded' if code==0 and not diagnostic else 'failed',
                'exit_code':code, 'output':output, 'stdout':logs[1][:65536].decode('utf8','replace'),
                'stderr':logs[2][:65536].decode('utf8','replace'), 'diagnostic':diagnostic,
                'files':{'result.json':base64.b64encode(raw).decode()} if raw else {},
                'resource_usage':{'elapsed_seconds':time.monotonic()-started}}

    def run(self, job_id, request, *, bridge=None, poll_seconds=0.1, precondition=None):
        with (effect_precondition(self.conn, precondition) if precondition else nullcontext()):
            program = ProgramRequest.model_validate(request)
            authorize_program(self.conn, job_id, program, self.config, self.limits)
            if program.dependencies or program.limits.cpus < 1 or program.limits.memory_bytes < 1048576 or program.limits.output_bytes < 1048576:
                raise FrameworkError('environment_limit_exceeded', 'Local profile uses an installed frozen root, whole CPUs and MiB limits')
            identity = 'local-process-'+digest([program.commitment_id,program.node_id,program.task_kind])[:40]
            frozen = {'program':program.model_dump(mode='json'),'config':self.config.model_dump(mode='json'),'policy_sha256':digest(POLICY)}
            quote = quote_compute(self.config.model_dump(mode='json')|{'limits':self.limits.model_dump(mode='json')}, timeout_seconds=program.limits.timeout_seconds)
            effect = self.effects.prepare(identity,job_id=job_id,kind='local_process',request=frozen,
                quote_microusd=quote['cost_bound_microusd'],capacity_key='local-process:'+self.config.endpoint)
            if effect['result']: return self.effects.receipt(identity,job_id=job_id)['result']
            saved = next((o['result'] for o in effect['observations'] if 'result' in o), None)
            if saved:
                self.effects.capture(identity,saved,cost_microusd=self._cost(saved)); return saved
            if effect['intents']:
                raise FrameworkError('outcome_unknown','Original process has no terminal receipt; never launch another process')
            self.probe()
            if not effect['attempts']: self.effects.claim(identity,job_id=job_id)
            work,jail,uid,manifest = self._stage(identity,program)
            if not self.effects.intent(identity,'start',job_id=job_id):
                raise FrameworkError('outcome_unknown','Original process already owns its launch intent')
            self.fault('after_start_claim',identity)
            try:
                result=self._execute(identity,job_id,program,self._argv(work,jail,uid,manifest,program),jail,bridge=bridge)
            except BaseException as error:
                self.effects.fail_unknown(identity,'Local process needs reconciliation: '+type(error).__name__)
                raise
            self.effects.observe(identity,{'result':result})
            self.fault('after_output_saved',identity)
            self.effects.capture(identity,result,cost_microusd=self._cost(result))
            return result

    def _cost(self,result):
        return math.ceil(self.config.cost_per_hour_microusd*result['resource_usage']['elapsed_seconds']/3600)

    def exchange_read(self,identity):
        raw=_file(self._directory(identity)/'root/exchange/request.json')
        if len(raw)>65536: raise FrameworkError('bridge_input_limit','Bounded request file exceeded')
        try: return json.loads(raw) if raw else None
        except ValueError: return None  # The single writer may still be writing its JSON.

    def exchange_write(self,identity,value):
        raw=canonical(value).encode()
        if len(raw)>524288: raise FrameworkError('bridge_output_limit','Bounded response file exceeded')
        path=self._directory(identity)/'root/exchange/response.json'
        # Only the trusted host can replace this root-owned, read-only file.
        temporary=path.with_suffix('.next');temporary.write_bytes(raw);temporary.chmod(0o444)
        os.replace(temporary,path)

    def prepare_image(self,job_id,image_ref,*,max_bytes,quote_microusd=0):
        from .acquisition import preparation_policy
        preparation_policy(self.conn,job_id)
        if image_ref!=self.config.image_id:
            raise FrameworkError('environment_image_unresolved','Select the registered local root identity, not a Docker registry image')
        self.probe()
        request={'image_ref':image_ref,'max_bytes':max_bytes,'config':self.config.model_dump(mode='json')}
        identity='local-root-'+digest(request)[:40]
        effect=self.effects.prepare(identity,job_id=job_id,kind='environment_prepare',request=request)
        if effect['result']:return self.effects.receipt(identity,job_id=job_id)['result']
        if not effect['attempts']:self.effects.claim(identity,job_id=job_id)
        result={'effect_id':identity,'status':'succeeded','image_id':image_ref,'environment_id':self.config.environment_id,'network_download':False}
        self.effects.capture(identity,result,cost_microusd=0);return result

    def probe_python(self,job_id,image_ref):
        self.prepare_image(job_id,image_ref,max_bytes=1)
        return self.run(job_id,{'commitment_id':'python-target-'+digest(self.config.model_dump(mode='json')),
            'node_id':'python-target','task_kind':'environment','files':{'probe.py':PYTHON_PROBE_SCRIPT},'entrypoint':'probe.py',
            'input_data':{'image_id':self.config.image_id},'environment_id':self.config.environment_id,'image_id':self.config.image_id,
            'limits':self.limits.model_dump(mode='json')})

    def probe_resources(self,job_id):
        from .acquisition import preparation_policy
        from .backend import validate_experiment_config
        preparation_policy(self.conn,job_id)
        config=validate_experiment_config(self.config.model_dump(mode='json')|{'limits':self.limits.model_dump(mode='json')})
        request={'protocol':'compute-probe/v1','backend_config_sha256':digest(config),'gpu_devices':[]}
        identity='compute-probe-'+digest(request)[:40]
        # Actual sandbox execution precedes capability publication; file hashes
        # alone cannot assert that chroot, seccomp or setuid work on this host.
        script="import json,os,sys,resource\njson.dump({'cpus':len(os.sched_getaffinity(0)),'memory_bytes':resource.getrlimit(resource.RLIMIT_AS)[0],'gpu_count':0,'network':False,'fork':False,'nonroot':os.getuid()!=0},open(sys.argv[2],'w'))\n"
        checked=self.run(job_id,{'commitment_id':identity,'node_id':'cpu-probe','task_kind':'environment',
            'files':{'probe.py':script},'entrypoint':'probe.py','input_data':{},'environment_id':self.config.environment_id,
            'image_id':self.config.image_id,'limits':self.limits.model_dump(mode='json')})
        effect=self.effects.prepare(identity,job_id=job_id,kind='environment_probe',request=request)
        if effect['result']:return self.effects.receipt(identity,job_id=job_id)['result']
        if not effect['attempts']:self.effects.claim(identity,job_id=job_id)
        result={'effect_id':identity,'status':checked['status'],'config_sha256':request['backend_config_sha256'],
            'capabilities':checked.get('output') if checked['status']=='succeeded' else {},'verification_effect_id':checked['effect_id']}
        self.effects.capture(identity,result,cost_microusd=0);return result

    def build_environment(self,job_id,recipe,materials):
        # This profile verifies a prepared immutable interpreter. General build
        # commands and writable dependency installations need another capability.
        import re
        from .acquisition import preparation_policy
        preparation_policy(self.conn,job_id)
        if recipe.get('base_image_id') != self.config.image_id:
            raise FrameworkError('environment_identity_conflict','Environment recipe changed its frozen base')
        if recipe.get('commands') or recipe.get('files') or materials or recipe.get('gpu_devices'):
            raise FrameworkError('environment_recipe_unsupported','Local CPU root supports verification of installed packages; it cannot run shell builds or expose GPUs')
        names=recipe.get('imports',[])
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*',n) for n in names):
            raise FrameworkError('environment_recipe_invalid','Imports must be Python module names')
        expected=recipe.get('expected_files',[])
        for name in expected:safe_relative(name)
        script="import importlib,json,sys\nfrom pathlib import Path\nv=json.load(open(sys.argv[1]))\nfor n in v['imports']:importlib.import_module(n)\nfor n in v['expected_files']:\n if not (Path('/opt/edara')/n).is_file():raise RuntimeError('missing_expected_file:'+n)\njson.dump({'imports':v['imports'],'expected_files':v['expected_files'],'synthetic_only':True},open(sys.argv[2],'w'))\n"
        result=self.run(job_id,{'commitment_id':'environment-'+digest(recipe),'node_id':'verify-root','task_kind':'environment',
            'files':{'verify.py':script},'entrypoint':'verify.py','input_data':{'imports':names,'expected_files':expected},
            'environment_id':self.config.environment_id,'image_id':self.config.image_id,'limits':recipe.get('limits') or self.limits.model_dump(mode='json')})
        request={'recipe':recipe,'validation_effect_id':result['effect_id'],'config':self.config.model_dump(mode='json')}
        identity='local-environment-'+digest(request)[:40]
        effect=self.effects.prepare(identity,job_id=job_id,kind='environment_prepare',request=request)
        if effect['result']:return self.effects.receipt(identity,job_id=job_id)['result']
        if not effect['attempts']:self.effects.claim(identity,job_id=job_id)
        verified={'effect_id':identity,'status':result['status'],'installation_verified':result['status']=='succeeded',
            'input_binding':recipe['input_binding'],'image_id':self.config.image_id,'environment_id':self.config.environment_id,
            'validation_effect_id':result['effect_id'],'scientific_validity':'not_assessed'}
        self.effects.capture(identity,verified,cost_microusd=0);return verified
