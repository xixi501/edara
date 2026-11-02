"""Frozen local or explicitly authorized SSH Docker execution.

The R2 database owns intents/accounting. Docker owns the actual process. Code
and data mounts are read-only; output uses a size-limited tmpfs and a bounded
final log envelope, so a host output bind cannot exhaust the host filesystem.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import tarfile
import time
from contextlib import nullcontext
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import current_context, effect_precondition, require_job
from ..execution.store import canonical, digest, row
from .effects import EffectService
from .resources import publish_bytes
from .ssh_transport import SSHSettings


class DockerConfig(Contract):
    endpoint: str
    image_id: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    environment_id: str = "unprepared"
    api_version: str = "1.56"
    timeout_seconds: int = Field(default=15, gt=0, le=60, strict=True)
    ssh: SSHSettings | None = Field(default=None, exclude_if=lambda value: value is None)
    gpu_devices: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    cost_per_hour_microusd: int | None = Field(default=None, ge=0, strict=True, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def explicit_local(self):
        if self.endpoint.startswith("ssh://"):
            address = urlsplit(self.endpoint)
            if (not self.ssh or not address.hostname or not address.username or address.password
                    or address.path or address.query or address.fragment):
                raise ValueError("Remote Docker needs an explicit SSH host, user, key reference and host key")
        elif self.ssh is not None:
            raise ValueError("SSH settings require an SSH endpoint")
        elif not (re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", self.endpoint)
                or self.endpoint.startswith("unix:///") and ".." not in self.endpoint.split("/")):
            raise ValueError("Docker requires an explicit local socket/pipe")
        if len(set(self.gpu_devices)) != len(self.gpu_devices) or any(not re.fullmatch(r"(?:[0-9]+|GPU-[A-Za-z0-9-]+|MIG-[A-Za-z0-9/-]+)", value) for value in self.gpu_devices):
            raise ValueError("GPU access needs an explicit distinct device list, never all")
        return self


class Limits(Contract):
    cpus: float = Field(default=1, gt=0, allow_inf_nan=False)
    memory_bytes: int = Field(default=536870912, gt=0, strict=True)
    pids: int = Field(default=64, gt=0, strict=True)
    timeout_seconds: int = Field(default=120, gt=0, strict=True)
    output_bytes: int = Field(default=4194304, gt=0, strict=True)


def validate_experiment_config(value):
    value = dict(value)
    limits = Limits.model_validate(value.pop("limits", {}))
    dependency_id = value.pop("dependency_environment_id", None)
    dependency_limit = value.pop("dependency_bytes_limit", 268435456)
    if dependency_id is not None and (not isinstance(dependency_id, str) or not dependency_id.strip()):
        raise ValueError("Dependency environment ID must identify an immutable manifest")
    if type(dependency_limit) is not int or not 0 < dependency_limit <= 1073741824:
        raise ValueError("Dependency byte limit must be a positive integer no larger than 1 GiB")
    if str(value.get('endpoint', '')).startswith('nsjail:'):
        from .local_backend import NsJailConfig
        config_type = NsJailConfig
    else:
        config_type = DockerConfig
    result = {**config_type.model_validate(value).model_dump(mode="json"), "limits": limits.model_dump(mode="json")}
    if dependency_id is not None:
        result["dependency_environment_id"] = dependency_id
    result["dependency_bytes_limit"] = dependency_limit
    return result


def backend_for(conn, root, config):
    """One backend selection for preparation, verification and execution."""
    if str(config.get('endpoint', '')).startswith('nsjail:'):
        from .local_backend import NsJailBackend
        return NsJailBackend(conn, root, config)
    return DockerBackend(conn, root, config)


def authorize_program(conn, job_id, program, config, limits, dependency_id=None, dependency_limit=0):
    """The same authority and finite program contract apply to every backend."""
    from .responsibility import deny_plan_execution, preparation_authorized
    from ..execution.service import RuntimeService
    deny_plan_execution(conn, job_id=job_id)
    context = require_job(conn, job_id)
    runtime_config = RuntimeService(conn).get_execution(context['execution_id'])['config']
    if runtime_config.get('authorization_scope') in {'preparation', 'research_preparation'} and program.task_kind in {'experiment', 'analysis'}:
        raise FrameworkError('experiment_not_authorized', 'Preparation cannot execute research or empirical analysis')
    if runtime_config.get('authorization_scope') == 'research_preparation' and not preparation_authorized(conn, runtime_config):
        raise FrameworkError('preparation_not_authorized', 'Research preparation requires its active reviewed Plan binding')
    if not set(program.gpu_devices) <= set(config.gpu_devices):
        raise FrameworkError('environment_limit_exceeded', 'Program requests an unauthorized GPU')
    if program.environment_id != config.environment_id or program.image_id not in {None, config.image_id}:
        raise FrameworkError('environment_identity_conflict', 'Program does not bind the prepared image/environment')
    if any(getattr(program.limits, name) > getattr(limits, name) for name in Limits.model_fields):
        raise FrameworkError('environment_limit_exceeded', 'Program exceeds its frozen environment limits')
    if program.dependencies and (program.dependencies.size_bytes > dependency_limit or program.dependency_environment_id != dependency_id):
        raise FrameworkError('environment_limit_exceeded', 'Dependency installation differs from its frozen manifest/capacity')
    return context


def quote_compute(config, *, timeout_seconds=None):
    value = validate_experiment_config(config)
    rate = value.get('cost_per_hour_microusd')
    if rate is None and value['endpoint'].startswith('ssh://'):
        return {'status': 'unknown', 'cost_bound_microusd': None, 'reason': 'Declare allocation-hour pricing or explicit owned zero cost'}
    seconds = timeout_seconds if timeout_seconds is not None else value['limits']['timeout_seconds']
    return {'status': 'quoted', 'cost_bound_microusd': math.ceil((rate or 0) * seconds / 3600),
            'cost_per_hour_microusd': rate or 0, 'basis': 'whole_authorized_allocation_hour',
            'timeout_seconds': seconds, 'gpu_devices': value.get('gpu_devices', [])}


class Dependencies(Contract):
    requirements: str
    wheels: dict[str, str]
    size_bytes: int = Field(gt=0, le=1073741824, strict=True)

    @model_validator(mode="after")
    def locked_wheels(self):
        lines = [line.strip() for line in self.requirements.splitlines() if line.strip() and not line.strip().startswith("#")]
        if not lines or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9_.+!-]+(?:\s+--hash=sha256:[0-9a-f]{64})+", line) for line in lines):
            raise ValueError("Dependencies require exact versions and SHA-256 hashes, without URLs or pip options")
        hashes = set(re.findall(r"--hash=sha256:([0-9a-f]{64})", self.requirements))
        total = 0
        for name, data in self.wheels.items():
            if safe_relative(name).name != name or not name.endswith(".whl"):
                raise ValueError("Only frozen wheel files are supported")
            raw = base64.b64decode(data, validate=True)
            total += len(raw)
            if hashlib.sha256(raw).hexdigest() not in hashes:
                raise ValueError("Wheel is absent from the frozen requirements hashes")
        if not self.wheels or total > self.size_bytes:
            raise ValueError("Frozen wheels exceed dependency quota")
        return self


class ProgramRequest(Contract):
    commitment_id: str
    node_id: str
    task_kind: Literal["experiment", "analysis", "smoke", "reference", "environment", "preflight"] = "experiment"
    files: dict[str, str]
    entrypoint: str
    input_data: dict
    environment_id: str
    image_id: str | None = None
    limits: Limits = Field(default_factory=Limits)
    dependencies: Dependencies | None = None
    plan_version_id: str | None = None
    mandate_version: str | None = None
    dependency_environment_id: str | None = None
    implementation_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    gpu_devices: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="before")
    @classmethod
    def code_alias(cls, value):
        if isinstance(value, dict) and "code" in value and "files" not in value:
            value = dict(value)
            value["files"] = {item["path"]: item["text"] for item in value.pop("code")}
        return value

    @model_validator(mode="after")
    def paths(self):
        for name in (*self.files, self.entrypoint):
            safe_relative(name)
        if self.entrypoint not in self.files or len({name.casefold() for name in self.files}) != len(self.files):
            raise ValueError("Entrypoint must identify one of the distinct frozen code files")
        return self


def safe_relative(name):
    path = PurePosixPath(name)
    if (not name or "\\" in name or ":" in name or path.is_absolute() or any(part in {"", ".", ".."}
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part.endswith(".")
            or part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
            for part in name.split("/"))):
        raise FrameworkError("unsafe_path", "Code paths must be plain relative POSIX paths")
    return path


def local_client(config):
    """Pinned SDK transport without ~/.docker credentials, proxies or implicit pulls."""
    try:
        import docker
        import requests
        from docker.auth import AuthConfig
        from docker.utils.proxy import ProxyConfig
        client = docker.APIClient.__new__(docker.APIClient)
        requests.Session.__init__(client)
        client.trust_env, client.timeout = False, config.timeout_seconds
        client.headers["User-Agent"] = "edara-local/docker-sdk-7.2.0"
        client._version = config.api_version
        client._general_configs, client._proxy_configs, client._auth_configs, client.credstore_env = {}, ProxyConfig.from_dict({}), AuthConfig({}), {}
        if config.endpoint.startswith("ssh:"):
            from .ssh_transport import adapter as ssh_adapter
            adapter = ssh_adapter(config)
            client.base_url = "http+docker://ssh"
            client._edara_ssh = adapter.ssh_client
        elif config.endpoint.startswith("npipe:"):
            from docker.transport import NpipeHTTPAdapter
            adapter = NpipeHTTPAdapter(config.endpoint, config.timeout_seconds, pool_connections=1, max_pool_size=1)
            client.base_url = "http+docker://localnpipe"
        else:
            from docker.transport import UnixHTTPAdapter
            adapter = UnixHTTPAdapter(config.endpoint.replace("unix://", "http+unix://", 1), config.timeout_seconds, pool_connections=1, max_pool_size=1)
            client.base_url = "http+docker://localhost"
        client._custom_adapter = adapter
        client.mount("http+docker://", adapter)
        client._unmount("http://", "https://")
        return client
    except (ImportError, OSError) as error:
        raise FrameworkError("environment_unavailable", "Local Docker transport is unavailable") from error


RUNNER = r'''import base64,json,os,resource,signal,stat,subprocess,sys,time
from pathlib import Path
entry,timeout,limit=sys.argv[1],int(sys.argv[2]),int(sys.argv[3])
root=Path('/output');started=time.monotonic();timed_out=False
def limits():
 resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
with (root/'stdout.txt').open('wb') as out,(root/'stderr.txt').open('wb') as err:
 if Path('/input/requirements.txt').exists():
  try:
   installation=subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--require-hashes','--only-binary=:all:','--no-compile','--no-cache-dir','--target','/dependencies','--find-links','/input/wheels','-r','/input/requirements.txt'],stdin=subprocess.DEVNULL,stdout=out,stderr=err,timeout=timeout,preexec_fn=limits,env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/tmp','PIP_CONFIG_FILE':'/dev/null','PIP_DISABLE_PIP_VERSION_CHECK':'1'})
   if installation.returncode:raise RuntimeError('dependency_install_failed')
  except Exception as error:
   out.flush();err.flush();bundle={'schema':'edara-output/v1','exit_code':120,'files':{'stderr.txt':base64.b64encode((root/'stderr.txt').read_bytes()[:limit]).decode()},'diagnostic':str(error),'resource_usage':{'elapsed_seconds':time.monotonic()-started}}
   print('EDARA_RESULT_V1:'+base64.b64encode(json.dumps(bundle,sort_keys=True).encode()).decode(),flush=True);sys.exit(120)
 child=subprocess.Popen([sys.executable,'-B','/code/'+entry,'/input/data.json','/output/result.json'],stdin=subprocess.DEVNULL,stdout=out,stderr=err,cwd='/code',start_new_session=True,preexec_fn=limits,env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/tmp','PYTHONHASHSEED':'0','PYTHONDONTWRITEBYTECODE':'1','PYTHONPATH':'/dependencies','EDARA_BRIDGE_DIR':'/exchange'})
 try: code=child.wait(timeout=max(1,timeout-(time.monotonic()-started)))
 except subprocess.TimeoutExpired:
  timed_out=True;os.killpg(child.pid,signal.SIGKILL);child.wait();code=124
 files={};size=0;diagnostic=None
 try:
  for path in sorted(root.rglob('*')):
   info=path.lstat()
   if path.is_dir():continue
   if not stat.S_ISREG(info.st_mode):raise ValueError('unsafe_output')
   raw=path.read_bytes();size+=len(raw)
   if size>limit:raise ValueError('output_limit')
   files[path.relative_to(root).as_posix()]=base64.b64encode(raw).decode()
 except Exception as error: diagnostic=str(error);files={}
 usage=resource.getrusage(resource.RUSAGE_CHILDREN)
 envelope={'schema':'edara-output/v1','exit_code':code,'files':files,'diagnostic':diagnostic,'resource_usage':{'elapsed_seconds':time.monotonic()-started,'child_cpu_seconds':usage.ru_utime+usage.ru_stime,'child_max_rss_kib':usage.ru_maxrss,'timed_out':timed_out}}
 print('EDARA_RESULT_V1:'+base64.b64encode(json.dumps(envelope,sort_keys=True,allow_nan=False).encode()).decode(),flush=True)
sys.exit(code if 0<=code<=255 else 1)
'''


class DockerBackend:
    def __init__(self, conn, root, config, *, client=None, fault=None):
        self.conn, self.root = conn, Path(root).resolve()
        config = config.model_dump(mode="json") if isinstance(config, DockerConfig) else dict(config)
        self.limits = Limits.model_validate(config.pop("limits", {}))
        self.dependency_environment_id = config.pop("dependency_environment_id", None)
        self.dependency_bytes_limit = config.pop("dependency_bytes_limit", 268435456)
        self.config = DockerConfig.model_validate(config)
        self.effects = EffectService(conn)
        self._client = client
        self.fault = fault or (lambda boundary, effect_id: None)

    @property
    def client(self):
        if self._client is None:
            self._client = local_client(self.config)
        return self._client

    def initialize(self):
        self.effects.initialize()

    def close(self):
        if self._client is not None:
            self._client.close()

    def prepare_image(self, job_id, image_ref, *, max_bytes, quote_microusd=0):
        from .preparation_backend import prepare_image
        return prepare_image(self, job_id, image_ref, max_bytes=max_bytes, quote_microusd=quote_microusd)

    def build_environment(self, job_id, recipe, materials):
        from .preparation_backend import build_environment
        return build_environment(self, job_id, recipe, materials)

    def probe_python(self, job_id, image_ref):
        from .preparation_backend import probe_python
        return probe_python(self, job_id, image_ref)

    def probe_resources(self, job_id):
        from .preparation_backend import probe_resources
        return probe_resources(self, job_id)

    def probe(self):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn)
        try:
            if not self.config.image_id:
                raise FrameworkError("environment_unprepared", "Acquire and bind an immutable image before execution")
            version = self.client.version()
            image = self.client.inspect_image(self.config.image_id)
            if image["Id"] != self.config.image_id or image.get("Os") != "linux":
                raise FrameworkError("environment_identity_conflict", "The pinned Linux image is not present")
            return {"ready": True, "image_id": image["Id"], "environment_id": self.config.environment_id,
                    "runner_sha256": hashlib.sha256(RUNNER.encode()).hexdigest(), "engine_version": version.get("Version")}
        except FrameworkError:
            raise
        except Exception as error:
            raise FrameworkError("environment_unavailable", "Prepared local Docker engine/image is unavailable; no image was pulled") from error

    def _directory(self, effect_id):
        return self.root / "jobs" / digest(effect_id)

    def _configuration(self, effect_id, request, *, verify_only=False):
        root = self._directory(effect_id)
        files = {"code/" + name: text.encode("utf-8") for name, text in request.files.items()}
        files.update({"input/data.json": canonical(request.input_data).encode(), "runner/runner.py": RUNNER.encode()})
        if request.dependencies:
            files["input/requirements.txt"] = request.dependencies.requirements.encode()
            files.update({"input/wheels/" + name: base64.b64decode(raw, validate=True) for name, raw in request.dependencies.wheels.items()})
        for name, raw in files.items():
            target = root / name
            if self.root not in target.resolve().parents:
                raise FrameworkError("unsafe_path", "Frozen code store contains an unsafe link")
            if verify_only and not target.is_file():
                raise FrameworkError("input_missing", "Original staged file is missing")
            publish_bytes(target, raw)
        mount_root = str(root)
        if self.config.ssh:
            from .ssh_transport import stage
            mount_root = stage(self.client._edara_ssh, self.config.ssh, "jobs/" + digest(effect_id), files, verify_only=verify_only)
        from docker.types import Mount
        limits = request.limits
        tmpfs = {"/tmp": "rw,noexec,nosuid,nodev,size=16777216", "/output": f"rw,noexec,nosuid,nodev,size={limits.output_bytes}", "/exchange": "rw,noexec,nosuid,nodev,size=1048576"}
        if request.dependencies:
            tmpfs["/dependencies"] = f"rw,nosuid,nodev,size={request.dependencies.size_bytes}"
        devices = {}
        if request.gpu_devices:
            from docker.types import DeviceRequest
            devices = {"device_requests": [DeviceRequest(driver="nvidia", device_ids=list(request.gpu_devices), capabilities=[["gpu"]])]}
        host = self.client.create_host_config(mounts=[Mount("/" + name, str(PurePosixPath(mount_root) / name) if self.config.ssh else str(root / name), type="bind", read_only=True) for name in ("code", "input", "runner")],
            network_mode="none", read_only=True, nano_cpus=int(limits.cpus * 1e9), mem_limit=limits.memory_bytes,
            memswap_limit=limits.memory_bytes, pids_limit=limits.pids, cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            restart_policy={"Name": "no", "MaximumRetryCount": 0}, auto_remove=False,
            tmpfs=tmpfs,
            log_config={"Type": "json-file", "Config": {"max-size": str(limits.output_bytes * 3 + 1048576), "max-file": "1"}}, **devices)
        return {"image": self.config.image_id, "command": ["python", "-I", "-B", "/runner/runner.py", request.entrypoint, str(limits.timeout_seconds), str(limits.output_bytes)],
                "entrypoint": [], "name": "edara-" + digest(effect_id)[:40], "host_config": host, "working_dir": "/code", "network_disabled": True,
                "environment": {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"},
                "labels": {"edara.effect_id": effect_id, "edara.request_sha256": digest(request.model_dump(mode="json")),
                           "edara.files_sha256": digest({name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()})}}

    def _inspect(self, name):
        from docker.errors import NotFound
        try:
            return self.client.inspect_container(name)
        except NotFound:
            return None

    def _request(self, effect_id):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn)
        effect = self.effects._effect(effect_id)
        if effect["definition"]["kind"] != "docker" or effect["request"]["config"] != self.config.model_dump(mode="json"):
            raise FrameworkError("environment_identity_conflict", "Recovery configuration differs from the frozen Docker effect")
        return effect, ProgramRequest.model_validate(effect["request"]["program"])

    def _validate(self, effect_id, actual, request):
        desired = self._configuration(effect_id, request, verify_only=True)
        if actual["Image"] != self.config.image_id or actual["Config"].get("Cmd") != desired["command"] or actual["Config"].get("Entrypoint") not in (None, []):
            raise FrameworkError("container_identity_conflict", "Actual executable/image differs from frozen intent")
        if any(actual["Config"].get("Labels", {}).get(k) != v for k, v in desired["labels"].items()):
            raise FrameworkError("container_identity_conflict", "Actual container is not bound to this exact request")
        host, expected = actual["HostConfig"], desired["host_config"]
        for key in ("Mounts", "NetworkMode", "ReadonlyRootfs", "NanoCpus", "Memory", "MemorySwap", "PidsLimit", "CapDrop", "SecurityOpt", "RestartPolicy", "Tmpfs", "LogConfig"):
            actual_value, expected_value = host.get(key), expected.get(key)
            if key == "Mounts":
                actual_value = [{**item, "ReadOnly": bool(item.get("ReadOnly"))} for item in actual_value or []]
                expected_value = [{**item, "ReadOnly": bool(item.get("ReadOnly"))} for item in expected_value or []]
            if actual_value != expected_value:
                raise FrameworkError("container_identity_conflict", "Container settings changed: " + key)
        if (host.get("DeviceRequests") or []) != (expected.get("DeviceRequests") or []):
            raise FrameworkError("container_identity_conflict", "Container GPU allocation differs from its frozen request")
        if host.get("Privileged") or host.get("Binds") or host.get("Devices") or host.get("PidMode") == "host" or host.get("AutoRemove"):
            raise FrameworkError("container_identity_conflict", "Container has unapproved host access or retention settings")

    def prepare(self, job_id, request):
        program = ProgramRequest.model_validate(request)
        authorize_program(self.conn, job_id, program, self.config, self.limits,
                          self.dependency_environment_id, self.dependency_bytes_limit)
        require_job(self.conn, job_id)
        self.probe()
        effect_id = "docker-" + digest([program.commitment_id, program.node_id, program.task_kind])[:40]
        request = {"program": program.model_dump(mode="json"), "config": self.config.model_dump(mode="json"), "runner_sha256": hashlib.sha256(RUNNER.encode()).hexdigest()}
        quoted = quote_compute(self.config.model_dump(mode='json') | {'limits': self.limits.model_dump(mode='json')}, timeout_seconds=program.limits.timeout_seconds)
        if quoted['status'] != 'quoted':
            raise FrameworkError('resource_compute_pricing_missing', quoted['reason'])
        effect = self.effects.prepare(effect_id, job_id=job_id, kind="docker", request=request,
            quote_microusd=quoted['cost_bound_microusd'], capacity_key="docker:" + self.config.endpoint)
        if effect["raw"] or any(intent["action"] == "create" for intent in effect["intents"]):
            return self.status(effect_id)
        if not effect["attempts"]:
            self.effects.claim(effect_id, job_id=job_id)
        configuration = self._configuration(effect_id, program)
        self.fault("before_create", effect_id)
        if self.effects.intent(effect_id, "create", job_id=job_id):
            self.fault("after_create_claim", effect_id)
            try:
                self.client.create_container(**configuration, use_config_proxy=False)
            except Exception as error:
                self.effects.fail_unknown(effect_id, "Create outcome unavailable: " + type(error).__name__)
                return self.status(effect_id)
            self.fault("after_container_created", effect_id)
        return self.status(effect_id)

    def status(self, effect_id):
        effect, request = self._request(effect_id)
        if effect["result"]:
            return {"effect_id": effect_id, "status": effect["result"]["status"], "container_id": effect["result"].get("container_id")}
        name = "edara-" + digest(effect_id)[:40]
        try:
            actual = self._inspect(name)
        except Exception as error:
            self.effects.fail_unknown(effect_id, "Observation unavailable: " + type(error).__name__)
            return {"effect_id": effect_id, "status": "unknown", "diagnostic": "Docker daemon unavailable"}
        if actual is None:
            seen = any(value.get("container_id") for value in effect["observations"])
            status = "irrecoverable" if seen else "unknown" if effect["intents"] else "prepared"
            return {"effect_id": effect_id, "status": status, "diagnostic": "Original container is absent"}
        self._validate(effect_id, actual, request)
        state = actual["State"]
        status = {"running": "running", "paused": "running", "created": "created"}.get(state["Status"], "unknown")
        actions = {intent["action"] for intent in effect["intents"]}
        if status == "created" and "start" in actions:
            status = "unknown"
        if state["Status"] in {"exited", "dead"} and not state.get("StartedAt", "0001-").startswith("0001-"):
            status = "succeeded" if state.get("ExitCode") == 0 else "failed"
            if "cancel" in actions and state.get("ExitCode") in {137, 143}:
                status = "cancelled"
        value = {"effect_id": effect_id, "status": status, "container_id": actual["Id"], "exit_code": state.get("ExitCode")}
        return self.effects.observe(effect_id, value)

    def start(self, job_id, effect_id):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        observation = self.status(effect_id)
        if observation["status"] != "created":
            return observation
        if self.effects.intent(effect_id, "start", job_id=job_id):
            self.fault("after_start_claim", effect_id)
            try:
                self.client.start(observation["container_id"])
            except Exception as error:
                self.effects.fail_unknown(effect_id, "Start outcome unavailable: " + type(error).__name__)
            self.fault("after_container_started", effect_id)
        return self.status(effect_id)

    def cancel(self, job_id, effect_id):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        observation = self.status(effect_id)
        if observation["status"] == "running" and self.effects.intent(effect_id, "cancel", job_id=job_id):
            try:
                self.client.stop(observation["container_id"], timeout=1)
            except Exception as error:
                self.effects.fail_unknown(effect_id, "Cancellation confirmation unavailable: " + type(error).__name__)
        return self.status(effect_id)

    def collect(self, effect_id):
        effect, request = self._request(effect_id)
        if effect["result"]:
            return effect["result"]
        saved = self._directory(effect_id) / "collected.json"
        if saved.is_file() and not saved.is_symlink():
            result = json.loads(saved.read_bytes())
            if (result.get("effect_id") != effect_id or result.get("status") not in {"succeeded", "failed", "cancelled"}
                    or not any(item.get("collected_sha256") == digest(result) for item in effect["observations"])):
                raise FrameworkError("output_identity_conflict", "Saved result differs from original effect")
            self.effects.capture(effect_id, result, cost_microusd=self._cost(result))
            return result
        observation = self.status(effect_id)
        if observation["status"] not in {"succeeded", "failed", "cancelled"}:
            raise FrameworkError("experiment_pending", "Original process lacks a confirmed terminal result")
        limit = request.limits.output_bytes * 3 + 1048576
        chunks, size = [], 0
        for chunk in self.client.logs(observation["container_id"], stdout=True, stderr=True, stream=True):
            size += len(chunk)
            if size > limit:
                raise FrameworkError("output_limit", "Container log exceeds its frozen collection bound")
            chunks.append(chunk)
        raw = b"".join(chunks)
        markers = [line[len(b"EDARA_RESULT_V1:"):] for line in raw.splitlines() if line.startswith(b"EDARA_RESULT_V1:")]
        bundle, diagnostic = {}, None
        try:
            if len(markers) != 1:
                raise ValueError("Missing or ambiguous output envelope")
            bundle = json.loads(base64.b64decode(markers[0], validate=True))
            if bundle.get("schema") != "edara-output/v1" or bundle.get("exit_code") != observation["exit_code"]:
                raise ValueError("Output envelope conflicts with observed exit")
            files = {name: base64.b64decode(value, validate=True) for name, value in bundle["files"].items()}
            for name in files:
                safe_relative(name)
            if sum(map(len, files.values())) > request.limits.output_bytes:
                raise ValueError("Output files exceed the frozen byte limit")
        except (ValueError, KeyError, TypeError) as error:
            files, diagnostic = {}, str(error)
        output = None
        if "result.json" in files:
            try:
                output = json.loads(files["result.json"])
                if not isinstance(output, dict):
                    raise ValueError("Result must be one object")
            except (ValueError, UnicodeDecodeError) as error:
                output, diagnostic = None, str(error)
        result = {**observation, "output": output, "stdout": files.get("stdout.txt", b"")[:65536].decode("utf-8", "replace"),
                  "stderr": files.get("stderr.txt", b"")[:65536].decode("utf-8", "replace"), "files": bundle.get("files", {}) if files else {},
                  "resource_usage": bundle.get("resource_usage", {}), "diagnostic": diagnostic or bundle.get("diagnostic"),
                  "raw_log_base64": base64.b64encode(raw).decode()}
        self.effects.observe(effect_id, {"collected_sha256": digest(result)})
        publish_bytes(self._directory(effect_id) / "collected.json", canonical(result).encode())
        self.fault("after_output_saved", effect_id)
        self.effects.capture(effect_id, result, cost_microusd=self._cost(result))
        return result

    def _cost(self, result):
        rate = self.config.cost_per_hour_microusd or 0
        elapsed = result.get('resource_usage', {}).get('elapsed_seconds')
        if not rate:
            return 0
        if not isinstance(elapsed, (int, float)) or isinstance(elapsed, bool) or elapsed < 0 or not math.isfinite(elapsed):
            return None
        return math.ceil(rate * elapsed / 3600)

    def run(self, job_id, request, *, bridge=None, poll_seconds=0.1, precondition=None):
        with (effect_precondition(self.conn, precondition) if precondition is not None else nullcontext()):
            return self._run(job_id, request, bridge=bridge, poll_seconds=poll_seconds)

    def _run(self, job_id, request, *, bridge=None, poll_seconds=0.1):
        observation = self.prepare(job_id, request)
        effect_id = observation["effect_id"]
        deadline = time.monotonic() + ProgramRequest.model_validate(request).limits.timeout_seconds + 30
        if observation["status"] == "created":
            observation = self.start(job_id, effect_id)
        while observation["status"] == "running":
            context = current_context(self.conn)
            owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
            token = context.get("owner_token") if context else None
            if not token or not owner or owner["epoch"] != token["epoch"] or owner["owner_id"] != token["owner_id"] or (owner["expires_at"] or 0) <= self.effects.runtime.clock():
                raise FrameworkError("runtime_lease_lost", "Execution owner changed while observing Docker")
            execution = self.effects.runtime.get_execution(context["execution_id"])
            if execution["desired_control"] == "stop" or execution["desired_control"] == "pause" and bridge is not None:
                observation = self.cancel(job_id, effect_id)
            elif bridge is not None:
                require_job(self.conn, job_id)
                bridge.exchange(self, effect_id, job_id=job_id)
            if time.monotonic() > deadline:
                self.cancel(job_id, effect_id)
                self.effects.fail_unknown(effect_id, "Container exceeded bounded observation deadline")
                raise FrameworkError("outcome_unknown", "Original container needs explicit reconciliation")
            time.sleep(poll_seconds)
            observation = self.status(effect_id)
        return self.collect(effect_id)

    def exchange_read(self, effect_id):
        observation = self.status(effect_id)
        if observation["status"] != "running":
            return None
        from docker.errors import NotFound
        try:
            stream, _ = self.client.get_archive(observation["container_id"], "/exchange/request.json")
        except NotFound:
            return None
        chunks, total = [], 0
        for chunk in stream:
            total += len(chunk)
            if total > 1048576:
                raise FrameworkError("bridge_input_limit", "File exchange request is too large")
            chunks.append(chunk)
        with tarfile.open(fileobj=io.BytesIO(b"".join(chunks))) as archive:
            members = archive.getmembers()
            if len(members) != 1 or not members[0].isfile() or members[0].size > 65536:
                raise FrameworkError("bridge_input_invalid", "Bridge accepts one bounded JSON file")
            return json.loads(archive.extractfile(members[0]).read())

    def exchange_write(self, effect_id, value):
        observation = self.status(effect_id)
        if observation["status"] != "running":
            raise FrameworkError("bridge_execution_closed", "Cannot deliver a response to an inactive container")
        raw = canonical(value).encode()
        if len(raw) > 524288:
            raise FrameworkError("bridge_output_limit", "Bridge response exceeds file exchange capacity")
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            item = tarfile.TarInfo("response.json")
            item.size = len(raw)
            archive.addfile(item, io.BytesIO(raw))
        self.client.put_archive(observation["container_id"], "/exchange", output.getvalue())
